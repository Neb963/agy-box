"""Single public Mullvad catalog adapter and fail-closed connection observation."""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import ipaddress
import json
from pathlib import Path
import signal
import ssl
import time
import urllib.request

from .errors import ManagerError
from .locking import lock_file, private_dir
from .model import relay_hostname
from .privatefile import read_private, write_private

CATALOG_URL = "https://api.mullvad.net/public/relays/wireguard/v2/"
MAX_CATALOG = 5 * 1024 * 1024
MAX_AGE = 24 * 60 * 60
MAX_OBSERVATION = 64 * 1024


def key32(value: object) -> str:
    if type(value) is not str or len(value) != 44:
        raise ValueError("invalid key")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("invalid key") from None
    if len(raw) != 32 or not any(raw) or base64.b64encode(raw).decode("ascii") != value:
        raise ValueError("invalid key")
    return value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("nonfinite value")


def strict_json(raw: bytes, limit: int):
    if type(raw) is not bytes or len(raw) > limit:
        raise ValueError("size")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_reject_constant)


def public_ip(value, version: int):
    if type(value) is not str or "%" in value:
        raise ValueError("invalid address")
    address = ipaddress.ip_address(value)
    if (address.version != version or not address.is_global or address.is_multicast
            or address.is_reserved or address.is_unspecified or address.is_loopback
            or address.is_link_local):
        raise ValueError("nonpublic endpoint")
    return address


def _text(value):
    if type(value) is not str or not value.strip() or len(value) > 128 or not value.isprintable():
        raise ValueError("invalid text")
    return value


@dataclass(frozen=True, slots=True)
class Relay:
    hostname: str
    country: str
    city: str
    active: bool
    ipv4: str
    ipv6: str | None
    peer_key: str


@dataclass(frozen=True, slots=True)
class Catalog:
    relays: tuple[Relay, ...]
    port_ranges: tuple[tuple[int, int], ...]

    def find(self, hostname: str) -> Relay | None:
        relay_hostname(hostname)
        return next((entry for entry in self.relays if entry.hostname == hostname), None)

    def require_active(self, hostname: str) -> Relay:
        entry = self.find(hostname)
        if entry is None or not entry.active:
            raise ManagerError("RELAY_UNAVAILABLE", "Selected relay is missing or inactive; select another relay explicitly.")
        return entry

    def search(self, query: str) -> tuple[Relay, ...]:
        if type(query) is not str or len(query) > 256:
            raise ManagerError("INVALID_ARGUMENT", "Invalid relay search.")
        needle = query.casefold()
        return tuple(entry for entry in self.relays if any(
            needle in field.casefold() for field in (entry.hostname, entry.country, entry.city)))

    def port(self, imported: int) -> int:
        if type(imported) is not int or not 1 <= imported <= 65535:
            raise ManagerError("INVALID_CONFIG", "Invalid imported endpoint port.")
        for candidate in (imported, 51820):
            if any(low <= candidate <= high for low, high in self.port_ranges):
                return candidate
        raise ManagerError("RELAY_PORT_UNSUPPORTED", "No supported imported or verified default relay port.")


def parse_catalog(raw: bytes) -> Catalog:
    try:
        value = strict_json(raw, MAX_CATALOG)
        locations, wg = value["locations"], value["wireguard"]
        if type(locations) is not dict or type(wg) is not dict:
            raise ValueError("schema")
        ports = wg["port_ranges"]
        if type(ports) is not list or not ports:
            raise ValueError("ports")
        ranges = []
        for pair in ports:
            if (type(pair) is not list or len(pair) != 2
                    or any(type(port) is not int for port in pair)
                    or not 1 <= pair[0] <= pair[1] <= 65535):
                raise ValueError("port range")
            ranges.append(tuple(pair))
        records = wg["relays"]
        if type(records) is not list or not records:
            raise ValueError("relays")
        result, names = [], set()
        for record in records:
            if type(record) is not dict:
                raise ValueError("relay")
            hostname = relay_hostname(record["hostname"])
            active = record["active"]
            if hostname in names or type(active) is not bool:
                raise ValueError("identity")
            names.add(hostname)
            location = locations[record["location"]]
            ipv6 = record.get("ipv6_addr_in")
            result.append(Relay(hostname, _text(location["country"]), _text(location["city"]),
                                active, str(public_ip(record["ipv4_addr_in"], 4)),
                                None if ipv6 is None else str(public_ip(ipv6, 6)),
                                key32(record["public_key"])))
        return Catalog(tuple(sorted(result, key=lambda entry: entry.hostname)), tuple(ranges))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, ManagerError):
        raise ManagerError("CATALOG_INVALID", "Public relay catalog is invalid; last valid cache is retained.") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def download_catalog() -> bytes:
    """Only from the fixed public HTTPS endpoint, no proxy or redirects.

    Called by a one-shot main-thread helper; the alarm bounds DNS and slow reads.
    """
    def expired(_signum, _frame):
        raise TimeoutError("catalog deadline")

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(),
                                         urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    previous = signal.signal(signal.SIGALRM, expired)
    previous_timer = signal.setitimer(signal.ITIMER_REAL, 10)
    started = time.monotonic()
    try:
        with opener.open(urllib.request.Request(CATALOG_URL, headers={"Accept": "application/json"}),
                         timeout=10) as response:
            if response.status != 200 or response.geturl() != CATALOG_URL:
                raise ValueError("response")
            raw = response.read(MAX_CATALOG + 1)
        if len(raw) > MAX_CATALOG:
            raise ValueError("size")
        return raw
    except (OSError, ValueError):
        raise ManagerError("CATALOG_FETCH_FAILED", "Cannot fetch public relay catalog; retry.") from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if previous_timer[0]:
            signal.setitimer(signal.ITIMER_REAL,
                             max(0.000001, previous_timer[0] - (time.monotonic() - started)),
                             previous_timer[1])


@dataclass(frozen=True, slots=True)
class CatalogStatus:
    catalog: Catalog
    fetched_at: int
    stale: bool


def _cached(path: Path, now: int):
    try:
        data = read_private(path, MAX_CATALOG + 64)
    except FileNotFoundError:
        return None
    try:
        header, raw = data.split(b"\n", 1)
        timestamp, failed = header.split(b" ")
        fetched = int(timestamp)
        if not 0 < fetched <= now or failed not in (b"0", b"1"):
            raise ValueError("timestamp")
        return CatalogStatus(parse_catalog(raw), fetched, failed == b"1" or now - fetched >= MAX_AGE), raw
    except (ValueError, ManagerError):
        return None


def catalog_status(root: Path, *, refresh: bool = False, now: int | None = None) -> CatalogStatus:
    private_dir(root)
    cache = private_dir(root / "catalog", create=True)
    path = cache / "relays"
    now = int(time.time()) if now is None else now
    with lock_file(cache / "refresh.lock"):
        current = _cached(path, now)
        if current and not current[0].stale and not refresh:
            return current[0]
        try:
            raw = download_catalog()
            catalog = parse_catalog(raw)
        except ManagerError:
            if current is None:
                raise ManagerError("CATALOG_UNAVAILABLE", "No valid relay catalog; retry the public fetch.") from None
            previous, raw = current
            write_private(path, str(previous.fetched_at).encode() + b" 1\n" + raw)
            return CatalogStatus(previous.catalog, previous.fetched_at, True)
        write_private(path, str(now).encode() + b" 0\n" + raw)
        return CatalogStatus(catalog, now, False)


@dataclass(frozen=True, slots=True)
class Observation:
    status: str
    observed_exit: str | None = None
    observed_hostname: str | None = None


def observe_connection(raw: bytes | None, selected: str) -> Observation:
    """A successful handshake is not positive selected-relay identity evidence."""
    relay_hostname(selected)
    if raw is None:
        return Observation("Unknown")
    try:
        data = strict_json(raw, MAX_OBSERVATION)
        if type(data) is not dict:
            raise ValueError("schema")
        flag = data.get("mullvad_exit_ip")
        value = data.get("ip")
        try:
            exit_ip = None if value is None else str(public_ip(value, 4))
        except ValueError:
            exit_ip = None
        hostname = data.get("mullvad_exit_ip_hostname")
        if hostname is not None:
            if type(hostname) is not str:
                raise ValueError("hostname")
            hostname = relay_hostname(hostname.lower().removesuffix("."))
        if flag is False:
            return Observation("Offline", exit_ip, hostname)
        if flag is not True or hostname is None or exit_ip is None:
            return Observation("Unknown", exit_ip, hostname)
        return Observation("Verified" if hostname == selected else "Mismatch", exit_ip, hostname)
    except (ValueError, TypeError, RecursionError, ManagerError):
        return Observation("Unknown")
