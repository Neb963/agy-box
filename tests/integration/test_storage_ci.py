"""Real local copy, metadata, mount and failure fixtures on disposable CI."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agybox.errors import ManagerError
from agybox.staging import copy_stage, verify_stage
from agybox.storage import private_root, scan_tree


class StorageIntegration(unittest.TestCase):
    def setUp(self):
        if os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true":
            self.skipTest("Disposable hosted root filesystem fixture only")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "source"
        self.stage = self.root / "stage"
        self.source.mkdir(mode=0o700)
        self.stage.mkdir(mode=0o700)

    def test_real_copy_metadata_and_cancel(self):
        tree = self.source / "tree"
        tree.mkdir()
        (tree / "data").write_bytes(bytes(range(256)) * 100)
        (tree / "script").write_text("#!/bin/sh\nexit 0\n")
        (tree / "script").chmod(0o6755)
        os.link(tree / "data", tree / "duplicate")
        os.symlink("data", tree / "relative")
        os.setxattr(tree / "data", "user.synthetic", b"strip-me")
        os.utime(tree / "data", ns=(1700000000123456789, 1700000000987654321))
        with private_root(self.source) as source, private_root(self.stage) as stage:
            expected = scan_tree(source, ("tree",))
            copied = copy_stage(source, ("tree",), stage, ("copy",))
            self.assertEqual(expected.fingerprint, copied.fingerprint)
            dest = self.stage / "copy"
            self.assertEqual((dest / "script").stat().st_mode & 0o7777, 0o755)
            self.assertEqual((dest / "data").stat().st_uid, 1000)
            self.assertEqual((dest / "data").stat().st_gid, 1000)
            self.assertNotEqual((dest / "data").stat().st_ino, (dest / "duplicate").stat().st_ino)
            self.assertNotIn("user.synthetic", os.listxattr(dest / "data"))
            self.assertEqual(os.readlink(dest / "relative"), "data")
            self.assertEqual((dest / "data").read_bytes(), (tree / "data").read_bytes())
            with self.assertRaises(ManagerError) as failure:
                copy_stage(source, ("tree",), stage, ("cancelled",), cancel=lambda: True)
            self.assertEqual(failure.exception.code, "CANCELLED")
            self.assertFalse((self.stage / "cancelled").exists())
            (dest / "data").write_bytes(b"changed")
            with self.assertRaises(ManagerError):
                verify_stage(stage, ("copy",), expected.fingerprint)

    def test_real_same_device_bind_mount_is_rejected(self):
        tree = self.source / "tree"
        tree.mkdir()
        (tree / "nested").mkdir()
        external = self.root / "external"
        external.mkdir()
        (external / "canary").write_bytes(b"not selected")
        subprocess.run(["/usr/bin/mount", "--bind", str(external), str(tree / "nested")], check=True)
        self.addCleanup(subprocess.run, ["/usr/bin/umount", str(tree / "nested")], check=True)
        with private_root(self.source) as source, private_root(self.stage) as stage:
            with self.assertRaises(ManagerError):
                copy_stage(source, ("tree",), stage, ("copy",))
        self.assertFalse((self.stage / "copy").exists())
        self.assertEqual((external / "canary").read_bytes(), b"not selected")

    def test_real_enospc_preserves_original(self):
        (self.source / "large").write_bytes(b"x" * (4 * 1024 * 1024))
        subprocess.run(["/usr/bin/mount", "-t", "tmpfs", "-o", "size=1m,mode=0700",
                        "tmpfs", str(self.stage)], check=True)
        self.addCleanup(subprocess.run, ["/usr/bin/umount", str(self.stage)], check=True)
        (self.stage / "original").write_bytes(b"keep")
        with private_root(self.source) as source, private_root(self.stage) as stage:
            with self.assertRaises(ManagerError) as failure:
                copy_stage(source, ("large",), stage, ("copy",))
            self.assertEqual(failure.exception.code, "DISK_SPACE")
            # Only this fixture bypasses capacity preflight to exercise actual
            # kernel ENOSPC. The product never bypasses the reserve.
            with patch("agybox.staging.require_space"):
                with self.assertRaises(ManagerError) as failure:
                    copy_stage(source, ("large",), stage, ("copy",))
                self.assertEqual(failure.exception.code, "COPY_FAILED")
        self.assertEqual((self.stage / "original").read_bytes(), b"keep")
        self.assertEqual((self.source / "large").stat().st_size, 4 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
