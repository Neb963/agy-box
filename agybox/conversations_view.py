"""Separate Markdown and native conversation actions; no prompt automation."""
from gi.repository import Gdk, Gtk
from .gui import button, label, scroll, entry
from .files_view import choose_destinations, visible, import_host, export_host


class ConversationsView(Gtk.Box):
    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        self.window, self.identifier, self.serial = window, None, 0
        self.rows = {}
        self.loaded = False
        bar = Gtk.Box(spacing=6)
        self.pack_start(bar, False, False, 0)
        button("Refresh", lambda _: self.refresh(), bar)
        button("Copy native conversation…", lambda _: self.copy("native"), bar)
        button("Copy AGY MD…", lambda _: self.copy("markdown"), bar)
        button("Resume…", self.resume, bar)
        local = Gtk.Box(spacing=6)
        self.pack_start(local, False, False, 0)
        button("Import Markdown…", lambda _: import_host(window, self.identifier, scope="markdown"), local)
        button("Export Markdown…", lambda _: export_host(window, self.identifier, self.selected(), "markdown"), local)
        self.store = Gtk.ListStore(str, str, str, str, str)
        self.tree = Gtk.TreeView(model=self.store)
        self.tree.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
        self.tree.get_accessible().set_name("Local AGY conversations")
        for i, name in enumerate(("Conversation ID", "Title", "Workspace", "Native pair", "MD source")):
            self.tree.append_column(Gtk.TreeViewColumn(name, Gtk.CellRendererText(), text=i))
        self.pack_start(scroll(self.tree), True, True, 0)
        self.pack_start(label("Native copy preserves the ID and database/brain pair. Resume is an explicit interactive action, not a verified continuation. Markdown is an independent local context handoff."), False, False, 0)
        self.handoffs = Gtk.ComboBoxText()
        self.handoffs.get_accessible().set_name("Existing Markdown handoff")
        self.pack_start(label("Private Markdown handoffs"), False, False, 0)
        handoff = Gtk.Box(spacing=6)
        self.pack_start(handoff, False, False, 0)
        handoff.pack_start(self.handoffs, True, True, 0)
        button("Copy path", self.copy_path, handoff)
        button("Open terminal", self.open_shell, handoff)
        self.handoff_path = label("/home/agy/.agy-box/handoffs/")
        self.pack_start(self.handoff_path, False, False, 0)
        self.handoffs.connect("changed", self.handoff_changed)
        self.handoff_names = {}

    def select_box(self, identifier):
        if identifier != self.identifier:
            self.identifier = identifier
            self.refresh()

    def refresh(self):
        self.serial += 1
        token, identifier = self.serial, self.identifier
        self.loaded = False
        self.rows.clear()
        self.store.clear()
        self.handoffs.remove_all()
        self.handoff_names.clear()
        if not identifier or self.window.views.get_visible_child_name() != "conversations":
            return
        def done(result):
            if (self.window.views.get_visible_child_name() != "conversations"
                    or token != self.serial or result["box"] != self.identifier):
                return
            for item in result["conversations"]:
                value = item["id"]
                self.rows[value] = item
                self.store.append([value, item["title"] or "Unknown", item["workspace"] or "Unknown",
                                   "Available" if item["native"] else "Missing",
                                   "Available" if item["markdown"] else "Missing"])
            for name in result["handoffs"]:
                key = str(len(self.handoff_names))
                self.handoff_names[key] = name
                self.handoffs.append(key, visible(name))
            if result["handoffs"]:
                self.handoffs.set_active(0)
            self.loaded = True
        def failed(error):
            if token == self.serial and self.window.views.get_visible_child_name() == "conversations":
                self.window.notice(error.message)
        self.window.request(lambda: self.window.transport("conversations", identifier), done, error=failed)

    def selected(self):
        model, paths = self.tree.get_selection().get_selected_rows()
        return [model[p][0] for p in paths]

    def copy(self, mode):
        source, ids = self.identifier, self.selected()
        if not source or not ids or not all(self.rows[i][mode] for i in ids):
            return self.window.notice("Select conversations with the required local source files.")
        policy = choose_destinations(self.window, source, None,
                                     "Copy native database and brain" if mode == "native" else "Copy AGY Markdown",
                                     native=mode == "native")
        if policy:
            self.window.submit("transfer", dict(policy, source=source, scope=mode, paths=ids))

    def resume(self, _):
        identifier, ids = self.identifier, self.selected()
        if not identifier or len(ids) != 1 or not self.rows[ids[0]]["native"]:
            return self.window.notice("Select one conversation with a native pair in this destination box.")
        d = Gtk.Dialog(title="Resume native conversation (unverified)", transient_for=self.window, modal=True)
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("Open interactive AGY", Gtk.ResponseType.OK)
        path = entry(self.rows[ids[0]]["workspace"] or "")
        path.set_placeholder_text("Relative workspace directory (blank = root)")
        d.get_content_area().pack_start(label("Choose the existing workspace. The manager will start only the native interactive command for this ID. Verify the original history yourself; no prompt is submitted."), False, False, 8)
        d.get_content_area().pack_start(path, False, False, 8)
        d.show_all()
        accepted = d.run() == Gtk.ResponseType.OK
        workspace = path.get_text()
        d.destroy()
        if accepted:
            if identifier != self.identifier or identifier not in self.window.terminals:
                return self.window.notice("Selection changed; choose the destination again.")
            self.window.views.set_visible_child_name("terminal")
            self.window.terminals[identifier].open("agy", "normal", workspace=workspace, native_id=ids[0])

    def handoff_changed(self, _):
        name = self.handoff_names.get(self.handoffs.get_active_id())
        self.handoff_path.set_text("/home/agy/.agy-box/handoffs/" + (visible(name) if name else ""))

    def copy_path(self, _):
        name = self.handoff_names.get(self.handoffs.get_active_id())
        if name:
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text("/home/agy/.agy-box/handoffs/" + name, -1)

    def open_shell(self, _):
        if self.identifier in self.window.terminals:
            self.window.views.set_visible_child_name("terminal")
            view = self.window.terminals[self.identifier]
            row = self.window.rows.get(self.identifier)
            view.open("shell", "offline" if row and row["offline"] else "normal")
