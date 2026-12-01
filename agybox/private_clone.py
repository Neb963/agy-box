"""Exact private same-box clone for rebuild; never a cross-box transfer.

A stopped box's data may include root-owned files, hardlinks, ACLs, keyring
state and absolute symlinks. Keep these private to the same box. Never follow
a symlink or mount crossing, copy special files, or reuse an original inode.
SELinux category labels are deliberately excluded from the clone; the new
container receives its own private labels before it can start.
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Callable

from .errors import ManagerError
from .staging import RSYNC, SELINUX_XATTR, _run_rsync, _cancelled, fd_operand
from .storage import (Identity, Manifest, Parts, Root, READ_FLAGS,
                      disk_space, require_space, scan_entries)


def private_manifest(root: Root, parts: Parts, *, sync: bool = False) -> Manifest:
    entries = scan_entries(root, parts)
    digest = hashlib.sha256()
    links: dict[Identity, Parts] = {}
    for entry in reversed(entries):
        path = parts + entry.path
        with root.parent(path) as (parent, name), root.entry(path) as (_fd, info):
            if (Identity.from_stat(info) != entry.identity or info.st_uid != entry.uid
                    or info.st_gid != entry.gid or info.st_mode & 0o7777 != entry.raw_mode
                    or info.st_mtime_ns != entry.mtime_ns):
                raise ManagerError("SOURCE_CHANGED", "Private clone entry changed during verification.")
            operand = fd_operand(parent, name)
            try:
                attributes = []
                for attr in sorted(os.listxattr(operand, follow_symlinks=False), key=os.fsencode):
                    if attr != SELINUX_XATTR:
                        value = os.getxattr(operand, attr, follow_symlinks=False)
                        attributes.append([attr, hashlib.sha256(value).hexdigest()])
                if sync:
                    if entry.identity.kind != "symlink":
                        flags = READ_FLAGS | (os.O_DIRECTORY if entry.identity.kind == "directory" else 0)
                        fd = os.open(name, flags, dir_fd=parent)
                        try:
                            if Identity.from_stat(root.verify(fd, path)) != entry.identity:
                                raise ManagerError("SOURCE_CHANGED", "Private clone inode changed before fsync.")
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                    os.fsync(parent)
            except OSError:
                raise ManagerError("PRIVATE_COPY_METADATA", "Cannot read or sync private data metadata.") from None
        # Preserve the internal hardlink topology without depending on the
        # source inode numbers. Links outside the selected private root are
        # never recreated; the replacement has independent inodes.
        link = None if entry.identity.kind == "directory" else links.setdefault(entry.identity, entry.path)
        encoded = json.dumps(
            [entry.path, entry.identity.kind, entry.raw_mode, entry.uid, entry.gid,
             entry.mtime_ns, entry.size, entry.content, link, attributes],
            ensure_ascii=True, separators=(",", ":")).encode("ascii")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return Manifest(entries, digest.hexdigest())


def clone_private(source: Root, source_parts: Parts, stage: Root, stage_parts: Parts, *,
                  cancel: Callable[[], bool] | None = None) -> Manifest:
    before = private_manifest(source, source_parts, sync=True)
    if before.identity.kind != "directory":
        raise ManagerError("UNSAFE_PATH", "Private rebuild source must be a directory.")
    space = disk_space(stage.fd)
    require_space(space, before.allocation(space.block))
    with source.parent(source_parts) as (src_fd, src), stage.parent(stage_parts) as (dst_fd, dst):
        if stage.identity_at(stage_parts) is not None:
            raise ManagerError("STAGE_EXISTS", "Private rebuild stage already exists.")
        argv = [RSYNC, "-aHAX", "--numeric-ids", "--one-file-system",
                "--no-devices", "--no-specials", "--modify-window=-1",
                "--filter=-x security.selinux", "--protect-args", "--info=progress2,name0",
                "--", fd_operand(src_fd, src) + "/", fd_operand(dst_fd, dst)]
        _run_rsync(argv, cancel)
        os.fsync(dst_fd)
    after = private_manifest(source, source_parts)
    if before.fingerprint != after.fingerprint or before.identity != after.identity:
        raise ManagerError("SOURCE_CHANGED", "Original private data changed while cloning.")
    copied = private_manifest(stage, stage_parts, sync=True)
    if copied.fingerprint != before.fingerprint:
        raise ManagerError("PRIVATE_COPY_METADATA", "Private clone bytes, metadata or hardlink topology differ.")
    original_inodes = {entry.identity for entry in before.entries}
    if any(entry.identity in original_inodes for entry in copied.entries):
        raise ManagerError("PRIVATE_COPY_METADATA", "Private clone shares an original inode.")
    _cancelled(cancel)
    return copied


def verify_private_labels(root: Root, parts: Parts, label: str) -> None:
    """After the candidate is stopped, verify every mounted entry's private category."""
    from .staging import LABEL
    if not label:
        return
    if not LABEL.fullmatch(label):
        raise ManagerError("RUNTIME_LABEL", "Invalid private mount label.")
    for entry in scan_entries(root, parts):
        path = parts + entry.path
        with root.parent(path) as (parent, name), root.entry(path) as (_fd, info):
            if Identity.from_stat(info) != entry.identity:
                raise ManagerError("SOURCE_CHANGED", "Private data identity changed during label verification.")
            try:
                actual = os.getxattr(fd_operand(parent, name), SELINUX_XATTR,
                                     follow_symlinks=False).rstrip(b"\0").decode("ascii")
            except (OSError, UnicodeError):
                raise ManagerError("RUNTIME_LABEL", "Cannot verify private data label.") from None
            if actual != label:
                raise ManagerError("RUNTIME_LABEL", "Rebuilt private data has an unexpected SELinux context.")
