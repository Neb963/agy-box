"""Create intent and private data provisioning. No public mutation dispatch yet."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .auth import create_unlock_secret
from .errors import ManagerError
from .locking import admission_lock, box_locks
from .model import Box, new_id
from .runtime import create_container, prepare_new_directories, require_daemon_compatible
from .state import State, JOURNAL_VERSION


def provision_box(root: Path, state: State, name: str, relay: str, image: str,
                  *, cpus: int, memory_mib: int = 2048) -> Box:
    """Called by future worker only, after relay/image validation.
    
    On any uncertain result retain journal intent and private paths. P5
    recovery will reconcile operation-labeled resources; never delete by name.
    """
    require_daemon_compatible()
    box = Box(new_id(), name, relay, memory_mib=memory_mib, cpus=cpus)
    operation = new_id()
    now = datetime.now(timezone.utc).isoformat()
    with box_locks(root / "locks", [box.id]):
        with admission_lock(root / "locks"), state.transaction():
            state.require_box_idle(box.id)
            state.connection.execute(
                "INSERT INTO boxes VALUES (?, ?, ?, ?, ?, ?, NULL, 0, ?)",
                (box.id, box.name, box.relay, box.memory_mib, box.cpus, box.pids_limit, box.mtu))
            state.connection.execute(
                "INSERT INTO operations VALUES (?, 'create', ?, 'intent', ?, ?, 0)",
                (operation, JOURNAL_VERSION, now, now))
            state.connection.execute("INSERT INTO operation_boxes VALUES (?, ?)", (operation, box.id))
        try:
            with state.transaction():
                state.connection.execute("UPDATE operations SET status='active' WHERE id=?", (operation,))
            prepare_new_directories(root, box)
            create_unlock_secret(root, box.id)
            created = create_container(root, box, operation, image)
            with admission_lock(root / "locks"), state.transaction():
                updated = state.connection.execute("UPDATE boxes SET container=? WHERE id=? AND container IS NULL",
                                                   (created.container, box.id))
                if updated.rowcount != 1:
                    raise ManagerError("RECOVERY_REQUIRED", "Box record changed during creation.")
                state.connection.execute("UPDATE operations SET status='committed', updated_utc=? WHERE id=?",
                                         (datetime.now(timezone.utc).isoformat(), operation))
            return created
        except Exception:
            # If this write also fails, the prior nonterminal intent survives.
            with state.transaction():
                state.connection.execute(
                    "UPDATE operations SET status='recovery_required', updated_utc=? WHERE id=? AND status!='committed'",
                    (datetime.now(timezone.utc).isoformat(), operation))
            raise
