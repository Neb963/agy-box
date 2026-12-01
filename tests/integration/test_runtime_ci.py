"""Actual Docker/cgroup/UID lifecycle fixture on a disposable Ubuntu VM."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import signal
import tempfile
import unittest
from unittest.mock import patch

from agybox.auth import ADDRESS, ensure_authentication, read_unlock_secret, secret_path
from agybox.errors import ManagerError
from agybox.locking import box_locks
from agybox.lifecycle import provision_box
from agybox.model import new_id
from agybox.runtime import (BOX_LABEL, MANAGED_LABEL, CAPABILITIES, GIB,
                           create_container, image_id, inspect_managed,
                           remove_stopped_container, require_memory_admission,
                           start_isolated, stop_container, verify_config)
from agybox.state import State


def command(*args, check=True, timeout=60, data=None):
    return subprocess.run(args, check=check, capture_output=True, text=True, timeout=timeout, input=data)


def docker(*args, check=True, timeout=60, data=None):
    return command("/usr/bin/docker", "--host", "unix:///var/run/docker.sock",
                   *args, check=check, timeout=timeout, data=data)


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

    def _deletion_fixture(self):
        with State.open(self.root) as state:
            a = self.provision(state, "Delete candidate", "se-sto-wg-001")
            b = self.provision(state, "Unrelated", "se-sto-wg-002")
        for box in (a, b):
            start_isolated(self.root, box)
            self.exec(box, "sh", "-c", "printf 'workspace canary' > /workspace/value")
        self.exec(a, "sh", "-c", "printf 'private canary' > /home/agy/value; ln -s /usr/bin /home/agy/absolute-link")
        stop_container(a)
        return a, b

    def _assert_deleted(self, a, b, operation, original, unlock):
        from agybox.runtime import registered_presence
        backup = self.root / "backups" / operation / "box"
        self.assertEqual(backup.stat().st_ino, original)
        self.assertEqual((backup / "home/value").read_text(), "private canary")
        self.assertEqual(os.readlink(backup / "home/absolute-link"), "/usr/bin")
        self.assertEqual((backup / "workspace/value").read_text(), "workspace canary")
        self.assertEqual(read_unlock_secret(self.root, a.id), unlock)
        self.assertFalse((self.root / "boxes" / a.id).exists())
        self.assertEqual(registered_presence(a), "absent")
        self.assertEqual(self.exec(b, "cat", "/workspace/value").stdout, "workspace canary")
        with State.open(self.root) as state:
            self.assertEqual(state.boxes(), [b])
            self.assertEqual(state.pending_count(), 0)

    def test_protected_delete(self):
        from agybox.deletion import delete_box
        a, b = self._deletion_fixture()
        original = (self.root / "boxes" / a.id).stat().st_ino
        unlock = read_unlock_secret(self.root, a.id)
        with State.open(self.root) as state:
            with self.assertRaises(ManagerError):
                delete_box(self.root, state, a.id, confirmed=False)
            with self.assertRaises(ManagerError):
                delete_box(self.root, state, b.id, confirmed=True)
            self.assertEqual(state.pending_count(), 0)
            result = delete_box(self.root, state, a.id, confirmed=True)
        self._assert_deleted(a, b, result["backup"], original, unlock)

    def _kill_delete(self, step, *, committed):
        from agybox.deletion import delete_box, recover_delete
        a, b = self._deletion_fixture()
        original = (self.root / "boxes" / a.id).stat().st_ino
        unlock = read_unlock_secret(self.root, a.id)
        pid = os.fork()
        if pid == 0:
            def boundary(name):
                if name == step:
                    os.kill(os.getpid(), signal.SIGKILL)
            try:
                with State.open(self.root) as state:
                    delete_box(self.root, state, a.id, confirmed=True, boundary=boundary)
            except BaseException:
                os._exit(11)
            os._exit(12)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFSIGNALED(status), f"Deletion did not reach {step}: {status}")
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
        with State.open(self.root) as state, box_locks(self.root / "locks", [a.id]):
            operation = state.connection.execute(
                "SELECT id FROM operations WHERE kind='delete'").fetchone()[0]
            expected = "committed" if committed else "rolled_back"
            self.assertEqual(recover_delete(self.root, state, operation), expected)
            self.assertEqual(recover_delete(self.root, state, operation), expected)
        if committed:
            self._assert_deleted(a, b, operation, original, unlock)
        else:
            path = self.root / "boxes" / a.id
            self.assertEqual(path.stat().st_ino, original)
            self.assertEqual((path / "home/value").read_text(), "private canary")
            self.assertEqual(read_unlock_secret(self.root, a.id), unlock)
            self.assertFalse((self.root / "backups" / operation / "box").exists())
            self.assertIn(inspect_managed(a), ("created", "exited"))
            self.assertEqual(inspect_managed(b), "running")
            with State.open(self.root) as state:
                self.assertEqual(state.get_box(a.id), a)
                self.assertEqual(state.pending_count(), 0)

    def test_delete_crash_during_probe(self):
        self._kill_delete("delete-probe-in-boxes", committed=False)

    def test_delete_crash_after_archive(self):
        self._kill_delete("delete-archived", committed=False)

    def test_delete_crash_before_runtime_removal(self):
        self._kill_delete("delete-retiring", committed=True)

    def test_delete_crash_after_runtime_removal(self):
        self._kill_delete("delete-runtime-removed", committed=True)

    def _rebuild_fixture(self):
        with State.open(self.root) as state:
            old = self.provision(state, "Rebuild candidate", "se-sto-wg-001")
        start_isolated(self.root, old)
        self.auth_ready(old)
        self.exec(old, "sh", "-c", "printf original > /workspace/value; ln -s /usr/bin /home/agy/absolute-link")
        self.exec(old, "sh", "-c", "printf package-layer > /usr/local/bin/rebuild-fixture", root=True)
        docker("exec", "-i", "--user", "1000:1000", "-e", "DBUS_SESSION_BUS_ADDRESS=" + ADDRESS,
               "-e", "XDG_RUNTIME_DIR=/run/agy-box", old.container,
               "/usr/bin/secret-tool", "store", "--label=synthetic-rebuild", "agybox-ci", "rebuild",
               data="synthetic-rebuild-keyring")
        stop_container(old)
        return old

    def _check_rebuild(self, old, result, original, unlock, *, committed):
        from agybox.runtime import registered_presence
        with State.open(self.root) as state:
            current = state.get_box(old.id)
            self.assertEqual(state.pending_count(), 0)
            self.assertEqual(state.connection.execute("SELECT count(*) FROM runtime_reservations").fetchone()[0], 0)
        self.assertEqual(read_unlock_secret(self.root, old.id), unlock)
        root = self.root / "boxes" / old.id
        self.assertEqual((root / "workspace/value").read_text(), "original")
        self.assertEqual(os.readlink(root / "home/absolute-link"), "/usr/bin")
        if committed:
            self.assertNotEqual(current.container, old.container)
            self.owned.append(current)
            self.assertNotEqual(root.stat().st_ino, original)
            self.assertEqual((self.root / "backups" / result / "box").stat().st_ino, original)
            self.assertNotEqual(docker("inspect", old.container, check=False).returncode, 0)
        else:
            self.assertEqual(current, old)
            self.assertEqual(root.stat().st_ino, original)
            self.assertFalse((self.root / "backups" / result / "box").exists())
            self.assertFalse((root / "workspace/candidate-only").exists())
        self.assertIn(registered_presence(current), ("created", "exited"))
        start_isolated(self.root, current)
        self.auth_ready(current)
        lookup = docker("exec", "--user", "1000:1000", "-e", "DBUS_SESSION_BUS_ADDRESS=" + ADDRESS,
                        "-e", "XDG_RUNTIME_DIR=/run/agy-box", current.container,
                        "/usr/bin/secret-tool", "lookup", "agybox-ci", "rebuild")
        self.assertEqual(lookup.stdout.strip(), "synthetic-rebuild-keyring")
        exists = self.exec(current, "test", "-e", "/usr/local/bin/rebuild-fixture", check=False)
        self.assertEqual(exists.returncode == 0, not committed)
        stop_container(current)

    def test_rebuild_preserves_private_data_and_resets_layer(self):
        from agybox.rebuild import rebuild_box
        old = self._rebuild_fixture()
        original = (self.root / "boxes" / old.id).stat().st_ino
        unlock = read_unlock_secret(self.root, old.id)
        with State.open(self.root) as state, patch("agybox.rebuild.require_daemon_compatible"):
            result = rebuild_box(self.root, state, old.id, self.image, confirmed=True)
            self.owned.append(state.get_box(old.id))
        self._check_rebuild(old, result["backup"], original, unlock, committed=True)

    def _kill_rebuild(self, step, *, committed):
        from agybox.rebuild import rebuild_box, recover_rebuild
        old = self._rebuild_fixture()
        original = (self.root / "boxes" / old.id).stat().st_ino
        unlock = read_unlock_secret(self.root, old.id)
        pid = os.fork()
        if pid == 0:
            def boundary(name):
                if name == step:
                    if step == "rebuild-candidate-running":
                        # The actual replacement writes after the original
                        # directory was archived. Recovery must restore old.
                        values = docker("ps", "-q", "--no-trunc", "--filter", "label=" + BOX_LABEL + "=" + old.id).stdout.split()
                        if len(values) != 1:
                            os._exit(13)
                        docker("exec", "--user", "1000:1000", values[0], "touch", "/workspace/candidate-only")
                    os.kill(os.getpid(), signal.SIGKILL)
            try:
                with State.open(self.root) as state, patch("agybox.rebuild.require_daemon_compatible"):
                    rebuild_box(self.root, state, old.id, self.image, confirmed=True, boundary=boundary)
            except BaseException:
                os._exit(11)
            os._exit(12)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFSIGNALED(status), f"Rebuild did not reach {step}: {status}")
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
        # Track exact fixture-owned generations even if recovery asserts.
        for value in docker("ps", "-aq", "--no-trunc", "--filter", "label=" + BOX_LABEL + "=" + old.id).stdout.split():
            candidate = replace(old, container=value)
            if candidate not in self.owned:
                self.owned.append(candidate)
        with State.open(self.root) as state, box_locks(self.root / "locks", [old.id]):
            op = state.connection.execute("SELECT id FROM operations WHERE kind='rebuild'").fetchone()[0]
            expected = "committed" if committed else "rolled_back"
            self.assertEqual(recover_rebuild(self.root, state, op), expected)
            self.assertEqual(recover_rebuild(self.root, state, op), expected)
        self._check_rebuild(old, op, original, unlock, committed=committed)

    def test_rebuild_crash_after_original_archive(self):
        self._kill_rebuild("rebuild-original-backed-up", committed=False)

    def test_rebuild_crash_after_candidate_write(self):
        self._kill_rebuild("rebuild-candidate-running", committed=False)

    def test_rebuild_crash_after_retirement_decision(self):
        self._kill_rebuild("rebuild-retiring", committed=True)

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

    def auth_ready(self, box):
        with box_locks(self.root / "locks", [box.id]):
            return ensure_authentication(self.root, box)

    def keyring_digests(self, box):
        directory = self.root / "boxes" / box.id / "home/.local/share/keyrings"
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.iterdir()}

    def test_native_keyring_boot_reuse_and_failure(self):
        with State.open(self.root) as state:
            box = self.provision(state, "Authentication fixture", "se-sto-wg-001")
            other = self.provision(state, "Other box", "se-sto-wg-002")
            unlock = read_unlock_secret(self.root, box.id)
            self.assertTrue(unlock != read_unlock_secret(self.root, other.id))
            self.assertTrue(unlock not in (self.root / "state.sqlite").read_bytes())
            start_isolated(self.root, box)
            self.assertEqual(self.auth_ready(box), ADDRESS)
            marker = self.exec(box, "cat", "/run/agy-box/session.json").stdout
            self.assertEqual(self.auth_ready(box), ADDRESS)
            self.assertEqual(self.exec(box, "cat", "/run/agy-box/session.json").stdout, marker)
            self.exec(box, "test", "!", "-e", "/var/lib/agy-box/secrets", root=True)
            self.assertEqual(self.exec(box, "stat", "-c", "%u:%g %a", "/run/agy-box").stdout.strip(),
                             "1000:1000 700")
            def secret_tool(*args, data=None):
                return docker("exec", "-i", "--user", "1000:1000",
                              "-e", "DBUS_SESSION_BUS_ADDRESS=" + ADDRESS,
                              "-e", "XDG_RUNTIME_DIR=/run/agy-box",
                              box.container, "/usr/bin/secret-tool", *args, data=data)
            secret_tool("store", "--label=synthetic-ci", "agybox-ci", "canary",
                        data="synthetic-keyring-canary")
            for _ in range(2):
                self.assertTrue(secret_tool("lookup", "agybox-ci", "canary").stdout.strip()
                                == "synthetic-keyring-canary")
            stop_container(box)
            before = self.keyring_digests(box)
            self.assertTrue(bool(before))
            start_isolated(self.root, box)
            self.assertEqual(self.auth_ready(box), ADDRESS)
            self.assertTrue(secret_tool("lookup", "agybox-ci", "canary").stdout.strip()
                            == "synthetic-keyring-canary")
            # Fresh boot with wrong secret must not replace the old collection.
            stop_container(box)
            before = self.keyring_digests(box)
            path = secret_path(self.root, box.id)
            wrong = b"0" * 64 if unlock != b"0" * 64 else b"1" * 64
            path.write_bytes(wrong)
            start_isolated(self.root, box)
            with self.assertRaises(ManagerError) as cm:
                self.auth_ready(box)
            self.assertEqual(cm.exception.code, "AUTH_UNAVAILABLE")
            stop_container(box)
            self.assertEqual(self.keyring_digests(box), before)
            # Missing secret is rejected before native initialization.
            saved = path.with_name(path.name + ".fixture-saved")
            path.rename(saved)
            start_isolated(self.root, box)
            with self.assertRaises(ManagerError) as cm:
                self.auth_ready(box)
            self.assertEqual(cm.exception.code, "AUTH_SECRET_MISSING")
            self.assertFalse(path.exists())
            stop_container(box)
            self.assertEqual(self.keyring_digests(box), before)
            saved.rename(path)
            path.write_bytes(unlock)
            start_isolated(self.root, box)
            self.assertEqual(self.auth_ready(box), ADDRESS)
            self.assertTrue(secret_tool("lookup", "agybox-ci", "canary").stdout.strip()
                            == "synthetic-keyring-canary")
            print("PASS: real production private keyring, reused native services, separate attachment processes, restart persistence and non-destructive wrong/missing-secret rejection")

    def _interrupt_creation(self, step):
        from agybox.lifecycle import recover_creation
        identifier = new_id()
        with State.open(self.root):
            pass
        pid = os.fork()
        if pid == 0:
            def boundary(name):
                if name == step:
                    os.kill(os.getpid(), signal.SIGKILL)
            try:
                with State.open(self.root) as state, patch("agybox.lifecycle.require_daemon_compatible"):
                    provision_box(self.root, state, "Interrupted", "se-sto-wg-001", self.image,
                                  cpus=2, identifier=identifier, boundary=boundary)
            except BaseException:
                os._exit(11)
            os._exit(12)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFSIGNALED(status), f"Create did not reach {step}: {status}")
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
        with State.open(self.root) as state, box_locks(self.root / "locks", [identifier]):
            box = state.get_box(identifier)
            for value in docker("ps", "-aq", "--no-trunc", "--filter", "label=" + BOX_LABEL + "=" + identifier).stdout.split():
                self.owned.append(replace(box, container=value))
            operation = state.connection.execute("SELECT id FROM operations WHERE kind='create'").fetchone()[0]
            if step == "create-docker-pending":
                with self.assertRaises(ManagerError) as failure:
                    recover_creation(self.root, state, operation)
                self.assertEqual(failure.exception.code, "RECOVERY_REQUIRED")
                self.assertEqual(state.pending_count(), 1)
                self.assertIsNone(state.get_box(identifier).container)
            else:
                expected = "committed" if step == "create-candidate-verified" else "failed"
                self.assertEqual(recover_creation(self.root, state, operation), expected)
                self.assertEqual(state.pending_count(), 0)
        return identifier

    def test_create_recovery_before_submission_and_explicit_retry(self):
        from agybox.lifecycle import retry_provision
        identifier = self._interrupt_creation("create-private-prepared")
        unlock = read_unlock_secret(self.root, identifier)
        with State.open(self.root) as state, patch("agybox.lifecycle.require_daemon_compatible"):
            result = retry_provision(self.root, state, identifier, self.image)
            self.owned.append(result)
            self.assertEqual(read_unlock_secret(self.root, identifier), unlock)
            self.assertEqual(state.get_box(identifier), result)
            self.assertEqual(state.pending_count(), 0)
            self.assertEqual(inspect_managed(result), "created")

    def test_create_recovery_adopts_only_exact_verified_candidate(self):
        identifier = self._interrupt_creation("create-candidate-verified")
        with State.open(self.root) as state:
            result = state.get_box(identifier)
            self.assertEqual(inspect_managed(result), "created")
            self.assertEqual(state.pending_count(), 0)
            self.assertEqual(len(self.owned), 1)
            self.assertEqual(self.owned[0], result)

    def test_create_uncertain_same_boot_submission_stays_blocked(self):
        self._interrupt_creation("create-docker-pending")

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
