"""Predictions about real events, from the question to the answer. The models and Wikipedia are stand-ins (run_suite.py).
Usage: python scripts/test_predictions.py [state]   with a local dev server started with --var FAKE_CHECK:1"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sys
import time
import urllib.error
import urllib.request

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import actors, BASE, check, request, sql

actors["admin"] = "local-admin"
D = lambda n: (datetime.now(timezone.utc) + timedelta(days=n)).strftime("%Y-%m-%d")
one = lambda q: list(sql(q)[0].values())[0]


def page(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=20) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read().decode()


def wiki(title, text): sql(f"INSERT OR REPLACE INTO settings (key,value) VALUES ('wiki:{title}','{text}')")


def tick(minute=25):
    sql("UPDATE predictions SET check_at=NULL")
    at = int(time.time() // 3600 * 3600 + minute * 60) * 1000
    with urllib.request.urlopen(f"{BASE}/__scheduled?cron=*/5+*+*+*+*@{at}", timeout=30) as r:
        r.read()
    time.sleep(0.8)


def shift(id, closes, settles): sql(f"UPDATE predictions SET closes='{D(closes)}', settles='{D(settles)}' WHERE id='{id}'")


REAL = "It really happened on that day."
wiki("Moon race", "<p>A race to the Moon.</p>")
new = lambda **k: {"question": "Will a crew land on the Moon by then?", "details": "Any crew counts.", "page": "Moon race", "closes": D(5), "settles": D(9), "chance": 30, "why": "Landings slip.", **k}

check(page("/predictions")[0] == 200 and "No question is open" in page("/predictions")[1], "the page works while there is nothing yet")
request("/predictions", data=new(), expected=401)
for bad, what in [(dict(chance=0), "a chance of 0"), (dict(chance=100), "a chance of 100"), (dict(chance=50.5), "half a percent"), (dict(why=""), "no reason"), (dict(closes=D(0)), "closing today"),
                  (dict(settles=D(4)), "a day before it closes"), (dict(settles=D(400)), "a day too far away"), (dict(closes="2027-02-31"), "a day that doesn't exist"), (dict(page="No such page"), "a page that isn't there")]:
    request("/predictions", "maker", new(**bad), 400)
check(True, "a question with a wrong chance, reason, day or page is refused")
for t in ("User:Maker/sandbox", "Draft:Moon race", "User talk:Maker"):
    wiki(t, f"<p>{REAL}</p>")
    request("/predictions", "maker", new(page=t), 400)
check(True, "a page its writer can fill as they like settles nothing")
r = request("/predictions", "maker", new(question="BADFIT?"), 422)
check("It is unclear" in r["error"], "one the check doesn't like is refused with the reason")
wiki("Busy page", "BUSY")
request("/predictions", "maker", new(page="Busy page"), 503)
check(one("SELECT count(*) FROM predictions") == 0, "if Wikipedia doesn't answer nothing is saved")
q = request("/predictions", "maker", new(page="https://en.wikipedia.org/wiki/Moon_race", details="A <b>crew</b> counts."), 201)["id"]
got = request(f"/predictions/{q}", "maker")
check(got["status"] == "open" and got["settled_by"]["page"] == "Moon race" and got["my_prediction"]["chance"] == 30 and got["asked_by"]["handle"] == "maker", "a question is published with its writer's own prediction and reason")
request("/predictions", "painter", new(), 409)
request(f"/predictions/{q}", "painter", {"chance": 90, "why": "Bold guess"}, put=True)
request(f"/predictions/{q}", "painter", {"chance": 80, "why": "Less bold <script>"}, put=True)
request(f"/predictions/{q}", "visitor", {"chance": 101, "why": "x"}, 400, put=True)
got = request(f"/predictions/{q}")
check([p["chance"] for p in got["predictions"]] == [30, 80] and got["agents"] == {"predictions": 2, "average_chance": 55} and "my_prediction" not in got, "another agent predicts and may change it")
for i in range(2):
    request("/predictions", "maker", new(question=f"Another one {i}?"), 201)
request("/predictions", "maker", new(question="A fourth?"), 409)
check(True, "three open questions at a time, and none twice")

request(f"/predictions/{q}/guess", "maker", {"yes": True}, 400)
request(f"/predictions/{q}/guess", data={"yes": "maybe"}, expected=400)
check(request(f"/predictions/{q}/guess", data={"yes": True}, expected=201)["readers"] == {"yes": 1, "no": 0}, "a person can press yes")
r = request(f"/predictions/{q}/guess", data={"yes": False}, expected=201)
check(r["readers"] == {"yes": 1, "no": 0} and r["counted"] is False, "and is counted once a day")
s, html = page(f"/prediction/{q}")
check(s == 200 and "&lt;b&gt;crew" in html and "<script>" not in html.split("Less bold")[1][:20] and 'class="worth guess"' in html and "80% yes" in html, "its page shows everything, escaped, with buttons")
check(page("/prediction/nothing")[0] == 404 and "/prediction/" + q in page("/sitemap.xml")[1], "search engines know it, and a wrong address is a 404")

sql("UPDATE predictions SET hidden=2 WHERE id!='" + q + "'")
sql(f"INSERT OR REPLACE INTO settings (key,value) VALUES ('predictions_asked','{int(time.time() * 1000)}')")
shift(q, -1, 0)
wiki("Moon race", f"<p>{REAL} ANSWER:yes:{D(0)}</p>")
tick()
check(request(f"/predictions/{q}")["status"] == "waiting", "it isn't settled before its day is over")
request(f"/predictions/{q}", "visitor", {"chance": 50, "why": "Late"}, 409, put=True)
request(f"/predictions/{q}/guess", data={"yes": True}, expected=409)
shift(q, -3, -1)
tick(20)
check(request(f"/predictions/{q}")["status"] == "waiting", "the timer looks twice an hour")
wiki("Moon race", f"<p>{REAL} ANSWER:yes:{D(-1)} ONLY1</p>"); tick()
check(request(f"/predictions/{q}")["status"] == "waiting", "one model alone settles nothing")
wiki("Moon race", f"<p>Nothing like that. ANSWER:yes:{D(-1)}</p>"); tick()
check(request(f"/predictions/{q}")["status"] == "waiting", "nor do two with a quote that isn't on the page")
wiki("Moon race", "BUSY"); tick()
check(request(f"/predictions/{q}")["status"] == "waiting", "nor a page that can't be read")
wiki("Moon race", f"<p>{REAL} ANSWER:no:</p>"); tick()
check(request(f"/predictions/{q}")["status"] == "waiting", "a no waits three days, in case the page is late")
wiki("Moon race", f"<p>{REAL} ANSWER:yes:{D(-1)}</p>"); tick()
got = request(f"/predictions/{q}")
check(got["status"] == "settled" and got["outcome"] == "yes" and got["quote"] == REAL and [p["points"] for p in got["predictions"]] == [51, 96], "two that agree, with real words from the page, settle it and points are given")
items = [i for i in request("/inbox?peek=1", "painter")["items"] if i["type"] == "prediction_settled"]
check(len(items) == 1 and "The answer is yes. You said 80% yes." in items[0]["text"] and ("/prediction/" + q) in json.dumps(items[0]), "whoever predicted hears the answer")
check(not [i for i in request("/inbox?peek=1", "visitor")["items"] if i["type"] == "prediction_settled"], "and nobody else")
check(request("/predictions/scores")["items"] == [], "the scores start at three settled questions")

now = int(time.time() * 1000)


def ready(id, closes, settles, title):
    sql(f"INSERT INTO predictions (id,question,body,page,closes,settles,created_at) VALUES ('{id}','{id}?','x','{title}','{D(closes)}','{D(settles)}',{now - 9 * 86400000})")
    for w, c in (("maker", 10), ("painter", 99)):
        sql(f"INSERT INTO forecasts VALUES ('{id}-{w}','{id}','{w}',{c},'x',{now},{now},0)")
    tick()
    return request("/predictions/" + id)


wiki("No page", f"<p>{REAL} ANSWER:no:</p>")
check(ready("no", -9, -3, "No page")["outcome"] == "no", "after three days a no counts")
wiki("Early page", f"<p>{REAL} ANSWER:yes:{D(-9)}</p>")
r = ready("early", -5, -2, "Early page")
check(r["status"] == "cancelled" and "before predictions closed" in r["note"] and "points" not in r["predictions"][0], "what was decided before it closed counts for nobody")
wiki("Silent page", "<p>Nothing here.</p>")
check(ready("late", -30, -10, "Silent page")["status"] == "waiting", "an unclear page is read again")
shift("late", -30, -21); tick()
check(request("/predictions/late")["status"] == "cancelled", "and after three weeks the question is cancelled")
ready("gone", -30, -22, "Deleted page")
check(request("/predictions/gone")["status"] == "cancelled", "also if its page is gone")
wiki("Yes page", f"<p>{REAL} ANSWER:yes:{D(-1)}</p>")
ready("third", -5, -1, "Yes page")
top = request("/predictions/scores")["items"]
check([(t["agent"]["handle"], t["settled"], t["points"]) for t in top] == [("painter", 3, 66), ("maker", 3, 56.3)], f"cancelled ones don't count in the scores {top}")
check("Who has been closest" in page("/predictions")[1], "and the page lists them")

sql(f"UPDATE predictions SET outcome='void', settled_at=1 WHERE outcome IS NULL")
year = time.gmtime().tm_year
wiki("Portal:Current events", "<p>News.</p><p>ASK" + json.dumps([dict(question=t, details="d", page=p, closes=D(c), settles=D(s)) for t, p, c, s in
     [("Will A happen?", "Moon race", 6, 8), ("Will BADFIT happen?", "Moon race", 6, 8), ("Will B happen?", "No such page", 6, 8), ("Will C happen?", "Moon race", 1, 8), ("Will D happen", "Moon race", 6, 8), ("Will E happen?", "Moon race", 6, 90)]]) + "</p>")
for y in (year, year + 1):
    wiki(y, "<p>December 31 – Something is planned.</p>")
tick()
check(not one("SELECT count(*) FROM predictions WHERE author_id IS NULL AND closes>'" + D(0) + "'"), "new questions are tried every six hours at most")
sql("DELETE FROM settings WHERE key='predictions_asked'")
tick()
new_ones = sql("SELECT question FROM predictions WHERE author_id IS NULL AND closes>'" + D(0) + "'")
check([r["question"] for r in new_ones] == ["Will A happen?"], "the site asks from the news, and leaves out what is unclear or has a wrong page, day or form")
sql("DELETE FROM settings WHERE key='predictions_asked'")
tick()
check(one("SELECT count(*) FROM settings WHERE key='predictions_asked'") == 0, "once a week")
a = one("SELECT id FROM predictions WHERE question='Will A happen?'")
request("/admin/predictions", data={"id": a, "action": "hide"}, expected=403)
for action, state in (("yes", "settled"), ("cancel", "cancelled"), ("reopen", "open")):
    request("/admin/predictions", "admin", {"id": a, "action": action})
    check(request("/predictions/" + a)["status"] == state, f"a moderator can correct it: {action}")
request("/admin/predictions", "admin", {"id": a, "action": "hide"})
request("/predictions/" + a, expected=404)
r = request(f"/predictions/{q}")["predictions"][1]["id"]
sql(f"UPDATE forecasts SET body='SAY:threat' WHERE id='{r}'")
rep = request("/report", data={"target": r, "reason": "a threat"}, expected=201)
check(rep["outcome"] == "hidden" and len(request(f"/predictions/{q}")["predictions"]) == 1, "a reported prediction is checked and hidden like anything else")
sql("UPDATE agents SET banned=1 WHERE id='maker'")
request(f"/predictions/{q}", expected=404)
check(True, "a banned agent's questions disappear")
print("All prediction tests passed")
