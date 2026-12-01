"""Real synthetic kernel tunnel, firewall, resolver and no-cleartext fixture.

Runs only on a disposable hosted VM. The remote peer has no default route
and contains only synthetic services. No provider account or key is used.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ipaddress
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from agybox.errors import ManagerError
from agybox.lifecycle import provision_box
from agybox import network_lifecycle as lifecycle
from agybox.model import new_id
from agybox.netns import (IP, WG, configure_tunnel, device_public_key, host_addresses,
                          pin_namespace, recent_handshake, release_namespace, remove_tunnel,
                          namespace_links, firewall_digest, verify_tunnel)
from agybox.relay import Catalog, CatalogStatus, Observation, Relay
from agybox.resolver import replace_resolver
from agybox.runtime import image_id, inspect_managed, start_isolated, stop_container, STOPPED
from agybox.state import State
from agybox.wireguard_config import Device

DOCKER = "/usr/bin/docker"
PUBLIC_SERVICE = "93.184.216.34"
HOST_ASSIGNED = "93.184.216.35"
DNS = "10.64.0.1"
CLIENT = "10.65.0.7"
UNDERLAY = "198.18.0.2"
PORT = 51820
PAYLOAD_SIZE = 256 * 1024

# No daemon-side shell expansion. The remote peer has no external route.
SERVER = r"""
import http.server
import socket
import struct
import threading
import socketserver

class FixtureHTTPServer(http.server.ThreadingHTTPServer):
    def server_bind(self):
        # Avoid BaseHTTPServer's reverse DNS lookup in a deliberately
        # disconnected namespace; the fixture has no upstream DNS.
        socketserver.TCPServer.server_bind(self)
        self.server_name = 'fixture.invalid'
        self.server_port = self.server_address[1]

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        payload = b"agy-box-synthetic\n" * 20000
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
    def log_message(self, *args):
        pass

def udp():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("0.0.0.0", 53))
        while True:
            raw, source = sock.recvfrom(4096)
            if len(raw) < 12:
                sock.sendto(raw, source)
                continue
            # Fixture DNS: one A answer, no upstream resolver.
            end = 12
            while end < len(raw) and raw[end]:
                end += raw[end] + 1
            end += 5
            if end > len(raw):
                continue
            answer = (raw[:2] + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00"
                      + raw[12:end] + b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04"
                      + socket.inet_aton("93.184.216.34"))
            sock.sendto(answer, source)

def tcp():
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", 53))
        sock.listen()
        while True:
            conn, _ = sock.accept()
            with conn:
                conn.settimeout(3)
                try:
                    conn.sendall(conn.recv(4096))
                except OSError:
                    pass

threading.Thread(target=udp, daemon=True).start()
threading.Thread(target=tcp, daemon=True).start()
FixtureHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
"""

CLIENT_DNS = r"""
import socket, sys
kind, addr = sys.argv[1:]
mode = socket.SOCK_DGRAM if kind == "udp" else socket.SOCK_STREAM
with socket.socket(socket.AF_INET, mode) as sock:
    sock.settimeout(2)
    sock.connect((addr, 53))
    sock.sendall(b"test")
    assert sock.recv(32) == b"test"
"""


def command(*args, data=None, check=True, timeout=30):
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=check, timeout=timeout)


class NetworkIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"):
            raise RuntimeError("Only disposable GitHub-hosted Linux VMs.")
        cls.image = image_id(os.environ["AGYBOX_CI_IMAGE"])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="agy-net-ci-", dir="/var/lib")
        self.addCleanup(self.tmp.cleanup)
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        suffix = secrets.token_hex(4)
        self.peer = "agy-ci-" + suffix
        self.host_if = "ah" + suffix
        self.peer_if = "ap" + suffix
        self.root = Path(self.tmp.name) / "data"
        self.box = None
        self.namespace = None
        self.processes = []
        self.peers = []
        self.managed = []
        self.addCleanup(self.cleanup_fixture)

    def ip(self, *args):
        return command(IP, *args)

    def peer_run(self, *args, data=None):
        return command(IP, "netns", "exec", self.peer, *args, data=data)

    def exec(self, *args, root=False, check=True):
        return command(DOCKER, "exec", "--user", "0:0" if root else "1000:1000",
                       self.box.container, *args, check=check, timeout=15)

    def cleanup_fixture(self):
        # Exact names allocated by this disposable fixture, never owner resources.
        for process in reversed(self.processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        if self.namespace:
            try:
                remove_tunnel(self.namespace)
            except Exception:
                pass
        if self.box:
            command(DOCKER, "rm", "-f", self.box.container, check=False)
        if self.namespace:
            try:
                release_namespace(self.namespace)
            except Exception:
                # Exact test-owned handle/name only; preserve product rejection.
                command(IP, "netns", "delete", self.namespace.name, check=False)
                command(IP, "link", "delete", self.namespace.interface, check=False)
        for box in self.managed:
            # Each identity was created by this fixture. Clean only its own
            # recorded tunnel, then its exact container.
            with State.open(self.root) as state:
                row = state.connection.execute("SELECT * FROM network_resources WHERE box_id=?", (box.id,)).fetchone()
                if row:
                    ns = lifecycle._ns(row)
                    try:
                        remove_tunnel(ns)
                    except ManagerError:
                        pass
                    command(DOCKER, "rm", "-f", box.container, check=False)
                    try:
                        release_namespace(ns)
                    except ManagerError:
                        command(IP, "netns", "delete", ns.name, check=False)
                        command(IP, "link", "delete", ns.interface, check=False)
                else:
                    command(DOCKER, "rm", "-f", box.container, check=False)
        for peer, host_if in reversed(self.peers):
            command(IP, "netns", "delete", peer, check=False)
            command(IP, "link", "delete", host_if, check=False)

    def create_peer(self, *, index=0, client_private=None):
        if index:
            suffix = secrets.token_hex(4)
            self.peer, self.host_if, self.peer_if = "agy-ci-" + suffix, "ah" + suffix, "ap" + suffix
        self.peers.append((self.peer, self.host_if))
        host_address = f"198.18.0.{4*index+1}"
        endpoint = f"198.18.0.{4*index+2}"
        hostname = f"synthetic-wg-{index+1:03}"
        self.ip("netns", "add", self.peer)
        self.ip("link", "add", self.host_if, "type", "veth", "peer", "name", self.peer_if)
        self.ip("link", "set", self.peer_if, "netns", self.peer)
        self.ip("link", "set", self.host_if, "mtu", "1380", "up")
        self.ip("address", "add", host_address + "/30", "dev", self.host_if)
        if index == 0:
            self.ip("address", "add", HOST_ASSIGNED + "/32", "dev", self.host_if)
        self.peer_run(IP, "link", "set", self.peer_if, "mtu", "1380", "up")
        self.peer_run(IP, "address", "add", endpoint + "/30", "dev", self.peer_if)
        self.peer_run(IP, "link", "set", "lo", "up")
        self.peer_run(IP, "link", "add", "wgpeer", "type", "wireguard")
        private = command(WG, "genkey").stdout
        public = command(WG, "pubkey", data=private).stdout.decode().strip()
        if client_private is None:
            client_private = command(WG, "genkey").stdout.decode().strip()
        device = Device(client_private, CLIENT + "/32", None, (DNS,), public, endpoint, PORT, False)
        self.peer_run(WG, "set", "wgpeer", "listen-port", str(PORT),
                      "private-key", "/dev/stdin", "peer", device_public_key(device),
                      "allowed-ips", CLIENT + "/32", data=private)
        for addr in (DNS, PUBLIC_SERVICE, HOST_ASSIGNED, "10.64.0.2"):
            self.peer_run(IP, "address", "add", addr + "/32", "dev", "wgpeer")
        self.peer_run(IP, "link", "set", "wgpeer", "mtu", "1280", "up")
        self.peer_run(IP, "route", "add", CLIENT + "/32", "dev", "wgpeer")
        self.assertEqual(self.peer_run(IP, "-4", "route", "show", "default").stdout, b"")
        server = subprocess.Popen([IP, "netns", "exec", self.peer, sys.executable, "-c",
                                   SERVER.replace("agy-box-synthetic", hostname)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.processes.append(server)
        for _ in range(100):
            if server.poll() is not None:
                self.fail("Synthetic service failed to start")
            if b":8080" in self.peer_run("/usr/bin/ss", "-ltn").stdout:
                break
            time.sleep(0.1)
        else:
            self.fail("Synthetic service was not ready: " + self.peer_run("/usr/bin/ss", "-ltn").stdout.decode())
        return device, Relay(hostname, "Fixture", "Fixture", True, endpoint, None, public)

    def capture(self, name, *prefix, interface):
        path = Path(self.tmp.name) / name
        proc = subprocess.Popen([*prefix, "/usr/bin/tcpdump", "-U", "-s", "0", "-i", interface,
                                 "-w", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.processes.append(proc)
        for _ in range(30):
            if path.exists() and path.stat().st_size >= 24:
                return proc, path
            if proc.poll() is not None:
                self.fail("Packet capture failed to start")
            time.sleep(0.1)
        self.fail("Packet capture did not initialize")

    def stop_capture(self, proc, path):
        proc.terminate()
        proc.wait(timeout=5)
        return command("/usr/bin/tcpdump", "-nn", "-r", str(path)).stdout.decode()

    def get(self, addr, *, check=True):
        return self.exec("curl", "--noproxy", "*", "--connect-timeout", "2",
                         "--max-time", "8", "-fsS", f"http://{addr}:8080/", check=check)

    def test_actual_tunnel_dns_and_fail_closed(self):
        default_before = self.ip("-j", "-4", "route", "show", "default").stdout
        ipv6_default_before = self.ip("-j", "-6", "route", "show", "default").stdout
        device, relay = self.create_peer()
        with State.open(self.root) as state, patch("agybox.lifecycle.require_daemon_compatible"):
            self.box = provision_box(self.root, state, "Network fixture", relay.hostname, self.image, cpus=1)
        replace_resolver(self.root, self.box, device.dns)
        start_isolated(self.root, self.box)
        self.assertIn(b"nameserver 10.64.0.1\n", self.exec("cat", "/etc/resolv.conf").stdout)
        self.assertNotEqual(self.exec("/bin/sh", "-c", "echo unsafe > /etc/resolv.conf",
                                      root=True, check=False).returncode, 0)
        self.assertNotEqual(self.get(PUBLIC_SERVICE, check=False).returncode, 0)
        outer, outer_path = self.capture("outer.pcap", interface=self.host_if)
        inner, inner_path = self.capture("inner.pcap", IP, "netns", "exec", self.peer, interface="wgpeer")
        def record(namespace):
            self.namespace = namespace
        # This test uses the real setup. Only the endpoint address is a
        # fixture-local synthetic underlay, not a parsed provider relay.
        from agybox import netns
        real = netns._run
        def trace(argv, **kwargs):
            try:
                return real(argv, **kwargs)
            except Exception:
                print("Synthetic network command failed:", argv, flush=True)
                raise
        with patch("agybox.netns._run", side_effect=trace):
            with pin_namespace(self.box, new_id(), record) as ns:
                try:
                    digest = configure_tunnel(ns, device, relay, PORT)
                except Exception:
                    print("Synthetic host link:", [link for link in netns.host_links()
                                                   if link.get("ifname") == ns.interface], flush=True)
                    print("Synthetic box links:", namespace_links(ns), flush=True)
                    raise
                self.assertEqual({link["ifname"] for link in namespace_links(ns)}, {"lo", ns.interface})
                result = self.get(PUBLIC_SERVICE)
                self.assertGreater(len(result.stdout), PAYLOAD_SIZE)
                self.assertTrue(recent_handshake(ns, relay))
                self.assertEqual(firewall_digest(ns), digest)
                verify_tunnel(ns, device, relay, PORT, mtu=1280, digest=digest)
                self.assertIn(HOST_ASSIGNED, host_addresses())
                self.assertIn(PUBLIC_SERVICE.encode(), self.exec("getent", "ahostsv4", "fixture.invalid").stdout)
                for proto in ("udp", "tcp"):
                    self.exec("python3", "-c", CLIENT_DNS, proto, DNS)
                    self.assertNotEqual(self.exec("python3", "-c", CLIENT_DNS, proto, PUBLIC_SERVICE,
                                                  check=False).returncode, 0)
                self.assertNotEqual(self.get("10.64.0.2", check=False).returncode, 0)
                self.assertNotEqual(self.get(HOST_ASSIGNED, check=False).returncode, 0)
                self.assertNotEqual(self.exec("ip", "link", "add", "evil", "type", "dummy",
                                              root=True, check=False).returncode, 0)
                self.assertNotEqual(self.exec("ip", "-6", "route", "add", "default", "dev", "lo",
                                              root=True, check=False).returncode, 0)
                remove_tunnel(ns)
                self.assertNotEqual(self.get(PUBLIC_SERVICE, check=False).returncode, 0)
                self.assertEqual({link["ifname"] for link in namespace_links(ns)}, {"lo"})
                stop_container(self.box)
                release_namespace(ns)
                self.namespace = None
        outer_text = self.stop_capture(outer, outer_path)
        inner_text = self.stop_capture(inner, inner_path)
        self.assertIn("198.18.0.2.51820", outer_text)
        self.assertNotIn(PUBLIC_SERVICE, outer_text)
        self.assertNotIn(CLIENT, outer_text)
        self.assertIn(PUBLIC_SERVICE + ".8080", inner_text)
        self.assertIn(DNS + ".53", inner_text)
        self.assertNotIn(PUBLIC_SERVICE + ".53", inner_text)
        self.assertNotIn("10.64.0.2.8080", inner_text)
        self.assertNotIn(HOST_ASSIGNED + ".8080", inner_text)
        self.assertEqual(self.ip("-j", "-4", "route", "show", "default").stdout, default_before)
        self.assertEqual(self.ip("-j", "-6", "route", "show", "default").stdout, ipv6_default_before)
        print("PASS: real host-born WireGuard, reduced underlay MTU, private DNS, IPv6 disabled, blocked host/private/non-DNS traffic, encrypted packet capture and no fallback after removal")

    def test_real_multi_box_orchestration(self):
        defaults = self.ip("-j", "-4", "route", "show", "default").stdout
        defaults6 = self.ip("-j", "-6", "route", "show", "default").stdout
        device, first = self.create_peer()
        first_if = self.host_if
        _, second = self.create_peer(index=1, client_private=device.private_key)
        catalog = CatalogStatus(Catalog((first, second), ((PORT, PORT),)), int(time.time()), False)

        def request(box):
            return command(DOCKER, "exec", "--user", "1000:1000", box.container,
                           "/usr/bin/curl", "--disable", "--noproxy", "*",
                           "--connect-timeout", "3", "--max-time", "10", "-fsS",
                           f"http://{PUBLIC_SERVICE}:8080/").stdout

        def synthetic_probe(box):
            # Replace only the external provider observation endpoint.
            # Each peer serves its own identity via a real encrypted path.
            # This is NOT a positive Mullvad observation.
            payload = request(box)
            hostname = payload.splitlines()[0].decode("ascii")
            return Observation("Verified" if hostname == box.relay else "Mismatch",
                               PUBLIC_SERVICE, hostname)

        with State.open(self.root) as state, \
             patch("agybox.lifecycle.require_daemon_compatible"), \
             patch("agybox.network_lifecycle.require_daemon_compatible"), \
             patch("agybox.network_lifecycle.catalog_status", return_value=catalog), \
             patch("agybox.network_lifecycle.read_device", return_value=device), \
             patch("agybox.network_lifecycle.probe_connection", side_effect=synthetic_probe):
            for name, relay in (("First", first), ("Second", second), ("Duplicate", first)):
                self.managed.append(provision_box(self.root, state, name, relay.hostname,
                                                   self.image, cpus=1, memory_mib=512))
            a, b, c = self.managed
            self.assertEqual(lifecycle.start_box(self.root, state, a.id).observation.status, "Verified")
            self.assertEqual(lifecycle.start_box(self.root, state, b.id).observation.status, "Verified")
            with ThreadPoolExecutor(max_workers=2) as pool:
                fa, fb = pool.submit(request, a), pool.submit(request, b)
                self.assertTrue(fa.result().startswith(first.hostname.encode() + b"\n"))
                self.assertTrue(fb.result().startswith(second.hostname.encode() + b"\n"))
            self.assertEqual(state.connection.execute("SELECT count(*) FROM relay_reservations").fetchone()[0], 2)
            with self.assertRaises(ManagerError) as error:
                lifecycle.start_box(self.root, state, c.id)
            self.assertEqual(error.exception.code, "RELAY_BUSY")
            self.assertIn(inspect_managed(c), STOPPED)
            self.assertEqual(lifecycle.observe_box(self.root, state, a.id).status, "Verified")
            # A host address change refreshes the box firewall before observation.
            self.ip("address", "add", "93.184.216.36/32", "dev", first_if)
            self.assertEqual(lifecycle.observe_box(self.root, state, a.id).status, "Verified")
            hosts = state.connection.execute("SELECT hosts_json FROM network_resources WHERE box_id=?", (a.id,)).fetchone()[0]
            self.assertIn("93.184.216.36", json.loads(hosts))
            with self.assertRaises(ManagerError) as error:
                lifecycle.switch_relay(self.root, state, b.id, first.hostname)
            self.assertEqual(error.exception.code, "CONFIRM_STOP_START")
            self.assertEqual(inspect_managed(b), "running")
            with self.assertRaises(ManagerError) as error:
                lifecycle.switch_relay(self.root, state, b.id, first.hostname, confirmed=True)
            self.assertEqual(error.exception.code, "RELAY_BUSY")
            self.assertEqual(state.get_box(b.id).relay, second.hostname)
            self.assertIn(inspect_managed(b), STOPPED)
            self.assertEqual(lifecycle.reconnect_box(self.root, state, a.id).observation.status, "Verified")
            lifecycle.stop_box(self.root, state, a.id)
            switched = lifecycle.switch_relay(self.root, state, b.id, first.hostname)
            self.assertEqual(switched.docker_state, "stopped")
            self.assertEqual(state.get_box(b.id).relay, first.hostname)
            self.assertEqual(lifecycle.start_box(self.root, state, b.id).observation.status, "Verified")
            self.assertTrue(request(b).startswith(first.hostname.encode() + b"\n"))
            lifecycle.stop_box(self.root, state, b.id)
            # An external identity mismatch must not publish a running box.
            def mismatch(box):
                request(box)  # establish actual handshake before identity failure
                return Observation("Mismatch")
            with patch("agybox.network_lifecycle.probe_connection", side_effect=mismatch):
                failed = lifecycle.start_box(self.root, state, c.id)
            self.assertEqual(failed.observation.status, "Mismatch")
            self.assertIn(inspect_managed(c), STOPPED)
            for table in ("network_resources", "relay_reservations", "runtime_reservations"):
                self.assertEqual(state.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(state.pending_count(), 0)
        self.assertEqual(self.ip("-j", "-4", "route", "show", "default").stdout, defaults)
        self.assertEqual(self.ip("-j", "-6", "route", "show", "default").stdout, defaults6)
        print("PASS: two real concurrent synthetic peer paths, duplicate peer admission, host-address refresh, stop/reconnect/relay switch, mismatch cleanup")
