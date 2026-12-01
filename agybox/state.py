"""SQLite owns desired configuration and durable non-secret operation intent."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import stat
from typing import Iterator

from .errors import ManagerError
from .locking import admission_lock, private_dir
from .model import Box, box_id

SCHEMA_VERSION = 1
JOURNAL_VERSION = 1

_SCHEMA = (
    """CREATE TABLE schema_version (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        version INTEGER NOT NULL CHECK (version > 0)
    ) STRICT""",
    """CREATE TABLE boxes (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, relay TEXT NOT NULL,
        memory_mib INTEGER NOT NULL CHECK (memory_mib > 0),
        cpus INTEGER NOT NULL CHECK (cpus > 0),
        pids_limit INTEGER NOT NULL CHECK (pids_limit > 0),
        container TEXT UNIQUE CHECK (container IS NULL OR length(container) = 64),
        credential_generation INTEGER NOT NULL CHECK (credential_generation >= 0),
        mtu INTEGER NOT NULL CHECK (mtu BETWEEN 576 AND 1500)
    ) STRICT""",
    """CREATE TABLE operations (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        journal_version INTEGER NOT NULL CHECK (journal_version > 0),
        status TEXT NOT NULL CHECK (status IN (
            'intent', 'active', 'recovery_required', 'committed', 'rolled_back', 'failed'
        )),
        created_utc TEXT NOT NULL,
        updated_utc TEXT NOT NULL,
        cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0, 1))
    ) STRICT""",
    """CREATE TABLE operation_boxes (
        operation_id TEXT NOT NULL REFERENCES operations(id) ON DELETE RESTRICT,
        box_id TEXT NOT NULL,
        PRIMARY KEY (operation_id, box_id)
    ) STRICT""",
    """CREATE TABLE operation_children (
        parent_id TEXT NOT NULL REFERENCES operations(id) ON DELETE RESTRICT,
        child_id TEXT PRIMARY KEY REFERENCES operations(id) ON DELETE RESTRICT,
        CHECK (parent_id != child_id)
    ) STRICT""",
    """CREATE TABLE relay_reservations (
        box_id TEXT PRIMARY KEY REFERENCES boxes(id) ON DELETE RESTRICT,
        device_public_key TEXT NOT NULL, peer_public_key TEXT NOT NULL,
        UNIQUE (device_public_key, peer_public_key)
    ) STRICT""",
    """CREATE TABLE operation_payloads (
        operation_id TEXT PRIMARY KEY REFERENCES operations(id) ON DELETE RESTRICT,
        payload_json TEXT NOT NULL
    ) STRICT""",
    """CREATE TABLE runtime_reservations (
        box_id TEXT PRIMARY KEY REFERENCES boxes(id) ON DELETE RESTRICT,
        memory_mib INTEGER NOT NULL CHECK (memory_mib > 0)
    ) STRICT""",
    """CREATE TABLE network_resources (
        box_id TEXT PRIMARY KEY REFERENCES boxes(id) ON DELETE RESTRICT,
        operation_id TEXT NOT NULL REFERENCES operations(id) ON DELETE RESTRICT,
        container TEXT NOT NULL, boot_id TEXT NOT NULL,
        ns_device INTEGER NOT NULL CHECK (ns_device > 0),
        ns_inode INTEGER NOT NULL CHECK (ns_inode > 0),
        phase TEXT NOT NULL CHECK (phase IN ('pin_intent','pinned','configured','tunnel_removed','stopped')),
        relay TEXT NOT NULL, peer_key TEXT NOT NULL, endpoint TEXT NOT NULL,
        port INTEGER NOT NULL CHECK (port BETWEEN 1 AND 65535),
        mtu INTEGER NOT NULL CHECK (mtu BETWEEN 576 AND 1500),
        firewall_digest TEXT, hosts_json TEXT
    ) STRICT""",
    """CREATE TABLE network_observations (
        box_id TEXT PRIMARY KEY REFERENCES boxes(id) ON DELETE RESTRICT,
        observed_utc TEXT NOT NULL, relay TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('Verified','Offline','Unknown','Mismatch')),
        observed_exit TEXT, observed_hostname TEXT
    ) STRICT""",
    """CREATE TABLE settings (
        key TEXT PRIMARY KEY, value TEXT NOT NULL
    ) STRICT""",
)
_NONTERMINAL = "('intent','active','recovery_required')"


def _verify_database_files(root: Path) -> None:
    for name in ("state.sqlite", "state.sqlite-journal", "state.sqlite-wal", "state.sqlite-shm"):
        # A concurrent SQLite transaction can unlink its rollback journal
        # between pathname lookup and stat; the old regular inode then
        # reports nlink=0. Retry that specific sidecar observation only.
        # The manager root is private, and all replacement observations
        # still require the full ownership/mode/type/link checks.
        for attempt in range(8):
            try:
                info = (root / name).lstat()
            except FileNotFoundError:
                break
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise ManagerError("UNSAFE_STATE", "State file ownership, mode or type is invalid.")
            if info.st_nlink == 1:
                break
            if name != "state.sqlite" and info.st_nlink == 0 and attempt < 7:
                continue
            raise ManagerError("UNSAFE_STATE", "State file link count is invalid.")


class State:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        self.parent_operation: str | None = None

    @classmethod
    @contextmanager
    def open(cls, root: Path) -> Iterator[State]:
        """Open only a trusted manager root. The caller holds the lifetime lock."""
        private_dir(root, create=True)
        locks = private_dir(root / "locks", create=True)
        connection = None
        try:
            # Concurrent helper requests only need a short schema-open lock.
            # Keep actual mutation/admission operations nonblocking.
            with admission_lock(locks, wait=5.0):
                _verify_database_files(root)
                # sqlite3 otherwise creates a database with the caller's
                # umask. Guarantee private mode before SQLite ever opens it.
                try:
                    fd = os.open(root / "state.sqlite", os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                 os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                except FileExistsError:
                    pass
                else:
                    try:
                        os.fchmod(fd, 0o600)
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
                    try:
                        os.fsync(parent)
                    finally:
                        os.close(parent)
                _verify_database_files(root)
                connection = sqlite3.connect(root / "state.sqlite", timeout=2, isolation_level=None)
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA foreign_keys=ON")
                connection.execute("PRAGMA busy_timeout=2000")
                connection.execute("PRAGMA synchronous=FULL")
                state = cls(connection)
                state._initialize_or_validate()
            yield state
        except sqlite3.Error:
            raise ManagerError("STATE_ERROR", "Cannot safely read or update manager state; check diagnostics.") from None
        finally:
            if connection is not None:
                connection.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.connection.execute("COMMIT")
        except BaseException:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _initialize_or_validate(self) -> None:
        tables = {row[0] for row in self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )}
        if not tables:
            with self.transaction():
                for statement in _SCHEMA:
                    self.connection.execute(statement)
                self.connection.execute("INSERT INTO schema_version VALUES (1, ?)", (SCHEMA_VERSION,))
        else:
            if "schema_version" not in tables:
                raise ManagerError("STATE_INCOMPATIBLE", "State schema is missing; recovery required.")
            rows = self.connection.execute("SELECT singleton, version FROM schema_version").fetchall()
            if len(rows) != 1 or tuple(rows[0]) != (1, SCHEMA_VERSION):
                raise ManagerError("STATE_INCOMPATIBLE", "Unsupported state schema; use a compatible release.")
            expected = {"schema_version", "boxes", "operations", "operation_boxes", "relay_reservations", "settings", "operation_payloads",
                        "runtime_reservations", "network_resources", "network_observations", "operation_children"}
            if not expected.issubset(tables):
                raise ManagerError("STATE_INCOMPATIBLE", "State schema is incomplete; recovery required.")

    def require_mutation_safe(self) -> None:
        # A future recovery reader may process known pending journals. Until
        # that reader exists, no operation may silently overwrite their state.
        row = self.connection.execute(
            "SELECT 1 FROM operations WHERE journal_version != ? AND status IN " + _NONTERMINAL,
            (JOURNAL_VERSION,),
        ).fetchone()
        if row:
            raise ManagerError("JOURNAL_INCOMPATIBLE", "Unsupported pending journal; use a compatible release.")

    def require_box_idle(self, value: str) -> None:
        box_id(value)
        self.require_mutation_safe()
        row = self.connection.execute(
            "SELECT 1 FROM operations o JOIN operation_boxes b ON o.id=b.operation_id "
            "WHERE b.box_id=? AND o.id != COALESCE(?, '') AND o.status IN " + _NONTERMINAL,
            (value, self.parent_operation),
        ).fetchone()
        if row:
            raise ManagerError("RECOVERY_REQUIRED", "A pending operation must be reconciled first.")

    def pending_count(self) -> int:
        return int(self.connection.execute(
            "SELECT count(*) FROM operations WHERE status IN " + _NONTERMINAL
        ).fetchone()[0])

    @staticmethod
    def _box(row: sqlite3.Row) -> Box:
        try:
            return Box(**dict(row))
        except (ManagerError, TypeError):
            raise ManagerError("STATE_INVALID", "Invalid registered box configuration; recovery required.") from None

    def boxes(self) -> list[Box]:
        return [self._box(row) for row in self.connection.execute("SELECT * FROM boxes ORDER BY id")]

    def get_box(self, value: str) -> Box:
        row = self.connection.execute("SELECT * FROM boxes WHERE id=?", (box_id(value),)).fetchone()
        if row is None:
            raise ManagerError("BOX_NOT_FOUND", "No registered box with that ID.")
        return self._box(row)

    def register_box(self, box: Box) -> None:
        """Internal only: caller holds admission and box locks before calling."""
        self.require_box_idle(box.id)
        with self.transaction():
            self.connection.execute(
                "INSERT INTO boxes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (box.id, box.name, box.relay, box.memory_mib, box.cpus,
                 box.pids_limit, box.container, box.credential_generation, box.mtu),
            )
