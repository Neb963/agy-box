import unittest
from unittest.mock import patch
from pathlib import Path
from agybox.agy_install import version, install
from agybox.model import Box
from agybox.errors import ManagerError

class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.box = Box("12345678-1234-4abc-8123-123456789abc", "test", "test-relay", container="a"*64)

    @patch("agybox.agy_install.require_daemon_compatible")
    @patch("agybox.agy_install.inspect_managed", return_value="running")
    @patch("agybox.agy_install._docker_output", return_value=b"agy 1.2.3\n")
    def test_version(self, docker, inspect, daemon):
        self.assertEqual(version(self.box), {"version": "1.2.3"})
        self.assertIn("1000:1000", docker.call_args.args[0])
        docker.return_value = b"secret-looking arbitrary text"
        self.assertEqual(version(self.box), {"version": "Unrecognized"})

    @patch("agybox.agy_install.require_daemon_compatible")
    @patch("agybox.agy_install._observe_locked")
    def test_unverified_install_rejected(self, observe, daemon):
        from unittest.mock import Mock
        state = Mock()
        state.get_box.return_value = self.box
        observe.return_value.status = "Offline"
        with self.assertRaises(ManagerError) as ctx:
            install(Path("/unused"), state, self.box.id)
        self.assertEqual(ctx.exception.code, "VPN_NOT_VERIFIED")


class VersionEvidenceTests(unittest.TestCase):
    def test_last_observed_is_generation_bound_and_normalized(self):
        from agybox.agy_install import cached_version, observe_version
        from agybox.model import Box, new_id
        from agybox.state import State
        from dataclasses import replace
        from tempfile import TemporaryDirectory
        from pathlib import Path
        box = Box(new_id(), "Source", "se-sto-wg-001", container="a"*64)
        with TemporaryDirectory() as tmp, State.open(Path(tmp)) as state:
            with patch("agybox.agy_install.inspect_managed", return_value="running"), patch("agybox.agy_install.version", return_value={"version": "1.2.3"}):
                self.assertFalse(observe_version(state, box)["last_observed"])
            self.assertEqual(cached_version(state, box), "1.2.3")
            self.assertIsNone(cached_version(state, replace(box, container="b"*64)))
            with patch("agybox.agy_install.inspect_managed", return_value="exited"):
                self.assertEqual(observe_version(state, box), {"version": "1.2.3", "last_observed": True})
            with patch("agybox.agy_install.inspect_managed", return_value="running"), patch("agybox.agy_install.version", return_value={"version": "invalid\nsecret"}):
                observe_version(state, box)
            self.assertIsNone(cached_version(state, box))
