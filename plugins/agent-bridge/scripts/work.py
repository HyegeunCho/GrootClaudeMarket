"""Durable chat work, progress and checkpoints. Called inside Store transactions."""

import json
import secrets

from continuity import Continuity, SCHEMAS as MEMORY_SCHEMAS


SCHEMAS = (
    *MEMORY_SCHEMAS,
    """CREATE TABLE IF NOT EXISTS work_access(
       task TEXT REFERENCES tasks(id) ON DELETE CASCADE, agent TEXT, PRIMARY KEY(task,agent))""",
    """CREATE TABLE IF NOT EXISTS work_events(
       seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT REFERENCES tasks(id) ON DELETE CASCADE,
       job TEXT, at INTEGER, event TEXT, detail TEXT)""",
    "CREATE INDEX IF NOT EXISTS events_by_task ON work_events(task,seq)",
    """CREATE TABLE IF NOT EXISTS work_notes(
       task TEXT REFERENCES tasks(id) ON DELETE CASCADE, author TEXT, at INTEGER, kind TEXT, body TEXT, job TEXT)""",
    "CREATE INDEX IF NOT EXISTS notes_by_task ON work_notes(task)",
    """CREATE TABLE IF NOT EXISTS work_hold(
       task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE, checkpoint_id TEXT,
       target TEXT, question TEXT, snapshot TEXT, job TEXT)""",
)
HELD = ("paused", "waiting_user", "waiting_approval")
# Access is local to the registered project and generation. A new app must explicitly open a group.
VISIBLE = """c.generation=? AND (t.owner=? OR EXISTS(
             SELECT 1 FROM work_access a WHERE a.task=t.id AND a.agent=?))"""


def check(ok, message):
    if not ok:
        raise ValueError(message)


class Work(Continuity):
    def visible_args(self):
        return self.generation, self.agent, self.agent

    def work_task(self, task_id):
        self.one("""SELECT t.id FROM tasks t JOIN chat_tasks c ON c.task=t.id
                    WHERE t.id=? AND """ + VISIBLE, task_id, *self.visible_args())
        return self.task(task_id)

    def list_work(self, limit=30, query=""):
        # No execution, claim or transfer when browsing recent work.
        rows = self.rows("""SELECT c.group_id,c.label,t.id AS task_id,t.owner,t.state,t.updated,
                            substr(t.request,1,120) AS title,p.conversation AS conversation_id,
                            EXISTS(SELECT 1 FROM work_notes n WHERE n.task=t.id AND n.kind='checkpoint') AS saved
                            FROM tasks t JOIN chat_tasks c ON c.task=t.id JOIN request_policy p ON p.task=t.id
                            WHERE c.generation=? AND (?='' OR instr(lower(t.request),lower(?)) OR
                            instr(c.group_id,?) OR instr(t.id,?) OR EXISTS(
                            SELECT 1 FROM work_notes m WHERE m.task=t.id AND m.kind='checkpoint'
                            AND instr(lower(m.body),lower(?))))
                            ORDER BY t.updated DESC,t.rowid DESC LIMIT ?""",
                         self.generation, query, query, query, query, query, limit)
        found = {r["task_id"] for r in rows}
        for row in self.find_memories(query, limit):
            if row["task_id"] in found:
                continue
            memory = json.loads(row.pop("summary"))
            row["title"] = (memory.get("goal") or memory.get("first_result") or row["state"])[:120]
            row["archived"] = bool(row["archived"])
            rows.append(row)
        rows.sort(key=lambda r: r["updated"], reverse=True)
        return {"project": str(self.root), "tasks": rows[:limit], "untrusted": True}

    def open_work(self, group_id):
        rows = self.rows("SELECT task FROM chat_tasks WHERE group_id=? AND generation=?", group_id, self.generation)
        if not rows:
            return self.archived_work(group_id)
        for row in rows:
            task = self.task(row["task"])
            if task.get("scope") == "project":
                self.grant_memory(task["conversation_id"], self.agent)
        self.db.executemany("INSERT OR IGNORE INTO work_access VALUES(?,?)",
                            [(r["task"], self.agent) for r in rows])
        return self.get_group_status(group_id, results=True)

    def event(self, task, event, job=None, **detail):
        self.db.execute("INSERT INTO work_events(task,job,at,event,detail) VALUES(?,?,?,?,?)",
                        (task, job, self.now, event, json.dumps(detail, ensure_ascii=False)))

    def record_progress(self, job_id, token, event, detail):
        from store import LEASE
        job = self.active(job_id, token)
        if event == "heartbeat":
            # Long jobs renew their lease. Keep the latest heartbeat only.
            self.db.execute("UPDATE jobs SET expires=? WHERE id=?", (self.now + LEASE, job_id))
            self.db.execute("DELETE FROM work_events WHERE task=? AND job=? AND event='heartbeat'", (job["task"], job_id))
        self.event(job["task"], event, job_id, **detail)

    def get_events(self, group_id, after=0, limit=50):
        self.group_rows(group_id)
        rows = self.rows("""SELECT e.seq,e.at,e.task AS task_id,c.label,e.job AS job_id,j.agent,
                            e.event,e.detail FROM work_events e JOIN chat_tasks c ON c.task=e.task
                            LEFT JOIN jobs j ON j.id=e.job
                            WHERE c.group_id=? AND c.generation=? AND e.seq>? ORDER BY e.seq LIMIT ?""",
                         group_id, self.generation, after, limit + 1)
        events = [dict(r, detail=json.loads(r["detail"])) for r in rows[:limit]]
        return {"group_id": group_id, "events": events, "more": len(rows) > limit,
                "cursor": events[-1]["seq"] if events else after,
                "state": self.get_group_status(group_id)["state"]}

    def get_changes(self, task_id):
        self.work_task(task_id)
        rows = self.rows("""SELECT seq,at,job,detail FROM work_events
                            WHERE task=? AND event='files' ORDER BY seq""", task_id)
        return {"task_id": task_id, "observations": [dict(r, detail=json.loads(r["detail"])) for r in rows[-20:]],
                "earlier_omitted": len(rows) > 20, "attribution": "workspace observations only"}

    def work_state(self, task):
        key = task["id"]
        rows = self.rows("SELECT group_id,label FROM chat_tasks WHERE task=?", key)
        if not rows:
            return {}
        hold = self.rows("SELECT checkpoint_id,target,question,job AS job_id FROM work_hold WHERE task=?", key)
        last = self.rows("SELECT seq,at,event,detail FROM work_events WHERE task=? ORDER BY seq DESC LIMIT 1", key)
        progress = dict(last[0], detail=json.loads(last[0]["detail"])) if last else None
        return {**rows[0], "created": task["created"], "updated": task["updated"],
                "elapsed_seconds": max(0, (self.now if task["state"] == "running" else task["updated"]) - task["created"]),
                "progress": progress, "control": hold[0] if hold else None}

    def note(self, task_id, kind, body, job=None):
        check(isinstance(body, str) and body.strip() and len(body) <= 4000, "Invalid checkpoint or instruction")
        self.db.execute("INSERT INTO work_notes VALUES(?,?,?,?,?,?)", (task_id, self.agent, self.now, kind, body, job))
        self.db.execute("UPDATE tasks SET updated=? WHERE id=?", (self.now, task_id))
        self.event(task_id, kind)

    def checkpoint(self, task_id, summary):
        self.work_task(task_id)
        self.note(task_id, "checkpoint", summary)
        return self.get_context(task_id)

    def work_context(self, task):
        # Never forward a different task's notes into a file-limited request.
        key = task["id"]
        notes = self.rows("""SELECT n.task,n.author,n.at,n.kind,n.body,n.job AS job_id FROM work_notes n
                            JOIN request_policy p ON p.task=n.task JOIN chat_tasks c ON c.task=n.task
                            WHERE c.generation=? AND (n.task=? OR
                            (?='project' AND p.conversation=? AND p.scope='project' AND
                             n.kind='checkpoint' AND c.rowid<(SELECT rowid FROM chat_tasks WHERE task=?)
                             AND (EXISTS(SELECT 1 FROM tasks t WHERE t.id=n.task AND t.owner=?)
                             OR EXISTS(SELECT 1 FROM work_access a WHERE a.task=n.task AND a.agent=?))))
                            ORDER BY n.rowid DESC LIMIT 8""",
                          self.generation, key, task["scope"], task["conversation_id"], key, task["owner"], task["owner"])
        changes = self.rows("""SELECT detail FROM work_events WHERE task=? AND event='files'
                              ORDER BY seq DESC LIMIT 3""", key)
        work = {"notes": list(reversed(notes)), "recent_changes": [json.loads(r["detail"]) for r in changes]}
        if task["scope"] == "project":
            cid = task["conversation_id"]
            work["memory"] = self.memory_for(cid) if self.memory_allowed(cid, task["owner"]) else {}
        return work

    def hold(self, task, target, question="", job=None):
        key = task["id"]
        check(task["state"] == "running" and not task.get("stop_requested"), "Task already stopping or settled")
        self.db.execute("INSERT INTO work_hold VALUES(?,?,?,?,NULL,?)",
                        (key, secrets.token_hex(12), target, question, job))
        self.db.execute("UPDATE request_policy SET stopping=1 WHERE task=?", (key,))
        self.event(key, "stopping", target=target)
        self.settle_hold(task)

    def settle_hold(self, task):
        from store import current_snapshot
        key = task["id"]
        if self.rows("SELECT id FROM jobs WHERE task=? AND state='claimed'", key):
            return
        target = self.one("SELECT target FROM work_hold WHERE task=?", key)["target"]
        try:
            digest = current_snapshot(self.root, task)
        except (OSError, ValueError):
            digest = None
        self.db.execute("UPDATE work_hold SET snapshot=? WHERE task=?", (digest, key))
        self.db.execute("UPDATE tasks SET state=?,updated=? WHERE id=?", (target, self.now, key))
        self.db.execute("UPDATE request_policy SET stopping=0 WHERE task=?", (key,))
        self.event(key, target)

    def ask(self, task, job, status, summary, evidence):
        """Turn a worker's question into a hold for the user."""
        key = task["id"]
        if (status not in ("needs_input", "needs_approval") or task.get("stop_requested")
                or not self.rows("SELECT 1 FROM chat_tasks WHERE task=?", key)):
            return False
        check(isinstance(summary, str) and 0 < len(summary.strip()) <= 4000, "Missing question")
        self.hold(task, "waiting_user" if status == "needs_input" else "waiting_approval", summary, job["id"])
        self.note(key, "question", summary, job["id"])
        if evidence:
            self.note(key, "partial", evidence, job["id"])
        self.hold_job(task, job)
        return True

    def hold_job(self, task, job, details=None):
        """Release a stopped job. Keep a result that was already complete, so that resuming can apply it."""
        self.db.execute("UPDATE jobs SET state='held',token=NULL,expires=NULL,result=? WHERE id=?",
                        (json.dumps(details, ensure_ascii=False) if details else None, job["id"]))
        self.db.execute("DELETE FROM locks WHERE job=?", (job["id"],))
        self.event(task["id"], "stopped", job["id"], **({"finished": True} if details else {}))
        self.settle_hold(task)

    def pause_task(self, task_id):
        self.hold(self.work_task(task_id), "paused")
        return self.get_status(task_id)

    def steer_task(self, task_id, instruction):
        task = self.work_task(task_id)
        if task["state"] == "running":
            self.hold(task, "paused")
        else:
            check(task["state"] in HELD, "Only live or paused work can be steered")
            self.db.execute("UPDATE work_hold SET checkpoint_id=? WHERE task=?", (secrets.token_hex(12), task_id))
        self.note(task_id, "steering", instruction)
        return self.get_status(task_id)

    def resume_task(self, task_id, checkpoint_id, model=None, effort=None, *, action="paused", answer=None):
        from store import current_snapshot, normalize_profile, can_write
        task = self.work_task(task_id)
        hold = self.one("SELECT * FROM work_hold WHERE task=? AND checkpoint_id=?", task_id, checkpoint_id)
        check(task["state"] == hold["target"] == action, "Wait for the stop or use the matching decision tool")
        check(hold["snapshot"] and hold["snapshot"] == current_snapshot(self.root, task),
              "Files changed after checkpoint. Inspect changes and start a follow-up.")
        png = self.one("SELECT png_output FROM chat_tasks WHERE task=?", task_id)["png_output"]
        jobs = self.rows("SELECT * FROM jobs WHERE task=? AND state IN ('queued','held')", task_id)
        check(jobs, "Nothing to resume")
        override = {k: v for k, v in (("model", model), ("effort", effort)) if v is not None}
        check(not override or len(jobs) == 1, "Use separate assignments to override multiple stages")
        assignments = json.loads(self.one("SELECT assignments FROM request_policy WHERE task=?", task_id)["assignments"])
        # A finished step only runs again when the user changed the instruction, model or effort.
        steered = self.rows("""SELECT 1 FROM work_events WHERE task=? AND event='steering' AND seq>
                               (SELECT max(seq) FROM work_events WHERE task=? AND event='stopping')""", task_id, task_id)
        finished = [job for job in jobs if job["result"] and not steered and not override]
        for job in jobs:
            if job in finished:
                continue
            profile = assignments[job["kind"]][job["agent"]]
            check(self.config["writable"] or not can_write({**job, **profile}), "Project is read-only")
            check(not (png and job["kind"] == "implement" and (self.root / png).exists()),
                  "Inspect the existing PNG before requesting a new file")
            profile.update(normalize_profile(job["agent"], override))
        if answer is not None:
            self.note(task_id, "answer" if action == "waiting_user" else "approval", answer, hold["job"])
        self.db.execute("UPDATE request_policy SET assignments=?,stopping=0 WHERE task=?",
                        (json.dumps(assignments), task_id))
        for job in jobs:
            if job["result"] and job not in finished:
                old = json.loads(job["result"])
                self.note(task_id, "partial", (old["summary"] + "\n" + old["evidence"])[:4000], job["id"])
            if job not in finished:
                self.db.execute("UPDATE jobs SET state='queued',result=NULL WHERE id=?", (job["id"],))
        self.db.execute("DELETE FROM work_hold WHERE task=?", (task_id,))
        self.db.execute("UPDATE tasks SET state='running',snapshot=?,updated=? WHERE id=?",
                        (hold["snapshot"], self.now, task_id))
        self.event(task_id, "resumed")
        for job in finished:
            self.settle(self.task(task_id), job, json.loads(job["result"]))
        return self.get_status(task_id)

    def respond_task(self, task_id, checkpoint_id, answer):
        return self.resume_task(task_id, checkpoint_id, action="waiting_user", answer=answer)

    def approve_task(self, task_id, checkpoint_id, decision):
        if decision == "reject":
            task = self.work_task(task_id)
            self.one("SELECT task FROM work_hold WHERE task=? AND target='waiting_approval' AND checkpoint_id=?",
                     task_id, checkpoint_id)
            check(task["state"] == "waiting_approval", "Not waiting for approval")
            self.note(task_id, "rejection", "Rejected")
            self.finish(task, "cancelled")
            return self.get_status(task_id)
        check(decision == "approve", "Invalid decision")
        return self.resume_task(task_id, checkpoint_id, action="waiting_approval",
                                answer="Approved only the pending step within existing scope and permissions.")
