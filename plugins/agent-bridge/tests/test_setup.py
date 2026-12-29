"""One-step setup, diagnosis and reconnection with disposable homes and offline app commands."""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))

import installer
from store import Store, register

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


class Setup(Home):
    def test_package_lists_every_runtime_file(self):
        scripts = {"scripts/" + p.name for p in (PLUGIN / "scripts").glob("*.py")}
        self.assertEqual(scripts, {name for name in installer.FILES if name.startswith("scripts/")})
        self.assertNotRegex(installer.MARKET, r"\d")

    def test_setup_archives_only_the_generated_single_project_listener(self):
        key = installer.db_path(self.root).parent.name
        path = self.home / ".gemini/config/sidecars" / ("agent-bridge-" + key[:16]) / "sidecar.json"
        path.parent.mkdir(parents=True)
        manifest = {
            "command": "python3",
            "display_name": f"Agent Bridge · {self.root.name} · {key[:8]}",
            "args": ["-I", "-B", str(self.agy / "scripts/bridge.py"), "watch",
                     "antigravity", "--sidecar", "--project", self.root.as_uri()],
            "agent_permissions": {"workspace_uris": [self.root.as_uri()]},
        }
        path.write_text(json.dumps(dict(manifest, command="custom")))
        self.assertTrue(self.setup(only=["antigravity"])[0]["ok"])
        self.assertTrue(path.exists())
        original = json.dumps(manifest)
        path.write_text(original)
        self.assertTrue(self.setup(only=["antigravity"])[0]["ok"])
        self.assertFalse(path.exists())
        self.assertEqual(path.with_name("sidecar.json.disabled").read_text(), original)
        self.assertEqual(self.setup(only=["antigravity"])[1]["antigravity"]["state"], "kept")

    def test_upgrade_removes_only_plugin_receiver_files_after_backup(self):
        plugin = self.old_catalog("agent-bridge-local", "2.2.0") / "plugins/agent-bridge"
        self.agy.parent.mkdir(parents=True)
        plugin.rename(self.agy)
        for name in installer.RETIRED:
            path = self.agy / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("legacy")
        custom = self.agy / "sidecars/custom.json"
        custom.write_text("custom")
        result, steps = self.setup(only=["antigravity"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(steps["antigravity"]["state"], "done")
        backup, = (self.home / ".agent-bridge/backup").glob("antigravity-2.2.0-*")
        for name in installer.RETIRED:
            self.assertEqual((backup / name).read_text(), "legacy")
            self.assertFalse((self.agy / name).exists())
        self.assertEqual(custom.read_text(), "custom")
        manifest = json.loads((self.agy / ".claude-plugin/plugin.json").read_text())
        self.assertFalse({"hooks", "experimental"} & manifest.keys())

    def test_first_setup_installs_registers_and_second_changes_nothing(self):
        result, steps = self.setup()
        self.assertTrue(result["ok"], result)
        self.assertEqual({s["state"] for s in steps.values()}, {"done"})
        self.assertEqual(result["restart"], ["codex", "claude", "antigravity"])
        for app in installer.AGENTS:
            self.assertTrue(installer.installation(app)["ready"], app)
        info = self.store().run("list_agents")
        self.assertTrue(info["allow_write"])
        self.assertNotIn("desktop", info)
        self.assertEqual(info["chat_execution"], "cli")
        self.assertFalse((self.home / ".gemini/config/sidecars").exists())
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
        self.assertEqual({steps[s]["state"] for s in ("codex", "antigravity", "project")}, {"done"})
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
        self.assertFalse(info["allow_write"])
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
            package = npm / "node_modules/@anthropic-ai/claude-code-win32-x64/claude.exe"
            package.parent.mkdir()
            package.touch()
            self.assertEqual(installer.windows_cli("claude"), (str(package),))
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
        self.assertEqual(report["projects"][0]["agents"]["claude"]["mode"], "cli")
        missing = json.loads(run("doctor", "--json", "--project", str(self.home / "missing")))
        self.assertFalse(missing["projects"][0]["registered"])
        with patch.dict(os.environ, FAKE_FAIL="claude marketplace"):
            run("setup", "--only", "claude", "--clis", clis, code=1)
        self.assertEqual(json.loads(run("prune", "--json", "--clis", clis))["steps"], [])
