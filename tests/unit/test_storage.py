import os
from pathlib import Path
import socket
import tempfile
import unittest

from agybox.errors import ManagerError
from agybox.storage import (DiskSpace, normalize_selections, private_root, relative_path,
                            require_space, scan_tree, list_directory, read_fixed_file)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)

    def test_paths_and_scope(self):
        for value in ("/etc/passwd", "../a", "a/../b", "a//b", "a/.", "", "a\0b"):
            with self.assertRaises(ManagerError):
                relative_path(value)
        self.assertEqual(relative_path(".hidden/name:with space"), (".hidden", "name:with space"))
        self.assertEqual(relative_path("", allow_root=True), ())
        with self.assertRaises(ManagerError):
            normalize_selections(["a", "a/b"])
        self.assertEqual(normalize_selections(["b", "a", "b"]), (("a",), ("b",)))

    def test_no_follow_parent(self):
        (self.path / "escape").symlink_to("/etc")
        with private_root(self.path) as root:
            with self.assertRaises(ManagerError):
                scan_tree(root, ("escape", "passwd"))
            with self.assertRaises(ManagerError):
                list_directory(root, ("escape",))
            with self.assertRaises(ManagerError):
                scan_tree(root, ("escape",))

    def test_symlink_resolution_and_special_files(self):
        tree = self.path / "tree"
        tree.mkdir()
        (tree / "a").mkdir()
        (tree / "b").write_bytes(b"hello")
        (tree / "a/link").symlink_to("../b")
        (tree / "alias").symlink_to("a/link")
        with private_root(self.path) as root:
            manifest = scan_tree(root, ("tree",))
            self.assertEqual(len(manifest.entries), 5)
            self.assertEqual(manifest.fingerprint, scan_tree(root, ("tree",)).fingerprint)
            for name, target in (("abs", "/etc/passwd"), ("escape", "../tree/b"),
                                 ("broken", "missing"), ("cycle", "cycle")):
                link = tree / name
                link.symlink_to(target)
                with self.assertRaises(ManagerError):
                    scan_tree(root, ("tree",))
                link.unlink()
            fifo = tree / "fifo"
            os.mkfifo(fifo)
            with self.assertRaises(ManagerError):
                scan_tree(root, ("tree",))
            fifo.unlink()
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(str(tree / "sock"))
                with self.assertRaises(ManagerError):
                    scan_tree(root, ("tree",))

    def test_fingerprint_metadata_hardlinks_and_sparse_accounting(self):
        tree = self.path / "tree"
        tree.mkdir()
        data = tree / "binary"
        with data.open("wb") as stream:
            stream.seek(1024*1024-1)
            stream.write(b"\0")
        os.chmod(data, 0o4755)
        os.link(data, tree / "duplicate")
        with private_root(self.path) as root:
            first = scan_tree(root, ("tree",))
            self.assertGreaterEqual(first.allocation(4096), 2*1024*1024)
            os.chmod(data, 0o755)
            self.assertEqual(first.fingerprint, scan_tree(root, ("tree",)).fingerprint)
            os.chmod(data, 0o644)
            self.assertNotEqual(first.fingerprint, scan_tree(root, ("tree",)).fingerprint)

    def test_fixed_file_and_hidden_listing(self):
        target = self.path / ".secret"
        target.write_bytes(b"synthetic canary")
        target.chmod(0o600)
        with private_root(self.path) as root:
            self.assertEqual(read_fixed_file(root, (".secret",), limit=32,
                                             uid=os.geteuid(), private=True), b"synthetic canary")
            self.assertEqual(list_directory(root, ())[0]["name"], ".secret")
            with self.assertRaises(ManagerError):
                read_fixed_file(root, (".secret",), limit=4)
            target.chmod(0o644)
            with self.assertRaises(ManagerError):
                read_fixed_file(root, (".secret",), limit=32, private=True)

    def test_disk_reserve(self):
        space = DiskSpace(10000, 3000, 1000, 4096)
        require_space(space, 2000)
        with self.assertRaises(ManagerError) as error:
            require_space(space, 2001)
        self.assertEqual(error.exception.code, "DISK_SPACE")
