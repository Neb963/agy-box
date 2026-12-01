import importlib.util
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

root = Path(__file__).resolve().parents[1] / "integration"
def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, root / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

fixture = load("fedora_install_ci", "fedora_install_ci.py")
driver = load("pty_driver", "pty_driver.py")


class FedoraWaitTests(unittest.TestCase):
    def test_wait_retries_only_until_expected_tmux_value(self):
        terminal = driver.Terminal([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(terminal.close)
        results = [subprocess.TimeoutExpired("synthetic probe", 1),
                   SimpleNamespace(returncode=1, stdout=""),
                   SimpleNamespace(returncode=0, stdout="prefix\n"),
                   SimpleNamespace(returncode=0, stdout="root\n")]
        with patch.object(fixture, "docker", side_effect=results, create=True) as docker:
            fixture.wait_tmux(terminal, ["exec"], ["list-clients"], {"root"},
                              description="attach", timeout=8)
        self.assertEqual(docker.call_count, 4)
        self.assertTrue(all(0 < call.kwargs["timeout"] <= 10 and call.kwargs["check"] is False
                            for call in docker.call_args_list))

    def test_wait_fails_with_bounded_observation(self):
        terminal = driver.Terminal([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(terminal.close)
        with patch.object(fixture, "docker", return_value=SimpleNamespace(returncode=9, stdout="private canary"), create=True):
            with self.assertRaisesRegex(AssertionError, "PTY wait timed out: attach; last tmux probe: probe exit=9") as error:
                fixture.wait_tmux(terminal, ["exec"], ["list-clients"], {"root"}, description="attach", timeout=0.2)
        self.assertNotIn("private canary", str(error.exception))
