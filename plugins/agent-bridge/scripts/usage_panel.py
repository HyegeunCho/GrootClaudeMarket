"""Read Claude Code's built-in /usage panel, never an AI turn or a billing dialog."""

import contextlib
import datetime
import os
import re
import select
import signal
import struct
import subprocess
import time
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROWS, COLS = 70, 132
# Handle cursor motion as well as colors. Refreshes may replace just one digit in place.
ESCAPE = re.compile(r"\x1b\].*?(?:\x07|\x1b\\)|\x1b\[([0-9;?<>:]*)(?:[ -/]*)([@-~])|\x1b.", re.S)
PROMPT = re.compile(r"(?m)^\s*❯(?:\s|$)")
MENU = re.compile(
    r"(?im)^\s*❯\s*/usage\s+Show (?:session cost, plan usage, and activity stats|plan usage limits)\s*$"
)
BARRIER = re.compile(
    r"trust (?:this|the) (?:folder|repository|workspace)|yes, i trust|confirm to continue", re.I
)


def screen(raw):
    """Small VT subset for the inline CLI. Do not persist or return screen text to the caller."""
    cells = [[" "] * COLS for _ in range(ROWS)]
    x = y = start = 0
    text = raw.decode("utf8", "replace")
    for code in ESCAPE.finditer(text + "\x1b[0m"):
        for char in text[start : code.start()]:
            if char == "\r":
                x = 0
            elif char == "\n":
                if y == ROWS - 1:
                    cells.pop(0)
                    cells.append([" "] * COLS)
                else:
                    y += 1
            elif char == "\b":
                x = max(0, x - 1)
            elif char.isprintable() and x < COLS:
                cells[y][x] = char
                x += 2 if unicodedata.east_asian_width(char) in ("F", "W") else 1
        start = code.end()
        args, op = code.groups()
        if not op or op not in "ABCDGHfKJ" or not re.fullmatch(r"\d{0,4}(?:;\d{0,4})?", args):
            continue
        first, _, second = args.partition(";")
        n = int(first or 0)
        if op == "A":
            y = max(0, y - (n or 1))
        elif op == "B":
            y = min(ROWS - 1, y + (n or 1))
        elif op == "C":
            x = min(COLS - 1, x + (n or 1))
        elif op == "D":
            x = max(0, x - (n or 1))
        elif op == "G":
            x = min(COLS - 1, (n or 1) - 1)
        elif op in "Hf":
            y = min(ROWS - 1, (n or 1) - 1)
            x = min(COLS - 1, max(0, int(second or 1) - 1))
        elif op in "KJ":
            a, b = (x if n == 0 else 0), (x + 1 if n == 1 else COLS)
            cells[y][a:b] = [" "] * (b - a)
            if op == "J":
                for i in range(ROWS):
                    if (i < y and n in (1, 2)) or (i > y and n in (0, 2)):
                        cells[i] = [" "] * COLS
    return "\n".join(" ".join("".join(row).split()) for row in cells).strip()


def reset_time(label, now=None):
    """Convert only unambiguous future reset dates in the displayed zone and quota window."""
    m = re.fullmatch(
        r"(?:([A-Z][a-z]{2}) (\d{1,2}) (?:at )?)?(\d{1,2})(?::(\d{2}))? ?(am|pm) \(([A-Za-z0-9_+/-]{1,48})\)",
        label,
        re.I,
    )
    if not m or not 1 <= int(m[3]) <= 12:
        return None
    try:
        zone = ZoneInfo(m[6])
        now = datetime.datetime.fromtimestamp(now, zone) if now is not None else datetime.datetime.now(zone)
        hour = int(m[3]) % 12 + (12 if m[5].lower() == "pm" else 0)
        reset = now.replace(hour=hour, minute=int(m[4] or 0), second=0, microsecond=0)
        if m[1]:
            month = "jan feb mar apr may jun jul aug sep oct nov dec".split().index(m[1].lower()) + 1
            reset = reset.replace(month=month, day=int(m[2]), year=now.year + int(month < now.month))
        elif reset < now:
            reset += datetime.timedelta(days=1)
        if now <= reset <= now + datetime.timedelta(hours=169 if m[1] else 6):
            return int(reset.timestamp())
    except (ZoneInfoNotFoundError, ValueError, OverflowError, OSError):
        pass
    return None


def metrics(panel):
    """Accept named quota bars and explicit billing labels only. Ignore session costs and local stats."""
    limits = {}
    lines = [line.strip() for line in panel.splitlines() if line.strip()]
    for i, line in enumerate(lines[:-1]):
        title = re.fullmatch(
            r"Current (session|week)(?: \((all models|sonnet(?: only)?|opus(?: only)?)\))?(?: · .*|:)?",
            line,
            re.I,
        )
        if not title:
            continue
        bar = re.fullmatch(r"[^a-zA-Z0-9%]*?(\d{1,3}(?:\.\d+)?)%\s*(used|remaining|left)", lines[i + 1], re.I)
        if not bar or float(bar[1]) > 100:
            continue
        label = "five_hour" if title[1].lower() == "session" else "seven_day"
        if title[2] and title[2].lower() != "all models":
            label = title[2].lower().split()[0] + " " + label
        percent = float(bar[1])
        entry = {"used_percentage": percent if bar[2].lower() == "used" else 100 - percent}
        if i + 2 < len(lines):
            reset = re.match(
                r"^Resets ((?:[A-Z][a-z]{2} \d{1,2} (?:at )?)?\d{1,2}(?::\d{2})? ?(?:am|pm)?(?: \([A-Za-z0-9_+/-]{1,48}\))?)(?: ·|$)",
                lines[i + 2],
                re.I,
            )
            if reset:
                entry["reset_label"] = reset[1]
                entry["resets_at"] = reset_time(reset[1])
        limits[label] = entry
    result = {"rate_limits": limits}
    for line in lines:
        spend = re.fullmatch(
            r"\$(\d+(?:,\d{3})*(?:\.\d+)?)\s*/\s*\$(\d+(?:,\d{3})*(?:\.\d+)?) spent this month", line, re.I
        )
        if spend:
            used, cap = (float(n.replace(",", "")) for n in spend.groups())
            if cap > 0:
                limits["spend_limit"] = {"used_percentage": min(100, 100 * used / cap)}
        match = re.match(
            r"^(?:Usage credits|Extra usage) (?:are |is )?(off|on|enabled|disabled)\b", line, re.I
        )
        if match:
            result["credit_overage"] = match[1].lower() in ("on", "enabled")
        match = re.fullmatch(r"Auto[- ](?:reload|recharge)(?::| is)? (on|off|enabled|disabled)", line, re.I)
        if match:
            result["auto_recharge"] = match[1].lower() in ("on", "enabled")
        match = re.fullmatch(
            r"(?:Usage credits? balance|Available balance): \$([0-9]+(?:\.[0-9]+)?)", line, re.I
        )
        if match:
            result.update(balance=float(match[1]), unit="USD")
    return result


def interact(fd, process, timeout):
    deadline = time.monotonic() + timeout
    raw = bytearray()
    stage = "start"
    last = None
    while process.poll() is None and time.monotonic() < deadline:
        if select.select([fd], [], [], 0.22)[0]:
            chunk = os.read(fd, 65536)
            if not chunk or len(raw) + len(chunk) > 350000:
                break
            raw.extend(chunk)
            if b"\x1b[6n" in chunk:
                os.write(fd, b"\x1b[1;1R")
            continue
        if not raw or len(raw) == last:
            continue
        last = len(raw)
        panel = screen(raw)
        if BARRIER.search(panel):
            return {}, "폴더 신뢰 확인이 필요합니다. 이미 신뢰한 폴더에서 조회하세요."
        if stage == "start":
            if "Claude Code" in panel and "Safe mode" in panel and PROMPT.search(panel):
                os.write(fd, b"/usage")
                stage = "menu"
        elif stage == "menu":
            if MENU.search(panel):
                os.write(fd, b"\r")
                stage = "usage"
        else:
            if "Couldn't load usage data" in panel:
                break
            if re.search(r"(?:refreshing|loading) usage", panel, re.I):
                continue
            parsed = metrics(panel)
            if parsed["rate_limits"] or len(parsed) > 1:
                return parsed, None
    return {}, "내장 /usage 화면을 확인하지 못했습니다."


def claude(binary, cwd, env, timeout=12):
    if os.name != "posix":
        return {}, "이 환경에서는 /usage 자동 조회를 지원하지 않습니다."
    import fcntl
    import termios

    # The bridge normally disables nonessential traffic, which also disables /usage.
    # Preserve any explicit user preference. Keep telemetry and updates off here.
    env = dict(
        env,
        TERM="xterm-256color",
        LINES=str(ROWS),
        COLUMNS=str(COLS),
        DISABLE_AUTOUPDATER="1",
        DISABLE_TELEMETRY="1",
        DISABLE_ERROR_REPORTING="1",
    )
    env.pop("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", None)
    if os.environ.get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"):
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = os.environ[
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"
        ]
    args = [
        binary,
        "--safe-mode",
        "--setting-sources",
        "user",
        "--no-chrome",
        "--strict-mcp-config",
        "--permission-mode",
        "dontAsk",
        "--tools",
        "",
    ]
    master, slave = os.openpty()
    try:
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
            proc = subprocess.Popen(
                args, stdin=slave, stdout=slave, stderr=slave, env=env, cwd=cwd, start_new_session=True
            )
        finally:
            os.close(slave)
    except BaseException:
        os.close(master)
        raise
    try:
        return interact(master, proc, timeout)
    finally:
        # Closing the PTY before wait releases pending terminal drains on macOS.
        os.close(master)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=0.6)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=1)
