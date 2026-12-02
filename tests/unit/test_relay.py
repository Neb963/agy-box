import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agybox.errors import ManagerError
from agybox.relay import MAX_AGE, catalog_status, observe_connection, parse_catalog
from agybox.wireguard_config import import_device, parse_config, read_device

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/mullvad/relays-v2.json"
RAW = FIXTURE.read_bytes()
KEY = base64.b64encode(bytes(range(1, 33))).decode()
PEER = base64.b64encode(bytes(range(33, 65))).decode()
CONFIG = (f"[Interface]\nPrivateKey = {KEY}\nAddress = 10.65.0.7/32, fc00::7/128\n"
          f"DNS = 10.64.0.1\n\n[Peer]\nPublicKey = {PEER}\n"
          "AllowedIPs = 0.0.0.0/0, ::/0\nEndpoint = 45.142.26.2:51820\n").encode()


class RelayTests(unittest.TestCase):
    def test_real_fixture_and_exact_selection(self):
        catalog = parse_catalog(RAW)
        self.assertEqual(len(catalog.search("TIRANA")), 2)
        relay = catalog.require_active("al-tia-wg-001")
        self.assertEqual(relay.ipv4, "45.142.26.2")
        self.assertEqual(catalog.port(53), 53)
        self.assertEqual(catalog.port(12345), 12345)
        self.assertEqual(catalog.port(1), 51820)
        with self.assertRaises(ManagerError):
            catalog.require_active("al-tia-wg-999")

    def test_malformed_catalog(self):
        for change in (
            lambda d: d["wireguard"]["relays"].append(d["wireguard"]["relays"][0]),
            lambda d: d["wireguard"]["relays"][0].update(active=1),
            lambda d: d["wireguard"]["relays"][0].update(ipv4_addr_in="127.0.0.1"),
            lambda d: d["wireguard"]["relays"][0].update(public_key="bad"),
            lambda d: d["wireguard"]["relays"][0].update(location="missing"),
            lambda d: d["wireguard"].update(port_ranges=[[1, 65536]]),
        ):
            data = json.loads(RAW)
            change(data)
            with self.subTest(change=change), self.assertRaises(ManagerError):
                parse_catalog(json.dumps(data).encode())
        for raw in (b'{"locations":{},"locations":{}}', b"NaN", b"[]", b"{" + b"a"*5242880):
            with self.assertRaises(ManagerError):
                parse_catalog(raw)

    def test_inactive_and_no_supported_port(self):
        data = json.loads(RAW)
        data["wireguard"]["relays"][0]["active"] = False
        data["wireguard"]["port_ranges"] = [[5000, 5000]]
        catalog = parse_catalog(json.dumps(data).encode())
        self.assertFalse(catalog.find("al-tia-wg-001").active)
        with self.assertRaises(ManagerError):
            catalog.require_active("al-tia-wg-001")
        with self.assertRaises(ManagerError):
            catalog.port(51820)

    def test_cache_refresh_and_stale(self):
        with tempfile.TemporaryDirectory() as tmp, patch("agybox.relay.download_catalog") as fetch:
            root = Path(tmp)
            fetch.return_value = RAW
            self.assertFalse(catalog_status(root, now=1000).stale)
            self.assertFalse(catalog_status(root, now=1001).stale)
            self.assertEqual(fetch.call_count, 1)
            fetch.return_value = b"bad"
            status = catalog_status(root, now=1000 + MAX_AGE)
            self.assertTrue(status.stale)
            self.assertEqual(status.fetched_at, 1000)
            self.assertEqual(status.catalog, parse_catalog(RAW))
            fetch.side_effect = ManagerError("CATALOG_FETCH_FAILED", "offline")
            self.assertTrue(catalog_status(root, now=1000 + MAX_AGE + 1).stale)
            fetch.side_effect = None
            fetch.return_value = RAW
            self.assertFalse(catalog_status(root, now=1000 + MAX_AGE + 2).stale)
            self.assertEqual((root / "catalog/relays").stat().st_mode & 0o777, 0o600)

    def test_no_cache_requires_retry(self):
        with tempfile.TemporaryDirectory() as tmp, patch("agybox.relay.download_catalog", return_value=b"bad"):
            with self.assertRaises(ManagerError) as error:
                catalog_status(Path(tmp), now=1000)
            self.assertEqual(error.exception.code, "CATALOG_UNAVAILABLE")

    def test_observations(self):
        relay = "al-tia-wg-001"
        # Synthetic positive cases are not provider evidence.
        def check(flag, hostname=None):
            data = {"mullvad_exit_ip": flag, "ip": "45.142.26.2"}
            if hostname is not None:
                data["mullvad_exit_ip_hostname"] = hostname
            return observe_connection(json.dumps(data).encode(), relay).status
        self.assertEqual(check(True, relay.upper() + "."), "Verified")
        self.assertEqual(check(True, "al-tia-wg-002"), "Mismatch")
        self.assertEqual(check(True), "Unknown")
        self.assertEqual(check(1, relay), "Unknown")
        self.assertEqual(check(False), "Offline")
        negative = (FIXTURE.parent / "connection-off-vpn.json").read_bytes()
        self.assertEqual(observe_connection(negative, relay).status, "Offline")
        self.assertEqual(observe_connection(None, relay).status, "Unknown")


class DeviceTests(unittest.TestCase):
    def test_import_once_and_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            import_device(root, CONFIG)
            self.assertEqual(read_device(root), parse_config(CONFIG))
            self.assertNotIn(KEY, repr(read_device(root)))
            with self.assertRaises(ManagerError):
                import_device(root, CONFIG)
            self.assertEqual((root / "secrets/wireguard.conf").stat().st_mode & 0o777, 0o600)

    def test_bad_config_never_echoes_key(self):
        for raw in (
            CONFIG.replace(b"DNS =", b"PostUp = touch /tmp/unsafe\nDNS ="),
            CONFIG.replace(b"DNS =", b"DNS = 10.64.0.1\nDNS ="),
            CONFIG.replace(b"45.142.26.2", b"relay.example"),
            CONFIG.replace(b"45.142.26.2", b"127.0.0.1"),
            CONFIG.replace(b"51820", b"65536"),
            CONFIG.replace(b"0.0.0.0/0", b"10.0.0.0/8"),
            CONFIG.replace(b"10.64.0.1", b"127.0.0.1"),
            CONFIG.replace(b"10.65.0.7/32", b"8.8.8.8/32"),
            CONFIG + b"\n[Peer]\n",
        ):
            with self.subTest(), self.assertRaises(ManagerError) as error:
                parse_config(raw)
            self.assertNotIn(KEY, str(error.exception))

    def test_mullvad_default_route_spelling_and_round_trip(self):
        # Mullvad's documented generator format uses ::0/0.
        # https://mullvad.net/en/help/quantum-resistant-tunnels-with-wireguard
        for spelling in (b"::0/0", b"0:0:0:0:0:0:0:0/0"):
            raw = CONFIG.replace(b"::/0", spelling)
            self.assertEqual(parse_config(raw), parse_config(CONFIG))
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                import_device(root, raw)
                self.assertEqual(read_device(root), parse_config(CONFIG))
                self.assertIn(b"AllowedIPs = 0.0.0.0/0, ::/0",
                              (root / "secrets/wireguard.conf").read_bytes())
        self.assertFalse(parse_config(CONFIG.replace(b", ::/0", b"")).ipv6_default)

    def test_default_route_aliases_do_not_weaken_validation(self):
        for value in (b"::/0,::0/0", b"::/1", b"::1/0", b"::/0,10.0.0.0/8",
                      b"::/0,garbage", b"::%eth0/0", b"::/0,"):
            with self.subTest(value=value), self.assertRaises(ManagerError) as error:
                parse_config(CONFIG.replace(b"::/0", value))
            self.assertEqual(error.exception.code, "INVALID_CONFIG")
            self.assertIn("AllowedIPs", error.exception.message)

    def test_import_failure_is_actionable_without_echoing_input(self):
        for raw, detail in (
            (CONFIG.replace(b"DNS =", b"PostUp = secret-canary\nDNS ="), "unsupported"),
            (CONFIG.replace(b"DNS = 10.64.0.1", b"DNS = secret-canary"), "Invalid address"),
            (CONFIG.replace(b"45.142.26.2", KEY.encode()), "Invalid address"),
            (CONFIG.replace(b"::/0", b"::/1"), "AllowedIPs"),
            (CONFIG + b"\n[Peer]\n", "exactly one"),
        ):
            with self.subTest(detail=detail), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ManagerError) as error:
                    import_device(Path(tmp), raw)
                self.assertEqual(error.exception.code, "INVALID_CONFIG")
                self.assertIn(detail, error.exception.message)
                for secret in (KEY, PEER, "secret-canary"):
                    self.assertNotIn(secret, error.exception.message)
                self.assertFalse((Path(tmp) / "secrets/wireguard.conf").exists())
