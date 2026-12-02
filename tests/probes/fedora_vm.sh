#!/bin/bash
# Signature-verified, disposable Fedora Cloud guest. No owner credentials or
# host paths are passed through to the guest. This is not KDE acceptance.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
test "$(id -u)" != 0
tmp=$(mktemp -d)
pid=
acl_changed=
cleanup() {
  status=$?
  trap - EXIT ERR
  set +e
  if [[ -n $pid ]]; then kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; fi
  if [[ -n $acl_changed ]]; then sudo setfacl -x "u:$(id -u)" /dev/kvm; fi
  rm -rf -- "$tmp"
  exit "$status"
}
trap cleanup EXIT
if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
  sudo setfacl -m "u:$(id -u):rw" /dev/kvm
  acl_changed=1
fi
python3 tests/probes/fedora_feasibility.py
repo=$(pwd)
source "$repo/tests/probes/fedora_guest_lifecycle.sh"
version=$(git rev-parse HEAD)
staged=$(realpath "${1:?Specify the exact tested candidate artifact directory}")
(cd "$staged" && sha256sum -c "agy-box-$version.tar.gz.sha256")
candidate="$staged/agy-box-$version.tar.gz"
test -s "$candidate"
cd "$tmp"
chmod 0700 .
image=Fedora-Cloud-Base-Generic-43-1.6.x86_64.qcow2
checks=Fedora-Cloud-43-1.6-x86_64-CHECKSUM
# Fedora Project publishes this exact release-key fingerprint at
# https://fedoraproject.org/en/security/ . Only this key can authenticate
# the release checksum, even if the key bundle contains other releases.
fingerprint=C6E7F081CF80E13146676E88829B606631645531
curl_secure() {
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --connect-timeout 15 --max-time 300 --retry 1 "$@"
}
curl_secure https://fedoraproject.org/fedora.gpg -o fedora.gpg
mkdir -m 0700 gnupg
gpg --batch --homedir "$tmp/gnupg" --import fedora.gpg >/dev/null 2>&1
gpg --batch --homedir "$tmp/gnupg" --export "$fingerprint" > fedora43.gpg
test -s fedora43.gpg
gpg --batch --homedir "$tmp/gnupg" --show-keys --with-colons fedora43.gpg | grep -q "$fingerprint"
for origin in \
  https://download.fedoraproject.org/pub/fedora/linux/releases/43/Cloud/x86_64/images \
  https://archives.fedoraproject.org/pub/archive/fedora/linux/releases/43/Cloud/x86_64/images; do
  if curl_secure "$origin/$checks" -o "$checks" &&
     curl_secure "$origin/$image" -o "$image"; then
    break
  fi
  rm -f -- "$checks" "$image"
done
test -s "$checks" && test -s "$image"
gpgv --keyring "$tmp/fedora43.gpg" --output verified-checksums "$checks"
sha256sum --check --ignore-missing verified-checksums
sha256sum "$image"
# Only a verified image is opened by QEMU. Expand its virtual capacity
# and attach a separate empty disk for actual Btrfs tests.
qemu-img resize "$image" 12G
truncate -s 5G btrfs.raw
ssh-keygen -q -t ed25519 -N '' -f "$tmp/guest-key"
{
  printf '#cloud-config\nusers:\n  - default\nssh_pwauth: false\nssh_authorized_keys:\n'
  printf '  - %s\n' "$(cat "$tmp/guest-key.pub")"
} > user-data
printf 'instance-id: agybox-fedora-ci\nlocal-hostname: agybox-fedora-ci\n' > meta-data
cloud-localds seed.iso user-data meta-data
launch_guest() {
  qemu-system-x86_64 "$@" -machine q35 -m 3072 -smp 2 \
    -drive "file=$image,if=virtio,format=qcow2" \
    -drive file=seed.iso,if=virtio,format=raw,readonly=on \
    -drive file=btrfs.raw,if=virtio,format=raw \
    -netdev user,id=net,hostfwd=tcp:127.0.0.1:22222-:22 \
    -device virtio-net-pci,netdev=net -display none -serial file:serial.log \
    -no-reboot >qemu.log 2>&1 &
  pid=$!
}
# A successful KVM_CREATE_VM ioctl does not prove QEMU can create vCPUs.
# If the runner rejects QEMU KVM initialization, try a real emulated
# guest instead of changing host MAC/security or mislabeling a container.
stat -c 'KVM uid=%u gid=%g mode=%a' /dev/kvm
guest_accel=(-accel kvm -cpu host)
launch_guest "${guest_accel[@]}"
sleep 3
if ! kill -0 "$pid" 2>/dev/null; then
  wait "$pid" || :
  pid=
  tail -10 qemu.log
  grep -q 'failed to initialize kvm' qemu.log
  echo "KVM unavailable to QEMU; trying actual TCG guest"
  guest_accel=(-accel tcg,thread=multi -cpu max)
  launch_guest "${guest_accel[@]}"
fi
ssh_guest() {
  ssh -q -T -i "$tmp/guest-key" -p 22222 -o BatchMode=yes \
    -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new \
    -o UserKnownHostsFile="$tmp/known-hosts" -o ConnectTimeout=4 \
    -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
    fedora@127.0.0.1 "$@"
}
wait_guest
ssh_guest 'umask 077; cat > /tmp/agy-candidate.tar.gz' < "$candidate"
copy_fixture() {
  local name
  for name in fedora_install_ci.py pty_driver.py fedora_gui_ci.py fedora_reboot_ci.py fedora_cold_launch_ci.py; do
    ssh_guest "cat > /tmp/$name" < "$repo/tests/integration/$name"
  done
}
copy_fixture
ssh_guest 'sudo -n bash -s' <<'GUEST'
set -euo pipefail
. /etc/os-release
test "$ID" = fedora && test "$VERSION_ID" = 43
test "$(uname -m)" = x86_64
test "$(getenforce)" = Enforcing
echo "PASS: booted Fedora $VERSION_ID x86_64 with SELinux enforcing"
stat -c 'system ancestor %n uid=%u gid=%g mode=%a type=%F' / /opt /var /var/lib /etc /etc/sudoers.d /usr /usr/share
python3 --version
# Only the storage test dependency is installed here. The actual release
# installer must install its own missing Fedora/Docker dependencies.
dnf -y --setopt=install_weak_deps=False install btrfs-progs
# The third virtio disk (vdc) is the empty 5GiB Btrfs fixture.
test "$(blockdev --getsize64 /dev/vdc)" = 5368709120
test -z "$(lsblk -n -o FSTYPE /dev/vdc | tr -d '[:space:]')"
mkfs.btrfs -q /dev/vdc
mkdir /mnt/agybox-btrfs
mount /dev/vdc /mnt/agybox-btrfs
python3 - <<'PY'
import errno
import os
from pathlib import Path
root = Path("/mnt/agybox-btrfs")
(root / "a").mkdir()
(root / "b").mkdir()
(root / "a" / "value").write_text("synthetic")
os.rename(root / "a" / "value", root / "b" / "value")
assert (root / "b" / "value").read_text() == "synthetic"
for path in (root / "a", root / "b"):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    os.fsync(fd)
    os.close(fd)
print("PASS: Btrfs same-domain cross-directory rename and directory fsync")
PY
btrfs subvolume create /mnt/agybox-btrfs/other
python3 - <<'PY'
import errno
import os
from pathlib import Path
root = Path("/mnt/agybox-btrfs")
try:
    os.rename(root / "b" / "value", root / "other" / "value")
except OSError as error:
    assert error.errno == errno.EXDEV, error
else:
    raise AssertionError("unexpected cross-subvolume rename")
print("PASS: Btrfs cross-subvolume rename rejected with EXDEV")
PY
btrfs subvolume delete /mnt/agybox-btrfs/other
rm -r /mnt/agybox-btrfs/a /mnt/agybox-btrfs/b
umount /mnt/agybox-btrfs
mkdir -m 0700 /var/lib/agy-box
mount /dev/vdc /var/lib/agy-box
chmod 0700 /var/lib/agy-box
restorecon /var/lib/agy-box
# Persist only this synthetic test disk's mount across the real guest reboot.
fs_uuid=$(blkid -s UUID -o value /dev/vdc)
[[ $fs_uuid =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]]
if grep -Eq '[[:space:]]/var/lib/agy-box[[:space:]]' /etc/fstab; then
  echo "Unexpected pre-existing fixture fstab entry" >&2
  exit 1
fi
printf 'UUID=%s /var/lib/agy-box btrfs defaults 0 0\n' "$fs_uuid" >> /etc/fstab
systemctl daemon-reload
test "$(findmnt -n -o FSTYPE /var/lib/agy-box)" = btrfs
test "$(getenforce)" = Enforcing
# Extract as the synthetic owner, then run the actual trusted installer.
runuser -u fedora -- mkdir -m 0700 /home/fedora/agy-ci
runuser -u fedora -- mkdir -m 0700 /home/fedora/agy-ci/initial /home/fedora/agy-ci/upgrade
runuser -u fedora -- tar -xzf /tmp/agy-candidate.tar.gz -C /home/fedora/agy-ci/initial
rm -- /tmp/agy-candidate.tar.gz
# The fixture imports installed release modules for inspection. Do not
# generate __pycache__ inside the flat, immutable application package.
python3 -B -u /tmp/fedora_install_ci.py
python3 -B -u /tmp/fedora_reboot_ci.py prepare
test "$(getenforce)" = Enforcing
GUEST
reboot_guest
# /tmp may have been cleaned during boot; copy the same tracked test files.
copy_fixture
ssh_guest 'sudo -n bash -s' <<'POSTBOOT'
set -euo pipefail
test "$(getenforce)" = Enforcing
test "$(findmnt -n -o FSTYPE /var/lib/agy-box)" = btrfs
# The installed daemon must become ready without an explicit service start.
ready=
for attempt in $(seq 1 90); do
  if systemctl is-active --quiet docker.service &&
     timeout 10 /usr/bin/docker --host unix:///var/run/docker.sock version --format '{{.Server.Version}}'; then
    ready=1
    break
  fi
  sleep 2
done
if [[ -z $ready ]]; then
  systemctl show docker.service --property=LoadState,ActiveState,SubState,Result,ExecMainStatus
  exit 1
fi
python3 -B -u /tmp/fedora_reboot_ci.py verify
test "$(getenforce)" = Enforcing
echo "PASS: disposable Fedora installer, enforcing SELinux/Btrfs, installed GTK/VTE and real reboot; not owner KDE acceptance"
POSTBOOT
