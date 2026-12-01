"""Runs as agy, inside the selected container only."""
import os
from pathlib import Path
import re
import subprocess
import sys

RUNTIME = "/run/agy-box"


def main():
    if os.geteuid() != 1000 or len(sys.argv) != 6:
        raise ValueError("Invalid terminal invocation")
    session, workspace, mode, started, inode = sys.argv[1:]
    if (not re.fullmatch(r"(?:agy(?:-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?|shell|shell-(?:[1-9]|[12][0-9]|3[0-2]))", session)
            or mode not in ("normal", "offline", "recovery")
            or (session.startswith("agy") and mode != "normal")
            or (mode == "recovery" and session != "shell")):
        raise ValueError("Invalid session")
    if (Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19] != started
            or str(os.stat("/proc/self/ns/net").st_ino) != inode):
        raise ValueError("Container restarted; reattach explicitly")
    parts = workspace.split("/") if workspace else []
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("Invalid workspace")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open("/workspace", flags)
    try:
        for part in parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        os.fchdir(fd)
    finally:
        os.close(fd)
    socket = RUNTIME + ("/recovery-tmux.sock" if mode == "recovery" else "/tmux.sock")
    # No host-controlled path or format string enters tmux. The cwd is
    # inherited from the opened directory, and the command is fixed.
    base = ["/usr/bin/tmux", "-S", socket, "-f", "/etc/agy-box/tmux.conf"]
    for key in ("set-clipboard", "allow-passthrough"):
        subprocess.run([*base, "set-option", "-g", key, "off"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=False, timeout=5)
    if session.startswith("agy-"):
        # Canonical UUID validated above; no arbitrary shell text.
        command = "/bin/bash -lc 'exec agy --conversation " + session[4:] + "'"
    else:
        command = "/bin/bash -lc 'exec agy'" if session == "agy" else "/bin/bash -l"
    os.execv(base[0], [*base, "new-session", "-A", "-s", session, command])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired) as error:
        print("Cannot attach: check the selected workspace or restart state.", file=sys.stderr)
        raise SystemExit(1)
