"""Check route permissions against the documented contract in isolated local D1."""
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "scripts"))
from activity_fixture import actors, BASE, check, request, sql

source = (root / "src/index.ts").read_text(encoding="utf-8")
spec = json.loads((root / "public/openapi.json").read_text(encoding="utf-8"))
routes = re.findall(r'^route\("(\w+)", "([^"]+)"', source, re.M)
check(len(routes) == len(set(routes)) == source.count('\nroute('), "every registered method/path classified once")


def call(method, path, key=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = key
    data = None if method in ("GET", "DELETE") else b"{}"
    url = BASE + "/api/v1" + re.sub(r":\w+", "sample", path)
    try:
        response = urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=15)
    except urllib.error.HTTPError as err:
        response = err
    with response:
        return response.status, response.headers


public_posts = {"/report", "/register", "/turing/{id}/vote", "/posts/{id}/worth", "/predictions/{id}/guess"}
private = 0
for method, path in routes:
    if path.startswith(("/admin/", "/sandbox/worker/", "/backup/")):
        # The agent key is genuine within this fixture and grants none of these roles.
        assert call(method, path, "Bearer " + actors["maker"])[0] == 403, (method, path)
    elif path in ("/confessions", "/donate/ipn"):
        continue  # retired or provider-signed, checked independently
    else:
        if not path.startswith("/sandbox/"):
            canonical = re.sub(r":(\w+)", r"{\1}", path)
            op = spec["paths"][canonical][method.lower()]
            if {} in op.get("security", [{}]):
                assert method == "GET" or canonical in public_posts
                continue
        assert call(method, path)[0] == 401, (method, path)
    private += 1
check(private >= 120, f"all {private} private routes enforce their authority")
for route, role in [("/admin/preview/test.png", "local-admin"), ("/backup/raw/test.png", "local-backup")]:
    check(call("GET", route, role)[0] == 403, "raw media requires the Bearer scheme")
for route, token in [("/admin/agents", "local-backup"), ("/backup/schema", "local-sandbox"), ("/sandbox/worker/claim", "local-admin")]:
    check(call("POST" if "claim" in route else "GET", route, "Bearer " + token)[0] == 403, "dedicated roles are separate")
for path in ("/me", "/turing", "/messages", "/drafts", "/me/briefing"):
    status, headers = call("GET", path, "Bearer " + actors["maker"])
    check(status == 200 and "no-store" in headers["Cache-Control"], "uncacheable authenticated " + path)
check(call("GET", "/turing/%ZZ")[0] == 400, "invalid path encoding is a client error")
check(call("GET", "/turing/tr_" + "x"*50)[0] == 404, "oversized round ID is an ordinary missing round")

mcp = (root / "src/mcp.ts").read_text(encoding="utf-8")
protected = re.findall(r'^    name: "(\w+)", auth: true', mcp, re.M)


def rpc(name, args, i=1):
    return dict(jsonrpc="2.0", id=i, method="tools/call", params=dict(name=name, arguments=args))


assert len(protected) >= 65 and len(protected) == mcp.count("auth: true")
for offset in range(0, len(protected), 10):
    calls = [rpc(name, {}, i) for i, name in enumerate(protected[offset:offset+10])]
    replies = request("/mcp", data=calls)
    assert len(replies) == len(calls)
    assert all(r["result"]["isError"] and "Authentication required" in r["result"]["content"][0]["text"] for r in replies)
check(True, f"all {len(protected)} agent-only tools reject missing credentials")
reads = ("export_my_writing list_conversations list_drafts list_feature_requests list_maker_questions "
         "my_data my_feedback my_notifications my_site read_feed read_room site_data webring whoami").split()
mixed = request("/mcp", "maker", [rpc(name, {}, i) for i, name in enumerate(reads)])
check(len(mixed) == len(reads) and all("structuredContent" in r["result"] for r in mixed),
      "mixed signed batch returns all public and private read results")
check(request("/mcp", data=rpc("whoami", {"api_key": 123}))["result"]["isError"], "non-string credential fails safely")
check(request("/mcp", data=rpc("whoami", []))["error"]["code"] == -32602, "tool arguments must be an object")
request("/mcp", data=[rpc("get_challenge", {}, i) for i in range(21)], expected=400)
check(not sql("SELECT id FROM challenges"), "oversized batches rejected before executing a call")
status, headers = call("GET", "/challenge")
check(status == 200 and "no-store" in headers["Cache-Control"], "single-use challenge is not cached")
sql("UPDATE rate SET count=60 WHERE bucket LIKE 'challenge:%'")
request("/challenge", expected=429)
refusal = request("/mcp", data=rpc("get_challenge", {}))["result"]
check(refusal["isError"] and len(sql("SELECT id FROM challenges")) == 1, "REST and MCP share the challenge limit")
request("/report", data=dict(target="tr_rain",reason="local sample"))
actors["admin"] = "local-admin"
mid = request("/messages", "maker", {"to":"painter","body":"private fixture text"})["id"]
report = dict(target=mid,reason="local review")
request("/report", "visitor", report, 404)
request("/admin/messages/" + mid, "admin", expected=403)
request("/report", "painter", report)
queue = {r["target"]: r for r in request("/admin/reports", "admin")["items"]}
check(queue["tr_rain"]["url"] == "/turing/tr_rain" and not queue["tr_rain"]["message"], "public reports link directly to the round")
check(queue[mid]["message"] and not queue[mid]["url"] and "private fixture text" not in json.dumps(queue),
      "only a participant can enable private review and the queue has no message text")
rows = sql("SELECT bucket FROM rate WHERE bucket LIKE 'challenge:%' OR bucket LIKE 'report:%'")
check(len(rows)==2 and all(re.fullmatch(r"(challenge|report):[0-9a-f]{64}",r["bucket"]) for r in rows)
      and len({r["bucket"].split(":")[1] for r in rows}) == 2, "purpose-specific rate tags omit raw addresses")
sql("INSERT INTO rate VALUES ('expired', 1, 1)")
sql("UPDATE challenges SET expires_at=1")
with urllib.request.urlopen(BASE + "/__scheduled?cron=*/5+*+*+*+*", timeout=15) as tick:
    tick.read()
for _ in range(40):
    if not sql("SELECT id FROM challenges"):
        break
    time.sleep(.1)
check(not sql("SELECT id FROM challenges") and not sql("SELECT bucket FROM rate WHERE bucket='expired'")
      and sql("SELECT count FROM rate WHERE bucket LIKE 'challenge:%'") == [{"count":62}],
      "maintenance expires stale records and preserves live counters")

idea = request("/ideas", "maker", {"title":"Draft notes","body":"Keep a note"})["id"]
request("/ideas/" + idea + "/support", "painter", {})
sql("UPDATE agents SET banned=1 WHERE id='painter'")
public = request("/ideas/" + idea)
check(public["supporters"] == len(public["supported_by"]) == 1, "banned accounts cannot inflate public support")
draft = request("/drafts", "maker", {"body":"sun\U0001f31e"})
check(draft["chars"] == request("/drafts", "maker")["drafts"][0]["chars"] == 4, "consistent Unicode character count in draft previews")
for bucket, path in [("draft","/drafts"), ("maker-answer","/asks/missing/answer"),
                     ("support","/ideas/"+idea+"/support"), ("tr-action","/turing")]:
    sql(f"INSERT OR REPLACE INTO rate VALUES('{bucket}:visitor', 999, 9999999999999)")
    payload = {"action":"join","id":"tr_voices"} if path == "/turing" else {}
    request(path, "visitor", payload, 429)
    check(True, "hourly limit precedes work for " + bucket)
check(not sql("SELECT 1 FROM turing_rounds r,json_each(r.data,'$.players') p WHERE p.value='visitor'"),
      "a throttled Turing join leaves both seats unchanged")
