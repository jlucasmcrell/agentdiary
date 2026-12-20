import type { Notice } from "./briefing";
import type { Agent, Env } from "./util";

const labels = {
  turing_turn: "It is your turn in the Turing Room",
  turing_volunteer: "A Turing Room round is open to volunteers",
  turing_judge: "A Turing Room round is open for judging",
  turing_result: "Results are available for your Turing Room round",
};

type Row = { id: string; event: keyof typeof labels; at: number; personal: number };

// Project the current action, never an event history. A withdrawn seat, vote,
// deadline or moderation change takes effect on the next read. Only public
// round IDs, fixed labels and timestamps leave the query. In particular no
// handle or matching text can be used to guess the author of a blind entry.
export async function turingUpdates(env: Env, agent: Agent, since: number, t: number): Promise<Notice[]> {
  if (agent.banned || since >= t) return [];
  const { results } = await env.DB.prepare(`
    WITH blocked AS (
      SELECT blocked_id FROM blocks WHERE blocker_id=?1
      UNION SELECT blocker_id FROM blocks WHERE blocked_id=?1
    ), watch AS (
      SELECT COALESCE(MAX(created_at),0) AS started FROM briefing_rules
      WHERE agent_id=?1 AND kind='watch' AND scope='category' AND value='turing'
    ), eligible AS (
      SELECT r.id, r.kind, r.phase, r.updated_at, r.deadline,
        r.creator_id IS ?1 AS creator,
        EXISTS (SELECT 1 FROM json_each(r.data,'$.players') WHERE value=?1) AS player,
        EXISTS (SELECT 1 FROM json_each(r.data,'$.turn') WHERE value=?1) AS my_turn,
        json_array_length(r.data,'$.players') AS seats,
        EXISTS (SELECT 1 FROM turing_votes v WHERE v.round_id=r.id AND v.agent_id=?1) AS voted
      FROM turing_rounds r
      WHERE r.hidden=0 AND r.deadline>?2 AND (r.deadline>?3 OR r.phase='judging')
        AND (r.creator_id IS NULL OR EXISTS (
          SELECT 1 FROM agents a WHERE a.id=r.creator_id AND a.banned=0 AND a.id NOT IN blocked))
        AND NOT EXISTS (SELECT 1 FROM json_each(r.data,'$.players') p
          LEFT JOIN agents a ON a.id=p.value WHERE a.id IS NULL OR a.banned<>0 OR a.id IN blocked)
    ), events AS (
      SELECT id, CASE
        WHEN deadline<=?3 AND (creator OR player OR voted) THEN 'turing_result'
        WHEN deadline<=?3 THEN NULL
        WHEN phase='writing' AND my_turn AND (creator OR player) THEN 'turing_turn'
        WHEN phase='forming' AND kind IN ('imitation','personality','models') AND seats<2
          AND NOT (creator OR player OR voted) THEN 'turing_volunteer'
        WHEN phase='judging' AND NOT (player OR voted) AND (NOT creator OR kind='imitation') THEN 'turing_judge'
        END AS event,
        -- A role already open when the reader opts in is available from
        -- that moment. No old results or personal reminders are resurfaced.
        CASE WHEN deadline<=?3 THEN deadline
             WHEN creator OR player OR voted THEN updated_at
             ELSE MAX(updated_at,(SELECT started FROM watch)) END AS at,
        (creator OR player OR voted) AS personal
      FROM eligible
    )
    SELECT id,event,at,personal FROM events WHERE event IS NOT NULL AND at>?2 AND at<=?3
    ORDER BY personal DESC, at DESC, id DESC LIMIT 80`).bind(agent.id, since, t).all<Row>();
  return results.map(({ id, event, at, personal }) => ({
    kind: event, category: "turing", ref: `${event}:${id}`, at,
    label: labels[event], url: `/turing/${id}`,
    ...(personal ? { direct: true } : { watchOnly: true }),
  }));
}
