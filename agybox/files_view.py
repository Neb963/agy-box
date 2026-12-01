"""Two independent, generation-checked workspace panes."""
import json
from gi.repository import Gtk
from .gui import button, label, scroll, confirmation, entry


def visible(value):
    # GTK strings must not contain surrogate escapes or control characters.
    return json.dumps(value, ensure_ascii=True)[1:-1] if not value.isprintable() else value


class Pane(Gtk.Box):
    def __init__(self, window, *, right=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self.window, self.identifier, self.path, self.serial = window, None, "", 0
        self.combo = Gtk.ComboBoxText()
        self.combo.get_accessible().set_name("Destination box" if right else "Source box")
        self.pack_start(self.combo, False, False, 0)
        self.changed_handler = self.combo.connect("changed", self.changed)
        bar = Gtk.Box(spacing=5)
        self.pack_start(bar, False, False, 0)
        button("Up", self.up, bar)
        button("Refresh", lambda _: self.refresh(), bar)
        self.hidden = Gtk.CheckButton(label="Hidden")
        self.hidden.set_active(True)
        self.hidden.connect("toggled", lambda _: self.refresh())
        bar.pack_start(self.hidden, False, False, 0)
        self.where = label("/workspace")
        self.pack_start(self.where, False, False, 0)
        self.model = Gtk.ListStore(str, str, str, str)
        self.tree = Gtk.TreeView(model=self.model)
        self.tree.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
        self.tree.get_accessible().set_name("Workspace entries")
        for index, title in ((0, "Name"), (1, "Type"), (2, "Bytes")):
            self.tree.append_column(Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=index))
        self.tree.connect("row-activated", self.enter)
        self.pack_start(scroll(self.tree), True, True, 0)
        self.names = {}
        self.loaded = False

    def boxes(self, preferred=None):
        current = preferred or self.identifier
        self.combo.handler_block(self.changed_handler)
        try:
            self.combo.remove_all()
            for identifier, row in self.window.rows.items():
                self.combo.append(identifier, row["box"]["name"])
            if current in self.window.rows:
                self.combo.set_active_id(current)
            elif self.window.rows:
                self.combo.set_active(0)
        finally:
            self.combo.handler_unblock(self.changed_handler)
        self.changed(self.combo)

    def changed(self, combo):
        identifier = combo.get_active_id()
        if identifier != self.identifier:
            self.identifier, self.path = identifier, ""
            self.refresh()

    def refresh(self):
        self.serial += 1
        token = self.serial
        identifier, path = self.identifier, self.path
        self.model.clear()
        self.names.clear()
        self.loaded = False
        self.where.set_text("/workspace" + ("/" + visible(path) if path else ""))
        if identifier is None or self.window.views.get_visible_child_name() != "files":
            return
        def done(result):
            if (self.window.views.get_visible_child_name() != "files" or token != self.serial
                    or result["box"] != self.identifier or result["path"] != self.path):
                return
            for item in result["entries"]:
                name = item["name"]
                if name.startswith(".") and not self.hidden.get_active():
                    continue
                key = str(len(self.names))
                self.names[key] = name
                self.model.append([visible(name), item["kind"], str(item["size"]), key])
            self.loaded = True
        def failed(error):
            if token == self.serial and self.window.views.get_visible_child_name() == "files":
                self.window.notice(error.message)
        self.window.request(lambda: self.window.transport("browse", data={"box": identifier, "path": path}), done, error=failed)

    def enter(self, tree, path, _column):
        row = self.model[path]
        if self.loaded and row[1] == "directory":
            self.path = "/".join(v for v in (self.path, self.names[row[3]]) if v)
            self.refresh()

    def up(self, _):
        self.path = self.path.rpartition("/")[0]
        self.refresh()

    def selected(self):
        model, paths = self.tree.get_selection().get_selected_rows()
        return ["/".join(v for v in (self.path, self.names[model[p][3]]) if v)
                for p in paths if model[p][1] != "blocked"] if self.loaded else []


def choose_destinations(window, source, preferred, title, *, native=False):
    dialog = Gtk.Dialog(title=title, transient_for=window, modal=True)
    dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
    dialog.add_button("Confirm", Gtk.ResponseType.OK)
    area = dialog.get_content_area()
    area.pack_start(label("Selected running boxes will stop; prior running state is restored when safe. Only explicitly selected replacements overwrite different targets."), False, False, 6)
    area.pack_start(label("Selected repositories and transcripts may contain credentials or proprietary content. Review the scope; the manager cannot detect every secret."), False, False, 6)
    source_version = window.rows.get(source, {}).get("agy_version") if native else None
    if native:
        area.pack_start(label("Source AGY version (last observed): " + (source_version or "Unknown") +
                              ". Different versions may affect native resume, but do not prevent copying a valid pair."), False, False, 6)
    rows = []
    for identifier, row in window.rows.items():
        if identifier == source:
            continue
        line = Gtk.Box(spacing=8)
        caption = row["box"]["name"]
        if native:
            version = row.get("agy_version")
            caption += " · AGY " + (version or "unknown")
            if version and source_version and version != source_version:
                caption += " · Version differs"
        selected = Gtk.CheckButton(label=caption)
        selected.set_active(identifier == preferred)
        replace = Gtk.CheckButton(label="Replace with backup")
        line.pack_start(selected, True, True, 0)
        line.pack_start(replace, False, False, 0)
        area.pack_start(line, False, False, 0)
        rows.append((identifier, selected, replace))
    leave = Gtk.CheckButton(label="Leave affected boxes stopped")
    area.pack_start(leave, False, False, 6)
    dialog.show_all()
    response = dialog.run()
    result = {"destinations": [v for v,s,r in rows if s.get_active()],
              "replace": [v for v,s,r in rows if s.get_active() and r.get_active()],
              "confirmed": True, "leave_stopped": leave.get_active()}
    dialog.destroy()
    return result if response == Gtk.ResponseType.OK and result["destinations"] else None


class FilesView(Gtk.Box):
    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.window = window
        bar = Gtk.Box(spacing=5)
        self.pack_start(bar, False, False, 0)
        for title, cb in (("Copy selected…", lambda _: self.copy("files")),
                          ("Copy repository…", lambda _: self.copy("repository")),
                          ("Copy workspace…", lambda _: self.copy("workspace")),
                          ("Rename…", self.rename), ("Delete…", self.delete), ("Backup history…", self.history)):
            button(title, cb, bar)
        local = Gtk.Box(spacing=5)
        self.pack_start(local, False, False, 0)
        button("Import file…", lambda _: import_host(window, self.left.identifier, scope="files", target_dir=self.left.path), local)
        button("Import folder…", lambda _: import_host(window, self.left.identifier, scope="files", target_dir=self.left.path, folder=True), local)
        button("Export selected…", lambda _: export_host(window, self.left.identifier, self.left.selected(), "files"), local)
        split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.pack_start(split, True, True, 0)
        self.left = Pane(window)
        self.right = Pane(window, right=True)
        split.pack1(self.left, resize=True, shrink=False)
        split.pack2(self.right, resize=True, shrink=False)
        self.pack_start(label("Copies preserve workspace-relative paths. A different target is replaced only with explicit approval and a retained backup."), False, False, 0)

    def select_box(self, identifier):
        self.left.boxes(identifier)
        preferred = self.right.identifier
        if preferred == identifier or preferred not in self.window.rows:
            preferred = next((v for v in self.window.rows if v != identifier), None)
        self.right.boxes(preferred)

    def copy(self, scope):
        source, paths = self.left.identifier, self.left.selected()
        if not source or (scope != "workspace" and not paths) or (scope == "repository" and len(paths) != 1):
            self.window.notice("Select the appropriate source items.")
            return
        policy = choose_destinations(self.window, source, self.right.identifier, "Copy " + scope)
        if policy:
            self.window.submit("transfer", dict(policy, source=source, scope=scope,
                                                  paths=[] if scope == "workspace" else paths))

    def rename(self, _):
        source, paths = self.left.identifier, self.left.selected()
        if not source or len(paths) != 1:
            return self.window.notice("Select exactly one workspace item.")
        dialog = Gtk.Dialog(title="Rename selected item", transient_for=self.window, modal=True)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Rename", Gtk.ResponseType.OK)
        target = entry(visible(paths[0]))
        dialog.get_content_area().pack_start(label("Relative workspace destination; it must not exist. Running box will stop and restart when safe."), False, False, 5)
        dialog.get_content_area().pack_start(target, False, False, 5)
        dialog.show_all()
        accepted = dialog.run() == Gtk.ResponseType.OK
        value = target.get_text()
        dialog.destroy()
        if accepted:
            self.window.submit("rename-file", {"box": source, "source": paths[0], "target": value,
                                                "confirmed": True, "leave_stopped": False})

    def delete(self, _):
        source, paths = self.left.identifier, self.left.selected()
        if source and paths and confirmation(self.window, "Move selected items to backup?",
                f"Remove {len(paths)} selected item(s) from the workspace. Retain recoverable originals. A running box stops and restarts when safe."):
            self.window.submit("delete-files", {"box": source, "paths": paths, "confirmed": True, "leave_stopped": False})

    def history(self, _):
        identifier = self.left.identifier
        if not identifier:
            return
        def done(result):
            if self.left.identifier != identifier:
                return
            d = Gtk.Dialog(title="Workspace backup history", transient_for=self.window, modal=True)
            d.add_button("Close", Gtk.ResponseType.CLOSE)
            d.add_button("Restore…", Gtk.ResponseType.OK)
            d.add_button("Permanently purge…", Gtk.ResponseType.APPLY)
            model = Gtk.ListStore(str, str, int, str)
            for item in result["backups"]:
                model.append([visible(item["path"]), item["operation"], item["index"], item["created_utc"]])
            tree = Gtk.TreeView(model=model)
            for i, title in ((0, "Original path"), (3, "Created UTC")):
                tree.append_column(Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=i))
            d.get_content_area().pack_start(scroll(tree), True, True, 0)
            replace = Gtk.CheckButton(label="Replace different current target with backup")
            d.get_content_area().pack_start(replace, False, False, 6)
            d.set_default_size(640, 400)
            d.show_all()
            response = d.run()
            m, it = tree.get_selection().get_selected()
            row = tuple(m[it]) if it else None
            approved = replace.get_active()
            d.destroy()
            if self.left.identifier != identifier:
                return
            if response == Gtk.ResponseType.APPLY and row and confirmation(self.window, "Permanently purge selected backup?",
                    "The retained copy will be irreversibly removed. The current workspace is unchanged."):
                self.window.submit("purge-backup", {"box": identifier, "backup": row[1], "index": row[2], "confirmed": True})
            elif response == Gtk.ResponseType.OK and row and confirmation(self.window, "Restore selected backup?",
                    "The current target will be preserved as a backup if replacement is approved. Running box will stop and restart when safe."):
                self.window.submit("restore", {"box": identifier, "backup": row[1], "index": row[2],
                                              "replace": approved, "confirmed": True, "leave_stopped": False})
        self.window.request(lambda: self.window.transport("history", identifier), done)

def choose_host(window, title, action, *, name=None):
    d = Gtk.FileChooserDialog(title=title, transient_for=window, action=action)
    d.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Select", Gtk.ResponseType.OK)
    d.set_local_only(True)
    if name is not None:
        d.set_current_name(name)
    accepted = d.run() == Gtk.ResponseType.OK
    result = d.get_filename() if accepted else None
    d.destroy()
    return result


def import_host(window, identifier, *, scope, target_dir="", folder=False):
    if not identifier:
        return window.notice("Select the destination box.")
    host = choose_host(window, "Select a local source", Gtk.FileChooserAction.SELECT_FOLDER if folder else Gtk.FileChooserAction.OPEN)
    if not host:
        return
    from pathlib import Path
    replace = False
    target = ""
    if scope == "files":
        d = Gtk.Dialog(title="Import local content", transient_for=window, modal=True)
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("Import", Gtk.ResponseType.OK)
        w = entry("/".join(v for v in (target_dir, Path(host).name) if v))
        approval = Gtk.CheckButton(label="Replace a different destination with a retained backup")
        d.get_content_area().pack_start(label("Workspace-relative destination. Affected running box stops and restarts only when safe."), False, False, 8)
        d.get_content_area().pack_start(w, False, False, 8)
        d.get_content_area().pack_start(approval, False, False, 8)
        d.show_all()
        accepted = d.run() == Gtk.ResponseType.OK
        target, replace = w.get_text(), approval.get_active()
        d.destroy()
        if not accepted:
            return
    elif not confirmation(window, "Import Markdown handoff?", "Create a new private handoff without changing native AGY data. Stop affected box if running."):
        return
    window.submit("import", {"box": identifier, "scope": scope, "host": host, "target": target,
                            "replace": replace, "confirmed": True, "leave_stopped": False})


def export_host(window, identifier, paths, scope):
    if not identifier or not paths:
        return window.notice("Select content to export.")
    host = choose_host(window, "Choose a NEW export directory", Gtk.FileChooserAction.SAVE, name="agy-box-export")
    if host and confirmation(window, "Export selected content?", "Create a new local directory; existing paths are never overwritten. Running box stops and restarts when safe. Review the selected content for credentials and proprietary data; the manager cannot detect every secret."):
        window.submit("export", {"box": identifier, "scope": scope, "host": host, "paths": paths,
                                "confirmed": True, "leave_stopped": False})
