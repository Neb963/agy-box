#!/usr/bin/python3 -I
"""Fedora 43 release installer. No box-data deletion or runtime reconfiguration."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

BASE = Path("/opt/agy-box")
DATA = Path("/var/lib/agy-box")
RULE = Path("/etc/sudoers.d/90-agy-box")
DESKTOP = Path("/usr/share/applications/io.agybox.Manager.desktop")
SOURCE = Path(__file__).resolve().parent
ENV = {"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8", "LC_ALL": "C", "HOME": "/",
       "DOCKER_HOST": "unix:///var/run/docker.sock"}
VERSION = re.compile(r"[0-9a-f]{40}", re.ASCII)
IMAGE_ARCHIVE = "box-image.tar.gz"
IMAGE_LIMIT = 1024 * 1024**2
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)
FILES = {"install.sh", "install.py", "Dockerfile", ".dockerignore", "README.md", "SPEC.md",
         "docs/host-baseline.md", "docs/native-login-probe.md", "docs/owner-acceptance.md",
         "bin/agy-box", "bin/agy-box-helper", "bin/agy-box-worker",
         "container/auth_session.py", "container/parser.py", "container/listing.py",
         "container/terminal.py", "container/tmux.conf"}
PACKAGES = ("iproute", "wireguard-tools", "nftables", "rsync", "sudo", "python3",
            "python3-gobject", "gtk3", "vte291", "ca-certificates", "systemd",
            "container-selinux", "policycoreutils", "libselinux-utils", "gobject-introspection",
            "util-linux")


class InstallError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise InstallError(message)


def command(args, *, check=True, timeout=60, capture=True):
    try:
        result = subprocess.run(args, env=ENV, cwd="/", stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE if capture else None,
                                stderr=subprocess.DEVNULL if capture else None,
                                timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise InstallError("Required system command unavailable or timed out: " + Path(args[0]).name) from None
    if check and result.returncode:
        raise InstallError("System command failed: " + Path(args[0]).name)
    return result


def trusted(path, *, directory=False, mode=None, system_ancestor=False):
    info = path.lstat()
    require(info.st_uid == 0 and (info.st_gid == 0 or (system_ancestor and directory))
            and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            and not info.st_mode & 0o022 and (directory or info.st_nlink == 1)
            and (mode is None or stat.S_IMODE(info.st_mode) == mode),
            f"Untrusted system path: {path} (uid={info.st_uid}, gid={info.st_gid}, mode={stat.S_IMODE(info.st_mode):04o})")
    return info


def ancestors(path):
    for p in (*reversed(path.parents), path):
        # Outside the application tree, a nonzero owning group is harmless
        # when neither group nor other has write permission. The installed
        # tree and all fixed files still require exact root:root ownership.
        trusted(p, directory=True, system_ancestor=p != BASE and BASE not in p.parents)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(path, raw, mode):
    fd, name = tempfile.mkstemp(prefix=".agy-box-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def previous_bytes(path):
    if not path.exists() and not path.is_symlink():
        return None
    trusted(path)
    require(path.stat().st_size <= 2 * 1024 * 1024, "Unexpected installed file size.")
    return path.read_bytes(), stat.S_IMODE(path.stat().st_mode)


def restore_file(path, previous):
    if previous is None:
        path.unlink(missing_ok=True)
        sync_dir(path.parent)
    else:
        atomic(path, *previous)


def owner(value):
    if value is None:
        value = os.environ.get("SUDO_UID", "")
        require(value.isdecimal(), "Run sudo as the intended owner, or specify --owner USER.")
        value = int(value)
    try:
        entry = pwd.getpwuid(value) if isinstance(value, int) else pwd.getpwnam(value)
    except KeyError:
        raise InstallError("Unknown owner account.") from None
    require(entry.pw_uid != 0 and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,63}", entry.pw_name),
            "Select one non-root local account with a supported username.")
    return entry


def platform_preflight():
    release = platform.freedesktop_os_release()
    require(release.get("ID") == "fedora" and release.get("VERSION_ID") == "43"
            and platform.machine() == "x86_64", "Unsupported host: require Fedora 43 x86-64.")
    require(Path("/sys/fs/selinux/enforce").read_text().strip() == "1",
            "SELinux must remain enforcing.")
    require(Path("/run/systemd/system").is_dir() and Path("/sys/fs/cgroup/cgroup.controllers").is_file(),
            "Require systemd and cgroups v2.")
    for p in (Path("/opt"), Path("/var/lib"), RULE.parent, DESKTOP.parent.parent):
        ancestors(p)
    if DESKTOP.parent.exists() or DESKTOP.parent.is_symlink():
        ancestors(DESKTOP.parent)
    for p in (Path("/var/lib"), Path("/opt")):
        disk = shutil.disk_usage(p)
        require(disk.free >= max(2 * 1024**3, disk.total // 20), "Insufficient free space for installation.")


def daemon():
    raw = command(["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "info", "--format",
                   "{{json .SecurityOptions}}\n{{json .CgroupVersion}}\n{{json .DockerRootDir}}"]).stdout
    try:
        options, cg, root = [json.loads(x) for x in raw.splitlines()]
        names = {x.split(",")[0] for x in options}
        require(cg == "2" and "name=selinux" in names
                and "name=seccomp,profile=builtin" in options
                and not names & {"name=rootless", "name=userns"},
                "Existing Docker is incompatible: require rootful cgroups v2, builtin seccomp and SELinux labels. No daemon settings were changed.")
        disk = shutil.disk_usage(root)
        require(disk.free >= max(2 * 1024**3, disk.total // 20),
                "Docker backing filesystem has insufficient free space.")
    except (ValueError, TypeError, AttributeError, OSError):
        raise InstallError("Could not verify existing Docker compatibility.") from None


def dependencies():
    docker_exists = Path("/usr/bin/docker").exists()
    if docker_exists:
        daemon()
    else:
        require(not Path("/usr/bin/dockerd").exists() and not Path("/var/run/docker.sock").exists(),
                "An incomplete Docker installation exists. Repair it before setup; it will not be replaced.")
        # Do not replace an already-installed nonstandard Docker distribution.
        for package in ("moby-engine", "docker-ce", "docker-ce-cli", "docker-cli"):
            require(command(["/usr/bin/rpm", "-q", package], check=False).returncode != 0,
                    "An incomplete Docker installation exists. Repair it before setup.")
    packages = PACKAGES if docker_exists else (*PACKAGES, "moby-engine", "docker-cli")
    missing = [p for p in packages if command(["/usr/bin/rpm", "-q", p], check=False).returncode]
    if missing:
        print("Installing declared missing Fedora packages.", flush=True)
        command(["/usr/bin/dnf", "-y", "--setopt=install_weak_deps=False", "install", *missing],
                timeout=1800, capture=False)
    if not docker_exists:
        command(["/usr/bin/systemctl", "enable", "--now", "docker.service"], timeout=120)
    daemon()
    DESKTOP.parent.mkdir(mode=0o755, exist_ok=True)
    ancestors(DESKTOP.parent)
    command(["/usr/bin/python3", "-I", "-c",
             "import gi; gi.require_version('Gtk','3.0'); gi.require_version('Vte','2.91'); from gi.repository import Gtk,Vte"])
    for executable in ("/usr/bin/docker", "/usr/sbin/ip", "/usr/bin/wg", "/usr/sbin/nft",
                       "/usr/bin/rsync", "/usr/bin/sudo", "/usr/sbin/visudo", "/usr/bin/systemctl",
                       "/usr/bin/systemd-run", "/usr/bin/unshare"):
        require(os.access(executable, os.X_OK), "Missing declared dependency: " + executable)


@contextmanager
def exclusive():
    ancestors(BASE.parent)
    try:
        BASE.mkdir(mode=0o755)
        sync_dir(BASE.parent)
    except FileExistsError:
        pass
    trusted(BASE, directory=True, mode=0o755)
    path = BASE / "upgrade.lock"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    except FileExistsError:
        pass
    else:
        os.fchmod(fd, 0o644)
        os.fsync(fd)
        os.close(fd)
        sync_dir(BASE)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                and stat.S_IMODE(info.st_mode) == 0o644 and info.st_nlink == 1,
                "Invalid installed lifetime lock.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise InstallError("Close agy-box and let operations finish, then retry.") from None
        yield
    finally:
        os.close(fd)


def check_idle():
    if DATA.exists() or DATA.is_symlink():
        trusted(DATA, directory=True, mode=0o700)
        db = DATA / "state.sqlite"
        for suffix in ("", "-journal", "-wal", "-shm"):
            p = Path(str(db) + suffix)
            if p.exists() or p.is_symlink():
                trusted(p, mode=0o600)
        if db.exists():
            try:
                with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2) as conn:
                    pending = conn.execute("SELECT count(*) FROM operations WHERE status IN ('intent','active','recovery_required')").fetchone()[0]
                require(pending == 0, "Recover outstanding operations in the installed release before changing it.")
            except sqlite3.Error:
                raise InstallError("Cannot verify the installed journal; recover with the compatible release first.") from None
    # A durable launch intent or a still-active service must block even if
    # a worker has not yet opened the shared lifetime lock.
    units = command(["/usr/bin/systemctl", "list-units", "agy-box-op-*.service", "--all",
                     "--state=activating,active,deactivating,reloading", "--no-legend", "--plain"]).stdout
    require(not units.strip(), "An agy-box operation service is active; let it finish.")


def manifest(source):
    raw = (source / "release.json").read_bytes()
    require(len(raw) <= 1024 * 1024, "Invalid release manifest.")
    try:
        value = json.loads(raw)
        version, files = value["version"], value["files"]
        require(type(version) is str and VERSION.fullmatch(version) and type(files) is dict,
                "Invalid release manifest.")
        require(FILES.issubset(files) and 1 <= len(files) <= 256, "Release is incomplete.")
        for name, digest in files.items():
            require((name in FILES or re.fullmatch(r"agybox/[a-zA-Z0-9_]+\.py", name))
                    and type(digest) is str and re.fullmatch(r"[0-9a-f]{64}", digest),
                    "Invalid release path or checksum.")
        require("agybox/__init__.py" in files and "agybox/helper.py" in files
                and "agybox/gui.py" in files and "agybox/worker.py" in files,
                "Release package missing.")
        return version, files, raw
    except (KeyError, ValueError, TypeError):
        raise InstallError("Invalid release manifest.") from None


def image_descriptor(raw):
    """The trusted release contains the exact CI-tested Docker image."""
    try:
        image = json.loads(raw)["image"]
        require(type(image) is dict and set(image) in ({"id", "sha256", "size"}, {"id", "manifest_id", "sha256", "size"})
                and type(image["id"]) is str and IMAGE_ID.fullmatch(image["id"])
                and ("manifest_id" not in image or (type(image["manifest_id"]) is str
                     and IMAGE_ID.fullmatch(image["manifest_id"]) and image["manifest_id"] != image["id"]))
                and type(image["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", image["sha256"])
                and type(image["size"]) is int and 0 < image["size"] <= IMAGE_LIMIT,
                "Invalid bundled image descriptor.")
        return image
    except (KeyError, TypeError, ValueError):
        raise InstallError("This archive does not contain a verified box image. Use the complete verified CI candidate.") from None


def image_candidates(descriptor):
    # Old releases remain rollback-readable; new ones bind both exact digests.
    return ((descriptor["id"], descriptor["manifest_id"]) if "manifest_id" in descriptor
            else (descriptor["id"],))


def stage_image(source, stage, descriptor):
    """Copy from a pinned regular file into the trusted stage while hashing.

    Never feed owner-mutable bytes or an arbitrary user-selected archive to
    the root Docker daemon. The staged archive is temporary, not installed.
    """
    src = source / IMAGE_ARCHIVE
    dst = stage / IMAGE_ARCHIVE
    require(shutil.disk_usage(stage).free >= descriptor["size"] + 128 * 1024**2,
            "Insufficient space to stage the bundled box image.")
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_size == descriptor["size"],
                "Bundled box image size or type differs from the manifest.")
        digest = hashlib.sha256()
        copied = 0
        with os.fdopen(fd, "rb", closefd=False) as stream, dst.open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            while chunk := stream.read(1024 * 1024):
                copied += len(chunk)
                require(copied <= descriptor["size"], "Bundled image changed while staging.")
                digest.update(chunk)
                output.write(chunk)
            require(copied == descriptor["size"] and digest.hexdigest() == descriptor["sha256"],
                    "Bundled box image checksum mismatch.")
            output.flush()
            os.fsync(output.fileno())
        sync_dir(stage)
    finally:
        os.close(fd)
    return dst


def stage_release(source, destination, files, raw):
    destination.mkdir(mode=0o755)
    for name, expected in files.items():
        src = source / name
        # The archive was extracted by the owner. Read only the fixed
        # allowlisted files, and copy bytes into a new root-owned directory.
        for parent in src.parents:
            if parent == source.parent:
                break
            require(not parent.is_symlink() and parent.is_dir(), "Release contains unsafe directories.")
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and 0 <= info.st_size <= 4 * 1024 * 1024,
                    "Invalid release file: " + name)
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw_file = stream.read(4 * 1024 * 1024 + 1)
            require(hashlib.sha256(raw_file).hexdigest() == expected, "Release checksum mismatch: " + name)
        finally:
            os.close(fd)
        dst = destination / name
        dst.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        # Parent permissions must be explicit, even under restrictive umask.
        for parent in dst.parents:
            if parent == destination.parent:
                break
            parent.chmod(0o755)
        atomic(dst, raw_file, 0o755 if name.startswith("bin/") or name == "install.sh" else 0o644)
    atomic(destination / "release.json", raw, 0o644)
    sync_dir(destination)


def active_target(name):
    path = BASE / name
    if not path.exists() and not path.is_symlink():
        return None
    info = path.lstat()
    require(stat.S_ISLNK(info.st_mode) and info.st_uid == info.st_gid == 0,
            "Invalid installed release pointer.")
    target = os.readlink(path)
    require(re.fullmatch(r"releases/[0-9a-f]{40}", target) is not None,
            "Invalid installed release pointer.")
    trusted(BASE / target, directory=True)
    return target


def link(name, target):
    path = BASE / name
    if target is None:
        path.unlink(missing_ok=True)
    else:
        temp = BASE / (".link-" + secrets.token_hex(12))
        temp.symlink_to(target)
        try:
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    sync_dir(BASE)


def inspect_image(value):
    require(type(value) is str and IMAGE_ID.fullmatch(value), "Invalid bundled image ID.")
    result = command(["/usr/bin/docker", "--host", "unix:///var/run/docker.sock",
                      "image", "inspect", "--format", "{{json .Id}}\n{{json .Config.Labels}}\n{{json .Os}}\n{{json .Architecture}}",
                      value], check=False)
    if result.returncode:
        return False
    try:
        identity, labels, system, architecture = [json.loads(x) for x in result.stdout.splitlines()]
        require(identity == value and type(labels) is dict and labels.get("io.agy-box.image") == "true"
                and system == "linux" and architecture == "amd64",
                "Bundled image identity, platform or manager label differs.")
    except (ValueError, TypeError, AttributeError):
        raise InstallError("Could not verify the bundled Docker image.") from None
    return True


def load_image(source, stage, descriptor, *, expected=None):
    candidates = image_candidates(descriptor)
    if expected is not None:
        require(expected in candidates, "Installed image identity differs.")
        candidates = (expected,)
    archive = stage_image(source, stage, descriptor)
    try:
        value = next((identity for identity in candidates if inspect_image(identity)), None)
        if value is None:
            print("Loading the CI-tested Ubuntu box image.", flush=True)
            result = command(["/usr/bin/docker", "--host", "unix:///var/run/docker.sock",
                              "image", "load", "--input", str(archive)], check=False, timeout=1200)
            require(result.returncode == 0,
                    "Docker could not load the verified box image. Check daemon storage and Diagnostics; previous release retained.")
            value = next((identity for identity in candidates if inspect_image(identity)), None)
        require(value is not None, "The exact CI-tested image is unavailable after load. Expected: "
                + ", ".join(candidates))
        atomic(stage / "image.id", (value + "\n").encode("ascii"), 0o644)
        print("Verified installed image: " + value, flush=True)
    finally:
        archive.unlink(missing_ok=True)
        sync_dir(stage)


def validate_release(path, *, image=True):
    trusted(path, directory=True)
    version, files, raw = manifest(path)
    for name, digest in files.items():
        p = path / name
        ancestors(p.parent)
        trusted(p)
        require(hashlib.sha256(p.read_bytes()).hexdigest() == digest, "Installed release checksum mismatch: " + name)
    if image:
        trusted(path / "image.id", mode=0o644)
        image_id = (path / "image.id").read_text().strip()
        require(image_id in image_candidates(image_descriptor(raw)) and inspect_image(image_id),
                "Installed image identity unavailable.")
    return version


def install_policy(entry):
    # Validate full tree before writing; do not repair unrelated policy.
    ancestors(RULE.parent)
    rule = f"{entry.pw_name} ALL=(root) NOPASSWD: NOSETENV: NOLOG_INPUT: NOLOG_OUTPUT: {BASE}/helper\n"
    with tempfile.NamedTemporaryFile(prefix=".agy-box-policy-", dir=RULE.parent, delete=False) as stream:
        candidate = Path(stream.name)
        stream.write(rule.encode("ascii"))
        stream.flush()
        os.fchmod(stream.fileno(), 0o440)
        os.fsync(stream.fileno())
    try:
        command(["/usr/sbin/visudo", "-cf", str(candidate)])
        atomic(RULE, rule.encode("ascii"), 0o440)
        command(["/usr/sbin/visudo", "-c"])
        result = command(["/usr/bin/sudo", "-ll", "-U", entry.pw_name]).stdout.decode("utf-8", errors="replace")
        matches = [block for block in result.split("Sudoers entry:") if str(BASE / "helper") in block]
        require(any(all(tag in block for tag in ("!authenticate", "!setenv", "!log_input", "!log_output"))
                    for block in matches), "Effective sudo policy does not expose all required no-logging and no-setenv tags.")
        command(["/usr/bin/sudo", "-l", "-U", entry.pw_name, str(BASE / "helper"), "status"])
    finally:
        candidate.unlink(missing_ok=True)


def activation(target, entry, old):
    release = BASE / target
    validate_release(release)
    installed = {BASE / "helper": ("bin/agy-box-helper", 0o755),
                 BASE / "agy-box-worker": ("bin/agy-box-worker", 0o755),
                 BASE / "agy-box": ("bin/agy-box", 0o755)}
    paths = [*installed, BASE / "owner.uid", RULE, DESKTOP]
    backups = {p: previous_bytes(p) for p in paths}
    prior_pointer = active_target("previous")
    try:
        if backups[BASE / "owner.uid"] is not None:
            require(backups[BASE / "owner.uid"][0] == (str(entry.pw_uid) + "\n").encode("ascii"),
                    "Installation belongs to a different owner; no owner change is supported.")
        for path, (name, mode) in installed.items():
            atomic(path, (release / name).read_bytes(), mode)
        atomic(BASE / "owner.uid", (str(entry.pw_uid) + "\n").encode("ascii"), 0o644)
        install_policy(entry)
        desktop = ("[Desktop Entry]\nType=Application\nName=agy-box\nComment=Manage local development boxes\n"
                   "Exec=/opt/agy-box/agy-box\nIcon=utilities-terminal\nTerminal=false\nCategories=Development;System;\n")
        atomic(DESKTOP, desktop.encode("utf-8"), 0o644)
        # Restore labels only on exact manager-owned installation files.
        command(["/usr/sbin/restorecon", "-R", str(release)])
        command(["/usr/sbin/restorecon", *(str(p) for p in paths)])
        if old != target:
            link("previous", old)
        link("active", target)
    except BaseException:
        # No activation remains visible on an unsuccessful transaction.
        link("active", old)
        link("previous", prior_pointer)
        for path, backup in backups.items():
            restore_file(path, backup)
        raise


def installed_status(entry):
    # The exclusive lock must have been released before invoking the helper.
    result = command(["/usr/sbin/runuser", "-u", entry.pw_name, "--",
                      "/usr/bin/sudo", "-n", str(BASE / "helper"), "status"], check=False, timeout=15)
    try:
        okay = result.returncode == 0 and json.loads(result.stdout)["ok"] is True
    except (ValueError, KeyError, TypeError):
        okay = False
    require(okay, "Post-activation owner status probe failed. Preserve data; run sudo ./install.sh --rollback from the trusted archive after closing agy-box.")


def prune_releases(expected):
    """Keep active and one previous release. Unknown/tampered trees are retained."""
    try:
        with exclusive():
            check_idle()
            if active_target("active") != expected:
                return
            keep = {expected, active_target("previous")}
            releases = BASE / "releases"
            trusted(releases, directory=True, mode=0o755)
            for child in releases.iterdir():
                if "releases/" + child.name in keep:
                    continue
                if not VERSION.fullmatch(child.name) or child.is_symlink() or not child.is_dir():
                    continue
                try:
                    require(validate_release(child, image=False) == child.name, "Unexpected release version.")
                    # No unknown objects, symlinks or mounts in a retired tree.
                    _, files, _ = manifest(child)
                    allowed = {child / name for name in files} | {child / "release.json", child / "image.id"}
                    actual = set(child.rglob("*"))
                    require(not any(x.is_symlink() or (not x.is_dir() and x not in allowed)
                                    or x.is_mount() for x in actual), "Unrecognized release content.")
                    for item in actual:
                        trusted(item, directory=item.is_dir())
                    require(not child.is_mount() and shutil.rmtree.avoids_symlink_attacks, "Cannot safely retire release.")
                    shutil.rmtree(child)
                    sync_dir(releases)
                except (InstallError, OSError, ValueError):
                    print("Retained an older release with unverified contents.", file=sys.stderr)
    except (InstallError, OSError):
        # A newly started GUI/worker is allowed to proceed; no cleanup race.
        print("Older release cleanup deferred until a later idle upgrade.", file=sys.stderr)


def install(entry):
    platform_preflight()
    version, files, raw = manifest(SOURCE)
    descriptor = image_descriptor(raw)
    # Reject incomplete source-only archives before changing app or packages.
    image_info = (SOURCE / IMAGE_ARCHIVE).lstat()
    require(stat.S_ISREG(image_info.st_mode) and image_info.st_size == descriptor["size"],
            "The verified bundled box image is missing or incomplete.")
    # Reject incompatible existing daemon BEFORE changing app files.
    if Path("/usr/bin/docker").exists():
        daemon()
    with exclusive():
        check_idle()
        dependencies()
        releases = BASE / "releases"
        releases.mkdir(mode=0o755, exist_ok=True)
        trusted(releases, directory=True, mode=0o755)
        old = active_target("active")
        dest = releases / version
        if dest.exists() or dest.is_symlink():
            validate_release(dest, image=False)
            require((dest / "release.json").read_bytes() == raw, "Version collision: release manifest differs.")
            trusted(dest / "image.id", mode=0o644)
            installed = (dest / "image.id").read_text().strip()
            require(installed in image_candidates(descriptor), "Installed image identity differs.")
            if not inspect_image(installed):
                # Repair only the recorded exact identity, not installed code.
                with tempfile.TemporaryDirectory(prefix=".image-", dir=releases) as temporary:
                    load_image(SOURCE, Path(temporary), descriptor, expected=installed)
            validate_release(dest)
        else:
            stage = releases / (".stage-" + secrets.token_hex(12))
            try:
                stage_release(SOURCE, stage, files, raw)
                load_image(SOURCE, stage, descriptor)
                validate_release(stage)
                os.rename(stage, dest)
                sync_dir(releases)
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
        activation("releases/" + version, entry, old)
    installed_status(entry)
    prune_releases("releases/" + version)
    print("Installed " + version + ". Open agy-box from the application menu.")


def rollback(entry):
    platform_preflight()
    daemon()
    with exclusive():
        check_idle()
        old, target = active_target("active"), active_target("previous")
        require(target is not None and target != old, "No previous installed release available.")
        activation(target, entry, old)
    installed_status(entry)
    prune_releases(target)
    print("Previous release activated; box data retained.")


def uninstall(entry):
    require(BASE.exists(), "No installed agy-box release.")
    with exclusive():
        check_idle()
        trusted(BASE / "owner.uid", mode=0o644)
        require((BASE / "owner.uid").read_text() == str(entry.pw_uid) + "\n", "Different configured owner.")
        for path in (RULE, DESKTOP, BASE / "helper", BASE / "agy-box-worker", BASE / "agy-box", BASE / "owner.uid"):
            if path.exists() or path.is_symlink():
                trusted(path)
                path.unlink()
                sync_dir(path.parent)
        for name in ("active", "previous"):
            if active_target(name) is not None:
                link(name, None)
        releases = BASE / "releases"
        if releases.exists():
            trusted(releases, directory=True)
            for child in releases.iterdir():
                require(VERSION.fullmatch(child.name) and not child.is_symlink() and child.is_dir(),
                        "Unexpected release directory; preserve for inspection.")
            shutil.rmtree(releases)
            sync_dir(BASE)
        command(["/usr/sbin/visudo", "-c"])
    print("Application removed. Box containers, images, state, credentials, backups and lifetime lock retained.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--uninstall", action="store_true")
    actions.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    try:
        require(os.geteuid() == 0, "Run sudo ./install.sh from the trusted extracted archive.")
        os.umask(0o022)
        entry = owner(args.owner)
        if args.uninstall:
            uninstall(entry)
        elif args.rollback:
            rollback(entry)
        else:
            install(entry)
        return 0
    except (InstallError, OSError, ValueError, sqlite3.Error) as error:
        print("agy-box install: " + (str(error) if isinstance(error, InstallError) else "Host or release validation failed; preserve current installation and inspect prerequisites."), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
