"""Bounded synthetic terminal test driver; never records real owner input."""
import errno
import fcntl
import os
import pty
import select
import signal
import struct
import termios
import time


class Terminal:
    def __init__(self, argv):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.execve(argv[0], argv, {"PATH": "/usr/bin:/bin", "TERM": "xterm-256color", "LANG": "C.UTF-8"})
            except OSError:
                os.write(2, b"Synthetic PTY exec failed\n")
                os._exit(127)
        self.buffer = b""
        self.eof = False
        self.exitcode = None
        self.resize(24, 80)

    def resize(self, rows, columns):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def send(self, value):
        self.buffer = b""
        os.write(self.fd, value)

    def input_flags(self):
        try:
            flags = termios.tcgetattr(self.fd)[3]
        except (OSError, termios.error):
            return None
        return {"echo": bool(flags & termios.ECHO), "canonical": bool(flags & termios.ICANON),
                "signals": bool(flags & termios.ISIG)}

    def input_ready(self):
        flags = self.input_flags()
        return flags == {"echo": False, "canonical": False, "signals": False}

    def pump(self, timeout=0.1):
        """Drain bounded output even before the terminal client attaches."""
        if self.eof:
            time.sleep(timeout)
            return False
        if not select.select([self.fd], [], [], timeout)[0]:
            return False
        try:
            chunk = os.read(self.fd, 8192)
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            chunk = b""
        if not chunk:
            self.eof = True
            return False
        self.buffer = (self.buffer + chunk)[-65536:]
        return True

    def poll(self):
        if self.pid is not None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.pid = None
                self.exitcode = os.waitstatus_to_exitcode(status)
        return self.exitcode

    def drain_tail(self):
        # After exit, collect queued output without waiting indefinitely for
        # descendants that might still hold a slave PTY descriptor.
        deadline = time.monotonic() + 0.25
        while time.monotonic() < deadline and self.pump(0):
            pass

    def require_running(self, description):
        code = self.poll()
        if self.eof and code is None:
            deadline = time.monotonic() + 0.25
            while code is None and time.monotonic() < deadline:
                time.sleep(0.01)
                code = self.poll()
        if code is not None:
            self.drain_tail()
            raise AssertionError(f"PTY chain exited before {description}: exit={code}")
        if self.eof:
            raise AssertionError(f"PTY closed before {description}; chain has not exited")

    def wait_until(self, predicate, *, description, timeout, interval=1.0):
        """Poll real readiness while draining the PTY; predicate gets remaining seconds."""
        if timeout <= 0 or interval <= 0:
            raise ValueError("Positive terminal wait bounds required")
        deadline = time.monotonic() + timeout
        next_probe = time.monotonic()
        while True:
            self.pump(0)
            self.require_running(description)
            now = time.monotonic()
            if now >= deadline:
                raise AssertionError("PTY wait timed out: " + description)
            if now >= next_probe:
                ready = predicate(deadline - now)
                now = time.monotonic()
                if ready and now < deadline:
                    self.pump(0)
                    self.require_running(description)
                    return
                next_probe = now + interval
            self.pump(max(0, min(0.1, deadline - now, next_probe - now)))

    def expect(self, value, timeout=60):
        deadline = time.monotonic() + timeout
        while value not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError("PTY marker timed out: " + repr(value))
            self.pump(min(0.1, remaining))
            if value in self.buffer:
                return
            if self.poll() is not None or self.eof:
                self.drain_tail()
                if value in self.buffer:
                    return
                self.require_running("expected marker " + repr(value))

    def finish(self, timeout=60):
        deadline = time.monotonic() + timeout
        while self.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError("PTY chain did not exit")
            self.pump(min(0.1, remaining))
        self.drain_tail()
        assert self.exitcode == 0, f"PTY chain exited unsuccessfully: exit={self.exitcode}"

    def close(self):
        if self.poll() is None:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                # The child may not have established its session yet.
                try:
                    os.kill(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            _, status = os.waitpid(self.pid, 0)
            self.pid = None
            self.exitcode = os.waitstatus_to_exitcode(status)
        os.close(self.fd)
