# Current handoff

Current phase: **P0c - verify terminal correction; G1 owner evidence remains blocked**.

- [x] Approved v0.5 and phase plan retained unchanged.
- [x] P0a hosted primitives and cleanup correction passed.
- [x] P0b captured real public payloads, inspected artifact 15434512495 and committed reduced fixtures with checksums and port evidence.
- [x] P0c native synthetic keyring/default-collection, restart, wrong/missing secret and independent-box checks passed in CI.
- [ ] P0c real PTY detach/reattach: verify corrected keyboard-prefix handshake in CI. Earlier rapid Ctrl-B+d was interpreted as literal input, not detach; no full compatibility success claimed yet.
- [x] Read-only host-report tool and owner-local native-login procedure written. Live account tests remain explicitly unexecuted.
- [ ] P0d obtain actual owner host evidence and explicit baseline confirmation; resolve G1 before P1.

## Evidence

- Runner correction: https://github.com/Neb963/agy-box/actions/runs/46537346227 (success, `9c1c99e30968db754d56cc9f54fbcf820edd1a47`).
- Real capture/keyring: https://github.com/Neb963/agy-box/actions/runs/46538093525 (`c47d3df6eea6628fb75433685608cf545aef5340`; overall failure solely in PTY exit).
- Output draining regression: https://github.com/Neb963/agy-box/actions/runs/46538634850 (`c54abc2a3d6a93a0c0cef4e1a1512bc32bd8091a`; keyring/runner/public/static pass, PTY failure persists).
- Detach diagnosis: https://github.com/Neb963/agy-box/actions/runs/46539255819 (`c05a23990ecd384e488a58f8f747d0d41abcc8b0`; bounded synthetic output shows literal Ctrl-B+d and attached client). tmux rapid-input paste detection is documented; corrected probe checks the prefix table before sending d.
- Local compilation and 15 deterministic/fixture/host-report/PTY-driver tests passed. New fixture/report tests and terminal correction need CI verification on this commit.

See `docs/p0-compatibility.md` for limits and provenance, `docs/host-baseline.md` for G1 evidence collection, and `docs/native-login-probe.md` for deferred owner-local acceptance.

## Boundaries

G1: actual owner OS/version, architecture, mandatory-access-control state and planned storage filesystem are missing. No active PR, issue or Project file supplied that evidence. Hosted Ubuntu and sandbox metadata cannot resolve it. Do not start P1 or modify normative requirements without approval.
G2/G4/G5: live shared-key tunnels, native AGY login/persistence, actual Markdown layout and native resume remain owner-local release gates. No live account operations were performed.
G8: real relay/port catalog and off-VPN response are preserved. The negative response omits a relay hostname; positive selected-relay identity and DNS behavior remain live evidence, not fabricated fixtures.

Next action: inspect CI for the prefix-handshake correction and the newly committed tests, repair reproducible failures, and record exact verification. Once independent P0 work is verified, obtain the owner report with `python3 tests/probes/host_report.py --storage-path /var/lib/agy-box` and explicit baseline confirmation. All production phases P1-P11 remain pending behind G1.
