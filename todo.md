# Current handoff

Current phase: **P2b namespace/firewall/resolver; P1b destructive transactions await P3-P5.** G1 resolved; P0a-P0d, P1a and P1c verified. Production code is not yet release-ready.

## Completed and verified

- [x] Approved v0.5 retained as the base contract; v0.6 contains only the explicitly approved Fedora host amendment.
- [x] P0a real hosted Docker/cgroup, namespace, WireGuard, nftables, rename/fsync, GTK/VTE and systemd probes; cleanup trap correction.
- [x] P0b real public catalog and sanitized negative connection fixture, checksums/provenance and observed port evidence.
- [x] P0c native default-collection keyring creation, independent secrets, stop/start persistence, non-destructive wrong-secret rejection and missing-secret preflight rejection.
- [x] P0c real sudo/Docker/tmux PTY: Unicode I/O, resize, Ctrl-C, keyboard detach, reattach to the same peer, clean exit. Corrected synthetic rapid-key input rather than weakening tmux behavior.
- [x] Read-only owner-host report with tests and documented limits; owner-local native-login acceptance procedure. Live account tests remain unexecuted.
- [x] Owner supplied actual Fedora 43 KDE/x86-64/SELinux Enforcing report; confirmed intended host and `/var/lib/agy-box` path. Evidence and approved host-specific amendment recorded in `docs/host-baseline.md`.
- [x] Owner explicitly approved the amendment: `Approved. Continue implementation.` G1 resolved; canonical documents updated.

## Exact verification

Code/fixture commit: `81c6d8a9e6f6c5a3576dcb2e1753644c6f184544`.
Full CI: https://github.com/Neb963/agy-box/actions/runs/46539891366 - **success**.

| Job | Job ID | Result |
| --- | --- | --- |
| static | 142275509359 | PASS: shell syntax, Python compilation, 15 tests |
| p0-runner | 142275601140 | PASS: actual hosted Linux primitives |
| p0-public-api | 142275601084 | PASS: both public endpoints and evidence artifact |
| p0-compatibility | 142275601242 | PASS: native keyring and complete PTY chain |

Static and compatibility logs were inspected, including actual detach/reattach and successful final process exit. Local tests also passed; the read-only host-report CLI was smoke-tested only in the sandbox, never treated as owner evidence. Documentation snippets passed shell/Python syntax checks without executing the live procedure. The following handoff changes are documentation only; code and fixtures remain identical to the tested commit.

Earlier failed PTY runs and the root cause are retained in `docs/p0-compatibility.md`; they are not relabeled as passing. The frozen payload originates from run 46538093525, artifact 15434512495, with complete provenance in Git.

## Next implementation

- [x] P1a initial typed state schema, fixed helper dispatch, nonblocking lifetime/per-box locks, identity validation and isolated owner-authorized launcher.
- [x] P1a verification: run [46545765460](https://github.com/Neb963/agy-box/actions/runs/46545765460) at `e4612d5da7a40b43d1647ff5b6cca40cbb88b418`: static job 142295939739 passed all 11 new boundary and 15 P0 tests. Authorization job 142296056346 failed before executing the helper because the disposable runner's existing /etc/sudoers.d/runner mode was rejected by full-tree visudo. Fixture-only mode correction with restoration added; production policy remains strict. Run [46545902938](https://github.com/Neb963/agy-box/actions/runs/46545902938) at `a05426d9201bc35eadfb584acef6993887272065`: static passed; authorization 142296538283 now passed full-tree visudo and positive control but helper rejected installed path ownership/type. Added safe component diagnostics and fixed-path stat evidence. Run [46546031428](https://github.com/Neb963/agy-box/actions/runs/46546031428), authorization job 142296927044 confirmed /opt mode 0777 is the rejected ancestor. Correct only the disposable fixture before installing/authorizing the helper, restore after cleanup; production installer must reject an untrusted ancestor before installing sudo authorization (runtime check alone cannot protect a replaced executable). Final exact-commit run [46546180774](https://github.com/Neb963/agy-box/actions/runs/46546180774) at `c750898af7250f9e27a780e548f67511223dfe82` passed static (142297391855), actual sudo authorization (142297473058), P0 runner (142297473038), public API (142297473188), and P0 compatibility (142297473123); Fedora lane skipped, not a pass.
- [ ] P1b production image, fixed create arguments, inert start/stop/remove primitives, initial durable create intent, memory admission arithmetic. Real Docker integration lane added: two boxes, apt/sudo/caps, actual cgroups, unmanaged rejection, restart persistence, replacement-generation primitive and failed-create intent. First run [46546524916](https://github.com/Neb963/agy-box/actions/runs/46546524916), job 142298653920: production image built; two real boxes, sudo/apt, cgroups, no routes, negative cross-box access, stop/start and kill/start passed up to the daemon-restart guard. The guard compared Docker's default abbreviated IDs with full registered IDs, so the test failed before daemon restart. Fixed the fixture to use --no-trunc; no weakened identity check. Rerun [46546793552](https://github.com/Neb963/agy-box/actions/runs/46546793552) at `ba276890f20904df1acfc15cce4b71c6606f6b77`: all applicable jobs passed, runtime job 142299661055 passed both real lifecycle and create-intent fault tests. Rebuild/delete data transaction remains incomplete and requires the shared confined staging/transaction engine in P3-P5; do not expose destructive lifecycle operations before those dependencies. P1c can proceed on the independently tested isolated-container start primitive.
- [x] P1c host-only independent unlock secrets, private per-boot tmpfs, native D-Bus/Secret Service initialization and default-collection checks. Real native service test added to production Docker lane: independent secrets, shared bus reuse, two separate native secret-tool processes, stop/start, wrong/missing-secret rejection and preserved collection. Exact-commit run [46546971772](https://github.com/Neb963/agy-box/actions/runs/46546971772) at `791a848cec291dea439cd58c79ba1d9ed2d75be4`: all applicable jobs passed, runtime job 142300242324 explicitly passed all native keyring/reuse/restart/rejection checks. Earlier run 46546921673 had a separate P0 runner failure; subsequent runner passed without a production security change. No live provider authentication performed. Public terminal attachment remains P6b.
- [x] P2a production public catalog adapter, exact relay selection, bounded HTTPS/atomic stale cache, narrow one-device import and fail-closed observation added; Static job 142301573412 and actual production fetch/parser job 142301654397 in [46547376592](https://github.com/Neb963/agy-box/actions/runs/46547376592) at `571f37fd621d540cd88ddfda87d8f5fc162e38d7` passed (559 relays). No positive live provider evidence. Selected-relay lifecycle persistence will be wired into P2c.
- [ ] P2b pinned Docker namespace identity, host-born WireGuard, default-deny nftables policy, IPv6 disablement and manager-owned read-only resolver source implemented. A disposable hosted synthetic peer fixture now exercises actual encrypted packets, DNS TCP/UDP, host/private/nonconfigured DNS rejection, read-only resolver, reduced-MTU large HTTP payload, IPv6, route invariance and tunnel-removal isolation. Inspect exact-commit CI; durable resource orchestration still required; verify Fedora resolver label independently.
- [ ] P2c internal start/stop/reconnect/relay-switch orchestration, atomic peer+memory reservations, resource identity and teardown phases, persisted observations and on-demand host-address refresh implemented. Verify concurrent admission and real lifecycle. Public worker dispatch remains P5b; uncertain same-boot missing namespace retains reservations and blocks mutation.
- [x] Hosted KVM feasibility: job 142296538310 in run 46545902938 reported KVM API 12 and successful KVM_CREATE_VM, 13.0 GB free disk, 8.3 GB host RAM; QEMU was not preinstalled. No Fedora guest boot was tested by that probe.
- [ ] Explicit Fedora VM lane: run [46546143311](https://github.com/Neb963/agy-box/actions/runs/46546143311), job 142297340740 at `5e1edd4df87bbca623ba7cc495b5b32896587d70`: verified official Fedora 43 release-key signature and image checksum; QEMU KVM initialization failed with permission denied after successful KVM_CREATE_VM ioctl. A bounded TCG guest fallback is added; no host security relaxation. Run [46546595875](https://github.com/Neb963/agy-box/actions/runs/46546595875), job 142298928695: TCG booted actual Fedora 43 x86-64 with SELinux enforcing and installed candidate packages. Native GTK/VTE import failed on missing xlib-2.0 typelib; add the exact native file dependency and identify its owning package. Docker/rename checks had not been reached. Owner KDE and actual data-path tests remain local. Independent of portable phases.

The requested path is absent; nearest ancestor is Btrfs. Final mount/rename domain, Docker compatibility, package installation, enforcing SELinux labels and Fedora desktop behavior still require actual verification. No owner-host mutation was performed. Ubuntu CI is generic evidence, not Fedora validation.

## Deferred live acceptance, not current implementation blockers

G2/G4/G5: owner-authorized simultaneous shared-key tunnels, native AGY login/persistence, actual conversation/Markdown layout and native resume remain local release gates. See `docs/native-login-probe.md`; no live account operation or owner-host mutation was performed.
G8: the real catalog/port and off-VPN payload evidence is frozen. The negative response omits relay hostname. Positive selected-relay identity and DNS behavior still require authorized live evidence; never fabricate a positive fixture or weaken fail-closed verification.

Continue P1-P11 without stopping for the explicitly deferred live checks; preserve them as release gates.
