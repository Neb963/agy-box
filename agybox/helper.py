"""Fixed privileged dispatch. Installed launcher owns authorization/lifetime lock."""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import sys

from .errors import ManagerError
from .locking import trusted_parent
from .model import box_id
from .runtime import inspect_managed
from .state import SCHEMA_VERSION, State

ROOT = Path("/var/lib/agy-box")


def parse(argv: list[str]) -> tuple[str, str | None]:
    if len(argv) == 1 and argv[0] in ("status", "list"):
        return argv[0], None
    if len(argv) == 2 and argv[0] == "box-status":
        return argv[0], box_id(argv[1])
    raise ManagerError("INVALID_ARGUMENT", "Use status, list, or box-status <box UUID>.")


def dispatch(state: State, command: str, value: str | None) -> dict:
    if command == "status" and value is None:
        return {"schema_version": SCHEMA_VERSION, "pending_operations": state.pending_count()}
    if command == "list" and value is None:
        return {"boxes": [asdict(box) for box in state.boxes()]}
    if command == "box-status" and value is not None:
        box = state.get_box(value)
        return {"box": asdict(box), "docker_state": inspect_managed(box)}
    raise ManagerError("INVALID_ARGUMENT", "Unsupported helper operation.")


def main(argv: list[str]) -> int:
    try:
        command, value = parse(argv)
        trusted_parent(ROOT.parent)
        with State.open(ROOT) as state:
            result = dispatch(state, command, value)
        encoded = json.dumps({"ok": True, "result": result}, ensure_ascii=True)
        if len(encoded) > 1024 * 1024:
            raise ManagerError("OUTPUT_LIMIT", "Result exceeds the helper response limit.")
        print(encoded)
        return 0
    except ManagerError as error:
        print(json.dumps({"ok": False, "code": error.code, "message": error.message}), file=sys.stderr)
        return 1
    except OSError:
        print(json.dumps({"ok": False, "code": "HOST_ERROR",
                          "message": "Managed host operation failed; check diagnostics."}), file=sys.stderr)
        return 1
