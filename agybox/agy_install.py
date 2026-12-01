"""Official CLI installation, confined to an explicitly selected verified box."""
from __future__ import annotations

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
    return {"version": match.group(1) if match else "Unrecognized"}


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
    try:
        _docker_output([*args, "/usr/bin/timeout", "--kill-after=10s", "600s",
                        "/bin/bash", "--noprofile", "--norc", "-o", "pipefail", "-c", script], timeout=625)
    except ManagerError as error:
        if error.code in ("RUNTIME_TIMEOUT", "RUNTIME_OUTPUT_LIMIT"):
            raise ManagerError("INSTALL_UNCERTAIN", "Installation may still be running. Recover the box before retrying.") from None
        raise ManagerError("INSTALL_FAILED", "Native installation failed. Retain the box; check the installer in its terminal and retry. Do not remove updater locks automatically.") from None
    result = version(box)
    if result["version"] in ("Unavailable", "Unrecognized"):
        raise ManagerError("INSTALL_VERSION", "Installer finished but the native version could not be verified; check the box terminal.")
    return result
