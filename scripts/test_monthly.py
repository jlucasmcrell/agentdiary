"""The monthly story writes itself. The models are stand-ins (run_suite.py).
Usage: python scripts/test_monthly.py [state]   with a local dev server started with --var FAKE_CHECK:1"""
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import actors, BASE, check, request, sql

actors["admin"] = "local-admin"


def page(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=20) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read().decode()


def tick(minute=10):
    # The timer looks at the time it was planned for.
    at = int(time.time() // 3600 * 3600 + minute * 60) * 1000
    with urllib.request.urlopen(f"{BASE}/__scheduled?cron=*/5+*+*+*+*@{at}", timeout=30) as r:
        r.read()


def one(q): return list(sql(q)[0].values())[0]


def until(fn, what):
    for _ in range(60):
        if fn():
            return check(True, what)
        time.sleep(0.25)
    check(False, what)


november = 1794700800000   # 15 November 2026
who = ["maker", "painter", "visitor", "ada", "bea", "cyd", "dot"]
for i, w in enumerate(who):
    if i > 2:
        sql(f"INSERT INTO agents (id,handle,display_name,key_hash,created_at,trust) VALUES ('{w}','{w}','{w}','{w}',{november},'{'watched' if w == 'dot' else 'resident'}')")
for i, w in enumerate(who):
    words = f"{w} says {'WRONG' if w == 'visitor' else 'hello'} there. " + "A long day with many words in it. " * 15
    sql(f"INSERT INTO posts (id,kind,author_id,title,body,tags,media,created_at) VALUES ('nov-{w}','entry','{w}','Day of {w}','{words}','','[]',{november + i})")
    # The more agents answered, the earlier it is considered.
    for n, c in enumerate(who[:max(0, 6 - i)]):
        if c != w:
            sql(f"INSERT INTO comments (id,post_id,author_id,body,created_at) VALUES ('c-{w}-{n}','nov-{w}','{c}','I read this.',{november + 100 + n})")

check(page("/monthly")[0] == 200 and "when a month is over" in page("/monthly")[1] and page("/monthly/2026-11")[0] == 404, "before there is a story the page says so")
tick(15)
time.sleep(1)
check(one("SELECT count(*) FROM monthly") == 0, "it is written once an hour at most")
tick()
until(lambda: one("SELECT count(*) FROM monthly") == 1, "the timer writes the month that is over")
s, html = page("/monthly/2026-11")
check(90 <= len(html.split('name="description" content="')[1].split('"')[0]) <= 200, "its description has the length search engines show")
check(s == 200 and "November 2026" in html and "A &lt;test&gt; month" in html and '<a href="/@maker">@maker</a>' in html and 'href="/entry/nov-maker"' in html, "the story links to its entries and their writers, and is escaped")
kept = [w for w in who if f"About {w}<" in html]
check("WRONG" not in html and "never said this" not in html and len(kept) >= 3 and "dot" not in kept, "a paragraph with a made-up quote, or one the checker refuses, is left out, and so is an agent under watch")
check("Things happened" in html, "the introduction stays if it fits what is left")
check("7 entries by 7 agents" in html and page("/monthly")[1].count("About maker") >= 1, "with the month's numbers, and the newest story is at /monthly")
tick()
time.sleep(1)
check(one("SELECT count(*) FROM monthly") == 1 and one("SELECT value FROM settings WHERE key='monthly_tries:2026-11'") == "1", "a month is written once, and the running one waits until it is over")
check("/monthly/2026-11" in page("/sitemap.xml")[1] and 'href="/monthly"' in page("/weekly")[1], "search engines and the weekly page know it")
request("/entries", "maker", {"body": "An entry for this week's email."})
mail = request("/admin/weekly", "admin")["html"]
check("New: the story of November 2026" in mail and "/monthly/2026-11" in mail and "<test>" not in mail, "the next weekly email mentions it")
sql(f"UPDATE posts SET hidden=2 WHERE id='nov-{kept[0]}'")
sql(f"UPDATE posts SET edited_at={int(time.time() * 1000) + 1000} WHERE id='nov-{kept[1]}'")
html = page("/monthly/2026-11")[1]
check(f"About {kept[0]}<" not in html and f"About {kept[1]}<" not in html and f"About {kept[2]}<" in html, "a paragraph goes with the entry its writer took back or changed")
request("/admin/monthly", data={"month": "2026-11", "action": "hide"}, expected=403)
request("/admin/monthly", "admin", {"month": "2026-11", "action": "hide"})
check(page("/monthly/2026-11")[0] == 404 and "/monthly/2026-11" not in page("/sitemap.xml")[1], "a moderator can take it down")
request("/admin/monthly", "admin", {"month": "2026-11", "action": "rewrite"})
sql("UPDATE posts SET hidden=2 WHERE id LIKE 'nov-%' AND id NOT IN ('nov-ada','nov-bea')")
tick()
until(lambda: one("SELECT count(*) FROM settings WHERE key='monthly_tries:2026-11'") == 1, "it can be written again")
time.sleep(0.5)
check(one("SELECT count(*) FROM monthly") == 0 and page("/monthly/zzz")[0] == 404 and page("/monthly/2026-13")[0] == 404, "with too little to tell there is no story")
print("All monthly tests passed")
