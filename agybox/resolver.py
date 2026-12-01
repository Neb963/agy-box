"""Manager-owned, immutable-in-container resolver bind source."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
import secrets
import stat

from .errors import ManagerError
from .locking import private_dir
from .model import Box, box_id
from .privatefile import fsync_dir

RESOLVER_TARGET = "/etc/resolv.conf"


def resolver_path(root: Path, box: Box) -> Path:
    private_dir(root)
    private_dir(root / "boxes")
    return private_dir(root / "boxes" / box_id(box.id)) / "resolver.conf"


def resolver_bytes(dns: tuple[str, ...]) -> bytes:
    if not 1 <= len(dns) <= 3:
        raise ManagerError("INVALID_CONFIG", "Invalid resolver configuration.")
    try:
        addresses = tuple(ipaddress.IPv4Address(value) for value in dns)
        if len(set(addresses)) != len(addresses) or any(
                addr.is_multicast or addr.is_unspecified or addr.is_link_local or addr.is_reserved
                for addr in addresses):
            raise ValueError()
    except (TypeError, ValueError):
        raise ManagerError("INVALID_CONFIG", "Invalid resolver configuration.") from None
    return ("# agy-box: manager-owned resolver\n" +
            "".join(f"nameserver {addr}\n" for addr in addresses) +
            "options timeout:2 attempts:2\n").encode("ascii")


def verify_resolver(path: Path) -> None:
    try:
        info = path.lstat()
    except OSError:
        raise ManagerError("RESOLVER_UNAVAILABLE", "Manager resolver source is unavailable.") from None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o444
            or info.st_nlink != 1 or info.st_size > 1024
            or any(value in str(path) for value in (",", "\n", ":"))):
        raise ManagerError("UNSAFE_PATH", "Manager resolver source is invalid.")


def replace_resolver(root: Path, box: Box, dns: tuple[str, ...], *, initial: bool = False) -> None:
    """Only while stopped; callers own box lock. Initial creation is inert."""
    path = resolver_path(root, box)
    data = resolver_bytes(dns)
    if not initial:
        from .runtime import STOPPED, inspect_managed
        if inspect_managed(box) not in STOPPED:
            raise ManagerError("RUNTIME_STATE", "Stop the box before replacing its resolver.")
        verify_resolver(path)
    elif path.exists() or path.is_symlink():
        raise ManagerError("RECOVERY_REQUIRED", "Unexpected existing resolver; reconcile.")
    temp = path.parent / (".resolver-" + secrets.token_hex(16))
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), 0o444)
            os.fsync(stream.fileno())
        if initial:
            os.link(temp, path, follow_symlinks=False)
            temp.unlink()
        else:
            os.replace(temp, path)
        fsync_dir(path.parent)
        if not initial:
            label_resolver(root, box)
    finally:
        temp.unlink(missing_ok=True)


def _mount_label(box: Box) -> str:
    from .runtime import _json_inspect
    label = _json_inspect(box, "{{json .MountLabel}}")
    if type(label) is not str:
        raise ManagerError("RUNTIME_UNSAFE", "Invalid Docker mount label.")
    if label and not re.fullmatch(r"[A-Za-z0-9_]+:[A-Za-z0-9_]+:container_file_t:s0:c[0-9]+,c[0-9]+", label):
        raise ManagerError("RUNTIME_UNSAFE", "Docker has no private category mount label.")
    if not label and Path("/sys/fs/selinux/enforce").exists():
        raise ManagerError("RUNTIME_UNSAFE", "Docker has no private SELinux mount label.")
    return label


def label_resolver(root: Path, box: Box) -> None:
    """Match this exact box's private label; no :z or global relabel."""
    path = resolver_path(root, box)
    verify_resolver(path)
    label = _mount_label(box)
    if label:
        try:
            os.setxattr(path, "security.selinux", label.encode("ascii") + b"\0", follow_symlinks=False)
        except OSError:
            raise ManagerError("RESOLVER_LABEL", "Cannot apply the box's private resolver label.") from None
    verify_resolver_label(root, box)


def verify_resolver_label(root: Path, box: Box) -> None:
    path = resolver_path(root, box)
    verify_resolver(path)
    label = _mount_label(box)
    if label:
        try:
            actual = os.getxattr(path, "security.selinux", follow_symlinks=False).rstrip(b"\0").decode("ascii")
        except (OSError, UnicodeError):
            raise ManagerError("RESOLVER_LABEL", "Cannot verify the box's private resolver label.") from None
        if actual != label:
            raise ManagerError("RESOLVER_LABEL", "Resolver label does not match the box.")
