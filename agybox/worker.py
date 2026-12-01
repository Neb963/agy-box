"""Fixed root systemd worker entry point; no caller-provided executable."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
import time

from .errors import ManagerError
from .locking import worker_lock_scope
from .model import box_id
from .state import State
from . import supervisor as sup

DATA = Path("/var/lib/agy-box")


def image(state: State) -> str:
    from .runtime import image_id
    row = state.connection.execute("SELECT value FROM settings WHERE key='image'").fetchone()
    if row is None:
        raise ManagerError("IMAGE_MISSING", "The installed box image has not been registered.")
    return image_id(row[0])


def execute(data: Path, state: State, command: str, p: dict) -> dict:
    from . import credentials, lifecycle, network_lifecycle as network
    from .relay import catalog_status
    from .resolver import _mount_label
    if command == "configure-box":
        from .limits import configure
        return configure(data, state, p)
    if command == "purge-backup":
        from .backups import purge
        return purge(data, state, p)
    if command in ("import", "export"):
        from .host_transfer import run
        return run(data, state, state.parent_operation, command, p, image(state))
    if command in ("rename-file", "delete-files", "restore"):
        from .fileops import run
        return run(data, state, state.parent_operation, command, p)
    if command == "transfer":
        from .transfers import run
        return run(data, state, state.parent_operation, p, image(state))
    if command in ("create", "retry-create"):
        if command == "create":
            catalog_status(data).catalog.require_active(p["relay"])
            box = lifecycle.provision_box(data, state, p["name"], p["relay"], image(state),
                                          cpus=p["cpus"], memory_mib=p["memory_mib"], mtu=p["mtu"], identifier=p["box"])
        else:
            catalog_status(data).catalog.require_active(state.get_box(p["box"]).relay)
            box = lifecycle.retry_provision(data, state, p["box"], image(state))
        profile = credentials.current(state)
        if profile:
            outcome = credentials.provision_locked(data, state, box, profile, label=_mount_label(box) or None)
            if outcome != "committed":
                raise ManagerError("CREDENTIAL_PENDING", "Created box retained; credential copy remains pending.")
        return {"box": asdict(state.get_box(box.id))}
    if command == "install-agy":
        from .agy_install import install
        return install(data, state, p["box"])
    if command == "delete":
        from .deletion import delete_box
        return delete_box(data, state, p["box"], confirmed=p["confirmed"])
    if command == "rebuild":
        from .rebuild import rebuild_box
        return rebuild_box(data, state, p["box"], image(state), confirmed=p["confirmed"])
    if command == "start":
        return asdict(network.start_box(data, state, p["box"]))
    if command == "offline-start":
        return network.offline_start(data, state, p["box"])
    if command == "observe":
        return asdict(network.observe_box(data, state, p["box"]))
    if command == "stop":
        return {"operation": network.stop_box(data, state, p["box"])}
    if command == "reconnect":
        return asdict(network.reconnect_box(data, state, p["box"]))
    if command == "switch-relay":
        return asdict(network.switch_relay(data, state, p["box"], p["relay"], confirmed=p["confirmed"]))
    if command in ("capture-github", "provision-github"):
        return credentials.worker_change(data, state, command, p)
    raise ManagerError("INVALID_ARGUMENT", "Unsupported worker command.")


def run(data: Path, state: State, operation: str) -> None:
    row, _, command, boxes, parameters = sup._row(state, operation)
    if row["status"] != "intent":
        raise ManagerError("JOURNAL_INVALID", "Only a new intent can start a worker.")
    with worker_lock_scope(data / "locks", boxes):
        row, _, _, _, _ = sup._row(state, operation)
        if row["status"] != "intent":
            raise ManagerError("JOURNAL_INVALID", "Worker intent changed before execution.")
        state.parent_operation = operation
        try:
            if sup.cancelled(state, operation):
                sup.save_result(state, operation, {"code": "CANCELLED"}, "rolled_back")
                return
            from .journal import transition
            with state.transaction():
                transition(state, operation, "active")
            from .diagnostics import scope, emit, warning
            with scope(data, operation, boxes):
                started = time.monotonic()
                try:
                    result = execute(data, state, command, parameters)
                    if command in ("transfer", "import", "rename-file", "restore", "capture-github", "provision-github"):
                        from .backups import retain_latest
                        warnings = retain_latest(data, state, operation)
                        if warnings:
                            result["retention_warnings"] = warnings
                    if any(child["status"] not in sup.TERMINAL for child in sup.children(state, operation)):
                        raise ManagerError("RECOVERY_REQUIRED", "A child operation remains unresolved.")
                    emit("worker", "operation", "success", started=started)
                    if warning():
                        result["logging_warning"] = True
                    sup.save_result(state, operation, result, "committed")
                except ManagerError as error:
                    unresolved = any(c["status"] not in sup.TERMINAL for c in sup.children(state, operation))
                    outcome = "recovery_required" if unresolved or error.code.endswith("UNCERTAIN") else "failed"
                    emit("worker", "operation", outcome, started=started, code=error.code)
                    result = {"code": error.code}
                    if warning():
                        result["logging_warning"] = True
                    sup.save_result(state, operation, result, outcome)
                except Exception:
                    emit("worker", "operation", "recovery_required", started=started, code="RECOVERY_REQUIRED")
                    sup.save_result(state, operation, {"code": "RECOVERY_REQUIRED", "logging_warning": warning()}, "recovery_required")
                    raise
        finally:
            state.parent_operation = None


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        return 2
    try:
        operation = box_id(argv[0])
        # Admission lock may be momentarily occupied by publication. Retry
        # only acquisition, not an already-started mutation.
        for _ in range(60):
            try:
                with State.open(DATA) as state:
                    run(DATA, state, operation)
                return 0
            except ManagerError as error:
                if error.code != "BOX_BUSY":
                    return 1
                time.sleep(0.25)
        return 1
    except Exception:
        return 1
