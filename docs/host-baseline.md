# Confirm the intended host (G1)

The owner supplied actual host evidence and replied `its ok` to the request to confirm the intended host and storage path. The evidence establishes Fedora 43 KDE, x86-64, enforcing SELinux and Btrfs at the existing storage ancestor. The owner subsequently replied **Approved. Continue implementation.** to the explicit Fedora-specific amendment approval request. G1 is resolved by SPEC.md v0.6; [issue #1](https://github.com/Neb963/agy-box/issues/1) tracks the decision.

From the repository checkout on the Linux machine that will run agy-box:

```sh
python3 tests/probes/host_report.py --storage-path /var/lib/agy-box
```

Use the planned managed-storage path when it differs from `/var/lib/agy-box`. Run as the normal user, without `sudo`. Do not run inside a container or on an unrelated machine. A VM is appropriate only when it is the intended deployment host.

The script prints JSON to stdout. It reads OS/version, architecture, kernel, visible SELinux/AppArmor state, cgroup-v2 visibility and filesystem metadata. It does not install packages, connect to Docker, use the network, change labels or mounts, create the storage path, or test rename durability. It intentionally does not collect hostnames, account names, credentials, or an environment dump. Supplied paths may contain identifying components; review those before sharing.

## Required owner response

Supply the report and confirm that it describes the intended host and planned storage location. Confirm the OS/version, architecture and active mandatory-access-control configuration. If a security mode is unknown or hidden, resolve it using the host's administrative tooling; do not interpret it as disabled or disable protection to obtain a pass.

If the storage directory does not yet exist, the report describes its nearest existing ancestor. Confirm that no planned separate mount will change that filesystem. Filesystem type alone does not prove same-filesystem transaction placement, atomic rename or crash durability; the later storage and recovery phases still need their integration tests.

G1 is resolved only after the evidence is recorded in GitHub, one host baseline is explicitly confirmed, and any required change to normative host requirements is approved. The script always reports `g1_resolved: false`; collecting evidence is not approval. Do not rewrite SPEC.md on the strength of CI defaults or inferred host information.

## Owner-supplied evidence (2026-11-30 UTC)

The following is the owner's report, not a test executed by the implementation agent. The owner's confirmation is interpreted as confirmation of the intended machine and planned data path. No separate future mount was reported; preflight must check the actual layout. AppArmor was not visible; this is not a claim that it is disabled. The target directory does not yet exist, so rename compatibility and durability remain untested.

```json
{
  "probe": "agy-box-g1-read-only-v1",
  "utc": "2026-11-30T23:56:46.957562+00:00",
  "owner_must_confirm_this_is_target_host": true,
  "g1_resolved": false,
  "os_release": {
    "ID": "fedora",
    "VERSION_ID": "43",
    "PRETTY_NAME": "Fedora Linux 43 (KDE Plasma Desktop Edition)"
  },
  "kernel": "7.3.3-100.fc43.x86_64",
  "architecture": "x86_64",
  "mandatory_access_control": {
    "selinux": "Enforcing",
    "apparmor_enabled": null,
    "apparmor_profile_modes": null,
    "note": "Unknown or hidden state is not evidence that protection is disabled."
  },
  "storage": {
    "requested_path": "/var/lib/agy-box",
    "existing_ancestor": "/var/lib",
    "resolved_ancestor": "/var/lib",
    "requested_path_exists": false,
    "filesystem": "btrfs",
    "rename_domain_verified": false,
    "note": "Ancestor evidence only when the path does not exist; future mounts can change the filesystem."
  },
  "cgroup_v2_visible": true,
  "limits": "No installation, sudo, Docker connection, network request, mount, label change, or rename test is performed."
}
```

## Approved host-specific amendment

SPEC.md v0.5 expressly requires revising the host baseline, package dependencies, MAC verification and transfer labeling before P1 if Fedora is confirmed. The owner explicitly approved the following bounded amendment on 2026-12-01; it is incorporated into SPEC.md v0.6. All unrelated requirements remain unchanged.

| Area | Approved change | Verification |
|---|---|---|
| Host | Support Fedora 43 KDE Plasma, x86-64, systemd, cgroups v2, enforcing SELinux; no Ubuntu host support in v1. Retain Ubuntu 24.04 box image. | Preflight on Fedora; reject unsupported OS, architecture or inactive SELinux. |
| Host GUI | Use Fedora system Python 3.14, GTK 3, PyGObject, VTE 2.91. | Import Gtk 3.0 and Vte 2.91; desktop/PTY smoke on Fedora KDE. |
| Installer | Use DNF and distribution packages. Candidate manifest: `moby-engine` and `docker-cli` only if no compatible Docker is present; `iproute`, `wireguard-tools`, `nftables`, `rsync`, `sudo`, `python3`, `python3-gobject`, `gtk3`, `vte291`, `ca-certificates`, `systemd`, `container-selinux`, `policycoreutils`, `libselinux-utils`. Verify actual package availability, capabilities and command paths before finalizing manifest. Never replace existing compatible Docker, change daemon configuration or disable SELinux. | Clean Fedora install and incompatible runtime rejection, native imports and package/version checks. |
| MAC / isolation | Require SELinux enforcement and Docker SELinux labeling enabled. Use private `:Z` mounts only on validated manager-owned home/workspace roots; no shared labels, relabeling outside managed roots, unconfined mode, global policy weakening or arbitrary host access. Reject incompatible existing daemon settings instead of modifying them. | Inspect Docker security options and container process/mount contexts, test independent category labels and deny cross-box access. |
| Transfers | Strip source security xattrs with other excluded metadata; apply and verify destination-specific SELinux context on stage/installed roots before restart and on restore/rebuild. Keep root-controlled stage/backup outside box mounts. Refuse mismatched labels, unknown ownership or unsupported rename layout. | Cross-box transfer and rollback under enforcing SELinux; actual Btrfs same-domain rename and recovery tests, including subvolume/mount boundary rejection. |
| CI | Retain disposable Ubuntu hosted runners for portable primitives and the Ubuntu image. Obtain Fedora 43 system-Python/package and real enforcing-SELinux/Btrfs evidence on a suitable disposable Fedora VM; probe feasibility first. If unavailable, record the missing host-specific verification and require authorized owner-local acceptance; never mark a Fedora userspace container or Ubuntu runner as proving Fedora MAC/storage behavior. No persistent owner-host runner. | Separate exact-commit generic CI results from Fedora VM and owner-host results; host-specific requirements cannot pass without their real tests. |

Sources for proposed package mappings and private bind labeling (availability evidence, not installation tests): [Fedora Moby](https://packages.fedoraproject.org/pkgs/moby-engine/moby-engine/), [Docker CLI](https://packages.fedoraproject.org/pkgs/moby-engine/docker-cli/), [container-selinux](https://packages.fedoraproject.org/pkgs/container-selinux/container-selinux/), [Fedora 43 PyGObject/Python ABI](https://packages.fedoraproject.org/pkgs/pygobject3/python3-gobject/fedora-43.html), [GTK 3](https://packages.fedoraproject.org/pkgs/gtk3/gtk3/), [VTE GTK 3](https://packages.fedoraproject.org/pkgs/vte291/vte291/), [Docker bind mounts](https://docs.docker.com/engine/storage/bind-mounts/#configure-the-selinux-label).

Canonical SPEC.md, PLAN.md, ci-guidelines.md and handoff are updated consistently. Proceed with P1a. The owner-host report does not establish Docker compatibility, successful installation, actual Btrfs rename domain or cross-box label isolation; those checks remain outstanding. No owner-host mutation or live provider authorization is implied.

## Repeat owner report (2026-12-01 UTC)

The owner reran the same read-only probe at `2026-12-01T11:23:57.386011+00:00`. All reported host fields match the previous approved baseline: Fedora 43 KDE, kernel `7.3.3-100.fc43.x86_64`, x86-64, SELinux Enforcing, AppArmor visibility unknown, and cgroups v2 visible. `/var/lib/agy-box` remains absent; `/var/lib` remains the resolved existing Btrfs ancestor. Rename domain is still unverified. G1 remains resolved by the existing owner approval; the probe's `g1_resolved: false` is deliberately not a decision. No owner-host mutation or additional live test was authorized or performed.
