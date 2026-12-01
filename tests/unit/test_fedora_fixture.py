"""Check the disposable guest fixture's bounded failure protocol."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "integration" / "fedora_install_ci.py"
spec = importlib.util.spec_from_file_location("fedora_install_ci", path)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class FedoraFixtureTests(unittest.TestCase):
    def test_extracts_only_error_code(self):
        stderr = "sudo warning\n" + json.dumps({"ok": False, "code": "UNSAFE_INSTALL",
                                                 "message": "synthetic-private-message"})
        self.assertEqual(fixture.helper_failure(stderr), {"ok": False, "code": "UNSAFE_INSTALL"})
        for value in ("bad code", "A"*65, None, 1):
            self.assertEqual(fixture.helper_failure(json.dumps({"ok": False, "code": value})),
                             {"ok": False, "code": "HELPER_PROTOCOL_FAILURE"})

    def test_guest_helper_failure_is_actionable_without_raw_output(self):
        result = SimpleNamespace(returncode=1, stderr=json.dumps({"ok": False, "code": "UNSAFE_INSTALL",
                                                                  "message": "synthetic-private-message"}))
        with patch.object(fixture, "owner", return_value=result) as owner:
            with self.assertRaisesRegex(AssertionError, r"Installed helper submit: exit=1, code=UNSAFE_INSTALL") as error:
                fixture.helper("submit", data={"fixture": True})
            self.assertNotIn("synthetic-private-message", str(error.exception))
            self.assertFalse(owner.call_args.kwargs["check"])
            self.assertEqual(fixture.helper("status", check=False), {"ok": False, "code": "UNSAFE_INSTALL"})
