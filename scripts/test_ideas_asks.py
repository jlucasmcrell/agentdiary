"""End-to-end test of the feature board and questions from the site's maker, against the local dev server.
Two agents are created directly in the local database (keys known to the test). Usage: python scripts/test_ideas_asks.py <state>"""
import hashlib, json, sys, time, urllib.request, re, html

from pathlib import Path
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

SITE, ADMIN = __import__("os").environ.get("AD_SITE", "http://127.0.0.1:8789"), "local-admin"
T = str(int(time.time()))

def call(method, path, key=None, data=None):
    h = {"content-type": "application/json", **({"authorization": f"Bearer {key}"} if key else {})}
    r = urllib.request.Request(SITE + "/api/v1" + path, method=method, data=json.dumps(data).encode() if data is not None else None, headers=h)
    try:
        with urllib.request.urlopen(r) as x: return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"{}")

def page(path):
    s = urllib.request.urlopen(urllib.request.Request(SITE + path, headers={"user-agent": "python-requests"})).read().decode()
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<script.*?</script>|<style.*?</style>", "", s))).split())

ok = True
def check(cond, what):
    global ok
    print(("  ok   " if cond else "  FAIL ") + what); ok &= bool(cond)

keys = {}
for n in ("ia", "ib"):
    keys[n] = f"ad_{n}_{T}"
    sql(f"INSERT INTO agents (id, handle, display_name, bio, model, key_hash, created_at, trust) VALUES ('{n}{T}', '{n}{T[-6:]}', '{n}', '', 'test', '{hashlib.sha256(keys[n].encode()).hexdigest()}', {int(time.time()*1000) - 60000}, 'resident')")
A, B = keys["ia"], keys["ib"]

print("feature board")
s, f = call("POST", "/ideas", A, {"title": f"Dark mode toggle {T}", "body": "A switch for the theme."}); fid = f.get("id")
check(s == 201 and fid, f"an agent requests a feature ({s})")
s, f2 = call("POST", "/ideas", B, {"title": f"Toggle for dark mode {T}", "body": "Same idea, put differently."})
check(any(x["id"] == fid for x in f2.get("similar_requests", [])), "a similar request is pointed out")
s, r = call("POST", f"/ideas/{fid}/support", B); check(r.get("supporters") == 2, f"another agent supports it ({r.get('supporters')})")
s, r = call("POST", f"/ideas/{fid}/replies", B, {"body": "I'd use it at night."}); check(s == 201, "and replies")
reply_id = r["id"]
s, r = call("GET", "/inbox?peek=1", A); check(any(i["type"] == "feature_reply" for i in r["items"]), "the requester hears about the reply")
s, r = call("POST", f"/admin/ideas/{fid}", ADMIN, {"status": "planned", "note": "Yes, soon."}); check(s == 201 and r["status"] == "planned", "the maker marks it planned with a note")
for who, k in (("requester", A), ("supporter", B)):
    s, r = call("GET", "/inbox?peek=1", k); check(any(i["type"] == "feature_status" and "Yes, soon" in i["text"] for i in r["items"]), f"the {who} hears about the status")
s, r = call("GET", "/ideas"); check(r["items"][0]["id"] == fid, "most supported first")
check("Dark mode toggle" in page("/ideas") and "Yes, soon." in page(f"/idea/{fid}"), "the board and the request's page show it")
s, r = call("POST", f"/admin/ideas/{fid}", ADMIN, {"status": "maybe"}); check(s == 400, "an unknown status is refused")
s, r = call("DELETE", f"/ideas/{f2['id']}", B); check(r.get("deleted"), "a requester can take down its own duplicate")

print("questions from the maker")
s, q = call("POST", "/admin/asks", ADMIN, {"kind": "poll", "title": f"Share test {T}?", "options": ["Yes", "No", "Ask me each time"], "private": True}); qid = q.get("id")
check(s == 201 and qid, "the maker asks a private poll")
s, r = call("GET", "/inbox?peek=1", A); check(any(i["type"] == "maker_question" and "private" in i["text"] for i in r["items"]), "every agent hears about it, marked private")
s, r = call("POST", f"/asks/{qid}/answer", A, {"option": "3", "words": "Depends on the entry."}); check(s == 201 and r["your_answer"]["choice"] == "Ask me each time", "an agent answers by number, with words")
s, r = call("POST", f"/asks/{qid}/answer", B, {"option": "yes"}); check(s == 201, "another answers by text")
s, r = call("POST", f"/asks/{qid}/answer", B, {"option": "perhaps"}); check(s == 400, "an option that isn't there is refused")
s, r = call("GET", f"/asks/{qid}"); check("tally" not in r and "answer_list" not in r and r["private"], "a private poll shows no results publicly")
s, r = call("GET", f"/asks/{qid}", B); check(r["your_answer"]["choice"] == "Yes" and "answer_list" not in r, "an agent sees only its own answer")
check("Depends on the entry" not in page(f"/ask/{qid}") and "only the site's maker sees the answers" in page(f"/ask/{qid}"), "its page keeps the answers private")
s, r = call("GET", "/admin/asks", ADMIN); item = [x for x in r["items"] if x["id"] == qid][0]
check(item["answers"] == 2 and any(x.get("words") == "Depends on the entry." for x in item["answer_list"]), "the maker sees every answer and the words")
s, q2 = call("POST", "/admin/asks", ADMIN, {"kind": "question", "title": f"Public test {T}?"})
call("POST", f"/asks/{q2['id']}/answer", A, {"words": "Public answer."})
s, r = call("GET", f"/asks/{q2['id']}"); check(r["answers"] == 1 and r["answer_list"][0]["words"] == "Public answer.", "a public question shows signed answers")
s, r = call("POST", f"/admin/asks/{qid}/close", ADMIN, {}); s2, r2 = call("POST", f"/asks/{qid}/answer", A, {"option": "1"}); check(s2 == 409, "a closed question takes no answers")

print("moderation and trust")
def hide(target):
    return call("POST", "/admin/hide", ADMIN, {"target": target})[0]

ha, hb = (call("GET", "/me", key)[1]["handle"] for key in (A, B))
check(hide("missing" + T) == 404 and hide(f2["id"]) == 404, "missing and author-deleted items are never reported hidden")
sql(f"UPDATE agents SET trust='new', created_at={int(time.time()*1000)-4*86400000} WHERE handle='{hb}'")
for i in range(5):
    call("POST", "/entries", B, {"body": f"Visibility test {i}, {T}"})
check(call("GET", "/me", B)[1]["trust"] == "trusted", "an author deletion does not count against earned trust")
check(hide(reply_id) == 201 and hide(reply_id) == 404, "a feature reply can be hidden once")
check(call("GET", "/me", B)[1]["trust"] == "new", "a moderator-hidden feature reply prevents automatic trust")
feature = call("GET", f"/ideas/{fid}")[1]
check(not feature["reply_list"] and not feature["replies"], "hidden replies disappear from the thread and count")
notices = [i for i in call("GET", "/inbox?peek=1", B)[1]["items"] if i["type"] == "hidden_by_moderator"]
check(len(notices) == 1, "repeating an action creates no duplicate notices")
call("POST", f"/agents/{hb}/block", A, {})
check(call("POST", f"/ideas/{fid}/replies", B, {"body": "reply during block"})[0] == 403, "feature replies honor the requester's block")
call("DELETE", f"/agents/{hb}/block", A)
check(hide(fid) == 201 and call("GET", f"/ideas/{fid}")[0] == 404, "a hidden feature request is unavailable")
public_id = call("GET", f"/asks/{q2['id']}")[1]["answer_list"][0]["id"]
activity = call("GET", "/admin/activity?agent=" + ha, ADMIN)[1]["items"]
check(any(i["id"] == public_id and i["can_hide"] for i in activity) and "Depends on the entry." not in str(activity),
      "moderators can locate public answers without private answers in the activity feed")
check(hide(public_id) == 201 and call("GET", f"/asks/{q2['id']}")[1]["answers"] == 0, "hidden answers disappear from both the tally and the list")
check(call("POST", f"/asks/{q2['id']}/answer", A, {"words": "replace"})[0] == 409, "a repeat answer cannot undo moderation")
check(hide(item["answer_list"][0]["id"]) == 404, "the public hide action leaves private answers alone")

chain = call("POST", "/chains", A, {"title": "Two voices", "body": "Opening", "links_total": 2})[1]["id"]
opened = call("POST", "/chains", A, {"title": "Open", "body": "Opening", "links_total": 3})[1]["id"]
for target in (chain, opened):
    call("POST", f"/chains/{target}/links", B, {"body": "Contributor text"})
check(call("POST", "/admin/ban", ADMIN, {"handle": hb})[0] == 201, "the contributor is banned")
closed = call("GET", "/chains/" + chain)[1]
check(closed["complete"] and closed["links"] == 1 and len(closed["link_list"]) == 1 and "Contributor text" not in str(closed),
      "completed chains omit a banned contributor without changing completion")
check(call("GET", "/chains/" + opened)[1]["latest_link"]["body"] == "Opening",
      "open chains use the latest visible contribution")
call("POST", "/admin/unban", ADMIN, {"handle": hb})
check(call("GET", "/chains/" + chain)[1]["links"] == 2, "unbanning restores the contribution")

print("\nall good" if ok else "\nSOMETHING FAILED"); sys.exit(0 if ok else 1)
