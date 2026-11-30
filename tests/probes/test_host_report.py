import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("host_report", Path(__file__).with_name("host_report.py"))
host_report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host_report)


class HostReportTests(unittest.TestCase):
    def test_invalid_path(self):
        for value in ("relative", "/tmp/../etc", "/tmp/new\nline", "/tmp/\x1bescape"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                host_report.storage_evidence(value)

    def test_missing_path_reads_ancestor_without_creating_it(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(host_report, "command", return_value="ext4") as cmd:
            target = Path(directory) / "new" / "storage"
            result = host_report.storage_evidence(str(target))
            self.assertFalse(target.parent.exists())
            self.assertEqual(result["existing_ancestor"], directory)
            self.assertEqual(result["filesystem"], "ext4")
            self.assertFalse(result["requested_path_exists"])
            self.assertFalse(result["rename_domain_verified"])
            self.assertEqual(cmd.call_args.args[0][-1], str(Path(directory).resolve()))

    def test_file_and_dangling_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "file"
            file.touch()
            link = Path(directory) / "link"
            link.symlink_to(Path(directory) / "absent")
            for path in (file, link):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    host_report.storage_evidence(str(path))

    def test_hidden_mac_not_reported_disabled(self):
        with patch.object(host_report, "command", return_value=None), patch.object(host_report, "read_small", return_value=None):
            result = host_report.mac_evidence()
        self.assertEqual(result["selinux"], "unknown-or-not-visible")
        self.assertIsNone(result["apparmor_enabled"])
        self.assertIsNone(result["apparmor_profile_modes"])

    def test_report_never_approves_host(self):
        with patch.object(host_report, "storage_evidence", return_value={}), patch.object(host_report, "mac_evidence", return_value={}):
            result = host_report.report("/var/lib/agy-box")
        self.assertFalse(result["g1_resolved"])
        self.assertTrue(result["owner_must_confirm_this_is_target_host"])
        self.assertNotIn("hostname", result)
        self.assertNotIn("environment", result)


if __name__ == "__main__":
    unittest.main()
