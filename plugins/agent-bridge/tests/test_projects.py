"""Test routing and registration lifecycle without an account."""

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))

from protocol import call, response
from store import Store, db_path, projects, register


class Projects(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.stack.enter_context(patch.dict(os.environ, AGENT_BRIDGE_HOME=str(temp / "db")))
        self.a, self.b = (temp / name / "동일한 이름" for name in ("A", "B"))
        for root in (self.a, self.b):
            (root / "Unity").mkdir(parents=True)
            (root / "Unity/a").write_text(root.parent.name)
        register(self.a, automatic=True)
        register(self.b, automatic=True, writable=True)

    def store(self, root, agent="claude"):
        return self.stack.enter_context(contextlib.closing(Store(root, agent)))

    def request(self, root):
        return call(
            "codex",
            "request_task",
            {
                "project": str(root / "Unity"),
                "kind": "review",
                "request": "do not echo this",
                "files": ["Unity/a"],
                "to": "claude",
            },
        )["jobs"][0]["id"]

    def cli(self, *args):
        output = subprocess.check_output(
            [sys.executable, "-I", "-B", str(PLUGIN / "scripts/bridge.py"), *args],
            cwd=self.a / "Unity",
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        return json.loads(output)

    def test_write_default_and_explicit_read_only_registration(self):
        for option, expected in (([], True), (["--read-only"], False)):
            root = self.a.parent / ("writable" if expected else "readonly")
            root.mkdir()
            settings = self.cli("init", "--project", str(root), *option)
            self.assertIs(settings["writable"], expected)
            self.assertFalse(settings["automatic"])
            self.assertIs(self.cli("init", "--project", str(root), "--auto")["writable"], expected)
            self.assertIs(self.cli("status", "--local", "--project", str(root))["allow_write"], expected)
            self.assertTrue(self.cli("init", "--project", str(root), "--allow-write")["writable"])

    def test_write_toggle_preserves_receivers_and_other_projects(self):
        store = self.store(self.b)
        for flag, enabled in (("--read-only", False), ("--allow-write", True)):
            before = store.run("list_agents")
            result = self.cli("permissions", "--project", str(self.b), flag)
            self.assertIs(result["allow_write"], enabled)
            self.assertEqual(store.run("list_agents"), dict(before, allow_write=enabled))
            projects = self.cli("projects")["projects"]
            self.assertEqual([p["allow_write"] for p in projects], [True, enabled])

    def test_invalid_permission_flags_leave_registration_unchanged(self):
        for args in (
            ("init", "--read-only", "--allow-write"),
            ("permissions",),
            ("permissions", "--allow-write", "--read-only"),
        ):
            with self.assertRaises(subprocess.CalledProcessError) as error:
                self.cli(*args, "--project", str(self.a))
            self.assertEqual(error.exception.returncode, 2)
        settings = self.cli("status", "--local", "--project", str(self.a))
        self.assertTrue(settings["allow_write"] and settings["automatic"])

    def test_nearest_registration_and_no_crossing(self):
        self.assertEqual(self.cli("resolve")["project"], str(self.a))
        nested = self.a / "Unity"
        job = self.request(self.a)
        resolved = call("claude", "resolve_project", {"project": str(nested)})
        self.assertEqual(self.store(Path(resolved["project"])).one("SELECT id FROM jobs")["id"], job)
        (nested / ".git").write_text("gitdir: example")
        with self.assertRaises(ValueError):
            call("claude", "resolve_project", {"project": str(nested)})
        register(nested)
        self.assertEqual(self.cli("resolve")["project"], str(nested))
        with self.assertRaises(ValueError):
            call("claude", "resolve_project", {"project": str(nested)}, fixed=self.a)
        with self.assertRaises(ValueError):
            call(
                "codex",
                "request_task",
                {
                    "project": str(self.a),
                    "to": "claude",
                    "kind": "review",
                    "request": "cross",
                    "files": ["Unity/a"],
                },
            )
        self.cli("unregister", "--project", str(nested))
        with self.assertRaises(ValueError):
            call("claude", "resolve_project", {"project": str(nested)})

    def test_registration_lifecycle_does_not_revive_old_receivers(self):
        job = self.request(self.a)
        old = self.store(self.a)
        claim = old.run("claim_task", job_id=job)
        with self.assertRaises(ValueError):
            old.run("unregister")
        old.run(
            "submit_result", job_id=job, token=claim["token"], status="done", summary="ok", evidence="file"
        )
        self.assertTrue(self.cli("unregister", "--project", str(self.a))["history_preserved"])
        self.assertEqual([p["project"] for p in self.cli("projects")["projects"]], [str(self.b)])
        with self.assertRaises(ValueError):
            call("claude", "list_agents", {"project": str(self.a)})
        register(self.a, automatic=True)
        with self.assertRaises(ValueError):
            old.run("next_notice")
        self.assertEqual(self.store(self.a, "codex").one("SELECT state FROM jobs WHERE id=?", job)["state"], "done")
        self.assertTrue(self.store(self.b).run("list_agents")["allow_write"])

    def test_list_reads_old_databases_and_isolates_damage(self):
        with contextlib.closing(sqlite3.connect(db_path(self.a))) as db:
            db.executescript("DROP TABLE registration;")
        broken = db_path(self.a).parents[1] / "broken"
        broken.mkdir()
        (broken / "bridge.sqlite3").write_text("unreadable")
        data = projects()
        self.assertEqual(data["invalid"], ["broken"])
        visible = call("codex", "list_projects", {}, fixed=self.a)
        self.assertEqual([r["project"] for r in visible["projects"]], [str(self.a)])
        self.assertEqual(visible["invalid"], [])
        self.assertEqual(call("claude", "list_projects", {}), data)
        self.assertEqual([r["execution"] for r in data["projects"]], ["cli", "cli"])
        self.assertNotIn("desktop", self.store(self.a).run("list_agents"))

    def test_package_version(self):
        packaged = Path(self.cli("local-market", str(self.a.parent / "market"))["plugin"])
        for host in ("claude", "antigravity", "codex"):
            manifest = json.loads((packaged / f".{host}-plugin/plugin.json").read_text())
            self.assertEqual(manifest["version"], "3.0.0")
        info = response("claude", {"jsonrpc": "2.0", "id": 1, "method": "initialize"})["result"]
        self.assertEqual(info["serverInfo"]["version"], "3.0.0")
