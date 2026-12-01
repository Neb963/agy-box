"""Durable reservations and verified lifecycle orchestration.

The public helper will launch long operations in supervised transient workers
(P5b). These internal functions already serialize by box and retain uncertain
resource identities for recovery. No arbitrary public network commands.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from .auth import ensure_authentication
from .errors import ManagerError
from .journal import record_intent, transition, utc_now
from .locking import admission_lock, box_locks
from .model import Box, box_id, container_id, relay_hostname
from .netns import (Namespace, apply_firewall, configure_tunnel, device_public_key,
                    firewall_digest, host_addresses, host_links, pin_namespace,
                    recent_handshake, release_namespace, remove_tunnel, verify_tunnel, verify_current_namespace,
                    isolated_identity)
from .relay import Catalog, Observation, Relay, catalog_status, key32, observe_connection
from .resolver import replace_resolver
from .runtime import (_docker_output, inspect_managed, require_daemon_compatible,
                      require_memory_admission, start_isolated, stop_container, registered_presence, STOPPED)
from .state import State
from .wireguard_config import Device, read_device

MIB = 1024**2


@dataclass(frozen=True, slots=True)
class StartResult:
    operation: str | None
    docker_state: str
    observation: Observation


def _boot_id() -> str:
    value = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value):
        raise ManagerError("NETWORK_INVALID", "Cannot validate host boot identity.")
    return value


def _resource(state: State, box: Box):
    row = state.connection.execute("SELECT * FROM network_resources WHERE box_id=?", (box.id,)).fetchone()
    if row and row["container"] != box.container:
        raise ManagerError("RECOVERY_REQUIRED", "Recorded network resource belongs to another container generation.")
    return row


def _ns(row) -> Namespace:
    return Namespace(row["operation_id"], row["box_id"], row["container"], row["ns_device"], row["ns_inode"])


def _phase(state: State, box: Box, phase: str) -> None:
    with state.transaction():
        updated = state.connection.execute("UPDATE network_resources SET phase=? WHERE box_id=?", (phase, box.id))
        if updated.rowcount != 1:
            raise ManagerError("RECOVERY_REQUIRED", "Network resource journal disappeared.")


def reserve_start(root: Path, state: State, box: Box, device_key: str, peer_key: str, *,
                  total_memory: int, kind: str = "start", previous: str | None = None) -> str:
    """Atomic same-peer and memory admission. Caller holds the box lock."""
    try:
        key32(device_key)
        key32(peer_key)
    except ValueError:
        raise ManagerError("INVALID_CONFIG", "Invalid public peer reservation identity.") from None
    with admission_lock(root / "locks"), state.transaction():
        state.require_box_idle(box.id)
        if (state.connection.execute("SELECT 1 FROM runtime_reservations WHERE box_id=?", (box.id,)).fetchone()
                or _resource(state, box)):
            raise ManagerError("RECOVERY_REQUIRED", "Existing runtime reservation requires reconciliation.")
        if state.connection.execute(
                "SELECT 1 FROM relay_reservations WHERE device_public_key=? AND peer_public_key=?",
                (device_key, peer_key)).fetchone():
            raise ManagerError("RELAY_BUSY", "This imported device already has an active or pending tunnel to the selected peer.")
        limits = [row[0] * MIB for row in state.connection.execute("SELECT memory_mib FROM runtime_reservations")]
        require_memory_admission(total_memory, limits, box.memory_mib * MIB)
        payload = {"relay": box.relay, "previous_relay": previous}
        operation = record_intent(state, kind, [box.id], payload)
        state.connection.execute("INSERT INTO runtime_reservations VALUES (?, ?)", (box.id, box.memory_mib))
        state.connection.execute("INSERT INTO relay_reservations VALUES (?, ?, ?)", (box.id, device_key, peer_key))
        if previous is not None:
            changed = state.connection.execute("UPDATE boxes SET relay=? WHERE id=? AND relay=?",
                                               (box.relay, box.id, previous))
            if changed.rowcount != 1:
                raise ManagerError("RECOVERY_REQUIRED", "Relay selection changed before reservation.")
        transition(state, operation, "active")
        return operation


def _store_observation(state: State, box: Box, observation: Observation) -> None:
    state.connection.execute(
        """INSERT INTO network_observations VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(box_id) DO UPDATE SET observed_utc=excluded.observed_utc,
           relay=excluded.relay, status=excluded.status, observed_exit=excluded.observed_exit,
           observed_hostname=excluded.observed_hostname""",
        (box.id, utc_now(), box.relay, observation.status, observation.observed_exit, observation.observed_hostname))


def _record_namespace(state: State, box: Box, namespace: Namespace, relay: Relay, port: int) -> None:
    with state.transaction():
        state.connection.execute(
            """INSERT INTO network_resources VALUES (?, ?, ?, ?, ?, ?, 'pin_intent', ?, ?, ?, ?, ?, NULL, NULL)""",
            (box.id, namespace.operation, namespace.container, _boot_id(), namespace.device, namespace.inode,
             relay.hostname, relay.peer_key, relay.ipv4, port, box.mtu))


def _configured(state: State, box: Box, digest: str, hosts: tuple[str, ...]) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ManagerError("NETWORK_INVALID", "Invalid firewall policy identity.")
    with state.transaction():
        updated = state.connection.execute(
            "UPDATE network_resources SET phase='configured', firewall_digest=?, hosts_json=? WHERE box_id=?",
            (digest, json.dumps(hosts), box.id))
        if updated.rowcount != 1:
            raise ManagerError("RECOVERY_REQUIRED", "Network resource journal disappeared.")


def probe_connection(box: Box) -> Observation:
    """Bounded HTTPS from the box. Observation is not a malicious-root proof."""
    if inspect_managed(box) != "running":
        return Observation("Offline")
    try:
        raw = _docker_output(["exec", "--user", "1000:1000", container_id(box.container),
                              "/usr/bin/curl", "--disable", "--noproxy", "*", "--proto", "=https",
                              "--connect-timeout", "5", "--max-time", "10", "--max-filesize", "65536",
                              "--fail", "--silent", "https://am.i.mullvad.net/json"], timeout=15)
    except ManagerError:
        raw = None
    return observe_connection(raw, box.relay)


def _probe(box: Box, namespace: Namespace, relay: Relay) -> Observation:
    result = probe_connection(box)
    if not recent_handshake(namespace, relay):
        return Observation("Offline", result.observed_exit, result.observed_hostname)
    return result


def _empty_handle(namespace: Namespace) -> None:
    try:
        info = namespace.path.lstat()
    except FileNotFoundError:
        return
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1 or info.st_size != 0):
        raise ManagerError("RECOVERY_REQUIRED", "Unexpected namespace backing file; preserved.")
    namespace.path.unlink()


def _teardown(root: Path, state: State, box: Box) -> None:
    """Caller holds box lock and durable operation intent.

    Retain reservations until interface and container termination are verified.
    Missing same-boot namespace identity is not proof of teardown.
    """
    row = _resource(state, box)
    if row:
        namespace = _ns(row)
        same_boot = row["boot_id"] == _boot_id()
        handle = None
        try:
            handle = namespace.path.stat()
        except FileNotFoundError:
            pass
        pinned = handle is not None and (handle.st_dev, handle.st_ino) == (namespace.device, namespace.inode)
        if not same_boot:
            if handle is not None or any(link.get("ifname") == namespace.interface for link in host_links()):
                raise ManagerError("RECOVERY_REQUIRED", "Unexpected resource survived or reused a previous boot identity.")
            stop_container(box)
        elif pinned:
            namespace.verify()
            remove_tunnel(namespace)
            _phase(state, box, "tunnel_removed")
            stop_container(box)
            _phase(state, box, "stopped")
            release_namespace(namespace)
        else:
            # pin_intent precedes all interface creation; stopped follows
            # verified removal and stop, before namespace unmount.
            if row["phase"] not in ("pin_intent", "stopped"):
                stop_container(box)
                raise ManagerError("RECOVERY_REQUIRED", "Recorded namespace handle is missing; cannot prove tunnel removal.")
            if any(link.get("ifname") == namespace.interface for link in host_links()):
                raise ManagerError("RECOVERY_REQUIRED", "Unexpected remaining host interface; preserved.")
            stop_container(box)
            _empty_handle(namespace)
    else:
        stop_container(box)
    if inspect_managed(box) not in STOPPED:
        raise ManagerError("RECOVERY_REQUIRED", "Container termination could not be verified.")
    with admission_lock(root / "locks"), state.transaction():
        state.connection.execute("DELETE FROM network_resources WHERE box_id=?", (box.id,))
        state.connection.execute("DELETE FROM relay_reservations WHERE box_id=?", (box.id,))
        state.connection.execute("DELETE FROM runtime_reservations WHERE box_id=?", (box.id,))
        state.connection.execute("DELETE FROM settings WHERE key=?", ("offline:" + box.id,))


def _finish_failed(root: Path, state: State, box: Box, operation: str,
                   observation: Observation, previous: str | None) -> None:
    try:
        _teardown(root, state, box)
    except (ManagerError, OSError):
        with state.transaction():
            transition(state, operation, "recovery_required")
        raise ManagerError("RECOVERY_REQUIRED", "Start/stop cleanup could not be proven. Reservation retained; retry recovery.") from None
    with admission_lock(root / "locks"), state.transaction():
        _store_observation(state, box, observation)
        if previous is not None:
            state.connection.execute("UPDATE boxes SET relay=? WHERE id=?", (previous, box.id))
        transition(state, operation, "failed")


def _start_locked(root: Path, state: State, box: Box, *, kind: str = "start",
                  previous: str | None = None) -> StartResult:
    require_daemon_compatible()
    status = inspect_managed(box)
    if status == "running" and previous is None:
        observation = _observe_locked(root, state, box)
        return StartResult(None, inspect_managed(box), observation)
    if status not in STOPPED:
        raise ManagerError("RUNTIME_STATE", "Box is not in a verified stopped state.")
    catalog = catalog_status(root).catalog
    relay = catalog.require_active(box.relay)
    device = read_device(root)
    port = catalog.port(device.original_port)
    # Admission reservations cover manager starts, including pending operations.
    # Detect independently started managed containers before admitting more.
    for other in state.boxes():
        if other.id == box.id or other.container is None:
            continue
        if inspect_managed(other) == "running" and not state.connection.execute(
                "SELECT 1 FROM runtime_reservations WHERE box_id=?", (other.id,)).fetchone():
            raise ManagerError("RECOVERY_REQUIRED", "A managed running box has no memory reservation; reconcile it first.")
    total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    operation = reserve_start(root, state, box, device_public_key(device), relay.peer_key,
                              total_memory=total, kind=kind, previous=previous)
    try:
        replace_resolver(root, box, device.dns)
        start_isolated(root, box)
        ensure_authentication(root, box)
        with pin_namespace(box, operation, lambda ns: _record_namespace(state, box, ns, relay, port)) as namespace:
            _phase(state, box, "pinned")
            verify_current_namespace(box, namespace)
            hosts = host_addresses()
            digest = configure_tunnel(namespace, device, relay, port, mtu=box.mtu, hosts=hosts)
            _configured(state, box, digest, hosts)
            verify_current_namespace(box, namespace)
            observation = _probe(box, namespace, relay)
            verify_current_namespace(box, namespace)
            verify_tunnel(namespace, device, relay, port, mtu=box.mtu, digest=digest)
        if observation.status == "Verified":
            with state.transaction():
                _store_observation(state, box, observation)
                transition(state, operation, "committed")
            return StartResult(operation, "running", observation)
    except (ManagerError, OSError) as error:
        _finish_failed(root, state, box, operation, Observation("Offline"), previous)
        if isinstance(error, ManagerError):
            raise
        raise ManagerError("NETWORK_COMMAND", "Host network setup failed; box stopped safely.") from None
    _finish_failed(root, state, box, operation, observation, previous)
    return StartResult(operation, "stopped", observation)


def start_box(root: Path, state: State, value: str) -> StartResult:
    with box_locks(root / "locks", [value]):
        state.require_box_idle(value)
        return _start_locked(root, state, state.get_box(value))


def _stop_locked(root: Path, state: State, box: Box) -> str | None:
    state.require_box_idle(box.id)
    if inspect_managed(box) in STOPPED and not _resource(state, box) and not state.connection.execute(
            "SELECT 1 FROM runtime_reservations WHERE box_id=?", (box.id,)).fetchone() and not state.connection.execute(
            "SELECT 1 FROM relay_reservations WHERE box_id=?", (box.id,)).fetchone():
        return None
    with admission_lock(root / "locks"), state.transaction():
        operation = record_intent(state, "stop", [box.id], {})
        transition(state, operation, "active")
    try:
        _teardown(root, state, box)
        with state.transaction():
            _store_observation(state, box, Observation("Offline"))
            transition(state, operation, "committed")
    except (ManagerError, OSError):
        with state.transaction():
            transition(state, operation, "recovery_required")
        raise ManagerError("RECOVERY_REQUIRED", "Stop could not prove resource teardown; reservation retained.") from None
    return operation


def stop_box(root: Path, state: State, value: str) -> str | None:
    with box_locks(root / "locks", [value]):
        return _stop_locked(root, state, state.get_box(value))


def reconnect_box(root: Path, state: State, value: str) -> StartResult:
    with box_locks(root / "locks", [value]):
        box = state.get_box(value)
        _stop_locked(root, state, box)
        return _start_locked(root, state, box, kind="reconnect")


def switch_relay(root: Path, state: State, value: str, selected: str, *,
                 confirmed: bool = False) -> StartResult:
    relay_hostname(selected)
    if type(confirmed) is not bool:
        raise ManagerError("INVALID_ARGUMENT", "Invalid stop/start confirmation.")
    with box_locks(root / "locks", [value]):
        state.require_box_idle(value)
        box = state.get_box(value)
        catalog_status(root).catalog.require_active(selected)
        status = inspect_managed(box)
        if status == "unprovisioned":
            # Do not change a failed creation's settings until all possible
            # container generations are positively absent.
            registered_presence(box)
        if status in STOPPED or status == "unprovisioned":
            if _resource(state, box) or state.connection.execute(
                    "SELECT 1 FROM runtime_reservations WHERE box_id=?", (box.id,)).fetchone() or state.connection.execute(
                    "SELECT 1 FROM relay_reservations WHERE box_id=?", (box.id,)).fetchone():
                raise ManagerError("RECOVERY_REQUIRED", "Reconcile stopped runtime resources before changing relay.")
            with admission_lock(root / "locks"), state.transaction():
                operation = record_intent(state, "switch-relay", [box.id],
                                          {"relay": selected, "previous_relay": box.relay})
                state.connection.execute("UPDATE boxes SET relay=? WHERE id=?", (selected, box.id))
                _store_observation(state, replace(box, relay=selected), Observation("Offline"))
                transition(state, operation, "committed")
            return StartResult(operation, "unprovisioned" if status == "unprovisioned" else "stopped", Observation("Offline"))
        if status != "running" or not confirmed:
            raise ManagerError("CONFIRM_STOP_START", "Confirm stopping the running box before changing its relay.")
        _stop_locked(root, state, box)
        return _start_locked(root, state, replace(box, relay=selected), kind="switch-relay", previous=box.relay)


def _observe_locked(root: Path, state: State, box: Box) -> Observation:
    status = inspect_managed(box)
    if status in STOPPED:
        return Observation("Offline")
    row = _resource(state, box)
    if status != "running":
        return Observation("Unknown")
    if not row and offline_record(state, box):
        try:
            verify_offline(root, state, box)
        except (ManagerError, OSError):
            _stop_locked(root, state, box)
        return Observation("Offline")
    if not row or row["phase"] != "configured" or row["boot_id"] != _boot_id():
        _stop_locked(root, state, box)
        return Observation("Offline")
    try:
        namespace = _ns(row)
        verify_current_namespace(box, namespace)
        device = read_device(root)
        relay = Relay(row["relay"], "", "", True, row["endpoint"], None, row["peer_key"])
        if relay.hostname != box.relay:
            raise ManagerError("NETWORK_UNSAFE", "Recorded tunnel selection differs from desired relay.")
        digest = row["firewall_digest"]
        verify_tunnel(namespace, device, relay, row["port"], mtu=row["mtu"], digest=digest)
        hosts = host_addresses()
        if tuple(json.loads(row["hosts_json"])) != hosts:
            digest = apply_firewall(namespace, device, hosts, fresh=False)
            _configured(state, box, digest, hosts)
        observation = _probe(box, namespace, relay)
        verify_current_namespace(box, namespace)
        verify_tunnel(namespace, device, relay, row["port"], mtu=row["mtu"], digest=digest)
    except (ManagerError, OSError, ValueError, TypeError):
        # Identity or policy loss is not merely an unreachable HTTPS endpoint.
        # Attempt verified stop; never pretend an unsafe running box is ready.
        _stop_locked(root, state, box)
        return Observation("Offline")
    with state.transaction():
        _store_observation(state, box, observation)
    return observation


def observe_box(root: Path, state: State, value: str) -> Observation:
    with box_locks(root / "locks", [value]):
        state.require_box_idle(value)
        return _observe_locked(root, state, state.get_box(value))


def offline_record(state: State, box: Box) -> bool:
    row = state.connection.execute("SELECT value FROM settings WHERE key=?", ("offline:" + box.id,)).fetchone()
    return bool(row and row[0] == box.container + ":" + _boot_id()) if box.container else False


def verify_offline(root: Path, state: State, box: Box) -> tuple[str, int]:
    from .runtime import verify_config, verify_mount_contexts
    if (not offline_record(state, box) or _resource(state, box)
            or state.connection.execute("SELECT 1 FROM relay_reservations WHERE box_id=?", (box.id,)).fetchone()
            or not state.connection.execute("SELECT 1 FROM runtime_reservations WHERE box_id=?", (box.id,)).fetchone()):
        raise ManagerError("NETWORK_UNSAFE", "No verified explicit offline start for this container.")
    verify_config(root, box)
    verify_mount_contexts(root, box, running=True)
    return isolated_identity(box)


def offline_start(root: Path, state: State, value: str) -> dict:
    """Explicit shell-only recovery path; never activates a tunnel."""
    require_daemon_compatible()
    with box_locks(root / "locks", [value]):
        state.require_box_idle(value)
        box = state.get_box(value)
        if inspect_managed(box) == "running" and offline_record(state, box):
            verify_offline(root, state, box)
        else:
            if inspect_managed(box) not in STOPPED:
                raise ManagerError("RUNTIME_STATE", "Stop the box before requesting offline start.")
            for other in state.boxes():
                if (other.id != box.id and other.container and inspect_managed(other) == "running"
                        and not state.connection.execute("SELECT 1 FROM runtime_reservations WHERE box_id=?", (other.id,)).fetchone()):
                    raise ManagerError("RECOVERY_REQUIRED", "A running box has no memory reservation.")
            total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
            with admission_lock(root / "locks"), state.transaction():
                if (_resource(state, box) or state.connection.execute(
                        "SELECT 1 FROM runtime_reservations WHERE box_id=?", (value,)).fetchone()
                        or state.connection.execute("SELECT 1 FROM relay_reservations WHERE box_id=?", (value,)).fetchone()):
                    raise ManagerError("RECOVERY_REQUIRED", "Previous runtime resources need reconciliation.")
                limits = [r[0] * MIB for r in state.connection.execute("SELECT memory_mib FROM runtime_reservations")]
                require_memory_admission(total, limits, box.memory_mib * MIB)
                operation = record_intent(state, "offline-start", [value], {})
                state.connection.execute("INSERT INTO runtime_reservations VALUES (?,?)", (value, box.memory_mib))
                state.connection.execute("INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                         ("offline:" + value, box.container + ":" + _boot_id()))
                transition(state, operation, "active")
            try:
                replace_resolver(root, box, ("127.0.0.1",))
                start_isolated(root, box)
                verify_offline(root, state, box)
            except (ManagerError, OSError):
                _finish_failed(root, state, box, operation, Observation("Offline"), None)
                raise
            with state.transaction():
                _store_observation(state, box, Observation("Offline"))
                transition(state, operation, "committed")
        try:
            ensure_authentication(root, box)
            auth = "ready"
        except ManagerError as error:
            if not error.code.startswith("AUTH_"):
                raise
            auth = error.code
        return {"docker_state": "running", "observation": {"status": "Offline"}, "authentication": auth}
