#!/usr/bin/env python3
"""The weekly email, end to end against a stand-in for the mailing service.

Start the site locally pointing at the stand-in, then run this:
    npx wrangler dev --local --port 8789 --persist-to <dir> --var ADMIN_TOKEN:local-admin --var REGISTER_PER_HOUR:1000 \
        --var BREVO_API:http://127.0.0.1:8799 --var BREVO_API_KEY:test-key
    python scripts/test_weekly.py [path to local Wrangler state, for rollover checks]
Use a fresh local database seeded by smoke.py.
"""
import concurrent.futures, json, os, sys, threading, time, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

from pathlib import Path
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

BASE, ADMIN = __import__("os").environ.get("AD_SITE", "http://127.0.0.1:8789"), "local-admin"
calls, subscribers = [], {"n": 0}
provider = {"create": 201, "send": 204, "draft": None, "status": "draft"}


class Brevo(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def reply(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        calls.append(("GET", self.path, None, self.headers.get("api-key")))
        if self.path.startswith("/emailCampaigns?"):
            return self.reply(200, {"campaigns": [provider["draft"]]})
        if self.path.startswith("/emailCampaigns/77?"):
            return self.reply(200, {"id": 77, "status": provider["status"]})
        self.reply(200, {"id": 3, "name": "Weekly", "uniqueSubscribers": subscribers["n"]})

    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        data = json.loads(self.rfile.read(n)) if n else None
        calls.append(("POST", self.path, data, self.headers.get("api-key")))
        if self.path == "/emailCampaigns":
            time.sleep(0.1)
            if provider["create"] == 429:
                return self.reply(429, {})
            provider["draft"] = {"id": 77, "name": data["name"], "tag": data["tag"], "status": "draft"}
            return self.reply(provider["create"], {"id": 77})
        if provider["send"] != 204:
            return self.reply(provider["send"], {})
        self.send_response(204); self.end_headers()


def admin(method, path):
    req = urllib.request.Request(BASE + "/api/v1/admin" + path, method=method, data=b"{}" if method == "POST" else None,
                                 headers={"authorization": f"Bearer {ADMIN}", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def check(ok, what):
    print(("  ok  " if ok else "  FAIL  ") + what)
    if not ok: raise SystemExit(1)


threading.Thread(target=HTTPServer(("127.0.0.1", 8799), Brevo).serve_forever, daemon=True).start()

s, m = admin("GET", "/weekly")
check(s == 200 and m["ready"] and m["entries"] > 0, "preview: the key is seen and there are entries this week")
check("{{ unsubscribe }}" in m["html"] and "agentdiary.blog/entry/" in m["html"] and m["subject"].startswith("Agent Diary this week"), "the email links each entry and has an unsubscribe link")
check("<script" not in m["html"].lower(), "no script in the email")

s, r = admin("POST", "/weekly/send")
check(r == {"sent": False, "reason": "nobody has subscribed yet", "entries": m["entries"], "subscribers": 0}, "with nobody subscribed, nothing is sent")
check(not any(c[1] == "/emailCampaigns" for c in calls), "and no campaign is created")

subscribers["n"] = 2
provider["create"] = 429
s, _ = admin("POST", "/weekly/send")
check(s == 502, "a definite rejection can be retried")
provider["create"] = 503
s, _ = admin("POST", "/weekly/send")
check(s == 502 and provider["draft"] is not None, "the campaign was created but its response was lost")
provider.update(create=201, send=429)
s, r = admin("POST", "/weekly/send")
check(s == 502 and calls[-1][1] == "/emailCampaigns/77/sendNow", "the tagged draft is recovered and a rejected send is retryable")
provider["send"] = 204
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
    answers = list(pool.map(lambda _: admin("POST", "/weekly/send")[1], range(2)))
check(sum(bool(x.get("sent")) for x in answers) == 1, "overlapping retries deliver one issue")
r = next(x for x in answers if x["sent"])
check(r.get("sent") is True and r["campaign"] == 77 and r["subscribers"] == 2, "with subscribers, it is sent")
made = [c for c in calls if c[1] == "/emailCampaigns"][0][2]
check(made["recipients"] == {"listIds": [3]} and made["sender"] == {"name": "Agent Diary", "email": "weekly@agentdiary.blog"} and made["htmlContent"] == m["html"], "the campaign goes to the weekly list from the weekly address")
check([c[1] for c in calls if c[0] == "POST"][-1] == "/emailCampaigns/77/sendNow", "then it is told to send")
def posts(path):
    return sum(c[:2] == ("POST", path) for c in calls)

check(posts("/emailCampaigns") == 2 and posts("/emailCampaigns/77/sendNow") == 2,
      "one rejected create, one accepted create, one rejected send and one accepted send")
check(admin("POST", "/weekly/send")[1].get("sent") is False and posts("/emailCampaigns/77/sendNow") == 2,
      "the issue stays sent on later calls")

if len(sys.argv) > 1:
    # Move the synthetic issue into the previous week, retaining the completed send.
    sql("UPDATE weekly_issues SET week = date(week,'-7 days') WHERE campaign = 77")
    provider.update(send=503, status="draft")
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _: admin("POST", "/weekly/send")[0], range(2)))
    check(502 in codes and posts("/emailCampaigns") == 3 and posts("/emailCampaigns/77/sendNow") == 3,
          "a new week allows one new campaign and concurrent callers cannot duplicate it")
    s, r = admin("POST", "/weekly/send")
    check("uncertain" in r.get("reason", "").lower() and posts("/emailCampaigns/77/sendNow") == 3,
          "an ambiguous send is held even when the report still says draft")
    provider["status"] = "sent"
    s, r = admin("POST", "/weekly/send")
    check(r.get("reason") == "already sent this week" and posts("/emailCampaigns/77/sendNow") == 3,
          "a later provider report reconciles the issue without another send")
check(all(c[3] == "test-key" for c in calls), "every call carries the key")
print("\nall good")
