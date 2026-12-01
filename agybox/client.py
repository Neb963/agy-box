"""Unprivileged fixed helper transport. Never runs a shell or forwards environment."""
from __future__ import annotations
import json
import subprocess
import threading
import queue

from .errors import ManagerError

HELPER = ("/usr/bin/sudo", "-n", "/opt/agy-box/helper")


def call(*args: str, data: bytes | dict | None = None, timeout: int = 120) -> dict:
    raw = json.dumps(data, ensure_ascii=True).encode("ascii") if type(data) is dict else data
    try:
        process = subprocess.run([*HELPER, *args], input=raw if raw is not None else b"",
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 timeout=timeout, check=False, cwd="/",
                                 env={"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8",
                                      "LC_ALL": "C.UTF-8"})
    except (OSError, subprocess.TimeoutExpired):
        raise ManagerError("HELPER_UNAVAILABLE", "Helper unavailable or timed out; check Operations before retrying.") from None
    try:
        stream = process.stdout if process.returncode == 0 else process.stderr
        if len(stream) > 1024 * 1024:
            raise ValueError()
        response = json.loads(stream)
        if process.returncode == 0 and response["ok"] is True and type(response["result"]) is dict:
            return response["result"]
        if process.returncode and response["ok"] is False:
            code, message = response["code"], response["message"]
            if type(code) is str and type(message) is str and len(code) <= 80 and len(message) <= 8192:
                raise ManagerError(code, message)
        raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise ManagerError("HELPER_RESPONSE", "Helper response unavailable; check installation or Operations.") from None


class Queue:
    """Small daemon-thread queue; detached systemd workers outlive the window."""
    def __init__(self, deliver, workers: int = 4):
        self.deliver = deliver
        self.jobs = queue.Queue(32)
        self.closed = False
        for _ in range(workers):
            threading.Thread(target=self._worker, daemon=True).start()

    def submit(self, fn, callback):
        if self.closed:
            return
        try:
            self.jobs.put_nowait((fn, callback))
        except queue.Full:
            self.deliver(callback, None, ManagerError("CLIENT_BUSY", "Too many pending requests; retry."))

    def _worker(self):
        while True:
            item = self.jobs.get()
            if item is None:
                return
            fn, callback = item
            try:
                result, error = fn(), None
            except ManagerError as failure:
                result, error = None, failure
            except Exception:
                result, error = None, ManagerError("CLIENT_ERROR", "Request failed; check Operations or diagnostics.")
            if not self.closed:
                self.deliver(callback, result, error)

    def close(self):
        self.closed = True
