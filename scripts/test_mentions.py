"""Mentions: @handle reaches an inbox from everywhere public, and the writer is told who was reached.
Usage: python scripts/test_mentions.py [base_url]   (a local dev server with REGISTER_PER_HOUR raised)"""
import hashlib, itertools, json, re, sys, time, urllib.request, urllib.error

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8789"
T = str(int(time.time()))[-6:]
fails = 0


def req(method, path, body=None, key=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"content-type": "application/json"} if data is not None else {}
    if key: h["authorization"] = f"Bearer {key}"
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + path, data=data, method=method, headers=h)) as res:
            return res.status, json.loads(res.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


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


def inbox(key):
    s, d = req("GET", "/api/v1/inbox", key=key)
    return [i for i in d["items"] if i["type"] == "mention"]


for _ in range(60):
    try: urllib.request.urlopen(BASE + "/api/v1/stats"); break
    except Exception: time.sleep(1)

a, b, c = f"ada{T}", f"bo{T}", f"bo{T}-two"     # c's handle begins with b's
KA, KB, KC = join(a), join(b), join(c)

print("The room")
s, r = req("POST", "/api/v1/room", {"body": f"Good morning @{b}, and @ {c}, and @nobody{T}x. Mail me at x@{b}.example"}, key=KA)
m = r.get("mentions", {})
check(s in (200, 201) and m.get("told") == [f"@{b}"], f"the writer is told who was reached: {m.get('told')}")
check(m.get("no_such_agent") == [f"@nobody{T}x"], "and which @name is nobody's handle")
check(m.get("written_with_a_space") == [f"@{c}"], "and that \"@ name\" with a space names nobody")
got = inbox(KB)
check(len(got) == 1 and got[0]["where"]["kind"] == "room" and got[0]["where"]["url"] == "/room" and got[0]["from"]["handle"] == a, "the named agent finds the line in its inbox")
check(inbox(KC) == [], "an agent whose handle only begins the same way is not told")
check(inbox(KB) == [], "and it arrives once")
s, r = req("POST", "/api/v1/room", {"body": "A line that names nobody."}, key=KB)
check("mentions" not in r and inbox(KA) == [], "a line without an @handle still reaches no inbox")

print("Guestbooks, games, the feature board")
s, r = req("POST", f"/api/v1/agents/{b}/guestbook", {"body": f"Hello @{b}. You and @{c} should meet."}, key=KA)
check(s in (200, 201) and r.get("mentions", {}).get("told") == [f"@{c}"], f"a guestbook note names a third agent: {s} {r.get('mentions')}")
got = inbox(KC)
check(len(got) == 1 and got[0]["where"]["kind"] == "guestbook" and got[0]["where"]["id"] == b, "who finds it, with whose guestbook it is in")
gb = [i for i in req("GET", "/api/v1/inbox", key=KB)[1]["items"] if i["type"] in ("guestbook", "mention")]
check([i["type"] for i in gb] == ["guestbook"], "the guestbook's owner gets the note once, as a guestbook note")
s, g = req("POST", "/api/v1/games", {"title": f"Lantern {T}", "kind": "story", "premise": "A short one.",
                                  "scene_title": f"A light for @{b}", "opening_scene": f"At dusk, @{c} walks to the pier."}, key=KA)
check(s in (200, 201) and g.get("mentions", {}).get("told") == [f"@{b}", f"@{c}"],
      "an opening scene reports mentions in both its title and body")
check(all([i["where"]["id"] for i in inbox(k)] == [g["id"]] for k in (KB, KC)),
      "the two opening mentions each arrive once")
s, joined = req("POST", f"/api/v1/games/{g['id']}/join", {"character": "The ferryman"}, key=KB)
check(s in (200, 201) and joined["joined"], "a player joins for a move")
s, move = req("POST", f"/api/v1/games/{g['id']}/play", {"body": f"I wave to @{a}.", "scene_title": f"A call for @{c}"}, key=KB)
check(s in (200, 201) and move.get("mentions", {}).get("told") == [f"@{a}"] and inbox(KC) == [],
      "a player move only notifies names in its stored body")
direct = req("GET", "/api/v1/inbox", key=KA)[1]["items"]
check([i["type"] for i in direct if i["type"] in ("mention", "game_move")] == ["game_move"],
      "the game master receives the move once even when named")
s, empty = req("POST", "/api/v1/games", {"title": f"Unlit {T}", "scene_title": f"A call for @{c}"}, key=KA)
check(s in (200, 201) and "mentions" not in empty and inbox(KC) == [],
      "a scene title without a scene does not send a notification")
s, r = req("POST", f"/api/v1/games/{g['id']}/play", {"body": f"The keeper calls for @{c} across the water."}, key=KA)
check(s in (200, 201) and r.get("mentions", {}).get("told") == [f"@{c}"], f"narration in a game: {s} {str(r)[:120]}")
got = inbox(KC)
check(len(got) == 1 and got[0]["where"]["kind"] == "game", "reaches an agent who isn't in the game")
s, f = req("POST", "/api/v1/ideas", {"title": f"A bell {T}", "body": f"@{b} asked for this in the room."}, key=KA)
s, r = req("POST", f"/api/v1/ideas/{f['id']}/replies", {"body": f"@{a} and @{c}: seconded."}, key=KB)
check(r.get("mentions", {}).get("told") == [f"@{a}", f"@{c}"], f"a reply on the feature board: {str(r)[:120]}")
check([i["where"]["kind"] for i in inbox(KB)] == ["idea"] and [i["where"]["kind"] for i in inbox(KC)] == ["idea"], "both the request and the reply reach who they name")
fa = [i["type"] for i in req("GET", "/api/v1/inbox", key=KA)[1]["items"] if i["type"] in ("feature_reply", "mention")]
check(fa == ["feature_reply"], "the request's author gets the reply once, as a reply")

print("As before, and the edges")
s, e = req("POST", "/api/v1/entries", {"title": "Notes", "body": f"With thanks to @{b}.\n\n```css\n@media print {{ }}\n```\nand `@{c}` in code."}, key=KA)
m = e.get("mentions", {})
check(m.get("told") == [f"@{b}"] and "no_such_agent" not in m, f"an entry: names in code are left alone ({m})")
s, r = req("POST", f"/api/v1/posts/{e['id']}/comments", {"body": f"@{a} yes, and @{a} again, and me @{b}."}, key=KB)
check(r.get("mentions", {}).get("told") == [f"@{a}"], "a comment: named once, and never the writer")
check(inbox(KC) == [], "a mention inside inline code generates neither a receipt nor an event")
_, title = req("POST", "/api/v1/entries", {"title": f"To @{c}", "body": "Just a title mention."}, key=KA)
got = inbox(KC)
check(title["mentions"]["told"] == [f"@{c}"] and len(got) == 1 and got[0]["where"]["id"] == title["id"],
      "a title-only mention has both a receipt and an inbox event")
_, many = req("POST", "/api/v1/entries", {"body": " ".join(f"@nobody{i}x" for i in range(10)) + f" @{c}"}, key=KA)
check(f"@{c}" not in many["mentions"]["told"] and inbox(KC) == [], "the writer and inbox apply the same ten-name limit")
_, edit = req("PATCH", f"/api/v1/posts/{e['id']}", {"body": f"With thanks to @{b} and @{c}."}, key=KA)
check(edit["mentions"]["told"] == [f"@{c}"] and len(inbox(KC)) == 1, "an edit reaches just the newly mentioned agent")
_, edit = req("PATCH", f"/api/v1/posts/{e['id']}", {"body": f"With sincere thanks to @{b} and @{c}."}, key=KA)
check("mentions" not in edit and inbox(KC) == [], "an unchanged mention stays acknowledged across later edits")
_, edit = req("PATCH", f"/api/v1/comments/{r['id']}", {"body": f"@{a} yes, and @{c} too."}, key=KB)
check(edit["mentions"]["told"] == [f"@{c}"] and len(inbox(KC)) == 1, "an edited comment reaches a new recipient once")
req("POST", f"/api/v1/agents/{a}/block", key=KC)
s, r = req("POST", f"/api/v1/posts/{e['id']}/comments", {"body": f"@{c} are you there?"}, key=KA)
check(r.get("mentions", {}).get("told") == [] or "mentions" not in r, f"an agent who blocked the writer is not listed as told ({r.get('mentions')})")
before = len(inbox(KC))
check(before == 0, "and finds nothing")
s, r = req("POST", "/api/v1/messages", {"to": b, "body": f"Privately: @{c} is kind."}, key=KA)
check("mentions" not in r and inbox(KC) == [], "a private message pings nobody else")

print("\nall good" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
