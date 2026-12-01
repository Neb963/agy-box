# Owner acceptance (P11b)

Status: **not executed**. The following is a local, explicitly authorized acceptance procedure for the exact automated candidate. CI uses synthetic identities; it does not authorize access to your accounts or changes to your workstation.

## 1. Verify and install the candidate

Use the verified workflow artifact named `agy-box-automated-candidate-<commit>` from a successful full CI run. Check that the Fedora guest job and all other required jobs passed, including the candidate-archive job. Confirm that `verification.txt` identifies that commit and run. An artifact is an acceptance candidate, not an approved production release. The complete archive includes the tested Ubuntu image; source-only archives are deliberately rejected. All approved features are present without development feature flags. Normal network/authentication, confirmation and recovery prerequisites still apply.

In the directory containing the extracted workflow artifact, verify its archive checksum before unpacking. Replace the placeholder with the full 40-character commit from the verified run:

```sh
commit='<full commit SHA>'
sha256sum -c "agy-box-$commit.tar.gz.sha256"
tar -xzf "agy-box-$commit.tar.gz"
cd "agy-box-$commit"
```

Stop if verification fails. Do not run a different or unverified archive. Use the approved Fedora 43 KDE x86-64 host with SELinux enforcing. Review [the host baseline](host-baseline.md). The initial host report described the existing storage ancestor, not the final mount or its rename domain.

When you explicitly authorize installation on that host, run:

```sh
sudo ./install.sh
```

Open agy-box from the KDE application menu. Wait for startup checks. Confirm that mutations and terminal attachment are available only when the checks succeed. If startup fails, preserve the data, use Operations or Retry startup as appropriate, and record the stable error code.

Read-only checks after installation:

```sh
getenforce
findmnt -T /var/lib/agy-box -o TARGET,SOURCE,FSTYPE,OPTIONS
/opt/agy-box/agy-box doctor
```

Keep the diagnostic output local. Verify the actual storage layout, compatibility of the existing Docker daemon, and unchanged host VPN/default routes and unrelated containers. Do not weaken SELinux, modify daemon settings, add the owner to the Docker group, or bypass an installer rejection. The installer requires root-owned system ancestor directories without group/other write permission. If it rejects a path, review its reported ownership and mode with your host administrator; the installer does not change system ancestor permissions. The disposable Cloud CI fixture needed its own root directory hardened, which is not evidence about your KDE host.

## 2. Exercise authorized networking and identity

Use disposable test boxes and a non-sensitive test repository. Do not use a work repository or real private conversation content as a fixture.

1. In Settings, import the existing approved Mullvad WireGuard device configuration locally. Never share the configuration, key, account number or authentication material in chat, Git, issues or CI.
2. Create boxes A and B with different active relay hostnames. Start both, use Check relay, and confirm the observed exit/relay agrees with the selected relay and that both boxes work concurrently. Check that a duplicate peer reservation is rejected. Record pass/fail and redacted relay observations; no handshake-only success.
3. Confirm authorized GitHub access in one clean box using the native flow specified in AUTH-01: `gh auth login --hostname github.com --git-protocol https --insecure-storage`. Use a reusable, appropriately scoped credential, not a rotating refresh-token credential. Follow only the documented interactive native flow. Do not print tokens or inspect the credential file's contents.
4. Confirm the login, explicitly approve capture of the native-generated file and author identity in Settings, then distribute to B. Verify authorized access to the dedicated test repository in each box. Keep the credential file and all login output private. Do not use `gh auth logout` merely to reset the fixture; it may revoke a shared credential.

If the provider does not authorize the intended workflow or native login fails, record the relevant gate as blocked. Do not substitute token extraction, host-profile copying or automation.

## 3. Exercise the real desktop and persistence

In A, use the normal shell and AGY terminal controls. Verify keyboard/mouse navigation, paste, Unicode, resizing, Ctrl-C, detach/reattach and selection of the intended box. Verify that another box's terminal or files do not change. Install AGY only through the explicitly confirmed in-box Install / update AGY action. Record the native CLI version.

Follow [the native login procedure](native-login-probe.md) for authorized native AGY login, second attachment and stop/start persistence. Use the normal native UI only; no automated prompts. Verify home and workspace persistence. Where authorized, test Rebuild on a disposable box with a harmless system package and private data: the package is lost as confirmed, while home and workspace are retained. Do not perform destructive tests on an existing account keyring.

## 4. Exercise independent transfers and recovery

Create a small synthetic Git repository in A with a commit, staged change, untracked file and ignored file. Use the Files view to copy it to B and verify the working tree and Git state. Create a conflict deliberately using only disposable data; exercise skip/replace and Restore from history. Use both keyboard and mouse selection. Check that unrelated files, credentials and conversation state remain unchanged.

Exercise multi-destination copy and retained-snapshot retry with a third disposable box C where needed. Verify A-to-B-to-C-to-A round-trip fidelity. Exercise hidden files, rename/delete/restore and owner-file Import/Export; use a new host export destination. Never purge the only copy of data. Check Operations for independent results and ensure failed or busy targets do not invalidate successful destinations.

Create a non-sensitive native AGY conversation manually in A. In Conversations:

- Copy AGY MD to B, inspect the Markdown at the displayed handoff path and verify chronological content and the stated completeness. Start a separate native conversation and explicitly reference the file; do not mistake a Markdown handoff for native Resume.
- Copy the same native conversation to B using the independent native copy action. Choose the corresponding workspace for Resume. Confirm manually that the original history and conversation ID are present; a successful copy or launch is not sufficient evidence.
- Transfer the selected native conversation back to A and verify native Resume there. Compare unrelated conversations, test repository state and destination credentials without exposing their contents. Record a fresh-session mismatch, failed launch or unavailable layout as a failed or blocked native-resume gate, retaining the data and Markdown fallback.

## 5. Exercise failure and recovery without changing host networking

Stop an application-managed tunnel through the manager, and verify offline behavior and no external connectivity in the affected box. Confirm that B's independent tunnel and the host's routes and VPN remain unchanged. Reconnect explicitly and verify the selected relay again. Do not disable host protection or modify host interfaces. Do not inject a crash into real data; CI covers fault injection using synthetic fixtures.

Close and reopen the manager; inspect startup reconciliation and Operations. A recovered box remains stopped until explicit Start. Test reinstall with the same verified archive after all workers and GUI sessions settle; verify retained settings/data. Exercise a real reboot only with separate owner authorization and after saving work, then verify fail-closed startup and retained state. Do not represent Docker daemon restart as reboot.

For rollback to an already verified prior installed version, close the GUI, settle operations and use `sudo ./install.sh --rollback`. Uninstall uses `sudo ./install.sh --uninstall` and retains boxes/data. Do not remove retained data or unrelated resources as part of acceptance.

## 6. Record and assess

Record the exact source commit, CI run/attempt, installed image digest, Fedora/KDE and native CLI versions, local date, final filesystem type and any relevant non-sensitive configuration. Mark each check Pass, Fail, Blocked or Not run; do not mark a skipped check as Pass.

| Gate | Result | Redacted evidence or stable error |
|---|---|---|
| Installer, clean desktop, first launch, reinstall/rollback | Not run | |
| Actual enforcing SELinux, Btrfs placement, isolation and persistence | Not run | |
| Selected-relay observation, distinct concurrent peers, failure isolation (G2/G8) | Not run | |
| Native authorized GitHub capture and distribution | Not run | |
| Real desktop VTE interaction and owner file/transfer controls (G7) | Not run | |
| Native AGY login, persistence and independent sessions (G5) | Not run | |
| Actual Markdown layout and handoff (G4) | Not run | |
| Native copy and confirmed interactive Resume in both directions (G4) | Not run | |
| Explicitly authorized reboot and post-boot recovery | Not run | |

For a failure, use Diagnostics to preview a local bundle and, only if desired, save the ZIP to a new local file. Review it before sharing. Record only sanitized evidence, the operation ID and error code. Never include credentials, URLs with authentication material, raw terminal output, account identifiers or private conversation content.

Acceptance requires the applicable release gates in SPEC.md, not a count of passing synthetic tests. Leave failed, blocked and unexecuted gates open. No production release is approved until their disposition is confirmed against the contract.
