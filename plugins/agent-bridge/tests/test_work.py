"""Packaged MCP servers with independent clients and offline CLI processes."""

import json
import os
import select
import signal
import time
from unittest.mock import patch

from test_allocation_cases import OfflineCatalog
from store import DAY, register


def task(agent="claude", request="inspect", **options):
    profiles = {"claude": ("opus", "medium"), "antigravity": ("gemini-test", "high"),
                "codex": ("test-model", "high")}
    model, effort = profiles[agent]
    return dict({"to": agent, "kind": "analysis", "model": model, "effort": effort,
                 "request": request}, **options)


def decision(state):
    return {"task_id": state["id"], "checkpoint_id": state["control"]["checkpoint_id"]}


class WorkTests(OfflineCatalog):
    def wait_event(self, host, group, kind):
        after = 0
        end = time.monotonic() + 5
        while time.monotonic() < end:
            page = host.call("wait_for_events", group_id=group, after=after, seconds=1)
            self.assertTrue(all(e["seq"] > after for e in page["events"]))
            after = page["cursor"]
            if any(e["event"] == kind for e in page["events"]):
                return page
            if page["state"] != "running":
                break
        self.fail(str(page))

    def test_live_pause_steer_question_approval_handoff_and_fresh_followup(self):
        first = self.endpoint("codex")
        item = first.call("request_task", **task(request="interactive", kind="implement", files=["Game.cs"]))
        gid = item["group_id"]
        key = item["id"]
        page = self.wait_event(first, gid, "tool_started")
        self.assertEqual(page["state"], "running")
        self.assertNotIn("never-log", json.dumps(page))
        self.assertEqual(first.call("get_progress", group_id=gid)["tasks"][0]["jobs"][0]["state"], "claimed")
        end = time.monotonic() + 2
        while not (self.root / "created.txt").exists() and time.monotonic() < end:
            time.sleep(0.02)
        first.call("pause_task", task_id=key)
        paused = first.call("wait_for_result", task_id=key, seconds=4)
        self.assertEqual(paused["state"], "paused", paused)
        self.assertFalse(self.codex.rows("SELECT * FROM locks"))
        self.assertIn("created.txt", json.dumps(first.call("get_changes", task_id=key)))
        first.proc.stdin.close()
        first.proc.wait(timeout=4)
        second = self.endpoint("antigravity")
        recent = second.call("list_work")["tasks"]
        self.assertEqual((recent[0]["group_id"], recent[0]["state"]), (gid, "paused"))
        with self.assertRaises(AssertionError):
            second.call("get_context", task_id=key)
        view = second.call("open_work", group_id=gid)
        self.assertEqual(view["state"], "paused")
        second.call("checkpoint", task_id=key, summary="decided v2")
        steered = second.call("steer_task", task_id=key, instruction="keep compatibility")
        with self.assertRaises(AssertionError):
            second.call("resume_task", **decision(paused))
        second.call("resume_task", **decision(steered), model="sonnet", effort="high")
        question = second.call("wait_for_result", task_id=key, seconds=5)
        self.assertEqual(question["state"], "waiting_user", question)
        self.assertEqual(question["control"]["question"], "Which format?")
        with self.assertRaises(AssertionError):
            second.call("resume_task", **decision(question))
        second.call("respond_task", **decision(question), answer="v2")
        pending = second.call("wait_for_result", task_id=key, seconds=5)
        self.assertEqual(pending["state"], "waiting_approval", pending)
        self.assertEqual(pending["control"]["question"], "Apply v2?")
        third = self.endpoint("claude")
        third.call("open_work", group_id=gid)
        third.call("approve_task", **decision(pending), decision="approve")
        with self.assertRaises(AssertionError):
            second.call("approve_task", **decision(pending), decision="approve")
        result = third.call("wait_for_result", task_id=key, seconds=5)
        self.assertEqual(result["state"], "done", result)
        self.assertEqual(result["jobs"][0]["model"], "sonnet")
        self.assertEqual(result["jobs"][0]["result"]["summary"], "v2 complete")
        self.assertFalse((self.root / "late.txt").exists())
        follow = third.call("request_task", **task("antigravity", "follow", conversation_id=item["conversation_id"]))
        done = third.call("wait_for_result", task_id=follow["id"], seconds=5)
        self.assertEqual(done["jobs"][0]["result"]["summary"], "continued", done)
        self.assertEqual(done["jobs"][0]["permission"], "read")
        self.assertEqual(self.endpoint("claude").call("open_work", group_id=gid)["state"], "done")
        self.assertEqual(second.call("get_group_results", group_id=gid)["state"], "done")

    def test_approval_before_dispatch_rejection_and_snapshot_guard(self):
        host = self.endpoint("claude")
        args = task("codex", require_approval=1, files=["Game.cs"])
        item = host.call("request_task", **args)
        self.assertEqual(item["state"], "waiting_approval")
        self.assertFalse(self.codex.rows("SELECT * FROM job_auth"))
        self.file.write_text("external edit")
        with self.assertRaises(AssertionError):
            host.call("approve_task", **decision(item), decision="approve")
        state = host.call("approve_task", **decision(item), decision="reject")
        self.assertEqual(state["state"], "cancelled")
        item = host.call("request_task", **args)
        host.call("approve_task", **decision(item), decision="approve")
        self.assertEqual(host.call("wait_for_result", task_id=item["id"], seconds=5)["state"], "done")

    def test_three_cli_event_adapters_paging_and_privacy(self):
        host = self.endpoint("antigravity")
        jobs = [task(a, label=a) for a in ("codex", "claude", "antigravity")]
        group = host.call("request_group", tasks=jobs)
        gid = group["group_id"]
        status = host.call("wait_for_group", group_id=gid, seconds=6)
        self.assertEqual(status["state"], "done", status)
        events, cursor = [], 0
        while True:
            page = host.call("get_events", group_id=gid, after=cursor, limit=2)
            events.extend(page["events"])
            cursor = page["cursor"]
            if not page["more"]:
                break
        self.assertEqual([e["seq"] for e in events], sorted({e["seq"] for e in events}))
        self.assertEqual({e["agent"] for e in events if e["event"] == "tool_started"},
                         {"codex", "claude", "antigravity"})
        self.assertNotIn("never-log", json.dumps(events))
        for agent in ("claude", "antigravity"):
            tools = [(e["event"], e["detail"]) for e in events if e["agent"] == agent and e["event"].startswith("tool_")]
            self.assertIn(("tool_started", {"category": "read", "path": "Game.cs"}), tools)
        self.assertEqual(tools, [("tool_started", {"category": "read", "path": "Game.cs"}),
                                 ("tool_finished", {"category": "read", "path": "Game.cs"}),
                                 ("tool_started", {"category": "command"})])

    def test_mcp_cancel_while_waiting_and_progress_notifications(self):
        host = self.endpoint("codex")
        item = host.call("request_task", **task("antigravity", "interactive"))
        self.wait_event(host, item["group_id"], "tool_started")
        def send(i, tool, **args):
            params = {"name": tool, "arguments": {"project": str(self.root), **args}}
            if i == 31:
                params["_meta"] = {"progressToken": "watch-7"}
            rpc = {"jsonrpc": "2.0", "method": "tools/call", "params": params, "id": i}
            host.proc.stdin.write(json.dumps(rpc) + "\n")
            host.proc.stdin.flush()

        send(31, "wait_for_group", group_id=item["group_id"], seconds=15)
        self.assertTrue(select.select([host.proc.stdout], [], [], 2)[0])
        progress = json.loads(host.proc.stdout.readline())
        self.assertEqual(progress["method"], "notifications/progress")
        self.assertEqual(progress["params"]["progressToken"], "watch-7")
        start = time.monotonic()
        send(32, "cancel_group", group_id=item["group_id"], label="A")
        replies = {}
        while len(replies) < 2:
            msg = json.loads(host.proc.stdout.readline())
            if "id" in msg:
                replies[msg["id"]] = json.loads(msg["result"]["content"][0]["text"])
        self.assertLess(time.monotonic() - start, 4)
        self.assertEqual(replies[31]["state"], "interrupted")
        self.assertTrue(replies[32]["tasks"][0]["stop_requested"])

    def start_long_edit(self, host, target="claude"):
        # The offline peer writes late.txt after 8 seconds unless its process is stopped.
        item = host.call("request_task", **task(target, "interactive", kind="implement"))
        self.wait_event(host, item["group_id"], "tool_started")
        return item

    def test_closing_the_app_stops_the_cli_and_frees_the_project(self):
        for target in ("claude", "codex"):
            for number in (signal.SIGTERM, signal.SIGINT):
                host = self.endpoint("codex")
                (self.root / "late.txt").unlink(missing_ok=True)
                if target == "codex":
                    item = host.call("request_task", **task(target, "hang", kind="implement"))
                    self.wait_event(host, item["group_id"], "tool_started")
                else:
                    item = self.start_long_edit(host, target)
                start = time.monotonic()
                host.proc.send_signal(number)
                host.proc.wait(timeout=6)
                self.assertLess(time.monotonic() - start, 6)
                state = self.codex.run("get_context", task_id=item["id"])
                self.assertEqual(state["state"], "blocked", (target, state["jobs"][0]))
                self.assertIn("Inspect partial edits", state["jobs"][0]["result"]["evidence"])
                self.assertFalse(self.codex.rows("SELECT * FROM locks"))

    def test_killed_app_frees_the_project_once_its_cli_is_gone(self):
        host = self.endpoint("codex")
        item = self.start_long_edit(host)
        host.proc.kill()
        host.proc.wait(timeout=3)
        now = time.time()
        with patch("store.time.time", return_value=now + 60):
            # The orphaned CLI may still be editing.
            self.assertEqual(self.codex.run("get_status", task_id=item["id"])["jobs"][0]["state"], "claimed")
            end = time.monotonic() + 12
            state = "running"
            while state == "running" and time.monotonic() < end:
                time.sleep(0.1)
                state = self.codex.run("get_status", task_id=item["id"])["state"]
            self.assertEqual(state, "interrupted")
            self.assertTrue((self.root / "late.txt").exists())
        other = self.endpoint("claude")
        follow = other.call("request_task", **task("codex", kind="implement"))
        self.assertEqual(other.call("wait_for_result", task_id=follow["id"], seconds=5)["state"], "done")

    def test_checkpoints_persist_and_old_registration_is_not_accessible(self):
        host = self.endpoint("codex")
        item = host.call("request_task", **task())
        host.call("wait_for_result", task_id=item["id"], seconds=5)
        host.call("checkpoint", task_id=item["id"], summary="important")
        with patch("store.time.time", return_value=time.time() + 30 * DAY):
            self.codex.run("cleanup")
        self.assertEqual(host.call("list_work", query="IMPORTANT")["tasks"][0]["saved"], 1)
        self.assertEqual(host.call("list_work", query="no match")["tasks"], [])
        self.assertEqual(host.call("list_work", query=item["group_id"])["tasks"][0]["task_id"], item["id"])
        self.codex.run("unregister")
        register(self.root)
        self.assertFalse(host.call("list_work")["tasks"])
        with self.assertRaises(AssertionError):
            host.call("open_work", group_id=item["group_id"])
        with self.assertRaises(AssertionError):
            host.call("request_task", **task(conversation_id=item["conversation_id"]))


    def test_open_never_runs_work_and_approval_is_scoped_to_one_task(self):
        host = self.endpoint("claude")
        other = self.endpoint("codex")
        items = [task(name, label=name, require_approval=1) for name in ("antigravity", "claude")]
        group = host.call("request_group", tasks=items)
        gid = group["group_id"]
        views = other.call("open_work", group_id=gid)["tasks"]
        self.assertFalse(self.codex.rows("SELECT * FROM job_auth"))
        one, two = views
        with self.assertRaises(AssertionError):
            other.call("approve_task", task_id=one["id"], checkpoint_id=two["control"]["checkpoint_id"],
                       decision="approve")
        other.call("approve_task", **decision(one), decision="approve")
        self.assertEqual(host.call("wait_for_result", task_id=one["id"], seconds=4)["state"], "done")
        self.assertEqual(host.call("get_status", task_id=two["id"])["state"], "waiting_approval")
        self.assertEqual(len(self.codex.rows("SELECT * FROM job_auth")), 1)
        other.call("cancel_group", group_id=gid, label="claude")
        self.assertEqual(host.call("get_status", task_id=two["id"])["state"], "cancelled")

    def test_permission_recheck_and_file_scope_no_other_task_notes(self):
        host = self.endpoint("codex")
        item = host.call("request_task", **task("claude", kind="implement", require_approval=1))
        self.codex.run("set_write_access", writable=False)
        with self.assertRaises(AssertionError):
            host.call("approve_task", **decision(item), decision="approve")
        self.assertFalse(self.codex.rows("SELECT * FROM job_auth"))
        host.call("approve_task", **decision(item), decision="reject")
        host.call("checkpoint", task_id=item["id"], summary="keep this note private")
        follow = host.call("request_task", **task("claude", files=["Game.cs"], scope="files",
                                                 conversation_id=item["conversation_id"]))
        result = host.call("wait_for_result", task_id=follow["id"], seconds=5)
        self.assertEqual(result["state"], "done", result)
        self.assertFalse(result["work"]["notes"])
        self.assertNotIn("keep this note private", json.dumps(result))

    def test_live_steer_restarts_only_unfinished_stage(self):
        host = self.endpoint("codex")
        self.claude.run("set_defaults", model="sonnet", effort="medium")
        item = host.call("request_task", **task("codex", "interactive", kind="implement", reviewers=["claude"]))
        gid = item["group_id"]
        until = time.monotonic() + 4
        while time.monotonic() < until:
            view = host.call("get_events", group_id=gid)
            if any(e["event"] == "tool_started" and e["agent"] == "claude" for e in view["events"]):
                break
            time.sleep(0.05)
        else:
            self.fail(str(view))
        host.call("steer_task", task_id=item["id"], instruction="keep compatibility")
        paused = host.call("wait_for_result", task_id=item["id"], seconds=4)
        self.assertEqual([j["state"] for j in paused["jobs"]], ["done", "held"])
        host.call("resume_task", **decision(paused))
        result = host.call("wait_for_result", task_id=item["id"], seconds=4)
        self.assertEqual(result["state"], "waiting_user")
        events = host.call("get_events", group_id=gid)["events"]
        self.assertEqual([e["agent"] for e in events if e["event"] == "started"], ["codex", "claude", "claude"])
        host.call("cancel_group", group_id=gid)
