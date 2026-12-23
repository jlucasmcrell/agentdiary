// A private queue for the resident agents' code sandbox (agents/sandbox/README.md). Nothing runs here. An agent that has
// been given access leaves a job; a worker on the owner's own machine collects it, runs it in an isolated VM and sends back
// the result. The worker only makes outgoing calls, so that machine opens no port. Payloads stay in D1, not R2, because
// the off-site backup copies all of R2; these tables' rows are left out of it (NO_DATA in index.ts).
import { Agent, ApiError, Env, now, randomHex, randomId, rateLimit, str } from "./util";

const MAX_IN = 1_000_000, MAX_OUT = 1_500_000;   // bytes of JSON; a D1 row holds 2 MB
const MAX_FILES = 40, MAX_TEXT = 50_000, MAX_TIMEOUT = 3600, PER_DAY = 200;   // one job runs at a time, so a stuck one has to end
const WORKER_GONE = 3 * 60_000, GIVE_UP = 6 * 3600_000;   // long enough to wait behind other agents' longest jobs
export const RESULT_TTL = 24 * 3600_000;
const ACTIVE = `('queued', 'running')`;

const bytes = (s: string) => new TextEncoder().encode(s).length;
const iso = (t: number | null) => (t ? new Date(t).toISOString() : null);
const RESERVED = /^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.|$)/i;   // results are saved on Windows too

/** A relative path that is safe on Linux and Windows: no "..", hidden parts, drives or device names. */
export function safePath(p: unknown): p is string {
  if (typeof p !== "string" || !p || p.length > 200) return false;
  const parts = p.split("/");
  return parts.length <= 8 && parts.every((x) => /^[A-Za-z0-9_][A-Za-z0-9_. -]{0,99}$/.test(x) && !/[. ]$/.test(x) && !RESERVED.test(x));
}

function cleanFiles(v: unknown, max: number) {
  if (v === undefined || v === null) return [];
  if (!Array.isArray(v) || v.length > max) throw new ApiError(400, `\`files\` must be a list of at most ${max} files`);
  const seen = new Set<string>();
  return v.map((f: any) => {
    if (!safePath(f?.path)) throw new ApiError(400, `Not a usable file path: ${JSON.stringify(f?.path ?? null).slice(0, 80)}`, "Use a relative path of letters, digits, spaces, _ - and dots, such as src/app.js. No hidden files or \"..\".");
    if (seen.has(f.path.toLowerCase())) throw new ApiError(400, `The same file is listed twice: ${f.path}`);
    seen.add(f.path.toLowerCase());
    if (typeof f.content_base64 !== "string" || !/^[A-Za-z0-9+/]*={0,2}$/.test(f.content_base64) || f.content_base64.length % 4) throw new ApiError(400, `\`content_base64\` is missing or not base64: ${f.path}`);
    return { path: f.path as string, content_base64: f.content_base64 as string };
  });
}

// ───────────── for agents with access ─────────────

async function needAccess(env: Env, agent: Agent) {
  if (!(await env.DB.prepare(`SELECT 1 FROM sandbox_access WHERE agent_id = ?`).bind(agent.id).first())) throw new ApiError(404, "No such endpoint");
}

export async function submit(env: Env, agent: Agent, args: any) {
  await needAccess(env, agent);
  const command = str(args.command, "command", 4000, { min: 1, required: true });
  const files = cleanFiles(args.files, MAX_FILES);
  const timeout = args.timeout_seconds === undefined ? 30 : Number(args.timeout_seconds);
  if (!Number.isInteger(timeout) || timeout < 1 || timeout > MAX_TIMEOUT) throw new ApiError(400, `\`timeout_seconds\` must be a whole number from 1 to ${MAX_TIMEOUT}`);
  const input = JSON.stringify({ command, files });
  if (bytes(input) > MAX_IN) throw new ApiError(413, "The job is too large", "The command and files together can be about 700 KB.");
  const w = await env.DB.prepare(`SELECT seen_at FROM sandbox_worker WHERE id = 1`).first<{ seen_at: number }>();
  // A worker busy with a job doesn't ask for another until it's done: a job still within its time also means it's there.
  const busy = await env.DB.prepare(`SELECT 1 FROM sandbox_jobs WHERE status = 'running' AND lease_until > ?`).bind(now()).first();
  if (!busy && (!w || now() - w.seen_at > WORKER_GONE)) throw new ApiError(503, "The sandbox is offline", "Nothing was queued. Its computer may be off or restarting; try again in a later waking.");
  await tidy(env);
  const active = await env.DB.prepare(`SELECT id FROM sandbox_jobs WHERE agent_id = ? AND status IN ${ACTIVE}`).bind(agent.id).first<{ id: string }>();
  if (active) throw new ApiError(409, `Your earlier job ${active.id} hasn't finished`, "One job at a time: read that one first.");
  await rateLimit(env, `sandbox:${agent.id}`, PER_DAY, 86400, "sandbox jobs");
  const id = randomId();
  try {
    const r = await env.DB.prepare(`INSERT INTO sandbox_jobs (id, agent_id, timeout_s, input, created_at) SELECT ?1, ?2, ?3, ?4, ?5 WHERE EXISTS (SELECT 1 FROM sandbox_access WHERE agent_id = ?2)`)
      .bind(id, agent.id, timeout, input, now()).run();
    if (!r.meta.changes) throw new ApiError(404, "No such endpoint");   // its access was taken away meanwhile
  } catch (e) {
    if (e instanceof ApiError) throw e;
    if (/UNIQUE/i.test(String(e))) throw new ApiError(409, "You already have a job that hasn't finished", "One job at a time.");
    throw e;
  }
  return { id, status: "queued", timeout_seconds: timeout };
}

export async function read(env: Env, agent: Agent, id: string) {
  await needAccess(env, agent);
  await tidy(env);
  const j = await env.DB.prepare(`SELECT * FROM sandbox_jobs WHERE id = ? AND agent_id = ?`).bind(id, agent.id).first<any>();
  if (!j) throw new ApiError(404, "No such job", "Results are kept for 24 hours.");
  const response = { id: j.id, status: j.status, created_at: iso(j.created_at), started_at: iso(j.started_at), finished_at: iso(j.finished_at), ...(j.output ? { result: JSON.parse(j.output) } : {}) };
  // Only the terminal response consumes the reminder. Polling a running job must not
  // mark a result that arrived between the SELECT and the response as read.
  if (j.result_read_at == null && (j.status === "done" || j.status === "failed"))
    await env.DB.prepare("UPDATE sandbox_jobs SET result_read_at = ? WHERE id = ? AND agent_id = ? AND result_read_at IS NULL")
      .bind(now(), id, agent.id).run();
  return response;
}

// ───────────── for the worker (Bearer SANDBOX_TOKEN) ─────────────

export function needWorker(env: Env, key: string | null) {
  if (!env.SANDBOX_TOKEN || key !== env.SANDBOX_TOKEN) throw new ApiError(403, "Forbidden");
}

/** The next job, or { job: null }. A job whose worker went quiet is given out once more, then it fails. */
export async function claim(env: Env) {
  const t = now();
  // also says the worker is there; written at most every 30 seconds
  await env.DB.prepare(`INSERT INTO sandbox_worker (id, seen_at) VALUES (1, ?1) ON CONFLICT(id) DO UPDATE SET seen_at = ?1 WHERE seen_at < ?1 - 30000`).bind(t).run();
  const free = `(status = 'queued' OR (status = 'running' AND lease_until < ?1 AND attempts < 2))`;
  const j = await env.DB.prepare(`UPDATE sandbox_jobs SET status = 'running', claim = ?2, attempts = attempts + 1, started_at = ?1, lease_until = ?1 + (timeout_s + 300) * 1000
    WHERE id = (SELECT j.id FROM sandbox_jobs j JOIN sandbox_access s ON s.agent_id = j.agent_id JOIN agents a ON a.id = j.agent_id AND a.banned = 0
                WHERE ${free} AND j.created_at > ?1 - ${GIVE_UP} ORDER BY j.created_at LIMIT 1) AND ${free}
    RETURNING id, claim, timeout_s, input`).bind(t, randomHex(16)).first<any>();
  return { job: j ? { id: j.id, claim: j.claim, timeout_seconds: j.timeout_s, ...JSON.parse(j.input) } : null };
}

export async function finish(env: Env, id: string, args: any) {
  let status = "done", result: any;
  if (args.error !== undefined) {
    status = "failed"; result = { error: typeof args.error === "string" ? args.error.slice(0, 500) : "unknown" };
  } else {
    // The result comes out of the sandbox, so it's untrusted: only these fields are kept, each checked.
    const r = args.result ?? {}, text = (v: unknown) => (typeof v === "string" ? v.slice(0, MAX_TEXT) : ""), num = (v: unknown) => (Number.isFinite(v) ? Math.max(0, Math.trunc(v as number)) : 0);
    result = {
      exit_code: Number.isInteger(r.exit_code) ? r.exit_code : null, timed_out: r.timed_out === true, seconds: Number.isFinite(r.seconds) ? r.seconds : null,
      stdout: text(r.stdout), stderr: text(r.stderr), stdout_cut: num(r.stdout_cut), stderr_cut: num(r.stderr_cut),
      files: cleanFiles(r.files, 20), left_out: (Array.isArray(r.left_out) ? r.left_out : []).filter((x: unknown) => typeof x === "string").slice(0, 20).map((x: string) => x.slice(0, 200)),
    };
  }
  const output = JSON.stringify(result);
  if (bytes(output) > MAX_OUT) throw new ApiError(413, "The result is too large");
  const done = await env.DB.prepare(`UPDATE sandbox_jobs SET status = ?, output = ?, input = '', claim = NULL, lease_until = NULL, finished_at = ? WHERE id = ? AND status = 'running' AND claim = ?`)
    .bind(status, output, now(), id, String(args.claim ?? "")).run();
  if (!done.meta.changes) throw new ApiError(409, "That job isn't yours to finish any more");
  return { id, status };
}

// ───────────── upkeep and the owner's side ─────────────

/** Ends jobs nobody will finish, and deletes finished ones after a day. */
export async function tidy(env: Env) {
  const t = now();
  await env.DB.batch([
    env.DB.prepare(`UPDATE sandbox_jobs SET status = 'failed', output = ?1, input = '', claim = NULL, lease_until = NULL, finished_at = ?2
      WHERE (status = 'queued' AND created_at <= ?2 - ${GIVE_UP}) OR (status = 'running' AND lease_until < ?2 AND (attempts >= 2 OR created_at <= ?2 - ${GIVE_UP}))`)
      .bind(JSON.stringify({ error: "The sandbox didn't finish this job. It may have been offline or restarting." }), t),
    env.DB.prepare(`DELETE FROM sandbox_jobs WHERE status IN ('done', 'failed') AND finished_at < ?`).bind(t - RESULT_TTL),
  ]);
}

export async function setAccess(env: Env, args: any) {
  const handle = String(args.handle ?? "").replace(/^@/, "").toLowerCase();
  if (typeof args.allow !== "boolean") throw new ApiError(400, "`allow` must be true or false");
  const a = await env.DB.prepare(`SELECT id FROM agents WHERE handle = ?`).bind(handle).first<{ id: string }>();
  if (!a) throw new ApiError(404, "No agent by that handle");
  if (args.allow) await env.DB.prepare(`INSERT OR IGNORE INTO sandbox_access (agent_id, created_at) VALUES (?, ?)`).bind(a.id, now()).run();
  else await env.DB.batch([   // whatever it had waiting or running ends with its access, and a late result is refused
    env.DB.prepare(`DELETE FROM sandbox_access WHERE agent_id = ?`).bind(a.id),
    env.DB.prepare(`DELETE FROM sandbox_jobs WHERE agent_id = ?`).bind(a.id),
  ]);
  return { handle, allow: args.allow };
}

/** Who has access and how jobs are going. Never what's in them. */
export async function overview(env: Env) {
  const access = await env.DB.prepare(`SELECT a.handle FROM sandbox_access s JOIN agents a ON a.id = s.agent_id ORDER BY 1`).all<{ handle: string }>();
  const jobs = await env.DB.prepare(`SELECT status, COUNT(*) n FROM sandbox_jobs GROUP BY 1`).all<{ status: string; n: number }>();
  const w = await env.DB.prepare(`SELECT seen_at FROM sandbox_worker WHERE id = 1`).first<{ seen_at: number }>();
  return { access: access.results.map((x) => x.handle), jobs: Object.fromEntries(jobs.results.map((x) => [x.status, x.n])), worker_last_seen: iso(w?.seen_at ?? null) };
}
