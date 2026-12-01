# Project memory (non-authoritative)
- The owner verified one registered Mullvad key with distinct simultaneous exits and native AGY transfer using only the matching conversation database and brain directory. These observations are not integration test results.
- Keep GitHub credential copies local and independent; one manual provisioning step.
- Keep usage/quota monitoring and AGY automation out of scope.
- Owner report confirms Fedora 43 KDE, x86-64, SELinux Enforcing and Btrfs at the existing `/var/lib` ancestor; planned path `/var/lib/agy-box` does not yet exist. See `docs/host-baseline.md` and issue #1. G1 resolved by explicit owner approval of the Fedora-specific normative amendment; the Ubuntu 24.04 box image is independent of the host.
- v0.6 is the owner-approved Fedora amendment to the independently audited v0.5 contract. v0.7 is the owner-approved public repository/CI amendment to conserve CI credits (2026-12-01); all live data and credentials remain local. Use the implementation notes in PLAN.md.
- The real public catalog captured by P0 has `wireguard.port_ranges` including 51820. Its off-VPN connection response has no relay-hostname field. Do not treat that negative fixture as a positive selected-relay schema; see the frozen provenance and `docs/p0-compatibility.md`.

- Owner UID transfers use GNU cp with pinned directory FDs and manifest verification; root-managed transfers retain rsync. Real installed worker evidence is in 46645471349.
- Full Fedora installer verification is distinct from earlier successful enforcing guest primitive tests. The full candidate archive must pass all eight automated jobs; owner live acceptance is separate and mandatory. See todo.md and docs/owner-acceptance.md.

- Operator expressly requires a fully featured, fully enabled test candidate; preserve legitimate fail-closed safety interlocks. Do not ask for partial operator testing. Candidate embeds the exact CI-tested Ubuntu image; the owner no longer builds it on Fedora. Full CI and authorized local acceptance remain distinct.

- Explicit offline state is part of the prior runtime mode. Storage/credential restoration must preserve offline isolation rather than silently starting a VPN. Owner-selected AGY version mismatch is a warning, not a copy feature gate.

- Owner explicitly prefers maximum feasible automated verification on GitHub CI before operator acceptance, including native Fedora userspace/container and real Fedora VM checks. Use bounded relevant runs, not blind retries. Standard hosted public-repository CI remains subject to service limits; no live credentials or owner-host changes in CI.
