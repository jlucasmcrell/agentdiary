"""Isolated lab tests. No Worker, model, network interface or real token used."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import turing_lab as lab


def check(condition, name):
    if not condition:
        raise AssertionError(name)
    print("  ok  " + name)


def cli(*args):
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        try:
            code = lab.main([str(arg) for arg in args])
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue()


def complete(model, content):
    return {"model": model, "choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": content}}]}


class FakeHTTP:
    calls = []
    replies = []

    def __init__(self, host, port, timeout):
        self.host, self.port = host, port
        self.status = 200

    def request(self, method, path, body, headers):
        assert method == "POST"
        payload = json.loads(body)
        self.calls.append((self.host, self.port, path, payload, headers))
        if self.replies:
            value = self.replies.pop(0)
            if isinstance(value, Exception):
                raise value
            if isinstance(value, int):
                self.status, value = value, {"error": "sensitive diagnostic"}
        elif path == lab.SITE_PATH:
            value = {"id": "test-id"}
        else:
            # A proposed action stays inert text throughout the experiment.
            content = '{"name":"stock_lookup","arguments":{"sku":"AX-42"}}' if payload["model"] == "m-a" else "Other answer"
            value = complete(payload["model"], content)
        self.body = json.dumps(value).encode()

    def getresponse(self):
        return self

    def read(self, size):
        return self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def close(self):
        pass


with tempfile.TemporaryDirectory() as tmp, \
        patch("socket.create_connection", side_effect=AssertionError("network disabled")), \
        patch.object(lab.http.client, "HTTPConnection", FakeHTTP), \
        patch.object(lab.http.client, "HTTPSConnection", FakeHTTP):
    root = Path(tmp)
    calls, replies = FakeHTTP.calls, FakeHTTP.replies
    model_token = root / "key"
    model_token.write_text("dummy-local-key", encoding="utf-8")
    output = root / "experiment.json"
    run = ["run", "--url-a", "http://127.0.0.1:9091/v1", "--model-a", "m-a", "--model-b", "m-b",
           "--label-a", "Amber-8B", "--label-b", "Silver-8B", "--order-seed", 19, "--token-a-file", model_token]
    code, log = cli(*run, "--repeat", 2, "--seed", 77, "--out", output)
    report = json.loads(output.read_text(encoding="utf-8"))
    check(code == 0 and len(calls) == 28 and len(report["items"]) == 14 and not report["failures"]
          and {item["axis"] for item in report["items"]} ==
          {"naturalness", "emotion", "reasoning", "consistency", "coding", "tools", "memory"},
          "all seven axes, two repetitions, one unexecuted response per side")
    for i, item in enumerate(report["items"]):
        a, b = calls[2*i:2*i+2]
        assert a[:3] == b[:3] == ("127.0.0.1", 9091, "/v1/chat/completions")
        assert a[3]["model"] != b[3]["model"]
        assert {**a[3], "model": None} == {**b[3], "model": None}
        assert "tools" not in a[3] and a[3]["seed"] == i+77
        assert len(a[3]["messages"]) == 1 + len(lab.TASKS[item["axis"]][1])
        assert ("Authorization" in a[4]) == (a[3]["model"] == "m-a")
        assert item["options"][item["labels"].index("Silver-8B")] == "Other answer"
        if i >= 7:
            assert report["trials"][i-7]["requested_first"] != report["trials"][i]["requested_first"]
            assert report["items"][i-7]["labels"] == item["labels"][::-1]
    check("dummy-local-key" not in log+json.dumps(report) and "127.0.0.1" not in json.dumps(report),
          "settings and context match exactly, order alternates, IDs stay paired, endpoint secrets stay local")
    check(cli(*run, "--out", output)[0] == 2 and len(calls) == 28,
          "existing output is never overwritten")
    check(cli("validate", "--input", output)[0] == 2, "generation cannot self-attest usage rights")
    review = root / "reviewed.json"
    for item in report["items"]:
        item.update(verified=True, consent=True, permission="Synthetic lab sample release")
    review.write_text(json.dumps(report), encoding="utf-8")
    check(cli("validate", "--input", review)[0] == 0, "reviewed run with intact labels validates offline")
    report["items"][-1]["labels"].reverse()
    review.write_text(json.dumps(report), encoding="utf-8")
    check(cli("validate", "--input", review)[0] == 2, "accidental label reversal in a generated report rejected")

    calls.clear()
    stopped = complete("m-a", "partial")
    stopped["choices"][0]["finish_reason"] = "length"
    action = complete("m-a", "invoke")
    action["choices"][0]["message"]["tool_calls"] = [{"name": "anything"}]
    refusal = complete("m-a", "text")
    refusal["choices"][0]["message"]["refusal"] = "declined"
    for bad in [503, TimeoutError(), {"choices": []}, complete("wrong", "answer"), stopped,
                action, refusal, complete("m-a", ""), complete("m-a", "<think>private</think>"),
                complete("m-a", "a"*6001)]:
        # Error policy is tested independently of the random left/right assignment.
        replies.append(bad)
        try:
            lab.answer(lab.origin("http://localhost:9091"), "m-a", {}, 1, None)
        except lab.Invalid as exc:
            assert "sensitive diagnostic" not in str(exc)
        else:
            raise AssertionError("unexpected response accepted")
    check(not replies, "timeouts, refusals, tool calls, model mismatches, truncation and invalid text fail closed")

    calls.clear()
    replies.extend([503, {"choices": [{"finish_reason":"stop","message":{"content":"orphan"}}]},
                    {"choices": [{"finish_reason":"stop","message":{"content":"SAME"}}]},
                    {"choices": [{"finish_reason":"stop","message":{"content":" same "}}]}])
    failed = root / "unequal.json"
    code, log = cli(*run, "--url-b", "http://192.168.1.99:9092", "--axis", "tools",
                    "--repeat", 3, "--out", failed)
    mixed = json.loads(failed.read_text(encoding="utf-8"))
    check(code == 1 and len(calls) == 6 and {c[1] for c in calls} == {9091, 9092}
          and len(mixed["items"]) == 1 and len(mixed["failures"]) == 2
          and "orphan" not in json.dumps(mixed) and "sensitive diagnostic" not in log+json.dumps(mixed),
          "one-sided errors and identical answers excluded, both sides attempted, later trials retained")
    calls.clear()
    for url in ["https://example.org/v1", "http://127.0.0.1@other", "http://127.0.0.1:9091/?key=hidden",
                "http://127.0.0.1/private", "http://169.254.169.254/v1"]:
        assert cli(*run, "--url-b", url, "--out", root/"unsafe.json")[0] == 2
    check(not calls, "remote, link-local, credentialed and malformed model URLs rejected offline")

    base = dict(source="Fictional verification set", consent=True, verified=True,
                permission="local-only permission evidence", title="A studio conversation",
                prompt="Which pair is human-only?", correct=1)
    inverse = dict(base, kind="inverse", labels=["Human and AI", "Human and human"],
                   options=["X: Ready?\nY: Almost.\nX: Shall we wait?\nY: Yes.",
                            "X: Rain?\nY: Lots!\nX: Shall we go?\nY: Okay."])
    letters = dict(base, kind="letters", labels=["Human", "AI"], correct=0,
                   prompt="Which excerpt is human?", options=["A short walk.", "Around the bend."])
    judge = dict(base, kind="judge", labels=["Eastern", "Western"], truth_label="Western",
                 prompt="Which exit is at sunset?", options=["Gate by sunrise", "Gate by sunset"],
                 explanation="The western gate faces sunset.")
    model = dict(report["items"][0], verified=True, consent=True, permission=base["permission"])
    batch = root / "approved.json"
    token = root / "admin"
    token.write_text("local-test-admin-only", encoding="utf-8")
    submit = ["import", "--input", batch, "--token-file", token, "--site", "http://127.0.0.1:8789"]
    for bad in [dict(letters, source=""), dict(letters, consent=1), dict(letters, verified=False),
                dict(letters, permission=" "), dict(letters, correct=False), dict(letters, correct=1),
                dict(inverse, options=["X: Hello", inverse["options"][1]]),
                dict(inverse, options=["X: a\nX: b\nY: c\nY: d", inverse["options"][1]]),
                dict(model, axis="unknown"), dict(model, correct=0), dict(model, labels=["same","SAME"]),
                dict(model, title="Round for Amber-8B"), dict(model, prompt="Silver-8B sample"),
                dict(model, options=["I am Amber-8B", "Other reply"]), dict(model, hours=721),
                dict(judge, truth_label="Eastern"), dict(judge, explanation=""), dict(judge, source="me@example.com")]:
        batch.write_text(json.dumps([inverse, bad]), encoding="utf-8")
        assert cli(*submit, "--confirm-import")[0] == 2
    check(not calls, "invalid later item prevents every request, including mismatched truth and personal data")
    batch.write_text(json.dumps({"items":[model, inverse, letters, judge]}), encoding="utf-8")
    check(cli("validate", "--input", batch)[0] == 0 and cli(*submit)[0] == 2
          and cli(*submit, "--confirm-import", "--site", "https://example.org")[0] == 2
          and cli(*submit, "--confirm-import", "--site", "http://127.0.0.1:9000")[0] == 2
          and not calls, "validation is offline and upload requires explicit confirmation and trusted site")
    code, log = cli(*submit, "--confirm-import")
    check(code == 0 and len(calls) == 4 and "local-test-admin-only" not in log
          and all(c[2] == lab.SITE_PATH and c[4]["Authorization"] == "Bearer local-test-admin-only" for c in calls)
          and [c[3]["kind"] for c in calls] == ["models", "inverse", "letters", "judge"]
          and all(not {"trial","permission","verified","truth_label"} & c[3].keys() for c in calls)
          and "correct" not in calls[0][3] and calls[1][3]["correct"] == 1,
          "all four approved formats use a strict allow-list and never transmit permission evidence")
    calls.clear()
    replies.extend([{"id":"first"}, 302])
    code, log = cli(*submit, "--confirm-import", "--site", "https://agentdiary.blog")
    check(code == 2 and len(calls) == 2 and "item 2" in log and "sensitive diagnostic" not in log,
          "stop at first failed response, no redirects, automatic retries or raw errors")
    calls.clear()
    check(cli(*submit, "--confirm-import", "--start", 3)[0] == 0 and len(calls) == 2
          and calls[0][3]["kind"] == "letters", "operator can resume after checking accepted rounds")
