"""Durable requests and one root-owned transient systemd unit per request.

Systemd owns process lifetime. SQLite owns operation intent. A stopped or
missing unit alone never proves that a Docker parser or transaction is gone.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from .errors import ManagerError
from .journal import record_intent, transition, utc_now
from .locking import admission_lock, box_locks
from .model import Box, box_id, new_id, relay_hostname
from .state import JOURNAL_VERSION, State

WORKER = "/opt/agy-box/agy-box-worker"
TERMINAL = frozenset({"committed", "rolled_back", "failed"})
ENV = {"PATH": "/usr/bin:/usr/sbin", "HOME": "/", "LANG": "C", "LC_ALL": "C"}


def unit(operation: str) -> str:
    return "agy-box-op-" + box_id(operation) + ".service"


def validate_request(raw: object, *, initial: bool = True) -> tuple[str, list[str], dict]:
    """Strict command-specific data, not arbitrary shell or Docker operands."""
    if type(raw) is not dict or set(raw) != {"command", "parameters"}:
        raise ManagerError("INVALID_ARGUMENT", "Expected a command and parameters.")
    command, p = raw["command"], raw["parameters"]
    if type(command) is not str or type(p) is not dict:
        raise ManagerError("INVALID_ARGUMENT", "Invalid worker request.")
    if command == "configure-box":
        from .limits import validate
        boxes, parameters = validate(p)
        return command, boxes, parameters
    if command == "purge-backup":
        from .backups import validate
        boxes, parameters = validate(p)
        return command, boxes, parameters
    if command in ("import", "export"):
        from .host_transfer import validate
        boxes, parameters = validate(command, p)
        return command, boxes, parameters
    if command in ("rename-file", "delete-files", "restore"):
        from .fileops import validate
        boxes, parameters = validate(command, p)
        return command, boxes, parameters
    if command == "transfer":
        from .transfers import validate
        boxes, parameters = validate(p)
        return command, boxes, parameters
    if command == "create":
        expected = {"name", "relay", "memory_mib", "cpus"}
        if not initial:
            expected.add("box")
        if set(p) not in (expected, expected | {"mtu"}):
            raise ManagerError("INVALID_ARGUMENT", "Invalid create parameters.")
        identifier = new_id() if initial else box_id(p["box"])
        mtu = p.get("mtu", 1280)
        Box(identifier, p["name"], p["relay"], memory_mib=p["memory_mib"], cpus=p["cpus"], mtu=mtu)
        return command, [identifier], dict(p, box=identifier, mtu=mtu)
    if command == "install-agy":
        if set(p) != {"box", "confirmed"} or p["confirmed"] is not True:
            raise ManagerError("CONFIRM_INSTALL", "Approve the official AGY installation or update.")
        return command, [box_id(p["box"])], dict(p)
    if command in ("delete", "rebuild"):
        if set(p) != {"box", "confirmed"} or p["confirmed"] is not True:
            raise ManagerError("CONFIRM_" + command.upper(), "Explicit destructive lifecycle confirmation is required.")
        return command, [box_id(p["box"])], dict(p)
    if command == "capture-github":
        from .credentials import git_identity
        if (set(p) != {"box", "name", "email", "approved", "confirmed", "leave_stopped"}
                or p["approved"] is not True or type(p["confirmed"]) is not bool
                or type(p["leave_stopped"]) is not bool):
            raise ManagerError("CONFIRM_CREDENTIAL", "Approve native credential capture and stop/start policy explicitly.")
        git_identity(p["name"], p["email"])
        return command, [box_id(p["box"])], dict(p)
    if command == "provision-github":
        if set(p) == {"box"}:
            # Existing v1 requests remain readable; they never stop a running box.
            return command, [box_id(p["box"])], dict(p)
        if (set(p) != {"box", "generation", "confirmed", "leave_stopped"}
                or type(p["generation"]) is not int or not 1 <= p["generation"] < 2**63
                or type(p["confirmed"]) is not bool or type(p["leave_stopped"]) is not bool):
            raise ManagerError("INVALID_ARGUMENT", "Invalid credential copy policy.")
        return command, [box_id(p["box"])], dict(p)
    if command in ("start", "offline-start", "observe", "stop", "reconnect", "retry-create"):
        if set(p) != {"box"}:
            raise ManagerError("INVALID_ARGUMENT", "Expected a box ID.")
        return command, [box_id(p["box"])], dict(p)
    if command == "switch-relay":
        if set(p) != {"box", "relay", "confirmed"} or type(p["confirmed"]) is not bool:
            raise ManagerError("INVALID_ARGUMENT", "Invalid relay switch.")
        relay_hostname(p["relay"])
        return command, [box_id(p["box"])], dict(p)
    raise ManagerError("INVALID_ARGUMENT", "Unsupported worker command.")


def _system(argv: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=ENV, cwd="/", close_fds=True,
                              timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ManagerError("WORKER_UNCERTAIN", "Systemd request could not be verified.") from None


def launch(operation: str) -> None:
    result = _system(["/usr/bin/systemd-run", "--unit=" + unit(operation), "--property=Type=exec",
                      "--property=KillMode=control-group", "--property=TimeoutStopSec=15s",
                      "--property=Restart=no", "--property=UMask=0077",
                      "--property=StandardInput=null", "--property=StandardOutput=null",
                      "--property=StandardError=null", "--", WORKER, operation])
    if result.returncode:
        # Leave the durable intent; an error may follow successful submission.
        raise ManagerError("WORKER_UNCERTAIN", "Worker launch uncertain; reconcile the recorded operation.")


def _row(state: State, operation: str):
    row = state.connection.execute(
        "SELECT o.*,p.payload_json FROM operations o JOIN operation_payloads p ON p.operation_id=o.id WHERE o.id=?",
        (box_id(operation),)).fetchone()
    if row is None or row["journal_version"] != JOURNAL_VERSION:
        raise ManagerError("JOURNAL_INVALID", "Worker operation missing or unsupported.")
    try:
        payload = json.loads(row["payload_json"])
        request = payload["worker_request"]
        if request["version"] != 1:
            raise ValueError()
        command, boxes, parameters = validate_request(
            {"command": request["command"], "parameters": request["parameters"]}, initial=False)
        recorded = [r[0] for r in state.connection.execute(
            "SELECT box_id FROM operation_boxes WHERE operation_id=? ORDER BY box_id", (operation,))]
        if command != row["kind"] or sorted(boxes) != recorded:
            raise ValueError()
        return row, payload, command, boxes, parameters
    except (ValueError, KeyError, TypeError, ManagerError):
        raise ManagerError("JOURNAL_INVALID", "Invalid worker request journal.") from None


def save_result(state: State, operation: str, result: dict, status: str) -> None:
    _, payload, _, _, _ = _row(state, operation)
    payload["result"] = result
    with state.transaction():
        state.connection.execute("UPDATE operation_payloads SET payload_json=? WHERE operation_id=?",
                                 (json.dumps(payload, ensure_ascii=True, separators=(",", ":")), operation))
        transition(state, operation, status)


def submit_guarded(data: Path, state: State, request: object) -> str:
    from .locking import lock_file
    command, boxes, parameters = validate_request(request)
    operation = new_id()
    with lock_file(data / "locks" / ("launch-" + operation + ".lock")):
        with box_locks(data / "locks", boxes), admission_lock(data / "locks"), state.transaction():
            for value in boxes:
                if command not in ("create", "purge-backup"):
                    state.get_box(value)
            record_intent(state, command, boxes, {
                "worker_request": {"version": 1, "command": command, "parameters": parameters}},
                operation_id=operation)
        try:
            launch(operation)
        except ManagerError:
            # The request ID remains available to the owner even when systemd
            # failed ambiguously. Never fabricate a terminal status.
            pass
    return operation


def quiescent(operation: str) -> bool:
    """Require terminal/missing unit and an absent or empty exact cgroup."""
    result = _system(["/usr/bin/systemctl", "show", unit(operation),
                      "--property=LoadState,ActiveState,SubState,ControlGroup,MainPID"])
    try:
        values = dict(line.split("=", 1) for line in result.stdout.decode("ascii").splitlines())
        if values.get("LoadState") not in ("loaded", "not-found"):
            return False
        if values.get("ActiveState") not in ("inactive", "failed") or values.get("MainPID") != "0":
            return False
        expected = "/system.slice/" + unit(operation)
        if values.get("ControlGroup") not in ("", expected):
            return False
        path = Path("/sys/fs/cgroup" + expected)
        try:
            events = dict(line.split() for line in (path / "cgroup.events").read_text().splitlines())
            return events.get("populated") == "0"
        except FileNotFoundError:
            return not path.exists()
    except (ValueError, OSError, UnicodeError):
        return False


def children(state: State, operation: str):
    return list(state.connection.execute(
        "SELECT o.*,p.payload_json FROM operation_children c JOIN operations o ON o.id=c.child_id "
        "LEFT JOIN operation_payloads p ON p.operation_id=o.id WHERE c.parent_id=? ORDER BY o.created_utc,o.id",
        (box_id(operation),)))


def status(state: State, operation: str) -> dict:
    row, payload, _, boxes, _ = _row(state, operation)
    return {"id": operation, "kind": row["kind"], "status": row["status"],
            "boxes": boxes, "cancel_requested": bool(row["cancel_requested"]),
            "result": payload.get("result"), "created_utc": row["created_utc"],
            "updated_utc": row["updated_utc"]}


def cancel(state: State, operation: str) -> dict:
    _row(state, operation)
    with state.transaction():
        state.connection.execute(
            "UPDATE operations SET cancel_requested=1,updated_utc=? WHERE id=? AND status IN ('intent','active')",
            (utc_now(), operation))
    return status(state, operation)


def cancelled(state: State, operation: str) -> bool:
    return bool(state.connection.execute("SELECT cancel_requested FROM operations WHERE id=?",
                                         (box_id(operation),)).fetchone()[0])


def recover(data: Path, state: State, operation: str) -> dict:
    """Explicit reconciliation, never restart a box after worker loss."""
    from .locking import lock_file
    from .network_lifecycle import _teardown, _store_observation
    from .relay import Observation
    from .runtime import inspect_managed, STOPPED
    from .sandbox import cleanup
    from .transaction import recover as recover_files, transaction_roots
    with lock_file(data / "locks" / ("launch-" + box_id(operation) + ".lock")):
        row, payload, command, boxes, parameters = _row(state, operation)
        if not quiescent(operation):
            raise ManagerError("BOX_BUSY", "Worker or its cgroup has not terminated.")
        with box_locks(data / "locks", boxes):
            records = children(state, operation)
            try:
                cleanup(state, operation)
                for child in records:
                    cleanup(state, child["id"])
            except ManagerError:
                if row["status"] not in TERMINAL:
                    with state.transaction():
                        transition(state, operation, "recovery_required")
                raise
            if row["status"] not in TERMINAL:
                try:
                    state.parent_operation = operation
                    for child in records:
                        if child["status"] in TERMINAL:
                            continue
                        if child["journal_version"] != JOURNAL_VERSION:
                            raise ManagerError("JOURNAL_INVALID", "Unsupported child journal.")
                        p = json.loads(child["payload_json"] or "{}")
                        affected = [r[0] for r in state.connection.execute(
                            "SELECT box_id FROM operation_boxes WHERE operation_id=?", (child["id"],))]
                        if "filesystem" in p:
                            box = state.get_box(p["filesystem"]["destination"])
                            _teardown(data, state, box)
                            with transaction_roots(data, box, child["id"], recovery=True) as roots:
                                recover_files(state, child["id"], roots)
                        elif child["kind"] in ("start", "offline-start", "observe", "stop", "reconnect", "switch-relay"):
                            for value in affected:
                                box = state.get_box(value)
                                _teardown(data, state, box)
                                with state.transaction():
                                    previous = p.get("previous_relay")
                                    if previous is not None:
                                        state.connection.execute("UPDATE boxes SET relay=? WHERE id=?",
                                                                 (relay_hostname(previous), value))
                                    _store_observation(state, state.get_box(value), Observation("Offline"))
                            with state.transaction():
                                transition(state, child["id"], "rolled_back")
                        elif child["kind"] == "configure-box":
                            from .limits import recover as recover_limits
                            recover_limits(data, state, child["id"])
                        elif child["kind"] == "purge-backup":
                            from .backups import recover as recover_purge
                            recover_purge(data, state, child["id"])
                        elif child["kind"] == "create":
                            from .lifecycle import recover_creation
                            recover_creation(data, state, child["id"])
                        elif child["kind"] == "delete":
                            from .deletion import recover_delete
                            recover_delete(data, state, child["id"])
                        elif child["kind"] == "rebuild":
                            from .rebuild import recover_rebuild
                            recover_rebuild(data, state, child["id"])
                        elif child["kind"] in ("transfer", "provision-github", "rename-file", "delete-files", "restore", "import"):
                            # No filesystem publication before prepare.
                            with state.transaction():
                                transition(state, child["id"], "rolled_back")
                        else:
                            raise ManagerError("RECOVERY_REQUIRED", "Unresolved lifecycle creation or deletion; preserve resources.")
                    for value in boxes:
                        if command != "purge-backup" and state.connection.execute("SELECT 1 FROM boxes WHERE id=?", (value,)).fetchone():
                            box = state.get_box(value)
                            if box.container and inspect_managed(box) not in STOPPED:
                                _teardown(data, state, box)
                    settled = children(state, operation)
                    # A durable deletion retirement may have completed during
                    # recovery. Do not report that removed registration as
                    # rolled back, and retain the child outcome evidence.
                    retired = any(c["kind"] in ("delete", "rebuild", "purge-backup", "configure-box") and c["status"] == "committed" for c in settled)
                    published = any(c["status"] == "committed" and (
                        c["kind"] == "provision-github" or
                        "filesystem" in json.loads(c["payload_json"] or "{}")) for c in settled)
                    if command == "export":
                        from .host_transfer import recover_export
                        published = recover_export(data, state, operation, payload, parameters)
                    created = any(c["kind"] == "create" and c["status"] == "committed" for c in settled)
                    result = {"recovered": True, "children": [{"id": c["id"], "kind": c["kind"],
                                                               "status": c["status"]} for c in settled]}
                    if created:
                        from .credentials import current
                        profile = current(state)
                        box = state.get_box(boxes[0])
                        result["box"] = box.id
                        result["credential_pending"] = profile is not None and box.credential_generation != profile.generation
                    save_result(state, operation, result,
                                "failed" if result.get("credential_pending") else
                                "committed" if retired or created or published else "rolled_back")
                except Exception:
                    with state.transaction():
                        transition(state, operation, "recovery_required")
                    raise
                finally:
                    state.parent_operation = None
            # Clear only the exact failed transient unit after journal completion
            # and verified worker/parser quiescence.
            result = status(state, operation)
            if quiescent(operation):
                query = _system(["/usr/bin/systemctl", "show", unit(operation), "--property=ActiveState"])
                if query.stdout.strip() == b"ActiveState=failed":
                    reset = _system(["/usr/bin/systemctl", "reset-failed", unit(operation)])
                    if reset.returncode:
                        result["cleanup_pending"] = True
            return result


def reconcile(data: Path, state: State) -> dict:
    """First-launch reconciliation. Never interrupt an active worker."""
    state.require_mutation_safe()
    candidates = [row[0] for row in state.connection.execute(
        "SELECT o.id FROM operations o JOIN operation_payloads p ON o.id=p.operation_id "
        "WHERE o.status NOT IN ('committed','rolled_back','failed') "
        "AND json_type(p.payload_json,'$.worker_request')='object' ORDER BY o.created_utc")]
    failed = _system(["/usr/bin/systemctl", "list-units", "--all", "--type=service", "--state=failed",
                      "--plain", "--no-legend", "--no-pager", "agy-box-op-*.service"])
    if failed.returncode:
        raise ManagerError("WORKER_UNCERTAIN", "Cannot enumerate failed operation units.")
    for line in failed.stdout.decode("ascii", errors="replace").splitlines():
        name = line.split()[0] if line.split() else ""
        if not name.startswith("agy-box-op-") or not name.endswith(".service"):
            continue
        value = name[len("agy-box-op-"):-len(".service")]
        try:
            _row(state, value)
        except ManagerError:
            continue  # unknown or incompatible unit is not ours to remove
        if value not in candidates:
            candidates.append(value)
    result = []
    for value in candidates:
        try:
            if not quiescent(value):
                result.append({"operation": value, "status": "active-or-uncertain"})
                continue
            result.append(recover(data, state, value))
        except ManagerError as error:
            result.append({"operation": value, "code": error.code})
    # Any unsupported or orphaned nonterminal journal still blocks mutations
    # to its affected box through require_box_idle.
    return {"operations": result, "pending_operations": state.pending_count()}
