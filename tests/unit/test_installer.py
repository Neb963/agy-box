import importlib.util
import hashlib
import json
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("installer", Path(__file__).resolve().parents[2] / "install.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class ReleaseTests(unittest.TestCase):
    def test_manifest_blocks_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            files = {name: "a"*64 for name in installer.FILES}
            files.update({"agybox/__init__.py": "a"*64, "agybox/helper.py": "a"*64,
                          "agybox/gui.py": "a"*64, "agybox/worker.py": "a"*64, "../escape": "a"*64})
            (base / "release.json").write_text(json.dumps({"version": "b"*40, "files": files}))
            with self.assertRaises(installer.InstallError):
                installer.manifest(base)

    def test_unsupported_host_rejected_before_setup(self):
        with patch.object(installer.platform, "freedesktop_os_release", return_value={"ID": "ubuntu", "VERSION_ID": "24.04"}):
            with self.assertRaisesRegex(installer.InstallError, "Unsupported host"):
                installer.platform_preflight()

    def test_staging_detects_checksum_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            (source / "install.sh").write_text("modified")
            with self.assertRaisesRegex(installer.InstallError, "checksum mismatch"):
                installer.stage_release(source, root / "stage", {"install.sh": "a"*64}, b"{}")

    def test_system_ancestor_nonzero_group_without_write(self):
        from types import SimpleNamespace
        path = Path("/")
        def info(mode):
            return SimpleNamespace(st_uid=0, st_gid=123, st_mode=0o040000 | mode, st_nlink=1)
        with patch.object(Path, "lstat", return_value=info(0o755)):
            installer.trusted(path, directory=True, system_ancestor=True)
            with self.assertRaises(installer.InstallError):
                installer.trusted(path, directory=True)
        for mode in (0o775, 0o757):
            with patch.object(Path, "lstat", return_value=info(mode)):
                with self.assertRaises(installer.InstallError):
                    installer.trusted(path, directory=True, system_ancestor=True)

    def test_lifetime_refusal_does_not_prune(self):
        from contextlib import contextmanager
        @contextmanager
        def busy():
            raise installer.InstallError("busy")
            yield
        with patch.object(installer, "exclusive", busy), patch.object(installer.shutil, "rmtree") as delete:
            installer.prune_releases("releases/" + "a"*40)
            delete.assert_not_called()


    def test_requires_bundled_image_and_exact_metadata(self):
        with self.assertRaisesRegex(installer.InstallError, "complete verified CI candidate"):
            installer.image_descriptor(b"{}")
        image = {"id": "sha256:" + "a"*64, "sha256": "b"*64, "size": 7}
        self.assertEqual(installer.image_descriptor(json.dumps({"image": image})), image)
        for invalid in (0, True, installer.IMAGE_LIMIT+1):
            with self.assertRaises(installer.InstallError):
                installer.image_descriptor(json.dumps({"image": dict(image, size=invalid)}))

    def test_image_staging_validates_before_daemon(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, stage = root / "source", root / "stage"
            source.mkdir()
            stage.mkdir()
            payload = b"synthetic fixture, not a Docker image"
            (source / installer.IMAGE_ARCHIVE).write_bytes(payload)
            descriptor = {"id": "sha256:" + "a"*64, "size": len(payload),
                          "sha256": hashlib.sha256(payload).hexdigest()}
            with patch.object(installer, "command") as docker:
                with self.assertRaisesRegex(installer.InstallError, "checksum mismatch"):
                    installer.load_image(source, stage, dict(descriptor, sha256="b"*64))
                docker.assert_not_called()
            (stage / installer.IMAGE_ARCHIVE).unlink()
            staged = installer.stage_image(source, stage, descriptor)
            self.assertEqual(staged.read_bytes(), payload)
            self.assertEqual(staged.stat().st_mode & 0o777, 0o600)
            staged.unlink()
            (source / installer.IMAGE_ARCHIVE).unlink()
            (source / installer.IMAGE_ARCHIVE).symlink_to("/etc/passwd")
            with self.assertRaises(OSError):
                installer.stage_image(source, stage, descriptor)
