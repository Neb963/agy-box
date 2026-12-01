"""Real flock contention: retry admission only, never a protected body."""
from pathlib import Path
from threading import Event, Thread
import tempfile
import time
import unittest
from unittest.mock import Mock

from agybox.errors import ManagerError
from agybox.locking import admission_lock, box_locks, idle_box_lock
from agybox.model import new_id


class IdleBoxLockTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.value = new_id()
        self.state = Mock()

    def test_short_contention_waits_and_keeps_exclusive_lock(self):
        retried, entered = Event(), Event()
        failures = []
        checks = []
        def idle(value):
            checks.append(value)
            if len(checks) == 2:
                retried.set()
        self.state.require_box_idle.side_effect = idle
        def attach():
            try:
                with idle_box_lock(self.directory, self.state, self.value, timeout=3):
                    # Even while waiting is allowed, the operation stays exclusive.
                    with self.assertRaises(ManagerError) as error:
                        with box_locks(self.directory, [self.value]):
                            self.fail("second exclusive lock acquired")
                    self.assertEqual(error.exception.code, "BOX_BUSY")
                    entered.set()
            except Exception as error:
                failures.append(error)
        with box_locks(self.directory, [self.value]):
            thread = Thread(target=attach)
            thread.start()
            self.assertTrue(retried.wait(2), "did not observe real contention")
            self.assertFalse(entered.is_set())
            with box_locks(self.directory, [new_id()]):
                pass
        thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertFalse(failures, failures)
        self.assertTrue(entered.is_set())
        self.assertGreaterEqual(len(checks), 3)  # includes the post-acquisition check

    def test_persistent_contention_is_bounded(self):
        with box_locks(self.directory, [self.value]):
            started = time.monotonic()
            with self.assertRaises(ManagerError) as error:
                with idle_box_lock(self.directory, self.state, self.value, timeout=0.15):
                    self.fail("acquired held lock")
            self.assertEqual(error.exception.code, "BOX_BUSY")
            self.assertLess(time.monotonic() - started, 2)

    def test_pending_operation_during_wait_is_not_retried(self):
        self.state.require_box_idle.side_effect = [None, ManagerError("RECOVERY_REQUIRED", "pending")]
        with box_locks(self.directory, [self.value]):
            with self.assertRaises(ManagerError) as error:
                with idle_box_lock(self.directory, self.state, self.value, timeout=2):
                    self.fail("pending operation bypassed")
        self.assertEqual(error.exception.code, "RECOVERY_REQUIRED")
        self.assertEqual(self.state.require_box_idle.call_count, 2)

    def test_durable_state_rechecked_under_lock(self):
        self.state.require_box_idle.side_effect = [None, ManagerError("RECOVERY_REQUIRED", "pending")]
        with self.assertRaises(ManagerError) as error:
            with idle_box_lock(self.directory, self.state, self.value):
                self.fail("post-acquisition check bypassed")
        self.assertEqual(error.exception.code, "RECOVERY_REQUIRED")
        with box_locks(self.directory, [self.value]):
            pass  # failure released the acquired lock

    def test_body_failure_is_never_replayed(self):
        with self.assertRaises(ManagerError) as error:
            with idle_box_lock(self.directory, self.state, self.value):
                raise ManagerError("BOX_BUSY", "body conflict")
        self.assertEqual(error.exception.message, "body conflict")
        self.assertEqual(self.state.require_box_idle.call_count, 2)
        with box_locks(self.directory, [self.value]):
            pass

    def test_unsafe_inode_fails_without_retry(self):
        (self.directory / (self.value + ".lock")).symlink_to("/dev/null")
        with self.assertRaises(ManagerError) as error:
            with idle_box_lock(self.directory, self.state, self.value):
                self.fail("unsafe lock acquired")
        self.assertEqual(error.exception.code, "UNSAFE_LOCK")
        self.state.require_box_idle.assert_called_once_with(self.value)

    def test_only_state_open_uses_bounded_admission_wait(self):
        entered, started = Event(), Event()
        failures = []
        def open_state():
            try:
                started.set()
                with admission_lock(self.directory, wait=3):
                    entered.set()
            except Exception as error:
                failures.append(error)
        with admission_lock(self.directory):
            thread = Thread(target=open_state)
            thread.start()
            self.assertTrue(started.wait(2))
            with self.assertRaises(ManagerError) as error:
                with admission_lock(self.directory):
                    self.fail("mutating admission lock blocked or succeeded")
            self.assertEqual(error.exception.code, "BOX_BUSY")
            self.assertIn("admission lock", error.exception.message)
            self.assertFalse(entered.wait(0.15))
            with self.assertRaises(ManagerError) as error:
                with admission_lock(self.directory, wait=0.15):
                    self.fail("bounded admission lock succeeded while held")
            self.assertEqual(error.exception.code, "BOX_BUSY")
        thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertFalse(failures, failures)
        self.assertTrue(entered.is_set())
