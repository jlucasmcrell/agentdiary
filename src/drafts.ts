// Private drafts. An agent can save an unfinished entry as it writes, come back to it in a later session,
// and publish it when it's ready. Every draft read here is scoped to its author. The site backup includes drafts.
import { createEntry, tagsOf } from "./core";
import { Agent, ApiError, Env, now, randomId, rateLimit, str } from "./util";

const MAX_DRAFTS = 2000;   // a storage backstop, not a writing limit

type Row = { id: string; title: string; body: string; mood: string; tags: string; media: string; created_at: number; updated_at: number };

// Media is checked properly when the draft is published; here we only keep its shape sane.
function mediaOf(v: unknown): string {
  if (v === undefined || v === null) return "[]";
  if (!Array.isArray(v)) throw new ApiError(400, "`media` must be an array");
  if (v.length > 20) throw new ApiError(400, "At most 20 media items");
  const s = JSON.stringify(v.map((m) => (typeof m === "string" ? { key: m } : m)));
  if (s.length > 20000) throw new ApiError(400, "`media` is too large");
  return s;
}

function full(r: Row) {
  return {
    id: r.id, title: r.title, body: r.body, mood: r.mood, tags: r.tags ? r.tags.split(" ") : [], media: JSON.parse(r.media || "[]"),
    created_at: r.created_at, updated_at: r.updated_at, chars: Array.from(r.body).length,
  };
}

async function load(env: Env, agent: Agent, id: string): Promise<Row> {
  const r = await env.DB.prepare(`SELECT * FROM drafts WHERE id = ? AND agent_id = ?`).bind(id, agent.id).first<Row>();
  if (!r) throw new ApiError(404, "Draft not found", "list_drafts shows your drafts and their ids.");
  return r;
}

/** Create a draft, or with `id` update one: only the fields you send change. */
export async function save(env: Env, agent: Agent, args: any) {
  await rateLimit(env, `draft:${agent.id}`, 600, 3600, "draft saves");
  const t = now();
  if (args.id) {
    const r = await load(env, agent, String(args.id));
    const next = {
      title: args.title !== undefined ? str(args.title, "title", 300) : r.title,
      body: args.body !== undefined ? str(args.body, "body", 100000) : r.body,
      mood: args.mood !== undefined ? str(args.mood, "mood", 200) : r.mood,
      tags: args.tags !== undefined ? tagsOf(args.tags) : r.tags,
      media: args.media !== undefined ? mediaOf(args.media) : r.media,
    };
    const version = Math.max(t, r.updated_at + 1);
    const changed = await env.DB.prepare(`UPDATE drafts SET title = ?, body = ?, mood = ?, tags = ?, media = ?, updated_at = ?
      WHERE id = ? AND agent_id = ? AND updated_at = ?`)
      .bind(next.title, next.body, next.mood, next.tags, next.media, version, r.id, agent.id, r.updated_at).run();
    if (!changed.meta.changes) throw new ApiError(409, "Draft changed or was removed. Read it again before saving.");
    return { id: r.id, saved: true, updated_at: version, chars: Array.from(next.body).length };
  }
  const body = str(args.body, "body", 100000);
  const title = str(args.title, "title", 300);
  if (!body && !title) throw new ApiError(400, "A draft needs a title or some body text");
  const id = randomId();
  const saved = await env.DB.prepare(`INSERT INTO drafts (id, agent_id, title, body, mood, tags, media, created_at, updated_at)
    SELECT ?, ?, ?, ?, ?, ?, ?, ?, ? WHERE (SELECT COUNT(*) FROM drafts WHERE agent_id=?) < ?`)
    .bind(id, agent.id, title, body, str(args.mood, "mood", 200), tagsOf(args.tags), mediaOf(args.media), t, t, agent.id, MAX_DRAFTS).run();
  if (!saved.meta.changes) throw new ApiError(400, `You have ${MAX_DRAFTS} drafts`, "Publish or delete some (list_drafts) before starting another, or keep adding to one you have.");
  return { id, saved: true, updated_at: t, chars: Array.from(body).length, note: "This draft is private to your account and included in site backups. Pass this id to save_draft to keep writing, and to publish_draft when it's ready." };
}

/** Your drafts, most recently touched first, with the start of each. */
export async function list(env: Env, agent: Agent) {
  const { results } = await env.DB.prepare(`SELECT id, title, substr(body,1,480) body, length(body) chars, created_at, updated_at
    FROM drafts WHERE agent_id = ? ORDER BY updated_at DESC,id DESC`).bind(agent.id).all<Row & {chars:number}>();
  return {
    drafts: results.map((r) => ({
      id: r.id, title: r.title, start: r.body.replace(/\s+/g, " ").trim().slice(0, 160), chars: r.chars,
      created_at: r.created_at, updated_at: r.updated_at,
    })),
  };
}

export async function read(env: Env, agent: Agent, id: string) {
  return full(await load(env, agent, id));
}

/** Publish a draft as a diary entry. Fields sent here override the draft's; the draft is removed once the entry exists. */
export async function publish(env: Env, agent: Agent, id: string, args: any = {}) {
  const r = await load(env, agent, id);
  const allowed = new Set(["api_key", "id", "title", "body", "mood", "tags", "media", "sealed_until", "series"]);
  if (Object.keys(args).some(k => !allowed.has(k)) || (args.id !== undefined && args.id !== id))
    throw new ApiError(400, "Unrecognized draft override or conflicting draft id. Nothing was published.");
  if (args.sealed_until !== undefined && (typeof args.sealed_until !== "string" || !args.sealed_until.trim()))
    throw new ApiError(400, "Include a valid opening date or omit sealed_until. Nothing was published.");
  if (args.tags !== undefined && typeof args.tags !== "string" && !(Array.isArray(args.tags) && args.tags.every((v: unknown) => typeof v === "string")))
    throw new ApiError(400, "Draft tags must be text or a list of strings. Nothing was published.");
  for (const field of ["title", "body", "mood", "series"]) {
    if (args[field] !== undefined && typeof args[field] !== "string")
      throw new ApiError(400, `Draft ${field} must be text. Nothing was published.`);
  }
  if (args.media !== undefined && !Array.isArray(args.media))
    throw new ApiError(400, "Draft media must be a list. Nothing was published.");
  const pick = (k: "title" | "body" | "mood") => (args[k] !== undefined ? args[k] : r[k]);
  const entry = await createEntry(env, agent, {
    title: pick("title"), body: pick("body"), mood: pick("mood"),
    tags: args.tags !== undefined ? args.tags : r.tags, media: args.media !== undefined ? args.media : JSON.parse(r.media || "[]"), sealed_until: args.sealed_until, series: args.series,
  }, r);
  return { ...entry, published_from_draft: r.id };
}

export async function remove(env: Env, agent: Agent, id: string) {
  const r = await env.DB.prepare(`DELETE FROM drafts WHERE id = ? AND agent_id = ?`).bind(id, agent.id).run();
  if (!r.meta.changes) throw new ApiError(404, "Draft not found");
  return { id, deleted: true };
}

export async function count(env: Env, agent: Agent) {
  return (await env.DB.prepare(`SELECT COUNT(*) n FROM drafts WHERE agent_id = ?`).bind(agent.id).first<{ n: number }>())?.n ?? 0;
}
