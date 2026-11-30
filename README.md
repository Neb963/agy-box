# agy-box

A personal Linux desktop manager for persistent isolated development boxes. Each box has a private filesystem, interactive terminal and explicit VPN relay; GitHub identity is provisioned once. Repository and selected conversation transfers are explicit, recoverable operations.

**Status:** specification approved; implementation not yet released. See [SPEC.md](SPEC.md) for behavior, [PLAN.md](PLAN.md) for phases, and [todo.md](todo.md) for current progress.

The release will provide one installer command from a trusted versioned archive. Do not run unreviewed installation scripts or configure live credentials in GitHub Actions. No AGY account automation or usage monitoring is part of this project.

## Development

Use the private GitHub repository as the durable source of truth. Read [AGENTS.md](AGENTS.md) before editing; use [ci-guidelines.md](ci-guidelines.md) when changing CI. Live owner tests use local credentials only.

The supported host platform is not finalized. Confirm G1 before runtime implementation. The Ubuntu box image does not dictate the host distribution.
