"""Narrow one-device WireGuard import; no hooks, commands or secret serialization to state."""
from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
from pathlib import Path
import re

from .errors import ManagerError
from .locking import private_dir
from .privatefile import read_private, write_private
from .relay import key32, public_ip

MAX_CONFIG = 64 * 1024
_INTERFACE = {"PrivateKey", "Address", "DNS"}
_PEER = {"PublicKey", "AllowedIPs", "Endpoint"}


def _list(value):
    parts = tuple(part.strip() for part in value.split(","))
    if not parts or any(not part or "%" in part for part in parts):
        raise ValueError("list")
    return parts


def _tunnel_address(value):
    if "/" not in value or "%" in value:
        raise ValueError("address")
    address = ipaddress.ip_interface(value)
    ip = address.ip
    if (ip.is_unspecified or ip.is_multicast or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_global):
        raise ValueError("tunnel address")
    return address


def _dns(value):
    ip = ipaddress.IPv4Address(value)
    if ip.is_unspecified or ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_reserved:
        raise ValueError("dns")
    return str(ip)


def _endpoint(value):
    pattern = r"(?:\[([^\]]+)\]|([^:\[\]]+)):(\d{1,5})"
    match = re.fullmatch(pattern, value, re.ASCII)
    if match is None:
        raise ValueError("endpoint")
    addr = public_ip(match[1] or match[2], 6 if match[1] else 4)
    port = int(match[3])
    if not 1 <= port <= 65535:
        raise ValueError("port")
    return str(addr), port


@dataclass(frozen=True, slots=True)
class Device:
    private_key: str = field(repr=False)
    address: str
    ipv6: str | None
    dns: tuple[str, ...]
    original_peer: str
    original_endpoint: str
    original_port: int
    ipv6_default: bool


def parse_config(raw: bytes) -> Device:
    try:
        if type(raw) is not bytes or not 1 <= len(raw) <= MAX_CONFIG:
            raise ValueError("size")
        sections = {}
        current = None
        for raw_line in raw.decode("utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if line in ("[Interface]", "[Peer]"):
                current = line
                if current in sections:
                    raise ValueError("duplicate section")
                sections[current] = {}
                continue
            if current is None or "=" not in line:
                raise ValueError("field")
            name, value = (part.strip() for part in line.split("=", 1))
            allowed = _INTERFACE if current == "[Interface]" else _PEER
            if name not in allowed or name in sections[current] or not value or not value.isprintable():
                raise ValueError("unsupported field")
            sections[current][name] = value
        interface, peer = sections["[Interface]"], sections["[Peer]"]
        if set(interface) != _INTERFACE or set(peer) != _PEER:
            raise ValueError("required field")
        addresses = tuple(_tunnel_address(value) for value in _list(interface["Address"]))
        v4 = [str(address) for address in addresses if address.version == 4]
        v6 = [str(address) for address in addresses if address.version == 6]
        if len(v4) != 1 or len(v6) > 1:
            raise ValueError("address count")
        dns = tuple(_dns(value) for value in _list(interface["DNS"]))
        if not 1 <= len(dns) <= 3 or len(set(dns)) != len(dns):
            raise ValueError("dns count")
        # Mullvad's configuration generator can spell ::/0 as ::0/0.
        # Compare networks, not their spelling; never accept host bits,
        # non-default routes or duplicate aliases.
        try:
            allowed = tuple(str(ipaddress.ip_network(value, strict=True))
                            for value in _list(peer["AllowedIPs"]))
        except ValueError:
            raise ValueError("allowed IPs") from None
        if set(allowed) not in ({"0.0.0.0/0"}, {"0.0.0.0/0", "::/0"}) or len(allowed) != len(set(allowed)):
            raise ValueError("allowed IPs")
        endpoint, port = _endpoint(peer["Endpoint"])
        return Device(key32(interface["PrivateKey"]), v4[0], v6[0] if v6 else None,
                      dns, key32(peer["PublicKey"]), endpoint, port, "::/0" in allowed)
    except (ValueError, KeyError, TypeError, UnicodeError) as error:
        # Never include arbitrary exception text: ipaddress errors can
        # contain input values. Map only known constant reasons.
        reasons = {
            "size": "The file is empty or exceeds 64 KiB.",
            "duplicate section": "Expected exactly one Interface and one Peer section.",
            "field": "Expected a plain WireGuard .conf file with Interface and Peer sections.",
            "unsupported field": "A field is unsupported, repeated or empty. Use a standard single-peer configuration without hooks or custom options.",
            "required field": "A required Interface or Peer field is missing.",
            "address": "The tunnel address must include its prefix length.",
            "address count": "Expected one IPv4 tunnel address and at most one IPv6 tunnel address.",
            "tunnel address": "The tunnel address is not a supported private address.",
            "dns": "Invalid IPv4 DNS server.",
            "dns count": "Expected one to three distinct IPv4 DNS servers.",
            "allowed IPs": "AllowedIPs must contain only the full IPv4 default route and optional IPv6 default route, without duplicates.",
            "invalid key": "A WireGuard key is invalid.",
            "endpoint": "Expected a numeric peer endpoint and port.",
            "nonpublic endpoint": "The peer endpoint must be a public IP address.",
            "port": "The endpoint port is outside the valid range.",
        }
        if isinstance(error, KeyError):
            detail = "A required Interface or Peer section is missing."
        else:
            detail = reasons.get(str(error), "Invalid address, DNS, endpoint, list or file encoding.")
        raise ManagerError("INVALID_CONFIG", detail + " No key was imported.") from None


def normalized(device: Device) -> bytes:
    """Only for the private file; never expose through an RPC or log."""
    addresses = device.address + (", " + device.ipv6 if device.ipv6 else "")
    allowed = "0.0.0.0/0" + (", ::/0" if device.ipv6_default else "")
    endpoint = device.original_endpoint
    if ":" in endpoint:
        endpoint = "[" + endpoint + "]"
    return (f"[Interface]\nPrivateKey = {device.private_key}\nAddress = {addresses}\n"
            f"DNS = {', '.join(device.dns)}\n\n[Peer]\nPublicKey = {device.original_peer}\n"
            f"AllowedIPs = {allowed}\nEndpoint = {endpoint}:{device.original_port}\n").encode("ascii")


def import_device(root: Path, raw: bytes) -> None:
    """Caller holds admission lock; initial import only, never replace a key."""
    device = parse_config(raw)
    private_dir(root)
    directory = private_dir(root / "secrets", create=True)
    try:
        write_private(directory / "wireguard.conf", normalized(device), replace=False)
    except FileExistsError:
        raise ManagerError("DEVICE_ALREADY_IMPORTED", "A device is already imported; no credentials were changed.") from None


def read_device(root: Path) -> Device:
    private_dir(root)
    try:
        return parse_config(read_private(root / "secrets" / "wireguard.conf", MAX_CONFIG))
    except (OSError, ManagerError):
        raise ManagerError("DEVICE_UNAVAILABLE", "Imported device is missing or invalid; no connection can start.") from None
