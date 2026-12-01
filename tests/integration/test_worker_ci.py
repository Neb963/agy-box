"""Actual installed transient worker, parser and independent destination commits."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time
import unittest
from unittest.mock import patch

from agybox.lifecycle import provision_box
from agybox.model import new_id
from agybox.runtime import image_id, start_isolated, stop_container
from agybox.state import State
from agybox import supervisor as sup

BASE = Path("/opt/agy-box")
DATA = Path("/var/lib/agy-box")
REPO = Path(__file__).resolve().parents[2]


def command(*args, check=True, timeout=60):
    return subprocess.run(args, check=check, capture_output=True, text=True, timeout=timeout)


def docker(*args, check=True, timeout=60):
    return command("/usr/bin/docker", "--host", "unix:///var/run/docker.sock",
                   *args, check=check, timeout=timeout)


class WorkerIntegration(unittest.TestCase):
    def setUp(self):
        if (os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"):
            raise RuntimeError("Only the disposable hosted VM may install this fixture.")
        if BASE.exists() or BASE.is_symlink() or DATA.exists() or DATA.is_symlink():
            raise RuntimeError("Refusing to overwrite an existing installation.")
        self.assertFalse(docker("ps", "-aq").stdout.strip())
        self.image = image_id(os.environ["AGYBOX_CI_IMAGE"])
        old = stat.S_IMODE(BASE.parent.stat().st_mode)
        BASE.parent.chmod(0o755)
        self.addCleanup(BASE.parent.chmod, old)
        BASE.mkdir(mode=0o755)
        BASE.chmod(0o755)
        self.addCleanup(shutil.rmtree, BASE)
        DATA.mkdir(mode=0o700)
        self.addCleanup(shutil.rmtree, DATA)
        # mkdir(parents=True) uses the ambient umask for intermediate directories.
        # Mirror the trusted installed release layout explicitly, even under umask 0002.
        releases = BASE / "releases"
        releases.mkdir(mode=0o755)
        releases.chmod(0o755)
        release = releases / "ci"
        release.mkdir(mode=0o755)
        package = release / "agybox"
        package.mkdir(mode=0o755)
        for path in (REPO / "agybox").glob("*.py"):
            shutil.copyfile(path, package / path.name)
            (package / path.name).chmod(0o644)
        (BASE / "active").symlink_to("releases/ci")
        import pwd
        owner = pwd.getpwnam("runner")
        (BASE / "owner.uid").write_text(str(owner.pw_uid) + "\n")
        (BASE / "owner.uid").chmod(0o644)
        (BASE / "upgrade.lock").touch(mode=0o644)
        (BASE / "upgrade.lock").chmod(0o644)
        shutil.copyfile(REPO / "bin/agy-box-worker", BASE / "agy-box-worker")
        (BASE / "agy-box-worker").chmod(0o700)
        # Prove the production guard rejects a group-writable release ancestor.
        releases.chmod(0o775)
        try:
            rejected = command(str(BASE / "agy-box-worker"), check=False)
            self.assertEqual(rejected.returncode, 1, rejected.stderr)
            failure = json.loads(rejected.stderr)
            self.assertEqual(failure["code"], "UNSAFE_INSTALL")
            self.assertIn("at releases", failure["message"])
        finally:
            releases.chmod(0o755)
        probe = command(str(BASE / "agy-box-worker"), check=False)
        self.assertEqual(probe.returncode, 2, probe.stderr)
        self.operations = []
        self.boxes = []
        self.addCleanup(self.cleanup_resources)
        with State.open(DATA) as state, state.transaction():
            state.connection.execute("INSERT INTO settings(key,value) VALUES('image',?)", (self.image,))

    def cleanup_resources(self):
        for operation in reversed(self.operations):
            command("/usr/bin/systemctl", "stop", sup.unit(operation), check=False)
            command("/usr/bin/systemctl", "reset-failed", sup.unit(operation), check=False)
        for value in docker("ps", "-aq", "--no-trunc").stdout.split():
            labels = json.loads(docker("inspect", "--format", "{{json .Config.Labels}}", value).stdout)
            # Disposable empty-at-entry daemon; never remove an unrelated object.
            if any(labels.get("io.agy-box.box-id") == box.id for box in self.boxes) or (
                labels.get("io.agy-box.parser") == "true" and
                labels.get("io.agy-box.operation-id") in self.operations
            ):
                docker("rm", "-f", value, check=False)
        self.assertFalse(docker("ps", "-aq").stdout.strip())

    def box(self, name):
        with State.open(DATA) as state, patch("agybox.lifecycle.require_daemon_compatible"):
            box = provision_box(DATA, state, name, "se-sto-wg-001", self.image, cpus=1)
        self.boxes.append(box)
        return box

    def exec(self, box, *args):
        return docker("exec", "--user", "1000:1000", box.container, *args).stdout

    def root(self, box):
        return DATA / "boxes" / box.id / "workspace"

    def submit(self, name, p):
        with State.open(DATA) as state:
            operation = sup.submit_guarded(DATA, state, {"command": name, "parameters": p})
        return self.wait_operation(operation)

    def wait_operation(self, operation):
        self.operations.append(operation)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            with State.open(DATA) as state:
                result = sup.status(state, operation)
            if result["status"] in sup.TERMINAL and sup.quiescent(operation):
                return result
            if result["status"] == "recovery_required" and sup.quiescent(operation):
                self.fail("Worker needs recovery: " + json.dumps(result))
            time.sleep(.25)
        observation = command("/usr/bin/systemctl", "show", sup.unit(operation),
                              "--property=LoadState,ActiveState,SubState,Result,ExecMainCode,ExecMainStatus,ControlGroup",
                              check=False)
        with State.open(DATA) as state:
            self.fail("Worker did not settle: " + json.dumps(sup.status(state, operation))
                      + "\n" + observation.stdout + observation.stderr)

    def test_actual_worker_snapshot_conflict_and_retained_retry(self):
        a, b, c = [self.box(name) for name in ("Source", "Conflict", "Empty")]
        start_isolated(DATA, a)
        self.exec(a, "mkdir", "/workspace/repo")
        self.exec(a, "git", "-C", "/workspace/repo", "init")
        self.exec(a, "git", "-C", "/workspace/repo", "config", "user.name", "Synthetic")
        self.exec(a, "git", "-C", "/workspace/repo", "config", "user.email", "synthetic@example.invalid")
        self.exec(a, "sh", "-c", "cd /workspace/repo && printf 'base\n' > tracked && printf 'ignored\n' > .gitignore")
        self.exec(a, "git", "-C", "/workspace/repo", "add", ".")
        self.exec(a, "git", "-C", "/workspace/repo", "commit", "-m", "synthetic")
        self.exec(a, "sh", "-c", "cd /workspace/repo && printf 'staged\n' > tracked && git add tracked && printf 'working\n' > tracked && printf 'untracked\n' > loose && printf 'ignored-content\n' > ignored")
        expected_status = self.exec(a, "git", "-C", "/workspace/repo", "status", "--porcelain=v1", "--ignored")
        expected_head = self.exec(a, "git", "-C", "/workspace/repo", "rev-parse", "HEAD")
        self.assertEqual(self.submit("stop", {"box": a.id})["status"], "committed")
        (self.root(b) / "repo").mkdir(mode=0o755)
        (self.root(b) / "repo" / "existing").write_text("old\n")
        p = {"source": a.id, "scope": "repository", "paths": ["repo"],
             "destinations": [b.id, c.id], "replace": [], "confirmed": True,
             "leave_stopped": True}
        result = self.submit("transfer", p)
        self.assertEqual(result["status"], "committed", result)
        self.assertEqual((self.root(b) / "repo" / "existing").read_text(), "old\n")
        self.assertEqual((self.root(c) / "repo" / "tracked").read_text(), "working\n")
        snapshot = result["id"]
        # Retry the failed destination using the sealed snapshot, not the
        # now changed source. Confirm original destination remains unchanged.
        (self.root(a) / "repo" / "tracked").write_text("changed after snapshot\n")
        retry = self.submit("transfer", {"snapshot": snapshot, "destinations": [b.id],
                                          "replace": [b.id], "confirmed": True,
                                          "leave_stopped": True})
        self.assertEqual(retry["status"], "committed", retry)
        self.assertEqual((self.root(b) / "repo" / "tracked").read_text(), "working\n")
        for box in (b, c):
            start_isolated(DATA, box)
            self.assertEqual(self.exec(box, "git", "-C", "/workspace/repo", "status",
                                       "--porcelain=v1", "--ignored"), expected_status)
            self.assertEqual(self.exec(box, "git", "-C", "/workspace/repo", "rev-parse",
                                       "HEAD"), expected_head)
            self.assertEqual(self.exec(box, "git", "-C", "/workspace/repo", "show", ":tracked"), "staged\n")
            stop_container(box)
        with State.open(DATA) as state:
            self.assertEqual(state.pending_count(), 0)
        print("PASS: actual installed systemd worker, sealed Git snapshot, independent conflict and successful destination, retained retry, Git index/HEAD/untracked/ignored fidelity")


    def test_native_file_capture_distribution_busy_and_retry(self):
        from agybox.credentials import public_status, submit_pending
        from agybox.locking import box_locks
        from agybox.errors import ManagerError
        a, b, c = [self.box(name) for name in ("Credential source", "Destination", "Busy")]
        start_isolated(DATA, a)
        self.exec(a, "sh", "-c",
                  "umask 077; mkdir -p ~/.config/gh; printf 'synthetic-native-fixture\\n' > ~/.config/gh/hosts.yml")
        p = {"box": a.id, "name": "Synthetic author", "email": "synthetic@example.invalid",
             "approved": True, "confirmed": False, "leave_stopped": True}
        refused = self.submit("capture-github", p)
        self.assertEqual(refused["status"], "failed")
        self.assertEqual(refused["result"]["code"], "CONFIRM_STOP_START")
        p["confirmed"] = True
        captured = self.submit("capture-github", p)
        self.assertEqual(captured["status"], "committed", captured)
        with State.open(DATA) as state:
            profile = public_status(state)
            self.assertEqual(profile["profile"]["generation"], 1)
            self.assertEqual(set(profile["pending"]), {b.id, c.id})
            with box_locks(DATA / "locks", [c.id]):
                batch = submit_pending(DATA, state, {"generation": 1, "confirmed": True, "leave_stopped": True})
            entries = {row["box"]: row for row in batch["destinations"]}
            self.assertEqual(entries[c.id]["code"], "BOX_BUSY")
            operation = entries[b.id]["operation"]
        copied = self.wait_operation(operation)
        self.assertEqual(copied["status"], "committed", copied)
        with State.open(DATA) as state:
            self.assertEqual(public_status(state)["pending"], [c.id])
        retry = self.submit("provision-github", {"box": c.id, "generation": 1,
                                                "confirmed": False, "leave_stopped": True})
        self.assertEqual(retry["status"], "committed", retry)
        for box in (a, b, c):
            start_isolated(DATA, box)
            self.assertEqual(self.exec(box, "cat", "/home/agy/.config/gh/hosts.yml"), "synthetic-native-fixture\n")
            self.assertEqual(self.exec(box, "stat", "-c", "%a:%u:%g", "/home/agy/.config/gh/hosts.yml").strip(),
                             "600:1000:1000")
            self.assertEqual(self.exec(box, "git", "config", "--get", "user.name").strip(), "Synthetic author")
            stop_container(box)
        with State.open(DATA) as state:
            self.assertEqual(public_status(state)["pending"], [])
            self.assertEqual(state.pending_count(), 0)
        print("PASS: installed capture/distribution workers, one approved generation, busy box remains pending, independent retry")


    def test_recovery_proves_real_unit_and_parser_termination(self):
        from agybox.errors import ManagerError
        from agybox.journal import transition
        from agybox.sandbox import _write_marker, _workers
        from agybox.runtime import inspect_managed, STOPPED
        a, unrelated = self.box("Interrupted"), self.box("Unrelated")
        start_isolated(DATA, a)
        start_isolated(DATA, unrelated)

        def launch_fixture(value):
            # A controlled interruption boundary: real systemd cgroup and
            # child process, without executing an unrelated operation.
            command("/usr/bin/systemd-run", "--unit=" + sup.unit(value),
                    "--property=Type=exec", "--property=KillMode=control-group",
                    "/usr/bin/sleep", "120")

        with State.open(DATA) as state, patch("agybox.supervisor.launch", side_effect=launch_fixture):
            operation = sup.submit_guarded(DATA, state, {"command": "stop", "parameters": {"box": a.id}})
            self.operations.append(operation)
            with state.transaction():
                transition(state, operation, "active")
            _write_marker(state, operation, None, replace=False)
            parser = docker("create", "--network", "none", "--entrypoint", "/usr/bin/sleep",
                            "--label", "io.agy-box.parser=true", "--label",
                            "io.agy-box.operation-id=" + operation, self.image, "120").stdout.strip()
            _write_marker(state, operation, parser, replace=True)
            docker("start", parser)
            with self.assertRaises(ManagerError) as error:
                sup.recover(DATA, state, operation)
            self.assertEqual(error.exception.code, "BOX_BUSY")
            self.assertEqual(_workers(operation), [parser])
            command("/usr/bin/systemctl", "kill", "--kill-whom=all", "--signal=SIGKILL", sup.unit(operation))
            deadline = time.monotonic() + 15
            while not sup.quiescent(operation) and time.monotonic() < deadline:
                time.sleep(.1)
            self.assertTrue(sup.quiescent(operation))
            recovery = sup.reconcile(DATA, state)
            self.assertEqual(recovery["pending_operations"], 0, recovery)
            self.assertEqual(sup.status(state, operation)["status"], "rolled_back")
            self.assertEqual(_workers(operation), [])
            self.assertIn(inspect_managed(a), STOPPED)
            self.assertEqual(inspect_managed(unrelated), "running")
            from agybox.sandbox import _marker_value
            self.assertIsNone(_marker_value(state, operation))
            self.assertNotEqual(command("/usr/bin/systemctl", "show", sup.unit(operation),
                                        "--property=ActiveState", check=False).stdout.strip(), "ActiveState=failed")
        stop_container(unrelated)
        print("PASS: real active worker refusal, SIGKILL cgroup, operation parser removal and startup reconciliation")


    def test_workspace_browser_mutation_restore(self):
        from agybox.browser import files
        from agybox.fileops import history
        box = self.box("Files")
        start_isolated(DATA, box)
        self.exec(box, "sh", "-c", "mkdir -p /workspace/dir; printf synthetic > /workspace/dir/.hidden; ln -s /etc /workspace/escape")
        with State.open(DATA) as state:
            listing = files(DATA, state, box.id, "dir")
            self.assertEqual([e["name"] for e in listing["entries"]], [".hidden"])
        stop_container(box)
        with State.open(DATA) as state:
            self.assertEqual(files(DATA, state, box.id, "dir")["entries"][0]["name"], ".hidden")
        policy = {"box": box.id, "confirmed": True, "leave_stopped": True}
        result = self.submit("rename-file", dict(policy, source="dir/.hidden", target="dir/renamed"))
        self.assertEqual(result["status"], "committed", result)
        self.assertFalse((self.root(box) / "dir/.hidden").exists())
        self.assertEqual((self.root(box) / "dir/renamed").read_text(), "synthetic")
        result = self.submit("delete-files", dict(policy, paths=["dir/renamed"]))
        self.assertEqual(result["status"], "committed", result)
        self.assertFalse((self.root(box) / "dir/renamed").exists())
        with State.open(DATA) as state:
            entry = next(x for x in history(DATA, state, box.id)["backups"] if x["path"] == "dir/renamed")
        result = self.submit("restore", dict(policy, backup=entry["operation"], index=entry["index"], replace=False))
        self.assertEqual(result["status"], "committed", result)
        self.assertEqual((self.root(box) / "dir/renamed").read_text(), "synthetic")
        print("PASS: confined live/offline browsing and journaled rename/delete/restore")


    def test_conversation_scopes_and_stale_sidecars(self):
        import sqlite3
        from agybox.browser import conversations
        a, b = self.box("Context source"), self.box("Context destination")
        identifier = new_id()
        other = new_id()
        base = ".gemini/antigravity-cli"
        start_isolated(DATA, a)
        self.exec(a, "sh", "-c",
                  f"mkdir -p ~/{base}/brain/{identifier}/.system_generated/logs ~/{base}/conversations; "
                  f"printf '%s\\n' '{{\"role\":\"user\",\"content\":\"synthetic context\"}}' > ~/{base}/brain/{identifier}/.system_generated/logs/transcript_full.jsonl; "
                  f"printf 'artifact\\n' > ~/{base}/brain/{identifier}/artifact.md; "
                  f"mkdir -p ~/{base}/brain/{other}; printf unrelated > ~/{base}/brain/{other}/other.md")
        self.exec(a, "python3", "-c",
                  f"import sqlite3,pathlib; p=pathlib.Path.home()/'{base}/conversations/{identifier}.db'; "
                  "c=sqlite3.connect(p); c.execute('create table sample(v)'); c.execute('insert into sample values (42)'); c.commit(); c.close()")
        stop_container(a)
        start_isolated(DATA, b)
        self.exec(b, "sh", "-c", f"mkdir -p ~/{base}/conversations ~/.config/gh; printf canary > ~/.config/gh/hosts.yml; printf stale > ~/{base}/conversations/{identifier}.db-wal")
        stop_container(b)
        with State.open(DATA) as state:
            # Synthetic observed versions; no provider account, CLI login
            # or remote access. Metadata is associated with the exact box.
            from agybox.agy_install import observe_version
            for box, version in ((a, "1.2.3"), (b, "2.0.0")):
                with patch("agybox.agy_install.inspect_managed", return_value="running"), patch("agybox.agy_install.version", return_value={"version": version}):
                    observe_version(state, box)
            found = conversations(DATA, state, a.id)["conversations"]
            selected = next(x for x in found if x["id"] == identifier)
            self.assertTrue(selected["native"])
            self.assertEqual(selected["version"], "1.2.3")
        policy = {"source": a.id, "paths": [identifier], "destinations": [b.id],
                  "replace": [b.id], "confirmed": True, "leave_stopped": True}
        result = self.submit("transfer", dict(policy, scope="markdown"))
        self.assertEqual(result["result"]["destinations"][0]["status"], "committed", result)
        home = DATA / "boxes" / b.id / "home"
        md = home / ".agy-box/handoffs" / (identifier + ".md")
        self.assertIn("synthetic context", md.read_text())
        self.assertIn("Source CLI version (last observed): 1.2.3", md.read_text())
        self.assertIn("Partial", md.read_text())
        self.assertFalse((home / base / "conversations" / (identifier + ".db")).exists())
        result = self.submit("transfer", dict(policy, scope="native"))
        self.assertEqual(result["result"]["destinations"][0]["status"], "committed", result)
        outcome = result["result"]["destinations"][0]
        self.assertEqual((outcome["source_version"], outcome["destination_version"]), ("1.2.3", "2.0.0"))
        self.assertIn("Different last-observed", outcome["version_warning"])
        db = home / base / "conversations" / (identifier + ".db")
        with sqlite3.connect(db) as conn:
            self.assertEqual(conn.execute("select v from sample").fetchone(), (42,))
        self.assertFalse(Path(str(db) + "-wal").exists())
        self.assertEqual((home / ".config/gh/hosts.yml").read_text(), "canary")
        self.assertFalse((home / base / "brain" / other).exists())
        self.assertTrue(md.is_file())
        # Two further actual replacements create complete prior DB+brain
        # groups. Retire the older group only after verifying the newer one.
        from agybox.backups import catalog
        for number in (43, 44):
            start_isolated(DATA, a)
            self.exec(a, "python3", "-c",
                      f"import sqlite3,pathlib; p=pathlib.Path.home()/'{base}/conversations/{identifier}.db'; "
                      f"c=sqlite3.connect(p); c.execute('update sample set v={number}'); c.commit(); c.close()")
            self.exec(a, "sh", "-c", f"printf 'artifact {number}\\n' > ~/{base}/brain/{identifier}/artifact.md")
            stop_container(a)
            changed = self.submit("transfer", dict(policy, scope="native"))
            self.assertEqual(changed["result"]["destinations"][0]["status"], "committed", changed)
            with State.open(DATA) as state:
                group = [v for v in catalog(state, b.id)["backups"] if v["path"] == "Native conversation " + identifier and v["kind"] == "replacement"]
                self.assertEqual(len(group), 1, group)
                if number == 43:
                    older = group[0]
                else:
                    self.assertFalse(any(v["operation"] == older["operation"] for v in group))
                    retained = group[0]
                    self.assertEqual(len(list((DATA / "backups" / retained["operation"]).glob("target-*"))), 2)
        with sqlite3.connect(db) as conn:
            self.assertEqual(conn.execute("select v from sample").fetchone(), (44,))
        purged = self.submit("purge-backup", {"box": b.id, "backup": retained["operation"], "index": retained["index"], "confirmed": True})
        self.assertEqual(purged["status"], "committed", purged)
        self.assertFalse(list((DATA / "backups" / retained["operation"]).glob("target-*")))
        self.assertEqual((home / ".config/gh/hosts.yml").read_text(), "canary")
        print("PASS: independent Markdown/native scopes, integrity, stale sidecars, grouped replacement retention and credential canary")


    def test_host_io_owner_permission_and_publication(self):
        import pwd
        import tempfile
        box = self.box("Host IO")
        owner = pwd.getpwnam("runner")
        with tempfile.TemporaryDirectory(prefix="agy-box-owner-ci-") as root:
            root = Path(root)
            os.chown(root, owner.pw_uid, owner.pw_gid)
            source = root / "source.md"
            source.write_text("synthetic Markdown\n")
            os.chown(source, owner.pw_uid, owner.pw_gid)
            source.chmod(0o600)
            forbidden = root / "forbidden"
            forbidden.write_text("root-only canary")
            forbidden.chmod(0o600)
            # Isolate the actual owner subprocess from Docker/parser/commit.
            # This fixture has the same inaccessible ancestor as a real exchange.
            from agybox.host_transfer import _io, _exchange, _seal
            import_probe = DATA / ("owner-probe-" + new_id())
            import_probe.mkdir(mode=0o700)
            exchange = _exchange(import_probe)
            request = {"mode": "import", "scope": "files", "path": str(source),
                       "operation": new_id()}
            fingerprint = _io(request, exchange)["fingerprint"]
            _seal(exchange)
            self.assertEqual((exchange / "payload").read_bytes(), source.read_bytes())
            self.assertEqual((exchange / "payload").stat().st_uid, owner.pw_uid)
            self.assertEqual(len(fingerprint), 64)
            policy = {"box": box.id, "confirmed": True, "leave_stopped": True}
            def import_file(path, name):
                return self.submit("import", dict(policy, scope="files", host=str(path), target=name, replace=False))
            denied = import_file(forbidden, "must-not-exist")
            self.assertEqual(denied["status"], "failed", denied)
            self.assertFalse((self.root(box) / "must-not-exist").exists())
            (root / "escape").symlink_to(forbidden)
            self.assertEqual(import_file(root / "escape", "escape")["status"], "failed")
            imported = import_file(source, "nested/readme.md")
            self.assertEqual(imported["status"], "committed", imported)
            self.assertEqual((self.root(box) / "nested/readme.md").read_bytes(), source.read_bytes())
            output = root / "exported"
            export = dict(policy, scope="files", host=str(output), paths=["nested/readme.md"])
            result = self.submit("export", export)
            self.assertEqual(result["status"], "committed", result)
            path = output / "nested/readme.md"
            self.assertEqual(path.read_bytes(), source.read_bytes())
            self.assertEqual((path.stat().st_uid, path.stat().st_gid), (owner.pw_uid, owner.pw_gid))
            conflict = self.submit("export", export)
            self.assertEqual(conflict["status"], "failed", conflict)
            self.assertEqual(path.read_text(), "synthetic Markdown\n")
            md = self.submit("import", dict(policy, scope="markdown", host=str(source), target="", replace=False))
            self.assertEqual(md["status"], "committed", md)
            handoff = DATA / "boxes" / box.id / md["result"]["path"]
            self.assertEqual(handoff.read_bytes(), source.read_bytes())
            self.assertTrue(handoff.name.endswith(".md"))
        print("PASS: actual owner-UID import/export, inaccessible host canary and symlink rejection, safe Markdown handoff, absent-only publication")


    def test_backup_retention_and_confirmed_purge(self):
        from agybox.backups import catalog
        from agybox.auth import secret_path
        a, b = self.box("Backup source"), self.box("Backup destination")
        start_isolated(DATA, a)
        self.exec(a, "sh", "-c", "printf first > /workspace/value")
        stop_container(a)
        start_isolated(DATA, b)
        self.exec(b, "sh", "-c", "printf original > /workspace/value")
        stop_container(b)
        policy = {"source": a.id, "destinations": [b.id], "replace": [b.id],
                  "confirmed": True, "leave_stopped": True, "scope": "files", "paths": ["value"]}
        first = self.submit("transfer", policy)
        self.assertEqual(first["result"]["destinations"][0]["status"], "committed", first)
        with State.open(DATA) as state:
            older = next(x for x in catalog(state, b.id)["backups"] if x["path"] == "workspace/value")
        start_isolated(DATA, a)
        self.exec(a, "sh", "-c", "printf second > /workspace/value")
        stop_container(a)
        second = self.submit("transfer", policy)
        self.assertEqual(second["result"]["destinations"][0]["status"], "committed", second)
        with State.open(DATA) as state:
            rows = [x for x in catalog(state, b.id)["backups"] if x["path"] == "workspace/value"]
        self.assertEqual(len(rows), 1, rows)
        self.assertFalse((DATA / "backups" / older["operation"] / f"target-{older['index']:04d}").exists())
        self.assertEqual((self.root(b) / "value").read_text(), "second")
        retained = rows[0]
        result = self.submit("purge-backup", {"box": b.id, "backup": retained["operation"],
                                             "index": retained["index"], "confirmed": True})
        self.assertEqual(result["status"], "committed", result)
        self.assertTrue(secret_path(DATA, b.id).exists())
        self.assertEqual((self.root(b) / "value").read_text(), "second")
        deleted = self.submit("delete", {"box": b.id, "confirmed": True})
        self.assertEqual(deleted["status"], "committed", deleted)
        with State.open(DATA) as state:
            archive = next(x for x in catalog(state, b.id)["backups"] if x["kind"] == "deletion")
        self.assertTrue(secret_path(DATA, b.id).exists())
        self.assertTrue((DATA / "backups" / archive["operation"] / "box").exists())
        purged = self.submit("purge-backup", {"box": b.id, "backup": archive["operation"],
                                            "index": -1, "confirmed": True})
        self.assertEqual(purged["status"], "committed", purged)
        self.assertFalse(secret_path(DATA, b.id).exists())
        self.assertFalse((DATA / "backups" / archive["operation"] / "box").exists())
        self.assertEqual((self.root(a) / "value").read_text(), "second")
        print("PASS: default one prior workspace replacement, exact explicit purge, retained live secret, final deleted-box secret retirement")

    def test_purge_crash_recovery(self):
        from agybox.backups import catalog, purge
        from agybox.journal import transition
        from agybox.locking import box_locks
        import signal
        box = self.box("Purge recovery")
        for cut in ("purge-intent", "purge-removed"):
            start_isolated(DATA, box)
            self.exec(box, "sh", "-c", "mkdir -p /workspace/retained; printf old > /workspace/retained/value")
            stop_container(box)
            result = self.submit("delete-files", {"box": box.id, "paths": ["retained"], "confirmed": True, "leave_stopped": True})
            self.assertEqual(result["status"], "committed", result)
            with State.open(DATA) as state:
                entry = next(v for v in catalog(state, box.id)["backups"] if v["path"] == "workspace/retained")
                request = {"box": box.id, "backup": entry["operation"], "index": entry["index"], "confirmed": True}
                with patch("agybox.supervisor.launch"):
                    op = sup.submit_guarded(DATA, state, {"command": "purge-backup", "parameters": request})
                self.operations.append(op)
                with state.transaction():
                    transition(state, op, "active")
            pid = os.fork()
            if pid == 0:
                with State.open(DATA) as state, box_locks(DATA / "locks", [box.id]):
                    state.parent_operation = op
                    def boundary(name):
                        if name == cut:
                            os.kill(os.getpid(), signal.SIGKILL)
                    purge(DATA, state, request, boundary=boundary)
                os._exit(3)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
            with State.open(DATA) as state:
                self.assertTrue(sup.quiescent(op))
                self.assertEqual(sup.recover(DATA, state, op)["status"], "committed")
                self.assertEqual(sup.recover(DATA, state, op)["status"], "committed")
                self.assertFalse(any(v["operation"] == entry["operation"] for v in catalog(state, box.id)["backups"]))
            self.assertFalse((DATA / "backups" / entry["operation"] / f"target-{entry['index']:04d}").exists())
        print("PASS: actual SIGKILL before and after backup removal; durable purge completes idempotently")

    def test_stale_runtime_startup_reconciliation(self):
        from agybox.startup import _queue_stale_runtime
        from agybox.runtime import inspect_managed, STOPPED
        a, b = self.box("Stale boot"), self.box("Unrelated")
        start_isolated(DATA, a)
        start_isolated(DATA, b)
        with State.open(DATA) as state:
            with state.transaction():
                state.connection.execute("INSERT INTO runtime_reservations VALUES (?,?)", (a.id, a.memory_mib))
                state.connection.execute("INSERT INTO settings VALUES (?,?)", ("offline:" + a.id, a.container + ":previous-boot"))
            queued = _queue_stale_runtime(DATA, state)
            selected = next(v for v in queued if v["box"] == a.id)
            self.assertIn("operation", selected)
            self.assertFalse(any(v["box"] == b.id for v in queued))
        result = self.wait_operation(selected["operation"])
        self.assertEqual(result["status"], "committed", result)
        with State.open(DATA) as state:
            self.assertIsNone(state.connection.execute("SELECT 1 FROM runtime_reservations WHERE box_id=?", (a.id,)).fetchone())
            self.assertIsNone(state.connection.execute("SELECT 1 FROM settings WHERE key=?", ("offline:" + a.id,)).fetchone())
        self.assertIn(inspect_managed(a), STOPPED)
        self.assertEqual(inspect_managed(b), "running")
        stop_container(b)
        print("PASS: stale boot reservation reconciled by installed stop worker; unrelated running box unchanged")

    def test_change_stopped_resource_limits_preserves_generation(self):
        from agybox.runtime import verify_config
        a = self.box("Resource limits")
        start_isolated(DATA, a)
        self.exec(a, "sh", "-c", "printf preserved > /workspace/limit-canary")
        request = {"box": a.id, "memory_mib": 512, "cpus": 1, "mtu": 1200}
        denied = self.submit("configure-box", request)
        self.assertEqual(denied["status"], "failed", denied)
        self.assertEqual(denied["result"]["code"], "BOX_RUNNING")
        stop_container(a)
        changed = self.submit("configure-box", request)
        self.assertEqual(changed["status"], "committed", changed)
        with State.open(DATA) as state:
            new = state.get_box(a.id)
            self.assertEqual((new.container, new.memory_mib, new.cpus, new.mtu),
                             (a.container, 512, 1, 1200))
            verify_config(DATA, new)
        start_isolated(DATA, new)
        self.assertEqual(self.exec(new, "cat", "/workspace/limit-canary"), "preserved")
        self.assertEqual(self.exec(new, "cat", "/sys/fs/cgroup/memory.max").strip(), str(512*1024**2))
        stop_container(new)
        print("PASS: stopped Docker update preserves generation and workspace, with verified new cgroup limit")

    def test_limit_change_crash_boundaries(self):
        from agybox.limits import configure
        from agybox.journal import transition
        from agybox.locking import box_locks
        import signal
        box = self.box("Limit crash recovery")
        request = {"box": box.id, "memory_mib": 768, "cpus": 1, "mtu": 1300}
        for cut, expected in (("limits-prepared", "rolled_back"), ("limits-acknowledged", "committed")):
            with State.open(DATA) as state:
                with patch("agybox.supervisor.launch"):
                    op = sup.submit_guarded(DATA, state, {"command": "configure-box", "parameters": request})
                self.operations.append(op)
                with state.transaction():
                    transition(state, op, "active")
            pid = os.fork()
            if pid == 0:
                with State.open(DATA) as state, box_locks(DATA / "locks", [box.id]):
                    state.parent_operation = op
                    def boundary(name):
                        if name == cut:
                            os.kill(os.getpid(), signal.SIGKILL)
                    configure(DATA, state, request, boundary=boundary)
                os._exit(3)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
            with State.open(DATA) as state:
                self.assertEqual(sup.recover(DATA, state, op)["status"], expected)
                self.assertEqual(sup.recover(DATA, state, op)["status"], expected)
                new = state.get_box(box.id)
                self.assertEqual(new.container, box.container)
                self.assertEqual(new.memory_mib, 768 if expected == "committed" else box.memory_mib)
                from agybox.runtime import verify_config
                verify_config(DATA, new)
        print("PASS: SIGKILL before resource mutation and after acknowledgement recovers idempotently")


    def test_explicit_offline_mode_preserved_after_workspace_change(self):
        from agybox.network_lifecycle import verify_offline, offline_record
        from agybox.worker import run as run_worker
        box = self.box("Offline rename")
        # Ubuntu CI deliberately does not meet the enforcing SELinux
        # production admission rule. Prove the installed worker refuses
        # this host; run the storage/restoration regression with only
        # that platform check patched in the local test process.
        denied = self.submit("offline-start", {"box": box.id})
        self.assertEqual(denied["status"], "failed", denied)
        self.assertEqual(denied["result"]["code"], "RUNTIME_INCOMPATIBLE", denied)

        def local_worker(command, parameters):
            with State.open(DATA) as state, patch("agybox.supervisor.launch"):
                op = sup.submit_guarded(DATA, state, {"command": command, "parameters": parameters})
            self.operations.append(op)
            with State.open(DATA) as state, patch("agybox.network_lifecycle.require_daemon_compatible"):
                run_worker(DATA, state, op)
                return sup.status(state, op)

        started = local_worker("offline-start", {"box": box.id})
        self.assertEqual(started["status"], "committed", started)
        self.exec(box, "sh", "-c", "printf preserved > /workspace/before")
        changed = local_worker("rename-file", {"box": box.id, "source": "before", "target": "after",
                                               "confirmed": True, "leave_stopped": False})
        self.assertEqual(changed["status"], "committed", changed)
        self.assertEqual(changed["result"]["restart"][0]["offline"], True)
        with State.open(DATA) as state:
            registered = state.get_box(box.id)
            self.assertTrue(offline_record(state, registered))
            verify_offline(DATA, state, registered)
        self.assertEqual(self.exec(box, "cat", "/workspace/after"), "preserved")
        self.assertEqual(self.exec(box, "ip", "-4", "route", "show"), "")
        self.assertEqual(self.submit("stop", {"box": box.id})["status"], "committed")
        print("PASS: workspace operation preserves explicitly offline runtime, authentication and data")
