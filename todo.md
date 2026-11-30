# Current handoff

Current phase: **P0d blocked on owner host confirmation (G1, issue #1)**. Independent P0a-P0c work is verified. The product is not implemented or released; P1-P11 remain pending.

## Completed and verified

- [x] Approved v0.5, AGENTS.md and PLAN.md retained unchanged.
- [x] P0a real hosted Docker/cgroup, namespace, WireGuard, nftables, rename/fsync, GTK/VTE and systemd probes; cleanup trap correction.
- [x] P0b real public catalog and sanitized negative connection fixture, checksums/provenance and observed port evidence.
- [x] P0c native default-collection keyring creation, independent secrets, stop/start persistence, non-destructive wrong-secret rejection and missing-secret preflight rejection.
- [x] P0c real sudo/Docker/tmux PTY: Unicode I/O, resize, Ctrl-C, keyboard detach, reattach to the same peer, clean exit. Corrected synthetic rapid-key input rather than weakening tmux behavior.
- [x] Read-only owner-host report with tests and documented limits; owner-local native-login acceptance procedure. Live account tests remain unexecuted.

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

## Mandatory blocker and next action

- [ ] Owner supplies the report from the actual intended Linux host and confirms OS/version, architecture, MAC configuration and planned storage filesystem in https://github.com/Neb963/agy-box/issues/1.
- [ ] Reconcile that evidence with SPEC.md, record one explicitly confirmed baseline and obtain approval for any normative change. Only then resolve G1 and execute P1a from PLAN.md.

Read-only collection command, from the repository checkout on the intended host:

```sh
python3 tests/probes/host_report.py --storage-path /var/lib/agy-box
```

Use the actual planned path when different. See `docs/host-baseline.md`. Unknown security modes are not disabled modes; a nearest-existing-ancestor filesystem is not proof of a future separate mount or transaction rename domain. Hosted Ubuntu and sandbox metadata cannot resolve G1. No active PR or pre-existing issue supplied owner evidence during this resume. Issue #1 now carries the explicit request.

No independent unfinished P0 implementation work remains. Do not invent host facts, start production scaffolding under another label, or bypass G1 to satisfy an autonomous-continuation request.

## Deferred live acceptance, not current implementation blockers

G2/G4/G5: owner-authorized simultaneous shared-key tunnels, native AGY login/persistence, actual conversation/Markdown layout and native resume remain local release gates. See `docs/native-login-probe.md`; no live account operation or owner-host mutation was performed.
G8: the real catalog/port and off-VPN payload evidence is frozen. The negative response omits relay hostname. Positive selected-relay identity and DNS behavior still require authorized live evidence; never fabricate a positive fixture or weaken fail-closed verification.

After G1 is resolved, continue P1-P11 without stopping for the explicitly deferred live checks; preserve them as release gates.
