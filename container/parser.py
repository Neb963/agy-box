#!/usr/bin/python3
"""Data-only parser entry point. Runs as UID 1000 in the confined worker."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys

INPUT = Path("/input")
SCRATCH = Path("/scratch")
MAX_METADATA = 1024 * 1024


class Invalid(Exception):
    def __init__(self, code):
        self.code = code


def inside(path: Path, root: Path) -> Path:
    try:
        result = path.resolve(strict=True)
        result.relative_to(root)
        return result
    except (OSError, ValueError, RuntimeError):
        raise Invalid("GIT_LAYOUT") from None


def bounded_text(path: Path) -> str:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_METADATA:
        raise Invalid("GIT_LAYOUT")
    with path.open("rb") as stream:
        data = stream.read(MAX_METADATA + 1)
    if len(data) > MAX_METADATA:
        raise Invalid("GIT_LAYOUT")
    try:
        return data.decode("utf-8")
    except UnicodeError:
        raise Invalid("GIT_LAYOUT") from None


def metadata_directory(path: Path, root: Path, worktree: Path | None) -> None:
    if path.is_symlink() or not path.is_dir():
        raise Invalid("GIT_LAYOUT")
    inside(path, root)
    # Worktree metadata outside a standalone copy cannot be reconstructed.
    if (path / "commondir").exists() or (path / "gitdir").exists():
        raise Invalid("GIT_LAYOUT")
    worktrees = path / "worktrees"
    if worktrees.exists() and (worktrees.is_symlink() or not worktrees.is_dir() or any(worktrees.iterdir())):
        raise Invalid("GIT_LAYOUT")
    for item in (path / "objects/info/alternates", path / "objects/info/http-alternates"):
        if item.exists() or item.is_symlink():
            raise Invalid("GIT_LAYOUT")
    for required in ("HEAD", "config", "objects"):
        item = path / required
        if item.is_symlink() or not item.exists():
            raise Invalid("GIT_LAYOUT")
    if not (path / "objects").is_dir():
        raise Invalid("GIT_LAYOUT")
    config = path / "config"
    bounded_text(config)
    # Use the native Git config parser unprivileged, with includes disabled.
    # No repository Git command, hooks, filters or configuration commands
    # execute as host root, and no remote content is fetched.
    try:
        result = subprocess.run(
            ["/usr/bin/git", "config", "--no-includes", "--file", str(config), "--null", "--list"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_CONFIG_GLOBAL": "/dev/null", "LC_ALL": "C"}, cwd="/",
            timeout=10, check=True, close_fds=True)
    except (OSError, subprocess.SubprocessError):
        raise Invalid("GIT_LAYOUT") from None
    if len(result.stdout) > MAX_METADATA * 2:
        raise Invalid("GIT_LAYOUT")
    for record in result.stdout.split(b"\0"):
        if not record:
            continue
        key, _, value = record.partition(b"\n")
        key = key.lower()
        if key.startswith((b"include.", b"includeif.")) or key == b"extensions.worktreeconfig":
            raise Invalid("GIT_LAYOUT")
        if key == b"core.worktree":
            try:
                text = value.decode("utf-8")
                if not text or Path(text).is_absolute():
                    raise Invalid("GIT_LAYOUT")
                actual = inside(path / text, root)
                if worktree is not None and actual != worktree.resolve(strict=True):
                    raise Invalid("GIT_LAYOUT")
            except UnicodeError:
                raise Invalid("GIT_LAYOUT") from None
    modules = path / "modules"
    if modules.exists():
        if modules.is_symlink() or not modules.is_dir():
            raise Invalid("GIT_LAYOUT")
        # Metadata directories may be nested for submodule paths. Validate
        # every discovered metadata root, not merely checked-out submodules.
        for directory, dirs, files in os.walk(modules, followlinks=False):
            current = Path(directory)
            if "HEAD" in files and "config" in files and "objects" in dirs:
                metadata_directory(current, root, None)
                dirs[:] = []


def check_git(root: Path, require_repository: bool) -> None:
    root = root.resolve(strict=True)
    if not root.is_dir():
        if require_repository or root.name == ".git":
            raise Invalid("GIT_LAYOUT")
        return
    if require_repository and not (root / ".git").is_dir():
        raise Invalid("GIT_LAYOUT")
    for directory, dirs, files in os.walk(root, followlinks=False):
        worktree = Path(directory)
        if ".git" in dirs:
            metadata = worktree / ".git"
            metadata_directory(metadata, root, worktree)
            dirs.remove(".git")
        if ".git" in files:
            marker = worktree / ".git"
            raw = bounded_text(marker)
            if not raw.startswith("gitdir: ") or len(raw.splitlines()) != 1:
                raise Invalid("GIT_LAYOUT")
            value = raw[8:].strip()
            if not value or Path(value).is_absolute():
                raise Invalid("GIT_LAYOUT")
            target = inside(worktree / value, root)
            # Only internal submodule metadata is supported. External or
            # linked worktree gitfiles and alternate object stores are not.
            relative = target.relative_to(root).parts
            if not any(relative[i:i + 2] == (".git", "modules") for i in range(len(relative) - 1)):
                raise Invalid("GIT_LAYOUT")
            metadata_directory(target, root, worktree)


def git(mode: str) -> dict:
    entries = sorted(INPUT.iterdir())
    if mode == "git-repository" and len(entries) != 1:
        raise Invalid("GIT_LAYOUT")
    for item in entries:
        if item.is_symlink():
            raise Invalid("GIT_LAYOUT")
        check_git(item, mode == "git-repository")
    return {"ok": True}


def main() -> int:
    os.umask(0o077)
    result = {"ok": False, "code": "PARSER_FAILED"}
    try:
        if os.geteuid() != 1000 or len(sys.argv) != 3:
            raise Invalid("PARSER_FAILED")
        mode, limit = sys.argv[1], int(sys.argv[2])
        if not 1 <= limit <= 4 * 1024**3:
            raise Invalid("INPUT_LIMIT")
        if mode in ("git-repository", "git-workspace", "git-files"):
            result = git(mode)
        else:
            raise Invalid("PARSER_FAILED")
    except Invalid as error:
        result = {"ok": False, "code": error.code}
    except Exception:
        # Never emit raw parser input or stack traces.
        pass
    with (SCRATCH / "result.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=True, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    return 0


if __name__ == "__main__":
    sys.exit(main())
