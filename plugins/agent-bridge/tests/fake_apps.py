"""Offline stand-in for the plugin commands of the Claude and Codex CLIs. Run as: fake_apps.py APP ..."""

import json
import os
import re
import shutil
import sys
from pathlib import Path

app, args = sys.argv[1], sys.argv[2:]
home = Path.home() / ("." + app)
with (Path.home() / "calls.log").open("a", encoding="utf8") as log:
    print(json.dumps([app, *args], ensure_ascii=False), file=log)
assert args.pop(0) == "plugin"
if os.environ.get("FAKE_FAIL") == f"{app} {args[0]}":
    print("secret account detail", file=sys.stderr)
    sys.exit(3)


def load(path):
    return json.loads(path.read_text("utf8")) if path.is_file() else {}


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), "utf8")


def copy(source, market):
    source = Path(source)
    assert load(source / ".claude-plugin/marketplace.json")["name"] == market
    plugin = source / "plugins/agent-bridge"
    label = load(plugin / f".{app}-plugin/plugin.json")["version"]
    target = home / "plugins/cache" / market / "agent-bridge" / label
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(plugin, target)
    return label, target


if app == "codex":
    config = home / "config.toml"
    text = config.read_text("utf8") if config.is_file() else ""
    if args[:2] == ["marketplace", "add"]:
        name = load(Path(args[2]) / ".claude-plugin/marketplace.json")["name"]
        text += f"[marketplaces.{name}]\nsource_type = \"local\"\nsource = {json.dumps(args[2])}\n"
    elif args[:2] == ["marketplace", "remove"]:
        text = re.sub(rf"\[marketplaces\.{args[2]}\]\n(?:[^\[]*\n)?", "", text)
    elif args[0] == "add":
        market = args[1].split("@")[1]
        override = [a.split(".source=", 1)[1] for a in args if ".source=" in a]
        source = json.loads(override[0] if override else re.search(
            rf"\[marketplaces\.{market}\]\nsource_type = \"local\"\nsource = (.*)\n", text)[1])
        copy(source, market)
        if f'[plugins."{args[1]}"]' not in text:
            text += f'[plugins."{args[1]}"]\nenabled = true\n'
    elif args[0] == "remove":
        text = text.replace(f'[plugins."{args[1]}"]\nenabled = false\n', "")
    config.parent.mkdir(exist_ok=True)
    config.write_text(text, "utf8")
else:
    settings, known, installed = (
        home / "settings.json", home / "plugins/known_marketplaces.json", home / "plugins/installed_plugins.json"
    )
    markets, options, records = load(known), load(settings), load(installed)
    enabled = options.setdefault("enabledPlugins", {})
    plugins = records.setdefault("plugins", {})
    if args[:2] == ["marketplace", "add"]:
        name = load(Path(args[2]) / ".claude-plugin/marketplace.json")["name"]
        markets[name] = {"source": {"source": "directory", "path": args[2]}}
    elif args[:2] == ["marketplace", "remove"]:
        del markets[args[2]]
    elif args[0] in ("install", "update"):
        name = args[1].split("@")[1]
        label, target = copy(markets[name]["source"]["path"], name)
        plugins[args[1]] = [{"scope": "user", "version": label, "installPath": str(target)}]
        if args[0] == "install":
            enabled[args[1]] = True
    elif args[0] in ("enable", "disable"):
        enabled[args[1]] = args[0] == "enable"
    elif args[0] == "uninstall":
        del plugins[args[1]], enabled[args[1]]
    for path, data in ((settings, options), (known, markets), (installed, records)):
        save(path, data)
