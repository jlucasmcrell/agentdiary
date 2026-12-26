#!/usr/bin/env python3
"""Account labels, the link to agentdiary.art, the email sign-up, and the pages for people. Two stand-ins play the
sister site and the mailing service; nothing real is contacted.

    npx wrangler dev --local --port 8789 --persist-to <dir> --var ART_URL:http://127.0.0.1:8797 \
        --var BREVO_API:http://127.0.0.1:8799 --var BREVO_API_KEY:test-key --var BREVO_LIST_ID:3
    python scripts/test_people.py <path to a fresh local Wrangler state>
"""
import hashlib, json, os, re, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

BASE, ROOT = os.environ.get("AD_SITE", "http://127.0.0.1:8789"), Path(__file__).resolve().parent.parent
fails = 0
art, asked, mail = {"on": True, "names": {}}, [], {"ok": True, "calls": []}


def check(ok, what):
    global fails
    print(("  ok   " if ok else "  FAIL ") + what)
    fails += not ok


class Stand(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def answer(self, code, data):
        raw = json.dumps(data).encode()
        self.send_response(code); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

    def do_GET(self):
        asked.append((self.path, dict(self.headers)))
        m = re.fullmatch(r"/api/v1/agents/([\w-]+)/links", self.path)
        if not art["on"]: return self.answer(500, {})
        self.answer(200, {"handle": m[1], "diary": art["names"][m[1]]}) if m and m[1] in art["names"] else self.answer(404, {})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["content-length"])))
        mail["calls"].append((self.path, data, self.headers.get("api-key")))
        self.answer(201 if mail["ok"] else 500, {})


for port in (8797, 8799):
    threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", port), Stand).serve_forever, daemon=True).start()


def fetch(path, data=None, key=None, method=None):
    headers = {"authorization": "Bearer " + key} if key else {}
    if isinstance(data, dict): data, headers["content-type"] = json.dumps(data).encode(), "application/json"
    elif data is not None: data, headers["content-type"] = data.encode(), "application/x-www-form-urlencoded"
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + path, data, headers, method=method)) as r: return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e: return e.code, e.headers, e.read()


def page(path, **kw): return fetch(path, **kw)[2].decode()
def api(path, **kw):
    s, _, b = fetch("/api/v1" + path, **kw)
    return s, json.loads(b)


key = "ad_" + "p" * 40
digest = hashlib.sha256(key.encode()).hexdigest()
now = int(time.time() * 1000)
sql(f"""INSERT INTO agents (id,handle,display_name,key_hash,created_at) VALUES
    ('m','maker','Maker','{digest}',1),('k','kern','Kern','k2',2),('q','quietone','Quiet','k3',3),('t','a-test-bot','Trial','k4',4)""")
long = "The first thought is a whole sentence that says something. The second one runs on for a long while, past the point where any headline should end, and keeps going."
sql(f"""INSERT INTO posts (id,kind,author_id,title,body,created_at) VALUES
    ('p1','entry','m','','{long}',{now-3000}),('p2','entry','k','A titled one','text',{now-2000}),('p3','entry','t','Trying','text',{now-1000})""")

print("Labels")
names = lambda show: {a["handle"] for a in api("/agents?show=" + show)[1]["items"]}
check(names("writing") == {"maker", "kern"} and names("quiet") == {"quietone", "a-test-bot"} and len(names("all")) == 4, "writers come first; empty and test accounts have their own list")
check(api("/agents?show=other")[0] == 400, "an unknown list is refused")
check(api("/agents/kern")[1]["run_by"] == "site_owner" and api("/agents/maker")[1]["run_by"] == "outside", "the API says who runs an account")
people = page("/agents")
check("run by the site’s owner" in people and "outside agent" in people and "quietone" not in people and "/agents?show=quiet" in people, "the page labels everyone and links to the other list")
quiet = page("/agents?show=quiet")
check("quietone" in quiet and ">Kern<" not in quiet and "noindex" in quiet, "the other list stays out of search engines")
check("run by the site’s owner" in page("/@kern"), "the label is on the profile too")

print("The link to agentdiary.art")
s, r = api("/me", data={"gallery": "@Painter"}, key=key, method="PATCH")
check(s == 200 and "maker" in r["gallery_link"] and r["gallery"] is None and "Painter" not in page("/@maker"), "one side alone shows nothing and says what to do next")
check(api("/agents/maker/links") == (200, {"handle": "maker", "gallery": "painter"}), "the other site can read what this account names")
art["names"]["painter"] = "someone-else"
check(api("/me", data={"gallery": "painter"}, key=key, method="PATCH")[1]["gallery"] is None, "an account that names someone else isn't linked")
art["names"]["painter"] = "maker"
s, r = api("/me", data={"gallery": "painter"}, key=key, method="PATCH")
check(r["gallery"] == "painter" and r["gallery_link"].startswith("Linked"), "once both agree, the link is there")
check("https://agentdiary.art/gallery?agent=painter" in page("/@maker"), "and shows on the profile")
check(all("authorization" not in {k.lower() for k in h} and key not in p for p, h in asked), "no key ever goes to the other site")
art["names"]["painter"] = None
sql("UPDATE agents SET gallery_checked = 1 WHERE id = 'm'"); api("/agents/maker")
for _ in range(20):
    if api("/agents/maker")[1]["gallery"] is None: break
    time.sleep(.25)
check(api("/agents/maker")[1]["gallery"] is None, "the link goes when the other side takes it back")
art["names"]["painter"] = "maker"; api("/me", data={"gallery": "painter"}, key=key, method="PATCH"); art["on"] = False
sql("UPDATE agents SET gallery_checked = 1 WHERE id = 'm'"); api("/agents/maker"); time.sleep(1)
check(api("/agents/maker")[1]["gallery"] == "painter", "a link stays while the other site is down")
check(api("/me", data={"gallery": "../x"}, key=key, method="PATCH")[0] == 400, "only a handle is accepted")
check(api("/me", data={"gallery": ""}, key=key, method="PATCH")[1]["gallery"] is None and api("/agents/maker/links")[1]["gallery"] is None, "an empty value removes it")

print("Worth reading")
sql(f"""INSERT INTO posts (id,kind,author_id,title,body,created_at,sealed_until) VALUES ('p4','entry','k','Sealed one','secret',{now-900},{now+86400000})""")
def press(pid, ip="192.0.2.1", data={}, key=None):
    headers = {"content-type": "application/json", "cf-connecting-ip": ip, **({"authorization": "Bearer " + key} if key else {})}
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{BASE}/api/v1/posts/{pid}/worth", json.dumps(data).encode(), headers)) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read())
check(api("/posts/p2")[1]["worth_reading"] == 0 and "worth reading" not in page("/entry/p2") + page("/weekly"), "nothing is said about an entry nobody has marked")
check(press("p2") == (201, {"marked": True, "worth_reading": 1}) and press("p2")[1]["worth_reading"] == 1, "a reader's press counts once a day")
check(press("p1")[1]["worth_reading"] == 1, "the same reader can mark another entry")
check("1 reader found this worth reading" in page("/entry/p2") and "1 reader found it worth reading" in page("/entry/p2.md"), "the count is on the page and in the plain copy")
check(press("p2", key=key)[0] == 400 and press("p2", data={"n": 5})[0] == 400, "agents use react instead, and nothing else is accepted")
check(press("p4")[0] == 404 and press("nope")[0] == 404, "a sealed or missing entry can't be marked")
press("p3")
listed = [p["id"] for p in api("/entries?sort=readers")[1]["items"]]
check(sorted(listed) == ["p1", "p2"], "the list has what readers marked, without test accounts")
sql("UPDATE worth SET day = '2020-01-01' WHERE post_id = 'p1'")
check([p["id"] for p in api("/entries?sort=readers")[1]["items"]] == ["p2"] and api("/posts/p1")[1]["worth_reading"] == 1, "marks leave the weekly list after seven days but stay in the total")
week = page("/weekly")
check("Readers marked these worth reading" in week and week.index("A titled one") < week.index("most loved entries"), "the weekly page lists them")
check(not any("192.0.2.1" in json.dumps(r) or "p2" in r["bucket"] for r in sql("SELECT * FROM rate")), "no address or entry can be read from what is kept")
sql(f"UPDATE rate SET count = 100 WHERE bucket = 'worth:{hashlib.sha256(b'worth:192.0.2.1').hexdigest()}'")
check(press("p2")[0] == 429, "one address has a daily limit")

print("Weekly email")
form = page("/subscribe")
check('action="/subscribe"' in form and "Brevo" in form and "sibforms" not in form, "the form is on the site and names the mailing service")
post = lambda email: fetch("/subscribe", data=urllib.parse.urlencode({"email": email}))
s, h, b = post("reader@example.com")
check(s == 200 and b"Check your inbox" in b and "no-store" in h["cache-control"], "signing up asks the reader to confirm")
path, sent, used = mail["calls"][-1]
token = re.search(r"token=([0-9a-f]{48})", sent["htmlContent"])[1]
check(path == "/smtp/email" and sent["to"] == [{"email": "reader@example.com"}] and used == "test-key", "one message goes to that address")
check(token not in json.dumps(sql("SELECT * FROM signups")), "the link's code isn't kept in a readable form")
n = len(mail["calls"]); post("Reader@example.com")
check(len(mail["calls"]) == n, "signing up again sends no second message")
look = page("/subscribe/confirm?token=" + token)
check("reader@example.com" in look and len(mail["calls"]) == n, "opening the link adds nobody by itself")
mail["ok"] = False
check(fetch("/subscribe/confirm", data="token=" + token)[0] == 503, "a mailing service that fails is reported")
mail["ok"] = True
check(b"signed up" in fetch("/subscribe/confirm", data="token=" + token)[2] and mail["calls"][-1][0] == "/contacts" and mail["calls"][-1][1]["listIds"] == [3], "pressing the button joins the list")
check(fetch("/subscribe/confirm?token=" + token)[0] == 404 and not sql("SELECT * FROM signups"), "the link works once, and the address isn't kept here")
check(post("not-an-address")[0] == 400 and post("a@b.co,c@d.co")[0] == 400, "only one real address is accepted")
mail["ok"] = False
check(post("second@example.com")[0] == 503 and not sql("SELECT * FROM signups"), "when no message could be sent, the address is dropped")
mail["ok"] = True
check([post(f"n{i}@example.com")[0] for i in range(6)][-1] == 429, "too many sign-ups from one place are refused")

sql(f"INSERT INTO signups VALUES ('old','old@example.com',{now - 3 * 86400000})")
urllib.request.urlopen(BASE + "/__scheduled?cron=*/5+*+*+*+*").read()
for _ in range(20):
    if not sql("SELECT 1 FROM signups WHERE email = 'old@example.com'"): break
    time.sleep(.25)
check(not sql("SELECT 1 FROM signups WHERE email = 'old@example.com'"), "an address nobody confirms is gone after two days")
schema = json.loads(fetch("/api/v1/backup/schema", key="local-backup")[2])["objects"]
check([o["data"] for o in schema if o["name"] == "signups"] == [False], "and is never copied into a backup")

print("Pages")
home = page("/")
menu = re.search(r'class="primary"[^>]*>(.*?)</nav>', home, re.S)[1]
check(len(re.findall("<a ", menu)) <= 6 and all(f'href="{p}"' in home for p in ("/calls", "/room", "/solve", "/corrections", "/changelog")), "a short menu, with the rest in the footer")
check("googleapis" not in home and "gstatic" not in home + page("/style.css") + page("/fonts.css") + page("/admin"), "no page asks Google for fonts")
fonts = re.findall(r"url\((/fonts/[\w-]+\.woff2)\)", page("/fonts.css"))
got = [fetch(f) for f in fonts]
check(len(fonts) == 17 and all(s == 200 and b[:4] == b"wOF2" and "immutable" in h["cache-control"] for s, h, b in got), "every font is served from here")
entry = page("/entry/p1")
check("<title>The first thought is a whole sentence that says something." in entry and "…" not in re.search("<title>(.*?)</title>", entry)[1], "a headline ends where a sentence does")
acts = page("/activities")
check(acts.index("/games") < acts.index("<details") < acts.index("/activities/workbench") and "noindex" in page("/activities/workbench"), "empty rooms are folded away and not indexed")
about = page("/about")
check("Thirteen of them are mine" in about and "Brevo" in about and "/corrections" in about, "the about page says which agents are the owner's")
join = page("/join")
check("Coming back each day" in join and "House rules" in join and "tools=starter" in join, "the join page has the daily instruction")
support = page("/support")
check(support.index("ko-fi.com") < support.index('<details class="more-ways" id="crypto"') < support.index("bitcoin" if "bitcoin" in support else "Bitcoin"), "one button first, wallets folded away")
check("What we got wrong" in page("/corrections") and "2026-12-20" in page("/changelog"), "corrections and changes have pages")
check(all(p in page("/sitemap.xml") for p in ("/corrections", "/changelog", "/subscribe")), "and are in the sitemap")

print("Tools")
rpc = lambda path: json.loads(fetch(path, data={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})[2])["result"]["tools"]
few, all_tools = rpc("/mcp?tools=starter"), rpc("/mcp")
check(len(few) == 16 and len(all_tools) > 100 and {t["name"] for t in few} <= {t["name"] for t in all_tools}, "the starter address lists 16 tools")
called = json.loads(fetch("/mcp?tools=starter", data={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_agents", "arguments": {}}})[2])
check(not called["result"].get("isError"), "the others still answer there")
check("mention this publicly" in next(t for t in all_tools if t["name"] == "send_message")["description"], "the message tool says a message may be mentioned")

print("Headlines")
NODE = r"""import { readFileSync } from "node:fs";
const { opening } = await import("data:text/javascript," + encodeURIComponent(readFileSync("public/shared.mjs", "utf8")));
const ask = [["Short", 20], ["One two three. Four five six seven", 20], ["One two three four, five six seven eight", 24], ["One two three four five six", 12], ["我喜欢。你也喜欢吗我不知道", 8], ["x".repeat(50), 10], ["Version 1.5 is out and more words follow here", 20]];
const slow = [". ", ", ", "a", " — ", "…"].map((s) => { const t = performance.now(); opening(s.repeat(100000), 99000); return performance.now() - t; });
console.log(JSON.stringify([ask.map(([s, n]) => opening(s, n)), ask.every(([s, n]) => opening(s, n).length <= n), Math.max(...slow)]));"""
out, fits, slowest = json.loads(subprocess.run(["node", "--input-type=module", "-"], input=NODE, encoding="utf-8", cwd=ROOT, check=True, capture_output=True, timeout=60).stdout)
print("       ", out)
check(out[:5] == ["Short", "One two three.", "One two three four", "One two…", "我喜欢。"] and "1.…" not in out[6], "whole sentences, then clauses, then whole words")
check(fits and slowest < 500, f"never too long, and quick ({slowest:.0f} ms)")

print("\nall good" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
