#!/usr/bin/python3 -I
"""One-shot in-box native D-Bus/Secret Service initialization.

Only native daemons persist. This script never receives provider credentials.
The host passes the per-box unlock secret through private stdin.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time

import dbus

RUNTIME = Path("/run/agy-box")
BUS = RUNTIME / "bus"
MARKER = RUNTIME / "session.json"
ADDRESS = "unix:path=" + str(BUS)
ENV = {"HOME": "/home/agy", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
       "XDG_RUNTIME_DIR": str(RUNTIME), "DBUS_SESSION_BUS_ADDRESS": ADDRESS}


class AuthError(Exception):
    pass


def valid_runtime():
    info = RUNTIME.lstat()
    if (os.geteuid() != 1000 or os.getegid() != 1000 or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 1000 or info.st_gid != 1000
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise AuthError()


def persistent_layout():
    # Do not follow a symlink or interpret persistent credentials ourselves.
    path = Path("/home/agy")
    for name in (".local", "share", "keyrings"):
        path /= name
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(info.st_mode):
            raise AuthError()
    for entry in path.iterdir():
        if not stat.S_ISREG(entry.lstat().st_mode):
            raise AuthError()


def process_start(pid):
    if type(pid) is not int or pid <= 1:
        raise AuthError()
    try:
        # Field 22 is process start time. Split after comm's closing paren.
        fields = Path(f"/proc/{pid}/stat").read_text().rpartition(") ")[2].split()
    except FileNotFoundError:
        return None
    if len(fields) < 20:
        raise AuthError()
    if fields[0] == "Z":
        return None
    return int(fields[19])


def token(process):
    started = process_start(process.pid)
    if started is None:
        raise AuthError()
    return [process.pid, started]


def read_marker():
    try:
        fd = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 1000
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or info.st_size > 1024):
            raise AuthError()
        data = json.loads(stream.read(1025))
    if type(data) is not dict or set(data) != {"version", "bus", "keyring"} or data["version"] != 1:
        raise AuthError()
    for item in (data["bus"], data["keyring"]):
        if (type(item) is not list or len(item) != 2
                or any(type(value) is not int or value <= 0 for value in item) or item[0] <= 1):
            raise AuthError()
    return data


def alive(item):
    return process_start(item[0]) == item[1]


def terminate_known(item):
    """Never signal a PID reused since this boot's recorded service launch."""
    if not alive(item):
        return
    try:
        fd = os.pidfd_open(item[0])
    except ProcessLookupError:
        return
    try:
        if not alive(item):
            return
        try:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        except ProcessLookupError:
            return
        if not select.select([fd], [], [], 3)[0]:
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                return
            if not select.select([fd], [], [], 3)[0]:
                raise AuthError()
    finally:
        os.close(fd)


def bus_listener():
    try:
        info = BUS.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != 1000:
        raise AuthError()
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(0.5)
        try:
            client.connect(str(BUS))
        except (ConnectionRefusedError, FileNotFoundError):
            return False
        return True


def remove_stale_socket():
    if bus_listener():
        raise AuthError()  # unknown active service is not ours to replace
    try:
        BUS.unlink()
    except FileNotFoundError:
        pass


def collection_ready(bus, expected_pid):
    if not bus.name_has_owner("org.freedesktop.secrets"):
        return False
    daemon = dbus.Interface(bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus"),
                            "org.freedesktop.DBus")
    if (int(daemon.GetConnectionUnixUser("org.freedesktop.secrets", timeout=5)) != 1000
            or int(daemon.GetConnectionUnixProcessID("org.freedesktop.secrets", timeout=5)) != expected_pid):
        raise AuthError()
    service = dbus.Interface(bus.get_object("org.freedesktop.secrets", "/org/freedesktop/secrets"),
                             "org.freedesktop.Secret.Service")
    alias = str(service.ReadAlias("default", timeout=5))
    if alias == "/":
        return False
    props = dbus.Interface(bus.get_object("org.freedesktop.secrets", alias), "org.freedesktop.DBus.Properties")
    return not bool(props.Get("org.freedesktop.Secret.Collection", "Locked", timeout=5))


def existing_ready(marker):
    if not marker or not alive(marker["bus"]) or not alive(marker["keyring"]) or not bus_listener():
        return False
    try:
        bus = dbus.bus.BusConnection(ADDRESS)
        try:
            return collection_ready(bus, marker["keyring"][0])
        finally:
            bus.close()
    except dbus.DBusException:
        return False


def stop_child(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def ensure(unlock):
    valid_runtime()
    persistent_layout()
    marker = read_marker()
    if existing_ready(marker):
        return
    if marker:
        terminate_known(marker["keyring"])
        terminate_known(marker["bus"])
        MARKER.unlink()
    remove_stale_socket()
    bus_process = keyring_process = bus = None
    success = False
    try:
        bus_process = subprocess.Popen(
            ["/usr/bin/dbus-daemon", "--session", "--nofork", "--address=" + ADDRESS],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=ENV, cwd="/", close_fds=True, start_new_session=True)
        deadline = time.monotonic() + 8
        while not bus_listener():
            if time.monotonic() >= deadline or bus_process.poll() is not None:
                raise AuthError()
            time.sleep(0.05)
        bus = dbus.bus.BusConnection(ADDRESS)
        keyring_process = subprocess.Popen(
            ["/usr/bin/gnome-keyring-daemon", "--foreground", "--components=secrets", "--unlock"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=ENV, cwd="/", close_fds=True, start_new_session=True)
        keyring_process.stdin.write(unlock)
        keyring_process.stdin.close()
        deadline = time.monotonic() + 8
        while not bus.name_has_owner("org.freedesktop.secrets"):
            if time.monotonic() >= deadline or keyring_process.poll() is not None:
                raise AuthError()
            time.sleep(0.05)
        # Never invent or reset a default collection if native unlock failed.
        if not collection_ready(bus, keyring_process.pid):
            raise AuthError()
        data = {"version": 1, "bus": token(bus_process), "keyring": token(keyring_process)}
        fd = os.open(MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            json.dump(data, stream, separators=(",", ":"))
        success = True
    finally:
        if bus is not None:
            bus.close()
        if not success:
            stop_child(keyring_process)
            stop_child(bus_process)
            remove_stale_socket()


def main():
    os.umask(0o077)
    if sys.argv[1:] != ["ensure"]:
        return 1
    unlock = sys.stdin.buffer.read(65)
    if not re.fullmatch(rb"[0-9a-f]{64}", unlock):
        return 1
    try:
        ensure(unlock)
    except Exception:
        # Native services or untrusted box paths may expose sensitive details.
        # The host receives only this fixed outcome; no raw exception/streams.
        return 1
    print("READY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
