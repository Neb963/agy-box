"""Durable per-destination filesystem transaction, under stopped-box locks.

SQLite is the only journal. Recovery derives progress from recorded inode
identities, never from an optimistic last-step counter. No rename may replace
an unexpected entry. Retain stages and backups until a later verified purge.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
from typing import Callable, Iterator

from .errors import ManagerError
from .journal import transition, utc_now
from .locking import private_dir
from .model import Box, box_id
from .privatefile import fsync_dir
from .staging import verify_stage
from .state import JOURNAL_VERSION, State
from .storage import (DIR_FLAGS, ENTRY_FLAGS, GID, UID, Identity, Parts, Root,
                      box_parent, check_parts, private_root, require_stopped, scan_tree)

DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class Selection:
    target: Parts
    fingerprint: str | None
    replace: bool = False

    def __post_init__(self):
        check_parts(self.target)
        if self.target[0] not in ("home", "workspace"):
            raise ManagerError("UNSAFE_PATH", "Transaction target is outside box storage.")
        if self.fingerprint is not None and not DIGEST.fullmatch(self.fingerprint):
            raise ManagerError("INVALID_ARGUMENT", "Invalid stage fingerprint.")
        if type(self.replace) is not bool:
            raise ManagerError("INVALID_ARGUMENT", "Replacement decision must be explicit.")


def _id(value):
    return None if value is None else Identity.from_json(value)


def _jsonid(value: Identity | None):
    return None if value is None else value.to_json()


def _parts(value) -> Parts:
    if type(value) is not list:
        raise ManagerError("JOURNAL_INVALID", "Invalid journal path.")
    return check_parts(tuple(value))


def _slot(index: int) -> Parts:
    if type(index) is not int or not 0 <= index < 4096:
        raise ManagerError("JOURNAL_INVALID", "Invalid stage slot.")
    return (f"target-{index:04d}",)


def _probe_slot(index: int) -> Parts:
    return (f"probe-{index:04d}",)


def _fail(message: str):
    raise ManagerError("RECOVERY_REQUIRED", message)


def _same(root: Root, expected):
    if root.identity != _id(expected):
        _fail("Recorded transaction root identity changed.")


def _mkdir_private(path: Path) -> Path:
    private_dir(path.parent)
    path.mkdir(mode=0o700)
    fsync_dir(path.parent)
    return private_dir(path)


def allocate_paths(data: Path, operation: str) -> tuple[Path, Path]:
    """Only after durable intent and under relevant locks."""
    box_id(operation)
    private_dir(data)
    for name in ("transfers", "backups"):
        private_dir(data / name, create=True)
    fsync_dir(data)
    work = _mkdir_private(data / "transfers" / operation)
    stages = _mkdir_private(work / "stages")
    backups = _mkdir_private(data / "backups" / operation)
    return stages, backups


@contextmanager
def transaction_roots(data: Path, box: Box, operation: str, *, recovery: bool = False
                      ) -> Iterator[tuple[Root, Root, Root]]:
    box_id(operation)
    private_dir(data)
    private_dir(data / "transfers")
    private_dir(data / "transfers" / operation)
    private_dir(data / "backups")
    with box_parent(data, box, allow_missing_roots=recovery) as target, \
            private_root(data / "transfers" / operation / "stages") as stage, \
            private_root(data / "backups" / operation) as backup:
        yield target, stage, backup


def _load(state: State, operation: str) -> tuple[dict, str]:
    row = state.connection.execute(
        "SELECT o.status,o.journal_version,p.payload_json FROM operations o "
        "JOIN operation_payloads p ON p.operation_id=o.id WHERE o.id=?", (box_id(operation),)).fetchone()
    if row is None or row["journal_version"] != JOURNAL_VERSION:
        raise ManagerError("JOURNAL_INVALID", "Transaction journal is missing or unsupported.")
    try:
        payload = json.loads(row["payload_json"])
        record = payload["filesystem"]
        if type(record) is not dict or record["version"] != 1:
            raise ValueError()
        box_id(record["destination"])
        box_id(record["snapshot"])
        if record["phase"] not in ("prepared", "committing", "committed", "rolled_back"):
            raise ValueError()
        if type(record["roots"]) is not list or len(record["roots"]) != 3:
            raise ValueError()
        for identity in record["roots"]:
            Identity.from_json(identity)
        if type(record["targets"]) is not list or not 1 <= len(record["targets"]) <= 4096:
            raise ValueError()
        if type(record["parents"]) is not list or type(record["probes"]) is not list:
            raise ValueError()
        if record["label"] is not None and type(record["label"]) is not str:
            raise ValueError()
        for index, item in enumerate(record["targets"]):
            if item["index"] != index:
                raise ValueError()
            path = _parts(item["path"])
            if path[0] not in ("home", "workspace"):
                raise ValueError()
            _id(item["old"])
            _id(item["new"])
            if item["new"] is not None and not DIGEST.fullmatch(item["fingerprint"]):
                raise ValueError()
            if item["old"] is not None and not DIGEST.fullmatch(item["old_fingerprint"]):
                raise ValueError()
            ancestor = tuple(item["ancestor"])
            check_parts(ancestor, allow_root=True)
            if path[:len(ancestor)] != ancestor or len(ancestor) >= len(path):
                raise ValueError()
            Identity.from_json(item["ancestor_identity"])
            if type(item["skip"]) is not bool:
                raise ValueError()
        for parent in record["parents"]:
            _parts(parent["path"])
            _id(parent["identity"])
        for probe in record["probes"]:
            _parts(probe["target"])
            _probe_slot(probe["index"])
            _id(probe["identity"])
    except (TypeError, ValueError, KeyError, ManagerError):
        raise ManagerError("JOURNAL_INVALID", "Malformed transaction journal; preserve data.") from None
    return payload, row["status"]


def _save(state: State, operation: str, payload: dict, *, status: str | None = None,
          generation: int | None = None) -> None:
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    if len(encoded) > 1024 * 1024:
        raise ManagerError("JOURNAL_INVALID", "Transaction manifest exceeds its journal bound.")
    with state.transaction():
        result = state.connection.execute("UPDATE operation_payloads SET payload_json=? WHERE operation_id=?",
                                          (encoded, operation))
        if result.rowcount != 1:
            _fail("Transaction journal disappeared.")
        state.connection.execute("UPDATE operations SET updated_utc=? WHERE id=?", (utc_now(), operation))
        if generation is not None:
            state.connection.execute("UPDATE boxes SET credential_generation=? WHERE id=?",
                                     (generation, payload["filesystem"]["destination"]))
        if status is not None:
            transition(state, operation, status)


def _nearest_parent(root: Root, parts: Parts) -> tuple[Parts, Identity]:
    parent = parts[:-1]
    while True:
        try:
            with root.directory(parent) as fd:
                return parent, Identity.from_stat(os.fstat(fd))
        except FileNotFoundError:
            if not parent:
                raise
            parent = parent[:-1]


def prepare(state: State, operation: str, box: Box, snapshot: str, roots: tuple[Root, Root, Root],
            selections: list[Selection], *, label: str | None, was_running: bool = False) -> None:
    """Stages must already exist in matching target slots; no original writes."""
    box_id(operation)
    box_id(snapshot)
    target, stage, backup = roots
    if not selections or len(selections) > 4096:
        raise ManagerError("INVALID_SELECTION", "Invalid number of transaction targets.")
    ordered = sorted(item.target for item in selections)
    for i, path in enumerate(ordered):
        if any(path[:len(other)] == other for other in ordered[:i]):
            raise ManagerError("INVALID_SELECTION", "Transaction targets overlap.")
    if len({root.identity.device for root in roots}) != 1:
        raise ManagerError("RENAME_DOMAIN", "Target, stage and backup must share a filesystem.")
    row = state.connection.execute(
        "SELECT o.status,p.payload_json FROM operations o JOIN operation_payloads p ON p.operation_id=o.id "
        "WHERE o.id=? AND o.journal_version=?", (operation, JOURNAL_VERSION)).fetchone()
    if row is None or row["status"] not in ("intent", "active"):
        _fail("No active transaction intent.")
    if state.connection.execute("SELECT 1 FROM operation_boxes WHERE operation_id=? AND box_id=?",
                                (operation, box.id)).fetchone() is None:
        _fail("Destination is not recorded in the operation.")
    payload = json.loads(row["payload_json"])
    if "filesystem" in payload:
        _fail("Transaction manifest already exists; recover rather than replace it.")
    entries = []
    for index, selection in enumerate(selections):
        slot = _slot(index)
        old = target.identity_at(selection.target)
        new = stage.identity_at(slot)
        if backup.identity_at(slot) is not None:
            _fail("Unexpected existing backup slot.")
        if selection.fingerprint is None:
            if new is not None:
                _fail("Removal-only target has an unexpected stage.")
        else:
            actual = verify_stage(stage, slot, selection.fingerprint, label=label, sync=True)
            if actual.identity != new:
                _fail("Stage identity changed during preparation.")
        old_fp = None if old is None else scan_tree(target, selection.target).fingerprint
        skip = (old is None and new is None) or (
            old is not None and new is not None and old_fp == selection.fingerprint)
        if old is not None and not skip and not selection.replace:
            raise ManagerError("CONFLICT", "Different destination content requires explicit Replace with backup.")
        prefix, identity = _nearest_parent(target, selection.target)
        entries.append({"index": index, "path": list(selection.target), "old": _jsonid(old),
                        "new": _jsonid(new), "fingerprint": selection.fingerprint,
                        "old_fingerprint": old_fp, "skip": skip,
                        "ancestor": list(prefix), "ancestor_identity": identity.to_json()})
    payload["filesystem"] = {
        "version": 1, "destination": box.id, "snapshot": snapshot,
        "phase": "prepared", "was_running": bool(was_running), "label": label,
        "roots": [root.identity.to_json() for root in roots],
        "targets": entries, "parents": [], "probes": [],
    }
    _save(state, operation, payload, status="active")


def _rename(source: Root, src: Parts, destination: Root, dst: Parts, expected: Identity) -> None:
    with source.parent(src) as (src_fd, src_name), destination.parent(dst) as (dst_fd, dst_name):
        if source.identity_at(src) != expected or destination.identity_at(dst) is not None:
            _fail("Rename identity or initially absent destination does not match the journal.")
        try:
            os.rename(src_name, dst_name, src_dir_fd=src_fd, dst_dir_fd=dst_fd)
            os.fsync(src_fd)
            os.fsync(dst_fd)
        except OSError:
            _fail("Durable rename failed; preserve copies and reconcile.")
        if source.identity_at(src) is not None or destination.identity_at(dst) != expected:
            _fail("Rename outcome does not match recorded identity.")


def _verify_ancestor(root: Root, item: dict) -> None:
    parts = tuple(item["ancestor"])
    with root.directory(parts) as fd:
        if Identity.from_stat(os.fstat(fd)) != _id(item["ancestor_identity"]):
            _fail("Destination ancestor identity changed.")


def _parent_label(parent: int, name: str, label: str | None) -> None:
    if label is not None:
        from .staging import _verify_label_operand, fd_operand
        _verify_label_operand(fd_operand(parent, name), label, apply=True)


def _create_parents(state: State, operation: str, payload: dict, target: Root, item: dict,
                    boundary: Callable[[str], None]) -> None:
    record = payload["filesystem"]
    path = _parts(item["path"])
    _verify_ancestor(target, item)
    for depth in range(1, len(path)):
        parts = path[:depth]
        if target.identity_at(parts) is not None:
            with target.directory(parts):
                pass
            continue
        # Only a new installation can require absent parents.
        if item["new"] is None:
            _fail("Removal target has a missing parent.")
        entry = {"path": list(parts), "identity": None}
        record["parents"].append(entry)
        _save(state, operation, payload)
        boundary("parent-intent")
        with target.parent(parts) as (fd, name):
            if target.identity_at(parts) is not None:
                _fail("An expected-absent parent appeared.")
            os.mkdir(name, mode=0o700, dir_fd=fd)
            # Chown before recording; crash in this narrow interval is
            # conservatively handled as recovery-required if ownership differs.
            os.chown(name, UID, GID, dir_fd=fd, follow_symlinks=False)
            _parent_label(fd, name, record["label"])
            with target.directory(parts) as child:
                os.fsync(child)
                identity = Identity.from_stat(os.fstat(child))
            os.fsync(fd)
        boundary("parent-created")
        entry["identity"] = identity.to_json()
        _save(state, operation, payload)


def _remove_probe(stage: Root, target: Root, probe: dict) -> None:
    src, dst = _probe_slot(probe["index"]), _parts(probe["target"])
    identity = _id(probe["identity"])
    left, right = stage.identity_at(src), target.identity_at(dst)
    if identity is None:
        if right is not None:
            _fail("Unrecorded rename probe unexpectedly exists in destination.")
        if left is None:
            return
        with stage.entry(src) as (_fd, info):
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_size or info.st_nlink != 1):
                _fail("Unrecorded private probe has unexpected metadata.")
    elif (left, right) not in ((identity, None), (None, identity), (None, None)):
        _fail("Rename probe identity changed.")
    for root, path, value in ((stage, src, left), (target, dst, right)):
        if value is not None:
            with root.parent(path) as (fd, name):
                if root.identity_at(path) != value:
                    _fail("Rename probe changed before cleanup.")
                os.unlink(name, dir_fd=fd)
                os.fsync(fd)


def _probe(state: State, operation: str, payload: dict, roots: tuple[Root, Root, Root],
           item: dict, boundary: Callable[[str], None]) -> None:
    target, stage, backup = roots
    index = item["index"]
    src = _probe_slot(index)
    dst = _parts(item["path"])[:-1] + (".agy-box-rename-" + operation + "-" + str(index),)
    bkp = _probe_slot(index)
    if any(root.identity_at(path) is not None for root, path in ((stage, src), (target, dst), (backup, bkp))):
        _fail("Rename-domain probe name already exists.")
    probe = {"index": index, "target": list(dst), "identity": None}
    payload["filesystem"]["probes"].append(probe)
    _save(state, operation, payload)
    with stage.parent(src) as (fd, name):
        file = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                       0o600, dir_fd=fd)
        try:
            os.fsync(file)
            identity = Identity.from_stat(os.fstat(file))
        finally:
            os.close(file)
        os.fsync(fd)
    probe["identity"] = identity.to_json()
    _save(state, operation, payload)
    # Both target->backup and stage->target must be in the actual rename domain.
    _rename(stage, src, target, dst, identity)
    boundary("probe-in-target")
    _rename(target, dst, backup, bkp, identity)
    boundary("probe-in-backup")
    _rename(backup, bkp, stage, src, identity)
    _remove_probe(stage, target, probe)
    payload["filesystem"]["probes"].remove(probe)
    _save(state, operation, payload)


def _recover_probes(roots: tuple[Root, Root, Root], record: dict) -> None:
    target, stage, backup = roots
    for probe in reversed(record["probes"]):
        slot = _probe_slot(probe["index"])
        other = backup.identity_at(slot)
        if other is not None:
            if other != _id(probe["identity"]) or stage.identity_at(slot) is not None \
                    or target.identity_at(_parts(probe["target"])) is not None:
                _fail("Backup rename probe identity changed.")
            _rename(backup, slot, stage, slot, other)
        _remove_probe(stage, target, probe)


def _rollback_target(roots: tuple[Root, Root, Root], item: dict) -> None:
    if item["skip"]:
        return
    target, stage, backup = roots
    path, slot = _parts(item["path"]), _slot(item["index"])
    old, new = _id(item["old"]), _id(item["new"])
    _verify_ancestor(target, item)
    current = (target.identity_at(path), stage.identity_at(slot), backup.identity_at(slot))
    if current == (old, new, None):
        return
    if new is not None and current == (new, None, old):
        _rename(target, path, stage, slot, new)
        current = (None, new, old)
    if old is not None and current == (None, new, old):
        _rename(backup, slot, target, path, old)
        current = (old, new, None)
    if current != (old, new, None):
        _fail("Unexpected target/stage/backup identities; preserve all copies.")
    if old is not None and scan_tree(target, path).fingerprint != item["old_fingerprint"]:
        _fail("Restored original content differs from recorded fingerprint.")


def _remove_parents(target: Root, record: dict) -> None:
    for entry in reversed(record["parents"]):
        parts = _parts(entry["path"])
        actual = target.identity_at(parts)
        if actual is None:
            continue
        expected = _id(entry["identity"])
        if expected is not None and expected != actual:
            _fail("An operation-created parent was replaced.")
        with target.directory(parts) as fd:
            info = os.fstat(fd)
            if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (UID, GID, 0o700) or os.listdir(fd):
                _fail("An operation-created parent is not the expected empty private directory.")
        with target.parent(parts) as (fd, name):
            if target.identity_at(parts) != actual:
                _fail("Operation-created parent changed before removal.")
            os.rmdir(name, dir_fd=fd)
            os.fsync(fd)


def recover(state: State, operation: str, roots: tuple[Root, Root, Root]) -> str:
    """Caller proved worker gone, affected box stopped, and owns all locks."""
    payload, status = _load(state, operation)
    record = payload["filesystem"]
    for root, expected in zip(roots, record["roots"], strict=True):
        _same(root, expected)
    if status in ("committed", "rolled_back"):
        # Durable commit is never undone, including after GUI/worker loss.
        return status
    try:
        if record["phase"] == "prepared":
            # No mutation was permitted before durable committing.
            target, stage, backup = roots
            for item in record["targets"]:
                _verify_ancestor(target, item)
                path, slot = _parts(item["path"]), _slot(item["index"])
                if (target.identity_at(path), stage.identity_at(slot), backup.identity_at(slot)) != (
                        _id(item["old"]), _id(item["new"]), None):
                    _fail("Prepared original or stage changed unexpectedly.")
        elif record["phase"] == "committing":
            _recover_probes(roots, record)
            for item in reversed(record["targets"]):
                _rollback_target(roots, item)
            _remove_parents(roots[0], record)
        else:
            _fail("Transaction phase and durable status disagree.")
        record["phase"] = "rolled_back"
        _save(state, operation, payload, status="rolled_back")
        return "rolled_back"
    except (ManagerError, OSError):
        with state.transaction():
            transition(state, operation, "recovery_required")
        raise ManagerError("RECOVERY_REQUIRED", "Rollback cannot be verified; all available copies retained.") from None


def commit(state: State, operation: str, roots: tuple[Root, Root, Root], *,
           generation: int | None = None, boundary: Callable[[str], None] = lambda _step: None) -> str:
    """No cancellation after durable committing; ordinary failures roll back."""
    payload, status = _load(state, operation)
    record = payload["filesystem"]
    if status != "active" or record["phase"] != "prepared":
        _fail("Transaction is not prepared.")
    for root, expected in zip(roots, record["roots"], strict=True):
        _same(root, expected)
    target, stage, backup = roots
    cancel = state.connection.execute("SELECT MAX(cancel_requested) FROM operations WHERE id IN (?, ?)",
                                      (operation, state.parent_operation)).fetchone()[0]
    if cancel:
        return recover(state, operation, roots)
    # Validate every target/stage before any destination mutation.
    for item in record["targets"]:
        path, slot = _parts(item["path"]), _slot(item["index"])
        _verify_ancestor(target, item)
        if (target.identity_at(path), stage.identity_at(slot), backup.identity_at(slot)) != (
                _id(item["old"]), _id(item["new"]), None):
            _fail("Prepared identities changed before commit.")
        if item["old"] is not None and scan_tree(target, path).fingerprint != item["old_fingerprint"]:
            _fail("Original target changed after preparation.")
        if item["new"] is not None:
            verify_stage(stage, slot, item["fingerprint"], label=record["label"], sync=True)
    record["phase"] = "committing"
    # Final cancellation check and durable commit entry are serialized.
    with state.transaction():
        cancel = state.connection.execute("SELECT MAX(cancel_requested) FROM operations WHERE id IN (?, ?)",
                                          (operation, state.parent_operation)).fetchone()[0]
        if not cancel:
            state.connection.execute("UPDATE operation_payloads SET payload_json=? WHERE operation_id=?",
                                     (json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")), operation))
            state.connection.execute("UPDATE operations SET updated_utc=? WHERE id=?", (utc_now(), operation))
    if cancel:
        return recover(state, operation, roots)
    boundary("committing")
    try:
        for item in record["targets"]:
            if not item["skip"]:
                _create_parents(state, operation, payload, target, item, boundary)
                _probe(state, operation, payload, roots, item, boundary)
        for item in record["targets"]:
            if item["skip"]:
                continue
            path, slot = _parts(item["path"]), _slot(item["index"])
            old, new = _id(item["old"]), _id(item["new"])
            _verify_ancestor(target, item)
            if old is not None:
                _rename(target, path, backup, slot, old)
                boundary("old-backed-up")
            if new is not None:
                _rename(stage, slot, target, path, new)
                boundary("new-installed")
                verify_stage(target, path, item["fingerprint"], label=record["label"], sync=True)
            if target.identity_at(path) != new or backup.identity_at(slot) != old:
                _fail("Installed destination or backup identity is incorrect.")
        record["phase"] = "committed"
        _save(state, operation, payload, status="committed", generation=generation)
        boundary("durable-commit")
        return "committed"
    except (ManagerError, OSError):
        # Reload the last durable journal instead of trusting in-memory flags.
        recover(state, operation, roots)
        raise
