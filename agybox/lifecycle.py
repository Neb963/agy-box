"""Durable initial box creation, exact-candidate recovery and explicit Retry."""
from __future__ import annotations

from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import stat
from typing import Callable

from .auth import create_unlock_secret, read_unlock_secret, secret_path
from .errors import ManagerError
from .journal import record_intent, transition, utc_now
from .locking import admission_lock, box_locks, private_dir
from .model import Box, box_id, container_id, new_id
from .privatefile import fsync_dir
from .resolver import label_resolver, replace_resolver, resolver_path, verify_resolver
from .runtime import (BOX_LABEL, STOPPED, _inventory, _json_inspect, create_container,
                      image_id, inspect_managed, prepare_new_directories,
                      registered_presence, require_daemon_compatible, require_no_mounts, verify_config)
from .state import State, JOURNAL_VERSION
from .storage import private_root


def _boot_id():
    from .network_lifecycle import _boot_id as boot_id
    return boot_id()


def _update(state: State, operation: str, payload: dict) -> None:
    updated = state.connection.execute("UPDATE operation_payloads SET payload_json=? WHERE operation_id=?",
        (json.dumps(payload, ensure_ascii=True, separators=(",", ":")), operation))
    if updated.rowcount != 1:
        raise ManagerError("RECOVERY_REQUIRED", "Create intent disappeared.")
    state.connection.execute("UPDATE operations SET updated_utc=? WHERE id=?", (utc_now(), operation))


def _load(state: State, operation: str):
    row = state.connection.execute(
        "SELECT o.kind,o.status,o.journal_version,p.payload_json FROM operations o "
        "JOIN operation_payloads p ON p.operation_id=o.id WHERE o.id=?", (box_id(operation),)).fetchone()
    if row is None or row["kind"] != "create" or row["journal_version"] != JOURNAL_VERSION:
        raise ManagerError("JOURNAL_INVALID", "Creation journal missing or unsupported.")
    try:
        payload = json.loads(row["payload_json"])
        image_id(payload["image"])
        affected = [r[0] for r in state.connection.execute(
            "SELECT box_id FROM operation_boxes WHERE operation_id=?", (operation,))]
        if len(affected) != 1:
            raise ValueError()
        current = state.get_box(affected[0])
        # Earlier unreleased v1 journal has no durable pre-submission marker;
        # only a positive exact candidate can resolve it without guessing.
        if "creation" not in payload:
            if row["status"] not in ("committed", "failed") and current.container is not None:
                raise ValueError()
            return payload, row["status"], current
        record = payload["creation"]
        old = Box(**record["box"])
        if (record["version"] != 1 or old.id != current.id or old.container is not None
                or record["phase"] not in ("preparing", "docker-pending", "committed", "failed")
                or type(record["boot"]) is not str):
            raise ValueError()
        if record["phase"] == "committed":
            expected = replace(old, container=container_id(record["container"]))
            if row["status"] != "committed" or current.container != expected.container:
                raise ValueError()
        elif current != old or record["container"] is not None:
            raise ValueError()
        if record["phase"] == "failed" and row["status"] != "failed":
            raise ValueError()
    except (KeyError, TypeError, ValueError, ManagerError):
        raise ManagerError("JOURNAL_INVALID", "Malformed or changed create intent; preserve data.") from None
    return payload, row["status"], current


def _verify_candidate(root: Path, box: Box, operation: str, image: str) -> None:
    if inspect_managed(box, operation_id=operation) not in STOPPED:
        raise ManagerError("RECOVERY_REQUIRED", "Creation candidate is not verifiably stopped.")
    if _json_inspect(box, "{{json .Image}}") != image:
        raise ManagerError("RECOVERY_REQUIRED", "Creation candidate uses an unexpected image.")
    read_unlock_secret(root, box.id)
    # This is the exact operation-labeled stopped container. Resolver is a
    # validated manager-owned file; finishing its label is safe and idempotent.
    label_resolver(root, box)
    verify_config(root, box)


def _publish(root: Path, state: State, operation: str, payload: dict, box: Box, candidate: Box) -> None:
    with admission_lock(root / "locks"), state.transaction():
        updated = state.connection.execute("UPDATE boxes SET container=? WHERE id=? AND container IS NULL",
                                           (candidate.container, box.id))
        if updated.rowcount != 1:
            raise ManagerError("RECOVERY_REQUIRED", "Box registration changed during creation.")
        record = payload.get("creation")
        if record is not None:
            record["phase"] = "committed"
            record["container"] = candidate.container
        _update(state, operation, payload)
        transition(state, operation, "committed")


def recover_creation(root: Path, state: State, operation: str) -> str:
    """Called only after the supervising worker is gone and under the box lock."""
    payload, status, box = _load(state, operation)
    if status in ("committed", "failed"):
        return status
    record = payload.get("creation")
    try:
        labelled = _inventory("label=" + BOX_LABEL + "=" + box.id)
        if len(labelled) > 1:
            raise ManagerError("RECOVERY_REQUIRED", "Multiple creation candidates; preserve them.")
        if labelled:
            if record is not None and record["phase"] != "docker-pending":
                raise ManagerError("RECOVERY_REQUIRED", "Candidate exists before its durable create submission.")
            candidate = replace(box, container=container_id(next(iter(labelled))))
            _verify_candidate(root, candidate, operation, payload["image"])
            if registered_presence(candidate) not in STOPPED:
                raise ManagerError("RECOVERY_REQUIRED", "Candidate inventory changed before publication.")
            _publish(root, state, operation, payload, box, candidate)
            return "committed"
        # No daemon request was submitted before a durable preparing phase.
        # After a new boot, an old daemon request cannot still be executing.
        # Otherwise absence in a single inventory is not quiescence evidence.
        if record is None or (record["phase"] != "preparing" and record["boot"] == _boot_id()):
            raise ManagerError("RECOVERY_REQUIRED", "Creation request may still be pending in Docker; preserve private data and retry recovery.")
        with state.transaction():
            record["phase"] = "failed"
            _update(state, operation, payload)
            transition(state, operation, "failed")
        return "failed"
    except (ManagerError, OSError):
        with state.transaction():
            transition(state, operation, "recovery_required")
        raise


def _prepare_retry(root: Path, box: Box) -> None:
    """Complete only missing manager-created paths; never overwrite old data."""
    parent = private_dir(root / "boxes", create=True)
    directory = parent / box.id
    try:
        directory.mkdir(mode=0o700)
        fsync_dir(parent)
    except FileExistsError:
        pass
    private_dir(directory)
    require_no_mounts(directory)
    with private_root(directory) as base:
        if set(os.listdir(base.fd)) - {"home", "workspace", "resolver.conf"}:
            raise ManagerError("RECOVERY_REQUIRED", "Unexpected private parent entries; preserve them.")
        for area in ("home", "workspace"):
            if base.identity_at((area,)) is None:
                os.mkdir(area, mode=0o700, dir_fd=base.fd)
                os.chown(area, 1000, 1000, dir_fd=base.fd, follow_symlinks=False)
            with base.directory((area,)) as fd:
                info = os.fstat(fd)
                if (info.st_uid, info.st_gid) != (1000, 1000):
                    raise ManagerError("RECOVERY_REQUIRED", "Existing private mount ownership is unexpected.")
                os.fsync(fd)
        if base.identity_at(("resolver.conf",)) is None:
            replace_resolver(root, box, ("127.0.0.1",), initial=True)
        else:
            verify_resolver(resolver_path(root, box))
        os.fsync(base.fd)
        private_dir(root / "secrets", create=True)
        try:
            secret_path(root, box.id).lstat()
        except FileNotFoundError:
            # A retry may generate a missing secret only for an empty home.
            # Never pair existing keyring/user data with a regenerated secret.
            with base.directory(("home",)) as home:
                if os.listdir(home):
                    raise ManagerError("AUTH_SECRET_MISSING", "Existing private home has no unlock secret; preserve it.")
            create_unlock_secret(root, box.id)
        else:
            read_unlock_secret(root, box.id)
    fsync_dir(root)


def _create(root: Path, state: State, box: Box, image: str, *, retry: bool,
            boundary: Callable[[str], None]) -> Box:
    image_id(image)
    operation = new_id()
    payload = {"image": image, "creation": {"version": 1, "box": asdict(box),
               "phase": "preparing", "boot": _boot_id(), "container": None}}
    with admission_lock(root / "locks"), state.transaction():
        state.require_box_idle(box.id)
        if not retry:
            state.connection.execute(
                "INSERT INTO boxes VALUES (?, ?, ?, ?, ?, ?, NULL, 0, ?)",
                (box.id, box.name, box.relay, box.memory_mib, box.cpus, box.pids_limit, box.mtu))
        elif state.get_box(box.id) != box or box.container is not None:
            raise ManagerError("BOX_STATE", "Retry is available only for an unprovisioned box.")
        record_intent(state, "create", [box.id], payload, operation_id=operation)
        transition(state, operation, "active")
    boundary("create-intent")
    try:
        if retry:
            _prepare_retry(root, box)
        else:
            prepare_new_directories(root, box)
            create_unlock_secret(root, box.id)
        boundary("create-private-prepared")
        # Before invoking Docker, durably distinguish an unsubmitted create
        # from one that may outlive its client after a crash or timeout.
        with state.transaction():
            cancelled = state.connection.execute(
                "SELECT MAX(cancel_requested) FROM operations WHERE id IN (?,?)",
                (operation, state.parent_operation)).fetchone()[0]
            if not cancelled:
                payload["creation"]["phase"] = "docker-pending"
                _update(state, operation, payload)
        if cancelled:
            recover_creation(root, state, operation)
            raise ManagerError("CANCELLED", "Creation cancelled before Docker submission.")
        boundary("create-docker-pending")
        candidate = create_container(root, box, operation, image)
        _verify_candidate(root, candidate, operation, image)
        if registered_presence(candidate) not in STOPPED:
            raise ManagerError("RECOVERY_REQUIRED", "New runtime inventory is not settled.")
        boundary("create-candidate-verified")
        _publish(root, state, operation, payload, box, candidate)
        boundary("create-durable-commit")
        return candidate
    except Exception:
        # Incomplete private data is never deleted; explicit recovery
        # decides whether Retry is safe or Docker remains uncertain.
        row = state.connection.execute("SELECT status FROM operations WHERE id=?", (operation,)).fetchone()
        if row[0] not in ("committed", "failed"):
            with state.transaction():
                transition(state, operation, "recovery_required")
        raise


def provision_box(root: Path, state: State, name: str, relay: str, image: str,
                  *, cpus: int, memory_mib: int = 2048, mtu: int = 1280, identifier: str | None = None,
                  boundary: Callable[[str], None] = lambda _: None) -> Box:
    require_daemon_compatible()
    box = Box(new_id() if identifier is None else box_id(identifier), name, relay, memory_mib=memory_mib, cpus=cpus, mtu=mtu)
    with box_locks(root / "locks", [box.id]):
        if registered_presence(box) != "absent":
            raise ManagerError("RECOVERY_REQUIRED", "Unexpected existing box runtime.")
        return _create(root, state, box, image, retry=False, boundary=boundary)


def retry_provision(root: Path, state: State, value: str, image: str) -> Box:
    require_daemon_compatible()
    with box_locks(root / "locks", [value]):
        box = state.get_box(value)
        state.require_box_idle(box.id)
        if box.container is not None or registered_presence(box) != "absent":
            raise ManagerError("BOX_STATE", "Retry requires an unprovisioned box with no candidate.")
        failed = state.connection.execute(
            "SELECT 1 FROM operations o JOIN operation_boxes b ON b.operation_id=o.id "
            "WHERE b.box_id=? AND o.kind='create' AND o.status='failed'", (box.id,)).fetchone()
        if failed is None:
            raise ManagerError("RECOVERY_REQUIRED", "Recover the previous creation before Retry.")
        return _create(root, state, box, image, retry=True, boundary=lambda _: None)
