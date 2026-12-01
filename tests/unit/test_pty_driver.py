"""Real local PTY regressions for the Fedora integration harness."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import time
import unittest

path = Path(__file__).resolve().parents[1] / "integration" / "pty_driver.py"
spec = importlib.util.spec_from_file_location("pty_driver", path)
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


class TerminalTests(unittest.TestCase):
    def child(self, code, *args):
        terminal = driver.Terminal([sys.executable, "-u", "-c", code, *args])
        self.addCleanup(terminal.close)
        return terminal

    def test_wait_drains_output_before_readiness(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "ready"
            terminal = self.child(
                "import os, sys, time; from pathlib import Path; "
                "os.write(1, b'x'*524288); Path(sys.argv[1]).touch(); time.sleep(30)", str(marker))
            terminal.wait_until(lambda remaining: marker.exists(), description="synthetic readiness",
                                timeout=5, interval=0.05)
            self.assertTrue(marker.exists())
            self.assertTrue(terminal.buffer.endswith(b"x" * 1024))
            self.assertLessEqual(len(terminal.buffer), 65536)

    def test_wait_reports_early_exit_and_output(self):
        terminal = self.child("import sys; print('synthetic failure', flush=True); sys.exit(7)")
        start = time.monotonic()
        with self.assertRaisesRegex(AssertionError, "exited before synthetic readiness: exit=7"):
            terminal.wait_until(lambda remaining: False, description="synthetic readiness", timeout=5)
        self.assertLess(time.monotonic() - start, 4)
        self.assertIn(b"synthetic failure", terminal.buffer)
        self.assertEqual(terminal.exitcode, 7)
        self.assertIsNone(terminal.pid)

    def test_wait_timeout_does_not_turn_failure_into_success(self):
        terminal = self.child("import time; time.sleep(30)")
        with self.assertRaisesRegex(AssertionError, "PTY wait timed out: never ready"):
            terminal.wait_until(lambda remaining: False, description="never ready", timeout=0.2, interval=0.05)
        self.assertIsNone(terminal.poll())

    def test_marker_before_successful_exit(self):
        terminal = self.child("print('synthetic-marker', flush=True)")
        terminal.expect(b"synthetic-marker", timeout=5)
        terminal.finish(timeout=5)
        self.assertEqual(terminal.exitcode, 0)

    def test_finish_drains_and_reports_nonzero_exit(self):
        terminal = self.child("import os,sys; os.write(1,b'x'*524288); print('final-tail'); sys.exit(9)")
        with self.assertRaisesRegex(AssertionError, "exited unsuccessfully: exit=9"):
            terminal.finish(timeout=5)
        self.assertIn(b"final-tail", terminal.buffer)

    def test_exec_failure_does_not_continue_parent_test_process(self):
        terminal = driver.Terminal(["/nonexistent-agybox-ci-terminal"])
        self.addCleanup(terminal.close)
        with self.assertRaisesRegex(AssertionError, "exited before attach: exit=127"):
            terminal.wait_until(lambda remaining: False, description="attach", timeout=5)
        self.assertIn(b"Synthetic PTY exec failed", terminal.buffer)
