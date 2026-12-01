# Implementation plan

Authority: approved SPEC.md. Complete phases in order unless a dependency explicitly permits parallel work. Each row is a bounded deliverable; split further in todo.md if needed. Do not invent extra infrastructure or change normative requirements. Record CI links and deferred live evidence in todo.md.

| Phase | Work | Completion evidence |
|---|---|---|
| P0a | Freeze SPEC, repository guidance, CI bootstrap; probe hosted runner | Verified repository files, actual Actions run with capability results |
| P0b | Capture public relay and connection-check payloads; document schema/port assumptions | Validated sanitized public fixtures or recorded upstream blocker; G8 evidence |
| P0c | Probe native keyring/default collection, PTY and write owner login probe instructions | Synthetic secret write/read across restart, no prompts, terminal resize/signals; G5 live login recorded or explicitly deferred |
| P0d | Resolve host platform G1; update affected host requirements if needed | Owner-provided OS, architecture, MAC and storage information; one approved host baseline |
| P1a | Typed state schema, fixed helper dispatch, authorization and lock bootstrap | State/argument validation, injection/unmanaged-resource tests |
| P1b | Box image, create/start/stop/rebuild/delete, persistent home/workspace | Real Docker lifecycle, package install, resource/capability constraints, recovery tests |
| P1c | Private D-Bus/keyring boot lifecycle and persistence | Synthetic read/write/restart, offline attachment, failure behavior |
| P2a | Relay catalog/config validation and explicit selection | Real fixtures and malformed/stale catalog tests |
| P2b | Host-created WireGuard namespace, resolver and firewall | Real synthetic tunnel, DNS/IPv6/MTU and fail-closed packet tests |
| P2c | Start/reconnect/stop/switch and cleanup | Distinct/same peer tests, failure transitions and host routing unchanged |
| P3a | Confined storage and safe path handling | Path/symlink/special-file attacks, ownership and labeling on selected host |
| P3b | Global GitHub profile and offline private credential provisioning | Synthetic credential copies, git config preservation, canary tests; live check deferred locally |
| P4a | Snapshot staging and file copies | Fidelity, exclusions, hardlink expansion and disk failure tests |
| P4b | Complete repository and workspace transfer | Git metadata/staged/untracked/ignored fidelity, external worktree rejection, multi-target fixtures |
| P5a | Durable operation journal and commit/rollback | All durable boundaries, missing parents, conflicts and backup restoration |
| P5b | Transient worker supervision and recovery | Crash injection, orphan prevention, failed-unit cleanup, lock ordering |
| P6a | GTK main window and box lifecycle views | Headless GUI smoke, async UI and wrong-box action tests |
| P6b | VTE/tmux terminal attachment | Real PTY I/O/resize/signals, detach/reattach, clipboard/link tests |
| P7a | File browser and host import/export | Keyboard/mouse selection, confinement, progress and errors |
| P7b | Transfer/conflict/history/restore UI | Multi-target and rollback UX, no duplicate mutation |
| P8a | Conversation discovery and Markdown context export | Full/partial transcript fixtures, preserved ordering and completeness |
| P8b | Conversation UI and independent Markdown handoff | Select/copy/export/import round-trip, scope isolation |
| P9a | Native two-path database/brain snapshot | WAL/hot journal recovery, integrity checks, stale sidecar fixtures |
| P9b | Native transaction and explicit Resume | Replacement/rollback, unrelated state unchanged, manual live acceptance |
| P10a | Versioned archive installer and upgrade/uninstall | Reinstall, lifetime lock/races, previous journal and migration failure |
| P10b | Diagnostics and release build | Secret-free bounded diagnostic bundle, actionable failures, archive smoke |
| P11a | Full CI regression and fix verified defects | All required automated lanes pass on exact release candidate |
| P11b | Owner live acceptance and final release | SPEC release gates; documented local smoke, resolved issues, release archive |

## Implementation notes accepted with the final audit

- G1 resolved by actual owner output and explicit Fedora amendment approval; implement the single Fedora 43 KDE host baseline in SPEC.md v0.6. Ubuntu 24.04 box image and generic hosted runner remain unchanged. Host-specific checks remain mandatory; use a disposable Fedora VM or authorized local verification if unavailable.
- GUI and helper lifetime shared locks must be nonblocking: LOCK_SH | LOCK_NB. Any rollback after activation must reacquire exclusive lock.
- Refresh host address snapshots on demand during start/reconnect/status/probe; no background watcher daemon.
- Verify that the headless keyring has a usable default collection, not merely a running daemon. Use synthetic secrets and prove persistence across restart.
- P0 probes do not prove production isolation; later phase integration and owner acceptance remain mandatory.
