"""Offline protocol peer for the App Server receiver test."""

import json
import os
import sys
from pathlib import Path


def send(**message):
    print(json.dumps(message), flush=True)


data = {}
writer = False
for line in sys.stdin:
    msg = json.loads(line)
    if "method" not in msg:
        assert msg.get("error") and msg["id"] == "no-escalation"
        outcome = {"status": "done", "summary": "검사 완료", "evidence": "Game.cs line 1"}
        if "environment_check" in data:
            shared = data["project_environment"]
            outcome["evidence"] = " ".join(d["receipt"] for k in ("instructions", "skills") for d in shared.get(k, []))
            if data["environment_check"]["probe_mcp"]:
                send(method="item/completed", params={"threadId": "t", "turnId": "turn", "item": {
                    "type": "mcpToolCall", "server": "scene", "tool": "status", "status": "completed",
                    "arguments": {}, "result": {"content": "never-log"}}})
        if data.get("request", "").startswith("long:"):
            turn = int(data["request"].split(":")[1])
            memory = data["work"]["memory"]
            assert memory["turns"] == turn - 1
            assert memory["goal"] == "보상 중복 방지"
            assert "initial constraint" in memory["brief"]
            assert memory["next_steps"] == "test offline"
            outcome.update(summary=f"step {turn}", continuity={
                "goal": "follow-up", "brief": f"initial constraint and milestone {turn}",
                "decisions": [], "next_steps": "test offline"})
        if data.get("request", "").startswith("sum:"):
            key = data["request"].split(":")[1]
            values = json.loads(Path("work.json").read_text())[key]
            outcome.update(summary=str(sum(values)), evidence=f"codex:{key}:{os.getpid()}")
        if data.get("owner") == "gameops" and not writer:
            outcome["answer"] = '{"message":"받았습니다"}'
        send(
            method="item/completed",
            params={
                "threadId": "t",
                "turnId": "turn",
                "item": {"type": "agentMessage", "text": json.dumps(outcome)},
            },
        )
        send(method="turn/completed", params={"threadId": "t", "turn": {"status": "completed", "id": "turn"}})
        continue
    method = msg["method"]
    if method == "initialized":
        continue
    params = msg["params"]
    if os.environ.get("CODEX_RPC_LOG"):
        with open(os.environ["CODEX_RPC_LOG"], "a") as log:
            print(json.dumps([method, params]), file=log)
    if method == "initialize":
        assert "--forced-login-method" not in sys.argv
        send(id=msg["id"], result={"userAgent": "stub"})
    elif method == "account/read":
        account = "apiKey" if Path(sys.argv[0]).name == "api-codex" else os.environ.get("FAKE_ACCOUNT", "chatgpt")
        send(id=msg["id"], result={"account": {"type": account, "planType": "plus", "email": "private@example.invalid"}})
    elif method == "account/rateLimits/read":
        assert account != "apiKey"
        assert "--forced-login-method" not in sys.argv
        send(id=msg["id"], result={"rateLimits": {
            "planType": "plus", "primary": {"usedPercent": 12, "windowDurationMins": 300},
            "credits": {"hasCredits": True, "unlimited": False, "balance": "42.75"}
        }})
    elif method == "thread/start":
        assert params["modelProvider"] == "openai" and params["approvalPolicy"] == "never"
        writer = (os.environ.get("FAKE_JOB") == "implement" or
                  "Agent Bridge's implement worker." in params["developerInstructions"] or
                  "Run the requested tests." in params["developerInstructions"])
        assert params["ephemeral"] is True
        full = "Commands run without a sandbox" in params["developerInstructions"]
        assert writer or not full
        assert params["sandbox"] == ("danger-full-access" if full else "workspace-write" if writer else "read-only")
        assert ("sandbox_workspace_write.network_access" in params["config"]) != full
        send(
            id=msg["id"],
            result={
                "modelProvider": "openai",
                "model": params.get("model", "test-model"),
                "approvalPolicy": "never",
                "thread": {"id": os.environ.get("FAKE_TID", "t"), "ephemeral": params.get("ephemeral", False)},
                "cwd": os.environ.get("FAKE_ROOT", str(Path.cwd())),
                "sandbox": {"type": "dangerFullAccess"} if full else
                           {"type": "workspaceWrite" if writer else "readOnly", "networkAccess": False},
            },
        )
    elif method == "skills/list":
        assert params["cwds"] == [str(Path.cwd())]
        send(id=msg["id"], result={"data": [{"skills": [
            {"name": "check", "path": str(Path.cwd() / ".agents/skills/check/SKILL.md"), "enabled": True}]}]})
    elif method == "plugin/list":
        assert params["marketplaceKinds"] == ["local"] and params["forceRefetch"] is False
        send(id=msg["id"], result={"marketplaces": [{"plugins": [
            {"id": "enabled-plugin", "installed": True, "enabled": True, "path": "/never-log"},
            {"id": "disabled-plugin", "installed": True, "enabled": False},
            {"id": "never-log", "installed": False, "enabled": True}]}]})
    elif method == "mcpServerStatus/list":
        assert params["threadId"] == "t"
        send(id=msg["id"], result={"data": [{"name": "scene", "runtimeStatus": "connected",
                                             "tools": {"status": {"description": "never-log"}}}]})
    elif method == "model/list":
        if params["cursor"] is None:
            send(id=msg["id"], result={"data": [], "nextCursor": "next"})
        else:
            assert params["cursor"] == "next"
            send(id=msg["id"], result={"data": [
                {"model": "test-model", "supportedReasoningEfforts": [
                    {"reasoningEffort": "high"}, {"reasoningEffort": "ultra"}
                ]}
            ]})
    elif method == "turn/start":
        assert params["threadId"] == "t"
        data = json.loads(params["input"][0]["text"])
        if data.get("scope") != "project" or data.get("owner") == "gameops":
            assert "project_environment" not in data
        if data.get("request") == "check sharing":
            shared = data["project_environment"]
            assert shared["instructions"][0]["content"] == "지침 v2"
            assert shared["skills"][0]["content"] == "skill body"
            assert shared["mcp"] == ["scene/status"]
        if "work" in data:
            if data.get("scope") == "project":
                assert "continuity" in params["outputSchema"]["required"]
            else:
                assert "continuity" not in params["outputSchema"]["required"]
            assert "needs_input" in params["outputSchema"]["properties"]["status"]["enum"]
            send(method="item/started", params={"threadId": "t", "turnId": "turn",
                                                "item": {"type": "commandExecution", "command": "never-log"}})
        if "message" in data:
            assert "Agent Bridge" in data["message"] and not writer
        elif data.get("owner") == "gameops":
            assert Path(data["files"][0]).name == "input.md"
            assert ("answer" in params["outputSchema"]["required"]) == (not writer)
            if writer:
                Path(data["files"][1]).write_text('{"value":42}')
        else:
            assert data["files"] in (["Game.cs"], ["work.json"], [])
        if data.get("current_job", {}).get("permission") == "test":
            Path("test.out").write_text("tested")
        elif writer and data.get("owner") != "gameops":
            Path("Game.cs").write_text("implemented")
        if os.environ.get("FAKE_REROUTE"):
            send(method="model/rerouted", params={"threadId": "t", "turnId": "turn"})
        send(id=msg["id"], result={"turn": {"id": "turn"}})
        if data.get("request") == "hang":
            continue
        send(method="item/commandExecution/requestApproval", id="no-escalation", params={})
    else:
        raise AssertionError(method)
