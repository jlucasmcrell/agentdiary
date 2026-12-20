"""Synthetic databases and mocked loopback sockets. No model or resident account required."""
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
from contextlib import closing
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backfill as B
from backfill import mind as M


def check(ok, text):
    if not ok:
        raise AssertionError(text)
    print("  ok  " + text)


B.configure()
vec = [1.0] + [0.0] * 1023
blob = struct.pack("<1024f", *vec)
answer = {"model": M.EMBED_MODEL, "data": [{"embedding": vec}]}
with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp)
    status = home / "status"
    status.mkdir()
    db = home / "mind" / "mind.db"
    phase = status / "wake-phase"
    report = status / "embedding-backfill.json"
    check(B.run(home) == "missing" and not db.exists(), "no blank mind or schema created")
    with closing(M.connect(db)) as c:
        def run(**options):
            return B.run(home, pause=0, **options)

        def stored():
            return M.embedding_health(c)["compatible"]

        def add(text):
            return c.execute("INSERT INTO memories(created_at,kind,content,embedding,embed_model) "
                             "VALUES (?, 'learned', ?, ?, ?)", (M.now(), text, blob, M.EMBED_MODEL)).lastrowid

        for i in range(24):
            add(f"private anchorword {i}")
        archived = add("archived")
        c.execute("UPDATE memories SET archived=1 WHERE id=?", (archived,))
        with patch.object(B, "available", side_effect=AssertionError("premature service request")):
            check(run() == "busy", "missing phase fails closed")
            for stage in ("checking", "processing", "closing", "unknown"):
                phase.write_text(stage)
                check(run() == "busy", f"no backfill while {stage}")
            phase.write_text("waiting")
            c.execute("INSERT INTO wakes(started_at) VALUES (?)", (M.now(),))
            check(run() == "busy", "an open mind takes priority over a stale waiting marker")
            c.execute("UPDATE wakes SET ended_at=started_at")
            with (status / "embedding-backfill.lock").open("a+b") as lock:
                check(B.acquire(lock) and run() == "running", "concurrent passes skip without queueing")

        with patch.object(B.http.client, "HTTPConnection") as http:
            response = http.return_value.getresponse.return_value.__enter__.return_value
            for code, reply in [(302, answer), (400, {}), (503, {}), (200, {"data": answer["data"]}),
                                (200, {**answer, "model": "unrelated"}), (200, {"model": M.EMBED_MODEL,
                                                                            "data": [{"embedding": [1.0]}]})]:
                http.reset_mock()
                response.status = code
                response.read.return_value = json.dumps(reply).encode()
                with patch.dict(os.environ, {"HTTP_PROXY": "http://example.invalid"}):
                    state = run()
                request = http.return_value.request.call_args
                check(state == "unavailable" and http.call_count == 1 and stored() == 0 and
                      http.call_args.args == ("127.0.0.1", 8081) and request.args[1] == "/v1/embeddings"
                      and b"private" not in request.args[2], "service failure or mismatch stops at a synthetic probe")
            response.status = 200
            response.read.return_value = json.dumps(answer).encode()
            http.reset_mock()
            with patch.object(M, "embed", side_effect=AssertionError("interactive request")):
                check(run(limit=1) == "bounded" and stored() == 1
                      and [call.kwargs["timeout"] for call in http.call_args_list] == [2, 30],
                      "a short probe precedes a longer CPU request outside the interactive circuit breaker")
            response.read.return_value = json.dumps({**answer, "data": [{"embedding": [0] * 1024}]}).encode()
            check(B.vector("invalid") is None, "a zero vector is rejected")
            response.read.return_value = json.dumps({**answer, "data": [{"embedding": [3] * 1024}]}).encode()
            check(M.unpack(B.vector("scaled")) == (1 / 32,) * 1024, "CPU responses are normalized for recall")
            response.read.return_value = json.dumps(answer).encode()
            queue = home / "queue"
            queue.write_text(json.dumps({"holder": "other", "queue": [{"holder": "me"}]}))
            with patch.dict(os.environ, {"MIND_TURN_FILE": str(queue)}):
                check(M.gate_busy() and run(limit=10) == "bounded" and stored() == 11,
                      "waiters can rebuild on the CPU while another resident holds the GPU")
            phase.write_text("closed")
            check(run() == "complete" and stored() == 24 and c.execute(
                "SELECT embed_version IS NULL FROM memories WHERE id=?", (archived,)).fetchone()[0],
                "a released wake resumes work, skips archived memories and completes the backlog")
            check("private" not in report.read_text() and json.loads(report.read_text())["rebuilt"] == 13,
                  "the status report contains counts only")
            check(M.recall(c, "unrelatedquery", touch=False), "rebuilt rows can match on vector evidence alone")
            http.reset_mock()
            check(run() == "complete" and not http.called, "no requests once current")
            c.execute("UPDATE memories SET embedding=zeroblob(4096) WHERE id=1")
            check(run() == "complete" and json.loads(report.read_text())["rebuilt"] == 1,
                  "same-size invalid vectors are recomputed")
            c.execute("UPDATE memories SET embed_version=NULL WHERE id IN (1,2)")
            codes = iter((200, 413, 200))

            def next_response():
                response.status = next(codes)
                return http.return_value.getresponse.return_value

            http.return_value.getresponse.side_effect = next_response
            check(run() == "deferred" and stored() == 23
                  and c.execute("SELECT embed_version FROM memories WHERE id=1").fetchone()[0] is None
                  and json.loads(report.read_text())["rejected"] == 1,
                  "a rejected document remains pending while a later document receives a vector")
            http.return_value.getresponse.side_effect = None
            check(run() == "complete" and stored() == 24, "a later pass retries the deferred document")
        with patch.object(B, "available", return_value=True):
            row = add("private to edit")

            def change(text, timeout):
                c.execute("UPDATE memories SET content='replacement' WHERE id=?", (row,))
                return blob

            with patch.object(B, "vector", side_effect=change):
                check(run() == "deferred" and stored() == 24, "concurrent edit cannot receive an obsolete vector")

            def new_wake(text, timeout):
                c.execute("INSERT INTO wakes(started_at) VALUES (?)", (M.now(),))
                return blob

            with patch.object(B, "vector", side_effect=new_wake):
                check(run() == "busy" and stored() == 24, "a new wake can write immediately during inference")
            c.execute("UPDATE wakes SET ended_at=started_at WHERE ended_at IS NULL")

            def admitted(text, timeout):
                phase.write_text("checking")
                return blob

            with patch.object(B, "vector", side_effect=admitted):
                check(run() == "busy" and stored() == 24, "admission interrupts a queued pass before any update")
            phase.write_text("waiting")

            def replace(text, timeout):
                c.execute("UPDATE memories SET embedding=?, embed_model=?, embed_version=?, embed_dim=? WHERE id=?",
                          (blob, M.EMBED_MODEL, M.EMBED_VERSION, M.EMBED_DIM, row))
                return struct.pack("<1024f", *reversed(vec))

            with patch.object(B, "vector", side_effect=replace):
                check(run() == "complete" and c.execute("SELECT embedding FROM memories WHERE id=?",
                                                        (row,)).fetchone()[0] == blob,
                      "a fresh concurrent vector wins even with unchanged text")
            add("private backlog")
            with patch.object(B, "vector", return_value=None) as embed:
                check(run() == "unavailable" and embed.call_count == 1, "service loss ends the pass without a retry loop")
            with patch.object(B.time, "monotonic", return_value=10) as clock:
                def at_deadline(text, timeout):
                    clock.return_value += timeout
                    return None

                with patch.object(B, "vector", side_effect=at_deadline):
                    check(run(seconds=1) == "bounded" and clock.return_value == 11,
                          "a request limited by the remaining pass budget does not flag a service outage")
            with patch.object(B, "vector", side_effect=AssertionError("deadline exceeded")):
                check(run(seconds=0) == "bounded", "elapsed-time budget stops new requests")
            c.execute("BEGIN IMMEDIATE")
            try:
                with patch.object(B, "vector", return_value=blob):
                    check(run() == "database deferred", "contended databases defer maintenance")
            finally:
                c.rollback()
        check(c.execute("SELECT count(*) FROM wakes").fetchone()[0] == 2 and
              c.execute("SELECT count(*) FROM memories").fetchone()[0] == 27 and
              c.execute("PRAGMA quick_check").fetchone()[0] == "ok",
              "no wake or memory was created by maintenance and database integrity passes")
