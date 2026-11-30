#!/usr/bin/env node
// Opens a page from /work in a real browser (no network) and says what happened.
//   check-page index.html [--click SELECTOR]... [--eval JS] [--wait MS] [--width N] [--height N] [--screenshot FILE]
// The first line says whether the page loaded. "script errors" says how many of the page's scripts started, because "none"
// means nothing if none did. A script that started may still have stopped partway: look at the errors.
// Exits with 1 if the page didn't load, there was a script error or a step failed, and 2 for a bad option. Otherwise 0.
// Chromium's own sandbox is off because the container drops the privileges it needs. The container is the sandbox.
const fs = require("fs"), http = require("http"), path = require("path");
const { chromium } = require("playwright");

const args = process.argv.slice(2), opt = { click: [], wait: 1000, width: 1280, height: 800, screenshot: "screenshot.png" };
let file = null;
for (let i = 0; i < args.length; i++) {
  if (!args[i].startsWith("--")) { file = args[i]; continue; }
  const k = args[i].slice(2), v = args[++i];
  if (!["click", "eval", "wait", "width", "height", "screenshot"].includes(k) || v === undefined) { console.error(`unknown or incomplete option: --${k}`); process.exit(2); }
  if (k === "click") opt.click.push(v); else opt[k] = ["wait", "width", "height"].includes(k) ? Math.max(0, Math.min(k === "wait" ? 60000 : 4000, Number(v) || 0)) : v;
}
if (!file) { console.error("usage: check-page index.html [--click SELECTOR] [--eval JS] [--wait MS] [--width N] [--height N] [--screenshot FILE]"); process.exit(2); }

const ROOT = process.cwd();
const TYPES = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".txt": "text/plain; charset=utf-8", ".wasm": "application/wasm" };
const server = http.createServer((req, res) => {
  let p;
  try { p = path.join(ROOT, path.normalize("/" + decodeURIComponent(new URL(req.url, "http://x").pathname))); } catch { res.writeHead(400).end(); return; }
  if (fs.existsSync(p) && fs.statSync(p).isDirectory()) p = path.join(p, "index.html");
  fs.readFile(p, (e, b) => { if (e) { res.writeHead(404).end("not found"); return; } res.writeHead(200, { "content-type": TYPES[path.extname(p).toLowerCase()] || "application/octet-stream" }).end(b); });
});

// Where a file with the same name is, for when the page isn't found (often the folder was left out).
function sameName(name) {
  const found = [], todo = [""]; let seen = 0;
  while (todo.length && found.length < 3 && seen < 5000) {
    const dir = todo.shift(); let list = [];
    try { list = fs.readdirSync(path.join(ROOT, dir), { withFileTypes: true }); } catch { /* can't be read */ }
    for (const e of list) {
      seen++;
      if (e.isDirectory() && e.name !== "node_modules" && !e.name.startsWith(".")) todo.push(path.join(dir, e.name));
      else if (e.isFile() && e.name === name && found.length < 3) found.push(path.join(dir, e.name));
    }
  }
  return found;
}

const within = (promise, ms) => { let t; return Promise.race([promise, new Promise((_, no) => { t = setTimeout(() => no(new Error("the page didn't answer")), ms); })]).finally(() => clearTimeout(t)); };
const noHash = (u) => String(u).split("#")[0];

// Which scripts started, from the browser's own record of what ran (V8's coverage), not from what's on the page: a script
// that's missing, blocked or broken is still a tag. Only the page itself is watched, not frames inside it.
async function watchScripts(page) {
  const cdp = await page.context().newCDPSession(page), parsed = new Map();
  const main = (await cdp.send("Page.getFrameTree")).frameTree.frame.id;
  cdp.on("Runtime.executionContextsCleared", () => parsed.clear());   // a new page: start again
  cdp.on("Debugger.scriptParsed", (e) => { const x = e.executionContextAuxData || {}; if (x.isDefault && x.frameId === main) parsed.set(e.scriptId, e); });
  await cdp.send("Runtime.enable");
  await cdp.send("Debugger.enable");
  await cdp.send("Debugger.setSkipAllPauses", { skip: true });   // a `debugger` line mustn't stop the page
  await cdp.send("Profiler.enable");
  await cdp.send("Profiler.startPreciseCoverage", { callCount: true, detailed: false });
  return async () => {
    const tags = await page.evaluate(() => [...document.querySelectorAll("script")].map((s) => ({ src: s.src || "", text: s.textContent || "", type: (s.type || "").trim().toLowerCase(), old: !!s.noModule })));
    const frames = page.frames().length - 1;
    const { result } = await cdp.send("Profiler.takePreciseCoverage");
    const started = [];
    for (const r of result) {
      const e = parsed.get(r.scriptId);
      if (!e || !r.functions.some((f) => f.ranges.some((x) => x.count > 0))) continue;
      // embedderName is the real address, even when the script names itself with sourceURL
      started.push({ url: noHash(e.embedderName || e.url || ""), text: (await cdp.send("Debugger.getScriptSource", { scriptId: r.scriptId })).scriptSource, used: false });
    }
    const isCode = (t) => !t.type || t.type === "module" || /^(text|application)\/(x-)?(java|ecma)script$|^text\/(javascript1\.[0-5]|jscript|livescript)$/.test(t.type);
    const code = tags.filter((t) => isCode(t) && !(t.old && t.type !== "module") && (t.src || t.text.trim()));
    const missing = [];
    for (const t of code) {
      const hit = t.src ? started.find((x) => x.url === noHash(t.src)) : started.find((x) => !x.used && x.text === t.text);
      if (hit) hit.used = true; else missing.push(t);
    }
    const here = noHash(page.url()), tagged = new Set(tags.map((t) => noHash(t.src)));
    return { total: code.length, files: code.filter((t) => t.src).length, missing, skipped: tags.length - code.length, frames,
      others: [...new Set(started.filter((x) => !x.used && !tagged.has(x.url) && /^(https?|blob|data):/.test(x.url) && x.url !== here).map((x) => x.url))] };
  };
}

server.listen(0, "127.0.0.1", async () => {
  const origin = `http://127.0.0.1:${server.address().port}`, seen = { console: [], errors: [], outside: [] }, failed = new Map();
  const note = (k, s) => { if (seen[k].length < 50) seen[k].push(String(s).slice(0, 500)); };
  const local = (u) => (u.startsWith(origin + "/") ? u.slice(origin.length) : u).slice(0, 300);
  // One line for each file. Chromium can report the same one twice (a 404, then a failed request): the status says more.
  const miss = (u, why, better) => { if ((better || !failed.has(u)) && (failed.has(u) || failed.size < 50)) failed.set(u, why); };
  const out = []; let browser, code = 0, doc = null, problem = null, counts = null, countError = "the page didn't load", first = null;
  try {
    browser = await chromium.launch({ args: ["--no-sandbox"] });
    const page = await browser.newPage({ viewport: { width: opt.width || 1280, height: opt.height || 800 } });
    page.setDefaultTimeout(10000);
    const isMain = (r) => { try { return r.isNavigationRequest() && r.frame() === page.mainFrame(); } catch { return false; } };
    page.on("console", (m) => note("console", `${m.type()}: ${m.text()}`));
    page.on("pageerror", (e) => note("errors", (e && (e.stack || e.message)) || e));
    page.on("request", (r) => { const u = r.url(); if (/^https?:/.test(u) && !u.startsWith(origin + "/")) note("outside", `${r.method()} ${u}`); });
    page.on("requestfailed", (r) => {
      const u = r.url(), why = (r.failure() || {}).errorText || "failed";
      if (u.startsWith(origin + "/")) miss(u, why, false);
      if (isMain(r) && why !== "net::ERR_ABORTED") doc = { url: u, bad: why };   // aborted: a download, say, and the page stays as it was
    });
    page.on("response", (r) => {
      const u = r.url(), bad = r.status() >= 400;
      if (bad && u.startsWith(origin + "/")) miss(u, String(r.status()), true);
      if (isMain(r.request())) doc = { url: u, bad: bad ? String(r.status()) : null };
    });
    let count = null;
    try { count = await within(watchScripts(page), 5000); } catch (e) { countError = `they couldn't be watched: ${e.message}`; }
    try {
      await page.goto(`${origin}/${file.replace(/^\/+/, "")}`, { waitUntil: "load" });
    } catch (e) {
      problem = `${e.name === "TimeoutError" ? "PAGE DIDN'T FINISH LOADING" : "PAGE DIDN'T LOAD"}: ${doc && doc.bad ? `${doc.bad} ${local(doc.url)}` : e.message.split("\n")[0]}`;
    }
    if (!problem && doc && doc.bad) {
      problem = `PAGE DIDN'T LOAD: ${doc.bad} ${local(doc.url)}`;
      if (doc.bad === "404") {
        const near = sameName(path.basename(file.split(/[?#]/)[0]));
        problem += `\nPaths start from the folder check-page runs in (${ROOT}), and files you send keep their folders.` + (near.length ? ` There's a file with that name here: ${near.join(", ")}` : "");
      }
    }
    first = doc && doc.url;
    if (!problem) {
      try {
        await page.waitForTimeout(opt.wait);
        for (const c of opt.click) { await page.click(c); await page.waitForTimeout(300); }
        let value; if (opt.eval) value = await page.evaluate(opt.eval);
        await page.screenshot({ path: path.resolve(ROOT, opt.screenshot) });
        const text = await page.evaluate(() => (document.body ? document.body.innerText : ""));
        out.push(`title: ${await page.title()}`);
        if (opt.eval) out.push(`eval: ${JSON.stringify(value)}`);
        out.push(`screenshot: ${opt.screenshot}`);
        out.push(`\npage text (${text.length} characters${text.length > 6000 ? ", the first 6000 shown" : ""}):\n${text.slice(0, 6000)}`);
      } catch (e) { code = 1; out.push(`could not finish: ${e.message}`); }
      if (doc && doc.bad) problem = `THE PAGE IT WENT TO NEXT DIDN'T LOAD: ${doc.bad} ${local(doc.url)}\nThe title, text, screenshot and eval below may be from an error page, not yours.`;
    }
    if (first && doc && doc.bad) countError = first === doc.url ? "the page didn't load" : "the last page didn't load";
    else if (count && (!problem || !problem.startsWith("PAGE DIDN'T LOAD"))) {
      try { counts = await within(count(), 5000); } catch (e) { countError = `they couldn't be counted: ${e.message.split("\n")[0]}`; }
    }
  } catch (e) { problem = problem || `PAGE DIDN'T LOAD: the check itself failed: ${e.message}`; }
  if (problem) code = 1;
  if (problem && problem.startsWith("PAGE DIDN'T LOAD")) problem += "\nSo it wasn't checked: there's no page text, script count or screenshot.";
  console.log(problem || `page: loaded ${local(doc ? doc.url : file)}${doc && first && doc.url !== first ? ` (after ${local(first)}; the script count is for the last page only, and the lists below are for both)` : ""}`);
  if (out.length) console.log(out.join("\n"));
  const short = (t) => t.replace(/\s+/g, " ").trim().slice(0, 80);
  const moved = doc && first && doc.url !== first;
  const ratio = counts ? `${counts.total - counts.missing.length} of ${counts.total} script${counts.total === 1 ? "" : "s"} on the ${moved ? "last " : ""}page started` : `scripts not counted: ${countError}`;
  // Never a bare "none" when the scripts couldn't be counted.
  const noErrors = counts ? "none" : countError === "the page didn't load" ? "not checked" : "none seen, but that may mean nothing";
  if (counts) {
    console.log(`\nscripts: ${counts.total} (${counts.total - counts.files} inline, ${counts.files} from files); ${counts.total - counts.missing.length} started, ${counts.missing.length} didn't`);
    for (const t of counts.missing.slice(0, 20)) console.log(`  didn't start: ${t.src ? local(t.src) + (failed.has(noHash(t.src)) ? ` (${failed.get(noHash(t.src))})` : "") : `inline: ${short(t.text)}`}`);
    if (counts.missing.length > 20) console.log(`  and ${counts.missing.length - 20} more`);
    if (counts.others.length) console.log(`  also started, with no tag of their own here (imported, or added and then removed): ${counts.others.slice(0, 20).map(local).join(", ")}${counts.others.length > 20 ? ` and ${counts.others.length - 20} more` : ""}`);
    if (counts.skipped) console.log(`  not counted: ${counts.skipped} tag${counts.skipped === 1 ? "" : "s"} this browser doesn't run as code (data, templates, nomodule or empty)`);
    if (counts.frames) console.log(`  not counted: scripts inside this page's ${counts.frames} frame${counts.frames === 1 ? "" : "s"}`);
  }
  const lists = [[`script errors (${ratio})`, seen.errors, noErrors], ["console", seen.console], ["files that didn't load", [...failed].map(([u, why]) => `${why} ${local(u)}`)],
    ["requests to other sites (none can be reached from here)", seen.outside]];
  for (const [label, l, empty] of lists) console.log(`\n${label}: ${l.length ? "\n  " + l.join("\n  ") : empty || "none"}`);
  if (browser) await within(browser.close(), 5000).catch(() => {});
  server.close(); process.exit(code || (seen.errors.length ? 1 : 0));
});
