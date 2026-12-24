#!/usr/bin/env python3
"""Agent Bridge entry point. Run with Python 3.9+ in isolated mode."""

import argparse
import contextlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

sys.path.insert(0, str(Path(__file__).resolve().parent))

import accounts
import doctor
import installer
import subscription
from desktop import claude_hook, exclusive, export_sidecar, hook, supervise
from protocol import call, serve
from receivers import codex_binary, dispatch
from store import (
    AGENTS,
    GAMEOPS,
    RegistrationEnded,
    Store,
    db_path,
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
    bundle = commands.add_parser("local-market", help="Prepare an isolated local plugin catalog")
    bundle.add_argument("destination")
    event = commands.add_parser("session-hook", help="Desktop session lifecycle callback")
    event.add_argument("agent", choices=("claude", "antigravity"))
    wait = commands.add_parser("claude-wait", help="Claude Code asyncRewake callback")
    wait.add_argument("--once", action="store_true")
    commands.add_parser("cli-config", help="Create missing per-agent command files without overwriting customizations")
    mode = commands.add_parser("mode", help="Choose a receiver for one agent in a registered project")
    mode.add_argument("agent", choices=AGENTS)
    mode.add_argument("mode", choices=("desktop", "cli"))
    mode.add_argument("--project", default=".")
    probe = commands.add_parser("check-cli", help="Check the official CLI login without a model turn")
    probe.add_argument("agent", choices=AGENTS)
    for command in (mode, probe):
        command.add_argument("--model")
        command.add_argument("--effort")
    watch_cli = commands.add_parser("watch-cli", help="Run receivers using each selected CLI's own login or API")
    watch_cli.add_argument("agent", choices=AGENTS, nargs="?")
    watch_cli.add_argument("--project", default=".")
    watch_cli.add_argument("--once", action="store_true")
    commands.add_parser("projects", help="List registrations, permissions and recent receivers")
    setup = commands.add_parser("setup", help="Install, register and prepare receivers in one step")
    setup.add_argument("--project", help="Exact folder (default: the registration or Git root of this one)")
    setup.add_argument("--only", action="append", choices=installer.STEPS, help="Limit to a step (repeatable)")
    check = commands.add_parser("doctor", help="Explain each connection and what to do next")
    check.add_argument("--project", help="Exact folder (default: every registered project)")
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
        "--auto", action="store_true", help="Allow receivers to wake sessions for this workspace"
    )
    permissions = commands.add_parser(
        "permissions", help="Change write access without changing receivers or chats"
    )
    permissions.add_argument("--project", default=".")
    for command in (init, permissions, setup):
        access = command.add_mutually_exclusive_group(required=command is permissions)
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
        "--manual", action="store_true", help="Turn automatic delivery off (default: keep the current mode)"
    )
    init.add_argument("--desktop", action="store_true", help="Enable automatic dedicated chats via Sidecar")
    init.add_argument(
        "--claude-native", action="store_true", help="Bind Claude Desktop directly without CLI bootstrap"
    )
    for name in (
        "init",
        "mcp",
        "watch",
        "status",
        "retry",
        "cleanup",
        "call",
        "reset-chat",
        "sidecar",
        "unregister",
        "resolve",
    ):
        sub = init if name == "init" else commands.add_parser(name)
        sub.add_argument("--project", default=None if name == "mcp" else ".")
        if name in ("watch", "mcp", "call", "reset-chat"):
            sub.add_argument("agent", choices=(*AGENTS, GAMEOPS) if name == "call" else AGENTS)
        if name == "mcp":
            sub.add_argument("--legacy", action="store_true", help="Use the old receiver queue for older clients")
        if name == "call":
            sub.add_argument("tool")
            sub.add_argument("arguments", nargs="?", default="{}", help="JSON object (use - for stdin)")
        if name == "status":
            sub.add_argument("task", nargs="?")
            sub.add_argument("--json", action="store_true", help="Print account status as JSON")
            sub.add_argument("--local", action="store_true", help="Project ledger only. Skip account probes.")
            sub.add_argument("--text", action="store_true", help="Show a readable account summary")
        if name == "retry":
            sub.add_argument("job", nargs="?", help="Default: every job whose delivery failed")
        if name == "sidecar":
            sub.add_argument("destination", help="New standalone Sidecar directory for another project")
        if name in ("sidecar", "watch"):
            sub.add_argument(
                "--also", action="append", default=[], help="Additional reviewed desktop workspace"
            )
        if name == "watch":
            sub.add_argument("--sidecar", action="store_true", help="Run from the Antigravity App Sidecar")
            sub.add_argument("--host-pid", default="", help=argparse.SUPPRESS)
            sub.add_argument("--once", action="store_true")
            sub.add_argument("--conversation", help="Optional Antigravity conversation ID")
            sub.add_argument("--codex-bin", help="Absolute path to the official Codex CLI")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        return execute(args)
    except RegistrationEnded:
        if args.command not in ("claude-wait", "session-hook", "watch"):
            raise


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
    if args.command == "cli-config":
        return subscription.init_config()
    if args.command == "check-cli":
        profile = {k: v for k, v in (("model", args.model), ("effort", args.effort)) if v is not None}
        return subscription.check(args.agent, profile)
    if args.command == "local-market":
        return local_market(args.destination)
    if args.command == "projects":
        return projects()
    if args.command in ("setup", "doctor", "prune"):
        return manage(args)
    if args.command == "claude-wait":
        return claude_hook(json.load(sys.stdin), wait=True, once=args.once)
    if args.command == "session-hook":
        return hook(args.agent, json.load(sys.stdin)) or {}
    if args.command == "watch" and args.also:
        require(
            args.agent == "antigravity" and args.sidecar and args.project,
            "Multiple roots require an explicit Antigravity Sidecar project",
        )
        roots = []
        for value in (args.project, *args.also):
            try:
                root = project_path(value)
                # Never map a removed/replaced workspace URI onto another registered directory.
                require(root.as_uri() == value, "Use the reviewed canonical workspace URI")
                if root not in roots:
                    roots.append(root)
            except (ValueError, OSError, RuntimeError) as exc:
                print(f"Skipping unavailable Sidecar workspace: {exc}", file=sys.stderr)
        return supervise(roots, args.codex_bin or codex_binary(), args.once)
    root = project_path(args.project) if args.project else None
    if args.command == "watch-cli":
        return subscription.watch(root, args.agent, args.once)
    if args.command == "mcp":
        return serve(args.agent, root, legacy=args.legacy)
    if args.command == "init":
        require(not args.desktop or os.name in ("posix", "nt"), "Unsupported desktop platform")
        require(not args.manual or not (args.auto or args.desktop), "Choose --manual or an automatic mode")
        automatic = args.auto if args.auto or args.desktop or args.manual else None
        return register(root, automatic, args.allow_write, args.desktop, args.claude_native)
    report = None
    if args.command == "status" and not args.task and not args.local:
        report = accounts.status(root)
        if args.text or (Path(sys.argv[0]).name == "agent-bridge" and not args.json):
            return print(accounts.text(report))
        if not report["project"]:
            return report
    if args.command in ("resolve", "call", "status") or (args.command == "watch" and args.agent == "claude"):
        try:
            root = project_root(root)
        except ValueError:
            if args.command == "watch":
                return
            raise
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
        return call(args.agent, args.tool, dict(params, project=str(root)), root)
    if args.command == "watch" and args.agent != "codex" and not db_path(root).exists():
        # Global desktop plugins may start before project registration.
        return
    with contextlib.closing(Store(root, getattr(args, "agent", "codex"))) as store:
        if args.command == "mode":
            with exclusive(root, args.agent) as acquired:
                require(acquired, "Receiver busy. Try again later.")
                return store.run("set_mode", mode=args.mode, model=args.model, effort=args.effort)
        if args.command == "permissions":
            return store.run("set_write_access", writable=args.allow_write)
        if args.command == "unregister":
            return store.run("unregister")
        if args.command == "resolve":
            return {"project": str(store.root)}
        if args.command == "status":
            if args.task:
                return store.run("get_context", task_id=args.task)
            return {
                **store.run("list_agents"),
                **(report or {}),
                "tasks": store.rows(
                    "SELECT id,owner,state,revision,updated FROM tasks ORDER BY updated DESC LIMIT 50"
                ),
            }
        if args.command == "retry":
            return store.run("retry", job_id=args.job)
        if args.command == "sidecar":
            return export_sidecar(store, args.destination, [project_path(v) for v in args.also])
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
            return supervise([root], executable, args.once)
        if settings["receivers"][args.agent]["mode"] == "cli":
            if args.host_pid or args.sidecar:
                return
            raise ValueError("Use watch-cli for the configured CLI receiver")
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
            if (not store.config["automatic"] or bool(store.run("chat")) != desktop
                    or args.agent in store.run("cli_modes")):
                return
            time.sleep(1 if dispatched else 3)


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
