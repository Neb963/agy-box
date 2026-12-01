"""Detached owner-UID import/export and host publication recovery."""
from __future__ import annotations
import json
import os
from pathlib import Path
import pwd
import signal
import stat
import subprocess
import sys
import time

from .errors import ManagerError
from .journal import record_intent, transition
from .locking import private_dir
from .model import box_id, new_id
from .owner_io import host_path
from .privatefile import fsync_dir
from .storage import DIR_FLAGS, Identity, private_root, relative_path, normalize_selections, scan_tree
from .staging import copy_stage, verify_stage
from .transaction import Selection, allocate_paths, commit, prepare, recover, transaction_roots
from .transfers import _before_stop, _restore_running, _persist, _snapshot, _slot
from .resolver import _mount_label
from . import supervisor as sup, sandbox

OWNER = Path("/opt/agy-box/owner.uid")


def owner_identity():
    info = OWNER.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
            or info.st_nlink != 1 or info.st_mode & 0o022 or info.st_size > 32):
        raise ManagerError("UNAUTHORIZED", "Installed owner configuration is invalid.")
    value = OWNER.read_text(encoding="ascii")
    if not value.endswith("\n") or not value[:-1].isdigit() or not 0 < int(value) < 2**32 - 1:
        raise ManagerError("UNAUTHORIZED", "Installed owner configuration is invalid.")
    account = pwd.getpwuid(int(value))
    return account.pw_uid, account.pw_gid


def validate(command, p):
    common = {"box", "scope", "host", "confirmed", "leave_stopped"}
    fields = common | ({"target", "replace"} if command == "import" else {"paths"})
    if (type(p) is not dict or set(p) != fields or p["confirmed"] is not True
            or type(p["leave_stopped"]) is not bool):
        raise ManagerError("INVALID_ARGUMENT", "Confirm the selected host file transfer.")
    value = box_id(p["box"])
    host_path(p["host"])
    if command == "import":
        if p["scope"] not in ("files", "markdown") or type(p["replace"]) is not bool:
            raise ManagerError("INVALID_ARGUMENT", "Invalid host import scope.")
        if p["scope"] == "files":
            if ".git" in relative_path(p["target"]):
                raise ManagerError("GIT_LAYOUT", "Select a complete repository, not Git metadata fragments.")
        elif p["target"] != "" or p["replace"]:
            raise ManagerError("INVALID_ARGUMENT", "Markdown import always generates an absent safe handoff name.")
    else:
        if p["scope"] == "markdown":
            from .context import validate_ids
            validate_ids(p["paths"])
        elif p["scope"] == "files":
            if type(p["paths"]) is not list or not 1 <= len(p["paths"]) <= 128:
                raise ManagerError("INVALID_ARGUMENT", "Choose one to 128 workspace paths.")
            if any(".git" in v for v in normalize_selections(p["paths"])):
                raise ManagerError("GIT_LAYOUT", "Select a complete repository, not Git metadata fragments.")
        else:
            raise ManagerError("INVALID_ARGUMENT", "Invalid host export scope.")
    return [value], p


def _io(request, exchange=None, cancel=None):
    uid, gid = owner_identity()
    if cancel is not None and cancel():
        raise ManagerError("CANCELLED", "Host file transfer cancelled before preparation.")
    fd = -1 if exchange is None else os.open(exchange, DIR_FLAGS)
    try:
        # Only fixed installed source and a private operation FD reach this
        # process. Host paths are data on stdin, interpreted after setuid.
        proc = subprocess.Popen([sys.executable, "-I", str(Path(__file__).with_name("owner_io.py")), str(fd)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            user=uid, group=gid, extra_groups=[], pass_fds=() if fd < 0 else (fd,),
            cwd="/", env={"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8", "HOME": "/"}, start_new_session=True)
        raw = json.dumps(request, ensure_ascii=True).encode("ascii")
        try:
            # Wait for the unprivileged copy to settle before cooperative
            # cancellation. A timeout is uncertain, never a normal rollback;
            # systemd must prove all worker children stopped on recovery.
            try:
                output, _ = proc.communicate(raw, timeout=900)
            except subprocess.TimeoutExpired:
                raise ManagerError("OWNER_IO_UNCERTAIN", "Host file operation timed out.") from None
            if proc.returncode or len(output) > 4096:
                raise ManagerError("OWNER_IO_UNCERTAIN", "Host file child did not return a verified result.")
            try:
                result = json.loads(output)
                if result["ok"] is True and type(result["result"]) is dict:
                    return result["result"]
                code = result.get("code")
                if code not in {"HOST_CONFLICT", "OWNER_IO_FAILED", "UNSAFE_PATH", "INPUT_LIMIT",
                                "SOURCE_CHANGED", "STAGE_CHANGED", "STAGE_METADATA", "DISK_SPACE",
                                "COPY_FAILED", "COPY_TIMEOUT", "HOST_EXPORT_UNCERTAIN", "INVALID_ARGUMENT",
                                "UNAUTHORIZED", "STAGE_EXISTS"}:
                    code = "OWNER_IO_FAILED"
                raise ManagerError(code, "Owner-accessible file operation failed; check permissions and choose an absent target.")
            except (ValueError, KeyError, TypeError):
                raise ManagerError("OWNER_IO_UNCERTAIN", "Host file response could not be verified.") from None
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                except ProcessLookupError:
                    proc.wait()
    finally:
        if fd >= 0:
            os.close(fd)


def _exchange(work):
    uid, gid = owner_identity()
    path = work / "exchange"
    path.mkdir(mode=0o700)
    os.chown(path, uid, gid, follow_symlinks=False)
    fsync_dir(work)
    return path


def _seal(path):
    fd = os.open(path, DIR_FLAGS)
    try:
        os.fchown(fd, 0, 0)
        os.fchmod(fd, 0o700)
        os.fsync(fd)
    finally:
        os.close(fd)


def _import(data, state, operation, p, image, box):
    private_dir(data / "transfers", create=True)
    work = data / "transfers" / operation
    work.mkdir(mode=0o700)
    fsync_dir(work.parent)
    exchange = _exchange(work)
    cancel = lambda: sup.cancelled(state, operation)
    result = _io({"mode": "import", "scope": p["scope"], "path": p["host"], "operation": operation},
                 exchange, cancel)
    _seal(exchange)
    sandbox.create_input(data, operation)
    sandbox.create_scratch(data, operation)
    with private_root(work) as root:
        snap = copy_stage(root, ("exchange", "payload"), root, ("input", "target-0000"),
                          expected=result["fingerprint"], cancel=cancel)
    if p["scope"] == "files":
        sandbox.run(data, state, operation, image, "git-files")
        target = ("workspace", *relative_path(p["target"]))
    else:
        if snap.identity.kind != "file":
            raise ManagerError("INVALID_ARGUMENT", "Markdown import must be a regular file.")
        target = ("home", ".agy-box", "handoffs", new_id() + ".md")
    with state.transaction():
        child = record_intent(state, "import", [box.id], {"snapshot": operation})
        transition(state, child, "active")
    try:
        allocate_paths(data, child)
        with private_root(work) as source, transaction_roots(data, box, child) as roots:
            label = _mount_label(box) or None
            copy_stage(source, ("input", "target-0000"), roots[1], ("target-0000",),
                       expected=snap.fingerprint, label=label, cancel=cancel)
            prepare(state, child, box, operation, roots, [Selection(target, snap.fingerprint, p["replace"])], label=label)
            status = commit(state, child, roots)
        return {"status": status, "path": "/".join(target), "operation": child}
    except (ManagerError, OSError):
        row = state.connection.execute("SELECT o.status,p.payload_json FROM operations o JOIN operation_payloads p ON o.id=p.operation_id WHERE o.id=?", (child,)).fetchone()
        if row["status"] not in sup.TERMINAL:
            if "filesystem" in json.loads(row["payload_json"]):
                with transaction_roots(data, box, child, recovery=True) as roots:
                    recover(state, child, roots)
            else:
                with state.transaction():
                    transition(state, child, "rolled_back")
        raise


def _export(data, state, operation, p, image, box):
    manifest = _snapshot(data, state, operation, {"source": box.id, "scope": p["scope"], "paths": p["paths"],
                                                  "destinations": []}, image)
    work = data / "transfers" / operation
    exchange = _exchange(work)
    owner = owner_identity()
    cancel = lambda: sup.cancelled(state, operation)
    # Atomically publish one new directory containing the selected paths.
    with private_root(work) as root:
        payload = exchange / "payload"
        payload.mkdir(mode=0o700)
        os.chown(payload, *owner, follow_symlinks=False)
        for index, item in enumerate(manifest["targets"]):
            parts = tuple(item["path"])
            relative = parts[1:] if p["scope"] == "files" else (parts[-1],)
            for depth in range(1, len(relative)):
                directory = payload.joinpath(*relative[:depth])
                try:
                    directory.mkdir(mode=0o700)
                    os.chown(directory, *owner, follow_symlinks=False)
                except FileExistsError:
                    if directory.is_symlink() or not directory.is_dir():
                        raise ManagerError("UNSAFE_PATH", "Export selections overlap.")
            copy_stage(root, ("ready" if p["scope"] == "markdown" else "input", _slot(index)),
                       root, ("exchange", "payload", *relative), expected=item["fingerprint"], owner=owner, cancel=cancel)
        fp = scan_tree(root, ("exchange", "payload")).fingerprint
        verify_stage(root, ("exchange", "payload"), fp, owner=owner, sync=True)
    request = {"operation": operation, "path": p["host"], "fingerprint": fp}
    prepared = _io(dict(request, mode="prepare"), exchange, cancel)
    _seal(exchange)
    identity = Identity.from_json(prepared["identity"]).to_json()
    if prepared["fingerprint"] != fp:
        raise ManagerError("HOST_EXPORT_UNCERTAIN", "Owner export stage fingerprint differs.")
    record = {"identity": identity, "fingerprint": fp, "phase": "prepared"}
    _persist(state, operation, host_export=record)
    if cancel():
        raise ManagerError("CANCELLED", "Host export cancelled; prepared owner stage retained.")
    record["phase"] = "committing"
    _persist(state, operation, host_export=record)
    result = _io(dict(request, mode="publish", identity=identity))
    if result.get("status") != "committed":
        raise ManagerError("HOST_EXPORT_UNCERTAIN", "Host publication requires reconciliation.")
    record["phase"] = "committed"
    _persist(state, operation, host_export=record)
    return {"status": "committed", "scope": p["scope"], "conversations": manifest.get("conversations", [])}


def recover_export(data, state, operation, payload, p):
    record = payload.get("host_export")
    if not record or record["phase"] == "prepared":
        # Publish is impossible before the durable committing phase.
        return False
    result = _io({"operation": operation, "path": p["host"], "mode": "inspect",
                  "identity": record["identity"], "fingerprint": record["fingerprint"]})
    return result["status"] == "committed"


def run(data, state, operation, command, p, image):
    from .network_lifecycle import _stop_locked
    validate(command, p)
    box = state.get_box(p["box"])
    running = _before_stop(data, state, operation, [box], p)
    try:
        _stop_locked(data, state, box)
        result = _import(data, state, operation, p, image, box) if command == "import" else _export(data, state, operation, p, image, box)
    except (ManagerError, OSError) as error:
        if command == "export":
            _, payload, _, _, _ = sup._row(state, operation)
            if payload.get("host_export", {}).get("phase") in ("committing", "committed"):
                raise ManagerError("HOST_EXPORT_UNCERTAIN", "Host publication interrupted; reconcile under owner UID.") from None
        if isinstance(error, ManagerError) and error.code.endswith("UNCERTAIN"):
            raise
        if running and not p["leave_stopped"]:
            _restore_running(data, state, running)
        raise error
    result["restart"] = [] if p["leave_stopped"] else _restore_running(data, state, running)
    return result
