"""Fresh GUI imports with both GTK major versions installed; synthetic CI only."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def run(code, *args):
    result = subprocess.run([sys.executable, "-B", "-c", code, *args], cwd=ROOT,
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        print(result.stderr[-4096:], flush=True)
        raise AssertionError(f"Fresh GUI subprocess exited {result.returncode}: {args}")
    print(result.stdout, end="", flush=True)


def main():
    # Prove GTK4/GDK4 is usable in a separate process, not merely installed.
    run('''import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gtk, Gdk
assert Gtk.get_major_version() == 4
print("PASS: GTK 4 and GDK 4 available in independent process")''')
    # Each module must be safe as the first application import. No test
    # imports GTK, GDK or VTE for the child before production code does.
    for module in ("agybox.gui", "agybox.files_view", "agybox.conversations_view"):
        run('''import importlib, os, sys, warnings
import gi
warnings.filterwarnings("error", category=gi.PyGIWarning)
assert not any("gi.repository." + name in sys.modules for name in ("Gtk", "Gdk", "Vte"))
importlib.import_module(sys.argv[1])
from agybox.gui import Gdk, Gtk, Vte, Window
assert gi.get_required_version("Gdk") == "3.0"
assert gi.get_required_version("Gtk") == "3.0"
assert gi.get_required_version("Vte") == "2.91"
assert Gtk.get_major_version() == 3
backend = Gdk.Display.get_default().__gtype__.name
expected = {"x11": "GdkX11Display", "wayland": "GdkWaylandDisplay"}[os.environ["GDK_BACKEND"]]
assert backend == expected, backend
app = Gtk.Application(application_id="io.agybox.ColdGuiTest")
assert app.register(None)
w = Window(app, schedule=False)
try:
    while Gtk.events_pending():
        Gtk.main_iteration_do(False)
    assert w.get_visible() and w.get_mapped()
    assert not w.rows and w.selected is None
    assert w.create_control.get_sensitive()
    print("PASS: fresh " + sys.argv[1] + " with GTK3/GDK3/VTE on " + backend)
finally:
    w.destroy()
''', module)


if __name__ == "__main__":
    main()
