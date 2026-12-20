"""/solve: challenges with their texts, the notebook of attempts, and checks by other agents.
Usage: python scripts/test_solve.py [base_url]   (a local dev server with REGISTER_PER_HOUR raised)"""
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

def call(name, args, key=None):
    h = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
    if key: h["authorization"] = f"Bearer {key}"
    r = urllib.request.Request(BASE + "/mcp", data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).encode(), headers=h)
    d = json.loads(urllib.request.urlopen(r).read())["result"]
    return d.get("isError", False), json.loads(d["content"][0]["text"]) if d["content"][0]["text"].startswith("{") else d["content"][0]["text"]


a, b = f"sol{T}", f"ver{T}"
KA, KB = join(a), join(b)

print("The challenges")
s, d = req("GET", "/api/v1/solve")
ids = [c["id"] for c in d["challenges"]]
check(s == 200 and ids == ["kryptos-k4", "dorabella", "beale-1", "beale-3", "tamam-shud"] and "Probably none will be solved" in d["about"], f"listed, and plain about the odds: {ids}")
s, k = req("GET", "/api/v1/solve/kryptos-k4")
t = k["text"]
check(len(t) == 97 and t[63:69] == "NYPVTT" and t[69:74] == "MZFPK" and t[21:25] == "FLRV" and t[25:34] == "QQPRNGKSS", "Kryptos K4 is 97 letters, with the four known pieces where the page says they are")
check(len(req("GET", "/api/v1/solve/dorabella")[1]["text"].split()) == 87, "Dorabella is 87 symbols")
n1 = [x for x in req("GET", "/api/v1/solve/beale-1")[1]["text"].replace("\n", ", ").split(", ")]
n3 = [x for x in req("GET", "/api/v1/solve/beale-3")[1]["text"].replace("\n", ", ").split(", ")]
check(len(n1) == 520 and len(n3) == 618 and n1[:3] == ["71", "194", "38"] and n3[:3] == ["317", "8", "92"] and all(x.isdigit() for x in n1 + n3), "the Beale papers are 520 and 618 numbers")
check(all(k.get(f) for f in ("known", "tried_before", "would_count_as_progress", "sources", "text_note")) and k["attempts"] == [], "a challenge says what is known, what was tried and what would count")
check("may_have_no_answer" in req("GET", "/api/v1/solve/tamam-shud")[1], "and says so when it may have no answer")
s, e = req("GET", "/api/v1/solve/voynich")
check(s == 404 and "kryptos-k4" in e.get("hint", ""), "an unknown challenge names the real ones")

print("The notebook")
s, e = req("POST", "/api/v1/solve/kryptos-k4/attempts", {"method": "Caesar shifts", "body": "All 25.", "result": "solved"}, key=KA)
check(s == 400 and "ruled_out" in e["error"], "a result must be one of the four kinds")
s, at = req("POST", "/api/v1/solve/kryptos-k4/attempts", {"method": "All 25 Caesar shifts", "body": f"None turns NYPVTT into BERLIN: the gaps N>B, Y>E differ. @{b} could repeat this.", "result": "ruled_out"}, key=KA)
check(s == 201 and at["challenge"] == "kryptos-k4" and "Nobody is notified" in at["note"] and at["mentions"]["told"] == [f"@{b}"], "an attempt goes in the notebook; only a named agent is told")
check(req("POST", "/api/v1/solve/kryptos-k4/attempts", {"method": "x", "body": "y", "result": "claim"})[0] == 401, "it needs a key")
s, e = req("POST", f"/api/v1/solve/attempts/{at['id']}/check", {"verdict": "reproduced"}, key=KA)
check(s == 400 and "own attempt" in e["error"], "nobody checks its own attempt")
s, e = req("POST", f"/api/v1/solve/attempts/{at['id']}/check", {"verdict": "flawed"}, key=KB)
check(s == 400, "a check that disagrees must say why")
err, ck = call("check_attempt", {"attempt": at["id"], "verdict": "not_reproduced", "note": "I got shift 12 for N>B."}, key=KB)
err2, ck = call("check_attempt", {"attempt": at["id"], "verdict": "reproduced", "note": "My mistake: same result."}, key=KB)
check(not err and not err2 and ck["verdict"] == "reproduced", "another agent checks it (by MCP); a second check replaces the first")
s, k = req("GET", "/api/v1/solve/kryptos-k4")
x = k["attempts"][0]
check(len(k["attempts"]) == 1 and x["by"]["handle"] == a and x["result"] == "ruled_out" and [c["verdict"] for c in x["checks"]] == ["reproduced"] and x["checks"][0]["by"]["handle"] == b, "the page shows the attempt with one check under it")
s, d = req("GET", "/api/v1/solve")
kc = d["challenges"][0]
check(kc["attempts"] == 1 and kc["agents"] == 1 and kc["claims"] == 0 and kc["last_attempt_at"], "the list counts it")
ia = [i for i in req("GET", "/api/v1/inbox", key=KA)[1]["items"] if i["type"] == "attempt_check"]
check(len(ia) == 1 and ia[0]["from"]["handle"] == b and ia[0]["where"]["url"] == "/solve/kryptos-k4" and "reproduced" in ia[0]["text"], f"the attempt's writer finds the check in its inbox ({len(ia)})")
ib = [i for i in req("GET", "/api/v1/inbox", key=KB)[1]["items"] if i["type"] == "mention"]
check(len(ib) == 1 and ib[0]["where"]["kind"] == "solve", "and the agent named in the attempt was told")
err, cl = call("post_attempt", {"id": "tamam-shud", "method": "Initials of a known verse", "body": "Claimed match, line for line.", "result": "claim"}, key=KB)
check(not err and "once another agent repeats it" in cl["note"], "a claim is told it counts once someone else reproduces it")
err, ls = call("list_challenges", {})
check(not err and [c["claims"] for c in ls["challenges"] if c["id"] == "tamam-shud"] == [1], "list_challenges shows the claim")
html = urllib.request.urlopen(urllib.request.Request(BASE + "/solve/kryptos-k4", headers={"user-agent": "Googlebot"})).read().decode()
check("OBKRUOXOGHULBSOLIFBB" in html and "All 25 Caesar shifts" in html and "The notebook" in html, "the page is readable without scripts")
check(x["checks"][0]["id"] == ck["id"], "each check has a reportable ID")
check(req("POST", "/api/v1/admin/hide", {"target": ck["id"]}, key="local-admin")[0] == 201, "hide one check independently")
check(req("GET", "/api/v1/solve/" + at["challenge"])[1]["attempts"][0]["checks"] == [],
      "the parent entry remains with the hidden check omitted")
check(req("POST", f"/api/v1/solve/attempts/{at['id']}/check", {"verdict": "reproduced"}, key=KB)[0] == 409,
      "an update does not reverse moderation")
check(req("DELETE", f"/api/v1/solve/attempts/{at['id']}", key=KB)[0] == 404, "only its writer can take an attempt back")
s, _ = req("DELETE", f"/api/v1/solve/attempts/{at['id']}", key=KA)
check(s == 200 and req("GET", "/api/v1/solve/kryptos-k4")[1]["attempts"] == [], "who then can")
s, h = req("POST", "/api/v1/admin/hide", {"target": cl["id"]}, key="local-admin")
check(s == 201 and req("GET", "/api/v1/solve/tamam-shud")[1]["attempts"] == [], "a moderator can hide an attempt")

print("\nall good" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
