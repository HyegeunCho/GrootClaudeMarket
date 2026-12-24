"""No provider credentials, desktop settings or network required."""

import concurrent.futures
import contextlib
import json
import os
import shutil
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
from receivers import dispatch
from store import DAY, LEASE, NOTIFY_DELAY, Store, db_path, register

BRIDGE = [sys.executable, "-I", "-B", str(PLUGIN / "scripts" / "bridge.py")]


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / "프로젝트 folder"
        self.root.mkdir()
        env = patch.dict(os.environ, AGENT_BRIDGE_HOME=str(self.tmp / "private"))
        env.start()
        self.addCleanup(env.stop)
        self.file = self.root / "Game.cs"
        self.file.write_text("v0")
        register(self.root, automatic=True)

    def tool(self, actor, name, **params):
        return call(actor, name, {"project": str(self.root), **params})

    def request(self, to="claude", kind="review", **kwargs):
        return self.tool(
            "codex",
            "request_task",
            to=to,
            kind=kind,
            files=["Game.cs"],
            request="Inspect reward guard",
            **kwargs,
        )

    def claim(self, agent, job):
        data = self.tool(agent, "claim_task", job_id=job)
        self.assertIn("token", data)
        return {k: data[k] for k in ("job_id", "token")}

    def finish(self, actor, claim, status="done"):
        return self.tool(actor, "submit_result", **claim, summary="result", evidence="file:1", status=status)

    def run_cli(self, *args):
        return subprocess.run(
            BRIDGE + list(args),
            cwd=self.root,
            text=True,
            encoding="utf8",
            capture_output=True,
            timeout=15,
            check=True,
        )

    def test_auto_revision_waits_for_both_and_fans_out_reports(self):
        state = self.request(
            kind="implement", reviewers=["codex"], qa=["antigravity"], notify=["claude"], max_revisions=1
        )
        writer = self.claim("claude", state["jobs"][0]["id"])
        self.file.write_text("v1")
        checks = self.finish("claude", writer)["jobs"][1:]
        review = self.claim("codex", checks[0]["id"])
        qa = self.claim("antigravity", checks[1]["id"])
        state = self.tool(
            "antigravity", "request_revision", **qa, summary="double pay", evidence="clicked twice"
        )
        self.assertEqual(state["revision"], 1)
        state = self.finish("codex", review)
        self.assertEqual(state["revision"], 2)
        repair = self.claim("claude", state["jobs"][-1]["id"])
        self.file.write_text("v2")
        state = self.finish("claude", repair)
        for check in state["jobs"][-2:]:
            agent = check["agent"]
            state = self.finish(agent, self.claim(agent, check["id"]))
        self.assertEqual(state["state"], "done")
        self.assertEqual([job["agent"] for job in state["jobs"][-2:]], ["codex", "claude"])
        ctx = self.tool("codex", "wait_for_result", task_id=state["id"])
        self.assertEqual(ctx["jobs"][2]["result"]["summary"], "double pay")
        self.assertEqual(len(list((self.root / ctx["artifacts"]).glob("*.md"))), 7)
        self.finish("claude", self.claim("claude", state["jobs"][-1]["id"]))
        self.assertEqual(self.tool("claude", "check_inbox")["jobs"], [])

    def test_limits_and_repeated_submission(self):
        job = self.request(max_revisions=1)["jobs"][0]
        claim = self.claim("claude", job["id"])
        state = self.finish("claude", claim, "changes_requested")
        with self.assertRaises(ValueError):
            self.finish("claude", claim)
        self.assertEqual(state["jobs"][-1]["agent"], "codex")
        state = self.finish("codex", self.claim("codex", state["jobs"][-1]["id"]))
        state = self.finish("claude", self.claim("claude", state["jobs"][-1]["id"]), "changes_requested")
        self.assertEqual((state["state"], state["revision"]), ("changes_requested", 2))
        with self.assertRaises(ValueError):
            self.request(max_revisions=4)

    def test_snapshot_invalidates_old_work(self):
        first = self.request()
        second = self.request()
        claimed = self.claim("claude", first["jobs"][0]["id"])
        self.file.write_text("v2")
        self.assertEqual(self.finish("claude", claimed)["state"], "stale")
        self.assertEqual(self.tool("claude", "claim_task", job_id=second["jobs"][0]["id"])["state"], "stale")

    def test_exclusive_claims_and_lock_release(self):
        task = self.request(kind="implement")
        reader = self.request(to="antigravity")

        def claim_once(_):
            try:
                return self.claim("claude", task["jobs"][0]["id"])
            except ValueError:
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            claims = list(filter(None, pool.map(claim_once, range(8))))
        self.assertEqual(len(claims), 1)
        with self.assertRaises(ValueError):
            self.claim("antigravity", reader["jobs"][0]["id"])
        with self.assertRaises(ValueError):
            self.tool("codex", "cancel_task", task_id=task["id"])
        self.finish("claude", claims[0])
        self.claim("antigravity", reader["jobs"][0]["id"])

    def test_expiry_and_renewal(self):
        job = self.request()["jobs"][0]["id"]
        now = int(time.time())
        old = self.claim("claude", job)
        with patch("store.time.time", return_value=now + 60):
            self.tool("claude", "renew_task", **old)
        with patch("store.time.time", return_value=now + LEASE + 10):
            self.assertEqual(self.tool("claude", "check_inbox")["jobs"][0]["state"], "claimed")
        with patch("store.time.time", return_value=now + LEASE + 70):
            new = self.claim("claude", job)
            with self.assertRaises(ValueError):
                self.finish("claude", old)
            self.finish("claude", new)
        writer = self.request(kind="implement")
        self.claim("claude", writer["jobs"][0]["id"])
        with patch("store.time.time", return_value=now + 2 * LEASE):
            self.assertEqual(self.tool("codex", "get_status", task_id=writer["id"])["state"], "interrupted")

    def test_readonly_and_access(self):
        register(self.root, writable=False)
        with self.assertRaises(ValueError):
            self.request(kind="implement")
        with self.assertRaises(ValueError):
            self.request(max_revisions=1)
        task = self.request()
        with self.assertRaises(ValueError):
            self.claim("codex", task["jobs"][0]["id"])
        with self.assertRaises(ValueError):
            self.tool("claude", "cancel_task", task_id=task["id"])
        with contextlib.closing(Store(self.root, "claude")) as store:
            self.assertIsNone(store.run("next_notice"))
        self.assertEqual(self.tool("codex", "cancel_task", task_id=task["id"])["state"], "cancelled")
        self.assertEqual(self.tool("claude", "check_inbox")["jobs"], [])

    def test_read_only_blocks_queued_writes_and_follow_up_edits(self):
        writer = self.request(kind="implement")["jobs"][0]["id"]
        review = self.request(max_revisions=1)["jobs"][0]["id"]
        claim = self.claim("claude", review)
        self.run_cli("permissions", "--read-only")
        with self.assertRaisesRegex(ValueError, "writing disabled"):
            self.claim("claude", writer)
        state = self.finish("claude", claim, "changes_requested")
        self.assertEqual((state["revision"], state["state"]), (1, "changes_requested"))
        self.assertFalse(any(j["kind"] == "implement" for j in state["jobs"]))
        self.run_cli("permissions", "--allow-write")
        self.finish("claude", self.claim("claude", writer))

    def test_blocked_and_missing_evidence(self):
        task = self.request(qa=["antigravity"])
        review = self.claim("claude", task["jobs"][0]["id"])
        with self.assertRaises(ValueError):
            self.tool("claude", "submit_result", **review, summary="No proof", status="done")
        with self.assertRaises(ValueError):
            self.finish("antigravity", review)
        self.assertEqual(self.finish("claude", review, "blocked")["state"], "blocked")
        self.assertEqual(self.tool("antigravity", "check_inbox")["jobs"], [])

    def test_workspace_isolation_and_validation(self):
        other = self.tmp / "other"
        other.mkdir()
        with self.assertRaises(ValueError):
            call("claude", "check_inbox", {"project": str(other)})
        register(other)
        self.request()
        self.assertFalse(call("claude", "check_inbox", {"project": str(other)})["jobs"])
        with self.assertRaises(ValueError):
            call("claude", "check_inbox", {"project": str(other)}, self.root)
        if os.name != "nt":
            (self.root / "outside").symlink_to(other)
            with self.assertRaises(ValueError):
                self.tool("codex", "request_task", to="claude", kind="qa", request="x", files=["outside/a"])
        for path in ["../other/file", "/etc/foo", ".git/config", "a/../b", ".env", "a\\b", "C:/test"]:
            with self.assertRaises(ValueError):
                self.tool("codex", "request_task", to="claude", kind="review", request="x", files=[path])
        with self.assertRaises(ValueError):
            self.tool("codex", "cleanup")
        with self.assertRaises(ValueError):
            self.tool("codex", "list_agents", agent="claude")

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_git_ignored(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.request()
        files = subprocess.check_output(["git", "status", "--porcelain"], cwd=self.root, text=True)
        self.assertIn("Game.cs", files)
        self.assertNotIn("agent-bridge", files)

    def test_safe_retention(self):
        done = self.request()
        self.finish("claude", self.claim("claude", done["jobs"][0]["id"]))
        pending = self.request()
        cancel = self.request()
        self.tool("codex", "cancel_task", task_id=cancel["id"])
        artifacts = self.root / ".agent-bridge"
        media = artifacts / done["id"] / "media"
        media.mkdir()
        (media / "test.png").touch()
        (artifacts / "unrelated.md").touch()
        now = time.time()
        for age, expected in [(4, []), (8, [done["id"]]), (15, [cancel["id"]])]:
            with (
                patch("store.time.time", return_value=now + age * DAY),
                contextlib.closing(Store(self.root, "codex")) as store,
            ):
                self.assertEqual(store.run("cleanup")["deleted"], expected)
                self.assertFalse(media.exists())
        self.assertTrue((artifacts / pending["id"]).exists())
        self.assertTrue((artifacts / "unrelated.md").exists())
        with contextlib.closing(sqlite3.connect(db_path(self.root))) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)

    def test_notification_dedupe_and_retry(self):
        task = self.request()
        job = task["jobs"][0]["id"]
        now = int(time.time())
        with contextlib.closing(Store(self.root, "claude")) as store:
            for attempt in range(3):
                with patch("store.time.time", return_value=now + attempt * NOTIFY_DELAY):
                    self.assertEqual(store.run("next_notice")["job"], job)
                    self.assertIsNone(store.run("next_notice"))
            with patch("store.time.time", return_value=now + 4 * NOTIFY_DELAY):
                self.assertIsNone(store.run("next_notice"))
                store.run("retry", job_id=job)
                self.assertEqual(store.run("next_notice")["job"], job)

    def test_monitor_output_contains_only_reference(self):
        task = self.request()
        result = self.run_cli("watch", "claude", "--once")
        self.assertIn(task["jobs"][0]["id"], result.stdout)
        self.assertNotIn("Inspect reward", result.stdout)
        self.assertEqual(result.stdout.count("\n"), 1)
        self.assertEqual(self.run_cli("watch", "claude", "--once").stdout, "")

    def test_antigravity_sidecar(self):
        task = self.request(to="antigravity")
        with (
            contextlib.closing(Store(self.root, "antigravity")) as store,
            patch("receivers.subprocess.run") as run,
        ):
            dispatch(store)
            argv = run.call_args.args[0]
            self.assertEqual(argv[:2], ["agentapi", "new-conversation"])
            self.assertIn(task["jobs"][0]["id"], argv[-1])
            self.assertNotIn("Inspect reward", argv[-1])
            store.run("retry", job_id=task["jobs"][0]["id"])
            dispatch(store, conversation="conversation-id")
            self.assertEqual(run.call_args.args[0][:3], ["agentapi", "send-message", "conversation-id"])
        self.assertEqual(
            self.run_cli("watch", "antigravity", "--project", self.root.as_uri(), "--once").stdout, ""
        )

    def test_stdio_contract(self):
        messages = [
            {"method": "initialize", "id": 0, "params": {"protocolVersion": "2025-06-18"}},
            {"method": "notifications/initialized"},
            {"method": "tools/list", "id": 1},
            {
                "method": "tools/call",
                "id": 2,
                "params": {
                    "name": "request_task",
                    "arguments": {
                        "project": str(self.root),
                        "to": "claude",
                        "kind": "qa",
                        "request": "테스트",
                        "files": ["Game.cs"],
                    },
                },
            },
            {"method": "ping", "id": 3},
        ]
        data = "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)
        proc = subprocess.run(
            BRIDGE + ["mcp", "codex", "--legacy"], input=data, text=True, capture_output=True, check=True, timeout=10
        )
        output = list(map(json.loads, proc.stdout.splitlines()))
        self.assertEqual([m["id"] for m in output], [0, 1, 2, 3])
        self.assertEqual(output[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("claim_task", [t["name"] for t in output[1]["result"]["tools"]])
        self.assertFalse(output[2]["result"]["isError"])
        self.assertEqual(self.tool("claude", "check_inbox")["jobs"][0]["kind"], "qa")
        self.assertEqual(response("codex", {})["error"]["code"], -32600)

    @unittest.skipIf(os.name == "nt", "test fixture uses a POSIX script")
    def test_native_codex_protocol_and_api_login(self):
        binary = self.tmp / "codex"
        binary.write_text("#!/usr/bin/env python3\n" + (PLUGIN / "tests" / "fake_codex.py").read_text())
        binary.chmod(0o700)
        task = self.tool(
            "claude", "request_task", to="codex", kind="review", files=["Game.cs"], request="inspect"
        )
        with patch.dict(os.environ, FAKE_ACCOUNT="invalid"):
            self.run_cli("watch", "codex", "--once", "--codex-bin", str(binary))
        job = self.tool("codex", "check_inbox")["jobs"][0]
        self.assertEqual(job["state"], "queued")
        self.assertIn("Codex login or API key required", job["error"])
        self.run_cli("retry", job["id"])
        with patch.dict(os.environ, OPENAI_API_KEY="local-test", FAKE_ACCOUNT="apiKey"):
            self.run_cli("watch", "codex", "--once", "--codex-bin", str(binary))
        result = self.tool("claude", "get_context", task_id=task["id"])
        self.assertEqual(result["state"], "done")
        self.assertEqual(result["jobs"][0]["result"]["evidence"], "Game.cs line 1")
        self.assertEqual(self.tool("claude", "check_inbox")["jobs"][0]["kind"], "report")

    @unittest.skipIf(os.name == "nt", "test fixture uses a POSIX script")
    def test_codex_implementation_updates_review_snapshot(self):
        binary = self.tmp / "codex"
        binary.write_text("#!/usr/bin/env python3\n" + (PLUGIN / "tests" / "fake_codex.py").read_text())
        binary.chmod(0o700)
        task = self.tool(
            "antigravity",
            "request_task",
            to="codex",
            kind="implement",
            files=["Game.cs"],
            request="guard",
            reviewers=["claude"],
        )
        with patch.dict(os.environ, FAKE_JOB="implement", FAKE_ACCOUNT="chatgpt"):
            self.run_cli("watch", "codex", "--once", "--codex-bin", str(binary))
        context = self.tool("claude", "get_context", task_id=task["id"])
        self.assertEqual(self.file.read_text(), "implemented")
        self.assertTrue(context["snapshot_matches"])
        self.assertNotEqual(context["snapshot"], task["snapshot"])
        review = self.claim("claude", context["jobs"][-1]["id"])
        self.finish("claude", review)
        self.file.write_text("another change")
        self.assertFalse(self.tool("antigravity", "get_context", task_id=task["id"])["snapshot_matches"])

    def test_disabled_automation_does_not_start_an_mcp_worker(self):
        from receivers import CodexReceiver

        register(self.root)
        for agent in ("codex", "antigravity", "claude"):
            with self.assertRaises(ValueError):
                call(
                    agent,
                    "codex_receiver",
                    {"project": str(self.root), "action": "start"},
                    receiver=CodexReceiver(),
                )
