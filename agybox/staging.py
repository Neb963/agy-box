"""Offline, local rsync staging and verification.

The caller holds all affected box locks, proves containers stopped, and
journals the operation before allocating any stage. No caller-provided host
paths, archive extraction, remote rsync, or shell interpretation.
"""
from __future__ import annotations

import os
import re
import selectors
import signal
import stat
import subprocess
import time
from typing import Callable

from .errors import ManagerError
from .storage import (GID, UID, Identity, Manifest, Parts, Root, READ_FLAGS,
                      disk_space, require_space, scan_tree)

RSYNC = "/usr/bin/rsync"
ENV = {"PATH": "/usr/bin:/usr/sbin", "HOME": "/", "LANG": "C", "LC_ALL": "C"}
INACTIVITY = 120
SELINUX_XATTR = "security.selinux"
LABEL = re.compile(r"[A-Za-z0-9_]+:[A-Za-z0-9_]+:container_file_t:s0:c[0-9]+,c[0-9]+")


def fd_operand(parent: int, name: str) -> str:
    """Child resolves a pinned parent descriptor in this manager process."""
    if type(name) is not str or name in ("", ".", "..") or "/" in name or "\0" in name:
        raise ManagerError("UNSAFE_PATH", "Invalid local copy operand.")
    return f"/proc/{os.getpid()}/fd/{parent}/{name}"


def _cancelled(cancel: Callable[[], bool] | None) -> None:
    if cancel is not None and cancel():
        raise ManagerError("CANCELLED", "Cancelled before destination commit.")


def _run_copy(source: str, destination: str, cancel: Callable[[], bool] | None, owner=(UID, GID), *, fds=()) -> None:
    argv = [RSYNC, "-rlptog", "--numeric-ids", f"--chown={owner[0]}:{owner[1]}",
            "--chmod=u-s,g-s,o-t", "--modify-window=-1", "--no-acls", "--no-xattrs",
            "--no-devices", "--no-specials", "--protect-args", "--info=progress2,name0",
            "--", source, destination]
    _run_rsync(argv, cancel, fds=fds)


def _run_rsync(argv: list[str], cancel: Callable[[], bool] | None, *, fds=()) -> None:
    _cancelled(cancel)
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=ENV, cwd="/",
                                close_fds=True, pass_fds=fds, start_new_session=True)
    except OSError:
        raise ManagerError("COPY_UNAVAILABLE", "Local rsync is unavailable.") from None
    assert proc.stdout is not None
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            last = time.monotonic()
            while proc.poll() is None:
                _cancelled(cancel)
                for key, _ in selector.select(timeout=0.25):
                    data = os.read(key.fd, 65536)
                    if data:
                        last = time.monotonic()
                    else:
                        selector.unregister(proc.stdout)
                if time.monotonic() - last > INACTIVITY:
                    raise ManagerError("COPY_TIMEOUT", "Local copy stopped making progress; retain stage for recovery.")
        if proc.wait() != 0:
            raise ManagerError("COPY_FAILED", "Local copy failed; destination was not committed.")
        _cancelled(cancel)
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            except ProcessLookupError:
                proc.wait()
        proc.stdout.close()


def _verify_label_operand(path: str, label: str | None, *, apply: bool) -> None:
    try:
        names = set(os.listxattr(path, follow_symlinks=False))
        if names - {SELINUX_XATTR}:
            raise ManagerError("STAGE_METADATA", "Staged entry retains unexpected extended metadata.")
        if label is not None:
            if not LABEL.fullmatch(label):
                raise ManagerError("STAGE_LABEL", "Invalid destination-private SELinux label.")
            if apply:
                os.setxattr(path, SELINUX_XATTR, label.encode("ascii") + b"\0", follow_symlinks=False)
            actual = os.getxattr(path, SELINUX_XATTR, follow_symlinks=False).rstrip(b"\0").decode("ascii")
            if actual != label:
                raise ManagerError("STAGE_LABEL", "Staged entry has incorrect destination-private SELinux label.")
    except (OSError, UnicodeError):
        raise ManagerError("STAGE_METADATA", "Cannot verify or apply staged security metadata.") from None


def verify_stage(root: Root, parts: Parts, expected: str, *, label: str | None = None,
                 apply_label: bool = False, sync: bool = False, owner=(UID, GID)) -> Manifest:
    """Verify all entries and fsync before commit, without following symlinks."""
    actual = scan_tree(root, parts)
    if actual.fingerprint != expected:
        raise ManagerError("STAGE_CHANGED", "Staged contents or safe metadata do not match the snapshot.")
    # Children before directories for durable metadata and directory entries.
    for entry in reversed(actual.entries):
        path = parts + entry.path
        if (entry.uid, entry.gid) != owner or entry.raw_mode != entry.mode:
            raise ManagerError("STAGE_METADATA", "Staged entry has unsafe mode or ownership.")
        with root.parent(path) as (parent, name):
            with root.entry(path) as (_fd, info):
                if Identity.from_stat(info) != entry.identity:
                    raise ManagerError("STAGE_CHANGED", "Staged entry identity changed.")
                if entry.identity.kind == "file" and info.st_nlink != 1:
                    raise ManagerError("STAGE_METADATA", "Staged regular file shares an unexpected hardlink.")
                _verify_label_operand(fd_operand(parent, name), label, apply=apply_label)
            if sync and entry.identity.kind != "symlink":
                flags = READ_FLAGS | (os.O_DIRECTORY if entry.identity.kind == "directory" else 0)
                fd = os.open(name, flags, dir_fd=parent)
                try:
                    if Identity.from_stat(root.verify(fd, path)) != entry.identity:
                        raise ManagerError("STAGE_CHANGED", "Staged entry changed before fsync.")
                    os.fsync(fd)
                finally:
                    os.close(fd)
            if sync:
                os.fsync(parent)
    if scan_tree(root, parts).fingerprint != expected:
        raise ManagerError("STAGE_CHANGED", "Stage changed during verification.")
    return actual


def copy_stage(source: Root, source_parts: Parts, stage: Root, stage_parts: Parts, *,
               expected: str | None = None, label: str | None = None,
               cancel: Callable[[], bool] | None = None, owner=(UID, GID)) -> Manifest:
    """Copy one complete selected root into an absent private stage path."""
    before = scan_tree(source, source_parts)
    if expected is not None and before.fingerprint != expected:
        raise ManagerError("SOURCE_CHANGED", "Retained source snapshot no longer matches its fingerprint.")
    space = disk_space(stage.fd)
    require_space(space, before.allocation(space.block))
    with source.parent(source_parts) as (src_fd, src_name), stage.parent(stage_parts) as (dst_fd, dst_name):
        if stage.identity_at(stage_parts) is not None:
            raise ManagerError("STAGE_EXISTS", "Stage already exists; reconcile rather than overwrite.")
        # A directory selection denotes its complete root, not a nested
        # directory with the original basename inside the stage slot.
        # A setuid owner worker may be non-dumpable. Accessing its
        # /proc/<pid>/fd from rsync can fail (and making it dumpable weakens
        # protection). Inherit exactly the two pinned parent descriptors.
        source_operand = fd_operand(src_fd, src_name).replace(f"/proc/{os.getpid()}/", "/proc/self/", 1)
        destination_operand = fd_operand(dst_fd, dst_name).replace(f"/proc/{os.getpid()}/", "/proc/self/", 1)
        if before.identity.kind == "directory":
            source_operand += "/"
        _run_copy(source_operand, destination_operand, cancel, owner, fds=tuple(sorted({src_fd, dst_fd})))
        os.fsync(dst_fd)
    if scan_tree(source, source_parts).fingerprint != before.fingerprint:
        raise ManagerError("SOURCE_CHANGED", "Source changed during copy; destination was not committed.")
    result = verify_stage(stage, stage_parts, before.fingerprint, label=label,
                          apply_label=label is not None, sync=True, owner=owner)
    _cancelled(cancel)
    return result
