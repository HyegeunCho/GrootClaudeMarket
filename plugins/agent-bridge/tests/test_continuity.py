"""Long-lived project context, isolation, migration, and retention. No provider access."""

import json
import time
from unittest.mock import patch

from test_allocation_cases import OfflineCatalog
from test_subscription import Fixture
from test_work import task
from store import DAY, register
from continuity import merge


class MemoryHandoff(OfflineCatalog):
    def test_nine_offline_cli_jobs_continue_after_raw_cleanup_without_manual_checkpoint(self):
        host = self.endpoint("codex")
        options = {}
        for turn, agent in enumerate(("claude", "codex", "antigravity", "claude", "codex",
                                     "antigravity", "claude", "codex"), 1):
            started = host.call("request_task", **task(agent, f"long:{turn}", **options))
            if turn == 1:
                origin = started["group_id"]
                options["conversation_id"] = started["conversation_id"]
            done = host.call("wait_for_result", task_id=started["id"], seconds=6)
            self.assertEqual(done["state"], "done", done)
            memory = done["work"]["memory"]
            self.assertEqual(memory["turns"], turn)
            self.assertEqual(memory["goal"], "보상 중복 방지")
        self.assertEqual(len(done["history"]), 5)
        self.assertNotIn("step 1", json.dumps(done["history"]))
        self.assertFalse(self.codex.rows("SELECT 1 FROM work_notes"))
        self.assertEqual(len(self.codex.rows("SELECT 1 FROM job_auth")), 8)
        host.proc.stdin.close()
        host.proc.wait(timeout=4)
        with patch("store.time.time", return_value=time.time() + 90 * DAY):
            self.assertEqual(len(self.codex.run("cleanup")["deleted"]), 8)
        for table in ("jobs", "tasks", "chat_tasks", "work_events", "request_policy"):
            self.assertEqual(self.codex.rows("SELECT * FROM " + table), [])
        self.assertFalse(list((self.root / ".agent-bridge").glob("*/request.md")))
        other = self.endpoint("claude")
        with self.assertRaises(AssertionError):
            other.call("get_memory", **options)
        with self.assertRaises(AssertionError):
            other.call("request_task", **task("claude", "long:9", **options))
        archive, = other.call("list_work", query="보상 중복")["tasks"]
        self.assertTrue(archive["archived"])
        self.assertEqual(archive["conversation_id"], options["conversation_id"])
        self.assertEqual(other.call("list_work", query=origin)["tasks"][0]["group_id"], origin)
        reopened = other.call("open_work", group_id=origin)
        self.assertEqual(reopened["state"], "archived")
        self.assertEqual(reopened["tasks"][0]["work"]["memory"], memory)
        self.assertFalse(self.codex.rows("SELECT 1 FROM jobs"))
        new = other.call("request_task", **task("antigravity", "long:9", **options))
        last = other.call("wait_for_result", task_id=new["id"], seconds=6)
        self.assertEqual(last["state"], "done", last)
        self.assertFalse(last["history"])
        self.assertEqual(last["jobs"][0]["result"]["summary"], "step 9")
        latest = other.call("get_memory", **options)["memory"]
        self.assertEqual(latest["turns"], 9)
        self.assertEqual(latest["next_steps"], "")
        self.assertEqual(latest["brief"], "initial constraint and milestone 9")
        self.assertEqual(self.endpoint("codex").call("get_memory", **options)["memory"], latest)

    def test_file_scope_new_conversation_and_explicit_forget(self):
        host = self.endpoint("codex")
        original = host.call("request_task", **task("claude", "long:1"))
        cid = {"conversation_id": original["conversation_id"]}
        host.call("wait_for_result", task_id=original["id"], seconds=5)
        scoped = host.call("request_task", **task("claude", files=["Game.cs"], scope="files", **cid))
        result = host.call("wait_for_result", task_id=scoped["id"], seconds=5)
        self.assertEqual(result["state"], "done")
        self.assertNotIn("memory", result["work"])
        self.assertNotIn("보상 중복", json.dumps(result, ensure_ascii=False))
        self.assertEqual(host.call("get_memory", **cid)["memory"]["turns"], 1)
        fresh = host.call("request_task", **task("codex"))
        fresh = host.call("wait_for_result", task_id=fresh["id"], seconds=5)
        self.assertNotIn("보상 중복", json.dumps(fresh, ensure_ascii=False))
        self.assertNotEqual(fresh["conversation_id"], cid["conversation_id"])
        outsider = self.endpoint("antigravity")
        with self.assertRaises(AssertionError):
            outsider.call("forget_memory", **cid)
        host.call("forget_memory", **cid)
        self.assertFalse(self.codex.rows("SELECT 1 FROM memory_links WHERE conversation=?", cid["conversation_id"]))
        with self.assertRaises(AssertionError):
            self.endpoint("codex").call("get_memory", **cid)
        self.assertEqual(host.call("get_context", task_id=original["id"])["state"], "done")
        self.assertEqual(host.call("get_memory", conversation_id=fresh["conversation_id"])["memory"]["turns"], 1)


class MemoryStore(Fixture):
    def finish(self, conversation=None, state="done", delta=None):
        item = task("claude", "temporary input, never store verbatim", label="A")
        if conversation:
            item["conversation_id"] = conversation
        group = self.codex.run("request_group", tasks=[item])
        claim = self.claude.run("claim_chat", group_id=group["group_id"], owner="codex")
        return self.claude.run("submit_result", job_id=claim["job_id"], token=claim["token"],
                               status=state, summary="verification complete", evidence="API_KEY=test_secret",
                               continuity=delta)

    def test_fallback_is_idempotent_after_upgrade_and_forget(self):
        item = self.finish()
        cid = item["conversation_id"]
        self.codex.run("forget_memory", conversation_id=cid)
        # Simulate an existing 3.1 registration with only the original task tables.
        self.codex.db.execute("DELETE FROM memory_seed")
        for _ in range(3):
            store = self.store("codex")
            memory = store.run("get_memory", conversation_id=cid)["memory"]
            self.assertEqual(memory["turns"], 1)
            self.assertEqual(memory["first_result"], "verification complete")
            self.assertEqual(memory["brief"], "verification complete")
            self.assertNotIn("test_secret", json.dumps(memory))
            self.assertNotIn("temporary input", json.dumps(memory))
        store.run("forget_memory", conversation_id=cid)
        with self.assertRaises(ValueError):
            self.store("codex").run("get_memory", conversation_id=cid)

    def test_registration_isolation_and_failed_result_does_not_overwrite_decisions(self):
        item = self.finish(delta={"goal": "preserve", "next_steps": "verify"})
        key = item["conversation_id"]
        self.finish(key, "blocked", {"goal": "ignore", "next_steps": ""})
        mem = self.codex.run("get_memory", conversation_id=key)["memory"]
        self.assertEqual((mem["goal"], mem["next_steps"], mem["incomplete"]["state"]),
                         ("preserve", "verify", "blocked"))
        self.codex.run("unregister")
        register(self.root)
        reopened = self.store("codex")
        self.assertFalse(reopened.run("list_work")["tasks"])
        with self.assertRaises(ValueError):
            reopened.run("open_work", group_id=item["group_id"])
        with self.assertRaises(ValueError):
            reopened.run("get_memory", conversation_id=key)
        with self.assertRaises(ValueError):
            reopened.run("request_group", tasks=[task(label="A", conversation_id=key)])

    def test_automatic_summary_masks_common_credential_formats(self):
        record = {"summary": "Authorization: Bearer should_hide_header",
                  "evidence": 'OPENAI_API_KEY=should_hide_env and "token": "should hide json"',
                  "continuity": {"goal": "keep this", "brief": "basic should_hide_auth",
                                 "next_steps": "-----BEGIN PRIVATE KEY-----"}}
        memory = merge({}, [record], "done", [], "t", 1)
        self.assertNotIn("should", json.dumps(memory))
        self.assertIn("keep this", json.dumps(memory))

    def test_delayed_parallel_summary_and_invalid_fields_cannot_erase_newer_decisions(self):
        first = {"brief": "new brief", "decisions": [{"topic": "format", "value": "v2"}],
                 "next_steps": "verify offline"}
        memory = merge({}, [{"continuity": first}], "done", [], "new", 1)
        late = {"brief": "old brief", "decisions": [{"topic": "format", "value": "v1"},
                                                     {"topic": "legacy", "value": "readable"}],
                "next_steps": ""}
        memory = merge(memory, [{"summary": "parallel", "continuity": late, "memory_base": None}],
                       "done", [], "parallel", 2)
        invalid = {"decisions": [{"topic": "format", "value": "-----BEGIN PRIVATE KEY-----"}],
                   "next_steps": "   "}
        memory = merge(memory, [{"continuity": invalid}], "done", [], "last", 3)
        self.assertEqual(memory["brief"], "new brief")
        self.assertEqual(memory["next_steps"], "verify offline")
        self.assertEqual(memory["milestones"], ["parallel"])
        self.assertEqual(memory["decisions"], [first["decisions"][0], late["decisions"][1]])

    def test_bounded_rolling_context_after_a_thousand_steps(self):
        memory = {}
        for i in range(1000):
            delta = {"goal": f"goal {i}", "brief": "a" * 2500, "next_steps": "b" * 900,
                     "decisions": [{"topic": str(i), "value": "c" * 300}]}
            memory = merge(memory, [{"summary": f"step {i} " + "d" * 1200, "evidence": "f" * 900,
                                      "continuity": delta}], "done", [f"{i}.cs"], str(i), i)
        self.assertEqual(memory["turns"], 1000)
        self.assertEqual(memory["goal"], "goal 0")
        self.assertEqual(len(memory["brief"]), 1500)
        self.assertEqual(len(memory["observed_files"]), 12)
        self.assertEqual(len(memory["decisions"]), 20)
        self.assertEqual(len(memory["milestones"]), 6)
        self.assertEqual(memory["decisions"][0]["topic"], "0")
        self.assertEqual(memory["decisions"][-1]["topic"], "999")
        self.assertLess(len(json.dumps(memory)), 16000)
        remove = {"decisions": [{"topic": "0", "value": ""}]}
        memory = merge(memory, [{"continuity": remove}], "done", [], "final", 1001)
        self.assertNotIn("0", [d["topic"] for d in memory["decisions"]])
