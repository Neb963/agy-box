# CI guidelines

Apply SPEC.md §12. Use GitHub-hosted ubuntu-24.04 VMs, read-only token permissions and full-SHA action pins. Public visibility is owner-approved under SPEC.md v0.7; treat all logs, artifacts and history as public. Publish only synthetic fixtures and sanitized evidence. Never upload owner transcripts, personal diagnostics or private workspace data. Never use owner GitHub/Google/Mullvad credentials, secrets or a persistent owner-host runner. Synthetic data only.

- P0 probes real runner capabilities before relying on them: Docker/cgroups, namespaces, WireGuard, nftables, cross-directory rename, GTK/VTE/Xvfb, systemd transient service lifecycle. Treat a probe failure as evidence, not an excuse to mock.
- Start with one workflow. Add scoped jobs as code lands; always include shared dependencies in relevance checks. Full regression at milestones and release. A skipped job is not a pass.
- Run quick static/unit checks before costly integration. Use small fixtures, clean only named test-owned resources, cache image layers when useful. Set job timeouts.
- Use synthetic WireGuard peers and packet capture for fail-closed tests; do not claim mocked routing proves isolation.
- Probe disposable Fedora 43 VM feasibility for system Python/package, SELinux and Btrfs tests. Keep generic Ubuntu CI, Fedora VM evidence and owner-local evidence separate. If no suitable VM is available, explicitly defer host-specific checks to authorized owner-local acceptance, not a Fedora userspace container.
- Separate automated evidence from local live acceptance (provider authorization, real login, desktop, actual host MAC and reboot). Do not block unrelated phases on explicitly deferred live checks.
- CI logs include exact commit, tool versions, failed assertion and sanitized diagnostic context. Bound artifacts and retain for 14 days by default. No tokens, private keys, transcripts from real accounts or raw environments.
- Validate workflow changes; pin new action versions to verified full commit SHA. No pull_request_target execution of untrusted content. Use write permission only for a separate release job if required.
