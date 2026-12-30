"""Explicit per-receiver project inputs. No workspace discovery or native config imports."""

import contextlib
import os
import re
import secrets
import stat

from continuity import _SECRET, mask
from store import AGENTS, Store, lock_key, paths, require

FIELDS = ("instructions", "skills", "mcp_read", "mcp_edit")
HIDDEN = (".agents", ".claude", ".agent", ".codex", ".gemini")
MAX_DOCUMENT = 64 * 1024
MAX_TOTAL = 128 * 1024
TOOL = re.compile(r"[A-Za-z0-9_-]{1,80}/[A-Za-z0-9_-]{1,100}")


def add_commands(commands, doctor):
    env = commands.add_parser("environment", help="Show or replace selected project inputs for receiving CLIs")
    env.add_argument("--project", default=".")
    env.add_argument("--reset", action="store_true", help="Clear all selections for the chosen receivers")
    for key, help_text in zip(FIELDS, (
        "Project-relative AGENTS.md, CLAUDE.md or GEMINI.md",
        "Project-relative skills/<name>/SKILL.md",
        "Trusted read-only server/tool pairs. Allows these tools even on read tasks",
        "Trusted server/tool pairs for project edits only",
    )):
        env.add_argument("--" + key.replace("_", "-"), nargs="+", action="extend",
                         help=help_text + ". Use off to clear this list")
    for cmd in (env, doctor):
        cmd.add_argument("--agent", choices=AGENTS, action="append", help="Receiver (repeatable, default all)")
    doctor.add_argument("--environment", action="store_true", help="Check selected resources at one registered root")
    doctor.add_argument("--native", action="store_true", help="Also query CLI skill and plugin inventories")
    doctor.add_argument("--live", action="store_true", help="Run a read-only model turn per configured CLI (uses quota)")
    doctor.add_argument("--probe-mcp", metavar="SERVER/TOOL", action="append",
                        help="Also call this explicitly trusted zero-argument read tool with {} (repeatable)")


def validate(policy):
    require(isinstance(policy, dict) and policy.keys() <= set(FIELDS), "Invalid environment policy")
    for key, values in policy.items():
        require(isinstance(values, list) and len(values) <= 32
                and all(isinstance(v, str) for v in values), "Invalid environment list (maximum 32 entries)")
        require(len(set(map(lock_key, values))) == len(values), "Duplicate environment selection")
        for name in values:
            parts = name.split("/")
            if key.startswith("mcp"):
                require(TOOL.fullmatch(name) and "__" not in name
                        and "agentbridge" not in re.sub("[^a-z0-9]", "", parts[0].lower()),
                        "Use an exact non-bridge MCP server/tool name")
                continue
            require(all(c.isprintable() for c in name), "Invalid document path")
            if key == "instructions":
                require(parts[-1] in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"),
                        "Choose AGENTS.md, CLAUDE.md or GEMINI.md")
            else:
                require(len(parts) >= 3 and parts[-3] == "skills" and parts[-1] == "SKILL.md"
                        and not parts[-2].startswith("."), "Choose skills/<name>/SKILL.md")
    require(not set(policy.get("mcp_read", ())).intersection(policy.get("mcp_edit", ())),
            "Choose either read or edit for each MCP tool")


def document(root, name):
    try:
        paths(root, [name], allowed_hidden=HIDDEN)
        path = root / name
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= MAX_DOCUMENT,
                "Use a regular, unlinked document of at most 64 KiB")
        with path.open("rb") as handle:
            require(os.path.samestat(info, os.fstat(handle.fileno())), "Document changed during access")
            raw = handle.read(MAX_DOCUMENT + 1)
        body = raw.decode("utf-8-sig")
        require(len(raw) <= MAX_DOCUMENT and body.strip() and "\0" not in body, "Empty, binary or oversized document")
        require("-----BEGIN" not in body and _SECRET.sub(mask, body) == body, "Possible credential in document")
        return body
    except (OSError, RuntimeError, UnicodeError):
        raise ValueError("Missing, inaccessible or invalid UTF-8 document: " + name) from None
    except ValueError as exc:
        raise ValueError(f"{exc}: {name}") from None


def load(root, policy, permission, *, receipts=None):
    """Build the same ephemeral input for real tasks and diagnostics, including references by path."""
    validate(policy)
    payload = {}
    size = 0
    for key in ("instructions", "skills"):
        for name in policy.get(key, ()):
            body = document(root, name)
            size += len(body.encode("utf8"))
            require(size <= MAX_TOTAL, "Shared documents exceed 128 KiB")
            entry = {"path": name, "content": body}
            if receipts is not None:
                receipts[name] = entry["receipt"] = secrets.token_hex(12)
            payload.setdefault(key, []).append(entry)
    tools = list(policy.get("mcp_read", ()))
    if permission == "edit":
        tools.extend(policy.get("mcp_edit", ()))
    if tools:
        payload["mcp"] = tools
    return payload


def command(args, root):
    targets = list(dict.fromkeys(args.agent or AGENTS))
    with contextlib.closing(Store(root, "codex")) as store:
        if args.command == "environment":
            changes = {k: [] if v == ["off"] else v for k in FIELDS if (v := getattr(args, k)) is not None}
            require(not (args.reset and changes), "Use --reset alone")
            policies = (store.run("set_environments", agents=targets, changes=changes, reset=args.reset)
                        if changes or args.reset else store.run("environments"))
            return {"project": str(root), "receivers": {a: policies.get(a, {}) for a in targets}}
        policies = store.run("environments")
        defaults = store.run("cli_defaults")
    import environment_check
    return environment_check.diagnose(args, root, targets, policies, defaults)
