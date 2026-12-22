#!/usr/bin/env python3
"""Agent Bridge entry point. Run with Python 3.9+ in isolated mode."""

import argparse
import contextlib
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

sys.path.insert(0, str(Path(__file__).resolve().parent))

from desktop import exclusive, export_sidecar, hook, supervise
from protocol import call, serve
from receivers import codex_binary, dispatch
from store import AGENTS, Store, db_path, register, require


def project_path(value):
    if value.startswith("file:"):
        uri = urlsplit(value)
        require(
            uri.netloc in ("", "localhost") and not uri.query and not uri.fragment, "Use a local workspace"
        )
        value = url2pathname(uri.path)
    return Path(value).expanduser().resolve(strict=True)


def local_market(destination):
    """Package a separate local catalog without rebinding an existing Git marketplace."""
    source = Path(__file__).resolve().parents[1]
    root = Path(destination).expanduser().resolve()
    require(source not in root.parents, "Select a new directory outside the plugin")
    root.mkdir(mode=0o700, parents=True)
    target = root / "plugins" / "agent-bridge"
    target.mkdir(parents=True)
    for name in (".claude-plugin", ".codex-plugin", ".antigravity-plugin", "sidecars", "skills", "scripts"):
        shutil.copytree(source / name, target / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("codex.mcp.json", "mcp_config.json", "hooks.json", "README.md"):
        shutil.copyfile(source / name, target / name)
    manifest = json.loads((target / ".claude-plugin/plugin.json").read_text(encoding="utf8"))
    catalog = {
        "name": "agent-bridge-local",
        "owner": {"name": "Groot"},
        "plugins": [
            {
                "name": "agent-bridge",
                "description": manifest["description"],
                "source": "./plugins/agent-bridge",
            }
        ],
    }
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin/marketplace.json").write_text(json.dumps(catalog, indent=2), encoding="utf8")
    return {"marketplace": str(root), "plugin": str(target)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    bundle = commands.add_parser("local-market", help="Prepare an isolated local plugin catalog")
    bundle.add_argument("destination")
    event = commands.add_parser("session-hook", help="Desktop session lifecycle callback")
    event.add_argument("agent", choices=("claude", "antigravity"))
    init = commands.add_parser("init", help="Register a trusted workspace, or replace its automation policy")
    init.add_argument(
        "--auto", action="store_true", help="Allow receivers to wake sessions for this workspace"
    )
    init.add_argument("--allow-write", action="store_true", help="Allow implementation and revision tasks")
    init.add_argument("--desktop", action="store_true", help="Enable automatic dedicated chats via Sidecar")
    for name in ("init", "mcp", "watch", "status", "retry", "cleanup", "call", "reset-chat", "sidecar"):
        sub = init if name == "init" else commands.add_parser(name)
        sub.add_argument("--project", default=None if name == "mcp" else ".")
        if name in ("watch", "mcp", "call", "reset-chat"):
            sub.add_argument("agent", choices=AGENTS)
        if name == "call":
            sub.add_argument("tool")
            sub.add_argument("arguments", nargs="?", default="{}", help="JSON object (use - for stdin)")
        if name == "status":
            sub.add_argument("task", nargs="?")
        if name == "retry":
            sub.add_argument("job")
        if name == "sidecar":
            sub.add_argument("destination", help="New standalone Sidecar directory for another project")
        if name == "watch":
            sub.add_argument("--sidecar", action="store_true", help="Run from the Antigravity App Sidecar")
            sub.add_argument("--host-pid", default="", help=argparse.SUPPRESS)
            sub.add_argument("--once", action="store_true")
            sub.add_argument("--conversation", help="Optional Antigravity conversation ID")
            sub.add_argument("--codex-bin", help="Absolute path to the official Codex CLI")
    args = parser.parse_args()
    os.umask(0o077)
    if args.command == "local-market":
        return local_market(args.destination)
    if args.command == "session-hook":
        hook(args.agent, json.load(sys.stdin))
        return {}
    root = project_path(args.project) if args.project else None
    if args.command == "mcp":
        return serve(args.agent, root)
    if args.command == "init":
        require(not args.desktop or os.name == "posix", "Desktop mode requires macOS or Linux")
        return register(root, args.auto, args.allow_write, args.desktop)
    if args.command == "call":
        params = json.loads(sys.stdin.read() if args.arguments == "-" else args.arguments)
        require(isinstance(params, dict), "Expected JSON object")
        return call(args.agent, args.tool, dict(params, project=str(root)), root)
    if args.command == "watch" and args.agent != "codex" and not db_path(root).exists():
        # Global desktop plugins may start before project registration.
        return
    with contextlib.closing(Store(root, getattr(args, "agent", "codex"))) as store:
        if args.command == "status":
            if args.task:
                return store.run("get_context", task_id=args.task)
            return {
                **store.run("list_agents"),
                "tasks": store.rows(
                    "SELECT id,owner,state,revision,updated FROM tasks ORDER BY updated DESC LIMIT 50"
                ),
            }
        if args.command == "retry":
            return store.run("retry", job_id=args.job)
        if args.command == "sidecar":
            return export_sidecar(store, args.destination)
        if args.command == "reset-chat":
            with exclusive(root, args.agent) as acquired:
                require(acquired, "Receiver busy. Try again later.")
                return store.run("reset_chat")
        if args.command == "cleanup":
            return store.run("cleanup")
        executable = args.codex_bin or codex_binary()
        settings = store.run("list_agents")
        if not settings["automatic"]:
            if args.agent != "codex":
                return
            raise ValueError("Automatic delivery disabled. Register this workspace with --auto first.")
        desktop = settings["desktop"]
        if desktop and args.agent == "antigravity" and args.sidecar:
            return supervise(root, executable, args.once)
        if desktop and args.agent != "claude":
            raise ValueError("Desktop receivers are managed by the Antigravity App Sidecar")
        host_pid = os.environ.get("CLAUDE_PID") or args.host_pid
        monitor_pid = int(host_pid) if host_pid.isdecimal() else os.getppid()
        while True:
            dispatched = dispatch(
                store,
                executable,
                args.conversation,
                session=os.environ.get("CLAUDE_CODE_SESSION_ID") if desktop else None,
                monitor_pid=monitor_pid if desktop else None,
            )
            if args.once:
                return
            if not store.config["automatic"] or bool(store.run("chat")) != desktop:
                return
            time.sleep(1 if dispatched else 3)


if __name__ == "__main__":
    try:
        output = main()
        if output is not None:
            print(json.dumps(output, ensure_ascii=False, indent=2))
    except (ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        sys.exit(130)
