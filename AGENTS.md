# agy-box agent instructions

Read SPEC.md, PLAN.md and todo.md from the current GitHub main branch before changing anything. SPEC.md is the approved contract; requirements and isolation boundaries take precedence over implementation convenience. Consult memory.md for local gotchas and ci-guidelines.md before changing CI. Use technical-writing.md for documentation.

- Implement the earliest unfinished phase or subphase. Do not skip dependencies or start P1 while G1 is unresolved.
- Keep the solution single-user, local, minimal and explicit. Reuse Docker, WireGuard, SQLite, GTK/VTE, tmux and systemd as specified; do not introduce alternate stacks, daemons or abstractions without evidence and owner approval where the contract changes.
- Keep host helper arguments narrow, validated and typed. No secrets in repository, logs, fixtures or CI. No changes to host VPN, unrelated containers, or AGY automation.
- Use synthetic CI fixtures and real Linux primitives for isolation and recovery. Run applicable checks; record exact commit, run URL and result. Never claim unexecuted, skipped or failed checks passed. Record explicitly deferred live gates separately.
- Make frequent small commits and push to GitHub. Update todo.md as work progresses, including the exact next action, blockers, and verification state. Do not rely on conversation history or local-only changes.
- Work from current main; use a branch for independent work when needed. Integrate without force pushes or unrelated rewrites. Do not overwrite another agent's changes. Prefer direct commits for isolated single-agent work.
- Fix reproducible defects at the root. Keep tests proportional, deterministic and focused on changed behavior. Do not weaken tests or requirements to obtain green CI.
- Record only non-obvious project-specific context in memory.md; transferable mistakes and lessons in learned.md. Avoid duplicated plans and process paperwork.
- Stop at a real blocker or completed phase. Leave a durable handoff on GitHub. If a phase has an explicitly deferred live test, continue eligible work; never bypass a mandatory gate.
