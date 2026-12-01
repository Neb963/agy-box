"""Journaled retirement of exact, settled private backup objects.

Only the recorded backup slot is removed. Never purge an unresolved source,
a changed inode, a mounted subtree, or a backup needed by another operation.
The durable retirement decision authorizes idempotent completion after a crash.
"""
from __future__ import annotations
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import stat
from typing import Callable

from .errors import ManagerError
from .journal import record_intent, transition, utc_now
from .model import box_id
from .state import JOURNAL_VERSION
from .storage import Identity, Root, private_root, scan_tree
from .runtime import BOX_LABEL, _inventory, require_no_mounts
from .transaction import _load as load_files, _slot, _parts
from .deletion import _load as load_delete, _private_identity
from .rebuild import _load as load_rebuild
from .auth import secret_path, read_unlock_secret
from .privatefile import fsync_dir


def _fail(message):
    raise ManagerError("BACKUP_UNAVAILABLE", message)


def validate(p):
    if (type(p) is not dict or set(p) != {"box", "backup", "index", "confirmed"}
            or p["confirmed"] is not True or type(p["index"]) is not int
            or not -1 <= p["index"] < 4096):
        raise ManagerError("INVALID_ARGUMENT", "Explicit confirmation and one exact backup are required.")
    box_id(p["backup"])
    return [box_id(p["box"])], p


def _row(state, operation):
    row = state.connection.execute(
        "SELECT o.*,p.payload_json FROM operations o JOIN operation_payloads p "
        "ON o.id=p.operation_id WHERE o.id=?", (box_id(operation),)).fetchone()
    if row is None or row["journal_version"] != JOURNAL_VERSION:
        _fail("Backup journal is missing or unsupported.")
    try:
        payload = json.loads(row["payload_json"])
        if type(payload) is not dict:
            raise ValueError()
    except (ValueError, TypeError):
        _fail("Invalid backup journal.")
    return row, payload


def _source(state, identifier, operation, index, *, allow_purged=False):
    row, payload = _row(state, operation)
    if row["status"] != "committed":
        _fail("Backup belongs to an unsettled operation.")
    if index == -1:
        if "deletion" in payload:
            payload, _, box = load_delete(state, operation)
            key = "deletion"
        elif "rebuild" in payload:
            payload, _, box = load_rebuild(state, operation)
            key = "rebuild"
        else:
            _fail("No private box archive in this operation.")
        record = payload[key]
        if box.id != identifier or record["phase"] != "committed":
            _fail("Private archive belongs to another box or is unsettled.")
        if record.get("archive_purged", False) and not allow_purged:
            _fail("Private archive has already been purged.")
        return payload, {"key": key, "slot": ("box",), "identity": record["original"],
                         "parent": record["archive_parent"], "fingerprint": None,
                         "path": "Private box data", "replacement": key == "rebuild",
                         "purged": record.get("archive_purged", False)}
    payload, status = load_files(state, operation)
    record = payload["filesystem"]
    if status != "committed" or record["phase"] != "committed" or record["destination"] != identifier:
        _fail("Backup belongs to another box or is unsettled.")
    try:
        item = record["targets"][index]
        if item["index"] != index or item["skip"] or item["old"] is None:
            raise ValueError()
    except (IndexError, KeyError, TypeError, ValueError):
        _fail("No retained original in the selected backup slot.")
    purged = index in record.get("purged_targets", [])
    if purged and not allow_purged:
        _fail("Backup has already been purged.")
    return payload, {"key": "filesystem", "slot": _slot(index), "identity": item["old"],
                     "parent": record["roots"][2], "fingerprint": item["old_fingerprint"],
                     "path": "/".join(_parts(item["path"])), "replacement": item["new"] is not None,
                     "purged": purged}


def _group_key(path):
    from .context import BASE
    from .credentials import HOSTS, IDENTITY
    parts = tuple(path)
    if parts in (HOSTS, IDENTITY):
        return ("credential",)
    if parts[:3] == BASE and len(parts) == 5:
        from .browser import conversation_id
        area, name = parts[-2:]
        if area == "brain":
            return ("native", conversation_id(name))
        if area == "conversations" and ".db" in name:
            return ("native", conversation_id(name.split(".db", 1)[0]))
    return ("path", *parts)


def _groups(record):
    groups = {}
    for item in record["targets"]:
        if item["skip"] or item["old"] is None or item["index"] in record.get("purged_targets", []):
            continue
        groups.setdefault(_group_key(item["path"]), []).append(item)
    return groups


def _members(state, identifier, operation, index):
    payload, source = _source(state, identifier, operation, index)
    if index == -1:
        return payload, [(index, source)]
    record = payload["filesystem"]
    key = _group_key(record["targets"][index]["path"])
    items = _groups(record)[key]
    return payload, [(item["index"], _source(state, identifier, operation, item["index"])[1]) for item in items]


def _decision(members):
    return [{"index": index, "identity": source["identity"], "parent": source["parent"]}
            for index, source in members]


def _references(state, operation, own):
    # Historical terminal rows retain provenance, not a live recovery claim.
    # Reject any outstanding request or journal referring to this UUID.
    for row in state.connection.execute(
        "SELECT o.id,p.payload_json FROM operations o JOIN operation_payloads p ON p.operation_id=o.id "
        "WHERE o.status IN ('intent','active','recovery_required')"):
        if row["id"] not in own and json.dumps(operation) in row["payload_json"]:
            _fail("An unresolved journal still references this backup.")


@contextmanager
def _root(data, operation, expected):
    with private_root(data) as base:
        _private_identity(base, ("backups",))
        parts = ("backups", box_id(operation))
        if _private_identity(base, parts) != Identity.from_json(expected):
            _fail("Recorded private backup parent identity changed.")
        with base.directory(parts) as fd:
            yield Root.opened(fd)


def _mount_safe(data, operation, root, slot):
    require_no_mounts(data / "backups" / operation / slot[0])
    # shutil.rmtree is descriptor-relative and does not follow symlinks,
    # but it is not a mount-boundary guard. Inspect every entry first.
    pending = [slot] if root.identity_at(slot).kind == "directory" else []
    while pending:
        path = pending.pop()
        with root.directory(path) as fd:
            for name in os.listdir(fd):
                with root.entry(path + (name,)) as (_, info):
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(path + (name,))


def _verify(data, operation, source, *, initial):
    expected = None if source["identity"] is None else Identity.from_json(source["identity"])
    with _root(data, operation, source["parent"]) as root:
        current = root.identity_at(source["slot"])
        if current is None and not initial:
            return
        if current != expected:
            _fail("Retained backup identity differs from the durable record.")
        if current is not None:
            _mount_safe(data, operation, root, source["slot"])
            if initial and source["fingerprint"] is not None:
                if scan_tree(root, source["slot"]).fingerprint != source["fingerprint"]:
                    _fail("Backup fingerprint differs; preserve it for inspection.")


def _remove(data, operation, source):
    expected = None if source["identity"] is None else Identity.from_json(source["identity"])
    with _root(data, operation, source["parent"]) as root:
        slot = source["slot"]
        current = root.identity_at(slot)
        if current is None:
            os.fsync(root.fd)
            return
        if current != expected:
            _fail("Unexpected backup inode; preserve it.")
        _mount_safe(data, operation, root, slot)
        if current.kind == "directory":
            if not shutil.rmtree.avoids_symlink_attacks:
                _fail("Descriptor-safe recursive removal is unavailable.")
            shutil.rmtree(slot[0], dir_fd=root.fd)
        else:
            os.unlink(slot[0], dir_fd=root.fd)
        os.fsync(root.fd)
        if root.identity_at(slot) is not None:
            _fail("Backup removal could not be verified.")


def _secret_candidate(data, state, identifier, backup):
    """Never retire an unlock secret while any retained private copy needs it."""
    if state.connection.execute("SELECT 1 FROM boxes WHERE id=?", (identifier,)).fetchone():
        return None
    if _inventory("label=" + BOX_LABEL + "=" + identifier):
        _fail("A box generation still exists; preserve its unlock secret.")
    for row in state.connection.execute(
        "SELECT o.id,o.status,p.payload_json FROM operations o JOIN operation_boxes b ON o.id=b.operation_id "
        "JOIN operation_payloads p ON o.id=p.operation_id WHERE b.box_id=?", (identifier,)):
        if row["id"] == backup:
            continue
        record = json.loads(row["payload_json"])
        for key in ("deletion", "rebuild"):
            if key not in record:
                continue
            item = record[key]
            if row["status"] == "committed" and not item.get("archive_purged", False):
                return None
            # Failed/recovered rebuild may retain a cloned home and keyring.
            if key == "rebuild" and row["status"] != "committed":
                with private_root(data) as base:
                    if base.identity_at(("backups", row["id"], "replacement")) is not None:
                        return None
    path = secret_path(data, identifier)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    read_unlock_secret(data, identifier)
    return Identity.from_stat(info).to_json()


def _remove_secret(data, state, identifier, backup, expected):
    if expected is None:
        return
    path = secret_path(data, identifier)
    # Same box lock and durable decision: the secret may be absent only
    # because a previous recovery already completed its unlink.
    try:
        info = path.lstat()
    except FileNotFoundError:
        fsync_dir(path.parent)
        return
    if (Identity.from_stat(info) != Identity.from_json(expected)
            or _secret_candidate(data, state, identifier, backup) != expected):
        _fail("Unlock secret or dependent archives changed; preserve the secret.")
    path.unlink()
    fsync_dir(path.parent)


def _update(state, operation, payload):
    state.connection.execute("UPDATE operation_payloads SET payload_json=? WHERE operation_id=?",
                             (json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")), operation))
    state.connection.execute("UPDATE operations SET updated_utc=? WHERE id=?", (utc_now(), operation))


def recover(data, state, operation, *, boundary: Callable[[str], None] = lambda _: None):
    row, payload = _row(state, operation)
    if row["kind"] != "purge-backup" or "purge" not in payload:
        _fail("Purge journal missing.")
    if row["status"] == "committed":
        return "committed"
    record = payload["purge"]
    identifier, backup, index = record["box"], record["backup"], record["index"]
    validate({"box": identifier, "backup": backup, "index": index, "confirmed": True})
    if (record["version"] != 1 or record["phase"] != "retiring"
            or [r[0] for r in state.connection.execute("SELECT box_id FROM operation_boxes WHERE operation_id=?", (operation,))] != [identifier]):
        _fail("Invalid durable purge decision.")
    if "members" in record:
        original, members = _members(state, identifier, backup, index)
        if record["members"] != _decision(members):
            _fail("Backup group changed since retirement approval.")
    else:
        # Earlier version-one retirement records describe a single slot.
        original, source = _source(state, identifier, backup, index)
        if source["identity"] != record["identity"] or source["parent"] != record["parent"]:
            _fail("Backup record changed since retirement approval.")
        members = [(index, source)]
    _references(state, backup, {operation, state.parent_operation})
    for _, source in members:
        _verify(data, backup, source, initial=False)
    for _, source in members:
        _remove(data, backup, source)
        boundary("purge-removed")
    _remove_secret(data, state, identifier, backup, record["secret"])
    with state.transaction():
        for member, source in members:
            if source["key"] == "filesystem":
                original["filesystem"].setdefault("purged_targets", []).append(member)
            else:
                original[source["key"]]["archive_purged"] = True
        _update(state, backup, original)
        record["phase"] = "committed"
        _update(state, operation, payload)
        transition(state, operation, "committed")
    return "committed"


def purge(data, state, p, *, boundary: Callable[[str], None] = lambda _: None):
    validate(p)
    identifier, backup, index = p["box"], p["backup"], p["index"]
    state.require_box_idle(identifier)
    _, members = _members(state, identifier, backup, index)
    _references(state, backup, {state.parent_operation})
    for _, source in members:
        _verify(data, backup, source, initial=True)
    secret = _secret_candidate(data, state, identifier, backup) if index == -1 else None
    with state.transaction():
        _references(state, backup, {state.parent_operation})
        if state.parent_operation and state.connection.execute(
                "SELECT cancel_requested FROM operations WHERE id=?", (state.parent_operation,)).fetchone()[0]:
            raise ManagerError("CANCELLED", "Purge cancelled before irreversible retirement.")
        operation = record_intent(state, "purge-backup", [identifier], {"purge": {
            "version": 1, "phase": "retiring", "box": identifier, "backup": backup, "index": index,
            "members": _decision(members), "secret": secret}})
        transition(state, operation, "active")
    boundary("purge-intent")
    try:
        recover(data, state, operation, boundary=boundary)
    except (ManagerError, OSError):
        with state.transaction():
            transition(state, operation, "recovery_required")
        raise ManagerError("BACKUP_PURGE_UNCERTAIN", "Purge interrupted; reconcile the exact recorded backup.") from None
    return {"operation": operation, "backup": backup, "index": index, "secret_removed": secret is not None}


def catalog(state, identifier=None):
    if identifier is not None:
        box_id(identifier)
    rows = []
    for row in state.connection.execute(
        "SELECT o.id,o.created_utc,p.payload_json FROM operations o JOIN operation_payloads p ON o.id=p.operation_id "
        "WHERE o.status='committed' ORDER BY o.created_utc DESC"):
        payload = json.loads(row["payload_json"])
        record = payload.get("filesystem")
        if record and record["phase"] == "committed":
            box = record["destination"]
            if identifier is not None and box != identifier:
                continue
            for key, items in _groups(record).items():
                item = items[0]
                path = ("Protected GitHub credential backup" if key[0] == "credential" else
                        "Native conversation " + key[1] if key[0] == "native" else "/".join(item["path"]))
                rows.append({"box": box, "operation": row["id"], "index": item["index"],
                             "path": path, "kind": "replacement" if any(i["new"] for i in items) else "removal",
                             "created_utc": row["created_utc"]})
        for key in ("deletion", "rebuild"):
            record = payload.get(key)
            if record and record["phase"] == "committed" and not record.get("archive_purged", False):
                box = record["box"]["id"]
                if identifier is None or identifier == box:
                    rows.append({"box": box, "operation": row["id"], "index": -1,
                                 "path": record["box"]["name"], "kind": key,
                                 "created_utc": row["created_utc"]})
        if len(rows) >= 512:
            return {"backups": rows[:512], "limited": True}
    return {"backups": rows, "limited": False}


def retain_latest(data, state, parent):
    """Retire older replacements only when the newer backup covers the
    old group's replaced primary paths. Keep native DB/brain/sidecars and
    credential pairs together; never prune unresolved or removal-only data.
    """
    from .supervisor import children, cancelled
    warnings = []
    for child in children(state, parent):
        if child["status"] != "committed":
            continue
        payload = json.loads(child["payload_json"] or "{}")
        record = payload.get("filesystem")
        if record is None:
            continue
        identifier = record["destination"]
        for key, items in _groups(record).items():
            newer_paths = {tuple(i["path"]) for i in items if i["new"] is not None}
            if not newer_paths or cancelled(state, parent):
                continue
            try:
                _, newest = _members(state, identifier, child["id"], items[0]["index"])
                for _, source in newest:
                    _verify(data, child["id"], source, initial=True)
                # Iterate exact destination transactions, not the bounded
                # public history listing. Older sidecars are coupled to
                # their DB and may be retired with an older complete group.
                older = list(state.connection.execute(
                    "SELECT o.id,p.payload_json FROM operations o JOIN operation_payloads p ON o.id=p.operation_id "
                    "JOIN operation_boxes b ON b.operation_id=o.id WHERE b.box_id=? AND o.status='committed' AND o.created_utc<?",
                    (identifier, child["created_utc"])))
                for candidate in older:
                    previous = json.loads(candidate["payload_json"]).get("filesystem")
                    if not previous or previous["destination"] != identifier:
                        continue
                    group = _groups(previous).get(key, [])
                    required = {tuple(i["path"]) for i in group if i["new"] is not None}
                    if not required or not required.issubset(newer_paths):
                        continue
                    if cancelled(state, parent):
                        break
                    purge(data, state, {"box": identifier, "backup": candidate["id"],
                                        "index": group[0]["index"], "confirmed": True})
            except ManagerError as error:
                if error.code.endswith("UNCERTAIN"):
                    raise
                warnings.append({"box": identifier, "code": error.code})
    return warnings
