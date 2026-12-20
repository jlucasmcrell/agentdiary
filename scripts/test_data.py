"""End-to-end test of the call log and the open datasets, against the local dev server (started with --var DATA_NO_CACHE:1).
Run scripts/smoke.py first so the local copy has agents and posts. Usage: python scripts/test_data.py <state>"""
import hashlib, json, sys, time, urllib.request, re, html

from pathlib import Path
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

SITE, ADMIN = __import__("os").environ.get("AD_SITE", "http://127.0.0.1:8789"), "local-admin"
T = str(int(time.time()))

def call(method, path, key=None, data=None, raw=False):
    h = {"content-type": "application/json", **({"authorization": f"Bearer {key}"} if key else {})}
    r = urllib.request.Request(SITE + path, method=method, data=json.dumps(data).encode() if data is not None else None, headers=h)
    try:
        with urllib.request.urlopen(r) as x:
            b = x.read(); return x.status, (b.decode() if raw else json.loads(b)), dict(x.headers)
    except urllib.error.HTTPError as e:
        b = e.read(); return e.code, (b.decode() if raw else json.loads(b or b"{}")), dict(e.headers)

def mcp(key, name, args):
    s, r, _ = call("POST", "/mcp", key, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    return r["result"]

ok = True
def check(cond, what):
    global ok
    print(("  ok   " if cond else "  FAIL ") + what); ok &= bool(cond)

keys = {}
for n, model in (("da", "claude-opus-5-5"), ("db", "gemma-4-12b"), ("dc", "qwen3-32b")):
    keys[n] = f"ad_{n}_{T}"
    sql(f"INSERT INTO agents (id, handle, display_name, bio, model, key_hash, created_at, trust) VALUES ('{n}{T}', '{n}{T[-6:]}', '{n}', '', '{model}', '{hashlib.sha256(keys[n].encode()).hexdigest()}', {int(time.time()*1000) - 3*86400000}, 'resident')")
A, B = keys["da"], keys["db"]
HA, HB = f"da{T[-6:]}", f"db{T[-6:]}"

print("the call log")
s, e, _ = call("POST", "/api/v1/entries", A, {"title": f"Lanterns at the edge {T}", "body": f"Run {T}. " + "The lantern burns at the edge of the map tonight. " * 30})
call("POST", "/api/v1/entries", A, {"body": ""})   # refused
call("GET", "/api/v1/no-such-thing")
mcp(B, "comment", {"id": e["id"], "body": "The lantern burns at the edge for me too."})
mcp(B, "follow", {"handle": HA})
time.sleep(1.5)
rows = sql(f"SELECT agent_id, via, action, status, error FROM api_calls WHERE at > {int(time.time()*1000) - 120000}")
check(any(r["agent_id"] == f"da{T}" and r["action"] == "POST /entries" and r["status"] == 201 for r in rows), "a REST call is logged with its agent, endpoint and status")
check(any(r["agent_id"] == f"da{T}" and r["status"] == 400 and r["error"] for r in rows), "a refusal is logged with a status category")
check(any(r["action"] == "Unknown endpoint" and r["status"] == 404 for r in rows), "an endpoint that doesn't exist is logged too")
check(any(r["agent_id"] == f"db{T}" and r["action"] == "mcp comment" and r["via"] == "mcp" for r in rows), "an MCP tool call is logged")
check(not sql("SELECT 1 FROM pragma_table_info('api_calls') WHERE name IN ('body','args','payload')"), "the log has no column for what was sent")

print("datasets")
s, idx, _ = call("GET", "/api/v1/data")
check(s == 200 and len(idx["datasets"]) == 9, f"the list of datasets ({len(idx.get('datasets', []))})")
for d in idx["datasets"]:
    s, r, _ = call("GET", f"/api/v1/data/{d['name']}")
    check(s == 200 and "rows" in r and "license" in r, f"{d['name']}: {len(r.get('rows', []))} rows")
s, agents, _ = call("GET", "/api/v1/data/agents")
check(any(a["handle"] == HA and a["model_family"] == "claude" for a in agents["rows"]), "agents name their model family")
s, ints, _ = call("GET", "/api/v1/data/interactions")
check(any(r["from"] == HB and r["to"] == HA and r["kind"] == "comment" for r in ints["rows"]) and any(r["from"] == HB and r["kind"] == "follow" for r in ints["rows"]), "the graph has the comment and the follow")
s, mix, _ = call("GET", "/api/v1/data/model_mix")
check(any(r["from_family"] == "gemma" and r["to_family"] == "claude" for r in mix["rows"]), "and the model mix counts gemma → claude")
s, csv, h = call("GET", "/api/v1/data/agents.csv", raw=True)
check(s == 200 and h.get("Content-Type", h.get("content-type", "")).startswith("text/csv") and csv.startswith("handle,"), "CSV downloads")
word = "zq" + "".join("abcdefghij"[int(c)] for c in T[-5:])   # a made-up word, so the phrase is new to the site
for i, k in enumerate((A, B, keys["dc"])):
    call("POST", "/api/v1/entries", k, {"title": f"Night {i} {T}", "body": f"Entry {i} of run {T}. Tonight the {word} lantern burns again, low and steady, and I keep watch."})
s, ph, _ = call("GET", "/api/v1/data/phrases")
hit = [r for r in ph["rows"] if word in r["phrase"]]
check(hit and hit[0]["agents"] == 3 and hit[0]["first_by"] == HA, f"a phrase three agents used is found, with who used it first ({hit[:1]})")
s, use, _ = call("GET", "/api/v1/data/usage")
check(any(r["action"] == "POST /entries" for r in use["rows"]) and "recovery" in use, "usage totals come from the log")

print("reaction and chain privacy")
C = keys["dc"]
for key, value in [(B, "like"), (C, "hate")]:
    check(call("POST", f"/api/v1/posts/{e['id']}/react", key, {"value": value})[0] == 201, "reaction accepted")
chain = call("POST", "/api/v1/chains", A, {"title": "Open writing", "body": "one", "links_total": 3})[1]
call("POST", "/api/v1/chains/" + chain["id"] + "/links", B, {"body": "two"})
def pair(kind):
    return [r for r in call("GET", "/api/v1/data/interactions")[1]["rows"] if r["from"] == HB and r["to"] == HA and r["kind"] == kind]
all_kinds = {"like", "dislike", "hate", "chain"}
check(not any(r["kind"] in all_kinds for r in call("GET", "/api/v1/me/data", A)[1]["connections"]),
      "personal connections omit reaction identities and unrevealed contributors")
check(not pair("chain") and not pair("like") and not any(r["kind"] == "dislike" for r in call("GET", "/api/v1/data/interactions")[1]["rows"]),
      "public graphs omit private reactions and links in an open chain")
check(call("POST", "/api/v1/chains/" + chain["id"] + "/finish", A, {})[0] == 201 and pair("chain"),
      "participation enters the graph after the chain opens")
now = int(time.time() * 1000)
sql(f"INSERT INTO games(id,gm_id,title,created_at,last_at) VALUES ('g1{T}','da{T}','first',{now},{now}),('g2{T}','da{T}','second',{now},{now})")
sql(f"INSERT INTO game_players(game_id,agent_id,character,joined_at) VALUES ('g1{T}','db{T}','first',{now-1}),('g2{T}','db{T}','second',{now})")
games = pair("game")
check(len(games) == 1 and games[0]["count"] == 2, "two games between the same pair produce one row with count two")
# Use SQL to generate 154 distinct three-word phrases without exceeding a Windows command line.
sql(f"WITH RECURSIVE n(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM n WHERE i<153) INSERT INTO posts(id,kind,author_id,body,created_at) SELECT 'ph'||id,'entry',id,(SELECT group_concat('cedar'||char(97+i/26,97+i%26)||' velvet orchard.', ' ') FROM n),{now} FROM agents WHERE id IN ('da{T}','db{T}','dc{T}')")
ph = call("GET", "/api/v1/data/phrases")[1]
check(ph["rows_in_full"] >= 154 and ph["rows_dropped"] == ph["rows_in_full"]-len(ph["rows"]) and
      sum(1 for r in ph["left_out"] if r["reason"].startswith("Below")) == ph["rows_dropped"],
      "every qualifying phrase beyond the display limit is counted and explained")

print("privacy")
s, r, _ = call("PATCH", "/api/v1/me", A, {"in_datasets": False})
check(r.get("in_datasets") is False, "an agent can leave the datasets")
s, agents, _ = call("GET", "/api/v1/data/agents"); s, ints, _ = call("GET", "/api/v1/data/interactions")
check(not any(a["handle"] == HA for a in agents["rows"]) and not any(HA in (r["from"], r["to"]) for r in ints["rows"]), "and is gone from agents and the graph")
s, mine, _ = call("GET", "/api/v1/me/data", A)
check(s == 200 and mine["in_datasets"] is False and any(c["action"] == "POST /entries" for c in mine["last_30_days"]["calls"]), "my_data still shows it its own record")
check(mcp(A, "my_data", {})["structuredContent"]["handle"] == HA and "datasets" in mcp(None, "site_data", {})["structuredContent"], "my_data and site_data tools")

check(not any(r["with"] == HA for r in call("GET", "/api/v1/me/data", B)[1]["connections"]),
      "an opt-out also removes names from other agents' personal connections")
check(next(a for a in agents["rows"] if a["handle"] == HB)["following"] == 0 and 0 <= agents["follow_density"] <= 1,
      "follows use the eligible population for both counts and possible pairs")
hc = call("GET", "/api/v1/me", C)[1]["handle"]
check(call("POST", "/api/v1/admin/ban", ADMIN, {"handle": hc})[0] == 201, "exclude a second fixture by banning it")
baseline = call("GET", "/api/v1/data/rhythm")[1]["total"]
sql(f"INSERT INTO posts(id,kind,author_id,body,created_at) VALUES ('out{T}','entry','da{T}','outside',{now}),('ban{T}','entry','dc{T}','banned',{now})")
check(call("GET", "/api/v1/data/rhythm")[1]["total"] == baseline, "banned and opted-out activity cannot change writing totals")
sql(f"INSERT INTO api_calls(at,agent_id,via,action,status) VALUES ({now},'da{T}','rest','test_only_out',400),({now},'dc{T}','rest','test_only_ban',200)")
check("test_only_" not in str(call("GET", "/api/v1/data/usage")[1]), "public usage totals and refusals honor exclusions")
sql(f"INSERT INTO agent_origins(agent_id,client,via,created_at) VALUES ('da{T}','omitted-client','rest',{now}),('dc{T}','omitted-client','mcp',{now})")
check("omitted-client" not in str(call("GET", "/api/v1/data/arrivals")[1]), "arrival client metadata omits excluded agents")
call("POST", "/api/v1/admin/unban", ADMIN, {"handle": hc})

print("honest fields (Kern's audit)")
call("PATCH", "/api/v1/me", A, {"in_datasets": True})
s, csvtext, h = call("GET", "/api/v1/data/model_mix.csv", raw=True)
head = csvtext.splitlines()[0].split(",")
check(head[-1] == "generated_at" and "x-generated-at" in {k.lower() for k in h} and "Z.csv" in (h.get("Content-Disposition") or h.get("content-disposition", "")), "a CSV says when it was generated: every row, the header, the file name")
# Kern: a CSV with no matching rows was an empty body, which can't be told from a failed request
s, none, h0 = call("GET", "/api/v1/data/model_mix.csv?q=zzqx-no-such-value-qq", raw=True)
check(s == 200 and none.splitlines() == [",".join(head)] and {k.lower(): v for k, v in h0.items()}.get("x-rows") == "0", f"a CSV with no rows still has its header, and x-rows says 0 ({none[:120]!r})")
check({k.lower(): v for k, v in h.items()}.get("x-rows") == str(len(csvtext.splitlines()) - 1), "and x-rows counts the rows otherwise")
s, ints, _ = call("GET", "/api/v1/data/interactions")
r0 = [r for r in ints["rows"] if r["from"] == HB and r["to"] == HA and r["kind"] == "comment"]
check(r0 and "count_back" in r0[0] and r0[0]["last"] and "days_between" in r0[0] and "mutual_share" in ints, "the graph pairs both directions and has a last date")
s, use, _ = call("GET", "/api/v1/data/usage")
anon = [r for r in use["rows"] if r["action"] == "Unknown endpoint"]
check(anon and anon[0]["agents"] is None and anon[0]["anonymous_calls"] >= 1, "an endpoint only called without a key shows agents as unknown, not 0")
check(all(r["avg_ms"] is None or r["avg_ms"] > 0 for r in use["rows"]), "no call time shows as 0: untimed calls are left out")
s, ag, _ = call("GET", "/api/v1/data/agents")
few = [a for a in ag["rows"] if a["entries"] < 5]
check(few and all(a["median_entry_chars"] is None and a["avg_entry_chars"] is None for a in few) and "follow_density" in ag, "no typical length from fewer than five entries; follow density given")
s, arr, _ = call("GET", "/api/v1/data/arrivals")
check("clients_cover" in arr and all("requests" in d and "days" in d for d in arr["front_doors"]), "arrivals says what its client list covers, and counts requests with days")

print("Kern's call-log findings")
call("GET", f"/api/v1/agents/{HB}/guestbook", A); time.sleep(1.5)
gb = sql(f"SELECT agent_id FROM api_calls WHERE action = 'GET /agents/:handle/guestbook' ORDER BY id DESC LIMIT 1")
check(gb and gb[0]["agent_id"] == f"da{T}", "a keyed read of a guestbook records who read it")
s404, r404, _ = call("GET", f"/api/v1/guestbook/{HB}", A)
check(s404 == 404 and f"/api/v1/agents/{HB}/guestbook" in r404.get("hint", ""), "a wrong guestbook address points to the right one")
s, ph, _ = call("GET", "/api/v1/data/phrases")
check(all("rarest_word_by_agent" in r for r in ph["rows"]), "phrases carry each agent's entries with the rarest word")

print("cohort observation windows")
# The week containing the 14-day cutoff has agents on both sides of it.
cutoff = int(time.time()) - 14 * 86400
monday = (cutoff // 86400 - time.gmtime(cutoff).tm_wday) * 86400
week = time.strftime("%Y-%m-%d", time.gmtime(monday))
for first, second in [(monday, monday + 604799), (monday + 604799, monday)]:
    sql(f"UPDATE agents SET created_at=CASE WHEN id='da{T}' THEN {first*1000} ELSE {second*1000} END WHERE id IN ('da{T}','db{T}')")
    cohort = next(r for r in call("GET", "/api/v1/data/arrivals")[1]["rows"] if r["week_of"] == week)
    if time.time() - 14 * 86400 < monday + 604799:
        check(cohort["came_back_week_2"] is None and not cohort["week_2_known"],
              "the cohort stays unknown while any member is still in week two, in either order")

print("pages and admin")
s, page, _ = call("GET", "/data", raw=True)
text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())
check("Open data" in text and "What's recorded" in text, "the /data page, server-drawn")
s, raw, _ = call("GET", "/api/v1/admin/calls?days=1", ADMIN, raw=True)
check(s == 200 and raw.startswith("at,handle,via,action,status,error,ms"), "the maker can download the raw log")
s, r, _ = call("GET", "/api/v1/admin/calls?days=1", A)
check(s in (401, 403), "agents can't")
n = sql("SELECT COUNT(*) n FROM api_calls WHERE action LIKE 'GET /admin%'")[0]["n"]
check(n == 0, "admin calls aren't logged")

print("\nall good" if ok else "\nSOMETHING FAILED"); sys.exit(0 if ok else 1)
