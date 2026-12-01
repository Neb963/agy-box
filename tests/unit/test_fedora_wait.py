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

    def test_attachment_waits_for_raw_mode_and_redraw(self):
        # Real PTY child models a client registered before the outer tty
        # switches to raw input and the terminal redraw has been delivered.
        terminal = driver.Terminal([sys.executable, "-u", "-c",
            "import os,time,tty; print('registered',flush=True); time.sleep(.2); "
            "tty.setraw(0); time.sleep(.2); os.write(1,b'[fresh-redraw]'); time.sleep(30)"])
        self.addCleanup(terminal.close)
        observations = []
        def ready(*args, **kwargs):
            observations.append((terminal.input_ready(), b"[fresh-redraw]" in terminal.buffer))
            return SimpleNamespace(returncode=0, stdout="root\n")
        with patch.object(fixture, "docker", side_effect=ready, create=True):
            fixture.wait_tmux(terminal, ["exec"], ["list-clients"], {"root"},
                              description="reattach", timeout=5, marker=b"[fresh-redraw]")
        self.assertEqual(observations, [(True, True)])

    def test_foreground_parser_rejects_marker_only_and_unrelated_sleep(self):
        self.assertEqual(fixture.foreground_state("11 1 11 11 Ss bash\n", 11), "shell")
        self.assertEqual(fixture.foreground_state("11 1 11 11 Ss bash\n12 11 12 11 S sleep\n", 11), "other-foreground")
        self.assertEqual(fixture.foreground_state("11 1 11 12 Ss bash\n12 11 12 12 S+ sleep\n", 11), "sleep")
        self.assertEqual(fixture.foreground_state("11 1 11 12 Ss bash\n12 99 12 12 S+ sleep\n", 11), "other-foreground")
        self.assertEqual(fixture.foreground_state("11 1 11 -1 Ss bash\n", 11), "no-controlling-tty")
        self.assertEqual(fixture.foreground_state("11 1 11 11 Z bash\n", 11), "shell-missing")

    def test_real_bash_foreground_sigint_then_same_shell(self):
        terminal = driver.Terminal(["/bin/bash", "--noprofile", "--norc", "-i"])
        self.addCleanup(terminal.close)
        shell_pid = terminal.pid
        box = SimpleNamespace(container="synthetic-local-pty")
        def local_ps(*args, **kwargs):
            self.assertEqual(args[-3:], ("/usr/bin/ps", "-eo", "pid=,ppid=,pgid=,tpgid=,stat=,comm="))
            return subprocess.run(args[-3:], capture_output=True, text=True, timeout=kwargs["timeout"])
        with patch.object(fixture, "docker", side_effect=local_ps, create=True):
            terminal.expect(b"bash-", timeout=5)
            terminal.send(b"export AGYBOX_PTY_TEST=persisted; unset PROMPT_COMMAND; PS1='[agy-ci-''ready] '\n")
            terminal.expect(b"[agy-ci-ready] ", timeout=5)
            fixture.wait_foreground(terminal, box, shell_pid, "shell", description="initial shell", timeout=5)
            # A preceding marker does not establish ownership by sleep.
            terminal.send(b"printf '[%s]\\n' before; read -r ignored; sleep 300 && printf '[%s]\\n' unwanted\n")
            terminal.expect(b"[before]", timeout=5)
            self.assertNotEqual(fixture.foreground_state(local_ps("/usr/bin/ps", "-eo", "pid=,ppid=,pgid=,tpgid=,stat=,comm=", timeout=1).stdout, shell_pid), "sleep")
            terminal.send(b"continue\n")
            fixture.wait_foreground(terminal, box, shell_pid, "sleep", description="actual foreground sleep", timeout=8)
            terminal.send(b"\x03")
            fixture.wait_foreground(terminal, box, shell_pid, "shell", description="SIGINT returned control", timeout=5)
            terminal.expect(b"[agy-ci-ready] ", timeout=5)
            terminal.send(b"printf '[%s:%s:%s:%s]\\n' agy-ci-retained \"$$\" \"$?\" \"$AGYBOX_PTY_TEST\"\n")
            terminal.expect(f"[agy-ci-retained:{shell_pid}:130:persisted]".encode(), timeout=5)
            self.assertNotIn(b"[unwanted]", terminal.buffer)
            terminal.expect(b"[agy-ci-ready] ", timeout=5)
            terminal.send(b"exit\n")
            terminal.finish(timeout=5)
