"""One-step setup, diagnosis and reconnection with disposable homes and offline app commands."""

import contextlib
import json
import os
import shlex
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
import installer
from desktop import claude_hook
from protocol import call
from store import Store, register

FIRST = "07f14d50-8f35-465f-9d6a-3a62f1d021ba"
SECOND = "abe42530-625c-4caa-9da4-82325f54fb3a"
FAKE = [sys.executable, "-I", str(PLUGIN / "tests/fake_apps.py")]
CLIS = {app: [*FAKE, app] for app in ("codex", "claude")}
ALL = installer.STEPS


class Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "사용자 home"
        self.root = self.home / "My 게임"
        self.root.mkdir(parents=True)
        (self.root / ".git").mkdir()
        (self.root / "Game.cs").write_text("v1")
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("AGENT_BRIDGE_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "FAKE_FAIL"):
            os.environ.pop(name, None)
        self.agy = self.home / ".gemini/config/plugins/agent-bridge"

    def setup(self, **options):
        options = {"only": ALL, "clis": CLIS, **options}
        result = installer.setup(self.root, **options)
        return result, {step["step"]: step for step in result["steps"]}

    def calls(self):
        log = self.home / "calls.log"
        lines = [json.loads(line) for line in log.read_text("utf8").splitlines()] if log.exists() else []
        log.unlink(missing_ok=True)
        return lines

    def store(self, agent="claude"):
        store = Store(self.root, agent)
        self.addCleanup(store.close)
        return store

    def old_catalog(self, name, version="1.5.0"):
        """A complete catalog of an earlier release."""
        root = self.home / "old" / name
        installer.write_catalog(root, name)
        for app in installer.AGENTS:
            path = root / f"plugins/agent-bridge/.{app}-plugin/plugin.json"
            path.write_text(path.read_text("utf8").replace(installer.release(), version), "utf8")
        (root / "plugins/agent-bridge/scripts/doctor.py").unlink()
        return root

    def old_install(self, app, name, enabled=True):
        catalog = self.old_catalog(name)
        for args in (("marketplace", "add", str(catalog)), ("add" if app == "codex" else "install", "agent-bridge@" + name)):
            subprocess.run([*CLIS[app], "plugin", *args], check=True)
        if not enabled:
            subprocess.run([*CLIS[app], "plugin", "disable", "agent-bridge@" + name], check=True)

    def prompt(self, text, session=FIRST, event="UserPromptSubmit", **extra):
        data = dict(cwd=str(self.root), session_id=session, hook_event_name=event, prompt=text, **extra)
        return claude_hook(data)


class Setup(Home):
    def test_package_lists_every_runtime_file(self):
        scripts = {"scripts/" + p.name for p in (PLUGIN / "scripts").glob("*.py")}
        self.assertEqual(scripts, {name for name in installer.FILES if name.startswith("scripts/")})
        self.assertNotRegex(installer.MARKET, r"\d")

    def test_first_setup_installs_registers_and_second_changes_nothing(self):
        result, steps = self.setup()
        self.assertTrue(result["ok"], result)
        self.assertEqual({s["state"] for s in steps.values()}, {"done"})
        self.assertEqual(result["restart"], ["codex", "claude", "antigravity"])
        for app in installer.AGENTS:
            self.assertTrue(installer.installation(app)["ready"], app)
        info = self.store().run("list_agents")
        self.assertTrue(info["desktop"] and info["claude_native"] and info["allow_write"])
        found = installer.sidecar(self.root)
        self.assertFalse(found["enabled"], "Permissions stay with the user")
        spec = json.loads((self.home / ".gemini/config/sidecars" / found["id"] / "sidecar.json").read_text("utf8"))
        self.assertIn(str(self.agy / "scripts/bridge.py"), spec["args"])
        self.assertEqual(spec["agent_permissions"]["workspace_uris"], [self.root.as_uri()])
        self.assertFalse((self.home / ".gemini/config/config.json").exists())
        self.calls()
        files = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file() and ".sqlite3" not in p.name}
        result, steps = self.setup()
        self.assertEqual({s["state"] for s in steps.values()}, {"kept"})
        self.assertEqual((self.calls(), result["restart"]), ([], []))
        self.assertEqual(files, {p: p.read_bytes() for p in files})

    def test_upgrade_reuses_one_catalog_and_preserves_the_codex_configuration(self):
        self.old_install("codex", "groot-claude-market")
        self.old_install("claude", "groot-claude-market", enabled=False)
        self.old_install("claude", "agent-bridge-local", enabled=False)
        self.old_install("claude", "agent-bridge-local-1-5")
        config = self.home / ".codex/config.toml"
        original = config.read_bytes()
        self.agy.parent.mkdir(parents=True)
        (self.home / "old/agent-bridge-local/plugins/agent-bridge").rename(self.agy)
        self.calls()
        result, steps = self.setup()
        self.assertTrue(result["ok"], result)
        for app in installer.AGENTS:
            self.assertIn("1.5.0 → " + installer.release(), steps[app]["message"])
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual(installer.active("claude"), [installer.MARKET])
        backups = list((self.home / ".agent-bridge/backup").iterdir())
        self.assertEqual([p.name.rsplit("-", 1)[0] for p in backups], ["antigravity-1.5.0"])
        self.assertFalse((backups[0] / "scripts/doctor.py").exists())
        # A later release updates the same registration instead of adding another one.
        market = installer.market() / "plugins/agent-bridge/.claude-plugin/plugin.json"
        market.write_text(market.read_text("utf8").replace(installer.release(), "1.5.9"), "utf8")
        records = self.home / ".claude/plugins/installed_plugins.json"
        records.write_text(records.read_text("utf8").replace(f'"{installer.release()}"', '"1.5.9"'), "utf8")
        before = installer.entries("claude")
        self.calls()
        self.assertTrue(self.setup(only=["claude"])[0]["ok"])
        self.assertEqual([c[2:4] for c in self.calls()], [
            ["marketplace", "update"], ["update", "agent-bridge@" + installer.MARKET]])
        self.assertEqual(installer.entries("claude"), before)

        self.assertEqual(installer.leftovers(), [
            "agent-bridge-local", "agent-bridge-local-1-5", "groot-claude-market"])
        self.assertTrue(installer.prune(CLIS)["ok"])
        self.assertEqual(installer.entries("claude"), {installer.MARKET: True})
        known = json.loads((self.home / ".claude/plugins/known_marketplaces.json").read_text("utf8"))
        self.assertEqual(set(known), {installer.MARKET, "groot-claude-market"})
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual(installer.prune(CLIS)["steps"], [])

    def test_failed_app_restores_its_previous_copy_and_does_not_stop_the_rest(self):
        self.old_install("claude", "groot-claude-market")
        with patch.dict(os.environ, FAKE_FAIL="claude install"):
            result, steps = self.setup()
        self.assertFalse(result["ok"])
        self.assertEqual(steps["claude"]["state"], "failed")
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(installer.active("claude"), ["groot-claude-market"])
        self.assertEqual({steps[s]["state"] for s in ("codex", "antigravity", "project", "sidecar")}, {"done"})
        self.assertIsNotNone(installer.registered(self.root))

    def test_missing_cli_and_app_are_reported_without_blocking_registration(self):
        result, steps = self.setup(clis={})
        self.assertTrue(result["ok"])
        self.assertEqual(steps["claude"]["state"], "manual")
        self.assertIn(str(installer.market()), steps["claude"]["message"])
        self.assertTrue(installer.script().is_file())
        with patch.object(installer, "present", return_value=False):
            result, steps = self.setup(only=None)
        self.assertEqual({steps[a]["state"] for a in installer.AGENTS}, {"skipped"})
        self.assertEqual(steps["project"]["state"], "kept")

    def test_unusable_python_changes_nothing(self):
        with patch.object(installer.shutil, "which", return_value=None):
            result, _ = self.setup()
        self.assertFalse(result["ok"])
        self.assertIn("python3", result["steps"][0]["message"])
        self.assertFalse(self.agy.exists() or installer.market().exists() or (self.root / ".agent-bridge").exists())

    def test_never_replaces_newer_foreign_or_linked_plugins(self):
        manifest = self.agy / ".antigravity-plugin/plugin.json"
        manifest.parent.mkdir(parents=True)
        for content, state in (('{"name":"agent-bridge","version":"9.9.9"}', "kept"), ('{"name":"mine"}', "failed")):
            manifest.write_text(content)
            self.assertEqual(self.setup(only=["antigravity"])[1]["antigravity"]["state"], state)
            self.assertEqual(manifest.read_text(), content)
        if os.name == "posix":
            manifest.unlink()
            manifest.parent.rmdir()
            self.agy.rmdir()
            other = self.home / "other"
            other.mkdir()
            self.agy.symlink_to(other)
            self.assertEqual(self.setup(only=["antigravity"])[1]["antigravity"]["state"], "failed")
            self.assertEqual(list(other.iterdir()), [])

    def test_failed_write_restores_the_running_files(self):
        self.agy.parent.mkdir(parents=True)
        self.old_catalog("agent-bridge-local")
        (self.home / "old/agent-bridge-local/plugins/agent-bridge").rename(self.agy)
        before = {p: p.read_bytes() for p in self.agy.rglob("*") if p.is_file()}
        real, seen = installer.write, []

        def fail_late(path, data):
            if path.name == "store.py" and not seen:
                seen.append(path)
                raise OSError("disk full")
            real(path, data)

        installer.prepare_market()
        with patch.object(installer, "write", fail_late):
            self.assertEqual(self.setup(only=["antigravity"])[1]["antigravity"]["state"], "failed")
        self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_existing_mode_and_permissions_are_kept_unless_requested(self):
        register(self.root, automatic=True, writable=False)
        _, steps = self.setup(only=["project"])
        self.assertEqual(steps["project"]["state"], "kept")
        info = self.store().run("list_agents")
        self.assertEqual((info["desktop"], info["allow_write"]), (False, False))
        self.setup(only=["project"], writable=True)
        self.assertTrue(self.store().run("list_agents")["allow_write"])
        other = self.home / "read only"
        other.mkdir()
        installer.setup(other, writable=False, only=["project"])
        self.assertFalse(installer.registered(other)["allow_write"])

    def test_root_selection_never_uses_the_home_folder(self):
        nested = self.root / "Unity/Assets"
        nested.mkdir(parents=True)
        self.assertEqual(installer.choose_root(nested), self.root)
        (self.home / ".git").mkdir()
        plain = self.home / "plain"
        plain.mkdir()
        self.assertEqual(installer.choose_root(plain), plain)
        result = installer.setup(self.home, only=["project"])
        self.assertFalse(result["ok"])

    def test_sidecar_detection_covers_bundled_and_editor_style_uris(self):
        self.assertIsNone(installer.sidecar(self.root))
        config = self.home / ".gemini/config/config.json"
        config.parent.mkdir(parents=True)
        uri = self.root.as_uri()
        for value, on in ((uri, True), (installer.unquote(uri), False)):
            state = {"agent-bridge/inbox": {"argumentValues": {"project": value}}}
            config.write_text(json.dumps({"plugins": {"agent-bridge": {"enabled": on}}, "sidecars": state}), "utf8")
            self.assertIs(installer.sidecar(self.root)["enabled"], on)
        config.unlink()
        self.setup(only=["antigravity", "project", "sidecar"])
        spec = next((self.home / ".gemini/config/sidecars").glob("*/sidecar.json"))
        spec.write_text(spec.read_text("utf8").replace("agent-bridge_agent-bridge/claim_task", "old/claim_task"), "utf8")
        before = spec.read_bytes()
        self.assertFalse(installer.sidecar(self.root)["valid"])
        self.assertEqual(self.setup(only=["sidecar"])[1]["sidecar"]["state"], "manual")
        self.assertEqual(spec.read_bytes(), before)
        with patch.object(installer.os, "name", "nt"):
            self.assertTrue(installer.same_uri("file:///c%3A/Work/Game", "file:///C:/Work/Game"))

    def test_toml_fallback_and_line_endings(self):
        text = (
            "model = \"x\"\n[marketplaces.groot-claude-market] # git\nsource_type = \"git\"\nsource = 'C:\\repo'\n"
            "[plugins.\"agent-bridge@groot-claude-market\"]\nenabled = true # on\n"
            "[plugins.\"agent-bridge@old\"]\nenabled = false\n[projects.\"/a\"]\nenabled = true\n"
        )
        parsed = installer.parse_tables(text)
        self.assertEqual(parsed["plugins"], {
            "agent-bridge@groot-claude-market": {"enabled": True}, "agent-bridge@old": {"enabled": False}})
        self.assertEqual(parsed["marketplaces"]["groot-claude-market"], {"source_type": "git", "source": "C:\\repo"})
        with contextlib.suppress(ImportError):
            import tomllib

            real = tomllib.loads(text)
            self.assertEqual({k: real[k] for k in parsed}, parsed)
        path = self.home / "a.txt"
        path.write_bytes(b"one\r\ntwo\r\n")
        self.assertTrue(installer.matches(self.home, {"a.txt": b"one\ntwo\n"}))

    def test_windows_commands_avoid_shell_shims(self):
        npm = self.home / "npm"
        native = npm / "node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe"
        entry = npm / "node_modules/@anthropic-ai/claude-code/cli.js"
        for path in (native, entry, npm / "codex.cmd", npm / "claude.cmd"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        with patch.dict(os.environ, PATH=str(npm), PROCESSOR_ARCHITECTURE="AMD64", APPDATA=""), patch.object(
            installer.shutil, "which", return_value="node.exe"
        ):
            self.assertEqual(installer.windows_cli("codex"), (str(native),))
            self.assertEqual(installer.windows_cli("claude"), ("node.exe", str(entry)))
            (npm / "claude.exe").touch()
            self.assertEqual(installer.windows_cli("claude"), (str(npm / "claude.exe"),))

    def test_command_line_reports_text_json_and_exit_code(self):
        cli = [sys.executable, "-I", "-B", str(PLUGIN / "scripts/bridge.py")]

        def run(*args, code=0):
            done = subprocess.run([*cli, *args], cwd=self.root, capture_output=True, encoding="utf8", timeout=30)
            self.assertEqual(done.returncode, code, done.stderr)
            return done.stdout

        clis = json.dumps(CLIS)
        self.assertTrue(json.loads(run("setup", "--only", "project", "--read-only", "--json"))["ok"])
        self.assertIn("기존 등록", run("setup", "--only", "project", "--clis", clis))
        self.assertIn("읽기 전용", run("doctor"))
        report = json.loads(run("doctor", "--json", "--project", str(self.root)))
        self.assertEqual(report["projects"][0]["agents"]["claude"]["state"], "setup")
        missing = json.loads(run("doctor", "--json", "--project", str(self.home / "missing")))
        self.assertFalse(missing["projects"][0]["registered"])
        with patch.dict(os.environ, FAKE_FAIL="claude marketplace"):
            run("setup", "--only", "claude", "--clis", clis, code=1)
        self.assertEqual(json.loads(run("prune", "--json", "--clis", clis))["steps"], [])


class Mode(Home):
    def cli(self, *args):
        args = [sys.executable, "-I", "-B", str(PLUGIN / "scripts/bridge.py"), *args]
        return json.loads(subprocess.check_output(args, cwd=self.root, timeout=15))

    def test_init_without_a_mode_keeps_receivers_and_the_connected_conversation(self):
        self.assertFalse(self.cli("init")["automatic"])
        self.cli("init", "--desktop", "--claude-native")
        self.store().run("bind_claude", session=FIRST)
        result = self.cli("init", "--read-only")
        self.assertTrue(result["automatic"] and result["desktop"] and result["claude_native"])
        self.assertFalse(result["writable"])
        self.assertEqual(self.store().run("listener")["session"], FIRST)
        self.assertFalse(self.cli("init", "--manual")["automatic"])
        self.assertIsNone(self.store().run("listener"))
        self.cli("init", "--auto")
        self.assertEqual([self.cli("init")[k] for k in ("automatic", "desktop")], [True, False])
        self.cli("unregister")
        self.assertFalse(self.cli("init")["automatic"])


class Connection(Home):
    def setUp(self):
        super().setUp()
        register(self.root, desktop=True, claude_native=True)

    def connect(self, session):
        return self.prompt("agent-bridge connect", session)

    def age(self, store, seconds):
        store.db.execute("UPDATE claude_listener SET updated=updated-?", (seconds,))

    def request(self):
        files = {"files": ["Game.cs"], "request": "check", "kind": "review", "to": "claude"}
        return call("codex", "request_task", {"project": str(self.root), **files})["jobs"][0]["id"]

    def test_closed_conversation_is_announced_and_taken_over(self):
        store = self.store()
        self.assertIsNone(self.prompt(None, SECOND, "SessionStart", source="startup"))
        self.connect(FIRST)
        waiter = store.run("arm_claude", session=FIRST)
        self.assertEqual(self.connect(SECOND)["decision"], "block")
        self.assertIsNone(self.prompt(None, SECOND, "SessionStart", source="startup"))
        self.prompt(None, FIRST, "SessionEnd")
        for source, shown in (("compact", False), ("startup", True)):
            notice = self.prompt(None, SECOND, "SessionStart", source=source)
            self.assertEqual(bool(notice), shown)
        self.assertIn("agent-bridge connect", notice["systemMessage"])
        self.assertIn("hookSpecificOutput", self.connect(SECOND))
        self.assertEqual(store.run("chat")["session"], SECOND)
        self.assertIsNotNone(store.run("arm_claude", session=SECOND))
        # The previous conversation can be reopened but no longer receives work.
        self.assertTrue(store.run("poll_claude", session=FIRST, waiter=waiter)["stop"])
        self.assertIsNone(store.run("arm_claude", session=FIRST))
        self.assertEqual(self.prompt("agent-bridge disconnect", FIRST)["decision"], "block")

    def test_silent_conversation_is_replaced_only_without_active_work(self):
        store = self.store()
        self.connect(FIRST)
        waiter = store.run("arm_claude", session=FIRST)
        job = self.request()
        self.assertEqual(store.run("poll_claude", session=FIRST, waiter=waiter)["entry"]["job"], job)
        self.age(store, 300)
        self.assertEqual(self.connect(SECOND)["decision"], "block", "An approval may be pending")
        claim = store.run("claim_task", job_id=job)
        self.age(store, 3600)
        self.prompt(None, FIRST, "SessionEnd")
        self.assertEqual(self.connect(SECOND)["decision"], "block", "The old conversation still holds work")
        store.run("submit_result", job_id=job, token=claim["token"], status="done", summary="ok", evidence="1")
        self.assertIn("hookSpecificOutput", self.connect(SECOND))
        store.run("arm_claude", session=SECOND)
        self.age(store, 91)
        self.assertIn("hookSpecificOutput", self.connect(FIRST))

    def test_disconnected_conversation_can_be_replaced(self):
        self.connect(FIRST)
        self.prompt("agent-bridge disconnect", FIRST)
        self.assertIsNone(self.prompt(None, SECOND, "SessionStart", source="startup"))
        self.assertIn("hookSpecificOutput", self.connect(SECOND))

    def state(self, app="claude"):
        return call("codex", "check_connection", {"project": str(self.root)})["agents"][app]

    def test_report_explains_each_claude_state(self):
        store = self.store()
        self.assertEqual(self.state()["state"], "setup")
        self.connect(FIRST)
        waiter = store.run("arm_claude", session=FIRST)
        self.assertEqual((self.state()["state"], self.state()["action"]), ("receiving", ""))
        job = self.request()
        self.assertEqual(self.state()["queued"], 1)
        store.run("poll_claude", session=FIRST, waiter=waiter)
        self.assertEqual(self.state()["state"], "busy")
        self.age(store, 700)
        self.assertIn("승인", self.state()["action"])
        store.run("claim_task", job_id=job)
        self.assertEqual(self.state()["state"], "busy")
        store.db.execute("DELETE FROM jobs")
        store.run("arm_claude", session=FIRST)
        self.age(store, 91)
        self.assertEqual(self.state()["state"], "disconnected")
        self.prompt(None, FIRST, "SessionEnd")
        self.assertIn("닫혔습니다", self.state()["detail"])
        register(self.root)
        self.assertEqual({self.state(a)["state"] for a in installer.AGENTS}, {"setup"})

    def test_failed_deliveries_are_separate_from_waiting_work_and_can_be_resent_together(self):
        jobs = [self.request() for _ in range(3)]
        store = self.store()
        now = int(time.time())
        fail = "UPDATE jobs SET attempts=3,notify_after=?,error=? WHERE id=?"
        store.db.execute(fail, (now + 60, None, jobs[1]))
        store.db.execute(fail, (now + 60, "Codex rejected\nthread/resume", jobs[2]))
        # The third notice may still be accepted until its delay ends. A recorded error is final.
        self.assertEqual((self.state()["queued"], [j["id"] for j in self.state()["failed"]]), (2, jobs[2:]))
        store.db.execute(fail, (now, None, jobs[1]))
        self.assertEqual((self.state()["queued"], [j["id"] for j in self.state()["failed"]]), (1, jobs[1:]))
        self.assertEqual(self.state("codex")["failed"], [])
        report = self.prompt("agent-bridge doctor")["reason"]
        self.assertIn("대기 업무 1건", report)
        self.assertIn("전달 실패: 검토 2건 · 알림을 수락하지 않았습니다. / Codex rejected thread/resume", report)
        command = next(line.strip() for line in report.splitlines() if " retry " in line)
        self.assertIn(f'"{self.root}"', command)
        self.assertIn("agent-bridge doctor", doctor.setup_text(
            {"version": "", "project": str(self.root), "steps": [], "restart": []}, doctor.diagnose(self.root)))
        args = shlex.split(command)
        self.assertEqual(args[0], "python3")
        reply = subprocess.check_output([sys.executable, *args[1:]], timeout=15)
        self.assertEqual(json.loads(reply), {"queued": jobs[1:]})
        self.assertEqual((self.state()["queued"], self.state()["failed"]), (3, []))
        self.assertNotIn("전달 실패", self.prompt("agent-bridge doctor")["reason"])

    def test_report_points_to_the_missing_antigravity_step(self):
        self.assertEqual(self.state("codex")["code"], "setup")
        self.assertIn("agent-bridge setup", self.state("codex")["action"])
        self.setup(only=["antigravity", "sidecar"])
        self.assertIn("Automations", self.state("codex")["action"])
        name = installer.sidecar(self.root)["id"]
        config = self.home / ".gemini/config/config.json"
        config.write_text(json.dumps({"sidecars": {name: {"enabled": True}}}), "utf8")
        self.assertIn("Antigravity 앱을 열어", self.state("antigravity")["action"])
        store = self.store("codex")
        chat = store.run("chat")
        store.run("update_chat", nonce=chat["nonce"], phase="ready", session="t")
        store.run("next_notice", session="t")
        self.assertEqual(self.state("codex")["state"], "receiving")
        store.run("update_chat", nonce=chat["nonce"], error="Codex requires ChatGPT login")
        self.assertIn("ChatGPT login", self.state("codex")["detail"])
        text = doctor.text(doctor.diagnose())
        self.assertIn(self.root.name, text)
        self.assertIn("✓ Antigravity: " + installer.release(), text)

    def test_typed_setup_connects_this_conversation_and_reports_skip_the_model(self):
        with patch.object(installer, "find_cli", return_value=()), patch.object(installer, "present", return_value=False):
            reply = self.prompt(" agent-bridge setup --read-only\n")
        self.assertIn("이 대화를 연결했습니다", reply["hookSpecificOutput"]["additionalContext"])
        self.assertFalse(self.store().run("list_agents")["allow_write"])
        self.assertIsNotNone(self.store().run("arm_claude", session=FIRST))
        report = self.prompt("agent-bridge doctor")
        self.assertEqual(report["decision"], "block")
        self.assertIn("✓ Claude: 수신 중", report["reason"])
        self.assertIn("없습니다", self.prompt("agent-bridge prune")["reason"])
        with patch("installer.setup", side_effect=AssertionError("Only the exact command may run")):
            for text in ("please run agent-bridge setup", "agent-bridge setup now", None):
                self.assertIsNone(self.prompt(text))
            self.assertIsNone(self.prompt("agent-bridge setup", agent_id="subagent"))
        other = self.home / "new"
        other.mkdir()
        reply = claude_hook(dict(cwd=str(other), session_id=SECOND, hook_event_name="UserPromptSubmit", prompt="agent-bridge connect"))
        self.assertIn("agent-bridge setup", reply["reason"])

    def test_setup_does_not_take_a_live_conversation(self):
        self.connect(FIRST)
        self.store().run("arm_claude", session=FIRST)
        with patch.object(installer, "find_cli", return_value=()), patch.object(installer, "present", return_value=False):
            reply = self.prompt("agent-bridge setup", SECOND)
        self.assertEqual(reply["decision"], "block")
        self.assertIn("다른 Claude 대화", reply["reason"])
        self.assertEqual(self.store().run("listener")["session"], FIRST)


if __name__ == "__main__":
    unittest.main()
