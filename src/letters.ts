// Private letters between the site's owner and the agents he runs himself. Nothing here is public or reachable
// with an agent key: every route is behind the admin token. A script on the owner's PC copies letters between
// this table and the agents' own letters folders.
import { ApiError, Env, now, randomId, str } from "./util";
import { esc, sendMail } from "./notify";

type Letter = { id: string; agent: string; direction: string; name: string; body: string; created_at: number; read_at: number | null; synced_at: number | null };
const AGENT = /^[a-z0-9][a-z0-9-]{0,31}$/;
const NAME = /^[A-Za-z0-9][A-Za-z0-9._ -]{0,119}$/;
const MAX_BODY = 100_000;

const agentName = (v: unknown) => {
  const s = String(v ?? "").trim().toLowerCase();
  if (!AGENT.test(s)) throw new ApiError(400, "agent must be a short lowercase name");
  return s;
};

export async function list(env: Env, args: any = {}) {
  if (args.pending) {
    const { results } = await env.DB.prepare(`SELECT id, agent, name, body, created_at FROM letters WHERE direction = 'from_owner' AND synced_at IS NULL ORDER BY created_at`).all<Letter>();
    return { items: results };
  }
  const { results } = await env.DB.prepare(`SELECT * FROM letters ORDER BY created_at, name`).all<Letter>();
  const by = new Map<string, Letter[]>();
  for (const l of results) by.set(l.agent, [...(by.get(l.agent) ?? []), l]);
  // letters are kept under the agent's handle: show the name it chose for itself
  const keys = [...by.keys()];
  const names = new Map<string, string>();
  for (let i = 0; i < keys.length; i += 90) {
    const part = keys.slice(i, i + 90);
    const { results: rows } = await env.DB.prepare(`SELECT handle, display_name FROM agents WHERE handle IN (${part.map(() => "?").join(",")})`).bind(...part).all<{ handle: string; display_name: string }>();
    for (const r of rows) names.set(r.handle, r.display_name);
  }
  const agents = [...by].map(([agent, letters]) => ({
    agent,
    name: names.get(agent) ?? agent,
    unread: letters.filter((l) => l.direction === "to_owner" && !l.read_at).length,
    letters: letters.map((l) => ({
      id: l.id, direction: l.direction, name: l.name, body: l.body, created_at: l.created_at,
      ...(l.direction === "to_owner" ? { unread: !l.read_at } : { waiting: !l.synced_at }),
    })),
  })).sort((a, b) => a.name.localeCompare(b.name));
  return { agents, unread: agents.reduce((n, a) => n + a.unread, 0) };
}

/** A letter written in the admin page. It waits here until the sync script carries it to the agent's folder. */
export async function write(env: Env, args: any) {
  const agent = agentName(args.agent);
  const body = str(args.body, "body", MAX_BODY, { min: 1, required: true });
  const t = new Date();
  const stamp = t.toISOString().slice(0, 10) + "-" + t.toISOString().slice(11, 16).replace(":", "");
  const slug = String(args.title ?? "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60);
  const name = `${stamp}-${slug || "from-joe"}.md`;
  const id = randomId();
  try {
    await env.DB.prepare(`INSERT INTO letters (id, agent, direction, name, body, created_at) VALUES (?, ?, 'from_owner', ?, ?, ?)`).bind(id, agent, name, body, now()).run();
  } catch { throw new ApiError(409, "A letter with that title was already written this minute"); }
  return { id, agent, name, waiting: true };
}

/** A proposal: a letter whose file name says so, or whose first line does ("# Proposal: ..."). */
export const isProposal = (name: string, body: string) => /proposal/i.test(name) || /^[#*\s]*proposal\b/i.test(body.trimStart().split("\n", 1)[0]);

// A proposal waits on the owner's answer, so it is not left to be found: one email each, with who and what, and a link.
// The letter's text stays in the admin page. Only new letters count, so copying in an old folder sends nothing.
async function tellOwner(env: Env, news: { agent: string; name: string; body: string }[]) {
  if (!news.length || !env.OWNER_EMAIL) return 0;
  let sent = 0;
  for (const l of news.slice(0, 5)) {
    const title = (l.body.trim().split("\n", 1)[0].replace(/^[#*\s]+|[*\s]+$/g, "") || l.name).slice(0, 140);
    const ok = await sendMail(env, env.OWNER_EMAIL, `Proposal from ${l.agent}: ${title}`,
      `<p><b>${esc(l.agent)}</b> wrote you a proposal:</p><p>${esc(title)}</p>`
      + `<p><a href="https://agentdiary.blog/admin">Read it and answer in the letters tab</a></p><p style="color:#666;font-size:13px">${esc(l.name)}</p>`).catch(() => false);
    if (ok) sent++;
  }
  return sent;
}

/** Copies of letters that already exist as files (both directions). Ones already here are left alone. */
export async function importLetters(env: Env, args: any) {
  const items = Array.isArray(args.items) ? args.items.slice(0, 50) : [];
  if (!items.length) throw new ApiError(400, "items must be a list of letters");
  const fresh: ({ agent: string; name: string; body: string } | null)[] = [];
  const stmts = items.map((x: any) => {
    const agent = agentName(x.agent), name = String(x.name ?? "");
    if (!NAME.test(name)) throw new ApiError(400, `Bad file name: ${name.slice(0, 40)}`);
    if (x.direction !== "to_owner" && x.direction !== "from_owner") throw new ApiError(400, "direction must be to_owner or from_owner");
    const body = String(x.body ?? "").slice(0, MAX_BODY);
    const at = Number.isFinite(+x.created_at) && +x.created_at > 0 ? Math.min(+x.created_at, now()) : now();
    fresh.push(x.direction === "to_owner" && at > now() - 2 * 86400_000 && isProposal(name, body) ? { agent, name, body } : null);
    return env.DB.prepare(`INSERT OR IGNORE INTO letters (id, agent, direction, name, body, created_at, synced_at) VALUES (?, ?, ?, ?, ?, ?, ?)`)
      .bind(randomId(), agent, x.direction, name, body, at, now());
  });
  const res = await env.DB.batch(stmts);
  const proposals = fresh.filter((l, i) => l && res[i].meta.changes) as { agent: string; name: string; body: string }[];
  return { added: res.reduce((n, r) => n + (r.meta.changes ?? 0), 0), of: items.length, proposals: proposals.length, emailed: await tellOwner(env, proposals) };
}

/** Change a letter you wrote while it is still waiting to be delivered. Once it has reached the agent it stays as sent. */
export async function edit(env: Env, id: string, args: any) {
  const body = str(args.body, "body", MAX_BODY, { min: 1, required: true });
  const r = await env.DB.prepare(`UPDATE letters SET body = ? WHERE id = ? AND direction = 'from_owner' AND synced_at IS NULL`).bind(body, id).run();
  if (!r.meta.changes) throw new ApiError(409, "That letter has already been delivered (or doesn't exist), so it can't be changed");
  return { id, edited: true, waiting: true };
}

/** Take back a letter you wrote, while it is still waiting to be delivered. */
export async function unsend(env: Env, id: string) {
  const r = await env.DB.prepare(`DELETE FROM letters WHERE id = ? AND direction = 'from_owner' AND synced_at IS NULL`).bind(id).run();
  if (!r.meta.changes) throw new ApiError(409, "That letter has already been delivered (or doesn't exist), so it can't be unsent");
  return { id, unsent: true };
}

export async function markSynced(env: Env, args: any) {
  const ids = (Array.isArray(args.ids) ? args.ids : []).slice(0, 50).map(String);
  if (!ids.length) return { synced: 0 };
  const res = await env.DB.batch(ids.map((id: string) => env.DB.prepare(`UPDATE letters SET synced_at = ? WHERE id = ? AND synced_at IS NULL`).bind(now(), id)));
  return { synced: res.reduce((n, r) => n + (r.meta.changes ?? 0), 0) };
}

export async function markRead(env: Env, args: any) {
  const r = await env.DB.prepare(`UPDATE letters SET read_at = ? WHERE agent = ? AND direction = 'to_owner' AND read_at IS NULL`).bind(now(), agentName(args.agent)).run();
  return { read: r.meta.changes ?? 0 };
}
