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

from continuity import clean_update
from memory_admin import MEMORY_TOOLS
from work import HELD, SCHEMAS, VISIBLE, Work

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
QUIET = 30
DAY = 86400
NOTIFY_DELAY = 120
MAX_ATTEMPTS = 3
HIDDEN = ".agent-bridge"
REGISTRATION = """CREATE TABLE IF NOT EXISTS registration(
 id INTEGER PRIMARY KEY CHECK(id=1), active INTEGER NOT NULL, generation TEXT NOT NULL)"""
OPTIONS = """CREATE TABLE IF NOT EXISTS request_options(
 task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 client_id TEXT UNIQUE, input_snapshot TEXT, agent TEXT, kind TEXT, profiles TEXT NOT NULL)"""
CLI_MODES = """CREATE TABLE IF NOT EXISTS cli_modes(
 agent TEXT PRIMARY KEY, model TEXT, effort TEXT)"""
POLICIES = """CREATE TABLE IF NOT EXISTS request_policy(
 task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE, conversation TEXT NOT NULL,
 scope TEXT NOT NULL, assignments TEXT NOT NULL, history TEXT NOT NULL, stopping INTEGER DEFAULT 0)"""
OBSERVATIONS = """CREATE TABLE IF NOT EXISTS job_observation(
 job TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE, session TEXT, observed TEXT, seen INTEGER)"""
JOB_AUTH = """CREATE TABLE IF NOT EXISTS job_auth(
 job TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE, command TEXT, auth TEXT, checked INTEGER)"""
# No row means the default: edit and test tasks run without a CLI sandbox.
SANDBOX = """CREATE TABLE IF NOT EXISTS project_sandbox(
 id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL)"""
JOB_RUNNER = """CREATE TABLE IF NOT EXISTS job_runner(
 job TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE, runner TEXT NOT NULL)"""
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
                active = con.execute(
                    "SELECT DISTINCT agent FROM presence WHERE channel='worker' AND seen>? ORDER BY agent",
                    (int(time.time()) - 90,),
                )
                result.append(
                    {
                        "project": str(root),
                        "available": root.is_dir() and root.resolve() == root,
                        "automatic": bool(row["automatic"]),
                        "execution": "cli",
                        "allow_write": bool(row["writable"]),
                        "sandbox": "project_sandbox" in tables and bool(
                            con.execute("SELECT 1 FROM project_sandbox WHERE enabled=1").fetchone()
                        ),
                        "recent_workers": [r[0] for r in active],
                    }
                )
        except (ValueError, OSError, RuntimeError, sqlite3.Error, TypeError):
            invalid.append(db.parent.name)
    return {"projects": sorted(result, key=lambda item: item["project"]), "invalid": invalid}


class InvalidResult(ValueError):
    """Keep only the worker's display fields, never its raw transport or tools."""
    def __init__(self, reason, result):
        self.fields = {k: result[k] for k in ("summary", "evidence")
                       if isinstance(result.get(k), str) and 0 < len(result[k]) <= 32768
                       and not re.search(r"[\ud800-\udfff]", result[k])} if isinstance(result, dict) else {}
        super().__init__(reason)


def validate_result(result, role, statuses=RESULTS):
    if not isinstance(result, dict) or result.get("status") not in statuses:
        raise InvalidResult("Invalid status for this worker", result)
    for field in ("summary", "evidence"):
        value = result.get(field)
        if not isinstance(value, str):
            raise InvalidResult(f"{field}: expected string", result)
        if re.search(r"[\ud800-\udfff]", value):
            raise InvalidResult(f"{field}: invalid Unicode", result)
        if len(value) > 4000:
            raise InvalidResult(f"{field}: {len(value)} characters exceeds 4000", result)
        if field == "summary" and not value.strip():
            raise InvalidResult("summary: empty after stripping whitespace", result)
    if role in ("qa", "review") and result["status"] in ("done", "changes_requested") and not result["evidence"].strip():
        raise InvalidResult("evidence: Provide review or test evidence", result)


def upgrade(con):
    con.execute("""CREATE TABLE IF NOT EXISTS media_tasks(
        task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE, sender TEXT NOT NULL, issue TEXT NOT NULL,
        request_id TEXT NOT NULL, digest TEXT NOT NULL, batch TEXT NOT NULL, spec TEXT NOT NULL, calls INTEGER NOT NULL)""")
    # An older chat worker could otherwise reopen a paused task and transmit the original file.
    con.execute("""CREATE TRIGGER IF NOT EXISTS protect_media_claim
        BEFORE UPDATE OF state ON jobs WHEN NEW.state='chat_claiming' AND OLD.state!='media_claiming'
        AND EXISTS(SELECT 1 FROM media_tasks WHERE task=NEW.task)
        BEGIN SELECT RAISE(ABORT, 'Upgrade Agent Bridge for media observation'); END""")
    con.execute("""CREATE TABLE IF NOT EXISTS rejected_results(
        job TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE, fields TEXT NOT NULL, expires INTEGER NOT NULL)""")
    con.execute("""CREATE TABLE IF NOT EXISTS project_environment(
                agent TEXT PRIMARY KEY, policy TEXT NOT NULL)""")
    for schema in (REGISTRATION, OPTIONS, CLI_MODES, CLI_GUARD, POLICIES, OBSERVATIONS,
                   JOB_AUTH, POLICY_GUARD, SANDBOX, JOB_RUNNER, CHAT_TASKS, CHAT_GUARD, *SCHEMAS):
        con.execute(schema)
    # Keep 2.x data readable. Never silently replay a task originally sent to an app.
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "desktop_defaults" in tables:
        con.execute("""INSERT OR IGNORE INTO cli_modes(agent,model,effort)
                       SELECT agent,model,effort FROM desktop_defaults""")
    con.executemany("INSERT OR IGNORE INTO cli_modes(agent) VALUES(?)", [(a,) for a in AGENTS])
    if "chats" in tables:
        con.execute("UPDATE chats SET enabled=0 WHERE enabled=1")
    if "claude_listener" in tables:
        con.execute("DELETE FROM claude_listener")
    if any(col[1] == "claude_native" for col in con.execute("PRAGMA table_info(registration)")):
        con.execute("UPDATE registration SET claude_native=0 WHERE claude_native!=0")
    # 1.0 and 1.1 databases represented active registrations.
    con.execute("INSERT OR IGNORE INTO registration(id,active,generation) VALUES(1,1,?)", (ident(),))


def private_folder(root):
    """Keep Bridge files out of Git. Recreate the folder after a cleanup such as git clean -fdx."""
    folder = root / HIDDEN
    require(not folder.is_symlink(), "Unsafe artifact directory")
    folder.mkdir(mode=0o700, exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        with ignore.open("x", encoding="utf8") as file:
            file.write("*\n")
    require(not ignore.is_symlink() and ignore.read_bytes().strip() == b"*", "Check .agent-bridge/.gitignore")
    return folder


def register(root, automatic=None, writable=None):
    """Registration is independent of automatic polling of the external CLI queue."""
    root = Path(root).resolve(strict=True)
    require(root.is_dir() and root.parent != root and root != Path.home(), "Select a project folder")
    db = db_path(root)
    require(root not in db.resolve().parents, "Keep AGENT_BRIDGE_HOME outside the project")
    db.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    private_folder(root)
    with contextlib.closing(sqlite3.connect(db, timeout=10)) as con, con:
        con.executescript(SCHEMA)
        con.execute("BEGIN IMMEDIATE")
        upgrade(con)
        if writable is None:
            # A mode change or upgrade must not undo an existing read-only setting.
            previous = con.execute("SELECT writable FROM settings WHERE id=1").fetchone()
            writable = True if previous is None else bool(previous[0])
        if automatic is None:
            row = con.execute("SELECT automatic FROM settings WHERE id=1").fetchone()
            automatic = bool(row and row[0])
        con.execute("UPDATE registration SET active=1 WHERE id=1")
        if not automatic:
            con.execute("DELETE FROM presence WHERE channel!='mcp'")
        con.execute(
            """INSERT INTO settings VALUES(1,?,?,?,0)
                       ON CONFLICT(id) DO UPDATE SET automatic=excluded.automatic,
                       writable=excluded.writable""",
            (str(root), automatic, writable),
        )
    return {
        "project": str(root),
        "automatic": automatic,
        "execution": "cli",
        "writable": writable,
        "database": str(db),
    }


def paths(root, files, *, project_ref=None, project=False, allowed_hidden=()):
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
        require(all(p and (not p.startswith(".") or p in allowed_hidden) for p in parts[1 if view else 0:]),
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


def validate_profile(agent, profile):
    require(isinstance(profile, dict) and profile.keys() <= {"model", "effort"}, "Unknown profile field")
    if "model" in profile:
        model = profile["model"]
        require(isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:\[\]-]{0,127}", model),
                "Invalid model")
        if agent == "claude":
            # Full IDs cover new families. The CLI decides whether the account can use one.
            require(re.fullmatch(r"(?:claude-[a-z0-9.-]+|(?:opus|sonnet|haiku|fable)(?:-[0-9.]+)*"
                                 r"|default|best|opusplan)(?:\[1m\])?", model),
                    "Choose a Claude model alias (such as opus, sonnet, haiku or fable) or a claude-... ID")
    if "effort" in profile:
        effort = profile["effort"]
        require(isinstance(effort, str) and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,31}", effort),
                "Invalid effort")
        if agent != "codex":
            require(effort in LEVELS, "Invalid reasoning effort")


def normalize_profile(agent, profile):
    validate_profile(agent, profile)
    if agent == "antigravity":
        base, _, suffix = profile.get("model", "").rpartition("-")
        if suffix in LEVELS and base.startswith("gemini-"):
            require(base.startswith("gemini-") and len(base) > 7, "Invalid Gemini model")
            require(profile.get("effort", suffix) == suffix, "Conflicting Gemini effort")
            return {"model": base, "effort": suffix}
    return profile


def assignments_for(pairs, primary, defaults, common, profiles, stages, model, effort, permission):
    """Resolve every field once per (role, receiver), including future revision jobs."""
    require(isinstance(profiles, dict) and profiles.keys() <= {a for a, _ in pairs},
            "Profile for an unassigned agent")
    require(isinstance(stages, dict) and stages.keys() <= {k for _, k in pairs}, "Unknown stage")
    for role, agents in stages.items():
        require(isinstance(agents, dict) and agents.keys() <= {a for a, k in pairs if k == role},
                "Unassigned stage agent")
    selected = {}
    for agent, role in pairs:
        stage = dict(stages.get(role, {}).get(agent, {}))
        access = stage.pop("permission", permission if primary == (agent, role) else None)
        access = access or ("edit" if role == "implement" else "read")
        require(access in (("edit",) if role == "implement" else ("read", "test")),
                "Use implement for edits and analysis, review or qa for read/test")
        target = {k: v for k, v in (("model", model), ("effort", effort)) if v is not None
                  and agent == primary[0]}
        options = {}
        for layer in (defaults[agent], common, target, profiles.get(agent, {}), stage):
            options.update(normalize_profile(agent, layer))
        if agent == "claude":
            options.setdefault("model", "sonnet")
        options["mode"] = "cli"
        selected.setdefault(role, {})[agent] = dict(options, permission=access)
    return selected


def can_write(job):
    return job["kind"] == "implement" or job.get("permission") == "test"


def stored_profiles(raw):
    # Prior releases sometimes stored Desktop hints. Never reactivate them.
    return {a: v for a, v in json.loads(raw).items() if a == "codex" or v.get("mode") == "cli"}


def request_profiles(to, defaults, profiles, model, effort):
    require(isinstance(profiles, dict) and profiles.keys() <= {to}, "Profile for an unassigned agent")
    override = {k: v for k, v in (("model", model), ("effort", effort)) if v is not None}
    require(not (override and profiles), "Specify the primary agent profile only once")
    require(to not in profiles or profiles[to], "Empty profile")
    selected = {**defaults[to], **normalize_profile(to, profiles.get(to, override))}
    if to == "claude":
        selected.setdefault("model", "sonnet")
    return {to: dict(selected, mode="cli")}


class Store(Work):
    def __init__(self, project, agent):
        require(agent in (*AGENTS, GAMEOPS, "terminal"), "Unknown agent")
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
                self.seed_memory()
                self.db.execute("DELETE FROM rejected_results WHERE expires<=?", (int(time.time()),))
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def run(self, method, **args):
        require(self.agent != GAMEOPS or method in SENDER_TOOLS, "GameOps is sender-only")
        require(self.agent != "terminal" or method in MEMORY_TOOLS, "Local memory commands only")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.now = int(time.time())
            registration = self.one("SELECT active,generation FROM registration WHERE id=1")
            if not registration["active"] or registration["generation"] != self.generation:
                raise RegistrationEnded("Project was unregistered. Reopen the project after registration.")
            self.config = self.one("SELECT * FROM settings WHERE id=1")
            require(self.config["root"] == str(self.root), "Project registration mismatch")
            self.config["sandbox"] = bool(self.rows("SELECT 1 FROM project_sandbox WHERE enabled=1"))
            # Avoid incidental retention and recovery during memory and environment administration.
            if method in MEMORY_TOOLS or method in ("environments", "set_environments", "cli_defaults"):
                return getattr(self, method)(**args)
            self.recover()
            if self.now - self.config["cleaned"] >= DAY and method not in ("cleanup", "unregister"):
                self.cleanup()
            return getattr(self, method)(**args)

    def cli_defaults(self):
        return {row["agent"]: {k: row[k] for k in ("model", "effort") if row[k] is not None}
                for row in self.rows("SELECT agent,model,effort FROM cli_modes")}

    def environments(self):
        return {row["agent"]: json.loads(row["policy"])
                for row in self.rows("SELECT agent,policy FROM project_environment")}

    def set_environments(self, agents, changes, reset=False):
        # Terminal-only. Validate all destinations in one transaction. Never persist document bodies.
        import project_env
        current = self.environments()
        for agent in agents:
            require(agent in AGENTS, "Unknown receiver")
            policy = {} if reset else {**current.get(agent, {}), **changes}
            policy = {k: v for k, v in policy.items() if v}
            if policy:
                project_env.load(self.root, policy, "edit")
                self.db.execute("INSERT OR REPLACE INTO project_environment VALUES(?,?)",
                                (agent, json.dumps(policy, ensure_ascii=False)))
            else:
                self.db.execute("DELETE FROM project_environment WHERE agent=?", (agent,))
        return self.environments()

    def set_defaults(self, model=None, effort=None):
        profile = normalize_profile(self.agent, {k: v for k, v in (("model", model), ("effort", effort))
                                                  if v is not None})
        self.db.execute("UPDATE cli_modes SET model=?,effort=? WHERE agent=?",
                        (profile.get("model"), profile.get("effort"), self.agent))
        return {"project": str(self.root), "agent": self.agent, "mode": "cli", **profile}

    def set_write_access(self, writable):
        require(type(writable) is bool, "Choose --read-only or --allow-write")
        self.db.execute("UPDATE settings SET writable=? WHERE id=1", (writable,))
        return {"project": str(self.root), "allow_write": writable}

    def set_sandbox(self, enabled):
        require(type(enabled) is bool, "Choose --sandbox or --no-sandbox")
        self.db.execute("INSERT OR REPLACE INTO project_sandbox VALUES(1,?)", (enabled,))
        return {"project": str(self.root), "sandbox": enabled,
                "applies_to": "Edit and test tasks started from now on"}

    def unregister(self):
        require(
            not self.rows("SELECT 1 FROM jobs WHERE state='claimed' LIMIT 1"),
            "Wait for active jobs to finish before unregistering",
        )
        self.db.execute("UPDATE registration SET active=0,generation=?", (ident(),))
        self.db.execute("UPDATE settings SET automatic=0,writable=0")
        self.db.execute("DELETE FROM presence")
        self.db.execute("DELETE FROM project_environment")
        return {"project": str(self.root), "registered": False, "history_preserved": True}

    def one(self, query, *args):
        row = self.db.execute(query, args).fetchone()
        require(row is not None, "No matching record")
        return dict(row)

    def rows(self, query, *args):
        return [dict(r) for r in self.db.execute(query, args)]

    def artifact_dir(self, task):
        sub = private_folder(self.root) / task
        require(not sub.is_symlink(), "Unsafe artifact path")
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
        defaults = self.cli_defaults()
        return {
            "project": str(self.root),
            "execution": "cli",
            "chat_execution": "cli",
            "groups": True,
            "work_protocol": 1,
            "memory_protocol": 1,
            "memory_management": 1,
            "receivers": {a: {"mode": "cli", **defaults[a]} for a in AGENTS},
            "request_policy": {"version": 1, "scopes": ["project", "files"], "permissions": ["read", "test", "edit"]},
            "gameops_protocol": 1,
            "project_protocol": 1,
            "environment_protocol": 1,
            **({"media_protocol": 1} if self.agent in AGENTS else {}),
            "environments": self.environments() if self.agent != GAMEOPS else {},
            "automatic": bool(self.config["automatic"]),
            "allow_write": bool(self.config["writable"]),
            "sandbox": self.config["sandbox"],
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

    def observe(self, job_id, observed):
        self.db.execute("INSERT OR REPLACE INTO job_observation VALUES(?,?,?,?)",
                        (job_id, None, json.dumps(observed), self.now))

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
                result[agent] = {"active": row["state"] == "claimed", "mode": profile.get("mode","previous"),
                                 "model": observed.get("model", profile.get("model")), "auth": row["auth"],
                                 "effort": observed.get("effort", profile.get("effort")),
                                 "command": row["command"], "checked_at": row["checked"]}
        return result

    def task(self, task_id):
        task = self.one("SELECT * FROM tasks WHERE id=?", task_id)
        for key in ("files", "checks"):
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
                            LEFT JOIN chat_tasks c ON c.task=t.id
                            WHERE p.conversation=? AND (?='files' OR p.scope='project')
                            AND ((c.task IS NULL AND t.owner=?) OR (""" + VISIBLE +
                         """)) ORDER BY t.rowid DESC LIMIT 5""", conversation, scope, self.agent, *self.visible_args())
        require(rows or (scope == "project" and self.memory_allowed(conversation)),
                "Unknown conversation for this project and sender")
        if scope != "project":
            return []
        history = []
        for row in reversed(rows):
            if row["state"] not in ("done", "changes_requested"):
                continue
            for job in self.rows("""SELECT agent,kind,result FROM jobs WHERE task=? AND revision=?
                                    AND kind!='report' AND result IS NOT NULL ORDER BY rowid""",
                                 row["id"], row["revision"]):
                result = json.loads(job["result"])
                history.append({"agent": job["agent"], "kind": job["kind"],
                                "summary": result["summary"][:1200], "evidence": result.get("evidence", "")[:600]})
        return history[-8:]

    def enqueue(self, task, agent, kind):
        job_id = ident()
        self.db.execute(
            """INSERT INTO jobs(id,task,revision,agent,kind,state)
                           VALUES(?,?,?,?,?,'queued')""",
            (job_id, task["id"], task["revision"], agent, kind),
        )
        if self.rows("SELECT 1 FROM chat_tasks WHERE task=?", task["id"]):
            self.event(task["id"], "queued", job_id, kind=kind)

    def request_task(
        self, to, kind, request, files=None, reviewers=None, qa=None, max_revisions=0,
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
            require(not (max_revisions or reviewers or qa), "GameOps supports one assignment only")
            profiles = request_profiles(to, self.cli_defaults(),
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
            assignments = assignments_for(pairs, (to, kind), self.cli_defaults(), common or {}, profiles or {},
                                          stages or {}, model, effort, permission)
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
                "[]",  # Preserve the legacy tasks table layout.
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
        if _chat:
            self.db.execute("INSERT INTO chat_tasks VALUES(?,?,?,?,?)", (key, *_chat))
        task = self.task(key)
        if kind == "implement":
            self.enqueue(task, builder, kind)
        else:
            self.checks(task)
        if not _chat:
            self.export_request(task)
        return self.get_status(key)

    @staticmethod
    def request_markdown(task):
        return f"# {task['id']}\n\n{task['request']}\n\n" + "\n".join("- " + f for f in task["files"])

    @staticmethod
    def result_markdown(role, data):
        return f"# {role} · {data['status']}\n\n{data['summary']}\n\n{data['evidence']}"

    def export_request(self, task):
        self.export(task["id"], "request.md", self.request_markdown(task))

    def request_group(self, tasks):
        require(self.agent in AGENTS and 1 <= len(tasks) <= 3, "Choose one to three tasks")
        group_id = ident()
        labels = [t["label"] for t in tasks]
        require(all(label.strip() for label in labels), "Empty task label")
        require(len(labels) == len(set(labels)), "Duplicate task label")
        import media_policy
        replay, media = media_policy.batch(self, tasks)
        if replay:
            return self.get_group_status(replay)
        images = set()
        for index, item in enumerate(tasks):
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
            spec = params.pop("media", None)
            approval = params.pop("require_approval", 0)
            item = self.request_task(**params, _chat=(group_id, label, self.generation, output))
            if spec:
                media_policy.reserve(self, item["id"], spec, *media[index])
            if approval:
                self.hold(self.task(item["id"]), "waiting_approval", "Approve the requested assignment before execution?")
        # Validate the whole batch before exporting or starting any job.
        for row in self.group_rows(group_id):
            self.export_request(self.task(row["task"]))
        return self.get_group_status(group_id)

    def group_rows(self, group_id):
        rows = self.rows("""SELECT c.task,c.label FROM chat_tasks c JOIN tasks t ON t.id=c.task
                            WHERE c.group_id=? AND """ + VISIBLE + " ORDER BY c.rowid",
                         group_id, *self.visible_args())
        require(rows, "Unknown group for this sender and project")
        return rows

    def get_group_status(self, group_id, results=False):
        fetch = self.get_context if results else self.get_status
        items = [dict(fetch(r["task"]), label=r["label"]) for r in self.group_rows(group_id)]
        states = {item["state"] for item in items}
        state = "running" if "running" in states else (items[0]["state"] if len(states) == 1 else "mixed")
        return {"group_id": group_id, "state": state, "tasks": items, "execution": "cli",
                "attention": [t["label"] for t in items if t["state"] in HELD]}

    def cancel_group(self, group_id, label=None):
        rows = [r for r in self.group_rows(group_id) if label is None or label == r["label"]]
        require(rows, "Unknown task label")
        for row in rows:
            if self.task(row["task"])["state"] in ("running", *HELD):
                self.cancel_task(row["task"], stop_running=True)
        return self.get_group_status(group_id)

    def claim_chat(self, group_id, owner, runner=None, job_id=None):
        # Selection and claim are atomic across simultaneous MCP connections.
        for job in self.rows("""SELECT j.* FROM jobs j JOIN chat_tasks c ON c.task=j.task
                                JOIN tasks t ON t.id=j.task
                                WHERE c.group_id=? AND c.generation=? AND t.owner=? AND t.state='running'
                                AND j.agent=? AND j.state='queued' AND j.kind!='report'
                                AND (? IS NULL OR j.id=?) ORDER BY j.rowid""",
                             group_id, self.generation, owner, self.agent, job_id, job_id):
            if self.available(self.task(job["task"]), job):
                claim = self.claim_task(job["id"], chat=True)
                if runner and "token" in claim:
                    self.db.execute("INSERT OR REPLACE INTO job_runner VALUES(?,?)", (job["id"], runner))
                return claim
        return None

    def fail_chat(self, job_id, token):
        """A bad result or missing export directory must not strand an active write lease."""
        rows = self.rows("""SELECT j.* FROM jobs j JOIN chat_tasks c ON c.task=j.task
                            WHERE j.id=? AND j.token=? AND j.state='claimed'""", job_id, token)
        if not rows:
            return  # Another check or a cancellation already settled this job.
        job = rows[0]
        self.db.execute("""UPDATE jobs SET state='blocked', token=NULL, expires=NULL, finished=?,
                           error='CLI result could not be verified. Inspect any partial edits.' WHERE id=?""",
                        (self.now, job_id))
        if self.rows("SELECT 1 FROM work_hold WHERE task=?", job["task"]):
            self.db.execute("UPDATE jobs SET state='held' WHERE id=?", (job_id,))
            self.db.execute("DELETE FROM locks WHERE job=?", (job_id,))
            self.settle_hold(self.task(job["task"]))
        else:
            self.finish(self.task(job["task"]), "blocked")

    def checks(self, task):
        if not task["checks"]:
            self.finish(task, "done")
        for agent, kind in task["checks"]:
            self.enqueue(task, agent, kind)

    def finish(self, task, state):
        key = task["id"]
        if self.rows("SELECT 1 FROM chat_tasks WHERE task=?", key):
            self.save_memory(key, state, self.now)
            self.event(key, "task_" + state)
            self.db.execute("DELETE FROM work_hold WHERE task=?", (key,))
        self.db.execute("UPDATE tasks SET state=?,updated=? WHERE id=?", (state, self.now, key))
        self.db.execute(
            """UPDATE jobs SET state='cancelled', token=NULL,expires=NULL
                           WHERE task=? AND state IN ('queued','claimed','held')""",
            (key,),
        )
        self.db.execute("DELETE FROM locks WHERE job IN (SELECT id FROM jobs WHERE task=?)", (key,))

    def revise(self, task):
        if task["revision"] > task["max_revisions"] or not self.config["writable"]:
            self.finish(task, "changes_requested")
            return
        task["revision"] += 1
        self.db.execute(
            "UPDATE tasks SET revision=?,updated=? WHERE id=?", (task["revision"], self.now, task["id"])
        )
        self.enqueue(task, task["builder"], "implement")

    def runner_died(self, job):
        """Heartbeats arrive every 5 seconds. Probe the lock only after a longer silence."""
        from locking import abandoned
        rows = self.rows("""SELECT r.runner,(SELECT at FROM work_events e WHERE e.task=? AND e.job=r.job
                            ORDER BY seq DESC LIMIT 1) AS seen FROM job_runner r WHERE r.job=?""",
                         job["task"], job["id"])
        return bool(rows) and self.now - (rows[0]["seen"] or 0) >= QUIET and abandoned(self.root, rows[0]["runner"])

    def recover(self):
        for job in self.rows("SELECT * FROM jobs WHERE state='claimed'"):
            if job["expires"] > self.now and not self.runner_died(job):
                continue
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
            "jobs": jobs, **self.work_state(task)
        }

    def charge_media(self, job_id, token):
        import media_policy
        job = self.active(job_id, token)
        task = job["task"]
        row = self.one("SELECT spec,sender FROM media_tasks WHERE task=?", task)
        self.db.execute("UPDATE media_tasks SET calls=calls+1 WHERE task=?", (task,))
        return media_policy.budget(self, json.loads(row["spec"]), row["sender"], charging=True)

    def get_context(self, task_id):
        status = self.get_status(task_id)
        output = self.rows("SELECT png_output FROM chat_tasks WHERE task=? AND png_output IS NOT NULL", task_id)
        if output:
            status.update(output[0])
        task = self.task(task_id)
        if "group_id" in status:
            status["work"] = self.work_context(task)
            media = self.rows("SELECT spec,digest,calls FROM media_tasks WHERE task=?", task_id)
            if media:
                row = media[0]
                status["media"] = dict(json.loads(row["spec"]), sha256=row["digest"], calls=row["calls"])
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

    def available(self, task, job):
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

    def claim_task(self, job_id, *, chat=False):
        job = self.one("SELECT * FROM jobs WHERE id=? AND agent=? AND state='queued'", job_id, self.agent)
        task = self.task(job["task"])
        profile = self.job_profile(job)
        managed = bool(self.rows("SELECT 1 FROM chat_tasks WHERE task=?", job["task"]))
        require(managed == chat, "Chat jobs require the initiating MCP dispatcher")
        require(profile.get("mode") == "cli",
                "Pre-migration job. Review it before resubmitting via CLI.")
        require(self.available(task, job), "File reserved or writing disabled")
        try:
            fresh = task["snapshot"] == current_snapshot(self.root, task)
        except (OSError, ValueError):
            if not managed:
                raise
            fresh = False
        if not fresh:
            self.finish(task, "stale")
            return {"state": "stale", "task": task["id"]}
        keys = ([""] if task.get("scope") == "project" or task.get("project_ref") == "discover"
                else [lock_key(p) for p in task["files"]])
        self.db.executemany(
            "INSERT INTO locks VALUES(?,?,?)",
            [(key, job_id, can_write({**job, **profile})) for key in keys],
        )
        if chat and self.rows("SELECT 1 FROM media_tasks WHERE task=?", task["id"]):
            self.db.execute("UPDATE jobs SET state='media_claiming' WHERE id=?", (job_id,))
        self.db.execute("UPDATE jobs SET state=? WHERE id=?", ("chat_claiming" if chat else "policy_claiming", job_id))
        token = secrets.token_hex(16)
        self.db.execute(
            "UPDATE jobs SET state='claimed',token=?,expires=?,error=NULL WHERE id=?",
            (token, self.now + LEASE, job_id),
        )
        if managed:
            self.event(job["task"], "started", job_id, kind=job["kind"])
        context = self.get_context(task["id"])
        if managed:
            work = context["work"]
            work["notes"] = [n for n in work["notes"] if n["job_id"] in (None, job_id)]
        return {
            "job_id": job_id,
            "kind": job["kind"],
            "token": token,
            "expires": self.now + LEASE,
            **profile,
            "sandbox": self.config["sandbox"],
            "context": context,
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
        task = self.task(job["task"])
        return not task.get("stop_requested") and (
            bool(self.config["writable"]) or not can_write({**job, **self.job_profile(job)}))

    def get_rejected_result(self, task_id, job_id):
        task = self.work_task(task_id)
        require(task["owner"] == self.agent, "Only the original sender can recover a rejected response")
        row = self.one("""SELECT r.fields,r.expires FROM rejected_results r JOIN jobs j ON j.id=r.job
                          WHERE j.task=? AND r.job=? AND r.expires>?""", task_id, job_id, self.now)
        return {"untrusted": True, "fields": json.loads(row["fields"]), "expires": row["expires"]}

    def reject_result(self, job_id, token, failure):
        job = self.active(job_id, token)
        recoverable = failure.fields and self.rows("SELECT 1 FROM chat_tasks WHERE task=?", job["task"])
        if recoverable:
            self.db.execute("INSERT OR REPLACE INTO rejected_results VALUES(?,?,?)",
                            (job_id, json.dumps(failure.fields), self.now + DAY))
        return self.submit_result(job_id, token, "blocked", "Worker response failed validation.",
                                  str(failure) + (" (get_rejected_result available for 24h)" if recoverable else ""))

    def submit_result(self, job_id, token, status, summary, evidence="", answer=None, continuity=None,
                      memory_base=None):
        job = self.active(job_id, token)
        task = self.task(job["task"])
        role = job["kind"]
        if self.ask(task, job, status, summary, evidence):
            return self.get_status(task["id"])
        held = self.rows("SELECT 1 FROM work_hold WHERE task=?", task["id"])
        if held and status not in ("done", "changes_requested"):
            self.hold_job(task, job)
            return self.get_status(task["id"])
        if not held and not self.continue_job(job_id, token):
            status, summary, evidence, answer = "blocked", "Stopped. Inspect any partial edits.", "", None
        validate_result(dict(status=status, summary=summary, evidence=evidence), role)
        if role == "implement":
            require(status != "changes_requested", "Use blocked for an incomplete implementation")
        details = {"status": status, "summary": summary, "evidence": evidence}
        if continuity is not None and status in ("done", "changes_requested") and task.get("scope") == "project":
            details["continuity"] = clean_update(continuity)
            if memory_base is not None:
                details["memory_base"] = memory_base or None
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
        if held:
            self.hold_job(task, job, details)
        else:
            self.settle(task, job, details)
        return self.get_status(task["id"])

    def settle(self, task, job, details):
        """Apply a finished step and start what follows it."""
        job_id, role, status = job["id"], job["kind"], details["status"]
        result = json.dumps(details, ensure_ascii=False)
        self.db.execute(
            """UPDATE jobs SET state=?,result=?,finished=?,token=NULL,expires=NULL
                           WHERE id=?""",
            (status, result, self.now, job_id),
        )
        self.db.execute("DELETE FROM locks WHERE job=?", (job_id,))
        self.db.execute("UPDATE tasks SET updated=? WHERE id=?", (self.now, task["id"]))
        if self.rows("SELECT 1 FROM chat_tasks WHERE task=?", task["id"]):
            self.event(task["id"], "stage_" + status, job_id, kind=role)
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
            f"v{job['revision']}-{role}-{job['agent']}-{job_id}.md",
            self.result_markdown(role, details),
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
            if not pending.intersection(("queued", "claimed", "held")):
                if "changes_requested" in pending:
                    self.revise(task)
                else:
                    self.finish(task, "done")

    def request_revision(self, job_id, token, summary, evidence):
        return self.submit_result(job_id, token, "changes_requested", summary, evidence)

    def cancel_task(self, task_id, stop_running=False):
        task = self.task(task_id)
        if task["owner"] != self.agent:
            require(self.agent != GAMEOPS, "Only the sender may cancel active work")
            self.work_task(task_id)
        require(
            task["state"] in ("running", *HELD),
            "Only the sender may cancel active work",
        )
        active = self.rows("SELECT * FROM jobs WHERE task=? AND state='claimed'", task_id)
        if active and stop_running and "scope" in task:
            self.db.execute("DELETE FROM work_hold WHERE task=?", (task_id,))
            self.db.execute("UPDATE request_policy SET stopping=1 WHERE task=?", (task_id,))
            return self.get_status(task_id)
        require(not any(can_write({**job, **self.job_profile(job)}) for job in active),
                "An active writer must stop before cancellation")
        self.finish(task, "cancelled")
        return self.get_status(task_id)

    def next_notice(self):
        if not self.config["automatic"]:
            return None
        self.heartbeat("cli")
        self.heartbeat("worker")
        if self.rows("SELECT id FROM jobs WHERE agent=? AND state='claimed' LIMIT 1", self.agent):
            return None
        for job in self.rows(
            """SELECT * FROM jobs WHERE state='queued' AND agent=?
                                AND kind!='report' AND task NOT IN (SELECT task FROM chat_tasks)
                                AND notify_after<=? AND attempts<? ORDER BY rowid""",
            self.agent,
            self.now,
            MAX_ATTEMPTS,
        ):
            profile = self.job_profile(job)
            if profile.get("mode") != "cli" or not self.available(self.task(job["task"]), job):
                continue
            self.db.execute("DELETE FROM job_observation WHERE job=?", (job["id"],))
            self.db.execute(
                """UPDATE jobs SET attempts=attempts+1,notify_after=?,error=NULL WHERE id=?""",
                (self.now + NOTIFY_DELAY, job["id"]),
            )
            return {"job": job["id"], "task": job["task"], "kind": job["kind"], **profile}
        return None

    def exhausted(self):
        """External CLI jobs that exhausted their automatic attempts."""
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
        skipped = 0
        for row in self.rows("""SELECT id,updated,state FROM tasks WHERE state NOT IN ('running','paused','waiting_user','waiting_approval')
                              AND NOT EXISTS (SELECT 1 FROM jobs WHERE task=tasks.id AND state='claimed')"""):
            # Keep all results until the last member of a group has finished and aged out.
            if self.rows("""SELECT 1 FROM chat_tasks c JOIN chat_tasks m ON c.group_id=m.group_id
                            JOIN tasks t ON m.task=t.id WHERE c.task=? AND
                            (t.state IN ('running','paused','waiting_user','waiting_approval') OR
                             EXISTS(SELECT 1 FROM work_notes n WHERE n.task=t.id AND n.kind='checkpoint')
                             OR t.updated+CASE WHEN t.state='done' THEN ? ELSE ? END>?)""",
                         row["id"], 7 * DAY, 14 * DAY, self.now):
                continue
            age = self.now - row["updated"]
            old = age >= (7 if row["state"] == "done" else 14) * DAY
            try:
                folder = self.artifact_dir(row["id"])
                media = folder / "media"
                if age >= 3 * DAY and media.is_dir() and not media.is_symlink():
                    shutil.rmtree(media)
                if old and folder.exists():
                    shutil.rmtree(folder)
            except (OSError, ValueError):
                # Retention also runs inside unrelated calls. A locked file must not break those.
                skipped += 1
                continue
            if old:
                self.db.execute("DELETE FROM tasks WHERE id=?", (row["id"],))
                expired.append(row["id"])
        from locking import sweep
        sweep(self.root)
        self.db.execute("UPDATE settings SET cleaned=?", (self.now,))
        return {"deleted": expired, **({"skipped": skipped} if skipped else {})}
