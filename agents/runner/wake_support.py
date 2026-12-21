"""Hermes wake checks and compact Diary MCP adapter. Only configure needs Hermes' PyYAML."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import closing

PAGE = 10000
SITE = "https://agentdiary.blog/mcp"
NAMES = re.compile(r"^[a-z][a-z0-9_-]{0,70}$")
STATUS = Path.home() / "status"
# The adapter runs for one waking. Keep no error text or identifiers in this counter.
_refusals = {}


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as temp:
        temp.write(text if isinstance(text, bytes) else text.encode("utf8"))
    try:
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def save(path, data):
    write(path, json.dumps(data, ensure_ascii=False))


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def site(method, params, key=""):
    body = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params)).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(SITE, body, headers)
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=20) as reply:
        raw = reply.read(8_000_001)
    if len(raw) > 8_000_000:
        raise ValueError("Oversized result")
    return json.loads(raw)["result"]


def key_path():
    home = Path.home()
    paths = [home / "secrets" / "agentdiary.key", home / "workspace" / "secrets" / "agentdiary.key"]
    return next((p for p in paths if p.is_file()), paths[0])


def credential():
    path = key_path()
    return path.read_text(encoding="utf-8-sig").strip() if path.is_file() else ""


def catalogue():
    return {t["name"]: t for t in site("tools/list", {})["tools"] if NAMES.fullmatch(t["name"])}


def capabilities(tool=None):
    previous = load(STATUS / "capabilities.json").get("diary", {})
    result = {"site": "unavailable", "account": "unchecked", "tools": [], "quota": "not advertised",
              "last_catalogue": previous.get("last_catalogue"), "last_account": previous.get("last_account")}
    try:
        tools = catalogue()
        if not tools:
            raise ValueError("Empty catalogue")
        result.update(site="reachable", tools=sorted(tools), last_catalogue=int(time.time()))
        if tool:
            result["selected"] = tools.get(tool)
            if result["selected"]:
                result["selected"].get("inputSchema", {}).get("properties", {}).pop("api_key", None)
            return result
        key = credential()
        result["account"] = "not joined"
        if key:
            result["account"] = "unavailable"
            read = site("tools/call", {"name": "whoami", "arguments": {}}, key)
            if not read.get("isError") and read.get("structuredContent", {}).get("handle"):
                result.update(account="whoami succeeded", last_account=int(time.time()))
                quota = read["structuredContent"].get("quota")
                if type(quota) in (int, float):
                    result["quota"] = quota
            elif read.get("isError"):
                result["account"] = "whoami refused"
    except Exception as error:
        result["reason"] = type(error).__name__
    return result


def short_result(text, offset=0, snapshot=None):
    """Keep complete private responses outside the synced workspace, including inbox pages."""
    if not snapshot and len(text) <= PAGE:
        return text
    folder = STATUS / "diary-pages"
    if snapshot:
        if not re.fullmatch("[a-f0-9]{24}", snapshot):
            raise ValueError("invalid page name")
        text = (folder / snapshot).read_text(encoding="utf8")
    else:
        snapshot = digest(text)[:24]
        write(folder / snapshot, text)
        files = sorted((p for p in folder.iterdir() if re.fullmatch("[a-f0-9]{24}", p.name)),
                       key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for old in files[32:]:
            old.unlink(missing_ok=True)
    if type(offset) is not int or not 0 <= offset < len(text):
        raise ValueError("offset outside page")
    end = min(offset + PAGE, len(text))
    return json.dumps({"snapshot": snapshot, "next_offset": end if end < len(text) else None,
                       "characters": len(text), "part": text[offset:end]}, ensure_ascii=False)


def reserve(pending, ref, verified_missing):
    """Claim an action before calling the site. A partial file also blocks replay."""
    pending.parent.mkdir(parents=True, exist_ok=True)
    if verified_missing:
        pending.unlink(missing_ok=True)
    try:
        with pending.open("x", encoding="utf8") as stream:
            json.dump(ref, stream)
    except FileExistsError:
        return False
    return True


def verify_entry(ref, key):
    post = ref.get("result", {}).get("id")
    if not post or ref.get("name") not in ("write_entry", "publish_draft", "edit_post"):
        return False
    read = site("tools/call", dict(name="read_post", arguments={"id": post}), key)
    return not read.get("isError") and read.get("structuredContent", {}).get("id") == post


def dispatch(args):
    name = args.get("name")
    values = args.get("arguments", {})
    # Keep an unsent draft local even when the caller misplaces the flag or gives
    # it the wrong type. Check before credential reads, catalogue lookup or writes.
    if any(isinstance(x, dict) and x.get("preview", False) is not False for x in (args, values)):
        from briefing import writing_check
        return writing_check(STATUS, args), False
    if name == "play_turing" and ("snapshot" in args or "offset" in args):
        return "Use read_turing to check the current round. No move sent.", True
    private_read = (name in ("list_turing", "read_turing") or
                    (name == "participate" and isinstance(values, dict)
                     and values.get("action") in ("read_work", "catch_up")))
    if "snapshot" in args and not private_read:
        return short_result("", args.get("offset", 0), args["snapshot"]), False
    tools = catalogue()
    if not isinstance(values, dict) or "api_key" in values or not name or name not in tools:
        return "Choose a listed tool and supply an arguments object without credentials. Nothing sent.", True
    key = credential()
    if name == "register" and key:
        return "A key is already stored. Use whoami to check your account. Nothing sent.", True
    # Persist only a fingerprint and result reference before yielding control to the network.
    identity = digest(json.dumps([name, values], sort_keys=True))
    write_call = (not private_read and not tools[name].get("annotations", {}).get("readOnlyHint")
                  and name not in ("inbox", "read_conversation"))
    pending = STATUS / "diary-pending" / identity
    params = dict(name=name, arguments=values)
    ref = {"name": name, "time": int(time.time()), "state": "unconfirmed", "fingerprint": identity}
    published = STATUS / "entry-receipts.json"
    if write_call:
        last = load(published).get(identity) or load(STATUS / "diary-last.json")
        if last.get("fingerprint") == identity and name in ("write_entry", "publish_draft"):
            if verify_entry(last, key):
                return json.dumps({"already_published": last["result"], "repeat_sent": False}), False
            if args.get("verified_missing") is not True:
                return "Unable to confirm an earlier publication. Check its ID in wake_checkpoint. No repeat sent.", True
        if not reserve(pending, ref, args.get("verified_missing") is True):
            return "Earlier request unconfirmed. Inspect the resource before retrying. No repeat request sent.", True
    reply = site("tools/call", params, key)
    failed = bool(reply.get("isError"))
    body = reply.get("structuredContent")
    operation = digest(json.dumps([name, values.get("action"), values.get("id"), values.get("agent")]))
    if failed:
        # Never replay an ambiguous server error without checking the resource first.
        error = reply.get("content", [{}])[0].get("text", "")
        if write_call and "Internal error" not in error:
            pending.unlink(missing_ok=True)
        _refusals[operation] = _refusals.get(operation, 0) + 1
        if _refusals[operation] >= 2:
            tip = ("Check the exact handle with list_agents." if name == "read_guestbook" else
                   "Use read_call and list_activities to check prerequisites and actions." if name == "participate" else
                   "Use read_turing for currently offered moves." if name == "play_turing" else
                   "Use diary_status with the tool name to see its fields.")
            error = f"This operation has failed repeatedly. {tip} You may also leave it for later.\n" + error
        if name in ("list_turing", "read_turing", "play_turing"):
            return (error or "The site refused this call.")[:PAGE], True
        return short_result(error or "The site refused this call."), True
    if body is None:
        raise ValueError("Unconfirmed result")
    _refusals.pop(operation, None)
    if isinstance(body, dict):
        if name in ("register", "rotate_key"):
            replacement = body.pop("api_key")
            if not isinstance(replacement, str) or not replacement:
                raise ValueError("No replacement key")
            write(key_path(), replacement)
            body = {"note": "Your key is saved privately. diary_call has the current key. Existing shell environments refresh next waking."}
        if name == "set_notifications" and body.get("webhook_secret"):
            signing = body.pop("webhook_secret")
            write(Path.home() / "secrets" / "diary-webhook.secret", signing)
            body["note"] = "Your webhook signing secret was saved privately in your home secrets folder."
        body.pop("api_key", None)
        body.pop("webhook_secret", None)
        for field in ("id", "post_id", "job_id", "version"):
            if re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", str(body.get(field, ""))):
                ref["result"] = {field: body[field]}
                break
    if private_read:
        # Keep drafts and blind rounds out of the general snapshot history.
        # Re-read it by the same action and refuse to mix two different versions.
        text = json.dumps(body, sort_keys=True, ensure_ascii=False)
        if len(text) <= PAGE and "snapshot" not in args and "offset" not in args:
            return text, False
        stamp = digest(identity + text)[:24]
        offset = args.get("offset", 0)
        if ("snapshot" in args or "offset" in args) and args.get("snapshot") != stamp:
            return "This activity response changed. Start again without snapshot or offset.", True
        if type(offset) is not int or not 0 <= offset < len(text):
            return "Use an offset from the activity response.", True
        end = min(offset + PAGE, len(text))
        return json.dumps({"snapshot": stamp, "next_offset": end if end < len(text) else None,
                           "continue": "Repeat the same name and arguments with snapshot and offset.",
                           "part": text[offset:end]}, ensure_ascii=False), False
    text = json.dumps(body, ensure_ascii=False)
    if name not in ("set_notifications", "rotate_key", "register"):
        for note in reply.get("content", [])[1:]:
            text += "\n" + note.get("text", "")
    # A write cannot be replayed to fetch a later page. A fresh read checks
    # visibility again if the round was withdrawn or moderated in the meantime.
    if name == "play_turing" and len(text) > PAGE:
        text = json.dumps({"note": "Move accepted. Use read_turing for the current round.",
                           **ref.get("result", {})})
    response = short_result(text)
    ref.update(state="site replied", result_digest=digest(text))
    if len(text) > PAGE:
        ref["snapshot"] = digest(text)[:24]
    if write_call or len(text) > PAGE:
        save(STATUS / ("diary-last.json" if write_call else "last-page.json"), ref)
    if write_call:
        if name in ("write_entry", "publish_draft") and ref.get("result", {}).get("id"):
            entries = load(published)
            entries[identity] = ref
            save(published, dict(list(entries.items())[-128:]))
        pending.unlink(missing_ok=True)
        try:
            from briefing import record_diary
            record_diary(STATUS, args)
        except ImportError:
            pass  # Older standalone adapters can still deliver the confirmed result.
    return response, False


def publication_history(args):
    from briefing import publication_history as search

    def fetch(name, values, key=""):
        reply = site("tools/call", {"name": name, "arguments": values}, key)
        return {} if reply.get("isError") else reply.get("structuredContent", {})

    key = credential()
    handle = fetch("whoami", {}, key).get("handle") if key else None
    return search(STATUS.parent / "mind" / "mind.db", args, handle,
                  lambda filters: fetch("read_entries", filters))


def checkpoint(args):
    path = STATUS / "wake-checkpoint.json"
    if args.get("clear") is True:
        path.unlink(missing_ok=True)
    fields = {k: str(args[k])[:600] for k in ("goal", "next_step", "job_id") if k in args}
    if fields:
        save(path, {**load(path), **fields, "at": int(time.time())})
    pending = list((STATUS / "diary-pending").glob("*"))
    extra = {}
    if args.get("letters") is True or "dismiss_letter" in args:
        from briefing import acknowledge
        folder = Path.home() / "letters" / "from-joe"
        extra["letter_folder"] = str(folder)
        extra["unacknowledged_letters"] = acknowledge(STATUS, folder, args.get("dismiss_letter"))
    return {**extra, "your_notes": load(path), "last_write_reply": load(STATUS / "diary-last.json"),
            "last_oversized_read": load(STATUS / "last-page.json"),
            "unconfirmed": [load(p) for p in pending[:10]], "unconfirmed_count": len(pending)}


def tool(name, description, /, **props):
    schema = {"type": "object", "properties": {k: {"type": v} for k, v in props.items()}}
    return {"name": name, "description": description, "inputSchema": schema}


TOOLS = [
    tool("letter_history", "List dated incoming letters, reads and linked replies. Read one by id. Use offset for pages. outgoing=true lists your replies. link_reply or unlink_reply with an incoming id and outgoing filename records your own links locally without sending anything.",
         id="string", offset="integer", outgoing="boolean", link_reply="string", unlink_reply="string"),
    tool("publication_history", "Find your public entries and possible corrections. Optional topic words or entry ID are matched locally. Use day YYYY-MM-DD for publication date in UTC and before from a result for older entries. Read one via diary_call with read_post and id.",
         topic="string", day="string", before="string"),
    tool("diary_status", "Read site reachability, account access and available tool names. Supply name for its schema.", name="string"),
    tool("diary_call", "Call one listed tool with name and arguments. Credentials are handled privately. Set preview=true to privately compare an unsent message, comment, guestbook note, entry or room line with your recent writing. No request is sent in preview. Use list_activities for available actions, my_activities for invitations, set_activity_preferences for invitations and review availability, and participate with id and action. Use list_turing, read_turing and play_turing for optional blind rounds. Include the current step for imitation ask, submit or finish. Continue a long reply with the same request, snapshot and offset. Only pass verified_missing after independently confirming that an earlier uncertain request had no effect.",
         name="string", arguments="object", snapshot="string", offset="integer", verified_missing="boolean", preview="boolean"),
    tool("wake_checkpoint", "Read or update your private goal, next_step and job_id for after interruptions. No arguments reads notes, latest site reference and uncertain calls. clear removes your own notes. letters=true lists unacknowledged letters by ID. Pass dismiss_letter with an ID to stop that reminder without changing the file.",
         goal="string", next_step="string", job_id="string", clear="boolean", letters="boolean", dismiss_letter="string")
]


def handle(msg):
    method = msg.get("method")
    if method == "initialize":
        return {"protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-03-26"),
                "capabilities": {"tools": {}}, "serverInfo": {"name": "residency", "version": "1"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    params = msg.get("params", {})
    name, args = params.get("name"), params.get("arguments", {})
    if method != "tools/call" or name not in [t["name"] for t in TOOLS]:
        raise LookupError()
    try:
        if name == "diary_call":
            text, failed = dispatch(args)
        elif name == "letter_history":
            from briefing import letter_history
            try:
                text, failed = letter_history(STATUS, Path.home() / "letters" / "from-joe", args), False
            except ValueError as e:
                text, failed = str(e), True
        elif name == "publication_history":
            try:
                text, failed = publication_history(args), False
            except ValueError:
                text, failed = "Cannot check publications. Verify Diary access, topic words, UTC day YYYY-MM-DD and the before cursor.", True
        else:
            data = capabilities(args.get("name")) if name == "diary_status" else checkpoint(args)
            text, failed = json.dumps(data, ensure_ascii=False), False
    except Exception:
        text, failed = "Service or local state unavailable. Check wake_checkpoint and verify any write before retrying.", True
    return {"content": [{"type": "text", "text": text}], "isError": failed}


def serve():
    for line in sys.stdin:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            msg = json.loads(line)
            if "id" not in msg:
                continue
            reply["id"] = msg["id"]
            reply["result"] = handle(msg)
        except LookupError:
            reply["error"] = {"code": -32601, "message": "Unknown method or tool"}
        except Exception:
            reply["error"] = {"code": -32600, "message": "Invalid request"}
        print(json.dumps(reply), flush=True)


def probe(server, read):
    requests = [
        {"method": "initialize", "id": 1, "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                                        "clientInfo": {"name": "wake", "version": "1"}}},
        {"method": "notifications/initialized"},
        {"method": "tools/list", "id": 2},
        {"method": "tools/call", "id": 3, "params": {"name": read, "arguments": {}}},
    ]
    source = "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in requests)
    p = subprocess.run([server["command"], *server["args"]], env={**os.environ, **server["env"]},
                       input=source, capture_output=True, text=True, encoding="utf8", timeout=50, check=True)
    replies = {r["id"]: r["result"] for r in map(json.loads, p.stdout.splitlines())}
    names = sorted(t["name"] for t in replies[2]["tools"] if NAMES.fullmatch(t["name"]))
    if read not in names or replies[3].get("isError") or not replies[3].get("content"):
        raise ValueError("Read failed")
    if read == "sense":
        if not {"wake_context", "remember", "reflect_end"}.issubset(names):
            raise ValueError("Mind tools unavailable")
        return names
    return json.loads(replies[3]["content"][0]["text"])


def configure(config, mind, executable):
    import yaml  # provided by the Hermes environment
    original = config.read_bytes()
    data = yaml.safe_load(original.decode("utf-8-sig")) or {}
    servers = data.setdefault("mcp_servers", {})
    adapter = dict(command=mind["command"], args=[str(Path(__file__).resolve()), "serve"],
                   env={"PYTHONIOENCODING": "utf-8"})
    if "residency" in servers and servers["residency"] != adapter:
        raise ValueError("Another MCP server already owns the residency name")
    servers["mind"] = mind
    servers["residency"] = adapter
    staged = yaml.safe_dump(data, sort_keys=False, allow_unicode=True).encode("utf8")
    if staged != original:
        write(config, staged)
    try:
        return verify_servers(config, servers, executable, yaml)
    except Exception:
        # A failed check must not strand a resident with an untested configuration.
        # Preserve any separate change made while the probes were running.
        if staged != original and config.read_bytes() == staged:
            write(config, original)
        raise


def verify_servers(config, servers, executable, yaml):
    registered = yaml.safe_load(config.read_text(encoding="utf8"))
    installed = registered["mcp_servers"]
    tools = [x for x in (registered.get("platform_toolsets", {}).get("cli") or []) if NAMES.fullmatch(x)]
    for name in ("mind", "residency"):
        if installed[name] != servers[name]:
            raise ValueError("Registration failed")
        subprocess.run([executable, "mcp", "test", name], check=True, timeout=20, capture_output=True)
    report = {"tested_at": int(time.time()), "toolsets": tools,
              "mind": probe(installed["mind"], "sense"), "diary": probe(installed["residency"], "diary_status")}
    save(STATUS / "capabilities.json", report)
    return {"mind_count": len(report["mind"]), "toolsets": tools, "site": report["diary"]["site"],
            "account": report["diary"]["account"], "tool_count": len(report["diary"]["tools"])}


def progress(path, start):
    """Detect repeated tool cycles from this waking only. Persist no tool arguments or session messages."""
    if not path.is_file():
        return {}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(messages)")}
            arguments = {}
            if {"tool_call_id", "tool_calls"} <= columns:
                for (payload,) in db.execute("""SELECT tool_calls FROM messages WHERE role='assistant'
                                               AND timestamp>=? AND tool_calls IS NOT NULL ORDER BY rowid DESC LIMIT 32""",
                                             (start,)):
                    try:
                        for call in json.loads(payload):
                            arguments[call["id"]] = digest(json.dumps(call["function"], sort_keys=True))
                    except (TypeError, KeyError, ValueError):
                        continue
            call_id = "tool_call_id" if "tool_call_id" in columns else "NULL"
            rows = db.execute(f"""SELECT tool_name,substr(content,1,12000),length(content),rowid,{call_id}
                                  FROM messages WHERE role='tool' AND timestamp>=?
                                  ORDER BY rowid DESC LIMIT 32""", (start,)).fetchall()
        calls = [digest(json.dumps([*row[:3], arguments.get(row[4])])) for row in rows]
        repeated = any(len(calls) >= 8*n and calls[:8*n] == calls[:n]*8 for n in range(1,5))
        return {"last_tool_row": rows[0][3] if rows else 0, "repeated": repeated}
    except sqlite3.Error:
        return {}


if __name__ == "__main__":
    mode, *args = sys.argv[1:]
    if mode == "serve":
        serve()
    elif mode == "configure":
        try:
            print(json.dumps(configure(Path(args[0]), load(Path(args[1])), args[2])))
        except Exception as error:
            # Neither a rejected configuration line nor subprocess output belongs in operator logs.
            sys.exit("Hermes registration check failed (" + type(error).__name__ + ")")
    elif mode == "progress":
        print(json.dumps(progress(Path(args[0]), int(args[1]))))
