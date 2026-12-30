"""Local checks for Multi-Agent. No model calls or edits to the user's source files."""

import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from decimal import Decimal, InvalidOperation
from itertools import combinations
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def label(value):
    return isinstance(value, str) and bool(value.strip().encode("utf-8"))


def path_key(root, name):
    require(label(name) and not any(c in name for c in "\\:\0\r\n*?[]"), f"Invalid path: {name!r}")
    path = root
    for part in name.split("/"):
        require(part not in ("", ".", "..") and part.casefold() != ".git", f"Invalid path: {name}")
        path = path / part
        require(not path.is_symlink(), f"Symlink in scope: {name}")
    require(root in path.resolve().parents, f"Outside project: {name}")
    folded = unicodedata.normalize("NFC", name).casefold()
    key = unicodedata.normalize("NFC", folded)
    inode = None
    if path.exists():
        stat = path.stat()
        inode = (stat.st_dev, stat.st_ino)
    return key, inode


def avsync(data):
    """Compare local event intervals on the same recording clock. No model timestamps."""
    required = {"frame_pts_ms", "waveform_onset_ms", "allowed_ms"}
    require(isinstance(data, dict) and required <= data.keys() <= required | {"bias_ms"},
            "Supply frame_pts_ms, waveform_onset_ms, allowed_ms and optional bias_ms")
    for key, pair in data.items():
        if key in ("frame_pts_ms", "waveform_onset_ms") and pair is None:
            continue
        require(isinstance(pair, list) and len(pair) == 2 and
                all(isinstance(n, Decimal) and n.is_finite() and abs(n) <= 86400000
                    and n.as_tuple().exponent >= -6 for n in pair) and pair[0] <= pair[1],
                f"Expected an ordered millisecond interval for {key}")
    frame, sound = data["frame_pts_ms"], data["waveform_onset_ms"]
    if frame is None or sound is None:
        return {"delay_ms": None, "verdict": "unknown"}
    bias = data.get("bias_ms", (0, 0))
    low, high = sound[0] - frame[1] - bias[1], sound[1] - frame[0] - bias[0]
    left, right = data["allowed_ms"]
    verdict = "unknown"
    if left <= low and high <= right:
        verdict = "pass"
    elif high < left or low > right:
        verdict = "fail"
    return {"delay_ms": [float(low), float(high)], "verdict": verdict}


def lanes(plan):
    """Detect write/write and write/read conflicts in one concurrent group."""
    require(isinstance(plan, dict) and len(plan) >= 2, "Provide at least two owners")
    root = Path.cwd().resolve()
    entries = []
    for owner, scope in plan.items():
        require(label(owner) and isinstance(scope, dict) and scope.keys() <= {"read", "write"},
                "Use named owners with read/write lists")
        start = len(entries)
        for access, paths in scope.items():
            require(isinstance(paths, list), "Paths must be arrays")
            for path in paths:
                key, inode = path_key(root, path)
                entries.append((owner, access, path, key, inode))
        require(start < len(entries), f"Empty scope: {owner}")

    conflicts = []
    for a, b in combinations(entries, 2):
        if a[0] == b[0] or a[1] == b[1] == "read":
            continue
        left, right = a[3] + "/", b[3] + "/"
        if (left.startswith(right) or right.startswith(left)
                or (a[4] is not None and a[4] == b[4])):
            conflicts.append([a[:3], b[:3]])
    return {"conflicts": conflicts}


def select(data):
    """Apply hard eligibility gates, then compare ordered criteria with baseline first."""
    require(isinstance(data, dict) and data.keys() == {"directions", "baseline", "candidates"},
            "Provide directions, baseline and candidates")
    directions, candidates = data["directions"], data["candidates"]
    require(isinstance(directions, list) and directions and all(d in ("min", "max") for d in directions),
            "Use an ordered list of min/max directions")
    require(isinstance(candidates, dict) and len(candidates) >= 2 and "baseline" not in candidates,
            "Provide at least two distinct candidates besides baseline")
    ranking, failed = [], []
    for name, row in [("baseline", data["baseline"]), *candidates.items()]:
        require(label(name) and isinstance(row, dict) and row.keys() <= {"passed", "values"}
                and type(row.get("passed")) is bool, f"Missing check result: {name}")
        if not row["passed"]:
            failed.append(name)
            continue
        values = row.get("values")
        require(isinstance(values, list) and len(values) == len(directions)
                and all(isinstance(v, Decimal) and v.is_finite() for v in values),
                f"Incomplete or invalid measurements: {name}")
        key = tuple(v if d == "min" else v.copy_negate() for d, v in zip(directions, values))
        ranking.append((name, key))
    ranking.sort(key=lambda pair: pair[1])  # Stable ties retain baseline, then input order.
    return {"winner": ranking[0][0] if ranking else None,
            "ranking": [name for name, _ in ranking], "failed": failed}


def blind(proposals):
    require(isinstance(proposals, list) and len(proposals) >= 2 and all(label(p) for p in proposals),
            "Provide at least two redacted proposal texts")
    order = list(range(len(proposals)))
    random.SystemRandom().shuffle(order)
    mapping = {f"P{i}": index for i, index in enumerate(order, 1)}
    return {"anonymous": {key: proposals[index] for key, index in mapping.items()},
            "private_index": mapping}


def git(*arguments):
    result = subprocess.run(["git", *arguments], check=False, capture_output=True, text=True)
    require(result.returncode == 0, result.stderr.strip() or "Git command failed")
    return result.stdout.strip()


def check_workspace(path, head, *, detached=False, include_ignored=False):
    require(git("-C", path, "rev-parse", "--verify", "HEAD") == head, f"HEAD changed: {path}")
    if detached:
        require(not git("-C", path, "branch", "--show-current"), f"Not detached: {path}")
    # A clean status can hide edits marked assume-unchanged or skip-worktree.
    tags = git("-C", path, "ls-files", "-v", "-z").split("\0")
    require(all(not entry or entry.startswith("H ") for entry in tags),
            f"Cannot verify hidden or sparse index entries: {path}")
    options = ["--ignored"] if include_ignored else []
    require(not git("-C", path, "status", "--porcelain", "--untracked-files=all",
                    "--ignore-submodules=none", *options),
            f"Changes detected. Prepare an isolated copy of the intended input: {path}")


def workspaces(count):
    """Create detached worktrees only for a clean, committed starting point."""
    require(count >= 2, "At least two candidates required")
    require(not any(os.environ.get(var) for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")),
            "Use a regular working tree without Git directory or index overrides")
    require(Path(git("rev-parse", "--show-toplevel")).resolve() == Path.cwd().resolve(),
            "Run at the repository root")
    head = git("rev-parse", "--verify", "HEAD")
    check_workspace(".", head)
    base = Path(tempfile.mkdtemp(prefix="multi-agent-")).resolve()
    paths = {}
    try:
        require(Path.cwd().resolve() not in base.parents, "Temporary directory must be outside the project")
        for name in ["baseline", *(f"C{i+1}" for i in range(count))]:
            path = str(base / name)
            git("worktree", "add", "--detach", path, head)
            paths[name] = path
        for path in paths.values():
            check_workspace(path, head, detached=True)
        check_workspace(".", head)
    except (OSError, ValueError):
        for path in paths.values():
            try:
                check_workspace(path, head, detached=True, include_ignored=True)
                git("worktree", "remove", path)
            except (OSError, ValueError):
                pass  # Never force removal or discard files on a partial failure.
        if any(base.iterdir()):
            print(f"Inspect remaining workspaces: {base}", file=sys.stderr)
        else:
            base.rmdir()
        raise
    return {"head": head, "directory": str(base), "paths": paths}


def unique_fields(pairs):
    fields = dict(pairs)
    require(len(fields) == len(pairs), "Duplicate JSON key")
    return fields


def local_market(destination):
    """Build a separately named local catalog without changing an existing Git marketplace."""
    source = Path(__file__).resolve().parents[1]
    root = Path(destination).expanduser().resolve()
    require(source not in root.parents, "Choose a directory outside the plugin")
    root.mkdir(parents=True, exist_ok=False)
    target = root / "plugins" / "multi-agent"
    for folder in (".claude-plugin", ".codex-plugin", ".antigravity-plugin", "skills", "references", "scripts"):
        shutil.copytree(source / folder, target / folder,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copyfile(source / "README.md", target / "README.md")
    catalog = {
        "name": "multi-agent-local",
        "owner": {"name": "Groot"},
        "metadata": {"description": "Multi-Agent local development marketplace"},
        "plugins": [{"name": "multi-agent", "source": "./plugins/multi-agent"}],
    }
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin/marketplace.json").write_text(json.dumps(catalog, indent=2), encoding="utf8")
    return {"marketplace": str(root), "plugin": "multi-agent@multi-agent-local"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for check in (lanes, select, blind, avsync):
        commands.add_parser(check.__name__).set_defaults(check=check)
    commands.add_parser("workspaces").add_argument("--count", type=int, default=3)
    commands.add_parser("local-market").add_argument("destination")
    args = parser.parse_args()
    try:
        if args.command == "workspaces":
            result = workspaces(args.count)
        elif args.command == "local-market":
            result = local_market(args.destination)
        else:
            result = args.check(json.load(sys.stdin.buffer, object_pairs_hook=unique_fields,
                                          parse_float=Decimal, parse_int=Decimal))
    except (ValueError, OSError, OverflowError, InvalidOperation) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result.get("conflicts") else 0


if __name__ == "__main__":
    sys.exit(main())
