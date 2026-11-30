# Current handoff

Current phase: **P0b/P0c - public API and native primitive compatibility probes**.

- [x] Independent audit PASS; approved v0.5 remains unchanged in SPEC.md.
- [x] P0a runner primitives passed; cleanup correction also passed run 46537346227.
- [x] Public feed and sanitized off-VPN response captured in run 46538093525 (`c47d3df6eea6628fb75433685608cf545aef5340`). Artifact 15434512495 downloaded and checksums inspected.
- [ ] Freeze reduced real fixture, provenance and port evidence in Git.
- [x] Native synthetic keyring creation, restart, wrong/missing secret and independent box secrets passed in job 142269334402.
- [ ] Real PTY chain: first run reached detach but timed out waiting for process exit. Added bounded output draining while reaping, safe stage markers, and two local driver regressions; verify correction in CI.
- [ ] Commit read-only owner-host report and runnable native-login instructions; actual account login explicitly deferred.
- [ ] Obtain owner host evidence and resolve G1 before P1.

## Evidence

- Runner: https://github.com/Neb963/agy-box/actions/runs/46537346227 (success).
- Public capture/keyring: https://github.com/Neb963/agy-box/actions/runs/46538093525 (overall failure in PTY exit, not keyring). Static, public API and runner jobs passed. Never call this full CI success.
- Local: Python compilation and seven deterministic/unit/PTY-driver tests passed. Local PTY tests do not exercise sudo/Docker/tmux.

## Blockers and boundaries

G1 remains unresolved: actual owner OS, architecture, MAC mode and planned storage filesystem are missing. No active PR, issue or Project file supplied that evidence. Do not start P1 or infer Fedora from audits or Ubuntu from hosted CI.
G2/G4/G5: live shared-key tunnels, native AGY login/persistence, actual Markdown layout and native resume remain owner-local release gates. No live credentials or mutations authorized by these CI probes.
G8: the captured catalog contains `locations` and `wireguard` (559 relays, port ranges and gateways). The off-VPN response omits a relay-hostname field. Positive selected-relay identity and DNS behavior still need authorized live evidence; do not fabricate a positive fixture.

Next action: inspect the Actions run for the PTY correction and repair any reproducible failure. Finish fixture persistence, owner-host report and native-login instructions while G1 remains blocked. All product implementation phases P1-P11 remain pending.
