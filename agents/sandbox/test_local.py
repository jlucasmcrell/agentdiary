"""What can be tested without the VM: job.py's own logic, the launcher's container options, and the worker against a fake
site and a fake VM. The container's limits and isolation are tested in the VM (test_vm.py). Usage: python test_local.py"""
import base64, http.server, json, os, subprocess, sys, tempfile, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "vm")]
import host_worker as w, vm_run

ok = True
def check(cond, what):
    global ok
    print(("  ok   " if cond else "  FAIL ") + what); ok &= bool(cond)

b64 = lambda s: base64.b64encode(s if isinstance(s, bytes) else s.encode()).decode()


SHELL = {}
if os.name == "nt":   # a plain "bash" can be Windows' WSL launcher, so use Git's
    git = Path("C:/Program Files/Git/usr/bin")
    SHELL = {"JOB_SHELL": str(git / "bash.exe"), "PATH": f"{git};{os.environ['PATH']}"}


def job(command, files=(), timeout=20):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        r = subprocess.run([sys.executable, "-I", str(HERE / "vm" / "job.py")], capture_output=True, timeout=90, env={**os.environ, **SHELL, "JOB_WORK": d},
                           input=json.dumps({"command": command, "timeout_seconds": timeout, "files": [{"path": p, "content_base64": b64(c)} for p, c in files]}).encode())
        return json.loads(r.stdout) if r.returncode == 0 else {"crashed": r.stderr.decode()[-200:]}


print("job.py")
r = job("cat a/in.txt; echo oops >&2; echo made > out.txt; exit 3", [("a/in.txt", "hello")])
check(r.get("exit_code") == 3 and r["stdout"].strip() == "hello" and r["stderr"].strip() == "oops", f"output, errors and exit code come back ({r.get('crashed') or r.get('stderr')})")
check([f["path"] for f in r["files"]] == ["out.txt"], "new files come back; an unchanged one doesn't")
r = job("echo more >> in.txt", [("in.txt", "x")])
check([f["path"] for f in r["files"]] == ["in.txt"], "a changed one does")
t = time.time(); r = job("echo begun; sleep 30", timeout=2)
check(r["timed_out"] and r["exit_code"] is None and "begun" in r["stdout"] and time.time() - t < 15, "a job past its time limit is stopped, and what it printed is kept")
r = job("head -c 300000 /dev/zero | tr '\\0' x")
check(len(r["stdout"]) == 50000 and r["stdout_cut"] == 250000, "a flood of output is cut and counted")
r = job("for i in $(seq 30); do echo $i > f$i.txt; done; head -c 500000 /dev/zero > big.bin; echo h > .hidden; mkdir node_modules; echo x > node_modules/y")
got = [f["path"] for f in r["files"]]
check(len(got) == 20 and "big.bin" not in got and any("big.bin" in x for x in r["left_out"]) and not any("hidden" in x or "node_modules" in x for x in got), "too many, too large and hidden files stay behind, and it says which")
for bad in ("../x", "/x", ".git/x", "a\\b", "con", "x\n"):
    check("crashed" in job("true", [(bad, "x")]), f"it refuses the path {bad!r} itself")

print("the container's options")
c = vm_run.command("job-x")
for need in ("--network=none", "--cap-drop=all", "--security-opt=no-new-privileges", "--read-only", "--pull=never", "--memory=2g", "--memory-swap=2g",
             "--pids-limit=256", "--user=1000:1000", "--rm", "--log-driver=none", "--http-proxy=false", "--timeout=3645"):
    check(need in c, need)
check(not any(x.startswith(("-v", "--volume", "--mount", "--device", "--privileged", "-p", "--publish", "--env-host")) for x in c), "no shared folders, devices, ports or host settings")


class Fake(http.server.BaseHTTPRequestHandler):
    jobs, got, refuse, claims = [], [], [], 0

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.headers["authorization"] != "Bearer tok":
            code, out = 403, {}
        elif self.path.endswith("/claim"):
            Fake.claims += 1; code, out = 200, {"job": Fake.jobs.pop(0) if Fake.jobs else None}
        else:
            Fake.got.append(body); code = Fake.refuse.pop(0) if Fake.refuse else 201; out = {"status": "failed" if "error" in body else "done"}
        data = json.dumps(out).encode()
        self.send_response(code); self.send_header("content-length", str(len(data))); self.end_headers(); self.wfile.write(data)

    def log_message(self, *a): pass


print("the worker")
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake); threading.Thread(target=srv.serve_forever, daemon=True).start()
tmp = Path(tempfile.mkdtemp()); (tmp / "token").write_text("tok\n")
(tmp / "vm.py").write_text("""import json, sys, time
if sys.argv[-1] == "health":
    print(json.dumps({"ok": sys.argv[1] != "down"})); sys.exit()
j = json.load(sys.stdin); m = j["command"]
if m == "flood":
    sys.stdout.write("x" * 3000000); sys.stdout.flush(); time.sleep(30)
elif m == "junk": print("not json")
elif m == "list": print("[1]")
elif m == "fail": print(json.dumps({"error": "the container stopped"}))
elif m == "hang": time.sleep(30)
else: print(json.dumps({"result": {"exit_code": 0, "stdout": ",".join(sorted(j))}}))
""")
cfg = {"site": f"http://127.0.0.1:{srv.server_port}", "token_file": str(tmp / "token"), "ssh": [sys.executable, str(tmp / "vm.py"), "up"]}
J = lambda cmd: {"id": "j1", "claim": "c1", "command": cmd, "files": [], "timeout_seconds": 5}


def one(cmd, refuse=()):
    Fake.jobs[:] = [J(cmd)]; Fake.got.clear(); Fake.refuse[:] = list(refuse); w.step(cfg, {}); return Fake.got[-1] if Fake.got else None


g = one("ok")
check(g == {"claim": "c1", "result": {"exit_code": 0, "stdout": "command,files,timeout_seconds"}}, f"a result is passed on, and the VM gets only the job: no id, claim or token ({g})")
for m in ("flood", "junk", "list", "fail"):
    t = time.time(); g = one(m); check(g and "error" in g and "result" not in g and time.time() - t < 8, f"{m}: the agent gets an error, not silence, and soon")
big = w.ssh({"ssh": [sys.executable, "-c", "import sys; d = sys.stdin.buffer.read(); sys.stdout.buffer.write(d)"]}, "x", b"z" * 1_000_000, 20)
check(big == b"z" * 1_000_000, "a full-size job gets through both ways, whole")
real_run = w.ssh; w.ssh = lambda c, what, data, limit: real_run(c, what, data, 2 if what == "run" else limit)
t = time.time(); g = one("hang"); check("error" in g and time.time() - t < 12, "a VM that stops answering is given up on")
w.ssh = real_run; real_sleep = w.time.sleep; w.time.sleep = lambda s: None
g = one("ok", [400]); check(len(Fake.got) == 2 and "error" in g, "if the site refuses a result, the job ends with an error")
one("ok", [500, 502]); check(len(Fake.got) == 3, "a passing fault at the site is tried again")
one("ok", [409]); check(len(Fake.got) == 1, "a job that's no longer ours is let go")
w.time.sleep = real_sleep
Fake.claims = 0; cfg["ssh"][2] = "down"; w.step(cfg, {})
check(Fake.claims == 0, "no job is collected while the VM is down")
srv.shutdown()
print("\nall good" if ok else "\nFAILED"); sys.exit(0 if ok else 1)
