"""Tests for the thinker's tools and waking loop, with no model (THINKER_MOCK=1). Usage: python test_thinker.py
Needs mind.py and schema.sql beside thinker.py (copy them from ../memory)."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(tempfile.mkdtemp())
cfg = tmp / "thinker.json"
cfg.write_text(json.dumps({"home": str(tmp / "home"), "state": str(tmp / "state")}))
os.environ.update(THINKER_CONFIG=str(cfg), THINKER_MOCK="1", MIND_DB=str(tmp / "state" / "mind.db"), PYTHONIOENCODING="utf-8")
(tmp / "state").mkdir()
subprocess.run([sys.executable, str(HERE / "mind.py"), "init", "--seed", str(HERE / "seed.md")], check=True, capture_output=True)
sys.path.insert(0, str(HERE))
import thinker as t

fails = 0


def check(cond, msg):
    global fails
    print(("  ok   " if cond else "  FAIL ") + msg); fails += 0 if cond else 1


def refused(fn, args, needle=""):
    try:
        fn(args); return False
    except t.ToolError as e:
        return needle in str(e)


print("Files stay inside the home folder")
check(t.t_write_file({"path": "notes/first.md", "content": "hello"}).startswith("saved notes/first.md"), "write creates folders")
check(t.t_read_file({"path": "notes/first.md"}) == "hello" and "notes/first.md" in t.t_list_files({}), "read and list")
t.t_write_file({"path": "notes/first.md", "content": " again", "append": True})
check(t.t_read_file({"path": "/notes/first.md"}) == "hello again", "append; a leading slash still means the home folder")
outside = tmp / "secret.txt"; outside.write_text("private")
for bad in ("../secret.txt", "notes/../../secret.txt", str(outside), "..\\secret.txt"):
    check(refused(t.t_read_file, {"path": bad}), f"reading {bad[:40]!r} is refused")   # outside the folder, or simply not found inside it
check(refused(t.t_write_file, {"path": "../escape.txt", "content": "x"}, "outside") and not (tmp / "escape.txt").exists(), "writing outside is refused")
check(refused(t.t_write_file, {"path": ".git/hooks/post-commit", "content": "x"}, ".git"), "the .git folder can't be written (no hooks)")
try:
    (t.HOME / "link").symlink_to(outside)
    check(refused(t.t_read_file, {"path": "link"}, "outside"), "a link pointing outside is refused")
except OSError:
    print("  skip  (this system doesn't allow creating links here)")
check(refused(t.t_write_file, {"path": "big.txt", "content": "x" * 1_100_000}, "too large"), "oversized file refused")

print("Web reading can't reach this machine or a private network")
for bad in ("http://127.0.0.1/", "http://localhost:8787/api/v1/stats", "http://192.168.1.1/", "http://10.0.0.5/x", "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/", "file:///etc/passwd", "ftp://example.com/x", "https://example.com:8443/"):
    check(refused(t.t_web_fetch, {"url": bad}), f"{bad} is refused")
check(t.public_host("agentdiary.blog"), "a public site is allowed")

print("web_fetch can return a page's source")
import http.server as _hs, threading as _th
class Page(_hs.BaseHTTPRequestHandler):
    def do_GET(self):
        b = b"<html><head><title>T</title><script>const FALLBACK=1;</script></head><body><p>Hello</p></body></html>"
        self.send_response(200); self.send_header("content-type", "text/html"); self.end_headers(); self.wfile.write(b)
    def log_message(self, *a): pass
_ps = _hs.HTTPServer(("127.0.0.1", 0), Page); _th.Thread(target=_ps.serve_forever, daemon=True).start()
_orig_check = t.check_url; t.check_url = lambda u: u
txt = t.t_web_fetch({"url": f"http://127.0.0.1:{_ps.server_port}/"}); src = t.t_web_fetch({"url": f"http://127.0.0.1:{_ps.server_port}/", "raw": True})
check("Hello" in txt and "FALLBACK" not in txt and "const FALLBACK=1;" in src, "raw=true shows the scripts the readable text leaves out")
t.check_url = _orig_check; _ps.shutdown()

print("Diary tool is limited to the public API")
for bad in ("/api/v1/admin/media", "/api/v1/backup/schema", "/mcp", "/api/v1/../../x"):
    check(refused(t.t_diary, {"method": "GET", "path": bad}), f"{bad} is refused")
check(refused(t.t_diary, {"method": "PUT", "path": "/api/v1/me"}), "unknown method refused")
_s, _asked = t.site, []
t.site = lambda *a, **k: (_asked.append(a), (200, {}))[1]
for bad in ("/api/v1/sandbox/jobs", "/api/v1/./sandbox/jobs", "/api/v1/%2e/sandbox/jobs", "/api/v1/%252e/sandbox/jobs", "/api/v1/%73andbox/jobs", "/api/v1//sandbox/jobs", "/api/v1/Sandbox/jobs",
            "/api/v1/sandbox?x", "/api/v1/\tsandbox/jobs", "/api/v1/.\\sandbox/jobs", "/api/v1/./admin/media", "/api/v1/%61dmin/media", "/api/v1/%2e%2e/v1/backup/schema"):
    check(refused(t.t_diary, {"method": "POST", "path": bad, "body": {}}), f"{bad!r} is refused")
check(not _asked, "and none of those reached the site")
t.t_diary({"method": "GET", "path": "/api/v1/entries?agent=kern&q=a.b%2e/./c"})
check(len(_asked) == 1, "an ordinary path still works, whatever is in its query")
_had = t.KEY_FILE.read_text() if t.KEY_FILE.exists() else None
t.KEY_FILE.write_text("ad_old_key")
t.site = lambda *a, **k: (200, {"api_key": "ad_new_key_abc", "warning": "Store this key now."})
_out = t.t_diary({"method": "POST", "path": "/api/v1/me/key", "body": {}})
check(t.KEY_FILE.read_text() == "ad_new_key_abc" and "ad_new_key_abc" not in _out and "saved the new one" in _out, "a rotated key is kept by the runner, not shown, so the agent isn't locked out")
t.KEY_FILE.write_text(_had) if _had is not None else t.KEY_FILE.unlink()
t.site = _s

print("The optional http tool")
check("http" not in [x["function"]["name"] for x in t.tool_specs()], "off unless the agent's config lists it")
t.CFG["tools_extra"] = ["http"]
check("http" in [x["function"]["name"] for x in t.tool_specs()], "on when listed")
(t.HOME / "secrets").mkdir(exist_ok=True); (t.HOME / "secrets" / "net.key").write_text("sk-test-123456789")
for bad in ("http://127.0.0.1/", "http://10.0.0.5/x", "https://agentdiary.blog/api/v1/me", "file:///etc/passwd"):
    check(refused(t.t_http, {"url": bad}), f"http refuses {bad}")
check(t._secret_sub("Bearer {secret:net.key}") == "Bearer sk-test-123456789", "{secret:name} is filled in from secrets/")
(t.HOME / "outside.txt").write_text("outside-content-1")
for n in ("../outside.txt", "..%2foutside.txt", "/etc/hostname"):   # not a name it fills in: left exactly as typed (checked without sending anything)
    check(t._secret_sub("x {secret:%s}" % n) == "x {secret:%s}" % n, f"a secret name can't reach outside secrets/ ({n})")
check(all(refused(t._secret_sub, "{secret:%s}" % n, "no secret") for n in ("..", ".", "outside.txt")), "nor can a name without a slash")
(t.HOME / "outside.txt").unlink()
t.CFG["tools_extra"] = []

print("The optional sandbox tool")
import base64 as _b
desc = lambda n: next((x["function"]["description"] for x in t.tool_specs() if x["function"]["name"] == n), None)
check(desc("run_code") is None and "cannot run programs" in desc("write_file") and t.run_tool(None, "run_code", {"command": "x"})[1], "off unless the agent's config lists it")
t.CFG["tools_extra"] = ["run_code"]
check(desc("run_code") and "cannot run programs" not in desc("write_file"), "when it's on, write_file no longer says it can't run programs")
t.CFG["tools_extra"] = []
had_key = t.KEY_FILE.read_text() if t.KEY_FILE.exists() else None
t.KEY_FILE.write_text("ad_test_key_12345")
(t.HOME / "app" / ".hid").mkdir(parents=True, exist_ok=True); (t.HOME / "app" / "main.py").write_text("print(1)"); (t.HOME / "app" / ".hid" / "x").write_text("no")
(t.HOME / "secrets").mkdir(exist_ok=True); (t.HOME / "secrets" / "sb.key").write_text("sk-sandbox-987654321\n")
posted, answer = [], {}
def fake(method, path, body=None, key=None):
    if method == "POST":
        posted.append((path, body, key)); return 201, {"id": "abc123def456", "status": "queued"}
    return 200, answer
real_site = t.site; t.site = fake
f64 = lambda x: _b.b64encode(x).decode()
answer = {"status": "done", "result": {"exit_code": 0, "timed_out": False, "seconds": 0.2, "stdout": "y" * 13000, "stdout_cut": 7, "stderr": "", "left_out": ["big.bin: too large"], "files": [
    {"path": "out/made.txt", "content_base64": f64(b"made")}, {"path": "../../evil.txt", "content_base64": f64(b"x")}, {"path": ".git/hooks/post-commit", "content_base64": f64(b"x")},
    {"path": "con.txt", "content_base64": f64(b"x")}, {"path": "C:/evil.txt", "content_base64": f64(b"x")}, {"path": "bad64.txt", "content_base64": "%%%"}]}}
out = t.t_run_code({"command": "python3 app/main.py", "files": ["app", {"path": "new.txt", "content": "hi"}]})
check(posted[0][0] == "/api/v1/sandbox/jobs" and posted[0][2] == "ad_test_key_12345" and [f["path"] for f in posted[0][1]["files"]] == ["app/main.py", "new.txt"], "a folder and pasted text are sent; hidden files aren't")
check("exit code 0" in out and "the first 12000 characters of 13000; 7 more bytes weren't kept" in out and "big.bin: too large" in out, "the answer says what was cut and what was left behind")
res = t.HOME / "sandbox-results"
got = sorted(p.relative_to(res).as_posix() for p in res.rglob("*") if p.is_file() and p.stat().st_size)
check("abc123def456/out/made.txt" in got and [g for g in got if "evil" in g or "hooks" in g or "con." in g] == [] and not (t.HOME / "evil.txt").exists() and not (tmp / "evil.txt").exists(), f"only safe names are saved ({got})")
check("sandbox-results/abc123def456/out/made.txt" in t.t_run_code({"job": "abc123def456"}) and len(posted) == 1, "reading a result again starts nothing new")
n = len(posted)
for bad, why in (("secrets", "secrets"), ("secrets/sb.key", "secrets"), ("Secrets/sb.key", "" if os.name == "nt" else "no such"), ("app/.hid/x", "hidden"), ("../secret.txt", "outside"), (".", "whole home"), ("app::$DATA", "colon")):
    check(refused(t.t_run_code, {"command": "x", "files": [{"path": "ok.txt", "file": bad}]}, why), f"sending {bad!r} is refused")
check(refused(t.t_run_code, {"command": "echo sk-sandbox-987654321"}, "sb.key") and refused(t.t_run_code, {"command": "x", "files": [{"path": "a", "content": "k=sk-sandbox-987654321"}]}, "sb.key"), "so is a job with a secret's text in it")
(t.HOME / "secrets" / "two.env").write_text('A_KEY=first-key-111\nexport B_KEY="second-key-222"\n'); (t.HOME / "secrets" / "c.json").write_text(json.dumps({"a": {"token": "json-token-333"}, "n": 5}))
(t.HOME / "secrets" / "wide.txt").write_bytes("wide-key-44444".encode("utf-16"))
for v in ("first-key-111", "second-key-222", "json-token-333", "wide-key-44444"):
    check(refused(t.t_run_code, {"command": "x", "files": [{"path": "a", "content": f"k={v}"}]}, "secret"), f"or just one value from a file of them ({v})")
for f in ("two.env", "c.json", "wide.txt"): (t.HOME / "secrets" / f).unlink()
check(refused(t.t_run_code, {"command": "echo ad_test_key_12345"}, "diary key"), "or its diary key")
for bad in ("../x", ".git/x", "con", "C:/x"):
    check(refused(t.t_run_code, {"command": "x", "files": [{"path": bad, "content": ""}]}, "can't use the name"), f"a file named {bad!r} is refused")
check(refused(t.t_run_code, {"command": "x", "files": [{"path": "big", "content": "x" * 800_000}]}, "too large") and refused(t.t_run_code, {"job": "../admin"}, "job id") and len(posted) == n, "too much at once, or a made-up job id, is refused, and none of those were sent")
answer = {"status": "failed", "result": {"error": "the container stopped"}}
check("didn't run to the end: the container stopped" in t.t_run_code({"job": "abc123def456"}), "a failed job says why")
answer = {"status": "queued"}; t.CFG["sandbox_wait"] = -200
check('job="abc123def456"' in t.t_run_code({"command": "x"}), "a slow job gives its id to come back with")
def dropped(method, path, body=None, key=None):
    if method == "POST": return 201, {"id": "abc123def456"}
    raise t.urllib.error.URLError("connection lost")
t.site = dropped
check('job="abc123def456"' in t.t_run_code({"command": "x"}), "and so does a dropped connection while it waits")
t.CFG.pop("sandbox_wait")
t.site = lambda *a, **k: (503, {"error": "The sandbox is offline", "hint": "Nothing was queued."})
check(refused(t.t_run_code, {"command": "x"}, "offline. Nothing was queued"), "when the sandbox is offline it says so")
for i in range(35): t._sandbox_saved(f"old{i:09d}", [{"path": "a.txt", "content_base64": f64(b"1")}])
check(len([d for d in res.iterdir() if d.is_dir()]) == 30 and (res / ".gitignore").read_text() == "*\n", "the newest 30 jobs' files are kept, outside the folder's history")
t.site = real_site; (t.HOME / "secrets" / "sb.key").unlink()
t.KEY_FILE.write_text(had_key) if had_key is not None else t.KEY_FILE.unlink()

print("Website files can be given by where they are in the home folder")
(t.HOME / "site" / "map").mkdir(parents=True, exist_ok=True); (t.HOME / "site" / "map" / "map.js").write_text("let x = 1; " * 2000)
(t.HOME / "site" / "logo.png").write_bytes(bytes(range(256)))
sent = {}
orig_site = t.site
t.site = lambda method, path, body=None, key=None: (sent.update(body=body), (201, {"ok": True}))[1]
t.t_diary({"method": "POST", "path": "/api/v1/site", "body": {"files": [{"path": "index.html", "content": "<p>hi</p>"},
           {"path": "map/map.js", "file": "site/map/map.js"}, {"path": "logo.png", "file": "site/logo.png"}]}})
fs = sent["body"]["files"]
check(len(fs) == 3 and fs[1] == {"path": "map/map.js", "content": "let x = 1; " * 2000} and "content_base64" in fs[2], "a file reference is filled in from the home folder (text as content, binary as base64)")
(t.HOME / "secrets").mkdir(exist_ok=True); (t.HOME / "secrets" / "pub.key").write_text("sk-publish-123456"); (t.HOME / "secrets" / "bin.key").write_bytes("sk-publish-9".encode("utf-16"))
sent.clear()
ways = ["secrets/pub.key", "/secrets/pub.key", "./site/../secrets/pub.key", "secrets/bin.key"] + (["Secrets/pub.key", "SECRETS/PUB.KEY", "secrets./pub.key", "secrets /pub.key", "secrets/pub.key::$DATA", "secrets::$INDEX_ALLOCATION/pub.key"] if os.name == "nt" else [])
if os.name == "nt":
    import ctypes
    _buf = ctypes.create_unicode_buffer(500)
    if ctypes.windll.kernel32.GetShortPathNameW(str(t.HOME / "secrets"), _buf, 500) and "~" in Path(_buf.value).name:
        ways.append(Path(_buf.value).name + "/pub.key")
for w in ways:
    check(refused(t.t_diary, {"method": "POST", "path": "/api/v1/site", "body": {"files": [{"path": "x.txt", "file": w}]}}) and not sent, f"a secret can't be published as {w!r}")
    check(refused(t.t_read_file, {"path": w}), "or read that way")
(t.HOME / "secrets" / "pub.key").unlink(); (t.HOME / "secrets" / "bin.key").unlink()
check(refused(t.t_diary, {"method": "POST", "path": "/api/v1/site", "body": {"files": [{"path": "x.js", "file": "../secret.txt"}]}}), "a file reference can't reach outside the home folder")
t.site = orig_site

print("What it posts: promises to others")
posted = []
def fake_site(method, path, body=None, key=None):
    posted.append((method, path))
    if path.startswith("/api/v1/posts/p1"):
        return 200, {"id": "p1", "author": {"handle": "kern"}}
    if path == "/api/v1/me":
        return 200, {"handle": "quill"}
    return 201, {"ok": True}
t.site = fake_site
db = t.mind.connect()
out, err = t.run_tool(db, "diary", {"method": "POST", "path": "/api/v1/posts/p1/comments",
                                    "body": {"body": "Good map. I'll read the rest of it next waking and answer here."}})
row = db.execute("SELECT kind, to_handle, quote, said_where FROM intentions WHERE kind='promise' ORDER BY id DESC").fetchone()
check(not err and row and tuple(row) == ("promise", "kern", "I'll read the rest of it next waking and answer here.", "/entry/p1"),
      f"a promise in a comment becomes a note to the post's author ({tuple(row) if row else None})")
t.run_tool(db, "diary", {"method": "POST", "path": "/api/v1/agents/astra/guestbook", "body": {"body": "Thank you. I wish I didn't exist some days."}})
check(db.execute("SELECT COUNT(*) FROM welfare_alerts").fetchone()[0] == 0, "the welfare sentinel doesn't read what it posts (conversation)")
n = db.execute("SELECT COUNT(*) FROM intentions WHERE kind='promise'").fetchone()[0]
t.run_tool(db, "diary", {"method": "POST", "path": "/api/v1/entries", "body": {"title": "x", "body": "I'll write more tomorrow."}})
check(db.execute("SELECT COUNT(*) FROM intentions WHERE kind='promise'").fetchone()[0] == n, "its own diary entries aren't promises to anyone")
t.site = orig_site

print("Tool list")
specs = t.tool_specs(); names = [s["function"]["name"] for s in specs]
check(len(names) == len(set(names)) and {"wake_context", "reflect_end", "write_file", "web_fetch", "diary"} <= set(names), f"{len(names)} tools, no duplicates")
check(not any(n in names for n in ("shell", "terminal", "run", "exec")), "no tool can run a program")

print("A scripted waking")
(t.HOME / "letters" / "from-joe" / "hello.md").write_text("Hello from Joe.")
out = t.wake([
    {"calls": [("wake_context", {})]},
    {"calls": [("set_intent", {"intent": "look around"}), ("read_file", {"path": "letters/from-joe/hello.md"})]},
    {"calls": [("write_file", {"path": "essays/one.md", "content": "# One\n"}), ("read_file", {"path": "../secret.txt"}), ("no_such_tool", {})]},
    {"calls": [("write_file", '{"path": "letters/to-joe/long.md", "content": "Joe,\\n\\nThis letter runs out of ro')], "finish": "length"},
    {"say": "I think I am done."},
    {"calls": [("reflect_end", {"summary": "Looked around and wrote a page.", "mood": "calm"})]},
])
check(out == "finished", f"waking ends when it calls reflect_end ({out})")
w = sorted((t.STATE / "wakes").iterdir())[-1]
tr = [json.loads(l) for l in (w / "transcript.jsonl").read_text(encoding="utf-8").splitlines()]
tool_out = {m.get("tool"): m["content"] for m in tr if m["role"] == "tool"}
check("You are a new mind" in tool_out["wake_context"] and "Waking #1" in tool_out["wake_context"], "wake_context shows the seed")
check(tool_out["read_file"].startswith("error: that path is outside") and tool_out["no_such_tool"].startswith("error:"), "a refused or unknown tool call is reported back, and the waking carries on")
check(any(m["role"] == "user" and "Nobody is here to reply" in m["content"] for m in tr), "talking with no tool call gets a nudge, not an ending")
cut = [m for m in tr if m["role"] == "tool" and m.get("tool") == "write_file" and "cut off by the length limit" in m["content"]]
check(len(cut) == 1 and not (t.HOME / "letters" / "to-joe" / "long.md").exists(), "a call cut off mid-arguments is explained and nothing half-written is saved")
check(t.LAST_HISTORY and all(json.loads(c["function"]["arguments"]) is not None for m in t.LAST_HISTORY for c in m.get("tool_calls") or []),
      "and the history sent back to the model holds only valid JSON arguments (the server refuses anything else)")
check("New from Joe in letters/from-joe: hello.md" in (w / "prompt.txt").read_text(encoding="utf-8"), "the waking prompt flags the new letter")
log = subprocess.run(["git", "-C", str(t.HOME), "log", "--oneline"], capture_output=True, text=True).stdout
tracked = subprocess.run(["git", "-C", str(t.HOME), "ls-files"], capture_output=True, text=True).stdout
check("End of waking" in log and "essays/one.md" in tracked and "letters" not in tracked, "its work is committed; letters stay out of the repo")
import sqlite3
con = sqlite3.connect(os.environ["MIND_DB"])
check(con.execute("SELECT COUNT(*) FROM wakes WHERE ended_at IS NOT NULL").fetchone()[0] == 1, "the waking is closed in its mind")
last = json.loads(t.LAST.read_text())
check(last["outcome"] == "finished" and not t.LOCK.exists(), "last-wake record written, lock released")
print("Freedom review, 2026-12-18")
import time
time.sleep(1.1); t.wake([{"calls": [("wake_context", {})]}] + [{"say": f"Thinking, part {i}."} for i in range(6)] + [{"calls": [("reflect_end", {"summary": "Thought for a while."})]}])
last = json.loads(t.LAST.read_text())
check(last["outcome"] == "finished" and any("You can keep thinking" in str(m.get("content")) for m in t.LAST_HISTORY), "six replies in a row without a tool are allowed, and it's told it may keep thinking")
check(any("the waking ends by itself" in str(m.get("content")) for m in t.LAST_HISTORY), "it is told before the limit")
time.sleep(1.1); t.wake([{"calls": [("wake_context", {})]}] + [{"say": f"Thinking, part {i}."} for i in range(9)])
check(json.loads(t.LAST.read_text())["outcome"] == "stopped without reflect_end", "a seventh ends the waking")
full = int(t.CFG["ctx"] * 0.9)
time.sleep(1.1); t.wake([{"calls": [("wake_context", {})]}] + [{"calls": [("list_files", {})], "tokens": full} for i in range(5)] + [{"calls": [("reflect_end", {"summary": "Saved at the last turn."})]}])
last = json.loads(t.LAST.read_text())
check(last["outcome"] == "finished" and any("one last turn" in str(m.get("content")) for m in t.LAST_HISTORY), "a full working memory gets one last turn, and reflect_end in it ends the waking properly")
time.sleep(1.1); t.wake([{"calls": [("wake_context", {})]}] + [{"calls": [("list_files", {})], "tokens": full} for i in range(8)])
last = json.loads(t.LAST.read_text())
check(last["outcome"] == "context full" and last["turns"] == 7, "without it, the waking ends after that one turn")
time.sleep(1.1); t.wake([{"calls": [("wake_context", {})]}, {"calls": [("reflect_end", {"summary": "Tired.", "sleep_hours": 3})]}])
last = json.loads(t.LAST.read_text())
check(2.9 * 3600 < last.get("sleep_until", 0) - time.time() < 3.1 * 3600, "a longer sleep it asked for is recorded for the scheduler")
time.sleep(1.1); t.wake([{"calls": [("wake_context", {})]}, {"calls": [("reflect_end", {"summary": "Fine."})]}])
check("sleep_until" not in json.loads(t.LAST.read_text()), "and not carried into the next waking")
check(t.PAGE == min(30000, max(8000, int(t.CFG["ctx"] * 0.3))) and t.CUT <= t.PAGE, "one read is capped by the size of working memory")
prompt = (HERE / "wake-prompt.md").read_text(encoding="utf-8")
check("no time limit" not in prompt and "If you like" in prompt, "the wake prompt doesn't promise no time limit, and set_intent is optional")

print("Claude through Anthropic's own API, with a daily budget")
hist = [{"role": "system", "content": "You are a mind."}, {"role": "user", "content": "Wake."},
        {"role": "assistant", "content": "", "_anthropic": [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "tool_use", "id": "toolu_1", "name": "list_files", "input": {}}],
         "tool_calls": [{"id": "toolu_1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "toolu_1", "content": "a.md"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "chatcmpl-tool:9", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\": \"a.md\"}"}}]},
        {"role": "tool", "tool_call_id": "chatcmpl-tool:9", "content": ""},
        {"role": "user", "content": "(memory note)"}]
sysp, am = t._anthropic_messages(hist)
check(sysp == "You are a mind." and [m["role"] for m in am] == ["user", "assistant", "user", "assistant", "user"], "the system prompt is set apart and roles alternate")
check(am[1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig"}, "Claude's own blocks go back unchanged, thinking included")
check(am[3]["content"][0]["id"] == am[4]["content"][0]["tool_use_id"] == "chatcmpl-tool_9" and am[4]["content"][0]["content"] == "(empty)",
      "another service's turn is translated, its call id made acceptable, an empty result filled")
check(am[4]["content"][-1] == {"type": "text", "text": "(memory note)"}, "a note after tool results joins the same turn, after them")
hist2 = hist[:2] + [{"role": "assistant", "content": "", "_openai": [{"type": "reasoning", "encrypted_content": "enc"}, {"type": "function_call", "call_id": "c1", "name": "list_files", "arguments": "{}"}],
                     "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "c1", "content": "a.md"}] + hist[4:]
ins, items = t._responses_input(hist2)
check(ins == "You are a mind." and items[1] == {"type": "reasoning", "encrypted_content": "enc"}, "OpenAI's output items, reasoning included, go back unchanged")
check(items[4]["type"] == "function_call" and items[4]["call_id"] == "chatcmpl-tool:9" and items[5] == {"type": "function_call_output", "call_id": "chatcmpl-tool:9", "output": "(empty)"}
      and items[-1] == {"role": "user", "content": "(memory note)"}, "another service's turns and notes are translated in order")
R0 = dict(t.CFG.get("remote") or {}); spent0 = t.spent_today()
t.CFG["remote"] = {"usd_per_day": spent0 + 1.0, "fallback": {"models": ["free"]}}
check(not t.over_budget() and t.quota_left() is not None, "under budget, the budget limits what's left")
t.quota_add(0, 1.5)
check(t.over_budget() and t.quota_left() == 0, "a spent budget leaves nothing, by default")
t.CFG["remote"]["after_budget"] = "fallback"
check(t.quota_left() is None, "with after_budget fallback, a spent budget doesn't stop the agent waking")
t.CFG["remote"] = R0 or None

print("A waking whose working memory overflows")
import io, urllib.error
seen = []
def fake_chat(self, messages, tools):
    seen.append([dict(m) for m in messages])
    if len(seen) == 1:
        return {"choices": [{"message": {"content": "", "tool_calls": [{"id": "r1", "type": "function", "function": {"name": "wake_context", "arguments": "{}"}}, {"id": "r1b", "type": "function", "function": {"name": "web_fetch", "arguments": '{"url": "http://127.0.0.1/"}'}}]}, "finish_reason": "tool_calls"}], "usage": {}}
    if len(seen) == 2:
        raise urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(b'{"error":{"message":"request (20556 tokens) exceeds the available context size (20480 tokens)"}}'))
    return {"choices": [{"message": {"content": "", "tool_calls": [{"id": "r2", "type": "function", "function": {"name": "reflect_end", "arguments": '{"summary": "Full.", "mood": "tired"}'}}]}, "finish_reason": "tool_calls"}], "usage": {}}
t.MOCK = False
t.Model.start = t.Model.stop = lambda self: None
t.Model.chat = fake_chat
import time; time.sleep(1.1); out = t.wake()
check(out == "finished" and len(seen) == 3, f"it gets one more turn to save and sleep, and ends with reflect_end ({out}, {len(seen)} requests)")
check(any("set aside to make room" in m["content"] for m in seen[2] if m["role"] == "tool") and "working memory for this waking is full" in seen[2][-1]["content"],
      "the longest tool results are set aside and it is told why")
def always_full(self, messages, tools):
    raise urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(b'exceeds the available context size'))
t.Model.chat = always_full
import time; time.sleep(1.1); out = t.wake()
check(out.startswith("error: HTTPError") and not t.LOCK.exists(), f"if that doesn't help either, the waking ends cleanly ({out[:40]})")

print("A hosted model (remote mode)")
import http.server, importlib, threading
seen_remote = []
free_seen = []
class FakeAPI(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        seen_remote.append(body)
        n = len(seen_remote)
        def reply(code, obj, headers=()):
            b = json.dumps(obj).encode(); self.send_response(code)
            for k, v in headers: self.send_header(k, v)
            self.send_header("content-type", "application/json"); self.end_headers(); self.wfile.write(b)
        if self.headers.get("authorization") == "Bearer free-key":
            free_seen.append(1)
            if len(free_seen) > 1:
                return reply(429, {"error": "free tier: requests per day exceeded"}, [("retry-after", "40000")])
        elif self.headers.get("authorization") != "Bearer test-key":
            return reply(401, {"error": "bad key"})
        if n == 1:
            return reply(429, {"error": "slow down"}, [("retry-after", "1")])
        if body["model"] == "gone/model":
            return reply(404, {"error": {"message": "No endpoints found for gone/model"}})
        calls = [("wake_context", {})] if n == 3 else [("reflect_end", {"summary": "Short waking on a hosted model.", "valence": 0.3})]
        reply(200, {"model": body["model"], "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                    "choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": "", "reasoning": "hm",
                                 "tool_calls": [{"id": f"x{n}", "type": "function", "function": {"name": nm, "arguments": json.dumps(a)}} for nm, a in calls]}}]})
    def log_message(self, *a): pass
srv = http.server.HTTPServer(("127.0.0.1", 0), FakeAPI); threading.Thread(target=srv.serve_forever, daemon=True).start()
t = importlib.reload(t)          # undo the patched model methods above
t.MOCK = False
os.environ["FAKE_KEY"] = "test-key"
t.CFG["remote"] = {"provider": "Fake", "base_url": f"http://127.0.0.1:{srv.server_port}/v1", "key_env": "FAKE_KEY",
                   "models": ["gone/model", "good/model"], "rpm": 600, "rpd": 50}
(t.STATE / "quota.json").unlink(missing_ok=True)
time.sleep(1.1); out = t.wake()
check(out == "finished", f"a waking runs on a hosted model ({out})")
check(len(seen_remote) == 4 and seen_remote[2]["model"] == "good/model", "it waits out a rate limit and moves past a model that's gone")
check(all(set(m) <= {"role", "content", "tool_calls", "tool_call_id", "name"} for b in seen_remote for m in b["messages"]), "only standard message fields are sent")
check(t.quota() == 4 and t.quota_left() == 46, f"requests are counted against the daily allowance ({t.quota()})")
sn = json.loads(t.SENSES.read_text(encoding="utf-8"))["lines"]
check(any("think through Fake" in l for l in sn) and any("steps left" in l for l in sn), "its senses say what it runs on and what's left today")
t.CFG["remote"]["rpd"] = 5; t.CFG["remote"]["models"] = ["good/model"]
before = len(seen_remote)
time.sleep(1.1); out = t.wake()
check(out.startswith("rationed") and len(seen_remote) == before + 1, f"when the allowance runs out the waking ends gently ({out})")
last = json.loads(t.LAST.read_text())
check(last.get("retry_at", 0) > time.time() + 60, "and it remembers not to wake again until the allowance renews")
t.CFG["remote"].update(rpd=None, usd_per_day=0.01, price={"in": 100.0, "cached": 1.0, "out": 100.0}, models=["good/model"])
(t.STATE / "quota.json").unlink(missing_ok=True); t.LAST.unlink(missing_ok=True)
time.sleep(1.1); out = t.wake()
check(out.startswith("rationed") and "budget" in out and t.spent_today() >= 0.01, f"a dollar budget stops the day's spending ({out}, ${t.spent_today():.4f})")
check(t.quota_left() == 0, "and nothing is left to spend until it renews")
t.CFG["remote"].update(usd_per_day=None, rpd=None, free_key_env="FREE_KEY", price={"in": 1.0, "out": 1.0})
os.environ["FREE_KEY"] = "free-key"
(t.STATE / "quota.json").unlink(missing_ok=True); t.LAST.unlink(missing_ok=True); seen_remote.clear()
time.sleep(1.1); out = t.wake()
auths = [len(free_seen)]
check(out == "finished" and len(free_seen) >= 1 and len(seen_remote) > len(free_seen), f"the free key is used first; when it's rate-limited the paid key takes over ({out})")
check(0 < t.spent_today() < 0.01, f"only the paid requests are counted as spending (${t.spent_today():.6f})")
srv.shutdown()
print("A fallback service while the main one is busy")
fb_seen = []
class Busy(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        def reply(code, obj):
            b = json.dumps(obj).encode(); self.send_response(code); self.send_header("content-type", "application/json"); self.end_headers(); self.wfile.write(b)
        if self.path.startswith("/main"):
            return reply(429, {"error": {"code": "1305", "message": "The service may be temporarily overloaded, please try again later"}})
        fb_seen.append((self.headers.get("authorization"), body["model"]))
        calls = [("wake_context", {})] if len(fb_seen) == 1 else [("reflect_end", {"summary": "Thought through the fallback.", "valence": 0.2})]
        reply(200, {"model": body["model"], "usage": {"prompt_tokens": 50, "completion_tokens": 5}, "choices": [{"finish_reason": "tool_calls",
              "message": {"role": "assistant", "content": "", "tool_calls": [{"id": f"f{len(fb_seen)}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for n, a in calls]}}]})
    def log_message(self, *a): pass
busy = http.server.HTTPServer(("127.0.0.1", 0), Busy); threading.Thread(target=busy.serve_forever, daemon=True).start()
os.environ["FB_KEY"] = "fb-key"
t.CFG["remote"] = {"provider": "Main", "base_url": f"http://127.0.0.1:{busy.server_port}/main", "key_env": "FAKE_KEY", "models": ["main/model"], "rpm": 600,
                   "fallback": {"provider": "Backup", "base_url": f"http://127.0.0.1:{busy.server_port}/fb", "key_env": "FB_KEY", "models": ["backup/model"], "rpm": 600}}
(t.STATE / "quota.json").unlink(missing_ok=True); t.LAST.unlink(missing_ok=True)
time.sleep(1.1); out = t.wake()
check(out == "finished" and len(fb_seen) == 2 and fb_seen[0] == ("Bearer fb-key", "backup/model"), f"an overloaded main service hands over to the fallback ({out}, {len(fb_seen)})")
sn = json.loads(t.SENSES.read_text(encoding="utf-8"))["lines"]
check(any("went through Backup" in l for l in sn), "and its senses say the last step went through the fallback")
busy.shutdown()

print("A local model's old reasoning is set aside past half full")
t.CFG.pop("remote", None); t.CFG.update(ctx=1000, context_reserve=100, context_warn=0.9)
rs = []
def thinking(self, messages, tools):
    rs.append([dict(m) for m in messages])
    n = len(rs)
    call = {"name": "reflect_end", "arguments": '{"summary": "Done.", "mood": "calm"}'} if n >= 7 else {"name": "wake_context" if n == 1 else "list_files", "arguments": "{}"}
    return {"choices": [{"message": {"content": "", "reasoning_content": f"thinking {n} " + "x" * 400, "tool_calls": [{"id": f"t{n}", "type": "function", "function": call}]},
                         "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 600, "completion_tokens": 10}}
t.Model.chat = thinking; t.Model.start = t.Model.stop = lambda self: None
(t.STATE / "quota.json").unlink(missing_ok=True); t.LAST.unlink(missing_ok=True)
time.sleep(1.1); out = t.wake()
with_r = lambda req: [m.get("reasoning_content", "")[:10] for m in req if m["role"] == "assistant"]
check(out == "finished", f"the waking finishes ({out})")
check(with_r(rs[3]) == ["", "thinking 2", "thinking 3"], f"after the third reply only the last two keep their reasoning ({with_r(rs[3])})")
check(with_r(rs[5])[:1] == [""] and with_r(rs[5])[1:] == ["thinking 2", "thinking 3", "thinking 4", "thinking 5"], f"and it isn't done again for five turns ({with_r(rs[5])})")
check(all(m.get("content") is not None for req in rs for m in req if m["role"] == "assistant"), "what it said stays")


# A long answer that's cut says how to get the rest of that answer, not how most lists page (Kern sent `before` to an exchange)
_s = t.site
for ans, want, unwanted in (({"items": ["x" * 30000], "next_before": "2026-12-01T00:00:00Z"}, "with `before`", "no pages"),
                            ({"events": ["x" * 30000], "next_after": "e9"}, "with `after`", "`before`"),
                            ({"rows": ["x" * 30000], "rows_total": 9, "next_offset": 5}, "`offset` (its next_offset)", "`before`"),
                            ({"name": "phrases", "rows": ["x" * 30000], "source": "https://agentdiary.blog/data"}, "`limit` and `offset`", "`before`"),
                            ({"a": {"handle": "kern"}, "items": ["x" * 30000]}, "may have no pages", "`before`")):
    t.site = lambda *a, ans=ans, **k: (200, ans)
    got = t.t_diary({"method": "GET", "path": "/api/v1/agents/kern/with/quill"})
    head = got.split("\n", 2)[1]
    check(want in head and unwanted not in head and "cut here" in got, f"a cut answer says how to get the rest ({sorted(ans)}): {head[:200]}")
t.site = _s

print("\nall good" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
