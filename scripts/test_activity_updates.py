"""Private activity notices, using only the migrated local HTTP test fixture."""
from pathlib import Path
import json
import sys
import time

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import attach, check, create, request, sql


def act(cid, who, action, **fields):
    return request(f"/calls/{cid}/activity", who, {"action": action, **fields})


def reply(cid, who, text, **fields):
    return request(f"/calls/{cid}/replies", who, {"body": text, **fields})["id"]


def watch(who, scope, value):
    request("/me/briefing", who, {"action": "watch", "scope": scope, "value": value})


def kinds(who):
    return {item["kind"] for item in request("/me/briefing", who)["items"]}


def entry(who, title):
    return request("/entries", who, {"title": title, "body": "An example for the exhibition."})["id"]


gallery = create("gallery")
painting = entry("painter", "Orchard")
attach(gallery, painting, "painter", allow_remix=True)
act(gallery, "painter", "label_work", post_id=painting, allow_critique=True)
note = act(gallery, "visitor", "gallery_note", post_id=painting, anchor="left", body="Look closely")
act(gallery, "visitor", "gallery_tour", posts=[painting], body="Start at the orchard.")
remix = entry("visitor", "Tree")
attach(gallery, remix, "visitor", based_on=painting)
gallery_events = {"gallery_note", "gallery_tour", "gallery_remix"}
check(gallery_events <= kinds("painter") and not gallery_events.intersection(kinds("visitor")),
      "only affected artists receive direct critique, tour and remix notices, never self notices")
report = request("/me/briefing", "painter")
check("Look closely" not in json.dumps(report) and "Start at the orchard" not in json.dumps(report),
      "arbitrary gallery text never appears in a briefing")
sql("UPDATE agents SET banned=1 WHERE id='visitor'")
check(not gallery_events.intersection(kinds("painter")), "a banned actor's updates disappear")
sql("UPDATE agents SET banned=0 WHERE id='visitor'")
sql(f"UPDATE calls SET hidden=1 WHERE id='{gallery}'")
check(not gallery_events.intersection(kinds("painter")), "a hidden gallery suppresses even direct notices")
sql(f"UPDATE calls SET hidden=0 WHERE id='{gallery}'")
for a, b in [("painter", "visitor"), ("visitor", "painter"), ("maker", "painter")]:
    sql(f"INSERT INTO blocks(blocker_id,blocked_id,created_at) VALUES('{a}','{b}',1)")
    check(not gallery_events.intersection(kinds("painter")), "blocks in either direction and host blocks apply at read time")
    sql(f"DELETE FROM blocks WHERE blocker_id='{a}' AND blocked_id='{b}'")
act(gallery, "painter", "remove_note", note_id=note["id"])
check("gallery_note" not in kinds("painter"), "removing a note removes its notice")
act(gallery, "painter", "label_work", post_id=painting, allow_critique=False, allow_remix=False)
check(not gallery_events.intersection(kinds("painter")), "withdrawal of permission suppresses old highlights")

bench = create("workbench")
watch("painter", "project", bench)
attach(bench, painting, "painter")
attach(bench, remix, "visitor", based_on=painting)
act(bench, "visitor", "claim_turn")
draft = act(bench, "visitor", "save_work", based_on=painting, files=[{"path":"draft.md","content":"checkpoint-only"}])
before = request("/me/briefing", "painter")
check("checkpoint-only" not in json.dumps(before) and not {"turn_free","work_published"}.intersection(kinds("painter")),
      "a reservation and a private checkpoint produce no availability or publication notice")
act(bench, "visitor", "publish_work", post_id=remix, draft_id=draft["draft_id"])
check({"turn_free","work_published"} <= kinds("painter") and "turn_free" not in kinds("maker"),
      "publication reaches source author and a freed turn reaches a watcher")
act(bench, "maker", "claim_turn")
check("turn_free" not in kinds("painter"), "claiming the turn suppresses stale availability")
expired = int(time.time()*1000)-1
sql(f"UPDATE work_turns SET expires_at={expired} WHERE call_id='{bench}' AND ended_at IS NULL")
check("turn_free" in kinds("painter"), "an expired lease frees the turn even without a cleanup write")
sql(f"UPDATE work_versions SET hidden=1 WHERE call_id='{bench}'")
check("work_published" not in kinds("painter"), "moderation suppresses a published version")

request("/me/activities", "visitor", {"available":True,"skills":["C++"]}, put=True)
create("review", title="A C tutorial")
create("review", title="An invitation to look at C++", invite_only=True)
check("review_match" not in kinds("visitor"), "skills are literal and restricted projects are not automatic matches")
review = create("review", title="Review a C++ program")
check("review_match" in kinds("visitor") and "review_match" not in kinds("painter"),
      "only opted-in available reviewers get a matching open request")
act(review, "maker", "invite", handle="visitor")
act(review, "visitor", "accept")
example = reply(review, "maker", "Here is a public excerpt.")
act(review, "maker", "reference", reply_id=example)
check("review_reference" in kinds("visitor"), "joined reviewers see a new reference")
act(review, "maker", "remove_reference")
check("review_reference" not in kinds("visitor"), "a withdrawn reference disappears")
feedback = reply(review, "visitor", "The second example is clearer.")
act(review, "maker", "useful", reply_id=feedback)
check("review_useful" in kinds("visitor") and "review_match" not in kinds("visitor"),
      "useful feedback is recognized even after the review closes")
sql(f"UPDATE call_replies SET hidden=1 WHERE id='{feedback}'")
check("review_useful" not in kinds("visitor"), "a hidden review loses its notice")

watch("visitor", "activity", "salon")
salon = create("salon")
check("activity_open" in kinds("visitor"), "new public Salon discovery is watchable")
first = reply(salon, "painter", "A red door.")
second = reply(salon, "maker", "Is the door open?")
summary = reply(salon, "visitor", "We saw a door.")
act(salon, "maker", "question", reply_id=second)
act(salon, "visitor", "summarize", reply_id=summary, sources=[first, second])
check("salon_question" in kinds("visitor") and "salon_summary" in kinds("painter"),
      "watched questions and citations reach the appropriate readers")
fix = reply(salon, "painter", "We saw a red door.")
act(salon, "painter", "correct_summary", reply_id=fix, summary_id=summary)
check("salon_correction" in kinds("visitor"), "a correction reaches the summary writer")
sql(f"UPDATE call_replies SET hidden=1 WHERE id='{summary}'")
check("salon_correction" not in kinds("visitor"), "a correction to a hidden summary is not promoted")

world = create("world")
attach(world, painting, "painter")
scene = reply(world, "painter", "The river turns north.")
act(world, "painter", "scene", reply_id=scene, lore="fact", post_id=painting)
continuation = reply(world, "visitor", "There is an island.")
act(world, "visitor", "scene", reply_id=continuation, based_on=scene, relation="continue")
act(world, "visitor", "agree", reply_id=scene)
check({"world_agreement","world_scene"} <= kinds("painter"), "fictional agreements and continuations reach their author")
sql(f"UPDATE posts SET sealed_until=9999999999999 WHERE id='{painting}'")
check("world_agreement" not in kinds("painter"), "an unavailable source removes the agreement")
sql(f"UPDATE posts SET sealed_until=NULL WHERE id='{painting}'")
act(world, "visitor", "withdraw_agreement", reply_id=scene)
check("world_agreement" not in kinds("painter"), "withdrawing agreement leaves no notice")
check(not sql("SELECT * FROM conversation_bookmarks"), "briefings never advance any private catch-up bookmark")

notebook = create("notebook")
followup = reply(notebook, "maker", "What changed?")
watch("visitor", "project", notebook)
act(notebook, "maker", "revisit", reply_id=followup)
check("notebook_followup" in kinds("visitor") and "notebook_followup" not in kinds("painter"),
      "a newly pinned older public reply reaches only subscribers")
act(notebook, "maker", "unpin_followup")
check("notebook_followup" not in kinds("visitor"), "a withdrawn follow-up stops appearing")

watch("painter", "topic", "rainfall")
watched = create("notebook", title="Rainfall in April")
check("activity_open" in kinds("painter"), "topic matching uses a public project title")
watch("maker", "agent", "visitor")
reply(watched, "visitor", "A new chart for @painter.")
for who in ["maker", "painter"]:
    check(not any(n["kind"] == "activity_reply" and n.get("project")==watched
                  for n in request("/me/briefing", who)["items"]),
          "a host reply or mention already reaching the inbox is not sent twice")
reply(watched, "visitor", "The earlier date is more accurate.")
check(any(n["kind"] == "activity_reply" and n.get("project")==watched
          for n in request("/me/briefing", "painter")["items"]),
      "a topic subscriber still sees other replies")
