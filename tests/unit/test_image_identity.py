"""Exercise archive-derived identities and fail-closed installation."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


installer = load_module("installer", "install.py")
builder = load_module("builder", "scripts/build_release.py")


def encode(value):
    return json.dumps(value, separators=(",", ":")).encode()


def identity(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


class ImageIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source, self.stage = self.root / "source", self.root / "stage"
        self.source.mkdir()
        self.stage.mkdir()
        self.archive = self.source / installer.IMAGE_ARCHIVE
        self.config = encode({"architecture": "amd64", "os": "linux",
                              "config": {"Labels": {"io.agy-box.image": "true"}}})
        self.config_id = identity(self.config)
        self.layer = b"synthetic layer payload"
        self.layer_id = identity(self.layer)

    def create_archive(self, *, named=False, wrong_config=False, wrong_digest=False,
                       wrong_layers=False, duplicate=False, legacy_tag=False, repositories=False):
        config_path = builder._blob_path(self.config_id)
        layer_path = builder._blob_path(self.layer_id)
        manifest = encode({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                           "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                                      "digest": "sha256:" + "0"*64 if wrong_config else self.config_id,
                                      "size": len(self.config)},
                           "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar",
                                       "digest": self.layer_id, "size": len(self.layer)}]})
        self.manifest_id = identity(manifest)
        desc = {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": self.manifest_id,
                "size": len(manifest)}
        if named:
            desc["annotations"] = {"org.opencontainers.image.ref.name": "unrelated:latest"}
        files = {"manifest.json": encode([{"Config": config_path, "RepoTags": ["unrelated:latest"] if legacy_tag else None,
                                            "Layers": [config_path if wrong_layers else layer_path]}]),
                 "oci-layout": encode({"imageLayoutVersion": "1.0.0"}),
                 "index.json": encode({"schemaVersion": 2, "manifests": [desc]}),
                 config_path: self.config, layer_path: self.layer,
                 builder._blob_path(self.manifest_id): manifest[:-1] + b" " if wrong_digest else manifest}
        if repositories:
            files["repositories"] = encode({"unrelated": {"latest": self.layer_id}})
        with tarfile.open(self.archive, "w:gz") as output:
            def add(name, raw):
                member = tarfile.TarInfo(name)
                member.size = len(raw)
                output.addfile(member, io.BytesIO(raw))
            for name, raw in files.items():
                add(name, raw)
            if duplicate:
                add("index.json", files["index.json"])

    def descriptor(self):
        self.create_archive()
        return builder.describe_image(self.archive, self.config_id)

    def test_exact_configuration_and_manifest_digests(self):
        desc = self.descriptor()
        self.assertEqual(desc["id"], self.config_id)
        self.assertEqual(desc["manifest_id"], self.manifest_id)
        self.assertEqual(desc["sha256"], hashlib.sha256(self.archive.read_bytes()).hexdigest())
        self.assertEqual(installer.image_descriptor(encode({"image": desc})), desc)
        self.assertEqual(installer.image_candidates(desc), (self.config_id, self.manifest_id))
        old = {key: val for key, val in desc.items() if key != "manifest_id"}
        self.assertEqual(installer.image_candidates(installer.image_descriptor(encode({"image": old}))),
                         (self.config_id,))

    def test_unbound_or_tagged_archives_fail(self):
        for field in ("named", "wrong_config", "wrong_digest", "wrong_layers", "duplicate", "legacy_tag", "repositories"):
            with self.subTest(field=field):
                self.create_archive(**{field: True})
                with self.assertRaises(ValueError):
                    builder.describe_image(self.archive, self.config_id)
        self.create_archive()
        with self.assertRaises(ValueError):
            builder.describe_image(self.archive, "sha256:" + "f"*64)

    def test_invalid_manifest_identity_rejected(self):
        desc = self.descriptor()
        for value in ("latest", "sha256:" + "g"*64, True, desc["id"], None):
            with self.subTest(value=value), self.assertRaises(installer.InstallError):
                installer.image_descriptor(encode({"image": dict(desc, manifest_id=value)}))

    def test_load_both_native_stores(self):
        desc = self.descriptor()
        for expected in installer.image_candidates(desc):
            with self.subTest(expected=expected):
                with patch.object(installer, "inspect_image", side_effect=lambda value: value == expected and docker.called), \
                     patch.object(installer, "command", return_value=SimpleNamespace(returncode=0)) as docker:
                    installer.load_image(self.source, self.stage, desc)
                    self.assertEqual((self.stage / "image.id").read_text().strip(), expected)
                    docker.assert_called_once()
                    self.assertFalse((self.stage / installer.IMAGE_ARCHIVE).exists())

    def test_already_loaded_exact_identity(self):
        desc = self.descriptor()
        with patch.object(installer, "inspect_image", side_effect=lambda value: value == self.manifest_id), \
             patch.object(installer, "command") as docker:
            installer.load_image(self.source, self.stage, desc)
            docker.assert_not_called()
            self.assertEqual((self.stage / "image.id").read_text().strip(), self.manifest_id)

    def test_repair_never_changes_recorded_identity(self):
        desc = self.descriptor()
        with patch.object(installer, "inspect_image", side_effect=lambda value: value == self.manifest_id), \
             patch.object(installer, "command", return_value=SimpleNamespace(returncode=0)):
            with self.assertRaisesRegex(installer.InstallError, "unavailable after load"):
                installer.load_image(self.source, self.stage, desc, expected=self.config_id)
        self.assertFalse((self.stage / "image.id").exists())
        with self.assertRaisesRegex(installer.InstallError, "identity differs"):
            installer.load_image(self.source, self.stage, desc, expected="sha256:" + "0"*64)

    def test_load_success_without_exact_identity_fails(self):
        desc = self.descriptor()
        with patch.object(installer, "inspect_image", return_value=False), \
             patch.object(installer, "command", return_value=SimpleNamespace(returncode=0)):
            with self.assertRaisesRegex(installer.InstallError, "unavailable after load"):
                installer.load_image(self.source, self.stage, desc)
        self.assertFalse((self.stage / "image.id").exists())
        self.assertFalse((self.stage / installer.IMAGE_ARCHIVE).exists())
