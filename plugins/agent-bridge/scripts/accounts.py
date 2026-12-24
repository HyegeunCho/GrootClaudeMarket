"""Explicit, read-only account probes. No model prompts, credential export or billing mutations."""

import contextlib
import datetime
import json
import math
import re
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import subscription as cli
import usage_panel
from receivers import AppServer, codex_binary
from store import AGENTS, Store, project_root, validate_profile

NAMES = {"codex": "Codex", "claude": "Claude", "antigravity": "Antigravity"}
AUTH = {
    "subscription": "구독",
    "oauth": "계정 로그인",
    "api": "API",
    "unknown": "확인 불가",
    None: "확인 불가",
}
ROLES = {"cli": "기본 CLI", "model": "모델별 CLI", "desktop": "데스크톱", "alternate": "별도 조회"}
ERRORS = (OSError, ValueError, KeyError, AttributeError, TypeError, RuntimeError, OverflowError)


def number(value):
    if isinstance(value, str) and re.fullmatch(r"\d{1,12}(?:\.\d{1,16})?", value):
        value = float(value)
    if type(value) in (int, float) and 0 <= value < 1e16 and math.isfinite(value):
        return value
    return None


def timestamp(value):
    try:
        if isinstance(value, str):
            dt = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
            if not dt.tzinfo:
                return None
            value = int(dt.timestamp())
        if type(value) is int and 0 < value < 253402214400:
            return value
    except (ValueError, OverflowError, OSError):
        pass
    return None


def window(result, label, remaining, reset=None):
    if remaining is not None and 0 <= remaining <= 100:
        result["limits"].append(
            {"window": label, "remaining_percent": round(remaining, 2), "resets_at": timestamp(reset)}
        )


def billing(result, data):
    # Overage and automatic purchases are independent. Missing is never 'off'.
    for key, names in (
        ("auto_recharge", ("auto_recharge", "autoRechargeEnabled", "autoReloadEnabled")),
        ("credit_overage", ("credit_overage", "overageEnabled")),
    ):
        for name in names:
            if type(data.get(name)) is bool:
                result[key] = data[name]
                break
    balance = number(data.get("balance"))
    if balance is not None:
        result["credits"] = balance
        unit = data.get("unit")
        if unit in ("USD", "KRW", "credits"):
            result["unit"] = unit


def codex_usage(result, data):
    primary = data.get("rateLimits") or {}
    groups = data.get("rateLimitsByLimitId") or {}
    if primary:
        key = primary.get("limitId") or "codex"
        groups = {key: primary, **groups}
    for key, group in groups.items():
        if not group or not re.fullmatch(r"[a-zA-Z0-9._-]{1,48}", key):
            continue
        for part in ("primary", "secondary"):
            row = group.get(part) or {}
            used = number(row.get("usedPercent"))
            if used is None:
                continue
            minutes = row.get("windowDurationMins")
            name = {300: "5h", 10080: "weekly"}.get(minutes, f"{minutes}m" if type(minutes) is int else part)
            window(result, key + " " + name, max(0, 100 - used), row.get("resetsAt"))
    credits = (groups.get("codex") or {}).get("credits") or primary.get("credits") or {}
    billing(result, credits)
    if type(credits.get("hasCredits")) is bool:
        result["has_credits"] = credits["hasCredits"]
    if credits.get("unlimited") is True:
        result["unlimited"] = True


def agy_usage(result, response):
    if response.get("status") != "SUCCESS" or response["command"].get("name") != "usage":
        return
    data = response["command"]["data"]
    for group in data.get("groups", []):
        name = group.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[\w .+()-]{1,64}", name):
            continue
        for bucket in group["buckets"]:
            level = bucket.get("window")
            fraction = number(bucket.get("remaining_fraction"))
            if level in ("weekly", "5h", "daily", "monthly") and fraction is not None:
                window(result, name + " " + level, 100 * fraction, bucket.get("reset_time"))
    credits = data.get("credits", data.get("ai_credits"))
    billing(result, credits if isinstance(credits, dict) else {"balance": credits})


def agy_credits(binary, cwd):
    """Use the CLI's local command dispatcher only for supported Google login sessions."""
    settings = cli.agy_settings()
    if settings is None or settings.get("disableSlashCommands", False) is not False:
        raise ValueError("Slash commands unavailable")
    version = cli.run(binary, ["--version"], cwd, agent="antigravity", timeout=4).strip()
    if not re.fullmatch(r"1\.\d+\.\d+", version) or tuple(map(int, version.split("."))) < (1, 6, 4):
        raise ValueError("Unsupported CLI version")
    raw = cli.run(
        binary,
        [
            "--no-server",
            "--settings",
            '{"disableSlashCommands":false}',
            "--output-format",
            "json",
            "--print",
            "/credits",
        ],
        cwd,
        agent="antigravity",
    )
    response = json.loads(raw)
    command = response.get("command") or {}
    if (
        response.get("status") != "SUCCESS"
        or command.get("name") != "credits"
        or response.get("num_turns") != 0
        or (response.get("usage") or {}).get("total_tokens") != 0
    ):
        raise ValueError("Not a local credits response")
    remaining = number(command["data"].get("remaining_credits"))
    if remaining is None:
        raise ValueError("Missing balance")
    return remaining


def supplement(result, data, *, panel=False):
    """Schema for a user-configured read-only billing helper, also accepts Claude statusLine windows."""
    if not isinstance(data, dict):
        raise ValueError("Invalid account metrics")
    billing(result, data)
    for label in ("five_hour", "seven_day", "sonnet seven_day", "opus seven_day", "spend_limit"):
        row = (data.get("rate_limits") or {}).get(label) or {}
        used = number(row.get("used_percentage"))
        if used is not None and used <= 100:
            result["limits"] = [w for w in result["limits"] if w["window"] != label]
            window(result, label, 100 - used, row.get("resets_at"))
            if panel and row.get("reset_label"):
                result["limits"][-1]["reset_label"] = row["reset_label"]
    window(result, "account", number(data.get("remaining_percent")), data.get("resets_at"))


def probe(agent, binary, helper=None, root=None, *, panel_dir=None):
    result = {
        "auth": "unknown",
        "plan": None,
        "limits": [],
        "credits": None,
        "unit": "credits",
        "credit_overage": None,
        "auto_recharge": None,
        "warnings": [],
    }
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp).resolve()
        try:
            if agent == "codex":
                with contextlib.closing(
                    AppServer(binary, cwd, timeout=15, env=cli.environment(agent))
                ) as server:
                    result.update(server.identity(server.initialize()))
                    if result["auth"] != "api":
                        codex_usage(result, server.rpc("account/rateLimits/read", {}))
            elif agent == "claude":
                result.update(cli.claude_auth(binary, cwd))
            else:
                result.update(cli.agy_auth(binary, cwd))
                if result["auth"] != "api":
                    agy_usage(result, json.loads(cli.run(binary, ["usage", "--json"], cwd, agent=agent)))
        except ERRORS:
            result["warnings"].append("로그인 또는 사용량 조회 실패")
        # Only explicit status queries open additional panels. Execution and check-cli never do.
        if panel_dir and agent == "claude" and result.get("provider") in ("claude.ai", "gateway"):
            try:
                parsed, warning = usage_panel.claude(binary, panel_dir, cli.environment(agent))
                if warning:
                    result["warnings"].append(warning)
                else:
                    supplement(result, parsed, panel=True)
                    result["usage_source"] = "/usage"
            except ERRORS:
                result["warnings"].append("Claude /usage 조회 실패")
        if (
            panel_dir
            and agent == "antigravity"
            and result.get("provider") == "google"
            and result["credits"] is None
        ):
            try:
                result["credits"] = agy_credits(binary, cwd)
                result["credits_source"] = "/credits"
            except ERRORS:
                result["warnings"].append(
                    "Antigravity /credits 조회 불가. CLI 버전과 슬래시 명령 설정을 확인하세요."
                )
        if helper:
            try:
                command = cli.resolve_binary(helper, root)
                data = cli.run(command, [], cwd, timeout=8)
                supplement(result, json.loads(data))
                result["supplemented"] = True
            except ERRORS:
                result["warnings"].append("추가 결제 정보 조회 실패")
    return result


def routes(agent, receiver, root):
    config = cli.configuration(agent)
    model = receiver.get("model") if receiver.get("mode") == "cli" else None
    if agent == "claude" and not model:
        model = "sonnet"
    entries = {}

    def add(name, helper, role, model=None):
        if not isinstance(name, str) or (helper is not None and not isinstance(helper, str)):
            raise ValueError("Invalid account command")
        with contextlib.suppress(*ERRORS):
            name = cli.resolve_binary(name, root)
        key = (name, helper)
        if role == "alternate" and not helper and any(binary == name for binary, _ in entries):
            return
        row = entries.setdefault(key, {"agent": agent, "command": Path(name).name, "roles": [], "models": []})
        if role not in row["roles"] and not (role == "model" and "cli" in row["roles"]):
            row["roles"].append(role)
        if model and model not in row["models"]:
            row["models"].append(model)

    if receiver.get("mode") == "desktop" and agent == "codex":
        add(codex_binary(), None, "desktop", receiver.get("model"))
    overrides = config.get("models", {})
    for specific in dict.fromkeys([model, None, *overrides.keys()]):
        if specific:
            validate_profile(agent, {"model": specific})
        settings = overrides.get(specific, {})
        name = settings.get("command", config["command"])
        helper = settings.get("status_command")
        if name == config["command"] and helper is None:
            helper = config.get("status_command")
        add(name, helper, "cli" if specific == model else "model", specific)
    for extra in config.get("also_check", []):
        if isinstance(extra, dict):
            add(extra["command"], extra.get("status_command"), "alternate")
        else:
            add(extra, None, "alternate")
    return entries


def status(path=None):
    root, receivers, recent = None, {}, {}
    if path:
        with contextlib.suppress(ValueError, OSError, sqlite3.Error):
            registered = project_root(path)
            with contextlib.closing(Store(registered, "codex")) as store:
                receivers = store.run("list_agents")["receivers"]
                recent = store.run("account_activity")
                root = registered
    pending = []

    def read(item):
        name, helper, row = item
        try:
            binary = cli.resolve_binary(name, root)
            return {**row, **probe(row["agent"], binary, helper, root, panel_dir=root or path or Path.cwd())}
        except ERRORS:
            return {
                **row,
                "auth": "unknown",
                "limits": [],
                "credits": None,
                "auto_recharge": None,
                "credit_overage": None,
                "warnings": ["실행 파일 또는 설정 확인 필요"],
            }

    for agent in AGENTS:
        try:
            for (name, helper), row in routes(agent, receivers.get(agent, {}), root).items():
                pending.append((name, helper, row))
        except ERRORS:
            pending.append((None, None, {"agent": agent, "command": "?", "roles": ["cli"], "models": []}))
    with ThreadPoolExecutor(max_workers=5) as pool:
        rows = list(pool.map(read, pending))
    return {
        "project": str(root) if root else None,
        "receivers": receivers,
        "activity": recent,
        "accounts": rows,
        "checked_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def text(report):
    def toggle(value):
        return {True: "켜짐", False: "꺼짐", None: "확인 불가"}[value]

    lines = ["Agent Bridge · " + report["checked_at"], report["project"] or "로컬 CLI 계정"]
    for agent, name in NAMES.items():
        selected = report["receivers"].get(agent, {})
        mode = selected.get("mode")
        lines.append("")
        lines.append(" · ".join(filter(None, [name, mode, selected.get("model"), selected.get("effort")])))
        activity = report["activity"].get(agent)
        if activity:
            label = "실행 중" if activity["active"] else "최근 실행"
            lines.append(
                "  "
                + " · ".join(
                    filter(
                        None,
                        [
                            label,
                            activity["mode"],
                            activity["command"],
                            activity["model"],
                            activity["effort"],
                            AUTH[activity["auth"]],
                        ],
                    )
                )
            )
        if mode == "desktop" and agent != "codex":
            lines.append("  데스크톱 계정 확인 불가. 아래는 별도 CLI 조회 결과입니다.")
        for row in report["accounts"]:
            if row["agent"] != agent:
                continue
            title = "/".join(ROLES[role] for role in row["roles"]) + " " + row["command"]
            plan = row.get("plan") or ("요금제 미확인" if row["auth"] == "oauth" else None)
            lines.append(
                "  "
                + " · ".join(
                    filter(
                        None, [title, ", ".join(row["models"]), AUTH[row["auth"]], row.get("provider"), plan]
                    )
                )
            )
            for w in row["limits"]:
                hint = ""
                if w["resets_at"]:
                    hint = (
                        " · "
                        + datetime.datetime.fromtimestamp(w["resets_at"]).strftime("%m/%d %H:%M")
                        + " 갱신"
                    )
                elif w.get("reset_label"):
                    hint = " · " + w["reset_label"] + " 갱신"
                group, _, period = w["window"].rpartition(" ")
                period = {
                    "weekly": "주간",
                    "seven_day": "주간",
                    "5h": "5시간",
                    "five_hour": "5시간",
                    "daily": "일간",
                    "monthly": "월간",
                    "account": "계정",
                    "spend_limit": "지출 한도",
                }.get(period, period)
                window_name = (group + " " + period).strip()
                lines.append(f"    {window_name} 잔여 {w['remaining_percent']:.2f}%" + hint)
            if not row["limits"]:
                lines.append("    잔여 한도 확인 불가")
            amount = "확인 불가"
            if row.get("unlimited"):
                amount = "무제한"
            elif row["credits"] is not None:
                amount = f"{row['credits']:,.2f} {row['unit']}"
            elif row.get("has_credits") is True:
                amount = "보유 (잔액 미제공)"
            elif row.get("has_credits") is False:
                amount = "없음"
            lines.append(
                f"    잔액 {amount} · 초과 사용 {toggle(row['credit_overage'])} · 자동충전 {toggle(row['auto_recharge'])}"
            )
            if row.get("supplemented"):
                lines.append("    별도 결제 조회 결과 포함")
            lines.extend("    " + message for message in row["warnings"])
    lines.extend(
        [
            "",
            "미확인 항목은 서비스의 사용량·결제 화면에서 확인하세요.",
            "Codex Usage & Billing · Claude Settings → Usage / Console Billing · Antigravity /credits",
        ]
    )
    return "\n".join(lines)
