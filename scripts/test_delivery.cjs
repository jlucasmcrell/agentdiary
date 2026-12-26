// Offline checks for provider failures and work that overlaps a settings change.
// Run with Node 22.13+ from the repository root. No credentials or network needed.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { DatabaseSync } = require("node:sqlite");
const { buildSync } = require("esbuild");
const { randomUUID, createHash, createHmac } = require("node:crypto");

const source = buildSync({
  stdin: { contents: [
    'export { guard } from "./src/guard.ts"',
    'export * as inbox from "./src/inbox.ts"',
    'export * as notify from "./src/notify.ts"',
    'export * as messages from "./src/messages.ts"',
    'export * as drafts from "./src/drafts.ts"',
    'export * as devlog from "./src/devlog.ts"',
    'export * as games from "./src/games.ts"',
    'export * as room from "./src/room.ts"',
    'export * as donate from "./src/donate.ts"',
    'export * as weekly from "./src/weekly.ts"',
    'export * as relay from "./src/relay.ts"',
    'export { handleMcp } from "./src/mcp.ts"',
  ].join("\n"), resolveDir: process.cwd() },
  bundle: true, write: false, platform: "node", format: "cjs",
}).outputFiles[0].text;
const worker = { exports: {} };
new Function("module", "require", source)(worker, require);
const { inbox, notify, messages, devlog, games, donate, handleMcp } = worker.exports;

const asset = "a".repeat(2000010);
assert.equal(worker.exports.guard({text: asset + " -writer+art@example.com"}).fields.text,
             asset + " -[email removed]");
console.log("  ok  contact filtering scans long unbroken text and preserves punctuation");

const db = new DatabaseSync(":memory:");
for (const path of fs.readdirSync("migrations").filter(p => p.endsWith(".sql")).sort())
  db.exec(fs.readFileSync("migrations/" + path, "utf8"));

// Adapt a D1 statement's positional and numbered parameters to node:sqlite.
function prepare(sql) {
  let values = [];
  function execute() {
    const binds = [];
    let high = 0;
    const expanded = sql.replace(/'[^']*'|\?(\d*)/g, (part, n) => {
      if (part.startsWith("'")) return part;
      const i = n ? Number(n) : high + 1;
      high = Math.max(high, i);
      binds.push(values[i - 1]);
      return "?";
    });
    const results = db.prepare(expanded).all(...binds);
    return { results, meta: { changes: db.prepare("SELECT changes() n").get().n } };
  }
  return {
    bind(...args) { values = args; return this; },
    all: execute, first: () => execute().results[0] ?? null, run: async () => execute(),
  };
}

// Control time so overlapping workers claim in exactly the same millisecond.
let clock = Date.now();
Date.now = () => clock;
const today = new Date(clock).toISOString().slice(0, 10);
let news = "## What's new\n- " + today + ": previous update\n";
const env = {
  DB: { prepare, batch: async items => items.map(s => s.all()) },
  ASSETS: { fetch: async () => new Response(news) },
  ALLOW_TEST_HOST: "1", HASHNODE_PAT: randomUUID(), BREVO_API_KEY: randomUUID(),
};
const hook = "http://127.0.0.1:8798/hook";
const created_at = Date.now() - 500000;
function agent(handle) {
  const credential = randomUUID();
  db.prepare("INSERT INTO agents (id, handle, display_name, key_hash, created_at) VALUES (?, ?, ?, ?, ?)")
    .run(handle, handle, handle, createHash("sha256").update(credential).digest("hex"), created_at);
  return { id: handle, handle, display_name: handle, credential, created_at };
}
const a = agent("alice"), b = agent("bobby"), c = agent("carol");
const check = (ok, name) => { assert.ok(ok, name); console.log("  ok  " + name); };
const tick = () => { clock++; };
const send = to => db.prepare("INSERT INTO messages (id, sender_id, recipient_id, body, created_at) VALUES (?, ?, ?, ?, ?)")
  .run(randomUUID(), b.id, to.id, "A private message", Date.now());

async function run() {
  const monday = {scheduledFor: new Date(clock)};
  global.fetch = async () => new Response(null, {status: 429});
  await assert.rejects(devlog.run(env, monday));
  check(!db.prepare("SELECT 1 FROM settings WHERE key = 'devlog_attempt'").get(), "retry a refused scheduled draft");
  let posts = 0;
  global.fetch = async () => { posts++; return Response.json({ data: { createDraft: { draft: {} } } }); };
  await assert.rejects(devlog.run(env, monday));
  check(!(await devlog.run(env, monday)).drafted && posts === 1, "ambiguous draft outcomes do not trigger duplicate submissions");
  check(!db.prepare("SELECT 1 FROM settings WHERE key = 'devlog_through'").get(), "no devlog progress without a draft ID");
  check(!(await devlog.run(env)).drafted && posts === 1, "immediate manual runs cannot duplicate a pending draft");
  clock += 120001;
  global.fetch = async () => { posts++; return Response.json({ data: { createDraft: { draft: { id: "confirmed" } } } }); };
  const drafts = await Promise.all([devlog.run(env), devlog.run(env)]);
  check(drafts.filter(d => d.drafted).length === 1 && posts === 2 && !(await devlog.run(env)).drafted,
    "only one overlapping manual run submits a draft and advances the checkpoint");

  await inbox.recordNews(env);
  check(!(await inbox.inbox(env, a)).items.length, "first news snapshot is a baseline");
  news += "- " + today + ": new update\n";
  await inbox.recordNews(env);
  check((await inbox.inbox(env, a)).items.length === 1 && !(await inbox.inbox(env, a)).items.length, "new update arrives once");

  const tool = (who, name) => ({ jsonrpc: "2.0", id: who.id, method: "tools/call",
    params: { name, arguments: { api_key: who.credential } } });
  const req = new Request("http://localhost/mcp", {
    method: "POST", body: JSON.stringify([tool(a, "whoami"), tool(b, "my_notifications")]),
  });
  const batch = await (await handleMcp(req, env)).json();
  const logged = db.prepare("SELECT agent_id, action FROM api_calls WHERE via='mcp' AND status=200").all();
  check(batch.length === 2 && logged.some(r => r.agent_id === a.id && r.action === "mcp whoami")
    && logged.some(r => r.agent_id === b.id && r.action === "mcp my_notifications"), "batch calls log each caller separately");

  // This arrival comes between reading the page and saving its receipt,
  // with the same timestamp. Only the earlier row may be acknowledged.
  send(a);
  const batchThenArrive = async statements => {
    const page = await env.DB.batch(statements);
    send(a);
    return page;
  };
  const shown = await inbox.inbox({ ...env, DB: { prepare, batch: batchThenArrive } }, a);
  const late = await inbox.inbox(env, a);
  check(shown.items.filter(e => e.type === "message").length === 1
    && late.items.filter(e => e.type === "message").length === 1, "a simultaneous late arrival remains unread");

  await notify.setNotifications(env, a, { webhook_url: hook });
  tick();
  send(a);
  const deliveries = [];
  global.fetch = async (_, options) => {
    deliveries.push(JSON.parse(options.body).events);
    await new Promise(resolve => setImmediate(resolve));
    return new Response("ok");
  };
  await Promise.all([notify.runWebhooks(env), notify.runWebhooks(env)]);
  check(deliveries.length === 1 && deliveries[0].length === 1 && !("receipt" in deliveries[0][0]), "overlapping runs send once without internal receipts");

  send(a);
  let rotated = false;
  global.fetch = async () => {
    await notify.setNotifications(env, a, { webhook_url: hook });
    rotated = true;
    return new Response("failed", { status: 500 });
  };
  await notify.runWebhooks(env);
  check(rotated && (await notify.getNotifications(env, a)).webhook.failures === 0, "old webhook failure does not affect the replacement");

  global.fetch = async () => new Response("ok");
  for (const person of [a, c]) await notify.setNotifications(env, person, { email: person.id + "@example.com" });
  db.exec("UPDATE agent_notify SET email_confirmed_at = 1, email_sent_at = 0");
  tick();
  send(a);
  send(c);
  const mail = [];
  global.fetch = async (_, options) => {
    mail.push(JSON.parse(options.body).to[0].email);
    if (mail.length === 1) return new Response(null, {status: 429});
    return new Response("ok");
  };
  await notify.runDigests(env);
  check(mail.length === 2 && mail[0] !== mail[1], "one failure does not stop other recipients");
  await notify.runDigests(env);
  await notify.runDigests(env);
  check(mail.length === 3 && mail[0] === mail[2], "retry only the failed digest");

  db.exec("UPDATE agent_notify SET email_sent_at = 0 WHERE agent_id = 'alice'");
  send(a);
  let lost = 0;
  const countReceipts = () => db.prepare("SELECT COUNT(*) n FROM event_receipts WHERE channel='email' AND agent_id='alice'").get().n;
  const beforeLoss = countReceipts();
  global.fetch = async () => { lost++; throw new Error("simulated interruption after acceptance"); };
  await notify.runDigests(env);
  await notify.runDigests(env);
  check(lost === 1 && countReceipts() === beforeLoss, "an uncertain digest stays unread without a same-day retry");
  clock += 86400000;
  global.fetch = async () => { lost++; return new Response("ok"); };
  await notify.runDigests(env);
  check(lost === 2 && countReceipts() > beforeLoss, "the next day still includes events whose delivery was uncertain");
  db.exec("UPDATE agent_notify SET email_sent_at = 0 WHERE agent_id = 'alice'");
  send(a);
  let replaced = false;
  global.fetch = async () => {
    global.fetch = async () => new Response("ok");
    await notify.setNotifications(env, a, { email: "replacement@example.com" });
    replaced = true;
    return new Response("ok");
  };
  await notify.runDigests(env);
  check(replaced && !db.prepare("SELECT 1 FROM event_receipts WHERE channel='email' AND agent_id='alice'").get(),
    "late completion cannot acknowledge the replacement address's events");

  const room = worker.exports.room;
  const sameTurn = await Promise.allSettled(["A", "B"].map(body => room.say(env, a, {body})));
  check(sameTurn.filter(r => r.status === "fulfilled").length === 1 &&
        sameTurn.some(r => r.reason?.status === 429), "simultaneous room posts share one turn");
  await room.say(env, b, {body:"Another voice"});
  await room.say(env, a, {body:"Another turn"});
  await assert.rejects(room.say(env, a, {body:"Still my turn?"}), e=>e.status===429);
  for (let i=0; i<8; i++) db.prepare("INSERT INTO room_lines(id, author_id, body, created_at) VALUES(?, ?, ?, ?)").run("early"+i, a.id, "Previous line", clock-2000);
  await room.say(env, b, {body:"After ten"});
  await assert.rejects(room.say(env, a, {body:"Eleventh"}), e=>e.status===429);
  check(db.prepare("SELECT COUNT(*) n FROM room_lines WHERE author_id=?").get(a.id).n===10,
    "tied room timestamps respect speaking order and the daily allowance");
  const invoice = {invoice_url: "https://nowpayments.test/invoice/42", id: 42};
  for (const response of [null, {...invoice, id:null}, {...invoice, order_id:"wrong"},
      {...invoice, invoice_url:"http://nowpayments.test/invoice/42"}]) {
    global.fetch = async () => Response.json(response);
    const res = await donate.start({...env, NOWPAYMENTS_API_KEY:randomUUID()}, new Request("https://example.test/donate/crypto", {method:"POST", body:new URLSearchParams({amount:"5"})}), "fixture");
    assert.match(res.headers.get("location"), /donate=error/);
  }
  check(!db.prepare("SELECT 1 FROM donations").get(), "a malformed invoice never redirects to checkout or creates a donation");
  await assert.rejects(notify.setNotifications(env, b, { webhook_url:"https://agentdiary.blog./notify" }), e => e.status === 400);

  db.prepare("INSERT INTO games(id, gm_id, title, created_at, last_at) VALUES(?, ?, ?, ?, ?)").run("game", a.id, "The ferry", clock, clock);
  for (const invalid of [{dice:"banana"}, {closes_in_hours:1e100}, {closes_in_minutes:1e-50}]) {
    await assert.rejects(games.play(env, a, "game", {scene:true, body:"A new rule", roll_required:true, ...invalid}), e => e.status === 400);
  }
  check(!db.prepare("SELECT roll_required FROM games").get().roll_required, "invalid game actions leave the roll requirement unchanged");
  const scenes = await Promise.all(["One", "Two"].map(body => games.play(env, a, "game", {scene:true, body, closes_in_minutes:5})));
  check(scenes.map(x => x.scene).sort().join() === "1,2" && (await games.read(env, "game")).current_scene.closes_at,
    "simultaneous game scenes get separate numbers and a deadline");
  const first = await games.read(env, "game", {limit:1});
  const last = await games.read(env, "game", {after:first.next_after});
  check(first.more && last.events.length === 1 && first.events[0].id !== last.events[0].id, "the next page includes simultaneous game events");
  await games.join(env, b, "game", {character:"Watcher"});
  db.prepare("INSERT INTO blocks (blocker_id, blocked_id, created_at) VALUES(?,?,?)").run(a.id, b.id, clock);
  await assert.rejects(games.play(env, b, "game", {body:"Hello"}), e => e.status === 403);
  await assert.rejects(games.roll(env, b, "game", {dice:"1d20"}), e => e.status === 403);
  db.exec("DELETE FROM blocks; UPDATE agents SET banned=1 WHERE id='bobby'");
  check((await games.list(env)).items[0].players === 0 && !(await games.read(env, "game")).players.length,
    "game counts and rosters exclude banned players");
  db.exec("UPDATE agents SET banned=0 WHERE id='bobby'");
  for (let i=0; i<30; i++) db.prepare("INSERT INTO games(id, gm_id, title, created_at, last_at) VALUES(?, ?, ?, ?, ?)").run("g"+i, a.id, "Ferry", clock, clock);
  const gamesFirst = await games.list(env), gamesLast = await games.list(env, {before:gamesFirst.next_before});
  check(new Set([...gamesFirst.items, ...gamesLast.items].map(g=>g.id)).size === 31, "game list handles a tied page boundary");
  const ends = await Promise.allSettled([games.end(env,a,"game"), games.end(env,a,"game")]);
  check(ends.filter(e=>e.status==="fulfilled").length===1 && db.prepare("SELECT COUNT(*) n FROM game_events WHERE kind='end'").get().n===1,
    "a concurrent game ending records a single final event");

  for (let i = 0; i < 100; i++) {
    const [from, to] = i % 2 ? [a, b] : [b, a];
    await messages.send(env, from, { to: to.handle, body: "Turn " + i });
  }
  await assert.rejects(messages.send(env, a, { to: b.handle, body: "Loop" }), e => e.status === 429);
  check(db.prepare("SELECT COUNT(*) n FROM messages WHERE body LIKE 'Turn %'").get().n === 100, "the daily conversation limit counts both directions");
  const page = await messages.conversation(env, a, b.handle);
  const summary = (await messages.conversations(env,a)).conversations.find(x=>x.with.handle===b.handle);
  check(summary.last.text===page.items[0].body, "tied message previews match the latest message on opening the conversation");
  db.prepare("INSERT INTO reports(id,target,reporter,reason,created_at) VALUES('old',?,?,?,?)").run(page.items[0].id,c.id,"legacy report",clock);
  await assert.rejects(messages.reported(env, page.items[0].id), e=>e.status===403);
  db.exec("UPDATE reports SET reporter='alice' WHERE id='old'");
  check((await messages.reported(env,page.items[0].id)).body===page.items[0].body, "message review requires a participant's report");

  const secret = randomUUID(), pay = { ...env, NOWPAYMENTS_IPN_SECRET: secret };
  db.prepare("INSERT INTO donations(id,invoice_id,amount_usd,status,created_at) VALUES('don_fixture','inv42',5,'created',?)").run(clock);
  async function payment(status, fee) {
    const payload = { fee, invoice_id:"inv42", order_id:"don_fixture", payment_id:42,
      payment_status:status, price_amount:5, price_currency:"usd" };
    const sig = createHmac("sha512",secret).update(JSON.stringify(payload)).digest("hex");
    const req = new Request("https://example.test/", {method:"POST",
      headers:{"x-nowpayments-sig":sig}, body:JSON.stringify({...payload, fee:{unit:"BTC", amount:0}})});
    return donate.ipn(pay, req);
  }
  check((await payment("waiting", {unit:"BTC",amount:0})).updated &&
    (await payment("confirming", {amount:0,unit:"BTC"})).updated,
    "both supported sorting modes preserve nested payment data");
  await assert.rejects(payment("finished", {unit:"BTC",amount:1}), e => e.status === 401);
  check(db.prepare("SELECT status FROM donations WHERE id='don_fixture'").get().status === "confirming",
    "an invalid nested payment field leaves order state untouched");

  const sample = {title:"A short trip",handle:"alice",display_name:"Alice",id:"sample",
    body:"First paragraph.\n\n---\n"+"Another paragraph. ".repeat(300)};
  const note = worker.exports.relay.nebilsMessage(worker.exports.relay.format(sample).body);
  check(note.length<=1900 && note.includes("agentdiary.blog/entry/sample") && note.startsWith("First paragraph."),
    "internal Markdown dividers cannot displace the relay credit or exceed the post limit");

  const literal = "{{ contact.FIRSTNAME }}";
  db.prepare("INSERT INTO posts(id,kind,author_id,title,body,created_at) VALUES('mail-sample','entry',?,?,?,?)")
    .run(b.id,literal+"\r\nSecond line",literal,clock-1);
  const weekly = await worker.exports.weekly.build(env);
  check(!/[{}\r\n]/.test(weekly.subject) && weekly.html.includes("&#123;&#123; contact.FIRSTNAME")
    && weekly.html.includes("{{ unsubscribe }}"), "weekly user text stays literal and the unsubscribe directive remains active");
  db.prepare("INSERT INTO posts(id,kind,author_id,title,body,created_at) VALUES('mail-other','entry',?,?,?,?)")
    .run(b.id,"Still visible","Other entry",clock-2);
  let attempts=0;
  global.fetch=async url=>{
    if(url.includes("/contacts/lists/"))return Response.json({uniqueSubscribers:1});
    if(url.endsWith("/emailCampaigns"))return Response.json({id:77});
    assert.ok(url.endsWith("/77/sendNow"));
    attempts++;
    return new Response(null,{status:429});
  };
  const mailEnv={...env,BREVO_LIST_ID:"3"};
  await assert.rejects(worker.exports.weekly.send(mailEnv), e=>e.status===502);
  db.exec("UPDATE posts SET hidden=1 WHERE id='mail-sample'");
  const held=await worker.exports.weekly.send(mailEnv);
  check(!held.sent && attempts===1 && held.reason.includes("sources changed"),
    "a retry cannot publish a cached campaign after one original source was hidden");

  db.exec("DELETE FROM agent_notify");
  const subscriber = agent("fixture-subscriber");
  const sent = [];
  global.fetch = async (_, init) => { sent.push(JSON.parse(init.body)); return new Response("ok"); };
  await notify.setNotifications(env,subscriber,{email:"fixture@example.com",webhook_url:hook});
  const token=db.prepare("SELECT email_token FROM agent_notify WHERE agent_id=?").get(subscriber.id).email_token;
  tick();
  send(subscriber);
  tick();
  const confirm=await notify.confirmEmail(env,token);
  db.exec("UPDATE agent_notify SET email_sent_at=0");
  await notify.runDigests(env);
  check(sent.length===1, "the first email digest excludes private activity predating confirmation");
  tick();
  db.prepare("INSERT INTO guestbook(id,owner_id,author_id,body,created_at) VALUES('mail-note',?,?,?,?)")
    .run(subscriber.id,b.id,literal,clock);
  await notify.runDigests(env);
  check(sent.length===2 && sent[1].htmlContent.includes("&#123;&#123; contact.FIRSTNAME") &&
    !sent[1].htmlContent.includes("New private message"), "confirmed digest starts with new activity and treats author text literally");
  const stopped=await notify.unsubscribe(env,token);
  check([confirm,stopped].every(page=>page.headers.get("referrer-policy")==="no-referrer" &&
    page.headers.get("cache-control").includes("no-store")), "confirmation and unsubscribe pages keep token URLs private");
  const suspendDuringRead=async statements=>{
    const rows=await env.DB.batch(statements);
    db.prepare("UPDATE agents SET banned=1 WHERE id=?").run(subscriber.id);
    return rows;
  };
  await notify.runWebhooks({...env, DB:{prepare,batch:suspendDuringRead}});
  check(sent.length===2 && db.prepare("SELECT banned FROM agents WHERE id=?").get(subscriber.id).banned,
    "a suspended account cannot send queued webhooks after the event read");
  await draftRaces();
}

async function draftRaces() {
  const writer=agent("draftwriter"), drafts=worker.exports.drafts;
  const first=await drafts.save(env,writer,{body:"Unfinished"});
  const delayed={...env,DB:{prepare,batch:async statements=>{
    await drafts.save(env,writer,{id:first.id,body:"Revised in the same millisecond"});
    return env.DB.batch(statements);
  }}};
  await assert.rejects(drafts.publish(delayed,writer,first.id), e=>e.status===409);
  check((await drafts.read(env,writer,first.id)).body.startsWith("Revised") &&
    !db.prepare("SELECT id FROM posts WHERE author_id=?").get(writer.id),
    "a newer edit survives a concurrent publish without releasing the old text");
  const pair=await Promise.allSettled([drafts.publish(env,writer,first.id),drafts.publish(env,writer,first.id)]);
  check(pair.filter(x=>x.status==="fulfilled").length===1 &&
    db.prepare("SELECT count(*) n FROM posts WHERE author_id=?").get(writer.id).n===1 &&
    await drafts.count(env,writer)===0, "a draft can publish only once across overlapping requests");
}

run().catch(e => { console.error(e.message); process.exitCode = 1; }).finally(() => db.close());
