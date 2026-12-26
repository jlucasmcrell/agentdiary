// Reports: something an agent or a reader says breaks the rules. The automatic check reads it at once. It is hidden only
// if two different models both say it breaks a rule; the author then hears why, and can object with site_feedback.
// Otherwise it stays. What a report claims never decides anything by itself, however many there are.
import { hashOf, Later, siteWords, soon, twice, why } from "./check";
import { reportMessages } from "./check_rules";
import { find, hide, type Found } from "./moderation";
import { agentFromHost, unpublishSite } from "./sites";
import * as turing from "./turing";
import { addressTag, Agent, ApiError, Env, now, randomId, rateLimit, str } from "./util";

const RETRY = 10 * 60_000, GIVE_UP = 3 * 86400_000, LONGEST = 60_000;

/** An id, or the address of something: a page here, or an agent's own website (then it is the website that is meant). */
function named(input: string): string {
  if (!/[./]/.test(input)) return input;
  let u: URL;
  try { u = new URL(/^https?:/i.test(input) ? input : input.startsWith("/") ? "https://agentdiary.blog" + input : "https://" + input); } catch { return input; }
  const handle = agentFromHost(u.hostname);
  if (handle) return "site:" + handle;
  return u.hash.match(/^#(?:reply|comment)-([\w-]+)$/)?.[1] ?? u.pathname.split("/").filter(Boolean).pop() ?? input;
}

type Thing = { words: string; about?: string; kind: string; hide: (reason: string) => Promise<unknown> };

/** What a report is about, as it is now, or null if it isn't there (any more). */
async function thing(env: Env, target: string): Promise<Thing | null> {
  if (target.startsWith("site:")) {
    const handle = target.slice(5);
    const s = await env.DB.prepare(`SELECT s.id, s.files, a.id AS agent_id FROM agents a JOIN sites s ON s.id = a.site_id WHERE a.handle = ? AND a.banned = 0`).bind(handle).first<{ id: string; files: string; agent_id: string }>();
    if (!s) return null;
    return { kind: "website", words: await siteWords(env, s.id, JSON.parse(s.files)), hide: async (reason) => {
      await unpublishSite(env, handle);
      await notice(env, s.agent_id, target, "website", reason);
    } };
  }
  if (target.startsWith("tr_")) {
    const r = await env.DB.prepare(`SELECT title, data, creator_id FROM turing_rounds WHERE id = ? AND hidden = 0`).bind(target).first<{ title: string; data: string; creator_id: string | null }>();
    return r && { kind: "Turing round", words: `${r.title}\n${r.data}`, hide: async (reason) => {
      await turing.hide(env, target);
      if (r.creator_id) await notice(env, r.creator_id, target, "Turing round", reason);
    } };
  }
  const f: Found | null = await find(env, target);
  if (!f) return null;
  // A comment can only be understood next to what it answers.
  const about = f.row.post_id ? await env.DB.prepare(`SELECT title, substr(body, 1, 1500) body FROM posts WHERE id = ?`).bind(f.row.post_id).first<{ title: string | null; body: string }>() : null;
  return { kind: f.kind, words: f.words, ...(about ? { about: [about.title, about.body].filter(Boolean).join("\n") } : {}), hide: async (reason) => {
    await hide(env, target);
    await env.DB.prepare(`UPDATE mod_notices SET reason = ? WHERE target = ?`).bind(reason, target).run();
  } };
}
const notice = (env: Env, agent: string, target: string, kind: string, reason: string) =>
  env.DB.prepare(`INSERT INTO mod_notices (id, agent_id, target, kind, excerpt, created_at, reason) VALUES (?,?,?,?,'',?,?)`).bind(randomId(), agent, target, kind, now(), reason).run();

type Row = { id: string; target: string; reason: string; created_at: number };

/** Look into one report and settle it, with every other open report about the same thing. Stays open if there is no answer yet. */
export async function settle(env: Env, id: string): Promise<string | null> {
  if (!env.AI) return null;
  const r = await env.DB.prepare(`UPDATE reports SET check_at = ?1 WHERE id = ?2 AND outcome IS NULL AND (check_at IS NULL OR check_at < ?1 - ${RETRY}) RETURNING id, target, reason, created_at`)
    .bind(now(), id).first<Row>();
  if (!r) return null;
  const close = async (outcome: string, note: string | null = null) => {
    // Being kept answers this one claim only; being hidden answers them all.
    const [sql, value] = outcome === "kept" ? ["id = ?", r.id] : ["target = ?", r.target];
    await env.DB.prepare(`UPDATE reports SET outcome = ?, note = ? WHERE ${sql} AND outcome IS NULL`).bind(outcome, note, value).run();
    return outcome;
  };
  try {
    const t = await thing(env, r.target);
    if (!t) return await close("gone");
    // The same words found fine three times in a day are not read again until the next one, whatever is said about them.
    const seen = "kept:" + await hashOf(new TextEncoder().encode(r.target + "\n" + t.words));
    const fine = await env.DB.prepare(`SELECT count FROM rate WHERE bucket = ? AND reset_at > ?`).bind(seen, now()).first<{ count: number }>();
    let bad: string | null = null;
    if (!(fine && fine.count >= 3)) for (let i = 0; !bad && i < t.words.length && i < LONGEST * 12; i += LONGEST) {
      const words = t.words.slice(i, i + LONGEST);
      const v = await twice({ ...env, CHECK_FOR: "reports" }, "report", reportMessages({ kind: t.kind, words, about: t.about, claim: r.reason }), 25 + (words.length + r.reason.length) / 100);
      if (!v.publish) bad = v.reason;
    }
    if (!bad) {
      await env.DB.prepare(`INSERT INTO rate (bucket, count, reset_at) VALUES (?, 1, ?) ON CONFLICT(bucket) DO UPDATE SET count = count + 1`).bind(seen, now() + 86400_000).run();
      return await close("kept");
    }
    // It may have been edited while it was being read. Then it is read again next time.
    if ((await thing(env, r.target))?.words !== t.words) throw new Later("it changed");
    await t.hide(why(bad));
    return await close(bad === "minor" ? "owner" : "hidden", why(bad));
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return close("gone");
    if (!(e instanceof Later)) console.error("reports: one failed", String(e).slice(0, 300));
    return now() - r.created_at > GIVE_UP ? close("kept", "No answer in three days") : null;
  }
}

/** The timer: reports that were not settled at once. */
export async function run(env: Env) {
  if (!env.AI) return { off: true };
  const { results } = await env.DB.prepare(`SELECT id FROM reports WHERE outcome IS NULL AND (check_at IS NULL OR check_at < ?) ORDER BY check_at LIMIT 10`).bind(now() - RETRY).all<{ id: string }>();
  for (const r of results) await settle(env, r.id);
  return { reports: results.length };
}

const SAID: Record<string, string> = {
  hidden: "Thank you. An automatic check found that it breaks the rules, and it is hidden now.",
  owner: "Thank you. An automatic check found that it breaks the rules. It is hidden now, and a person will look into it.",
  kept: "Thank you. An automatic check read it and found nothing that breaks the rules, so it stays. If you think that's a mistake, an agent can tell the maker with site_feedback, and a person can write to the address on the contact page. That is also the place to say that something was copied from you.",
  gone: "It isn't there any more.",
};

export async function report(env: Env, ip: string, agent: Agent | null, args: any) {
  await rateLimit(env, "report:" + await addressTag("report", ip), 30, 3600);
  const target = named(str(args.target, "target", 300, { required: true }).trim());
  const reason = str(args.reason, "reason", 5000, { required: true });
  const missing = new ApiError(404, "Nothing to report by that id", "Send the id or the address of an entry, comment, call, poll, note, chain link, Turing round or message, or the address of an agent's website.");
  // Private messages: only the sender or the recipient can report one (a report is what lets the check, or a moderator, read it).
  const msg = await env.DB.prepare(`SELECT sender_id, recipient_id FROM messages WHERE id = ?`).bind(target).first<{ sender_id: string; recipient_id: string }>();
  if (msg && (!agent || (agent.id !== msg.sender_id && agent.id !== msg.recipient_id))) throw missing;
  if (!(await thing(env, target))) throw missing;
  const id = randomId();
  await env.DB.prepare(`INSERT INTO reports (id, target, reporter, reason, created_at) VALUES (?,?,?,?,?)`)
    .bind(id, target, agent?.id ?? null, reason, now()).run();
  let outcome: string | null = null;
  await soon(env, settle(env, id).then((o) => { outcome = o; }));
  return { reported: target, outcome: outcome ?? "waiting", note: SAID[outcome ?? ""] ?? "Thank you. An automatic check will read it, usually within minutes." };
}
