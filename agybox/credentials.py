"""Explicit, offline distribution of an approved native GitHub credential.

No YAML parsing, token generation, login, remote request or secret output.
The only capture source is the stopped, registered box's native hosts.yml.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat

from .errors import ManagerError
from .journal import record_intent, transition
from .locking import admission_lock, box_locks, private_dir
from .model import Box, box_id, new_id
from .privatefile import fsync_dir, read_private, write_private
from .resolver import _mount_label
from .staging import verify_stage
from .state import State
from .storage import GID, UID, Root, box_parent, private_root, read_fixed_file, require_stopped, scan_tree
from .transaction import Selection, allocate_paths, commit, prepare, transaction_roots

HOSTS = ("home", ".config", "gh", "hosts.yml")
IDENTITY = ("home", ".config", "agy-box", "git-identity.gitconfig")
LIMIT = 1024 * 1024


def _identity_field(value: str, maximum: int) -> str:
    if type(value) is not str or not value.strip() or len(value) > maximum or not value.isprintable():
        raise ManagerError("INVALID_ARGUMENT", "Git author identity must be nonempty printable text.")
    return value


def git_identity(name: str, email: str) -> bytes:
    name, email = _identity_field(name, 256), _identity_field(email, 320)
    if "@" not in email or any(c.isspace() for c in email):
        raise ManagerError("INVALID_ARGUMENT", "Enter a Git author email address.")
    def quote(value: str) -> str:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return ("[user]\n\tname = " + quote(name) + "\n\temail = " + quote(email) + "\n").encode("utf-8")


@dataclass(frozen=True, slots=True)
class GitHub:
    generation: int
    secret_id: str
    name: str
    email: str

    def __post_init__(self):
        if type(self.generation) is not int or not 1 <= self.generation < 2**63:
            raise ManagerError("CREDENTIAL_STATE", "Invalid credential generation.")
        box_id(self.secret_id)
        git_identity(self.name, self.email)

    def public(self) -> dict:
        return {"generation": self.generation, "name": self.name, "email": self.email}


def current(state: State) -> GitHub | None:
    row = state.connection.execute("SELECT value FROM settings WHERE key='github'").fetchone()
    if row is None:
        return None
    try:
        value = json.loads(row[0])
        if set(value) != {"generation", "secret_id", "name", "email"}:
            raise ValueError()
        return GitHub(**value)
    except (ValueError, TypeError, ManagerError):
        raise ManagerError("CREDENTIAL_STATE", "Approved credential settings are invalid; reconcile.") from None


def _secret_root(data: Path, identifier: str) -> Path:
    box_id(identifier)
    private_dir(data)
    private_dir(data / "secrets")
    private_dir(data / "secrets" / "github")
    return private_dir(data / "secrets" / "github" / identifier)


def capture(data: Path, state: State, source: str, name: str, email: str, *,
            approved: bool) -> GitHub:
    """The caller obtains explicit approval after native login verification."""
    git_identity(name, email)
    if approved is not True:
        raise ManagerError("CONFIRM_CREDENTIAL", "Approve capture of the native GitHub credential explicitly.")
    with box_locks(data / "locks", [source]):
        state.require_box_idle(source)
        box = state.get_box(source)
        require_stopped(box)
        with box_parent(data, box) as root:
            content = read_fixed_file(root, HOSTS, limit=LIMIT, uid=UID, private=True)
        if not content:
            raise ManagerError("CREDENTIAL_MISSING", "Native GitHub credential file is empty.")
        # Store the exact native file before publishing the settings pointer.
        # An interrupted capture leaves an unreferenced private generation,
        # never an automatically approved or partially written credential.
        identifier = new_id()
        with admission_lock(data / "locks"), state.transaction():
            old = current(state)
            generation = 1 if old is None else old.generation + 1
            result = GitHub(generation, identifier, name, email)
            operation = record_intent(state, "provision-github", [source],
                                      {"capture": True, "generation": generation, "secret_id": identifier})
            transition(state, operation, "active")
        try:
            base = private_dir(data / "secrets" / "github", create=True)
            fsync_dir(base.parent)
            directory = base / identifier
            directory.mkdir(mode=0o700)
            fsync_dir(base)
            write_private(directory / "hosts.yml", content, replace=False)
            with admission_lock(data / "locks"), state.transaction():
                actual = current(state)
                if state.connection.execute(
                        "SELECT MAX(cancel_requested) FROM operations WHERE id IN (?,?)",
                        (operation, state.parent_operation)).fetchone()[0]:
                    raise ManagerError("CANCELLED", "Credential capture cancelled before publication.")
                if actual != old:
                    raise ManagerError("CREDENTIAL_CHANGED", "Another approved generation was published; retry capture.")
                encoded = json.dumps({"generation": generation, "secret_id": identifier, "name": name,
                                      "email": email}, ensure_ascii=True, sort_keys=True)
                state.connection.execute("INSERT INTO settings(key,value) VALUES('github',?) "
                                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (encoded,))
                transition(state, operation, "committed")
            return result
        except Exception:
            with state.transaction():
                transition(state, operation, "failed")
            raise


def _stage_file(root: Root, path: tuple[str, ...], content: bytes, label: str | None) -> str:
    with root.parent(path) as (parent, name):
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(content)
                stream.flush()
            os.fchown(fd, UID, GID)
            os.fchmod(fd, 0o600)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(parent)
    fingerprint = scan_tree(root, path).fingerprint
    verify_stage(root, path, fingerprint, label=label, apply_label=label is not None, sync=True)
    return fingerprint


def _private_destination(root: Root, path: tuple[str, ...]) -> None:
    try:
        with root.directory(path[:-1]) as fd:
            info = os.fstat(fd)
            if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (UID, GID, 0o700):
                raise ManagerError("CREDENTIAL_PERMISSIONS", "Existing GitHub or manager identity directory must be private and agy-owned.")
    except FileNotFoundError:
        # The transaction will journal and create missing parents.
        pass


def provision_locked(data: Path, state: State, box: Box, profile: GitHub, *,
                     label: str | None, was_running: bool = False) -> str:
    """Caller holds destination lock and has proved stopped.

    A failed or busy destination retains its prior generation. Generation
    changes in the same durable SQLite commit as the two-file publication.
    """
    state.require_box_idle(box.id)
    require_stopped(box)
    content = read_private(_secret_root(data, profile.secret_id) / "hosts.yml", LIMIT)
    if not content:
        raise ManagerError("CREDENTIAL_MISSING", "Approved credential file is empty.")
    with box_parent(data, box) as destination:
        _private_destination(destination, HOSTS)
        _private_destination(destination, IDENTITY)
    with state.transaction():
        operation = record_intent(state, "provision-github", [box.id],
                                  {"generation": profile.generation, "secret_id": profile.secret_id})
    try:
        allocate_paths(data, operation)
        with transaction_roots(data, box, operation) as roots:
            fingerprints = [_stage_file(roots[1], ("target-0000",), content, label),
                            _stage_file(roots[1], ("target-0001",), git_identity(profile.name, profile.email), label)]
            prepare(state, operation, box, operation, roots,
                    [Selection(HOSTS, fingerprints[0], replace=True), Selection(IDENTITY, fingerprints[1], replace=True)],
                    label=label, was_running=was_running)
            return commit(state, operation, roots, generation=profile.generation)
    except Exception:
        # Only mark an unprepared operation failed. Prepared/committing
        # journals may hold durable renames and must remain recoverable.
        with state.transaction():
            row = state.connection.execute("SELECT payload_json FROM operation_payloads WHERE operation_id=?",
                                           (operation,)).fetchone()
            if row and "filesystem" not in json.loads(row[0]):
                transition(state, operation, "failed")
        raise


def provision(data: Path, state: State, destination: str) -> str:
    profile = current(state)
    if profile is None:
        raise ManagerError("CREDENTIAL_MISSING", "Configure the shared GitHub identity first.")
    with box_locks(data / "locks", [destination]):
        box = state.get_box(destination)
        return provision_locked(data, state, box, profile, label=_mount_label(box) or None)


def pending(state: State) -> list[str]:
    profile = current(state)
    if profile is None:
        return []
    return [box.id for box in state.boxes() if box.credential_generation != profile.generation]


def public_status(state: State) -> dict:
    profile = current(state)
    return {"profile": profile.public() if profile else None, "pending": pending(state)}


def worker_change(data: Path, state: State, command: str, p: dict) -> dict:
    """Called under the worker's single-box scope; no network credential sync.

    Capture requires separate explicit approval. Each destination has its own
    durable worker so a busy box cannot prevent independent copies.
    """
    from .network_lifecycle import _stop_locked
    from .runtime import inspect_managed, STOPPED
    from .transfers import _restore_running
    from .supervisor import cancelled
    box = state.get_box(p["box"])
    state.require_box_idle(box.id)
    profile = current(state)
    if command == "provision-github":
        if profile is None:
            raise ManagerError("CREDENTIAL_MISSING", "Configure the shared GitHub identity first.")
        if p.get("generation", profile.generation) != profile.generation:
            raise ManagerError("CREDENTIAL_CHANGED", "Approved credential changed; retry the current generation.")
        if box.credential_generation == profile.generation:
            return {"status": "unchanged", "generation": profile.generation, "restart": []}
    if cancelled(state, state.parent_operation):
        raise ManagerError("CANCELLED", "Credential operation cancelled.")
    runtime = inspect_managed(box)
    running = runtime == "running"
    if not running and runtime not in STOPPED:
        raise ManagerError("RUNTIME_STATE", "Credential changes require a stopped or running managed box.")
    if running and not p.get("confirmed", False):
        raise ManagerError("CONFIRM_STOP_START", "Confirm stop/start of the affected box.")
    if running:
        _stop_locked(data, state, box)
    restart = []
    try:
        if command == "capture-github":
            profile = capture(data, state, box.id, p["name"], p["email"], approved=p["approved"])
        status = provision_locked(data, state, state.get_box(box.id), profile,
                                  label=_mount_label(box) or None, was_running=running)
        if status != "committed":
            raise ManagerError("CREDENTIAL_PENDING", "Credential copy cancelled; retry if still pending.")
    finally:
        if running and not p.get("leave_stopped", False):
            restart = _restore_running(data, state, [box.id])
    return {"status": status, "profile": profile.public(), "restart": restart}


def submit_pending(data: Path, state: State, policy: object) -> dict:
    """Submit independent copies of the exact approved generation.

    An unavailable box is reported as pending, not a failed global transaction.
    A single explicit policy covers stopping all selected running boxes.
    """
    from .supervisor import submit_guarded
    if (type(policy) is not dict or set(policy) != {"generation", "confirmed", "leave_stopped"}
            or type(policy["generation"]) is not int or type(policy["confirmed"]) is not bool
            or type(policy["leave_stopped"]) is not bool):
        raise ManagerError("INVALID_ARGUMENT", "Invalid credential distribution policy.")
    profile = current(state)
    if profile is None or profile.generation != policy["generation"]:
        raise ManagerError("CREDENTIAL_CHANGED", "Select the current approved credential generation.")
    result = []
    for box in state.boxes():
        if box.credential_generation == profile.generation:
            continue
        if box.container is None:
            result.append({"box": box.id, "code": "UNPROVISIONED"})
            continue
        try:
            operation = submit_guarded(data, state, {"command": "provision-github",
                                                    "parameters": dict(policy, box=box.id)})
            result.append({"box": box.id, "operation": operation})
        except ManagerError as error:
            result.append({"box": box.id, "code": error.code})
    return {"generation": profile.generation, "destinations": result}
