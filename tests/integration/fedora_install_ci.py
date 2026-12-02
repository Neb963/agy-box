"""Run only in the signature-verified disposable Fedora guest."""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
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
    started = time.monotonic()
    result = command(source / "install.sh", "--owner", OWNER, *args, check=check, timeout=2100)
    print(f"Installer checkpoint: exit={result.returncode}; elapsed_ms={int((time.monotonic()-started)*1000)}", flush=True)
    return result


def docker(*args, **kw):
    return command("/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args, **kw)


def submit(name, p):
    started = time.monotonic()
    op = helper("submit", data={"command": name, "parameters": p})["operation"]
    print(f"Worker submitted: {name}; operation={op}", flush=True)
    last = None
    until = time.monotonic() + 180
    while time.monotonic() < until:
        status = helper("operation-status", op)
        if status["status"] != last:
            last = status["status"]
            print(f"Worker checkpoint: {name}; status={last}; elapsed_ms={int((time.monotonic()-started)*1000)}", flush=True)
        if status["status"] in ("committed", "failed", "rolled_back", "recovery_required"):
            # A terminal database status can precede process termination.
            result = command("/usr/bin/systemctl", "show", "agy-box-op-" + op + ".service",
                             "--property=ActiveState", check=False)
            if result.stdout.strip() in ("ActiveState=inactive", "ActiveState=failed", ""):
                if status["status"] != "committed":
                    result = status.get("result") or {}
                    failure = helper_failure(json.dumps({"ok": False, "code": result.get("code")}))
                    observed = command("/usr/bin/systemctl", "show", "agy-box-op-" + op + ".service",
                                       "--property=ActiveState,SubState,Result,ExecMainStatus", check=False, timeout=5)
                    print("Worker unit diagnostic:", repr(observed.stdout[:512]), flush=True)
                    raise AssertionError(f"Worker {name}: status={status['status']}, code={failure['code']}")
                return status["result"]
        time.sleep(.25)
    observed = command("/usr/bin/systemctl", "show", "agy-box-op-" + op + ".service",
                       "--property=ActiveState,SubState,Result,ExecMainStatus", check=False, timeout=5)
    print("Worker timeout diagnostic:", repr(observed.stdout[:512]), flush=True)
    raise RuntimeError(f"Worker did not settle: {name}; operation={op}; last_status={last}")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def distinct_image_fixture(source, destination, descriptor, version):
    """Guest-only image generation change; never part of the published candidate.

    Preserve every tested layer and alter only a synthetic config label.
    Rebuild both Docker/OCI metadata representations and content identities.
    The actual installer must load the new untagged payload and validate it.
    """
    def blob(identity):
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", identity)
        return "blobs/sha256/" + identity[7:]

    def encode(value):
        return json.dumps(value, separators=(",", ":")).encode("utf-8")

    def identity(raw):
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    old_config, old_manifest = blob(descriptor["id"]), blob(descriptor["manifest_id"])
    names = {old_config, old_manifest, "manifest.json", "index.json"}
    metadata = {}
    with tarfile.open(source, "r|gz") as archive:
        for item in archive:
            if item.name in names:
                assert item.isfile() and 0 < item.size <= 4 * 1024**2
                assert item.name not in metadata
                metadata[item.name] = archive.extractfile(item).read()
    assert set(metadata) == names
    assert identity(metadata[old_config]) == descriptor["id"]
    assert identity(metadata[old_manifest]) == descriptor["manifest_id"]
    config = json.loads(metadata[old_config])
    config["config"]["Labels"]["io.agy-box.ci-upgrade-fixture"] = version
    config_raw = encode(config)
    config_id = identity(config_raw)
    manifest = json.loads(metadata[old_manifest])
    assert manifest["config"]["digest"] == descriptor["id"]
    manifest["config"].update(digest=config_id, size=len(config_raw))
    manifest_raw = encode(manifest)
    manifest_id = identity(manifest_raw)
    legacy = json.loads(metadata["manifest.json"])
    assert len(legacy) == 1 and legacy[0]["Config"] == old_config and not legacy[0].get("RepoTags")
    legacy[0]["Config"] = blob(config_id)
    index = json.loads(metadata["index.json"])
    assert len(index["manifests"]) == 1 and index["manifests"][0]["digest"] == descriptor["manifest_id"]
    assert not index["manifests"][0].get("annotations")
    index["manifests"][0].update(digest=manifest_id, size=len(manifest_raw))
    replacements = {old_config: (blob(config_id), config_raw),
                    old_manifest: (blob(manifest_id), manifest_raw),
                    "manifest.json": ("manifest.json", encode(legacy)),
                    "index.json": ("index.json", encode(index))}
    assert config_id != descriptor["id"] and manifest_id != descriptor["manifest_id"]
    with tarfile.open(source, "r|gz") as archive, tarfile.open(destination, "w:gz", compresslevel=1) as output:
        for item in archive:
            if item.name in replacements:
                name, raw = replacements.pop(item.name)
                member = tarfile.TarInfo(name)
                member.size, member.mode = len(raw), 0o644
                output.addfile(member, io.BytesIO(raw))
            else:
                assert item.isfile() or item.isdir(), item.name
                output.addfile(item, archive.extractfile(item) if item.isfile() else None)
    assert not replacements
    return {"id": config_id, "manifest_id": manifest_id,
            "sha256": digest(destination), "size": destination.stat().st_size}


def make_upgrade_fixture(initial, upgrade, version):
    shutil.copytree(initial, upgrade, ignore=shutil.ignore_patterns("box-image.tar.gz"))
    release = json.loads((initial / "release.json").read_text())
    release["version"] = version
    release["image"] = distinct_image_fixture(initial / "box-image.tar.gz", upgrade / "box-image.tar.gz",
                                              release["image"], version)
    (upgrade / "release.json").write_text(json.dumps(release, indent=2) + "\n")
    return release


def registered_image():
    with sqlite3.connect(DATA / "state.sqlite") as conn:
        return conn.execute("SELECT value FROM settings WHERE key='image'").fetchone()[0]


def verify_installed_image(descriptor):
    image = (BASE / "active" / "image.id").read_text().strip()
    assert image in (descriptor["id"], descriptor["manifest_id"]), image
    driver_status = dict(json.loads(docker("info", "--format", "{{json .DriverStatus}}").stdout) or [])
    expected = descriptor["manifest_id"] if driver_status.get("driver-type") == "io.containerd.snapshotter.v1" else descriptor["id"]
    assert image == expected, image
    assert docker("image", "inspect", "--format", "{{.Id}}", image).stdout.strip() == image
    assert registered_image() == image
    return image


def verify_upgrade_interlocks(upgrade, box):
    from agybox.journal import record_intent
    from agybox.locking import admission_lock, box_locks
    from agybox.model import new_id
    from agybox.state import State
    from agybox.supervisor import unit, validate_request

    original = active()
    # The installer must refuse a still-active service even before that
    # service acquires a shared lifetime lock. This synthetic unit has no
    # operation row, so the systemd check is tested independently.
    name = unit(new_id())
    command("/usr/bin/systemd-run", "--unit=" + name, "--property=Type=exec",
            "--property=KillMode=control-group", "/usr/bin/sleep", "120")
    try:
        refused = install(upgrade, check=False)
        assert refused.returncode and "operation service is active" in refused.stderr
        assert active() == original and not (BASE / "releases" / upgrade.name.removeprefix("agy-box-")).exists()
    finally:
        command("/usr/bin/systemctl", "stop", name)
    # A real durable typed launch intent with no launched worker must also
    # block activation. Reconcile through the installed older release.
    verb, boxes, parameters = validate_request({"command": "stop", "parameters": {"box": box}})
    with State.open(DATA) as state, box_locks(DATA / "locks", boxes), admission_lock(DATA / "locks"), state.transaction():
        operation = record_intent(state, verb, boxes, {"worker_request": {
            "version": 1, "command": verb, "parameters": parameters}})
    refused = install(upgrade, check=False)
    assert refused.returncode and "Recover outstanding operations" in refused.stderr
    assert active() == original and not (BASE / "releases" / upgrade.name.removeprefix("agy-box-")).exists()
    helper("startup")
    assert helper("operation-status", operation)["status"] == "rolled_back"
    assert helper("status")["pending_operations"] == 0
    print("PASS: actual installer refuses active service and unresolved launch intent; installed release reconciles", flush=True)


def active():
    return os.readlink(BASE / "active")


def state_data():
    with sqlite3.connect(DATA / "state.sqlite") as conn:
        return conn.execute("SELECT id,container,name,relay FROM boxes ORDER BY id").fetchall()


def wait_tmux(terminal, tmux, arguments, expected, *, description, timeout, marker=None):
    # A registered tmux client is not necessarily accepting raw input yet.
    # Require a fresh redraw marker when attaching, not just a key table.
    last = "not attempted"
    started = time.monotonic()

    def probe(remaining):
        nonlocal last
        if marker is not None:
            if not terminal.input_ready():
                last = "outer PTY not raw"
                return False
            if marker not in terminal.buffer:
                last = "redraw marker absent"
                return False
        try:
            result = docker(*tmux, *arguments, check=False, timeout=min(10, remaining))
        except subprocess.TimeoutExpired:
            last = "probe timeout"
            return False
        last = f"probe exit={result.returncode}" if result.returncode else "unexpected response"
        return result.returncode == 0 and result.stdout.strip() in expected

    try:
        terminal.wait_until(probe, description=description, timeout=timeout)
    except AssertionError as error:
        raise AssertionError(f"{error}; last tmux probe: {last}") from None
    print(f"PTY checkpoint: {description}; elapsed_ms={int((time.monotonic()-started)*1000)}", flush=True)


def foreground_state(output, shell_pid):
    """Classify the actual controlling TTY's foreground process group.

    Only process metadata from the synthetic container, never argv/env.
    """
    rows = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) != 6:
            continue
        try:
            pid, ppid, pgid, tpgid = map(int, fields[:4])
        except ValueError:
            continue
        rows.append((pid, ppid, pgid, tpgid, fields[4], fields[5]))
    shells = [row for row in rows if row[0] == shell_pid and row[5] == "bash" and not row[4].startswith("Z")]
    if len(shells) != 1:
        return "shell-missing"
    _, _, group, foreground, _, _ = shells[0]
    if foreground <= 0 or group <= 0:
        return "no-controlling-tty"
    sleeps = [row for row in rows if row[1] == shell_pid and row[5] == "sleep" and not row[4].startswith("Z")]
    if foreground == group and not sleeps:
        return "shell"
    if foreground != group and any(row[2] == row[3] == foreground for row in sleeps):
        return "sleep"
    return "other-foreground"


def wait_foreground(terminal, box, shell_pid, expected, *, description, timeout=60):
    last = "not attempted"
    started = time.monotonic()

    def probe(remaining):
        nonlocal last
        try:
            result = docker("exec", "--user", "1000:1000", box.container,
                            "/usr/bin/ps", "-eo", "pid=,ppid=,pgid=,tpgid=,stat=,comm=",
                            check=False, timeout=min(10, remaining))
        except subprocess.TimeoutExpired:
            last = "probe timeout"
            return False
        last = foreground_state(result.stdout, shell_pid) if result.returncode == 0 else f"probe exit={result.returncode}"
        return last == expected

    try:
        terminal.wait_until(probe, description=description, timeout=timeout)
    except AssertionError as error:
        raise AssertionError(f"{error}; foreground={last}; shell_pid={shell_pid}") from None
    print(f"PTY checkpoint: {description}; foreground={last}; shell_pid={shell_pid}; elapsed_ms={int((time.monotonic()-started)*1000)}", flush=True)


def terminal_debug(terminal, tmux, box, stage, shell_pid):
    # Only called inside the disposable synthetic guest. Keep output bounded;
    # no environment, command arguments, credential files or raw Docker inspect.
    terminal.drain_tail()
    print("PTY failure:", json.dumps({"stage": stage, "shell_pid": shell_pid,
          "exit": terminal.poll(), "eof": terminal.eof, "input_flags": terminal.input_flags(),
          "buffer_bytes": len(terminal.buffer)}), flush=True)
    print("Synthetic PTY tail:", repr(terminal.buffer[-1536:]), flush=True)
    for name, args in (
        ("container", ("inspect", "--format", "{{.State.Status}} {{.State.Pid}}", box.container)),
        ("clients", (*tmux, "list-clients", "-F", "#{client_pid} #{client_key_table} #{client_session}")),
        ("pane", (*tmux, "display-message", "-p", "-t", "shell:0.0", "#{pane_pid} #{pane_current_command} #{session_attached}")),
    ):
        try:
            result = docker(*args, check=False, timeout=5)
            print(f"PTY diagnostic {name}: exit={result.returncode}, output={result.stdout[:256]!r}", flush=True)
        except (OSError, subprocess.TimeoutExpired):
            print(f"PTY diagnostic {name}: unavailable", flush=True)
    if shell_pid is not None:
        try:
            result = docker("exec", "--user", "1000:1000", box.container,
                            "/usr/bin/ps", "-eo", "pid=,ppid=,pgid=,tpgid=,stat=,comm=", check=False, timeout=5)
            state = foreground_state(result.stdout, shell_pid) if result.returncode == 0 else "unavailable"
            print(f"PTY diagnostic foreground: {state}", flush=True)
        except (OSError, subprocess.TimeoutExpired):
            print("PTY diagnostic foreground: unavailable", flush=True)


def production_terminal(box):
    from pty_driver import Terminal
    argv = ["/usr/sbin/runuser", "-u", OWNER, "--", "/usr/bin/sudo", "-n",
            str(BASE / "helper"), "terminal", box.id, "shell", "", "offline"]
    tmux = ["exec", "--user", "1000:1000", box.container, "/usr/bin/tmux",
            "-S", "/run/agy-box/tmux.sock"]
    print("PTY versions: Docker " + docker("version", "--format", "{{.Server.Version}}").stdout.strip()
          + "; " + docker(*tmux, "-V").stdout.strip(), flush=True)
    prompt = b"[agy-ci-ready] "
    shell_pid = None
    stage = "first attachment"
    terminal = Terminal(argv)

    def wait_ready(marker):
        wait_tmux(terminal, tmux, ("list-clients", "-t", "shell", "-F", "#{client_key_table}"), {"root"},
                  description=stage, timeout=120, marker=marker)

    try:
        # The initial prompt comes from the clean image's ordinary login shell.
        wait_ready(b"/workspace$ ")
        stage = "shell identity and Unicode"
        # Split every expected marker so echoed input cannot satisfy it.
        terminal.send(("export AGYBOX_PTY_TEST=persisted; unset PROMPT_COMMAND; PS1='[agy-ci-''ready] '; "
                       "printf '[%s:%s]\\n' agy-ci-shell \"$$\"; printf '[%s:%s]\\n' marker 'snowman=\u2603'\n").encode("utf-8"))
        terminal.expect(b"[marker:snowman=\xe2\x98\x83]")
        terminal.expect(prompt)
        pids = set(re.findall(rb"\[agy-ci-shell:([1-9][0-9]{0,9})\]", terminal.buffer))
        assert len(pids) == 1, "Could not verify one interactive shell PID"
        shell_pid = int(pids.pop())
        wait_foreground(terminal, box, shell_pid, "shell", description=stage)
        stage = "resize"
        terminal.resize(37, 111)
        wait_tmux(terminal, tmux, ("display-message", "-p", "-t", "shell:0.0", "#{window_height} #{window_width}"),
                  {"36 111", "37 111"}, description=stage, timeout=60)
        stage = "foreground sleep"
        # No printed readiness marker before sleep has actually become the
        # foreground job. Do not queue commands into an interrupting shell.
        terminal.send(b"sleep 300 && printf '[%s]\\n' unwanted\n")
        wait_foreground(terminal, box, shell_pid, "sleep", description=stage)
        stage = "SIGINT return to shell"
        terminal.send(b"\x03")
        wait_foreground(terminal, box, shell_pid, "shell", description=stage)
        terminal.expect(prompt)
        assert b"[unwanted]" not in terminal.buffer
        stage = "verify SIGINT exit status"
        terminal.send(b"printf '[%s:%s]\\n' agy-ci-interrupted \"$?\"\n")
        terminal.expect(b"[agy-ci-interrupted:130]")
        terminal.expect(prompt)
        assert b"[unwanted]" not in terminal.buffer
        wait_foreground(terminal, box, shell_pid, "shell", description=stage)
        assert docker(*tmux, "show-options", "-gv", "set-clipboard").stdout.strip() == "off"
        assert docker(*tmux, "show-options", "-gv", "allow-passthrough").stdout.strip() == "off"
        stage = "detach"
        terminal.send(b"\x02")
        wait_tmux(terminal, tmux, ("list-clients", "-t", "shell", "-F", "#{client_key_table}"), {"prefix"},
                  description="tmux prefix", timeout=60)
        terminal.send(b"d")
        terminal.finish()
        print("PTY checkpoint: detach; exit=0", flush=True)
    except Exception:
        terminal_debug(terminal, tmux, box, stage, shell_pid)
        raise
    finally:
        terminal.close()
    docker(*tmux, "has-session", "-t", "shell")
    terminal = Terminal(argv)
    try:
        stage = "reattachment redraw"
        wait_ready(prompt)
        wait_foreground(terminal, box, shell_pid, "shell", description=stage)
        stage = "same shell persistence"
        terminal.send(b"printf '[%s:%s:%s]\\n' agy-ci-retained \"$$\" \"$AGYBOX_PTY_TEST\"\n")
        terminal.expect(f"[agy-ci-retained:{shell_pid}:persisted]".encode("ascii"))
        terminal.expect(prompt)
        wait_foreground(terminal, box, shell_pid, "shell", description=stage)
        stage = "exit retained shell"
        terminal.send(b"exit\n")
        terminal.finish()
        print("PTY checkpoint: retained shell exited normally", flush=True)
    except Exception:
        terminal_debug(terminal, tmux, box, stage, shell_pid)
        raise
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


def cold_desktop():
    # Add desktop coexistence and observation tools only to the disposable
    # guest, after the production installer has resolved its dependencies.
    command("/usr/bin/dnf", "-y", "--setopt=install_weak_deps=False", "install",
            "gtk4", "xdotool", "xorg-x11-server-Xvfb", "xorg-x11-xauth",
            "dbus-daemon", "dejavu-sans-mono-fonts", timeout=600)
    for version in ("3.0", "4.0"):
        assert Path(f"/usr/lib64/girepository-1.0/Gdk-{version}.typelib").is_file()
    print("Cold desktop packages:", command("/usr/bin/rpm", "-q", "gtk3", "gtk4", "vte291", "python3-gobject").stdout.strip(), flush=True)
    assert state_data() == []
    expected = (BASE / "active").resolve().name + ":" + Path("/proc/sys/kernel/random/boot_id").read_text().strip() + ":" + (BASE / "active" / "image.id").read_text().strip()

    def ready():
        connection = sqlite3.connect(f"file:{DATA / 'state.sqlite'}?mode=ro", uri=True, timeout=2)
        try:
            row = connection.execute("SELECT value FROM settings WHERE key='startup-ready'").fetchone()
            return row is not None and row[0] == expected
        finally:
            connection.close()

    assert not ready(), "Startup was already executed before desktop launch"
    argv = ["/usr/sbin/runuser", "-u", OWNER, "--", "/usr/bin/xvfb-run", "-a",
            "/usr/bin/dbus-run-session", "--", "/usr/bin/python3", "-I", "-B", "-u",
            str(Path(__file__).with_name("fedora_cold_launch_ci.py"))]
    # File-backed bounded diagnostic tail avoids pipe backpressure. The
    # readiness handshake is test-only, outside the installed application.
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=output, stderr=output,
                                   text=True, start_new_session=True)
        try:
            deadline = time.monotonic() + 220
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise AssertionError(f"Cold desktop fixture exited {process.returncode} before readiness")
                if ready():
                    process.stdin.write("ready\n")
                    process.stdin.flush()
                    process.stdin.close()
                    break
                time.sleep(1)
            else:
                raise AssertionError("No boot-bound startup readiness from cold desktop")
            assert process.wait(timeout=60) == 0, "Cold desktop window/empty-state verification failed"
        finally:
            if not process.stdin.closed:
                process.stdin.close()
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=10)
            output.seek(0, os.SEEK_END)
            output.seek(max(0, output.tell() - 8192))
            print(output.read().decode("utf-8", errors="replace"), flush=True)
    assert ready() and state_data() == [] and helper("status")["pending_operations"] == 0
    # The application exited and released its lifetime lock before any
    # provisioning or upgrade work begins.
    with (BASE / "upgrade.lock").open("rb") as lock:
        deadline = time.monotonic() + 60
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                assert time.monotonic() < deadline, "Cold desktop or startup helper retained lifetime lock"
                time.sleep(1)
    print("PASS: real desktop-entry process completed first launch on empty state with GTK3/GTK4 coinstalled", flush=True)


def main():
    assert sys.dont_write_bytecode, "Run the Fedora fixture with python3 -B"
    assert os.geteuid() == 0 and socket.gethostname() == "agybox-fedora-ci"
    assert Path("/sys/fs/selinux/enforce").read_text().strip() == "1"
    assert command("/usr/bin/findmnt", "-n", "-o", "FSTYPE", DATA).stdout.strip() == "btrfs"
    assert not BASE.exists()
    assert not Path("/usr/bin/docker").exists(), "Expected a fresh disposable guest"
    initial, = (SOURCES / "initial").glob("agy-box-*")
    # Derive a guest-only synthetic upgrade from the exact candidate layers.
    # The published candidate remains the unchanged original tested archive.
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
    manifest = json.loads((initial / "release.json").read_text())
    install(initial)
    assert active() == "releases/" + initial.name.removeprefix("agy-box-")
    assert RULE.stat().st_mode & 0o777 == 0o440
    assert "docker" not in command("/usr/bin/id", "-nG", OWNER).stdout.split()
    cold_desktop()
    image = verify_installed_image(manifest["image"])
    print("PASS: installed exact CI-tested image with native image-store identity", flush=True)
    a, b, runtime_image = runtime_test()
    assert runtime_image == image
    print("Preparing guest-only distinct-image upgrade fixture", flush=True)
    started = time.monotonic()
    upgraded = make_upgrade_fixture(initial, upgrade, version)
    print("Upgrade fixture checkpoint:", json.dumps({"config": upgraded["image"]["id"],
          "manifest": upgraded["image"]["manifest_id"], "bytes": upgraded["image"]["size"],
          "elapsed_ms": int((time.monotonic()-started)*1000)}), flush=True)
    for candidate_id in (upgraded["image"]["id"], upgraded["image"]["manifest_id"]):
        assert docker("image", "inspect", candidate_id, check=False).returncode != 0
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
    verify_upgrade_interlocks(upgrade, a)

    install(initial)
    helper("startup")
    assert state_data() == before and digest(secret) == secret_digest
    install(upgrade)
    assert active() == "releases/" + upgrade.name.removeprefix("agy-box-")
    assert os.readlink(BASE / "previous") == "releases/" + initial.name.removeprefix("agy-box-")
    helper("startup")
    new_image = verify_installed_image(upgraded["image"])
    assert new_image != image
    assert docker("image", "inspect", "--format", '{{index .Config.Labels "io.agy-box.ci-upgrade-fixture"}}', new_image).stdout.strip() == version
    assert docker("image", "inspect", "--format", "{{json .RootFS.Layers}}", new_image).stdout == docker("image", "inspect", "--format", "{{json .RootFS.Layers}}", image).stdout
    assert state_data() == before and digest(secret) == secret_digest
    assert digest(DATA / "boxes" / a / "workspace/nested/fixture.txt") == data_digest
    print("PASS: distinct immutable image loaded and registered; original box generations/data retained", flush=True)
    install(upgrade, "--rollback")
    helper("startup")
    assert active() == "releases/" + initial.name.removeprefix("agy-box-")
    assert verify_installed_image(manifest["image"]) == image
    assert state_data() == before and digest(secret) == secret_digest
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
