"""Reservation concurrency and failure invariants, no real credentials."""
import base64
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from agybox.errors import ManagerError
from agybox.locking import admission_lock, box_locks
from agybox.model import Box, new_id
from agybox.network_lifecycle import reserve_start
from agybox.state import State

DEVICE = base64.b64encode(b"a" * 32).decode()
PEER = base64.b64encode(b"b" * 32).decode()
OTHER = base64.b64encode(b"c" * 32).decode()
GIB = 1024**3


class ReservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "data"
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self.a = Box(new_id(), "A", "se-sto-wg-001", container="a" * 64)
        self.b = Box(new_id(), "B", "se-sto-wg-002", container="b" * 64)
        with State.open(self.root) as state:
            with admission_lock(self.root / "locks"):
                state.register_box(self.a)
                state.register_box(self.b)

    def test_same_peer_concurrent_reservation(self):
        barrier = threading.Barrier(2)
        results = []
        def reserve(box):
            for attempt in range(30):
                try:
                    with State.open(self.root) as state, box_locks(self.root / "locks", [box.id]):
                        if attempt == 0:
                            barrier.wait(timeout=5)
                        reserve_start(self.root, state, box, DEVICE, PEER, total_memory=8*GIB)
                    results.append("success")
                    return
                except ManagerError as error:
                    if error.code == "BOX_BUSY":
                        time.sleep(0.02)
                        continue
                    results.append(error.code)
                    return
            results.append("timeout")
        threads = [threading.Thread(target=reserve, args=(box,)) for box in (self.a, self.b)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(results), ["RELAY_BUSY", "success"])
        with State.open(self.root) as state:
            self.assertEqual(state.connection.execute("SELECT count(*) FROM relay_reservations").fetchone()[0], 1)
            self.assertEqual(state.connection.execute("SELECT count(*) FROM runtime_reservations").fetchone()[0], 1)

    def test_distinct_peers_and_memory_limit(self):
        with State.open(self.root) as state, box_locks(self.root / "locks", [self.a.id, self.b.id]):
            reserve_start(self.root, state, self.a, DEVICE, PEER, total_memory=8*GIB)
            with self.assertRaises(ManagerError) as error:
                reserve_start(self.root, state, self.b, DEVICE, OTHER, total_memory=4*GIB)
            self.assertEqual(error.exception.code, "MEMORY_ADMISSION")
            self.assertEqual(state.connection.execute("SELECT count(*) FROM relay_reservations").fetchone()[0], 1)
            reserve_start(self.root, state, self.b, DEVICE, OTHER, total_memory=8*GIB)
            self.assertEqual(state.connection.execute("SELECT count(*) FROM relay_reservations").fetchone()[0], 2)
