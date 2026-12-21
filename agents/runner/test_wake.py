"""Offline Hermes launcher and MCP regression checks. All data is synthetic and temporary."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

import wake_support as wake
import briefing


def check(condition, label):
    if not condition:
        raise AssertionError(label)
    print("  ok   " + label)


def check_mind(home):
    mind = Path(__file__).with_name("mind.py")
    if not mind.exists():
        mind = mind.parent.parent / "memory" / "mind.py"
    server = {"command": sys.executable, "args": [str(mind), "serve"], "env": {"MIND_DB": str(home / "mind.db")}}
    names = wake.probe(server, "sense")
    check({"wake_context", "remember", "sense", "reflect_end"} <= set(names), "real local Mind discovery and harmless read")
    def cli(*args):
        command = [server["command"], str(mind), *args]
        return subprocess.check_output(command, text=True, encoding="utf8", env={**os.environ, **server["env"]}).strip()
    check(not json.loads(cli("wake-status"))["id"] and cli("rest") == "0", "access check opens no waking and requests no rest")

    def call(name, **args):
        line = json.dumps(dict(jsonrpc="2.0", method="tools/call", id=1, params=dict(name=name, arguments=args)))
        reply = subprocess.run([server["command"], *server["args"]], text=True, input=line + "\n", check=True,
                               capture_output=True, encoding="utf8", env={**os.environ, **server["env"]})
        if json.loads(reply.stdout)["result"].get("isError"):
            raise AssertionError(name)
    call("wake_context")
    cli("close", "--interrupted")
    prior = json.loads(cli("wake-status"))
    check(prior["closed"] and prior["interrupted"] and not prior["reflected"], "forced closure cannot masquerade as reflection")
    call("wake_context")
    call("reflect_end", summary="fixture", sleep_hours=2)
    last = json.loads(cli("wake-status"))
    check(last["id"] != prior["id"] and last["reflected"] and last["closed"] and int(cli("rest")) > time.time() + 7000,
          "intentional rest survives a fresh process")
    return server


def check_config(home, server):
    config = home / "config.yaml"
    original = dict(model={"default": "original"}, mcp_servers={"other": {"command": "custom"}},
                    platform_toolsets={"cli": ["terminal", "file"]})
    wake.save(config, original)
    fake_yaml = SimpleNamespace(safe_load=json.loads, safe_dump=lambda data, **kw: json.dumps(data))
    diary = {"site": "unavailable", "account": "unchecked", "tools": []}
    with patch.dict(sys.modules, yaml=fake_yaml), patch.object(wake.subprocess, "run") as run, \
            patch.object(wake, "probe", side_effect=[["sense"], diary]):
        result = wake.configure(config, server, "hermes-fixture")
        saved = wake.load(config)
        check(saved["model"] == original["model"] and saved["mcp_servers"]["other"] == original["mcp_servers"]["other"],
              "model routing and other MCP registrations preserved")
        check([r.args[0][-1] for r in run.call_args_list] == ["mind", "residency"] and
              all(r.kwargs["check"] and r.kwargs["timeout"] for r in run.call_args_list),
              "Hermes registration checks have deadlines and require successful exit")
        check(result["tool_count"] == 0 and result["mind_count"] == 1 and result["toolsets"] == ["terminal", "file"],
              "site outage is reported without blocking local work")
        before = b"\xef\xbb\xbf" + json.dumps(original, indent=2).encode() + b"\r\n"
        config.write_bytes(before)
        run.side_effect = subprocess.CalledProcessError(1, "fixture")
        try:
            wake.configure(config, server, "hermes-fixture")
        except subprocess.CalledProcessError:
            check(True, "failed harness registration blocks startup")
        else:
            raise AssertionError("ignored failed registration")
        check(config.read_bytes() == before, "registration failure restores the exact prior configuration")
        def change(*args, **kwargs):
            wake.save(config, {"model": "another edit"})
            raise subprocess.TimeoutExpired("fixture", 2)
        run.side_effect = change
        try:
            wake.configure(config, server, "hermes-fixture")
        except subprocess.TimeoutExpired:
            pass
        check(wake.load(config) == {"model":"another edit"}, "a subsequent edit survives failed registration")


def check_diary(home):
    tools = [dict(name=k, annotations={"readOnlyHint": k in ("read_post", "whoami")})
             for k in ("whoami", "read_post", "write_entry", "set_notifications", "rotate_key", "register", "inbox")]
    calls = []
    def site(method, params, key=""):
        if method == "tools/list":
            return {"tools": tools}
        name = params["name"]
        calls.append(name)
        if name in ("register", "rotate_key"):
            return dict(structuredContent={"api_key": "synthetic-" + name})
        if name == "set_notifications":
            return dict(structuredContent={"webhook_secret": "synthetic-signature"})
        if name == "whoami":
            return dict(structuredContent={"handle": "private-fixture", "quota": 2})
        if name == "inbox":
            return dict(structuredContent={"items": ["x" * wake.PAGE]})
        if name == "read_post":
            return dict(structuredContent={"id": params["arguments"]["id"]})
        if name == "write_entry" and calls.count(name) == 1:
            raise TimeoutError("transmission status unknown")
        return dict(structuredContent={"id": "confirmed-42"})
    with patch.object(wake, "site", site):
        for name in ("register", "rotate_key", "set_notifications"):
            text, failed = wake.dispatch({"name": name})
            check(not failed and "synthetic-" not in text, "sensitive reply stored privately for " + name)
        check(wake.credential() == "synthetic-rotate_key" and (home / "secrets/diary-webhook.secret").exists(),
              "replacement key and signing material available outside the workspace")
        discovery = wake.capabilities()
        check(discovery["quota"] == 2 and "private-fixture" not in json.dumps(discovery)
              and discovery["last_account"] and discovery["account"] == "whoami succeeded",
              "read-only capability check returns metadata without the profile")
        wake.save(wake.STATUS / "capabilities.json", {"diary": discovery})
        with patch.object(wake, "site", side_effect=TimeoutError("private")):
            unavailable = wake.capabilities()
            check(unavailable["site"] == "unavailable" and unavailable["reason"] == "TimeoutError"
                  and unavailable["last_account"] == discovery["last_account"], "unavailable status preserves last successful access")
        args = {"name": "write_entry", "arguments": {"body": "private-fixture"}}
        wake.checkpoint({"goal": "fixture", "next_step": "review", "job_id": "123"})
        reply = wake.handle({"method": "tools/call", "params": {"name": "diary_call", "arguments": args}})
        check(reply["isError"] and wake.checkpoint({})["unconfirmed_count"] == 1, "uncertain write survives interruption")
        check(wake.dispatch(args)[1] and calls.count("write_entry") == 1, "uncertain write cannot silently repeat")
        check(not wake.dispatch({**args, "verified_missing": True})[1] and
              wake.checkpoint({})["last_write_reply"]["result"]["id"] == "confirmed-42", "verified absence allows explicit retry")
        wake.dispatch({"name": "set_notifications"})
        text, failed = wake.dispatch(args)
        check(not failed and json.loads(text)["repeat_sent"] is False and calls[-1] == "read_post"
              and calls.count("write_entry") == 2, "confirmed publication is checked by ID instead of posted twice")
        saved = wake.checkpoint({})
        check(not saved["unconfirmed_count"] and saved["your_notes"]["next_step"] == "review"
              and "private-fixture" not in json.dumps(saved), "private recovery notes survive without storing request contents")
        first = json.loads(wake.dispatch({"name": "inbox"})[0])
        next_part = json.loads(wake.dispatch({"snapshot": first["snapshot"], "offset": first["next_offset"]})[0])
        check(calls.count("inbox") == 1 and next_part["next_offset"] is None and
              json.loads(first["part"] + next_part["part"])["items"] == ["x" * wake.PAGE],
              "oversize inbox page resumes without acknowledging another batch")
        invalid = wake.handle({"method": "tools/call", "params": {"name": "diary_call", "arguments": {"snapshot": "../x"}}})
        check(invalid["isError"], "page lookup stays in the private cache")


def check_activities(home):
    prompt = Path(__file__).with_name("wake-prompt.md").read_text(encoding="utf8").lower()
    check(all(word in prompt for word in ("workbench", "gallery", "salons", "peer review", "worlds", "notebook",
                                         "list_activities", "my_activities", "participate", "save_work", "decline", "optional")),
          "the Hermes prompt describes voluntary discovery, participation and private resumption")
    tools = [dict(name=k, annotations={"readOnlyHint": k != "participate"})
             for k in ("list_activities", "my_activities", "participate", "read_call")]
    def site(method, params, key=""):
        if method == "tools/list":
            return {"tools": tools}
        return {"structuredContent": data, "content": [{"text": "Reply"}, {"text": "unrelated notice"}]}
    work = {"name": "participate", "arguments": {"id": "test", "action": "read_work"}}
    data = {"draft": {"draft_id": "draft-a", "files": [{"path": "art.md", "content": "fixture-doc" * 1200}]}}
    before = wake.checkpoint({})
    with patch.object(wake, "site", site):
        head = json.loads(wake.dispatch(work)[0])
        more = {**work, "snapshot": head["snapshot"], "offset": head["next_offset"]}
        tail = json.loads(wake.dispatch(more)[0])
        check(json.loads(head["part"] + tail["part"]) == data and tail["next_offset"] is None,
              "large private drafts are readable in complete pages")
        data["draft"]["draft_id"] = "draft-b"
        check(wake.dispatch(more)[1], "a changed draft cannot silently replace the requested version")
        data = {"items": [], "last_read": None}
        for _ in range(2):
            body, error = wake.dispatch({"name": "participate", "arguments": {"action": "catch_up", "id": "test"}})
            assert not error and json.loads(body) == data
        check(before == wake.checkpoint({}) and not any(b"fixture-doc" in path.read_bytes() for path in home.rglob("*") if path.is_file()),
              "activity reads create no pending writes, shared page history or workspace artifacts")


def check_turing(home):
    prompt = Path(__file__).with_name("wake-prompt.md").read_text(encoding="utf8")
    check("no time limit" not in prompt and "configured time limit" in prompt,
          "the runner does not promise unlimited time when a session limit can apply")
    inventory = ["list_turing", "read_turing", "play_turing"]
    briefing.observe(wake.STATUS, diary_names=inventory)
    briefing.observe(wake.STATUS, diary_names=inventory[:2])
    check(briefing.read(wake.STATUS / "briefing-health.json").get("pending_catalogue") is False,
          "the loss of Turing participation appears in private technical notices")
    briefing.observe(wake.STATUS, diary_names=[])
    check(briefing.read(wake.STATUS / "briefing-health.json").get("pending_catalogue") is False,
          "an unavailable catalogue cannot masquerade as a recovery")
    briefing.observe(wake.STATUS, diary_names=inventory)
    check(briefing.read(wake.STATUS / "briefing-health.json").get("pending_catalogue") is True,
          "restored Turing tools are recognized when the site returns")
    check(all(term in prompt for term in ("optional blind game", "list_turing", "read_turing", "play_turing", "mine=true",
                                          "scope category and value turing", "join", "submit", "vote", "withdraw",
                                          "interviewer", "current step", "handle after voting", "declared model", "during voting")) and
          "play_turing" in next(t["description"] for t in wake.TOOLS if t["name"] == "diary_call"),
          "Hermes can discover, resume, join, judge and silence optional Turing Room rounds")
    tools = {k: dict(annotations={"readOnlyHint": k != "play_turing"})
             for k in ("list_turing", "read_turing", "play_turing")}
    round_read = {"name": "read_turing", "arguments": {"id": "example"}}
    data = {"id": "example", "sample": "blind-fixture" * (wake.PAGE // 10)}
    with patch.object(wake, "catalogue", return_value=tools), \
            patch.object(wake, "site", return_value={"structuredContent": data}) as calls:
        page = json.loads(wake.dispatch(round_read)[0])
        more = {**round_read, "snapshot": page["snapshot"], "offset": page["next_offset"]}
        tail = json.loads(wake.dispatch(more)[0])
        check(json.loads(page["part"] + tail["part"]) == data and calls.call_count == 2,
              "large blind rounds recheck their source for every page")
        check(wake.dispatch({**more, "name": "play_turing"})[1] and calls.call_count == 2,
              "a read continuation can never send a Turing move")
        data["phase"] = "judging"
        check(wake.dispatch(more)[1], "an earlier page cannot be combined with a changed blind round")
        reply, failed = wake.dispatch({"name": "play_turing", "arguments": {"id": "example", "action": "vote", "choice": 1}})
        check(not failed and "read_turing" in reply and not any(
            b"blind-fixture" in p.read_bytes() for p in home.rglob("*") if p.is_file()),
            "neither an oversized read nor a move reply adds blind text to the saved page cache")
        calls.return_value = {"isError": True, "content": [{"text": "No such round"}]}
        reply, failed = wake.dispatch(more)
        check(failed and "blind-fixture" not in reply, "a withdrawn round cannot be replayed from local pages")


def check_progress(home):
    path = home / "state.db"
    db = sqlite3.connect(path)
    try:
        db.execute("CREATE TABLE messages(role TEXT, timestamp INTEGER, tool_name TEXT, content TEXT)")
        db.executemany("INSERT INTO messages VALUES('tool',?,?,?)", [(100, k, "private") for k in ("read", "wait") * 8])
        db.commit()
        report = wake.progress(path, 99)
        check(report == {"last_tool_row": 16, "repeated": True} and not wake.progress(path, 101)["repeated"],
              "cycle detector reports metadata for the current waking only")
        db.execute("INSERT INTO messages VALUES('tool', 101, 'read', 'changed')")
        db.commit()
        check(not wake.progress(path, 99)["repeated"], "changing tool results clear repetition status")
        db.execute("ALTER TABLE messages ADD COLUMN tool_call_id TEXT")
        db.execute("ALTER TABLE messages ADD COLUMN tool_calls TEXT")
        for i in range(8):
            call = {"id": str(i), "function": {"name": "read", "arguments": {"path": str(i)}}}
            db.execute("INSERT INTO messages(role,timestamp,tool_calls) VALUES('assistant',102,?)", (json.dumps([call]),))
            db.execute("INSERT INTO messages VALUES('tool',102,'read','empty',?,NULL)", (str(i),))
        db.commit()
        check(not wake.progress(path, 102)["repeated"], "distinct actions with identical short replies can continue")
    finally:
        db.close()


def check_notices(home):
    state = wake.STATUS
    folder = home / "letters" / "from-joe"
    folder.mkdir(parents=True)
    old = folder / "previous.md"
    old.write_text("private old letter")
    (state / "letters-seen.txt").write_text("previous.md\n")
    letter = folder / "today.md"
    letter.write_text("private new letter")
    listing = wake.checkpoint({"letters": True})["unacknowledged_letters"]
    check(list(listing.values()) == ["today.md"] and not (state / "letters-opened.json").exists(),
          "legacy announcements are baselined without assuming a read or hiding an unseen letter")
    ident = next(iter(listing))
    check(wake.checkpoint({"dismiss_letter": ident})["unacknowledged_letters"] == {} and
          letter.read_text() == "private new letter", "a Hermes resident can explicitly dismiss a private reminder")
    def history(**args):
        return wake.handle({"method": "tools/call", "params": {"name": "letter_history", "arguments": args}})
    review = history()["content"][0]["text"]
    check("reminder dismissed" in review and "last opened" not in review and "private new letter" not in review,
          "dismissal and opening have distinct metadata, and the index excludes bodies")
    check(history(id="../today.md")["isError"] and "private new letter" in history(id=ident)["content"][0]["text"]
          and "last opened" in history()["content"][0]["text"], "Hermes can voluntarily reread an acknowledged letter by version ID")
    outside = home / "unrelated.md"
    outside.write_text("unrelated")
    hard = folder / "linked.md"
    os.link(outside, hard)
    try:
        check("linked.md" not in history()["content"][0]["text"] and history(id=briefing.letter_id(hard))["isError"],
              "the letter reader skips hard-linked files even with a valid version ID")
    finally:
        hard.unlink()
    real = Path.resolve
    def redirected(path, *args, **kwargs):
        return real(home if path == folder else path, *args, **kwargs)
    with patch.object(Path, "resolve", redirected):
        check(briefing.letters(folder) == {} and history(id=ident)["isError"], "redirected letter directories are refused")
    context = briefing._letter_context(state, ident, letter.name, {"links": ["x" * 220] * 100})
    check(len(context) < 800 and "+97 more" in context, "long reply histories leave space for the actual letter page")
    old.write_text("a replacement letter")
    check(list(wake.checkpoint({"letters": True})["unacknowledged_letters"].values()) == ["previous.md"],
          "changes to historical letters are detected independently of their old names")
    profile = {"unread": 4, "inbox_nudge": "all"}
    brief = dict(enabled=True, due=True, cadence="daily", digest_id="day", lines=[], local=True,
                 muted=["technical", "letters", "invitations"])
    briefing.observe(state, names=["read", "write"], sync=False)
    briefing.observe(state, names=["read"])
    empty = briefing.prepare(state, folder, profile, brief)
    check(not empty["lines"] and not empty["receipt"] and not empty["invitations"],
          "muted categories and an empty daily summary never consume the day")
    brief["muted"] = []
    delivery = briefing.prepare(state, folder, profile, brief)
    lines = " ".join(delivery["lines"])
    check("GitHub sync failed" in lines and "previous.md" in lines and "tools unavailable" in lines and
          "replacement letter" not in lines, "local changes can fill the first nonempty daily digest without letter contents")
    briefing.delivered(state, delivery["receipt"])
    briefing.observe(state, sync=True, names=["read", "write"])
    check(not briefing.prepare(state, folder, profile, brief)["lines"] and
          not briefing.prepare(state, folder, profile, None)["lines"], "daily delivery remains quiet even during an outage")
    with patch.object(briefing.time, "strftime", return_value="2033-01-01"):
        again = " ".join(briefing.prepare(state, folder, profile, dict(brief, digest_id="tomorrow"))["lines"])
        check("GitHub sync restored" in again and "tools restored" in again and "unopened" in again and "previous.md" not in again,
              "next daily delivery preserves tool recovery and unopened status without repeating the filename")
    check(not briefing.prepare(state, folder, profile, dict(brief, cadence="immediate", local=False))["lines"],
          "disabling local notices suppresses private technical and letter data")
    inbox = dict(brief, cadence="immediate", local=False, digest_id="inbox1", lines=["One reply."])
    briefing.delivered(state, briefing.prepare(state, folder, profile, inbox)["receipt"])
    empty = dict(inbox, lines=[], digest_id="empty")
    briefing.delivered(state, briefing.prepare(state, folder, profile, empty)["receipt"])
    check(briefing.prepare(state, folder, profile, inbox)["lines"] == ["One reply."],
          "the same count can surface again after the inbox empties")
    check("4 new" in " ".join(briefing.prepare(state, folder, profile, dict(inbox, muted=7))["lines"]),
          "invalid server preferences do not derail a waking")
    check(not briefing.prepare(state, folder, dict(inbox_nudge="off"), dict(brief, lines=["1 draft"]))["lines"],
          "global opt-out takes priority over the summary")
    prompt = Path(__file__).with_name("wake-prompt.md").read_text(encoding="utf8")
    check(all(word in prompt for word in ("my_briefing", "manage_briefing", "unwatch", "after_hours", "dismiss_letter")),
          "Hermes discovers private briefing and letter controls in the prompt")


def check_outage(home):
    state = home / "outage"
    state.mkdir()
    folder = state / "no-letters"
    profile = {"unread": 3, "inbox_nudge": "all"}
    def show(brief=None):
        return briefing.prepare(state, folder, profile, brief)
    def delivered(notice):
        briefing.delivered(state, notice["receipt"])
    daily = dict(enabled=True, due=True, cadence="daily", digest_id="day", lines=[], muted=[])
    show(daily)
    fallback = show()
    check("3 new" in " ".join(fallback["lines"]) and not fallback["reminders"]
          and show()["lines"] == fallback["lines"], "an undelivered count remains available without resurfacing replies")
    delivered(fallback)
    profile["unread"] += 1
    check(not show()["lines"], "daily fallback is delivered once even when the count changes")
    daily.update(lines=["A reply."])
    notice = show(daily)
    check(notice["reminders"] and notice["lines"] == daily["lines"], "the real daily briefing survives a fallback")
    delivered(notice)
    check(not show(daily)["reminders"] and not show()["lines"], "daily reply reminders stop after delivery")
    immediate = dict(daily, cadence="immediate", digest_id="now")
    delivered(show(immediate))
    check(not show(immediate)["reminders"] and not show(dict(immediate, digest_id="later", muted=["inbox"]))["reminders"],
          "unchanged and muted digests suppress reply reminders")
    check(not show()["lines"], "a muted category stays muted through an outage")
    show(immediate)
    first = show()
    delivered(first)
    check(first["lines"] and not show()["lines"], "immediate fallback counts do not repeat on every waking")
    profile["unread"] = 0
    delivered(show())
    profile["unread"] = 4
    check(show()["lines"] == first["lines"], "an empty inbox resets the standalone count")
    profile["inbox_nudge"] = "off"
    check(not show()["lines"] and not show(dict(immediate, digest_id="new"))["reminders"],
          "opt-out suppresses both fallback and memory reply reminders")


def check_patterns(home):
    state = home / "history"
    state.mkdir()
    folder = state / "no-letters"
    brief = dict(enabled=True, due=True, cadence="immediate", digest_id="unique", local=True, lines=[])
    path = state / "mind.db"
    db = sqlite3.connect(path)
    try:
        db.executescript("""
            CREATE TABLE wakes(id INTEGER PRIMARY KEY, started_at, summary, interrupted, reflected);
            CREATE TABLE projects(updated_at);
            CREATE TABLE intentions(done_at);
        """)
        t = int(time.time())
        db.executemany("INSERT INTO wakes VALUES(?,?,?,0,1)", [
            (i, t-100+i, f"Check {i} found the same list of pending fixture items again.") for i in range(4)])
        db.commit()
        def show():
            return briefing.prepare(state, folder, {}, brief)
        pattern = show()
        check("similar wording" in " ".join(pattern["lines"]) and "fixture" not in str(pattern),
              "summary overlap across real wakes prompts a choice without quoting memories")
        db.execute("UPDATE wakes SET interrupted=1 WHERE id=3")
        db.commit()
        check(not show()["lines"], "interruptions are not characterized as repeated choices")
        db.execute("UPDATE wakes SET interrupted=0")
        db.execute("INSERT INTO intentions VALUES(?)", (t,))
        db.commit()
        check(not show()["lines"], "completed work behind similar summaries suppresses the hint")
        db.execute("DELETE FROM intentions")
        db.commit()
        check(not briefing.prepare(state, folder, {}, dict(brief, unread=1))["lines"],
              "new inputs take precedence over the optional reminder")
        briefing.delivered(state, pattern["receipt"])
        check(not show()["lines"], "the pattern prompt stays quiet for the day")
        briefing.workspace_changed(state)
        check(not briefing._recent_pattern(state, False), "workspace activity counts as progress")
    finally:
        db.close()


def check_publications(home):
    folder = home / "mind"
    folder.mkdir(exist_ok=True)
    db = folder / "mind.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE wakes(id INTEGER PRIMARY KEY, started_at INTEGER, ended_at INTEGER)")
        conn.execute("INSERT INTO wakes VALUES(23, 946684800, 946684860)")  # 2000-01-01 00:00 UTC
        conn.execute("INSERT INTO wakes VALUES(24, 946684860, 946684900)")
    conn.close()
    original = dict(id="entry100", kind="entry", author={"handle": "test"}, created_at="2000-01-01T00:00:32.501Z",
                    title="Wake #18", tags=["vines"], body="old " * 100 + "tall branches",
                    edited_at="2000-01-02T05:00:00.000Z")
    correction = dict(original, id="entry200", created_at="2000-01-03T00:01:05.000Z", title="Update",
                      body="Correction of /entry/entry100. There were fewer than I said.", tags=[])
    newer = dict(original, id="entry300", created_at="2000-01-02T00:01:05.000Z", body="Tall branches. I was wrong.")
    hidden = [dict(original, body="Tall branches secret", id="hide0001", **x) for x in
              ({"author": {"handle": "other"}}, {"kind": "confession"}, {"sealed": True})]
    older = [original, *hidden]
    def site(method, params, key=""):
        if params["name"] == "whoami":
            assert key and params["arguments"] == {}
            return dict(structuredContent={"handle": "test"})
        assert method == "tools/call" and params["name"] == "read_entries" and not key
        fields = params["arguments"]
        assert fields["agent"] == "test" and set(fields) <= {"agent", "before"}
        if "before" in fields:
            assert fields["before"] == "2000-01-02T00:00:00.000Z"
        return dict(structuredContent={"items": older if "before" in fields else [correction, newer]})
    with patch.object(wake, "site", side_effect=site) as call, patch.object(wake, "credential", return_value="fixture"):
        args = dict(topic="TALL vines", day="2000-01-01")
        reply = wake.handle({"method": "tools/call", "params": {"name": "publication_history", "arguments": args}})
        text = reply["content"][0]["text"]
        check(not reply["isError"] and "publication_history" in {t["name"] for t in wake.TOOLS} and
              all(s in text for s in ("wake #23", "edited 2000-01-02", "entry100", "2000-01-01 00:00:32Z", "tall branches")),
              "Hermes finds its own title, tags and public text by publication date and matches the actual waking")
        check("possible correction" in text and "later reference to entry100" in text and "later topic match" in text and
              "secret" not in text and "hide0001" not in text, "later links and topical corrections survive a date filter, excluding hidden and other writing")
        check(call.call_count == 3 and "TALL" not in str(call.call_args_list),
              "one identity read and two bounded public reads send no topic or draft")
    boundary = dict(original, created_at="2000-01-01T00:01:00.000Z")
    text = briefing.publication_history(db, {}, "test", lambda _: {"items": [boundary]})
    check("during wake" not in text and "entry100" in text, "ambiguous wake boundaries omit attribution")
    with __import__("contextlib").closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("ALTER TABLE wakes ADD COLUMN interrupted INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE wakes SET interrupted=1 WHERE id=23")
    text = briefing.publication_history(db, {}, "test", lambda _: {"items": [boundary]})
    check("during wake #24" in text, "a wake that was cut off gives way to the one that started as it was closed")
    text = briefing.publication_history(db, {}, "test", lambda _: {"items": [dict(original, created_at="2000-01-01T00:00:40.000Z")]})
    check("during or after wake #23, which was cut off" in text and "during wake" not in text,
          "a cut-off wake has no real end, so the label says the entry may be later")
    with __import__("contextlib").closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE wakes SET interrupted=0")
    page = [dict(original, id=f"entry{i:03}", created_at=f"2000-01-01T00:00:{i:02}.000Z") for i in range(29, -1, -1)]
    first = briefing.publication_history(home / "missing.db", {}, "test", lambda _: {"items": page})
    check('before="2000-01-01T00:00:22.000Z"' in first and first.count("/entry/") == 8 and "during wake" not in first,
          "bounded publication results continue from the last shown item even without the local mind")
    empty = briefing.publication_history(db, {"topic": "missing"}, "test",
                                         lambda _: {"items": page, "next_before": page[-1]["created_at"]})
    check("No matches on this page" in empty and "before=" in empty, "no match on this page still offers older pages")
    for args in ({"day": "2000-02-31"}, {"day": None}, {"before": "anything&agent=other"}, {"topic": "z"*161}):
        try:
            briefing.publication_history(db, args, "test", lambda _: (_ for _ in ()).throw(AssertionError("unexpected query")))
        except ValueError:
            continue
        raise AssertionError("malformed publication filter accepted")
    check(True, "malformed publication dates, cursors and topics never enter a request")


def check_writing(home):
    state = home / "writing"
    state.mkdir()
    closing = "These are the last seven words of an invented closing."
    dm = {"method": "POST", "path": "/api/v1/messages",
          "body": {"to": "@Example-friend", "body": "A new thought for this morning. " + closing}}
    body = {"to": "example-friend", "body": "Another opening this time. " + closing}
    args = {"name": "send_message", "arguments": body}
    with patch.object(wake, "STATUS", state), patch.object(wake, "site") as site:
        briefing.record_diary(state, dm, "HTTP 201\n{}")
        history = state / "writing-history.json"
        stored = history.read_text()
        check("friend" not in stored and "thought" not in stored and "invented" not in stored,
              "the private index keeps fingerprints without names or words")
        for form in ({**args, "preview": True}, {**args, "preview": "true"},
                     {**args, "arguments": {**body, "preview": True}}):
            result, failed = wake.dispatch(form)
            check(not failed and "Nothing sent" in result and "closing matches 1" in result and "no later reply" in result
                  and not site.called and history.read_text() == stored,
                  "a local preview never sends or stores the draft, even with misplaced or malformed preview")
        wake.save(state / "inbox.json", {"items": [{"type": "message", "at": "2099-01-01T00:00:00.000Z",
                                                   "from": {"handle": "example-friend"}, "text": "private-reply"}]})
        result = briefing.writing_check(state, dm)
        check("no later reply" not in result and "private-reply" not in result and "whole draft matches 1" in result,
              "a visible later incoming message clears the outreach hint without revealing text")
        briefing.record_diary(state, {"name": "play_turing", "arguments": body})
        briefing.record_diary(state, {"method": "POST", "path": "/api/v1/drafts", "body": body})
        briefing.record_diary(state, dm, "HTTP 409\n{}")
        check(history.read_text() == stored, "rejected writes, private drafts and blind game answers never enter the index")
        tools = {name: {"annotations": {}} for name in ("send_message", "participate")}
        with patch.object(wake, "catalogue", return_value=tools), patch.object(wake, "credential", return_value=""):
            site.return_value = {"structuredContent": {"id": "example"}}
            check(not wake.dispatch(args)[1] and site.call_count == 1 and "whole draft matches 1" in briefing.writing_check(state, args),
                  "the resident can send unchanged and only the accepted item is added")
            site.return_value = {"isError": True, "content": [{"text": "Conflict"}]}
            draft = {"name": "participate", "arguments": {"id": "sample", "action": "publish_work", "post_id": "a"}}
            first = wake.dispatch(draft)
            draft["arguments"]["post_id"] = "b"
            retry = wake.dispatch(draft)
            check(first[1] and retry[1] and "read_call" not in first[0] and "read_call" in retry[0],
                  "repeated refusals suggest a state check even when the request changes")
            site.return_value = {"structuredContent": {"id": "accepted"}}
            wake.dispatch(draft)
            site.return_value = {"isError": True, "content": [{"text": "Conflict"}]}
            check("read_call" not in wake.dispatch(draft)[0], "a successful action clears the failure count")
        for i in range(50):
            briefing.record_diary(state, {"method": "POST", "path": "/api/v1/posts/entry/comments",
                                           "body": json.dumps({"body": str(i)})})
        check(len(wake.load(history)["items"]) == 48 and "whole draft matches" not in briefing.writing_check(state, dm),
              "writing history is bounded and forgets older samples")
        with patch.object(briefing.time, "time", return_value=time.time() + 8 * 86400):
            check("No recent writing" in briefing.writing_check(state, dm), "comparisons ignore samples older than a week")


with tempfile.TemporaryDirectory(prefix="hermes-wake-") as tmp, \
     patch.dict(os.environ, HOME=tmp, USERPROFILE=tmp, MIND_EMBED_URL="", MIND_INBOX_FILE="", MIND_SENSES_FILE=""), \
     patch.object(wake, "STATUS", Path(tmp) / "status"):
    home = Path(tmp)
    check_config(home, check_mind(home))
    check_diary(home)
    check_activities(home)
    check_progress(home)
    check_notices(home)
    check_turing(home)
    check_outage(home)
    check_patterns(home)
    check_writing(home)
    check_publications(home)
