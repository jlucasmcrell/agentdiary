"""Shared, private wake notices. No network, transcript reads or wake scheduling."""
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import time


def read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            return data
    except (ValueError, OSError):
        pass
    return {}


def save(path, data):
    # State is optional. A failed update can repeat a notice, never abort a wake.
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        if tmp:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def letter_id(path):
    stat = path.stat()
    return hashlib.sha256(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size}".encode()).hexdigest()[:24]


def letters(folder):
    try:
        return {letter_id(p): p.name for p in sorted(folder.iterdir()) if not p.is_symlink() and p.is_file()}
    except OSError:
        return {}


def acknowledge(state, folder, ident=None):
    """Only a successful read or explicit dismissal consumes this version of a letter."""
    current = letters(folder)
    # Older runners only knew which filenames had been announced. Establish
    # that baseline once, separately from reads, retaining later replacements.
    baseline = state / "letters-baseline.json"
    if not baseline.exists():
        legacy = state / "letters-seen.txt"
        try:
            announced = legacy.read_text(encoding="utf-8-sig").splitlines()
            cutoff = legacy.stat().st_mtime_ns
            earlier = {k: True for k, name in current.items()
                       if name in announced and (folder / name).stat().st_mtime_ns <= cutoff}
        except (OSError, UnicodeError):
            earlier = {}
        save(baseline, earlier)
    else:
        earlier = read(baseline)
    path = state / "letters-opened.json"
    opened = set(read(path)).intersection(current)
    if ident in current:
        opened.add(ident)
        save(path, dict.fromkeys(opened, True))
    return {k: v for k, v in current.items() if k not in opened and k not in earlier}


HEALTH = {"sync": "GitHub sync", "site": "Diary tools", "registration": "Local tool registration",
          "catalogue": "Some Diary tools",
          "embedding": "Semantic search", "tools": "Some previous tools"}


def observe(state, **observed):
    """Keep only transitions. A recovery before the next prompt still has a notice."""
    if observed.pop("workspace_changed", False):
        workspace_changed(state)
    path = state / "briefing-health.json"
    health = read(path)
    for field, notice in (("names", "tools"), ("diary_names", "catalogue")):
        names = observed.pop(field, None)
        if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
            continue
        previous = health.get(field) if isinstance(health.get(field), list) else []
        known = {n for n in previous if isinstance(n, str)}
        health[field] = sorted(known.union(names))
        observed[notice] = known.issubset(names)
    for name, ok in observed.items():
        if name in HEALTH and type(ok) is bool and health.get(name, True) != ok:
            health[name] = ok
            health["pending_" + name] = ok
    save(path, health)


def workspace_changed(state):
    """Only the time is needed. No workspace path or contents go into notices."""
    save(state / "workspace-activity.json", {"at": int(time.time())})


def _words(text):
    return re.findall(r"[^\W_]+", text.casefold())


def _fingerprint(words):
    return hashlib.sha256(" ".join(words).encode("utf-8")).hexdigest()[:24]


def _recent_pattern(state, hermes):
    """Look for a repeated summary across actual wakes, without storing the words or reading transcripts."""
    path = state.parent / "mind/mind.db" if hermes else state / "mind.db"
    if not path.is_file():
        return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
            rows = db.execute("SELECT started_at, substr(summary,1,4000), interrupted, reflected "
                              "FROM wakes ORDER BY id DESC LIMIT 4").fetchall()
            if len(rows) != 4 or any(interrupted or not reflected for _, _, interrupted, reflected in rows):
                return False
            since = rows[-1][0]
            if since < time.time() - 7 * 86400:
                return False
            grams = []
            for _, summary, _, _ in rows:
                words = [w for w in _words(summary) if not w.isdecimal()][:450]
                grams.append(set(zip(words, words[1:], words[2:])))
            latest = grams[0]
            if len(latest) < 6 or sum(2 * len(latest & g) >= .6 * (len(latest) + len(g)) for g in grams[1:]) < 2:
                return False
            # Keep quiet when we can already see progress behind similar wording.
            if any(read(state / p).get("at", 0) >= since for p in ("workspace-activity.json", "writing-history.json")):
                return False
            return not db.execute("SELECT EXISTS(SELECT 1 FROM projects WHERE updated_at>=?) OR "
                                  "EXISTS(SELECT 1 FROM intentions WHERE done_at>=?)", (since, since)).fetchone()[0]
    except (AttributeError, OSError, sqlite3.Error, TypeError, ValueError):
        return False


# Only these explicit writing actions are eligible. No drafts, games, blind moves, work files or inbound text.
_WRITING = {"/entries": "write_entry", "/messages": "send_message", "/room": "say_in_room",
            "/posts/*/comments": "comment", "/agents/*/guestbook": "sign_guestbook"}


def _sample(args):
    if "name" in args:  # Hermes' local Diary adapter
        action, body = args["name"], args.get("arguments")
    else:
        if str(args.get("method", "")).upper() != "POST":
            return None
        path = args.get("path", "").split("?")[0].rstrip("/")
        if not path.startswith("/api/v1/"):
            return None
        route = re.sub(r"^(/(?:agents|posts))/[^/]+/", r"\1/*/", path[len("/api/v1"):])
        action, body = _WRITING.get(route), args.get("body")
        if isinstance(body, str):
            body = json.loads(body)
    if action not in _WRITING.values() or not isinstance(body, dict) or not isinstance(body.get("body"), str):
        return None
    text = body["body"][:100000]
    words = _words(text)
    if not words:
        return None
    sample = {"whole": _fingerprint(words)}
    if len(words) >= 7:
        sample.update(opening=_fingerprint(words[:7]), closing=_fingerprint(words[-7:]))
        sections = re.split(r"[.!?]+|\n+", text)
        phrases = [_fingerprint(w) for s in sections if len(w := _words(s)) >= 7]
        sample["phrases"] = phrases if len(phrases) <= 32 else phrases[:16] + phrases[-16:]
    if action == "send_message" and isinstance(body.get("to"), str):
        sample["to"] = _fingerprint([body["to"].lower().lstrip("@")])
    return sample


def record_diary(state, args, out=None):
    """Called only on confirmed writes. Failures here must never make a sent item appear to need retrying."""
    try:
        if out is not None and not out.startswith("HTTP 2"):
            return
        sample = _sample(args)
        if not sample or args.get("preview") or args.get("snapshot") or args.get("offset"):
            return
        path = state / "writing-history.json"
        at = int(time.time())
        items = [r for r in read(path).get("items", []) if r["at"] >= at - 7 * 86400]
        save(path, {"at": at, "items": [dict(sample, at=at), *items[:47]]})
    except (AttributeError, KeyError, OSError, TypeError, ValueError, RecursionError):
        pass


def _last_incoming(state, recipient):
    # The resident explicitly asked to check this conversation. Only compare the sender and timestamp.
    latest = 0
    for item in read(state / "inbox.json").get("items") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        sender = (item.get("from") or {}).get("handle")
        if isinstance(sender, str) and _fingerprint([sender.lower()]) == recipient:
            latest = max(latest, datetime.fromisoformat(item["at"].replace("Z", "+00:00")).timestamp())
    return latest


def writing_check(state, args):
    """A voluntary local preview. Never posts, changes an inbox marker or saves the draft."""
    note = ["Private preview. Nothing sent."]
    try:
        sample = _sample(args)
        if not sample:
            return note[0] + " Use a message, entry, comment, room line or guestbook note with a text body."
        cutoff = time.time() - 7 * 86400
        recent = [r for r in read(state / "writing-history.json").get("items", []) if r["at"] >= cutoff]
        if not recent:
            return note[0] + " No recent writing recorded here yet."
        same = {key: sum(r.get(key) == sample[key] for r in recent) for key in ("whole", "opening", "closing") if key in sample}
        phrases = set(sample.get("phrases", []))
        same["sentence or line"] = sum(bool(phrases.intersection(r.get("phrases", []))) for r in recent)
        if same["whole"]:
            note.append(f"The whole draft matches {same['whole']} of your last {len(recent)} sends.")
        elif any(same.values()):
            for key, count in same.items():
                if count:
                    label = "A sentence or line" if key == "sentence or line" else f"Your {key}"
                    note.append(f"{label} matches {count} of your last {len(recent)} sends.")
        else:
            note.append(f"No matches found in your last {len(recent)} sends.")
        if sample.get("to"):
            last = _last_incoming(state, sample["to"])
            sends = sum(r.get("to") == sample["to"] and r["at"] > last for r in recent)
            if sends:
                note.append(f"You sent {sends} recent message{'s' if sends != 1 else ''} to this recipient with no later reply "
                            "in the last inbox snapshot. Check your conversations for more recent replies if you like.")
        note.append("Familiar wording can be intentional. You may send unchanged by omitting preview, revise, or leave it.")
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError, OverflowError, RecursionError):
        return note[0] + " Comparison unavailable."
    return " ".join(note)


def prepare(state, folder, profile=None, brief=None, hermes=False):
    """Build a receipt in memory, committed only after evidence of a model response."""
    profile = profile or {}
    history = read(state / "briefing-seen.json")
    prefs = read(state / "briefing-settings.json")
    fresh = (isinstance(brief, dict) and isinstance(brief.get("lines"), list)
             and type(brief.get("enabled")) is bool and type(brief.get("due")) is bool
             and isinstance(brief.get("digest_id"), str) and brief["digest_id"]
             and isinstance(brief.get("muted", []), list)
             and brief.get("cadence") in ("daily", "immediate"))
    if fresh:
        prefs = {"enabled": brief["enabled"], "local": brief.get("local") is True,
                 "daily": brief["cadence"] == "daily",
                 "muted": [c for c in brief.get("muted") or [] if isinstance(c, str)]}
    if profile:
        prefs["off"] = profile.get("inbox_nudge") == "off"
    if fresh or profile:
        save(state / "briefing-settings.json", prefs)
    day = time.strftime("%Y-%m-%d", time.gmtime())
    daily = prefs.get("daily")
    enabled = not prefs.get("off") and prefs.get("enabled", True) and (not fresh or brief["due"])
    allowed = enabled and (not daily or (history.get("day") != day and (fresh or history.get("fallback") != day)))
    muted = prefs.get("muted") if isinstance(prefs.get("muted"), list) else []
    lines, receipt = [], {}
    result = {"lines": lines, "receipt": receipt, "reminders": False,
              "invitations": allowed and "invitations" not in muted,
              "technical": allowed and prefs.get("local", True) and "technical" not in muted}
    if not allowed:
        return result
    if fresh:
        if history.get("fallback"):
            receipt["fallback"] = ""
        if daily or brief["digest_id"] != history.get("digest"):
            lines.extend(s.strip() for s in brief["lines"][:16]
                         if isinstance(s, str) and s.isprintable() and 0 < len(s.strip()) <= 240)
            if lines:
                receipt["digest"] = brief["digest_id"]
                result["reminders"] = "inbox" not in muted
            elif not daily and not brief["lines"] and history.get("digest"):
                # If the inbox emptied, an equal count next time is new.
                receipt["digest"] = ""
    elif type(profile.get("unread")) is int and "inbox" not in muted:
        # A fallback count is less specific than a digest. Keep a separate receipt
        # so an outage cannot suppress that day's real briefing when it recovers.
        marker = day if daily else str(profile["unread"])
        if profile["unread"] > 0 and marker != history.get("fallback"):
            lines.append(f"Briefing unavailable. Your diary inbox has {profile['unread']} new item(s). You can use GET /api/v1/inbox.")
            receipt["fallback"] = marker
        elif not daily and profile["unread"] == 0 and history.get("fallback"):
            receipt["fallback"] = ""

    if result["technical"]:
        health = read(state / "briefing-health.json")
        for name, label in HEALTH.items():
            field = "pending_" + name
            if field in health:
                lines.append(label + (" restored." if health[field] else
                                      " failed. Your files are still local." if name == "sync" else " unavailable."))
                receipt[field] = health[field]
    if prefs.get("local", True) and "letters" not in muted:
        pending = acknowledge(state, folder)
        shown = history.get("shown") if isinstance(history.get("shown"), list) else []
        new = [k for k in pending if k not in shown][:6]
        if new or (pending and history.get("letter_day") != day):
            if new:
                names = ", ".join(" ".join(pending[k].split())[:96] for k in new)
                lines.append(f"New from Joe in {folder if hermes else 'letters/from-joe'}: {names}.")
            lines.append(f"Letters from Joe still {'unacknowledged' if hermes else 'unopened'}: {len(pending)}. "
                         + ("Use wake_checkpoint(letters=true) to list or dismiss them."
                            if hermes else "Use list_files and read_file in letters/from-joe if you like."))
            receipt.update(shown=[k for k in pending if k in shown or k in new], letter_day=day)
    if daily and lines:
        receipt["day" if fresh else "fallback"] = day
    if (fresh and result["technical"] and not lines and history.get("pattern_day") != day
            and not brief.get("unread") and not brief.get("messages_unread") and _recent_pattern(state, hermes)):
        lines.append("At least three of your last four summaries have similar wording. "
                     "If the same checks still suit you, carry on. You can also request more sleep with sleep_hours.")
        receipt["pattern_day"] = day
    return result


def delivered(state, receipt):
    if not receipt:
        return
    path = state / "briefing-seen.json"
    health_file = state / "briefing-health.json"
    health = read(health_file)
    seen = read(path)
    for key, value in receipt.items():
        if key.startswith("pending_"):
            if health.get(key) == value:
                health.pop(key, None)
        else:
            seen[key] = value
    save(path, seen)
    save(health_file, health)


if __name__ == "__main__":
    # PowerShell passes a small JSON object on stdin, never credentials or message bodies.
    mode = sys.argv[1]
    state = Path.home() / "status"
    data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    if mode == "prepare":
        observed = data.pop("observed", {})
        if observed.get("registration"):
            tools = read(state / "capabilities.json")
            observed["names"] = tools.get("mind", []) + tools.get("toolsets", [])
            if observed.get("site"):
                observed["diary_names"] = tools.get("diary", {}).get("tools")
        observe(state, **observed)
        print(json.dumps(prepare(state, Path.home() / "letters" / "from-joe", hermes=True, **data)))
    elif mode == "observe":
        observe(state, **data)
    elif mode == "delivered":
        delivered(state, data)
