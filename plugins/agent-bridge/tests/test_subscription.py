"""CLI modes, real process boundaries, no provider access and no real credentials."""

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))
import doctor
import subscription as cli
from desktop import Desktop, exclusive
from protocol import call
from store import Store, register

BRIDGE = [sys.executable, "-I", "-B", str(PLUGIN / "scripts/bridge.py")]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.home = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.stack.enter_context(patch.dict(os.environ, AGENT_BRIDGE_HOME=str(self.home / "db")))
        self.root = self.home / "한글 project"
        self.root.mkdir()
        self.file = self.root / "Game.cs"
        self.file.write_text("원본", encoding="utf8")
        (self.root / "unlisted.txt").write_text("private")
        register(self.root, desktop=True, claude_native=True)
        cli.init_config()
        self.claude = self.store("claude")
        self.agy = self.store("antigravity")
        self.codex = self.store("codex")

    def store(self, name):
        return self.stack.enter_context(contextlib.closing(Store(self.root, name)))

    def request(self, **args):
        defaults = {
            "project": str(self.root),
            "kind": "analysis",
            "to": "claude",
            "request": "분석",
            "files": ["Game.cs"],
        }
        return call("codex", "request_task", {**defaults, **args})

    def command(self, *args):
        return json.loads(subprocess.check_output(BRIDGE + [*args, "--project", str(self.root)], timeout=12))


class Modes(Fixture):
    def test_mode_is_project_local_survives_setup_and_does_not_start_a_desktop_chat(self):
        self.command("mode", "claude", "cli", "--model", "opus", "--effort", "high")
        register(self.root, desktop=True, claude_native=True)
        self.assertEqual(
            self.command("status", "--local")["receivers"]["claude"],
            {"mode": "cli", "model": "opus", "effort": "high"},
        )
        self.assertEqual(doctor.inspect(self.root)["agents"]["claude"]["code"], "start_cli")
        self.assertTrue(Desktop(self.claude, "unused").tick())
        self.assertIsNone(self.claude.run("arm_claude", session="session"))
        with self.assertRaises(ValueError):
            self.claude.run("bind_claude", session="session")
        self.command("mode", "claude", "desktop")
        self.claude.run("bind_claude", session="session")
        self.assertTrue(self.claude.run("arm_claude", session="session"))
        self.assertNotIn("model", self.request()["jobs"][0])
        self.assertEqual(self.request(model="opus")["jobs"][0]["model"], "opus")
        with self.assertRaises(ValueError):
            self.request(model="ignored")

    def test_pinned_overrides_cannot_be_claimed_by_manual_or_old_receiver(self):
        self.claude.run("set_mode", mode="cli", model="sonnet", effort="low")
        task = self.request(model="opus", reviewers=["antigravity"])
        job = task["jobs"][0]
        self.assertEqual((job["mode"], job["model"], job["effort"]), ("cli", "opus", "low"))
        self.assertNotIn("mode", task["jobs"][1])
        self.claude.run("set_mode", mode="cli", model="haiku", effort="medium")
        self.assertIsNone(self.claude.run("next_notice"))
        with self.assertRaises(ValueError):
            self.claude.run("set_mode", mode="desktop")
        with self.assertRaises(ValueError):
            self.claude.run("claim_task", job_id=job["id"])
        with self.assertRaises(sqlite3.IntegrityError), self.claude.db:
            self.claude.db.execute("UPDATE jobs SET state='claimed' WHERE id=?", (job["id"],))
        entry = self.claude.run("next_notice", cli=True)
        self.assertEqual(entry["model"], "opus")
        self.assertEqual(entry["effort"], "low")
        self.assertIsNone(self.claude.run("next_notice", cli=True))
        self.assertEqual(doctor.inspect(self.root)["agents"]["claude"]["state"], "receiving")
        with self.assertRaises(ValueError):
            call("claude", "claim_task", {"project": str(self.root), "job_id": job["id"], "cli": True})

    def test_no_new_mcp_configuration_or_shell_injection(self):
        self.claude.run("set_mode", mode="cli")
        for options in (
            {"model": "--help"},
            {"model": "sonnet/fake"},
            {"effort": "invalid"},
            {"command": "other"},
            {"profiles": {"claude": {"command": "x"}}},
            {"profiles": {"claude": {"mode": "cli"}}},
        ):
            with self.assertRaises(ValueError):
                self.request(**options)
        with self.assertRaises(ValueError):
            call("claude", "set_mode", {"project": str(self.root), "mode": "desktop"})
        path = cli.config_path("claude")
        path.write_text('{"command":"claude; echo nope"}')
        self.assertEqual(cli.init_config()["created"], [])
        with self.assertRaises(ValueError):
            cli.executable("claude")

    def test_manual_project_and_read_only_settings_enforced(self):
        register(self.root, automatic=False, writable=False)
        self.claude.run("set_mode", mode="cli")
        with self.assertRaises(ValueError):
            self.request(kind="implement")
        self.request()
        self.assertIsNone(self.claude.run("next_notice", cli=True))
        with self.assertRaises(ValueError):
            cli.watch(self.root, "claude", True)

    def test_provider_identity_does_not_require_a_specific_plan(self):
        for method, provider, plan, expected in (
            ("claude.ai", "firstParty", "enterprise", "subscription"),
            ("claude.ai", "firstParty", None, "oauth"),
            ("api_key", "firstParty", None, "api"),
            ("oauth_token", "gateway", None, "api"),
        ):
            auth = dict(loggedIn=True, authMethod=method, apiProvider=provider, subscriptionType=plan)
            with (
                patch.object(cli, "run", return_value=json.dumps(auth)),
                patch.dict(os.environ, {}, clear=True),
            ):
                self.assertEqual(cli.claude_auth("test", self.home)["auth"], expected)
        with patch.object(cli, "run", return_value='{"loggedIn":false}'), self.assertRaises(ValueError):
            cli.claude_auth("test", self.home)

    def test_packaged_cli_keeps_machine_settings_on_upgrade(self):
        folder = self.home / "catalog"
        package = json.loads(subprocess.check_output(BRIDGE + ["local-market", str(folder)]))
        root = Path(package["plugin"])
        for agent in ("claude", "codex", "antigravity"):
            self.assertEqual(
                (root / "cli" / (agent + ".json")).read_bytes(), cli.config_path(agent).read_bytes()
            )
        cli.config_path("claude").write_text('{"command":"custom-claude"}')
        command = [*BRIDGE[:3], str(root / "scripts/bridge.py"), "cli-config"]
        self.assertEqual(json.loads(subprocess.check_output(command))["created"], [])
        self.assertEqual(json.loads(cli.config_path("claude").read_text())["command"], "custom-claude")

    def test_cli_mode_and_defaults_do_not_leak_between_projects(self):
        self.claude.run("set_mode", mode="cli", model="haiku", effort="low")
        other = self.home / "other"
        other.mkdir()
        register(other, desktop=True, claude_native=True)
        info = call("codex", "list_agents", {"project": str(other)})
        self.assertEqual(info["receivers"]["claude"], {"mode": "desktop"})
        self.assertIsNotNone(self.agy.run("chat"))
        task = self.request()
        self.assertEqual(task["jobs"][0]["effort"], "low")
        self.assertEqual(task["jobs"][0]["model"], "haiku")

    def test_invalidated_input_releases_cli_job_as_stale(self):
        self.claude.run("set_mode", mode="cli")
        task = self.request()
        self.file.write_text("changed")
        cli.dispatch_cli(self.claude)
        self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "stale")


@unittest.skipUnless(os.name == "posix", "executable Python test fixtures")
class Process(Fixture):
    def fake(self, agent, name, model=None):
        binary = self.home / name
        peer = "fake_codex.py" if agent == "codex" else "fake_subscription.py"
        binary.write_text("#!" + sys.executable + "\n" + Path(__file__).with_name(peer).read_text())
        binary.chmod(0o700)
        config = {"command": str(binary)}
        if model:
            config = {"command": "not-selected", "models": {model: config}}
        cli.config_path(agent).write_text(json.dumps(config))
        return binary.with_suffix(".log")

    def test_custom_executable_passes_only_own_credentials(self):
        log = self.fake("claude", "custom claude", "sonnet")
        self.claude.run("set_mode", mode="cli", model="opus", effort="medium")
        task = self.request(kind="implement", model="sonnet", effort="high", scope="files")
        with patch.dict(
            os.environ,
            ANTHROPIC_API_KEY="test",
            CLAUDE_CODE_OAUTH_TOKEN="test",
            CLAUDE_CODE_EFFORT_LEVEL="max",
            GOOGLE_API_KEY="test",
            OPENAI_API_KEY="test",
        ):
            subprocess.run(
                BRIDGE + ["watch-cli", "claude", "--project", str(self.root), "--once"],
                check=True,
                timeout=10,
            )
        self.assertEqual(len(log.read_text().splitlines()), 2)
        self.assertEqual(self.file.read_text(encoding="utf8"), "수정")
        self.assertEqual((self.root / "unlisted.txt").read_text(), "private")
        context = self.codex.run("get_context", task_id=task["id"])
        self.assertEqual(context["state"], "done")
        self.assertEqual(context["jobs"][0]["result"]["evidence"], "high")

    def test_alternate_key_login_can_run_without_changing_default_command(self):
        log = self.fake("claude", "claude-example-api")
        self.claude.run("set_mode", mode="cli", model="opus", effort="high")
        task = self.request()
        cli.dispatch_cli(self.claude)
        self.assertEqual(len(log.read_text().splitlines()), 2)
        self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "done")
        self.assertEqual(self.codex.run("account_activity")["claude"]["auth"], "api")

    def test_no_usage_credit_confirmation_and_no_duplicate_dispatch(self):
        log = self.fake("claude", "claude")
        self.claude.run("set_mode", mode="cli", model="opus", effort="high")
        self.request()
        with exclusive(self.root, "claude"):
            self.assertFalse(cli.dispatch_cli(self.claude))
        self.assertFalse(log.exists())
        cli.dispatch_cli(self.claude)
        self.assertEqual(len(log.read_text().splitlines()), 2)

    def test_malformed_and_wrong_model_results_cannot_write_back(self):
        self.claude.run("set_mode", mode="cli", model="sonnet", effort="medium")
        for name in ("invalid", "mismatch"):
            self.fake("claude", name)
            task = self.request(kind="implement", scope="files")
            cli.dispatch_cli(self.claude)
            self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "blocked")
            self.assertEqual(self.file.read_text(), "원본")

    def test_gemini_leaves_overage_to_host_and_checks_effort(self):
        self.agy.run("set_mode", mode="cli", model="gemini-test", effort="high")
        for name, effort in (("empty", "high"), ("unknown", "low")):
            log = self.fake("antigravity", name)
            task = self.request(to="antigravity", effort=effort)
            cli.dispatch_cli(self.agy)
            self.assertEqual("--input-format" in log.read_text(), name == "empty")
            self.assertEqual(
                self.codex.run("get_status", task_id=task["id"])["state"],
                "done" if name == "empty" else "blocked",
            )

    def test_both_cli_receivers_and_followup_review(self):
        self.fake("claude", "claude-mutate")
        self.fake("antigravity", "agy")
        self.agy.run("set_mode", mode="cli", model="gemini-test")
        self.claude.run("set_mode", mode="cli", model="opus")
        task = self.request(
            to="antigravity",
            kind="implement",
            scope="files",
            reviewers=["claude"],
            profiles={"claude": {"effort": "high"}, "antigravity": {"effort": "high"}},
        )
        cli.dispatch_cli(self.agy)
        cli.dispatch_cli(self.claude)
        result = self.codex.run("get_context", task_id=task["id"])
        self.assertEqual(result["state"], "done")
        self.assertEqual(result["jobs"][1]["result"]["summary"], "opus")
        self.assertEqual(self.file.read_text(encoding="utf8"), "수정")

    def test_gameops_request_identity_and_json(self):
        self.fake("antigravity", "agy")
        self.agy.run("set_mode", mode="cli", model="gemini-test", effort="high")
        args = {
            "project": str(self.root),
            "to": "antigravity",
            "request": "test",
            "kind": "analysis",
            "project_ref": "files",
            "files": ["Game.cs"],
            "client_id": "a" * 32,
        }
        task = call("gameops", "request_task", args)
        cli.dispatch_cli(self.agy)
        result = call("gameops", "request_task", args)
        self.assertEqual(result["id"], task["id"])
        self.assertEqual(result["state"], "done")
        with self.assertRaises(ValueError):
            call("gameops", "request_task", dict(args, effort="low"))

    def test_concurrent_edit_or_permission_change_keeps_original(self):
        self.fake("claude", "claude")
        self.claude.run("set_mode", mode="cli", model="sonnet", effort="high")
        for change in ("edit", "revoke"):
            task = self.request(kind="implement", scope="files")

            def invoke(agent, binary, cwd, profile, context, change=change):
                (cwd / "Game.cs").write_text("agent")
                if change == "edit":
                    self.file.write_text("user")
                else:
                    self.codex.run("set_write_access", writable=False)
                return {"status": "done", "summary": "test", "evidence": ""}

            with patch.object(cli, "invoke", side_effect=invoke):
                cli.dispatch_cli(self.claude)
            self.assertEqual(self.file.read_text(), "user")
            state = self.codex.run("get_status", task_id=task["id"])
            self.assertEqual(state["state"], "blocked")

    def test_gameops_discovery_uses_read_only_project_tools(self):
        log = self.fake("claude", "claude")
        self.claude.run("set_mode", mode="cli", model="sonnet", effort="high")
        task = call(
            "gameops",
            "request_task",
            {
                "project": str(self.root),
                "to": "claude",
                "kind": "analysis",
                "project_ref": "discover",
                "files": [],
                "request": "discover",
                "client_id": "7" * 32,
            },
        )
        cli.dispatch_cli(self.claude)
        self.assertEqual(len(log.read_text().splitlines()), 2)
        self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "done")
        self.assertEqual(self.file.read_text(encoding="utf8"), "원본")

    def test_ephemeral_codex_plan(self):
        self.fake("codex", "codex")
        self.codex.run("set_mode", mode="cli", model="test-model", effort="high")
        task = self.request(to="codex")
        cli.dispatch_cli(self.codex)
        self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "done")
