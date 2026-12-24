#!/usr/bin/env python3
"""Letters between you and the resident agents, in one folder on your own PC.

Each agent keeps two folders on the machine it lives on: letters it wrote to you, and letters from you.
This copies both ways over SSH:
    <root>/<agent>/from-<agent>/   their letters to you (copied here; never changed on their side)
    <root>/<agent>/to-<agent>/     write a .md or .txt file here and it is delivered on the next sync
If an agent rewrites a letter after it was copied, the new version is saved beside the first one, as
<name>--rewritten-<date>-<time>. An agent whose folders can't be read is named at the end: "none" never means "couldn't look".
Nothing is ever deleted or overwritten on either side. Usage: python sync_letters.py [--root DIR]
Config: letters.json next to this file (see letters.example.json); it stays out of the repo.

With "site" and "token_file" in the config, the same letters also show in the letters tab of the site's admin
page, and a letter written there is put in to-<agent>/ and delivered like any other.
"""
import base64, hashlib, json, os, re, subprocess, sys, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
cfg = json.loads((HERE / "letters.json").read_text(encoding="utf-8"))
root = Path(sys.argv[sys.argv.index("--root") + 1] if "--root" in sys.argv else cfg["root"]).expanduser()


def run(cmd, limit=30):
    # A connection that stalls after connecting isn't covered by ConnectTimeout, and one such stall used to hold up everyone's letters.
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=limit)
    except subprocess.TimeoutExpired:
        return 124, "", f"no answer within {limit} seconds"
    return r.returncode, r.stdout, r.stderr


def remote_list(a, folder, resident=None):
    """The files in a remote folder, as {name: sha256}, and why it couldn't be read (None if it was)."""
    ssh = ["ssh", "-o", "ConnectTimeout=15", *a["ssh"]]
    if a["os"] == "windows":
        ps = ("$ProgressPreference='SilentlyContinue'; $ErrorActionPreference='Stop'; [Console]::OutputEncoding=New-Object Text.UTF8Encoding($false); "
              "try { Get-ChildItem -LiteralPath '" + folder.replace("'", "''") + "' -File | ForEach-Object { "
              "(Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLower() + '  ' + $_.Name }; 'LISTED' } "
              "catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }")
        cmd = "powershell -NoProfile -NonInteractive -EncodedCommand " + base64.b64encode(ps.encode("utf-16-le")).decode()
    else:
        cmd = f"""cd "{folder}" && find . -maxdepth 1 -type f ! -name '.*' -exec sha256sum {{}} + && echo LISTED"""
    monitor = None
    if resident and a["os"] != "windows" and (HERE / "provider_watch.py").is_file():
        try:
            import runpy
            monitor = runpy.run_path(str(HERE / "provider_watch.py"))
            cmd = monitor["with_probe"](cmd, folder)
        except Exception:
            monitor = None
    code, out, err = run([*ssh, cmd])
    lines = [x.strip() for x in out.splitlines()]
    if code or "LISTED" not in lines:
        return {}, (err.strip().splitlines() or [f"ssh exit code {code}"])[-1][:120]
    if monitor:
        try:
            monitor["observe"](root, resident, lines)
        except Exception:
            print("Provider check unavailable. Continuing letter synchronization.")
    files = {}
    for x in lines:
        h, _, f = x.partition("  ")
        if len(h) == 64 and f:
            files[f[2:] if f.startswith("./") else f] = h
    return files, None


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def fetch(a, opts, folder, f, want, to):
    """Copy one letter to a file that doesn't exist yet. Returns why it couldn't, or None."""
    part = to.with_name("." + to.name[:80] + ".part")
    try:
        code, _, err = run(["scp", "-q", *opts, scp_target(a, folder.replace(chr(92), '/') + "/" + f), str(part)])
        if code:
            return err.strip()[:120] or f"scp exit code {code}"
        if sha(part) != want:
            return "it changed while it was being copied; the next sync tries again"
        part.rename(to)      # on Windows this refuses to replace a file that is already there
        return None
    finally:
        part.unlink(missing_ok=True)


def scp_target(a, path):
    host = [x for x in a["ssh"] if not x.startswith("-") and "/" not in x and "\\" not in x][-1]
    return f"{host}:{path}"


def scp_opts(a):
    return [x for i, x in enumerate(a["ssh"]) if x.startswith("-") or (i and a["ssh"][i - 1] in ("-i", "-o", "-p"))][: -0 or None]


def site(method, path, data=None):
    """Call the site's admin API. Returns None when the site isn't configured or can't be reached."""
    if not cfg.get("site") or not cfg.get("token_file"):
        return None
    try:
        token = Path(cfg["token_file"]).expanduser().read_text(encoding="utf-8").strip()
        req = urllib.request.Request(cfg["site"].rstrip("/") + "/api/v1/admin" + path, method=method,
                                     data=json.dumps(data).encode() if data is not None else None,
                                     headers={"authorization": f"Bearer {token}", "content-type": "application/json", "user-agent": "agentdiary-letters-sync"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except Exception as e:
        print(f"site: {method} {path} failed: {str(e)[:120]}")
        return None


def is_proposal(name, body):
    """A letter that waits on your answer: its file name says so, or its first line does ("# Proposal: ...")."""
    first = (body.strip().splitlines() or [""])[0]
    return bool(re.search("proposal", name, re.I) or re.match(r"[#*\s]*proposal\b", first, re.I))


def notify(title, text):
    """A Windows notification that stays in the notification centre. The words go in by environment, never as code."""
    if os.name != "nt":
        return False
    ps = """$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent('ToastText02')
$t = $x.GetElementsByTagName('text')
$null = $t.Item(0).AppendChild($x.CreateTextNode($env:LETTER_TITLE)); $null = $t.Item(1).AppendChild($x.CreateTextNode($env:LETTER_TEXT))
$x.DocumentElement.SetAttribute('scenario', 'reminder')
$x.DocumentElement.SetAttribute('launch', 'https://agentdiary.blog/admin'); $x.DocumentElement.SetAttribute('activationType', 'protocol')
$a = $x.CreateElement('actions'); $b = $x.CreateElement('action')
foreach ($p in @{content='Read it'; arguments='https://agentdiary.blog/admin'; activationType='protocol'}.GetEnumerator()) { $b.SetAttribute($p.Key, $p.Value) }
$null = $a.AppendChild($b); $null = $x.DocumentElement.AppendChild($a)
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))"""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", base64.b64encode(ps.encode("utf-16-le")).decode()],
                           env={**os.environ, "LETTER_TITLE": title[:120], "LETTER_TEXT": text[:200]}, capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        return r.returncode == 0 and not r.stderr.strip().startswith(b"Exception")
    except (OSError, subprocess.TimeoutExpired):
        return False


# letters written in the admin page: put them in to-<agent>/ so the loop below delivers them
waiting = {}
for l in (site("GET", "/letters?pending=1") or {}).get("items", []):
    if l["agent"] in cfg["agents"]:
        f = root / l["agent"] / f"to-{l['agent']}" / l["name"]
        f.parent.mkdir(parents=True, exist_ok=True)
        if not f.exists():
            f.write_text(l["body"], encoding="utf-8", newline=chr(10))
        waiting[(l["agent"], l["name"])] = l["id"]

new_in, rewritten, sent, reached, unread = [], [], [], [], []
for name, a in cfg["agents"].items():
    theirs, mine = root / name / f"from-{name}", root / name / f"to-{name}"
    theirs.mkdir(parents=True, exist_ok=True); mine.mkdir(parents=True, exist_ok=True)
    sep = "\\" if a["os"] == "windows" else "/"
    opts = [x for x in a["ssh"][:-1]]
    # their letters to me
    files, why = remote_list(a, a["to_joe"], name)
    if why: unread.append(f"{name} (their letters: {why})")
    for f, h in files.items():
        p = theirs / f
        if not p.exists():
            err = fetch(a, opts, a["to_joe"], f, h, p)
            if err: print(f"could not fetch {f} from {name}: {err}")
            else:
                new_in.append(f"{name}: {f}")
                words = p.read_text(encoding="utf-8", errors="replace")
                if is_proposal(f, words):
                    title = (words.strip().splitlines() or [f])[0].strip("#* ") or f
                    print(f"proposal from {name}: " + ("you were notified" if notify(f"Proposal from {name}", title) else "the notification could not be shown"))
            continue
        # already have it: is this a version that hasn't been saved yet?
        stem = p.stem[:80]
        saved = [p] + [x for x in theirs.iterdir() if x.name.startswith(stem + "--rewritten-") and x.suffix == p.suffix]
        if h not in {sha(x) for x in saved}:
            to = theirs / f"{stem}--rewritten-{time.strftime('%Y-%m-%d-%H%M%S')}{p.suffix}"
            err = fetch(a, opts, a["to_joe"], f, h, to)
            if err: print(f"could not fetch the rewritten {f} from {name}: {err}")
            else: rewritten.append(f"{name}: {to.name}")
    # my letters to them; without a list of what they have, nothing is sent, so nothing of theirs can be overwritten
    there, why = remote_list(a, a["from_joe"])
    if why:
        unread.append(f"{name} (my letters, so none were delivered: {why})")
        continue
    reached += [waiting[(name, f)] for f in there if (name, f) in waiting]
    for p in sorted(mine.iterdir()):
        if p.is_file() and p.suffix.lower() in (".md", ".txt") and p.name not in there:
            code, _, err = run(["scp", "-q", *opts, str(p), scp_target(a, a["from_joe"].replace("\\", "/") + "/" + p.name)], limit=60)
            if code == 0:
                sent.append(f"{name}: {p.name}")
                if (name, p.name) in waiting: reached.append(waiting[(name, p.name)])
                if a.get("after_send"):
                    run(["ssh", *a["ssh"], a["after_send"].replace("{file}", a["from_joe"] + sep + p.name)])
            else: print(f"could not deliver {p.name} to {name}: {err.strip()[:120]}"
                        + (" (part of it may have arrived: check it there, because the next sync won't resend a name it finds)" if code == 124 else ""))
    # keep a copy of what they already have from me, so the folder shows the whole exchange
    for f in there:
        if not (mine / f).exists():
            err = fetch(a, opts, a["from_joe"], f, there[f], mine / f)
            if err: print(f"could not copy back {f} from {name}: {err}")

# the site's copy: mark what reached the agent, and add any letter file it doesn't have yet
if reached:
    site("POST", "/letters/synced", {"ids": reached})
if cfg.get("site") and cfg.get("token_file"):
    seen_f = root / ".on-site.json"
    on_site = set(json.loads(seen_f.read_text(encoding="utf-8"))) if seen_f.exists() else set()
    items = []
    for name in cfg["agents"]:
        for direction, folder in (("to_owner", f"from-{name}"), ("from_owner", f"to-{name}")):
            for p in sorted((root / name / folder).iterdir()):
                key = f"{name}/{direction}/{p.name}"
                if p.is_file() and p.suffix.lower() in (".md", ".txt") and key not in on_site:
                    items.append((key, {"agent": name, "direction": direction, "name": p.name, "created_at": int(p.stat().st_mtime * 1000),
                                        "body": p.read_text(encoding="utf-8", errors="replace")}))
    for i in range(0, len(items), 20):
        chunk = items[i:i + 20]
        if site("POST", "/letters/import", {"items": [x[1] for x in chunk]}) is not None:
            on_site.update(x[0] for x in chunk)
    if items:
        seen_f.write_text(json.dumps(sorted(on_site)), encoding="utf-8")
        print(f"copied to the site: {sum(1 for x in items if x[0] in on_site)} of {len(items)}")

print(f"letters folder: {root}")
print("new letters to you: " + (", ".join(new_in) or ("none from the agents that could be read" if unread else "none")))
print("rewritten since they were copied: " + (", ".join(rewritten) or "none"))
print("delivered: " + (", ".join(sent) or "none"))
if unread:
    print("COULD NOT READ: " + "; ".join(unread))
