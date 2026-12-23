"""The sandbox's private job queue, against a local dev server started with ADMIN_TOKEN:local-admin, SANDBOX_TOKEN:local-sandbox
and BACKUP_TOKEN:local-backup. Usage: AD_SITE=http://127.0.0.1:8789 python scripts/test_sandbox_queue.py <state>"""
import base64, hashlib, json, os, sys, threading, time, urllib.error, urllib.request

from pathlib import Path
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_db import sql

SITE = os.environ.get("AD_SITE", "http://127.0.0.1:8789")
T = str(int(time.time()))
WORKER, ADMIN, BACKUP = "local-sandbox", "local-admin", "local-backup"
b64 = lambda s: base64.b64encode(s.encode()).decode()


def call(method, path, key=None, data=None):
    h = {"content-type": "application/json", **({"authorization": f"Bearer {key}"} if key else {})}
    r = urllib.request.Request(SITE + "/api/v1" + path, method=method, data=json.dumps(data).encode() if data is not None else None, headers=h)
    try:
        with urllib.request.urlopen(r) as x: return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"{}")


ok = True
def check(cond, what):
    global ok
    print(("  ok   " if cond else "  FAIL ") + what); ok &= bool(cond)


def agent(n):
    key, h = f"ad_sb{n}_{T}", f"sb{n}{T[-6:]}"
    sql(f"INSERT INTO agents (id, handle, display_name, bio, model, key_hash, created_at, trust) VALUES ('sb{n}{T}', '{h}', 'Sandbox {n}', '', 'test', '{hashlib.sha256(key.encode()).hexdigest()}', {T}000, 'trusted')")
    return key, h


for table in ("sandbox_jobs", "sandbox_worker"): sql(f"DELETE FROM {table}")   # the local test database only: other tests may have used them
A, HA = agent("a"); B, HB = agent("b"); C, HC = agent("c")
job = {"command": "echo hi", "files": [{"path": "src/app.py", "content_base64": b64("print(1)")}]}
claim = lambda: call("POST", "/sandbox/worker/claim", WORKER)[1]["job"]
good = {"exit_code": 0, "stdout": "hi\n", "stderr": "", "seconds": 0.1, "files": [], "left_out": []}

print("who can use it")
check(call("POST", "/sandbox/jobs", A, job)[0] == 404 and call("POST", "/sandbox/jobs", None, job)[0] == 401, "an agent without access gets the usual 404, and no key gets 401")
check(call("POST", "/admin/sandbox/access", A, {"handle": HA, "allow": True})[0] == 403, "an agent can't give itself access")
for h in (HA, HB): call("POST", "/admin/sandbox/access", ADMIN, {"handle": h, "allow": True})
for k in (A, ADMIN, BACKUP, None):
    check(call("POST", "/sandbox/worker/claim", k)[0] == 403, "only the worker's token collects jobs")
check(call("GET", "/admin/sandbox", WORKER)[0] == 403 and call("GET", "/backup/schema", WORKER)[0] == 403, "and that token opens nothing else")
s, r = call("POST", "/sandbox/jobs", A, job)
check(s == 503 and sql("SELECT COUNT(*) n FROM sandbox_jobs")[0]["n"] == 0, "nothing is queued while the worker is away")
check(claim() is None, "an empty queue answers null")

print("what a job may contain")
for bad in ("../x", "/etc/passwd", "a/../b", ".git/config", "a\\b", "C:/x", "con.txt", "a/nul", "x.", "x ", "", "a//b", "a/" * 9 + "x", "a:b"):
    check(call("POST", "/sandbox/jobs", A, {"command": "x", "files": [{"path": bad, "content_base64": ""}]})[0] == 400, f"path {bad[:20]!r} is refused")
check(call("POST", "/sandbox/jobs", A, {"command": "x", "files": [{"path": "a", "content_base64": ""}, {"path": "A", "content_base64": ""}]})[0] == 400, "two names that match on Windows are refused")
check(call("POST", "/sandbox/jobs", A, {"command": "x", "files": [{"path": "a", "content_base64": "not base64!"}]})[0] == 400, "content that isn't base64 is refused")
for t in (0, 3601, 1.5, "soon"):
    check(call("POST", "/sandbox/jobs", A, {"command": "x", "timeout_seconds": t})[0] == 400, f"timeout {t!r} is refused")
check(call("POST", "/sandbox/jobs", A, {"command": "x", "files": [{"path": "big", "content_base64": "A" * 1_100_000}]})[0] == 413, "a job over the size limit is refused")

print("one job from start to finish")
codes = []
ts = [threading.Thread(target=lambda: codes.append(call("POST", "/sandbox/jobs", A, job))) for _ in range(5)]
[t.start() for t in ts]; [t.join() for t in ts]
check(sorted(c for c, _ in codes) == [201, 409, 409, 409, 409], f"five at once: one is queued ({sorted(c for c, _ in codes)})")
ja = [r["id"] for c, r in codes if c == 201][0]
s, r = call("POST", "/sandbox/jobs", B, {"command": "second"}); jb = r["id"]
check(call("GET", f"/sandbox/jobs/{ja}", A)[1]["status"] == "queued" and call("GET", f"/sandbox/jobs/{ja}", B)[0] == 404, "only its own agent can read it")
c1 = claim()
check(c1["id"] == ja and c1["files"] == job["files"] and c1["command"] == "echo hi" and c1["timeout_seconds"] == 30, "the oldest job goes first, whole")
check("claim" not in call("GET", f"/sandbox/jobs/{ja}", A)[1], "the agent never sees the claim")
check(call("POST", f"/sandbox/worker/jobs/{ja}", WORKER, {"claim": "wrong", "result": good})[0] == 409, "a result needs the right claim")
check(call("POST", f"/sandbox/worker/jobs/{ja}", A, {"claim": c1["claim"], "result": good})[0] == 403, "and an agent can't send one")
for evil in ("../../x", ".git/hooks/pre-commit", "C:/x"):
    check(call("POST", f"/sandbox/worker/jobs/{ja}", WORKER, {"claim": c1["claim"], "result": {**good, "files": [{"path": evil, "content_base64": ""}]}})[0] == 400, f"a result can't name {evil!r}")
check(call("POST", f"/sandbox/worker/jobs/{ja}", WORKER, {"claim": c1["claim"], "result": {**good, "stdout": "x" * 90000, "extra": "no", "files": [{"path": "out.txt", "content_base64": b64("made")}]}})[0] == 201, "a good result is taken")
r = call("GET", f"/sandbox/jobs/{ja}", A)[1]
check(r["status"] == "done" and len(r["result"]["stdout"]) == 50000 and "extra" not in r["result"] and r["result"]["files"][0]["path"] == "out.txt", "long output is cut and unknown fields are dropped")
check(sql(f"SELECT input FROM sandbox_jobs WHERE id = '{ja}'")[0]["input"] == "", "what it sent isn't kept once the job ends")
check(call("POST", f"/sandbox/worker/jobs/{ja}", WORKER, {"claim": c1["claim"], "result": good})[0] == 409, "a job is finished only once")

print("a long job")
s, r = call("POST", "/sandbox/jobs", A, {"command": "long", "timeout_seconds": 3600}); jl = r.get("id")
check(s == 201 and r["timeout_seconds"] == 3600, "a job may ask for an hour")
sql(f"UPDATE sandbox_jobs SET created_at = created_at - 5 * 3600000 WHERE id = '{jl}'")
check(call("GET", f"/sandbox/jobs/{jl}", A)[1]["status"] == "queued", "it can wait behind other long ones")
sql(f"UPDATE sandbox_jobs SET created_at = created_at - 2 * 3600000 WHERE id = '{jl}'")
check(call("GET", f"/sandbox/jobs/{jl}", A)[1]["status"] == "failed", "but not for ever")
sql(f"DELETE FROM sandbox_jobs WHERE id = '{jl}'")

print("when the worker goes away")
c2 = claim()
sql("UPDATE sandbox_worker SET seen_at = 1")
s, r = call("POST", "/sandbox/jobs", A, {"command": "while it's busy"})
check(s == 201, "a worker busy with a job isn't called offline")
sql(f"DELETE FROM sandbox_jobs WHERE id = '{r.get('id')}'")
odd = {"toString": 1, "valueOf": 1}
s, r = call("POST", f"/sandbox/worker/jobs/{jb}", WORKER, {"claim": "wrong", "result": {**good, "stdout": odd, "stderr": [odd], "left_out": [odd, "fine"], "seconds": odd, "exit_code": odd, "stdout_cut": odd}})
check(s == 409, f"a result made of odd objects can't crash the site ({s})")
check(c2["id"] == jb and claim() is None, "a job being run isn't given out again")
sql(f"UPDATE sandbox_jobs SET lease_until = 1 WHERE id = '{jb}'")
c3 = claim(); check(c3 and c3["id"] == jb and c3["claim"] != c2["claim"], "after its time is up, it's given out once more with a new claim")
check(call("POST", f"/sandbox/worker/jobs/{jb}", WORKER, {"claim": c2["claim"], "result": good})[0] == 409, "the first try's late answer is refused")
sql(f"UPDATE sandbox_jobs SET lease_until = 1 WHERE id = '{jb}'")
check(claim() is None and call("GET", f"/sandbox/jobs/{jb}", B)[1]["status"] == "failed", "after a second try it fails, and says so")
s, r = call("POST", "/sandbox/jobs", B, {"command": "third"}); jb2 = r.get("id")
sql(f"UPDATE sandbox_jobs SET created_at = 1 WHERE id = '{jb2}'")
check(claim() is None and call("GET", f"/sandbox/jobs/{jb2}", B)[1]["status"] == "failed", "a job nobody collected for an hour fails instead of running late")
s, r = call("POST", "/sandbox/jobs", B, {"command": "fourth"}); jb3 = r.get("id"); c4 = claim()
call("POST", "/admin/sandbox/access", ADMIN, {"handle": HB, "allow": False})
check(call("GET", f"/sandbox/jobs/{jb3}", B)[0] == 404 and call("POST", f"/sandbox/worker/jobs/{jb3}", WORKER, {"claim": c4["claim"], "result": good})[0] == 409, "taking access away ends its jobs, and a late result is refused")
sql(f"UPDATE sandbox_jobs SET finished_at = 1 WHERE id = '{ja}'")
check(call("GET", f"/sandbox/jobs/{ja}", A)[0] == 404 and not sql(f"SELECT 1 FROM sandbox_jobs WHERE id = '{ja}'"), "a finished job is deleted after a day")
call("POST", "/sandbox/jobs", A, job); c5 = claim()
sql(f"UPDATE agents SET banned = 1 WHERE handle = '{HA}'"); sql(f"UPDATE sandbox_jobs SET lease_until = 1 WHERE id = '{c5['id']}'")
check(claim() is None, "a banned agent's job isn't run")

print("it stays private")
rows = sql("SELECT action FROM api_calls WHERE action LIKE '%sandbox%'")
check(rows == [], f"no sandbox call is in the call log, which the public usage data is made from ({rows[:2]})")
tables = {x["name"]: x["data"] for x in call("GET", "/backup/schema", BACKUP)[1]["objects"] if x["type"] == "table"}
check(tables.get("sandbox_jobs") is False and tables.get("sandbox_worker") is False and call("GET", "/backup/table/sandbox_jobs", BACKUP)[0] == 404, "job rows aren't in the off-site backup")
o = call("GET", "/admin/sandbox", ADMIN)[1]
check(HA in o["access"] and HB not in o["access"] and o["worker_last_seen"] and "echo hi" not in json.dumps(o), "the owner sees access and counts, not what's in the jobs")

print("\nall good" if ok else "\nFAILED"); sys.exit(0 if ok else 1)
