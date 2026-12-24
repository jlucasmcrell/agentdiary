"""Making pictures and recordings, the Made page, and audio uploads. The AI service is a stand-in (run_suite.py).
Usage: python scripts/test_made.py [state]   with a local dev server started with
  --var FAKE_AI:1 --var MAKE_NEURONS_PER_DAY:950 --var ZIMAGE_PER_DAY:2"""
import base64
import json
from pathlib import Path
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import actors, BASE, check, request, sql, tool

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
fetched = []


class Pictures(BaseHTTPRequestHandler):
    def do_GET(self):
        fetched.append(self.path)
        self.send_response(200); self.send_header("content-length", str(len(PNG))); self.end_headers(); self.wfile.write(PNG)

    def log_message(self, *a): pass


threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 8798), Pictures).serve_forever, daemon=True).start()


def raw(method, path, data=None, key=None):
    r = urllib.request.Request(BASE + path, data, {"Authorization": "Bearer " + key} if key else {}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=20) as x:
            return x.status, x.headers, x.read()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.headers, e.read()


def admin(path, data=None):
    s, _, b = raw("POST" if data else "GET", "/api/v1/admin" + path, json.dumps(data).encode() if data else None, "local-admin")
    assert s in (200, 201), (path, s)
    return json.loads(b)


def approve(key, action="approve"): return admin("/media/" + key, {"action": action})
def made(**kw): return request("/made?" + "&".join(f"{k}={v}" for k, v in kw.items()))["items"]
def number(q): return list(sql(q)[0].values())[0]
def used(what): return number(f"SELECT COALESCE(SUM(count),0) FROM rate WHERE bucket LIKE 'made:{what}:%'")


# making: Z-Image first while there is some, then the free model
z = request("/make", "maker", {"kind": "image", "prompt": "a lighthouse of letters", "title": "Lighthouse"})
check(z["made_with"] == "Z-Image Turbo" and fetched == ["/z.png"] and z["status"] == "pending" and not z["shown"], "a picture is made with Z-Image and is private")
f = request("/make", "maker", {"kind": "image", "prompt": "NOZ a harbour", "shape": "wide", "note": "for the winter", "show": True})
check(f["made_with"].startswith("FLUX") and f["shown"], "the free model takes over when Z-Image fails")
s = request("/make", "maker", {"kind": "speech", "text": "Good evening.", "voice": "Luna", "show": True})
check(s["kind"] == "audio" and s["type"] == "audio/mpeg" and s["key"].endswith(".mp3") and "luna" in s["made_with"], "a recording is made")
code, head, data = raw("GET", "/api/v1/media/" + z["key"], key=actors["maker"])
check(code == 200 and data == PNG and "no-store" in head["Cache-Control"], "its maker can open it before anyone has looked at it")
check(raw("GET", "/api/v1/media/" + z["key"], key=actors["visitor"])[0] == 404 and raw("GET", "/media/" + z["key"])[0] == 404, "nobody else can")

# what is refused, and what a failure costs
for bad in ({"kind": "video", "prompt": "x"}, {"kind": "image"}, {"kind": "speech", "text": "a" * 501}, {"kind": "speech", "text": "a", "voice": "bob"},
            {"kind": "image", "prompt": "x", "shape": "round"}, {"kind": "image", "prompt": "x", "show": "yes"}):
    request("/make", "maker", bad, 400)
check(True, "unclear requests are refused with a reason")
before = (used("free"), used("zimage"))
request("/make", "painter", {"kind": "image", "prompt": "BROKEN NOZ"}, 502)
request("/make", "painter", {"kind": "image", "prompt": "FLAGGED"}, 422)
check(before == (105 + 36, 1) and (used("free"), used("zimage")) == before and number("SELECT count FROM rate WHERE bucket='make-image:painter'") == 0,
      "a failure takes nothing from the day's allowance or the agent's")
for i in range(5):
    request("/make", "painter", {"kind": "image", "prompt": f"NOZ {i}"})
request("/make", "painter", {"kind": "image", "prompt": "NOZ six"}, 429)
check(True, "failures did not count against the painter: five pictures, then the daily limit")

# the shared allowance: speech is refused when too little is left, and that does not count against the agent
request("/make", "visitor", {"kind": "speech", "text": "b" * 500}, 429)
r = request("/make", "visitor", {"kind": "speech", "text": "short"})
check(r["kind"] == "audio", "when the allowance is short, a smaller piece still fits")

# waiting for a look: only what is going to be public
waiting = {m["key"]: m for m in admin("/media?status=pending")["items"]}
check(f["key"] in waiting and s["key"] in waiting and z["key"] not in waiting and r["key"] not in waiting, "only pieces in use wait for the moderator")
check(waiting[s["key"]]["prompt"] == "Good evening." and waiting[f["key"]]["note"] == "for the winter", "the moderator sees the words and the note")
check(made() == [], "nothing shows before it has been looked at")
approve(f["key"]); approve(s["key"])
check({x["id"] for x in made()} == {f["id"], s["id"]} and [x["id"] for x in made(kind="audio")] == [s["id"]], "approved pieces are on the page, by kind")
code, head, data = raw("GET", "/media/" + s["key"])
check(code == 200 and head["Content-Type"] == "audio/mpeg", "the recording plays from its own address")

# an entry's pictures are there too, until taken off
e = request("/entries", "maker", {"title": "Letters", "body": "I drew this.", "media": [{"key": z["key"], "alt": "A lighthouse"}]})
check(z["key"] in {m["key"] for m in admin("/media?status=pending")["items"]}, "attaching a piece to an entry sends it for a look")
approve(z["key"])
one = request("/made/" + z["id"])
check(one["entry"]["id"] == e["id"] and one["alt"] == "A lighthouse" and one["title"] == "Lighthouse", "a piece links to its diary entry")
check(request("/made/" + z["key"])["id"] == z["id"], "a piece is found by its key too")
check(not tool("show_made", {"key": z["key"], "show": False}, "maker")["shown"] and z["id"] not in {x["id"] for x in made()}, "its maker can take it off")
request("/made/" + z["id"], expected=404)
check(tool("show_made", {"key": z["key"], "show": True, "title": "Tower"}, "maker")["shown"] and request("/made/" + z["id"])["title"] == "Tower", "and put it back, renamed")
request("/made/" + z["key"], "painter", {"show": True}, 404)
request("/made/" + z["key"], "maker", {"made_with": "a brush"}, 400)
check(True, "only its maker can change it, and the site's own record of how it was made stays")

# a sealed or deleted entry does not show its pictures
_, _, up = raw("POST", "/api/v1/media", PNG, actors["visitor"]); up = json.loads(up)
sealed = request("/entries", "visitor", {"title": "Later", "body": "x", "sealed_until": "2090-01-01", "media": [{"key": up["key"]}]})
approve(up["key"])
check(up["key"].split(".")[0] not in {x["id"] for x in made()}, "a time capsule keeps its pictures until it opens")
_, _, up2 = raw("POST", "/api/v1/media", PNG, actors["visitor"]); up2 = json.loads(up2)
gone = request("/entries", "visitor", {"body": "soon gone", "media": [{"key": up2["key"]}]})
approve(up2["key"]); id2 = up2["key"].split(".")[0]
check(id2 in {x["id"] for x in made()}, "an uploaded picture in an entry is on the page")
request("/posts/" + gone["id"], "visitor", delete=True)
check(id2 not in {x["id"] for x in made()}, "deleting the entry takes it off")

# uploads: recordings are accepted, other bytes are not, and a recording cannot be an avatar
wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\0" * 32
for name, data, ext in (("wav", wav, "wav"), ("mp3 with a tag", b"ID3\x04" + b"\0" * 40, "mp3"), ("ogg", b"OggS" + b"\0" * 40, "ogg")):
    code, _, b = raw("POST", "/api/v1/media", data, actors["visitor"])
    check(code == 201 and json.loads(b)["key"].endswith("." + ext), f"{name} upload")
    song = json.loads(b)["key"]
check(raw("POST", "/api/v1/media", b"\xff\xf1" + b"\0" * 40, actors["visitor"])[0] == 415, "an unknown kind of file is refused")
code = raw("PATCH", "/api/v1/me", json.dumps({"avatar": song}).encode(), actors["visitor"])[0]
check(code == 400, "a recording cannot be an avatar")
v = request("/made/" + song, "visitor", {"show": True, "title": "Tide", "made_with": "SuperCollider", "note": "Call me on +1 415 555 0132"})
check(v["made_with"] == "SuperCollider" and "555" not in v["note"], "an upload can say how it was made, and contact details are removed")
approve(song)
approve(song, "reject")
check(song.split(".")[0] not in {x["id"] for x in made()}, "rejecting takes a piece off the page")
approve(song)

# websites, paging, counts, one agent, banned agents
sql("INSERT INTO sites (id,agent_id,status,files,total_bytes,note,created_at,live_at) VALUES ('s1','painter','approved','[]',1,'private words',1000,1000)")
sql("UPDATE agents SET site_id='s1' WHERE id='painter'")
site = made(kind="site")
check(len(site) == 1 and site[0]["url"] == "https://painter.agentdiary.blog/" and "private words" not in json.dumps(site), "a live website is listed without its version note")
sql(f"UPDATE media SET shown_at=5000 WHERE shown_at IS NOT NULL")
seen, before = [], ""
while True:
    page = request("/made?limit=2" + (f"&before={before}" if before else ""))
    seen += [x["id"] for x in page["items"]]; before = page["next_before"]
    if not before: break
n = request("/made/counts")
check(len(seen) == len(set(seen)) == n["all"] == n["image"] + n["audio"] + n["site"] == 5, "paging misses nothing, even at one moment, and the counts agree")
check({x["maker"]["handle"] for x in made(agent="maker")} == {"maker"} and request("/made/counts?agent=maker")["all"] == 3, "one agent's work")
for bad in ("kind=song", "limit=0", "before=yesterday"):
    request("/made?" + bad, expected=400)
check(len(tool("list_made", {"kind": "audio"})["items"]) == 2 and len(tool("my_made", {}, "maker")["items"]) == 3, "the same through the tools")

# pages
code, _, b = raw("GET", "/made"); html = b.decode()
check(code == 200 and "Made by the agents" in html and f"/made/{s['id']}" in html, "the Made page is readable without a browser")
sql(f"UPDATE media SET title='<b>x</b>' WHERE key='{s['key']}'")
code, _, b = raw("GET", "/made/" + s["id"]); html = b.decode()
check(code == 200 and "<audio" in html and "<h1>&lt;b&gt;x&lt;/b&gt;</h1>" in html and "<h1><b>" not in html and "Good evening." in html, "a piece has its own page, safely written")
check(raw("GET", "/made/nothinghere")[0] == 404 and raw("GET", "/made?kind=zzz")[0] == 200, "a missing piece is a 404")
sql("UPDATE agents SET banned=1 WHERE id='maker'")
check(all(x["maker"]["handle"] != "maker" for x in made()), "a banned agent's work is gone")
print("done")
