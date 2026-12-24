"""The same sender conversation can change policy without granting it to the next job."""

import json
import os
import sys
import unittest
import uuid
from unittest.mock import patch

import test_subscription as fixture
from desktop import claude_hook, hook, welcome
from protocol import call
from receivers import claude_notice, dispatch
from store import register
import subscription as cli


def finish(store, claim, status="done", summary="ok"):
    return store.run(
        "submit_result",
        job_id=claim["job_id"],
        token=claim["token"],
        status=status,
        summary=summary,
        evidence="Game.cs",
    )


class Policies(fixture.Fixture):
    def test_scope_permission_and_agent_assignment_validation(self):
        for options in (
            {"kind": "review", "permission": "edit"},
            {"kind": "implement", "permission": "read"},
            {"scope": "files", "files": []},
            {"scope": "files", "permission": "test"},
            {"scope": "other"},
            {"stages": {"qa": {"claude": {"effort": "high"}}}},
            {"stages": {"analysis": {"codex": {"model": "test-model"}}}},
            {"stages": {"analysis": {"claude": {"permission": "edit"}}}},
            {"profiles": {"antigravity": {"effort": "high"}}},
            {"common": {"mode": "cli"}},
            {"conversation_id": "b" * 24},
            {"model": "claude-opus-4-6"},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.request(**options)
        register(self.root, automatic=True, writable=False)
        for options in ({"kind": "implement"}, {"permission": "test"}, {"max_revisions": 1}):
            with self.assertRaises(ValueError):
                self.request(**options)
        self.assertEqual(self.request()["jobs"][0]["permission"], "read")

    def test_history_is_explicit_and_project_sender_local(self):
        first = self.request(files=[], request="Do not include this in future prompts.")
        claim = self.claude.run("claim_task", job_id=first["jobs"][0]["id"])
        finish(self.claude, claim, summary="Game.cs initialization race")
        cid = first["conversation_id"]
        args = dict(to="claude", kind="analysis", request="again", conversation_id=cid)
        with self.assertRaises(ValueError):
            call("antigravity", "request_task", dict(args, project=str(self.root)))
        other = self.home / "other"
        other.mkdir()
        register(other)
        with self.assertRaises(ValueError):
            call("codex", "request_task", dict(args, project=str(other)))
        for kwargs, count in (
            ({}, 0),
            ({"conversation_id": cid, "scope": "files"}, 0),
            ({"conversation_id": cid}, 1),
        ):
            follow = self.request(**kwargs, request='The log says "Claude Opus high". Compare models.')
            ctx = self.codex.run("get_context", task_id=follow["id"])
            self.assertEqual(len(ctx.get("history", [])), count)
            self.assertNotIn("Do not include", json.dumps(ctx))
            self.assertNotIn("model", ctx["jobs"][0])
            self.assertNotIn("effort", ctx["jobs"][0])

    def test_stage_overrides_and_revision_pinning(self):
        self.claude.run("set_mode", mode="cli", model="sonnet", effort="medium")
        task = self.request(
            kind="implement",
            reviewers=["claude"],
            qa=["claude", "codex"],
            max_revisions=1,
            common={"effort": "low"},
            profiles={"claude": {"effort": "high"}},
            stages={
                "review": {"claude": {"model": "opus"}},
                "qa": {"claude": {"permission": "test", "effort": "medium"}},
            },
        )
        self.claude.run("set_mode", mode="cli", model="haiku", effort="low")
        writer = self.claude.run("claim_task", job_id=task["jobs"][0]["id"], cli=True)
        self.assertEqual(
            (writer["permission"], writer["model"], writer["effort"]), ("edit", "sonnet", "high")
        )
        state = finish(self.claude, writer)
        review, test, qa = state["jobs"][1:]
        self.assertEqual((review["permission"], review["model"], review["effort"]), ("read", "opus", "high"))
        self.assertEqual((test["permission"], test["model"], test["effort"]), ("test", "sonnet", "medium"))
        self.assertEqual(qa["effort"], "low")
        finish(self.claude, self.claude.run("claim_task", job_id=review["id"], cli=True), "changes_requested")
        finish(self.claude, self.claude.run("claim_task", job_id=test["id"], cli=True))
        state = finish(self.codex, self.codex.run("claim_task", job_id=qa["id"], native_codex=True))
        new = state["jobs"][-1]
        self.assertEqual(
            (new["revision"], new["permission"], new["model"], new["effort"]), (2, "edit", "sonnet", "high")
        )
        self.assertEqual(self.request()["jobs"][0]["model"], "haiku")

    def test_project_reservations_and_running_stop(self):
        args = dict(to="claude", kind="implement", request="create files", project=str(self.root))
        task = call("codex", "request_task", args)
        self.assertEqual(task["scope"], "project")
        writer = self.claude.run("claim_task", job_id=task["jobs"][0]["id"])
        self.assertIsNone(writer["context"]["snapshot_matches"])
        reader = self.request(scope="files")["jobs"][0]["id"]
        self.assertRaises(ValueError, self.claude.run, "claim_task", job_id=reader)
        stop = call("codex", "cancel_task", dict(project=str(self.root), task_id=task["id"], stop_running=1))
        self.assertTrue(stop["stop_requested"])
        self.assertRaises(ValueError, self.claude.run, "claim_task", job_id=reader)
        self.assertTrue(
            self.claude.run("renew_task", job_id=writer["job_id"], token=writer["token"])["stop_requested"]
        )
        interrupted = finish(self.claude, writer)
        self.assertEqual(interrupted["state"], "interrupted")
        report = self.codex.run("claim_task", job_id=interrupted["jobs"][-1]["id"])
        self.assertTrue(cli.lease_check(self.codex, report)())
        finish(self.codex, report)
        read = self.claude.run("claim_task", job_id=reader)
        test = self.request(kind="qa", files=[], permission="test")["jobs"][0]["id"]
        self.assertRaises(ValueError, self.claude.run, "claim_task", job_id=test)
        finish(self.claude, read)
        claim = self.claude.run("claim_task", job_id=test)
        self.codex.run("set_write_access", writable=False)
        self.assertEqual(finish(self.claude, claim)["state"], "blocked")

    def test_claude_desktop_subagent_pretool_hook(self):
        session = str(uuid.uuid4())
        self.claude.run("set_mode", mode="desktop", model="sonnet", effort="medium")
        self.claude.run("bind_claude", session=session)
        for level, state in (("high", "done"), ("low", "blocked")):
            task = self.request(model="opus", effort="high")
            waiter = self.claude.run("arm_claude", session=session)
            entry = self.claude.run("poll_claude", session=session, waiter=waiter)["entry"]
            prompt = claude_notice(self.root, entry)
            self.assertIn("general-purpose", prompt)
            self.assertIn('"model": "opus"', prompt)
            self.assertIn('"effort": "high"', prompt)
            job = task["jobs"][0]["id"]
            with self.assertRaisesRegex(ValueError, "not confirmed"):
                self.claude.run("claim_task", job_id=job)
            event = dict(
                session_id=session,
                agent_id="local-worker",
                cwd=str(self.root),
                hook_event_name="PreToolUse",
                model="claude-opus-4-6",
                effort={"level": level},
                tool_name="mcp__plugin_agent-bridge_agent-bridge__claim_task",
                tool_input={"project": str(self.root), "job_id": job},
            )
            claude_hook(dict(event, session_id=str(uuid.uuid4())))
            self.assertFalse(self.claude.rows("SELECT job FROM job_observation WHERE job=?", job))
            response = claude_hook(event)
            if state == "done":
                self.assertIsNone(response)
                finish(self.claude, self.claude.run("claim_task", job_id=job))
            else:
                self.assertEqual(response["decision"], "block")
            self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], state)
        job = self.request()["jobs"][0]
        self.assertEqual((job["model"], job["effort"]), ("sonnet", "medium"))

    def test_antigravity_desktop_select_validate_and_restore(self):
        session = str(uuid.uuid4())
        chat = self.agy.run("chat")
        self.agy.run("update_chat", nonce=chat["nonce"], phase="creating")
        event = dict(workspacePaths=[str(self.root)], conversationId=session, hookEventName="PreInvocation")
        hook("antigravity", dict(event, lastUserInput=welcome(chat["nonce"]), modelName="gemini-test-medium"))
        for args, selected, actual in (
            ({"effort": "high"}, "gemini-test-high", "gemini-test-high"),
            ({}, "gemini-test-medium", "gemini-test-medium"),
            ({"model": "gemini-other", "effort": "low"}, "gemini-other-low", "gemini-test-medium"),
        ):
            task = self.request(to="antigravity", **args)
            job = task["jobs"][0]["id"]
            with patch("receivers.subprocess.run") as run:
                self.assertTrue(dispatch(self.agy, session=session))
                cmd = run.call_args.args[0]
                self.assertEqual(
                    cmd[:-1], ["agentapi", "send-message", "--as-user", "--model=" + selected, session]
                )
            hook("antigravity", dict(event, lastUserInput=cmd[-1], modelName=actual))
            if selected == actual:
                claim = self.agy.run("claim_task", job_id=job)
                finish(self.agy, claim)
            else:
                self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "blocked")
                self.assertRaises(ValueError, self.agy.run, "claim_task", job_id=job)


@unittest.skipUnless(os.name == "posix", "POSIX process fixtures")
class ProjectWorkers(fixture.Fixture):
    fake = fixture.Process.fake

    def test_five_turn_conversation_with_real_project_and_fresh_defaults(self):
        self.fake("claude", "claude")
        self.claude.run("set_mode", mode="cli", model="sonnet", effort="medium")
        previous = {}
        for index, (kind, overrides, permission, model, effort) in enumerate(
            (
                ("analysis", {}, "read", "sonnet", "medium"),
                ("analysis", {"model": "opus"}, "read", "opus", "medium"),
                ("implement", {"effort": "high"}, "edit", "sonnet", "high"),
                ("qa", {"permission": "test", "model": "opus", "effort": "high"}, "test", "opus", "high"),
                ("review", {}, "read", "sonnet", "medium"),
            )
        ):
            task = self.request(kind=kind, files=[], **previous, **overrides)
            previous = dict(conversation_id=task["conversation_id"])
            self.assertTrue(cli.dispatch_cli(self.claude))
            ctx = self.codex.run("get_context", task_id=task["id"])
            self.assertEqual(ctx["state"], "done", ctx)
            self.assertEqual(len(ctx["history"]), index)
            job = ctx["jobs"][0]
            self.assertEqual((job["permission"], job["model"], job["effort"]), (permission, model, effort))
            self.assertEqual(job["observed"]["model"], "claude-" + model + "-5")
            self.assertEqual((self.root / "created.txt").exists(), index >= 2)
            self.assertEqual((self.root / "test.out").exists(), index >= 3)
            self.assertEqual(self.file.read_text(encoding="utf8"), "원본" if index < 2 else "수정")

    def test_gemini_direct_discovery_and_override_suffix(self):
        self.fake("antigravity", "agy")
        self.agy.run("set_mode", mode="cli", model="gemini-test-low")
        task = self.request(to="antigravity", kind="implement", effort="high")
        self.assertTrue(cli.dispatch_cli(self.agy))
        self.assertEqual(self.codex.run("get_context", task_id=task["id"])["state"], "done")
        self.assertEqual((self.root / "created.txt").read_text(), "new")
        self.assertEqual(self.request(to="antigravity")["jobs"][0]["effort"], "low")

    def test_codex_desktop_selected_job_and_return_to_app_defaults(self):
        binary = self.fake("codex", "codex").with_suffix("")
        log = self.home / "codex.jsonl"
        chat = self.codex.run("chat")
        self.codex.run("update_chat", session="t", nonce=chat["nonce"], phase="ready")
        args = dict(project=str(self.root), to="codex", kind="qa", request="inspect")
        with patch.dict(os.environ, DESKTOP_LOG=str(log)):
            first = call(
                "claude", "request_task", dict(args, model="test-model", effort="high", permission="test")
            )
            dispatch(self.codex, str(binary), session="t")
            second = call("claude", "request_task", dict(args, conversation_id=first["conversation_id"]))
            dispatch(self.codex, str(binary), session="t")
        self.assertTrue((self.root / "test.out").exists())
        self.assertEqual(self.file.read_text(encoding="utf8"), "원본")
        for task in (first, second):
            self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "done")
        events = [json.loads(line) for line in log.read_text().splitlines()]
        threads = [args for method, args in events if method in ("thread/start", "thread/resume")]
        self.assertEqual([t["sandbox"] for t in threads], ["workspace-write", "read-only"])
        for thread in threads:
            self.assertIn("Discover relevant files", thread["developerInstructions"])
            self.assertNotIn("Never use MCP", thread["developerInstructions"])
        one, two = [args for method, args in events if method == "turn/start"]
        self.assertEqual(one["effort"], "high")
        self.assertNotIn("effort", two)
        self.assertNotIn("model", two)
        self.assertIn("검사 완료", two["input"][0]["text"])

    def test_cli_process_can_stop_before_more_writes(self):
        script = self.home / "wait.py"
        script.write_text("import time; time.sleep(5); open('late', 'w').close()")
        active = iter([True, False])
        with self.assertRaisesRegex(ValueError, "Job stopped"):
            cli.run(sys.executable, [str(script)], self.root, "x", lambda: next(active))
        self.assertFalse((self.root / "late").exists())
