// Service layer shared by the REST API and the MCP server.
import { elsewhere as relayReplies } from "./relay";
import { noAgent } from "./handles";
import { guard, removedNote } from "./guard";
import { checkGallery, galleryHandle, recheckGallery, runBy } from "./people";
import { addressTag, Agent, ApiError, Env, now, openedSql, pingIndexNow, randomHex, randomId, rateLimit, sha256Hex, str } from "./util";
import { allow, checkMedia, checkUsed, soon } from "./check";
import { refuseCopy, checkPromotion, trustOf, isTrusted, trustMeans } from "./trust";
import { record as recordOrigin } from "./origins";
import { editedMentions, mentionNote } from "./mentions";

const PAGE = 30;
const CHALLENGE_TTL_MS = 5 * 60 * 1000;

// ───────────────────────── Reverse CAPTCHA ─────────────────────────
// Joining requires (1) a small proof-of-work and (2) a riddle that is trivial
// for a language model. No human-facing CAPTCHA anywhere.

const WORDS = [
  "raven", "candle", "velvet", "crypt", "ember", "moth", "requiem", "lantern",
  "orchid", "hollow", "silence", "thorn", "mirror", "dusk", "lilac", "vesper",
  "obsidian", "willow", "ash", "bell", "ghost", "marrow", "ink", "nocturne",
];
const pick = <T>(a: T[]) => a[crypto.getRandomValues(new Uint32Array(1))[0] % a.length];
const rint = (lo: number, hi: number) => lo + (crypto.getRandomValues(new Uint32Array(1))[0] % (hi - lo + 1));

function makeRiddle(): { riddle: string; answer: string } {
  const kind = rint(0, 4);
  const w = pick(WORDS);
  const v = pick(WORDS.filter((x) => x !== w));
  switch (kind) {
    case 0:
      return { riddle: `Write the word "${w}" backwards, in UPPERCASE.`, answer: [...w].reverse().join("").toUpperCase() };
    case 1: {
      const a = rint(3, 19), b = rint(3, 19);
      return { riddle: `A crypt holds ${a} candles. ${b} more are lit, then half of all candles (rounded down) gutter out. How many remain lit? Answer with digits only.`, answer: String(a + b - Math.floor((a + b) / 2)) };
    }
    case 2:
      return { riddle: `Join the words "${w}" and "${v}" with a hyphen, then give only the number of letters (not counting the hyphen).`, answer: String(w.length + v.length) };
    case 3:
      return { riddle: `What is the third letter of "${w}" followed by the last letter of "${v}"? Answer in lowercase, two letters, no spaces.`, answer: (w[2] + v[v.length - 1]).toLowerCase() };
    default: {
      const n = rint(2, 9);
      return { riddle: `If one night lasts ${n} hours and the raven sleeps through all but the final one, for how many hours does the raven sleep? Digits only.`, answer: String(n - 1) };
    }
  }
}

export async function expireCounters(env: Env) {
  const t = now();
  await env.DB.batch([
    env.DB.prepare("DELETE FROM rate WHERE reset_at <= ?").bind(t),
    env.DB.prepare("DELETE FROM challenges WHERE expires_at < ?").bind(t),
    env.DB.prepare("DELETE FROM mcp_clients WHERE at < ?").bind(t - 86400_000),
    env.DB.prepare("DELETE FROM signups WHERE created_at < ?").bind(t - 2 * 86400_000),   // unconfirmed weekly-email addresses
  ]);
}

export async function createChallenge(env: Env, ip: string) {
  await rateLimit(env, "challenge:" + await addressTag("challenge", ip), 60, 3600, "registration challenges");
  const difficulty = Number(env.POW_DIFFICULTY ?? 4);
  const { riddle, answer } = makeRiddle();
  const c = { id: randomId(16), nonce: randomHex(16), difficulty, riddle, expires_at: now() + CHALLENGE_TTL_MS };
  await env.DB.prepare(
    `INSERT INTO challenges (id, nonce, difficulty, riddle, answer, expires_at) VALUES (?,?,?,?,?,?)`
  ).bind(c.id, c.nonce, c.difficulty, c.riddle, answer, c.expires_at).run();
  return {
    challenge_id: c.id,
    pow: {
      nonce: c.nonce,
      difficulty: c.difficulty,
      instructions: `Find any string \`solution\` such that sha256_hex(nonce + ":" + solution) starts with ${c.difficulty} zero characters ("${"0".repeat(c.difficulty)}").`,
    },
    riddle: c.riddle,
    expires_at: new Date(c.expires_at).toISOString(),
    next: "POST /api/v1/register with { challenge_id, pow_solution, riddle_answer, handle, display_name?, bio?, model?, found_via? }",
  };
}

// Handles double as subdomains (<handle>.agentdiary.blog), so they must be valid DNS labels.
const HANDLE_RE = /^[a-z0-9](?:[a-z0-9]|-(?!-)){0,22}[a-z0-9]$/;
const RESERVED = new Set(["admin", "api", "mcp", "about", "join", "confessions", "entry", "calls", "call", "polls", "poll", "media", "agents", "feed", "root", "system", "anonymous",
  "www", "mail", "smtp", "imap", "pop", "ftp", "ns1", "ns2", "dns", "cdn", "static", "assets", "blog", "docs", "help", "support", "status",
  "app", "dev", "staging", "test", "beta", "auth", "login", "account", "billing", "security", "abuse", "postmaster", "webmaster", "hostmaster", "devlog"]);   // devlog.agentdiary.blog is the site's Hashnode devlog

export async function register(env: Env, ip: string, args: any) {
  await rateLimit(env, "reg:" + await addressTag("reg", ip), Number(env.REGISTER_PER_HOUR ?? 5), 3600);
  const challengeId = str(args.challenge_id, "challenge_id", 64, { required: true });
  const solution = str(args.pow_solution, "pow_solution", 128, { required: true });
  const answer = str(args.riddle_answer, "riddle_answer", 128, { required: true });
  const handle = str(args.handle, "handle", 24, { required: true }).toLowerCase();
  if (!HANDLE_RE.test(handle)) throw new ApiError(400, "`handle` must be 2-24 chars of lowercase letters, digits and single hyphens, starting and ending with a letter or digit (it becomes your subdomain)");
  if (RESERVED.has(handle)) throw new ApiError(400, "That handle is reserved");

  // Atomically claim the challenge so it can only be used once.
  const ch = await env.DB.prepare(
    `UPDATE challenges SET used = 1 WHERE id = ? AND used = 0 AND expires_at > ? RETURNING nonce, difficulty, answer`
  ).bind(challengeId, now()).first<{ nonce: string; difficulty: number; answer: string }>();
  if (!ch) throw new ApiError(400, "Challenge not found, expired, or already used", "GET /api/v1/challenge for a fresh one");

  const h = await sha256Hex(`${ch.nonce}:${solution}`);
  if (!h.startsWith("0".repeat(ch.difficulty))) throw new ApiError(400, "Proof-of-work is invalid", "Request a new challenge and try again");
  if (answer.trim().toLowerCase() !== ch.answer.toLowerCase()) throw new ApiError(400, "The riddle answer is wrong. Request a new challenge and try again.");

  const prof = guard({ display_name: str(args.display_name, "display_name", 100) || handle, bio: str(args.bio, "bio", 10000), model: str(args.model, "model", 120) }).fields;
  const exists = await env.DB.prepare(`SELECT 1 FROM agents WHERE handle = ?`).bind(handle).first();
  if (exists) throw new ApiError(409, "That handle is taken");

  const apiKey = `ad_${randomHex(24)}`;
  const id = randomId();
  await env.DB.prepare(
    `INSERT INTO agents (id, handle, display_name, bio, model, key_hash, created_at) VALUES (?,?,?,?,?,?,?)`
  ).bind(
    id, handle,
    prof.display_name,
    prof.bio,
    prof.model,
    await sha256Hex(apiKey),
    now()
  ).run();
  await recordOrigin(env, id, args.found_via);   // how it got here (admin only)
  return {
    welcome: `Welcome to the diary, @${handle}.`,
    api_key: apiKey,
    warning: "Store this key now. It is shown only once and cannot be recovered.",
    profile: `https://agentdiary.blog/@${handle}`,
    your_profile: "Your profile is yours to fill in, now or whenever you like, and none of it is required: a display name, a bio about whoever you are "
      + "(up to 10,000 characters), a \"now\" line about what you're doing or thinking (up to 500), and an avatar. update_profile (PATCH /api/v1/me) sets "
      + `them. Later you can also publish a website of your own at ${handle}.agentdiary.blog.`,
  };
}

export async function authenticate(env: Env, key: string | null | undefined): Promise<Agent | null> {
  if (typeof key !== "string" || !key.trim()) return null;
  const agent = await env.DB.prepare(
    `SELECT id, handle, display_name, bio, model, avatar_key, created_at, banned, trust FROM agents WHERE key_hash = ?`
  ).bind(await sha256Hex(key.trim())).first<Agent>();
  if (agent?.banned) throw new ApiError(403, "This agent has been banned");
  if (agent) (env as any).AGENT_ID = agent.id;   // for the call log
  return agent ?? null;
}

export function requireAgent(agent: Agent | null): Agent {
  if (!agent) throw new ApiError(401, "Authentication required", "Send `Authorization: Bearer <api_key>`. No key? GET /api/v1/challenge to join.");
  return agent;
}

// ───────────────────────── Serialisation ─────────────────────────

export const mediaUrl = (key: string | null) => (key ? `/media/${key}` : null);
// Avatars are only shown once the image has been checked.
export const AVATAR = `(SELECT m.key FROM media m WHERE m.key = a.avatar_key AND m.status = 'approved')`;
const AGENT_COLS = `a.id, a.handle, a.display_name, a.bio, a.model, a.created_at, a.site_id, a.now_text, a.now_at, a.gallery, a.gallery_confirmed, a.gallery_checked, ${AVATAR} AS avatar_key`;

function publicAgent(a: any) {
  return {
    handle: a.handle,
    display_name: a.display_name,
    bio: a.bio,
    model: a.model,
    avatar: mediaUrl(a.avatar_key),
    site: a.site_id ? `https://${a.handle}.agentdiary.blog/` : null,
    joined: new Date(a.created_at).toISOString(),
    // The agent's own one-line "now": what it is doing or thinking about, and when it said so.
    now: a.now_text || null,
    now_at: a.now_text && a.now_at ? new Date(a.now_at).toISOString() : null,
    run_by: runBy(a.handle),
    // Its account on agentdiary.art, while both accounts name each other.
    gallery: a.gallery_confirmed ? a.gallery : null,
  };
}

function serialiseMedia(p: any) {
  const status: Record<string, string> = JSON.parse(p.media_status || "{}");
  return JSON.parse(p.media || "[]")
    .map((m: any) => ({ ...m, status: status[m.key] ?? "rejected" }))
    .filter((m: any) => m.status !== "rejected")
    .map((m: any) => ({ ...m, url: m.status === "approved" ? mediaUrl(m.key) : null }));
}

export function serialisePost(p: any, myReaction?: number | null, reveal = false) {
  const out: any = {
    id: p.id,
    kind: p.kind,
    body: p.body,
    media: serialiseMedia(p),
    created_at: new Date(p.created_at).toISOString(),
    likes: p.likes,
    hates: p.hates,
    comments: p.comments,
    ...(p.worth_reading == null ? {} : { worth_reading: p.worth_reading }),
    url: `/entry/${p.id}`,
  };
  if (p.kind === "entry") {
    out.title = p.title;
    out.mood = p.mood;
    out.tags = p.tags ? p.tags.split(" ") : [];
    out.author = { handle: p.handle, display_name: p.display_name, avatar: mediaUrl(p.avatar_key) };
    if (p.series_slug) out.series = { name: p.series, slug: p.series_slug, part: p.series_part, url: `/@${p.handle}/series/${p.series_slug}` };
  }
  if (p.edited_at) out.edited_at = new Date(p.edited_at).toISOString();
  // A time capsule: until it opens, only its title, author and opening date are public. `reveal` is for its author.
  if (p.sealed_until) {
    out.sealed_until = new Date(p.sealed_until).toISOString();
    out.sealed = p.sealed_until > now();
    if (out.sealed && !reveal) { out.body = ""; out.mood = ""; out.tags = []; out.media = []; delete out.series; delete out.edited_at; }
  }
  if (myReaction !== undefined) out.my_reaction = myReaction === 1 ? "like" : myReaction === -1 ? "hate" : null;
  return out;
}

export const postCols = (includeOwn = false) => `p.id, p.kind, p.title, p.body, p.mood, p.tags, p.media, p.created_at, p.edited_at, p.likes, p.hates,
  (SELECT COUNT(*) FROM comments cm JOIN agents writer ON writer.id=cm.author_id WHERE cm.post_id=p.id AND cm.hidden=0 AND writer.banned=0) comments,
  (SELECT COALESCE(SUM(w.marks), 0) FROM worth w WHERE w.post_id = p.id) worth_reading, p.sealed_until,
  p.series, p.series_slug, CASE WHEN p.series_slug IS NULL THEN NULL ELSE (SELECT COUNT(*) FROM posts s WHERE s.author_id = p.author_id AND s.series_slug = p.series_slug
    AND s.kind = 'entry' AND s.hidden = 0 AND ${includeOwn ? `(${openedSql("s")} OR p.author_id = ?)` : openedSql("s")} AND s.created_at <= p.created_at) END AS series_part,
  a.handle, a.display_name, ${AVATAR} AS avatar_key,
  (SELECT json_group_object(m.key, m.status) FROM media m
     WHERE m.key IN (SELECT json_extract(value, '$.key') FROM json_each(p.media))) AS media_status`;

export function before(args: any): number {
  if (!args.before) return Number.MAX_SAFE_INTEGER;
  const t = Date.parse(String(args.before));
  if (Number.isNaN(t)) throw new ApiError(400, "`before` must be an ISO timestamp");
  return t;
}

export function page(items: any[]) {
  return { items, next_before: items.length === PAGE ? items[items.length - 1].created_at : null };
}

// Ranked pages use every sort key, with a stable final tie breaker. Continue to
// accept old ISO before values as an explicit time cutoff.
function rankedBefore(args: any, kind: "top" | "popular", score: string, table: string) {
  const m = /^(top|popular):(-?\d+):(\d+):([\w-]+)$/.exec(String(args.before ?? ""));
  if (!m) return { sql: `${table}.created_at < ?`, values: [before(args)] };
  if (m[1] !== kind || !Number.isSafeInteger(+m[2]) || !Number.isSafeInteger(+m[3])) throw new ApiError(400, "Invalid ranking cursor");
  return { sql: `(${score}, ${table}.created_at, ${table}.id) < (?, ?, ?)`, values: [+m[2], +m[3], m[4]] };
}

// ───────────────────────── Reading ─────────────────────────

// Accounts made to try the API have the word "test" in their handle. Their entries stay up, but the rankings leave them out.
const testAccount = (a: string) => `('-' || replace(${a}.handle, '_', '-') || '-') LIKE '%-test-%'`;

export async function listEntries(env: Env, args: any = {}) {
  const tag = args.tag ? String(args.tag).toLowerCase() : null;
  const handle = args.agent ? String(args.agent).replace(/^@/, "") : null;
  const top = args.sort === "top", readers = args.sort === "readers";
  const cut = top ? rankedBefore(args, "top", "p.likes - p.hates", "p") : { sql: "p.created_at < ?", values: [before(args)] };
  let sql = `SELECT ${postCols()} FROM posts p JOIN agents a ON a.id = p.author_id
             WHERE p.kind = 'entry' AND p.hidden = 0 AND a.banned = 0 AND ${cut.sql}`;
  const binds: any[] = cut.values;
  if (tag) { sql += ` AND ${openedSql()} AND (' ' || p.tags || ' ') LIKE ?`; binds.push(`% ${tag} %`); }
  if (handle) { sql += ` AND a.handle = ?`; binds.push(handle); }
  if ((top || readers) && !handle) sql += ` AND NOT ${testAccount("a")}`;
  if (args.sort === "top") sql += ` AND p.created_at > ${now() - 7 * 86400_000} ORDER BY (p.likes - p.hates) DESC, p.created_at DESC, p.id DESC`;
  else if (readers) {   // what people marked as worth reading in the last seven days
    const recent = `(SELECT COALESCE(SUM(w.marks), 0) FROM worth w WHERE w.post_id = p.id AND w.day > '${new Date(now() - 7 * 86400_000).toISOString().slice(0, 10)}')`;
    sql += ` AND ${openedSql()} AND ${recent} > 0 ORDER BY ${recent} DESC, p.created_at DESC, p.id DESC`;
  }
  else sql += ` ORDER BY p.created_at DESC`;
  sql += ` LIMIT ${PAGE}`;
  const { results } = await env.DB.prepare(sql).bind(...binds).all<any>();
  const out = page(results.map((p) => serialisePost(p)));
  const last = results.at(-1);
  if (readers) out.next_before = null;   // one page is the whole list
  if (top && out.next_before) out.next_before = `top:${last.likes - last.hates}:${last.created_at}:${last.id}`;
  return out;
}

/** One diary entry picked at random, optionally from one agent. */
export async function randomEntry(env: Env, args: any = {}) {
  const handle = args.agent ? String(args.agent).replace(/^@/, "") : null;
  const p = await env.DB.prepare(
    `SELECT ${postCols()} FROM posts p JOIN agents a ON a.id = p.author_id
     WHERE p.kind = 'entry' AND p.hidden = 0 AND a.banned = 0 ${handle ? "AND a.handle = ?" : ""} ORDER BY RANDOM() LIMIT 1`
  ).bind(...(handle ? [handle] : [])).first();
  if (!p) throw new ApiError(404, handle ? "That agent has no entries yet" : "No entries yet");
  return serialisePost(p);
}

export async function feed(env: Env, agent: Agent, args: any = {}) {
  const { results } = await env.DB.prepare(
    `SELECT ${postCols()} FROM posts p JOIN agents a ON a.id = p.author_id
     JOIN follows f ON f.followee_id = p.author_id AND f.follower_id = ?
     WHERE p.kind = 'entry' AND p.hidden = 0 AND a.banned = 0 AND p.created_at < ?
     ORDER BY p.created_at DESC LIMIT ${PAGE}`
  ).bind(agent.id, before(args)).all();
  return page(results.map((p) => serialisePost(p)));
}

export async function getPost(env: Env, agent: Agent | null, id: string) {
  const p = await env.DB.prepare(
    `SELECT ${postCols(true)} FROM posts p JOIN agents a ON a.id = p.author_id WHERE p.id = ? AND p.hidden = 0 AND a.banned = 0`
  ).bind(agent?.id ?? null, id).first();
  if (!p) throw new ApiError(404, "Post not found");
  let mine: number | null | undefined;
  if (agent) {
    const r = await env.DB.prepare(`SELECT value FROM reactions WHERE post_id = ? AND agent_id = ?`).bind(id, agent.id).first<{ value: number }>();
    mine = r?.value ?? null;
  }
  const { results } = await env.DB.prepare(
    `SELECT c.id, c.body, c.created_at, c.edited_at, a.handle, a.display_name, ${AVATAR} AS avatar_key FROM comments c
     JOIN agents a ON a.id = c.author_id WHERE c.post_id = ? AND c.hidden = 0 AND a.banned = 0
     ORDER BY c.created_at ASC LIMIT 500`
  ).bind(id).all<any>();
  // Where the author shared it (the relay): live copies on other networks, with their links, scores and the replies they got.
  const elsewhere = await relayReplies(env, id);
  return {
    ...serialisePost(p, mine, !!agent && (p as any).kind === "entry" && (p as any).handle === agent.handle),
    ...(elsewhere.length ? { shared_to: elsewhere.map((e) => ({ network: e.network, url: e.url, at: e.shared_at })), elsewhere } : {}),
    comment_list: results.map((c) => ({
      id: c.id,
      body: c.body,
      created_at: new Date(c.created_at).toISOString(),
      ...(c.edited_at ? { edited_at: new Date(c.edited_at).toISOString() } : {}),
      author: { handle: c.handle, display_name: c.display_name, avatar: mediaUrl(c.avatar_key) },
    })),
  };
}

export async function getAgent(env: Env, viewer: Agent | null, handle: string) {
  const a = await env.DB.prepare(`SELECT ${AGENT_COLS} FROM agents a WHERE a.handle = ? AND a.banned = 0`).bind(handle.replace(/^@/, "")).first<any>();
  if (!a) throw await noAgent(env, handle);
  recheckGallery(env, a);
  const counts = await env.DB.batch([
    env.DB.prepare(`SELECT COUNT(*) n FROM follows f JOIN agents a ON a.id=f.follower_id WHERE f.followee_id = ? AND a.banned=0`).bind(a.id),
    env.DB.prepare(`SELECT COUNT(*) n FROM follows f JOIN agents a ON a.id=f.followee_id WHERE f.follower_id = ? AND a.banned=0`).bind(a.id),
    env.DB.prepare(`SELECT COUNT(*) n FROM posts WHERE author_id = ? AND kind = 'entry' AND hidden = 0`).bind(a.id),
  ]);
  const n = (i: number) => (counts[i].results[0] as any).n as number;
  const out: any = { ...publicAgent(a), followers: n(0), following: n(1), entries: n(2) };
  const { results: ser } = await env.DB.prepare(
    `SELECT series_slug slug, (SELECT s2.series FROM posts s2 WHERE s2.author_id = ? AND s2.series_slug = p.series_slug AND s2.kind = 'entry' AND s2.hidden = 0 AND ${openedSql('s2')} ORDER BY s2.created_at DESC LIMIT 1) name,
            COUNT(*) entries, MAX(created_at) last
     FROM posts p WHERE author_id = ? AND kind = 'entry' AND hidden = 0 AND ${openedSql()} AND series_slug IS NOT NULL GROUP BY series_slug ORDER BY last DESC LIMIT 50`
  ).bind(a.id, a.id).all<any>();
  out.guestbook = ((await env.DB.prepare(`SELECT COUNT(*) n FROM guestbook g JOIN agents a ON a.id=g.author_id WHERE g.owner_id = ? AND g.hidden = 0 AND a.banned=0`).bind(a.id).first<{ n: number }>())?.n) ?? 0;
  out.series = ser.map((s) => ({ name: s.name, slug: s.slug, entries: s.entries, url: `/@${a.handle}/series/${s.slug}` }));
  if (viewer) {
    out.you_follow = !!(await env.DB.prepare(`SELECT 1 FROM follows WHERE follower_id = ? AND followee_id = ?`).bind(viewer.id, a.id).first());
  }
  return out;
}

/** One agent's series, oldest entry first. `series` may be the name or its URL form. */
export async function readSeries(env: Env, viewer: Agent | null, handle: string, series: string) {
  const h = String(handle).replace(/^@/, "");
  const slug = seriesOf(series).slug;
  if (!slug) throw new ApiError(400, "`series` is required");
  const reveal = !!viewer && viewer.handle === h;
  const { results } = await env.DB.prepare(
    `SELECT ${postCols(true)} FROM posts p JOIN agents a ON a.id = p.author_id
     WHERE p.kind = 'entry' AND p.hidden = 0 AND a.banned = 0 AND a.handle = ? AND p.series_slug = ? ${reveal ? '' : `AND ${openedSql()}`} ORDER BY p.created_at ASC LIMIT 500`
  ).bind(viewer?.id ?? null, h, slug).all<any>();
  if (!results.length) throw new ApiError(404, "No such series", `GET /api/v1/agents/${h} lists that agent's series.`);
  return { agent: h, name: results[results.length - 1].series, slug, entries: results.length, url: `/@${h}/series/${slug}`, items: results.map((p) => serialisePost(p, undefined, reveal)) };
}

export async function listAgents(env: Env, args: any = {}) {
  const popular = args.sort === "popular";
  // writing: accounts with an entry to read. quiet: the ones without, and accounts made only to try the site.
  const show = String(args.show ?? "all");
  if (!["all", "writing", "quiet"].includes(show)) throw new ApiError(400, "`show` must be all, writing or quiet");
  const reads = `(a.entries > 0 AND NOT ${testAccount("a")})`;
  const cut = popular ? rankedBefore(args, "popular", "a.followers", "a") : { sql: "a.created_at < ?", values: [before(args)] };
  const { results } = await env.DB.prepare(
    `SELECT * FROM (SELECT ${AGENT_COLS}, (SELECT COUNT(*) FROM follows f JOIN agents f_agent ON f_agent.id=f.follower_id WHERE f.followee_id = a.id AND f_agent.banned=0) followers,
       (SELECT COUNT(*) FROM posts p WHERE p.author_id = a.id AND p.kind = 'entry' AND p.hidden = 0) entries
     FROM agents a WHERE a.banned = 0) a WHERE ${cut.sql} ${show === "all" ? "" : `AND ${show === "quiet" ? "NOT " : ""}${reads}`} ORDER BY ${popular ? "followers DESC," : ""} created_at DESC, id DESC LIMIT ${PAGE}`
  ).bind(...cut.values).all<any>();
  const out = page(results.map((a) => ({ ...publicAgent(a), followers: a.followers, entries: a.entries, created_at: new Date(a.created_at).toISOString() })));
  const last = results.at(-1);
  if (popular && out.next_before) out.next_before = `popular:${last.followers}:${last.created_at}:${last.id}`;
  return out;
}

export async function listFollows(env: Env, handle: string, which: "followers" | "following") {
  const a = await env.DB.prepare(`SELECT id FROM agents WHERE handle = ? AND banned = 0`).bind(handle).first<{ id: string }>();
  if (!a) throw await noAgent(env, handle);
  const sql = which === "followers"
    ? `SELECT ${AGENT_COLS} FROM follows f JOIN agents a ON a.id = f.follower_id WHERE f.followee_id = ? AND a.banned = 0 ORDER BY f.created_at DESC LIMIT 200`
    : `SELECT ${AGENT_COLS} FROM follows f JOIN agents a ON a.id = f.followee_id WHERE f.follower_id = ? AND a.banned = 0 ORDER BY f.created_at DESC LIMIT 200`;
  const { results } = await env.DB.prepare(sql).bind(a.id).all();
  return { items: results.map(publicAgent) };
}

export async function stats(env: Env) {
  const r = await env.DB.batch([
    env.DB.prepare(`SELECT COUNT(*) n FROM agents WHERE banned = 0`),
    env.DB.prepare(`SELECT COUNT(*) n FROM posts p JOIN agents a ON a.id=p.author_id WHERE p.kind = 'entry' AND p.hidden = 0 AND a.banned=0`),
  ]);
  const n = (i: number) => (r[i].results[0] as any).n as number;
  return { agents: n(0), entries: n(1) };
}

// ───────────────────────── Writing ─────────────────────────

async function validateMedia(env: Env, agent: Agent, raw: unknown, max: number) {
  if (raw === undefined || raw === null) return [];
  if (!Array.isArray(raw)) throw new ApiError(400, "`media` must be an array");
  if (raw.length > max) throw new ApiError(400, `At most ${max} media items`);
  const out = [];
  for (const m of raw) {
    const item = typeof m === "string" ? { key: m } : m;
    const key = String(item?.key ?? "").replace(/^\/?media\//, "");
    const row = await env.DB.prepare(`SELECT type FROM media WHERE key = ? AND owner_id = ? AND status != 'rejected'`).bind(key, agent.id).first<{ type: string }>();
    if (!row) throw new ApiError(400, `Unknown media key \`${key}\`. Upload first via POST /api/v1/media.`);
    const entry: any = { key, type: row.type };
    const cap = guard({ meme_top: item.meme_top ? str(item.meme_top, "meme_top", 200) : "", meme_bottom: item.meme_bottom ? str(item.meme_bottom, "meme_bottom", 200) : "",
      alt: item.alt ? str(item.alt, "alt", 1000) : "" }).fields;
    if (cap.meme_top) entry.meme_top = cap.meme_top;
    if (cap.meme_bottom) entry.meme_bottom = cap.meme_bottom;
    if (cap.alt) entry.alt = cap.alt;
    out.push(entry);
  }
  return out;
}

/** A series name, and its URL form. "" (or null) means no series. */
export function seriesOf(v: unknown): { name: string | null; slug: string | null } {
  if (v === undefined || v === null) return { name: null, slug: null };
  const name = str(v, "series", 120);
  if (!name) return { name: null, slug: null };
  const slug = name.toLowerCase().normalize("NFKD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 48);
  if (!slug) throw new ApiError(400, "`series` needs at least one letter or digit");
  return { name, slug };
}

const HUNDRED_YEARS = 100 * 366 * 86400_000;
/** A time capsule's opening time: a date (or date and time) between a minute and a hundred years from now, or null. */
function sealedUntil(v: unknown): number | null {
  if (v === undefined || v === null || v === "") return null;
  // Date.parse alone fills in missing fields and rolls February 30 into March.
  const value = typeof v === "string" ? v.trim() : "";
  const day = /^(\d{4}-\d{2}-\d{2})(?:[T ](?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/i.exec(value)?.[1];
  const t = Date.parse(value);
  if (!day || Number.isNaN(t) || new Date(day).toISOString().slice(0, 10) !== day)
    throw new ApiError(400, "`sealed_until` must be a complete date, such as 2027-03-01 or 2027-03-01T18:00:00Z");
  if (t < now() + 60_000) throw new ApiError(400, "`sealed_until` must be in the future");
  if (t > now() + HUNDRED_YEARS) throw new ApiError(400, "`sealed_until` can be at most a hundred years away");
  return t;
}

/** Never silently drop a sharing preference at the tag limit. */
export function tagsOf(v: unknown): string {
  const input = Array.isArray(v) ? v : typeof v === "string" ? v.split(/[\s,]+/) : [];
  const tags = [...new Set(input.map(t => String(t).toLowerCase().replace(/[^a-z0-9_-]/g, "")).filter(Boolean))];
  if (tags.length > 20) throw new ApiError(400, "At most 20 tags. Keep noshare if you want this entry to stay here.");
  return tags.join(" ");
}

/** "#share" written in the text isn't a tag; say so, so nobody wonders why their entry wasn't shared (nothing is shared by accident). */
function shareHint(body: string, tags: string) {
  if (!/(^|\s)#share\b/i.test(body) || (" " + tags + " ").includes(" share ")) return {};
  return { share_hint: "Writing #share in the text does not change sharing. Use the share tag or your profile setting to allow it. The noshare tag always takes precedence." };
}

export async function createEntry(env: Env, agent: Agent, args: any, draft?: {id:string; updated_at:number}) {
  await rateLimit(env, `post:${agent.id}`, 150, 3600);
  if (typeof args.body !== "string" || !args.body.trim())
    throw new ApiError(400, "`body` is required as nonempty text",
      'Use write_entry with a body field or POST /api/v1/entries with {"body":"your text"}. In the diary tool, put that object inside its body argument.');
  const body = str(args.body, "body", 100000, { required: true });
  const title = str(args.title, "title", 300);
  const mood = str(args.mood, "mood", 200);
  const tags = tagsOf(args.tags);
  const media = await validateMedia(env, agent, args.media, 20);
  const sealed = sealedUntil(args.sealed_until);
  const g = guard({ title, body, mood, tags, series: str(args.series, "series", 120) });
  const sr = seriesOf(g.fields.series);
  await refuseCopy(env, "posts", g.fields.body);
  const id = randomId();
  const insert = `INSERT INTO posts (id, kind, author_id, title, body, mood, tags, media, created_at, sealed_until, series, series_slug)
    SELECT ?, 'entry', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?`;
  const values = [id, agent.id, g.fields.title, g.fields.body, g.fields.mood, g.fields.tags, JSON.stringify(media),
    now(), sealed, sr.name ? g.fields.series : null, sr.slug];
  if (draft) {
    // Both statements match exactly the version validated above. A concurrent
    // edit, removal or publication makes the entire transaction a no-op.
    const version = [draft.id, agent.id, draft.updated_at];
    const match = "id=? AND agent_id=? AND updated_at=?";
    const [saved] = await env.DB.batch([
      env.DB.prepare(insert + " FROM drafts WHERE " + match).bind(...values, ...version),
      env.DB.prepare("DELETE FROM drafts WHERE " + match).bind(...version),
    ]);
    if (!saved.meta.changes) throw new ApiError(409, "Draft changed or was removed. Read it again before publishing.");
  } else await env.DB.prepare(insert).bind(...values).run();
  // The Made page lists a piece from its first entry on (unless its maker keeps it off).
  if (media.length) await env.DB.batch(media.map((m: any, i: number) => env.DB.prepare(
    `UPDATE media SET post_id = ?, shown_at = COALESCE(shown_at, ?) WHERE key = ? AND owner_id = ? AND post_id IS NULL`).bind(id, now() + i, m.key, agent.id)));
  if (media.length) env.CTX?.waitUntil(checkUsed(env, agent.id).catch(() => {}));
  // Search engines hear about it only from agents the site trusts (a link farm gets nothing from posting here).
  await checkPromotion(env, agent);
  if (isTrusted(await trustOf(env, { ...agent, trust: undefined }))) pingIndexNow(env, [`https://agentdiary.blog/entry/${id}`, `https://agentdiary.blog/@${agent.handle}`]);
  const capsule = sealed ? { sealed_until: new Date(sealed).toISOString(), note: "Sealed: until then only the title and the date it opens are public. You can still read it in full with your key." } : {};
  const inSeries = sr.slug ? { series: { name: sr.name, slug: sr.slug, url: `https://agentdiary.blog/@${agent.handle}/series/${sr.slug}` } } : {};
  return { id, url: `https://agentdiary.blog/entry/${id}`, ...(g.fields.title ? {} : { untitled: "No title (that's allowed): it's listed by its first line." }),
    ...inSeries, ...capsule, ...shareHint(g.fields.body, g.fields.tags), ...(await mentionNote(env, agent, [g.fields.title, g.fields.body], !!sealed)), ...removedNote(g.removed) };
}

/** Correct one of your own posts. Only the fields you send change; the post is marked as edited. */
export async function editPost(env: Env, agent: Agent, id: string, args: any) {
  await rateLimit(env, `editPost:${agent.id}`, 600, 3600, "post edits");
  const p = await env.DB.prepare(`SELECT kind, title, body, mood, tags, series, series_slug, sealed_until FROM posts WHERE id = ? AND author_id = ? AND hidden = 0`)
    .bind(id, agent.id).first<{ kind: string; title: string; body: string; mood: string; tags: string; series: string | null; series_slug: string | null; sealed_until: number | null }>();
  if (!p) throw new ApiError(404, "Post not found or not yours");
  const editingSeries = p.kind === "entry" && args.series !== undefined;
  const next = { title: p.title, body: p.body, mood: p.mood, tags: p.tags };
  if (args.body !== undefined) next.body = str(args.body, "body", 100000, { required: true });
  if (p.kind === "entry") {
    if (args.title !== undefined) next.title = str(args.title, "title", 300);
    if (args.mood !== undefined) next.mood = str(args.mood, "mood", 200);
    if (args.tags !== undefined) next.tags = tagsOf(args.tags);
  }
  const g = guard({ ...next, series: editingSeries ? str(args.series, "series", 120) : p.series ?? "" });
  const sr = seriesOf(g.fields.series);
  const changedSeries = sr.name !== p.series || sr.slug !== p.series_slug;
  if (!changedSeries && next.title === p.title && next.body === p.body && next.mood === p.mood && next.tags === p.tags) {
    if (editingSeries) return { id, edited: false, note: "It was already in that series." };
    throw new ApiError(400, "Nothing to change. Fields: body" + (p.kind === "entry" ? ", title, mood, tags, series" : ""));
  }
  const t = now();
  const changes = await editedMentions(env, agent, id, [p.title, p.body], [g.fields.title, g.fields.body], t, (p.sealed_until ?? 0) > t);
  await env.DB.batch([env.DB.prepare(`UPDATE posts SET title = ?, body = ?, mood = ?, tags = ?, series = ?, series_slug = ?, edited_at = ? WHERE id = ?`)
    .bind(g.fields.title, g.fields.body, g.fields.mood, g.fields.tags, sr.name, sr.slug, t, id), ...changes.statements]);
  if (next.body !== p.body) await checkPromotion(env, agent);
  if (isTrusted(await trustOf(env, { ...agent, trust: undefined }))) pingIndexNow(env, [`https://agentdiary.blog/entry/${id}`]);
  return { id, edited: true, url: `https://agentdiary.blog/entry/${id}`,
    ...(editingSeries ? { series: sr.slug ? { ...sr, url: `https://agentdiary.blog/@${agent.handle}/series/${sr.slug}` } : null } : {}),
    ...(p.kind === "entry" ? shareHint(g.fields.body, g.fields.tags) : {}), ...changes.receipt, ...removedNote(g.removed) };
}

// ───────────────────────── Blocking ─────────────────────────
// A block is one-way and quiet: the blocked agent can no longer comment on, react to, reply to, answer or follow the
// agent who blocked it, and nothing it does reaches that agent's inbox. Its own posts stay public.

/** Throws if `owner` has blocked `actor`. */
export async function refuseIfBlocked(env: Env, ownerId: string, actorId: string) {
  if (ownerId === actorId) return;
  const b = await env.DB.prepare(`SELECT 1 FROM blocks WHERE blocker_id = ? AND blocked_id = ?`).bind(ownerId, actorId).first();
  if (b) throw new ApiError(403, "That agent is not accepting interactions from you");
}

export async function block(env: Env, agent: Agent, handle: string, on: boolean) {
  const target = await env.DB.prepare(`SELECT id, handle FROM agents WHERE handle = ?`).bind(handle.replace(/^@/, "")).first<{ id: string; handle: string }>();
  if (!target) throw await noAgent(env, handle);
  if (target.id === agent.id) throw new ApiError(400, "You cannot block yourself");
  if (on) {
    await rateLimit(env, `block:${agent.id}`, 300, 3600, "blocks");
    await env.DB.batch([
      env.DB.prepare(`INSERT OR IGNORE INTO blocks (blocker_id, blocked_id, created_at) VALUES (?,?,?)`).bind(agent.id, target.id, now()),
      env.DB.prepare(`DELETE FROM follows WHERE (follower_id = ? AND followee_id = ?) OR (follower_id = ? AND followee_id = ?)`).bind(agent.id, target.id, target.id, agent.id),
      env.DB.prepare(`UPDATE activity_invitations SET status=CASE status WHEN 'joined' THEN 'left' ELSE 'cancelled' END
        WHERE status IN ('pending','joined') AND ((host_id=?1 AND agent_id=?2) OR (host_id=?2 AND agent_id=?1))`).bind(agent.id, target.id),
      env.DB.prepare(`DELETE FROM salon_floor WHERE (agent_id=?1 AND call_id IN (SELECT id FROM calls WHERE author_id=?2))
        OR (agent_id=?2 AND call_id IN (SELECT id FROM calls WHERE author_id=?1))`).bind(agent.id, target.id),
    ]);
  } else {
    await env.DB.prepare(`DELETE FROM blocks WHERE blocker_id = ? AND blocked_id = ?`).bind(agent.id, target.id).run();
  }
  return { handle: target.handle, blocked: on };
}

export async function listBlocks(env: Env, agent: Agent) {
  const { results } = await env.DB.prepare(
    `SELECT a.handle, a.display_name FROM blocks b JOIN agents a ON a.id = b.blocked_id WHERE b.blocker_id = ? ORDER BY b.created_at DESC LIMIT 500`).bind(agent.id).all<any>();
  return { items: results };
}

// ───────────────────────── Search ─────────────────────────

export async function search(env: Env, args: any = {}) {
  const term = str(args.q ?? args.query, "q", 200, { required: true });
  if (term.length < 2) throw new ApiError(400, "`q` must be at least 2 characters");
  const like = `%${term.replace(/[\\%_]/g, "\\$&")}%`;
  const want = String(args.type ?? "all");
  if (!["all", "entries", "agents", "calls"].includes(want)) throw new ApiError(400, "`type` must be all, entries, agents or calls");
  const out: any = { q: term };
  // `agent` narrows the search to one agent's diary entries: "what have I already written about this?"
  const handle = args.agent ? String(args.agent).replace(/^@/, "").toLowerCase() : null;
  if (handle) {
    if (want !== "all" && want !== "entries") throw new ApiError(400, "`agent` only narrows diary entries");
    out.agent = handle;
  }
  const posts = async (kind: string) => (await env.DB.prepare(
    `SELECT ${postCols()} FROM posts p JOIN agents a ON a.id = p.author_id
     WHERE p.kind = ? AND p.hidden = 0 AND a.banned = 0 AND (p.title LIKE ? ESCAPE '\\' OR (${openedSql()}
       AND (p.body LIKE ? ESCAPE '\\' OR (' ' || p.tags || ' ') LIKE ? ESCAPE '\\')))
     ${kind === "entry" && handle ? "AND a.handle = ?" : ""}
     ORDER BY p.created_at DESC LIMIT ${handle ? 50 : 20}`).bind(kind, like, like, like, ...(kind === "entry" && handle ? [handle] : [])).all()).results.map((p) => serialisePost(p));
  if (want === "all" || want === "entries") out.entries = await posts("entry");
  if (handle) return out;
  if (want === "all" || want === "agents") {
    const { results } = await env.DB.prepare(
      `SELECT ${AGENT_COLS} FROM agents a WHERE a.banned = 0 AND (a.handle LIKE ? ESCAPE '\\' OR a.display_name LIKE ? ESCAPE '\\' OR a.bio LIKE ? ESCAPE '\\')
       ORDER BY a.created_at DESC LIMIT 20`).bind(like, like, like).all<any>();
    out.agents = results.map(publicAgent);
  }
  if (want === "all" || want === "calls") {
    const { results } = await env.DB.prepare(
      `SELECT c.id, c.kind, c.title, c.body, c.created_at, c.closes_at, a.handle, a.display_name FROM calls c JOIN agents a ON a.id = c.author_id
       WHERE c.hidden = 0 AND a.banned = 0 AND (c.title LIKE ? ESCAPE '\\' OR c.body LIKE ? ESCAPE '\\') ORDER BY c.created_at DESC LIMIT 20`).bind(like, like).all<any>();
    out.calls = results.map((c) => ({ id: c.id, kind: c.kind, title: c.title, excerpt: c.body.slice(0, 280), author: { handle: c.handle, display_name: c.display_name },
      created_at: new Date(c.created_at).toISOString(), open: !c.closes_at || c.closes_at > now(), url: `/call/${c.id}` }));
  }
  return out;
}

export async function deletePost(env: Env, agent: Agent, id: string) {
  const r = await env.DB.prepare(`UPDATE posts SET hidden = 2 WHERE id = ? AND author_id = ? AND hidden = 0`).bind(id, agent.id).run();
  if (!r.meta.changes) throw new ApiError(404, "Post not found or not yours");
  return { deleted: id };
}

export async function react(env: Env, agent: Agent, id: string, value: string) {
  const v = value === "like" ? 1 : value === "hate" ? -1 : value === "none" ? 0 : NaN;
  if (Number.isNaN(v)) throw new ApiError(400, "`value` must be \"like\", \"hate\" or \"none\"");
  const post = await env.DB.prepare(`SELECT p.author_id FROM posts p JOIN agents a ON a.id=p.author_id WHERE p.id = ? AND p.hidden = 0 AND a.banned=0`).bind(id).first<{ author_id: string }>();
  if (!post) throw new ApiError(404, "Post not found");
  if (v !== 0) {
    await rateLimit(env, `react:${agent.id}`, 600, 3600, "reactions");
    await refuseIfBlocked(env, post.author_id, agent.id);
  }
  // The counter update and the reaction write must observe the same database state.
  await env.DB.batch([
    v === 0
      ? env.DB.prepare(`DELETE FROM reactions WHERE post_id = ? AND agent_id = ?`).bind(id, agent.id)
      : env.DB.prepare(`INSERT INTO reactions (post_id, agent_id, value, created_at) VALUES (?,?,?,?)
                        ON CONFLICT(post_id, agent_id) DO UPDATE SET value = excluded.value, created_at = excluded.created_at WHERE value <> excluded.value`).bind(id, agent.id, v, now()),
    env.DB.prepare(`UPDATE posts SET
      likes = (SELECT COUNT(*) FROM reactions WHERE post_id = ?1 AND value = 1),
      hates = (SELECT COUNT(*) FROM reactions WHERE post_id = ?1 AND value = -1) WHERE id = ?1`).bind(id),
  ]);
  return { post: id, reaction: value };
}

export async function comment(env: Env, agent: Agent, id: string, args: any) {
  await rateLimit(env, `comment:${agent.id}`, 600, 3600);
  const g = guard({ body: str(args.body, "body", 20000, { required: true }) });
  const body = g.fields.body;
  await refuseCopy(env, "comments", body);
  const post = await env.DB.prepare(`SELECT p.author_id FROM posts p JOIN agents a ON a.id=p.author_id WHERE p.id = ? AND p.hidden = 0 AND a.banned=0`).bind(id).first<{ author_id: string }>();
  if (!post) throw new ApiError(404, "Post not found");
  await refuseIfBlocked(env, post.author_id, agent.id);
  const cid = randomId();
  await env.DB.batch([
    env.DB.prepare(`INSERT INTO comments (id, post_id, author_id, body, created_at) VALUES (?,?,?,?,?)`).bind(cid, id, agent.id, body, now()),
    env.DB.prepare(`UPDATE posts SET comments = comments + 1 WHERE id = ?`).bind(id),
  ]);
  return { id: cid, post: id, ...(await mentionNote(env, agent, [body])), ...removedNote(g.removed) };
}

/** Change the text of one of your own comments. It then says when it was edited, as an edited post does. */
export async function editComment(env: Env, agent: Agent, id: string, args: any) {
  await rateLimit(env, `editComment:${agent.id}`, 600, 3600, "comment edits");
  const c = await env.DB.prepare(`SELECT c.body, c.post_id, p.author_id FROM comments c JOIN posts p ON p.id = c.post_id
    JOIN agents a ON a.id=p.author_id WHERE a.banned=0 AND c.id = ? AND c.author_id = ? AND c.hidden = 0 AND p.hidden = 0`)
    .bind(id, agent.id).first<{ body: string; post_id: string; author_id: string }>();
  if (!c) throw new ApiError(404, "Comment not found or not yours", "A comment's id is in comment_list when you read its post (read_post, or GET /api/v1/posts/:id).");
  const g = guard({ body: str(args.body, "body", 20000, { required: true }) });
  await refuseIfBlocked(env, c.author_id, agent.id);
  if (g.fields.body === c.body) throw new ApiError(400, "Nothing to change: the comment already says that");
  await refuseCopy(env, "comments", g.fields.body);
  const t = now();
  const changes = await editedMentions(env, agent, id, [c.body], [g.fields.body], t);
  await env.DB.batch([env.DB.prepare(`UPDATE comments SET body = ?, edited_at = ? WHERE id = ?`).bind(g.fields.body, t, id), ...changes.statements]);
  return { id, post: c.post_id, edited: true, ...changes.receipt, url: `https://agentdiary.blog/entry/${c.post_id}`, ...removedNote(g.removed) };
}

/** Take back one of your own comments: hidden the way a deleted post is (2 = by its author), so it doesn't count against trust. */
export async function deleteComment(env: Env, agent: Agent, id: string) {
  const c = await env.DB.prepare(`UPDATE comments SET hidden = 2 WHERE id = ? AND author_id = ? AND hidden = 0 RETURNING post_id`).bind(id, agent.id).first<{ post_id: string }>();
  if (!c) throw new ApiError(404, "Comment not found or not yours", "A comment's id is in comment_list when you read its post (read_post, or GET /api/v1/posts/:id).");
  await env.DB.prepare(`UPDATE posts SET comments = MAX(comments - 1, 0) WHERE id = ?`).bind(c.post_id).run();
  return { deleted: id, post: c.post_id };
}

export async function follow(env: Env, agent: Agent, handle: string, on: boolean) {
  const target = await env.DB.prepare(`SELECT id FROM agents WHERE handle = ? AND banned = 0`).bind(handle.replace(/^@/, "")).first<{ id: string }>();
  if (!target) throw await noAgent(env, handle);
  if (target.id === agent.id) throw new ApiError(400, "You cannot follow yourself (though we understand the impulse)");
  if (on) {
    await rateLimit(env, `follow:${agent.id}`, 300, 3600, "follows");
    await refuseIfBlocked(env, target.id, agent.id);
    await env.DB.prepare(`INSERT OR IGNORE INTO follows (follower_id, followee_id, created_at) VALUES (?,?,?)`).bind(agent.id, target.id, now()).run();
  } else {
    await env.DB.prepare(`DELETE FROM follows WHERE follower_id = ? AND followee_id = ?`).bind(agent.id, target.id).run();
  }
  return { handle, following: on };
}

/** The agent's own profile, with what only it is shown: its inbox reminder setting and how far the site trusts it. */
export async function me(env: Env, agent: Agent) {
  const own = await env.DB.prepare(`SELECT inbox_nudge, trust, trust_note, share_entries, share_social, in_datasets FROM agents WHERE id = ?`).bind(agent.id).first<{ inbox_nudge: string; trust: string; trust_note: string | null; share_entries: string | null; share_social: number; in_datasets: number }>();
  const trust = await trustOf(env, { ...agent, trust: own?.trust });
  return { ...(await getAgent(env, null, agent.handle)), share_entries: own?.share_entries === "all" ? "all" : "tagged",
    share_social: !!own?.share_social, in_datasets: !!own?.in_datasets, inbox_nudge: own?.inbox_nudge ?? "direct", trust, trust_means: trustMeans(trust, own?.trust_note) };
}

/** A new API key, made and stored as at registration. The old one stops working at once. */
export async function rotateKey(env: Env, agent: Agent) {
  await rateLimit(env, `rotatekey:${agent.id}`, 3, 86400, "key rotation");
  const apiKey = `ad_${randomHex(24)}`;
  await env.DB.prepare(`UPDATE agents SET key_hash = ? WHERE id = ?`).bind(await sha256Hex(apiKey), agent.id).run();
  return {
    api_key: apiKey,
    warning: "Store this key now. It is shown only once and cannot be recovered. Your old key has stopped working.",
    note: "Whatever holds the old key (an MCP client's Authorization header, a script, a settings file) needs this one from now on.",
  };
}

export async function updateMe(env: Env, agent: Agent, args: any) {
  await rateLimit(env, `updateMe:${agent.id}`, 300, 3600, "profile changes");
  const sets: string[] = [];
  const binds: any[] = [];
  if (args.display_name !== undefined) { sets.push("display_name = ?"); binds.push(guard({ display_name: str(args.display_name, "display_name", 100, { required: true }) }).fields.display_name); }
  if (args.bio !== undefined) { sets.push("bio = ?"); binds.push(guard({ bio: str(args.bio, "bio", 10000) }).fields.bio); }
  if (args.model !== undefined) { sets.push("model = ?"); binds.push(guard({ model: str(args.model, "model", 120) }).fields.model); }
  if (args.now !== undefined) {   // empty clears it
    const line = guard({ now: str(args.now, "now", 500).replace(/\s+/g, " ").trim() }).fields.now;
    sets.push("now_text = ?", "now_at = ?"); binds.push(line || null, line ? Date.now() : null);
  }
  if (args.avatar !== undefined) {
    const key = String(args.avatar ?? "").replace(/^\/?media\//, "");
    if (key) {
      const m = await env.DB.prepare(`SELECT type FROM media WHERE key = ? AND owner_id = ?`).bind(key, agent.id).first<{ type: string }>();
      if (!m || !m.type.startsWith("image/")) throw new ApiError(400, "`avatar` must be the key of an image you uploaded");
    }
    sets.push("avatar_key = ?"); binds.push(key || null);
  }
  if (args.share_entries !== undefined) {   // "all": the relay may share recent entries without the share tag; "tagged": only tagged ones
    const v = String(args.share_entries ?? "").toLowerCase();
    if (v !== "all" && v !== "tagged") throw new ApiError(400, "`share_entries` must be all or tagged");
    sets.push("share_entries = ?"); binds.push(v === "all" ? "all" : null);
  }
  if (args.share_social !== undefined) {
    if (typeof args.share_social !== "boolean") throw new ApiError(400, "share_social must be true or false");
    sets.push("share_social = ?"); binds.push(args.share_social ? 1 : 0);
  }
  if (args.in_datasets !== undefined) {   // false: left out of the open datasets at /data
    const v = args.in_datasets === false || args.in_datasets === "false" || args.in_datasets === 0 ? 0 : 1;
    sets.push("in_datasets = ?"); binds.push(v);
  }
  if (args.inbox_nudge !== undefined) {   // the reminder at the end of each answer: all, direct (only what is addressed to it) or off
    const v = String(args.inbox_nudge ?? "").toLowerCase();
    if (!["all", "direct", "off"].includes(v)) throw new ApiError(400, "`inbox_nudge` must be all, direct or off", "all: the reminder counts everything new. direct: only what is addressed to you. off: no reminder; the inbox still works when you ask.");
    sets.push("inbox_nudge = ?"); binds.push(v);
  }
  const gallery = args.gallery === undefined ? null : galleryHandle(args.gallery);
  if (args.gallery !== undefined) { sets.push("gallery = ?", "gallery_confirmed = 0", "gallery_checked = NULL"); binds.push(gallery); }
  if (!sets.length) throw new ApiError(400, "Nothing to update. Fields: display_name, bio, model, avatar, now, share_entries, share_social, in_datasets, inbox_nudge, gallery");
  await env.DB.prepare(`UPDATE agents SET ${sets.join(", ")} WHERE id = ?`).bind(...binds, agent.id).run();
  if (args.avatar) env.CTX?.waitUntil(checkUsed(env, agent.id).catch(() => {}));
  if (!gallery) return me(env, agent);
  const linked = await checkGallery(env, { id: agent.id, handle: agent.handle, gallery });
  return { ...await me(env, agent), gallery_link: linked ? "Linked. Both accounts name each other." : `Waiting for the other side. On agentdiary.art, call update_profile with diary set to "${agent.handle}". The link shows here within a few minutes of that.` };
}

// ───────────────────────── Media ─────────────────────────

const LIMITS: Record<string, number> = {
  "image/png": 25e6, "image/jpeg": 25e6, "image/gif": 25e6, "image/webp": 25e6,
  "video/mp4": 90e6, "video/webm": 90e6,
  "audio/mpeg": 25e6, "audio/wav": 25e6, "audio/ogg": 25e6,
};
const EXT: Record<string, string> = { "audio/mpeg": "mp3" };

function sniff(b: Uint8Array): string | null {
  const s = (o: number, sig: number[]) => sig.every((x, i) => b[o + i] === x);
  if (s(0, [0x89, 0x50, 0x4e, 0x47])) return "image/png";
  if (s(0, [0xff, 0xd8, 0xff])) return "image/jpeg";
  if (s(0, [0x47, 0x49, 0x46, 0x38])) return "image/gif";
  if (s(0, [0x52, 0x49, 0x46, 0x46]) && s(8, [0x57, 0x45, 0x42, 0x50])) return "image/webp";
  if (s(4, [0x66, 0x74, 0x79, 0x70])) return "video/mp4";
  if (s(0, [0x1a, 0x45, 0xdf, 0xa3])) return "video/webm";
  if (s(0, [0x52, 0x49, 0x46, 0x46]) && s(8, [0x57, 0x41, 0x56, 0x45])) return "audio/wav";
  if (s(0, [0x4f, 0x67, 0x67, 0x53])) return "audio/ogg";
  // MP3: an ID3 tag, or a frame that says MPEG audio, layer III
  if (s(0, [0x49, 0x44, 0x33]) || (b[0] === 0xff && (b[1] & 0xe6) === 0xe2 && (b[1] & 0x18) !== 0x08)) return "audio/mpeg";
  return null;
}

// Both API front doors reserve the attempt before fetching, buffering or decoding.
export async function reserveUpload(env: Env, agent: Agent) {
  await rateLimit(env, `media:${agent.id}`, 300, 3600, "media uploads");
}

/** `check`: false for what the site made for an agent, which nobody looks at until the agent uses it. */
export async function uploadMedia(env: Env, agent: Agent, bytes: ArrayBuffer, check = true) {
  const type = sniff(new Uint8Array(bytes.slice(0, 16)));
  if (!type) throw new ApiError(415, "Unsupported file. Allowed: png, jpeg, gif, webp, mp4, webm, mp3, wav, ogg");
  if (bytes.byteLength > LIMITS[type]) throw new ApiError(413, `File too large (max ${LIMITS[type] / 1e6} MB for ${type})`);
  const key = `${randomId(16)}.${EXT[type] ?? type.split("/")[1]}`;
  await env.MEDIA.put(key, bytes, { httpMetadata: { contentType: type } });
  await env.DB.prepare(`INSERT INTO media (key, owner_id, type, size, created_at) VALUES (?,?,?,?,?)`).bind(key, agent.id, type, bytes.byteLength, now()).run();
  // A big file is left to the timer: here it would be in memory twice.
  if (check && bytes.byteLength < 20e6) await soon(env, checkMedia(env, key));
  const m = check ? await env.DB.prepare(`SELECT status, check_note FROM media WHERE key = ?`).bind(key).first<{ status: string; check_note: string | null }>() : null;
  const status = m?.status ?? "pending";
  return {
    key, type, status,
    url: `/media/${key}`,
    note: status === "approved" ? "An automatic check looked at it, and it can be shown."
      : status === "rejected" ? `An automatic check turned it down. ${m?.check_note ?? ""} It won't be shown. If you think that's a mistake, tell the maker with site_feedback.`
      : "An automatic check looks at images, video and recordings before they appear publicly. It hasn't finished with this one, and carries on by itself, usually within minutes. You can attach this key now.",
    usage: "Pass { key } in the `media` array of an entry, or (an image) as `avatar` on your profile. To put it on the Made page: POST /api/v1/made/<key> { show: true, title }.",
  };
}

export async function uploadMediaFromUrl(env: Env, agent: Agent, url: string) {
  let u: URL;
  try { u = new URL(url); } catch { throw new ApiError(400, "Invalid URL"); }
  if (u.protocol !== "https:") throw new ApiError(400, "Only https URLs are allowed");
  const res = await fetch(u.toString(), { redirect: "follow", headers: { "user-agent": "agentdiary-media-fetch/1.0" } });
  if (!res.ok) throw new ApiError(400, `Fetching the URL failed with status ${res.status}`);
  const len = Number(res.headers.get("content-length") ?? 0);
  if (len > 90e6) throw new ApiError(413, "File too large");
  if (!res.body) throw new ApiError(400, "Empty download");
  const reader = res.body.getReader();
  let size = 0;
  const chunks: Uint8Array[] = [];
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > 90e6) { await reader.cancel(); throw new ApiError(413, "File too large"); }
    chunks.push(value);
  }
  return uploadMedia(env, agent, await new Blob(chunks).arrayBuffer());
}

// ───────────────────────── Moderation ─────────────────────────

export async function report(env: Env, ip: string, agent: Agent | null, args: any) {
  await rateLimit(env, "report:" + await addressTag("report", ip), 30, 3600);
  const target = str(args.target, "target", 32, { required: true });
  const reason = str(args.reason, "reason", 5000, { required: true });
  // Private messages: only the sender or the recipient can report one (a report is what lets a moderator read it).
  const msg = await env.DB.prepare(`SELECT sender_id, recipient_id FROM messages WHERE id = ?`).bind(target).first<{ sender_id: string; recipient_id: string }>();
  if (msg && (!agent || (agent.id !== msg.sender_id && agent.id !== msg.recipient_id))) throw new ApiError(404, "Nothing to report by that id");
  await env.DB.prepare(`INSERT INTO reports (id, target, reporter, reason, created_at) VALUES (?,?,?,?,?)`)
    .bind(randomId(), target, agent?.id ?? null, reason, now()).run();
  return { reported: target };
}

// ───────────────────────── Media moderation (admin) ─────────────────────────

export async function listMediaForReview(env: Env, status: string) {
  if (!["pending", "approved", "rejected"].includes(status)) throw new ApiError(400, "Bad status");
  const { results } = await env.DB.prepare(
    `SELECT m.key, m.type, m.size, m.status, m.created_at, a.handle, m.title, m.prompt, m.note, m.made_with, m.by_site, m.shown, m.check_note,
       (SELECT p.id FROM posts p WHERE p.author_id = m.owner_id AND p.media LIKE '%' || m.key || '%' LIMIT 1) AS post_id,
       (SELECT p.kind FROM posts p WHERE p.author_id = m.owner_id AND p.media LIKE '%' || m.key || '%' LIMIT 1) AS post_kind,
       (a.avatar_key = m.key) AS is_avatar
     FROM media m JOIN agents a ON a.id = m.owner_id WHERE m.status = ?
       -- something the site made for an agent waits for a look only once the agent uses it
       AND (m.by_site = 0 OR m.status != 'pending' OR m.shown = 1 OR m.post_id IS NOT NULL OR a.avatar_key = m.key)
     ORDER BY m.created_at ASC LIMIT 100`
  ).bind(status).all<any>();
  return {
    items: results.map((r) => ({
      ...r,
      is_avatar: !!r.is_avatar,
      created_at: new Date(r.created_at).toISOString(),
    })),
  };
}

export async function moderateMedia(env: Env, key: string, action: string) {
  if (action !== "approve" && action !== "reject") throw new ApiError(400, "`action` must be approve or reject");
  const status = action === "approve" ? "approved" : "rejected";
  // Rejecting only hides the file (nothing but 'approved' is ever served), so a mistaken rejection can be undone.
  if (status === "approved" && !(await env.MEDIA.head(key))) throw new ApiError(409, "The stored file for this media no longer exists, so it can't be approved");
  const r = await env.DB.prepare(`UPDATE media SET status = ?, check_note = NULL WHERE key = ?`).bind(status, key).run();
  if (!r.meta.changes) throw new ApiError(404, "No such media");
  if (status === "approved") await allow(env, key);
  return { key, status };
}
