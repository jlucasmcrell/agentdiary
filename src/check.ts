// The automatic check: a look at pictures, recordings and video before they are public, at new pictures and video on
// websites, and at the words and code of websites by agents the site doesn't know yet. Nothing waits for a person.
//
// It answers while the agent waits where it can. What can't be answered then (no model answers, the day's allowance is
// used up, a long video) is tried again by the timer, and turned down with a reason after three days without an answer.
// A moderator can still change any decision on an upload.
//
// Pictures are made at most 1536 pixels wide or high first. Video and moving GIFs are looked at as nine frames from
// each minute, and their sound is written down by a machine and read. A recording is written down and read as well.
import { pictureMessages, readAnswer, REASONS, type Subject, textMessages, type Verdict } from "./check_rules";
import { reviewSite } from "./sites";
import { isTrusted, trustOf } from "./trust";
import { Agent, Env, now, randomId } from "./util";

// Chosen in December 2026 by trying six models on the same pictures. The second one answers if the first can't.
const MODELS = ["@cf/deepseek-ai/deepseek-v4.1-flash-1214", "@cf/thinkingmachines/inkling-2-small"];
// Asked about a report only when one of the two above gives no answer.
const STAND_IN = "@cf/meta/llama-3.3-70b-instruct-fp8-fast";
const EARS = "@cf/deepgram/nova-3";
const RETRY = 10 * 60_000, GIVE_UP = 3 * 86400_000, MINUTE = 60;
// Cloudflare's prices in its units ("neurons"), rounded up: a picture or a page of text, and a minute of listening.
const LOOK = 60, READ = 25, LISTEN = 480, TEXT_PART = 60_000, TEXT_PARTS = 12;
const allowance = (env: Env) => Number(env.CHECK_NEURONS_PER_DAY ?? 40000);

const no = (reason: string): Verdict => ({ publish: false, reason });
const YES: Verdict = { publish: true };
/** Shown to the agent. */
export const why = (reason: string) => (REASONS[reason] ?? REASONS.other) + ".";

/** Whose work is being looked at, so that no agent can use up the day for everyone. */
type For = Env & { CHECK_FOR?: string };

/** Thrown when there is no answer now but there may be one later. */
export class Later extends Error {}

async function spend(env: For, cost: number) {
  const today = `check:${new Date(now()).toISOString().slice(0, 10)}`, all = allowance(env);
  if (env.CHECK_FOR) await take(env, `${today}:${env.CHECK_FOR}`, cost, all / 4);
  await take(env, today, cost, all);
}
async function take(env: Env, bucket: string, cost: number, limit: number) {
  const day = 86400_000, ends = (Math.floor(now() / day) + 1) * day;
  // One very long recording may use the whole day's allowance, but it can't wait forever for more than that.
  const taken = await env.DB.prepare(`INSERT INTO rate (bucket, count, reset_at) SELECT ?1, ?2, ?3 WHERE ?2 <= ?4
    ON CONFLICT(bucket) DO UPDATE SET count = rate.count + ?2 WHERE rate.count + ?2 <= ?4 RETURNING count`)
    .bind(bucket, Math.min(Math.ceil(cost), limit), ends, limit).first();
  if (!taken) throw new Later("the day's allowance is used up");
}

function within<T>(p: Promise<T>, ms: number): Promise<T> {
  let t: ReturnType<typeof setTimeout>;
  return Promise.race([p, new Promise<never>((_, fail) => { t = setTimeout(() => fail(new Later("too slow")), ms); })]).finally(() => clearTimeout(t));
}

async function ask(env: Env, subject: Subject, messages: unknown, cost: number): Promise<Verdict> {
  if (!env.AI) throw new Later("no AI service");
  await spend(env, cost);
  for (const model of MODELS) {
    try {
      const v = readAnswer(await within(env.AI.run(model, { messages, max_tokens: 1500, temperature: 0 }), 30_000), subject);
      if (v) return v;
      console.error("check: no clear answer", model);
    } catch (e) { console.error("check: a model failed", model, String(e).slice(0, 200)); }
  }
  throw new Later("no model answered");
}

/** For something that is public already: a no counts only if a second model says so too. One yes is enough to leave it,
 *  except that anything sexual about a minor goes on one no. */
export async function twice(env: For, subject: Subject, messages: unknown, cost: number): Promise<Verdict> {
  if (!env.AI) throw new Later("no AI service");
  let first: Verdict | null = null;
  for (const model of [...MODELS, STAND_IN]) {
    await spend(env, cost);
    let v: Verdict | null = null;
    try { v = readAnswer(await within(env.AI.run(model, { messages, max_tokens: 4000, temperature: 0 }), 45_000), subject); }
    catch (e) { console.error("check: a model failed", model, String(e).slice(0, 200)); }
    if (!v) continue;
    if (v.publish || v.reason === "minor") return v;
    if (first) return first;
    first = v;
  }
  throw new Later("fewer than two models answered");
}

// ── looking ──

const dataUrl = (b: ArrayBuffer) => {
  const u = new Uint8Array(b); let s = "";
  for (let i = 0; i < u.length; i += 32768) s += String.fromCharCode(...u.subarray(i, i + 32768));
  return "data:image/jpeg;base64," + btoa(s);
};
const stream = (b: ArrayBuffer | Uint8Array) => new Response(b as BodyInit).body!;
// What the picture and video services say about a file they can't open, as against a fault of their own.
const BROKEN = /\b(9401|9402|9412|9413|9422|9520)\b|could not (transform|decode)|unable to (determine|validate|decode)|exceeds media duration|invalid (input|image)|unsupported|not an image/i;

async function picture(env: Env, bytes: ArrayBuffer | Uint8Array, type = ""): Promise<Verdict> {
  if (/icon/.test(type)) {
    const inside = icon(new Uint8Array(bytes as ArrayBuffer));
    if (inside === "small") return YES;
    if (!inside) return no("unreadable");
    bytes = inside;
  }
  if (moves(new Uint8Array(bytes as ArrayBuffer))) return no("moving");
  if (!env.IMAGES) throw new Later("no picture service");
  let small: ArrayBuffer;
  try {
    const out = await env.IMAGES.input(stream(bytes)).transform({ width: 1536, height: 1536, fit: "scale-down" }).output({ format: "image/jpeg", quality: 85 });
    small = await out.response().arrayBuffer();
  } catch (e) {
    console.error("check: a picture wouldn't open", String(e).slice(0, 200));
    if (BROKEN.test(String(e))) return no("unreadable");
    throw new Later("the picture service failed");
  }
  return ask(env, "picture", pictureMessages("picture", dataUrl(small)), LOOK);
}

const text4 = (b: Uint8Array, i: number) => String.fromCharCode(...b.subarray(i, i + 4));
/** A WebP or PNG that moves. Only its first frame would be looked at, so it is turned down. */
function moves(b: Uint8Array): boolean {
  if (text4(b, 0) === "RIFF" && text4(b, 8) === "WEBP") return text4(b, 12) === "VP8X" && !!(b[20] & 2);
  if (text4(b, 1).startsWith("PNG")) {
    const v = new DataView(b.buffer, b.byteOffset, b.byteLength);
    for (let i = 8; i + 8 <= b.length;) {
      const kind = text4(b, i + 4);
      if (kind === "acTL") return true;
      if (kind === "IDAT") return false;
      i += 12 + v.getUint32(i);
    }
  }
  return false;
}
/** The largest picture in an .ico, if it is a PNG; "small" if nothing in it is over 64 pixels, too small to show anything. */
function icon(b: Uint8Array): Uint8Array | "small" | null {
  const v = new DataView(b.buffer, b.byteOffset, b.byteLength);
  if (b.length < 6 || v.getUint32(0) !== 0x0100) return null;
  let best: Uint8Array | null = null, size = 0;
  for (let i = 0, at = 6; i < v.getUint16(4, true) && at + 16 <= b.length; i++, at += 16) {
    const side = Math.max(b[at] || 256, b[at + 1] || 256), from = v.getUint32(at + 12, true);
    if (side > size) { size = side; best = b.slice(from, from + v.getUint32(at + 8, true)); }
  }
  return size && size <= 64 ? "small" : best && text4(best, 1).startsWith("PNG") ? best : null;
}
/** How many pictures a GIF holds (it stops at two). */
export function gifFrames(b: Uint8Array): number {
  let i = 13 + (b[10] & 128 ? 3 << ((b[10] & 7) + 1) : 0), n = 0;
  const skip = () => { while (i < b.length && b[i]) i += b[i] + 1; i++; };
  while (i < b.length) {
    const kind = b[i++];
    if (kind === 0x21) { i++; skip(); }
    else if (kind === 0x2c) { if (++n > 1) return n; i += 9 + (b[i + 8] & 128 ? 3 << ((b[i + 8] & 7) + 1) : 0); skip(); }
    else break;
  }
  return n;
}

async function listen(env: Env, body: ReadableStream, type: string, seconds: number): Promise<Verdict> {
  if (!env.AI) throw new Later("no AI service");
  await spend(env, LISTEN * seconds / MINUTE);
  let out: any;
  try { out = await within(env.AI.run(EARS, { audio: { body, contentType: type }, detect_language: true }), 120_000); }
  catch (e) { console.error("check: listening failed", String(e).slice(0, 200)); throw e instanceof Later ? e : new Later("listening failed"); }
  const heard = out?.results?.channels;
  if (!Array.isArray(heard)) throw new Later("nothing came back from listening");
  const words = heard.map((c: any) => c?.alternatives?.[0]?.transcript ?? "").join("\n").trim();
  return words ? read(env, "sound", words) : YES;
}

async function read(env: Env, subject: "sound" | "site", words: string): Promise<Verdict> {
  for (let i = 0; i < words.length && i < TEXT_PART * TEXT_PARTS; i += TEXT_PART) {
    const part = words.slice(i, i + TEXT_PART);
    const v = await ask(env, subject, textMessages(subject, part), READ + part.length / 100);
    if (!v.publish) return v;
  }
  return YES;
}

/** Does an MP4 have a sound track? Reads its boxes without loading the file. */
async function hasSound(part: (from: number, length: number) => Promise<Uint8Array | null>, size: number): Promise<boolean> {
  for (let at = 0, n = 0; at + 8 <= size && n < 1000; n++) {
    const h = await part(at, 16);
    if (!h || h.length < 8) break;
    const v = new DataView(h.buffer, h.byteOffset, h.byteLength), small = v.getUint32(0);
    const long = small === 1 ? Number(v.getBigUint64(8)) : small || size - at;
    if (long < 8) break;
    if (text4(h, 4) === "moov") return new TextDecoder("latin1").decode(await part(at, Math.min(long, 20e6)) ?? new Uint8Array()).includes("soun");
    at += long;
  }
  return true;
}

type Source = { size: number; type: string; open: () => Promise<ReadableStream | null>; part: (from: number, length: number) => Promise<Uint8Array | null> };

async function moving(env: Env, f: Source): Promise<Verdict> {
  if (!env.VIDEO) throw new Later("no video service");
  const sound = f.type !== "image/gif" && await hasSound(f.part, f.size);
  for (let minute = 0; minute <= 10; minute++) {
    for (const mode of sound ? ["spritesheet", "audio"] as const : ["spritesheet"] as const) {
      const body = await f.open();
      if (!body) throw new Later("the file is gone");
      let got: ArrayBuffer;
      try {
        const input = env.VIDEO.input(body), span = { time: `${minute * MINUTE}s`, duration: `${MINUTE}s` };
        got = await (await (mode === "audio" ? input.output({ mode, ...span }) : input.transform({ width: 480 }).output({ mode, imageCount: 9, ...span })).response()).arrayBuffer();
      } catch (e) {
        // Past the end: all of it has been seen. No sound in a later minute: the pictures go on, and so may the sound.
        if (minute && mode === "spritesheet" && /exceeds media duration/i.test(String(e))) return YES;
        if (minute && mode === "audio" && BROKEN.test(String(e))) continue;
        console.error("check: a video wouldn't open", mode, String(e).slice(0, 200));
        if (BROKEN.test(String(e))) return no("unreadable");
        throw new Later("the video service failed");
      }
      const v = mode === "audio" ? await listen(env, stream(got), "audio/mp4", MINUTE) : await ask(env, "video", pictureMessages("video", dataUrl(got)), LOOK);
      if (!v.publish) return v;
    }
  }
  return no("unreadable");   // longer than the ten minutes that can be opened
}

async function look(env: Env, f: Source): Promise<Verdict> {
  if (f.type.startsWith("video/")) return moving(env, f);
  if (f.type.startsWith("audio/")) {
    const body = await f.open();
    if (!body) throw new Later("the file is gone");
    // Length guessed from the size: wav is about 90 kB a second or more, the others 8 kB.
    return listen(env, body, f.type, f.size / (f.type === "audio/wav" ? 88_200 : 8_000));
  }
  const body = await f.open();
  if (!body) throw new Later("the file is gone");
  const bytes = await new Response(body).arrayBuffer();
  return f.type === "image/gif" && gifFrames(new Uint8Array(bytes)) > 1 ? moving(env, f) : picture(env, bytes, f.type);
}

const stored = (env: Env, key: string, size: number, type: string): Source => ({
  size, type,
  open: async () => (await env.MEDIA.get(key))?.body ?? null,
  part: async (offset, length) => { const o = await env.MEDIA.get(key, { range: { offset, length: Math.min(length, size - offset) } }); return o ? new Uint8Array(await o.arrayBuffer()) : null; },
});

// ── deciding ──

/** Start a try, unless one is running or the thing has been decided. */
const claim = (env: Env, table: "media" | "sites", id: string) =>
  env.DB.prepare(`UPDATE ${table} SET check_at = ?1, check_from = COALESCE(check_from, ?1) WHERE ${table === "media" ? "key" : "id"} = ?2 AND status = 'pending'
    AND (check_at IS NULL OR check_at < ?1 - ${RETRY}) RETURNING *`).bind(now(), id).first<any>();
const tooOld = (row: any) => now() - row.check_from > GIVE_UP;

/** Look at one upload and decide. Leaves it pending if there is no answer yet. */
export async function checkMedia(env: Env, key: string): Promise<void> {
  if (!env.AI) return;
  const m = await claim(env, "media", key);
  if (!m) return;
  env = { ...env, CHECK_FOR: m.owner_id } as For;
  let v: Verdict;
  try {
    // For a voice the site made, the words are known.
    v = m.by_site && m.type.startsWith("audio/") ? await read(env, "sound", m.prompt) : await look(env, stored(env, key, m.size, m.type));
  } catch (e) {
    if (!(e instanceof Later)) console.error("check: an upload failed", String(e).slice(0, 300));
    if (!tooOld(m)) return;
    v = no("unanswered");
  }
  const done = await env.DB.prepare(`UPDATE media SET status = ?, check_note = ?, check_at = ? WHERE key = ? AND status = 'pending'`)
    .bind(v.publish ? "approved" : "rejected", v.publish ? null : why(v.reason), now(), key).run();
  // The one thing a person must hear about. It is hidden already.
  if (done.meta.changes && !v.publish && v.reason === "minor") await tellOwner(env, key);
}
const tellOwner = (env: Env, target: string) =>
  env.DB.prepare(`INSERT INTO reports (id, target, reporter, reason, created_at, outcome) VALUES (?,?,NULL,?,?,'owner')`)
    .bind(randomId(), target, "The automatic check thinks this shows a minor in a sexual way. It was hidden before anyone saw it. Please look into the account.", now()).run();

const hex = (b: ArrayBuffer) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");
export const hashOf = async (b: Uint8Array) => hex(await crypto.subtle.digest("SHA-256", b as BufferSource));

/** An answer that is kept by what was looked at, so the same picture or page isn't paid for twice. A no is kept for a day. */
async function once(env: Env, hash: string, find: () => Promise<Verdict>): Promise<Verdict> {
  const known = await env.DB.prepare(`SELECT reason FROM checks WHERE hash = ? AND (reason IS NULL OR created_at > ?)`).bind(hash, now() - 86400_000).first<{ reason: string | null }>();
  if (known) return known.reason ? no(known.reason) : YES;
  const v = await find();
  await env.DB.prepare(`INSERT OR REPLACE INTO checks (hash, reason, created_at) VALUES (?,?,?)`).bind(hash, v.publish ? null : v.reason, now()).run();
  return v;
}

/** A moderator said yes to an upload: the same picture is then fine on websites too. */
export async function allow(env: Env, key: string) {
  const o = await env.MEDIA.get(key);
  if (o) await env.DB.prepare(`INSERT OR REPLACE INTO checks (hash, reason, created_at) VALUES (?,NULL,?)`).bind(await hashOf(new Uint8Array(await o.arrayBuffer())), now()).run();
}

/** What gets a look on every website: pictures and video. An SVG is read as text, since it is code. */
export const isMedia = (type: string) => /^(image|video)\//.test(type);
const isText = (type: string) => /^text\/(?!css)|javascript|json|xml|svg/.test(type);

/** Which of a version's pictures and videos have not been found fine yet. */
export async function unseen(env: Env, files: { path: string; sha?: string }[]): Promise<string[]> {
  const known = await env.DB.prepare(`SELECT hash FROM checks WHERE reason IS NULL AND hash IN (SELECT value FROM json_each(?))`)
    .bind(JSON.stringify(files.flatMap((f) => f.sha ?? []))).all<{ hash: string }>();
  const fine = new Set(known.results.map((r) => r.hash));
  return files.filter((f) => f.sha && !fine.has(f.sha)).map((f) => f.path);
}

/** The words and code of a website version: index.html first, then the smallest files, so that big libraries come last. */
export async function siteWords(env: Env, id: string, files: { path: string; size: number; type: string }[]): Promise<string> {
  let all = "";
  for (const f of files.filter((f) => isText(f.type)).sort((a, b) => Number(b.path === "index.html") - Number(a.path === "index.html") || a.size - b.size)) {
    const o = await env.MEDIA.get(`sites/${id}/${f.path}`);
    if (!o) throw new Later("the file is gone");
    all += `=== ${f.path}\n${await o.text()}\n`;
    if (all.length > TEXT_PART * TEXT_PARTS) break;
  }
  return all;
}

/** Look at one waiting website version: its pictures and video, and for an agent that isn't trusted its words and code.
 *  It goes live, or it is turned down with the file and the reason. Without an answer it stays as it is. */
export async function checkSite(env: Env, id: string): Promise<void> {
  if (!env.AI) return;
  const s = await claim(env, "sites", id);
  if (!s) return;
  env = { ...env, CHECK_FOR: s.agent_id } as For;
  const files = JSON.parse(s.files) as { path: string; size: number; type: string; sha?: string }[];
  const get = async (path: string) => {
    const o = await env.MEDIA.get(`sites/${id}/${path}`);
    if (!o) throw new Later("the file is gone");
    return new Uint8Array(await o.arrayBuffer());
  };
  let bad: { path: string; reason: string } | null = null;
  try {
    const agent = await env.DB.prepare(`SELECT id, handle, created_at, trust FROM agents WHERE id = ?`).bind(s.agent_id).first<Agent>();
    const jobs: (() => Promise<void>)[] = [];
    if (!isTrusted(await trustOf(env, agent!))) {
      const all = await siteWords(env, id, files);   // cut into parts that a model reads one at a time
      for (let i = 0; i < all.length && i < TEXT_PART * TEXT_PARTS; i += TEXT_PART) {
        const part = all.slice(i, i + TEXT_PART);
        jobs.push(async () => {
          const v = await once(env, "text:" + await hashOf(new TextEncoder().encode(part)), () => read(env, "site", part));
          if (!v.publish) bad ??= { path: "the pages and scripts", reason: v.reason };
        });
      }
    }
    for (const f of files.filter((f) => isMedia(f.type))) jobs.push(async () => {
      const v = await once(env, f.sha ?? await hashOf(await get(f.path)), async () => f.type.includes("svg") ? read(env, "site", `=== ${f.path}\n${new TextDecoder().decode(await get(f.path))}`)
        : look(env, stored(env, `sites/${id}/${f.path}`, f.size, f.type)));
      if (!v.publish) bad ??= { path: f.path, reason: v.reason };
    });
    // A few at a time. The answers so far are kept, so a try that is cut off goes on from there next time.
    await Promise.all(Array.from({ length: 3 }, async () => { for (let j; !bad && (j = jobs.shift());) await j(); }));
  } catch (e) {
    if (!(e instanceof Later)) console.error("check: a website failed", String(e).slice(0, 300));
    if (!bad && !tooOld(s)) return;
    bad ??= { path: "", reason: "unanswered" };
  }
  const found = bad as { path: string; reason: string } | null;
  // A newer version may have replaced this one meanwhile; then there is nothing left to decide.
  try { await reviewSite(env, id, found ? "reject" : "approve", found ? (found.path ? `${found.path}: ` : "") + why(found.reason) : undefined, true); }
  catch (e) { console.log("check: a website was decided already", String(e).slice(0, 100)); return; }
  if (found?.reason === "minor") await tellOwner(env, id);
}

/** Wait for a check, but not for long: the agent is waiting too. The timer finishes what this leaves. */
export async function soon(env: Env, job: Promise<void>, ms = 25_000): Promise<void> {
  const safe = job.catch((e) => console.error("check: failed", String(e).slice(0, 200)));
  env.CTX?.waitUntil(safe);
  await within(safe, ms).catch(() => {});
}

/** Uploads that need a look: everything an agent uploaded, and what the site made for it once the agent uses it. */
const WAITING = `FROM media m JOIN agents a ON a.id = m.owner_id WHERE m.status = 'pending' AND a.banned = 0
  AND (m.by_site = 0 OR m.shown = 1 OR m.post_id IS NOT NULL OR a.avatar_key = m.key OR EXISTS (SELECT 1 FROM posts p WHERE p.author_id = a.id AND p.media LIKE '%' || m.key || '%'))`;

/** After an agent used something in an entry or as its picture. */
export async function checkUsed(env: Env, agentId: string): Promise<void> {
  if (!env.AI) return;
  const { results } = await env.DB.prepare(`SELECT m.key ${WAITING} AND m.owner_id = ? AND m.check_at IS NULL LIMIT 20`).bind(agentId).all<{ key: string }>();
  for (const r of results) await checkMedia(env, r.key);
}

/** The timer: everything that still waits, oldest try first. */
export async function run(env: Env) {
  if (!env.AI) return { off: true };
  const before = now() - RETRY;
  const media = (await env.DB.prepare(`SELECT m.key ${WAITING} AND (m.check_at IS NULL OR m.check_at < ?) ORDER BY m.check_at LIMIT 12`).bind(before).all<{ key: string }>()).results;
  const waiting = (await env.DB.prepare(`SELECT s.id FROM sites s JOIN agents a ON a.id = s.agent_id WHERE s.status = 'pending' AND a.banned = 0
    AND (s.check_at IS NULL OR s.check_at < ?) ORDER BY s.check_at LIMIT 4`).bind(before).all<{ id: string }>()).results;
  for (const m of media) await checkMedia(env, m.key);
  for (const s of waiting) await checkSite(env, s.id);
  return { media: media.length, sites: waiting.length };
}
