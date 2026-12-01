"""Stable control-plane failures; never include subprocess output."""
from __future__ import annotations


class ManagerError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


# Fixed text only: never interpolate an exception, provider output or a
# credential-bearing input into a persisted result or diagnostic report.
_ACTIONS = {
    "BOX_BUSY": ("The selected box is busy.", "Let the operation finish; inspect Operations before retrying."),
    "RECOVERY_REQUIRED": ("Resource or transaction recovery is required.", "Use Retry recovery in Operations; keep the retained data."),
    "WORKER_UNCERTAIN": ("Worker termination is not established.", "Inspect Operations and retry recovery after termination is verified."),
    "CONFLICT": ("A destination differs from the source.", "Review the target and approve replacement with a backup, or leave it unchanged."),
    "DISK_SPACE": ("Required free space is unavailable.", "Free space safely on the affected filesystem and retry."),
    "RENAME_DOMAIN": ("Atomic rename could not be proved.", "Use a supported same-domain storage layout; retain all copies."),
    "MEMORY_ADMISSION": ("Requested memory exceeds the admission limit.", "Stop an unneeded box or lower a stopped box's memory limit before starting it."),
    "BOX_RUNNING": ("The box must be stopped for this change.", "Stop the selected box, then retry."),
    "LIMITS_UNCERTAIN": ("A resource-limit update is unresolved.", "Keep the box stopped and retry recovery. If the request was not acknowledged, a safe host reboot is required first."),
    "RELAY_BUSY": ("The selected relay is already reserved.", "Select a distinct relay or stop the reserving box."),
    "VPN_NOT_VERIFIED": ("The selected VPN relay is not verified.", "Check the relay or reconnect; use offline shell only if needed."),
    "DEVICE_UNAVAILABLE": ("The approved device configuration is unavailable.", "Review Settings and import the approved WireGuard configuration."),
    "AUTH_SECRET_MISSING": ("The private unlock secret is missing.", "Keep the keyring unchanged; use shell-only recovery."),
    "AUTH_SECRET_INVALID": ("The private unlock secret failed validation.", "Keep the keyring unchanged; inspect authentication recovery."),
    "AUTH_UNAVAILABLE": ("Private authentication is not ready.", "Check the box state and use shell-only recovery if needed."),
    "CREDENTIAL_PENDING": ("Credential publication is not complete.", "Open Settings and retry pending copies."),
    "CREDENTIAL_CHANGED": ("The approved credential generation changed.", "Review Settings and retry the current generation."),
    "CREDENTIAL_PERMISSIONS": ("Credential permissions did not meet the contract.", "Preserve the native file and inspect the credential setup."),
    "CREDENTIAL_MISSING": ("No approved native credential is available.", "Complete authorized native login and explicit capture."),
    "UNSAFE_PATH": ("A path failed confinement checks.", "Select a confined regular file or directory; do not follow external links."),
    "GIT_LAYOUT": ("The Git layout is not supported for this transfer.", "Use a self-contained repository without external metadata."),
    "NATIVE_INVALID": ("Native conversation data could not be validated.", "Keep the original pair and try an independent Markdown handoff."),
    "COPY_FAILED": ("File staging did not complete successfully.", "Review permissions, free space and Diagnostics before retrying."),
    "BACKUP_UNAVAILABLE": ("The selected backup could not be validated.", "Keep retained data and inspect backup history and Operations."),
    "SNAPSHOT_UNAVAILABLE": ("The retained snapshot is unavailable or changed.", "Create a fresh snapshot from the source."),
    "RUNTIME_INCOMPATIBLE": ("The Docker or host security contract is not satisfied.", "Review Diagnostics; do not disable isolation or change host networking."),
    "INSTALL_FAILED": ("Native CLI installation did not complete.", "Inspect the box terminal; do not remove updater locks automatically."),
    "STARTUP_REQUIRED": ("First-launch checks are incomplete.", "Recover pending operations and use Retry startup."),
    "CANCELLED": ("The operation was cancelled before commit.", "Review retained state before requesting another operation."),
}


def operation_failure(code):
    if code in _ACTIONS:
        return _ACTIONS[code]
    if isinstance(code, str) and code.endswith("UNCERTAIN"):
        return ("The operation outcome is not established.", "Keep data unchanged and use Retry recovery in Operations.")
    return ("The operation did not complete.", "Inspect its stable error code and Diagnostics before retrying.")


def operation_description(record):
    """A committed parent journal need not mean every requested outcome succeeded."""
    status = record["status"]
    result = record.get("result") or {}
    if status not in ("committed", "failed", "rolled_back"):
        return ("Recovery required" if status == "recovery_required" else
                "Cancellation requested" if record.get("cancel_requested") else status.capitalize())
    if result.get("code"):
        return status.replace("_", " ").capitalize() + ": " + result["code"]
    pieces = []
    destinations = result.get("destinations", [])
    if destinations:
        succeeded = sum(row.get("status") == "committed" for row in destinations)
        pieces.append(f"{succeeded}/{len(destinations)} destinations committed")
    failed_restarts = sum(row.get("status") != "running" or
                          row.get("authentication", "ready") != "ready"
                          for row in result.get("restart", []))
    if failed_restarts:
        pieces.append(f"{failed_restarts} prior sessions not fully restored")
    if record["kind"] in ("start", "reconnect", "switch-relay", "observe"):
        observation = result.get("observation") or (result if record["kind"] == "observe" else {})
        if observation.get("status"):
            pieces.append("Relay: " + observation["status"])
    if record["kind"] == "offline-start":
        pieces.append("Explicitly offline")
        if result.get("authentication") not in (None, "ready"):
            pieces.append("Authentication: " + result["authentication"])
    if result.get("retention_warnings"):
        pieces.append("Backup retention needs attention")
    return "; ".join(pieces) if pieces else status.replace("_", " ").capitalize()
