"""Offline retrieval smoke test on invented notes. No resident database is opened.

    python eval_recall.py           deterministic stand-in, no network
    python eval_recall.py --local   explicitly configured loopback model, fictional inputs only

A stand-in measures ranking and filtering, not an actual model's quality.
"""
import argparse
import json
from pathlib import Path
import statistics
import struct
import tempfile
import time
from unittest.mock import patch

import mind


# Each query names the current fact index. Confusingly similar distractors are intentional.
NOTES = [
    "My bicycle has a flat tire.",
    "Atlas code ZX-901 means north pier.",
    "The observatory opens on Sunday.",
    "The observatory opens on Friday.",
    "I promised to deliver the atlas tomorrow.",
    "The atlas delivery was cancelled.",
    "Rowan collects glass marbles.",
    "Rowena collects amber marbles.",
    "Atlas code ZX-910 means south pier.",
    "A bicycle route crossed the hills.",
    "The costume needed glass beads.",
    "Fridays are for boat racing.",
]
CASES = [
    ("synonym", "puncture", 0),
    ("identifier", "ZX-901", 1),
    ("correction", "observatory", 3),
    ("stale promise", "atlas delivery", 5),
    ("similar names", "Rowan", 6),
    ("absent", "snowmobile", None),
]
STALE = {2, 4}


def synthetic(text, query=False):
    # Deliberately weak semantic stand-in. One concrete synonym and bag-of-words
    # matches in the same vector space, independent of the expected answer ids.
    def words(s):
        return {w for w in mind._words(s.replace("puncture", "flat"))}
    vocab = sorted(set().union(*(words(s) for s in NOTES)) | {"snowmobile"})
    values = words(text)
    n = max(1, len(values & set(vocab))) ** 0.5
    return struct.pack(f"<{len(vocab)}f", *((w in values) / n for w in vocab)), mind.EMBED_MODEL


def measure(db):
    times, missed, stale, extra, hits = [], [], 0, 0, 0
    for label, query, expected in CASES:
        start = time.perf_counter()
        found = [m["id"] - 1 for m in mind.recall(db, query, k=5, touch=False)]
        times.append((time.perf_counter() - start) * 1000)
        if expected is not None:
            if expected in found:
                hits += 1
            else:
                missed.append(label)
        stale += sum(i in STALE for i in found)
        extra += sum(i != expected for i in found)
    return {"current_in_top_five": hits, "current_cases": sum(x[2] is not None for x in CASES),
            "missed": missed, "stale": stale, "false_positives": extra,
            "median_ms": round(statistics.median(times), 3), "max_ms": round(max(times), 3)}


def evaluate(local=False):
    if local and not mind.EMBED_URL:
        raise SystemExit("--local requires MIND_EMBED_URL and a running local service")
    with tempfile.TemporaryDirectory() as folder:
        db = mind.connect(Path(folder) / "fiction.db")
        try:
            with patch.object(mind, "EMBED_URL", ""):
                for text in NOTES:
                    mind.t_remember(db, {"content": text, "origin": "fiction"})
                for old, new in ((2, 3), (4, 5)):
                    mind.t_curate(db, {"action": "supersede", "section": "memory", "id": old + 1, "into": new + 1})
                baseline = measure(db)
            model = mind.embed if local else synthetic
            with patch.object(mind, "EMBED_URL", mind.EMBED_URL if local else "synthetic"), patch.object(mind, "embed", model):
                for r in db.execute("SELECT id, content FROM memories WHERE archived=0").fetchall():
                    blob, name = model(r["content"])
                    if not blob:
                        raise SystemExit("local model unavailable, no comparison")
                    db.execute("UPDATE memories SET embedding=?, embed_model=?, embed_version=?, embed_dim=? WHERE id=?",
                               (blob, name, mind.EMBED_VERSION, len(blob) // 4, r["id"]))
                hybrid = measure(db)
                if local and mind._embed_status != "ok":
                    raise SystemExit("local model unavailable, no comparison")
            return {"vectors": "local" if local else "synthetic", "queries": len(CASES), "fts": baseline, "hybrid": hybrid}
        finally:
            db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true")
    print(json.dumps(evaluate(parser.parse_args().local), indent=2))
