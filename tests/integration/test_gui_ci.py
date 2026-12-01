"""Real GTK/VTE smoke on Xvfb; no privileged/live provider operation."""
import unittest
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gtk, Vte, Gdk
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
