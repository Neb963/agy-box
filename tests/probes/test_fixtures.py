"""Checks frozen evidence integrity, not a production Mullvad parser."""
import base64
import hashlib
import ipaddress
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).parents[1] / "fixtures" / "mullvad"


class FixtureTests(unittest.TestCase):
    def test_provenance_hashes(self):
        provenance = json.loads((ROOT / "provenance.json").read_text())
        for name, key in (("relays-v2.json", "fixture_sha256"), ("connection-off-vpn.json", "stored_sha256")):
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), provenance[name][key])
                self.assertEqual(provenance[name]["commit"], "c47d3df6eea6628fb75433685608cf545aef5340")

    def test_observed_catalog_shape_and_port(self):
        payload = json.loads((ROOT / "relays-v2.json").read_text())
        wireguard = payload["wireguard"]
        self.assertEqual(len(wireguard["relays"]), 2)
        self.assertEqual(wireguard["port_ranges"], [[53, 53], [123, 123], [4000, 33433], [33565, 51820], [52001, 60000]])
        self.assertTrue(any(low <= 51820 <= high for low, high in wireguard["port_ranges"]))
        for relay in wireguard["relays"]:
            self.assertIn(relay["location"], payload["locations"])
            self.assertEqual(len(base64.b64decode(relay["public_key"], validate=True)), 32)
            self.assertIs(type(relay["active"]), bool)
            self.assertEqual(ipaddress.ip_address(relay["ipv4_addr_in"]).version, 4)

    def test_off_vpn_is_not_positive_identity_evidence(self):
        payload = json.loads((ROOT / "connection-off-vpn.json").read_text())
        self.assertIs(payload["mullvad_exit_ip"], False)
        self.assertNotIn("mullvad_exit_ip_hostname", payload)
        self.assertEqual(payload["ip"], "192.0.2.1")
        self.assertEqual(payload["organization"], "<redacted>")


if __name__ == "__main__":
    unittest.main()
