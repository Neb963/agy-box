"""Snapshot once; commit independent, durable destination transactions.

All entry points run in the supervising worker with every affected box locked.
Retained snapshots are identified by immutable operation IDs and fingerprints,
not by client paths. No repository content is parsed on the host.
"""
from __future__ import annotations

import json
from pathlib import Path

from .errors import ManagerError
from .journal import record_intent, transition, utc_now
from .locking import private_dir
from .model import Box, box_id
from .privatefile import fsync_dir
from .runtime import STOPPED, inspect_managed
from .resolver import _mount_label
from .storage import (Parts, box_parent, check_parts, disk_space, normalize_selections,
                      private_root, require_space, require_stopped, scan_tree)
from .staging import copy_stage, verify_stage
from .state import State, JOURNAL_VERSION
from .transaction import (Selection, allocate_paths, commit, prepare, recover,
                          transaction_roots)
from . import sandbox
from . import supervisor as sup

MODES = {"files": "git-files", "repository": "git-repository", "workspace": "git-workspace",
         "markdown": "markdown", "native": "native"}


def validate(p: dict) -> tuple[list[str], dict]:
    if type(p) is not dict:
        raise ManagerError("INVALID_ARGUMENT", "Invalid transfer request.")
    common = {"destinations", "replace", "confirmed", "leave_stopped"}
    initial = set(p) in (common | {"source", "scope", "paths"}, common | {"source", "scope", "paths", "limit"})
    retry = set(p) == common | {"snapshot"}
    if not (initial or retry):
        raise ManagerError("INVALID_ARGUMENT", "Invalid transfer parameters.")
    if any(type(p[key]) is not bool for key in ("confirmed", "leave_stopped")):
        raise ManagerError("INVALID_ARGUMENT", "Invalid transfer confirmation.")
    destinations, replacement = p["destinations"], p["replace"]
    if (type(destinations) is not list or not 1 <= len(destinations) <= 32
            or type(replacement) is not list or len(replacement) > 32):
        raise ManagerError("INVALID_SELECTION", "Choose one to 32 destination boxes.")
    targets = [box_id(v) for v in destinations]
    replacements = [box_id(v) for v in replacement]
    if len(set(targets)) != len(targets) or not set(replacements).issubset(targets):
        raise ManagerError("INVALID_SELECTION", "Duplicate destination or invalid replacement choice.")
    if retry:
        return targets, dict(p, snapshot=box_id(p["snapshot"]), destinations=targets, replace=replacements)
    source = box_id(p["source"])
    if source in targets:
        raise ManagerError("INVALID_SELECTION", "Source cannot also be a destination.")
    mode = p["scope"]
    if type(mode) is not str or mode not in MODES or type(p["paths"]) is not list or len(p["paths"]) > 128:
        raise ManagerError("INVALID_SELECTION", "Invalid transfer scope.")
    if mode in ("markdown", "native"):
        from .context import validate_ids, MAX_LIMIT
        paths = validate_ids(p["paths"])
        if "limit" in p and (type(p["limit"]) is not int or not 1 <= p["limit"] <= MAX_LIMIT):
            raise ManagerError("INPUT_LIMIT", "Invalid explicit conversation input limit.")
    elif "limit" in p:
        raise ManagerError("INVALID_ARGUMENT", "Input limit is only a conversation option.")
    elif mode == "workspace":
        if p["paths"] != []:
            raise ManagerError("INVALID_SELECTION", "Workspace copy selects the complete workspace.")
        paths = []
    else:
        selected = normalize_selections(p["paths"])
        if mode == "repository" and len(selected) != 1:
            raise ManagerError("INVALID_SELECTION", "Choose one complete repository.")
        if any(".git" in v for v in selected):
            raise ManagerError("GIT_LAYOUT", "Select the complete repository, not a Git metadata fragment.")
        paths = ["/".join(v) for v in selected]
    return [source, *targets], dict(p, source=source, destinations=targets, replace=replacements, paths=paths)


def _paths(p: dict) -> list[Parts]:
    if p["scope"] == "workspace":
        return [("workspace",)]
    return [("workspace", *v) for v in normalize_selections(p["paths"])]


def _slot(index: int) -> str:
    return f"target-{index:04d}"


def _work(data: Path, snapshot: str) -> Path:
    private_dir(data / "transfers")
    return private_dir(data / "transfers" / box_id(snapshot))


def _persist(state: State, operation: str, **updates) -> None:
    _, payload, _, _, _ = sup._row(state, operation)
    payload.update(updates)
    encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    if len(encoded) > 1024 * 1024:
        raise ManagerError("JOURNAL_INVALID", "Transfer journal exceeds its bound.")
    with state.transaction():
        state.connection.execute("UPDATE operation_payloads SET payload_json=? WHERE operation_id=?",
                                 (encoded, operation))
        state.connection.execute("UPDATE operations SET updated_utc=? WHERE id=?", (utc_now(), operation))


def _before_stop(data: Path, state: State, operation: str, boxes: list[Box], p: dict) -> dict[str, bool]:
    from .network_lifecycle import offline_record
    running = {}
    for box in boxes:
        status = inspect_managed(box)
        if status == "running":
            running[box.id] = offline_record(state, box)
        elif status not in STOPPED:
            raise ManagerError("BOX_STATE", "All selected boxes must have a known runtime state.")
    if running and not p["confirmed"]:
        raise ManagerError("CONFIRM_STOP_START", "Confirm stopping affected running boxes and their sessions.")
    _persist(state, operation, prior_running=list(running),
             prior_offline=[identifier for identifier, offline in running.items() if offline])
    return running


def _restore_running(data: Path, state: State, running: dict[str, bool]) -> list[dict]:
    from .network_lifecycle import _start_locked, offline_start, verify_offline
    result = []
    for identifier, offline in running.items():
        try:
            state.require_box_idle(identifier)
            box = state.get_box(identifier)
            if inspect_managed(box) == "running":
                if offline:
                    verify_offline(data, state, box)
                result.append({"box": identifier, "status": "running", "offline": offline})
                continue
            if offline:
                # A storage or credential operation must not silently turn
                # an explicitly disconnected box into a VPN-connected box.
                restored = offline_start(data, state, identifier)
                result.append({"box": identifier, "status": restored["docker_state"],
                               "observation": restored["observation"]["status"],
                               "offline": True, "authentication": restored["authentication"]})
                continue
            restored = _start_locked(data, state, box)
            result.append({"box": identifier, "status": restored.docker_state,
                           "observation": restored.observation.status})
        except ManagerError as error:
            result.append({"box": identifier, "status": "not-restored", "code": error.code})
    return result


def _snapshot(data: Path, state: State, operation: str, p: dict, image: str) -> dict:
    if p["scope"] in ("markdown", "native"):
        from .context import snapshot
        return snapshot(data, state, operation, p, image)
    source = state.get_box(p["source"])
    require_stopped(source)
    paths = _paths(p)
    private_dir(data / "transfers", create=True)
    fsync_dir(data)
    work = data / "transfers" / operation
    work.mkdir(mode=0o700)
    fsync_dir(work.parent)
    sandbox.create_input(data, operation)
    sandbox.create_scratch(data, operation)
    cancelled = lambda: sup.cancelled(state, operation)
    entries = []
    with box_parent(data, source) as src, private_root(work) as dst:
        initial = [scan_tree(src, path) for path in paths]
        if p["scope"] == "repository" and initial[0].identity.kind != "directory":
            raise ManagerError("GIT_LAYOUT", "Repository selection must be a directory.")
        space = disk_space(dst.fd)
        required = sum(m.allocation(space.block) for m in initial)
        require_space(space, required * (1 + len(p["destinations"])))
        for index, (path, expected) in enumerate(zip(paths, initial, strict=True)):
            staged = copy_stage(src, path, dst, ("input", _slot(index)),
                                expected=expected.fingerprint, cancel=cancelled)
            entries.append({"path": list(path), "fingerprint": staged.fingerprint})
    sandbox.run(data, state, operation, image, MODES[p["scope"]])
    with private_root(work) as dst:
        for index, entry in enumerate(entries):
            verify_stage(dst, ("input", _slot(index)), entry["fingerprint"], sync=True)
    result = {"version": 1, "source": source.id, "scope": p["scope"], "targets": entries,
              "destinations": p["destinations"]}
    _persist(state, operation, snapshot_manifest=result)
    return result


def _retained(data: Path, state: State, snapshot: str, destinations: list[str]) -> dict:
    row, payload, command, _, _ = sup._row(state, snapshot)
    if command != "transfer" or row["status"] not in sup.TERMINAL:
        raise ManagerError("SNAPSHOT_UNAVAILABLE", "Source snapshot is not from a settled transfer.")
    try:
        manifest = payload["snapshot_manifest"]
        if manifest["version"] != 1 or manifest["scope"] not in MODES:
            raise ValueError()
        from .agy_install import normalized_version
        if manifest.get("source_version") is not None and normalized_version(manifest["source_version"]) is None:
            raise ValueError()
        if not set(destinations).issubset(manifest["destinations"]):
            raise ValueError()
        if not manifest["targets"] or len(manifest["targets"]) > 128:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise ManagerError("SNAPSHOT_UNAVAILABLE", "Retained transfer snapshot is incomplete.") from None
    for destination in destinations:
        if state.connection.execute(
                "SELECT 1 FROM operations o JOIN operation_payloads p ON p.operation_id=o.id "
                "WHERE json_extract(p.payload_json,'$.filesystem.snapshot')=? "
                "AND json_extract(p.payload_json,'$.filesystem.destination')=? AND o.status='committed'",
                (snapshot, destination)).fetchone():
            raise ManagerError("ALREADY_COMMITTED", "A successful destination cannot be retried.")
    with private_root(_work(data, snapshot)) as source:
        for index, entry in enumerate(manifest["targets"]):
            parts = check_parts(tuple(entry["path"]))
            if manifest["scope"] in ("markdown", "native"):
                from .context import validate_entry
                validate_entry(manifest["scope"], entry)
                if entry["fingerprint"] is not None:
                    verify_stage(source, ("ready", _slot(index)), entry["fingerprint"])
            else:
                if parts[0] != "workspace":
                    raise ManagerError("JOURNAL_INVALID", "Retained snapshot has invalid workspace scope.")
                verify_stage(source, ("input", _slot(index)), entry["fingerprint"])
    return manifest


def _one(data: Path, state: State, operation: str, snapshot: str, manifest: dict,
         destination: Box, replacement: bool, prior_running: bool) -> dict:
    require_stopped(destination)
    state.require_box_idle(destination.id)
    with state.transaction():
        child = record_intent(state, "transfer", [destination.id],
                              {"snapshot": snapshot, "scope": manifest["scope"],
                               "source": manifest["source"], "destination": destination.id})
        transition(state, child, "active")
    try:
        allocate_paths(data, child)
        with private_root(_work(data, snapshot)) as source, \
                transaction_roots(data, destination, child) as roots:
            label = _mount_label(destination) or None
            selections = []
            for index, entry in enumerate(manifest["targets"]):
                path = check_parts(tuple(entry["path"]))
                context = manifest["scope"] in ("markdown", "native")
                if context:
                    from .context import validate_entry
                    validate_entry(manifest["scope"], entry)
                if entry["fingerprint"] is not None:
                    copy_stage(source, ("ready" if context else "input", _slot(index)), roots[1], (_slot(index),),
                               expected=entry["fingerprint"], label=label,
                               cancel=lambda: sup.cancelled(state, operation))
                elif not context:
                    raise ManagerError("JOURNAL_INVALID", "Unexpected removal-only workspace target.")
                selections.append(Selection(path, entry["fingerprint"], replacement))
            prepare(state, child, destination, snapshot, roots, selections,
                    label=label, was_running=prior_running)
            result = commit(state, child, roots)
        outcome = {"box": destination.id, "status": result, "operation": child}
        if manifest["scope"] == "native":
            from .agy_install import cached_version
            src, dst = manifest.get("source_version"), cached_version(state, destination)
            outcome.update(source_version=src, destination_version=dst,
                           version_warning="Different last-observed AGY versions; verify native resume."
                           if src and dst and src != dst else None)
        return outcome
    except (ManagerError, OSError) as error:
        code = error.code if isinstance(error, ManagerError) else "STORAGE_IO"
        row = state.connection.execute("SELECT o.status,p.payload_json FROM operations o "
                                       "JOIN operation_payloads p ON p.operation_id=o.id WHERE o.id=?", (child,)).fetchone()
        if row["status"] not in sup.TERMINAL:
            if "filesystem" not in json.loads(row["payload_json"]):
                with state.transaction():
                    transition(state, child, "rolled_back")
            else:
                try:
                    with transaction_roots(data, destination, child, recovery=True) as roots:
                        recover(state, child, roots)
                except (ManagerError, OSError):
                    pass
        final = state.connection.execute("SELECT status FROM operations WHERE id=?", (child,)).fetchone()[0]
        return {"box": destination.id, "status": final if final in sup.TERMINAL else "recovery_required",
                "operation": child, "code": code}


def run(data: Path, state: State, operation: str, p: dict, image: str) -> dict:
    """A normal failure restores prior running boxes only when safely settled."""
    from .network_lifecycle import _stop_locked
    identifiers, p = validate(p)
    boxes = [state.get_box(v) for v in identifiers]
    snapshot = p.get("snapshot", operation)
    retained = _retained(data, state, snapshot, p["destinations"]) if "snapshot" in p else None
    running = _before_stop(data, state, operation, boxes, p)
    results = []
    _persist(state, operation, destinations=results, source_snapshot=snapshot)
    try:
        for box in boxes:
            if sup.cancelled(state, operation):
                raise ManagerError("CANCELLED", "Transfer cancelled before snapshot.")
            _stop_locked(data, state, box)
        manifest = retained if retained is not None else _snapshot(data, state, operation, p, image)
        for identifier in p["destinations"]:
            if sup.cancelled(state, operation):
                results.append({"box": identifier, "status": "cancelled", "code": "CANCELLED"})
            else:
                results.append(_one(data, state, operation, snapshot, manifest, state.get_box(identifier),
                                    identifier in p["replace"], identifier in running))
            _persist(state, operation, destinations=results)
    except (ManagerError, OSError) as error:
        code = error.code if isinstance(error, ManagerError) else "STORAGE_IO"
        if code.endswith("UNCERTAIN"):
            raise
        results.extend({"box": identifier, "status": "failed", "code": code}
                       for identifier in p["destinations"] if not any(r["box"] == identifier for r in results))
        _persist(state, operation, destinations=results)
    restored = [] if p["leave_stopped"] else _restore_running(data, state, running)
    _persist(state, operation, restart=restored)
    return {"snapshot": snapshot, "destinations": results, "restart": restored,
            "conversations": manifest.get("conversations", []) if "manifest" in locals() else []}
