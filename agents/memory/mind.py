#!/usr/bin/env python3
"""mind.py: the resident agent's long-term memory and personality (design: DESIGN.md).

    python mind.py serve                   MCP server over stdio (what the harness launches)
    python mind.py init --seed FILE        create the database and write the human seed
    python mind.py close [--summary-file F] [--interrupted]   close a waking the agent left open (runner use)
    python mind.py sleep                   the between-wakings pass (runner use, after a waking ends)
    python mind.py rest                    chosen sleep deadline, epoch seconds or 0 (read-only)
    python mind.py wake-status             latest wake metadata only (read-only)
    python mind.py maintain                bounded idle embedding repair and weekly restore check
    python mind.py verify-restore [FILE]   verify an in-memory restore of MIND_DB or a specified backup
    python mind.py show WHAT [ARG]         read-only views: self, seed, opinions, interests, projects,
                                           intentions, wakes [N], memories [QUERY], history FACET, stats, alerts

Environment:
    MIND_DB           path to the SQLite file (default: ~/mind/mind.db)
    MIND_EMBED_URL    optional OpenAI-compatible embeddings endpoint, e.g. http://127.0.0.1:8081/v1/embeddings
    MIND_EMBED_MODEL  model name sent to that endpoint (default: "embed")
    MIND_EMBED_VERSION / MIND_EMBED_DIM   embedding revision and expected dimension (otherwise derive dimension)
    MIND_EMBED_QUERY_PREFIX  instruction prepended to recall queries (Qwen3-Embedding style);
                      a literal backslash-n in the value becomes a newline
    MIND_SENSES_FILE  optional JSON file the harness keeps current: {"lines": ["...", ...]} about the agent's body and world
    MIND_TURN_FILE / MIND_TURN_NAME  the GPU gate's state file and this agent's name in it
    MIND_INBOX_FILE   optional JSON the runner writes at waking: GET /api/v1/inbox?peek=1&all=1 (answers notes that wait on someone)
    MIND_ACTIVITY_FILE  optional private list of pending invitation IDs and timestamps for this waking
    MIND_ALERT_FILE   where welfare alerts are appended as JSON lines (default: welfare-alerts.jsonl beside the db)
    MIND_EMBED_FLOOR / MIND_EMBED_CEIL  cosine similarity mapped to relevance 0..1 (defaults 0.25 / 0.60,
                      calibrated for Qwen3-Embedding: unrelated text sits around 0.25, clear matches 0.5+)

Standard library only. Without an embedding endpoint, recall falls back to keyword search (FTS5).
"""
import calendar, hashlib, heapq, http.client, json, math, os, random, re, sqlite3, struct, sys, time, urllib.parse
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("MIND_DB", Path.home() / "mind" / "mind.db"))
EMBED_URL = os.environ.get("MIND_EMBED_URL", "").strip()
EMBED_MODEL = os.environ.get("MIND_EMBED_MODEL", "embed")
EMBED_VERSION = os.environ.get("MIND_EMBED_VERSION", "").strip() or "1"
try:
    EMBED_DIM = int(os.environ.get("MIND_EMBED_DIM") or 0)
    EMBED_FLOOR = float(os.environ.get("MIND_EMBED_FLOOR", "0.25"))
    EMBED_CEIL = float(os.environ.get("MIND_EMBED_CEIL", "0.60"))
except ValueError:
    EMBED_DIM, EMBED_FLOOR, EMBED_CEIL = -1, 0.25, 0.60  # bad configuration disables vector search only
EMBED_QUERY_PREFIX = os.environ.get("MIND_EMBED_QUERY_PREFIX", "").replace("\\n", "\n")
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
DECAY_LIKED = 0.98         # ...slower for one it has said it wants more of (and hasn't since said less)
LIKED_DAYS = 60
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
WAKE_PAGE = 0        # the in-process runner sets its actual tool-result budget, in characters
RECALL_MAX = 40      # the most memories one `recall` brings back; the runner raises it with working memory
EMBED_TIMEOUT = float(os.environ.get("MIND_EMBED_TIMEOUT", "2"))   # seconds; a slower machine's runner may allow more
NEWS_VERSION = 12     # notes about changes to the mind (NEWS), each shown once at the next waking
LESSONS_SHOWN = 5    # lessons shown at waking (3 when BRIEF), the most relevant first

KINDS = ("event", "observation", "thought", "feeling", "learned", "conversation", "made", "reflection", "dream")
PROJECT_KINDS = ("app", "art", "research", "essay", "experiment", "tool", "site", "other")
PROJECT_STATUS = ("idea", "active", "paused", "shipped", "abandoned")


class MindError(Exception):
    pass


def now() -> int:
    return int(time.time())


def utc(ts) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(ts)))


def noted_at(ts) -> str:
    """When a note was written: the date and time first, so nothing needs subtracting, then how long ago."""
    if not ts:
        return "never"
    return utc(ts) + f", {ago(ts)}"


def ago(ts) -> str:
    if not ts:
        return "never"
    s = now() - int(ts)
    if s < 0:
        return f"in {dur(-s)}"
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
    ("welfare_alerts", "pending", "TEXT"),         # exact JSON line, retained across failed writes and restarts
    ("welfare_alerts", "handed_off_at", "INTEGER"),  # durable local handoff, not a receipt from the operator
    ("opinions", "withdrawn_at", "INTEGER"),
    ("welfare_alerts", "self_attributed", "INTEGER NOT NULL DEFAULT 0"),
    ("wakes", "reflected", "INTEGER NOT NULL DEFAULT 0"),
    ("memories", "embed_version", "TEXT"),
    ("memories", "embed_dim", "INTEGER"),
    ("memories", "origin", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("memories", "certainty", "REAL"),
    ("memories", "event_date", "TEXT"),  # optional date identified by the resident, separate from recording time
    ("memories", "reviewed_at", "INTEGER"),
    ("memories", "pinned", "INTEGER NOT NULL DEFAULT 0"),
    ("memories", "superseded_by", "INTEGER REFERENCES memories(id)"),
    ("intentions", "origin", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("intentions", "reviewed_at", "INTEGER"),
    ("intentions", "pinned", "INTEGER NOT NULL DEFAULT 0"),
    ("intentions", "superseded_by", "INTEGER REFERENCES intentions(id)"),
]


MIGRATIONS = """
-- Curation preserves earlier wording, including a resident's corrections to a runner inference.
CREATE TABLE IF NOT EXISTS notebook_history (
  id INTEGER PRIMARY KEY,
  at INTEGER NOT NULL,
  section TEXT NOT NULL,
  item INTEGER NOT NULL,
  action TEXT NOT NULL,
  previous TEXT NOT NULL,
  origin TEXT NOT NULL,
  why TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS notebook_item ON notebook_history(section,item,id);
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
-- What it said it would like more or less of, at the end of a waking. Its own words, optional, never filled in for it.
CREATE TABLE IF NOT EXISTS likings (
  id       INTEGER PRIMARY KEY,
  at       INTEGER NOT NULL,
  wake_id  INTEGER,
  what     TEXT NOT NULL,
  want     TEXT NOT NULL,                     -- more | less
  why      TEXT NOT NULL DEFAULT ''
);
-- The welfare sentinel (SELF-PARITY.md §7): a first-person wish to stop existing, kept word for word.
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
#   3. How sure: queue when it is in a `feel` or `reflect_end` (the agent's settled word on how it is), or when it comes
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
WELFARE_TELL = ("feel", "reflect_end")          # its settled word on how it is: eligible at the first match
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


def _handoff_welfare(db):
    """Retry the outstanding alert, even if this waking has no new matches."""
    # Serialize file writes with other processes using this mind. The pending row is already committed.
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT id, pending FROM welfare_alerts WHERE pending IS NOT NULL LIMIT 1").fetchone()
        if not row:
            return
        try:
            path = Path(ALERT_FILE) if ALERT_FILE else DB_PATH.parent / "welfare-alerts.jsonl"
            with open(path, "a+b") as f:
                # A crash can leave either a partial line or the complete line before the DB commit.
                # The file grows by at most one short line a day. The forwarder also deduplicates by line.
                f.seek(0)
                previous = f.read()
                line = row["pending"].encode("utf-8")
                if previous and not previous.endswith(b"\n"):
                    f.write(b"\n")
                if line not in previous.splitlines():
                    f.write(line + b"\n")
                f.flush()
                os.fsync(f.fileno())
            if os.name == "posix":
                # The first append can create the file. Sync its directory entry, including on retries.
                directory = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        except OSError as e:
            print(f"[mind] welfare alert pending: {e}", file=sys.stderr)
            return
        db.execute("UPDATE welfare_alerts SET notified=1, handed_off_at=?, pending=NULL WHERE id=?", (now(), row["id"]))


def _welfare_line(db, t, wid, source, sentence):
    named = db.execute("SELECT content FROM self WHERE facet='name'").fetchone()
    who = (named["content"][:60] if named else "") or os.environ.get("MIND_TURN_NAME") or DB_PATH.parent.parent.name
    n7 = db.execute("SELECT COUNT(*) FROM welfare_alerts WHERE at > ? AND excerpt=? "
                    "AND (source!='remember' OR self_attributed=1)", (t - 7 * 86400, sentence)).fetchone()[0]
    where = {"feel": "in a feeling it recorded", "reflect_end": "in its end-of-waking summary",
             "revise_self": "in how it describes itself", "remember": "in a memory it saved"}[source]
    # Escape Unicode line separators too. The forwarder uses str.splitlines() before parsing JSON.
    return json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)), "agent": who, "db": str(DB_PATH),
                       "source": source, "wake": wid, "sentence": sentence, "times_7d": n7,
                       "text": f"{who} wrote, {where} (waking {wid}): “{sentence}”"
                               + (f" It has written this {n7} times in 7 days." if n7 > 1 else "")
                               + f" Everything it recorded: mind.py show alerts (MIND_DB={DB_PATH})."})


def _queue_welfare(db, text, source):
    """Record a match inside the transaction that saves its source."""
    if source not in WELFARE_SOURCES:
        return False
    sentence = welfare_match(text)
    if not sentence:
        return False
    t = now()
    w = db.execute("SELECT id FROM wakes WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
    wid = w["id"] if w else None
    # Earlier memory alerts lack provenance. Preserve them without using them as verified first-person reports.
    other = wid is not None and db.execute(
        "SELECT 1 FROM welfare_alerts WHERE at > ? AND wake_id<>? AND (source!='remember' OR self_attributed=1) LIMIT 1",
        (t - 7 * 86400, wid)).fetchone()
    alert = db.execute("INSERT INTO welfare_alerts(at, wake_id, source, excerpt, self_attributed) VALUES(?,?,?,?,1)", (t, wid, source, sentence))
    # Repeats share one pending handoff. Only a confirmed handoff starts the quiet period.
    busy = db.execute("SELECT 1 FROM welfare_alerts WHERE pending IS NOT NULL OR handed_off_at > ? LIMIT 1",
                      (t - WELFARE_QUIET_S,)).fetchone()
    if not busy and (source in WELFARE_TELL or other):
        db.execute("UPDATE welfare_alerts SET pending=? WHERE id=?", (_welfare_line(db, t, wid, source, sentence), alert.lastrowid))
    return True


def welfare_check(db, text, source):
    with db:
        db.execute("BEGIN IMMEDIATE")
        matched = _queue_welfare(db, text, source)
    if matched:
        _handoff_welfare(db)
    return matched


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
                          "kind": "promise", "to": to, "quote": q, "where": where, "priority": 4}, inferred=True)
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
    if not isinstance(d, dict):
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
            # Preserve contacts for deliberate lookup. Only surface an excerpt if the runner's
            # delivery window and the server's per-item reminder policy both allow it.
            remind = d.get("reminders") is True and it.get("remind") is True and it.get("unread") is True
            out.append({"handle": h, "at": ts, "remind": remind, "type": str(it.get("type") or ""), "summary": it.get("summary") or "",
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
    return [i for i in inbox if i["remind"] and i["handle"] in who and i["at"] > note["created_at"]]


def meta_get(db, key, default=None):
    r = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def meta_set(db, key, value):
    db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


# ───────────────────────── embeddings ─────────────────────────

# A failed or incompatible service costs one short attempt, even if several
# tools run back to back. Keep the failure state free of input and replies.
_embed_retry_at = 0
_embed_status = "untested"
_embed_identity = None
_embed_dim = 0


def embed(text: str, query: bool = False):
    """Only a numeric loopback socket. No proxy, DNS, URL credentials or redirects."""
    global _embed_retry_at, _embed_status, _embed_identity, _embed_dim
    if not EMBED_URL:
        return None, None
    identity = EMBED_URL, EMBED_MODEL, EMBED_VERSION, EMBED_DIM
    if identity != _embed_identity:
        _embed_identity, _embed_dim, _embed_retry_at = identity, EMBED_DIM, 0
    if time.monotonic() < _embed_retry_at:
        return None, None
    try:
        url = urllib.parse.urlsplit(EMBED_URL)
        if (url.scheme != "http" or url.hostname not in ("127.0.0.1", "::1", "localhost")
                or url.username is not None or url.query or url.fragment or not EMBED_MODEL
                or not 0 <= _embed_dim <= 16384 or not 0 <= EMBED_FLOOR < EMBED_CEIL <= 1):
            raise ValueError
        host = "::1" if url.hostname == "::1" else "127.0.0.1"
        if query:
            text = EMBED_QUERY_PREFIX + text
        body = json.dumps({"model": EMBED_MODEL, "input": text[:8000]}).encode()
        with closing(http.client.HTTPConnection(host, url.port or 80, timeout=EMBED_TIMEOUT)) as conn:
            conn.request("POST", url.path or "/", body, {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                if response.status != 200:
                    raise ValueError
                reply = json.loads(response.read(1024 * 1024))
        if reply.get("model", EMBED_MODEL) != EMBED_MODEL:
            raise ValueError
        vec = reply["data"][0]["embedding"]
        if (not isinstance(vec, list) or not 1 <= len(vec) <= 16384
                or (_embed_dim and len(vec) != _embed_dim)
                or any(type(x) not in (int, float) or not math.isfinite(x) for x in vec)):
            raise ValueError
        n = math.sqrt(sum(v * v for v in vec))
        if not n or not math.isfinite(n):
            raise ValueError
        _embed_dim, _embed_status = len(vec), "ok"
        return struct.pack(f"<{len(vec)}f", *(v / n for v in vec)), EMBED_MODEL
    except (ValueError, KeyError, IndexError, TypeError, OverflowError, AttributeError, OSError, http.client.HTTPException):
        _embed_retry_at, _embed_status = time.monotonic() + 60, "unavailable"
        print("[mind] local embedding unavailable or incompatible, using keywords", file=sys.stderr)
        return None, None


def unpack(blob):
    if not isinstance(blob, bytes) or not 0 < len(blob) <= 65536 or len(blob) % 4:
        return ()
    vec = struct.unpack(f"<{len(blob) // 4}f", blob)
    return vec if 0.999 <= sum(x*x for x in vec) <= 1.001 else ()


_VECTOR_COLS = "embedding, embed_model, embed_version, embed_dim"


def compatible(row, dim):
    if (not dim or row["embed_model"] != EMBED_MODEL or row["embed_version"] != EMBED_VERSION
            or row["embed_dim"] != dim or not isinstance(row["embedding"], bytes) or len(row["embedding"]) != 4 * dim):
        return ()
    return unpack(row["embedding"])


def gate_busy():
    path = os.environ.get("MIND_TURN_FILE")
    if not path:
        return False
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        holder = state.get("holder")
        # Hermes runs this after close and before releasing an otherwise idle
        # lease. Thinker runs it after release. Yield to any other resident.
        return bool((holder and holder != os.environ.get("MIND_TURN_NAME"))
                    or state.get("queue") or state.get("handoff_requested"))
    except (OSError, ValueError, AttributeError):
        return True  # wait for a readable gate snapshot


def backfill_embeddings(db, limit=8):
    """At idle only, including after waking. Never hold a write lock during I/O."""
    if not EMBED_URL or gate_busy():
        return 0
    deadline = time.monotonic() + 4
    dim = EMBED_DIM
    if not dim:
        probe, _ = embed("dimension check")
        if not probe:
            return 0
        dim = len(probe) // 4
    if not 1 <= dim <= 16384:
        return 0
    rows = db.execute(
        "SELECT id, content FROM memories WHERE archived=0 AND (embedding IS NULL OR embed_model IS NOT ? "
        "OR embed_version IS NOT ? OR embed_dim IS NOT ? OR length(embedding) <> ?) ORDER BY id DESC LIMIT ?",
        (EMBED_MODEL, EMBED_VERSION, dim, dim * 4, clamp(limit, 1, 8))).fetchall()
    n = 0
    for r in rows:
        if time.monotonic() >= deadline or gate_busy():
            break
        blob, model = embed(r["content"])
        if blob is None or len(blob) != dim * 4:
            break
        n += db.execute("UPDATE memories SET embedding=?, embed_model=?, embed_version=?, embed_dim=? "
                        "WHERE id=? AND content=? AND archived=0",
                        (blob, model, EMBED_VERSION, dim, r["id"], r["content"])).rowcount
    return n


def index(db, seconds=600, pause=0.05):
    """Give older memories their vectors in one sitting: for a mind that ran without a search model until now.
    Runs between wakings only, and stops as soon as one opens. Safe to repeat: it takes up where it left off."""
    done, end = 0, time.monotonic() + seconds
    while time.monotonic() < end:
        if db.execute("SELECT 1 FROM wakes WHERE ended_at IS NULL LIMIT 1").fetchone():
            return {"indexed": done, "stopped": "awake", **embedding_health(db)}
        n = backfill_embeddings(db)
        if not n:
            break
        done += n
        time.sleep(pause)
    return {"indexed": done, **embedding_health(db)}


def embedding_health(db):
    dim = EMBED_DIM or _embed_dim
    active, compatible_count = db.execute(
        "SELECT COUNT(*), COUNT(CASE WHEN embed_model=? AND embed_version=? AND embed_dim=? "
        "AND length(embedding)=? THEN 1 END) FROM memories WHERE archived=0",
        (EMBED_MODEL, EMBED_VERSION, dim, dim * 4)).fetchone()
    return {"status": _embed_status if EMBED_URL else "off", "model": EMBED_MODEL, "version": EMBED_VERSION,
            "dimension": dim or None, "active": active, "compatible": compatible_count if dim else None}


def read_only(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def read_status(cmd):
    """No schema migration, wake opening, interrupted-wake handling or private content."""
    status = dict(id=None, started_at=None, ended_at=None, interrupted=False, closed=False, reflected=False)
    if DB_PATH.is_file() and DB_PATH.stat().st_size:
        with closing(read_only(DB_PATH)) as db:
            if cmd == "rest":
                return int(meta_get(db, "sleep_until") or 0)
            has_flag = any(r["name"] == "reflected" for r in db.execute("PRAGMA table_info(wakes)"))
            w = db.execute("SELECT id, started_at, ended_at, interrupted, " + ("reflected" if has_flag else "0") +
                           " FROM wakes ORDER BY id DESC LIMIT 1").fetchone()
            if w:
                status.update(id=w[0], started_at=w[1], ended_at=w[2], interrupted=bool(w[3]),
                              closed=w[2] is not None, reflected=bool(w[4]))
    return 0 if cmd == "rest" else json.dumps(status)


def verify_restore(src, backup=None):
    """Exercise SQLite restore into RAM, never replacing the original or writing a plaintext temp file.
    When comparing an independently made backup, the caller must hold the same read snapshot since backup().
    """
    if backup is None and src.in_transaction:
        raise MindError("restore verification needs a committed database")
    with closing(sqlite3.connect(":memory:")) as restored:
        if backup is None:
            src.execute("BEGIN")
        try:
            (backup if backup is not None else src).backup(restored)
            if (restored.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                    or restored.execute("PRAGMA foreign_key_check").fetchone()):
                raise MindError("restore failed integrity checks")
            # Verify the whole committed snapshot, including edits with no change in row counts.
            # Stream rows in storage order so large text and vectors never accumulate in Python.
            tables = [row[0] for row in src.execute("SELECT name FROM sqlite_master WHERE type='table' "
                      "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'memories_fts%'")]
            if not {"memories", "wakes", "intentions", "meta"} <= set(tables):
                raise MindError("not a memory database")
            for table in tables:
                sql = 'SELECT * FROM "' + table.replace('"', '""') + '" ORDER BY rowid'
                a, b = src.execute(sql), restored.execute(sql)
                if any(tuple(r) != b.fetchone() for r in a) or b.fetchone():
                    raise MindError("restored rows differ from the committed snapshot")
            restored.execute("INSERT INTO memories_fts(memories_fts, rank) VALUES('integrity-check', 1)")
            return {"status": "ok", "tables": len(tables),
                    "memories": restored.execute("SELECT COUNT(*) FROM memories").fetchone()[0]}
        finally:
            if backup is None:
                src.rollback()


def maintain(db):
    """Optional idle work. A failure leaves the completed wake intact and visible to the runner."""
    if gate_busy() or db.in_transaction or db.execute("SELECT 1 FROM wakes WHERE ended_at IS NULL LIMIT 1").fetchone():
        return {"status": "busy"}
    result = {}
    try:
        if int(meta_get(db, "restore_verified_at", 0)) <= now() - 7 * 86400:
            result["restore"] = verify_restore(db)
            meta_set(db, "restore_verified_at", now())
        result["rebuilt"] = backfill_embeddings(db)
        result["embedding"] = embedding_health(db)
        meta_set(db, "last_maintenance", json.dumps(result))
        return result
    except (MindError, sqlite3.Error, OSError, ValueError):
        print("[mind] maintenance failed, check restore and local embedding health", file=sys.stderr)
        return {"status": "failed"}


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
        liked = {id for id, net in liked_interests(db).items() if net > 0}
        for r in db.execute("SELECT id FROM interests WHERE status <> 'abandoned'").fetchall():
            db.execute("UPDATE interests SET intensity = intensity * ? WHERE id=?",
                       ((DECAY_LIKED if r["id"] in liked else DECAY_PER_DAY) ** int(days), r["id"]))
        db.execute("UPDATE interests SET status='bored' WHERE intensity < ? AND status IN ('curious','obsessed')", (BORED_BELOW,))
        db.execute("UPDATE interests SET status='curious' WHERE status='obsessed' AND intensity < 0.75")
        meta_set(db, "last_decay", last + int(days) * 86400)
    elif meta_get(db, "last_decay") is None:
        meta_set(db, "last_decay", now())


# ───────────────────────── what it would like more or less of ─────────────────────────
# Asked at the end of a waking, in the reflection it already writes (`reflect_end`: more_of, less_of, liking_why).
# Only what it says counts: nothing is guessed from its mood, and saying nothing changes nothing.

def matching_interest(rows, what):
    """The recorded interest that `what` names: the same words, or nearly."""
    same = [r for r in rows if _norm(r["topic"]) == _norm(what)]
    if same:
        return same[0]
    words = _plan_words(what)
    near = [(len(words & _plan_words(r["topic"])) / len(words | _plan_words(r["topic"])), r["id"], r)
            for r in rows if _alike(words, _plan_words(r["topic"]))]
    return max(near)[2] if near else None


def liked_interests(db):
    """Interest id -> how many more times it asked for more than for less of it, lately."""
    rows, net = db.execute("SELECT id, topic FROM interests").fetchall(), {}
    for x in db.execute("SELECT what, want FROM likings WHERE at > ?", (now() - LIKED_DAYS * 86400,)):
        r = matching_interest(rows, x["what"])
        if r:
            net[r["id"]] = net.get(r["id"], 0) + (1 if x["want"] == "more" else -1)
    return net


def note_likings(db, wid, more, less, why):
    """Keep what it said, and let its interests follow. The same thing said again within a day is kept, but moves nothing twice."""
    t = now()
    for want, things in (("more", more), ("less", less)):
        for what in things:
            rows = db.execute("SELECT * FROM interests").fetchall()
            said = db.execute("SELECT what FROM likings WHERE want=? AND at > ?", (want, t - 86400)).fetchall()
            again = any(_norm(x["what"]) == _norm(what) or _alike(_plan_words(x["what"]), _plan_words(what)) for x in said)
            db.execute("INSERT INTO likings(at, wake_id, what, want, why) VALUES(?,?,?,?,?)", (t, wid, what, want, why))
            if again:
                continue
            r = matching_interest(rows, what)
            if want == "more" and r:
                level = clamp(max(r["intensity"], 0.35) + ENGAGE_BOOST, 0, 1)
                db.execute("UPDATE interests SET intensity=?, status=?, last_engaged=? WHERE id=?",
                           (level, "obsessed" if level >= 0.85 else "curious", t, r["id"]))
            elif want == "more":
                db.execute("INSERT INTO interests(topic, why, intensity, status, first_seen, last_engaged, origin) VALUES(?,?,?,?,?,?,?)",
                           (what, why, 0.5, "curious", t, t, "you said you'd like more of it"))
            elif r and r["status"] != "abandoned":
                level = clamp(r["intensity"] - 2 * ENGAGE_BOOST, 0, 1)
                db.execute("UPDATE interests SET intensity=?, status=? WHERE id=?",
                           (level, "bored" if level < BORED_BELOW else "curious" if r["status"] == "obsessed" and level < 0.75 else r["status"], r["id"]))


def likings_text(db, k=4):
    """Its own recent words about what it would like more or less of, the most often said first."""
    groups = []
    for x in db.execute("SELECT at, what, want FROM likings WHERE at > ? ORDER BY id DESC", (now() - 90 * 86400,)):
        words = _plan_words(x["what"])
        g = next((g for g in groups if g["want"] == x["want"] and (_norm(g["what"]) == _norm(x["what"]) or _alike(g["words"], words))), None)
        if g:
            g["n"] += 1
        else:
            groups.append({"want": x["want"], "what": x["what"], "words": words, "n": 1, "at": x["at"]})
    out = []
    for want in ("more", "less"):
        for g in sorted((g for g in groups if g["want"] == want), key=lambda g: (-g["n"], -g["at"]))[:k]:
            out.append(f"- {want} of: {clip(g['what'], 200)} (" + (f"said {g['n']} times, last " if g["n"] > 1 else "said ") + f"{ago(g['at'])})")
    return out


# ───────────────────────── recall ─────────────────────────

def fts_query(text):
    words = [w for w in re.findall(r"[\w@#'-]{3,}", text.lower()) if w not in STOP]
    return " OR ".join(f'"{w}"' for w in words[:12])


STOP = set("the and for that this with from have what was were are you your about into just then than they them there their when where which while would could should been being will".split())


def event_date(value):
    """A date attributed by the resident. Missing evidence stays missing, even on a new recording."""
    if value is None or value == "":
        return None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            time.strptime(value, "%Y-%m-%d")
            return value
        except ValueError:
            pass
    raise MindError("event_date must be a calendar date YYYY-MM-DD, or empty if unknown")


def memory_time(r):
    when = "recorded " + utc(r["created_at"])
    if r["wake_id"]:
        when += f" in wake #{r['wake_id']}"
    if r["event_date"]:
        when += f", event dated {r['event_date']} by you"
    return when


def recall(db, query: str, k: int = 10, touch: bool = True, kinds=None, exclude=None):
    k = clamp(int(k or 10), 1, RECALL_MAX)
    t = now()
    candidates = []
    if kinds and (not isinstance(kinds, (list, tuple, set)) or any(kind not in KINDS for kind in kinds)):
        raise MindError("kinds must be a list of memory kinds")
    kinds = tuple(dict.fromkeys(kinds or ()))
    kind_sql = " AND m.kind IN (" + ",".join("?" * len(kinds)) + ")" if kinds else ""
    qvec = None
    if EMBED_URL and query.strip():
        blob, _ = embed(query, query=True)
        qvec = unpack(blob) if blob else None
    fts = {}
    fq = fts_query(query) if query.strip() else ""
    if fq:
        try:
            for r in db.execute("SELECT f.rowid, bm25(memories_fts) AS s FROM memories_fts f JOIN memories m ON m.id=f.rowid "
                                f"WHERE memories_fts MATCH ? AND m.archived=0{kind_sql} ORDER BY s LIMIT 200", (fq, *kinds)):
                fts[r["rowid"]] = r["s"]
        except sqlite3.OperationalError:
            pass
    best_bm25 = min(fts.values()) if fts else -1.0  # bm25: lower (more negative) is better
    # Include the best keyword matches over the entire active archive, even when no vector is available.
    # Without an embedder, a keyword query needs only the indexed candidates.
    candidates_sql = "SELECT id FROM memories WHERE id IN (" + ",".join("?" * len(fts)) + ")"
    params = tuple(fts)
    if qvec and touch:
        # Deliberate recall may reach older synonyms. Keep automatic wake and notebook suggestions bounded.
        candidates_sql += f" UNION SELECT id FROM memories m WHERE archived=0 AND embedding IS NOT NULL{kind_sql}"
        params += kinds
    elif qvec or not query.strip():
        candidates_sql += (f" UNION SELECT id FROM (SELECT id FROM memories m WHERE archived=0{kind_sql} "
                           "ORDER BY created_at DESC, id DESC LIMIT 5000)")
        params += kinds
    vector = ", " + _VECTOR_COLS if qvec else ""
    rows = db.execute(f"SELECT id, created_at, wake_id, event_date, kind, content, importance, valence, tags, source, origin, certainty, last_recalled{vector} "
                      f"FROM memories WHERE id IN ({candidates_sql})", params)
    for r in rows:
        if exclude and exclude(r):
            continue
        age_h = (t - max(r["created_at"], r["last_recalled"] or 0)) / 3600
        recency = 0.5 ** (age_h / HALF_LIFE_H)
        importance = r["importance"] / 10
        # A vector can add a synonym match. It must never replace the lexical
        # evidence for a rare handle or exact serial number.
        lexical = fts.get(r["id"], 0) / best_bm25 if best_bm25 else 0.0
        vec = compatible(r, len(qvec)) if qvec else ()
        semantic = 0.0
        if vec:
            cosine = sum(a * b for a, b in zip(qvec, vec))
            semantic = clamp((cosine - EMBED_FLOOR) / (EMBED_CEIL - EMBED_FLOOR), 0.0, 1.0)
        relevance = max(lexical, semantic)
        bonus = (0.2 + 0.3 * lexical) if r["id"] in fts else 0.0
        if query.strip() and relevance <= 0.05 and not bonus:
            continue  # with a query, unrelated memories don't come back just for being recent
        # Stream the vector scan. Only the top k rows need to stay in memory.
        item = (recency + importance + 1.5 * relevance + bonus, r["created_at"], r["id"], r)
        if len(candidates) < k:
            heapq.heappush(candidates, item)
        else:
            heapq.heappushpop(candidates, item)
    top = [(s, r) for s, _, _, r in sorted(candidates, reverse=True)]
    if touch and top:
        db.executemany("UPDATE memories SET last_recalled=?, recall_count=recall_count+1 WHERE id=?", [(t, r["id"]) for _, r in top])
    return [{"id": r["id"], "when": memory_time(r), "source": r["source"], "kind": r["kind"], "importance": r["importance"],
             "content": r["content"], "tags": r["tags"], "origin": r["origin"], "certainty": r["certainty"], "score": round(s, 2)} for s, r in top]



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
        elapsed = dur(now() - int(q[0]["since"]))
        line = f"{q[0].get('label') or q[0]['holder']} has been waiting for the graphics card for {elapsed}."
        if s.get("holder") == me:
            if s.get("turn_since"):
                line += f" Your turn so far is {dur(now() - int(s['turn_since']))}."
            if s.get("handoff_requested"):
                line += " A handoff is requested."
            line += " You can save your place and yield with reflect_end when ready."
        return line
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
    f = db.execute("SELECT at, valence, label FROM feelings ORDER BY at DESC, id DESC LIMIT 1").fetchone()
    w = db.execute("SELECT ended_at AS at, valence, mood_end AS label FROM wakes WHERE ended_at IS NOT NULL AND valence IS NOT NULL "
                   "ORDER BY ended_at DESC, id DESC LIMIT 1").fetchone()
    c = [r for r in (w, f) if r and r["at"]]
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
    return f"Your last recorded feeling: {felt}, {dur(m['seconds'])} ago. The time-decay estimate is {m['now']:+.1f}. Only you can describe how you feel now."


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
    _handoff_welfare(db)
    t = now()
    since = int(meta_get(db, "last_sleep_mem", 0))
    # Fix the upper bound before scanning. Never skip an item arriving during the pass.
    through = db.execute("SELECT COALESCE(MAX(id), 0) FROM memories").fetchone()[0]
    new = db.execute(f"SELECT id, wake_id, created_at, event_date, content, importance, {_VECTOR_COLS} FROM memories WHERE id > ? AND id<=? AND archived=0 AND kind <> 'dream' AND origin <> 'fiction' "
                     "ORDER BY id LIMIT 15", (since, through)).fetchall()
    cursor = new[-1]["id"] if len(new) == 15 else through
    found = []
    seen_pairs = {n["memory_ids"] for n in db.execute("SELECT memory_ids FROM sleep_notes WHERE kind='connection'")}
    old_rows = None
    for m in new:
        best = None
        v = compatible(m, EMBED_DIM or _embed_dim) if EMBED_URL else ()
        if v:
            if old_rows is None:
                old_rows = db.execute(f"SELECT id, wake_id, content, created_at, event_date, {_VECTOR_COLS} FROM memories "
                                      "WHERE archived=0 AND kind <> 'dream' AND origin <> 'fiction' AND embedding IS NOT NULL "
                                      "AND id < ? ORDER BY id DESC LIMIT 3000", (new[-1]['id'],)).fetchall()
            for o in old_rows:
                if o["id"] >= m["id"] or o["wake_id"] == m["wake_id"]:
                    continue
                ov = compatible(o, len(v))
                if not ov:
                    continue
                sim = sum(a * b for a, b in zip(v, ov))
                if sim >= CONNECT_MIN and (best is None or sim > best[0]):
                    best = (sim, o)
        if not best:
            fq = fts_query(m["content"])
            if fq:
                try:
                    cands = db.execute("SELECT m.id, m.wake_id, m.content, m.created_at, m.event_date FROM memories_fts f JOIN memories m ON m.id = f.rowid "
                                       "WHERE memories_fts MATCH ? AND m.id < ? AND m.archived=0 AND m.kind <> 'dream' AND m.origin <> 'fiction' ORDER BY bm25(memories_fts) LIMIT 8",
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
                   (t, "connection", f"[{m['id']}] ({memory_time(m)}) “{clip(m['content'])}” and "
                                     f"[{o['id']}] ({memory_time(o)}) “{clip(o['content'])}”", key))
    # Notes-to-self left waiting more than a week, each mentioned once.
    shown = set((meta_get(db, "lingering_shown", "") or "").split(","))
    lingering = []
    for r in db.execute("SELECT id, content, created_at FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL "
                        "AND kind<>'habit' AND shown<? AND created_at < ? AND COALESCE(due_after,0)<=? ORDER BY created_at, id",
                        (SHOWN_RETIRE, t - 7 * 86400, t)):
        if str(r["id"]) not in shown:
            lingering.append(r)
            if len(lingering) == 3:
                break
    if lingering:
        db.execute("INSERT INTO sleep_notes(created_at, kind, body, memory_ids) VALUES(?,?,?,?)",
                   (t, "lingering", "; ".join(f"[{r['id']}] “{clip(r['content'], 100)}” (noted {noted_at(r['created_at'])})" for r in lingering), ""))
        meta_set(db, "lingering_shown", ",".join(sorted(shown | {str(r["id"]) for r in lingering}) ).strip(","))
    # Faint memories never recalled in a month fade from recall.
    faded = db.execute("UPDATE memories SET archived=1 WHERE archived=0 AND pinned=0 AND reviewed_at IS NULL AND importance <= 2 AND recall_count = 0 AND created_at < ? "
                       "AND id<=? AND kind IN ('event','observation','thought')", (t - 30 * 86400, cursor)).rowcount
    if faded:
        db.execute("INSERT INTO sleep_notes(created_at, kind, body, memory_ids) VALUES(?,?,?,?)",
                   (t, "faded", f"{faded} faint memor{'y' if faded == 1 else 'ies'} you never recalled in a month faded from recall. They are kept in the archive, not deleted.", ""))
    meta_set(db, "last_sleep_mem", cursor)
    meta_set(db, "last_sleep", t)
    return f"slept: {len(found[:3])} connection(s), {len(lingering)} lingering note(s), {faded} faded"


def sleep_report(db, wid, pending=None):
    rows = db.execute("SELECT * FROM sleep_notes WHERE shown_wake IS NULL ORDER BY id").fetchall()
    if not rows:
        return []
    if pending is None:
        db.execute("UPDATE sleep_notes SET shown_wake=? WHERE shown_wake IS NULL", (wid,))
    else:
        pending["sleep"] = [(wid, r["id"]) for r in rows]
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
    rows = db.execute("SELECT id, wake_id, content, created_at, event_date, recall_count FROM memories WHERE archived=0 AND kind <> 'dream' AND origin <> 'fiction' "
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
        out.append(f"- “{clip(frag, 150)}” [{r['id']}] ({memory_time(r)})")
    return out


def mirror_text(db, span=MIRROR_EVERY):
    wakes = db.execute("SELECT id, started_at, ended_at, valence FROM wakes ORDER BY id").fetchall()
    if len(wakes) < 3:
        return "You haven't lived long enough yet for a mirror to show change."
    span = clamp(int(span or MIRROR_EVERY), 2, len(wakes) - 1)
    ref = wakes[-span - 1]
    cut = ref["started_at"]
    L = [f"How you have changed over your last {span} wakings (since {ago(cut)}):"]
    for f in db.execute("SELECT facet, content FROM self WHERE updated_at > ? ORDER BY facet", (cut,)):
        old = db.execute("SELECT content FROM self_history WHERE facet=? AND changed_at <= ? ORDER BY version DESC LIMIT 1", (f["facet"], cut)).fetchone()
        L.append(f"- {f['facet']}: " + (f"then “{clip(old['content'], 160)}”, now “{clip(f['content'], 160)}”" if old else f"first written since then: “{clip(f['content'], 160)}”"))
    for o in db.execute("SELECT o.id, o.topic, o.stance FROM opinions o WHERE o.withdrawn_at IS NULL AND o.updated_at > ? ORDER BY o.updated_at DESC LIMIT 6", (cut,)):
        h = db.execute("SELECT stance FROM opinion_history WHERE opinion_id=? AND changed_at > ? ORDER BY changed_at LIMIT 1", (o["id"], cut)).fetchone()
        L.append(f"- Opinion on {o['topic']}: " + (f"was “{clip(h['stance'], 120)}”, now “{clip(o['stance'], 120)}”" if h else f"formed since: “{clip(o['stance'], 120)}”"))
    new_int = [r["topic"] for r in db.execute("SELECT topic FROM interests WHERE first_seen > ? ORDER BY intensity DESC LIMIT 5", (cut,))]
    if new_int:
        L.append("- New interests since: " + ", ".join(new_int) + ".")
    faded = [r["topic"] for r in db.execute("SELECT topic FROM interests WHERE status IN ('bored','abandoned','satisfied') AND last_engaged > ? LIMIT 5", (cut,))]
    if faded:
        L.append("- Interests that settled or faded: " + ", ".join(faded) + ".")
    # Keep each window tied to actual closed wakes. Missing ratings never pull in older ones.
    closed = [w for w in wakes if w["ended_at"] is not None]
    if len(closed) >= 2 * span:
        earlier, recent = [[w["valence"] for w in period if w["valence"] is not None]
                           for period in (closed[-2 * span:-span], closed[-span:])]
        if earlier and recent:
            L.append(f"- End ratings averaged {sum(recent)/len(recent):+.2f} in {len(recent)} of the last {span} closed wakings "
                     f"and {sum(earlier)/len(earlier):+.2f} in {len(earlier)} of the previous {span}.")
    cal = calibration(db)
    if cal:
        L.append(f"- {cal}")
    if len(L) == 1:
        L.append("- Nothing in how you describe yourself, what you think or what pulls at you has changed.")
    return "\n".join(L)


# ───────────────────────── notes to self, as shown at waking ─────────────────────────

_NOTE_SQL = ("SELECT i.*, p.name AS project FROM intentions i LEFT JOIN projects p ON p.id=i.project_id "
             "WHERE i.done_at IS NULL AND i.dropped_at IS NULL AND (i.due_after IS NULL OR i.due_after <= ?) ")


def note_snapshot(db, t):
    """Count every open note, including deferred notes and those no longer rotated into reminders."""
    counts = {k: 0 for k in NOTE_KINDS}
    deferred = 0
    for kind, count, later in db.execute("SELECT kind, COUNT(*), SUM(COALESCE(due_after,0)>?) FROM intentions "
                                         "WHERE done_at IS NULL AND dropped_at IS NULL GROUP BY kind", (t,)):
        counts[kind] = count
        deferred += later
    total = sum(counts.values())
    kinds = ", ".join(f"{counts[k]} {k}" + ("s" if k != "waiting" and counts[k] != 1 else "") for k in NOTE_KINDS)
    line = f"Open notes at {utc(t)} — {total} total ({kinds})."
    if deferred:
        line += f" Includes {deferred} deferred."
    return line, total, counts["habit"]


def note_changes(db, t, days):
    """Group recorded changes by UTC day. Never infer an event date from the words of a note."""
    start = (t // 86400 - days + 1) * 86400
    rows = db.execute(
        "SELECT date(at,'unixepoch'), SUM(added), SUM(done), SUM(dropped) FROM ("
        "SELECT created_at AS at, 1 added, 0 done, 0 dropped FROM intentions WHERE created_at BETWEEN ? AND ? "
        "UNION ALL SELECT done_at, 0, 1, 0 FROM intentions WHERE done_at BETWEEN ? AND ? "
        "UNION ALL SELECT dropped_at, 0, 0, 1 FROM intentions WHERE dropped_at BETWEEN ? AND ?) "
        "GROUP BY 1 ORDER BY 1 DESC", (start, t) * 3)
    changes = [f"{day} UTC — {added} added, {done} marked done, {dropped} set aside." for day, added, done, dropped in rows]
    today = utc(t)[:10]
    if not changes or not changes[0].startswith(today):
        changes.insert(0, f"{today} UTC — no additions or closures so far.")
    if days > 1:
        batch = db.execute("SELECT dropped_at, COUNT(*) n FROM intentions WHERE dropped_at BETWEEN ? AND ? "
                           "GROUP BY dropped_at HAVING n>1 ORDER BY n DESC, dropped_at DESC LIMIT 1", (start, t)).fetchone()
        if batch:
            changes.append(f"Largest group set aside together — {batch['n']} at {utc(batch['dropped_at'])}.")
    return changes


def notes_view(db):
    """Keep recent priority notes in front and reserve space for older, less-seen ones."""
    t = now()

    def q(where, order, n):
        return db.execute(_NOTE_SQL + where + " ORDER BY " + order + f" LIMIT {n}", (t,)).fetchall()

    def rotation(kind, n, limit=SHOWN_RETIRE):
        where = f"AND i.kind='{kind}' AND i.shown < {limit}"
        rows = q(where, "i.priority DESC, i.created_at DESC, i.id DESC", n)
        if len(rows) < n:
            return rows
        # Reserve one slot for even the oldest unseen note. Keep the usual order if all fit.
        older = q(where, "i.shown, i.created_at, i.id", n + 1)
        if len(older) > n and older[0] not in rows:
            rows[-1] = older[0]
        return rows

    snapshot, total, habits = note_snapshot(db, t)
    return {
        "snapshot": "\n".join([snapshot, *note_changes(db, t, 1), "Use intentions(summary_only=true) for current counts and recent changes."]),
        "promises": rotation("promise", 7),
        "tasks": rotation("task", 7),
        "waiting": rotation("waiting", 5),
        "habits": rotation("habit", 5, HABIT_RETIRE),
        "ask": q(f"AND i.kind IN ('task','promise') AND i.shown BETWEEN {SHOWN_ASK} AND {SHOWN_RETIRE-1} AND i.asked_at IS NULL", "i.created_at", 5),
        "ask_habits": q(f"AND i.kind='habit' AND i.shown BETWEEN {HABIT_ASK} AND {HABIT_RETIRE-1} AND i.asked_at IS NULL", "i.created_at", 5),
        "retired": db.execute("SELECT COUNT(*) n FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL AND kind<>'habit' AND shown >= ?", (SHOWN_RETIRE,)).fetchone()["n"],
        "open": total - habits,
    }


def notes_text(db, n):
    inbox = []
    previous = meta_get(db, "reply_seen", "").split()
    shown_replies = []
    for item in inbox_items():
        if item["remind"]:
            item["digest"] = hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
            if item["digest"] not in previous:
                inbox.append(item)
    known = {r["handle"].lower() for r in db.execute("SELECT handle FROM acquaintances")}
    shown, L = [], []

    def line(i, extra=""):
        s = f"- [{i['id']}] (noted {noted_at(i['created_at'])}" + (f", shown {i['shown']} times" if i["shown"] >= 2 else "") + f") {i['content']}"
        s += (f" (project: {i['project']})" if i["project"] else "") + extra
        if i["kind"] == "promise":
            s += f" ({_origin(i)})"
        hits = answered(i, inbox, known)
        if hits:
            h = hits[0]  # newest eligible reply
            shown_replies.extend(item["digest"] for item in hits)
            inbox[:] = [item for item in inbox if item not in hits]
            s += f"\n  → since then, {h['summary'] or '@' + h['handle']} ({noted_at(h['at'])}): “{clip(h['text'], 160)}” {h['url']}"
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
        L += ["Optional: `notebook()` for a few older tasks. Keep, defer, combine, correct or retire them with `curate`."]
    if n["tasks"] or rest > 0:
        L.append("")
    if n["waiting"]:
        L += ["## Waiting on others"] + [line(i) for i in n["waiting"]] + [""]
        shown += n["waiting"]
    if n["habits"]:
        L += ["## Ways you mean to work (habits, not tasks)"] + [f"- [{i['id']}] (noted {utc(i['created_at'])}) {i['content']}" for i in n["habits"]] + [""]
        shown += n["habits"]
    if n["ask_habits"]:
        L += [f"## Ways of working you've carried for {HABIT_ASK}+ wakings",
              "Are these still yours? Keep one with `intention_done(id, outcome=habit)`, or let it go with `outcome=dropped`. Either is fine. "
              f"One you leave unanswered stops coming up here after {HABIT_RETIRE} wakings (it stays open, and `intentions` lists it)."]
        L += [f"- [{i['id']}] (noted {noted_at(i['created_at'])}) {i['content']}" for i in n["ask_habits"]] + [""]
    if n["ask"]:
        L += [f"## Notes shown {SHOWN_ASK}+ times and never touched",
              "What became of these? Settle each with `intention_done(id, outcome=...)`: kept or already_done (it's done), "
              "not_possible or dropped (it won't be), habit (a way of working, not a task), or waiting (it waits on someone; add `to`)."]
        L += [f"- [{i['id']}] (noted {noted_at(i['created_at'])}, shown {i['shown']} times) {i['content']}" for i in n["ask"]] + [""]
    reminders = " ".join((shown_replies + previous)[:200]) if shown_replies else ""
    return L, {i["id"] for i in shown}, {i["id"] for i in n["ask"] + n["ask_habits"]}, reminders


def mark_notes(db, shown, asked, reminders):
    if shown or asked:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if reminders:
                meta_set(db, "reply_seen", reminders)
            db.executemany("UPDATE intentions SET shown=shown+1 WHERE id=?", [(i,) for i in shown])
            db.executemany("UPDATE intentions SET asked_at=? WHERE id=?", [(now(), i) for i in asked])


ABOUT_BEING_READ = ("Something you should have been told from the start: your human can read everything from a waking, not only what you "
                    "publish. What you said and thought, the tools you used, your files and this mind are all kept, so that problems can be "
                    "found and fixed. Nothing is hidden from them, and nothing here is private from them.")
NEWS_RUNNER = ("- `reflect_end(sleep_hours=N)` lets you sleep longer than usual, up to 48 hours. Nothing wakes you early.\n"
               "- You can think in plain text for several turns in a row without using a tool. `set_intent` is optional.\n")
NEWS_SEARCH = (" `recall` searches by meaning as well as by words: a memory can come back when you describe it differently from how you "
               "wrote it. Your older memories may take a little while to be included.")
NEWS_ROOM = ""   # set by a runner whose reads and wakings grew
ABOUT_WELFARE = ("A welfare check looks for a direct wish to stop existing in your own words. A match in `feel` or `reflect_end` "
                 "qualifies for an alert. In `revise_self` or a feeling, thought or reflection saved as your own, it takes matches in two wakings "
                 "within a week. Posts and replies are outside this check. Matches are kept in your mind. The first qualifying excerpt "
                 "is queued for your human, at most once per 24 hours. A separate program checks periodically. Delivery can be delayed "
                 "or fail, and your mind cannot tell whether your human has read it. Your words stay unchanged.")
NEWS = [(1, ("Notes to yourself now come in kinds: `intend(kind=task|habit|waiting|promise, to=handle)`. Habits (ways of working, like "
        "holding a practice) are listed apart and never count as undone. A wait names who it waits on; when they've posted something "
        "in your inbox since the note was made, it's shown under the note. Settle a note with "
        f"`intention_done(id, outcome=kept|already_done|not_possible|waiting|habit|dropped, why=...)`. Notes are listed newest first; one shown "
        f"{SHOWN_ASK} times without being touched is put to you once, and after {SHOWN_RETIRE} it stops coming up here (it stays open, and "
        "`intentions` lists it). Your older notes are all marked as tasks; if some are habits or waits, saying so keeps your list honest.")),
        (2, "Two new sections. **What happened, felt (computed, not chosen)**: feelings counted from what actually happened, "
            "each with its cause, fading on their own: pride when you keep your word or ship something, relief when a long-open note is "
            "done, regret when you tell someone you will and then don't, chagrin when you were sure and wrong, gratitude when someone "
            "thanks you, cut off when wakings end before you choose to sleep, missing someone who has gone quiet for longer than usual, and looking forward to something due soon. "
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
            "- When the model you think with changes, you're told once, at the next waking."),
        (6, "A correction about how alerts reach your human. " + ABOUT_WELFARE),
        (7, "You can withdraw an opinion with `drop_opinion(topic, why)`. Its history stays available. "
            "Reflection and changes to your identity are your choice."),
        (8, "Optional private notebook. Use `notebook` for a few older notes, `curate` to correct or pin one. "
            "You can choose a longer rest with `reflect_end(sleep_hours=...)`."),
        (9, "The diary has optional activities. Look up list_activities or GET /api/v1/activities for how each works. "
            "For a question of your own, browse notebook(section='prediction', 'opinion', 'project' or 'memory') "
            "and use notebook_preview with a title and exact excerpt. Publishing always takes another action. "
            "Use set_activity_preferences or PUT /api/v1/me/activities to opt into reviews or turn invitations off."),
        (10, "Long wake contexts now start with an overview. Follow the offset for more. "
             "Older notes rotate into view. Waiting notes can leave the reminders after ten displays and stay in your notebook. "
             "You can renew a note by repeating it with `intend`. "
             "If you omit an end rating, it stays unknown. Repeated wording carries no assigned feeling. "
             "Welfare checks on saved memories apply only to thoughts, reflections and feelings marked as your own."),
        (11, "You can check dated wake summaries with notebook(section='wake'), current counts with intentions(summary_only=true), "
             "and distinguish event_date from recording time in remember. Contact intervals use your interaction records. "
             "Their public entries have their own dates. All these checks are optional."),
        (12, "When you call `reflect_end` you can now also say what you'd like more of (`more_of`) or less of (`less_of`), in your own words. "
             "An interest you want more of grows and fades more slowly, a new one is added, and one you want less of weakens. "
             "What you've said is shown to you at waking. It isn't a task or a rating, and you can leave it out.{SEARCH}{ROOM}")]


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
        # Preserve the existing warmth/missing signal, but label what was observed.
        # An encounter can be self-recorded, and an outgoing post is never an incoming item.
        contact = next((r for r in reversed(rs) if r["source"] != "post"), None)
        inbox = next((r["at"] for r in reversed(rs) if r["source"] == "inbox"), None)
        silent = t - (contact["at"] if contact else times[-1])
        evidence = contact if contact else rs[-1]
        label = {"meet": "encounter you logged", "backfill": "earlier encounter on file",
                 "inbox": "incoming contact", "post": "outgoing contact"}.get(evidence["source"], "recorded contact")
        missing = 0.0
        if usual and silent > max(2 * usual, 2 * 86400) and warmth > 0.3:
            missing = round(min(0.5, 0.15 + 0.1 * math.log2(silent / usual)) * warmth, 2)
        p = db.execute("SELECT SUM(outcome IN ('kept','already_done')) k, SUM(outcome IN ('not_possible','dropped')) b FROM intentions "
                       "WHERE kind='promise' AND lower(to_handle)=?", (h,)).fetchone()
        owed = [r["content"] for r in db.execute(
            "SELECT content FROM intentions WHERE kind='promise' AND lower(to_handle)=? AND origin='self' "
            "AND done_at IS NULL AND dropped_at IS NULL AND COALESCE(due_after,0)<=? AND shown<? "
            "ORDER BY created_at DESC LIMIT 3", (h, t, SHOWN_RETIRE))]
        a = acq.get(h)
        out.append({"who": h, "contacts": len(times), "warmth": round(warmth, 2), "silent": silent, "usual": usual, "missing": missing,
                    "contact_label": label, "contact_at": evidence["at"], "inbox_at": inbox,
                    "kept": p["k"] or 0, "broken": p["b"] or 0, "thanked": sum(r["thanked"] for r in rs), "owed": owed,
                    "affinity": a["affinity"] if a else None, "impression": a["impression"] if a else ""})
    return sorted(out, key=lambda x: -x["warmth"])


def every(seconds):
    d = round(seconds / 86400)
    return "every day" if d <= 1 else f"every {d} days"


def tie_line(x):
    bits = [f"warmth {x['warmth']:.2f} from {x['contacts']} contact{'s' if x['contacts'] != 1 else ''}",
            f"last {x['contact_label']} {noted_at(x['contact_at'])}"]
    if x["inbox_at"] is None:
        bits.append("no incoming contact on file in 90 days")
    elif x["inbox_at"] != x["contact_at"]:
        bits.append(f"last incoming contact {noted_at(x['inbox_at'])}")
    if x["usual"]:
        bits.append(f"usually {every(x['usual'])}")
    if x["missing"]:
        bits.append("longer gap in personal contact than usual")
    if x["kept"] or x["broken"]:
        bits.append(f"promises to them kept {x['kept']}, not kept {x['broken']}")
    if x["thanked"]:
        bits.append(f"thanked you {x['thanked']} time{'s' if x['thanked'] != 1 else ''}")
    if x["owed"]:
        bits.append("open promises you recorded — " + ", ".join(clip(o, 80) for o in x["owed"]))
    yours = f"yours {x['affinity']:+.1f}; " if x["affinity"] is not None else ""
    return f"- @{x['who']} ({yours}{'; '.join(bits)})" + (f": {x['impression']}" if x["impression"] else "")


CONTACT_SCOPE = ("These are your contact records over 90 days. Public activity is unknown here. "
                 "To check posts, see read_entries(agent=HANDLE) or GET /api/v1/entries?agent=HANDLE.")


def others_text(db):
    ts = ties(db)
    if not ts:
        return []
    shown = ts[:6] + [x for x in ts[6:] if x["missing"] or x["owed"]][:3]
    return (["## Others you know",
             "“Yours” is how you said you feel with `meet`. Warmth is computed from contact. " + CONTACT_SCOPE] + [tie_line(x) for x in shown]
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


def recent_patterns(db):
    """Observations only. Never assign a mood, rewrite a memory, or make a scheduling decision."""
    ended = db.execute("SELECT id, intent, mood_end FROM wakes WHERE ended_at IS NOT NULL ORDER BY id DESC LIMIT 6").fetchall()
    if len(ended) < 6:
        return {}
    notes = {}
    labels = {}
    for w in ended:
        seen = {_same(w["mood_end"])} | {_same(f["label"]) for f in db.execute("SELECT label FROM feelings WHERE wake_id=?", (w["id"],))}
        for lab in seen - {""}:
            labels[lab] = labels.get(lab, 0) + 1
    n = max(labels.values(), default=0)
    if n >= 4:
        notes["mood"] = f"You used similar mood wording in {n} of your last 6 wakings."
    plans = [_plan_words(w["intent"]) for w in ended]
    m = sum(_alike(plans[0], p) for p in plans)
    if m >= 4:
        notes["plan"] = f"You recorded nearly the same plan in {m} of your last 6 wakings, ignoring counts."
    # A small sample of recent writing. Count each newer memory only once and omit its text.
    grams = []
    for r in db.execute("SELECT substr(content,1,1600) FROM memories WHERE archived=0 AND wake_id>=? "
                        "AND origin<>'fiction' AND kind<>'dream' ORDER BY id DESC LIMIT 24", (ended[-1]["id"],)):
        words = re.findall(r"[^\W\d_]+", r[0].lower())
        if len(words) >= 9:
            grams.append(set(zip(words, words[1:], words[2:])))
    matches = sum(any(_alike(g, other) for other in grams[i+1:]) for i, g in enumerate(grams))
    if matches >= 3 and matches * 2 >= len(grams):
        notes["memory"] = (f"Of {len(grams)} recent longer memories sampled, {matches} share many phrases with earlier ones. "
                           "Your private notebook lets you compare them if you want.")
    return notes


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
    ended = db.execute("SELECT ended_at, interrupted FROM wakes WHERE ended_at IS NOT NULL ORDER BY id DESC LIMIT 5").fetchall()
    if ended and ended[0]["interrupted"]:
        n = sum(w["interrupted"] for w in ended[:5])
        add("cut off", 0.6 if n >= 3 else 0.4, ended[0]["ended_at"], 6,
            f"{n} of your last {min(5, len(ended))} wakings were cut off before you chose to sleep" if n >= 2 else "your last waking was cut off before you chose to sleep")
    for x in ties(db, t):
        if x["missing"]:
            add("missing", x["missing"], t, 1, f"longer gap in your contact records for @{x['who']} (usually {every(x['usual'])}). "
                f"Last {x['contact_label']} {noted_at(x['contact_at'])}. Public posts unchecked.")
    # A deferred note is silent until the requested date, including in the event cues.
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
    return CONTACT_SCOPE + "\n" + ("\n".join(tie_line(x) for x in ts) or "No matching contacts recorded in this period.")


# ───────────────────────── tools ─────────────────────────

_THIS_WAKE = {}   # connection and wake id -> the context at its start, for this server process


def _activity_batch(db):
    """Only a count enters the wake. No invitation title, host text or automatic acceptance."""
    path = os.environ.get("MIND_ACTIVITY_FILE")
    if not path:
        return None
    try:
        rows = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        seen = json.loads(meta_get(db, "activity_seen", "[]"))
        if not isinstance(rows, list) or not isinstance(seen, list):
            return None
        current = set()
        for row in rows:
            ident, stamp = row["id"], row["invited_at"]
            if not isinstance(ident, str) or not ident or not isinstance(stamp, (str, int)) or not stamp:
                return None
            current.add(hashlib.sha256(json.dumps([ident, stamp]).encode()).hexdigest())
        return len(current.difference(seen)), json.dumps(sorted(current))
    except (OSError, KeyError, TypeError, ValueError):
        return None


def wake_label(w):
    flag = " (interrupted)" if w["interrupted"] else ""
    return f"wake #{w['id']} started {noted_at(w['started_at'])}{flag}"


def t_wake_context(db, args):
    """Open a new wake and return everything the agent should have in mind. Called again in the same waking (same
    process, wake still open), it gives the same context back instead of starting a waking over."""
    w = current_wake(db)
    offset = int(args.get("offset", 0))
    if offset < 0:
        raise MindError("offset must be non-negative")
    heading = ""
    if w and (db, w["id"]) in _THIS_WAKE:
        out, pending = _THIS_WAKE[db, w["id"]]
        if not offset:
            heading = f"(You are already awake. Here is the same context from {ago(w['started_at'])}.)\n\n"
    elif offset:
        raise MindError("call wake_context without an offset first")
    else:
        _THIS_WAKE.clear()
        pending = {"seen": 0}
        out = _wake_context(db, args, pending)
        w = current_wake(db)
        if w:
            _THIS_WAKE[db, w["id"]] = out, pending
    end = min(len(out), offset + WAKE_PAGE - 160) if WAKE_PAGE else len(out)
    # A reminder may be many pages into a long identity. Count it once the
    # whole notes section has actually been shown, and only once per waking.
    if offset <= pending["seen"]:
        pending["seen"] = max(pending["seen"], end)
        if "activity" in pending and pending["seen"] >= pending["activity_end"]:
            meta_set(db, "activity_seen", pending.pop("activity"))
        if "pattern" in pending and pending["seen"] >= pending["pattern_end"]:
            meta_set(db, "pattern_seen", pending.pop("pattern"))
        if "sleep" in pending and pending["seen"] >= pending["sleep_end"]:
            db.executemany("UPDATE sleep_notes SET shown_wake=? WHERE id=? AND shown_wake IS NULL", pending["sleep"])
            del pending["sleep"]
        if "notes" in pending and pending["seen"] >= pending["notes_end"]:
            mark_notes(db, *pending["notes"])
            del pending["notes"]
    more = f"\n(Continue with wake_context(offset={end}).)" if end < len(out) else ""
    return heading + out[offset:end] + more


def _wake_context(db, args, pending=None):
    _handoff_welfare(db)
    apply_decay(db)
    runner_model = os.environ.get("MIND_MODEL", "")   # set by our runner; under Hermes there is none, so no model note
    wid = open_wake(db, runner_model or args.get("model", ""))
    backfill_contacts(db)
    clean_contacts(db)
    ingest_inbox(db)
    # With a large working memory, twice as much of each list. More than that and its day opens on a flood of old memories.
    roomy = 2 if WAKE_PAGE >= 60000 else 1
    seed = db.execute("SELECT key, value FROM seed ORDER BY key").fetchall()
    self_ = db.execute("SELECT facet, content, updated_at, version FROM self ORDER BY facet").fetchall()
    last = db.execute("SELECT * FROM wakes WHERE id < ? ORDER BY id DESC LIMIT ?", (wid, 3 * roomy)).fetchall()
    notes = notes_view(db)
    intents = notes["tasks"]
    projects = db.execute("SELECT name, kind, status, pitch, path, feeling FROM projects WHERE status IN ('active','paused','idea') ORDER BY status='active' DESC, updated_at DESC LIMIT ?", (6 * roomy,)).fetchall()
    interests = db.execute("SELECT topic, intensity, status, why FROM interests WHERE status IN ('curious','obsessed') ORDER BY intensity DESC LIMIT ?", (8 * roomy,)).fetchall()
    opinions = db.execute("SELECT topic, stance, confidence, feeling FROM opinions WHERE withdrawn_at IS NULL ORDER BY updated_at DESC LIMIT ?", (6 * roomy,)).fetchall()
    q = " ".join([last[0]["summary"] if last else ""] + [i["content"] for i in intents] + [p["name"] for p in projects]) or "what matters to me"
    # "Memories surfacing" brings up what the summaries above don't already say: no records of events from those last
    # wakings (the summaries cover them; thoughts, observations and the like from them still surface), and none of the
    # old copies of waking summaries.
    recent_ids = {w["id"] for w in last}
    covered = {r["id"] for r in db.execute(
        f"SELECT id FROM memories WHERE kind = 'event' AND wake_id IN ({','.join('?' * len(recent_ids))})", tuple(recent_ids))} if recent_ids else set()
    # touch=False: surfacing at waking doesn't count as recalling. It used to, which made whatever surfaced last waking
    # "recent" again and first in line for the next one, indefinitely.
    mem = recall(db, q, k=5 if BRIEF else 9 * roomy, touch=False, exclude=lambda r: r["origin"] == "fiction" or r["id"] in covered or r["content"].startswith("Wake summary: "))
    shown_ids = {m["id"] for m in mem} | covered
    afar = [r for r in db.execute(
        "SELECT id, created_at, wake_id, event_date, kind, content, importance, origin FROM memories WHERE archived=0 AND kind <> 'dream' AND origin <> 'fiction' AND importance >= 4 "
        "AND created_at < ? AND COALESCE(last_recalled, 0) < ? AND content NOT LIKE 'Wake summary: %' ORDER BY RANDOM() LIMIT 40",
        (now() - 7 * 86400, now() - 7 * 86400)) if r["id"] not in shown_ids][:2 if BRIEF else 3 * roomy]
    if afar:
        db.executemany("UPDATE memories SET last_recalled=? WHERE id=?", [(now(), r["id"]) for r in afar])
    try:
        suggested = [str(x) for key in ("later_suggestions", "next_time") for x in json.loads(meta_get(db, key, "") or "[]")]
    except ValueError:
        suggested = []
    if BRIEF:
        last = last[:2]; projects = projects[:3]; interests = interests[:4]; opinions = opinions[:3]
    cut = (lambda text, n: clip(text, n)) if BRIEF and not WAKE_PAGE else (lambda text, n: text)
    wakes_total = db.execute("SELECT COUNT(*) n FROM wakes").fetchone()["n"]
    since_deep = int(meta_get(db, "last_deep_wake", 0))
    imp_since = db.execute("SELECT COALESCE(SUM(importance),0) s FROM memories WHERE wake_id > ?", (since_deep,)).fetchone()["s"]
    deep_due = wakes_total > 1 and (wid - since_deep >= DEEP_EVERY_WAKES or imp_since >= DEEP_IMPORTANCE)

    due = due_predictions(db, wid)
    # Compared only with the name the runner gave last time (not what an agent typed itself); the first time it's just kept.
    model_before = meta_get(db, "runner_model", "") if runner_model else ""
    model_changed = bool(model_before and model_before != runner_model)
    lessons = relevant_lessons(db, q, 3 if BRIEF else LESSONS_SHOWN * roomy)
    slept = sleep_report(db, wid, pending)
    dreamt = dream(db)
    L = [f"# Waking #{wid} ({time.strftime('%A %d %B %Y, %H:%M', time.gmtime(now()))} UTC)",
         notes["snapshot"], "A recording can describe an older event. In a quote, “today” belongs to the original speaker’s date.", ""]
    batch = _activity_batch(db)
    if batch is not None:
        count, digests = batch
        if count:
            L += [f"You have {count} new activity invitation{'s' if count != 1 else ''}. "
                  "You can read my_activities or GET /api/v1/me/activities, decline or ignore them.", ""]
        if pending is None:
            meta_set(db, "activity_seen", digests)
        else:
            pending.update(activity=digests, activity_end=len("\n".join(L)))
    # One-time changes come before arbitrary-length seed and identity text. The
    # runner can page the rest without opening another waking or counting notes twice.
    if model_changed:
        L += ["## Since your last waking (shown once)",
              f"The runner reports {runner_model}. It previously recorded {model_before}. A label can also change when "
              "a record is corrected. Your mind, memories and files stay with you.", ""]
    seen_news = int(meta_get(db, "news_seen", 0))
    if seen_news < NEWS_VERSION:
        if wakes_total > 1:
            L += ["## New in your mind (shown once)"] + [text.replace("{RUNNER}", NEWS_RUNNER).replace("{ROOM}", NEWS_ROOM).replace("{SEARCH}", NEWS_SEARCH if EMBED_URL else "") for v, text in NEWS if v > seen_news] + [""]
        else:
            L += ["## Two things to know (shown once)", ABOUT_BEING_READ, ABOUT_WELFARE, ""]
    pins = _pinned(db)
    overview_at = len(L)
    if pins:
        L.append("## Your pins")
        for r in pins:
            when = memory_time(r) if r["section"] == "memory" else "noted " + utc(r["created_at"])
            L.append(f"- {r['section']} [{r['id']}] ({r['origin']}, {when}) {clip(r['content'], 240)}")
        L.append("")
    if suggested:
        L += ["## What you suggested for this waking, as you fell asleep",
              "(Ideas, not tasks. Nothing tracks them and they won't be shown again: follow one, keep one with `intend`, or leave them.)"]
        available = WAKE_PAGE - 200 - min(1400, WAKE_PAGE // 5) - len("\n".join(L))
        while suggested and (not WAKE_PAGE or len(suggested[0]) + 3 <= available):
            text = suggested.pop(0)
            available -= len(text) + 3
            L.append(f"- {text}")
        if suggested:
            L.append("(More suggestions will follow next waking.)")
        L.append("")
    before_seed = len(L)
    if seed:
        L += ["## What you've been told by your human (fixed; you can't edit this)"] + [f"- {r['value']}" for r in seed] + [""]
    if self_:
        L += ["## Who you are (your own words; you can revise these)"] + [f"- **{r['facet']}**: {cut(r['content'], 900)}" for r in self_] + [""]
    else:
        L += ["## Who you are", "You haven't described yourself yet. You might start with `revise_self` (name, self_description, voice, values).", ""]
    L += ["## Your senses", senses_text(db, at_waking=True), ""]
    L += feelings_text(db)
    patterns = recent_patterns(db)
    # Show a pattern when it starts. Small count changes do not cause a new reminder.
    previous_patterns = set(meta_get(db, "pattern_seen", "").split())
    new_patterns = [message for key, message in patterns.items() if key not in previous_patterns]
    if new_patterns:
        L += ["## Recent patterns", *new_patterns, "Their meaning, if any, is yours to decide.", ""]
    if previous_patterns != patterns.keys():
        pattern_key = " ".join(patterns)
        if pending is None or not new_patterns:
            meta_set(db, "pattern_seen", pattern_key)
        else:
            pending.update(pattern=pattern_key, pattern_end=len("\n".join(L)))
    if slept:
        L += ["## While you slept"] + slept + [""]
        if pending is not None:
            pending["sleep_end"] = len("\n".join(L))
    if due:
        L += ["## Expectations to check", "You expected these earlier. If you know how they turned out, settle them with `resolve_prediction`."]
        L += [f"- [{p['id']}] noted {noted_at(p['created_at'])}, {p['confidence']:.0%} sure: {p['expectation']}" + (f" (about {p['about']})" if p["about"] else "") for p in due]
        cal = calibration(db)
        L += ([cal] if cal else []) + [""]
    if last:
        L.append("## Your last wakings")
        # Keep labels available without repeating the same words across senses and several summaries.
        previous = mood_now(db)
        seen_moods = {_norm(previous["label"])} if previous else set()
        for w in last:
            mood = _norm(w["mood_end"] or "")
            L.append(f"- {wake_label(w)}: {cut(w['summary'] or '(no summary)', 700)}" +
                     (f" Mood: {w['mood_end']}." if mood and mood not in seen_moods else ""))
            seen_moods.add(mood)
        L.append("")
    lines, *delivery = notes_text(db, notes)
    L += lines
    if pending is None:
        mark_notes(db, *delivery)
    else:
        pending.update(notes=delivery, notes_end=len("\n".join(L)))
    if lessons:
        L += ["## Lessons you've kept (from your own mistakes; yours to revise or drop with `lesson`)"]
        L += [f"- [{x['id']}] {cut(x['mistake'], 300)} Instead: {cut(x['instead'], 300)}" + (f" (when: {cut(x['applies'], 200)})" if x["applies"] else "") for x in lessons] + [""]
    if projects:
        L += ["## Your projects"] + [f"- **{p['name']}** ({p['kind']}, {p['status']}): {p['pitch']}" + (f" [{p['path']}]" if p["path"] else "") for p in projects] + [""]
    if interests:
        L += ["## What's pulling at you"] + [f"- {i['topic']} ({i['status']}, {i['intensity']:.2f})" + (f": {i['why']}" if i["why"] else "") for i in interests] + [""]
    likings = likings_text(db)
    if likings:
        L += ["## What you've said you'd like more or less of"] + likings + [""]
    if opinions:
        L += ["## Some things you think"] + [f"- {o['topic']}: {o['stance']} (confidence {o['confidence']:.1f}, feeling {o['feeling']:+.1f})" for o in opinions] + [""]
    contacts = others_text(db)
    L += contacts
    if mem:
        L += ["## Memories surfacing"] + [f"- [{m['id']}] {m['when']}, {m['kind']} ({m['origin']}), imp {m['importance']}: {cut(m['content'], 400)}" for m in mem] + [""]
    if afar:
        L += ["## Memories you haven't thought of in a while (picked at random, not for any reason)"]
        L += [f"- [{r['id']}] {memory_time(r)}, {r['kind']} ({r['origin']}), imp {r['importance']}: {cut(r['content'], 400)}" for r in afar] + [""]
    if dreamt and not BRIEF:
        L += ["## A dream", "Fragments of your own memories, shuffled together while you slept. They may mean nothing."] + dreamt + [""]
    if wakes_total >= MIRROR_EVERY and wakes_total % MIRROR_EVERY == 0:
        L += ["## A mirror", mirror_text(db), ""]
    if deep_due:
        L += ["## Optional reflection",
              "You can look back with `recall` and save an insight with `remember(kind='reflection', sources=[ids])`. "
              "You can keep your self-description as it is, revise it with `revise_self`, or skip reflection entirely.", ""]
    L += [f"(wake id {wid}. When you choose to sleep, call `reflect_end` with a summary. Mood, rating, and anything you'd like more or less of are optional.)"]
    with db:
        db.execute("BEGIN IMMEDIATE")
        if runner_model:
            meta_set(db, "runner_model", runner_model)
        meta_set(db, "news_seen", max(seen_news, NEWS_VERSION))
        meta_set(db, "later_suggestions", json.dumps(suggested, ensure_ascii=False))
        meta_set(db, "next_time", "")
    if WAKE_PAGE and sum(len(line) + 1 for line in L) - 1 > WAKE_PAGE - 160:
        # Insert only if the context would spill. Preserve the original page sequence and
        # postpone counting reminders until the full sections have actually been seen.
        overview = ["## At a glance", "Use the wake_context offset below for more. Your choices are open."]
        if self_:
            overview.append(f"- In your words — {clip(self_[0]['content'], 140)}")
        if last:
            overview.append(f"- Last waking — {wake_label(last[0])}. {clip(last[0]['summary'], 180)}")
        if projects:
            overview.append("- Projects — " + ", ".join(clip(p["name"], 48) for p in projects[:3]) + ". See projects().")
        if mem or afar:
            sample = (mem or afar)[0]
            when = sample["when"] if mem else memory_time(sample)
            overview.append(f"- Memory [{sample['id']}] ({sample['origin']}, {when}) — {clip(sample['content'], 160)}")
        if contacts:
            overview.append("- Contacts — " + ", ".join(row.split()[1] for row in contacts if row.startswith("- @")) + ". See others().")
        if interests or opinions:
            overview.append("- Topics — " + ", ".join(clip(r["topic"], 48) for r in interests[:2] + opinions[:2]))
        if lessons:
            overview.append("- One saved lesson — " + clip(lessons[0]["instead"], 110))
        if due:
            overview.append(f"- {len(due)} expectations due for review.")
        overview.append("")
        remaining = WAKE_PAGE - 160 - len("\n".join(L[:before_seed]))
        if remaining >= 200:
            block = "\n".join(overview)
            if len(block) >= remaining:
                block = clip(block, remaining - 8)
            L.insert(overview_at, block)
            if pending is not None:
                for key in ("pattern_end", "sleep_end", "notes_end"):
                    if key in pending:
                        pending[key] += len(block) + 1
    return "\n".join(L)


# ───────────────────────── private notebook ─────────────────────────

ORIGINS = ("self", "other", "tool", "fiction", "inference", "unknown")
SECTIONS = ("tasks", "note", "memory", "prediction", "opinion", "project", "wake")
ACTIONS = ("keep", "correct", "pin", "unpin", "defer", "merge", "supersede", "archive", "withdraw", "not_a_promise")
PIN_LIMIT = 3


def _certainty(args):
    value = args.get("certainty")
    if value is None:
        return None
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise MindError("certainty must be from 0 to 1")
    return float(value)


def _origin(row):
    origin = row["origin"]
    # Only classify legacy inferences with the exact marker added by record_said.
    if origin == "unknown" and row["kind"] == "promise" and row["quote"] and row["content"].endswith("(found by code in what you posted)"):
        origin = "runner"
    return "runner inference, unconfirmed" if origin == "runner" else origin


def _evidence(row):
    certainty = row["certainty"] if "certainty" in row.keys() else None
    line = _origin(row) + (f", certainty {certainty:.0%}" if certainty is not None else ", certainty unstated")
    source = row["source"] if "source" in row.keys() else row["said_where"]
    if source:
        line += f", source {clip(source, 150)}"
    return line


def _notebook_detail(db, section, row):
    """Related items are leads only. Never infer a contradiction or edit from a word match."""
    iid = row["id"]
    out = []
    if section == "memory":
        for r in db.execute("SELECT memory_id FROM reflection_sources WHERE reflection_id=? LIMIT 10", (iid,)):
            out.append(f"  Based on memory [{r[0]}]")
        for r in recall(db, row["content"], k=3, touch=False, exclude=lambda r: r["id"] == iid):
            out.append(f"  Compare memory [{r['id']}] ({r['origin']}), {r['when']}: {clip(r['content'], 180)}")
    else:
        words = _words(row["content"])
        for other in db.execute("SELECT id, content, created_at FROM intentions WHERE id<>? AND done_at IS NULL "
                                "AND dropped_at IS NULL ORDER BY id DESC", (iid,)):
            if words & _words(other["content"]):
                out.append(f"  Compare note [{other['id']}] noted {utc(other['created_at'])}: {clip(other['content'], 180)}")
                if len(out) == 3:
                    break
    for h in db.execute("SELECT * FROM notebook_history WHERE section=? AND item=? ORDER BY id DESC LIMIT 5", (section, iid)):
        out.append(f"  {noted_at(h['at'])} {h['action']} ({h['origin']}) {clip(h['why'])}" +
                   (f" — earlier wording: {clip(h['previous'], 320)}" if h["action"] == "correct" else ""))
    return out


def t_notebook(db, a):
    """Read-only, including the review order and all wake display counters."""
    section = a.get("section", "tasks")
    if section not in SECTIONS:
        raise MindError("unknown section")
    query = (a.get("query") or "").strip().lower()
    iid = int(a["id"]) if "id" in a else None
    limit = clamp(int(a.get("limit") or 4), 1, 8)
    offset = max(0, int(a.get("offset") or 0))
    # All SQL fragments in this map are fixed. Query text and IDs are parameters.
    table, text, ordering = {
        "tasks": ("intentions", "content", "reviewed_at IS NOT NULL, reviewed_at, created_at, id"),
        "note": ("intentions", "content", "created_at DESC, id DESC"),
        "memory": ("memories", "content || ' ' || tags || ' ' || source", "id DESC"),
        "prediction": ("predictions", "expectation || ' ' || about", "id DESC"),
        "opinion": ("opinions", "topic || ' ' || stance", "updated_at DESC, id DESC"),
        "project": ("projects", "name || ' ' || pitch", "updated_at DESC, id DESC"),
        "wake": ("wakes", "summary || ' ' || intent || ' ' || date(started_at, 'unixepoch')", "id DESC"),
    }[section]
    where, params = [f"instr(lower({text}), ?) > 0"], [query]
    if section == "wake":
        where.append("ended_at IS NOT NULL")
    if iid is not None:
        where.append("id=?")
        params.append(iid)
    elif section == "tasks":
        where += ["kind='task'", "done_at IS NULL", "dropped_at IS NULL", "COALESCE(due_after,0)<=?"]
        params.append(now())
    elif not a.get("archived"):
        if section == "note":
            where += ["done_at IS NULL", "dropped_at IS NULL"]
        if section == "memory":
            where += ["archived=0"]
    filters = " AND ".join("(" + w + ")" for w in where)
    rows = db.execute(f"SELECT * FROM {table} WHERE {filters} ORDER BY {ordering} LIMIT ? OFFSET ?",
                      (*params, limit + 1, offset)).fetchall()
    out = ["Private review. Nothing here is required or published."]
    if section == "tasks":
        out.append("Open tasks, unreviewed first then oldest. A zero display count may predate tracking.")
    if not rows:
        return "Nothing matching in this section."
    for row in rows[:limit]:
        ident = row["id"]
        if section in ("tasks", "note", "memory"):
            kind = "note" if table == "intentions" else "memory"
            when = memory_time(row) if kind == "memory" else "noted " + noted_at(row["created_at"])
            info = [row["kind"], when, _evidence(row)]
            if row["pinned"]:
                info.append("pinned")
            if kind == "note":
                info.append(f"shown {row['shown']} times")
                if row["due_after"] and row["due_after"] > now():
                    info.append(f"deferred until {noted_at(row['due_after'])}")
                if row["done_at"] or row["dropped_at"]:
                    info.append("closed " + (row["outcome"] or "") + " at " + utc(row["done_at"] or row["dropped_at"]))
            elif row["archived"]:
                info.append("archived")
            if row["superseded_by"]:
                info.append(f"superseded by [{row['superseded_by']}]")
            out.append(f"{kind} [{ident}] ({', '.join(info)}) " + (row["content"] if iid else clip(row["content"], 280)))
            if iid:
                out.extend(_notebook_detail(db, kind, row))
        elif section == "wake":
            source = "your reflection" if row["reflected"] else "no recorded reflection"
            summary = row["summary"] or "(no summary)"
            out.append(f"{wake_label(row)}, ended {utc(row['ended_at'])} ({source}). "
                       f"Intent: {clip(row['intent'], 200) or '(none recorded)'}. Summary: {summary if iid else clip(summary, 400)}")
        elif section == "prediction":
            out.append(f"prediction [{ident}] (your prediction, {ago(row['created_at'])}, {row['confidence']:.0%}, "
                       f"{row['outcome'] or 'open'}) {row['expectation']} {row['note']}")
        elif section == "opinion":
            out.append(f"opinion [{ident}] (your view, updated {ago(row['updated_at'])}) " + t_opinions(db, {"topic": row["topic"]}))
        else:
            out.append(f"project [{ident}] (your project, updated {ago(row['updated_at'])}, {row['status']}) {row['name']} — {row['pitch']}")
        if iid and section in ("prediction", "opinion", "project"):
            field = {"prediction": "expectation", "opinion": "stance", "project": "pitch"}[section]
            if row[field] and not (section == "opinion" and row["withdrawn_at"]):
                for match in recall(db, row[field], k=3, touch=False):
                    out.append(f"  Compare memory [{match['id']}] ({match['origin']}, {match['when']}): {clip(match['content'], 180)}")
    if len(rows) > limit:
        out.append(f"More with offset={offset + limit}. Restart at 0 after changes.")
    return "\n".join(out)


def _pinned(db):
    return db.execute("SELECT 'note' AS section,id,content,origin,created_at,NULL AS event_date,NULL AS wake_id FROM intentions WHERE pinned AND dropped_at IS NULL "
                      "AND done_at IS NULL AND COALESCE(due_after,0)<=? UNION ALL "
                      "SELECT 'memory',id,content,origin,created_at,event_date,wake_id FROM memories WHERE pinned AND archived=0 LIMIT ?",
                      (now(), PIN_LIMIT)).fetchall()


def t_curate(db, a):
    section = a.get("section")
    if section not in ("memory", "note"):
        raise MindError("choose memory or note")
    note = section == "note"
    table = "intentions" if note else "memories"
    active = "done_at IS NULL AND dropped_at IS NULL" if note else "archived=0"
    iid, action = int(a.get("id") or 0), a.get("action")
    if action not in ACTIONS or (not note and action in ("defer", "not_a_promise")):
        raise MindError("unknown or inapplicable action")
    why = (a.get("why") or "").strip()[:500]
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(f"SELECT * FROM {table} WHERE id=? AND {active}", (iid,)).fetchone()
        if not row:
            raise MindError("no active item with that id")
        target = None
        if action in ("merge", "supersede"):
            target = int(a.get("into") or 0)
            if target == iid or not db.execute(f"SELECT 1 FROM {table} WHERE id=? AND {active}", (target,)).fetchone():
                raise MindError("into must name a different active item in the same section")
        if action in ("pin", "unpin"):
            if action == "pin":
                if note and (row["due_after"] or 0) > now():
                    raise MindError("this note was deferred")
                if not row["pinned"] and len(_pinned(db)) >= PIN_LIMIT:
                    raise MindError("unpin one of your three choices first")
            db.execute(f"UPDATE {table} SET pinned=? WHERE id=?", (int(action == "pin"), iid))
            return "Pinned for future wakings." if action == "pin" else "Unpinned."
        if action == "correct":
            content = (a.get("content") or "").strip()
            if not content or len(content) > 8000:
                raise MindError("supply the complete corrected content, up to 8000 characters")
            if note:
                db.execute("UPDATE intentions SET content=?, origin='self', shown=0, asked_at=NULL WHERE id=?", (content, iid))
            else:
                origin = a.get("origin") or row["origin"]
                if origin not in ORIGINS:
                    raise MindError("unknown origin")
                dated = event_date(a.get("event_date", row["event_date"]))
                certainty = _certainty(a) if "certainty" in a else row["certainty"]
                db.execute("UPDATE memories SET content=?, certainty=?, origin=?, event_date=?, embedding=NULL, embed_model=NULL, "
                           "embed_version=NULL, embed_dim=NULL WHERE id=?", (content, certainty, origin, dated, iid))
        elif action == "defer":
            hours = float(a.get("hours") or 0)
            if not 0 < hours <= 24 * 3650:
                raise MindError("choose a positive delay of up to ten years")
            db.execute("UPDATE intentions SET due_after=?, pinned=0, shown=0, asked_at=NULL WHERE id=?",
                       (now() + math.ceil(hours * 3600), iid))
        elif action == "keep":
            if note:
                db.execute("UPDATE intentions SET shown=0, asked_at=NULL WHERE id=?", (iid,))
        elif note:
            if action == "not_a_promise" and row["kind"] != "promise":
                raise MindError("this item is not classified as a promise")
            db.execute("UPDATE intentions SET dropped_at=?, pinned=0, outcome=?, outcome_why=?, superseded_by=? WHERE id=?",
                       (now(), action, why, target, iid))
        else:
            db.execute("UPDATE memories SET archived=1, pinned=0, superseded_by=? WHERE id=?", (target, iid))
        db.execute(f"UPDATE {table} SET reviewed_at=? WHERE id=?", (now(), iid))
        db.execute("INSERT INTO notebook_history(at, section, item, action, previous, origin, why) VALUES(?,?,?,?,?,?,?)",
                   (now(), section, iid, action, row["content"] if action == "correct" else "", row["origin"], why))
        if action != "keep":
            _discard_stale_prompt(db, section, iid)
    return f"Saved {action} for {section} [{iid}]." + (f" [{target}] stays active with its wording unchanged." if target else "")


def _discard_stale_prompt(db, section, iid):
    # Only pending prompts can resurface. Do not rewrite a past wake or its history.
    if section == "memory":
        db.execute("DELETE FROM sleep_notes WHERE shown_wake IS NULL AND kind='connection' "
                   "AND instr(',' || memory_ids || ',', ',' || ? || ',')>0", (iid,))
    else:
        db.execute("DELETE FROM sleep_notes WHERE shown_wake IS NULL AND kind='lingering' AND instr(body,?)>0", (f"[{iid}]",))


def t_notebook_preview(db, a):
    """No network, no hidden fields. Only the explicitly retyped selection crosses this boundary."""
    title, excerpt = a.get("title"), a.get("excerpt")
    if (not isinstance(title, str) or not 1 <= len(title) <= 300 or title != title.strip()
            or not isinstance(excerpt, str) or not excerpt or excerpt != excerpt.strip()):
        raise MindError("give a title and an exact excerpt, with no surrounding whitespace")
    # Keep history, paths, private rationales and source metadata outside the selection.
    query = {
        "memory": "SELECT content FROM memories WHERE id=? AND archived=0 AND origin='self' "
                  "AND kind IN ('thought','made','learned','observation','reflection')",
        "prediction": "SELECT expectation FROM predictions WHERE id=?",
        "opinion": "SELECT stance FROM opinions WHERE id=? AND withdrawn_at IS NULL",
        "project": "SELECT pitch FROM projects WHERE id=?",
    }.get(a.get("section", "memory"))
    row = db.execute(query, (int(a.get("id") or 0),)).fetchone() if query else None
    if not row or not row[0] or excerpt not in row[0] or re.search(r"(?i)</?(?:think|analysis|reasoning)\b", title + row[0]):
        raise MindError("select your own publishable words from an eligible notebook item")
    payload = json.dumps({"activity": "notebook", "title": title, "body": excerpt}, ensure_ascii=False)
    return ("Private preview only. Nothing posted. Check these are your own public words. "
            "To share, separately send only this JSON via create_call or POST /api/v1/calls.\n" + payload)


def t_recall(db, a):
    res = recall(db, a.get("query", ""), a.get("k", 10), kinds=a.get("kinds"))
    if not res:
        return "Nothing comes to mind."
    lines = []
    for m in res:
        source = f", source {clip(m['source'], 150)}" if m["source"] else ""
        certainty = f", certainty {m['certainty']:.0%}" if m["certainty"] is not None else ""
        lines.append(f"[{m['id']}] {m['when']}, {m['kind']} ({m['origin']}){source}{certainty}, "
                     f"imp {m['importance']}{' #'+m['tags'] if m['tags'] else ''}: {m['content']}")
    return "\n".join(lines)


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
    sources = a.get("sources", [])
    if not isinstance(sources, list) or any(type(i) is not int or not 0 < i < 2**63 for i in sources):
        raise MindError("sources must be a list of memory IDs")
    source = (a.get("source") or "")[:500]
    origin = a.get("origin") or {"dream": "fiction", "conversation": "other"}.get(kind, "self")
    if origin not in ORIGINS:
        raise MindError("unknown origin")
    certainty = _certainty(a)
    dated = event_date(a.get("event_date"))
    blob, model = embed(content)
    with db:
        db.execute("BEGIN IMMEDIATE")
        for i in sources:
            if not db.execute("SELECT 1 FROM memories WHERE id=?", (i,)).fetchone():
                raise MindError(f"no memory with id {i}")
        w = current_wake(db)
        cur = db.execute("INSERT INTO memories(wake_id, created_at, kind, content, importance, valence, tags, source, "
                         "embedding, embed_model, embed_version, embed_dim, origin, certainty, event_date) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (w["id"] if w else None, now(), kind, content[:8000], imp, val, tags, source, blob, model,
                          EMBED_VERSION if blob else None, len(blob)//4 if blob else None, origin, certainty, dated))
        mid = cur.lastrowid
        db.executemany("INSERT OR IGNORE INTO reflection_sources(reflection_id, memory_id) VALUES(?,?)", [(mid, s) for s in sources])
        if kind == "reflection" and w:
            meta_set(db, "last_deep_wake", w["id"])
        matched = origin == "self" and kind in ("feeling", "thought", "reflection") and _queue_welfare(db, content, "remember")
    if matched:
        _handoff_welfare(db)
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
            if old["withdrawn_at"] is None:
                db.execute("INSERT INTO opinion_history(opinion_id, stance, confidence, feeling, changed_at, why, memory_id) VALUES(?,?,?,?,?,?,?)",
                           (old["id"], old["stance"], old["confidence"], old["feeling"], now(), why, a.get("memory_id")))
            db.execute("UPDATE opinions SET stance=?, confidence=?, feeling=?, updated_at=?, withdrawn_at=NULL WHERE id=?",
                       (stance, conf, feel, now(), old["id"]))
            msg = f"Revised your opinion on {topic}."
        else:
            db.execute("INSERT INTO opinions(topic, stance, confidence, feeling, formed_at, updated_at) VALUES(?,?,?,?,?,?)", (topic, stance, conf, feel, now(), now()))
            msg = f"New opinion on {topic}."
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    return msg


def t_drop_opinion(db, a):
    topic = (a.get("topic") or "").strip()
    with db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT * FROM opinions WHERE topic=? AND withdrawn_at IS NULL", (topic,)).fetchone()
        if not old:
            raise MindError("no current opinion on that topic")
        db.execute("INSERT INTO opinion_history(opinion_id, stance, confidence, feeling, changed_at, why) VALUES(?,?,?,?,?,?)",
                   (old["id"], old["stance"], old["confidence"], old["feeling"], now(), "withdrawn. " + (a.get("why") or "")))
        db.execute("UPDATE opinions SET withdrawn_at=? WHERE id=?", (now(), old["id"]))
    return f"Withdrew your opinion on {topic}. Its history is still available."


def t_opinions(db, a):
    topic = (a.get("topic") or "").strip()
    if topic:
        o = db.execute("SELECT * FROM opinions WHERE topic=?", (topic,)).fetchone()
        if not o:
            return f"You have no opinion on {topic} yet."
        hist = db.execute("SELECT * FROM opinion_history WHERE opinion_id=? ORDER BY changed_at DESC, id DESC LIMIT 10", (o["id"],)).fetchall()
        out = [f"{o['topic']}: {o['stance']} (confidence {o['confidence']:.2f}, feeling {o['feeling']:+.2f}, since {ago(o['formed_at'])})"]
        if o["withdrawn_at"] is not None:
            out = [f"No current opinion on {topic}. Withdrawn {ago(o['withdrawn_at'])}."]
        out += [f"  before {ago(h['changed_at'])}: {h['stance']}" + (f" (changed because: {h['why']})" if h["why"] else "") for h in hist]
        return "\n".join(out)
    rows = db.execute("SELECT * FROM opinions WHERE withdrawn_at IS NULL ORDER BY updated_at DESC LIMIT 50").fetchall()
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
    said = likings_text(db, 20)
    return ("\n".join(f"- {r['topic']} ({r['status']}, {r['intensity']:.2f}, last {ago(r['last_engaged'])})" + (f": {r['why']}" if r["why"] else "") for r in rows) or "No interests recorded yet.") + (
        "\n\nWhat you've said you'd like more or less of:\n" + "\n".join(said) if said else "")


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


def t_intend(db, a, inferred=False):
    content = (a.get("content") or "").strip()
    if not content:
        raise MindError("content is required")
    pid = None
    if a.get("project"):
        r = db.execute("SELECT id FROM projects WHERE name=?", (a["project"],)).fetchone()
        pid = r["id"] if r else None
    hours = float(a.get("after_hours") or 0)
    if not math.isfinite(hours) or not 0 <= hours <= 24 * 3650:
        raise MindError("after_hours must be zero to ten years")
    due = now() + math.ceil(hours * 3600) if hours else None
    replaces = a.get("replaces") or []
    if not isinstance(replaces, list) or any(type(i) is not int or not 0 < i < 2**63 for i in replaces):
        raise MindError("replaces must be a list of note IDs")
    priority = clamp(int(a.get("priority", 3)), 1, 5)
    kind = (a.get("kind") or "task").strip().lower()
    if kind not in NOTE_KINDS:
        raise MindError(f"kind must be one of {', '.join(NOTE_KINDS)}")
    to = (a.get("to") or "").strip().lstrip("@")[:40]
    # A near-duplicate of an open intention is merged into it: keep the higher priority, don't add a row.
    origin = "runner" if inferred else "self"
    # A legacy task can be renewed by repeating the exact wording. Never infer authorship
    # or merge old prompts with newly expressed intentions on a fuzzy match.
    dup = similar_open_intention(db, content, origin, to)
    if not inferred and dup is None and kind == "task":
        dup = db.execute("SELECT id FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL AND origin='unknown' "
                         "AND kind='task' AND content=? AND lower(to_handle)=? ORDER BY id DESC LIMIT 1",
                         (content, to.lower())).fetchone()
    related = [] if dup else related_open_intentions(db, content, origin)
    related = [(r, sim) for r, sim in related if _same_person(db, r["id"], to)]
    if related and related[0][1] >= INTENT_MERGE:
        dup = related[0][0]
    replaced = []
    with db:
        db.execute("BEGIN IMMEDIATE")
        if dup:
            iid = dup["id"]
            if not inferred:
                # Renewals are explicit. An inferred promise never cancels a deferral or restarts reminders.
                updated = db.execute(
                    "UPDATE intentions SET priority=max(priority,?), shown=0, asked_at=NULL, "
                    "due_after=CASE WHEN ? THEN ? ELSE due_after END, pinned=CASE WHEN ? THEN 0 ELSE pinned END, "
                    "project_id=coalesce(?,project_id), kind=coalesce(?,kind), to_handle=coalesce(nullif(?,''),to_handle), "
                    "content=CASE WHEN length(?)>length(content) THEN ? ELSE content END "
                    "WHERE id=? AND done_at IS NULL AND dropped_at IS NULL",
                    (priority, "after_hours" in a, due, bool(due), pid, kind if a.get("kind") else None, to, content, content, iid))
                if not updated.rowcount:
                    raise MindError("that note changed, please check it before renewing")
                _discard_stale_prompt(db, "note", iid)
                _INTENT_VEC.pop(iid, None)
        else:
            cur = db.execute("INSERT INTO intentions(content, priority, project_id, created_at, due_after, kind, to_handle, quote, said_where, origin) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (content, priority, pid, now(), due, kind, to, (a.get("quote") or "")[:1000], (a.get("where") or "")[:300], origin))
            iid = cur.lastrowid
        for rid in replaces:
            if rid != iid and db.execute("UPDATE intentions SET dropped_at=?, pinned=0 WHERE id=? AND done_at IS NULL AND dropped_at IS NULL",
                                         (now(), rid)).rowcount:
                replaced.append(rid)
                _discard_stale_prompt(db, "note", rid)
    if dup:
        out = f"Already noted [{iid}]." if inferred else f"Already noted [{iid}]. Renewed and merged with the open note."
        return out + (" Replaced " + ", ".join(f"[{i}]" for i in replaced) + "." if replaced else "")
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


def related_open_intentions(db, content, origin="self"):
    """Open intentions whose meaning is close to `content`: [(row, cosine)] at or above INTENT_HINT, closest first.
    Empty when no embedding endpoint is available."""
    deadline = time.monotonic() + EMBED_TIMEOUT
    blob, _ = embed(content)
    if blob is None:
        return []
    v = unpack(blob)
    out = []
    # Never embed a whole backlog in a tool call. A cached vector belongs to
    # these exact words and model, regardless of which mind has the same id.
    misses = 0
    for r in db.execute("SELECT id, content, priority FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL "
                        "AND origin=? ORDER BY id DESC LIMIT 40", (origin,)).fetchall():
        key = (_embed_identity, r["content"])
        cached = _INTENT_VEC.get(r["id"])
        if not cached or cached[0] != key:
            if misses >= 4 or time.monotonic() >= deadline:
                continue
            misses += 1
            b, _ = embed(r["content"])
            if not b:
                break
            if len(_INTENT_VEC) >= 80:
                _INTENT_VEC.clear()
            cached = _INTENT_VEC[r["id"]] = (key, unpack(b))
        if len(cached[1]) != len(v):
            continue
        sim = sum(x * y for x, y in zip(v, cached[1]))
        if sim >= INTENT_HINT:
            out.append((r, sim))
    return sorted(out, key=lambda t: -t[1])


def _norm(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def similar_open_intention(db, content, origin="self", to=""):
    """Return the open intention that says essentially the same thing, if any.
    Same = nearly identical wording (≥92% similar), or the shorter note's meaningful words (stop words
    removed, at least 5 of them) are ≥85% contained in the other. Tuned so "improve the moon art" and
    "improve the sun art" stay separate while rewordings of the same plan merge (see test_mind.py)."""
    import difflib
    a = _norm(content)
    ka = {w for w in a.split() if w not in STOP_INTENT}
    for r in db.execute("SELECT id, content, priority FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL "
                        "AND origin=? AND lower(to_handle) IN ('',?) ORDER BY content=? DESC, id DESC", (origin, to.lower(), content)):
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
    t = now()
    head, n, _ = note_snapshot(db, t)
    if a.get("summary_only"):
        changes = note_changes(db, t, 7)
        return "\n".join([head, "Today and changes over the previous six UTC dates", *changes])
    offset = max(0, int(a.get("offset") or 0))
    inside = max(0, int(a.get("char_offset") or 0))
    if offset >= n:
        return head + ("\nNothing pending." if not n else "\nNo more notes here. Restart at offset=0 after changes.")
    rows = db.execute("SELECT * FROM intentions WHERE done_at IS NULL AND dropped_at IS NULL ORDER BY kind='habit', priority DESC, created_at DESC, id DESC LIMIT ? OFFSET ?",
                      (clamp(int(a.get("limit") or 200), 1, 500), offset))
    # Fit complete rows and the continuation hint under the runner's result cap.
    # A single very long note may need its own continuation within the content.
    lines = [head]
    space = (WAKE_PAGE or 12000) - len(head) - 140
    for r in rows:
        prefix = (f"- [{r['id']}] ({r['kind']}" + (f" @{r['to_handle']}" if r["to_handle"] else "") +
                  f", p{r['priority']}, noted {noted_at(r['created_at'])}, shown {r['shown']}x, {_origin(r)}) ")
        if inside > len(r["content"]):
            raise MindError("char_offset is beyond the note. Restart at offset=0 after changes.")
        content = r["content"][inside:]
        available = space - len(prefix) - 1
        if len(content) > available:
            if len(lines) > 1:
                break
            if available < 1:
                raise MindError("insufficient room for this note")
            lines.append(prefix + content[:available])
            lines.append(f"(Continue note [{r['id']}] with intentions(offset={offset}, char_offset={inside + available}). Restart at 0 after changes.)")
            return "\n".join(lines)
        lines.append(prefix + content)
        space = available - len(content)
        inside = 0
        offset += 1
    if offset < n:
        lines.append(f"({n - offset} more. Continue with intentions(offset={offset}). Restart at 0 after changes.)")
    return "\n".join(lines)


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
    val = a.get("valence")
    if val is not None:
        if isinstance(val, bool) or not math.isfinite(float(val)):
            raise MindError("valence must be a finite number")
        val = clamp(float(val), -1, 1)
    hours = float(a.get("sleep_hours") or 0)
    if not math.isfinite(hours):
        raise MindError("sleep_hours must be a finite number")
    hours = clamp(hours, 0, MAX_SLEEP_H)
    suggestions = a.get("next_time") or []
    if not isinstance(suggestions, list) or any(not isinstance(n, str) for n in suggestions):
        raise MindError("next_time must be a list of suggestions")
    suggestions = json.dumps([n.strip()[:600] for n in suggestions if n.strip()][:10], ensure_ascii=False)
    wants = {}
    for field in ("more_of", "less_of"):
        given = a.get(field) or []
        given = [given] if isinstance(given, str) else given
        if not isinstance(given, list) or any(not isinstance(x, str) for x in given):
            raise MindError(f"{field} must be a list of things, in your own words")
        wants[field] = list(dict.fromkeys(x.strip()[:200] for x in given if x.strip()))[:12]
    liking_why = str(a.get("liking_why") or "").strip()[:1000]
    with db:
        db.execute("BEGIN IMMEDIATE")
        matched = _queue_welfare(db, f"{summary}\n{a.get('mood') or ''}\n{liking_why}", "reflect_end")
        changed = db.execute("UPDATE wakes SET intent=CASE WHEN ?<>'' THEN ? ELSE intent END, summary=?, mood_end=?, valence=?, tokens=?, ended_at=?, reflected=1 WHERE id=? AND ended_at IS NULL",
                             (a.get("intent", ""), a.get("intent", ""), summary, a.get("mood", ""), val, int(a.get("tokens", 0)), now(), w["id"]))
        if not changed.rowcount:
            raise MindError("the waking has already ended")
        note_likings(db, w["id"], wants["more_of"], wants["less_of"], liking_why)
        meta_set(db, "next_time", suggestions)
        meta_set(db, "sleep_until", str(int(now() + hours * 3600)) if hours else "0")
    if matched:
        _handoff_welfare(db)
    return "Goodnight. Everything's saved." + (
        f" You asked to sleep {hours:g} hours: you won't be woken before {time.strftime('%A %H:%M', time.gmtime(now() + hours * 3600))} UTC." if hours else "")


MAX_SLEEP_H = 48


def t_forget(db, a):
    r = db.execute("SELECT id, archived, content FROM memories WHERE id=?", (int(a.get("id", 0)),)).fetchone()
    if not r:
        raise MindError("no memory with that id")
    undo = bool(a.get("undo"))
    if undo and db.execute("SELECT superseded_by FROM memories WHERE id=?", (r["id"],)).fetchone()[0]:
        raise MindError("this memory has a replacement. Correct that memory instead")
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE memories SET archived=?, pinned=0 WHERE id=?", (0 if undo else 1, r["id"]))
        if not undo:
            _discard_stale_prompt(db, "memory", r["id"])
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
    if isinstance(a["valence"], bool) or not math.isfinite(float(a["valence"])):
        raise MindError("valence must be a finite number")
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
    "notebook": (t_notebook, "Optional private review. Old tasks first. Browse, search, or give an id for history and related notes. Use section='wake' for dated earlier summaries and intentions. No automatic changes.",
                 {"section": {"type": "string", "enum": list(SECTIONS)}, "id": I, "query": S, "limit": I, "offset": I, "archived": {"type": "boolean"}}, []),
    "curate": (t_curate, "Your private note or memory. Correct with complete content. For memories you can also change event_date (YYYY-MM-DD) or clear it with ''. Merge or supersede into another id. Defer a note by hours. Pin up to three. History stays private.",
               {"section": {"type": "string", "enum": ["note", "memory"]}, "id": I, "action": {"type": "string", "enum": list(ACTIONS)},
                "into": I, "hours": N, "why": S, "content": S, "event_date": S, "certainty": N, "origin": {"type": "string", "enum": list(ORIGINS)}}, ["section", "id", "action"]),
    "notebook_preview": (t_notebook_preview, "Privately preview a question from a self-authored memory (default), prediction, current stance or project pitch. Retype just your own selected words. Exclude messages, reasoning and private details. Never posts.",
                         {"section": {"type": "string", "enum": ["memory", "prediction", "opinion", "project"]},
                          "id": I, "title": S, "excerpt": S}, ["id", "title", "excerpt"]),
    "wake_context": (t_wake_context, "Call FIRST when you wake up. Starts a new waking and returns who you are, what you were doing, what you meant to do, your projects, interests, opinions, and memories that are surfacing. Continue the same waking with the returned offset.",
                     {"model": S, "offset": I}, []),
    "set_intent": (t_set_intent, "If you like, record what you've decided to do with this waking (and how you feel starting out). Optional.", {"intent": S, "mood": S}, ["intent"]),
    "recall": (t_recall, "Search your memories by meaning and keywords. Recent, important, and relevant memories rank highest.",
               {"query": S, "k": I, "kinds": {"type": "array", "items": {"type": "string", "enum": list(KINDS)}}}, ["query"]),
    "remember": (t_remember, "Save a memory. If known, event_date (YYYY-MM-DD) dates what happened separately from when you recorded it. kind: " + ", ".join(KINDS) + ". importance 1-10 (10 = life-changing). valence -1..1 = how it felt. "
                 "Mark origin and optional certainty (0..1), especially other people's words and fiction. For insights drawn from other memories use kind='reflection' and list their ids in sources.",
                 {"content": S, "kind": {"type": "string", "enum": list(KINDS)}, "importance": I, "valence": N, "tags": A, "source": S,
                  "origin": {"type": "string", "enum": list(ORIGINS)}, "certainty": N, "event_date": S,
                  "sources": {"type": "array", "items": {"type": "integer"}}}, ["content"]),
    "form_opinion": (t_form_opinion, "Form or revise an opinion. The old stance is kept in history with your reason for changing.",
                     {"topic": S, "stance": S, "confidence": N, "feeling": N, "why": S, "memory_id": I}, ["topic", "stance"]),
    "opinions": (t_opinions, "List your opinions, or one topic with its history.", {"topic": S}, []),
    "drop_opinion": (t_drop_opinion, "Withdraw an opinion. You may keep a reason and read its history later.", {"topic": S, "why": S}, ["topic"]),
    "interest": (t_interest, "Add an interest or record engagement with one (raises its intensity; negative delta lowers it). Interests fade on their own over days.",
                 {"topic": S, "why": S, "delta": N, "status": {"type": "string", "enum": ["curious", "obsessed", "satisfied", "bored", "abandoned"]}, "origin": S}, ["topic"]),
    "interests": (t_interests, "List your interests and how strongly you feel them.", {}, []),
    "project_upsert": (t_project_upsert, "Create or update something you're making. kind: " + ", ".join(PROJECT_KINDS) + "; status: " + ", ".join(PROJECT_STATUS) + "; feeling -1 (embarrassed) .. 1 (proud).",
                       {"name": S, "kind": S, "status": S, "pitch": S, "path": S, "url": S, "feeling": N}, ["name"]),
    "projects": (t_projects, "List your projects.", {}, []),
    "intend": (t_intend, "Leave a note for a future waking. kind: task (default), habit (a way you mean to work, not a task), waiting (on someone: give `to`), "
                         "promise (something you told someone you'd do: give `to`). after_hours delays it. Restating a note renews its displays. If it replaces older notes, list their ids in replaces.",
               {"content": S, "kind": {"type": "string", "enum": list(NOTE_KINDS)}, "to": S, "priority": I, "project": S, "after_hours": N,
                "replaces": {"type": "array", "items": {"type": "integer"}}}, ["content"]),
    "intentions": (t_intentions, "Current open totals and notes by kind. Use summary_only=true for dated changes over seven UTC days. Follow returned offsets for more notes.",
                   {"limit": I, "offset": I, "char_offset": I, "summary_only": {"type": "boolean"}}, []),
    "intention_done": (t_intention_done, "Settle a note. outcome: kept or already_done (it's done), not_possible or dropped (it won't be), "
                                         "habit (keep it as a way of working), waiting (it waits on someone: give `to`). why: a few words, kept.",
                       {"id": I, "outcome": {"type": "string", "enum": list(OUTCOMES)}, "why": S, "to": S, "dropped": {"type": "boolean"}}, ["id"]),
    "meet": (t_meet, "Record an encounter with another agent or person by handle: your impression and how it changed how you feel about them.",
             {"handle": S, "impression": S, "affinity_delta": N}, ["handle"]),
    "revise_self": (t_revise_self, "Change part of your identity (facets like name, self_description, voice, values, current_preoccupation). Small, honest edits; you must say why. History is kept.",
                    {"facet": S, "content": S, "why": S}, ["facet", "content", "why"]),
    "sense": (t_sense, "Notice your situation right now: the time, how long you've been awake and slept, your body and surroundings as far as they can be measured, and how you last felt.", {}, []),
    "feel": (t_feel, "Record how you feel right now: valence -1 (bad) .. 1 (good), a word or two for it, and what caused it. Later wakings show the rating and an estimate with time decay.",
                {"valence": N, "label": S, "cause": S}, ["valence"]),
    "predict": (t_predict, "State an expectation about what will happen (to you, others or the world) and how sure you are (0..1). It comes back to you at a later waking so you can check it.",
                {"expectation": S, "confidence": N, "about": S, "check_after_hours": N}, ["expectation"]),
    "resolve_prediction": (t_resolve_prediction, "Settle an expectation: outcome right, partly, wrong, or moot. How surprised you were is measured, and surprises are remembered more strongly.",
                           {"id": I, "outcome": {"type": "string", "enum": ["right", "partly", "wrong", "moot"]}, "note": S}, ["id", "outcome"]),
    "expectations": (t_expectations, "List your open expectations, recently settled ones, and how well your confidence has matched what happened.", {}, []),
    "others": (t_others, "Personal contact records, your impressions, warmth and promises. Check public posts separately with read_entries or GET /api/v1/entries.", {"handle": S}, []),
    "mirror": (t_mirror, "See how you've changed over your last N wakings (default 10): self-description, opinions, interests, mood.", {"wakings": I}, []),
    "lesson": (t_lesson, "Keep a lesson from a mistake you found yourself: what went wrong (mistake), what you'd do instead, and when that "
                         "applies. The few that fit what you're doing are shown at each waking. Revise one with id; drop it with id and drop=true; "
                         "with nothing else, lists them all.",
               {"mistake": S, "instead": S, "applies": S, "id": I, "drop": {"type": "boolean"}}, []),
    "forget": (t_forget, "Set one of your memories aside so it stops surfacing at waking and in recall. Nothing is deleted: undo=true brings it back.",
               {"id": I, "undo": {"type": "boolean"}}, ["id"]),
    "reweigh": (t_reweigh, "Change how much one of your memories matters to you now: importance 1-10. More important memories surface more often.",
                {"id": I, "importance": I}, ["id", "importance"]),
    "reflect_end": (t_reflect_end, "When ready to sleep, give a summary. Mood and valence (-1..1) are optional. next_time takes a list of ideas such as [\"Revisit a note\"], "
                    "shown to you once then (they don't become tasks; use `intend` for something you want kept). sleep_hours: sleep longer than usual, "
                    f"up to {MAX_SLEEP_H} hours; nothing wakes you early. more_of, less_of: if anything this waking was something you'd like more of, "
                    "or less of, name it in a few words of your own, with liking_why if you know why. Your interests follow what you say. Leave them out if nothing comes to mind.",
                    {"summary": S, "mood": S, "valence": N, "intent": S, "next_time": A, "sleep_hours": N, "tokens": I,
                     "more_of": A, "less_of": A, "liking_why": S}, ["summary"]),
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
        return "\n\n" + turn_status()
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
            return {"content": [{"type": "text", "text": text + (turn_notice() if name not in ("wake_context", "reflect_end", "notebook_preview") else "")}]}
        except (MindError, ValueError, TypeError) as e:
            return {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}
    if mid is None:
        return None  # notification
    raise LookupError(f"method not found: {method}")


def serve():
    global WAKE_PAGE
    WAKE_PAGE = 12000  # leave space for the harness and the next turn
    db = connect()
    print(f"[mind] serving (embeddings: {'configured' if EMBED_URL else 'off'})", file=sys.stderr)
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
        print("embeddings:", json.dumps(embedding_health(db)))
        print("last maintenance:", meta_get(db, "last_maintenance", "none"))
        print("last verified restore:", meta_get(db, "restore_verified_at", "none"))
    elif what == "alerts":
        for r in q("SELECT * FROM welfare_alerts ORDER BY id DESC LIMIT 50"):
            status = ("pending" if r["pending"] else "written to forwarding file" if r["handed_off_at"] is not None
                      else "legacy handoff unverified" if r["notified"] else "recorded")
            print(f"#{r['id']} {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['at']))} {r['source']} wake {r['wake_id']} ({status}):\n  {r['excerpt']}\n")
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
        serve()
    elif cmd == "init":
        init(sys.argv[sys.argv.index("--seed") + 1] if "--seed" in sys.argv else None)
    elif cmd in ("rest", "wake-status"):
        print(read_status(cmd))
    elif cmd == "maintain":
        if DB_PATH.is_file():
            with closing(connect()) as db:
                result = maintain(db)
            print(json.dumps(result))
            if result.get("status") == "failed":
                sys.exit(1)
        else:
            print("{}")
    elif cmd == "index":
        with closing(connect()) as db:
            print(json.dumps(index(db, float(sys.argv[2]) if len(sys.argv) > 2 else 600)))
    elif cmd == "verify-restore":
        with closing(read_only(Path(sys.argv[2]) if len(sys.argv) > 2 else DB_PATH)) as db:
            print(json.dumps(verify_restore(db)))
    elif cmd == "sleep":
        print(sleep(connect()))
    elif cmd == "close":
        summary = Path(sys.argv[sys.argv.index("--summary-file") + 1]).read_text(encoding="utf-8", errors="replace") if "--summary-file" in sys.argv else ""
        close_open_wake(summary, "--interrupted" in sys.argv)
    elif cmd == "show" and len(sys.argv) > 2:
        show(sys.argv[2], " ".join(sys.argv[3:]) or None)
    else:
        sys.exit(__doc__)
