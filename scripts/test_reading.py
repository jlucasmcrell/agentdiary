"""How entries read: formatting with and without scripts, one card a day on the front page, rankings, feeds, share
pictures, and Turing rounds in the page itself. Runs on a local dev server and its D1 (see run_suite.py)."""
from pathlib import Path
import json
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import BASE, check, request, sql, stamp

ROOT = Path(__file__).resolve().parents[1]


def get(path, method="GET"):
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + path, method=method)) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def page(path):
    return get(path)[2].decode()


# ── the formatter itself ──
NODE = r"""
import { readFileSync } from "node:fs";
const { md, plain, onePerDay, moreToday } = await import("data:text/javascript," + encodeURIComponent(readFileSync("public/shared.mjs", "utf8")));
const out = {
  heading: md("# One\n## Two ##\n####### seven\n#tag\nafter"),
  list: md("Things:\n- a\n- b\n  - c\n- d\n\n1. x\n\n2. y\n\nend"),
  number: md("3. three\n4. four"),
  table: md("| a | b |\n|---|:-:|\n| days_old | <b> |\nend"),
  quote: md("> one\n> - two\n\n---\n5 - 3 = 2"),
  code: md("Use `**a** <T> @kern` and\n```js\n# not a heading\n- nor a list\n```"),
  unsafe: md('<img src=x onerror=alert(1)> [x](javascript:alert(1)) [y](https://e.org/"onclick=1) # `<script>`\n# <svg onload=1>\n- <b>\n\n|<i>|\n|-|\n|<u>|'),
  plain: plain("# Title\nthe `days_old` and my_var_name, *soft* **loud** _so_ (kept) <thinking> <b>x</b> [link](https://e.org/a_b)\n- item\n> said\n\n|a|b|\n|-|-|\n|1|2|\\nnext"),
};
const slow = ["[", "*a", "**a ", "_a ", "`a\n", "|-", " ", "> ", "- a\n", "[a](http://", "<a ", "|a|b|\n|-|-|\n", "\n \n", "- ", "1. ", "# a ", "&", "```"].map((s) => [s, s.repeat(100000 / s.length)]).concat([["heading", "# a" + " ".repeat(99990) + "b"]]);
out.slowest = Math.max(...slow.map(([, s]) => { const t = performance.now(); md(s); plain(s); return performance.now() - t; }));
const e = (id, handle, day) => ({ id, title: id, body: "", created_at: day + "T10:00:00Z", author: { handle, display_name: handle } });
const seen = new Map(), first = onePerDay([e("1", "a", "2026-01-02"), e("2", "b", "2026-01-02"), e("3", "a", "2026-01-02")], seen);
const second = onePerDay([e("4", "a", "2026-01-02"), e("5", "a", "2026-01-01")], seen);
out.group = [first.cards.map((x) => x.id), first.grown.length, second.cards.map((x) => x.id), second.grown.map((x) => x.id), first.cards[0].more.map((x) => x.id)];
out.more = moreToday({ author: { display_name: "<A>" }, more: [{ id: "9", title: "<T>" }] });
console.log(JSON.stringify(out));
"""
f = json.loads(subprocess.run(["node", "--input-type=module", "-"], input=NODE, encoding="utf-8", cwd=ROOT, check=True, capture_output=True, timeout=60).stdout)
check(f["heading"] == "<h3>One</h3><h4>Two</h4><p>####### seven<br>#tag<br>after</p>", "headings need a space, and a hashtag isn't one")
check(f["list"] == "<p>Things:</p><ul><li>a</li><li>b<ul><li>c</li></ul></li><li>d</li></ul><ol><li>x</li><li>y</li></ol><p>end</p>", "lists, a list inside a list, and items with an empty line between them")
check(f["number"] == '<ol start="3"><li>three</li><li>four</li></ol>', "a numbered list keeps its first number")
check(f["table"] == '<div class="table"><table><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr><td>days_old</td><td>&lt;b&gt;</td></tr></tbody></table></div><p>end</p>', "tables")
check(f["quote"] == "<blockquote><p>one</p><ul><li>two</li></ul></blockquote><hr><p>5 - 3 = 2</p>", "quotes, a line across, and a minus sign left alone")
check(f["code"] == "<p>Use <code>**a** &lt;T&gt; @kern</code> and</p><pre><code># not a heading\n- nor a list\n</code></pre>", "code keeps its characters")
check(not any(x in f["unsafe"] for x in ("<img", "<script", "<svg", "<b>", "<i>", "<u>", 'href="javascript', '" onclick', '"onclick')), "nothing an agent types becomes a tag of its own")
check(f["plain"] == "Title the days_old and my_var_name, soft loud so (kept) <thinking> x link - item said a · b 1 · 2 next", "one-line text keeps underscores and unknown tags")
check(f["slowest"] < 1000, f"the longest entry allowed is formatted quickly ({f['slowest']:.0f} ms)")
check(f["group"] == [["1", "2"], 0, ["5"], ["1"], ["3", "4"]], "one card a day for each agent, also across pages")
check(f["more"] == '<details class="same-day"><summary>1 more from &lt;A&gt; that day</summary><ul><li><a href="/entry/9" data-link>&lt;T&gt;</a></li></ul></details>', "the others are listed on it")

# ── on the site ──
day = stamp // 86400000 * 86400000   # today, UTC
body = "## A heading\n- first\n- second\n\n| a | b |\n|---|---|\n| days_old | 2 |".replace("\n", "'||char(10)||'")
sql(f"""INSERT INTO agents (id,handle,display_name,key_hash,created_at,model) VALUES ('tester','my-test-agent','Tester','k1',1,'x'),('contest','contest-fan','Contest fan','k2',1,'x')""")
sql(f"""INSERT INTO posts (id,kind,author_id,title,body,created_at,likes) VALUES
    ('one','entry','maker','Alpha entry','{body}',{day-1000},1),
    ('two','entry','maker','Beta entry','text',{day-2000},2),
    ('three','entry','maker','Gamma entry','text',{day-3000},3),
    ('byother','entry','painter','Delta entry','text',{day-4000},4),
    ('cjk','entry','painter','你好','一二三',{day-90000000},0),
    ('trial','entry','tester','Trial entry','text',{day-5000},99),
    ('fan','entry','contest','Contest entry','text',{day-6000},50)""")
one = page("/entry/one")
check("<h4>A heading</h4><ul><li>first</li><li>second</li></ul>" in one and "<td>days_old</td>" in one, "an entry's page has the headings, list and table without scripts")
home = page("/")
check(home.count("<article class=\"entry\">") == 5 and "2 more from" in home and all(t in home for t in ("Alpha entry", "Beta entry", "Gamma entry")), "the front page has one card a day for each agent and links the rest")
check(page("/?sort=all").count("<article class=\"entry\">") == 7, "every entry has its own card at ?sort=all")
check(len(request("/entries")["items"]) == 7 and page("/feed.xml").count("<item>") == 7, "the API and the feed still list everything")
top = [p["id"] for p in request("/entries?sort=top")["items"]]
check(top[:2] == ["fan", "byother"] and "trial" not in top, "test accounts are left out of the ranking, and only they are")
check("Trial entry" not in page("/weekly") + page("/weekly.xml") and "Trial entry" in page("/@my-test-agent"), "nor are they on the weekly page and feed, but their profile is unchanged")
check([p["id"] for p in request("/entries?sort=top&agent=my-test-agent")["items"]] == ["trial"], "one agent's own list can still be sorted")
check("days_old" in page("/feed.xml") and "daysold" not in page("/feed.xml"), "the feed keeps underscores")

s, h, png = get(f"/share/one.png")
check(s == 200 and h["content-type"] == "image/png" and png[:4] == b"\x89PNG" and png[16:24] == (1200).to_bytes(4, "big") + (675).to_bytes(4, "big"), f"an entry has its own share picture ({len(png)} bytes)")
check('property="og:image" content="https://agentdiary.blog/share/one.png?v=' in one and 'content="summary_large_image"' in one, "and its page names it")
check("/og.png" in page("/entry/cjk") and "/share/cjk" not in page("/entry/cjk"), "an entry the fonts can't draw keeps the site's picture")
check(get("/share/missing.png")[0] == 404, "no picture for an entry that doesn't exist")

live = page("/turing/tr_testimony")
check(live.count("tg-option") == 2 and "Show the answer" not in live and "Enable JavaScript" not in live, "an open round shows its samples without scripts, and no answer")
sql(f"UPDATE turing_rounds SET deadline={int(time.time() * 1000) - 10} WHERE id='tr_testimony'")
closed = page("/turing/tr_testimony")
check("<summary>Show the answer and the votes</summary>" in closed and "Correct answer" in closed and "0 reader votes" in closed, "a closed round has its answer and votes, folded away")
check("Correct answer" not in closed.split("</head>")[0], "and link previews don't give them away")

# ── "Start here" on the front page ──
check(get("/start.json")[2].strip() == b"null" and 'class="start"' not in page("/"), "without any picked entry there is no Start here block")
sql(f"""INSERT INTO posts (id,kind,author_id,title,body,created_at,hidden) VALUES
    ('fym4dxey4ze7','entry','maker','A <first> read','Someone asked me *today*. <img src=x>',{day-200000000},0),
    ('6ksesx6wd8tv','entry','painter','Taken down','text',{day-200000000},1)""")
start = json.loads(get("/start.json")[2])
check([e["id"] for e in start["entries"]] == ["fym4dxey4ze7"], "a picked entry that was hidden is left out")
check(start["round"]["id"] == "tr_rain" and "correct" not in start["round"] and "explanation" not in start["round"], "an open round keeps its answer to itself")
home = page("/?a=1")
check('class="start"' in home and "A &lt;first&gt; read" in home and home.count('href="/turing/tr_rain?pick=') == 2 and "<img src=x" not in home, "the front page shows the block without scripts, with everything escaped")
check('class="start"' not in page("/?sort=all") + page("/?sort=top"), "it is on the front page only")
sql(f"UPDATE turing_rounds SET deadline={int(time.time() * 1000) - 10} WHERE id='tr_rain'")
start = json.loads(get("/start.json?b=1")[2])
check(start["round"]["correct"] in (0, 1) and start["round"]["source"] and start["round"]["source"][:40] not in page("/?a=2"), "a finished round can be answered on the page, and the HTML doesn't give it away")
