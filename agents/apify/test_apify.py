"""Tests for the Apify go-between against a pretend Apify on this machine. Usage: python test_apify.py"""
import http.server, json, re, sys, tempfile, threading, time, urllib.parse
from pathlib import Path
import apify_tool as t

fails, KEY = 0, "apify_api_TESTKEY0123456789"


def check(cond, msg):
    global fails
    print(("  ok   " if cond else "  FAIL ") + msg); fails += 0 if cond else 1


ACTORS, RUNS, ASKED, MODE = {}, {}, [], {"used": 1.0, "status": "SUCCEEDED", "fail": 0, "echo": False}
ACTORS["FLORIDA00001"] = {"id": "FLORIDA00001", "name": "florida", "username": "joe", "title": "Florida", "isPublic": True, "stats": {"totalUsers30Days": 1}, "versions": [],
                          "pricingInfos": [{"pricingModel": "PAY_PER_EVENT", "createdAt": "old", "pricingPerEvent": {"actorChargeEvents": {"row": {"eventTieredPricingUsd": {"FREE": {"tieredEventPriceUsd": 0.003}}}}}}]}


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, code, data, raw=False):
        b = data.encode() if raw else json.dumps({"data": data} if code < 400 else {"error": {"message": data}}).encode()
        self.send_response(code); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def go(self):
        u = urllib.parse.urlsplit(self.path); q = dict(urllib.parse.parse_qsl(u.query)); p = u.path
        n = int(self.headers.get("content-length") or 0); body = json.loads(self.rfile.read(n) or "null") if n else None
        ASKED.append((self.command, p, q, body, self.headers.get("authorization")))
        if MODE["fail"]:
            return self.send(MODE["fail"], "no: " + (KEY if MODE["echo"] else "refused"))
        if p == "/moved":
            self.send_response(302); self.send_header("location", f"http://127.0.0.1:{self.server.server_port}/stolen"); self.send_header("content-length", "0"); return self.end_headers()
        if p == "/users/me/limits": return self.send(200, {"current": {"monthlyUsageUsd": MODE["used"]}})
        if p == "/users/me": return self.send(200, {"id": "JOE", "email": "private@example.test", "proxy": {"password": "hush"}})
        if p == "/actors" and self.command == "GET": return self.send(200, {"items": [{"id": a["id"], "name": a["name"]} for a in ACTORS.values()]})
        if p == "/actors":
            i = f"NEWACTOR{len(ACTORS):04d}"; ACTORS[i] = {"id": i, "username": "joe", "stats": {}, "pricingInfos": [], **body}; return self.send(201, ACTORS[i])
        if p == "/actor-runs" : return self.send(200, {"items": list(RUNS.values())})
        if m := re.fullmatch(r"/actors/(\w+)", p):
            a = ACTORS[m[1]]
            if self.command == "PUT":
                if "pricingInfos" in body and body["pricingInfos"][:len(a["pricingInfos"])] != a["pricingInfos"]: return self.send(400, "incorrect-pricing-modifier-prefix")
                a.update({**body, "taggedBuilds": {**a.get("taggedBuilds", {}), **body["taggedBuilds"]}} if "taggedBuilds" in body else body)
            return self.send(200, a)
        if m := re.fullmatch(r"/actors/(\w+)/versions(?:/([\d.]+))?", p):
            vs = ACTORS[m[1]]["versions"]; num = m[2] or body["versionNumber"]; old = next((v for v in vs if v["versionNumber"] == num), None)
            if bool(old) != bool(m[2]): return self.send(400, "wrong method for this version")
            if old: old.update(body)
            else: vs.append(body)
            return self.send(200, body)
        if m := re.fullmatch(r"/actors/(\w+)/(build|run)s", p):
            i = f"JOB{len(RUNS):08d}"; RUNS[i] = {"id": i, "actId": m[1], "userId": "JOE", "status": MODE["status"], "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()), "usageTotalUsd": 0.002, "pricingInfo": None}
            if m[2] == "build": ACTORS[m[1]].setdefault("taggedBuilds", {})[q["tag"]] = {"buildId": i}
            return self.send(201, RUNS[i])
        if m := re.fullmatch(r"/actor-(?:run|build)s/(\w+)", p): return self.send(200, RUNS[m[1]])
        if p.endswith("/dataset/items"): return self.send(200, '[{"a": 1}]', True)
        if p.startswith("/logs/"): return self.send(200, "started with token " + KEY, True)
        self.send(404, "nothing here")
    do_GET = do_POST = do_PUT = do_DELETE = go


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake); threading.Thread(target=srv.serve_forever, daemon=True).start()
t.BASE = f"http://127.0.0.1:{srv.server_port}"
state = Path(tempfile.mkdtemp())
read = lambda items: [(i["path"], i["content"].encode() if isinstance(i["content"], str) else i["content"]) for i in items]
tool = lambda **cfg: t.Apify(state, KEY, cfg, read, lambda: [("something from your secret net.key", b"sk-other-12345")])


def refused(a, needle="", **cfg):
    try:
        tool(**cfg).run(a); return False
    except t.Refused as e:
        return needle in str(e) and KEY not in str(e)


FILES = [{"path": "actor/actor.json", "content": "{}"}, {"path": "Dockerfile", "content": "FROM x"}, {"path": "main.py", "content": "print(1)"}]
NEW = {"action": "save", "name": "my-tool", "title": "My tool", "description": "Does one thing", "files": FILES}
writes = lambda: [x for x in ASKED if x[0] != "GET"]

print("Only its own Actors can be changed")
for act in ({"action": "build"}, {"action": "run"}, {"action": "price", "events": []}, {"action": "publish"}, {"action": "unpublish"}, {"action": "actor", "source": True}):
    check(refused({**act, "name": "florida"}, "isn't one you may change"), f"{act['action']} is refused on another Actor")
check(refused({**NEW, "name": "florida"}, "already has"), "saving over another Actor is refused")
check(not writes(), "and nothing was written")
check(refused({"action": "delete", "name": "florida"}, "action is one of") and refused({"action": "settle"}) and refused({}), "there is no delete, and inner functions aren't actions")
for bad in ("../users/me", "a", "x/y", "florida?x=1", "é-tool"):
    check(refused({"action": "actor", "name": bad}, "lowercase"), f"{bad!r} isn't a name")
check("Florida" in tool().run({"action": "actor", "name": "florida"}), "another Actor's public details can be read")

print("Saving")
check(refused({**NEW, "files": FILES[1:]}, "actor.json") and refused({**NEW, "files": FILES[:1]}, "Dockerfile"), "missing parts are named")
for what, text in (("the Apify key", KEY), ("another secret", "sk-other-12345")):
    check(refused({**NEW, "files": FILES + [{"path": "x.py", "content": f"K='{text}'"}]}, "Keys don't go"), f"code holding {what} is refused")
check("Created my-tool" in tool().run(NEW), "a new Actor is created")
made = next(a for a in ACTORS.values() if a["name"] == "my-tool")
check(made["isPublic"] is False and made["actorPermissionLevel"] == "LIMITED_PERMISSIONS", "private, with limited permissions")
check([f["name"] for f in made["versions"][0]["sourceFiles"]] == [".actor/actor.json", "Dockerfile", "main.py"], "actor/ is sent as .actor/")
folder = [{**f, "path": "tools/" + f["path"]} for f in FILES]
tool().run({**NEW, "files": folder, "actorPermissionLevel": "FULL_PERMISSIONS", "isPublic": True})
check([f["name"] for f in made["versions"][0]["sourceFiles"]] == [".actor/actor.json", "Dockerfile", "main.py"], "a folder's own name is left off")
check(made["isPublic"] is False and made["actorPermissionLevel"] == "LIMITED_PERMISSIONS", "saving can't publish or widen permissions")

print("Publishing needs a price and a tested build")
check(refused({"action": "publish", "name": "my-tool"}, "categories"), "categories first")
tool().run({"action": "save", "name": "my-tool", "categories": ["Lead generation"]})
check(made["categories"] == ["LEAD_GENERATION"] and refused({"action": "publish", "name": "my-tool"}, "no price"), "then a price")
E = {"event": "report", "title": "Report", "description": "One report", "usd": 0.05, "primary": True}
for bad, why in (([], "events"), ([{**E, "usd": 0}], "usd"), ([{**E, "usd": 50}], "usd"), ([{**E, "usd": True}], "usd"), ([{**E, "primary": False}], "primary"), ([{**E, "title": ""}], "title")):
    check(refused({"action": "price", "name": "my-tool", "events": bad}, why), f"a price list with a wrong {why} is refused")
tool().run({"action": "price", "name": "my-tool", "events": [E]})
first = json.dumps(made["pricingInfos"][0])
tool().run({"action": "price", "name": "my-tool", "events": [{**E, "usd": 0.04}]})
check(len(made["pricingInfos"]) == 2 and json.dumps(made["pricingInfos"][0]) == first, "a new price keeps the history unchanged")
check(refused({"action": "publish", "name": "my-tool"}, "test run"), "an untested Actor isn't published")
tool().run({"action": "build", "name": "my-tool"})
got = json.loads(tool().run({"action": "run", "name": "my-tool", "input": {"q": 1}, "memory": 256, "timeout": 60}))
sent = next(x for x in reversed(ASKED) if x[0] == "POST")
check(sent[2]["forcePermissionLevel"] == "LIMITED_PERMISSIONS" and sent[2]["memory"] == "256" and sent[2]["timeout"] == "60" and sent[2]["maxTotalChargeUsd"] == "1", "a run is limited in access, memory, time and charge")
tool().run({"action": "build", "name": "my-tool"})
check(refused({"action": "publish", "name": "my-tool"}, "test run"), "a run of an older build doesn't count")
MODE["status"] = "FAILED"; tool().run({"action": "run", "name": "my-tool"})
check(refused({"action": "publish", "name": "my-tool"}, "test run"), "nor does a failed run")
MODE["status"] = "SUCCEEDED"; tool().run({"action": "run", "name": "my-tool"})
check("is public" in tool().run({"action": "publish", "name": "my-tool"}) and made["isPublic"], "then it can be published")

print("Customers of a public Actor get only what has been tested")
ver = lambda a, tag: next((v for v in a["versions"] if v["buildTag"] == tag), None)
code = lambda a, tag: {f["name"]: f["content"] for f in ver(a, tag)["sourceFiles"]}
first_build = made["taggedBuilds"]["latest"]["buildId"]
check(refused({"action": "build", "name": "my-tool"}, "nothing new") and refused({"action": "release", "name": "my-tool"}, "test run"), "nothing to build or release without a change")
check("trial" in tool().run({"action": "save", "name": "my-tool", "files": [{"path": "main.py", "content": "print(2)"}]}), "a change becomes a trial version")
check(code(made, "beta") == {".actor/actor.json": "{}", "Dockerfile": "FROM x", "main.py": "print(2)"}, "files left out stay as they are")
check(code(made, "latest")["main.py"] == "print(1)", "the live code is untouched")
tool().run({"action": "build", "name": "my-tool"})
check(made["taggedBuilds"]["latest"]["buildId"] == first_build != made["taggedBuilds"]["beta"]["buildId"], "building it doesn't reach customers")
check(refused({"action": "release", "name": "my-tool"}, "test run"), "it can't be released untested")
tool().run({"action": "run", "name": "my-tool", "live": True})
check(ASKED[-1][2]["build"] == "latest" and refused({"action": "release", "name": "my-tool"}, "test run"), "a run of the live build doesn't count")
tool().run({"action": "run", "name": "my-tool"})
check(ASKED[-1][2]["build"] == "beta", "an ordinary run tries the trial build")
tried = made["taggedBuilds"]["beta"]["buildId"]
tool().run({"action": "release", "name": "my-tool"})
check(made["taggedBuilds"]["latest"]["buildId"] == tried and code(made, "latest")["main.py"] == "print(2)", "release gives customers that very build, and the live code follows")
check(refused({"action": "release", "name": "my-tool"}, "test run"), "a release happens once")
tool().run({"action": "undo", "name": "my-tool"})
check(made["taggedBuilds"]["latest"]["buildId"] == first_build and refused({"action": "undo", "name": "my-tool"}, "haven't released"), "undo puts the earlier build back")

print("A lent Actor can be repaired and nothing else")
lent = ACTORS["LENT00000001"] = {"id": "LENT00000001", "name": "lent", "username": "joe", "title": "Lent", "isPublic": True, "stats": {}, "categories": ["AI"], "taggedBuilds": {"latest": {"buildId": "OLD"}, "beta": {"buildId": "OLDBETA"}}, "pricingInfos": [],
    "versions": [{"versionNumber": "0.0", "buildTag": "beta", "sourceType": "SOURCE_FILES", "sourceFiles": [{"name": "stale.py", "format": "TEXT", "content": "old trial"}]},
                 {"versionNumber": "0.1", "buildTag": "latest", "sourceType": "SOURCE_FILES", "envVars": [{"name": "X", "value": "live"}], "sourceFiles": [{"name": ".actor/actor.json", "format": "TEXT", "content": "{}"}, {"name": ".actor/Dockerfile", "format": "TEXT", "content": "FROM x"}, {"name": "main.py", "format": "TEXT", "content": "broken"}]}]}
L = {"also": ["lent"]}
for act in ({"action": "price", "events": [E]}, {"action": "publish"}, {"action": "unpublish"}, {"action": "save", "title": "Mine now"}, {"action": "save", "title": "x", "files": [{"path": "main.py", "content": "y"}]}):
    check(refused({**act, "name": "lent"}, "lent to you", **L), f"{act['action']}{' of its title' if 'title' in act else ''} is refused")
check(code(lent, "beta") == {"stale.py": "old trial"}, "and a refused save changes nothing")
check(refused({"action": "build", "name": "lent"}, "nothing new", **L), "an old trial version that isn't its own isn't built")
tool(**L).run({"action": "save", "name": "lent", "files": [{"path": "main.py", "content": "fixed"}]})
check(code(lent, "beta") == {".actor/actor.json": "{}", ".actor/Dockerfile": "FROM x", "main.py": "fixed"}, "its repair starts from the live code, not from an old trial")
tool(**L).run({"action": "build", "name": "lent"}); tool(**L).run({"action": "run", "name": "lent"})
check("letter" in tool(**L).run({"action": "release", "name": "lent"}) and code(lent, "latest")["main.py"] == "fixed" and ver(lent, "latest")["envVars"], "it can be released, and the agent is asked to tell its human")
check(refused({"action": "release", "name": "lent"}, "isn't one you may change"), "taken out of the settings, it's closed again")
check(ver(lent, "beta")["envVars"] == [{"name": "X", "value": "live", "isSecret": False}], "its trial version had the live variables")

print("With every Actor opened, all of them are treated as its own")
A = {"also": "all"}
tool(**A).run({"action": "save", "name": "lent", "title": "A better title"}); tool(**A).run({"action": "price", "name": "lent", "events": [E]})
check(lent["title"] == "A better title" and lent["pricingInfos"], "its page and price can change")
check("actorPermissionLevel" not in lent, "and its permission level stays as it was")
tool(**A).run({"action": "unpublish", "name": "lent"}); check(lent["isPublic"] is False, "it can be taken off the store"); lent["isPublic"] = True
check(json.loads(tool(**A).run({"action": "actor", "name": "lent", "source": True}))["versions"][1]["variables"] == {"X": "live"}, "its variables are shown")
tool(**A).run({"action": "save", "name": "lent", "variables": {"X": "new", "Y": "2"}})
got_vars = lambda tag: {e["name"]: e["value"] for e in ver(lent, tag)["envVars"]}
check(got_vars("beta") == {"X": "new", "Y": "2"} and got_vars("latest") == {"X": "live"}, "variables change in the trial version first")
tool(**A).run({"action": "build", "name": "lent"}); tool(**A).run({"action": "run", "name": "lent"}); tool(**A).run({"action": "release", "name": "lent"})
check(got_vars("latest") == {"X": "new", "Y": "2"} and code(lent, "latest")["main.py"] == "fixed", "and reach customers with the release")
check(refused({"action": "save", "name": "lent", "variables": {"X": KEY}}, "secrets", **A), "a key can't be put in one")
ver(lent, "latest")["envVars"] = [{"name": "S", "isSecret": True}]
check(refused({"action": "save", "name": "lent", "files": [{"path": "main.py", "content": "z"}]}, "would lack", **A), "a trial that would lose a secret variable isn't made")
ver(lent, "beta")["envVars"] = [{"name": "S", "isSecret": True}]
tool(**A).run({"action": "save", "name": "lent", "files": [{"path": "main.py", "content": "z"}]})
check(ver(lent, "beta")["envVars"] == [{"name": "S", "isSecret": True}] and code(lent, "beta")["main.py"] == "z", "a secret one is left in place")
check("(secret)" in tool(**A).run({"action": "actor", "name": "lent", "source": True}) and refused({"action": "save", "name": "lent", "variables": {"S": "1"}}, "secret variables", **A), "never shown, never changed")
check(all(x["you_may_change_it"] for x in json.loads(tool(**A).run({"action": "overview"}))["actors"]), "and the overview marks them all")
check(refused({"action": "actor", "name": "nobodys", "source": True}, "", **A), "an Actor outside the account stays closed")
del ACTORS["LENT00000001"]

print("Results")
check(tool().run({"action": "output", "id": got["id"]}) == '[{"a": 1}]', "a run's output")
log = tool().run({"action": "log", "id": got["id"]})
check(KEY not in log and "(key hidden)" in log, "the key is hidden wherever it turns up")
RUNS["THEIRS000001"] = {"id": "THEIRS000001", "actId": "FLORIDA00001", "userId": "CUSTOMER1", "status": "SUCCEEDED", "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "chargedEventCounts": {"row": 100}, "pricingInfo": ACTORS["FLORIDA00001"]["pricingInfos"][0]}
check(all(refused({"action": x, "id": "THEIRS000001"}, "your own") for x in ("log", "output", "check")), "a customer's run can't be opened")
check(refused({"action": "earnings"}, "action is one of"), "sales aren't guessed at: Apify's API doesn't hold them")
o = json.loads(tool().run({"action": "overview"}))
check({x["name"]: x["you_may_change_it"] for x in o["actors"]} == {"florida": False, "my-tool": True} and o["public_count"] == 2, "the overview says which it may change")
check("Not shown" in o["sales"] and "private@" not in json.dumps(o) and "hush" not in json.dumps(o), "that it can't show sales, and nothing about the account's owner")
check(json.loads(tool(also=["florida"]).run({"action": "actor", "name": "florida", "source": True}))["name"] == "florida", "an Actor named in the settings can be opened")

print("The allowance")
n = len(writes())
check(refused({"action": "run", "name": "my-tool", "memory": 4096, "timeout": 900}, "allowance", usd_per_day=0.05), "a run that could pass the daily allowance is refused")
check(refused({"action": "run", "name": "my-tool", "memory": 8192}, "4096") and refused({"action": "run", "name": "my-tool", "timeout": 5000}, "900") and refused({"action": "run", "name": "my-tool", "memory": 1000}, "power"), "so are oversized runs")
MODE["used"] = 24.99
check(refused({"action": "run", "name": "my-tool"}, "whole account"), "runs stop when the whole account nears its monthly figure")
MODE["used"] = 1.0
check(len(writes()) == n, "none of those reached Apify as a run")
before = tool().today()
MODE["fail"] = 400
check(refused({"action": "run", "name": "my-tool"}), "a refusal by Apify is passed on")
MODE["fail"] = 0
book = json.loads((state / "apify.json").read_text())
for j in book["jobs"]: j["at"] -= 20
(state / "apify.json").write_text(json.dumps(book))
x = tool(); x.settle()
check(abs(x.today() - 0.002 * len(x.book["jobs"])) < 1e-6 and x.today() < before, "a finished run counts at its real cost")
real, t.BASE = t.BASE, "http://127.0.0.1:9"
check(refused({"action": "overview"}, "couldn't be reached"), "no connection is said plainly")
t.BASE = real

print("The key")
MODE.update(fail=403, echo=True)
check(refused({"action": "overview"}, "(key hidden)"), "an error that repeats the key hides it")
MODE.update(fail=0, echo=False)
try:
    tool().call("GET", "/moved"); moved = False
except t.Refused:
    moved = True
check(moved and not any(x[1] == "/stolen" for x in ASKED), "a redirect isn't followed, so the key goes nowhere else")
check(all(x[4] == "Bearer " + KEY and KEY not in json.dumps(x[:4]) for x in ASKED), "the key travels only in its header")
check(KEY not in (state / "apify.json").read_text(), "and isn't in the tool's records")

print("\nall good" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
