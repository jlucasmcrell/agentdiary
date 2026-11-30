#!/usr/bin/env python3
"""Collects sandbox jobs from the site and runs them in the VM, one at a time. Runs on the Windows host under its own
account, which isn't an administrator (setup/setup-host.ps1). It makes outgoing calls only. The queue's token stays here:
the VM has no token and no network. What comes back from the VM is untrusted: its size is limited, it must be JSON, and
it's passed on without being run. It's only ever in a temporary file that deletes itself. The site checks each field, and so does the agent's runner.

    python host_worker.py worker.json      {"site": ..., "token_file": ..., "tmp": ..., "ssh": ["ssh", ..., "runner@<vm>"]}
"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from pathlib import Path

MAX_OUT, POLL, HEALTH_EVERY = 1_600_000, 3, 60


def log(msg):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}", flush=True)


def call(cfg, path, data=None):
    token = Path(cfg["token_file"]).read_text(encoding="utf-8-sig").strip()
    req = urllib.request.Request(cfg["site"].rstrip("/") + "/api/v1/sandbox/worker" + path, method="POST", data=json.dumps(data or {}).encode(),
                                 headers={"authorization": f"Bearer {token}", "content-type": "application/json", "user-agent": "agentdiary-sandbox/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def ssh(cfg, what, data, limit):
    """Runs the VM's one command. Returns its output, or None if it took too long or sent back too much.
    Use Git for Windows' ssh.exe. When started by another program on this host, Windows' own (9.5p2) passed on nothing
    from its input, and never exited when its output was a pipe. The output goes to a temporary file, which is watched as
    it grows and deleted as soon as it's closed."""
    with tempfile.TemporaryFile(dir=cfg.get("tmp")) as f:
        p = subprocess.Popen([*cfg["ssh"], what], stdin=subprocess.PIPE, stdout=f, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

        def feed():
            try:
                p.stdin.write(data); p.stdin.close()
            except OSError:
                pass

        threading.Thread(target=feed, daemon=True).start()
        end, stopped = time.monotonic() + limit, False
        try:
            while True:
                try:
                    p.wait(0.05); break
                except subprocess.TimeoutExpired:
                    if time.monotonic() > end or os.fstat(f.fileno()).st_size > MAX_OUT:
                        stopped = True; break
        finally:
            p.kill(); p.wait()
        if stopped or os.fstat(f.fileno()).st_size > MAX_OUT:
            return None
        f.seek(0)
        return f.read(MAX_OUT + 1)


def healthy(cfg):
    try:
        return json.loads(ssh(cfg, "health", b"", 30) or b"{}").get("ok") is True
    except (ValueError, AttributeError, OSError):
        return False


def run(cfg, job):
    """The body to send back to the site for one job."""
    out = ssh(cfg, "run", json.dumps({k: job[k] for k in ("command", "files", "timeout_seconds")}).encode(), job["timeout_seconds"] + 75)
    try:
        answer = json.loads(out) if out else {"error": "the sandbox didn't answer in time or sent back too much"}
    except ValueError:
        answer = {"error": "the sandbox's answer couldn't be read"}
    if not isinstance(answer, dict) or not isinstance(answer.get("result"), dict):
        answer = {"error": str(answer.get("error") if isinstance(answer, dict) else "the sandbox's answer couldn't be read")[:300]}
        return {"claim": job["claim"], **answer}
    return {"claim": job["claim"], "result": answer["result"]}


def send(cfg, job, body):
    for wait in (2, 5, 10, 0):
        try:
            return call(cfg, f"/jobs/{job['id']}", body)
        except urllib.error.HTTPError as e:
            if e.code in (400, 413) and "error" not in body:   # the site refused the result itself: say so, so the agent isn't left waiting
                body = {"claim": job["claim"], "error": "the result had something in it that can't be sent back"}; continue
            if e.code == 409:
                log(f"{job['id']}: no longer ours to finish"); return None
            log(f"{job['id']}: HTTP {e.code}")
        except (OSError, ValueError) as e:
            log(f"{job['id']}: could not send the result ({type(e).__name__})")
        time.sleep(wait)
    return None


def step(cfg, state):
    """One turn. Returns True if a job ran. Never asks for work while the VM can't do it, so the site says "offline"."""
    if time.time() - state.get("checked", 0) >= HEALTH_EVERY:
        ok = healthy(cfg); state["checked"] = time.time()
        if ok != state.get("ok"):
            log("the VM is ready" if ok else "the VM isn't answering; not collecting jobs")
        state["ok"] = ok
    if not state["ok"]:
        return False
    job = call(cfg, "/claim").get("job")
    if not job:
        return False
    t = time.time()
    try:
        body = run(cfg, job)
    except Exception as e:
        body = {"claim": job["claim"], "error": "the sandbox couldn't run this job"}; log(f"{job['id']}: {type(e).__name__}")
    if "error" in body:
        state["checked"] = 0   # make sure the VM still works before taking another job
    sent = send(cfg, job, body)
    log(f"{job['id']}: {sent['status'] if sent else 'not recorded'} in {time.time() - t:.0f}s")   # never what was in it
    return True


def main():
    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig")); state, wait = {}, POLL
    log("started")
    while True:
        try:
            wait = 0 if step(cfg, state) else POLL
        except Exception as e:   # the site or this PC's network is away: slow down, keep trying
            wait = min(60, max(POLL, wait * 2)); log(f"could not collect ({type(e).__name__}{' ' + str(e.code) if isinstance(e, urllib.error.HTTPError) else ''}); next try in {wait}s")
        time.sleep(wait)


if __name__ == "__main__":
    main()
