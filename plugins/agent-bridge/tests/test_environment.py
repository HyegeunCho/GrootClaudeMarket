"""Per-project sharing and in-process/CLI diagnostics. No real accounts, commands or MCP servers."""

import contextlib
import json
import os
import subprocess
import unittest
from unittest.mock import patch

import test_subscription as base
import environment_check
import project_env
from chat import Chat
from store import AGENTS, Store, register

SKILL = ".agents/skills/check/SKILL.md"


class Settings(base.Fixture):
    def setUp(self):
        super().setUp()
        self.instruction = self.root / "AGENTS.md"
        self.instruction.write_text("지침 v1", encoding="utf8")
        (self.root / SKILL).parent.mkdir(parents=True)
        (self.root / SKILL).write_text("skill body", encoding="utf8")

    def set_policy(self, **changes):
        return self.claude.run("set_environments", agents=["claude"], changes=changes)


class Policies(Settings):
    def test_receiver_overrides_reset_and_registration_boundaries(self):
        self.assertEqual(self.codex.run("environments"), {})
        self.command("environment", "--instructions", "AGENTS.md", "--mcp-read", "scene/status")
        self.command("environment", "--agent", "claude", "--skills", SKILL, "--instructions", "off")
        saved = self.command("environment")["receivers"]
        self.assertEqual(saved["claude"], {"skills": [SKILL], "mcp_read": ["scene/status"]})
        self.assertEqual(saved["codex"], saved["antigravity"])
        self.assertEqual(saved, self.codex.run("list_agents")["environments"])
        self.assertNotIn("skill body", json.dumps(saved))
        self.command("environment", "--agent", "codex", "--reset")
        self.assertNotIn("codex", self.claude.run("environments"))
        another = self.home / "other"
        another.mkdir()
        register(another)
        with contextlib.closing(Store(another, "claude")) as other:
            self.assertEqual(other.run("environments"), {})
        self.codex.run("unregister")
        register(self.root)
        self.assertEqual(self.store("codex").run("environments"), {})

    def test_reject_unsafe_inputs_and_rollback(self):
        saved = self.set_policy(mcp_edit=["scene/update"])
        for key, value in (("instructions", ".git/AGENTS.md"), ("instructions", "../AGENTS.md"),
                           ("skills", ".agents/skills/check/other.md"), ("instructions", "missing/CLAUDE.md"),
                           ("mcp_read", "scene/*"), ("mcp_read", "scene/update"),
                           ("mcp_read", "plugin_agent-bridge_agent-bridge/send"),
                           ("mcp_read", "a/b),command(*)"), ("mcp_read", "a/b/c")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.set_policy(**{key: [value]})
        with self.assertRaises(ValueError):
            self.claude.run("set_environments", agents=["codex", "claude"], changes={"mcp_read": ["scene/update"]})
        self.assertEqual(saved, self.claude.run("environments"))
        with self.assertRaisesRegex(ValueError, "Unknown tool"):
            base.call("claude", "set_environments", {"project": str(self.root)})
        with self.assertRaises(ValueError):
            self.request(scope="files", files=[SKILL])

    def test_reject_secrets_links_nested_registrations_and_oversized_files(self):
        for data in (b"token=never-print-me", b"-----BEGIN PRIVATE KEY-----", b"\xff",
                     b"x" * (project_env.MAX_DOCUMENT + 1), b"", b"x\0"):
            self.instruction.write_bytes(data)
            with self.assertRaises(ValueError) as caught:
                self.set_policy(instructions=["AGENTS.md"])
            self.assertNotIn("never-print-me", str(caught.exception))
        self.instruction.write_text("new")
        sub = self.root / "sub"
        sub.mkdir()
        (sub / "CLAUDE.md").write_text("another")
        register(sub)
        with self.assertRaises(ValueError):
            self.set_policy(instructions=["sub/CLAUDE.md"])
        if os.name == "posix":
            (self.root / "CLAUDE.md").symlink_to(self.instruction)
            with self.assertRaises(ValueError):
                self.set_policy(instructions=["CLAUDE.md"])
            os.link(self.instruction, self.root / "linked")
            with self.assertRaises(ValueError):
                self.set_policy(instructions=["AGENTS.md"])

    def test_reject_unapproved_probes_before_any_execution(self):
        self.set_policy(mcp_edit=["scene/update"])
        for args in (["--live", "--probe-mcp", "scene/update"], ["--probe-mcp", "scene/status"],
                     ["--live", "--probe-mcp", "other/status"]):
            proc = subprocess.run(base.BRIDGE + ["doctor", "--environment", "--project", str(self.root),
                                  "--agent", "claude", *args], capture_output=True, timeout=5)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"probe", proc.stderr.lower())

    def test_mcp_result_requires_matching_native_evidence(self):
        tools = {"scene/status": {"call": "unverified"}}
        evidence = environment_check.Evidence(tools, list(tools))
        evidence.observe({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "unmatched", "content": "ok"}]}})
        evidence.observe({"method": "item/completed", "params": {"item": {
            "type": "mcpToolCall", "server": "scene", "tool": "status",
            "arguments": {"x": 1}, "result": {}, "status": "completed"}}})
        self.assertEqual(tools["scene/status"]["call"], "unverified")
        evidence.observe({"type": "result", "permission_denials": [{"tool_name": "mcp__scene__status"}]})
        self.assertEqual(tools["scene/status"]["call"], "denied")


@unittest.skipUnless(os.name == "posix", "executable Python test fixtures")
class Receivers(Settings):
    fake = base.Process.fake

    def setUp(self):
        super().setUp()
        for agent in AGENTS:
            self.fake(agent, agent)
        self.agy.run("set_defaults", model="gemini-test", effort="high")
        self.claude.run("set_defaults", model="sonnet", effort="high")
        self.command("environment", "--instructions", "AGENTS.md", "--skills", SKILL,
                     "--mcp-read", "scene/status")

    def diagnose(self, *args):
        return self.command("doctor", "--environment", "--json", *args)["receivers"]

    def test_same_payload_in_worker_and_live_check(self):
        self.instruction.write_text("지침 v2", encoding="utf8")
        static = self.diagnose()
        self.assertFalse(list(self.home.glob("*.log")))
        for row in static.values():
            self.assertEqual(row["state"], "checked", row)
            self.assertEqual(row["documents"][SKILL], "readable")
        inventory = self.diagnose("--live")
        for name, row in inventory.items():
            self.assertEqual(row["state"], "partial", row)
            item = row["mcp"]["scene/status"]
            self.assertEqual(item["inventory"], "unverified" if name == "antigravity" else "visible")
            self.assertEqual(item["call"], "not_requested")
        result = self.diagnose("--live", "--probe-mcp", "scene/status")
        for agent in AGENTS:
            row = result[agent]
            self.assertEqual(row["state"], "verified", (agent, row))
            self.assertEqual(row["mcp"]["scene/status"]["call"], "succeeded")
            self.assertEqual(row["documents"], {"AGENTS.md": "received", SKILL: "received"})
        for text in ("지침 v2", "skill body", "never-log", "private", "receipt"):
            self.assertNotIn(text, json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.codex.rows("SELECT id FROM tasks"), [])

    def test_native_inventory_and_session_evidence_are_separate(self):
        checked = self.diagnose("--native")
        for agent, report in checked.items():
            self.assertEqual(report["native"]["enabled_plugins"], ["enabled-plugin"])
            self.assertEqual(report["native"]["disabled_plugins"], ["disabled-plugin"])
            self.assertNotIn("session_plugins", report["native"])
            self.assertNotIn("never-log", str(report))
        self.assertEqual(checked["codex"]["native_skills"][SKILL], "enabled")
        self.assertEqual(checked["antigravity"]["native"]["plugin_skills"], ["check"])
        live = self.diagnose("--native", "--live", "--agent", "claude")["claude"]
        self.assertEqual(live["native"]["session_plugins"], ["enabled-plugin"])
        self.assertEqual(live["native_skills"][SKILL], "name_match")
        self.command("environment", "--reset")
        self.assertEqual(self.diagnose("--agent", "claude")["claude"]["state"], "disabled")
        self.assertEqual(self.diagnose("--native", "--live", "--agent", "claude")["claude"]["state"], "responded")

    def test_all_workers_share_at_launch_with_exact_permission(self):
        self.command("environment", "--mcp-edit", "scene/update")
        self.instruction.write_text("지침 v2", encoding="utf8")
        for store, kind, access in ((self.codex, "analysis", "read"), (self.claude, "analysis", "read"),
                                    (self.agy, "qa", "test"), (self.claude, "implement", "edit"),
                                    (self.agy, "implement", "edit")):
            task = self.request(to=store.agent, request="check sharing", kind=kind, permission=access, files=[])
            base.cli.dispatch_cli(store)
            data = self.codex.run("get_context", task_id=task["id"])
            self.assertEqual(data["state"], "done", (store.agent, access, data["jobs"]))
            self.assertNotIn("project_environment", data)
            self.assertNotIn("skill body", json.dumps(data))
            self.assertNotIn("never-log", json.dumps(data))
            if store.agent == "claude":
                pair = "scene/update" if access == "edit" else "scene/status"
                self.assertEqual(data["jobs"][0]["observed"]["mcp"][pair]["call"], "succeeded")

    def test_drift_blocks_project_but_does_not_affect_files_or_gameops(self):
        self.instruction.unlink()
        self.assertEqual(self.diagnose("--agent", "claude")["claude"]["state"], "blocked")
        task = self.request()
        base.cli.dispatch_cli(self.claude)
        self.assertFalse(list(self.home.glob("*.log")))
        self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "blocked")
        for agent in AGENTS:
            task = self.request(scope="files", to=agent)
            base.cli.dispatch_cli(self.store(agent))
            self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "done")
        task = base.call("gameops", "request_task", {
            "project": str(self.root), "to": "antigravity", "kind": "analysis", "project_ref": "discover",
            "files": [], "request": "discover", "client_id": "8" * 32})
        base.cli.dispatch_cli(self.agy)
        self.assertEqual(self.codex.run("get_status", task_id=task["id"])["state"], "done")

    def test_chat_progress_survives_mcp_observation(self):
        self.instruction.write_text("지침 v2", encoding="utf8")
        with contextlib.closing(Chat()) as chat:
            def send(method, **params):
                return base.call("codex", method, dict(project=str(self.root), **params), chat=chat)

            task = send("request_task", to="claude", kind="analysis", request="check sharing")
            data = send("wait_for_result", task_id=task["id"], seconds=6)
            self.assertEqual(data["state"], "done", data)
            self.assertEqual(data["jobs"][0]["observed"]["mcp"]["scene/status"]["call"], "succeeded")
            events = send("get_events", group_id=task["group_id"])["events"]
            self.assertIn("tool_started", [item["event"] for item in events])
            for private in ("never-log", "skill body", "지침 v2"):
                self.assertNotIn(private, json.dumps([data, events], ensure_ascii=False))

    def test_missing_receipts_failure_and_auth_distinguished(self):
        for scenario, state in (("no-receipt", "partial"), ("tool-error", "partial"), ("offline", "blocked")):
            self.fake("claude", scenario)
            report = self.diagnose("--live", "--agent", "claude", "--probe-mcp", "scene/status")["claude"]
            self.assertEqual(report["state"], state, (scenario, report))
            if scenario == "tool-error":
                self.assertEqual(report["mcp"]["scene/status"]["call"], "failed")
            if scenario == "no-receipt":
                self.assertEqual(report["documents"][SKILL], "unverified")
        with patch.object(base.cli, "executable", side_effect=ValueError("never-log")):
            result = environment_check.inspect("claude", self.root, {"skills": [SKILL]}, {}, True, [])
            self.assertEqual(result["state"], "blocked")
            self.assertNotIn("never-log", str(result))
