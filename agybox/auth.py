"""Host-only keyring unlock material and fixed private service initialization."""
from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
import stat

from .errors import ManagerError
from .locking import private_dir
from .model import Box, box_id, container_id
from .runtime import _docker_output, inspect_managed

ADDRESS = "unix:path=/run/agy-box/bus"


def secret_path(root: Path, value: str) -> Path:
    return root / "secrets" / ("keyring-" + box_id(value))


def create_unlock_secret(root: Path, value: str) -> None:
    """Create once, after durable box intent; never regenerate during start."""
    private_dir(root)
    directory = private_dir(root / "secrets", create=True)
    path = secret_path(root, value)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        raise ManagerError("RECOVERY_REQUIRED", "Keyring secret already exists; reconcile before creation.") from None
    with os.fdopen(fd, "wb") as stream:
        stream.write(secrets.token_hex(32).encode("ascii"))
        stream.flush()
        os.fsync(stream.fileno())
    for parent in (directory, root):
        fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def read_unlock_secret(root: Path, value: str) -> bytes:
    private_dir(root)
    try:
        private_dir(root / "secrets")
        fd = os.open(secret_path(root, value), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except (OSError, ManagerError):
        raise ManagerError("AUTH_SECRET_MISSING", "Keyring unlock secret is unavailable; preserve the keyring and use shell-only recovery.") from None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1 or info.st_size != 64):
            raise ManagerError("AUTH_SECRET_INVALID", "Keyring unlock secret is invalid; preserve existing credentials.")
        data = stream.read(65)
    if not re.fullmatch(rb"[0-9a-f]{64}", data):
        raise ManagerError("AUTH_SECRET_INVALID", "Keyring unlock secret is invalid; preserve existing credentials.")
    return data


def ensure_authentication(root: Path, box: Box) -> str:
    """Caller holds box lock; no normal attachment until this succeeds."""
    unlock = read_unlock_secret(root, box.id)
    if inspect_managed(box) != "running":
        raise ManagerError("RUNTIME_STATE", "Start the isolated box before private authentication initialization.")
    try:
        result = _docker_output(
            ["exec", "-i", "--user", "1000:1000", container_id(box.container),
             "/usr/bin/python3", "-I", "/usr/local/lib/agy-box/auth_session.py", "ensure"],
            data=unlock, timeout=30)
    except ManagerError:
        raise ManagerError("AUTH_UNAVAILABLE", "Private keyring initialization failed; Retry or use shell-only recovery without resetting credentials.") from None
    if result != b"READY\n":
        raise ManagerError("AUTH_UNAVAILABLE", "Private keyring readiness was not verified.")
    return ADDRESS
