"""Offline coverage for the sender CLI, task-scoped results and Codex options."""

import concurrent.futures
import contextlib
import errno
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))

from desktop import claude_hook, exclusive, hook, welcome
from protocol import call
from receivers import dispatch
from store import AGENTS, ANSWER_LIMIT, Store, register

SESSION = "79ee7d25-ca06-4ad7-93d5-bd4698a05827"
BRIDGE = [sys.executable, "-I", "-B", str(PLUGIN / "scripts" / "bridge.py")]


class GameOps(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.stack.enter_context(patch.dict(os.environ, AGENT_BRIDGE_HOME=str(self.tmp / "db")))
        self.root = self.tmp / "작업 폴더"
        self.client = "a1" * 16
        self.source = self.root / self.client / "input.md"
        self.output = self.source.with_name("result.json")
        self.source.parent.mkdir(parents=True)
        self.source.write_text("분석 요청", encoding="utf8")
        register(self.root, desktop=True, claude_native=True)

    def store(self, actor):
        return self.stack.enter_context(contextlib.closing(Store(self.root, actor)))

    def tool(self, actor, name, **params):
        return call(actor, name, {"project": str(self.root), **params})

    def sender(self, name, **params):
        return self.tool("gameops", name, **params)

    def params(self, kind="analysis", **extra):
        files = [self.client + "/input.md"]
        if kind == "implement":
            files.append(self.client + "/result.json")
        return dict(
            {"kind": kind, "to": "claude", "client_id": self.client, "request": "요청", "files": files},
            **extra,
        )

    def request(self, **params):
        return self.sender("request_task", **self.params(**params))

    def claim(self, task):
        job = task["jobs"][0]
        claim = self.tool(job["agent"], "claim_task", job_id=job["id"])
        return {key: claim[key] for key in ("job_id", "token")}

    def complete(self, claim, **extra):
        return self.tool("claude", "submit_result", **claim, status="done", summary="완료", **extra)

    def test_cli_stdin_only_and_no_receiver_identity(self):
        def cli(command, payload, root=None):
            args = ["call", "gameops", command, "-", "--project", str(root or self.root)]
            return subprocess.run(
                BRIDGE + args, input=json.dumps(payload, ensure_ascii=False), encoding="utf8",
                capture_output=True, timeout=10,
            )

        state = json.loads(cli("list_agents", {}).stdout)
        self.assertEqual(state["gameops_protocol"], 1)
        self.assertEqual(set(state["agents"]), set(AGENTS))
        self.assertEqual(set(state["chats"]), set(AGENTS))
        self.assertTrue(state["desktop"])
        self.assertEqual(json.loads(cli("resolve_project", {}, self.source.parent).stdout)["project"], str(self.root))
        self.assertNotEqual(cli("request_task", self.params(), self.source.parent).returncode, 0)
        result = cli("request_task", self.params())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["owner"], "gameops")
        for command in (["mcp", "gameops"], ["watch", "gameops"], ["call", "gameops", "list_agents", "{}"]):
            proc = subprocess.run(
                BRIDGE + command + ["--project", str(self.root)], stdin=subprocess.DEVNULL,
                capture_output=True, timeout=5,
            )
            self.assertNotEqual(proc.returncode, 0)

    def test_worker_protocol_requires_an_updated_receiver(self):
        store = self.store("codex")
        store.db.execute("INSERT INTO presence VALUES('codex','worker',strftime('%s','now')-40)")
        self.assertEqual(self.sender("list_agents")["agents"]["codex"][0]["gameops_protocol"], 0)
        store.run("heartbeat", channel="worker")
        self.assertEqual(self.sender("list_agents")["agents"]["codex"][0]["gameops_protocol"], 1)

    def test_sender_access(self):
        params = self.params()
        params.pop("client_id")
        with self.assertRaises(ValueError):
            self.sender("request_task", **params)
        foreign = self.tool("codex", "request_task", **params)
        for method in ("get_status", "get_context", "cancel_task", "wait_for_result"):
            with self.assertRaises(ValueError):
                self.sender(method, task_id=foreign["id"])
        for method in ("list_projects", "check_inbox", "claim_task", "renew_task", "submit_result", "request_revision"):
            with self.assertRaises(ValueError):
                call("gameops", method, {})
        with self.assertRaises(ValueError):
            self.tool("codex", "request_task", **self.params())
        with self.assertRaises(ValueError):
            self.store("gameops").run("set_write_access", writable=False)
        self.assertIsNone(self.sender("find_request", client_id=self.client)["task_id"])
        task = self.request()
        self.assertEqual(self.sender("find_request", client_id=self.client)["task_id"], task["id"])
        with self.assertRaises(ValueError):
            self.tool("codex", "find_request", client_id=self.client)
        self.assertEqual(self.sender("cancel_task", task_id=task["id"])["state"], "cancelled")
        self.assertEqual(self.request()["state"], "cancelled")

    def test_gameops_is_one_assignment_in_a_private_folder(self):
        for overrides in (
            {"max_revisions": 1}, {"reviewers": ["codex"]}, {"notify": ["claude"]},
            {"qa": ["antigravity"]}, {"to": "gameops"}, {"client_id": "x" * 32},
            {"files": ["Game.cs"]}, {"files": [self.client + "/input.md", self.client + "/result.json"]},
            {"kind": "implement", "files": [self.client + "/input.md"]},
        ):
            with self.assertRaises(ValueError):
                self.request(**overrides)
        self.output.write_text("{}")
        with self.assertRaises(ValueError):
            self.request(kind="implement")
        self.source.unlink()
        with self.assertRaises(ValueError):
            self.request()
        os.link(self.output, self.source)
        with self.assertRaises(ValueError):
            self.request()

    def test_concurrent_retries_compare_payload_and_input(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            tasks = list(pool.map(lambda _: self.request(), range(8)))
        self.assertEqual(len({task["id"] for task in tasks}), 1)
        self.assertEqual(len(self.tool("claude", "check_inbox")["jobs"]), 1)
        for changes in ({"kind": "qa"}, {"request": "changed"}, {"to": "codex"}):
            with self.assertRaisesRegex(ValueError, "reused"):
                self.request(**changes)
        self.source.write_text("different")
        with self.assertRaisesRegex(ValueError, "reused"):
            self.request()

    def test_read_only_json_answer_is_separate_from_evidence_and_has_no_report(self):
        register(self.root, writable=False)
        with self.assertRaises(ValueError):
            self.request(kind="implement")
        task = self.request(kind="qa")
        claim = self.claim(task)
        for bad in (None, "{}", "[]", "oops", '{"a":NaN}', " " * ANSWER_LIMIT + "{}"):
            with self.assertRaises(ValueError):
                self.complete(claim, **({"answer": bad} if bad else {}), evidence="" if bad == "{}" else "result")
        answer = json.dumps({"message": "가" * 8000}, ensure_ascii=False)
        self.complete(claim, answer=answer, evidence="verified")
        context = self.sender("wait_for_result", task_id=task["id"])
        self.assertEqual(len(context["jobs"]), 1)
        self.assertEqual(context["jobs"][0]["result"]["answer"], answer)
        self.assertTrue(context["snapshot_matches"])
        self.assertFalse(self.output.exists())

    def test_implementation_output_validated_before_export(self):
        task = self.request(kind="implement")
        claim = self.claim(task)
        with self.assertRaises(ValueError):
            self.sender("cancel_task", task_id=task["id"])
        with self.assertRaises(ValueError):
            self.complete(claim)
        self.output.write_text("[]")
        with self.assertRaises(ValueError):
            self.complete(claim)
        self.output.write_text('{"a":true}')
        with self.assertRaises(ValueError):
            self.complete(claim, answer="{}")
        self.complete(claim)
        state = self.request(kind="implement")
        self.assertEqual((state["id"], state["state"]), (task["id"], "done"))
        self.assertTrue(self.sender("get_context", task_id=task["id"])["snapshot_matches"])
        self.output.write_text("{}")
        self.assertFalse(self.sender("get_context", task_id=task["id"])["snapshot_matches"])

    def test_implementation_cannot_replace_input(self):
        claim = self.claim(self.request(kind="implement"))
        self.source.write_text("tampered")
        self.output.write_text("{}")
        self.assertEqual(self.complete(claim)["state"], "stale")

    def test_claude_ignores_model_and_effort_at_request_wakeup_and_completion(self):
        event = {"cwd": str(self.root), "session_id": SESSION}
        claude_hook(dict(event, hook_event_name="UserPromptSubmit", prompt="agent-bridge connect"))
        stop = dict(event, hook_event_name="Stop", model="opus", effort={"level": "high"})
        claude_hook(stop, wait=True, once=True)
        self.assertNotIn("profiles", self.sender("list_agents"))
        task = self.request(
            model="unused model", effort="unknown strength",
            profiles={"claude": {"model": "old", "effort": "low"}},
        )
        store = self.store("claude")
        row = store.one("SELECT profiles FROM request_options WHERE task=?", task["id"])
        self.assertEqual(json.loads(row["profiles"]), {})
        self.assertEqual(self.request(effort="medium")["id"], task["id"])
        waiter = store.run("arm_claude", session=SESSION)
        entry = store.run("poll_claude", session=SESSION, waiter=waiter)["entry"]
        self.assertNotIn("model", entry)
        self.assertNotIn("effort", entry)
        claim = self.claim(task)
        self.assertEqual(self.complete(claim, answer="{}")["state"], "done")
        self.assertEqual(self.request(model="changed")["state"], "done")
        self.assertNotIn("PreToolUse", json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())["hooks"])

    def test_legacy_antigravity_options_ignored_on_retry_notice_claim_and_result(self):
        store = self.store("antigravity")
        chat = store.run("chat")
        store.run("update_chat", nonce=chat["nonce"], phase="creating")
        event = {"workspacePaths": [str(self.root)], "conversationId": SESSION}
        hook("antigravity", dict(event, modelName="gemini-flash-medium", lastUserInput=welcome(chat["nonce"])))
        self.assertNotIn("profiles", self.sender("list_agents"))
        task = self.request(to="antigravity", model="x" * 1024, effort="old")
        # Simulate a queued request made before desktop session matching was retired.
        old = {"antigravity": {"model": "gemini-pro", "effort": "high"}}
        store.db.execute("UPDATE request_options SET profiles=? WHERE task=?", (json.dumps(old), task["id"]))
        self.assertEqual(self.request(to="antigravity", model="changed")["id"], task["id"])
        entry = store.run("next_notice", session=SESSION)
        self.assertEqual(set(entry), {"job", "task", "kind"})
        claim = self.tool("antigravity", "claim_task", job_id=entry["job"])
        self.assertNotIn("model", claim["context"]["jobs"][0])
        self.assertNotIn("effort", claim["context"]["jobs"][0])
        hook("antigravity", dict(event, modelName="another-model"))
        self.tool(
            "antigravity", "submit_result", job_id=entry["job"], token=claim["token"],
            status="done", summary="ok", answer="{}",
        )
        result = self.sender("get_context", task_id=task["id"])
        self.assertEqual(result["state"], "done")
        self.assertNotIn("model", result["jobs"][0])
        self.assertNotIn("effort", result["jobs"][0])
        self.assertEqual(self.request(to="antigravity")["id"], task["id"])

    def test_legacy_claude_failure_preserves_history_without_resubmission(self):
        task = self.request()
        store = self.store("claude")
        old = {"claude": {"model": "opus", "effort": "high"}}
        store.db.execute("UPDATE request_options SET profiles=? WHERE task=?", (json.dumps(old), task["id"]))
        store.db.execute("UPDATE tasks SET state='blocked' WHERE id=?", (task["id"],))
        store.db.execute(
            "UPDATE jobs SET state='cancelled', error=? WHERE task=?",
            ("claude session model or effort is unknown or does not match. Check list_agents.profiles.", task["id"]),
        )
        state = self.request(model="different", effort="very low")
        self.assertEqual((state["id"], state["state"]), (task["id"], "blocked"))
        self.assertIn("does not match", state["jobs"][0]["error"])
        self.assertEqual(self.tool("claude", "check_inbox")["jobs"], [])

    def test_codex_retry_still_checks_model_and_effort(self):
        task = self.request(to="codex", model="test-model", effort="high")
        for changed in ({"model": "other", "effort": "high"}, {"model": "test-model", "effort": "low"}):
            with self.assertRaisesRegex(ValueError, "reused"):
                self.request(to="codex", **changed)
        self.assertEqual(
            self.request(to="codex", profiles={"codex": {"model": "test-model", "effort": "high"}})["id"],
            task["id"],
        )

    def test_profile_scope_and_codex_receiver_only(self):
        profile = {"model": "test-model", "effort": "high"}
        for overrides in (
            {"profiles": {"codex": profile}}, {"profiles": {"other": profile}},
            {"to": "codex", "effort": "invalid value"}, {"to": "codex", "model": "../abc"},
            {"to": "codex", "model": "model", "profiles": {"codex": profile}},
            {"profiles": {"claude": {"untrusted": "x"}}},
        ):
            with self.assertRaises(ValueError):
                self.request(**overrides)
        task = self.tool(
            "antigravity", "request_task", kind="implement", to="claude", files=[self.client + "/input.md"],
            reviewers=["codex"], request="Implement", model="unused", effort="unused",
            profiles={"codex": profile, "claude": {"model": "unused"}, "antigravity": {"effort": "ignored"}},
        )
        status = self.complete(self.claim(task))
        review = status["jobs"][1]
        self.assertNotIn("effort", status["jobs"][0])
        self.assertEqual(review["model"], "test-model")
        with self.assertRaisesRegex(ValueError, "App Server"):
            self.tool("codex", "claim_task", job_id=review["id"])

    @unittest.skipIf(os.name == "nt", "POSIX fake executable")
    def test_codex_defaults_isolate_gameops_from_startup_no_tools_instruction(self):
        self.run_codex("analysis", None)

    @unittest.skipIf(os.name == "nt", "POSIX fake executable")
    def test_codex_default_implementation_has_its_own_writable_thread(self):
        self.run_codex("implement", None)

    @unittest.skipIf(os.name == "nt", "POSIX fake executable")
    def test_codex_explicit_model_uses_ephemeral_thread_and_read_only_schema(self):
        self.run_codex("analysis", "high")

    @unittest.skipIf(os.name == "nt", "POSIX fake executable")
    def test_codex_accepts_new_advertised_effort_levels(self):
        self.run_codex("analysis", "ultra")

    @unittest.skipIf(os.name == "nt", "POSIX fake executable")
    def test_codex_explicit_effort_is_not_downgraded(self):
        self.run_codex("analysis", "low")

    @unittest.skipIf(os.name == "nt", "POSIX fake executable")
    def test_codex_implementation_uses_result_file(self):
        self.run_codex("implement", "high")

    @unittest.skipIf(os.name == "nt", "POSIX fake executable")
    def test_codex_reroute_before_turn_response_blocks_result(self):
        with patch.dict(os.environ, FAKE_REROUTE="yes"):
            self.run_codex("analysis", "high", rerouted=True)

    def run_codex(self, kind, effort, rerouted=False):
        binary = self.tmp / "codex"
        binary.write_text("#!/usr/bin/env python3\n" + (PLUGIN / "tests/fake_codex.py").read_text())
        binary.chmod(0o700)
        log = self.tmp / "commands.jsonl"
        store = self.store("codex")
        store.run("update_chat", nonce=store.run("chat")["nonce"], session="dedicated", phase="ready")
        profile = {"model": "test-model", "effort": effort} if effort else {}
        task = self.request(to="codex", kind=kind, **profile)
        with patch.dict(os.environ, FAKE_ACCOUNT="chatgpt", FAKE_JOB=kind, FAKE_GAMEOPS="1", DESKTOP_LOG=str(log)):
            dispatch(store, binary, session="dedicated")
        context = self.sender("get_context", task_id=task["id"])
        commands = dict(map(json.loads, log.read_text().splitlines()))
        self.assertNotIn("thread/resume", commands)
        self.assertTrue(commands["thread/start"]["ephemeral"])
        if effort == "low":
            self.assertEqual(context["state"], "blocked")
            self.assertNotIn("turn/start", commands)
            return
        if rerouted:
            self.assertEqual(context["state"], "blocked")
            return
        self.assertEqual(context["state"], "done")
        turn = commands["turn/start"]
        self.assertEqual({k: turn[k] for k in ("model", "effort") if k in turn}, profile)
        if kind == "implement":
            self.assertEqual(json.loads(self.output.read_text()), {"value": 42})
        else:
            self.assertEqual(json.loads(context["jobs"][0]["result"]["answer"]), {"message": "받았습니다"})

    def test_windows_nonblocking_lock_and_unlock_on_error(self):
        backend = Mock(LK_NBLCK=1, LK_UNLCK=2)
        lock = self.tmp / "mock" / "x"
        lock.parent.mkdir()
        fake_os = Mock(name="windows")
        fake_os.name = "nt"
        with (patch("desktop.os", fake_os), patch("desktop.db_path", return_value=lock),
              patch.dict(sys.modules, msvcrt=backend)):
            with self.assertRaises(RuntimeError), exclusive(self.root, "codex") as acquired:
                self.assertTrue(acquired)
                raise RuntimeError("interrupted")
            self.assertEqual([c.args[1:] for c in backend.locking.call_args_list], [(1, 1), (2, 1)])
            backend.locking.side_effect = OSError(errno.EACCES, "busy")
            with exclusive(self.root, "codex") as acquired:
                self.assertFalse(acquired)
            backend.locking.side_effect = OSError(errno.EIO, "I/O")
            with self.assertRaises(OSError), exclusive(self.root, "codex"):
                self.fail("I/O error must not be treated as a lock")
