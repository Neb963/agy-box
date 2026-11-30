# Confirm the intended host (G1)

G1 is unresolved; the owner evidence request is tracked in [issue #1](https://github.com/Neb963/agy-box/issues/1). Ubuntu 24.04 is provisional, not an approved owner baseline. Hosted CI results and output from an assistant sandbox cannot resolve this gate. P1 must not begin until the owner supplies actual host evidence and confirms the supported baseline.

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
