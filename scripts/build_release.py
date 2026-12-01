#!/usr/bin/env python3
"""Build a source release from a clean trusted checkout; no local secrets."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]

def build(version, output):
    if not re.fullmatch(r"[0-9a-f]{40}", version):
        raise ValueError("Version must be a full Git commit SHA")
    files = ["install.sh", "install.py", "Dockerfile", ".dockerignore", "README.md",
             "SPEC.md", "docs/host-baseline.md", "docs/native-login-probe.md", "docs/owner-acceptance.md",
             "bin/agy-box", "bin/agy-box-helper", "bin/agy-box-worker",
             "container/auth_session.py", "container/parser.py", "container/listing.py",
             "container/terminal.py", "container/tmux.conf"]
    files += [str(p.relative_to(ROOT)) for p in sorted((ROOT / "agybox").glob("*.py"))]
    with tempfile.TemporaryDirectory(prefix="agybox-release-") as temp:
        base = Path(temp) / ("agy-box-" + version)
        base.mkdir()
        manifest = {}
        for name in files:
            src = ROOT / name
            if not src.is_file() or src.is_symlink():
                raise ValueError("Invalid release source")
            raw = src.read_bytes()
            dst = base / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(raw)
            dst.chmod(0o755 if name == "install.sh" or name.startswith("bin/") else 0o644)
            manifest[name] = hashlib.sha256(raw).hexdigest()
        (base / "release.json").write_text(json.dumps({"version": version, "files": manifest}, indent=2) + "\n")
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(output, "w:gz", format=tarfile.PAX_FORMAT) as archive:
            def fixed(info):
                info.uid = info.gid = 0
                info.uname = info.gname = "root"
                info.mtime = 0
                return info
            archive.add(base, arcname=base.name, filter=fixed)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_name(output.name + ".sha256").write_text(f"{digest}  {output.name}\n")
    print(f"Built {output.name} ({output.stat().st_size} bytes) for {version}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("version")
    parser.add_argument("output")
    args = parser.parse_args()
    build(args.version, args.output)
