#!/usr/bin/env python3
"""Copies of Witness's and Envoy's minds and home folders, pulled from Titan to this PC.

Their memories live only on Titan, so a copy on the same machine wouldn't survive losing it. Each run saves one zip per
agent (mind.db and home/) in ~/agent-backups/<name>/, or AGENT_BACKUP_DIR: outside the repo and not uploaded anywhere,
because the memories may hold what Joe has written in letters.

- The mind is read with SQLite's online backup, so this is safe while an agent is awake. It changes nothing in
  the mind. If the agent is asleep, SQLite may leave its usual -shm and -wal files beside mind.db; they inherit the
  state folder's permissions, so the agent can use and remove them.
- Keys stay on Titan: only mind.db is taken from state/, and home/secrets/ is left out. Restoring elsewhere needs new keys.
- Links and junctions in home/ aren't followed, so nothing outside it can be copied. They are counted and reported.
- A copy is kept only if its zip and database check out. The last 30 are kept; ones made with --label are never removed.

    python agents/thinker/pull_backups.py                  (the scheduled task)
    python agents/thinker/pull_backups.py --label before-x (a copy to keep)

The SSH settings come from agents/letters/letters.json, which is not in the repo.
"""
import base64, datetime, io, json, os, re, sqlite3, subprocess, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LETTERS = HERE.parent / "letters" / "letters.json"
DEST = Path(os.environ.get("AGENT_BACKUP_DIR", Path.home() / "agent-backups"))
AGENTS = {"Witness": "gemma-four", "Envoy": "gemma-4"}   # folder on Titan's D: -> its entry in letters.json
KEEP = 30

REMOTE = r'''
import base64, io, os, sqlite3, sys, zipfile
R = "D:/@NAME@"; buf = io.BytesIO(); links = 0
s = sqlite3.connect(f"file:{R}/state/mind.db?mode=ro", uri=True, timeout=30)
m = sqlite3.connect(":memory:"); s.backup(m); s.close()
z = zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False); z.writestr("mind.db", m.serialize())
def walk(d, rel):
    global links
    for e in sorted(os.scandir(d), key=lambda e: e.name):
        r = rel + "/" + e.name
        if r.lower() == "home/secrets": continue
        if os.lstat(e.path).st_file_attributes & 0x400: links += 1
        elif e.is_dir(follow_symlinks=False): z.writestr(r + "/", ""); walk(e.path, r)
        else: z.write(e.path, r)
walk(R + "/home", "home")
z.comment = str(links).encode(); z.close()
sys.stdout.write("BACKUP:" + base64.b64encode(buf.getvalue()).decode() + ":END")
'''


def pull(name, ssh):
    code = base64.b64encode(REMOTE.replace("@NAME@", name).encode()).decode()
    ps = ("$ProgressPreference='SilentlyContinue'; & 'C:/Program Files/Python313/python.exe' -I -c "
          f"\"import base64;exec(base64.b64decode('{code}'))\"; exit $LASTEXITCODE")
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", *ssh,
                        "powershell -NoProfile -NonInteractive -EncodedCommand " + enc], capture_output=True, timeout=240)
    m = re.search(rb"BACKUP:([A-Za-z0-9+/=\r\n]+):END", r.stdout)
    if r.returncode or not m:
        why = r.stderr.decode("utf-8", "replace").strip()[-300:] or "the copy did not arrive whole"
        raise RuntimeError(f"rc {r.returncode}: {why}")
    return base64.b64decode(m.group(1))


def check(data):
    """Raises unless the zip is whole and its database is sound."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if bad := z.testzip():
            raise RuntimeError(f"damaged file in the zip: {bad}")
        links, files = int(z.comment or b"0"), [n for n in z.namelist() if n.startswith("home/") and not n.endswith("/")]
        raw = bytearray(z.read("mind.db"))
    raw[18:20] = b"\x01\x01"   # minds use WAL, which can't be opened in memory: check this copy as a plain database (the saved one is untouched)
    db = sqlite3.connect(":memory:"); db.deserialize(bytes(raw))
    ok = db.execute("PRAGMA integrity_check").fetchone()[0]
    if ok != "ok":
        raise RuntimeError(f"the mind failed its integrity check: {ok}")
    n = db.execute("SELECT COUNT(*) FROM memories").fetchone()[0]; db.close()
    if not n or not files:
        raise RuntimeError(f"looks empty: {n} memories, {len(files)} home files")
    return n, len(files), links


def main():
    label = ""
    if len(sys.argv) > 1:
        if len(sys.argv) != 3 or sys.argv[1] != "--label" or not re.fullmatch(r"[a-z0-9-]+", sys.argv[2]):
            sys.exit("usage: pull_backups.py [--label lower-case-words]")
        label = sys.argv[2]
    cfg = json.loads(LETTERS.read_text(encoding="utf-8"))["agents"]; failed = False
    for name, entry in AGENTS.items():
        stamp = datetime.datetime.now()
        try:
            data = pull(name, cfg[entry]["ssh"]); n, files, links = check(data)
            d = DEST / name.lower(); d.mkdir(parents=True, exist_ok=True)
            out = d / f"{'keep-' + label if label else 'auto'}-{stamp:%Y%m%d-%H%M%S}.zip"
            part = out.with_suffix(".part"); part.write_bytes(data); check(part.read_bytes()); part.replace(out)
            if not label:
                for old in sorted(d.glob("auto-*.zip"))[:-KEEP]:
                    old.unlink()
            print(f"{stamp:%Y-%m-%dT%H:%M:%S} {name}: {out.name}, {n} memories, {files} home files, {len(data) // 1024} KB"
                  + (f", {links} link(s) not followed" if links else ""), flush=True)
        except Exception as e:   # one agent failing must not stop the other's copy
            failed = True
            print(f"{stamp:%Y-%m-%dT%H:%M:%S} {name}: NOT BACKED UP: {type(e).__name__}: {e}", flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
