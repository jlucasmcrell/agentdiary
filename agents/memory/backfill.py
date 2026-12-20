"""One CPU-only pass on the calling Hermes resident's existing memory store.

Run from wake.ps1 under the resident account with python -I -B backfill.py.
All state lives outside the git workspace. Only the shared loopback service
can receive memory text. This helper never requests a model or a GPU lease.
"""
import http.client
import json
import math
import os
import sqlite3
import struct
import sys
import time
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mind  # noqa: E402


HOST, PORT, ROUTE = "127.0.0.1", 8081, "/v1/embeddings"


class DocumentRejected(Exception):
    """The loopback service rejected this input. Never log its response."""


def configure():
    # Match embedder.ps1 even when launched before that script runs.
    mind.EMBED_URL = f"http://{HOST}:{PORT}{ROUTE}"
    mind.EMBED_MODEL = "qwen3-embedding-0.6b"
    mind.EMBED_VERSION = "q8_0-last-v1"
    mind.EMBED_DIM = 1024


def vector(text, timeout=30):
    # A long document can take more than the interactive 2 s on the CPU.
    # Keep this budget and any failure local to one background request.
    body = json.dumps({"model": mind.EMBED_MODEL, "input": text[:8000]}).encode()
    try:
        with closing(http.client.HTTPConnection(HOST, PORT, timeout=timeout)) as conn:
            conn.request("POST", ROUTE, body, {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                if response.status in (400, 413, 422):
                    raise DocumentRejected
                if response.status != 200:
                    return None
                reply = json.loads(response.read(1024 * 1024))
        vec = reply["data"][0]["embedding"]
        if (reply["model"] != mind.EMBED_MODEL or not isinstance(vec, list)
                or len(vec) != mind.EMBED_DIM
                or not all(type(x) in (int, float) and math.isfinite(x) for x in vec)):
            return None
        norm = math.hypot(*vec)
        if norm and math.isfinite(norm):
            return struct.pack(f"<{mind.EMBED_DIM}f", *(x / norm for x in vec))
    except (OSError, http.client.HTTPException, TypeError, IndexError, KeyError, ValueError, OverflowError):
        return None


def available():
    # A synthetic request must explicitly identify the configured model before
    # we send private text. HTTPConnection has no proxy or redirect handling.
    try:
        return vector("memory service check", timeout=2) is not None
    except DocumentRejected:
        return False


def acquire(lock):
    """Nonblocking process lock. Closing the descriptor also handles crashes."""
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def idle(phase, db):
    try:
        return (phase.read_text(encoding="utf-8-sig").strip() in ("waiting", "closed")
                and not db.execute("SELECT 1 FROM wakes WHERE ended_at IS NULL LIMIT 1").fetchone())
    except OSError:
        return False


def repair(db, phase, progress, seconds=150, limit=512, pause=0.10):
    stop = time.monotonic() + seconds
    cursor = 0
    probed = False
    attempts = 0
    while attempts < limit and time.monotonic() < stop:
        if not idle(phase, db):
            return "busy"
        # Materialize a small page before doing any network I/O. A live cursor
        # could hold a read transaction across the resident's next wake.
        page = db.execute("SELECT id, content, embedding, embed_model, embed_version, embed_dim "
                          "FROM memories WHERE archived=0 AND id>? ORDER BY id LIMIT 16", (cursor,)).fetchall()
        if not page:
            return "deferred" if progress.get("rejected") else "complete"
        for row in page:
            cursor = row["id"]
            if mind.compatible(row, mind.EMBED_DIM):
                continue
            if attempts >= limit or time.monotonic() >= stop:
                return "bounded"
            if not idle(phase, db):
                return "busy"
            if not probed:
                # Detect unavailable or incompatible services without first
                # sending resident text. No polling, fallback server or retry.
                if not available():
                    return "unavailable"
                probed = True
                if not idle(phase, db) or time.monotonic() >= stop:
                    return "deferred"
            attempts += 1
            try:
                blob = vector(row["content"], timeout=min(30, max(0.1, stop - time.monotonic())))
            except DocumentRejected:
                # An oversized or otherwise invalid document must not prevent
                # indexing later memories. Preserve the original for a future pass.
                progress["rejected"] = progress.get("rejected", 0) + 1
                time.sleep(pause)
                continue
            if blob is None:
                return "bounded" if time.monotonic() >= stop else "unavailable"
            if not idle(phase, db):
                return "busy"
            if time.monotonic() >= stop:
                return "bounded"
            # One autocommit statement. A concurrent edit, archive, fresh vector
            # or new wake takes priority even if it arrived during inference.
            progress["rebuilt"] += db.execute(
                "UPDATE memories SET embedding=?, embed_model=?, embed_version=?, embed_dim=? "
                "WHERE id=? AND archived=0 AND content=? AND embedding IS ? AND embed_model IS ? "
                "AND embed_version IS ? AND embed_dim IS ? "
                "AND NOT EXISTS (SELECT 1 FROM wakes WHERE ended_at IS NULL)",
                (blob, mind.EMBED_MODEL, mind.EMBED_VERSION, mind.EMBED_DIM, row["id"], row["content"],
                 row["embedding"], row["embed_model"], row["embed_version"], row["embed_dim"])).rowcount
            # Keep one request in flight at most. Give interactive work priority.
            time.sleep(pause)
    return "bounded"


def run(home, **options):
    status = home / "status"
    path = home / "mind" / "mind.db"
    if not path.is_file() or not status.is_dir():
        return "missing"
    with (status / "embedding-backfill.lock").open("a+b") as guard:
        if not acquire(guard):
            return "running"
        report = {"started": int(time.time()), "rebuilt": 0}
        try:
            # Never create, migrate or open a wake on a resident's behalf.
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True,
                                         timeout=0, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                report["status"] = repair(db, status / "wake-phase", report, **options)
                health = mind.embedding_health(db)
                report.update(active=health["active"], compatible=health["compatible"])
                if report["status"] == "complete" and health["compatible"] != health["active"]:
                    report["status"] = "deferred"
        except sqlite3.Error:
            report["status"] = "database deferred"
        report["finished"] = int(time.time())
        tmp = status / "embedding-backfill.tmp"
        tmp.write_text(json.dumps(report), encoding="ascii")
        os.replace(tmp, status / "embedding-backfill.json")
        return report["status"]


if __name__ == "__main__":
    os.umask(0o077)
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetPriorityClass(ctypes.c_void_p(kernel.GetCurrentProcess()), 0x40)  # IDLE_PRIORITY_CLASS
    configure()
    try:
        run(Path.home())
    except (OSError, ValueError):
        sys.exit(1)  # no private paths, inputs or service responses in logs
