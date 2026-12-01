"""Private bounded events and allowlisted local support snapshot."""
from __future__ import annotations
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import stat
import time

from .errors import ManagerError
from .locking import private_dir
from .model import box_id
from .state import SCHEMA_VERSION, JOURNAL_VERSION

MAX_BYTES = 10 * 1024**2
KEEP = 5
_CONTEXT = ContextVar("diagnostic_context", default=None)
_COMPONENTS = {"helper", "worker", "docker", "network"}
_EVENTS = {"command", "operation", "subprocess", "terminal-launch", "terminal-exit"}
_OUTCOMES = {"success", "failed", "committed", "rolled_back", "recovery_required"}
_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}", re.ASCII)
_UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", re.ASCII)
_VERSION = re.compile(r"[A-Za-z0-9.+_-]{1,128}", re.ASCII)


@contextmanager
def scope(root, operation=None, boxes=()):
    context = {"root": Path(root), "operation": operation, "boxes": tuple(boxes)[:128], "failed": False}
    token = _CONTEXT.set(context)
    try:
        yield context
    finally:
        _CONTEXT.reset(token)


def _open(directory, name, flags):
    fd = os.open(directory / name, flags | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_gid != os.getegid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise OSError("unsafe log file")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def _locked(root):
    directory = private_dir(root / "logs", create=True)
    fd = _open(directory, "events.lock", os.O_RDWR | os.O_CREAT)
    try:
        deadline = time.monotonic() + .2
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.01)
        yield directory
    finally:
        os.close(fd)


def _append(root, value):
    raw = (json.dumps(value, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")
    if len(raw) > 16384:
        raise OSError("event too large")
    with _locked(root) as directory:
        fd = _open(directory, "events.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        try:
            if os.fstat(fd).st_size + len(raw) > MAX_BYTES:
                os.close(fd)
                fd = -1
                for index in range(KEEP - 1, -1, -1):
                    name = "events.jsonl" if index == 0 else f"events.jsonl.{index}"
                    try:
                        previous = _open(directory, name, os.O_RDONLY)
                    except FileNotFoundError:
                        continue
                    os.close(previous)
                    if index == KEEP - 1:
                        (directory / name).unlink()
                    else:
                        os.replace(directory / name, directory / f"events.jsonl.{index+1}")
                fd = _open(directory, "events.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT)
            if os.write(fd, raw) != len(raw):
                raise OSError("incomplete event")
        finally:
            if fd >= 0:
                os.close(fd)


def emit(component, event, outcome, *, started=None, code=None, exit_status=None):
    """Callers supply only fixed component/event/outcome and stable error codes.

    No arbitrary messages, commands, output, paths, request or journal payloads.
    Logging failure must not turn a successfully committed mutation into failure.
    """
    context = _CONTEXT.get()
    if context is None:
        return
    try:
        if component not in _COMPONENTS or event not in _EVENTS or outcome not in _OUTCOMES:
            raise ValueError()
        operation = box_id(context["operation"]) if context["operation"] else None
        boxes = [box_id(v) for v in context["boxes"]]
        if code is not None and (type(code) is not str or not _CODE.fullmatch(code)):
            code = "INTERNAL_ERROR"
        value = {"utc": datetime.now(timezone.utc).isoformat(),
                 "operation": operation, "boxes": boxes, "component": component,
                 "event": event, "outcome": outcome, "code": code,
                 "elapsed_ms": max(0, int((time.monotonic() - started) * 1000)) if started is not None else None,
                 "exit_status": exit_status if type(exit_status) is int and -255 <= exit_status <= 255 else None}
        _append(context["root"], value)
    except (OSError, ValueError, TypeError, ManagerError):
        context["failed"] = True


def warning():
    context = _CONTEXT.get()
    return bool(context and context["failed"])


def _valid(value):
    keys = {"utc", "operation", "boxes", "component", "event", "outcome", "code", "elapsed_ms", "exit_status"}
    if type(value) is not dict or set(value) != keys:
        return False
    try:
        if value["operation"] is not None:
            box_id(value["operation"])
        if type(value["boxes"]) is not list or len(value["boxes"]) > 128:
            return False
        for identifier in value["boxes"]:
            box_id(identifier)
        return (bool(_UTC.fullmatch(value["utc"]))
                and value["component"] in _COMPONENTS and value["event"] in _EVENTS
                and value["outcome"] in _OUTCOMES
                and (value["code"] is None or bool(_CODE.fullmatch(value["code"])))
                and (value["elapsed_ms"] is None or type(value["elapsed_ms"]) is int and 0 <= value["elapsed_ms"] < 2**63)
                and (value["exit_status"] is None or type(value["exit_status"]) is int and -255 <= value["exit_status"] <= 255))
    except (ManagerError, ValueError, TypeError):
        return False


def recent(root):
    result = []
    try:
        with _locked(root) as directory:
            try:
                fd = _open(directory, "events.jsonl", os.O_RDONLY)
            except FileNotFoundError:
                return [], False
            try:
                size = os.fstat(fd).st_size
                os.lseek(fd, max(0, size - 65536), os.SEEK_SET)
                raw = os.read(fd, 65536)
            finally:
                os.close(fd)
            for line in raw.splitlines()[-128:]:
                try:
                    item = json.loads(line)
                    if _valid(item):
                        result.append(item)
                except (ValueError, UnicodeError):
                    pass
        return result, False
    except (OSError, ManagerError):
        return [], True


def storage_status(root):
    from .runtime import _docker_output
    from .storage import disk_space
    from dataclasses import asdict

    def volume(path):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            value = disk_space(fd)
            return {**asdict(value), "warning": value.warning}
        finally:
            os.close(fd)

    result = {"managed": None, "docker": None}
    try:
        result["managed"] = volume(root)
    except OSError:
        pass
    try:
        path = json.loads(_docker_output(["info", "--format", "{{json .DockerRootDir}}"]))
        if type(path) is not str or not Path(path).is_absolute():
            raise ValueError()
        result["docker"] = volume(path)
    except (ManagerError, OSError, ValueError, TypeError):
        pass
    return result


def doctor(root, state):
    """No journal payloads, environment variables, raw inspect or command output."""
    from .runtime import _docker_output, inspect_managed, verify_config, verify_mount_contexts
    from .resolver import _mount_label
    from .agy_install import cached_version
    from .netns import Namespace, IP, verify_current_namespace
    from .locking import box_locks
    from .startup import installed_image
    from .model import OPERATION_KINDS
    report = {"schema": SCHEMA_VERSION, "journal": JOURNAL_VERSION,
              "release": "unpackaged", "kernel": platform.release(),
              "python": platform.python_version(), "platform": {},
              "docker": "Unavailable", "image": None, "boxes": [], "pending": []}
    if re.fullmatch(r"[0-9a-f]{40}", Path(__file__).resolve().parents[1].name):
        report["release"] = Path(__file__).resolve().parents[1].name
    try:
        release = platform.freedesktop_os_release()
        report["platform"] = {key: release[key] for key in ("ID", "VERSION_ID")
                              if _VERSION.fullmatch(release.get(key, ""))}
    except OSError:
        pass
    try:
        report["selinux_enforcing"] = Path("/sys/fs/selinux/enforce").read_text().strip() == "1"
    except OSError:
        report["selinux_enforcing"] = None
    report["cgroup_v2"] = Path("/sys/fs/cgroup/cgroup.controllers").is_file()
    report["storage"] = storage_status(root)
    try:
        version = _docker_output(["version", "--format", "{{.Server.Version}}"]).decode("ascii").strip()
        report["docker"] = version if _VERSION.fullmatch(version) else "Unrecognized"
        report["image"] = installed_image()
    except (ManagerError, UnicodeError):
        pass
    for row in state.connection.execute("SELECT id,kind,status,journal_version FROM operations WHERE status IN ('intent','active','recovery_required') ORDER BY created_utc LIMIT 128"):
        if row["kind"] in OPERATION_KINDS:
            report["pending"].append({"id": box_id(row["id"]), "kind": row["kind"],
                                      "status": row["status"], "journal_version": row["journal_version"]})
    for box in state.boxes()[:128]:
        item = {"id": box.id, "container": box.container, "relay": box.relay,
                "memory_mib": box.memory_mib, "cpus": box.cpus, "pids_limit": box.pids_limit,
                "mtu": box.mtu, "runtime": "Unknown", "configuration_verified": False, "network": None}
        try:
            with box_locks(root / "locks", [box.id]):
                item["runtime"] = inspect_managed(box)
                if box.container is not None:
                    verify_config(root, box)
                    item["configuration_verified"] = True
                    verify_mount_contexts(root, box, running=item["runtime"] == "running")
                    mount_label = _mount_label(box)
                    item["private_mount_label"] = mount_label or None
                    item["process_context_verified"] = bool(mount_label and item["runtime"] == "running")
                item["agy_last_observed_version"] = cached_version(state, box)
                ns = state.connection.execute("SELECT operation_id,container,ns_device,ns_inode,phase FROM network_resources WHERE box_id=?", (box.id,)).fetchone()
                if ns is not None and ns["phase"] in ("pinned", "configured") and ns["container"] == box.container:
                    handle = Namespace(ns["operation_id"], box.id, box.container, ns["ns_device"], ns["ns_inode"])
                    verify_current_namespace(box, handle)
                    links = json.loads(handle.run([IP, "-j", "link", "show"]))
                    routes = json.loads(handle.run([IP, "-j", "route", "show"]))
                    item["network"] = {"phase": ns["phase"], "interfaces": len(links),
                                       "routes": len(routes), "expected_tunnel": any(l.get("ifname") == handle.interface for l in links),
                                       "default_routes": sum(r.get("dst") == "default" for r in routes)}
        except (ManagerError, OSError, ValueError, TypeError, AttributeError) as error:
            item["code"] = error.code if isinstance(error, ManagerError) else "DIAGNOSTIC_UNAVAILABLE"
        report["boxes"].append(item)
    report["events"], report["logging_warning"] = recent(root)
    return report
