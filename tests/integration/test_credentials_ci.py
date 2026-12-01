"""Native-generated file shape is opaque; synthetic canaries only."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agybox.credentials import capture, current, pending, provision_locked, git_identity
from agybox.errors import ManagerError
from agybox.model import Box, new_id
from agybox.state import State


class CredentialIntegration(unittest.TestCase):
    def setUp(self):
        if os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true":
            self.skipTest("Disposable hosted root filesystem fixture only")
        old_umask = os.umask(0o077)
        self.addCleanup(os.umask, old_umask)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir(mode=0o700)
        (self.data / "boxes").mkdir(mode=0o700)
        (self.data / "secrets").mkdir(mode=0o700)
        self.boxes = [Box(new_id(), name, "se-sto-wg-001") for name in ("source", "destination")]
        with State.open(self.data) as state:
            for box in self.boxes:
                state.register_box(box)
                directory = self.data / "boxes" / box.id
                directory.mkdir(mode=0o700)
                for area in ("home", "workspace"):
                    path = directory / area
                    path.mkdir(mode=0o700)
                    os.chown(path, 1000, 1000)
        self.source, self.dest = (self.data / "boxes" / box.id / "home" for box in self.boxes)
        (self.source / ".config").mkdir(mode=0o700)
        (self.source / ".config/gh").mkdir(mode=0o700)
        for path in (self.source / ".config", self.source / ".config/gh"):
            os.chown(path, 1000, 1000)
        self.credential = self.source / ".config/gh/hosts.yml"
        self.canary = b"github.com:\n    oauth_token: SYNTHETIC-CREDENTIAL-ONLY-DO-NOT-USE\n"
        self.credential.write_bytes(self.canary)
        self.credential.chmod(0o600)
        os.chown(self.credential, 1000, 1000)
        (self.dest / ".gitconfig").write_bytes(b"[alias]\n\tst = status\n")
        (self.dest / "agy-secret").write_bytes(b"private-other-canary")

    def test_explicit_capture_offline_generation_and_canaries(self):
        # The filesystem fixture has no Docker container. Only the real
        # stop proof is substituted; capture, private file, staging and
        # journal-backed publication run without mocks.
        with State.open(self.data) as state, patch("agybox.credentials.require_stopped"):
            with self.assertRaises(ManagerError):
                capture(self.data, state, self.boxes[0].id, "Synthetic", "ci@example.invalid", approved=False)
            first = capture(self.data, state, self.boxes[0].id, 'Synthetic "CI"', "ci@example.invalid", approved=True)
            self.assertEqual(first.generation, 1)
            self.assertEqual(first, current(state))
            self.assertEqual(set(pending(state)), {b.id for b in self.boxes})
            self.assertEqual(provision_locked(self.data, state, self.boxes[1], first, label=None), "committed")
            target = self.dest / ".config/gh/hosts.yml"
            self.assertTrue(target.read_bytes() == self.canary)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(target.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(target.stat().st_uid, 1000)
            self.assertEqual(state.get_box(self.boxes[1].id).credential_generation, 1)
            self.assertEqual((self.dest / ".gitconfig").read_bytes(), b"[alias]\n\tst = status\n")
            self.assertEqual((self.dest / "agy-secret").read_bytes(), b"private-other-canary")
            self.assertEqual((self.dest / ".config/agy-box/git-identity.gitconfig").read_bytes(),
                             git_identity('Synthetic "CI"', "ci@example.invalid"))
            self.credential.write_bytes(b"SECOND-SYNTHETIC-CREDENTIAL-ONLY")
            second = capture(self.data, state, self.boxes[0].id, "Next", "ci@example.invalid", approved=True)
            self.assertEqual(second.generation, 2)
            self.assertTrue(target.read_bytes() == self.canary)
            self.assertEqual(state.get_box(self.boxes[1].id).credential_generation, 1)
            self.assertEqual(provision_locked(self.data, state, state.get_box(self.boxes[1].id), second, label=None),
                             "committed")
            self.assertTrue(target.read_bytes() == b"SECOND-SYNTHETIC-CREDENTIAL-ONLY")
            self.assertEqual(state.get_box(self.boxes[1].id).credential_generation, 2)
            # SQL rows contain non-secret IDs and fingerprints, not raw credentials.
            for row in state.connection.iterdump():
                self.assertTrue("SYNTHETIC-CREDENTIAL-ONLY" not in row)

    def test_symlink_capture_and_identity_injection_rejected(self):
        self.credential.unlink()
        self.credential.symlink_to("/etc/passwd")
        with State.open(self.data) as state, patch("agybox.credentials.require_stopped"):
            with self.assertRaises(ManagerError):
                capture(self.data, state, self.boxes[0].id, "Synthetic", "ci@example.invalid", approved=True)
            self.assertIsNone(current(state))
        with self.assertRaises(ManagerError):
            git_identity("Name\n[include]", "ci@example.invalid")


if __name__ == "__main__":
    unittest.main()
