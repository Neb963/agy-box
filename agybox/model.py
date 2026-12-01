"""Typed, non-secret configuration at the helper boundary."""
from __future__ import annotations

from dataclasses import dataclass
import re
import uuid

from .errors import ManagerError

_CONTAINER = re.compile(r"[0-9a-f]{64}", re.ASCII)
_RELAY = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,126}[a-z0-9])?", re.ASCII)
OPERATION_KINDS = frozenset({
    "create", "retry-create", "start", "offline-start", "observe", "stop", "reconnect", "switch-relay", "rebuild",
    "delete", "capture-github", "provision-github", "transfer", "restore", "native-copy",
    "import", "export", "install-agy", "rename-file", "delete-files", "purge-backup", "configure-box",
})


def invalid(message: str) -> ManagerError:
    return ManagerError("INVALID_ARGUMENT", message)


def box_id(value: str) -> str:
    if type(value) is not str:
        raise invalid("Expected a canonical UUID.")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError):
        raise invalid("Expected a canonical UUID.") from None
    if parsed.version != 4 or str(parsed) != value:
        raise invalid("Expected a canonical version-4 UUID.")
    return value


def new_id() -> str:
    return str(uuid.uuid4())


def container_id(value: str) -> str:
    if type(value) is not str or not _CONTAINER.fullmatch(value):
        raise invalid("Expected a full Docker container ID.")
    return value


def relay_hostname(value: str) -> str:
    if type(value) is not str or not _RELAY.fullmatch(value):
        raise invalid("Expected a valid relay hostname.")
    return value


def display_name(value: str) -> str:
    if (type(value) is not str or not 1 <= len(value) <= 128
            or not value.strip() or not value.isprintable()):
        raise invalid("Enter a printable box name of 1–128 characters.")
    return value


def bounded_int(value: int, minimum: int, maximum: int, label: str) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise invalid(f"Invalid {label}.")
    return value


@dataclass(frozen=True, slots=True)
class Box:
    id: str
    name: str
    relay: str
    memory_mib: int = 2048
    cpus: int = 2
    pids_limit: int = 512
    container: str | None = None
    credential_generation: int = 0
    mtu: int = 1280

    def __post_init__(self) -> None:
        box_id(self.id)
        display_name(self.name)
        relay_hostname(self.relay)
        bounded_int(self.memory_mib, 1, 2**31 - 1, "memory limit")
        bounded_int(self.cpus, 1, 2**16 - 1, "CPU limit")
        bounded_int(self.pids_limit, 1, 2**31 - 1, "PID limit")
        bounded_int(self.credential_generation, 0, 2**63 - 1, "credential generation")
        bounded_int(self.mtu, 576, 1500, "tunnel MTU")
        if self.container is not None:
            container_id(self.container)
