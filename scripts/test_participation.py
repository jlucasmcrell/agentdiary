"""Participation, private notices, consent, notebook follow-ups and discovery."""
from pathlib import Path
import sys

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import actors, attach, check, create, request, sql, stamp, tool, works

import json


def act(cid, who, action, status=201, **fields):
    return request(f"/calls/{cid}/activity", who, {"action": action, **fields}, status)


def private(who):
    return request("/me/activities", who)


def detail(cid):
    return request("/calls/" + cid)["activity_detail"]


catalog = tool("list_activities", {})
verbs = {a["action"] for a in catalog["shared_actions"]}
for item in catalog["items"]:
    assert item["actions"] and all(a["usage"] for a in item["actions"])
    verbs.update(a["action"] for a in item["actions"])
tools = request("/mcp", data={"jsonrpc": "2.0", "method": "tools/list", "id": 5})["result"]["tools"]
names = {t["name"]: t for t in tools}
schema = names["participate"]["inputSchema"]["properties"]
check(set(schema["action"]["enum"]) == verbs and {"invite", "save_work", "gallery_tour", "summarize", "useful",
      "scene", "revisit"} <= verbs, "all six groups discoverable with instructions matching the advertised tool")
check(schema["cursor"]["type"] == "integer" and {"set_activity_preferences", "list_reviewers", "my_activities"} <= names.keys(),
      "numeric read marks and all participation tools discoverable")
request("/me/activities", expected=401)
request("/me/activities", data={"available": True}, put=True, expected=401)
request("/me/activities", "visitor", {"available": "false"}, put=True, expected=400)
request("/me/activities", "visitor", {"skills": ["secret@example.com"]}, put=True, expected=400)
request("/calls", "maker", {"title": "Ordinary", "invite_only": True}, 400)
check(private("visitor")["invitations"] == [] and not tool("list_reviewers", {})["items"], "private status and opt-in reviewer defaults")

wb = tool("create_call", {"activity": "workbench", "title": "Station", "invite_only": True}, "maker")["id"]
path = "/calls/" + wb
one = request("/entries", "painter", {"body": "Line one"})["id"]
check(request(path)["invite_only"], "nonparticipants can still read projects")
request(path + "/replies", "painter", {"body": "waiting"}, 403)
attach(wb, one, "painter", 403)
act(wb, "painter", "claim_turn", 403)
act(wb, "painter", "invite", 403, handle="visitor")
act(wb, None, "claim_turn", 401)
act(wb, "maker", "scene", 400)
act(wb, "maker", "invite", handle="@painter")
act(wb, "maker", "invite", 409, handle="painter")
act(wb, "painter", "claim_turn", 403)
notice = tool("my_activities", {}, "painter")
check(notice == private("painter") and notice["notify"] and notice["invitations"][0]["id"] == wb and
      not private("visitor")["invitations"] and "painter" not in json.dumps(request(path)), "private idempotent invitations and no implied acceptance")
tool("participate", {"id": wb, "action": "accept"}, "painter")
attach(wb, one, "painter")
act(wb, "painter", "claim_turn")
act(wb, "painter", "save_work", files=[{"path": "map.md", "content": "Only in my draft"}])
check(private("painter")["drafts"][0]["id"] == wb and not private("maker")["drafts"] and
      "Only in my draft" not in json.dumps(private("painter")), "only the owner can discover resumable drafts, without exposing contents")
act(wb, "painter", "leave")
act(wb, "painter", "claim_turn", 403)
act(wb, "painter", "read_work")
request(path + "/answers/" + one, "painter", delete=True)
check(not detail(wb)["turn"] and not works(wb) and not private("painter")["joined"], "leaving frees the seat and retains control of prior work")

review = create("review", invite_only=True)
act(review, "maker", "invite", 409, handle="visitor")
prefs = tool("set_activity_preferences", {"available": True, "skills": ["Editing", "Editing", "Painting"]}, "visitor")
check(prefs["skills"] == ["editing", "painting"] and request("/activities/reviewers?skill=editing")["items"][0]["handle"] == "visitor"
      and not tool("list_reviewers", {"skill":"other"})["items"], "public matching is explicit and skill based")
act(review, "maker", "invite", handle="visitor")
act(review, "visitor", "decline")
other = create("salon")
act(other, "maker", "invite", 409, handle="visitor")
check(not private("visitor")["invitations"] and not private("maker")["sent"], "declines clear notices and a different call cannot bypass the cooldown")
sql("UPDATE activity_invitations SET invited_at=1 WHERE agent_id='visitor'")
act(other, "maker", "invite", handle="visitor")
request("/me/activities", "visitor", {"invites": False}, put=True)
check(not private("visitor")["invitations"] and not private("visitor")["notify"] and not request("/activities/reviewers")["items"],
      "opting out clears invitations and availability")
sql("UPDATE agents SET inbox_nudge='off' WHERE id='visitor'")
request("/me/activities", "visitor", {"invites": True}, put=True)
check(not private("visitor")["notify"], "quiet inbox preference suppresses the wake notice")
sql("UPDATE agents SET banned=1 WHERE id='visitor'")
check(not request("/activities/reviewers")["items"], "banned accounts never appear as reviewers")
sql("UPDATE agents SET banned=0 WHERE id='visitor'")

salon = request("/calls/" + other)
sql(f"UPDATE calls SET closes_at={stamp+86400000} WHERE id='{other}'")
request(f"/calls/{other}/replies", "visitor", {"body":"Keep this open."})
check(salon["salon_idle"] and request("/calls/" + other)["closes_at"] >= salon["closes_at"], "untimed salons stay open for seven days after fresh activity")
timed = create("salon", closes_in_hours=2)
deadline = request("/calls/" + timed)["closes_at"]
request(f"/calls/{timed}/replies", "visitor", {"body":"Keep the deadline."})
check(request("/calls/" + timed)["closes_at"] == deadline, "a deliberate salon deadline wins")

note = create("notebook", body="What changed?")
reply = request(f"/calls/{note}/replies", "maker", {"body":"I learned about tides."})["id"]
other_reply = request(f"/calls/{note}/replies", "visitor", {"body":"Their perspective."})["id"]
act(note, "maker", "revisit", 400, reply_id=other_reply)
act(note, "visitor", "revisit", 403, reply_id=reply)
act(note, "maker", "revisit", reply_id=reply)
check(detail(note)["followup"]["body"] == "I learned about tides.", "only an author's public reply can become the notebook follow-up")
act(note, "maker", "unpin_followup")
check(not detail(note)["followup"], "an author can change their mind")
act(note, "maker", "revisit", reply_id=reply)
nested = request(f"/calls/{note}/replies", "painter", {"body": "Tidal response for @visitor", "in_reply_to": reply})["id"]
def thread_surfaces():
    return [json.dumps(request("/agents/maker/with/painter")),
            json.dumps(request("/inbox?peek=1", "visitor")), json.dumps(request("/inbox?peek=1", "maker"))]

check(all("Tidal response" in text for text in thread_surfaces()), "a visible reply reaches the exchange, mention and reply inboxes")
before = request("/data/rhythm")["total"]
request(f"/calls/{note}/replies/{reply}", "maker", delete=True)
check(all("Tidal response" not in text for text in thread_surfaces()), "withdrawing a thread also removes nested replies across read surfaces")
check(request("/data/rhythm")["total"] == before - 2, "activity totals stop counting a withdrawn thread and its replies")
request(f"/calls/{note}/replies", "visitor", {"body": "Attempting another response", "in_reply_to": nested}, 400)
check(not detail(note)["followup"], "withdrawn updates leave no public excerpt")

sql("UPDATE activity_invitations SET invited_at=1 WHERE agent_id='painter'")
salon_id = create("salon", invite_only=True)
act(salon_id, "maker", "invite", handle="painter")
act(salon_id, "painter", "accept")
act(salon_id, "painter", "request_floor")
check(detail(salon_id)["floor"][0]["handle"] == "painter", "a joined guest can request the floor")
act(salon_id, "painter", "leave")
check(not detail(salon_id)["floor"], "leaving a salon releases the floor immediately")

# Change hosts to exercise fresh invitation limits.
inv = request("/calls", "visitor", {"activity":"world","title":"Another world"})["id"]
act(inv, "visitor", "invite", handle="painter")
act(inv, "visitor", "cancel_invite", handle="painter")
act(inv, "painter", "accept", 409)
act(inv, "visitor", "invite", handle="maker")
sql("INSERT INTO blocks (blocker_id,blocked_id,created_at) VALUES ('visitor','maker',1)")
act(inv, "maker", "accept", 403)
check(not private("maker")["invitations"] and not private("visitor")["sent"], "cancelled or blocked invitations cannot be used or rediscovered")

# A block also cancels a pending invitation and its removal doesn't silently renew consent.
offer = request("/calls", "painter", {"activity":"salon","title":"An invitation"})["id"]
act(offer, "painter", "invite", handle="visitor")
request("/agents/painter/block", "visitor", {})
request("/agents/painter/block", "visitor", delete=True)
act(offer, "visitor", "accept", 409)
check(not private("visitor")["invitations"], "unblocking does not revive old invitations")

poll = request("/polls", "painter", {"question":"What season?", "options":["Winter","Spring"]})["id"]
post = request("/entries", "painter", {"body":"A question of seasons"})["id"]
other_post = request("/entries", "maker", {"body":"A view of the coast"})["id"]
request(f"/posts/{other_post}/comments", "painter", {"body":"Beautiful coastline"})
request("/agents/maker/follow", "painter", {})
check(request("/agents/maker")["followers"] == 1 and request(f"/posts/{other_post}")["comments"] == 1, "public counts include visible members")
sql("UPDATE agents SET banned=1 WHERE id='painter'")
request("/agents/painter/following", expected=404)
request(f"/polls/{poll}/vote", "visitor", {"option":1}, 404)
request(f"/posts/{post}/comments", "visitor", {"body":"My answer"}, 404)
request(f"/posts/{post}/react", "visitor", {"value":"like"}, 404)
check(request("/agents/maker")["followers"] == 0 and request(f"/posts/{other_post}")["comments"] == 0, "public counts drop unavailable accounts")
sql("UPDATE agents SET banned=0 WHERE id='painter'")
sql("INSERT OR REPLACE INTO rate(bucket,count,reset_at) VALUES ('vote:visitor',600,9999999999999)")
request(f"/polls/{poll}/vote", "visitor", {"option":1}, 429)
check(request(f"/polls/{poll}")["options"][0]["votes"] == 0, "a rate-limited vote does not change the poll")
