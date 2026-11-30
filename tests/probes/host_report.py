#!/usr/bin/env python3
"""Read-only G1 evidence; does not approve a host or change its configuration."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import re
import subprocess
import sys


ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


def read_small(path: str, limit: int = 1048576) -> str | None:
    try:
        with open(path, encoding="utf-8") as stream:
            value = stream.read(limit + 1)
        return value if len(value) <= limit else None
    except (OSError, UnicodeError):
        return None


def command(argv: list[str]) -> str | None:
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=ENV, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or len(result.stdout) > 4096:
        return None
    return result.stdout.decode("utf-8", errors="replace").strip()


def storage_evidence(raw: str) -> dict:
    if not raw.startswith("/") or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise ValueError("Storage path must be absolute and contain no control characters.")
    if ".." in Path(raw).parts:
        raise ValueError("Storage path must not contain '..' components.")
    requested = Path(raw)
    current = requested
    while True:
        try:
            current.lstat()
            break
        except FileNotFoundError:
            if current == current.parent:
                raise ValueError("Cannot find an existing storage ancestor.")
            current = current.parent
        except OSError as exc:
            raise ValueError("Cannot inspect storage path; check access permissions.") from exc
    try:
        resolved = current.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Storage ancestor cannot be resolved; check symlinks and permissions.") from exc
    if not resolved.is_dir():
        raise ValueError("Storage path or its nearest existing ancestor must be a directory.")
    fs = command(["findmnt", "--noheadings", "--output", "FSTYPE", "--target", str(resolved)])
    if fs is not None and not re.fullmatch(r"[A-Za-z0-9_.+-]+", fs):
        fs = None
    return {"requested_path": str(requested), "existing_ancestor": str(current),
            "resolved_ancestor": str(resolved), "requested_path_exists": current == requested,
            "filesystem": fs or "unknown", "rename_domain_verified": False,
            "note": "Ancestor evidence only when the path does not exist; future mounts can change the filesystem."}


def mac_evidence() -> dict:
    mode = command(["getenforce"])
    if mode not in {"Enforcing", "Permissive", "Disabled"}:
        enforce = read_small("/sys/fs/selinux/enforce", 32)
        mode = {"1": "Enforcing", "0": "Permissive"}.get((enforce or "").strip(), "unknown-or-not-visible")
    enabled = read_small("/sys/module/apparmor/parameters/enabled", 32)
    profiles = read_small("/sys/kernel/security/apparmor/profiles")
    counts = None
    if profiles is not None:
        counts = {"enforce": 0, "complain": 0, "other": 0}
        for line in profiles.splitlines():
            key = "enforce" if line.endswith(" (enforce)") else "complain" if line.endswith(" (complain)") else "other"
            counts[key] += 1
    return {"selinux": mode,
            "apparmor_enabled": {"Y": True, "N": False}.get((enabled or "").strip()),
            "apparmor_profile_modes": counts,
            "note": "Unknown or hidden state is not evidence that protection is disabled."}


def report(storage: str) -> dict:
    try:
        release = platform.freedesktop_os_release()
        release = {key: release[key] for key in ("ID", "VERSION_ID", "PRETTY_NAME") if key in release}
    except OSError:
        release = {"status": "unknown"}
    return {"probe": "agy-box-g1-read-only-v1", "utc": datetime.now(timezone.utc).isoformat(),
            "owner_must_confirm_this_is_target_host": True, "g1_resolved": False,
            "os_release": release, "kernel": platform.release(), "architecture": platform.machine(),
            "mandatory_access_control": mac_evidence(), "storage": storage_evidence(storage),
            "cgroup_v2_visible": Path("/sys/fs/cgroup/cgroup.controllers").is_file(),
            "limits": "No installation, sudo, Docker connection, network request, mount, label change, or rename test is performed."}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--storage-path", default="/var/lib/agy-box", help="Planned managed storage root (default: /var/lib/agy-box)")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Run this probe on the intended Linux host, not a different workstation.")
    try:
        value = report(args.storage_path)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(value, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
