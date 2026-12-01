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
            os.execve(argv[0], argv, {"PATH": "/usr/bin:/bin", "TERM": "xterm-256color", "LANG": "C.UTF-8"})
        self.buffer = b""
        self.resize(24, 80)

    def resize(self, rows, columns):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def send(self, value):
        self.buffer = b""
        os.write(self.fd, value)

    def expect(self, value):
        deadline = time.monotonic() + 25
        while value not in self.buffer:
            assert time.monotonic() < deadline, "PTY marker timed out: " + repr(value)
            if select.select([self.fd], [], [], 0.1)[0]:
                try:
                    chunk = os.read(self.fd, 8192)
                except OSError as exc:
                    if exc.errno == errno.EIO:
                        raise AssertionError("PTY closed before expected marker") from exc
                    raise
                assert chunk, "PTY EOF before expected marker"
                self.buffer = (self.buffer + chunk)[-65536:]

    def finish(self):
        deadline = time.monotonic() + 10
        while True:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.pid = None
                assert os.waitstatus_to_exitcode(status) == 0, "PTY chain exited unsuccessfully"
                break
            assert time.monotonic() < deadline, "PTY chain did not exit"
            # sudo's PTY relay must drain its output before it can reap/exit.
            # Waiting without reading can deadlock even after tmux detaches.
            if select.select([self.fd], [], [], 0.05)[0]:
                try:
                    chunk = os.read(self.fd, 8192)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    chunk = b""
                self.buffer = (self.buffer + chunk)[-65536:]

    def close(self):
        if self.pid is not None:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(self.pid, 0)
            self.pid = None
        os.close(self.fd)

