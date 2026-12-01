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


def _setting(state, key):
    row = state.connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _readiness(value):
    from .network_lifecycle import _boot_id
    return RELEASE.name + ":" + _boot_id() + ":" + value


def require_ready(state):
    value = installed_image()
    if value is None:
        return
    if _setting(state, "image") != value or _setting(state, "startup-ready") != _readiness(value):
        raise ManagerError("STARTUP_REQUIRED", "Complete first-launch recovery and preflight before making changes.")


def _queue_stale_runtime(root, state):
    """Use the ordinary durable stop worker; never clean resources by name."""
    from .network_lifecycle import _boot_id
    from .runtime import inspect_managed, STOPPED
    from .supervisor import submit_guarded
    boot = _boot_id()
    queued = []
    for box in state.boxes():
        if box.container is None:
            continue
        try:
            state.require_box_idle(box.id)
            status = inspect_managed(box)
            row = state.connection.execute(
                "SELECT boot_id FROM network_resources WHERE box_id=?", (box.id,)).fetchone()
            reserved = any(state.connection.execute(
                f"SELECT 1 FROM {table} WHERE box_id=?", (box.id,)).fetchone()
                for table in ("runtime_reservations", "relay_reservations"))
            offline = _setting(state, "offline:" + box.id)
            stale = (row is not None and row[0] != boot) or (
                offline is not None and offline != box.container + ":" + boot)
            if stale or (status in STOPPED and (row is not None or reserved or offline)):
                operation = submit_guarded(root, state, {"command": "stop", "parameters": {"box": box.id}})
                queued.append({"box": box.id, "operation": operation})
        except ManagerError as error:
            queued.append({"box": box.id, "code": error.code})
    return queued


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
    with admission_lock(root / "locks"), state.transaction():
        state.connection.execute("DELETE FROM settings WHERE key='startup-ready'")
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
    result["runtime_reconciliation"] = _queue_stale_runtime(root, state)
    if value is not None:
        with admission_lock(root / "locks"):
            if _setting(state, "image") != value or _setting(state, "activated-release") != RELEASE.name:
                if state.pending_count():
                    raise ManagerError("RECOVERY_REQUIRED", "Recover pending operations before activating this release, then retry startup.")
                _backup(root, state)
            with state.transaction():
                for key, setting in (("image", value), ("activated-release", RELEASE.name),
                                     ("startup-ready", _readiness(value))):
                    state.connection.execute("INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, setting))
    return result
