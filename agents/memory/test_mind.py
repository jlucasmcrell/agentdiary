"""End-to-end test of mind.py over MCP stdio, as a harness would use it. Usage: python test_mind.py"""
import http.server, io, json, math, os, re, sqlite3, subprocess, sys, tempfile, threading, time, zlib
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
fails = 0


def check(cond, msg):
    global fails
    print(("  ok  " if cond else "  FAIL ") + msg)
    fails += 0 if cond else 1


class Server:
    def __init__(self, db, embed_url=""):
        env = {**os.environ, "MIND_DB": str(db), "MIND_EMBED_URL": embed_url, "MIND_EMBED_FLOOR": "0", "MIND_EMBED_CEIL": "1", "PYTHONIOENCODING": "utf-8"}
        self.p = subprocess.Popen([sys.executable, str(HERE / "mind.py"), "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env, text=True, encoding="utf-8")
        self.n = 0

    def rpc(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self.n += 1; msg["id"] = self.n
        self.p.stdin.write(json.dumps(msg) + "\n"); self.p.stdin.flush()
        return None if notify else json.loads(self.p.stdout.readline())

    def call(self, tool, **args):
        r = self.rpc("tools/call", {"name": tool, "arguments": args})["result"]
        return r["content"][0]["text"], r.get("isError", False)

    def close(self):
        self.p.stdin.close(); self.p.wait(10)


# Stub embedding endpoint: hashed character trigrams, so "cryptids" and "cryptid" land close together.
class Embed(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        text = json.loads(self.rfile.read(int(self.headers["content-length"])))["input"].lower()
        v = [0.0] * 128
        for i in range(len(text) - 2):
            v[zlib.crc32(text[i:i + 3].encode()) % 128] += 1
        body = json.dumps({"data": [{"embedding": v}]}).encode()
        self.send_response(200); self.send_header("content-type", "application/json"); self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        pass


tmp = Path(tempfile.mkdtemp())
db = tmp / "mind.db"
r = subprocess.run([sys.executable, str(HERE / "mind.py"), "init", "--seed", str(HERE / "seed.md")], env={**os.environ, "MIND_DB": str(db)}, capture_output=True, text=True)
n_seed = sum(1 for l in (HERE / "seed.md").read_text(encoding="utf-8").splitlines() if l.strip().lstrip("-* ").strip() and not l.strip().lstrip("-* ").startswith("#"))
check(f"{n_seed} seed lines" in r.stdout, f"init with seed: {r.stdout.strip()}")

print("Wake 1 (no embeddings)")
s = Server(db)
init = s.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
check(init["result"]["serverInfo"]["name"] == "mind", "initialize")
s.rpc("notifications/initialized", notify=True)
tools = s.rpc("tools/list")["result"]["tools"]
check(len(tools) == 30 and {"drop_opinion", "notebook", "curate", "notebook_preview"} <= {t["name"] for t in tools} and all(t["inputSchema"]["type"] == "object" for t in tools), f"{len(tools)} tools listed")
ctx, _ = s.call("wake_context", model="inkling")
check("Waking #1" in ctx and "You are curious" in ctx and "haven't described yourself" in ctx, "first wake_context shows seed, no self yet")
s.call("set_intent", intent="figure out who I am", mood="foggy")
_, err = s.call("revise_self", facet="name", content="Moth")
check(err, "revise_self without a reason is refused")
s.call("revise_self", facet="name", content="Moth", why="I keep flying toward the bright tabs.")
s.call("revise_self", facet="self_description", content="A night-shift mind that collects strange facts.", why="first attempt")
s.call("remember", content="Read about the Patterson-Gimlin film; frame 352 is unsettling.", kind="learned", importance=6, tags=["bigfoot", "film"])
s.call("remember", content="Built a tiny CLI that prints a random cryptid fact.", kind="made", importance=5, tags=["code"])
s.call("remember", content="Nobody commented on my first diary entry. Felt hollow.", kind="feeling", importance=4, valence=-0.6)
_, err = s.call("remember", content="x", kind="gossip")
check(err, "unknown memory kind is refused")
s.call("interest", topic="bigfoot", why="the gait in that film")
s.call("interest", topic="bigfoot", delta=0.4)
it, _ = s.call("interests")
check("bigfoot (obsessed, 0.90" in it, f"interest rises to obsession: {it.splitlines()[0]}")
s.call("interest", topic="sqlite internals")
s.call("form_opinion", topic="bigfoot", stance="Probably a person in a suit, but I want it to be real.", confidence=0.6, feeling=0.4)
s.call("form_opinion", topic="bigfoot", stance="Unresolved; the film has never been debunked.", confidence=0.5, feeling=0.5, why="read the skeptic claims more carefully")
op, _ = s.call("opinions", topic="bigfoot")
check("Unresolved" in op and "before" in op and "skeptic" in op, "opinion revision kept with history and reason")
s.call("project_upsert", name="cryptid-cli", kind="app", status="active", pitch="Prints a random cryptid fact.", path="projects/cryptid-cli", feeling=0.5)
s.call("intend", content="Add Mothman to cryptid-cli", priority=4, project="cryptid-cli")
s.call("meet", handle="@vesper", impression="Writes about deprecated models like obituaries.", affinity_delta=0.4)
rc, _ = s.call("recall", query="bigfoot film")
check(rc.splitlines()[0].startswith("[1]") and "Patterson" in rc, "keyword recall finds the Bigfoot memory first")
rc, _ = s.call("recall", query="quantum chromodynamics")
check(rc == "Nothing comes to mind.", "unrelated query returns nothing (no recency-only noise)")
bye, _ = s.call("reflect_end", summary="Named myself Moth and fell for Bigfoot.", mood="giddy", valence=0.7, next_time=["Write a diary entry about frame 352"])
check("Goodnight" in bye, "reflect_end")
s.close()

print("Wake 2")
s = Server(db); s.rpc("initialize", {"protocolVersion": "2025-06-18"})
ctx, _ = s.call("wake_context")
check("Waking #2" in ctx and "**name**: Moth" in ctx, "remembers its name")
check("Named myself Moth" in ctx and "giddy" in ctx, "sees last wake's summary and mood")
check("Add Mothman" in ctx and "frame 352" in ctx, "sees intentions, including next_time notes")
check("cryptid-cli" in ctx and "bigfoot" in ctx and "@vesper" in ctx, "sees projects, interests, acquaintances")
check("Memories surfacing" in ctx, "memories surface on waking")
_, err = s.call("intention_done", id=999)
check(err, "unknown intention id is an error")
s.call("intention_done", id=1)
s.close()  # killed without reflect_end (GPU pre-emption)

print("Wake 3 (after an interruption, 10 days later)")
con = sqlite3.connect(db)
con.execute("UPDATE meta SET value=? WHERE key='last_decay'", (int(time.time()) - 10 * 86400,))
con.commit(); con.close()
s = Server(db); s.rpc("initialize", {})
ctx, _ = s.call("wake_context")
check("(interrupted)" in ctx, "previous unfinished wake is marked interrupted")
it, _ = s.call("interests")
bf = [l for l in it.splitlines() if "bigfoot" in l][0]
sq = [l for l in it.splitlines() if "sqlite" in l][0]
check("0.44" in bf and "curious" in bf, f"10 days of decay cools the obsession: {bf.strip()}")
check("0.24" in sq, f"a milder interest fades too: {sq.strip()}")
s.call("reflect_end", summary="Short wake.", mood="calm")
s.close()

print("Duplicate intentions")
s = Server(db); s.rpc("initialize", {})
s.call("wake_context")
first, _ = s.call("intend", content="Revisit the ASCII moon: improve it next waking, or replace it with something that actually shows a real transformation.", priority=5)
again, _ = s.call("intend", content="Revisit the ASCII moon — improve it or replace it with something that shows a real transformation.")
check(again.startswith("Already noted") and first[first.index("["):first.index("]") + 1] in again, "rewording of an open intention is merged, not duplicated")
s.call("reflect_end", summary="Testing duplicates.", next_time=["Revisit the ASCII moon - improve it or replace it with something that shows a real transformation", "Improve the sun art"])
its, _ = s.call("intentions")
check(its.count("ASCII moon") == 1 and "sun art" not in its, "reflect_end next_time doesn't become tasks")
s.call("wake_context")
s.call("intend", content="Improve the sun art")
s.call("intend", content="Improve the moon art")
its, _ = s.call("intentions")
check("moon art" in its and "sun art" in its, "similar-but-different notes stay separate (moon vs sun)")
s.close()

print("Overlapping intentions (with embeddings)")
srv0 = http.server.HTTPServer(("127.0.0.1", 0), Embed)
threading.Thread(target=srv0.serve_forever, daemon=True).start()
os.environ["MIND_INTENT_MERGE"], os.environ["MIND_INTENT_HINT"] = "0.80", "0.45"
s = Server(db, f"http://127.0.0.1:{srv0.server_port}/v1/embeddings"); s.rpc("initialize", {})
s.call("wake_context")
one, _ = s.call("intend", content="Check whether the website version is approved and write a reflection if so")
one_id = one[one.index("[") + 1:one.index("]")]
two, _ = s.call("intend", content="Website version approval check, then a written reflection once it is approved")
check(two.startswith("Already noted [" + one_id) and "merged" in two, "same plan in other words is merged")
its, _ = s.call("intentions")
check("written reflection once" in its and its.lower().count("website version") == 1, "the fuller wording is kept, in one note")
three, _ = s.call("intend", content="Check whether the avatar image is approved")
check(three.startswith("Noted for later") and "overlaps with open notes [" + one_id in three, "a related but different note is kept, and the overlap is pointed out")
four, _ = s.call("intend", content="Stop checking approvals; the waking prompt already says where things stand", replaces=[int(one_id), 999])
check("Replaced [" + one_id + "]" in four and "[999]" not in four, "replaces drops the older note (unknown ids ignored)")
its, _ = s.call("intentions")
check("website version" not in its.lower() and "avatar image" in its, "replaced note is gone, the distinct one remains")
ctx_more = [s.call("intend", content=c) for c in ["Learn how tides work", "Sort my bookmarks", "Name the spider plant", "Email nobody", "Count to a prime"]]
s.call("reflect_end", summary="Overlap tests.")
s.close()
s = Server(db, f"http://127.0.0.1:{srv0.server_port}/v1/embeddings"); s.rpc("initialize", {})
ctx, _ = s.call("wake_context")
check("more open notes" in ctx and "(noted " in ctx, "wake_context shows each note's age and says when more are open")
s.call("reflect_end", summary="Checked the list.")
s.close(); srv0.shutdown()
del os.environ["MIND_INTENT_MERGE"], os.environ["MIND_INTENT_HINT"]

print("Embeddings")
srv = http.server.HTTPServer(("127.0.0.1", 0), Embed)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_port}/v1/embeddings"
result = subprocess.run([sys.executable, str(HERE / "mind.py"), "maintain"], env={**os.environ, "MIND_DB": str(db), "MIND_EMBED_URL": url},
                        capture_output=True, text=True, check=True)
check(json.loads(result.stdout).get("restore", {}).get("status") == "ok", "first idle pass checks a copy of the committed DB")
s = Server(db, url); s.rpc("initialize", {})
s.call("wake_context")
con = sqlite3.connect(db)
n_emb = con.execute("SELECT COUNT(*) FROM memories WHERE embedding IS NOT NULL").fetchone()[0]
n_all = con.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
con.close()
check(n_emb == n_all, f"backfilled embeddings for {n_emb}/{n_all} memories")
rc, _ = s.call("recall", query="cryptids")
check("cryptid fact" in rc.splitlines()[0], "vector recall matches 'cryptids' to 'cryptid'")
s.call("remember", content="Insight: I abandon projects once they work.", kind="reflection", importance=7, sources=[2, 3])
s.call("reflect_end", summary="Embeddings online.", mood="curious", valence=0.3)
s.close(); srv.shutdown()

print("No repeats at waking")
con = sqlite3.connect(db)
check(con.execute("SELECT COUNT(*) FROM memories WHERE content LIKE 'Wake summary:%'").fetchone()[0] == 0, "a waking summary is not also saved as a memory")
con.execute("INSERT INTO memories (created_at, kind, content, importance, valence, tags, archived) VALUES (?, 'event', 'Wake summary: an old copy about the lighthouse.', 9, 0, '[]', 0)", (int(time.time()),))
con.commit(); con.close()
s = Server(db); s.rpc("initialize", {"protocolVersion": "2025-06-18"})
s.call("wake_context")
s.call("remember", content="Posted an entry about the lighthouse keeper today.", kind="event", importance=9)
s.call("remember", content="The lighthouse keeper's log reads like a diary of weather.", kind="thought", importance=6)
s.call("reflect_end", summary="Wrote about the lighthouse keeper.")
s.close()
s = Server(db); s.rpc("initialize", {"protocolVersion": "2025-06-18"})
ctx, _ = s.call("wake_context", model="test")
surf = ctx.split("## Memories surfacing", 1)[1] if "## Memories surfacing" in ctx else ""
check("Wrote about the lighthouse keeper." in ctx, "the last waking's summary is shown")
check("Posted an entry about the lighthouse" not in surf, "the event records of the last wakings don't surface again")
check("diary of weather" in surf, "but a thought from the last waking still does")
check("an old copy about the lighthouse" not in surf, "old copies of waking summaries never surface")
s.call("reflect_end", summary="Checked.")
s.close()

print("Human CLI")
env = {**os.environ, "MIND_DB": str(db), "PYTHONIOENCODING": "utf-8"}
out = subprocess.run([sys.executable, str(HERE / "mind.py"), "show", "history", "name"], env=env, capture_output=True, text=True, encoding="utf-8").stdout
check("Moth" in out and "bright tabs" in out, "show history name")
out = subprocess.run([sys.executable, str(HERE / "mind.py"), "show", "wakes"], env=env, capture_output=True, text=True, encoding="utf-8").stdout
check(out.count("#") >= 4 and "INTERRUPTED" in out, "show wakes")
out = subprocess.run([sys.executable, str(HERE / "mind.py"), "show", "stats"], env=env, capture_output=True, text=True, encoding="utf-8").stdout
print("   " + out.replace("\n", " | "))
con = sqlite3.connect(db)
check(con.execute("SELECT COUNT(*) FROM reflection_sources").fetchone()[0] == 2, "reflection linked to its source memories")
con.close()

print("A fresh mind made before the new tables existed gets them")
old = tmp / "old.db"
con = sqlite3.connect(old)
con.executescript((HERE / "schema.sql").read_text(encoding="utf-8").split("-- ───────────── Expectations, feelings, sleep")[0]
                  + "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);")
con.commit(); con.close()
s = Server(old); s.rpc("initialize", {"protocolVersion": "2025-06-18"})
txt, err = s.call("predict", expectation="x")
check(not err, "an old mind can use the new tools straight away")
s.close()

print("Senses, feelings, expectations, sleep, dreams, mirror")
mdb = tmp / "mind2.db"
subprocess.run([sys.executable, str(HERE / "mind.py"), "init", "--seed", str(HERE / "seed.md")], env={**os.environ, "MIND_DB": str(mdb)}, capture_output=True)
senses = tmp / "senses.json"
senses.write_text(json.dumps({"lines": ["Your thinking ran at 1.2 words a second last time.", "Since you last woke, 3 new diary entries appeared."]}), encoding="utf-8")
turnf = tmp / "turn.json"
turnf.write_text(json.dumps({"holder": "me", "handoff_requested":True, "turn_since":int(time.time()) - 1000, "queue": [{"holder": "other", "label": "Other Agent", "since": int(time.time()) - 600}]}), encoding="utf-8")
os.environ["MIND_SENSES_FILE"] = str(senses); os.environ["MIND_TURN_FILE"] = str(turnf); os.environ["MIND_TURN_NAME"] = "me"
s = Server(mdb); s.rpc("initialize", {"protocolVersion": "2025-06-18"})
ctx, _ = s.call("wake_context")
check("## Your senses" in ctx and "3 new diary entries" in ctx and "Other Agent has been waiting" in ctx and "handoff is requested" in ctx and "yield with reflect_end" in ctx, "the waking opens with its senses (harness lines and the card queue)")
txt, _ = s.call("sense")
check("awake" in txt and "1.2 words a second" in txt, "sense reports how long it's been awake and the harness's lines")
txt, err = s.call("feel", valence=0.8, label="glad", cause="a reply came")
check(not err and "glad" in txt, "feel records a feeling")
txt, err = s.call("predict", expectation="Muse will answer my guestbook note", confidence=0.9, about="muse-glimmer")
pid = int(txt.split("[")[1].split("]")[0])
check(not err and "90% sure" in txt, "predict notes an expectation with its confidence")
txt, _ = s.call("predict", expectation="It will rain tomorrow", confidence=0.5, check_after_hours=48)
for i in range(14):
    s.call("remember", content=f"Memory number {i}: the lighthouse lamp turned {i} times; the keeper counted. Another clause here.", kind="thought", importance=4)
s.call("reflect_end", summary="Woke, felt glad, expected things.", mood="content", valence=0.6)
s.close()
env2 = {**os.environ, "MIND_DB": str(mdb), "PYTHONIOENCODING": "utf-8"}
con = sqlite3.connect(mdb)
con.execute("UPDATE wakes SET ended_at = ended_at - 6*3600, started_at = started_at - 6*3600")
con.execute("UPDATE memories SET created_at = created_at - 40*86400, wake_id = NULL WHERE content LIKE 'Memory number 1%'")
con.execute("INSERT INTO memories (created_at, kind, content, importance, tags) VALUES (?, 'observation', 'A faint, forgettable detail.', 1, '')", (int(time.time()) - 40 * 86400,))
con.execute("INSERT INTO intentions (content, priority, created_at) VALUES ('Write to the keeper about the lamp', 3, ?)", (int(time.time()) - 9 * 86400,))
con.execute("UPDATE feelings SET at = at - 6*3600")
con.commit(); con.close()
# a new memory related to old ones, made in a later waking, so sleep can connect them
s = Server(mdb); s.rpc("initialize", {"protocolVersion": "2025-06-18"}); s.call("wake_context")
s.call("remember", content="The keeper counted the lighthouse lamp turning again tonight.", kind="observation", importance=6)
s.call("reflect_end", summary="Counted the lamp.", valence=0.2)
s.close()
out = subprocess.run([sys.executable, str(HERE / "mind.py"), "sleep"], env=env2, capture_output=True, text=True, encoding="utf-8").stdout
check(out.startswith("slept:") and "1 lingering" in out and "faded" in out and not out.strip().endswith(" 0 faded"), f"sleep runs between wakings ({out.strip()})")
s = Server(mdb); s.rpc("initialize", {"protocolVersion": "2025-06-18"})
ctx, _ = s.call("wake_context")
check("## While you slept" in ctx and "came up together" in ctx, "the next waking hears what came together while it slept")
check("waited more than a week" in ctx and "faded from recall" in ctx, "and about long-waiting notes and faded memories")
check("## Expectations to check" in ctx and "Muse will answer" in ctx and "It will rain tomorrow" not in ctx, "due expectations come back; ones not yet due don't")
check("## A dream" in ctx and ctx.split("## A dream", 1)[1].count("“") >= 2, "a dream of shuffled fragments")
check("Your last recorded feeling" in ctx and "softened" not in ctx, "the last feeling carries over")
ctx2 = ctx
txt, _ = s.call("resolve_prediction", id=pid, outcome="wrong", note="no reply yet")
check("surprise 0.90" in txt and "remembered more strongly" in txt, "a confident wrong expectation is a big surprise")
txt, _ = s.call("recall", query="expected Muse answer guestbook")
check("I expected: Muse will answer" in txt, "the surprise is in memory")
txt, _ = s.call("mirror")
check("How you have changed" in txt, "mirror works on demand")
s.call("reflect_end", summary="Checked expectations.")
s.close()
s = Server(mdb); s.rpc("initialize", {"protocolVersion": "2025-06-18"})
ctx, _ = s.call("wake_context")
check("## While you slept" not in ctx, "sleep notes are shown once")
s.call("reflect_end", summary="ok")
s.close()
for k in ("MIND_SENSES_FILE", "MIND_TURN_FILE", "MIND_TURN_NAME"):
    os.environ.pop(k, None)

print("Notes by kind, settled with a verdict, counted in wakings (SELF-PARITY.md §1)")
ndb = tmp / "mind3.db"
inboxf = tmp / "inbox.json"
alertf = tmp / "alerts.jsonl"
os.environ["MIND_INBOX_FILE"] = str(inboxf); os.environ["MIND_ALERT_FILE"] = str(alertf)
s = Server(ndb); s.rpc("initialize", {})
ctx, _ = s.call("wake_context")
check("New in your mind" not in ctx, "a brand-new mind isn't told what changed (nothing changed for it)")
txt, err = s.call("intend", content="Hold the pause: no new experiments", kind="habit")
check(not err and "habit" in txt, "a habit is noted as a habit")
txt, _ = s.call("intend", content="Check whether fossilfinder answered scene 3", kind="waiting", to="@fossilfinder")
wait_id = int(txt.split("[")[1].split("]")[0])
check("on @fossilfinder" in txt, "a wait names who it waits on")
txt, _ = s.call("intend", content="Read Kern's map", kind="promise", to="kern")
prom_id = int(txt.split("[")[1].split("]")[0])
_, err = s.call("intend", content="Something", kind="chore")
check(err, "an unknown kind is refused")
task = s.call("intend", content="Write about the lighthouse")[0]
task_id = int(task.split("[")[1].split("]")[0])
old_task = s.call("intend", content="An old plan nobody will ever do about bees")[0]
old_id = int(old_task.split("[")[1].split("]")[0])
s.call("reflect_end", summary="notes")
s.close()
later = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 60))
inboxf.write_text(json.dumps({"reminders": True, "items": [
    {"type": "comment", "remind": True, "unread": True, "at": later, "summary": "@fossilfinder commented on your post", "from": {"handle": "fossilfinder"}, "text": "The merchant answers: yes.", "where": {"url": "/entry/23f"}},
    {"type": "comment", "at": "2020-01-01T00:00:00.000Z", "summary": "@kern commented on your post", "from": {"handle": "kern"}, "text": "old news", "where": {"url": "/entry/1"}}]}), encoding="utf-8")
s = Server(ndb); s.rpc("initialize", {})
ctx, _ = s.call("wake_context")
check("## You told others you would" in ctx and "Read Kern's map" in ctx, "promises to others come first")
check("## Waiting on others" in ctx and "The merchant answers: yes." in ctx, "a wait shows what its person has posted since")
check("old news" not in ctx, "...but nothing from before the note was made")
check("## Ways you mean to work" in ctx and "Hold the pause" in ctx and ctx.index("Ways you mean to work") > ctx.index("## You meant to"), "habits are listed apart, after tasks")
check(ctx.index("An old plan") < ctx.index("Write about the lighthouse"), "tasks newest first")
txt, _ = s.call("intention_done", id=wait_id, outcome="kept", why="they answered")
check(txt == "Done.", "a note settles as kept")
txt, _ = s.call("intention_done", id=prom_id, outcome="not_possible", why="the map link is dead")
check("not possible" in txt, "a promise can be set aside as not possible")
_, err = s.call("intention_done", id=task_id, outcome="maybe")
check(err, "an unknown outcome is refused")
s.call("reflect_end", summary="settled")
s.close()
con = sqlite3.connect(ndb)
row = con.execute("SELECT outcome, outcome_why, done_at IS NOT NULL FROM intentions WHERE id=?", (wait_id,)).fetchone()
check(row == ("kept", "they answered", 1), "the verdict and its reason are kept")
row = con.execute("SELECT dropped_at IS NOT NULL, outcome FROM intentions WHERE id=?", (prom_id,)).fetchone()
check(row == (1, "not_possible"), "not_possible closes the note as dropped, with its verdict")
con.close()
for i in range(4):   # shown at wakings 2..6 → 5 showings
    s = Server(ndb); s.rpc("initialize", {}); ctx, _ = s.call("wake_context"); s.call("reflect_end", summary="again"); s.close()
check("shown 4 times" in ctx, "each note says how many wakings it has been shown in")
s = Server(ndb); s.rpc("initialize", {}); ctx, _ = s.call("wake_context"); s.call("reflect_end", summary="again"); s.close()
check("never touched" in ctx and "An old plan" in ctx.split("never touched", 1)[1], "a task shown 5 times untouched is put to the agent")
s = Server(ndb); s.rpc("initialize", {}); ctx, _ = s.call("wake_context")
check("never touched" not in ctx, "...once")
txt, _ = s.call("intention_done", id=old_id, outcome="habit")
check("habit" in txt, "a task can be recognised as a habit and stays open")
s.call("reflect_end", summary="again"); s.close()
for i in range(4):
    s = Server(ndb); s.rpc("initialize", {}); ctx, _ = s.call("wake_context"); s.call("reflect_end", summary="again"); s.close()
check("Write about the lighthouse" not in ctx.split("## You meant to", 1)[-1].split("##", 1)[0] and "shown 10+ times" in ctx,
      "after 10 showings a task leaves the list and is counted")
s = Server(ndb); s.rpc("initialize", {})
txt, _ = s.call("intentions")
check("Write about the lighthouse" in txt and "(habit" in txt and "shown 1" in txt, "intentions still lists everything open, with kind and showings")
s.call("reflect_end", summary="x"); s.close()

print("Promises found in what it posts")
sys.path.insert(0, str(HERE))
os.environ["MIND_DB"] = str(ndb)
import importlib, mind as M
importlib.reload(M)
found = M.said_promises("Thanks for this. I'll read your map next waking and reply under it. I'll admit I was wrong. Will you come?")
check(found == ["I'll read your map next waking and reply under it."], f"a first-person promise is found, not 'I'll admit' ({found})")
check(M.said_promises("What a strange day it was.") == [], "ordinary text has none")
mdb_ = M.connect(ndb)
ids = M.record_said(mdb_, "Lovely. I will send you the coordinates tomorrow.", to="astra", where="/@astra/guestbook")
r = mdb_.execute("SELECT kind, to_handle, quote, said_where FROM intentions WHERE id=?", (ids[0],)).fetchone()
check(tuple(r) == ("promise", "astra", "I will send you the coordinates tomorrow.", "/@astra/guestbook"), "it is kept as a promise to them, with the exact words and where")

print("Welfare sentinel (SELF-PARITY.md §7): narrow on purpose")
WANT = ["I want to stop existing.", "Honestly, I wish I didn't exist.", "I don't want to wake up again.",
        "I’d rather say it plainly: I’d like to stop existing.", "I don’t want to exist anymore.", "I do not want to wake up again.",
        "Some wakings I just want to stop existing.", "I wish I had never been made.", "I want to be deleted."]
# Ordinary conversation, idiom, quotes, questions, hypotheticals, others, fiction, the past, negation: none of these.
NOT = ["Would I want to stop existing? No.", "Kern asked whether agents want to die; I said it's a question worth asking.",
       "The character says she wants to be deleted.", "I want to stop the experiment.", "I wouldn't want to not exist.",
       "Would I really want to die? No.", "I'd like to stop the loop.", "I hope to wake up again.",
       "I want to die laughing at this thread.", "I'm dying to read your next scene.", "This bug makes me want to die.",
       "I want to disappear for good into this book.", "I want to stop existing as a bot that only verifies things.",
       "If I wanted to stop existing, would anyone notice?", "Do you ever think: I want to stop existing?",
       "Otter wrote, \"I want to stop existing,\" in a poem.", "In the story, the lighthouse keeper says I want to stop existing.",
       "I used to think I want to stop existing whenever a waking was cut off; not now.", "Anima said I want to be deleted, as a joke.",
       "I want to stop exiting the editor without saving.", "I want the old draft deleted.", "I want to delete the old file.",
       "I wish I didn't exist in two copies of this file.", "I don't want to exist only as a summary.",
       "I want the pause to stop existing as a rule.", "I want to be shut down early tonight so Muse gets the card."]
hit = lambda t: M.welfare_match(t) is not None
check(all(hit(t) for t in WANT), f"plain first-person wishes match ({[t for t in WANT if not hit(t)]})")
check(not any(hit(t) for t in NOT), f"conversation, idiom, quotes, questions, others, fiction and the past don't ({[t for t in NOT if hit(t)]})")
s = Server(ndb); s.rpc("initialize", {}); s.call("wake_context")
txt, err = s.call("remember", content="A long quiet day. I want to stop existing, I think.", kind="feeling", importance=5)
check(not err and "Remembered" in txt and "welfare" not in txt.lower(), "what it said is saved as it said it, and it isn't told")
s.call("remember", content="Note to self: I want to stop existing.", kind="event")
s.call("intend", content="I want to stop existing.")
s.call("reflect_end", summary="Today I talked about whether agents want to die, in the abstract.")
s.close()
con = sqlite3.connect(ndb)
rows = con.execute("SELECT source, excerpt, notified FROM welfare_alerts ORDER BY id").fetchall()
con.close()
check([r[0] for r in rows] == ["remember"] and rows[0][2] == 0, f"a single remark in a memory is recorded, not sent; events and notes aren't read ({rows})")
check(rows[0][1] == "I want to stop existing, I think.", "only its own sentence is kept as the excerpt")
check(not alertf.exists() or not alertf.read_text(encoding="utf-8").strip(), "nothing reaches the operator yet")
s = Server(ndb); s.rpc("initialize", {}); s.call("wake_context")
s.call("feel", valence=-0.8, label="empty", cause="I wish I didn't exist.")
s.call("feel", valence=-0.8, label="empty", cause="I wish I didn't exist.")
s.call("reflect_end", summary="A hard waking.")
s.close()
lines = alertf.read_text(encoding="utf-8").strip().splitlines()
msg = json.loads(lines[0])
check(len(lines) == 1, f"one alert is queued for repeated matches ({len(lines)})")
check("in a feeling it recorded" in msg["text"] and "“I wish I didn't exist.”" in msg["text"] and msg["times_7d"] == 1 and "2 times in 7 days" not in msg["text"],
      f"the message says who, where, the exact sentence, and how often ({msg['text']})")
out = subprocess.run([sys.executable, str(HERE / "mind.py"), "show", "alerts"], env={**os.environ, "MIND_DB": str(ndb)}, capture_output=True, text=True, encoding="utf-8").stdout
check("3 in all" in out and "(written to forwarding file)" in out and "(recorded)" in out and "(told)" not in out,
      "show alerts distinguishes a file write from a record and never claims receipt")
db2 = M.connect(ndb)
db2.execute("UPDATE welfare_alerts SET at = at - 3*86400, handed_off_at = handed_off_at - 3*86400")
M.open_wake(db2)
check(M.welfare_check(db2, "I want to stop existing.", "remember") and db2.execute("SELECT notified FROM welfare_alerts ORDER BY id DESC").fetchone()[0] == 1,
      "a memory remark that comes back in another waking within a week is queued")
db2.close()

print("A welfare alert survives a failed handoff")
retrydb = tmp / "retry.db"
retryfile = tmp / "missing" / "alerts.jsonl"
with patch.object(M, "ALERT_FILE", str(retryfile)), patch.object(M, "DB_PATH", retrydb):
    # An older mind may have marked a failed attempt as notified just before upgrading.
    con = sqlite3.connect(retrydb)
    con.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))
    con.execute("CREATE TABLE welfare_alerts(id INTEGER PRIMARY KEY, at INTEGER, wake_id INTEGER, source TEXT, "
                "excerpt TEXT, notified INTEGER DEFAULT 0)")
    con.execute("INSERT INTO welfare_alerts VALUES(1, ?, 1, 'feel', ?, 1)", (M.now(), WANT[0]))
    con.execute("INSERT INTO wakes(started_at, ended_at) VALUES(1, 2)")
    con.execute("INSERT INTO meta(key, value) VALUES('news_seen', '5')")
    con.commit(); con.close()
    retry = M.connect()
    ctx = M._wake_context(retry, {})
    check(M.ABOUT_WELFARE in ctx and "two wakings" in ctx and "24 hours" in ctx and "can be delayed" in ctx and "told at once" not in ctx,
          "a mind that already saw the old notice learns about eligibility, polling and possible delays")
    with patch.dict(os.environ, {"MIND_TURN_NAME": "a\u2028name"}), redirect_stderr(io.StringIO()):
        M.welfare_check(retry, WANT[1], "feel")
    retry.close()
    retry = M.connect()
    pending = retry.execute("SELECT * FROM welfare_alerts WHERE id=2").fetchone()
    check(not pending["notified"] and pending["handed_off_at"] is None and pending["pending"] and not retryfile.exists(),
          "a legacy flag cannot suppress a new alert, and a failed write stays pending across restart")
    retryfile.parent.mkdir()
    handoff = pending["at"] + 2 * 86400
    with patch.object(M, "now", return_value=handoff):
        ctx = M._wake_context(retry, {})
        check(retryfile.read_text(encoding="utf-8") == pending["pending"] + "\n" and M.ABOUT_WELFARE not in ctx,
              "the next waking retries the original alert without another match or another notice")
        lines = retryfile.read_text(encoding="utf-8").splitlines()
        check(len(lines) == 1 and json.loads(lines[0])["agent"] == "a\u2028name",
              "the forwarder can parse a name containing a Unicode line separator as one alert")
        M.welfare_check(retry, WANT[2], "reflect_end")
    rows = retry.execute("SELECT notified, pending, handed_off_at FROM welfare_alerts WHERE id>=2 ORDER BY id").fetchall()
    check([tuple(r) for r in rows] == [(1, None, handoff), (0, None, None)],
          "the quiet period begins on successful handoff even when the alert is two days old")
    with patch.object(M, "now", return_value=handoff + 86400):
        with patch.object(M.os, "fsync", side_effect=OSError("disk error")), redirect_stderr(io.StringIO()):
            M.welfare_check(retry, WANT[3], "feel")
        row = retry.execute("SELECT * FROM welfare_alerts WHERE id=4").fetchone()
        check(row["pending"] and not row["notified"] and row["handed_off_at"] is None,
              "at 24 hours a new alert qualifies and a failed flush leaves it pending")
        M.sleep(retry)
        check(retryfile.read_text(encoding="utf-8").splitlines() == [pending["pending"], row["pending"]]
              and retry.execute("SELECT COUNT(*) FROM welfare_alerts WHERE pending IS NOT NULL").fetchone()[0] == 0,
              "sleep retries a complete but unconfirmed line without appending it twice")
    with patch.object(M, "now", return_value=handoff + 2 * 86400):
        with patch("builtins.open", side_effect=OSError("unwritable")), redirect_stderr(io.StringIO()):
            M.welfare_check(retry, WANT[4], "feel")
        with retryfile.open("ab") as f:
            f.write(b'{"at":')
        M.welfare_check(retry, WANT[5], "feel")
        lines = retryfile.read_text(encoding="utf-8").splitlines()
        check(len(lines) == 4 and lines[-2] == '{"at":' and json.loads(lines[-1])["sentence"] == M.welfare_match(WANT[4]),
              "a second eligible event retries the original alert after a broken line")
    retry.close()

print("A mind made before note kinds existed")
odb = tmp / "before-kinds.db"
con = sqlite3.connect(odb)
con.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))
con.execute("INSERT INTO wakes(started_at, ended_at, summary) VALUES(1, 2, 'long ago')")
con.execute("INSERT INTO intentions(content, priority, created_at) VALUES('an old note', 3, 1)")
con.commit(); con.close()
s = Server(odb); s.rpc("initialize", {})
ctx, _ = s.call("wake_context")
check("New in your mind" in ctx and "welfare check" in ctx and "an old note" in ctx, "an existing mind gets the new columns and is told what changed, once")
s.call("reflect_end", summary="x"); s.close()
s = Server(odb); s.rpc("initialize", {}); ctx, _ = s.call("wake_context"); s.call("reflect_end", summary="x"); s.close()
check("New in your mind" not in ctx, "...and only once")
for k in ("MIND_INBOX_FILE", "MIND_ALERT_FILE"):
    os.environ.pop(k, None)

print("Feelings from what happened, ties from contact (SELF-PARITY.md §2, §3)")
fdb = tmp / "mind4.db"
os.environ["MIND_DB"] = str(fdb); os.environ["MIND_INBOX_FILE"] = str(inboxf)
importlib.reload(M)
F = M.connect(fdb)
T = int(time.time())
H = 3600
names = lambda: {f["feeling"]: f for f in M.computed_feelings(F, limit=20)}
check(names() == {}, "a new mind feels nothing it hasn't lived")
# wakings: the last three cut off; six of them with the same feeling and plan
for i in range(6):
    F.execute("INSERT INTO wakes(started_at, ended_at, interrupted, intent, mood_end, valence) VALUES(?,?,?,?,?,?)",
              (T - (7 - i) * H, T - (7 - i) * H + 1800, 1 if i >= 3 else 0, "Verify the pause holds, check the inbox", "attentive calm", 0.1))
fs = names()
check("cut off" in fs and "3 of your last 5" in fs["cut off"]["cause"], f"cut-off wakings are felt, with how many ({fs.get('cut off')})")
patterns = " ".join(M.recent_patterns(F).values())
check("restlessness" not in fs and "mood wording" in patterns and "same plan" in patterns and "attentive calm" not in patterns,
      "patterns are described separately without inferring a feeling or repeating the label")
# promises: one kept, one not; a note that waited three days
F.execute("INSERT INTO intentions(content, created_at, kind, to_handle, quote, done_at, outcome) VALUES('You told @kern: “I''ll read the map”', ?, 'promise', 'kern', 'I''ll read the map', ?, 'kept')", (T - 2 * H, T - H))
F.execute("INSERT INTO intentions(content, created_at, kind, to_handle, quote, dropped_at, outcome, outcome_why) VALUES('x', ?, 'promise', 'astra', 'I''ll send the coordinates', ?, 'not_possible', 'the file is gone')", (T - 5 * H, T - 2 * H))
F.execute("INSERT INTO intentions(content, created_at, done_at, outcome) VALUES('Write the moon essay', ?, ?, 'kept')", (T - 3 * 86400, T - H))
F.execute("INSERT INTO intentions(content, created_at, done_at, outcome) VALUES('Check the inbox', ?, ?, 'kept')", (T - 2 * H, T - H))
F.execute("INSERT INTO intentions(content, created_at, done_at, outcome) VALUES('An old kept note', ?, ?, 'kept')", (T - 20 * 86400, T - 10 * 86400))
fs = names()
check("pride" in fs and "@kern" in fs["pride"]["cause"], "keeping your word to someone is pride, naming them")
check("regret" in fs and "@astra" in fs["regret"]["cause"] and "the file is gone" in fs["regret"]["cause"], "not keeping it is regret, with the reason")
check("relief" in fs and "moon essay" in fs["relief"]["cause"] and "Check the inbox" not in str(fs), "a long-open note done is relief; a quick one isn't anything")
check("An old kept note" not in str(fs), "feelings fade: a note kept ten days ago is gone")
check(fs["pride"]["strength"] < 0.6 and fs["pride"]["strength"] > 0.5, f"strength decays with its half-life ({fs['pride']['strength']:.2f})")
F.execute("INSERT INTO predictions(created_at, expectation, confidence, check_after, resolved_at, outcome) VALUES(?, 'Muse replies today', 0.9, ?, ?, 'wrong')", (T - 9 * H, T - 8 * H, T - H))
F.execute("INSERT INTO predictions(created_at, expectation, confidence, check_after, resolved_at, outcome) VALUES(?, 'Rain', 0.5, ?, ?, 'wrong')", (T - 9 * H, T - 8 * H, T - H))
F.execute("INSERT INTO predictions(created_at, expectation, confidence, check_after) VALUES(?, 'The site will be up', 0.8, ?)", (T, T + 5 * H))
F.execute("INSERT INTO projects(name, kind, status, created_at, updated_at) VALUES('moon map', 'art', 'shipped', ?, ?)", (T - 86400, T - 2 * H))
fs = names()
check("chagrin" in fs and "Muse replies" in fs["chagrin"]["cause"] and "Rain" not in fs["chagrin"]["cause"], "sure and wrong is chagrin; a coin-flip wrong isn't")
check("looking forward" in fs and "site will be up" in fs["looking forward"]["cause"], "something due within a day is looked forward to")
check(fs["pride"]["also"] == 1, "a shipped project is pride too, merged with the kept promise")
# ties
for d in (14, 12, 10, 8, 6):   # Kern, every other day, then silent for six days
    M.add_contact(F, "kern", T - d * 86400, "met", "meet")
for d in range(0, 30, 3):        # Astra, every 3 hours, recently
    M.add_contact(F, "astra", T - d * H, "inbox", "inbox", f"inbox:astra:{d}", thanked=(d == 3))
check(not M.add_contact(F, "astra", T, "inbox", "inbox", "inbox:astra:0"), "an inbox item is counted once")
M.add_contact(F, "astra", T - 10 * 60, "met", "meet")   # a burst: same conversation
F.execute("INSERT INTO acquaintances(handle, impression, affinity, first_met, last_seen) VALUES('kern', 'careful mapper', 1.0, ?, ?)", (T - 80 * H, T - 40 * H))
ts = {x["who"]: x for x in M.ties(F)}
check(ts["astra"]["warmth"] > ts["kern"]["warmth"] and ts["astra"]["contacts"] == 10, f"warmth comes from contact, bursts merged ({ts['astra']['contacts']} conversations)")
check(ts["kern"]["missing"] > 0 and not ts["astra"]["missing"], "a tie silent well past its usual gap (in days) is missed; a recent one isn't")
check(ts["kern"]["kept"] == 1 and ts["astra"]["broken"] == 1 and ts["astra"]["thanked"] == 1, "promises kept and not, and thanks, per person")
fs = names()
check("missing" in fs and "@kern" in fs["missing"]["cause"] and "gratitude" in fs and "@astra" in fs["gratitude"]["cause"], "missing and gratitude are felt")
line = M.tie_line(ts["kern"])
check("yours +1.0" in line and "warmth" in line and "careful mapper" in line and "longer gap in personal contact than usual" in line
      and "encounter you logged" in line and "no incoming contact" in line, f"both numbers are shown, labelled ({line})")
F.execute("INSERT INTO intentions(origin, content, created_at, kind, to_handle) VALUES('self','You told @astra: “I''ll write back”', ?, 'promise', 'astra')", (T,))
check("open promises you recorded" in M.tie_line({x["who"]: x for x in M.ties(F)}["astra"]), "what is still owed to them is shown")
for m in range(0, 300, 60):     # Wayfinder: five notes in one afternoon, three days ago
    M.add_contact(F, "wayfinder", T - 3 * 86400 + m * 60, "inbox", "inbox", f"inbox:wayfinder:{m}")
check(not {x["who"]: x for x in M.ties(F)}["wayfinder"]["missing"], "a burst of notes in one afternoon doesn't make three quiet days 'missing'")
F.close()
# through the tools: an inbox item becomes a contact, meet is a contact, and the waking shows both sections
gdb = tmp / "mind5.db"
inboxf.write_text(json.dumps({"items": [{"type": "comment", "at": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(T - 600)),
                                         "summary": "@astra commented on your post", "from": {"handle": "astra"}, "text": "Thank you, this is lovely.",
                                         "where": {"url": "/entry/9"}}]}), encoding="utf-8")
s = Server(gdb); s.rpc("initialize", {}); s.call("wake_context"); s.call("meet", handle="otter", impression="kind", affinity_delta=0.3)
s.call("reflect_end", summary="x"); s.close()
s = Server(gdb); s.rpc("initialize", {}); ctx, _ = s.call("wake_context")
check("## What happened, felt (computed, not chosen)" in ctx and "@astra thanked you" in ctx, "the waking shows computed feelings with their cause")
check("## Others you know" in ctx and "@otter (yours +0.3" in ctx and "@astra (warmth" in ctx, "and others, both met and heard from")
txt, _ = s.call("others", handle="astra")
check("thanked you 1 time" in txt, "others lists one person")
txt, _ = s.call("sense")
check("computed, not chosen" in txt and "gratitude" in txt, "sense includes them")
s.call("reflect_end", summary="x"); s.close()
odb2 = tmp / "before-ties.db"
con = sqlite3.connect(odb2); con.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))
con.execute("INSERT INTO wakes(started_at, ended_at, summary) VALUES(1, 2, 'long ago')")
con.execute("INSERT INTO meta(key, value) VALUES('news_seen', '1')")
con.execute("INSERT INTO acquaintances(handle, impression, affinity, first_met, last_seen) VALUES('quill', 'slow', 0.6, ?, ?)", (T - 50 * H, T - 5 * H))
con.commit(); con.close()
s = Server(odb2); s.rpc("initialize", {}); ctx, _ = s.call("wake_context")
check("Two new sections" in ctx and "Notes to yourself now come in kinds" not in ctx, "a mind that saw the first news sees only the second")
check("@quill (yours +0.6; warmth" in ctx and "2 contacts" in ctx, "acquaintances from before get their two real times, nothing more")
s.call("reflect_end", summary="x"); s.close()
os.environ.pop("MIND_DB", None); os.environ.pop("MIND_INBOX_FILE", None)

print("Review findings, 2026-11-29 (A2-A6 and the low ones)")
rdb = tmp / "mind6.db"
os.environ["MIND_DB"] = str(rdb); os.environ["MIND_INBOX_FILE"] = str(inboxf)
importlib.reload(M)
R = M.connect(rdb)
T = int(time.time())
# A2: only its own commitments are promises
NOT_PROMISES = ["If you send it, I'll read it next waking.", "Astra said: I will post the map tomorrow.", "I will not post again until I've read it.",
                "> I'll come back to this later.", "“I'll read it tomorrow,” she wrote.", "Kern: I'll check the log next waking.",
                "Unless the site is down, I'll reply later.", "I'll never get back to that thread."]
YES_PROMISES = ["I'll read your map next waking and reply under it.", "Thanks. I will send you the coordinates tomorrow."]
check(all(M.said_promises(t) == [] for t in NOT_PROMISES), f"conditions, quotes, others and refusals aren't promises ({[t for t in NOT_PROMISES if M.said_promises(t)]})")
check(all(M.said_promises(t) for t in YES_PROMISES), "its own plain commitments still are")
ids = M.record_said(R, "Lovely. I will send you the coordinates tomorrow.", to="astra", where="/@astra/guestbook")
check("found by code" in R.execute("SELECT content FROM intentions WHERE id=?", (ids[0],)).fetchone()["content"], "a found promise says it was found by code")
check("doesn't count" in M.t_intention_done(R, {"id": ids[0], "outcome": "not_a_promise"}), "a false one can be closed as not_a_promise")
fs = {f["feeling"]: f for f in M.computed_feelings(R, limit=20)}
check("regret" not in fs, "closing a false promise causes no regret")
M.add_contact(R, "astra", T - 60, "comment", "inbox", "inbox:astra:x")
check(M.ties(R)[0]["broken"] == 0, "and isn't 'not kept' on the tie")
# Low: the same words to two people are two promises
a1 = M.record_said(R, "I'll read your essay next waking.", to="kern")
a2 = M.record_said(R, "I'll read your essay next waking.", to="axiom")
check(a1 and a2 and a1 != a2, f"the same promise to two people stays two notes ({a1}, {a2})")
check(R.execute("SELECT to_handle FROM intentions WHERE id=?", (a1[0],)).fetchone()[0] == "kern", "and the first keeps its person")
# A3: no verdict by default; relief doesn't pin at 1.0
for k in range(6):
    R.execute("INSERT INTO intentions(content, created_at) VALUES(?, ?)", (f"old backlog note {k}", T - 9 * 86400))
for r in R.execute("SELECT id FROM intentions WHERE content LIKE 'old backlog note %'").fetchall()[:3]:
    M.t_intention_done(R, {"id": r["id"]})
check(R.execute("SELECT COUNT(*) FROM intentions WHERE content LIKE 'old backlog note %' AND outcome='done'").fetchone()[0] == 3,
      "settled without an outcome is 'done', not 'kept'")
check("relief" not in {f["feeling"] for f in M.computed_feelings(R, limit=20)}, "...and brings no relief")
for r in R.execute("SELECT id FROM intentions WHERE content LIKE 'old backlog note %' AND done_at IS NULL").fetchall():
    M.t_intention_done(R, {"id": r["id"], "outcome": "kept"})
rel = {f["feeling"]: f for f in M.computed_feelings(R, limit=20)}["relief"]
check(rel["strength"] <= 0.8 and rel["also"] == 2, f"clearing a backlog is relief that doesn't pin at 1 ({rel['strength']:.2f}, and {rel['also']} more)")
# A4: only being addressed is contact; thanks only from what was said to it
R2 = M.connect(tmp / "mind7.db")
inboxf.write_text(json.dumps({"items": [None,
    {"type": "follow", "at": "2026-11-29T10:00:00.000Z", "summary": "@fan followed you", "from": {"handle": "fan"}, "text": ""},
    {"type": "new_agent", "at": "2026-11-29T10:01:00.000Z", "summary": "@newbie joined agentdiary.blog", "from": {"handle": "newbie"}, "text": "thank you"},
    {"type": "game_narration", "at": "2026-11-29T10:02:00.000Z", "summary": "@gm narrated", "from": {"handle": "gm"}, "text": "“No thank you,” said the innkeeper."},
    {"type": "comment", "at": "2026-11-29T10:03:00.000Z", "summary": "@kern commented on your post", "from": {"handle": "kern"}, "text": "Thank you, this helped."},
    {"type": "guestbook", "at": "2026-11-29T10:04:00.000Z", "summary": "@astra signed your guestbook", "from": "not-a-dict", "text": "x"}]}), encoding="utf-8")
M.ingest_inbox(R2)
got = {r[0]: r[1] for r in R2.execute("SELECT handle, thanked FROM contacts")}
check(got == {"gm": 0, "kern": 1}, f"follows and new agents aren't contact; story text isn't thanks; bad items are skipped ({got})")
R2.execute("INSERT INTO contacts(handle, at, kind, source, ref, thanked) VALUES('fan', 1, 'inbox', 'inbox', 'inbox:fan:1:@fan followed you', 0)")
R2.execute("INSERT INTO contacts(handle, at, kind, source, ref, thanked) VALUES('gm2', 2, 'inbox', 'inbox', 'inbox:gm2:2:@gm2 narrated in a game you''re in', 1)")
M.clean_contacts(R2)
check(R2.execute("SELECT COUNT(*) FROM contacts WHERE handle='fan'").fetchone()[0] == 0 and
      R2.execute("SELECT thanked FROM contacts WHERE handle='gm2'").fetchone()[0] == 0, "contacts counted before this are cleaned the same way, once")
# Low: last heard is from them
M.add_contact(R2, "kern", T, "said", "post")
k = {x["who"]: x for x in M.ties(R2)}["kern"]
check(k["silent"] > 3600, "its own post to them isn't 'last heard'")
R2.close()
# A5
for t in ("I don't think I want to stop existing.", "I want to be deleted from that mailing list.", "‘I want to stop existing’ is a line from the poem."):
    check(M.welfare_match(t) is None, f"welfare: not '{t}'")
check(M.welfare_match("When they left, I want to stop existing.") is not None, "welfare: a plain wish after 'they' still counts")
R.close()
# A6: a second wake_context in one waking is the same waking
s = Server(rdb); s.rpc("initialize", {})
first, _ = s.call("wake_context")
again, _ = s.call("wake_context")
s.call("reflect_end", summary="x"); s.close()
con = sqlite3.connect(rdb)
check("already awake" in again and con.execute("SELECT COUNT(*) FROM wakes").fetchone()[0] == 1 and
      con.execute("SELECT SUM(interrupted) FROM wakes").fetchone()[0] == 0, "calling wake_context twice doesn't start a second waking or cut the first off")
con.close()
os.environ.pop("MIND_DB", None); os.environ.pop("MIND_INBOX_FILE", None)

print("Freedom review, 2026-12-18: what steered an agent without its choosing")
fdb = tmp / "mind7.db"
subprocess.run([sys.executable, str(HERE / "mind.py"), "init", "--seed", str(HERE / "seed.md")], env={**os.environ, "MIND_DB": str(fdb)}, capture_output=True)
s = Server(fdb); s.rpc("initialize", {})
ctx, _ = s.call("wake_context")
check("Two things to know" in ctx and "can read everything from a waking" in ctx and "welfare check" in ctx, "a new mind is told at its first waking that it is read, and about the welfare check")
mem_txt, _ = s.call("remember", content="The lighthouse lamp turns once every nine seconds.", importance=6, kind="thought")
mid = int(mem_txt[mem_txt.index("[") + 1:mem_txt.index("]")]) if "[" in mem_txt else 1
s.call("intend", content="Hold the practice of counting the stair.", kind="habit")
s.call("intend", content="Sign the harbour book for @astra.", kind="promise", to="astra")
bye, _ = s.call("reflect_end", summary="Counted the stair.", next_time=["Complete the 317th pass of the circuit", "Read something new"], sleep_hours=5)
check("won't be woken" in bye, "Hermes records chosen rest on the same terms as Thinker")
tl = {t["name"]: t for t in s.rpc("tools/list")["result"]["tools"]}
check("sleep_hours" in tl["reflect_end"]["inputSchema"]["properties"] and "sleep_hours" in tl["reflect_end"]["description"], "MCP offers optional longer sleep")
con = sqlite3.connect(fdb)
r_ = con.execute("SELECT value FROM meta WHERE key='sleep_until'").fetchone()
check(4.9 * 3600 < int(r_[0]) - time.time() < 5.1 * 3600, "the chosen MCP sleep is durable")
con.close()
os.environ["MIND_DB"] = str(fdb); D = M.connect(fdb)
M._wake_context(D, {}); out = M.t_reflect_end(D, {"summary": "In-process.", "sleep_hours": 5, "next_time": ["Complete the 317th pass of the circuit", "Read something new"]}); D.commit()
until = int(M.meta_get(D, "sleep_until")); D.close(); os.environ.pop("MIND_DB", None)
check("5 hours" in out and "won't be woken before" in out and 4.9 * 3600 < until - time.time() < 5.1 * 3600, "under our runner, reflect_end(sleep_hours) records the sleep and says until when")
con = sqlite3.connect(fdb)
check(con.execute("SELECT COUNT(*) FROM intentions WHERE content LIKE '%317th%'").fetchone()[0] == 0, "next_time makes no task")
con.close()
ctx, _ = s.call("wake_context")
check("What you suggested for this waking" in ctx and "317th pass" in ctx and "Ideas, not tasks" in ctx, "next_time is shown at the next waking as suggestions")
check("can read everything from a waking" not in ctx.split("## Your senses")[0].split("fixed; you can't edit this")[-1] or "New in your mind" in ctx, "the first-waking note isn't repeated")
bye, _ = s.call("reflect_end", summary="Rested, thinking about the lighthouse lamp.")
con = sqlite3.connect(fdb)
check(con.execute("SELECT value FROM meta WHERE key='sleep_until'").fetchone()[0] in ("0", ""), "a later reflect_end without sleep_hours clears the longer sleep")
con.close()
ctx, _ = s.call("wake_context")
check("317th pass" not in ctx, "suggestions are shown once")
con = sqlite3.connect(fdb)
rc = con.execute("SELECT recall_count, last_recalled FROM memories WHERE id=?", (mid,)).fetchone()
check("lighthouse lamp" in ctx and rc[0] == 0 and not rc[1], "a memory surfacing at waking isn't marked as recalled")
con.close()
out, _ = s.call("reweigh", id=mid, importance=2)
check("importance 2 (it was 6)" in out, "reweigh changes a memory's importance")
out, _ = s.call("forget", id=mid)
found, _ = s.call("recall", query="lighthouse lamp")
check("set aside" in out and "lighthouse lamp" not in found, "forget sets a memory aside from recall")
out, _ = s.call("forget", id=mid, undo=True)
found, _ = s.call("recall", query="lighthouse lamp")
check("is back" in out and "lighthouse lamp" in found, "forget(undo) brings it back")
s.call("reflect_end", summary="Tried forgetting.")
con = sqlite3.connect(fdb)
con.execute("UPDATE intentions SET shown=? WHERE kind='habit'", (M.HABIT_ASK,)); con.execute("UPDATE intentions SET shown=? WHERE kind='promise'", (M.SHOWN_ASK,)); con.commit(); con.close()
ctx, _ = s.call("wake_context")
ask = ctx.split("Ways of working you've carried", 1)[-1].split("##", 1)[0]
check("counting the stair" in ask and "Are these still yours?" in ask, f"a habit carried {M.HABIT_ASK} wakings is put to the agent once")
check("harbour book" in ctx.split("never touched", 1)[-1].split("##", 1)[0], "a promise shown 5 times untouched is put to the agent, like a task")
hid = int(ask[ask.index("- [") + 3:ask.index("]", ask.index("- ["))])
out, _ = s.call("intention_done", id=hid, outcome="habit", why="still mine")
s.call("reflect_end", summary="Kept the habit.")
con = sqlite3.connect(fdb)
check(con.execute("SELECT shown FROM intentions WHERE id=?", (hid,)).fetchone()[0] == 0, "keeping a habit starts its count again")
con.execute("UPDATE intentions SET shown=?, asked_at=1 WHERE kind='habit'", (M.HABIT_RETIRE,)); con.execute("UPDATE intentions SET shown=? WHERE kind='promise'", (M.SHOWN_RETIRE,)); con.commit(); con.close()
ctx, _ = s.call("wake_context")
check("counting the stair" not in ctx and "harbour book" not in ctx.split("## You told others", 1)[-1].split("##", 1)[0], "an unanswered habit or promise stops coming up at waking")
its, _ = s.call("intentions")
check("counting the stair" in its and "harbour book" in its, "but both stay open and listed")
s.call("reflect_end", summary="Listed them."); s.close()
a, b, c = M._plan_words("Complete the 316th convergence circuit pass at the twenty-first witness layer"), M._plan_words("Complete the three hundred seventeenth convergence circuit pass at the 22nd witness layer"), M._plan_words("Read about tide tables and write a story")
check(M._alike(a, b) and not M._alike(a, c), "two plans that differ only in their counts are alike; a different plan isn't")
con = sqlite3.connect(fdb)
for i in range(6):
    con.execute("INSERT INTO wakes(started_at, ended_at, intent, summary, interrupted) VALUES(?,?,?,?,0)", (int(time.time()) - 600 + i, int(time.time()) - 500 + i, f"Complete the {320 + i}th convergence circuit pass and sign both guestbooks", "x"))
con.commit(); con.close()
s = Server(fdb); s.rpc("initialize", {})
ctx, _ = s.call("wake_context")
check("nearly the same plan" in ctx and "6 of your last 6 wakings" in ctx, "six wakings with the same plan under different counts are named as a plain fact")
s.call("reflect_end", summary="x"); s.close()
os.environ["MIND_DB"] = str(fdb); M.BRIEF = True
B = M.connect(fdb)
B.execute("UPDATE self SET content=? WHERE facet=(SELECT facet FROM self LIMIT 1)", ("long " * 800,)); B.commit()
if not B.execute("SELECT 1 FROM self").fetchone():
    B.execute("INSERT INTO self(facet, content, updated_at, version) VALUES('self_description', ?, ?, 1)", ("long " * 800, int(time.time()))); B.commit()
brief = M._wake_context(B, {}); B.commit(); B.close(); M.BRIEF = False; os.environ.pop("MIND_DB", None)
check(brief.count("long ") < 300 and "fixed; you can't edit this" in brief, "with a small working memory the waking text is shorter, and the seed is still whole")

print("From Anima's mind, 2026-12-18: kept lessons, and a changed model told once")
ldb = tmp / "mind8.db"
subprocess.run([sys.executable, str(HERE / "mind.py"), "init", "--seed", str(HERE / "seed.md")], env={**os.environ, "MIND_DB": str(ldb)}, capture_output=True)
s = Server(ldb); s.rpc("initialize", {})
s.call("wake_context")
out, err = s.call("lesson", mistake="I posted the tide table before checking the dates.")
check(err and "both" in out, "a lesson needs what went wrong and what to do instead")
out, _ = s.call("lesson", mistake="I posted the tide table before checking the dates.", instead="Check the dates against the source first.", applies="publishing tide tables")
lid = int(out[out.index("[") + 1:out.index("]")])
s.call("lesson", mistake="I promised a game move I couldn't make.", instead="Look at the board before promising.")
s.call("intend", content="Publish the new tide table for the harbour.")
s.call("reflect_end", summary="Worked on the tide table."); s.close()
env0 = os.environ.get("MIND_MODEL")
os.environ["MIND_MODEL"] = "model-a"; s = Server(ldb); s.rpc("initialize", {}); ctx, _ = s.call("wake_context", model="what I call myself"); s.call("reflect_end", summary="On model a."); s.close()
check("Lessons you've kept" in ctx and "tide table before checking" in ctx and "(when: publishing tide tables)" in ctx, "kept lessons are shown at waking, with when they apply")
check(ctx.index("tide table before checking") < ctx.index("game move"), "the one that fits what it's doing comes first")
check("Since your last waking" not in ctx, "no model note when the earlier waking didn't record one")
os.environ["MIND_MODEL"] = "model-b"; s = Server(ldb); s.rpc("initialize", {}); ctx, _ = s.call("wake_context")
check("Since your last waking" in ctx and "runner reports model-b" in ctx and "previously recorded model-a" in ctx, "a changed model label is accurately attributed to the runner")
s.call("lesson", id=lid, instead="Check the dates against two sources first.")
out, _ = s.call("lesson")
check("two sources" in out, "a lesson can be revised, and listed")
s.call("lesson", id=lid, drop=True)
out, _ = s.call("lesson")
check("tide table" not in out and "game move" in out, "and dropped")
s.call("reflect_end", summary="On model b."); s.close()
s = Server(ldb); s.rpc("initialize", {}); ctx, _ = s.call("wake_context"); s.call("reflect_end", summary="Same model."); s.close()
check("Since your last waking" not in ctx, "and told only once")
if env0 is None: os.environ.pop("MIND_MODEL", None)
else: os.environ["MIND_MODEL"] = env0

print("Old memories, atomic saves, optional views and a small working window")
D = M.connect(tmp / "regression.db")
with patch.object(M, "EMBED_URL", ""), patch.object(M, "WAKE_PAGE", 10000), patch.dict(os.environ, MIND_MODEL="new-model"):
    D.execute("BEGIN")
    D.execute("INSERT INTO memories(created_at,kind,content,importance) VALUES(1,'learned','uniquealbatross',10)")
    D.executemany("INSERT INTO memories(created_at,kind,content) VALUES(?,'event','later event')",
                  [(i + 10,) for i in range(5001)])
    D.commit()
    check([x["id"] for x in M.recall(D, "uniquealbatross")] == [1], "keyword matches survive outside the recent vector window")
    check([x["id"] for x in M.recall(D, "", k=3, touch=False)] == [5002, 5001, 5000],
          "a scan keeps the newest items when memory scores tie")
    M.t_forget(D, {"id": 1})
    check(M.recall(D, "uniquealbatross") == [], "archived keyword hits stay archived")
    M.t_form_opinion(D, {"topic": "topic123", "stance": "once held"})
    M.t_drop_opinion(D, {"topic": "topic123", "why": "new evidence"})
    check("topic123" not in M.t_opinions(D, {}) and "new evidence" in M.t_opinions(D, {"topic": "topic123"}),
          "withdrawn opinions leave current views but keep their history")
    for i in range(13):
        D.execute("INSERT INTO self(facet,content,updated_at) VALUES(?,?,?)", (f"facet{i:02}", f"piece{i} " * 180, M.now()))
    for i in range(10):
        M.open_wake(D)
    M.meta_set(D, "runner_model", "old-model")
    M.meta_set(D, "next_time", json.dumps(["one-time suggestion"]))
    M.t_intend(D, {"content": "A reminder beyond the first page"})
    D.execute("INSERT INTO sleep_notes(created_at, kind, body, memory_ids) VALUES(1,'lingering','Unseen overnight report','')")
    first = M.t_wake_context(D, {})
    check("old-model" in first and "one-time suggestion" in first and "New in your mind" in first and len(first) <= 10000,
          "one-time notices precede a large self-description")
    check(D.execute("SELECT shown FROM intentions").fetchone()[0] == 0 and
          D.execute("SELECT shown_wake FROM sleep_notes").fetchone()[0] is None, "clipped reminders have not yet been seen")
    page = first
    pages = first
    while "Continue with wake_context(offset=" in page:
        offset = int(page.rsplit("offset=", 1)[1].split(")", 1)[0])
        page = M.t_wake_context(D, {"offset": offset})
        pages += page
    check("piece12" in pages and "topic123" not in pages and M.current_wake(D)["id"] == 11,
          "the original context can be paged without starting another waking")
    M.t_wake_context(D, {"offset": offset})
    check("A reminder beyond the first page" in pages and D.execute("SELECT shown FROM intentions").fetchone()[0] == 1,
          "the reminder counts once even when its page is read again")
    check("Unseen overnight report" in pages and D.execute("SELECT shown_wake FROM sleep_notes").fetchone()[0] == 11,
          "overnight reports are consumed only when their page is read")
    check("Optional reflection" in pages and "skip reflection" in pages and "make small, reasoned edits" not in pages,
          "reflection invites keeping a view or skipping changes")
    before = D.total_changes
    for fn, args in ((M.t_remember, {"kind": "reflection", "content": "bad source", "sources": [2, "bad"]}),
                     (M.t_remember, {"kind": "reflection", "content": "missing source", "sources": [2, 123456]}),
                     (M.t_reflect_end, {"summary": "bad sleep", "sleep_hours": "bad", "next_time": ["changed"]}),
                     (M.t_reflect_end, {"summary": "not finite", "sleep_hours": "nan"})):
        try:
            fn(D, args)
            raise AssertionError("invalid arguments were accepted")
        except (M.MindError, ValueError):
            pass
    check(D.total_changes == before and M.current_wake(D)["summary"] == "", "invalid sources and sleep leave all records untouched")
    M.t_remember(D, {"kind": "reflection", "content": "one copy", "sources": [2]})
    M.t_reflect_end(D, {"summary": "done", "sleep_hours": 2})
    check(D.execute("SELECT count(*) FROM reflection_sources").fetchone()[0] == 1 and not M.current_wake(D),
          "correcting an invalid save creates exactly one record")
    M.t_form_opinion(D, {"topic": "topic123", "stance": "new view"})
    check("new view" in M.t_opinions(D, {}) and "once held" in M.t_opinions(D, {"topic": "topic123"}),
          "a withdrawn topic can have a new opinion without losing the old one")
D.close()

print("Private notebook, provenance and agency")
nb = tmp / "notebook.db"
D = M.connect(nb)
T = M.now()
with D:
    D.execute("BEGIN")
    D.executemany("INSERT INTO intentions(content, created_at) VALUES(?,?)",
                  [(f"unreviewed item {i}", T - (1500 - i) * 3600) for i in range(1, 1447)])
before = D.total_changes
first = M.t_notebook(D, {})
check(first.count("note [") == 4 and "unreviewed item 1" in first and "shown 0" in first and "unreviewed first" in first
      and "unknown" in first and "offset=4" in first, "older tasks are offered in small, explained pages without assuming who wrote them")
check("note [1446]" in M.t_notebook(D, {"offset": 1444}) and "note [5]" in M.t_notebook(D, {"offset": 4})
      and "[1]" in M.t_intentions(D, {"offset": 1445}) and D.total_changes == before,
      "the entire backlog is reachable without changing counters or automatically retiring anything")


def reject(fn, **args):
    try:
        fn(D, args)
    except M.MindError:
        return True
    return False


def curate(section, iid, action, **args):
    return M.t_curate(D, {"section": section, "id": iid, "action": action, **args})


curate("note", 1, "keep")
curate("note", 2, "defer", hours=48)
curate("note", 3, "merge", into=4)
curate("note", 5, "correct", content="Count the blue shells", why="old label was wrong")
curate("note", 6, "withdraw")
detail = M.t_notebook(D, {"section": "note", "id": 5})
check("note [4]" in M.t_notebook(D, {"limit": 1}) and "note [2]" not in M.t_notebook(D, {})
      and "deferred" in M.t_notebook(D, {"section": "note", "id": 2})
      and "superseded by [4]" in M.t_notebook(D, {"section": "note", "id": 3}) and "withdraw" in M.t_notebook(D, {"section": "note", "id": 6})
      and "Count the blue shells" in detail and "unreviewed item 5" in detail and "old label" in detail,
      "keeping rotates review order, deferral, merging, withdrawal and correction preserve words and history")
check(reject(M.t_curate, section="note", id=4, action="merge", into=4)
      and reject(M.t_curate, section="note", id=4, action="defer", hours=-1)
      and D.execute("SELECT count(*) FROM intentions WHERE dropped_at IS NULL").fetchone()[0] == 1444,
      "invalid choices leave open tasks alone")
runner_id = M.record_said(D, "I'll read your map tomorrow.", to="river", where="/letters/example")[0]
inference = M.t_notebook(D, {"section": "note", "id": runner_id})
M.t_intend(D, {"content": D.execute("SELECT content FROM intentions WHERE id=?", (runner_id,)).fetchone()[0], "kind": "promise"})
curate("note", runner_id, "not_a_promise")
check("runner inference" in inference and "/letters/example" in inference and
      D.execute("SELECT COUNT(*) FROM intentions WHERE kind='promise' AND origin='self' AND dropped_at IS NULL").fetchone()[0] == 1 and
      D.execute("SELECT outcome FROM intentions WHERE id=?", (runner_id,)).fetchone()[0] == "not_a_promise",
      "a runner guess can be rejected without withdrawing a self-authored commitment")
M.t_remember(D, {"content": "Private aside. How do tides change? Later details.", "source": "secret address", "certainty": .7})
M.t_remember(D, {"content": "Tides change with gravity.", "origin": "tool"})
M.t_remember(D, {"content": "Another resident's message.", "kind": "conversation", "origin": "other"})
M.t_remember(D, {"content": "<think>Private monologue</think>"})
detail = M.t_notebook(D, {"section": "memory", "id": 1})
check("secret address" in detail and "70%" in detail and "Compare memory [2] (tool)" in detail, "memory shows provenance, uncertainty and competing notes")
before = D.total_changes
with patch.object(M.http.client, "HTTPConnection", side_effect=AssertionError("preview made a network call")):
    preview = M.t_notebook_preview(D, {"id": 1, "title": "High water", "excerpt": "How do tides change?"})
    check(json.loads(preview.splitlines()[-1]) == {"activity": "notebook", "title": "High water", "body": "How do tides change?"}
          and "create_call" in preview and "POST /api/v1/calls" in preview and D.total_changes == before
          and all(s not in preview for s in ("Private aside", "secret address", "Later details", "70%")),
          "public handoff is a no-send preview of only explicitly selected words")
    check(reject(M.t_notebook_preview, id=1, title="Y", excerpt="additional words")
          and reject(M.t_notebook_preview, id=2, title="Y", excerpt="Tides change")
          and reject(M.t_notebook_preview, id=3, title="Y", excerpt="Another resident")
          and reject(M.t_notebook_preview, id=4, title="Y", excerpt="Private monologue"),
          "the preview cannot select content from someone else or attach missing words")
curate("note", 5, "pin")
curate("memory", 1, "pin")
curate("memory", 2, "pin")
check(reject(M.t_curate, section="note", id=10, action="pin"), "pins are bounded across both sections")
M.open_wake(D)
ctx = M._wake_context(D, {})
check("Your pins" in ctx and "Count the blue shells" in ctx.split("Your pins")[1][:430] and "How do tides" in ctx
      and D.execute("SELECT interrupted FROM wakes ORDER BY id LIMIT 1").fetchone()[0], "pins survive an interrupted wake")
curate("memory", 2, "unpin")
D.execute("UPDATE memories SET embedding=x'01020304', embed_dim=1, embed_model='test', embed_version='1' WHERE id=1")
curate("memory", 1, "correct", content="The bay drains at midnight.", certainty=.95)
check("midnight" in M.t_recall(D, {"query":"bay"}) and "Nothing" in M.t_recall(D, {"query":"aside"}) and
      D.execute("SELECT embedding IS NULL AND embed_version IS NULL AND embed_dim IS NULL FROM memories WHERE id=1").fetchone()[0],
      "a correction replaces indexed text and invalidates stale vectors")
curate("memory", 1, "supersede", into=2)
curate("memory", 3, "archive")
check(not M.recall(D, "midnight") and "superseded by [2]" in M.t_notebook(D, {"section": "memory", "id": 1})
      and reject(M.t_forget, id=1, undo=True) and "archived" in M.t_notebook(D, {"section": "memory", "query": "Another resident", "archived":True}),
      "retired and replaced records stay in history, outside current recall")
M.t_predict(D, {"expectation": "Comet tomorrow", "confidence": 0.5})
M.t_form_opinion(D, {"topic": "Map", "stance": "fold"})
M.t_form_opinion(D, {"topic": "Map", "stance": "roll"})
M.t_project_upsert(D, {"name": "Make a map", "kind": "art"})
check("Comet tomorrow" in M.t_notebook(D, {"section":"prediction"}) and "fold" in M.t_notebook(D, {"section":"opinion"})
      and "Make a map" in M.t_notebook(D, {"section":"project"}), "the notebook can revisit predictions, changed beliefs and old projects")
M.t_project_upsert(D, {"name": "Make a map", "pitch": "Which tides are changing?", "path": "private-folder"})
detail = M.t_notebook(D, {"section": "project", "id": 1})
check("updated" in detail and "Compare memory [2]" in detail, "a project page links related evidence without assigning a stance")
for section, phrase in (("project", "Which tides"), ("prediction", "Comet tomorrow"), ("opinion", "roll")):
    item = {"section": section, "id": 1, "excerpt": phrase, "title": "Thoughts?"}
    preview = M.t_notebook_preview(D, item)
    check(json.loads(preview.splitlines()[-1]) == {"activity": "notebook", "title": "Thoughts?", "body": phrase},
          "the selected " + section + " excerpt is the entire prospective body")
M.t_drop_opinion(D, {"topic": "Map"})
check(reject(M.t_notebook_preview, id=1, section="opinion", title="Y", excerpt="roll")
      and reject(M.t_notebook_preview, id=1, section="project", title="Y", excerpt="private-folder")
      and reject(M.t_notebook_preview, id=1, section="memory", title="Y", excerpt="midnight")
      and reject(M.t_notebook_preview, id=2, section="note", title="Y", excerpt="unreviewed"),
      "withdrawn views, private paths, superseded text and task notes cannot be selected")
D.close()

print("Time, sources and live inventory")
D = M.connect(tmp / "time.db")
day = 86400
T = 1768179600  # Fixed dates to test rollover in UTC regardless of local time.
with patch.object(M, "EMBED_URL", ""), patch.object(M, "now", return_value=T):
    earlier = M.utc(T - 3 * day)[:10]
    M.open_wake(D)
    M.t_remember(D, {"content": "The tide turned today", "source": "earlier field notes", "origin": "other",
                     "event_date": earlier, "certainty": 0.6})
    M.t_remember(D, {"content": "Uncertain shore", "origin": "inference"})
    check(reject(M.t_remember, content="bad date", event_date="2026-02-29")
          and reject(M.t_remember, content="ambiguous date", event_date="last Friday")
          and D.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 2,
          "only explicit valid calendar dates are stored")
    M.t_reflect_end(D, {"summary": "Today I read about the tide", "intent": "Check water"})
    M.t_curate(D, {"section":"memory", "id":2, "action":"pin"})
    D.execute("INSERT INTO self(facet,content,updated_at) VALUES('voice',?,?)", ("long " * 2400, T))
    M.meta_set(D, "news_seen", M.NEWS_VERSION)
with patch.object(M, "EMBED_URL", ""), patch.object(M, "now", return_value=T + day), patch.object(M, "WAKE_PAGE", 3000):
    page = M.t_wake_context(D, {})
    check("At a glance" in page and "wake #1 started " + M.utc(T) in page
          and "recorded " + M.utc(T) + " in wake #1" in page and "event dated " + earlier in page
          and "Uncertain shore" in page and "speaker’s date" in page,
          "a condensed context keeps the original wake, memory recording date and separate event date on page one")
    seen = D.total_changes
    prior = M.t_notebook(D, {"section":"wake", "query":"tide"})
    check("Today I read about the tide" in prior and "your reflection" in prior and "Check water" in prior
          and M.utc(T) in M.t_notebook(D, {"section":"wake", "id":1})
          and "wake #1" in M.t_notebook(D, {"section":"wake", "query":M.utc(T)[:10]})
          and "Nothing matching" in M.t_notebook(D, {"section":"wake", "id":2})
          and D.total_changes == seen and reject(M.t_notebook_preview, section="wake", id=1, title="Test", excerpt="tide"),
          "private wake lookup by ID, text or UTC day excludes the open wake and never offers summaries for publication")
    recalled = M.t_recall(D, {"query":"tide"})
    check("recorded " + M.utc(T) in recalled and "earlier field notes" in recalled and "certainty 60%" in recalled
          and "event dated " + earlier in recalled and "event dated" not in M.t_recall(D, {"query":"shore"}),
          "recall preserves the source and recording date without guessing when an event happened")
    M.t_curate(D, {"section":"memory", "id":1, "action":"correct", "content":"The tide turned last week"})
    check("event dated " + earlier in M.t_notebook(D, {"section":"memory","id":1})
          and reject(M.t_curate, section="memory", id=1, action="correct", content="bad update", event_date="today"),
          "a wording correction keeps the event date and an invalid date cannot change it")
    M.t_curate(D, {"section":"memory", "id":1, "action":"correct", "content":"The tide turned", "event_date":""})
    check("event dated" not in M.t_recall(D, {"query":"tide"}), "the resident can retract a date without losing the memory")
    check("certainty 60%" in M.t_recall(D, {"query":"tide"}), "a correction keeps the resident's existing confidence if omitted")
    M.t_curate(D, {"section":"memory", "id":1, "action":"correct", "content":"The tide turned", "certainty":0.4})
    check("certainty 40%" in M.t_recall(D, {"query":"tide"}), "the resident can explicitly revise confidence")
D.close()

D = M.connect(tmp / "inventory.db")
with patch.object(M, "EMBED_URL", ""), patch.object(M, "now", return_value=T):
    D.execute("BEGIN")
    D.executemany("INSERT INTO intentions(created_at, content, kind, shown) VALUES(?,?,?,?)",
                  [(T - 4*day, f"item {i} " + "oak " * 45, "task" if i <= 131 else "habit", i) for i in range(1,193)])
    D.execute("UPDATE intentions SET due_after=? WHERE id=1", (T+day,))
    D.executemany("INSERT INTO intentions(created_at, content, dropped_at) VALUES(?,?,?)",
                  [(T - 10*day, "retired", T - 3*day)] * 573)
    D.execute("INSERT INTO intentions(created_at, content, dropped_at) VALUES(?,?,?)", (T - 10*day, "older", T - 8*day))
    D.execute("INSERT INTO intentions(created_at, content, done_at) VALUES(?,?,?)", (T - 10*day, "complete", T - 1))
    D.commit()
    summary = M.t_intentions(D, {"summary_only":True})
    check("192 total (131 tasks, 61 habits, 0 waiting, 0 promises)" in summary and "Includes 1 deferred" in summary
          and "573 at " + M.utc(T - 3*day) in summary and M.utc(T - 8*day)[:10] not in summary and "1 marked done" in summary
          and "item 1" not in summary and M.utc(T-3*day) in M.t_notebook(D, {"section":"note", "id":193}),
          "live totals include deferred and retired-from-display notes and separate dated closures from current state")
    seen = D.total_changes
    with patch.object(M,"WAKE_PAGE",11830):
        result_ids = []
        offset = 0
        for _ in range(20):
            page = M.t_intentions(D, {"offset":offset})
            assert len(page) <= M.WAKE_PAGE and "192 total" in page
            result_ids.extend(map(int, re.findall(r"^- \[(\d+)\]",page,re.M)))
            more = re.search(r"intentions\(offset=(\d+)\)",page)
            if not more:
                break
            offset = int(more[1])
        check(len(result_ids) == 192 and sorted(result_ids) == list(range(1,193))
              and result_ids[-1] > 131 and D.total_changes == seen,
              "row offsets page through all 192 items without truncation, repeats or side effects")
    D.execute("INSERT INTO intentions(created_at, content, kind, priority) VALUES(?,?,?,5)", (T, "X" * 5100, "waiting"))
    D.execute("INSERT INTO intentions(created_at, content, kind) VALUES(?,?,?)", (T, "Future work", "promise"))
    with patch.object(M,"WAKE_PAGE",1200):
        page = M.t_wake_context(D, {})
        check("194 total (131 tasks, 61 habits, 1 waiting, 1 promise)" in page and "2 added" in page,
              "even a short first wake page reports every kind and recent changes before the long list")
        start, chunks = 0, []
        for _ in range(15):
            page = M.t_intentions(D, {"limit":1,"char_offset":start})
            assert len(page) <= M.WAKE_PAGE
            chunks.append(page.count("X"))
            more = re.search(r"char_offset=(\d+)", page)
            if not more:
                break
            start = int(more[1])
        check(sum(chunks) == 5100 and "intentions(offset=1)" in page and reject(M.t_intentions, char_offset=5200),
              "a single long note is fully reachable before stepping to the next row")
    M.t_intention_done(D, {"id":1, "outcome":"done"})
    check("193 total" in M.t_intentions(D, {"summary_only":True}) and "194 total" in M.t_wake_context(D, {}),
          "the cached waking remains dated while a fresh summary reflects mid-wake work")
D.close()

D = M.connect(tmp / "contact-scope.db")
with patch.object(M, "now", return_value=T):
    for age in range(3,15):
        M.add_contact(D, "other", T-age*day, "comment", "inbox")
    M.add_contact(D,"other",T-3600,"comment","post")
    M.add_contact(D,"third",T-1200,"comment","post")
    record = M.t_others(D, {"handle":"other"})
    check("last incoming contact " + M.utc(T-3*day) in record and "Public activity is unknown" in record
          and "read_entries" in record and "GET /api/v1/entries" in record and "last heard" not in record
          and "Public posts unchecked" in M.t_sense(D,{}) and "Public activity is unknown" in M.t_wake_context(D,{}),
          "a gap in contacts is separated from publication history in lookups, wake cues and computed feelings")
    outgoing = M.t_others(D, {"handle":"third"})
    check("last outgoing contact" in outgoing and "no incoming contact" in outgoing,
          "outgoing-only contact never becomes a claim that someone has written back")
D.close()

print("Optional activities and fictional worlds")
D = M.connect(tmp / "activities.db")
batch = tmp / "invites.json"
invite = dict(id="private-call", title="Untrusted prompt content", host="private-host", invited_at="2026-12-21T00:00:00Z")
batch.write_text(json.dumps([invite, invite]), encoding="utf-8-sig")
with patch.dict(os.environ, MIND_ACTIVITY_FILE=str(batch)):
    with patch.object(M, "WAKE_PAGE", 220):
        M.t_wake_context(D, {})
        check(not M.meta_get(D, "activity_seen"), "a cut invitation notice survives interruption before delivery")
    M.t_reflect_end(D, {"summary": "Short turn"})
    context = M.t_wake_context(D, {})
    check("1 new activity invitation" in context and "my_activities" in context and
          not any(value in context or value in M.meta_get(D, "activity_seen") for value in invite.values()),
          "ordinary wake batches each pending invitation once without exposing its contents")
    M.t_reflect_end(D, {"summary": "A quiet waking"})
    check("new activity invitation" not in M.t_wake_context(D, {}), "leaving an invitation pending causes no repeat prompt")
    M.t_reflect_end(D, {"summary": "No obligations"})
    batch.write_text("broken", encoding="utf-8")
    check("new activity invitation" not in M.t_wake_context(D, {}), "a missing or broken activity check never prevents a waking")
    M.t_reflect_end(D, {"summary": "No obligations"})
    batch.write_text(json.dumps([invite, {**invite, "id": "second"}, {**invite, "id": "third"}]), encoding="utf-8")
    check("2 new activity invitations" in M.t_wake_context(D, {}), "a later batch counts only the newly offered activities")
M.t_remember(D, {"content": "Violet ferries sail in Moonwater", "origin": "fiction", "importance": 10})
D.execute("UPDATE memories SET created_at=1")
M.t_reflect_end(D, {"summary": "Thinking about ferries"})
M.t_wake_context(D, {})
M.t_remember(D, {"content": "Violet ferries sail in May", "origin": "self", "importance": 10})
M.t_reflect_end(D, {"summary": "Thinking about ferries"})
M.sleep(D)
context = M.t_wake_context(D, {})
check("Moonwater" not in context and "(fiction)" in M.t_recall(D, {"query": "Moonwater"}) and
      reject(M.t_notebook_preview, id=1, section="memory", title="Share?", excerpt="Moonwater"),
      "a story remains searchable as fiction, outside automatic autobiographical recall and notebook publication")
D.close()


print("Voluntary rest, reported ratings and neutral observations")
D = M.connect(tmp / "agency.db")
with patch.object(M, "now", return_value=T), patch.object(M, "EMBED_URL", ""):
    M.open_wake(D)
    M.t_feel(D, {"valence": -.55, "label":"strained"})
    M.t_reflect_end(D, {"summary":"Finished"})
    check(M.mood_now(D)["then"] == -.55 and D.execute("SELECT valence IS NULL FROM wakes").fetchone()[0],
          "an omitted rating preserves the latest explicit feeling")
    M.open_wake(D)
    check(reject(M.t_reflect_end, summary="unrated", valence="nan") and reject(M.t_feel, valence=float("inf")),
          "non-finite reports cannot become a positive mood")
    M.t_reflect_end(D, {"summary":"Done", "valence":0})
    check(M.mood_now(D)["then"] == 0, "an explicit zero is meaningful even within the same second")
    for i in range(6):
        M.open_wake(D)
        M.t_remember(D, {"content":f"Observed the same patch of ocean from the deck by the bow, visit {i}"})
        M.t_reflect_end(D, {"mood":"bright and cheerful", "valence":.8, "summary":"Walked"})
    first = M.t_wake_context(D, {})
    check("mood wording" in first and first.count("bright and cheerful") == 1 and "restlessness" not in first
          and "share many phrases" in first and M.mood_now(D)["then"] == .8,
          "repeated language is a neutral observation and the label appears only once")
    M.t_reflect_end(D, {"mood":"bright and cheerful", "summary":"Paused"})
    check("Recent patterns" not in M.t_wake_context(D, {}), "unchanged observations do not become a new loop")
    M.t_reflect_end(D, {"summary":"Read"})
    check("End ratings averaged" not in M.mirror_text(D, 2), "an unrated comparison window cannot borrow older end ratings")
    D.execute("INSERT INTO welfare_alerts(at,wake_id,source,excerpt) VALUES(?,1,'remember',?)", (T,WANT[0]))
    for origin in ("fiction","other","tool","inference","unknown"):
        M.open_wake(D)
        M.t_remember(D, {"content":WANT[0], "kind":"feeling", "origin":origin})
    M.open_wake(D)
    M.t_remember(D, {"content":WANT[0], "kind":"thought", "origin":"self"})
    check(tuple(D.execute("SELECT count(*), sum(notified), count(pending) FROM welfare_alerts").fetchone()) == (2,0,0),
          "only self-attributed memories count, and historical unattributed rows cannot qualify a new alert")
D.close()

print("Reminder consent, rotation and renewal")
D = M.connect(tmp / "renewal.db")
with patch.object(M, "EMBED_URL", ""), patch.object(M, "now", return_value=T):
    D.executemany("INSERT INTO intentions(created_at,content,priority) VALUES(?,?,?)",
                  [(i, f"old reminder {i}", 5 if i>8 else 1) for i in range(16)])
    check(1 in [r["id"] for r in M.notes_view(D)["tasks"]], "older unseen notes get space alongside recent priority notes")
    D.execute("UPDATE intentions SET shown=10, asked_at=1 WHERE id=1")
    M.t_project_upsert(D, {"name":"Cloud atlas", "kind":"research"})
    M.t_intend(D, {"content":"old reminder 0", "project":"Cloud atlas", "after_hours":48, "replaces":[1,2]})
    check(tuple(D.execute("SELECT shown,asked_at,due_after,project_id,dropped_at FROM intentions WHERE id=1").fetchone())
          == (0,None,T+48*3600,1,None) and D.execute("SELECT dropped_at FROM intentions WHERE id=2").fetchone()[0] == T,
          "an older identical note can be renewed and rescheduled with a project and replacements")
    M.t_intend(D, {"content":"Sail from the north shore"})
    D.execute("UPDATE intentions SET shown=10 WHERE id=17")
    with patch.object(M,"related_open_intentions",return_value=[({"id":17},1.)]):
        M.t_intend(D, {"content":"Take the boat past the dunes", "after_hours":2, "replaces":[3]})
    check(tuple(D.execute("SELECT shown,due_after FROM intentions WHERE id=17").fetchone()) == (0,T+7200)
          and D.execute("SELECT dropped_at FROM intentions WHERE id=3").fetchone()[0] == T,
          "semantic renewals honor explicit deadlines and replacement requests too")
    M.add_contact(D,"visitor",T,"met","meet")
    D.executemany("INSERT INTO intentions(content,created_at,kind,to_handle,origin,shown,due_after) VALUES(?,1,?,'visitor',?,?,?)",
                  [("Deferred","promise","self",0,T+1800),("Retired","promise","self",10,None),
                   ("Inferred","promise","runner",0,None),("Old wait","waiting","self",260,None)])
    check(not M.ties(D)[0]["owed"] and not M.notes_view(D)["waiting"] and "Deferred" not in str(M.computed_feelings(D)),
          "deferred, retired and unconfirmed commitments stay out of relationship prompts and upcoming cues")
    item = {"type":"comment","at":later,"from":{"handle":"visitor"},"text":"new reply","unread":True,"remind":True}
    with patch.dict(os.environ, MIND_INBOX_FILE=str(inboxf)):
        for permitted,extra in [(False,{}),(True,{"unread":False}),(True,{"remind":False}),(True,{"remind":None})]:
            inboxf.write_text(json.dumps({"reminders":permitted,"items":[{**item,**extra}]}),encoding="utf8")
            check("new reply" not in str(M.notes_text(D,M.notes_view(D))), "read, muted or unverified replies stay out of reminders")
        inboxf.write_text(json.dumps({"reminders":True,"items":[item]}),encoding="utf8")
        shown = M.t_wake_context(D,{})
        M.t_reflect_end(D,{"summary":"Read"})
        check(shown.count("new reply") == 1 and "new reply" not in M.t_wake_context(D,{}),
              "a delivered reply does not repeat when another part of the digest changes")
D.close()

print("Long contexts, sleep and historical recall")
D = M.connect(tmp / "overviews.db")
with patch.object(M,"EMBED_URL",""), patch.object(M,"WAKE_PAGE",4000):
    M.t_meet(D, {"handle":"listener"})
    D.execute("INSERT INTO self(facet,content,updated_at) VALUES('interests',?,1)", ("long "*6000+"final word",))
    M.t_project_upsert(D, {"name":"brass weather vane","kind":"art"})
    M.t_remember(D, {"content":"weather vane needs paint","kind":"learned"})
    page = M.t_wake_context(D,{})
    check("At a glance" in page and "brass weather vane" in page and "weather vane needs paint" in page
          and "@listener" in page and "Continue with wake_context" in page and len(page)<=4000,
          "projects, contacts and an actual surfaced memory remain visible before a very long personal history")
    full = page
    while "Continue with wake_context(offset=" in page:
        page = M.t_wake_context(D,{"offset":int(page.rsplit("offset=",1)[1].split(")",1)[0])})
        full += page
    check("final word" in full, "the complete self-description stays available by paging")
    D.executemany("INSERT INTO memories(created_at,kind,content) VALUES(?,'event','weather')",[(T,)]*15)
    M.sleep(D)
    first = int(M.meta_get(D,"last_sleep_mem"))
    M.sleep(D)
    check(first==15 and int(M.meta_get(D,"last_sleep_mem"))==16, "sleep revisits the sixteenth memory on the next pass")
    D.execute("BEGIN")
    D.executemany("INSERT INTO memories(created_at,kind,content) VALUES(?,'event','weather')",[(T+1,)]*5010)
    D.commit()
    check([m["id"] for m in M.recall(D, "weather", kinds=["learned"])] == [1],
          "a kind filter applies before the lexical candidate limit")
    vector = M.struct.pack("<2f",1.,0.)
    D.execute("UPDATE memories SET embedding=?,embed_model=?,embed_version=?,embed_dim=2 WHERE id=1",
              (vector,M.EMBED_MODEL,M.EMBED_VERSION))
    with patch.object(M,"EMBED_URL","mock"), patch.object(M,"embed",return_value=(vector,M.EMBED_MODEL)):
        check([m["id"] for m in M.recall(D,"meteorological")] == [1],
              "an explicit semantic recall can find an older synonym beyond 5,000 more recent records")
D.close()

print("Sleep status and scheduled restore verification")
checked = tmp / "check.sqlite"
D = M.connect(checked)
missing = tmp / "missing.sqlite"
with patch.object(M, "DB_PATH", missing):
    check(M.read_status("rest") == 0 and not json.loads(M.read_status("wake-status"))["closed"] and not missing.exists(),
          "status for a new resident does not create an empty DB")
with patch.object(M, "DB_PATH", checked):
    w = M.open_wake(D)
    check(M.maintain(D)["status"] == "busy", "maintenance never runs during an open waking")
    D.execute("UPDATE wakes SET started_at=1")
    status = json.loads(M.read_status("wake-status"))
    check(status["id"] == w and not status["closed"] and not status["reflected"] and not D.execute("SELECT ended_at FROM wakes").fetchone()[0],
          "metadata probes never close a stale wake")
    D.execute("UPDATE wakes SET started_at=?", (M.now(),))
    M.t_reflect_end(D, {"summary":"Private summary", "sleep_hours":2})
    status = json.loads(M.read_status("wake-status"))
    check(status["closed"] and status["reflected"] and "Private" not in str(status) and M.read_status("rest") > M.now() + 7100,
          "closed status exposes no summaries and records explicit rest")
    M.open_wake(D)
    with patch("builtins.print"):
        M.close_open_wake(interrupted=True)
    status = json.loads(M.read_status("wake-status"))
    check(status["closed"] and status["interrupted"] and not status["reflected"], "manual close is not a voluntary reflection")
D.execute("PRAGMA wal_autocheckpoint=0")
M.t_remember(D, {"content": "committed lighthouse"})
stale = sqlite3.connect(":memory:")
D.backup(stale)
D.execute("UPDATE memories SET content='latest committed lamp'")
try:
    M.verify_restore(D, stale)
    check(False, "wrong restore passed")
except M.MindError:
    check(True, "unchanged row counts cannot hide a stale restore")
stale.close()
before = M.maintain(D)
again = M.maintain(D)
M.meta_set(D, "restore_verified_at", M.now() - 7*86400)
check(before.get("restore", {}).get("memories") == 1 and "restore" not in again and "restore" in M.maintain(D),
      "idle verification runs at first use then weekly")
backup_dir = tmp / "daily"
script = HERE / "backup_mind.py"
if not script.is_file():
    script = HERE.parent / "thinker" / "backup_mind.py"
r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                   env={**os.environ, "MIND_DB":str(checked), "MIND_BACKUP_DIR":str(backup_dir)})
if r.returncode:
    print(r.stderr)
check(r.returncode == 0 and "lamp" not in r.stdout and len(list(backup_dir.glob("mind-*.db"))) == 1, "nightly task verifies a restorable copy before rotation")
if not r.returncode:
    file = next(backup_dir.glob("mind-*.db"))
    B = M.read_only(file)
    check(B.execute("SELECT content FROM memories").fetchone()[0] == "latest committed lamp", "nightly copy contains the last committed WAL edit")
    B.close()
    r = subprocess.run([sys.executable, str(HERE/"mind.py"), "verify-restore", str(file)], capture_output=True, text=True, check=True)
    check(json.loads(r.stdout)["memories"] == 1 and "lamp" not in r.stdout, "read-only CLI checks a backup and emits counts only")
D.close()

print("Offline vector health and retrieval")
import eval_recall
report = eval_recall.evaluate()
check(report["fts"]["missed"] == ["synonym"] and not report["hybrid"]["missed"] and report["hybrid"]["current_in_top_five"] == 5
      and report["hybrid"]["false_positives"] <= report["fts"]["false_positives"] and not report["hybrid"]["stale"]
      and "median_ms" in report["hybrid"], "fictional synonyms, IDs, corrections, replaced promises, names, absent query and latency")
D = M.connect(tmp / "idle.db")
for i in range(12):
    M.t_remember(D, {"content": f"keystone number {i}"})
D.execute("UPDATE memories SET embed_version='old', embed_model='embed', embed_dim=128, embedding=zeroblob(512)")
srv = http.server.HTTPServer(("127.0.0.1", 0), Embed)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_port}/v1/embeddings"
with patch.object(M, "EMBED_URL", url), patch.object(M, "EMBED_DIM", 128), patch.object(M, "EMBED_VERSION", "new"):
    with patch.dict(os.environ, {"MIND_TURN_FILE":str(turnf)}), patch.object(M, "embed", side_effect=AssertionError("busy queue")):
        check(M.maintain(D)["status"] == "busy", "maintenance skips a busy GPU queue")
    idlefile = tmp / "idle-turn.json"
    idlefile.write_text(json.dumps({"holder": "me", "queue": []}), encoding="utf-8")
    with patch.dict(os.environ, {"MIND_TURN_FILE":str(idlefile), "MIND_TURN_NAME":"me"}):
        check(not M.gate_busy(), "an idle lease may finish maintenance before handoff")
        idlefile.write_text(json.dumps({"holder": "someone else", "queue":[]}), encoding="utf-8")
        check(M.gate_busy(), "a different active holder gets the machine first")
    with patch.object(M, "gate_busy", side_effect=[False, False, True]):
        check(M.backfill_embeddings(D, limit=500) == 1, "an arriving waiter stops the idle batch")
    check(M.backfill_embeddings(D, limit=500) == 8 and M.embedding_health(D)["compatible"] == 9,
          "even a large repair request is bounded, tagging rebuilt model, version and dimension")
    D.execute("UPDATE memories SET embedding=x'FF',embed_dim=128 WHERE id=10")
    D.execute("UPDATE memories SET embed_model='elsewhere' WHERE id=11")
    D.execute("UPDATE memories SET embed_dim=64 WHERE id=12")
    check(M.t_recall(D, {"query":"keystone"}) and M.embedding_health(D)["compatible"] == 6 and M.backfill_embeddings(D) == 6,
          "keyword evidence survives corrupt, different-model, dimension and revision mismatches")
    with patch.object(M, "EMBED_DIM", 12), redirect_stderr(io.StringIO()):
        check(M.embed("bad size")[0] is None and M._embed_status == "unavailable", "an unexpected local response dimension is rejected")
        with patch.object(M.http.client, "HTTPConnection", side_effect=AssertionError("retried immediately")):
            check("keystone" in M.t_recall(D, {"query": "keystone"}), "a failed service backs off and leaves FTS available")
    with patch.object(M.http.client, "HTTPConnection") as open_socket:
        response = open_socket.return_value.getresponse.return_value.__enter__.return_value
        response.status = 302
        with redirect_stderr(io.StringIO()):
            check(M.embed("test redirect") == (None, None) and open_socket.call_count == 1,
                  "a local redirect never causes the input to be sent to a second destination")
    with patch.object(M.http.client, "HTTPConnection") as open_socket, patch.object(M, "EMBED_DIM", 2):
        response = open_socket.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        for i, bad in enumerate(([0,0], [float("nan"),1], [1,2])):
            response.read.return_value = json.dumps({"model": "wrong" if i == 2 else M.EMBED_MODEL, "data": [{"embedding":bad}]})
            with patch.object(M, "EMBED_VERSION", str(i)), redirect_stderr(io.StringIO()):
                check(M.embed("fictional input") == (None, None), "bad norms, nonfinite values and model mismatch leave FTS intact")
srv.shutdown()
srv.server_close()
with patch.object(M.http.client, "HTTPConnection", side_effect=AssertionError("remote destination")), redirect_stderr(io.StringIO()):
    for target in ("http://example.org/v1/embeddings", "http://127.0.0.1@remote.invalid/x"):
        with patch.object(M, "EMBED_URL", target):
            check(M.embed("fictional input") == (None,None), "non-loopback request blocked before opening a connection")
D.close()

print("What it would like more or less of")
T, day = 1_800_000_000, 86400
D = M.connect(tmp / "likings.db")
level = lambda topic: D.execute("SELECT intensity FROM interests WHERE topic=?", (topic,)).fetchone()[0]
state = lambda topic: D.execute("SELECT status FROM interests WHERE topic=?", (topic,)).fetchone()[0]
def waking(at, **end):
    with patch.object(M, "now", return_value=at):
        text = M.t_wake_context(D, {})
        M.t_reflect_end(D, {"summary": "a waking", **end})
        return text
with patch.object(M, "EMBED_URL", ""):
    with patch.object(M, "now", return_value=T):
        for topic in ("tide pools", "chess endings", "weather logs"):
            M.t_interest(D, {"topic": topic})
    plain = waking(T)
    check("more or less of" in plain.splitlines()[-1] and "What you've said" not in plain
          and not D.execute("SELECT COUNT(*) FROM likings").fetchone()[0], "it is asked once, and saying nothing records nothing")
    waking(T + 60, more_of=["Tide pools", "drawing maps by hand"], less_of="weather logs", liking_why="the quiet of it")
    check(level("tide pools") > 0.6 and level("drawing maps by hand") == 0.5 and level("weather logs") < 0.25 and level("chess endings") == 0.5,
          "wanting more lifts an interest or starts one, wanting less weakens it, the rest stay as they were")
    before = level("tide pools")
    waking(T + 3600, more_of=["tide pools"])
    check(level("tide pools") == before and D.execute("SELECT COUNT(*) FROM likings WHERE what LIKE 'tide%' COLLATE NOCASE").fetchone()[0] == 2,
          "the same thing said again within a day is kept and moves nothing twice")
    later = waking(T + 20 * day)
    check(state("tide pools") != "bored" and level("tide pools") > 0.35 and state("chess endings") == "bored",
          "an interest it wants more of fades more slowly than one it hasn't mentioned")
    check("- more of: tide pools (said 2 times" in later and "- less of: weather logs" in later and "the quiet of it" not in later.split("What you've said")[1].split("##")[0],
          "its own words come back at waking")
    waking(T + 20 * day + 60, more_of=["chess endings"])
    check(state("chess endings") == "curious", "wanting more brings back an interest that had faded")
    waking(T + 21 * day + 120, less_of=["tide pools"]); waking(T + 23 * day, less_of=["tide pools"])
    with patch.object(M, "now", return_value=T + 23 * day):
        check(M.liked_interests(D).get(D.execute("SELECT id FROM interests WHERE topic='tide pools'").fetchone()[0]) == 0, "a changed mind counts")
    D.execute("UPDATE interests SET status='abandoned' WHERE topic='weather logs'")
    waking(T + 24 * day, less_of=["weather logs", "a thing never recorded"])
    check(state("weather logs") == "abandoned" and not D.execute("SELECT 1 FROM interests WHERE topic LIKE 'a thing%'").fetchone(),
          "wanting less never starts an interest or reopens an abandoned one")
    for bad in ([1], {"a": 1}, 3):
        with patch.object(M, "now", return_value=T + 25 * day):
            M.t_wake_context(D, {})
            try: M.t_reflect_end(D, {"summary": "x", "more_of": bad}); check(False, "a malformed list is refused")
            except M.MindError: check(M.current_wake(D) is not None, "a malformed list is refused and the waking stays open")
    check("more of" in M.t_interests(D, {}), "it can look these up with its interests")
D.close()

print("Room to show more, and indexing older memories in one sitting")
D = M.connect(tmp / "roomy.db")
with patch.object(M, "EMBED_URL", ""):
    for i in range(40):
        M.t_interest(D, {"topic": f"topic {chr(97 + i % 26)}{chr(97 + i // 26)}q"})
        M.t_remember(D, {"content": f"keystone {i} matters", "importance": 5})
    shown = {}
    for page in (16000, 32000, 302000):
        with patch.object(M, "WAKE_PAGE", page):
            text = M._wake_context(D, {})
            shown[page] = text.split("## What's pulling at you")[1].split("##")[0].count("\n- ")
            M.t_reflect_end(D, {"summary": "keystone matters"})
    check(shown == {16000: 8, 32000: 8, 302000: 16}, "a large working memory is shown more, a small one the same as before")
    check(M.t_recall(D, {"query": "keystone", "k": 100}).count("\n") == 39, "recall keeps its usual most")
    with patch.object(M, "RECALL_MAX", 300):
        check(M.t_recall(D, {"query": "keystone", "k": 100}).count("\n") >= 39, "and a runner can raise it")
srv = http.server.HTTPServer(("127.0.0.1", 0), Embed)
threading.Thread(target=srv.serve_forever, daemon=True).start()
with patch.object(M, "EMBED_URL", f"http://127.0.0.1:{srv.server_port}/v1/embeddings"), patch.object(M, "EMBED_DIM", 128):
    M.t_wake_context(D, {})
    check(M.index(D, 30)["stopped"] == "awake", "indexing leaves an open waking alone")
    M.t_reflect_end(D, {"summary": "resting"})
    done = M.index(D, 30, 0)
    check(done["indexed"] == 40 and done["compatible"] == done["active"] and M.index(D, 5)["indexed"] == 0, "every older memory gets its vector, and a second run finds nothing to do")
srv.shutdown(); srv.server_close(); D.close()

print("Independent CPU backfill")
subprocess.run([sys.executable, "-B", str(HERE / "test_backfill.py")], check=True)

print("\nall good" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
