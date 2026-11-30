# Current handoff

Current phase: **P0a — repository and runner bootstrap**.

- [x] Independent audit PASS; freeze approved v0.5 as SPEC.md.
- [x] Add and verify repo guidance and capability-probe workflow.
- [ ] Inspect actual P0 Actions run; record result and any failure.
- [ ] P0b: capture public Mullvad payload fixtures (no account credentials).
- [ ] P0c: synthetic keyring/PTY compatibility; provide native owner login probe.
- [ ] P0d: resolve G1 before P1.

## Blockers / live evidence

G1: owner host OS, architecture, MAC and storage filesystem not yet provided. Generic P0 work can proceed. Do not start P1 or assume Fedora.
G2/G4: owner has observed shared-key distinct relays and native two-path conversation transfer; agy-box implementation is not tested.
G5: native login in the isolated container requires local live verification. No live credentials in hosted CI.
G8: upstream public relay/connection-check payloads not yet captured; no guessed fixture.

P0a CI evidence: [run 46524824598](https://github.com/Neb963/agy-box/actions/runs/46524824598), source commit `9267170a06a4cfe9c2f90ea62434bb2cc18702d1`. Observed job status: in_progress; checkout and shell syntax passed, full runner verification not yet established.

Next action: inspect this exact Actions run and its logs. Fix any reproducible probe failures and rerun before marking P0a complete. Then proceed to P0b. Do not treat a running job as a pass.
