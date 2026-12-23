"""Runner coordination and private progress. Never store model text, URLs or tool inputs here."""
import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time
from contextlib import contextmanager


def save(path, value):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as f:
            tmp = f.name
            json.dump(value, f, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


@contextmanager
def shared(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "coordination.db", timeout=12)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def readiness(folder, port, probe, delay=0, now=None, force=False):
    """One bounded health probe for both schedulers. Persist one incident per outage."""
    now = time.time() if now is None else now
    with shared(folder) as db:
        db.execute("CREATE TABLE IF NOT EXISTS health(port INTEGER PRIMARY KEY, retry REAL, incident INTEGER, recovered REAL)")
        db.execute("CREATE TABLE IF NOT EXISTS outages(port INTEGER, first REAL, last REAL, attempts INTEGER, recovered REAL)")
        retry, incident, recovered = db.execute("SELECT retry,incident,recovered FROM health WHERE port=?", (port,)).fetchone() or (0, None, 0)
        if now >= retry or (force and incident is None):
            if probe():
                if incident is not None:
                    db.execute("UPDATE outages SET recovered=? WHERE rowid=?", (now, incident))
                    recovered = now
                incident, retry = None, now + 30
            else:
                if incident is None:
                    incident = db.execute("INSERT INTO outages VALUES(?,?,?,0,NULL)", (port, now, now)).lastrowid
                db.execute("UPDATE outages SET last=?, attempts=attempts+1 WHERE rowid=?", (now, incident))
                failures = db.execute("SELECT attempts FROM outages WHERE rowid=?", (incident,)).fetchone()[0]
                retry = now + min(3600, 300 * 2 ** min(4, failures - 1))
            db.execute("INSERT OR REPLACE INTO health VALUES(?,?,?,?)", (port, retry, incident, recovered))
        if incident is not None:
            return "server unavailable", retry
        if recovered and now < recovered + delay:
            return "staggered recovery", recovered + delay
        return "ready", now


def last_incident(folder, port):
    path = folder / "coordination.db"
    if not path.exists():
        return None
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    try:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT first,last,attempts,recovered FROM outages WHERE port=? ORDER BY rowid DESC LIMIT 1", (port,)).fetchone()
        return dict(row) if row else None
    except sqlite3.OperationalError:
        return None
    finally:
        db.close()


def pace(folder, group, rpm, cooldown=0, now=None):
    """Claim one account slot under the same lock as peers. Never sleep with it held."""
    now = time.time() if now is None else now
    interval = 60 / max(1, rpm)
    with shared(folder) as db:
        db.execute("CREATE TABLE IF NOT EXISTS pacing(account TEXT PRIMARY KEY, sent REAL, next REAL)")
        row = db.execute("SELECT sent,next FROM pacing WHERE account=?", (group,)).fetchone()
        sent, free = row if row else (0, 0)
        if cooldown:
            db.execute("INSERT OR REPLACE INTO pacing VALUES(?,?,?)", (group, sent, max(free, now + cooldown)))
            return
        wait = max(free, sent + interval) - now if row else 0
        if wait > 0:
            return wait
        db.execute("INSERT OR REPLACE INTO pacing VALUES(?,?,?)", (group, now, now + interval))
        return 0


class Duplicate(ValueError):
    pass


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def resource_id(value):
    value = str(value or "")
    if re.fullmatch(r"[a-zA-Z0-9-]{1,64}(?:\.(?:png|jpeg|gif|webp|mp4|webm))?", value):
        return value
    return ""


class Progress:
    def __init__(self, folder):
        self.path = folder / "checkpoint.json"
        self.overflow = folder / "pending-writes.db"
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.records = self.data.setdefault("writes", [])
        self.started = time.time()
        self.resuming = self.data.get("phase") in ("processing", "retrying", "closing", "interrupted") or self.data.get("interrupted", False)
        self.first_progress = None
        self.last_beat = 0

    def phase(self, name, **metrics):
        self.data.update(phase=name, updated=time.time(), **metrics)
        save(self.path, self.data)

    def start(self):
        if not self.resuming:
            self.records[:] = [r for r in self.records if r["state"] in ("requested", "accepted", "uncertain")]
            self.data.pop("intent_wake", None)
        for field in ("retry_at", "fault"):
            self.data.pop(field, None)
        self.phase("processing", started=self.started, first_continuation_s=None, last_progress=self.started, interrupted=True)

    def signal(self, tool, **metrics):
        now = time.time()
        if self.resuming and self.first_progress is None and tool not in ("wake_context", "capabilities", "sense"):
            self.first_progress = round(now - self.started, 2)
        self.phase("processing", last_progress=now, last_tool=tool, first_continuation_s=self.first_progress, **metrics)

    def output(self):
        now = time.time()
        if now - self.last_beat > 10:
            self.phase("processing", last_output=now)
            self.last_beat = now

    def response(self, seconds):
        recent = self.data.get("durations", [])[-19:] + [round(max(0.01, seconds), 2)]
        self.phase("processing", durations=recent, last_output=time.time())

    def warning(self, ceiling):
        samples = self.data.get("durations", [])
        if len(samples) < 4:
            return min(ceiling / 2, 300)
        return min(ceiling * 0.75, max(30, 2 * sorted(samples)[math.ceil(len(samples) * .95) - 1]))

    def _pending_store(self, save_record=None, remove=None, request=None):
        """Spill unresolved writes without evicting their replay protection."""
        if not self.overflow.exists() and not save_record:
            return []
        db = sqlite3.connect(self.overflow)
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS pending(request TEXT PRIMARY KEY, record TEXT)")
                if save_record:
                    db.execute("INSERT OR REPLACE INTO pending VALUES(?,?)", (save_record["request"], json.dumps(save_record)))
                elif remove:
                    db.execute("DELETE FROM pending WHERE request=?", (remove,))
                else:
                    rows = (db.execute("SELECT record FROM pending WHERE request=?", (request,)) if request
                            else db.execute("SELECT record FROM pending ORDER BY rowid"))
                    return [json.loads(row[0]) for row in rows]
        finally:
            db.close()

    def duplicate(self, request):
        return next((r for r in reversed(self.records) if r["request"] == request), None) or next(
            iter(self._pending_store(request=request)), None)

    def begin(self, kind, request, repeat=False):
        old = self.duplicate(request)
        if old and repeat is not True:
            raise Duplicate(f"Matching {kind} request already recorded ({old['state']}, id {old.get('id') or 'unknown'}). "
                            "Nothing was resent. Check the earlier result first. Set repeat=true only for a deliberate repeat.")
        if old in self.records:
            self.records.remove(old)
        if len(self.records) >= 128:
            done = next((r for r in self.records if r["state"] in ("completed", "confirmed", "failed")), None)
            if done is None:
                done = self.records[0]
                self._pending_store(save_record=done)
            self.records.remove(done)
        record = {"kind": kind, "request": request, "state": "requested", "at": int(time.time())}
        self.records.append(record)
        self.phase("processing")
        if old:
            self._pending_store(remove=request)
        return record

    def result(self, record, state, result_id=None, status=None):
        if status is not None:
            record["status"] = int(status)
        if resource_id(result_id):
            record["id"] = resource_id(result_id)
        record["state"] = state
        if record not in self.records:
            if state in ("requested", "uncertain", "accepted"):
                self._pending_store(save_record=record)
            else:
                self._pending_store(remove=record["request"])
        elif state == "rejected":
            self.records.remove(record)
        if state in ("completed", "confirmed", "accepted"):
            self.signal(record["kind"])
        else:
            self.phase("processing")

    def pending(self):
        active = {r["request"] for r in self.records}
        return ([r for r in self.records if r["state"] in ("requested", "accepted", "uncertain")] +
                [r for r in self._pending_store() if r["request"] not in active])

    def summary(self):
        pending = self.pending()
        recent = [r for r in self.records if r not in pending][-5:]
        parts = []
        for r in pending[:12] + recent:
            line = f"{r['kind']} {r['state']}"
            if r.get("id"):
                line += " id " + r["id"]
                if r["kind"] == "sandbox" and r["state"] == "accepted":
                    line += f" (check run_code(job='{r['id']}'))"
            parts.append(line)
        if len(pending) > 12:
            parts.append(f"{len(pending) - 12} further pending requests")
        return ". ".join(parts)


def stream_reply(response, stall, output, warn_after, warn, lifetime=None):
    """Read llama.cpp SSE deltas, including function calls. Comments and empty deltas are not progress."""
    if "text/event-stream" not in response.headers.get("content-type", ""):
        return json.loads(response.read())
    text, thought, calls, usage, timings, finish, model = [], [], {}, {}, {}, None, None
    started = last = time.monotonic()
    warned = False
    for line in response:
        now = time.monotonic()
        if lifetime and now - started > lifetime:
            raise TimeoutError("model request deadline reached")
        if now - last > stall:
            raise TimeoutError("no output progress on this model request")
        if not warned and now - started >= warn_after:
            warn()
            warned = True
        if not line.startswith(b"data:"):
            continue
        raw = line[5:].strip()
        if raw == b"[DONE]":
            break
        event = json.loads(raw)
        if event.get("error"):
            raise RuntimeError("the model stopped streaming before completion")
        usage = event.get("usage") or usage
        model = event.get("model") or model
        timings = event.get("timings") or timings
        for c in event.get("choices") or []:
            d = c.get("delta") or {}
            finish = c.get("finish_reason") or finish
            if d.get("content") or d.get("reasoning_content") or any(
                    (x.get("function") or {}).get("arguments") or (x.get("function") or {}).get("name") for x in (d.get("tool_calls") or [])):
                output()
                last = now
            if d.get("content"): text.append(d["content"])
            if d.get("reasoning_content"): thought.append(d["reasoning_content"])
            for x in d.get("tool_calls") or []:
                at = x.get("index")
                if at is None:   # some services leave the index out: a new id then starts a new call
                    at = max(calls, default=0)
                    if x.get("id") and calls.get(at, {}).get("id") not in (None, "", x["id"]):
                        at += 1
                item = calls.setdefault(at, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                if x.get("extra_content"): item["extra_content"] = x["extra_content"]   # Gemini's signature on its call
                if x.get("id"): item["id"] = x["id"]
                for field in ("name", "arguments"):
                    item["function"][field] += (x.get("function") or {}).get(field) or ""
    if not finish:
        raise ConnectionError("incomplete model reply. No partial calls were executed")
    message = {"role": "assistant", "content": "".join(text)}
    if thought: message["reasoning_content"] = "".join(thought)
    if calls: message["tool_calls"] = [calls[k] for k in sorted(calls)]
    return {"choices": [{"message": message, "finish_reason": finish}], "usage": usage, "timings": timings, **({"model": model} if model else {})}
