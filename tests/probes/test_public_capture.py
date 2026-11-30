import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("capture", Path(__file__).with_name("public_capture.py"))
capture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capture)


class CaptureTests(unittest.TestCase):
    def test_connection_redaction_retains_schema(self):
        source = {"ip": "203.0.113.42", "city": "private-city", "latitude": 51.25,
                  "asn": 1234, "mullvad_exit_ip": False, "mullvad_exit_ip_hostname": None,
                  "nested": [{"label": "private-label", "flag": True}]}
        result = capture.sanitize(source)
        self.assertEqual(set(source), set(result))
        self.assertEqual(result["ip"], "192.0.2.1")
        self.assertEqual(result["city"], "<redacted>")
        self.assertIs(result["mullvad_exit_ip"], False)
        self.assertIsNone(result["mullvad_exit_ip_hostname"])
        self.assertIs(type(result["latitude"]), float)
        self.assertIs(type(result["asn"]), int)
        self.assertEqual(result["nested"], [{"label": "<redacted>", "flag": True}])
        self.assertEqual(source["city"], "private-city")

    def test_ipv6(self):
        self.assertEqual(capture.sanitize({"ip": "2001:db8::7"})["ip"], "2001:db8::1")

    def test_unsafe_hostname_redacted(self):
        self.assertEqual(capture.sanitize({"mullvad_exit_ip_hostname": "unsafe\ntext"})["mullvad_exit_ip_hostname"], "<redacted>")

    def test_sample_is_not_a_fabricated_fixture(self):
        self.assertEqual(capture.sample([1, 2, 3]), {"count": 3, "first": [1, 2]})

    def test_redirect_rejected(self):
        with self.assertRaises(ValueError):
            capture.NoRedirect().redirect_request(None, None, 302, "", {}, "http://example.invalid")


if __name__ == "__main__":
    unittest.main()
