"""Stdio client for testing the same MCP manifests used by all three hosts."""

import json
import subprocess


class Endpoint:
    def __init__(self, stack, root, env, plugin, agent):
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
                [entry["command"], *entry["args"]],
                cwd=base,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
        )
        self.rpc("initialize", {"protocolVersion": "2025-06-18"})
        self.proc.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        self.tools = {t["name"] for t in self.rpc("tools/list")["tools"]}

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
