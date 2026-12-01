"""Small typed operation-intent API, shared by lifecycle and later transactions."""
from __future__ import annotations

from datetime import datetime, timezone
import json

from .errors import ManagerError
from .model import OPERATION_KINDS, box_id, new_id
from .state import JOURNAL_VERSION, State


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def record_intent(state: State, kind: str, boxes: list[str], payload: dict, *,
                  operation_id: str | None = None) -> str:
    """Caller has relevant box/admission locks and an open write transaction.

    Payload is constructed by trusted typed call sites, never arbitrary client JSON.
    """
    if kind not in OPERATION_KINDS or type(payload) is not dict:
        raise ManagerError("INVALID_ARGUMENT", "Invalid operation intent.")
    operation = new_id() if operation_id is None else box_id(operation_id)
    for value in sorted(set(boxes)):
        state.require_box_idle(value)
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    if len(encoded) > 256 * 1024:
        raise ManagerError("INVALID_ARGUMENT", "Operation intent exceeds its journal limit.")
    now = utc_now()
    state.connection.execute(
        "INSERT INTO operations VALUES (?, ?, ?, 'intent', ?, ?, 0)",
        (operation, kind, JOURNAL_VERSION, now, now))
    state.connection.execute("INSERT INTO operation_payloads VALUES (?, ?)", (operation, encoded))
    for value in sorted(set(boxes)):
        state.connection.execute("INSERT INTO operation_boxes VALUES (?, ?)", (operation, box_id(value)))
    if state.parent_operation is not None:
        for value in set(boxes):
            if state.connection.execute("SELECT 1 FROM operation_boxes WHERE operation_id=? AND box_id=?",
                                        (state.parent_operation, value)).fetchone() is None:
                raise ManagerError("JOURNAL_INVALID", "Child operation exceeds its parent scope.")
        state.connection.execute("INSERT INTO operation_children VALUES (?, ?)",
                                 (state.parent_operation, operation))
    return operation


def transition(state: State, operation: str, status: str) -> None:
    if status not in ("active", "recovery_required", "committed", "rolled_back", "failed"):
        raise ManagerError("INVALID_ARGUMENT", "Invalid operation transition.")
    updated = state.connection.execute(
        "UPDATE operations SET status=?, updated_utc=? WHERE id=? AND status IN ('intent','active','recovery_required')",
        (status, utc_now(), box_id(operation)))
    if updated.rowcount != 1:
        raise ManagerError("RECOVERY_REQUIRED", "Operation journal changed unexpectedly.")
