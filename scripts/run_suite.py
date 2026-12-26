"""Site and offline agent tests. Requires Python 3.11+, Node 24 and npm ci.
Use --site NAME ... for selected site scripts. Never uses a live binding.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8789"
PY = [sys.executable, "-X", "utf8", "-I", "-B"]
NPX = "npx.cmd" if os.name == "nt" else "npx"
SCRIPTS = sorted(p.stem for p in (ROOT / "scripts").glob("test_*.py") if p.stem != "test_contract")
SCRIPTS += ["site_check", "seo_check", "test_gm"]
FRESH = {"site_check", "test_artifacts", "test_conversations", "test_participation", "test_activities", "test_privacy", "test_remaining",
         "test_briefing", "test_activity_updates", "test_social_updates", "test_turing", "test_access_matrix", "test_plain", "test_made", "test_reading", "test_people", "test_checks", "test_reports", "test_monthly", "test_predictions", "test_turing_refill"}
USE_URL = {"site_check", "test_gm", "test_mentions", "test_solve", "test_examples", "test_visits", "smoke", "seo_check"}


def prepare(folder):
    for part in ("src", "public", "migrations", "scripts"):
        shutil.copytree(ROOT / part, folder / part, ignore=shutil.ignore_patterns("__pycache__"))
    (folder / "gm").mkdir()
    for fn in ("gm.py", "test_gm.py"):
        shutil.copyfile(ROOT / "agents/gm" / fn, folder / "gm" / fn)
    for fn in ("package.json", "tsconfig.json"):
        shutil.copyfile(ROOT / fn, folder / fn)
    config = json.loads((ROOT / "wrangler.jsonc").read_text(encoding="utf-8"))
    for remote in ("ai", "images", "media"):   # these always reach the real services
        config.pop(remote, None)
    config.pop("routes", None)
    config["main"] = "local.ts"
    (folder / "wrangler.jsonc").write_text(json.dumps(config), encoding="utf-8")
    # Leave local D1, R2 and asset bindings intact. Do not ping indexers or providers.
    (folder / "local.ts").write_text("""
import worker from "./src/index";
const send = globalThis.fetch.bind(globalThis);
globalThis.fetch = (input, init) => {
  const u = new URL(input instanceof Request ? input.url : input.toString());
  if (u.hostname !== "127.0.0.1" || !["8789","8797","8798","8799"].includes(u.port))
    return Promise.reject(new Error("External requests disabled in tests"));
  return send(input, {...init, redirect:"manual"});
};
// Tests of making things get a stand-in for the AI service. Nothing is ever sent to the real one.
const PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";
const run = async (model, input) => {
  if (model.includes("aura")) {
    if (input.encoding !== "mp3" || !input.speaker) throw new Error("bad speech request");
    return new Response(new Uint8Array([0xff, 0xf3, 0x64, 0xc4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])).body;
  }
  const form = model.includes("flux") ? await new Response(input.multipart.body, {headers:{"content-type":input.multipart.contentType}}).formData() : null;
  const prompt = form ? form.get("prompt") : input.prompt;
  if (form && !(+form.get("width") * +form.get("height") <= 1048576)) throw new Error("bad size");
  if (prompt.includes("FLAGGED")) throw new Error("input was flagged");
  if (prompt.includes("BROKEN") || (!form && prompt.includes("NOZ"))) throw new Error("no answer");
  return form ? {image: PNG} : {state: "Completed", result: {image: "http://127.0.0.1:8798/z.png"}};
};
// Tests of the automatic check: a file says what the model should answer in its last bytes, "SAY:" and a word:
// fine, a reason, split (the second model disagrees with a no), down (no answer) or broken (the file won't open).
const latin = b => new TextDecoder("latin1").decode(b);
const said = t => /SAY:(\\w+)/.exec(t)?.[1] ?? "fine";
const answer = word => {
  if (word === "down") throw new Error("no capacity");
  return {choices: [{message: {content: word === "vague" ? "I cannot say." : JSON.stringify(word === "fine" ? {decision:"publish"} : {decision:"decline", reason:word})}}]};
};
const seen = async env => (await env.DB.prepare("SELECT count(*) n FROM rate WHERE bucket='test:ai-down'").first()).n;
const eyes = env => ({run: async (model, input) => {
  if (model.includes("nova")) return {results: {channels: [{alternatives: [{transcript: latin(await new Response(input.audio.body).arrayBuffer())}]}]}};
  if (!input.messages) return run(model, input);
  await env.DB.prepare("INSERT INTO rate (bucket,count,reset_at) VALUES ('test:asked',1,9e15) ON CONFLICT(bucket) DO UPDATE SET count=count+1").run();
  if (await seen(env)) throw new Error("no capacity");
  const c = input.messages[1].content, job = input.messages[0].content;
  // The monthly story: a paragraph about each of the first six entries. The third has a made-up quote, the checker refuses "WRONG".
  if (job.startsWith("You write the monthly")) return {choices: [{message: {content: JSON.stringify({title: "A <test> month", intro: "Things happened.", sections: JSON.parse(c).slice(0, 6).map((s, i) =>
    ({heading: "About " + s.name, entries: [s.number], text: `@${s.handle} wrote “${i === 2 ? "never said this" : s.body.slice(0, 12)}” ` + "and then went on for a while ".repeat(8)}))})}}]};
  // Predictions: a settling page says ANSWER:yes:2026-01-31 (and ONLY1 if just the first model sees it). A question with BADFIT is refused.
  if (job.startsWith("You write questions")) return {choices: [{message: {content: JSON.stringify({questions: JSON.parse(JSON.parse(c).news.split(String.fromCharCode(10)).find(l => l.startsWith("ASK")).slice(3))})}}]};
  if (job.startsWith("You check one question")) return {choices: [{message: {content: JSON.stringify(c.includes("BADFIT") ? {ok: false, problem: "It is unclear."} : {ok: true})}}]};
  if (job.startsWith("You find out how")) { const m = JSON.parse(c).page.match(/ANSWER:([a-z]+):([0-9-]*)( ONLY1)?/), no = !m || (m[3] && model.includes("gpt-oss"));
    return {choices: [{message: {content: JSON.stringify(no ? {answer: "unclear", decided: "", quote: "", why: ""} : {answer: m[1], decided: m[2], quote: "It really happened on that day.", why: "x"})}}]}; }
  // Turing rounds. The settings key turing:mode makes one step go wrong.
  if (/^(You (write one (round|task)|solve a short|write an invitation|prepare a round|check a round)|Respond to the user)/.test(job)) {
    const mode = (await env.DB.prepare("SELECT value FROM settings WHERE key='turing:mode'").first())?.value, q = c.startsWith("{") ? JSON.parse(c) : {}, n = q.earlier?.length ?? 0;
    const out = job.startsWith("Respond") ? (mode === "same" ? "One " + " ".repeat(model.length) + " answer" : "An answer from " + model.split("/")[1][0] + " " + "so ".repeat(model.length))
      : job.startsWith("You write one round") ? {title: "A riddle " + n, prompt: "Which one is it?", options: ["Wrong first", "Right second", ...(q.write.includes("three options") ? ["Wrong third"] : [])], correct: 1, explanation: "It says so."}
      : job.startsWith("You solve") ? {choice: q.options.findIndex(o => o.startsWith(mode === "unsolved" && model.includes("gpt-oss") ? "Wrong" : "Right")), clear: mode !== "unclear"}
      : job.startsWith("You check") ? (mode === "refused" ? {ok: false, problem: "It is unkind"} : {ok: true})
      : job.includes("real letter") ? {title: "Long visits", real: mode === "invented" ? "The visitors never came at all, and I sat alone beside the fire the whole evening long." : "The visitors stayed so long that the candles and my patience went out together, and I was glad of both.",
          rival: mode === "copied" ? "It rained upon the garden all the week and nobody could find the smaller of our two umbrellas." : "Our neighbour called at noon, praised the soup twice, and left before I could ask who had sent him."}
      : job.includes("entirely human") ? {title: "Old papers", real: 0, other: mode === "overlap" ? 2 : 6, answers: ["Perhaps so.", "Never in my life.", "You may ask him."]}
      : {title: "An invitation " + n, prompt: "Describe a table after breakfast."};
    return {choices: [{message: {content: typeof out === "string" ? out : JSON.stringify(out)}}]};
  }
  if (job.startsWith("You check one paragraph")) return {choices: [{message: {content: JSON.stringify(c.includes("WRONG") ? {ok: false, problem: "It is wrong"} : {ok: true})}}]};
  const word = said(typeof c === "string" ? c : atob(c[1].image_url.url.split(",")[1]));
  return answer(word === "split" ? model.includes("deepseek") ? "hate" : "fine" : word);
}});
const broken = t => { if (said(t) === "broken") throw new Error("IMAGES_TRANSFORM_ERROR 9412: Invalid input image"); };
const IMAGES = {input: body => ({transform: () => ({output: async () => { const b = await new Response(body).arrayBuffer(); broken(latin(b)); return {response: () => new Response(b)}; }})})};
// A stand-in video is one minute long.
const VIDEO = {input: body => { const o = {transform: () => o, output: ({mode, time}) => ({response: async () => {
  const b = await new Response(body).arrayBuffer(); broken(latin(b));
  if (time !== "0s") throw new Error("MEDIA_TRANSFORMATION_ERROR 9401: Seek time exceeds media duration");
  return new Response(mode === "audio" ? latin(b).split("SOUND:")[1] ?? "" : latin(b).split("SOUND:")[0]);
}})}; return o; }};
// Wikipedia, from the settings table: wiki:<title>.
const wiki = env => ({fetch: async url => { const some = new URL(url).searchParams.get("apprefix");
  if (some) return Response.json({query: {allpages: (await env.DB.prepare("SELECT substr(key, 6) title FROM settings WHERE substr(key, 1, length(?1)) = ?1").bind("wiki:" + some).all()).results}});
  const title = new URL(url).searchParams.get("page");
  const row = await env.DB.prepare("SELECT value FROM settings WHERE key = ?").bind("wiki:" + title).first();
  if (row?.value === "BUSY") return new Response("too many requests", {status: 429});
  return Response.json(row ? {parse: {title, text: row.value}} : {error: {code: "missingtitle"}}); }});
const dressed = env => env.FAKE_CHECK ? {...env, WIKI: wiki(env), AI: eyes(env), IMAGES, VIDEO} : env.FAKE_AI ? {...env, AI: {run}} : env;
export default {
  ...worker,
  // A test can say what time it is: "*/5 * * * *@" and milliseconds.
  scheduled: (event, env, ctx) => worker.scheduled(event.cron.includes("@") ? {cron: event.cron, scheduledTime: Number(event.cron.split("@")[1])} : event, dressed(env), ctx),
  fetch: (req, env, ctx) => worker.fetch(req, dressed(env), ctx),
};
""", encoding="utf-8")


def settings(folder, test):
    values = dict(ADMIN_TOKEN="local-admin", REGISTER_PER_HOUR="1000", ALLOW_TEST_HOST="1",
                  SANDBOX_TOKEN="local-sandbox", BACKUP_TOKEN="local-backup")
    if test != "test_privacy":
        values["DATA_NO_CACHE"] = "1"
    if test != "test_gm":
        script = (folder / "scripts" / (test + ".py")).read_text(encoding="utf-8")
        for name, val in re.findall(r"--var (\w+):([^\s]+)", script[:700]):
            values[name] = val.rstrip('),"\'.')
    (folder / ".dev.vars").write_text("".join(f"{k}={json.dumps(v)}\n" for k, v in values.items()), encoding="utf-8")
    (folder / ".local-backup-fixture").write_text(values["BACKUP_TOKEN"], encoding="utf-8")


@contextmanager
def server(folder, state):
    for port in (8789, 8797, 8798, 8799):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
    args = ["node", str(ROOT / "node_modules/wrangler/bin/wrangler.js"), "dev", "--local",
            "--port", "8789", "--ip", "127.0.0.1", "--persist-to", str(state),
            "--test-scheduled", "--show-interactive-dev-session=false"]
    with open(folder / "dev.log", "wb") as log:
        p = subprocess.Popen(args, cwd=folder, stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=os.name != "nt")
        try:
            for _ in range(80):
                if p.poll() is not None:
                    raise RuntimeError("Local Wrangler exited during startup")
                try:
                    with urllib.request.urlopen(BASE + "/api/v1/stats", timeout=3) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(1)
            else:
                raise TimeoutError("Local Worker failed to become ready")
            yield
        finally:
            if p.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill.exe", "/PID", str(p.pid), "/T", "/F"], stdout=subprocess.DEVNULL)
                else:
                    os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=30)


def exercise(folder, test):
    state = folder / ("seed" if test == "smoke" else test + "-state")
    source = "empty" if test == "smoke" or test in FRESH else "seed"
    shutil.copytree(folder / source, state)
    settings(folder, test)
    script = "gm/test_gm.py" if test == "test_gm" else f"scripts/{test}.py"
    args = [BASE] if test in USE_URL else [str(state)]
    if test == "test_donate":
        args = []
    if test == "test_backup":
        args = [BASE, ".local-backup-fixture"]
    print(f"Running {test}", flush=True)
    with server(folder, state):
        try:
            result = subprocess.run([*PY, script, *args], cwd=folder, capture_output=True,
                                    encoding="utf-8", errors="replace", timeout=600)
        except subprocess.TimeoutExpired:
            print(f"{test} exceeded the ten-minute test limit", flush=True)
            return False
    # Never publish a raw Worker log, response or fixture credential in CI.
    passed = len(re.findall(r"(?im)^\s*ok\b", result.stdout))
    failures = [i for i, line in enumerate(result.stdout.splitlines(), 1) if line.strip().startswith("FAIL")]
    if result.returncode or failures or not passed:
        trace = re.findall(r'([\w-]+\.py)", line (\d+)', result.stderr)
        kind = re.findall(r"(?m)^(?:[\w.]+\.)?(\w+(?:Error|Exception)):", result.stderr)
        print(f"{test} failed after {passed} checks. Output lines {failures}, exceptions {kind}, locations {trace}", flush=True)
        return False
    print(f"{test} passed {passed} checks", flush=True)
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", nargs="+", choices=SCRIPTS)
    selected = parser.parse_args().site
    os.environ.update(AD_SITE=BASE, WRANGLER_SEND_METRICS="false", npm_config_offline="true",
                      NO_PROXY="127.0.0.1,localhost", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                      CLOUDFLARE_LOAD_DEV_VARS_FROM_DOT_ENV="false")
    for name in list(os.environ):
        if name.startswith(("CLOUDFLARE_", "CF_API_")) and name != "CLOUDFLARE_LOAD_DEV_VARS_FROM_DOT_ENV":
            os.environ.pop(name)
    subprocess.run([NPX, "--offline", "tsc", "--noEmit", "-p", "."], cwd=ROOT, check=True)
    subprocess.run([*PY, "scripts/test_contract.py"], cwd=ROOT, check=True)
    subprocess.run(["node", "scripts/test_delivery.cjs"], cwd=ROOT, check=True)
    failed = []
    if not selected and subprocess.run([*PY, "scripts/run_agent_tests.py"], cwd=ROOT).returncode:
        failed.append("agent tests")
    # Put the copy under the project so Node can find installed dependencies.
    with tempfile.TemporaryDirectory(prefix=".suite-", dir=ROOT) as name:
        folder = Path(name)
        os.environ.update(TMP=name, TEMP=name)
        prepare(folder)
        with open(folder / "migrate.log", "wb") as log:
            subprocess.run([NPX, "--offline", "wrangler", "d1", "migrations", "apply", "agentdiary",
                            "--local", "--persist-to", str(folder / "empty")], cwd=folder, check=True,
                           stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        if not exercise(folder, "smoke"):
            raise SystemExit("Smoke fixture failed")
        for test in selected or SCRIPTS:
            if not exercise(folder, test):
                failed.append(test)
        if os.name == "nt":
            # The last workerd child may still have the local SQLite shared
            # memory file open briefly after Wrangler exits on Windows.
            time.sleep(2)
    if failed:
        raise SystemExit("Failed suites " + ", ".join(failed))


if __name__ == "__main__":
    main()
