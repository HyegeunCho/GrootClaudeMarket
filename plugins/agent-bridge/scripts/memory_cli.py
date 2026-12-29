"""Terminal views for the same local operations exposed by the Agent Bridge MCP server."""

import argparse
import contextlib
import json

from memory_admin import COMMANDS, help_info, status_lines
from store import Store, project_root


def add_commands(commands):
    general = commands.add_parser("help", help="명령 안내. 맥락 관리는 help memory")
    general.add_argument("topic", choices=("general", "memory"), default="general", nargs="?")
    general.add_argument("--json", action="store_true")

    def options(parser):
        parser.add_argument("--project", default=argparse.SUPPRESS, help="등록한 프로젝트 경로")
        parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="JSON으로 출력")

    memory = commands.add_parser("memory", help="저장된 업무 맥락 조회·삭제 및 도움말")
    options(memory)
    actions = memory.add_subparsers(dest="operation")
    for command, description in COMMANDS.items():
        name = command.split()[0]
        action = actions.add_parser(name, help=description, description=description)
        options(action)
        if "<ID>" in command:
            action.add_argument("conversation_id", metavar="ID", help="list에 표시된 conversation_id")
        if name in ("clear", "reset"):
            action.add_argument("--confirm", help="삭제 미리보기에서 받은 확인 코드. 생략하면 미리보기만 표시")
        if name == "clear":
            action.add_argument("--previous", action="store_true", help="등록을 해제하기 전의 자동 요약만 대상으로 지정")
        if name == "list":
            action.add_argument("--query", default="", help="누적 요약, 대화 ID 또는 그룹 ID 검색")
            action.add_argument("--include-history", action="store_true", help="원본만 남은 업무 포함")
            action.add_argument("--limit", default=30, type=int, help="1~100건")
            action.add_argument("--offset", default=0, type=int, help="건너뛸 개수")


def run(args, project_path):
    action = getattr(args, "operation", None) or "help"
    if action == "help":
        data = help_info(getattr(args, "topic", "memory"))
    else:
        root = project_root(project_path(getattr(args, "project", ".")))
        # A direct terminal command selects a local conversation without granting a chat app access.
        with contextlib.closing(Store(root, "terminal")) as store:
            if action == "list":
                if not 1 <= args.limit <= 100 or not 0 <= args.offset < 2**31 or len(args.query) > 240:
                    raise ValueError("목록 범위 또는 검색어 길이를 확인하세요. 검색어는 최대 240자입니다.")
                data = store.run("list_memories", query=args.query, limit=args.limit, offset=args.offset,
                                 include_history=int(args.include_history))
            elif action == "stats":
                data = {"project": str(root), **store.run("memory_stats")}
            elif action == "clear":
                data = store.run("clear_memory", confirm=args.confirm, previous=int(args.previous))
            else:
                method = {"show": "get_memory", "forget": "forget_memory", "reset": "reset_memory"}[action]
                kwargs = {"confirm": args.confirm} if action == "reset" else {}
                data = store.run(method, conversation_id=args.conversation_id, **kwargs)
    if getattr(args, "json", False):
        return data
    print(render(action, data))


def render(action, data):
    if action == "help":
        return "\n".join([f"{cmd}   {desc}" for cmd, desc in data["commands"].items()] + ["", *data["notes"]])
    if action == "stats":
        return "\n".join([data["project"], *status_lines(data)])
    if action == "list":
        lines = [data["project"]]
        for item in data["memories"]:
            label = f"{item['turns']}회" if item["has_memory"] else "원본만 보관"
            if item["archived"]:
                label += " · 원본 정리됨"
            title = json.dumps(item["title"], ensure_ascii=False)
            lines.append(f"{item['conversation_id']} · {item['updated']} · {label} · {title}")
        if not data["memories"]:
            lines.append("일치하는 업무가 없습니다.")
        if data["next_offset"] is not None:
            lines.append(f"다음 페이지는 같은 명령에 --offset {data['next_offset']} 옵션을 사용하세요.")
        return "\n".join(lines)
    if action == "show":
        memory = data["memory"]
        lines = [f"{data['conversation_id']} · {memory['turns']}회 · {memory['state']}"]
        for field, name in (("goal", "최초 목표"), ("brief", "누적 요약"), ("decisions", "결정"),
                            ("next_steps", "남은 일"), ("first_result", "첫 결과"), ("last_result", "최근 결과"),
                            ("verification", "검증"), ("milestones", "최근 성과"), ("observed_files", "관찰한 파일"),
                            ("incomplete", "미완료")):
            if memory.get(field):
                value = memory[field]
                if field == "decisions":
                    value = [item["topic"] + " · " + item["value"] for item in value]
                lines.append(f"{name}   {json.dumps(value, ensure_ascii=False)}")
        return "\n".join(lines)
    if action == "forget":
        return f"{data['forgotten']} 자동 요약과 과거 ID 연결을 삭제했습니다. 원본과 수동 메모는 유지됩니다."
    lines = [data["project"], "삭제 미리보기" if data["preview"] else "삭제 완료"]
    if action == "reset":
        lines.extend([data["conversation_id"], f"자동 요약 {data['summaries']}건 · 원본 업무 {data['tasks']}건 · "
                      f"수동 체크포인트 {data['manual_checkpoints']}건 · Bridge 요청·결과 파일 {data['bridge_exports']}개"])
        if data["modified_exports_preserved"]:
            lines.append(f"수동으로 변경한 내보내기 파일 {data['modified_exports_preserved']}개는 보존됩니다.")
    else:
        target = "이전 등록에서 만든" if data["registration"] == "previous" else "모든 앱의 프로젝트"
        lines.append(f"{target} 자동 요약 {data['summaries']}건과 과거 ID 연결. 원본과 수동 메모는 유지됩니다.")
    if data["preview"]:
        lines.append(f"삭제하려면 같은 명령에 --confirm {data['confirmation']} 옵션을 추가하세요.")
    return "\n".join(lines)
