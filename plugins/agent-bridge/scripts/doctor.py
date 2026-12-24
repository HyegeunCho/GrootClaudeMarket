"""Explain whether each app can receive work now, and the one thing to do when it cannot."""

import contextlib
from pathlib import Path

import installer
from store import AGENTS, RegistrationEnded, Store, projects

# state -> (mark, label). An application can use the keys, people read the labels.
STATES = {
    "receiving": ("✓", "수신 중"),
    "busy": ("✓", "처리 중"),
    "disconnected": ("!", "끊김"),
    "setup": ("·", "설정 필요"),
}
# Hosts can offer their own button for a code. Everyone else reads the sentence.
CONNECT = "이 폴더의 Claude Code 대화에 agent-bridge connect를 보내세요."
ACTIONS = {
    "": "",
    "setup": "agent-bridge setup을 보내세요.",
    "connect": CONNECT,
    "reconnect": "그 대화를 다시 열거나, " + CONNECT,
    "approve": "연결한 대화의 승인 요청을 확인하세요.",
    "start_cli": "터미널에서 bridge.py watch-cli로 CLI 수신기를 실행하세요.",
    "start_codex": "ChatGPT에서 이 프로젝트의 Codex 자동 수신을 시작해 달라고 요청하세요.",
    "enable_sidecar": "Antigravity의 Automations에서 ‘{sidecar}’의 권한을 확인하고 켜세요.",
    "check_sidecar": "Antigravity의 Automations에서 ‘{sidecar}’의 폴더와 도구 권한을 확인하세요.",
    "check_login": "앱의 로그인과 승인 요청을 확인하세요.",
    "open_antigravity": "Antigravity 앱을 열어 두세요.",
    "wait": "잠시 후 다시 확인하세요.",
}
RECENT = 90
KINDS = {"implement": "구현", "review": "검토", "qa": "QA", "analysis": "분석", "report": "결과 보고"}


def claude(info, jobs, now):
    listener = info["claude_listener"]
    if any(job["state"] == "claimed" for job in jobs):
        return "busy", "", ""
    if not info["automatic"]:
        return "setup", "자동 수신이 꺼져 있습니다.", "setup"
    if not listener:
        if any(item["channel"] == "worker" for item in info["agents"]["claude"]):
            return "receiving", "", ""
        return "setup", "연결한 대화가 없습니다.", "connect"
    state, age = listener["state"], now - listener["updated"]
    if state == "waiting" or (state == "connected" and age < RECENT):
        return "receiving", "", ""
    if state == "notified":
        if age < 600:
            return "busy", "업무 알림을 전달했습니다.", ""
        return "disconnected", "알림을 보냈지만 업무를 수락하지 않았습니다.", "approve"
    detail = {
        "paused": "직접 연결을 해제했습니다.",
        "closed": "연결한 대화가 닫혔습니다.",
    }.get(state, "연결한 대화가 응답하지 않습니다.")
    return "disconnected", detail, "reconnect"


def automation(app, info, jobs, sidecar):
    if any(job["state"] == "claimed" for job in jobs):
        return "busy", "", ""
    if not info["automatic"]:
        return "setup", "자동 수신이 꺼져 있습니다.", "setup"
    chat = info["chats"].get(app, {})
    channels = {item["channel"] for item in info["agents"][app]}
    if "worker" in channels and not chat.get("error"):
        return "receiving", "", ""
    if app == "codex" and not info["desktop"]:
        return "disconnected", "자동 수신기가 실행 중이 아닙니다.", "start_codex"
    if not sidecar:
        return "setup", "이 폴더의 Antigravity 자동화가 없습니다.", "setup"
    if not sidecar["enabled"]:
        return "setup", "Antigravity 자동화가 꺼져 있습니다.", "enable_sidecar"
    if chat.get("error"):
        return "disconnected", chat["error"], "check_login"
    if not sidecar["valid"]:
        return "disconnected", "자동화의 도구 권한이 이 버전과 다릅니다.", "check_sidecar"
    if "sidecar" in channels and chat.get("phase") in ("new", "creating"):
        return "setup", "전용 대화를 준비하고 있습니다.", "wait"
    return "disconnected", "Antigravity 자동화가 실행 중이 아닙니다.", "open_antigravity"


def inspect(root):
    """One registered project. Raises ValueError when it is not registered."""
    with contextlib.closing(Store(root, "codex")) as store:
        info = store.run("list_agents")
        now = store.now
        jobs = store.rows("SELECT id,agent,state FROM jobs WHERE state IN ('queued','claimed')")
        failed = store.run("exhausted")
    try:
        sidecar = installer.sidecar(store.root)
    except (OSError, ValueError, AttributeError, TypeError):
        sidecar = None
    agents = {}
    for app in AGENTS:
        mine = [job for job in jobs if job["agent"] == app]
        lost = [{k: job[k] for k in ("id", "kind", "error")} for job in failed if job["agent"] == app]
        receiver = info["receivers"][app]
        if receiver["mode"] == "cli":
            if any(job["state"] == "claimed" for job in mine):
                found = "busy", "CLI", ""
            elif not info["automatic"]:
                found = "setup", "CLI 자동 수신이 꺼져 있습니다.", "setup"
            elif any(p["channel"] == "cli" for p in info["agents"][app]):
                found = "receiving", "CLI · 선택한 명령의 로그인 또는 API 사용", ""
            else:
                found = "disconnected", "CLI 수신기가 실행 중이 아닙니다.", "start_cli"
        else:
            found = claude(info, mine, now) if app == "claude" else automation(app, info, mine, sidecar)
        agents[app] = {
            **receiver,
            "state": found[0],
            "label": STATES[found[0]][1],
            "detail": found[1],
            "code": found[2],
            "action": ACTIONS[found[2]].format(sidecar=(sidecar or {}).get("name", "")),
            "queued": sum(job["state"] == "queued" for job in mine) - len(lost),
            "failed": lost,
        }
    return {
        "project": str(store.root),
        "registered": True,
        "allow_write": info["allow_write"],
        "desktop": info["desktop"],
        "sidecar": sidecar,
        "agents": agents,
    }


def diagnose(root=None):
    """Read only. Never installs, connects, launches an app or calls a model."""
    apps = {app: installer.installation(app) for app in AGENTS}
    roots = [Path(root)] if root else [Path(p["project"]) for p in projects()["projects"] if p["available"]]
    found = []
    for path in roots:
        try:
            found.append(inspect(path))
        except (RegistrationEnded, ValueError, OSError):
            found.append({"project": str(path), "registered": False, "agents": {}, "sidecar": None})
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


def failures(jobs):
    """One line per app. Receivers record short error categories, not app output."""
    kinds = [KINDS.get(job["kind"], job["kind"]) for job in jobs]
    counts = ", ".join(f"{kind} {kinds.count(kind)}건" for kind in dict.fromkeys(kinds))
    reasons = dict.fromkeys(" ".join((job["error"] or "알림을 수락하지 않았습니다.").split())[:120] for job in jobs)
    return f"전달 실패: {counts} · {' / '.join(reasons)}"


def retry_command(project):
    script = installer.script()
    if not script.is_file():
        script = Path(__file__).resolve().with_name("bridge.py")
    return f'python3 -I -B "{script}" retry --project "{project}"'


def text(report):
    lines = [f"Agent Bridge {report['version']} 연결 상태"]
    if report["python"]:
        lines.append(f"! {report['python']}")
    for project in report["projects"]:
        path = Path(project["project"])
        if not project["registered"]:
            lines += ["", f"{path.name} · 등록되지 않은 폴더", "  → agent-bridge setup을 보내세요."]
            continue
        access = "쓰기 허용" if project["allow_write"] else "읽기 전용"
        lines += ["", f"{path.name} · {access} · {path}"]
        for app, item in project["agents"].items():
            detail = f" · {item['detail']}" if item["detail"] else ""
            if item.get("mode") == "cli" or "model" in item or "effort" in item:
                detail += f" · {item.get('model', '기본 모델')} / {item.get('effort', '기본 강도')}"
            queued = f" · 대기 업무 {item['queued']}건" if item["queued"] else ""
            lines.append(f"  {STATES[item['state']][0]} {installer.TITLES[app]}: {item['label']}{detail}{queued}")
            if item["failed"]:
                lines.append(f"    ! {failures(item['failed'])}")
            if item["action"]:
                lines.append(f"    → {item['action']}")
        if any(item["failed"] for item in project["agents"].values()):
            lines.append("  → 실패한 업무는 자동으로 다시 보내지 않습니다. 앱에서 연결한 대화가 열리는지 확인한 뒤")
            lines.append("    터미널에서 아래 명령을 실행하면 모두 다시 보냅니다. 받는 앱의 사용량이 발생합니다.")
            lines.append(f"    {retry_command(project['project'])}")
    if not report["projects"]:
        lines += ["", "등록된 프로젝트가 없습니다. 사용할 폴더의 Claude Code 대화에서 agent-bridge setup을 보내세요."]
    lines += ["", "플러그인"]
    for app, item in report["apps"].items():
        mark = "✓" if item["ready"] else "!" if item["version"] else "·"
        hint = f" · {item['hint']}" if item["hint"] else ""
        lines.append(f"  {mark} {installer.TITLES[app]}: {item['version'] or '설치 안 됨'}{hint}")
    if any(not item["ready"] for item in report["apps"].values()):
        lines.append("    → agent-bridge setup을 보내면 사용 중인 앱에 설치합니다.")
    for app, names in report["leftovers"].items():
        lines.append(f"  · {installer.TITLES[app]}에 꺼져 있는 이전 설치: {', '.join(names)}")
    if report["leftovers"]:
        lines.append("    → agent-bridge prune을 보내면 위 항목만 제거합니다.")
    return "\n".join(lines)


def setup_text(result, report=None, connected=False):
    marks = {"done": "✓", "kept": "✓", "skipped": "·", "manual": "!", "failed": "!"}
    lines = [f"Agent Bridge {result['version']} 설정 · {Path(result['project']).name}"]
    lines += [f"  {marks[s['state']]} {s['title']}: {s['message']}" for s in result["steps"]]
    todo = []
    if result["restart"]:
        names = ", ".join(installer.TITLES[app] for app in result["restart"])
        todo.append(f"진행 중인 업무가 없으면 {names} 앱을 다시 여세요.")
    for project in (report or {}).get("projects", []):
        for app, item in project["agents"].items():
            if item["action"] and item["action"] not in todo and not (app == "claude" and connected):
                todo.append(item["action"])
        if any(item["failed"] for item in project["agents"].values()):
            todo.append("전달에 실패한 업무가 있습니다. agent-bridge doctor로 확인하세요.")
    if connected:
        lines.append("  ✓ Claude 수신: 이 대화를 연결했습니다. 대화를 열어 두세요.")
    if todo:
        lines += ["", "다음에 할 일"] + [f"  {i}. {item}" for i, item in enumerate(todo, 1)]
    return "\n".join(lines)


def prune_text(result):
    if not result["steps"]:
        return "제거할 이전 설치가 없습니다."
    lines = [f"  {'✓' if s['state'] == 'done' else '!'} {s['title']}: {s['message']}" for s in result["steps"]]
    return "\n".join(["꺼져 있던 이전 설치 정리", *lines])
