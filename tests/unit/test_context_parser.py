import hashlib
import importlib.util
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("context_parser", Path(__file__).resolve().parents[2] / "container/parser.py")
parser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parser)


class ContextParser(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.input, self.scratch = root / "input", root / "scratch"
        self.input.mkdir()
        self.scratch.mkdir()
        self.identifier = "12345678-1234-1234-1234-123456789abc"
        self.source = self.input / self.identifier
        self.source.mkdir()
        (self.source / "brain").mkdir()
        self.addCleanup(patch.stopall)
        patch.object(parser, "INPUT", self.input).start()
        patch.object(parser, "SCRATCH", self.scratch).start()

    def digest(self):
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.source.iterdir() if p.is_file()}

    def verify_native(self, expected):
        before = self.digest()
        self.assertEqual(parser.native(64 * 1024**2)["conversations"][0]["status"], "Verified database")
        output = self.scratch / (self.identifier + ".db")
        with sqlite3.connect(output) as db:
            self.assertEqual(db.execute("select value from sample order by rowid").fetchall(), expected)
            self.assertEqual(db.execute("pragma integrity_check").fetchall(), [("ok",)])
        self.assertEqual(before, self.digest())
        self.assertFalse(Path(str(output) + "-wal").exists())
        self.assertFalse(Path(str(output) + "-journal").exists())

    def test_committed_wal_missing_shm(self):
        db = self.source / "database.db"
        subprocess.run([sys.executable, "-c",
                        "import sqlite3,sys,os; c=sqlite3.connect(sys.argv[1]); c.execute('pragma journal_mode=wal'); "
                        "c.execute('pragma wal_autocheckpoint=0'); c.execute('create table sample(value)'); "
                        "c.execute('insert into sample values (42)'); c.commit(); os._exit(0)", str(db)], check=True)
        Path(str(db) + "-shm").unlink(missing_ok=True)
        self.assertTrue(Path(str(db) + "-wal").is_file())
        self.verify_native([(42,)])

    def test_clean_database(self):
        with sqlite3.connect(self.source / "database.db") as db:
            db.execute("create table sample(value)")
            db.execute("insert into sample values (7)")
        self.verify_native([(7,)])

    def test_hot_rollback_journal(self):
        path = self.source / "database.db"
        with sqlite3.connect(path) as db:
            db.execute("pragma journal_mode=delete")
            db.execute("create table sample(value)")
            db.executemany("insert into sample values (?)", [(i,) for i in range(2000)])
        subprocess.run([sys.executable, "-c",
                        "import sqlite3,sys,os; c=sqlite3.connect(sys.argv[1]); c.execute('pragma cache_size=1'); "
                        "c.execute('begin immediate'); c.execute('update sample set value=value+100000'); os._exit(0)", str(path)], check=True)
        self.assertTrue(Path(str(path) + "-journal").is_file())
        self.verify_native([(i,) for i in range(2000)])

    def test_corrupt_database(self):
        (self.source / "database.db").write_bytes(b"not a database")
        with self.assertRaises(parser.Invalid):
            parser.native(64 * 1024**2)

    def test_markdown_preference_fencing_and_partial(self):
        brain = self.source / "brain"
        logs = brain / ".system_generated/logs"
        logs.mkdir(parents=True)
        (logs / "transcript_full.jsonl").write_text('{"role":"user","content":"first ~~~~~"}\n{"future_event":{"a":1}}\n', encoding="utf-8")
        (logs / "transcript.jsonl").write_text('{"content":"not selected"}\n', encoding="utf-8")
        (brain / "artifact.md").write_text("# Local artifact\n", encoding="utf-8")
        (brain / "image.bin").write_bytes(b"binary")
        (brain / "external.md").symlink_to("/etc/passwd")
        result = parser.markdown(1024**2)
        self.assertEqual(result["conversations"][0]["status"], "Partial")
        text = (self.scratch / (self.identifier + ".md")).read_text()
        self.assertIn("first ~~~~~", text)
        self.assertIn("~~~~~~", text)
        self.assertIn('{"future_event":{"a":1}}', text)
        self.assertLess(text.index("first"), text.index("future_event"))
        self.assertIn("# Local artifact", text)
        self.assertNotIn("not selected", text)
        self.assertNotIn("root:x:", text)

    def test_invalid_full_fallback_and_limit(self):
        logs = self.source / "brain/.system_generated/logs"
        logs.mkdir(parents=True)
        (logs / "transcript_full.jsonl").write_bytes(b"\xff")
        (logs / "transcript.jsonl").write_text('{"text":"partial fixture"}\n')
        parser.markdown(1024**2)
        result = (self.scratch / (self.identifier + ".md")).read_text()
        self.assertIn("partial fixture", result)
        self.assertIn("Full transcript unavailable", result)
        (self.scratch / (self.identifier + ".md")).unlink()
        with self.assertRaises(parser.Invalid):
            parser.markdown(1)

    def test_markdown_version_is_optional_and_strict(self):
        with self.assertRaises(parser.Invalid):
            parser.markdown(1024**2, "1.2.3\n# injected")
        parser.markdown(1024**2, "1.2.3")
        text = (self.scratch / (self.identifier + ".md")).read_text()
        self.assertIn("Source CLI version (last observed): 1.2.3", text)
