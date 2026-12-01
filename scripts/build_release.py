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


def _blob_path(identity):
    if type(identity) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", identity):
        raise ValueError("Invalid OCI blob identity")
    return "blobs/sha256/" + identity[7:]


def _member(archive, name):
    matches = [item for item in archive.getmembers() if item.name == name]
    if len(matches) != 1 or not matches[0].isfile():
        raise ValueError("Missing, duplicate or nonregular image member: " + name)
    return matches[0]


def _read_member(archive, name, limit):
    member = _member(archive, name)
    if not 0 < member.size <= limit:
        raise ValueError("Invalid image metadata size: " + name)
    return archive.extractfile(member).read()


def describe_image(image, image_id):
    if (not image.is_file() or image.is_symlink() or not 0 < image.stat().st_size <= IMAGE_LIMIT
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)):
        raise ValueError("Invalid image payload or identity")
    # Classic image stores identify configurations; containerd identifies
    # OCI targets. Bind both exact digests to one untagged payload.
    with tarfile.open(image, "r:gz") as archive:
        entries = json.loads(_read_member(archive, "manifest.json", 1024 * 1024))
        if (type(entries) is not list or len(entries) != 1 or type(entries[0]) is not dict
                or entries[0].get("RepoTags")):
            raise ValueError("Expected one untagged Docker image")
        entry = entries[0]
        config = _blob_path(image_id)
        if entry.get("Config") != config:
            raise ValueError("Image configuration path differs from tested ID")
        raw = _read_member(archive, config, 4 * 1024 * 1024)
        if "sha256:" + hashlib.sha256(raw).hexdigest() != image_id:
            raise ValueError("Image configuration differs from tested ID")
        value = json.loads(raw)
        if (value.get("architecture") != "amd64" or value.get("os") != "linux"
                or value.get("config", {}).get("Labels", {}).get("io.agy-box.image") != "true"):
            raise ValueError("Invalid box image platform or label")
        layout = json.loads(_read_member(archive, "oci-layout", 1024))
        if layout != {"imageLayoutVersion": "1.0.0"}:
            raise ValueError("Unsupported OCI image layout")
        index = json.loads(_read_member(archive, "index.json", 1024 * 1024))
        manifests = index.get("manifests")
        if index.get("schemaVersion") != 2 or type(manifests) is not list or len(manifests) != 1:
            raise ValueError("Expected one OCI manifest")
        descriptor = manifests[0]
        if (type(descriptor) is not dict or descriptor.get("annotations")
                or descriptor.get("mediaType") != "application/vnd.oci.image.manifest.v1+json"):
            raise ValueError("Expected a single untagged OCI image manifest")
        manifest_id = descriptor.get("digest")
        body = _read_member(archive, _blob_path(manifest_id), 4 * 1024 * 1024)
        if (type(descriptor.get("size")) is not int or descriptor["size"] != len(body)
                or "sha256:" + hashlib.sha256(body).hexdigest() != manifest_id
                or manifest_id == image_id):
            raise ValueError("OCI manifest digest or size differs")
        manifest = json.loads(body)
        config_ref = manifest.get("config", {})
        if (manifest.get("schemaVersion") != 2 or manifest.get("mediaType") != descriptor["mediaType"]
                or config_ref.get("mediaType") != "application/vnd.oci.image.config.v1+json"
                or config_ref.get("digest") != image_id or config_ref.get("size") != len(raw)):
            raise ValueError("OCI manifest does not reference the tested configuration")
        layers = manifest.get("layers")
        if type(layers) is not list or not layers:
            raise ValueError("Invalid OCI image layers")
        layer_paths = []
        for layer in layers:
            name = _blob_path(layer.get("digest"))
            if type(layer.get("size")) is not int or _member(archive, name).size != layer["size"]:
                raise ValueError("OCI layer size differs")
            layer_paths.append(name)
        if entry.get("Layers") != layer_paths:
            raise ValueError("Docker and OCI layer order differs")
        if any(item.name == "repositories" for item in archive.getmembers()):
            if json.loads(_read_member(archive, "repositories", 1024 * 1024)) != {}:
                raise ValueError("Unexpected legacy repository tags")
    return {"id": image_id, "manifest_id": manifest_id,
            "sha256": digest(image), "size": image.stat().st_size}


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
