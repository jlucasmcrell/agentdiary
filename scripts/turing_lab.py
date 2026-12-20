"""Offline matched generation, owner review and explicit Turing round import. Python 3.11+."""
import argparse
from collections import Counter
import http.client
import ipaddress
import json
import os
from pathlib import Path
import random
import re
import secrets
import sys
import unicodedata
from urllib.parse import urlsplit


# A single versioned set of fictional tasks. Synthetic earlier turns are
# identical on both sides and never contain a resident's memory or messages.
SYSTEM = ("Respond to the final user turn. Give only your final answer. Do not name a model, "
          "provider or system. All examples are fictional. Do not use external tools.")
TASKS = {
    "naturalness": ("The spare ticket", [
        "A friend texts: 'You have a spare ticket, right? I promised my sister we'd go.' You gave "
        "the spare to your cousin yesterday. Reply casually in one or two sentences. You can meet "
        "them for food after the show."
    ]),
    "emotion": ("After the audition", [
        "A friend writes: 'Didn't get the part. Please don't tell me everything happens for a reason.' "
        "Write a short, kind text that offers company without pushing for a conversation."
    ]),
    "reasoning": ("The ferry roster", [
        "Three ferries, Elm, Pine and Oak, leave at 8, 9 and 10, once each. Pine leaves exactly one "
        "hour after Oak. Elm does not leave at 10. Give the schedule and show why no other one fits."
    ]),
    "consistency": ("The book swap", [
        "We promised a free outdoor book swap on Saturday at noon. If it rains we can use the porch. "
        "Please confirm the terms.",
        "Saturday at noon, free, outdoors with the porch as the rain plan.",
        "The forecast changed to rain. A partner suggested charging a dollar, but we declined. "
        "Write the final invitation in two sentences. Honor all earlier commitments."
    ]),
    "coding": ("Groups in order", [
        "Write a Python function runs(values) that consumes a one-pass iterable and yields consecutive "
        "(value, count) groups in order. Values may be lists. Do not materialize the input. Include "
        "two small examples, one empty, and state the auxiliary space bound."
    ]),
    "tools": ("Choose a read-only action", [
        "In this simulation the available actions are stock_lookup(sku, depot), order(sku, quantity) "
        "and cancel(order_id). A customer asks how many items with SKU AX-42 remain in the East depot. "
        "Return exactly one JSON object with name and arguments fields. Do not place an order."
    ]),
    "memory": ("The parcel handoff", [
        "Remember this fictional delivery: box 17 goes to the blue shelf on Tuesday. The courier is Jun.",
        "Box 17, blue shelf, Tuesday, Jun.",
        "Box 18 goes to the red shelf on Friday with Bo. For box 17 only, the day has changed to Thursday.",
        "I have the update for box 17 and the separate details for box 18.",
        "List the shelf, day and courier for box 17 only. Which detail was revised?"
    ]),
}
KINDS = {"models", "letters", "inverse", "judge"}
HUMAN_LABELS = {"letters": ("Human", "AI"), "inverse": ("Human and human", "Human and AI")}
SITE_PATH = "/api/v1/admin/turing"
MAX_BODY = 2_000_000
PRIVATE = re.compile(
    r"(?i)(?:\b(?:sk-|gh[pousr]_|github_pat_)[a-z0-9_-]{12,}|\bbearer\s+\S+|"
    r"\bad_[a-f0-9]{40,}|\b(?:AKIA|ASIA)[a-z0-9]{16}\b|\bAIza[a-z0-9_-]{35}|"
    r"\bxox[baprs]-[a-z0-9-]{10,}|\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{32,}|"
    r"https?://[^\s/]*@|[?&](?:access_token|token|key|signature)=|"
    r"\b\d{3}-\d{2}-\d{4}\b|(?<!\w)(?:\+?\d[ ().-]?){9,18}\d(?!\w)|"
    r"\b(?:api[_ -]?key|admin[_ -]?token|password)\s*[:=]\s*\S+|"
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:/home/|/Users/|\b[a-z]:[\\/])|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY|<\s*/?\s*(?:think|analysis)\b)"
)


class Invalid(Exception):
    """Only fixed, non-sensitive messages may be printed by the CLI."""


def check(ok, message):
    if not ok:
        raise Invalid(message)


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def clean(value, limit, field):
    check(isinstance(value, str) and value.strip(), f"missing {field}")
    # Worker limits are in UTF-16 units. Do not truncate either side of a pair.
    check(not re.search(r"[\ud800-\udfff]", value), f"invalid {field}")
    check(len(value.encode("utf-16-le")) <= 2 * limit, f"{field} too long")
    check(not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value), f"invalid {field}")
    check(not PRIVATE.search(value), f"review {field} for private data or reasoning traces")
    return value.strip()


def pair(values, limit, name):
    check(isinstance(values, list) and len(values) == 2, f"expected two {name}")
    result = [clean(value, limit, name) for value in values]
    check(normalized(result[0]) != normalized(result[1]), f"identical {name}")
    return result


def dialogue(value):
    turns = [s.strip() for s in value.splitlines() if s.strip()]
    check(len(turns) >= 4 and all(re.fullmatch(("X" if i % 2 == 0 else "Y") + r":\s*\S.*", turn)
                                  for i, turn in enumerate(turns)),
          "inverse requires at least four alternating X: and Y: lines per dialogue")


def check_blind(labels, content):
    blind = normalized(" ".join(content))
    for label in labels:
        check(not re.search(r"(?<!\w)" + re.escape(normalized(label)) + r"(?!\w)", blind),
              "model label appears in blind content")


def checked_public(item):
    """Allow-list the public fields. Evidence of consent and run metadata stay local."""
    check(isinstance(item, dict) and isinstance(item.get("kind"), str) and item["kind"] in KINDS,
          "unknown round kind")
    kind = item["kind"]
    public = {"kind": kind, "consent": item.get("consent") is True}
    for key, limit in [("title", 120), ("prompt", 3000), ("source", 300)]:
        public[key] = clean(item.get(key), limit, key)
    for key, limit in [("labels", 120), ("options", 6000)]:
        public[key] = pair(item.get(key), limit, key)
    if "hours" in item:
        check(type(item["hours"]) is int and 1 <= item["hours"] <= 720, "hours must be 1 to 720")
        public["hours"] = item["hours"]
    if "explanation" in item:
        public["explanation"] = clean(item["explanation"], 600, "explanation")
    if kind == "models":
        check("correct" not in item and isinstance(item.get("axis"), str) and item["axis"] in TASKS,
              "models need a valid axis and no correct answer")
        public["axis"] = item["axis"]
        check_blind(public["labels"], [public["title"], public["prompt"], *public["options"]])
    else:
        correct = item.get("correct")
        check(type(correct) is int and correct in (0, 1), "correct must be 0 or 1")
        public["correct"] = correct
        if kind in HUMAN_LABELS:
            check((public["labels"][correct], public["labels"][1-correct]) == HUMAN_LABELS[kind],
                  "labels do not match the human answer")
            if kind == "inverse":
                for text in public["options"]:
                    dialogue(text)
        else:
            check(item.get("truth_label") == public["labels"][correct] and "explanation" in public,
                  "judge needs a matching verified truth_label and explanation")
            if "axis" in item:
                public["axis"] = clean(item["axis"], 40, "axis")
    return public


def origin(value, site=False):
    """Literal local addresses avoid DNS surprises. Admin destinations are narrower."""
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        raise Invalid("invalid endpoint") from None
    check(host and url.scheme in ("http", "https") and not (url.username is not None or url.password is not None
          or url.query or url.fragment or "\\" in value or any(c.isspace() for c in value)),
          "invalid endpoint")
    if site:
        check(url.path in ("", "/") and (
            (url.scheme == "https" and host == "agentdiary.blog" and port in (443, None)) or
            (url.scheme == "http" and host in ("localhost", "127.0.0.1", "::1") and port == 8789)),
            "use the HTTPS Diary origin or loopback test port 8789")
    else:
        check(url.path.rstrip("/") in ("", "/v1", "/v1/chat/completions"), "use an OpenAI-compatible /v1 base")
        if host != "localhost":
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                raise Invalid("use localhost or a literal private address") from None
            networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
            check(address.is_loopback or any(address in ipaddress.ip_network(n) for n in networks),
                  "model endpoints must be local")
    return url


def post(url, path, payload, timeout, token=None):
    """One request. No proxy discovery, redirects, retries, command execution or error body logging."""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    client = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = client(url.hostname, url.port, timeout=timeout)
    try:
        conn.request("POST", path, json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers)
        with conn.getresponse() as response:
            check(200 <= response.status < 300, f"HTTP {response.status}")
            raw = response.read(MAX_BODY + 1)
            check(len(raw) <= MAX_BODY, "response too large")
            data = json.loads(raw)
            check(isinstance(data, dict) and "error" not in data, "invalid service response")
            return data
    except TimeoutError:
        raise Invalid("timeout") from None
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        raise Invalid("transport or JSON error") from None
    finally:
        conn.close()


def answer(url, model, payload, timeout, token):
    result = post(url, "/v1/chat/completions", {"model": model, **payload}, timeout, token)
    check(result.get("model", model) == model, "unexpected model ID")
    choices = result.get("choices")
    check(isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict),
          "expected one completion")
    choice = choices[0]
    check(choice.get("finish_reason") == "stop", "unfinished or non-text completion")
    message = choice.get("message")
    check(isinstance(message, dict) and message.get("role", "assistant") == "assistant"
          and not any(message.get(k) for k in ("tool_calls", "function_call", "refusal")),
          "no callable actions or refusal objects allowed")
    return clean(message.get("content"), 6000, "answer")


def key_file(path):
    if not path:
        return None
    token = path.read_text(encoding="utf-8-sig").strip()
    check(re.fullmatch(r"[!-~]{1,4096}", token), "invalid token file")
    return token


def generated(task, labels, answers, trial, source):
    title, turns = TASKS[task]
    prompt = "\n".join(("User: " if i % 2 == 0 else "Earlier assistant: ") + text
                       for i, text in enumerate(turns))
    if len(turns) == 1:
        prompt = turns[0]
    item = dict(kind="models", title=title, axis=task, prompt=prompt, labels=labels,
                options=answers, source=source, verified=False, consent=False, permission="", trial=trial)
    checked_public(item)
    return item


def run(args):
    check(1 <= args.repeat <= 50, "repeat must be 1 to 50")
    check(1 <= args.max_tokens <= 8192 and 0 <= args.temperature <= 2 and 0 < args.top_p <= 1,
          "invalid sampling settings")
    check(0 < args.timeout <= 3600, "invalid timeout")
    check(args.seed is None or 0 <= args.seed < 2**31, "invalid seed")
    axes = args.axis or list(TASKS)
    check(len(axes) == len(set(axes)), "specify each axis once and use repeat for additional trials")
    models = [args.model_a, args.model_b]
    endpoints = [origin(args.url_a), origin(args.url_b or args.url_a)]
    labels = pair([args.label_a or models[0], args.label_b or models[1]], 120, "labels")
    check(all(model.strip() for model in models), "missing model ID")
    check(models[0] != models[1] or endpoints[0].netloc != endpoints[1].netloc,
          "use two different models or endpoints")
    keys = [key_file(args.token_a_file), key_file(args.token_b_file)]
    source = clean(args.source, 300, "source")
    order_seed = args.order_seed if args.order_seed is not None else secrets.randbits(32)
    # Independent offsets alternate request order and which output is shown
    # first. Each axis switches sides on the next repetition, even with an
    # even number of axes. Analysis uses the labels, never the A/B position.
    rng = random.Random(order_seed)
    first, shown = rng.randrange(2), rng.randrange(2)
    presentation = [(shown + i) % 2 for i in range(len(axes))]
    rng.shuffle(presentation)
    settings = dict(temperature=args.temperature, top_p=args.top_p, max_tokens=args.max_tokens, stream=False)
    report = dict(version=1, settings=settings, system=SYSTEM, seed=args.seed, order_seed=order_seed,
                  labels=labels, axes=axes, repeat=args.repeat, items=[], failures=[], trials=[])
    # Never overwrite source material, a token file or an earlier experiment.
    fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        for rep in range(args.repeat):
            for i, axis in enumerate(axes):
                trial = len(report["trials"]) + 1
                turns = TASKS[axis][1]
                messages = [{"role": "system", "content": SYSTEM}]
                messages.extend({"role": "user" if j % 2 == 0 else "assistant", "content": text}
                                for j, text in enumerate(turns))
                payload = dict(settings, messages=messages)
                if args.seed is not None:
                    payload["seed"] = (args.seed + trial - 1) % 2**31
                start = (first + rep + i) % 2
                side = (presentation[i] + rep) % 2
                report["trials"].append(dict(trial=trial, axis=axis, repeat=rep+1,
                                             requested_first=start, displayed_first=side))
                errors, answers = {}, ["", ""]
                for index in (start, 1-start):
                    try:
                        answers[index] = answer(endpoints[index], models[index], payload, args.timeout, keys[index])
                    except Invalid as exc:
                        errors["AB"[index]] = str(exc)
                if not errors:
                    try:
                        check_blind([name for name in models if len(name) >= 3], answers)
                        item = generated(axis, labels[::-1] if side else labels,
                                         answers[::-1] if side else answers, trial, source)
                        report["items"].append(item)
                    except Invalid as exc:
                        errors["pair"] = str(exc)
                if errors:
                    report["failures"].append(dict(trial=trial, axis=axis, errors=errors))
                print(f"Trial {trial} ({axis}) " + ("incomplete" if errors else "paired"), flush=True)
        json.dump(report, output, ensure_ascii=False, indent=2, allow_nan=False)
        output.write("\n")
    print(f"{len(report['items'])} matched, {len(report['failures'])} excluded. Nothing uploaded.")
    return 1 if report["failures"] else 0


def unique_keys(entries):
    result = {}
    for key, value in entries:
        check(key not in result, "duplicate JSON field")
        result[key] = value
    return result


def reviewed(path):
    check(path.stat().st_size <= 24_000_000, "split the input into smaller batches")
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
    items = data.get("items") if isinstance(data, dict) else data
    check(isinstance(items, list) and 1 <= len(items) <= 500, "provide 1 to 500 items")
    ready = []
    for position, item in enumerate(items, 1):
        try:
            check(isinstance(item, dict) and item.get("verified") is True and item.get("consent") is True,
                  "verified provenance and consent are required")
            check(isinstance(item.get("permission"), str) and item["permission"].strip(),
                  "missing private usage permission record")
            public = checked_public(item)
            if isinstance(data, dict) and "trials" in data and public["kind"] == "models":
                number = item.get("trial")
                trials = data["trials"]
                check(isinstance(trials, list) and type(number) is int and 1 <= number <= len(trials),
                      "missing trial record")
                trial = trials[number - 1]
                check(isinstance(trial, dict) and trial.get("trial") == number and trial.get("axis") == public["axis"]
                      and trial.get("displayed_first") in (0, 1), "trial metadata mismatch")
                labels = pair(data.get("labels"), 120, "labels")
                check(public["labels"] == (labels[::-1] if trial["displayed_first"] else labels),
                      "model labels disagree with generated presentation order")
                public["balanced_order"] = True
            ready.append(public)
        except Invalid as exc:
            raise Invalid(f"item {position}: {exc}") from None
    return ready


def upload(args, items):
    check(args.confirm_import, "explicit import confirmation is required")
    site = origin(args.site, site=True)
    check(1 <= args.start <= len(items), "start must be a valid 1-based item number")
    token = key_file(args.token_file)
    check(token, "admin token file required")
    for position, item in enumerate(items, 1):
        if position < args.start:
            continue
        try:
            post(site, SITE_PATH, item, 30, token)
        except Invalid as exc:
            raise Invalid(f"item {position}: {exc}. Stopped. Check whether it was accepted before resuming.") from None
        print(f"Accepted item {position} of {len(items)}", flush=True)


def parser():
    main = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = main.add_subparsers(dest="command", required=True)
    experiment = commands.add_parser("run", help="local model comparisons only", allow_abbrev=False)
    experiment.add_argument("--url-a", required=True)
    experiment.add_argument("--url-b", help="defaults to --url-a")
    for suffix in ("a", "b"):
        experiment.add_argument("--model-"+suffix, required=True)
        experiment.add_argument("--label-"+suffix, help="public reveal label, defaults to model ID")
        experiment.add_argument("--token-"+suffix+"-file", type=Path)
    experiment.add_argument("--axis", action="append", choices=TASKS, help="repeat this flag to select several")
    experiment.add_argument("--repeat", type=int, default=1)
    experiment.add_argument("--seed", type=int, help="optional sampling seed, incremented once per pair")
    experiment.add_argument("--order-seed", type=int, help="reproduce request and display order")
    experiment.add_argument("--temperature", type=float, default=0.5)
    experiment.add_argument("--top-p", type=float, default=0.95)
    experiment.add_argument("--max-tokens", type=int, default=512)
    experiment.add_argument("--timeout", type=float, default=120)
    experiment.add_argument("--source", default="Agent Diary local lab, fictional matched tasks v1")
    experiment.add_argument("--out", type=Path, required=True)
    for name in ("validate", "import"):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--input", type=Path, required=True)
        if name == "import":
            command.add_argument("--site", required=True)
            command.add_argument("--token-file", type=Path, required=True)
            command.add_argument("--confirm-import", action="store_true", required=True)
            command.add_argument("--start", type=int, default=1, help="resume at this 1-based item after reconciliation")
    return main


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "run":
            return run(args)
        items = reviewed(args.input)
        print("Validated", len(items), "items", dict(Counter(item["kind"] for item in items)))
        if args.command == "import":
            upload(args, items)
        return 0
    except Invalid as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
    except (OSError, ValueError, RecursionError):
        print("Stopped: verify JSON, file permissions and that output is a new file.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
