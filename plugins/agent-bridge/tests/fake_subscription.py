"""Offline Claude and Antigravity CLI peers. Derive scenarios from the chosen executable."""

import json
import os
import sys
from pathlib import Path


def send(**message):
    print(json.dumps(message), flush=True)


binary = Path(sys.argv[0])
args = sys.argv[1:]
with binary.with_suffix(".log").open("a", encoding="utf8") as log:
    print(json.dumps(args), file=log)
if binary.name == "custom claude":
    assert os.environ.get("ANTHROPIC_API_KEY") == "test"
    assert os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") == "test"
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in os.environ
    assert "OPENAI_API_KEY" not in os.environ and "GOOGLE_API_KEY" not in os.environ
if "plugin" in args:
    assert args[-3:] == ["plugin", "list", "--json"]
    print(json.dumps([{"name": "enabled-plugin", "enabled": True, "skills": ["check"], "path": "/never-log"},
                      {"name": "disabled-plugin", "enabled": False, "skills": ["never-log"]}]))
elif "auth" in args:
    assert args[args.index("--setting-sources") + 1] == "user"
    if "--settings" in args:
        assert "forceLoginMethod" not in json.loads(args[args.index("--settings") + 1])
    send(
        loggedIn="offline" not in binary.name,
        email="private@example.invalid",
        orgId="secret-id",
        authMethod="api_key" if "example-api" in binary.name else "claude.ai",
        subscriptionType="pro",
        apiProvider="firstParty",
    )
elif "--safe-mode" in args and "--print" not in args:
    # Interactive /usage requires a real, private terminal and a confirmed built-in menu entry.
    import time
    import tty

    assert sys.stdin.isatty() and sys.stdout.isatty()
    assert args[args.index("--tools") + 1] == "" and "--strict-mcp-config" in args
    tty.setraw(0)
    if "untrusted" in binary.name:
        print("Trust this repository?\r\n❯ No, exit\r\nYes, I trust this repository", flush=True)
    else:
        print("Claude Code v2.1.358\r\nSafe mode: all customizations are off\r\n❯ ", flush=True)
        assert os.read(0, 32) == b"/usage"
        if "other-menu" in binary.name:
            print("\r\n❯ /usage-credits Configure usage credits", flush=True)
        else:
            print("\r\n❯ /usage Show session cost, plan usage, and activity stats", flush=True)
            assert os.read(0, 32) == b"\r"
            print(
                "\r\nCurrent session · 2x\r\n████    52% used\r\nResets 5:30pm (Asia/Seoul)\r\n"
                "Current week (all models)\r\n██ 16% used\r\nRefreshing usage…",
                end="",
                flush=True,
            )
            time.sleep(0.35)
            print(
                "\r\x1b[1A\x1b[5G7\r\x1b[1B\x1b[KResets Dec 30 at 11pm (Asia/Seoul)\r\n"
                "Session\r\nEstimated cost: $0.0000\r\nUsage credits are off · /usage-credits to turn them on\r\n"
                "private@example.invalid",
                flush=True,
            )
    if os.read(0, 32):
        binary.with_suffix(".unexpected-input").touch()
elif "--version" in args:
    print("1.5.1" if "older" in binary.name else "1.6.4")
elif "/credits" in args:
    assert args == [
        "--no-server",
        "--settings",
        '{"disableSlashCommands":false}',
        "--output-format",
        "json",
        "--print",
        "/credits",
    ]
    send(
        status="SUCCESS",
        num_turns=1 if "turn" in binary.name else 0,
        usage={"total_tokens": 0},
        command={"name": "credits", "data": {"remaining_credits": 0, "upgrade_uri": "private"}},
        response="Ignoring all other data is required",
    )
elif "login" in args:
    print("Using API Key" if "apikey" in binary.name else "Signed in as fake (Google OAuth)")
elif "usage" in args:
    send(
        status="SUCCESS",
        command={
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"window": window, "remaining_fraction": 0 if "empty" in binary.name else 0.8}
                            for window in ("weekly", "5h")
                        ],
                    }
                ]
            },
        },
    )
elif "models" in args:
    print("gemini-test-high\tGemini Test (High)")
else:
    model = args[args.index("--model") + 1]
    effort = args[args.index("--effort") + 1]
    settings = json.loads(args[args.index("--settings") + 1])
    body = sys.stdin.read()
    is_claude = "--print" in args
    if is_claude:
        assert "--bare" not in args and "forceLoginMethod" not in settings
    else:
        assert "--no-server" in args and "useG1Credits" not in settings
        assert "modelProvider" not in settings and not settings["allowNonWorkspaceAccess"]
        assert "write_file(*)" not in settings["permissions"]["allow"]
        body = json.loads(body)["message"]["content"]
    context = json.loads(body.split("\n", 1)[1])
    shared = context.get("project_environment", {})
    pairs = shared.get("mcp", [])
    if context.get("scope") != "project" or context.get("owner") == "gameops":
        assert "project_environment" not in context
    assert "token" not in context and "token" not in context["current_job"]
    kind = context["current_job"]["kind"]
    if "work" in context:
        assert args[args.index("--output-format") + 1] == "stream-json"
        assert "needs_input" in json.loads(args[args.index("--json-schema") + 1])["properties"]["status"]["enum"]
        if is_claude:
            assert "--verbose" in args
            send(type="system", subtype="init", session_id="never-log")
            send(type="assistant", message={"content": [
                {"type": "thinking", "thinking": "never-log"},
                {"type": "tool_use", "name": "Read", "input": {"file_path": "Game.cs", "secret": "never-log"}}]})
        else:
            send(event="init", init={"model": model, "permission_mode": settings["toolPermission"]})
            # The shape printed by agy 1.6.4. Updates of one step can repeat.
            step = {"conversation_id": "never-log", "step_index": 3, "step_type": "tool", "tool_name": "read_file",
                    "tool_info": {"name": "read_file", "parameters": {"Path": str(Path("Game.cs").resolve())}}}
            send(event="step_update", step_update={"step_index": 0, "state": "DONE", "step_type": "user_input"})
            for state in ("ACTIVE", "ACTIVE", "DONE"):
                send(event="step_update", step_update=dict(step, state=state))
            send(event="step_update", step_update={
                "step_index": 4, "state": "ACTIVE", "step_type": "tool", "tool_name": "run_command",
                "tool_info": {"parameters": {"CommandLine": "never-log"}}})
    denials = []
    if context.get("scope") == "project" or context.get("project_ref") == "discover":
        # Real workers often probe with a shell command, whatever the task says.
        rules = settings.get("permissions", {})
        if is_claude:
            allowed = args[args.index("--allowedTools") + 1].split(",") if "--allowedTools" in args else []
            if "sandbox" not in settings and "Bash" not in allowed:
                denials = [{"tool_name": "Bash", "tool_input": {"command": "never-log"}}]
        elif "command(*)" not in rules["allow"] and not (
            settings["toolPermission"] == "proceed-in-sandbox" and "--sandbox" in args
        ):
            # agy 1.6.4 rejects an unanswered review and ends the turn: SUCCESS without structured_output.
            if "work" not in context:
                send(event="init", init={"model": model, "permission_mode": settings["toolPermission"]})
            send(event="step_update", step_update={"state": "ERROR", "step_type": "tool", "tool_name": "run_command"})
            send(event="result", result={"status": "SUCCESS", "response": ""})
            sys.exit()
    if context.get("project_ref") == "discover":
        assert "read-only GameOps discovery" in body and kind != "implement"
        assert (
            "--disallowedTools" in args if is_claude else "write_file(*)" in settings["permissions"]["deny"]
        )
        assert Path("Game.cs").is_file()
    elif context.get("scope") == "project":
        permission = context["current_job"]["permission"]
        sandbox = context["current_job"].get("sandbox")
        assert (sandbox is None) == (permission == "read")
        assert ("Commands run without a sandbox" in body) == (sandbox is False)
        assert "Discover relevant files" in body
        assert "--disable-slash-commands" not in args
        if is_claude:
            assert not {"--safe-mode", "--restricted", "--strict-mcp-config", "--tools"}.intersection(args)
            assert ("--disallowedTools" in args) == (permission != "edit")
            assert ("sandbox" in settings) == bool(sandbox)
            assert ("--allowedTools" in args) == (sandbox is False or bool(pairs))
            assert [v for v in allowed if v.startswith("mcp__")] == [
                "mcp__" + k.replace("/", "__") for k in pairs]
            if "sandbox" in settings:
                assert settings["sandbox"]["allowUnsandboxedCommands"] is False
        else:
            rules = settings["permissions"]
            assert "mcp(*)" not in rules["deny"]
            assert [v for v in rules["allow"] if v.startswith("mcp(")] == ["mcp(" + k + ")" for k in pairs]
            # A command rule also approves commands outside the sandbox, so never combine them.
            assert ("--sandbox" in args) == (sandbox is not False)
            assert ("command(*)" in rules["allow"]) == (sandbox is False)
            assert ("write_file(*)" in rules["deny"]) == (permission == "read" or (permission, sandbox) == ("test", False))
            if permission == "test" and "--sandbox" in args:
                assert "write_file(*)" not in rules["deny"], "agy makes the whole sandbox read-only"
        assert Path("unlisted.txt").read_text() == "private"
        if permission == "edit":
            Path("Game.cs").write_text("수정", encoding="utf8")
            Path("created.txt").write_text("new")
        if permission == "test":
            Path("test.out").write_text("ran")
    else:
        if is_claude:
            assert {"--safe-mode", "--strict-mcp-config"} <= set(args)
        else:
            assert "command(*)" in settings["permissions"]["deny"]
        assert not Path("unlisted.txt").exists()
        expected = "수정" if kind == "review" else "원본"
        assert Path(context["files"][0]).read_text(encoding="utf8") == expected
        if kind == "implement" or "mutate" in binary.name:
            Path(context["files"][0]).write_text(
                "수정" if kind == "implement" else "illegal", encoding="utf8"
            )
            Path("unlisted.txt").write_text("ignored")
    result = {"status": "done", "summary": model, "evidence": effort}
    if context["request"] == "check sharing":
        assert shared["instructions"][0]["content"] == "지침 v2"
        assert shared["skills"][0]["content"] == "skill body"
        assert pairs == (["scene/status", "scene/update"] if permission == "edit" else ["scene/status"])
        if is_claude:
            send(type="assistant", message={"content": [
                {"type": "tool_use", "name": "mcp__scene__" + pairs[-1].split("/")[1],
                 "input": {"private": "never-log"}, "id": "scene-call"}]})
            send(type="user", message={"content": [
                {"type": "tool_result", "tool_use_id": "scene-call", "content": "never-log"}]})
    if "environment_check" in context:
        assert permission == "read" and ("--verbose" if is_claude else "--sandbox") in args
        assert pairs == context["environment_check"]["probe_mcp"]
        result["evidence"] = " ".join(d["receipt"] for k in ("instructions", "skills") for d in shared.get(k, []))
        if "no-receipt" in binary.name:
            result["evidence"] = "ok"
        if is_claude:
            send(type="system", subtype="init", tools=["mcp__scene__status", "mcp__private__never_log"],
                 skills=["check"], plugins=[{"name": "enabled-plugin", "path": "never-log"}])
            if pairs:
                send(type="assistant", message={"content": [
                    {"type": "tool_use", "name": "mcp__scene__status", "input": {}, "id": "use-1"}]})
                send(type="user", message={"content": [
                    {"type": "tool_result", "tool_use_id": "use-1", "content": "never-log",
                     "is_error": "tool-error" in binary.name}]})
        else:
            send(event="init", init={"model": model, "permission_mode": settings["toolPermission"],
                                     "tools": ["call_mcp_tool"]})
            if pairs:
                send(event="step_update", step_update={"step_type": "tool", "state": "DONE",
                     "tool_name": "call_mcp_tool", "tool_info": {"parameters": {
                         "ServerName": "scene", "ToolName": "status", "Arguments": {}}}})
    if context["request"].startswith("long:"):
        turn = int(context["request"].split(":")[1])
        schema = json.loads(args[args.index("--json-schema") + 1])
        assert "continuity" in schema["required"]
        memory = context["work"]["memory"]
        decisions = []
        if turn == 1:
            assert not memory
            decisions = [{"topic": "format", "value": "v1"}, {"topic": "legacy", "value": "keep readable"}]
        else:
            assert memory["turns"] == turn - 1
            assert memory["goal"] == "보상 중복 방지"
            assert memory["brief"] == f"initial constraint and milestone {turn - 1}"
            assert memory["next_steps"] == "test offline"
            if turn == 3:
                decisions = [{"topic": "format", "value": "v2"}]
            if turn >= 9:
                assert not context["history"]
                assert not context["work"]["notes"]
                assert {"topic": "format", "value": "v2"} in memory["decisions"]
                assert {"topic": "legacy", "value": "keep readable"} in memory["decisions"]
        result.update(summary=f"step {turn}", continuity={
            "goal": "보상 중복 방지" if turn == 1 else "follow-up",
            "brief": f"initial constraint and milestone {turn}", "decisions": decisions,
            "next_steps": "test offline" if turn < 9 else ""})
    if context["request"] == "interactive":
        import time

        notes = {entry["kind"]: entry["body"] for entry in context["work"]["notes"]}
        if "steering" not in notes:
            time.sleep(8)
            Path("late.txt").write_text("worker was not stopped")
        elif "answer" not in notes:
            assert notes["steering"] == "keep compatibility"
            result.update(status="needs_input", summary="Which format?", evidence="inspected files")
        elif "approval" not in notes:
            assert notes["answer"] == "v2"
            result.update(status="needs_approval", summary="Apply v2?", evidence="plan ready")
        else:
            result.update(summary="v2 complete", evidence="approved")
    if context["request"] == "follow":
        assert any(n["body"] == "decided v2" for n in context["work"]["notes"])
        assert any(h["summary"] == "v2 complete" for h in context["history"])
        result.update(summary="continued")
    if context["request"].startswith("sum:"):
        key = context["request"].split(":")[1]
        values = json.loads(Path("work.json").read_text())[key]
        result.update(summary=str(sum(values)), evidence=("claude:" if is_claude else "antigravity:") + f"{key}:{os.getpid()}")
    if context["owner"] == "gameops" and kind != "implement":
        result["answer"] = '{"ok":true}'
    if "invalid" in binary.name:
        result["token"] = "invalid"
    if is_claude:
        family = model.split("[")[0]
        actual = ("claude-opus-5" if "mismatch" in binary.name else
                  family + "-20260601" if family.startswith("claude-") else "claude-" + family + "-5")
        failed = "failed" in binary.name
        send(subtype="error_during_execution" if failed else "success", is_error=failed,
             modelUsage={actual: {}}, permission_denials=denials, structured_output=result)
    else:
        if "work" not in context and "environment_check" not in context:
            send(event="init", init={"model": model, "permission_mode": settings["toolPermission"]})
        if "unanswered" in binary.name:
            send(event="result", result={"status": "SUCCESS", "response": ""})
        else:
            send(event="result", result={"status": "SUCCESS", "structured_output": result})
