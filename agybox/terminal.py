"""Fixed terminal attachment; no arbitrary host command or host cwd."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import time

from .auth import ensure_authentication
from .errors import ManagerError
from .locking import idle_box_lock
from .model import box_id, container_id
from .network_lifecycle import _observe_locked, _resource, _ns, verify_offline
from .netns import _process_identity, verify_current_namespace
from .runtime import DOCKER, SAFE_ENV, _json_inspect, inspect_managed, require_daemon_compatible
from .state import State
from .storage import relative_path

SESSION = re.compile(r"(?:agy|shell|shell-(?:[1-9]|[12][0-9]|3[0-2]))", re.ASCII)


def parameters(args: list[str]) -> tuple[str, str, str, str]:
    if len(args) != 4:
        raise ManagerError("INVALID_ARGUMENT", "Terminal requires box, session, workspace and mode.")
    value, session, workspace, mode = args
    box_id(value)
    if (not SESSION.fullmatch(session) or mode not in ("normal", "offline", "recovery")
            or (mode != "normal" and session == "agy")
            or (mode == "recovery" and session != "shell")):
        raise ManagerError("INVALID_ARGUMENT", "Invalid terminal session or attachment mode.")
    relative_path(workspace, allow_root=True)
    return value, session, workspace, mode


def attach(root: Path, state: State, args: list[str], *, native: str | None = None) -> int:
    value, session, workspace, mode = parameters(args)
    if native is not None:
        from .browser import conversation_id
        session = "agy-" + conversation_id(native)
        if mode != "normal":
            raise ManagerError("INVALID_ARGUMENT", "Native Resume requires a verified normal session.")
    if not os.isatty(0) or not os.isatty(1):
        raise ManagerError("TERMINAL_REQUIRED", "Attach through a real PTY.")
    from .diagnostics import emit
    started = time.monotonic()
    require_daemon_compatible()
    with idle_box_lock(root / "locks", state, value):
        box = state.get_box(value)
        if inspect_managed(box) != "running":
            raise ManagerError("RUNTIME_STATE", "Start the selected box before attaching.")
        if native is not None:
            from .browser import _entries
            brains = {e["name"] for e in _entries(root, box, "brain", ()) if e["kind"] == "directory"}
            databases = {e["name"] for e in _entries(root, box, "conversations", ()) if e["kind"] == "file"}
            if native not in brains or native + ".db" not in databases:
                raise ManagerError("NATIVE_PAIR_MISSING", "The selected native conversation pair is missing; no session opened.")
        if mode == "normal":
            if _observe_locked(root, state, box).status != "Verified":
                raise ManagerError("VPN_NOT_VERIFIED", "Verify the selected relay or explicitly start offline.")
            row = _resource(state, box)
            if row is None:
                raise ManagerError("VPN_NOT_VERIFIED", "Verified tunnel record missing.")
            ns = _ns(row)
            verify_current_namespace(box, ns)
            pid = _json_inspect(box, "{{json .State.Pid}}")
            identity = (_process_identity(box, pid), ns.inode)
        else:
            identity = verify_offline(root, state, box)
        bus = "" if mode == "recovery" else ensure_authentication(root, box)
        # The in-box entry point verifies the init process start time and
        # namespace inode again, so a stop/start between Popen and Docker's
        # exec cannot attach to an unverified new boot.
        command = [DOCKER, "--host", "unix:///var/run/docker.sock", "exec", "-i", "-t",
                   "--user", "1000:1000", "--workdir", "/workspace",
                   "--env", "TERM=xterm-256color", "--env", "COLORTERM=truecolor",
                   "--env", "LANG=C.UTF-8", "--env", "LC_ALL=C.UTF-8",
                   "--env", "DBUS_SESSION_BUS_ADDRESS=" + bus,
                   "--env", "XDG_RUNTIME_DIR=/run/agy-box",
                   container_id(box.container), "/usr/bin/python3", "-I",
                   "/usr/local/lib/agy-box/terminal.py", session, workspace, mode,
                   identity[0], str(identity[1])]
        if inspect_managed(box) != "running":
            raise ManagerError("RUNTIME_CHANGED", "Box stopped before terminal attachment.")
        try:
            process = subprocess.Popen(command, env=SAFE_ENV, cwd="/", close_fds=True)
        except OSError:
            raise ManagerError("TERMINAL_FAILED", "Could not start the box terminal.") from None
    emit("helper", "terminal-launch", "success", started=started)
    # Do not hold the box lock for the session lifetime: stop and transfer
    # must remain available. The stable helper's lifetime lock remains held.
    try:
        try:
            result = process.wait()
        except KeyboardInterrupt:
            result = process.wait()
        emit("helper", "terminal-exit", "success" if result == 0 else "failed",
             started=started, exit_status=result)
        return result
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait()
