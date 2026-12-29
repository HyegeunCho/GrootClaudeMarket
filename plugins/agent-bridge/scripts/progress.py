"""Translate public CLI events without storing commands, tool payloads, text or reasoning."""

import json
import os
import queue
import stat
import threading
import time
from pathlib import Path

from store import can_write, paths, require


IGNORED = {"node_modules", "Library", "Temp", "obj", "dist", "build", "DerivedData", "__pycache__"}
CATEGORIES = {
    "read": "read", "read_file": "read", "view_file": "read", "grep": "search",
    "glob": "search", "grep_search": "search", "find_by_name": "search", "list_dir": "search",
    "bash": "command", "commandexecution": "command", "run_command": "command", "powershell": "command",
    "edit": "edit", "write": "edit", "write_file": "edit", "filechange": "edit",
    "notebookedit": "edit", "notebook_edit": "edit", "write_to_file": "edit", "replace_file_content": "edit",
    "multi_replace_file_content": "edit", "sed_file": "edit", "edit_file": "edit",
    "imagegeneration": "image", "generate_image": "image", "mcptoolcall": "mcp", "call_mcp_tool": "mcp",
    "websearch": "search", "web_search": "search", "search_web": "search", "webfetch": "search",
    "read_url_content": "search",
}
PATH_KEYS = ("file_path", "path", "Path", "AbsolutePath", "TargetFile", "notebook_path")


def inventory(root, context):
    """Bounded metadata sampling. No Git commands, file contents or hidden folders."""
    found = {}
    partial = False

    def add(path):
        nonlocal partial
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                found[path.relative_to(root).as_posix()] = (info.st_size, info.st_mtime_ns, info.st_ino)
        except FileNotFoundError:
            pass
        except OSError:
            partial = True

    if context["scope"] == "files":
        for name in context["files"]:
            path = root / name
            if not any(p.is_symlink() for p in path.parents if p != root):
                add(path)
        return found, partial

    def error(_):
        nonlocal partial
        partial = True

    count = 0
    for folder, dirs, names in os.walk(root, onerror=error, followlinks=False):
        folder = Path(folder)
        if folder != root and (".git" in dirs or ".git" in names or ".agent-bridge" in dirs):
            dirs.clear()
            continue
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in IGNORED
                         and not (folder / d).is_symlink()
                         and not getattr(folder / d, "is_junction", lambda: False)())
        count += 1
        for name in sorted(names):
            if not name.startswith("."):
                add(folder / name)
                count += 1
            if count >= 20000:
                break
        if count >= 20000:
            partial = True
            break
    return found, partial


class Progress:
    def __init__(self, store, claim):
        self.store = store
        self.context = claim["context"]
        self.receipt = {"job_id": claim["job_id"], "token": claim["token"]}
        self.next_tick = time.monotonic() + 5
        self.halt = claim.get("_halt")
        self.inherit = claim.get("_inherit", ())
        self.previous = inventory(store.root, self.context) if can_write(claim) else None
        self.count = 0
        self.steps = set()
        self.record("preparing")

    def record(self, event, **detail):
        self.store.run("record_progress", **self.receipt, event=event, detail=detail)

    def changes(self):
        if self.previous is None:
            return
        old, was_partial = self.previous
        new, partial = inventory(self.store.root, self.context)
        self.previous = new, partial
        paths = sorted(f for f in old.keys() | new.keys() if old.get(f) != new.get(f))
        if paths or (partial and self.count == 0):
            items = [{"path": f, "change": "created" if f not in old else "deleted" if f not in new else "modified"}
                     for f in paths[:50]]
            self.record("files", files=items, partial=partial or was_partial or len(paths) > 50)

    def check(self):
        if self.halt and self.halt.is_set():
            return False
        if not self.store.run("continue_job", **self.receipt):
            return False
        if time.monotonic() >= self.next_tick:
            self.next_tick = time.monotonic() + 5
            self.record("heartbeat")
            self.changes()
        return True

    def target(self, data):
        """Keep only a verified project-relative file path. Never log raw arguments."""
        if not isinstance(data, dict):
            return {}
        args = data.get("input") or data.get("args") or data
        if not isinstance(args, dict):
            return {}
        value = next((args[key] for key in PATH_KEYS if args.get(key)), None)
        if not isinstance(value, str) or len(value) > 512:
            return {}
        try:
            path = Path(value)
            if path.is_absolute():
                path = path.relative_to(self.store.root)
            name = path.as_posix()
            if self.context["scope"] == "files" and name not in self.context["files"]:
                return {}
            paths(self.store.root, [name])
            return {"path": name}
        except (OSError, RuntimeError, ValueError):
            return {}

    def observe(self, obj):
        if not isinstance(obj, dict) or self.count >= 500:
            return
        kind = obj.get("event") or obj.get("type") or obj.get("method")
        if kind in ("init", "turn/started") or (kind == "system" and obj.get("subtype") == "init"):
            self.record("cli_ready")
        elif kind in ("item/started", "item/completed"):
            item = obj.get("params", {}).get("item", {})
            name = str(item.get("type", "")).lower()
            if name in CATEGORIES:
                changes = item.get("changes")
                target = changes[0] if isinstance(changes, list) and changes else item
                self.record("tool_started" if kind == "item/started" else "tool_finished",
                            category=CATEGORIES[name], **self.target(target))
        elif kind in ("tool_call", "tool_use", "tool_start", "tool_result", "tool_response", "tool_end"):
            data = obj.get(kind) or obj
            name = str(data.get("name", data.get("tool_name", ""))).lower() if isinstance(data, dict) else ""
            start = kind in ("tool_call", "tool_use", "tool_start")
            category = CATEGORIES.get(name, "tool")
            self.record("tool_started" if start else "tool_finished", category=category,
                        **(self.target(data) if category in ("read", "edit") else {}))
        elif kind == "step_update":
            # Antigravity repeats a step while it runs. Record its start and its end once.
            step = obj.get(kind)
            state = step.get("state") if isinstance(step, dict) else None
            if state not in ("ACTIVE", "DONE", "ERROR") or step.get("step_type") != "tool":
                return
            key = (str(step.get("conversation_id")), str(step.get("step_index")), state == "ACTIVE")
            if key in self.steps:
                return
            self.steps.add(key)
            category = CATEGORIES.get(str(step.get("tool_name", "")).lower(), "tool")
            info = step.get("tool_info")
            args = {"input": info.get("parameters")} if isinstance(info, dict) else {}
            self.record("tool_started" if state == "ACTIVE" else "tool_finished", category=category,
                        **(self.target(args) if category in ("read", "edit") else {}))
        elif kind in ("assistant", "user"):
            message = obj.get("message") or {}
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") in ("tool_use", "tool_result"):
                        self.observe(block)
            return
        else:
            return
        self.count += 1


def stream(process, body, check, agent, progress):
    """Read NDJSON while the CLI is alive. SQLite work stays on the owning thread.

    There is no time limit: builds can be long and silent. Heartbeats renew the lease until a stop request.
    """
    lines = queue.Queue(maxsize=64)
    stop = threading.Event()

    def produce():
        try:
            for line in process.stdout:
                if not line.strip():
                    continue
                while not stop.is_set():
                    try:
                        lines.put(line, timeout=0.1)
                        break
                    except queue.Full:
                        continue
                if stop.is_set():
                    break
        finally:
            while not stop.is_set():
                try:
                    lines.put(None, timeout=0.1)
                    break
                except queue.Full:
                    pass

    def write():
        try:
            process.stdin.write(body)
            process.stdin.close()
        except (OSError, ValueError):
            pass

    threading.Thread(target=produce, daemon=True).start()
    threading.Thread(target=write, daemon=True).start()
    saved = []
    expected = 1 if agent == "claude" else 2
    next_check = 0
    grace = None
    eof = False
    try:
        while True:
            now = time.monotonic()
            if now >= next_check:
                if not check():
                    # Do not discard a finished result because the CLI needs a moment to exit.
                    grace = grace or now + 3
                    require(len(saved) == expected and now < grace,
                            "Job stopped or permission revoked. Inspect partial edits.")
                next_check = now + 0.25
            if eof:
                if process.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            try:
                line = lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is None:
                eof = True
                continue
            obj = json.loads(line)
            require(isinstance(obj, dict), "Invalid CLI stream")
            progress.observe(obj)
            if agent == "claude":
                if obj.get("type") == "result" or "structured_output" in obj:
                    saved.append(line)
            elif obj.get("event") in ("init", "result"):
                saved.append(line)
            require(len(saved) <= expected, "Unexpected extra CLI result")
        require(process.returncode == 0, "CLI failed. Check login, permissions, model and effort.")
        require(len(saved) == expected, "Missing CLI result")
        return b"\n".join(saved).decode("utf8")
    finally:
        stop.set()
