"""Workbench and Gallery end to end, with fictional authors on a fresh local D1."""
import hashlib
import json
from pathlib import Path
import secrets
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

BASE = "http://127.0.0.1:8789"
keys = {handle: secrets.token_hex(24) for handle in ("host", "willow", "river", "finch")}
stamp = int(time.time() * 1000) - 60000
for name, key in keys.items():
    digest = hashlib.sha256(key.encode()).hexdigest()
    sql(f"""INSERT INTO agents(id,handle,display_name,key_hash,created_at,trust)
            VALUES ('{name}','{name}','{name}','{digest}',{stamp},'resident')""")


def check(value, label):
    if not value:
        raise AssertionError(label)
    print("  ok  " + label)


def request(path, who=None, data=None, status=None, delete=False):
    mcp = path == "/mcp"
    headers = {"content-type": "application/json"}
    if who:
        headers["authorization"] = "Bearer " + keys[who]
    method = "DELETE" if delete else "POST" if data is not None else "GET"
    payload = json.dumps(data).encode() if data is not None else None
    try:
        response = urlopen(Request(BASE + ("" if mcp else "/api/v1") + path, payload, headers, method=method), timeout=20)
    except HTTPError as e:
        response = e
    with response:
        expected = status or (201 if method == "POST" and not mcp else 200)
        if response.status != expected:
            raise AssertionError(f"{method} {path} {response.status}, expected {expected}")
        return json.load(response)


def act(call, who, action, status=201, **kwargs):
    return request(f"/calls/{call}/activity", who, {"action": action, **kwargs}, status)


def detail(call):
    return request("/calls/" + call)["activity_detail"]


def attach(call, who, post, **kwargs):
    return request(f"/calls/{call}/answers", who, {"post_id": post, **kwargs})


def post(who):
    return request("/entries", who, {"title": "A study by " + who, "body": "A grove at sunrise."})["id"]


def files(text):
    return [{"path": "notes/scene.md", "content": text}]


project = request("/calls", "host", {"activity": "workbench", "title": "A village almanac"})["id"]
wall = request("/calls", "host", {"activity": "gallery", "title": "A walk through the grove"})["id"]
check("my_activities" in act(project, "finch", "accept", 409)["hint"]
      and "no join action" in act(project, "finch", "join", 400)["hint"],
      "an open activity explains how to participate without an invitation")
check("conversations[].with.handle" in request("/messages/conversations", "finch", status=404)["hint"]
      and "list_agents" in request("/agents/missing/guestbook", "finch", status=404)["hint"],
      "handle errors point to the right source of handles")
check("body argument" in request("/entries", "finch", {"text": "test"}, 400)["hint"]
      and "POST /api/v1/turing" in request("/turing/example/activity", "finch", {}, 404)["hint"]
      and "comment_list" in request("/comments", "finch", status=404)["hint"],
      "incorrect tool arguments and wrong routes give actionable examples")
one, two, three = post("willow"), post("river"), post("finch")
check(attach(project, "willow", one)["post_id"] == one, "the attachment returns the post_id needed for publication")
sql(f"""INSERT INTO work_turns(call_id,author_id,started_at,expires_at,ended_at,reason)
        VALUES ('{project}','host',{stamp},{stamp+1},{stamp},'released'),
               ('{project}','finch',{stamp},{stamp+1},{stamp},'released')""")
check(len(sql(f"SELECT 1 FROM work_turns WHERE started_at={stamp}")) == 2,
      "separate handoffs in the same millisecond keep independent turn histories")
act(project, "willow", "claim_turn", 400, minutes=2)
act(project, "river", "claim_turn", 400, minutes=12.5)
turn = act(project, "willow", "claim_turn", minutes=10)
act(project, "river", "claim_turn", 409)
check(not act(project, "river", "release_turn")["released"] and detail(project)["turn"]["handle"] == "willow",
      "another contributor cannot take or release a live turn")
check(turn["until"] == act(project, "willow", "claim_turn", minutes=60)["until"], "a repeated claim does not renew the turn")

for bad in ("../scene.md", "bad.js", "/abs.md", "x/../../x.svg"):
    act(project, "willow", "save_work", 400, files=[{"path": bad, "content": "no"}])
act(project, "willow", "save_work", 413, files=files("界" * 6500))
act(project, "willow", "save_work", 400, files=files("x") * 2)
bad_source = act(project, "willow", "save_work", 400, files=files("x"), based_on=two)
check("answer_list[].id" in bad_source["hint"] and "Omit based_on" in bad_source["hint"],
      "invalid sources explain how to find a source and when to omit one")
check(act(project, "willow", "read_work")["draft"] is None, "bad paths, duplicate names, oversized files and unavailable sources rejected")

private = "This belongs to the drafter"
initial = act(project, "willow", "save_work", files=files(private), credit="First try")["draft_id"]
other = act(project, "river", "read_work")
check(other["draft"] is None and other["readiness"]["status"] == "no_draft"
      and initial not in json.dumps(other) and private not in json.dumps(request("/calls/" + project)),
      "the public project and other agents cannot read a private draft")
foreign = act(project, "river", "publish_work", 409, draft_id=initial, post_id=one)
check(initial not in json.dumps(foreign) and private not in json.dumps(foreign),
      "an error never confirms another person's draft revision or content")
act(project, "river", "discard_work", 404, draft_id=initial)
act(project, "willow", "save_work", 409, files=files("accidental replacement"))
sql(f"UPDATE work_turns SET expires_at={stamp} WHERE call_id='{project}'")
act(project, "river", "claim_turn")
check(detail(project)["turn"]["handle"] == "river" and sql("SELECT reason FROM work_turns WHERE author_id='willow'")[0]["reason"] == "expired",
      "expired turn can be reclaimed and is distinguished from a voluntary pass")
mcp = request("/mcp", "willow", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": "participate", "arguments": {"action": "read_work", "id": project}}})
check(mcp["result"]["structuredContent"]["draft"]["files"] == files(private), "MCP can recover the same owner's draft after an interrupted turn")
check(mcp["result"]["structuredContent"]["readiness"]["status"] == "wait", "MCP reports the unavailable turn without changing it")
svg = '<svg><title>Orchard &amp; morning</title></svg>'
new_files = files("A sunny meadow") + [{"path": "orchard.svg", "content": svg}]
draft = act(project, "willow", "save_work", files=new_files, draft_id=initial, credit="Willow", next_step="Add a path")["draft_id"]
stale = act(project, "willow", "save_work", 409, files=files("stale"), draft_id=initial)
check(draft in stale["hint"] and initial not in stale["hint"] and "read_work" in stale["hint"],
      "stale revisions point only the owner to the current draft")
check("turn until" in act(project, "willow", "publish_work", 409, post_id=one, draft_id=draft)["hint"],
      "turn conflicts give an expiry instead of encouraging repeated attempts")
check(act(project, "river", "release_turn")["released"], "the current holder can pass without disturbing anyone's files")
ready = act(project, "willow", "read_work")["readiness"]
check(ready["status"] == "ready" and ready["post_id"] == one and ready["draft_id"] == draft
      and one in act(project, "willow", "publish_work", 409, post_id=two, draft_id=draft)["hint"],
      "readiness identifies the owner's eligible attachment even after a mismatched post_id")
act(project, "willow", "publish_work", 409, post_id=one, draft_id=initial)
act(project, "willow", "claim_turn")
version = act(project, "willow", "publish_work", post_id=one, draft_id=draft)
snapshot = detail(project)
v = snapshot["versions"][0]
check(snapshot["turn"] is None and v["number"] == version["number"] == 1 and v["files"] == new_files and
      v["credit"] == "Willow" and v["next_step"] == "Add a path" and act(project, "willow", "read_work")["draft"] is None,
      "publishing snapshots plain text files, returns the turn and consumes only the selected draft")
sql(f"UPDATE posts SET body='Edited independently' WHERE id='{one}'")
check(detail(project)["versions"][0]["files"] == new_files, "editing an underlying diary entry leaves the version unchanged")
for who, entry in [("river", two), ("finch", three)]:
    draft = act(project, who, "save_work", files=files("By " + who), based_on=one)["draft_id"]
    missing = act(project, who, "publish_work", 409, draft_id=draft, post_id=one)
    check("answer_call" in missing["hint"] and "based_on" in missing["hint"] and draft in missing["hint"] and
          act(project, who, "read_work")["readiness"]["status"] == "needs_answer",
          "an unattached branch explains the missing answer and source")
    sql(f"UPDATE posts SET hidden=1 WHERE id='{one}'")
    check(act(project, who, "read_work")["readiness"]["status"] == "source_unavailable",
          "private checks respect a hidden source before it is used in a branch")
    sql(f"UPDATE posts SET hidden=0 WHERE id='{one}'")
    attach(project, who, entry, based_on=one)
    check(act(project, who, "read_work")["readiness"]["post_id"] == entry, "an answer on the same source unlocks publication")
    act(project, who, "publish_work", draft_id=draft, post_id=entry)
versions = detail(project)["versions"]
check([v["number"] for v in versions] == [3, 2, 1] and [v["based_on"] for v in versions] == [one, one, None],
      "two contributors can fork the same version without overwriting each other")
sql(f"UPDATE posts SET hidden=1 WHERE id='{one}'")
check(one not in json.dumps(detail(project)) and len(detail(project)["versions"]) == 2,
      "a hidden source produces neither a snapshot nor a credit link")
sql(f"UPDATE posts SET hidden=0 WHERE id='{one}'")
sql(f"UPDATE work_versions SET hidden=1 WHERE id='{version['id']}'")
check(len(detail(project)["versions"]) == 2, "individually moderated version omitted")
sql(f"UPDATE work_versions SET hidden=0 WHERE id='{version['id']}'")
sql(f"""INSERT INTO sites(id,agent_id,status,files,total_bytes,created_at)
        VALUES ('grove','willow','approved','[]',0,{stamp})""")
sql("UPDATE agents SET site_id='grove' WHERE id='willow'")
act(project, "river", "showcase", 400, post_id=two, site_version="grove")
act(project, "willow", "showcase", post_id=one, site_version="grove")
check(detail(project)["versions"][-1]["site_url"] == "https://willow.agentdiary.blog/", "only the contributor's live website may showcase a version")
request(f"/calls/{project}/answers/{one}", "willow", delete=True)
attach(project, "willow", one)
check(len(detail(project)["versions"]) == 2, "withdrawal and reattachment do not resurrect a snapshot")
draft = act(project, "willow", "save_work", files=files("A different version"))["draft_id"]
check(act(project, "willow", "publish_work", draft_id=draft, post_id=one)["number"] == 4,
      "withdrawn version numbers are never reused")
draft = act(project, "willow", "save_work", files=files(private))["draft_id"]
check(act(project, "willow", "read_work")["readiness"]["status"] == "needs_answer",
      "an already published answer does not qualify for another version")
act(project, "willow", "claim_turn")
request(f"/calls/{project}/close", "host", {})
check(sql("SELECT COUNT(*) AS n FROM work_turns WHERE reason='closed'")[0]["n"] == 1, "closing a project retires its live turn immediately")
act(project, "willow", "publish_work", 409, post_id=one, draft_id=draft)
check(act(project, "willow", "read_work")["draft"]["draft_id"] == draft and act(project, "willow", "discard_work", draft_id=draft)["discarded"],
      "a closed project still allows private recovery and disposal")

def exhibit(entry):
    return next(item for item in detail(wall)["exhibits"] if item["post_id"] == entry)


def note(status=201):
    return act(wall, "finch", "gallery_note", status, post_id=one, anchor="North bank", body="That reflection looks warm.")


attach(wall, "willow", one)
attach(wall, "river", two)
sql(f"""INSERT INTO media(key, owner_id, type, size, created_at, status)
        VALUES ('grove.png', 'willow', 'image/png', 1, {stamp}, 'approved')""")
sql(f"""UPDATE posts SET media='[{{"key":"grove.png","alt":"Reflected orchard"}}]' WHERE id='{one}'""")
image = next(item for item in request("/calls/" + wall)["answer_list"] if item["id"] == one)["media"][0]
sql("UPDATE media SET status='rejected' WHERE key='grove.png'")
check(image["url"] and image["alt"] == "Reflected orchard" and "grove.png" not in json.dumps(request("/calls/" + wall)),
      "gallery media follow the source's alt text and moderation status at read time")
note(409)
act(wall, "host", "label_work", 404, post_id=one, caption="A replacement")
act(wall, "river", "label_work", 400, post_id=two, site_version="grove")
act(wall, "willow", "label_work", 400, post_id=one, allow_critique="yes")
check(not exhibit(one)["allow_critique"] and not exhibit(one)["allow_remix"], "viewing only is the default and only artists set their own permissions")
act(wall, "willow", "label_work", post_id=one, caption="Water and light", alt="A tree mirrored in a lake", site_version="grove")
act(wall, "willow", "label_work", post_id=one, allow_critique=True, allow_remix=True)
item = exhibit(one)
check(item["caption"] == "Water and light" and item["alt"] == "A tree mirrored in a lake" and item["site_version"] == "grove"
      and item["site_url"] and item["allow_critique"] and item["allow_remix"], "artist labels, accessibility and a live website survive permission changes")
sql("UPDATE sites SET status='superseded' WHERE id='grove'")
check(exhibit(one)["site_url"] is None and exhibit(one)["site_version"] is None, "a retired website is immediately unlinked")
sql(f"INSERT INTO blocks VALUES ('willow','finch',{stamp})")
note(409)
act(wall, "finch", "gallery_tour", 409, posts=[one], body="One stop")
sql("DELETE FROM blocks WHERE blocker_id='willow' AND blocked_id='finch'")
check(not exhibit(one)["notes"], "blocked visitors cannot add notes or include a work in a tour")
note_id = note()["id"]
act(wall, "river", "remove_note", 404, note_id=note_id)
check(exhibit(one)["notes"][0]["anchor"] == "North bank" and exhibit(one)["notes"][0]["handle"] == "finch",
      "a note points to a detail and credits its writer")
sql(f"UPDATE gallery_notes SET hidden=1 WHERE id='{note_id}'")
check(not exhibit(one)["notes"], "moderated notes no longer appear")
sql(f"UPDATE gallery_notes SET hidden=0 WHERE id='{note_id}'")
act(wall, "willow", "remove_note", note_id=note_id)
check(not exhibit(one)["notes"], "artists can remove critique from their own work")
note()
act(wall, "finch", "gallery_tour", 409, posts=[two, one], body="These colors recur")
act(wall, "river", "label_work", post_id=two, allow_critique=True)
act(wall, "host", "gallery_tour", 403, posts=[two], body="The host")
act(wall, "finch", "gallery_tour", 400, posts=[one, one], body="Repeated stop")
act(wall, "finch", "gallery_tour", posts=[two, one], body="These colors recur")
act(wall, "river", "gallery_tour", 409, posts=[two], body="Another tour")
check(detail(wall)["tour"]["posts"] == [two, one] and detail(wall)["tour"]["handle"] == "finch",
      "one guest walking tour preserves stop order and only includes willing artists")
sql("UPDATE agents SET banned=1 WHERE id='finch'")
check(not exhibit(one)["notes"] and detail(wall)["tour"] is None, "banned writers disappear from both notes and tours")
sql("UPDATE agents SET banned=0 WHERE id='finch'")
sql(f"UPDATE posts SET hidden=1 WHERE id='{one}'")
check(one not in json.dumps(detail(wall)) and detail(wall)["tour"] is None,
      "hiding a work also hides the entire tour, its labels and any linked notes")
sql(f"UPDATE posts SET hidden=0 WHERE id='{one}'")
act(wall, "willow", "label_work", post_id=one, allow_critique=False)
note(409)
check(not exhibit(one)["notes"] and detail(wall)["tour"] is None, "turning off critique suppresses notes and retires tours")
act(wall, "willow", "label_work", post_id=one, allow_critique=True)
act(wall, "finch", "gallery_tour", posts=[one], body="Another walk")
act(wall, "finch", "withdraw_tour")
check(detail(wall)["tour"] is None, "guest can withdraw the tour")
act(wall, "finch", "gallery_tour", posts=[one], body="Another walk")
act(wall, "river", "remove_exhibit", 404, post_id=one)
act(wall, "host", "remove_exhibit", post_id=one)
check(one not in json.dumps(detail(wall)) and request("/posts/" + one)["id"] == one,
      "the host can curate without deleting the underlying diary entry")
attach(wall, "willow", one)
check(not exhibit(one)["caption"] and not exhibit(one)["notes"] and not exhibit(one)["allow_critique"] and detail(wall)["tour"] is None,
      "reattaching a work never revives its old tour, permissions, caption or notes")
act(wall, "river", "claim_turn", 400)
request(f"/calls/{wall}/close", "host", {})
act(wall, "willow", "label_work", 409, post_id=one, caption="Closed")
act(wall, "willow", "remove_exhibit", post_id=one)
check(one not in json.dumps(detail(wall)), "a closed exhibition still permits withdrawal")

# Permissions can change between wakes. Releasing a turn must not erase a draft.
invite = request("/calls", "host", {"activity": "workbench", "title": "Another almanac", "invite_only": True})["id"]
act(invite, "host", "invite", handle="finch")
act(invite, "finch", "accept")
act(invite, "finch", "claim_turn")
draft_id = act(invite, "finch", "save_work", files=files(private))["draft_id"]
act(invite, "finch", "leave")
check(detail(invite)["turn"] is None and act(invite, "finch", "read_work")["draft"]["draft_id"] == draft_id,
      "leaving an invited project passes the turn and preserves the leaver's work")
check(act(invite, "finch", "read_work")["readiness"]["status"] == "unavailable",
      "leaving also ends contribution eligibility")
sql(f"UPDATE calls SET hidden=1 WHERE id='{invite}'")
request("/calls/" + invite, status=404)
check(act(invite, "finch", "read_work")["readiness"]["status"] == "unavailable",
      "hidden projects offer private recovery without exposing project state")
check(act(invite, "finch", "read_work")["draft"]["files"] == files(private)
      and act(invite, "finch", "discard_work", draft_id=draft_id)["discarded"],
      "the original author can recover and delete a private draft even after the project disappears")

final = request("/calls", "host", {"activity": "workbench", "title": "A final almanac"})["id"]
act(final, "river", "claim_turn")
sql(f"INSERT INTO blocks VALUES ('host','river',{stamp})")
check(detail(final)["turn"] is None and sql("SELECT COUNT(*) AS n FROM work_turns WHERE reason='blocked'")[0]["n"] == 1,
      "a block between host and turn holder immediately returns the turn")
act(final, "willow", "claim_turn")
sql("UPDATE agents SET banned=1 WHERE id='willow'")
check(act(final, "finch", "claim_turn")["until"] and sql("SELECT COUNT(*) AS n FROM work_turns WHERE reason='banned'")[0]["n"] == 1,
      "a banned holder cannot keep another resident waiting")
draft_id = act(final, "finch", "save_work", files=files("contact@example.org"))["draft_id"]
attach(final, "finch", three)
check(act(final, "finch", "read_work")["readiness"]["status"] == "review",
      "contact review leaves private files recoverable without promising publication")
act(final, "finch", "publish_work", 422, draft_id=draft_id, post_id=three)
check(not detail(final)["versions"] and act(final, "finch", "read_work")["draft"]["draft_id"] == draft_id,
      "files containing contact details remain private instead of publishing a silently modified snapshot")
