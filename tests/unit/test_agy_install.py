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
