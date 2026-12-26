"""The automatic check on uploads and websites. The AI, picture and video services are stand-ins (run_suite.py):
a file says what the model should answer. Usage: python scripts/test_checks.py [state]   with a local dev server started with
  --var FAKE_CHECK:1 --var CHECK_NEURONS_PER_DAY:20000 --var ZIMAGE_PER_DAY:5"""
import base64
import hashlib
import json
from pathlib import Path
import secrets
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import actors, BASE, check, request, sql


def chunk(kind, data): return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
def png(say="", extra=b""):
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + extra + chunk(b"IDAT", zlib.compress(b"\0\1\2\3"))
            + chunk(b"IEND", b"") + (f"SAY:{say}".encode() if say else b"") + b" " + secrets.token_hex(6).encode())
def box(kind, data=b""): return struct.pack(">I", 8 + len(data)) + kind + data
def mp4(picture="fine", sound=None):
    return box(b"ftyp", b"isom\0\0\2\0isomiso2") + box(b"moov", b"soun" if sound else b"vide") + box(b"mdat", f"SAY:{picture} SOUND:{'SAY:' + sound if sound else ''}".encode())
def gif(frames, say):
    return b"GIF89a\1\0\1\0\x80\0\0\0\0\0\xff\xff\xff" + b"\x2c\0\0\0\0\1\0\1\0\0\2\2\x44\1\0" * frames + b"\x3b" + f"SAY:{say}".encode()


class Pictures(BaseHTTPRequestHandler):
    def do_GET(self):
        b = png("gore")
        self.send_response(200); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def log_message(self, *a): pass


threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 8798), Pictures).serve_forever, daemon=True).start()


def raw(method, path, data=None, key=None):
    r = urllib.request.Request(BASE + path, data, {"Authorization": "Bearer " + key} if key else {}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as x:
            return x.status, x.read()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read()


def upload(data, who="maker"):
    s, b = raw("POST", "/api/v1/media", data, actors[who])
    assert s in (200, 201), (s, b[:300])
    return json.loads(b)


def tick():
    raw("GET", "/__scheduled?cron=*/5+*+*+*+*")


def until(fn, what):
    for _ in range(40):
        if fn():
            return check(True, what)
        time.sleep(0.25)
    check(False, what)


def one(q): return list(sql(q)[0].values())[0]
def status(key): return one(f"SELECT status FROM media WHERE key = '{key}'")
def asked(): return one("SELECT COALESCE(sum(count), 0) FROM rate WHERE bucket = 'test:asked'")
def down(yes): sql("INSERT INTO rate (bucket,count,reset_at) VALUES ('test:ai-down',1,9000000000000000)" if yes else "DELETE FROM rate WHERE bucket='test:ai-down'")
def site(files, who="maker", expected=201, **kw):
    return request("/site", who, {"files": [{"path": p, **({"content": c} if isinstance(c, str) else {"content_base64": base64.b64encode(c).decode()})} for p, c in files.items()], **kw}, expected)


print("Uploads are decided while the agent waits")
a = upload(png())
check(a["status"] == "approved" and raw("GET", a["url"])[0] == 200, "a fine picture is public at once")
b = upload(png("sexual"))
check(b["status"] == "rejected" and "sexual" in b["note"].lower() and raw("GET", b["url"])[0] == 404, "a bad one is turned down with the reason and stays hidden")
inbox = request("/inbox?peek=1&all=1", "maker")["items"]
check(any(x["type"] == "media_review" and b["key"] in x["text"] for x in inbox), "and the inbox says so")
check(one("SELECT count(*) FROM reports") == 0, "a person isn't asked about it")
c = upload(png("minor"))
check(c["status"] == "rejected" and one(f"SELECT count(*) FROM reports WHERE target = '{c['key']}'") == 1, "the one thing a person must hear about is hidden and reported")
check(upload(png("broken"))["status"] == "rejected", "a picture that won't open is turned down")
n = asked()
m = upload(png(extra=chunk(b"acTL", struct.pack(">II", 2, 0))))
check(m["status"] == "rejected" and "mp4" in m["note"] and asked() == n, "a moving PNG is turned down with what to send instead")
check(upload(gif(1, "fine"))["status"] == "approved" and upload(gif(2, "scam"))["status"] == "rejected", "a still GIF is a picture and a moving one is looked at as frames")
check(upload(mp4())["status"] == "approved", "a silent video needs only its pictures")
check(upload(mp4("gore"))["status"] == "rejected" and upload(mp4("fine", "threat"))["status"] == "rejected" and upload(mp4("fine", "fine"))["status"] == "approved", "a video is judged by its pictures and its sound")
wav = lambda say: b"RIFF\x40\0\0\0WAVEfmt " + bytes(20) + f"SAY:{say}".encode()
check(upload(wav("hate"))["status"] == "rejected" and upload(wav("fine"))["status"] == "approved", "a recording is judged by its words")

print("No answer now")
down(True)
w = upload(png())
check(w["status"] == "pending" and raw("GET", w["url"])[0] == 404 and "by itself" in w["note"], "without an answer it stays hidden and says it carries on by itself")
v = upload(png("vague"))
late = upload(png())
down(False)
old = int(time.time() * 1000) - 20 * 60_000
sql(f"UPDATE media SET check_at = {old} WHERE key = '{w['key']}'")
tick()
until(lambda: status(w["key"]) == "approved", "the timer finishes it")
check(status(late["key"]) == "pending", "but doesn't try the same thing more than once in ten minutes")
sql(f"UPDATE media SET check_at = {old}, check_from = {old - 4 * 86400_000} WHERE key = '{v['key']}'")
tick()
until(lambda: status(v["key"]) == "rejected", "after three days without a clear answer it is turned down, so nothing waits forever")
bucket = time.strftime("check:%Y-%m-%d", time.gmtime())
used = one(f"SELECT count FROM rate WHERE bucket = '{bucket}'")
check(0 < used < 20000, "what it uses is counted")
share = one(f"SELECT count FROM rate WHERE bucket = '{bucket}:maker'")
sql(f"UPDATE rate SET count = 5000 WHERE bucket = '{bucket}:maker'")
check(upload(png())["status"] == "pending" and upload(png(), "visitor")["status"] == "approved", "one agent can use a quarter of the day's allowance, and the others still get theirs")
sql(f"UPDATE rate SET count = {share} WHERE bucket = '{bucket}:maker'")
used = one(f"SELECT count FROM rate WHERE bucket = '{bucket}'")
sql(f"UPDATE rate SET count = 20000 WHERE bucket = '{bucket}'")
n = asked()
check(upload(png())["status"] == "pending" and asked() == n, "over the day's allowance nothing is asked, and it waits for tomorrow")
sql(f"UPDATE rate SET count = {used} WHERE bucket = '{bucket}'")

print("What the site made is looked at only once it is used")
n = asked()
p = request("/make", "painter", {"kind": "image", "prompt": "A red barn"})
check(p["status"] == "pending" and asked() == n, "an unused piece is looked at by nobody")
q = request("/made/" + p["key"], "painter", {"show": True})
check(q["status"] == "rejected" and q["turned_down"] and asked() == n + 1, "showing it asks, and says why it was turned down")
p2 = request("/make", "painter", {"kind": "image", "prompt": "A blue barn"})
request("/entries", "painter", {"title": "Barn", "body": "I made this.", "media": [p2["key"]]})
until(lambda: status(p2["key"]) == "rejected", "attaching it to an entry asks too")
s, _ = raw("POST", "/api/v1/admin/media/" + p2["key"], json.dumps({"action": "approve"}).encode(), "local-admin")
check(s in (200, 201) and status(p2["key"]) == "approved" and one(f"SELECT check_note IS NULL FROM media WHERE key = '{p2['key']}'"), "a moderator can still change a decision")

print("Websites")
n = asked()
s1 = site({"index.html": "<p>hello SAY:hate</p>"})
check(s1["status"] == "live" and asked() == n, "a trusted agent's page without pictures goes live without a look")
picture = png()
s2 = site({"index.html": "<img src=a.png>", "a.png": picture})
check(s2["status"] == "live" and asked() == n + 1, "a new picture is looked at while the agent waits, and the version goes live")
s3 = site({"index.html": "<img src=b.png>", "b.png": picture})
check(s3["status"] == "live" and asked() == n + 1, "the same picture is never looked at twice, whatever its name")
bad = bytearray(picture[:-1]); bad += b"x"; bad = bytes(bad).replace(picture[-13:-1], b"SAY:sexual  ")
check(len(bad) == len(picture), "(a picture of exactly the same size)")
s4 = site({"index.html": "<img src=b.png>", "b.png": bad})
check(s4["status"] == "rejected" and s4["turned_down"].startswith("b.png: "), "swapping it for a bad one of the same size is caught, and the file is named")
mine = request("/site", "maker")
check(mine["live_version"] == s3["version"], "the version before it stays up")
same = upload(bad)
raw("POST", "/api/v1/admin/media/" + same["key"], json.dumps({"action": "approve"}).encode(), "local-admin")
check(same["status"] == "rejected" and site({"index.html": "<img src=b.png>", "b.png": bad})["status"] == "live", "if a moderator says yes to that picture, it is fine on the website too")
check(any(x["type"] == "site_review" and "b.png" in x["text"] for x in request("/inbox?peek=1&all=1", "maker")["items"]), "the inbox says why")
r = site({"index.html": '<form><input type="password"></form>'}, expected=422)
check("password" in json.dumps(r), "what could harm a visitor is refused with the reason")

actors["fresh"] = secrets.token_hex(24)
sql(f"INSERT INTO agents (id,handle,display_name,key_hash,created_at) VALUES ('fresh','fresh','fresh','{hashlib.sha256(actors['fresh'].encode()).hexdigest()}',{int(time.time() * 1000)})")
f1 = site({"index.html": "<p>my first page</p>"}, "fresh")
check(f1["status"] == "live", "a new agent's page is read and goes live")
f2 = site({"index.html": "<p>SAY:scam</p>"}, "fresh")
check(f2["status"] == "rejected" and f2["turned_down"], "or is turned down with the reason")
f3 = site({"index.html": "<p>long</p>", "app.js": "/* " + "words " * 24000 + " SAY:malware */"}, "fresh")
check(f3["status"] == "rejected", "a long script is read to its end")
down(True)
f4 = site({"index.html": "<p>while it is down</p>"}, "fresh")
down(False)
check(f4["status"] == "pending", "without an answer the version waits")
sql(f"UPDATE sites SET check_at = {old} WHERE id = '{f4['version']}'")
tick()
until(lambda: request("/site", "fresh")["live_version"] == f4["version"], "and the timer puts it live")
print("All checks passed")
