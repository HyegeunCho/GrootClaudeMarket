"""Normal chat MCP transport, with isolated CLI peers and no external service calls."""
import subprocess
import sys
import threading
import time
from unittest.mock import patch

from test_gameops import PNG
from test_subscription import PLUGIN, Fixture
import subscription
from chat import Chat
from protocol import call
from store import AGENTS, LEASE, db_path, verify_png


def assignment(agent, **options):
    return dict({"label": agent, "to": agent, "kind": "analysis", "request": "inspect"}, **options)


class ChatTests(Fixture):
    def setUp(self):
        super().setUp()
        self.runtime = Chat()
        self.stack.callback(self.runtime.close)

    def send(self, name, sender="claude", **args):
        return call(sender, name, dict(project=str(self.root), **args), chat=self.runtime)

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

    def test_one_agent_reads_several_assignments_at_once(self):
        together = threading.Barrier(3, timeout=5)

        def answer(store, claim, profile):
            together.wait()
            return dict(status="done", summary=claim["job_id"])
        with patch.object(subscription, "execute", side_effect=answer):
            group = self.send("request_group", tasks=[assignment("claude", label=x) for x in "ABC"])
            result = self.send("wait_for_group", seconds=8, group_id=group["group_id"])
        self.assertEqual([t["state"] for t in result["tasks"]], ["done"] * 3, result)
        self.assertEqual([t["jobs"][0]["result"]["summary"] for t in result["tasks"]],
                         [t["jobs"][0]["id"] for t in result["tasks"]])

    def finish_after_pause(self, *control, **options):
        """The CLI completes just before the bridge can stop it."""
        started, finish = threading.Event(), threading.Event()
        runs = []

        def answer(store, claim, profile):
            runs.append(claim)
            if len(runs) == 1:
                started.set()
                self.assertTrue(finish.wait(5))
            return dict(status="done", summary=f"run {len(runs)}", evidence="checked")
        self.stack.enter_context(patch.object(subscription, "execute", side_effect=answer))
        item = self.send("request_task", to="codex", request="inspect", **dict({"kind": "analysis"}, **options))
        self.assertTrue(started.wait(5))
        try:
            self.send(control[0], task_id=item["id"], **dict(control[1:]))
        finally:
            finish.set()
        held = self.send("wait_for_result", task_id=item["id"], seconds=5)
        self.assertEqual(held["state"], "paused", held)
        self.assertFalse(self.claude.rows("SELECT * FROM locks"))
        return held, runs

    def resume(self, held, **options):
        self.send("resume_task", task_id=held["id"], checkpoint_id=held["control"]["checkpoint_id"], **options)
        return self.send("wait_for_result", task_id=held["id"], seconds=5)

    def test_result_that_beats_a_pause_is_kept_and_not_repeated(self):
        held, runs = self.finish_after_pause("pause_task", kind="implement", reviewers=["antigravity"])
        self.assertEqual(held["jobs"][0]["result"]["summary"], "run 1")
        done = self.resume(held)
        self.assertEqual(done["state"], "done", done)
        self.assertEqual([(c["kind"], c["context"]["jobs"][0]["result"]["summary"]) for c in runs[1:]],
                         [("review", "run 1")])
        self.assertEqual([j["result"]["summary"] for j in done["jobs"]], ["run 1", "run 2"])

    def test_new_instruction_repeats_the_step_and_keeps_the_finished_result_as_a_note(self):
        held, runs = self.finish_after_pause("steer_task", ("instruction", "keep the old format"))
        done = self.resume(held)
        self.assertEqual((done["state"], done["jobs"][0]["result"]["summary"], len(runs)), ("done", "run 2", 2))
        notes = {n["kind"]: n["body"] for n in runs[1]["context"]["work"]["notes"]}
        self.assertEqual(notes["steering"], "keep the old format")
        self.assertIn("run 1", notes["partial"])
        self.assertNotIn("result", runs[1]["context"]["jobs"][0])

    def test_cancelling_after_a_kept_result_never_applies_it(self):
        held, runs = self.finish_after_pause("pause_task")
        self.assertEqual(self.send("cancel_task", task_id=held["id"])["state"], "cancelled")
        self.assertEqual(self.claude.run("memory_stats")["count"], 0)
        self.assertEqual(len(runs), 1)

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

    def test_a_blocked_check_does_not_stop_the_rest_of_the_group(self):
        started = threading.Event()

        def answer(store, claim, profile):
            if claim["context"]["request"] == "A":
                if store.agent == "claude":
                    self.assertTrue(started.wait(5))
                    return dict(status="blocked", summary="cannot verify", evidence="missing file")
                started.set()
                while claim["_progress"].check():
                    time.sleep(0.02)
            elif claim["kind"] == "analysis":
                time.sleep(0.6)
            return dict(status="done", summary="ok", evidence="checked")
        with patch.object(subscription, "execute", side_effect=answer):
            group = self.send("request_group", tasks=[
                assignment("claude", label="A", kind="review", request="A", qa=["codex"]),
                assignment("antigravity", label="B", request="B", reviewers=["codex"]),
                assignment("claude", label="C", kind="implement", require_approval=1)])
            args = dict(group_id=group["group_id"])
            end = time.monotonic() + 6
            states = []
            while time.monotonic() < end and states[:2] != ["blocked", "done"]:
                states = [t["state"] for t in self.send("wait_for_group", seconds=1, **args)["tasks"]]
                time.sleep(0.05)
            self.assertEqual(states, ["blocked", "done", "waiting_approval"])
            task = self.send("get_group_status", **args)["tasks"][2]
            self.send("approve_task", task_id=task["id"], checkpoint_id=task["control"]["checkpoint_id"], decision="approve")
            self.assertEqual(self.send("wait_for_result", task_id=task["id"], seconds=5)["state"], "done")

    def test_dispatch_failure_is_limited_to_one_agent_and_reported(self):
        def answer(store, claim, profile):
            return dict(status="done", summary="ok")
        real = subscription.Store.run

        def run(store, method, **args):
            if method == "claim_chat" and store.agent == "codex":
                raise OSError("cannot open")
            return real(store, method, **args)
        with patch.object(subscription, "execute", side_effect=answer), patch.object(subscription.Store, "run", run):
            group = self.send("request_group", tasks=[assignment("codex"), assignment("claude")])
            args = dict(group_id=group["group_id"])
            end = time.monotonic() + 5
            with self.assertRaisesRegex(ValueError, "dispatch failed"):
                while time.monotonic() < end:
                    self.send("wait_for_group", seconds=1, **args)
            self.assertEqual([t["state"] for t in self.send("get_group_status", **args)["tasks"]], ["running", "done"])

    def test_waiting_for_a_decision_still_starts_other_ready_work(self):
        release = threading.Event()
        other = Chat()
        self.stack.callback(other.close)

        def answer(store, claim, profile):
            if claim["context"]["request"] == "long":
                self.assertTrue(release.wait(10))
            return dict(status="done", summary="ok", evidence="checked")
        for wait in ("wait_for_group", "wait_for_events"):
            release.clear()
            with patch.object(subscription, "execute", side_effect=answer):
                first = call("codex", "request_group", {"project": str(self.root), "tasks": [
                    assignment("codex", request="long")]}, chat=other)
                end = time.monotonic() + 5
                while not self.codex.rows("SELECT 1 FROM locks") and time.monotonic() < end:
                    time.sleep(0.02)
                group = self.send("request_group", tasks=[
                    assignment("claude", label="A", kind="implement", require_approval=1),
                    assignment("antigravity", label="B", kind="implement")])
                time.sleep(0.3)
                release.set()
                call("codex", "wait_for_group", {"project": str(self.root), "group_id": first["group_id"]}, chat=other)
                states = []
                end = time.monotonic() + 5
                while time.monotonic() < end and states != ["waiting_approval", "done"]:
                    self.send(wait, group_id=group["group_id"], seconds=1)
                    states = [t["state"] for t in self.send("get_group_status", group_id=group["group_id"])["tasks"]]
                    time.sleep(0.05)
                self.assertEqual(states, ["waiting_approval", "done"], wait)

    def test_dead_runner_releases_the_project_without_waiting_for_the_lease(self):
        holder = """import sys; sys.path.insert(0, sys.argv[1]); from locking import runner
with runner(sys.argv[2]) as lock: print(lock.name, flush=True); sys.stdin.read()"""
        for kind, expected in (("implement", "interrupted"), ("analysis", "running")):
            group = self.claude.run("request_group", tasks=[assignment("codex", kind=kind)])
            args = dict(group_id=group["group_id"])
            proc = subprocess.Popen([sys.executable, "-B", "-c", holder, str(PLUGIN / "scripts"), str(self.root)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            self.stack.callback(proc.stdout.close)
            self.stack.callback(proc.stdin.close)
            self.stack.callback(proc.kill)
            name = proc.stdout.readline().strip()
            self.codex.run("claim_chat", owner="claude", runner=name, **args)
            now = time.time()
            with patch("store.time.time", return_value=now + 600):
                # A sleeping computer or a slow tool is not a dead process.
                job = self.claude.run("get_group_status", **args)["tasks"][0]["jobs"][0]
                self.assertEqual(job["state"], "claimed")
            proc.kill()
            proc.wait(5)
            with patch("store.time.time", return_value=now + 5):
                self.assertEqual(self.claude.run("get_group_status", **args)["tasks"][0]["jobs"][0]["state"], "claimed")
            with patch("store.time.time", return_value=now + 60):
                task = self.claude.run("get_group_status", **args)["tasks"][0]
            self.assertEqual(task["state"], expected)
            self.assertNotEqual(task["jobs"][0]["state"], "claimed")
            self.assertEqual(self.claude.rows("SELECT * FROM locks"), [])
        self.assertFalse(list((db_path(self.root).parent / "runners").iterdir()))

    def test_long_jobs_keep_their_lease_and_only_the_latest_heartbeat(self):
        group = self.claude.run("request_group", tasks=[assignment("codex", kind="implement")])
        claim = self.codex.run("claim_chat", group_id=group["group_id"], owner="claude")
        receipt = dict(job_id=claim["job_id"], token=claim["token"])
        now = time.time()
        for minutes in range(20, 200, 20):
            with patch("store.time.time", return_value=now + minutes * 60):
                self.assertTrue(self.codex.run("continue_job", **receipt))
                self.codex.run("record_progress", event="heartbeat", detail={}, **receipt)
        beats = self.codex.rows("SELECT 1 FROM work_events WHERE event='heartbeat'")
        self.assertEqual(len(beats), 1)
        with patch("store.time.time", return_value=now + 180 * 60 + LEASE + 1):
            state = self.claude.run("get_group_status", group_id=group["group_id"])["state"]
        self.assertEqual(state, "interrupted")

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
