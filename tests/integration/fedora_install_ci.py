"""Run only in the signature-verified disposable Fedora guest."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import socket
import sqlite3
import subprocess
import sys
import time

BASE = Path("/opt/agy-box")
DATA = Path("/var/lib/agy-box")
SOURCES = Path("/home/fedora/agy-ci")
OWNER = "fedora"
RULE = Path("/etc/sudoers.d/90-agy-box")


def command(*args, check=True, timeout=180, data=None):
    result = subprocess.run([str(x) for x in args], input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, timeout=timeout, check=False)
    if check and result.returncode:
        # This VM contains only generated synthetic data. Do not print raw
        # Docker output or a secret; include fixed command and exit status.
        print("FAILED:", Path(args[0]).name, result.returncode, flush=True)
        if Path(args[0]).name == "install.sh":
            print(result.stdout[-3000:], result.stderr[-3000:], flush=True)
        raise RuntimeError("Guest command failed")
    return result


def owner(*args, **kw):
    return command("/usr/sbin/runuser", "-u", OWNER, "--", *args, **kw)


def helper_failure(stderr):
    # Do not print raw sudo, subprocess or application output. Extract
    # only a bounded structured error code from the installed protocol.
    for line in stderr[-4096:].splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if (type(value) is dict and value.get("ok") is False
                and type(value.get("code")) is str
                and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", value["code"])):
            return {"ok": False, "code": value["code"]}
    return {"ok": False, "code": "HELPER_PROTOCOL_FAILURE"}


def helper(*args, data=None, check=True):
    result = owner("/usr/bin/sudo", "-n", BASE / "helper", *args,
                   data=json.dumps(data) if data is not None else None, check=False)
    if result.returncode:
        failure = helper_failure(result.stderr)
        if check:
            raise AssertionError(f"Installed helper {args[0]}: exit={result.returncode}, code={failure['code']}")
        return failure
    decoded = json.loads(result.stdout)
    assert decoded["ok"] is True
    return decoded["result"]


def install(source, *args, check=True):
    print("Installer fixture:", source.name, *args, flush=True)
    return command(source / "install.sh", "--owner", OWNER, *args, check=check, timeout=2100)


def docker(*args, **kw):
    return command("/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args, **kw)


def submit(name, p):
    op = helper("submit", data={"command": name, "parameters": p})["operation"]
    until = time.monotonic() + 180
    while time.monotonic() < until:
        status = helper("operation-status", op)
        if status["status"] in ("committed", "failed", "rolled_back", "recovery_required"):
            # A terminal database status can precede process termination.
            result = command("/usr/bin/systemctl", "show", "agy-box-op-" + op + ".service",
                             "--property=ActiveState", check=False)
            if result.stdout.strip() in ("ActiveState=inactive", "ActiveState=failed", ""):
                if status["status"] != "committed":
                    result = status.get("result") or {}
                    failure = helper_failure(json.dumps({"ok": False, "code": result.get("code")}))
                    raise AssertionError(f"Worker {name}: status={status['status']}, code={failure['code']}")
                return status["result"]
        time.sleep(.25)
    raise RuntimeError("Worker did not settle: " + name)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def active():
    return os.readlink(BASE / "active")


def state_data():
    with sqlite3.connect(DATA / "state.sqlite") as conn:
        return conn.execute("SELECT id,container,name,relay FROM boxes ORDER BY id").fetchall()


def production_terminal(box):
    from pty_driver import Terminal
    argv = ["/usr/sbin/runuser", "-u", OWNER, "--", "/usr/bin/sudo", "-n",
            str(BASE / "helper"), "terminal", box.id, "shell", "", "offline"]
    tmux = ["exec", "--user", "1000:1000", box.container, "/usr/bin/tmux",
            "-S", "/run/agy-box/tmux.sock"]
    terminal = Terminal(argv)
    def wait_ready():
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            result = docker(*tmux, "list-clients", "-F", "#{client_key_table}", check=False)
            if result.returncode == 0 and result.stdout.strip() == "root":
                return
            time.sleep(.2)
        raise AssertionError("Production tmux client did not attach")
    try:
        wait_ready()
        # Split expected output markers so an echoed command is not evidence.
        terminal.send("export AGYBOX_PTY_TEST=persisted; printf '[%s:%s]\\n' marker 'snowman=☃'\n".encode("utf-8"))
        terminal.expect("[marker:snowman=☃]".encode("utf-8"))
        terminal.resize(37, 111)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            size = docker(*tmux, "display-message", "-p", "-t", "shell", "#{window_height} #{window_width}").stdout.strip()
            if size in ("36 111", "37 111"):
                break
            time.sleep(.2)
        else:
            raise AssertionError("Resize did not reach tmux")
        terminal.send(b"printf '[%s]\\n' sleeping; sleep 120; printf '[%s]\\n' unwanted\n")
        terminal.expect(b"[sleeping]")
        terminal.send(b"\x03")
        terminal.send(b"printf '[%s]\\n' interrupted\n")
        terminal.expect(b"[interrupted]")
        assert b"[unwanted]" not in terminal.buffer
        assert docker(*tmux, "show-options", "-gv", "set-clipboard").stdout.strip() == "off"
        assert docker(*tmux, "show-options", "-gv", "allow-passthrough").stdout.strip() == "off"
        time.sleep(.1)
        terminal.send(b"\x02")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if docker(*tmux, "list-clients", "-F", "#{client_key_table}").stdout.strip() == "prefix":
                break
            time.sleep(.1)
        else:
            raise AssertionError("Production tmux prefix not recognized")
        terminal.send(b"d")
        terminal.finish()
    except Exception:
        print("Synthetic production terminal tail:", repr(terminal.buffer[-1024:]), flush=True)
        raise
    finally:
        terminal.close()
    docker(*tmux, "has-session", "-t", "shell")
    terminal = Terminal(argv)
    try:
        wait_ready()
        terminal.send(b"printf '[%s]\\n' \"$AGYBOX_PTY_TEST\"\n")
        terminal.expect(b"[persisted]")
        terminal.send(b"exit\n")
        terminal.finish()
    finally:
        terminal.close()
    print("PASS: installed owner sudo/helper/Docker/tmux PTY, Unicode, resize, Ctrl-C, detach and shell state persistence", flush=True)


def assert_flat_package():
    package = (BASE / "active").resolve() / "agybox"
    assert all(p.is_file() and not p.is_symlink() for p in package.iterdir()), "Fixture modified the installed package"


def runtime_test():
    assert sys.dont_write_bytecode, "Run the Fedora fixture with python3 -B"
    assert_flat_package()
    sys.path.insert(0, str((BASE / "active").resolve()))
    from agybox.state import State
    from agybox.lifecycle import provision_box
    from agybox.auth import read_unlock_secret
    from agybox.resolver import _mount_label
    from agybox.runtime import verify_mount_contexts, inspect_managed, STOPPED
    from agybox.model import new_id
    from agybox.rebuild import rebuild_box
    from agybox.storage import private_root
    from agybox.network_lifecycle import stop_box

    with State.open(DATA) as state:
        image = state.connection.execute("SELECT value FROM settings WHERE key='image'").fetchone()[0]
        a = provision_box(DATA, state, "Fedora A", "synthetic-wg-001", image, cpus=1, memory_mib=256)
        b = provision_box(DATA, state, "Fedora B", "synthetic-wg-002", image, cpus=1, memory_mib=256)
        unlock = read_unlock_secret(DATA, a.id)
    assert_flat_package()
    assert "schema_version" in helper("status")
    print("PASS: fixture provisioning left installed package immutable and helper callable", flush=True)
    for box in (a, b):
        result = submit("offline-start", {"box": box.id})
        assert result["authentication"] == "ready", result
        verify_mount_contexts(DATA, box, running=True)
        docker("exec", "--user", "1000:1000", box.container, "/bin/sh", "-c",
               "printf synthetic > /workspace/canary; printf private > /home/agy/private")
    production_terminal(a)
    # The unmodified installed worker is tested on the supported host,
    # including restoration of explicit offline mode without VPN startup.
    from agybox.network_lifecycle import offline_record, verify_offline
    changed = submit("rename-file", {"box": a.id, "source": "canary", "target": "renamed-canary",
                                     "confirmed": True, "leave_stopped": False})
    assert changed["status"] == "committed" and changed["restart"][0]["offline"] is True, changed
    with State.open(DATA) as state:
        registered = state.get_box(a.id)
        assert offline_record(state, registered)
        verify_offline(DATA, state, registered)
    assert docker("exec", "--user", "1000:1000", a.container, "/bin/cat", "/workspace/renamed-canary").stdout == "synthetic"
    print("PASS: installed Fedora worker preserves explicit offline runtime and renamed data", flush=True)
    assert _mount_label(a) != _mount_label(b)
    # A deliberately unlabeled test-only bind in a different container
    # must not read the other box's private MCS category even as UID 0.
    # Matching owner UID, and separately root with DAC_OVERRIDE, exclude
    # ordinary Unix ownership as the reason for denial. The test-only
    # container receives an existing bind with NO relabel option.
    for user, extra in (("1000:1000", []), ("0:0", ["--cap-add", "DAC_OVERRIDE"])):
        name = "agybox-fedora-cross-label-" + new_id()
        foreign_id = docker("create", "--name", name, "--network", "none", "--user", user,
                            "--cap-drop", "ALL", *extra, "--read-only",
                            "--mount", f"type=bind,src={DATA / 'boxes' / a.id / 'home'},dst=/foreign,readonly",
                            "--entrypoint", "/bin/cat", image, "/foreign/private").stdout.strip()
        try:
            context = docker("inspect", "--format", "{{.ProcessLabel}}", foreign_id).stdout.strip()
            assert context.split(":", 3)[3] != _mount_label(a).split(":", 3)[3], context
            foreign = docker("start", "--attach", foreign_id, check=False)
            assert foreign.returncode != 0 and not foreign.stdout.strip() and "Permission denied" in foreign.stderr
        finally:
            docker("rm", "-f", foreign_id)
    assert docker("exec", "--user", "1000:1000", a.container, "/bin/cat", "/home/agy/private").stdout == "private"
    print("PASS: two actual distinct MCS categories and denied cross-label read", flush=True)
    for box in (a, b):
        submit("stop", {"box": box.id})
        assert inspect_managed(box) in STOPPED
    # Owner-side real file import into an enforcing SELinux guest.
    account = pwd.getpwnam(OWNER)
    source = SOURCES / "fixture.txt"
    source.write_text("host owner synthetic\n")
    os.chown(source, account.pw_uid, account.pw_gid)
    source.chmod(0o600)
    imported = submit("import", {"box": a.id, "scope": "files", "host": str(source),
                                  "target": "nested/fixture.txt", "replace": False,
                                  "confirmed": True, "leave_stopped": True})
    assert imported["status"] == "committed"
    target = DATA / "boxes" / a.id / "workspace/nested/fixture.txt"
    assert target.read_bytes() == source.read_bytes()
    label = os.getxattr(target, "security.selinux").rstrip(b"\0").decode()
    assert label == _mount_label(a), label
    # Actual independent destination transaction and label application.
    transfer = submit("transfer", {"source": a.id, "destinations": [b.id], "replace": [],
                                    "scope": "files", "paths": ["nested/fixture.txt"],
                                    "confirmed": True, "leave_stopped": True})
    assert transfer["destinations"][0]["status"] == "committed", transfer
    other = DATA / "boxes" / b.id / "workspace/nested/fixture.txt"
    assert other.read_bytes() == source.read_bytes()
    assert os.getxattr(other, "security.selinux").rstrip(b"\0").decode() == _mount_label(b)
    print("PASS: owner transfer and exact destination-specific labels on Btrfs", flush=True)
    with State.open(DATA) as state:
        rebuilt = rebuild_box(DATA, state, a.id, image, confirmed=True)
        new = state.get_box(a.id)
        assert new.container != a.container
        assert read_unlock_secret(DATA, a.id) == unlock
    assert target.read_bytes() == source.read_bytes()
    assert (DATA / "backups" / rebuilt["backup"] / "box" / "workspace/nested/fixture.txt").read_bytes() == source.read_bytes()
    submit("offline-start", {"box": a.id})
    verify_mount_contexts(DATA, new, running=True)
    assert docker("exec", "--user", "1000:1000", new.container, "/bin/cat", "/workspace/nested/fixture.txt").stdout == source.read_text()
    submit("stop", {"box": a.id})
    print("PASS: enforcing rebuild, untouched original backup, retained keyring secret", flush=True)
    assert_flat_package()
    return a.id, b.id, image


def main():
    assert sys.dont_write_bytecode, "Run the Fedora fixture with python3 -B"
    assert os.geteuid() == 0 and socket.gethostname() == "agybox-fedora-ci"
    assert Path("/sys/fs/selinux/enforce").read_text().strip() == "1"
    assert command("/usr/bin/findmnt", "-n", "-o", "FSTYPE", DATA).stdout.strip() == "btrfs"
    assert not BASE.exists()
    assert not Path("/usr/bin/docker").exists(), "Expected a fresh disposable guest"
    initial, = (SOURCES / "initial").glob("agy-box-*")
    # Test release-only upgrade independently of image identity; both
    # releases use the exact tested image. Rebuild tests exercise the box
    # generation change. Do not compile a second image inside the guest.
    version = hashlib.sha256(("ci-upgrade-" + initial.name).encode()).hexdigest()[:40]
    upgrade = SOURCES / "upgrade" / ("agy-box-" + version)
    assert initial != upgrade and initial.name != upgrade.name
    # The signed Fedora Cloud 43-1.6 image actually presents / as 0775
    # (run 46647449597). Prove production rejects that writable ancestor
    # without changing application files, then harden this disposable guest.
    # No production installer or owner host changes system permissions.
    root = Path("/").stat()
    if root.st_mode & 0o022:
        assert (root.st_uid, root.st_gid, root.st_mode & 0o7777) == (0, 0, 0o775), root
        refused = install(initial, check=False)
        assert refused.returncode and "Untrusted system path: / (uid=0, gid=0, mode=0775)" in refused.stderr, refused.stderr
        assert not BASE.exists() and not RULE.exists() and not Path("/usr/bin/docker").exists()
        print("PASS: production preflight rejected group-writable cloud root before setup", flush=True)
        Path("/").chmod(0o755)
        assert Path("/").stat().st_mode & 0o7777 == 0o755
        print("Prepared trusted root directory only inside disposable Fedora guest", flush=True)
    import shutil
    shutil.copytree(initial, upgrade, ignore=shutil.ignore_patterns("box-image.tar.gz"))
    os.link(initial / "box-image.tar.gz", upgrade / "box-image.tar.gz")
    manifest = json.loads((upgrade / "release.json").read_text())
    manifest["version"] = version
    (upgrade / "release.json").write_text(json.dumps(manifest, indent=2) + "\n")
    install(initial)
    assert active() == "releases/" + initial.name.removeprefix("agy-box-")
    assert RULE.stat().st_mode & 0o777 == 0o440
    assert "docker" not in command("/usr/bin/id", "-nG", OWNER).stdout.split()
    helper("startup")
    image = (BASE / "active" / "image.id").read_text().strip()
    descriptor = manifest["image"]
    assert image in (descriptor["id"], descriptor["manifest_id"]), image
    driver_status = dict(json.loads(docker("info", "--format", "{{json .DriverStatus}}").stdout) or [])
    if driver_status.get("driver-type") == "io.containerd.snapshotter.v1":
        assert image == descriptor["manifest_id"], image
    else:
        assert image == descriptor["id"], image
    assert (BASE / "active" / "image.id").read_text().strip() == image
    assert docker("image", "inspect", "--format", "{{.Id}}", image).stdout.strip() == image
    print("PASS: installed exact CI-tested image with native image-store identity", flush=True)
    a, b, registered_image = runtime_test()
    assert registered_image == image
    lock = BASE / "upgrade.lock"
    inode = lock.stat().st_ino
    before = state_data()
    secret = DATA / "secrets" / ("keyring-" + a)
    secret_digest = digest(secret)
    data_digest = digest(DATA / "boxes" / a / "workspace/nested/fixture.txt")
    unrelated = docker("create", "--network", "none", "--name", "agybox-fedora-unrelated-fixture", image).stdout.strip()
    daemon_before = docker("info", "--format", "{{json .SecurityOptions}}").stdout
    config_path = Path("/etc/docker/daemon.json")
    config_before = digest(config_path) if config_path.exists() else None

    with lock.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        blocked = install(upgrade, check=False)
        assert blocked.returncode and "Close agy-box" in blocked.stderr, blocked.stderr
        fcntl.flock(handle, fcntl.LOCK_UN)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        denied = helper("status", check=False)
        assert denied.get("code") == "UPDATE_BUSY", denied
    assert active() == "releases/" + initial.name.removeprefix("agy-box-")
    print("PASS: shared/exclusive lifetime races refuse without changing code", flush=True)

    install(initial)
    helper("startup")
    assert state_data() == before and digest(secret) == secret_digest
    install(upgrade)
    assert active() == "releases/" + upgrade.name.removeprefix("agy-box-")
    assert os.readlink(BASE / "previous") == "releases/" + initial.name.removeprefix("agy-box-")
    helper("startup")
    assert state_data() == before and digest(secret) == secret_digest
    assert digest(DATA / "boxes" / a / "workspace/nested/fixture.txt") == data_digest
    install(upgrade, "--rollback")
    helper("startup")
    assert active() == "releases/" + initial.name.removeprefix("agy-box-")
    assert state_data() == before
    assert lock.stat().st_ino == inode

    report = helper("doctor")
    assert report["selinux_enforcing"] is True and report["cgroup_v2"] is True
    assert len(report["boxes"]) == 2 and "host owner synthetic" not in json.dumps(report)
    print("PASS: actual diagnostics, reinstall, upgrade and rollback preserve state", flush=True)
    install(initial, "--uninstall")
    assert not RULE.exists() and not (BASE / "active").exists()
    assert lock.stat().st_ino == inode
    assert state_data() == before and digest(secret) == secret_digest
    assert docker("inspect", unrelated).returncode == 0
    install(initial)
    helper("startup")
    assert state_data() == before and digest(secret) == secret_digest
    assert lock.stat().st_ino == inode
    assert docker("info", "--format", "{{json .SecurityOptions}}").stdout == daemon_before
    assert (digest(config_path) if config_path.exists() else None) == config_before
    assert docker("inspect", unrelated).returncode == 0
    print("PASS: actual uninstall/reinstall, retained boxes and secrets, unrelated runtime and daemon unchanged", flush=True)


if __name__ == "__main__":
    main()
