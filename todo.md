# Current handoff

Current phase: **P0a — repository and runner bootstrap**.

- [x] Independent audit PASS; freeze approved v0.5 as SPEC.md.
- [ ] Add and verify repo guidance and capability-probe workflow.
- [ ] Inspect actual P0 Actions run; record result and any failure.
- [ ] P0b: capture public Mullvad payload fixtures (no account credentials).
- [ ] P0c: synthetic keyring/PTY compatibility; provide native owner login probe.
- [ ] P0d: resolve G1 before P1.

## Blockers / live evidence

G1: owner host OS, architecture, MAC and storage filesystem not yet provided. Generic P0 work can proceed. Do not start P1 or assume Fedora.
G2/G4: owner has observed shared-key distinct relays and native two-path conversation transfer; agy-box implementation is not tested.
G5: native login in the isolated container requires local live verification. No live credentials in hosted CI.
G8: upstream public relay/connection-check payloads not yet captured; no guessed fixture.

Next action: verify P0 workflow exists and inspect its run. If workflow write access is unavailable, record that blocker and provide the exact workflow file for owner installation.
