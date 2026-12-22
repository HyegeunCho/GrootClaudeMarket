"""Offline protocol peer for the App Server receiver test."""

import json
import os
import sys
from pathlib import Path


def send(**message):
    print(json.dumps(message), flush=True)


for line in sys.stdin:
    msg = json.loads(line)
    if "method" not in msg:
        assert msg.get("error") and msg["id"] == "no-escalation"
        outcome = {"status": "done", "summary": "검사 완료", "evidence": "Game.cs line 1"}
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
    if os.environ.get("DESKTOP_LOG"):
        with open(os.environ["DESKTOP_LOG"], "a") as log:
            print(json.dumps([method, params]), file=log)
    if method == "initialize":
        assert "OPENAI_API_KEY" not in os.environ
        send(id=msg["id"], result={"userAgent": "stub"})
    elif method == "account/read":
        send(id=msg["id"], result={"account": {"type": os.environ.get("FAKE_ACCOUNT", "chatgpt")}})
    elif method in ("thread/start", "thread/resume"):
        assert params["modelProvider"] == "openai" and params["approvalPolicy"] == "never"
        writer = os.environ.get("FAKE_JOB") == "implement"
        if method == "thread/resume":
            assert params["threadId"] == "t" and "ephemeral" not in params and "cwd" not in params
        else:
            assert params["ephemeral"] == (
                "DESKTOP_LOG" not in os.environ or "model" in params or "FAKE_GAMEOPS" in os.environ
            )
        assert params["sandbox"] == ("workspace-write" if writer else "read-only")
        send(
            id=msg["id"],
            result={
                "modelProvider": "openai",
                "model": params.get("model", "test-model"),
                "approvalPolicy": "never",
                "thread": {"id": os.environ.get("FAKE_TID", "t"), "ephemeral": params.get("ephemeral", False)},
                "cwd": os.environ.get("FAKE_ROOT", str(Path.cwd())),
                "sandbox": {"type": "workspaceWrite" if writer else "readOnly", "networkAccess": False},
            },
        )
    elif method == "thread/name/set":
        assert params["threadId"] == "t" and params["name"].startswith("Agent Bridge")
        send(id=msg["id"], result={})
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
        if "message" in data:
            assert "Agent Bridge" in data["message"] and not writer
        elif data.get("owner") == "gameops":
            assert Path(data["files"][0]).name == "input.md"
            assert ("answer" in params["outputSchema"]["required"]) == (not writer)
            if writer:
                Path(data["files"][1]).write_text('{"value":42}')
        else:
            assert data["files"] == ["Game.cs"]
        if writer and data.get("owner") != "gameops":
            Path("Game.cs").write_text("implemented")
        if os.environ.get("FAKE_REROUTE"):
            send(method="model/rerouted", params={"threadId": "t", "turnId": "turn"})
        send(id=msg["id"], result={"turn": {"id": "turn"}})
        send(method="item/commandExecution/requestApproval", id="no-escalation", params={})
    else:
        raise AssertionError(method)
