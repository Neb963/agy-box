# agy-box — Product and technical specification

**Revision:** 0.7 · 2026-12-01  
**Status:** Approved v0.6 contract with owner-approved public repository/CI amendment (2026-12-01); G1 remains resolved. Supersedes v0.6. Production implementation may proceed; release gates remain mandatory.  
**Repository:** [Neb963/agy-box](https://github.com/Neb963/agy-box) (public, owner-approved to conserve CI credits).  
**Audience:** Owner, independent reviewers, and implementing agents.

## 1. Product contract

agy-box is a single-user Linux desktop application for operating persistent, isolated development environments (boxes). Each box owns its filesystem, installed packages, terminal sessions and AGY authentication/state. All boxes use the same configured GitHub identity. The owner selects a specific Mullvad relay for each box using one imported WireGuard device configuration.

The normal workflow is: install once, import the WireGuard configuration, create the first box, choose a relay, configure GitHub once, authenticate AGY through its native terminal, and work. Switch boxes without closing their terminals. Copy selected files, entire repositories, workspace contents or selected conversation context explicitly between any boxes, in any direction. No repeated setup after successful installation and native login, except when the provider requires reauthentication or recovery is necessary. New boxes receive the approved GitHub credential automatically; AGY login remains private and manual.

**Binding owner decisions:** one registered Mullvad key across distinct simultaneous relays (owner-tested behavior); independent storage and conversation copy operations; Markdown conversation handoff is a required feature; no usage monitoring or quota feature. Native AGY conversation transfer is required by default; the owner has successfully tested copying the conversation database and brain directory. GitHub is authenticated once and its generated credential file is distributed locally to all boxes. The manager provides a generic interactive terminal, installation support and local file management, not an automated AGY wrapper: no headless AGY calls for inference, automatic prompts, credential switching, quota-based scheduling, usage polling, private service APIs or automatic exit rotation. Google documents restrictions on third-party AGY wrapping and automated account rotation under consumer plans [S01]. Use only authorized native workflows; the distinction between a terminal and a wrapper is not a provider authorization determination.

### Scope

| Required | Excluded from v1 |
|---|---|
| Persistent boxes, interactive terminals, user-installed packages | Windows, macOS, WSL, remote hosts |
| One WireGuard device config; automatically loaded relay catalog; explicit relay per box | Multi-device pool, host-wide VPN, proxy stack, automatic relay rotation |
| Common GitHub identity, separate credential copies | Shared writable home, agent forwarding, host credential mounts |
| Copy files/repository/workspace; Copy AGY MD | Continuous sync, persistent shared host mounts, database history merging |
| Native AGY setup and manual use; default native conversation copy | Usage/count dashboard, automatic prompting/account switching, protocol emulation |
| One installer, local diagnostics, GitHub Actions | Web server, cloud storage, enterprise tenancy, plugin SDK |

### Terminology

| Term | Meaning |
|---|---|
| Owner | Trusted local user operating the application. |
| Manager | Desktop application and narrowly scoped host helper. |
| Box | Persistent Docker container plus private data and selected relay. |
| Workspace | The box's `/workspace` directory. |
| Repository | Self-contained Git working directory within a workspace. |
| Conversation | One native AGY conversation identified by its AGY ID. |
| Context export | Portable Markdown record of available conversation history and artifacts, not native execution state. |
| Relay | Named Mullvad WireGuard server. |
| Transfer | Explicit copy from one source to one or more destinations; never background sync. |
| Snapshot | Verified, immutable copy of selected data created for a transfer or recovery. |

## 2. Architecture and decisions

One Python codebase. One desktop process. One installed host helper. One container image. Docker, WireGuard, SQLite and tmux supply the underlying primitives. No resident application server, message broker, ORM, custom terminal emulator or container-side manager agent. Reuse the image for short-lived isolated parsing jobs if needed.

```text
Owner
  │
GTK desktop (unprivileged; VTE terminal)
  │ fixed helper commands / PTY, installed owner authorization
Host helper (trusted, root-owned installed code)
  ├── SQLite (including recovery journal) + protected configuration
  ├── Docker lifecycle + offline data operations
  └── WireGuard namespace lifecycle
        ├── Box A: private home/workspace, tmux, AGY, relay A
        ├── Box B: private home/workspace, tmux, AGY, relay B
        └── Box C: private home/workspace, tmux, AGY, relay C
```

| Decision | Selected baseline | Rationale / compromise |
|---|---|---|
| Host | Fedora 43 KDE Plasma, x86-64, systemd, cgroups v2, SELinux enforcing | Sole supported host, confirmed by owner. Btrfs is the observed storage ancestor; actual storage layout must pass preflight. |
| Runtime | Rootful Docker Engine, native Linux | Established lifecycle and PTY support. Shared kernel is not a VM security boundary. |
| GUI | Fedora system Python 3.14, GTK 3, PyGObject, VTE 2.91 | Fedora packages the bindings [S40]. No custom binding builds. |
| Box OS | Ubuntu 24.04 base image, common development tools | Independent of host distribution; fixed internal paths. Base image digest and dependency versions are recorded per build. |
| Network | Host-created kernel WireGuard interface in each box network namespace | No ordinary network interface in the box [S04–S05]. Owner-tested shared-key operation; verify direct tunnel implementation. |
| Persistent state | Private bind-mounted home and workspace; retain container writable layer | Installed system packages survive stop/start. Rebuild resets the writable layer. |
| Transfer | Offline snapshot, explicit replace, durable rollback | Short interruption in exchange for avoiding live filesystem and SQLite races. |
| State database | SQLite, short transactions and per-box locks | Durable operation records without a separate database service. |
| Privilege boundary | Installed root helper invoked through constrained sudo policy | Avoid a root GUI and unrestricted Docker group membership. Passwordless fixed helper only; same-owner host processes are trusted for managed operations. |

Decisions about GUI, storage implementation and helper transport are reversible behind small module boundaries. Persistent directory layout, isolation promises and AGY compatibility are expensive to change; verify them before committing to a release. Do not introduce alternate implementations without evidence that the baseline fails. G1 is resolved by the actual owner report and explicit approval in [the host baseline record](docs/host-baseline.md). Fedora 43 KDE is the sole supported host. Keep SELinux enforcing and require Docker SELinux labeling. Use private `:Z` only on validated manager-owned home/workspace roots [S27]; never use shared labels, unconfined mode, global policy weakening or relabel outside managed roots. Verify destination-specific labels after transfers, not source labels. Probe actual Btrfs rename domains on the owner filesystem, including subvolume and mount boundaries; filesystem type alone does not establish rename compatibility [S29]. The Ubuntu box image is independent of the host distribution.

## 3. Install, upgrade and operate

| ID | Requirement | Verification |
|---|---|---|
| INS-01 | The installer preflights Fedora 43/x86-64, enforcing SELinux, disk space and existing Docker compatibility before changing application files; uses the native package manager to install declared missing dependencies. First launch checks actual daemon, cgroups and WireGuard functionality. Unsupported hosts fail before application setup. | Fresh supported install; unsupported host and incompatible Docker rejection. |
| INS-02 | The installer installs a desktop launcher, root-owned helper, fixed authorization policy and versioned application files. The owner launches from the application menu. | Fresh installation opens the window without a terminal command. |
| INS-03 | The installer never adds the owner to the Docker group, changes the host VPN, rewrites daemon configuration, replaces an existing Docker installation or modifies unrelated containers. Incompatible existing configuration produces a specific error. | Before/after configuration and unrelated container comparisons. |
| INS-04 | Re-running the installer with the same release preserves all box data and settings. | Run twice; compare state and credentials using synthetic values. |
| INS-05 | Install/upgrade/uninstall acquires the exclusive lifetime lock defined below before changing installed code; rejects active GUI/helper/worker or unresolved launch intent without interrupting work. Install versioned root-owned release files, then switch the active release atomically. First launch recovers pending operations with compatible journal reader, backs up SQLite and migrates transactionally before enabling mutations. On failure keep old state and backup; show previous-release activation/recovery instructions. | GUI lifetime and launch/upgrade race tests; active-worker upgrade rejection; prior-version journal recovery; migration failure, rollback and reinstall. |
| INS-06 | Uninstall removes application code and authorization policy but retains box data by default. Removing data is a separate confirmed action. | Reinstall recovers retained boxes. |

Distribute a versioned release archive built by GitHub Actions with one idempotent `sudo ./install.sh` installation command and an uninstall command. Owner extracts the archive from the trusted release or verified workflow artifact and runs the installer; no manual Docker configuration or custom package build. The installer verifies release contents, selects the initiating non-root owner explicitly (if ambiguous, require one owner argument), preflights platform, and installs missing host dependencies using the selected distribution’s native package manager. For Fedora 43 use DNF. Candidate manifest: `moby-engine` and `docker-cli` only if no compatible Docker Engine exists; `iproute`, `wireguard-tools`, `nftables`, `rsync`, `sudo`, `python3`, `python3-gobject`, `gtk3`, `vte291`, `ca-certificates`, `systemd`, `container-selinux`, `policycoreutils`, `libselinux-utils`. Verify package availability, command paths, actual capabilities and Gtk 3.0/Vte 2.91 imports before finalizing the manifest [S40]. Require SELinux enforcing and reject incompatible Docker security settings; never disable SELinux or change daemon configuration. Never replace a compatible existing Docker install or add third-party repositories. Install into versioned root-owned `/opt/agy-box/releases/<release>/` with a root-owned active symlink and a fixed root-owned launcher/helper path; stage and validate new files before activation. Keep one previous installed version for explicit rollback. Install the desktop entry and `/etc/sudoers.d/90-agy-box` (no dot or trailing tilde, root-owned 0440); validate proposed policy, then full tree with `visudo -c`; restore prior policy on failure. Verify effective helper authorization and logging policy as specified in SEC-01. Run the owner status probe only after releasing the installer’s exclusive lock (the helper takes the shared lock). Validate policy before activation; if the post-activation probe fails, report recovery instructions and retain the previous policy and release. Any rollback must reacquire the exclusive lock; never switch releases while a GUI or worker is active. No recurring administrator prompts. Use one stable lifetime lock at `/opt/agy-box/upgrade.lock` (root:root, 0644; root-owned 0755 non-writable parent). Initialize once without truncating or replacing an existing inode; reject symlinks and unexpected ownership/type. Keep the lock file and parent on uninstall so all processes lock the same inode. GUI launcher opens the file read-only with no-follow and holds `flock(LOCK_SH)` for the entire GUI process lifetime, before resolving the active release. Every helper command and transient worker takes the same shared lock before loading release code and holds it through completion; acquire before per-box/admission locks. Lock descriptors do not leak to children. Installer takes `LOCK_EX|LOCK_NB` before modifying code or authorization. If busy, exit with one actionable message: close agy-box and let operations finish, then retry. A concurrent GUI/helper launch fails promptly with Update in progress; retry after activation. Under the exclusive lock verify no nonterminal operation or active/activating operation service; an unresolved launch intent blocks activation until normal recovery finishes. Do not terminate active work to upgrade. [S37] Installer changes code and authorization only; data recovery and migration occur on first launch. If setup fails before activation, leave the previous release active where present and show an actionable error; post-activation failure follows the recovery rule above. Uninstall preserves `/var/lib/agy-box` and manager-owned containers by default. Do not build `.deb`/RPM toolchains unless the owner later requests them.

## 4. Host boundary and box lifecycle

### 4.1 Trust model

The owner trusts the installed manager, host administrator and the owner’s host login session for managed box operations, not arbitrary code running in a box. A process already running as the owner on the host can invoke the same fixed helper operations without a password; agy-box does not isolate boxes from a compromised host session. The helper must still never grant arbitrary host root execution. A box may execute downloaded dependencies or scripts and may obtain root inside the box. It must not thereby obtain host administrative access, see unrelated files, read another box's private state or change host routing. The manager must not make a container escape easier. Kernel, Docker and terminal-emulator vulnerabilities remain outside the isolation guarantee; use VMs instead if isolation from intentionally hostile code is required.

GitHub is an intentional shared external capability. All boxes authorized with the same credential can read or modify the same permitted remote repositories. Network isolation does not prevent communication through a public remote service. No permanent host directory sharing is provided in v1. Explicit import/export is the only host file-transfer boundary.

| ID | Requirement | Verification |
|---|---|---|
| SEC-01 | GUI runs as owner without root or new Docker socket access. Root-owned helper uses a fixed-path `NOPASSWD: NOSETENV: NOLOG_INPUT: NOLOG_OUTPUT:` sudoers rule and `sudo -n`. Retain default `use_pty`; scope any change to the interactive helper only if a reproducible PTY test requires it. Reject absent authorization immediately. Apply both no-I/O-logging tags unconditionally to this helper only. Validate full-tree `visudo -c`, inspect effective matching rule using `sudo -l -U <owner>` and execute a harmless status probe as the owner with `sudo -n`; reject conflicting policy or unsupported sudo. Test actual I/O logging with synthetic canaries under a test policy enabling global I/O logging; neither input nor output may appear in sudo I/O logs. Do not disable unrelated host auditing [S28]. | Desktop launch, structured streams, PTY resize/signals, full-tree sudoers validation, secret canary, unrelated commands denied by this rule. |
| SEC-02 | The helper accepts a fixed command set; validates operation, UUID, arguments, paths and ownership; resolves Docker identifiers from manager records; never accepts arbitrary host commands, Docker options or mount paths. | Malformed and hostile input tests; unmanaged container denied. |
| SEC-03 | The helper runs isolated Python (`-I` or equivalent), imports root-owned installed modules only, sets a safe cwd and umask, uses absolute executable paths, an explicit sanitized environment, argument arrays and bounded output; no shell interpolation, arbitrary host commands, user plugins, executable config or secrets in argv. | Injection, PATH/PYTHONPATH, malicious cwd and secret-canary tests. |
| SEC-04 | Containers receive no Docker/helper socket, host home, external writable mount, host devices, host PID/IPC/network namespace, display or SSH agent. Use default Docker seccomp and enforcing SELinux with Docker SELinux labeling enabled and distinct private category labels for each box, no privileged mode, `--cap-drop=ALL` and the capability baseline below. Do not set `no-new-privileges` on boxes requiring sudo. | Inspect Docker security options, process/mount contexts and independent private categories; exercise sudo/apt and deny routing, mounts, cross-box and host access as container root. |
| SEC-05 | Root helper confines box paths to registered root-owned parent directories, rejects symlinked intermediate components, nested mounts and arbitrary host root paths. Offline copies use established file tools, not a custom recursive copy engine; preserve approved metadata only. Never execute or parse untrusted repo/AGY content as root. Host import/export reads/writes arbitrary owner-selected paths only under the owner UID. | Traversal, symlink, special-file, malicious metadata, archive and permission tests. |
| SEC-06 | Default per box: 2 GiB RAM (configurable), total memory+swap equal to RAM, 2 CPUs (or available cores if fewer), 512 PIDs. Reserve max(2 GiB, 25% of host RAM); reject new starts when sum of running limits plus candidate exceeds RAM minus reserve. Display reason and allow owner to lower configured limits. | Inspect cgroups; stress memory, fork and CPU limits; reject over-budget starts. |
| SEC-07 | Display free space on managed-data and Docker backing filesystems; warn below max(2 GiB, 5% capacity). Preflight incremental writes by counting apparent file bytes per directory entry (including repeated hardlinks), filesystem block rounding, metadata allowance, source snapshot, destination stage, SQLite scratch/output and any additional backup allocations; retain reserve. Reject if insufficient. No automatic shutdown. | Hardlink-heavy and sparse fixtures, low-space preflight and actual ENOSPC recovery. |
| SEC-08 | Never change global Docker user namespace configuration. Baseline uses rootful Docker with no user remapping assumed; verify actual mappings and reject untested mappings rather than disable them. Root-owned private data parents are not exposed to the owner or other boxes directly. | Verify parent permissions, UID mapping, protected mounts and rejected unsupported config. |

Rootful Docker without user namespace remapping is the default assumption, not a hardened sandbox [S22]. Enabling daemon-wide remapping can affect existing containers and bind mount ownership [S06]. A hard storage quota is not portable across Docker storage drivers [S07]. The v1 disk safeguard is therefore best-effort, not a guarantee against a fast disk-filling process. No background disk watchdog runs when the GUI is closed and no helper operation is active. If the owner requires hard disk isolation, select a dedicated quota-capable filesystem or VM during audit rather than advertise unsupported quotas. CPU and memory limits are mandatory [S08].

Capability baseline: `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `FSETID`, `SETGID`, `SETUID`, `KILL`, `SETFCAP` (test sudo and representative package installs without `SYS_CHROOT` and `AUDIT_WRITE`; add only a capability demonstrated necessary by a failing test and document the scope). No `NET_ADMIN`, `NET_RAW`, `SYS_ADMIN`, `MKNOD`, `LINUX_IMMUTABLE`, `SYS_PTRACE` or host-level capability additions. A failed package that needs unsupported privileges reports its native error; do not broaden capabilities silently. `SETFCAP` permits ordinary in-box package installation; copied file capabilities are stripped. No execution of box-controlled binaries on the host. The host helper must not invoke a shell or Git on a box-controlled working tree as root. Docker root without remapping is not host UID isolation; containment depends on mounts, capabilities, kernel and runtime. Hard disk quotas are not guaranteed; a fast disk fill can affect the host. Do not claim protection from kernel escapes or a compromised host login session.

### 4.2 Data layout

All box IDs are manager-generated UUIDs; names are editable display labels. Root-owned manager directories use mode 0700. Box data directories use the appropriate numeric UID/GID for the runtime; the containing host directory is inaccessible to other ordinary host users. Never derive a host path from a display label.

```text
/var/lib/agy-box/
  state.sqlite
  secrets/                  # host-only; GitHub, WireGuard, per-box keyring unlock secrets; no box mounts
  boxes/<box-id>/
    home/                   # bind to /home/agy
    workspace/              # bind to /workspace
  transfers/<operation-id>/ # source snapshots; journal in SQLite
  backups/                  # retained replacement snapshots / index
  locks/                    # per-box and short global admission locks; upgrade lock is under /opt/agy-box
  logs/                     # bounded structured events
```

Inside every box, the user is `agy` (UID/GID 1000 unless a verified mapping requires a different host UID). `HOME=/home/agy`; the workspace root is `/workspace`. Persistent home and workspace are the only implicit application data mounts. Docker's normal runtime mounts are not host directory sharing. Preserve the container writable layer until explicit rebuild or deletion [S09].

| ID | Requirement | Verification |
|---|---|---|
| BOX-01 | Create provisions private directories, a labeled container, a selected relay and an `agy` user with container-local passwordless sudo; Ubuntu base includes Git, gh, tmux, Python/venv/pip, Node/npm, curl, CA certificates, build utilities, D-Bus and Linux keyring dependencies. Container PID 1 uses Docker `--init` with an inert long-running command; no network-dependent application workload starts until manager networking is ready; private local authentication services may start while isolated (AUTH-04). | Create two boxes; tool, mount and no-startup-traffic checks. |
| BOX-02 | Run the official AGY installer as `agy` after the private home mount and VPN are ready; use documented flags only, bounded execution, and the box-local PATH. Discover actual version on demand. If installation/update fails, retain the box, expose native error safely and offer Retry; never delete an updater lock automatically. | Installer failure, timeout, PATH, version drift and authorized live smoke test. |
| BOX-03 | Start creates or verifies the network namespace and VPN before allowing normal managed sessions. Initialize private authentication services before normal or explicitly offline attachment (AUTH-04). On VPN failure, leave the box stopped or isolated and show Retry; explicitly requested offline shell remains available when the box is running and isolated. | Fail each startup step; no cleartext connectivity. |
| BOX-04 | Stop terminates running processes gracefully, then uses Docker's bounded termination fallback if necessary. Warn once if active sessions will end. | Active terminal stops; files and installed packages persist. |
| BOX-05 | Start/stop and host reboot preserve home, workspace and writable layer. No automatic AGY startup after reboot. | Package/data persistence after container kill/start and Docker daemon restart in CI; real reboot on supported host before release. |
| BOX-06 | Rebuild retains the previous stopped container and backs up private mounted data before new container changes it; confirm loss of system packages once. On failure restore mounted data and old container. On success preserve home/workspace; remove old container only after verification. | Failure after new container writes; rollback restores old container and data. |
| BOX-07 | Delete requires one confirmation showing what will be removed. Delete only manager-owned resources for that UUID; retain recoverable backups until explicit purge. | Delete one box; verify all others unchanged. |
| BOX-08 | Support explicit one-shot host import/export through a native file picker, only from/to owner-accessible locations. No persistent shared host mounts, including read-only mounts, in v1. | Host UID access checks; no host directory added to running box mounts. |

Box-private paths are persistent, not shared host paths. Never expose the data directory in a host file manager as root; exported files are new, owner-readable copies with unsafe metadata stripped.

### 4.3 Lifecycle and operation concurrency

Persist desired configuration; derive observed state from Docker and probes. Acquire per-box `flock` locks in sorted UUID order for mutating operations; acquire a short global admission lock for relay reservation, memory admission, creation/deletion metadata and schema migration. Never hold that global lock during a copy, Docker build or network request. SQLite provides its own writer serialization. Return `BOX_BUSY` for conflicting operations rather than wait indefinitely. Unrelated boxes remain usable. Read-only status can report Busy without waiting for the operation. Revalidate state after taking locks. Repeated start/stop requests are idempotent.

Run long mutating operations as named transient systemd services (`agy-box-op-<operation-id>.service`; `KillMode=control-group`, bounded stop timeout, no automatic restart, fixed root-owned executable, no inherited GUI pipes/TTY). Do not use `--collect`; retain failed units until recovery records their outcome. A successful inactive unit can disappear normally; missing unit status alone does not establish success or termination. Once SQLite durably records the terminal outcome and verifies no worker/cgroup or labeled Docker worker remains, reset only the matching failed unit using `systemctl reset-failed <unit>`. If cleanup fails, report and retry on reconciliation; never reset unrelated units. [S35, S39] Use the host systemd already required by the baseline, not a new daemon. Register operation intent before launch; reconcile launch failure. The worker acquires shared upgrade lock and sorted box locks, then revalidates state before mutation. Lock descriptors are close-on-exec; subprocesses use `close_fds=True`. The GUI polls the operation ID. Cancel before commit by cooperative request, not uncoordinated SIGKILL. On worker death or timeout, verify its unit/cgroup is stopped and any operation-labeled Docker worker is stopped/removed before recovery or allowing a conflicting mutation. A lock becoming free is not proof that children or daemon-side operations ended. Recover using SQLite and on-disk state; if termination is uncertain, mark Recovery required. No resident application daemon. On startup reconcile only manager-owned labeled resources; do not delete unknown containers or interfaces. No Docker automatic restart policy. After crash recovery keep affected boxes stopped, including after verified rollback or committed cleanup; require explicit Start. Never automatically resume AGY.

| State | Trigger | Result |
|---|---|---|
| Absent | Create | Creating → Stopped / Error; journal created resources; remove only incomplete empty resources or retain for explicit Retry/Delete. |
| Stopped | Start | Starting → Running / Offline / Error |
| Running | VPN failure | Offline or Unknown on next observation; no fallback path |
| Offline | Reconnect | Starting → Running / Offline |
| Running / Offline | Stop | Stopping → Stopped / Error |
| Stopped | Transfer / rebuild | Busy → committed or Recovery required |
| Stopped / Error | Delete | Deleting → Absent / Recovery required; resume only journaled removal of manager-owned resources; retain backups. |
| Any | Runtime disappears | Reconcile → Stopped / Error; no silent recreation |
| Recovery required | Retry recovery | Restore old or committed state; keep affected boxes stopped until resolved |

For any transition not listed, reject without mutation and expose the reason. Terminal attachment is permitted only when the box is Running/Offline (offline attachment is explicit and must not enable network access), not Busy, Starting or Recovery required. Initial failed start never grants an unverified managed session automatically. A transfer cannot run until all its relevant boxes have stopped.

## 5. Mullvad relay selection and network isolation

### 5.1 Network contract

The owner has verified one registered Mullvad key can support multiple exits and counts as one device in their tested setup. Adopt one imported WireGuard configuration as the product baseline; do not introduce a per-box key pool. The owner's test establishes their observed provider behavior, not the exact kernel-interface topology proposed here. Test direct concurrent tunnels in separate Linux namespaces with distinct relay peers before release. Same-key concurrent connections to the **same WireGuard peer** can contend for its learned endpoint [S04, S23]; prohibit this by peer public key, not hostname or country. Stopped boxes may select the same relay; concurrent starts with the same peer key cannot both succeed. If the direct topology fails, record the cause and seek a design revision; do not silently add keys, proxies or fallback routes.

Every box selects an exact relay from the automatic catalog. The manager keeps the selected relay on restart and never substitutes another automatically. Public IP uniqueness is not guaranteed. One key and provider account are shared failure domains. No anonymity or unlinkability guarantee.

| ID | Requirement | Verification |
|---|---|---|
| NET-01 | Fetch Mullvad's public WireGuard relay catalog automatically on initial setup and when older than 24 hours; provide Refresh. Use verified HTTPS, 10 s timeout, max 5 MiB. Validate schema, unique hostname, active flag, endpoint, port policy and peer key. | Public feed capture and malformed fixtures. |
| NET-02 | Atomically cache last valid catalog with fetch time. Failure retains cache with Stale status; without cache require Retry. | Offline and malformed response tests. |
| NET-03 | Search relay by hostname, country, city; display active status and save exact hostname. Missing/inactive selections remain visible; do not initiate new connections to them. | Selection persistence and removed/inactive fixtures. |
| NET-04 | Import one existing Mullvad config once. Extract only valid client private key, tunnel address, DNS and required peer fields; reject executable directives or unsupported features. Store key root-only, never in box, logs, argv or general SQLite. No account-number storage or registration API. | Malformed config, hook and key-canary tests. |
| NET-05 | Create each box `--network none`; no veth/bridge, published ports, fallback interface or host proxy. Create host WireGuard interface, move into pinned box namespace; configure numeric endpoint, peer, address and routes. Set explicit MTU 1280 by default, configurable within validated range; do not assume it cures all underlay failures. | Real kernel tunnels; inspect links/routes, packet capture, reduced-MTU large payload test. |
| NET-06 | Install namespace default-deny input/output/forward rules before interface/default route activation. Drop IPv6 and invalid traffic; allow local IPv4 loopback. On tunnel ingress allow established/related return traffic (including related ICMP errors); deny unsolicited ingress. On tunnel egress allow configured tunnel DNS TCP/UDP 53 before private/provider-internal exclusions; deny other port 53 destinations, private/CGNAT/link-local/multicast/reserved ranges (including the tunnel subnet), and known directly assigned non-loopback host IPv4 addresses; allow remaining public IPv4 traffic only on WireGuard. No forwarding. | Root routing/firewall attempts, private/host/box and non-tunnel DNS tests; ICMP fragmentation-needed and reduced-path-MTU transfer. |
| NET-07 | Supply manager-owned read-only `/etc/resolv.conf` with validated tunnel DNS, independent of host/Docker defaults. Set namespace `net.ipv6.conf.all.disable_ipv6=1` and `net.ipv6.conf.default.disable_ipv6=1` on creation; verify after WireGuard move and explicitly disable on that interface if required. Firewall drops IPv6 independently. No host resolver or proxy. | DNS exception order, resolver immutability, no IPv6 address/route or leakage, restart/failure tests. |
| NET-08 | Verify interface identity, configured peer and recent handshake, and request `https://am.i.mullvad.net/json` from inside the box with bounded timeout; display selected relay, last observation and observed exit if returned. Distinguish unreachable check endpoint (Unknown) from confirmed VPN failure (Offline). Do not report verified relay from handshake alone. | Synthetic probe and owner live endpoint check. |
| NET-09 | Invalid key, failed relay, crash or deleted tunnel never provides a cleartext fallback. Host default routes remain unchanged. | Packet capture through startup, failure, recovery and daemon restart. |
| NET-10 | Relay changes apply to stopped boxes or require one stop/start confirmation; stop terminates flows. Reserve target peer under admission lock before starting; validate before marking connected. Failure leaves isolated; preserve prior selection for explicit retry or rollback. | Failure injection, stopped and running relay change tests. |
| NET-11 | Reserve the pair (imported device public key, relay peer public key) for Starting/Running/Offline boxes with active or pending tunnel. Reject a duplicate reservation; release only after teardown is verified. | Simultaneous same-peer starts: exactly one reservation; distinct-peer concurrent traffic. |

Implementation: use the public API rather than Mullvad's internal app feed; initial candidate `https://api.mullvad.net/public/relays/wireguard/v2/` [S24–S25]. The public endpoint was not directly retrievable during audit; freeze exact real response/schema, supported endpoint families and port handling in P0 before building the parser. Prefer the imported numeric port when valid for the selected peer; otherwise use a verified provider-supported port (51820 candidate, not assumed universal); reject unsupported ports. Capture real connection-check JSON, require the documented positive Mullvad exit indicator and an unambiguous normalized hostname match before displaying Verified; missing or different fields mean Unknown/Mismatch, not Verified. Do not invent hostname aliases. Use one adapter and a last-valid cache; do not auto-fallback to the internal API. A configured tunnel address can repeat in separate namespaces; this alone is not a collision. Do not build a dynamic denylist of other boxes’ shared tunnel addresses or public Mullvad exit IPs. Match directly assigned host addresses before public egress; refresh the host-address snapshot on start/reconnect and on detected host-address change. This does not identify unknown NAT public addresses or prohibit communication through public remote services.

Namespace setup: acquire box lock and admission reservation; verify Docker ID and inspect current PID; open `/proc/<pid>/ns/net`, confirm the process/container association and re-inspect the running container identity, hold the namespace FD until completion. Use a manager-owned named namespace bind mount from `/proc/<helper-pid>/fd/<fd>` to `/run/netns/agy-box-<unique-id>` (not an FD passed as a PID to `ip`); verify namespace inode. Install firewall, create uniquely named host interface, move it to that named namespace, configure key via protected file/stdin, enable interface and route, then probe. Use `ip`, `wg` and `nft` with fixed argv and numeric validated endpoint. No workload before readiness; on failure tear down only resources registered to that operation. Name interfaces within Linux's 15-character limit; allocate collision-free identifiers and verify ownership before cleanup. Record resource intent before creation; reconcile orphaned manager interfaces and namespace mounts on startup, never delete by prefix alone. Stop removes tunnel and namespace handles, and releases the reservation only after verification. Recreate the DNS file only while the box is stopped; a single-file bind mount tracks its inode. Do not overwrite Docker's mounted resolver by rename. Reject unsupported runtime combinations rather than weaken isolation.

The public catalog fetch and encrypted WireGuard UDP transport use the host's existing connectivity. An existing host VPN or kill switch may block or encapsulate the transport; do not modify host routes, MTU or firewall to work around it. Diagnose handshake failure separately from DNS, path-MTU and HTTPS probe failures; report observed host route to the endpoint and possible underlay restrictions without claiming a detected cause unless proven. They do not grant box processes a host-network interface. Provider probes are operational observations, not proof against malicious in-box root; the isolation proof uses host-side configuration and packet capture. Arbitrary public-service communication is outside the local isolation promise.

## 6. GitHub and AGY authentication

| ID | Requirement | Verification |
|---|---|---|
| AUTH-01 | Configure one dedicated GitHub credential and Git author identity in global settings. Use the first box's native `gh auth login --hostname github.com --git-protocol https --insecure-storage` with a reusable credential; prefer limited repository access and avoid rotating refresh-token credentials. Verify login once in that box. On explicit owner approval, capture only the native-generated `~/.config/gh/hosts.yml` from a stopped box, using the protected, fixed-path file-copy boundary. Store the approved file as a host-only secret; never import host SSH keys, keyring, browser profile or other box settings. | One authorized login; native-generated file fixture; credential not in logs, arguments or general state. |
| AUTH-02 | On creation or explicit distribution, install separate approved `hosts.yml` copies in private `~/.config/gh/` (0700 directory, 0600 file, owned by `agy`). Copy offline with box stopped; validate paths and atomically replace. Bake fixed HTTPS Git credential-helper configuration into `/etc/gitconfig`, with a reset then absolute packaged `gh auth git-credential` helper and an include of `/home/agy/.config/agy-box/git-identity.gitconfig`. Manager writes only this dedicated author-identity file; never edit user `~/.gitconfig`. | Offline provisioning; credential permissions; active-keyring two-box gh/Git live check; preserve custom Git settings. |
| AUTH-03 | On explicit global credential replacement, capture the newly approved native-generated file once and distribute locally to existing boxes, including stopped boxes. Use per-box locks and safe atomic replacement; stop affected running boxes after one combined confirmation, then restore prior runtime state where appropriate. Busy or failed destinations retain old credentials and show Pending credential copy with Retry; no VPN-dependent sync or repeated login. New boxes receive the latest approved generation. | Offline replacement, busy/failed destination, retry, preserved AGY and Git settings, new-box provisioning. |
| AUTH-04 | Owner signs in through native interactive AGY. Establish one private box-local D-Bus session and Secret Service provider per container boot, with persisted keyring data and automatic unlock using a unique manager-generated box secret (policy below). Initialize before managed terminal attachment, including explicit offline attachment; reconnect reuses healthy services. All managed terminal sessions receive the same bus address. Verify native login and keyring unlock after restart. Never mount host display, browser profile, D-Bus socket or credentials; never automate login. | Early live probe when owner available; two terminal sessions, stop/start, keyring persistence, host socket absence. |
| AUTH-05 | AGY authentication and settings persist privately per box, including keyring data and its paired unlock secret where used. Exclude all credential, keyring and configuration stores from conversation transfer, host exports and diagnostics. No automated account switch. | Credential canaries and stop/start/rebuild persistence. |

GitHub credential distribution is offline. The owner performs the native login once using a clean box profile and the CLI's documented plaintext-storage option [S13, S31]. Use the same packaged `gh` version in all boxes; check actual file location and compatibility in P0; verify copied file with active Secret Service, no existing gh keyring entry and no inherited GH_TOKEN before release. Only capture a credential file on explicit owner action from the chosen source; never automatically read modified credentials back from boxes. Do not synthesize or edit the undocumented YAML schema. Use a reusable token with suitable scopes and expiry; do not copy an automatically rotating refresh-token credential. If the installed `gh` version cannot use the native-generated file with the required permissions, fail setup with a specific error and investigate before release. Do not export the credential through Files, conversation transfers, logs, diagnostics or user-exportable generic backups. Protected private rebuild rollback may contain the existing box home credential; keep it root-only and never include it in diagnostic bundles. The host-only canonical copy is mode 0600 under a root-only directory. Credential copies are plaintext and readable to sufficiently privileged code in their own box; compromise can affect shared remote repositories. GitHub access can be concurrent, subject to provider permissions and limits. A credential replacement does not revoke existing tokens remotely; the owner revokes them in GitHub if needed. A native `gh auth logout` may revoke the shared OAuth token [S31]; use manager replacement/removal for shared credentials and do not assume logout affects only one box.

AGY authentication: upstream describes native secure keyrings and remote SSH authorization [S14, S26]. P0 must document a runnable early probe and test the exact installed release as soon as owner credentials are available; synthetic CI verifies bus, keyring and terminal lifecycle without Google credentials. Use a box-local runtime directory (0700) and fixed bus socket path. Serialize initialization under the box lock: verify existing service ownership and health, otherwise recreate only stale box-local runtime resources and start D-Bus and Secret Service under `agy`. Reuse healthy services on reconnect or new terminal attachment; never create competing keyrings. Pass the same address explicitly to managed `docker exec`/tmux sessions. No host keyring or manual OAuth token extraction.

Unlock policy: generate one independent random 256-bit unlock secret per box, encoded as nonempty printable text, and persist it mode 0600 under the existing host-only `secrets/` directory. The helper passes it only through private stdin to the native keyring initialization/unlock command as `agy`, never argv, environment, PTY, logs or a shared mount. Use the documented GNOME Keyring unlock mechanism (verify exact installed version in P0/P1) [S38]. Create/unlock a manager-initialized persistent default collection; prove that Secret Service uses that collection, and never replace an existing unknown or locked collection silently. Keep keyring and unlock secret paired across stop/start, rebuild and protected rollback; retain the secret while any recoverable backup depends on it, then remove it on explicit final purge. If missing or rejected, preserve the keyring, report the failure and offer shell-only recovery, never silently reset credentials. No owner passphrase required for normal restarts. The host stores the unlock secret on the same machine; this is not protection against host root or whole-disk theft. A box can access its own unlocked credentials. Never copy the unlock secret or keyring to another box. Use a supported native manual-code flow if available. The documented SSH flow does not establish that synthetic `SSH_*` markers work or are supported. Do not add SSH infrastructure or callback forwarding speculatively; if the actual native flow requires a different solution, document evidence and revise AUTH-04 before implementing it. Do not make unrelated CI phases depend on live credentials; login/persistence is a mandatory release gate. If login or local service initialization fails, retain the generic shell with an actionable error; do not claim AGY authentication is ready. Shell-only recovery does not enable network access for an isolated box.

## 7. Terminal and desktop interface

The terminal is the main view; the sidebar lists boxes. A box has three views: Terminal, Files, Conversations. Global Settings contains GitHub, Mullvad setup and defaults. One compact status line reports runtime state and relay. No welcome wizard after successful setup.

```text
+ New box        agy-box                           Settings
----------------------------------------------------------
Box A  Running   Terminal | Files | Conversations
Box B  Offline   Relay: <hostname>      [Reconnect]
Box C  Stopped   AGY | Shell | +
                ┌───────────────────────────────────────┐
                │ native interactive terminal           │
                └───────────────────────────────────────┘
                Copy to…    Start/Stop    ⋯
```

| ID | Requirement | Verification |
|---|---|---|
| UI-01 | GTK/VTE provides a real terminal with input, resize, ANSI rendering, scrollback, copy/paste and keyboard navigation. Spawn a restricted helper terminal command through a PTY, not a text-view imitation. | Interactive TUI test, resize, Ctrl-C, Unicode, paste. |
| UI-02 | The helper attaches to a named tmux session inside the selected box via Docker exec. Closing a view detaches; closing the manager does not stop tmux or the box. | Disconnect/reconnect; long-running process survives. |
| UI-03 | Each box supports an interactive AGY tab (native command launched by owner action) and ordinary shell tabs; additional shell tabs on demand. Switching boxes never terminates sessions. | Two boxes and multiple tabs retain correct I/O. |
| UI-04 | Starting a terminal selects the requested box and workspace; the helper verifies runtime identity immediately before exec. Never interpret terminal text as a manager command. | Stale UI selection, deleted box, invalid workspace tests. |
| UI-05 | Treat terminal output as untrusted. Disable VTE hyperlinks (`set_allow_hyperlink(False)`), attach no external URI handlers, set tmux `set-clipboard off`; no unsolicited clipboard writes or external application launches. Host clipboard paste only on owner action. | Inject OSC 8/52 payloads; clipboard unchanged; no URI launch; manual copy/paste works. |
| UI-06 | Files view uses two compact selectable box panes with directory navigation, hidden files and multi-selection; one Copy action and host Import/Export file picker. Limit to `/workspace`; no arbitrary host root browsing. Listing running boxes uses in-box unprivileged read-only listing; offline listing is no-follow and confined. Keep basic rename and delete for stopped boxes; rename rejects existing targets, delete moves the selected item into recoverable backup after one confirmation. Transfer history lists retained deletion/replacement backups with original path, Restore and Purge; restore uses the same stopped-box transaction and conflict rules. Running boxes require one stop confirmation before mutations. No editing/preview subsystem. | Keyboard/mouse copy, rename/delete recovery, wrong-box/stale selection, traversal and hidden-file tests. |
| UI-07 | Conversations view lists discoverable IDs, titles if available, workspace association if known and export/import availability. Select multiple conversations and destinations. Separate Copy AGY MD, Export MD and Copy native conversation (enabled by default). No implicit repository copy or automatic prompting. | Selection, scope, missing metadata and multi-destination tests. |
| UI-08 | Run all blocking calls outside GTK main loop. Show affected box, progress, Cancel when safe, and failure plus next action. Ignore late results after selection/request changes. Detached worker survives GUI close; reopen restores progress. | Delayed/reordered responses; close/reopen during transfer. |
| UI-09 | Provide accessible names, visible focus, keyboard navigation and textual state labels; system theme/native dialogs. One confirmation per destructive action or session interruption; combine confirmations when possible. | Automated widget/keyboard smoke; manual 200% scaling and contrast check. |

The root helper's PTY entry point accepts only a box ID, known session identifier and validated workspace; pass fixed allowlisted `TERM=xterm-256color`, `COLORTERM=truecolor`, and `LANG=C.UTF-8` to the in-box process (verify terminfo and locale). Do not preserve arbitrary host environment. It can run a shell **inside** that box, never on the host. Do not multiplex credentials or management commands into terminal input. On box stop or reboot, live processes terminate; native AGY state, not tmux, provides conversation continuity.

## 8. Transfer contract

A transfer copies data and never removes the source. Every box can be source or destination. A multi-destination operation creates one source snapshot, then commits independently to each destination. No direct box-to-box connection or shared transfer mount in running boxes.

| Operation | Included | Excluded |
|---|---|---|
| Copy files | Selected workspace files/directories | Other files, home, AGY state |
| Copy repository | Entire repository, including `.git`, local refs/index/stashes, staged/unstaged, untracked/ignored files | Other repositories, home, installed system packages |
| Copy workspace | Entire `/workspace` contents | Home, AGY state, system packages |
| Copy AGY MD / Export MD | Selected conversation's available transcript and artifacts as Markdown | Repository, credentials, native execution state |
| Copy native conversation | Selected `<conversation-id>.db` and `brain/<conversation-id>/`; matching recovery sidecars as temporary inputs | Repository, unrelated conversations, credentials |

Copying storage and copying conversations are independent. The transfer dialog may allow selecting both scopes as a convenience but must show separate results; repository copy does not copy AGY state, and context copy does not overwrite repository files. The same internal paths (`/workspace/<repo>`, `/home/agy`) simplify authorized native resume. No system package migration; project-local dependencies inside the selected tree are copied.

### 8.1 Rules

| ID | Requirement | Verification |
|---|---|---|
| TR-01 | Validate source/destination, path boundaries, scope, compatibility where applicable, disk capacity and collisions before mutation. Reject same source/destination path and overlapping selected roots; normalize selections. | Invalid selection leaves state unchanged. |
| TR-02 | Stop affected running boxes before consistent snapshots and replacement; combine conflict and active-session confirmation when possible. If stopping fails, abort. Record prior running state. Restore previously running boxes after a verified normal commit or clean in-band rollback, unless the owner opted to leave them stopped. After crash/uncertain termination and recovery, keep affected boxes stopped until explicit Start; never restart native AGY processes automatically. | Concurrent writers, stop failure and GUI close. |
| TR-03 | Use rsync or equivalent established local copy tool on quiescent roots. Preserve regular file bytes, directory structure, executable/safe mode bits, mtimes and relative symlinks that resolve within selected scope. Never follow symlinks during copy. Normalize ownership to destination `agy` UID/GID; strip setuid/setgid, capabilities, ACLs and source xattrs. Apply and verify destination-specific SELinux contexts on staged/installed roots before restart, and on restore/rebuild; refuse mismatches. Do not transplant source security xattrs or labels. Reject absolute/out-of-scope symlinks, specials and nested mounts; hardlinks may become independent files. | Git status and binary fidelity; executable, root-owned, symlink, hardlink and special-file fixtures. |
| TR-04 | Detect and reject external Git worktrees, `.git` pointers/alternates, external submodule metadata or objects and unsupported layouts. Do not execute repo hooks, filters, config commands or Git as host root. | Worktree, alternates and malicious Git config fixtures. |
| TR-05 | Indicate that repositories/transcripts can contain credentials or proprietary content. Do not promise complete detection. Never include credential stores outside selected workspace/context. No automatic commits or uploads. | Canary secrets outside scope unchanged; diagnostic absence. |
| TR-06 | Make a source snapshot in manager-owned staging, compute deterministic content+safe-metadata fingerprint, and verify destination stage before commit. For native conversation, validate the required pair and database consistency; record CLI versions when available. | Stage corruption and duplicate verification. |
| TR-07 | Absent target: import. Identical target: skip. Different target: Replace with backup or Cancel; no automatic ancestry inference or merge. Store source/destination and snapshot fingerprint, scope, outcome. | A→B→C→A and divergent/identical target tests. |
| TR-08 | Keep previous target as rollback backup before releasing destination; unrelated paths and credential files unchanged. | Compare unrelated content before/after; restore backup. |
| TR-09 | One durable destination transaction per target group. Report partial success per destination; retry failed destinations only from retained verified source snapshot. | B succeeds, C fails; retry C leaves B unchanged. |
| TR-10 | Cancel before commit preserves destination; during commit defer cancellation until commit/rollback. Durable commit survives restart/resume failure. | Inject process kill at each durable boundary. |

For box-to-box offline copy, registered roots have root-owned, non-box-writable parents; refuse intermediate symlinks and mount crossings before invoking rsync. Use explicit local operands after `--`, no shell, no remote rsync syntax, no `--copy-links`, no device/special preservation and no ownership/privileged metadata from the source. Use a manager-owned stage inaccessible to all boxes. Root never executes box data. Pre-scan under stopped-box lock, not a live recursive root traversal. Validate stage again before commit. Preserve a symlink only when it cannot resolve outside the selected root; unsupported layouts fail with the offending relative path. Fingerprint includes normalized safe metadata, not source ownership or stripped metadata.

Host import/export uses the same validation and transaction engine but must not grant root file access to arbitrary owner paths. GUI-side file I/O or a worker explicitly dropped to the owner UID performs host-side reads/writes. Exchange only operation-specific data through protected staging/streaming; do not accept user-supplied archive paths for root extraction. Any archive decoding must run unprivileged, reject traversal/special entries, and have bounded resource usage. For AGY parsing or untrusted archive decoding, use a short-lived no-network container based on the existing image, with read-only root filesystem, non-root UID, no capabilities, no-new-privileges, no credentials, only operation-specific input, private writable scratch/output mounts, and bounded memory/PIDs/time. Mount sealed source snapshot read-only; copy SQLite database and matching sidecars into writable scratch before opening. Label worker by operation UUID and verify cleanup before recovery. Never mount owner home or manager secrets into this worker. Stage is sealed against modification before privileged commit. Export to owner-chosen target with owner permissions, no unsafe metadata; never overwrite host files without explicit confirmation. Test an inaccessible host path and symlink escape. Implementation may use local rsync and a constrained staging handoff; do not build a general archive protocol or privileged host file browser.

Expected round-trip: A has repo R1; A→B copies R1; B edits to R2; B→C copies R2; C edits to R3; C→A shows Replace with backup; confirmation leaves A=R3, backup=R1, B=R2, C=R3. Cancel leaves A=R1. Repeat applies equally to Markdown exports, and native conversation transfers.

### 8.2 Commit and recovery

SQLite `operations` is the only durable journal (use `synchronous=FULL`; back up via SQLite API). Each operation records immutable source snapshot ID, affected roots/target paths, old and staged identities/fingerprints, prior box state and per-target progress. All managed box-to-box staging, scratch and backup paths live under manager-only `/var/lib/agy-box/transfers/<operation-id>/` or `/var/lib/agy-box/backups/`, never inside box mounts. Require same filesystem/rename domain as target (check `st_dev` and probe actual cross-directory rename on the chosen layout before mutation; same device alone is insufficient for subvolumes/mount boundaries). Reject unsupported layouts. Host import/export uses owner-UID stage/backup on the host destination filesystem, with separate recovery if the owner changes paths outside the manager. Boxes must be stopped; restart must bind the newly installed inode, never a stale mount.

Before installing a target, resolve its parent from the registered root using descriptor-relative directory opens with `O_DIRECTORY|O_NOFOLLOW`; reject non-directory components, symlinks and mount crossings. Only after entering the durable Committing phase, under stopped-box lock, record any originally absent parent components in the operation journal before creating them, then create only those components with destination ownership and safe directory mode; fsync each changed parent. Do not create missing parents for removal-only targets. For rollback, remove operation-created empty parents deepest first after target rollback; verify confined path, expected identity if recorded, and original absence. If a crash occurred between mkdir and identity recording, accept only the journaled formerly absent directory with expected ownership/type and no unexpected entries; otherwise preserve it and mark Recovery required. Never recursively delete an unexpected parent. Test fresh destination paths and interruption between parent creation and target rename.

Use ordinary `os.rename()` for box targets, not `renameat2` or a custom syscall binding. A stopped, locked box cannot observe the temporary absence of a target. For each target, record expected old and staged inode identities, target/stage/backup paths and intent durably. If target exists, rename target to an initially absent backup; fsync both parent directories. Rename stage to target; fsync both parents. If target was absent, skip the first rename. Never overwrite an unexpected path. Revalidate path confinement and identities at each step. Fsync all staged regular files and relevant directories before commit; retain old data until global destination commit is durable. A group of targets (including absent targets and removal-only entries) is committed only after every mutation is verified; a removal-only entry moves old target to backup without installing a stage. On failure before durable destination commit, roll back all affected targets in reverse order. Use the same journal for backup restore and deletion. No filesystem swap primitive is required.

For a target with old identity O and new identity N, valid states before durable destination commit are listed below. A dash means absent. The helper verifies identities, not merely existence. For rollback after installation, move N back to its stage path and fsync before restoring O. Reapply these rules after any interruption during recovery. Removal-only entries use the old-to-backup step only. An originally absent target uses the new-only states.

| Target | Stage | Backup | Recovery without durable commit |
|---|---|---|---|
| O | N | — | No mutation; retain O. |
| — | N | O | Restore O to target. |
| N | — | O | Move N back to stage, then restore O. |
| — | N | — | Originally absent: no mutation. |
| N | — | — | Originally absent: move N back to stage. |
| — | — | O | Removal-only: restore O. |
| O | — | — | Removal-only: no mutation. |

| Durable phase | Recovery rule |
|---|---|
| Preparing / Prepared | Originals untouched; discard or retry stage only after confirming worker termination. |
| Committing (no durable commit) | Apply identity table to all targets in reverse order; then remove journaled operation-created empty parents as defined above; fsync every recovery rename. |
| Committed | Retain verified new targets and old backups; finish cleanup without rollback; keep boxes stopped after crash recovery. |
| Recovery required | Unexpected identity, missing data or failed rollback: preserve available copies, block affected box start, report diagnostic ID and Retry recovery. |

Recovery is idempotent. Journal state alone cannot establish whether a rename occurred. Never overwrite an unexpected target or delete the only copy. Retain one prior replacement per target by default plus all unresolved recovery data; purge only after verified commit and no journal reference. Preflight space includes incremental allocations for snapshot, stage, writable SQLite scratch and consolidated output, retained backups and reserve; account for existing allocations via actual free space rather than charging them twice; actual ENOSPC still triggers recovery. Detached worker owns locks until durable state is reconciled.

## 9. AGY conversation compatibility

The manager supports two required, independently available features: local Markdown context export and native conversation transfer. They are not the same operation. A copied Markdown document seeds a new conversation through the owner's native AGY interaction; it cannot preserve native execution state or the original conversation ID in the new session. No quota integration exists.

### 9.1 Evidence and storage paths

Google documents `agy --conversation <id>` for explicit-ID startup and interactive `/resume`. It describes backend verification specifically in the `-c`/`--continue` cache workflow [S15]. The owner reports a successful native resume after copying only `conversations/<conversation-id>.db` and `brain/<conversation-id>/` between environments. This is accepted as feasibility evidence for the two-path method, not proof for every CLI release, account or environment. The owner tested under `/home/vasquez`; agy-box uses the same `/home/agy` path in every box. Verify actual paths and transcript layout on the installed CLI:

```text
/home/agy/.gemini/antigravity-cli/
  brain/<conversation-id>/
    *.md
    .system_generated/logs/transcript.jsonl
    .system_generated/logs/transcript_full.jsonl
  conversations/<conversation-id>.db
  conversation_summaries.db
  cache/last_conversations.json
```

The database and brain directory are the owner-tested native transfer scope. SQLite recovery sidecars, when present, are temporary snapshot inputs; they are not independently imported. The global summaries database and continuation cache are shown only as observed context; do not copy or modify them. The layout is not a vendor-stable contract. The manager must not invent table names or assume a complete transcript exists. Markdown export reads only selected conversation files. Native import must never copy credentials or unrelated account/project data, call private service APIs or rewrite identity.

### 9.2 Required Markdown handoff

| ID | Requirement | Verification |
|---|---|---|
| MD-01 | Discover conversation IDs from verified local layout using directory/file names and safe metadata. Display title/workspace only if available; allow selection by ID. No backend enumeration, auto-prompting or DB parsing needed for baseline discovery. | Multiple IDs, missing title, malformed name, unknown layout. |
| MD-02 | Export one `.md` per selected conversation. Include original ID, source AGY version if known, workspace path if known, export UTC time, completeness status, chronological readable transcript and selected brain Markdown artifacts. Prefer verified `transcript_full.jsonl`; fallback to `transcript.jsonl` with visible limitation. Preserve available event content/order without summarizing away details; include raw event record for unknown types. | Synthetic full/partial JSONL with user, assistant, tools and unknown events; content/order assertions. |
| MD-03 | Treat transcript/artifacts as data, not instructions. Preserve multiline/code content with safe fencing; do not execute links/hooks, fetch embedded URLs, follow symlinks or read beyond selected conversation directory. Read untrusted content in a bounded unprivileged worker, not host root. Missing/corrupt/oversized input produces explicit partial result or failure; never claim complete history unless evidence supports it. | Malformed JSON, invalid UTF-8, nested fences, malicious links, symlink and oversized fixtures. |
| MD-04 | Copy AGY MD sends the same export snapshot to one or more chosen boxes at `/home/agy/.agy-box/handoffs/<conversation-id>.md`; Export MD saves through owner file picker. Import MD copies a selected Markdown file into the same private handoff directory with a safe generated name. Never write into native AGY state. | A→B→C→A, destination credential canaries, existing context conflict and host export. |
| MD-05 | The Conversations view exposes path and Open terminal / Copy path. Owner starts a new native AGY conversation and explicitly references the Markdown file. No automatic prompt submission, summarization service, artificial ID reuse or fake native resume. | Check actual file accessible in destination; no automatic AGY invocation. |
| MD-06 | Repository/workspace and Markdown copies are independently selectable, using the common transfer/recovery rules. Do not copy other conversation files, credentials or unrelated artifacts. | Copy only MD leaves workspace/native DB unchanged; copy only repo leaves handoffs unchanged. |

Export format: UTF-8 Markdown with a metadata header, completeness/omission list, readable event headings and event text, then relative-path-labelled artifact sections. Use dynamically sized code fences for raw content. Preserve source records losslessly for supported text input (raw fenced JSONL when necessary); no model calls. If transcripts overlap, include the preferred full transcript once, not duplicate both. Include all selected conversation-local Markdown artifacts; identify binary/external references and missing files rather than imply embedded media is included. Bound export resource use (default 256 MiB total input; owner can explicitly raise limit); do not silently truncate. For partial exports require visible `Partial` status and reason. Raw conversation content may contain secrets; keep local and never include in diagnostics or CI. A Markdown file is a handoff, not a guarantee of model context-window fit; the owner can read it in chunks in native AGY. An imported Markdown file is not necessarily trustworthy; review before referencing it in an agent.

### 9.3 Required native conversation transfer

Implement the owner-tested two-path copy directly using the common transfer engine. No AGY schema merger, global summary-index update, or version-specific SQL adapter. Preserve the conversation ID. Source and destination use the same internal home and workspace paths. The owner chooses the destination workspace for Resume; missing or mismatched workspace paths require an explicit selection or separate repository copy, never an implicit overwrite. Do not automate AGY inference, account changes or prompts; native interactive Resume is a separate owner action.

| ID | Requirement | Verification |
|---|---|---|
| AGY-01 | Expose native copy by default. Record observed CLI versions if available; warn on a known source/destination version mismatch. Do not require an exact-version allowlist to copy a valid pair. | Supported pair visible; version mismatch and missing version handled without false claims. |
| AGY-02 | Capture selected `conversations/<conversation-id>.db` and `brain/<conversation-id>/` plus any existing same-ID `-wal`, `-shm`, `-journal` siblings into the sealed source snapshot. Sidecars are recovery inputs only. Both primary paths must exist; reject missing/invalid primary paths or out-of-scope entries before mutation. Never capture unrelated conversations. | Two-path fixture, sidecar capture after forced stop, missing pair, path attacks and unrelated-state canaries. |
| AGY-03 | Stop source and destination writers. In the confined worker, copy the database and captured sidecars together into private writable scratch. Open normally, allowing SQLite recovery; never use `immutable=1` for a potentially journaled database. Use SQLite Backup API to produce one standalone database, set output journal mode DELETE, close connections and verify `integrity_check`, absence of required sidecars and recovered committed data in tests. Never modify source. Abort on recovery/integrity failure, unsupported journal dependencies or missing required inputs. Use the same backup path for clean databases to avoid separate detection logic; a clean copy optimization is not required. | WAL committed transactions after unclean exit with missing shm, hot rollback journal, clean DB, corrupt input, source bytes unchanged, standalone output. |
| AGY-04 | Stage consolidated database and brain directory as one destination transaction (TR-09). Treat existing same-ID `-wal`, `-shm` and `-journal` as removal-only targets: move them into rollback backup before installing the replacement; restore all original files if commit fails. Verify no stale sidecars remain before start. Never modify global summaries, cache, unrelated conversations or credentials. | Crash between commits; stale destination WAL/journal, rollback restores original sidecars; unrelated data unchanged. |
| AGY-05 | Treat the database as opaque execution state. Perform only generic SQLite consistency/integrity checks in the confined worker; no table-specific reads/writes, SQL merge, index rebuild, or schema migration. If a later AGY release needs additional files, record evidence and obtain a specification correction before expanding scope. | Synthetic DB with arbitrary tables and malicious schema; no dependent metadata changes. |
| AGY-06 | Preserve the ID, logical database state, brain file contents and matching workspace paths. Use observed metadata when available; otherwise allow owner to select an existing workspace. Reject invalid path references for manager operations; never rewrite conversation/account identity. | Valid/invalid workspace choice and ID preservation. |
| AGY-07 | After verified commit, offer Resume in destination using native `agy --conversation <id>` in the selected workspace. For multiple copied conversations or destinations, the owner selects which to resume. Never submit prompts or automatically change accounts. | Correct cwd/ID and native interactive resume proof. |
| AGY-08 | Report copy and resume separately. A successful file copy is not proof of native resume. If launch fails or original history cannot be confirmed, retain committed data and backup, report Resume unverified or failed, and offer Copy AGY MD. | Failed launch, unexpected fresh session, rollback and Markdown fallback. |
| AGY-09 | Keep Copy AGY MD independent of native import/resume success. Neither conversation operation implies repository transfer. | Native-only, Markdown-only, combined selection and failed-resume tests. |

Acceptance: the owner already verified the two-path method. CI must exercise both target paths, database consistency, scope, conflicts and recovery with synthetic fixtures. Before release, verify the manager's native copy and interactive resume on an authorized real installation; exercise transfer back to the original box and compare unrelated conversations and destination credentials. Record actual CLI versions and results. Defer live-only tests while unrelated coding proceeds, but do not remove native transfer from the baseline or claim live proof for the manager before testing. Section 10 usage requirements remain removed.

## 10. Reserved (removed subsystem)

No AGY usage UI, cache, parser, polling or refresh action. Section numbering remains stable for audit traceability.

## 11. State, diagnostics and recovery

The manager database owns box configuration, operation records, relay reservations, credential generations and observed compatibility information. Docker owns observed runtime state. The filesystem owns persisted workspace and AGY data. The UI owns only selection, pending request IDs and view state. The manager reconciles rather than duplicates authoritative runtime state.

Minimal tables: `boxes`, `operations`, `settings`, `schema_version`. Keep the journal payload versioned and validated; within v1 retain a backward-compatible reader for the prior released format (additive fields where practical). Recover old-format pending operations before migration. Reject an unknown journal version without changing data. No ORM. Do not store secrets in the general database. SQLite writes use short transactions, `synchronous=FULL` and bounded busy timeout; per-box locks protect external mutations. The helper owns recovery and checks journal state before every mutation. Use request IDs and selection generations to ignore stale results; never use wall-clock timestamps as a concurrency lock.

| ID | Requirement | Verification |
|---|---|---|
| OBS-01 | Every manager operation emits structured JSONL events: UTC timestamp, operation ID, box ID when applicable, component, event, outcome, stable error code, elapsed time and safe diagnostic fields. | Correlate create/start/transfer/recovery events. |
| OBS-02 | Log subprocess exit status and allowlisted safe diagnostics; raw stderr is not persisted for credential, AGY or arbitrary box commands. Do not log secret values, private keys, tokens, auth URLs, raw terminal streams, prompts, transcripts or repository contents. Treat output as potentially sensitive even if redacted. | Inject known secret canaries; verify absence from logs and bundles. |
| OBS-03 | Rotate logs (default 5 × 10 MiB); preserve journal and recovery evidence independently. If logging fails, show warning; if journaling fails before mutation, abort. | Disk-full and permissions failures. |
| OBS-04 | Provide a Diagnostics action and CLI doctor command. Report installed versions, runtime labels/state, mount boundaries, limits, route/interface summary, relay selection, schema compatibility, pending operations and sanitized recent events. Export one local support archive with a preview; no automatic upload. | Generate bundle without secrets; inspect failure report. |
| OBS-05 | Errors use stable codes and short messages: observed failure, next action, and expandable details/operation ID. Never invent a cause. | Exercise common failure paths in GUI and CLI. |

Example messages: `VPN_UNAVAILABLE: Relay connection failed. Retry or select another relay.` `TRANSFER_CONFLICT: Destination contains different files. Replace with backup or cancel.` `AGY_STATE_INVALID: Conversation database or brain directory is missing or inconsistent. Check the source or use Copy AGY MD.`

Default control-plane subprocess timeout 30 s; provider/catalog request 10 s; Docker stop grace 30 s with bounded fallback. Image builds and file copies use progress-based inactivity detection rather than a fixed total-duration limit. Timeout is not proof that an external mutation failed; reconcile observed state before retrying. Terminal sessions have no request timeout. These defaults are proposed runtime behavior, not development-process constraints.

## 12. Development and verification

All code, tests, plans, fixes and sanitized CI evidence live in the public GitHub repository. The owner explicitly approved public visibility on 2026-12-01 to conserve CI credits and accepts public source, history, CI logs and artifact exposure. Treat repository content, issues, logs and artifacts as public; publish only synthetic fixtures and sanitized evidence. Never put personal GitHub, Google or Mullvad credentials, actual transcripts, private workspace data, owner-identifying diagnostics or other live secrets into the repository, Actions secrets or hosted CI fixtures. Use synthetic accounts, keys, transcripts and repositories. Service limits still apply [S20]; use standard hosted runners and bounded, relevant CI. The visibility amendment changes no runtime security, release or live acceptance gate.

### Minimal repository layout (after specification approval)

```text
SPEC.md                       # approved normative contract
AGENTS.md                     # short implementation rules
PLAN.md                       # ordered, independently verifiable phases
todo.md                       # current phase / actionable progress
memory.md                     # non-authoritative project gotchas
learned.md                    # lessons for future projects
ci-guidelines.md              # scoped CI design rules
README.md                     # install, usage, diagnostics
agybox/
  cli.py                      # public CLI and desktop entry
  helper.py                   # privileged dispatch / authorization
  runtime.py                  # Docker lifecycle and resource limits
  network.py                  # relay catalog and WireGuard
  credentials.py              # GitHub provisioning
  storage.py                  # path confinement and data operations
  transfer.py                 # journal, staging, rollback
  antigravity.py              # local Markdown export; native two-path copy
  state.py                    # manager SQLite state
  gui.py                      # GTK views and terminal attachment
Dockerfile
install.sh
tests/
.github/workflows/
```

Split `gui.py` only when the views justify separate modules. Keep the helper's privileged surface small; share typed data structures and pure validation code, not arbitrary execution callbacks. Prefer standard library subprocess, pathlib for non-adversarial paths, sqlite3, dataclasses, logging and unittest/pytest. Security-sensitive path traversal follows SEC-05 and TR-03; no root traversal of live box-controlled trees. Avoid custom recursive copy/terminal engines.

### Agentic development rules

Follow the supplied Agentic Development Principles: push incremental commits to GitHub, maintain `todo.md` continuously, capture only useful project context in `memory.md`, and keep transferable lessons in `learned.md`. Consult `ci-guidelines.md` when changing CI. The approved `SPEC.md` supersedes informal notes. Do not modify normative requirements to make a failing implementation pass. Update the plan and tests after an approved requirement change. The next agent reads GitHub's current branch and todo before editing; no reliance on previous chat memory.

Use small, ordered phases. Independent agents own non-overlapping modules/tests on separate branches when parallelism is useful. Integrate against the latest main branch; resolve conflicts explicitly. A phase completes when its declared CI checks pass and outstanding live-only evidence is recorded. No artificial approval gates for routine changes. A specification change affecting isolation or data loss requires owner approval. Do not block unrelated coding phases on an explicitly deferred live test; never represent a deferred test as passed.

### Proposed phase sequence (refine after audit)

| Phase | Deliverable | Required evidence |
|---|---|---|
| P0 | Repository skeleton, CI guidelines, runner probes, relay fixture, compatibility plan and early AGY login probe instructions | CI capability results including transient units; host platform confirmation (G1) before P1; synthetic bus/keyring/PTY probes; early owner login test if available or explicit deferred live gate |
| P1 | Helper authorization, state, lifecycle and image | G1 resolved; real Docker creation/stop/restart, sudo/apt capability tests, private keyring initialization and restart, lifecycle recovery; unmanaged resource rejection |
| P2 | Relay catalog and network namespace lifecycle | Synthetic WireGuard peer, packet capture, reduced-MTU and leak tests |
| P3 | Persistent storage, safe traversal and GitHub provisioning | Path attack and credential-canary tests |
| P4 | File and repository snapshots | Content/Git fidelity, boundary and disk-failure tests |
| P5 | Transaction commit, rollback and recovery | Crash injection at each durable boundary including missing parent creation; failed transient unit cleanup |
| P6 | GTK window and terminal attachment | Headless GTK/VTE tests and real PTY smoke tests |
| P7 | File UI, conflict and transfer history | GUI action and failure-state tests |
| P8 | Markdown context export/copy/import and conversation UI | Full/partial transcript fixtures, independent scopes and transfer round-trip |
| P9 | Native conversation copy and Resume | Synthetic two-path transactions, WAL/hot-journal recovery, stale destination sidecars and rollback; authorized live resume acceptance deferred if necessary |
| P10 | Installer, upgrades and diagnostics | Runner installer smoke, reinstall, GUI lifetime lock and launch race, active-worker upgrade rejection, prior journal recovery, transactional migration and secret-free bundle |
| P11 | Full regression and owner acceptance | Hosted CI plus owner live smoke test; release evidence |

### GitHub Actions strategy

Use a standard Ubuntu VM runner, not `ubuntu-slim`, for portable Docker and network namespace integration and the Ubuntu image. Pin the runner OS to `ubuntu-24.04` and third-party actions to full commit SHAs [S20–S21]. Probe feasibility of a disposable Fedora 43 VM for system Python, package, enforcing SELinux and Btrfs verification. If unavailable, record the missing evidence and require authorized owner-local verification; an Ubuntu runner or Fedora userspace container cannot prove Fedora MAC or storage behavior. Report exact-commit results separately; never claim host-specific requirements passed without real tests. The CI workflow uses read-only repository permissions unless a specific release job needs write. Never execute untrusted PR content with elevated GitHub permissions. No persistent self-hosted runner on the owner's normal computer.

| Test lane | When | What it proves |
|---|---|---|
| Static and unit | Every relevant push/PR | Formatting, lint, type checks on core boundaries; deterministic state, parsing, validation |
| Docker integration | Runtime/helper/storage/network changes | Actual container lifecycle, mount isolation, cgroups, synthetic WireGuard setup |
| Transfer integration | Storage/transfer/context changes | Real files, transcript fixtures and SQLite fixtures; crash recovery and fidelity |
| GUI smoke | GUI/helper/terminal changes | GTK under Xvfb, PTY I/O, selection consistency, responsive actions |
| Installer smoke | Installer/runtime/dependency changes | Build release archive, execute installer on compatible runner with existing Docker, repeat installation and exercise upgrade; clean supported desktop before release. |
| Full regression | Integration to main at major milestones and release candidate; manual dispatch | All applicable automated lanes, no unrelated-test exclusion |

Keep one main workflow with scoped jobs and a small release build workflow. P0 probes real `ip netns`, WireGuard, nftables, Docker cgroups, VTE/Xvfb, cross-directory rename, and systemd transient service launch/inspection/stop of a synthetic child process group, failed-unit retention/reset and successful unit disappearance; do not assume runner support. Standard hosted Linux runner capacity depends on repository visibility and runner class [S20]; probe actual resources rather than relying on private-runner allocations. Use small fixtures, BuildKit layer caching for image builds where supported (invalidate on dependency/base-image changes), clean only test-owned resources, and do not run every heavy lane for unrelated changes. Never represent runner installation as a clean desktop or a daemon restart as a real reboot. Ensure path filters include shared dependencies and do not leave required checks missing or falsely green. A skipped job is not evidence of a passed test. Record the commit SHA, test names, result, environment and sanitized logs/artifacts on failures. Bound artifact size and retention (default 14 days for CI diagnostic artifacts). Run actual Linux namespaces and a synthetic WireGuard server in hosted CI; do not mock the kill switch. If runner capabilities prevent required tests, record the limitation and use an isolated disposable test VM before release. Do not substitute a fake network test for required proof.

### Release acceptance gates

| Gate | Required evidence |
|---|---|
| Isolation | Container-root attempts cannot reach host files, other boxes, runtime control or direct WAN; packet capture across failure transitions. |
| Persistence | Stop/start and upgrade preserve expected files, credentials and packages; rebuild behavior matches BOX-06. |
| Transfer | A→B→C→A, multi-destination partial failure, duplicates, conflicting targets, full supported Git metadata, malicious paths and interrupted commit recovery. |
| GUI | Native interactive AGY/shell view where authorized; file copy and conflict resolution via keyboard and mouse; no UI freeze or wrong-box operations. |
| Installer | Clean supported host installs, first-run setup works, reinstallation is idempotent, diagnostics export is actionable. |
| Mullvad | Owner live selected-relay validation, failure isolation, distinct-peer concurrent shared-key behavior. |
| AGY | Authorized native login; Markdown handoff works with actual observed storage; native two-path copy and interactive resume verified on the supported live environment. |

Owner live acceptance should be a single documented smoke scenario: install release, configure VPN/GitHub, create two boxes, sign in natively, work in a test repository, copy/restore it, copy a real selected conversation to Markdown and open it in the other box; test native conversation copy and resume, including a transfer back, disconnect VPN, reopen application, and export diagnostics if a step fails. CI proves the underlying invariants; it cannot prove the owner's actual provider authorization, desktop behavior or live credentials. Release only features whose gates pass, and label disabled integrations accurately.

## 13. Open decisions and feasibility gates

| ID | Uncertainty / decision | Resolution required |
|---|---|---|
| G1 | Resolved: owner confirmed Fedora 43 KDE, x86-64, enforcing SELinux and `/var/lib/agy-box`; current ancestor `/var/lib` is Btrfs. Owner explicitly approved the Fedora amendment. | [Evidence and approval](docs/host-baseline.md). Final path, actual rename domain, Docker compatibility, package installation and desktop/MAC tests are not yet verified; they remain mandatory implementation/release checks, not G1 blockers. |
| G2 | One key/multiple exits owner-tested; direct concurrent kernel tunnels not yet tested by this project. | Synthetic distinct-peer and same-peer tests in CI; live distinct selected relays on owner host. If topology fails, revisit with owner; no multi-key pool by default. |
| G3 | Generic terminal is not an automated AGY wrapper by design; provider plan authorization for native workflows is not established. | No headless/usage automation. Use authorized native workflows; generic manager and Markdown remain independent of native resume. |
| G4 | Owner verified the two-path copy and native resume; implementation compatibility and transcript export not yet tested. | Implement native copy by default; verify actual installed version, selected state, round-trip resume and Markdown export before release. |
| G5 | AGY login/keyring behavior in isolated Docker unknown. | P0 provides a runnable native login probe; run at earliest owner availability. P1 proves private bus/keyring creation, restart, automatic unlock and offline/reconnect lifecycle with synthetic secrets before dependent terminal implementation. Actual authorized login and persistence remain mandatory before release; no host profile/socket sharing. |
| G6 | Rootful Docker shared-kernel risk and unquotaed disk residual. | Verify isolation tests and document limitations; stronger VM isolation outside v1. |
| G7 | GTK/VTE/sudo/tmux PTY, host dependencies, transient systemd launch/stop/inspection/reset, namespace and cross-directory rename support unexecuted. | Runner probes and owner desktop/clean supported host smoke. |
| G8 | Public relay feed v2 exact payload and port policy not directly retrieved; third-party code suggests shape. | Capture actual public feed fixture before parser; verify connection-check fields, DNS and relay endpoint behavior. |

Owner live tests are deferred until a usable build exists except where a cheap P0 probe is available; G1 host identification and amendment approval are complete; and synthetic keyring/lifecycle verification is required before dependent implementation. Do not block unrelated implementation on deferred live credentials. Do not claim release support for an unverified mandatory feature. No Docker, AGY, Mullvad or GitHub Actions run was executed during v0.2 audit revision. Owner-reported Mullvad and native AGY transfer tests are accepted as evidence of observed behavior, not as tests of this project's implementation. GitHub file-based authentication is documented; offline distribution still requires project tests. No new live tests were executed during v0.3. v0.4 reproduced a committed-WAL loss scenario using synthetic SQLite 3.46.1: normal recovery returned the committed row, an immutable open did not see its table, and writable scratch backup returned the row with integrity_check=ok. This is a primitive test, not AGY/Docker integration evidence. No live AGY, Mullvad, GitHub Actions, or owner-host tests were executed for v0.4. v0.5 reviews the seven remaining findings; only a synthetic Linux lock/parent-path test was run, not a full integration test. Repository remains unchanged.

## 14. Research references

Primary documentation and supporting references from v0.1 through v0.6. These sources establish the named primitives, not the correctness of agy-box's proposed integration. Pin exact dependency versions and capture compatibility evidence during implementation.

| Ref | Source | Relevance |
|---|---|---|
| S01 | [Google Antigravity FAQ](https://antigravity.google/docs/faq) | Consumer plan limits on third-party integration and account rotation. |
| S02 | [Ubuntu noble VTE bindings](https://packages.ubuntu.com/noble/gir1.2-vte-2.91) | GTK 3 terminal package availability. |
| S03 | [GNOME VTE terminal API](https://gnome.pages.gitlab.gnome.org/vte/gtk3/class.Terminal.html) | Native terminal widget and child process API. |
| S04 | [WireGuard routing and namespaces](https://www.wireguard.com/netns/) | Interface relocation and transport socket namespace. |
| S05 | [Docker none network driver](https://docs.docker.com/engine/network/drivers/none/) | Container with no normal network interface. |
| S06 | [Docker user namespace remapping](https://docs.docker.com/engine/security/userns-remap/) | Remapping and compatibility constraints. |
| S07 | [Docker run reference](https://docs.docker.com/reference/cli/docker/container/run/) | Storage quota and runtime options. |
| S08 | [Docker resource constraints](https://docs.docker.com/engine/containers/resource_constraints/) | Memory and CPU limits. |
| S09 | [Docker storage and persistence](https://docs.docker.com/learn/content/keep-data-with-volumes-and-bind-mounts/) | Writable layer versus persistent mounts. |
| S10 | [Mullvad WireGuard configuration tool](https://github.com/mullvad/mullvad-wg.sh/blob/main/mullvad-wg.sh) | Relay metadata and key reuse in configuration generation. |
| S11 | [Mullvad app relay list implementation](https://github.com/mullvad/mullvadvpn-app/blob/main/mullvad-api/src/relay_list.rs) | Internal app feed, not selected for third-party catalog. |
| S12 | [Mullvad SOCKS5 guide](https://mullvad.net/en/help/socks5-proxy) | Proxy exit behavior and limitations of proxy-based design. |
| S13 | [GitHub CLI authentication](https://cli.github.com/manual/gh_auth_login) | Token provisioning. |
| S14 | [AGY installation and authentication](https://antigravity.google/docs/cli/install/) | Native authentication and setup. |
| S15 | [AGY resume command](https://antigravity.google/docs/cli/commands/resume/) | Explicit ID resume and continuation cache. |
| S16 | [AGY projects](https://antigravity.google/docs/projects?tab=cli) | Project association during resume. |
| S17 | [SQLite Online Backup API](https://www.sqlite.org/c3ref/backup_finish.html) | Consistent database snapshots. |
| S20 | [GitHub-hosted runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners) · [Actions billing](https://docs.github.com/en/actions/concepts/billing-and-usage) · [Actions limits](https://docs.github.com/en/actions/reference/limits) | Runner environment, billing and service limits. |
| S21 | [GitHub Actions secure use](https://docs.github.com/en/actions/reference/security/secure-use) | Pinning and least privilege. |
| S22 | [Docker Engine security](https://docs.docker.com/engine/security/) | Host trust and shared-kernel risks. |
| S23 | [WireGuard cryptokey routing and roaming](https://www.wireguard.com/#cryptokey-routing) | Peer identity and learned endpoint; same-peer conflict inference. |
| S24 | [Mullvad maintainer public API guidance](https://github.com/mullvad/mullvadvpn-app/issues/4862) | Explicit preference for public API over internal app endpoint. |
| S25 | [Mullvad public API v2 candidate](https://api.mullvad.net/public/relays/wireguard/v2/) · [Independent v1/v2 parser](https://github.com/StalkR/switchman/blob/master/mullvad/api.go) | Candidate URL/schema; direct endpoint unavailable during audit; validate actual payload. |
| S26 | [AGY CLI troubleshooting](https://antigravity.google/docs/cli/troubleshooting) · [Authenticate](https://antigravity.google/docs/install?tab=cli) | Linux keyring, D-Bus, PATH and remote login guidance. |
| S27 | [Docker bind mounts](https://docs.docker.com/engine/storage/bind-mounts/) · [Docker daemon troubleshooting](https://docs.docker.com/engine/daemon/troubleshoot/) | Writable host mount risk and namespace DNS. |
| S28 | [sudoers manual](https://www.man7.org/linux/man-pages/man5/sudoers.5.html) | `NOPASSWD`, `NOSETENV`, `NOLOG_INPUT`, `NOLOG_OUTPUT`, `use_pty`, command authorization. |
| S29 | [Linux rename manual](https://man7.org/linux/man-pages/man2/rename.2.html) | Atomic single-path rename and cross-filesystem constraints; no exchange syscall required. |
| S30 | [Mullvad connection check API announcement](https://mullvad.net/en/blog/check-out-our-new-connection-check) | `am.i.mullvad.net/json` endpoint; live fields require probe. |
| S31 | [GitHub CLI login](https://cli.github.com/manual/gh_auth_login) · [GitHub CLI authentication](https://docs.github.com/en/github-cli/github-cli/authenticating-with-github-cli) · [CLI configuration](https://cli.github.com/manual/gh_config) · [Logout](https://cli.github.com/manual/gh_auth_logout) · [CLI multi-account storage notes](https://github.com/cli/cli/blob/trunk/docs/multiple-accounts.md) | Native file-based credential storage, Git helper, rotating credentials and shared-token revocation risk; exact copied-file compatibility requires a project test. |
| S32 | [SQLite WAL](https://www.sqlite.org/wal.html) · [Recovery and hot journals](https://www.sqlite.org/lockingv3.html) · [Corruption risks](https://www.sqlite.org/howtocorrupt.html) | Sidecar capture, writable recovery and preservation of committed data. |
| S33 | [nftables connection tracking](https://wiki.nftables.org/wiki-nftables/index.php/Matching_connection_tracking_stateful_metainformation) · [Linux IP sysctls](https://docs.kernel.org/networking/ip-sysctl.html) · [Docker IPv6 defaults](https://docs.docker.com/engine/release-notes/26.0/) | Related traffic and explicit IPv6 disablement. |
| S34 | [Git configuration](https://git-scm.com/docs/git-config) · [Credential helpers](https://git-scm.com/docs/gitcredentials) | Dedicated managed include and helper precedence. |
| S35 | [systemd-run](https://www.freedesktop.org/software/systemd/man/latest/systemd-run.html) · [systemd.kill](https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html) · [Python subprocess](https://docs.python.org/3/library/subprocess.html) | Transient worker lifetime, cgroup termination, descriptor inheritance. |
| S36 | [GNU du](https://www.gnu.org/software/coreutils/manual/html_node/du-invocation.html) | Apparent sizes and counting repeated hardlinks. |
| S37 | [Linux flock](https://www.man7.org/linux/man-pages/man2/flock.2.html) | Shared/exclusive locks on open file descriptions; lifetime and descriptor closure. |
| S38 | [GNOME Keyring daemon manual](https://man.archlinux.org/man/gnome-keyring-daemon.1.en) · [GNOME PAM integration](https://wiki.gnome.org/Projects/GnomeKeyring/Pam) · [GNOME secret storage](https://wiki.gnome.org/Projects/GnomeKeyring/StoringSecrets) | Native unlock via stdin, PAM dependency and blank-password storage trade-off. |
| S39 | [systemd-run](https://www.freedesktop.org/software/systemd/man/253/systemd-run.html) · [systemctl](https://www.freedesktop.org/software/systemd/man/260/systemctl.html) | Failed-unit retention, inspection and reset; runtime status is not a transaction journal. |

| S40 | [Fedora Moby](https://packages.fedoraproject.org/pkgs/moby-engine/moby-engine/) · [Docker CLI](https://packages.fedoraproject.org/pkgs/moby-engine/docker-cli/) · [PyGObject](https://packages.fedoraproject.org/pkgs/pygobject3/python3-gobject/) · [GTK 3](https://packages.fedoraproject.org/pkgs/gtk3/gtk3/) · [VTE GTK 3](https://packages.fedoraproject.org/pkgs/vte291/vte291/) · [container-selinux](https://packages.fedoraproject.org/pkgs/container-selinux/container-selinux/) | Fedora host package availability; actual install/import and security enforcement remain to be tested. |

Owner-supplied inputs: `agentic_development_principles.md`, `technical-writing-skill.md`, conversation storage observations, owner decisions, `audit1.md`, `audit2.md`, `audit3.md` from the v0.1 review, and the v0.3 and v0.4 audits (separate pasted reports). The technical-writing skill governs structure and wording; it is not technical evidence for AGY or Mullvad behavior.
