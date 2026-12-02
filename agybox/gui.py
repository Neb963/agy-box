"""Native GTK 3 desktop; privileged mutations only through typed helper requests."""
from __future__ import annotations

import json
import os
from pathlib import Path

import gi
gi.require_version("Gtk", "3.0")
# Gtk 3 can coexist with Gtk 4 on the host. Pin Gdk before importing
# it, even when Gtk has already been required but not yet imported.
gi.require_version("Gdk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gdk, Gio, GLib, Gtk, Vte

from .client import HELPER, Queue, call
from .errors import ManagerError


def button(label, callback, parent=None):
    result = Gtk.Button.new_with_label(label)
    result.connect("clicked", callback)
    if parent is not None:
        parent.pack_start(result, False, False, 0)
    return result


def label(text="", *, xalign=0):
    result = Gtk.Label(label=text, xalign=xalign)
    result.set_line_wrap(True)
    return result


def confirmation(parent, heading, explanation):
    dialog = Gtk.MessageDialog(transient_for=parent, modal=True,
                               message_type=Gtk.MessageType.WARNING,
                               buttons=Gtk.ButtonsType.OK_CANCEL, text=heading)
    dialog.format_secondary_text(explanation)
    accepted = dialog.run() == Gtk.ResponseType.OK
    dialog.destroy()
    return accepted


def dialog(parent, title, fields, *, accept="Apply", detail=None):
    d = Gtk.Dialog(title=title, transient_for=parent, modal=True)
    d.add_button("Cancel", Gtk.ResponseType.CANCEL)
    d.add_button(accept, Gtk.ResponseType.OK)
    grid = Gtk.Grid(column_spacing=12, row_spacing=8, margin=12)
    if detail:
        grid.attach(label(detail), 0, 0, 2, 1)
    for index, (name, widget) in enumerate(fields, start=1):
        l = label(name)
        if isinstance(widget, Gtk.Widget):
            l.set_mnemonic_widget(widget)
            widget.get_accessible().set_name(name)
        grid.attach(l, 0, index, 1, 1)
        grid.attach(widget, 1, index, 1, 1)
    d.get_content_area().pack_start(grid, True, True, 0)
    d.show_all()
    accepted = d.run() == Gtk.ResponseType.OK
    d.destroy()
    return accepted


def entry(value=""):
    w = Gtk.Entry()
    w.set_text(value)
    return w


def scroll(child):
    s = Gtk.ScrolledWindow()
    s.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    s.add(child)
    return s


class TerminalView(Gtk.Box):
    def __init__(self, window, identifier):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.window, self.identifier = window, identifier
        self.sessions = {}
        bar = Gtk.Box(spacing=5)
        self.pack_start(bar, False, False, 0)
        self.workspace = entry("")
        self.workspace.set_placeholder_text("Workspace path (blank = root)")
        self.workspace.get_accessible().set_name("Terminal workspace")
        bar.pack_start(self.workspace, True, True, 0)
        self.session = Gtk.ComboBoxText()
        for value in ["shell", "agy", *["shell-" + str(i) for i in range(1, 33)]]:
            self.session.append(value, "AGY" if value == "agy" else value.replace("shell", "Shell", 1))
        self.session.set_active_id("shell")
        self.session.get_accessible().set_name("Terminal session")
        bar.pack_start(self.session, False, False, 0)
        button("Open / reattach", lambda _: self.open(self.session.get_active_id(), "normal"), bar)
        button("Install / update AGY…", self.install_agy, bar)
        button("Version", self.version, bar)
        button("+ Shell", self.extra_shell, bar)
        self.offline = button("Offline shell", lambda _: self.open("shell", "offline"), bar)
        self.recovery = button("Recovery shell", lambda _: self.open("shell", "recovery"), bar)
        self.tabs = Gtk.Notebook()
        self.tabs.set_scrollable(True)
        self.pack_start(self.tabs, True, True, 0)
        self.hint = label("Select a session and open it. Closing a tab detaches; it does not stop the box.")
        self.pack_start(self.hint, False, False, 0)

    def update(self, row):
        available = row and not row["busy"] and row["docker_state"] == "running"
        self.offline.set_sensitive(bool(available and row["offline"]))
        self.recovery.set_sensitive(bool(available and row["offline"]))

    def install_agy(self, _):
        row = self.window.rows.get(self.identifier)
        if not row or row["busy"] or row["offline"] or row["docker_state"] != "running":
            return self.window.notice("Start the box with its selected verified VPN before installing AGY.")
        if confirmation(self.window, "Run the official AGY installer?", "Install or update in this box only, as agy. Existing updater locks are preserved. No login or prompt is automated."):
            self.window.submit("install-agy", {"box": self.identifier, "confirmed": True})

    def version(self, _):
        identifier = self.identifier
        self.window.request(lambda: self.window.transport("agy-version", identifier),
                            lambda r: self.window.notice(("Last observed AGY version: " if r.get("last_observed") else "AGY version: ") + r["version"]))

    def extra_shell(self, _):
        for n in range(1, 33):
            value = "shell-" + str(n)
            if (value, "normal") not in self.sessions:
                self.session.set_active_id(value)
                self.open(value, "normal")
                return

    def open(self, session, mode, *, workspace=None, native_id=None):
        if not self.window.ready:
            self.window.notice("Complete startup recovery before attaching.")
            return
        row = self.window.rows.get(self.identifier)
        if not row or row["busy"] or row["docker_state"] != "running":
            self.window.notice("Start this box and wait for operations to settle before attaching.")
            return
        if mode == "normal" and row["offline"]:
            self.window.notice("The box is explicitly offline. Choose Offline shell or Reconnect.")
            return
        if mode == "recovery" and not confirmation(self.window, "Open recovery shell?",
                                                   "This is an isolated shell without managed keyring initialization."):
            return
        key = (session, mode) if native_id is None else (native_id, "native")
        existing = self.sessions.get(key)
        if existing is not None:
            widget, alive = existing
            if alive:
                self.tabs.set_current_page(self.tabs.page_num(widget))
                widget.grab_focus()
                return
            self.close(key)
        term = Vte.Terminal()
        term.set_allow_hyperlink(False)
        term.set_scrollback_lines(10000)
        term.get_accessible().set_name("Terminal " + session)
        term.connect("key-press-event", self.keys)
        title = Gtk.Box(spacing=5)
        title.pack_start(label(("Resume " + native_id[:8] + " · unverified") if native_id else session + (" · offline" if mode != "normal" else "")), True, True, 0)
        close = Gtk.Button.new_from_icon_name("window-close-symbolic", Gtk.IconSize.MENU)
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.get_accessible().set_name("Detach terminal")
        close.connect("clicked", lambda *_: self.close(key))
        title.pack_start(close, False, False, 0)
        self.tabs.append_page(term, title)
        self.sessions[key] = (term, True)
        term.connect("child-exited", lambda *_: self.exited(key, term))
        self.show_all()
        self.tabs.set_current_page(self.tabs.page_num(term))
        path = self.workspace.get_text() if workspace is None else workspace
        argv = [*HELPER, "terminal", self.identifier, session, path, mode]
        if native_id is not None:
            argv = [*HELPER, "resume", self.identifier, native_id, path]
        def spawned(_terminal, pid, error, *_):
            if error is not None or pid < 0:
                self.exited(key, term)
                self.window.notice("Terminal attach failed. Verify runtime, relay, and private authentication.")
        term.spawn_async(Vte.PtyFlags.DEFAULT, "/", argv,
                         ["PATH=/usr/bin:/usr/sbin", "LANG=C.UTF-8", "LC_ALL=C.UTF-8", "TERM=xterm-256color"],
                         GLib.SpawnFlags.DEFAULT, None, None, -1, None, spawned, None)
        term.grab_focus()

    @staticmethod
    def keys(term, event):
        mask = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        if event.state & mask == mask:
            key = Gdk.keyval_to_lower(event.keyval)
            if key == Gdk.KEY_c:
                term.copy_clipboard_format(Vte.Format.TEXT)
                return True
            if key == Gdk.KEY_v:
                term.paste_clipboard()
                return True
        return False

    def exited(self, key, term):
        if key in self.sessions and self.sessions[key][0] is term:
            self.sessions[key] = (term, False)
            self.hint.set_text("Terminal detached or exited. Open / reattach to reconnect.")

    def close(self, key):
        value = self.sessions.pop(key, None)
        if value:
            widget, _ = value
            index = self.tabs.page_num(widget)
            if index >= 0:
                self.tabs.remove_page(index)
            widget.destroy()


class Window(Gtk.ApplicationWindow):
    def __init__(self, application, *, transport=call, schedule=True):
        super().__init__(application=application, title="agy-box")
        self.set_default_size(1180, 760)
        self.transport = transport
        self.rows = {}
        self.selected = None
        self.serial = 0
        self.alive = True
        self.polling = False
        self.ready = not schedule
        self.starting = False
        self.terminals = {}
        self.operations = []
        self.inflight = set()
        self.distributions = {}
        self.queue = Queue(lambda cb, value, error: GLib.idle_add(self.deliver, cb, value, error))
        self.connect("destroy", self.closed)
        header = Gtk.HeaderBar(title="agy-box", show_close_button=True)
        self.set_titlebar(header)
        self.create_control = button("+ New box", lambda _: self.create())
        header.pack_start(self.create_control)
        self.settings_control = button("Settings", lambda _: self.settings())
        header.pack_end(self.settings_control)
        self.startup_control = button("Retry startup", lambda _: self.startup())
        header.pack_end(self.startup_control)
        header.pack_end(button("Operations", lambda _: self.operation_window()))
        header.pack_end(button("Backups", lambda _: self.request(lambda: self.transport("backups"), self.backup_window)))
        header.pack_end(button("Diagnostics", lambda _: self.request(lambda: self.transport("doctor"), self.diagnostic_preview)))
        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, margin=8)
        self.add(layout)
        self.message = label("Loading managed boxes…")
        layout.pack_start(self.message, False, False, 0)
        self.operation_notice = label("")
        layout.pack_start(self.operation_notice, False, False, 0)
        self.log_warning = label("")
        layout.pack_start(self.log_warning, False, False, 0)
        self.catalog_notice, self.disk_notice = label(""), label("")
        layout.pack_start(self.catalog_notice, False, False, 0)
        layout.pack_start(self.disk_notice, False, False, 0)
        split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        split.set_position(235)
        layout.pack_start(split, True, True, 0)
        self.sidebar = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.sidebar.get_accessible().set_name("Managed boxes")
        self.sidebar.connect("row-selected", self.select)
        split.pack1(scroll(self.sidebar), resize=False, shrink=False)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        split.pack2(content, resize=True, shrink=False)
        self.status = label("No box selected")
        content.pack_start(self.status, False, False, 0)
        actions = Gtk.Box(spacing=5)
        content.pack_start(actions, False, False, 0)
        self.controls = {}
        for command, caption in (("start", "Start"), ("stop", "Stop"), ("reconnect", "Reconnect"),
                                 ("observe", "Check relay"), ("offline-start", "Start offline"),
                                 ("retry-create", "Retry creation"), ("rebuild", "Rebuild"), ("delete", "Delete")):
            self.controls[command] = button(caption, lambda _, c=command: self.action(c), actions)
        self.controls["switch-relay"] = button("Relay…", lambda _: self.switch(), actions)
        self.controls["configure-box"] = button("Limits…", lambda _: self.configure(), actions)
        self.views = Gtk.Stack()
        switcher = Gtk.StackSwitcher(stack=self.views)
        content.pack_start(switcher, False, False, 0)
        content.pack_start(self.views, True, True, 0)
        self.terminal_stack = Gtk.Stack()
        self.terminal_stack.add_named(label("Create or select a box."), "empty")
        self.views.add_titled(self.terminal_stack, "terminal", "Terminal")
        self.files = self.make_files()
        self.conversations = self.make_conversations()
        self.views.add_titled(self.files, "files", "Files")
        self.views.add_titled(self.conversations, "conversations", "Conversations")
        self.views.set_visible_child_name("terminal")
        self.views.connect("notify::visible-child-name", self.refresh_visible_view)
        self.operation_dialog = None
        self.operation_store = None
        self.show_all()
        self.update_selected()
        if schedule:
            self.startup()
            GLib.timeout_add_seconds(2, self.refresh)
            GLib.timeout_add_seconds(60, self.refresh_space)
            GLib.timeout_add_seconds(3600, self.refresh_catalog)

    def refresh_visible_view(self, *_):
        # Hidden metadata views must not take locks while a terminal opens.
        # Entering a view refreshes its current selection, not a stale cache.
        visible = self.views.get_visible_child_name()
        if visible == "files":
            self.files.left.refresh()
            self.files.right.refresh()
        elif visible == "conversations":
            self.conversations.refresh()

    def startup(self):
        if self.starting:
            return
        self.starting, self.ready = True, False
        self.update_selected()
        self.notice("Checking host and recovering interrupted operations…")
        def done(result, error):
            self.starting = False
            self.ready = error is None
            if error:
                self.notice(error.message + " Use Operations to recover, then Retry startup.")
            elif result.get("pending_operations") or result.get("runtime_reconciliation"):
                self.notice("Startup checked. Review pending recovery and runtime reconciliation in Operations.")
            else:
                self.notice("Host preflight complete.")
            self.update_selected()
            self.refresh()
            if self.ready:
                self.refresh_catalog()
                self.refresh_space()
        self.queue.submit(lambda: self.transport("startup"), done)

    def refresh_catalog(self, force=False):
        if not self.alive:
            return GLib.SOURCE_REMOVE
        if self.ready:
            def shown(result):
                self.catalog_notice.set_text("Relay catalog: stale cache. Refresh in Settings." if result["stale"] else
                                             f"Relay catalog: {len(result['catalog']['relays'])} relays.")
            self.request(lambda: self.transport("catalog-refresh" if force else "catalog"), shown,
                         error=lambda error: self.catalog_notice.set_text("Relay catalog: " + error.message))
        return GLib.SOURCE_CONTINUE

    def refresh_space(self):
        if not self.alive:
            return GLib.SOURCE_REMOVE
        def shown(result):
            parts, warnings = [], []
            for key, name in (("managed", "Box data"), ("docker", "Docker")):
                value = result.get(key)
                parts.append(name + ": " + (f"{value['free'] / 1024**3:.1f} GiB free" if value else "Unavailable"))
                if value and value["warning"]:
                    warnings.append(name)
            self.disk_notice.set_text(" · ".join(parts) + (" · Low space: " + ", ".join(warnings) if warnings else ""))
        self.request(lambda: self.transport("disk-space"), shown,
                     error=lambda error: self.disk_notice.set_text("Disk space unavailable: " + error.code))
        return GLib.SOURCE_CONTINUE

    def backup_window(self, result):
        d = Gtk.Dialog(title="Retained backups", transient_for=self, modal=True)
        d.set_default_size(900, 440)
        d.add_button("Close", Gtk.ResponseType.CLOSE)
        d.add_button("Permanently purge…", Gtk.ResponseType.APPLY)
        store = Gtk.ListStore(str, str, str, str, str, int)
        from .files_view import visible
        for item in result["backups"]:
            name = self.rows.get(item["box"], {}).get("box", {}).get("name", item["box"])
            store.append([visible(name), visible(item["path"]), item["kind"], item["created_utc"],
                          item["operation"], item["index"]])
        tree = Gtk.TreeView(model=store)
        for i, title in enumerate(("Box", "Backup", "Kind", "Created UTC")):
            column = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=i)
            column.set_resizable(True)
            tree.append_column(column)
        d.get_content_area().pack_start(label("Purging permanently removes the selected retained copy. Unresolved data is protected."), False, False, 8)
        d.get_content_area().pack_start(scroll(tree), True, True, 0)
        d.show_all()
        response = d.run()
        model, it = tree.get_selection().get_selected()
        row = tuple(model[it]) if it is not None else None
        d.destroy()
        if response != Gtk.ResponseType.APPLY or row is None:
            return
        item = next((v for v in result["backups"] if v["operation"] == row[4] and v["index"] == row[5]), None)
        if item and confirmation(self, "Permanently purge selected backup?",
                                 "This cannot be undone. For a deleted box, the unlock secret is removed only when no other retained private archive needs it."):
            self.submit("purge-backup", {"box": item["box"], "backup": item["operation"],
                                         "index": item["index"], "confirmed": True})

    def diagnostic_preview(self, report):
        import json
        import zipfile
        raw = json.dumps(report, ensure_ascii=True, indent=2) + "\n"
        dialog = Gtk.Dialog(title="Local support preview", transient_for=self, modal=True)
        dialog.set_default_size(760, 540)
        dialog.add_button("Close", Gtk.ResponseType.CLOSE)
        dialog.add_button("Save local ZIP…", Gtk.ResponseType.APPLY)
        view = Gtk.TextView(editable=False, monospace=True)
        view.get_buffer().set_text(raw)
        dialog.get_content_area().pack_start(scroll(view), True, True, 0)
        dialog.show_all()
        response = dialog.run()
        dialog.destroy()
        if response != Gtk.ResponseType.APPLY:
            return
        picker = Gtk.FileChooserDialog(title="Save local diagnostics", transient_for=self,
                                       action=Gtk.FileChooserAction.SAVE)
        picker.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Save", Gtk.ResponseType.OK)
        picker.set_current_name("agy-box-diagnostics.zip")
        accepted = picker.run() == Gtk.ResponseType.OK
        path = picker.get_filename()
        picker.destroy()
        if accepted and path:
            try:
                with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr("diagnostics.json", raw)
                self.notice("Saved local diagnostics. Nothing was uploaded.")
            except OSError:
                self.notice("Cannot save diagnostics. Choose a new writable path.")

    def make_files(self):
        from .files_view import FilesView
        return FilesView(self)

    def make_conversations(self):
        from .conversations_view import ConversationsView
        return ConversationsView(self)

    def closed(self, *_):
        self.alive = False
        self.queue.close()

    def deliver(self, callback, result, error):
        if self.alive:
            callback(result, error)
        return GLib.SOURCE_REMOVE

    def notice(self, text):
        if self.alive:
            self.message.set_text(str(text))

    def request(self, fn, done, *, error=None):
        def callback(result, failure):
            if failure is not None:
                (error or (lambda e: self.notice(e.message)))(failure)
            else:
                done(result)
        self.queue.submit(fn, callback)

    def refresh(self):
        if not self.alive:
            return GLib.SOURCE_REMOVE
        if self.polling:
            return GLib.SOURCE_CONTINUE
        self.polling = True
        def work():
            return (self.transport("overview")["boxes"], self.transport("operations")["operations"])
        def done(result, error):
            self.polling = False
            if error:
                if error.code != "BOX_BUSY":
                    self.notice(error.message)
                return
            self.accept_overview(*result)
        self.queue.submit(work, done)
        return GLib.SOURCE_CONTINUE

    @staticmethod
    def state_text(row):
        if row["busy"]:
            return "Recovery required" if row.get("operation_state") == "recovery_required" else "Busy"
        if row.get("offline") and row["docker_state"] == "running":
            return "Offline"
        return {"created": "Stopped", "exited": "Stopped", "running": "Running",
                "unprovisioned": "Unprovisioned"}.get(row["docker_state"], row["docker_state"].capitalize())

    def accept_overview(self, rows, operations):
        previous = self.selected
        new = {row["box"]["id"]: row for row in rows}
        signature = [(k, v["box"]["name"], self.state_text(v)) for k, v in new.items()]
        old_signature = [(k, v["box"]["name"], self.state_text(v)) for k, v in self.rows.items()]
        self.rows = new
        self.operations = operations
        warnings = [o for o in operations if (o.get("result") or {}).get("logging_warning")]
        self.log_warning.set_text("Warning: local logging failed for a recorded operation. Recovery evidence is kept separately; inspect Diagnostics." if warnings else "")
        if signature != old_signature:
            # Rebuilding the sidebar must not generate actions against a
            # different box; only UUIDs, never row positions, are used.
            self.sidebar.handler_block_by_func(self.select)
            for child in self.sidebar.get_children():
                self.sidebar.remove(child)
            chosen = None
            for identifier, row in new.items():
                r = Gtk.ListBoxRow()
                r.identifier = identifier
                panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin=8, spacing=3)
                panel.pack_start(label(row["box"]["name"]), False, False, 0)
                panel.pack_start(label(self.state_text(row)), False, False, 0)
                r.add(panel)
                self.sidebar.add(r)
                if identifier == previous:
                    chosen = r
            if chosen is None and self.sidebar.get_children():
                chosen = self.sidebar.get_children()[0]
            self.sidebar.select_row(chosen)
            self.sidebar.handler_unblock_by_func(self.select)
            self.sidebar.show_all()
            self.set_selection(chosen.identifier if chosen else None, synchronize_views=True)
        else:
            self.update_selected()
        for identifier in list(self.terminals):
            if identifier not in new:
                self.terminals[identifier].destroy()
                del self.terminals[identifier]
        self.update_operations()
        self.advance_distributions()

    def select(self, _, row):
        self.set_selection(row.identifier if row else None)

    def set_selection(self, identifier, *, synchronize_views=False):
        changed = identifier != self.selected
        if changed:
            self.serial += 1
            self.selected = identifier
        if changed or synchronize_views:
            self.files.select_box(identifier)
            self.conversations.select_box(identifier)
        if identifier in self.rows:
            if identifier not in self.terminals:
                view = TerminalView(self, identifier)
                self.terminals[identifier] = view
                self.terminal_stack.add_named(view, identifier)
                view.show_all()
            self.terminal_stack.set_visible_child_name(identifier)
        else:
            self.terminal_stack.set_visible_child_name("empty")
        self.update_selected()

    def update_selected(self):
        self.create_control.set_sensitive(self.ready)
        self.settings_control.set_sensitive(self.ready)
        self.startup_control.set_sensitive(not self.ready and not self.starting)
        row = self.rows.get(self.selected)
        for control in self.controls.values():
            control.set_sensitive(False)
        if not row:
            self.status.set_text("No box selected")
            return
        box = row["box"]
        observation = row.get("observation")
        message = self.state_text(row) + "  ·  Relay: " + box["relay"]
        if "memory_mib" in box:
            message += f"  ·  {box['memory_mib']} MiB · {box['cpus']} CPUs · MTU {box['mtu']}"
        if observation:
            message += "  ·  Last observation: " + observation["status"] + " (" + observation["observed_utc"] + ")"
            if observation.get("observed_exit"):
                message += "  ·  Exit: " + observation["observed_exit"]
        if row.get("error"):
            message += "  ·  " + row["error"]
        self.status.set_text(message)
        if self.ready and not row["busy"] and self.selected not in self.inflight:
            runtime = row["docker_state"]
            if runtime in ("created", "exited"):
                for key in ("start", "offline-start", "switch-relay", "rebuild", "delete", "configure-box"):
                    self.controls[key].set_sensitive(True)
            elif runtime == "running":
                for key in ("stop", "reconnect", "observe", "switch-relay"):
                    self.controls[key].set_sensitive(True)
            elif runtime == "unprovisioned":
                self.controls["retry-create"].set_sensitive(True)
                self.controls["switch-relay"].set_sensitive(True)
                self.controls["delete"].set_sensitive(True)
                self.controls["configure-box"].set_sensitive(True)
        if self.selected in self.terminals:
            self.terminals[self.selected].update(row)

    def submit(self, command, parameters, *, callback=None):
        if not self.ready:
            self.notice("Complete startup recovery before making changes.")
            return
        identifier = parameters.get("box")
        if identifier is not None and identifier in self.inflight:
            return
        if identifier is not None:
            self.inflight.add(identifier)
        self.update_selected()
        def done(result, error):
            self.inflight.discard(identifier)
            if error:
                self.notice(error.message)
            else:
                self.notice(command + " queued: " + result["operation"])
                if callback:
                    callback(result["operation"])
            self.update_selected()
            self.refresh()
        self.queue.submit(lambda: self.transport("submit", data={"command": command, "parameters": parameters}), done)

    def action(self, command):
        identifier = self.selected
        row = self.rows.get(identifier)
        if not row or row["busy"]:
            return
        p = {"box": identifier}
        explanation = {
            "stop": "Active terminal processes end. Persistent data and credentials remain.",
            "reconnect": "The selected box will stop and restart with its selected relay.",
            "offline-start": "Start with no tunnel or external network. Normal AGY attachment is unavailable.",
            "rebuild": "Replace system packages and preserve a protected private rollback backup. The box remains stopped.",
            "delete": "Retire this container and preserve its private data in a recoverable backup.",
        }.get(command)
        if explanation and not confirmation(self, self.controls[command].get_label() + " " + row["box"]["name"] + "?", explanation):
            return
        if command in ("rebuild", "delete"):
            p["confirmed"] = True
        self.submit(command, p)

    def configure(self):
        identifier = self.selected
        row = self.rows.get(identifier)
        if not row or row["busy"] or row["docker_state"] not in ("created", "exited", "unprovisioned"):
            return self.notice("Stop the selected box before changing limits.")
        box = row["box"]
        d = Gtk.Dialog(title="Resource limits", transient_for=self, modal=True)
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("Apply", Gtk.ResponseType.OK)
        memory = Gtk.SpinButton.new_with_range(6, max(32768, box["memory_mib"]), 1)
        cpu = Gtk.SpinButton.new_with_range(1, max(os.cpu_count() or 1, box["cpus"]), 1)
        mtu = Gtk.SpinButton.new_with_range(576, 1500, 1)
        memory.set_value(box["memory_mib"]); cpu.set_value(box["cpus"]); mtu.set_value(box["mtu"])
        grid = Gtk.Grid(column_spacing=12, row_spacing=8, margin=12)
        grid.attach(label("Change limits without replacing the stopped box or its installed packages."), 0, 0, 2, 1)
        for n, (caption, widget) in enumerate((("Memory MiB", memory), ("CPUs", cpu), ("Tunnel MTU", mtu)), 1):
            widget.get_accessible().set_name(caption)
            grid.attach(label(caption), 0, n, 1, 1)
            grid.attach(widget, 1, n, 1, 1)
        d.get_content_area().add(grid)
        d.show_all()
        accepted = d.run() == Gtk.ResponseType.OK
        values = {"box": identifier, "memory_mib": memory.get_value_as_int(), "cpus": cpu.get_value_as_int(),
                  "mtu": mtu.get_value_as_int()}
        d.destroy()
        if accepted:
            if self.selected != identifier:
                return self.notice("Selection changed; select the box again.")
            self.submit("configure-box", values)

    def relay_dialog(self, title, initial, callback, *, create=False, force=False, draft=None):
        def loaded(result):
            relays = result["catalog"]["relays"]
            relay = Gtk.ComboBoxText()
            search = Gtk.SearchEntry()
            search.set_placeholder_text("Hostname, country or city")
            by_name = {r["hostname"]: r for r in relays}
            selected = initial
            def filter_relays(_=None):
                nonlocal selected
                selected = relay.get_active_id() or selected
                relay.remove_all()
                needle = search.get_text().casefold().strip()
                if initial and initial not in by_name:
                    relay.append(initial, initial + " · Missing from catalog")
                for r in relays:
                    if r["hostname"] == initial or any(needle in r[k].casefold() for k in ("hostname", "country", "city")):
                        relay.append(r["hostname"], r["hostname"] + " · " + r["city"] + ", " + r["country"]
                                     + (" · Active" if r["active"] else " · Inactive"))
                if selected:
                    relay.set_active_id(selected)
            search.connect("search-changed", filter_relays)
            filter_relays()
            values = draft or {}
            name = entry(values.get("name", "New box"))
            memory = Gtk.SpinButton.new_with_range(256, 32768, 256)
            cpu = Gtk.SpinButton.new_with_range(1, max(1, os.cpu_count() or 1), 1)
            mtu = Gtk.SpinButton.new_with_range(576, 1500, 1)
            mtu.set_value(values.get("mtu", 1280))
            memory.set_value(values.get("memory_mib", 2048))
            cpu.set_value(values.get("cpus", min(2, os.cpu_count() or 1)))
            fields = [("Search relay", search), ("Relay", relay)]
            if create:
                fields = [("Name", name), *fields, ("Memory MiB", memory), ("CPUs", cpu), ("Tunnel MTU", mtu)]
            detail = "Stale cached catalog; Refresh catalog to retry." if result["stale"] else "Choose an exact active relay."
            d = Gtk.Dialog(title=title, transient_for=self, modal=True)
            d.add_button("Cancel", Gtk.ResponseType.CANCEL)
            d.add_button("Refresh catalog", 10)
            d.add_button("Apply", Gtk.ResponseType.OK)
            grid = Gtk.Grid(column_spacing=12, row_spacing=8, margin=12)
            grid.attach(label(detail), 0, 0, 2, 1)
            for n, (caption, widget) in enumerate(fields, 1):
                grid.attach(label(caption), 0, n, 1, 1)
                widget.get_accessible().set_name(caption)
                grid.attach(widget, 1, n, 1, 1)
            d.get_content_area().add(grid)
            d.show_all()
            response = d.run()
            selected = relay.get_active_id()
            values = {"relay": selected}
            if create:
                values.update(name=name.get_text(), memory_mib=memory.get_value_as_int(), cpus=cpu.get_value_as_int(),
                              mtu=mtu.get_value_as_int())
            d.destroy()
            if response == 10:
                return self.relay_dialog(title, selected or initial, callback, create=create, force=True, draft=values)
            if response == Gtk.ResponseType.OK:
                if not selected or not by_name.get(selected, {}).get("active"):
                    return self.notice("Choose an exact active relay. Missing or inactive selections cannot start a new tunnel.")
                callback(values)
        self.request(lambda: self.transport("catalog-refresh" if force else "catalog"), loaded,
                     error=lambda error: self.notice(error.message + " Refresh catalog in Settings, then retry."))

    def create(self):
        self.relay_dialog("Create box", "", lambda p: self.submit("create", p), create=True)

    def switch(self):
        identifier = self.selected
        row = self.rows.get(identifier)
        if not row:
            return
        def selected(p):
            if identifier not in self.rows:
                return
            running = self.rows[identifier]["docker_state"] == "running"
            if running and not confirmation(self, "Switch selected relay?",
                                            "This interrupts the selected box's terminal sessions."):
                return
            self.submit("switch-relay", dict(p, box=identifier, confirmed=running))
        self.relay_dialog("Select relay", row["box"]["relay"], selected)

    def operation_window(self):
        if self.operation_dialog:
            self.operation_dialog.present()
            return
        d = Gtk.Window(title="Operations", transient_for=self, default_width=860, default_height=420)
        d.connect("destroy", self.close_operations)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=10)
        d.add(outer)
        self.operation_store = Gtk.ListStore(str, str, str, str, str)
        view = Gtk.TreeView(model=self.operation_store)
        for index, heading in enumerate(("ID", "Operation", "Status", "Boxes", "Result")):
            renderer = Gtk.CellRendererText(ellipsize=3)
            column = Gtk.TreeViewColumn(heading, renderer, text=index)
            column.set_resizable(True)
            view.append_column(column)
        outer.pack_start(scroll(view), True, True, 0)
        controls = Gtk.Box(spacing=5)
        outer.pack_start(controls, False, False, 0)
        def selected(command):
            model, it = view.get_selection().get_selected()
            if it is not None:
                value = model[it][0]
                self.request(lambda: self.transport(command, value), lambda _: self.refresh())
        button("Cancel before commit", lambda _: selected("cancel"), controls)
        button("Retry recovery", lambda _: selected("recover"), controls)
        def details(_):
            model, it = view.get_selection().get_selected()
            if it is None:
                return
            record = next((o for o in self.operations if o["id"] == model[it][0]), None)
            if record is None:
                return
            result = record.get("result") or {}
            from .errors import operation_failure
            code = result.get("code")
            text = ""
            if code:
                observed, action = operation_failure(code)
                text = code + "\n" + observed + "\n" + action + "\n\n"
            for item in result.get("destinations", []) + result.get("restart", []):
                if item.get("code"):
                    observed, action = operation_failure(item["code"])
                    text += f"{item.get('box', 'Box')}: {item['code']}\n{observed}\n{action}\n\n"
            d = Gtk.Dialog(title="Operation details", transient_for=self, modal=True)
            d.set_default_size(760, 440)
            d.add_button("Close", Gtk.ResponseType.CLOSE)
            detail = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
            detail.get_buffer().set_text(text + json.dumps(record, indent=2, ensure_ascii=True))
            d.get_content_area().pack_start(scroll(detail), True, True, 0)
            d.show_all()
            d.run()
            d.destroy()
        button("Details…", details, controls)
        def retry_snapshot(_):
            model, it = view.get_selection().get_selected()
            if it is None:
                return
            operation = model[it][0]
            record = next((o for o in self.operations if o["id"] == operation), None)
            if not record or record["kind"] != "transfer" or record["status"] not in ("committed", "failed", "rolled_back"):
                return self.notice("Select a settled transfer with retained content.")
            from .files_view import choose_destinations
            result = record.get("result") or {}
            snapshot = result.get("snapshot") or operation
            policy = choose_destinations(self, None, None, "Retry uncommitted destinations")
            if policy:
                self.submit("transfer", dict(policy, snapshot=snapshot))
        button("Retry retained snapshot…", retry_snapshot, controls)
        button("Refresh", lambda _: self.refresh(), controls)
        self.operation_dialog = d
        self.update_operations()
        d.show_all()

    def close_operations(self, *_):
        self.operation_dialog = None
        self.operation_store = None

    def update_operations(self):
        from .errors import operation_description
        active = sum(o["status"] in ("intent", "active") for o in self.operations)
        recovery = sum(o["status"] == "recovery_required" for o in self.operations)
        latest = self.operations[0] if self.operations else None
        message = f"Operations: {active} active · {recovery} need recovery"
        if latest:
            message += f" · Latest {latest['kind']}: {operation_description(latest)}"
        self.operation_notice.set_text(message)
        if self.operation_store is None:
            return
        # Avoid clearing the selected row on every unchanged poll.
        values = [(o["id"], o["kind"], operation_description(o),
                   ", ".join(self.rows.get(v, {}).get("box", {}).get("name", v) for v in o["boxes"]),
                   json.dumps(o["result"], ensure_ascii=True)[:1000] if o.get("result") is not None else "")
                  for o in self.operations]
        if [tuple(row) for row in self.operation_store] != values:
            self.operation_store.clear()
            for value in values:
                self.operation_store.append(value)

    def import_device(self):
        d = Gtk.FileChooserDialog(title="Import WireGuard device configuration", transient_for=self,
                                  action=Gtk.FileChooserAction.OPEN)
        d.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Import", Gtk.ResponseType.OK)
        selected = d.get_filename() if d.run() == Gtk.ResponseType.OK else None
        d.destroy()
        if selected:
            def work():
                with open(selected, "rb") as stream:
                    data = stream.read(65537)
                if len(data) > 65536:
                    raise ManagerError("INVALID_CONFIG", "Configuration exceeds the input bound.")
                return self.transport("import-device", data=data)
            self.notice("Importing WireGuard device configuration…")
            self.request(work, lambda _: self.notice("Device configuration imported. Select a box and click Start."),
                         error=lambda failure: self.notice(f"{failure.code}: {failure.message}"))

    def settings(self):
        def opened(result):
            profile = result["profile"]
            d = Gtk.Dialog(title="Settings", transient_for=self, modal=True)
            d.add_button("Close", Gtk.ResponseType.CLOSE)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=14)
            d.get_content_area().add(box)
            box.pack_start(label("Mullvad · one approved WireGuard device"), False, False, 0)
            button("Import device configuration…", lambda _: d.response(12), box)
            button("Refresh relay catalog", lambda _: self.refresh_catalog(force=True), box)
            box.pack_start(label("GitHub · one approved native credential"), False, False, 0)
            box.pack_start(label((profile["name"] + " · " + profile["email"] +
                                  " · generation " + str(profile["generation"]) +
                                  " · pending " + str(len(result["pending"]))) if profile else "No approved credential."), False, False, 0)
            box.pack_start(label("Run native gh auth login --hostname github.com --git-protocol https --insecure-storage in the chosen box; verify it before capture."), False, False, 0)
            capture = button("Capture approved native file…", lambda _: (d.response(10)), box)
            retry = button("Retry pending copies…", lambda _: d.response(11), box)
            retry.set_sensitive(bool(profile and result["pending"]))
            d.show_all()
            response = d.run()
            d.destroy()
            if response == 10:
                self.capture_github(profile)
            elif response == 11:
                self.distribute(profile["generation"])
            elif response == 12:
                # Close the modal Settings window before selecting a file.
                # Import success/failure belongs in the visible main status.
                self.import_device()
        self.request(lambda: self.transport("github-status"), opened)

    def capture_github(self, profile):
        if not self.rows:
            self.notice("Create a box and perform native GitHub login first.")
            return
        source = Gtk.ComboBoxText()
        for identifier, row in self.rows.items():
            source.append(identifier, row["box"]["name"])
        source.set_active_id(self.selected or next(iter(self.rows)))
        name = entry(profile["name"] if profile else "")
        email = entry(profile["email"] if profile else "")
        leave = Gtk.CheckButton(label="Leave affected boxes stopped")
        d = Gtk.Dialog(title="Approve native GitHub credential", transient_for=self, modal=True)
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("Approve and distribute", Gtk.ResponseType.OK)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7, margin=12)
        for n, w in (("Native login source", source), ("Author name", name), ("Author email", email)):
            box.pack_start(label(n), False, False, 0)
            w.get_accessible().set_name(n)
            box.pack_start(w, False, False, 0)
        box.pack_start(label("Approve capture only after verifying native login. Running affected boxes stop, then restart if safe. Busy copies remain pending."), False, False, 0)
        box.pack_start(leave, False, False, 0)
        d.get_content_area().add(box)
        d.show_all()
        if d.run() == Gtk.ResponseType.OK:
            p = {"box": source.get_active_id(), "name": name.get_text(), "email": email.get_text(),
                 "approved": True, "confirmed": True, "leave_stopped": leave.get_active()}
            d.destroy()
            self.submit("capture-github", p, callback=lambda op: self.distributions.update({op: p["leave_stopped"]}))
        else:
            d.destroy()

    def advance_distributions(self):
        for operation in list(self.distributions):
            row = next((r for r in self.operations if r["id"] == operation), None)
            if row is None or row["status"] not in ("committed", "rolled_back", "failed"):
                continue
            leave = self.distributions.pop(operation)
            if row["status"] == "committed" and row.get("result", {}).get("profile"):
                self.distribute(row["result"]["profile"]["generation"], leave=leave, confirmed=True)

    def distribute(self, generation, *, leave=False, confirmed=False):
        if not confirmed and not confirmation(self, "Distribute approved credential?",
                                             "Stop affected running boxes, copy the approved generation, then restore safe prior runtime state."):
            return
        def done(result):
            queued = sum("operation" in r for r in result["destinations"])
            self.notice(f"Credential copies queued: {queued}. Busy or failed boxes remain pending.")
            self.refresh()
        self.request(lambda: self.transport("distribute-github", data={"generation": generation, "confirmed": True, "leave_stopped": leave}), done)


class Application(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="io.agybox.Manager", flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.window = None

    def do_activate(self):
        if self.window is None:
            self.window = Window(self)
            self.window.connect("destroy", lambda *_: setattr(self, "window", None))
        self.window.present()


def main(argv):
    if argv:
        return 2
    return Application().run(["agy-box"])
