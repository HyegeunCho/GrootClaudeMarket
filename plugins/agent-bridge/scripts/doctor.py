"""Inspect sender plugins and local CLI commands without model calls or account changes."""

import contextlib
from pathlib import Path

import installer
import subscription
from store import AGENTS, RegistrationEnded, Store, project_root, projects


def inspect(root):
    root = project_root(root)
    with contextlib.closing(Store(root, "codex")) as store:
        info = store.run("list_agents")
        failures = store.run("exhausted")
    agents = {}
    for name, profile in info["receivers"].items():
        try:
            command = subscription.executable(name, profile.get("model"), root)
            item = {"code": "ready", "command": command, "detail": "CLI 실행 파일 확인", "action": None}
        except (ValueError, OSError):
            item = {"code": "missing_cli", "command": None, "detail": "CLI 실행 파일 또는 설정 확인 필요",
                    "action": f"{name} 실행 명령을 확인하세요. {subscription.config_path(name)}"}
        agents[name] = {**profile, **item, "failed": [job for job in failures if job["agent"] == name]}
    return {"project": str(root), "registered": True, "execution": "cli",
            "allow_write": info["allow_write"], "sandbox": info["sandbox"], "agents": agents}


def diagnose(root=None):
    """Check local configuration without installing plugins, launching apps or calling models."""
    apps = {app: installer.installation(app) for app in AGENTS}
    roots = [Path(root)] if root else [Path(p["project"]) for p in projects()["projects"] if p["available"]]
    found = []
    for path in roots:
        try:
            found.append(inspect(path))
        except (RegistrationEnded, ValueError, OSError):
            found.append({"project": str(path), "registered": False, "agents": {}})
    old = {}
    for app in ("claude", "codex"):
        with contextlib.suppress(OSError, ValueError, AttributeError, TypeError):
            old[app] = installer.leftovers(app)
    return {
        "version": installer.release(),
        "market": str(installer.market()),
        "script": str(installer.script()),
        "python": installer.python_problem(),
        "apps": apps,
        "projects": found,
        "leftovers": {app: names for app, names in old.items() if names},
    }


def text(report):
    lines = [f"Agent Bridge {report['version']} · 비대화형 CLI"]
    if report["python"]:
        lines.append(report["python"])
    for app, state in report["apps"].items():
        lines.append(f"{installer.TITLES[app]} 발신 플러그인 · " +
                     (state["version"] if state["ready"] else state["hint"] or "미설치"))
    for project in report["projects"]:
        lines.append(project["project"])
        if not project["registered"]:
            lines.append("  미등록 · bridge.py init으로 등록하세요.")
            continue
        lines.append(("  쓰기 허용" if project["allow_write"] else "  읽기 전용")
                     + " · 샌드박스 " + ("켜짐" if project["sandbox"] else "꺼짐"))
        for agent, item in project["agents"].items():
            lines.append(f"  {agent} · {item['command'] or item['action']}")
    lines.append("실행 파일 유무만 확인했습니다. 계정과 한도는 agent-bridge status에서 확인하세요.")
    return "\n".join(lines)


def setup_text(result, report=None):
    marks = {"done": "✓", "kept": "✓", "skipped": "·", "manual": "!", "failed": "!"}
    lines = [f"Agent Bridge {result['version']} 설정 · {Path(result['project']).name}"]
    lines += [f"  {marks[s['state']]} {s['title']}: {s['message']}" for s in result["steps"]]
    todo = []
    if result["restart"]:
        names = ", ".join(installer.TITLES[app] for app in result["restart"])
        todo.append(f"진행 중인 업무가 없으면 {names} 앱을 다시 여세요.")
    for project in (report or {}).get("projects", []):
        for app, item in project["agents"].items():
            if item["action"] and item["action"] not in todo:
                todo.append(item["action"])
        if any(item["failed"] for item in project["agents"].values()):
            todo.append("전달에 실패한 업무가 있습니다. agent-bridge doctor로 확인하세요.")
    if todo:
        lines += ["", "다음에 할 일"] + [f"  {i}. {item}" for i, item in enumerate(todo, 1)]
    return "\n".join(lines)


def prune_text(result):
    if not result["steps"]:
        return "제거할 이전 설치가 없습니다."
    lines = [f"  {'✓' if s['state'] == 'done' else '!'} {s['title']}: {s['message']}" for s in result["steps"]]
    return "\n".join(["꺼져 있던 이전 설치 정리", *lines])
