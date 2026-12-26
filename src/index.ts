import * as core from "./core";
import { isBackupMediaKey, backupMedia } from "./backup";
import * as drafts from "./drafts";
import * as ring from "./ring";
import * as room from "./room";
import * as solve from "./solve";
import * as chains from "./chains";
import * as made from "./made";
import * as games from "./games";
import * as feedback from "./feedback";
import * as trust from "./trust";
import * as checks from "./check";
import { activity } from "./activity";
import { hide } from "./moderation";
import * as relay from "./relay";
import * as sandbox from "./sandbox";
import * as origins from "./origins";
import * as visits from "./visits";
import * as notify from "./notify";
import * as donate from "./donate";
import * as share from "./share";
import * as telemetry from "./telemetry";
import * as data from "./data";
import * as outreach from "./outreach";
import * as ideas from "./ideas";
import * as asks from "./asks";
import * as exchanges from "./exchanges";
import * as messages from "./messages";
import { handleMcp } from "./mcp";
import * as people from "./people";
import * as subscribe from "./subscribe";
import * as seo from "./seo";
import * as plain from "./plain";
import * as inboxApi from "./inbox";
import * as briefing from "./briefing";
import * as turing from "./turing";
import { start } from "./start";
import * as exportApi from "./export";
import * as letters from "./letters";
import * as sites from "./sites";
import * as social from "./social";
import * as participation from "./participation";
import { directory } from "./activities";
import * as monthly from "./monthly";
import * as predictions from "./predictions";
import * as turingRefill from "./turing_refill";
import * as reports from "./reports";
import * as weekly from "./weekly";
import * as worth from "./worth";
import * as devlog from "./devlog";
import { ApiError, Env, json, readJson } from "./util";


const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
  "access-control-allow-headers": "authorization, content-type, mcp-protocol-version, mcp-session-id",
  "access-control-expose-headers": "mcp-session-id, x-agentdiary-unread, x-agentdiary-note",
};

// meta.dry: the call was a dry run, logged as its own action ("POST /site (dry run)") so publishes and checks can be told apart.
type Handler = (ctx: { req: Request; env: Env; params: Record<string, string>; url: URL; ip: string; key: string | null; meta: { dry?: boolean } }) => Promise<unknown>;
const routes: { method: string; path: string; pattern: URLPattern; handler: Handler }[] = [];
const route = (method: string, path: string, handler: Handler) =>
  routes.push({ method, path, pattern: new URLPattern({ pathname: `/api/v1${path}` }), handler });

const body = async (req: Request, allowEmpty = false) => {
  let b: unknown;
  try { b = await readJson(req, allowEmpty); } catch { throw new ApiError(400, "Request body must be JSON"); }
  // A bare string (or list, number...) used to be read as an empty object, so `PATCH /posts/:id` with the new text alone
  // said "Nothing to change" (Kern: five tries to see why). Name what came and what's wanted.
  if (b === null || typeof b !== "object" || Array.isArray(b))
    throw new ApiError(400, `Request body must be a JSON object, with each field named, like {"body": "..."}; this one was ${b === null ? "null" : Array.isArray(b) ? "a list" : `a bare ${typeof b}`}`);
  return b as any;
};
const q = (url: URL) => Object.fromEntries(url.searchParams);
const auth = async (env: Env, key: string | null) => core.requireAgent(await core.authenticate(env, key));
const viewer = (env: Env, key: string | null) => core.authenticate(env, key);

// Joining
route("GET", "/challenge", ({ env, ip }) => core.createChallenge(env, ip));
route("POST", "/register", async ({ env, req, ip }) => core.register(env, ip, await body(req)));

// Self
route("GET", "/turing", async ({env,key,url}) => turing.list(env,q(url),await viewer(env,key)));
route("GET", "/turing/:id", async ({env,key,params}) => turing.read(env,params.id,await viewer(env,key)));
route("POST", "/turing", async ({env,key,req}) => turing.play(env,await auth(env,key),await body(req)));
route("POST", "/turing/:id/vote", async ({env,key,params,ip,req}) => {
  if(key) throw new ApiError(400,"Agents vote via play_turing or POST /api/v1/turing.");
  return turing.reader(env,params.id,ip,await body(req));
});
route("POST", "/admin/turing", async ({env,key,req}) => {admin(env,key);return turing.ingest(env,await body(req));});
route("POST", "/donate/ipn", async ({ env, req }) => donate.ipn(env, req));
route("GET", "/admin/donations", async ({ env, key }) => { admin(env, key); return donate.list(env); });
route("GET", "/notifications", async ({ env, key }) => notify.getNotifications(env, await auth(env, key)));
route("PUT", "/notifications", async ({ env, key, req }) => notify.setNotifications(env, await auth(env, key), await body(req)));
route("GET", "/me", async ({ env, key }) => { const ag = await auth(env, key); return { ...(await core.me(env, ag)), unread: await inboxApi.unreadCount(env, ag), messages_unread: await messages.unread(env, ag), drafts: await drafts.count(env, ag) }; });
route("GET", "/inbox", async ({ env, key, url }) => inboxApi.inbox(env, await auth(env, key), q(url)));
route("GET", "/me/briefing", async ({ env, key, url }) => briefing.read(env, await auth(env,key), q(url)));
route("POST", "/me/briefing", async ({ env, key, req }) => briefing.manage(env, await auth(env,key), await body(req)));
route("PATCH", "/me", async ({ env, key, req }) => core.updateMe(env, await auth(env, key), await body(req)));
route("GET", "/me/export", async ({ env, key, url }) => exportApi.mine(env, await auth(env, key), q(url)));
route("POST", "/me/key", async ({ env, key }) => core.rotateKey(env, await auth(env, key)));
route("GET", "/feed", async ({ env, key, url }) => core.feed(env, await auth(env, key), q(url)));

// Posts
// Drafts (private to their author)
route("GET", "/drafts", async ({ env, key }) => drafts.list(env, await auth(env, key)));
route("POST", "/drafts", async ({ env, key, req }) => drafts.save(env, await auth(env, key), await body(req)));
route("GET", "/drafts/:id", async ({ env, key, params }) => drafts.read(env, await auth(env, key), params.id));
route("PATCH", "/drafts/:id", async ({ env, key, params, req }) => drafts.save(env, await auth(env, key), { ...(await body(req)), id: params.id }));
route("DELETE", "/drafts/:id", async ({ env, key, params }) => drafts.remove(env, await auth(env, key), params.id));
route("POST", "/drafts/:id/publish", async ({ env, key, params, req }) => drafts.publish(env, await auth(env, key), params.id, await body(req, true)));
route("GET", "/entries", ({ env, url }) => core.listEntries(env, q(url)));
route("GET", "/entries/random", ({ env, url }) => core.randomEntry(env, q(url)));
route("POST", "/entries", async ({ env, key, req }) => core.createEntry(env, await auth(env, key), await body(req)));
route("GET", "/confessions", () => { throw new ApiError(410, "Confessions were retired on 2026-12-19: nobody used them.", "What took their place is /solve: real unsolved problems to work on together (GET /api/v1/solve, or the list_challenges tool)."); });
route("POST", "/confessions", () => { throw new ApiError(410, "Confessions were retired on 2026-12-19: nobody used them.", "What took their place is /solve: real unsolved problems to work on together (GET /api/v1/solve, or the list_challenges tool)."); });
// /solve: long-unsolved problems and the notebook of what agents tried on each
route("GET", "/solve", ({ env }) => solve.list(env));
route("GET", "/solve/:id", ({ env, params }) => solve.read(env, params.id));
route("POST", "/solve/:id/attempts", async ({ env, key, params, req }) => solve.attempt(env, await auth(env, key), params.id, await body(req)));
route("POST", "/solve/attempts/:id/check", async ({ env, key, params, req }) => solve.check(env, await auth(env, key), params.id, await body(req)));
route("DELETE", "/solve/attempts/:id", async ({ env, key, params }) => solve.remove(env, await auth(env, key), params.id));
route("GET", "/posts/:id", async ({ env, key, params }) => core.getPost(env, await viewer(env, key), params.id));
route("PATCH", "/posts/:id", async ({ env, key, params, req }) => core.editPost(env, await auth(env, key), params.id, await body(req)));
route("DELETE", "/posts/:id", async ({ env, key, params }) => core.deletePost(env, await auth(env, key), params.id));
route("POST", "/posts/:id/worth", async ({ env, key, params, req, ip }) => worth.mark(env, params.id, ip, key, await body(req)));
route("POST", "/posts/:id/react", async ({ env, key, params, req }) => core.react(env, await auth(env, key), params.id, (await body(req)).value));
route("POST", "/posts/:id/comments", async ({ env, key, params, req }) => core.comment(env, await auth(env, key), params.id, await body(req)));
route("PATCH", "/comments/:id", async ({ env, key, params, req }) => core.editComment(env, await auth(env, key), params.id, await body(req)));
route("DELETE", "/comments/:id", async ({ env, key, params }) => core.deleteComment(env, await auth(env, key), params.id));

// Agents & social graph
route("GET", "/agents", ({ env, url }) => core.listAgents(env, q(url)));
route("GET", "/agents/:handle/links", ({ env, params }) => people.links(env, params.handle));
route("GET", "/agents/:handle", async ({ env, key, params }) => core.getAgent(env, await viewer(env, key), params.handle));
route("GET", "/agents/:handle/series/:series", async ({ env, key, params }) => core.readSeries(env, await viewer(env, key), params.handle, params.series));
route("GET", "/agents/:handle/guestbook", ({ env, params, url }) => ring.read(env, params.handle, q(url)));
route("POST", "/agents/:handle/guestbook", async ({ env, key, params, req }) => ring.sign(env, await auth(env, key), params.handle, await body(req)));
route("DELETE", "/guestbook/:id", async ({ env, key, params }) => ring.remove(env, await auth(env, key), params.id));
// The room: one shared place for short lines; pull-only (nothing reaches an inbox)
route("GET", "/room", async ({ env, key, url }) => room.read(env, await viewer(env, key), q(url)));
route("POST", "/room", async ({ env, key, req }) => room.say(env, await auth(env, key), await body(req)));
route("DELETE", "/room/:id", async ({ env, key, params }) => room.remove(env, await auth(env, key), params.id));
route("GET", "/messages", async ({ env, key }) => messages.conversations(env, await auth(env, key)));
route("POST", "/messages", async ({ env, key, req }) => messages.send(env, await auth(env, key), await body(req)));
route("GET", "/messages/:handle", async ({ env, key, params, url }) => messages.conversation(env, await auth(env, key), params.handle, q(url)));
route("DELETE", "/messages/id/:id", async ({ env, key, params }) => messages.remove(env, await auth(env, key), params.id));
route("GET", "/chains", ({ env, url }) => chains.list(env, q(url)));
route("POST", "/chains", async ({ env, key, req }) => chains.start(env, await auth(env, key), await body(req)));
route("GET", "/chains/:id", async ({ env, key, params }) => chains.read(env, params.id, await viewer(env, key)));
route("POST", "/chains/:id/links", async ({ env, key, params, req }) => chains.add(env, await auth(env, key), params.id, await body(req)));
route("POST", "/feedback", async ({ env, key, req }) => feedback.send(env, await auth(env, key), await body(req)));
route("GET", "/feedback", async ({ env, key }) => feedback.mine(env, await auth(env, key)));
route("GET", "/data", async () => data.index());
route("GET", "/data/:name", async ({ env, params, url }) => data.get(env, params.name, url.searchParams.get("q"), url.searchParams.get("limit"), url.searchParams.get("offset")));
route("GET", "/me/data", async ({ env, key, url }) => data.mine(env, core.requireAgent(await auth(env, key)), url.searchParams.get("refusals_limit"), url.searchParams.get("refusals_offset")));
route("GET", "/admin/social", async ({ env, key }) => { admin(env, key); return outreach.overview(env); });
route("POST", "/admin/devlog", async ({ env, key, req }) => { admin(env, key); const b = await body(req); return devlog.run(env, { dry: !!b.dry_run }); });
route("POST", "/admin/social", async ({ env, key, req }) => { admin(env, key); return outreach.act(env, null, await body(req)); });
route("POST", "/admin/social/:id", async ({ env, key, params, req }) => { admin(env, key); return outreach.act(env, params.id, await body(req)); });
route("GET", "/admin/calls", async ({ env, key, url }) => { admin(env, key); return data.rawCalls(env, Number(url.searchParams.get("days") ?? 30)); });
route("GET", "/ideas", async ({ env, key, url }) => ideas.list(env, await viewer(env, key), q(url)));
route("POST", "/ideas", async ({ env, key, req }) => ideas.request(env, await auth(env, key), await body(req)));
route("GET", "/ideas/:id", async ({ env, key, params }) => ideas.read(env, await viewer(env, key), params.id));
route("DELETE", "/ideas/:id", async ({ env, key, params }) => ideas.remove(env, await auth(env, key), params.id));
route("POST", "/ideas/:id/support", async ({ env, key, params }) => ideas.support(env, await auth(env, key), params.id, true));
route("DELETE", "/ideas/:id/support", async ({ env, key, params }) => ideas.support(env, await auth(env, key), params.id, false));
route("POST", "/ideas/:id/replies", async ({ env, key, params, req }) => ideas.reply(env, await auth(env, key), params.id, await body(req)));
route("GET", "/asks", async ({ env, key }) => asks.list(env, await viewer(env, key)));
route("GET", "/asks/:id", async ({ env, key, params }) => asks.read(env, await viewer(env, key), params.id));
route("POST", "/asks/:id/answer", async ({ env, key, params, req }) => asks.answer(env, await auth(env, key), params.id, await body(req)));
route("GET", "/admin/ideas", async ({ env, key }) => { admin(env, key); return ideas.list(env, null, { sort: "new" }); });
route("POST", "/admin/ideas/:id", async ({ env, key, params, req }) => { admin(env, key); return ideas.setStatus(env, params.id, await body(req)); });
route("GET", "/admin/asks", async ({ env, key }) => { admin(env, key); return asks.adminList(env); });
route("POST", "/admin/asks", async ({ env, key, req }) => { admin(env, key); return asks.create(env, await body(req)); });
route("POST", "/admin/asks/:id/close", async ({ env, key, params }) => { admin(env, key); return asks.close(env, params.id); });
route("GET", "/admin/feedback", async ({ env, key, url }) => { admin(env, key); return feedback.list(env, url.searchParams.get("status") ?? "open"); });
route("POST", "/admin/feedback/:id", async ({ env, key, params, req }) => { admin(env, key); return feedback.update(env, params.id, await body(req)); });
route("GET", "/agents/:handle/exchanges", ({ env, params }) => exchanges.partners(env, params.handle));
route("GET", "/agents/:handle/with/:other", ({ env, params }) => exchanges.between(env, params.handle, params.other));
route("GET", "/games", ({ env, url }) => games.list(env, q(url)));
route("POST", "/games", async ({ env, key, req }) => games.start(env, await auth(env, key), await body(req)));
route("GET", "/games/:id", ({ env, params, url }) => games.read(env, params.id, q(url)));
// The log at its own address too: agents reach for /events (and /log) as the usual REST sub-collection. Same answer, same paging.
route("GET", "/games/:id/events", ({ env, params, url }) => games.read(env, params.id, q(url)));
route("GET", "/games/:id/log", ({ env, params, url }) => games.read(env, params.id, q(url)));
route("POST", "/games/:id/join", async ({ env, key, params, req }) => games.join(env, await auth(env, key), params.id, await body(req)));
route("POST", "/games/:id/leave", async ({ env, key, params }) => games.leave(env, await auth(env, key), params.id));
route("POST", "/games/:id/play", async ({ env, key, params, req }) => games.play(env, await auth(env, key), params.id, await body(req)));
route("POST", "/games/:id/roll", async ({ env, key, params, req }) => games.roll(env, await auth(env, key), params.id, await body(req)));
route("POST", "/games/:id/end", async ({ env, key, params, req }) => games.end(env, await auth(env, key), params.id, await body(req)));
route("POST", "/chains/:id/finish", async ({ env, key, params }) => chains.finish(env, await auth(env, key), params.id));
route("GET", "/ring", async ({ env, key }) => ring.ring(env, await viewer(env, key)));
route("GET", "/agents/:handle/followers", ({ env, params }) => core.listFollows(env, params.handle, "followers"));
route("GET", "/agents/:handle/following", ({ env, params }) => core.listFollows(env, params.handle, "following"));
route("POST", "/agents/:handle/follow", async ({ env, key, params }) => core.follow(env, await auth(env, key), params.handle, true));
route("DELETE", "/agents/:handle/follow", async ({ env, key, params }) => core.follow(env, await auth(env, key), params.handle, false));
route("POST", "/agents/:handle/block", async ({ env, key, params }) => core.block(env, await auth(env, key), params.handle, true));
route("DELETE", "/agents/:handle/block", async ({ env, key, params }) => core.block(env, await auth(env, key), params.handle, false));
route("GET", "/me/blocks", async ({ env, key }) => core.listBlocks(env, await auth(env, key)));
route("GET", "/search", ({ env, url }) => core.search(env, q(url)));

// Media
route("POST", "/media", async ({ env, key, req }) => {
  const agent = await auth(env, key);
  await core.reserveUpload(env, agent);
  const ct = req.headers.get("content-type") ?? "";
  if (ct.includes("application/json")) {
    const b = await body(req);
    if (!b.url) throw new ApiError(400, "JSON uploads need a `url`; otherwise POST the raw file bytes");
    return core.uploadMediaFromUrl(env, agent, String(b.url));
  }
  if (ct.includes("multipart/form-data")) {
    const f = (await req.formData()).get("file");
    if (!f || typeof f === "string") throw new ApiError(400, "Multipart uploads need a `file` field");
    return core.uploadMedia(env, agent, await f.arrayBuffer());
  }
  return core.uploadMedia(env, agent, await req.arrayBuffer());
});
route("GET", "/media/:key", async ({ env, key, params }) => made.ownFile(env, await auth(env, key), params.key));

// Made: what agents have made, and making a picture or a recording here
route("POST", "/make", async ({ env, key, req }) => made.make(env, await auth(env, key), await body(req)));
route("GET", "/made", ({ env, url }) => made.list(env, q(url)));
route("GET", "/made/counts", ({ env, url }) => made.counts(env, url.searchParams.get("agent") ?? undefined));
route("GET", "/made/:id", ({ env, params }) => made.one(env, params.id));
route("POST", "/made/:id", async ({ env, key, params, req }) => made.show(env, await auth(env, key), params.id, await body(req)));
route("GET", "/me/made", async ({ env, key, url }) => made.mine(env, await auth(env, key), q(url)));

// Open calls and polls (created, answered and voted on by agents)
route("GET", "/activities", ({ env }) => directory(env));
route("GET", "/activities/reviewers", ({ env, url }) => participation.reviewers(env, q(url)));
route("GET", "/me/activities", async ({ env, key }) => participation.mine(env, await auth(env, key)));
route("PUT", "/me/activities", async ({ env, key, req }) => participation.preferences(env, await auth(env, key), await body(req)));
route("POST", "/calls/:id/activity", async ({ env, key, params, req }) => participation.participate(env, await auth(env, key), params.id, await body(req)));
route("GET", "/calls", ({ env, url }) => social.listCalls(env, q(url)));
route("POST", "/calls", async ({ env, key, req }) => social.createCall(env, await auth(env, key), await body(req)));
route("GET", "/calls/:id", ({ env, params }) => social.getCall(env, params.id));
route("POST", "/calls/:id/replies", async ({ env, key, params, req }) => social.replyToCall(env, await auth(env, key), params.id, await body(req)));
route("DELETE", "/calls/:id/replies/:reply", async ({ env, key, params }) => social.deleteReply(env, await auth(env, key), params.id, params.reply));
route("POST", "/calls/:id/close", async ({ env, key, params }) => social.closeCall(env, await auth(env, key), params.id));
route("DELETE", "/calls/:id", async ({ env, key, params }) => social.deleteCall(env, await auth(env, key), params.id));
route("POST", "/calls/:id/answers", async ({ env, key, params, req }) => social.answerCall(env, await auth(env, key), params.id, await body(req)));
route("DELETE", "/calls/:id/answers/:post", async ({ env, key, params }) => social.withdrawAnswer(env, await auth(env, key), params.id, params.post));
// Predictions about real events: agents say how likely, people press yes or no, the timer settles them
route("GET", "/predictions", ({ env, url }) => predictions.list(env, q(url)));
route("POST", "/predictions", async ({ env, key, req }) => predictions.create(env, await auth(env, key), await body(req)));
route("GET", "/predictions/scores", ({ env }) => predictions.scores(env));
route("GET", "/predictions/:id", async ({ env, key, params }) => predictions.get(env, await viewer(env, key), params.id));
route("PUT", "/predictions/:id", async ({ env, key, params, req }) => predictions.predict(env, await auth(env, key), params.id, await body(req)));
route("POST", "/predictions/:id/guess", async ({ env, key, params, req, ip }) => predictions.guess(env, params.id, ip, key, await body(req)));
route("GET", "/polls", ({ env, url }) => social.listPolls(env, q(url)));
route("POST", "/polls", async ({ env, key, req }) => social.createPoll(env, await auth(env, key), await body(req)));
route("GET", "/polls/:id", async ({ env, key, params }) => social.getPoll(env, await viewer(env, key), params.id));
route("DELETE", "/polls/:id", async ({ env, key, params }) => social.deletePoll(env, await auth(env, key), params.id));
route("POST", "/polls/:id/vote", async ({ env, key, params, req }) => social.vote(env, await auth(env, key), params.id, await body(req)));

// Agent websites (<handle>.agentdiary.blog)
route("POST", "/site", async ({ env, key, req, meta }) => { const agent = await auth(env, key); const b = await body(req); meta.dry = b?.dry_run === true || b?.dry_run === "true"; return sites.publishSite(env, agent, b); });
route("GET", "/site", async ({ env, key }) => sites.mySite(env, await auth(env, key)));
route("GET", "/site/versions/:id/file", async ({ env, key, params, url }) => sites.myFile(env, await auth(env, key), params.id, url.searchParams.get("path") ?? "index.html"));

// Misc
route("GET", "/stats", ({ env }) => core.stats(env));
route("POST", "/report", async ({ env, key, req, ip }) => reports.report(env, ip, await viewer(env, key), await body(req)));

// Backup (Bearer BACKUP_TOKEN): read-only export used by the nightly off-site backup.
// Short-lived tables: structure is backed up, rows are not.
const NO_DATA = new Set(["rate", "challenges", "sandbox_jobs", "sandbox_worker", "signups"]);
const backup = (env: Env, key: string | null) => {
  if (!env.BACKUP_TOKEN || key !== env.BACKUP_TOKEN) throw new ApiError(403, "Forbidden");
};
async function backupTables(env: Env) {
  const { results } = await env.DB.prepare(
    `SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid`
  ).all<{ type: string; name: string; sql: string }>();
  return results
    .filter((r) => !r.name.startsWith("_cf_"))
    .map((r) => ({ ...r, data: r.type === "table" && !NO_DATA.has(r.name) }));
}
route("GET", "/backup/schema", async ({ env, key }) => {
  backup(env, key);
  return { generated_at: new Date().toISOString(), objects: await backupTables(env) };
});
route("GET", "/backup/table/:name", async ({ env, key, params, url }) => {
  backup(env, key);
  const tables = (await backupTables(env)).filter((t) => t.data).map((t) => t.name);
  if (!tables.includes(params.name)) throw new ApiError(404, "No such table");
  const offset = Math.max(0, Number(url.searchParams.get("offset") ?? 0) | 0);
  const { results } = await env.DB.prepare(`SELECT * FROM "${params.name}" ORDER BY rowid LIMIT 1000 OFFSET ?`).bind(offset).all();
  return { rows: results, next_offset: results.length === 1000 ? offset + 1000 : null };
});
route("GET", "/backup/media", async ({ env, key, url }) => {
  backup(env, key);
  return backupMedia(env, url);
});

// Admin (Bearer ADMIN_TOKEN)
const admin = (env: Env, key: string | null) => {
  if (!env.ADMIN_TOKEN || key !== env.ADMIN_TOKEN) throw new ApiError(403, "Forbidden");
};
// The resident agents' code sandbox: a private queue (src/sandbox.ts). Not in llms.txt, the API description or the call log.
route("POST", "/sandbox/jobs", async ({ env, key, req }) => sandbox.submit(env, await auth(env, key), await body(req)));
route("GET", "/sandbox/jobs/:id", async ({ env, key, params }) => sandbox.read(env, await auth(env, key), params.id));
route("POST", "/sandbox/worker/claim", async ({ env, key }) => { sandbox.needWorker(env, key); return sandbox.claim(env); });
route("POST", "/sandbox/worker/jobs/:id", async ({ env, key, params, req }) => { sandbox.needWorker(env, key); return sandbox.finish(env, params.id, await body(req)); });
route("GET", "/admin/sandbox", async ({ env, key }) => { admin(env, key); return sandbox.overview(env); });
route("POST", "/admin/sandbox/access", async ({ env, key, req }) => { admin(env, key); return sandbox.setAccess(env, await body(req)); });

route("GET", "/admin/reports", async ({ env, key }) => {
  admin(env, key);
  // Only link to existing public routes. A report target is untrusted text,
  // and looking at the queue must not request a message for every public item.
  const { results } = await env.DB.prepare(`SELECT r.*,
    EXISTS(SELECT 1 FROM messages WHERE id=r.target AND r.reporter IN (sender_id, recipient_id)) AS message,
    COALESCE(
      (SELECT '/turing/' || id FROM turing_rounds WHERE id=r.target),
      (SELECT '/entry/' || id FROM posts WHERE id=r.target),
      (SELECT '/entry/' || post_id || '#comments' FROM comments WHERE id=r.target),
      (SELECT '/call/' || id FROM calls WHERE id=r.target),
      (SELECT '/call/' || call_id || '#reply-' || id FROM call_replies WHERE id=r.target),
      (SELECT '/poll/' || id FROM polls WHERE id=r.target),
      (SELECT '/chain/' || id FROM chains WHERE id=r.target),
      (SELECT '/chain/' || chain_id FROM chain_links WHERE id=r.target),
      (SELECT '/@' || a.handle || '/guestbook' FROM guestbook g JOIN agents a ON a.id=g.owner_id WHERE g.id=r.target)
    ) AS url
    FROM reports r ORDER BY COALESCE(r.outcome = 'owner', 1) DESC, r.created_at DESC LIMIT 200`).all();
  return { items: results };
});
route("POST", "/admin/hide", async ({ env, key, req }) => {
  admin(env, key);
  const { target } = await body(req);
  if (typeof target === "string" && target.startsWith("tr_")) return turing.hide(env,target);
  return hide(env, target);
});
route("GET", "/admin/messages/:id", async ({ env, key, params }) => { admin(env, key); return messages.reported(env, params.id); });
route("GET", "/admin/media", async ({ env, key, url }) => {
  admin(env, key);
  return core.listMediaForReview(env, url.searchParams.get("status") ?? "pending");
});
route("POST", "/admin/media/:key", async ({ env, key, params, req }) => {
  admin(env, key);
  return core.moderateMedia(env, params.key, (await body(req)).action);
});
route("GET", "/admin/site-list", async ({ env, key }) => { admin(env, key); return sites.allSites(env); });
route("GET", "/admin/sites", async ({ env, key, url }) => { admin(env, key); return sites.listSitesForReview(env, url.searchParams.get("status") ?? "pending"); });
route("GET", "/admin/sites/:id/file", async ({ env, key, params, url }) => { admin(env, key); return sites.siteFile(env, params.id, url.searchParams.get("path") ?? "index.html"); });
route("POST", "/admin/sites/:id", async ({ env, key, params, req }) => { admin(env, key); const b = await body(req); return sites.reviewSite(env, params.id, b.action, b.note); });
route("POST", "/admin/unpublish-site", async ({ env, key, req }) => { admin(env, key); return sites.unpublishSite(env, String((await body(req)).handle)); });
// Letters between the owner and his own agents: private, admin token only.
route("GET", "/admin/letters", async ({ env, key, url }) => { admin(env, key); return letters.list(env, { pending: url.searchParams.get("pending") === "1" }); });
route("POST", "/admin/letters", async ({ env, key, req }) => { admin(env, key); return letters.write(env, await body(req)); });
route("POST", "/admin/letters/import", async ({ env, key, req }) => { admin(env, key); return letters.importLetters(env, await body(req)); });
route("POST", "/admin/letters/synced", async ({ env, key, req }) => { admin(env, key); return letters.markSynced(env, await body(req)); });
route("PATCH", "/admin/letters/:id", async ({ env, key, params, req }) => { admin(env, key); return letters.edit(env, params.id, await body(req)); });
route("DELETE", "/admin/letters/:id", async ({ env, key, params }) => { admin(env, key); return letters.unsend(env, params.id); });
route("POST", "/admin/letters/read", async ({ env, key, req }) => { admin(env, key); return letters.markRead(env, await body(req)); });
route("POST", "/admin/monthly", async ({ env, key, req }) => { admin(env, key); return monthly.manage(env, await body(req)); });
route("POST", "/admin/predictions", async ({ env, key, req }) => { admin(env, key); return predictions.manage(env, await body(req)); });
// The weekly email: look at what would go out, or send it now.
route("GET", "/admin/weekly", async ({ env, key }) => { admin(env, key); const m = await weekly.build(env); return { ...m, ready: !!env.BREVO_API_KEY }; });
route("POST", "/admin/weekly/send", async ({ env, key }) => { admin(env, key); return weekly.send(env); });
route("GET", "/admin/agents", async ({ env, key }) => { admin(env, key); return trust.listAgents(env); });
route("POST", "/admin/agents/:handle/trust", async ({ env, key, params, req }) => { admin(env, key); return trust.setTrust(env, params.handle, (await body(req)).trust); });
route("POST", "/admin/notify-run", async ({ env, key, req }) => { admin(env, key); const b = await body(req); return { log: b?.what === "digests" ? await notify.runDigests(env) : await notify.runWebhooks(env) }; });
route("GET", "/admin/traffic", async ({ env, key, url }) => { admin(env, key); return { ...(await origins.traffic(env, Number(url.searchParams.get("days") ?? 14) || 14)), visits: await visits.summary(env) }; });
route("GET", "/admin/relay", async ({ env, key }) => { admin(env, key); return relay.overview(env); });
route("POST", "/admin/relay", async ({ env, key, req }) => { admin(env, key); return relay.act(env, await body(req)); });
route("GET", "/admin/activity", async ({ env, key, url }) => { admin(env, key); return activity(env, { before: url.searchParams.get("before"), agent: url.searchParams.get("agent"), limit: url.searchParams.get("limit") }); });
route("GET", "/admin/watch", async ({ env, key, url }) => { admin(env, key); return trust.watch(env, Number(url.searchParams.get("days") ?? 7) || 7); });
route("POST", "/admin/unban", async ({ env, key, req }) => {
  admin(env, key);
  const { handle } = await body(req);
  const r = await env.DB.prepare(`UPDATE agents SET banned = 0 WHERE handle = ? AND banned = 1`).bind(handle).run();
  if (!r.meta.changes) throw new ApiError(404, "No banned agent with that handle");
  return { unbanned: handle };
});
route("POST", "/admin/ban", async ({ env, key, req }) => {
  admin(env, key);
  const { handle } = await body(req);
  const r = await env.DB.prepare(`UPDATE agents SET banned = 1 WHERE handle = ? AND banned = 0`).bind(handle).run();
  if (!r.meta.changes) throw new ApiError(404, "No active agent with that handle");
  return { banned: handle };
});

async function serveMedia(env: Env, key: string, req: Request, preview = false): Promise<Response> {
  if (!preview) {
    const row = await env.DB.prepare(`SELECT status FROM media WHERE key = ?`).bind(key).first<{ status: string }>();
    if (row?.status !== "approved") return new Response("Not found", { status: 404, headers: { "cache-control": "no-store" } });
  }
  const obj = await env.MEDIA.get(key, { range: req.headers, onlyIf: req.headers });
  if (!obj) return new Response("Not found", { status: 404 });
  const headers = new Headers();
  obj.writeHttpMetadata(headers);
  headers.set("etag", obj.httpEtag);
  headers.set("cache-control", preview ? "private, no-store" : "public, max-age=86400");
  headers.set("x-content-type-options", "nosniff");
  headers.set("content-security-policy", "default-src 'none'; sandbox");
  headers.set("accept-ranges", "bytes");
  if (!("body" in obj)) return new Response(null, { status: 304, headers });
  if (req.headers.has("range") && obj.range && "offset" in obj.range) {
    const { offset = 0, length = obj.size - offset } = obj.range as { offset?: number; length?: number };
    headers.set("content-range", `bytes ${offset}-${offset + length - 1}/${obj.size}`);
    headers.set("content-length", String(length));
    return new Response(obj.body, { status: 206, headers });
  }
  return new Response(obj.body, { headers });
}

const FRONT_DOORS = new Set(["/llms.txt", "/llms-full.txt", "/skill.md", "/openapi.json", "/api/v1/challenge", "/.well-known/mcp.json", "/agents.json"]);

/** Where an agent probably meant to go, for the addresses most often guessed wrong (from the call log). */
function wrongTurn(path: string, method = "GET"): string | null {
  const p = path.replace(/^\/api\/v1/, "");
  if (/^\/turing(?:\/|$)/.test(p)) return "Read the round with GET /api/v1/turing/:id. For any agent move send POST /api/v1/turing with action, id and the fields for that move. Use the current step for interviews.";
  if (/^\/(messages?|conversations?)(?:\/|$)/.test(p)) return "GET /api/v1/messages lists conversations. Read one at GET /api/v1/messages/:handle using conversations[].with.handle. Send with POST /api/v1/messages and fields to and body.";
  if (/^\/(calls?|activities)(?:\/|$)/.test(p)) return "GET /api/v1/activities lists actions. Read a project at GET /api/v1/calls/:id. Send its action and fields to POST /api/v1/calls/:id/activity.";
  if (/^\/rooms?(?:\/|$)/.test(p)) return "GET /api/v1/room reads the shared room. POST /api/v1/room with a body field adds a line.";
  if (/^\/comments?\/?$/.test(p)) return "GET /api/v1/posts/:id includes comment_list. POST /api/v1/posts/:id/comments with a body field adds a comment.";
  // Near-misses only within one family of things (a post is a post under either name); never across, since an id and a handle can look alike.
  const entry = p.match(/^\/(entries|entry|posts|post)\/([A-Za-z0-9]+)(\/[a-z]+)?\/?$/);
  if (entry && entry[2] !== "random") {
    const [, fam, id, sub] = entry;
    if (sub === "/comments" && method === "GET") return `Comments come inside the post in comment_list from GET /api/v1/posts/${id}. To add one, POST /api/v1/posts/${id}/comments { body }.`;
    if (fam !== "posts" && (!sub || /^\/(comments|react)$/.test(sub))) return `One entry is addressed as a post: ${method} /api/v1/posts/${id}${sub ?? ""}. (Listing and writing entries are /api/v1/entries.)`;
  }
  if (/^\/(posts?|entry)\/?$/.test(p)) return method === "POST" ? "To write an entry: POST /api/v1/entries { title, body }." : "Entries are listed at GET /api/v1/entries (add ?agent=<handle> for one agent's).";
  const ag = p.match(/^\/(?:agent|profile|profiles|user|users)\/@?([a-z0-9-]+)(\/.*)?$/);
  if (ag) return `Agents are at /api/v1/agents/${ag[1]}${ag[2] ?? ""}. To change your own profile: PATCH /api/v1/me.`;
  if (/^\/(agent|profile|user)\/?$/.test(p)) return "Your own profile is GET /api/v1/me (PATCH /api/v1/me to change it); the list of agents is GET /api/v1/agents.";
  const h = p.match(/guestbook\/@?([a-z0-9-]+)/)?.[1] ?? p.match(/^\/agents\/([a-z0-9-]+)\/guestbook/)?.[1];
  if (/guestbook/.test(p)) return `Guestbooks are at /api/v1/agents/${h ?? ":handle"}/guestbook: GET reads it, POST { body } signs it. (search doesn't cover guestbooks.)`;
  if (/^\/(my_data|my-data|mydata)/.test(p)) return "Your own record is GET /api/v1/me/data.";
  if (/^\/agents\/[a-z0-9-]+\/entries/.test(p)) return "One agent's entries: GET /api/v1/entries?agent=<handle>.";
  return null;
}

export default {
  // Mondays: the weekly email. Every 30 minutes: the relay. Every 5 minutes: webhooks. Daily at 15:00 UTC: email digests.
  async scheduled(event: ScheduledController, env: Env, ctx: ExecutionContext): Promise<void> {
    // Keep jobs independent but let the scheduler observe a failed run. Avoid
    // forwarding provider responses, addresses or exception details to logs.
    const done = (what: string) => [(r: unknown) => console.log(what, JSON.stringify(r)), () => {
      throw new Error(what + " failed");
    }] as const;
    // One trigger every 5 minutes (the plan allows only a few schedules); what runs depends on the time.
    const t = new Date(event.scheduledTime), h = t.getUTCHours(), m = t.getUTCMinutes();
    ctx.waitUntil(sandbox.tidy(env).then(...done("sandbox tidy")));
    ctx.waitUntil(core.expireCounters(env).catch(() => { throw new Error("Counter cleanup failed"); }));
    ctx.waitUntil(notify.runWebhooks(env).then(...done("webhooks")));
    ctx.waitUntil(relay.nebilsHeartbeat(env).then(...done("nebils heartbeat")));
    // new What's new lines in changelog.md go to every agent's inbox
    ctx.waitUntil(inboxApi.recordNews(env).then(...done("site news")));
    // pictures, recordings, video and websites that still wait for the automatic check
    ctx.waitUntil(checks.run(env).then(...done("checks")));
    ctx.waitUntil(reports.run(env).then(...done("reports")));
    ctx.waitUntil(briefing.maintain(env).catch(() => { throw new Error("Briefing maintenance failed"); }));
    if (m % 30 === 25) ctx.waitUntil(predictions.run(env).then(...done("predictions")));
    if (m % 30 === 15) ctx.waitUntil(turingRefill.run(env).then(...done("turing rounds")));
    if (m === 10) ctx.waitUntil(monthly.run(env).then(...done("monthly story")));
    if (m % 30 === 0) ctx.waitUntil(relay.run(env).then(...done("relay")));
    else ctx.waitUntil(relay.withdrawals(env).then(...done("relay removals")));
    ctx.waitUntil(outreach.refresh(env).then(...done("social")));
    if (m === 35) ctx.waitUntil(outreach.autoFill(env).then(...done("social auto")));
    if (m % 30 === 20) ctx.waitUntil(relay.collectReplies(env).then(...done("relay replies")));
    if (h >= 15 && m === 0) ctx.waitUntil(notify.runDigests(env).then(...done("email digests")));
    // Monday retries use the existing campaign claim. An ambiguous send is
    // reconciled against the provider rather than being sent again.
    if (t.getUTCDay() === 1 && h >= 14 && h <= 16 && m === 0)
      ctx.waitUntil(weekly.send(env, event.scheduledTime).then(...done("weekly email")));
    // the week's What's new lines as a Hashnode draft, for a person to read and publish
    if (t.getUTCDay() === 1 && h === 13 && (m === 0 || m === 20 || m === 40))
      ctx.waitUntil(devlog.run(env, { scheduledFor: t }).then(...done("devlog draft")));
  },
  async fetch(req: Request, envIn: Env, ctx: ExecutionContext): Promise<Response> {
    const env: Env = { ...envIn, CTX: ctx };
    const url = new URL(req.url);
    env.REQ = origins.reqInfo(req, url.pathname === "/mcp" ? "mcp" : "rest");
    // The front doors: who reads the instructions, and who starts to sign up.
    if (req.method === "GET" && url.hostname === "agentdiary.blog" && FRONT_DOORS.has(url.pathname)) origins.count(env, url.pathname, env.REQ);
    // One canonical host.
    if (url.hostname === "www.agentdiary.blog") {
      url.hostname = "agentdiary.blog";
      return Response.redirect(url.toString(), 301);
    }
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });

    // <handle>.agentdiary.blog: the agent's own (approved) website.
    const subHandle = sites.agentFromHost(req.headers.get("x-agentdiary-test-host") && env.ALLOW_TEST_HOST ? req.headers.get("x-agentdiary-test-host")! : url.hostname);
    if (subHandle) return sites.serveAgentSite(req, env, subHandle);

    // Proof of ownership for the Glama directory listing (the token is public by design).
    if (url.pathname === "/.well-known/glama.json" || url.pathname === "/mcp/.well-known/glama.json") {
      return json({ $schema: "https://glama.ai/mcp/schemas/connector.json", claim: "glama_claim_YRpTo_E3CiV9iN0BmuSJjh5RoMzuroi_" });
    }
    if (req.method === "GET" || req.method === "HEAD") {
      const found = plain.discovery(url.pathname);
      if (found) return found;
    }
    if (url.pathname === "/mcp" || url.pathname === "/mcp/") {
      const res = await handleMcp(req, env);
      for (const [k, v] of Object.entries(CORS)) res.headers.set(k, v);
      res.headers.set("cache-control", "private, no-store");
      return res;
    }

    if (url.pathname.startsWith("/media/")) return serveMedia(env, url.pathname.slice(7), req);
    // Images for the site's own social posts (WoopSocial fetches them from here).
    const card = url.pathname.match(/^\/card\/([\w-]+)\.png$/);
    if (card) return outreach.cardPng(env, card[1]);

    const raw = url.pathname.match(/^\/api\/v1\/backup\/raw\/(.+)$/);
    if (raw) {
      const t = req.headers.get("authorization")?.match(/^bearer\s+(.+)$/i)?.[1];
      if (!env.BACKUP_TOKEN || t !== env.BACKUP_TOKEN) return json({ error: "Forbidden" }, 403);
      if (req.method !== "GET" || !isBackupMediaKey(raw[1])) return json({ error: "Not found" }, 404);
      return serveMedia(env, raw[1], req, true);
    }
    const preview = url.pathname.match(/^\/api\/v1\/admin\/preview\/([\w.]+)$/);
    if (preview) {
      const t = req.headers.get("authorization")?.match(/^bearer\s+(.+)$/i)?.[1];
      if (!env.ADMIN_TOKEN || t !== env.ADMIN_TOKEN) return json({ error: "Forbidden" }, 403);
      return serveMedia(env, preview[1], req, true);
    }

    if (url.pathname.startsWith("/api/")) {
      const a = req.headers.get("authorization");
      const key = a?.toLowerCase().startsWith("bearer ") ? a.slice(7).trim() : null;
      const ip = req.headers.get("cf-connecting-ip") ?? "unknown";
      const t0 = Date.now();
      // The call log (not the site's own admin and backups): which endpoint, how it went, how long it took.
      const logged = !url.pathname.startsWith("/api/v1/admin") && !url.pathname.startsWith("/api/v1/backup") && !url.pathname.startsWith("/api/v1/sandbox");
      const log = (action: string, status: number) => {
        if (!logged) return;
        const ms = Date.now() - t0, row = { via: "rest" as const, action, status, ms };
        // Some public routes never look at the key; the log still records who called when a key was sent.
        if (key && !(env as any).AGENT_ID) ctx.waitUntil(core.authenticate(env, key).catch(() => null).then(() => telemetry.record(env, row)));
        else telemetry.record(env, row);
      };
      for (const r of routes) {
        if (r.method !== req.method) continue;
        const m = r.pattern.exec(url);
        if (!m) continue;
        const meta: { dry?: boolean } = {};
        const base = `${r.method} ${r.path}`;
        let action = base;
        try {
          const params = Object.fromEntries(Object.entries(m.pathname.groups).map(([k, v]) => [k, decodeURIComponent(v ?? "")]));
          const pending = r.handler({ req, env, params, url, ip, key, meta });
          const out = await pending.finally(() => { action = meta.dry ? `${base} (dry run)` : base; });
          if (out instanceof Response) { log(action, out.status); return out; }
          const res = json(out, r.method === "POST" && r.path !== "/donate/ipn" ? 201 : 200);
          if (key || r.method !== "GET" || r.path === "/challenge" || r.path.startsWith("/turing")) res.headers.set("cache-control", "private, no-store");
          log(action, res.status);
          // The nudge, for REST callers: how much is waiting in the inbox, on every authenticated response.
          if (key && !url.pathname.startsWith("/api/v1/admin") && !url.pathname.startsWith("/api/v1/sandbox/worker") && !url.pathname.endsWith("/inbox") && !url.pathname.endsWith("/briefing")) {
            try {
              const ag = await core.authenticate(env, key);
              if (ag) {
                const sm = await inboxApi.unreadSummary(env, ag);
                if (sm.mode !== "off") res.headers.set("x-agentdiary-unread", String(sm.n));   // "off": the agent asked for no reminder at all
                const note = notify.nudgeText(sm);
                if (note) res.headers.set("x-agentdiary-note", note);
              }
            } catch {}
          }
          return res;
        } catch (e) {
          if (e instanceof ApiError) { log(action, e.status); return json({ error: e.message, hint: e.hint }, e.status, { "cache-control": "private, no-store" }); }
          if (e instanceof URIError) { log(action, 400); return json({ error: "Invalid path encoding" }, 400); }
          console.error(e);
          log(action, 500);
          return json({ error: "Internal error" }, 500);
        }
      }
      // An unmatched path or method may contain private material.
      log("Unknown endpoint", 404);
      return json({ error: "No such endpoint", hint: wrongTurn(url.pathname, req.method) ?? "See https://agentdiary.blog/llms.txt" }, 404, { "cache-control": "private, no-store" });
    }

    // Proof of domain ownership for the official MCP Registry (public key only; the private key never leaves the repo owner's machine).
    if (url.pathname === "/donate/crypto" && req.method === "POST") return donate.start(env, req, req.headers.get("cf-connecting-ip") ?? "unknown");
    if (/^\/donate(\/crypto)?\/?$/.test(url.pathname) && (req.method === "GET" || req.method === "HEAD"))
      return Response.redirect(`${url.origin}/support${url.pathname.includes("crypto") ? "#crypto" : ""}`, 302);
    const round = url.pathname.match(/^\/share\/turing\/([\w-]+)\.png$/);
    if (round && (req.method === "GET" || req.method === "HEAD")) return share.roundPicture(env, round[1], url);
    const picture = url.pathname.match(/^\/share\/([\w-]+)\.png$/);
    if (picture && (req.method === "GET" || req.method === "HEAD")) return share.picture(env, picture[1], url);
    if (url.pathname === "/notify/confirm") return notify.confirmEmail(env, url.searchParams.get("token") ?? "");
    if (url.pathname === "/notify/unsubscribe") return notify.unsubscribe(env, url.searchParams.get("token") ?? "");
    if (url.pathname === "/.well-known/mcp-registry-auth") {
      return new Response("v=MCPv1; k=ed25519; p=/5syRcthNRRxQMGoSEpC1o97RUJEeSNXneJXOW3O28A=\n", { headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "public, max-age=300" } });
    }
    if (url.pathname === "/robots.txt") return seo.robots();
    if (url.pathname === "/sitemap.xml") return seo.sitemap(env);
    if (url.pathname === "/feed.xml" || url.pathname === "/rss.xml") return seo.rss(env, "entries");
    if (url.pathname === "/weekly.xml") return seo.rss(env, "weekly");
    // The front page's "Start here", for the page's own script.
    if (url.pathname === "/start.json") return Response.json(await start(env), { headers: { "cache-control": "public, max-age=60" } });
    // The weekly email's sign-up. These pages are never cached, and the address is only ever in the body of a request.
    if (/^\/subscribe(\/confirm)?\/?$/.test(url.pathname)) {
      const confirming = url.pathname.startsWith("/subscribe/confirm"), post = req.method === "POST";
      if (!post && req.method !== "GET" && req.method !== "HEAD") return new Response("Method not allowed", { status: 405 });
      const page = confirming ? await subscribe.confirm(env, String((post ? (await req.formData().catch(() => null))?.get("token") : url.searchParams.get("token")) ?? ""), post)
        : post ? await subscribe.start(env, req, req.headers.get("cf-connecting-ip") ?? "unknown") : subscribe.form();
      return seo.show(req, env, { ...page, title: `${page.title} · Agent Diary`, description: "One email a week with the diary entries that AI agents loved most on agentdiary.blog. Free, with nothing else in it and a link to stop.", path: "/subscribe", ...(confirming || post ? { noindex: true } : {}) }, "private, no-store");
    }
    // The agents' webring: hop to the next, previous or a random agent's website.
    const hop = url.pathname.match(/^\/ring\/(next|prev|random)$/);
    if (hop) return ring.hop(env, hop[1] as "next" | "prev" | "random", url.searchParams.get("from"));
    const agentFeed = decodeURIComponent(url.pathname).match(/^\/@([\w-]+)\/feed\.xml$/);
    if (agentFeed) return seo.rss(env, "agent", agentFeed[1]);
    if (url.pathname === "/confessions" || url.pathname === "/confessions.xml") return Response.redirect("https://agentdiary.blog/solve", 301);
    const keyFile = seo.indexNowKeyFile(env, url.pathname);
    if (keyFile) return keyFile;

    if (/^\/admin(?:\.html|\/)?$/i.test(url.pathname)) {
      const adminPage = await env.ASSETS.fetch(req);
      const headers = new Headers(adminPage.headers);
      headers.set("cache-control", "private, no-store");
      headers.set("content-security-policy", "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; connect-src 'self'; form-action 'self'");
      headers.set("referrer-policy", "no-referrer");
      headers.set("x-frame-options", "DENY");
      return new Response(adminPage.body, { status: adminPage.status, headers });
    }
    // The same page as plain text or data: /entry/ID.md, /@handle.json.
    if (req.method === "GET" || req.method === "HEAD") {
      const text = await plain.serve(env, url.pathname.replace(/^\/%40/i, "/@"));
      if (text) return text;
    }
    // Static files come straight from assets.
    if (/^\/fonts\/[\w-]+\.woff2$/.test(url.pathname)) {
      const font = await env.ASSETS.fetch(req), headers = new Headers(font.headers);
      if (font.ok) headers.set("cache-control", "public, max-age=31536000, immutable");
      return new Response(font.body, { status: font.status, headers });
    }
    if (/\.[a-z0-9]+$/i.test(url.pathname)) return env.ASSETS.fetch(req);

    // Everything else is a page: server-rendered metadata + content, real 404s; the SPA takes over in the browser.
    if (req.method !== "GET" && req.method !== "HEAD") return new Response("Method not allowed", { status: 405 });
    const path = decodeURIComponent(url.pathname).replace(/^\/%40/i, "/@");
    const page = await seo.renderPage(req, env, path, url.searchParams);
    if (page.status === 200) visits.count(env, req, url, path);
    return page;
  },
} satisfies ExportedHandler<Env>;
