import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from agybox import diagnostics as d
from agybox.model import new_id


class DiagnosticsTests(unittest.TestCase):
    def test_rotation_and_canary(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(d, "MAX_BYTES", 700):
            root = Path(tmp)
            value = new_id()
            with d.scope(root, value, [value]):
                for _ in range(40):
                    d.emit("worker", "operation", "success", code="contains secret canary")
                self.assertFalse(d.warning())
            files = list((root / "logs").glob("events.jsonl*"))
            self.assertEqual(len(files), 5)
            for p in files:
                self.assertLessEqual(p.stat().st_size, 700)
                self.assertNotIn("secret canary", p.read_text())
                for line in p.read_text().splitlines():
                    self.assertTrue(d._valid(json.loads(line)))
            events, warning = d.recent(root)
            self.assertFalse(warning)
            self.assertTrue(events)
            self.assertEqual(events[-1]["operation"], value)

    def test_unsafe_log_is_warning_not_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "logs").mkdir(mode=0o700)
            target = root / "canary"
            target.write_text("private")
            (root / "logs/events.jsonl").symlink_to(target)
            with d.scope(root):
                d.emit("helper", "command", "success")
                self.assertTrue(d.warning())
            self.assertEqual(target.read_text(), "private")
            self.assertEqual(d.recent(root), ([], True))
