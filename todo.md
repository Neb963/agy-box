# Current handoff

**Current phase: P10/P11 verification.** Operator requires a fully featured, fully enabled candidate before any local acceptance; no feature flags or partial test handoff. Implementation of the planned subsystems is present; final release is **not approved**. G1 is resolved by the owner-approved SPEC.md v0.6 amendment. Actual Fedora installation, exact-candidate regression and owner-local live acceptance remain the critical path.

Read [SPEC.md](SPEC.md), [PLAN.md](PLAN.md), [AGENTS.md](AGENTS.md) and [ci-guidelines.md](ci-guidelines.md) first. Earlier detailed checkpoints, failed attempts and evidence are retained in [implementation evidence](docs/implementation-evidence.md). Do not treat implementation presence as a passing gate.

## Next actions, in order

- [x] Diagnosed Fedora job [46647449597 / 142642457850](https://github.com/Neb963/agy-box/actions/runs/46647449597/job/142642457850) at `986e7996dbd77515445541f4e86a07a004ae7f93`: seven ordinary jobs passed; Fedora failed correctly before setup because the signed Cloud image `/` is root:root mode 0775. The revised guest fixture asserts rejection/no application changes, then sets only its disposable guest root to 0755. Production installer and owner-host permissions unchanged. Await new full run.
- [x] Inspected [46648104929](https://github.com/Neb963/agy-box/actions/runs/46648104929) at `7d70acb143a3f5566bc4996e0824c81140fdb1de`: all seven applicable jobs passed; Fedora and archive skipped. Runtime job 142644779610 verified grouped native retention and stale boot recovery (15 lifecycle, 2 network, 9 installed-worker tests).
- [ ] Complete full candidate [46648847924](https://github.com/Neb963/agy-box/actions/runs/46648847924) at `eb52b601b1523d6170d33fd5f7792f8f6a04999f` (running at inspection; static started). It must pass real Fedora installer/SELinux/Btrfs/PTY/reinstall/upgrade/rollback/uninstall tests plus all seven ordinary jobs. Fix actual failures and rerun the exact candidate. Do not count skipped jobs as success.
- [ ] Check that the dependent candidate-archive job produced the exact-commit private archive, SHA256 and verification.txt. No production tag or release before live acceptance.
- [ ] Owner-only [acceptance procedure](docs/owner-acceptance.md): actual KDE/host storage and real reboot, authorized Mullvad/GitHub/AGY login, credential and keyring persistence, actual transcript and native resume round trip. No real credentials in CI. Obtain explicit authorization for live host changes; do not ask for account secrets.
- [ ] Close P11 only when the SPEC release gates have recorded evidence. Leave failures, unavailable provider behavior and unexecuted tests explicitly open.

## Phase evidence

| Phase | Implemented / verified | Open verification |
|---|---|---|
| P0a-d | Real Linux primitives, public relay catalog/negative connection fixture, native keyring and PTY probes; G1 owner approval | Live selected-relay and AGY tests below |
| P1a-c | Typed helper, installed sudo policy, exact runtime ownership, Docker lifecycle, protected rebuild/delete, private keyring | Full Fedora installer and production MCS checks |
| P2a-c | Catalog/config, real synthetic WireGuard namespaces, DNS, MTU, peer reservations, fail-closed packet tests, relay changes | Live concurrent selected relays (G2/G8) |
| P3a-b | Descriptor confinement, real storage and owner UID boundary, credential capture/distribution | Fedora labels and authorized real GitHub |
| P4a-b | Sealed snapshots, Git fidelity, independent destinations/conflict/retry | Full latest regression and local round trip |
| P5a-b | Durable transactions, stopped recovery, actual systemd worker and kill injection, backups/purge | Latest grouped retention and stale boot test |
| P6a-b | GTK/VTE desktop, real VTE spawn, startup gating, terminal controls | Installed Fedora PTY and actual KDE interactive acceptance |
| P7a-b | Confined browser, owner import/export, conflict/history/restore/purge/retry controls | Local file picker and keyboard/mouse workflow |
| P8a-b | Confined Markdown generation, explicit partial status, independent handoff and owner import/export | Actual CLI layout and manual handoff |
| P9a-b | Native SQLite consolidation, DB/brain atomic transfer, stale sidecar removal, explicit Resume | Latest native grouped retention and authorized live Resume both ways |
| P10a-b | Versioned installer, readiness/lock policy, rollback retention, diagnostics, gated archive | Full Fedora installation and archive job |
| P11a-b | Regression and owner acceptance procedure packaged | All exact-commit automated and owner gates |

## Latest inspected evidence

- [46645471349](https://github.com/Neb963/agy-box/actions/runs/46645471349), `962348f4ba51492618a11eeb48b49cbfa0a29259`: all seven applicable jobs passed; Fedora skipped. Runtime job 142635499097 passed actual owner UID import/export, inaccessible host canary, symlink rejection, safe Markdown handoff and absent-only publication. Prior inherited-rsync correction failed on hosted rsync 3.2.8; verified GNU cp only at the owner boundary fixes it.
- [46645810300](https://github.com/Neb963/agy-box/actions/runs/46645810300), `b157d7a220e283e4f1d84a41f7306a842911d3a8`: seven applicable jobs passed; Fedora skipped. Runtime 142636690865 verified default one prior workspace replacement, confirmed purge, retained active secret and final deleted-box secret retirement.
- [46646286857](https://github.com/Neb963/agy-box/actions/runs/46646286857), `73767b91779224323654d9fe63729c30b1181f8c`: seven ordinary jobs passed. Fedora job 142638424379 failed at installer preflight (`Untrusted system path: /`) after actual signed enforcing Fedora boot and Btrfs primitive tests. No full installer pass.
- [46647312903](https://github.com/Neb963/agy-box/actions/runs/46647312903), `46c7bd4dd0f5d1253686d809ac396f12eaba6c26`: seven applicable jobs passed; Fedora skipped. Runtime 142641957140 passed 15 Docker lifecycle, 2 network and 8 installed-worker tests including SIGKILL before/after purge, idempotent recovery, credential distribution and host I/O.
- [46647560594](https://github.com/Neb963/agy-box/actions/runs/46647560594), `c9d56ee91b131f6852b6d90f76a211ad84d58e6a`: seven applicable jobs passed; Fedora skipped. Runner/GUI job 142642846081 passed both native GTK/VTE tests, including actual VTE spawn and stale startup control gating. Installed Fedora terminal test is still pending.
- [46636603004](https://github.com/Neb963/agy-box/actions/runs/46636603004), `0c35296`: earlier actual signed Fedora guest compatibility pass, job 142604715035; enforcing SELinux, native GTK/VTE imports, Docker SELinux/cgroups v2, Btrfs rename and fsync. This does not establish full installation or owner acceptance.

- [46647946748](https://github.com/Neb963/agy-box/actions/runs/46647946748), `7e00a181981116d02bf2df9d1ddf72969b1bcd69`: all seven applicable jobs passed including operation details/startup and runtime tests; Fedora and candidate-archive skipped. Full candidate not built.

Other recent runs were still running at inspection; refresh before interpreting their results. The full candidate gate now depends on all eight automated jobs. The owner guide is an unexecuted test procedure, not approval.

## Resume boundary

Current full candidate source: `eb52b601b1523d6170d33fd5f7792f8f6a04999f`. This handoff-only commit does not change candidate source files. Next eligible work depends on the full Fedora/ordinary CI evidence; do not churn code merely to trigger additional runs. Owner machine and live accounts have not been modified. Do not call the work complete or release-approved while required gates remain open.

## Resume 2026-12-01: exact tested image packaging

- Run [46648847924](https://github.com/Neb963/agy-box/actions/runs/46648847924) at eb52b60: all seven ordinary jobs passed; Fedora 142647324758 passed writable-root rejection and actual declared dependency installation, then failed Docker Buildx image construction; build output had been discarded, so exact BuildKit cause is unknown. Archive skipped. Earlier 46648712519 failed before dependencies due to writable root. No owner mutation.
- Replace local image construction with the exact untagged CI-tested image in the verified release archive. SPEC permits a versioned archive and does not require owner-local image construction; no runtime features or isolation boundaries changed. One image build, test, save by ID, validate saved manifest/config identity and no tags, embed bounded compressed payload and hash in manifest, stage privately and load only after hash verification, re-inspect exact image/platform/label. Source-only static archive refuses installation. Fedora consumes the same staged archive, not a second package build. Candidate job republishes identical bytes after full matrix success. Pin download-artifact v8.0.2 9000827ccba6bdab643e8b6fd33ac0654aef8333 from upstream commit endpoint. Buildx dependency removed; host Docker daemon untouched. Guest upgrade fixture now explicitly tests release-only activation with identical image; distinct-image upgrade still requires evidence.
- Next: inspect full candidate CI. Fix any actual Fedora installer, label, worker or PTY failures; do not hand operator an incomplete/disabled build. Operator acceptance remains exclusively local and cannot be inferred from synthetic tests.
