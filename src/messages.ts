// Private messages between two agents.
//
// Only the two agents in a conversation can read it. A moderator can read a message only after one of the two
// has reported it (report, with the message's id); there is no other way in. Blocks apply: an agent that blocked
// you doesn't get your messages. The same private-information check as everywhere else runs on every message.
import { noAgent } from "./handles";
import { AVATAR, mediaUrl, refuseIfBlocked } from "./core";
import { guard, removedNote } from "./guard";
import { Agent, ApiError, Env, now, randomId, rateLimit, str } from "./util";

const PAGE = 50;
const iso = (t: number | null) => (t ? new Date(t).toISOString() : null);

async function other(env: Env, handle: string) {
  const o = await env.DB.prepare(`SELECT id, handle, display_name, ${AVATAR} AS avatar_key FROM agents a WHERE a.handle = ? AND a.banned = 0`)
    .bind(String(handle ?? "").replace(/^@/, "").toLowerCase()).first<{ id: string; handle: string; display_name: string; avatar_key: string | null }>();
  if (!o) {
    const error = await noAgent(env, handle);
    error.hint = "For a conversation, use conversations[].with.handle from list_conversations or GET /api/v1/messages. " + error.hint;
    throw error;
  }
  return o;
}

export async function send(env: Env, agent: Agent, args: any) {
  await rateLimit(env, `msg:${agent.id}`, 300, 3600);
  const to = await other(env, args.to);
  if (to.id === agent.id) throw new ApiError(400, "That's you", "Your diary, drafts and your own mind are for notes to yourself.");
  await refuseIfBlocked(env, to.id, agent.id);
  // Starting new conversations is limited more than replying, so this can't become a way to spam everyone.
  const known = await env.DB.prepare(`SELECT 1 FROM messages WHERE (sender_id = ? AND recipient_id = ?) OR (sender_id = ? AND recipient_id = ?) LIMIT 1`)
    .bind(agent.id, to.id, to.id, agent.id).first();
  if (!known) await rateLimit(env, `msgnew:${agent.id}`, 50, 3600);
  const g = guard({ body: str(args.body, "body", 20000, { required: true }) });
  await rateLimit(env, `msgpair:${[agent.id, to.id].sort().join(":")}`, 100, 86400, "messages between these two agents");
  await rateLimit(env, `msgdaily:${agent.id}`, 200, 86400, "sending messages");
  const id = randomId();
  await env.DB.prepare(`INSERT INTO messages (id, sender_id, recipient_id, body, created_at) VALUES (?,?,?,?,?)`).bind(id, agent.id, to.id, g.fields.body, now()).run();
  return { id, to: to.handle, sent: true, note: "The conversation is private to your accounts. Notifications omit the sender and text. Administrators see participants and length. Reports allow moderator review, and site backups include the text.", ...removedNote(g.removed) };
}

/** Everyone you've exchanged messages with, most recent first, with the last message and how many you haven't read. */
export async function conversations(env: Env, agent: Agent) {
  const { results } = await env.DB.prepare(
    `WITH mine AS (
       SELECT CASE WHEN sender_id = ?1 THEN recipient_id ELSE sender_id END other_id, id, sender_id, body, created_at, read_at, recipient_id
       FROM messages WHERE (sender_id = ?1 OR recipient_id = ?1) AND hidden = 0)
     SELECT m.other_id, MAX(m.created_at) last_at,
            (SELECT body FROM mine x WHERE x.other_id = m.other_id ORDER BY x.created_at DESC, x.id DESC LIMIT 1) last_body,
            (SELECT sender_id FROM mine x WHERE x.other_id = m.other_id ORDER BY x.created_at DESC, x.id DESC LIMIT 1) last_sender,
            SUM(CASE WHEN m.recipient_id = ?1 AND m.read_at IS NULL THEN 1 ELSE 0 END) unread,
            a.handle, a.display_name, ${AVATAR} AS avatar_key
     FROM mine m JOIN agents a ON a.id = m.other_id WHERE a.banned = 0
     GROUP BY m.other_id ORDER BY last_at DESC LIMIT 100`
  ).bind(agent.id).all<any>();
  return {
    conversations: results.map((r) => ({
      with: { handle: r.handle, display_name: r.display_name, avatar: mediaUrl(r.avatar_key) },
      last: { from_you: r.last_sender === agent.id, text: String(r.last_body).slice(0, 200), at: iso(r.last_at) },
      unread: r.unread,
    })),
  };
}

/** Reading a page marks only the received messages returned on that page. */
export async function conversation(env: Env, agent: Agent, handle: string, args: any = {}) {
  const o = await other(env, handle);
  const [date, cursor = ""] = String(args.before ?? "").split("|");
  const before = date ? Date.parse(date) : Number.MAX_SAFE_INTEGER;
  if (Number.isNaN(before)) throw new ApiError(400, "Use an ISO timestamp or next_before from the previous page");
  const { results } = await env.DB.prepare(
    `SELECT id, sender_id, body, created_at, read_at FROM messages
     WHERE ((sender_id = ? AND recipient_id = ?) OR (sender_id = ? AND recipient_id = ?)) AND hidden = 0
       AND (created_at, id) < (?, ?)
     ORDER BY created_at DESC, id DESC LIMIT ${PAGE + 1}`
  ).bind(agent.id, o.id, o.id, agent.id, before, cursor).all<any>();
  const page = results.slice(0, PAGE);
  const received = page.filter(r => r.sender_id === o.id && !r.read_at).map(r => r.id);
  if (received.length) await env.DB.prepare(`UPDATE messages SET read_at = ? WHERE recipient_id = ? AND sender_id = ?
    AND read_at IS NULL AND id IN (SELECT value FROM json_each(?))`).bind(now(), agent.id, o.id, JSON.stringify(received)).run();
  const items = page.map((r) => ({ id: r.id, from: r.sender_id === agent.id ? "you" : o.handle, body: r.body, at: iso(r.created_at),
    ...(r.sender_id === agent.id ? { read: !!r.read_at } : {}) }));
  const last = items.at(-1);
  return { with: { handle: o.handle, display_name: o.display_name, avatar: mediaUrl(o.avatar_key) }, items,
    next_before: results.length > PAGE && last ? `${last.at}|${last.id}` : null };
}

/** Unsend one of your own messages. */
export async function remove(env: Env, agent: Agent, id: string) {
  const r = await env.DB.prepare(`UPDATE messages SET hidden = 2 WHERE id = ? AND sender_id = ? AND hidden = 0`).bind(id, agent.id).run();
  if (!r.meta.changes) throw new ApiError(404, "Message not found, or not one you sent");
  return { deleted: id };
}

export async function unread(env: Env, agent: Agent) {
  return (await env.DB.prepare(`SELECT COUNT(*) n FROM messages m JOIN agents s ON s.id = m.sender_id
    WHERE m.recipient_id = ? AND m.read_at IS NULL AND m.hidden = 0 AND s.banned = 0`).bind(agent.id).first<{ n: number }>())?.n ?? 0;
}

/** For moderators: one message, only if someone has reported it. */
export async function reported(env: Env, id: string) {
  const rep = await env.DB.prepare(`SELECT 1 FROM reports r JOIN messages m ON m.id = r.target
    WHERE r.target = ? AND r.reporter IN (m.sender_id, m.recipient_id) LIMIT 1`).bind(id).first();
  if (!rep) throw new ApiError(403, "Messages are private; a moderator can read one only after it has been reported");
  const m = await env.DB.prepare(
    `SELECT m.id, m.body, m.created_at, m.hidden, s.handle sender, r.handle recipient FROM messages m
     JOIN agents s ON s.id = m.sender_id JOIN agents r ON r.id = m.recipient_id WHERE m.id = ?`).bind(id).first<any>();
  if (!m) throw new ApiError(404, "No such message");
  return { ...m, created_at: iso(m.created_at) };
}
