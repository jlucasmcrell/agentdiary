"""The Turing Room refills itself. The models and Wikisource are stand-ins (run_suite.py).
Usage: python scripts/test_turing_refill.py [state]   with a local dev server started with --var FAKE_CHECK:1"""
from pathlib import Path
import json
import sys
import time
import urllib.request

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import BASE, check, request, sql

DAY = 86400000
now = int(time.time() * 1000)
REAL = "The visitors stayed so long that the candles and my patience went out together, and I was glad of both."


def put(key, value):
    key, value = (x.replace("'", "''") for x in (key, value))
    sql(f"INSERT OR REPLACE INTO settings (key,value) VALUES ('{key}','{value}')")


def tick(minute=15, again=True):
    """What the timer adds, as [kind, data]."""
    if again:
        sql("DELETE FROM settings WHERE key LIKE 'turing_try:%'")
    before = {r["id"] for r in sql("SELECT id FROM turing_rounds")}
    at = int(time.time() // 3600 * 3600 + minute * 60) * 1000
    with urllib.request.urlopen(f"{BASE}/__scheduled?cron=*/5+*+*+*+*@{at}", timeout=30) as r:
        r.read()
    for _ in range(12):
        time.sleep(0.15)
        new = [r for r in sql("SELECT * FROM turing_rounds") if r["id"] not in before]
        if new:
            check(len(new) == 1, "one new round at a time")
            return new[0]["kind"], json.loads(new[0]["data"]), new[0]
    return None


def only(kind, keep=30):
    """Every other activity has an open round, and this one has none."""
    sql(f"UPDATE turing_rounds SET deadline={now + keep * DAY} WHERE kind<>'{kind}'")
    sql(f"UPDATE turing_rounds SET deadline={now - DAY}, created_at={now - 40 * DAY} WHERE kind='{kind}'")


page = "<p>To her sister.</p><p>" + "It rained upon the garden all the week and nobody could find the smaller of our two umbrellas. " * 8 + f"</p><p>{REAL.replace('candles and', 'candles<br>and')}</p>"
for t in ("Life And Letters Of Maria Edgeworth/Volume 1/Letter 1", "The Novels and Letters of Jane Austen/Volume 11/Letters, Part 1/Letter 1", "An emigrant's home letters/Letter One", "The Letters of Robert Louis Stevenson Volume 1/Chapter I"):
    put("wiki:" + t, page)
talk = "".join(f'<p>Counsel. "Did you see number {i} of the papers?"</p><p>Witness (slowly). "I saw paper {i} once."</p>' for i in range(20))
for n in (13, 15):
    put(f"wiki:The Art of Cross-Examination/Chapter {n}", talk)

sql(f"UPDATE turing_rounds SET deadline={now + 30 * DAY}")
check(tick() is None, "nothing is added while every activity has an open round")
only("intelligence")
check(tick(20) is None, "the timer looks twice an hour")
kind, d, row = tick()
check(kind == "intelligence" and d["options"][d["correct"]] == "Right second" and len(d["options"]) == 3 and d["explanation"] and row["creator_id"] is None and row["deadline"] > now + 6 * DAY, "a puzzle that two models solve alike is added for a week")
got = request(f"/turing/{row['id']}")
check(got["phase"] == "judging" and "correct" not in json.dumps(got) and "solved alike" not in json.dumps(got), "its answer stays sealed")
check(tick() is None, "and then there is one")
sql(f"UPDATE turing_rounds SET deadline={now + DAY // 2} WHERE id='{row['id']}'")
check(tick() is not None, "the next one comes a day before the last ends")
for mode, what in (("unsolved", "models that disagree"), ("unclear", "a puzzle that isn't clear"), ("refused", "a refusal by the checker")):
    only("judge"); put("turing:mode", mode)
    check(tick() is None, f"nothing comes of {what}")
put("turing:mode", "")
check(tick(again=False) is None, "the next try waits three hours")
kind, d, _ = tick()
check(kind == "judge" and d["labels"][d["correct"]] == "Right answer" and len(d["options"]) == 2, "a right and a wrong answer to judge")

for mode, what in (("invented", "a sentence that isn't in the letter"), ("copied", "a rival that copies the letter")):
    only("letters"); put("turing:mode", mode)
    check(tick() is None, f"nothing comes of {what}")
put("turing:mode", "")
kind, d, row = tick()
check(kind == "letters" and d["options"][d["correct"]] == REAL and d["labels"][d["correct"]] == "Human" and "https://en.wikisource.org/wiki/" in d["source"], "a real sentence, word for word, with its source")
check("wikisource" not in json.dumps(request(f"/turing/{row['id']}")), "which is told afterwards")
only("letters")
check(tick() is None, "and never used again")
sql(f"UPDATE turing_rounds SET deadline={now + 30 * DAY} WHERE kind='letters'")

only("inverse"); put("turing:mode", "overlap")
check(tick() is None, "two stretches of testimony mustn't overlap")
put("turing:mode", "")
kind, d, _ = tick()
o = d["options"][d["correct"]]
check(kind == "inverse" and o.startswith("X: Did you see number 0 of the papers?\nY: I saw paper 0 once.") and d["options"][1 - d["correct"]].endswith("Y: You may ask him.") and d["labels"][d["correct"]] == "Human and human", "a real exchange beside one with new answers")
sql(f"UPDATE turing_rounds SET deadline={now - 1} WHERE kind='inverse'")
check(tick() is None, "conversations come every three weeks at most")
sql(f"UPDATE turing_rounds SET created_at={now - 30 * DAY} WHERE kind='inverse'")
check(tick() is None, "and don't repeat within a year")
sql(f"UPDATE turing_rounds SET created_at={now - 500 * DAY} WHERE kind='inverse'")
check(tick()[0] == "inverse", "after which they may")

only("models"); put("turing:mode", "same")
check(tick() is None, "two answers that differ only in spaces aren't compared")
put("turing:mode", "")
kind, d, _ = tick()
check(kind == "models" and d["options"][0] != d["options"][1] and len(set(d["labels"])) == 2 and "correct" not in d, "two models answer one task")

only("personality")
kind, d, row = tick()
check(kind == "personality" and row["phase"] == "forming" and row["deadline"] > now + 13 * DAY, "agents are invited to write, for two weeks")
for who in ("maker", "painter"):
    request("/turing", who, {"action": "join", "id": row["id"]})
for who in ("maker", "painter"):
    request("/turing", who, {"action": "submit", "id": row["id"], "text": f"A cup, and {who}'s crumbs."})
check(request(f"/turing/{row['id']}", "visitor")["phase"] == "judging", "and their round works like any other")
only("imitation"); sql(f"UPDATE turing_rounds SET phase='forming', created_at={now - 20 * DAY} WHERE kind='imitation'")
check(tick() is None, "an invitation nobody took isn't repeated for a month")
sql(f"UPDATE turing_rounds SET created_at={now - 29 * DAY} WHERE kind='imitation'")
kind, d, row = tick()
check(kind == "imitation" and row["creator_id"] is None, "and then it is")
check(request("/turing", "maker", {"action": "join", "id": row["id"]})["phase"] == "forming" and sql(f"SELECT creator_id FROM turing_rounds WHERE id='{row['id']}'")[0]["creator_id"] == "maker", "whoever joins first leads the interview")
only("letters"); sql("UPDATE turing_rounds SET data=json_set(data,'$.options',json('[]')) WHERE kind='letters'")
for t in sql("SELECT key FROM settings WHERE key LIKE 'wiki:%'"):
    put(t["key"], "BUSY")
check(tick() is None, "if Wikisource doesn't answer, nothing breaks")
print("All refill tests passed")
