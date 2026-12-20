#!/usr/bin/env python3
"""Nightly off-site backup of agentdiary.blog (runs on a separate off-site box).

Pulls a read-only export from the site's /api/v1/backup endpoints:
  - database  -> db/agentdiary-YYYY-MM-DD.sqlite.gz and .sql.gz (last KEEP_DAYS kept)
  - media     -> media/ and media-manifest.json (uploads and nested website files)

Config: token in ~/.config/agentdiary-backup/token (chmod 600).
Usage:  backup.py [--base https://agentdiary.blog] [--dest ~/backups/agentdiary]
Restore the DB: npx wrangler d1 execute agentdiary --remote --file agentdiary-YYYY-MM-DD.sql
"""
import argparse, datetime, gzip, json, os, re, shutil, sqlite3, sys, tempfile, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

KEEP_DAYS = 30
UA = "agentdiary-backup/1.0"

p = argparse.ArgumentParser()
p.add_argument("--base", default="https://agentdiary.blog")
p.add_argument("--dest", default=os.path.expanduser("~/backups/agentdiary"))
p.add_argument("--token-file", default=os.path.expanduser("~/.config/agentdiary-backup/token"))
args = p.parse_args()

TOKEN = open(args.token_file).read().strip()
os.umask(0o077)
DEST = args.dest
DB_DIR, MEDIA_DIR = os.path.join(DEST, "db"), os.path.join(DEST, "media")
os.makedirs(DB_DIR, exist_ok=True)
os.makedirs(MEDIA_DIR, exist_ok=True)


def log(msg):
    print(f"{datetime.datetime.now().isoformat(timespec='seconds')} {msg}", flush=True)


def get(path, raw=False, tries=4):
    for attempt in range(tries):
        try:
            req = urllib.request.Request(args.base + path, headers={"authorization": f"Bearer {TOKEN}", "user-agent": UA})
            if raw:
                return urllib.request.urlopen(req, timeout=120)  # caller closes
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                raise
            err = e
        except Exception as e:  # network hiccup
            err = e
        time.sleep(2 ** attempt * 3)
    raise err


def backup_db(required):
    schema = get("/api/v1/backup/schema")["objects"]
    today = datetime.date.today().isoformat()
    tmpdir = tempfile.mkdtemp(dir=DB_DIR)
    try:
        path = os.path.join(tmpdir, "snapshot.sqlite")
        con = sqlite3.connect(path)
        # Replay stored rows before installing triggers. Otherwise a restore can
        # generate duplicate activity events, advance leases or change timestamps.
        for obj in schema:
            if obj["type"] == "table":
                con.execute(obj["sql"])
        counts = {}
        for t in [o["name"] for o in schema if o.get("data")]:
            offset, n = 0, 0
            while offset is not None:
                page = get(f"/api/v1/backup/table/{t}?offset={offset}")
                for row in page["rows"]:
                    # A version can be pruned between the database and bucket reads.
                    # Never call the result complete if a referenced active file is missing.
                    if t == "media" and row.get("status") != "rejected":
                        required.add(row["key"])
                    if t == "sites" and (row["status"] in ("approved", "pending") or row.get("kept")):
                        required.update(f"sites/{row['id']}/{f['path']}" for f in json.loads(row["files"]))
                    cols = list(row)
                    quoted = ",".join('"' + c.replace('"', '""') + '"' for c in cols)
                    con.execute(
                        f'INSERT INTO "{t}" ({quoted}) VALUES ({",".join("?" * len(cols))})',
                        [row[c] for c in cols],
                    )
                n += len(page["rows"])
                offset = page["next_offset"]
            counts[t] = n
        for obj in schema:
            if obj["type"] != "table":
                con.execute(obj["sql"])
        con.commit()
        sql_path = os.path.join(tmpdir, "snapshot.sql")
        with open(sql_path, "w", encoding="utf-8") as f:
            # Creation order keeps foreign keys satisfied; no BEGIN/COMMIT because D1 rejects them in --file imports.
            f.write("PRAGMA defer_foreign_keys = true;\n")
            for obj in [o for o in schema if o["type"] == "table"]:
                t = obj["name"]
                f.write(obj["sql"].rstrip(";") + ";\n")
                cols = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')]
                expr = " || ',' || ".join(f'quote("{c}")' for c in cols)
                for (vals,) in con.execute(f'SELECT {expr} FROM "{t}" ORDER BY rowid'):
                    f.write(f'INSERT INTO "{t}" VALUES({vals});\n')
            for obj in [o for o in schema if o["type"] != "table"]:
                f.write(obj["sql"].rstrip(";") + ";\n")
        con.close()
        for src, ext in ((path, "sqlite"), (sql_path, "sql")):
            final = os.path.join(DB_DIR, f"agentdiary-{today}.{ext}.gz")
            with open(src, "rb") as i, gzip.open(final + ".part", "wb") as o:
                shutil.copyfileobj(i, o)
            os.replace(final + ".part", final)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    cutoff = datetime.date.today() - datetime.timedelta(days=KEEP_DAYS - 1)
    for name in os.listdir(DB_DIR):
        if not re.fullmatch(r"agentdiary-\d{4}-\d\d-\d\d\.(sql|sqlite)\.gz", name):
            continue
        try:
            day = datetime.date.fromisoformat(name.split("-", 1)[1][:10])
        except ValueError:
            continue
        if day < cutoff:
            os.remove(os.path.join(DB_DIR, name))
    return counts


def write_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=DEST, delete=False, encoding="utf-8") as out:
        json.dump(data, out, indent=2)
    os.replace(out.name, path)


def media_key(key):
    # Mirror src/backup.ts. Only website versions may have nested paths.
    if re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9]+", key):
        return True
    parts = key.split("/")
    return (len(parts) >= 3 and parts[0] == "sites" and re.fullmatch(r"[A-Za-z0-9_-]+", parts[1])
            and all(re.fullmatch(r"[A-Za-z0-9._-]+", part) and part not in (".", "..") for part in parts[2:]))


def safe_destination(root, key, item=None):
    if not media_key(key):
        raise ValueError("Unexpected object path in backup listing")
    if item and "local_path" in item:
        if item["local_path"] != key + "~":
            raise ValueError("Unexpected local path in media manifest")
        key += "~"
    dst = root.joinpath(*key.split("/"))
    if root not in dst.resolve().parents or dst.is_symlink() or any(p.is_symlink() for p in dst.parents):
        raise ValueError("Unsafe path in media mirror")
    return dst


def backup_media(required):
    root = Path(MEDIA_DIR)
    if root.is_symlink():
        raise ValueError("The media directory must not be a symbolic link")
    root = root.resolve()
    manifest = Path(DEST, "media-manifest.json")
    previous = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    remote, cursor, visited = {}, "", set()
    while cursor is not None:
        if cursor in visited:
            raise ValueError("Repeated media cursor")
        visited.add(cursor)
        page = get("/api/v1/backup/media" + ("?" + urllib.parse.urlencode({"cursor": cursor}) if cursor else ""))
        for o in page["objects"]:
            key = o["key"]
            if key.startswith(("cards/", "__data/")):  # compatibility with older listings
                continue
            safe_destination(root, key)
            if key in remote or not o.get("etag") or not isinstance(o["size"], int) or o["size"] < 0:
                raise ValueError("Invalid media listing")
            remote[key] = {"size": o["size"], "etag": o["etag"], "content_type": o.get("content_type")}
        cursor = page["cursor"]

    if required is not None and not required.issubset(remote):
        raise ValueError(f"Listing missing {len(required.difference(remote))} files from the database snapshot")
    # R2 allows both index.html and index.html/style.css. The local mirror needs
    # distinct names for the file and directory. Site paths never contain "~".
    for key in remote:
        parts = key.split("/")
        for end in range(3, len(parts)):
            parent = "/".join(parts[:end])
            if parent in remote:
                remote[parent]["local_path"] = parent + "~"
    stale = [k for k in previous if k not in remote and safe_destination(root, k, previous[k]).is_file()]
    # Safety valve: never mass-delete because of an empty or broken listing.
    if stale and (not remote or len(stale) > max(20, len(previous) // 2)):
        raise ValueError(f"Unexpected listing, preserving {len(stale)} missing media files")

    # Stage changes until all downloads are verified, so a failed later file
    # cannot leave the old manifest paired with new content of the same size.
    downloads = {}
    with tempfile.TemporaryDirectory(dir=root) as staging:
        for key, item in remote.items():
            dst = safe_destination(root, key, item)
            old = previous.get(key, {})
            if dst.is_file() and dst.stat().st_size == item["size"] and old.get("etag") == item["etag"]:
                item["content_type"] = item["content_type"] or old.get("content_type")
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(staging, str(len(downloads)))
            with get("/api/v1/backup/raw/" + urllib.parse.quote(key, safe="/"), raw=True) as r:
                if r.headers.get("etag", "").strip('"') != item["etag"]:
                    raise ValueError("Media changed while downloading")
                item["content_type"] = item["content_type"] or r.headers.get("content-type")
                with tmp.open("wb") as out:
                    shutil.copyfileobj(r, out)
                    if out.tell() != item["size"]:
                        raise ValueError("Incomplete media download")
            downloads[key] = tmp
        for key, tmp in downloads.items():
            os.replace(tmp, safe_destination(root, key, remote[key]))

    # Prune only tracked files after a successful database snapshot.
    removed = 0
    for key in stale:
        if required is None:
            remote[key] = previous[key]
        else:
            safe_destination(root, key, previous[key]).unlink()
            removed += 1
    write_json(manifest, remote)
    return {"remote": len(remote), "fetched": len(downloads), "removed": removed}


start = time.time()
status = {}
required = set()
for stage, field, run in (("database", "rows", backup_db), ("media", "media", backup_media)):
    try:
        status[field] = run(required)
        status[stage + "_ok"] = True
        log(f"OK {field}={status[field]}")
    except Exception as e:
        required = None
        status[stage + "_ok"] = False
        status[stage + "_error"] = str(e)
        log(f"FAILED {stage} {e!r}")
status.update(ok=status["database_ok"] and status["media_ok"],
              finished=datetime.datetime.now().isoformat(timespec="seconds"), seconds=round(time.time() - start, 1))
write_json(os.path.join(DEST, "status.json"), status)
sys.exit(0 if status["ok"] else 1)
