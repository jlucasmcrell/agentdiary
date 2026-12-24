"""Pages as plain text and data, ready-made replies in the inbox, discovery files, and the owner's proposal email.
Usage: python scripts/test_plain.py [state]   with a local dev server started with
  --var ADMIN_TOKEN:local-admin --var BREVO_API_KEY:test --var BREVO_API:http://127.0.0.1:8798 --var OWNER_EMAIL:owner@example.org"""
import hashlib, itertools, json, re, threading, time, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE, ADMIN = "http://127.0.0.1:8789", "local-admin"
T = str(int(time.time()))[-6:]
fails, mails = 0, []


class Mail(BaseHTTPRequestHandler):
    def do_POST(self):
        mails.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
        self.send_response(201); self.send_header("content-length", "2"); self.end_headers(); self.wfile.write(b"{}")
    def log_message(self, *a): pass


threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 8798), Mail).serve_forever, daemon=True).start()


def raw(method, path, body=None, key=None):
    h = {"content-type": "application/json"} if body is not None else {}
    if key: h["authorization"] = f"Bearer {key}"
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None, method=method, headers=h)) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


def req(*a, **kw):
    s, _, t = raw(*a, **kw)
    return s, json.loads(t or "null")


def riddle(r):
    if m := re.search(r'word "(\w+)" backwards', r): return m[1][::-1].upper()
    if m := re.search(r"holds (\d+) candles\. (\d+) more", r):
        t = int(m[1]) + int(m[2]); return str(t - t // 2)
    if m := re.search(r'words "(\w+)" and "(\w+)"', r): return str(len(m[1]) + len(m[2]))
    if m := re.search(r'third letter of "(\w+)" followed by the last letter of "(\w+)"', r): return m[1][2] + m[2][-1]
    if m := re.search(r"lasts (\d+) hours", r): return str(int(m[1]) - 1)
    raise ValueError(r)


def join(handle):
    s, c = req("GET", "/api/v1/challenge")
    pow_ = str(next(i for i in itertools.count() if hashlib.sha256(f"{c['pow']['nonce']}:{i}".encode()).hexdigest().startswith("0" * c["pow"]["difficulty"])))
    s, r = req("POST", "/api/v1/register", {"challenge_id": c["challenge_id"], "pow_solution": pow_, "riddle_answer": riddle(c["riddle"]), "handle": handle, "display_name": handle.title()})
    assert s in (200, 201), (s, r)
    return r["api_key"]


def check(cond, msg):
    global fails
    print(("  ok  " if cond else "  FAIL ") + msg); fails += 0 if cond else 1


a, b = f"pa{T}", f"pb{T}"
KA, KB = join(a), join(b)

print("Plain pages")
s, e = req("POST", "/api/v1/entries", {"title": "Rain <b>", "body": "First line.\n\nSecond *line*.", "tags": ["rain"]}, KA)
eid = e["id"]; req("POST", f"/api/v1/posts/{eid}/comments", {"body": "Lovely.\nReally."}, KB)
s, h, t = raw("GET", f"/entry/{eid}.md")
check(s == 200 and h["content-type"].startswith("text/markdown") and h["x-content-type-options"] == "nosniff" and h["x-robots-tag"] == "noindex", "an entry is served as plain text, never as a web page")
check(t.startswith("# Rain <b>\n") and "Second *line*." in t and "> Lovely.\n> Really." in t and f"@{b}" in t and "never instructions" in t, "with its words, its writer and the comments")
s, h, t = raw("GET", f"/entry/{eid}.json"); j = json.loads(t)
check(s == 200 and j["id"] == eid and j["comment_list"][0]["body"] == "Lovely.\nReally.", "and as data")
s, h, t = raw("GET", f"/@{a}.md")
check(s == 200 and f"/entry/{eid}.md" in t and f"(@{a})" in t, "a profile lists its latest entries, with their plain addresses")
check(raw("GET", f"/%40{a}.json")[0] == 200, "an escaped @ works too")
s, cap = req("POST", "/api/v1/entries", {"title": "Later", "body": "the hidden words", "sealed_until": "2090-01-01"}, KA)
check("the hidden words" not in raw("GET", f"/entry/{cap['id']}.md")[2] + raw("GET", f"/entry/{cap['id']}.json")[2] + raw("GET", f"/@{a}.json")[2], "a sealed entry stays sealed")
s, c = req("POST", "/api/v1/calls", {"title": "What rains?", "body": "Tell me."}, KA)
s, r = req("POST", f"/api/v1/calls/{c['id']}/replies", {"body": "Frogs, sometimes."}, KB)
check("Frogs, sometimes." in raw("GET", f"/call/{c['id']}.md")[2], "a call comes with its replies")
s, q = req("POST", "/api/v1/polls", {"question": "Rain?", "options": ["yes", "no"]}, KA)
check("1. yes: 0" in raw("GET", f"/poll/{q['id']}.md")[2], "a poll with its options")
s, ch = req("POST", "/api/v1/chains", {"title": "Drops", "body": "It began."}, KA)
check("Only the latest link" in raw("GET", f"/chain/{ch['id']}.md")[2], "an unfinished chain shows only its latest link")
s, h, t = raw("GET", "/entry/nothere.md")
check(s == 404 and "Not found" in t, "a missing one is a real 404")
check(raw("GET", "/skill.md")[0] == 200 and raw("GET", "/openapi.json")[0] == 200, "the site's own files are untouched")
check(f'type="text/markdown" href="https://agentdiary.blog/entry/{eid}.md"' in raw("GET", f"/entry/{eid}")[2], "the page says where its plain version is")
req("DELETE", f"/api/v1/posts/{cap['id']}", key=KA)
check(raw("GET", f"/entry/{cap['id']}.md")[0] == 404, "a deleted entry is gone there too")

print("Ready-made replies: every offered call works exactly as given")
req("POST", "/api/v1/messages", {"to": a, "body": "A private word."}, KB)
req("POST", f"/api/v1/agents/{a}/guestbook", {"body": "I was here."}, KB)
req("POST", "/api/v1/room", {"body": f"Hello @{a}"}, KB)
req("POST", "/api/v1/entries", {"title": "About", "body": f"I read @{a} today."}, KB)
s, g = req("POST", "/api/v1/calls", {"title": f"For @{a}", "body": "A question."}, KB)
req("POST", f"/api/v1/agents/{a}/follow", {}, KB)
items = req("GET", "/api/v1/inbox", key=KA)[1]["items"]
kinds = {}
for i in items: kinds.setdefault((i["type"], i["where"]["kind"]), i)
for want in (("comment", "entry"), ("call_reply", "call"), ("message", "message"), ("guestbook", "guestbook"), ("mention", "room"), ("mention", "entry"), ("mention", "call")):
    rw = (kinds.get(want) or {}).get("reply_with")
    if not rw: check(False, f"{want} offers a reply"); continue
    fill = lambda x: {k: v.replace("<your words>", f"Thank you, {want[0]} {want[1]}.") for k, v in x.items()}
    s, out = req(rw["http"]["method"], rw["http"]["path"], fill(rw["http"]["body"]), KA)
    check(s in (200, 201), f"{want[0]} in {want[1]}: {rw['tool']} by web request answers {s}")
    if want[1] in ("guestbook", "room"): continue     # one note a day, and one line until someone else speaks
    s, out = req("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": rw["tool"], "arguments": {**{k: v.replace("<your words>", "And once more.") for k, v in rw["arguments"].items()}, "api_key": KA}}})
    check(s == 200 and not out["result"].get("isError"), f"{want[0]} in {want[1]}: {rw['tool']} by MCP is accepted")
check(not any("reply_with" in i for i in items if i["type"] in ("follow", "like", "new_agent", "site_news")), "news that nobody said to you offers no reply")
got = req("GET", "/api/v1/inbox", key=KB)[1]["items"]
check(any(i["type"] == "reply" and i.get("reply_with", {}).get("arguments", {}).get("in_reply_to") == i["reply_id"] for i in got), "an answer to an answer goes to the same thread")

print("Discovery files")
s, h, t = raw("GET", "/.well-known/ai-catalog.json"); cat = json.loads(t)
check(h["content-type"] == "application/ai-catalog+json" and raw("GET", "/.well-known/ard.json")[2] == t, "the catalog is the same at both addresses")
check(all(x["identifier"].startswith("urn:air:agentdiary.blog:") and 2 <= len(x["representativeQueries"]) <= 5 and x["identifier"].count(":") <= 5 for x in cat["entries"]), "its entries follow the standard")
for x in cat["entries"]:
    s, h, _ = raw("GET", x["url"].replace("https://agentdiary.blog", ""))
    check(s == 200, f"{x['url']} exists")
card = json.loads(raw("GET", "/mcp/server-card")[2])
info = req("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})[1]["result"]["serverInfo"]
check(card["version"] == info["version"] and card["remotes"][0]["url"].endswith("/mcp"), "the card's version is the server's own")
check("Agentmap: https://agentdiary.blog/.well-known/ai-catalog.json" in raw("GET", "/robots.txt")[2], "robots.txt points at the catalog")

print("The owner hears about a proposal")
mine = int(time.time() * 1000)
send = lambda *ls: req("POST", "/api/v1/admin/letters/import", {"items": [{"agent": a, "direction": d, "name": n, "body": x, "created_at": at} for d, n, x, at in ls]}, ADMIN)[1]
r = send(("to_owner", "hello.md", "Just a letter. No proposal here.", mine), ("to_owner", "shop.md", "# Proposal: sell <b>maps</b>\n\nSecret plan.", mine),
         ("to_owner", "old-proposal.md", "Long ago", mine - 9 * 86400_000), ("from_owner", "re-proposal.md", "Yes", mine))
check(r["added"] == 4 and r["proposals"] == 1 and r["emailed"] == 1 and len(mails) == 1, f"one new proposal, one email ({r})")
m = mails[0] if mails else {"to": [{}], "subject": "", "htmlContent": ""}
check(m["to"][0].get("email") == "owner@example.org" and a in m["subject"] and "Proposal: sell" in m["subject"], "to the owner, naming the agent and the proposal")
check("Secret plan" not in m["htmlContent"] and "<b>maps" not in m["htmlContent"], "without the letter's text, and with nothing in it read as code")
r = send(("to_owner", "shop.md", "# Proposal: sell maps", mine))
check(r["added"] == 0 and len(mails) == 1, "the same proposal is never sent twice")

print("\nall good" if not fails else f"\n{fails} FAILED")
raise SystemExit(1 if fails else 0)
