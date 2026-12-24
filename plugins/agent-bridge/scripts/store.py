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
import zlib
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
CLI_MODES = """CREATE TABLE IF NOT EXISTS cli_modes(
 agent TEXT PRIMARY KEY, model TEXT, effort TEXT)"""
DESKTOP_DEFAULTS = """CREATE TABLE IF NOT EXISTS desktop_defaults(
 agent TEXT PRIMARY KEY, model TEXT, effort TEXT)"""
POLICIES = """CREATE TABLE IF NOT EXISTS request_policy(
 task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE, conversation TEXT NOT NULL,
 scope TEXT NOT NULL, assignments TEXT NOT NULL, history TEXT NOT NULL, stopping INTEGER DEFAULT 0)"""
OBSERVATIONS = """CREATE TABLE IF NOT EXISTS job_observation(
 job TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE, session TEXT, observed TEXT, seen INTEGER)"""
BASELINES = """CREATE TABLE IF NOT EXISTS app_baseline(
 agent TEXT PRIMARY KEY, session TEXT NOT NULL, model TEXT NOT NULL)"""
TARGETS = """CREATE TABLE IF NOT EXISTS app_target(
 job TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE, session TEXT, model TEXT NOT NULL)"""
JOB_AUTH = """CREATE TABLE IF NOT EXISTS job_auth(
 job TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE, command TEXT, auth TEXT, checked INTEGER)"""
CHAT_TASKS = """CREATE TABLE IF NOT EXISTS chat_tasks(
 task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 group_id TEXT NOT NULL, label TEXT NOT NULL, generation TEXT NOT NULL, png_output TEXT,
 UNIQUE(group_id, label))"""
# Even older receivers must never steal work from a sender-managed group.
CHAT_GUARD = """CREATE TRIGGER IF NOT EXISTS protect_chat_claim
 BEFORE UPDATE OF state ON jobs WHEN NEW.state='claimed' AND OLD.state!='chat_claiming'
 AND NEW.kind!='report' AND EXISTS(SELECT 1 FROM chat_tasks WHERE task=NEW.task)
 BEGIN SELECT RAISE(ABORT, 'Chat CLI receiver required'); END"""
POLICY_GUARD = """CREATE TRIGGER IF NOT EXISTS protect_policy_claim
 BEFORE UPDATE OF state ON jobs WHEN NEW.state='claimed' AND OLD.state='queued'
 AND EXISTS(SELECT 1 FROM request_policy WHERE task=NEW.task)
 BEGIN SELECT RAISE(ABORT, 'Upgrade Agent Bridge receiver for request policies'); END"""
# Older receivers cannot recognize CLI jobs or per-request policies. Only a validated
# claim passes through the intermediate state, which never commits on its own.
CLI_GUARD = """CREATE TRIGGER IF NOT EXISTS protect_cli_claim
 BEFORE UPDATE OF state ON jobs WHEN NEW.state='claimed' AND OLD.state='queued'
 AND EXISTS(SELECT 1 FROM cli_modes WHERE agent=NEW.agent)
 BEGIN SELECT RAISE(ABORT, 'CLI receiver required'); END"""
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
    for schema in (CHATS, REGISTRATION, LISTENER, OPTIONS, CLI_MODES, CLI_GUARD,
                   DESKTOP_DEFAULTS, POLICIES, OBSERVATIONS, BASELINES, TARGETS, JOB_AUTH, POLICY_GUARD, CHAT_TASKS, CHAT_GUARD):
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


def paths(root, files, *, project_ref=None, project=False):
    low, high = (0 if project or project_ref == "discover" else 1), (256 if project_ref else 64)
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


def snapshot(root, files, *, gameops=False, project_ref=None, project=False):
    digest = hashlib.sha256()
    names = paths(root, files, project_ref=project_ref, project=project)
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
        return snapshot(root, files, gameops=task["owner"] == GAMEOPS, project_ref=task.get("project_ref"),
                        project=task.get("scope") == "project")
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
    require(path.is_file() and not path.is_symlink(), "Expected a PNG file")
    stat = path.stat()
    require(stat.st_nlink == 1 and len(PNG_SIGNATURE) < stat.st_size <= limit,
            "Linked or invalid PNG size")
    with path.open("rb") as stream:
        require(stream.read(len(PNG_SIGNATURE)) == PNG_SIGNATURE, "Invalid PNG signature")


def verify_png(path):
    """Check the delivered bytes, not the filename, CLI status, or a model's claim."""
    check_png(path, ART_LIMIT)
    image = path.read_bytes()
    offset, data = len(PNG_SIGNATURE), False
    while offset + 12 <= len(image):
        length = int.from_bytes(image[offset:offset + 4], "big")
        tag = image[offset + 4:offset + 8]
        end = offset + length + 8
        require(end + 4 <= len(image) and zlib.crc32(image[offset + 4:end]) ==
                int.from_bytes(image[end:end + 4], "big"), "Invalid PNG chunk")
        if offset == len(PNG_SIGNATURE):
            require(tag == b"IHDR" and length == 13, "Invalid PNG header")
            width = int.from_bytes(image[offset + 8:offset + 12], "big")
            height = int.from_bytes(image[offset + 12:offset + 16], "big")
            require(width and height, "Empty PNG")
        if tag == b"IDAT" and length:
            data = True
        offset = end + 4
        if tag == b"IEND":
            require(data and length == 0 and offset == len(image), "Invalid PNG end")
            return {"width": width, "height": height, "bytes": len(image)}
    raise ValueError("Incomplete PNG")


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


LEVELS = ("low", "medium", "high", "xhigh", "max")


def validate_profile(agent, profile, *, desktop=False):
    require(isinstance(profile, dict) and profile.keys() <= {"model", "effort"}, "Unknown profile field")
    if "model" in profile:
        model = profile["model"]
        require(isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:\[\]-]{0,127}", model),
                "Invalid model")
        if agent == "claude":
            require(re.fullmatch(r"(?:claude-)?(?:opus|sonnet|haiku)(?:-[0-9.]+)*", model),
                    "Choose a Claude model (opus, sonnet or haiku)")
            require(not desktop or model in ("opus", "sonnet", "haiku"),
                    "Claude Desktop supports opus, sonnet or haiku aliases. Use CLI for exact IDs.")
        elif agent == "antigravity":
            require(not desktop or re.fullmatch(r"gemini-[a-z0-9.-]+", model),
                    "Choose a Gemini model from agy models")
    if "effort" in profile:
        effort = profile["effort"]
        require(isinstance(effort, str) and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,31}", effort),
                "Invalid effort")
        if agent != "codex":
            require(effort in LEVELS, "Invalid reasoning effort")


def normalize_profile(agent, profile, desktop=False):
    validate_profile(agent, profile, desktop=desktop)
    if agent == "antigravity":
        base, _, suffix = profile.get("model", "").rpartition("-")
        if suffix in LEVELS and base.startswith("gemini-"):
            require(base.startswith("gemini-") and len(base) > 7, "Invalid Gemini model")
            require(profile.get("effort", suffix) == suffix, "Conflicting Gemini effort")
            return {"model": base, "effort": suffix}
    return profile


def assignments_for(pairs, primary, modes, desktop, common, profiles, stages, model, effort, permission, chat=False):
    """Resolve every field once per (role, receiver), including future revision jobs."""
    require(isinstance(profiles, dict) and profiles.keys() <= {a for a, _ in pairs},
            "Profile for an unassigned agent")
    require(isinstance(stages, dict) and stages.keys() <= {k for _, k in pairs}, "Unknown stage")
    for role, agents in stages.items():
        require(isinstance(agents, dict) and agents.keys() <= {a for a, k in pairs if k == role},
                "Unassigned stage agent")
    selected = {}
    for agent, role in pairs:
        native = agent not in modes
        stage = dict(stages.get(role, {}).get(agent, {}))
        access = stage.pop("permission", permission if primary == (agent, role) else None)
        access = access or ("edit" if role == "implement" else "read")
        require(access in (("edit",) if role == "implement" else ("read", "test")),
                "Use implement for edits and analysis, review or qa for read/test")
        target = {k: v for k, v in (("model", model), ("effort", effort)) if v is not None
                  and agent == primary[0]}
        options = {}
        for layer in (modes.get(agent, desktop.get(agent, {})), common, target, profiles.get(agent, {}), stage):
            options.update(normalize_profile(agent, layer, native))
        if not native:
            if agent == "claude":
                options.setdefault("model", "sonnet")
            if agent == "antigravity" and not chat:
                require("model" in options, "Configure or request a Gemini model from agy models")
            options["mode"] = "cli"
        selected.setdefault(role, {})[agent] = dict(options, permission=access)
    return selected


def can_write(job):
    return job["kind"] == "implement" or job.get("permission") == "test"


def stored_profiles(raw):
    # Prior releases sometimes stored Desktop hints. Never reactivate them.
    return {a: v for a, v in json.loads(raw).items() if a == "codex" or v.get("mode") == "cli"}


def request_profiles(to, eligible, modes, profiles, model, effort):
    require(isinstance(profiles, dict) and profiles.keys() <= set(AGENTS), "Unknown profile")
    selected = {}
    for agent, profile in profiles.items():
        require(isinstance(profile, dict) and profile.keys() <= {"model", "effort"}, "Unknown profile field")
        if agent in modes or agent == "codex":
            require(profile, "Empty profile")
            selected[agent] = profile
    if (to in modes or to == "codex") and (model is not None or effort is not None):
        require(to not in selected, "Specify the primary agent profile only once")
        selected[to] = {k: v for k, v in (("model", model), ("effort", effort)) if v is not None}
    require(selected.keys() <= eligible, "Profile for an unassigned agent")
    for agent in eligible:
        if agent in modes:
            selected[agent] = {**modes[agent], **selected.get(agent, {})}
            if agent == "claude":
                selected[agent].setdefault("model", "sonnet")
            if agent == "antigravity":
                require("model" in selected[agent], "Configure or request a Gemini model from agy models")
        if agent in selected:
            validate_profile(agent, selected[agent])
            if agent in modes:
                selected[agent]["mode"] = "cli"
    return selected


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

    def cli_modes(self):
        return {row["agent"]: {k: row[k] for k in ("model", "effort") if row[k] is not None}
                for row in self.rows("SELECT agent,model,effort FROM cli_modes")}

    def desktop_defaults(self):
        return {row["agent"]: {k: row[k] for k in ("model", "effort") if row[k] is not None}
                for row in self.rows("SELECT * FROM desktop_defaults")}

    def set_mode(self, mode, model=None, effort=None):
        require(self.agent in AGENTS and mode in ("cli", "desktop"), "Invalid receiver mode")
        profile = {k: v for k, v in (("model", model), ("effort", effort)) if v is not None}
        profile = normalize_profile(self.agent, profile, desktop=mode == "desktop")
        model, effort = profile.get("model"), profile.get("effort")
        if (self.agent in self.cli_modes()) != (mode == "cli"):
            # Keep queued jobs, subsequent review rounds and active leases on their original receiver.
            for row in self.rows("SELECT builder,checks FROM tasks WHERE state='running'"):
                assigned = {a for a, _ in json.loads(row["checks"])}
                require(self.agent not in assigned and self.agent != row["builder"],
                        "Finish or cancel assigned tasks before changing mode")
            require(not self.rows("SELECT 1 FROM jobs WHERE agent=? AND state='claimed'", self.agent),
                    "Wait for the active job to finish")
            self.db.execute("DELETE FROM presence WHERE agent=? AND channel!='mcp'", (self.agent,))
            if self.agent == "claude":
                self.db.execute("DELETE FROM claude_listener")
                self.db.execute("""UPDATE chats SET session=NULL,monitor_pid=NULL,nonce=?,error=NULL,
                                   phase=? WHERE agent='claude'""",
                                (ident(), "awaiting_connection" if self.native_only else "new"))
        if mode == "cli":
            self.db.execute("INSERT OR REPLACE INTO cli_modes VALUES(?,?,?)", (self.agent, model, effort))
        else:
            self.db.execute("DELETE FROM cli_modes WHERE agent=?", (self.agent,))
            self.db.execute("INSERT OR REPLACE INTO desktop_defaults VALUES(?,?,?)", (self.agent, model, effort))
        return {"project": str(self.root), "agent": self.agent, "mode": mode, **profile,
                "automatic": bool(self.config["automatic"])}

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
        modes = self.cli_modes()
        desktop = self.desktop_defaults()
        listener = self.listener()
        if listener and listener["state"] == "waiting" and self.now - listener["updated"] >= 90:
            listener["state"] = "offline"
        chats = {
            r.pop("agent"): r
            for r in self.rows("SELECT agent,session,phase,updated,error FROM chats WHERE enabled=1")
        }
        return {
            "project": str(self.root),
            "receivers": {a: {"mode": "cli", **modes[a]} if a in modes else {"mode": "desktop", **desktop.get(a, {})}
                          for a in AGENTS},
            "request_policy": {"version": 1, "scopes": ["project", "files"], "permissions": ["read", "test", "edit"],
                               "desktop_models": {"claude": "opus|sonnet|haiku", "antigravity": "Gemini model ID",
                                                  "codex": "model/list"}},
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
        if job["kind"] == "report":
            return {}
        policy = self.rows("SELECT assignments FROM request_policy WHERE task=?", job["task"])
        if policy:
            return json.loads(policy[0]["assignments"])[job["kind"]][job["agent"]]
        rows = self.rows("SELECT profiles FROM request_options WHERE task=?", job["task"])
        return stored_profiles(rows[0]["profiles"]).get(job["agent"], {}) if rows else {}

    def chat(self):
        rows = self.rows("SELECT * FROM chats WHERE agent=? AND enabled=1", self.agent)
        return rows[0] if self.config["automatic"] and rows else None

    def baseline(self, session, model=None):
        if model and re.fullmatch(r"gemini-[a-z0-9.-]+", model):
            self.db.execute("INSERT OR REPLACE INTO app_baseline VALUES(?,?,?)",
                            (self.agent, session, model))
        rows = self.rows("SELECT model FROM app_baseline WHERE agent=? AND session=?", self.agent, session)
        return rows[0]["model"] if rows else None

    def observe(self, job_id, observed, session=None):
        self.db.execute("INSERT OR REPLACE INTO job_observation VALUES(?,?,?,?)",
                        (job_id, session, json.dumps(observed), self.now))

    def record_auth(self, job_id, auth, command):
        self.one("SELECT id FROM jobs WHERE id=? AND agent=? AND state='claimed'", job_id, self.agent)
        self.db.execute("INSERT OR REPLACE INTO job_auth VALUES(?,?,?,?)",
                        (job_id, command, auth["auth"], self.now))

    def account_activity(self):
        result = {}
        for agent in AGENTS:
            rows = self.rows("""SELECT j.id,j.task,j.agent,j.kind,j.state,a.command,a.auth,a.checked,
                                o.observed FROM jobs j LEFT JOIN job_auth a ON a.job=j.id
                                LEFT JOIN job_observation o ON o.job=j.id
                                WHERE j.agent=? AND j.kind!='report' AND (j.state='claimed' OR a.job IS NOT NULL
                                OR (o.job IS NOT NULL AND j.finished IS NOT NULL))
                                ORDER BY j.state='claimed' DESC,coalesce(a.checked,j.finished) DESC,j.rowid DESC LIMIT 1""", agent)
            if rows:
                row = rows[0]
                profile = self.job_profile(row)
                observed = json.loads(row["observed"] or "{}")
                result[agent] = {"active": row["state"] == "claimed", "mode": profile.get("mode","desktop"),
                                 "model": observed.get("model", profile.get("model")), "auth": row["auth"],
                                 "effort": observed.get("effort", profile.get("effort")),
                                 "command": row["command"], "checked_at": row["checked"]}
        return result

    def app_target(self, job_id, model, session):
        self.db.execute("INSERT OR REPLACE INTO app_target VALUES(?,?,?)", (job_id, session, model))

    def observe_desktop(self, job_id, session, model, effort=None):
        """Only a host hook, never the sender or MCP arguments, can confirm a desktop selection."""
        if self.agent in self.cli_modes():
            return
        queued = self.rows("SELECT * FROM jobs WHERE id=? AND agent=? AND state='queued' AND attempts>0",
                           job_id, self.agent)
        if not queued:
            return
        job = queued[0]
        if job["kind"] == "report" or "scope" not in self.task(job["task"]):
            return
        if self.agent == "antigravity":
            targets = self.rows("SELECT session,model FROM app_target WHERE job=?", job_id)
            if not targets or targets[0]["session"] not in (None, session):
                return
            profile = normalize_profile(self.agent, {"model": targets[0]["model"]}, True)
            base, _, suffix = (model or "").rpartition("-")
            if suffix in LEVELS:
                model, effort = base, suffix
            match = profile["model"] == model
        else:
            bound = self.listener() or self.chat()
            if bound and bound.get("session") != session:
                return
            profile = self.job_profile(job)
            desired = profile.get("model")
            if not desired and "effort" not in profile:
                return
            match = not desired or model == desired or (model or "").startswith("claude-" + desired + "-")
        if not match or ("effort" in profile and profile["effort"] != effort):
            return self.reject_selection(job_id, "Desktop model or effort unavailable or different. "
                                         "Check application version, hooks and model settings.")
        self.observe(job_id, {k: v for k, v in (("model", model), ("effort", effort)) if v}, session)

    def reject_selection(self, job_id, reason):
        queued = self.rows("SELECT task FROM jobs WHERE id=? AND state='queued' AND agent=?", job_id, self.agent)
        if not queued:
            return
        self.db.execute("UPDATE jobs SET state='blocked',error=?,finished=? WHERE id=?",
                        (reason, self.now, job_id))
        self.finish(self.task(queued[0]["task"]), "blocked")
        return reason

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
        require("claude" not in self.cli_modes(), "Claude CLI mode is enabled. Switch to desktop to connect.")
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
        if not self.config["automatic"] or self.agent != "claude" or "claude" in self.cli_modes():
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
        else:
            policy = self.rows("SELECT conversation,scope,stopping FROM request_policy WHERE task=?", task_id)
            if policy:
                task.update(scope=policy[0]["scope"], conversation_id=policy[0]["conversation"],
                            stop_requested=bool(policy[0]["stopping"]))
        return task

    def history(self, conversation, scope):
        """Carry conclusions only. Never replay old instructions, leases or profile selections."""
        rows = self.rows("""SELECT t.id,t.revision,t.state FROM request_policy p JOIN tasks t ON t.id=p.task
                            WHERE p.conversation=? AND t.owner=? ORDER BY t.rowid DESC LIMIT 5""",
                         conversation, self.agent)
        require(rows, "Unknown conversation for this project and sender")
        if scope != "project":
            return []
        history = []
        for row in reversed(rows):
            if row["state"] not in ("done", "changes_requested"):
                continue
            for job in self.rows("""SELECT agent,kind,result FROM jobs WHERE task=? AND revision=?
                                    AND kind!='report' AND result IS NOT NULL ORDER BY rowid""",
                                 row["id"], row["revision"]):
                history.append({"agent": job["agent"], "kind": job["kind"],
                                "summary": json.loads(job["result"])["summary"][:1200]})
        return history[-8:]

    def enqueue(self, task, agent, kind):
        self.db.execute(
            """INSERT INTO jobs(id,task,revision,agent,kind,state)
                           VALUES(?,?,?,?,?,'queued')""",
            (ident(), task["id"], task["revision"], agent, kind),
        )

    def request_task(
        self, to, kind, request, files=None, reviewers=None, qa=None, max_revisions=0, notify=None,
        client_id=None, model=None, effort=None, profiles=None, project_ref=None,
        scope=None, permission=None, conversation_id=None, common=None, stages=None,
        _chat=None,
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
        if self.agent == GAMEOPS:
            require(all(v is None for v in (scope, permission, conversation_id, common, stages)),
                    "GameOps uses its existing scoped protocol")
        else:
            scope = scope or "project"
            require(scope in ("project", "files"), "Unknown scope")
            if files is None:
                files = []
        ordered = paths(self.root, files, project_ref=project_ref, project=scope == "project")
        if self.agent == GAMEOPS and not project_ref and ordered[-1].endswith(".png"):
            require(ordered == files, "GameOps media files must be in sequence")
        files = ordered
        builder = to if kind == "implement" else self.agent
        input_snapshot = None
        if self.agent == GAMEOPS:
            require(not (max_revisions or reviewers or qa or notify), "GameOps supports one assignment only")
            profiles = request_profiles(to, {to}, self.cli_modes(),
                                        {} if profiles is None else profiles, model, effort)
            encoded_profiles = json.dumps(profiles, sort_keys=True)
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
                previous["profiles"] = stored_profiles(previous["profiles"])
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
            pairs = set(checks)
            if kind == "implement" or max_revisions:
                pairs.add((builder, "implement"))
            modes, desktop = self.cli_modes(), self.desktop_defaults()
            if _chat:
                # Reuse the configured defaults without switching the project's legacy receivers.
                modes = {a: modes.get(a, desktop.get(a, {})) for a in AGENTS}
            assignments = assignments_for(pairs, (to, kind), modes, desktop,
                                          common or {}, profiles or {}, stages or {}, model, effort, permission,
                                          chat=bool(_chat))
            if any(p["permission"] == "test" for group in assignments.values() for p in group.values()):
                require(scope == "project" and self.config["writable"],
                        "Tests that produce artifacts require a writable project")
            history = self.history(conversation_id, scope) if conversation_id else []
            conversation_id = conversation_id or ident()
        require(
            self.config["writable"] or (kind != "implement" and max_revisions == 0),
            "Project is read-only. Implementation and automatic revisions are disabled.",
        )
        key = ident()
        digest = (input_snapshot if self.agent == GAMEOPS and kind != "implement"
                  else snapshot(self.root, files, gameops=self.agent == GAMEOPS, project=scope == "project"))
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
        if client_id:
            self.db.execute(
                "INSERT INTO request_options VALUES(?,?,?,?,?,?)",
                (key, client_id, receipt, to, kind, encoded_profiles),
            )
        else:
            self.db.execute(
                "INSERT INTO request_policy(task,conversation,scope,assignments,history) VALUES(?,?,?,?,?)",
                (key, conversation_id, scope, json.dumps(assignments), json.dumps(history, ensure_ascii=False)),
            )
        task = self.task(key)
        if kind == "implement":
            self.enqueue(task, builder, kind)
        else:
            self.checks(task)
        if _chat:
            self.db.execute("INSERT INTO chat_tasks VALUES(?,?,?,?,?)", (key, *_chat))
        else:
            self.export_request(task)
        return self.get_status(key)

    def export_request(self, task):
        key = task["id"]
        self.export(key, "request.md", f"# {key}\n\n{task['request']}\n\n" +
                    "\n".join("- " + f for f in task["files"]))

    def request_group(self, tasks):
        require(self.agent in AGENTS and 1 <= len(tasks) <= 3, "Choose one to three tasks")
        group_id = ident()
        labels = [t["label"] for t in tasks]
        require(all(label.strip() for label in labels), "Empty task label")
        require(len(labels) == len(set(labels)), "Duplicate task label")
        images = set()
        for item in tasks:
            params = dict(item)
            label = params.pop("label")
            output = params.pop("png_output", None)
            if output is not None:
                require(params["kind"] == "implement" and params.get("scope", "project") == "project",
                        "PNG delivery requires a project implementation")
                paths(self.root, [output])
                require(output.lower().endswith(".png") and not (self.root / output).exists()
                        and lock_key(output) not in images, "Choose a new, unique PNG output path")
                images.add(lock_key(output))
                params["files"] = list(dict.fromkeys([*params.get("files", []), output]))
            self.request_task(**params, _chat=(group_id, label, self.generation, output))
        # Validate the whole batch before exporting or starting any job.
        for row in self.group_rows(group_id):
            self.export_request(self.task(row["task"]))
        return self.get_group_status(group_id)

    def group_rows(self, group_id):
        rows = self.rows("""SELECT c.task,c.label FROM chat_tasks c JOIN tasks t ON t.id=c.task
                            WHERE c.group_id=? AND t.owner=? AND c.generation=? ORDER BY c.rowid""",
                         group_id, self.agent, self.generation)
        require(rows, "Unknown group for this sender and project")
        return rows

    def get_group_status(self, group_id, results=False):
        fetch = self.get_context if results else self.get_status
        items = [dict(fetch(r["task"]), label=r["label"]) for r in self.group_rows(group_id)]
        states = {item["state"] for item in items}
        state = "running" if "running" in states else (items[0]["state"] if len(states) == 1 else "mixed")
        return {"group_id": group_id, "state": state, "tasks": items, "execution": "cli"}

    def cancel_group(self, group_id, label=None):
        rows = [r for r in self.group_rows(group_id) if label is None or label == r["label"]]
        require(rows, "Unknown task label")
        for row in rows:
            if self.task(row["task"])["state"] == "running":
                self.cancel_task(row["task"], stop_running=True)
        return self.get_group_status(group_id)

    def claim_chat(self, group_id, owner):
        # Selection and claim are atomic across simultaneous MCP connections.
        for job in self.rows("""SELECT j.* FROM jobs j JOIN chat_tasks c ON c.task=j.task
                                JOIN tasks t ON t.id=j.task
                                WHERE c.group_id=? AND c.generation=? AND t.owner=? AND t.state='running'
                                AND j.agent=? AND j.state='queued' AND j.kind!='report'
                                ORDER BY j.rowid""", group_id, self.generation, owner, self.agent):
            if self.available(self.task(job["task"]), job):
                return self.claim_task(job["id"], cli=True, chat=True)
        return None

    def fail_chat(self, job_id, token):
        """A bad result or missing export directory must not strand an active write lease."""
        job = self.active(job_id, token)
        self.one("SELECT task FROM chat_tasks WHERE task=?", job["task"])
        self.db.execute("""UPDATE jobs SET state='blocked', token=NULL, expires=NULL, finished=?,
                           error='CLI result could not be verified. Inspect any partial edits.' WHERE id=?""",
                        (self.now, job_id))
        self.finish(self.task(job["task"]), "blocked")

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
            # The original chat reads its own results via MCP. Do not wake a second chat.
            recipients = [task["owner"], *task["notify"]]
            if self.rows("SELECT 1 FROM chat_tasks WHERE task=?", key):
                recipients = [a for a in task["notify"] if a != task["owner"]]
            for recipient in dict.fromkeys(recipients):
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
            if can_write({**job, **self.job_profile(job)}) or self.task(job["task"]).get("stop_requested"):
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
        for job in jobs:
            if job["kind"] != "report":
                job.update(self.job_profile(dict(job, task=task_id)))
                seen = self.rows("SELECT observed FROM job_observation WHERE job=?", job["id"])
                if seen:
                    job["observed"] = json.loads(seen[0]["observed"])
        return {k: task[k] for k in ("id", "state", "revision", "max_revisions", "snapshot", "owner",
                                     "scope", "conversation_id", "stop_requested") if k in task} | {
            "jobs": jobs
        }

    def get_context(self, task_id):
        status = self.get_status(task_id)
        output = self.rows("SELECT png_output FROM chat_tasks WHERE task=? AND png_output IS NOT NULL", task_id)
        if output:
            status.update(output[0])
        task = self.task(task_id)
        for job in status["jobs"]:
            result = self.one("SELECT result FROM jobs WHERE id=?", job["id"])["result"]
            if result:
                job["result"] = json.loads(result)
        try:
            matches = task["snapshot"] == current_snapshot(self.root, task)
        except (OSError, ValueError):
            if not self.rows("SELECT 1 FROM chat_tasks WHERE task=?", task_id):
                raise
            matches = False
        if task.get("scope") == "project":
            status["snapshot_scope"] = "listed_hints_only" if task["files"] else "none"
            if not task["files"]:
                matches = None
            status["history"] = json.loads(self.one("SELECT history FROM request_policy WHERE task=?", task_id)["history"])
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
                AND (kind='report' OR task NOT IN (SELECT task FROM chat_tasks))
                ORDER BY rowid LIMIT 50""",
                self.agent,
                task_id,
                task_id,
            ),
        }

    def available(self, task, job):
        if job["kind"] == "report":
            return True
        writing = can_write({**job, **self.job_profile(job)})
        if task.get("stop_requested") or (writing and not self.config["writable"]):
            return False
        # An empty key reserves all paths, including files not yet discovered or created.
        if task.get("scope") == "project" or task.get("project_ref") == "discover":
            return not self.rows("SELECT 1 FROM locks WHERE writing=1 OR ? LIMIT 1", writing)
        return not any(
            self.db.execute(
                "SELECT 1 FROM locks WHERE path IN ('',?) AND (writing=1 OR ?)", (lock_key(p), writing)
            ).fetchone()
            for p in task["files"]
        )

    def claim_task(self, job_id, native_codex=False, cli=False, chat=False):
        job = self.one("SELECT * FROM jobs WHERE id=? AND agent=? AND state='queued'", job_id, self.agent)
        task = self.task(job["task"])
        profile = self.job_profile(job)
        managed = job["kind"] != "report" and bool(self.rows("SELECT 1 FROM chat_tasks WHERE task=?", job["task"]))
        require(managed == chat, "Chat jobs require the initiating MCP dispatcher")
        require(cli == (chat or self.agent in self.cli_modes()), "Wrong receiver mode for this job")
        require(job["kind"] == "report" or cli == (profile.get("mode") == "cli"), "Receiver mode changed")
        if cli and not chat:
            require(self.config["automatic"], "Automatic delivery disabled")
        if not cli and ("model" in profile or "effort" in profile
                        or self.rows("SELECT 1 FROM app_target WHERE job=?", job_id)):
            if self.agent == "codex":
                require(native_codex, "Selected Codex model or effort requires the App Server receiver")
            else:
                observed = self.rows("SELECT observed FROM job_observation WHERE job=? AND seen>?",
                                     job_id, self.now - NOTIFY_DELAY)
                require(observed, "Desktop profile not confirmed. Check the receiver hook and model.")
        require(self.available(task, job), "File reserved or writing disabled")
        if job["kind"] != "report":
            if task["snapshot"] != current_snapshot(self.root, task):
                self.finish(task, "stale")
                return {"state": "stale", "task": task["id"]}
            keys = ([""] if task.get("scope") == "project" or task.get("project_ref") == "discover"
                    else [lock_key(p) for p in task["files"]])
            self.db.executemany(
                "INSERT INTO locks VALUES(?,?,?)",
                [(key, job_id, can_write({**job, **profile})) for key in keys],
            )
        if cli or "scope" in task:
            self.db.execute("UPDATE jobs SET state=? WHERE id=?", ("chat_claiming" if chat else "policy_claiming", job_id))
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
            **profile,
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
        if not self.continue_job(job_id, token):
            return {"stop_requested": True}
        self.db.execute("UPDATE jobs SET expires=? WHERE id=?", (self.now + LEASE, job_id))
        return {"expires": self.now + LEASE}

    def continue_job(self, job_id, token):
        job = self.active(job_id, token)
        if job["kind"] == "report":
            return True
        task = self.task(job["task"])
        return not task.get("stop_requested") and (
            bool(self.config["writable"]) or not can_write({**job, **self.job_profile(job)}))

    def submit_result(self, job_id, token, status, summary, evidence="", answer=None):
        job = self.active(job_id, token)
        task = self.task(job["task"])
        role = job["kind"]
        if role != "report" and not self.continue_job(job_id, token):
            status, summary, evidence, answer = "blocked", "Stopped. Inspect any partial edits.", "", None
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
        if task.get("stop_requested"):
            self.finish(task, "interrupted")
        elif not current or (role != "implement" and current != task["snapshot"]):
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

    def cancel_task(self, task_id, stop_running=False):
        task = self.task(task_id)
        require(
            task["owner"] == self.agent and task["state"] == "running",
            "Only the sender may cancel active work",
        )
        active = self.rows("SELECT * FROM jobs WHERE task=? AND state='claimed'", task_id)
        if active and stop_running and "scope" in task:
            self.db.execute("UPDATE request_policy SET stopping=1 WHERE task=?", (task_id,))
            return self.get_status(task_id)
        require(not any(can_write({**job, **self.job_profile(job)}) for job in active),
                "An active writer must stop before cancellation")
        self.finish(task, "cancelled")
        return self.get_status(task_id)

    def next_notice(self, include_reports=True, session=None, monitor_pid=None, native=False, cli=False):
        if not self.config["automatic"] or cli != (self.agent in self.cli_modes()):
            return None
        if cli:
            self.heartbeat("cli")
        if not cli and self.agent == "claude" and self.listener() and not native:
            return None
        chat = None if cli else self.chat()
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
        if (chat or native or cli) and self.rows(
            """SELECT id FROM jobs WHERE agent=? AND (state='claimed'
                    OR (state='queued' AND notify_after>?)) LIMIT 1""",
            self.agent,
            self.now,
        ):
            return None
        for job in self.rows(
            """SELECT * FROM jobs WHERE state='queued' AND agent=?
                                AND (kind='report' OR task NOT IN (SELECT task FROM chat_tasks))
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
            self.db.execute("DELETE FROM job_observation WHERE job=?", (job["id"],))
            self.db.execute("DELETE FROM app_target WHERE job=?", (job["id"],))
            self.db.execute(
                """UPDATE jobs SET attempts=attempts+1,notify_after=?,error=NULL WHERE id=?""",
                (self.now + NOTIFY_DELAY, job["id"]),
            )
            entry = {"job": job["id"], "task": job["task"], "kind": job["kind"], **profile}
            if "scope" in task and job["kind"] != "report":
                entry["scope"] = task["scope"]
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
            # Keep all results until the last member of a group has finished and aged out.
            if self.rows("""SELECT 1 FROM chat_tasks c JOIN chat_tasks m ON c.group_id=m.group_id
                            JOIN tasks t ON m.task=t.id WHERE c.task=? AND
                            (t.state='running' OR t.updated+CASE WHEN t.state='done' THEN ? ELSE ? END>?)""",
                         row["id"], 7 * DAY, 14 * DAY, self.now):
                continue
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
