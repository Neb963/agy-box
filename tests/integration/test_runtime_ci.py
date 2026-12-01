"""Actual Docker/cgroup/UID lifecycle fixture on a disposable Ubuntu VM."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agybox.errors import ManagerError
from agybox.lifecycle import provision_box
from agybox.model import new_id
from agybox.runtime import (BOX_LABEL, MANAGED_LABEL, CAPABILITIES, GIB,
                           create_container, image_id, inspect_managed,
                           remove_stopped_container, require_memory_admission,
                           start_isolated, stop_container, verify_config)
from agybox.state import State


def command(*args, check=True, timeout=60):
    return subprocess.run(args, check=check, capture_output=True, text=True, timeout=timeout)


def docker(*args, check=True, timeout=60):
    return command("/usr/bin/docker", "--host", "unix:///var/run/docker.sock",
                   *args, check=check, timeout=timeout)


class RuntimeIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # No owner-host execution of this fixture; it restarts the test daemon.
        if (os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"):
            raise RuntimeError("Run this fixture only on a disposable GitHub-hosted VM.")
        cls.image = image_id(os.environ["AGYBOX_CI_IMAGE"])
        if docker("ps", "-aq").stdout.strip():
            raise RuntimeError("Expected an otherwise empty disposable Docker daemon.")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="agybox-ci-", dir="/var/lib")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "data"
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self.owned = []
        self.addCleanup(self.cleanup_containers)

    def cleanup_containers(self):
        for box in reversed(self.owned):
            result = docker("inspect", "--type=container", "--format",
                            "{{json .Config.Labels}}", box.container, check=False)
            if result.returncode:
                continue
            labels = json.loads(result.stdout)
            if labels.get(MANAGED_LABEL) == "true" and labels.get(BOX_LABEL) == box.id:
                docker("rm", "-f", box.container, check=False)

    def provision(self, state, name, relay):
        # Only the host-specific SELinux admission preflight is not applicable
        # to Ubuntu. Every Docker action and identity/config check is real.
        with patch("agybox.lifecycle.require_daemon_compatible"):
            box = provision_box(self.root, state, name, relay, self.image, cpus=2)
        self.owned.append(box)
        return box

    def exec(self, box, *args, root=False, check=True):
        return docker("exec", "--user", "0:0" if root else "1000:1000",
                      box.container, *args, check=check)

    def assert_package(self, box):
        self.assertEqual(self.exec(box, "/usr/bin/agybox-ci-package").stdout.strip(), "package-canary")

    def test_real_lifecycle_and_isolation(self):
        total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        require_memory_admission(total, [2*GIB], 2*GIB)
        with State.open(self.root) as state:
            a = self.provision(state, "Box A", "se-sto-wg-001")
            b = self.provision(state, "Box B", "se-sto-wg-002")
            self.assertEqual(state.pending_count(), 0)
            self.assertEqual(state.get_box(a.id), a)
            self.assertEqual(state.get_box(b.id), b)
            for box in (a, b):
                verify_config(self.root, box)
                self.assertEqual(inspect_managed(box), "created")
                start_isolated(self.root, box)
                start_isolated(self.root, box)  # idempotent
                self.assertEqual(inspect_managed(box), "running")
                self.assertEqual(self.exec(box, "id", "-u").stdout.strip(), "1000")
                self.exec(box, "sudo", "-n", "true")
                self.assertEqual(self.exec(box, "cat", "/sys/fs/cgroup/memory.max").stdout.strip(),
                                 str(2*GIB))
                self.assertEqual(self.exec(box, "cat", "/sys/fs/cgroup/memory.swap.max").stdout.strip(), "0")
                self.assertEqual(self.exec(box, "cat", "/sys/fs/cgroup/pids.max").stdout.strip(), "512")
                cpu = self.exec(box, "cat", "/sys/fs/cgroup/cpu.max").stdout.split()
                self.assertEqual(int(cpu[0]), 2 * int(cpu[1]))
                self.assertEqual(self.exec(box, "ip", "-o", "link", "show").stdout.count(": lo:"), 1)
                self.assertEqual(len(self.exec(box, "ip", "-o", "link", "show").stdout.splitlines()), 1)
                self.assertEqual(self.exec(box, "ip", "route", "show").stdout.strip(), "")
                self.assertNotEqual(self.exec(box, "ip", "route", "add", "198.51.100.0/24", "dev", "lo",
                                              root=True, check=False).returncode, 0)
                self.assertNotEqual(self.exec(box, "mount", "-t", "tmpfs", "tmpfs", "/mnt",
                                              root=True, check=False).returncode, 0)
                self.exec(box, "test", "!", "-e", "/var/run/docker.sock", root=True)
                self.exec(box, "test", "!", "-e", "/var/lib/agy-box", root=True)
            # The wrong manager record must not authorize a real container.
            with self.assertRaises(ManagerError) as cm:
                inspect_managed(replace(a, container=b.container))
            self.assertEqual(cm.exception.code, "UNMANAGED_RESOURCE")
            self.assertEqual(inspect_managed(b), "running")
            self.exec(a, "touch", "/home/agy/a-home", "/workspace/a-workspace")
            self.exec(b, "touch", "/home/agy/b-home", "/workspace/b-workspace")
            self.exec(b, "test", "!", "-e", "/workspace/a-workspace", root=True)
            self.exec(a, "test", "!", "-e", "/home/agy/b-home", root=True)
            # Verify native installed tools and record public package versions.
            for tool in ("git", "gh", "tmux", "python3", "node", "npm", "curl", "gcc", "dbus-daemon", "gnome-keyring-daemon"):
                result = self.exec(a, "/bin/sh", "-c", 'command -v "$1"', "probe", tool)
                self.assertTrue(result.stdout.startswith("/"), tool)
            print(self.exec(a, "cat", "/usr/share/agy-box/packages.tsv").stdout, end="")
            # A real offline apt installation into the container writable layer.
            package = Path(self.tmp.name) / "package"
            (package / "DEBIAN").mkdir(parents=True)
            (package / "usr/bin").mkdir(parents=True)
            (package / "DEBIAN/control").write_text(
                "Package: agybox-ci-package\nVersion: 1.0\nArchitecture: all\n"
                "Maintainer: CI Fixture <ci@example.invalid>\nDescription: synthetic package\n")
            executable = package / "usr/bin/agybox-ci-package"
            executable.write_text("#!/bin/sh\nprintf 'package-canary\\n'\n")
            executable.chmod(0o755)
            # dpkg-deb retains source modes: make package paths traversable.
            for directory in (package, package / "DEBIAN", package / "usr", package / "usr/bin"):
                directory.chmod(0o755)
            (package / "DEBIAN/control").chmod(0o644)
            deb = self.root / "boxes" / a.id / "workspace" / "fixture.deb"
            command("/usr/bin/dpkg-deb", "--build", "--root-owner-group", str(package), str(deb))
            deb.chmod(0o644)
            self.exec(a, "sudo", "-n", "apt-get", "install", "-y", "--no-install-recommends", "/workspace/fixture.deb")
            self.assert_package(a)
            stop_container(a)
            stop_container(a)  # idempotent
            start_isolated(self.root, a)
            self.assert_package(a)
            self.exec(a, "test", "-f", "/home/agy/a-home")
            self.exec(a, "test", "-f", "/workspace/a-workspace")
            docker("kill", a.container)
            start_isolated(self.root, a)
            self.assert_package(a)
            # Daemon restart only on the dedicated empty-at-entry VM, after
            # verifying that no unrelated container was introduced.
            self.assertEqual(set(docker("ps", "-aq", "--no-trunc").stdout.split()), {a.container, b.container})
            command("/usr/bin/systemctl", "restart", "docker", timeout=90)
            for box in (a, b):
                start_isolated(self.root, box)
            self.assert_package(a)
            self.exec(a, "test", "-f", "/home/agy/a-home")
            self.exec(b, "test", "-f", "/workspace/b-workspace")
            # Replacement-generation primitive: the stopped original survives.
            stop_container(a)
            replacement = create_container(self.root, a, new_id(), self.image)
            self.owned.append(replacement)
            self.assertEqual(inspect_managed(a), "exited")
            start_isolated(self.root, replacement)
            self.exec(replacement, "test", "-f", "/home/agy/a-home")
            self.exec(replacement, "test", "!", "-e", "/usr/bin/agybox-ci-package")
            stop_container(replacement)
            remove_stopped_container(replacement)
            start_isolated(self.root, a)
            self.assert_package(a)
            # Remove only a verified stopped container; B remains intact.
            stop_container(a)
            remove_stopped_container(a)
            self.assertEqual(inspect_managed(b), "running")
            self.exec(b, "test", "-f", "/workspace/b-workspace")
            print("PASS: real Docker image, exact isolation settings, sudo/apt, actual cgroups, distinct data, restart persistence and replacement generation")

    def test_failed_create_retains_intent_and_private_paths(self):
        with State.open(self.root) as state:
            with patch("agybox.lifecycle.require_daemon_compatible"), patch(
                    "agybox.lifecycle.create_container",
                    side_effect=ManagerError("RUNTIME_COMMAND_FAILED", "synthetic failure")):
                with self.assertRaises(ManagerError):
                    provision_box(self.root, state, "Interrupted", "se-sto-wg-001", self.image, cpus=2)
            box, = state.boxes()
            self.assertIsNone(box.container)
            self.assertEqual(state.pending_count(), 1)
            row = state.connection.execute("SELECT status FROM operations").fetchone()
            self.assertEqual(row[0], "recovery_required")
            self.assertTrue((self.root / "boxes" / box.id / "home").is_dir())
            with self.assertRaises(ManagerError):
                state.require_box_idle(box.id)
            print("PASS: durable create intent retained on injected runtime failure")
