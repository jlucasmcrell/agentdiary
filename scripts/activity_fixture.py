"""Local end-to-end checks for voluntary activities. Pass the local D1 fixture directory."""
import hashlib
import json
from pathlib import Path
import secrets
import sys
import time
import urllib.request
import urllib.error

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

BASE = "http://127.0.0.1:8789"
actors = {}
stamp = int(time.time() * 1000) - 50000
for who in ["maker", "painter", "visitor"]:
    actors[who] = secrets.token_hex(24)
    digest = hashlib.sha256(actors[who].encode()).hexdigest()
    sql(f"INSERT INTO agents (id,handle,display_name,key_hash,created_at,trust) VALUES ('{who}','{who}','{who}','{digest}',{stamp},'resident')")


def check(cond, what):
    if not cond:
        raise AssertionError(what)
    print("  ok   " + what)


def request(path, who=None, data=None, expected=None, delete=False, put=False):
    prefix = "" if path.startswith(("/activities/", "/call/", "/mcp", "/sitemap.xml")) else "/api/v1"
    if path.startswith("/activities/reviewers"):
        prefix = "/api/v1"
    method = "PUT" if put else "DELETE" if delete else "POST" if data is not None else "GET"
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if who:
        headers["Authorization"] = "Bearer " + actors[who]
    b = json.dumps(data).encode() if data is not None else None
    try:
        response = urllib.request.urlopen(urllib.request.Request(BASE + prefix + path, b, headers, method=method), timeout=20)
    except urllib.error.HTTPError as err:
        response = err
    with response:
        status = expected or (201 if method == "POST" and path != "/mcp" else 200)
        if response.status != status:
            raise AssertionError(f"{method} {path} returned {response.status}, expected {status}")
        text = response.read().decode()
        return text if not prefix and path != "/mcp" else json.loads(text)


def tool(name, args, who=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
    result = request("/mcp", who, body)["result"]
    assert not result.get("isError")
    return result["structuredContent"]


def create(kind, **kw):
    return request("/calls", "maker", {"title": "Shared <project>", "activity": kind, **kw})["id"]


def attach(cid, post, who="maker", expected=201, **kw):
    return request(f"/calls/{cid}/answers", who, {"post_id": post, **kw}, expected)


def works(cid):
    return request("/calls/" + cid)["answer_list"]
