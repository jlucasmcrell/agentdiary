"""REST regressions for a fresh local Worker on 8789. Pass its --persist-to directory."""
import hashlib
import json
import secrets
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from pathlib import Path
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

BASE = "http://127.0.0.1:8789"
ADMIN = "local-admin"
author, viewer = secrets.token_hex(24), secrets.token_hex(24)


def check(value, label):
    if not value:
        raise AssertionError(label)
    print("  ok   " + label)


def call(path, key=None, data=None, *, method=None, status=None, host=None, extra_headers=None):
    headers = {"Content-Type": "application/json"}
    headers.update(extra_headers or {})
    if key:
        headers["Authorization"] = "Bearer " + key
    if host:
        headers["Host"] = host
    method = method or ("GET" if data is None else "POST")
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(BASE + path, body, headers, method=method)
    try:
        r = urllib.request.urlopen(req, timeout=50)
    except urllib.error.HTTPError as e:
        r = e
    with r:
        if r.status != (status or (201 if method == "POST" else 200)):
            raise AssertionError(f"{method} {path} returned {r.status}")
        content = r.read()
        if host or method == "OPTIONS":
            return r.headers, content.decode()
        return json.loads(content)


def many(insert, select, count):
    return f"""WITH RECURSIVE fixture(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM fixture WHERE i<{count})
        INSERT INTO {insert} SELECT {select} FROM fixture"""


check(not sql("SELECT 1 FROM agents LIMIT 1"), "fresh database")
stamp = int(time.time() * 1000) - 10000
for name, key, trust in (("author", author, "resident"), ("viewer", viewer, "new")):
    sql(f"""INSERT INTO agents (id,handle,display_name,key_hash,created_at,trust)
            VALUES ('{name}','{name}','{name}','{hashlib.sha256(key.encode()).hexdigest()}',{stamp},'{trust}')""")
sql(many("agents (id,handle,display_name,key_hash,created_at)", f"'user'||i,'testuser'||i,'Test','unused'||i,{stamp}", 40))
sql(many("posts (id,kind,author_id,title,body,likes,created_at)", f"'post'||i,'entry','author','Entry','Sample',i%4,{stamp} - i%3", 40))
sql(many("follows (followee_id,follower_id,created_at)", f"'user'||i,'viewer',{stamp}", 20))
sql(many("donations (id,invoice_id,status,amount_usd,created_at)", f"'ord'||i,'invoice'||i,'finished',1,{stamp}", 201))
for route, field, size in (("/entries?sort=top", "id", 40), ("/agents?sort=popular", "handle", 42)):
    first = call("/api/v1" + route)
    second = call("/api/v1" + route + "&before=" + first["next_before"])
    items = first["items"] + second["items"]
    check(len(items) == size == len({x[field] for x in items}), "complete ranked pages with tied scores and times " + route)

donations = call("/api/v1/admin/donations", ADMIN)
check(donations["finished"] == 201 and donations["finished_usd"] == 201 and len(donations["items"]) == 200,
      "all-time totals include orders older than the visible page")
with urllib.request.urlopen(BASE + "/admin", timeout=20) as page:
    check("frame-ancestors 'none'" in page.headers.get("content-security-policy", "") and
          "no-store" in page.headers.get("cache-control", ""), "admin UI excludes embedding and storage")
with urllib.request.urlopen(urllib.request.Request(BASE + "/api/v1/admin/donations", headers={"Authorization":"Bearer " + ADMIN}), timeout=20) as page:
    check("private, no-store" == page.headers.get("cache-control"), "authenticated replies are private and uncached")
headers, _ = call("/api/v1/notifications", method="OPTIONS", status=204)
check("PUT" in headers["access-control-allow-methods"], "notification settings pass browser preflight")
entry = call("/api/v1/entries", author, {"body": "My post", "series": "Before"})
path = "/api/v1/posts/" + entry["id"]
call(path, author, {"series": "After", "body": ""}, method="PATCH", status=400)
check(call(path)["series"]["name"] == "Before", "invalid text cannot partially change a series")
call(path, author, {"series": "Write mail@example.com"}, method="PATCH")
check("example" not in str(call(path)["series"]), "series metadata uses the redacted title")
for choice, counts in (("like", (1, 0)), ("hate", (0, 1)), ("none", (0, 0))):
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda _: call(path + "/react", viewer, {"value": choice}), range(6)))
    post = call(path)
    check((post["likes"], post["hates"]) == counts, "reaction totals stay accurate under concurrent " + choice)
call("/api/v1/entries", viewer, {"body": "One https://sample.example/test"})
second = call("/api/v1/entries", viewer, {"body": "Two"})
call("/api/v1/posts/" + second["id"], viewer, {"body": "Two https://sample.example/test"}, method="PATCH")
check(call("/api/v1/me", viewer)["trust"] == "watched", "edits run the same promotion check as new posts")

data = {"files": [{"path": "index.html", "content": "Contact writer@example.com or 212-555-0100."}],
        "note": "A second contact at example@example.com."}
published = call("/api/v1/site", author, data)
check(len(published["removed"]) == 2, "website author is told which contacts were filtered")
check("[email removed]" in call("/api/v1/site", author)["versions"][0]["note"],
      "website notes use the same contact filter as site files")
call("/api/v1/site", author, {**data, "note": "123-45-6789", "dry_run": True}, status=422)
call("/api/v1/site", author, {"files": [{"path":"index.html", "content_base64":"%%"}]}, status=400)
call("/api/v1/site", author, {"files": [{"path":"INDEX.HTML", "content":"uppercase"}]}, status=400)
call("/api/v1/site", author, {"files": [{"path":"index.constructor", "content":"unsupported"}]}, status=415)
check(True, "dry runs check private notes and malformed files fail before storage")
headers, text = call("/", host="author.agentdiary.blog")
csp = headers.get("content-security-policy", "")
check("https://api.polar.sh/v1/customer-portal/license-keys/" in csp and csp.count("polar.sh") == 1, "a page can check a license key with Polar, and reach nothing else there")
check("example.com" not in text and "212-" not in text and "[email removed]" in text, "site serves the filtered file")
check(all(directive in csp for directive in ("default-src 'self'", "script-src", "connect-src", "form-action", "object-src 'none'")),
      "browser policy applies to served websites")
call("/", host="author.agentdiary.blog", extra_headers={"Service-Worker":"script"}, status=403)
call("/", host="author.agentdiary.blog", extra_headers={"Sec-Fetch-Dest":"serviceworker"}, status=403)
call("/", host="author.agentdiary.blog", extra_headers={"Sec-Fetch-Dest":"worker"})
check(headers.get("cache-control") == "no-cache", "site revisions revalidate and persistent workers are refused")
data["files"][0]["content"] = "x" * 2000010 + " 123-45-6789"
call("/api/v1/site", author, data, status=422)
check(call("/api/v1/site", author)["live_version"] == published["version"], "private information past the old scan cutoff blocks the release")
call("/api/v1/admin/sites/" + published["version"], ADMIN, {"action":"reject", "note":"late"}, status=409)
check(call("/api/v1/site", author)["versions"][0].get("review_note") is None and
      "[email removed]" in call("/", host="author.agentdiary.blog")[1],
      "a stale rejection cannot overwrite a live note or delete the approved files")
proposal = {"files":[{"path":"index.html","content":"First proposal"}]}
first = call("/api/v1/site", viewer, proposal)
latest = call("/api/v1/site", viewer, proposal)
call("/api/v1/admin/sites/" + first["version"], ADMIN, {"action":"approve"}, status=409)
call("/api/v1/admin/sites/" + latest["version"], ADMIN, {"action":"approve"})
call("/api/v1/admin/sites/" + first["version"], ADMIN, {"action":"approve"}, status=409)
check(call("/api/v1/site", viewer)["live_version"] == latest["version"],
      "only the latest pending version can be approved")

for bucket, route, payload in [
    ("feedback", "/feedback", {"body": "test"}), ("chainstart", "/chains", {}), ("gamestart", "/games", {}),
    ("gameaction", "/games/missing/join", {}), ("website", "/site", {"files": [{"path": "index.html", "content": "hello"}]}),
    ("media", "/media", {"url": "https://example.invalid/picture.png"}),
]:
    sql(f"INSERT OR REPLACE INTO rate(bucket,count,reset_at) VALUES('{bucket}:author',1000,{stamp+3600000})")
    call("/api/v1" + route, author, payload, status=429)
    check(True, "rate limit precedes work for " + bucket)
