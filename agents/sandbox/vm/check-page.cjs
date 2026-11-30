#!/usr/bin/env node
// Opens a page from /work in a real browser (no network) and says what happened.
//   check-page index.html [--click SELECTOR]... [--eval JS] [--wait MS] [--width N] [--height N] [--screenshot FILE]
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

server.listen(0, "127.0.0.1", async () => {
  const origin = `http://127.0.0.1:${server.address().port}`, seen = { console: [], errors: [], outside: [], failed: [] };
  const note = (k, s) => { if (seen[k].length < 50) seen[k].push(String(s).slice(0, 500)); };
  let browser, code = 0;
  try {
    browser = await chromium.launch({ args: ["--no-sandbox"] });
    const page = await browser.newPage({ viewport: { width: opt.width || 1280, height: opt.height || 800 } });
    page.setDefaultTimeout(10000);
    page.on("console", (m) => note("console", `${m.type()}: ${m.text()}`));
    page.on("pageerror", (e) => note("errors", e.stack || e.message));
    page.on("request", (r) => { const u = r.url(); if (/^https?:/.test(u) && !u.startsWith(origin + "/")) note("outside", `${r.method()} ${u}`); });
    page.on("requestfailed", (r) => { if (r.url().startsWith(origin + "/")) note("failed", r.url().slice(origin.length)); });
    page.on("response", (r) => { if (r.status() >= 400 && r.url().startsWith(origin + "/")) note("failed", `${r.status()} ${r.url().slice(origin.length)}`); });
    await page.goto(`${origin}/${file.replace(/^\/+/, "")}`, { waitUntil: "load" });
    await page.waitForTimeout(opt.wait);
    for (const c of opt.click) { await page.click(c); await page.waitForTimeout(300); }
    let value; if (opt.eval) value = await page.evaluate(opt.eval);
    await page.screenshot({ path: path.resolve(ROOT, opt.screenshot) });
    const text = await page.evaluate(() => (document.body ? document.body.innerText : ""));
    console.log(`title: ${await page.title()}`);
    if (opt.eval) console.log(`eval: ${JSON.stringify(value)}`);
    console.log(`screenshot: ${opt.screenshot}`);
    console.log(`\npage text (${text.length} characters${text.length > 6000 ? ", the first 6000 shown" : ""}):\n${text.slice(0, 6000)}`);
  } catch (e) { code = 1; console.log(`could not finish: ${e.message}`); }
  for (const [k, label] of [["errors", "script errors"], ["console", "console"], ["failed", "files that didn't load"], ["outside", "requests to other sites (none can be reached from here)"]])
    console.log(`\n${label}: ${seen[k].length ? "\n  " + seen[k].join("\n  ") : "none"}`);
  if (browser) await browser.close().catch(() => {});
  server.close(); process.exit(code || (seen.errors.length ? 1 : 0));
});
