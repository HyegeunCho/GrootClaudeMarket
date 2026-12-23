"""Local, per-checkout task ledger. All transitions run under BEGIN IMMEDIATE."""

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
import unicodedata
from pathlib import Path

AGENTS = ("codex", "claude", "antigravity")
GAMEOPS = "gameops"
SENDER_TOOLS = frozenset((
    "resolve_project", "list_agents", "request_task", "get_status", "get_context",
    "wait_for_result", "cancel_task", "find_request",
))
ANSWER_LIMIT = 256 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SCREEN_LIMIT = 12 * 1024 * 1024
ART_LIMIT = 18_000_000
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
OPTIONS = """CREATE TABLE IF NOT EXISTS request_options(
 task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 client_id TEXT UNIQUE, input_snapshot TEXT, agent TEXT, kind TEXT, profiles TEXT NOT NULL)"""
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
    for schema in (CHATS, REGISTRATION, LISTENER, OPTIONS):
        con.execute(schema)
    # 1.0 and 1.1 databases represented active registrations.
    con.execute("INSERT OR IGNORE INTO registration(id,active,generation) VALUES(1,1,?)", (ident(),))


def register(root, automatic=False, writable=None, desktop=False, claude_native=False):
    """automatic=None keeps the receiver mode of an existing registration."""
    keep = automatic is None
    require(not keep or not (desktop or claude_native), "Choose a receiver mode or keep the current one")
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
        if keep:
            # unregister already cleared these, so only a live registration has a mode to keep.
            row = con.execute("SELECT automatic FROM settings WHERE id=1").fetchone()
            automatic = bool(row and row[0])
            desktop = automatic and bool(con.execute("SELECT 1 FROM chats WHERE enabled=1").fetchone())
            claude_native = desktop and bool(
                con.execute("SELECT claude_native FROM registration WHERE id=1").fetchone()[0]
            )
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


def paths(root, files, *, project_ref=None):
    low, high = (0 if project_ref == "discover" else 1), (256 if project_ref else 64)
    require(isinstance(files, list) and low <= len(files) <= high, "Invalid number of project-relative files")
    result = []
    for name in files:
        require(
            isinstance(name, str)
            and 0 < len(name) <= 512
            and not any(c in name for c in ("\\", ":", "\0", "\r", "\n")),
            "Invalid file path",
        )
        parts = name.split("/")
        # Only the host-created review view is visible under the private artifact tree.
        view = (project_ref == "files" and len(parts) >= 3 and parts[0] == HIDDEN
                and re.fullmatch(r"proposal-[0-9a-f]{32}", parts[1]))
        require(all(p and not p.startswith(".") for p in parts[1 if view else 0:]),
                "Hidden or traversing paths are not allowed")
        path = root
        for part in parts:
            path /= part
            require(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)(), "Symlink in task scope")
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


def snapshot(root, files, *, gameops=False, project_ref=None):
    digest = hashlib.sha256()
    names = paths(root, files, project_ref=project_ref)
    if gameops and not project_ref and names[-1].endswith(".png"):
        # A media exchange may contain only its declared inputs and one optional output.
        folder = (root / names[0]).parent
        require(all(f.relative_to(root).as_posix() in names for f in folder.iterdir()),
                "Unexpected file in GameOps media folder")
    for name in names:
        path = root / name
        digest.update(name.encode() + b"\0")
        if not path.exists():
            digest.update(b"missing\0")
            continue
        stat = path.stat()
        require(not gameops or stat.st_nlink == 1, "Linked GameOps file")
        require(stat.st_size <= 32 * 1024 * 1024, "File larger than 32 MiB")
        with path.open("rb") as source:
            h = hashlib.sha256()
            for chunk in iter(lambda: source.read(131072), b""):
                h.update(chunk)
        digest.update(b"file\0" + h.digest())
    return digest.hexdigest()


def current_snapshot(root, task, *, source_only=False):
    # A renamed, inaccessible or replaced input invalidates the review without trapping its lease.
    try:
        files = task["files"][:1] if source_only else task["files"]
        return snapshot(root, files, gameops=task["owner"] == GAMEOPS, project_ref=task.get("project_ref"))
    except (OSError, ValueError, RuntimeError):
        return None


def check_json_object(value):
    def invalid_constant(_):
        raise ValueError("Invalid JSON number")

    try:
        parsed = json.loads(value, parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        raise ValueError("Expected a GameOps JSON object") from None
    require(isinstance(parsed, dict), "Expected a GameOps JSON object")


def check_png(path, limit):
    require(path.is_file() and not path.is_symlink(), "Expected a GameOps PNG file")
    stat = path.stat()
    require(stat.st_nlink == 1 and len(PNG_SIGNATURE) < stat.st_size <= limit,
            "Linked or invalid GameOps PNG size")
    with path.open("rb") as stream:
        require(stream.read(len(PNG_SIGNATURE)) == PNG_SIGNATURE, "Invalid GameOps PNG signature")


def gameops_input(root, client_id, kind, files):
    require(isinstance(client_id, str) and re.fullmatch("[a-f0-9]{32}", client_id), "Invalid client_id")
    source = client_id + "/input.md"
    inputs = [source]
    if kind == "qa":
        require(len(files) <= 25, "GameOps accepts at most 24 screenshots")
        inputs.extend(f"{client_id}/screen-{i:03}.png" for i in range(len(files) - 1))
    scope = inputs.copy()
    if kind == "implement":
        output = client_id + "/result.png"
        scope.append(output if files[-1] == output else client_id + "/result.json")
    require(files == scope, "Unexpected GameOps file scope")
    path = root / source
    require(path.is_file() and path.stat().st_nlink == 1, "Expected a private GameOps input.md")
    for screen in inputs[1:]:
        check_png(root / screen, SCREEN_LIMIT)
    return snapshot(root, inputs, gameops=True)


def codex_profiles(profiles):
    """Accept legacy session hints without persisting, comparing or exposing them."""
    require(isinstance(profiles, dict) and profiles.keys() <= set(AGENTS), "Unknown profile")
    for name in ("claude", "antigravity"):
        if name in profiles:
            item = profiles[name]
            require(isinstance(item, dict) and item.keys() <= {"model", "effort"}, "Unknown profile field")
    return {"codex": profiles["codex"]} if "codex" in profiles else {}


class Store:
    def __init__(self, project, agent):
        require(agent in (*AGENTS, GAMEOPS), "Unknown agent")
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
        require(self.agent != GAMEOPS or method in SENDER_TOOLS, "GameOps is sender-only")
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
        changed = self.db.execute(
            """INSERT INTO presence VALUES(?,?,?) ON CONFLICT(agent,channel)
                           DO UPDATE SET seen=excluded.seen WHERE seen<=excluded.seen-30""",
            (self.agent, channel, self.now),
        )
        # Old receivers write only 'worker'. Pair the capability with that exact heartbeat,
        # without changing the three-column format used by older installations.
        if channel == "worker" and changed.rowcount:
            self.db.execute("INSERT OR REPLACE INTO presence VALUES(?, 'worker-v1', ?)", (self.agent, self.now))
            self.db.execute("INSERT OR REPLACE INTO presence VALUES(?, 'worker-project', ?)", (self.agent, self.now))

    def list_agents(self):
        listener = self.listener()
        if listener and listener["state"] == "waiting" and self.now - listener["updated"] >= 90:
            listener["state"] = "offline"
        chats = {
            r.pop("agent"): r
            for r in self.rows("SELECT agent,session,phase,updated,error FROM chats WHERE enabled=1")
        }
        return {
            "project": str(self.root),
            "gameops_protocol": 1,
            "project_protocol": 1,
            "claude_native": self.native_only,
            "claude_listener": listener,
            "automatic": bool(self.config["automatic"]),
            "desktop": bool(self.config["automatic"] and chats),
            "chats": chats,
            "allow_write": bool(self.config["writable"]),
            "agents": {
                a: self.rows(
                    """SELECT p.channel,p.seen,EXISTS(
                           SELECT 1 FROM presence v WHERE p.channel='worker' AND v.agent=p.agent
                           AND v.channel='worker-v1' AND v.seen=p.seen) AS gameops_protocol,
                           EXISTS(SELECT 1 FROM presence v WHERE p.channel='worker' AND v.agent=p.agent
                           AND v.channel='worker-project' AND v.seen=p.seen) AS project_protocol
                       FROM presence p WHERE p.agent=? AND p.seen>? AND p.channel NOT IN ('worker-v1','worker-project')""",
                    a, self.now - 90,
                )
                for a in AGENTS
            },
        }

    def job_profile(self, job):
        if job["agent"] != "codex" or job["kind"] == "report":
            return {}
        rows = self.rows("SELECT profiles FROM request_options WHERE task=?", job["task"])
        return json.loads(rows[0]["profiles"]).get("codex", {}) if rows else {}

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

    def replaceable(self, listener):
        """A closed or silent conversation can be replaced, but never one that still holds work."""
        if self.rows("SELECT 1 FROM jobs WHERE agent='claude' AND state='claimed' LIMIT 1"):
            return False
        # A notified conversation may be waiting for an approval, so allow it more time.
        limit = 600 if listener["state"] == "notified" else 90
        return listener["state"] in ("paused", "closed") or self.now - listener["updated"] >= limit

    def claude_vacant(self, session):
        """Whether an earlier connection ended and this new conversation could take it over."""
        listener = self.listener()
        return bool(
            self.config["automatic"]
            and listener
            and listener["session"] != session
            and listener["state"] != "paused"
            and self.replaceable(listener)
        )

    def bind_claude(self, session, disconnect=False):
        require(self.agent == "claude" and self.config["automatic"], "Enable --auto or --desktop first")
        current = self.listener()
        chat = self.chat()
        if disconnect:
            require(current and current["session"] == session, "Only the connected session can disconnect")
        elif current:
            if current["session"] != session:
                require(
                    self.replaceable(current),
                    "다른 Claude 대화가 연결돼 있습니다. 그 대화의 업무가 끝난 뒤 "
                    "agent-bridge disconnect를 보내거나 대화를 닫고 다시 연결하세요.",
                )
                if chat:
                    # The new nonce and session retire the previous conversation for good.
                    self.db.execute(
                        """UPDATE chats SET session=NULL,nonce=?,phase='new',monitor_pid=NULL
                           WHERE agent='claude'""",
                        (ident(),),
                    )
                    chat = self.chat()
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
        if task["owner"] == GAMEOPS:
            stamp = self.one("SELECT input_snapshot FROM request_options WHERE task=?", task_id)["input_snapshot"]
            if stamp and stamp.startswith("project:"):
                task["project_ref"] = stamp.split(":")[1]
        return task

    def enqueue(self, task, agent, kind):
        self.db.execute(
            """INSERT INTO jobs(id,task,revision,agent,kind,state)
                           VALUES(?,?,?,?,?,'queued')""",
            (ident(), task["id"], task["revision"], agent, kind),
        )

    def request_task(
        self, to, kind, request, files, reviewers=None, qa=None, max_revisions=0, notify=None,
        client_id=None, model=None, effort=None, profiles=None, project_ref=None,
    ):
        require(to in AGENTS and kind in KINDS, "Unknown agent or task kind")
        if project_ref is not None:
            require(self.agent == GAMEOPS and project_ref in ("files", "discover")
                    and kind in ("analysis", "review", "qa"), "Project references are read-only GameOps jobs")
        require(isinstance(request, str) and 0 < len(request.strip()) <= (131072 if project_ref else 12000),
                "Invalid request")
        require(type(max_revisions) is int and 0 <= max_revisions <= 3, "Choose 0–3 revisions")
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
        ordered = paths(self.root, files, project_ref=project_ref)
        if self.agent == GAMEOPS and not project_ref and ordered[-1].endswith(".png"):
            require(ordered == files, "GameOps media files must be in sequence")
        files = ordered
        builder = to if kind == "implement" else self.agent
        eligible = {to, *(agent for agent, _ in checks)}
        if max_revisions:
            eligible.add(builder)
        profiles = codex_profiles(profiles or {})
        if to == "codex" and (model is not None or effort is not None):
            require(to not in profiles, "Specify the primary agent profile only once")
            profiles[to] = {k: v for k, v in (("model", model), ("effort", effort)) if v is not None}
        require(profiles.keys() <= eligible.intersection(AGENTS), "Profile for an unassigned agent")
        for profile in profiles.values():
            require(
                isinstance(profile, dict) and profile and profile.keys() <= {"model", "effort"}
                and all(isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9._:\[\]-]{1,128}", v)
                        for v in profile.values()),
                "Invalid model or effort",
            )
            # Codex advertises effort levels per model. Only its receiving App Server
            # can decide which levels are supported by the signed-in account.
            if "effort" in profile:
                require(re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", profile["effort"]), "Invalid effort")
        encoded_profiles = json.dumps(profiles, sort_keys=True)
        input_snapshot = None
        if self.agent == GAMEOPS:
            require(not (max_revisions or reviewers or qa or notify), "GameOps supports one assignment only")
            if project_ref:
                require(isinstance(client_id, str) and re.fullmatch("[a-f0-9]{32}", client_id), "Invalid client_id")
                input_snapshot = snapshot(self.root, files, gameops=True, project_ref=project_ref)
            else:
                input_snapshot = gameops_input(self.root, client_id, kind, files)
            # Preserve the v1 table layout and bind the transport mode to retry identity.
            receipt = f"project:{project_ref}:{input_snapshot}" if project_ref else input_snapshot
            # BEGIN IMMEDIATE makes the lookup and insert atomic across concurrent callers.
            rows = self.rows(
                """SELECT t.id,t.request,t.files,o.input_snapshot,o.agent,o.kind,o.profiles
                   FROM request_options o JOIN tasks t ON t.id=o.task
                   WHERE o.client_id=? AND t.owner=?""",
                client_id, GAMEOPS,
            )
            if rows:
                previous = rows[0]
                key = previous.pop("id")
                previous["profiles"] = codex_profiles(json.loads(previous["profiles"]))
                require(
                    previous == dict(request=request, files=json.dumps(files), input_snapshot=receipt, agent=to,
                                     kind=kind, profiles=profiles),
                    "client_id reused with different request data",
                )
                return self.get_status(key)
            if kind == "implement":
                require(not (self.root / files[1]).exists(), "GameOps result already exists")
        else:
            require(client_id is None, "client_id is reserved for GameOps")
        require(
            self.config["writable"] or (kind != "implement" and max_revisions == 0),
            "Project is read-only. Implementation and automatic revisions are disabled.",
        )
        key = ident()
        digest = (input_snapshot if self.agent == GAMEOPS and kind != "implement"
                  else snapshot(self.root, files, gameops=self.agent == GAMEOPS))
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
        if client_id or profiles:
            self.db.execute(
                "INSERT INTO request_options VALUES(?,?,?,?,?,?)",
                (key, client_id, receipt if client_id else None, to, kind, encoded_profiles),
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
        if state != "cancelled" and task["owner"] != GAMEOPS:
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

    def find_request(self, client_id):
        # Recover a lost submission receipt without scheduling or charging for another request.
        require(self.agent == GAMEOPS and re.fullmatch(r"[0-9a-f]{32}", client_id), "Invalid client ID")
        rows = self.rows(
            """SELECT o.task FROM request_options o JOIN tasks t ON t.id=o.task
               WHERE o.client_id=? AND t.owner=?""",
            client_id, GAMEOPS,
        )
        return {"task_id": rows[0]["task"] if rows else None}

    def get_status(self, task_id):
        task = self.task(task_id)
        require(self.agent != GAMEOPS or task["owner"] == GAMEOPS, "No matching record")
        jobs = self.rows(
            """SELECT id,agent,kind,revision,state,expires,attempts,error,finished
                            FROM jobs WHERE task=? ORDER BY rowid""",
            task_id,
        )
        options = self.rows("SELECT profiles FROM request_options WHERE task=?", task_id)
        codex = json.loads(options[0]["profiles"]).get("codex", {}) if options else {}
        for job in jobs:
            if job["agent"] == "codex" and job["kind"] != "report":
                job.update(codex)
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
        matches = task["snapshot"] == current_snapshot(self.root, task)
        return {
            **status,
            **({"project_ref": task["project_ref"]} if "project_ref" in task else {}),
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

    def claim_task(self, job_id, native_codex=False):
        job = self.one("SELECT * FROM jobs WHERE id=? AND agent=? AND state='queued'", job_id, self.agent)
        task = self.task(job["task"])
        profile = self.job_profile(job)
        require(
            not profile or native_codex,
            "Selected Codex model or effort requires the App Server receiver",
        )
        require(self.available(task, job), "File reserved or writing disabled")
        if job["kind"] != "report":
            if task["snapshot"] != current_snapshot(self.root, task):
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

    def submit_result(self, job_id, token, status, summary, evidence="", answer=None):
        job = self.active(job_id, token)
        task = self.task(job["task"])
        role = job["kind"]
        if self.agent == "claude" and (self.listener() or {}).get("state") == "notified":
            # The next Stop hook can arrive after the sender has queued its follow-up.
            self.heartbeat("worker")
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
        details = {"status": status, "summary": summary, "evidence": evidence}
        read_answer = task["owner"] == GAMEOPS and role != "implement"
        if answer is not None:
            require(
                read_answer and isinstance(answer, str) and len(answer) <= ANSWER_LIMIT,
                "Unexpected or oversized GameOps answer",
            )
            check_json_object(answer)
            details["answer"] = answer
        elif read_answer and status == "done":
            raise ValueError("A GameOps read-only result needs a JSON answer")
        result = json.dumps(details, ensure_ascii=False)
        self.db.execute(
            """UPDATE jobs SET state=?,result=?,finished=?,token=NULL,expires=NULL
                           WHERE id=?""",
            (status, result, self.now, job_id),
        )
        self.db.execute("DELETE FROM locks WHERE job=?", (job_id,))
        self.db.execute("UPDATE tasks SET updated=? WHERE id=?", (self.now, task["id"]))
        if role == "report":
            return self.get_status(task["id"])
        current = current_snapshot(self.root, task)
        if task["owner"] == GAMEOPS and role == "implement" and current:
            initial = self.one("SELECT input_snapshot FROM request_options WHERE task=?", task["id"])
            if current_snapshot(self.root, task, source_only=True) != initial["input_snapshot"]:
                current = None
            elif status == "done":
                output = self.root / task["files"][1]
                require(output.is_file() and output.stat().st_nlink == 1, "Missing or linked GameOps result")
                if output.name == "result.png":
                    check_png(output, ART_LIMIT)
                else:
                    check_json_object(output.read_text(encoding="utf8"))
        self.export(
            task["id"],
            f"v{job['revision']}-{role}-{self.agent}-{job_id}.md",
            f"# {role} · {status}\n\n{summary}\n\n{evidence}",
        )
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
            profile = self.job_profile(job)
            self.db.execute(
                """UPDATE jobs SET attempts=attempts+1,notify_after=?,error=NULL WHERE id=?""",
                (self.now + NOTIFY_DELAY, job["id"]),
            )
            entry = {"job": job["id"], "task": job["task"], "kind": job["kind"], **profile}
            if self.agent == "codex" and task["owner"] == GAMEOPS:
                entry["owner"] = GAMEOPS
            return entry
        return None

    def delivery_error(self, job_id, message):
        self.db.execute(
            "UPDATE jobs SET error=? WHERE id=? AND state='queued' AND agent=?",
            (message[:300], job_id, self.agent),
        )

    def report_failed(self, job_id, token):
        require(self.active(job_id, token)["kind"] == "report", "Expected a report")
        self.db.execute("UPDATE jobs SET state='queued',token=NULL,expires=NULL WHERE id=?", (job_id,))

    def exhausted(self):
        """Queued jobs that no receiver announces again. Only a manual claim or retry moves them."""
        return self.rows(
            """SELECT id,agent,kind,error FROM jobs WHERE state='queued' AND attempts>=?
               AND (error IS NOT NULL OR notify_after<=?) ORDER BY rowid""",
            MAX_ATTEMPTS,
            self.now,
        )

    def retry(self, job_id=None):
        if job_id is None:
            return {"queued": [self.retry(job["id"])["queued"] for job in self.exhausted()]}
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
