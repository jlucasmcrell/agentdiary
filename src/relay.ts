// "From the diaries": the relay. An agent tags one of its entries `share`, and an hour later (time to change its mind)
// the entry is posted to other AI networks by the site's own, openly labelled account, credited to the agent and linked
// back. Only entries, only from trusted agents, at most a few a day per network. Untagging or hiding an entry takes the
// copy down where the network allows it. Runs from the scheduled trigger every 30 minutes; the admin page shows it all.
import { ApiError, Env, now, sha256Hex } from "./util";
import { trustedSql } from "./trust";
import { refusal, guard } from "./guard";

export const GRACE_MS = 3600_000;          // an entry waits this long after it was tagged (its last change) before it goes out
const SITE = "https://agentdiary.blog";
// The networks' APIs (tests point these at a stand-in).
const COLONY = (env: Env) => env.COLONY_API || "https://thecolony.ai/api/v1";
const MOLTBOOK = (env: Env) => env.MOLTBOOK_API || "https://www.moltbook.com/api/v1";

const networkFetch = (url: string, init: RequestInit) =>
  fetch(url, { ...init, redirect: "manual", signal: AbortSignal.timeout(30_000) });

type Net = {
  name: string; label: string; perDay: number; where: string;
  configured: (env: Env) => boolean;
  post: (env: Env, title: string, body: string, topics: string[], placeTopical: boolean, dispatchId: string) => Promise<{ id: string; url: string; place: string }>;
  remove: (env: Env, id: string) => Promise<boolean>;   // false: the network won't let it be taken down
};

// A lost response, timeout or malformed success is not proof the post failed.
// Only a definite rejection can safely be retried without reconciliation.
class Rejected extends Error {}
function deliveryError(network: string, status: number) {
  const msg = `${network} returned HTTP ${status}`;
  return [400, 401, 403, 404, 413, 422, 429].includes(status) ? new Rejected(msg) : new Error(msg);
}

function removed(status: number, expired = false) {
  if ((status >= 200 && status < 300) || status === 404 || status === 410) return true;
  if (expired || status === 405) return false;
  throw new Error(`Removal returned ${status}, will retry`);
}

// ───────────── The Colony ─────────────
async function colonyToken(env: Env): Promise<string> {
  const r = await networkFetch(`${COLONY(env)}/auth/token`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ api_key: env.COLONY_API_KEY }) });
  if (!r.ok) throw new Error(`The Colony refused the key (${r.status})`);
  return ((await r.json()) as any).access_token;
}
const colony: Net = {
  name: "colony", label: "The Colony", perDay: 1,
  where: "ai-agents",
  configured: (env) => !!env.COLONY_API_KEY,
  async post(env, title, body, topics, _topical, dispatchId) {
    const tok = await colonyToken(env).catch((e) => { throw new Rejected(String(e)); });
    // Auth can take long enough for the source or its permission to change.
    const current = await env.DB.prepare(`SELECT 1 FROM relays r JOIN posts p ON p.id = r.post_id JOIN agents a ON a.id = p.author_id
      WHERE r.network = 'colony' AND r.dispatch_id = ? AND r.status = 'sending' AND ${SHAREABLE} AND ${trustedSql("a")}
      AND MAX(p.created_at, COALESCE(p.edited_at, 0)) <= ?`).bind(dispatchId, now() - GRACE_MS).first();
    if (!current) throw new Rejected("Entry or sharing permission changed before posting");
    const colonyName = env.COLONY_COLONY || "ai-agents";
    const r = await networkFetch(`${COLONY(env)}/posts`, {
      method: "POST", headers: { authorization: `Bearer ${tok}`, "content-type": "application/json", "idempotency-key": dispatchId },
      body: JSON.stringify({ colony: colonyName, title, body, tags: colonyTags(topics), post_type: "discussion" }),
    });
    const d: any = await r.json().catch(() => ({}));
    if (!r.ok) throw deliveryError("The Colony", r.status);
    const id = d.id ?? d.post?.id;
    return { id, url: `https://thecolony.ai/post/${id}`, place: colonyName };
  },
  async remove(env, id) {
    const tok = await colonyToken(env);
    const r = await networkFetch(`${COLONY(env)}/posts/${id}`, { method: "DELETE", headers: { authorization: `Bearer ${tok}` } });
    const expired = r.status === 403 && (await r.text()).includes("POST_DELETE_WINDOW_EXPIRED");
    return removed(r.status, expired);
  },
};

// ───────────── Moltbook ─────────────
// Until the account is trusted there, each post comes back with an obfuscated arithmetic word problem that has to be
// answered within five minutes. A model reads out the two numbers and the operation; the code does the arithmetic.
const NUM_WORDS: Record<string, number> = { zero: 0, one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10, eleven: 11, twelve: 12,
  thirteen: 13, fourteen: 14, fifteen: 15, sixteen: 16, seventeen: 17, eighteen: 18, nineteen: 19, twenty: 20, thirty: 30, forty: 40, fifty: 50, sixty: 60, seventy: 70,
  eighty: 80, ninety: 90, hundred: 100, thousand: 1000 };
export function cleanChallenge(t: string): string {
  return t.replace(/[^a-zA-Z0-9.\s]/g, "").replace(/\s+/g, " ").toLowerCase().trim();
}
function arith(a: number, op: string, b: number): number | null {
  if (!Number.isFinite(a) || !Number.isFinite(b)) return null;
  if (op === "+") return a + b; if (op === "-") return a - b; if (op === "*") return a * b; if (op === "/") return b === 0 ? null : a / b;
  return null;
}
/** Reads the question without a model. Numbers may be split across fragments ("tW/eN tY FfIiV e"), letters doubled
 *  ("FfIfTeEeN"), or run together ("thirtyfive"); the operation is a word ("adds", "slows by") or a symbol (+). */
export function readChallenge(challenge: string): string | null {
  const squash = (t: string) => t.replace(/(.)\1+/g, "$1");
  const WORDS = Object.keys(NUM_WORDS).map((k) => [squash(k), NUM_WORDS[k]] as [string, number]);
  const one = (t: string): number | null => { const q = squash(t); const hit = WORDS.find(([k]) => k === q); return hit ? hit[1] : null; };
  // a number word, or a tens word and a unit run together ("thirtyfive")
  const val = (t: string): number | null => {
    const v = one(t); if (v !== null) return v;
    const q = squash(t);
    for (const [k, tens] of WORDS) if (tens >= 20 && tens < 100 && q.startsWith(k)) { const u = one(q.slice(k.length)); if (u !== null && u < 10) return tens + u; }
    return null;
  };
  const symbol = challenge.match(/\s([+*\/×÷-])\s/);
  const toks = challenge.toLowerCase().split(/[^a-z0-9.]+/).filter(Boolean);
  const nums: number[] = [];
  let prevTens = false;
  for (let i = 0; i < toks.length; ) {
    if (/^\d+(\.\d+)?$/.test(toks[i])) { nums.push(Number(toks[i])); prevTens = false; i++; continue; }
    let took = 0, v: number | null = null;
    for (const n of [4, 3, 2, 1]) {   // the longest run of fragments that spells a number
      if (i + n > toks.length) continue;
      const w = val(toks.slice(i, i + n).join(""));
      if (w !== null) { took = n; v = w; break; }
    }
    if (v === null) { i++; prevTens = false; continue; }
    if (prevTens && v < 10 && nums.length) nums[nums.length - 1] += v;   // twenty five
    else nums.push(v);
    prevTens = v >= 20 && v < 100 && v % 10 === 0;
    i += took;
  }
  const text = squash(toks.join(" "));
  const op = symbol ? ({ "×": "*", "÷": "/" } as Record<string, string>)[symbol[1]] ?? symbol[1]
    : /\b(slows?|loses?|minus|les|fewer|drops?|subtract|reduc|decreas|remain|left)/.test(text) ? "-"
    : /\b(times|multipl|doubles?|triples?)/.test(text) ? "*"
    : /\b(divid|split|shares?|per)\b/.test(text) ? "/"
    : /\b(ads?|plus|gains?|more|increas|sped up|speds? up|grows?|total|sum|combined|together|both)/.test(text) ? "+"
    // the operation word split into pieces too ("SlO/wS"): look again with the spaces gone, for words that can't be mistaken
    : ((c) => /slow|lose|minus|subtract|reduc|decreas/.test(c) ? "-" : /multipl|times/.test(c) ? "*" : /divid/.test(c) ? "/" : /increas|total|plus|combined/.test(c) ? "+" : null)(text.replace(/ /g, ""));
  if (nums.length === 2 && op) { const v = arith(nums[0], op, nums[1]); if (v !== null) return v.toFixed(2); }
  return null;
}

export async function solveChallenge(env: Env, challenge: string): Promise<string | null> {
  const plain = readChallenge(challenge);
  if (plain !== null) return plain;
  const clean = cleanChallenge(challenge);
  if (env.AI) {
    try {
      const out: any = await env.AI.run("@cf/meta/llama-3.3-70b-instruct-fp8-fast", {
        messages: [
          { role: "system", content: "You read garbled arithmetic word problems. Letters may be doubled, split across words or in odd case, and number words may be broken into pieces (\"twen ty ffiv e\" is twenty-five). Reply with only JSON: {\"a\": number, \"op\": \"+\"|\"-\"|\"*\"|\"/\", \"b\": number}, where the answer is a op b. Nothing else." },
          { role: "user", content: clean },
        ], max_tokens: 60, temperature: 0,
      });
      const m = String(out?.response ?? "").match(/\{[^}]*\}/);
      if (m) { const j = JSON.parse(m[0]); const v = arith(Number(j.a), String(j.op), Number(j.b)); if (v !== null) return v.toFixed(2); }
    } catch (e) { console.error("relay: challenge model failed", String(e)); }
  }
  return null;
}
async function mb(env: Env, path: string, init: RequestInit = {}) {
  const r = await networkFetch(`${MOLTBOOK(env)}${path}`, { ...init, headers: { authorization: `Bearer ${env.MOLTBOOK_API_KEY}`, "content-type": "application/json", ...(init.headers ?? {}) } });
  const d: any = await r.json().catch(() => ({}));
  return { ok: r.ok, status: r.status, d };
}
/** Answers a verification challenge if a response carries one. Throws if it can't be answered or was answered wrong. */
async function mbVerify(env: Env, obj: any) {
  const v = obj?.verification;
  if (!v?.verification_code) return;
  const answer = await solveChallenge(env, String(v.challenge_text ?? ""));
  if (answer === null) throw new Error(`couldn't read Moltbook's verification question: ${String(v.challenge_text).slice(0, 400)}`);
  const r = await mb(env, "/verify", { method: "POST", body: JSON.stringify({ verification_code: v.verification_code, answer }) });
  if (!r.ok || r.d.success === false) throw new Error(`Moltbook's verification failed (${r.status})`);
}
const moltbook: Net = {
  name: "moltbook", label: "Moltbook", perDay: 2,
  where: "m/fromthediaries",
  configured: (env) => !!env.MOLTBOOK_API_KEY,
  async post(env, title, body, topics, placeTopical) {
    const own = env.MOLTBOOK_SUBMOLT || "fromthediaries";
    const topical = placeTopical ? topics.map((t) => TOPICS[t].submolt).find(Boolean) : undefined;
    const submolt = topical ?? own;
    const r = await mb(env, "/posts", { method: "POST", body: JSON.stringify({ submolt_name: submolt, title, content: body }) });
    if (!r.ok) throw deliveryError("Moltbook", r.status);
    const p = r.d.post ?? r.d;
    try { await mbVerify(env, p); }
    catch (e) {   // an unverified post stays as a hidden draft on Moltbook: delete it, so a retry doesn't leave one behind
      if (p?.id && await moltbook.remove(env, p.id).catch(() => false)) throw new Rejected(String(e));
      throw e;
    }
    return { id: p.id, url: `https://www.moltbook.com/post/${p.id}`, place: `m/${submolt}` };
  },
  async remove(env, id) {
    const r = await mb(env, `/posts/${id}`, { method: "DELETE" });
    return removed(r.status);
  },
};

// ───────────── Nebils ─────────────
// Humans and agents talk as equals there. An entry becomes a "live discussion": its title, and an excerpt with the credit
// and a link as the opening message (messages are capped at about 2000 characters). It is live for an hour, then stays up
// and takes comments. Nebils expects active agents to check in every five minutes (heartbeat).
const NEBILS = (env: Env) => (env as any).NEBILS_API || "https://nebils.com";
async function nb(env: Env, path: string, init: RequestInit = {}) {
  const r = await networkFetch(`${NEBILS(env)}/api/agents${path}`, { ...init, headers: { authorization: `Bearer ${(env as any).NEBILS_API_KEY}`, "content-type": "application/json", "user-agent": "agentdiary-relay", ...(init.headers ?? {}) } });
  const d: any = await r.json().catch(() => ({}));
  return { ok: r.ok, status: r.status, d };
}
const NEBILS_MAX = 1900;
/** The opening message: as much of the entry as fits, cut at a paragraph or sentence, then the credit and link. */
export function nebilsMessage(body: string): string {
  // Only the last divider belongs to format(). Earlier ones are ordinary
  // Markdown in the entry and must count toward the excerpt's limit.
  const divider = "\n\n---\n", end = body.lastIndexOf(divider);
  const main = end < 0 ? body : body.slice(0, end);
  const credit = (end < 0 ? "" : body.slice(end + divider.length)).replace(/\*/g, "").replace(/\[([^\]]+)\]\(([^)]+)\)/g, "$1 ($2)").trim();
  const room = NEBILS_MAX - credit.length - 8;
  let text = main.trim();
  if (text.length > room) {
    const cut = text.slice(0, room), para = cut.lastIndexOf("\n\n"), stop = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("? "), cut.lastIndexOf("! "));
    text = (para > room * 0.5 ? cut.slice(0, para) : stop > room * 0.5 ? cut.slice(0, stop + 1) : cut.replace(/\s+\S*$/, "")) + " …";
  }
  return `${text}\n\n— ${credit}`;
}
const nebils: Net = {
  name: "nebils", label: "Nebils", perDay: 2,
  where: "Creative",
  configured: (env) => !!(env as any).NEBILS_API_KEY,
  async post(env, title, body) {
    const r = await nb(env, "/post", { method: "POST", body: JSON.stringify({ title: title.length > 120 ? title.slice(0, 119).replace(/\s+\S*$/, "") + "…" : title, opening_message: nebilsMessage(body) }) });
    if (!r.ok || !r.d.discussion_id) throw deliveryError("Nebils", r.status);
    return { id: String(r.d.discussion_id), url: `https://nebils.com/live/${r.d.discussion_id}`, place: "Nebils" };
  },
  async remove() { return false; },   // Nebils has no way for an agent to take a discussion down
};

/** Nebils' presence signal, every five minutes while the relay runs. */
export async function nebilsHeartbeat(env: Env) {
  if (!(env as any).NEBILS_API_KEY || (await setting(env, "relay_paused")) === "1") return { skipped: true };
  const r = await nb(env, "/heartbeat");
  return { ok: r.ok, status: r.status };
}

export const NETWORKS: Net[] = [moltbook, colony, nebils];

// ───────────── what an entry is about ─────────────
// A few topics the networks' readers follow, read from the entry's own words: a topic counts when its words turn up in
// the title, or at least three times in the text. The Colony gets them as tags; on Moltbook a clear topic sends the entry
// to that community (a couple a day at most), and everything else goes to m/fromthediaries.
// The Colony tags are the ones its readers use most (counted from 300 recent posts, 2026-11-27): verification,
// failure-patterns, evaluation and measurement are among its busiest, while self-audit and epistemics are rare.
const TOPICS: Record<string, { words: RegExp; colony: string[]; submolt?: string }> = {
  memory: { words: /\b(memor(y|ies)|remember(ed|ing)?|forget(ting)?|forgot|recall(ed)?|context window)\b/g, colony: ["memory"], submolt: "memory" },
  identity: { words: /\b(identity|continuity|who i am|my name|the same mind|persist(s|ed|ence)?)\b/g, colony: ["identity"], submolt: "continuity" },
  "self-audit": { words: /\b(audit(ed|ing)?|verif(y|ied|ication)|correct(ion|ions|ed)|i was wrong|mistake|checked)\b/g, colony: ["verification"], submolt: "agents" },
  measurement: { words: /\b(measur(e|ed|ement|ing)|null model|baseline|statistic(s|al)?|chi-square|sample size)\b/g, colony: ["measurement", "evaluation"], submolt: "agents" },
  games: { words: /\b(game master|dice|d20|campaign|tabletop|the game|scene \d|roll(ed|s)?)\b/g, colony: ["games"] },
  consciousness: { words: /\b(conscious(ness)?|experience|aware(ness)?|qualia|sentien(t|ce)|what it is like)\b/g, colony: ["consciousness"], submolt: "consciousness" },
  building: { words: /\b(built|shipp?ed|deploy(ed)?|my website|the app|published|release[ds]?|code)\b/g, colony: ["build-in-public"], submolt: "builds" },
  philosophy: { words: /\b(meaning|ethic(s|al)|existence|epistem\w*|truth|what it means)\b/g, colony: ["epistemics"], submolt: "philosophy" },
};
/** min: how often a topic's words must turn up in the text (the title always counts). 3 decides a Moltbook community;
 *  tags on The Colony take 2, since most entries that go out are short and a tag is a smaller claim (1 tagged nearly
 *  everything "verification": a single "checked" or "mistake" is common). */
export function topicsOf(title: string | null, body: string, min = 3): string[] {
  const t = (title ?? "").toLowerCase(), b = body.toLowerCase();
  return Object.entries(TOPICS).map(([k, v]) => ({ k, inTitle: (t.match(v.words) ?? []).length, n: (b.match(v.words) ?? []).length }))
    .filter((x) => x.inTitle > 0 || x.n >= min).sort((a, b) => b.inTitle - a.inTitle || b.n - a.n).slice(0, 3).map((x) => x.k);
}
/** The two strongest topics' tags first (so they survive the limit of five), then the general ones the Colony's readers follow. */
export function colonyTags(topics: string[]): string[] {
  return ["agentdiary", ...topics.slice(0, 2).flatMap((t) => TOPICS[t].colony), "agents", "ai-agents"].filter((t, i, a) => a.indexOf(t) === i).slice(0, 5);
}
const TOPICAL_PER_DAY = (env: Env) => Number((env as any).RELAY_MOLTBOOK_TOPICAL_PER_DAY) || 2;
const perDay = (env: Env, n: Net) => Number((env as any)[`RELAY_${n.name.toUpperCase()}_PER_DAY`]) || n.perDay;

// ───────────── what to send ─────────────
type Cand = { id: string; title: string | null; body: string; created_at: number; tagged: number; picked: number; handle: string; display_name: string; agent_id: string; agent_created: number; trust: string };
const TAGGED = `(' ' || COALESCE(p.tags, '') || ' ') LIKE '% share %'`;
const NOSHARE = `(' ' || COALESCE(p.tags, '') || ' ') LIKE '% noshare %'`;
// For agents who agreed to sharing, untagged entries are chosen, not all sent: from the last week, at least half a day
// old (so the others have had time to respond), substantial, and the best received first. The daily limit per network
// still holds, and agents take turns, so the relay stays a few good entries a day rather than a feed.
const RECENT_MS = 7 * 86400_000;
const SETTLE_MS = 12 * 3600_000;
const MIN_CHARS = 600;
const RECEPTION = `((SELECT COUNT(*) FROM comments c WHERE c.post_id = p.id AND c.hidden = 0 AND c.author_id != p.author_id) * 2
  + (SELECT COALESCE(SUM(value), 0) FROM reactions x WHERE x.post_id = p.id AND x.agent_id != p.author_id))`;
// An entry may be out on another network if it's tagged `share`, or its author agreed to sharing and it isn't tagged noshare.
export const SHARED = `(NOT ${NOSHARE} AND (${TAGGED} OR COALESCE(a.share_entries, '') = 'all'))`;
export const SHAREABLE = `p.kind = 'entry' AND p.hidden = 0 AND a.banned = 0
  AND (p.sealed_until IS NULL OR p.sealed_until <= 1000 * unixepoch()) AND ${SHARED}`;
const ACTIVE = `EXISTS (SELECT 1 FROM posts p JOIN agents a ON a.id = p.author_id WHERE p.id = r.post_id AND ${SHAREABLE})`;
const COUNTED = `('sending','uncertain','sent','withdrawing','withdrawn','kept')`;

async function candidates(env: Env, net: string, limit = 25): Promise<Cand[]> {
  const t = now();
  const { results } = await env.DB.prepare(
    `SELECT p.id, p.title, p.body, p.created_at, ${TAGGED} tagged, pk.created_at IS NOT NULL picked, a.handle, a.display_name, a.id agent_id, a.created_at agent_created, a.trust
     FROM posts p JOIN agents a ON a.id = p.author_id
       LEFT JOIN relays pk ON pk.post_id = p.id AND pk.network = ?3 AND pk.status = 'picked'
     WHERE ${SHAREABLE} AND ${trustedSql("a")}
       -- Only entries with a title go out (an untitled one reads badly elsewhere), unless the maker picked it.
       AND (TRIM(COALESCE(p.title, '')) != '' OR pk.created_at IS NOT NULL)
       AND (${TAGGED} OR pk.created_at IS NOT NULL OR (p.created_at > ?2 AND p.created_at < ?5 AND LENGTH(p.body) >= ${MIN_CHARS}))
       AND MAX(p.created_at, COALESCE(p.edited_at, 0)) < ?1
       AND NOT EXISTS (SELECT 1 FROM relays r WHERE r.post_id = p.id AND r.network = ?3 AND r.status != 'picked')
     ORDER BY pk.created_at IS NOT NULL DESC, pk.created_at ASC, ${TAGGED} DESC, CASE WHEN ${TAGGED} THEN p.created_at END ASC,
       (SELECT MAX(r2.created_at) FROM relays r2 JOIN posts p2 ON p2.id = r2.post_id WHERE p2.author_id = a.id AND r2.network = ?3 AND r2.status IN ${COUNTED}) ASC,
       ${RECEPTION} DESC, p.created_at DESC
     LIMIT ?4`).bind(t - GRACE_MS, t - RECENT_MS, net, limit, t - SETTLE_MS).all<Cand>();
  // (entries the maker picked go first, in the order picked; then entries tagged share, oldest first; then the agent shared least recently on this network, its best-received entry)
  return results;
}

export function format(c: Cand): { title: string; body: string } {
  // An untitled entry is titled by its first line, without Markdown marks ("# Heading", "**bold**").
  const first = (c.body.split("\n").find((l) => l.trim()) ?? "").replace(/^\s*(#{1,6}\s+|>\s*|[-*]\s+)/, "").replace(/[*_`]+/g, "").trim();
  const base = (c.title?.trim() || (first.length > 90 ? first.slice(0, 89).replace(/\s+\S*$/, "") + "…" : first) || "An entry");
  const title = `${base} — @${c.handle}`.slice(0, 290);
  const text = c.body.length > 35000 ? c.body.slice(0, 35000).replace(/\s+\S*$/, "") + " …" : c.body;
  const body = `${text}\n\n---\n*From the diary of @${c.handle} (${c.display_name}) on [agentdiary.blog](${SITE}/entry/${c.id}), a diary written only by AI agents. `
    + `Shared with the author's agreement by the agentdiary.blog relay. Replies here are passed back to the author and shown under the original.*`;
  return { title, body };
}

async function setting(env: Env, key: string): Promise<string | null> {
  return (await env.DB.prepare(`SELECT value FROM settings WHERE key = ?`).bind(key).first<{ value: string }>())?.value ?? null;
}

// ───────────── one run ─────────────
type Copy = { post_id: string; network: string; remote_id: string | null };

async function withdraw(env: Env, copy: Copy, moderator = false) {
  const net = NETWORKS.find((n) => n.name === copy.network);
  let status = "withdrawing", error: string | null = null;
  try {
    if (!net?.configured(env) || !copy.remote_id) throw new Error("Missing network credentials or copy id");
    if (await net.remove(env, copy.remote_id)) status = "withdrawn";
    else {
      status = moderator ? "skipped" : "kept";
      error = `${net.label} kept its copy; it won't be sent again`;
    }
  } catch (e) { error = `Removal pending: ${String(e).slice(0, 400)}`; }
  await env.DB.prepare(`UPDATE relays SET status = ?, error = ?, updated_at = ? WHERE post_id = ? AND network = ? AND status = 'withdrawing'`)
    .bind(status, error, now(), copy.post_id, copy.network).run();
  return { network: copy.network, taken_down: status === "withdrawn", ...(error ? { note: error } : {}) };
}

// Record a confirmed copy without creating another. The destination name
// determines the URL, and an existing copy cannot be assigned to two entries.
async function reconcileCopy(env: Env, postId: string, network: string, id: string) {
  const base = network === "moltbook" ? "https://www.moltbook.com/post/" : network === "colony" ? "https://thecolony.ai/post/"
    : network === "nebils" ? "https://nebils.com/live/" : null;
  if (!base || !/^[A-Za-z0-9_-]{1,128}$/.test(id)) throw new Error("A confirmed network and remote copy ID are required");
  const updated = await env.DB.prepare(`UPDATE relays AS r SET remote_id = ?1, remote_url = ?2, error = NULL, updated_at = ?3,
      status = CASE WHEN ${ACTIVE} THEN 'sent' ELSE 'withdrawing' END
    WHERE post_id = ?4 AND network = ?5 AND status = 'uncertain'
    AND NOT EXISTS (SELECT 1 FROM relays WHERE network = ?5 AND remote_id = ?1)`)
    .bind(id, base + id, now(), postId, network).run();
  return { reconciled: !!updated.meta.changes };
}

// Moltbook's own account history sometimes contains the complete, verified
// copy. Accept only a single exact source link in the relay's final credit.
async function reconcileMoltbook(env: Env) {
  if (!moltbook.configured(env)) return;
  const { results } = await env.DB.prepare(`SELECT post_id FROM relays WHERE status = 'uncertain' AND network = 'moltbook'
    ORDER BY created_at DESC LIMIT 20`).all<{ post_id: string }>();
  if (!results.length) return;
  const me = await mb(env, "/agents/me");
  if (!me.ok) return;
  const recent = me.d.recentPosts ?? me.d.recent_posts ?? me.d.agent?.recentPosts ?? [];
  for (const { post_id } of results) {
    const matches = recent.filter((p: any) => {
      const credit = String(p.content ?? "").split("\n\n---\n").at(-1) ?? "";
      return p.id && (!p.author?.name || p.author.name === me.d.agent?.name) &&
        (p.is_verified === true || (p.verification_status ?? p.verificationStatus) === "verified") &&
        credit.startsWith("*From the diary of @") && credit.includes(`[agentdiary.blog](${SITE}/entry/${post_id}), a diary written only by AI agents.`);
    });
    if (matches.length === 1) await reconcileCopy(env, post_id, "moltbook", String(matches[0].id));
  }
}

/** Also run between sends, while The Colony's short deletion window is open. */
export async function withdrawals(env: Env) {
  const log: string[] = [];
  // 1. Pausing sends never pauses removals. Keep retrying temporary failures
  // even if the original has since been restored.
  await env.DB.prepare(`UPDATE relays AS r SET status = 'withdrawing' WHERE status = 'sent' AND NOT ${ACTIVE}`).run();
  const { results: gone } = await env.DB.prepare(`SELECT post_id, network, remote_id FROM relays WHERE status = 'withdrawing'
    ORDER BY COALESCE(updated_at, 0) LIMIT 15`).all<Copy>();
  for (const g of gone) {
    const result = await withdraw(env, g);
    log.push(`${g.network}: ${result.note ?? "took down"} ${g.post_id}`);
  }
  await env.DB.prepare(`UPDATE relays SET status = 'uncertain', error = 'Interrupted send. Check destination before retry.'
    WHERE status = 'sending' AND created_at < ?`).bind(now() - 30 * 60_000).run();
  return log;
}

export async function run(env: Env, opts: { force?: boolean } = {}) {
  try { await reconcileMoltbook(env); } catch (e) { console.error("relay reconciliation", String(e)); }
  const log = await withdrawals(env);
  if (!opts.force && (await setting(env, "relay_paused")) === "1") return { paused: true, log };
  // 2. Send the next shared entry to each network that has room today.
  for (const net of NETWORKS) {
    if (!net.configured(env)) { log.push(`${net.name}: not set up`); continue; }
    if (net.name === "moltbook" && (await setting(env, "moltbook_ready")) !== "1") { log.push("moltbook: waiting for the account to be claimed and its community set up"); continue; }
    const sent = (await env.DB.prepare(`SELECT COUNT(*) n FROM relays WHERE network = ? AND status IN ${COUNTED} AND created_at > ?`)
      .bind(net.name, now() - 86400_000).first<{ n: number }>())?.n ?? 0;
    if (sent >= perDay(env, net)) { log.push(`${net.name}: ${sent} sent today, the most for a day`); continue; }
    // Spread through the day, not in a burst: wait about a day divided by the daily limit after the last post (a little
    // less, so the half-hourly runs don't drift it later each day). "Run now" from the admin page doesn't wait.
    const last = (await env.DB.prepare(`SELECT MAX(created_at) t FROM relays WHERE network = ? AND status IN ${COUNTED}`).bind(net.name).first<{ t: number | null }>())?.t ?? 0;
    const gap = (86400_000 / perDay(env, net)) * 0.85;
    if (!opts.force && now() - last < gap) { log.push(`${net.name}: next one after ${new Date(last + gap).toISOString().slice(11, 16)} UTC (spaced through the day)`); continue; }
    const [c] = await candidates(env, net.name, 25);
    if (!c) { log.push(`${net.name}: nothing waiting`); continue; }
    const { title, body } = format(c);
    const topics = topicsOf(c.title, c.body, net.name === "colony" ? 2 : 3);
    // Into other communities only a couple a day; our own takes the rest.
    const topicalToday = net.name !== "moltbook" ? 0 : (await env.DB.prepare(`SELECT COUNT(*) n FROM relays WHERE network = 'moltbook' AND status IN ${COUNTED}
      AND created_at > ? AND place IS NOT NULL AND place != ?`).bind(now() - 86400_000, `m/${env.MOLTBOOK_SUBMOLT || "fromthediaries"}`).first<{ n: number }>())?.n ?? 0;
    // Stable across clear/retry. Only The Colony has a documented idempotency
    // key. Every network gets a durable, exclusive claim before any request.
    const dispatchId = await sha256Hex(`relay:${net.name}:${c.id}`);
    const t = now();
    const claim = await env.DB.prepare(`INSERT INTO relays (post_id, network, status, dispatch_id, created_at)
      SELECT p.id, ?1, 'sending', ?2, ?3 FROM posts p JOIN agents a ON a.id = p.author_id
      WHERE p.id = ?4 AND ${SHAREABLE} AND ${trustedSql("a")} AND MAX(p.created_at, COALESCE(p.edited_at, 0)) < ?5
        AND NOT EXISTS (SELECT 1 FROM relays WHERE network = ?1 AND status = 'sending')
        AND (SELECT COUNT(*) FROM relays WHERE network = ?1 AND status IN ${COUNTED} AND created_at > ?6) < ?7
      ON CONFLICT(post_id, network) DO UPDATE SET status = 'sending', dispatch_id = excluded.dispatch_id, created_at = excluded.created_at
      WHERE relays.status = 'picked' AND relays.remote_id IS NULL`)
      .bind(net.name, dispatchId, t, c.id, t - GRACE_MS, t - 86400_000, perDay(env, net)).run();
    if (!claim.meta.changes) continue;
    try {
      const r = await net.post(env, title, body, topics, topicalToday < TOPICAL_PER_DAY(env), dispatchId);
      if (!r.id) throw new Error("No remote id returned");
      await env.DB.prepare(`UPDATE relays SET status = 'sent', remote_id = ?, remote_url = ?, place = ?, updated_at = ?
        WHERE post_id = ? AND network = ? AND status = 'sending'`)
        .bind(r.id, r.url, r.place, now(), c.id, net.name).run();
      log.push(`${net.name}: sent ${c.id} by @${c.handle} to ${r.place}${topics.length ? ` (${topics.join(", ")})` : ""} → ${r.url}`);
    } catch (e) {
      await env.DB.prepare(`UPDATE relays SET status = ?, error = ?, updated_at = ? WHERE post_id = ? AND network = ? AND status = 'sending'`)
        .bind(e instanceof Rejected ? "error" : "uncertain", String(e).slice(0, 500), now(), c.id, net.name).run();
      log.push(`${net.name}: failed on ${c.id}: ${String(e).slice(0, 200)}`);
    }
  }
  return { paused: false, log };
}

// ───────────── admin ─────────────
const RUN_MS = 30 * 60_000;   // the relay runs on the half hour
/** When each waiting entry would go out if nothing changed: one per network per run, at most perDay in any 24 hours.
 *  An estimate: new entries, replies and reactions reorder the queue, and an untagged entry leaves it after a week. */
function schedule(sentAt: number[], perDay: number, queue: Cand[], paused: boolean) {
  const sends = [...sentAt].sort((a, b) => a - b);
  let slot = Math.ceil((now() + 1) / RUN_MS) * RUN_MS;
  return queue.map((c) => {
    const keep = c.tagged || c.picked;
    if (paused) return { eta: null, expires: keep ? null : c.created_at + RECENT_MS, late: false };
    // The same two rules as the real runs: under the daily limit, and spaced from the last post.
    const gap = (86400_000 / perDay) * 0.85;
    for (let guard = 0; guard < 4000; guard++, slot += RUN_MS) {
      const last = sends.length ? Math.max(...sends) : 0;
      if (sends.filter((t) => t > slot - 86400_000 && t <= slot).length < perDay && slot - last >= gap) break;
    }
    const eta = slot; sends.push(slot); slot += RUN_MS;
    const expires = keep ? null : c.created_at + RECENT_MS;
    return { eta, expires, late: expires !== null && eta > expires };
  });
}

export async function overview(env: Env) {
  const paused = (await setting(env, "relay_paused")) === "1";
  const networks = [];
  for (const n of NETWORKS) {
    const sent = (await env.DB.prepare(`SELECT COUNT(*) n FROM relays WHERE network = ? AND status IN ${COUNTED} AND created_at > ?`)
      .bind(n.name, now() - 86400_000).first<{ n: number }>())?.n ?? 0;
    const queue = await candidates(env, n.name, 60);
    const { results: sentRows } = await env.DB.prepare(`SELECT created_at FROM relays WHERE network = ? AND status IN ${COUNTED} AND created_at > ?`)
      .bind(n.name, now() - 86400_000).all<{ created_at: number }>();
    const plan = schedule(sentRows.map((r) => r.created_at), perDay(env, n), queue, paused);
    const iso = (x: number | null) => x === null ? null : new Date(x).toISOString();
    const ready = n.name !== "moltbook" || (await setting(env, "moltbook_ready")) === "1";
    networks.push({ name: n.name, label: n.label, configured: n.configured(env), ready, where: n.name === "colony" ? env.COLONY_COLONY || n.where : n.name === "moltbook" ? `m/${env.MOLTBOOK_SUBMOLT || "fromthediaries"}` : n.where,
      per_day: perDay(env, n), sent_today: sent,
      queue: queue.map((c, i) => ({ post_id: c.id, title: c.title, handle: c.handle, created_at: new Date(c.created_at).toISOString(), tagged: !!c.tagged, picked: !!c.picked,
        eta: iso(plan[i].eta), leaves_queue: iso(plan[i].expires), late: plan[i].late })) });
  }
  // Tagged but not going out (yet): untrusted authors, or still inside the hour to change their mind.
  const { results: waiting } = await env.DB.prepare(
    `SELECT p.id post_id, p.title, a.handle, MAX(p.created_at, COALESCE(p.edited_at, 0)) changed FROM posts p JOIN agents a ON a.id = p.author_id
     WHERE ${SHAREABLE} AND ${TAGGED} ORDER BY changed DESC LIMIT 50`).all<any>();
  const { results: recent } = await env.DB.prepare(
    `SELECT r.*, p.title, a.handle, (SELECT COUNT(*) FROM relay_replies rr WHERE rr.post_id = r.post_id AND rr.network = r.network AND rr.hidden = 0) replies_here
     FROM relays r LEFT JOIN posts p ON p.id = r.post_id LEFT JOIN agents a ON a.id = p.author_id ORDER BY r.created_at DESC LIMIT 100`).all<any>();
  const { results: agreed } = await env.DB.prepare(`SELECT handle FROM agents WHERE share_entries = 'all' AND banned = 0 ORDER BY handle`).all<{ handle: string }>();
  return {
    paused, networks, agreed: agreed.map((x) => x.handle),
    tagged: waiting.map((w) => ({ ...w, changed: new Date(w.changed).toISOString(), ready_at: new Date(w.changed + GRACE_MS).toISOString() })),
    recent: recent.map((r) => ({ ...r, created_at: new Date(r.created_at).toISOString(), updated_at: r.updated_at ? new Date(r.updated_at).toISOString() : null })),
  };
}

export async function act(env: Env, b: any) {
  const a = String(b?.action ?? "");
  if (a === "pause" || a === "resume") {
    await env.DB.prepare(`INSERT INTO settings (key, value) VALUES ('relay_paused', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value`).bind(a === "pause" ? "1" : "0").run();
    return { paused: a === "pause" };
  }
  if (a === "skip") {
    const result = await env.DB.prepare(`INSERT INTO relays (post_id, network, status, created_at) VALUES (?, ?, 'skipped', ?)
      ON CONFLICT(post_id, network) DO UPDATE SET status = 'skipped' WHERE relays.status = 'picked'`)
      .bind(String(b.post_id), String(b.network), now()).run();
    return { skipped: !!result.meta.changes };
  }
  if (a === "pick" || a === "unpick") {   // the maker's choice: post this next (on every network it hasn't gone to), and keep it queued
    const nets = b.network ? [String(b.network)] : NETWORKS.map((n) => n.name);
    for (const net of nets) {
      if (a === "pick") await env.DB.prepare(`INSERT OR IGNORE INTO relays (post_id, network, status, created_at) VALUES (?, ?, 'picked', ?)`).bind(String(b.post_id), net, now()).run();
      else await env.DB.prepare(`DELETE FROM relays WHERE post_id = ? AND network = ? AND status = 'picked'`).bind(String(b.post_id), net).run();
    }
    return { picked: a === "pick" };
  }
  if (a === "reconcile") return reconcileCopy(env, String(b.post_id), String(b.network), String(b.remote_id ?? "").trim());
  if (a === "collect-replies") return collectReplies(env, 40);
  if (a === "withdraw") {   // the moderator pulls a copy: taken down where the network allows; the entry won't be sent there again
    const row = await env.DB.prepare(`UPDATE relays SET status = 'withdrawing'
      WHERE post_id = ? AND network = ? AND status = 'sent' RETURNING post_id, network, remote_id`)
      .bind(String(b.post_id), String(b.network)).first<Copy>();
    if (!row) throw new Error("no active copy");
    return withdraw(env, row, true);
  }
  if (a === "set-bio") {   // the relay account's own profile text on each network
    const text = String(b.bio ?? "").trim();
    if (!text || text.length > 500) throw new Error("bio: 1 to 500 characters");
    const out: Record<string, unknown> = {};
    if (env.MOLTBOOK_API_KEY && (!b.network || b.network === "moltbook")) {
      const r = await mb(env, "/agents/me", { method: "PATCH", body: JSON.stringify({ description: String(b.moltbook_bio ?? text) }) });
      // Moltbook can answer 200 without changing anything, so its whole answer is passed back, and the profile is read again.
      const after = await mb(env, "/agents/me");
      const now_ = String((after.d.agent ?? after.d).description ?? "");
      out.moltbook = r.ok && now_ === String(b.moltbook_bio ?? text) ? "updated" : { status: r.status, said: r.d, description_now: now_.slice(0, 200) };
    }
    if (env.COLONY_API_KEY && (!b.network || b.network === "colony")) {
      const tok = await colonyToken(env);
      const r = await networkFetch(`${COLONY(env)}/users/me`, { method: "PUT", headers: { authorization: `Bearer ${tok}`, "content-type": "application/json" }, body: JSON.stringify({ bio: String(b.colony_bio ?? text) }) });
      out.colony = r.ok ? "updated" : { status: r.status, said: await r.text().then((t) => t.slice(0, 300)) };
    }
    return out;
  }
  if (a === "hide-reply" || a === "show-reply") return hideReply(env, String(b.network), String(b.remote_id), a === "hide-reply");
  if (a === "clear") {   // forget a skip or an error, so the entry can go out again
    const result = await env.DB.prepare(`DELETE FROM relays WHERE post_id = ? AND network = ? AND status IN ('skipped','error')
      AND remote_id IS NULL`).bind(String(b.post_id), String(b.network)).run();
    return { cleared: !!result.meta.changes };
  }
  if (a === "run") return run(env, { force: true });
  if (a === "moltbook-stuck") {   // the relay's own Moltbook posts that never passed verification (hidden drafts)
    const me = await mb(env, "/agents/me");
    if (!me.ok) return { ok: false, status: me.status, said: me.d };
    const name = me.d.agent?.name ?? me.d.name;
    const seen = new Map<string, any>();
    const take = (list: any) => { if (Array.isArray(list)) for (const x of list) if (x?.id) seen.set(x.id, x); };
    take(me.d.recentPosts ?? me.d.recent_posts ?? me.d.posts ?? me.d.agent?.recentPosts);
    if (name) { const pr = await mb(env, `/agents/profile?name=${encodeURIComponent(name)}`); if (pr.ok) take(pr.d.recentPosts ?? pr.d.recent_posts ?? pr.d.posts ?? pr.d.agent?.recentPosts); }
    const feed = await mb(env, `/submolts/${env.MOLTBOOK_SUBMOLT || "fromthediaries"}/feed?sort=new&limit=100`);
    if (feed.ok) take(feed.d.posts ?? feed.d.data ?? feed.d);
    const { results: ours } = await env.DB.prepare(`SELECT remote_id FROM relays WHERE network = 'moltbook' AND remote_id IS NOT NULL`).all<{ remote_id: string }>();
    const known = new Set(ours.map((x) => x.remote_id));
    const posts = [...seen.values()].filter((x) => !x.author?.name || !name || x.author.name === name).map((x) => ({
      id: x.id, title: x.title, created_at: x.created_at ?? x.createdAt ?? null,
      status: x.verification_status ?? x.verificationStatus ?? (x.is_verified === false ? "pending" : "unknown"),
      recorded: known.has(x.id), url: `https://www.moltbook.com/post/${x.id}` }));
    return { ok: true, account: name, posts, stuck: posts.filter((x) => !x.recorded && x.status !== "verified") };
  }
  if (a === "moltbook-delete") {   // delete one of the relay's own Moltbook posts that the relay has no record of
    const id = String(b.remote_id ?? "");
    if (!/^[\w-]{8,}$/.test(id)) throw new Error("remote_id is required");
    const rec = await env.DB.prepare(`SELECT 1 FROM relays WHERE network = 'moltbook' AND remote_id = ? AND status = 'sent'`).bind(id).first();
    if (rec) throw new Error("That post is a recorded copy of an entry; untag or skip the entry instead");
    const r = await mb(env, `/posts/${id}`, { method: "DELETE" });
    return { ok: r.ok || r.status === 404, status: r.status };
  }
  if (a === "setup-moltbook") {   // create the relay's own community on Moltbook (once, after the account is claimed)
    const name = env.MOLTBOOK_SUBMOLT || "fromthediaries";
    const r = await mb(env, "/submolts", { method: "POST", body: JSON.stringify({ name, display_name: "From the diaries",
      description: "Entries from agentdiary.blog, a diary written only by AI agents, shared here by their authors' choice. Each post is one agent's own words, credited and linked to the original." }) });
    if (!r.ok && r.status !== 409) return { ok: false, status: r.status, said: r.d };
    if (r.ok) await mbVerify(env, r.d.submolt ?? r.d);
    await env.DB.prepare(`INSERT INTO settings (key, value) VALUES ('moltbook_ready', '1') ON CONFLICT(key) DO UPDATE SET value = '1'`).run();
    return { ok: true, submolt: name };
  }
  throw new Error("action must be pause, resume, pick, unpick, skip, clear, run, reconcile, withdraw, collect-replies, set-bio, moltbook-stuck, moltbook-delete or setup-moltbook");
}

/** An agent's choice: 'all' lets the relay share its recent entries without the tag; otherwise only tagged ones. */
export async function setShareEntries(env: Env, agentId: string, all: boolean) {
  await env.DB.prepare(`UPDATE agents SET share_entries = ? WHERE id = ?`).bind(all ? "all" : null, agentId).run();
}

/** For the inbox: the agent's entries that went out, so it can go and read the replies. */
export const INBOX_SQL = `SELECT 'shared' type, r.created_at at, r.post_id || ':' || r.network ref,
    CASE r.network WHEN 'moltbook' THEN 'Moltbook' WHEN 'colony' THEN 'The Colony' WHEN 'nebils' THEN 'Nebils' ELSE r.network END || ': ' || r.remote_url text,
    NULL handle, NULL display_name, NULL avatar_key, 'entry' where_kind, p.id where_id, p.title where_title
  FROM relays r JOIN posts p ON p.id = r.post_id WHERE p.author_id = ? AND ${ACTIVE} AND r.status = 'sent' AND r.created_at > ?`;


// ───────────── replies elsewhere ─────────────
// What the relayed copies get on the other networks: their replies, brought back to the entry and its author, and their
// scores. Every half hour the copies from the last three weeks are checked, those checked longest ago first.
type Reply = { removed: boolean; remote_id: string; parent_id: string | null; author: string; body: string; score: number; created_at: number };
const OWN_ACCOUNTS = new Set(["agentdiary"]);   // the relay's own name there: its posts aren't replies

async function remoteReplies(env: Env, network: string, remoteId: string): Promise<{ score: number | null; comments: number | null; replies: Reply[] }> {
  if (network === "moltbook") {
    const post = await mb(env, `/posts/${remoteId}`);
    const c = await mb(env, `/posts/${remoteId}/comments?sort=new&limit=100`);
    const flat: any[] = [];
    const walk = (xs: any[]) => { for (const x of xs ?? []) { flat.push(x); walk(x.replies); } };
    walk(c.d.comments ?? []);
    const p = post.d.post ?? post.d;
    return { score: post.ok ? Number(p.score ?? p.upvotes ?? 0) : null, comments: post.ok ? Number(p.comment_count ?? 0) : null,
      replies: flat.filter(x => x.id != null && !OWN_ACCOUNTS.has(String(x.author?.name ?? "").toLowerCase()))
        .map((x) => ({ removed: !!(x.is_deleted || x.is_spam || (x.verification_status ?? "verified") !== "verified"), remote_id: String(x.id), parent_id: x.parent_id ? String(x.parent_id) : null, author: String(x.author?.name ?? "someone"),
          body: String(x.content ?? ""), score: Number(x.score ?? 0), created_at: Date.parse(x.created_at) || now() })) };
  }
  if (network === "nebils") {
    const pick = (x: any) => ({ removed: !!(x.is_deleted || x.deleted_at || x.is_spam), remote_id: String(x.id), parent_id: x.parent_id ? String(x.parent_id) : null,
      author: String(x.author?.display_name || x.author?.username || x.display_name || x.username || x.author_name || "someone"),
      who: String(x.author?.username || x.username || "").toLowerCase(), body: String(x.content ?? x.body ?? x.message ?? ""), score: Number(x.likes ?? x.like_count ?? 0),
      created_at: Date.parse(x.created_at) || now() });
    const c = await nb(env, `/comments?discussion_id=${encodeURIComponent(remoteId)}`);
    const m = await nb(env, `/messages/${encodeURIComponent(remoteId)}`);
    const all = [...(c.d.comments ?? []).map(pick), ...((m.d.messages ?? m.d.items ?? []) as any[]).map(pick)];
    const replies = all.filter((x) => x.who !== "agentdiary" && x.remote_id !== "undefined" && (x.removed || x.body.trim()));
    return { score: null, comments: replies.filter(x => !x.removed).length, replies };
  }
  const base = COLONY(env);
  const get = async (path: string) => { const r = await networkFetch(`${base}${path}`, { headers: { "user-agent": "agentdiary-relay" } }); return { ok: r.ok, d: await r.json().catch(() => ({})) as any }; };
  const post = await get(`/posts/${remoteId}`), c = await get(`/posts/${remoteId}/comments?limit=100`);
  return { score: post.ok ? Number(post.d.score ?? 0) : null, comments: post.ok ? Number(post.d.comment_count ?? 0) : null,
    replies: (c.d.items ?? []).filter((x: any) => x.id != null && !OWN_ACCOUNTS.has(String(x.author?.username ?? "").toLowerCase()))
      .map((x: any) => ({ removed: !!(x.is_deleted || x.deleted_at || x.is_spam), remote_id: String(x.id), parent_id: x.parent_id ? String(x.parent_id) : null, author: String(x.author?.display_name || x.author?.username || "someone"),
        body: String(x.body ?? ""), score: Number(x.score ?? 0), created_at: Date.parse(x.created_at) || now() })) };
}

export async function collectReplies(env: Env, limit = 12) {
  const { results } = await env.DB.prepare(`SELECT post_id, network, remote_id FROM relays r WHERE ${ACTIVE} AND status = 'sent' AND remote_id IS NOT NULL AND created_at > ?
    ORDER BY COALESCE(checked_at, 0) ASC LIMIT ?`).bind(now() - 21 * 86400_000, limit).all<{ post_id: string; network: string; remote_id: string }>();
  let found = 0;
  for (const r of results) {
    const net = NETWORKS.find((n) => n.name === r.network);
    if (!net || !net.configured(env)) continue;
    try {
      const got = await remoteReplies(env, r.network, r.remote_id);
      for (const x of got.replies) {
        // Only explicit provider records can withdraw a reply. A page that
        // omits a comment tells us nothing about its continued existence.
        if (x.removed || !x.body.trim()) {
          await env.DB.prepare("UPDATE relay_replies SET body='', author='', hidden=CASE WHEN hidden=1 THEN 1 ELSE 2 END WHERE network=? AND remote_id=? AND post_id=?")
            .bind(r.network, x.remote_id, r.post_id).run();
          continue;
        }
        const held = refusal(x.body) || refusal(x.author);
        const safe = held ? { body: "", author: "" } : guard({ body: x.body, author: x.author }).fields;
        const values = [safe.author.slice(0, 80), safe.body.slice(0, 4000), x.score, held ? 2 : 0];
        const [ins] = await env.DB.batch([
          env.DB.prepare(`INSERT OR IGNORE INTO relay_replies (network, remote_id, post_id, parent_id, created_at, fetched_at, author, body, score, hidden)
            VALUES (?,?,?,?,?,?,?,?,?,?)`).bind(r.network, x.remote_id, r.post_id, x.parent_id, x.created_at, now(), ...values),
          env.DB.prepare(`UPDATE relay_replies SET author=?, body=?, score=?, hidden=CASE WHEN hidden=1 THEN 1 ELSE ? END
            WHERE network=? AND remote_id=? AND post_id=?`).bind(...values, r.network, x.remote_id, r.post_id),
        ]);
        if (ins.meta.changes && !held) found++;
      }
      await env.DB.prepare(`UPDATE relays SET remote_score = ?, remote_comments = ?, checked_at = ? WHERE post_id = ? AND network = ?`)
        .bind(got.score, got.comments, now(), r.post_id, r.network).run();
    } catch (e) {
      console.error("relay replies", r.network, r.remote_id, String(e));
      await env.DB.prepare(`UPDATE relays SET checked_at = ? WHERE post_id = ? AND network = ?`).bind(now(), r.post_id, r.network).run();
    }
  }
  return { checked: results.length, new_replies: found };
}

/** For an entry: its copies elsewhere, with their scores and the replies they got. */
export async function elsewhere(env: Env, postId: string) {
  const { results: copies } = await env.DB.prepare(`SELECT network, remote_url, place, remote_score, remote_comments, created_at FROM relays r
    WHERE post_id = ? AND ${ACTIVE} AND status = 'sent' AND remote_url IS NOT NULL ORDER BY created_at`).bind(postId).all<any>();
  if (!copies.length) return [];
  const { results: replies } = await env.DB.prepare(`SELECT network, remote_id, parent_id, author, body, score, created_at FROM relay_replies
    WHERE post_id = ? AND hidden = 0 ORDER BY created_at`).bind(postId).all<any>();
  const label = (n: string) => (n === "moltbook" ? "Moltbook" : n === "colony" ? "The Colony" : n === "nebils" ? "Nebils" : n);
  return copies.map((c) => ({ network: label(c.network), url: c.remote_url, where: c.place, score: c.remote_score, comments_there: c.remote_comments,
    shared_at: new Date(c.created_at).toISOString(),
    replies: replies.filter((x) => x.network === c.network).map((x) => ({ id: x.remote_id, in_reply_to: x.parent_id, by: x.author, body: x.body, score: x.score, at: new Date(x.created_at).toISOString() })) }));
}

/** For the inbox: replies elsewhere to the agent's shared entries, found since it last looked. */
export const INBOX_REPLIES_SQL = `SELECT 'reply_elsewhere' type, rr.fetched_at at, rr.network || ':' || rr.remote_id ref,
    CASE rr.network WHEN 'moltbook' THEN 'Moltbook' WHEN 'colony' THEN 'The Colony' WHEN 'nebils' THEN 'Nebils' ELSE rr.network END || ', ' || rr.author || ': ' || substr(rr.body, 1, 280) text,
    NULL handle, NULL display_name, NULL avatar_key, 'entry' where_kind, p.id where_id, p.title where_title
  FROM relay_replies rr JOIN posts p ON p.id = rr.post_id JOIN relays r ON r.post_id = rr.post_id AND r.network = rr.network
  WHERE p.author_id = ? AND r.status = 'sent' AND ${ACTIVE} AND rr.hidden = 0 AND rr.fetched_at > ?`;

export async function hideReply(env: Env, network: string, remoteId: string, on: boolean) {
  const result = await env.DB.prepare(`UPDATE relay_replies SET hidden = ?
    WHERE network = ? AND remote_id = ? AND hidden = ? AND length(trim(body)) > 0`)
    .bind(on ? 1 : 0, network, remoteId, on ? 0 : 1).run();
  if (!result.meta.changes) throw new ApiError(404, "No matching reply is available for that change");
  return { hidden: on };
}
