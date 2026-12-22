"""Opt-in, project-scoped desktop sessions driven by the Antigravity App sidecar."""

import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from receivers import AppServer, dispatch, wake_antigravity
from store import AGENTS, Store, db_path, require

WELCOME = "This is a dedicated Agent Bridge chat. Reply only 'Ready'. Do not use tools or read files."
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, sqlite3.Error)


@contextlib.contextmanager
def exclusive(root, agent):
    """The OS releases this lock on process exit. Never hold a SQLite transaction across an app call."""
    require(os.name == "posix", "Desktop mode requires macOS or Linux")
    import fcntl

    with (db_path(root).parent / (agent + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def label(store):
    name = re.sub(r"[^\w .-]", "_", store.root.name)[:48]
    return f"Agent Bridge · {name}"


def export_sidecar(store, destination):
    """Generate a second workspace-scoped sidecar. Only the app can enable it after review."""
    require(store.run("chat"), "Register this project with --desktop first")
    folder = Path(destination).expanduser().resolve()
    require(store.root not in folder.parents, "Keep Sidecar configuration outside the project")
    plugin = Path(__file__).resolve().parents[1]
    config = json.loads((plugin / "sidecars/inbox/sidecar.json").read_text(encoding="utf8"))
    config.pop("arguments")
    config["display_name"] = label(store)
    uri = store.root.as_uri()
    config["args"] = [
        "-I",
        "-B",
        str(plugin / "scripts/bridge.py"),
        "watch",
        "antigravity",
        "--sidecar",
        "--project",
        uri,
    ]
    config["agent_permissions"]["workspace_uris"] = [uri]
    folder.mkdir(parents=True, mode=0o700)
    with (folder / "sidecar.json").open("x", encoding="utf8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
    return {"sidecar": str(folder), "project": str(store.root), "requires_review": True}


def start_codex(store, chat, binary):
    # A named empty thread can be resumed but may be absent from thread/list.
    with contextlib.closing(AppServer(binary, store.root)) as server:
        server.initialize()
        if chat["session"]:
            # Recover an interrupted setup without repeating the model turn.
            tid = server.open_thread(store.root, "startup", session=chat["session"])
        else:
            store.run("update_chat", nonce=chat["nonce"], phase="creating")
            tid = server.open_thread(store.root, "startup", persistent=True)
            store.run("update_chat", nonce=chat["nonce"], session=tid)
            result = server.execute(tid, {"message": WELCOME})
            require(result["status"] == "done", "Codex setup failed")
        server.rpc("thread/name/set", {"threadId": tid, "name": label(store)})
        store.run("update_chat", nonce=chat["nonce"], phase="ready")


def conversation_id(value):
    if isinstance(value, str):
        try:
            parsed = str(uuid.UUID(value))
            if parsed == value.lower():
                return parsed
        except ValueError:
            pass
    return None


def welcome(nonce):
    return f"Agent Bridge [{nonce}]\n{WELCOME}"


def hook(agent, data):
    """Ignore unrelated sessions. Never save or forward hook prompts or transcripts."""
    if agent == "claude":
        cwd = data.get("cwd")
        if cwd and Path(cwd).is_absolute():
            root = Path(cwd).resolve()
            if db_path(root).is_file():
                with contextlib.closing(Store(root, agent)) as store:
                    store.run(
                        "claude_lifecycle",
                        session=data.get("session_id"),
                        pid=int(os.environ.get("CLAUDE_PID") or os.getppid()),
                        started=data.get("hook_event_name") == "SessionStart",
                    )
        return
    text = data.get("lastUserInput")
    if not isinstance(text, str) or not text.startswith("Agent Bridge ["):
        return
    session = conversation_id(data.get("conversationId"))
    if not session or data.get("rootConversationId", session) != session:
        return
    for folder in data.get("workspacePaths", []):
        if not isinstance(folder, str) or not Path(folder).is_absolute():
            continue
        root = Path(folder).resolve()
        if not db_path(root).is_file():
            continue
        with contextlib.closing(Store(root, agent)) as store:
            chat = store.run("chat")
            if chat and chat["phase"] == "creating" and text.rstrip() == welcome(chat["nonce"]):
                store.run("update_chat", nonce=chat["nonce"], session=session, phase="ready")
                return


def start_antigravity(store, chat):
    require(shutil.which("agentapi"), "Run inside an enabled Antigravity App Sidecar")
    nonce = chat["nonce"]
    store.run("update_chat", nonce=nonce, phase="creating")
    output = wake_antigravity(welcome(nonce)).decode("utf8", errors="replace").strip()
    # The documented hook is authoritative when agentapi prints no machine-readable ID.
    if output.startswith("{"):
        try:
            data = json.loads(output)
            output = data.get("conversationId") or data.get("conversation_id")
        except ValueError:
            return
    session = conversation_id(output)
    if session:
        store.run("update_chat", nonce=nonce, session=session, phase="ready")


def claude_cli(root, *args):
    binary = shutil.which("claude") or str(Path.home() / ".local/bin/claude")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_"))
        and k not in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_OAUTH_TOKEN")
    }
    return subprocess.run(
        [binary, *args],
        cwd=root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        check=True,
        timeout=30,
        text=True,
    ).stdout


def prepare_claude(store, chat):
    """Create one uniquely named local CLI session, then transfer only that finished session to Desktop."""
    nonce = chat["nonce"]
    name = f"{label(store)} · {nonce[:12]}"
    if chat["phase"] == "new":
        require(
            shutil.which("claude") or (Path.home() / ".local/bin/claude").is_file(),
            "Install the official Claude Code CLI",
        )
        store.run("update_chat", nonce=nonce, phase="creating")
        claude_cli(store.root, "--bg", "--name", name, WELCOME)
        return
    if chat["phase"] == "creating":
        rows = json.loads(claude_cli(store.root, "agents", "--json", "--all", "--cwd", str(store.root)))
        candidates = [
            r
            for r in rows
            if r.get("kind") == "background"
            and r.get("name") == name
            and Path(r["cwd"]).resolve() == store.root
        ]
        require(len(candidates) == 1, "Cannot identify the dedicated Claude bootstrap session")
        row = candidates[0]
        session = conversation_id(row.get("sessionId"))
        require(session, "Waiting for Claude session ID")
        if row.get("state") == "working":
            return
        require(
            row.get("state") == "done" and row.get("status") in (None, "idle"),
            "Claude setup needs attention in claude agents",
        )
        short = row["id"]
        require(
            re.fullmatch(r"[a-zA-Z0-9_-]+", short)
            and not short.startswith("-")
            and sum(r.get("id") == short for r in rows) == 1,
            "Ambiguous Claude job ID",
        )
        store.run("update_chat", nonce=nonce, phase="handoff", session=session)
        if row.get("pid"):
            # --desktop --resume rejects live CLI sessions. Only stop our idle setup turn.
            claude_cli(store.root, "stop", short)
        return
    session = chat["session"]
    require(conversation_id(session), "Invalid Claude session ID")
    store.run("update_chat", nonce=nonce, phase="opening")
    try:
        claude_cli(store.root, "--desktop", "--resume", session)
    except (OSError, subprocess.CalledProcessError):
        store.run("update_chat", nonce=nonce, phase="handoff")
        raise


class Desktop:
    def __init__(self, store, binary):
        self.store = store
        self.binary = binary
        self.opened = None

    def tick(self):
        store = self.store
        with exclusive(store.root, store.agent) as acquired:
            if not acquired:
                return True
            chat = store.run("chat")
            if not chat:
                return False
            store.run("heartbeat", channel="sidecar")
            phase = chat["phase"]
            nonce = chat["nonce"]
            if store.agent == "claude":
                if phase in ("opening", "ready"):
                    if store.now - chat["updated"] < 90:
                        if phase == "ready" and not chat["error"]:
                            self.opened = None
                        return True
                    require(self.opened != nonce, "Waiting for the Claude Desktop plugin monitor")
                if phase in ("handoff", "closed", "opening", "ready"):
                    self.opened = nonce
                prepare_claude(store, chat)
            elif phase == "ready":
                dispatch(store, self.binary, session=chat["session"])
            elif store.agent == "codex" and (phase == "new" or chat["session"]):
                start_codex(store, chat, self.binary)
            elif phase == "new":
                start_antigravity(store, chat)
            elif not chat["error"] and store.now - chat["updated"] > 90:
                raise ValueError("Creation unconfirmed. Inspect the app before using reset-chat.")
            return True

    def listen(self, once):
        while True:
            delay = 3
            try:
                if not self.tick():
                    return
            except ERRORS as exc:
                message = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                if isinstance(exc, subprocess.CalledProcessError):
                    message = f"{self.store.agent} {exc.cmd[1]} exited {exc.returncode}. Check login and project trust."
                print(f"{self.store.agent}: {message}", file=sys.stderr, flush=True)
                chat = self.store.run("chat")
                if not chat:
                    return
                self.store.run("update_chat", nonce=chat["nonce"], error=message[:300])
                delay = 30
            if once:
                return
            time.sleep(delay)


def supervise(root, executable, once):
    def worker(agent):
        with contextlib.closing(Store(root, agent)) as store:
            Desktop(store, executable).listen(once)

    # Independent loops keep notifications flowing while a long Codex turn is running.
    threads = [threading.Thread(target=worker, args=(agent,), name=agent) for agent in AGENTS]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
