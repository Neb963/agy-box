#!/usr/bin/python3
"""Fixed, unprivileged workspace and conversation metadata listing."""
import json
import os
import stat
import sys

LIMIT = 2048
FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

def mount(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
        for line in stream:
            if line.startswith("mnt_id:"):
                return int(line.split()[1])
    raise ValueError("mount identity unavailable")

def listing(area, path):
    if area not in ("workspace", "brain", "conversations", "handoffs"):
        raise ValueError("invalid area")
    base, prefix = {
        "workspace": ("/workspace", ()),
        "brain": ("/home/agy", (".gemini", "antigravity-cli", "brain")),
        "conversations": ("/home/agy", (".gemini", "antigravity-cli", "conversations")),
        "handoffs": ("/home/agy", (".agy-box", "handoffs")),
    }[area]
    parts = path.split("/") if path else []
    if (area != "workspace" and parts) or any(p in ("", ".", "..") or "\0" in p for p in parts):
        raise ValueError("invalid path")
    fd = os.open(base, FLAGS)
    try:
        device, mnt = os.fstat(fd).st_dev, mount(fd)
        for part in (*prefix, *parts):
            try:
                child = os.open(part, FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if area != "workspace":
                    return []
                raise
            if os.fstat(child).st_dev != device or mount(child) != mnt:
                os.close(child)
                raise ValueError("mount crossing")
            os.close(fd)
            fd = child
        rows = []
        with os.scandir(fd) as items:
            for item in items:
                if len(rows) >= LIMIT:
                    raise ValueError("too many entries")
                child = os.open(item.name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                try:
                    info = os.fstat(child)
                    if info.st_dev != device or mount(child) != mnt:
                        kind = "blocked"
                    elif stat.S_ISDIR(info.st_mode):
                        kind = "directory"
                    elif stat.S_ISREG(info.st_mode):
                        kind = "file"
                    elif stat.S_ISLNK(info.st_mode):
                        kind = "symlink"
                    else:
                        kind = "blocked"
                    rows.append({"name": item.name, "kind": kind, "size": info.st_size})
                finally:
                    os.close(child)
        return sorted(rows, key=lambda x: x["name"])
    finally:
        os.close(fd)

if __name__ == "__main__":
    try:
        if os.geteuid() != 1000 or len(sys.argv) != 3:
            raise ValueError("invalid invocation")
        result = {"entries": listing(*sys.argv[1:])}
        encoded = json.dumps(result, ensure_ascii=True, separators=(",", ":"))
        if len(encoded) > 768 * 1024:
            raise ValueError("too many entries")
        print(encoded)
    except (OSError, ValueError):
        print('{"error":"LIST_UNAVAILABLE"}')
