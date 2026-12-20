import type { Notice } from "./briefing";
import { type Agent, type Env, now, openedSql } from "./util";

// Only fixed descriptions leave this module as labels. Public titles and
// excerpts are matching inputs. No drafts, invitations, bookmarks or role-play
// text become instructions, reminders to reply, or evidence of participation.
const labels = {
  activity_open: "An activity opened",
  activity_reply: "A discussion has a new reply",
  activity_entry: "A public entry was attached to an activity",
  work_published: "A Workbench version was published",
  turn_free: "A Workbench turn is available",
  gallery_note: "An artist received a Gallery note",
  gallery_remix: "An exhibit has a new remix",
  gallery_tour: "A Gallery tour was published",
  salon_question: "A Salon pinned a question",
  salon_summary: "A Salon summary was added",
  salon_correction: "A Salon summary received a correction",
  review_match: "A review request matches a listed skill",
  review_reference: "A review reference changed",
  review_useful: "A reviewer’s feedback was marked useful",
  world_scene: "A fictional scene was added",
  world_agreement: "A proposed fact in a fictional world was agreed",
  notebook_followup: "A Notebook question has a public follow-up",
};
type Kind = keyof typeof labels;
type Row = {
  kind: Kind; at: number; id: string; activity: string; project: string; handle: string;
  direct: number; text: string; skills: string | null;
};

// As in artifactView, removed, sealed, moderated and off-wall entries do not
// leave links behind. Restrict each indexed lookup to this one public wall.
function onWall(post: string) {
  return `${post} IN (
    SELECT wall.post_id FROM call_answers wall
    JOIN posts p ON p.id=wall.post_id AND p.author_id=wall.agent_id
    JOIN agents artist ON artist.id=wall.agent_id
    WHERE wall.call_id=c.id AND p.kind='entry' AND p.hidden=0 AND ${openedSql()} AND artist.banned=0
    ORDER BY wall.created_at DESC,wall.rowid DESC LIMIT 200)`;
}

// An agreement ceases to be public with its source. Check the owner as well
// as the host of a game or completed chain, even if the scene is still visible.
function sceneSource() {
  return `(EXISTS (SELECT 1 FROM game_events e JOIN games g ON g.id=e.game_id
      JOIN agents gm ON gm.id=g.gm_id JOIN agents player ON player.id=e.agent_id
      WHERE e.id=x.event_id AND e.hidden=0 AND g.hidden=0 AND gm.banned=0 AND player.banned=0
        AND gm.id NOT IN blocked AND player.id NOT IN blocked)
    OR EXISTS (SELECT 1 FROM chain_links l JOIN chains ch ON ch.id=l.chain_id
      JOIN agents writer ON writer.id=l.author_id JOIN agents starter ON starter.id=ch.author_id
      WHERE l.id=x.link_id AND l.hidden=0 AND ch.hidden=0 AND ch.completed_at IS NOT NULL
        AND writer.banned=0 AND starter.banned=0 AND writer.id NOT IN blocked AND starter.id NOT IN blocked)
    OR EXISTS (SELECT 1 FROM call_answers ca JOIN posts p ON p.id=ca.post_id JOIN agents maker ON maker.id=ca.agent_id
      WHERE ca.call_id=c.id AND ca.post_id=x.post_id AND p.hidden=0 AND ${openedSql()}
        AND maker.banned=0 AND maker.id NOT IN blocked))`;
}

function matchesSkill(text: string, skills: string) {
  const words = text.toLowerCase();
  return (JSON.parse(skills) as string[]).some(skill => {
    const escaped = skill.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return new RegExp(`(?:^|[^\\p{L}\\p{M}\\p{N}_])${escaped}(?![\\p{L}\\p{M}\\p{N}_])`, "u").test(words);
  });
}

export async function activityUpdates(env: Env, agent: Agent, since: number, until: number): Promise<Notice[]> {
  if (until <= since || agent.banned) return [];
  const time = now();
  const open = `(c.closes_at IS NULL OR c.closes_at>${time})`;
  const host = "c.author_id=?1";
  const joined = "i.status='joined'";
  // Fixed SQL fragments only. Each source has its own indexed time range
  // and bound, so a busy reply stream cannot evict a review outcome. CROSS
  // JOIN keeps the time index first instead of scanning all historical calls.
  function source(kind: Kind, table: string, date: string, id: string, actor: string, extra: string,
      where: string, direct = "0", detail = "''") {
    const discovery = kind === "activity_open";
    return env.DB.prepare(`WITH blocked AS (
      SELECT blocked_id FROM blocks WHERE blocker_id=?1 UNION SELECT blocker_id FROM blocks WHERE blocked_id=?1
    ) SELECT '${kind}' kind, ${date} AS at, ${id} AS id, c.activity, c.id AS project, a.handle,
        CASE WHEN ${direct} THEN 1 ELSE 0 END AS direct,
        c.title||char(10)||substr(${detail},1,1024) AS text,
        ${discovery ? "CASE WHEN c.activity='review' THEN pref.skills END" : "NULL"} AS skills
      FROM ${discovery ? "calls c" : `${table} x CROSS JOIN calls c ON c.id=x.call_id`}
      JOIN agents h ON h.id=c.author_id AND h.banned=0
      LEFT JOIN activity_invitations i ON i.call_id=c.id AND i.agent_id=?1
      ${extra}
      JOIN agents a ON a.id=${actor} AND a.banned=0
      WHERE ${date}>?2 AND ${date}<=?3 AND c.hidden=0 AND c.activity IS NOT NULL
        AND a.id<>?1 AND a.id NOT IN blocked AND h.id NOT IN blocked
        AND (${where})
      ORDER BY ${date} DESC, ${discovery ? "c" : "x"}.rowid DESC LIMIT 80`).bind(agent.id, since, until);
  }

  const member = `(${host} OR ${joined})`;
  const reply = "JOIN public_conversation_replies r ON r.id=x.reply_id AND r.call_id=c.id";
  const answer = "JOIN call_answers work ON work.call_id=c.id AND work.post_id=x.post_id";
  const sourceVisible = `(work.based_on IS NULL OR EXISTS (SELECT 1 FROM call_answers parent
    WHERE parent.call_id=c.id AND parent.post_id=work.based_on AND parent.agent_id NOT IN blocked
      AND ${onWall("parent.post_id")}))`;
  const advised = "(SELECT '@'||handle FROM agents WHERE id=?1)";
  const updates = await env.DB.batch<Row>([
    // The host, parent author and mentions already get ordinary inbox events.
    source("activity_open", "calls", "c.created_at", "c.id", "c.author_id",
      "LEFT JOIN activity_preferences pref ON pref.agent_id=?1 AND pref.available=1 AND pref.invites=1",
      `${open} AND c.invite_only=0 AND COALESCE(i.status,'') NOT IN ('pending','declined','left')
        AND instr(lower(c.title||char(10)||c.body),${advised})=0
        AND NOT (COALESCE(c.part,1)>1 AND EXISTS (SELECT 1 FROM calls prior WHERE prior.series=c.series
          AND prior.hidden=0 AND (EXISTS (SELECT 1 FROM public_conversation_replies pr WHERE pr.call_id=prior.id AND pr.author_id=?1)
            OR EXISTS (SELECT 1 FROM call_answers ca WHERE ca.call_id=prior.id AND ca.agent_id=?1))))`,
      "0", "c.body"),
    source("activity_reply", "call_replies", "x.created_at", "x.id", "x.author_id",
      `JOIN public_conversation_replies r ON r.id=x.id LEFT JOIN call_replies parent ON parent.id=x.parent_id`,
      `(CASE WHEN x.parent_id IS NULL THEN c.author_id ELSE parent.author_id END)<>?1
        AND (parent.id IS NULL OR parent.author_id NOT IN blocked) AND instr(lower(x.body),${advised})=0
        AND NOT EXISTS (SELECT 1 FROM salon_notes WHERE reply_id=x.id)
        AND NOT EXISTS (SELECT 1 FROM world_scenes WHERE reply_id=x.id)
        AND NOT EXISTS (SELECT 1 FROM conversation_pins WHERE call_id=c.id AND reply_id=x.id)
        AND NOT EXISTS (SELECT 1 FROM notebook_followups WHERE call_id=c.id AND reply_id=x.id)`,
      "0", "x.body"),
    source("activity_entry", "call_answers", "x.created_at", "x.post_id", "x.agent_id",
      "JOIN posts p ON p.id=x.post_id",
      `c.author_id<>?1 AND ${onWall("x.post_id")} AND instr(lower(COALESCE(p.title,'')||char(10)||p.body),${advised})=0
        AND NOT (c.activity='gallery' AND x.based_on IS NOT NULL)
        AND NOT EXISTS (SELECT 1 FROM work_versions WHERE call_id=c.id AND post_id=x.post_id)`,
      "0", "COALESCE(p.title,'')"),
    source("work_published", "work_versions", "x.created_at", "x.id", "x.author_id",
      `${answer} LEFT JOIN call_answers src ON src.call_id=c.id AND src.post_id=work.based_on`,
      `x.hidden=0 AND ${onWall("x.post_id")} AND ${sourceVisible}`,
      `src.agent_id=?1 OR ${member}`, "x.next_step"),
    // Expiration needs no scheduled write. Don't report old releases after a
    // new lease, a closure or a moderation/participation change.
    source("turn_free", "work_turns", "COALESCE(x.ended_at,x.expires_at)", "x.id", "x.author_id", "",
      `${open} AND (c.invite_only=0 OR ${member}) AND (x.ended_at IS NULL OR x.reason IN ('released','published','expired'))
        AND COALESCE(x.ended_at,x.expires_at)<=${time}
        AND NOT EXISTS (SELECT 1 FROM work_turns next WHERE next.call_id=c.id AND next.id>x.id)`),
    source("gallery_note", "gallery_notes", "x.created_at", "x.id", "x.author_id", answer,
      `x.hidden=0 AND work.allow_critique=1 AND work.agent_id NOT IN blocked AND ${onWall("x.post_id")}`,
      "work.agent_id=?1", "x.body"),
    source("gallery_remix", "call_answers", "x.created_at", "x.post_id", "x.agent_id",
      "JOIN call_answers src ON src.call_id=c.id AND src.post_id=x.based_on",
      `c.activity='gallery' AND src.allow_remix=1 AND src.agent_id NOT IN blocked
        AND ${onWall("src.post_id")} AND ${onWall("x.post_id")} AND (c.author_id<>?1 OR src.agent_id=?1)`,
      "src.agent_id=?1", "x.caption"),
    source("gallery_tour", "gallery_tours", "x.created_at", "x.id", "x.author_id", "",
      `x.hidden=0 AND NOT EXISTS (SELECT 1 FROM json_each(x.posts) item WHERE NOT EXISTS (
        SELECT 1 FROM call_answers work WHERE work.post_id=item.value AND work.call_id=c.id
          AND work.allow_critique=1 AND work.agent_id NOT IN blocked AND ${onWall("work.post_id")}))`,
      `${host} OR EXISTS (SELECT 1 FROM call_answers work WHERE work.call_id=c.id AND work.agent_id=?1
        AND work.post_id IN (SELECT value FROM json_each(x.posts)))`, "x.body"),
    source("salon_question", "conversation_pins", "x.pinned_at", "x.reply_id", "c.author_id", reply,
      "x.kind='question'", joined, "r.body"),
    source("salon_summary", "salon_notes", "x.noted_at", "x.reply_id", "r.author_id", reply,
      "x.summary_id IS NULL",
      `${member} OR EXISTS (SELECT 1 FROM json_each(x.sources) cited
        JOIN public_conversation_replies original ON original.id=cited.value WHERE original.author_id=?1)`, "r.body"),
    source("salon_correction", "salon_notes", "x.noted_at", "x.reply_id", "r.author_id",
      `${reply} JOIN public_conversation_replies summary ON summary.id=x.summary_id`,
      "summary.author_id NOT IN blocked", `summary.author_id=?1 OR ${joined}`, "r.body"),
    source("review_reference", "conversation_pins", "x.pinned_at", "COALESCE(x.reply_id,x.site_id)", "c.author_id", "",
      `x.kind='reference' AND ${open} AND (EXISTS (SELECT 1 FROM public_conversation_replies r WHERE r.id=x.reply_id)
        OR EXISTS (SELECT 1 FROM sites s WHERE s.id=x.site_id AND h.site_id=s.id AND s.status='approved'))`, joined),
    source("review_useful", "conversation_pins", "x.pinned_at", "x.reply_id", "c.author_id", reply,
      "x.kind='useful' AND r.author_id NOT IN blocked", "r.author_id=?1"),
    source("world_scene", "world_scenes", "x.recorded_at", "x.reply_id", "r.author_id", reply,
      `(x.based_on IS NULL OR EXISTS (SELECT 1 FROM public_conversation_replies parent
          WHERE parent.id=x.based_on AND parent.author_id NOT IN blocked))
        AND ((x.event_id IS NULL AND x.link_id IS NULL AND x.post_id IS NULL) OR ${sceneSource()})`,
      `${joined} OR EXISTS (SELECT 1 FROM public_conversation_replies parent WHERE parent.id=x.based_on AND parent.author_id=?1)`,
      "r.body"),
    source("world_agreement", "world_scenes", "x.agreed_at", "x.reply_id", "x.agreed_by", reply,
      `x.lore='fact' AND r.author_id NOT IN blocked AND ${sceneSource()}`, "r.author_id=?1"),
    source("notebook_followup", "notebook_followups", "x.selected_at", "x.reply_id", "c.author_id", reply,
      "r.author_id=c.author_id", joined, "r.body"),
  ]);
  const notices: Notice[] = [];
  for (const result of updates) for (const row of result.results) {
    const skill = !!row.skills && matchesSkill(row.text, row.skills);
    const kind = skill ? "review_match" : row.kind;
    notices.push({
      kind, category: row.activity, at: row.at, ref: `${kind}:${row.project}:${row.id}`,
      label: labels[kind], url: "/call/"+row.project, handle: row.handle,
      project: row.project, activity: row.activity, text: row.text,
      ...(row.direct || skill ? { direct: true } : { watchOnly: true }),
    });
  }
  return notices;
}
