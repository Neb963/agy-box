"""Descriptor-confined stopped-box filesystem inspection.

No root parsing of repository or AGY content. File bytes are read only for
hashing or explicitly approved fixed-file capture. Copying is delegated to
rsync by the staging layer. Callers must hold stopped-box locks.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Iterator

from .errors import ManagerError
from .locking import private_dir
from .model import Box, box_id

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
ENTRY_FLAGS = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
UID = GID = 1000
Parts = tuple[str, ...]


def relative_path(value: str, *, allow_root: bool = False) -> Parts:
    """Canonical Linux relative path, never an absolute or traversing path."""
    if type(value) is not str or "\0" in value or value.startswith("/"):
        raise ManagerError("UNSAFE_PATH", "Expected a relative path within the selected scope.")
    if not value and allow_root:
        return ()
    parts = tuple(value.split("/"))
    try:
        valid = (all(part not in ("", ".", "..") and len(os.fsencode(part)) <= 255
                     for part in parts) and len(os.fsencode(value)) <= 4095)
    except (UnicodeError, ValueError):
        valid = False
    if not valid:
        raise ManagerError("UNSAFE_PATH", "Invalid relative path components.")
    return parts


def check_parts(parts: Parts, *, allow_root: bool = False) -> Parts:
    if type(parts) is not tuple or any(type(part) is not str or "/" in part for part in parts):
        raise ManagerError("UNSAFE_PATH", "Invalid relative path components.")
    return relative_path("/".join(parts), allow_root=allow_root)


def display_path(parts: Parts) -> str:
    # JSON-style escaping prevents control characters from becoming UI commands.
    return json.dumps("/".join(parts) or ".", ensure_ascii=True)


def _reject(parts: Parts, reason: str) -> ManagerError:
    return ManagerError("UNSAFE_PATH", f"{reason}: {display_path(parts)}.")


@dataclass(frozen=True, slots=True)
class Identity:
    device: int
    inode: int
    kind: str

    @classmethod
    def from_stat(cls, info: os.stat_result) -> Identity:
        if stat.S_ISDIR(info.st_mode):
            kind = "directory"
        elif stat.S_ISREG(info.st_mode):
            kind = "file"
        elif stat.S_ISLNK(info.st_mode):
            kind = "symlink"
        else:
            kind = "special"
        return cls(info.st_dev, info.st_ino, kind)

    def to_json(self) -> list:
        return [self.device, self.inode, self.kind]

    @classmethod
    def from_json(cls, value) -> Identity:
        if (type(value) is not list or len(value) != 3
                or any(type(item) is not int or item < 0 for item in value[:2])
                or value[1] == 0 or value[2] not in ("directory", "file", "symlink")):
            raise ManagerError("JOURNAL_INVALID", "Invalid recorded filesystem identity.")
        return cls(*value)


def mount_id(fd: int) -> int:
    """Linux mount IDs distinguish same-device bind mounts from the root."""
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("mnt_id:"):
                    value = int(line.split(":", 1)[1].strip())
                    if value > 0:
                        return value
    except (OSError, ValueError):
        pass
    raise ManagerError("UNSAFE_PATH", "Cannot verify filesystem mount boundary.")


@dataclass(slots=True)
class Root:
    fd: int
    identity: Identity
    mount: int

    @classmethod
    def opened(cls, fd: int) -> Root:
        info = os.fstat(fd)
        identity = Identity.from_stat(info)
        if identity.kind != "directory":
            raise ManagerError("UNSAFE_PATH", "Managed root is not a directory.")
        return cls(fd, identity, mount_id(fd))

    def verify(self, fd: int, parts: Parts) -> os.stat_result:
        info = os.fstat(fd)
        if info.st_dev != self.identity.device or mount_id(fd) != self.mount:
            raise _reject(parts, "Nested filesystem, subvolume or mount crossing")
        return info

    @contextmanager
    def directory(self, parts: Parts = ()) -> Iterator[int]:
        check_parts(parts, allow_root=True)
        fd = os.dup(self.fd)
        try:
            for index, part in enumerate(parts):
                try:
                    child = os.open(part, DIR_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    raise
                except OSError:
                    raise _reject(parts[:index + 1], "Non-directory or symlinked parent") from None
                try:
                    self.verify(child, parts[:index + 1])
                except BaseException:
                    os.close(child)
                    raise
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def parent(self, parts: Parts) -> Iterator[tuple[int, str]]:
        check_parts(parts)
        with self.directory(parts[:-1]) as fd:
            yield fd, parts[-1]

    @contextmanager
    def entry(self, parts: Parts) -> Iterator[tuple[int, os.stat_result]]:
        with self.parent(parts) as (parent, name):
            try:
                fd = os.open(name, ENTRY_FLAGS, dir_fd=parent)
            except FileNotFoundError:
                raise
            except OSError:
                raise _reject(parts, "Cannot open selected entry safely") from None
            try:
                yield fd, self.verify(fd, parts)
            finally:
                os.close(fd)

    def identity_at(self, parts: Parts) -> Identity | None:
        try:
            with self.entry(parts) as (_fd, info):
                identity = Identity.from_stat(info)
                if identity.kind == "special":
                    raise _reject(parts, "Unsupported special file")
                return identity
        except FileNotFoundError:
            return None


@contextmanager
def private_root(path: Path) -> Iterator[Root]:
    """Internal manager-generated path only, never an owner path operand."""
    private_dir(path)
    fd = os.open(path, DIR_FLAGS)
    try:
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or info.st_gid != os.getegid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ManagerError("UNSAFE_PATH", "Managed parent directory is not private.")
        yield Root.opened(fd)
    finally:
        os.close(fd)


@contextmanager
def box_parent(data_root: Path, box: Box, *, allow_missing_roots: bool = False) -> Iterator[Root]:
    """Root-owned registered box directory, not a box-writable mount."""
    with private_root(data_root) as base, base.directory(("boxes", box_id(box.id))) as fd:
        for parts in (("boxes",), ("boxes", box.id)):
            with base.directory(parts) as item:
                info = os.fstat(item)
                if (info.st_uid != os.geteuid() or info.st_gid != os.getegid()
                        or stat.S_IMODE(info.st_mode) != 0o700):
                    raise ManagerError("UNSAFE_PATH", "Box data parent ownership or mode is invalid.")
        result = Root.opened(fd)
        for area in ("home", "workspace"):
            try:
                with result.directory((area,)) as child:
                    info = os.fstat(child)
                    if info.st_uid != UID or info.st_gid != GID:
                        raise ManagerError("UNSAFE_PATH", "Box mount root ownership is invalid.")
            except FileNotFoundError:
                if not allow_missing_roots:
                    raise
        yield result


def scoped_path(area: str, relative: str, *, allow_root: bool = False) -> Parts:
    if area not in ("workspace", "home"):
        raise ManagerError("UNSAFE_PATH", "Unknown managed storage area.")
    return (area,) + relative_path(relative, allow_root=allow_root)


def require_stopped(box: Box) -> None:
    from .runtime import STOPPED, inspect_managed
    if inspect_managed(box) not in STOPPED:
        raise ManagerError("BOX_RUNNING", "Stop the box before offline filesystem access.")


def normalize_selections(paths: list[str], *, allow_root: bool = False) -> tuple[Parts, ...]:
    if type(paths) is not list or not paths:
        raise ManagerError("INVALID_SELECTION", "Select at least one path.")
    selected = sorted(set(relative_path(path, allow_root=allow_root) for path in paths))
    for index, path in enumerate(selected):
        if any(path[:len(other)] == other for other in selected[:index]):
            raise ManagerError("INVALID_SELECTION", "Selected roots overlap.")
    return tuple(selected)


@dataclass(frozen=True, slots=True)
class Entry:
    path: Parts
    identity: Identity
    mode: int
    mtime_ns: int
    size: int
    content: str | None
    uid: int
    gid: int
    raw_mode: int


@dataclass(frozen=True, slots=True)
class Manifest:
    entries: tuple[Entry, ...]
    fingerprint: str

    @property
    def identity(self) -> Identity:
        return self.entries[0].identity

    def allocation(self, block: int) -> int:
        # Count every hardlink directory entry, even when it shares an inode.
        if type(block) is not int or block <= 0:
            raise ValueError("invalid block size")
        return sum(max(block, ((entry.size + block - 1) // block) * block) + 2 * block
                   for entry in self.entries)


def _hash_file(parent: int, name: str, expected: os.stat_result, root: Root, path: Parts) -> str:
    fd = os.open(name, READ_FLAGS, dir_fd=parent)
    try:
        before = root.verify(fd, path)
        def stamp(info):
            return (Identity.from_stat(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if not stat.S_ISREG(before.st_mode) or stamp(before) != stamp(expected):
            raise _reject(path, "File changed during scan")
        digest = hashlib.sha256()
        with os.fdopen(fd, "rb", closefd=False) as stream:
            while True:
                data = stream.read(1024 * 1024)
                if not data:
                    break
                digest.update(data)
        if stamp(os.fstat(fd)) != stamp(before):
            raise _reject(path, "File changed while hashing")
        return digest.hexdigest()
    finally:
        os.close(fd)


def _read_entry(root: Root, parent: int, name: str, absolute: Parts, relative: Parts) -> Entry:
    fd = os.open(name, ENTRY_FLAGS, dir_fd=parent)
    try:
        info = root.verify(fd, absolute)
        identity = Identity.from_stat(info)
        if identity.kind == "file":
            content = _hash_file(parent, name, info, root, absolute)
            size = info.st_size
        elif identity.kind == "symlink":
            content = os.readlink(name, dir_fd=parent)
            size = len(os.fsencode(content))
        elif identity.kind == "directory":
            content, size = None, 0
        else:
            raise _reject(absolute, "Special file is not supported")
        return Entry(relative, identity, stat.S_IMODE(info.st_mode) & 0o777,
                     info.st_mtime_ns, size, content, info.st_uid, info.st_gid,
                     stat.S_IMODE(info.st_mode))
    finally:
        os.close(fd)


def _validate_links(entries: dict[Parts, Entry]) -> None:
    for entry in entries.values():
        if entry.identity.kind != "symlink":
            continue
        # Resolve component-by-component in the already inspected tree, not
        # through the host filesystem. Linux allows at most 40 symlink hops.
        pending = deque((entry.content or "").split("/"))
        if (not entry.path or not entry.content or entry.content.startswith("/")):
            raise _reject(entry.path, "Absolute or out-of-scope symlink")
        path = list(entry.path[:-1])
        hops = 1
        while pending:
            part = pending.popleft()
            if part in ("", "."):
                continue
            if part == "..":
                if not path:
                    raise _reject(entry.path, "Symlink escapes selected root")
                path.pop()
                continue
            path.append(part)
            target = entries.get(tuple(path))
            if target is None:
                raise _reject(entry.path, "Symlink target is missing or outside selected root")
            if target.identity.kind == "symlink":
                hops += 1
                if hops > 40 or not target.content or target.content.startswith("/"):
                    raise _reject(entry.path, "Symlink loop or absolute target")
                path.pop()
                pending.extendleft(reversed(target.content.split("/")))
            elif pending and target.identity.kind != "directory":
                raise _reject(entry.path, "Symlink path traverses a non-directory")


def scan_entries(root: Root, parts: Parts) -> tuple[Entry, ...]:
    """Confined, no-follow metadata/byte scan; no interpretation of symlinks."""
    check_parts(parts)
    entries = {}
    with root.parent(parts) as (parent, name):
        first = _read_entry(root, parent, name, parts, ())
    entries[()] = first
    pending = [()] if first.identity.kind == "directory" else []
    while pending:
        relative = pending.pop()
        with root.directory(parts + relative) as directory:
            if Identity.from_stat(os.fstat(directory)) != entries[relative].identity:
                raise _reject(parts + relative, "Directory changed during scan")
            names = sorted(os.listdir(directory), key=os.fsencode)
            for name in names:
                path = relative + (name,)
                # Check aggregate length and exact relative component syntax.
                check_parts(parts + path)
                entry = _read_entry(root, directory, name, parts + path, path)
                entries[path] = entry
                if entry.identity.kind == "directory":
                    pending.append(path)
    return tuple(entries[path] for path in sorted(entries, key=lambda p: tuple(os.fsencode(c) for c in p)))


def scan_tree(root: Root, parts: Parts) -> Manifest:
    """Transfer scan; additionally reject any link escaping the selection."""
    ordered = scan_entries(root, parts)
    _validate_links({entry.path: entry for entry in ordered})
    digest = hashlib.sha256()
    for entry in ordered:
        # Deliberately excludes inode, source UID/GID, ACLs, xattrs and stripped mode bits.
        encoded = json.dumps([entry.path, entry.identity.kind, entry.mode, entry.mtime_ns,
                              entry.size, entry.content], ensure_ascii=True,
                             separators=(",", ":")).encode("ascii")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return Manifest(ordered, digest.hexdigest())


def read_fixed_file(root: Root, parts: Parts, *, limit: int, uid: int | None = None,
                    private: bool = False) -> bytes:
    """Bounded bytes only; no host-root parsing of untrusted file contents."""
    with root.parent(parts) as (parent, name):
        inspect_fd = os.open(name, ENTRY_FLAGS, dir_fd=parent)
        try:
            expected = root.verify(inspect_fd, parts)
            if (not stat.S_ISREG(expected.st_mode) or expected.st_size > limit or expected.st_nlink != 1
                    or (uid is not None and expected.st_uid != uid)
                    or (private and stat.S_IMODE(expected.st_mode) != 0o600)):
                raise _reject(parts, "Selected fixed file has unsupported type, ownership, mode or size")
            try:
                fd = os.open(name, READ_FLAGS, dir_fd=parent)
            except OSError:
                raise _reject(parts, "Selected fixed file cannot be opened safely") from None
            try:
                info = root.verify(fd, parts)
                if (Identity.from_stat(info) != Identity.from_stat(expected)
                        or (info.st_size, info.st_mode, info.st_uid, info.st_nlink, info.st_ctime_ns)
                        != (expected.st_size, expected.st_mode, expected.st_uid, expected.st_nlink, expected.st_ctime_ns)):
                    raise _reject(parts, "Selected fixed file changed before read")
            except BaseException:
                os.close(fd)
                raise
        finally:
            os.close(inspect_fd)
        with os.fdopen(fd, "rb") as stream:
            data = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
            if (len(data) > limit or (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                    != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
                raise _reject(parts, "Selected fixed file changed during read")
            return data


def list_directory(root: Root, parts: Parts) -> list[dict]:
    """Offline UI listing; never follows symlinks, includes hidden entries."""
    result = []
    with root.directory(parts) as directory:
        for name in sorted(os.listdir(directory), key=os.fsencode):
            fd = os.open(name, ENTRY_FLAGS, dir_fd=directory)
            try:
                info = root.verify(fd, parts + (name,))
                result.append({"name": name, "type": Identity.from_stat(info).kind,
                               "size": info.st_size, "mtime_ns": info.st_mtime_ns})
            finally:
                os.close(fd)
    return result


@dataclass(frozen=True, slots=True)
class DiskSpace:
    capacity: int
    free: int
    reserve: int
    block: int

    @property
    def warning(self) -> bool:
        return self.free < self.reserve


def disk_space(fd: int) -> DiskSpace:
    info = os.fstatvfs(fd)
    block = info.f_frsize or info.f_bsize
    capacity = info.f_blocks * block
    free = info.f_bavail * block
    return DiskSpace(capacity, free, max(2 * 1024**3, (capacity + 19) // 20), block)


def require_space(space: DiskSpace, incremental: int) -> None:
    if type(incremental) is not int or incremental < 0:
        raise ManagerError("INVALID_ARGUMENT", "Invalid incremental disk allocation.")
    if space.free - incremental < space.reserve:
        raise ManagerError("DISK_SPACE", "Insufficient free space after the required reserve.")
