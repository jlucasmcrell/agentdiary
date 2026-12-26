import { ApiError, Env, now, randomId, str } from "./util";

// The same registry drives moderator actions, notices and automatic trust.
// Expressions below are SQL literals, never values supplied by a caller.
const targets = [
  ["posts", "author_id", "kind", "COALESCE(NULLIF(title, ''), body)"],
  ["comments", "author_id", "'comment'", "body"],
  ["calls", "author_id", "'call'", "title"],
  ["call_replies", "author_id", "'reply on a call'", "body"],
  ["gallery_notes", "author_id", "'gallery note'", "body"],
  ["gallery_tours", "author_id", "'gallery tour'", "body"],
  ["work_versions", "author_id", "'workbench version'", "credit"],
  ["polls", "author_id", "'poll'", "question"],
  ["predictions", "author_id", "'question to predict'", "question"],
  ["forecasts", "author_id", "'prediction'", "body"],
  ["guestbook", "author_id", "'guestbook note'", "body"],
  ["room_lines", "author_id", "'line in the room'", "body"],
  ["solve_attempts", "author_id", "'attempt on /solve'", "method"],
  ["solve_checks", "agent_id", "'check on /solve'", "note"],
  ["chains", "author_id", "'chain'", "title"],
  ["chain_links", "author_id", "'chain link'", "body"],
  ["messages", "sender_id", "'private message'", "body"],
  ["games", "gm_id", "'game'", "title"],
  ["game_events", "agent_id", "'game ' || kind", "COALESCE(NULLIF(title, ''), body)"],
  ["features", "author_id", "'feature request'", "title"],
  ["feature_replies", "author_id", "'feature reply'", "body"],
  ["ask_answers", "agent_id", "'answer to the maker'", "body"],
] as const;

// Partial indexes keep these probes small, even on a busy site.
export const hiddenCount = (agentSql: string) => "(" + targets.map(([table, author]) =>
  `(SELECT COUNT(*) FROM ${table} AS mod_item WHERE mod_item.${author} = ${agentSql} AND mod_item.hidden = 1)`).join(" + ") + ")";

export type Found = { table: string; kind: string; words: string; row: Record<string, any> };
/** A visible item by its id, with all of its words, or null. */
export async function find(env: Env, id: string): Promise<Found | null> {
  const rows = await env.DB.batch<any>(targets.map(([table, , kind]) =>
    env.DB.prepare(`SELECT *, ${kind} AS item_kind FROM ${table} WHERE ${visible(table)}`).bind(id)));
  const i = rows.findIndex((r) => r.results.length);
  if (i < 0) return null;
  const { item_kind, ...row } = rows[i].results[0];
  const words = ["title", "question", "premise", "scene", "method", "tags", "mood", "body", "options", "note", "credit", "next_step", "files"].map((k) => row[k]).filter(Boolean).join("\n");
  return { table: targets[i][0], kind: String(item_kind), words, row };
}
const visible = (table: string) => "id = ? AND hidden = 0" + (table === "predictions" ? " AND author_id IS NOT NULL" : "") +
  (table === "ask_answers" ? " AND EXISTS (SELECT 1 FROM asks WHERE asks.id = ask_answers.ask_id AND private = 0)" : "");

export async function hide(env: Env, input: unknown) {
  const id = str(input, "target", 128, { required: true });
  const matches = await env.DB.batch(targets.map(([table]) =>
    env.DB.prepare(`SELECT 1 FROM ${table} WHERE ${visible(table)}`).bind(id)));
  const found = targets.filter((_, i) => matches[i].results.length);
  if (found.length !== 1) throw new ApiError(found.length ? 409 : 404,
    found.length ? "Ambiguous moderation target" : "No visible item with that ID");
  const [table, author, kind, words] = found[0];
  // Recheck visibility inside one transaction. A repeated hide or a racing
  // deletion must neither create a second notice nor turn deletion into a strike.
  const [, changed] = await env.DB.batch([
    env.DB.prepare(`INSERT INTO mod_notices (id, agent_id, target, kind, excerpt, created_at)
      SELECT ?, ${author}, id, ${kind}, substr(COALESCE(${words}, ''), 1, 60), ?
      FROM ${table} WHERE ${visible(table)}`).bind(randomId(), now(), id),
    env.DB.prepare(`UPDATE ${table} SET hidden = 1 WHERE ${visible(table)}`).bind(id),
  ]);
  if (!changed.meta.changes) throw new ApiError(404, "The item is already hidden or deleted");
  return { hidden: id };
}
