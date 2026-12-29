"""CLI modes, real process boundaries, no provider access and no real credentials."""

import contextlib
import json
import os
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
import doctor
import subscription as cli
from locking import exclusive
from protocol import call
from store import Store, db_path, projects, register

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
        register(self.root, automatic=True)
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
    def test_upgrade_keeps_defaults_and_history_without_replaying_desktop_work(self):
        pending = self.request()
        job_id = pending["jobs"][0]["id"]
        with self.claude.db as db:
            db.executescript("""
                CREATE TABLE desktop_defaults(agent TEXT PRIMARY KEY, model TEXT, effort TEXT);
                INSERT INTO desktop_defaults VALUES('claude','opus','high'), ('codex','old','low');
                DELETE FROM cli_modes WHERE agent='claude';
                UPDATE cli_modes SET model='current', effort='medium' WHERE agent='codex';
                CREATE TABLE chats(agent TEXT PRIMARY KEY, enabled INTEGER);
                INSERT INTO chats VALUES('claude',1);
                CREATE TABLE claude_listener(session TEXT);
                INSERT INTO claude_listener VALUES('old-chat');
                ALTER TABLE registration ADD COLUMN claude_native INTEGER NOT NULL DEFAULT 1;
                UPDATE settings SET writable=0;
            """)
            db.execute("UPDATE request_policy SET assignments=? WHERE task=?",
                       (json.dumps({"analysis": {"claude": {"mode": "desktop", "permission": "read"}}}),
                        pending["id"]))
        upgraded = self.store("claude")
        info = upgraded.run("list_agents")
        self.assertFalse(info["allow_write"])
        self.assertEqual(info["receivers"]["claude"], {"mode": "cli", "model": "opus", "effort": "high"})
        self.assertEqual(info["receivers"]["codex"]["model"], "current")
        self.assertFalse(upgraded.rows("SELECT * FROM chats WHERE enabled=1"))
        self.assertFalse(upgraded.rows("SELECT * FROM claude_listener"))
        self.assertEqual(upgraded.one("SELECT claude_native FROM registration")["claude_native"], 0)
        self.assertIsNone(upgraded.run("next_notice"))
        with self.assertRaisesRegex(ValueError, "Pre-migration"):
            upgraded.run("claim_task", job_id=job_id)
        self.assertEqual(upgraded.run("get_context", task_id=pending["id"])["jobs"][0]["attempts"], 0)
        self.codex.run("cancel_task", task_id=pending["id"])
        upgraded.run("set_defaults")
        self.assertNotIn("model", self.store("claude").run("list_agents")["receivers"]["claude"])

    def test_no_legacy_receiver_commands_or_flags(self):
        for args in (["mcp", "codex", "--legacy"], ["watch"], ["mode", "claude", "desktop"],
                     ["session-hook"], ["reset-chat"], ["claude-wait"], ["init", "--desktop"],
                     ["setup", "--only", "sidecar"]):
            with self.subTest(args=args):
                result = subprocess.run(BRIDGE + args, cwd=self.root, stdin=subprocess.DEVNULL,
                                        capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_defaults_are_cli_only_and_reset_without_changing_project_permissions(self):
        self.command("defaults", "claude", "--model", "opus", "--effort", "high")
        register(self.root)
        self.assertEqual(self.command("status", "--local")["receivers"]["claude"],
                         {"mode": "cli", "model": "opus", "effort": "high"})
        self.command("defaults", "claude")
        self.assertEqual(self.request()["jobs"][0]["model"], "sonnet")
        self.assertTrue(self.claude.run("list_agents")["allow_write"])

    def test_pinned_overrides_cannot_be_claimed_by_manual_or_old_receiver(self):
        self.claude.run("set_defaults", model="sonnet", effort="low")
        task = self.request(model="opus", reviewers=["antigravity"])
        job = task["jobs"][0]
        self.assertEqual((job["mode"], job["model"], job["effort"]), ("cli", "opus", "low"))
        self.assertEqual(task["jobs"][1]["mode"], "cli")
        self.claude.run("set_defaults", model="haiku", effort="medium")
        with self.assertRaises(sqlite3.IntegrityError), self.claude.db:
            self.claude.db.execute("UPDATE jobs SET state='claimed' WHERE id=?", (job["id"],))
        entry = self.claude.run("next_notice")
        self.assertEqual(entry["model"], "opus")
        self.assertEqual(entry["effort"], "low")
        self.assertIsNone(self.claude.run("next_notice"))
        self.assertEqual(doctor.inspect(self.root)["agents"]["claude"]["mode"], "cli")
        with self.assertRaises(ValueError):
            call("claude", "claim_task", {"project": str(self.root), "job_id": job["id"], "cli": True})

    def test_no_new_mcp_configuration_or_shell_injection(self):
        self.claude.run("set_defaults")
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
        self.claude.run("set_defaults")
        with self.assertRaises(ValueError):
            self.request(kind="implement")
        self.request()
        self.assertIsNone(self.claude.run("next_notice"))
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
        self.claude.run("set_defaults", model="haiku", effort="low")
        other = self.home / "other"
        other.mkdir()
        register(other)
        info = call("codex", "list_agents", {"project": str(other)})
        self.assertEqual(info["receivers"]["claude"], {"mode": "cli"})
        self.assertNotIn("chats", info)
        task = self.request()
        self.assertEqual(task["jobs"][0]["effort"], "low")
        self.assertEqual(task["jobs"][0]["model"], "haiku")

    def test_invalidated_input_releases_cli_job_as_stale(self):
        self.claude.run("set_defaults")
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
        self.claude.run("set_defaults", model="opus", effort="medium")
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
        self.claude.run("set_defaults", model="opus", effort="high")
        task = self.request()
        cli.dispatch_cli(self.claude)
        self.assertEqual(len(log.read_text().splitlines()), 2)
        self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "done")
        self.assertEqual(self.codex.run("account_activity")["claude"]["auth"], "api")

    def test_no_usage_credit_confirmation_and_no_duplicate_dispatch(self):
        log = self.fake("claude", "claude")
        self.claude.run("set_defaults", model="opus", effort="high")
        self.request()
        with exclusive(self.root, "claude"):
            self.assertFalse(cli.dispatch_cli(self.claude))
        self.assertFalse(log.exists())
        cli.dispatch_cli(self.claude)
        self.assertEqual(len(log.read_text().splitlines()), 2)

    def test_malformed_and_wrong_model_results_cannot_write_back(self):
        self.claude.run("set_defaults", model="sonnet", effort="medium")
        for name in ("invalid", "mismatch"):
            self.fake("claude", name)
            task = self.request(kind="implement", scope="files")
            cli.dispatch_cli(self.claude)
            self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "blocked")
            self.assertEqual(self.file.read_text(), "원본")

    def test_gemini_leaves_overage_to_host_and_checks_effort(self):
        self.agy.run("set_defaults", model="gemini-test", effort="high")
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
        self.agy.run("set_defaults", model="gemini-test")
        self.claude.run("set_defaults", model="opus")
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
        self.agy.run("set_defaults", model="gemini-test", effort="high")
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
        self.claude.run("set_defaults", model="sonnet", effort="high")
        for change in ("edit", "revoke"):
            task = self.request(kind="implement", scope="files")

            def invoke(agent, binary, cwd, profile, context, change=change, **options):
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
        self.claude.run("set_defaults", model="sonnet", effort="high")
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

    def test_project_sandbox_is_off_by_default_and_applies_to_every_agent(self):
        """The CLI peers check the matching flags, so every combination must reach done."""
        self.assertFalse(self.codex.run("list_agents")["sandbox"])
        self.fake("claude", "claude")
        self.fake("antigravity", "agy")
        self.fake("codex", "codex")
        self.agy.run("set_defaults", model="gemini-test", effort="high")
        self.claude.run("set_defaults", model="sonnet", effort="high")
        for enabled in (False, True):
            if enabled:
                self.assertTrue(self.command("permissions", "--sandbox")["sandbox"])
            for store in (self.claude, self.agy, self.codex):
                for kind, permission in (("analysis", "read"), ("qa", "test"), ("implement", "edit")):
                    task = self.request(to=store.agent, kind=kind, permission=permission, files=[])
                    cli.dispatch_cli(store)
                    state = self.codex.run("get_context", task_id=task["id"])
                    self.assertEqual(state["state"], "done", (enabled, store.agent, permission, state["jobs"][0]))

    def test_sandbox_setting_is_explicit_visible_and_survives_registration(self):
        self.assertEqual(subprocess.run(BRIDGE + ["permissions", "--project", str(self.root)],
                                        capture_output=True, timeout=12).returncode, 2)
        result = self.command("permissions", "--sandbox", "--read-only")
        self.assertEqual((result["sandbox"], result["allow_write"]), (True, False))
        self.assertTrue(self.command("permissions", "--allow-write")["allow_write"])
        self.assertTrue(self.command("status", "--local")["sandbox"])
        self.assertIn("샌드박스 켜짐", doctor.text(doctor.diagnose(self.root)))
        listed = json.loads(subprocess.check_output(BRIDGE + ["projects"], timeout=12))["projects"]
        self.assertEqual([p["sandbox"] for p in listed], [True])
        self.codex.run("unregister")
        register(self.root)
        self.assertTrue(self.store("codex").run("list_agents")["sandbox"])
        self.assertFalse(self.command("permissions", "--no-sandbox")["sandbox"])
        with self.assertRaises(ValueError):
            call("claude", "set_sandbox", {"project": str(self.root), "enabled": False})

    def test_registry_lists_projects_from_before_the_sandbox_setting(self):
        with contextlib.closing(sqlite3.connect(db_path(self.root))) as db, db:
            db.execute("DROP TABLE project_sandbox")
        self.assertEqual([p["sandbox"] for p in projects()["projects"]], [False])
        self.assertFalse(self.store("codex").run("list_agents")["sandbox"])

    def test_antigravity_discovery_can_use_a_read_only_shell(self):
        self.fake("antigravity", "agy")
        self.agy.run("set_defaults", model="gemini-test", effort="high")
        discover = call("gameops", "request_task", {
            "project": str(self.root), "to": "antigravity", "kind": "analysis", "project_ref": "discover",
            "files": [], "request": "discover", "client_id": "8" * 32})
        cli.dispatch_cli(self.agy)
        self.assertEqual(self.codex.run("get_status", task_id=discover["id"])["state"], "done")

    def test_antigravity_missing_result_reports_the_likely_cause(self):
        self.fake("antigravity", "unanswered")
        self.agy.run("set_defaults", model="gemini-test", effort="high")
        task = self.request(to="antigravity")
        cli.dispatch_cli(self.agy)
        context = self.codex.run("get_context", task_id=task["id"])
        self.assertEqual(context["state"], "blocked")
        self.assertIn("tool that needs approval", context["jobs"][0]["result"]["evidence"])

    def test_claude_denied_tool_keeps_result_and_is_reported(self):
        self.fake("claude", "claude")
        task = self.request(model="sonnet", effort="high")
        cli.dispatch_cli(self.claude)
        context = self.codex.run("get_context", task_id=task["id"])
        self.assertEqual(context["state"], "done")
        self.assertEqual(context["jobs"][0]["result"]["summary"], "sonnet")
        status = self.codex.run("get_status", task_id=task["id"])
        self.assertEqual(status["jobs"][0]["observed"]["denied_tools"], ["Bash"])
        self.assertNotIn("never-log", json.dumps([context, status]))
        task = self.request(kind="implement", model="sonnet", effort="high", files=[])
        cli.dispatch_cli(self.claude)
        status = self.codex.run("get_status", task_id=task["id"])
        self.assertEqual(status["state"], "done")
        self.assertNotIn("denied_tools", status["jobs"][0]["observed"])

    def test_claude_execution_error_is_still_blocked(self):
        self.fake("claude", "failed")
        task = self.request(model="sonnet", effort="high")
        cli.dispatch_cli(self.claude)
        self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "blocked")

    def test_stopping_a_cli_also_stops_commands_in_their_own_process_group(self):
        # Claude Code runs shell commands this way. Killing only its group leaves them editing files.
        late = self.root / "late.txt"
        ready = self.root / "ready"
        child = f"import time; time.sleep(3); open({str(late)!r}, 'w').write('late')"
        script = (f"import subprocess,sys,time; subprocess.Popen([sys.executable, '-c', {child!r}], start_new_session=True);"
                  f"open({str(ready)!r}, 'w').close(); time.sleep(30)")
        with self.assertRaisesRegex(ValueError, "stopped"):
            cli.run(sys.executable, ["-c", script], str(self.root), "{}", check=lambda: not ready.exists())
        time.sleep(3.5)
        self.assertFalse(late.exists())

    def test_chat_work_has_no_time_limit_but_the_external_queue_does(self):
        script = ("import json,time; print(json.dumps({'type':'system'}),flush=True); time.sleep(1.6);"
                  "print(json.dumps({'type':'result'}),flush=True)")

        class Watch:
            inherit = ()

            def observe(self, obj):
                pass
        args = (sys.executable, ["-c", script], str(self.root), "{}")
        with patch.object(cli, "QUEUE_LIMIT", 0.3):
            self.assertIn("result", cli.run(*args, check=lambda: True, agent="claude", progress=Watch()))
            with self.assertRaisesRegex(ValueError, "timed out"):
                cli.run(*args, check=lambda: True, agent="claude")

    def test_claude_model_names_and_confirmation(self):
        self.fake("claude", "claude")
        for model in ("fable", "opus[1m]", "claude-opus-5-6", "claude-opus-5-6[1m]"):
            self.claude.run("set_defaults", model=model, effort="high")
            task = self.request()
            cli.dispatch_cli(self.claude)
            state = self.codex.run("get_context", task_id=task["id"])
            self.assertEqual(state["state"], "done", (model, state["jobs"][0]))
        for name in ("gpt-5", "gemini-test", "opuss", "Opus", "opus; ls", "opus[2m]"):
            with self.assertRaisesRegex(ValueError, "Claude model|Invalid model"):
                self.claude.run("set_defaults", model=name)
        used = {"claude-haiku-5-5": {"outputTokens": 9}, "claude-opus-5-6[1m]": {"outputTokens": 700}}
        for model in ("opus", "opus[1m]", "claude-opus-5-6", "best"):
            self.assertEqual(cli.confirmed_model(model, used), "claude-opus-5-6[1m]")
        for model in ("sonnet", "claude-opus-5", "claude-opus-5-6-20260601"):
            with self.assertRaisesRegex(ValueError, "did not confirm"):
                cli.confirmed_model(model, used)

    def test_npm_shims_run_the_program_behind_them(self):
        npm = self.home / "npm"
        native = npm / "node_modules/@anthropic-ai/claude-code/node_modules/@anthropic-ai/claude-code-win32-x64/claude.exe"
        native.parent.mkdir(parents=True)
        native.touch(mode=0o755)
        shim = npm / "claude.cmd"
        shim.write_text('"%dp0%\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe" %*')
        with patch.dict(os.environ, PROCESSOR_ARCHITECTURE="AMD64", PATH=""), \
                patch.object(cli.shutil, "which", return_value=str(shim)):
            self.assertEqual(cli.resolve_binary("claude", self.root), str(native))
            # A personal wrapper may select another account. Never replace it silently.
            shim.write_text("set ANTHROPIC_BASE_URL=https://example.invalid")
            with self.assertRaisesRegex(ValueError, r"\.exe"):
                cli.resolve_binary("claude", self.root)

    def test_ephemeral_codex_plan(self):
        self.fake("codex", "codex")
        self.codex.run("set_defaults", model="test-model", effort="high")
        task = self.request(to="codex")
        cli.dispatch_cli(self.codex)
        self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "done")
