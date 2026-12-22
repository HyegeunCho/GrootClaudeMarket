"""Local, per-checkout task ledger. All transitions run under BEGIN IMMEDIATE."""

import contextlib
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import time
import unicodedata
from pathlib import Path

AGENTS = ("codex", "claude", "antigravity")
KINDS = ("implement", "review", "qa", "analysis")
RESULTS = ("done", "changes_requested", "blocked")
LEASE = 1800
DAY = 86400
NOTIFY_DELAY = 120
MAX_ATTEMPTS = 3
HIDDEN = ".agent-bridge"
CHATS = """CREATE TABLE IF NOT EXISTS chats(
 agent TEXT PRIMARY KEY, enabled INTEGER, nonce TEXT, session TEXT, phase TEXT,
 updated INTEGER, error TEXT, monitor_pid INTEGER)"""
REGISTRATION = """CREATE TABLE IF NOT EXISTS registration(
 id INTEGER PRIMARY KEY CHECK(id=1), active INTEGER NOT NULL, generation TEXT NOT NULL,
 claude_native INTEGER NOT NULL DEFAULT 0)"""
LISTENER = """CREATE TABLE IF NOT EXISTS claude_listener(
 id INTEGER PRIMARY KEY CHECK(id=1), session TEXT NOT NULL, state TEXT NOT NULL,
 waiter TEXT, updated INTEGER NOT NULL)"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(
 id INTEGER PRIMARY KEY CHECK(id=1), root TEXT, automatic INTEGER, writable INTEGER, cleaned INTEGER);
CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY, owner TEXT, request TEXT, files TEXT, builder TEXT, checks TEXT, notify TEXT,
 revision INTEGER, max_revisions INTEGER, snapshot TEXT, state TEXT, created INTEGER, updated INTEGER);
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY, task TEXT REFERENCES tasks(id) ON DELETE CASCADE, revision INTEGER,
 agent TEXT, kind TEXT, state TEXT, token TEXT, expires INTEGER, attempts INTEGER DEFAULT 0,
 notify_after INTEGER DEFAULT 0, result TEXT, finished INTEGER, error TEXT,
 UNIQUE(task, revision, agent, kind));
CREATE INDEX IF NOT EXISTS inbox ON jobs(agent,state,notify_after);
CREATE TABLE IF NOT EXISTS locks(
 path TEXT, job TEXT REFERENCES jobs(id) ON DELETE CASCADE, writing INTEGER, PRIMARY KEY(path,job));
CREATE TABLE IF NOT EXISTS presence(
 agent TEXT, channel TEXT, seen INTEGER, PRIMARY KEY(agent,channel));
"""


class RegistrationEnded(ValueError):
    """The owner retired the registration associated with this process."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def ident():
    return secrets.token_hex(12)


def projects_dir():
    home = Path(os.environ.get("AGENT_BRIDGE_HOME", Path.home() / HIDDEN)).expanduser()
    require(home.is_absolute(), "AGENT_BRIDGE_HOME must be absolute")
    return home / "projects"


def db_path(root):
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()
    return projects_dir() / key / "bridge.sqlite3"


def project_root(path):
    """Find the closest registration. Never cross a worktree or a disabled registration."""
    path = Path(path).resolve(strict=True)
    require(path.is_dir(), "Expected a workspace directory")
    for folder in (path, *path.parents):
        if db_path(folder).is_file():
            return folder
        if (folder / ".git").exists() or (folder / HIDDEN).exists():
            break
    raise ValueError("Unregistered workspace. Ask the user to run bridge.py init.")


def projects(fixed=None):
    """The existing path-keyed databases are the registry. Listing never runs recovery or cleanup."""
    result, invalid = [], []
    databases = [db_path(fixed)] if fixed else sorted(projects_dir().glob("*/bridge.sqlite3"))
    for db in databases:
        try:
            require(not db.is_symlink() and not db.parent.is_symlink(), "Unsafe registration")
            with contextlib.closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as con:
                con.row_factory = sqlite3.Row
                con.execute("BEGIN")
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if (
                    "registration" in tables
                    and con.execute("SELECT 1 FROM registration WHERE active=0").fetchone()
                ):
                    continue
                row = con.execute("SELECT root,automatic,writable FROM settings WHERE id=1").fetchone()
                require(row is not None, "Missing settings")
                root = Path(row["root"])
                require(root.is_absolute() and db_path(root) == db, "Mismatched registration")
                desktop = "chats" in tables and con.execute("SELECT 1 FROM chats WHERE enabled=1").fetchone()
                active = con.execute(
                    "SELECT DISTINCT agent FROM presence WHERE channel='worker' AND seen>? ORDER BY agent",
                    (int(time.time()) - 90,),
                )
                result.append(
                    {
                        "project": str(root),
                        "available": root.is_dir() and root.resolve() == root,
                        "automatic": bool(row["automatic"]),
                        "desktop": bool(desktop),
                        "allow_write": bool(row["writable"]),
                        "recent_workers": [r[0] for r in active],
                    }
                )
        except (ValueError, OSError, RuntimeError, sqlite3.Error, TypeError):
            invalid.append(db.parent.name)
    return {"projects": sorted(result, key=lambda item: item["project"]), "invalid": invalid}


def upgrade(con):
    for schema in (CHATS, REGISTRATION, LISTENER):
        con.execute(schema)
    # 1.0 and 1.1 databases represented active registrations.
    con.execute("INSERT OR IGNORE INTO registration(id,active,generation) VALUES(1,1,?)", (ident(),))


def register(root, automatic=False, writable=None, desktop=False, claude_native=False):
    require(not claude_native or desktop, "--claude-native requires --desktop")
    automatic = automatic or desktop
    root = Path(root).resolve(strict=True)
    require(root.is_dir() and root.parent != root and root != Path.home(), "Select a project folder")
    db = db_path(root)
    require(root not in db.resolve().parents, "Keep AGENT_BRIDGE_HOME outside the project")
    db.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    folder = root / HIDDEN
    require(not folder.is_symlink(), "Unsafe artifact directory")
    folder.mkdir(mode=0o700, exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        with ignore.open("x", encoding="utf8") as file:
            file.write("*\n")
    require(not ignore.is_symlink() and ignore.read_bytes().strip() == b"*", "Check .agent-bridge/.gitignore")
    with contextlib.closing(sqlite3.connect(db, timeout=10)) as con, con:
        con.executescript(SCHEMA)
        con.execute("BEGIN IMMEDIATE")
        upgrade(con)
        if writable is None:
            # A mode change or upgrade must not undo an existing read-only setting.
            previous = con.execute("SELECT writable FROM settings WHERE id=1").fetchone()
            writable = True if previous is None else bool(previous[0])
        con.execute("UPDATE registration SET active=1,claude_native=? WHERE id=1", (claude_native,))
        if not automatic:
            con.execute("DELETE FROM claude_listener")
            con.execute("DELETE FROM presence WHERE channel!='mcp'")
        for agent in AGENTS:
            con.execute(
                """INSERT INTO chats(agent,enabled,nonce,phase,updated) VALUES(?,?,?,'new',0)
                   ON CONFLICT(agent) DO UPDATE SET enabled=excluded.enabled,
                   monitor_pid=CASE WHEN excluded.enabled=1 THEN chats.monitor_pid END""",
                (agent, desktop, ident()),
            )
        if desktop:
            listener = con.execute("SELECT session,state FROM claude_listener").fetchone()
            if claude_native and not listener:
                con.execute("""UPDATE chats SET phase='awaiting_connection',error=NULL,monitor_pid=NULL
                               WHERE agent='claude'""")
            if listener:
                session, state = listener
                stored = con.execute("SELECT session FROM chats WHERE agent='claude'").fetchone()[0]
                require(
                    stored in (None, session), "Disconnect the old Claude dedicated chat before switching"
                )
                phase = "closed" if state in ("paused", "closed") else "ready"
                con.execute(
                    "UPDATE chats SET session=?,phase=?,updated=? WHERE agent='claude'",
                    (session, phase, int(time.time())),
                )
        con.execute(
            """INSERT INTO settings VALUES(1,?,?,?,0)
                       ON CONFLICT(id) DO UPDATE SET automatic=excluded.automatic,
                       writable=excluded.writable""",
            (str(root), automatic, writable),
        )
    return {
        "project": str(root),
        "automatic": automatic,
        "desktop": desktop,
        "writable": writable,
        "claude_native": claude_native,
        "database": str(db),
    }


def paths(root, files):
    require(isinstance(files, list) and 1 <= len(files) <= 64, "Provide 1–64 project-relative files")
    result = []
    for name in files:
        require(
            isinstance(name, str)
            and 0 < len(name) <= 512
            and not any(c in name for c in ("\\", ":", "\0", "\r", "\n")),
            "Invalid file path",
        )
        parts = name.split("/")
        require(all(p and not p.startswith(".") for p in parts), "Hidden or traversing paths are not allowed")
        path = root
        for part in parts:
            path /= part
            require(not path.is_symlink(), "Symlink in task scope")
            if path.is_dir():
                require(
                    not (path / ".git").exists() and not db_path(path).exists(),
                    "File belongs to another workspace",
                )
        require(path.resolve().is_relative_to(root), "Path outside project")
        require(not path.exists() or path.is_file(), "Use exact file names, not folders")
        result.append(name)
    require(len({lock_key(p) for p in result}) == len(result), "Duplicate file")
    return sorted(result)


def lock_key(name):
    return unicodedata.normalize("NFC", name).casefold()


def snapshot(root, files):
    digest = hashlib.sha256()
    for name in paths(root, files):
        path = root / name
        digest.update(name.encode() + b"\0")
        if not path.exists():
            digest.update(b"missing\0")
            continue
        require(path.stat().st_size <= 32 * 1024 * 1024, "File larger than 32 MiB")
        with path.open("rb") as source:
            h = hashlib.sha256()
            for chunk in iter(lambda: source.read(131072), b""):
                h.update(chunk)
        digest.update(b"file\0" + h.digest())
    return digest.hexdigest()


def current_snapshot(root, files):
    # A renamed, inaccessible or replaced input invalidates the review without trapping its lease.
    try:
        return snapshot(root, files)
    except (OSError, ValueError, RuntimeError):
        return None


class Store:
    def __init__(self, project, agent):
        require(agent in AGENTS, "Unknown agent")
        self.agent = agent
        self.root = Path(project).resolve(strict=True)
        db = db_path(self.root)
        require(db.is_file(), "Unregistered workspace. Ask the user to run bridge.py init.")
        self.db = sqlite3.connect(db, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA secure_delete=ON")
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                upgrade(self.db)
                registration = self.one("SELECT active,generation FROM registration WHERE id=1")
                if not registration["active"]:
                    raise RegistrationEnded("Unregistered workspace. Run bridge.py init to re-enable.")
                self.generation = registration["generation"]
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def run(self, method, **args):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.now = int(time.time())
            registration = self.one("SELECT active,generation,claude_native FROM registration WHERE id=1")
            self.native_only = bool(registration["claude_native"])
            if not registration["active"] or registration["generation"] != self.generation:
                raise RegistrationEnded("Project was unregistered. Restart this receiver.")
            self.config = self.one("SELECT * FROM settings WHERE id=1")
            require(self.config["root"] == str(self.root), "Project registration mismatch")
            self.recover()
            if self.now - self.config["cleaned"] >= DAY and method not in ("cleanup", "unregister"):
                self.cleanup()
            return getattr(self, method)(**args)

    def set_write_access(self, writable):
        require(type(writable) is bool, "Choose --read-only or --allow-write")
        self.db.execute("UPDATE settings SET writable=? WHERE id=1", (writable,))
        return {"project": str(self.root), "allow_write": writable}

    def unregister(self):
        require(
            not self.rows("SELECT 1 FROM jobs WHERE state='claimed' LIMIT 1"),
            "Wait for active jobs to finish before unregistering",
        )
        self.db.execute("UPDATE registration SET active=0,generation=?", (ident(),))
        self.db.execute("UPDATE settings SET automatic=0,writable=0")
        self.db.execute("UPDATE chats SET enabled=0,monitor_pid=NULL")
        self.db.execute("DELETE FROM claude_listener")
        self.db.execute("DELETE FROM presence")
        return {"project": str(self.root), "registered": False, "history_preserved": True}

    def one(self, query, *args):
        row = self.db.execute(query, args).fetchone()
        require(row is not None, "No matching record")
        return dict(row)

    def rows(self, query, *args):
        return [dict(r) for r in self.db.execute(query, args)]

    def artifact_dir(self, task):
        folder = self.root / HIDDEN
        sub = folder / task
        require(not folder.is_symlink() and not sub.is_symlink(), "Unsafe artifact path")
        require((folder / ".gitignore").read_bytes().strip() == b"*", "Git exclusion missing")
        return sub

    def export(self, task, name, content):
        # SQLite is authoritative. Never follow an existing file or overwrite user content.
        folder = self.artifact_dir(task)
        folder.mkdir(mode=0o700, exist_ok=True)
        with (folder / name).open("x", encoding="utf8") as f:
            f.write(content + "\n")

    def heartbeat(self, channel):
        self.db.execute(
            """INSERT INTO presence VALUES(?,?,?) ON CONFLICT(agent,channel)
                           DO UPDATE SET seen=excluded.seen WHERE seen<=excluded.seen-30""",
            (self.agent, channel, self.now),
        )

    def list_agents(self):
        listener = self.listener()
        if listener and listener["state"] == "waiting" and self.now - listener["updated"] >= 90:
            listener["state"] = "offline"
        return {
            "project": str(self.root),
            "claude_native": self.native_only,
            "claude_listener": listener,
            "automatic": bool(self.config["automatic"]),
            "desktop": bool(self.chat()),
            "chats": {
                r.pop("agent"): r
                for r in self.rows("SELECT agent,session,phase,updated,error FROM chats WHERE enabled=1")
            },
            "allow_write": bool(self.config["writable"]),
            "agents": {
                a: self.rows("SELECT channel,seen FROM presence WHERE agent=? AND seen>?", a, self.now - 90)
                for a in AGENTS
            },
        }

    def chat(self):
        rows = self.rows("SELECT * FROM chats WHERE agent=? AND enabled=1", self.agent)
        return rows[0] if self.config["automatic"] and rows else None

    def update_chat(self, nonce, phase=None, session=None, error=None):
        current = self.chat()
        require(current and current["nonce"] == nonce, "Desktop registration changed")
        require(not session or current["session"] in (None, session), "Unexpected conversation ID")
        self.db.execute(
            """UPDATE chats SET phase=coalesce(?,phase), session=coalesce(?,session),
               updated=?,error=? WHERE agent=?""",
            (phase, session, self.now, error, self.agent),
        )

    def reset_chat(self):
        require(self.chat() or (self.agent == "claude" and self.listener()), "No dedicated chat to reset")
        require(
            not self.rows("SELECT id FROM jobs WHERE agent=? AND state='claimed'", self.agent),
            "Wait for the active job to finish",
        )
        if self.agent == "claude":
            self.db.execute("DELETE FROM claude_listener")
            self.db.execute("DELETE FROM presence WHERE agent='claude' AND channel='worker'")
        self.db.execute(
            """UPDATE chats SET phase=?, session=NULL, nonce=?, updated=?, error=NULL,
               monitor_pid=NULL WHERE agent=?""",
            (
                "awaiting_connection" if self.agent == "claude" and self.native_only else "new",
                ident(),
                self.now,
                self.agent,
            ),
        )
        return {"reset": self.agent}

    def listener(self):
        rows = self.rows("SELECT session,state,updated FROM claude_listener")
        return rows[0] if rows else None

    def bind_claude(self, session, disconnect=False):
        require(self.agent == "claude" and self.config["automatic"], "Enable --auto or --desktop first")
        current = self.listener()
        chat = self.chat()
        if disconnect:
            require(current and current["session"] == session, "Only the connected session can disconnect")
        elif current and current["state"] != "paused":
            require(current["session"] == session, "Another Claude session is already connected")
        elif chat:
            require(
                chat["session"] in (None, session) and chat["phase"] != "creating",
                "Another dedicated chat exists. Check status before using reset-chat.",
            )
        self.db.execute(
            "INSERT OR REPLACE INTO claude_listener VALUES(1,?,?,NULL,?)",
            (session, "paused" if disconnect else "connected", self.now),
        )
        if chat:
            self.update_chat(chat["nonce"], session=session, phase="closed" if disconnect else "opening")
        self.db.execute("DELETE FROM presence WHERE agent='claude' AND channel='worker'")
        return self.listener()

    def arm_claude(self, session):
        current = self.listener()
        chat = self.chat()
        if not self.config["automatic"] or self.agent != "claude":
            return None
        if (
            not current
            and chat
            and chat["session"] == session
            and chat["phase"] in ("opening", "ready", "closed")
        ):
            # An existing 1.1 dedicated chat can use the native hooks when resumed.
            current = self.bind_claude(session)
        if not current or current["session"] != session or current["state"] == "paused":
            return None
        if chat:
            self.update_chat(chat["nonce"], session=session, phase="ready")
        waiter = ident()
        self.db.execute("UPDATE claude_listener SET state='waiting',waiter=?,updated=?", (waiter, self.now))
        return waiter

    def poll_claude(self, session, waiter):
        # A later Stop, session close, reset or unregister invalidates this waiter before it can dequeue.
        if not self.config["automatic"] or not self.rows(
            "SELECT 1 FROM claude_listener WHERE session=? AND waiter=? AND state='waiting'", session, waiter
        ):
            return {"stop": True}
        entry = self.next_notice(session=session if self.chat() else None, native=True)
        if entry:
            self.db.execute("UPDATE claude_listener SET state='notified',waiter=NULL,updated=?", (self.now,))
        else:
            self.db.execute(
                "UPDATE claude_listener SET updated=? WHERE updated<=?", (self.now, self.now - 30)
            )
        return {"entry": entry}

    def claude_lifecycle(self, session, pid, started):
        listener = self.listener()
        if listener and listener["session"] == session:
            if listener["state"] == "paused":
                return
            if not started:
                self.db.execute(
                    "UPDATE claude_listener SET state='closed',waiter=NULL,updated=?", (self.now,)
                )
                self.db.execute("DELETE FROM presence WHERE agent='claude' AND channel='worker'")
                if self.chat():
                    self.update_chat(self.chat()["nonce"], phase="closed")
            return
        chat = self.chat()
        if not chat or not session:
            return
        matches = chat["session"] == session
        if started and matches and chat["phase"] in ("opening", "ready", "closed"):
            self.db.execute("UPDATE chats SET monitor_pid=? WHERE agent='claude'", (pid,))
            self.update_chat(chat["nonce"], phase="opening")
        elif pid == chat["monitor_pid"] and ((started and not matches) or (not started and matches)):
            # A process may switch to another conversation without exiting.
            self.db.execute("UPDATE chats SET monitor_pid=NULL WHERE agent='claude'")
            self.update_chat(chat["nonce"], phase="closed")

    def task(self, task_id):
        task = self.one("SELECT * FROM tasks WHERE id=?", task_id)
        for key in ("files", "checks", "notify"):
            task[key] = json.loads(task[key])
        return task

    def enqueue(self, task, agent, kind):
        self.db.execute(
            """INSERT INTO jobs(id,task,revision,agent,kind,state)
                           VALUES(?,?,?,?,?,'queued')""",
            (ident(), task["id"], task["revision"], agent, kind),
        )

    def request_task(self, to, kind, request, files, reviewers=None, qa=None, max_revisions=0, notify=None):
        require(to in AGENTS and kind in KINDS, "Unknown agent or task kind")
        require(isinstance(request, str) and 0 < len(request.strip()) <= 12000, "Invalid request")
        require(type(max_revisions) is int and 0 <= max_revisions <= 3, "Choose 0–3 revisions")
        require(
            self.config["writable"] or (kind != "implement" and max_revisions == 0),
            "Project is read-only. Implementation and automatic revisions are disabled.",
        )
        checks = [] if kind == "implement" else [(to, kind)]
        for recipients, role in ((reviewers, "review"), (qa, "qa")):
            if recipients is not None:
                require(
                    isinstance(recipients, list) and all(a in AGENTS for a in recipients),
                    "Invalid recipients",
                )
                checks.extend((a, role) for a in recipients)
        require(len(checks) == len(set(checks)), "Duplicate assignment")
        notify = notify or []
        require(
            isinstance(notify, list) and all(a in AGENTS for a in notify), "Invalid notification recipients"
        )
        files = paths(self.root, files)
        key = ident()
        digest = snapshot(self.root, files)
        builder = to if kind == "implement" else self.agent
        self.db.execute(
            "INSERT INTO tasks VALUES(?,?,?,?,?,?,?,1,?,?,'running',?,?)",
            (
                key,
                self.agent,
                request,
                json.dumps(files),
                builder,
                json.dumps(checks),
                json.dumps(notify),
                max_revisions,
                digest,
                self.now,
                self.now,
            ),
        )
        task = self.task(key)
        if kind == "implement":
            self.enqueue(task, builder, kind)
        else:
            self.checks(task)
        self.export(key, "request.md", f"# {key}\n\n{request}\n\n" + "\n".join("- " + f for f in files))
        return self.get_status(key)

    def checks(self, task):
        if not task["checks"]:
            self.finish(task, "done")
        for agent, kind in task["checks"]:
            self.enqueue(task, agent, kind)

    def finish(self, task, state):
        key = task["id"]
        self.db.execute("UPDATE tasks SET state=?,updated=? WHERE id=?", (state, self.now, key))
        self.db.execute(
            """UPDATE jobs SET state='cancelled', token=NULL,expires=NULL
                           WHERE task=? AND state IN ('queued','claimed')""",
            (key,),
        )
        self.db.execute("DELETE FROM locks WHERE job IN (SELECT id FROM jobs WHERE task=?)", (key,))
        if state != "cancelled":
            for recipient in dict.fromkeys([task["owner"], *task["notify"]]):
                self.enqueue(task, recipient, "report")

    def revise(self, task):
        if task["revision"] > task["max_revisions"] or not self.config["writable"]:
            self.finish(task, "changes_requested")
            return
        task["revision"] += 1
        self.db.execute(
            "UPDATE tasks SET revision=?,updated=? WHERE id=?", (task["revision"], self.now, task["id"])
        )
        self.enqueue(task, task["builder"], "implement")

    def recover(self):
        for job in self.rows("SELECT * FROM jobs WHERE state='claimed' AND expires<=?", self.now):
            if job["kind"] == "implement":
                # Partial writes cannot safely be replayed on another session.
                self.finish(self.task(job["task"]), "interrupted")
            else:
                self.db.execute(
                    """UPDATE jobs SET state='queued',token=NULL,expires=NULL,
                                   notify_after=0,error='lease expired' WHERE id=?""",
                    (job["id"],),
                )
                self.db.execute("DELETE FROM locks WHERE job=?", (job["id"],))

    def get_status(self, task_id):
        task = self.task(task_id)
        jobs = self.rows(
            """SELECT id,agent,kind,revision,state,expires,attempts,error,finished
                            FROM jobs WHERE task=? ORDER BY rowid""",
            task_id,
        )
        return {k: task[k] for k in ("id", "state", "revision", "max_revisions", "snapshot", "owner")} | {
            "jobs": jobs
        }

    def get_context(self, task_id):
        status = self.get_status(task_id)
        task = self.task(task_id)
        for job in status["jobs"]:
            result = self.one("SELECT result FROM jobs WHERE id=?", job["id"])["result"]
            if result:
                job["result"] = json.loads(result)
        matches = task["snapshot"] == current_snapshot(self.root, task["files"])
        return {
            **status,
            "request": task["request"],
            "files": task["files"],
            "builder": task["builder"],
            "snapshot_matches": matches,
            "artifacts": f"{HIDDEN}/{task_id}/",
            "untrusted": True,
        }

    def check_inbox(self, task_id=None):
        self.heartbeat("mcp")
        return {
            "agent": self.agent,
            "jobs": self.rows(
                """SELECT id,task,kind,revision,state,expires,attempts,error
                FROM jobs WHERE agent=? AND state IN ('queued','claimed') AND (? IS NULL OR task=?)
                ORDER BY rowid LIMIT 50""",
                self.agent,
                task_id,
                task_id,
            ),
        }

    def available(self, task, job):
        if job["kind"] == "report":
            return True
        writing = job["kind"] == "implement"
        if writing and not self.config["writable"]:
            return False
        return not any(
            self.db.execute(
                "SELECT 1 FROM locks WHERE path=? AND (writing=1 OR ?)", (lock_key(p), writing)
            ).fetchone()
            for p in task["files"]
        )

    def claim_task(self, job_id):
        job = self.one("SELECT * FROM jobs WHERE id=? AND agent=? AND state='queued'", job_id, self.agent)
        task = self.task(job["task"])
        require(self.available(task, job), "File reserved or writing disabled")
        if job["kind"] != "report":
            if task["snapshot"] != current_snapshot(self.root, task["files"]):
                self.finish(task, "stale")
                return {"state": "stale", "task": task["id"]}
            self.db.executemany(
                "INSERT INTO locks VALUES(?,?,?)",
                [(lock_key(p), job_id, job["kind"] == "implement") for p in task["files"]],
            )
        token = secrets.token_hex(16)
        self.db.execute(
            "UPDATE jobs SET state='claimed',token=?,expires=?,error=NULL WHERE id=?",
            (token, self.now + LEASE, job_id),
        )
        return {
            "job_id": job_id,
            "kind": job["kind"],
            "token": token,
            "expires": self.now + LEASE,
            "context": self.get_context(task["id"]),
        }

    def active(self, job_id, token):
        return self.one(
            "SELECT * FROM jobs WHERE id=? AND token=? AND state='claimed' AND agent=?",
            job_id,
            token,
            self.agent,
        )

    def renew_task(self, job_id, token):
        self.active(job_id, token)
        self.db.execute("UPDATE jobs SET expires=? WHERE id=?", (self.now + LEASE, job_id))
        return {"expires": self.now + LEASE}

    def submit_result(self, job_id, token, status, summary, evidence=""):
        job = self.active(job_id, token)
        task = self.task(job["task"])
        role = job["kind"]
        require(
            status in RESULTS
            and isinstance(summary, str)
            and 0 < len(summary.strip()) <= 4000
            and isinstance(evidence, str)
            and len(evidence) <= 4000,
            "Invalid result",
        )
        if role == "report":
            require(status == "done", "A report only needs acknowledgement")
        if role == "implement":
            require(status != "changes_requested", "Use blocked for an incomplete implementation")
        if role in ("qa", "review") and status != "blocked":
            require(evidence.strip(), "Provide review or test evidence")
        result = json.dumps({"status": status, "summary": summary, "evidence": evidence}, ensure_ascii=False)
        self.db.execute(
            """UPDATE jobs SET state=?,result=?,finished=?,token=NULL,expires=NULL
                           WHERE id=?""",
            (status, result, self.now, job_id),
        )
        self.db.execute("DELETE FROM locks WHERE job=?", (job_id,))
        self.db.execute("UPDATE tasks SET updated=? WHERE id=?", (self.now, task["id"]))
        if role == "report":
            return self.get_status(task["id"])
        self.export(
            task["id"],
            f"v{job['revision']}-{role}-{self.agent}-{job_id}.md",
            f"# {role} · {status}\n\n{summary}\n\n{evidence}",
        )
        current = current_snapshot(self.root, task["files"])
        if not current or (role != "implement" and current != task["snapshot"]):
            self.finish(task, "stale")
        elif status == "blocked":
            self.finish(task, "blocked")
        elif role == "implement":
            self.db.execute("UPDATE tasks SET snapshot=? WHERE id=?", (current, task["id"]))
            self.checks(task)
        else:
            pending = {
                j["state"]
                for j in self.rows(
                    "SELECT state FROM jobs WHERE task=? AND revision=?", task["id"], task["revision"]
                )
            }
            if not pending.intersection(("queued", "claimed")):
                if "changes_requested" in pending:
                    self.revise(task)
                else:
                    self.finish(task, "done")
        return self.get_status(task["id"])

    def request_revision(self, job_id, token, summary, evidence):
        return self.submit_result(job_id, token, "changes_requested", summary, evidence)

    def cancel_task(self, task_id):
        task = self.task(task_id)
        require(
            task["owner"] == self.agent and task["state"] == "running",
            "Only the sender may cancel active work",
        )
        require(
            not self.db.execute(
                "SELECT 1 FROM jobs WHERE task=? AND kind='implement' AND state='claimed'", (task_id,)
            ).fetchone(),
            "An active writer must stop before cancellation",
        )
        self.finish(task, "cancelled")
        return self.get_status(task_id)

    def next_notice(self, include_reports=True, session=None, monitor_pid=None, native=False):
        if not self.config["automatic"]:
            return None
        if self.agent == "claude" and self.listener() and not native:
            return None
        chat = self.chat()
        if chat:
            if self.agent == "claude" and not session and monitor_pid and monitor_pid == chat["monitor_pid"]:
                session = chat["session"]
            if not session or session != chat["session"] or chat["phase"] not in ("opening", "ready"):
                return None
            if self.agent == "claude" and (chat["phase"] != "ready" or self.now - chat["updated"] >= 30):
                self.update_chat(chat["nonce"], phase="ready")
        elif session or monitor_pid:
            return None
        self.heartbeat("worker")
        if (chat or native) and self.rows(
            """SELECT id FROM jobs WHERE agent=? AND (state='claimed'
                    OR (state='queued' AND notify_after>?)) LIMIT 1""",
            self.agent,
            self.now,
        ):
            return None
        for job in self.rows(
            """SELECT * FROM jobs WHERE state='queued' AND agent=?
                                AND notify_after<=? AND attempts<? ORDER BY rowid""",
            self.agent,
            self.now,
            MAX_ATTEMPTS,
        ):
            if not include_reports and job["kind"] == "report":
                continue
            task = self.task(job["task"])
            if not self.available(task, job):
                continue
            self.db.execute(
                """UPDATE jobs SET attempts=attempts+1,notify_after=?,error=NULL WHERE id=?""",
                (self.now + NOTIFY_DELAY, job["id"]),
            )
            return {"job": job["id"], "task": job["task"], "kind": job["kind"]}
        return None

    def delivery_error(self, job_id, message):
        self.db.execute(
            "UPDATE jobs SET error=? WHERE id=? AND state='queued' AND agent=?",
            (message[:300], job_id, self.agent),
        )

    def report_failed(self, job_id, token):
        require(self.active(job_id, token)["kind"] == "report", "Expected a report")
        self.db.execute("UPDATE jobs SET state='queued',token=NULL,expires=NULL WHERE id=?", (job_id,))

    def retry(self, job_id):
        changed = self.db.execute(
            """UPDATE jobs SET attempts=0,notify_after=0,error=NULL
                                     WHERE id=? AND state='queued'""",
            (job_id,),
        )
        require(changed.rowcount, "Only a queued job can be re-notified")
        return {"queued": job_id}

    def cleanup(self):
        expired = []
        for row in self.rows("""SELECT id,updated,state FROM tasks WHERE state!='running'
                              AND NOT EXISTS (SELECT 1 FROM jobs WHERE task=tasks.id AND state='claimed')"""):
            age = self.now - row["updated"]
            folder = self.artifact_dir(row["id"])
            if age >= 3 * DAY:
                media = folder / "media"
                if media.is_dir() and not media.is_symlink():
                    shutil.rmtree(media)
            if age >= (7 if row["state"] == "done" else 14) * DAY:
                if folder.exists():
                    shutil.rmtree(folder)
                self.db.execute("DELETE FROM tasks WHERE id=?", (row["id"],))
                expired.append(row["id"])
        self.db.execute("UPDATE settings SET cleaned=?", (self.now,))
        return {"deleted": expired}
