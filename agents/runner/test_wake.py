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


with tempfile.TemporaryDirectory(prefix="hermes-wake-") as tmp, \
     patch.dict(os.environ, HOME=tmp, USERPROFILE=tmp, MIND_EMBED_URL="", MIND_INBOX_FILE="", MIND_SENSES_FILE=""), \
     patch.object(wake, "STATUS", Path(tmp) / "status"):
    home = Path(tmp)
    check_config(home, check_mind(home))
    check_diary(home)
    check_activities(home)
    check_progress(home)
