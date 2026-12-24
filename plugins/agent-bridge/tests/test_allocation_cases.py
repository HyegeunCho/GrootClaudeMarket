"""Exercise published MCP entry points with real processes and offline provider fixtures."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from test_delivery import Endpoint
from test_subscription import BRIDGE, Fixture
import subscription
from store import AGENTS, register


@unittest.skipIf(os.name == "nt", "POSIX executable fixtures")
class OfflineCatalog(Fixture):
    def setUp(self):
        super().setUp()
        register(self.root, automatic=False)
        self.work = self.root / "work.json"
        self.work.write_text(json.dumps({"A": [2, 3, 6], "B": [13, 9], "C": [11, 11, 11]}))
        for name in AGENTS:
            binary = self.home / name
            fixture = "fake_codex.py" if name == "codex" else "fake_subscription.py"
            binary.write_text("#!" + sys.executable + "\n" + Path(__file__).with_name(fixture).read_text())
            binary.chmod(0o700)
            subscription.config_path(name).write_text(json.dumps({"command": str(binary)}))
        package = subprocess.check_output(BRIDGE + ["local-market", str(self.home / "catalog")], timeout=10)
        self.plugin = Path(json.loads(package)["plugin"])
        self.assertFalse((self.plugin / "hooks.json").exists())
        self.assertFalse((self.plugin / "sidecars").exists())
        self.assertFalse((self.plugin / "scripts/desktop.py").exists())

    def endpoint(self, sender):
        return Endpoint(self.stack, self.root, os.environ.copy(), self.plugin, sender)


class AllocationCases(OfflineCatalog):
    def allocate(self, sender, *targets):
        client = self.endpoint(sender)
        self.assertTrue({"request_group", "wait_for_group", "get_group_results"} <= client.tools)
        self.assertFalse({"check_inbox", "claim_task", "renew_task", "submit_result",
                          "request_revision", "codex_receiver"} & client.tools)
        info = client.call("list_agents")
        self.assertTrue(info["groups"])
        self.assertEqual(info["chat_execution"], "cli")
        self.assertFalse(info["automatic"])
        profiles = {"antigravity": ("gemini-test", "high"), "claude": ("opus", "medium"),
                    "codex": ("test-model", "high")}
        tasks = [dict(label=k, to=a, request="sum:" + k, files=["work.json"], kind="analysis",
                      model=profiles[a][0], effort=profiles[a][1]) for k, a in zip("ABC", targets)]
        group = client.call("request_group", tasks=tasks)
        self.assertEqual(group["execution"], "cli")
        # Simulate the originating chat doing C locally only for cases 1 through 3.
        values = {"C": sum(json.loads(self.work.read_text())["C"])} if len(tasks) == 2 else {}
        gid = group["group_id"]
        reply = client.call("wait_for_group", group_id=gid, seconds=10)
        self.assertEqual(reply["state"], "done", reply)
        collected = client.call("get_group_results", group_id=gid)
        self.assertEqual([t["label"] for t in collected["tasks"]], [t["label"] for t in tasks])
        self.assertEqual(len(self.codex.rows("SELECT task FROM chat_tasks WHERE group_id=?", gid)), len(tasks))
        workers = set()
        for expected, task in zip(tasks, collected["tasks"]):
            self.assertEqual(task["owner"], sender)
            self.assertEqual(len(task["jobs"]), 1)
            job = task["jobs"][0]
            self.assertEqual((job["agent"], job["mode"], job["model"], job["effort"]),
                             (expected["to"], "cli", expected["model"], expected["effort"]))
            agent, key, pid = job["result"]["evidence"].split(":")
            self.assertEqual((agent, key), (expected["to"], expected["label"]))
            self.assertNotIn(int(pid), (os.getpid(), client.proc.pid))
            workers.add(pid)
            values[key] = int(job["result"]["summary"])
        self.assertEqual(len(workers), len(tasks))
        self.assertEqual(values, {"A": 11, "B": 22, "C": 33})
        self.assertEqual(sum(values.values()), 66)

    def test_01_claude_assigns_gemini_and_codex_with_local_c(self):
        self.allocate("claude", "antigravity", "codex")

    def test_02_codex_assigns_gemini_and_claude_with_local_c(self):
        self.allocate("codex", "antigravity", "claude")

    def test_03_antigravity_assigns_claude_and_codex_with_local_c(self):
        self.allocate("antigravity", "claude", "codex")

    def test_04_each_host_explicitly_assigns_all_three_including_itself(self):
        for host in AGENTS:
            with self.subTest(host=host):
                self.allocate(host, "antigravity", "claude", "codex")
