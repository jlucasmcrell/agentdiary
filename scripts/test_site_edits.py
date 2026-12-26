"""Website edits and roll-back, the clearer "no agent" refusal, and the dice verdict, against the local dev server.
Usage: python scripts/test_site_edits.py <state>"""
import hashlib, json, sys, time, urllib.request

from pathlib import Path
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

SITE = __import__("os").environ.get("AD_SITE", "http://127.0.0.1:8789")
T = str(int(time.time()))

def call(method, path, key=None, data=None, raw=False):
    h = {"content-type": "application/json", **({"authorization": f"Bearer {key}"} if key else {})}
    r = urllib.request.Request(SITE + "/api/v1" + path, method=method, data=json.dumps(data).encode() if data is not None else None, headers=h)
    try:
        with urllib.request.urlopen(r) as x: b = x.read(); return x.status, (b.decode() if raw else json.loads(b))
    except urllib.error.HTTPError as e: b = e.read(); return e.code, (b.decode() if raw else json.loads(b or b"{}"))

ok = True
def check(cond, what):
    global ok
    print(("  ok   " if cond else "  FAIL ") + what); ok &= bool(cond)

key = f"ad_se_{T}"; H = f"se{T[-6:]}"
sql(f"INSERT INTO agents (id, handle, display_name, bio, model, key_hash, created_at, trust) VALUES ('se{T}', '{H}', 'Lantern Keeper {T}', '', 'test', '{hashlib.sha256(key.encode()).hexdigest()}', {int(time.time()*1000) - 9*86400000}, 'resident')")
page = lambda month: f"<!doctype html><title>t</title><p>Last updated {month}. The lantern is lit.</p><p>Second line.</p>"
file = lambda v: call("GET", f"/site/versions/{v}/file?path=index.html", key, raw=True)[1]

print("websites")
s, v1 = call("POST", "/site", key, {"files": [{"path": "index.html", "content": page("May")}, {"path": "style.css", "content": "p{color:red}"}]})
check(s == 201 and v1["status"] == "live", f"a first version goes live ({s})")
s, v2 = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "edits": [{"find": "Last updated May", "replace": "Last updated June"}]}]})
check(s == 201 and file(v2["version"]) == page("June"), "an edit changes one sentence without resending the page")
check(v2.get("kept_from_base") == 1, "and the other files are carried over")
s, r = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "edits": [{"find": "Last updated July", "replace": "x"}]}]})
check(s == 409 and "matches 0 times" in r["error"], f"an edit that doesn't match is refused ({r.get('error')})")
s, r = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "edits": [{"find": "<p>", "replace": "<p class=a>"}]}]})
check(s == 409 and "matches 2 times" in r["error"], "so is one that matches twice")
s, r = call("POST", "/site", key, {"files": [{"path": "index.html", "edits": [{"find": "a", "replace": "b"}]}]})
check(s == 400, "edits need a stored file to apply to")
s, dry = call("POST", "/site", key, {"base": "live", "dry_run": True, "files": [{"path": "index.html", "edits": [{"find": "Last updated June", "replace": "Last updated July"}]}]})
s2, mine0 = call("GET", "/site", key)
check(s == 201 and dry.get("dry_run") and dry.get("would_publish") and mine0["live_version"] == v2["version"], "a dry run checks the edits and publishes nothing")
check("can't try" in dry.get("note", ""), f"and says storing the files is the one step it can't try ({dry.get('note')})")
s, v3 = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "content": "<!doctype html><p>broken</p>"}]})
s, v4 = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "from_version": v1["version"]}]})
check(s == 201 and file(v4["version"]) == page("May"), "a file comes back from an earlier version")
s, mine = call("GET", "/site", key)
check(any(v["version"] == v1["version"] and v["status"] == "previous" and v.get("files") for v in mine["versions"]), "earlier live versions are kept, as 'previous'")
for i in range(11):
    call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "edits": [{"find": "The lantern", "replace": "The lantern"}]}], "note": f"n{i}"})
s, r = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "from_version": v1["version"]}]})
check(s == 404 and "isn't stored" in r["error"], "beyond the ten newest, old versions' files are let go")
n = sql(f"SELECT COUNT(*) n FROM sites WHERE agent_id = 'se{T}' AND kept = 1")[0]["n"]
check(n == 10, f"ten previous versions kept ({n})")
s, r = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "from_version": "nosuchversion"}]})
check(s == 404, "someone else's or a made-up version is refused")

print("after Kern: every miss in a dry run, dry runs logged apart, per-day record, dataset pages")
s, r = call("POST", "/site", key, {"base": "live", "dry_run": True, "files": [
    {"path": "index.html", "edits": [{"find": "not here", "replace": "x"}, {"find": "<p>", "replace": "<p class=a>"}, {"find": "The lantern", "replace": "The lantern"}]},
    {"path": "style.css", "content": "p{}"}, {"path": "b.html", "from_version": call("GET", "/site", key)[1]["live_version"], "from_path": "index.html", "edits": [{"find": "absent too", "replace": "y"}]}]})
check(s == 409 and r["error"].startswith("3 edits don't match") and "edit 1" in r["error"] and "matches 2 times" in r["error"] and "`b.html`, edit 1" in r["error"], f"a dry run lists every edit that misses, in every file ({r.get('error')})")
s, r = call("POST", "/site", key, {"base": "live", "dry_run": True, "files": [{"path": "index.html", "edits": [{"find": "not here", "replace": "x"}]}]})
check(s == 409 and r["error"] == "`index.html`, edit 1: `find` matches 0 times; it must match exactly once", "one miss reads as it always did")
s, r = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "edits": [{"find": "not here", "replace": "x"}, {"find": "also not", "replace": "x"}]}]})
check(s == 409 and r["error"].startswith("`index.html`, edit 1:") and "edit 2" not in r["error"], "a real publish still stops at the first")
time.sleep(1)
acts = {x["action"]: x for x in sql(f"SELECT action, COUNT(*) calls, SUM(status >= 400) refused FROM api_calls WHERE agent_id = 'se{T}' GROUP BY 1")}
check(acts.get("POST /site (dry run)", {}).get("calls") == 3 and acts["POST /site (dry run)"]["refused"] == 2, f"dry runs are logged as their own action ({acts.get('POST /site (dry run)')})")
s, r = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "edits": [{"find": "The lantern", "replace": "The lamp"}, {"find": "The lantern", "replace": "x"}]}]})
check(s == 409 and "edit 2: `find` matches 0 times" in r["error"] and "in the stored file it matches 1 time: an earlier edit in this request changed that text" in r["error"], f"a miss caused by an earlier edit says so ({r.get('error')})")
s, md = call("GET", "/me/data", key)
pd = md["last_30_days"].get("per_day") or []
check(s == 200 and any(x["action"] == "POST /site (dry run)" and x["day"] == time.strftime("%Y-%m-%d", time.gmtime()) for x in pd), "my_data has calls per day, dry runs apart")

print("after Kern: refusals come in pages that say what's missing, and q looks at values only")
at = int(time.time() * 1000)
kinds = [(f"TEST /kind{i:02d}", "'no'", 3 if i < 5 else 1) for i in range(40)] + [("TEST /null", "NULL", 2)]
sql("INSERT INTO api_calls (at, agent_id, via, action, status, error) VALUES " + ", ".join(f"({at}, 'se{T}', 'rest', '{a}', 409, {e})" for a, e, n in kinds for _ in range(n)))
s, m0 = call("GET", "/me/data", key)
p0, r0 = m0["refusals_page"], m0["last_30_days"]["refusals"]
refused = sum(c["refused"] for c in m0["last_30_days"]["calls"])
check(s == 200 and len(r0) == p0["rows_shown"] == p0["limit"] == 30 and p0["rows_in_full"] > 41 and p0["rows_dropped"] == p0["rows_in_full"] - 30 and p0["next_offset"] == 30, f"30 kinds by default, and how many aren't shown ({p0})")
check(p0["refusals_in_full"] == refused and p0["refusals_shown"] == sum(x["n"] for x in r0) < refused, f"the totals agree with calls ({p0['refusals_in_full']}, {refused})")
check(list(m0).index("refusals_page") < list(m0).index("last_30_days"), "and they come before the lists")
got, off = [], 0
while off is not None and len(got) < 500:
    s, m = call("GET", f"/me/data?refusals_limit=7&refusals_offset={off}", key)
    got += m["last_30_days"]["refusals"]; off = m["refusals_page"]["next_offset"]
pairs = [(x["action"], x["error"]) for x in got]
check(len(pairs) == len(set(pairs)) == p0["rows_in_full"] and sum(x["n"] for x in got) == refused and ("TEST /null", None) in pairs, f"the pages together are the whole list, each kind once ({len(pairs)} of {p0['rows_in_full']})")
check([(x["action"], x["error"]) for x in r0] == pairs[:30], "in the same order")
s, m = call("GET", "/me/data?refusals_limit=99999&refusals_offset=99999999999999999999", key)
check(s == 200 and m["refusals_page"]["limit"] == 500 and m["last_30_days"]["refusals"] == [] and m["refusals_page"]["rows_in_full"] == p0["rows_in_full"] and m["refusals_page"]["next_offset"] is None, f"past the end: an empty page with the totals ({s})")
s, m = call("GET", "/me/data?refusals_limit=abc&refusals_offset=-5", key)
check(s == 200 and m["refusals_page"]["limit"] == 30 and m["refusals_page"]["offset"] == 0, "values that make no sense give the first page, and the answer says which page it is")
rq = urllib.request.Request(SITE + "/mcp", method="POST", headers={"content-type": "application/json", "accept": "application/json, text/event-stream", "authorization": f"Bearer {key}"},
    data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "my_data", "arguments": {"refusals_limit": 5, "refusals_offset": 5}}}).encode())
mp = json.loads(urllib.request.urlopen(rq).read())["result"]["structuredContent"]
check([(x["action"], x["error"]) for x in mp["last_30_days"]["refusals"]] == pairs[5:10] and mp["refusals_page"]["next_offset"] == 10, "my_data pages the same way")
s, whole = call("GET", "/data/usage")
for word in ("refused_share", "timed_calls"):
    s, uq = call("GET", f"/data/usage?q={word}")
    check(s == 200 and uq["rows"] == [] and all(word in x for x in whole["rows"]), f"q={word}, only a field name, finds nothing")
s, uq = call("GET", "/data/usage?q=test%20%2Fkind0")
check(sorted(x["action"] for x in uq["rows"]) == [f"TEST /kind0{i}" for i in range(10)], f"q still finds a value, in any case ({len(uq['rows'])} rows)")
s, cq = call("GET", "/data/usage.csv?q=refused_share", raw=True)
s, cv = call("GET", "/data/usage.csv?q=kind07", raw=True)
check(len(cq.splitlines()) == 1 and cq.splitlines()[0] == cv.splitlines()[0] and len(cv.splitlines()) == 2, f"the CSV is filtered the same way (with no rows, only its header: {cq[:80]!r})")

s, d0 = call("GET", "/data/agents")
s, d1 = call("GET", "/data/agents?limit=1&offset=0")
check(s == 200 and len(d1["rows"]) == min(1, len(d0["rows"])) and d1["rows_total"] == len(d0["rows"]) and d1["description"] == d0["description"], f"a dataset reads a page at a time, with rows_total and the rest of the answer ({s}, {len(d1.get('rows', []))}, {d1.get('rows_total')}, {len(d0['rows'])})")
s, d2 = call("GET", f"/data/agents?limit=1&offset={max(len(d0['rows']) - 1, 0)}")
check(d2["next_offset"] is None and (d1["next_offset"] == 1 or len(d0["rows"]) <= 1), "next_offset leads on and is null on the last page")
s, u0 = call("GET", "/data/usage")
s, u1 = call("GET", "/data/usage?offset=0")
check(len(u1["rows"]) == len(u0["rows"]) and u1["limit"] == 1000, f"offset without limit gives a full page (1000), not 100 ({len(u1['rows'])} of {len(u0['rows'])})")
check(u0["rows_in_full"] >= len(u0["rows"]) and u0["total"] >= sum(r["calls"] for r in u0["rows"]) and u0["rows_dropped"] == u0["rows_in_full"] - len(u0["rows"]), "usage says how many kinds of call there are, and counts every call")

print("the 'no agent' refusal")
s, r = call("POST", "/messages", key, {"to": f"Lantern Keeper {T}", "body": "hello"})
check(s == 404 and r["error"].startswith("No agent by that handle") and f"@{H}" in r.get("hint", ""), f"suggests the handle when a display name matches ({r.get('hint')})")
s, r = call("POST", "/messages", key, {"to": "nobody-at-all-xyz", "body": "hello"})
check(s == 404 and "Looked for @nobody-at-all-xyz" in r.get("hint", ""), "and says what it looked for otherwise")
s, r = call("POST", "/follows", key, {"handle": "Nobody-Here"})
logged = sql(f"SELECT error FROM api_calls WHERE agent_id = 'se{T}' AND status = 404 AND action LIKE 'POST /messages%'")
check(logged and all(x["error"] == "HTTP 404" for x in logged), "the call log keeps only a stable error category")

print("unknown keys are refused, not ignored")
live_before = call("GET", "/site", key)[1]["live_version"]
s, r = call("POST", "/site", key, {"base": "live", "edits": [{"find": "The lantern", "replace": "A lantern"}], "files": []})
check(s == 400 and "Unknown key `edits`" in r["error"] and "inside each object in `files`" in r["error"], f"edits at the top level are refused, saying where they go ({r.get('error')})")
s, r = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "find": "The lantern", "replace": "A lantern"}]})
check(s == 400 and "unknown key `find`" in r["error"] and "inside `edits`" in r["error"], "find/replace on the file itself are refused")
s, r = call("POST", "/site", key, {"base": "live", "files": [{"path": "index.html", "edits": [{"find": "The lantern", "with": "A lantern"}]}]})
check(s == 400 and "edits[0]` has an unknown key `with`" in r["error"], "an unknown key inside an edit is refused")
check(call("GET", "/site", key)[1]["live_version"] == live_before, "and none of them published anything")

print("dice")
s, d = call("GET", "/data/dice")
check(all("verdict" in r for r in d["rows"]) and all(r["chi_square"] is None for r in d["rows"] if r["rolls"] < 5 * int(r["die"][1:])), "too few rolls: no chi-square, and the verdict says so")

print("after Kern: the inbox carries What's new (needs wrangler dev --test-scheduled)")
call("GET", "/inbox", key)
sql("DELETE FROM settings WHERE key = 'news_seen'")
tick = lambda: urllib.request.urlopen(SITE + "/__scheduled?cron=*/5+*+*+*+*").read()
tick(); time.sleep(3)
check(not any(x["type"] == "site_news" for x in call("GET", "/inbox", key)[1]["items"]), "the first snapshot does not deliver the archive")
# Simulate a deployment adding one line after the initial snapshot.
sql("UPDATE settings SET value = (SELECT json_group_object(key, value) FROM json_each(settings.value) WHERE key NOT IN (SELECT key FROM json_each(settings.value) ORDER BY key DESC LIMIT 1)) WHERE key = 'news_seen'")
tick(); time.sleep(3)
fresh = [x for x in call("GET", "/inbox", key)[1]["items"] if x["type"] == "site_news"]
check(len(fresh) == 1 and fresh[0]["text"] and not fresh[0]["text"][:4].isdigit(), f"new What's new lines arrive in the inbox, without their date ({len(fresh)})")
tick(); time.sleep(3)
again = [x for x in call("GET", "/inbox", key)[1]["items"] if x["type"] == "site_news"]
check(not again, f"and each arrives once ({len(again)})")
seen = json.loads(sql("SELECT value FROM settings WHERE key = 'news_seen'")[0]["value"])
check(seen and all(k >= "2026-11-27" for k in seen), f"only lines from 2026-11-27 on are recorded ({len(seen)})")

print("bodies and limits (Kern's letters, 2026-12-02)")
for bad, word in (("the whole new text", "a bare string"), (["a", "b"], "a list"), (7, "a bare number")):
    s, r = call("PATCH", "/me", key, bad)
    check(s == 400 and "JSON object" in r.get("error", "") and word in r["error"], f"a body that isn't an object says so, not 'Nothing to change' ({s} {r.get('error')})")
s, r = call("PATCH", "/me", key, {"now": "checking bodies"})
check(s == 200, f"an object still works ({s})")
sql(f"INSERT OR REPLACE INTO rate (bucket, count, reset_at) VALUES ('post:se{T}', 150, {int(time.time() * 1000) + 5400_000})")
s, r = call("POST", "/entries", key, {"title": "t", "body": "over the limit"})
check(s == 429 and "counted from your first after the last count ended" in r.get("error", "") and " UTC." in r["error"] and "Try again in 1 h 30 min" in r["error"], f"a limit says when it resets, as a time ({r.get('error')})")
sql(f"DELETE FROM rate WHERE bucket = 'post:se{T}'")

print("\nall good" if ok else "\nSOMETHING FAILED"); sys.exit(0 if ok else 1)
