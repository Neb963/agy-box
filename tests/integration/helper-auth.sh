#!/bin/bash
# Disposable GitHub-hosted Ubuntu runner only. No production host mutation.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ $(id -u) == 0 ]]
root=/opt/agy-box
data=/var/lib/agy-box
rule=/etc/sudoers.d/90-agy-box-ci
owner=agyboxcitest
iolog=/var/log/agybox-ci-iolog
fixture=/var/tmp/agybox-ci-control
for path in "$root" "$data" "$rule" "$iolog" "$fixture"; do
  [[ ! -e $path && ! -L $path ]] || { echo "Unexpected existing fixture: $path" >&2; exit 1; }
done
! id "$owner" >/dev/null 2>&1
runner_rule=/etc/sudoers.d/runner
runner_mode=
opt_mode=
poison=
cleanup() {
  status=$?
  trap - EXIT ERR
  set +e
  if [[ -n $runner_mode ]]; then chmod "$runner_mode" "$runner_rule"; fi
  if [[ -n $poison ]]; then rm -rf -- "$poison"; fi
  rm -f -- "$rule" "$fixture"
  userdel "$owner"
  rm -rf -- "$root" "$data" "$iolog"
  if [[ -n $opt_mode ]]; then chmod "$opt_mode" /opt; fi
  exit "$status"
}
trap cleanup EXIT
# GitHub's disposable image also ships /opt mode 0777. The production
# helper must reject this ancestor; make this test's fixed executable
# safe before creating it or authorizing it, and restore the fixture.
[[ -d /opt && ! -L /opt && $(stat -c '%u:%g' /opt) == 0:0 ]]
opt_mode=$(stat -c '%a' /opt)
chmod 0755 /opt
# The hosted runner image has shipped this file as 0644. Correct that
# pre-existing fixture defect only on this disposable VM; do not relax
# visudo's ownership/mode checks or alter its policy.
if [[ -f $runner_rule && ! -L $runner_rule && $(stat -c '%u:%g' "$runner_rule") == 0:0 ]]; then
  runner_mode=$(stat -c '%a' "$runner_rule")
  chmod 0440 "$runner_rule"
fi
useradd --no-create-home --shell /bin/bash "$owner"
uid=$(id -u "$owner")
install -d -m 0755 "$root" "$root/releases" "$root/releases/test" "$root/releases/test/agybox"
install -m 0644 agybox/*.py "$root/releases/test/agybox/"
install -m 0755 bin/agy-box-helper "$root/helper"
install -m 0644 /dev/null "$root/upgrade.lock"
printf '%s\n' "$uid" > "$root/owner.uid"
chmod 0644 "$root/owner.uid"
ln -s releases/test "$root/active"
install -d -m 0700 "$iolog"
printf 'synthetic-control\n' > "$fixture"
chmod 0644 "$fixture"
cat > "$rule" <<EOF
Defaults:$owner use_pty,log_input,log_output,iolog_dir=$iolog
$owner ALL=(root) NOPASSWD: NOSETENV: NOLOG_INPUT: NOLOG_OUTPUT: $root/helper
$owner ALL=(root) NOPASSWD: NOSETENV: /usr/bin/cat $fixture
EOF
chmod 0440 "$rule"
visudo -c
sudo -l -U "$owner"
# Actual logging enabled for the positive control. Never inspect or print raw logs.
runuser -u "$owner" -- sudo -n /usr/bin/cat "$fixture" | grep -qx synthetic-control
test -n "$(find "$iolog" -type f -name log.json -print -quit)"
before=$(find "$iolog" -type f -print0 | sort -z | xargs -0 -r sha256sum | sha256sum)
# Inspect only fixed synthetic install paths; do not inspect arbitrary files.
stat -c "%n uid=%u gid=%g mode=%a links=%h type=%F" / /opt "$root" "$root/releases" "$root/releases/test" "$root/releases/test/agybox" "$root/releases/test/agybox/"*.py "$root/owner.uid" "$root/upgrade.lock" "$root/active"
# Seed a synthetic output canary via the trusted Python module, not the helper.
runuser -u "$owner" -- sudo -n "$root/helper" status | python3 -c 'import json,sys; assert json.load(sys.stdin)["ok"]'
PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY'
import os
from pathlib import Path
from agybox.locking import admission_lock, box_locks
from agybox.model import Box, new_id
from agybox.state import State
os.umask(0o077)
root = Path("/var/lib/agy-box")
box = Box(new_id(), "synthetic-output-canary", "se-sto-wg-001")
with State.open(root) as state:
    with box_locks(root / "locks", [box.id]), admission_lock(root / "locks"):
        state.register_box(box)
PY
# Attempt to poison imports and cwd, then exercise both I/O tags.
poison=$(mktemp -d)
chmod 0755 "$poison"
printf 'raise RuntimeError("untrusted import")\n' > "$poison/json.py"
(
  cd "$poison"
  printf 'synthetic-input-canary\n' | runuser -u "$owner" -- env PYTHONPATH="$poison" PATH="$poison:/usr/bin" sudo -n "$root/helper" list
) | python3 -c 'import json,sys; assert json.load(sys.stdin)["result"]["boxes"][0]["name"] == "synthetic-output-canary"'
rm -rf -- "$poison"
poison=
after=$(find "$iolog" -type f -print0 | sort -z | xargs -0 -r sha256sum | sha256sum)
[[ $before == "$after" ]]
if runuser -u "$owner" -- sudo -n /usr/bin/id >/dev/null 2>&1; then
  echo "Unexpected unrelated root execution" >&2; exit 1
fi
if runuser -u "$owner" -- "$root/helper" status >/dev/null 2>&1; then
  echo "Unexpected direct unprivileged helper execution" >&2; exit 1
fi
if runuser -u "$owner" -- sudo -n "$root/helper" exec /bin/sh >/dev/null 2>&1; then
  echo "Unexpected arbitrary command acceptance" >&2; exit 1
fi
# A real exclusive lifetime lock must reject helper launch promptly.
(
  flock -x 9
  if timeout 3 runuser -u "$owner" -- sudo -n "$root/helper" status > /dev/null 2>"$data/busy"; then
    echo "Unexpected helper acquisition" >&2; exit 1
  fi
  grep -q UPDATE_BUSY "$data/busy"
) 9<"$root/upgrade.lock"
echo "PASS: installed helper owner authorization, isolated imports, lifetime lock, sudo I/O tags and unrelated-command denial"
