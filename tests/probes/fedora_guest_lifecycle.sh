#!/bin/bash
# Sourced by fedora_vm.sh. All processes/disks are disposable CI resources.
# launch_guest and ssh_guest belong to the caller; retain the same acceleration
# and disk image on reboot. Do not relaunch after a failed shutdown.
wait_guest() {
  local deadline=$((SECONDS + 600))
  while (( SECONDS < deadline )); do
    kill -0 "$pid" 2>/dev/null || { echo "Fedora VM exited before SSH readiness" >&2; tail -20 qemu.log; return 1; }
    if ssh_guest true; then return 0; fi
    sleep 2
  done
  echo "Fedora VM SSH readiness timed out" >&2
  tail -10 qemu.log
  return 1
}

guest_boot_id() {
  local value
  value=$(ssh_guest 'cat /proc/sys/kernel/random/boot_id') || return 1
  [[ $value =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || return 1
  printf '%s\n' "$value"
}

reboot_guest() {
  local before after rc=0 deadline
  before=$(guest_boot_id) || return 1
  printf 'Reboot checkpoint: old boot=%s\n' "$before"
  ssh_guest 'sudo -n systemctl reboot --no-block' || rc=$?
  # SSH may disconnect during an orderly reboot. Require QEMU's clean exit
  # and a different kernel boot ID independently of that SSH status.
  if [[ $rc != 0 && $rc != 255 ]]; then
    echo "Guest reboot request failed: exit=$rc" >&2
    return 1
  fi
  deadline=$((SECONDS + 300))
  while kill -0 "$pid" 2>/dev/null; do
    if (( SECONDS >= deadline )); then
      echo "Guest reboot did not terminate QEMU (-no-reboot)" >&2
      return 1
    fi
    sleep 2
  done
  if ! wait "$pid"; then
    pid=
    echo "QEMU exited unsuccessfully during reboot" >&2
    tail -20 qemu.log
    return 1
  fi
  pid=
  launch_guest "${guest_accel[@]}" || return 1
  wait_guest || return 1
  after=$(guest_boot_id) || return 1
  if [[ $before == "$after" ]]; then
    echo "Kernel boot identity did not change" >&2
    return 1
  fi
  printf 'Reboot checkpoint: new boot=%s; real kernel boot changed\n' "$after"
}
