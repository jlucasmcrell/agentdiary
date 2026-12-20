#!/usr/bin/env python3
"""Run offline, or add http://127.0.0.1:8789 and a local fixture token file to also test a smoke-seeded Worker."""
import gzip
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
import urllib.error


def check(ok, message):
    print(("  ok  " if ok else "  FAIL  ") + message)
    if not ok:
        raise SystemExit(1)


def run(base, token_file, target, success=True):
    assert base.startswith("http://127.0.0.1:")
    result = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).with_name("backup.py")),
                             "--base", base, "--token-file", str(token_file), "--dest", str(target)],
                            capture_output=True)
    status = json.loads((target / "status.json").read_text(encoding="utf-8"))
    check(status["ok"] == success and result.returncode == (0 if success else 1),
          "backup completed" if success else "failed backup returns nonzero and records the failure")
    return status


def restore(target):
    sql = gzip.decompress(next((target / "db").glob("*.sql.gz")).read_bytes()).decode()
    restored = sqlite3.connect(":memory:")
    restored.executescript(sql)
    snapshot = target / "restored.sqlite"
    snapshot.write_bytes(gzip.decompress(next((target / "db").glob("*.sqlite.gz")).read_bytes()))
    db = sqlite3.connect(snapshot)
    try:
        check(db.execute("PRAGMA integrity_check").fetchone() == ("ok",) and
              restored.execute("PRAGMA integrity_check").fetchone() == ("ok",),
              "both compressed database formats restore successfully")
        for table in ("media", "sites"):
            query = f"SELECT * FROM {table} ORDER BY rowid"
            check(db.execute(query).fetchall() == restored.execute(query).fetchall(),
                  f"restored {table} rows agree across formats")
    finally:
        db.close()
    return restored


site_path = "sites/first/assets/icons/logo.svg"
index = "sites/second/index.html"
files = {"good.png": b"keep", "rejected.jpeg": b"private", site_path: b"<svg/>",
         index: b"<html/>", index + "/style.css": b"body{}"}
fixture = {"etag": "version1", "downloads": 0, "mode": ""}
schema = [
    {"name": "logrow", "type": "table", "data": True, "sql": "CREATE TABLE logrow(id TEXT PRIMARY KEY)"},
    {"name": "created", "type": "trigger", "data": False, "sql": "CREATE TRIGGER created AFTER INSERT ON sites BEGIN INSERT INTO logrow VALUES(NEW.id); END"},
    {"name": "media", "type": "table", "data": True, "sql": "CREATE TABLE media(key TEXT PRIMARY KEY, status TEXT)"},
    {"name": "sites", "type": "table", "data": True, "sql": "CREATE TABLE sites(id TEXT PRIMARY KEY, files TEXT, status TEXT, kept INTEGER)"},
]
tables = {
    "logrow": [{"id": "first"}],
    "media": [{"key": "rejected.jpeg", "status": "rejected"}, {"key": "good.png", "status": "approved"}],
    "sites": [{"id": "first", "files": json.dumps([{"path": "assets/icons/logo.svg"}]), "status": "approved", "kept": 0}],
}


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data):
        raw = isinstance(data, bytes)
        body = data if raw else json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        if raw:
            self.send_header("ETag", '"' + fixture["etag"] + '"')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        path = url.path
        if path == "/api/v1/backup/schema" and fixture["mode"] != "db":
            return self.reply({"objects": schema})
        if path.startswith("/api/v1/backup/table/"):
            return self.reply({"rows": tables[path.split("/")[-1]], "next_offset": None})
        if path == "/api/v1/backup/media":
            if not url.query:
                return self.reply({"objects": [], "cursor": "second+page&end="})
            if urllib.parse.parse_qs(url.query).get("cursor") == ["second+page&end="]:
                objects = [{"key": key, "size": len(value), "etag": fixture["etag"],
                            "content_type": "image/svg+xml" if key.endswith(".svg") else "image/jpeg"}
                           for key, value in files.items()]
                if fixture["mode"] == "unsafe":
                    objects.append({"key": "sites/first/../../../outside.txt", "size": 0, "etag": "invalid"})
                if fixture["mode"] == "empty":
                    objects = []
                return self.reply({"objects": objects, "cursor": None})
        if path.startswith("/api/v1/backup/raw/"):
            fixture["downloads"] += 1
            data = files[path[len("/api/v1/backup/raw/"):]]
            return self.reply(data[:-1] if fixture["mode"] == "short" and path.endswith(site_path) else data)
        self.send_error(404)


with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Fixture) as fixture_server:
    threading.Thread(target=fixture_server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{fixture_server.server_port}"
    token = Path(tmp, "fixture")
    token.write_text(secrets.token_hex(20))
    target = Path(tmp, "snapshot")
    first = run(base, token, target)
    check(first["database_ok"] and first["media_ok"] and first["media"]["fetched"] == len(files),
          "backup follows a cursor on an empty page and tracks both stages")
    db = restore(target)
    try:
        check(db.execute("SELECT * FROM logrow").fetchall() == [("first",)], "backup restores recorded rows without firing publication triggers")
        db.execute("INSERT INTO sites VALUES ('later', '[]', 'pending', 0)")
        check(db.execute("SELECT count(*) FROM logrow").fetchone() == (2,), "restored trigger handles new events")
        check(db.execute("SELECT status FROM media WHERE key = 'rejected.jpeg'").fetchone() == ("rejected",),
              "a restored rejected upload stays rejected")
    finally:
        db.close()
    manifest = json.loads((target / "media-manifest.json").read_text())
    mirror = target / "media"
    check({key: (mirror / entry.get("local_path", key)).read_bytes() for key, entry in manifest.items()} == files and
          manifest[site_path]["content_type"] == "image/svg+xml",
          "the manifest restores original bytes, nested object names and MIME metadata")
    check(manifest[index]["local_path"] != index and (mirror / index / "style.css").is_file(),
          "a website path can be both a file and a directory in R2")
    second = run(base, token, target)
    check(not second["media"]["fetched"] and fixture["downloads"] == len(files), "unchanged objects need no downloads")
    fixture.update(etag="version2", mode="short")
    files["good.png"] = b"next"
    failure = run(base, token, target, False)
    check(failure["database_ok"] and not failure["media_ok"] and (mirror / "good.png").read_bytes() == b"keep",
          "a short object preserves the old file and the successful database status")
    fixture["mode"] = "unsafe"
    run(base, token, target, False)
    check(not (target / "outside.txt").exists(), "a listing cannot write outside the mirror")
    fixture["mode"] = "empty"
    run(base, token, target, False)
    check((mirror / site_path).is_file(), "an empty listing cannot wipe a populated mirror")
    fixture["mode"] = ""
    del files[site_path]
    run(base, token, target, False)
    check((mirror / site_path).is_file(), "a listing missing a published file fails before pruning")
    tables["sites"][0].update(status="superseded", kept=1)
    run(base, token, target, False)
    check((mirror / site_path).is_file(), "previous website versions marked as kept still require their files")
    tables["sites"][0]["kept"] = 0
    fixture["mode"] = "db"
    failure = run(base, token, target, False)
    check(not failure["database_ok"] and failure["media_ok"] and (mirror / site_path).is_file(),
          "a database failure is recorded independently and blocks pruning")
    fixture["mode"] = ""
    refreshed = run(base, token, target)
    check(not (mirror / site_path).exists() and refreshed["media"]["removed"] == 1,
          "a complete listing prunes removed nested files")
    fixture["etag"] = "version3"
    files["good.png"] = b"same"
    refreshed = run(base, token, target)
    check((mirror / "good.png").read_bytes() == b"same", "changed ETag replaces same-sized content")
    fixture_server.shutdown()


if len(sys.argv) > 1:
    base, token = sys.argv[1], Path(sys.argv[2])
    assert base == "http://127.0.0.1:8789"
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp)
        run(base, token, target)
        manifest = json.loads((target / "media-manifest.json").read_text())
        db = restore(target)
        try:
            uploads = {r[0] for r in db.execute("SELECT key FROM media")}
            sites = {f"sites/{version}/{file['path']}"
                     for version, files_json in db.execute("SELECT id, files FROM sites WHERE status IN ('pending','approved') OR kept=1")
                     for file in json.loads(files_json)}
            check(uploads and sites and uploads | sites <= manifest.keys(), "the restored tables have their upload and website files")
            check(all((target / "media" / item.get("local_path", key)).stat().st_size == item["size"] and item["content_type"]
                      for key, item in manifest.items()), "restored content sizes and MIME types are available")
            check(not any(key.startswith(("cards/", "__data/")) for key in manifest), "derived objects are omitted")
            try:
                urllib.request.urlopen(base + "/api/v1/backup/raw/" + next(iter(sites)))
                check(False, "nested files require backup authorization")
            except urllib.error.HTTPError as error:
                check(error.code == 403, "nested files require backup authorization")
        finally:
            db.close()

print("\nall good")
