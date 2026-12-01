"""Rebuild one stopped box using independent private data and a new generation.

Before candidate creation, archive the untouched original directory by inode
and install a verified independent clone. Keep the old container until the
candidate is stopped and verified. Before durable retirement, rollback restores
the original inode and old generation; afterwards recovery completes retirement.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import json
import os
from pathlib import Path
from typing import Callable

from .auth import ensure_authentication, read_unlock_secret
from .deletion import (_fail, _identity, _private_identity, _reservation, _verify_roots,
                       _probe, _recover_probe, _save, _write)
from .errors import ManagerError
from .journal import record_intent, transition
from .locking import admission_lock, box_locks, private_dir
from .model import Box, box_id, container_id, new_id
from .network_lifecycle import _boot_id, _stop_locked, _store_observation
from .private_clone import clone_private, private_manifest, verify_private_labels
from .privatefile import fsync_dir
from .relay import Observation
from .resolver import _mount_label
from .runtime import (BOX_LABEL, STOPPED, _inventory, _json_inspect, create_container,
                      image_id, inspect_managed, registered_presence, remove_stopped_container,
                      require_daemon_compatible, require_memory_admission, require_no_mounts,
                      start_isolated, stop_container, verify_config, verify_mount_contexts)
from .state import JOURNAL_VERSION, State
from .storage import Identity, Root, private_root
from .transaction import _rename

_PHASES = {"preparing", "swapping", "validating", "retiring", "committed", "rolled_back"}
_MIB = 1024**2


def _candidate(old: Box, value: str) -> Box:
    result = replace(old, container=container_id(value))
    if result.container == old.container:
        _fail("Replacement generation equals the original container.")
    return result


def _generations(old: Box, operation: str, recorded: str | None):
    """Verify exact IDs and generation labels; never adopt or remove by name."""
    original = container_id(old.container)
    labelled = _inventory("label=" + BOX_LABEL + "=" + old.id)
    old_exact = _inventory("id=" + original)
    if old_exact not in (set(), {original}) or (original in labelled) != bool(old_exact):
        _fail("Original runtime inventory and labels disagree.")
    old_status = inspect_managed(old) if old_exact else "absent"
    remaining = labelled - {original}
    if len(remaining) > 1:
        _fail("Unexpected additional container generations; preserve them.")
    if recorded is not None:
        recorded = container_id(recorded)
        if remaining - {recorded} or _inventory("id=" + recorded) != remaining:
            _fail("Recorded candidate inventory and labels disagree.")
    if not remaining:
        return old_status, None, "absent"
    candidate = _candidate(old, next(iter(remaining)))
    return old_status, candidate, inspect_managed(candidate, operation_id=operation)


def _load(state: State, operation: str):
    row = state.connection.execute(
        "SELECT o.kind,o.status,o.journal_version,p.payload_json FROM operations o "
        "JOIN operation_payloads p ON p.operation_id=o.id WHERE o.id=?", (box_id(operation),)).fetchone()
    if row is None or row["kind"] != "rebuild" or row["journal_version"] != JOURNAL_VERSION:
        _fail("Rebuild journal missing or unsupported.")
    try:
        payload = json.loads(row["payload_json"])
        record = payload["rebuild"]
        old = Box(**record["box"])
        container_id(old.container)
        image_id(record["image"])
        affected = [r[0] for r in state.connection.execute(
            "SELECT box_id FROM operation_boxes WHERE operation_id=?", (operation,))]
        if (record["version"] != 1 or record["phase"] not in _PHASES or affected != [old.id]
                or type(record["candidate_pending"]) is not bool or type(record["probe_started"]) is not bool
                or type(record["boot"]) is not str):
            raise ValueError()
        for field in ("data", "boxes", "backups", "original"):
            if _identity(record[field]) is None:
                raise ValueError()
        for field in ("archive_parent", "replacement"):
            _identity(record[field])
        if record["phase"] in ("swapping", "validating", "retiring", "committed"):
            if _identity(record["archive_parent"]) is None or _identity(record["replacement"]) is None:
                raise ValueError()
        if record["probe_identity"] is not None:
            if Identity.from_json(record["probe_identity"]).kind != "file" or not record["probe_started"]:
                raise ValueError()
        candidate = None if record["candidate"] is None else _candidate(old, record["candidate"])
        if candidate is not None and record["candidate_pending"]:
            raise ValueError()
        retiring = record["phase"] in ("retiring", "committed")
        if retiring and candidate is None:
            raise ValueError()
        if record["phase"] in ("committed", "rolled_back") and row["status"] != record["phase"]:
            raise ValueError()
        if row["status"] not in ("committed", "rolled_back") and state.get_box(old.id) != (candidate if retiring else old):
            raise ValueError()
    except (KeyError, TypeError, ValueError, ManagerError):
        _fail("Malformed or changed rebuild journal; preserve original and replacement.")
    return payload, row["status"], old


def _paths(record: dict, operation: str):
    return (("boxes", record["box"]["id"]), ("backups", operation, "replacement"),
            ("backups", operation, "box"))


def _locations(data: Path, base: Root, record: dict, operation: str):
    _verify_roots(data, base, record, operation)
    paths = _paths(record, operation)
    require_no_mounts(data.joinpath(*paths[1]))
    values = tuple(base.identity_at(path) for path in paths)
    for path, value in zip(paths, values, strict=True):
        if value is not None and _private_identity(base, path) != value:
            _fail("Rebuild directory identity or ownership changed.")
    old, new = _identity(record["original"]), _identity(record["replacement"])
    if new is None:
        if values[0] != old or values[2] is not None or record["phase"] != "preparing":
            _fail("Unverified replacement has unexpected publication state.")
    elif values not in ((old, new, None), (None, new, old), (new, None, old)):
        _fail("Rebuild data identities disagree with the recorded rename states.")
    return paths, values


def _reserve_memory(data: Path, state: State, old: Box) -> None:
    # Do not hold admission while inspecting Docker or starting a container.
    for other in state.boxes():
        if other.id != old.id and other.container is not None and inspect_managed(other) == "running":
            if not state.connection.execute("SELECT 1 FROM runtime_reservations WHERE box_id=?", (other.id,)).fetchone():
                _fail("A managed running box has no memory reservation.")
    total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    with admission_lock(data / "locks"), state.transaction():
        if _reservation(state, old):
            _fail("Original box has unsettled reservations.")
        limits = [row[0] * _MIB for row in state.connection.execute("SELECT memory_mib FROM runtime_reservations")]
        require_memory_admission(total, limits, old.memory_mib * _MIB)
        state.connection.execute("INSERT INTO runtime_reservations VALUES (?,?)", (old.id, old.memory_mib))


def _release_memory(data: Path, state: State, old: Box) -> None:
    # Caller has proved all generations stopped/absent.
    with admission_lock(data / "locks"), state.transaction():
        for table in ("network_resources", "relay_reservations"):
            if state.connection.execute("SELECT 1 FROM " + table + " WHERE box_id=?", (old.id,)).fetchone():
                _fail("Unexpected network reservation during isolated rebuild.")
        state.connection.execute("DELETE FROM runtime_reservations WHERE box_id=?", (old.id,))


def _verify_candidate(data: Path, base: Root, candidate: Box, record: dict) -> None:
    if inspect_managed(candidate) not in STOPPED or _json_inspect(candidate, "{{json .Image}}") != record["image"]:
        _fail("Replacement runtime is not stopped on the expected image.")
    verify_config(data, candidate)
    verify_mount_contexts(data, candidate, running=False)
    label = _mount_label(candidate)
    for name in ("home", "workspace"):
        verify_private_labels(base, ("boxes", candidate.id, name), label)


def _retire(data: Path, state: State, operation: str, payload: dict, old: Box,
            base: Root, boundary: Callable[[str], None]) -> str:
    record = payload["rebuild"]
    _, values = _locations(data, base, record, operation)
    if values != (_identity(record["replacement"]), None, _identity(record["original"])) or _reservation(state, old):
        _fail("Rebuild publication or reservation is not settled.")
    old_status, candidate, candidate_status = _generations(old, operation, record["candidate"])
    if candidate is None or candidate_status not in STOPPED or old_status not in STOPPED | {"absent"}:
        _fail("Cannot verify the committed replacement and stopped original generation.")
    if state.get_box(old.id) != candidate:
        _fail("Registered replacement differs from durable decision.")
    _verify_candidate(data, base, candidate, record)
    if old_status != "absent":
        remove_stopped_container(old)
    if registered_presence(candidate) not in STOPPED:
        _fail("Original removal or replacement state could not be verified.")
    boundary("rebuild-original-removed")
    record["phase"] = "committed"
    _save(state, operation, payload, "committed")
    boundary("rebuild-durable-commit")
    return "committed"


def recover_rebuild(data: Path, state: State, operation: str, *,
                    boundary: Callable[[str], None] = lambda _: None) -> str:
    """Caller proves the worker gone and holds the box lock."""
    payload, status, old = _load(state, operation)
    if status in ("committed", "rolled_back"):
        return status
    record = payload["rebuild"]
    try:
        with private_root(data) as base:
            paths, values = _locations(data, base, record, operation)
            _recover_probe(base, record, operation)
            if record["phase"] == "retiring":
                return _retire(data, state, operation, payload, old, base, boundary)
            old_status, candidate, candidate_status = _generations(old, operation, record["candidate"])
            if old_status not in STOPPED:
                _fail("Original generation is not verifiably stopped.")
            if record["candidate_pending"] and candidate is None and record["boot"] == _boot_id():
                # Killing a Docker client does not prove the daemon's create
                # request ended. A missing label in the same boot is not proof.
                _fail("Candidate creation remains uncertain; preserve both data copies until daemon quiescence can be proved.")
            if candidate is not None:
                if record["phase"] != "validating":
                    _fail("Candidate exists before its recorded creation phase.")
                if candidate_status == "running":
                    stop_container(candidate)
                elif candidate_status not in STOPPED:
                    _fail("Candidate cannot be safely stopped.")
                remove_stopped_container(candidate)
            if registered_presence(old) not in STOPPED:
                _fail("Replacement removal is not verified.")
            _release_memory(data, state, old)
            target, stage, archive = paths
            original, replacement = _identity(record["original"]), _identity(record["replacement"])
            if values == (replacement, None, original) and replacement is not None:
                _rename(base, target, base, stage, replacement)
                values = (None, replacement, original)
            if values == (None, replacement, original):
                _rename(base, archive, base, target, original)
            if base.identity_at(target) != original or base.identity_at(archive) is not None:
                _fail("Original data restoration could not be verified.")
            verify_config(data, old)
            verify_mount_contexts(data, old, running=False)
            record["phase"] = "rolled_back"
            record["probe_started"] = False
            record["probe_identity"] = None
            _save(state, operation, payload, "rolled_back")
            return "rolled_back"
    except (ManagerError, OSError):
        with state.transaction():
            transition(state, operation, "recovery_required")
        raise ManagerError("RECOVERY_REQUIRED", "Rebuild recovery could not be verified; preserve both data copies and generations.") from None


def rebuild_box(data: Path, state: State, value: str, image: str, *, confirmed: bool,
                boundary: Callable[[str], None] = lambda _: None) -> dict:
    if confirmed is not True:
        raise ManagerError("CONFIRM_REBUILD", "Confirm loss of installed system packages; private data will be preserved.")
    image_id(image)
    require_daemon_compatible()
    with box_locks(data / "locks", [value]):
        old = state.get_box(value)
        state.require_box_idle(old.id)
        if registered_presence(old) not in STOPPED:
            raise ManagerError("BOX_STATE", "Stop the registered box before rebuilding.")
        _stop_locked(data, state, old)
        verify_config(data, old)
        read_unlock_secret(data, old.id)
        private_dir(data / "backups", create=True)
        fsync_dir(data)
        operation = new_id()
        with private_root(data) as base:
            target = ("boxes", old.id)
            require_no_mounts(data.joinpath(*target))
            original = _private_identity(base, target)
            # The containing directory is manager-owned; only known mount roots
            # and resolver are expected. A stale manager temp requires recovery.
            with base.directory(target) as fd:
                if set(os.listdir(fd)) != {"home", "workspace", "resolver.conf"}:
                    _fail("Unexpected private box parent entry; reconcile before rebuilding.")
            record = {"version": 1, "phase": "preparing", "box": asdict(old), "image": image,
                      "boot": _boot_id(), "candidate": None, "candidate_pending": False,
                      "data": base.identity.to_json(),
                      "boxes": _private_identity(base, ("boxes",)).to_json(),
                      "backups": _private_identity(base, ("backups",)).to_json(),
                      "original": original.to_json(), "archive_parent": None, "replacement": None,
                      "probe_started": False, "probe_identity": None}
            payload = {"rebuild": record}
            with admission_lock(data / "locks"), state.transaction():
                record_intent(state, "rebuild", [old.id], payload, operation_id=operation)
                transition(state, operation, "active")
            boundary("rebuild-intent")
            try:
                with base.directory(("backups",)) as fd:
                    os.mkdir(operation, mode=0o700, dir_fd=fd)
                    os.fsync(fd)
                record["archive_parent"] = _private_identity(base, ("backups", operation)).to_json()
                _save(state, operation, payload)
                target, stage, archive = _paths(record, operation)
                def cancelled():
                    return bool(state.connection.execute(
                        "SELECT MAX(cancel_requested) FROM operations WHERE id IN (?,?)",
                        (operation, state.parent_operation)).fetchone()[0])
                copied = clone_private(base, target, base, stage, cancel=cancelled)
                record["replacement"] = copied.identity.to_json()
                record["fingerprint"] = copied.fingerprint
                _save(state, operation, payload)
                _probe(state, operation, base, payload, boundary, record_key="rebuild")
                if private_manifest(base, target).fingerprint != copied.fingerprint:
                    _fail("Original private data changed after clone.")
                with state.transaction():
                    cancel = cancelled()
                    if not cancel:
                        record["phase"] = "swapping"
                        _write(state, operation, payload)
                if cancel:
                    recover_rebuild(data, state, operation)
                    raise ManagerError("CANCELLED", "Rebuild cancelled before commit.")
                boundary("rebuild-swapping")
                _rename(base, target, base, archive, original)
                boundary("rebuild-original-backed-up")
                _rename(base, stage, base, target, copied.identity)
                boundary("rebuild-clone-installed")
                record["phase"] = "validating"
                record["candidate_pending"] = True
                _save(state, operation, payload)
                candidate = create_container(data, old, operation, image)
                record["candidate"] = candidate.container
                record["candidate_pending"] = False
                _save(state, operation, payload)
                boundary("rebuild-candidate-created")
                old_status, seen, seen_status = _generations(old, operation, candidate.container)
                if old_status not in STOPPED or seen != candidate or seen_status not in STOPPED:
                    _fail("Unexpected rebuild generations.")
                old_label, new_label = _mount_label(old), _mount_label(candidate)
                if old_label and old_label == new_label:
                    _fail("Replacement reused the retained original's private SELinux category.")
                _reserve_memory(data, state, old)
                start_isolated(data, candidate)
                ensure_authentication(data, candidate)
                boundary("rebuild-candidate-running")
                stop_container(candidate)
                if inspect_managed(candidate) not in STOPPED:
                    _fail("Replacement stop was not verified.")
                _release_memory(data, state, old)
                _verify_candidate(data, base, candidate, record)
                # Durable commit decision and registration change are atomic.
                with admission_lock(data / "locks"), state.transaction():
                    if state.get_box(old.id) != old or _reservation(state, old):
                        _fail("Original registration or reservations changed.")
                    state.connection.execute("UPDATE boxes SET container=? WHERE id=? AND container=?",
                                             (candidate.container, old.id, old.container))
                    _store_observation(state, candidate, Observation("Offline"))
                    record["phase"] = "retiring"
                    _write(state, operation, payload)
                boundary("rebuild-retiring")
                _retire(data, state, operation, payload, old, base, boundary)
                return {"box": asdict(candidate), "backup": operation}
            except (ManagerError, OSError):
                saved, status, _ = _load(state, operation)
                if status in ("committed", "rolled_back"):
                    raise
                if saved["rebuild"]["phase"] == "retiring" or saved["rebuild"]["candidate_pending"]:
                    # Uncertain daemon work must be reconciled after the
                    # supervising worker and its cgroup have terminated.
                    with state.transaction():
                        transition(state, operation, "recovery_required")
                else:
                    recover_rebuild(data, state, operation)
                raise
