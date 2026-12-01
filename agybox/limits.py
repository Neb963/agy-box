"""Durable resource limit changes for exactly one stopped box.

A submitted Docker update without a durable acknowledgement is ambiguous:
the daemon may still be processing the request. Do not issue a second
update or allow a start until recovery can establish the outcome.
"""
from dataclasses import asdict, replace
import json
import os

from .errors import ManagerError
from .journal import record_intent, transition
from .model import Box, box_id, bounded_int
from .network_lifecycle import _boot_id
from .runtime import STOPPED, _docker_output, registered_presence, verify_config


def validate(p):
    if type(p) is not dict or set(p) != {"box", "memory_mib", "cpus", "mtu"}:
        raise ManagerError("INVALID_ARGUMENT", "Expected box and resource limits.")
    value = box_id(p["box"])
    bounded_int(p["memory_mib"], 6, 2**31 - 1, "memory limit")
    bounded_int(p["cpus"], 1, 2**16 - 1, "CPU limit")
    bounded_int(p["mtu"], 576, 1500, "tunnel MTU")
    return [value], dict(p)


def _idle(data, state, box):
    for table in ("runtime_reservations", "relay_reservations", "network_resources"):
        if state.connection.execute(f"SELECT 1 FROM {table} WHERE box_id=?", (box.id,)).fetchone():
            raise ManagerError("RECOVERY_REQUIRED", "Reconcile runtime reservations before changing limits.")
    if state.connection.execute("SELECT 1 FROM settings WHERE key=?", ("offline:" + box.id,)).fetchone():
        raise ManagerError("RECOVERY_REQUIRED", "Reconcile offline runtime before changing limits.")
    _verify(data, box)


def _verify(data, box):
    presence = registered_presence(box)
    if box.container is None:
        if presence != "absent":
            raise ManagerError("RECOVERY_REQUIRED", "Unexpected container generation.")
    else:
        if presence not in STOPPED:
            raise ManagerError("BOX_RUNNING", "Stop the selected box before changing resource limits.")
        verify_config(data, box)


def _publish(state, operation, old, new):
    with state.transaction():
        if state.get_box(old.id) != old:
            raise ManagerError("RECOVERY_REQUIRED", "Registered box changed during resource update.")
        state.connection.execute("UPDATE boxes SET memory_mib=?,cpus=?,mtu=? WHERE id=?",
                                 (new.memory_mib, new.cpus, new.mtu, new.id))
        transition(state, operation, "committed")


def configure(data, state, p, *, boundary=lambda _: None):
    validate(p)
    old = state.get_box(p["box"])
    state.require_box_idle(old.id)
    _idle(data, state, old)
    if p["cpus"] > (os.cpu_count() or 1):
        raise ManagerError("INVALID_ARGUMENT", "CPU limit exceeds available host processors.")
    new = replace(old, memory_mib=p["memory_mib"], cpus=p["cpus"], mtu=p["mtu"])
    if new == old:
        return {"box": asdict(new), "status": "unchanged"}
    from .supervisor import cancelled
    if state.parent_operation and cancelled(state, state.parent_operation):
        raise ManagerError("CANCELLED", "Limit update cancelled before submission.")
    record = {"version": 1, "phase": "prepared", "boot": _boot_id(),
              "old": asdict(old), "new": asdict(new)}
    with state.transaction():
        operation = record_intent(state, "configure-box", [old.id], {"limits": record})
        transition(state, operation, "active")

    def phase(value):
        record["phase"] = value
        with state.transaction():
            state.connection.execute("UPDATE operation_payloads SET payload_json=? WHERE operation_id=?",
                                     (json.dumps({"limits": record}, separators=(",", ":")), operation))

    boundary("limits-prepared")
    if state.parent_operation and cancelled(state, state.parent_operation):
        with state.transaction():
            transition(state, operation, "rolled_back")
        raise ManagerError("CANCELLED", "Limit update cancelled before submission.")
    try:
        if old.container and (old.memory_mib, old.cpus) != (new.memory_mib, new.cpus):
            phase("submitted")
            memory = str(new.memory_mib * 1024**2)
            _docker_output(["update", "--memory", memory, "--memory-swap", memory,
                            "--cpus", str(new.cpus), old.container], timeout=30)
            phase("acknowledged")
            boundary("limits-acknowledged")
        _verify(data, new)
        _publish(state, operation, old, new)
    except (ManagerError, OSError):
        with state.transaction():
            transition(state, operation, "recovery_required")
        raise ManagerError("LIMITS_UNCERTAIN", "Resource update is unresolved; recover before starting this box.") from None
    return {"box": asdict(new), "status": "committed", "operation": operation}


def recover(data, state, operation):
    row = state.connection.execute("SELECT o.kind,p.payload_json FROM operations o JOIN operation_payloads p "
                                   "ON o.id=p.operation_id WHERE o.id=?", (box_id(operation),)).fetchone()
    try:
        if row is None or row["kind"] != "configure-box":
            raise ValueError()
        record = json.loads(row["payload_json"])["limits"]
        if record["version"] != 1 or record["phase"] not in ("prepared", "submitted", "acknowledged"):
            raise ValueError()
        old, new = Box(**record["old"]), Box(**record["new"])
        if replace(old, memory_mib=new.memory_mib, cpus=new.cpus, mtu=new.mtu) != new:
            raise ValueError()
        validate({"box": new.id, "memory_mib": new.memory_mib, "cpus": new.cpus, "mtu": new.mtu})
        if [r[0] for r in state.connection.execute("SELECT box_id FROM operation_boxes WHERE operation_id=?",
                                                   (operation,))] != [old.id]:
            raise ValueError()
        if state.get_box(old.id) != old:
            raise ValueError()
    except (ValueError, KeyError, TypeError, ManagerError):
        raise ManagerError("JOURNAL_INVALID", "Invalid resource limit journal; preserve registered box.") from None
    if record["phase"] == "prepared":
        _verify(data, old)
        with state.transaction():
            transition(state, operation, "rolled_back")
        return "rolled_back"
    if record["phase"] == "submitted" and record["boot"] == _boot_id():
        raise ManagerError("LIMITS_UNCERTAIN", "Docker update was not acknowledged. After a safe host reboot, retry recovery.")
    try:
        _verify(data, new)
    except ManagerError as error:
        if error.code != "RUNTIME_UNSAFE":
            raise
        _verify(data, old)
        with state.transaction():
            transition(state, operation, "rolled_back")
        return "rolled_back"
    _publish(state, operation, old, new)
    return "committed"
