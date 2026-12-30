"""No accounts, live services or project recordings are needed."""
import json
import shutil
import subprocess
from unittest import skipUnless
from unittest.mock import patch

from test_subscription import Fixture, cli
from chat import Chat
from protocol import call

QUESTIONS = [dict(q_id="Q1", channel="visual", ask="화면에 어떤 변화가 있나요?"),
             dict(q_id="Q2", channel="audio", ask="어떤 소리가 들리나요?")]


def member(label="A", **options):
    media = dict(issue_id="trial", request_id=label, phase="observe", start_ms=0, end_ms=1200,
                 questions=QUESTIONS)
    media.update(options)
    return dict(label=label, kind="qa", to="claude", scope="files", permission="read",
                files=["secret.mkv"], request="secret answer", media=media)


class Reuse(Fixture):
    def test_rejected_media_preserves_only_answer_fields(self):
        from media import Observation
        from store import InvalidResult
        observer = Observation.__new__(Observation)
        observer.spec = dict(questions=QUESTIONS)
        answer = dict(q_id="Q1", state="observed", start_ms=4, end_ms=10, ref="f01.png",
                      observation="seen", confidence="high", debug="DO_NOT_STORE")
        with self.assertRaises(InvalidResult) as failure:
            observer.result(dict(answers=[answer]))
        recovered = failure.exception.fields["evidence"]
        self.assertIn("seen", recovered)
        self.assertNotIn("DO_NOT_STORE", recovered)

    def test_session_mismatch_at_completion_rejected(self):
        from media import Observation
        observer = Observation.__new__(Observation)
        observer.session = "session-001"
        observer.receipt = {}
        with self.assertRaisesRegex(ValueError, "session"):
            observer.confirm([dict(conversation_id="session-001"), dict(result=dict(conversation_id="session-002"))])

    def test_materials_are_bounded_and_expire(self):
        from media import Cache
        cache = Cache(5, 10)
        def make():
            return {"audio.wav": (b"1234", {})}
        with patch("media.time.monotonic", return_value=10) as now:
            self.assertFalse(cache.samples("first", make)[1])
            self.assertTrue(cache.samples("first", make)[1])
            self.assertFalse(cache.samples("second", make)[1])
            self.assertFalse(cache.samples("first", make)[1])
            now.return_value = 21
            self.assertFalse(cache.samples("first", make)[1])

    def test_session_is_single_use_same_binding_only(self):
        from media import Cache
        cache = Cache(10, 10)
        cache.remember("task", ("scope", "model"), "session")
        with self.assertRaisesRegex(ValueError, "session"):
            cache.resume("task", ("scope", "other"))
        self.assertEqual(cache.resume("task", ("scope", "model")), "session")
        with self.assertRaisesRegex(ValueError, "session"):
            cache.resume("task", ("scope", "model"))


class Policy(Fixture):
    def setUp(self):
        super().setUp()
        self.path = self.root / "secret.mkv"
        self.path.write_bytes(b"test")

    def group(self, *items):
        return self.codex.run("request_group", tasks=list(items))

    def test_scope_and_blind_rules_apply_to_each_member(self):
        for extra in (dict(scope="project"), dict(permission="test"), dict(kind="implement"),
                      dict(max_revisions=1), dict(reviewers=["codex"]), dict(conversation_id="X"),
                      dict(files=["Game.cs"]), dict(media=member(questions=QUESTIONS*2)["media"])):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.group(member(), dict(member("B"), **extra))
        self.assertFalse(self.codex.rows("SELECT 1 FROM tasks"))

    def test_older_worker_cannot_claim_media_as_generic_file_job(self):
        import sqlite3
        task = self.group(member())["tasks"][0]
        with self.assertRaises(sqlite3.IntegrityError):
            self.codex.db.execute("UPDATE jobs SET state='chat_claiming' WHERE task=?", (task["id"],))

    def test_issue_budget_and_replay_are_atomic(self):
        group = self.group(member(), member("B"))
        self.assertEqual(group, self.group(member(), member("B")))
        with self.assertRaisesRegex(ValueError, "request_id"):
            self.group(member(end_ms=600))
        with self.assertRaisesRegex(ValueError, "budget"):
            self.group(member("C"), member("D"))
        self.group(member("C"))
        self.group(member("D", max_calls=4))
        with self.assertRaisesRegex(ValueError, "budget"):
            self.group(member("E", max_calls=4))
        self.assertEqual(len(self.codex.rows("SELECT 1 FROM tasks")), 4)

    def test_verify_requires_same_questions_new_bytes_and_new_session(self):
        key = self.group(member())["tasks"][0]["id"]
        self.codex.db.execute("UPDATE tasks SET state='done'")
        args = dict(phase="verify", prior_task_id=key)
        with self.assertRaisesRegex(ValueError, "recording"):
            self.group(member("B", **args))
        self.path.write_bytes(b"new")
        for opts in (dict(questions=QUESTIONS[:1]), dict(reuse_session=1)):
            with self.assertRaises(ValueError):
                self.group(member("B", **args, **opts))
        self.group(member("B", **args))


@skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg required")
class Observation(Fixture):
    def setUp(self):
        super().setUp()
        runtime = Chat()
        self.stack.callback(runtime.close)
        self.rpc = lambda name, **args: call("codex", name, dict(project=str(self.root), **args), chat=runtime)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=64x64:r=5:d=1.2",
                        "-f", "lavfi", "-i", "anullsrc=d=1.2", "-c:v", "ffv1", "-c:a", "pcm_s16le",
                        str(self.root / "secret.mkv")], check=True)

    def test_track_absence_is_distinct_from_silence_and_ranges_are_relative(self):
        from media import extract, audio_levels
        video = self.root / "silent.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.root/"secret.mkv"), "-an",
                        "-c:v", "mpeg4", str(video)], check=True)
        channels = {"visual", "audio"}
        samples = extract(video.read_bytes(), 350, 900, channels, cli.resolve_binary)
        self.assertEqual(list(samples), ["f01.png", "f02.png", "f03.png"])
        self.assertEqual(samples["f01.png"][1]["at_ms"], 50)
        with self.assertRaisesRegex(ValueError, "No requested"):
            extract(video.read_bytes(), 0, 600, {"audio"}, cli.resolve_binary)
        samples = extract((self.root/"secret.mkv").read_bytes(), 350, 900, {"audio"}, cli.resolve_binary)
        self.assertEqual(list(samples), ["audio.wav"])
        self.assertEqual(samples["audio.wav"][1]["duration_ms"], 550)
        self.assertTrue(audio_levels(samples["audio.wav"][0])["digital_silence"])

    def test_local_timing_candidates_in_either_order(self):
        from media import extract, audio_levels
        for at in (200, 800):
            clip = self.root / f"{at}.mkv"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "color=s=64x64:r=10:d=1,drawbox=color=white:t=fill:enable='eq(n,5)'",
                            "-f", "lavfi", "-i", f"aevalsrc='if(between(n,{at*16},{at*16+800}),0.5,0)':s=16000:d=1",
                            "-c:v", "ffv1", "-c:a", "pcm_s16le", str(clip)], check=True)
            samples = extract(clip.read_bytes(), 100, 1000, {"audio", "visual"}, cli.resolve_binary)
            self.assertEqual(samples["f05.png"][1]["at_ms"], 400)
            self.assertNotEqual(samples["f05.png"][0], samples["f04.png"][0])
            self.assertEqual(audio_levels(samples["audio.wav"][0])["first_above_threshold_ms"], at-100)

    def test_gemini_followup_is_bound_to_same_capture_in_confirmed_session(self):
        def response(binary, args, cwd, data=None, progress=None, **kw):
            resumed = "--conversation" in args
            if resumed:
                self.assertEqual(args[args.index("--conversation")+1], "session-001")
            self.assertNotIn("session-001", data)
            self.assertNotIn("secret", data)
            self.assertNotIn("first_above_threshold_ms", data)
            for name in ("f01.png", "audio.wav"):
                progress.observe({"step_update": dict(step_type="tool", state="DONE", tool_name="read_file",
                                  tool_info=dict(parameters=dict(Path=str(cwd / name))))})
            answers = [dict(q_id=q["q_id"], state=state, start_ms=0, end_ms=50, ref=ref,
                            observation="signal", confidence="low") for q, ref, state in
                       zip(QUESTIONS, ["f01.png","audio.wav"], ["observed", "not_observed"])]
            return "\n".join(map(json.dumps, [
                dict(event="init", conversation_id="session-001",
                     init=dict(permission_mode="request-review", model="gemini-4-neon-high")),
                dict(event="result", result=dict(status="SUCCESS", conversation_id="session-001",
                     structured_output=dict(answers=answers)))]))
        def run(item):
            args = dict(item, to="antigravity", model="gemini-4-neon", effort="high")
            group = self.rpc("request_group", tasks=[args])
            done = self.rpc("wait_for_group", group_id=group["group_id"], seconds=8)
            self.assertEqual(done["state"], "done", done)
            return done["tasks"][0]
        with patch.object(cli, "executable", return_value="agy"), patch.object(cli, "run", side_effect=response), \
                patch.object(cli, "agy_auth", return_value={"auth":"api"}):
            first = run(member())
            follow = run(member("B", phase="followup", prior_task_id=first["id"], reuse_session=1))
        info = follow["jobs"][0]["observed"]["media"]
        self.assertTrue(info["cache_hit"])
        self.assertTrue(info["session_reused"])
        self.assertNotIn("session-001", json.dumps(follow))

    def test_partial_access_filters_claims_and_does_not_send_private_fields(self):
        def response(binary, args, cwd, data=None, progress=None, **kw):
            self.assertNotIn("secret", data)
            self.assertNotIn("trial", data)
            self.assertNotIn("project_environment", data)
            self.assertNotIn(str(self.root), data)
            self.assertTrue((cwd / "audio.wav").is_file())
            self.assertFalse((cwd / "secret.mkv").exists())
            progress.observe({"type":"assistant", "message":{"content":[dict(
                type="tool_use", name="Read", id="r1", input=dict(file_path=str(cwd / "f01.png")))]}})
            progress.observe({"type":"user", "message":{"content":[dict(
                type="tool_result", tool_use_id="r1", content=[dict(type="image")])]}})
            answers = [dict(q_id=q["q_id"], state="observed", start_ms=0, end_ms=50, ref=ref,
                            observation="signal", confidence="low") for q, ref in zip(QUESTIONS, ["f01.png","audio.wav"])]
            return json.dumps(dict(subtype="success", is_error=False, modelUsage={"claude-sonnet-4-6": {}},
                                   structured_output=dict(answers=answers)))
        with patch.object(cli,"executable",return_value="claude"), patch.object(cli,"run",side_effect=response), \
                patch.object(cli,"claude_auth",return_value={"auth":"oauth"}):
            args = member()
            del args["label"]
            receipt = self.rpc("request_task", **args)
            result = self.rpc("wait_for_group", group_id=receipt["group_id"], seconds=8)
        job = result["tasks"][0]["jobs"][0]
        self.assertEqual(result["state"], "done", job)
        answers = json.loads(job["result"]["evidence"])["answers"]
        self.assertEqual([a["state"] for a in answers], ["observed","unavailable"])
        self.assertEqual(job["observed"]["media"]["access"], ["f01.png"])
