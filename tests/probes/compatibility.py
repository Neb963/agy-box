#!/usr/bin/env python3
"""Synthetic P0 only: real headless Secret Service and sudo/Docker/tmux PTYs."""
from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pty
import secrets
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import uuid

DOCKER = ["/usr/bin/sudo", "-n", "/usr/bin/docker"]
CAPS = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "SETGID", "SETUID", "KILL", "SETFCAP")


def run(argv, *, data=None, timeout=30, capture=True):
    return subprocess.run(argv, input=data, stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None, timeout=timeout, check=True)


def keyring_files():
    root = Path.home() / ".local/share/keyrings"
    if not root.exists():
        return {}
    result = {}
    for path in sorted(root.iterdir()):
        assert path.is_file() and not path.is_symlink(), "Unexpected keyring entry"
        result[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def stop(process):
    if process is None:
        return
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def session(mode):
    import dbus  # System package inside the test image, not a host dependency.
    assert os.environ.get("AGY_BOX_P0") == "1", "Run only inside the P0 fixture"
    os.umask(0o077)
    payload = json.loads(sys.stdin.buffer.read(4096))
    unlock, value = payload["unlock"].encode(), payload["value"].encode()
    before = keyring_files()
    if mode == "missing":
        assert before and not unlock, "Missing-secret fixture invalid"
        # Reject before calling the native command; an empty password is not recovery.
        assert keyring_files() == before, "Missing-secret rejection changed data"
        print("Missing unlock secret rejected before native initialization")
        return
    assert len(unlock) == 64 and all(c in b"0123456789abcdef" for c in unlock), "Invalid synthetic unlock secret"
    assert bool(before) == (mode != "create"), "Unexpected initial keyring state"
    bus_process = keyring_process = None
    with tempfile.TemporaryDirectory(prefix="agy-p0-bus-") as runtime:
        address = "unix:path=" + runtime + "/bus"
        env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
               "XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": address}
        try:
            bus_process = subprocess.Popen(["/usr/bin/dbus-daemon", "--session", "--nofork", "--address=" + address],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
            deadline = time.monotonic() + 10
            while not Path(runtime, "bus").exists():
                assert time.monotonic() < deadline and bus_process.poll() is None, "Private bus failed to start"
                time.sleep(0.05)
            bus = dbus.bus.BusConnection(address)
            keyring_process = subprocess.Popen(["/usr/bin/gnome-keyring-daemon", "--foreground", "--components=secrets", "--unlock"],
                                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL, env=env)
            keyring_process.stdin.write(unlock)
            keyring_process.stdin.close()
            while not bus.name_has_owner("org.freedesktop.secrets"):
                assert time.monotonic() < deadline and keyring_process.poll() is None, "Secret Service failed to start"
                time.sleep(0.05)
            service = dbus.Interface(bus.get_object("org.freedesktop.secrets", "/org/freedesktop/secrets"),
                                     "org.freedesktop.Secret.Service")
            alias = str(service.ReadAlias("default", timeout=5))
            assert alias != "/", "Default collection missing"
            props = dbus.Interface(bus.get_object("org.freedesktop.secrets", alias), "org.freedesktop.DBus.Properties")
            locked = bool(props.Get("org.freedesktop.Secret.Collection", "Locked", timeout=5))
            if mode == "wrong":
                assert locked, "Wrong unlock secret was accepted"
            else:
                assert not locked, "Default collection remained locked"
                if mode == "create":
                    subprocess.run(["/usr/bin/secret-tool", "store", "--label=agy-box-P0", "agy-box-p0", "canary"],
                                   input=value, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, check=True)
                # Separate processes model two attachments to the same private bus.
                for _ in range(2):
                    result = subprocess.run(["/usr/bin/secret-tool", "lookup", "agy-box-p0", "canary"],
                                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, check=True)
                    assert result.stdout.rstrip(b"\n") == value, "Stored synthetic value mismatch"
                for path in (Path.home() / ".local/share/keyrings").iterdir():
                    assert value not in path.read_bytes() and unlock not in path.read_bytes(), "Plaintext synthetic secret on disk"
                assert keyring_files(), "Persistent keyring missing"
            bus.close()
        finally:
            stop(keyring_process)
            stop(bus_process)
    if mode == "wrong":
        assert keyring_files() == before, "Rejected unlock changed existing keyring"
    print("Keyring " + mode + ": passed (private bus, no display, no prompt)")


def peer():
    assert os.environ.get("AGY_BOX_P0") == "1", "Run only inside the P0 fixture"
    def resized(signum=None, frame=None):
        size = os.get_terminal_size()
        print(f"[size:{size.lines}:{size.columns}]", flush=True)
    signal.signal(signal.SIGINT, lambda *args: print("[sigint]", flush=True))
    signal.signal(signal.SIGWINCH, resized)
    print("[ready]", flush=True)
    count = 0
    for line in sys.stdin:
        command = line.rstrip("\n")
        if command == "exit":
            break
        if command == "ping":
            count += 1
            print(f"[pong:{count}]", flush=True)
        elif command.startswith("echo "):
            print("[echo:" + command[5:] + "]", flush=True)
        elif command == "size":
            resized()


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
        deadline = time.monotonic() + 15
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


def terminal_probe(box):
    prefix = DOCKER + ["exec", "-it", "--user", "agy", "-e", "TERM=xterm-256color", box,
                      "/usr/bin/tmux", "-f", "/opt/probes/tmux.conf", "-L", "agy-p0"]
    terminal = Terminal(prefix + ["new-session", "-A", "-s", "p0", "/usr/bin/python3 -u /opt/probes/compatibility.py peer"])
    try:
        terminal.expect(b"[ready]")
        terminal.send("echo snowman=\u2603\n".encode())
        terminal.expect("[echo:snowman=\u2603]".encode())
        terminal.buffer = b""
        terminal.resize(37, 111)
        terminal.expect(b"[size:37:111]")
        terminal.send(b"\x03")
        terminal.expect(b"[sigint]")
        terminal.send(b"ping\n")
        terminal.expect(b"[pong:1]")
        # tmux's default assume-paste-time bypasses bindings for rapid input.
        # Model two keystrokes, not a pasted Ctrl-B+d byte string. Observe the
        # prefix key table before sending d; keep production-like tmux defaults.
        time.sleep(0.05)
        terminal.send(b"\x02")
        for _ in range(50):
            table = run(DOCKER + ["exec", box, "tmux", "-L", "agy-p0", "list-clients",
                                 "-F", "#{client_key_table}"], timeout=5).stdout.strip()
            if table == b"prefix":
                break
            time.sleep(0.02)
        else:
            raise AssertionError("tmux did not recognize the keyboard prefix")
        terminal.send(b"d")
        print("PTY prefix recognized; detach requested", flush=True)
        terminal.finish()
    except Exception:
        # This PTY runs only the fixed synthetic peer, never a provider login.
        print("Synthetic PTY tail: " + repr(terminal.buffer[-1024:]), flush=True)
        for command in (["list-clients", "-F", "#{client_pid}:#{client_key_table}:#{client_flags}"],
                        ["display-message", "-p", "-t", "p0", "attached=#{session_attached}"],
                        ["show-options", "-g", "prefix"]):
            result = subprocess.run(DOCKER + ["exec", box, "tmux", "-L", "agy-p0"] + command,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
            print("Synthetic tmux " + command[0] + ": " + repr(result.stdout[:512]), flush=True)
        raise
    finally:
        terminal.close()
    run(DOCKER + ["exec", box, "tmux", "-L", "agy-p0", "has-session", "-t", "p0"])
    terminal = Terminal(prefix + ["attach-session", "-t", "p0"])
    try:
        terminal.expect(b"[pong:1]")
        terminal.send(b"ping\n")
        terminal.expect(b"[pong:2]")
        terminal.send(b"exit\n")
        print("PTY reattached process exit requested", flush=True)
        terminal.finish()
    finally:
        terminal.close()
    print("PTY passed: sudo/Docker/tmux, Unicode, resize, Ctrl-C, detach/reattach", flush=True)


def ci():
    assert (os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_OS") == "Linux"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"), "CI-only probe"
    tag = "agy-p0-" + uuid.uuid4().hex[:12]
    boxes = []
    try:
        # Keep successful build chatter out of the compatibility evidence log.
        try:
            # Use the disposable runner network only for signed package retrieval during build.
            run(DOCKER + ["build", "--network=host", "--tag", tag, "tests/probes"], timeout=600)
        except subprocess.CalledProcessError as exc:
            print((exc.stdout + exc.stderr)[-32768:].decode(errors="replace"), file=sys.stderr)
            raise
        print("Source commit: " + os.environ.get("GITHUB_SHA", "unknown"), flush=True)
        run(DOCKER + ["image", "inspect", tag, "--format", "{{.Id}}"], capture=False)
        keys, values = [secrets.token_hex(32) for _ in range(2)], [secrets.token_hex(32) for _ in range(2)]
        for index in range(2):
            box = tag + "-" + str(index)
            args = ["run", "-d", "--name", box, "--label", "agy-box.p0=" + tag, "--init", "--network", "none",
                    "--cap-drop", "ALL", "--memory", "256m", "--memory-swap", "256m", "--cpus", "1", "--pids-limit", "64",
                    "--tmpfs", "/tmp:rw,nosuid,nodev,size=32m,mode=1777"]
            for cap in CAPS:
                args.extend(["--cap-add", cap])
            boxes.append(box)
            run(DOCKER + args + [tag])
        run(DOCKER + ["exec", boxes[0], "dpkg-query", "-W", "dbus", "gnome-keyring", "libsecret-tools", "sudo", "tmux", "gh", "python3"], capture=False)
        assert run(DOCKER + ["exec", boxes[0], "sudo", "-n", "id", "-u"]).stdout.strip() == b"0", "Container sudo failed"
        assert b"--insecure-storage" in run(DOCKER + ["exec", boxes[0], "gh", "auth", "login", "--help"]).stdout
        def probe(index, mode, key=None):
            payload = json.dumps({"unlock": keys[index] if key is None else key, "value": values[index]}).encode()
            result = subprocess.run(DOCKER + ["exec", "-i", "--user", "agy", boxes[index], "python3", "-u",
                                             "/opt/probes/compatibility.py", mode],
                                    input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            assert all(secret.encode() not in result.stdout + result.stderr for secret in keys + values), "Secret in probe output"
            print(result.stdout.decode(), end="", flush=True)
            if result.returncode:
                print(result.stderr.decode(), end="", file=sys.stderr, flush=True)
                raise AssertionError("Keyring " + mode + " failed")
        for index in range(2):
            probe(index, "create")
        run(DOCKER + ["stop", "--time", "5", boxes[0]])
        run(DOCKER + ["start", boxes[0]])
        probe(0, "read")
        probe(0, "wrong", keys[1])
        probe(0, "missing", "")
        probe(0, "read")
        probe(1, "read")
        terminal_probe(boxes[0])
        print("P0 synthetic compatibility passed; native provider login and production lifecycle remain unverified.", flush=True)
    finally:
        for box in boxes:
            subprocess.run(DOCKER + ["rm", "-f", box], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        subprocess.run(DOCKER + ["image", "rm", tag], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)


if __name__ == "__main__":
    try:
        mode = sys.argv[1] if len(sys.argv) == 2 else ""
        if mode == "ci":
            ci()
        elif mode == "peer":
            peer()
        elif mode in {"create", "read", "wrong", "missing"}:
            session(mode)
        else:
            raise ValueError("Expected ci, peer, create, read, wrong or missing")
    except Exception as exc:
        detail = str(exc) if isinstance(exc, (AssertionError, ValueError)) else type(exc).__name__
        print("P0 compatibility failed: " + detail, file=sys.stderr)
        raise SystemExit(1)
