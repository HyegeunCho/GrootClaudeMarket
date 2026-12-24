"""Normal chat MCP transport, with isolated CLI peers and no external service calls."""
import json
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from test_delivery import Endpoint
from test_gameops import PNG
from test_subscription import Fixture, PLUGIN
import subscription
from chat import Chat
from protocol import call
from store import AGENTS, register, verify_png


def assignment(agent, **options):
    return dict({"label": agent, "to": agent, "kind": "analysis", "request": "inspect"}, **options)


class ChatTests(Fixture):
    def setUp(self):
        super().setUp()
        self.runtime = Chat()
        self.stack.callback(self.runtime.close)

    def send(self, name, sender="claude", **args):
        return call(sender, name, dict(project=str(self.root), **args), chat=self.runtime)

    @unittest.skipIf(os.name == "nt", "POSIX executable fixtures")
    def test_all_three_packaged_mcp_clients_collect_three_cli_results(self):
        register(self.root, automatic=False)
        for name in AGENTS:
            binary = self.home / name
            fixture = "fake_codex.py" if name == "codex" else "fake_subscription.py"
            binary.write_text("#!" + sys.executable + "\n" + Path(__file__).with_name(fixture).read_text())
            binary.chmod(0o700)
            subscription.config_path(name).write_text(json.dumps({"command": str(binary)}))
        tasks = [assignment("antigravity", model="gemini-test", effort="high"),
                 assignment("claude", model="opus", effort="medium"),
                 assignment("codex", model="test-model", effort="high")]
        for sender in AGENTS:
            client = Endpoint(self.stack, self.root, os.environ.copy(), PLUGIN, sender)
            self.assertTrue(client.call("list_agents")["groups"])
            group = client.call("request_group", tasks=tasks)
            self.assertEqual(group["execution"], "cli")
            reply = client.call("wait_for_group", group_id=group["group_id"], seconds=6)
            self.assertEqual(reply["state"], "done", reply)
            self.assertEqual([t["label"] for t in reply["tasks"]], [t["label"] for t in tasks])
            self.assertEqual([t["jobs"][0]["result"]["summary"] for t in reply["tasks"]],
                             ["gemini-test", "opus", "검사 완료"])
            for task in reply["tasks"]:
                self.assertEqual(task["owner"], sender)
                self.assertEqual(len(task["jobs"]), 1)
                self.assertEqual(task["jobs"][0]["mode"], "cli")
            self.assertEqual(client.call("check_inbox")["jobs"], [])

    def test_validation_before_dispatch_and_no_desktop_steal(self):
        items = [assignment("codex"), assignment("antigravity", permission="edit")]
        for invalid in [items, [items[0], items[0]], [dict(items[0], extra=True)],
                        [dict(items[0], png_output="x.png")], [dict(items[0], kind="implement", png_output="../x.png")]]:
            with self.assertRaises(ValueError):
                self.send("request_group", tasks=invalid)
        self.assertEqual(self.codex.rows("SELECT id FROM tasks"), [])
        self.assertFalse(list((self.root / ".agent-bridge").glob("*/request.md")))
        group = self.claude.run("request_group", tasks=items[:1])
        job = group["tasks"][0]["jobs"][0]
        self.assertEqual(self.codex.run("check_inbox")["jobs"], [])
        with self.assertRaises(ValueError):
            self.codex.run("claim_task", job_id=job["id"])
        self.assertIsNone(self.codex.run("next_notice"))
        with self.assertRaises(ValueError):
            self.send("get_group_results", sender="codex", group_id=group["group_id"])
        self.assertEqual(self.send("cancel_group", group_id=group["group_id"])["state"], "cancelled")

    def test_parallel_read_mixed_results_and_cooperative_cancel(self):
        both = threading.Barrier(3, timeout=5)
        finish = threading.Event()

        def answer(store, claim, profile):
            both.wait()
            self.assertTrue(finish.wait(5))
            return dict(status="done", summary=store.agent)
        with patch.object(subscription, "execute", side_effect=answer):
            group = self.send("request_group", tasks=[assignment("codex"), assignment("claude")])
            args = dict(group_id=group["group_id"])
            both.wait()
            try:
                self.assertEqual(self.send("get_group_status", **args)["state"], "running")
                result = self.send("cancel_group", label="codex", **args)
                self.assertTrue(result["tasks"][0]["stop_requested"])
            finally:
                finish.set()
            result = self.send("wait_for_group", seconds=3, **args)
        self.assertEqual(result["state"], "mixed")
        self.assertEqual([t["state"] for t in result["tasks"]], ["interrupted", "done"])
        self.assertEqual(self.send("get_group_results", **args)["tasks"][1]["jobs"][0]["result"]["summary"], "claude")

    def test_current_chat_single_followup_and_reviewer(self):
        def answer(store, claim, profile):
            return dict(status="done", summary=store.agent, evidence="mock")
        with patch.object(subscription, "execute", side_effect=answer):
            one = self.send("request_task", to="claude", kind="implement", request="edit",
                            model="opus", effort="high", reviewers=["antigravity"])
            done = self.send("wait_for_result", task_id=one["id"], seconds=4)
            self.assertEqual(done["state"], "done")
            self.assertEqual([j["kind"] for j in done["jobs"]], ["implement", "review"])
            group = self.send("request_group", tasks=[assignment("claude", conversation_id=one["conversation_id"])])
            result = self.send("wait_for_group", group_id=group["group_id"], seconds=4)["tasks"][0]
            self.assertEqual(result["jobs"][0]["model"], "sonnet")
            self.assertNotIn("effort", result["jobs"][0])
            self.assertEqual(len(result["history"]), 2)

    def test_resume_two_connections_and_one_claim(self):
        group = self.claude.run("request_group", tasks=[assignment("codex")])
        other = Chat()
        self.stack.callback(other.close)
        with patch.object(subscription, "execute", return_value=dict(status="done", summary="one")) as execute:
            for client in (self.runtime, other):
                client.schedule(self.claude, group)
            result = self.send("wait_for_group", group_id=group["group_id"], seconds=5)
            self.assertEqual(result["state"], "done")
            self.assertEqual(execute.call_count, 1)
        self.assertEqual(self.send("get_group_results", group_id=group["group_id"]), result)

    def test_failure_releases_lock_and_keeps_other_results(self):
        def answer(store, claim, profile):
            if store.agent == "codex":
                raise RuntimeError("CLI failure")
            return {"status": "done", "summary": "ok"}
        with patch.object(subscription, "execute", side_effect=answer):
            group = self.send("request_group", tasks=[assignment(a, kind="implement") for a in AGENTS[:2]])
            result = self.send("wait_for_group", group_id=group["group_id"], seconds=5)
        self.assertEqual([t["state"] for t in result["tasks"]], ["blocked", "done"])
        self.assertEqual(self.claude.rows("SELECT job FROM locks"), [])

    def test_broken_export_does_not_strand_a_lease(self):
        def answer(store, claim, profile):
            store.export = lambda *args: (_ for _ in ()).throw(OSError("cannot export"))
            return {"status": "done", "summary": "ok"}
        with patch.object(subscription, "execute", side_effect=answer):
            task = self.send("request_task", to="claude", kind="implement", request="edit")
            result = self.send("wait_for_result", task_id=task["id"], seconds=5)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(self.claude.rows("SELECT job FROM locks"), [])

    def test_invalid_png_fails_even_on_success_and_real_png_passes(self):
        def answer(store, claim, profile):
            path = self.root / claim["context"]["png_output"]
            if store.agent == "antigravity":
                path.write_bytes(b"not a PNG")
            if store.agent == "codex":
                path.write_bytes(PNG)
            return {"status": "done", "summary": "ok"}
        tasks = [assignment(a, kind="implement", png_output=a + ".png") for a in AGENTS]
        with patch.object(subscription, "execute", side_effect=answer):
            group = self.send("request_group", tasks=tasks)
            result = self.send("wait_for_group", group_id=group["group_id"], seconds=5)
        self.assertEqual([t["state"] for t in result["tasks"]], ["done", "blocked", "blocked"])
        self.assertIn("1x1", result["tasks"][0]["jobs"][0]["result"]["evidence"])
        with self.assertRaises(ValueError):
            self.send("request_group", tasks=tasks[:1])
        output = self.root / "corrupt.png"
        output.write_bytes(PNG[:-3])
        with self.assertRaises(ValueError):
            verify_png(output)
