"""Exercise the actual installed launcher and VTE under the synthetic owner."""
import fcntl
import os
from pathlib import Path
import pwd
import runpy
import socket
import sys
import tempfile
import termios
import time

BASE = Path('/opt/agy-box')
DESKTOP = Path('/usr/share/applications/io.agybox.Manager.desktop')
KEY = ('shell', 'offline')


def main(a, b):
    assert socket.gethostname() == 'agybox-fedora-ci'
    assert os.geteuid() == pwd.getpwnam('fedora').pw_uid != 0
    assert sys.dont_write_bytecode and sys.flags.isolated
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    gi.require_version('Vte', '2.91')
    from gi.repository import Gio, GLib, Gtk, Vte

    desktop = Gio.DesktopAppInfo.new_from_filename(str(DESKTOP))
    assert desktop is not None and desktop.get_executable() == str(BASE / 'agy-box')
    assert not desktop.get_boolean('Terminal')
    assert Gtk.get_major_version() == 3
    print('Installed GUI: GTK %d.%d; VTE %d.%d' % (Gtk.get_major_version(),
          Gtk.get_minor_version(), Vte.get_major_version(), Vte.get_minor_version()), flush=True)
    stage = 'startup'
    deadline = time.monotonic() + 120
    failure = None
    complete = False
    term = None
    started = time.monotonic()

    def advance(next_stage):
        nonlocal stage, deadline
        print(f'Installed GUI checkpoint: {stage}; elapsed_ms={int((time.monotonic()-started)*1000)}', flush=True)
        stage = next_stage
        deadline = time.monotonic() + 120

    def select(window, identifier):
        row, = [row for row in window.sidebar.get_children() if row.identifier == identifier]
        window.sidebar.select_row(row)
        assert window.selected == identifier
        return window.terminals[identifier]

    def tick():
        nonlocal term, failure, complete
        app = Gio.Application.get_default()
        window = getattr(app, 'window', None)
        try:
            if time.monotonic() >= deadline:
                raise AssertionError(f'GUI timeout at {stage}; ready={getattr(window,"ready",False)}')
            if window is None:
                return GLib.SOURCE_CONTINUE
            if stage == 'startup':
                if not window.get_visible() or not window.ready or set(window.rows) != {a, b}:
                    return GLib.SOURCE_CONTINUE
                assert Path(sys.modules['agybox.gui'].__file__).resolve().parent == (BASE / 'active' / 'agybox').resolve()
                assert window.create_control.get_sensitive() and window.settings_control.get_sensitive()
                assert window.rows[a]['offline'] and window.rows[a]['docker_state'] == 'running'
                assert not window.rows[a]['busy'] and window.rows[b]['docker_state'] in ('created', 'exited')
                # Stable launcher must hold its shared lifetime lock for the GUI.
                with (BASE / 'upgrade.lock').open('rb') as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        pass
                    else:
                        raise AssertionError('Installed launcher did not hold lifetime lock')
                view = select(window, a)
                assert not window.files.left.loaded and not window.files.right.loaded
                assert not window.conversations.loaded, 'Hidden metadata view loaded during terminal startup'
                assert view.offline.get_sensitive()
                view.offline.clicked()
                assert KEY in view.sessions
                term = view.sessions[KEY][0]
                assert not term.get_allow_hyperlink()
                advance('VTE attach')
            elif stage == 'VTE attach':
                assert window.terminals[a].sessions[KEY] == (term, True), 'VTE child exited before readiness'
                pty = term.get_pty()
                if pty is None or '/workspace$' not in (term.get_text_format(Vte.Format.TEXT) or ''):
                    return GLib.SOURCE_CONTINUE
                flags = termios.tcgetattr(pty.get_fd())[3]
                if flags & (termios.ECHO | termios.ICANON | termios.ISIG):
                    return GLib.SOURCE_CONTINUE
                term.feed_child(b"printf '%s' synthetic-vte > /workspace/agy-ci-vte; printf '[%s]\\n' agy-ci-vte-ok\n")
                advance('VTE command')
            elif stage == 'VTE command':
                assert window.terminals[a].sessions[KEY] == (term, True)
                if '[agy-ci-vte-ok]' not in (term.get_text_format(Vte.Format.TEXT) or ''):
                    return GLib.SOURCE_CONTINUE
                other = select(window, b)
                assert other is not window.terminals[a] and not other.sessions
                assert window.terminals[a].sessions[KEY] == (term, True)
                assert select(window, a).sessions[KEY] == (term, True)
                window.views.set_visible_child_name('files')
                advance('visible workspace panes')
            elif stage == 'visible workspace panes':
                left, right = window.files.left, window.files.right
                if not left.loaded or not right.loaded:
                    return GLib.SOURCE_CONTINUE
                assert (left.identifier, right.identifier) == (a, b)
                assert 'agy-ci-vte' in left.names.values() and 'agy-ci-vte' not in right.names.values()
                window.views.set_visible_child_name('conversations')
                advance('visible conversations')
            elif stage == 'visible conversations':
                if not window.conversations.loaded:
                    return GLib.SOURCE_CONTINUE
                assert window.conversations.identifier == a
                window.views.set_visible_child_name('terminal')
                assert window.terminals[a].sessions[KEY] == (term, True)
                term.feed_child(b'exit\n')
                advance('VTE child exit')
            elif stage == 'VTE child exit':
                if window.terminals[a].sessions[KEY][1]:
                    return GLib.SOURCE_CONTINUE
                advance('complete')
                complete = True
                window.destroy()
                app.quit()
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE
        except Exception as error:
            failure = f'{stage}: {type(error).__name__}: {error}'
            if term is not None:
                try:
                    print('Synthetic VTE tail:', repr((term.get_text_format(Vte.Format.TEXT) or '')[-1024:]), flush=True)
                except Exception as diagnostic_error:
                    print('VTE tail unavailable:', type(diagnostic_error).__name__, flush=True)
            if window is not None:
                window.destroy()
            if app is not None:
                app.quit()
            return GLib.SOURCE_REMOVE

    # Exercise the unmodified stable launcher (including its trust checks,
    # isolated imports, lifetime lock and GUI main) inside this isolated
    # test process. No production monkeypatch or replacement transport.
    with tempfile.TemporaryDirectory(prefix='agy-ci-gui-') as runtime:
        os.environ['XDG_RUNTIME_DIR'] = runtime
        sys.argv = [str(BASE / 'agy-box')]
        launch = runpy.run_path(sys.argv[0])['launch']
        GLib.timeout_add(200, tick)
        result = launch()
    assert result == 0 and complete and failure is None, (result, stage, failure)
    print('PASS: installed desktop entry, stable launcher, real GTK selection, owner helper, VTE command and lazy file/conversation views', flush=True)


if __name__ == '__main__':
    assert len(sys.argv) == 3 and sys.argv[1] != sys.argv[2]
    main(*sys.argv[1:])
