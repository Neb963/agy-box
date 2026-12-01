"""Confined operation-specific parser workers using the existing box image."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat

from .errors import ManagerError
from .locking import private_dir
from .model import box_id, container_id, new_id
from .privatefile import fsync_dir
from .state import State
from .journal import utc_now
from .runtime import _docker_output, image_id, OPERATION_LABEL
from .storage import GID, UID, private_root, read_fixed_file

WORKER_LABEL = "io.agy-box.parser"
PARSER = "/usr/local/lib/agy-box/parser.py"
MODES = frozenset({"git-repository", "git-workspace", "git-files", "markdown", "native"})


def _work(data: Path, operation: str) -> Path:
    private_dir(data)
    private_dir(data / "transfers")
    return private_dir(data / "transfers" / box_id(operation))


def _owned_area(path: Path) -> Path:
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid) != (UID, GID)
            or stat.S_IMODE(info.st_mode) != 0o700 or ":" in str(path) or "\n" in str(path)):
        raise ManagerError("PARSER_PATH", "Parser input or scratch directory is not confined.")
    return path


def create_input(data: Path, operation: str) -> Path:
    work = _work(data, operation)
    path = work / "input"
    path.mkdir(mode=0o700)
    os.chown(path, UID, GID, follow_symlinks=False)
    fsync_dir(work)
    return _owned_area(path)


def create_scratch(data: Path, operation: str) -> Path:
    work = _work(data, operation)
    path = work / "scratch"
    path.mkdir(mode=0o700)
    os.chown(path, UID, GID, follow_symlinks=False)
    fsync_dir(work)
    return _owned_area(path)


def _workers(operation: str) -> list[str]:
    operation = box_id(operation)
    result = _docker_output(["ps", "--all", "--quiet", "--no-trunc",
                             "--filter", "label=" + WORKER_LABEL + "=true",
                             "--filter", "label=" + OPERATION_LABEL + "=" + operation])
    try:
        values = [container_id(line) for line in result.decode("ascii").splitlines() if line]
    except (UnicodeError, ManagerError):
        raise ManagerError("PARSER_UNCERTAIN", "Cannot verify operation parser identities.") from None
    for value in values:
        try:
            raw = _docker_output(["inspect", "--type=container", "--format",
                                  "{{json .Id}}\n{{json .Config.Labels}}", value])
            observed, labels = (json.loads(line) for line in raw.splitlines())
        except (ValueError, TypeError, ManagerError):
            raise ManagerError("PARSER_UNCERTAIN", "Cannot verify operation parser ownership.") from None
        if (observed != value or type(labels) is not dict or labels.get(WORKER_LABEL) != "true"
                or labels.get(OPERATION_LABEL) != operation):
            raise ManagerError("PARSER_UNCERTAIN", "Refusing to remove an unverified parser container.")
    return values


def _boot_id() -> str:
    from .network_lifecycle import _boot_id as current
    return current()


def _payload(state: State, operation: str) -> dict:
    row = state.connection.execute("SELECT payload_json FROM operation_payloads WHERE operation_id=?",
                                   (box_id(operation),)).fetchone()
    if row is None:
        raise ManagerError("PARSER_UNCERTAIN", "Parser operation journal missing.")
    try:
        result = json.loads(row[0])
        if type(result) is not dict:
            raise ValueError()
        return result
    except (TypeError, ValueError):
        raise ManagerError("PARSER_UNCERTAIN", "Invalid parser operation journal.") from None


def _marker_value(state: State, operation: str) -> dict | None:
    record = _payload(state, operation).get("parser_launch")
    if record is None:
        return None
    try:
        if set(record) != {"boot", "container"} or type(record["boot"]) is not str:
            raise ValueError()
        if record["container"] is not None:
            container_id(record["container"])
        return record
    except (TypeError, ValueError, ManagerError):
        raise ManagerError("PARSER_UNCERTAIN", "Invalid parser launch journal.") from None


def _set_payload(state: State, operation: str, payload: dict) -> None:
    state.connection.execute("UPDATE operation_payloads SET payload_json=? WHERE operation_id=?",
                             (json.dumps(payload, ensure_ascii=True, separators=(",", ":")), operation))
    state.connection.execute("UPDATE operations SET updated_utc=? WHERE id=?", (utc_now(), operation))


def _write_marker(state: State, operation: str, container: str | None, *, replace: bool) -> None:
    with state.transaction():
        record = _marker_value(state, operation)
        if (record is not None) != replace:
            raise ManagerError("PARSER_UNCERTAIN", "Parser launch journal changed.")
        payload = _payload(state, operation)
        payload["parser_launch"] = {"boot": _boot_id(), "container": container}
        _set_payload(state, operation, payload)


def cleanup(state: State, operation: str) -> None:
    # Called only while the owning worker holds its locks, or after its
    # verified death. A Docker create may outlive the client process.
    record = _marker_value(state, operation)
    values = _workers(operation)
    if len(values) > 1:
        raise ManagerError("PARSER_UNCERTAIN", "Multiple parsers for one launch intent; preserve them.")
    if record is not None:
        expected = record["container"]
        if expected is None and not values and record["boot"] == _boot_id():
            raise ManagerError("PARSER_UNCERTAIN", "Parser create submission remains ambiguous in this boot.")
        if expected is not None and values and values != [expected]:
            raise ManagerError("PARSER_UNCERTAIN", "Parser identity differs from its durable launch record.")
        if expected is not None and not values:
            found = _docker_output(["ps", "--all", "--quiet", "--no-trunc", "--filter", "id=" + expected])
            if found.strip():
                raise ManagerError("PARSER_UNCERTAIN", "Recorded parser exists without verified labels.")
    for value in values:
        _docker_output(["rm", "--force", value], timeout=30)
    if _workers(operation):
        raise ManagerError("PARSER_UNCERTAIN", "An operation parser still exists; recovery required.")
    if record is not None:
        with state.transaction():
            payload = _payload(state, operation)
            if payload.get("parser_launch") != record:
                raise ManagerError("PARSER_UNCERTAIN", "Parser launch journal changed during cleanup.")
            del payload["parser_launch"]
            _set_payload(state, operation, payload)


def run(data: Path, state: State, operation: str, image: str, mode: str, *,
        limit: int = 256 * 1024**2, source_version: str | None = None) -> dict:
    """Caller has durable operation/request intent and affected locks.

    Inputs and outputs are only the fixed operation directories. Any launch
    uncertainty is resolved by verifying and removing exact operation labels.
    """
    if mode not in MODES or type(limit) is not int or not 1 <= limit <= 4 * 1024**3:
        raise ManagerError("INVALID_ARGUMENT", "Unsupported parser request.")
    work = _work(data, operation)
    source, scratch = _owned_area(work / "input"), _owned_area(work / "scratch")
    if _marker_value(state, operation) is not None or _workers(operation):
        raise ManagerError("PARSER_UNCERTAIN", "Previous parser intent remains; reconcile before retry.")
    argv = ["create", "--name", "agy-box-parser-" + new_id(), "--label", WORKER_LABEL + "=true",
            "--label", OPERATION_LABEL + "=" + box_id(operation), "--network", "none",
            "--user", "1000:1000", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--init", "--ipc", "private",
            "--cgroupns", "private", "--restart", "no", "--memory", str(512 * 1024**2),
            "--memory-swap", str(512 * 1024**2), "--pids-limit", "64", "--cpus", "1",
            "--log-driver", "none", "--no-healthcheck",
            "--volume", f"{source}:/input:ro,Z", "--volume", f"{scratch}:/scratch:rw,Z",
            "--entrypoint", "/usr/bin/python3", image_id(image), "-I", PARSER, mode, str(limit)]
    if source_version is not None:
        from .agy_install import normalized_version
        if mode != "markdown" or normalized_version(source_version) is None:
            raise ManagerError("INVALID_ARGUMENT", "Invalid parser version metadata.")
        argv.append(source_version)
    _write_marker(state, operation, None, replace=False)
    try:
        value = container_id(_docker_output(argv).decode("ascii").strip())
        if _workers(operation) != [value]:
            raise ManagerError("PARSER_UNCERTAIN", "Parser launch identity differs from its intent.")
        _write_marker(state, operation, value, replace=True)
        try:
            _docker_output(["start", "--attach", value], timeout=180)
        except ManagerError:
            raise ManagerError("PARSER_FAILED", "Confined parser failed or timed out; no destination was committed.") from None
    finally:
        # Even a timed-out Docker create may have created a daemon-side object.
        cleanup(state, operation)
    with private_root(work) as root:
        raw = read_fixed_file(root, ("scratch", "result.json"), limit=65536, uid=UID)
    try:
        result = json.loads(raw)
        if type(result) is not dict or type(result.get("ok")) is not bool:
            raise ValueError()
    except (ValueError, TypeError):
        raise ManagerError("PARSER_FAILED", "Invalid confined parser result.") from None
    if not result["ok"]:
        # Do not trust arbitrary messages produced by a parser or expose
        # untrusted repository/transcript contents in errors or diagnostics.
        code = result.get("code")
        messages = {
            "GIT_LAYOUT": "Unsupported or external Git metadata, worktree or alternate.",
            "NATIVE_INVALID": "Conversation database or brain snapshot is invalid or incomplete.",
            "MARKDOWN_INVALID": "Selected conversation context cannot be exported safely.",
            "INPUT_LIMIT": "Selected parser input exceeds its explicit size limit.",
        }
        if code not in messages:
            code = "PARSER_FAILED"
        raise ManagerError(code, messages.get(code, "Confined parser could not validate selected data."))
    return result
