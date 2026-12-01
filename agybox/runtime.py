"""Docker identity resolution; no public arbitrary command interface."""
from __future__ import annotations

import json
import os
import selectors
import subprocess
import time

from .errors import ManagerError
from .model import Box, container_id

DOCKER = "/usr/bin/docker"
SAFE_ENV = {"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
            "HOME": "/", "DOCKER_HOST": "unix:///var/run/docker.sock"}
MANAGED_LABEL = "io.agy-box.managed"
BOX_LABEL = "io.agy-box.box-id"
_LIMIT = 1024 * 1024


def _inspect_output(value: str) -> bytes:
    """Capture bounded output of the fixed inspect operation. Do not log it."""
    args = [DOCKER, "--host", "unix:///var/run/docker.sock", "inspect", "--type=container",
            "--format", "{{json .Id}}\n{{json .Config.Labels}}\n{{json .State.Status}}",
            container_id(value)]
    try:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, cwd="/", env=SAFE_ENV,
                                   close_fds=True, start_new_session=True)
    except OSError:
        raise ManagerError("RUNTIME_UNAVAILABLE", "Docker is unavailable; check the daemon.") from None
    try:
        deadline = time.monotonic() + 30
        data = bytearray()
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise ManagerError("RUNTIME_TIMEOUT", "Docker inspection timed out; reconcile before retry.")
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > _LIMIT:
                    raise ManagerError("RUNTIME_OUTPUT_LIMIT", "Docker inspection exceeded the output limit.")
        try:
            code = process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise ManagerError("RUNTIME_TIMEOUT", "Docker inspection timed out; reconcile before retry.") from None
        if code:
            raise ManagerError("RUNTIME_INSPECT_FAILED", "Registered container could not be inspected; reconcile.")
        return bytes(data)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.stdout is not None:
            process.stdout.close()


def inspect_managed(box: Box) -> str:
    if box.container is None:
        return "unprovisioned"
    raw = _inspect_output(box.container)
    try:
        observed, labels, status = (json.loads(line) for line in raw.splitlines())
    except (ValueError, UnicodeError):
        raise ManagerError("RUNTIME_INVALID", "Docker returned invalid identity metadata.") from None
    if (observed != box.container or type(labels) is not dict
            or labels.get(MANAGED_LABEL) != "true" or labels.get(BOX_LABEL) != box.id):
        raise ManagerError("UNMANAGED_RESOURCE", "Registered container identity or labels do not match.")
    if status not in ("created", "running", "paused", "restarting", "removing", "exited", "dead"):
        raise ManagerError("RUNTIME_INVALID", "Docker returned an unknown runtime state.")
    return status
