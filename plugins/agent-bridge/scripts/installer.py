"""One-step setup of the three desktop apps from this copy of the plugin.

Standard library only and no shell, so the same code runs on macOS, Windows and Linux.
Raw CLI output is never returned: it may contain account details or private paths.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote

from store import AGENTS, HIDDEN, Store, project_root, projects_dir, register, require

PLUGIN = Path(__file__).resolve().parents[1]
FILES = (
    ".antigravity-plugin/plugin.json",
    ".claude-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    "codex.mcp.json",
    "cli/claude.json",
    "cli/codex.json",
    "cli/antigravity.json",
    "scripts/subscription.py",
    "scripts/accounts.py",
    "scripts/usage_panel.py",
    "hooks.json",
    "mcp_config.json",
    "README.md",
    "scripts/bridge.py",
    "scripts/desktop.py",
    "scripts/doctor.py",
    "scripts/installer.py",
    "scripts/protocol.py",
    "scripts/chat.py",
    "scripts/receivers.py",
    "scripts/store.py",
    "sidecars/inbox/sidecar.json",
    "skills/agent-bridge/SKILL.md",
)
# The name never contains a version. Every update reuses the one catalog and registration.
MARKET = "agent-bridge-desktop"
# Catalogs created by earlier releases. They only ever contained this plugin.
OLD_MARKET = re.compile(r"agent-bridge-local(-\d+)*")
STEPS = (*AGENTS, "project", "sidecar")
TITLES = {
    "codex": "Codex",
    "claude": "Claude",
    "antigravity": "Antigravity",
    "project": "프로젝트 등록",
    "sidecar": "자동 수신(Sidecar)",
    "python": "python3",
}
MANUAL = "앱의 플러그인 관리 화면에서 로컬 마켓을 추가하고 agent-bridge를 설치하세요. 경로: {}"


class SetupError(ValueError):
    """A message that is safe to show to the user."""


def check(condition, message):
    if not condition:
        raise SetupError(message)


def home():
    return projects_dir().parent


def market():
    return home() / "market"


def script():
    return market() / "plugins/agent-bridge/scripts/bridge.py"


def app_home(app):
    if app == "antigravity":
        return Path.home() / ".gemini/config"
    override = os.environ.get("CODEX_HOME" if app == "codex" else "CLAUDE_CONFIG_DIR")
    return Path(override).expanduser() if override else Path.home() / ("." + app)


def antigravity_plugin():
    return app_home("antigravity") / "plugins/agent-bridge"


def package():
    return {name: (PLUGIN / name).read_bytes() for name in FILES}


def version(value):
    if isinstance(value, str) and re.fullmatch(r"\d{1,5}\.\d{1,5}\.\d{1,5}", value):
        return tuple(map(int, value.split(".")))
    return ()


def read_object(path):
    if not path.is_file():
        return {}
    try:
        result = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError:
        result = None
    check(isinstance(result, dict), f"설정 파일을 읽지 못했습니다. {path}")
    return result


def release():
    return read_object(PLUGIN / ".claude-plugin/plugin.json")["version"]


def linked(path):
    # Path.is_junction exists from Python 3.12. NTFS junctions are not symbolic links.
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def safe(path):
    """Never write through a linked folder below the user's home or the bridge home."""
    stops = {Path.home(), home().parent}
    for node in (path, *path.parents):
        if node in stops:
            break
        check(not linked(node), f"연결된 폴더에는 설치하지 않습니다. 실제 경로를 확인하세요. {node}")
    return path


def matches(folder, files):
    for name, data in files.items():
        path = folder / name
        if linked(path) or not path.is_file():
            return False
        # Git may check out the same release with CRLF line endings on Windows.
        if path.read_bytes().replace(b"\r\n", b"\n") != data.replace(b"\r\n", b"\n"):
            return False
    return True


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".agent-bridge-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        for attempt in range(10):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                # Windows refuses to replace a file while another process is reading it.
                if attempt == 9:
                    raise
                time.sleep(0.2)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)


def sync(target, files, label):
    """Update files in place. A running app can keep the folder itself open on Windows."""
    safe(target)
    if matches(target, files):
        return False
    backup = None
    if target.is_dir() and any(target.iterdir()):
        digest = hashlib.sha256()
        for name in files:
            path = safe(target / name)
            digest.update(name.encode() + b"\0" + (path.read_bytes() if path.is_file() else b""))
        old = read_object(target / ".claude-plugin/plugin.json").get("version")
        old = old if version(old) else "unknown"
        # The same content is kept once, however often setup runs.
        backup = safe(home() / "backup") / f"{label}-{old}-{digest.hexdigest()[:8]}"
        if not backup.is_dir():
            backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(dir=backup.parent) as tmp:
                stage = Path(tmp) / "copy"
                shutil.copytree(target, stage, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
                stage.rename(backup)
    try:
        for name, data in files.items():
            write(target / name, data)
    except OSError:
        if backup:
            for name in files:
                if (backup / name).is_file():
                    write(target / name, (backup / name).read_bytes())
        raise
    return True


def catalog(name, description):
    entry = {"name": "agent-bridge", "description": description, "source": "./plugins/agent-bridge"}
    data = {"name": name, "owner": {"name": "Groot"}, "plugins": [entry]}
    return json.dumps(data, indent=2).encode("utf8")


def write_catalog(root, name):
    files = package()
    for item, data in files.items():
        write(root / "plugins/agent-bridge" / item, data)
    description = json.loads(files[".claude-plugin/plugin.json"])["description"]
    write(root / ".claude-plugin/marketplace.json", catalog(name, description))


def prepare_market():
    root = safe(market())
    folder = root / "plugins/agent-bridge"
    current = version(read_object(folder / ".claude-plugin/plugin.json").get("version"))
    if current > version(release()):
        return  # An app already follows this newer catalog.
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    files = package()
    sync(folder, files, "market")
    description = json.loads(files[".claude-plugin/plugin.json"])["description"]
    manifest = root / ".claude-plugin/marketplace.json"
    if not matches(root, {".claude-plugin/marketplace.json": catalog(MARKET, description)}):
        write(safe(manifest), catalog(MARKET, description))


# --- Installed state ---------------------------------------------------------------------------


def codex_config():
    path = app_home("codex") / "config.toml"
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8-sig")
    try:
        import tomllib
    except ImportError:
        return parse_tables(text)
    try:
        return tomllib.loads(text)
    except ValueError:
        raise SetupError(f"설정 파일을 읽지 못했습니다. {path}") from None


def parse_tables(text):
    """Python 3.9 and 3.10 have no TOML parser. Read only the tables written by codex plugin."""
    result, table = {"plugins": {}, "marketplaces": {}}, None
    for line in map(str.strip, text.splitlines()):
        if line.startswith("["):
            head = re.fullmatch(
                r"""\[(plugins|marketplaces)\.(?:"([^"\\]+)"|'([^']+)'|([\w-]+))\]\s*(?:#.*)?""", line
            )
            table = result[head[1]].setdefault(head[2] or head[3] or head[4], {}) if head else None
        elif table is not None:
            item = re.fullmatch(
                r"""(enabled|source|source_type)\s*=\s*(true|false|"(?:[^"\\]|\\.)*"|'[^']*')\s*(?:#.*)?""",
                line,
            )
            if item:
                raw = item[2]
                table[item[1]] = raw[1:-1] if raw[0] == "'" else json.loads(raw)
    return result


def entries(app):
    """Marketplace name -> enabled, for every registration of this plugin."""
    if app == "codex":
        plugins = codex_config().get("plugins", {})
        found = {k: isinstance(v, dict) and v.get("enabled") is True for k, v in plugins.items()}
    else:
        plugins = read_object(app_home("claude") / "settings.json").get("enabledPlugins", {})
        found = {k: v is True for k, v in plugins.items()}
    prefix = "agent-bridge@"
    return {k[len(prefix):]: on for k, on in found.items() if k.startswith(prefix)}


def active(app):
    return [name for name, on in entries(app).items() if on]


def known_market(app, name):
    if app == "codex":
        item = codex_config().get("marketplaces", {}).get(name)
        return item and {"local": item.get("source_type") == "local", "path": item.get("source")}
    item = read_object(app_home("claude") / "plugins/known_marketplaces.json").get(name)
    source = item and item.get("source", {})
    return item and {"local": source.get("source") == "directory", "path": source.get("path")}


def claude_record(name):
    plugins = read_object(app_home("claude") / "plugins/installed_plugins.json").get("plugins", {})
    for record in plugins.get("agent-bridge@" + name, []):
        if record.get("scope") == "user" and version(record.get("version")):
            return record["version"]
    return None


def installed_folder(app):
    """The folder an app loads this plugin from, or None."""
    if app == "antigravity":
        folder = antigravity_plugin()
        return folder if folder.is_dir() else None
    names = active(app)
    if not names:
        return None
    cache = app_home(app) / "plugins/cache" / names[0] / "agent-bridge"
    if app == "codex":
        versions = [p for p in cache.glob("*") if version(p.name)]
        return max(versions, key=lambda p: version(p.name), default=None)
    source = known_market("claude", names[0])
    if source and source["local"] and source["path"]:
        # Claude Code runs a directory marketplace from its source, not from the cache.
        return Path(source["path"]) / "plugins/agent-bridge"
    label = claude_record(names[0])
    return cache / label if label else None


def installation(app):
    """version, whether it is usable as is, and what to do otherwise."""
    result = {"version": "", "ready": False, "hint": "", "folder": ""}
    try:
        folder = installed_folder(app)
        if folder is None or not folder.is_dir():
            return result
        manifest = read_object(folder / f".{app}-plugin/plugin.json")
        if manifest.get("name") != "agent-bridge" or not version(manifest.get("version")):
            return result
        label = result["version"] = manifest["version"]
        result["folder"] = str(folder)
        names = [] if app == "antigravity" else active(app)
        if len(names) > 1:
            result["hint"] = "같은 플러그인이 두 번 켜져 있습니다."
        elif version(label) > version(release()):
            result["ready"] = True
        elif label != release():
            result["hint"] = f"{release()}로 업데이트할 수 있습니다."
        elif not matches(folder, package()):
            result["hint"] = "설치 파일이 이 버전과 다릅니다."
        elif app == "claude" and claude_record(names[0]) != label:
            result["hint"] = "Claude에 등록된 버전이 다릅니다."
        else:
            result["ready"] = True
    except (OSError, ValueError, AttributeError, TypeError, KeyError) as exc:
        result["hint"] = str(exc) if isinstance(exc, SetupError) else "플러그인 설정 파일을 확인하세요."
    return result


def leftovers(app="claude"):
    """Disabled duplicates of this plugin. Nothing is offered unless another copy is enabled."""
    found = entries(app)
    return sorted(name for name, on in found.items() if not on) if any(found.values()) else []


# --- Command-line tools ------------------------------------------------------------------------


def windows_cli(app):
    # npm's .cmd shims need a shell. Run the native program or the package entry point instead.
    folders = [Path(p.strip('"')) for p in os.environ.get("PATH", "").split(os.pathsep) if p.strip('"')]
    if os.environ.get("APPDATA"):
        folders.append(Path(os.environ["APPDATA"]) / "npm")
    folders.append(Path.home() / ".local/bin")
    folders = [p for p in folders if p.is_absolute()]
    for folder in folders:
        if (folder / (app + ".exe")).is_file():
            return (str(folder / (app + ".exe")),)
    arm = os.environ.get("PROCESSOR_ARCHITECTURE") == "ARM64"
    platform = "@openai/codex-win32-" + ("arm64" if arm else "x64")
    target = ("aarch64" if arm else "x86_64") + "-pc-windows-msvc"
    for folder in folders:
        modules = folder / "node_modules"
        if app == "claude":
            entry = modules / "@anthropic-ai/claude-code/cli.js"
            node = shutil.which("node")
            if entry.is_file() and node:
                return (node, str(entry))
        else:
            nested = modules / "@openai/codex"
            for base in (nested / "node_modules" / platform, modules / platform, nested):
                for name in ("bin", "codex"):
                    native = base / "vendor" / target / name / "codex.exe"
                    if native.is_file():
                        return (str(native),)
    return ()


def find_cli(app, clis=None):
    """clis lets a host application supply its own verified commands. An empty one means none."""
    if clis is not None:
        return tuple(clis.get(app, ()))
    if os.name == "nt":
        return windows_cli(app)
    candidates = []
    if app == "codex" and sys.platform == "darwin":
        bundled = "Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
        candidates = [Path("/Applications") / (name + ".app") / bundled for name in ("ChatGPT", "Codex")]
    found = shutil.which(app)
    candidates.extend([Path(found)] if found else [])
    candidates.append(Path.home() / ".local/bin" / app)
    return next(((str(p),) for p in candidates if p.is_file() and os.access(p, os.X_OK)), ())


def run(args):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("ANTHROPIC_", "OPENAI_"))
        and (not k.startswith("CLAUDE") or k == "CLAUDE_CONFIG_DIR")
    }
    try:
        result = subprocess.run(
            list(args),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=home(),
            env=env,
            timeout=45,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired:
        raise SetupError("앱의 설치 명령이 응답하지 않습니다. 잠시 후 다시 시도하세요.") from None
    check(result.returncode == 0, "앱의 설치 명령이 실패했습니다. CLI 버전과 앱의 플러그인 설정을 확인하세요.")


def python_problem():
    """Every app starts the bridge as python3. The Windows Store placeholder has that name too."""
    found = shutil.which("python3")
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if found and subprocess.run(
            [found, "-I", "-c", "import sys; sys.exit(sys.version_info < (3, 9))"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        ).returncode == 0:
            return ""
    if os.name == "nt":
        return (
            "python3 명령을 실행할 수 없습니다. Microsoft Store에서 Python 3.9 이상을 설치하거나 "
            "python3.exe가 있는 폴더를 PATH에 추가한 뒤 앱을 다시 여세요."
        )
    return "python3 명령을 실행할 수 없습니다. Python 3.9 이상을 설치한 뒤 앱을 다시 여세요."


def present(app, clis=None):
    if app_home(app).is_dir() or (app != "antigravity" and find_cli(app, clis)):
        return True
    names = {"codex": ("ChatGPT", "Codex"), "claude": ("Claude",), "antigravity": ("Antigravity",)}[app]
    folders = [Path("/Applications"), Path.home() / "Applications"]
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        folders = [Path(os.environ["LOCALAPPDATA"]) / "Programs"]
    suffix = "" if os.name == "nt" else ".app"
    return any((folder / (name + suffix)).is_dir() for folder in folders for name in names)


# --- Installation ------------------------------------------------------------------------------


def register_market(app, plugin):
    """Return whether the fixed catalog was already registered."""
    known = known_market(app, MARKET)
    if known:
        check(
            known["local"] and known["path"] and Path(known["path"]) == market(),
            f"다른 위치의 {MARKET} 마켓이 등록돼 있습니다. 앱에서 해당 마켓을 제거한 뒤 다시 시도하세요.",
        )
        return True
    plugin("marketplace", "add", str(market()))
    return False


def install_codex(binary):
    def plugin(*args):
        run([*binary, "plugin", *args])

    names = active("codex")
    check(len(names) <= 1, "Codex에 Agent Bridge가 두 번 켜져 있습니다. 하나만 남긴 뒤 다시 시도하세요.")
    if names and names[0] != MARKET:
        # Update the copy already in use without changing the user's marketplace or other plugins.
        with tempfile.TemporaryDirectory(dir=home()) as tmp:
            alias = Path(tmp) / "catalog"
            write_catalog(alias, names[0])
            prefix = "marketplaces." + names[0]
            plugin(
                "add", "agent-bridge@" + names[0], "--json",
                "-c", prefix + '.source_type="local"',
                "-c", prefix + ".source=" + json.dumps(str(alias), ensure_ascii=False),
            )
        return
    register_market("codex", plugin)
    plugin("add", "agent-bridge@" + MARKET, "--json")


def install_claude(binary):
    def plugin(*args):
        run([*binary, "plugin", *args])

    local = "agent-bridge@" + MARKET
    if register_market("claude", plugin):
        plugin("marketplace", "update", MARKET)
    previous = [name for name in active("claude") if name != MARKET]
    done = []
    try:
        for name in previous:
            plugin("disable", "agent-bridge@" + name, "--scope", "user")
            done.append(name)
        if claude_record(MARKET):
            plugin("update", local, "--scope", "user")
        else:
            plugin("install", local, "--scope", "user")
        if MARKET not in active("claude"):
            plugin("enable", local, "--scope", "user")
        state = installation("claude")
        check(state["ready"], state["hint"] or "Claude에서 플러그인 활성화 상태를 확인하세요.")
    except (SetupError, OSError, ValueError):
        # Leave exactly the copies that worked before enabled.
        with contextlib.suppress(SetupError, OSError, ValueError):
            if done and MARKET in active("claude"):
                plugin("disable", local, "--scope", "user")
        for name in done:
            with contextlib.suppress(SetupError, OSError):
                plugin("enable", "agent-bridge@" + name, "--scope", "user")
        raise


def install_antigravity():
    target = safe(antigravity_plugin())
    if target.is_dir() and any(target.iterdir()):
        manifest = read_object(target / ".antigravity-plugin/plugin.json")
        check(
            manifest.get("name") == "agent-bridge" and version(manifest.get("version")),
            f"다른 내용이 있는 폴더는 교체하지 않습니다. {target}",
        )
    sync(target, package(), "antigravity")


def install(app, clis=None):
    before = installation(app)
    if before["ready"]:
        return "kept", f"{before['version']} 사용 중"
    prepare_market()
    if app == "antigravity":
        install_antigravity()
    else:
        binary = find_cli(app, clis)
        if not binary:
            return "manual", f"{TITLES[app]} CLI를 찾지 못했습니다. " + MANUAL.format(market())
        (install_codex if app == "codex" else install_claude)(binary)
    after = installation(app)
    check(after["ready"], after["hint"] or "설치한 뒤 앱의 플러그인 화면에서 활성화 상태를 확인하세요.")
    old, new = before["version"], after["version"]
    verb = f"{old} → {new} 업데이트" if old and old != new else f"{new} 설치"
    return "done", verb + " 완료"


# --- Antigravity Sidecars ----------------------------------------------------------------------


def same_uri(value, uri):
    # Editors may write file:///c%3A/... where Python writes file:///C:/...
    def plain(text):
        text = unquote(text).rstrip("/")
        return text.casefold() if os.name == "nt" else text

    return isinstance(value, str) and plain(value) == plain(uri)


def sidecar(root):
    """The Sidecar that already covers this folder. Never infers approval from its presence."""
    base, uri = app_home("antigravity"), root.as_uri()
    template = read_object(PLUGIN / "sidecars/inbox/sidecar.json")["agent_permissions"]["access_grants"]
    config = read_object(base / "config.json")
    states = config.get("sidecars") or {}
    plugin_on = ((config.get("plugins") or {}).get("agent-bridge") or {}).get("enabled") is True
    found = []
    for path in sorted((base / "sidecars").glob("*/sidecar.json")):
        try:
            spec = read_object(path)
        except (SetupError, OSError):
            continue
        args = spec.get("args") or []
        if any(str(a).endswith("bridge.py") for a in args) and any(same_uri(a, uri) for a in args):
            on = (states.get(path.parent.name) or {}).get("enabled") is True
            allowed = spec.get("agent_permissions") or {}
            valid = set(template) <= set(allowed.get("access_grants") or []) and any(
                same_uri(a, uri) for a in allowed.get("workspace_uris") or []
            )
            name = str(spec.get("display_name", ""))
            found.append({"id": path.parent.name, "name": name, "enabled": on, "valid": valid})
    values = (states.get("agent-bridge/inbox") or {}).get("argumentValues")
    values = values.values() if isinstance(values, dict) else values if isinstance(values, list) else [values]
    if any(same_uri(v.get("value") if isinstance(v, dict) else v, uri) for v in values):
        # A bundled Sidecar follows the enabled state of its plugin.
        found.append({"id": "agent-bridge/inbox", "name": "Agent Bridge", "enabled": plugin_on, "valid": True})
    return max(found, key=lambda item: (item["valid"], item["enabled"]), default=None)


def add_sidecar(root):
    from desktop import export_sidecar  # desktop also starts setup from its hook.

    current = sidecar(root)
    if current and not current["valid"]:
        return "manual", f"기존 자동화의 폴더와 도구 권한을 Antigravity에서 확인하세요. {current['name']}"
    if current:
        return "kept", f"기존 자동화 사용 · {current['name']}"
    plugin = antigravity_plugin()
    if not installation("antigravity")["version"]:
        return "skipped", "Antigravity 플러그인을 설치한 뒤 추가할 수 있습니다."
    with contextlib.closing(Store(root, "antigravity")) as store:
        if not store.run("chat"):
            return "skipped", "전용 채팅을 쓰지 않는 프로젝트입니다. 기존 수신 방식을 유지합니다."
        name = "agent-bridge-" + projects_key(root)
        target = safe(app_home("antigravity") / "sidecars" / name)
        check(not target.exists(), f"같은 이름의 다른 자동화가 있습니다. {target}")
        export_sidecar(store, target, plugin=plugin)
    return "done", f"자동화 추가 · {sidecar(root)['name']}"


def projects_key(root):
    from store import db_path

    return db_path(root).parent.name[:16]


# --- Setup -------------------------------------------------------------------------------------


def choose_root(path):
    """The registered root, else the Git root, else the folder itself."""
    path = Path(path).resolve(strict=True)
    with contextlib.suppress(ValueError):
        return project_root(path)
    for folder in (path, *path.parents):
        if folder == Path.home():
            break
        if (folder / ".git").exists():
            return folder
    return path


def registered(root):
    if not (root / HIDDEN).is_dir():
        return None
    try:
        with contextlib.closing(Store(root, "codex")) as store:
            return store.run("list_agents")
    except (ValueError, OSError):
        return None


def add_project(root, writable):
    info = registered(root)
    if info and info["automatic"]:
        if writable is not None and writable != info["allow_write"]:
            with contextlib.closing(Store(root, "codex")) as store:
                store.run("set_write_access", writable=writable)
            return "done", "쓰기 허용으로 변경" if writable else "읽기 전용으로 변경"
        return "kept", "기존 등록과 수신 방식 유지" + ("" if info["allow_write"] else " · 읽기 전용")
    result = register(root, writable=writable, desktop=True, claude_native=True)
    return "done", "등록 완료 · " + ("쓰기 허용" if result["writable"] else "읽기 전용")


@contextlib.contextmanager
def setup_lock():
    from desktop import file_lock

    folder = safe(home())
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with file_lock(folder / "setup.lock") as acquired:
        check(acquired, "다른 창에서 설정 중입니다. 잠시 후 다시 시도하세요.")
        yield


def attempt(name, action):
    try:
        state, message = action()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        state = "failed"
        if isinstance(exc, SetupError):
            message = str(exc)
        elif isinstance(exc, ValueError) and name in ("project", "sidecar"):
            message = str(exc)
        else:
            message = "파일 접근 권한과 앱 설정을 확인하세요."
    return {"step": name, "title": TITLES[name], "state": state, "message": message}


def setup(root, *, writable=None, only=None, clis=None):
    """Each part is independent. One app failing does not undo or block the others."""
    chosen = tuple(only or STEPS)
    require(set(chosen) <= set(STEPS), "Unknown setup step")
    results = []
    with setup_lock():
        problem = python_problem()
        if problem:
            results.append(attempt("python", lambda: ("failed", problem)))
        else:
            for app in AGENTS:
                if app not in chosen:
                    continue
                if not only and not present(app, clis):
                    results.append(attempt(app, lambda: ("skipped", "앱을 찾지 못해 건너뛰었습니다.")))
                    continue
                results.append(attempt(app, lambda app=app: install(app, clis)))
            if "project" in chosen:
                results.append(attempt("project", lambda: add_project(root, writable)))
            if "sidecar" in chosen and (only or present("antigravity", clis)):
                if registered(root):
                    results.append(attempt("sidecar", lambda: add_sidecar(root)))
    return {
        "version": release(),
        "project": str(root),
        "ok": all(item["state"] != "failed" for item in results),
        "steps": results,
        "restart": [item["step"] for item in results if item["step"] in AGENTS and item["state"] == "done"],
    }


def prune(clis=None):
    """Remove only disabled copies of this plugin and the old catalogs that held nothing else."""
    results = []
    with setup_lock():
        for app in ("claude", "codex"):
            for name in leftovers(app):

                def remove(app=app, name=name):
                    binary = find_cli(app, clis)
                    check(binary, f"{TITLES[app]} CLI를 찾지 못했습니다. 앱의 플러그인 화면에서 제거하세요.")
                    plugin = "agent-bridge@" + name
                    if app == "codex":
                        run([*binary, "plugin", "remove", plugin, "--json"])
                    else:
                        run([*binary, "plugin", "uninstall", plugin, "--scope", "user"])
                    if OLD_MARKET.fullmatch(name) and known_market(app, name):
                        run([*binary, "plugin", "marketplace", "remove", name])
                    return "done", f"{name} 제거"

                results.append(attempt(app, remove))
    return {"ok": all(item["state"] != "failed" for item in results), "steps": results}
