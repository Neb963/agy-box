"""Official CLI installation, confined to an explicitly selected verified box."""
from __future__ import annotations

import json
import re

from .auth import ensure_authentication
from .errors import ManagerError
from .network_lifecycle import _observe_locked
from .runtime import _docker_output, inspect_managed, require_daemon_compatible
from .model import container_id

# Official Linux installation documented at
# https://antigravity.google/docs/getting-started?tab=cli
INSTALLER = "https://antigravity.google/cli/install.sh"
PATH = "/home/agy/.local/bin:/usr/local/bin:/usr/bin:/bin"
VERSION = re.compile(r"(?:agy\s+|Antigravity(?: CLI)?\s+|v)?([0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]{1,64})?)", re.ASCII | re.IGNORECASE)


def _args(box):
    if inspect_managed(box) != "running":
        raise ManagerError("BOX_STATE", "Start this box first.")
    return ["exec", "--user", "1000:1000", "--workdir", "/home/agy",
            "--env", "HOME=/home/agy", "--env", "PATH=" + PATH,
            container_id(box.container)]


def version(box):
    require_daemon_compatible()
    try:
        value = _docker_output([*_args(box), "/usr/bin/timeout", "--kill-after=2s", "10s",
                                "/home/agy/.local/bin/agy", "--version"], timeout=15).decode("ascii").strip()
    except (ManagerError, UnicodeError):
        return {"version": "Unavailable"}
    match = VERSION.fullmatch(value)
    return {"version": match.group(1) if match and len(match.group(1)) <= 128 else "Unrecognized"}


def normalized_version(value):
    if type(value) is not str or len(value) > 128:
        return None
    match = VERSION.fullmatch(value)
    return value if match and match.group(1) == value else None


def cached_version(state, box):
    """Only last-observed version for the exact registered generation."""
    row = state.connection.execute("SELECT value FROM settings WHERE key=?", ("agy-version:" + box.id,)).fetchone()
    if row is not None and box.container:
        try:
            record = json.loads(row[0])
            if record["container"] == box.container:
                return normalized_version(record["version"])
        except (ValueError, TypeError, KeyError):
            pass
    return None


def observe_version(state, box):
    if inspect_managed(box) != "running":
        return {"version": cached_version(state, box) or "Unavailable", "last_observed": True}
    result = version(box)
    observed = normalized_version(result["version"])
    with state.transaction():
        if observed:
            record = json.dumps({"container": box.container, "version": observed})
            state.connection.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                     ("agy-version:" + box.id, record))
        else:
            state.connection.execute("DELETE FROM settings WHERE key=?", ("agy-version:" + box.id,))
    return {**result, "last_observed": False}


def install(root, state, identifier):
    require_daemon_compatible()
    state.require_box_idle(identifier)
    box = state.get_box(identifier)
    if _observe_locked(root, state, box).status != "Verified":
        raise ManagerError("VPN_NOT_VERIFIED", "Verify the selected relay before installing.")
    bus = ensure_authentication(root, box)
    args = _args(box)
    # All command text is fixed, not interpolated from owner/box input. The
    # timeout runs INSIDE Docker so killing the host client is not the only
    # bound. Native installer output is deliberately not retained.
    args[-1:-1] = ["--env", "DBUS_SESSION_BUS_ADDRESS=" + bus, "--env", "XDG_RUNTIME_DIR=/run/agy-box"]
    # Never execute a partially downloaded installer. Create a private
    # temporary file as agy inside this verified box and execute only after
    # successful HTTPS retrieval; no host shell or provider automation.
    script = (
        "set -eu; umask 077; file=$(/usr/bin/mktemp /tmp/agy-installer.XXXXXXXX); "
        "trap '/usr/bin/rm -f -- \"$file\"' EXIT; "
        "/usr/bin/curl --proto '=https' --proto-redir '=https' -fsSL "
        "--connect-timeout 15 --max-time 180 --max-filesize 10485760 -o \"$file\" " + INSTALLER +
        "; /bin/bash \"$file\""
    )
    # An unsuccessful update may still have changed the installed binary.
    # Do not present the earlier observation as evidence for this generation.
    with state.transaction():
        state.connection.execute("DELETE FROM settings WHERE key=?", ("agy-version:" + box.id,))
    try:
        _docker_output([*args, "/usr/bin/timeout", "--kill-after=10s", "600s",
                        "/bin/bash", "--noprofile", "--norc", "-o", "pipefail", "-c", script], timeout=625)
    except ManagerError as error:
        if error.code in ("RUNTIME_TIMEOUT", "RUNTIME_OUTPUT_LIMIT"):
            raise ManagerError("INSTALL_UNCERTAIN", "Installation may still be running. Recover the box before retrying.") from None
        raise ManagerError("INSTALL_FAILED", "Native installation failed. Retain the box; check the installer in its terminal and retry. Do not remove updater locks automatically.") from None
    result = observe_version(state, box)
    if result["version"] in ("Unavailable", "Unrecognized"):
        raise ManagerError("INSTALL_VERSION", "Installer finished but the native version could not be verified; check the box terminal.")
    return result
