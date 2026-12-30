"""Sender-only media contracts. Called inside the Store transaction."""
import hashlib
import json
import re

from store import paths, require


def obj(fields, optional=()):
    return dict(type="object", additionalProperties=False, properties=fields,
                required=[key for key in fields if key not in optional])


def text(limit):
    return dict(type="string", minLength=1, maxLength=limit)


MS = dict(type="integer", minimum=0, maximum=86400000)
QUESTION = obj(dict(q_id=text(8), channel=dict(text(6), enum=["visual", "audio"]), ask=text(320)))
REQUEST = obj(dict(issue_id=text(64), request_id=text(64), start_ms=MS, end_ms=MS,
                   phase=dict(type="string", enum=["scan", "observe", "followup", "verify"]),
                   questions=dict(type="array", items=QUESTION, minItems=1, maxItems=5),
                   prior_task_id=text(24), max_calls=dict(type="integer", minimum=3, maximum=4),
                   reuse_session=dict(type="integer", minimum=1, maximum=1)),
              ("prior_task_id", "max_calls", "reuse_session"))
REQUEST["description"] = ("Blind media observation. QA, files, read, one clip up to 30s. "
                          "Only neutral questions Q1..Q99 and derived media reach the observer. "
                          "Use a unique request_id per recipient. Budget 3 per issue, 4 with explicit consent.")


def source(root, names):
    name, = paths(root, names)
    path = root / name
    require(path.suffix.lower() in {".mov", ".mp4", ".m4a", ".mkv", ".webm", ".wav", ".mp3", ".flac", ".ogg"},
            "Unsupported media file")
    require(path.is_file() and path.stat().st_nlink == 1, "Missing or linked media")
    with path.open("rb") as handle:
        data = handle.read(32 * 1024**2 + 1)
    require(0 < len(data) <= 32 * 1024**2, "Expected up to 32 MiB of media")
    return hashlib.sha256(data).hexdigest(), data


def batch(store, tasks):
    """An exact whole-batch replay returns its receipt without scheduling new jobs."""
    if not any("media" in item for item in tasks):
        return None, []
    require(all("media" in item for item in tasks), "Keep media jobs in a separate group")
    inputs = []
    repeats = []
    for item in tasks:
        require(item.keys() <= {"to", "kind", "scope", "permission", "files", "request", "label",
                                "model", "effort", "media", "max_revisions", "require_approval"}
                and item["kind"] == "qa" and item.get("scope") == "files" and item.get("permission") == "read"
                and not item.get("max_revisions") and len(item.get("files", [])) == 1,
                "Media requires standalone qa, files, read and one recording")
        spec = item["media"]
        require(not spec.get("reuse_session") or item["to"] == "antigravity",
                "Only Antigravity supports media session reuse")
        require(0 < spec["end_ms"] - spec["start_ms"] <= 30000, "Select a window of up to 30 seconds")
        qs = spec["questions"]
        require(len({q["q_id"] for q in qs}) == len(qs)
                and all(re.fullmatch(r"Q[1-9][0-9]?", q["q_id"]) and q["ask"].strip() for q in qs),
                "Use unique question IDs Q1..Q99")
        digest, _ = source(store.root, item["files"])
        inputs.append(digest)
        repeats.extend(store.rows("""SELECT batch, group_id FROM media_tasks JOIN chat_tasks USING(task)
            WHERE sender=? AND generation=? AND request_id=?""", store.agent, store.generation, spec["request_id"]))
    require(len(set(item["media"]["request_id"] for item in tasks)) == len(tasks), "Duplicate request_id")
    identity = hashlib.sha256(json.dumps([tasks, inputs], sort_keys=True).encode()).hexdigest()
    if repeats:
        require(len(repeats) == len(tasks) and all(r["batch"] == identity for r in repeats),
                "request_id already used with different data")
        return repeats[0]["group_id"], []
    return None, [(digest, identity) for digest in inputs]


def reserve(store, key, spec, digest, identity):
    prior = spec.get("prior_task_id")
    phase = spec["phase"]
    require(bool(prior) == (phase in ("followup", "verify")), "Check phase and prior_task_id")
    require(not spec.get("reuse_session") or phase == "followup", "Only followup can reuse a provider session")
    if prior:
        row = store.one("""SELECT m.spec,m.digest FROM media_tasks m JOIN chat_tasks c USING(task)
                        JOIN tasks t ON m.task=t.id WHERE t.state='done' AND m.task=? AND m.issue=?
                        AND m.sender=? AND c.generation=?""", prior, spec["issue_id"], store.agent, store.generation)
        if phase == "verify":
            require(row["digest"] != digest, "Verification needs a new recording")
            require(json.loads(row["spec"])["questions"] == spec["questions"], "Keep verification questions fixed")
        else:
            require(row["digest"] == digest, "Follow-up requires the same recording")
    store.db.execute("INSERT INTO media_tasks VALUES(?,?,?,?,?,?,?,0)",
                     (key, store.agent, spec["issue_id"], spec["request_id"], digest, identity, json.dumps(spec)))
    budget(store, spec, store.agent)


def budget(store, spec, sender, charging=False):
    total = store.one("""SELECT coalesce(sum(max(m.calls, t.state IN ('running','paused','waiting_approval',
                      'waiting_user'))),0) AS used FROM media_tasks m JOIN chat_tasks c USING(task)
                      JOIN tasks t ON t.id=m.task WHERE m.sender=? AND m.issue=? AND c.generation=?""",
                      sender, spec["issue_id"], store.generation)["used"]
    # A fourth explicitly authorized reservation must not block earlier first turns.
    limit = spec.get("max_calls", 3)
    if charging and total == 4:
        specs = store.rows("""SELECT m.spec FROM media_tasks m JOIN chat_tasks c USING(task)
                              WHERE m.sender=? AND m.issue=? AND c.generation=?""",
                           sender, spec["issue_id"], store.generation)
        if any(json.loads(row["spec"]).get("max_calls") == 4 for row in specs):
            limit = 4
    require(total <= limit, "Media call budget exhausted")
    return total
