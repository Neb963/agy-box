"""Bounded, durable files under manager-owned directories only."""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import stat

from .errors import ManagerError
from .locking import private_dir


def read_private(path: Path, limit: int) -> bytes:
    private_dir(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1 or info.st_size > limit):
            raise ManagerError("UNSAFE_FILE", "Invalid managed file type, ownership, mode or size.")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ManagerError("UNSAFE_FILE", "Managed file exceeds its size limit.")
    return data


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_private(path: Path, data: bytes, *, replace: bool = True) -> None:
    """Caller holds the appropriate lock. Never truncate an existing file."""
    private_dir(path.parent)
    if replace:
        try:
            info = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_nlink != 1):
                raise ManagerError("UNSAFE_FILE", "Refusing replacement of an unexpected managed file.")
    temporary = path.parent / (".write-" + secrets.token_hex(16))
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            # Publication must not overwrite another existing credential.
            os.link(temporary, path, follow_symlinks=False)
            temporary.unlink()
        fsync_dir(path.parent)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
