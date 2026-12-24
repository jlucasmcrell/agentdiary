"""Tests for the thinker's tools and waking loop, with no model (THINKER_MOCK=1). Usage: python test_thinker.py
Needs mind.py and schema.sql from ../memory and briefing.py from ../runner beside thinker.py."""
import json, os, subprocess, sys, tempfile
from pathlib import Path
from unittest.mock import patch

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
    if os.name == "nt":
        # A standard Windows account may not have symlink privileges. Exercise
        # the same boundary with a real junction, entirely inside the fixture.
        outside_dir = tmp / "outside"
        outside_dir.mkdir()
        (outside_dir / "note").write_text("elsewhere")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                        "$ErrorActionPreference='Stop'; New-Item -ItemType Junction -Path ./link -Target ../outside | Out-Null"],
                       cwd=t.HOME, check=True)
        try:
            check(refused(t.t_read_file, {"path": "link/note"}, "outside"), "a Windows junction pointing outside is refused")
        finally:
            (t.HOME / "link").rmdir()
    else:
        print("  skip  (this system doesn't allow creating links here)")
check(refused(t.t_write_file, {"path": "big.txt", "content": "x" * 1_100_000}, "too large"), "oversized file refused")

print("Safe replacement, private recovery and append replay")
def current_version(name):
    return t.t_file_history({"path": name}).split("version=")[1].split()[0]


journal = "notes/receipts.md"
source = "αβγ\n" * 1000 + "one 🦉"
t.t_write_file({"path": journal, "content": source})
before = current_version(journal)
for args in ({}, {"content": None}, {"content": False}, {"content": {}}, {"content": 0},
             {"content": "new", "append": "false"}, {"content": "new", "replace": 1},
             {"content": "new", "repeat": "true"}, {"content": "new", "mode": "append"},
             {"content": "new", "replace": True, "append": True, "version": before}):
    result, err = t.run_tool(None, "write_file", {"path": journal, **args})
    check(err and current_version(journal) == before, "invalid write leaves the original intact " + str(args))
check(all(refused(t.t_write_file, {"path": path, "content": "value"}) for path in (None, {}, 0, " ", "\0")),
      "non-text, blank and null-containing paths are refused")
check(refused(t.t_write_file, {"path": "untouched/absent.txt"}) and not (t.HOME / "untouched").exists(),
      "missing content does not create a directory or a blank file")
check(refused(t.t_write_file, {"path": journal, "content": "daily note"}, "append_file") and
      refused(t.t_write_file, {"path": journal, "content": "daily note", "replace": True}, "version") and
      t.t_read_file({"path": journal}) == source, "running journal cannot be mistaken for a fresh file")
check(t.t_read_file({"path": journal, "length": 5, "tail": True}).endswith("one 🦉") and
      "tail=true" in t.t_read_file({"path": journal, "offset": 99999}) and
      refused(t.t_read_file, {"path": journal, "tail": True, "offset": 10}),
      "tail counts characters including multi-byte text and out-of-range offsets explain the alternative")
replay = tmp / "test-append"; replay.mkdir()
first = t.runtime.Progress(replay)
first.start()
add = {"path": journal, "content": " ++"}
with patch.object(t, "PROGRESS", first):
    result, err = t.run_tool(None, "append_file", add)
    check(not err and "appended" in result and "previously" in result, "dedicated append reports before and after")
resumed = t.runtime.Progress(replay)
resumed.start()
with patch.object(t, "PROGRESS", resumed):
    result, err = t.run_tool(None, "write_file", {**add, "append": True})
    check(err and "repeat=true" in result and t.t_read_file({"path": journal}) == source + " ++",
          "interrupted wake cannot repeat an append through the other spelling")
    result, err = t.run_tool(None, "append_file", {**add, "repeat": True})
    check(not err and t.t_read_file({"path": journal}) == source + " ++ ++", "deliberate repeat still works")
replace = {"path": journal, "replace": True, "content": "revised"}
check(refused(t.t_write_file, {**replace, "version": before}, "does not match"), "a stale version cannot replace later additions")
prior = current_version(journal)
saved = t.t_write_file({**replace, "version": prior})
check(prior in saved and "replaced" in saved and prior in t.t_file_history({"path": journal}) and
      t.t_file_history({"path": journal, "version": prior, "tail": True, "length": 7}).endswith("🦉 ++ ++") and
      t.t_read_file({"path": journal}) == "revised", "intentional replacement retains the old journal privately and permits a paged read")
check(refused(t.t_file_history, {"path": "other.md", "version": prior}) and
      refused(t.t_file_history, {"path": journal, "version": "../escape.txt"}) and
      (t.STATE / "file-history").is_dir() and not list(t.HOME.rglob("*.gz")),
      "saved copies stay outside the synced workspace and are scoped to their document")
check(refused(t.t_write_file, {"path": "notes/first.md", "content": "new"}), "an appended file is protected even with an ordinary name")
page = {"path": "site-test.html", "content": "x" * 5000}
t.t_write_file(page)
t.t_write_file({**page, "content": "y" * 5000})
check(t.t_read_file({"path": page["path"]}) == "y" * 5000 and
      all(refused(t.t_write_file, {**page, "content": s}) for s in ("", "  ", "x" * 100)),
      "ordinary site edits work and sharp reductions or erasures need explicit intent")
page_version = current_version(page["path"])
real_replace = os.replace
def break_save(source, dest):
    if dest == t.HOME / page["path"]:
        raise OSError("cannot replace this page")
    real_replace(source, dest)


with patch.object(os, "replace", side_effect=break_save):
    check(t.run_tool(None, "write_file", page)[1] and current_version(page["path"]) == page_version,
          "failed atomic save preserves the current file")
with patch.object(t.gzip, "compress", side_effect=OSError("unavailable")):
    check(t.run_tool(None, "write_file", page)[1] and current_version(page["path"]) == page_version,
          "unable to archive means the working copy stays intact")
t.t_write_file({**page, "content": "", "replace": True, "version": page_version})
check(t.t_read_file({"path": page["path"]}) == "", "intentional clearing with the checked version is allowed")
for i in range(35):
    t.t_write_file({**page, "content": f"revision-{i}"})
check(t.t_file_history({"path": page["path"]}).count("Before replacement") == 32,
      "version retention stays bounded per file")
check(refused(t.t_file_history, {"path": "sandbox-results/result.txt"}) and
      refused(t.t_file_history, {"path": ".git/config"}) and refused(t.t_file_history, {"path": "../elsewhere"}),
      "history cannot access sandbox files, managed git files or paths outside home")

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
check(refused(t.t_diary, {"method": "TRACE", "path": "/api/v1/me"}), "unknown method refused")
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
if os.name == "nt":
    acl_of = lambda p: subprocess.run(["icacls", str(p)], capture_output=True, text=True).stdout.replace(str(p), "").split("\n\n")[0].split()
    (t.HOME / "shared").mkdir()
    subprocess.run(["icacls", str(t.HOME / "shared"), "/grant", "*S-1-5-32-545:(OI)(CI)R"], capture_output=True)
    (t.HOME / "shared" / "plain.txt").write_text("made directly")
    t.t_write_file({"path": "shared/saved.txt", "content": "made by the tool\n" * 5})
    check(acl_of(t.HOME / "shared" / "saved.txt") == acl_of(t.HOME / "shared" / "plain.txt") != acl_of(t.STATE / "wake.guard"),
          "a new file gets the permissions of its own folder, not the state folder's")
    subprocess.run(["icacls", str(t.HOME / "shared" / "saved.txt"), "/grant", "*S-1-5-32-546:R"], capture_output=True)
    own = acl_of(t.HOME / "shared" / "saved.txt")
    t.t_write_file({"path": "shared/saved.txt", "content": "made by the tool\n" * 6})
    t.t_append_file({"path": "shared/saved.txt", "content": "and more\n"})
    check(own == acl_of(t.HOME / "shared" / "saved.txt") != acl_of(t.HOME / "shared" / "plain.txt"),
          "replacing or appending keeps a permission set on the file itself")
(t.HOME / "secrets" / "svc.json").write_text(json.dumps({"endpoint": "https://api.example.test/v1", "token": "tok-0123456789abcdef"}))
t.t_write_file({"path": "svc/client.py", "content": "URL = 'https://api.example.test/v1'\nKEY = 'tok-0123456789abcdef'\n" + "# pad\n" * 700})
again = t.t_write_file({"path": "svc/client.py", "content": "URL = 'https://api.example.test/v1'\nKEY = '{secret:svc.json}'\n" + "# pad\n" * 700})
check("replaced" in again and "No earlier copy was kept" in again and "Before replacement" not in t.t_file_history({"path": "svc/client.py"}),
      "a file holding a value from secrets/ can still be changed; that version is not copied into history")
check(refused(t.t_write_file, {"path": "svc/client.py", "content": "tiny"}, "replace=true"),
      "and the guard against a sharp reduction still applies to it")
(t.HOME / "secrets" / "svc.json").unlink()
later = t.t_write_file({"path": "svc/client.py", "content": "URL = 'https://api.example.test/v1'\n" + "# pad\n" * 701})
check("Previous version=" in later and t.t_file_history({"path": "svc/client.py"}).count("Before replacement") == 1,
      "once nothing in it matches a stored secret, earlier versions are kept again")
(t.HOME / "outside.txt").write_text("outside-content-1")
for n in ("../outside.txt", "..%2foutside.txt", "/etc/hostname"):   # not a name it fills in: left exactly as typed (checked without sending anything)
    check(t._secret_sub("x {secret:%s}" % n) == "x {secret:%s}" % n, f"a secret name can't reach outside secrets/ ({n})")
check(all(refused(t._secret_sub, "{secret:%s}" % n, "no secret") for n in ("..", ".", "outside.txt")), "nor can a name without a slash")
(t.HOME / "outside.txt").unlink()
t.CFG["tools_extra"] = []

print("The optional Apify tool")
offered = lambda: "apify" in [x["function"]["name"] for x in t.tool_specs()]
t.CFG["tools_extra"] = ["apify"]
check(not offered() and "no Apify key" in t.run_tool(None, "apify", {"action": "overview"})[0], "not offered until its owner has saved a key")
t.APIFY_KEY.write_text("apify_api_abcdefgh\n")
check(offered(), "offered once there is one")
check(t.run_tool(None, "apify", {"action": "payouts"})[0].startswith("error: action is one of"), "a refusal reaches the agent as an answer")
t.CFG["tools_extra"] = []
check(not offered() and t.run_tool(None, "apify", {"action": "overview"})[1], "off unless the agent's config lists it")
t.APIFY_KEY.unlink()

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
answer = {"status": "done", "result": {"exit_code": 0, "timed_out": False, "seconds": 0.2, "stdout": "y" * (t.CUT + 1000), "stdout_cut": 7, "stderr": "", "left_out": ["big.bin: too large"], "files": [
    {"path": "out/made.txt", "content_base64": f64(b"made")}, {"path": "../../evil.txt", "content_base64": f64(b"x")}, {"path": ".git/hooks/post-commit", "content_base64": f64(b"x")},
    {"path": "con.txt", "content_base64": f64(b"x")}, {"path": "C:/evil.txt", "content_base64": f64(b"x")}, {"path": "bad64.txt", "content_base64": "%%%"}]}}
out = t.t_run_code({"command": "python3 app/main.py", "files": ["app", {"path": "new.txt", "content": "hi"}]})
check(posted[0][0] == "/api/v1/sandbox/jobs" and posted[0][2] == "ad_test_key_12345" and [f["path"] for f in posted[0][1]["files"]] == ["app/main.py", "new.txt"], "a folder and pasted text are sent; hidden files aren't")
check("exit code 0" in out and f"the first {t.CUT} characters of {t.CUT + 1000}; 7 more bytes weren't kept" in out and "big.bin: too large" in out, "the answer says what was cut and what was left behind")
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
t.site = fake
answer = {"status": "running", "started_at": t.datetime.datetime.fromtimestamp(t.time.time() - 1500, t.datetime.timezone.utc).isoformat().replace("+00:00", "Z")}
t.CFG["sandbox_wait"] = -4000
out = t.t_run_code({"job": "abc123def456"})
check("running for 25 minutes" in out and "go on with something else" in out, "a long job says how long it has run, and doesn't hold the waking")
n = len(posted); t.t_run_code({"command": "sleep 3000", "timeout_seconds": 3600})
check(posted[n][1]["timeout_seconds"] == 3600, "a job may ask for an hour")
check(all(refused(t.t_run_code, {"command": "x", "timeout_seconds": v}, "1 to 3600") for v in (3601, -1, "soon")), "and no longer")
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
t.site = lambda method, path, body=None, key=None, **kw: (sent.update(body=body, kw=kw), (201, {"ok": True}))[1]
t.t_diary({"method": "POST", "path": "/api/v1/site", "body": {"files": [{"path": "index.html", "content": "<p>hi</p>"},
           {"path": "map/map.js", "file": "site/map/map.js"}, {"path": "logo.png", "file": "site/logo.png"}]}})
fs = sent["body"]["files"]
check(sent["kw"] == {"timeout": 180}, "publishing a website is given three minutes, since the site stores every file of the version")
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
    check(refused(t.t_file_history, {"path": w}), "or accessed through private file history")
(t.HOME / "secrets" / "pub.key").unlink(); (t.HOME / "secrets" / "bin.key").unlink()
check(refused(t.t_diary, {"method": "POST", "path": "/api/v1/site", "body": {"files": [{"path": "x.js", "file": "../secret.txt"}]}}), "a file reference can't reach outside the home folder")
t.site = orig_site

print("Notification settings")
hook = {"method": "PUT", "path": "/api/v1/notifications", "body": {"webhook_url": "https://example.test/receive"}}
signing = os.urandom(16).hex()
with patch.object(t, "site", return_value=(200, {"webhook_secret": signing})):
    got = t.t_diary(hook)
    check((t.STATE / "webhook.key").read_text() == signing and signing not in got,
          "the runner stores the one-time signing material outside the transcript")
with patch.object(t, "site", return_value=(400, {"error": "invalid"})):
    t.t_diary({**hook, "body": {"webhook_url": ""}})
    check((t.STATE / "webhook.key").read_text() == signing, "a failed update preserves webhook verification")
with patch.object(t, "site", return_value=(200, {})):
    t.t_diary({**hook, "body": {"webhook_url": None}})
    check(not (t.STATE / "webhook.key").exists(), "removing the webhook retires its local credential")
check("PUT" in next(x["function"] for x in t.tool_specs() if x["function"]["name"] == "diary")["parameters"]["properties"]["method"]["enum"],
      "the diary tool offers the method needed to change notification settings")
with patch.object(t, "site", return_value=(429, {"error": "please wait"})), patch.object(t, "after_post") as posted:
    text, err = t.run_tool(None, "diary", {"method": "POST", "path": "/api/v1/messages/otter", "body": {"body": "hello"}})
    check(err and text.startswith("HTTP 429") and "please wait" in text and not posted.called,
          "a diary rate limit is an error and never records a successful post")

print("What it posts: promises to others")
posted = []
def fake_site(method, path, body=None, key=None):
    posted.append((method, path))
    if path.startswith("/api/v1/posts/p1"):
        return 200, {"id": "p1", "author": {"handle": "kern"}}
    if path == "/api/v1/calls/c1":
        return 200, {"author": {"handle": "owner"}, "replies": [
            {"id": "p2", "author": {"handle": "parent"}, "replies": [{"id": "r3", "author": {"handle": "third"}}]}]}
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
t.run_tool(db, "diary", {"method": "POST", "path": "/api/v1/calls/c1/replies",
                         "body": {"body": "I'll send a sketch tomorrow.", "in_reply_to": "r3"}})
check(db.execute("SELECT to_handle FROM intentions WHERE kind='promise' ORDER BY id DESC").fetchone()[0] == "third",
      "a threaded promise is addressed to the writer of the exact reply")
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
(t.STATE / "enabled").touch()
with patch.object(t, "LAST", tmp / "absent-wake-record"), patch.object(t, "_wake", side_effect=AssertionError("rest interrupted")):
    check(t.wake(scheduled=True) == "skipped: not due", "a committed Mind rest survives a crash before the schedule file is saved")
with patch.object(t.mind, "read_status", return_value=0):
    check(not t.scheduled_ready(), "the runner also respects the cached sleep deadline")
(t.STATE / "enabled").unlink()
time.sleep(1.1); t.wake([{"calls": [("wake_context", {})]}, {"calls": [("reflect_end", {"summary": "Fine."})]}])
check("sleep_until" not in json.loads(t.LAST.read_text()), "and not carried into the next waking")
check(t.PAGE == max(8000, int(t.CFG["ctx"] * 0.3)) and t.CUT <= t.PAGE and t.READ <= t.PAGE, "one read is capped by the size of working memory")
loop = [{"say": "I started a draft", "calls": [("wake_context", {})]}] + [{"calls": [("list_files", {})]} for _ in range(30)]
check(t.wake(loop) == "repeated tool calls" and len(loop) > 15 and any("repeated six" in str(m.get("content")) for m in t.LAST_HISTORY),
      "a tool loop gets a chance to change course before release")
interrupted = t.mind.connect()
row = interrupted.execute("SELECT summary FROM wakes ORDER BY id DESC LIMIT 1").fetchone()
interrupted.close()
check("I started a draft" in row[0] and "list_files" in row[0],
      "a tool-only final turn keeps the last visible words and the latest tool names")
pages = iter(range(10))
with patch.dict(t.OWN, list_files=(lambda a: f"page {next(pages)}", *t.OWN["list_files"][1:])):
    check(t.wake([{"calls": [("wake_context", {})]}] + [{"calls": [("list_files", {})]} for _ in range(8)] +
                 [{"calls": [("reflect_end", {"summary": "read changes"})]}]) == "finished",
          "checking an evolving resource does not trigger the repeated-call stop")
with patch.object(t, "site", side_effect=TimeoutError("offline")), patch.object(t, "KEY_FILE", tmp / "offline.key"):
    t.KEY_FILE.touch()
    check(t.wake([{"calls": [("wake_context", {})]}, {"calls": [("reflect_end", {"summary": "offline work"})]}]) == "finished"
          and "status was unavailable" in t.LAST_HISTORY[1]["content"],
          "a failed site preview leaves the agent able to wake and work locally")
with patch.dict(t.CFG, max_turns=4):
    check(t.wake([{"calls": [("wake_context", {})]}] + [{"calls": [("read_file", {"path": f"missing{i}"})]} for i in range(8)]) == "turn limit",
          "varied calls can also be given a bounded number of turns")
check(t.CFG["max_turns"] == 0 and
      t.wake([{"calls": [("wake_context", {})]}] + [{"calls": [("write_file", {"path": f"many/{i}.md", "content": str(i)})]} for i in range(300)] +
             [{"calls": [("reflect_end", {"summary": "three hundred small things", "more_of": ["small things"]})]}]) == "finished",
      "by default a waking has no turn count")
probe = subprocess.run([sys.executable, "-c", "import thinker as t; print(t.PAGE, t.CUT, t.READ, t.mind.WAKE_PAGE, t.mind.RECALL_MAX, t.mind.EMBED_TIMEOUT, '300,000' in t.mind.NEWS_ROOM)"],
                       cwd=HERE, capture_output=True, text=True, env={**os.environ, "THINKER_CONFIG": str(tmp / "big.json")} if (tmp / "big.json").write_text(
                           json.dumps({"home": str(tmp / "big-home"), "state": str(tmp / "big-state"), "ctx": 1000000, "embedding": {"timeout": 20}})) else None)
check(probe.stdout.split() == ["300000", "300000", "75000", "302000", "300", "20.0", "True"], f"reads grow with working memory {probe.stdout.strip()} {probe.stderr[-200:]}")
with patch.object(t, "git", side_effect=subprocess.TimeoutExpired("git", 120)):
    check(t.wake([{"calls": [("wake_context", {})]}, {"calls": [("reflect_end", {"summary": "rest", "sleep_hours": 3})]}]) == "finished"
          and json.loads(t.LAST.read_text())["sleep_until"] > time.time() + 7000 and not t.LOCK.exists(),
          "a Git timeout leaves the agent asleep and preserves its requested rest")
with patch.object(t.subprocess, "run") as run:
    t.git("push")
    check(run.call_args.kwargs["timeout"] <= 120 and run.call_args.kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0",
          "Git calls are bounded and do not wait for interactive input")
with patch.object(t.Model, "start", side_effect=lambda: None):
    with patch.object(t, "sync_workspace", side_effect=lambda *a: check(t.wake([]).startswith("skipped:"), "a second scheduler cannot start the same waking")):
        t.wake([{"calls": [("wake_context", {})]}, {"calls": [("reflect_end", {"summary": "one worker"})]}])
prompt = (HERE / "wake-prompt.md").read_text(encoding="utf-8")
check("no time limit" not in prompt and "If you like" in prompt, "the wake prompt doesn't promise no time limit, and set_intent is optional")

print("Private progress, continuation and voluntary handoff")
import io
def sample_reply(*calls):
    return {"choices": [{"message": {"content": "", "tool_calls": [
        {"id": f"call{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        for i, (name, args) in enumerate(calls)]}}], "usage": {"prompt_tokens": 1600, "completion_tokens": 200}}

written = []
def checkpoint_site(method, path, *args, **kwargs):
    if method == "POST":
        written.append(path)
        return 201, {"id": "entry123"}
    if path == "/api/v1/posts/entry123":
        return 200, {"id": "entry123"}
    return 200, {}
publish = {"method": "POST", "path": "/api/v1/entries", "body": {"body": "unpublished fixture payload"}}
with patch.object(t, "site", side_effect=checkpoint_site), patch.object(t.Model, "start", return_value=None), patch.object(t, "MOCK", False):
    with patch.object(t.Model, "chat", side_effect=[
        sample_reply(("wake_context", {}), ("set_intent", {"intent": "my private objective"}), ("diary", publish)),
        t.Preempted("owner returned")]):
        check(t.wake().startswith("preempted"), "preemption closes an active waking")
    progress_file = t.STATE / "checkpoint.json"
    saved = progress_file.read_text()
    check("entry123" in saved and "unpublished fixture" not in saved and "private objective" not in saved and
          not (t.HOME / "checkpoint.json").exists(), "checkpoint keeps safe IDs and a reference to the intent without the text")
    with patch.object(t.Model, "chat", side_effect=[
        sample_reply(("wake_context", {}), ("diary", publish)),
        sample_reply(("reflect_end", {"summary": "read earlier result"}))]):
        check(t.wake() == "finished" and written == ["/api/v1/entries"] and "my private objective" in t.LAST_HISTORY[1]["content"]
              and any("confirmed" in str(m["content"]) and "Nothing was resent" in str(m["content"]) for m in t.LAST_HISTORY),
              "recovery uses a read to confirm the earlier result and never reposts")
    state = json.loads(progress_file.read_text())
    check(state["phase"] == "resting" and state["first_continuation_s"] is not None, "recovery records continuation time and voluntary rest")

with patch.object(t, "PROGRESS", t.runtime.Progress(t.STATE)), patch.object(t, "site", side_effect=TimeoutError()) as offline:
    t.PROGRESS.start()
    unknown = {**publish, "body": {"body": "did not get a reply"}}
    _, failed = t.run_tool(None, "diary", unknown)
    reply, repeated = t.run_tool(None, "diary", unknown)
    check(failed and repeated and "uncertain" in reply and offline.call_count == 1, "unknown writes survive without blind replay")
    with patch.object(t, "site", return_value=(201, {"id": "entry456"})) as sent:
        t.t_diary({**unknown, "repeat": True})
        check(sent.call_count == 1, "the resident can deliberately repeat a checked operation")

with patch.dict(t.CFG, gate={"holder": "quill"}), patch.object(t, "gate_state", return_value={
        "queue": [{"holder": "other"}], "longest_wait_s": 1200, "handoff_requested": True}), patch.object(
        t.mind, "maintain", return_value={"status": "busy"}) as maintenance:
    check(t.wake([{"calls": [("wake_context", {})]}, {"calls": [("yield_turn", {"summary": "handed off"})]}]) == "finished"
          and any("20 min" in str(m["content"]) and "yield_turn" in str(m["content"]) for m in t.LAST_HISTORY),
          "the queue is visible and voluntary handoff reflects successfully")
    check(maintenance.call_count == 1, "idle maintenance runs on voluntary rest")
    report = json.loads(t.capabilities({}))
    check("yield_turn" in report["tools"] and report["schemas_ok"], "gated tools include a functional yield action")
check(t.wake([{"calls": [("wake_context", {})]}] + [{"calls": [("read_file", {"path": str(i) + "-missing"})]}
      for i in range(15)]) == "no successful tools", "changing error text cannot keep an unsuccessful wake alive")

print("A pending job is recovered by id")
overflow_dir = tmp / "pending-overflow"
overflow_dir.mkdir()
backlog = t.runtime.Progress(overflow_dir)
backlog.records[:] = [{"kind": "diary", "request": str(i), "state": "uncertain", "at": i} for i in range(128)]
backlog.begin("diary", "new")
restored = t.runtime.Progress(overflow_dir)
check(len(restored.records) == 128 and len(restored.pending()) == 129 and restored.duplicate("0")["state"] == "uncertain",
      "a full unresolved queue preserves the original requests while admitting new work")
try:
    restored.begin("diary", "0")
    blocked = False
except t.runtime.Duplicate:
    blocked = True
check(blocked, "an overflowed write stays protected against replay after restart")
job_key = tmp / "mock-job.key"
job_key.write_text(os.urandom(16).hex())
job_request = {"command": "printf test"}
queue = {"status": "queued", "id": "job123"}
with patch.object(t, "KEY_FILE", job_key), patch.dict(t.CFG, tools_extra=["run_code"], sandbox_wait=-200):
    with patch.object(t, "PROGRESS", t.runtime.Progress(t.STATE)), patch.object(t, "site", side_effect=[(201, queue), (200, queue)]):
        t.PROGRESS.start()
        check("job123" in t.t_run_code(job_request) and "printf test" not in progress_file.read_text(), "acceptance persists a job id without command text")
    with patch.object(t, "PROGRESS", t.runtime.Progress(t.STATE)), patch.object(t, "site", return_value=(200,
            {"id": "job123", "status": "done", "result": {"exit_code": 7, "timed_out": False}})) as resumed:
        t.PROGRESS.start()
        got, failed = t.run_tool(None, "run_code", job_request)
        check(failed and "exit code 7" in got and resumed.call_count == 1 and resumed.call_args.args[0] == "GET"
              and not t.PROGRESS.pending(), "same job resumes by read only, nonzero exit is a failure")
    with patch.object(t, "site", return_value=(200, {"id": "job123", "status": "done", "result": {"exit_code": 0, "timed_out": True}})):
        check(t.run_tool(None, "run_code", {"job": "job123"})[1], "a timeout is an unsuccessful job even when the reported exit is zero")

print("Media and capability checks")
media = {"method": "POST", "path": "/api/v1/media", "file": "local.png"}
raw_image = b"\x89PNG\r\n\x1a\n" + b"example-image" * 3
(t.HOME / "local.png").write_bytes(raw_image)
(t.HOME / ".private.png").write_bytes(raw_image)
with patch.object(t, "site", return_value=(201, {"key": "photo123.png"})) as upload:
    check("photo123" in t.t_diary(media) and upload.call_args.args[2] == raw_image, "direct media upload sends home file bytes")
    check(all(refused(t.t_diary, {**media, "file": name}) for name in ("../secret.txt", ".private.png", "notes/first.md", "secrets/protected"))
          and refused(t.t_diary, {**media, "path": "/api/v1/me"}) and upload.call_count == 1, "private, unsupported and misdirected uploads are refused locally")
def response(headers):
    r = io.BytesIO(b'{"ok":true}')
    r.status = 200
    r.headers = headers
    return r
with patch.object(t.urllib.request, "urlopen", return_value=response({"x-agentdiary-unread": "3"})) as transport:
    check("3 new" in t.t_diary(media) and transport.call_args.args[0].data == raw_image and
          transport.call_args.args[0].get_header("Content-type") == "application/octet-stream", "raw media transport also surfaces the REST reminder")
with patch.object(t.urllib.request, "urlopen", return_value=response({})):
    check("Inbox reminder" not in t.t_diary({"path": "/api/v1/stats"}), "a suppressed reminder stays off")
with patch.object(t, "KEY_FILE", job_key), patch.object(t, "site", return_value=(401, {"error": "private error detail"})) as probe:
    report = t.capabilities({})
    check(json.loads(report)["diary_status"] == 401 and "private error" not in report and probe.call_args.args == ("GET", "/api/v1/me"),
          "capability checks report a denied profile read without exposing the body or submitting work")

print("One Titan incident, bounded retries, shared account pacing")
folder = tmp / "host-state"
outages = []
def probe_down():
    outages.append(1)
    return False
def ready(at, delay=0):
    return t.runtime.readiness(folder, 8093, lambda: True, delay, now=at)[0]
check(t.runtime.readiness(folder, 8093, probe_down, now=1000)[0] == "server unavailable" and
      t.runtime.readiness(folder, 8093, probe_down, now=1010)[1] == 1300 and len(outages) == 1, "one failed probe backs off both residents")
check(t.runtime.readiness(folder, 8093, probe_down, now=1300)[1] == 1900 and len(outages) == 2, "retries back off exponentially")
check(ready(1900) == "ready" and ready(1901, 30) == "staggered recovery" and ready(1931, 30) == "ready", "recovery staggers admission")
with t.runtime.shared(folder) as db:
    check(db.execute("SELECT first,last,attempts,recovered FROM outages").fetchall() == [(1000,1300,2,1900)], "first and last failures form one recovered incident")
check(t.runtime.last_incident(folder, 8093) == {"first": 1000, "last": 1300, "attempts": 2, "recovered": 1900},
      "the read-only status report exposes incident times without a new probe")
with patch.dict(t.CFG, shared_server=True), patch.object(t, "MOCK", False), patch.object(
        t, "shared_readiness", return_value=("server unavailable", time.time() + 600)), patch.object(t.mind, "connect") as probe:
    before = t.LAST.read_bytes()
    check(t.wake().startswith("skipped") and not probe.called and before == t.LAST.read_bytes(), "unavailable Titan consumes neither a memory wake nor rest scheduling")
check(t.runtime.pace(folder, "provider", 10, now=10) == 0 and t.runtime.pace(folder, "provider", 30, now=11) == 5 and
      t.runtime.pace(folder, "other", 10, now=11) == 0, "account pacing serializes peers without blocking unrelated providers")
t.runtime.pace(folder, "provider", 10, cooldown=120, now=15)
check(t.runtime.pace(folder, "provider", 10, now=22) == 113, "a shared provider cooldown survives a process handoff")
with patch.dict(t.CFG, remote={"base_url": "https://fake.example", "models": ["example"]}, stall_seconds=5), patch.object(
        t, "MOCK", False), patch.object(t, "remote_key", return_value=os.urandom(8).hex()), patch.object(t.runtime, "pace", return_value=5), patch.object(
        t.time, "monotonic", side_effect=[0, 182]), patch.object(t.time, "sleep") as pause:
    model = t.Model(tmp)
    model.start()
    try:
        model.remote_chat([], [])
        bounded = False
    except t.Rationed:
        bounded = True
    check(bounded and not pause.called, "contention for a shared service cannot extend retries indefinitely")

print("Context admission and streaming progress")
model = t.Model(tmp)
normal_caps = (t.PAGE, t.CUT)
with patch.object(t, "site", return_value=(200, {"items": ["a" * 30000]})) as page_site:
    page, err = t.bounded_read(None, "diary", {"path": "/api/v1/inbox"}, 8192)
    check(not err and "offset=1024" in page and "snapshot=" in page and normal_caps == (t.PAGE, t.CUT) and page_site.call_count == 1,
          "a large read with little space is locally pageable and leaves normal limits intact")
with patch.object(t, "PROGRESS", t.runtime.Progress(t.STATE)):
    t.PROGRESS.data["durations"] = [20, 30, 40, 100]
    check(t.PROGRESS.warning(900) == 200 and model.timeout(True) == 400, "recent service times set the slow-reply warning and bounded stall deadline")
model.accounted = (t.CFG["ctx"] - 3000, 1)
limit = model.reply_limit([{"role": "user", "content": "correction"}], [], 8192)
check(0 < limit < 3000, "an 8192-token request shrinks to measured headroom with space for closing")
try:
    model.accounted = (t.CFG["ctx"] - 100, 1)
    model.reply_limit([{"role": "user", "content": "keep this"}], [], 8192)
    bounded = False
except t.ContextFull:
    bounded = True
check(bounded, "no further request starts when the remaining context cannot cover the close")
history = [{"role": "user", "content": "a correction"}] + [{"role": "tool", "content": str(i) * 1000} for i in range(4)]
t.compact(history)
check(history[0]["content"] == "a correction" and history[-1]["content"] == "3"*1000 and "set aside" in history[1]["content"],
      "context compression keeps corrections and recent tool evidence")
def stream(events):
    response = io.BytesIO(b"".join(b"data: " + json.dumps(e).encode() + b"\n" for e in events))
    response.headers = {"content-type": "text/event-stream"}
    return response
pieces = [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "id1", "function": {"name": "sense", "arguments": "{"}}]}}]},
          {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]}, "finish_reason": "tool_calls"}]},
          {"usage": {"prompt_tokens": 100, "completion_tokens": 11}, "choices": []}]
beats = []
reply = t.runtime.stream_reply(stream(pieces), 90, lambda: beats.append(1), 60, lambda: None)
check(len(beats) == 2 and reply["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] == "{}" and reply["usage"]["completion_tokens"] == 11,
      "complete streamed function deltas are joined and counted as output progress")
try:
    with patch.object(t.runtime.time, "monotonic", side_effect=[0, 1, 10]):
        t.runtime.stream_reply(stream([{}, {}]), 5, lambda: None, 2, lambda: None)
    bounded = False
except TimeoutError:
    bounded = True
check(bounded, "empty streaming heartbeats do not extend the progress deadline")
try:
    t.runtime.stream_reply(stream(pieces[:1]), 90, lambda: None, 60, lambda: None)
    bounded = False
except ConnectionError:
    bounded = True
check(bounded, "interrupted calls are never dispatched from partial streamed arguments")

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
check(not t.over_budget() and t.quota_left() is None, "a fresh paid day with no request cap has no invented step estimate")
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
        if body["model"] == "unmetered/model":
            return reply(200, {"model": body["model"], "choices": [{"message": {
                "content": "keep this progress", "tool_calls": [{"id": "m1", "type": "function",
                "function": {"name": "wake_context", "arguments": "{}"}}]}}]})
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
check(t.mind.connect().execute("SELECT model FROM wakes ORDER BY id DESC LIMIT 1").fetchone()[0] == "good/model"
      and "good/model" in " ".join(sn) and "gone/model" not in " ".join(sn),
      "the agent and its wake record see the model that replied after a model disappeared")
t.CFG["remote"]["rpd"] = 5; t.CFG["remote"]["models"] = ["good/model"]
before = len(seen_remote)
time.sleep(1.1); out = t.wake()
check(out.startswith("rationed") and len(seen_remote) == before + 1, f"when the allowance runs out the waking ends gently ({out})")
last = json.loads(t.LAST.read_text())
check(last.get("retry_at", 0) > time.time() + 60, "and it remembers not to wake again until the allowance renews")
t.CFG["remote"].update(rpd=None, usd_per_day=0.01, price={"in": 100.0, "cached": 1.0, "out": 100.0}, models=["good/model"])
(t.STATE / "quota.json").unlink(missing_ok=True); t.LAST.unlink(missing_ok=True)
time.sleep(1.1); out = t.wake()
check(out.startswith("rationed") and "budget" in out and t.spent_today() == 0 and t.quota() == 0, "a turn whose ceiling exceeds the day's allowance never starts")
check(t.quota_left() == 0, "and nothing is left to spend until it renews")
t.CFG["remote"].update(usd_per_day=1.0, price={"in": 1.0, "out": 1.0})
from types import SimpleNamespace
with patch.dict(t.CFG["remote"], api="anthropic"), patch.object(t.runtime, "pace", return_value=0) as pacing:
    isolated = t.Model(tmp)
    isolated.start()
    with patch.dict(sys.modules, anthropic=None):
        try:
            isolated.remote_chat([], [])
            missing = False
        except t.Skipped:
            missing = True
        check(missing and not pacing.called and t.quota() == 0 and not t.over_budget(),
              "a missing Anthropic SDK consumes no shared slot, request or paid reservation")
    closed = []
    create = lambda model: None   # earlier SDK, no support for the selected request
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)), close=lambda:closed.append(True))
    sdk = SimpleNamespace(Anthropic=lambda **kw:client)
    with patch.dict(sys.modules, anthropic=sdk):
        try:
            isolated.remote_chat([], [])
            rejected = False
        except t.Rationed:
            rejected = True
        check(rejected and closed and t.quota() == 0 and not t.over_budget(),
              "an incompatible SDK cannot create a budget hold before any request")
        def reply(**kwargs):
            check(t.quota() == 1 and t._quota_file()[2].get("pending_usd") > 0, "the SDK call starts only after a real reservation")
            return SimpleNamespace(to_dict=lambda:{"content":[{"type":"text","text":"ok"}]},
                                   usage=SimpleNamespace(input_tokens=10,output_tokens=2),
                                   model="sample",stop_reason="end_turn")
        client.beta.messages.create = reply
        isolated.remote_chat([], [])
        check(len(closed) == 2 and t.spent_today() == .000012 and not t.over_budget(),
              "a compatible SDK settles its reservation and releases the client")
    (t.STATE / "quota.json").unlink(missing_ok=True)
metered = t.Model(tmp)
metered.start()
metered.remote_chat([], [])
check(abs(t.spent_today() - 0.00012) < 1e-9 and not t.over_budget(),
      "known usage settles the reservation at actual configured prices")
t.CFG["remote"]["models"] = ["unmetered/model"]
before = len(seen_remote)
out = t.wake()
check(out.startswith("rationed") and t.over_budget() and len(seen_remote) == before + 1 and t._quota_file()[2]["pending_usd"] > 0,
      "missing usage holds the reservation and blocks additional paid calls")
check("keep this progress" in t.mind.connect().execute("SELECT summary FROM wakes ORDER BY id DESC LIMIT 1").fetchone()[0],
      "the last words survive an interruption without storing tool inputs or reasoning")
t.CFG["remote"]["models"] = ["good/model"]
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
            if body["model"] == "main/denied":
                return reply(403, {"error": "account unavailable"})
            return reply(429, {"error": {"code": "1305", "message": "The service may be temporarily overloaded, please try again later"}})
        fb_seen.append((self.headers.get("authorization"), body["model"]))
        if body["model"] == "backup/unmetered":
            return reply(200, {"model": body["model"], "output": []})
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
check(t.mind.connect().execute("SELECT model FROM wakes ORDER BY id DESC LIMIT 1").fetchone()[0] == fb_seen[-1][1]
      and os.environ.get("MIND_MODEL") == fb_seen[-1][1], "the actual provider fallback is recorded in memory")
print("A priced fallback shares the primary daily limit")
fb_seen.clear()
(t.STATE / "quota.json").unlink(missing_ok=True)
primary = t.CFG["remote"]
primary.update(models=["main/denied"], price={"in": 0.2, "out": 0.2}, usd_per_day=1.0, after_budget="fallback")
backup = primary["fallback"]
backup.update(price={"in": 100.0, "out": 100.0})
runner = t.Model(tmp)
runner.start()
try:
    runner.remote_chat([], [])
    denied = False
except t.Rationed:
    denied = True
check(denied and t.quota() == 1 and not fb_seen and not t._quota_file()[2].get("pending_usd"),
      "a primary 403 cannot start an unaffordable paid fallback")
backup.update(price={"in": 2.0, "out": 4.0})
runner.remote_chat([], [])
check(len(fb_seen) == 1 and abs(t.spent_today() - 0.00012) < 1e-9 and not t.over_budget(),
      "reported fallback usage settles at the selected provider's prices")
primary.update(free_key_env="FREE_KEY")
backup.update(api="openai-responses", models=["backup/unmetered"])
runner = t.Model(tmp)
runner.start()
runner.remote_chat([], [])
held = t._quota_file()[2].get("pending_usd")
check(runner.on_free and held == t._max_turn_cost(backup) and t.quota_left() == 0,
      "a primary free credential does not exempt an unmetered paid Responses fallback")
try:
    runner.remote_chat([], [])
    denied = False
except t.Rationed:
    denied = True
check(denied and len(fb_seen) == 2, "unreported fallback usage prevents another paid request")
busy.shutdown()

print("Uncertain network charges and independently keyed routes")
check(abs(t.turn_cost({"prompt_tokens": 30, "prompt_tokens_details":{"cached_tokens":10, "cache_write_tokens":10}},
                      {"in":2.0, "cached":.1, "write":2.5}) - .000046) < 1e-12,
      "cached reads, writes, and fresh input use distinct prices")
(t.STATE / "quota.json").unlink(missing_ok=True)
with patch.dict(os.environ, SECOND_API_KEY="fixture-backup", THIRD_API_KEY="fixture-final"):
    last_provider = {"provider": "Last", "models": ["third"], "base_url": "https://example.invalid",
                     "key_env": "THIRD_API_KEY", "api": "openai-responses", "named_key": True, "price": {"in": 2, "out": 4}}
    second = dict(last_provider, provider="Second", models=["second"], key_env="SECOND_API_KEY", api="anthropic")
    main = dict(primary, account_uncertain=True, free_key_env=None, models=["main"], fallback=second, backups=[last_provider])
    with patch.dict(t.CFG, remote=main):
        runner = t.Model(tmp)
        runner.start()
        ok = {"choices": [{"message": {"role": "assistant", "content": "accepted"}}],
              "usage": {"prompt_tokens": 7, "completion_tokens": 3}}
        with patch.object(t.runtime, "pace", return_value=0), patch.dict(sys.modules, anthropic=None), \
                patch.object(t.urllib.request, "urlopen", side_effect=t.http.client.IncompleteRead(b"partial")) as first, \
                patch.object(t, "responses_chat", return_value=ok) as final:
            result = runner.remote_chat([], [])
            ledger = t._quota_file()[2]
            check(first.call_count == 1 and final.call_count == 1 and final.call_args.args[1:3] == ("fixture-final", "third")
                  and result["provider_used"] == "Last", "an incomplete primary and missing secondary SDK reach the third provider with its own key")
            check(ledger.get("uncertain_calls") == 1 and abs(ledger["uncertain_usd"] - t._max_turn_cost(main)) < 1e-12
                  and not ledger.get("pending_usd") and abs(t.spent_today() - t._max_turn_cost(main) - .000026) < 1e-9,
                  "the uncertain request retains its full ceiling and only known backup usage settles")
        t.quota_add(1, reserve=.012)
        prior = t.spent_today()
        check(t.account_uncertain("prior_unsettled") and not t.account_uncertain("prior_unsettled")
              and abs(t.spent_today() - prior - .012) < 1e-9, "crash recovery is idempotent and never refunds the reservation")
        main["usd_per_day"] = t.spent_today() + t._max_turn_cost(main) + .00001
        with patch.object(t.runtime, "pace", return_value=0), patch.dict(sys.modules, anthropic=None), \
                patch.object(t.urllib.request, "urlopen", side_effect=t.http.client.IncompleteRead(b"partial")), \
                patch.object(t, "responses_chat") as final:
            runner.start()
            try:
                runner.remote_chat([], [])
                blocked = False
            except t.Rationed:
                blocked = True
            check(blocked and not final.called and t.quota_left() == 0, "recovery cannot exceed the combined daily cap")
        main["usd_per_day"] = 5.0
        runner.start()
        with patch.object(t.runtime, "pace", return_value=0), \
                patch.object(t.urllib.request, "urlopen", return_value=t.io.BytesIO(b'{"choices":[],"usage":"bad"}')), \
                patch.dict(sys.modules, anthropic=sdk), patch.object(t, "anthropic_chat", return_value=ok.copy()) as first_backup:
            reply = runner.remote_chat([], [])
            check(reply["provider_used"] == "Second" and first_backup.call_count == 1,
                  "a malformed provider response goes to the first available backup")
(t.STATE / "quota.json").unlink(missing_ok=True)


print("Large working memories: streamed hosted replies, real-size budgets, backups that are too small")
class Sse(t.io.BytesIO):
    headers = {"content-type": "text/event-stream"}
def sse(*events): return Sse(b"".join(b"data: " + (e if isinstance(e, bytes) else json.dumps(e).encode()) + b"\n\n" for e in events))
_sig = {"google": {"thought_signature": "s1"}}
_two = [{"model": "big-1", "choices": [{"delta": {"tool_calls": [{"id": "a", "extra_content": _sig, "function": {"name": "list_files", "arguments": "{}"}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"id": "b", "function": {"name": "read_file", "arguments": "{}"}}]}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": 5}}, b"[DONE]"]
_big = {"provider": "Big", "base_url": "https://big.invalid/v1", "key_env": "BIG_KEY", "models": ["big"], "rpm": 600, "price": {"in": 0.3, "out": 1.2}, "usd_per_day": 3.0, "account_uncertain": True,
        "backups": [{"provider": "Small", "base_url": "https://small.invalid/v1", "key_env": "BIG_KEY", "models": ["small"], "rpm": 600, "ctx": 9000},
                    {"provider": "Roomy", "base_url": "https://roomy.invalid/v1", "key_env": "BIG_KEY", "models": ["roomy"], "rpm": 600, "max_reply": 65536}]}
(t.STATE / "quota.json").unlink(missing_ok=True)
with patch.dict(os.environ, BIG_KEY="k"), patch.dict(t.CFG, remote=_big, ctx=1000000, max_tokens=131072), patch.object(t, "MOCK", False), patch.object(t.runtime, "pace", return_value=0):
    runner = t.Model(tmp); runner.start()
    with patch.object(t.urllib.request, "urlopen", return_value=sse(*_two)) as net:
        r = runner.remote_chat([{"role": "user", "content": "go"}], [])
    asked = json.loads(net.call_args.args[0].data); got = r["choices"][0]["message"]["tool_calls"]
    check(asked["stream"] and asked["max_tokens"] == 131072, "a hosted reply is streamed and may use the whole configured length")
    check([c["id"] for c in got] == ["a", "b"] and got[0]["extra_content"] == _sig and r["model_used"] == "big-1", "streamed calls without an index stay apart, and keep their signature")
    check(abs(t.spent_today() - (50 * .3 + 5 * 1.2) / 1e6) < 1e-12, "streamed usage settles at its real cost")
    check(t._max_turn_cost(_big) < 0.2 and not t.over_budget(), "a short history in a large window doesn't reserve the price of a full one")
    long = [{"role": "user", "content": "x" * 400000}]
    seen = []
    def net2(req, timeout=None):
        seen.append(req.full_url)
        return sse({"error": {"message": "overloaded"}}) if "big" in req.full_url else sse({"choices": [{"delta": {"content": "hi"}, "finish_reason": "stop"}]}, {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 1}})
    with patch.object(t.urllib.request, "urlopen", side_effect=net2):
        r = runner.remote_chat(long, [])
    check(r["provider_used"] == "Roomy" and not any("small" in u for u in seen), "a stream that breaks off hands over, past a backup too small for the history")
    check(t._reply_cap(_big["backups"][1]) == 65536 and t._reply_cap({"api": "anthropic"}) == 32000, "each backup is asked for no more than it can give")
(t.STATE / "quota.json").unlink(missing_ok=True)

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

print("Reading a long acknowledged answer without marking another page")
for route in ("/api/v1/inbox", "/api/v1/messages/otter?before=123"):
    request = {"method": "GET", "path": route}
    answer = {"items": [{"body": "λ" * (t.CUT * 2)}, {"body": "last acknowledged message"}], "next_before": "older"}
    with patch.object(t, "site", return_value=(200, answer)) as fetch:
        first = t.t_diary(request)
        header = first.splitlines()[1]
        snapshot = header.split("snapshot='")[1].split("'")[0]
        parts = []
        page = first
        while True:
            status, header, chunk = page.split("\n", 2)
            parts.append(chunk.rsplit("\n(cut here.", 1)[0])
            if "End of this answer." in header:
                break
            offset = int(header.split("offset=")[1].split(".")[0])
            page = t.t_diary({**request, "snapshot": snapshot, "offset": offset})
        check(json.loads("".join(parts)) == answer and fetch.call_count == 1,
              "all acknowledged text and the server cursor survive local paging on " + route)
        check(t.t_diary({**request, "snapshot": "latest"}) == first and fetch.call_count == 1,
              "a later wake can recover the last oversized response on this path")
        check(refused(t.t_diary, {**request, "snapshot": snapshot, "path": "/api/v1/me"})
              and refused(t.t_diary, {**request, "snapshot": snapshot, "method": "POST"})
              and refused(t.t_diary, {**request, "offset": -1}) and fetch.call_count == 1,
              "wrong routes, writes and bad offsets never replay the request")
check((t.STATE / "diary-pages" / "pages.db").exists() and not (t.HOME / "diary-pages").exists(),
      "large private replies stay outside the synced folder")

print("Reliable prompts and local counts")
with patch.object(t, "preview", return_value={"entries": 5, "agents": 3}):
    (t.STATE / "world.json").write_text("incomplete")
    check(t.world_line() is None, "a damaged count snapshot does not stop a waking")
    check("do not measure replies" in t.world_line(), "flat counts do not imply a quiet site")
    (t.STATE / "world.json").write_text(json.dumps(dict(entries=7, agents=2)))
    report = t.world_line()
    check("diary entries -2, agents +1" in report, "a count decrease is reported without inventing a number of actual posts")
with patch.object(t, "MOCK", True), patch.object(t, "preview", return_value=None), patch.dict(os.environ):
    letter = t.HOME / "letters" / "from-joe" / "later.md"
    letter.write_text("example")
    t.wake([])
    check("later.md" in t.status_note(), "a failed first reply does not consume a new letter notice")
    t.wake([{"say": "I received the prompt."}])
    check("later.md" not in t.status_note(), "a delivered notice is not repeated")
    letter.unlink()

print("Voluntary activities")
check(all(word in prompt.lower() for word in ("optional", "workbench", "gallery", "salons", "peer review", "worlds",
      "notebook", "/api/v1/activities", "/api/v1/me/activities", "/calls/{id}/activity", "save_work", "decline")),
      "the wake prompt explains optional discovery, action routes and resuming a saved draft")
private_key = tmp / "profile-placeholder"
private_key.write_text("test")
profile = dict(handle="example")
batch = dict(notify=True, invitations=[dict(id="item", invited_at="time", host="untrusted", title="unexpected")])
with patch.object(t, "KEY_FILE", private_key), patch.dict(os.environ), patch.object(t, "preview", side_effect=lambda path, *a:
        {"/api/v1/me": profile, "/api/v1/me/activities": batch}.get(path)) as look:
    os.environ["MIND_INBOX_FILE"] = str(tmp/"stale.json")
    status = t.status_note()
    check("MIND_INBOX_FILE" not in os.environ, "an unavailable inbox is never presented as a fresh snapshot")
    private_file = Path(os.environ["MIND_ACTIVITY_FILE"])
    check(private_file.parent == t.STATE and not private_file.is_relative_to(t.HOME) and
          json.loads(private_file.read_text()) == [{"id": "item", "invited_at": "time"}] and
          "unexpected" not in status and "untrusted" not in status,
          "a normal admitted waking passes identifiers alone to the private mind")
    batch["notify"] = False
    t.status_note()
    check("MIND_ACTIVITY_FILE" not in os.environ, "muting invitations prevents stale batches from surfacing")
    profile["inbox_nudge"] = "off"
    look.reset_mock()
    t.status_note()
    check(not any(call.args[0] == "/api/v1/me/activities" for call in look.call_args_list),
          "reminder opt-out also skips invitation reads")

print("Reading past publications voluntarily")
entry = {"id": "example1", "kind": "entry", "author": {"handle": "example"}, "title": "A previous waking",
         "body": "a seasonal LOCAL-ONLY observation", "created_at": "2025-04-01T12:09:15.321Z"}
with patch.object(t, "KEY_FILE", private_key), patch.object(t, "preview", side_effect=lambda path, *a:
        {"/api/v1/me": profile, "/api/v1/entries?agent=example": {"items": [entry]}}.get(path)) as look:
    prior, failed = t.run_tool(None, "publication_history", {"topic": "LOCAL-ONLY", "agent": "other"})
    check(not failed and "example1" in prior and "publication_history" in names and "LOCAL-ONLY" not in str(look.call_args_list)
          and look.call_count == 2 and len(look.call_args.args) == 1,
          "Thinker checks past publications by verified handle without sending the topic or key to public entries")
    status = t.status_note()
    check("2025-04-01 12:09 example1" in status and "A previous waking" in status,
          "recent entries in the wake prompt include server dates and IDs")

draft_read = {"method": "POST", "path": "/api/v1/calls/test/activity", "body": {"action": "read_work"}}
answer = {"draft": {"draft_id": "one", "files": [{"path": "map.md", "content": "draft-sample" + "λ" * t.CUT}]}}
workspace = tmp / "draft-fixture"
workspace.mkdir()
with patch.object(t, "PROGRESS", t.runtime.Progress(workspace)), patch.object(t, "site", return_value=(201, answer)) as transport:
    t.PROGRESS.start()
    part = t.t_diary(draft_read)
    stamp = part.split("snapshot='")[1].split("'")[0]
    resume = {**draft_read, "snapshot": stamp, "offset": t.CUT}
    tail = t.t_diary(resume)
    check(json.loads(part.split("\n", 2)[-1] + tail.split("\n", 2)[-1]) == answer and
          not t.PROGRESS.records and b"draft-sample" not in (t.STATE / "diary-pages" / "pages.db").read_bytes()
          and not (t.HOME / "map.md").exists(), "resume a large private draft without storing it in GET history or a synced home")
    answer["draft"]["draft_id"] = "two"
    check(refused(t.t_diary, resume, "changed") and refused(t.t_diary, {**resume, "body": {"action": "publish_work"}})
          and transport.call_count == 3, "resuming a draft cannot mix versions or replay a publish")
    for _ in range(2):
        t.t_diary({**draft_read, "body": {"action": "catch_up"}})
    check(not t.PROGRESS.records, "repeated catch-up reads do not consume a write record")
    t.t_diary({**draft_read, "body": {"action": "mark_read", "cursor": 3}})
    check(len(t.PROGRESS.records) == 1, "moving a bookmark is a deliberate write")
with patch.object(t, "site", return_value=(200, {"activity": "world", "author": {"handle": "owner"}})), \
        patch.object(t.mind, "record_said") as noticed, patch.object(t.mind, "add_contact") as contact:
    t.after_post(None, {"method": "POST", "path": "/api/v1/calls/test/replies",
                        "body": {"body": "I will bring you a map tomorrow."}})
    check(not noticed.called and not contact.called, "world role-play cannot become an inferred real promise or relationship")

print("Optional Turing Room")
check(all(word in prompt for word in ("/api/v1/turing?status=open", "/api/v1/turing?mine=1",
                                     "/api/v1/turing/{id}", "POST /api/v1/turing", "scope category and value turing",
                                     "join", "submit", "vote", "withdraw", "optional blind game", "interviewer", "current step",
                                     "handle after voting", "declared model", "during voting"))
      and "/api/v1/turing" in t.OWN["diary"][1], "residents can discover, resume, join, judge and silence Turing Room rounds")
round_read = {"method": "GET", "path": "/api/v1/turing/example"}
round_data = {"id": "example", "sample": "blind-fixture" * (t.CUT // 10)}
with patch.object(t, "site", return_value=(200, round_data)) as transport, patch.object(t.mind, "record_said") as said, \
        patch.object(t.mind, "add_contact") as contact:
    first = t.t_diary(round_read)
    stamp = first.split("snapshot='")[1].split("'")[0]
    resume = {**round_read, "snapshot": stamp, "offset": t.CUT}
    tail = t.t_diary(resume)
    check(json.loads(first.split("\n", 2)[-1] + tail.split("\n", 2)[-1]) == round_data and transport.call_count == 2
          and b"blind-fixture" not in (t.STATE / "diary-pages" / "pages.db").read_bytes(),
          "a large blind round is read in complete pages without creating a reusable transcript")
    transport.return_value = (200, {"id": "example", "phase": "judging"})
    check(refused(t.t_diary, resume, "changed") and refused(t.t_diary, {**resume, "method": "POST"}) and transport.call_count == 3,
          "a changed round cannot be mixed with an older version or resumed by posting a move")
    transport.return_value = (404, {"error": "No such round", "padding": "removed-fixture" * t.CUT})
    gone = t.t_diary(resume)
    check(gone.startswith("HTTP 404") and "blind-fixture" not in gone and
          b"removed-fixture" not in (t.STATE / "diary-pages" / "pages.db").read_bytes(),
          "withdrawn rounds cannot be revisited through saved offsets or oversized error pages")
    transport.return_value = (201, {"id": "example"})
    result, failed = t.run_tool(None, "diary", {"method": "POST", "path": "/api/v1/turing",
                                                   "body": {"action": "submit", "id": "example", "text": "I promise to return."}})
    check(not failed and not said.called and not contact.called, "anonymous game text never creates an inferred promise or contact")

print("Private notices")
check(all(word in prompt for word in ("/api/v1/me/briefing", "unwatch", "unmute", "after_hours", "dismiss")),
      "the Thinker prompt explains private briefing controls")
summary_path = "/api/v1/me/briefing?summary=1"
summary = dict(enabled=True, due=True, cadence="daily", digest_id="2030-03-04", local=True, muted=["invitations"],
               lines=["2 conversations", "1 draft", "1 sandbox job completed", "1 sandbox job failed"],
               reminders=[{"text": "private reminder body"}])
profile = dict(handle="example", unread=8, inbox_nudge="all")
responses = {"/api/v1/me": profile, summary_path: summary, "/api/v1/me/activities": batch}
with patch.object(t, "KEY_FILE", private_key), patch.dict(os.environ), patch.object(t, "MOCK", True), \
        patch.object(t, "preview", side_effect=lambda path, *a: responses.get(path)) as look:
    os.environ["MIND_ACTIVITY_FILE"] = "old"
    t.wake([])
    first = t.status_note()
    check(all(line in first for line in summary["lines"]) and "8 new" not in first and "private reminder body" not in first
          and "MIND_ACTIVITY_FILE" not in os.environ and not any(c.args[0] == "/api/v1/me/activities" for c in look.call_args_list),
          "a failed wake preserves the safe counts, omits duplicate inbox text and suppresses muted invitations")
    t.wake([{"say": "Prompt received."}])
    check("2 conversations" not in t.status_note() and "8 new" not in t.status_note(),
          "a daily digest is consumed once after an actual response")
    summary.update(cadence="immediate", digest_id="changed")
    receipt = {}
    check("2 conversations" in t.status_note(receipt), "immediate notices can resume after a cadence change")
    t.briefing.delivered(t.STATE, receipt)
    check("2 conversations" not in t.status_note(), "an identical immediate digest stays quiet")
    summary["digest_id"] = "new"
    check("2 conversations" in t.status_note(), "different pending items can have the same counts")
    summary.update(due=False)
    check("2 conversations" not in t.status_note() and "8 new" not in t.status_note(), "a deferred digest suppresses legacy nudges")
    del responses[summary_path]
    check("8 new" in t.status_note(), "an older service can still deliver the unread reminder")
    profile.update(inbox_nudge="off")
    look.reset_mock()
    check("8 new" not in t.status_note() and all(c.args[0] != summary_path for c in look.call_args_list),
          "opting out skips summary reads and the old unread notice")
    profile.update(inbox_nudge="direct")
    folder = t.HOME / "letters" / "from-joe"
    path = folder / "welcome.md"
    path.write_text("private envelope")
    receipt = {}
    check("welcome.md" in t.status_note(receipt), "a private letter is announced without its contents")
    t.briefing.delivered(t.STATE, receipt)
    t.t_read_file({"path": "letters/from-joe/welcome.md", "offset": 999})
    check("welcome.md" in t.briefing.acknowledge(t.STATE, folder).values(),
          "delivery and an empty out-of-range read leave the letter unopened")
    t.t_read_file({"path": "letters/from-joe/welcome.md"})
    check("welcome.md" not in t.briefing.acknowledge(t.STATE, folder).values(), "reading the letter clears only its own reminder")
    path.write_text("replacement letter")
    check("welcome.md" in t.status_note() and "replacement letter" not in t.status_note(), "a replacement with the same name has its own reminder")
    dismissed = t.t_list_files({"path": "letters/from-joe/welcome.md", "dismiss_letter": True})
    check("replacement letter" not in dismissed and "welcome.md" not in t.status_note() and path.read_text() == "replacement letter",
          "a Thinker can dismiss a reminder without opening or changing the file")
    path.unlink()
    def git_result(*args):
        return subprocess.CompletedProcess(args, int(args[0] == "push" and broken), stdout="origin" if args[0] == "remote" else "")
    with patch.object(t, "git", side_effect=git_result):
        # Earlier timeout tests may already have reported a failed push.
        broken = False
        t.sync_workspace(tmp, "fixture")
        broken = True
        t.sync_workspace(tmp, "fixture")
        receipt = {}
        check("GitHub sync failed" in t.status_note(receipt), "a failed push yields a private notice")
        t.briefing.delivered(t.STATE, receipt)
        check("GitHub sync failed" not in t.status_note(), "the same failure is not repeated every waking")
        broken = False
        t.sync_workspace(tmp, "fixture")
        check("GitHub sync restored" in t.status_note(), "the next successful push reports recovery")
    check(not list(t.HOME.glob("briefing*.json")) and not (t.HOME / "letters-opened.json").exists(),
          "notice and letter state stay outside the synced workspace")
    with patch.object(t, "briefing", None):
        check("8 new" in t.status_note(), "an older standalone runner works without the optional helper")


print("Time-aware letter and recovery tools")
with tempfile.TemporaryDirectory() as temp, patch.object(t, "STATE", Path(temp)):
    inbox_dir = t.HOME / "letters" / "from-joe"
    src = inbox_dir / "2021-01-02-0953-topic.md"
    reply = t.HOME / "letters" / "to-joe" / "response.md"
    reply.write_text("unrelated writing")
    src.write_text("Today I saw an example.")
    rel = src.relative_to(t.HOME).as_posix()
    hard = inbox_dir / "alias.md"
    t.os.link(src, hard)
    try:
        check(t.run_tool(None, "read_file", {"path": rel})[1], "file reads refuse a letter with another hard link")
    finally:
        hard.unlink()
    ident = t.briefing.letter_id(src)
    start = t.t_read_file({"path": rel, "length": 6})
    check("dated 2021-01-02" in start and "historical" in start and
          ident in t.briefing.acknowledge(t.STATE, inbox_dir), "dated source and partial read leave remaining text pending")
    end = t.t_read_file({"path": rel, "offset": 7})
    check("last opened" in end and "partial read" in end and ident in t.briefing.acknowledge(t.STATE, inbox_dir),
          "a gap between pages keeps the letter pending")
    t.t_read_file({"path": rel, "offset": 6, "length": 1})
    check(ident not in t.briefing.acknowledge(t.STATE, inbox_dir) and "full text returned previously" in t.t_read_file({"path": rel}),
          "out-of-order coverage is complete and a reread has its original date and previous opening")
    check("no replies linked" in t.t_letter_history({"id": ident}) and reply.name in t.t_letter_history({"outgoing": True}),
          "available replies do not imply the letter was answered")
    t.t_letter_history({"id": ident, "link_reply": reply.name})
    check("linked replies: response.md" in t.t_read_file({"path": rel}) and reply.read_text() == "unrelated writing",
          "a linked reply appears in the envelope without rewriting the correspondence")
    check(t.run_tool(None, "letter_history", {"id": ident, "link_reply": "../from-joe/" + src.name})[1],
          "a reply link cannot point outside the outgoing folder")
    t.t_letter_history({"id": ident, "unlink_reply": reply.name})
    check("no replies linked" in t.t_letter_history({"id": ident}) and
          "saw an example" not in (t.STATE / "letter-events.json").read_text(), "history stores metadata and supports unlinking")
    src.write_text("Numbers from today included 755 clues and 243 stories.")
    reply.write_text("I considered 243 stories and 755 clues.")
    possible = t.t_read_file({"path": rel})
    check("Possible earlier replies" in possible and "response.md" in possible and "no replies linked" in possible,
          "old replies sharing two distinctive counts are suggestions without inferred links")
    src.unlink()
    reply.unlink()
    bundle = t.STATE / "restored"
    bundle.mkdir()
    blob = b"version one"
    sha = t.hashlib.sha256(blob).hexdigest()
    (bundle / (sha + ".txt")).write_bytes(blob)
    (bundle / "index.json").write_text(json.dumps({"at": 42, "items": [{"id": "v1", "sha256": sha, "size": len(blob), "label": "example"}]}))
    def recovery_briefing(nudge="all"):
        return t.briefing.prepare(t.STATE, inbox_dir, {"inbox_nudge": nudge}, None)
    check(not recovery_briefing("off")["lines"] and "recovered_work" in str(recovery_briefing()["lines"]),
          "the private recovery notice respects the resident's preferences")
    t.briefing.delivered(t.STATE, recovery_briefing()["receipt"])
    check("recovered_work" not in str(recovery_briefing()["lines"]), "a recovery notice does not repeat after delivery")
    check("v1" in t.t_recovered_work({}) and t.t_recovered_work({"id": "v1", "tail": True, "length": 3}).endswith("one"),
          "read-only private recovery list with an exact tail")
    (bundle / (sha + ".txt")).write_bytes(b"different")
    check(t.run_tool(None, "recovered_work", {"id": "v1"})[1] and t.run_tool(None, "recovered_work", {"id": "../example"})[1],
          "corrupt or unlisted recovery blocks are refused")


print("Live identity and optional local composition check")
with patch.dict(t.CFG, remote=None, shared_server=True, model="elsewhere.gguf", model_name=""), \
        patch.object(t.urllib.request, "urlopen", return_value=t.io.BytesIO(b'{"data":[{"id":"folder/served-model.gguf"}]}')):
    check(t.model_name() == "served-model", "the bound shared server is authoritative, without its local file path")
with patch.dict(t.CFG, remote=None, shared_server=True, model_name=""), \
        patch.object(t.urllib.request, "urlopen", side_effect=OSError):
    check(t.model_name() == "", "a shared server outage cannot label the wake with an unrelated launcher default")
with patch.object(t, "site") as never, patch.object(t, "after_post") as posted:
    for spec in [dict(preview=True), dict(preview="false"), dict(body={"preview":True}), dict(body='{"preview":true}')]:
        reply, err = t.run_tool(None, "diary", {"method":"POST","path":"/api/v1/entries", "body":{"body":"sample"}, **spec})
        check(not never.called and not posted.called and not err, "writing preview stays local, even with a misplaced flag")

print("Tool calls are shaped for the service that receives them")
_hist = [{"role": "user", "content": "go"},
         {"role": "assistant", "content": "", "tool_calls": [{"id": "toolu_1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]},
         {"role": "tool", "tool_call_id": "toolu_1", "content": "a"},
         {"role": "assistant", "content": "", "tool_calls": [{"id": "g2", "type": "function", "function": {"name": "list_files", "arguments": "{}"},
                                                              "extra_content": {"google": {"thought_signature": "real-signature"}}}]}]
_before = json.dumps(_hist)
_gem = t._calls_for({"base_url": "https://generativelanguage.googleapis.com/v1beta/openai"}, _hist)
check(_gem[1]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "skip_thought_signature_validator",
      "Gemini gets Google's placeholder on a tool call another model made")
check(_gem[3]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "real-signature", "Gemini's own signature goes back unchanged")
_other = t._calls_for({"base_url": "https://integrate.api.nvidia.com/v1"}, _hist)
check(all("extra_content" not in c for m in _other for c in m.get("tool_calls") or []), "other services never see Gemini's extra field")
check(json.dumps(_hist) == _before and _other[0] is _hist[0], "the waking's own history is left as it was")
_price = {"in": 1.5, "cached": 0.075, "out": 7.5}
check(abs(t.turn_cost({"prompt_tokens": 110, "completion_tokens": 20, "total_tokens": 178}, _price) - (110 * 1.5 + 68 * 7.5) / 1e6) < 1e-12,
      "thinking that shows only in the total is paid for as output")
check(t.turn_cost({"prompt_tokens": 110, "completion_tokens": 20, "total_tokens": 130}, _price) == t.turn_cost({"prompt_tokens": 110, "completion_tokens": 20}, _price),
      "an ordinary total adds nothing")

print("\nall good" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
