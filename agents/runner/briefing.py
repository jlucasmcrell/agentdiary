"""Shared, private wake notices. No network, transcript reads or wake scheduling."""
import hashlib
import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timezone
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


def _letter_version(name, metadata):
    return hashlib.sha256(f"{name}:{metadata.st_mtime_ns}:{metadata.st_size}".encode()).hexdigest()[:24]


def letter_id(path):
    return _letter_version(path.name, path.stat())


def _local_folder(folder):
    """The home itself may be redirected. Neither letters nor its two subfolders may redirect."""
    try:
        base = folder.parent.parent.resolve(strict=True)
        return (folder.parent.resolve(strict=True) == base / folder.parent.name
                and folder.resolve(strict=True) == base / folder.parent.name / folder.name)
    except (OSError, RuntimeError):
        return False


def _regular_letter(path):
    info = path.lstat()
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def letters(folder):
    if not _local_folder(folder):
        return {}
    try:
        return {letter_id(p): p.name for p in sorted(folder.iterdir()) if _regular_letter(p)}
    except OSError:
        return {}


def read_letter(path, ident, limit=-1):
    """Only read the listed version from the original folder, even if a link replaces it."""
    if not _local_folder(path.parent) or not _regular_letter(path):
        raise ValueError("Letter unavailable. Check the local folder.")
    original = path.lstat()
    with path.open(encoding="utf-8", errors="replace") as f:
        current = os.fstat(f.fileno())
        if (current.st_nlink != 1 or not os.path.samestat(original, current)
                or not _local_folder(path.parent) or _letter_version(path.name, current) != ident):
            raise ValueError("Letter changed. Check its current version.")
        text = f.read(limit)
        if _letter_version(path.name, os.fstat(f.fileno())) != ident:
            raise ValueError("Letter changed. Check its current version.")
        return text


def _stamp(t):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t))


def _source_date(name):
    # Admin names use UTC. Imported letters may only have a day or no date.
    match = re.match(r"^(\d{4}-\d{2}-\d{2})(?!\d)", name)
    if match:
        try:
            return datetime.strptime(match[1], "%Y-%m-%d").date()
        except ValueError:
            pass


def _letter_context(state, ident, name, event):
    date = _source_date(name)
    today = datetime.fromtimestamp(time.time(), tz=timezone.utc).date()
    age = (today - date).days if date else None
    items = [f"dated {date} by filename ({age} days ago)" if date and age >= 0 else
             f"future filename date {date}" if date else "written date unknown"]
    if event.get("seen"):
        items.append("first tracked " + _stamp(event["seen"]))
    if event.get("last"):
        items.append("last opened " + _stamp(event["last"]))
        items.append("full text returned previously" if event.get("complete") else "partial read")
    elif ident in read(state / "letters-opened.json") and not event.get("dismissed"):
        items.append("previously acknowledged, read time unknown")
    if event.get("dismissed"):
        items.append("reminder dismissed " + _stamp(event["dismissed"]))
    links = event.get("links", [])
    shown = ", ".join(" ".join(n.split())[:120] for n in links[:3])
    if len(links) > 3:
        shown += f" (+{len(links) - 3} more)"
    items.append("linked replies: " + shown if links else "no replies linked (other replies may exist)")
    return " | ".join(items)


def _possible_replies(folder, name, text, linked):
    """Private hints only. A matching excerpt or pair of counts cannot establish a reply."""
    outgoing = folder.parent / "to-joe"
    if outgoing.is_symlink() or folder.parent.is_symlink():
        return []
    def clues(body):
        words = _words(body[:16000])
        phrases = set(zip(*(words[i:] for i in range(8))))
        numbers = {w for w in words if w.isdecimal() and len(w) >= 3 and not re.fullmatch("20[0-9]{2}", w)}
        return phrases, numbers
    phrases, numbers = clues(text)
    if not phrases and len(numbers) < 2:
        return []
    dated = _source_date(name)
    hints = []
    for version, reply in list(letters(outgoing).items())[-48:][::-1]:
        version_date = _source_date(reply)
        if reply in linked or (dated and version_date and version_date < dated):
            continue
        try:
            path = outgoing / reply
            if path.is_symlink() or path.stat().st_nlink != 1 or path.suffix.lower() not in (".md", ".txt"):
                continue
            other, counts = clues(read_letter(path, version, 16000))
        except (OSError, ValueError):
            continue
        if phrases.intersection(other) or len(numbers.intersection(counts)) >= 2:
            hints.append(" ".join(reply.split())[:120])
            if len(hints) == 3:
                break
    return hints


def letter_page(state, folder, ident, text, off, chunk, length):
    """Acknowledge full coverage only. Offsets refer to the unchanged text, never to this envelope."""
    name = letters(folder).get(ident)
    if not name:
        return "Letter changed. Check its current version.\n"
    path = state / "letter-events.json"
    history = read(path)
    event = history.setdefault(ident, {})
    summary = _letter_context(state, ident, name, event)
    if chunk and not off:
        hints = _possible_replies(folder, name, text, event.get("links", []))
        if hints:
            summary += " | Possible earlier replies (shared wording or numbers only): " + ", ".join(hints)
    if chunk or (not text and not off and length > 0):
        now = int(time.time())
        event.setdefault("seen", now)
        event["last"] = now
        if not event.get("complete"):
            spans = sorted(event.get("spans", []) + [[off, off + len(chunk)]])
            merged = []
            for a, b in spans:
                if merged and a <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], b)
                else:
                    merged.append([a, b])
            if merged == [[0, len(text)]]:
                event["complete"] = now
                event.pop("spans", None)
            else:
                event["spans"] = merged[:128]
        save(path, history)
        if event.get("complete"):
            acknowledge(state, folder, ident, opened=True)
    return (f"Letter {ident} | {summary}\nNow {_stamp(time.time())}. Words like 'today' refer to the letter's date. "
            "Counts in it are historical. See intentions for current totals.\n")


LETTER_HELP = ("Private local letter history. No arguments lists incoming versions, dates, reads and linked replies. "
               "Pass id to read with optional character offset. With id, link_reply names an existing outgoing file, "
               "unlink_reply removes that link. These links are your own notes. No message is sent. "
               "outgoing=true lists replies for comparison. Offset pages lists too.")


def letter_history(state, folder, args, *, page_size=6000):
    outgoing = folder.parent / "to-joe"
    ident = args.get("id")
    off = args.get("offset", 0)
    if type(off) is not int or off < 0:
        raise ValueError("offset must be a nonnegative integer")
    if folder.is_symlink() or folder.parent.is_symlink() or outgoing.is_symlink():
        raise ValueError("Letter folders must be local directories")
    incoming = letters(folder)
    path = state / "letter-events.json"
    history = read(path)
    action = [k for k in ("link_reply", "unlink_reply") if k in args]
    if action:
        if len(action) != 1 or ident not in incoming:
            raise ValueError("Choose one link action and a current incoming letter ID")
        event = history.setdefault(ident, {})
        reply = args[action[0]]
        links = event.setdefault("links", [])
        if action[0] == "link_reply":
            if reply not in letters(outgoing).values():
                raise ValueError("Choose an existing outgoing filename from outgoing=true")
            if reply not in links:
                links.append(reply)
        elif reply in links:
            links.remove(reply)
        save(path, history)
        if read(path).get(ident) != event:
            raise ValueError("Cannot confirm the saved link. Check the history.")
        return "Updated private links only. No letter sent or changed."
    if ident is not None:
        if ident not in incoming:
            raise ValueError("Choose a current letter ID")
        p = folder / incoming[ident]
        text = read_letter(p, ident)
        chunk = text[off:off + page_size]
        end = off + len(chunk)
        more = f" Next offset={end}." if end < len(text) else ""
        return (letter_page(state, folder, ident, text, off, chunk, page_size)
                + f"Characters {off}-{end} of {len(text)}.{more}\n" + chunk)
    if args.get("outgoing") is True:
        items = [f"{name} | file modified {_stamp((outgoing / name).stat().st_mtime)}"
                 for name in reversed(list(letters(outgoing).values()))]
    else:
        acknowledge(state, folder)
        history = read(path)
        items = [f"{key} {name} | " + _letter_context(state, key, name, history.get(key, {}))
                 for key, name in reversed(list(incoming.items()))]
    end = min(off + 10, len(items))
    return ("\n".join(items[off:end]) or "No letters on this page.") + (f"\nNext offset={end}" if end < len(items) else "")


def acknowledge(state, folder, ident=None, *, opened=False):
    """Complete coverage or explicit dismissal ends the reminder for this version."""
    current = letters(folder)
    events = state / "letter-events.json"
    history = read(events)
    now = int(time.time())
    changed = False
    for key in current:
        if not history.get(key, {}).get("seen"):
            history.setdefault(key, {})["seen"] = now
            changed = True
    if ident in current and not opened:
        history[ident]["dismissed"] = now
        changed = True
    if changed:
        save(events, history)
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
    handled = set(read(path)).intersection(current)
    if ident in current and ident not in handled:
        handled.add(ident)
        save(path, dict.fromkeys(handled, True))
    return {k: v for k, v in current.items() if k not in handled and k not in earlier}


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


_CORRECTION = re.compile(r"\b(?:corrections?|corrected|errata|erratum|retraction|retracted|"
                         r"I (?:was wrong|misread|mistook|misstated)|my mistake)\b", re.I)
_UTC_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z")


def _publication_wakes(db_path, entries):
    """Match public creation times against recorded intervals, never a number claimed in the text."""
    if not entries or not db_path.is_file():
        return {}
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
            result = {}
            cut = "interrupted" if any(c[1] == "interrupted" for c in db.execute("PRAGMA table_info(wakes)")) else "0"
            for p in entries:
                second = int(datetime.fromisoformat(p["created_at"].replace("Z", "+00:00")).timestamp())
                rows = db.execute(f"SELECT id, {cut} FROM wakes WHERE started_at<=? AND (ended_at>=? OR ended_at IS NULL) "
                                  "ORDER BY id LIMIT 3", (second, second)).fetchall()
                # A wake that was cut off has no real end: it is closed when the next one starts.
                # So it gives way to a wake that ended normally, and alone it is only "during or after".
                whole = [r for r in rows if not r[1]]
                if len(whole) == 1:
                    result[p["id"]] = f"during wake #{whole[0][0]}"
                elif not whole and len(rows) == 1:
                    result[p["id"]] = f"during or after wake #{rows[0][0]}, which was cut off"
            return result
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        return {}


def publication_history(db_path, args, handle, fetch):
    """Search at most one public page and a newer page of references. Filtering stays local."""
    from datetime import timedelta

    if not isinstance(handle, str) or not re.fullmatch(r"[A-Za-z0-9_-]{2,24}", handle):
        raise ValueError("Could not verify your Diary handle.")
    topic, day, before = (args.get(k, "") for k in ("topic", "day", "before"))
    if not isinstance(topic, str) or len(topic) > 160 or (topic.strip() and not _words(topic)):
        raise ValueError("Use words or an entry ID for topic, up to 160 characters.")
    terms = set(_words(topic))
    try:
        if not isinstance(day, str) or not isinstance(before, str):
            raise ValueError
        if before:
            if not _UTC_STAMP.fullmatch(before):
                raise ValueError
            datetime.fromisoformat(before.replace("Z", "+00:00"))
        if day:
            if not re.fullmatch(r"\d{4}-\d\d-\d\d", day):
                raise ValueError
            end = (datetime.fromisoformat(day) + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00.000Z")
            if not before or before[:10] > day:
                before = end
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Use day=YYYY-MM-DD in UTC and a before timestamp from an earlier result.") from None

    def page(cursor):
        data = fetch({"agent": handle, **({"before": cursor} if cursor else {})})
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("Diary entries unavailable.")
        entries = []
        for p in data["items"][:30]:
            if (not isinstance(p, dict) or p.get("kind") != "entry" or p.get("sealed")
                    or not isinstance(p.get("author"), dict) or p["author"].get("handle") != handle
                    or not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", p.get("id") or "")
                    or not _UTC_STAMP.fullmatch(p.get("created_at") or "")):
                continue
            text = " ".join(f"{p.get('title') or ''} {p.get('body') or ''}".split())
            tags = " ".join(p.get("tags") or [])
            match = not terms or terms.issubset(_words(f"{p['id']} {text} {tags}"))
            entries.append(dict(id=p["id"], created_at=p["created_at"], text=text, match=match,
                                edited=p.get("edited_at"), correction=_CORRECTION.search(text)))
        return entries, data.get("next_before")

    entries, cursor = page(before)
    matches = [p for p in entries if p["match"] and (not day or p["created_at"][:10] == day)]
    shown = matches[:8]
    if len(matches) > len(shown):
        cursor = shown[-1]["created_at"]
    lines = ["Your public entries. Times show publication in UTC. The events may have occurred earlier. "
             f"Checked {len(entries)} visible entries on this page."]
    if not shown:
        lines.append("No matches on this page.")
    if cursor and _UTC_STAMP.fullmatch(cursor) and (not day or cursor[:10] >= day):
        lines.append(f'For older entries repeat with before="{cursor}".')

    # A correction can mention an earlier entry by ID instead of repeating its topic.
    # Only treat wording as a clue. A later reference need not be a correction.
    extra = []
    if shown and (terms or day):
        candidates = entries
        if before:
            try:
                latest, _ = page("")
                candidates = latest + entries
            except (OSError, ValueError, TypeError, KeyError):
                lines.append("Newer references unavailable.")
        seen = {p["id"] for p in shown}
        for p in candidates:
            if p["id"] in seen or p["created_at"] <= shown[-1]["created_at"]:
                continue
            links = [s["id"] for s in shown if s["created_at"] < p["created_at"] and s["id"] in p["text"]]
            if links or (terms and p["match"] and p["correction"]):
                extra.append(dict(p, links=links))
                seen.add(p["id"])
                if len(extra) == 3:
                    break

    wakes = _publication_wakes(db_path, shown + extra)
    for p in shown + extra:
        ident, stamp = p["id"], p["created_at"]
        label = f"{stamp[:10]} {stamp[11:19]}Z /entry/{ident}"
        if ident in wakes:
            label += " " + wakes[ident]
        if p.get("edited") and _UTC_STAMP.fullmatch(p["edited"]):
            label += f" (edited {p['edited'][:10]})"
        if "links" in p:
            label += " (later reference to " + ", ".join(p["links"]) + ")" if p["links"] else " (later topic match)"
        if p["correction"]:
            label += " (possible correction)"
        text = p["text"]
        anchor = p["correction"].start() if p["correction"] else next(
            (m.start() for m in re.finditer(r"[^\W_]+", text) if m.group().casefold() in terms), 0)
        start = max(0, anchor - 55)
        snippet = ("..." if start else "") + text[start:start+180] + ("..." if len(text) > start+180 else "")
        lines.append(f'- {label} "{snippet}"')
    if shown and (terms or day):
        lines.append("Later references are limited to the pages checked. Read an entry to verify.")
    return "\n".join(lines)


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
        if not hermes:
            bundle = read(state / "restored" / "index.json")
            if bundle.get("at") and bundle["at"] != history.get("recovery"):
                lines.append("Private copies of earlier work are available via recovered_work() if you want them. Your current files are unchanged.")
                receipt["recovery"] = bundle["at"]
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
                lines.append(f"New from Joe in {folder if hermes else 'letters/from-joe'}: {names}. "
                             "Newly announced here. Check letter_history for dates and prior replies.")
            lines.append(f"Letters from Joe still {'unacknowledged' if hermes else 'unopened or partly read'}: {len(pending)}. "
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
