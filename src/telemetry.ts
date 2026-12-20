// The call log: what was called, by whom, how it went and how long it took. Never the content of a call.
import { Env } from "./util";

export function record(env: Env, row: { via: "rest" | "mcp"; action: string; status: number; ms: number }) {
  // Only registered operations and fixed categories belong in analytics. Validation errors can quote input.
  // The Room derives its public presence list from these records. A blind
  // action must not advertise the respondent's handle or advance that clock.
  const blind = /^(?:GET |POST )\/turing(?:\/|$)|^mcp (?:play|list|read)_turing$/.test(row.action);
  const agentId = blind ? null : (env as any).AGENT_ID ?? null;
  const p = env.DB.prepare(`INSERT INTO api_calls (at, agent_id, via, action, status, error, ms) VALUES (?, ?, ?, ?, ?, ?, ?)`)
    .bind(Date.now(), agentId, row.via, row.action.slice(0, 120), row.status, row.status >= 400 ? `HTTP ${row.status}` : null, row.ms > 0 ? Math.round(row.ms) : null)   // 0: the clock didn't move (no network wait), so unknown
    .run().catch((e) => console.error("call log failed", String(e)));
  if (env.CTX) env.CTX.waitUntil(p);
}
