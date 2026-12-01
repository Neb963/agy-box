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

IMAGE_ARCHIVE = "box-image.tar.gz"
IMAGE_LIMIT = 1024 * 1024**2


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def describe_image(image, image_id):
    if (not image.is_file() or image.is_symlink() or not 0 < image.stat().st_size <= IMAGE_LIMIT
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)):
        raise ValueError("Invalid image payload or identity")
    # Docker save by ID is deliberately untagged: loading this archive
    # cannot overwrite an unrelated host tag. Validate the actual manifest.
    with tarfile.open(image, "r:gz") as archive:
        member = archive.getmember("manifest.json")
        if not member.isfile() or member.size > 1024 * 1024:
            raise ValueError("Invalid Docker image manifest")
        entries = json.load(archive.extractfile(member))
        if type(entries) is not list or len(entries) != 1 or entries[0].get("RepoTags"):
            raise ValueError("Expected one untagged Docker image")
        config = entries[0]["Config"]
        config_entry = archive.getmember(config)
        if not config_entry.isfile() or config_entry.size > 4 * 1024 * 1024:
            raise ValueError("Invalid Docker image configuration")
        raw = archive.extractfile(config_entry).read()
        if "sha256:" + hashlib.sha256(raw).hexdigest() != image_id:
            raise ValueError("Image configuration differs from tested ID")
        value = json.loads(raw)
        if (value.get("architecture") != "amd64" or value.get("os") != "linux"
                or value.get("config", {}).get("Labels", {}).get("io.agy-box.image") != "true"):
            raise ValueError("Invalid box image platform or label")
    return {"id": image_id, "sha256": digest(image), "size": image.stat().st_size}


def build(version, output, image=None, image_id=None):
    if not re.fullmatch(r"[0-9a-f]{40}", version):
        raise ValueError("Version must be a full Git commit SHA")
    if (image is None) != (image_id is None):
        raise ValueError("Image payload and ID must be supplied together")
    image = Path(image) if image is not None else None
    descriptor = describe_image(image, image_id) if image is not None else None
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
        release = {"version": version, "files": manifest}
        if descriptor is not None:
            release["image"] = descriptor
        (base / "release.json").write_text(json.dumps(release, indent=2) + "\n")
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(output, "w:gz", format=tarfile.PAX_FORMAT, compresslevel=1) as archive:
            def fixed(info):
                info.uid = info.gid = 0
                info.uname = info.gname = "root"
                info.mtime = 0
                return info
            archive.add(base, arcname=base.name, filter=fixed)
            if image is not None:
                archive.add(image, arcname=base.name + "/" + IMAGE_ARCHIVE, filter=fixed)
    checksum = digest(output)
    output.with_name(output.name + ".sha256").write_text(f"{checksum}  {output.name}\n")
    print(f"Built {output.name} ({output.stat().st_size} bytes) for {version}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("version")
    parser.add_argument("output")
    parser.add_argument("--image", help="Compressed untagged docker save payload from tested image")
    parser.add_argument("--image-id", help="Exact tested Docker configuration ID")
    args = parser.parse_args()
    build(args.version, args.output, args.image, args.image_id)
