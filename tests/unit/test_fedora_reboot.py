"""Test the reboot fixture's evidence checks without claiming a real reboot."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

root = Path(__file__).resolve().parents[1] / 'integration'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, root / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fixture = load('fedora_install_ci', 'fedora_install_ci.py')
with patch.dict('sys.modules', {'fedora_install_ci': fixture}):
    reboot = load('fedora_reboot_ci', 'fedora_reboot_ci.py')


class RebootEvidenceTests(unittest.TestCase):
    def test_requires_changed_boot_and_unchanged_persistent_identity(self):
        before = {'boot': 'old', 'image': 'image', 'boxes': [['a', 'container']],
                  'filesystem': 'uuid', 'unlock_hashes': {'a': 'hash'}, 'lock_inode': 7}
        after = dict(before, boot='new')
        reboot.require_same_data(before, after)
        with self.assertRaisesRegex(AssertionError, 'No actual kernel reboot'):
            reboot.require_same_data(before, before)
        for key in before.keys() - {'boot'}:
            with self.subTest(key=key), self.assertRaisesRegex(AssertionError, 'Reboot changed ' + key):
                reboot.require_same_data(before, dict(after, **{key: None}))
        with self.assertRaises(AssertionError):
            reboot.require_same_data(before, {'boot': 'new'})

    def test_boot_id_format(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'boot'
            with patch.object(reboot, 'BOOT_ID', path):
                path.write_text('12345678-1234-1234-1234-123456789abc\n')
                self.assertEqual(reboot.boot_id(), '12345678-1234-1234-1234-123456789abc')
                for value in ('', 'not-a-boot-id', 'A'*36):
                    path.write_text(value)
                    with self.assertRaises(AssertionError):
                        reboot.boot_id()

    def test_marker_and_native_keyring_checks_fail_independently(self):
        values = dict(zip(reboot.MARKERS, reboot.VALUES))
        box = SimpleNamespace(container='synthetic')
        def read(box, command, path):
            self.assertEqual(command, '/bin/cat')
            return SimpleNamespace(stdout=values[path])
        with patch.object(reboot, 'box_exec', side_effect=read), \
             patch.object(reboot, 'keyring', return_value=SimpleNamespace(stdout=reboot.CANARY+'\n')) as secret:
            reboot.verify_markers(box)
            secret.assert_called_once_with(box, 'lookup', 'agybox-ci', 'reboot')
            for path in values:
                previous = values[path]
                values[path] = 'changed'
                with self.subTest(path=path), self.assertRaisesRegex(AssertionError, 'Reboot marker mismatch'):
                    reboot.verify_markers(box)
                values[path] = previous
            secret.return_value = SimpleNamespace(stdout='wrong')
            with self.assertRaisesRegex(AssertionError, 'Native keyring canary mismatch'):
                reboot.verify_markers(box)


class RebootDriverTests(unittest.TestCase):
    def test_reboot_driver_accepts_only_clean_exit_and_new_boot(self):
        import subprocess
        script = root.parent / 'probes' / 'fedora_guest_lifecycle.sh'
        mock = r'''
set -euo pipefail
source "$1"
old=11111111-1111-1111-1111-111111111111
new=22222222-2222-2222-2222-222222222222
boot=$old
case $2 in
  unchanged) new=$old ;;
  bad-request|bad-exit|success) ;;
  *) exit 90 ;;
esac
ssh_guest() {
  case "$1" in
    'cat /proc/sys/kernel/random/boot_id') printf '%s\n' "$boot" ;;
    'sudo -n systemctl reboot --no-block')
      [[ $mode == bad-request ]] && return 9
      return 255 ;;
    *) return 90 ;;
  esac
}
mode=$2
'''
        mock += r'''
launch_guest() {
  [[ "$*" == '-accel tcg -cpu max' ]] || return 90
  boot=$new
  command sleep 30 & pid=$!
}
wait_guest() { kill -0 "$pid"; }
sleep() { command sleep .02; }
guest_accel=(-accel tcg -cpu max)
if [[ $mode == bad-exit ]]; then
  (exit 7) & pid=$!
else
  command sleep .03 & pid=$!
fi
trap 'if [[ -n $pid ]]; then kill "$pid" 2>/dev/null || :; wait "$pid" 2>/dev/null || :; fi' EXIT
reboot_guest
'''
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'qemu.log').touch()
            for mode, expected in (('success', 0), ('unchanged', 1), ('bad-request', 1), ('bad-exit', 1)):
                with self.subTest(mode=mode):
                    result = subprocess.run(['bash', '-c', mock, 'reboot-test', str(script), mode],
                                            cwd=directory, capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                    self.assertEqual('real kernel boot changed' in result.stdout, expected == 0)
