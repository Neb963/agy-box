"""Real GTK/VTE smoke on Xvfb; no privileged/live provider operation."""
import unittest
import time
from unittest.mock import patch
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gtk, Vte, Gdk, GLib
from agybox.gui import Window, TerminalView
from agybox.model import new_id


class GuiTests(unittest.TestCase):
    def test_box_selection_and_native_terminal_widget(self):
        app = Gtk.Application(application_id="io.agybox.Test")
        app.register(None)
        w = Window(app, schedule=False)
        try:
            a, b = new_id(), new_id()
            def row(value, name):
                return {"box": {"id": value, "name": name, "relay": "se-sto-wg-001"},
                        "busy": False, "docker_state": "running", "offline": False,
                        "observation": None}
            w.accept_overview([row(a, "One"), row(b, "Two")], [])
            w.set_selection(a)
            first = w.terminals[a]
            w.set_selection(b)
            self.assertIsNot(first, w.terminals[b])
            w.accept_overview([row(b, "Two"), row(a, "One")], [])
            self.assertEqual(w.selected, b)
            self.assertIs(w.terminals[a], first)
            term = Vte.Terminal()
            term.set_allow_hyperlink(False)
            self.assertFalse(term.get_allow_hyperlink())
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            clipboard.set_text("synthetic-canary", -1)
            term.feed(b"\x1b]52;c;dW5zb2xpY2l0ZWQ=\x07")
            while Gtk.events_pending():
                Gtk.main_iteration_do(False)
            self.assertEqual(clipboard.wait_for_text(), "synthetic-canary")
            term.destroy()
        finally:
            w.destroy()

    def test_actual_vte_spawn_and_stale_startup_controls(self):
        app = Gtk.Application(application_id="io.agybox.TestSpawn")
        app.register(None)
        w = Window(app, schedule=False)
        try:
            identifier = new_id()
            row = {"box": {"id": identifier, "name": "PTY", "relay": "se-sto-wg-001"},
                   "busy": False, "docker_state": "running", "offline": False, "observation": None}
            w.accept_overview([row], [])
            w.set_selection(identifier)
            terminal = w.terminals[identifier]
            w.ready = False
            w.update_selected()
            self.assertFalse(w.controls["stop"].get_sensitive())
            self.assertFalse(w.create_control.get_sensitive())
            terminal.open("shell", "normal")
            self.assertFalse(terminal.sessions)
            w.ready = True
            w.update_selected()
            # Substitute only the privileged executable with a fixed local
            # synthetic program. The real VTE spawn path and child-exited
            # signals are exercised, not mocked.
            with patch("agybox.gui.HELPER", ["/bin/sh", "-c", "printf synthetic-vte; sleep 0.2", "fixture"]):
                terminal.open("shell", "normal")
            self.assertTrue(terminal.sessions)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                while GLib.MainContext.default().pending():
                    GLib.MainContext.default().iteration(False)
                if any(not value[1] for value in terminal.sessions.values()):
                    break
                time.sleep(.02)
            else:
                self.fail("VTE child did not exit")
            view, running = terminal.sessions[("shell", "normal")]
            self.assertFalse(running)
            self.assertFalse(view.get_allow_hyperlink())
        finally:
            w.destroy()

    def test_resource_controls_available_for_stopped_box(self):
        app = Gtk.Application(application_id="io.agybox.TestLimits")
        app.register(None)
        w = Window(app, schedule=False)
        try:
            identifier = new_id()
            row = {"box": {"id": identifier, "name": "Limits", "relay": "se-sto-wg-001",
                           "memory_mib": 2048, "cpus": 1, "mtu": 1280},
                   "busy": False, "docker_state": "exited", "offline": False, "observation": None}
            w.accept_overview([row], [])
            w.set_selection(identifier)
            self.assertTrue(w.controls["configure-box"].get_sensitive())
            row["docker_state"] = "running"
            w.accept_overview([row], [])
            self.assertFalse(w.controls["configure-box"].get_sensitive())
            self.assertIn("2048 MiB", w.status.get_text())
        finally:
            w.destroy()


    def test_partial_outcome_visible_without_reopening_operations(self):
        from agybox.errors import operation_description
        app = Gtk.Application(application_id="io.agybox.TestProgress")
        app.register(None)
        w = Window(app, schedule=False)
        try:
            record = {"id": new_id(), "kind": "transfer", "status": "committed",
                      "boxes": [], "result": {"destinations": [
                          {"status": "committed"}, {"status": "failed", "code": "CONFLICT"}],
                          "restart": [{"status": "not-restored", "code": "VPN_NOT_VERIFIED"}]}}
            w.accept_overview([], [record])
            self.assertIn("1/2 destinations committed", w.operation_notice.get_text())
            self.assertIn("1 prior sessions not fully restored", operation_description(record))
            record["status"] = "recovery_required"
            w.accept_overview([], [record])
            self.assertIn("1 need recovery", w.operation_notice.get_text())
        finally:
            w.destroy()
