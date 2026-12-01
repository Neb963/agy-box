"""Workspace-only rename, recoverable removal and verified backup restore."""
from __future__ import annotations
import json
from pathlib import Path

from .errors import ManagerError
from .journal import record_intent, transition
from .model import box_id
from .storage import Identity, relative_path, normalize_selections, private_root, scan_tree
from .staging import copy_stage
from .transaction import Selection, allocate_paths, commit, prepare, recover, transaction_roots, _load
from .transfers import _before_stop, _restore_running
from .resolver import _mount_label
from . import supervisor as sup


def validate(command, p):
    base = {"box", "confirmed", "leave_stopped"}
    fields = {"rename-file": {"source", "target"}, "delete-files": {"paths"},
              "restore": {"backup", "index", "replace"}}
    if (type(p) is not dict or set(p) != base | fields[command]
            or p["confirmed"] is not True or type(p["leave_stopped"]) is not bool):
        raise ManagerError("INVALID_ARGUMENT", "Confirm the selected workspace change.")
    identifier = box_id(p["box"])
    if command == "rename-file":
        src, dst = relative_path(p["source"]), relative_path(p["target"])
        if src == dst or src[:len(dst)] == dst or dst[:len(src)] == src:
            raise ManagerError("INVALID_SELECTION", "Rename paths overlap.")
    elif command == "delete-files":
        if type(p["paths"]) is not list or not 1 <= len(p["paths"]) <= 128:
            raise ManagerError("INVALID_SELECTION", "Select one to 128 files.")
        normalize_selections(p["paths"])
    else:
        box_id(p["backup"])
        if type(p["index"]) is not int or not 0 <= p["index"] < 4096 or type(p["replace"]) is not bool:
            raise ManagerError("INVALID_ARGUMENT", "Invalid backup selection.")
    return [identifier], p


def _backup(state, operation, identifier, index):
    payload, status = _load(state, operation)
    record = payload["filesystem"]
    if status != "committed" or record["phase"] != "committed" or record["destination"] != identifier:
        raise ManagerError("BACKUP_UNAVAILABLE", "Only settled backups belonging to the selected box may be restored.")
    try:
        item = record["targets"][index]
        if (item["index"] != index or item["skip"] or item["old"] is None or item["path"][0] != "workspace"
                or index in record.get("purged_targets", [])):
            raise ValueError()
    except (ValueError, IndexError, KeyError, TypeError):
        raise ManagerError("BACKUP_UNAVAILABLE", "Backup is not a workspace item.") from None
    return record, item


def history(data, state, identifier):
    state.get_box(box_id(identifier))
    result = []
    for row in state.connection.execute(
        "SELECT o.id,o.created_utc,p.payload_json FROM operations o JOIN operation_payloads p ON o.id=p.operation_id "
        "WHERE o.status='committed' AND json_extract(p.payload_json,'$.filesystem.destination')=? "
        "ORDER BY o.created_utc DESC LIMIT 128", (identifier,)):
        record = json.loads(row["payload_json"])["filesystem"]
        for item in record["targets"]:
            if (item["skip"] or item["old"] is None or item["path"][0] != "workspace"
                    or item["index"] in record.get("purged_targets", [])):
                continue
            if len(result) >= 512:
                return {"backups": result, "limited": True}
            result.append({"operation": row["id"], "index": item["index"], "path": "/".join(item["path"][1:]),
                           "created_utc": row["created_utc"]})
    return {"backups": result, "limited": False}


def run(data: Path, state, operation, command, p):
    from .network_lifecycle import _stop_locked
    validate(command, p)
    box = state.get_box(p["box"])
    running = _before_stop(data, state, operation, [box], p)
    child = None
    try:
        _stop_locked(data, state, box)
        with state.transaction():
            child = record_intent(state, command, [box.id], {"source_operation": operation})
            transition(state, child, "active")
        allocate_paths(data, child)
        with transaction_roots(data, box, child) as roots:
            target, stage, _ = roots
            label = _mount_label(box) or None
            cancelled = lambda: sup.cancelled(state, operation)
            if command == "rename-file":
                src = ("workspace", *relative_path(p["source"]))
                dst = ("workspace", *relative_path(p["target"]))
                if target.identity_at(dst) is not None:
                    raise ManagerError("CONFLICT", "Rename requires an absent destination.")
                snap = copy_stage(target, src, stage, ("target-0000",), label=label, cancel=cancelled)
                selections = [Selection(dst, snap.fingerprint), Selection(src, None, True)]
            elif command == "delete-files":
                paths = [("workspace", *v) for v in normalize_selections(p["paths"])]
                if any(target.identity_at(v) is None for v in paths):
                    raise ManagerError("SOURCE_CHANGED", "A selected workspace item no longer exists.")
                selections = [Selection(v, None, True) for v in paths]
            else:
                record, item = _backup(state, p["backup"], box.id, p["index"])
                slot = (f"target-{p['index']:04d}",)
                with private_root(data / "backups" / p["backup"]) as source:
                    if (source.identity != Identity.from_json(record["roots"][2])
                            or source.identity_at(slot) != Identity.from_json(item["old"])):
                        raise ManagerError("BACKUP_UNAVAILABLE", "Recorded backup identity differs.")
                    snap = copy_stage(source, slot, stage, ("target-0000",), expected=item["old_fingerprint"],
                                      label=label, cancel=cancelled)
                selections = [Selection(tuple(item["path"]), snap.fingerprint, p["replace"])]
            prepare(state, child, box, operation, roots, selections, label=label, was_running=bool(running))
            result = commit(state, child, roots)
    except (ManagerError, OSError) as error:
        if child:
            row = state.connection.execute("SELECT o.status,p.payload_json FROM operations o JOIN operation_payloads p ON o.id=p.operation_id WHERE o.id=?", (child,)).fetchone()
            if row["status"] not in sup.TERMINAL:
                if "filesystem" not in json.loads(row["payload_json"]):
                    with state.transaction():
                        transition(state, child, "rolled_back")
                else:
                    with transaction_roots(data, box, child, recovery=True) as roots:
                        recover(state, child, roots)
        if running and not p["leave_stopped"]:
            _restore_running(data, state, running)
        raise error
    restart = [] if p["leave_stopped"] else _restore_running(data, state, running)
    return {"status": result, "operation": child, "restart": restart}
