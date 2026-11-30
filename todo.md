# Current handoff

Current phase: **P0b/P0c - public API and native primitive compatibility probes**.

- [x] Independent audit PASS; approved v0.5 remains unchanged in SPEC.md.
- [x] P0a: inspected successful run 46524824598, source `9267170a06a4cfe9c2f90ea62434bb2cc18702d1`, including logs.
- [x] Fixed misleading ERR-trap messages during already-removed-resource cleanup; restricted runner probe to disposable CI.
- [ ] P0b: execute public capture, inspect actual schema, freeze sanitized fixtures and document port evidence.
- [ ] P0c: execute synthetic keyring/default collection, restart, rejected unlock and real sudo/Docker/tmux PTY probes.
- [ ] P0c: commit runnable owner native-login instructions; actual account login explicitly deferred.
- [ ] P0d: obtain owner host evidence and resolve G1 before P1.

## Verification

Original P0a: https://github.com/Neb963/agy-box/actions/runs/46524824598 (success).
New public/keyring/PTY probes are not yet CI-verified. Local Python compilation, five public-capture unit tests, hosted-only refusal, and PTY-driver I/O/resize/Ctrl-C/exit checks passed. The local PTY check does not exercise sudo, Docker or tmux.

## Blockers and boundaries

G1 remains unresolved: actual owner OS, architecture, MAC mode and planned storage filesystem are missing. No active PR or issue supplied that evidence. No Project file search result supplied it. Do not start P1 or infer Fedora from audits or Ubuntu from hosted CI.
G2/G4/G5: live shared-key tunnels, native AGY login/persistence, actual Markdown layout and native resume remain owner-local release gates. No live credentials or mutations authorized by these CI probes.
G8: do not build a production catalog parser from guessed schema. Inspect actual capture or record the upstream blocker. An off-VPN connection response is not positive relay verification.

Next action: inspect the Actions run for this probe commit, repair reproducible failures, capture real fixtures, then finish P0 owner instructions and host-report tooling. Continue independent P0 work while G1 remains blocked. All product implementation phases P1-P11 remain pending.
