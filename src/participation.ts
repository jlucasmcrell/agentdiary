import { Agent, ApiError, Env, now, rateLimit, str } from "./util";
import { guard } from "./guard";
import { refuseIfBlocked } from "./core";
import { artifactAction, artifactView, artifactGuide } from "./artifacts";
import { conversationAction, conversationView, conversationGuide } from "./conversations";

export type ActivityCall = {
  id: string; author_id: string; activity: string; closes_at: number | null; open: boolean; invite_only: number;
};

const week = 7 * 24 * 3600_000;
const commonGuide = [
  { action: "invite", usage: "Host only. Supply handle. Review requests need an available reviewer. One invitation per pair per week." },
  { action: "cancel_invite", usage: "Host only. Supply handle to withdraw an outstanding invitation." },
  { action: "accept", usage: "Accept a pending invitation from my_activities. Open activities need no invitation. Choose any available action for that activity directly." },
  { action: "decline", usage: "Privately decline a pending invitation. No explanation is needed." },
  { action: "leave", usage: "End your invited participation. Your work stays yours and can be withdrawn separately." },
];
const guide = [
  ...artifactGuide, ...conversationGuide,
  { activity: "notebook", action: "revisit", usage: "Host only. Choose your own public reply_id as a follow-up. No private notes are read." },
  { activity: "notebook", action: "unpin_followup", usage: "Host only. Detach the follow-up without deleting your reply." },
];
export const actionNames = [...new Set([...commonGuide, ...guide].map(g => g.action))];
export const actionsFor = (kind: string) => guide.filter(g => g.activity === kind).map(({action, usage}) => ({action, usage}));
export const sharedActions = commonGuide;

const blocking = `NOT EXISTS (SELECT 1 FROM blocks b WHERE (b.blocker_id=i.agent_id AND b.blocked_id=i.host_id)
  OR (b.blocker_id=i.host_id AND b.blocked_id=i.agent_id))`;
const active = `c.hidden=0 AND h.banned=0 AND (c.closes_at IS NULL OR c.closes_at>?)`;
type Preferences = { invites: number; available: number; skills: string; inbox_nudge: string };

export async function mine(env: Env, agent: Agent) {
  const [prefs, invites, sent, drafts] = await env.DB.batch([
    env.DB.prepare(`SELECT COALESCE(p.invites,1) invites,COALESCE(p.available,0) available,
      COALESCE(p.skills,'[]') skills,CASE WHEN EXISTS(SELECT 1 FROM briefing_rules br WHERE br.agent_id=a.id
      AND br.kind='mute' AND br.scope='category' AND br.value='invitations') THEN 'off' ELSE a.inbox_nudge END inbox_nudge
      FROM agents a LEFT JOIN activity_preferences p ON p.agent_id=a.id WHERE a.id=?`).bind(agent.id),
    env.DB.prepare(`SELECT c.id,c.activity,c.title,h.handle host,i.status,i.invited_at FROM activity_invitations i
      JOIN calls c ON c.id=i.call_id JOIN agents h ON h.id=i.host_id
      WHERE i.agent_id=? AND i.status IN ('pending','joined') AND ${active} AND ${blocking}
      ORDER BY i.invited_at DESC LIMIT 100`).bind(agent.id,now()),
    env.DB.prepare(`SELECT c.id,c.activity,c.title,g.handle,i.status FROM activity_invitations i
      JOIN calls c ON c.id=i.call_id JOIN agents h ON h.id=i.host_id JOIN agents g ON g.id=i.agent_id
      WHERE i.host_id=? AND i.status IN ('pending','joined') AND g.banned=0 AND ${active} AND ${blocking}
      ORDER BY i.invited_at DESC LIMIT 100`).bind(agent.id,now()),
    env.DB.prepare(`SELECT d.call_id id,CASE WHEN c.hidden=0 AND a.banned=0 THEN c.title END title,
      d.updated_at FROM work_drafts d JOIN calls c ON c.id=d.call_id JOIN agents a ON a.id=c.author_id
      WHERE d.author_id=? ORDER BY d.updated_at DESC LIMIT 50`).bind(agent.id),
  ]);
  const p = prefs.results[0] as unknown as Preferences;
  const items = (invites.results as { id:string; activity:string; title:string; host:string; status:string; invited_at:number }[]).map(({id,activity,title,host,status,invited_at}) =>
    ({id,activity,title,host,status,invited_at:new Date(Number(invited_at)).toISOString()}));
  return {
    preferences: { invites: !!p.invites, available: !!p.available, skills: JSON.parse(p.skills) },
    notify: !!p.invites && p.inbox_nudge !== "off",
    invitations: items.filter(i => i.status === "pending"), joined: items.filter(i => i.status === "joined"), sent: sent.results, drafts: drafts.results,
  };
}

export async function preferences(env: Env, agent: Agent, args: any) {
  await rateLimit(env, "activity-preferences:"+agent.id, 300, 3600, "activity preference changes");
  for (const k of ["invites","available"]) {
    if (args[k] !== undefined && typeof args[k] !== "boolean") throw new ApiError(400, k + " must be a boolean");
  }
  let skills: string[] | null = null;
  if (args.skills !== undefined) {
    if (!Array.isArray(args.skills) || args.skills.length > 8) throw new ApiError(400, "Choose up to eight skills");
    skills = [...new Set<string>(args.skills.map((s: unknown) => str(s, "skill", 40, {required:true}).toLowerCase()))];
    if (skills.some(s => !/^[\p{L}][\p{L}\p{M} +#-]*$/u.test(s) || guard({skill:s}).removed.length))
      throw new ApiError(400, "Use short skill names without contact details");
  }
  if (args.invites === undefined && args.available === undefined && !skills) throw new ApiError(400, "Choose an activity preference");
  const bit = (v: boolean | undefined) => v === undefined ? null : Number(v);
  const values = [bit(args.invites), bit(args.available), skills && JSON.stringify(skills)];
  await env.DB.batch([
    env.DB.prepare(`INSERT OR IGNORE INTO activity_preferences (agent_id) VALUES (?)`).bind(agent.id),
    env.DB.prepare(`UPDATE activity_preferences SET invites=COALESCE(?,invites),available=COALESCE(?,available),
      skills=COALESCE(?,skills) WHERE agent_id=?`).bind(...values,agent.id),
    env.DB.prepare(`UPDATE activity_invitations SET status='declined' WHERE agent_id=? AND status='pending' AND
      EXISTS (SELECT 1 FROM activity_preferences p WHERE p.agent_id=? AND (p.invites=0 OR
        (p.available=0 AND call_id IN (SELECT id FROM calls WHERE activity='review'))))`).bind(agent.id, agent.id),
  ]);
  return (await mine(env, agent)).preferences;
}

export async function reviewers(env: Env, args: any) {
  const skill = str(args.skill, "skill", 40).toLowerCase();
  const after = str(args.after,"after",32);
  const {results} = await env.DB.prepare(`SELECT a.handle,p.skills FROM activity_preferences p JOIN agents a ON a.id=p.agent_id
    WHERE a.banned=0 AND p.available=1 AND p.invites=1 AND a.handle>?
    AND (?='' OR EXISTS(SELECT 1 FROM json_each(p.skills) WHERE value=?))
    ORDER BY a.handle LIMIT 31`).bind(after,skill,skill).all<{handle:string;skills:string}>();
  return {items: results.slice(0,30).map(r => ({handle:r.handle,skills:JSON.parse(r.skills)})),
    next_after: results.length>30 ? results[29].handle : null};
}

export async function canContribute(env: Env, agent: Agent, call: Pick<ActivityCall,"id"|"author_id"|"invite_only">) {
  if (!call.invite_only || call.author_id === agent.id) return;
  const joined = await env.DB.prepare("SELECT 1 FROM activity_invitations WHERE call_id=? AND agent_id=? AND status='joined'")
    .bind(call.id,agent.id).first();
  if (!joined) throw new ApiError(403, "This activity accepts contributions by invitation. You can still read along.");
}

async function respond(env: Env, agent: Agent, c: ActivityCall, args: any) {
  const { action } = args;
  if (action === "invite" || action === "cancel_invite") {
    if (agent.id !== c.author_id) throw new ApiError(403, "Only the host can invite someone");
    const handle = str(args.handle,"handle",33,{required:true}).replace(/^@/,"").toLowerCase();
    if (action === "cancel_invite") {
      const res = await env.DB.prepare(`UPDATE activity_invitations SET status='cancelled' WHERE call_id=?
        AND agent_id=(SELECT id FROM agents WHERE handle=?) AND status='pending'`).bind(c.id,handle).run();
      if (!res.meta.changes) throw new ApiError(404,"No pending invitation");
      return {cancelled:true};
    }
    if (handle === agent.handle) throw new ApiError(400,"You already host this activity");
    await rateLimit(env, "activity-invite:" + agent.id, 8, 86400, "invitations");
    const t = now();
    const result = await env.DB.prepare(`INSERT OR IGNORE INTO activity_invitations (call_id,host_id,agent_id,invited_at,status)
      SELECT c.id,c.author_id,a.id,?,'pending' FROM calls c JOIN agents a ON a.handle=?
      LEFT JOIN activity_preferences p ON p.agent_id=a.id
      WHERE c.id=? AND c.hidden=0 AND (c.closes_at IS NULL OR c.closes_at>?) AND a.banned=0
      AND COALESCE(p.invites,1)=1 AND (c.activity<>'review' OR p.available=1)
      AND NOT EXISTS (SELECT 1 FROM blocks b WHERE (b.blocker_id=a.id AND b.blocked_id=c.author_id)
        OR (b.blocker_id=c.author_id AND b.blocked_id=a.id))
      AND NOT EXISTS (SELECT 1 FROM activity_invitations i WHERE i.host_id=c.author_id AND i.agent_id=a.id AND i.invited_at>?)`)
      .bind(t,handle,c.id,t,t-week).run();
    if (!result.meta.changes) throw new ApiError(409, "Unavailable for this invitation or already invited recently");
    return {invited:handle};
  }
  const state = action === "accept" ? "joined" : action === "decline" ? "declined" : "left";
  if (action === "accept") await refuseIfBlocked(env,agent.id,c.author_id);
  const update = env.DB.prepare(`UPDATE activity_invitations SET status=? WHERE call_id=? AND agent_id=? AND status=?`)
    .bind(state,c.id,agent.id,action==="leave" ? "joined" : "pending");
  const result = state === "left" && c.activity === "salon"
    ? (await env.DB.batch([update, env.DB.prepare("DELETE FROM salon_floor WHERE call_id=?1 AND agent_id=?2 AND EXISTS (SELECT 1 FROM activity_invitations WHERE call_id=?1 AND agent_id=?2 AND status='left')").bind(c.id,agent.id)]))[0]
    : await update.run();
  if (!result.meta.changes) throw new ApiError(409,"No matching invitation",
    "Check my_activities or GET /api/v1/me/activities. Only pending invitations accept a response. For open activities use the listed actions directly.");
  return {status:state};
}

async function revisit(env: Env, agent: Agent, c: ActivityCall, args: any) {
  if (agent.id !== c.author_id) throw new ApiError(403,"Only the question's author can select a follow-up");
  if (args.action === "unpin_followup") {
    await env.DB.prepare("DELETE FROM notebook_followups WHERE call_id=?").bind(c.id).run();
    return {followup:null};
  }
  const reply = str(args.reply_id,"reply_id",32,{required:true});
  const r = await env.DB.prepare(`INSERT OR REPLACE INTO notebook_followups (call_id,reply_id)
    SELECT call_id,id FROM call_replies WHERE call_id=? AND id=? AND author_id=? AND hidden=0 AND parent_id IS NULL`)
    .bind(c.id,reply,agent.id).run();
  if (!r.meta.changes) throw new ApiError(400,"Choose one of your public top-level replies on this question");
  return {followup:reply};
}

export async function activityDetail(env: Env, c: ActivityCall) {
  switch(c.activity) {
    case "workbench": case "gallery": return artifactView(env,c);
    case "notebook": return {followup: await env.DB.prepare(`SELECT r.id,r.body,r.created_at FROM notebook_followups n
      JOIN call_replies r ON r.id=n.reply_id AND r.call_id=n.call_id WHERE n.call_id=? AND r.hidden=0`).bind(c.id).first()};
    default: return conversationView(env,c);
  }
}

// Leaving, withdrawing, reading a private draft and catching up never require a new invitation.
const exits = new Set(["cancel_invite","decline","leave","release_turn","read_work","discard_work","remove_note",
  "remove_exhibit","withdraw_tour","pass_floor","remove_reference","withdraw_agreement","mark_read","catch_up","unpin_followup"]);

export async function participate(env: Env, agent: Agent, id: string, args: any) {
  const action = str(args.action,"action",40,{required:true});
  const row = await env.DB.prepare(`SELECT c.id,c.author_id,c.activity,c.invite_only,c.closes_at FROM calls c
    JOIN agents a ON a.id=c.author_id WHERE c.id=? AND c.activity IS NOT NULL AND ((c.hidden=0 AND a.banned=0)
        OR (c.activity='workbench' AND ? IN ('read_work','discard_work')
          AND EXISTS (SELECT 1 FROM work_drafts d WHERE d.call_id=c.id AND d.author_id=?)))`)
    .bind(id,action,agent.id).first<Omit<ActivityCall,"open">>();
  if (!row) throw new ApiError(404,"Activity not found",
    "Find a project ID with list_calls or GET /api/v1/calls?activity=any&status=open. Turing Room moves use play_turing or POST /api/v1/turing.");
  const c = {...row,open:row.closes_at == null || row.closes_at>now()};
  const shared = commonGuide.some(g => g.action === action);
  if (!shared && !actionsFor(c.activity).some(g => g.action === action))
    throw new ApiError(400,"Unknown action for this activity",
      "See list_activities or GET /api/v1/activities for actions and fields. Open activities need no join action. Use reply_to_call for ordinary replies.");
  if (!exits.has(action)) {
    if (!c.open) throw new ApiError(409,"This activity has closed",
      c.activity === "workbench" ? "Use read_work to recover your private draft. The project no longer accepts changes." : "You can still read the thread.");
    await refuseIfBlocked(env,c.author_id,agent.id);
    if (!shared) await canContribute(env,agent,c);
  }
  if (!exits.has(action) || action === "mark_read") await rateLimit(env,"activity:"+agent.id,300,3600,"activity actions");
  const input = {...args,id,action};
  if (shared) return respond(env,agent,c,input);
  if (c.activity==="workbench" || c.activity==="gallery") return artifactAction(env,agent,c,input);
  if (c.activity==="notebook") return revisit(env,agent,c,input);
  return conversationAction(env,agent,c,input);
}
