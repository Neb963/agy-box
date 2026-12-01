import sqlite3
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from agybox import startup
from agybox.errors import ManagerError


class StartupTests(unittest.TestCase):
    def test_requires_release_image_and_current_boot(self):
        image = "sha256:" + "a" * 64
        with sqlite3.connect(":memory:") as db:
            state = SimpleNamespace(connection=db)
            db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("INSERT INTO settings VALUES ('image', ?)", (image,))
            with patch.object(startup, "installed_image", return_value=image), patch.object(startup, "RELEASE", Path("/opt/releases/first")), patch("agybox.network_lifecycle._boot_id", return_value="boot-a") as boot:
                with self.assertRaisesRegex(ManagerError, "first-launch"):
                    startup.require_ready(state)
                db.execute("INSERT INTO settings VALUES ('startup-ready', ?)", (startup._readiness(image),))
                startup.require_ready(state)
                boot.return_value = "boot-b"
                with self.assertRaises(ManagerError):
                    startup.require_ready(state)
                boot.return_value = "boot-a"
                with patch.object(startup, "RELEASE", Path("/opt/releases/second")):
                    with self.assertRaises(ManagerError):
                        startup.require_ready(state)

    def test_unrecognized_error_never_interpolates_private_text(self):
        from agybox.errors import operation_failure
        private = "synthetic-private-canary"
        self.assertNotIn(private, " ".join(operation_failure(private)))
        self.assertIn("Retry recovery", " ".join(operation_failure("RUNTIME_UNCERTAIN")))
