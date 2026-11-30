# P0 compatibility evidence

These probes establish primitive compatibility only. They do not implement agy-box, prove production isolation, or satisfy owner-local release acceptance. SPEC.md remains authoritative. Exact current CI state is tracked in `todo.md`.

## Verified checkpoint

All four jobs passed in [run 46539891366](https://github.com/Neb963/agy-box/actions/runs/46539891366), source `81c6d8a9e6f6c5a3576dcb2e1753644c6f184544`: static (15 tests plus syntax/compilation), runner primitives, public capture, and native keyring/PTY compatibility. The static and compatibility logs were inspected. Compatibility job `142275601242` confirms prefix recognition, detach, reattachment to the same peer, and clean final exit. Its built fixture image ID is `sha256:944556872f29afcb53a1c9adb0b8fc85fb7b10923fa7e6e49134d2cf232746fd`.

Independent P0a-P0c work is complete. P0d remains blocked on [owner host confirmation, G1](https://github.com/Neb963/agy-box/issues/1); all production phases remain pending. Native account login, positive live relay identity and other release gates are not covered by this checkpoint.

## Hosted runner primitives

The original P0a run [46524824598](https://github.com/Neb963/agy-box/actions/runs/46524824598) passed. The cleanup correction also passed [46537346227](https://github.com/Neb963/agy-box/actions/runs/46537346227), source `9c1c99e30968db754d56cc9f54fbcf820edd1a47`.

`tests/probes/runner.sh` exercises actual Docker cgroup-v2 memory/swap/PID limits and no-network startup, network namespace creation, a kernel WireGuard device moved into that namespace, nftables application, cross-directory rename and directory fsync, GTK/VTE construction under Xvfb, and transient systemd service/cgroup cleanup. It uses unique test-owned names and refuses non-GitHub-Actions execution. These are hosted Ubuntu results, not owner-host evidence for G1.

## Public payloads and G8

The public API job of [run 46538093525](https://github.com/Neb963/agy-box/actions/runs/46538093525), source `c47d3df6eea6628fb75433685608cf545aef5340`, captured both endpoints without account credentials. That overall run failed in the separate PTY job; public capture itself passed. Artifact `15434512495` was downloaded and its payload/provenance hashes inspected.

The frozen files in `tests/fixtures/mullvad/` retain actual captured data, not guessed schemas. `provenance.json` records source URLs, UTC timestamps, exact source commit, raw/stored hashes, artifact ID and the reduction applied to the catalog. Public capture uses verified TLS, fixed HTTPS URLs, no proxy or redirect, a five-MiB body limit and a ten-second total deadline. Refreshing live evidence must not silently replace the frozen fixture.

The relay payload has top-level `locations` and `wireguard` objects. The latter contains 559 relay records in the complete capture, `port_ranges`, `ipv4_gateway` and `ipv6_gateway`. The reduced fixture retains the first two complete relay records, their referenced location, and all port/gateway metadata. Each relay supplies its hostname, active flag, location key, ingress IPv4/IPv6 addresses and public key, plus other public metadata.

The observed port ranges are:

```json
[[53,53],[123,123],[4000,33433],[33565,51820],[52001,60000]]
```

Port 51820 is therefore supported by this captured catalog; it is not inferred from a generic WireGuard convention. A future parser must still validate the current catalog, key lengths, field types, address syntax, supported port choice, uniqueness and freshness as specified. Fixture integrity tests are not the P2 production parser.

The connection-check response was captured **off VPN**: `mullvad_exit_ip` is false, and no relay-hostname field is present. Runner IP/location/organization values were sanitized before storage. This fixture supports rejection of a non-VPN response, not acceptance of a selected relay. There is deliberately no fabricated positive response. Positive selected-relay identity, provider DNS behavior and simultaneous live shared-key tunnels remain owner-authorized live evidence; fail closed when the required identity cannot be established.

## Native headless keyring

The native keyring checks passed in jobs `142269334402` and `142271294210` of runs [46538093525](https://github.com/Neb963/agy-box/actions/runs/46538093525) and [46538634850](https://github.com/Neb963/agy-box/actions/runs/46538634850). Both overall runs failed later in terminal detach, so neither is full-suite success.

Observed fixture packages: gnome-keyring `46.1-2ubuntu0.2`, D-Bus `1.14.10-4ubuntu4.1`, libsecret-tools `0.21.4-1build3`, tmux `3.4-1ubuntu0.2`, sudo `1.9.15p5-3ubuntu5.24.04.4`, and gh `2.45.0-1ubuntu0.3`. The image starts from the digest pinned in `tests/probes/Dockerfile`; package versions and final image ID are emitted by each run.

Two disposable no-network containers receive different random synthetic unlock secrets and canaries through stdin, never environment variables or command arguments. Each test creates a private session bus without DISPLAY, initializes gnome-keyring, verifies an unlocked default collection through the Secret Service interface, and reads a stored value from two independent client processes. Container stop/start preserves the encrypted keyring. A wrong unlock leaves the collection locked and keyring file hashes unchanged; a missing unlock is rejected before invoking the native daemon. Subsequent correct unlock and read still succeed. The other box retains its independent secret.

This is not proof of an AGY login, OAuth refresh, production entrypoint, container rebuild/home-volume behavior, or complete credential isolation. Live native login is explicitly deferred to [the owner procedure](native-login-probe.md).

## Terminal probe

`compatibility.py` uses a real host PTY and the actual `sudo -> docker exec -it -> tmux -> synthetic peer` chain. It checks Unicode I/O, resize propagation, Ctrl-C, detach, reattach to the same process, and final exit. Local driver regressions also check output draining and unsuccessful exits. Local tests do not substitute for the complete chain.

Runs 46538093525 and 46538634850 reached the detach request after I/O, resize and Ctrl-C passed, but the PTY chain did not exit. Keeping the PTY drained while waiting fixed a real driver deadlock case but did not resolve this observed detach failure. Bounded diagnostics in `c05a23990ecd384e488a58f8f747d0d41abcc8b0` showed literal `^Bd` reaching the peer while tmux remained attached. This matches tmux's documented `assume-paste-time` behavior: rapid input bypasses key bindings. The corrected probe separates the keyboard prefix from `d` and observes the prefix key table before sending the second key, without changing tmux defaults. Run 46539891366 verified this correction and the complete detach/reattach/exit path without changing tmux defaults. See the [tmux manual](https://man.openbsd.org/OpenBSD-7.3/tmux.1#assume-paste-time).

Diagnostics in this probe are restricted to the fixed synthetic peer. Never reuse its terminal-tail logging for a provider-login session.
