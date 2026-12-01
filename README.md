# agy-box

A personal Linux desktop manager for persistent isolated development boxes. Each box has a private filesystem, interactive terminal and explicit VPN relay; GitHub identity is provisioned once. Repository and selected conversation transfers are explicit, recoverable operations.

**Status:** specification approved; only P0 compatibility probes are implemented. Production phases P1-P11 are pending and no installer or release is available. See [SPEC.md](SPEC.md) for behavior, [PLAN.md](PLAN.md) for phases, and [todo.md](todo.md) for exact progress and CI evidence.

The release will provide one installer command from a trusted versioned archive. Do not run unreviewed installation scripts or configure live credentials in GitHub Actions. No AGY account automation or usage monitoring is part of this project.

## Development

Use the private GitHub repository as the durable source of truth. Read [AGENTS.md](AGENTS.md) before editing; use [ci-guidelines.md](ci-guidelines.md) when changing CI. Live owner tests use local credentials only.

The owner confirmed Fedora 43 KDE, x86-64 and enforcing SELinux. The supported host amendment still requires explicit approval under G1 before runtime implementation. The Ubuntu 24.04 box image is independent of the host distribution.

## P0 probes

Run the deterministic fixture, host-report and PTY-driver checks on Linux:

```sh
python3 -m unittest discover -s tests/probes -p 'test_*.py' -v
```

The native Docker/keyring, sudo/Docker/tmux and runner-primitive probes run only on disposable GitHub Actions runners. See [compatibility evidence and its limits](docs/p0-compatibility.md).

For the remaining host gate, see [G1 evidence and proposed amendment](docs/host-baseline.md). [Native AGY login acceptance](docs/native-login-probe.md) is a separate, explicitly deferred owner-local procedure; it is not exercised by CI.
