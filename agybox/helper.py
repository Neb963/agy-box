"""Fixed privileged dispatch. Installed launcher owns authorization/lifetime lock."""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import sys

from .errors import ManagerError
from .locking import trusted_parent
from .model import box_id
from .runtime import inspect_managed
from .state import SCHEMA_VERSION, State

ROOT = Path("/var/lib/agy-box")


def parse(argv: list[str]) -> tuple[str, str | None]:
    if len(argv) == 1 and argv[0] in ("status", "list", "overview", "submit", "operations", "catalog", "catalog-refresh", "disk-space", "import-device", "github-status", "distribute-github", "reconcile", "browse", "startup", "doctor", "backups"):
        return argv[0], None
    if len(argv) == 2 and argv[0] in ("box-status", "operation-status", "cancel", "recover", "conversations", "history", "agy-version"):
        return argv[0], box_id(argv[1])
    raise ManagerError("INVALID_ARGUMENT", "Use status, list, or box-status <box UUID>.")


def dispatch(state: State, command: str, value: str | None) -> dict:
    from . import supervisor
    if command in ("submit", "distribute-github", "import-device"):
        from .startup import require_ready
        require_ready(state)
    if command == "backups" and value is None:
        from .backups import catalog
        return catalog(state)
    if command == "doctor" and value is None:
        from .diagnostics import doctor
        return doctor(ROOT, state)
    if command == "browse" and value is None:
        from .browser import files
        raw = sys.stdin.buffer.read(16385)
        try:
            request = json.loads(raw)
            if len(raw) > 16384 or type(request) is not dict or set(request) != {"box", "path"}:
                raise ValueError()
        except (ValueError, TypeError, UnicodeError):
            raise ManagerError("INVALID_ARGUMENT", "Invalid workspace listing request.") from None
        return files(ROOT, state, request["box"], request["path"])
    if command == "conversations" and value is not None:
        from .browser import conversations
        return conversations(ROOT, state, value)
    if command == "agy-version" and value is not None:
        from .agy_install import observe_version
        from .locking import box_locks
        with box_locks(ROOT / "locks", [value]):
            state.require_box_idle(value)
            return observe_version(state, state.get_box(value))
    if command == "history" and value is not None:
        from .fileops import history
        return history(ROOT, state, value)
    if command == "submit" and value is None:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ManagerError("INVALID_ARGUMENT", "Worker request exceeds input bound.")
        try:
            request = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ManagerError("INVALID_ARGUMENT", "Invalid worker JSON.") from None
        return {"operation": supervisor.submit_guarded(ROOT, state, request)}
    if command == "github-status" and value is None:
        from .credentials import public_status
        return public_status(state)
    if command == "distribute-github" and value is None:
        from .credentials import submit_pending
        raw = sys.stdin.buffer.read(4097)
        if len(raw) > 4096:
            raise ManagerError("INVALID_ARGUMENT", "Distribution policy exceeds input bound.")
        try:
            policy = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ManagerError("INVALID_ARGUMENT", "Invalid distribution policy.") from None
        return submit_pending(ROOT, state, policy)
    if command == "startup" and value is None:
        from .startup import run
        return run(ROOT, state)
    if command == "reconcile" and value is None:
        return supervisor.reconcile(ROOT, state)
    if command == "operation-status" and value is not None:
        return supervisor.status(state, value)
    if command == "cancel" and value is not None:
        return supervisor.cancel(state, value)
    if command == "recover" and value is not None:
        return supervisor.recover(ROOT, state, value)
    if command == "operations" and value is None:
        rows = state.connection.execute(
            "SELECT o.id FROM operations o JOIN operation_payloads p ON o.id=p.operation_id "
            "WHERE json_type(p.payload_json,'$.worker_request')='object' "
            "ORDER BY o.status IN ('intent','active','recovery_required') DESC,o.created_utc DESC LIMIT 100")
        return {"operations": [supervisor.status(state, row[0]) for row in rows]}
    if command == "disk-space" and value is None:
        from .diagnostics import storage_status
        return storage_status(ROOT)
    if command in ("catalog", "catalog-refresh") and value is None:
        from .relay import catalog_status
        result = catalog_status(ROOT, refresh=command == "catalog-refresh")
        return {"catalog": asdict(result.catalog), "stale": result.stale, "fetched_at": result.fetched_at}
    if command == "import-device" and value is None:
        from .locking import admission_lock
        from .wireguard_config import import_device
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ManagerError("INVALID_ARGUMENT", "Device configuration exceeds input bound.")
        with admission_lock(ROOT / "locks"):
            import_device(ROOT, raw)
        return {"imported": True}
    if command == "status" and value is None:
        return {"schema_version": SCHEMA_VERSION, "pending_operations": state.pending_count()}
    if command == "list" and value is None:
        return {"boxes": [asdict(box) for box in state.boxes()]}
    if command == "overview" and value is None:
        return {"boxes": [_box_view(state, box) for box in state.boxes()]}
    if command == "box-status" and value is not None:
        return _box_view(state, state.get_box(value))
    raise ManagerError("INVALID_ARGUMENT", "Unsupported helper operation.")


def _box_view(state: State, box) -> dict:
    from .network_lifecycle import offline_record
    from .agy_install import cached_version
    row = state.connection.execute("SELECT observed_utc,relay,status,observed_exit,observed_hostname FROM network_observations WHERE box_id=?", (box.id,)).fetchone()
    busy = state.connection.execute("SELECT o.status FROM operation_boxes b JOIN operations o ON o.id=b.operation_id WHERE b.box_id=? AND o.status IN ('intent','active','recovery_required') ORDER BY o.status='recovery_required' DESC LIMIT 1", (box.id,)).fetchone()
    try:
        runtime = inspect_managed(box)
        error = None
    except ManagerError as failure:
        runtime, error = "unknown", failure.code
    return {"box": asdict(box), "docker_state": runtime, "error": error, "busy": bool(busy),
            "operation_state": busy[0] if busy else None,
            "offline": offline_record(state, box), "observation": dict(row) if row else None,
            "agy_version": cached_version(state, box)}


def _terminal_entry(args, *, native=None):
    from .terminal import attach, parameters
    from .diagnostics import scope, emit
    import time
    value = parameters(args)[0]
    trusted_parent(ROOT.parent)
    started = time.monotonic()
    with scope(ROOT, boxes=(value,)):
        try:
            with State.open(ROOT) as state:
                from .startup import require_ready
                require_ready(state)
                return attach(ROOT, state, args, native=native)
        except ManagerError as error:
            emit("helper", "terminal-launch", "failed", started=started, code=error.code)
            raise


def main(argv: list[str]) -> int:
    try:
        if argv and argv[0] == "resume":
            from .browser import conversation_id
            if len(argv) != 4:
                raise ManagerError("INVALID_ARGUMENT", "Resume requires box, conversation ID and workspace.")
            return _terminal_entry([argv[1], "agy", argv[3], "normal"], native=conversation_id(argv[2]))
        if argv and argv[0] == "terminal":
            return _terminal_entry(argv[1:])
        command, value = parse(argv)
        trusted_parent(ROOT.parent)
        import time
        from .diagnostics import scope, emit, warning
        with scope(ROOT) as log:
            started = time.monotonic()
            try:
                with State.open(ROOT) as state:
                    result = dispatch(state, command, value)
                if command == "submit":
                    log["operation"] = result.get("operation")
                if command in ("box-status", "agy-version", "conversations", "history"):
                    log["boxes"] = (value,)
                if command not in ("overview", "operations", "status", "box-status", "operation-status", "browse", "conversations", "history", "github-status", "doctor"):
                    emit("helper", "command", "success", started=started)
            except ManagerError as error:
                emit("helper", "command", "failed", started=started, code=error.code)
                raise
            if warning():
                result["logging_warning"] = True
        encoded = json.dumps({"ok": True, "result": result}, ensure_ascii=True)
        if len(encoded) > 1024 * 1024:
            raise ManagerError("OUTPUT_LIMIT", "Result exceeds the helper response limit.")
        print(encoded)
        return 0
    except ManagerError as error:
        print(json.dumps({"ok": False, "code": error.code, "message": error.message}), file=sys.stderr)
        return 1
    except OSError:
        print(json.dumps({"ok": False, "code": "HOST_ERROR",
                          "message": "Managed host operation failed; check diagnostics."}), file=sys.stderr)
        return 1
