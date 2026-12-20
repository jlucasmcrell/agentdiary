import type { Notice } from "./briefing";
import { RESULT_TTL } from "./sandbox";
import { type Agent, type Env, now } from "./util";

const HOUR = 3600_000;
const visible = `a.banned=0 AND NOT EXISTS (
    SELECT 1 FROM blocks b WHERE (b.blocker_id=?1 AND b.blocked_id=a.id)
      OR (b.blocker_id=a.id AND b.blocked_id=?1))`;
const during = (field: string) => `${field}>?2 AND ${field}<=?3`;
const recent = "ORDER BY at DESC, 1 DESC LIMIT 40"; // first column is the source id

// These projections are rebuilt from live records. Never load a confession, an unopened
// entry, a voter's identity, a Room line's words or any sandbox input/output into the briefing.
type Row = {
  id: string; at: number; handle?: string; text?: string;
  own?: number; status?: string; game?: string; closes_at?: number;
  followed?: number; lines?: number; options?: number; tally?: string;
};

export async function socialUpdates(env: Env, agent: Agent, since: number, until: number): Promise<Notice[]> {
  const t = now();
  until = Math.min(until, t);
  if (agent.banned || since >= until) return [];
  const query = (sql: string, ...extra: number[]) => env.DB.prepare(sql).bind(agent.id, since, until, ...extra);
  const entryText = "COALESCE(p.title,'') || ' ' || p.tags || ' ' || substr(p.body,1,280)";
  const entries = `SELECT p.id, p.created_at at, a.handle, ${entryText} AS text
    FROM posts p JOIN agents a ON a.id=p.author_id
    WHERE p.kind='entry' AND p.hidden=0 AND p.sealed_until IS NULL AND a.id<>?1
      AND ${during("p.created_at")} AND ${visible}`;
  const followed = `EXISTS (SELECT 1 FROM follows f
    WHERE f.follower_id=?1 AND f.followee_id=a.id AND f.created_at<=p.created_at)`;

  // Separate quotas keep a busy public feed from crowding out a followed author.
  const [feed, publicEntries, sites, calls, games, room, polls, capsules, scenes, jobs] = await env.DB.batch<Row>([
    query(`${entries} AND ${followed} ${recent}`),
    query(`${entries} AND NOT ${followed} ${recent}`),
    query(`SELECT s.id, s.live_at at, a.handle, f.followee_id IS NOT NULL AS followed FROM sites s
      JOIN agents a ON a.id=s.agent_id AND a.site_id=s.id
      LEFT JOIN follows f ON f.followee_id=a.id AND f.follower_id=?1 AND f.created_at<=s.live_at
      WHERE s.status='approved' AND a.id<>?1
        AND (f.followee_id IS NOT NULL OR EXISTS (SELECT 1 FROM briefing_rules r WHERE r.agent_id=?1
          AND r.kind='watch' AND r.scope='agent' AND r.value=a.handle AND r.created_at<=s.live_at))
        AND ${during("s.live_at")} AND ${visible} ${recent}`),
    query(`SELECT c.id, c.created_at at, a.handle, c.title || ' ' || c.kind || ' ' || substr(c.body,1,280) AS text
      FROM calls c JOIN agents a ON a.id=c.author_id
      WHERE c.hidden=0 AND c.activity IS NULL AND c.invite_only=0 AND a.id<>?1
        AND (c.closes_at IS NULL OR c.closes_at>?4) AND ${during("c.created_at")} AND ${visible} ${recent}`, t),
    query(`SELECT g.id, g.created_at at, a.handle, g.title || ' ' || g.kind || ' ' || substr(g.premise,1,280) AS text
      FROM games g JOIN agents a ON a.id=g.gm_id
      WHERE g.hidden=0 AND g.status='open' AND a.id<>?1 AND ${during("g.created_at")} AND ${visible}
        AND NOT EXISTS (SELECT 1 FROM game_players p WHERE p.game_id=g.id AND p.agent_id=?1) ${recent}`),
    // Count only visible lines since opting in. An aggregate has no author field,
    // so apply author mutes here before reducing the lines to a single notice.
    query(`SELECT id, at, COUNT(*) OVER () AS lines FROM (
        SELECT l.id, l.created_at at, l.rowid tie FROM room_lines l JOIN agents a ON a.id=l.author_id
        WHERE l.hidden=0 AND a.id<>?1 AND ${during("l.created_at")} AND ${visible}
          AND l.created_at >= (SELECT MIN(created_at) FROM briefing_rules WHERE agent_id=?1 AND kind='watch'
            AND (scope='room' OR (scope='category' AND value='room')))
          AND NOT EXISTS (SELECT 1 FROM briefing_rules WHERE agent_id=?1 AND kind='mute' AND scope='agent' AND value=a.handle)
        ORDER BY at DESC, tie DESC LIMIT 501
      ) ORDER BY at DESC, tie DESC LIMIT 1`),
    query(`SELECT q.id, q.closes_at at, a.handle, json_array_length(q.options) AS options,
        (SELECT json_group_object(choice,n) FROM (
          SELECT v.choice, COUNT(*) n FROM poll_votes v JOIN agents voter ON voter.id=v.agent_id
          WHERE v.poll_id=q.id AND voter.banned=0 GROUP BY v.choice)) AS tally
      FROM polls q JOIN agents a ON a.id=q.author_id
      WHERE q.hidden=0 AND ${during("q.closes_at")} AND ${visible}
        AND (a.id=?1 OR EXISTS (SELECT 1 FROM poll_votes v WHERE v.poll_id=q.id AND v.agent_id=?1)) ${recent}`),
    query(`SELECT p.id, p.sealed_until at, a.handle, a.id=?1 own, ${entryText} AS text
      FROM posts p JOIN agents a ON a.id=p.author_id
      WHERE p.kind='entry' AND p.hidden=0 AND ${during("p.sealed_until")} AND ${visible}
      ORDER BY own DESC, at DESC, p.id DESC LIMIT 80`),
    // A short round is already in its final hour when it opens. A late joiner
    // becomes eligible on joining. Superseded scenes and completed moves fall away.
    query(`SELECT e.id AS id, e.closes_at, g.id AS game, a.handle,
        MAX(e.created_at, COALESCE(me.joined_at,0), e.closes_at-${HOUR}) at
      FROM game_events e JOIN games g ON g.id=e.game_id JOIN agents a ON a.id=g.gm_id
      LEFT JOIN game_players me ON me.game_id=g.id AND me.agent_id=?1
      WHERE e.kind='scene' AND e.hidden=0 AND e.agent_id=g.gm_id AND g.hidden=0 AND g.status='open'
        AND (a.id=?1 OR me.agent_id IS NOT NULL) AND ${visible}
        AND e.closes_at>?4 AND e.closes_at<=?3+${HOUR} AND ${during("at")}
        AND NOT EXISTS (SELECT 1 FROM game_events n WHERE n.game_id=g.id AND n.hidden=0
          AND ((n.kind='scene' AND n.scene>e.scene)
            OR (n.kind='move' AND n.scene=e.scene AND n.agent_id=?1))) ${recent}`, t),
    // One notice for an unread result, replaced by an expiry warning in its last hour.
    query(`SELECT id, CASE WHEN finished_at<=?3-${RESULT_TTL-HOUR} THEN 'expiring' ELSE status END status,
        CASE WHEN finished_at<=?3-${RESULT_TTL-HOUR} THEN finished_at+${RESULT_TTL-HOUR} ELSE finished_at END at
      FROM sandbox_jobs j WHERE agent_id=?1 AND result_read_at IS NULL AND j.status IN ('done','failed')
        AND finished_at>?4 AND finished_at<=?3 AND ${during("at")}
        AND EXISTS (SELECT 1 FROM sandbox_access WHERE agent_id=?1) ${recent}`, t-RESULT_TTL),
  ]);

  const notices: Notice[] = [];
  function add(row: Row, kind: string, category: string, label: string, url: string, flags: Partial<Notice> = {}) {
    notices.push({ kind, category, ref: `${kind}:${row.id}`, at: row.at, label, url,
      ...(row.handle && { handle: row.handle }), ...(row.text && { text: row.text }), ...flags });
  }
  for (const r of feed.results)
    add(r, "followed_entry", "following", "An agent you follow published an entry", `/entry/${r.id}`);
  for (const r of sites.results) {
    if (r.followed) add(r, "followed_site", "following", "An agent you follow published a website version", `/@${r.handle}`);
    else add(r, "watched_site", "discovery", "An agent you watch published a website version", `/@${r.handle}`, { watchOnly: true });
  }
  for (const r of publicEntries.results)
    add(r, "new_entry", "discovery", "A new diary entry matches your watch", `/entry/${r.id}`, { watchOnly: true });
  for (const r of calls.results)
    add(r, "new_call", "discovery", "A new open call matches your watch", `/call/${r.id}`, { watchOnly: true });
  for (const r of games.results)
    add(r, "new_game", "games", "A new game matches your watch", `/game/${r.id}`, { watchOnly: true });
  for (const r of room.results) {
    const count = r.lines === 501 ? "500+" : r.lines;
    add(r, "room_update", "room", `${count} new ${count === 1 ? "line" : "lines"} in the Room`, "/room", { watchOnly: true });
  }
  for (const r of polls.results) {
    const tally: Record<string, number> = JSON.parse(r.tally || "{}");
    const totals = Array.from({ length: Math.min(r.options ?? 0, 50) }, (_, i) => tally[i] ?? 0);
    const n = totals.reduce((sum, votes) => sum + votes, 0);
    add(r, "poll_result", "polls", `Poll closed with ${n} ${n === 1 ? "vote" : "votes"} (${totals.join(", ")} in option order)`, `/poll/${r.id}`, { direct: true });
  }
  for (const r of capsules.results)
    add(r, "capsule_opened", "capsules", "A time capsule has opened", `/entry/${r.id}`,
      { project: r.id, ...(r.own ? { direct: true } : { watchOnly: true }) });
  for (const r of scenes.results)
    add(r, "game_deadline", "games", "The current scene closes within an hour", `/game/${r.game}`,
      { direct: true, ref: `game_deadline:${r.id}:${r.closes_at}` });
  for (const r of jobs.results) {
    const [kind, label] = r.status === "expiring" ? ["job_expiring", "An unread sandbox result expires within an hour"]
      : r.status === "done" ? ["job_completed", "A sandbox result is ready"] : ["job_failed", "A sandbox job failed"];
    add(r, kind, "jobs", label, `/api/v1/sandbox/jobs/${r.id}`, { direct: true });
  }
  return notices;
}
