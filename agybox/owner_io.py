"""Fixed unprivileged child for one selected host path.

The root worker never resolves an owner path. Only the operation-specific
directory descriptor crosses the UID boundary. No inherited manager state,
SQLite descriptor, root shell, archive extraction or permanent bind mount.
"""
from __future__ import annotations
import ctypes
from contextlib import contextmanager
import codecs
import json
import os
from pathlib import Path
import sys
import subprocess
import stat

# Isolated system Python executes this fixed root-owned installed module.
if __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "agybox"

from .errors import ManagerError
from .model import box_id
from .storage import DIR_FLAGS, Identity, Root, relative_path, scan_tree, disk_space, require_space
from .staging import ENV, SELINUX_XATTR, fd_operand, verify_stage

LIMIT = 256 * 1024**2


def host_path(value):
    if type(value) is not str or not value.startswith("/") or len(os.fsencode(value)) > 4096 or "\0" in value:
        raise ManagerError("INVALID_ARGUMENT", "Select an absolute host file or directory.")
    if value == "/" or value.endswith("/") or any(v in ("", ".", "..") for v in value[1:].split("/")):
        raise ManagerError("INVALID_ARGUMENT", "Select a canonical non-root host path.")
    for part in value[1:].split("/"):
        relative_path(part)
    return value


@contextmanager
def parent(path):
    parts = host_path(path)[1:].split("/")
    fd = os.open("/", DIR_FLAGS)
    try:
        for part in parts[:-1]:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield Root.opened(fd), (parts[-1],)
    finally:
        os.close(fd)


def _rename_noreplace(root, stage, target):
    libc = ctypes.CDLL(None, use_errno=True)
    fn = libc.renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(root.fd, os.fsencode(stage[0]), root.fd, os.fsencode(target[0]), 1) != 0:
        raise ManagerError("HOST_CONFLICT", "Cannot publish host export without replacing an existing path.")
    os.fsync(root.fd)


def _md(root, parts):
    manifest = scan_tree(root, parts)
    if manifest.identity.kind != "file" or manifest.entries[0].size > LIMIT:
        raise ManagerError("INPUT_LIMIT", "Markdown import requires one regular file within the input bound.")
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    with root.parent(parts) as (fd, name):
        child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=fd)
        try:
            if Identity.from_stat(os.fstat(child)) != manifest.identity:
                raise ManagerError("SOURCE_CHANGED", "Selected Markdown file changed.")
            while True:
                data = os.read(child, 1024 * 1024)
                if not data:
                    break
                decoder.decode(data, final=False)
            decoder.decode(b"", final=True)
        finally:
            os.close(child)
    return manifest.fingerprint


def _copy_owner(source, source_parts, destination, destination_parts, *, expected=None):
    """Use GNU cp for this UID boundary; verify the same transfer manifest.

    Rsync's local operand handling differs across versions when the pinned
    destination lives below an inaccessible manager-owned ancestor. Never
    widen that ancestor's permissions or make the owner process dumpable.
    Only the two selected parent descriptors reach the established copy tool.
    """
    before = scan_tree(source, source_parts)
    if expected is not None and before.fingerprint != expected:
        raise ManagerError("SOURCE_CHANGED", "Owner source changed before copy.")
    space = disk_space(destination.fd)
    require_space(space, before.allocation(space.block))
    with source.parent(source_parts) as (src_fd, src), destination.parent(destination_parts) as (dst_fd, dst):
        if destination.identity_at(destination_parts) is not None:
            raise ManagerError("STAGE_EXISTS", "Owner copy destination already exists.")
        argv = ["/usr/bin/cp", "-R", "-P", "--one-file-system", "--preserve=timestamps",
                "--no-preserve=mode,ownership,links,xattr,context", "--no-clobber", "--",
                f"/proc/self/fd/{src_fd}/{src}", f"/proc/self/fd/{dst_fd}/{dst}"]
        try:
            result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=ENV, cwd="/",
                                    pass_fds=tuple(sorted({src_fd, dst_fd})), timeout=840, check=False)
        except subprocess.TimeoutExpired:
            raise ManagerError("COPY_TIMEOUT", "Owner copy exceeded its bound.") from None
        if result.returncode:
            raise ManagerError("COPY_FAILED", "Owner copy failed before publication.")
        os.fsync(dst_fd)
    if scan_tree(source, source_parts).fingerprint != before.fingerprint:
        raise ManagerError("SOURCE_CHANGED", "Owner source changed during copy.")
    # Normalize only the already scanned selected entries. cp performs the
    # data copy; no custom recursive traversal or source metadata transplant.
    # Make directory traversal possible until final modes are applied.
    for entry in before.entries:
        if entry.identity.kind != "directory":
            continue
        path = destination_parts + entry.path
        with destination.parent(path) as (fd, name), destination.entry(path) as (_, info):
            if not stat.S_ISDIR(info.st_mode):
                raise ManagerError("STAGE_CHANGED", "Owner stage directory changed.")
            os.chmod(name, 0o700, dir_fd=fd, follow_symlinks=False)
    for entry in reversed(before.entries):
        path = destination_parts + entry.path
        with destination.parent(path) as (fd, name), destination.entry(path) as (_, info):
            if Identity.from_stat(info).kind != entry.identity.kind:
                raise ManagerError("STAGE_CHANGED", "Owner stage entry type changed.")
            operand = fd_operand(fd, name)
            # Newly created files can inherit destination ACLs. Remove those
            # as well as any other unexpected non-SELinux xattrs.
            for attr in os.listxattr(operand, follow_symlinks=False):
                if attr != SELINUX_XATTR:
                    os.removexattr(operand, attr, follow_symlinks=False)
            if entry.identity.kind != "symlink":
                os.chmod(name, entry.mode, dir_fd=fd, follow_symlinks=False)
    return verify_stage(destination, destination_parts, before.fingerprint, sync=True,
                        owner=(os.geteuid(), os.getegid()))


def execute(request, descriptor):
    mode = request["mode"]
    path = host_path(request["path"])
    owner = (os.geteuid(), os.getegid())
    stage = (".agy-box-" + box_id(request["operation"]) + ".stage",)
    with parent(path) as (host, target):
        if mode == "import":
            exchange = Root.opened(descriptor)
            expected = _md(host, target) if request["scope"] == "markdown" else None
            result = _copy_owner(host, target, exchange, ("payload",), expected=expected)
            return {"fingerprint": result.fingerprint}
        if mode == "prepare":
            if host.identity_at(target) is not None or host.identity_at(stage) is not None:
                raise ManagerError("HOST_CONFLICT", "Choose an absent export destination.")
            exchange = Root.opened(descriptor)
            result = _copy_owner(exchange, ("payload",), host, stage, expected=request["fingerprint"])
            return {"identity": result.identity.to_json(), "fingerprint": result.fingerprint}
        expected = Identity.from_json(request["identity"])
        fingerprint = request["fingerprint"]
        if mode == "publish":
            if host.identity_at(stage) != expected or host.identity_at(target) is not None:
                raise ManagerError("HOST_CONFLICT", "Prepared host export or destination changed.")
            verify_stage(host, stage, fingerprint, owner=owner, sync=True)
            _rename_noreplace(host, stage, target)
        if mode not in ("publish", "inspect"):
            raise ManagerError("INVALID_ARGUMENT", "Invalid host file operation.")
        if host.identity_at(target) == expected and host.identity_at(stage) is None:
            verify_stage(host, target, fingerprint, owner=owner, sync=True)
            return {"status": "committed"}
        if host.identity_at(stage) == expected:
            verify_stage(host, stage, fingerprint, owner=owner, sync=True)
            return {"status": "rolled_back"}
        raise ManagerError("HOST_EXPORT_UNCERTAIN", "Prepared host export cannot be identified; preserve all copies.")


def main():
    try:
        if os.geteuid() == 0 or len(sys.argv) != 2:
            raise ManagerError("UNAUTHORIZED", "Host file I/O must run as the configured non-root owner.")
        if ctypes.CDLL(None, use_errno=True).prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
            raise ManagerError("UNAUTHORIZED", "Cannot restrict the host file child.")
        raw = sys.stdin.buffer.read(32769)
        if len(raw) > 32768:
            raise ManagerError("INVALID_ARGUMENT", "Host request too large.")
        result = execute(json.loads(raw), int(sys.argv[1]))
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=True))
    except ManagerError as error:
        print(json.dumps({"ok": False, "code": error.code}))
    except (OSError, ValueError, UnicodeError, KeyError):
        print('{"ok":false,"code":"OWNER_IO_FAILED"}')


if __name__ == "__main__":
    main()
