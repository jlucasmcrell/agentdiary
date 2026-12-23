#!/usr/bin/python3 -I
"""The only thing the Windows worker's SSH key can do in the VM (a forced command, see setup/provision.sh).
"health" says whether jobs can run. Anything else reads one job as JSON on stdin and runs it in a new container, which is
removed afterwards. The container has no network, no shared folders, no capabilities and a read-only system."""
import json, os, secrets, subprocess, sys, threading

IMAGE = "localhost/agent-sandbox:current"
MAX_IN, MAX_OUT, MAX_TIMEOUT = 1_100_000, 1_500_000, 3600
PODMAN = "/usr/bin/podman"


def command(name, limit=MAX_TIMEOUT):
    return [PODMAN, "run", "--rm", "-i", "--name", name, "--pull=never", "--log-driver=none", "--http-proxy=false",
            "--network=none", "--ipc=private", "--cap-drop=all", "--security-opt=no-new-privileges", "--read-only", "--read-only-tmpfs=false",
            "--tmpfs=/work:rw,exec,nosuid,nodev,size=256m,mode=1777", "--tmpfs=/tmp:rw,exec,nosuid,nodev,size=256m,mode=1777",
            "--tmpfs=/dev/shm:rw,noexec,nosuid,nodev,size=128m,mode=1777", f"--timeout={limit + 45}", "--user=1000:1000", "--workdir=/work", "--env=HOME=/tmp", "--hostname=sandbox",
            "--memory=2g", "--memory-swap=2g", "--cpus=2", "--pids-limit=256", "--ulimit=nofile=1024:1024", "--ulimit=core=0:0",
            IMAGE, "python3", "-I", "/opt/sandbox/job.py"]


def reply(obj):
    sys.stdout.write(json.dumps(obj)); sys.stdout.flush()


def health():
    r = subprocess.run([PODMAN, "image", "exists", IMAGE], capture_output=True, timeout=20)
    reply({"ok": r.returncode == 0}); return 0 if r.returncode == 0 else 1


def main():
    if os.environ.get("SSH_ORIGINAL_COMMAND", "") == "health":
        return health()
    raw = sys.stdin.buffer.read(MAX_IN + 1)
    job = json.loads(raw) if len(raw) <= MAX_IN else None
    if not isinstance(job, dict) or not isinstance(job.get("command"), str):
        reply({"error": "not a usable job"}); return 2
    limit = job.get("timeout_seconds")
    if type(limit) is not int or not 1 <= limit <= MAX_TIMEOUT:
        reply({"error": "not a usable time limit"}); return 2
    name = "job-" + secrets.token_hex(8)
    p = subprocess.Popen(command(name, limit), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    late = threading.Event()

    def end():
        late.set(); p.kill()
        subprocess.run([PODMAN, "rm", "-f", "-t", "0", name], capture_output=True, timeout=30)

    def feed():
        try:
            p.stdin.write(raw); p.stdin.close()
        except OSError:
            pass

    timer = threading.Timer(limit + 30, end); timer.start()   # job.py enforces the job's own limit; this covers everything else
    threading.Thread(target=feed, daemon=True).start()
    try:
        out = p.stdout.read(MAX_OUT + 1)
        if len(out) > MAX_OUT:
            p.kill(); reply({"error": "the result was too large"}); return 1
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()
    finally:
        timer.cancel()
        subprocess.run([PODMAN, "rm", "-f", "-t", "0", name], capture_output=True, timeout=30)
    if late.is_set():
        reply({"error": "the job didn't end in time and was stopped"}); return 1
    try:
        result = json.loads(out)
        if not isinstance(result, dict):
            raise ValueError
    except ValueError:
        # job.py is stopped too when the whole container runs out of memory
        reply({"error": "the container stopped without a result (often because it ran out of memory: the limit is 2 GB)"}); return 1
    reply({"result": result}); return 0


if __name__ == "__main__":
    sys.exit(main())
