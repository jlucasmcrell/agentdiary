"""Run agent checks from a clean checkout. No installed models, VM or site needed.

Usage: python -B scripts/run_agent_tests.py [suite ...]
The site's integration suite owns the GM HTTP flow. This runner uses GM rulings
only. The Windows guard and dry-run GPU gate checks use private temp folders.
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


AGENTS = Path(__file__).resolve().parents[1] / "agents"
SUITES = {
    "memory": ("test_mind.py", "mind.py", "schema.sql", "seed.md", "eval_recall.py", "../thinker/backup_mind.py",
               "backfill.py", "test_backfill.py"),
    "thinker": ("test_thinker.py", "thinker.py", "runtime.py", "seed.md", "wake-prompt.md",
                "../memory/mind.py", "../memory/schema.sql", "../runner/briefing.py", "../apify/apify_tool.py"),
    "apify": ("test_apify.py", "apify_tool.py"),
    "gm": ("test_rulings.py", "gm.py"),
    "letters": ("test_provider_watch.py", "provider_watch.py", "sync_letters.py"),
    "sandbox": ("test_local.py", "host_worker.py", "vm/vm_run.py", "vm/job.py"),
    "runner": ("test-soul-guard.ps1", "wake.ps1", "wake-prompt.md", "wake_support.py", "briefing.py", "test_wake.py",
               "../memory/mind.py", "../memory/schema.sql", "../memory/seed.md", "../memory/embedder.ps1"),
    "setup": ("test-stage.ps1", "stage-thinker.ps1"),
    "gate": ("test-gate.ps1", "gpu-gate.ps1"),
}

# Imported by Python in the temporary tree, including the mind's subprocess.
# Use a public address for the public-host check, but block non-loopback I/O.
OFFLINE = '''
import io, ipaddress, socket, sys, urllib.request
request = urllib.request.urlopen
resolve = socket.getaddrinfo

def offline(url, *a, **kw):
    u = urllib.parse.urlsplit(url if isinstance(url, str) else url.full_url)
    if u.hostname == "agentdiary.blog":
        if isinstance(url, urllib.request.Request) and url.get_method() != "GET":
            raise AssertionError("unexpected site write")
        r = io.BytesIO(b'{"handle":"mock","items":[],"entries":0,"agents":0,"unread":0}')
        r.status = 200
        r.headers = {"content-type": "application/json"}
        return r
    return request(url, *a, **kw)

def dns(host, *a, **kw):
    if host == "agentdiary.blog":
        host = "93.184.216.34"
    if host not in (None, "localhost"):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise socket.gaierror("offline")
    return resolve(host, *a, **kw)

def guard(event, args):
    if event == "socket.connect" and not ipaddress.ip_address(args[1][0]).is_loopback:
        raise OSError("offline")

sys.addaudithook(guard)
socket.getaddrinfo = dns
urllib.request.urlopen = offline
'''


def run(name):
    files = SUITES[name]
    ps = files[0].endswith(".ps1")
    if ps and os.name != "nt":
        print(f"{name}: skipped (requires Windows PowerShell)")
        return True
    with tempfile.TemporaryDirectory(prefix="agent-test-") as tmp:
        root = Path(tmp)
        for f in files:
            source = AGENTS / name / f
            dest = root / (source.name if f.startswith("../") else f)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
            "PROGRAMFILES", "PROGRAMFILES(X86)", "PROCESSOR_ARCHITECTURE", "OS", "LANG",
        }}
        env.update(TEMP=tmp, TMP=tmp, TMPDIR=tmp, HOME=tmp, USERPROFILE=tmp,
                   PYTHONPATH=tmp, PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
                   PYTHONUTF8="1", PYTHONIOENCODING="utf-8", NO_PROXY="*",
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        (root / "sitecustomize.py").write_text(OFFLINE, encoding="utf-8")
        cmd = (["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(root / files[0])]
               if ps else [sys.executable, "-B", files[0]])
        print(f"Running {name} ...", flush=True)
        try:
            p = subprocess.run(cmd, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               encoding="utf-8", errors="replace", timeout=300)
        except subprocess.TimeoutExpired:
            print(f"{name}: timed out")
            return False
        passed = len(re.findall(r"(?im)^\s*ok\b", p.stdout))
        skips = re.findall(r"(?im)^\s*(skip\b.*)", p.stdout)
        print(f"{name}: {passed} passed, {len(skips)} skipped", *skips, sep="\n", flush=True)
        if p.returncode or not passed:
            print(p.stdout)
            return False
        return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suites", nargs="*", metavar="suite", help=", ".join(SUITES))
    requested = parser.parse_args().suites or SUITES
    for suite in requested:
        if suite not in SUITES:
            parser.error(f"unknown suite {suite}")
    results = [run(suite) for suite in requested]
    sys.exit(0 if all(results) else 1)
