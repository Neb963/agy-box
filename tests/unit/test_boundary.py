"""Deterministic P1a boundary tests (no Docker daemon required)."""
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch

from agybox.errors import ManagerError
from agybox.helper import dispatch, parse
from agybox.locking import admission_lock, box_locks, idle_box_lock, lock_file
from agybox.model import Box, box_id, container_id, new_id
from agybox.runtime import BOX_LABEL, MANAGED_LABEL, inspect_managed
from agybox.state import State


class BoundaryTests(unittest.TestCase):
    def assert_code(self, code, call, *args, **kwargs):
        with self.assertRaises(ManagerError) as cm:
            call(*args, **kwargs)
        self.assertEqual(cm.exception.code, code)

    def test_fixed_command_parser(self):
        value = new_id()
        self.assertEqual(parse(["status"]), ("status", None))
        self.assertEqual(parse(["list"]), ("list", None))
        self.assertEqual(parse(["box-status", value]), ("box-status", value))
        for args in ([], ["--help"], ["status", "extra"], ["exec", "/bin/sh"],
                     ["box-status", "--privileged"], ["box-status", "../etc"],
                     ["box-status", value.upper()], ["box-status", value, "--format=x"],
                     ["box-status", "a" * 64], ["status;id"]):
            with self.subTest(args=args):
                self.assert_code("INVALID_ARGUMENT", parse, args)

    def test_configuration_validation(self):
        value = new_id()
        box = Box(value, "Personal box", "se-sto-wg-001")
        self.assertEqual(box.id, box_id(value))
        for kwargs in ({"name": "\n"}, {"name": "\x1b[31m"}, {"name": ""},
                       {"relay": "https://x"}, {"relay": "-x"}, {"relay": "x;id"},
                       {"memory_mib": True}, {"cpus": 0}, {"pids_limit": -1},
                       {"container": "a" * 12}, {"credential_generation": -1}):
            base = {"id": value, "name": "Example", "relay": "se-sto-wg-001"}
            self.assert_code("INVALID_ARGUMENT", lambda: Box(**(base | kwargs)))
        self.assert_code("INVALID_ARGUMENT", container_id, "--all")

    def test_docker_identity_is_not_inferred_from_name(self):
        box = Box(new_id(), "Example", "se-sto-wg-001", container="a" * 64)
        def raw(cid, labels, status):
            return ("\n".join(json.dumps(x) for x in (cid, labels, status))).encode()
        labels = {MANAGED_LABEL: "true", BOX_LABEL: box.id}
        with patch("agybox.runtime._inspect_output", return_value=raw(box.container, labels, "running")) as inspect:
            self.assertEqual(inspect_managed(box), "running")
            inspect.assert_called_once_with(box.container)
        for cid, bad_labels in (("b" * 64, labels), (box.container, {}),
                                (box.container, labels | {BOX_LABEL: new_id()})):
            with patch("agybox.runtime._inspect_output", return_value=raw(cid, bad_labels, "running")):
                self.assert_code("UNMANAGED_RESOURCE", inspect_managed, box)
        with patch("agybox.runtime._inspect_output", return_value=b"bad output"):
            self.assert_code("RUNTIME_INVALID", inspect_managed, box)
        with patch("agybox.runtime._inspect_output", return_value=raw(box.container, labels, "invented")):
            self.assert_code("RUNTIME_INVALID", inspect_managed, box)
        with patch("agybox.runtime._inspect_output") as inspect:
            self.assertEqual(inspect_managed(Box(new_id(), "Example", "se-sto-wg-001")), "unprovisioned")
            inspect.assert_not_called()

    def test_runtime_untrusted_options_never_become_argv(self):
        with patch("agybox.runtime.subprocess.Popen") as popen:
            from agybox.runtime import _inspect_output
            self.assert_code("INVALID_ARGUMENT", _inspect_output, "--privileged")
            popen.assert_not_called()


class StateTests(unittest.TestCase):
    assert_code = BoundaryTests.assert_code
    # State.open is normally called after the stable launcher sets umask 077.
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self.root = Path(self.tmp.name) / "managed"

    def test_roundtrip_and_sql_injection_as_data(self):
        box = Box(new_id(), "'); DROP TABLE boxes; --", "se-sto-wg-001")
        with State.open(self.root) as state:
            self.assertEqual(dispatch(state, "status", None)["pending_operations"], 0)
            with box_locks(self.root / "locks", [box.id]), admission_lock(self.root / "locks"):
                state.register_box(box)
            self.assertEqual(state.get_box(box.id), box)
            self.assert_code("BOX_NOT_FOUND", state.get_box, new_id())
        self.assertEqual((self.root / "state.sqlite").stat().st_mode & 0o777, 0o600)
        with State.open(self.root) as state:
            self.assertEqual(state.boxes(), [box])
            self.assertEqual(dispatch(state, "box-status", box.id)["docker_state"], "unprovisioned")

    def test_actual_state_open_waits_for_short_schema_lock(self):
        with State.open(self.root):
            pass
        started, opened = Event(), Event()
        failures = []
        def read_state():
            try:
                started.set()
                with State.open(self.root) as state:
                    self.assertEqual(state.pending_count(), 0)
                    opened.set()
            except Exception as error:
                failures.append(error)
        with admission_lock(self.root / "locks"):
            thread = Thread(target=read_state)
            thread.start()
            self.assertTrue(started.wait(2))
            self.assertFalse(opened.wait(0.15))
        thread.join(6)
        self.assertFalse(thread.is_alive())
        self.assertFalse(failures, failures)
        self.assertTrue(opened.is_set())

    def test_transactions_rollback(self):
        with State.open(self.root) as state:
            with self.assertRaises(RuntimeError):
                with state.transaction():
                    state.connection.execute("INSERT INTO settings VALUES ('synthetic', 'value')")
                    raise RuntimeError("injected failure")
            self.assertIsNone(state.connection.execute("SELECT * FROM settings").fetchone())

    def test_future_journal_and_pending_box_rejected(self):
        box = Box(new_id(), "Example", "se-sto-wg-001")
        with State.open(self.root) as state:
            with box_locks(self.root / "locks", [box.id]), admission_lock(self.root / "locks"):
                state.register_box(box)
            operation = new_id()
            with state.transaction():
                state.connection.execute(
                    "INSERT INTO operations VALUES (?, 'create', 99, 'intent', 't', 't', 0)", (operation,))
                state.connection.execute("INSERT INTO operation_boxes VALUES (?, ?)", (operation, box.id))
            self.assertEqual(state.pending_count(), 1)
            self.assert_code("JOURNAL_INCOMPATIBLE", state.require_mutation_safe)
            with self.assertRaises(ManagerError) as error:
                with idle_box_lock(self.root / "locks", state, box.id):
                    self.fail("incompatible journal bypassed")
            self.assertEqual(error.exception.code, "JOURNAL_INCOMPATIBLE")
            state.connection.execute("UPDATE operations SET journal_version=1 WHERE id=?", (operation,))
            self.assert_code("RECOVERY_REQUIRED", state.require_box_idle, box.id)
            with self.assertRaises(ManagerError) as error:
                with idle_box_lock(self.root / "locks", state, box.id):
                    self.fail("pending durable operation bypassed")
            self.assertEqual(error.exception.code, "RECOVERY_REQUIRED")
            state.require_box_idle(new_id())
            state.connection.execute("UPDATE operations SET status='failed' WHERE id=?", (operation,))
            state.require_box_idle(box.id)
            with idle_box_lock(self.root / "locks", state, box.id):
                self.assertEqual(state.get_box(box.id), box)

    def test_unknown_schema_rejected_without_reinitialization(self):
        with State.open(self.root) as state:
            state.connection.execute("UPDATE schema_version SET version=99")
        with self.assertRaises(ManagerError) as cm:
            with State.open(self.root):
                self.fail("incompatible schema opened")
        self.assertEqual(cm.exception.code, "STATE_INCOMPATIBLE")
        with sqlite3.connect(self.root / "state.sqlite") as conn:
            self.assertEqual(conn.execute("SELECT version FROM schema_version").fetchone()[0], 99)

    def test_unsafe_state_path_rejected(self):
        with State.open(self.root):
            pass
        db = self.root / "state.sqlite"
        original = self.root / "original"
        db.rename(original)
        db.symlink_to(original)
        before = original.read_bytes()
        with self.assertRaises(ManagerError) as cm:
            with State.open(self.root):
                self.fail("symlink opened")
        self.assertEqual(cm.exception.code, "UNSAFE_STATE")
        self.assertEqual(original.read_bytes(), before)

    def test_nonblocking_lock_and_no_child_inheritance(self):
        with State.open(self.root):
            pass
        a, b = new_id(), new_id()
        directory = self.root / "locks"
        with box_locks(directory, [b, a, b]):
            with self.assertRaises(ManagerError) as cm:
                with box_locks(directory, [a]):
                    self.fail("second exclusive acquisition succeeded")
            self.assertEqual(cm.exception.code, "BOX_BUSY")
            with box_locks(directory, [new_id()]):
                pass
            result = subprocess.run(
                [sys.executable, "-c", "import os,sys; p=sys.argv[1]; "
                 "assert not any(os.path.realpath('/proc/self/fd/'+f)==p "
                 "for f in os.listdir('/proc/self/fd'))", str(directory / (a + ".lock"))],
                check=False, timeout=5, close_fds=False)
            self.assertEqual(result.returncode, 0)
        with box_locks(directory, [a, b]):
            pass

    def test_symlink_and_fifo_locks_rejected(self):
        with State.open(self.root):
            pass
        directory = self.root / "locks"
        for make in (lambda p: p.symlink_to("/dev/null"), lambda p: os.mkfifo(p, 0o600)):
            value = new_id()
            make(directory / (value + ".lock"))
            with self.assertRaises(ManagerError) as cm:
                with box_locks(directory, [value]):
                    self.fail("unsafe lock acquired")
            self.assertEqual(cm.exception.code, "UNSAFE_LOCK")


if __name__ == "__main__":
    unittest.main()


class StateSidecarTests(unittest.TestCase):
    def test_unlinked_journal_is_rechecked_without_weakening_other_checks(self):
        from types import SimpleNamespace
        from agybox.state import _verify_database_files
        import stat
        root = Path("/synthetic-state")
        valid = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=os.geteuid(), st_nlink=1)
        transient = SimpleNamespace(st_mode=valid.st_mode, st_uid=valid.st_uid, st_nlink=0)
        with patch.object(Path, "lstat", side_effect=[valid, transient, FileNotFoundError(), FileNotFoundError(), FileNotFoundError()]):
            _verify_database_files(root)
        with patch.object(Path, "lstat", return_value=transient):
            with self.assertRaises(ManagerError) as cm:
                _verify_database_files(root)
            self.assertEqual(cm.exception.code, "UNSAFE_STATE")
        with patch.object(Path, "lstat", side_effect=[valid] + [transient]*8):
            with self.assertRaises(ManagerError):
                _verify_database_files(root)
        unsafe = SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_uid=valid.st_uid, st_nlink=0)
        with patch.object(Path, "lstat", side_effect=[valid, unsafe]):
            with self.assertRaises(ManagerError):
                _verify_database_files(root)
