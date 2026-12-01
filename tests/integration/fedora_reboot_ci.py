"""Two-phase actual reboot test, only inside the disposable Fedora VM."""
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import time

import fedora_install_ci as ci

SNAPSHOT = Path('/root/agybox-ci-reboot.json')
BOOT_ID = Path('/proc/sys/kernel/random/boot_id')
CANARY = 'synthetic-reboot-keyring'
MARKERS = ('/workspace/agy-ci-vte', '/workspace/agy-ci-reboot',
           '/home/agy/agy-ci-reboot', '/opt/agy-ci-reboot')
VALUES = ('synthetic-vte', 'workspace', 'home', 'writable-layer')


def require_guest():
    assert sys.dont_write_bytecode and os.geteuid() == 0
    assert socket.gethostname() == 'agybox-fedora-ci'
    assert Path('/sys/fs/selinux/enforce').read_text().strip() == '1'
    assert ci.command('/usr/bin/findmnt', '-n', '-o', 'FSTYPE', ci.DATA).stdout.strip() == 'btrfs'
    ci.assert_flat_package()
    sys.path.insert(0, str((ci.BASE / 'active').resolve()))


def boot_id():
    value = BOOT_ID.read_text().strip()
    assert re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value)
    return value


def setting(name):
    with sqlite3.connect(ci.DATA / 'state.sqlite') as connection:
        row = connection.execute('SELECT value FROM settings WHERE key=?', (name,)).fetchone()
    return row[0] if row else None


def snapshot_data(a, b):
    return {'boot': boot_id(), 'image': ci.registered_image(),
            'boxes': [list(row) for row in ci.state_data()], 'a': a, 'b': b,
            'unlock_hashes': {value: ci.digest(ci.DATA / 'secrets' / ('keyring-' + value)) for value in (a, b)},
            'filesystem': ci.command('/usr/bin/findmnt', '-n', '-o', 'UUID', ci.DATA).stdout.strip(),
            'active': ci.active(), 'lock_inode': (ci.BASE / 'upgrade.lock').stat().st_ino,
            'unrelated': ci.docker('inspect', '--format', '{{.Id}} {{.State.Status}}',
                                   'agybox-fedora-unrelated-fixture').stdout.strip()}


def require_same_data(before, after):
    assert before.keys() == after.keys()
    assert before['boot'] != after['boot'], 'No actual kernel reboot observed'
    for name in before.keys() - {'boot'}:
        assert before[name] == after[name], 'Reboot changed ' + name


def box_exec(box, *args, data=None):
    return ci.docker('exec', '-i', '--user', '1000:1000', box.container, *args, data=data)


def keyring(box, *args, data=None):
    return ci.docker('exec', '-i', '--user', '1000:1000',
                     '-e', 'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/agy-box/bus',
                     '-e', 'XDG_RUNTIME_DIR=/run/agy-box', box.container,
                     '/usr/bin/secret-tool', *args, data=data)


def verify_markers(box):
    for path, expected in zip(MARKERS, VALUES):
        assert box_exec(box, '/bin/cat', path).stdout == expected, 'Reboot marker mismatch: ' + path
    assert keyring(box, 'lookup', 'agybox-ci', 'reboot').stdout.strip() == CANARY, 'Native keyring canary mismatch'


def prepare():
    from agybox.state import State
    from agybox.runtime import inspect_managed, STOPPED
    from agybox.network_lifecycle import verify_offline
    assert not SNAPSHOT.exists()
    with State.open(ci.DATA) as state:
        boxes = {box.name: box for box in state.boxes()}
        assert set(boxes) == {'Fedora A', 'Fedora B'}
        a, b = boxes['Fedora A'], boxes['Fedora B']
        assert all(inspect_managed(box) in STOPPED for box in (a, b))
    # Test-only display infrastructure is installed after production install.
    ci.command('/usr/bin/dnf', '-y', '--setopt=install_weak_deps=False', 'install',
               'xorg-x11-server-Xvfb', 'xorg-x11-xauth', 'dbus-daemon', 'dejavu-sans-mono-fonts', timeout=600)
    assert ci.submit('offline-start', {'box': a.id})['authentication'] == 'ready'
    try:
        gui = ci.owner('/usr/bin/xvfb-run', '-a', '/usr/bin/dbus-run-session', '--', '/usr/bin/python3',
                       '-I', '-B', '-u', str(Path(__file__).with_name('fedora_gui_ci.py')), a.id, b.id,
                       check=False, timeout=600)
    except subprocess.TimeoutExpired as error:
        print('Synthetic installed GUI timeout tail:', repr((error.stdout or b'')[-2048:]), flush=True)
        raise
    print(gui.stdout[-8192:], flush=True)
    from agybox.diagnostics import recent
    events, warning = recent(ci.DATA)
    terminal_events = [event for event in events
                       if event["event"] in ("terminal-launch", "terminal-exit") and a.id in event["boxes"]]
    print("Installed GUI terminal diagnostics:", json.dumps(terminal_events[-8:]), flush=True)
    print("Diagnostic warning:", warning, flush=True)
    if gui.returncode:
        print('Synthetic installed GUI stderr:', repr(gui.stderr[-2048:]), flush=True)
        raise AssertionError(f'Installed GUI failed: exit={gui.returncode}')
    # Canaries cover all three persistence domains plus the actual secret service.
    box_exec(a, '/bin/sh', '-c', "printf workspace > /workspace/agy-ci-reboot; printf home > /home/agy/agy-ci-reboot")
    box_exec(a, '/usr/bin/sudo', '-n', '/bin/sh', '-c', 'printf writable-layer > /opt/agy-ci-reboot')
    keyring(a, 'store', '--label=synthetic-reboot', 'agybox-ci', 'reboot', data=CANARY)
    verify_markers(a)
    with State.open(ci.DATA) as state:
        verify_offline(ci.DATA, state, a)
        assert state.pending_count() == 0
        assert setting('offline:' + a.id) == a.container + ':' + boot_id()
    before = snapshot_data(a.id, b.id)
    assert before['filesystem'] and before['boot'] in setting('startup-ready')
    fd = os.open(SNAPSHOT, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(before, stream)
        stream.flush()
        os.fsync(stream.fileno())
    print('PASS: installed GUI and persistent synthetic data prepared; real reboot with running offline box', flush=True)


def verify():
    from agybox.state import State
    from agybox.runtime import inspect_managed, STOPPED, verify_mount_contexts
    from agybox.network_lifecycle import verify_offline
    from agybox.supervisor import quiescent
    before = json.loads(SNAPSHOT.read_text())
    a, b = before['a'], before['b']
    require_same_data(before, snapshot_data(a, b))
    assert before['boot'] in setting('startup-ready')
    denied = ci.helper('submit', data={'command': 'stop', 'parameters': {'box': a}}, check=False)
    assert denied.get('code') == 'STARTUP_REQUIRED', denied
    assert ci.helper('status')['pending_operations'] == 0
    print('PASS: changed kernel boot ID and stale startup readiness rejected before mutation', flush=True)
    with State.open(ci.DATA) as state:
        assert all(inspect_managed(box) in STOPPED for box in state.boxes()), 'Box restarted automatically'
        assert setting('offline:' + a) is not None
    result = ci.helper('startup')
    queued = result['runtime_reconciliation']
    assert len(queued) == 1 and queued[0]['box'] == a and 'operation' in queued[0], queued
    op = queued[0]['operation']
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        status = ci.helper('operation-status', op)['status']
        if status in ('committed', 'failed', 'rolled_back', 'recovery_required') and quiescent(op):
            assert status == 'committed', f'Boot recovery {op}: {status}'
            break
        time.sleep(1)
    else:
        raise AssertionError(f'Boot recovery timeout: {op}')
    print('Boot recovery checkpoint: operation=' + op + '; status=committed; cgroup=quiescent', flush=True)
    with State.open(ci.DATA) as state:
        assert state.pending_count() == 0
        for table in ('runtime_reservations', 'relay_reservations', 'network_resources'):
            assert state.connection.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0] == 0, table
        assert setting('offline:' + a) is None and setting('offline:' + b) is None
        assert all(inspect_managed(box) in STOPPED for box in state.boxes())
        box = state.get_box(a)
    assert boot_id() in setting('startup-ready')
    assert ci.submit('offline-start', {'box': a})['authentication'] == 'ready'
    with State.open(ci.DATA) as state:
        verify_offline(ci.DATA, state, box)
        verify_mount_contexts(ci.DATA, box, running=True)
        assert inspect_managed(state.get_box(b)) in STOPPED
    verify_markers(box)
    ci.submit('stop', {'box': a})
    require_same_data(before, snapshot_data(a, b))
    ci.assert_flat_package()
    SNAPSHOT.unlink()
    print('PASS: real reboot retained workspace/home/writable layer/keyring, stopped boxes, reconciled stale reservation, explicit isolated restart', flush=True)


if __name__ == '__main__':
    require_guest()
    assert sys.argv[1:] in (['prepare'], ['verify'])
    (prepare if sys.argv[1] == 'prepare' else verify)()
