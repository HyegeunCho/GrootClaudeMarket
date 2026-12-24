"""End-to-end, with host wakeups and responses simulated at the process boundary."""

import contextlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


def invoke(cwd, env, *args):
    return subprocess.check_output(args, cwd=cwd, env=env, text=True, timeout=15)


class Endpoint:
    def __init__(self, stack, root, env, plugin, agent, *, legacy=False):
        self.root = root
        config = {
            "claude": ".claude-plugin/plugin.json",
            "codex": "codex.mcp.json",
            "antigravity": "mcp_config.json",
        }[agent]
        raw = (plugin / config).read_text().replace("${CLAUDE_PLUGIN_ROOT}", str(plugin))
        raw = raw.replace("${PLUGIN_ROOT}", str(plugin))
        entry = json.loads(raw)["mcpServers"]["agent-bridge"]
        base = plugin / entry["cwd"] if entry.get("cwd") else root
        self.proc = stack.enter_context(
            subprocess.Popen(
                [entry["command"], *entry["args"], *(["--legacy"] if legacy else [])],
                cwd=base,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
        )
        self.rpc("initialize", {"protocolVersion": "2025-06-18"})
        self.proc.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        self.rpc("tools/list")

    def rpc(self, method, params=None):
        req = {"jsonrpc": "2.0", "method": method, "params": params or {}, "id": 1}
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())["result"]

    def call(self, tool, **params):
        result = self.rpc("tools/call", {"name": tool, "arguments": {**params, "project": str(self.root)}})
        if result["isError"]:
            raise AssertionError(result)
        return json.loads(result["content"][0]["text"])


@unittest.skipIf(os.name == "nt", "Uses a POSIX agentapi fixture")
class PluginDelivery(unittest.TestCase):
    def test_three_desktops_from_local_market(self):
        with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
            tmp = Path(work).resolve()
            root = tmp / "My Game"
            root.mkdir()
            (root / "Game.cs").write_text("v1")
            env = dict(
                os.environ,
                AGENT_BRIDGE_HOME=str(tmp / "private"),
                PATH=str(tmp) + os.pathsep + os.environ["PATH"],
                FAKE_ACCOUNT="chatgpt",
            )
            cli = [sys.executable, "-I", "-B", str(Path(__file__).resolve().parents[1] / "scripts/bridge.py")]
            plugin = Path(
                json.loads(invoke(root, env, *cli, "local-market", str(tmp / "local market")))["plugin"]
            )
            invoke(root, env, *cli, "init", "--auto")
            codex = Endpoint(stack, root, env, plugin, "codex", legacy=True)
            claude = Endpoint(stack, root, env, plugin, "claude", legacy=True)
            agy = Endpoint(stack, root, env, plugin, "antigravity", legacy=True)
            # The real Sidecar binary is only available inside the desktop app.
            (tmp / "agentapi").write_text(
                "#!/usr/bin/env python3\nimport sys, os, pathlib\n"
                'assert sys.argv[1] == "new-conversation"\n'
                'pathlib.Path(os.environ["AGENT_BRIDGE_HOME"],"wake").write_text(sys.argv[2])\n'
            )
            (tmp / "agentapi").chmod(0o700)
            fake = tmp / "codex"
            fake.write_text(
                "#!/usr/bin/env python3\n" + Path(__file__).with_name("fake_codex.py").read_text()
            )
            fake.chmod(0o700)
            manifest = json.loads((plugin / ".claude-plugin/plugin.json").read_text())
            monitor = manifest["experimental"]["monitors"][0]["command"].replace(
                "${CLAUDE_PLUGIN_ROOT}", str(plugin)
            )
            sidecar = plugin / "sidecars/inbox"
            settings = json.loads((sidecar / "sidecar.json").read_text())
            args = [s.replace("${project}", root.as_uri()) for s in settings["args"]]

            def receive(endpoint):
                if endpoint is claude:
                    prompt = invoke(root, env, *shlex.split(monitor), "--once")
                else:
                    invoke(sidecar, env, settings["command"], *args, "--once")
                    prompt = (tmp / "private/wake").read_text()
                fields = json.loads(re.search(r"\{.*\}", prompt).group(0))
                self.assertEqual(fields["project"], str(root))
                return endpoint.call("claim_task", **fields)

            task = agy.call(
                "request_task",
                kind="implement",
                to="claude",
                request="guard",
                files=["Game.cs"],
                reviewers=["codex"],
                qa=["antigravity"],
                max_revisions=1,
            )
            for rev in (1, 2):
                job = receive(claude)
                self.assertEqual(job["context"]["revision"], rev)
                (root / "Game.cs").write_text("fix " + str(rev))
                claude.call(
                    "submit_result", job_id=job["job_id"], token=job["token"], status="done", summary="fixed"
                )
                if rev == 1:
                    self.assertEqual(codex.call("check_inbox")["jobs"][0]["kind"], "review")
                    self.assertTrue(codex.call("codex_receiver", action="start")["running"])
                qa = receive(agy)
                self.assertEqual(qa["kind"], "qa")
                agy.call(
                    "submit_result",
                    job_id=qa["job_id"],
                    token=qa["token"],
                    status="changes_requested" if rev == 1 else "done",
                    summary="QA",
                    evidence="double click",
                )
                deadline = time.monotonic() + 10
                while codex.call("check_inbox")["jobs"]:
                    self.assertLess(time.monotonic(), deadline, "Codex receiver did not finish review")
                    time.sleep(0.1)
            codex.call("codex_receiver", action="stop")
            report = receive(agy)
            self.assertEqual(report["kind"], "report")
            self.assertEqual(report["context"]["id"], task["id"])
            self.assertEqual(report["context"]["state"], "done")
            agy.call(
                "submit_result", job_id=report["job_id"], token=report["token"], status="done", summary="seen"
            )
            for endpoint in (codex, claude, agy):
                self.assertEqual(endpoint.call("check_inbox")["jobs"], [])
