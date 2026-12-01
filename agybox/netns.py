"""Host-created WireGuard and default-deny policy in a pinned Docker namespace.

Only internal typed operations. The caller must journal each resource identity,
hold the box lock and reserve the peer before invoking setup.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from typing import Callable, Iterator

from .errors import ManagerError
from .locking import trusted_parent
from .model import Box, box_id, container_id
from .relay import Relay, key32
from .runtime import _json_inspect, inspect_managed, verify_unmapped_user_namespace
from .wireguard_config import Device

IP = "/usr/sbin/ip"
WG = "/usr/bin/wg"
NFT = "/usr/sbin/nft"
NSENTER = "/usr/bin/nsenter"
SYSCTL = "/usr/sbin/sysctl"
MOUNT = "/usr/bin/mount"
UMOUNT = "/usr/bin/umount"
NETNS_ROOT = Path("/run/netns")
TABLE = "agy_box"
ENV = {"PATH": "/usr/bin:/usr/sbin", "LANG": "C", "LC_ALL": "C", "HOME": "/"}
DENIED = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
          "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
          "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15",
          "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4")


def _run(argv: list[str], *, data: bytes | None = None, timeout: int = 15) -> bytes:
    """Fixed call sites, no shell, never forward diagnostics containing secrets."""
    from .diagnostics import emit
    started = time.monotonic()
    try:
        result = subprocess.run(argv, **({"input": data} if data is not None else {"stdin": subprocess.DEVNULL}),
                                stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=ENV, cwd="/",
                                close_fds=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ManagerError("NETWORK_COMMAND", "Host network operation unavailable or timed out; reconcile.") from None
    failed = bool(result.returncode or len(result.stdout) > 1024 * 1024)
    emit("network", "subprocess", "failed" if failed else "success", started=started,
         exit_status=result.returncode, code="NETWORK_COMMAND" if failed else None)
    if failed:
        raise ManagerError("NETWORK_COMMAND", "Host network operation failed; reconcile before retry.")
    return result.stdout


def _json(raw: bytes):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise ManagerError("NETWORK_INVALID", "Invalid host network metadata.") from None


def device_public_key(device: Device) -> str:
    try:
        return key32(_run([WG, "pubkey"], data=device.private_key.encode("ascii") + b"\n").decode("ascii").strip())
    except (ValueError, UnicodeError):
        raise ManagerError("INVALID_CONFIG", "Cannot derive imported device public identity.") from None


@dataclass(frozen=True, slots=True)
class Namespace:
    operation: str
    box: str
    container: str
    device: int
    inode: int

    def __post_init__(self):
        box_id(self.operation)
        box_id(self.box)
        container_id(self.container)
        if any(type(value) is not int or value <= 0 for value in (self.device, self.inode)):
            raise ManagerError("NETWORK_INVALID", "Invalid namespace identity.")

    @property
    def name(self) -> str:
        return "agy-box-" + self.operation

    @property
    def path(self) -> Path:
        return NETNS_ROOT / self.name

    @property
    def interface(self) -> str:
        return "ab" + self.operation.replace("-", "")[:12]

    @property
    def alias(self) -> str:
        return "agy-box:" + self.operation

    def verify(self) -> None:
        try:
            info = self.path.stat()
        except OSError:
            raise ManagerError("NAMESPACE_MISSING", "Recorded namespace handle is unavailable.") from None
        if (info.st_dev, info.st_ino) != (self.device, self.inode) or self.path.is_symlink():
            raise ManagerError("NAMESPACE_CHANGED", "Recorded namespace handle identity changed.")
        host = Path("/proc/self/ns/net").stat()
        if (host.st_dev, host.st_ino) == (self.device, self.inode):
            raise ManagerError("NETWORK_UNSAFE", "Refusing operation in the host network namespace.")

    def run(self, argv: list[str], *, data: bytes | None = None) -> bytes:
        self.verify()
        return _run([NSENTER, "--net=" + str(self.path), "--", *argv], data=data)


def _process_identity(box: Box, pid: int) -> str:
    if type(pid) is not int or pid <= 1:
        raise ManagerError("NETWORK_INVALID", "Invalid container process identity.")
    try:
        statline = Path(f"/proc/{pid}/stat").read_text()
        starttime = statline.rsplit(")", 1)[1].split()[19]
        groups = Path(f"/proc/{pid}/cgroup").read_text().splitlines()
    except (OSError, IndexError, ValueError):
        raise ManagerError("RUNTIME_CHANGED", "Container process disappeared during verification.") from None
    cid = container_id(box.container)
    if not any(part in (cid, "docker-" + cid + ".scope")
               for line in groups for part in line.split(":", 2)[-1].split("/")):
        raise ManagerError("RUNTIME_CHANGED", "Container PID cgroup does not match the registered Docker ID.")
    return starttime


def verify_current_namespace(box: Box, namespace: Namespace) -> None:
    namespace.verify()
    if namespace.box != box.id or namespace.container != box.container or inspect_managed(box) != "running":
        raise ManagerError("RUNTIME_CHANGED", "Recorded namespace does not belong to the running box generation.")
    pid = _json_inspect(box, "{{json .State.Pid}}")
    started = _process_identity(box, pid)
    try:
        current = Path(f"/proc/{pid}/ns/net").stat()
    except OSError:
        raise ManagerError("RUNTIME_CHANGED", "Container namespace disappeared.") from None
    if ((current.st_dev, current.st_ino) != (namespace.device, namespace.inode)
            or _json_inspect(box, "{{json .State.Pid}}") != pid or _process_identity(box, pid) != started):
        raise ManagerError("RUNTIME_CHANGED", "Container has a different network namespace; reconcile.")


def _netns_root() -> None:
    trusted_parent(NETNS_ROOT.parent)
    try:
        NETNS_ROOT.mkdir(mode=0o755)
    except FileExistsError:
        pass
    trusted_parent(NETNS_ROOT)


@contextmanager
def pin_namespace(box: Box, operation: str, record: Callable[[Namespace], None]) -> Iterator[Namespace]:
    """Durably record identity before creating the named bind mount.

    The pinned FD lives through setup. Afterward the verified named mount
    remains the recovery handle. No automatic deletion of uncertain resources.
    """
    verify_unmapped_user_namespace(box)
    pid = _json_inspect(box, "{{json .State.Pid}}")
    started = _process_identity(box, pid)
    try:
        fd = os.open(f"/proc/{pid}/ns/net", os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        raise ManagerError("RUNTIME_CHANGED", "Container namespace disappeared during verification.") from None
    try:
        info = os.fstat(fd)
        host = Path("/proc/self/ns/net").stat()
        if (info.st_dev, info.st_ino) == (host.st_dev, host.st_ino):
            raise ManagerError("NETWORK_UNSAFE", "Container shares the host namespace.")
        if (inspect_managed(box) != "running" or _json_inspect(box, "{{json .State.Pid}}") != pid
                or _process_identity(box, pid) != started):
            raise ManagerError("RUNTIME_CHANGED", "Container identity changed during namespace pinning.")
        current = Path(f"/proc/{pid}/ns/net").stat()
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
            raise ManagerError("RUNTIME_CHANGED", "Container namespace changed during pinning.")
        namespace = Namespace(operation, box.id, box.container, info.st_dev, info.st_ino)
        _netns_root()
        if namespace.path.exists() or namespace.path.is_symlink():
            raise ManagerError("NETWORK_COLLISION", "Namespace handle already exists; reconcile.")
        if any(link.get("ifname") == namespace.interface for link in host_links()):
            raise ManagerError("NETWORK_COLLISION", "Interface name collision; reconcile.")
        record(namespace)
        target = os.open(namespace.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        os.close(target)
        _run([MOUNT, "--bind", f"/proc/{os.getpid()}/fd/{fd}", str(namespace.path)])
        namespace.verify()
        yield namespace
    finally:
        os.close(fd)


def host_links():
    value = _json(_run([IP, "-j", "-d", "link", "show"]))
    if type(value) is not list:
        raise ManagerError("NETWORK_INVALID", "Invalid host interface metadata.")
    return value


def namespace_links(namespace: Namespace):
    value = _json(namespace.run([IP, "-j", "-d", "link", "show"]))
    if type(value) is not list:
        raise ManagerError("NETWORK_INVALID", "Invalid namespace interface metadata.")
    return value


def host_addresses() -> tuple[str, ...]:
    try:
        records = _json(_run([IP, "-j", "-4", "address", "show"]))
        result = {str(ipaddress.IPv4Address(addr["local"])) for record in records
                  if record["ifname"] != "lo" for addr in record.get("addr_info", [])
                  if addr.get("family") == "inet" and not ipaddress.IPv4Address(addr["local"]).is_loopback}
        return tuple(sorted(result, key=ipaddress.IPv4Address))
    except (TypeError, ValueError, KeyError):
        raise ManagerError("NETWORK_INVALID", "Cannot validate directly assigned host addresses.") from None


def firewall_rules(interface: str, address: str, dns: tuple[str, ...], hosts: tuple[str, ...],
                   *, replace: bool = False) -> bytes:
    """All interpolation is canonical numeric IPs or a generated interface name."""
    try:
        if not re.fullmatch(r"ab[0-9a-f]{12}", interface):
            raise ValueError("interface")
        tunnel = ipaddress.IPv4Interface(address).network
        denied = ipaddress.collapse_addresses([ipaddress.IPv4Network(value) for value in DENIED] + [tunnel])
        denied_text = ", ".join(str(network) for network in denied)
        if not 1 <= len(dns) <= 3:
            raise ValueError("DNS")
        dns_text = ", ".join(str(ipaddress.IPv4Address(value)) for value in dns)
        host_values = tuple(sorted(set(ipaddress.IPv4Address(value) for value in hosts)))
        host_text = ", ".join(str(value) for value in host_values)
    except (TypeError, ValueError):
        raise ManagerError("NETWORK_INVALID", "Invalid firewall input.") from None
    host_deny = f"ip daddr {{ {host_text} }} drop" if host_values else ""
    prefix = f"delete table inet {TABLE}\n" if replace else ""
    return (prefix + f"""
table inet {TABLE} {{
    set denied_v4 {{
        type ipv4_addr
        flags interval
        elements = {{ {denied_text} }}
    }}
    chain input {{
        type filter hook input priority 0; policy drop;
        meta nfproto ipv6 drop
        ct state invalid drop
        iifname "lo" meta nfproto ipv4 accept
        iifname "{interface}" meta nfproto ipv4 ct state established,related accept
    }}
    chain output {{
        type filter hook output priority 0; policy drop;
        meta nfproto ipv6 drop
        ct state invalid drop
        oifname "lo" meta nfproto ipv4 accept
        {host_deny}
        oifname "{interface}" ip daddr {{ {dns_text} }} udp dport 53 accept
        oifname "{interface}" ip daddr {{ {dns_text} }} tcp dport 53 accept
        udp dport 53 drop
        tcp dport 53 drop
        ip daddr @denied_v4 drop
        oifname "{interface}" meta nfproto ipv4 accept
    }}
    chain forward {{
        type filter hook forward priority 0; policy drop;
    }}
}}
""").encode("ascii")


def _table_exists(namespace: Namespace) -> bool:
    records = _json(namespace.run([NFT, "-j", "list", "tables"]))
    try:
        return any(item.get("table", {}).get("family") == "inet"
                   and item["table"].get("name") == TABLE for item in records["nftables"])
    except (TypeError, KeyError, AttributeError):
        raise ManagerError("NETWORK_INVALID", "Cannot inspect namespace firewall.") from None


def apply_firewall(namespace: Namespace, device: Device, hosts: tuple[str, ...], *, fresh: bool) -> str:
    exists = _table_exists(namespace)
    if fresh and exists:
        raise ManagerError("NETWORK_COLLISION", "Unexpected existing namespace firewall.")
    namespace.run([NFT, "-f", "-"], data=firewall_rules(
        namespace.interface, device.address, device.dns, hosts, replace=exists))
    return firewall_digest(namespace)


def firewall_digest(namespace: Namespace) -> str:
    """No rule counters are installed. Ignore metadata and kernel handles."""
    data = _json(namespace.run([NFT, "-j", "list", "table", "inet", TABLE]))
    def normalize(value):
        if type(value) is dict:
            return {key: normalize(item) for key, item in value.items() if key not in ("handle", "metainfo")}
        if type(value) is list:
            return [normalize(item) for item in value if not (type(item) is dict and "metainfo" in item)]
        return value
    return hashlib.sha256(json.dumps(normalize(data), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def disable_ipv6(namespace: Namespace, interface: str | None = None) -> None:
    names = ("all", "default") + ((interface,) if interface else ())
    for name in names:
        key = "net.ipv6.conf." + name + ".disable_ipv6"
        namespace.run([SYSCTL, "-w", key + "=1"])
        if namespace.run([SYSCTL, "-n", key]).strip() != b"1":
            raise ManagerError("NETWORK_UNSAFE", "Cannot verify IPv6 disablement.")


def _owned_link(namespace: Namespace, links: list) -> dict | None:
    matches = [link for link in links if link.get("ifname") == namespace.interface]
    if not matches:
        return None
    if (len(matches) != 1 or matches[0].get("ifalias") != namespace.alias
            or matches[0].get("linkinfo", {}).get("info_kind") != "wireguard"):
        raise ManagerError("NETWORK_COLLISION", "Interface name exists with unexpected ownership.")
    return matches[0]


def configure_tunnel(namespace: Namespace, device: Device, relay: Relay, port: int, *,
                     mtu: int = 1280, hosts: tuple[str, ...] | None = None) -> str:
    """No host route changes. The WireGuard UDP socket stays in its birth namespace."""
    if type(mtu) is not int or not 576 <= mtu <= 1500 or type(port) is not int or not 1 <= port <= 65535:
        raise ManagerError("INVALID_CONFIG", "Invalid tunnel MTU or port.")
    try:
        address = str(ipaddress.IPv4Interface(device.address))
        endpoint = str(ipaddress.IPv4Address(relay.ipv4))
        peer = key32(relay.peer_key)
        private = key32(device.private_key)
    except ValueError:
        raise ManagerError("INVALID_CONFIG", "Invalid tunnel configuration.") from None
    if not relay.active:
        raise ManagerError("RELAY_UNAVAILABLE", "Selected relay is inactive.")
    if {link.get("ifname") for link in namespace_links(namespace)} != {"lo"}:
        raise ManagerError("NETWORK_UNSAFE", "Fresh container has unexpected network interfaces.")
    if any(link.get("ifname") == namespace.interface for link in host_links()):
        raise ManagerError("NETWORK_COLLISION", "Interface name collision.")
    # Firewall must precede interface/default route activation.
    digest = apply_firewall(namespace, device, host_addresses() if hosts is None else hosts, fresh=True)
    disable_ipv6(namespace)
    _run([IP, "link", "add", "name", namespace.interface, "type", "wireguard"])
    # Some iproute2 versions do not apply alias during link creation.
    # Only this successful creation branch may label an untagged link.
    # Recovery never adopts an untagged interface, even with the expected name.
    created = [link for link in host_links() if link.get("ifname") == namespace.interface]
    if (len(created) != 1 or created[0].get("linkinfo", {}).get("info_kind") != "wireguard"
            or created[0].get("ifalias") not in (None, "", namespace.alias)
            or "UP" in created[0].get("flags", [])):
        raise ManagerError("NETWORK_COLLISION", "New interface identity is uncertain; reconcile.")
    _run([IP, "link", "set", "dev", namespace.interface, "alias", namespace.alias])
    if _owned_link(namespace, host_links()) is None:
        raise ManagerError("NETWORK_UNSAFE", "Cannot verify created host interface.")
    # ip accepts a verified named handle, not an FD interpreted as a PID.
    _run([IP, "link", "set", "dev", namespace.interface, "netns", namespace.name])
    if _owned_link(namespace, namespace_links(namespace)) is None:
        raise ManagerError("NETWORK_UNSAFE", "Cannot verify moved WireGuard interface.")
    disable_ipv6(namespace, namespace.interface)
    namespace.run([WG, "set", namespace.interface, "private-key", "/dev/stdin",
                   "peer", peer, "allowed-ips", "0.0.0.0/0",
                   "endpoint", f"{endpoint}:{port}"], data=private.encode("ascii") + b"\n")
    namespace.run([IP, "link", "set", "dev", namespace.interface, "mtu", str(mtu)])
    namespace.run([IP, "-4", "address", "add", address, "dev", namespace.interface])
    namespace.run([IP, "link", "set", "dev", namespace.interface, "up"])
    namespace.run([IP, "-4", "route", "add", "default", "dev", namespace.interface])
    verify_tunnel(namespace, device, relay, port, mtu=mtu, digest=digest)
    return digest


def verify_tunnel(namespace: Namespace, device: Device, relay: Relay, port: int, *, mtu: int, digest: str) -> None:
    links = namespace_links(namespace)
    link = _owned_link(namespace, links)
    if (link is None or {item.get("ifname") for item in links} != {"lo", namespace.interface}
            or link.get("mtu") != mtu or "UP" not in link.get("flags", [])):
        raise ManagerError("NETWORK_UNSAFE", "Tunnel interface identity or state does not match.")
    expected = {
        "public-key": device_public_key(device),
        "peers": relay.peer_key,
        "endpoints": relay.peer_key + "\t" + str(ipaddress.IPv4Address(relay.ipv4)) + ":" + str(port),
        "allowed-ips": relay.peer_key + "\t0.0.0.0/0",
    }
    for field, value in expected.items():
        actual = namespace.run([WG, "show", namespace.interface, field]).decode("ascii").strip()
        if actual != value:
            raise ManagerError("NETWORK_UNSAFE", "WireGuard public identity or peer configuration does not match.")
    routes = _json(namespace.run([IP, "-j", "-4", "route", "show", "table", "main"]))
    default = [route for route in routes if route.get("dst") == "default"]
    if len(default) != 1 or default[0].get("dev") != namespace.interface or default[0].get("gateway"):
        raise ManagerError("NETWORK_UNSAFE", "Default route does not match the tunnel.")
    if firewall_digest(namespace) != digest:
        raise ManagerError("NETWORK_UNSAFE", "Namespace firewall differs from the recorded policy.")
    if _json(namespace.run([IP, "-j", "-6", "address", "show"])):
        # ip -j address show may include interfaces with empty addr_info.
        addresses = _json(namespace.run([IP, "-j", "-6", "address", "show"]))
        if any(record.get("addr_info") for record in addresses):
            raise ManagerError("NETWORK_UNSAFE", "Unexpected IPv6 address in box namespace.")
    if _json(namespace.run([IP, "-j", "-6", "route", "show", "table", "all"])):
        raise ManagerError("NETWORK_UNSAFE", "Unexpected IPv6 route in box namespace.")


def recent_handshake(namespace: Namespace, relay: Relay, *, now: int | None = None) -> bool:
    raw = namespace.run([WG, "show", namespace.interface, "latest-handshakes"])
    try:
        peer, stamp = raw.decode("ascii").strip().split("\t")
        value = int(stamp)
        now = int(time.time()) if now is None else now
        return peer == relay.peer_key and 0 < value <= now and now - value <= 180
    except (ValueError, UnicodeError):
        return False


def remove_tunnel(namespace: Namespace) -> None:
    """Preserve the namespace firewall, even after deleting its only exit."""
    # Both locations are checked. Never remove an interface by prefix.
    local = _owned_link(namespace, namespace_links(namespace))
    host = _owned_link(namespace, host_links())
    if local and host:
        raise ManagerError("NETWORK_COLLISION", "Duplicate recorded interface identity; recovery required.")
    if local:
        namespace.run([IP, "link", "del", "dev", namespace.interface])
    if host:
        _run([IP, "link", "del", "dev", namespace.interface])
    if (_owned_link(namespace, namespace_links(namespace)) is not None
            or _owned_link(namespace, host_links()) is not None):
        raise ManagerError("RECOVERY_REQUIRED", "Tunnel removal could not be verified.")


def release_namespace(namespace: Namespace) -> None:
    """After tunnel removal and confirmed container termination."""
    namespace.verify()
    if (_owned_link(namespace, namespace_links(namespace)) is not None
            or _owned_link(namespace, host_links()) is not None):
        raise ManagerError("RECOVERY_REQUIRED", "Remove the recorded tunnel before releasing its namespace.")
    _run([UMOUNT, str(namespace.path)])
    info = namespace.path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_nlink != 1 or info.st_size != 0):
        raise ManagerError("RECOVERY_REQUIRED", "Unexpected namespace mount backing file; preserve it.")
    namespace.path.unlink()


def isolated_identity(box: Box) -> tuple[str, int]:
    """Read the actual pinned process namespace, without creating a handle."""
    verify_unmapped_user_namespace(box)
    pid = _json_inspect(box, "{{json .State.Pid}}")
    started = _process_identity(box, pid)
    fd = os.open(f"/proc/{pid}/ns/net", os.O_RDONLY | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        host = Path("/proc/self/ns/net").stat()
        if (info.st_dev, info.st_ino) == (host.st_dev, host.st_ino):
            raise ManagerError("NETWORK_UNSAFE", "Box shares the host network namespace.")
        prefix = [NSENTER, "--net=" + f"/proc/{os.getpid()}/fd/{fd}", "--", IP, "-j"]
        links = _json(_run([*prefix, "link", "show"]))
        routes4 = _json(_run([*prefix, "-4", "route", "show", "table", "main"]))
        routes6 = _json(_run([*prefix, "-6", "route", "show", "table", "main"]))
        if (not isinstance(links, list) or {item.get("ifname") for item in links} != {"lo"}
                or routes4 or routes6):
            raise ManagerError("NETWORK_UNSAFE", "Offline box has unexpected interfaces or routes.")
        current = Path(f"/proc/{pid}/ns/net").stat()
        if ((current.st_dev, current.st_ino) != (info.st_dev, info.st_ino)
                or _json_inspect(box, "{{json .State.Pid}}") != pid
                or _process_identity(box, pid) != started or inspect_managed(box) != "running"):
            raise ManagerError("RUNTIME_CHANGED", "Offline container changed during verification.")
        return started, info.st_ino
    finally:
        os.close(fd)
