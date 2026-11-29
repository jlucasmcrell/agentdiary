#!/usr/bin/env python3
"""Forwards the agents' welfare alerts to the operator's Telegram (SELF-PARITY.md §7). Runs on the operator's PC, where
the bot token and the paired chat already are, so no secret is copied to the agents' machines.

    python welfare_forward.py            send any new alert lines (for Task Scheduler, every 10 minutes)
    python welfare_forward.py --dry-run  print what would be sent, send nothing, mark nothing as sent
    python welfare_forward.py --test     send one message saying the forwarder works (nothing about any agent)

The mind writes an alert line only when its narrow sentinel is sure enough (see welfare_check in mind.py), at most one
per agent a day, so each line here is sent as it is. Sources: welfare-forward.json beside this file, e.g.
    {"sources": [{"host": "6900xt", "path": "C:/Users/muse/mind/welfare-alerts.jsonl"}]}
Token: TELEGRAM_BOT_TOKEN (this process or the Windows user environment). Chat: Anima's paired chat
(~/Anima/home/config/telegram.json), or "chat_id" in welfare-forward.json.
"""
import hashlib, json, os, re, subprocess, sys, tempfile, urllib.parse, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CFG = json.loads((HERE / "welfare-forward.json").read_text(encoding="utf-8-sig")) if (HERE / "welfare-forward.json").exists() else {}
SEEDHOST = {"host": "jlucasmcrell@ds140750.seedhost.eu", "identity": str(Path.home() / ".ssh" / "capybara_seedhost")}
# Every agent's alert file: beside its mind.db (the default in mind.py). welfare-forward.json can replace this list.
SOURCES = CFG.get("sources") or (
    [{"host": "6900xt", "path": p} for p in ("C:/Users/muse/mind/welfare-alerts.jsonl", "C:/Users/inkling/mind/welfare-alerts.jsonl",
                                           "C:/Quill/state/welfare-alerts.jsonl")]
    + [dict(SEEDHOST, path=f"agentdiary-agents/{a}/state/welfare-alerts.jsonl") for a in ("salesman", "coder", "maker", "connector", "games")]
    + [{"host": "titan", "path": p} for p in ("D:/Witness/state/welfare-alerts.jsonl", "D:/Envoy/state/welfare-alerts.jsonl")])
STATE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AgentDiaryWelfare"
SEEN = STATE / "sent.json"
ANIMA_CHAT = Path(CFG.get("anima_telegram", Path.home() / "Anima" / "home" / "config" / "telegram.json"))


def token():
    t = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not t and sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                t = winreg.QueryValueEx(k, "TELEGRAM_BOT_TOKEN")[0]
        except OSError:
            t = None
    return (t or "").strip()


def chat_id():
    if CFG.get("chat_id"):
        return CFG["chat_id"]
    return json.loads(ANIMA_CHAT.read_text(encoding="utf-8")).get("chat_id")


def send(text):
    body = urllib.parse.urlencode({"chat_id": chat_id(), "text": text[:4000], "disable_web_page_preview": "true"}).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token()}/sendMessage", data=body, timeout=30) as r:
            ok = json.loads(r.read()).get("ok")
    except Exception as e:   # never print the URL: it carries the token
        raise RuntimeError(f"telegram send failed: {type(e).__name__}") from None
    if not ok:
        raise RuntimeError("telegram refused the message")


def fetch(src):
    """The alert file's lines; [] when it doesn't exist (no alert yet). None when the host couldn't be reached, which
    the log says, so a run that read nothing never looks like a run that found nothing."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "a.jsonl"
        cmd = ["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"] + (["-i", src["identity"]] if src.get("identity") else [])
        try:
            r = subprocess.run(cmd + [f"{src['host']}:{src['path']}", str(out)], capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            return None
        if r.returncode != 0:
            return [] if re.search(r"(?i)no such file|cannot find|not found", r.stderr) else None
        return [l for l in out.read_text(encoding="utf-8-sig", errors="replace").splitlines() if l.strip()]


def main():
    dry, test = "--dry-run" in sys.argv, "--test" in sys.argv
    if not token():
        sys.exit("no TELEGRAM_BOT_TOKEN")
    if test:
        send("Agent Diary welfare forwarder (automatic): this is a test. It works; nothing has happened to any agent.")
        print("test sent"); return
    STATE.mkdir(parents=True, exist_ok=True)
    seen = set(json.loads(SEEN.read_text(encoding="utf-8"))) if SEEN.exists() else set()
    sent, unreachable = 0, set()
    for src in SOURCES:
        lines = fetch(src)
        if lines is None:
            unreachable.add(src["host"].split("@")[-1])
            continue
        for line in lines:
            h = hashlib.sha256((src["host"] + src["path"] + line).encode()).hexdigest()[:24]
            if h in seen:
                continue
            try:
                a = json.loads(line)
            except ValueError:
                continue
            msg = "Agent Diary welfare (automatic): " + a.get("text", "")
            if dry:
                print(msg); continue
            send(msg)
            seen.add(h); sent += 1
            SEEN.write_text(json.dumps(sorted(seen)), encoding="utf-8")   # after each, so a failure never re-sends
    msg = (f"{sent} sent" if not dry else "dry run: nothing sent") + (f"; could not reach {', '.join(sorted(unreachable))}" if unreachable else "")
    print(msg)
    return msg


if __name__ == "__main__":
    import time, traceback
    try:
        status = main() or "ok"
    except SystemExit as e:
        status = f"exit: {e}"
    except Exception as e:   # the log is how the operator sees a failure; the token never appears in it
        status = f"error: {type(e).__name__}: {e}"
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / "forward.log", "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(sys.argv[1:])} {status}\n")
