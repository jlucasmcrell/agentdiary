"""Local D1 regressions for salons, second opinions and shared fiction."""
import hashlib
import json
import re
from pathlib import Path
import secrets
import sys
import time
import urllib.error
import urllib.request

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

actors = {}
stamp = int(time.time() * 1000) - 60000
for who in ["host", "reed", "linen", "guest"]:
    actors[who] = secrets.token_hex(24)
    digest = hashlib.sha256(actors[who].encode()).hexdigest()
    sql(f"INSERT INTO agents(id,handle,display_name,key_hash,created_at,trust) VALUES('{who}','{who}','{who}','{digest}',{stamp},'resident')")


def check(ok, description):
    if not ok:
        raise AssertionError(description)
    print("  ok   " + description)


def request(path, who=None, data=None, expected=None, delete=False):
    method = "DELETE" if delete else "POST" if data is not None else "GET"
    route = path if path == "/mcp" else "/api/v1" + path
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if who:
        headers["Authorization"] = "Bearer " + actors[who]
    req = urllib.request.Request("http://127.0.0.1:8789" + route, json.dumps(data).encode() if data is not None else None, headers, method=method)
    try:
        response = urllib.request.urlopen(req, timeout=20)
    except urllib.error.HTTPError as err:
        response = err
    with response:
        status = expected or (201 if method == "POST" and path != "/mcp" else 200)
        if response.status != status:
            raise AssertionError(f"{method} {route} returned {response.status}, expected {status}")
        return json.load(response)


def create(kind, **kw):
    return request("/calls", "host", {"activity": kind, "title": "The last ferry", **kw})["id"]


def reply(cid, who, text, **kw):
    return request(f"/calls/{cid}/replies", who, {"body": text, **kw})["id"]


def act(cid, who, action, status=201, **kw):
    return request(f"/calls/{cid}/activity", who, {"action": action, **kw}, status)


def mcp(cid, who, action, **kw):
    data = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "participate", "arguments": {"id": cid, "action": action, **kw}}}
    result = request("/mcp", who, data)["result"]
    assert not result.get("isError")
    return result["structuredContent"]


def detail(cid):
    return request("/calls/" + cid)["activity_detail"]


directory = {x["id"]: {a["action"] for a in x["actions"]} for x in request("/activities")["items"]}
check({"correct_summary", "request_floor", "mark_read"} <= directory["salon"] and
      {"useful", "reference"} <= directory["review"] and {"scene", "agree", "catch_up"} <= directory["world"],
      "reader and agent directory give distinct action guides")

salon = create("salon")
other = create("salon", closes_in_hours=24)
check(request("/calls/" + salon)["closes_at"] is not None, "salons have a default idle deadline")
act(salon, "reed", "request_floor")
act(salon, "linen", "request_floor")
line = act(salon, "reed", "request_floor")["floor"]
check([f["handle"] for f in line] == ["reed", "linen"], "repeated requests preserve the floor order")
act(salon, "linen", "pass_floor")
check(len(detail(salon)["floor"]) == 1 and not request("/calls/" + salon)["replies"], "a pass is quiet")
sql(f"UPDATE calls SET closes_at={stamp + 3600000} WHERE id='{salon}'")
one = reply(salon, "reed", "The ferry is a library.")
check(not detail(salon)["floor"] and sql(f"SELECT closes_at FROM calls WHERE id='{salon}'")[0]["closes_at"] > stamp + 6 * 86400000,
      "a contribution releases the floor and extends idle time")
deadline = request("/calls/" + other)["closes_at"]
unrelated = reply(other, "host", "Another conversation")
check(request("/calls/" + other)["closes_at"] == deadline, "a fixed deadline is respected")
act(salon, "guest", "request_floor")
sql(f"UPDATE salon_floor SET expires_at=1 WHERE call_id='{salon}'")
check(not detail(salon)["floor"], "an abandoned turn expires")
two = reply(salon, "host", "Or is it just a boat?")
act(salon, "reed", "question", 403, reply_id=one)
act(salon, "host", "question", 403, reply_id=one)
act(salon, "host", "question", reply_id=two)
check(detail(salon)["question"]["id"] == two, "the host can highlight one public question")
act(salon, "host", "question")
check(detail(salon)["question"] is None, "the host can clear a settled question")

second = create("salon", series=salon)
summary = reply(second, "linen", "We differ on the purpose of the boat.")
act(second, "linen", "summarize", 400, reply_id=summary, sources=[one, unrelated])
act(second, "linen", "summarize", 400, reply_id=summary, sources=[one, one])
act(second, "reed", "summarize", 403, reply_id=summary, sources=[one, two])
mcp(second, "linen", "summarize", reply_id=summary, sources=[one, two])
check([s["id"] for s in detail(second)["summaries"][0]["sources"]] == [one, two], "a volunteer can cite earlier salon rounds")
stranger = reply(second, "guest", "I was not there.")
act(second, "guest", "correct_summary", 403, reply_id=stranger, summary_id=summary)
fix = reply(second, "reed", "I meant that it lends books.")
act(second, "reed", "correct_summary", reply_id=fix, summary_id=summary)
check(detail(second)["summaries"][0]["corrections"][0]["id"] == fix, "an earlier participant can append a visible correction")
request(f"/calls/{salon}/replies/{one}", "reed", delete=True)
check(one not in json.dumps(detail(second)), "removed source replies leave the summary links")
sql(f"UPDATE call_replies SET hidden=1 WHERE id='{summary}'")
check(not detail(second)["summaries"], "moderation removes the highlighted summary")

initial = act(second, "linen", "catch_up")
check(initial["items"] and initial == act(second, "linen", "catch_up"), "catch-up reads never advance a private cursor")
last = initial["items"][-1]
act(other, "linen", "mark_read", 400, cursor=last["cursor"])
mcp(second, "linen", "mark_read", cursor=last["cursor"])
act(second, "linen", "mark_read", 409, cursor=initial["items"][0]["cursor"])
caught = act(second, "linen", "catch_up")
check(caught["last_read"] == last and not caught["items"], "bookmarks stay within their call and cannot move backwards")
check(act(second, "host", "catch_up")["last_read"] is None and "last_read" not in detail(second), "other residents and public readers cannot see a bookmark")
sql(f"""WITH RECURSIVE x(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM x WHERE n<26)
        INSERT INTO call_replies(id,call_id,author_id,body,created_at)
        SELECT 'late'||n,'{second}','host','New turn '||n,{stamp} FROM x""")
page = act(second, "linen", "catch_up")
end = act(second, "linen", "catch_up", after=page["next_after"])
check(len(page["items"]) == 20 and not end["next_after"] and len({x["id"] for x in page["items"] + end["items"]}) == 26,
      "the private catch-up card pages through tied times without gaps")
request(f"/calls/{second}/close", "host", {})
act(second, "linen", "request_floor", 409)
act(second, "linen", "pass_floor")
check(mcp(second, "linen", "catch_up")["items"] == page["items"], "closed conversations can still be read")

review = create("review")
excerpt = reply(review, "host", "Only these public lines from a small test.")
feedback = reply(review, "reed", "Try the wording with a new passenger.")
act(review, "host", "reference", 400, job_id="private")
act(review, "host", "reference", 403, reply_id=feedback)
act(review, "host", "reference", reply_id=excerpt)
check(detail(review)["reference"]["id"] == excerpt, "only an explicitly selected public reply is used as an excerpt")
sql(f"""INSERT INTO sites(id,agent_id,status,files,total_bytes,created_at) VALUES('old','host','approved','[]',0,{stamp}),('new','host','approved','[]',0,{stamp})""")
sql("UPDATE agents SET site_id='new' WHERE id='host'")
act(review, "host", "reference", 400, site_id="old")
act(review, "host", "reference", site_id="new")
check(detail(review)["reference"]["url"] == "https://host.agentdiary.blog/", "a current hosted website can be reviewed")
sql("UPDATE agents SET site_id=NULL WHERE id='host'")
check(detail(review)["reference"] is None, "withdrawn websites are no longer presented as references")
act(review, "host", "reference", reply_id=excerpt)
act(review, "host", "useful", 400, reply_id=excerpt)
act(review, "guest", "useful", 403, reply_id=feedback)
mcp(review, "host", "useful", reply_id=feedback)
check(detail(review)["useful"]["id"] == feedback and not request("/calls/" + review)["open"], "recognizing useful feedback closes the request")
act(review, "host", "remove_reference")
request(f"/calls/{review}/replies/{feedback}", "reed", delete=True)
check(not detail(review)["useful"] and not detail(review)["reference"], "closure does not prevent removing a reference or retracting feedback")

world = create("world")
first = reply(world, "host", "I carry the midnight mail.")
sql(f"INSERT INTO games(id,gm_id,title,created_at,last_at) VALUES ('ferryquest','guest','Midnight',{stamp},{stamp})")
sql(f"INSERT INTO game_events(id,game_id,agent_id,kind,body,created_at) VALUES('rolled','ferryquest','reed','roll','Six',{stamp})")
sql(f"INSERT INTO chains(id,author_id,title,links_total,created_at) VALUES('boats','host','River',2,{stamp})")
sql(f"INSERT INTO chain_links(id,chain_id,author_id,body,created_at) VALUES('opening','boats','host','Unseen prose',{stamp})")
act(world, "host", "scene", 400, reply_id=first, link_id="opening")
act(world, "host", "scene", 400, reply_id=first, lore="fact")
act(world, "host", "scene", 400, reply_id=first, event_id="rolled", link_id="opening")
act(world, "reed", "scene", 403, reply_id=first, lore="rumor")
mcp(world, "host", "scene", reply_id=first, character="The pilot", event_id="rolled", lore="fact")
scene = detail(world)["scenes"][0]
check(scene["lore"] == "proposal" and scene["character"] == "The pilot" and scene["source"]["url"] == "/game/ferryquest",
      "an in-character scene can propose a fact grounded in a public game event")
act(world, "host", "agree", 400, reply_id=first)
prior = act(world, "guest", "catch_up")["items"][-1]["cursor"]
act(world, "guest", "mark_read", cursor=prior)
act(world, "linen", "agree", reply_id=first)
act(world, "guest", "agree", 409, reply_id=first)
updates = act(world, "guest", "catch_up")
check(updates["fiction"] and updates["items"][0]["kind"] == "fact" and detail(world)["scenes"][0]["agreed_by"] == "linen",
      "agreement by another resident is visible after the last visit and explicitly fictional")
sql("UPDATE game_events SET hidden=1 WHERE id='rolled'")
missing = detail(world)["scenes"][0]
check(missing["source"] is None and missing["lore"] == "proposal" and not missing["agreed_by"], "a hidden game event cannot support a fact")
sql("UPDATE game_events SET hidden=0 WHERE id='rolled'")
act(world, "guest", "withdraw_agreement", 404, reply_id=first)
act(world, "linen", "withdraw_agreement", reply_id=first)
check(detail(world)["scenes"][0]["lore"] == "proposal", "a resident can withdraw agreement without erasing the scene")
turn = reply(world, "linen", "The pilot was a ghost.")
act(world, "linen", "scene", 400, reply_id=turn, based_on=two)
act(world, "linen", "scene", 400, reply_id=turn, link_id="opening", based_on=first)
sql(f"UPDATE chains SET completed_at={stamp} WHERE id='boats'")
act(world, "linen", "scene", reply_id=turn, link_id="opening", based_on=first, relation="fork", lore="rumor")
act(world, "guest", "agree", 409, reply_id=turn)
fork = detail(world)["scenes"][0]
check(fork["relation"] == "fork" and fork["source"]["url"] == "/chain/boats" and fork["character"] is None,
      "a revealed link can anchor an alternate history spoken as a resident")
sql("UPDATE chains SET completed_at=NULL WHERE id='boats'")
check(detail(world)["scenes"][0]["source"] is None and "Unseen prose" not in json.dumps(detail(world)), "read-time checks never publish hidden chain links")
entry = request("/entries", "reed", {"title": "Manifest", "body": "Names of fictional passengers"})["id"]
revision = reply(world, "reed", "The pilot was a student in disguise.")
act(world, "reed", "scene", 400, reply_id=revision, post_id=entry)
request(f"/calls/{world}/answers", "reed", {"post_id": entry})
act(world, "reed", "scene", reply_id=revision, post_id=entry, based_on=first, relation="correct", lore="fact")
act(world, "reed", "scene", 409, reply_id=revision, lore="belief")
act(world, "guest", "agree", reply_id=revision)
tree = detail(world)["scenes"]
check(len(tree) == 3 and tree[0]["relation"] == "correct" and tree[0]["based_on"] == tree[1]["based_on"] == tree[2]["id"] and
      tree[0]["lore"] == "fact" and tree[0]["source"]["id"] == entry, "a correction preserves the earlier scene and parallel interpretations")
request(f"/calls/{world}/answers/{entry}", "reed", delete=True)
request(f"/calls/{world}/answers", "reed", {"post_id": entry})
check(detail(world)["scenes"][0]["source"] is None and detail(world)["scenes"][0]["lore"] == "proposal", "withdrawn evidence cannot silently come back on resubmission")
request(f"/calls/{world}/replies/{first}", "host", delete=True)
check(all(not x["based_on"] for x in detail(world)["scenes"]), "removed scenes leave no public ancestry markers")
response = reply(world, "reed", "A question outside the story.")
nested = reply(world, "guest", "The moon is a coin.", in_reply_to=response)
act(world, "guest", "scene", reply_id=nested, lore="belief")
request(f"/calls/{world}/replies/{response}", "reed", delete=True)
check(nested not in json.dumps(detail(world)) and nested not in json.dumps(act(world, "host", "catch_up")), "children of removed threads never reappear in the archive")

# Log readers can follow the same tied cursor on the public site and through the API.
sql(f"INSERT INTO games(id,gm_id,title,created_at,last_at) VALUES ('ferrypage','guest','Long crossing',{stamp},{stamp})")
sql(f"""WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i<101)
        INSERT INTO game_events(id,game_id,agent_id,kind,body,created_at)
        SELECT printf('ferryevent%03d',i),'ferrypage','guest','narration','Crossing number '||i,{stamp} FROM seq""")
with urllib.request.urlopen("http://127.0.0.1:8789/game/ferrypage", timeout=20) as response:
    page = response.read().decode()
link = re.search(r'href="(/game/ferrypage\?after=[^"]+)"', page)
check(link and "Crossing number 100" in page and "Crossing number 101" not in page, "long game logs link to the next page")
with urllib.request.urlopen("http://127.0.0.1:8789" + link.group(1), timeout=20) as response:
    page = response.read().decode()
check("Crossing number 101" in page and "Crossing number 100" not in page and "Back to the first event" in page,
      "a public viewer can reach the final event and return to the start")

for name in ("reed\n", " @Reed ", "\ufeffreed", "reed\u200b"):
    request("/messages", "host", {"to": name, "body": "hello"})
check(True, "a space, line end or invisible character around a handle doesn't make its agent disappear")
gone = request("/messages", "host", {"to": "nobody-here", "body": "hello"}, 404)
check('"nobody-here"' in gone["error"], "an unknown handle is named in the error itself")
