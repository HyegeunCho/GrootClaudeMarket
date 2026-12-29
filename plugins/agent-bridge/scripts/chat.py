"""Run only this MCP sender's explicit assignments. No desktop wakeups or global polling."""

import contextlib
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import subscription
from locking import runner
from store import Store

ATTEMPTS = 3


class Chat:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="bridge-cli")
        self.active = set()
        self.closed = False
        self.errors = {}
        self.halt = threading.Event()
        self.lock = threading.Lock()

    def close(self):
        # A dropped client must not replay a partially completed edit on reconnect.
        with self.lock:
            self.closed = True
        self.pool.shutdown(wait=True)

    def schedule(self, store, group):
        """Dispatch ready work only. A completed job may unlock a review or another writer."""
        if group["state"] != "running":
            return
        with self.lock:
            if self.closed or self.halt.is_set():
                return
            failed = False
            busy = bool(group.get("attention"))
            for task in group["tasks"]:
                if task["state"] != "running" or task.get("stop_requested"):
                    continue
                for job in task["jobs"]:
                    busy |= job["state"] == "claimed"
                    if job["state"] != "queued" or job["kind"] == "report":
                        continue
                    # One worker per job, so an agent can read for several assignments at once.
                    key = (store.root, store.generation, task["owner"], group["group_id"], job["agent"], job["id"])
                    if self.errors.get(key, 0) >= ATTEMPTS:
                        failed = True
                        continue
                    busy = True
                    if key not in self.active:
                        self.active.add(key)
                        self.pool.submit(self._work, key)
            # One agent's failure must not hide the others' results or a question for the user.
            if failed and not busy:
                raise ValueError("CLI dispatch failed. Check project registration, then cancel and resubmit the task.")

    def _work(self, key):
        root, generation, owner, group_id, agent, job_id = key
        try:
            with contextlib.closing(Store(root, agent)) as worker, runner(root) as lock:
                if worker.generation != generation:
                    return
                claim = worker.run("claim_chat", group_id=group_id, owner=owner, runner=lock.name, job_id=job_id)
                if not claim:
                    return
                if "token" in claim:
                    claim.update(_halt=self.halt, _inherit=lock.inherit)
                    try:
                        subscription.run_claim(worker, claim)
                    except Exception:
                        # Last-resort cleanup if even recording a blocked result failed.
                        worker.run("fail_chat", job_id=claim["job_id"], token=claim["token"])
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            with self.lock:
                self.errors[key] = self.errors.get(key, 0) + 1
            return
        else:
            with self.lock:
                self.errors.pop(key, None)
        finally:
            with self.lock:
                self.active.discard(key)
        with contextlib.closing(Store(root, owner)) as sender:
            if sender.generation == generation:
                self.schedule(sender, sender.run("get_group_status", group_id=group_id))
