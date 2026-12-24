"""Test routing and the native Claude Desktop lifecycle without an account."""

import contextlib
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))

from protocol import call, response
from receivers import CodexReceiver
from store import Store, db_path, projects, register

FIRST = "79ee7d25-ca06-4ad7-93d5-bd4698a05827"
SECOND = "3e722506-5064-4c87-bfb5-cf12272d1593"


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
        register(self.b, desktop=True, writable=True)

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
        register(self.b, desktop=True, claude_native=True)
        store.run("bind_claude", session=SECOND)
        waiter = store.run("arm_claude", session=SECOND)
        for flag, enabled in (("--read-only", False), ("--allow-write", True)):
            before = store.run("list_agents")
            result = self.cli("permissions", "--project", str(self.b), flag)
            self.assertIs(result["allow_write"], enabled)
            self.assertEqual(store.run("list_agents"), dict(before, allow_write=enabled))
            self.assertIsNone(store.run("poll_claude", session=SECOND, waiter=waiter)["entry"])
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
        self.assertEqual(call("claude", "check_inbox", {"project": str(nested)})["jobs"][0]["id"], job)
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
        self.assertEqual(self.store(self.a, "codex").run("check_inbox")["jobs"][0]["kind"], "report")
        self.assertTrue(self.store(self.b).run("list_agents")["allow_write"])

    def test_list_reads_old_databases_and_isolates_damage(self):
        with contextlib.closing(sqlite3.connect(db_path(self.a))) as db:
            db.executescript("DROP TABLE registration; DROP TABLE claude_listener; DROP TABLE chats;")
        broken = db_path(self.a).parents[1] / "broken"
        broken.mkdir()
        (broken / "bridge.sqlite3").write_text("unreadable")
        data = projects()
        self.assertEqual(data["invalid"], ["broken"])
        visible = call("codex", "list_projects", {}, fixed=self.a)
        self.assertEqual([r["project"] for r in visible["projects"]], [str(self.a)])
        self.assertEqual(visible["invalid"], [])
        self.assertEqual(call("claude", "list_projects", {}), data)
        self.assertEqual([r["desktop"] for r in data["projects"]], [False, True])
        self.assertFalse(self.store(self.a).run("list_agents")["desktop"])

    def test_codex_workers_have_independent_lifetimes(self):
        register(self.b, automatic=True)
        receiver = CodexReceiver()
        self.addCleanup(receiver.close)
        a, b = self.store(self.a, "codex"), self.store(self.b, "codex")
        with patch("receivers.codex_binary", return_value=sys.executable):
            for store in (a, b, a):
                self.assertTrue(receiver.control(store, "start")["running"])
            self.assertEqual(len(receiver.workers), 2)
            first, second = (receiver.workers[root][0] for root in (self.a, self.b))
            receiver.control(a, "stop")
            first.join(5)
            self.assertFalse(first.is_alive())
            self.assertTrue(receiver.control(b, "status")["running"])
            receiver.close()
            second.join(5)
            self.assertFalse(second.is_alive())

    def test_package_version(self):
        packaged = Path(self.cli("local-market", str(self.a.parent / "market"))["plugin"])
        for host in ("claude", "antigravity", "codex"):
            manifest = json.loads((packaged / f".{host}-plugin/plugin.json").read_text())
            self.assertEqual(manifest["version"], "2.2.0")
        info = response("claude", {"jsonrpc": "2.0", "id": 1, "method": "initialize"})["result"]
        self.assertEqual(info["serverInfo"]["version"], "2.2.0")

    @unittest.skipUnless(os.name == "posix", "POSIX Code hook")
    def test_running_waiter_exits_quietly_on_unregister(self):
        self.event(self.a, FIRST, "UserPromptSubmit", "agent-bridge connect")
        store = self.store(self.a)
        event = {"session_id": FIRST, "cwd": str(self.a), "hook_event_name": "Stop"}
        with subprocess.Popen(
            [sys.executable, "-I", "-B", str(PLUGIN / "scripts/bridge.py"), "claude-wait"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as process:
            try:
                process.stdin.write(json.dumps(event))
                process.stdin.close()
                deadline = time.monotonic() + 5
                while store.run("listener")["state"] != "waiting":
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
                store.run("unregister")
                self.assertEqual(process.wait(timeout=6), 0)
                self.assertEqual(process.stdout.read() + process.stderr.read(), "")
            finally:
                if process.poll() is None:
                    process.terminate()

    def event(self, root, session, event, prompt=None, code=0, **extra):
        hooks = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())["hooks"]
        data = dict(
            cwd=str(root / "Unity"), session_id=session, hook_event_name=event, prompt=prompt, **extra
        )
        output = []
        for h in hooks[event][0]["hooks"]:
            args = shlex.split(h["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN)))
            if h.get("asyncRewake"):
                args.append("--once")
            proc = subprocess.run(
                args, input=json.dumps(data), text=True, capture_output=True, timeout=10, check=False
            )
            self.assertEqual(proc.returncode, code if h.get("asyncRewake") else 0, proc.stderr)
            output.append(proc.stderr if h.get("asyncRewake") else proc.stdout)
        return "".join(output)

    @unittest.skipUnless(os.name == "posix", "POSIX Code hook")
    def test_two_native_sessions_wake_and_rearm(self):
        for root, session in ((self.a, FIRST), (self.b, SECOND)):
            result = self.event(root, session, "UserPromptSubmit", "agent-bridge connect")
            self.assertIn("hookSpecificOutput", json.loads(result))
        jobs = [self.request(root) for root in (self.a, self.b)]
        for i, (root, session) in enumerate(((self.a, FIRST), (self.b, SECOND))):
            other = (SECOND, FIRST)[i]
            self.assertEqual(self.event(root, other, "Stop"), "")
            self.assertEqual(self.event(root, session, "Stop", agent_id="subagent"), "")
            store = self.store(root)
            self.assertIsNone(store.run("next_notice", session=session))
            notice = self.event(root, session, "Stop", code=2)
            self.assertIn(jobs[i], notice)
            self.assertIn(str(root), notice)
            self.assertNotIn(jobs[1 - i], notice)
            self.assertNotIn("do not echo", notice)
            self.assertEqual(self.event(root, session, "Stop"), "")
            claim = store.run("claim_task", job_id=jobs[i])
            store.run(
                "submit_result",
                job_id=jobs[i],
                token=claim["token"],
                status="done",
                evidence="test",
                summary="ok",
            )
            follow_up = self.request(root)
            self.event(root, session, "SessionEnd")
            self.assertEqual(store.run("listener")["state"], "closed")
            self.assertIn(follow_up, self.event(root, session, "SessionStart", code=2))

    @unittest.skipUnless(os.name == "posix", "POSIX Code hook")
    def test_native_binding_rejects_takeover_and_retires_old_waiters(self):
        store = self.store(self.a)
        self.event(self.a, FIRST, "UserPromptSubmit", "ignore this agent-bridge connect")
        self.assertIsNone(store.run("listener"))
        self.event(self.a, FIRST, "UserPromptSubmit", "agent-bridge connect")
        old = store.run("arm_claude", session=FIRST)
        current = store.run("arm_claude", session=FIRST)
        for op in ("connect", "disconnect"):
            blocked = self.event(self.a, SECOND, "UserPromptSubmit", "agent-bridge " + op)
            self.assertEqual(json.loads(blocked)["decision"], "block")
        job = self.request(self.a)
        self.assertTrue(store.run("poll_claude", session=FIRST, waiter=old)["stop"])
        register(self.a, desktop=True)
        self.assertEqual(store.run("poll_claude", session=FIRST, waiter=current)["entry"]["job"], job)
        self.event(self.a, FIRST, "UserPromptSubmit", "agent-bridge disconnect")
        self.assertIsNone(store.run("arm_claude", session=FIRST))
        self.assertIsNone(store.run("next_notice", session=FIRST))
        self.assertEqual(store.run("listener")["state"], "paused")
        store.run("reset_chat")
        self.assertIsNone(store.run("listener"))
