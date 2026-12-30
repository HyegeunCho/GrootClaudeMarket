"""Regression for valid worker turns that failed at the final ledger boundary."""
import json
from unittest.mock import patch
from test_subscription import Fixture, cli
from chat import Chat
from protocol import call


class Rejected(Fixture):
    def dispatch(self, **reply):
        runtime = Chat()
        self.stack.callback(runtime.close)
        self.rpc = lambda name, **args: call("codex", name, dict(project=str(self.root), **args), chat=runtime)
        with patch.object(cli, "execute", return_value=reply):
            task = self.rpc("request_task", kind="qa", to="antigravity", request="inspect")
            result = self.rpc("wait_for_group", group_id=task["group_id"], seconds=5)
        self.assertEqual(result["state"], "blocked")
        return result["tasks"][0]

    def test_oversized_evidence_survives_but_is_not_in_history(self):
        payload = json.dumps({"text": "A"*4010})
        task = self.dispatch(status="done", summary="normal", evidence=payload)
        job = task["jobs"][0]
        self.assertRegex(job["result"]["evidence"], r"evidence.*4022.*4000")
        self.assertNotIn("AAAA", json.dumps(task))
        args = dict(task_id=task["id"], job_id=job["id"])
        copy = self.rpc("get_rejected_result", **args)
        self.assertTrue(copy["untrusted"])
        self.assertEqual(copy["fields"]["evidence"], payload)
        with self.assertRaises(ValueError):
            self.claude.run("get_rejected_result", **args)
        self.codex.db.execute("UPDATE rejected_results SET expires=1")
        with self.assertRaises(ValueError):
            self.rpc("get_rejected_result", **args)

    def test_report_only_the_bad_field_and_preserve_valid_sibling(self):
        task = self.dispatch(status="done", summary=" ", evidence="ok")
        job = task["jobs"][0]
        self.assertIn("summary", job["result"]["evidence"])
        self.assertEqual(self.rpc("get_rejected_result",task_id=task["id"],job_id=job["id"])["fields"]["evidence"], "ok")
        task = self.dispatch(status="done", summary="ok", evidence=["DO_NOT_ECHO"])
        reason = task["jobs"][0]["result"]["evidence"]
        self.assertIn("evidence",reason)
        self.assertNotIn("DO_NOT_ECHO",reason)
