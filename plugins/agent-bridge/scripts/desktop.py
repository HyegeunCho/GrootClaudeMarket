"""Opt-in, project-scoped desktop sessions driven by the Antigravity App sidecar."""

import contextlib
import errno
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

from receivers import AppServer, claude_notice, dispatch, wake_antigravity
from store import AGENTS, RegistrationEnded, Store, db_path, project_root, require

WELCOME = "This is a dedicated Agent Bridge chat. Reply only 'Ready'. Do not use tools or read files."
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, sqlite3.Error)


def exclusive(root, agent):
    """One receiver per project and app. Never hold a SQLite transaction across an app call."""
    return file_lock(db_path(root).parent / (agent + ".lock"))


@contextlib.contextmanager
def file_lock(path):
    """Yield whether the lock was acquired. The OS releases it on process exit."""
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            # Windows can lock a byte beyond EOF. All receivers reserve the same byte.
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                yield False
                return
            try:
                yield True
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True


def label(store):
    name = re.sub(r"[^\w .-]", "_", store.root.name)[:48]
    return f"Agent Bridge · {name} · {db_path(store.root).parent.name[:8]}"


def export_sidecar(store, destination, additional=(), plugin=None):
    """Freeze the explicitly selected roots in the same reviewable manifest as the command."""
    require(store.run("chat"), "Register this project with --desktop first")
    roots = [store.root, *additional]
    require(len(set(roots)) == len(roots), "Duplicate workspace")
    for root in additional:
        with contextlib.closing(Store(root, "antigravity")) as other:
            require(other.run("chat"), f"Register {root} with --desktop first")
    folder = Path(destination).expanduser().resolve()
    require(
        not any(folder.is_relative_to(root) for root in roots),
        "Keep Sidecar configuration outside the project",
    )
    plugin = plugin or Path(__file__).resolve().parents[1]
    config = json.loads((plugin / "sidecars/inbox/sidecar.json").read_text(encoding="utf8"))
    config.pop("arguments")
    config["display_name"] = label(store) + (f" +{len(additional)}" if additional else "")
    uris = [root.as_uri() for root in roots]
    config["args"] = [
        "-I",
        "-B",
        str(plugin / "scripts/bridge.py"),
        "watch",
        "antigravity",
        "--sidecar",
        "--project",
        uris[0],
    ]
    for uri in uris[1:]:
        config["args"].extend(["--also", uri])
    config["agent_permissions"]["workspace_uris"] = uris
    folder.mkdir(parents=True, mode=0o700)
    with (folder / "sidecar.json").open("x", encoding="utf8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
    return {
        "sidecar": str(folder),
        "project": str(store.root),
        "projects": list(map(str, roots)),
        "requires_review": True,
    }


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


CONNECTION = ("agent-bridge connect", "agent-bridge disconnect")
SETUP = ("agent-bridge setup", "agent-bridge setup --read-only")
COMMANDS = (*CONNECTION, *SETUP, "agent-bridge doctor", "agent-bridge status", "agent-bridge prune")


def manage(command, cwd, session):
    """Setup commands typed by the user. The model neither chooses nor runs them."""
    import doctor
    import installer

    if command == "agent-bridge status":
        import accounts
        return {"decision": "block", "reason": accounts.text(accounts.status(Path(cwd)))}
    if command == "agent-bridge prune":
        return {"decision": "block", "reason": doctor.prune_text(installer.prune())}
    root = installer.choose_root(cwd)
    if command == "agent-bridge doctor":
        # Blocking shows the report without a model call.
        known = db_path(root).is_file()
        return {"decision": "block", "reason": doctor.text(doctor.diagnose(root if known else None))}
    try:
        result = installer.setup(root, writable=False if command.endswith("--read-only") else None)
    except ValueError as exc:
        return {"decision": "block", "reason": str(exc)}
    problem = ""
    try:
        with contextlib.closing(Store(root, "claude")) as store, exclusive(root, "claude") as acquired:
            require(acquired, "Claude receiver busy. Try connecting again shortly.")
            if "claude" in store.run("cli_modes"):
                return {"decision": "block", "reason": doctor.setup_text(result, doctor.diagnose(root))}
            store.run("bind_claude", session=session)
    except (ValueError, OSError) as exc:
        problem = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    summary = doctor.setup_text(result, doctor.diagnose(root), connected=not problem)
    if problem:
        return {"decision": "block", "reason": f"{summary}\n\nClaude 수신 연결 실패: {problem}"}
    return context(
        "Agent Bridge setup already ran and this session is connected. Show the user the report below "
        "as it is. Do not run tools. The Stop hook handles waiting.\n\n" + summary
    )


def context(message):
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": message}}


def claude_hook(data, wait=False, once=False):
    """Only the local Code session that opted in may receive an idle wake-up."""
    cwd = data.get("cwd")
    session = conversation_id(data.get("session_id"))
    event = data.get("hook_event_name")
    if event == "PreToolUse" and session and data.get("tool_name", "").endswith("__claim_task"):
        args = data.get("tool_input", {})
        project = args.get("project")
        if (not isinstance(project, str) or not Path(project).is_absolute() or not isinstance(cwd, str)
                or not re.fullmatch("[a-f0-9]{24}", args.get("job_id", ""))):
            return
        try:
            root = project_root(cwd)
            if root != Path(project).resolve():
                return
            with contextlib.closing(Store(root, "claude")) as store:
                reason = store.run("observe_desktop", session=session, job_id=args["job_id"],
                                   model=data.get("model"), effort=(data.get("effort") or {}).get("level"))
            if reason:
                return {"decision": "block", "reason": reason}
        except (ValueError, OSError):
            return
        return
    if not session or not isinstance(cwd, str) or not Path(cwd).is_absolute() or data.get("agent_id"):
        return
    command = data.get("prompt") if event == "UserPromptSubmit" else None
    if event == "UserPromptSubmit":
        command = command.strip() if isinstance(command, str) else None
        if command not in COMMANDS:
            return
        if command not in CONNECTION:
            return manage(command, cwd, session)
    try:
        root = project_root(cwd)
        store = Store(root, "claude")
    except (ValueError, OSError):
        if command:
            return {"decision": "block", "reason": "등록되지 않은 폴더입니다. agent-bridge setup을 보내면 등록하고 연결합니다."}
        return
    with contextlib.closing(store):
        if wait:
            if event not in ("SessionStart", "Stop"):
                return
            waiter = store.run("arm_claude", session=session)
            while waiter:
                result = store.run("poll_claude", session=session, waiter=waiter)
                if result.get("entry"):
                    # asyncRewake delivers only the reference to the owning session.
                    print(claude_notice(root, result["entry"]), file=sys.stderr, flush=True)
                    raise SystemExit(2)
                if once or result.get("stop"):
                    return
                time.sleep(3)
            return
        if command:
            try:
                with exclusive(root, "claude") as acquired:
                    require(acquired, "Claude receiver busy. Try connecting again shortly.")
                    state = store.run(
                        "bind_claude", session=session, disconnect=command.endswith("disconnect")
                    )
            except ValueError as exc:
                return {"decision": "block", "reason": str(exc)}
            return context(
                f"Agent Bridge is {state['state']}. Acknowledge only. "
                "Do not run tools. The Stop hook handles waiting."
            )
        if event in ("SessionStart", "SessionEnd"):
            store.run(
                "claude_lifecycle",
                session=session,
                pid=int(os.environ.get("CLAUDE_PID") or os.getppid()),
                started=event == "SessionStart",
            )
            if event == "SessionStart" and data.get("source") in ("startup", "resume"):
                if store.run("claude_vacant", session=session):
                    return {
                        "systemMessage": f"Agent Bridge: {root.name}의 Claude 수신이 끊겨 있습니다. "
                        "이 대화에서 이어받으려면 agent-bridge connect를 보내세요."
                    }


def hook(agent, data):
    """Ignore unrelated sessions. Never save or forward hook prompts or transcripts."""
    if agent == "claude":
        return claude_hook(data)
    text = data.get("lastUserInput")
    if not isinstance(text, str) or not text.startswith(("Agent Bridge [", "Agent Bridge delivery.")):
        return
    session = conversation_id(data.get("conversationId"))
    if not session or data.get("rootConversationId", session) != session:
        return
    delivery = None
    prefix = "Agent Bridge delivery. Use the agent-bridge skill and its MCP claim_task with "
    if text.startswith(prefix):
        try:
            delivery, _ = json.JSONDecoder().raw_decode(text[len(prefix):])
        except ValueError:
            return
        if not isinstance(delivery, dict) or not isinstance(delivery.get("job_id"), str):
            return
    for folder in data.get("workspacePaths", []):
        if not isinstance(folder, str) or not Path(folder).is_absolute():
            continue
        root = Path(folder).resolve()
        if not db_path(root).is_file():
            continue
        with contextlib.closing(Store(root, agent)) as store:
            if delivery and delivery.get("project") == str(root):
                store.run("observe_desktop", session=session, job_id=delivery["job_id"], model=data.get("modelName"))
                return
            chat = store.run("chat")
            if chat and text.rstrip() == welcome(chat["nonce"]) and chat["session"] in (None, session):
                if chat["phase"] == "creating":
                    store.run("update_chat", nonce=chat["nonce"], session=session, phase="ready")
                store.run("baseline", session=session, model=data.get("modelName"))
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
        if k not in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_API_KEY")
        and not k.startswith(("OPENAI_", "GEMINI_API_", "GOOGLE_API_KEY"))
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
    # This checks only the optional bootstrap CLI. Desktop may use another account.
    try:
        auth = json.loads(claude_cli(store.root, "auth", "status", "--json"))
        signed_in = isinstance(auth, dict) and auth.get("loggedIn") is True
    except (OSError, ValueError, subprocess.SubprocessError):
        signed_in = False
    if not signed_in:
        store.run(
            "update_chat",
            nonce=nonce,
            phase="awaiting_connection",
            error="Use agent-bridge connect in a local Claude Desktop Code session. CLI login unavailable.",
        )
        return
    name = f"{label(store)} · {nonce[:12]}"
    if chat["phase"] == "new":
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
            if store.agent in store.run("cli_modes"):
                return True
            store.run("heartbeat", channel="sidecar")
            phase = chat["phase"]
            nonce = chat["nonce"]
            if store.agent == "claude":
                if store.run("listener") or store.native_only or phase == "awaiting_connection":
                    return True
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
            except RegistrationEnded:
                return
            except ERRORS as exc:
                message = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                if isinstance(exc, subprocess.CalledProcessError):
                    message = f"{self.store.agent} {exc.cmd[1]} exited {exc.returncode}. Check login and project trust."
                print(f"{self.store.agent}: {message}", file=sys.stderr, flush=True)
                try:
                    chat = self.store.run("chat")
                except RegistrationEnded:
                    return  # A registration can be removed while the listener sleeps.
                if not chat:
                    return
                self.store.run("update_chat", nonce=chat["nonce"], error=message[:300])
                delay = 30
            if once:
                return
            time.sleep(delay)


def supervise(roots, executable, once):
    def worker(root, agent):
        try:
            with contextlib.closing(Store(root, agent)) as store:
                Desktop(store, executable).listen(once)
        except RegistrationEnded:
            return
        except ERRORS as exc:
            print(f"{root} ({agent}): {exc}", file=sys.stderr, flush=True)

    # Independent loops keep notifications flowing while a long Codex turn is running.
    threads = [
        threading.Thread(target=worker, args=(root, agent), name=f"{agent}-{root.name}")
        for root in roots
        for agent in AGENTS
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
