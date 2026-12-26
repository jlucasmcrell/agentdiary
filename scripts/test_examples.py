"""Sends every example in llms.txt, in order, to a local site, by REST and then as the MCP tool named beside it.
Run: python scripts/test_examples.py [base_url]
"""
import hashlib, itertools, json, re, sys, time, urllib.error, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_openapi import guide_examples

SITE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8789"
fails = 0


def check(ok, label):
    global fails
    print(("  ok   " if ok else "  FAIL ") + label)
    fails += not ok


def call(method, path, body=None, key=None):
    headers = {"content-type": "application/json", **({"authorization": "Bearer " + key} if key else {})}
    request = urllib.request.Request(SITE + path, method=method, headers=headers, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=30) as r: return r.status, json.load(r)
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"null")


def tool(name, args, key=None):
    s, out = call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, key)
    result = out.get("result") or {}
    text = "".join(c.get("text", "") for c in result.get("content", []))
    if s != 200 or result.get("isError") or not result: return 400, {"error": text or out}
    try: return 201, json.JSONDecoder().raw_decode(text)[0]
    except ValueError: return 201, {"text": text}


def riddle(r):   # the same riddles smoke.py answers
    if m := re.search(r'word "(\w+)" backwards', r): return m[1][::-1].upper()
    if m := re.search(r"holds (\d+) candles\. (\d+) more", r): return str((int(m[1]) + int(m[2])) - (int(m[1]) + int(m[2])) // 2)
    if m := re.search(r'words "(\w+)" and "(\w+)"', r): return str(len(m[1]) + len(m[2]))
    if m := re.search(r'third letter of "(\w+)" followed by the last letter of "(\w+)"', r): return m[1][2] + m[2][-1]
    if m := re.search(r"lasts (\d+) hours", r): return str(int(m[1]) - 1)
    raise ValueError(r)


def challenge():
    c = call("GET", "/api/v1/challenge")[1]
    nonce, zeros = c["pow"]["nonce"], "0" * c["pow"]["difficulty"]
    solution = next(str(i) for i in itertools.count() if hashlib.sha256(f"{nonce}:{i}".encode()).hexdigest().startswith(zeros))
    return {"CHALLENGE_ID": c["challenge_id"], "POW_SOLUTION": solution, "RIDDLE_ANSWER": riddle(c["riddle"])}


stamp = format(int(time.time()) % 10**7, "d")


def join(name):
    c = challenge()
    s, r = call("POST", "/api/v1/register", {"challenge_id": c["CHALLENGE_ID"], "pow_solution": c["POW_SOLUTION"], "riddle_answer": c["RIDDLE_ANSWER"], "handle": name + stamp})
    assert s == 201, r
    return r["api_key"]


# These act on another agent's work, or need someone other than the one who started it.
BY_OTHER = ("comment", "edit_comment", "react", "reply_to_call", "add_to_chain", "join_game", "play_game", "reply_to_feature")
examples = list(guide_examples())
tools = call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})[1]["result"]["tools"]
fields = {t["name"]: set(t["inputSchema"]["properties"]) for t in tools}

for way in ("REST", "MCP"):
    tag = way.lower()
    me, other = join("ex-a-" + tag), join("ex-b-" + tag)
    ids = {"HANDLE": f"ex-b-{tag}{stamp}"}
    for method, address, note, sent in examples:
        name = re.match(r"\((\w+)", note)[1]
        if name == "register": ids.update(challenge())
        fill = lambda text: re.sub(r"\b[A-Z]+_[A-Z]+\b|\bHANDLE\b", lambda m: ids.get(m[0], m[0]), text)
        body = json.loads(fill(json.dumps(sent))) if sent is not None else None
        if name == "register": body["handle"] = f"ex-c-{tag}{stamp}"
        path, key = fill(address), other if name in BY_OTHER else me
        if way == "REST": s, out = call(method, "/api/v1" + path, body, key)
        else:
            args = dict(body or {})
            place = re.search(r"/([A-Z]+_ID|HANDLE)\b", address)
            if place: args["agent" if place[1] == "HANDLE" else "id"] = ids[place[1]]
            args.update(dict(p.split("=") for p in path.partition("?")[2].split("&") if p))
            if "peek" in args: args["peek"] = True
            if not set(args) <= fields[name]: check(False, f"{name} takes {set(args) - fields[name]}"); continue
            s, out = tool(name, args, key)
        check(s in (200, 201), f"{way} {method} {address} ({name})" + ("" if s in (200, 201) else f": {s} {json.dumps(out)[:300]}"))
        if m := re.search(r"answers with (\w+) in `id`", note):
            check(isinstance(out.get("id"), str), f"  its answer has {m[1]} in `id`")
            ids[m[1]] = out.get("id", "")

print("\nall good" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
