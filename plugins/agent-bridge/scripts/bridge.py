#!/usr/bin/env python3
"""Agent Bridge entry point. Run with Python 3.9+ in isolated mode."""

import argparse
import contextlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

sys.path.insert(0, str(Path(__file__).resolve().parent))

import accounts
import doctor
import installer
import memory_cli
import project_env
from memory_admin import status_lines
import subscription
from chat import Chat
from protocol import call, serve
from store import (
    AGENTS,
    GAMEOPS,
    Store,
    project_root,
    projects,
    register,
    require,
)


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
    installer.write_catalog(root, "agent-bridge-local")
    return {"marketplace": str(root), "plugin": str(root / "plugins" / "agent-bridge")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    memory_cli.add_commands(commands)
    bundle = commands.add_parser("local-market", help="Prepare an isolated local plugin catalog")
    bundle.add_argument("destination")
    commands.add_parser("cli-config", help="Create missing per-agent command files without overwriting customizations")
    defaults = commands.add_parser("defaults", help="Set the CLI model and effort for future jobs. Omit both to reset.")
    defaults.add_argument("agent", choices=AGENTS)
    defaults.add_argument("--project", default=".")
    probe = commands.add_parser("check-cli", help="Check the official CLI login without a model turn")
    probe.add_argument("agent", choices=AGENTS)
    for command in (defaults, probe):
        command.add_argument("--model")
        command.add_argument("--effort")
    watch_cli = commands.add_parser("watch-cli", help="Poll the external CLI queue only. Not required for chat requests.")
    watch_cli.add_argument("agent", choices=AGENTS, nargs="?")
    watch_cli.add_argument("--project", default=".")
    watch_cli.add_argument("--once", action="store_true")
    commands.add_parser("projects", help="List registrations, permissions and CLI settings")
    setup = commands.add_parser("setup", help="Install sender plugins and register the project")
    setup.add_argument("--project", help="Exact folder (default: the registration or Git root of this one)")
    setup.add_argument("--only", action="append", choices=installer.STEPS, help="Limit to a step (repeatable)")
    check = commands.add_parser("doctor", help="Explain each connection and what to do next")
    check.add_argument("--project", help="Exact folder (default: every registered project)")
    project_env.add_commands(commands, check)
    remove = commands.add_parser("prune", help="Remove disabled older installations of this plugin")
    for command in (setup, check, remove):
        command.add_argument("--json", action="store_true", help="Machine-readable result")
    for command in (setup, remove):
        command.add_argument("--clis", help=argparse.SUPPRESS)
    init = commands.add_parser(
        "init",
        help="Register a workspace (writes enabled by default), or replace its automation policy",
        description="New projects allow writes. Existing projects keep their write policy unless overridden.",
    )
    init.add_argument(
        "--auto", action="store_true", help="Enable polling for the external CLI queue"
    )
    permissions = commands.add_parser(
        "permissions", help="Change the project write policy or the CLI sandbox"
    )
    permissions.add_argument("--project", default=".")
    isolation = permissions.add_mutually_exclusive_group()
    isolation.add_argument("--sandbox", action="store_true", default=None,
                           help="Block writes outside the project and network access in edit and test tasks")
    isolation.add_argument("--no-sandbox", dest="sandbox", action="store_false",
                           help="Run edit and test tasks without a sandbox (default)")
    for command in (init, permissions, setup):
        access = command.add_mutually_exclusive_group()
        access.add_argument(
            "--read-only",
            dest="allow_write",
            action="store_false",
            help="Block new implementations and automatic edits",
        )
        access.add_argument(
            "--allow-write", action="store_true", help="Allow implementation and revision tasks"
        )
        command.set_defaults(allow_write=None)
    init.add_argument(
        "--manual", action="store_true", help="Disable external queue polling (default: preserve setting)"
    )
    for name in (
        "init",
        "mcp",
        "status",
        "retry",
        "cleanup",
        "call",
        "unregister",
        "resolve",
    ):
        sub = init if name == "init" else commands.add_parser(name)
        sub.add_argument("--project", default=None if name == "mcp" else ".")
        if name in ("mcp", "call"):
            sub.add_argument("agent", choices=(*AGENTS, GAMEOPS) if name == "call" else AGENTS)
        if name == "call":
            sub.add_argument("tool")
            sub.add_argument("arguments", nargs="?", default="{}", help="JSON object (use - for stdin)")
        if name == "status":
            sub.add_argument("task", nargs="?")
            sub.add_argument("--json", action="store_true", help="Print account and project memory status as JSON")
            sub.add_argument("--local", action="store_true", help="Project ledger only. Skip account probes.")
            sub.add_argument("--text", action="store_true", help="Show a readable status including project memory")
        if name == "retry":
            sub.add_argument("job", nargs="?", help="Default: every job whose delivery failed")
    args = parser.parse_args()
    if args.command == "permissions" and args.allow_write is None and args.sandbox is None:
        permissions.error("choose --read-only, --allow-write, --sandbox or --no-sandbox")
    os.umask(0o077)
    return execute(args)


def manage(args):
    if args.command == "doctor":
        # A folder that does not exist yet is reported as unregistered.
        report = doctor.diagnose(Path(args.project).expanduser().resolve() if args.project else None)
        return report if args.json else print(doctor.text(report))
    clis = json.loads(args.clis) if args.clis else None
    if args.command == "prune":
        result = installer.prune(clis)
        summary = doctor.prune_text(result)
    else:
        root = project_path(args.project) if args.project else installer.choose_root(".")
        result = installer.setup(root, writable=args.allow_write, only=args.only, clis=clis)
        summary = doctor.setup_text(result, doctor.diagnose(root) if not args.only else None)
    if args.json:
        return result
    print(summary)
    if not result["ok"]:
        raise SystemExit(1)


def execute(args):
    if args.command in ("help", "memory"):
        return memory_cli.run(args, project_path)
    if args.command == "cli-config":
        return subscription.init_config()
    if args.command == "check-cli":
        profile = {k: v for k, v in (("model", args.model), ("effort", args.effort)) if v is not None}
        return subscription.check(args.agent, profile)
    if args.command == "local-market":
        return local_market(args.destination)
    if args.command == "projects":
        return projects()
    if args.command == "environment" or (args.command == "doctor" and args.environment):
        return project_env.command(args, project_path(args.project or "."))
    if args.command == "doctor":
        require(not (args.live or args.native or args.probe_mcp or args.agent),
                "Use doctor --environment for receiver checks")
    if args.command in ("setup", "doctor", "prune"):
        return manage(args)
    root = project_path(args.project) if args.project else None
    if args.command == "watch-cli":
        return subscription.watch(root, args.agent, args.once)
    if args.command == "mcp":
        return serve(args.agent, root)
    if args.command == "init":
        require(not (args.manual and args.auto), "Choose --manual or --auto")
        return register(root, args.auto if args.auto or args.manual else None, args.allow_write)
    report = None
    if args.command == "status" and not args.task and not args.local:
        report = accounts.status(root)
        if args.text or (Path(sys.argv[0]).name == "agent-bridge" and not args.json):
            return print(accounts.text(report))
        if not report["project"]:
            return report
    if args.command in ("resolve", "call", "status"):
        root = project_root(root)
    if args.command == "call":
        if args.agent == GAMEOPS:
            require(args.arguments == "-", "Use stdin for GameOps requests")
            require(Path(args.project).is_absolute(), "GameOps requires an absolute project path")
            if args.tool != "resolve_project":
                require(root == project_path(args.project), "Use the registered GameOps root")
        params = json.loads(sys.stdin.buffer.read() if args.arguments == "-" else args.arguments)
        require(isinstance(params, dict), "Expected JSON object")
        if args.tool == "list_projects":
            return call(args.agent, args.tool, params, root)
        params["project"] = str(root)
        if args.agent == GAMEOPS:
            return call(args.agent, args.tool, params, root)
        # A one-shot sender has no persistent MCP session to drive follow-up stages.
        with contextlib.closing(Chat()) as chat:
            result = call(args.agent, args.tool, params, root, chat=chat)
            if args.tool in ("request_task", "request_group", "resume_task", "approve_task", "respond_task"):
                group = result
                while group["state"] == "running" and not group.get("attention"):
                    group = call(args.agent, "wait_for_group",
                                 {"project": str(root), "group_id": result["group_id"]}, root, chat=chat)
                if args.tool == "request_group" or "tasks" not in group:
                    return group
                return next(t for t in group["tasks"] if t["id"] == result["id"])
            return result
    with contextlib.closing(Store(root, getattr(args, "agent", "codex"))) as store:
        if args.command == "defaults":
            return store.run("set_defaults", model=args.model, effort=args.effort)
        if args.command == "permissions":
            result = {}
            if args.allow_write is not None:
                result.update(store.run("set_write_access", writable=args.allow_write))
            if args.sandbox is not None:
                result.update(store.run("set_sandbox", enabled=args.sandbox))
            return result
        if args.command == "unregister":
            return store.run("unregister")
        if args.command == "resolve":
            return {"project": str(store.root)}
        if args.command == "status":
            if args.task:
                return store.run("get_context", task_id=args.task)
            agents = store.run("list_agents")
            memory = store.run("memory_stats")
            if args.text:
                return print("\n".join([str(root), *status_lines(memory)]))
            return {
                **agents,
                **(report or {}),
                "memory": memory,
                "tasks": store.rows(
                    """SELECT t.id,t.owner,t.state,t.revision,t.updated,c.group_id,c.label,
                              (SELECT event FROM work_events e WHERE e.task=t.id ORDER BY seq DESC LIMIT 1) AS latest
                       FROM tasks t LEFT JOIN chat_tasks c ON c.task=t.id
                       ORDER BY t.updated DESC,t.rowid DESC LIMIT 50"""
                ),
            }
        if args.command == "retry":
            return store.run("retry", job_id=args.job)
        if args.command == "cleanup":
            return store.run("cleanup")


if __name__ == "__main__":
    # Pipes on Windows can otherwise use a legacy code page, corrupting JSON and Korean paths.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        output = main()
        if output is not None:
            print(json.dumps(output, ensure_ascii=False, indent=2))
    except (ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        sys.exit(130)
