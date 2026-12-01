#!/usr/bin/env bash
# Hosted CI only. Creates test-owned resources, never uses owner credentials.
set -Eeuo pipefail
umask 077
if [[ ${GITHUB_ACTIONS:-} != true || ${RUNNER_OS:-} != Linux ]]; then
  echo 'P0 runner probe is restricted to disposable Linux GitHub Actions runners.' >&2
  exit 2
fi
suffix="$(printf '%x' "$$")"
ns="agy-p0-$suffix"
wg="ap0-$suffix"
box="agy-p0-$suffix"
live="agy-box-p0-$suffix-live.service"
bad="agy-box-p0-$suffix-fail.service"
ok="agy-box-p0-$suffix-ok.service"
tmp="$(mktemp -d)"
cleanup() {
  rc=$?
  # Already-removed resources are expected; do not report their absence as a probe failure.
  trap - EXIT ERR
  set +e
  sudo systemctl stop "$live" "$bad" "$ok" >/dev/null 2>&1
  sudo systemctl reset-failed "$live" "$bad" "$ok" >/dev/null 2>&1
  sudo docker rm -f "$box" >/dev/null 2>&1
  sudo ip netns del "$ns" >/dev/null 2>&1
  sudo ip link del "$wg" >/dev/null 2>&1
  rm -rf -- "$tmp"
  exit "$rc"
}
trap cleanup EXIT
trap 'printf "P0 failure at line %s\n" "$LINENO" >&2' ERR
trap 'exit 130' INT
trap 'exit 143' TERM

echo "P0 environment"
printf 'Source commit: %s\n' "${GITHUB_SHA:-unknown}"
uname -srmo
cat /etc/os-release
sudo docker version
sudo systemctl --version
ip -Version
wg --version
nft --version
df -T "$tmp"
test "$(sudo docker info --format '{{.CgroupVersion}}')" = 2

echo "P0 Docker resource and no-network probe"
sudo docker run --rm --name "$box" --network none --memory 128m --memory-swap 128m --pids-limit 32 ubuntu:24.04 \
  sh -ec 'test "$(cat /sys/fs/cgroup/memory.max)" = 134217728
          test "$(cat /sys/fs/cgroup/memory.swap.max)" = 0
          test "$(cat /sys/fs/cgroup/pids.max)" = 32
          test "$(ls /sys/class/net)" = lo'

echo "P0 kernel namespace / WireGuard / nftables probe"
sudo ip netns add "$ns"
sudo ip link add "$wg" type wireguard
sudo ip link set "$wg" netns "$ns"
sudo ip netns exec "$ns" wg show "$wg"
sudo ip netns exec "$ns" nft -f - <<'NFT'
table inet agy_p0 {
  chain input {
    type filter hook input priority 0; policy drop;
    iifname "lo" accept
    ct state established,related accept
  }
}
NFT
sudo ip netns exec "$ns" nft list table inet agy_p0
sudo ip netns del "$ns"
echo "P0 cross-directory rename"
python3 - "$tmp" <<'PY'
import os
from pathlib import Path
import sys
root = Path(sys.argv[1])
source, target = root / "stage", root / "target"
source.mkdir()
target.mkdir()
tree = source / "repo"
tree.mkdir()
(tree / "sentinel").write_text("synthetic")
os.rename(tree, target / "repo")
assert not tree.exists()
assert (target / "repo" / "sentinel").read_text() == "synthetic"
for path in (source, target):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
PY

echo "P0 GTK/VTE under Xvfb"
xvfb-run -a /usr/bin/python3 - <<'PY'
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gtk, Vte
window = Gtk.Window()
terminal = Vte.Terminal()
window.add(terminal)
window.show_all()
assert terminal.get_allow_hyperlink() in (True, False)
window.destroy()
print("GTK/VTE construction OK")
PY

echo "P0 systemd transient service and cgroup cleanup"
wait_state() {
  local unit="$1" property="$2" expected="$3" actual
  for ((i=0;i<50;i++)); do
    actual="$(sudo systemctl show "$unit" -p "$property" --value 2>/dev/null || true)"
    if [[ "$actual" == "$expected" ]]; then return 0; fi
    sleep 0.2
  done
  printf 'Expected %s %s=%s; observed %s\n' "$unit" "$property" "$expected" "$actual" >&2
  return 1
}
sudo systemd-run --unit="$live" --property=Type=exec --property=KillMode=control-group \
  /bin/sh -c 'sleep 120 & wait'
wait_state "$live" ActiveState active
cg="$(sudo systemctl show "$live" -p ControlGroup --value)"
test -n "$cg"
test "$cg" != /
for ((i=0;i<50;i++)); do
  count="$(sudo cat "/sys/fs/cgroup$cg/cgroup.procs" | wc -l)"
  if ((count >= 2)); then break; fi
  sleep 0.2
done
test "$count" -ge 2
sudo systemctl stop "$live"
if [[ -e "/sys/fs/cgroup$cg/cgroup.procs" ]]; then
  test -z "$(sudo cat "/sys/fs/cgroup$cg/cgroup.procs")"
fi
# The short process may exit before systemd-run reports start completion.
# Regardless of CLI exit status, independently require the exact failed
# unit and its expected exit status; a missing or wrong unit still fails.
sudo systemd-run --unit="$bad" --property=Type=exec /bin/false || true
wait_state "$bad" ActiveState failed
test "$(sudo systemctl show "$bad" -p ExecMainStatus --value)" = 1
sudo systemctl reset-failed "$bad"
wait_state "$bad" LoadState not-found
sudo systemd-run --unit="$ok" --property=Type=exec --wait /bin/true
wait_state "$ok" LoadState not-found

echo "P0 runner primitive probes passed. This is not production isolation or live AGY/Mullvad evidence."
