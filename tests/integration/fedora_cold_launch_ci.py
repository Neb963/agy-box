"""Launch the actual installed desktop entry as the disposable Fedora owner."""
import json
import os
from pathlib import Path
import pwd
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time

BASE = Path("/opt/agy-box")
DESKTOP = Path("/usr/share/applications/io.agybox.Manager.desktop")
HELPER = ("/usr/bin/sudo", "-n", str(BASE / "helper"))


def run(*args, data=None, timeout=10):
    return subprocess.run(args, input=data, capture_output=True, text=True, timeout=timeout)


def installed_pid(window):
    result = run("/usr/bin/xdotool", "getwindowpid", window)
    if result.returncode or not result.stdout.strip().isdigit():
        return None
    pid = int(result.stdout.strip())
    path = Path(f"/proc/{pid}")
    try:
        if path.stat().st_uid == os.getuid() and os.fsencode(BASE / "agy-box") in (path / "cmdline").read_bytes().split(b"\0"):
            return pid
    except FileNotFoundError:
        pass
    return None


def windows():
    result = run("/usr/bin/xdotool", "search", "--onlyvisible", "--name", "^agy-box$")
    return result.stdout.split() if result.returncode == 0 else []


def main():
    assert socket.gethostname() == "agybox-fedora-ci"
    assert os.geteuid() == pwd.getpwnam("fedora").pw_uid != 0
    assert sys.flags.isolated and sys.dont_write_bytecode
    assert os.environ.get("DISPLAY") and os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    assert "gi.repository.Gtk" not in sys.modules
    assert not windows(), "Fresh display already has an agy-box window"
    pid = None
    window = None
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="agy-ci-cold-") as runtime, tempfile.TemporaryFile() as output:
        os.environ["XDG_RUNTIME_DIR"] = runtime
        os.environ["GDK_BACKEND"] = "x11"
        os.environ.pop("WAYLAND_DISPLAY", None)
        try:
            # Real Desktop Entry execution, no runpy, preloaded toolkit,
            # substitute helper, test switch, or startup call in the parent.
            result = subprocess.run(["/usr/bin/gio", "launch", str(DESKTOP)],
                                    stdout=output, stderr=output, timeout=30)
            assert result.returncode == 0, f"Desktop entry dispatch exited {result.returncode}"
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                for candidate in windows():
                    observed = installed_pid(candidate)
                    if observed is not None:
                        window, pid = candidate, observed
                        break
                if pid is not None:
                    break
                time.sleep(1)
            assert pid is not None, "No mapped window from the actual installed executable"
            print(f"Cold desktop checkpoint: mapped window; elapsed_ms={int((time.monotonic()-started)*1000)}", flush=True)
            # The root fixture independently observes the exact boot-bound
            # SQLite readiness value. No contending helper polls during startup.
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                assert installed_pid(window) == pid and window in windows(), "Desktop process exited"
                if select.select([sys.stdin], [], [], 1)[0]:
                    assert sys.stdin.readline() == "ready\n", "Missing durable startup evidence"
                    break
            else:
                raise AssertionError("Fresh desktop never completed startup")
            result = run(*HELPER, "overview", timeout=30)
            assert result.returncode == 0 and json.loads(result.stdout)["result"]["boxes"] == []
            assert installed_pid(window) == pid and window in windows()
            print("PASS: actual cold installed desktop entry mapped a window and completed empty-state startup", flush=True)
        except BaseException:
            output.seek(0, os.SEEK_END)
            output.seek(max(0, output.tell() - 4096))
            print("Synthetic cold desktop output:", repr(output.read()), flush=True)
            raise
        finally:
            # The later interactive fixture tests normal close. Here stop only
            # the exact synthetic child whose mapped window we identified.
            if pid is not None and installed_pid(window) == pid:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                deadline = time.monotonic() + 15
                while installed_pid(window) == pid and time.monotonic() < deadline:
                    time.sleep(.1)


if __name__ == "__main__":
    main()
