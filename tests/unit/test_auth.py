"""Host-only keyring secret boundary tests."""
import os
from pathlib import Path
import tempfile
import unittest

from agybox.auth import create_unlock_secret, read_unlock_secret, secret_path
from agybox.errors import ManagerError
from agybox.model import new_id


class KeyringSecretTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.value = new_id()
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)

    def test_create_once_and_no_implicit_regeneration(self):
        create_unlock_secret(self.root, self.value)
        first = read_unlock_secret(self.root, self.value)
        other = new_id()
        create_unlock_secret(self.root, other)
        self.assertTrue(first != read_unlock_secret(self.root, other))
        with self.assertRaises(ManagerError) as cm:
            create_unlock_secret(self.root, self.value)
        self.assertEqual(cm.exception.code, "RECOVERY_REQUIRED")
        self.assertTrue(read_unlock_secret(self.root, self.value) == first)
        secret_path(self.root, self.value).unlink()
        with self.assertRaises(ManagerError) as cm:
            read_unlock_secret(self.root, self.value)
        self.assertEqual(cm.exception.code, "AUTH_SECRET_MISSING")
        self.assertFalse(secret_path(self.root, self.value).exists())

    def test_symlink_permissions_and_wrong_size_rejected(self):
        create_unlock_secret(self.root, self.value)
        path = secret_path(self.root, self.value)
        path.chmod(0o644)
        with self.assertRaises(ManagerError):
            read_unlock_secret(self.root, self.value)
        path.chmod(0o600)
        path.write_bytes(b"bad")
        with self.assertRaises(ManagerError):
            read_unlock_secret(self.root, self.value)
        path.unlink()
        path.symlink_to("/dev/null")
        with self.assertRaises(ManagerError):
            read_unlock_secret(self.root, self.value)
