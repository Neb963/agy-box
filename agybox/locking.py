"""Stable Linux flock inodes, acquired in lifetime -> box -> admission order."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import fcntl
import os
from pathlib import Path
import stat
import threading
import time
from typing import Iterator

from .errors import ManagerError
from .model import box_id


def private_dir(path: Path, *, create: bool = False) -> Path:
    # Callers must provide a trusted parent, never a box-controlled path.
    if create:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
    try:
        info = path.lstat()
    except OSError:
        raise ManagerError("UNSAFE_PATH", "Managed directory unavailable.") from None
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ManagerError("UNSAFE_PATH", "Managed directory ownership or mode is invalid.")
    return path


def trusted_parent(path: Path) -> None:
    """Require every component of an absolute system path to be root-owned."""
    if not path.is_absolute() or ".." in path.parts:
        raise ManagerError("UNSAFE_PATH", "Invalid system path.")
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except OSError:
            raise ManagerError("UNSAFE_PATH", "System directory unavailable.") from None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ManagerError("UNSAFE_PATH", "Untrusted system directory.")


@contextmanager
def lock_file(path: Path, *, shared: bool = False, lifetime: bool = False, wait: float = 0.0) -> Iterator[None]:
    # Root-only lock parents are validated by callers. A lifetime lock is
    # preinstalled, root-owned, 0644, and must never be recreated here.
    flags = os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    flags |= os.O_RDONLY if lifetime else os.O_RDWR | os.O_CREAT
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        raise ManagerError("UNSAFE_LOCK", "Cannot open managed lock.") from None
    try:
        info = os.fstat(fd)
        expected_uid = 0 if lifetime else os.geteuid()
        expected_mode = 0o644 if lifetime else 0o600
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid
                or info.st_gid != (0 if lifetime else os.getegid())
                or stat.S_IMODE(info.st_mode) != expected_mode or info.st_nlink != 1):
            raise ManagerError("UNSAFE_LOCK", "Managed lock has invalid ownership or mode.")
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if lifetime:
                    raise ManagerError("UPDATE_BUSY", "Update in progress; retry after activation.") from None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    message = ("Manager admission lock is busy; retry." if path.name == "admission.lock"
                               else "Another operation holds the lock; retry.")
                    raise ManagerError("BOX_BUSY", message) from None
                time.sleep(min(0.1, remaining))
        yield
    finally:
        os.close(fd)


_held = threading.local()


@contextmanager
def box_locks(directory: Path, ids: list[str]) -> Iterator[None]:
    private_dir(directory)
    ordered = sorted(set(box_id(value) for value in ids))
    key = (os.getpid(), directory)
    previous = getattr(_held, "boxes", None)
    if previous is not None and previous[0] == key and getattr(_held, "borrow", False):
        if not set(ordered).issubset(previous[1]):
            raise ManagerError("LOCK_SCOPE", "Nested operation cannot expand its box lock scope.")
        yield
        return
    with ExitStack() as stack:
        for value in ordered:
            stack.enter_context(lock_file(directory / (value + ".lock")))
        _held.boxes = (key, frozenset(ordered))
        try:
            yield
        finally:
            _held.boxes = previous


@contextmanager
def idle_box_lock(directory: Path, state, value: str, *, timeout: float = 15.0) -> Iterator[None]:
    """Bound short contention for metadata reads and initial terminal attachment.

    Never retry a durable operation conflict or the protected operation body.
    Retain the same exclusive inode and recheck durable state after acquiring it.
    Mutating workers and the upgrade/admission locks remain nonblocking.
    """
    deadline = time.monotonic() + timeout
    with ExitStack() as stack:
        while True:
            state.require_box_idle(value)
            try:
                stack.enter_context(box_locks(directory, [value]))
            except ManagerError as error:
                remaining = deadline - time.monotonic()
                if error.code != "BOX_BUSY" or remaining <= 0:
                    raise
                time.sleep(min(0.1, remaining))
            else:
                break
        state.require_box_idle(value)
        yield


@contextmanager
def worker_lock_scope(directory: Path, ids: list[str]) -> Iterator[None]:
    """Only a supervising worker may borrow its already-held lock subset."""
    with box_locks(directory, ids):
        prior = getattr(_held, "borrow", False)
        _held.borrow = True
        try:
            yield
        finally:
            _held.borrow = prior


@contextmanager
def admission_lock(directory: Path, *, wait: float = 0.0) -> Iterator[None]:
    private_dir(directory)
    with lock_file(directory / "admission.lock", wait=wait):
        yield
