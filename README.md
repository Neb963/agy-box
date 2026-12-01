# agy-box

A personal Linux desktop manager for persistent isolated development boxes. Each box has a private filesystem, interactive terminal and explicit VPN relay; GitHub identity is provisioned once. Repository and selected conversation transfers are explicit, recoverable operations.

**Status:** implementation and release verification in progress. No production release is approved yet. See [SPEC.md](SPEC.md) for behavior, [PLAN.md](PLAN.md) for phases, and [todo.md](todo.md) for exact CI and acceptance evidence.

A full candidate archive contains the installer, versioned application code, pinned box image recipe and the exact CI-tested Ubuntu image. Installation loads the verified image; it does not rebuild it or require Buildx. A source-only archive is not installable. After all automated gates pass, an explicitly authorized owner can extract the verified candidate and run `sudo ./install.sh` for [owner acceptance](docs/owner-acceptance.md). This is not production release approval. Rollback and uninstall use the same archive with `--rollback` or `--uninstall`; uninstall retains box data and containers. Do not run an unverified candidate on the owner host. Never configure live credentials in GitHub Actions. No AGY account automation or usage monitoring is part of this project.

## Development

Use the public GitHub repository as the durable source of truth. Public visibility is owner-approved to conserve CI credits; all published evidence and fixtures must be synthetic or sanitized. Read [AGENTS.md](AGENTS.md) before editing; use [ci-guidelines.md](ci-guidelines.md) when changing CI. Live owner tests use local credentials only.

The sole supported host is Fedora 43 KDE, x86-64, enforcing SELinux. G1 is resolved by the owner-approved v0.6 amendment. The Ubuntu 24.04 box image is independent of the host distribution.

## P0 probes

Run the deterministic fixture, host-report and PTY-driver checks on Linux:

```sh
python3 -m unittest discover -s tests/probes -p 'test_*.py' -v
```

The native Docker/keyring, sudo/Docker/tmux and runner-primitive probes run only on disposable GitHub Actions runners. See [compatibility evidence and its limits](docs/p0-compatibility.md).

See [G1 evidence and approved host amendment](docs/host-baseline.md). [Native AGY login acceptance](docs/native-login-probe.md) is part of the explicitly deferred [owner acceptance procedure](docs/owner-acceptance.md); it is not exercised by CI.
