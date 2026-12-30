"""Exercise the plugin's actual CLI in private directories with no model or network access."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
TOOL = PLUGIN / "scripts" / "multi.py"


class ToolTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name)
        self.root = self.parent / "test project"
        self.root.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(TMPDIR=str(self.parent), TMP=str(self.parent), TEMP=str(self.parent),
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def cli(self, command, data=None, *args, code=0):
        proc = subprocess.run([sys.executable, "-I", "-B", str(TOOL), command, *args],
                              input=data if isinstance(data, str) else json.dumps(data),
                              cwd=self.root, env=self.env, check=False, capture_output=True, text=True)
        self.assertEqual(proc.returncode, code, proc.stderr + proc.stdout)
        if code == 2:
            self.assertNotIn("Traceback", proc.stderr)
            return proc.stderr
        return json.loads(proc.stdout)


class Media(ToolTest):
    def test_avsync_bounds_and_uncertainty(self):
        base = dict(allowed_ms=[0, 30], frame_pts_ms=[600, 600], waveform_onset_ms=[612, 625])
        self.assertEqual(self.cli("avsync", base)["verdict"], "pass")
        self.assertEqual(self.cli("avsync", dict(base, waveform_onset_ms=[642, 655]))["verdict"], "fail")
        self.assertEqual(self.cli("avsync", dict(base, waveform_onset_ms=[618, 641]))["verdict"], "unknown")
        self.assertEqual(self.cli("avsync", dict(base, waveform_onset_ms=None))["verdict"], "unknown")
        self.assertEqual(self.cli("avsync", dict(base, bias_ms=[5, 20]))["delay_ms"], [-8, 20])
        for patch in (dict(frame_pts_ms=[20, 10]), dict(waveform_onset_ms=[False, 1]), dict(model_ms=1100)):
            self.cli("avsync", dict(base, **patch), code=2)


class Lanes(ToolTest):
    def test_shared_reads_and_prefix_siblings(self):
        result = self.cli("lanes", {
            "a": {"read": ["config"], "write": ["src/ui"]},
            "b": {"read": ["config"], "write": ["src/ui-test"]},
        })
        self.assertEqual(result["conflicts"], [])

    def test_directory_write_read_and_case_normalization(self):
        result = self.cli("lanes", {
            "a": {"write": ["src/UI", "caf\u00e9"]},
            "b": {"read": ["src/ui/input.cs"], "write": ["cafe\u0301"]},
        }, code=1)
        self.assertEqual(len(result["conflicts"]), 2)

    def test_hardlink_alias(self):
        (self.root / "a").touch()
        os.link(self.root / "a", self.root / "b")
        self.cli("lanes", {"x": {"write": ["a"]}, "y": {"read": ["b"]}}, code=1)

    def test_normalization_after_casefold_for_new_files(self):
        self.cli("lanes", {"x": {"write": ["\u0390.txt"]}, "y": {"write": ["\u03aa\u0301.txt"]}}, code=1)

    def test_unsafe_paths_are_not_assigned(self):
        (self.root / "link").symlink_to(self.parent, target_is_directory=True)
        for path in ("../a", "/a", "C:/a", ".git/HEAD", "link/file", "src/*", "a//b"):
            with self.subTest(path=path):
                self.cli("lanes", {"a": {"write": [path]}, "b": {"write": ["ui"]}}, code=2)

    def test_duplicate_owner_and_bad_scope(self):
        self.cli("lanes", '{"a": {"read":["x"]}, "a":{"read":["z"]}, "b":{"write":["y"]}}', code=2)
        self.cli("lanes", {"a": {"reads": ["x"]}, "b": {"write": ["y"]}}, code=2)


class Selection(ToolTest):
    def setUp(self):
        super().setUp()
        self.data = {
            "directions": ["min", "max"],
            "baseline": {"passed": True, "values": [120, 10]},
            "candidates": {
                "a": {"passed": True, "values": [80, 10]},
                "b": {"passed": False, "values": [1, 100]},
                "c": {"passed": True, "values": [80, 12]},
            },
        }

    def test_eligibility_then_ordered_metrics(self):
        self.assertEqual(self.cli("select", self.data), {
            "winner": "c", "ranking": ["c", "a", "baseline"], "failed": ["b"]})

    def test_baseline_wins_ties_and_regressions(self):
        for values in ([80, 12], [70, 5]):
            self.data["baseline"]["values"] = values
            self.assertEqual(self.cli("select", self.data)["winner"], "baseline")

    def test_mixed_large_decimal_and_integer_do_not_reverse_ranking(self):
        data = """{"directions":["min"], "baseline":{"passed":true,"values":[1700000000000000001]},
                   "candidates":{"a":{"passed":true,"values":[1700000000000000002.0]},
                                 "b":{"passed":false}}}"""
        self.assertEqual(self.cli("select", data)["winner"], "baseline")
        self.assertEqual(self.cli("select", data.replace("min", "max"))["winner"], "a")

    def test_failed_baseline_and_no_valid_result(self):
        self.data["baseline"] = {"passed": False}
        self.assertEqual(self.cli("select", self.data)["winner"], "c")
        self.data["candidates"] = {"a": {"passed": False}, "b": {"passed": False}}
        self.assertIsNone(self.cli("select", self.data)["winner"])

    def test_no_guessing_missing_or_invalid_measurements(self):
        for values in ([1], None, [True, 1], [1, float("nan")], [1, float("inf")]):
            self.data["baseline"]["values"] = values
            self.cli("select", self.data, code=2)
        self.data["baseline"] = {"passed": "false"}
        self.cli("select", self.data, code=2)

    def test_duplicate_or_reserved_candidate(self):
        self.data["candidates"]["baseline"] = {"passed": True, "values": [1, 2]}
        self.cli("select", self.data, code=2)

    def test_anonymous_payload_round_trip(self):
        items = ["설계 A", "설계 B", "설계 B"]
        result = self.cli("blind", items)
        self.assertEqual(sorted(result["private_index"].values()), [0, 1, 2])
        self.assertEqual(set(result["anonymous"]), {"P1", "P2", "P3"})
        for name, source in result["private_index"].items():
            self.assertEqual(result["anonymous"][name], items[source])
        self.cli("blind", [{"author": "agent", "body": "B"}, "안"], code=2)

    def test_rejects_invalid_utf8_surrogates(self):
        self.cli("blind", r'["\udcff", "text"]', code=2)
        self.cli("blind", r'["\ud800", "text"]', code=2)


class Workspaces(ToolTest):
    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.root,
                                       env=self.env, text=True).strip()

    def setUp(self):
        super().setUp()
        self.git("init", "-q")
        (self.root / "input").write_text("original")
        self.git("add", "input")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "[테스트] 격리용 기준 파일 추가")

    def test_detached_and_independent(self):
        head = self.git("rev-parse", "HEAD")
        result = self.cli("workspaces", None, "--count", "2")
        self.assertEqual(result["head"], head)
        paths = {k: Path(v) for k, v in result["paths"].items()}
        self.assertEqual(set(paths), {"baseline", "C1", "C2"})
        for path in paths.values():
            self.assertEqual(self.git("rev-parse", "HEAD", cwd=path), head)
            self.assertEqual(self.git("branch", "--show-current", cwd=path), "")
            self.assertNotIn(self.root, path.parents)
        (paths["C1"] / "input").write_text("updated")
        for path in (paths["baseline"], paths["C2"], self.root):
            self.assertEqual((path / "input").read_text(), "original")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_refuses_user_changes_and_invalid_count(self):
        before = self.git("worktree", "list", "--porcelain")
        self.cli("workspaces", None, "--count", "1", code=2)
        (self.root / "new").write_text("new")
        self.cli("workspaces", code=2)
        self.git("add", "new")
        (self.root / "input").write_text("modified")
        status = self.git("status", "--porcelain")
        self.cli("workspaces", code=2)
        self.assertEqual(self.git("worktree", "list", "--porcelain"), before)
        self.assertEqual(self.git("status", "--porcelain"), status)

    def test_hidden_index_changes(self):
        for flag in ("assume-unchanged", "skip-worktree"):
            self.git("update-index", "--" + flag, "input")
            (self.root / "input").write_text("hidden change")
            self.assertEqual(self.git("status", "--porcelain"), "")
            self.cli("workspaces", code=2)
            self.assertEqual((self.root / "input").read_text(), "hidden change")
            self.git("update-index", "--no-" + flag, "input")
            (self.root / "input").write_text("original")

    def test_rejects_shared_index_override(self):
        self.env["GIT_INDEX_FILE"] = str(self.root / ".git" / "index")
        self.cli("workspaces", code=2)
        self.assertFalse(list(self.parent.glob("multi-agent-*")))

    def hook(self, body):
        hook = self.root / ".git" / "hooks" / "post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\n" + body + "\n")
        hook.chmod(0o755)

    def test_checkout_mutation_is_detected(self):
        self.hook('if [ "$(basename "$PWD")" = C1 ]; then echo altered > input; fi')
        error = self.cli("workspaces", None, "--count", "2", code=2)
        self.assertIn("Inspect remaining workspaces", error)
        self.assertEqual((self.root / "input").read_text(), "original")
        self.assertEqual(len(list(self.parent.glob("multi-agent-*/C1/input"))), 1)
        self.assertFalse(list(self.parent.glob("multi-agent-*/baseline")))

    def test_partial_failure_preserves_ignored_hook_output(self):
        (self.root / ".git" / "info" / "exclude").write_text("*.ignored\n")
        self.hook('if [ "$(basename "$PWD")" = baseline ]; then echo keep > local.ignored; else exit 1; fi')
        error = self.cli("workspaces", None, "--count", "2", code=2)
        self.assertIn("Inspect remaining workspaces", error)
        saved = list(self.parent.glob("multi-agent-*/baseline/local.ignored"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_text().strip(), "keep")


class Install(ToolTest):
    def test_local_market_is_standalone_and_refuses_overwrite(self):
        destination = self.parent / "local market"
        result = self.cli("local-market", None, str(destination))
        manifest = destination / ".claude-plugin" / "marketplace.json"
        catalog = json.loads(manifest.read_text(encoding="utf8"))
        entry, = catalog["plugins"]
        self.assertEqual(result["plugin"], entry["name"] + "@" + catalog["name"])
        bundle = destination / entry["source"]
        for file in PLUGIN.rglob("*"):
            if file.is_file() and file.suffix in (".md", ".json", ".py") and "tests" not in file.parts:
                self.assertEqual((bundle / file.relative_to(PLUGIN)).read_bytes(), file.read_bytes())
        self.cli("local-market", None, str(destination), code=2)

    def test_shared_bundle(self):
        expected = {"auto", "verify", "parallel", "best-of", "council", "review"}
        manifests = {host: json.loads((PLUGIN / f".{host}-plugin/plugin.json").read_text(encoding="utf8"))
                     for host in ("claude", "codex", "antigravity")}
        self.assertEqual({p["name"] for p in manifests.values()}, {"multi-agent"})
        self.assertEqual(len({p["version"] for p in manifests.values()}), 1)
        for host, manifest in manifests.items():
            # Antigravity discovers the skills directory without a manifest field.
            skills = "./skills/" if host == "antigravity" else manifest["skills"]
            for folder in [skills] if isinstance(skills, str) else skills:
                found = {p.parent.name for p in (PLUGIN / folder).glob("*/SKILL.md")}
                self.assertEqual(found, expected)
        for file in PLUGIN.rglob("*.md"):
            for path in re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", file.read_text(encoding="utf8")):
                if "://" not in path:
                    target = (file.parent / path).resolve()
                    self.assertIn(PLUGIN, target.parents)
                    self.assertTrue(target.exists(), target)


if __name__ == "__main__":
    unittest.main()
