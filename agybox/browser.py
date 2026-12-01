"""Confined metadata discovery. No live reads by host root."""
from __future__ import annotations

import json
import os
import re

from .errors import ManagerError
from .locking import box_locks
from .model import box_id
from .runtime import STOPPED, _docker_output, inspect_managed
from .storage import Identity, box_parent, relative_path

LIMIT = 2048
CONVERSATION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.ASCII)
AREAS = {
    "workspace": ("workspace",),
    "brain": ("home", ".gemini", "antigravity-cli", "brain"),
    "conversations": ("home", ".gemini", "antigravity-cli", "conversations"),
    "handoffs": ("home", ".agy-box", "handoffs"),
}


def conversation_id(value):
    if type(value) is not str or not CONVERSATION.fullmatch(value):
        raise ManagerError("INVALID_ARGUMENT", "Expected a canonical conversation UUID.")
    return value


def _validate(raw):
    if type(raw) is not dict or set(raw) != {"entries"} or type(raw["entries"]) is not list or len(raw["entries"]) > LIMIT:
        raise ManagerError("LIST_UNAVAILABLE", "Directory unavailable or too large; refresh or choose a smaller directory.")
    names = set()
    for item in raw["entries"]:
        if (type(item) is not dict or set(item) != {"name", "kind", "size"}
                or type(item["name"]) is not str or "/" in item["name"]
                or item["kind"] not in ("directory", "file", "symlink", "blocked")
                or type(item["size"]) is not int or not 0 <= item["size"] < 2**63):
            raise ManagerError("LIST_UNAVAILABLE", "Invalid directory metadata.")
        relative_path(item["name"])
        if item["name"] in names:
            raise ManagerError("LIST_UNAVAILABLE", "Duplicate directory metadata.")
        names.add(item["name"])
    return sorted(raw["entries"], key=lambda x: (x["kind"] != "directory", x["name"]))


def _entries(data, box, area, parts):
    status = inspect_managed(box)
    if status == "running":
        try:
            raw = json.loads(_docker_output(["exec", "--user", "1000:1000", box.container,
                "/usr/bin/python3", "-I", "/usr/local/lib/agy-box/listing.py", area, "/".join(parts)], timeout=15))
            return _validate(raw)
        except (ValueError, TypeError):
            raise ManagerError("LIST_UNAVAILABLE", "Invalid box directory response.") from None
    if status not in STOPPED:
        raise ManagerError("BOX_STATE", "Directory listing requires a known container state.")
    path = AREAS[area] + parts
    rows = []
    with box_parent(data, box) as root:
        try:
            with root.directory(path) as fd, os.scandir(fd) as items:
                for item in items:
                    if len(rows) >= LIMIT:
                        raise ManagerError("LIST_UNAVAILABLE", "Directory exceeds listing limit.")
                    try:
                        with root.entry(path + (item.name,)) as (_, info):
                            kind = Identity.from_stat(info).kind
                            rows.append({"name": item.name, "kind": kind if kind != "special" else "blocked",
                                         "size": info.st_size})
                    except ManagerError:
                        rows.append({"name": item.name, "kind": "blocked", "size": 0})
        except FileNotFoundError:
            if area == "workspace":
                raise ManagerError("LIST_UNAVAILABLE", "Directory no longer exists.") from None
    return _validate({"entries": rows})


def files(data, state, identifier, path):
    parts = relative_path(path, allow_root=True)
    with box_locks(data / "locks", [box_id(identifier)]):
        state.require_box_idle(identifier)
        return {"box": identifier, "path": path, "entries": _entries(data, state.get_box(identifier), "workspace", parts)}


def conversations(data, state, identifier):
    from .agy_install import cached_version
    with box_locks(data / "locks", [box_id(identifier)]):
        state.require_box_idle(identifier)
        box = state.get_box(identifier)
        brains = {e["name"] for e in _entries(data, box, "brain", ())
                  if e["kind"] == "directory" and CONVERSATION.fullmatch(e["name"])}
        databases = {e["name"][:-3] for e in _entries(data, box, "conversations", ())
                     if e["kind"] == "file" and e["name"].endswith(".db") and CONVERSATION.fullmatch(e["name"][:-3])}
        handoffs = {e["name"] for e in _entries(data, box, "handoffs", ()) if e["kind"] == "file" and e["name"].endswith(".md")}
        return {"box": identifier, "conversations": [
            {"id": v, "markdown": v in brains, "native": v in brains and v in databases,
             "handoff": v + ".md" in handoffs, "title": None, "workspace": None, "version": cached_version(state, box)}
            for v in sorted(brains | databases)], "handoffs": sorted(handoffs)}
