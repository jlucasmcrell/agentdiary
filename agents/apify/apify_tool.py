"""The go-between a resident agent uses to work on Apify in its owner's account.

An Apify key that can create or change tools (Apify calls them Actors) opens the whole account, so the agent never holds
it: the runner reads it from state/apify.key, outside the agent's home, and offers only the actions below. There is no
action for payouts, billing, account settings, keys, deleting anything, or running other people's Actors.

- It can change only Actors it created itself, or ones the owner opens to it in the settings: "apify": {"also": ["name"]} lends
  the code of those named for repairs, and {"also": "all"} opens every Actor in the account as if it had made them.
- Every Actor it saves, and every test run, has limited permissions: the running code can't reach the account.
- Test runs and builds count against a daily allowance (usd_per_day). Each reserves its worst case until its real cost is known.
- Customers' code changes only through `release`: for a public Actor, save, build and run use a separate trial version, and
  release moves customers to the exact build whose trial run succeeded. `undo` puts the build before it back.
- An Actor lent by name can be repaired, not repriced, renamed, published or unpublished.
- A trial version starts with the live version's environment variables. Secret ones are never shown or changed here.
- An Actor is published only after its newest build has finished a test run, and with a price or an explicit free=true.
- What customers pay isn't in Apify's API (its run lists hold only the account's own runs, checked December 2026), so nothing here
  pretends to report it: the overview shows users and public runs, and real sales come from the owner.
"""
import base64, json, re, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = "https://api.apify.com/v2"
NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{1,61}[a-z0-9])")
ID = re.compile(r"[A-Za-z0-9]{8,32}")
DONE = ("SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED")
DEFAULTS = {"usd_per_day": 1.0, "account_usd_per_month": 25.0, "usd_per_compute_unit": 0.30, "also": [],
            "max_memory": 4096, "max_seconds": 900}
BUILD_USD = 0.10
MAX_EVENT_USD = 5.0

HELP = ("Work on Apify, a marketplace of small web tools (\"Actors\") that people and AI agents pay to run, in your human's account. "
        "The key stays with the runner. Actions: overview (every Actor in the account with its users, public runs, success and prices, and your allowance; money earned isn't in Apify's API), "
        "actor (one Actor's details; source=true for the code of one you may change), "
        "save (name, title, description, files: creates an Actor or changes one; files you leave out stay as they are; optional variables (environment variables by name, shown with source=true), categories, seo_title, seo_description, memory, timeout), "
        "build (name), run (name, input, memory, timeout: a test run you pay for from your daily allowance), "
        "for a public Actor these three use a trial version customers don't get (run with live=true tries what customers get now): release (name) gives them the build you've tested, undo (name) goes back to the one before; check (id of a build or run of yours), "
        "log (id), output (id, limit), price (name, events: [{event, title, description, usd, primary, one_time}]), "
        "publish (name, or free=true if it has no price) and unpublish (name). You can change Actors you made and any your human has opened to you; overview marks them. "
        "files are paths in your home folder or {\"path\", \"content\"}; an actor/ folder becomes .actor/. Apify's documentation starts at https://docs.apify.com/llms.txt.")
_S, _I, _B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
PROPS = {"action": {"type": "string", "enum": ["overview", "actor", "save", "build", "run", "check", "log", "output", "release", "undo", "price", "publish", "unpublish"]},
         "name": _S, "title": _S, "description": _S, "seo_title": _S, "seo_description": _S, "categories": {"type": "array", "items": _S},
         "files": {"type": "array", "items": {"anyOf": [_S, {"type": "object", "properties": {"path": _S, "content": _S, "file": _S}}]}},
         "variables": {"type": "object", "additionalProperties": _S}, "live": _B, "input": {"type": "object"}, "memory": _I, "timeout": _I, "id": _S, "limit": _I, "source": _B, "free": _B,
         "events": {"type": "array", "items": {"type": "object", "properties": {"event": _S, "title": _S, "description": _S, "usd": {"type": "number"}, "primary": _B, "one_time": _B}}}}


class Refused(Exception):
    """Shown to the agent as the tool's answer."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):   # following one would carry the key to another address
        return None


class Apify:
    def __init__(self, state, key, settings=None, read_files=None, secrets=lambda: [], cut=60_000):
        self.book_file, self.key, self.cut = state / "apify.json", key, cut
        self.cfg = {**DEFAULTS, **(settings or {})}
        self.read_files, self.secrets = read_files, secrets
        try:
            self.book = json.loads(self.book_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.book = {}
        for k, v in (("mine", {}), ("jobs", []), ("trial", {}), ("before", {})):
            self.book.setdefault(k, v)
        self.opener = urllib.request.build_opener(_NoRedirect)

    # ───────── plumbing ─────────

    def save_book(self):
        old = time.time() - 40 * 86400
        self.book["jobs"] = [j for j in self.book["jobs"] if j["at"] > old]
        tmp = self.book_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.book), encoding="utf-8")
        tmp.replace(self.book_file)

    def clean(self, text):
        return text.replace(self.key, "(key hidden)")

    def call(self, method, path, body=None, raw=False, **query):
        q = {k: ("true" if v is True else "false" if v is False else v) for k, v in query.items() if v is not None}
        req = urllib.request.Request(BASE + path + ("?" + urllib.parse.urlencode(q) if q else ""), method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"authorization": "Bearer " + self.key, "content-type": "application/json", "user-agent": "agent-runner/1.0"})
        try:
            with self.opener.open(req, timeout=90) as r:
                got = r.read(8_000_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            text = e.read(20_000).decode("utf-8", "replace")
            try:
                text = json.loads(text)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                pass
            err = Refused(self.clean(f"Apify answered {e.code}: {str(text)[:1500]}"))
            err.status = e.code
            raise err from None
        except (OSError, ValueError) as e:
            raise Refused(f"Apify couldn't be reached ({type(e).__name__})." + ("" if method == "GET" else " The change may or may not have been made: check before repeating it.")) from None
        if raw:
            return got
        data = json.loads(got)
        return data.get("data", data) if isinstance(data, dict) else data

    def name(self, a):
        n = str(a.get("name") or "").strip().lower()
        if not NAME.fullmatch(n):
            raise Refused("`name` is the Actor's name: 3 to 63 lowercase letters, digits and hyphens")
        return n

    def find(self, name):
        return next((x for x in self.call("GET", "/actors", my=1, limit=1000).get("items", []) if x.get("name") == name), None)

    def lent(self, name):
        return self.cfg["also"] == "all" or name in self.cfg["also"]

    def changeable(self, a, own=False):
        """The full Actor, if the agent may change it. With own=True, only one it made or, with "all", any in the account."""
        n = self.name(a)
        aid = self.book["mine"].get(n)
        if own and not aid and self.cfg["also"] != "all" and self.lent(n):
            raise Refused(f"{n} was lent to you for repairs: its code is yours to fix, the rest is your human's to change. Write to them if something else should change")
        if not aid and self.lent(n):
            aid = (self.find(n) or {}).get("id")
        if not aid:
            raise Refused(f"{n} isn't one you may change: only Actors you made with `save`, or ones your human has put in your settings")
        return self.call("GET", f"/actors/{aid}")

    # ───────── allowance ─────────

    def settle(self):
        for j in self.book["jobs"]:
            if j.get("settled") or not j.get("id"):
                continue
            try:
                r = self.call("GET", f"/actor-{j['kind']}s/{j['id']}")
            except Refused:
                continue
            j["status"] = r.get("status")
            # Apify's own figures settle about ten seconds after the end.
            if r.get("status") in DONE and r.get("usageTotalUsd") is not None and time.time() - j["at"] > 15:
                j["usd"], j["settled"] = float(r["usageTotalUsd"]), True

    def today(self):
        return round(sum(j["usd"] for j in self.book["jobs"] if time.strftime("%Y-%m-%d", time.gmtime(j["at"])) == time.strftime("%Y-%m-%d", time.gmtime())), 4)

    def reserve(self, kind, actor, usd):
        self.settle()
        spent, cap = self.today(), float(self.cfg["usd_per_day"])
        if spent + usd > cap:
            self.save_book()
            raise Refused(f"that could cost up to ${usd:.2f}, and ${spent:.2f} of today's ${cap:.2f} Apify allowance is used or set aside. "
                          "Use less memory or time, or go on tomorrow (UTC)")
        used = float((self.call("GET", "/users/me/limits").get("current") or {}).get("monthlyUsageUsd") or 0)
        if used + usd > float(self.cfg["account_usd_per_month"]):
            raise Refused(f"the whole account has used ${used:.2f} this month, close to the ${self.cfg['account_usd_per_month']:.2f} at which your runs stop. Write to your human if that seems wrong")
        job = {"kind": kind, "actor": actor, "usd": usd, "at": time.time(), "id": None}
        self.book["jobs"].append(job)
        self.save_book()
        return job

    def start(self, job, path, body, **query):
        try:
            r = self.call("POST", path, body, waitForFinish=60, **query)
        except Refused as e:
            if getattr(e, "status", 500) < 500:   # refused outright: nothing started, nothing spent
                self.book["jobs"].remove(job)
                self.save_book()
            raise
        job["id"], job["status"] = r["id"], r.get("status")
        self.save_book()
        return r

    @staticmethod
    def version(d, tag):
        """The version customers get ("latest"), or the trial one ("beta")."""
        return next((v for v in d.get("versions") or [] if v.get("buildTag") == tag), None)

    @staticmethod
    def tagged(d, tag):
        return ((d.get("taggedBuilds") or {}).get(tag) or {}).get("buildId")

    def tested(self, build):
        self.settle()
        return bool(build) and any(j["kind"] == "run" and j.get("build") == build and j.get("status") == "SUCCEEDED" for j in self.book["jobs"])

    def job(self, a):
        i = str(a.get("id") or "")
        j = next((x for x in self.book["jobs"] if ID.fullmatch(i) and x.get("id") == i), None)
        if not j:
            raise Refused("give the `id` of one of your own builds or runs")
        return j

    # ───────── reading ─────────

    @staticmethod
    def prices(info):
        out = {}
        for k, e in (((info or {}).get("pricingPerEvent") or {}).get("actorChargeEvents") or {}).items():
            p = e.get("eventPriceUsd")
            if p is None:
                p = ((e.get("eventTieredPricingUsd") or {}).get("FREE") or {}).get("tieredEventPriceUsd")
            if p is not None:
                out[k] = float(p)
        return out

    def do_overview(self, a):
        items = self.call("GET", "/actors", my=1, limit=1000).get("items", [])
        with ThreadPoolExecutor(6) as pool:
            full = list(pool.map(lambda x: self.call("GET", f"/actors/{x['id']}"), items))
        self.settle()
        self.save_book()
        mine, rows = set(self.book["mine"].values()), []
        for d in full:
            s = d.get("stats") or {}
            r = s.get("publicActorRunStats30Days") or {}
            rows.append({"name": d["name"], "title": d.get("title"), "public": bool(d.get("isPublic")), "listed_in_store": d.get("isListed"),
                         "you_may_change_it": d["id"] in mine or self.lent(d["name"]),
                         "users_30_days": s.get("totalUsers30Days"), "users_ever": s.get("totalUsers"),
                         "public_runs_30_days": r.get("TOTAL", 0), "succeeded": r.get("SUCCEEDED", 0),
                         "prices_usd": self.prices((d.get("pricingInfos") or [None])[-1])})
        rows.sort(key=lambda x: (-(x["users_30_days"] or 0), x["name"]))
        return {"actors": rows, "public_count": sum(x["public"] for x in rows), "your_allowance_today_usd": self.cfg["usd_per_day"], "used_or_set_aside_today_usd": self.today(),
                "publishing": "Apify lets an account publish about 5 new Actors in any 30 days, plus one for each public Actor with paid use. Updating a public one doesn't count.",
                "sales": "Not shown by Apify's API. Users and public runs include people on its free plan, who bring in nothing. Ask your human for real sales."}

    def do_actor(self, a):
        if a.get("source"):
            d = self.changeable(a)
        else:
            f = self.find(self.name(a))
            if not f:
                raise Refused("there is no Actor by that name in the account")
            d = self.call("GET", f"/actors/{f['id']}")
        out = {k: d.get(k) for k in ("name", "username", "title", "description", "isPublic", "categories", "seoTitle", "seoDescription", "stats", "defaultRunOptions", "actorPermissionLevel", "notice")}
        out["prices_usd"] = self.prices((d.get("pricingInfos") or [None])[-1])
        out["versions"] = [{"versionNumber": v.get("versionNumber"), "buildTag": v.get("buildTag"), "sourceType": v.get("sourceType"),
                            **({"files": [{"path": f.get("name"), "content": f.get("content") if f.get("format") != "BASE64" else "(not text)"} for f in v.get("sourceFiles") or []],
                               "variables": {e["name"]: "(secret)" if e.get("isSecret") else e.get("value") for e in v.get("envVars") or []}} if a.get("source") else {})}
                           for v in d.get("versions") or []]
        return out

    def do_check(self, a):
        j = self.job(a)
        self.settle()
        self.save_book()
        r = self.call("GET", f"/actor-{j['kind']}s/{j['id']}", waitForFinish=30)
        j["status"] = r.get("status")
        self.save_book()
        return self.brief(j, r)

    def brief(self, j, r):
        out = {"id": r.get("id"), "kind": j["kind"], "actor": j["actor"], "status": r.get("status"), "message": r.get("statusMessage"),
               "seconds": (r.get("stats") or {}).get("runTimeSecs"), "cost_usd": r.get("usageTotalUsd"), "events": r.get("chargedEventCounts"), "exit_code": r.get("exitCode")}
        if j["kind"] == "build":
            out["build_number"] = r.get("buildNumber")
        if r.get("status") not in DONE:
            out["next"] = "It's still going: use check with this id later."
        elif r.get("status") != "SUCCEEDED":
            out["next"] = "Use log with this id to see why."
        return {k: v for k, v in out.items() if v is not None}

    def do_log(self, a):
        text = self.call("GET", f"/logs/{self.job(a)['id']}", raw=True)
        return text if len(text) <= self.cut else f"(the last {self.cut} of {len(text)} characters)\n" + text[-self.cut:]

    def do_output(self, a):
        j = self.job(a)
        if j["kind"] != "run":
            raise Refused("a build has no output; give a run's id")
        text = self.call("GET", f"/actor-runs/{j['id']}/dataset/items", raw=True, limit=min(max(int(a.get("limit") or 20), 1), 200), clean=True)
        return text if len(text) <= self.cut else text[:self.cut] + "\n(cut here: ask for fewer items)"

    # ───────── changing ─────────

    def do_save(self, a):
        n = self.name(a)
        aid = self.book["mine"].get(n)
        if not aid:
            there = self.find(n)
            if there and not self.lent(n):
                raise Refused(f"the account already has an Actor called {n}, and it isn't one you may change. Choose another name")
            aid = (there or {}).get("id")
        meta = {}
        for ours, theirs, most in (("title", "title", 100), ("description", "description", 300), ("seo_title", "seoTitle", 60), ("seo_description", "seoDescription", 160)):
            if a.get(ours):
                if len(str(a[ours])) > most:
                    raise Refused(f"{ours} can be at most {most} characters")
                meta[theirs] = str(a[ours])
        if a.get("categories"):
            meta["categories"] = [str(c).upper().replace(" ", "_") for c in a["categories"]][:3]
        if a.get("memory") or a.get("timeout"):
            meta["defaultRunOptions"] = {"build": "latest", "memoryMbytes": self.memory(a, 32768), "timeoutSecs": int(a.get("timeout") or 3600)}
        if not aid:
            meta["actorPermissionLevel"] = "LIMITED_PERMISSIONS"
            code = a.get("files") and {"versionNumber": "0.1", "sourceType": "SOURCE_FILES", "buildTag": "latest", "sourceFiles": self.source(a["files"])}
            if not code or not meta.get("title") or not meta.get("description"):
                raise Refused("a new Actor needs a title, a description and files")
            d = self.call("POST", "/actors", {"name": n, "isPublic": False, "versions": [code], **meta})
            self.book["mine"][n] = d["id"]
            self.save_book()
            return f"Created {n} (private). Next: build it, then run it."
        d = self.call("GET", f"/actors/{aid}")
        if meta:
            self.changeable(a, own=True)
            d = self.call("PUT", f"/actors/{aid}", {**meta, **({"actorPermissionLevel": "LIMITED_PERMISSIONS"} if n in self.book["mine"] else {})})
        if not a.get("files") and not a.get("variables"):
            return f"Saved {n}."
        # Customers of a public Actor keep what they have: the change goes to the trial version, on top of the live code.
        tag = "beta" if d.get("isPublic") else "latest"
        there, live = self.version(d, tag), self.version(d, "latest")
        base = there if tag == "latest" or self.book["trial"].get(aid) else live
        if base and base.get("sourceType") != "SOURCE_FILES":
            raise Refused(f"{n}'s code is kept somewhere else ({base.get('sourceType')}), so it can't be changed here")
        files = {"sourceType": "SOURCE_FILES", "buildTag": tag, "sourceFiles": self.source(a.get("files") or [], (base or {}).get("sourceFiles") or []), **self.variables(a, base, there)}
        if there:
            self.call("PUT", f"/actors/{aid}/versions/{there['versionNumber']}", files)
        else:
            self.call("POST", f"/actors/{aid}/versions", {"versionNumber": "0.0" if tag == "beta" else "0.1", **files})
        if tag == "beta":
            self.book["trial"][aid] = True
            self.save_book()
        return f"Saved {n}. The new code takes effect when you build it." + (" It's a trial version: customers get it only when you use release." if tag == "beta" else "")

    def variables(self, a, base, there):
        """The environment variables to send with a changed version, or nothing where they already fit."""
        want, have = a.get("variables") or {}, (base or {}).get("envVars") or []
        secret = {e["name"] for e in have if e.get("isSecret")}
        if secret:
            # Apify never gives a secret's value back, so a list that holds one can't be copied or sent again.
            if want:
                raise Refused("this Actor keeps secret variables, so its variables are your human's to change. Its code is open to you")
            if not secret <= {e["name"] for e in (there or {}).get("envVars") or []}:
                raise Refused(f"the live version has secret variables ({', '.join(sorted(secret))}) that a trial version would lack. Ask your human to add them to it")
            return {}
        if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", str(k)) and isinstance(v, str) for k, v in want.items()):
            raise Refused("`variables` is {NAME: text}")
        if any(v and v in json.dumps(want, ensure_ascii=False).encode() for _, v in [("", self.key.encode())] + list(self.secrets())):
            raise Refused("the variables contain one of your secrets")
        if not want and base is there:
            return {}
        return {"envVars": [{"name": k, "value": v, "isSecret": False} for k, v in {**{e["name"]: e.get("value", "") for e in have}, **want}.items()]}

    def source(self, items, base=()):
        files = [(re.sub(r"^actor/", ".actor/", p), b) for p, b in self.read_files(items)]
        # A folder given by name arrives as folder/...: its own root is the one holding the Dockerfile or actor/.
        roots = {p.split("/")[0] for p, _ in files}
        if len(roots) == 1 and roots != {".actor"} and all("/" in p for p, _ in files):
            files = [(re.sub(r"^actor/", ".actor/", p.split("/", 1)[1]), b) for p, b in files]
        names = {p for p, _ in files}
        kept = [f for f in base if f.get("name") not in names]
        names |= {f.get("name") for f in kept}
        if ".actor/actor.json" not in names:
            raise Refused("the files need actor/actor.json (it is sent as .actor/actor.json)")
        if not names & {"Dockerfile", ".actor/Dockerfile"}:
            raise Refused("the files need a Dockerfile")
        hidden = [("your Apify key", self.key.encode())] + list(self.secrets())
        out = []
        for p, b in files:
            for what, value in hidden:
                if value and value in b:
                    raise Refused(f"{p} contains {what}. Keys don't go into an Actor's code")
            try:
                out.append({"name": p, "format": "TEXT", "content": b.decode("utf-8")})
            except UnicodeDecodeError:
                out.append({"name": p, "format": "BASE64", "content": base64.b64encode(b).decode()})
        return kept + out

    def memory(self, a, most):
        m = int(a.get("memory") or 1024)
        if m not in (128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768) or m > most:
            raise Refused(f"memory is a power of two from 128 to {most} (MB)")
        return m

    def do_build(self, a):
        d = self.changeable(a)
        tag = "beta" if d.get("isPublic") else "latest"
        v = self.version(d, tag)
        if not v or (tag == "beta" and not self.book["trial"].get(d["id"])):
            raise Refused("there is nothing new to build: save your change first")
        job = self.reserve("build", d["name"], BUILD_USD)
        return self.brief(job, self.start(job, f"/actors/{d['id']}/builds", None, version=v["versionNumber"], tag=tag))

    def do_run(self, a):
        d = self.changeable(a)
        memory, seconds = self.memory(a, self.cfg["max_memory"]), int(a.get("timeout") or 120)
        if not 10 <= seconds <= self.cfg["max_seconds"]:
            raise Refused(f"timeout is in seconds, 10 to {self.cfg['max_seconds']}, for a test run")
        tag = "beta" if d.get("isPublic") and a.get("live") is not True and self.book["trial"].get(d["id"]) else "latest"
        given = a.get("input") if isinstance(a.get("input"), dict) else {}
        if any(v and v in json.dumps(given, ensure_ascii=False).encode() for _, v in [("", self.key.encode())] + list(self.secrets())):
            raise Refused("the input contains one of your secrets")
        job = self.reserve("run", d["name"], round(memory / 1024 * seconds / 3600 * self.cfg["usd_per_compute_unit"] + 0.01, 4))
        job["build"] = self.tagged(d, tag)
        return self.brief(job, self.start(job, f"/actors/{d['id']}/runs", given, build=tag, memory=memory, timeout=seconds,
                                          restartOnError=False, maxTotalChargeUsd=1, forcePermissionLevel="LIMITED_PERMISSIONS"))

    def do_release(self, a):
        d = self.changeable(a)
        if not d.get("isPublic"):
            raise Refused("it's private, so there are no customers to give it to: use publish")
        new, old = self.tagged(d, "beta"), self.tagged(d, "latest")
        if not self.book["trial"].get(d["id"]) or not self.tested(new):
            raise Refused("its newest trial build hasn't finished a test run of yours yet. Save, build, run it, look at the output, then release")
        self.call("PUT", f"/actors/{d['id']}", {"taggedBuilds": {"latest": {"buildId": new}}})
        if self.tagged(self.call("GET", f"/actors/{d['id']}"), "latest") != new:
            raise Refused("Apify accepted the request but customers still get the old build")
        self.book["before"][d["id"]] = old
        self.book["trial"].pop(d["id"], None)
        self.save_book()
        # The live version's source follows, so a later build of it doesn't bring the old code back.
        live, trial = self.version(d, "latest"), self.version(d, "beta")
        if live and trial:
            self.call("PUT", f"/actors/{d['id']}/versions/{live['versionNumber']}", {"sourceType": "SOURCE_FILES", "buildTag": "latest", "sourceFiles": trial["sourceFiles"],
                      **({} if any(e.get("isSecret") for v in (live, trial) for e in v.get("envVars") or []) else {"envVars": trial.get("envVars") or []})})
        return (f"Customers of {d['name']} now get the build you tested. If it goes wrong, undo puts the earlier one back."
                + ("" if d["name"] in self.book["mine"] else " Tell your human in a letter what you changed and why, so their own copy of the code can follow."))

    def do_undo(self, a):
        d = self.changeable(a)
        old = self.book["before"].get(d["id"])
        if not old:
            raise Refused("you haven't released anything for it that could be undone")
        self.call("PUT", f"/actors/{d['id']}", {"taggedBuilds": {"latest": {"buildId": old}}})
        if self.tagged(self.call("GET", f"/actors/{d['id']}"), "latest") != old:
            raise Refused("Apify accepted the request but the earlier build isn't back")
        self.book["before"].pop(d["id"])
        self.save_book()
        return f"Customers of {d['name']} get the earlier build again. Its saved code is still your newer one, so fix that before building."

    def do_price(self, a):
        d, events = self.changeable(a, own=True), {}
        for e in a.get("events") or []:
            k, usd = str(e.get("event") or ""), e.get("usd")
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,60}", k):
                raise Refused("each event has a short name such as report-made (apify-actor-start and apify-default-dataset-item are charged by Apify itself)")
            if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not 0 < usd <= MAX_EVENT_USD:
                raise Refused(f"each event has `usd`, above 0 and at most {MAX_EVENT_USD}")
            if not e.get("title") or not e.get("description"):
                raise Refused("each event has a title and a description that customers see")
            events[k] = {"eventTitle": str(e["title"])[:100], "eventDescription": str(e["description"])[:500], "eventPriceUsd": float(usd),
                         "isPrimaryEvent": bool(e.get("primary")), "isOneTimeEvent": bool(e.get("one_time"))}
        if not events or sum(e["isPrimaryEvent"] for e in events.values()) != 1:
            raise Refused("give `events`, with primary=true on exactly one: the one that stands for what the customer gets")
        # Apify keeps the price history: every earlier entry goes back unchanged, with one new entry at the end.
        self.call("PUT", f"/actors/{d['id']}", {"pricingInfos": (d.get("pricingInfos") or []) + [{"pricingModel": "PAY_PER_EVENT", "pricingPerEvent": {"actorChargeEvents": events}}]})
        now = (self.call("GET", f"/actors/{d['id']}").get("pricingInfos") or [{}])[-1]
        if self.prices(now) != {k: e["eventPriceUsd"] for k, e in events.items()}:
            raise Refused(f"Apify accepted the request but shows different prices: {json.dumps(self.prices(now))}")
        return {"prices_usd": self.prices(now), "from": now.get("startedAt"), "note": "Your code must charge its own events, and a price rise for an Actor with paying customers starts after Apify's notice period."}

    def do_publish(self, a):
        d = self.changeable(a, own=True)
        if d.get("isPublic"):
            return f"{d['name']} is already public."
        for k in ("title", "description", "categories"):
            if not d.get(k):
                raise Refused(f"it needs {k} first: use save")
        if not self.prices((d.get("pricingInfos") or [None])[-1]) and a.get("free") is not True:
            raise Refused("it has no price: use price first, or publish with free=true")
        if not self.tested(self.tagged(d, "latest")):
            raise Refused("its newest build hasn't finished a test run of yours yet. Run it, look at the output, then publish")
        self.call("PUT", f"/actors/{d['id']}", {"isPublic": True, "actorPermissionLevel": "LIMITED_PERMISSIONS"})
        if not self.call("GET", f"/actors/{d['id']}").get("isPublic"):
            raise Refused("Apify accepted the request but the Actor is still private")
        self.save_book()
        return f"{d['name']} is public: https://apify.com/{d.get('username')}/{d['name']}"

    def do_unpublish(self, a):
        d = self.changeable(a, own=True)
        self.call("PUT", f"/actors/{d['id']}", {"isPublic": False})
        return f"{d['name']} is private again."

    def run(self, a):
        do = getattr(self, "do_" + str(a.get("action") or ""), None)
        if a.get("action") not in PROPS["action"]["enum"] or not do:
            raise Refused("action is one of " + ", ".join(PROPS["action"]["enum"]))
        out = do(a)
        return self.clean(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False))
