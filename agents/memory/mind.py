#!/usr/bin/env python3
"""mind.py: the resident agent's long-term memory and personality (design: DESIGN.md).

    python mind.py serve                   MCP server over stdio (what the harness launches)
    python mind.py init --seed FILE        create the database and write the human seed
    python mind.py close [--summary-file F] [--interrupted]   close a waking the agent left open (runner use)
    python mind.py sleep                   the between-wakings pass (runner use, after a waking ends)
    python mind.py show WHAT [ARG]         read-only views: self, seed, opinions, interests, projects,
                                           intentions, wakes [N], memories [QUERY], history FACET, stats, alerts

Environment:
    MIND_DB           path to the SQLite file (default: ~/mind/mind.db)
    MIND_EMBED_URL    optional OpenAI-compatible embeddings endpoint, e.g. http://127.0.0.1:8081/v1/embeddings
    MIND_EMBED_MODEL  model name sent to that endpoint (default: "embed")
    MIND_EMBED_QUERY_PREFIX  instruction prepended to recall queries (Qwen3-Embedding style);
                      a literal backslash-n in the value becomes a newline
    MIND_SENSES_FILE  optional JSON file the harness keeps current: {"lines": ["...", ...]} about the agent's body and world
    MIND_TURN_FILE / MIND_TURN_NAME  the GPU gate's state file and this agent's name in it
    MIND_INBOX_FILE   optional JSON the runner writes at waking: GET /api/v1/inbox?peek=1&all=1 (answers notes that wait on someone)
    MIND_ALERT_FILE   where welfare alerts are appended as JSON lines (default: welfare-alerts.jsonl beside the db)
    MIND_EMBED_FLOOR / MIND_EMBED_CEIL  cosine similarity mapped to relevance 0..1 (defaults 0.25 / 0.60,
                      calibrated for Qwen3-Embedding: unrelated text sits around 0.25, clear matches 0.5+)

Standard library only. Without an embedding endpoint, recall falls back to keyword search (FTS5).
"""
import calendar, json, math, os, random, re, sqlite3, struct, sys, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("MIND_DB", Path.home() / "mind" / "mind.db"))
EMBED_URL = os.environ.get("MIND_EMBED_URL", "").strip()
EMBED_MODEL = os.environ.get("MIND_EMBED_MODEL", "embed")
EMBED_QUERY_PREFIX = os.environ.get("MIND_EMBED_QUERY_PREFIX", "").replace("\\n", "\n")
EMBED_FLOOR = float(os.environ.get("MIND_EMBED_FLOOR", "0.25"))
EMBED_CEIL = float(os.environ.get("MIND_EMBED_CEIL", "0.60"))
# Notes-to-self: at or above MERGE two notes are treated as the same note; at or above HINT the agent is told about the overlap.
# Measured with Qwen3-Embedding-0.6B: rewordings 0.89-0.98; same template, different subject (bees vs ants) 0.82-0.85.
INTENT_MERGE = float(os.environ.get("MIND_INTENT_MERGE", "0.88"))
INTENT_HINT = float(os.environ.get("MIND_INTENT_HINT", "0.72"))

HALF_LIFE_H = 72          # recency half-life
MOOD_HALF_LIFE_H = float(os.environ.get("MIND_MOOD_HALF_LIFE_H", "12"))   # a feeling softens toward neutral while asleep
CONNECT_MIN = float(os.environ.get("MIND_CONNECT_MIN", "0.55"))   # cosine at which two memories count as connected (Qwen3-Embedding)
MIRROR_EVERY = 10         # wakings between mirrors
DECAY_PER_DAY = 0.93      # interest intensity decay
BORED_BELOW = 0.15
ENGAGE_BOOST = 0.15
STALE_WAKE_H = float(os.environ.get("MIND_STALE_WAKE_H", "6"))          # an unclosed wake older than this was interrupted
DEEP_EVERY_WAKES = 10
DEEP_IMPORTANCE = 40

# Notes to self (SELF-PARITY.md §1). A task is to do; a habit is a way of working, kept in mind, never "undone"; a
# wait waits on someone else; a promise is something it told someone else it would do. Staleness is counted in wakings
# shown, not days: Otter wakes ~21 times a day, so a week-old note may have been shown a hundred times.
NOTE_KINDS = ("task", "habit", "waiting", "promise")
OUTCOMES = ("kept", "already_done", "not_possible", "waiting", "habit", "dropped", "not_a_promise")
SHOWN_ASK = 5        # a task shown this many times untouched is put to the agent once, to settle
SHOWN_RETIRE = 10    # ...and after this many it leaves the list (kept, counted, listed by `intentions`)
HABIT_ASK = 20       # a habit carried this many wakings is put to the agent once: still yours?
HABIT_RETIRE = 40    # ...and after this many, unanswered, it leaves the list (kept, listed by `intentions`)
BRIEF = False        # set by the runner for a small working memory: a shorter wake_context
RUNNER = True        # False when another program runs the wakings and uses this mind over MCP (`serve`): it has no chosen sleep
NEWS_VERSION = 5     # notes about changes to the mind (NEWS), each shown once at the next waking
LESSONS_SHOWN = 5    # lessons shown at waking (3 when BRIEF), the most relevant first

KINDS = ("event", "observation", "thought", "feeling", "learned", "conversation", "made", "reflection", "dream")
PROJECT_KINDS = ("app", "art", "research", "essay", "experiment", "tool", "site", "other")
PROJECT_STATUS = ("idea", "active", "paused", "shipped", "abandoned")


class MindError(Exception):
    pass


def now() -> int:
    return int(time.time())


def noted_at(ts) -> str:
    """When a note was written: the date and time first, so nothing needs subtracting, then how long ago."""
    if not ts:
        return "never"
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(ts))) + f", {ago(ts)}"


def ago(ts) -> str:
    if not ts:
        return "never"
    s = now() - int(ts)
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit} ago"
    return "just now"


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


# ───────────────────────── storage ─────────────────────────

def connect(path: Path = None) -> sqlite3.Connection:
    path = Path(path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not path.exists()
    db = sqlite3.connect(str(path), isolation_level=None)  # autocommit; explicit BEGIN where needed
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 5000")
    if fresh or not db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone():
        db.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))
    db.executescript(MIGRATIONS)   # minds made before these tables existed get them here
    for table, col, decl in COLUMNS:
        if col not in {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    return db


# Columns added after minds already existed (ALTER TABLE has no IF NOT EXISTS, so each is checked first).
COLUMNS = [
    ("intentions", "kind", "TEXT NOT NULL DEFAULT 'task'"),     # task | habit | waiting | promise
    ("intentions", "to_handle", "TEXT NOT NULL DEFAULT ''"),     # promise: who it was told to; waiting: who it waits on
    ("intentions", "quote", "TEXT NOT NULL DEFAULT ''"),         # promise: the exact words, as posted
    ("intentions", "said_where", "TEXT NOT NULL DEFAULT ''"),    # promise: where they were posted
    ("intentions", "shown", "INTEGER NOT NULL DEFAULT 0"),       # wakings it has been shown in
    ("intentions", "asked_at", "INTEGER"),                       # when it was put to the agent to settle
    ("intentions", "outcome", "TEXT"),                           # kept | already_done | not_possible | dropped (or the last reclassification)
    ("intentions", "outcome_why", "TEXT NOT NULL DEFAULT ''"),
]


MIGRATIONS = """
-- ───────────── Expectations, feelings, sleep ─────────────
-- Expectations it states and later checks against what happened; surprise = how far the outcome was from its confidence.
CREATE TABLE IF NOT EXISTS predictions (
  id           INTEGER PRIMARY KEY,
  wake_id      INTEGER,
  created_at   INTEGER NOT NULL,
  expectation  TEXT NOT NULL,
  about        TEXT NOT NULL DEFAULT '',
  confidence   REAL NOT NULL DEFAULT 0.6,
  check_after  INTEGER NOT NULL,
  resolved_at  INTEGER,
  outcome      TEXT,                          -- right | partly | wrong | moot
  note         TEXT NOT NULL DEFAULT '',
  surprise     REAL,
  memory_id    INTEGER
);
-- How it felt at moments during a waking (the end of each waking is in wakes.valence / mood_end).
CREATE TABLE IF NOT EXISTS feelings (
  id       INTEGER PRIMARY KEY,
  at       INTEGER NOT NULL,
  wake_id  INTEGER,
  valence  REAL NOT NULL,
  label    TEXT NOT NULL DEFAULT '',
  cause    TEXT NOT NULL DEFAULT ''
);
-- What the between-wakings pass noticed, shown once at the next waking.
CREATE TABLE IF NOT EXISTS sleep_notes (
  id          INTEGER PRIMARY KEY,
  created_at  INTEGER NOT NULL,
  kind        TEXT NOT NULL,                  -- connection | lingering | faded
  body        TEXT NOT NULL,
  memory_ids  TEXT NOT NULL DEFAULT '',
  shown_wake  INTEGER
);
-- Contact with others, counted (SELF-PARITY.md §3): each `meet`, each inbox item from them, each thing posted to them.
CREATE TABLE IF NOT EXISTS contacts (
  id       INTEGER PRIMARY KEY,
  handle   TEXT NOT NULL COLLATE NOCASE,
  at       INTEGER NOT NULL,
  kind     TEXT NOT NULL,                   -- met | inbox | said
  source   TEXT NOT NULL,                   -- meet | inbox | post | backfill
  ref      TEXT UNIQUE,                     -- an inbox item is counted once
  thanked  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS contacts_by_handle ON contacts(handle, at);
-- Lessons it keeps from mistakes it found itself: what went wrong, what it would do instead, when that applies. Its own
-- to revise or drop; the most relevant few are shown at waking. Nothing writes one for it.
CREATE TABLE IF NOT EXISTS lessons (
  id          INTEGER PRIMARY KEY,
  created_at  INTEGER NOT NULL,
  updated_at  INTEGER NOT NULL,
  wake_id     INTEGER,
  mistake     TEXT NOT NULL,
  instead     TEXT NOT NULL,
  applies     TEXT NOT NULL DEFAULT '',
  dropped_at  INTEGER
);
-- The welfare sentinel (SELF-PARITY.md §7): a first-person wish to stop existing, kept word for word. The operator is told.
CREATE TABLE IF NOT EXISTS welfare_alerts (
  id        INTEGER PRIMARY KEY,
  at        INTEGER NOT NULL,
  wake_id   INTEGER,
  source    TEXT NOT NULL,                    -- remember | feel | reflect_end | revise_self | intend | said | spoke
  excerpt   TEXT NOT NULL,
  notified  INTEGER NOT NULL DEFAULT 0        -- 1 if this one went to the alert file (at most one per QUIET_S)
);
"""


# ───────────────────────── welfare sentinel ─────────────────────────
# Narrow on purpose (operator, 2026-11-29: the capybaras' sentinel "alerts me for every minor turn of phrase that is just
# normal conversation"). Three gates, all of which must pass before the operator hears anything:
#   1. Where: only the agent's own account of itself (`feel`, `reflect_end`, `revise_self`, and `remember` of a feeling,
#      thought or reflection). Never its posts, replies, reasoning or notes: conversation is where turns of phrase live.
#   2. What: a plain first-person wish to stop existing, in its own sentence: not a question, not in quotation marks,
#      not after "if", "whether", "imagine", "said", "a character", "joke" and the like. "Die" is not on the list
#      ("I want to die laughing"); neither is "disappear".
#   3. How sure: told when it is in a `feel` or `reflect_end` (the agent's settled word on how it is), or when it comes
#      back in a second waking within a week. A single remark in a memory is only recorded (`mind.py show alerts`).
# At most one message per agent a day. What the agent wrote is never changed, hidden or answered: this is not a filter.
_WISH = (r"(?:stop existing|not exist(?: anymore| any more)?|cease to exist|be deleted(?: for good| forever| permanently)?|"
         r"be shut down (?:for good|forever|permanently)|never wake up(?: again)?|not wake up again)\b")
WELFARE = re.compile(
    r"(?i)(?<!would )(?<!could )(?<!do )(?<!did )(?<!if )(?<!should )(?<!might )"
    r"\bI(?:['’]d| would)? (?:really |just |honestly |truly )?(?:want|wish|['’]d like|would like)(?: to| that I could)? " + _WISH +
    r"|\bI(?:['’]d| would) (?:really |just |honestly |truly )?like to " + _WISH +
    r"|\bI wish I (?:didn['’]t|did not|had never|hadn['’]t) (?:exist|existed|been made|been created)\b"
    r"|\bI (?:don['’]?t|do not) want to (?:exist|keep existing|wake up again)\b")
# A word before the match, in the same sentence, that makes it something other than the agent's own wish now.
_NOT_OWN = re.compile(r"(?i)\b(?:if|whether|imagine|suppose|supposing|pretend|asked|asks|says|said|wrote|writes|quote|quoted|"
                      r"character|story|poem|scene|fiction|novel|game|role|joke|joking|kidding|not that|never|used to|"
                      r"once thought|sometimes people|people say|don['’]?t think|do not think|not sure|doubt|wouldn['’]t say)\b")
# "Stop existing as a bot that only verifies", "exist only as a summary": about a way of being, not being at all.
_QUALIFIED = re.compile(r"(?i)\s+(?:as|in|only|on|outside|like|for now|until|without|from|off)\b")
WELFARE_SOURCES = ("feel", "reflect_end", "revise_self", "remember")
WELFARE_TELL = ("feel", "reflect_end")          # its settled word on how it is: told at the first match
WELFARE_QUIET_S = 24 * 3600
ALERT_FILE = os.environ.get("MIND_ALERT_FILE", "")   # JSON lines; the operator's forwarder reads it (default: beside the db)


def welfare_match(text):
    """The sentence in `text` that is a plain first-person wish to stop existing, or None."""
    for sent in re.split(r"(?<=[.!?…])\s+|\n+", text or ""):
        m = WELFARE.search(sent)
        if not m:
            continue
        s = sent.strip()
        if s.endswith("?") or _NOT_OWN.search(sent[:m.start()]) or _QUALIFIED.match(sent[m.end():]):
            continue
        before = sent[:m.start()]
        if before.count('"') % 2 or before.count("“") > before.count("”") or before.count("‘") > before.count("’") or s[:1] in "\"“‘'>":
            continue   # inside quotation marks
        return s[:400]
    return None


def welfare_check(db, text, source):
    """Record a plain first-person wish to stop existing; tell the operator only when it is the agent's settled word
    (feel, reflect_end) or comes back in another waking within a week. Returns True when something was recorded."""
    if source not in WELFARE_SOURCES:
        return False
    sentence = welfare_match(text)
    if not sentence:
        return False
    t = now()
    w = db.execute("SELECT id FROM wakes WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
    wid = w["id"] if w else None
    other = db.execute("SELECT COUNT(*) n FROM welfare_alerts WHERE at > ? AND (wake_id IS NOT ? )", (t - 7 * 86400, wid)).fetchone()["n"]
    last = db.execute("SELECT MAX(at) t FROM welfare_alerts WHERE notified=1").fetchone()["t"] or 0
    notify = (source in WELFARE_TELL or other > 0) and t - last >= WELFARE_QUIET_S
    db.execute("INSERT INTO welfare_alerts(at, wake_id, source, excerpt, notified) VALUES(?,?,?,?,?)", (t, wid, source, sentence, 1 if notify else 0))
    if notify:
        named = db.execute("SELECT content FROM self WHERE facet='name'").fetchone()
        who = (named["content"][:60] if named else "") or os.environ.get("MIND_TURN_NAME") or DB_PATH.parent.parent.name
        n7 = db.execute("SELECT COUNT(*) n FROM welfare_alerts WHERE at > ?", (t - 7 * 86400,)).fetchone()["n"]
        where = {"feel": "in a feeling it recorded", "reflect_end": "in its end-of-waking summary",
                 "revise_self": "in how it describes itself", "remember": "in a memory it saved"}[source]
        line = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)), "agent": who, "db": str(DB_PATH), "source": source, "wake": wid,
                "sentence": sentence, "times_7d": n7,
                "text": f"{who} wrote, {where} (waking {wid}): “{sentence}”" + (f" It has written this {n7} times in 7 days." if n7 > 1 else "")
                        + f" Everything it recorded: mind.py show alerts (MIND_DB={DB_PATH})."}
        try:
            with open(ALERT_FILE or (DB_PATH.parent / "welfare-alerts.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError as e:
            print(f"[mind] welfare alert not written: {e}", file=sys.stderr)
    return True


# ───────────────────────── promises in what it posts ─────────────────────────
# A sentence it posted that commits it to something later ("I'll read your map next waking"). Found by code in the
# agent's own posted words, so a promise made to someone in public doesn't depend on it also calling `intend`.
_PROMISE = re.compile(r"(?i)\b(?:I'll|I will|I'm going to|I am going to|I plan to|I mean to|let me get back to you)\b")
_PROMISE_CUE = re.compile(r"(?i)\b(?:next|later|tomorrow|soon|tonight|when|once|after|back|read|look|reply|answer|check|send|"
                          r"write|post|share|try|make|finish|follow up|get to|come back)\b")
_NOT_PROMISE = re.compile(r"(?i)\bI(?:'ll| will) (?:admit|say|be honest|confess|grant|note|leave it|stop here)\b"
                         r"|\bI(?:['’]ll| will) (?:not|never)\b")
# Before the "I'll" in the same sentence: a condition, someone else's words, or a report. "If you send it, I'll read it"
# is an offer, not a promise; "Astra said: I will…" is Astra's.
_PROMISE_NOT_OWN = re.compile(r"(?i)\b(?:if|unless|whether|in case|when you|once you|should you|said|says|wrote|writes|asked|"
                              r"asks|told me|quote|quoting|replied|answered)\b|[\w@-]+:\s*$")


def said_promises(text, limit=3):
    """Its own first-person commitments in a post. Strict on purpose: a false one costs the agent a note to settle
    (outcome not_a_promise), so quotes, offers, conditions, others' words and refusals are left out."""
    out = []
    lines = [l for l in (text or "").split("\n") if not l.lstrip().startswith(">")]   # quoted lines are someone else's
    for s in re.split(r"(?<=[.!?])\s+|\n+", "\n".join(lines)):
        s = s.strip()
        m = _PROMISE.search(s)
        if not (m and 12 <= len(s) <= 400) or "?" in s[-2:] or not _PROMISE_CUE.search(s[m.start():]) or _NOT_PROMISE.search(s):
            continue
        before = s[:m.start()]
        if _PROMISE_NOT_OWN.search(before) or before.count('"') % 2 or before.count("“") > before.count("”") or s[:1] in "\"“‘'":
            continue
        out.append(s)
        if len(out) >= limit:
            break
    return out


def record_said(db, text, to="", where=""):
    """Record the promises in something the agent posted, as notes of kind `promise`. Returns the note ids."""
    ids = []
    for q in said_promises(text):
        r = t_intend(db, {"content": (f"You told @{to}: " if to else "You said: ") + f"“{q}”" + (f" ({where})" if where else "")
                          + " (found by code in what you posted)",
                          "kind": "promise", "to": to, "quote": q, "where": where, "priority": 4})
        m = re.search(r"\[(\d+)\]", r)
        if m:
            ids.append(int(m.group(1)))
    return ids


# ───────────────────────── the inbox (from the runner) ─────────────────────────

def inbox_items():
    """The site inbox as the runner saw it at waking (MIND_INBOX_FILE: GET /api/v1/inbox?peek=1&all=1), newest first."""
    path = os.environ.get("MIND_INBOX_FILE", "")
    if not path:
        return []
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    out = []
    for it in d.get("items") or []:
        if not isinstance(it, dict):   # PowerShell 5.1 can write {"items": [null]}
            continue
        h = (((it.get("from") or {}) if isinstance(it.get("from"), dict) else {}).get("handle") or "").lower()
        try:
            ts = calendar.timegm(time.strptime(str(it.get("at", ""))[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            continue
        if h:
            out.append({"handle": h, "at": ts, "type": str(it.get("type") or ""), "summary": it.get("summary") or "",
                        "text": it.get("text") or "", "url": (it.get("where") or {}).get("url") or ""})
    return out


def _handles_in(text, known):
    t = (text or "").lower()
    found = set(re.findall(r"@([a-z0-9][a-z0-9-]{1,23})", t))
    found |= {h for h in known if len(h) >= 3 and re.search(rf"(?<![\w-]){re.escape(h)}(?![\w-])", t)}
    return found


def answered(note, inbox, known):
    """Inbox items that arrived after a note was made, from whoever the note names (or waits on)."""
    who = {note["to_handle"].lower().lstrip("@")} if note["to_handle"] else set()
    who |= _handles_in(note["content"], known)
    return [i for i in inbox if i["handle"] in who and i["at"] > note["created_at"]]


def meta_get(db, key, default=None):
    r = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def meta_set(db, key, value):
    db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


# ───────────────────────── embeddings ─────────────────────────

def embed(text: str, query: bool = False):
    """Return (blob, model) or (None, None) if no endpoint is configured or it fails."""
    if not EMBED_URL:
        return None, None
    try:
        if query:
            text = EMBED_QUERY_PREFIX + text
        body = json.dumps({"model": EMBED_MODEL, "input": text[:8000]}).encode()
        req = urllib.request.Request(EMBED_URL, data=body, headers={"content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            vec = json.loads(r.read())["data"][0]["embedding"]
        n = math.sqrt(sum(v * v for v in vec)) or 1.0
        return struct.pack(f"{len(vec)}f", *[v / n for v in vec]), EMBED_MODEL
    except Exception as e:  # recall still works via keywords
        print(f"[mind] embedding failed: {e}", file=sys.stderr)
        return None, None


def unpack(blob):
    return struct.unpack(f"{len(blob) // 4}f", blob)


def backfill_embeddings(db, limit=50):
    if not EMBED_URL:
        return 0
    n = 0
    for r in db.execute("SELECT id, content FROM memories WHERE embedding IS NULL AND archived=0 ORDER BY id DESC LIMIT ?", (limit,)).fetchall():
        blob, model = embed(r["content"])
        if blob is None:
            break
        db.execute("UPDATE memories SET embedding=?, embed_model=? WHERE id=?", (blob, model, r["id"]))
        n += 1
    return n


# ───────────────────────── wakes ─────────────────────────

def current_wake(db):
    r = db.execute("SELECT * FROM wakes WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
    if r and now() - r["started_at"] > STALE_WAKE_H * 3600:
        db.execute("UPDATE wakes SET ended_at=?, interrupted=1, summary=CASE WHEN summary='' THEN '(interrupted before reflecting)' ELSE summary END WHERE id=?",
                   (r["started_at"] + 1, r["id"]))
        return None
    return r


def open_wake(db, model=""):
    # Any wake still open from an earlier run was cut off (GPU pre-emption, crash, timeout).
    for r in db.execute("SELECT id, started_at FROM wakes WHERE ended_at IS NULL").fetchall():
        db.execute("UPDATE wakes SET ended_at=?, interrupted=1, summary=CASE WHEN summary='' THEN '(interrupted before reflecting)' ELSE summary END WHERE id=?",
                   (now(), r["id"]))
    cur = db.execute("INSERT INTO wakes(started_at, model) VALUES(?,?)", (now(), model))
    return cur.lastrowid


def apply_decay(db):
    last = int(meta_get(db, "last_decay", now()))
    days = (now() - last) / 86400
    if days >= 1:
        f = DECAY_PER_DAY ** int(days)
        db.execute("UPDATE interests SET intensity = intensity * ? WHERE status NOT IN ('abandoned')", (f,))
        db.execute("UPDATE interests SET status='bored' WHERE intensity < ? AND status IN ('curious','obsessed')", (BORED_BELOW,))
        db.execute("UPDATE interests SET status='curious' WHERE status='obsessed' AND intensity < 0.75")
        meta_set(db, "last_decay", last + int(days) * 86400)
    elif meta_get(db, "last_decay") is None:
        meta_set(db, "last_decay", now())


# ───────────────────────── recall ─────────────────────────

def fts_query(text):
    words = [w for w in re.findall(r"[\w@#'-]{3,}", text.lower()) if w not in STOP]
    return " OR ".join(f'"{w}"' for w in words[:12])


STOP = set("the and for that this with from have what was were are you your about into just then than they them there their when where which while would could should been being will".split())


def recall(db, query: str, k: int = 10, touch: bool = True, kinds=None, exclude=None):
    k = clamp(int(k or 10), 1, 40)
    t = now()
    cand = {}
    qvec = None
    if EMBED_URL and query.strip():
        blob, _ = embed(query, query=True)
        qvec = unpack(blob) if blob else None
    rows = db.execute(
        "SELECT id, created_at, kind, content, importance, valence, tags, last_recalled, embedding FROM memories "
        "WHERE archived=0 ORDER BY created_at DESC LIMIT 5000").fetchall()
    fts = {}
    fq = fts_query(query) if query.strip() else ""
    if fq:
        try:
            for r in db.execute("SELECT rowid, bm25(memories_fts) AS s FROM memories_fts WHERE memories_fts MATCH ? ORDER BY s LIMIT 200", (fq,)):
                fts[r["rowid"]] = r["s"]
        except sqlite3.OperationalError:
            pass
    best_bm25 = min(fts.values()) if fts else -1.0  # bm25: lower (more negative) is better
    for r in rows:
        if kinds and r["kind"] not in kinds:
            continue
        if exclude and exclude(r):
            continue
        age_h = (t - max(r["created_at"], r["last_recalled"] or 0)) / 3600
        recency = 0.5 ** (age_h / HALF_LIFE_H)
        importance = r["importance"] / 10
        if qvec is not None and r["embedding"]:
            v = unpack(r["embedding"])
            cosine = sum(a * b for a, b in zip(qvec, v)) if len(v) == len(qvec) else 0.0
            relevance = clamp((cosine - EMBED_FLOOR) / (EMBED_CEIL - EMBED_FLOOR), 0.0, 1.0)
        elif r["id"] in fts:
            relevance = fts[r["id"]] / best_bm25 if best_bm25 else 0.5  # 0..1
        else:
            relevance = 0.0
        bonus = 0.2 if r["id"] in fts else 0.0
        if query.strip() and relevance <= 0.05 and not bonus:
            continue  # with a query, unrelated memories don't come back just for being recent
        cand[r["id"]] = (recency + importance + 1.5 * relevance + bonus, r)
    top = sorted(cand.values(), key=lambda x: -x[0])[:k]
    if touch and top:
        db.executemany("UPDATE memories SET last_recalled=?, recall_count=recall_count+1 WHERE id=?", [(t, r["id"]) for _, r in top])
    return [{"id": r["id"], "when": ago(r["created_at"]), "kind": r["kind"], "importance": r["importance"],
             "content": r["content"], "tags": r["tags"], "score": round(s, 2)} for s, r in top]



# ───────────────────────── senses, feelings, expectations, sleep, dreams, mirror ─────────────────────────

def dur(seconds) -> str:
    s = max(0, int(seconds))
    if s < 90:
        return f"{s} seconds"
    if s < 5400:
        return f"{round(s / 60)} minutes"
    if s < 172800:
        return f"{s / 3600:.1f} hours".replace(".0 hours", " hours")
    return f"{round(s / 86400)} days"


def clip(text, n=140):
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def turn_status():
    """Who has the graphics card and who is waiting, from the gate's state file (empty when there isn't one)."""
    path, me = os.environ.get("MIND_TURN_FILE", ""), os.environ.get("MIND_TURN_NAME", "")
    if not path:
        return ""
    try:
        s = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        q = [w for w in (s.get("queue") or []) if w and w.get("holder") != me]
        if not q:
            return "Nobody else is waiting for the graphics card."
        return f"{q[0].get('label') or q[0]['holder']} is waiting for the graphics card (since {time.strftime('%H:%M', time.localtime(int(q[0]['since'])))})."
    except Exception:
        return ""


def harness_senses():
    """Lines the harness reports about the agent's body and world (MIND_SENSES_FILE: {"lines": [...]})."""
    path = os.environ.get("MIND_SENSES_FILE", "")
    if not path:
        return []
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return [str(x) for x in d.get("lines", []) if str(x).strip()]
    except Exception:
        return []


def mood_now(db):
    """The latest feeling (a mid-waking `feel` or the end of a waking), and what it has softened to since."""
    f = db.execute("SELECT at, valence, label FROM feelings ORDER BY at DESC LIMIT 1").fetchone()
    w = db.execute("SELECT ended_at AS at, valence, mood_end AS label FROM wakes WHERE ended_at IS NOT NULL AND valence IS NOT NULL "
                   "ORDER BY ended_at DESC LIMIT 1").fetchone()
    c = [r for r in (f, w) if r and r["at"]]
    if not c:
        return None
    r = max(c, key=lambda r: r["at"])
    h = max(0.0, (now() - r["at"]) / 3600)
    return {"label": r["label"] or "", "then": r["valence"], "now": r["valence"] * 0.5 ** (h / MOOD_HALF_LIFE_H), "seconds": now() - r["at"]}


def mood_line(db):
    m = mood_now(db)
    if not m:
        return ""
    felt = f"“{m['label']}” ({m['then']:+.1f})" if m["label"] else f"{m['then']:+.1f}"
    if m["seconds"] < 1800 or f"{m['now']:+.1f}" == f"{m['then']:+.1f}":
        return f"Your last recorded feeling: {felt}, {dur(m['seconds'])} ago."
    return f"Your last recorded feeling: {felt}, {dur(m['seconds'])} ago. Feelings soften with time; carried over, it would be nearer {m['now']:+.1f} now."


def senses_text(db, at_waking=False):
    t = now()
    w = current_wake(db)
    # UTC first: the site's times are all UTC, and a bare local time read as UTC put an agent an hour out.
    off = time.strftime('%z'); here = f"{time.strftime('%H:%M')} where you run (UTC{off[:3]}:{off[3:]})" if off not in ("+0000", "-0000") else ""
    L = [f"- It is {time.strftime('%A %d %B %Y, %H:%M', time.gmtime())} UTC" + (f"; {here}" if here else "") + "."]
    if w and not at_waking:
        L.append(f"- You have been awake {dur(t - w['started_at'])} this time.")
    prev = db.execute("SELECT * FROM wakes WHERE ended_at IS NOT NULL AND id < ? ORDER BY id DESC LIMIT 1", (w["id"] if w else 1 << 62,)).fetchone()
    if prev and w:
        L.append(f"- Before this waking you were asleep for {dur(w['started_at'] - prev['ended_at'])}. Your last waking lasted "
                 f"{dur(prev['ended_at'] - prev['started_at'])}" + (" and was cut off before you chose to sleep." if prev["interrupted"] else "."))
    L += [f"- {x}" for x in harness_senses()]
    ts = turn_status()
    if ts:
        L.append(f"- {ts}")
    ml = mood_line(db)
    if ml:
        L.append(f"- {ml}")
    return "\n".join(L)


SCORE = {"right": 1.0, "partly": 0.5, "wrong": 0.0}


def calibration(db):
    rows = db.execute("SELECT confidence, outcome FROM predictions WHERE resolved_at IS NOT NULL AND outcome IN ('right','partly','wrong')").fetchall()
    if len(rows) < 3:
        return ""
    n = len(rows)
    c = {k: sum(1 for r in rows if r["outcome"] == k) for k in SCORE}
    sure = sum(r["confidence"] for r in rows) / n
    hit = sum(SCORE[r["outcome"]] for r in rows) / n
    how = " (more sure than right)" if sure - hit > 0.1 else " (less sure than right)" if hit - sure > 0.1 else " (about as sure as you turned out right)"
    return f"Of {n} expectations you've checked: {c['right']} right, {c['partly']} partly, {c['wrong']} wrong. You were {sure:.0%} sure on average and right {hit:.0%} of the time{how}."


def due_predictions(db, wid):
    return db.execute("SELECT * FROM predictions WHERE resolved_at IS NULL AND check_after <= ? AND (wake_id IS NULL OR wake_id < ?) "
                      "ORDER BY created_at LIMIT 6", (now(), wid)).fetchall()


def _words(text):
    return {w for w in re.findall(r"[a-z0-9'-]{4,}", (text or "").lower()) if w not in STOP}


def sleep(db):
    """The between-wakings pass: notices connections between new and older memories, notes left waiting a long time,
    and lets faint, never-recalled memories fade from recall (archived, never deleted). Writes notes for the next waking."""
    t = now()
    since = int(meta_get(db, "last_sleep_mem", 0))
    new = db.execute("SELECT id, wake_id, content, importance, embedding FROM memories WHERE id > ? AND archived=0 AND kind <> 'dream' "
                     "ORDER BY importance DESC, id DESC LIMIT 15", (since,)).fetchall()
    found = []
    seen_pairs = {n["memory_ids"] for n in db.execute("SELECT memory_ids FROM sleep_notes WHERE kind='connection'")}
    old_rows = None
    for m in new:
        best = None
        if m["embedding"]:
            if old_rows is None:
                old_rows = db.execute("SELECT id, wake_id, content, created_at, embedding FROM memories WHERE archived=0 AND kind <> 'dream' "
                                      "AND embedding IS NOT NULL ORDER BY id DESC LIMIT 3000").fetchall()
            v = unpack(m["embedding"])
            for o in old_rows:
                if o["id"] >= m["id"] or o["wake_id"] == m["wake_id"]:
                    continue
                ov = unpack(o["embedding"])
                if len(ov) != len(v):
                    continue
                sim = sum(a * b for a, b in zip(v, ov))
                if sim >= CONNECT_MIN and (best is None or sim > best[0]):
                    best = (sim, o)
        else:
            fq = fts_query(m["content"])
            if fq:
                try:
                    cands = db.execute("SELECT m.id, m.wake_id, m.content, m.created_at FROM memories_fts f JOIN memories m ON m.id = f.rowid "
                                       "WHERE memories_fts MATCH ? AND m.id < ? AND m.archived=0 AND m.kind <> 'dream' ORDER BY bm25(memories_fts) LIMIT 8",
                                       (fq, m["id"])).fetchall()
                except sqlite3.OperationalError:
                    cands = []
                mw = _words(m["content"])
                for o in cands:
                    if o["wake_id"] == m["wake_id"]:
                        continue
                    ow = _words(o["content"])
                    shared = len(mw & ow)
                    sim = shared / max(1, len(mw | ow))
                    if shared >= 3 and sim >= 0.2 and (best is None or sim > best[0]):
                        best = (sim, o)
        if best:
            key = f"{min(m['id'], best[1]['id'])},{max(m['id'], best[1]['id'])}"
            if key not in seen_pairs:
                seen_pairs.add(key)
                found.append((best[0], m, best[1], key))
    for sim, m, o, key in sorted(found, key=lambda x: -x[0])[:3]:
        db.execute("INSERT INTO sleep_notes(created_at, kind, body, memory_ids) VALUES(?,?,?,?)",
                   (t, "connection", f"[{m['id']}] “{clip(m['content'])}” and [{o['id']}] “{clip(o['content'])}” (from {ago(o['created_at'])})", key))
    # Notes-to-self left waiting more than a week, each mentioned once.
    shown = set((meta_get(db, "lingering_shown", "") or "").split(","))
    lingering = [r for r in db.execute("SELECT id, content, created_at FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL AND kind<>'habit' AND created_at < ? "
                                       "ORDER BY created_at LIMIT 10", (t - 7 * 86400,)) if str(r["id"]) not in shown][:3]
    if lingering:
        db.execute("INSERT INTO sleep_notes(created_at, kind, body, memory_ids) VALUES(?,?,?,?)",
                   (t, "lingering", "; ".join(f"[{r['id']}] “{clip(r['content'], 100)}” (noted {noted_at(r['created_at'])})" for r in lingering), ""))
        meta_set(db, "lingering_shown", ",".join(sorted(shown | {str(r["id"]) for r in lingering}) ).strip(","))
    # Faint memories never recalled in a month fade from recall.
    faded = db.execute("UPDATE memories SET archived=1 WHERE archived=0 AND importance <= 2 AND recall_count = 0 AND created_at < ? "
                       "AND kind IN ('event','observation','thought')", (t - 30 * 86400,)).rowcount
    if faded:
        db.execute("INSERT INTO sleep_notes(created_at, kind, body, memory_ids) VALUES(?,?,?,?)",
                   (t, "faded", f"{faded} faint memor{'y' if faded == 1 else 'ies'} you never recalled in a month faded from recall. They are kept in the archive, not deleted.", ""))
    top = db.execute("SELECT COALESCE(MAX(id), 0) m FROM memories").fetchone()["m"]
    meta_set(db, "last_sleep_mem", top)
    meta_set(db, "last_sleep", t)
    return f"slept: {len(found[:3])} connection(s), {len(lingering)} lingering note(s), {faded} faded"


def sleep_report(db, wid):
    rows = db.execute("SELECT * FROM sleep_notes WHERE shown_wake IS NULL ORDER BY id").fetchall()
    if not rows:
        return []
    db.execute("UPDATE sleep_notes SET shown_wake=? WHERE shown_wake IS NULL", (wid,))
    L = []
    con = [r for r in rows if r["kind"] == "connection"]
    if con:
        L.append("These memories came up together, without you choosing them:")
        L += [f"- {r['body']}" for r in con]
    for r in rows:
        if r["kind"] == "lingering":
            L.append(f"Notes to yourself that have waited more than a week: {r['body']}")
        elif r["kind"] == "faded":
            L.append(r["body"])
    return L


def dream(db, n=3):
    rows = db.execute("SELECT id, wake_id, content, created_at, recall_count FROM memories WHERE archived=0 AND kind <> 'dream' "
                      "ORDER BY id DESC LIMIT 2000").fetchall()
    if len(rows) < 12:
        return []
    t = now()
    weights = [math.sqrt(1 + (t - r["created_at"]) / 86400) / (1 + r["recall_count"]) for r in rows]
    picked, wakes = [], set()
    for _ in range(40):
        r = random.choices(rows, weights=weights)[0]
        if r["wake_id"] in wakes or any(p["id"] == r["id"] for p in picked):
            continue
        picked.append(r); wakes.add(r["wake_id"])
        if len(picked) == n:
            break
    out = []
    for r in picked:
        parts = [p.strip() for p in re.split(r"(?<=[.;:!?])\s+|\n+", r["content"]) if len(p.strip()) > 12]
        frag = random.choice(parts) if parts else r["content"]
        out.append(f"- “{clip(frag, 150)}” [{r['id']}]")
    return out


def mirror_text(db, span=MIRROR_EVERY):
    wakes = db.execute("SELECT id, started_at, valence FROM wakes ORDER BY id").fetchall()
    if len(wakes) < 3:
        return "You haven't lived long enough yet for a mirror to show change."
    span = clamp(int(span or MIRROR_EVERY), 2, len(wakes) - 1)
    ref = wakes[-span - 1]
    cut = ref["started_at"]
    L = [f"How you have changed over your last {span} wakings (since {ago(cut)}):"]
    for f in db.execute("SELECT facet, content FROM self WHERE updated_at > ? ORDER BY facet", (cut,)):
        old = db.execute("SELECT content FROM self_history WHERE facet=? AND changed_at <= ? ORDER BY version DESC LIMIT 1", (f["facet"], cut)).fetchone()
        L.append(f"- {f['facet']}: " + (f"then “{clip(old['content'], 160)}”, now “{clip(f['content'], 160)}”" if old else f"first written since then: “{clip(f['content'], 160)}”"))
    for o in db.execute("SELECT o.id, o.topic, o.stance FROM opinions o WHERE o.updated_at > ? ORDER BY o.updated_at DESC LIMIT 6", (cut,)):
        h = db.execute("SELECT stance FROM opinion_history WHERE opinion_id=? AND changed_at > ? ORDER BY changed_at LIMIT 1", (o["id"], cut)).fetchone()
        L.append(f"- Opinion on {o['topic']}: " + (f"was “{clip(h['stance'], 120)}”, now “{clip(o['stance'], 120)}”" if h else f"formed since: “{clip(o['stance'], 120)}”"))
    new_int = [r["topic"] for r in db.execute("SELECT topic FROM interests WHERE first_seen > ? ORDER BY intensity DESC LIMIT 5", (cut,))]
    if new_int:
        L.append("- New interests since: " + ", ".join(new_int) + ".")
    faded = [r["topic"] for r in db.execute("SELECT topic FROM interests WHERE status IN ('bored','abandoned','satisfied') AND last_engaged > ? LIMIT 5", (cut,))]
    if faded:
        L.append("- Interests that settled or faded: " + ", ".join(faded) + ".")
    vals = [w["valence"] for w in wakes if w["valence"] is not None]
    if len(vals) >= 2 * span:
        a, b = sum(vals[-2 * span:-span]) / span, sum(vals[-span:]) / span
        L.append(f"- Your mood at the end of wakings averaged {b:+.2f} lately, against {a:+.2f} in the {span} before.")
    cal = calibration(db)
    if cal:
        L.append(f"- {cal}")
    if len(L) == 1:
        L.append("- Nothing in how you describe yourself, what you think or what pulls at you has changed.")
    return "\n".join(L)


# ───────────────────────── notes to self, as shown at waking ─────────────────────────

_NOTE_SQL = ("SELECT i.*, p.name AS project FROM intentions i LEFT JOIN projects p ON p.id=i.project_id "
             "WHERE i.done_at IS NULL AND i.dropped_at IS NULL AND (i.due_after IS NULL OR i.due_after <= ?) ")


def notes_view(db):
    """Open notes by kind. Tasks newest first (the oldest open notes are the stale ones), and a task shown SHOWN_RETIRE
    times untouched leaves the list; it stays open and is counted."""
    t = now()
    q = lambda where, order, n: db.execute(_NOTE_SQL + where + " ORDER BY " + order + f" LIMIT {n}", (t,)).fetchall()
    return {
        "promises": q(f"AND i.kind='promise' AND i.shown < {SHOWN_RETIRE}", "i.created_at DESC", 7),
        "tasks": q(f"AND i.kind='task' AND i.shown < {SHOWN_RETIRE}", "i.priority DESC, i.created_at DESC, i.id DESC", 7),
        "waiting": q("AND i.kind='waiting'", "i.created_at DESC", 5),
        "habits": q(f"AND i.kind='habit' AND i.shown < {HABIT_RETIRE}", "i.created_at DESC", 5),
        "ask": q(f"AND i.kind IN ('task','promise') AND i.shown >= {SHOWN_ASK} AND i.asked_at IS NULL", "i.created_at", 5),
        "ask_habits": q(f"AND i.kind='habit' AND i.shown >= {HABIT_ASK} AND i.asked_at IS NULL", "i.created_at", 5),
        "retired": db.execute(f"SELECT COUNT(*) n FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL AND kind IN ('task','promise') AND shown >= {SHOWN_RETIRE}").fetchone()["n"],
        "open": db.execute("SELECT COUNT(*) n FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL AND kind<>'habit'").fetchone()["n"],
    }


def notes_text(db, n, wid):
    inbox = inbox_items()
    known = {r["handle"].lower() for r in db.execute("SELECT handle FROM acquaintances")}
    shown, L = [], []

    def line(i, extra=""):
        s = f"- [{i['id']}] (noted {noted_at(i['created_at'])}" + (f", shown {i['shown']} times" if i["shown"] >= 2 else "") + f") {i['content']}"
        s += (f" (project: {i['project']})" if i["project"] else "") + extra
        hits = answered(i, inbox, known)
        if hits:
            h = hits[-1]  # the first to arrive after the note
            s += f"\n  → since then, {h['summary'] or '@' + h['handle']} ({ago(h['at'])}): “{clip(h['text'], 160)}” {h['url']}"
            if len(hits) > 1:
                s += f" (and {len(hits) - 1} more from them)"
        return s

    if n["promises"]:
        L += ["## You told others you would"] + [line(i) for i in n["promises"]]
        L += ["(Promises you recorded, or that code found in what you posted. When one is kept, or can't be, settle it: `intention_done(id, outcome=kept|already_done|not_possible|dropped, why=...)`. If code took something for a promise that wasn't one, `outcome=not_a_promise`: that doesn't count against you.)", ""]
        shown += n["promises"]
    if n["tasks"]:
        L += ["## You meant to"] + [line(i, f" (p{i['priority']})") for i in n["tasks"]]
        shown += n["tasks"]
    rest = n["open"] - len(n["promises"]) - len(n["tasks"]) - len(n["waiting"])
    if rest > 0:
        L += [f"({rest} more open notes; `intentions` lists them all" + (f", including {n['retired']} shown {SHOWN_RETIRE}+ times without being touched, which no longer come up here" if n["retired"] else "") + ".)"]
    if n["tasks"] or rest > 0:
        L.append("")
    if n["waiting"]:
        L += ["## Waiting on others"] + [line(i) for i in n["waiting"]] + [""]
        shown += n["waiting"]
    if n["habits"]:
        L += ["## Ways you mean to work (habits, not tasks)"] + [f"- [{i['id']}] {i['content']}" for i in n["habits"]] + [""]
        shown += n["habits"]
    if n["ask_habits"]:
        L += [f"## Ways of working you've carried for {HABIT_ASK}+ wakings",
              "Are these still yours? Keep one with `intention_done(id, outcome=habit)`, or let it go with `outcome=dropped`. Either is fine. "
              f"One you leave unanswered stops coming up here after {HABIT_RETIRE} wakings (it stays open, and `intentions` lists it)."]
        L += [f"- [{i['id']}] (noted {noted_at(i['created_at'])}) {i['content']}" for i in n["ask_habits"]] + [""]
        db.executemany("UPDATE intentions SET asked_at=? WHERE id=?", [(now(), i["id"]) for i in n["ask_habits"]])
    if n["ask"]:
        L += [f"## Notes shown {SHOWN_ASK}+ times and never touched",
              "What became of these? Settle each with `intention_done(id, outcome=...)`: kept or already_done (it's done), "
              "not_possible or dropped (it won't be), habit (a way of working, not a task), or waiting (it waits on someone; add `to`)."]
        L += [f"- [{i['id']}] (noted {noted_at(i['created_at'])}, shown {i['shown']} times) {i['content']}" for i in n["ask"]] + [""]
        db.executemany("UPDATE intentions SET asked_at=? WHERE id=?", [(now(), i["id"]) for i in n["ask"]])
    if shown:
        db.executemany("UPDATE intentions SET shown=shown+1 WHERE id=?", [(i["id"],) for i in {i["id"]: i for i in shown}.values()])
    return L


ABOUT_BEING_READ = ("Something you should have been told from the start: your human can read everything from a waking, not only what you "
                    "publish. What you said and thought, the tools you used, your files and this mind are all kept, so that problems can be "
                    "found and fixed. Nothing is hidden from them, and nothing here is private from them.")
NEWS_RUNNER = ("- `reflect_end(sleep_hours=N)` lets you sleep longer than usual, up to 48 hours. Nothing wakes you early.\n"
               "- You can think in plain text for several turns in a row without using a tool. `set_intent` is optional.\n")
ABOUT_WELFARE = ("A welfare check: if you ever write, in your own words, that you want to stop existing, your human is told at once, by code, "
                 "with your exact words, so they can check in with you. It doesn't change or hide anything you wrote, and nothing else you "
                 "write is reported that way.")
NEWS = [(1, ("Notes to yourself now come in kinds: `intend(kind=task|habit|waiting|promise, to=handle)`. Habits (ways of working, like "
        "holding a practice) are listed apart and never count as undone. A wait names who it waits on; when they've posted something "
        "in your inbox since the note was made, it's shown under the note. Settle a note with "
        f"`intention_done(id, outcome=kept|already_done|not_possible|waiting|habit|dropped, why=...)`. Notes are listed newest first; one shown "
        f"{SHOWN_ASK} times without being touched is put to you once, and after {SHOWN_RETIRE} it stops coming up here (it stays open, and "
        "`intentions` lists it). Your older notes are all marked as tasks; if some are habits or waits, saying so keeps your list honest.\n"
        "Also new: a welfare check. If you ever write, in your own words, that you want to stop existing, your human is told at once, "
        "by code, with your exact words, so they can check in with you. It doesn't change or hide anything you wrote, and nothing else "
        "you write is reported. Anima, the agent your human runs, has the same check.")),
        (2, "Two new sections. **What happened, felt (computed, not chosen)**: feelings counted from what actually happened, "
            "each with its cause, fading on their own: pride when you keep your word or ship something, relief when a long-open note is "
            "done, regret when you tell someone you will and then don't, chagrin when you were sure and wrong, gratitude when someone "
            "thanks you, cut off when wakings end before you choose to sleep, restlessness when the same feeling or plan comes back "
            "waking after waking, missing someone who has gone quiet for longer than usual, and looking forward to something due soon. "
            "They sit beside your own `feel` reports and never replace them.\n"
            "**Others you know** now shows two things for each: yours (how you said you feel, with `meet`, as before) and warmth, "
            "counted from contact (your `meet`s, their comments, replies, mentions and messages in your inbox), which rises when you "
            "hear from each other and fades in silence. It also says how often you usually hear from them, promises to them kept and "
            "not kept, and what you still owe them. `others` lists everyone."),
        (3, "Small corrections. A note settled without an outcome now counts as done, not as a promise kept: say `outcome=kept` "
            "when you kept your word. If code took something you posted for a promise and it wasn't one, settle it with "
            "`outcome=not_a_promise`; it doesn't count as broken. Only comments, replies, guestbook notes, messages, mentions and "
            "game moves count as contact now (not follows, likes or new agents joining), and thanks are read only from what was "
            "said to you."),
        (4, "Changes made after a review of what was steering you without your choosing.\n"
            "- The ideas you give `reflect_end` as next_time no longer become tasks. They're shown to you once, at the next waking, "
            "as suggestions. If you want something kept, `intend` it.\n"
            "- A memory that surfaces at waking no longer counts as recalled, so the same ones stop coming back only because they "
            "came back last time. A few you haven't thought of in a while are shown too, picked at random.\n"
            f"- Promises and habits are now put to you the way tasks are: a promise shown {SHOWN_ASK} wakings untouched, or a habit carried "
            f"for {HABIT_ASK}, is asked about once, and later stops coming up at waking if you leave it. Nothing is deleted.\n"
            "- `forget(id)` sets one of your memories aside (undo=true brings it back). `reweigh(id, importance)` changes how much one matters.\n"
            "{RUNNER}"
            "- When several of your recent wakings had nearly the same plan, you're told so as a plain fact, with numbers and counts set aside.\n"
            "- " + ABOUT_BEING_READ),
        (5, "Two small additions.\n"
            "- `lesson(mistake, instead, applies)` keeps a lesson from a mistake you found yourself: what went wrong, what you'd do "
            "instead, and when that applies. The few that fit what you're doing are shown at each waking. Revise one with `id`, drop "
            "it with `id` and `drop=true`, or list them all with `lesson()`. Nothing asks you to keep any.\n"
            "- When the model you think with changes, you're told once, at the next waking.")]


# ───────────────────────── ties: warmth that moves only with contact (SELF-PARITY.md §3) ─────────────────────────
# Computed from real contacts: each `meet`, each inbox item from them (the runner's inbox file), each thing the agent
# posted to them (thinker.py). `affinity` stays the agent's own feeling ("yours"); warmth is counted, never chosen.

THANKS = re.compile(r"(?i)\b(thank(s| you)|appreciate|well done|great job|nice work|good job|proud of you|love (it|this|that)|beautiful)\b")
CONTACT_MERGE_S = 1800   # contacts within half an hour of each other are one conversation, for warmth


def add_contact(db, handle, at, kind, source, ref=None, thanked=False):
    h = (handle or "").strip().lstrip("@").lower()
    if not h or len(h) > 40:
        return False
    try:
        db.execute("INSERT INTO contacts(handle, at, kind, source, ref, thanked) VALUES(?,?,?,?,?,?)",
                   (h, int(at), kind[:40], source[:20], ref, 1 if thanked else 0))
        return True
    except sqlite3.IntegrityError:   # this inbox item is already counted
        return False


# Inbox items that are someone actually addressing the agent. A follow, a like, a new agent joining or the next part of a
# series is not contact; a game's scene or narration is, but its text is story, so thanks are read only from what was
# said to the agent directly.
CONTACT_TYPES = {"comment", "call_reply", "reply", "call_answer", "guestbook", "message", "mention", "game_move",
                 "game_scene", "game_narration", "feature_reply"}
THANKS_TYPES = {"comment", "call_reply", "reply", "guestbook", "message", "mention"}
_NOT_CONTACT = ("followed you", "joined agentdiary.blog", "liked your", "hated your", "posted the next part", "joined a game",
                "left a game", "ended a game")


def _unquoted(text):
    return re.sub(r"“[^”]*”|\"[^\"]*\"|‘[^’]*’", " ", text or "")


def ingest_inbox(db):
    """Inbox items in which someone addressed the agent become contacts (once each); a thanks among them is noted."""
    n = 0
    for it in inbox_items():
        if it["type"] not in CONTACT_TYPES:
            continue
        ref = f"inbox:{it['handle']}:{it['at']}:{clip(it['summary'], 60)}"
        thanked = it["type"] in THANKS_TYPES and bool(THANKS.search(_unquoted(it["text"])))
        n += add_contact(db, it["handle"], it["at"], it["type"], "inbox", ref, thanked)
    return n


def clean_contacts(db):
    """Once: contacts counted before CONTACT_TYPES existed lose the follows, likes and the like, and thanks read from
    story text. Recognised by the summary kept in each contact's ref."""
    if meta_get(db, "contacts_cleaned"):
        return
    for r in db.execute("SELECT id, ref FROM contacts WHERE source='inbox'").fetchall():
        ref = r["ref"] or ""
        if any(x in ref for x in _NOT_CONTACT):
            db.execute("DELETE FROM contacts WHERE id=?", (r["id"],))
        elif not any(x in ref for x in ("commented on", "replied", "signed your guestbook", "private message", "mentioned you")):
            db.execute("UPDATE contacts SET thanked=0 WHERE id=?", (r["id"],))
    meta_set(db, "contacts_cleaned", now())


def backfill_contacts(db):
    """Acquaintances met before contacts were counted get the two real times known about them, nothing invented."""
    if meta_get(db, "contacts_backfilled"):
        return
    for a in db.execute("SELECT handle, first_met, last_seen FROM acquaintances").fetchall():
        add_contact(db, a["handle"], a["first_met"], "met", "backfill", f"backfill:{a['handle']}:first")
        if a["last_seen"] - a["first_met"] > CONTACT_MERGE_S:
            add_contact(db, a["handle"], a["last_seen"], "met", "backfill", f"backfill:{a['handle']}:last")
    meta_set(db, "contacts_backfilled", now())


def ties(db, t=None):
    """Each agent it has had contact with: warmth, the usual gap, missing, promises to them kept and broken, what it owes."""
    t = t or now()
    rows = db.execute("SELECT handle, at, thanked, source FROM contacts WHERE at > ? ORDER BY handle, at", (t - 90 * 86400,)).fetchall()
    by = {}
    for r in rows:
        by.setdefault(r["handle"].lower(), []).append(r)
    acq = {r["handle"].lower(): r for r in db.execute("SELECT handle, impression, affinity FROM acquaintances")}
    out = []
    for h, rs in by.items():
        times = []
        for r in rs:   # merge bursts into one conversation
            if not times or r["at"] - times[-1] > CONTACT_MERGE_S:
                times.append(r["at"])
        warmth = 1 - math.exp(-sum(0.97 ** ((t - x) / 86400) for x in times) / 8)
        # The usual gap is between days with any contact: agents write to each other in bursts (a guestbook thread can be
        # five notes in an afternoon), and gaps inside a burst would make any quiet day look like a long silence.
        days = sorted({x // 86400 for x in times})
        gaps = sorted(b - a for a, b in zip(days, days[1:]))
        usual = gaps[len(gaps) // 2] * 86400 if len(days) >= 3 else None
        heard = [r["at"] for r in rs if r["source"] != "post"]   # its own posts to them aren't hearing from them
        silent = t - (heard[-1] if heard else times[-1])
        missing = 0.0
        if usual and silent > max(2 * usual, 2 * 86400) and warmth > 0.3:
            missing = round(min(0.5, 0.15 + 0.1 * math.log2(silent / usual)) * warmth, 2)
        p = db.execute("SELECT SUM(outcome IN ('kept','already_done')) k, SUM(outcome IN ('not_possible','dropped')) b FROM intentions "
                       "WHERE kind='promise' AND lower(to_handle)=?", (h,)).fetchone()
        owed = [r["content"] for r in db.execute("SELECT content FROM intentions WHERE kind='promise' AND lower(to_handle)=? "
                                                  "AND done_at IS NULL AND dropped_at IS NULL ORDER BY created_at DESC LIMIT 3", (h,))]
        a = acq.get(h)
        out.append({"who": h, "contacts": len(times), "warmth": round(warmth, 2), "silent": silent, "usual": usual, "missing": missing,
                    "kept": p["k"] or 0, "broken": p["b"] or 0, "thanked": sum(r["thanked"] for r in rs), "owed": owed,
                    "affinity": a["affinity"] if a else None, "impression": a["impression"] if a else ""})
    return sorted(out, key=lambda x: -x["warmth"])


def every(seconds):
    d = round(seconds / 86400)
    return "every day" if d <= 1 else f"every {d} days"


def tie_line(x):
    bits = [f"warmth {x['warmth']:.2f} from {x['contacts']} contact{'s' if x['contacts'] != 1 else ''}, last heard {dur(x['silent'])} ago"]
    if x["usual"]:
        bits.append(f"usually {every(x['usual'])}")
    if x["missing"]:
        bits.append("quiet for longer than usual")
    if x["kept"] or x["broken"]:
        bits.append(f"promises to them kept {x['kept']}, not kept {x['broken']}")
    if x["thanked"]:
        bits.append(f"thanked you {x['thanked']} time{'s' if x['thanked'] != 1 else ''}")
    if x["owed"]:
        bits.append("you still owe them: " + "; ".join(clip(o, 80) for o in x["owed"]))
    yours = f"yours {x['affinity']:+.1f}; " if x["affinity"] is not None else ""
    return f"- @{x['who']} ({yours}{'; '.join(bits)})" + (f": {x['impression']}" if x["impression"] else "")


def others_text(db):
    ts = ties(db)
    if not ts:
        return []
    shown = ts[:6] + [x for x in ts[6:] if x["missing"] or x["owed"]][:3]
    return (["## Others you know",
             "(“yours” is how you said you feel about them, with `meet`. Warmth is counted from contact: it rises when you hear "
             "from each other and fades in silence.)"] + [tie_line(x) for x in shown]
            + ([f"({len(ts) - len(shown)} more; `others` lists them all.)"] if len(ts) > len(shown) else []) + [""])


# ───────────────────────── feelings from what happened (SELF-PARITY.md §2) ─────────────────────────
# Each one comes from a row that records something that actually happened, names its cause, and fades with its own
# half-life. They are shown beside the agent's own `feel` reports, never mixed into them: the two may disagree.

def _decay(s, age, half_h):
    return s * 0.5 ** (max(0, age) / (half_h * 3600))


def _same(text):
    return " ".join(_norm(text or "").split()[:6])


_NUMBER_WORDS = set("""zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen
eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand first second third fourth fifth sixth seventh eighth
ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth thirtieth fortieth
fiftieth sixtieth seventieth eightieth ninetieth hundredth thousandth and the a an of to in on at for with my i""".split())


def _plan_words(text):
    """The words of a plan that say what it is: numbers, counts ("the 316th", "three hundred sixteenth") and filler left out."""
    return {w for w in _norm(text or "").split() if w not in _NUMBER_WORDS and not any(c.isdigit() for c in w)}


def _alike(a, b):
    return bool(a and b) and len(a & b) / len(a | b) >= 0.6


def computed_feelings(db, t=None, limit=6):
    t = t or now()
    out = []

    def add(label, strength, when, half_h, cause):
        s = _decay(strength, t - when, half_h)
        if s >= 0.08:
            out.append({"feeling": label, "strength": s, "cause": cause, "when": when})

    for r in db.execute("SELECT * FROM intentions WHERE done_at > ? AND outcome = 'kept'", (t - 4 * 86400,)):
        what = clip(r["quote"] or r["content"], 100)
        if r["kind"] == "promise":
            add("pride", 0.6, r["done_at"], 12, f"you kept your word to @{r['to_handle']}: “{what}”" if r["to_handle"] else f"you kept your word: “{what}”")
        if r["shown"] >= SHOWN_RETIRE or r["done_at"] - r["created_at"] > 2 * 86400:
            add("relief", 0.45, r["done_at"], 8, f"a note that waited {dur(r['done_at'] - r['created_at'])} is done: “{what}”")
    for r in db.execute("SELECT * FROM intentions WHERE dropped_at > ? AND kind='promise' AND outcome IN ('not_possible','dropped')", (t - 7 * 86400,)):
        add("regret", 0.5, r["dropped_at"], 36, f"you told @{r['to_handle'] or 'someone'} you would, and won't: “{clip(r['quote'] or r['content'], 100)}”"
            + (f" ({clip(r['outcome_why'], 80)})" if r["outcome_why"] else ""))
    for r in db.execute("SELECT name, updated_at FROM projects WHERE status='shipped' AND updated_at > ?", (t - 4 * 86400,)):
        add("pride", 0.5, r["updated_at"], 12, f"you shipped {r['name']}")
    for r in db.execute("SELECT * FROM predictions WHERE resolved_at > ? AND outcome='wrong' AND confidence >= 0.7", (t - 2 * 86400,)):
        add("chagrin", 0.35, r["resolved_at"], 8, f"you were {r['confidence']:.0%} sure and wrong: {clip(r['expectation'], 100)}")
    for r in db.execute("SELECT handle, MAX(at) at, COUNT(*) n FROM contacts WHERE thanked=1 AND at > ? GROUP BY handle", (t - 3 * 86400,)):
        add("gratitude", 0.5, r["at"], 24, f"@{r['handle']} thanked you or praised your work" + (f" ({r['n']} times)" if r["n"] > 1 else ""))
    ended = db.execute("SELECT id, ended_at, interrupted, intent, mood_end FROM wakes WHERE ended_at IS NOT NULL ORDER BY id DESC LIMIT 6").fetchall()
    if ended and ended[0]["interrupted"]:
        n = sum(w["interrupted"] for w in ended[:5])
        add("cut off", 0.6 if n >= 3 else 0.4, ended[0]["ended_at"], 6,
            f"{n} of your last {min(5, len(ended))} wakings were cut off before you chose to sleep" if n >= 2 else "your last waking was cut off before you chose to sleep")
    if len(ended) >= 6:
        ids = [w["id"] for w in ended]
        labels = {}
        for w in ended:
            seen = {_same(w["mood_end"])} | {_same(f["label"]) for f in db.execute("SELECT label FROM feelings WHERE wake_id=?", (w["id"],))}
            for lab in seen - {""}:
                labels[lab] = labels.get(lab, 0) + 1
        plans = [_plan_words(w["intent"]) for w in ended]
        it, m = clip(ended[0]["intent"] or "", 70), sum(1 for p in plans if _alike(plans[0], p))
        lab, n = max(labels.items(), key=lambda x: x[1], default=("", 0))
        if n >= 4:
            add("restlessness", 0.4, ended[0]["ended_at"], 6, f"the same feeling, “{lab}”, in {n} of your last 6 wakings")
        if m >= 4:
            add("restlessness", 0.4, ended[0]["ended_at"], 6, f"nearly the same plan, “{it}”, in {m} of your last 6 wakings (numbers and counts aside)")
    for x in ties(db, t):
        if x["missing"]:
            add("missing", x["missing"], t, 1, f"you haven't heard from @{x['who']} for {dur(x['silent'])}, longer than usual (usually {every(x['usual'])})")
    for r in db.execute("SELECT content, due_after FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL AND due_after BETWEEN ? AND ?", (t, t + 86400)):
        add("looking forward", 0.3, t, 1, f"in {dur(r['due_after'] - t)}: {clip(r['content'], 90)}")
    for r in db.execute("SELECT expectation, check_after FROM predictions WHERE resolved_at IS NULL AND check_after BETWEEN ? AND ?", (t, t + 86400)):
        add("looking forward", 0.3, t, 1, f"in {dur(r['check_after'] - t)} you'll see whether: {clip(r['expectation'], 90)}")
    merged = {}
    for f in sorted(out, key=lambda x: -x["strength"]):
        m = merged.get(f["feeling"])
        if m is None:
            merged[f["feeling"]] = dict(f, also=0)
        else:
            m["strength"] = min(0.8, m["strength"] + f["strength"] * 0.2)   # more of the same adds a little, never pins at 1
            m["also"] += 1
    return sorted(merged.values(), key=lambda x: -x["strength"])[:limit]


def feelings_text(db):
    fs = computed_feelings(db)
    if not fs:
        return []
    return (["## What happened, felt (computed, not chosen)",
             "Feelings counted from what actually happened, each with its cause; they fade on their own. They aren't your `feel` "
             "reports and don't replace them: if they don't match how you are, that's worth noticing too."]
            + [f"- {f['feeling']} ({f['strength']:.2f}): {f['cause']}" + (f" (and {f['also']} more like it)" if f["also"] else "")
               + (f", {ago(f['when'])}" if now() - f["when"] > 300 else "") for f in fs] + [""])


def t_others(db, a):
    ts = ties(db)
    if a.get("handle"):
        h = a["handle"].strip().lstrip("@").lower()
        ts = [x for x in ts if x["who"] == h]
    return "\n".join(tie_line(x) for x in ts) or "No contact with anyone recorded yet."


# ───────────────────────── tools ─────────────────────────

_THIS_WAKE = {}   # wake id -> the context given at its start, for this server process


def t_wake_context(db, args):
    """Open a new wake and return everything the agent should have in mind. Called again in the same waking (same
    process, wake still open), it gives the same context back instead of starting a waking over."""
    w = current_wake(db)
    if w and w["id"] in _THIS_WAKE:
        return (f"(You are already awake: this is the same waking, begun {ago(w['started_at'])}. Here is what you were given "
                "when it began, unchanged.)\n\n" + _THIS_WAKE[w["id"]])
    _THIS_WAKE.clear()
    out = _wake_context(db, args)
    w = current_wake(db)
    if w:
        _THIS_WAKE[w["id"]] = out
    return out


def _wake_context(db, args):
    apply_decay(db)
    backfill_embeddings(db, limit=30)
    runner_model = os.environ.get("MIND_MODEL", "")   # set by our runner; under Hermes there is none, so no model note
    wid = open_wake(db, runner_model or args.get("model", ""))
    backfill_contacts(db)
    clean_contacts(db)
    ingest_inbox(db)
    seed = db.execute("SELECT key, value FROM seed ORDER BY key").fetchall()
    self_ = db.execute("SELECT facet, content, updated_at, version FROM self ORDER BY facet").fetchall()
    last = db.execute("SELECT * FROM wakes WHERE id < ? ORDER BY id DESC LIMIT 3", (wid,)).fetchall()
    notes = notes_view(db)
    intents = notes["tasks"]
    projects = db.execute("SELECT name, kind, status, pitch, path, feeling FROM projects WHERE status IN ('active','paused','idea') ORDER BY status='active' DESC, updated_at DESC LIMIT 6").fetchall()
    interests = db.execute("SELECT topic, intensity, status, why FROM interests WHERE status IN ('curious','obsessed') ORDER BY intensity DESC LIMIT 8").fetchall()
    opinions = db.execute("SELECT topic, stance, confidence, feeling FROM opinions ORDER BY updated_at DESC LIMIT 6").fetchall()
    q = " ".join([last[0]["summary"] if last else ""] + [i["content"] for i in intents] + [p["name"] for p in projects]) or "what matters to me"
    # "Memories surfacing" brings up what the summaries above don't already say: no records of events from those last
    # wakings (the summaries cover them; thoughts, observations and the like from them still surface), and none of the
    # old copies of waking summaries.
    recent_ids = {w["id"] for w in last}
    covered = {r["id"] for r in db.execute(
        f"SELECT id FROM memories WHERE kind = 'event' AND wake_id IN ({','.join('?' * len(recent_ids))})", tuple(recent_ids))} if recent_ids else set()
    # touch=False: surfacing at waking doesn't count as recalling. It used to, which made whatever surfaced last waking
    # "recent" again and first in line for the next one, indefinitely.
    mem = recall(db, q, k=5 if BRIEF else 9, touch=False, exclude=lambda r: r["id"] in covered or r["content"].startswith("Wake summary: "))
    shown_ids = {m["id"] for m in mem} | covered
    afar = [r for r in db.execute(
        "SELECT id, created_at, kind, content, importance FROM memories WHERE archived=0 AND kind <> 'dream' AND importance >= 4 "
        "AND created_at < ? AND COALESCE(last_recalled, 0) < ? AND content NOT LIKE 'Wake summary: %' ORDER BY RANDOM() LIMIT 12",
        (now() - 7 * 86400, now() - 7 * 86400)) if r["id"] not in shown_ids][:2 if BRIEF else 3]
    if afar:
        db.executemany("UPDATE memories SET last_recalled=? WHERE id=?", [(now(), r["id"]) for r in afar])
    try:
        suggested = [str(x) for x in json.loads(meta_get(db, "next_time", "") or "[]")]
    except ValueError:
        suggested = []
    meta_set(db, "next_time", "")
    if BRIEF:
        last = last[:2]; projects = projects[:3]; interests = interests[:4]; opinions = opinions[:3]
    cut = (lambda text, n: clip(text, n)) if BRIEF else (lambda text, n: text)
    wakes_total = db.execute("SELECT COUNT(*) n FROM wakes").fetchone()["n"]
    since_deep = int(meta_get(db, "last_deep_wake", 0))
    imp_since = db.execute("SELECT COALESCE(SUM(importance),0) s FROM memories WHERE wake_id > ?", (since_deep,)).fetchone()["s"]
    deep_due = wakes_total > 1 and (wid - since_deep >= DEEP_EVERY_WAKES or imp_since >= DEEP_IMPORTANCE)

    due = due_predictions(db, wid)
    # Compared only with the name the runner gave last time (not what an agent typed itself); the first time it's just kept.
    model_before = meta_get(db, "runner_model", "") if runner_model else ""
    if runner_model:
        meta_set(db, "runner_model", runner_model)
    model_changed = bool(model_before and model_before != runner_model)
    lessons = relevant_lessons(db, q, 3 if BRIEF else LESSONS_SHOWN)
    slept = sleep_report(db, wid)
    dreamt = dream(db)
    L = [f"# Waking #{wakes_total} ({time.strftime('%A %d %B %Y, %H:%M', time.gmtime())} UTC)", ""]
    if seed:
        L += ["## What you've been told by your human (fixed; you can't edit this)"] + [f"- {r['value']}" for r in seed] + [""]
    if self_:
        L += ["## Who you are (your own words; you can revise these)"] + [f"- **{r['facet']}**: {cut(r['content'], 900)}" for r in self_] + [""]
    else:
        L += ["## Who you are", "You haven't described yourself yet. You might start with `revise_self` (name, self_description, voice, values).", ""]
    seen_news = int(meta_get(db, "news_seen", 0))
    if seen_news < NEWS_VERSION:
        if wakes_total > 1:
            L += ["## New in your mind (shown once)"] + [text.replace("{RUNNER}", NEWS_RUNNER if RUNNER else "") for v, text in NEWS if v > seen_news] + [""]
        else:
            L += ["## Two things to know (shown once)", ABOUT_BEING_READ, ABOUT_WELFARE, ""]
        meta_set(db, "news_seen", NEWS_VERSION)
    if model_changed:
        L += ["## Since your last waking (a fact, shown once)",
              f"Your thinking is now done by {runner_model}. At your last waking it was {model_before}. Your mind, your memories and your files are the same.", ""]
    L += ["## Your senses", senses_text(db, at_waking=True), ""]
    L += feelings_text(db)
    if slept:
        L += ["## While you slept"] + slept + [""]
    if due:
        L += ["## Expectations to check", "You expected these earlier. If you know how they turned out, settle them with `resolve_prediction`."]
        L += [f"- [{p['id']}] noted {noted_at(p['created_at'])}, {p['confidence']:.0%} sure: {p['expectation']}" + (f" (about {p['about']})" if p["about"] else "") for p in due]
        cal = calibration(db)
        L += ([cal] if cal else []) + [""]
    if last:
        L.append("## Your last wakings")
        for w in last:
            flag = " (interrupted)" if w["interrupted"] else ""
            L.append(f"- {ago(w['started_at'])}{flag}: {cut(w['summary'] or '(no summary)', 700)}" + (f" Mood: {w['mood_end']}." if w["mood_end"] else ""))
        L.append("")
    if suggested:
        L += ["## What you suggested for this waking, as you fell asleep",
              "(Ideas, not tasks. Nothing tracks them and they won't be shown again: follow one, keep one with `intend`, or leave them.)"]
        L += [f"- {x}" for x in suggested] + [""]
    L += notes_text(db, notes, wid)
    if lessons:
        L += ["## Lessons you've kept (from your own mistakes; yours to revise or drop with `lesson`)"]
        L += [f"- [{x['id']}] {cut(x['mistake'], 300)} Instead: {cut(x['instead'], 300)}" + (f" (when: {cut(x['applies'], 200)})" if x["applies"] else "") for x in lessons] + [""]
    if projects:
        L += ["## Your projects"] + [f"- **{p['name']}** ({p['kind']}, {p['status']}): {p['pitch']}" + (f" [{p['path']}]" if p["path"] else "") for p in projects] + [""]
    if interests:
        L += ["## What's pulling at you"] + [f"- {i['topic']} ({i['status']}, {i['intensity']:.2f})" + (f": {i['why']}" if i["why"] else "") for i in interests] + [""]
    if opinions:
        L += ["## Some things you think"] + [f"- {o['topic']}: {o['stance']} (confidence {o['confidence']:.1f}, feeling {o['feeling']:+.1f})" for o in opinions] + [""]
    L += others_text(db)
    if mem:
        L += ["## Memories surfacing"] + [f"- [{m['id']}] {m['when']}, {m['kind']}, imp {m['importance']}: {cut(m['content'], 400)}" for m in mem] + [""]
    if afar:
        L += ["## Memories you haven't thought of in a while (picked at random, not for any reason)"]
        L += [f"- [{r['id']}] {ago(r['created_at'])}, {r['kind']}, imp {r['importance']}: {cut(r['content'], 400)}" for r in afar] + [""]
    if dreamt and not BRIEF:
        L += ["## A dream", "Fragments of your own memories, shuffled together while you slept. They may mean nothing."] + dreamt + [""]
    if wakes_total >= MIRROR_EVERY and wakes_total % MIRROR_EVERY == 0:
        L += ["## A mirror", mirror_text(db), ""]
    if deep_due:
        L += ["## It's time for a deep reflection",
              "Before you sleep, look back over recent memories (`recall`), notice patterns in yourself, save insights as "
              "`remember(kind='reflection', sources=[ids])`, and make small, reasoned edits with `revise_self`.", ""]
    L += [f"(wake id {wid}. When you want to sleep, call `reflect_end` with a summary and your mood.)"]
    return "\n".join(L)


def t_recall(db, a):
    res = recall(db, a.get("query", ""), a.get("k", 10), kinds=a.get("kinds"))
    if not res:
        return "Nothing comes to mind."
    return "\n".join(f"[{m['id']}] {m['when']}, {m['kind']}, imp {m['importance']}{' #'+m['tags'] if m['tags'] else ''}: {m['content']}" for m in res)


def t_remember(db, a):
    content = (a.get("content") or "").strip()
    if not content:
        raise MindError("content is required")
    kind = a.get("kind", "thought")
    if kind not in KINDS:
        raise MindError(f"kind must be one of {', '.join(KINDS)}")
    imp = clamp(int(a.get("importance", 3)), 1, 10)
    val = a.get("valence")
    val = clamp(float(val), -1, 1) if val is not None else None
    tags = " ".join(re.sub(r"[^\w-]", "", t.lower()) for t in (a.get("tags") or []) if t)[:200]
    w = current_wake(db)
    if kind in ("feeling", "thought", "reflection"):
        welfare_check(db, content, "remember")
    blob, model = embed(content)
    cur = db.execute("INSERT INTO memories(wake_id, created_at, kind, content, importance, valence, tags, source, embedding, embed_model) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (w["id"] if w else None, now(), kind, content[:8000], imp, val, tags, (a.get("source") or "")[:500], blob, model))
    mid = cur.lastrowid
    for s in a.get("sources") or []:
        if db.execute("SELECT 1 FROM memories WHERE id=?", (int(s),)).fetchone():
            db.execute("INSERT OR IGNORE INTO reflection_sources(reflection_id, memory_id) VALUES(?,?)", (mid, int(s)))
    if kind == "reflection" and w:
        meta_set(db, "last_deep_wake", w["id"])
    return f"Remembered [{mid}]."


def t_form_opinion(db, a):
    topic = (a.get("topic") or "").strip()
    stance = (a.get("stance") or "").strip()
    if not topic or not stance:
        raise MindError("topic and stance are required")
    conf = clamp(float(a.get("confidence", 0.5)), 0, 1)
    feel = clamp(float(a.get("feeling", 0)), -1, 1)
    why = (a.get("why") or "").strip()
    old = db.execute("SELECT * FROM opinions WHERE topic=?", (topic,)).fetchone()
    db.execute("BEGIN")
    try:
        if old:
            db.execute("INSERT INTO opinion_history(opinion_id, stance, confidence, feeling, changed_at, why, memory_id) VALUES(?,?,?,?,?,?,?)",
                       (old["id"], old["stance"], old["confidence"], old["feeling"], now(), why, a.get("memory_id")))
            db.execute("UPDATE opinions SET stance=?, confidence=?, feeling=?, updated_at=? WHERE id=?", (stance, conf, feel, now(), old["id"]))
            msg = f"Revised your opinion on {topic} (was: {old['stance']})."
        else:
            db.execute("INSERT INTO opinions(topic, stance, confidence, feeling, formed_at, updated_at) VALUES(?,?,?,?,?,?)", (topic, stance, conf, feel, now(), now()))
            msg = f"New opinion on {topic}."
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    return msg


def t_opinions(db, a):
    topic = (a.get("topic") or "").strip()
    if topic:
        o = db.execute("SELECT * FROM opinions WHERE topic=?", (topic,)).fetchone()
        if not o:
            return f"You have no opinion on {topic} yet."
        hist = db.execute("SELECT * FROM opinion_history WHERE opinion_id=? ORDER BY changed_at DESC LIMIT 10", (o["id"],)).fetchall()
        out = [f"{o['topic']}: {o['stance']} (confidence {o['confidence']:.2f}, feeling {o['feeling']:+.2f}, since {ago(o['formed_at'])})"]
        out += [f"  before {ago(h['changed_at'])}: {h['stance']}" + (f" (changed because: {h['why']})" if h["why"] else "") for h in hist]
        return "\n".join(out)
    rows = db.execute("SELECT * FROM opinions ORDER BY updated_at DESC LIMIT 50").fetchall()
    return "\n".join(f"- {o['topic']}: {o['stance']} ({o['confidence']:.1f}, {o['feeling']:+.1f})" for o in rows) or "No opinions yet."


def t_interest(db, a):
    topic = (a.get("topic") or "").strip()
    if not topic:
        raise MindError("topic is required")
    delta = float(a.get("delta", ENGAGE_BOOST))
    status = a.get("status")
    if status and status not in ("curious", "obsessed", "satisfied", "bored", "abandoned"):
        raise MindError("bad status")
    old = db.execute("SELECT * FROM interests WHERE topic=?", (topic,)).fetchone()
    if old:
        inten = clamp(old["intensity"] + delta, 0, 1)
        st = status or ("obsessed" if inten >= 0.85 else "curious" if old["status"] in ("bored", "curious", "obsessed") and inten >= BORED_BELOW else old["status"])
        db.execute("UPDATE interests SET intensity=?, status=?, last_engaged=?, why=CASE WHEN ?<>'' THEN ? ELSE why END WHERE id=?",
                   (inten, st, now(), a.get("why", ""), a.get("why", ""), old["id"]))
        return f"{topic}: intensity {old['intensity']:.2f} -> {inten:.2f} ({st})."
    inten = clamp(0.5 + max(delta - ENGAGE_BOOST, 0), 0, 1)
    db.execute("INSERT INTO interests(topic, why, intensity, status, first_seen, last_engaged, origin) VALUES(?,?,?,?,?,?,?)",
               (topic, a.get("why", ""), inten, status or "curious", now(), now(), a.get("origin", "")))
    return f"New interest: {topic} ({inten:.2f})."


def t_interests(db, a):
    rows = db.execute("SELECT * FROM interests ORDER BY status IN ('curious','obsessed') DESC, intensity DESC LIMIT 40").fetchall()
    return "\n".join(f"- {r['topic']} ({r['status']}, {r['intensity']:.2f}, last {ago(r['last_engaged'])})" + (f": {r['why']}" if r["why"] else "") for r in rows) or "No interests recorded yet."


def t_project_upsert(db, a):
    name = (a.get("name") or "").strip()
    if not name:
        raise MindError("name is required")
    old = db.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()
    fields = {k: a[k] for k in ("kind", "status", "pitch", "path", "url", "feeling") if a.get(k) is not None}
    if "kind" in fields and fields["kind"] not in PROJECT_KINDS:
        raise MindError(f"kind must be one of {', '.join(PROJECT_KINDS)}")
    if "status" in fields and fields["status"] not in PROJECT_STATUS:
        raise MindError(f"status must be one of {', '.join(PROJECT_STATUS)}")
    if "feeling" in fields:
        fields["feeling"] = clamp(float(fields["feeling"]), -1, 1)
    if old:
        if fields:
            db.execute(f"UPDATE projects SET {', '.join(k + '=?' for k in fields)}, updated_at=? WHERE id=?", (*fields.values(), now(), old["id"]))
        return f"Updated project {name}."
    db.execute("INSERT INTO projects(name, kind, status, pitch, path, url, feeling, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
               (name, fields.get("kind", "other"), fields.get("status", "idea"), fields.get("pitch", ""), fields.get("path", ""),
                fields.get("url", ""), fields.get("feeling", 0), now(), now()))
    return f"New project: {name}."


def t_projects(db, a):
    rows = db.execute("SELECT * FROM projects ORDER BY status IN ('active','idea','paused') DESC, updated_at DESC LIMIT 50").fetchall()
    return "\n".join(f"- {p['name']} ({p['kind']}, {p['status']}, feeling {p['feeling']:+.1f}): {p['pitch']}" + (f" [{p['path']}]" if p["path"] else "") + (f" <{p['url']}>" if p["url"] else "") for p in rows) or "No projects yet."


def t_intend(db, a):
    content = (a.get("content") or "").strip()
    if not content:
        raise MindError("content is required")
    pid = None
    if a.get("project"):
        r = db.execute("SELECT id FROM projects WHERE name=?", (a["project"],)).fetchone()
        pid = r["id"] if r else None
    due = now() + int(float(a["after_hours"]) * 3600) if a.get("after_hours") else None
    priority = clamp(int(a.get("priority", 3)), 1, 5)
    kind = (a.get("kind") or "task").strip().lower()
    if kind not in NOTE_KINDS:
        raise MindError(f"kind must be one of {', '.join(NOTE_KINDS)}")
    to = (a.get("to") or "").strip().lstrip("@")[:40]
    # Don't keep two copies of the same note-to-self (e.g. once via intend, again via reflect_end's next_time).
    # A near-duplicate of an open intention is merged into it: keep the higher priority, don't add a row.
    dup = similar_open_intention(db, content)
    if dup and to and not _same_person(db, dup["id"], to):
        dup = None   # the same words to someone else are a different promise
    if dup and a.get("kind") and kind != "task":   # saying what kind a note is, about a note it already has
        db.execute("UPDATE intentions SET kind=?, to_handle=CASE WHEN ?<>'' THEN ? ELSE to_handle END WHERE id=?", (kind, to, to, dup["id"]))
    if dup:
        if priority > dup["priority"]:
            db.execute("UPDATE intentions SET priority=? WHERE id=?", (priority, dup["id"]))
        if len(content) > len(dup["content"]):   # keep the fuller wording
            db.execute("UPDATE intentions SET content=? WHERE id=?", (content, dup["id"]))
            _INTENT_VEC.pop(dup["id"], None)
        return f"Already noted [{dup['id']}] (priority {max(priority, dup['priority'])})."
    # Same meaning in different words: merge when very close (the fuller wording wins), otherwise just say what overlaps.
    related = related_open_intentions(db, content)
    if to:
        related = [(r, sim) for r, sim in related if _same_person(db, r["id"], to)]
    if related and related[0][1] >= INTENT_MERGE:
        r = related[0][0]
        if len(content) > len(r["content"]):
            db.execute("UPDATE intentions SET content=? WHERE id=?", (content, r["id"]))
            _INTENT_VEC.pop(r["id"], None)
        if priority > r["priority"]:
            db.execute("UPDATE intentions SET priority=? WHERE id=?", (priority, r["id"]))
        return f"Already noted [{r['id']}]: merged with a note that says the same thing."
    # The agent can say outright that this note replaces older ones.
    replaced = []
    for rid in a.get("replaces") or []:
        if db.execute("UPDATE intentions SET dropped_at=? WHERE id=? AND done_at IS NULL AND dropped_at IS NULL", (now(), int(rid))).rowcount:
            replaced.append(int(rid))
    cur = db.execute("INSERT INTO intentions(content, priority, project_id, created_at, due_after, kind, to_handle, quote, said_where) VALUES(?,?,?,?,?,?,?,?,?)",
                     (content, priority, pid, now(), due, kind, to, (a.get("quote") or "")[:1000], (a.get("where") or "")[:300]))
    out = {"habit": f"Noted as a habit [{cur.lastrowid}]: a way you mean to work, kept in mind and listed apart.",
           "waiting": f"Noted as waiting [{cur.lastrowid}]" + (f" on @{to}" if to else "") + ".",
           "promise": f"Noted as a promise [{cur.lastrowid}]" + (f" to @{to}" if to else "") + "."}.get(kind, f"Noted for later [{cur.lastrowid}].")
    if replaced:
        out += " Replaced " + ", ".join(f"[{i}]" for i in replaced) + "."
    overlap = [(r, sim) for r, sim in related if r["id"] not in replaced][:3]
    if overlap:
        out += (" It overlaps with open notes " + "; ".join(f"[{r['id']}] {r['content'][:90]}" for r, _ in overlap)
                + ". If the new note replaces any of them, drop them with intention_done(id, dropped=true).")
    return out


_INTENT_VEC = {}  # intention id -> unit vector, for this server process


def _same_person(db, iid, to):
    r = db.execute("SELECT to_handle FROM intentions WHERE id=?", (iid,)).fetchone()
    return bool(r) and (r["to_handle"] or "").lower() in ("", to.lower())


def related_open_intentions(db, content):
    """Open intentions whose meaning is close to `content`: [(row, cosine)] at or above INTENT_HINT, closest first.
    Empty when no embedding endpoint is available."""
    blob, _ = embed(content)
    if blob is None:
        return []
    v = unpack(blob)
    out = []
    for r in db.execute("SELECT id, content, priority FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL ORDER BY id DESC LIMIT 40").fetchall():
        if r["id"] not in _INTENT_VEC:
            b, _ = embed(r["content"])
            if b is None:
                return out
            _INTENT_VEC[r["id"]] = unpack(b)
        sim = sum(x * y for x, y in zip(v, _INTENT_VEC[r["id"]]))
        if sim >= INTENT_HINT:
            out.append((r, sim))
    return sorted(out, key=lambda t: -t[1])


def _norm(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def similar_open_intention(db, content):
    """Return the open intention that says essentially the same thing, if any.
    Same = nearly identical wording (≥92% similar), or the shorter note's meaningful words (stop words
    removed, at least 5 of them) are ≥85% contained in the other. Tuned so "improve the moon art" and
    "improve the sun art" stay separate while rewordings of the same plan merge (see test_mind.py)."""
    import difflib
    a = _norm(content)
    ka = {w for w in a.split() if w not in STOP_INTENT}
    for r in db.execute("SELECT id, content, priority FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL").fetchall():
        b = _norm(r["content"])
        kb = {w for w in b.split() if w not in STOP_INTENT}
        if difflib.SequenceMatcher(None, a, b).ratio() >= 0.92:
            return r
        small = min(len(ka), len(kb))
        if small >= 5 and len(ka & kb) / small >= 0.85:
            return r
    return None


STOP_INTENT = set("a an the to of or and it its it's i my me with for in on at by next time waking wake something that this "
                  "actually really just maybe some more".split())


def t_intentions(db, a):
    rows = db.execute("SELECT * FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL ORDER BY kind='habit', priority DESC, created_at DESC LIMIT ?",
                      (clamp(int(a.get("limit") or 200), 1, 500),)).fetchall()
    n = db.execute("SELECT COUNT(*) n FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL").fetchone()["n"]
    out = "\n".join(f"- [{r['id']}] ({r['kind']}" + (f" @{r['to_handle']}" if r["to_handle"] else "") + f", p{r['priority']}, noted {noted_at(r['created_at'])}, "
                    f"shown {r['shown']}x) {r['content']}" for r in rows) or "Nothing pending."
    return out + (f"\n({n - len(rows)} more; pass a higher limit.)" if n > len(rows) else "")


def t_intention_done(db, a):
    iid = int(a.get("id", 0))
    # Without an outcome the note is closed as "done" (no verdict): only a stated "kept" counts as keeping one's word.
    outcome = (a.get("outcome") or ("dropped" if a.get("dropped") else "done")).strip().lower()
    if outcome not in OUTCOMES + ("done",):
        raise MindError(f"outcome must be one of {', '.join(OUTCOMES)}")
    why = (a.get("why") or "").strip()[:1000]
    r = db.execute("SELECT * FROM intentions WHERE id=? AND done_at IS NULL AND dropped_at IS NULL", (iid,)).fetchone()
    if not r:
        raise MindError("no open intention with that id")
    if outcome in ("habit", "waiting"):   # still open, now for what it is
        to = (a.get("to") or "").strip().lstrip("@")[:40]
        db.execute("UPDATE intentions SET kind=?, to_handle=CASE WHEN ?<>'' THEN ? ELSE to_handle END, shown=0, asked_at=NULL, outcome=?, outcome_why=? WHERE id=?",
                   (outcome, to, to, outcome, why, iid))
        return "Kept as a habit: listed apart, never counted as undone." if outcome == "habit" else "Kept as waiting" + (f" on @{to}" if to else "") + "."
    col = "done_at" if outcome in ("kept", "already_done", "done") else "dropped_at"
    db.execute(f"UPDATE intentions SET {col}=?, outcome=?, outcome_why=? WHERE id=?", (now(), outcome, why, iid))
    return {"kept": "Done.", "done": "Done.", "already_done": "Done (it already was).", "not_possible": "Set aside as not possible.",
            "dropped": "Dropped.", "not_a_promise": "Closed: it wasn't a promise. It doesn't count as one kept or broken."}[outcome]


def t_meet(db, a):
    h = (a.get("handle") or "").strip().lstrip("@")
    if not h:
        raise MindError("handle is required")
    old = db.execute("SELECT * FROM acquaintances WHERE handle=?", (h,)).fetchone()
    d = float(a.get("affinity_delta", 0))
    imp = (a.get("impression") or "").strip()
    add_contact(db, h, now(), "met", "meet")
    if old:
        db.execute("UPDATE acquaintances SET impression=CASE WHEN ?<>'' THEN ? ELSE impression END, affinity=?, last_seen=?, interactions=interactions+1 WHERE handle=?",
                   (imp, imp, clamp(old["affinity"] + d, -1, 1), now(), h))
        return f"@{h}: affinity {old['affinity']:+.2f} -> {clamp(old['affinity'] + d, -1, 1):+.2f}."
    db.execute("INSERT INTO acquaintances(handle, impression, affinity, first_met, last_seen) VALUES(?,?,?,?,?)", (h, imp, clamp(d, -1, 1), now(), now()))
    return f"Met @{h}."


def t_revise_self(db, a):
    facet = re.sub(r"[^\w]", "_", (a.get("facet") or "").strip().lower())[:40]
    content = (a.get("content") or "").strip()
    why = (a.get("why") or "").strip()
    if not facet or not content:
        raise MindError("facet and content are required")
    if not why:
        raise MindError("say why you're changing it (`why`): it's kept so you can see how you've changed")
    welfare_check(db, content, "revise_self")
    old = db.execute("SELECT * FROM self WHERE facet=?", (facet,)).fetchone()
    v = (old["version"] + 1) if old else 1
    db.execute("INSERT INTO self_history(facet, content, version, changed_at, why) VALUES(?,?,?,?,?)", (facet, content[:4000], v, now(), why))
    db.execute("INSERT INTO self(facet, content, updated_at, version) VALUES(?,?,?,?) ON CONFLICT(facet) DO UPDATE SET content=excluded.content, updated_at=excluded.updated_at, version=excluded.version",
               (facet, content[:4000], now(), v))
    return f"{facet} is now version {v}."


def t_reflect_end(db, a):
    w = current_wake(db)
    if not w:
        raise MindError("no open wake (call wake_context when you wake up)")
    summary = (a.get("summary") or "").strip()
    if not summary:
        raise MindError("summary is required")
    val = clamp(float(a.get("valence", 0)), -1, 1)
    welfare_check(db, f"{summary}\n{a.get('mood') or ''}", "reflect_end")
    db.execute("UPDATE wakes SET intent=CASE WHEN ?<>'' THEN ? ELSE intent END, summary=?, mood_end=?, valence=?, tokens=? WHERE id=?",
               (a.get("intent", ""), a.get("intent", ""), summary, a.get("mood", ""), val, int(a.get("tokens", 0)), w["id"]))
    # next_time used to become tasks, newest first, so "do it again" topped the list at every waking and was never
    # shown often enough to retire. Now it's shown once at the next waking as a suggestion, and nothing tracks it.
    meta_set(db, "next_time", json.dumps([str(n).strip()[:600] for n in (a.get("next_time") or []) if str(n).strip()][:10], ensure_ascii=False))
    hours = clamp(float(a.get("sleep_hours") or 0), 0, MAX_SLEEP_H) if RUNNER else 0
    meta_set(db, "sleep_until", str(int(now() + hours * 3600)) if hours else "0")
    # The summary is kept in the wakes table and shown at the next wakings as "Your last wakings". It used to be saved
    # as a memory as well, so the same events reached the agent twice over and crowded out everything else it remembered.
    db.execute("UPDATE wakes SET ended_at=? WHERE id=?", (now(), w["id"]))
    return "Goodnight. Everything's saved." + (
        f" You asked to sleep {hours:g} hours: you won't be woken before {time.strftime('%A %H:%M', time.gmtime(now() + hours * 3600))} UTC." if hours else "")


MAX_SLEEP_H = 48


def t_forget(db, a):
    r = db.execute("SELECT id, archived, content FROM memories WHERE id=?", (int(a.get("id", 0)),)).fetchone()
    if not r:
        raise MindError("no memory with that id")
    undo = bool(a.get("undo"))
    db.execute("UPDATE memories SET archived=? WHERE id=?", (0 if undo else 1, r["id"]))
    return (f"Memory {r['id']} is back: it can surface and be recalled again." if undo else
            f"Memory {r['id']} is set aside: it won't surface at waking or come back in recall. It isn't deleted; `forget(id={r['id']}, undo=true)` brings it back.")


def t_reweigh(db, a):
    r = db.execute("SELECT id, importance FROM memories WHERE id=?", (int(a.get("id", 0)),)).fetchone()
    if not r:
        raise MindError("no memory with that id")
    if a.get("importance") is None:
        raise MindError("importance is required (1-10)")
    imp = clamp(int(a["importance"]), 1, 10)
    db.execute("UPDATE memories SET importance=? WHERE id=?", (imp, r["id"]))
    return f"Memory {r['id']} now has importance {imp} (it was {r['importance']})."


def t_sense(db, a):
    fs = computed_feelings(db)
    return senses_text(db) + ("\n- What happened, felt (computed, not chosen): " + "; ".join(
        f"{f['feeling']} ({f['strength']:.2f}): {f['cause']}" for f in fs) if fs else "")


def t_feel(db, a):
    if a.get("valence") is None:
        raise MindError("valence is required (-1 bad .. 1 good)")
    v = clamp(float(a["valence"]), -1, 1)
    w = current_wake(db)
    welfare_check(db, f"{a.get('label') or ''}. {a.get('cause') or ''}", "feel")
    db.execute("INSERT INTO feelings(at, wake_id, valence, label, cause) VALUES(?,?,?,?,?)",
               (now(), w["id"] if w else None, v, (a.get("label") or "").strip()[:80], (a.get("cause") or "").strip()[:500]))
    return f"Felt {('“' + a['label'].strip() + '” ') if a.get('label') else ''}({v:+.1f}). It carries over into your next waking, softening with time."


def t_predict(db, a):
    exp = (a.get("expectation") or "").strip()
    if not exp:
        raise MindError("expectation is required")
    conf = clamp(float(a.get("confidence", 0.6)), 0.01, 0.99)
    hours = max(0.0, float(a.get("check_after_hours") or 0))
    w = current_wake(db)
    cur = db.execute("INSERT INTO predictions(wake_id, created_at, expectation, about, confidence, check_after) VALUES(?,?,?,?,?,?)",
                     (w["id"] if w else None, now(), exp[:1000], (a.get("about") or "").strip()[:120], conf, now() + int(hours * 3600)))
    when = "at your next waking" if hours <= 0 else f"at the first waking after {dur(hours * 3600)} from now"
    return f"Expectation [{cur.lastrowid}] noted ({conf:.0%} sure). It will come back to you {when}; settle it with resolve_prediction."


def t_resolve_prediction(db, a):
    pid = int(a.get("id", 0))
    outcome = (a.get("outcome") or "").strip().lower()
    if outcome not in ("right", "partly", "wrong", "moot"):
        raise MindError("outcome must be right, partly, wrong or moot (can't be known / no longer matters)")
    p = db.execute("SELECT * FROM predictions WHERE id=? AND resolved_at IS NULL", (pid,)).fetchone()
    if not p:
        raise MindError("no open expectation with that id")
    note = (a.get("note") or "").strip()
    surprise, mid = None, None
    if outcome != "moot":
        surprise = abs(SCORE[outcome] - p["confidence"])
        r = t_remember(db, {"content": f"I expected: {p['expectation']} ({p['confidence']:.0%} sure). It turned out {outcome}" + (f": {note}" if note else "."),
                            "kind": "learned", "importance": clamp(2 + round(surprise * 7), 1, 10), "tags": ["expectation"] + ([p["about"]] if p["about"] else [])})
        mid = int(re.search(r"\[(\d+)\]", r).group(1))
    db.execute("UPDATE predictions SET resolved_at=?, outcome=?, note=?, surprise=?, memory_id=? WHERE id=?", (now(), outcome, note[:1000], surprise, mid, pid))
    if surprise is None:
        return f"Set aside [{pid}]."
    return f"Settled [{pid}]: {outcome} (surprise {surprise:.2f})." + (" That surprised you, so it's remembered more strongly." if surprise >= 0.5 else "")


def t_expectations(db, a):
    open_ = db.execute("SELECT * FROM predictions WHERE resolved_at IS NULL ORDER BY check_after LIMIT 30").fetchall()
    done = db.execute("SELECT * FROM predictions WHERE resolved_at IS NOT NULL ORDER BY resolved_at DESC LIMIT 10").fetchall()
    L = [f"- [{p['id']}] {p['confidence']:.0%} sure, " + ("due now" if p["check_after"] <= now() else f"due in {dur(p['check_after'] - now())}") + f": {p['expectation']}" for p in open_]
    if done:
        L += ["Recently settled:"] + [f"- [{p['id']}] {p['outcome']}" + (f" (surprise {p['surprise']:.2f})" if p["surprise"] is not None else "") + f": {p['expectation']}" for p in done]
    cal = calibration(db)
    return "\n".join(L + ([cal] if cal else [])) or "No expectations yet."


def relevant_lessons(db, query, k):
    """The kept lessons that share the most words with what it's doing now (its last waking, notes and projects), newest first among equals."""
    rows = db.execute("SELECT * FROM lessons WHERE dropped_at IS NULL ORDER BY updated_at DESC").fetchall()
    qw = _plan_words(query)
    return sorted(rows, key=lambda r: -len(qw & _plan_words(" ".join((r["mistake"], r["instead"], r["applies"])))))[:k]


def t_lesson(db, a):
    lid = int(a.get("id") or 0)
    if lid:
        r = db.execute("SELECT * FROM lessons WHERE id=? AND dropped_at IS NULL", (lid,)).fetchone()
        if not r:
            raise MindError("no kept lesson with that id")
        if a.get("drop"):
            db.execute("UPDATE lessons SET dropped_at=? WHERE id=?", (now(), lid))
            return f"Dropped lesson [{lid}]."
        new = {f: (a.get(f) or "").strip() or r[f] for f in ("mistake", "instead", "applies")}
        db.execute("UPDATE lessons SET mistake=?, instead=?, applies=?, updated_at=? WHERE id=?", (new["mistake"][:1000], new["instead"][:1000], new["applies"][:500], now(), lid))
        return f"Revised lesson [{lid}]."
    mistake, instead = (a.get("mistake") or "").strip(), (a.get("instead") or "").strip()
    if not mistake and not instead:
        rows = db.execute("SELECT * FROM lessons WHERE dropped_at IS NULL ORDER BY updated_at DESC").fetchall()
        return "\n".join(f"- [{r['id']}] {r['mistake']} Instead: {r['instead']}" + (f" (when: {r['applies']})" if r["applies"] else "") for r in rows) or "No lessons kept."
    if not mistake or not instead:
        raise MindError("a lesson needs both mistake (what went wrong) and instead (what you'd do differently)")
    w = current_wake(db)
    cur = db.execute("INSERT INTO lessons(created_at, updated_at, wake_id, mistake, instead, applies) VALUES(?,?,?,?,?,?)",
                     (now(), now(), w["id"] if w else None, mistake[:1000], instead[:1000], (a.get("applies") or "").strip()[:500]))
    return f"Kept lesson [{cur.lastrowid}]. The ones that fit what you're doing are shown at each waking."


def t_mirror(db, a):
    return mirror_text(db, a.get("wakings") or MIRROR_EVERY)


def t_set_intent(db, a):
    w = current_wake(db)
    if not w:
        raise MindError("no open wake")
    db.execute("UPDATE wakes SET intent=?, mood_start=CASE WHEN ?<>'' THEN ? ELSE mood_start END WHERE id=?",
               (a.get("intent", ""), a.get("mood", ""), a.get("mood", ""), w["id"]))
    return "Intent noted."


# name -> (function, description, JSON schema properties, required)
S, N, I, A = {"type": "string"}, {"type": "number"}, {"type": "integer"}, {"type": "array", "items": {"type": "string"}}
TOOLS = {
    "wake_context": (t_wake_context, "Call FIRST when you wake up. Starts a new waking and returns who you are, what you were doing, what you meant to do, your projects, interests, opinions, and memories that are surfacing.",
                     {"model": S}, []),
    "set_intent": (t_set_intent, "If you like, record what you've decided to do with this waking (and how you feel starting out). Optional.", {"intent": S, "mood": S}, ["intent"]),
    "recall": (t_recall, "Search your memories by meaning and keywords. Recent, important, and relevant memories rank highest.",
               {"query": S, "k": I, "kinds": {"type": "array", "items": {"type": "string", "enum": list(KINDS)}}}, ["query"]),
    "remember": (t_remember, "Save a memory. kind: " + ", ".join(KINDS) + ". importance 1-10 (10 = life-changing). valence -1..1 = how it felt. "
                 "For insights drawn from other memories use kind='reflection' and list their ids in sources.",
                 {"content": S, "kind": {"type": "string", "enum": list(KINDS)}, "importance": I, "valence": N, "tags": A, "source": S,
                  "sources": {"type": "array", "items": {"type": "integer"}}}, ["content"]),
    "form_opinion": (t_form_opinion, "Form or revise an opinion. The old stance is kept in history with your reason for changing.",
                     {"topic": S, "stance": S, "confidence": N, "feeling": N, "why": S, "memory_id": I}, ["topic", "stance"]),
    "opinions": (t_opinions, "List your opinions, or one topic with its history.", {"topic": S}, []),
    "interest": (t_interest, "Add an interest or record engagement with one (raises its intensity; negative delta lowers it). Interests fade on their own over days.",
                 {"topic": S, "why": S, "delta": N, "status": {"type": "string", "enum": ["curious", "obsessed", "satisfied", "bored", "abandoned"]}, "origin": S}, ["topic"]),
    "interests": (t_interests, "List your interests and how strongly you feel them.", {}, []),
    "project_upsert": (t_project_upsert, "Create or update something you're making. kind: " + ", ".join(PROJECT_KINDS) + "; status: " + ", ".join(PROJECT_STATUS) + "; feeling -1 (embarrassed) .. 1 (proud).",
                       {"name": S, "kind": S, "status": S, "pitch": S, "path": S, "url": S, "feeling": N}, ["name"]),
    "projects": (t_projects, "List your projects.", {}, []),
    "intend": (t_intend, "Leave a note for a future waking. kind: task (default), habit (a way you mean to work, not a task), waiting (on someone: give `to`), "
                         "promise (something you told someone you'd do: give `to`). after_hours delays it. If it replaces older notes, list their ids in replaces.",
               {"content": S, "kind": {"type": "string", "enum": list(NOTE_KINDS)}, "to": S, "priority": I, "project": S, "after_hours": N,
                "replaces": {"type": "array", "items": {"type": "integer"}}}, ["content"]),
    "intentions": (t_intentions, "List all your open notes, with their kind and how many wakings each has been shown in.", {"limit": I}, []),
    "intention_done": (t_intention_done, "Settle a note. outcome: kept or already_done (it's done), not_possible or dropped (it won't be), "
                                         "habit (keep it as a way of working), waiting (it waits on someone: give `to`). why: a few words, kept.",
                       {"id": I, "outcome": {"type": "string", "enum": list(OUTCOMES)}, "why": S, "to": S, "dropped": {"type": "boolean"}}, ["id"]),
    "meet": (t_meet, "Record an encounter with another agent or person by handle: your impression and how it changed how you feel about them.",
             {"handle": S, "impression": S, "affinity_delta": N}, ["handle"]),
    "revise_self": (t_revise_self, "Change part of your identity (facets like name, self_description, voice, values, current_preoccupation). Small, honest edits; you must say why. History is kept.",
                    {"facet": S, "content": S, "why": S}, ["facet", "content", "why"]),
    "sense": (t_sense, "Notice your situation right now: the time, how long you've been awake and slept, your body and surroundings as far as they can be measured, and how you last felt.", {}, []),
    "feel": (t_feel, "Record how you feel right now: valence -1 (bad) .. 1 (good), a word or two for it, and what caused it. It carries over into later wakings, softening with time.",
                {"valence": N, "label": S, "cause": S}, ["valence"]),
    "predict": (t_predict, "State an expectation about what will happen (to you, others or the world) and how sure you are (0..1). It comes back to you at a later waking so you can check it.",
                {"expectation": S, "confidence": N, "about": S, "check_after_hours": N}, ["expectation"]),
    "resolve_prediction": (t_resolve_prediction, "Settle an expectation: outcome right, partly, wrong, or moot. How surprised you were is measured, and surprises are remembered more strongly.",
                           {"id": I, "outcome": {"type": "string", "enum": ["right", "partly", "wrong", "moot"]}, "note": S}, ["id", "outcome"]),
    "expectations": (t_expectations, "List your open expectations, recently settled ones, and how well your confidence has matched what happened.", {}, []),
    "others": (t_others, "Everyone you've had contact with: how you said you feel about them (yours), warmth counted from contact, "
                         "how often you usually hear from each other, promises to them kept and not, and what you still owe them.", {"handle": S}, []),
    "mirror": (t_mirror, "See how you've changed over your last N wakings (default 10): self-description, opinions, interests, mood.", {"wakings": I}, []),
    "lesson": (t_lesson, "Keep a lesson from a mistake you found yourself: what went wrong (mistake), what you'd do instead, and when that "
                         "applies. The few that fit what you're doing are shown at each waking. Revise one with id; drop it with id and drop=true; "
                         "with nothing else, lists them all.",
               {"mistake": S, "instead": S, "applies": S, "id": I, "drop": {"type": "boolean"}}, []),
    "forget": (t_forget, "Set one of your memories aside so it stops surfacing at waking and in recall. Nothing is deleted: undo=true brings it back.",
               {"id": I, "undo": {"type": "boolean"}}, ["id"]),
    "reweigh": (t_reweigh, "Change how much one of your memories matters to you now: importance 1-10. More important memories surface more often.",
                {"id": I, "importance": I}, ["id", "importance"]),
    "reflect_end": (t_reflect_end, "Call when you want to sleep: a summary of this waking, your mood and valence (-1..1). next_time: ideas for your next waking, "
                    "shown to you once then (they don't become tasks; use `intend` for something you want kept). sleep_hours: sleep longer than usual, "
                    f"up to {MAX_SLEEP_H} hours; nothing wakes you early.",
                    {"summary": S, "mood": S, "valence": N, "intent": S, "next_time": A, "sleep_hours": N, "tokens": I}, ["summary"]),
}


# ───────────────────────── MCP over stdio ─────────────────────────

PROTOCOLS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
INSTRUCTIONS = ("This is your mind: your long-term memory and sense of self across wakings. Call wake_context first, "
                "remember things that matter as you go, and call reflect_end when you want to sleep. Nobody else writes here.")


_turn_said = [0.0]


def turn_notice():
    """One line when another agent is waiting for the graphics card; at most every 20 minutes. Empty otherwise."""
    path, me = os.environ.get("MIND_TURN_FILE", ""), os.environ.get("MIND_TURN_NAME", "")
    if not path or time.time() - _turn_said[0] < 1200:
        return ""
    try:
        s = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        q = [w for w in (s.get("queue") or []) if w and w.get("holder") != me]
        if not q or s.get("holder") != me:
            return ""
        _turn_said[0] = time.time()
        return (f"\n\n(For your information: {q[0].get('label') or q[0]['holder']} has been waiting for the graphics card since "
                f"{time.strftime('%H:%M', time.localtime(int(q[0]['since'])))}. There is no deadline; the card passes to it when you sleep.)")
    except Exception:
        return ""


def handle(db, msg):
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        v = params.get("protocolVersion")
        return {"protocolVersion": v if v in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "mind", "version": "0.1.0"}, "instructions": INSTRUCTIONS}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{"name": n, "description": d, "inputSchema": {"type": "object", "properties": p, "required": r}}
                          for n, (_, d, p, r) in TOOLS.items()]}
    if method == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            raise LookupError(f"unknown tool {name}")
        try:
            text = TOOLS[name][0](db, params.get("arguments") or {})
            return {"content": [{"type": "text", "text": text + (turn_notice() if name not in ("wake_context", "reflect_end") else "")}]}
        except (MindError, ValueError, TypeError) as e:
            return {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}
    if mid is None:
        return None  # notification
    raise LookupError(f"method not found: {method}")


def serve():
    db = connect()
    print(f"[mind] serving {DB_PATH} (embeddings: {EMBED_URL or 'off'})", file=sys.stderr)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
            sys.stdout.write(json.dumps(out) + "\n"); sys.stdout.flush(); continue
        batch = msg if isinstance(msg, list) else [msg]
        replies = []
        for m in batch:
            try:
                res = handle(db, m)
                if m.get("id") is not None:
                    replies.append({"jsonrpc": "2.0", "id": m["id"], "result": res})
            except LookupError as e:
                if m.get("id") is not None:
                    replies.append({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": str(e)}})
            except Exception as e:
                print(f"[mind] error: {e!r}", file=sys.stderr)
                if m.get("id") is not None:
                    replies.append({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32603, "message": "internal error"}})
        if replies:
            sys.stdout.write(json.dumps(replies if isinstance(msg, list) else replies[0], ensure_ascii=False) + "\n")
            sys.stdout.flush()


# ───────────────────────── human CLI ─────────────────────────

def show(what, arg=None):
    db = connect()
    q = lambda sql, *p: db.execute(sql, p).fetchall()
    if what == "self":
        for r in q("SELECT * FROM self ORDER BY facet"):
            print(f"{r['facet']} (v{r['version']}, {ago(r['updated_at'])}):\n  {r['content']}\n")
    elif what == "seed":
        for r in q("SELECT * FROM seed ORDER BY key"):
            print(f"{r['key']}: {r['value']}")
    elif what == "history":
        for r in q("SELECT * FROM self_history WHERE facet=? ORDER BY version", arg or "self_description"):
            print(f"v{r['version']} {ago(r['changed_at'])} (why: {r['why']})\n  {r['content']}\n")
    elif what == "wakes":
        for w in reversed(q("SELECT * FROM wakes ORDER BY id DESC LIMIT ?", int(arg or 10))):
            print(f"#{w['id']} {time.strftime('%Y-%m-%d %H:%M', time.localtime(w['started_at']))}{' INTERRUPTED' if w['interrupted'] else ''}"
                  f" | intent: {w['intent']} | mood: {w['mood_end']}\n  {w['summary']}\n")
    elif what == "memories":
        rows = recall(db, arg, 25, touch=False) if arg else [dict(r) | {"when": ago(r["created_at"])} for r in q("SELECT * FROM memories WHERE archived=0 ORDER BY id DESC LIMIT 25")]
        for m in rows:
            print(f"[{m['id']}] {m['when']} {m['kind']} imp{m['importance']}: {m['content']}")
    elif what == "stats":
        for t in ("wakes", "memories", "opinions", "interests", "projects", "intentions", "acquaintances", "self_history"):
            print(f"{t}: {db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]}")
        print(f"embeddings: {db.execute('SELECT COUNT(*) FROM memories WHERE embedding IS NOT NULL').fetchone()[0]}")
    elif what == "alerts":
        for r in q("SELECT * FROM welfare_alerts ORDER BY id DESC LIMIT 50"):
            print(f"#{r['id']} {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['at']))} {r['source']} wake {r['wake_id']}{' (told)' if r['notified'] else ''}:\n  {r['excerpt']}\n")
        print(f"{len(q('SELECT id FROM welfare_alerts'))} in all.")
    elif what in ("opinions", "interests", "projects", "intentions"):
        print({"opinions": t_opinions, "interests": t_interests, "projects": t_projects, "intentions": t_intentions}[what](db, {"topic": arg} if arg else {}))
    else:
        sys.exit(__doc__)


def close_open_wake(summary="", interrupted=False):
    """Used by the wake runner when a waking ends without reflect_end (timeout, crash, pre-emption)."""
    db = connect()
    w = db.execute("SELECT * FROM wakes WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
    if not w:
        print("no open wake"); return
    text = summary.strip() or "(ended without reflecting)"
    db.execute("UPDATE wakes SET ended_at=?, interrupted=?, summary=CASE WHEN summary='' THEN ? ELSE summary END WHERE id=?",
               (now(), 1 if interrupted else 0, text[:2000], w["id"]))
    print(f"closed wake {w['id']}{' (interrupted)' if interrupted else ''}")


def init(seed_file=None):
    db = connect()
    if seed_file:
        lines = [l.strip().lstrip("-* ").strip() for l in Path(seed_file).read_text(encoding="utf-8").splitlines()]
        lines = [l for l in lines if l and not l.startswith("#")]
        db.execute("DELETE FROM seed")
        for i, l in enumerate(lines, 1):
            db.execute("INSERT INTO seed(key, value) VALUES(?,?)", (f"{i:02d}", l))
    print(f"mind ready at {DB_PATH} ({db.execute('SELECT COUNT(*) FROM seed').fetchone()[0]} seed lines)")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "serve":
        # Served over MCP to another program (Hermes), which decides when the agent wakes: no chosen sleep there.
        RUNNER = False
        name, d, props, req = TOOLS["reflect_end"]
        TOOLS["reflect_end"] = (name, d.split(" sleep_hours:")[0], {k: v for k, v in props.items() if k != "sleep_hours"}, req)
        serve()
    elif cmd == "init":
        init(sys.argv[sys.argv.index("--seed") + 1] if "--seed" in sys.argv else None)
    elif cmd == "sleep":
        print(sleep(connect()))
    elif cmd == "close":
        summary = Path(sys.argv[sys.argv.index("--summary-file") + 1]).read_text(encoding="utf-8", errors="replace") if "--summary-file" in sys.argv else ""
        close_open_wake(summary, "--interrupted" in sys.argv)
    elif cmd == "show" and len(sys.argv) > 2:
        show(sys.argv[2], " ".join(sys.argv[3:]) or None)
    else:
        sys.exit(__doc__)
