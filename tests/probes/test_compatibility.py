"""Local PTY-driver regressions; real Docker/tmux is a separate CI job."""
import importlib.util
from pathlib import Path
import sys
import unittest

spec = importlib.util.spec_from_file_location("compatibility", Path(__file__).with_name("compatibility.py"))
compatibility = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compatibility)


class TerminalTests(unittest.TestCase):
    def test_finish_drains_output_before_waiting(self):
        terminal = compatibility.Terminal([sys.executable, "-c", "import os; os.write(1, b'x' * 262144)"])
        try:
            terminal.finish()
            self.assertLessEqual(len(terminal.buffer), 65536)
            self.assertTrue(terminal.buffer.endswith(b"x"))
        finally:
            terminal.close()

    def test_nonzero_exit_is_failure(self):
        terminal = compatibility.Terminal([sys.executable, "-c", "raise SystemExit(7)"])
        try:
            with self.assertRaisesRegex(AssertionError, "exited unsuccessfully"):
                terminal.finish()
        finally:
            terminal.close()


if __name__ == "__main__":
    unittest.main()
