# Transferable lessons

Record concrete mistakes, blockers and reproducible lessons here as they arise. Do not duplicate todo.md or the specification.

- SQLite committed WAL transactions may not exist in the main database. A writable scratch copy with recovery sidecars, SQLite backup and integrity validation avoids silent loss; test interrupted writes rather than assume a closed database.
- A shared lifetime flock can be taken on a read-only descriptor; a root-only parent directory still prevents unprivileged access. Lock a stable inode before resolving installed code.
- A PTY driver must keep draining output while waiting for child exit; otherwise relay output can fill the terminal buffer and prevent termination. Test with output larger than the kernel buffer, not only a short success line.
- tmux's `assume-paste-time` can treat a synthetic Ctrl-B+d byte string as pasted literal text, bypassing bindings. Model distinct keyboard events and observe the prefix key table before sending d; do not disable production key behavior merely to make the test green.
- In Bash cleanup traps, `set +e` alone does not suppress an inherited ERR trap. Save the original status and disable EXIT/ERR traps before expected idempotent teardown failures, then return the original status.

- GitHub-hosted runner images can contain an existing sudoers drop-in with mode 0644. Full-tree visudo detects this even when the proposed new policy is correct. Correct and restore the known runner fixture's permissions only inside disposable CI; never waive the production full-tree check.

- A root-owned executable under a writable ancestor can be replaced even if its own mode is safe. The GitHub runner's /opt was 0777; the helper correctly refused it. Verify all fixed executable ancestors before granting sudo authorization, and normalize only the disposable CI fixture.

- Real CI exposed two portability traps: rsync directory sources require a trailing slash to avoid nesting a selected root; setting a WireGuard alias via `ip link add` is not portable, so explicitly set and verify the alias before activation. Recovery never adopts untagged interfaces. SQLite creation needs explicit 0600 rather than relying solely on the caller's umask. A rapidly failing Type=exec transient unit can cause `systemd-run` to return nonzero before observation; verify exact unit state and exit code independently.

- `Path.mkdir(parents=True, mode=0o755)` does not apply the requested mode to intermediate parents. Under umask 0002 the implicit parent is 0775; explicitly create/chmod the trusted release ancestor and test rejection of unsafe permissions rather than weakening launcher validation.

- Private same-box rebuild snapshots differ from exported cross-box copies: normalizing UID/GID, stripping raw modes or rejecting ordinary absolute home symlinks would lose native state. Preserve original private roots by rename and verify an independent clone without following links. Exclude SELinux labels from the clone and verify the new container's private categories; never re-label the original backup for the candidate.

- A successful absence query is not enough to settle an interrupted Docker create: a daemon-side request may outlive its client. Persist the pre-submission phase before issuing create; recover an exact verified candidate, or keep an ambiguous same-boot absence blocked. A subsequent boot can prove the old daemon request is gone.

- Fedora TCG VM job 142604715035 passed with enforcing SELinux, Docker's SELinux security option, GTK/VTE imports and real Btrfs rename probes. gobject-introspection supplies the xlib typelib on this Fedora 43 image; include the dependency in the installer. Do not confuse Btrfs primitive verification with full application label isolation or owner acceptance.
- A parser Docker create can outlive its client just like a box create. Persist a launch marker before submission and do not clear an ambiguous same-boot absence merely because the host worker is gone.

- Keep parser launch intent in SQLite's operation payload, not a separate on-disk intent marker: SPEC §8.2 requires one durable journal authority.

- UID-dropped non-dumpable workers may deny same-UID subprocess access to /proc/<parent>/fd. Reproduce with PR_SET_DUMPABLE=0; local rsync succeeds using inherited pinned descriptor pairs and /proc/self/fd. Never change dumpability to make transfer work.

- Owner transfer regression persisted with inherited rsync operands on hosted rsync 3.2.8 despite local rsync 3.4.1 success. An established alternate local copy tool (GNU cp) at the owner-only boundary avoids depending on rsync's inaccessible-ancestor handling; verify the same safe metadata/content fingerprint and never broaden host path access. Exact-host behavior must be confirmed by CI, not inferred from a newer local tool.

- A passing synthetic login or GUI primitive test cannot establish the provider's native authorization, actual resume behavior, or clean supported-host installation. Bind release candidates to all applicable exact-commit jobs and package a separate owner acceptance procedure.
- For native conversation and credential retention, retire a complete protected backup group only when a newer verified group covers the older primary targets. Partial groups remain protected rather than destroying rollback data.

- Fedora Cloud 43-1.6's actual / mode was 0775 in run 46647449597; owner/group were both 0. The earlier group-ownership hypothesis did not explain this failure. Preserve production rejection of writable system ancestors; assert no mutation before hardening only the disposable guest to the approved trust prerequisites. The owner's actual desktop root mode is not inferred from the cloud image.

- Full Fedora job 142647324758 passed package installation then failed local Docker Buildx construction with discarded output; actual BuildKit cause unknown. Bundling the exact tested untagged CI image eliminates host-side build variance and strengthens artifact provenance. Do not conflate a locally rebuilt image with the tested one, and never import a tag-bearing image that can overwrite unrelated local tags.

- A concurrent SQLite rollback-journal unlink can return an already-unlinked regular inode with nlink=0 from lstat. Reproduced under actual concurrent transactions; retry only that exact transient sidecar observation, not a failed main-database or permission/type check.
- Distinguish durable parent transaction completion from requested per-destination and runtime restoration results in UI. Explicitly offline runtime must restore offline after a confirmed storage/credential change; a successful filesystem transaction is not authorization for a new VPN session.
- Disambiguate upstream HTTP package-fetch failures from Docker bridge routing by using the hosted runner network for trusted CI build instructions only. Real managed runtime boxes remain network-none and real WireGuard gates must still execute.

- A production offline start still requires the supported host's enforcing SELinux admission. Ubuntu integration tests must not interpret that deliberate rejection as a restoration defect or disable the installed guard. Exercise real Docker and durable worker behavior with test-process-only host admission substitution, assert the actual rejection separately, and test the unmodified installed path on Fedora.

- Classic Docker and containerd image stores expose different image identities. Fedora job 142759707129 loaded the image but configuration-ID inspection failed; upstream Moby source confirms the target digest distinction. Bind the single untagged OCI manifest to the tested configuration and ordered layers; persist an exact inspected local ID, preserve it on repair and never alter daemon configuration. Real Fedora regression is required.

- A root test process importing installed Python code without `-B` can create `__pycache__` and invalidate a flat-package launcher trust check. Local reproduction confirmed ordinary import creates the directory and `-B` avoids it; use the same no-bytecode policy as production. Never loosen launcher trust to accommodate fixture writes. Report bounded structured helper error codes at the failing boundary instead of discarding all stderr or printing raw output.

- In a real PTY integration test, readiness polling must consume output before attachment and detect child exit; an empty unread buffer is not evidence that nothing happened. Reproduced former driver behavior with a real 512 KiB writer blocked before a readiness marker and an early-exiting child. Use bounded drain/tail and process-status checks throughout, back off external daemon probes and give emulated guest security checks an explicit realistic budget. Keep the actual tmux condition, terminal assertions and failure exit codes; test the harness locally before expensive guest runs. Local reproduction demonstrates the harness defects, not the unidentified underlying outcome in the failed guest.

- A tmux client in key-table `root` is not an input-readiness barrier: outer sudo/Docker PTY can still echo or buffer input before its raw mode and first redraw. A marker printed before launching sleep is also not proof of a foreground job. Use actual termios and fresh output, process group/controlling TTY metadata, wait for SIGINT return to shell, verify exit status 130, and prove the same shell PID/value on reattach. Run 46707870479 exposed the later failure in the synthetic tail; local actual Bash/PTY tests reproduce the invalid assumptions and verify deterministic barriers. Do not fix a race by increasing timeouts alone. Log bounded stage timings and exact state transitions without argv/env/secrets.
