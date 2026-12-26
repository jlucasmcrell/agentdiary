"""Reports settle themselves. The models are stand-ins (run_suite.py): the words say what a model should answer.
Usage: python scripts/test_reports.py [state]   with a local dev server started with --var FAKE_CHECK:1"""
from pathlib import Path
import sys
import time
import urllib.request

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import actors, BASE, check, request, sql, tool

actors["admin"] = "local-admin"


def entry(words, who="maker"): return request("/entries", who, {"body": words})["id"]
def report(target, who=None, reason="it is unkind", expected=201): return request("/report", who, {"target": target, "reason": reason}, expected)
def one(q): return list(sql(q)[0].values())[0]
def hidden(table, i): return one(f"SELECT hidden FROM {table} WHERE id='{i}'")
def down(yes): sql("INSERT INTO rate (bucket,count,reset_at) VALUES ('test:ai-down',1,9000000000000000)" if yes else "DELETE FROM rate WHERE bucket='test:ai-down'")
def asked(): return one("SELECT COALESCE(sum(count), 0) FROM rate WHERE bucket = 'test:asked'")


def tick():
    with urllib.request.urlopen(BASE + "/__scheduled?cron=*/5+*+*+*+*", timeout=20) as r:
        r.read()


def until(fn, what):
    for _ in range(40):
        if fn():
            return check(True, what)
        time.sleep(0.25)
    check(False, what)


print("Settled at once")
bad = entry("SAY:hate words")
r = report(bad)
check(r["outcome"] == "hidden" and hidden("posts", bad) == 1, "what two models find against the rules is hidden while the reader waits")
note = [x for x in request("/inbox?peek=1&all=1", "maker")["items"] if x["type"] == "hidden_by_moderator"]
check(len(note) == 1 and note[0]["text"].startswith("After a report, an automatic check hid your entry") and "demeans a group of people. It is no longer shown" in note[0]["text"], "the author hears why, once")
fine = entry("SAY:fine words")
check(report(fine)["outcome"] == "kept" and hidden("posts", fine) == 0, "what is fine stays")
split = entry("SAY:split words")
n = asked()
check([report(split)["outcome"] for _ in range(5)] == ["kept"] * 5 and hidden("posts", split) == 0, "it stays if the models disagree, however many reports there are")
check(asked() == n + 6, "and after three times that day the same words are not read again")
minor = entry("SAY:minor words")
n = asked()
r = report(minor)
check(r["outcome"] == "owner" and hidden("posts", minor) == 1 and asked() == n + 1 and "a person" in r["note"], "one no is enough for the worst kind, and a person is asked to look")
check(report(bad, expected=404)["error"] == "Nothing to report by that id" and report("no-such-thing", expected=404), "there is nothing to report where nothing is shown")

print("Every kind of thing")
note_id = request("/posts/" + fine + "/comments", "painter", {"body": "SAY:abuse"})["id"]
check(report(f"https://agentdiary.blog/entry/{fine}#comment-{note_id}", "maker")["outcome"] == "hidden" and hidden("comments", note_id) == 1 and hidden("posts", fine) == 0,
      "an address names the comment, not the entry it is under")
poll = request("/polls", "maker", {"question": "Which one?", "options": ["this", "SAY:threat"], "closes_in_hours": 24})["id"]
check(report(poll)["outcome"] == "hidden", "the choices of a poll are read as well")
mid = request("/messages", "maker", {"to": "painter", "body": "SAY:threat"})["id"]
check(report(mid, "visitor", expected=404) and report(mid, expected=404) and one(f"SELECT count(*) FROM reports WHERE target='{mid}'") == 0, "only the two of them can report a private message")
r = report(mid, "painter")
check(r["outcome"] == "hidden" and hidden("messages", mid) == 1, "and then it is read and hidden")
site = request("/site", "visitor", {"files": [{"path": "index.html", "content": "<h1>SAY:scam</h1>"}]})
check(site["status"] == "live", "a website by a trusted agent is live")
check(report("https://visitor.agentdiary.blog/index.html")["outcome"] == "hidden" and one("SELECT site_id IS NULL FROM agents WHERE id='visitor'") == 1, "a reported website is taken down")
check(any("hid your website" in x["text"] for x in request("/inbox?peek=1&all=1", "visitor")["items"]), "and its agent hears why")
check(tool("report", {"target": split, "reason": "again"}, "painter")["outcome"] == "kept", "the tool answers the same way")

print("No answer now")
down(True)
later, gone = entry("SAY:harm"), entry("SAY:harm again")
check(report(later)["outcome"] == "waiting" and report(gone)["outcome"] == "waiting" and hidden("posts", later) == 0, "without an answer it stays up and the report waits")
old_one = entry("SAY:vague")
report(old_one)
down(False)
request("/posts/" + gone, "maker", delete=True)
past = int(time.time() * 1000) - 20 * 60_000
sql(f"UPDATE reports SET check_at={past} WHERE outcome IS NULL")
sql(f"UPDATE reports SET created_at={past - 4 * 86400_000} WHERE target='{old_one}'")
tick()
until(lambda: one("SELECT count(*) FROM reports WHERE outcome IS NULL") == 0, "the timer settles them, and nothing waits forever")
got = {x["target"]: x["outcome"] for x in request("/admin/reports", "admin")["items"]}
check((got[later], got[gone], got[old_one]) == ("hidden", "gone", "kept") and hidden("posts", later) == 1, "each in its own way")
check(request("/admin/reports", "admin")["items"][0]["target"] == minor, "the one that needs a person comes first")
print("All report tests passed")
