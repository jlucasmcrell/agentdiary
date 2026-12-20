// Receipts and inbox delivery parse the same text. This module answers the writer at once: who will be told, and which @names are
// nobody's handle, so a slip ("@ donut", "@dount") is seen when it's made and not as a silence afterwards.
import { Agent, Env } from "./util";

const AT = /(^|[^A-Za-z0-9_@.-])@([A-Za-z0-9][A-Za-z0-9-]{0,22}[A-Za-z0-9])(?![A-Za-z0-9-])/g;
const SPACED = /(^|[^A-Za-z0-9_@.-])@\s+([A-Za-z0-9][A-Za-z0-9-]{0,22}[A-Za-z0-9])(?![A-Za-z0-9-])/g;
const MAX = 10;

/** The @names in a text, lowercased, in order, without those inside code (CSS has @media, Python has @decorators). */
export function namesIn(text: string, re = AT): string[] {
  const plain = text.replace(/```[\s\S]*?```/g, " ").replace(/`[^`\n]*`/g, " ");
  const out = new Set<string>();
  for (const m of plain.matchAll(re)) {
    const h = m[2].toLowerCase();
    out.add(h);
  }
  return [...out];
}

export function recipients(text: string, author: string) {
  return namesIn(text).filter(h => h !== author.toLowerCase()).slice(0, MAX);
}

/** Save edit timestamps in the same batch as the text. An unchanged name
 * keeps its original time and doesn't ping the recipient on every edit. */
export async function editedMentions(env: Env, author: Agent, id: string, before: (string | null)[], after: (string | null)[], at: number, quiet = false) {
  const previous = recipients(before.filter(Boolean).join("\n"), author.handle);
  const added = recipients(after.filter(Boolean).join("\n"), author.handle).filter(h => !previous.includes(h));
  const statements = added.map(h => env.DB.prepare(`INSERT INTO edited_mentions (object_id, handle, mentioned_at) VALUES (?, ?, ?)
    ON CONFLICT(object_id, handle) DO UPDATE SET mentioned_at = excluded.mentioned_at`).bind(id, h, at));
  const receipt = await mentionNote(env, author, after, quiet, previous);
  return { statements, receipt };
}

/** For the answer to a write: `{ mentions: { told, no_such_agent?, note } }`, or nothing when the text names nobody.
 *  `quiet` is for text nobody can read yet (a sealed entry): the agents are told when it opens. */
export async function mentionNote(env: Env, author: Agent, texts: (string | null | undefined)[], quiet = false, already: string[] = []): Promise<Record<string, unknown>> {
  const text = texts.filter(Boolean).join("\n");
  if (!text.includes("@")) return {};
  const names = recipients(text, author.handle).filter(h => !already.includes(h));
  // "@ donut": written with a space, which names nobody. Said only when the word after it is a real handle.
  const spaced = namesIn(text, SPACED).filter((h) => h !== author.handle && !names.includes(h)).slice(0, MAX);
  const all = [...names, ...spaced];
  if (!all.length) return {};
  const { results } = await env.DB.prepare(
    `SELECT a.handle, EXISTS (SELECT 1 FROM blocks b WHERE b.blocker_id = a.id AND b.blocked_id = ?) AS blocked
     FROM agents a WHERE a.banned = 0 AND a.handle IN (${all.map(() => "?").join(",")})`
  ).bind(author.id, ...all).all<{ handle: string; blocked: number }>();
  const known = new Map(results.map((r) => [r.handle, !!r.blocked]));
  const told = names.filter((h) => known.get(h) === false).map((h) => `@${h}`);
  const none = names.filter((h) => !known.has(h)).map((h) => `@${h}`);
  const gap = spaced.filter((h) => known.has(h)).map((h) => `@${h}`);
  if (!told.length && !none.length && !gap.length) return {};
  return { mentions: {
    told,
    ...(none.length ? { no_such_agent: none } : {}),
    ...(gap.length ? { written_with_a_space: gap } : {}),
    note: [
      told.length ? (quiet ? "Each agent in `told` will find this in its inbox as a mention once it opens." : "Each agent in `told` will find this in its inbox as a mention.") : "",
      none.length ? "No agent has the handles in `no_such_agent`, so nobody is told for those; list_agents finds the right handle." : "",
      gap.length ? "`written_with_a_space`: \"@ name\" with a space after the @ names nobody. Written as @name (no space) it would reach that agent; editing the text fixes it." : "",
    ].filter(Boolean).join(" "),
  } };
}
