"""Docker identity resolution; no public arbitrary command interface."""
from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import re
import stat
import selectors
import subprocess
import time

from .errors import ManagerError
from .model import Box, box_id, container_id
from .locking import private_dir
from .resolver import RESOLVER_TARGET, label_resolver, replace_resolver, resolver_path, verify_resolver_label

DOCKER = "/usr/bin/docker"
SAFE_ENV = {"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
            "HOME": "/", "DOCKER_HOST": "unix:///var/run/docker.sock"}
MANAGED_LABEL = "io.agy-box.managed"
BOX_LABEL = "io.agy-box.box-id"
OPERATION_LABEL = "io.agy-box.operation-id"
CAPABILITIES = frozenset({"CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID",
                          "SETGID", "SETUID", "KILL", "SETFCAP"})
STOPPED = frozenset({"created", "exited"})
GIB = 1024**3
AUTH_RUNTIME = "/run/agy-box"
AUTH_TMPFS = "rw,nosuid,nodev,noexec,size=16m,mode=0700,uid=1000,gid=1000"
_LIMIT = 1024 * 1024


def _docker_output(arguments: list[str], *, timeout: int = 30, data: bytes | None = None) -> bytes:
    """Internal fixed call sites only; never forward owner or box argv."""
    from .diagnostics import emit
    started = time.monotonic()
    args = [DOCKER, "--host", "unix:///var/run/docker.sock", *arguments]
    if data is not None and (type(data) is not bytes or len(data) > 4096):
        raise ManagerError("INVALID_ARGUMENT", "Invalid private control input.")
    try:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL if data is None else subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, cwd="/", env=SAFE_ENV,
                                   close_fds=True, start_new_session=True)
    except OSError:
        raise ManagerError("RUNTIME_UNAVAILABLE", "Docker is unavailable; check the daemon.") from None
    try:
        deadline = time.monotonic() + timeout
        if data is not None:
            assert process.stdin is not None
            try:
                process.stdin.write(data)
                process.stdin.close()
            except BrokenPipeError:
                raise ManagerError("RUNTIME_COMMAND_FAILED", "Docker private input was rejected.") from None
        data = bytearray()
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise ManagerError("RUNTIME_TIMEOUT", "Docker operation timed out; reconcile before retry.")
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > _LIMIT:
                    raise ManagerError("RUNTIME_OUTPUT_LIMIT", "Docker response exceeded the output limit.")
        try:
            code = process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise ManagerError("RUNTIME_TIMEOUT", "Docker operation timed out; reconcile before retry.") from None
        emit("docker", "subprocess", "failed" if code else "success", started=started,
             exit_status=code, code="RUNTIME_COMMAND_FAILED" if code else None)
        if code:
            raise ManagerError("RUNTIME_COMMAND_FAILED", "Docker operation failed; reconcile before retry.")
        return bytes(data)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.stdout is not None:
            process.stdout.close()
        if process.stdin is not None and not process.stdin.closed:
            process.stdin.close()


def _inspect_output(value: str) -> bytes:
    return _docker_output(["inspect", "--type=container", "--format",
                           "{{json .Id}}\n{{json .Config.Labels}}\n{{json .State.Status}}",
                           container_id(value)])


def inspect_managed(box: Box, *, operation_id: str | None = None) -> str:
    if box.container is None:
        return "unprovisioned"
    raw = _inspect_output(box.container)
    try:
        observed, labels, status = (json.loads(line) for line in raw.splitlines())
    except (ValueError, UnicodeError):
        raise ManagerError("RUNTIME_INVALID", "Docker returned invalid identity metadata.") from None
    if (observed != box.container or type(labels) is not dict
            or labels.get(MANAGED_LABEL) != "true" or labels.get(BOX_LABEL) != box.id):
        raise ManagerError("UNMANAGED_RESOURCE", "Registered container identity or labels do not match.")
    if operation_id is not None and labels.get(OPERATION_LABEL) != box_id(operation_id):
        raise ManagerError("UNMANAGED_RESOURCE", "Container operation identity does not match.")
    if status not in ("created", "running", "paused", "restarting", "removing", "exited", "dead"):
        raise ManagerError("RUNTIME_INVALID", "Docker returned an unknown runtime state.")
    return status


def _inventory(*filters: str) -> set[str]:
    args = ["ps", "--all", "--quiet", "--no-trunc"]
    for value in filters:
        args += ["--filter", value]
    try:
        return {container_id(value) for value in _docker_output(args).decode("ascii").splitlines()}
    except (UnicodeError, ManagerError) as error:
        raise ManagerError("RUNTIME_UNCERTAIN", "Cannot verify exact Docker resource inventory.") from error


def registered_presence(box: Box) -> str:
    """Absence requires successful exact-ID and box-label inventory queries.

    An inspect error, missing label on an existing ID, or additional
    generation is never interpreted as an absent registered resource.
    """
    labelled = _inventory("label=" + BOX_LABEL + "=" + box.id)
    if box.container is None:
        if labelled:
            raise ManagerError("RECOVERY_REQUIRED", "Unexpected container generation for unprovisioned box.")
        return "absent"
    exact = _inventory("id=" + container_id(box.container))
    if not exact and not labelled:
        return "absent"
    if exact != {box.container} or labelled != exact:
        raise ManagerError("RECOVERY_REQUIRED", "Docker resource inventory differs from the registered generation.")
    return inspect_managed(box)


def _json_inspect(box: Box, template: str):
    if box.container is None:
        raise ManagerError("BOX_UNPROVISIONED", "Box has no registered container.")
    try:
        return json.loads(_docker_output(["inspect", "--type=container", "--format",
                                          template, container_id(box.container)]))
    except (ValueError, UnicodeError):
        raise ManagerError("RUNTIME_INVALID", "Docker returned invalid metadata.") from None


def image_id(value: str) -> str:
    if type(value) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise ManagerError("INVALID_IMAGE", "A verified immutable local image ID is required.")
    return value


def runtime_name(box: Box, operation: str) -> str:
    return "agy-box-" + box_id(box.id) + "-" + box_id(operation)


def _box_directories(root: Path, box: Box) -> tuple[Path, Path]:
    private_dir(root)
    parent = private_dir(root / "boxes")
    directory = private_dir(parent / box_id(box.id))
    result = (directory / "home", directory / "workspace")
    for path in result:
        try:
            info = path.lstat()
        except OSError:
            raise ManagerError("UNSAFE_PATH", "Box data directory is missing.") from None
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 1000 or info.st_gid != 1000
                or ":" in str(path) or "\n" in str(path)):
            raise ManagerError("UNSAFE_PATH", "Box mount root has invalid type or ownership.")
    for path in result:
        require_no_mounts(path)
    return result


def require_no_mounts(path: Path) -> None:
    """Reject all host mounts at or below a manager-owned subtree."""
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = line.split()
        if len(fields) < 6:
            raise ManagerError("UNSAFE_PATH", "Cannot validate mount topology.")
        mounted = Path(re.sub(r"\\([0-7]{3})",
                              lambda m: chr(int(m.group(1), 8)), fields[4]))
        if mounted == path or path in mounted.parents:
            raise ManagerError("UNSAFE_PATH", "Unexpected mount at or below managed data root.")


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def prepare_new_directories(root: Path, box: Box) -> None:
    """Called only after durable create intent. Never adopt existing paths."""
    private_dir(root)
    parent = private_dir(root / "boxes", create=True)
    directory = parent / box_id(box.id)
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        raise ManagerError("RECOVERY_REQUIRED", "Box data directory already exists; reconcile.") from None
    _fsync_dir(parent)
    for name in ("home", "workspace"):
        path = directory / name
        path.mkdir(mode=0o700)
        os.chown(path, 1000, 1000, follow_symlinks=False)
        _fsync_dir(path)
    replace_resolver(root, box, ("127.0.0.1",), initial=True)
    _fsync_dir(directory)
    _fsync_dir(root)


def create_arguments(root: Path, box: Box, operation: str, image: str) -> list[str]:
    home, workspace = _box_directories(root, box)
    args = ["create", "--name", runtime_name(box, operation),
            "--label", MANAGED_LABEL + "=true",
            "--label", BOX_LABEL + "=" + box.id,
            "--label", OPERATION_LABEL + "=" + box_id(operation),
            "--network", "none", "--init", "--ipc", "private",
            "--cgroupns", "private", "--restart", "no",
            "--cap-drop", "ALL", "--user", "1000:1000",
            "--memory", str(box.memory_mib * 1024**2),
            "--memory-swap", str(box.memory_mib * 1024**2),
            "--cpus", str(box.cpus), "--pids-limit", str(box.pids_limit),
            "--volume", f"{home}:/home/agy:Z",
            "--volume", f"{workspace}:/workspace:Z",
            "--mount", f"type=bind,source={resolver_path(root, box)},target={RESOLVER_TARGET},readonly",
            "--tmpfs", AUTH_RUNTIME + ":" + AUTH_TMPFS,
            "--no-healthcheck"]
    for capability in sorted(CAPABILITIES):
        args += ["--cap-add", capability]
    return args + [image_id(image)]


def verify_config(root: Path, box: Box) -> None:
    inspect_managed(box)
    home, workspace = _box_directories(root, box)
    host = _json_inspect(box, "{{json .HostConfig}}")
    mounts = _json_inspect(box, "{{json .Mounts}}")
    config = _json_inspect(box, "{{json .Config}}")
    resolver = resolver_path(root, box)
    verify_resolver_label(root, box)
    try:
        def caps(values):
            return {v.removeprefix("CAP_") for v in (values or [])}
        bind_mounts = [m for m in mounts if m["Type"] == "bind"]
        other_mounts = [m for m in mounts if m["Type"] != "bind"]
        mount_values = {(m["Type"], m["Source"], m["Destination"], m["RW"]) for m in bind_mounts}
        tmpfs = host["Tmpfs"]
        runtime_mount_ok = (set(tmpfs) == {AUTH_RUNTIME}
                            and set(tmpfs[AUTH_RUNTIME].split(",")) == set(AUTH_TMPFS.split(","))
                            and len(other_mounts) <= 1
                            and all(m["Type"] == "tmpfs" and m["Destination"] == AUTH_RUNTIME
                                    and not m.get("Source") and m["RW"] for m in other_mounts))
        expected = {("bind", str(home), "/home/agy", True),
                    ("bind", str(workspace), "/workspace", True),
                    ("bind", str(resolver), RESOLVER_TARGET, False)}
        valid = (
            host["NetworkMode"] == "none" and host["Init"] is True
            and host["Privileged"] is False and host["IpcMode"] == "private"
            and host["CgroupnsMode"] == "private"
            and not host.get("PidMode") and not host.get("UTSMode")
            and not host.get("UsernsMode") and not host.get("Devices")
            and not host.get("DeviceRequests") and not host.get("SecurityOpt")
            and not host.get("PortBindings") and not host.get("PublishAllPorts")
            and not host.get("ReadonlyRootfs")
            and host["RestartPolicy"]["Name"] == "no"
            and host["Memory"] == box.memory_mib * 1024**2
            and host["MemorySwap"] == host["Memory"]
            and host["NanoCpus"] == box.cpus * 10**9
            and host["PidsLimit"] == box.pids_limit
            and caps(host["CapDrop"]) == {"ALL"}
            and caps(host["CapAdd"]) == CAPABILITIES
            and set(host["Binds"]) == {f"{home}:/home/agy:Z", f"{workspace}:/workspace:Z"}
            and len(bind_mounts) == 3 and mount_values == expected and runtime_mount_ok
            and len(host.get("Mounts") or []) == 1
            and host["Mounts"][0]["Type"] == "bind"
            and host["Mounts"][0]["Source"] == str(resolver)
            and host["Mounts"][0]["Target"] == RESOLVER_TARGET
            and host["Mounts"][0]["ReadOnly"] is True
            and config["User"] == "1000:1000"
            and not config.get("Entrypoint")
            and config["Cmd"] == ["/usr/bin/sleep", "infinity"])
    except (KeyError, TypeError, AttributeError, ValueError):
        valid = False
    if not valid:
        raise ManagerError("RUNTIME_UNSAFE", "Container configuration differs from the isolation baseline.")


def create_container(root: Path, box: Box, operation: str, image: str) -> Box:
    """Create an inert container; caller has already journaled resource intent."""
    raw = _docker_output(create_arguments(root, box, operation, image))
    try:
        value = container_id(raw.decode("ascii").strip())
    except (UnicodeError, ManagerError):
        raise ManagerError("RUNTIME_INVALID", "Cannot verify the newly created container ID.") from None
    created = replace(box, container=value)
    if inspect_managed(created, operation_id=operation) != "created":
        raise ManagerError("RUNTIME_UNSAFE", "New container is not stopped.")
    label_resolver(root, created)
    verify_config(root, created)
    return created


def require_daemon_compatible() -> None:
    """Production preflight; never alter Docker or SELinux configuration."""
    try:
        if Path("/sys/fs/selinux/enforce").read_text().strip() != "1":
            raise ValueError()
        raw = _docker_output(["info", "--format",
                              "{{json .SecurityOptions}}\n{{json .CgroupVersion}}"])
        options, cgroups = [json.loads(line) for line in raw.splitlines()]
        names = {item.split(",")[0] for item in options}
        if (cgroups != "2" or "name=selinux" not in names
                or "name=seccomp,profile=builtin" not in options
                or names & {"name=rootless", "name=userns"}):
            raise ValueError()
    except (OSError, ValueError, TypeError, AttributeError):
        raise ManagerError("RUNTIME_INCOMPATIBLE",
                           "Require rootful cgroups v2 Docker with default seccomp and enforcing SELinux labeling.") from None


def verify_unmapped_user_namespace(box: Box) -> None:
    if inspect_managed(box) != "running":
        raise ManagerError("RUNTIME_UNSAFE", "Container is not running.")
    pid = _json_inspect(box, "{{json .State.Pid}}")
    if type(pid) is not int or pid <= 1:
        raise ManagerError("RUNTIME_INVALID", "Container PID is invalid.")
    try:
        for filename in ("uid_map", "gid_map"):
            if Path(f"/proc/{pid}/{filename}").read_text().split() != ["0", "0", "4294967295"]:
                raise ValueError()
    except (OSError, ValueError):
        raise ManagerError("RUNTIME_INCOMPATIBLE", "Container user namespace mapping is unsupported.") from None
    if inspect_managed(box) != "running" or _json_inspect(box, "{{json .State.Pid}}") != pid:
        raise ManagerError("RUNTIME_CHANGED", "Container identity changed during verification.")


def verify_mount_contexts(root: Path, box: Box, *, running: bool) -> None:
    """Check the private mount categories and, when running, actual process context."""
    from .resolver import _mount_label
    label = _mount_label(box)
    if not label:
        # Generic hosted CI only; production admission requires SELinux.
        return
    try:
        for path in _box_directories(root, box):
            observed = os.getxattr(path, "security.selinux", follow_symlinks=False).rstrip(b"\0").decode("ascii")
            if observed != label:
                raise ValueError()
        if running:
            pid = _json_inspect(box, "{{json .State.Pid}}")
            reported = _json_inspect(box, "{{json .ProcessLabel}}")
            if type(pid) is not int or pid <= 1 or type(reported) is not str:
                raise ValueError()
            context = reported.split(":", 3)
            if (len(context) != 4 or context[2] != "container_t"
                    or context[3] != label.split(":", 3)[3]):
                raise ValueError()
            actual = Path(f"/proc/{pid}/attr/current").read_text(encoding="ascii").strip().rstrip("\0")
            if actual != reported or inspect_managed(box) != "running" or _json_inspect(box, "{{json .State.Pid}}") != pid:
                raise ValueError()
    except (OSError, UnicodeError, ValueError):
        raise ManagerError("RUNTIME_LABEL", "Container process or private mount SELinux context differs from its registered category.") from None


def start_isolated(root: Path, box: Box) -> None:
    """Runtime primitive only; P2/P1c own tunnel/authentication readiness."""
    verify_config(root, box)
    status = inspect_managed(box)
    if status in STOPPED:
        _docker_output(["start", container_id(box.container)])
    elif status != "running":
        raise ManagerError("RUNTIME_STATE", "Container cannot start in its observed state.")
    verify_unmapped_user_namespace(box)
    verify_mount_contexts(root, box, running=True)


def stop_container(box: Box) -> None:
    status = inspect_managed(box)
    if status in STOPPED:
        return
    if status != "running":
        raise ManagerError("RUNTIME_STATE", "Container cannot stop in its observed state; reconcile.")
    _docker_output(["stop", "--time", "30", container_id(box.container)], timeout=45)
    if inspect_managed(box) not in STOPPED:
        raise ManagerError("RECOVERY_REQUIRED", "Container termination could not be verified.")


def remove_stopped_container(box: Box) -> None:
    if inspect_managed(box) not in STOPPED:
        raise ManagerError("RUNTIME_STATE", "Stop and verify the registered container before removal.")
    _docker_output(["rm", container_id(box.container)])


def require_memory_admission(total_bytes: int, active_limits: list[int], candidate: int) -> None:
    """Admission arithmetic; caller serializes active and pending reservations."""
    if (type(total_bytes) is not int or total_bytes <= 0
            or type(candidate) is not int or candidate <= 0
            or any(type(value) is not int or value <= 0 for value in active_limits)):
        raise ManagerError("INVALID_ARGUMENT", "Invalid memory admission inputs.")
    reserve = max(2 * GIB, (total_bytes + 3) // 4)
    if sum(active_limits) + candidate > total_bytes - reserve:
        raise ManagerError("MEMORY_ADMISSION", "Insufficient RAM after host reserve; lower box memory limits.")
