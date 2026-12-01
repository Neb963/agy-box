"""Conversation-local snapshot preparation; all interpretation occurs in sandbox."""
from __future__ import annotations

import os
from . import sandbox, supervisor as sup
from .browser import conversation_id
from .errors import ManagerError
from .locking import private_dir
from .privatefile import fsync_dir
from .staging import copy_stage, verify_stage
from .storage import UID, GID, box_parent, private_root, disk_space, require_space, scan_tree
from .runtime import STOPPED, inspect_managed

BASE = ("home", ".gemini", "antigravity-cli")
HANDOFF = ("home", ".agy-box", "handoffs")
SIDECARS = ("-wal", "-shm", "-journal")
DEFAULT_LIMIT = 256 * 1024**2
MAX_LIMIT = 4 * 1024**3


def validate_ids(paths):
    if type(paths) is not list or not 1 <= len(paths) <= 16:
        raise ManagerError("INVALID_SELECTION", "Choose one to sixteen conversation IDs.")
    ids = [conversation_id(v) for v in paths]
    if len(set(ids)) != len(ids):
        raise ManagerError("INVALID_SELECTION", "Duplicate conversation selection.")
    return ids


def validate_entry(scope, entry):
    path = tuple(entry["path"])
    fingerprint = entry["fingerprint"]
    if scope == "markdown":
        if (path[:3] != HANDOFF or len(path) != 4 or not path[-1].endswith(".md")
                or fingerprint is None):
            raise ManagerError("JOURNAL_INVALID", "Invalid Markdown target scope.")
        conversation_id(path[-1][:-3])
    elif scope == "native":
        if path[:3] != BASE or len(path) != 5:
            raise ManagerError("JOURNAL_INVALID", "Invalid native conversation target.")
        area, name = path[-2:]
        if area == "brain" and fingerprint is not None:
            conversation_id(name)
        elif area == "conversations" and name.endswith(".db") and fingerprint is not None:
            conversation_id(name[:-3])
        elif area == "conversations" and fingerprint is None and any(name.endswith(".db" + s) for s in SIDECARS):
            conversation_id(name.split(".db", 1)[0])
        else:
            raise ManagerError("JOURNAL_INVALID", "Invalid native conversation target.")
    else:
        raise ManagerError("JOURNAL_INVALID", "Invalid context snapshot mode.")
    return path


def snapshot(data, state, operation, p, image):
    from .transfers import _persist
    box = state.get_box(p["source"])
    if inspect_managed(box) not in STOPPED:
        raise ManagerError("BOX_RUNNING", "Stop the source before taking a conversation snapshot.")
    ids = validate_ids(p["paths"])
    mode = p["scope"]
    limit = p.get("limit", DEFAULT_LIMIT if mode == "markdown" else MAX_LIMIT)
    private_dir(data / "transfers", create=True)
    work = data / "transfers" / operation
    work.mkdir(mode=0o700)
    fsync_dir(work.parent)
    sandbox.create_input(data, operation)
    sandbox.create_scratch(data, operation)
    private_dir(work / "ready", create=True)
    cancelled = lambda: sup.cancelled(state, operation)
    with box_parent(data, box) as src, private_root(work) as dst:
        items = []
        for identifier in ids:
            brain = BASE + ("brain", identifier)
            brain_manifest = scan_tree(src, brain)
            if brain_manifest.identity.kind != "directory":
                raise ManagerError("NATIVE_INVALID", "Selected brain directory is not a directory.")
            items.append((brain, ("input", identifier, "brain"), brain_manifest))
            if mode == "native":
                db = BASE + ("conversations", identifier + ".db")
                for suffix in ("", *SIDECARS):
                    path = db[:-1] + (db[-1] + suffix,)
                    identity = src.identity_at(path)
                    if identity is None and suffix:
                        continue
                    if identity is None or identity.kind != "file":
                        raise ManagerError("NATIVE_INVALID", "Native database or sidecar is absent or not regular.")
                    items.append((path, ("input", identifier, "database.db" + suffix), scan_tree(src, path)))
        apparent = sum(e.size for _, _, m in items for e in m.entries)
        count = sum(len(m.entries) for _, _, m in items)
        if apparent > limit or count > 100000:
            raise ManagerError("INPUT_LIMIT", "Selected conversation snapshot exceeds the explicit size or entry bound.")
        space = disk_space(dst.fd)
        required = sum(m.allocation(space.block) for _, _, m in items)
        # Reserve input, writable recovery copy, consolidated output,
        # Markdown expansion and all independent destination stages.
        require_space(space, required * (8 + 4 * len(p["destinations"])))
        for identifier in ids:
            with dst.directory(("input",)) as parent:
                os.mkdir(identifier, 0o700, dir_fd=parent)
                os.chown(identifier, UID, GID, dir_fd=parent, follow_symlinks=False)
                os.fsync(parent)
        for path, slot, manifest in items:
            copy_stage(src, path, dst, slot, expected=manifest.fingerprint, cancel=cancelled)
    from .agy_install import cached_version
    observed = cached_version(state, box)
    result = sandbox.run(data, state, operation, image, mode, limit=limit,
                         source_version=observed if mode == "markdown" else None)
    if type(result.get("conversations")) is not list or len(result["conversations"]) != len(ids):
        raise ManagerError("PARSER_FAILED", "Confined conversation output is incomplete.")
    summaries = []
    for item in result["conversations"]:
        if (type(item) is not dict or set(item) != {"id", "status"} or item["id"] not in ids
                or item["status"] not in ("Partial", "Verified database")):
            raise ManagerError("PARSER_FAILED", "Invalid confined conversation result.")
        summaries.append(item)
    if len({x["id"] for x in summaries}) != len(ids):
        raise ManagerError("PARSER_FAILED", "Confined parser returned duplicate IDs.")
    targets = []
    with private_root(work) as root:
        def stage(source, target):
            slot = f"target-{len(targets):04d}"
            manifest = copy_stage(root, source, root, ("ready", slot), cancel=cancelled)
            targets.append({"path": list(target), "fingerprint": manifest.fingerprint})
        for identifier in ids:
            if mode == "markdown":
                stage(("scratch", identifier + ".md"), HANDOFF + (identifier + ".md",))
            else:
                for suffix in SIDECARS:
                    targets.append({"path": list(BASE + ("conversations", identifier + ".db" + suffix)),
                                    "fingerprint": None})
                stage(("scratch", identifier + ".db"), BASE + ("conversations", identifier + ".db"))
                stage(("input", identifier, "brain"), BASE + ("brain", identifier))
        for i, entry in enumerate(targets):
            validate_entry(mode, entry)
            if entry["fingerprint"] is not None:
                verify_stage(root, ("ready", f"target-{i:04d}"), entry["fingerprint"], sync=True)
    manifest = {"version": 1, "source": box.id, "scope": mode, "targets": targets,
                "destinations": p["destinations"], "conversations": summaries, "source_version": observed}
    _persist(state, operation, snapshot_manifest=manifest)
    return manifest
