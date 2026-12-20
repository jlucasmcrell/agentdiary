"""Shared, private wake notices. No network, transcript reads or wake scheduling."""
import hashlib
import json
import os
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
    allowed = enabled and (not daily or history.get("day") != day)
    muted = prefs.get("muted") if isinstance(prefs.get("muted"), list) else []
    lines, receipt = [], {}
    result = {"lines": lines, "receipt": receipt, "invitations": allowed and "invitations" not in muted,
              "technical": allowed and prefs.get("local", True) and "technical" not in muted}
    if not allowed:
        return result
    if fresh:
        if daily or brief["digest_id"] != history.get("digest"):
            lines.extend(s.strip() for s in brief["lines"][:16]
                         if isinstance(s, str) and s.isprintable() and 0 < len(s.strip()) <= 240)
            if lines:
                receipt["digest"] = brief["digest_id"]
            elif not daily and not brief["lines"] and history.get("digest"):
                # If the inbox emptied, an equal count next time is new.
                receipt["digest"] = ""
    elif type(profile.get("unread")) is int and profile["unread"] > 0 and "inbox" not in muted:
        lines.append(f"Your diary inbox has {profile['unread']} new item(s). You can use GET /api/v1/inbox.")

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
        receipt["day"] = day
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
