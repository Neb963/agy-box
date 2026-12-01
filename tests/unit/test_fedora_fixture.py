"""Check the disposable guest fixture's bounded failure protocol."""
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

path = Path(__file__).resolve().parents[1] / "integration" / "fedora_install_ci.py"
spec = importlib.util.spec_from_file_location("fedora_install_ci", path)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class FedoraFixtureTests(unittest.TestCase):
    def test_extracts_only_error_code(self):
        stderr = "sudo warning\n" + json.dumps({"ok": False, "code": "UNSAFE_INSTALL",
                                                 "message": "synthetic-private-message"})
        self.assertEqual(fixture.helper_failure(stderr), {"ok": False, "code": "UNSAFE_INSTALL"})
        for value in ("bad code", "A"*65, None, 1):
            self.assertEqual(fixture.helper_failure(json.dumps({"ok": False, "code": value})),
                             {"ok": False, "code": "HELPER_PROTOCOL_FAILURE"})

    def test_guest_helper_failure_is_actionable_without_raw_output(self):
        result = SimpleNamespace(returncode=1, stderr=json.dumps({"ok": False, "code": "UNSAFE_INSTALL",
                                                                  "message": "synthetic-private-message"}))
        with patch.object(fixture, "owner", return_value=result) as owner:
            with self.assertRaisesRegex(AssertionError, r"Installed helper submit: exit=1, code=UNSAFE_INSTALL") as error:
                fixture.helper("submit", data={"fixture": True})
            self.assertNotIn("synthetic-private-message", str(error.exception))
            self.assertFalse(owner.call_args.kwargs["check"])
            self.assertEqual(fixture.helper("status", check=False), {"ok": False, "code": "UNSAFE_INSTALL"})

    def test_distinct_upgrade_keeps_layers_and_validates_both_identities(self):
        # Same dual-format metadata contract as the production release builder.
        builder_path = path.parents[2] / "scripts" / "build_release.py"
        builder_spec = importlib.util.spec_from_file_location("builder", builder_path)
        builder = importlib.util.module_from_spec(builder_spec)
        builder_spec.loader.exec_module(builder)

        def encode(value):
            return json.dumps(value, separators=(",", ":")).encode()
        def identity(raw):
            return "sha256:" + hashlib.sha256(raw).hexdigest()
        config = encode({"architecture": "amd64", "os": "linux",
                         "config": {"Labels": {"io.agy-box.image": "true"}},
                         "rootfs": {"type": "layers", "diff_ids": [identity(b"fixture-layer")]}})
        layer = b"fixture-layer"
        config_id, layer_id = identity(config), identity(layer)
        config_path, layer_path = builder._blob_path(config_id), builder._blob_path(layer_id)
        manifest = encode({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                           "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                                      "digest": config_id, "size": len(config)},
                           "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar",
                                       "digest": layer_id, "size": len(layer)}]})
        manifest_id = identity(manifest)
        files = {"manifest.json": encode([{"Config": config_path, "RepoTags": None, "Layers": [layer_path]}]),
                 "oci-layout": encode({"imageLayoutVersion": "1.0.0"}),
                 "index.json": encode({"schemaVersion": 2, "manifests": [{
                     "mediaType": "application/vnd.oci.image.manifest.v1+json",
                     "digest": manifest_id, "size": len(manifest)}]}),
                 config_path: config, layer_path: layer, builder._blob_path(manifest_id): manifest}
        with tempfile.TemporaryDirectory() as temporary:
            source, destination = Path(temporary) / "original.tar.gz", Path(temporary) / "upgrade.tar.gz"
            with tarfile.open(source, "w:gz") as archive:
                for name, raw in files.items():
                    item = tarfile.TarInfo(name)
                    item.size = len(raw)
                    archive.addfile(item, io.BytesIO(raw))
            initial = builder.describe_image(source, config_id)
            original_hash = fixture.digest(source)
            upgrade = fixture.distinct_image_fixture(source, destination, initial, "b"*40)
            self.assertEqual(upgrade, builder.describe_image(destination, upgrade["id"]))
            self.assertNotEqual(upgrade["id"], initial["id"])
            self.assertNotEqual(upgrade["manifest_id"], initial["manifest_id"])
            self.assertEqual(fixture.digest(source), original_hash)
            with tarfile.open(destination, "r:gz") as archive:
                self.assertEqual(archive.extractfile(layer_path).read(), layer)
                config_value = json.load(archive.extractfile(builder._blob_path(upgrade["id"])))
                self.assertEqual(config_value["rootfs"], json.loads(config)["rootfs"])
                self.assertEqual(config_value["config"]["Labels"]["io.agy-box.ci-upgrade-fixture"], "b"*40)
