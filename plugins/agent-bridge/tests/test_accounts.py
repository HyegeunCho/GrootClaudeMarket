"""Account reporting must work independently from task execution, even with partial provider data."""

import json
import datetime
import os
import sys
import unittest
import uuid
from unittest.mock import patch

import test_subscription as fixture
import accounts
import subscription as cli
import usage_panel
from desktop import claude_hook
from protocol import call


@unittest.skipUnless(os.name == "posix", "executable Python test fixtures")
class Accounts(fixture.Fixture):
    fake = fixture.Process.fake

    def setUp(self):
        super().setUp()
        self.fake("codex", "codex")
        self.fake("antigravity", "agy")
        self.fake("claude", "claude")
        self.codex.run("set_mode", mode="cli", model="test-model", effort="high")
        self.stack.enter_context(patch.object(cli, "agy_settings", return_value={}))
        self.stack.enter_context(patch.dict(os.environ, HOME=str(self.home)))
        for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
            os.environ.pop(key, None)

    def configure(self, **fields):
        cli.config_path("claude").write_text(json.dumps({"command": str(self.home / "claude"), **fields}))

    def test_status_cli_mcp_and_hook_do_not_start_turns_or_return_personal_data(self):
        self.fake("claude", "claude-example-api")
        self.configure(also_check=[str(self.home / "claude-example-api")])
        cli_status = self.command("status", "--json")
        mcp_status = call("codex", "account_status", {"project": str(self.root)})
        self.assertEqual(cli_status["accounts"], mcp_status["accounts"])
        self.assertEqual(cli_status["tasks"], [])
        rows = {item["command"]: item for item in cli_status["accounts"]}
        self.assertEqual(rows["claude"]["auth"], "subscription")
        self.assertEqual(rows["claude"]["roles"], ["cli"])
        self.assertEqual(rows["claude"]["usage_source"], "/usage")
        self.assertEqual([w["remaining_percent"] for w in rows["claude"]["limits"]], [48, 83])
        self.assertIs(rows["claude"]["credit_overage"], False)
        self.assertIsNone(rows["claude"]["credits"])
        self.assertEqual(rows["agy"]["credits"], 0)
        self.assertEqual(rows["agy"]["credits_source"], "/credits")
        self.assertIsNone(rows["agy"]["auto_recharge"])
        self.assertEqual(rows["claude-example-api"]["roles"], ["alternate"])
        self.assertEqual(rows["claude-example-api"]["auth"], "api")
        self.assertIsNone(rows["claude"]["auto_recharge"])
        self.assertEqual(rows["codex"]["credits"], 42.75)
        self.assertEqual(rows["codex"]["limits"][0]["remaining_percent"], 88)
        self.assertEqual([w["remaining_percent"] for w in rows["agy"]["limits"]], [80, 80])
        self.assertIs(rows["agy"]["credit_overage"], False)
        hook = claude_hook(
            {
                "session_id": str(uuid.uuid4()),
                "cwd": str(self.root),
                "prompt": "agent-bridge status",
                "hook_event_name": "UserPromptSubmit",
            }
        )
        self.assertEqual(hook["decision"], "block")
        self.assertIn("데스크톱 계정 확인 불가", hook["reason"])
        self.assertIn("잔액 42.75 credits", hook["reason"])
        self.assertIn("잔액 0.00 credits", hook["reason"])
        self.assertIn("주간 잔여 83.00%", hook["reason"])
        for sensitive in ("private@", "secret-id", "Signed in as fake", "upgrade_uri", "Ignoring all other"):
            self.assertNotIn(sensitive, json.dumps([cli_status, mcp_status, hook]))
        for log in self.home.glob("*.log"):
            for line in log.read_text().splitlines():
                if "--print" in json.loads(line):
                    self.assertEqual(log.stem, "agy")
                    self.assertEqual(json.loads(line)[-1], "/credits")
            self.assertNotIn("--input-format", log.read_text())
        with self.assertRaises(ValueError):
            call("codex", "account_status", {"command": "echo"})
        with self.assertRaises(ValueError):
            call("gameops", "account_status", {"project": str(self.root)})

    def test_model_route_is_distinct_from_activity_and_duplicate_check_is_skipped(self):
        log = self.fake("claude", "claude-example-api")
        path = str(self.home / "claude-example-api")
        self.configure(models={"opus": {"command": path}}, also_check=[path])
        self.claude.run("set_mode", mode="cli", model="sonnet", effort="medium")
        self.request(model="opus")
        cli.dispatch_cli(self.claude)
        report = accounts.status(self.root)
        self.assertEqual(report["receivers"]["claude"]["model"], "sonnet")
        self.assertEqual(report["activity"]["claude"]["auth"], "api")
        self.assertEqual(report["activity"]["claude"]["command"], "claude-example-api")
        self.assertEqual(len(log.read_text().splitlines()), 3)
        self.assertIn("모델별 CLI claude-example-api · opus", accounts.text(report))
        self.assertEqual(len(report["accounts"]), 4)

    def test_billing_helper_accepts_zero_and_true_discarding_unrelated_fields(self):
        helper = self.home / "billing"
        payload = {
            "auto_recharge": True,
            "credit_overage": False,
            "balance": 0,
            "unit": "USD",
            "rate_limits": {"five_hour": {"used_percentage": 100, "resets_at": "2030-01-01T00:00:00Z"}},
            "token": "secret",
            "email": "secret",
            "auth": "api",
        }
        helper.write_text(
            "#!"
            + sys.executable
            + "\nimport os\nassert 'ANTHROPIC_API_KEY' not in os.environ\nprint("
            + repr(json.dumps(payload))
            + ")\n"
        )
        helper.chmod(0o700)
        self.configure(status_command=str(helper))
        with patch.dict(os.environ, ANTHROPIC_API_KEY="private-key"):
            out = accounts.status()
        row = next(a for a in out["accounts"] if a["agent"] == "claude")
        self.assertTrue(row["supplemented"])
        self.assertEqual(
            row["limits"], [{"window": "five_hour", "remaining_percent": 0, "resets_at": 1893456000}]
        )
        self.assertIn("잔액 0.00 USD · 초과 사용 꺼짐 · 자동충전 켜짐", accounts.text(out))
        self.assertNotIn("secret", json.dumps(out))
        self.assertNotIn("private-key", json.dumps(out))
        helper.write_text("#!" + sys.executable + "\nprint('secret diagnostic')\n")
        report = accounts.status()
        self.assertIn("추가 결제 정보 조회 실패", accounts.text(report))
        self.assertNotIn("secret", json.dumps(report))

    def test_invalid_extra_command_does_not_prevent_other_results_or_run_project_binary(self):
        self.fake("claude", "offline")
        self.configure(also_check=[str(self.home / "offline"), "missing-binary-for-test", str(self.file)])
        self.file.write_text("#!/bin/sh\ntouch " + str(self.home / "bad") + "\n")
        self.file.chmod(0o700)
        report = accounts.status(self.root)
        self.assertFalse((self.home / "bad").exists())
        self.assertEqual(len([row for row in report["accounts"] if row["warnings"]]), 3)
        self.assertIn("잔액 42.75 credits", accounts.text(report))
        self.assertIn("자동충전 확인 불가", accounts.text(report))

    def test_api_does_not_require_subscription_limits_or_oauth_models(self):
        self.fake("codex", "api-codex")
        log = self.fake("antigravity", "apikey")
        self.agy.run("set_mode", mode="cli", model="gemini-api-special", effort="high")
        report = accounts.status(self.root)
        for row in report["accounts"]:
            if row["agent"] in ("antigravity", "codex"):
                self.assertEqual(row["auth"], "api")
                self.assertFalse(row["warnings"])
                self.assertEqual(row["limits"], [])
        for store in (self.codex, self.agy):
            task = self.request(to=store.agent)
            cli.dispatch_cli(store)
            self.assertEqual(store.run("get_status", task_id=task["id"])["state"], "done")
            self.assertEqual(store.run("account_activity")[store.agent]["auth"], "api")
        self.assertNotIn('"usage"', log.read_text())
        self.assertNotIn('"models"', log.read_text())

    def test_ambiguous_settings_and_non_boolean_payment_flags_are_unknown(self):
        with patch.object(cli, "agy_settings", return_value=None):
            result = accounts.probe("antigravity", str(self.home / "agy"))
            self.assertIsNone(result["credit_overage"])
        accounts.supplement(result, {"balance": -1, "auto_recharge": "false", "remaining_percent": 101})
        self.assertIsNone(result["auto_recharge"])
        self.assertIsNone(result["credits"])
        self.assertEqual(len(result["limits"]), 2)
        with (
            patch.object(cli, "run", return_value="Not signed in (Google OAuth)"),
            self.assertRaises(ValueError),
        ):
            cli.agy_auth("agy", self.home)
        with patch.object(cli, "agy_settings", return_value={"modelProvider": "gemini"}):
            self.assertEqual(cli.agy_auth("unused", self.home)["auth"], "api")

    def test_gateway_settings_and_optional_billing_for_query_only_command(self):
        directory = self.home / "gateway"
        directory.mkdir()
        (directory / "settings.json").write_text(
            json.dumps({"env": {"ANTHROPIC_BASE_URL": "private", "ANTHROPIC_AUTH_TOKEN": "hidden"}})
        )
        response = {
            "loggedIn": True,
            "authMethod": "oauth_token",
            "apiProvider": "firstParty",
            "configDirectory": str(directory),
        }
        with patch.object(cli, "run", return_value=json.dumps(response)):
            self.assertEqual(cli.claude_auth("wrapper", self.home), {"auth": "api", "provider": "gateway"})
        self.fake("claude", "claude-example-api")
        helper = self.home / "check-balance"
        helper.write_text("#!" + sys.executable + '\nprint(\'{"balance":23,"auto_recharge":false}\')\n')
        helper.chmod(0o700)
        self.configure(
            also_check=[{"command": str(self.home / "claude-example-api"), "status_command": str(helper)}]
        )
        result = {r["command"]: r for r in accounts.status()["accounts"]}
        self.assertIsNone(result["claude"]["credits"])
        self.assertEqual(result["claude-example-api"]["credits"], 23)
        self.assertIs(result["claude-example-api"]["auto_recharge"], False)
        self.assertEqual(cli.executable("claude", "opus"), str(self.home / "claude"))

    def test_named_codex_buckets_take_precedence_and_clamp_remaining(self):
        result = {"limits": [], "unit": "credits"}
        accounts.codex_usage(
            result,
            {
                "rateLimits": None,
                "rateLimitsByLimitId": {
                    "codex": {
                        "primary": {"usedPercent": 107, "windowDurationMins": 300},
                        "credits": {"balance": "0"},
                    },
                    "separate": {"secondary": {"usedPercent": 25, "windowDurationMins": 10080}},
                },
            },
        )
        self.assertEqual(result["credits"], 0)
        self.assertEqual([w["remaining_percent"] for w in result["limits"]], [0, 75])

    def test_trust_and_wrong_menu_do_not_receive_enter(self):
        for name in ("untrusted", "other-menu"):
            self.fake("claude", name)
            result, warning = usage_panel.claude(
                str(self.home / name), self.root, cli.environment("claude"), timeout=1.4
            )
            self.assertEqual(result, {})
            self.assertTrue(warning)
            self.assertFalse((self.home / (name + ".unexpected-input")).exists())

    def test_disabled_slash_commands_unsupported_version_and_invalid_result(self):
        with (
            patch.object(cli, "agy_settings", return_value={"disableSlashCommands": True}),
            patch.object(cli, "run") as run,
        ):
            with self.assertRaises(ValueError):
                accounts.agy_credits("agy", self.home)
            run.assert_not_called()
        for name in ("older", "turn"):
            log = self.fake("antigravity", name)
            row = accounts.probe("antigravity", str(self.home / name), panel_dir=self.root)
            self.assertIsNone(row["credits"])
            self.assertEqual(len(row["limits"]), 2)
            self.assertTrue(row["warnings"])
            if name == "older":
                self.assertNotIn("/credits", log.read_text())

    def test_cost_or_usage_shares_are_not_balances_or_quota(self):
        report = usage_panel.metrics(
            "Session\nEstimated cost: $1.99\n88% Start fresh\nAuto-reload settings\nUsage credits"
        )
        self.assertEqual(report, {"rate_limits": {}})
        report = usage_panel.metrics(
            "Current session\n0% used\nCurrent week (Sonnet only)\n█ 15% remaining\nUsage credits are on\nAuto-reload: disabled\nAvailable balance: $8.21"
        )
        self.assertEqual(report["rate_limits"]["five_hour"]["used_percentage"], 0)
        self.assertEqual(report["rate_limits"]["sonnet seven_day"]["used_percentage"], 85)
        self.assertTrue(report["credit_overage"])
        self.assertFalse(report["auto_recharge"])
        self.assertEqual(report["balance"], 8.21)

    def test_reset_time_and_gateway_limits_are_distinct_from_credit_balance(self):
        now = datetime.datetime(2026, 12, 30, 13, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            usage_panel.reset_time("2am (Asia/Seoul)", now.timestamp()), now.timestamp() + 4 * 3600
        )
        self.assertEqual(
            usage_panel.reset_time("Jan 1 at 10pm (Asia/Seoul)", now.timestamp()), now.timestamp() + 48 * 3600
        )
        self.assertIsNone(usage_panel.reset_time("Jan 30 at 10pm (Asia/Seoul)", now.timestamp()))
        self.assertIsNone(usage_panel.reset_time("11pm (Invalid/Zone)", now.timestamp()))
        data = usage_panel.metrics("$125.00 / $500.00 spent this month")
        self.assertEqual(data, {"rate_limits": {"spend_limit": {"used_percentage": 25}}})
