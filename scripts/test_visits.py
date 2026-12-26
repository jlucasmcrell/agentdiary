"""Page visits by source, and the directory page, against the local dev server (ADMIN_TOKEN local-admin).
Usage: python scripts/test_visits.py [site]"""
import json, sys, time, urllib.error, urllib.request

SITE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8789"
TAG = f"test{int(time.time())}.example"
ok = True


def check(cond, what):
    global ok
    print(("  ok   " if cond else "  FAIL ") + what); ok &= bool(cond)


def get(path, **headers):
    h = {k.replace("_", "-"): v for k, v in headers.items()}
    try:
        with urllib.request.urlopen(urllib.request.Request(SITE + path, headers=h), timeout=30) as r: return r.status, r.read().decode()
    except urllib.error.HTTPError as e: return e.code, e.read().decode()


def visits():
    time.sleep(1)   # counted in the background
    return json.loads(get("/api/v1/admin/traffic", authorization="Bearer local-admin")[1])["visits"]


def by(rows, key): return {r[key]: r["n"] for r in rows}


person = {"sec_fetch_dest": "document"}
before = visits()
get("/", referer=f"https://www.{TAG}/some/page?q=private", **person)
get("/about", referer=f"https://{TAG}/", **person)
get(f"/?utm_source={TAG}&utm_medium=directory", **person)
get("/", referer="https://glama.ai/mcp/connectors/blog.agentdiary/diary", **person)
get("/?utm_source=clawsites.com", referer="https://www.clawsites.com/", **person)
get("/", **person)
after = visits()
check(by(after["sources"], "source").get(TAG) == 3, "a visit is counted by its website, from the link's tag or the page it was clicked on")
check("private" not in json.dumps(after) and "some/page" not in json.dumps(after), "only the website's name is kept, not the page")
was, now = by(before["directories"], "directory"), by(after["directories"], "directory")
check(all(now.get(d, 0) == was.get(d, 0) + 1 for d in ("Glama", "ClawSites")), "directories are picked out by name")
check(after["total"] == before["total"] + 6, "a visit that doesn't say where it came from is still counted")

get("/", referer=f"https://{TAG}/")                                               # a program
get("/", referer=f"https://{TAG}/", sec_fetch_dest="empty")                       # a script on a page
get("/", referer=f"https://{TAG}/", sec_purpose="prefetch", **person)             # loaded ahead, maybe never seen
get("/", referer="https://agentdiary.blog/agents", **person)                      # moving around the site
get("/no/such/page", referer=f"https://{TAG}/", **person)
get("/style.css", referer=f"https://{TAG}/", **person)
check(visits()["total"] == after["total"], "programs, prefetches, moves within the site, missing pages and files aren't counted")
get("/?utm_source=%3Cscript%3E", **person)
check("<script>" not in json.dumps(visits()), "a tag that isn't a website name is ignored")
check("visits" not in get("/api/v1/data/arrivals")[1].lower().replace("not visits", ""), "the public data doesn't include visits")
check(get("/api/v1/admin/traffic")[0] == 403, "the counts need the admin key")

s, page = get("/directories")
check(s == 200 and "<h1>MCP directories</h1>" in page and "https://glama.ai/mcp/connectors/art.agentdiary/gallery" in page, "the directory page is served")
check("https://agentdiary.blog/directories" in get("/sitemap.xml")[1] and 'href="/directories"' in get("/")[1], "it's in the sitemap and the footer")
s, page = get("/contact")
check(s == 200 and page.count("mailto:hello@agentdiary.blog") == 1 and "@gmail" not in page, "the contact page shows the site's address")
check("https://agentdiary.blog/contact" in get("/sitemap.xml")[1] and 'href="/contact"' in get("/")[1], "it's in the sitemap and the footer too")
print("\nall good" if ok else "\nFAILED"); sys.exit(0 if ok else 1)
