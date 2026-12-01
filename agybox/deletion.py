"""Protected whole-box deletion and recovery.

Unlike exported transfers, a private deletion backup retains the original
directory inode, ownership, security metadata and symlinks. The box's unlock
secret stays in the host-only store. No traversal or copy of home contents is
needed. The irreversible Docker removal follows a durable retirement decision.
"""
from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import stat
from typing import Callable

from .errors import ManagerError
from .journal import record_intent, transition, utc_now
from .locking import admission_lock, box_locks, private_dir
from .model import Box, box_id, new_id
from .network_lifecycle import _stop_locked
from .privatefile import fsync_dir
from .runtime import (STOPPED, registered_presence, remove_stopped_container,
                      require_no_mounts)
from .state import JOURNAL_VERSION, State
from .storage import Identity, Root, private_root
from .transaction import _rename, _remove_probe

_PHASES = {"preparing", "archiving", "retiring", "committed", "rolled_back"}


def _fail(message: str):
    raise ManagerError("RECOVERY_REQUIRED", message)


def _identity(raw):
    if raw is None:
        return None
    identity = Identity.from_json(raw)
    if identity.kind != "directory":
        _fail("Recorded private directory identity is invalid.")
    return identity


def _private_identity(root: Root, parts: tuple[str, ...]) -> Identity:
    with root.directory(parts) as fd:
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or info.st_gid != os.getegid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            _fail("Private lifecycle directory ownership or mode changed.")
        return Identity.from_stat(info)


def _reservation(state: State, box: Box) -> bool:
    return any(state.connection.execute("SELECT 1 FROM " + table + " WHERE box_id=?", (box.id,)).fetchone()
               for table in ("network_resources", "relay_reservations", "runtime_reservations"))


def _load(state: State, operation: str) -> tuple[dict, str, Box]:
    row = state.connection.execute(
        "SELECT o.kind,o.status,o.journal_version,p.payload_json FROM operations o "
        "JOIN operation_payloads p ON p.operation_id=o.id WHERE o.id=?", (box_id(operation),)).fetchone()
    if row is None or row["kind"] != "delete" or row["journal_version"] != JOURNAL_VERSION:
        _fail("Deletion journal missing or unsupported.")
    try:
        payload = json.loads(row["payload_json"])
        record = payload["deletion"]
        box = Box(**record["box"])
        affected = [r[0] for r in state.connection.execute(
            "SELECT box_id FROM operation_boxes WHERE operation_id=?", (operation,))]
        if (record["version"] != 1 or record["phase"] not in _PHASES or affected != [box.id]
                or type(record["runtime_was_absent"]) is not bool
                or type(record["probe_started"]) is not bool):
            raise ValueError()
        for field in ("data", "boxes", "backups"):
            if _identity(record[field]) is None:
                raise ValueError()
        for field in ("original", "archive_parent"):
            _identity(record[field])
        if record["probe_identity"] is not None:
            if Identity.from_json(record["probe_identity"]).kind != "file" or not record["probe_started"]:
                raise ValueError()
        if record["phase"] in ("archiving", "retiring", "committed") and record["archive_parent"] is None:
            raise ValueError()
        if record["phase"] in ("committed", "rolled_back") and row["status"] != record["phase"]:
            raise ValueError()
        if row["status"] not in ("committed", "rolled_back") and state.get_box(box.id) != box:
            raise ValueError()
    except (KeyError, ValueError, TypeError, ManagerError):
        _fail("Malformed or changed private deletion journal; preserve available copies.")
    return payload, row["status"], box


def _write(state: State, operation: str, payload: dict) -> None:
    updated = state.connection.execute(
        "UPDATE operation_payloads SET payload_json=? WHERE operation_id=?",
        (json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")), operation))
    if updated.rowcount != 1:
        _fail("Deletion journal disappeared.")
    state.connection.execute("UPDATE operations SET updated_utc=? WHERE id=?", (utc_now(), operation))


def _save(state: State, operation: str, payload: dict, status: str | None = None) -> None:
    with state.transaction():
        _write(state, operation, payload)
        if status is not None:
            transition(state, operation, status)


def _verify_roots(data: Path, base: Root, record: dict, operation: str) -> None:
    if (base.identity != _identity(record["data"])
            or _private_identity(base, ("boxes",)) != _identity(record["boxes"])
            or _private_identity(base, ("backups",)) != _identity(record["backups"])):
        _fail("Deletion parent identity changed.")
    original = ("boxes", record["box"]["id"])
    archive = ("backups", operation, "box")
    for path in (original, archive):
        require_no_mounts(data.joinpath(*path))
    parent = ("backups", operation)
    expected = _identity(record["archive_parent"])
    actual = base.identity_at(parent)
    if expected is not None:
        if actual != expected or _private_identity(base, parent) != expected:
            _fail("Deletion backup directory changed.")
    elif actual is not None:
        # A crash can follow mkdir before recording its identity. No data
        # move or probe can have happened yet; preserve the empty directory.
        with base.directory(parent) as fd:
            if _private_identity(base, parent) != actual or os.listdir(fd):
                _fail("Unrecorded deletion backup directory is not empty.")


def _probe_path(operation: str) -> tuple[str, ...]:
    return (".agy-box-delete-" + box_id(operation),)


def _recover_probe(base: Root, record: dict, operation: str) -> None:
    target_path = _probe_path(operation)
    with base.directory(("boxes",)) as target_fd:
        target = Root.opened(target_fd)
        if not record["probe_started"]:
            if target.identity_at(target_path) is not None:
                _fail("Unrecorded deletion probe exists.")
            return
        if record["archive_parent"] is None:
            _fail("Deletion probe has no verified private parent.")
        with base.directory(("backups", operation)) as stage_fd:
            stage = Root.opened(stage_fd)
            _remove_probe(stage, target, {"index": 0, "target": list(target_path),
                                         "identity": record["probe_identity"]})


def _probe(state: State, operation: str, base: Root, payload: dict,
           boundary: Callable[[str], None], *, record_key: str = "deletion") -> None:
    record = payload[record_key]
    target_path = _probe_path(operation)
    src_path = ("probe-0000",)
    with base.directory(("boxes",)) as target_fd, base.directory(("backups", operation)) as stage_fd:
        target, stage = Root.opened(target_fd), Root.opened(stage_fd)
        if target.identity_at(target_path) is not None or stage.identity_at(src_path) is not None:
            _fail("Deletion rename probe name already exists.")
        record["probe_started"] = True
        _save(state, operation, payload)
        fd = os.open(src_path[0], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=stage_fd)
        try:
            os.fsync(fd)
            identity = Identity.from_stat(os.fstat(fd))
        finally:
            os.close(fd)
        os.fsync(stage_fd)
        record["probe_identity"] = identity.to_json()
        _save(state, operation, payload)
        _rename(stage, src_path, target, target_path, identity)
        boundary(("delete" if record_key == "deletion" else "rebuild") + "-probe-in-boxes")
        _rename(target, target_path, stage, src_path, identity)
        _remove_probe(stage, target, {"index": 0, "target": list(target_path),
                                     "identity": identity.to_json()})
        record["probe_started"] = False
        record["probe_identity"] = None
        _save(state, operation, payload)


def _locations(base: Root, record: dict, operation: str):
    source = ("boxes", record["box"]["id"])
    archive = ("backups", operation, "box")
    old = _identity(record["original"])
    left = base.identity_at(source)
    try:
        right = base.identity_at(archive)
    except FileNotFoundError:
        right = None
    if (left, right) not in ((old, None), (None, old)):
        _fail("Deletion data identities differ from the recorded original.")
    if left is not None and _private_identity(base, source) != left:
        _fail("Original private box directory changed.")
    if right is not None and _private_identity(base, archive) != right:
        _fail("Archived private box directory changed.")
    return source, archive, old, left, right


def _retire(data: Path, state: State, operation: str, payload: dict, box: Box,
            base: Root, boundary: Callable[[str], None]) -> str:
    record = payload["deletion"]
    _verify_roots(data, base, record, operation)
    _, _, old, left, right = _locations(base, record, operation)
    if left is not None or right != old or _reservation(state, box):
        _fail("Deletion backup or runtime reservations are not settled.")
    observed = registered_presence(box)
    if observed != "absent":
        if observed not in STOPPED:
            _fail("Registered deletion container is not stopped.")
        remove_stopped_container(box)
    if registered_presence(box) != "absent":
        _fail("Cannot verify removal of the exact registered container.")
    boundary("delete-runtime-removed")
    # The backup and unlock material are deliberately retained. Atomically
    # publish deletion of the registration together with terminal journal.
    with admission_lock(data / "locks"), state.transaction():
        if _reservation(state, box) or state.get_box(box.id) != box:
            _fail("Box registration changed before deletion commit.")
        state.connection.execute("DELETE FROM network_observations WHERE box_id=?", (box.id,))
        updated = state.connection.execute("DELETE FROM boxes WHERE id=? AND container IS ?",
                                           (box.id, box.container))
        if updated.rowcount != 1:
            _fail("Deletion registration changed unexpectedly.")
        record["phase"] = "committed"
        _write(state, operation, payload)
        transition(state, operation, "committed")
    boundary("delete-durable-commit")
    return "committed"


def recover_delete(data: Path, state: State, operation: str, *,
                   boundary: Callable[[str], None] = lambda _: None) -> str:
    """Caller proved worker termination and owns the affected box lock."""
    payload, status, box = _load(state, operation)
    if status in ("committed", "rolled_back"):
        return status
    record = payload["deletion"]
    try:
        with private_root(data) as base:
            _verify_roots(data, base, record, operation)
            _recover_probe(base, record, operation)
            if record["phase"] == "retiring":
                return _retire(data, state, operation, payload, box, base, boundary)
            observed = registered_presence(box)
            if (_reservation(state, box) or
                    (observed != "absent" if record["runtime_was_absent"] else observed not in STOPPED)):
                _fail("Deletion rollback cannot prove the original stopped runtime state.")
            source, archive, old, left, right = _locations(base, record, operation)
            if right is not None:
                if record["phase"] != "archiving" or left is not None or right != old:
                    _fail("Unexpected archived data before retirement decision.")
                _rename(base, archive, base, source, right)
            record["phase"] = "rolled_back"
            record["probe_started"] = False
            record["probe_identity"] = None
            _save(state, operation, payload, "rolled_back")
            return "rolled_back"
    except (ManagerError, OSError):
        with state.transaction():
            transition(state, operation, "recovery_required")
        raise ManagerError("RECOVERY_REQUIRED", "Deletion recovery could not be verified; backup and secret retained.") from None


def delete_box(data: Path, state: State, value: str, *, confirmed: bool,
               boundary: Callable[[str], None] = lambda _: None) -> dict:
    if confirmed is not True:
        raise ManagerError("CONFIRM_DELETE", "Confirm removal of the box and its installed system packages.")
    with box_locks(data / "locks", [value]):
        box = state.get_box(value)
        state.require_box_idle(box.id)
        observed = registered_presence(box)
        if observed != "absent" and observed not in STOPPED:
            raise ManagerError("BOX_STATE", "Stop the box before deleting it.")
        if observed == "absent" and _reservation(state, box):
            _fail("Missing container still has network or memory reservations.")
        if observed in STOPPED:
            _stop_locked(data, state, box)
        for name in ("boxes", "backups"):
            private_dir(data / name, create=True)
        fsync_dir(data)
        operation = new_id()
        with private_root(data) as base:
            source = ("boxes", box.id)
            require_no_mounts(data.joinpath(*source))
            old = base.identity_at(source)
            if old is not None and _private_identity(base, source) != old:
                _fail("Box data is not a private directory.")
            if old is None and observed in STOPPED:
                _fail("Registered container has missing private data; reconcile.")
            record = {"version": 1, "phase": "preparing", "box": asdict(box),
                      "runtime_was_absent": observed == "absent",
                      "data": base.identity.to_json(),
                      "boxes": _private_identity(base, ("boxes",)).to_json(),
                      "backups": _private_identity(base, ("backups",)).to_json(),
                      "original": None if old is None else old.to_json(),
                      "archive_parent": None, "probe_started": False, "probe_identity": None}
            payload = {"deletion": record}
            with admission_lock(data / "locks"), state.transaction():
                record_intent(state, "delete", [box.id], payload, operation_id=operation)
                transition(state, operation, "active")
            boundary("delete-intent")
            try:
                with base.directory(("backups",)) as fd:
                    os.mkdir(operation, mode=0o700, dir_fd=fd)
                    os.fsync(fd)
                record["archive_parent"] = _private_identity(base, ("backups", operation)).to_json()
                _save(state, operation, payload)
                _verify_roots(data, base, record, operation)
                _probe(state, operation, base, payload, boundary)
                # Durable commit entry and cancellation are serialized.
                with state.transaction():
                    cancelled = state.connection.execute(
                        "SELECT MAX(cancel_requested) FROM operations WHERE id IN (?,?)",
                        (operation, state.parent_operation)).fetchone()[0]
                    if not cancelled:
                        record["phase"] = "archiving"
                        _write(state, operation, payload)
                if cancelled:
                    recover_delete(data, state, operation)
                    raise ManagerError("CANCELLED", "Deletion cancelled before commit.")
                boundary("delete-archiving")
                source, archive, old, left, right = _locations(base, record, operation)
                if right is not None or left != old:
                    _fail("Deletion source changed before archival.")
                if old is not None:
                    _rename(base, source, base, archive, old)
                boundary("delete-archived")
                _, _, _, left, right = _locations(base, record, operation)
                if left is not None or right != old:
                    _fail("Cannot verify protected deletion backup.")
                # After this durable decision recovery completes removal
                # rather than restoring a possibly already removed runtime.
                record["phase"] = "retiring"
                _save(state, operation, payload)
                boundary("delete-retiring")
                _retire(data, state, operation, payload, box, base, boundary)
                return {"backup": operation if old is not None else None, "box": box.id}
            except (ManagerError, OSError):
                saved, status, _ = _load(state, operation)
                if status in ("committed", "rolled_back"):
                    raise
                if saved["deletion"]["phase"] == "retiring":
                    # A Docker command may have outlived its client. Leave
                    # the durable decision for explicit quiescent recovery.
                    with state.transaction():
                        transition(state, operation, "recovery_required")
                else:
                    recover_delete(data, state, operation)
                raise
