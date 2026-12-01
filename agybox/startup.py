"""Activate installed release metadata only after compatible recovery."""
from __future__ import annotations
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess

from .errors import ManagerError
from .locking import admission_lock, private_dir
from .model import new_id
from .runtime import require_daemon_compatible, _docker_output, image_id, SAFE_ENV
from .state import State
from .privatefile import fsync_dir

RELEASE = Path(__file__).resolve().parents[1]


def installed_image():
    path = RELEASE / "image.id"
    try:
        info = path.lstat()
    except FileNotFoundError:
        if (RELEASE / "release.json").exists():
            raise ManagerError("IMAGE_MISSING", "The installed release image metadata is missing; reinstall the trusted release.") from None
        # Installed integration fixtures predating versioned release
        # packaging already have an explicit registered synthetic image.
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o644 or info.st_size > 80):
        raise ManagerError("IMAGE_INVALID", "Installed release image metadata invalid.")
    return image_id(path.read_text().strip())


def require_ready(state):
    value = installed_image()
    if value is None:
        return
    row = state.connection.execute("SELECT value FROM settings WHERE key='image'").fetchone()
    if row is None or row[0] != value:
        raise ManagerError("STARTUP_REQUIRED", "Reopen agy-box to complete installed release recovery and preflight.")


def _backup(root, state):
    directory = private_dir(root / "state-backups", create=True)
    target = directory / (new_id() + ".sqlite")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    os.close(fd)
    try:
        with sqlite3.connect(target) as copy:
            state.connection.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ManagerError("STATE_BACKUP", "State backup failed integrity verification.")
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        fsync_dir(directory)
    except (OSError, sqlite3.Error):
        raise ManagerError("STATE_BACKUP", "Could not retain a verified state backup before activation.") from None


def run(root, state):
    import json
    from .supervisor import reconcile
    require_daemon_compatible()
    if not Path("/sys/fs/cgroup/cgroup.controllers").is_file():
        raise ManagerError("RUNTIME_INCOMPATIBLE", "cgroups v2 controllers unavailable.")
    # A new unnamed network namespace is destroyed on process exit. No
    # host interface, route, VPN, mount or account is changed.
    try:
        result = subprocess.run(["/usr/bin/unshare", "--net", "--", "/usr/sbin/ip", "link",
                                 "add", "dev", "agyprobe", "type", "wireguard"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=SAFE_ENV, timeout=15, check=False)
        if result.returncode:
            raise OSError()
    except (OSError, subprocess.TimeoutExpired):
        raise ManagerError("WIREGUARD_UNAVAILABLE", "Kernel WireGuard probe failed; keep the host configuration unchanged.") from None
    value = installed_image()
    if value is not None:
        try:
            raw = _docker_output(["image", "inspect", "--format", "{{json .Id}}\n{{json .Config.Labels}}", value])
            ident, labels = [json.loads(x) for x in raw.splitlines()]
            if ident != value or labels.get("io.agy-box.image") != "true":
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ManagerError("IMAGE_INVALID", "Installed image identity or label invalid.") from None
    result = reconcile(root, state)
    if value is not None:
        with admission_lock(root / "locks"):
            row = state.connection.execute("SELECT value FROM settings WHERE key='image'").fetchone()
            if row is None or row[0] != value:
                if state.pending_count():
                    raise ManagerError("RECOVERY_REQUIRED", "Recover pending operations before changing the active image.")
                _backup(root, state)
                with state.transaction():
                    state.connection.execute("INSERT INTO settings(key,value) VALUES ('image',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (value,))
    return result
