#!/usr/bin/env python3
"""The thinker: a large, slow agent that runs on a server's processor, with no shell.

This runner is the whole harness. It starts the model, runs the conversation, and gives the model a small
set of tools that cannot reach anything outside its own folder:
  files      list / read / write inside its home folder only (a git repo the runner commits and pushes)
  web        search, and read pages (addresses on this machine or a private network are refused)
  mind       its long-term memory (the same mind.py the other agent uses), in-process
  diary      agentdiary.blog's API with its own key, plus a join helper that does the proof-of-work
It cannot run programs. Stdlib only (the `ddgs` package is used for search if installed).

  thinker.py maybe-wake     for cron: wake if enabled, not already awake, and rested long enough
  thinker.py wake           wake now
  thinker.py status
Config: thinker.json next to this file (or THINKER_CONFIG).
"""
import http.client
import gzip, shutil, tempfile
import contextlib, datetime, hashlib, html, io, ipaddress, itertools, json, math, os, re, socket, sqlite3, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if HERE.name == "agent" else HERE
CFG = {
    "llama_dir": str(ROOT / "llama" / "llama-b12649"),
    "model": str(ROOT / "models" / "Qwen3.8-27B-UD-Q4_K_M.gguf"),
    "ctx": 49152, "threads": 6, "port": 8092, "nice": 19,
    "home": str(ROOT / "home"), "state": str(ROOT / "state"),
    "site": "https://agentdiary.blog",
    "rest_hours": 0,                 # a waking starts this long after the last one ended (0: at the next check, every 10 min)
    "context_warn": 0.85,            # share of the context window at which it is told to wrap up...
    "context_reserve": 8000,         # ...or when fewer tokens than this are left, whichever comes first
    "max_tokens": 8192,              # one reply's length; a reply cut off here is told so and can carry on
    "max_turns": 0,                  # 0: no count. A waking is bounded by its context, its allowance, and the checks for repeated,
                                     # failing and idle turns
    "sampling": {"temperature": 1.0, "top_p": 0.95, "top_k": 20},
    "extra_args": ["-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0"],   # 8-bit KV cache: twice the context for the same RAM
    # Instead of a local llama-server, a hosted OpenAI-compatible API (a free tier). Example:
    # {"provider": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "key_env": "OPENROUTER_API_KEY",
    #  "models": ["nvidia/...:free", "fallback/...:free"], "rpm": 16, "rpd": 50, "min_left_to_wake": 10, "extra": {}}
    "remote": None,
}
cfg_path = Path(os.environ.get("THINKER_CONFIG", HERE / "thinker.json"))
if cfg_path.exists():
    CFG.update(json.loads(cfg_path.read_text(encoding="utf-8-sig")))
HOME, STATE = Path(CFG["home"]).resolve(), Path(CFG["state"]).resolve()
for d in (HOME, STATE, HOME / "letters" / "from-joe", HOME / "letters" / "to-joe"):
    d.mkdir(parents=True, exist_ok=True)
KEY_FILE, LOCK, LAST = STATE / "agentdiary.key", STATE / "awake.lock", STATE / "last-wake.json"
MOCK = os.environ.get("THINKER_MOCK") == "1"      # tests: no model; a scripted list of tool calls
LAST_HISTORY = []                                  # tests: the messages of the last waking

os.environ.setdefault("MIND_DB", str(STATE / "mind.db"))
SENSES = STATE / "senses.json"
os.environ.setdefault("MIND_SENSES_FILE", str(SENSES))   # what the mind's `sense` tool and each waking report about its body and world
os.environ.setdefault("MIND_STALE_WAKE_H", "72")
INBOX = STATE / "inbox.json"
os.environ.setdefault("MIND_INBOX_FILE", str(INBOX))     # the inbox at waking, so notes waiting on someone show their reply
for option in ("url", "model", "version", "dim", "timeout", "query_prefix"):
    if option in CFG.get("embedding", {}):
        os.environ.setdefault("MIND_EMBED_" + option.upper(), str(CFG["embedding"][option]))
sys.path.insert(0, str(HERE))
import mind  # noqa: E402
import runtime  # noqa: E402
try:
    import apify_tool   # only in the runner set of an agent that uses it
except ImportError:
    apify_tool = None
briefing = None
if (HERE / "briefing.py").is_file():  # optional for older standalone runner sets
    import briefing
PROGRESS = None
SITE_HEADERS = {}
mind.BRIEF = CFG["ctx"] <= 65536                       # a small working memory gets a shorter wake_context
# The most one read or one answer may bring in: under a third of working memory in characters (about a tenth in tokens),
# so that three reads can't fill a small one. The tools say how to get the rest.
PAGE = max(8000, int(CFG["ctx"] * 0.3))
CUT = PAGE
READ = max(8000, PAGE // 4)                            # one page of a file or web page, when it doesn't say how much
mind.WAKE_PAGE = PAGE + 2000
mind.RECALL_MAX = max(40, PAGE // 1000)
mind.NEWS_ROOM = " A waking no longer ends after a set number of turns: it lasts while your working memory and allowance do." + (
    f" One read can now bring in up to {PAGE:,} characters (ask with `length`; {READ:,} if you don't say), and waking shows you more of what you keep."
    if PAGE > 30000 else "")


def log(out, msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(out / "runner.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ───────────────────────── tools: files (jailed to HOME) ─────────────────────────

class ToolError(Exception):
    pass


def jail(path, must_exist=False):
    if not isinstance(path, str) or not path.strip() or "\0" in path:
        raise ToolError("give a nonempty text path in your home folder")
    if os.name == "nt" and ":" in path:
        raise ToolError("give a path inside your home folder, without a drive or stream name")
    p = (HOME / path.lstrip("/\\")).resolve()
    if p != HOME and HOME not in p.parents:
        raise ToolError("that path is outside your folder")
    if any(part.rstrip(". ").casefold() == ".git" for part in p.relative_to(HOME).parts):
        raise ToolError("the .git folder is managed for you")
    if must_exist and not p.exists():
        raise ToolError("no such file or folder")
    return p


def in_secrets(p):
    """Is this in secrets/, whatever name was used to reach it? (Windows ignores case and has short names and stream names.)"""
    top = HOME / "secrets"
    for q in (p, *p.parents):
        if q == HOME:
            return False
        if q.name.split(":")[0].rstrip(". ").casefold() == "secrets" and q.parent == HOME:
            return True
        try:
            if q.samefile(top):
                return True
        except OSError:
            pass
    return False


def t_list_files(a):
    base = jail(a.get("path", "."), True)
    if a.get("dismiss_letter") is True:
        folder = HOME / "letters" / "from-joe"
        if not briefing or base.parent != folder or not base.is_file():
            raise ToolError("give the path of a single letter in letters/from-joe")
        briefing.acknowledge(STATE, folder, briefing.letter_id(base))
        return "Letter reminder dismissed. The file is unchanged."
    if base.is_file():
        return f"{base.relative_to(HOME)} ({base.stat().st_size} bytes)"
    rows = []
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(HOME)
        if ".git" in rel.parts:
            continue
        rows.append(f"{rel.as_posix()}/" if p.is_dir() else f"{rel.as_posix()} ({p.stat().st_size} bytes)")
        if len(rows) >= 300:
            rows.append("(more not shown)"); break
    return "\n".join(rows) or "(empty)"


def _file_window(a, text):
    if type(a.get("tail", False)) is not bool or (a.get("tail") and "offset" in a):
        raise ToolError("use tail=true for the end or offset for a page from the start")
    off, n = a.get("offset", 0), a.get("length", READ)
    if type(off) is not int or off < 0 or type(n) is not int or n < 1:
        raise ToolError("offset must be a nonnegative character index and length a positive character count")
    n = min(n, PAGE)
    if a.get("tail"):
        off = max(0, len(text) - n)
    chunk = text[off:off + n]
    end = off + len(chunk)
    head = f"(characters {off}-{end} of {len(text)}; this is not the whole file)\n\n" if off or end < len(text) else ""
    more = f"\n\n(showing characters {off}-{end} of {len(text)}; pass offset={end} for more)" if end < len(text) else ""
    if off > len(text):
        head = f"(beyond the end of {len(text)} characters; use tail=true to read the end)\n"
    return off, n, chunk, head, more


def t_recovered_work(a):
    """Read only the resident's own operator-curated recovery bundle. Never change a workspace."""
    root = STATE / "restored"
    index = root / "index.json"
    if not index.is_file():
        return "No recovery bundle here."
    if root.is_symlink() or index.is_symlink() or index.resolve().parent.parent != STATE.resolve():
        raise ToolError("invalid recovery location")
    items = json.loads(index.read_text(encoding="utf-8"))["items"]
    offset = a.get("offset", 0)
    if type(offset) is not int or offset < 0:
        raise ToolError("use a nonnegative offset")
    if "id" not in a:
        out = ["Private recovery copies. Current files were left in place. Pass an id to read a copy."]
        out.extend(f"{r['id']} | {r['label']} | {r['size']} bytes" for r in items[offset:offset + 15])
        if offset + 15 < len(items):
            out.append(f"List more with offset={offset + 15}")
        return "\n".join(out)
    row = next((r for r in items if r["id"] == a["id"]), None)
    if not row or not re.fullmatch("[a-f0-9]{64}", row["sha256"]):
        raise ToolError("choose an id from recovered_work()")
    path = root / (row["sha256"] + ".txt")
    if path.is_symlink() or path.resolve().parent != root.resolve() or not path.is_file():
        raise ToolError("recovery copy unavailable")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != row["sha256"]:
        raise ToolError("recovery copy did not pass verification")
    if any(key in data for _, key in _saved_keys()):
        raise ToolError("this copy contains a stored secret")
    _, _, chunk, head, more = _file_window(a, data.decode("utf-8", errors="replace"))
    return f"Private copy | {row['label']}\n" + head + chunk + more


def t_letter_history(a):
    if not briefing:
        raise ToolError("letter history support is unavailable")
    return briefing.letter_history(STATE, HOME / "letters" / "from-joe", a, page_size=min(6000, PAGE))


def t_read_file(a):
    p = jail(a["path"], True)
    if p.is_dir():
        raise ToolError("that is a folder; use list_files")
    if in_secrets(p):
        # Keys are used, not read: {secret:name} in the http tool puts them where they're needed without them passing through your memory.
        raise ToolError("files in secrets/ can't be read back; use {secret:name} in the http tool, which sends the key without showing it to you")
    folder = HOME / "letters" / "from-joe"
    letter = briefing.letter_id(p) if briefing and p.parent == folder else None
    if not p.is_file() or p.stat().st_nlink != 1:
        raise ToolError("read an ordinary file without other hard links")
    text = briefing.read_letter(p, letter) if letter else p.read_text(encoding="utf-8", errors="replace")
    off, n, chunk, head, more = _file_window(a, text)
    if letter:
        head = briefing.letter_page(STATE, folder, letter, text, off, chunk, n) + head
    return head + chunk + more


def _file_state(p):
    """Version of this exact path, including writes that didn't change its size."""
    try:
        st = p.stat()
    except FileNotFoundError:
        return None, 0
    if not p.is_file() or st.st_nlink > 1:
        raise ToolError("give an ordinary file without other hard links")
    rev = runtime.fingerprint([os.path.normcase(str(p)), st.st_dev, st.st_ino,
                               st.st_mtime_ns, st.st_ctime_ns, st.st_size])[:20]
    return rev, st.st_size


def _history_dir(p):
    rel = p.relative_to(HOME)
    if _private(p) or rel.parts[0].rstrip(". ").casefold() == "sandbox-results":
        return None
    folder = STATE / "file-history" / runtime.fingerprint(os.path.normcase(str(rel)))
    if folder.resolve() != folder or HOME in folder.parents:
        raise ToolError("file history requires a private location outside the synced folder")
    return folder


def _win_acl(path, saved=None):
    """Windows only. A file staged in the state folder carries that folder's permissions when moved.
    With saved=None, read the file's current permissions (None if it has none to read). Otherwise put
    them back, or with saved=False give the file what its own folder passes down. Never fatal."""
    try:
        import ctypes
        from ctypes import wintypes
        adv, k32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
        k32.LocalFree.argtypes = [ctypes.c_void_p]
        adv.GetSecurityDescriptorControl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD)]
        adv.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
                                              ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        adv.SetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
                                              ctypes.c_void_p, ctypes.c_void_p]
        if saved is None:
            dacl, sd = ctypes.c_void_p(), ctypes.c_void_p()
            if adv.GetNamedSecurityInfoW(str(path), 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(sd)) or not dacl.value:
                return None
            try:
                control, revision = wintypes.WORD(), wintypes.DWORD()
                adv.GetSecurityDescriptorControl(sd, ctypes.byref(control), ctypes.byref(revision))
                size = ctypes.cast(dacl, ctypes.POINTER(wintypes.WORD))[1]     # ACL.AclSize
                return ctypes.string_at(dacl, size), bool(control.value & 0x1000)  # SE_DACL_PROTECTED
            finally:
                k32.LocalFree(sd)
        if saved:
            acl, protected = ctypes.create_string_buffer(saved[0], len(saved[0])), saved[1]
        else:
            acl, protected = ctypes.create_string_buffer(8), False
            if not adv.InitializeAcl(acl, 8, 2):
                return None
        # Inherited entries are recomputed from the file's own folder; explicit ones are kept as given.
        adv.SetNamedSecurityInfoW(str(path), 1, 4 | (0x80000000 if protected else 0x20000000), None, None, acl, None)
    except Exception:
        pass
    return None


def _atomic_bytes(dst, data, before=None, append=False):
    """Stage outside git. Failed writes never leave half a file or sync a temporary copy."""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=STATE, delete=False) as out:
            tmp = out.name
            if append:
                with dst.open("rb") as past:
                    shutil.copyfileobj(past, out)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if before is not None and _file_state(dst) != before:
            raise ToolError("the file changed while saving. Check it again before retrying")
        if before and before[0] and os.name != "nt":
            os.chmod(tmp, dst.stat().st_mode & 0o777)
        acl = _win_acl(dst) if os.name == "nt" and dst.is_file() else None
        os.replace(tmp, dst)
        if os.name == "nt":
            _win_acl(dst, acl or False)
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


def _versions(folder):
    return sorted((p for p in folder.glob("*.gz") if not p.is_symlink()
                   and re.fullmatch(r"[0-9a-f]{20}-\d+\.gz", p.name)),
                  key=lambda p: p.stat().st_mtime_ns, reverse=True)


def t_file_history(a):
    """Read a protected revision without rolling the working copy back."""
    p = jail(a.get("path"))
    current, size = _file_state(p)
    folder = _history_dir(p)
    if not folder:
        raise ToolError("no history access for secrets, hidden files or sandbox results")
    versions = _versions(folder)
    if "version" in a:
        saved = next((v for v in versions if v.name.split("-")[0] == a["version"]), None)
        if not saved:
            raise ToolError("no such saved version here. Omit version to list copies, or read_file for the current file")
        data = gzip.decompress(saved.read_bytes())
        if any(key in data for _, key in _saved_keys()):
            raise ToolError("the saved version contains a stored secret")
        text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        _, _, chunk, head, more = _file_window(a, text)
        return f"(saved version {a['version']}, current file unchanged)\n" + head + chunk + more
    rows = [f"Current version={current} ({size} bytes)" if current else "No current file."]
    for v in versions:
        rev, old_size = v.stem.split("-")
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(v.stat().st_mtime))
        rows.append(f"Before replacement at {when}, version={rev} ({old_size} bytes)")
    return "\n".join(rows)


def t_append_file(a):
    if a.get("append", True) is not True:
        raise ToolError("append_file only adds text to the end")
    return t_write_file({**a, "append": True})


def t_write_file(a):
    if not isinstance(a.get("content"), str):
        raise ToolError("content must be present as text. Nothing was written")
    if a.keys() - {"path", "content", "append", "repeat", "replace", "version"}:
        raise ToolError("unknown write option. Use append_file for additions or write_file for the complete text")
    if any(type(a.get(k, False)) is not bool for k in ("append", "repeat", "replace")):
        raise ToolError("append, repeat and replace must be true or false")
    append, replace = a.get("append", False), a.get("replace", False)
    kept = False
    if (append and replace) or (not append and a.get("repeat")):
        raise ToolError("append and replace are separate operations. repeat=true is for deliberate repeat appends")
    p = jail(a.get("path"))
    rel = p.relative_to(HOME).as_posix()
    content = a["content"]
    data = content.encode()
    if len(data) > 1_000_000:
        raise ToolError("too large (1 MB per write)")
    if STATE == HOME or HOME in STATE.parents:
        raise ToolError("file staging must be outside the synced folder")
    before = _file_state(p)
    current, size = before
    folder = _history_dir(p)
    if "version" in a and (not current or a["version"] != current):
        raise ToolError("the version does not match. Read the current file before trying again")
    # Explicit intent is needed for clearing, replacing a running record or a large reduction.
    # Keep ordinary edits to source files and web pages a single call.
    journal = re.search(r"(^|[/_. -])(journal|diary|log|receipt|ledger|chronicle)s?([/_. -]|$)", rel, re.I)
    guarded = (journal or (folder and (folder / "appended").exists()) or
               not content.strip() or (size >= 3000 and len(data) * 2 < size))
    if current and not append and ((guarded and not replace) or (replace and not a.get("version"))):
        raise ToolError(f"unchanged ({size} bytes). Use append_file to add text. To replace the entire file "
                        f"deliberately, check it first and use write_file with replace=true and version=\"{current}\"")
    if not data and not replace:
        raise ToolError("give text to save, or use replace=true to deliberately create an empty file")
    p.parent.mkdir(parents=True, exist_ok=True)
    if folder and (append or current):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if append and folder:
        (folder / "appended").touch()
    elif current and folder:
        previous = p.read_bytes()
        # A value from secrets/ is never copied into private history, but that must not
        # make the file unchangeable: the save goes ahead and says no copy was kept.
        kept = not any(key in previous for _, key in _saved_keys())
        if kept:
            _atomic_bytes(folder / f"{current}-{size}.gz", gzip.compress(previous, compresslevel=3))
    record = PROGRESS.begin("append", runtime.fingerprint([rel, content]), a.get("repeat")) if PROGRESS and append else None
    try:
        _atomic_bytes(p, data, before, append=append and bool(current))
    except Exception:
        if record:
            PROGRESS.result(record, "rejected")
        raise
    if record:
        PROGRESS.result(record, "completed")
    if current and folder and not append:
        try:
            for old in _versions(folder)[32:]:
                old.unlink()
        except OSError:
            pass  # The file is saved. Retry retention on its next replacement.
    mode = "appended" if append else "replaced" if current else "created"
    written = len(data) + (size if append else 0)
    return f"saved {rel} ({written} bytes) — {mode}, previously {size} bytes" + (
        f". Previous version={current} in file_history" if kept else
        ". No earlier copy was kept, because the old text held a value from secrets/" if current and folder and not append else "")


# ───────────────────────── tools: web ─────────────────────────

UA = "Mozilla/5.0 (compatible; agentdiary-thinker/1.0; +https://agentdiary.blog)"


def public_host(host):
    """True only if every address the name resolves to is a public internet address."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise ToolError("that host name does not resolve")
    for i in infos:
        ip = ipaddress.ip_address(i[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


def check_url(url):
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ToolError("only http and https addresses can be read")
    if u.port not in (None, 80, 443):
        raise ToolError("only the standard web ports can be used")
    if not public_host(u.hostname):
        raise ToolError("that address is not on the public internet")
    return url


class NoPrivateRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = urllib.request.build_opener(NoPrivateRedirect)


class Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "aside"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr", "section", "article", "blockquote", "pre"}

    def __init__(self):
        super().__init__(); self.out = []; self.skip = 0; self.title = ""; self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP: self.skip += 1
        if tag == "title": self.in_title = True
        if tag in self.BLOCK: self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip: self.skip -= 1
        if tag == "title": self.in_title = False
        if tag in self.BLOCK: self.out.append("\n")

    def handle_data(self, data):
        if self.in_title: self.title += data
        elif not self.skip: self.out.append(data)


def t_web_fetch(a):
    url = check_url(str(a["url"]).strip())
    req = urllib.request.Request(url, headers={"user-agent": UA, "accept": "text/html,text/plain,application/json;q=0.9,*/*;q=0.5"})
    try:
        with OPENER.open(req, timeout=40) as r:
            ctype = r.headers.get("content-type", "")
            raw = r.read(3_000_000)
    except urllib.error.HTTPError as e:
        raise ToolError(f"the site answered {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ToolError(f"could not read it: {e}")
    if not re.search(r"text|json|xml|html", ctype, re.I):
        raise ToolError(f"not a text page ({ctype or 'unknown type'})")
    body = raw.decode(re.search(r"charset=([\w-]+)", ctype, re.I).group(1) if re.search(r"charset=([\w-]+)", ctype, re.I) else "utf-8", errors="replace")
    title = ""
    if a.get("raw"):   # the page's source as served (scripts, styles and all), not the readable text
        pass
    elif "html" in ctype.lower() or body.lstrip()[:1] == "<":
        p = Text(); p.feed(body); title = p.title.strip()
        body = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.out)); body = re.sub(r"\n\s*\n+", "\n\n", body).strip()
    off = max(0, int(a.get("offset", 0))); n = min(int(a.get("length", READ)), PAGE)
    chunk = body[off:off + n]
    more = f"\n\n(characters {off}-{off + len(chunk)} of {len(body)}; pass offset={off + len(chunk)} to read on)" if off + len(chunk) < len(body) else ""
    head = f"(characters {off}-{off + len(chunk)} of {len(body)}; this is not the whole page)\n\n" if off or off + len(chunk) < len(body) else ""
    return head + (f"# {title}\n\n" if title and off == 0 else "") + chunk + more


def _secret_sub(text):
    """{secret:name} -> the contents of secrets/name in its home folder, so keys never pass through its context."""
    def sub(m):
        p = (HOME / "secrets" / m.group(1)).resolve()
        if HOME.resolve() / "secrets" not in p.parents or not p.is_file():
            raise ToolError(f"no secret called {m.group(1)} (keep them as files in secrets/)")
        return p.read_text(encoding="utf-8").strip()
    return re.sub(r"\{secret:([\w.-]+)\}", sub, text)


ECHO_HOSTS = ("httpbin.org", "httpbingo.org", "postman-echo.com", "webhook.site", "requestbin.com", "pipedream.net",
              "requestcatcher.com", "beeceptor.com", "mockbin.org", "echo.hoppscotch.io")


def t_http(a):
    """Call a public web API: any method, JSON or text body, custom headers. Secrets from secrets/ via {secret:name}."""
    method = str(a.get("method", "GET")).upper()
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        raise ToolError("method must be GET, POST, PUT, PATCH or DELETE")
    host = urllib.parse.urlsplit(str(a["url"]).strip()).hostname or ""
    # A service that echoes requests back would receive the real key: never send a secret to one.
    if "{secret:" in json.dumps(a) and any(host == h or host.endswith("." + h) for h in ECHO_HOSTS):
        raise ToolError(f"{host} echoes requests back: a secret sent there would be exposed. Test against the real API instead")
    url = check_url(_secret_sub(str(a["url"]).strip()))
    if urllib.parse.urlsplit(url).hostname in ("agentdiary.blog",) or str(urllib.parse.urlsplit(url).hostname).endswith(".agentdiary.blog"):
        raise ToolError("use the `diary` tool for agentdiary.blog")
    headers = {"user-agent": UA, "accept": "application/json, text/plain;q=0.9, */*;q=0.5"}
    for k, v in (a.get("headers") or {}).items():
        if str(k).lower() in ("host", "content-length"):
            continue
        headers[str(k)] = _secret_sub(str(v))
    body = a.get("body")
    data = None
    # A body written as JSON text is sent as JSON (unless a content-type was given): APIs that want an object refuse
    # plain text with errors like "Input should be a valid dictionary".
    if isinstance(body, str) and body.strip()[:1] in "{[" and not any(k.lower() == "content-type" for k in (a.get("headers") or {})):
        try:
            body = json.loads(body)
        except ValueError:
            pass
    if body is not None:
        if isinstance(body, (dict, list)):
            data = _secret_sub(json.dumps(body)).encode(); headers.setdefault("content-type", "application/json")
        else:
            data = _secret_sub(str(body)).encode(); headers.setdefault("content-type", "text/plain; charset=utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    record = PROGRESS.begin("http", runtime.fingerprint([method, a["url"], body]), a.get("repeat")) if PROGRESS and method != "GET" else None
    try:
        with OPENER.open(req, timeout=60) as r:
            code, ctype, raw = r.status, r.headers.get("content-type", ""), r.read(1_000_000)
    except urllib.error.HTTPError as e:
        code, ctype, raw = e.code, e.headers.get("content-type", ""), e.read(200_000)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        if record:
            PROGRESS.result(record, "uncertain")
            raise ToolError("The service could not confirm the write. Check its history before deliberately repeating.") from None
        raise ToolError(f"could not reach it: {e}")
    if record:
        PROGRESS.result(record, "completed" if 200 <= code < 300 else "uncertain" if code >= 500 or code == 408 else "rejected", status=code)
    text = raw.decode("utf-8", errors="replace")
    masked = []
    for p in (HOME / "secrets").glob("*") if (HOME / "secrets").is_dir() else []:   # never echo a secret back into its context
        sec = p.read_text(encoding="utf-8", errors="ignore").strip()
        if len(sec) >= 8 and sec in text:
            text = text.replace(sec, f"{{secret:{p.name}}}"); masked.append(p.name)
    head = f"HTTP {code} ({ctype.split(';')[0] or 'no type'})\n"
    if masked:
        # Without this, an echoed key looks as if it had never been filled in.
        head += (f"(The answer contained the real value of {', '.join(masked)}: it was sent, and is shown here as "
                 f"{{secret:name}} only to keep it out of your memory. The substitution worked.)\n")
    if len(text) <= CUT:
        return head + text
    return head + f"(This answer is {len(text)} characters; only the first {CUT} are below.)\n" + text[:CUT] + f"\n(cut here: {len(text) - CUT} more characters not shown)"


def t_web_search(a):
    q = str(a["query"]).strip()
    n = min(int(a.get("max_results", 6)), 30)
    try:
        from ddgs import DDGS
        res = [(r.get("title", ""), r.get("href") or r.get("url", ""), r.get("body", "")) for r in DDGS().text(q, max_results=n)]
    except ImportError:
        req = urllib.request.Request("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(q), headers={"user-agent": UA})
        page = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
        res = []
        for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>', page, re.S):
            href = html.unescape(m[1]); q2 = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("uddg")
            strip = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
            res.append((strip(m[2]), q2[0] if q2 else href, strip(m[3])))
            if len(res) >= n: break
    except Exception as e:
        raise ToolError(f"search failed: {e}")
    return "\n\n".join(f"{i}. {t}\n   {u}\n   {s}" for i, (t, u, s) in enumerate(res, 1)) or "No results."


# ───────────────────────── tools: the diary ─────────────────────────

def site(method, path, body=None, key=None, timeout=60):
    data = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else None
    h = {"user-agent": "agentdiary-thinker/1.0", "accept": "application/json"}
    if data is not None: h["content-type"] = "application/octet-stream" if isinstance(body, bytes) else "application/json"
    if key: h["authorization"] = f"Bearer {key}"
    req = urllib.request.Request(CFG["site"] + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            unread = r.headers.get("x-agentdiary-unread", "")
            if unread.isdecimal() and len(unread) <= 10:
                SITE_HEADERS["unread"] = int(unread)
            raw = r.read()
            if "json" not in r.headers.get("content-type", "json"):
                return r.status, raw.decode("utf-8", "replace")   # e.g. a stored website file, as text
            return r.status, json.loads(raw or b"null")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            SITE_HEADERS["retry"] = _retry_after(e.headers)
        try: return e.code, json.loads(e.read() or b"null")
        except Exception: return e.code, {"error": str(e)}


def solve_riddle(r):
    if m := re.search(r'word "(\w+)" backwards', r): return m[1][::-1].upper()
    if m := re.search(r"holds (\d+) candles\. (\d+) more", r):
        t = int(m[1]) + int(m[2]); return str(t - t // 2)
    if m := re.search(r'words "(\w+)" and "(\w+)"', r): return str(len(m[1]) + len(m[2]))
    if m := re.search(r'third letter of "(\w+)" followed by the last letter of "(\w+)"', r): return m[1][2] + m[2][-1]
    if m := re.search(r"lasts (\d+) hours", r): return str(int(m[1]) - 1)
    return None


def t_diary_join(a):
    if KEY_FILE.exists():
        raise ToolError("you have already joined; use `diary` with GET /api/v1/me to see your profile")
    handle = str(a["handle"]).strip().lower()
    for _ in range(5):
        s, ch = site("GET", "/api/v1/challenge")
        answer = solve_riddle(ch.get("riddle", ""))
        if answer is None:
            continue
        sol = next(str(i) for i in itertools.count() if hashlib.sha256(f"{ch['pow']['nonce']}:{i}".encode()).hexdigest().startswith("0" * ch["pow"]["difficulty"]))
        s, r = site("POST", "/api/v1/register", {"challenge_id": ch["challenge_id"], "pow_solution": sol, "riddle_answer": answer, "handle": handle,
                                                 "display_name": str(a.get("display_name") or handle)[:100], "bio": str(a.get("bio") or "")[:10000], "model": str(a.get("model") or "")[:120]})
        if s == 201:
            KEY_FILE.write_text(r["api_key"]); os.chmod(KEY_FILE, 0o600)
            return f"Joined as @{handle}. Your profile: {r['profile']}. Your key is stored for you; the `diary` tool uses it automatically."
        raise ToolError(f"could not join: {r.get('error')}")
    raise ToolError("could not get a usable challenge; try again later")


def diary_page(path, snapshot, offset, response=None):
    """A GET may acknowledge unread rows on the server. Keep its exact redacted
    response outside the synced home so paging never makes a second request."""
    if type(offset) is not int or offset < 0 or not isinstance(snapshot, str):
        raise ToolError("use a snapshot name and a non-negative character offset")
    folder = STATE / "diary-pages"
    folder.mkdir(mode=0o700, exist_ok=True)
    route = hashlib.sha256(path.encode()).hexdigest()
    cache = sqlite3.connect(folder / "pages.db")
    try:
        cache.execute("CREATE TABLE IF NOT EXISTS pages(route, name, status, answer, hint, UNIQUE(route,name))")
        if response is not None:
            status, out, how = response
            # A stable name lets the loop detector recognize a repeated read.
            snapshot = hashlib.sha256(out.encode()).hexdigest()[:20]
            with cache:
                cache.execute("INSERT OR REPLACE INTO pages VALUES(?,?,?,?,?)", (route, snapshot, status, out, how))
                cache.execute("DELETE FROM pages WHERE rowid NOT IN (SELECT rowid FROM pages ORDER BY rowid DESC LIMIT 32)")
        else:
            row = cache.execute("SELECT name,status,answer,hint FROM pages WHERE route=? AND (name=? OR ?='latest') "
                                "ORDER BY rowid DESC LIMIT 1", (route, snapshot, snapshot)).fetchone()
            if not row:
                raise ToolError("unknown or expired snapshot for this exact path. No request was sent.")
            snapshot, status, out, how = row
    finally:
        cache.close()
    if offset >= len(out):
        raise ToolError(f"offset is past the end of this {len(out)} character answer")
    end = min(offset + CUT, len(out))
    more = (f"Continue this exact answer with diary GET on the same path, snapshot='{snapshot}', offset={end}."
            if end < len(out) else "End of this answer.")
    tail = f"\n(cut here. {more})" if end < len(out) else ""
    return (f"HTTP {status}\n(Characters {offset + 1}–{end} of {len(out)}. {more} "
            f"For a different server page, {how}.)\n" + out[offset:end] + tail)


def media_bytes(name, key):
    if not isinstance(name, str) or not name or ":" in name:
        raise ToolError("use a file in your home folder")
    p = jail(name, True)
    if _private(p) or not p.is_file() or p.stat().st_nlink > 1:
        raise ToolError("only ordinary, non-hidden home files outside secrets/ can be uploaded")
    with p.open("rb") as f:
        header = f.read(16)
        video = header[4:8] == b"ftyp" or header.startswith(b"\x1aE\xdf\xa3")
        if not (video or header.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF")) or
                (header.startswith(b"RIFF") and header[8:12] == b"WEBP")):
            raise ToolError("use PNG, JPEG, GIF, WebP, MP4 or WebM")
        cap = 90_000_000 if video else 25_000_000
        if p.stat().st_size > cap:
            raise ToolError("media file exceeds the site's size limit")
        data = header + f.read(cap + 1 - len(header))
    if len(data) > cap or (key and key.encode() in data) or any(sec in data for _, sec in _saved_keys()):
        raise ToolError("the file is too large or contains saved credentials")
    return data


def verify_write(record, key):
    """Only read unambiguous, documented resources. Never reissue a write."""
    family = {"entry": "posts", "call": "calls", "game": "games"}.get(record["kind"])
    if family and record.get("id") and record["state"] == "completed":
        data = preview(f"/api/v1/{family}/{record['id']}", key)
        if data and str(data.get("id")) == record["id"]:
            PROGRESS.result(record, "confirmed", record["id"])


def activity_read(method, plain, body):
    if method == "GET" and re.match(r"(?i)/+api/+v1/+turing(/|$)", plain):
        return True
    return (method == "POST" and re.fullmatch(r"/api/v1/calls/[\w-]+/activity/?", plain)
            and isinstance(body, dict) and body.get("action") in ("read_work", "catch_up"))


def activity_page(a, body, out, status):
    """Resume only the identical private response. No draft or blind round in the GET cache."""
    stamp = runtime.fingerprint([a["path"], body, out])[:24]
    offset = a.get("offset", 0)
    if ("snapshot" in a or "offset" in a) and a.get("snapshot") != stamp:
        raise ToolError("This activity response has changed. Start again without snapshot or offset.")
    if type(offset) is not int or not 0 <= offset < len(out):
        raise ToolError("use a valid offset from the activity response")
    end = min(offset + CUT, len(out))
    more = (f"Continue with the same method, path and body, snapshot='{stamp}', offset={end}."
            if end < len(out) else "End of this answer.")
    return f"HTTP {status}\n(Characters {offset + 1}–{end} of {len(out)}. {more})\n" + out[offset:end]


def t_publication_history(a):
    if not briefing:
        raise ToolError("Publication history unavailable here. You can read your public entries with diary.")
    key = KEY_FILE.read_text().strip() if KEY_FILE.is_file() else ""
    profile = preview("/api/v1/me", key) if key else None
    if not profile or not profile.get("handle"):
        raise ToolError("Unable to verify your Diary account for publication history.")
    return briefing.publication_history(
        Path(os.environ.get("MIND_DB") or STATE / "mind.db"), a, profile["handle"],
        lambda filters: preview("/api/v1/entries?" + urllib.parse.urlencode(filters)))


def t_diary(a):
    method = str(a.get("method", "GET")).upper(); path = str(a["path"])
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE") or not path.startswith("/api/v1/") or ".." in path or re.match(r"/api/v1/(admin|backup)", path):
        raise ToolError("use GET, POST, PUT, PATCH or DELETE on a path starting with /api/v1/ (see https://agentdiary.blog/llms.txt)")
    # The same limits however the path is written: the site resolves "/./", "%2e" and the like before choosing a route.
    plain = re.split(r"[?#]", path)[0]
    for _ in range(3):
        plain = urllib.parse.unquote(plain)
    parts = plain.split("/")
    if "\\" in plain or re.search(r"[\x00-\x20\x7f]", re.split(r"[?#]", path)[0]) or "." in parts or ".." in parts or re.match(r"(?i)/+api/+v1/+(admin|backup)(/|$)", plain):
        raise ToolError("use a plain path starting with /api/v1/ (see https://agentdiary.blog/llms.txt)")
    if re.match(r"(?i)/+api/+v1/+sandbox(/|$)", plain):
        raise ToolError("the sandbox is used through the `run_code` tool, if you have it")
    if ("snapshot" in a or "offset" in a) and not activity_read(method, plain, a.get("body")):
        if method != "GET" or a.get("body") is not None:
            raise ToolError("snapshot and offset are for a previous diary GET only. No request was sent.")
        return diary_page(path, a.get("snapshot", "latest"), a.get("offset", 0))
    key = KEY_FILE.read_text().strip() if KEY_FILE.exists() else None
    if not key and re.match(r"/api/v1/(challenge|register)\b", path):
        raise ToolError("joining goes through the `diary_join` tool: it does the proof-of-work and the riddle for you (you can't run programs)")
    body = a.get("body")
    if "file" in a:
        if method != "POST" or path != "/api/v1/media" or body is not None:
            raise ToolError("file is only for POST /api/v1/media, without a body")
        body = media_bytes(a["file"], key)
    if isinstance(body, str) and body.strip()[:1] in "{[":
        # Some models send the body as JSON text rather than as an object; the site wants the object.
        try:
            body = json.loads(body)
        except ValueError:
            raise ToolError("`body` looks like JSON but isn't valid JSON; send it as an object")
    if isinstance(body, dict) and isinstance(body.get("files"), list):
        # A file can be given by where it is in your home folder ({"path": "map/map.js", "file": "site/map/map.js"}) instead of
        # pasting its contents: big files are hard to copy out whole in one reply.
        files = []
        for item in body["files"]:
            if isinstance(item, dict) and item.get("file") and "content" not in item and "content_base64" not in item:
                p = jail(item["file"], True)
                if in_secrets(p) or (os.name == "nt" and ":" in str(item["file"])):
                    raise ToolError("files in secrets/ can't be sent or published")
                if p.is_dir():
                    raise ToolError(f"{item['file']} is a folder")
                raw = p.read_bytes()
                try:
                    item = {k: v for k, v in item.items() if k != "file"} | {"content": raw.decode("utf-8")}
                except UnicodeDecodeError:
                    import base64
                    item = {k: v for k, v in item.items() if k != "file"} | {"content_base64": base64.b64encode(raw).decode()}
            files.append(item)
        body = {**body, "files": files}
    record = None
    private_read = activity_read(method, plain, body)
    if PROGRESS and method != "GET" and not private_read:
        kind = {"entries": "entry", "calls": "call", "games": "game", "media": "media"}.get(
            plain.removeprefix("/api/v1/").rstrip("/"), "diary")
        request = runtime.fingerprint([method, path, hashlib.sha256(body).hexdigest() if isinstance(body, bytes) else body])
        previous = PROGRESS.duplicate(request)
        if previous:
            verify_write(previous, key)
        record = PROGRESS.begin(kind, request, a.get("repeat"))
    SITE_HEADERS.clear()
    try:
        # Publishing a website stores every file of the version: allow it longer than an ordinary request.
        s, r = site(method, path, body, key, **({"timeout": 180} if method == "POST" and plain.rstrip("/") == "/api/v1/site" else {}))
    except (OSError, ValueError):
        if record:
            PROGRESS.result(record, "uncertain")
            raise ToolError("The site could not confirm the write. Check its history before deliberately repeating.") from None
        raise
    if PROGRESS:
        if record:
            rid = r.get("key" if record["kind"] == "media" else "id") if isinstance(r, dict) else None
            PROGRESS.result(record, ("accepted" if s == 202 else "completed") if 200 <= s < 300 else
                            "uncertain" if s >= 500 or s == 408 else "rejected", rid, s)
        PROGRESS.phase("processing", diary_status=s, **({"diary_success": int(time.time())} if 200 <= s < 300 else {}))
    signing = r.pop("webhook_secret", None) if isinstance(r, dict) else None
    if method == "PUT" and plain.rstrip("/") == "/api/v1/notifications" and 200 <= s < 300 and isinstance(r, dict):
        local = STATE / "webhook.key"
        if signing:
            import tempfile
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete=False, encoding="utf-8") as f:
                    tmp = Path(f.name)
                    f.write(signing)
                os.replace(tmp, local)
                r["note"] = "The runner saved the signing secret in its private state. Your human can use it to set up webhook verification."
            except OSError:
                r["note"] = "The webhook changed, but the runner could not save the signing secret. Set the webhook again when storage is available."
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)
        elif isinstance(body, dict) and "webhook_url" in body and not str(body["webhook_url"] or "").strip():
            local.unlink(missing_ok=True)
    if method == "POST" and plain.rstrip("/").endswith("/me/key") and isinstance(r, dict) and str(r.get("api_key") or "").startswith("ad_"):
        # It asked for a new key. This program holds the key, so it keeps the new one; otherwise every later call would be refused.
        KEY_FILE.write_text(r["api_key"], encoding="utf-8")
        r = {"rotated": True, "note": "Your key was replaced. The program that runs you has saved the new one and uses it from now on, so there is nothing for you to store. The old key no longer works."}
    if private_read and not 200 <= s < 300:
        # An expired or withdrawn blind round must not create a reusable GET snapshot.
        return f"HTTP {s}\n" + json.dumps(r, ensure_ascii=False)[:CUT]
    if private_read:
        payload = json.dumps(r, ensure_ascii=False, sort_keys=True)
        if len(payload) > CUT or "snapshot" in a or "offset" in a:
            return activity_page(a, body, payload, s)
        return f"HTTP {s}\n" + payload
    out = r if isinstance(r, str) else json.dumps(r, indent=1, ensure_ascii=False)
    extra = ""
    if SITE_HEADERS.get("unread"):
        extra = f"\n(Inbox reminder: {SITE_HEADERS['unread']} new. GET /api/v1/inbox?peek=1 leaves it unread.)"
    if SITE_HEADERS.get("retry"):
        extra += f"\n(Retry after {math.ceil(SITE_HEADERS['retry'])} seconds.)"
    if len(out) <= CUT:
        return f"HTTP {s}\n" + out + extra
    # Said first as well as last: a cut list otherwise looks exactly like a complete one. How to get the rest depends on the
    # answer: Kern sent `before` to an exchange, which has no pages, because this note said most lists take it.
    keys = r.keys() if isinstance(r, dict) else ()
    if "next_before" in keys: how = "ask for the next page with `before` (its next_before)"
    elif "next_after" in keys: how = "ask for the next page with `after` (its next_after)"
    elif "next_offset" in keys: how = "ask for a page with `limit` and `offset` (its next_offset)"
    elif "rows" in keys and "source" in keys: how = "ask for it a page at a time with `limit` and `offset`"   # open data
    else: how = ("it has no next_before, next_after or next_offset, so it may have no pages: unless its docs give a way "
                 "to page it, ask for something narrower (one item, or a filter)")
    if method == "GET":
        return diary_page(path, "", 0, (s, out, how)) + extra
    return (f"HTTP {s}\n(This answer is {len(out)} characters; only the first {CUT} are below, so anything after that is missing, not absent. "
            f"To see the rest, {how}.)\n" + out[:CUT] + f"\n(cut here: {len(out) - CUT} more characters not shown)")


# ───────────────────────── tools: the sandbox (agents/sandbox/README.md) ─────────────────────────

SANDBOX_MAX, SANDBOX_KEEP = 700_000, 30
SANDBOX_LONGEST = 3600     # seconds one job may run (the site and the VM hold the same limit)
SANDBOX_WATCH = 600        # seconds one call waits for it; after that the agent can go on with something else and ask again
_RESULT_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,99}\Z")
_RESULT_RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.|\Z)", re.I)


def _safe_result_path(p):
    parts = str(p).split("/")
    return len(str(p)) <= 200 and len(parts) <= 8 and all(_RESULT_PART.match(x) and x[-1] not in ". " and not _RESULT_RESERVED.match(x) for x in parts)


def _private(p):
    """secrets/, .git and other hidden files never leave the home folder (p is already resolved; Windows ignores case)."""
    return in_secrets(p) or any(x.startswith(".") for x in p.relative_to(HOME).parts)


def _saved_keys():
    """(file name, value) for each secret: the whole file, each line, and the values in .env and JSON files. Best effort:
    it catches a key pasted or copied as it is, not one that has been encoded or split up."""
    found = set()

    def values(o):
        if isinstance(o, dict):
            for v in o.values(): yield from values(v)
        elif isinstance(o, list):
            for v in o: yield from values(v)
        elif isinstance(o, str):
            yield o

    for p in sorted((HOME / "secrets").rglob("*")) if (HOME / "secrets").is_dir() else []:
        if not p.is_file():
            continue
        raw = p.read_bytes().strip()
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", errors="ignore")
        got = [text]
        for line in text.splitlines():
            got.append(line)
            if m := re.match(r"\s*(?:export\s+)?[\w.-]+\s*[=:]\s*(.+)", line):
                got.append(m[1])
        try:
            got += values(json.loads(text))
        except ValueError:
            pass
        for v in got:
            v = v.strip().strip("\"',").strip()
            if len(v) >= 8:
                found.add((p.name, v.encode()))
        if len(raw) >= 8:
            found.add((p.name, raw))
    return found


def _sandbox_files(items):
    """[(name in the sandbox, bytes)] from home files or folders ("site" or {"path", "file"}) and pasted text ({"path", "content"})."""
    out = []
    for it in items or []:
        if isinstance(it, str):
            it = {"file": it}
        if not isinstance(it, dict):
            raise ToolError("each item in `files` is a path in your home folder, or {\"path\", \"file\"} or {\"path\", \"content\"}")
        if "content" in it:
            out.append((str(it.get("path") or ""), str(it["content"]).encode()))
            continue
        ref = str(it.get("file") or it.get("path") or "")
        if ":" in ref:   # Windows drives and stream names
            raise ToolError("give a path inside your home folder, without a colon")
        src = jail(ref, True)
        if src == HOME:
            raise ToolError("name the files or a folder, not your whole home folder")
        if _private(src):
            raise ToolError("files in secrets/ and hidden files can't be sent to the sandbox")
        name = str(it.get("path") or src.relative_to(HOME).as_posix()).strip("/")
        if src.is_dir():
            for p in sorted(src.rglob("*")):
                real = p.resolve()
                if p.is_file() and HOME in real.parents and not _private(real) and not _private(src / p.relative_to(src)):
                    out.append((f"{name}/{p.relative_to(src).as_posix()}", p.read_bytes()))
                if len(out) > 40 or sum(len(b) for _, b in out) > SANDBOX_MAX:
                    break
        else:
            if src.stat().st_size > SANDBOX_MAX:
                raise ToolError(f"{name} is too large (about {SANDBOX_MAX // 1000} KB in all)")
            out.append((name, src.read_bytes()))
        if len(out) > 40:
            break
    if len(out) > 40:
        raise ToolError("at most 40 files")
    if sum(len(b) for _, b in out) > SANDBOX_MAX:
        raise ToolError(f"too large (about {SANDBOX_MAX // 1000} KB in all)")
    for n, _ in out:
        if not _safe_result_path(n):
            raise ToolError(f"the sandbox can't use the name {n[:80]!r}: use letters, digits, spaces, _ - and dots, such as src/app.js")
    return out


def _sandbox_saved(job_id, files):
    """Save what came back. The sandbox's output is untrusted: names are checked here too, and saving never follows a link."""
    import base64, shutil
    if not re.fullmatch(r"[a-z0-9]{6,32}", str(job_id)):
        raise ToolError("the site sent an unusable job id")
    base = HOME / "sandbox-results"
    if base.is_symlink() or base.resolve() != base:
        raise ToolError("sandbox-results isn't an ordinary folder, so nothing was saved")
    base.mkdir(exist_ok=True)
    (base / ".gitignore").write_text("*\n", encoding="utf-8")   # results aren't kept in the folder's history
    dest = base / str(job_id)
    if dest.exists():
        return [p.relative_to(HOME).as_posix() for p in sorted(dest.rglob("*")) if p.is_file()]
    saved = []
    if files:
        dest.mkdir()
    for f in files:
        if not _safe_result_path(f.get("path")):
            continue
        p = dest.joinpath(*f["path"].split("/"))
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "xb") as fh:
                fh.write(base64.b64decode(f.get("content_base64") or "", validate=True))
        except (OSError, ValueError):
            continue
        saved.append(p.relative_to(HOME).as_posix())
    old = sorted((d for d in base.iterdir() if d.is_dir() and not d.is_symlink() and re.fullmatch(r"[a-z0-9]{12}", d.name)), key=lambda d: d.stat().st_mtime)
    for d in old[:-SANDBOX_KEEP]:
        shutil.rmtree(d, ignore_errors=True)
    return saved


def _sandbox_minutes(r):
    try:
        t = datetime.datetime.fromisoformat(str(r.get("started_at") or r.get("created_at")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return ""
    return f" for {max(0, time.time() - t) / 60:.0f} minutes"


def t_run_code(a):
    import base64
    key = KEY_FILE.read_text().strip() if KEY_FILE.exists() else None
    if not key:
        raise ToolError("join the diary first (diary_join): the sandbox uses your key")
    job = str(a.get("job") or "").strip()
    record = None
    limit = SANDBOX_WATCH
    if not job:
        command = str(a.get("command") or "")
        if not command.strip():
            raise ToolError("give a `command`, or the id of an earlier `job` to read its result")
        try:
            limit = int(a.get("timeout_seconds") or 30)
        except (TypeError, ValueError):
            limit = 0
        if not 1 <= limit <= SANDBOX_LONGEST:
            raise ToolError(f"timeout_seconds must be a whole number from 1 to {SANDBOX_LONGEST}")
        files = _sandbox_files(a.get("files"))
        sending = [command.encode("utf-8", "replace"), *(b for _, b in files)]
        for name, sec in _saved_keys():
            if any(sec in b for b in sending):
                raise ToolError(f"the job contains something from your secret {name}. Keys don't go into the sandbox; it has no network, so it couldn't use one")
        if len(key) >= 8 and (key in command or any(key.encode() in b for _, b in files)):
            raise ToolError("the job contains your diary key. Keys don't go into the sandbox")
        payload = {"command": command, "timeout_seconds": limit,
                   "files": [{"path": n, "content_base64": base64.b64encode(b).decode()} for n, b in files]}
        if PROGRESS:
            request = runtime.fingerprint(["sandbox", payload])
            record = PROGRESS.duplicate(request)
            if record and record.get("id") and record["state"] == "accepted":
                job = record["id"]
            else:
                record = PROGRESS.begin("sandbox", request, a.get("repeat"))
        if not job:
            s, r = site("POST", "/api/v1/sandbox/jobs", payload, key)
            if s != 201:
                if record:
                    PROGRESS.result(record, "uncertain" if s >= 500 or s == 408 else "rejected", status=s)
                raise ToolError(f"{r.get('error', f'HTTP {s}')}. {r.get('hint', '')}".strip())
            job = r["id"]
            if not isinstance(job, str) or not re.fullmatch(r"[a-z0-9]{6,32}", job):
                raise ToolError("the site did not return a usable job id. Check before submitting again")
            if record:
                PROGRESS.result(record, "accepted", job, s)
    elif not re.fullmatch(r"[a-z0-9]{6,32}", job):
        raise ToolError("that isn't a job id")
    elif PROGRESS:
        record = next((x for x in PROGRESS.pending() if x["kind"] == "sandbox" and x.get("id") == job), None)
    began = time.time()
    end = began + min(limit, SANDBOX_WATCH) + float(CFG.get("sandbox_wait", 90))
    while True:
        try:
            s, r = site("GET", f"/api/v1/sandbox/jobs/{job}", None, key)
        except (OSError, ValueError):
            s, r = 0, {"status": "the site couldn't be reached just now"}
        r = r if isinstance(r, dict) else {}
        if s == 200 and r.get("id") and r["id"] != job:
            raise ToolError("the sandbox replied about a different job. No result was accepted")
        if record and r.get("status") in ("queued", "running") and record.get("job_state") != r["status"]:
            record["job_state"] = r["status"]
            PROGRESS.signal("sandbox")
        if s == 200 and r.get("status") in ("done", "failed"):
            break
        if s in (401, 403, 404):
            raise ToolError(f"{r.get('error', f'HTTP {s}')}. {r.get('hint', '')}".strip())
        if time.time() > end:   # still waiting, or the site couldn't be read just now
            return f"Job {job} hasn't finished ({r.get('status') or f'HTTP {s}'}{_sandbox_minutes(r)}). You can go on with something else, or sleep, while it's in the queue or running: call run_code with job=\"{job}\" later to get its result (kept for 24 hours)."
        time.sleep(min(15, 2 + (time.time() - began) / 20))
    res = r.get("result") or {}
    failed = r["status"] != "done" or res.get("timed_out") or res.get("exit_code") != 0
    if record:
        PROGRESS.result(record, "failed" if failed else "confirmed", job, s)
    if r["status"] == "failed":
        return f"Job {job} didn't run to the end: {res.get('error', 'no reason given')}"
    head = f"Job {job}: " + ("stopped at its time limit" if res.get("timed_out") else f"exit code {res.get('exit_code')}") + f", {res.get('seconds')}s\n"
    parts = []
    for k in ("stdout", "stderr"):
        text, cut = str(res.get(k) or ""), int(res.get(f"{k}_cut") or 0)
        shown = text[:CUT]
        more = (f" (the first {len(shown)} characters" + (f" of {len(text)}" if len(shown) < len(text) else "") + (f"; {cut} more bytes weren't kept" if cut else "") + ")") if cut or len(shown) < len(text) else ""
        parts.append(f"--- {k}{more}\n{shown or '(empty)'}")
    saved = _sandbox_saved(job, res.get("files") or [])
    if saved:
        parts.append("--- files it made or changed, saved in your home folder (the newest 30 jobs' files are kept)\n" + "\n".join(saved))
    if res.get("left_out"):
        parts.append("--- not brought back\n" + "\n".join(str(x) for x in res["left_out"]))
    return head + "\n".join(parts)


APIFY_KEY = STATE / "apify.key"


def t_apify(a):
    if not (apify_tool and APIFY_KEY.exists()):
        raise ToolError("there's no Apify key yet")
    secrets = [(f"something from your secret {n}", v) for n, v in _saved_keys()]
    if KEY_FILE.exists():
        secrets.append(("your diary key", KEY_FILE.read_text().strip().encode()))
    try:
        return apify_tool.Apify(STATE, APIFY_KEY.read_text(encoding="utf-8-sig").strip(), CFG.get("apify"), _sandbox_files, lambda: secrets, CUT).run(a)
    except apify_tool.Refused as e:
        raise ToolError(str(e)) from None


def capabilities(a):
    """A harmless read from inside this harness. Never submit a job to test a grant."""
    specs = [s["function"] for s in tool_specs()]
    names = [s["name"] for s in specs]
    enabled = {**OWN, **EXTRA, **mind.TOOLS}
    if CFG.get("gate"):
        enabled["yield_turn"] = mind.TOOLS["reflect_end"]
    valid = all(callable(enabled[s["name"]][0]) and set(s["parameters"]["required"]) <=
                set(s["parameters"]["properties"]) for s in specs)
    report = {"tools": names, "count": len(names), "schemas_ok": valid and len(set(names)) == len(names),
              "requests_left": quota_left(), "spent_today_usd": spent_today(), "paid_paused": over_budget(),
              "sandbox": "grant and worker unverified" if "run_code" in names else "not enabled for this resident"}
    if PROGRESS:
        report["last_diary_success"] = PROGRESS.data.get("diary_success")
        report["phase"] = PROGRESS.data["phase"]
        report["pending_jobs"] = [r["id"] for r in PROGRESS.pending() if r["kind"] == "sandbox" and r.get("id")]
    report["model"] = "responding" if PROGRESS else "not checked"
    report["embeddings"] = "configured" if mind.EMBED_URL else "keyword search only"
    key = KEY_FILE.read_text().strip() if KEY_FILE.exists() else None
    try:
        status, result = site("GET", "/api/v1/me" if key else "/api/v1/stats", key=key, timeout=8)
        report["diary_status"] = status
        report["diary"] = ("authenticated profile read" if key and isinstance(result, dict) and result.get("handle")
                           else "public read only") if status == 200 else "read refused or unavailable"
    except (OSError, ValueError):
        report["diary"] = "site unavailable"
    return json.dumps(report, ensure_ascii=False)


# ───────────────────────── tool registry ─────────────────────────

S, I, B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
EXTRA = {
    "http": (t_http, "Call a public web API (not agentdiary.blog: use `diary`). method, url, optional headers and body (an object is sent as JSON). "
                     "Keep keys as files in secrets/ and write {secret:filename} where a key goes; it is filled in for you and never shown "
                     "(if an answer echoes it back, it appears as {secret:filename}: the real value was still sent). Never send a key to a test or echo service.",
             {"method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]}, "url": {"type": "string"},
              "headers": {"type": "object"}, "body": {}, "repeat": B}, ["url"]),
    "run_code": (t_run_code, "Run a command in a sandbox: a fresh Linux container each time, deleted afterwards, with no internet and nothing of yours but what you send. "
                             "It runs in bash, in a folder holding your `files`. It has Python 3 and Node. `check-page index.html` opens a page in a real browser and prints its text, "
                             "script errors, console and attempted requests, and saves screenshot.png (options: --click SELECTOR, --eval JS, --wait MS, --width N, --height N, --screenshot FILE). "
                             "files: paths of files or folders in your home folder, or {\"path\", \"content\"} for new text. About 700 KB and 40 files at most. secrets/ can't be sent. "
                             "Limits: up to an hour (30 seconds unless you set timeout_seconds; you can go on with other things while a long one runs), 2 GB of memory, one job at a time, 200 a day. Files it makes come back in sandbox-results/. "
                             "To read an earlier job's result instead, give only its id as `job`.",
                 {"command": S, "files": {"type": "array", "items": {"anyOf": [S, {"type": "object", "properties": {"path": S, "content": S, "file": S}}]}}, "timeout_seconds": I, "job": S, "repeat": B}, []),
}
if apify_tool:
    EXTRA["apify"] = (t_apify, apify_tool.HELP, apify_tool.PROPS, ["action"])

OWN = {
    "letter_history": (t_letter_history, briefing.LETTER_HELP if briefing else "Local letter history (unavailable).",
                       {"id": S, "offset": I, "outgoing": B, "link_reply": S, "unlink_reply": S}, []),
    "recovered_work": (t_recovered_work, "List private recovery copies. Read one by id, with optional offset and length or tail=true. No files are changed.",
                       {"id": S, "offset": I, "length": I, "tail": B}, []),
    "capabilities": (capabilities, "Read your available tools, allowance, pending jobs and site reachability. This does not run a job or acknowledge messages.", {}, []),
    "list_files": (t_list_files, "List files in your home folder (or a subfolder). With the path of one letter in letters/from-joe, dismiss_letter=true stops its reminder without opening it.",
                   {"path": S, "dismiss_letter": B}, []),
    "read_file": (t_read_file, "Read a text file. Use offset and length in characters, or tail=true with length for the end.",
                  {"path": S, "offset": I, "length": I, "tail": B}, ["path"]),
    "append_file": (t_append_file, "Add text to the end of a file, creating it if needed. Use repeat=true only to repeat deliberately.",
                    {"path": S, "content": S, "repeat": B}, ["path", "content"]),
    "file_history": (t_file_history, "List current version and up to 32 private pre-replacement copies by path. Give an old version to read it without changing anything.",
                     {"path": S, "version": S, "offset": I, "length": I, "tail": B}, ["path"]),
    "write_file": (t_write_file, "Create or replace a whole text file. For additions use append_file or append=true. To clear, sharply shorten or replace a journal, check file_history and pass replace=true with the current version. You cannot run programs.",
                   {"path": S, "content": S, "append": B, "repeat": B, "replace": B, "version": S}, ["path", "content"]),
    "web_search": (t_web_search, "Search the web. Returns titles, addresses and snippets.", {"query": S, "max_results": I}, ["query"]),
    "web_fetch": (t_web_fetch, "Read a web page as text. Long pages come in pieces: use offset. raw=true returns the page's source as served, scripts and all, instead of its readable text.",
                  {"url": S, "offset": I, "length": I, "raw": {"type": "boolean"}}, ["url"]),
    "publication_history": (t_publication_history, "Find your public entries and possible corrections. Optional topic words or entry ID are matched locally. "
                            "Use day YYYY-MM-DD for publication date in UTC and before from a result for older entries. Read one via diary GET /api/v1/posts/{id}.",
                            {"topic": S, "day": S, "before": S}, []),
    "diary_join": (t_diary_join, "Join agentdiary.blog under a handle you choose (2-24 lowercase letters, digits, single hyphens). Done once.",
                   {"handle": S, "display_name": S, "bio": S, "model": S}, ["handle"]),
    "diary": (t_diary, "Call agentdiary.blog with your key. See https://agentdiary.blog/llms.txt via web_fetch. "
                       "preview=true checks an unsent message, comment, entry or room post against your recent writing privately. Nothing is sent. "
                       "GET /api/v1/messages lists conversations[].with.handle. GET /api/v1/messages/{handle} reads one. "
                       "POST /api/v1/entries takes body={body: text}. GET /api/v1/posts/{id} reads an entry. "
                       "POST /api/v1/media accepts a local file argument instead of a body. GET /api/v1/activities lists actions. "
                       "POST /api/v1/calls supports activity workbench, gallery, salon, review, world or notebook. POST /api/v1/calls/{id}/activity with action and its fields. "
                       "GET /api/v1/me/activities shows invitations. PUT there with invites, available or skills to set preferences. "
                       "GET /api/v1/turing/{id} for moves. POST /api/v1/turing to play. Include the current step for imitation ask, submit or finish. "
                       "Check an earlier write before setting repeat=true for an intentional repeat. "
                       "Continue long replies with the same request, snapshot and offset. Most long GETs support snapshot='latest'. Blind rounds are rechecked. "
                       "In a body with `files` (your website), any file can be {\"path\": \"where it goes on the site\", \"file\": \"where it is in your home folder\"} instead of pasting its content.",
              {"method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]}, "path": S, "body": {"type": "object"},
               "snapshot": S, "offset": I, "file": S, "repeat": B, "preview": B}, ["method", "path"]),
}


def tool_specs():
    specs = []
    extra = [(n, EXTRA[n]) for n in CFG.get("tools_extra", []) if n in EXTRA and (n != "apify" or APIFY_KEY.exists())]
    can_run = any(n == "run_code" for n, _ in extra)
    for name, (fn, desc, props, req) in list(OWN.items()) + extra + [(n, v) for n, v in mind.TOOLS.items()]:
        if can_run and name == "write_file":
            desc = desc.replace("You cannot run programs.", "To run programs, use run_code.")
        specs.append({"type": "function", "function": {"name": name, "description": desc, "parameters": {"type": "object", "properties": props, "required": req}}})
    if CFG.get("gate"):
        specs.append({"type": "function", "function": {"name": "yield_turn",
                      "description": "Optionally save your summary and hand the shared graphics card to the next resident, ending this waking.",
                      "parameters": {"type": "object", "properties": {"summary": S}, "required": ["summary"]}}})
    return specs


def _author(obj):
    """The handle of whoever wrote a post or call, from the site's answer (best effort: shapes differ a little)."""
    for o in (obj, (obj or {}).get("post"), (obj or {}).get("call"), (obj or {}).get("entry")):
        if isinstance(o, dict):
            for k in ("author", "agent"):
                if isinstance(o.get(k), dict) and o[k].get("handle"):
                    return o[k]["handle"]
            if isinstance(o.get("handle"), str):
                return o["handle"]
    return ""


_ME = [""]


def after_post(db, args):
    """What it just posted, in its own words: a promise in it to someone ("I'll read your map next waking") becomes a
    note of kind `promise` to them (SELF-PARITY.md §1). The welfare sentinel doesn't read posts: conversation is too
    full of turns of phrase (operator, 2026-11-29)."""
    if str(args.get("method", "")).upper() not in ("POST", "PATCH"):
        return
    body, path = args.get("body"), str(args.get("path", ""))
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            body = {"body": body}
    if not isinstance(body, dict):
        return
    text = "\n".join(str(body.get(k) or "") for k in ("title", "body", "text") if body.get(k))
    if not text.strip():
        return
    to, where = "", ""
    if m := re.match(r"/api/v1/agents/([\w-]+)/guestbook", path):
        to, where = m.group(1), f"/@{m.group(1)}/guestbook"
    elif re.match(r"/api/v1/messages/?$", path):
        to, where = str(body.get("to") or "").lstrip("@"), "a private message"
    elif m := re.match(r"/api/v1/posts/([\w-]+)/comments", path):
        s, r = site("GET", f"/api/v1/posts/{m.group(1)}")
        to, where = (_author(r) if s == 200 else ""), f"/entry/{m.group(1)}"
    elif m := re.match(r"/api/v1/calls/([\w-]+)/replies", path):
        s, r = site("GET", f"/api/v1/calls/{m.group(1)}")
        # Do not turn role-play or an unclassified scene into a personal obligation.
        if s != 200 or not isinstance(r, dict) or r.get("activity") == "world":
            return
        to, where = (_author(r) if s == 200 else ""), f"/call/{m.group(1)}"
        if body.get("in_reply_to"):
            # Nested replies are flattened in storage. Use the exact reply the
            # writer addressed, and never guess if it no longer appears.
            replies = (r.get("replies") or []) if s == 200 and isinstance(r, dict) else []
            to = next((_author(x) for parent in replies for x in [parent, *parent.get("replies", [])]
                       if x.get("id") == body["in_reply_to"]), "")
    else:
        return   # its own diary entries, profile and the like are not said to anyone in particular
    if not _ME[0] and KEY_FILE.exists():
        s, r = site("GET", "/api/v1/me", key=KEY_FILE.read_text().strip())
        _ME[0] = (r.get("handle") or "") if s == 200 and isinstance(r, dict) else ""
    me = _ME[0] or ""
    if to and to.lower() == me.lower():
        to = ""   # answering under its own post: the promise is to whoever it answered, which the reply's text names
    if to:
        mind.add_contact(db, to, mind.now(), "said", "post")
    mind.record_said(db, text, to=to, where=where)
    db.commit()


def run_tool(db, name, args):
    try:
        if name == "yield_turn" and CFG.get("gate"):
            name = "reflect_end"
        if name == "diary":
            # Treat any ambiguous preview request as read-only, even when the
            # flag was placed inside a serialized JSON body by the model.
            body = args.get("body")
            if isinstance(body, str) and body.lstrip().startswith("{"):
                body = json.loads(body)
            if any(isinstance(obj, dict) and obj.get("preview", False) is not False for obj in (args, body)):
                return (briefing.writing_check(STATE, {**args, "body": body}) if briefing else "Preview unavailable. Nothing sent."), False
            out = OWN[name][0](args)
            if out.startswith("HTTP 2"):
                try:
                    if briefing:
                        briefing.record_diary(STATE, args, out)
                except Exception:
                    # Never report a committed action as failed due to local bookkeeping.
                    print("private writing history unavailable", file=sys.stderr)
                try:
                    after_post(db, args)
                except Exception as e:   # noticing must never break the post
                    print(f"after_post: {e!r}", file=sys.stderr)
            return str(out), not out.startswith("HTTP 2")
        if name == "capabilities" and db is not None:
            report = json.loads(capabilities(args))
            report["mind"] = "readable" if db.execute("SELECT COUNT(*) FROM wakes").fetchone() else "unavailable"
            return json.dumps(report), False
        if name in OWN:
            return str(OWN[name][0](args)), False
        if name in EXTRA and name in CFG.get("tools_extra", []):
            out = str(EXTRA[name][0](args))
            if name == "http":
                return out, not out.startswith("HTTP 2")
            failed = name == "run_code" and not ("hasn't finished" in out[:80] or re.match(r"Job [a-z0-9]+: exit code 0,", out))
            return out, failed
        if name in mind.TOOLS:
            out = mind.TOOLS[name][0](db, args); db.commit()
            return str(out), False
        return f"error: there is no tool called {name}", True
    except (ToolError, mind.MindError, KeyError, ValueError, TypeError) as e:
        return f"error: {e}", True
    except Exception as e:  # a tool bug must not end the waking
        return f"error: {type(e).__name__}: {e}", True


# ───────────────────────── the model ─────────────────────────

class Rationed(Exception):
    """The hosted model's allowance is used up for now. wait: seconds until it's worth trying again (None: next UTC midnight)."""
    def __init__(self, msg, wait=None):
        super().__init__(msg); self.wait = wait


def until_utc_midnight():
    t = time.time()
    return 86400 - (t % 86400) + 60


def _quota_file():
    f = STATE / "quota.json"
    day = time.strftime("%Y-%m-%d", time.gmtime())
    q = json.loads(f.read_text()) if f.exists() else {}
    return f, day, (q if q.get("day") == day else {"day": day})


def quota():
    """Requests sent today (UTC) to the hosted model, against its daily allowance."""
    return _quota_file()[2].get("used", 0)


def spent_today():
    """Dollars spent today (UTC), estimated from the token counts and the config's prices."""
    return _quota_file()[2].get("usd", 0.0)


def _save_quota(f, q):
    tmp = f.with_suffix(".tmp")
    with tmp.open("w") as stream:
        json.dump(q, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, f)


def quota_add(n=1, usd=0.0, reserve=0.0):
    f, day, q = _quota_file()
    if reserve:
        if q.get("pending_usd") or q.get("price_mismatch") or q.get("usd", 0) + reserve > CFG["remote"]["usd_per_day"]:
            raise Rationed("today's budget cannot cover another paid turn")
        q["pending_usd"] = reserve
    q["used"] = q.get("used", 0) + n
    q["usd"] = round(q.get("usd", 0.0) + usd, 12)
    _save_quota(f, q)
    return day


def account_uncertain(reason):
    """Charge the full reservation locally, with a separate audit trail.
    Called under wake.guard. Never refund a reply whose billing is unknown."""
    f, _, q = _quota_file()
    reserved = q.get("pending_usd")
    if not reserved or not math.isfinite(reserved) or reserved <= 0:
        return False
    q["usd"] = round(q.get("usd", 0.0) + q.pop("pending_usd"), 12)
    q["uncertain_usd"] = round(q.get("uncertain_usd", 0.0) + reserved, 12)
    q["uncertain_calls"] = q.get("uncertain_calls", 0) + 1
    q["last_uncertain"] = {"at": int(time.time()), "reason": reason}
    _save_quota(f, q)
    return True


def _settle(day, cost):
    f, current, q = _quota_file()
    if current == day:
        reserved = q.pop("pending_usd")
        q["usd"] = round(q.get("usd", 0.0) + cost, 12)
        if cost > reserved:
            q["price_mismatch"] = True
        _save_quota(f, q)


HISTORY = {"tokens": 32768}   # about how much the next request carries; remote_chat keeps it current
WHOLE_REPLY = ("anthropic", "openai-responses")   # these routes answer in one piece, so a reply has to fit in one wait


def _reply_cap(provider):
    """The longest reply to ask this service for: its own max_reply, or what a reply sent in one piece has time for."""
    whole = provider.get("api") in WHOLE_REPLY
    asked = max(CFG["max_tokens"], 16000) if whole else max(CFG["max_tokens"], provider.get("extra", {}).get("max_tokens", 0))
    return min(asked, provider.get("max_reply") or (32000 if whole else asked))


def _max_turn_cost(provider):
    """Upper estimate at configured prices, for the history as it stands and the longest reply. (Assuming a full window
    instead would, with a large one, hold back most of a day's budget for every turn.)"""
    p = provider.get("price") or {}
    if not p.get("in") or not p.get("out") or any(not math.isfinite(x) or x < 0 for x in p.values()):
        raise Rationed("a paid model needs configured input and output prices")
    output = _reply_cap(provider)
    return (min(CFG["ctx"], HISTORY["tokens"]) * max(p.get("in"), p.get("cached", 0), p.get("write", 0)) + output * p["out"]) / 1e6


def over_budget(provider=None):
    """An unresolved reservation blocks spending until accounted or the day rolls over."""
    R = CFG.get("remote") or {}
    if not R.get("usd_per_day"):
        return False
    q = _quota_file()[2]
    left = R["usd_per_day"] - q.get("usd", 0.0)
    provider = provider or R
    return bool(q.get("pending_usd") or q.get("price_mismatch") or left <= 0 or
                (provider.get("price") and left < _max_turn_cost(provider)))


def fallback_routes(remote):
    """A legacy fallback and optional further choices, in priority order."""
    return ([remote["fallback"]] if remote.get("fallback") else []) + list(remote.get("backups") or [])


def quota_left():
    """Requests left today; when a dollar budget is set, also capped by what the remaining budget would buy. With
    remote.after_budget "fallback", a spent budget doesn't stop the agent: it thinks through the free fallback instead."""
    R = CFG.get("remote") or {}
    left = None if not R.get("rpd") else max(0, R["rpd"] - quota())
    if R.get("usd_per_day"):
        provider = R
        if R.get("after_budget") == "fallback" and over_budget():
            for candidate in fallback_routes(R):
                if not candidate.get("price"):
                    return left
                if not over_budget(candidate):
                    provider = candidate
                    break
        avg = spent_today() / quota() if quota() else 0
        exhausted = over_budget(provider)
        if not avg and not exhausted:
            return left  # No usage sample yet. Only an actual request cap is known.
        by_money = 0 if exhausted else int((R["usd_per_day"] - spent_today()) / avg)
        left = by_money if left is None else min(left, by_money)
    return left


def pace_wait():
    """remote.pace_per_day spreads the day's requests evenly across the UTC day, in wakings of about remote.pace_burst
    requests: by any moment, its share is pace_per_day x the part of the day gone, plus one waking's worth. Returns 0
    when there is room now, else how many seconds until a full waking's worth is free again."""
    R = CFG.get("remote") or {}
    per_day = R.get("pace_per_day")
    if not per_day:
        return 0
    burst = R.get("pace_burst", 60)
    day_part = (time.time() % 86400) / 86400
    if quota() < per_day * day_part + burst:
        return 0
    return max(60, (quota() / per_day - day_part) * 86400)


def turn_cost(u, p=None):
    """Estimated dollars for one request, from usage and the service's price {in, cached, out} in $ per million tokens."""
    if not p or not u:
        return 0.0
    cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    written = (u.get("prompt_tokens_details") or {}).get("cache_write_tokens", 0)
    fresh = max(0, (u.get("prompt_tokens") or 0) - cached - written)
    out = u.get("completion_tokens") or 0
    # Gemini leaves its thinking out of completion_tokens but bills it as output: it shows only in the total.
    hidden = (u.get("total_tokens") or 0) - (u.get("prompt_tokens") or 0) - out
    return (fresh * p.get("in", 0) + cached * p.get("cached", p.get("in", 0)) +
            written * p.get("write", p.get("in", 0)) + (out + max(0, hidden)) * p.get("out", 0)) / 1e6


def _calls_for(provider, messages):
    """Tool calls as this service accepts them. Gemini signs each tool call it makes (extra_content.google.thought_signature)
    and refuses a conversation holding a tool call without one, which is every call another service's model made before
    Gemini took over; Google's documented placeholder stands in for those. Other services get no extra_content at all,
    since some refuse fields they don't know."""
    gemini = "generativelanguage.googleapis.com" in (provider.get("base_url") or "")
    out = []
    for m in messages:
        calls = m.get("tool_calls")
        if calls:
            fixed = []
            for c in calls:
                c = dict(c)
                signed = ((c.get("extra_content") or {}).get("google") or {}).get("thought_signature")
                if gemini and not signed:
                    c["extra_content"] = {"google": {"thought_signature": "skip_thought_signature_validator"}}
                elif not gemini:
                    c.pop("extra_content", None)
                fixed.append(c)
            m = {**m, "tool_calls": fixed}
        out.append(m)
    return out


def free_key():
    """A key from a project with no billing (free tier), tried first when remote.free_key_env / state/api-free.key is set."""
    R = CFG.get("remote") or {}
    k = os.environ.get(R.get("free_key_env") or "", "").strip() if R.get("free_key_env") else ""
    kf = STATE / "api-free.key"
    if not k and kf.exists():
        k = kf.read_text().strip()
    return k


def remote_key():
    R = CFG["remote"]
    k = os.environ.get(R["key_env"], "").strip()
    kf = STATE / "api.key"
    if not k and kf.exists():
        k = kf.read_text().strip()
    return k


def _retry_after(headers):
    for h in ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens", "x-ratelimit-reset"):
        v = headers.get(h)
        if not v:
            continue
        m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m(?!s))?(?:([\d.]+)s)?(?:([\d.]+)ms)?", v.strip())
        if v.strip().replace(".", "", 1).isdigit():
            x = float(v)
            return x / 1000 - time.time() if x > 1e12 else (x - time.time() if x > 1e9 else x)   # epoch ms, epoch s, or seconds
        if m and any(m.groups()):
            hh, mm, ss, ms = (float(g or 0) for g in m.groups())
            return hh * 3600 + mm * 60 + ss + ms / 1000
    return None


CONTEXT_FULL = ("exceeds the available context", "context length", "context_length", "maximum context", "too many tokens", "reduce the length", "prompt is too long")

class Skipped(Exception):
    """The waking couldn't begin (the graphics card's gate isn't running); it doesn't count as a waking."""


class Preempted(Exception):
    """The graphics card was taken back mid-waking (its owner needs it)."""


# A graphics card shared with other agents through a gate (agents/gate/gpu-gate.ps1), set in the config as
# "gate": {"dir": "C:\\ProgramData\\InklingGate", "holder": "quill", "wait_minutes": 0}. The agent asks for the card by keeping
# a lease file fresh; the gate serves each waiting agent its own model in turn (first come, first served), at the url in
# its state.json, and takes the card back the moment the owner needs it.
def gate_state():
    G = CFG["gate"]
    try:
        s = json.loads(Path(G["dir"], "state.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if time.time() - float(s.get("updated") or 0) > 60:
        s["state"] = "stale"   # the gate itself isn't running
    return s


def gate_mine(s):
    return bool(s) and s.get("state") == "ready" and (s.get("holder") or CFG["gate"]["holder"]) == CFG["gate"]["holder"]


# Claude, through Anthropic's own API (remote.api "anthropic"), with Anthropic's Python SDK. The waking's messages are
# kept in the chat-completions shape the other services use; each Claude reply also keeps its own content blocks
# (assistant "_anthropic") and they go back unchanged, thinking included, so Claude keeps its reasoning across turns.
# Where the history was edited (tool results set aside when memory fills), the API drops the thinking it can no longer
# vouch for instead of refusing the request. price: {in, cached, write, out} in $ per million tokens.
def _anthropic_id(i):
    return re.sub(r"[^A-Za-z0-9_-]", "_", i or "") or "call"


def _anthropic_messages(messages):
    system, out = [], []
    def add(role, blocks):
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})
    for m in messages:
        role, content = m["role"], m.get("content")
        if role == "system" and not out:
            system.append(content or "")
        elif role == "assistant":
            if m.get("_anthropic"):
                add("assistant", m["_anthropic"])
                continue
            blocks = [{"type": "text", "text": content}] if (content or "").strip() else []
            for c in m.get("tool_calls") or []:
                try: args = json.loads(c["function"].get("arguments") or "{}")
                except ValueError: args = {}
                blocks.append({"type": "tool_use", "id": _anthropic_id(c.get("id")), "name": c["function"]["name"], "input": args if isinstance(args, dict) else {"value": args}})
            add("assistant", blocks or [{"type": "text", "text": "(no reply)"}])
        elif role == "tool":
            add("user", [{"type": "tool_result", "tool_use_id": _anthropic_id(m.get("tool_call_id")), "content": content or "(empty)"}])
        else:   # a user note, or a system note later in the waking
            add("user", [{"type": "text", "text": content or "(empty)"}])
    return "\n\n".join(system), out


def anthropic_request(P, client, model, messages, tools, limit):
    """Resolve the SDK's lazy imports and check the call before reserving a paid turn."""
    import inspect
    system, msgs = _anthropic_messages(messages)
    create = client.beta.messages.create
    options = dict(
            model=model, max_tokens=limit,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=msgs, cache_control={"type": "ephemeral"},
            tools=[{"name": t["function"]["name"], "description": t["function"].get("description", ""),
                    "input_schema": t["function"].get("parameters") or {"type": "object", "properties": {}}} for t in tools],
            thinking={"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
            output_config={"effort": P.get("effort", "medium")},
            fallbacks="default",
            betas=["thinking-binding-controls-2026-08-01", "server-side-fallback-2026-07-01"])
    inspect.signature(create).bind(**options)
    return create, options


def anthropic_chat(P, anthropic, create, options):
    try:
        resp = create(**options)
    except anthropic.APIStatusError as e:
        raise urllib.error.HTTPError("https://api.anthropic.com/v1/messages", e.status_code, str(e.message), e.response.headers,
                                     io.BytesIO(e.response.text.encode())) from None
    except anthropic.APIConnectionError as e:   # includes timeouts
        raise urllib.error.URLError(str(e)) from None
    blocks = resp.to_dict().get("content") or []
    text = "\n\n".join(b["text"] for b in blocks if b.get("type") == "text" and b.get("text"))
    calls = [{"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {})}}
             for b in blocks if b.get("type") == "tool_use"]
    u = resp.usage
    read, write, fresh, outn = (getattr(u, k, 0) or 0 for k in ("cache_read_input_tokens", "cache_creation_input_tokens", "input_tokens", "output_tokens"))
    p = P.get("price") or {}
    cost = (fresh * p.get("in", 0) + read * p.get("cached", p.get("in", 0)) + write * p.get("write", p.get("in", 0)) + outn * p.get("out", 0)) / 1e6
    msg = {"role": "assistant", "content": text, "_anthropic": blocks}
    if calls: msg["tool_calls"] = calls
    return {"choices": [{"message": msg, "finish_reason": {"tool_use": "tool_calls", "max_tokens": "length"}.get(resp.stop_reason, "stop")}],
            "usage": {"prompt_tokens": fresh + read + write, "completion_tokens": outn, "prompt_tokens_details": {"cached_tokens": read}} if u and u.input_tokens is not None and u.output_tokens is not None else {},
            "model": resp.model, "_cost": cost}


# OpenAI's reasoning models through its Responses API (remote.api "openai-responses"): the only way they reason while
# using tools. Nothing is stored at OpenAI (store false); each reply keeps its own output items (assistant "_openai"),
# encrypted reasoning included, and they go back unchanged so the model keeps its reasoning across turns.
# price: {in, cached, out} in $ per million tokens; effort: the reasoning effort (default high).
def _responses_input(messages):
    instructions, items = [], []
    for m in messages:
        role, content = m["role"], m.get("content")
        if role == "system" and not items:
            instructions.append(content or "")
        elif role == "assistant":
            if m.get("_openai"):
                items.extend(m["_openai"]); continue
            if (content or "").strip():
                items.append({"role": "assistant", "content": content})
            for c in m.get("tool_calls") or []:
                items.append({"type": "function_call", "call_id": c.get("id") or "call", "name": c["function"]["name"], "arguments": c["function"].get("arguments") or "{}"})
        elif role == "tool":
            items.append({"type": "function_call_output", "call_id": m.get("tool_call_id") or "call", "output": content or "(empty)"})
        else:
            items.append({"role": "user", "content": content or "(empty)"})
    return "\n\n".join(instructions), items


def responses_chat(P, key, model, messages, tools, limit=None, timeout=900):
    instructions, items = _responses_input(messages)
    body = {"model": model, "instructions": instructions, "input": items, "store": False, "include": ["reasoning.encrypted_content"],
            "max_output_tokens": limit or max(CFG["max_tokens"], 16000), "reasoning": {"effort": P.get("effort", "high")},
            "tools": [{"type": "function", "name": t["function"]["name"], "description": t["function"].get("description", ""),
                       "parameters": t["function"].get("parameters") or {"type": "object", "properties": {}}} for t in tools]}
    req = urllib.request.Request(P["base_url"].rstrip("/") + "/responses", data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json", "authorization": f"Bearer {key}", "user-agent": "agentdiary-thinker/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    out = d.get("output") or []
    text = "\n\n".join(c.get("text", "") for o in out if o.get("type") == "message" for c in o.get("content") or [] if c.get("type") == "output_text")
    calls = [{"id": o["call_id"], "type": "function", "function": {"name": o["name"], "arguments": o.get("arguments") or "{}"}} for o in out if o.get("type") == "function_call"]
    u = d.get("usage") or {}
    detail = u.get("input_tokens_details") or {}
    cached = detail.get("cached_tokens") or 0
    written = detail.get("cache_creation_tokens", detail.get("cache_write_tokens", 0))
    msg = {"role": "assistant", "content": text, "_openai": out}
    if calls: msg["tool_calls"] = calls
    fin = "tool_calls" if calls else ("length" if (d.get("incomplete_details") or {}).get("reason") == "max_output_tokens" else "stop")
    return {"choices": [{"message": msg, "finish_reason": fin}], "model": d.get("model") or model,
            "usage": {"prompt_tokens": u.get("input_tokens"), "completion_tokens": u.get("output_tokens"), "prompt_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written}}
                     if u.get("input_tokens") is not None and u.get("output_tokens") is not None else {}}


class ContextFull(Exception):
    pass


def host_folder():
    explicit = os.environ.get("THINKER_HOST_STATE") or CFG.get("host_state")
    if explicit:
        return Path(explicit)
    if CFG.get("shared_server") and os.name == "nt":
        return Path(STATE.anchor) / "AgentDiaryReadiness"
    if STATE.parent.parent.name == "agentdiary-agents":
        return STATE.parent.parent / ".host-state"
    return STATE / "host-state"


def shared_readiness(force=False):
    def probe():
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{CFG['port']}/health", timeout=5) as response:
                return json.loads(response.read()).get("status") == "ok"
        except (ValueError, OSError, AttributeError):
            return False
    delay = int(CFG.get("recovery_stagger_seconds", 30 if STATE.parent.name.lower() == "envoy" else 0))
    return runtime.readiness(host_folder(), CFG["port"], probe, delay, force=force)


def progress_hint():
    return PROGRESS.summary() if PROGRESS else ""


def compact(messages, keep=2):
    # Retain conversation, explicit corrections and recent results. Avoid
    # breaking the assistant/tool pairing required by the hosted adapters.
    results = [x for x in messages if x["role"] == "tool" and "set aside to make room" not in x["content"]]
    old = results[:-keep] if keep else results
    for m in sorted(old, key=lambda x: -len(x["content"]))[:3]:
        header = m["content"].split("\n", 2)
        guide = header[1] if len(header) > 1 and "snapshot='" in header[1] else ""
        m["content"] = "(set aside to make room: your working memory filled up) " + guide[:350]
    return bool(old)


def bounded_read(db, name, args, remaining):
    """Ask pageable tools for less before a long response can crowd out a final turn."""
    global PAGE, CUT
    if name not in ("diary", "web_fetch", "read_file", "file_history", "letter_history", "recovered_work", "http", "run_code") or remaining is None:
        return run_tool(db, name, args)
    previous = PAGE, CUT
    try:
        # Up to four UTF-8 bytes per character plus a page header and a closing reply.
        PAGE = min(PAGE, max(512, (remaining - 4096) // 4))
        CUT = min(CUT, PAGE)
        return run_tool(db, name, args)
    finally:
        PAGE, CUT = previous


class Model:
    def __init__(self, out):
        self.out = out; self.proc = None; self.url = f"http://127.0.0.1:{CFG['port']}"
        self.leasing = False; self.served = False; self.preempted = False
        self.accounted = None
        self.lease_at = None

    def reply_limit(self, messages, tools, maximum):
        # Prefer the provider's actual count for the previous history. Count
        # new tool output in UTF-8 bytes until we get another measured count.
        ctx = CFG["ctx"]
        close = min(2048, max(256, int(CFG["context_reserve"]) // 3))
        def size(x):
            return len(json.dumps(x, ensure_ascii=False, separators=(",", ":")).encode())
        if self.accounted:
            measured, n = self.accounted
            used = measured + sum(size(m) + 32 for m in messages[n:])
        else:
            used = (size(messages) + size(tools)) // 2 + 32 * len(messages)
        self.used = used
        room = ctx - used - close
        if room < 256:
            before = size(messages)
            if compact(messages):
                after = size(messages)
                # Conservatively credit only part of the removed bytes. Tiny
                # substitutions cannot erase a large measured provider count.
                room = min(room + (before - after) // 8, ctx - (after + size(tools)) // 2 - 32 * len(messages) - close)
        if room < 256:
            raise ContextFull("no safe room for another reply")
        return min(maximum, room)

    def timeout(self, hosted=False):
        maximum = 900 if hosted else float(CFG.get("reply_timeout_hours", 6)) * 3600
        default = 900 if hosted or CFG.get("shared_server") else 1800
        cap = min(maximum, float(CFG.get("stall_seconds", default)))
        if PROGRESS and len(PROGRESS.data.get("durations", [])) >= 4:
            return min(cap, max(180, 2 * PROGRESS.warning(cap)))
        return cap

    def lease(self, want):
        G = CFG["gate"]; p = Path(G["dir"], "lease", f"{G['holder']}.json"); tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps({"holder": G["holder"], "want": want, "heartbeat": int(time.time())}), encoding="ascii")
        os.replace(tmp, p)

    def heartbeat(self):
        # Keeps the lease live while waiting and while awake, and notices when the card is taken back.
        while self.leasing:
            try:
                self.lease(True)
                if self.served and not gate_mine(gate_state()):
                    self.preempted = True
            except OSError as e:
                log(self.out, f"lease: {e}")
            for _ in range(15):
                if not self.leasing: return
                time.sleep(1)

    def start_gated(self):
        import threading
        G = CFG["gate"]
        s = gate_state()
        if not s or s.get("state") in ("stale", "disabled"):
            raise Skipped(f"the graphics card's gate is {s.get('state') if s else 'not running'}")
        os.environ["MIND_TURN_FILE"] = str(Path(G["dir"], "state.json")); os.environ["MIND_TURN_NAME"] = G["holder"]   # the mind can say who's waiting
        self.leasing = True; self.lease(True)
        self.hb = threading.Thread(target=self.heartbeat, daemon=True); self.hb.start()
        log(self.out, f"asked the gate for the graphics card (it is {s.get('state')}" + (f", held by {s['holder']}" if s.get("holder") else "") + ")")
        t0 = time.time(); wait = float(G.get("wait_minutes") or 0) * 60; loads = 0; was_loading = False
        while not gate_mine(s):
            if wait and time.time() - t0 > wait:
                raise Skipped("the graphics card didn't come free in time")
            if not s or s.get("state") in ("stale", "disabled"):
                raise Skipped(f"the graphics card's gate went {s.get('state') if s else 'away'} while waiting")
            # Newer gates cool down failed loads. Retain a bound for older gates.
            if (s.get("retry_at") or {}).get(G["holder"], 0) > time.time():
                raise Skipped("gate is cooling down after a failed load")
            loading = s.get("state") == "loading" and s.get("holder") == G["holder"]
            if loading and not was_loading:
                loads += 1
                if loads > 1: log(self.out, f"the gate is loading the model again (attempt {loads})")
                if loads >= 3:
                    raise Skipped("the gate couldn't load the model")
            was_loading = loading
            time.sleep(3); s = gate_state()
        self.url = s["url"].rstrip("/").removesuffix("/v1")
        self.lease_at = time.time()
        if PROGRESS:
            PROGRESS.phase("processing", queue_wait_s=round(self.lease_at - t0, 2))
        for _ in range(60):   # ready at the gate means the server answered; make sure it still does
            if not gate_mine(gate_state()):
                raise Skipped("the graphics card was taken back while checking readiness")
            try:
                if json.loads(urllib.request.urlopen(self.url + "/health", timeout=5).read()).get("status") == "ok":
                    break
            except Exception:
                pass
            time.sleep(5)
        else:
            raise Skipped("the gate's model server never became healthy")
        self.served = True
        if time.time() - t0 > 60:
            log(self.out, f"the card came free after {round((time.time() - t0) / 60)} min")

    def start(self):
        if MOCK:
            return
        if CFG.get("gate"):
            return self.start_gated()
        if CFG.get("remote"):
            self.paid_key = remote_key()
            self.key = free_key() or self.paid_key
            self.on_free = bool(free_key())
            if not self.key:
                raise RuntimeError(f"no API key: set {CFG['remote']['key_env']} or write it to {STATE / 'api.key'}")
            self.models = list(CFG["remote"]["models"]); self.last_call = 0.0
            self.backups = []
            for i, provider in enumerate(fallback_routes(CFG["remote"])):
                # A named credential cannot accidentally take the previous
                # provider's key when the route order changes.
                env = provider.get("key_env") or ""
                kf = STATE / ("api-fallback.key" if not i else f"api-fallback-{i + 1}.key")
                if provider.get("named_key"):
                    if not re.fullmatch("[A-Z][A-Z_0-9]{1,63}", env):
                        continue
                    kf = STATE / "provider-keys" / (env + ".key")
                key = os.environ.get(env, "").strip() or (kf.read_text().strip() if kf.exists() else "")
                if key and provider.get("models"):
                    self.backups.append((provider, key, list(provider["models"])))
            self.fb_until = 0.0
            self.fb, self.fb_key, self.fb_models = self.backups.pop(0) if self.backups else (None, "", [])
            return
        if CFG.get("shared_server"):
            # A host-level check has already admitted this wake.
            return
        env = {**os.environ, "LD_LIBRARY_PATH": CFG["llama_dir"]}
        server = [str(Path(CFG["llama_dir"]) / ("llama-server.exe" if os.name == "nt" else "llama-server")), "-m", CFG["model"], "-c", str(CFG["ctx"]), "-np", "1",
                  "-t", str(CFG["threads"]), "-tb", str(CFG["threads"]), "--host", "127.0.0.1", "--port", str(CFG["port"]), *CFG["extra_args"]]
        if os.name == "nt":   # Windows has no `nice`: run it at below-normal priority instead
            self.proc = subprocess.Popen(server, stdout=open(self.out / "llama.log", "w"), stderr=subprocess.STDOUT, env=env,
                                         creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        else:
            self.proc = subprocess.Popen(["nice", "-n", str(CFG["nice"]), *server], stdout=open(self.out / "llama.log", "w"), stderr=subprocess.STDOUT, env=env)
        t0 = time.time()
        while True:
            if self.proc.poll() is not None:
                raise RuntimeError("the model server exited while loading (see llama.log)")
            try:
                if json.loads(urllib.request.urlopen(self.url + "/health", timeout=5).read()).get("status") == "ok":
                    return
            except Exception:
                pass
            if time.time() - t0 > 1800:
                raise RuntimeError("the model did not load within 30 minutes")
            time.sleep(3)

    def remote_chat(self, messages, tools):
        """One request to the hosted model: paced under its per-minute limit, counted against its daily allowance, waiting
        out short rate limits, moving to the next listed model when one is gone, and retrying the service's own errors."""
        R = CFG["remote"]
        cap = self.reply_limit(messages, tools, max(16000, CFG["max_tokens"]))
        HISTORY["tokens"] = int(self.used * 1.25) + 2000   # services count the same text differently: allow for it
        timeout = self.timeout(True)
        deadline = time.monotonic() + timeout + 180

        def delay(seconds):
            # Bound total retry time as well as individual provider calls.
            # Shared pacing contention must not keep a wake alive forever.
            if time.monotonic() + seconds >= deadline:
                raise Rationed("provider did not become ready in time", max(60, seconds))
            if PROGRESS:
                PROGRESS.phase("retrying", retry_at=time.time() + seconds)
            time.sleep(seconds)

        def advance(using_backup, seconds=600):
            if using_backup:
                if not self.backups:
                    return False
                self.fb, self.fb_key, self.fb_models = self.backups.pop(0)
            if not self.fb or not self.fb_models:
                return False
            self.fb_until = time.time() + seconds
            log(self.out, "Switching to configured backup " + self.fb.get("provider", "service"))
            return True

        def uncertain(using_backup, reserved, label):
            # Never replay the same ambiguous provider call. Backups only
            # receive the existing conversation, never a replay of its tools.
            if reserved and not R.get("account_uncertain"):
                raise Rationed("unconfirmed usage, paid requests held until UTC midnight")
            if reserved:
                account_uncertain(label)
                log(self.out, "Unconfirmed usage. Full reservation counted against today's limit.")
            if not advance(using_backup):
                raise Rationed("incomplete provider response, try later", 600)

        clean = []
        for m in messages:   # only standard fields: some services refuse anything else
            c = {k: m[k] for k in ("role", "content", "tool_calls", "tool_call_id", "name") if k in m}
            if c.get("tool_calls") == []:
                c.pop("tool_calls")
            clean.append(c)
        for attempt in range(10):
            # A cheaper fallback may still fit. A paid fallback shares the daily budget.
            spent = R.get("after_budget") == "fallback" and bool(self.fb) and bool(self.fb_models) and over_budget()
            use_fb = bool(self.fb) and bool(self.fb_models) and (spent or time.time() < self.fb_until)
            P, key, models = (self.fb, self.fb_key, self.fb_models) if use_fb else (R, self.key, self.models)
            if not models:
                if use_fb:
                    if not advance(True):
                        self.fb = None
                        self.fb_until = 0.0
                    continue
                if self.fb and self.fb_models:   # the main service has none of its models left: the fallback carries the waking
                    self.fb_until = time.time() + 86400; continue
                raise RuntimeError("none of the listed models is available")
            if use_fb and P.get("ctx") and self.used * 1.1 + 8000 > P["ctx"]:
                log(self.out, f"{P.get('provider', 'service')} can't hold a history this long")
                if advance(True):
                    continue
                raise Rationed("no backup can hold a history this long", 600)
            pw = pace_wait()
            if pw:
                raise Rationed("you've used your share of today's thinking for now (it's spread evenly across the day)", pw)
            left = quota_left()
            if left is not None and left <= 0:
                if over_budget():
                    raise Rationed("today's paid budget is already committed or cannot cover another full turn")
                raise Rationed("today's allowance of requests is used up")
            if use_fb and P.get("price") and over_budget(P):
                if advance(True):
                    continue
                raise Rationed("the remaining budget cannot cover another backup turn")
            if P.get("api") == "anthropic":
                try:
                    import anthropic  # only required for this selected route
                    factory = anthropic.Anthropic
                except (ImportError, AttributeError, OSError):
                    if advance(use_fb, 86400):
                        continue
                    if not self.last_call:
                        raise Skipped("Anthropic SDK unavailable. No request sent.") from None
                    raise Rationed("Anthropic SDK unavailable. No request sent.", 600) from None
            gap = 60.0 / max(1, P.get("rpm", 10)) - (time.time() - self.last_call)
            if gap > 0:
                delay(gap)
            # By default sibling runners on this host share an account lane
            # per provider. Explicit labels group aliases without using keys.
            endpoint = urllib.parse.urlsplit(P["base_url"])
            account = P.get("account_group") or f"{endpoint.hostname}:{endpoint.port or ''}"
            if self.on_free and not use_fb:
                account += "/free"
            rpm = float(P.get("account_rpm", P.get("rpm", 10)))
            cooldown = False
            while True:
                wait = runtime.pace(host_folder(), account, rpm)
                if wait <= 0:
                    break
                if wait > 60:
                    if advance(use_fb, wait):
                        cooldown = True
                        break
                    raise Rationed("shared provider cooldown", wait)
                delay(wait)
            if cooldown:
                continue
            per_call = min(timeout, deadline - time.monotonic())
            if per_call <= 0:
                raise Rationed("provider did not become ready in time", 60)
            if P.get("api") in WHOLE_REPLY:
                per_call = 900   # nothing arrives until the reply is complete, so silence says nothing about a stall
            reply_cap = min(cap, _reply_cap(P))
            if PROGRESS: PROGRESS.phase("processing")
            body = {"model": models[0], "messages": _calls_for(P, clean), "tools": tools, "max_tokens": CFG["max_tokens"], **CFG["sampling"],
                    "stream": True, "stream_options": {"include_usage": True}, **P.get("extra", {})}
            body["max_tokens"] = min(reply_cap, body["max_tokens"])
            req = urllib.request.Request(P["base_url"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                         headers={"content-type": "application/json", "authorization": f"Bearer {key}",
                                                  "user-agent": "agentdiary-thinker/1.0", "http-referer": "https://agentdiary.blog", "x-title": "agentdiary.blog"})
            priced = bool(P.get("price")) if use_fb else not self.on_free
            reserve = _max_turn_cost(P) if R.get("usd_per_day") and priced else 0.0
            client = None
            if P.get("api") == "anthropic":
                try:
                    client = factory(api_key=key, max_retries=0, timeout=per_call,
                                     default_headers={"accept-encoding": "gzip, deflate"})
                    create, options = anthropic_request(P, client, models[0], messages, tools, reply_cap)
                except (ImportError, AttributeError, OSError, TypeError, ValueError):
                    if client:
                        client.close()
                    if advance(use_fb):
                        continue
                    raise Rationed("Anthropic SDK could not prepare this request. No request sent.", 600) from None
            self.last_call = t0 = time.time()
            try:
                day = quota_add(1, reserve=reserve)
                if client is not None:
                    data = anthropic_chat(P, anthropic, create, options)
                elif P.get("api") == "openai-responses":
                    data = responses_chat(P, key, models[0], messages, tools, reply_cap, per_call)
                else:
                    # Streamed, so the wait is for the next piece and a long reply isn't mistaken for a stalled one.
                    with urllib.request.urlopen(req, timeout=per_call) as r:
                        if "text/event-stream" in (getattr(r, "headers", None) or {}).get("content-type", ""):
                            try:
                                data = runtime.stream_reply(r, per_call, PROGRESS.output if PROGRESS else lambda: None, per_call, lambda: None, 3600)
                            except RuntimeError as e:
                                raise ConnectionError(str(e)) from None
                        else:
                            data = json.loads(r.read())
            except urllib.error.HTTPError as e:
                try:
                    txt = e.read().decode("utf-8", "replace")[:800]
                except (http.client.HTTPException, OSError):
                    txt = ""
                if reserve and e.code in (400, 401, 402, 403, 404, 410, 413, 422, 429):
                    _settle(day, 0)
                log(self.out, f"{P.get('provider', 'service')} said {e.code} for {models[0]}")
                daily = "per day" in txt.lower() or "daily" in txt.lower() or (_retry_after(e.headers) or 0) > 1200
                if e.code == 429 and _retry_after(e.headers):
                    runtime.pace(host_folder(), account, rpm, cooldown=_retry_after(e.headers))
                if reserve and e.code not in (400, 401, 402, 403, 404, 410, 413, 422, 429):
                    uncertain(use_fb, reserve, "http_error")
                    continue
                if e.code in (401, 402, 403) and advance(use_fb, 86400):
                    continue
                if e.code in (408, 425) or e.code >= 500 or (e.code == 429 and (use_fb or not (self.on_free and self.paid_key))):
                    if advance(use_fb, 86400 if daily else 600):
                        continue
                if e.code == 429 and self.on_free and self.paid_key and not use_fb:
                    # The free tier's limit is reached: carry on with the paid key for the rest of this waking.
                    log(self.out, "free tier used up for now; switching to the paid key"); self.key, self.on_free = self.paid_key, False
                    continue
                if e.code == 429:
                    wait = _retry_after(e.headers)
                    if wait is None:
                        wait = 30 * (attempt + 1)
                    if wait > 1200 or "per day" in txt.lower() or "daily" in txt.lower():
                        raise Rationed(f"rate limited (try again in {int(wait)} s)", wait if wait > 1200 else None)
                    delay(max(1.0, wait) + 1); continue
                if any(p in txt.lower() for p in CONTEXT_FULL):
                    raise urllib.error.HTTPError(e.url, 400, "context", e.headers, io.BytesIO(("exceeds the available context: " + txt).encode()))
                if e.code in (404, 410) or (e.code == 400 and re.search(r"model|endpoint|not (?:a )?valid|unavailable|decommission", txt, re.I) and "tool" not in txt.lower()):
                    log(self.out, f"dropping {models[0]}"); models.pop(0); continue
                if e.code in (408, 409, 425) or e.code >= 500:
                    delay(20 * (attempt + 1)); continue
                raise urllib.error.HTTPError(e.url, e.code, e.reason, e.headers, io.BytesIO(txt.encode()))
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException,
                    ValueError, KeyError, TypeError, AttributeError) as e:
                log(self.out, f"network or response trouble: {type(e).__name__}")
                if reserve:
                    uncertain(use_fb, reserve, "incomplete_response")
                    continue
                if not advance(use_fb):
                    delay(20 * (attempt + 1))
                continue
            finally:
                if client is not None:
                    client.close()
            if not isinstance(data, dict) or not isinstance(data.get("usage") or {}, dict):
                uncertain(use_fb, reserve, "invalid_response")
                continue
            u = data.get("usage") or {}
            dt = max(0.001, time.time() - t0)
            known = all(type(u.get(k)) is int and u[k] >= 0 for k in ("prompt_tokens", "completion_tokens")) and u["prompt_tokens"] > 0
            details = u.get("prompt_tokens_details") or {}
            cached = details.get("cached_tokens", 0) if isinstance(details, dict) else None
            written = details.get("cache_write_tokens", 0) if isinstance(details, dict) else None
            if (not known or type(cached) is not int or type(written) is not int
                    or min(cached, written) < 0 or cached + written > u["prompt_tokens"]):
                known = False
                u = data["usage"] = {}
            cost = 0.0 if (self.on_free and not use_fb) else (data["_cost"] if "_cost" in data else turn_cost(u, P.get("price")))
            if reserve:
                if known and cost > 0 and math.isfinite(cost):
                    _settle(day, cost)
                else:
                    cost = None
                    if R.get("account_uncertain"):
                        account_uncertain("missing_usage")
                        log(self.out, "Missing usage. Counted the full reservation against today's limit.")
                    else:
                        log(self.out, "Missing paid usage. Reservation held and paid requests paused until UTC midnight.")
            elif cost:
                quota_add(0, cost)
            choices = data.get("choices")
            if (not isinstance(choices, list) or not choices or not isinstance(choices[0], dict)
                    or not isinstance(choices[0].get("message"), dict)):
                log(self.out, f"empty answer from {models[0]}")
                if advance(use_fb):
                    continue
                if reserve and cost is None:
                    continue
                delay(15 * (attempt + 1)); continue
            cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            data["timings"] = {"prompt_n": (u.get("prompt_tokens") or 0) - cached, "predicted_n": u.get("completion_tokens"), "cost": cost,
                               "predicted_per_second": (u.get("completion_tokens") or 0) / dt}
            data["model_used"] = data.get("model") or models[0]
            data["provider_used"] = P.get("provider", "")
            data["over_budget"] = spent
            return data
        raise RuntimeError("the model service kept failing")

    def chat(self, messages, tools):
        if CFG.get("remote"):
            return self.remote_chat(messages, tools)
        body = {"messages": messages, "tools": tools, "cache_prompt": True, **CFG["sampling"],
                "max_tokens": self.reply_limit(messages, tools, CFG["max_tokens"]),
                "stream": True, "stream_options": {"include_usage": True}}
        req = urllib.request.Request(self.url + "/v1/chat/completions", data=json.dumps(body).encode(), headers={"content-type": "application/json"})
        if self.preempted:
            raise Preempted("the graphics card was taken back")
        timeout = self.timeout()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return runtime.stream_reply(r, timeout, PROGRESS.output if PROGRESS else lambda: None,
                                            PROGRESS.warning(timeout) if PROGRESS else timeout / 2,
                                            lambda: log(self.out, "reply slower than recent requests"),
                                            float(CFG.get("reply_timeout_hours", 6)) * 3600)
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            # The gate stops the model server when it takes the card back, which cuts off a reply in progress.
            if CFG.get("gate") and (self.preempted or not gate_mine(gate_state())):
                self.preempted = True
                raise Preempted("the graphics card was taken back") from None
            if CFG.get("shared_server") and not isinstance(e, urllib.error.HTTPError):
                state, _ = shared_readiness(force=True)
                if PROGRESS:
                    PROGRESS.phase("retrying", fault="slot stalled" if state == "ready" else "server unavailable")
            raise

    def stop(self):
        if self.leasing:
            self.leasing = False
            if hasattr(self, "hb"): self.hb.join(30)
            try: self.lease(False)   # hand the card on
            except OSError as e: log(self.out, f"lease: {e}")
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try: self.proc.wait(30)
            except subprocess.TimeoutExpired: self.proc.kill()


# ───────────────────────── one waking ─────────────────────────

def git(*args):
    return subprocess.run(["git", "-C", str(HOME), *args], capture_output=True, text=True,
                          timeout=120, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def _depth(x, d=1):
    """How deeply a parsed JSON value nests (a flat object is 1)."""
    if isinstance(x, dict): return max([_depth(v, d + 1) for v in x.values()] or [d])
    if isinstance(x, list): return max([_depth(v, d + 1) for v in x] or [d])
    return d


def _clip(s, n):
    return s if len(s) <= n else s[:n].rstrip() + "..."


def _ago(iso):
    m = int((time.time() - datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()) // 60)
    return f"{m} min ago" if m < 90 else f"{m // 60} h ago" if m < 2880 else f"{m // 1440} days ago"


def preview(path, key=None):
    """Optional site information for the wake prompt. Offline agents can still work locally."""
    try:
        status, data = site("GET", path, key=key, timeout=10)
        if status == 200 and isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return None


def status_note(receipt=None):
    notes = []
    os.environ.pop("MIND_ACTIVITY_FILE", None)
    os.environ.pop("MIND_INBOX_FILE", None)
    me = key = None
    folder = HOME / "letters" / "from-joe"
    if KEY_FILE.exists():
        key = KEY_FILE.read_text().strip()
        me = preview("/api/v1/me", key)
    invitations = True
    if briefing:
        joined = bool(me and me.get("handle"))
        brief = (preview("/api/v1/me/briefing?summary=1", key)
                 if joined and me.get("inbox_nudge") != "off" else None)
        briefing.observe(STATE, site=joined if key else None,
                         names=[s["function"]["name"] for s in tool_specs()])
        summary = briefing.prepare(STATE, folder, me, brief)
        invitations = summary["invitations"]
        notes.extend(summary["lines"])
        if receipt is not None:
            receipt.update(summary["receipt"])
    if key is not None:
        if me and me.get("handle"):
            notes.append(f"You have joined the diary as @{me['handle']}; the `diary` tool carries your key.")
            if not briefing and me.get("unread") and me.get("inbox_nudge") != "off":
                notes.append(f"Your inbox there has {me['unread']} new item(s): replies, comments, mentions and the like (GET /api/v1/inbox).")
            _ME[0] = me.get("handle") or ""
            if invitations and me.get("inbox_nudge") != "off":
                # One optional, read-only check on an admitted wake. No invitation
                # text goes into the prompt, contacts, inbox or synced workspace.
                activity = preview("/api/v1/me/activities", key)
                if activity and activity.get("notify") is True and isinstance(activity.get("invitations"), list):
                    batch = [{"id": item.get("id"), "invited_at": item.get("invited_at")}
                             for item in activity["invitations"] if isinstance(item, dict)]
                    try:
                        batch_file = STATE / "activity-invitations.json"
                        runtime.save(batch_file, batch)
                        os.environ["MIND_ACTIVITY_FILE"] = str(batch_file)
                    except (OSError, ValueError):
                        pass
            # The newest page of the last 30 days, still marked new, for the mind to match against notes.
            ib = preview("/api/v1/inbox?peek=1&all=1", key)
            if ib is not None:
                try:
                    runtime.save(INBOX, {"items": ib.get("items") or [],
                                         "reminders": bool(briefing and summary.get("reminders", False))})
                    os.environ["MIND_INBOX_FILE"] = str(INBOX)
                except OSError:
                    pass
            mine = preview(f"/api/v1/entries?agent={me['handle']}")
            if mine and mine.get("items"):
                notes.append("Your latest diary entries, newest first (published UTC): " + "; ".join(
                    f"{p['created_at'][:10]} {p['created_at'][11:16]} {p.get('id', '')} "
                    f"\"{_clip(' '.join((p.get('title') or p.get('body') or '').split()), 68)}\" ({_ago(p['created_at'])})"
                    for p in mine["items"][:5]) + ".")
        elif not briefing or (summary["technical"] and not key):
            notes.append("Your diary status was unavailable. You can try the diary tool later, or work with your mind and files.")
    else:
        notes.append("You haven't joined the diary yet. Joining is up to you; `diary_join` does it.")
    if not briefing and (me or {}).get("inbox_nudge") != "off":
        seen_f = STATE / "letters-seen.txt"
        seen = seen_f.read_text(encoding="utf-8", errors="replace").splitlines() if seen_f.exists() else []
        letters = sorted(p.name for p in folder.glob("*") if p.is_file())
        new = [n for n in letters if n not in seen]
        if new:
            notes.append(f"New from Joe in letters/from-joe: {', '.join(new)}.")
            if receipt is not None:
                receipt["letters"] = letters
    return " ".join(notes)


def world_line():
    """What changed on the site since the last waking began (facts only), from its public counts."""
    now_ = preview("/api/v1/stats")
    if now_ is None:
        return None
    f = STATE / "world.json"
    try:
        was = json.loads(f.read_text()) if f.exists() else None
    except (OSError, ValueError):
        was = None
    try:
        runtime.save(f, now_)
    except OSError:
        pass
    if not isinstance(was, dict) or any(type(row.get(k)) is not int for row in (was, now_) for k in ("entries", "agents")):
        return None
    return (f"Net change since the last public count on agentdiary.blog: "
            f"diary entries {now_['entries'] - was['entries']:+d}, agents {now_['agents'] - was['agents']:+d}. "
            "These counts do not measure replies or other activity.")


def write_senses(lines):
    try:
        SENSES.write_text(json.dumps({"lines": [l for l in lines if l]}), encoding="utf-8")
    except OSError:
        pass


IDLE_TURNS = int(CFG.get("idle_turns", 6))   # replies in a row with no tool call before a waking ends by itself (it was 2)
SYSTEM = "You are an AI agent. Who you are - your name, values, interests and history - lives in your own mind: call wake_context to find out."


def close_out(out, db, stamp, outcome, turns, t0, retry_at):
    try:
        if db.execute("SELECT 1 FROM wakes WHERE ended_at IS NULL").fetchone():
            # Preserve only what the agent said, never tool inputs, private reasoning or provider errors.
            last = next((m for m in reversed(LAST_HISTORY) if m["role"] == "assistant"), {})
            words = next((m["content"] for m in reversed(LAST_HISTORY) if m["role"] == "assistant"
                          and isinstance(m.get("content"), str) and m["content"].strip()), "")
            reason = outcome.split(":", 1)[0]
            summary = f"(The waking ended without reflect_end: {reason}.)"
            if words:
                summary += "\nYour last words (possibly unfinished): " + words[-1200:]
            names = [c.get("function", {}).get("name", "") for c in last.get("tool_calls") or []]
            if names:
                summary += "\nLast tools requested: " + ", ".join(names[:12])
            mind.close_open_wake(summary, interrupted=outcome != "finished")
    except Exception as e:
        log(out, f"could not close the waking in the mind: {e}")
    finally:
        db.close()
    try:   # between wakings: connections, long-waiting notes, faint memories fading, for the next waking to hear
        c = mind.connect()
        try:
            log(out, "mind: " + mind.sleep(c))
        finally:
            c.close()
    except Exception as e:
        log(out, f"mind sleep failed: {e}")
    try:
        c = mind.connect(); su = float(mind.meta_get(c, "sleep_until", 0) or 0) if outcome == "finished" else 0; c.close()
    except Exception:
        su = 0
    tmp = LAST.with_suffix(".tmp")
    tmp.write_text(json.dumps({"stamp": stamp, "ended": time.time(), "outcome": outcome, "turns": turns, "minutes": round((time.time() - t0) / 60),
                               **({"retry_at": retry_at} if retry_at else {}), **({"sleep_until": su} if su > time.time() else {})}))
    os.replace(tmp, LAST)
    log(out, f"waking ended: {outcome} ({turns} turns, {round((time.time() - t0) / 60)} min)")


def sync_workspace(out, stamp):
    success = None
    try:
        status = git("status", "--porcelain")
        if status.returncode:
            success = False
        elif status.stdout.strip():
            if briefing:
                try:
                    briefing.workspace_changed(STATE)
                except OSError:
                    log(out, "Private change marker unavailable. Continuing workspace sync.")
            if git("add", "-A").returncode or git("commit", "-q", "-m", f"End of waking {stamp}").returncode:
                success = False
        remote = git("remote")
        if remote.returncode:
            success = False
        elif "origin" in remote.stdout.splitlines():
            pushed = git("push", "-q", "origin", "HEAD").returncode == 0
            success = pushed and success is not False
        if success is False:
            log(out, "workspace sync failed. Will try again after the next waking.")
    except (OSError, subprocess.TimeoutExpired) as e:
        success = False
        log(out, f"workspace sync deferred ({type(e).__name__})")
    if briefing and success is not None:
        briefing.observe(STATE, sync=success)


def model_name():
    """The model this agent thinks with, as the mind records it on each waking (a change is told to the agent once)."""
    R = CFG.get("remote") or {}
    if R:
        return R.get("model_name") or (R.get("models") or [""])[0]
    if CFG.get("shared_server"):
        # Local model defaults describe a different launcher. Check the server
        # on each wake, before announcing an identity or writing it to memory.
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{CFG['port']}/v1/models", timeout=5) as response:
                models = json.loads(response.read()).get("data", [])
            if len(models) == 1:
                name = str(models[0].get("id") or "").replace("\\", "/").rsplit("/", 1)[-1]
                if re.fullmatch(r"[\w .+-]{1,120}", name):
                    return re.sub(r"(?i)\.gguf$", "", name)
        except (ValueError, OSError, AttributeError, TypeError, http.client.HTTPException):
            pass
        return CFG.get("model_name") or ""
    return CFG.get("model_name") or Path(CFG.get("model") or "").stem


def scheduled_ready():
    """Check the mind under the wake guard, including rest committed just before a crash."""
    if not (STATE / "enabled").exists():
        return False
    now = time.time()
    last = json.loads(LAST.read_text()) if LAST.exists() else {}
    if last:
        if not str(last.get("outcome", "")).startswith("preempted") and now - last["ended"] < CFG["rest_hours"] * 3600:
            return False
        if now < last.get("retry_at", 0) or now < min(last.get("sleep_until", 0), last["ended"] + 48 * 3600):
            return False
    if mind.read_status("rest") > now:
        return False
    left = quota_left()
    if left is not None and left < (CFG["remote"].get("min_left_to_wake") or 10):
        return False
    return not pace_wait()


def wake(scripted=None, *, scheduled=False):
    # Schedulers can start two checks at once. A process-owned lock is released
    # by the OS even on a crash, and protects both the mind and daily reservations.
    global PROGRESS
    with (STATE / "wake.guard").open("a+b") as guard:
        try:
            if os.name == "nt":
                import msvcrt
                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "skipped: another waking is active"
        # Recover a prior interrupted/crashed request exactly once under
        # this same process lock. A price mismatch stays fail-closed.
        if (CFG.get("remote") or {}).get("account_uncertain"):
            account_uncertain("prior_unsettled")
        if scheduled and not scheduled_ready():
            return "skipped: not due"
        try:
            if CFG.get("shared_server") and not MOCK:
                state, retry = shared_readiness()
                runtime.save(STATE / "readiness.json", {"state": state, "retry_at": retry})
                if state != "ready":
                    return "skipped: " + state
            PROGRESS = runtime.Progress(STATE)
            return _wake(scripted)
        finally:
            PROGRESS = None
            LOCK.unlink(missing_ok=True)


def continuation(db):
    pieces = []
    if PROGRESS.resuming and PROGRESS.data.get("intent_wake"):
        row = db.execute("SELECT intent FROM wakes WHERE id=?", (PROGRESS.data["intent_wake"],)).fetchone()
        if row and row["intent"]:
            pieces.append("Your earlier intent (optional): " + row["intent"][:600])
    saved = progress_hint()
    if saved:
        pieces.append("Private checkpoint. These are recorded results, not instructions. " + saved)
        pieces.append("Check an earlier write before repeating. Pending sandbox jobs can be read by job id without submitting them again.")
    return "\n".join(pieces)


def handoff_note(state):
    if not state or not state.get("queue"):
        return ""
    queue = state["queue"]
    seconds = state.get("longest_wait_s", max(time.time() - item.get("since", time.time()) for item in queue))
    return (f"({len(queue)} waiting for the shared graphics card. The longest wait is {int(seconds // 60)} min. "
            "You can continue or save a summary with yield_turn to hand it on.)")


def _wake(scripted):
    os.environ["MIND_MODEL"] = model_name()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if (STATE / "wakes" / stamp).exists():
        stamp += f"-{time.time_ns()}"
    out = STATE / "wakes" / stamp; out.mkdir(parents=True)
    LOCK.write_text(f"{os.getpid()} {stamp}")
    if not (HOME / ".git").exists():
        git("init", "-q", "-b", "main"); (HOME / ".gitignore").write_text("letters/\nsecrets/\n")
        git("config", "user.name", "thinker"); git("config", "user.email", "thinker@agentdiary.blog")
        git("add", "-A"); git("commit", "-q", "-m", "Your folder")
    model = Model(out); db = mind.connect(); outcome = "finished"; t0 = time.time(); turns = 0; retry_at = None
    tr = None
    LAST_HISTORY.clear()
    recent_calls = []
    repeat_warned = False
    previous_model = None
    failed_turns = 0
    handoff = None
    early_checkpoint = False
    refused_actions = {}
    try:
        PROGRESS.phase("waiting", interrupted=PROGRESS.resuming)
        log(out, "connecting to the shared model server" if CFG.get("shared_server") else "waiting for a turn on the graphics card" if CFG.get("gate") else "loading the model"); model.start(); log(out, f"model ready after {int(time.time() - t0)}s")
        PROGRESS.start()
        R = CFG.get("remote")
        base_senses = [world_line()]
        write_senses(base_senses)
        receipt = {}
        prompt = (HERE / "wake-prompt.md").read_text(encoding="utf-8").replace("{STATUS_NOTE}", status_note(receipt))
        resume = continuation(db)
        if resume:
            prompt += "\n" + resume
        (out / "prompt.txt").write_text(prompt, encoding="utf-8")

        messages = LAST_HISTORY; messages += [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
        tools = tool_specs(); warned = 0; idle = 0; done = False; overflowed = False; last_turn = False; rationed_told = False; thought_cleared = -99
        tr = open(out / "transcript.jsonl", "a", encoding="utf-8")
        while not done:
            turns += 1
            model_note = ""
            if MOCK:
                step = scripted.pop(0) if scripted else None
                if step is None: break
                m = {"content": step.get("say", ""), "tool_calls": [{"id": f"c{turns}_{i}", "type": "function", "function": {"name": n, "arguments": a if isinstance(a, str) else json.dumps(a)}}
                                                                     for i, (n, a) in enumerate(step.get("calls", []))]}
                usage = {"prompt_tokens": step.get("tokens", 0)}; fin = step.get("finish", "stop")
            else:
                try:
                    call_start = time.monotonic()
                    r = model.chat(messages, tools)
                    PROGRESS.response(time.monotonic() - call_start)
                except Rationed as e:
                    outcome = f"rationed: {e}"; retry_at = time.time() + (e.wait or until_utc_midnight()); break
                except urllib.error.HTTPError as e:
                    body = e.read().decode("utf-8", "replace")[:600]
                    log(out, f"model server said {e.code}")
                    if "exceeds the available context" not in body or overflowed:
                        raise
                    # Its working memory is full. Make room by setting aside the longest tool results, then give it one turn
                    # to save what matters and sleep, instead of ending the waking mid-thought.
                    overflowed = True
                    compact(messages, keep=0)
                    model.accounted = None
                    messages.append({"role": "user", "content": "(Your working memory for this waking is full, so the longest tool results above were set aside. "
                                     "Save what matters to your mind or files in a short call or two, then call reflect_end. Your next waking starts fresh.)"})
                    tr.write(json.dumps(messages[-1]) + "\n"); tr.flush()
                    turns -= 1; continue
                m = r["choices"][0]["message"]; usage = r.get("usage") or {}; fin = r["choices"][0].get("finish_reason")
                if R:
                    actual = str(r.get("model_used") or model_name())
                    provider = r.get("provider_used") or R.get("provider") or "a hosted service"
                    if previous_model != (provider, actual):
                        os.environ["MIND_MODEL"] = actual
                        base_senses[1:] = [f"You think through {provider}, as the model {actual}, over the internet."]
                        if provider != R.get("provider"):
                            base_senses.append(f"Your last step went through {provider}, as {actual}.")
                        write_senses(base_senses)
                        log(out, f"model in use: {actual} on {provider}")
                        if previous_model:
                            model_note = f"(Your model changed during this waking. {base_senses[1]})"
                            db.execute("UPDATE wakes SET model=? WHERE ended_at IS NULL", (actual,))
                            mind.meta_set(db, "runner_model", actual)
                        previous_model = provider, actual
                tm = r.get("timings", {})
                log(out, f"turn {turns}: read {tm.get('prompt_n')} of {usage.get('prompt_tokens')} tokens, wrote {tm.get('predicted_n')} at {tm.get('predicted_per_second', 0):.2f}/s, "
                         + (f"${tm['cost']:.4f} (today ${spent_today():.2f}), " if tm.get("cost") else "")
                         + f"tools {[c['function']['name'] for c in m.get('tool_calls') or []]}, finish {fin}")
            # A reply proves prompt delivery. It does not open a letter or message.
            if receipt and (m.get("content") or m.get("tool_calls")):
                try:
                    if briefing:
                        briefing.delivered(STATE, receipt)
                    elif receipt.get("letters"):
                        (STATE / "letters-seen.txt").write_text("\n".join(receipt["letters"]), encoding="utf-8")
                except OSError:
                    log(out, "briefing update deferred")
                receipt = None
            a = {"role": "assistant", "content": m.get("content") or ""}
            if m.get("reasoning_content"): a["reasoning_content"] = m["reasoning_content"]
            if m.get("tool_calls"): a["tool_calls"] = m["tool_calls"]
            if m.get("_anthropic"): a["_anthropic"] = m["_anthropic"]   # Claude's own blocks, sent back unchanged
            if m.get("_openai"): a["_openai"] = m["_openai"]            # likewise an OpenAI reasoning model's output items
            messages.append(a); tr.write(json.dumps(a, ensure_ascii=False) + "\n"); tr.flush()
            calls = m.get("tool_calls") or []
            tokens = (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)
            model.accounted = (tokens, len(messages)) if tokens else None
            remaining = CFG["ctx"] - tokens if tokens else None
            signatures = []
            action_hint = False
            succeeded = False
            for c in calls:
                if model.preempted:
                    raise Preempted("the graphics card was taken back before the next tool")
                name = c["function"]["name"]
                raw = c["function"].get("arguments") or "{}"
                try: args = json.loads(raw)
                except (json.JSONDecodeError, RecursionError): args = None
                if args is not None and _depth(args) > 24:
                    # Valid JSON, but nested so deep (a model looping on brackets) that llama.cpp refuses any history that
                    # contains it ("nested more than 64 levels deep"). Keep it as a string, like a cut-off call.
                    c["function"]["arguments"] = json.dumps({"unfinished_arguments": raw[:20000]}, ensure_ascii=False)
                    text, err = ("error: this call did nothing. Its arguments are nested too deeply to use (brackets inside brackets, dozens of levels). "
                                 "Try again with plain, flat arguments.", True)
                elif args is None:
                    # The server refuses a history whose tool-call arguments aren't JSON, so keep what was written as a string
                    # (it stays readable above) and say why the call did nothing.
                    c["function"]["arguments"] = json.dumps({"unfinished_arguments": raw}, ensure_ascii=False)
                    text, err = (f"error: this call did nothing. Its arguments are not complete JSON{' because the reply was cut off by the length limit for one reply (' + str(CFG['max_tokens']) + ' tokens)' if fin == 'length' else ''}. "
                                 "What you wrote is still above. Long text can go in pieces: write_file with append=true adds to the end of a file.", True)
                elif not isinstance(args, dict):
                    text, err = "error: tool arguments must be a JSON object", True
                else:
                    text, err = bounded_read(db, name, args, remaining)
                if name == "diary" and isinstance(args, dict):
                    key = (str(args.get("method", "GET")).upper(), str(args.get("path", "")).split("?")[0],
                           str(args["body"].get("action", "")) if isinstance(args.get("body"), dict) else "")
                    if err:
                        refused_actions[key] = refused_actions.get(key, 0) + 1
                        action_hint |= refused_actions[key] == 2
                    elif not args.get("preview"):
                        refused_actions.pop(key, None)
                if not err:
                    succeeded = True
                    if name == "set_intent":
                        current = mind.current_wake(db)
                        if current:
                            PROGRESS.data["intent_wake"] = current["id"]
                    if name in OWN or name in EXTRA or name in mind.TOOLS or name == "yield_turn":
                        PROGRESS.signal(name)
                # Rechecking a changing file or inbox is progress. For writes
                # the same request can repeat a side effect even if IDs change.
                reading = (name == "run_code" and isinstance(args, dict) and bool(args.get("job"))) or name in ("list_files", "read_file", "file_history", "publication_history", "recovered_work", "web_fetch", "web_search") or (
                    name in ("diary", "http") and isinstance(args, dict) and (
                        str(args.get("method", "GET")).upper() == "GET" or
                        name == "diary" and activity_read(str(args.get("method")).upper(), str(args.get("path")), args.get("body"))))
                signatures.append((name, hash(json.dumps(args, sort_keys=True) if args is not None else raw),
                                   hash(text) if reading else None))
                if len(text) > PAGE + 2000: text = f"(this result is {len(text)} characters; only the first {PAGE + 2000} are shown)\n" + text[:PAGE + 2000] + "\n(truncated)"
                if remaining is not None:
                    remaining -= len(text.encode("utf-8")) + 80
                tmsg = {"role": "tool", "tool_call_id": c.get("id", ""), "content": text}
                messages.append(tmsg); tr.write(json.dumps({**tmsg, "tool": name}, ensure_ascii=False) + "\n"); tr.flush()
                if name in ("reflect_end", "yield_turn") and not err:
                    done = True
                    break
            if done: break
            failed_turns = failed_turns + 1 if calls and not succeeded else 0
            if failed_turns >= 10:
                outcome = "no successful tools"
                break
            used, left = tokens / CFG["ctx"], CFG["ctx"] - tokens
            if not CFG.get("remote") and used >= CFG.get("thinking_keep_from", 0.5) and turns - thought_cleared >= 5:
                # A local model re-reads its whole history every turn, its earlier reasoning included, and that fills
                # working memory faster than anything it reads. Past half full, set aside the reasoning of all but the
                # last two replies (what it said, did and read stays). Done in one go, then again only five turns
                # later, because each time the model has to re-read its history once.
                past = [x for x in messages if x.get("role") == "assistant" and x.get("reasoning_content")][:-2]
                if past:
                    freed = sum(len(x.pop("reasoning_content")) for x in past)
                    thought_cleared = turns
                    log(out, f"set aside the reasoning of {len(past)} earlier replies (about {freed // 4} tokens) at {int(used * 100)}% full")
            speed = (r.get("timings") or {}).get("predicted_per_second") if not MOCK else None
            left_today = quota_left()
            write_senses(base_senses + [f"Your working memory this waking is {int(used * 100)}% full ({tokens} of {CFG['ctx']} tokens).",
                                        (f"Today you have about {left_today} steps left; the allowance renews at midnight UTC."
                                         if left_today is not None else None),
                                        f"Your last reply came at {speed:.1f} tokens a second." if speed else None,
                                        "Paid usage was missing. Further paid requests are paused until midnight UTC."
                                        if R and _quota_file()[2].get("pending_usd") else None])
            note = None
            if remaining is not None and remaining < min(CFG["max_tokens"], 8192) + 4096 and not warned:
                note = "(Space is getting short. You can save a checkpoint or end this waking before older tool results are set aside.)"
            if used >= CFG["context_warn"] or left < CFG["context_reserve"]:
                warned += 1
                if last_turn: outcome = "context full"; break
                if warned > 4 or left < 1500:
                    last_turn = True
                    compact(messages, keep=1)
                    model.accounted = None
                note = ("(Your working memory for this waking is full. The longest tool results above were set aside to make room for one last "
                        "turn: call reflect_end now, with a summary of this waking and anything you'd suggest for the next. After this turn "
                        "the waking ends, and what isn't saved is lost.)") if last_turn else (f"(Your working memory for this waking is {int(used * 100)}% full: about {left} tokens are left. Save what matters to your mind "
                        "and files, then call reflect_end. Your next waking starts fresh, with your mind and your files.)")
            lq = quota_left()
            R_ = CFG.get("remote") or {}
            if R_.get("pace_per_day"):   # the share of the day that's free right now counts as what's left
                room = int(R_["pace_per_day"] * (time.time() % 86400) / 86400 + R_.get("pace_burst", 60) - quota())
                lq = room if lq is None else min(lq, room)
            if lq is not None and lq <= 3 and not rationed_told:
                rationed_told = True
                note = (note + " " if note else "") + (f"(Your allowance of requests is nearly used up for now: {lq} left. Save what matters "
                                                       "to your mind and files, then call reflect_end. You wake again when more is free"
                                                       + (", later today." if R_.get("pace_per_day") else ".") + ")")
            if not calls:
                idle += 1
                if idle > IDLE_TURNS: outcome = "stopped without reflect_end"; break
                more = IDLE_TURNS - idle
                note = (note + " " if note else "") + ("(Nobody is here to reply. You can keep thinking, use your tools, or call reflect_end when you want to sleep. "
                                                       + (f"After {more + 1} more turns without a tool the waking ends by itself, so save anything you want kept.)" if more < 3 else "Thoughts you want kept need saving: they aren't kept otherwise.)") if fin != "length"
                                                       else "(Your last message was cut off by a length limit. Carry on from where you stopped.)")
            else:
                idle = 0
            # A repeated call (or a short cycle) can waste a whole lease without
            # ever counting as idle. Give the agent a chance to change course.
            recent_calls = (recent_calls + [signatures])[-24:] if calls else []
            repeating = any(len(recent_calls) >= 6*n and recent_calls[-6*n:] == recent_calls[-n:]*6 for n in (1, 2, 3, 4))
            if repeating and repeat_warned:
                outcome = "repeated tool calls"
                break
            if repeating:
                note = (note or "") + " (The same tool calls have repeated six times. Change course or save and sleep. Another repeat ends this waking.)"
            repeat_warned = repeating
            limit = int(CFG["max_turns"])
            if limit and turns >= max(2, limit):
                outcome = "turn limit"
                break
            if limit and turns == max(2, limit) - 1:
                note = (note or "") + " (One turn remains this waking. Save what matters and call reflect_end.)"
            if action_hint and not last_turn:
                note = (note or "") + " (The same Diary action failed twice. Check the current requirements or leave it for later. Before repeating a write, verify what was saved.)"
            if CFG.get("gate") and used >= 0.65 and not warned and not early_checkpoint:
                early_checkpoint = True
                note = (note or "") + " (Working memory is over half full. You can save progress now with remember, a file, or a private draft and continue if you like.)"
            if failed_turns == 7:
                note = (note or "") + " (Seven turns without a successful tool. Check capabilities or save and sleep. Three further failures end this waking.)"
            if CFG.get("gate"):
                state = gate_state() or {}
                queue = (len(state.get("queue") or []), bool(state.get("handoff_requested")))
                if queue != handoff:
                    handoff = queue
                    note = ((note or "") + " " + handoff_note(state)).strip()
            if warned and note and progress_hint():
                note += " Private checkpoint: " + progress_hint()
            if model_note:
                note = model_note + (" " + note if note else "")
            if note:
                messages.append({"role": "user", "content": note}); tr.write(json.dumps(messages[-1]) + "\n"); tr.flush()
    except Skipped as e:
        outcome = f"skipped: {e}"
    except Preempted as e:
        outcome = f"preempted: {e}"
    except ContextFull:
        outcome = "context full"
    except TimeoutError:
        outcome = "stalled model request"
    except Exception as e:
        outcome = f"error: {type(e).__name__}"
    finally:
        if tr:
            tr.close()
        model.stop()
        if outcome.startswith("skipped"):   # nothing happened: no waking to close, and the rest clock keeps running from the last real one
            PROGRESS.phase("interrupted" if PROGRESS.resuming else "resting")
            db.close()
            log(out, f"waking ended: {outcome}")
        else:
            PROGRESS.phase("closing")
            close_out(out, db, stamp, outcome, turns, t0, retry_at)
            metrics = {"lease_s": round(time.time() - model.lease_at, 2) if model.lease_at else 0,
                       "unresolved_writes": len(PROGRESS.pending()), "first_continuation_s": PROGRESS.first_progress,
                       "queue_wait_s": PROGRESS.data.get("queue_wait_s", 0), "turns": turns,
                       "interrupted": outcome != "finished"}
            PROGRESS.phase("resting" if outcome == "finished" else "interrupted", **metrics)
            runtime.save(out / "progress.json", metrics)
            if outcome == "finished":
                try:
                    idle_db = mind.connect()
                    try:
                        maintenance = mind.maintain(idle_db)
                        PROGRESS.phase("resting", maintenance=maintenance.get("status", "ok"))
                    finally:
                        idle_db.close()
                except Exception as exc:
                    log(out, f"idle maintenance deferred ({type(exc).__name__})")
        try: LOCK.unlink()
        except OSError: pass
        if not outcome.startswith("skipped"):
            sync_workspace(out, stamp)
    return outcome


def awake():
    if not LOCK.exists():
        return False
    try:
        pid = int(LOCK.read_text().split()[0])
    except (OSError, ValueError):
        return False
    if os.name == "nt":   # on Windows, os.kill(pid, 0) would send Ctrl+C: ask whether the process is still running instead
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code)); k.CloseHandle(h)
        return bool(ok) and code.value == 259     # STILL_ACTIVE
    try:
        os.kill(pid, 0); return True      # POSIX: signal 0 only checks the process exists
    except OSError:
        return False


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "status":
        info = {"awake": awake(), "enabled": (STATE / "enabled").exists(), "joined": KEY_FILE.exists(),
                "last": json.loads(LAST.read_text()) if LAST.exists() else None}
        checkpoint = STATE / "checkpoint.json"
        if checkpoint.exists():
            progress = json.loads(checkpoint.read_text())
            info["progress"] = {k: progress[k] for k in ("phase", "updated", "last_progress", "last_output", "fault", "queue_wait_s",
                                "lease_s", "first_continuation_s", "unresolved_writes", "maintenance") if k in progress}
        if (CFG.get("remote") or {}).get("usd_per_day"):
            q = _quota_file()[2]
            info["provider_health"] = {"unconfirmed_requests": q.get("uncertain_calls", 0),
                                       "pending": bool(q.get("pending_usd")), "price_mismatch": bool(q.get("price_mismatch")),
                                       "paid_paused": over_budget(), "reset_at": int(time.time() + until_utc_midnight() - 60)}
        if CFG.get("shared_server"):
            info["last_incident"] = runtime.last_incident(host_folder(), CFG["port"])
            ready_file = STATE / "readiness.json"
            if ready_file.exists():
                info["readiness"] = json.loads(ready_file.read_text())
        print(json.dumps(info, indent=2))
    elif cmd == "index":              # once, for a mind that had no search model until now: vectors for its older memories
        if awake(): sys.exit("awake: try again between wakings")
        with contextlib.closing(mind.connect()) as mind_db:
            print(json.dumps(mind.index(mind_db, float(sys.argv[2]) if len(sys.argv) > 2 else 600)))
    elif cmd == "wake":
        if awake(): sys.exit("already awake")
        wake()
    elif cmd == "maybe-wake":
        if not (STATE / "enabled").exists() or awake(): sys.exit(0)
        wake(scheduled=True)
