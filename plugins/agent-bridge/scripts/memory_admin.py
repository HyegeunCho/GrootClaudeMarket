"""Local project memory management. All store operations run in a Store transaction."""

import datetime
import hashlib
import hmac
import json
import os
import re


MEMORY_TOOLS = frozenset(("list_memories", "memory_stats", "get_memory", "forget_memory",
                          "reset_memory", "clear_memory"))
COMMANDS = {
    "help": "맥락 조회와 삭제 범위 안내",
    "stats": "현재 프로젝트의 자동 요약 수, 요약 용량, 마지막 갱신 시각",
    "list": "업무별 대화 ID와 목표 조회. --query 검색어, --include-history 원본만 남은 업무 포함",
    "show <ID>": "한 업무의 목표, 누적 요약, 결정, 검증과 남은 일 조회",
    "forget <ID>": "한 업무의 자동 요약과 과거 ID 연결만 삭제. 원본과 수동 메모 유지",
    "reset <ID>": "한 업무의 자동 요약, 원본 이력, 수동 메모, Bridge 요청·결과 파일 삭제",
    "clear": "현재 등록 프로젝트 전체의 자동 요약과 과거 ID 연결만 삭제. 원본과 수동 메모 유지. "
             "--previous는 등록을 해제하기 전의 요약만 삭제",
}
GENERAL = {
    "help": "기능 목록",
    "status": "에이전트 계정·사용량 및 프로젝트 맥락 현황. --local은 계정 조회 생략",
    "memory help": "누적 맥락 조회·삭제 안내",
    "projects": "등록한 프로젝트 목록",
    "setup": "발신 플러그인 설치와 프로젝트 등록",
    "init": "프로젝트 등록",
    "doctor": "설치 및 CLI 진단",
    "environment": "수신 CLI별 프로젝트 지침·스킬·MCP 공유 설정과 조회",
    "doctor --environment": "공유 설정 점검. --native로 설치 목록 조회, --live로 모델 수신 검증",
    "defaults": "에이전트별 기본 모델·추론 강도 설정",
    "permissions": "프로젝트 쓰기 권한 설정",
    "cli-config": "CLI 설정 파일 생성",
    "check-cli": "CLI 인증과 모델 확인",
    "cleanup": "보관 기간이 지난 상세 기록 정리. 자동 요약 유지",
    "unregister": "프로젝트 등록 해제. 기록은 보존",
    "prune": "비활성 이전 설치 정리",
    "resolve": "현재 등록 경로 확인", "retry": "전달 실패 재시도",
    "watch-cli": "외부 요청 대기열 확인", "call": "도구 직접 호출",
    "mcp": "MCP 서버 실행", "local-market": "설치용 로컬 마켓 생성",
}


def help_info(topic="general"):
    memory = topic == "memory"
    prefix = "agent-bridge memory " if memory else "agent-bridge "
    notes = [
        "ID는 list에 표시되는 24자리 conversation_id입니다. 다른 앱에서는 선택한 업무를 먼저 여세요.",
        "reset과 clear는 먼저 삭제 범위를 표시합니다. 확인 후 같은 명령에 --confirm 확인코드를 붙이세요.",
        "진행·일시정지·응답 대기 중인 대상은 삭제할 수 없습니다. 다른 프로젝트와 실제 작업 파일은 유지됩니다.",
        "forget과 clear 후에도 최근 원본과 수동 메모를 참고할 수 있습니다. 이후 위임부터 다시 요약합니다.",
        "프로젝트 지정은 --project 경로, JSON 출력은 --json을 사용하세요.",
    ] if memory else ["세부 사용법은 해당 명령에 --help를 붙여 확인하세요."]
    return {"topic": topic, "commands": {prefix + k: v for k, v in (COMMANDS if memory else GENERAL).items()},
            "notes": notes}


def timestamp(seconds):
    return datetime.datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds") if seconds else None


def status_lines(memory):
    if not memory or memory.get("available") is False:
        lines = ["맥락 현황 · 등록 프로젝트를 확인할 수 없습니다."]
    else:
        lines = [f"자동 요약 {memory['count']}건 · 요약 데이터 {memory['summary_bytes']:,} B · "
                 f"마지막 갱신 {memory['last_updated'] or '없음'}"]
        if memory.get("previous_count"):
            lines.append(f"이전 등록의 자동 요약 {memory['previous_count']}건 · "
                         "agent-bridge memory clear --previous로 삭제")
    commands = management_commands()
    return lines + ["  ".join(commands[:2]), "  ".join(commands[2:4]), "  ".join(commands[4:])]


def management_commands():
    return ["agent-bridge memory " + item for item in COMMANDS]


class MemoryManagement:
    def memory_stats(self):
        item = self.one("""SELECT count(*) AS count,coalesce(sum(length(cast(summary AS BLOB))),0) AS summary_bytes,
                           max(updated) AS latest FROM work_memory WHERE generation=?""", self.generation)
        item["last_updated"] = timestamp(item.pop("latest"))
        # Registering again starts a new history. Older summaries are never used, but still take space.
        item["previous_count"] = self.one("SELECT count(*) AS n FROM work_memory WHERE generation!=?",
                                          self.generation)["n"]
        return dict(item, available=True, commands=management_commands())

    def list_memories(self, query="", limit=30, offset=0, include_history=0):
        # Each conversation occurs once, even if hundreds of related requests have expired.
        rows = self.rows("""WITH latest AS (
            SELECT p.conversation, max(c.rowid) AS raw_id FROM chat_tasks c
            JOIN request_policy p ON p.task=c.task WHERE c.generation=? AND ?=1 GROUP BY p.conversation
        ), entries AS (
            SELECT m.conversation,m.updated,l.group_id,m.summary,t.id IS NULL AS archived
            FROM work_memory m JOIN memory_links l ON l.task=m.latest AND l.generation=m.generation
            LEFT JOIN tasks t ON t.id=l.task WHERE m.generation=?
            UNION ALL
            SELECT r.conversation,t.updated,c.group_id,NULL,0 FROM latest r JOIN chat_tasks c ON c.rowid=r.raw_id
            JOIN tasks t ON t.id=c.task WHERE NOT EXISTS (
              SELECT 1 FROM work_memory m WHERE m.generation=c.generation AND m.conversation=r.conversation)
        )
        SELECT conversation AS conversation_id,updated,group_id,summary,archived FROM entries
        WHERE ?='' OR instr(conversation,?) OR instr(group_id,?) OR instr(lower(summary),lower(?))
        ORDER BY updated DESC,conversation LIMIT ? OFFSET ?""",
                         self.generation, include_history, self.generation, query, query, query, query, limit + 1, offset)
        items = rows[:limit]
        for row in items:
            data = json.loads(row.pop("summary") or "{}")
            row.update(archived=bool(row["archived"]), has_memory=bool(data),
                       title=(data.get("goal") or data.get("first_result") or "")[:120],
                       turns=data.get("turns", 0), updated=timestamp(row["updated"]))
        return {"project": str(self.root), "memories": items, "untrusted": True,
                "next_offset": offset + limit if len(rows) > limit else None}

    def _selected(self, cid):
        if not re.fullmatch(r"[0-9a-f]{24}", cid):
            raise ValueError("list에 표시된 24자리 conversation_id를 지정하세요.")
        if self.agent != "terminal" and not self.memory_allowed(cid):
            raise ValueError("Open the selected project work before requesting its memory")
        data = self.memory_for(cid)
        if not data:
            raise ValueError("이 프로젝트에서 자동 요약을 찾을 수 없습니다.")
        return data

    def get_memory(self, conversation_id):
        return {"conversation_id": conversation_id, "memory": self._selected(conversation_id),
                "untrusted": True}

    def forget_memory(self, conversation_id):
        self._selected(conversation_id)
        self._check_idle(conversation_id)
        self.db.execute("DELETE FROM work_memory WHERE generation=? AND conversation=?",
                        (self.generation, conversation_id))
        return {"forgotten": conversation_id, "raw_tasks_and_manual_checkpoints_preserved": True}

    def _check_idle(self, cid=None):
        if self.rows("""SELECT 1 FROM chat_tasks c JOIN tasks t ON t.id=c.task
                        JOIN request_policy p ON p.task=t.id WHERE c.generation=?
                        AND (p.conversation=? OR (? IS NULL AND EXISTS(SELECT 1 FROM work_memory m
                             WHERE m.generation=c.generation AND m.conversation=p.conversation)))
                        AND (t.state IN ('running','paused','waiting_user','waiting_approval') OR
                             EXISTS(SELECT 1 FROM jobs j WHERE j.task=t.id AND j.state='claimed')) LIMIT 1""",
                     self.generation, cid, cid):
            raise ValueError("진행 중이거나 일시정지·응답 대기 중인 업무가 포함되어 있습니다. 종료 후 다시 시도하세요.")

    def _confirm(self, plan, snapshot, confirm):
        # Binding the preview to both scope and current contents prevents stale or cross-project confirmation.
        state = json.dumps([self.generation, self.agent, plan, snapshot], sort_keys=True).encode()
        token = hashlib.sha256(state).hexdigest()[:24]
        if confirm is None:
            return dict(plan, preview=True, confirmation=token)
        if not re.fullmatch("[0-9a-f]{24}", confirm) or not hmac.compare_digest(token, confirm):
            raise ValueError("확인 코드가 다르거나 대상이 변경되었습니다. 삭제 범위를 다시 확인하세요.")

    def clear_memory(self, confirm=None, previous=0):
        if not previous:
            self._check_idle()
        where = " FROM work_memory WHERE generation" + ("!=?" if previous else "=?")
        rows = self.rows("SELECT conversation,latest" + where + " ORDER BY conversation", self.generation)
        plan = {"action": "clear", "project": str(self.root), "summaries": len(rows),
                "registration": "previous" if previous else "current",
                "raw_tasks_and_manual_checkpoints_preserved": True}
        preview = self._confirm(plan, rows, confirm)
        if preview:
            return preview
        self.db.execute("DELETE" + where, (self.generation,))
        return dict(plan, preview=False, deleted=True)

    def _exports(self, task_id):
        # Never remove project files merely because their names look like Bridge exports.
        if not re.fullmatch("[0-9a-f]{24}", task_id):
            raise ValueError("Invalid task ID")
        folder = self.artifact_dir(task_id)
        exports = {"request.md": self.request_markdown(self.task(task_id))}
        for job in self.rows("""SELECT revision,kind,agent,id,result FROM jobs
                                WHERE task=? AND result IS NOT NULL""", task_id):
            name = "v{revision}-{kind}-{agent}-{id}.md".format(**job)
            exports[name] = self.result_markdown(job["kind"], json.loads(job["result"]))
        for name, content in exports.items():
            path = folder / name
            if path.parent != folder or path.is_symlink() or (path.exists() and not path.is_file()):
                raise ValueError("Unsafe Bridge export path")
            if path.is_file():
                expected = (content + "\n").replace("\n", os.linesep).encode("utf-8")
                info = path.stat()
                matches = info.st_size == len(expected) and path.read_bytes() == expected
                yield path, matches, info.st_mtime_ns, info.st_size

    def reset_memory(self, conversation_id, confirm=None):
        cid = conversation_id
        if not re.fullmatch("[0-9a-f]{24}", cid):
            raise ValueError("list에 표시된 24자리 conversation_id를 지정하세요.")
        tasks = self.rows("""SELECT t.id,t.state,t.updated,c.group_id,t.owner,
                            (SELECT count(*) FROM work_notes WHERE task=t.id AND kind='checkpoint') AS pins,
                            (SELECT max(seq) FROM work_events WHERE task=t.id) AS seq,
                            EXISTS(SELECT 1 FROM work_access WHERE task=t.id AND agent=?) AS opened
                            FROM chat_tasks c JOIN request_policy p ON p.task=c.task JOIN tasks t ON t.id=c.task
                            WHERE c.generation=? AND p.conversation=? ORDER BY c.rowid""",
                          self.agent, self.generation, cid)
        memory = self.memory_for(cid)
        if not tasks and not memory:
            raise ValueError("이 프로젝트에서 해당 업무를 찾을 수 없습니다.")
        visible = any(t["opened"] or t["owner"] == self.agent for t in tasks)
        if self.agent != "terminal" and not self.memory_allowed(cid) and not visible:
            raise ValueError("먼저 선택한 프로젝트 업무를 열어 주세요.")
        self._check_idle(cid)
        # Removing even a completed item would change the result set of a running group.
        if self.rows("""SELECT 1 FROM chat_tasks c JOIN request_policy p ON p.task=c.task
                        JOIN chat_tasks sibling ON sibling.group_id=c.group_id AND sibling.generation=c.generation
                        JOIN tasks t ON t.id=sibling.task WHERE c.generation=? AND p.conversation=?
                        AND t.state IN ('running','paused','waiting_user','waiting_approval') LIMIT 1""",
                     self.generation, cid):
            raise ValueError("같은 그룹의 업무가 진행 또는 대기 중입니다. 그룹 종료 후 다시 시도하세요.")
        exports = [entry for t in tasks for entry in self._exports(t["id"])]
        files = [path for path, matches, _, _ in exports if matches]
        plan = {"action": "reset", "project": str(self.root), "conversation_id": cid,
                "summaries": int(bool(memory)), "tasks": len(tasks), "manual_checkpoints": sum(t["pins"] for t in tasks),
                "bridge_exports": len(files), "modified_exports_preserved": len(exports) - len(files),
                "raw_tasks_and_manual_checkpoints_preserved": False}
        fingerprint = [(str(f), matches, mtime, size) for f, matches, mtime, size in exports]
        preview = self._confirm(plan, [tasks, memory.get("task_id"), fingerprint], confirm)
        if preview:
            return preview
        self.db.execute("DELETE FROM work_memory WHERE generation=? AND conversation=?", (self.generation, cid))
        self.db.executemany("DELETE FROM tasks WHERE id=?", [(t["id"],) for t in tasks])
        for path in files:
            path.unlink()
        for folder in {path.parent for path in files}:
            if not any(folder.iterdir()):
                folder.rmdir()
        return dict(plan, preview=False, deleted=True)
