"""Exercise production CLI entry points against local, credential-free desktop peers."""

import contextlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))

from desktop import Desktop, exclusive, hook, welcome
from protocol import call
from store import Store, register

CLAUDE = "07f14d50-8f35-465f-9d6a-3a62f1d021ba"
AGY = "abe42530-625c-4caa-9da4-82325f54fb3a"

FAKE_CLAUDE = """
import json, os, pathlib, sys
args = sys.argv[1:]
home = pathlib.Path(os.environ["AGENT_BRIDGE_HOME"])
if args == ["auth", "status", "--json"]:
    print(json.dumps(dict(loggedIn=True, authMethod=os.environ.get("FAKE_AUTH", "claude.ai"),
                          apiProvider="firstParty", subscriptionType="pro")))
    sys.exit(0)
with (home/"claude.log").open("a") as f:
    print(json.dumps(args), file=f)
if args[0] == "--bg":
    assert args[1] == "--name" and "Ready" in args[-1]
    (home/"name").write_text(args[2])
elif args[0] == "agents":
    assert args[1:] == ["--json", "--all", "--cwd", os.getcwd()]
    print(json.dumps([dict(cwd=os.getcwd(),kind="background",id="a1234567",pid=999,
        sessionId=os.environ["FAKE_CLAUDE_ID"], name=(home/"name").read_text(),
        status="idle",state=os.environ.get("FAKE_STATE","done"))]))
elif args[0] == "stop":
    assert args[1] == "a1234567"
else:
    assert args == ["--desktop", "--resume", os.environ["FAKE_CLAUDE_ID"]]
"""

FAKE_AGY = """
import json, os, pathlib, sys
with (pathlib.Path(os.environ["AGENT_BRIDGE_HOME"])/"agy.log").open("a") as f:
    print(json.dumps(sys.argv[1:]),file=f)
if sys.argv[1] == "new-conversation":
    if os.environ["FAKE_AGY_ID"] == "unique":
        import uuid
        print(uuid.uuid5(uuid.NAMESPACE_URL, sys.argv[2]))
    else:
        print(os.environ["FAKE_AGY_ID"])
else:
    assert sys.argv[1] == "send-message"
"""


@unittest.skipUnless(os.name == "posix", "Desktop mode uses POSIX executable fixtures")
class DesktopMode(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / "테스트 project"
        self.root.mkdir()
        (self.root / "Game.cs").write_text("sample")
        self.home = self.tmp / "private"
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch.dict(
                os.environ,
                AGENT_BRIDGE_HOME=str(self.home),
                PATH=str(self.tmp) + os.pathsep + os.environ["PATH"],
                DESKTOP_LOG=str(self.home / "codex.log"),
                FAKE_AGY_ID=AGY,
                FAKE_CLAUDE_ID=CLAUDE,
                FAKE_ACCOUNT="chatgpt",
                CLAUDE_CODE_SESSION_ID="",
                CLAUDE_PID="",
            )
        )
        for name, content in (
            ("codex", (PLUGIN / "tests/fake_codex.py").read_text()),
            ("claude", FAKE_CLAUDE),
            ("agentapi", FAKE_AGY),
        ):
            path = self.tmp / name
            path.write_text(f"#!{sys.executable}\n" + content)
            path.chmod(0o700)
        self.cli = [sys.executable, "-I", "-B", str(PLUGIN / "scripts/bridge.py")]
        self.run_cli("init", "--desktop")

    def run_cli(self, *args, data=None):
        return subprocess.check_output(
            [*self.cli, *args], input=data, cwd=self.root, text=True, timeout=20
        ).strip()

    def sidecar(self):
        folder = PLUGIN / "sidecars/inbox"
        settings = json.loads((folder / "sidecar.json").read_text())
        args = [v.replace("${project}", self.root.as_uri()) for v in settings["args"]]
        subprocess.run([settings["command"], *args, "--once"], cwd=folder, check=True, timeout=20)

    def monitor(self, session="", pid=""):
        with patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=session, CLAUDE_PID=pid):
            return self.run_cli("watch", "claude", "--once")

    def store(self, agent):
        return self.stack.enter_context(contextlib.closing(Store(self.root, agent)))

    def logs(self, name):
        return [json.loads(line) for line in (self.home / (name + ".log")).read_text().splitlines()]

    def task(self, target, kind="review"):
        return call(
            "codex",
            "request_task",
            {
                "project": str(self.root),
                "to": target,
                "kind": kind,
                "files": ["Game.cs"],
                "request": "private task text",
            },
        )["jobs"][0]["id"]

    def test_sidecar_bootstrap_resume_and_report(self):
        for _ in range(3):
            self.sidecar()
        chats = json.loads(self.run_cli("status","--local"))["chats"]
        self.assertEqual(
            {k: v["session"] for k, v in chats.items()}, {"codex": "t", "claude": CLAUDE, "antigravity": AGY}
        )
        self.assertEqual([v[0] for v in self.logs("claude")], ["--bg", "agents", "stop", "--desktop"])
        self.assertEqual(self.logs("claude")[-1], ["--desktop", "--resume", CLAUDE])
        self.assertEqual([v[0] for v in self.logs("agy")], ["new-conversation"])
        first = self.task("claude")
        second = self.task("claude")
        self.assertEqual(self.monitor(AGY), "")
        self.assertEqual(self.monitor(), "")
        prompt = self.monitor(CLAUDE)
        self.assertIn(first, prompt)
        self.assertNotIn("private task text", prompt)
        self.assertEqual(self.monitor(CLAUDE), "")
        claude = self.store("claude")
        claim = claude.run("claim_task", job_id=first)
        self.assertEqual(self.monitor(CLAUDE), "")
        claude.run(
            "submit_result", job_id=first, token=claim["token"], status="done", summary="ok", evidence="line"
        )
        self.assertIn(second, self.monitor(CLAUDE))
        self.sidecar()  # Codex receives the report in its existing thread.
        self.assertEqual(self.store("codex").run("check_inbox")["jobs"], [])
        qa = self.task("antigravity", "qa")
        self.task("codex", "implement")
        with patch.dict(os.environ, FAKE_JOB="implement"):
            self.sidecar()
        self.assertEqual((self.root / "Game.cs").read_text(), "implemented")
        self.assertEqual(self.logs("agy")[-1][:2], ["send-message", AGY])
        self.assertIn(qa, self.logs("agy")[-1][-1])
        self.assertNotIn("private task text", self.logs("agy")[-1][-1])
        self.run_cli("init", "--desktop", "--allow-write")
        self.sidecar()
        calls = self.logs("codex")
        self.assertEqual(sum(m == "thread/start" for m, p in calls), 1)
        self.assertEqual(sum(m == "thread/name/set" for m, p in calls), 1)
        self.assertEqual(
            [p["sandbox"] for m, p in calls if m == "thread/resume"],
            ["read-only", "workspace-write", "read-only"],
        )
        self.assertEqual(sum(a[0] == "--bg" for a in self.logs("claude")), 1)

    def test_ambiguous_agy_creation_uses_only_correlated_top_level_hook(self):
        store = self.store("antigravity")
        with patch.dict(os.environ, FAKE_AGY_ID="OK"):
            for _ in range(2):
                Desktop(store, "codex").tick()
        self.assertEqual(len(self.logs("agy")), 1)
        chat = store.run("chat")
        self.assertEqual(chat["phase"], "creating")
        other = self.tmp / "other"
        other.mkdir()
        register(other, desktop=True)
        event = {
            "lastUserInput": welcome(chat["nonce"]),
            "conversationId": AGY,
            "workspacePaths": [str(self.root)],
            "rootConversationId": AGY,
        }
        for wrong in (
            {"rootConversationId": CLAUDE},
            {"lastUserInput": "unrelated"},
            {"workspacePaths": [str(other)]},
            {"conversationId": "--help"},
        ):
            hook("antigravity", dict(event, **wrong))
        self.assertIsNone(store.run("chat")["session"])
        settings = json.loads((PLUGIN / "hooks.json").read_text())
        command = settings["agent-bridge-session"]["PreInvocation"][0]["command"]
        subprocess.run(
            shlex.split(command),
            cwd=PLUGIN,
            input=json.dumps(event),
            text=True,
            check=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(store.run("chat")["session"], AGY)
        self.run_cli("reset-chat", "antigravity")
        hook("antigravity", event)
        self.assertIsNone(store.run("chat")["session"])

    def test_claude_busy_setup_and_monitor_lifecycle(self):
        store = self.store("claude")
        desktop = Desktop(store, "codex")
        desktop.tick()
        with patch.dict(os.environ, FAKE_STATE="working"):
            desktop.tick()
        self.assertEqual([a[0] for a in self.logs("claude")], ["--bg", "agents"])
        desktop.tick()
        desktop.tick()
        job = self.task("claude")
        event = {"hook_event_name": "SessionStart", "session_id": CLAUDE, "cwd": str(self.root)}
        with patch.dict(os.environ, CLAUDE_PID="456"):
            self.run_cli("session-hook", "claude", data=json.dumps(event))
            self.assertEqual(self.monitor(pid="999"), "")
            self.assertIn(job, self.monitor(pid="456"))
            self.run_cli("session-hook", "claude", data=json.dumps(dict(event, hook_event_name="SessionEnd")))
        desktop.tick()
        self.assertEqual(self.logs("claude")[-1], ["--desktop", "--resume", CLAUDE])
        self.assertEqual(sum(a[0] == "--desktop" for a in self.logs("claude")), 2)

    def test_sidecars_grant_only_namespaced_receiver_tools(self):
        # Antigravity prefixes a bundled MCP server with its plugin name.
        plugin = json.loads((PLUGIN / ".antigravity-plugin/plugin.json").read_text())
        servers = json.loads((PLUGIN / "mcp_config.json").read_text())["mcpServers"]
        server = f"{plugin['name']}_agent-bridge"
        self.assertIn("agent-bridge", servers)
        expected = [
            f"mcp({server}/{tool})"
            for tool in ("claim_task", "submit_result", "renew_task", "request_revision")
        ]
        exported = self.tmp / "exported"
        self.run_cli("sidecar", str(exported))
        for folder in (PLUGIN / "sidecars/inbox", exported):
            with self.subTest(folder=folder):
                config = json.loads((folder / "sidecar.json").read_text())
                self.assertCountEqual(config["agent_permissions"]["access_grants"], expected)

    def test_additional_sidecar_keeps_project_and_session_separate(self):
        first = self.store("antigravity")
        Desktop(first, "codex").tick()
        other = self.tmp / "another project"
        other.mkdir()
        register(other, desktop=True)
        folder = self.tmp / "sidecars" / "agent-bridge-second"
        self.run_cli("sidecar", str(folder), "--project", str(other))
        config = json.loads((folder / "sidecar.json").read_text())
        self.assertNotIn("arguments", config)
        self.assertEqual(config["agent_permissions"]["workspace_uris"], [other.as_uri()])
        second_id = "8f06b559-6f4c-45e9-8989-af763facbd82"
        with patch.dict(os.environ, FAKE_AGY_ID=json.dumps({"conversationId": second_id})):
            subprocess.run([config["command"], *config["args"], "--once"], cwd=folder, check=True, timeout=20)
        with contextlib.closing(Store(other, "antigravity")) as second:
            self.assertEqual(second.run("chat")["session"], second_id)
        self.assertEqual(first.run("chat")["session"], AGY)
        self.assertEqual(len(self.logs("agy")), 2)

    def test_existing_database_upgrade_and_unconfirmed_start(self):
        store = self.store("codex")
        job = self.task("codex")
        store.db.execute("DROP TABLE chats")
        self.assertFalse(self.store("codex").run("list_agents")["desktop"])
        register(self.root, desktop=True)
        self.assertEqual(store.run("check_inbox")["jobs"][0]["id"], job)
        chat = store.run("chat")
        store.run("update_chat", nonce=chat["nonce"], phase="creating")
        Desktop(store, "codex").tick()
        self.assertFalse((self.home / "codex.log").exists())
        self.run_cli("reset-chat", "codex")
        Desktop(store, "codex").tick()
        self.assertEqual(store.run("chat")["phase"], "ready")
        self.assertEqual(sum(m == "thread/start" for m, p in self.logs("codex")), 1)
        chat = store.run("chat")
        store.run("update_chat", nonce=chat["nonce"], phase="creating")
        Desktop(store, "codex").tick()
        self.assertEqual(store.run("chat")["phase"], "ready")
        self.assertEqual(sum(m == "thread/resume" for m, p in self.logs("codex")), 1)
        self.assertEqual(sum(m == "turn/start" for m, p in self.logs("codex")), 1)

    def test_claude_api_bootstrap_and_native_listener(self):
        store = self.store("claude")
        with patch.dict(os.environ, FAKE_AUTH="api_key", ANTHROPIC_API_KEY="unused"):
            desktop = Desktop(store, "codex")
            desktop.tick()
            self.assertEqual(store.run("chat")["phase"], "creating")
            self.assertEqual(self.logs("claude")[0][0], "--bg")
            store.run("reset_chat")
            hook(
                "claude",
                {
                    "cwd": str(self.root),
                    "session_id": CLAUDE,
                    "hook_event_name": "UserPromptSubmit",
                    "prompt": "agent-bridge connect",
                },
            )
            store.run("arm_claude", session=CLAUDE)
            with patch(
                "desktop.claude_cli", side_effect=AssertionError("Native listener must not start CLI")
            ):
                desktop.tick()
            self.assertEqual(store.run("chat")["phase"], "ready")

    def test_native_only_never_invokes_cli_even_after_reset(self):
        self.run_cli("init", "--desktop", "--claude-native")
        store = self.store("claude")
        desktop = Desktop(store, "codex")
        with patch("desktop.claude_cli", side_effect=AssertionError("No CLI allowed")):
            desktop.tick()
            self.assertTrue(store.run("list_agents")["claude_native"])
            store.run("bind_claude", session=CLAUDE)
            store.run("reset_chat")
            desktop.tick()
            self.assertEqual(store.run("chat")["phase"], "awaiting_connection")

    def test_scoped_multi_sidecar_routes_and_skips_removed_root(self):
        second = self.tmp / "sub" / self.root.name
        second.mkdir(parents=True)
        (second / "Game.cs").write_text("second")
        register(second, desktop=True)
        folder = self.tmp / "group"
        self.run_cli("sidecar", str(folder), "--also", str(second))
        config = json.loads((folder / "sidecar.json").read_text())
        self.assertEqual(config["agent_permissions"]["workspace_uris"], [self.root.as_uri(), second.as_uri()])
        outside = self.tmp / "unselected"
        outside.mkdir()
        register(outside, desktop=True)

        def tick():
            with patch.dict(os.environ, FAKE_AGY_ID="unique", FAKE_AUTH="api_key"):
                return subprocess.run(
                    [config["command"], *config["args"], "--once"],
                    cwd=folder,
                    text=True,
                    check=True,
                    capture_output=True,
                    timeout=20,
                )

        tick()
        first = self.store("antigravity")
        other = self.stack.enter_context(contextlib.closing(Store(second, "antigravity")))
        self.assertNotEqual(first.run("chat")["session"], other.run("chat")["session"])
        first_job = self.task("antigravity")
        second_job = call(
            "codex",
            "request_task",
            {
                "project": str(second),
                "files": ["Game.cs"],
                "request": "independent",
                "kind": "qa",
                "to": "antigravity",
            },
        )["jobs"][0]["id"]
        tick()
        sent = {row[1]: row[2] for row in self.logs("agy") if row[0] == "send-message"}
        self.assertEqual(len(sent), 2)
        self.assertIn(first_job, sent[first.run("chat")["session"]])
        self.assertIn(second_job, sent[other.run("chat")["session"]])
        self.assertNotIn(first_job, sent[other.run("chat")["session"]])
        first.run("unregister")
        other.run("retry", job_id=second_job)
        tick()
        self.assertIn(second_job, self.logs("agy")[-1][-1])
        self.assertEqual(len(self.logs("agy")), 5)
        with contextlib.closing(Store(outside, "antigravity")) as unused:
            self.assertEqual(unused.run("chat")["phase"], "new")

    def test_resume_mismatch_never_runs_or_replaces_a_thread(self):
        store = self.store("codex")
        receiver = Desktop(store, "codex")
        with exclusive(self.root, "codex") as taken:
            self.assertTrue(taken)
            receiver.tick()
            self.assertEqual(store.run("chat")["phase"], "new")
        receiver.tick()
        job = self.task("codex")
        for env in ({"FAKE_ROOT": str(self.tmp)}, {"FAKE_TID": "other"}):
            with patch.dict(os.environ, **env):
                receiver.tick()
            waiting = store.run("check_inbox")["jobs"][0]
            self.assertIn("Unexpected Codex", waiting["error"])
            self.assertEqual(waiting["state"], "queued")
            store.run("retry", job_id=job)
        self.assertEqual(sum(m == "turn/start" for m, p in self.logs("codex")), 1)
        self.assertEqual(sum(m == "thread/start" for m, p in self.logs("codex")), 1)
        register(self.root)
        self.assertFalse(receiver.tick())
        register(self.root, desktop=True)
        self.assertEqual(store.run("chat")["session"], "t")
