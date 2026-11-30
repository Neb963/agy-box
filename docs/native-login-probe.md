# Owner-local native login acceptance (G5)

Status: **not executed**. Synthetic Secret Service tests are not a native AGY login result. This procedure is for an explicitly authorized owner session, not CI, and does not authorize account access or host changes by an implementation agent.

## Prerequisites

Use a dedicated disposable test box with the approved persistent home, one private D-Bus/keyring service per box boot, a private per-box unlock secret, and verified fail-closed VPN networking. The production lifecycle and networking do not exist at P0, so this runbook does not claim to provision that environment. Finish and verify those prerequisites before running the live test. The no-network CI fixture cannot perform provider login.

The box must not receive the host home, host D-Bus/display/audio/SSH-agent sockets, Docker socket, host network, or credentials copied from another identity. Install the native AGY CLI only through the owner-approved image/install process, as the intended box user. Do not install or update software on the owner host merely to run this probe. Keep the account and network authorization explicit.

Use the box's normal interactive terminal attachment, not the CI probe's terminal recorder. Do not enable shell tracing, terminal capture, debug logging, or automated screenshots. Never pass an unlock secret or provider code through command arguments, environment variables, chat, CI, issues, or Git. Use only the approved private stdin/descriptor unlock path. Existing encrypted keyring data with a missing or wrong secret must fail without deletion, recreation or password reset.

## Check the session before login

Inside the prepared test box, as the intended non-root user, run:

```sh
id -u
printf 'HOME=%s\n' "$HOME"
command -v agy
agy --version
```

Record the non-sensitive version and confirm the expected user/home. Check the private Secret Service without listing items or reading credentials:

```sh
python3 - <<'PY'
import os
import dbus
assert os.geteuid() != 0, "Use the intended box user"
assert not any(os.environ.get(k) for k in ("DISPLAY", "WAYLAND_DISPLAY", "SSH_AUTH_SOCK")), "Unexpected forwarded socket environment"
address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
assert address.startswith("unix:path="), "Expected the box's private Unix session bus"
bus = dbus.bus.BusConnection(address)
assert bus.name_has_owner("org.freedesktop.secrets"), "Private keyring is not running"
service = dbus.Interface(bus.get_object("org.freedesktop.secrets", "/org/freedesktop/secrets"), "org.freedesktop.Secret.Service")
alias = str(service.ReadAlias("default", timeout=5))
assert alias != "/", "Default collection missing"
properties = dbus.Interface(bus.get_object("org.freedesktop.secrets", alias), "org.freedesktop.DBus.Properties")
assert not bool(properties.Get("org.freedesktop.Secret.Collection", "Locked", timeout=5)), "Default collection locked"
bus.close()
print("Default collection is present and unlocked; no secrets were read")
PY
```

A Unix address alone does not prove isolation; the prerequisite namespace/mount checks must already have established that this is the box's bus, not a forwarded host bus. Do not start a new bus for each terminal attachment.

## Exercise the native flow

Run `agy` manually. Follow only the flow offered by the installed CLI. Current [official authentication documentation](https://antigravity.google/docs/install?tab=cli) distinguishes native keyring reuse from first-login browser flow and a separately detected remote SSH flow. That documentation does not establish that a normal no-display Docker terminal offers the required manual flow.

If the installed CLI cannot complete login in the approved environment, record G5 as blocked. Do not fake SSH variables, invent an undocumented headless-login flag, add a callback proxy, forward host display/D-Bus, replace account login with API-key/ADC authentication, or automate AGY to make the test appear successful.

When the native CLI itself offers a supported authorization URL/code flow, the owner handles the browser and any code directly. Nothing is copied into the implementation conversation. Confirm the native CLI reports the intended authorized session. Do not start a task that modifies a real repository just to demonstrate authentication.

## Verify persistence and independence

Close or detach the first terminal, then attach a second terminal to the same running box. Repeat the readiness check and launch `agy` manually. Confirm it uses the same authenticated session without creating another D-Bus/keyring service or requiring a new login.

Stop/start the test box through the verified lifecycle path, preserving its home and original unlock secret. Re-establish and verify fail-closed VPN connectivity before opening AGY. Repeat the readiness check and manual launch. Native session reuse after this restart, not merely a successful `secret-tool lookup`, is the acceptance result.

At the later image/rebuild phase, repeat after replacing only the container/image while reusing the same managed home and secret. A second isolated box must not silently inherit the first box's identity. Test missing/wrong-secret rejection only with a backed-up, disposable fixture and the approved lifecycle path; do not experiment destructively on the live account keyring. Synthetic non-destructive rejection is already covered separately by CI.

## Record the result

Record the repository commit, image digest, owner-host baseline, native CLI/keyring/D-Bus versions, execution date, and pass/fail/blocked outcome for first login, second attachment, stop/start and later rebuild. Record whether a prompt appeared and a sanitized failure category, not authorization URLs/codes, tokens, account identifiers, keyring contents, provider output, or a terminal transcript.

Keep G5 unresolved until the owner confirms the native behavior. Leave G2/G4/G8 live network, transfer-layout and selected-relay evidence separate. Cleanup affects only the explicitly named disposable test resources; do not revoke credentials, delete retained homes, or touch unrelated boxes without the owner's separate decision.
