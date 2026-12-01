"""Filesystem recovery boundaries with actual rename/fsync and killed workers."""
import json
import os
from pathlib import Path
import signal
import tempfile
import unittest

from agybox.errors import ManagerError
from agybox.journal import record_intent
from agybox.locking import private_dir
from agybox.model import Box, new_id
from agybox.staging import copy_stage
from agybox.state import State
from agybox.storage import private_root
from agybox.transaction import (Selection, allocate_paths, commit, prepare, recover,
                                transaction_roots)


class TransactionIntegration(unittest.TestCase):
    def setUp(self):
        if os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true":
            self.skipTest("Disposable hosted root filesystem fixture only")
        old_umask = os.umask(0o077)
        self.addCleanup(os.umask, old_umask)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir(mode=0o700)
        self.box = Box(new_id(), "synthetic", "se-sto-wg-001")
        self.directory = self.data / "boxes" / self.box.id
        (self.data / "boxes").mkdir(mode=0o700)
        self.directory.mkdir(mode=0o700)
        for area in ("home", "workspace"):
            path = self.directory / area
            path.mkdir(mode=0o700)
            os.chown(path, 1000, 1000)
        self.source = Path(self.tmp.name) / "source"
        self.source.mkdir(mode=0o700)
        with State.open(self.data) as state:
            state.register_box(self.box)

    def setup_operation(self):
        workspace = self.directory / "workspace"
        (workspace / "old").write_bytes(b"original")
        (workspace / "remove").write_bytes(b"old-sidecar")
        (workspace / "unrelated").write_bytes(b"unrelated-canary")
        (self.source / "replacement").write_bytes(b"new")
        (self.source / "fresh").write_bytes(b"fresh")
        with State.open(self.data) as state:
            with state.transaction():
                op = record_intent(state, "transfer", [self.box.id], {})
            allocate_paths(self.data, op)
            with transaction_roots(self.data, self.box, op) as roots, private_root(self.source) as src:
                a = copy_stage(src, ("replacement",), roots[1], ("target-0000",))
                b = copy_stage(src, ("fresh",), roots[1], ("target-0001",))
                prepare(state, op, self.box, new_id(), roots, [
                    Selection(("workspace", "old"), a.fingerprint, replace=True),
                    Selection(("workspace", "missing", "nested", "fresh"), b.fingerprint),
                    Selection(("workspace", "remove"), None, replace=True),
                ], label=None)
        return op

    def check_originals(self):
        workspace = self.directory / "workspace"
        self.assertEqual((workspace / "old").read_bytes(), b"original")
        self.assertEqual((workspace / "remove").read_bytes(), b"old-sidecar")
        self.assertEqual((workspace / "unrelated").read_bytes(), b"unrelated-canary")
        self.assertFalse((workspace / "missing").exists())

    def test_success_and_backup(self):
        op = self.setup_operation()
        with State.open(self.data) as state, transaction_roots(self.data, self.box, op) as roots:
            self.assertEqual(commit(state, op, roots), "committed")
            self.assertEqual(recover(state, op, roots), "committed")
        workspace = self.directory / "workspace"
        self.assertEqual((workspace / "old").read_bytes(), b"new")
        self.assertEqual((workspace / "missing/nested/fresh").read_bytes(), b"fresh")
        self.assertFalse((workspace / "remove").exists())
        self.assertEqual((workspace / "unrelated").read_bytes(), b"unrelated-canary")
        self.assertEqual((self.data / "backups" / op / "target-0000").read_bytes(), b"original")
        self.assertEqual((self.data / "backups" / op / "target-0002").read_bytes(), b"old-sidecar")

    def kill_at(self, step, occurrence=1):
        op = self.setup_operation()
        pid = os.fork()
        if pid == 0:
            count = 0
            def boundary(name):
                nonlocal count
                if name == step:
                    count += 1
                    if count == occurrence:
                        os.kill(os.getpid(), signal.SIGKILL)
            try:
                with State.open(self.data) as state, transaction_roots(self.data, self.box, op) as roots:
                    commit(state, op, roots, boundary=boundary)
            except BaseException:
                os._exit(11)
            os._exit(12)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFSIGNALED(status), f"Worker did not reach {step}: {status}")
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
        with State.open(self.data) as state, transaction_roots(self.data, self.box, op, recovery=True) as roots:
            expected = "committed" if step == "durable-commit" else "rolled_back"
            self.assertEqual(recover(state, op, roots), expected)
            self.assertEqual(recover(state, op, roots), expected)
        if step == "durable-commit":
            self.assertEqual((self.directory / "workspace/old").read_bytes(), b"new")
        else:
            self.check_originals()

    def test_kill_after_committing(self):
        self.kill_at("committing")

    def test_kill_after_parent_intent(self):
        self.kill_at("parent-intent")

    def test_kill_before_parent_identity_record(self):
        self.kill_at("parent-created")

    def test_kill_probe_in_target(self):
        self.kill_at("probe-in-target")

    def test_kill_probe_in_backup(self):
        self.kill_at("probe-in-backup")

    def test_kill_old_backed_up(self):
        self.kill_at("old-backed-up")

    def test_kill_new_installed(self):
        self.kill_at("new-installed")

    def test_kill_second_new_installed(self):
        self.kill_at("new-installed", 2)

    def test_kill_removal_only(self):
        self.kill_at("old-backed-up", 2)

    def test_kill_after_durable_commit(self):
        self.kill_at("durable-commit")

    def test_unexpected_inode_preserves_copies_and_blocks(self):
        op = self.setup_operation()
        class Crash(BaseException):
            pass
        def boundary(name):
            if name == "old-backed-up":
                raise Crash()
        with State.open(self.data) as state, transaction_roots(self.data, self.box, op) as roots:
            with self.assertRaises(Crash):
                commit(state, op, roots, boundary=boundary)
            (self.directory / "workspace/old").write_bytes(b"unexpected")
            with self.assertRaises(ManagerError) as failure:
                recover(state, op, roots)
            self.assertEqual(failure.exception.code, "RECOVERY_REQUIRED")
            with self.assertRaises(ManagerError):
                state.require_box_idle(self.box.id)
        self.assertEqual((self.directory / "workspace/old").read_bytes(), b"unexpected")
        self.assertEqual((self.data / "backups" / op / "target-0000").read_bytes(), b"original")


if __name__ == "__main__":
    unittest.main()
