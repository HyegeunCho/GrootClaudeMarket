"""Memory controls across independent stdio senders and the command line. Disposable projects only."""

import json
import os
import subprocess
import sys
import time
from unittest.mock import patch

from test_allocation_cases import OfflineCatalog
from test_subscription import Fixture
from test_work import task
from store import DAY, register
from protocol import call


class MemoryControls(OfflineCatalog):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, HOME=str(self.home)))
        for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
            os.environ.pop(key, None)
        self.bridge = [sys.executable, "-I", "-B", str(self.plugin / "scripts/bridge.py")]

    def cli(self, *args, cwd=None, ok=True, text=False):
        result = subprocess.run(self.bridge + list(args) + ([] if text else ["--json"]),
                                cwd=cwd or self.root, timeout=15, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return (result.stdout if text else json.loads(result.stdout)) if ok else result.stderr

    def done(self, host, request="long:1", **kwargs):
        item = host.call("request_task", **task("claude", request, **kwargs))
        result = host.call("wait_for_result", task_id=item["id"], seconds=8)
        self.assertEqual(result["state"], "done", result)
        return item

    def test_help_without_registration_then_all_three_hosts_show_and_forget(self):
        before = self.cli("help", cwd=self.home)
        self.assertIn("agent-bridge status", before["commands"])
        expected = self.cli("memory", "help", cwd=self.home)
        self.assertEqual(expected, self.cli("help", "memory", cwd=self.home))
        self.assertIn("agent-bridge memory reset <ID>", self.cli("memory", text=True, cwd=self.home))
        for sender in ("claude", "antigravity", "codex"):
            host = self.endpoint(sender)
            self.assertTrue({"bridge_help", "memory_stats", "list_memories", "get_memory", "forget_memory",
                             "clear_memory", "reset_memory"} <= host.tools)
            result = host.rpc("tools/call", {"name": "bridge_help", "arguments": {"topic": "memory"}})
            self.assertFalse(result["isError"])
            self.assertEqual(json.loads(result["content"][0]["text"]), expected)
            item = self.done(host)
            cid = item["conversation_id"]
            row, = host.call("list_memories", query="보상 중복")["memories"]
            self.assertEqual(row["conversation_id"], cid)
            self.assertEqual(host.call("get_memory", conversation_id=cid)["memory"]["goal"], "보상 중복 방지")
            self.assertEqual(host.call("forget_memory", conversation_id=cid)["forgotten"], cid)
            self.assertEqual(host.call("memory_stats")["count"], 0)
            self.assertEqual(host.call("get_context", task_id=item["id"])["state"], "done")
        self.assertEqual(len(self.cli("memory", "list", "--include-history")["memories"]), 3)

    def test_status_views_match_and_never_print_memory_contents(self):
        host = self.endpoint("claude")
        self.assertEqual(self.cli("memory", "stats")["summary_bytes"], 0)
        entry = self.done(host)
        cid = entry["conversation_id"]
        self.done(host, "long:2", conversation_id=cid)
        report = host.call("memory_stats")
        self.assertEqual(report["count"], 1)
        self.assertTrue(report["last_updated"])
        stored = self.codex.one("SELECT summary FROM work_memory")["summary"]
        self.assertEqual(report["summary_bytes"], len(stored.encode("utf-8")))
        for status in (self.cli("status", "--local"), self.cli("status"), host.call("account_status")):
            self.assertEqual(status["memory"], report)
            self.assertIn("agent-bridge memory clear", report["commands"])
            self.assertNotIn("보상 중복", json.dumps(status, ensure_ascii=False))
        for options in (("--text",), ("--local", "--text")):
            rendered = self.cli("status", *options, text=True)
            self.assertIn("자동 요약 1건", rendered)
            self.assertIn("agent-bridge memory help", rendered)
            self.assertIn("마지막 갱신", rendered)
            self.assertNotIn("보상 중복", rendered)
        self.assertEqual(self.cli("memory", "list")["memories"][0]["turns"], 2)
        self.assertIn("보상 중복 방지", self.cli("memory", "show", cid, text=True))
        self.assertEqual(self.cli("memory", "show", cid)["memory"]["turns"], 2)
        self.assertEqual(self.cli("memory", "forget", cid)["forgotten"], cid)
        self.cli("memory", "show", cid, ok=False)
        self.assertIn("자동 요약 0건", self.cli("memory", "stats", text=True))

    def test_reset_is_scoped_and_preserves_siblings_user_files_and_other_projects(self):
        host = self.endpoint("codex")
        pair = host.call("request_group", tasks=[task("claude", "long:1", label="A"), task("codex", label="B")])
        a, b = host.call("wait_for_group", group_id=pair["group_id"], seconds=8)["tasks"]
        self.assertEqual([a["state"], b["state"]], ["done", "done"])
        cid = a["conversation_id"]
        self.done(host, "long:2", conversation_id=cid)
        host.call("checkpoint", task_id=a["id"], summary="saved note")
        folder = self.root / ".agent-bridge" / a["id"]
        extra = folder / "keep.txt"
        extra.write_text("owned")
        preview = self.cli("memory", "reset", cid)
        self.assertTrue(preview["preview"])
        self.assertEqual((preview["summaries"], preview["tasks"], preview["manual_checkpoints"], preview["bridge_exports"]),
                         (1, 2, 1, 4))
        self.assertTrue((folder / "request.md").exists())
        self.cli("memory", "reset", b["conversation_id"], "--confirm", preview["confirmation"], ok=False)
        other = self.home / "other"
        other.mkdir()
        register(other)
        self.cli("memory", "reset", cid, "--project", str(other), "--confirm", preview["confirmation"], ok=False)
        self.assertEqual(self.cli("memory", "stats", "--project", str(other))["count"], 0)
        host.call("checkpoint", task_id=a["id"], summary="new decision")
        self.cli("memory", "reset", cid, "--confirm", preview["confirmation"], ok=False)
        latest = self.cli("memory", "reset", cid)
        self.assertEqual(latest["manual_checkpoints"], 2)
        done = self.cli("memory", "reset", cid, "--confirm", latest["confirmation"])
        self.assertTrue(done["deleted"])
        self.assertEqual(self.cli("memory", "stats")["count"], 1)
        self.assertEqual(list(folder.iterdir()), [extra])
        self.assertEqual(self.file.read_text(), "원본")
        remaining = host.call("open_work", group_id=pair["group_id"])["tasks"]
        self.assertEqual([r["id"] for r in remaining], [b["id"]])
        self.assertFalse(self.codex.rows("SELECT task FROM request_policy WHERE conversation=?", cid))
        self.assertFalse(self.codex.rows("SELECT task FROM work_notes"))
        self.assertFalse(self.codex.rows("PRAGMA foreign_key_check"))
        self.cli("memory", "reset", cid, "--confirm", latest["confirmation"], ok=False)

    def test_changed_or_linked_markdown_is_not_treated_as_an_original_export(self):
        item = self.done(self.endpoint("claude"))
        cid = item["conversation_id"]
        request = self.root / ".agent-bridge" / item["id"] / "request.md"
        preview = self.cli("memory", "reset", cid)
        request.unlink()
        request.symlink_to(self.file)
        self.cli("memory", "reset", cid, "--confirm", preview["confirmation"], ok=False)
        self.assertTrue(request.is_symlink())
        request.unlink()
        request.write_text("user changes")
        self.cli("memory", "reset", cid, "--confirm", preview["confirmation"], ok=False)
        current = self.cli("memory", "reset", cid)
        self.assertEqual(current["modified_exports_preserved"], 1)
        self.cli("memory", "reset", cid, "--confirm", current["confirmation"])
        self.assertEqual(request.read_text(), "user changes")
        self.assertEqual(self.file.read_text(), "원본")
        self.assertEqual(self.cli("memory", "stats")["count"], 0)

    def test_project_clear_previews_and_requires_current_scope(self):
        left, right = self.endpoint("claude"), self.endpoint("antigravity")
        item = self.done(left)
        cid = item["conversation_id"]
        left.call("checkpoint", task_id=item["id"], summary="keep")
        with self.assertRaises(AssertionError):
            right.call("reset_memory", conversation_id=cid)
        first = right.call("clear_memory")
        self.assertEqual(first["summaries"], 1)
        self.assertTrue(first["preview"])
        self.done(right, "inspect")
        with self.assertRaises(AssertionError):
            right.call("clear_memory", confirm=first["confirmation"])
        left_preview = left.call("clear_memory")
        with self.assertRaises(AssertionError):
            right.call("clear_memory", confirm=left_preview["confirmation"])
        latest = self.cli("memory", "clear")
        self.assertEqual(latest["summaries"], 2)
        self.assertEqual(self.cli("memory", "list", "--limit", "1")["next_offset"], 1)
        self.assertIsNone(self.cli("memory", "list", "--limit", "1", "--offset", "1")["next_offset"])
        self.assertTrue(self.cli("memory", "clear", "--confirm", latest["confirmation"])["deleted"])
        self.assertEqual(left.call("memory_stats")["count"], 0)
        self.assertEqual(self.codex.one("SELECT body FROM work_notes")["body"], "keep")
        self.assertEqual(left.call("get_context", task_id=item["id"])["work"]["memory"], {})
        right.call("open_work", group_id=item["group_id"])
        preview = right.call("reset_memory", conversation_id=cid)
        self.assertEqual((preview["summaries"], preview["tasks"]), (0, 1))
        self.assertTrue(right.call("reset_memory", conversation_id=cid, confirm=preview["confirmation"])["deleted"])
        self.assertFalse(self.codex.rows("SELECT task FROM work_notes"))
        self.done(left)
        preview = right.call("clear_memory")
        self.assertTrue(right.call("clear_memory", confirm=preview["confirmation"])["deleted"])
        self.assertEqual(left.call("memory_stats")["count"], 0)

    def test_block_running_or_held_and_reset_archive_with_cross_app_selection(self):
        left, right = self.endpoint("claude"), self.endpoint("codex")
        item = self.done(left)
        cid = item["conversation_id"]
        pending = left.call("request_task", **task("codex", require_approval=1, conversation_id=cid))
        for operation in (("forget", cid), ("reset", cid), ("clear",)):
            self.assertIn("대기", self.cli("memory", *operation, ok=False))
        self.assertEqual(left.call("memory_stats")["count"], 1)
        left.call("cancel_task", task_id=pending["id"])
        with patch("store.time.time", return_value=time.time() + 90 * DAY):
            self.codex.run("cleanup")
        row, = right.call("list_memories")["memories"]
        self.assertTrue(row["archived"])
        with self.assertRaises(AssertionError):
            right.call("get_memory", conversation_id=cid)
        right.call("open_work", group_id=row["group_id"])
        self.assertEqual(right.call("get_memory", conversation_id=cid)["memory"]["turns"], 1)
        preview = right.call("reset_memory", conversation_id=cid)
        self.assertEqual(preview["tasks"], 0)
        right.call("reset_memory", conversation_id=cid, confirm=preview["confirmation"])
        self.assertFalse(left.call("list_work")["tasks"])


class MemoryBoundaries(Fixture):
    def test_no_retention_side_effects_or_reset_while_sibling_is_pending(self):
        paired = self.codex.run("request_group", tasks=[
            task("claude", label="A"), task("codex", label="B", require_approval=1)])
        a, b = paired["tasks"]
        claim = self.claude.run("claim_chat", group_id=paired["group_id"], owner="codex")
        self.claude.run("submit_result", job_id=claim["job_id"], token=claim["token"],
                        status="done", summary="first")
        cid = a["conversation_id"]
        with self.assertRaisesRegex(ValueError, "같은 그룹"):
            self.codex.run("reset_memory", conversation_id=cid)
        self.codex.run("cancel_task", task_id=b["id"])
        with patch("store.time.time", return_value=time.time() + 90 * DAY):
            self.assertEqual(self.codex.run("memory_stats")["count"], 1)
            self.assertEqual(self.codex.run("reset_memory", conversation_id=cid)["tasks"], 1)
            self.assertEqual(len(self.codex.rows("SELECT id FROM tasks")), 2)

    def test_no_gameops_or_unregistered_memory_access_and_no_arbitrary_confirm(self):
        for tool in ("memory_stats", "list_memories", "clear_memory", "reset_memory", "bridge_help"):
            with self.assertRaises(ValueError):
                call("gameops", tool, {"project": str(self.root)})
        with self.assertRaises(ValueError):
            self.codex.run("clear_memory", confirm="yes")
        with self.assertRaises(ValueError):
            self.store("terminal").run("list_agents")
