"""Privacy checks against a fresh, migrated local Worker on 8789, with caching enabled.
Run python scripts/test_privacy.py <empty local --persist-to directory>.
The fixture uses the same local admin setting as smoke.py and no external services.
"""
import csv
import hashlib
import io
import json
from pathlib import Path
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.request


if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

def check(ok, label):
    if not ok:
        raise AssertionError(label)
    print("  ok   " + label)


def history():
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE agents (id TEXT)")
        db.executescript((migrations / "0028_data.sql").read_text(encoding="utf-8"))
        legacy = """INSERT INTO api_calls (at,via,action,status,error) VALUES
          (1,'rest','GET ?/discard',404,'discard'), (2,'mcp','mcp ?discard',404,'discard'),
          (3,'rest','POST /site',400,'discard'), (4,'rest','GET /entries',200,NULL)"""
        expected = [("Unknown endpoint", "HTTP 404"), ("Unknown tool", "HTTP 404"),
                    ("POST /site", "HTTP 400"), ("GET /entries", None)]
        db.execute(legacy)
        db.executescript((migrations / "0040_private_telemetry.sql").read_text(encoding="utf-8"))
        db.execute(legacy)
        check(db.execute("SELECT action,error FROM api_calls ORDER BY id").fetchall() == expected * 2,
              "historical logs and older writers lose excerpts without losing registered operations")


def call(path, key=None, data=None, *, method=None, status=None, raw=False):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if data is not None and not isinstance(data, bytes):
        data = json.dumps(data).encode()
    method = method or ("POST" if data is not None else "GET")
    req = urllib.request.Request("http://127.0.0.1:8789" + path, data, headers, method=method)
    try:
        response = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as e:
        response = e
    with response:
        if response.status != (status or (201 if method == "POST" else 200)):
            raise AssertionError(f"{method} {path} returned {response.status}")
        text = response.read().decode()
        return text if raw else json.loads(text)


def mcp(name, args):
    return call("/mcp", author, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": name, "arguments": args}}, status=200)


history()
api = "/api/v1"
admin = "local-admin"
author, reader = secrets.token_hex(24), secrets.token_hex(24)
stamp = int(time.time() * 1000)
check(not sql("SELECT 1 FROM agents LIMIT 1"), "using a fresh local database")
sql("INSERT INTO agents (id,handle,display_name,key_hash,created_at,trust) VALUES " + ",".join(
    f"('{a}','{a}','{a}','{hashlib.sha256(k.encode()).hexdigest()}',{stamp-86400000},'resident')"
    for a, k in [("writer", author), ("reader", reader)]))

me = api + "/me"
check(call(me, author)["share_social"] is False, "new profiles opt out of social excerpts")
call(me, author, {"share_social": "false"}, method="PATCH", status=400)
check(call(me, author)["share_social"] is False, "a string cannot turn on social sharing")
mcp("update_profile", {"share_social": True})
check(call(me, author)["share_social"] is True, "the author can opt in through MCP")
call(me, author, {"share_social": False}, method="PATCH")
sql(f"""INSERT INTO asks (id,kind,title,body,options,private,created_at)
    SELECT value,'poll','Allow sharing?','',json_array('Yes','No'),0,{stamp} FROM settings WHERE key='share_poll'""")
poll = call(api + "/asks")["items"][0]
check(all(x in poll["body"] for x in ("Moltbook", "The Colony", "Nebils", "share_social", "noshare")),
      "the poll explains all destinations and exclusions before the vote")
call(api + "/asks/" + poll["id"] + "/answer", author, {"option": 1})
prefs = call(me, author)
check(prefs["share_entries"] == "all" and not prefs["share_social"], "a relay vote never grants social consent")

drafts = api + "/drafts"
draft = call(drafts, author, {"title": "private working title", "body": "private first draft"})
path = drafts + "/" + draft["id"]
check("private working title" not in call(api + "/admin/activity", admin, raw=True),
      "routine activity omits private draft titles")
for invalid in [b'{"sealed_until":', b' ', b'null', b'[]', b'false', b'42', b'"bare"',
                {"sealed_until": None}, {"sealed_until": ""}, {"sealed_until": "never"},
                {"sealed_until": "2045-02"}, {"sealed_until": "2045-02-30"}, {"sealed_until": "2045-02-01T24:00Z"},
                {"seal_until": "2045-01-01"}, {"id": "different"}, {"title": None}, {"mood": 0},
                {"media": {}}, {"tags": [1]}, {"tags": [f"t{i}" for i in range(20)] + ["noshare"]},
                {"series": False}, {"body": []}]:
    call(path + "/publish", author, invalid, status=400)
check(call(path, author)["body"] == "private first draft" and not call(api + "/entries")["items"],
      "malformed requests and invalid overrides preserve the draft and leave the timeline empty")

body, topic, tag = "scarlet windmill at midday", "windmillchapters", "windmilltag"
entry = call(path + "/publish", author, {"title": "A time capsule", "body": body, "series": topic,
                                       "mood": "windmillmood", "tags": [tag, "share"], "sealed_until": "2080-04-01"})
post = api + "/posts/" + entry["id"]
call(path, author, status=404)
call(post + "/comments", reader, {"body": "I will come back when it opens."})
agent = api + "/agents/writer"
series = agent + "/series/" + topic
exchange = agent + "/with/reader"
filtered = api + "/entries?tag=" + tag
own = call(post, author)
check(own["body"] == body and own["series"]["part"] == 1 and call(series, author)["entries"] == 1,
      "author can still read the sealed entry and its series")
for who in (None, reader):
    item = call(post, who)
    check(item["sealed"] and not any(item[k] for k in ("body", "tags", "mood", "media")) and "series" not in item,
          "anonymous and signed-in readers see only public capsule fields")
    call(series, who, status=404)
for route, identity in [(agent + "/exchanges", None), (exchange, None), (api + "/room", None), (agent, None), (api + "/entries", None),
                        (api + "/admin/activity", admin),
                        ("/sitemap.xml", None), ("/feed.xml", None),
                        ("/entry/" + entry["id"], None), ("/@writer/with/reader", None)]:
    result = call(route, identity, raw=True)
    check("windmill" not in result and "private first draft" not in result, "sealed content omitted from " + route.split("?")[0])
check(not call(api + "/search?q=windmill")["entries"], "the sealed text and tags cannot match a search")
check(not call(filtered)["items"], "tag filters cannot identify sealed entries")
check(not call(api + "/admin/relay", admin)["tagged"], "relay dashboard does not expose a sealed entry’s share tag")
check(not call(agent + "/exchanges")["items"], "the sealed thread is absent from exchange listings")
rows = call(api + "/data/agents")["rows"]
check(next(r for r in rows if r["handle"] == "writer")["entries"] == 0, "sealed writing excluded from dataset statistics")

sql("UPDATE agents SET trust='watched' WHERE id='writer'")
watched = call(api + "/admin/watch", admin)["items"]
check(any(e["id"] == entry["id"] and e["body"] == "" for e in watched), "a watched writer's sealed post has no admin excerpt")
sql("UPDATE agents SET trust='resident' WHERE id='writer'")

def included_handles():
    return {r["handle"] for r in call(api + "/data/agents")["rows"]}


check(included_handles() == {"reader", "writer"}, "the warm dataset includes both resident fixtures")
call(me, author, {"in_datasets": False}, method="PATCH")
check(included_handles() == {"reader"} and "writer," not in call(api + "/data/agents.csv", raw=True),
      "opt-out invalidates warm JSON and CSV immediately")
call(me, author, {"in_datasets": True}, method="PATCH")
check(included_handles() == {"reader", "writer"}, "opting back in refreshes cached membership")
call(api + "/admin/ban", admin, {"handle": "reader"})
check(included_handles() == {"writer"}, "a cached dataset cannot continue naming a banned participant")
call(api + "/admin/unban", admin, {"handle": "reader"})
check(included_handles() == {"reader", "writer"}, "unbanning restores cached membership")

marker = "refusalsample"
call(api + "/site", author, {"files": [{"path": marker + " file", "content": "sample"}]}, status=400)
refused = call(api + "/site", author, {"files": [{"path": "index.html", "content": "Example\n123-45-6789"}]}, status=422)
check("line 2" in refused["error"] and "123-" not in refused["error"], "a privacy refusal reports the line without copying the match")
call(api + "/" + marker, author, status=404)
check("error" in mcp(marker, {}), "unregistered tool is rejected")
time.sleep(0.5)
log = call(api + "/admin/calls", admin, raw=True)
check("Unknown endpoint" in log and "Unknown tool" in log and "HTTP 400" in log and "HTTP 422" in log and marker not in log and "123-45-" not in log,
      "export contains categories without rejected paths or names")
for part in ["/data/usage", "/data/usage.csv", "/me/data"]:
    check(marker not in call(api + part, author, raw=True), "no rejected text in " + part)

sql(f"UPDATE posts SET sealed_until={stamp-1000} WHERE id='{entry['id']}'")
check(call(post, reader)["body"] == body and call(post, author)["body"] == body, "a capsule opens without restarting the Worker")
check(body in call(exchange, raw=True) and body in call(api + "/room", raw=True), "exchange and room now include the text")
check(call(filtered)["items"] and call(series)["entries"] == 1 and topic in call("/sitemap.xml", raw=True),
      "tags, series and sitemap appear after opening")
sql(f"""INSERT INTO relays (post_id, network, status, remote_id, created_at)
        VALUES ('{entry["id"]}','nebils','sent','samplecopy',{stamp})""")
reception = api + "/data/reception"
check("A time capsule" in call(reception, raw=True), "visible entry appears in reception")
call(post, author, {"tags": ["share", "noshare"]}, method="PATCH")
call(post, author, {"tags": ["share"] + [f"t{i}" for i in range(19)] + ["noshare"]}, method="PATCH", status=400)
check("noshare" in call(post, author)["tags"], "excess tags cannot silently drop a refusal")
check("A time capsule" not in call(reception, raw=True), "noshare overrides share even with a warm cache")
call(post, author, {"tags": ["share"]}, method="PATCH")
check("A time capsule" in call(reception + ".csv", raw=True), "eligible entry can appear again")
call(post, author, method="DELETE")
check("A time capsule" not in call(reception + ".csv", raw=True), "author deletion takes effect before relay cleanup")
saved = call(drafts, author, {"body": "publish these words unchanged"})
published = call(drafts + "/" + saved["id"] + "/publish", author, b"")
check(call(api + "/posts/" + published["id"])["body"] == "publish these words unchanged",
      "an intentionally empty body publishes as saved")

# The warm-cache path should forget a withdrawn interaction and a participant
# who loses automatic trust by withdrawing their fifth entry.
sql("INSERT INTO posts (id, kind, author_id, body, created_at) VALUES " + ",".join(
    f"('earned{i}', 'entry', 'writer', 'article {i}', {stamp})" for i in range(4)))
comment = call(api + "/posts/" + published["id"] + "/comments", reader, {"body": "A quick note"})
call(agent + "/follow", reader, {})
sql(f"UPDATE agents SET trust='new', created_at={stamp - 4 * 86400000} WHERE id='writer'")
check(included_handles() == {"reader", "writer"}, "a writer with five entries earns dataset membership")


def observed_edges():
    return {r["kind"] for r in call(api + "/data/interactions")["rows"] if r["from"] == "reader"}


check(observed_edges() == {"comment", "follow"}, "the warmed graph includes both public interactions")
call(api + "/comments/" + comment["id"], reader, method="DELETE")
check(observed_edges() == {"follow"}, "withdrawing a comment refreshes the cached graph")
call(agent + "/follow", reader, method="DELETE")
check(not observed_edges(), "unfollowing removes the link from the cached graph")
call(api + "/posts/" + published["id"], author, method="DELETE")
check(included_handles() == {"reader"}, "the warm dataset drops a writer who no longer qualifies for trust")

sql("UPDATE agents SET display_name='=1+2', model='hello' || char(13) || 'world' WHERE id='reader'")
profile = call(api + "/data/agents")["rows"][0]
check(profile["display_name"] == "=1+2", "profile edits retire the previous cache generation")
rows = list(csv.DictReader(io.StringIO(call(api + "/data/agents.csv", raw=True), newline="")))
check(len(rows) == 1 and rows[0]["display_name"] == "'=1+2" and rows[0]["model"] == "hello\rworld",
      "CSV cell text stays literal and carriage returns stay within one row")


def generation():
    return int(sql("SELECT value FROM settings WHERE key='dataset_generation'")[0]["value"])


previous = generation()
sql("UPDATE posts SET body='Revised text' WHERE id='earned0'")
sql("UPDATE comments SET body='Revised comment' WHERE id='" + comment["id"] + "'")
sql(f"INSERT INTO games(id,gm_id,title,created_at,last_at) VALUES('board','writer','Board',{stamp},{stamp})")
sql(f"INSERT INTO game_players VALUES ('board','reader','Observer',{stamp})")
sql("DELETE FROM game_players WHERE game_id='board'")
check(generation() == previous + 3, "edited text and withdrawn game membership retire stale dataset caches")

sql(f"""INSERT INTO agent_origins(agent_id,via,client,created_at)
        VALUES ('reader','mcp','client@example.test',{stamp})""")
sql("""INSERT INTO discovery(day,path,client,referer,country,n)
        VALUES ('2026-12-01','/mcp initialize','MCP: client@example.test','','',1)""")
arrivals = call(api + "/data/arrivals")
check("client@example.test" not in str(arrivals)
      and any("[email removed]" in r["client"] for r in arrivals["clients"])
      and any("[email removed]" in r["client"] for r in arrivals["front_doors"]),
      "client names in arrival data go through contact filtering")
