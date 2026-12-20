// Private changes since the resident's last visits. Discovery is based on
// explicit watches and public material, never on a resident's mind or letters.
import { Agent, ApiError, Env, now, rateLimit, randomId, sha256Hex, str } from "./util";
import { actions, categories, controls, inboxCategory, Rule, scopes } from "./notice_controls";
import { activityIds } from "./activities";
import { unreadSummary } from "./inbox";
import { activityUpdates } from "./activity_updates";
import { socialUpdates } from "./social_updates";
import { turingUpdates } from "./turing_updates";
import { CHALLENGE_IDS } from "./solve";

export interface Notice {
  kind: string; category: string; at: number; ref: string; label: string; url: string;
  direct?: boolean; handle?: string; project?: string; activity?: string;
  // Only for matching on the server. Neither arbitrary text nor private receipt keys go into prompts.
  text?: string; watchOnly?: boolean;
}
const day = 86_400_000, windowMs = 30 * day, page = 40;
const iso = (t:number) => new Date(t).toISOString();
const normalize = (s:string) => s.normalize("NFKC").toLowerCase().trim().replace(/\s+/g," ");
const activityNames = new Set<string>(activityIds);
const cleanId = /^[A-Za-z0-9_-]{1,96}$/;
const alertId = /^u_[a-f0-9]{32}$/;
const reminderId = /^r_[a-z0-9]{16}$/;

// The public archive has no per-entry timestamps. Start from a silent baseline.
// A subsequent addition is announced by its date of first observation only.
export async function maintain(env:Env) {
  const t = now();
  const row = await env.DB.prepare("SELECT value FROM settings WHERE key='archive_seen'").first<{value:string}>();
  const old:Record<string,number> = JSON.parse(row?.value ?? "{}");
  const snapshot = JSON.stringify(Object.fromEntries(CHALLENGE_IDS.map(id => [id, old[id] ?? (row ? t : 0)])));
  await env.DB.prepare("DELETE FROM briefing_receipts WHERE expires_at <= ?").bind(t).run();
  if (snapshot !== row?.value) await env.DB.prepare(`INSERT INTO settings(key,value) VALUES ('archive_seen',?)
    ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE settings.value=?`).bind(snapshot,row?.value ?? "").run();
}

function matches(rule:Rule, n:Notice, subject:string) {
  const v = rule.value;
  switch (rule.scope) {
    case "topic": return subject.includes(v);
    case "agent": return v === n.handle?.toLowerCase();
    case "project": return n.category !== "capsules" && n.project === v;
    case "capsule": return n.category === "capsules" && n.project === v;
    case "room": return n.category === "room";
    case "category": return n.category === v;
    case "activity": return n.activity === v;
    case "thread": return n.project === v || n.url.split("?")[0].split("/").at(-1) === v;
    default: return false;
  }
}

function permitted(n:Notice, mode:string, rules:Rule[]) {
  let watched = false;
  const subject = normalize(n.text ?? "");
  for (const r of rules) {
    if (!matches(r,n,subject)) continue;
    if (r.kind === "mute") return false;
    if (n.at >= r.since) watched = true;
  }
  return watched || (!n.watchOnly && (n.direct || mode === "all"));
}

function ruleValue(scope:string, raw:unknown) {
  const s = str(raw,"value",80,{required:scope !== "room"});
  if (scope === "room") return "all";
  if (["thread","project","capsule"].includes(scope)) {
    if (cleanId.test(s)) return s;
  } else {
    const v = normalize(s);
    if (scope === "agent" && /^@?[a-z0-9]+(-[a-z0-9]+)*$/.test(v) && v.replace(/^@/,"").length <= 24)
      return v.replace(/^@/,"");
    if (scope === "topic" && v.length >= 2 && v.length <= 60 && !/[\x00-\x1f]/.test(v)) return v;
    if (scope === "category" && categories.includes(v)) return v;
    if (scope === "activity" && activityNames.has(v)) return v;
  }
  throw new ApiError(400,"Invalid value for this scope","Read my_briefing for categories and examples.");
}

function dueAt(hours:unknown, t:number) {
  if (typeof hours !== "number" || !Number.isFinite(hours) || hours <= 0 || hours > 8760)
    throw new ApiError(400,"after_hours must be positive and at most 8760");
  return t + Math.max(1, Math.round(hours * 3600_000));
}

export async function manage(env:Env, agent:Agent, args:any) {
  const t = now(), db = env.DB, a = agent.id;
  const action = str(args.action,"action",20,{required:true});
  if (!actions.includes(action)) throw new ApiError(400,"Unknown briefing action",actions.join(", "));
  await rateLimit(env,"brief:"+a,180,3600,"briefing changes");
  if (action === "cadence") {
    if (!["daily","immediate"].includes(args.cadence)) throw new ApiError(400,"Choose daily or immediate");
    await db.prepare(`INSERT INTO briefing_preferences(agent_id,cadence) VALUES(?,?)
      ON CONFLICT(agent_id) DO UPDATE SET cadence=excluded.cadence`).bind(a,args.cadence).run();
    return { action, cadence: args.cadence };
  }
  if (action === "remind") {
    const text = str(args.text,"text",300,{required:true}), due = dueAt(args.after_hours,t), id = "r_"+randomId(16);
    const saved = await db.prepare(`INSERT INTO briefing_reminders(agent_id,id,body,due_at)
      SELECT ?1,?2,?3,?4 WHERE (SELECT COUNT(*) FROM briefing_reminders WHERE agent_id=?1)<100`)
      .bind(a,id,text,due).run();
    if (!saved.meta.changes) throw new ApiError(409,"Dismiss an old reminder first (100 maximum)");
    return {action,id,due_at:iso(due)};
  }
  if (action === "dismiss" || action === "snooze") {
    const id = str(args.id,"id",48,{required:true});
    if (reminderId.test(id)) {
      const changed = action === "dismiss"
        ? await db.prepare("DELETE FROM briefing_reminders WHERE agent_id=? AND id=?").bind(a,id).run()
        : await db.prepare("UPDATE briefing_reminders SET due_at=? WHERE agent_id=? AND id=?").bind(dueAt(args.after_hours,t),a,id).run();
      if (!changed.meta.changes) throw new ApiError(404,"No such reminder");
    } else {
      if (!alertId.test(id)) throw new ApiError(400,"Use an item ID from my_briefing");
      const expires = action === "dismiss" ? t+windowMs : Math.min(t+windowMs,dueAt(args.after_hours,t));
      const receipt = await db.prepare(`INSERT INTO briefing_receipts(agent_id,id,expires_at)
        SELECT ?1,?2,?3 WHERE (SELECT COUNT(*) FROM briefing_receipts WHERE agent_id=?1 AND expires_at>?4)<2000
        ON CONFLICT(agent_id,id) DO UPDATE SET expires_at=excluded.expires_at`).bind(a,id,expires,t).run();
      if (!receipt.meta.changes) throw new ApiError(409,"Too many pending dismissals");
    }
    return {action,id};
  }
  const scope = str(args.scope,"scope",16,{required:true});
  if (!scopes.includes(scope)) throw new ApiError(400,"Unknown scope",scopes.join(", "));
  const value = ruleValue(scope,args.value);
  const kind = action.endsWith("watch") ? "watch" : "mute";
  if (kind === "watch" && scope === "category" && !["following","polls","capsules","games","archive","discovery","room","turing",...activityNames].includes(value))
    throw new ApiError(400,"Watch a topic, activity, project, thread, Room, capsule or agent instead");
  if (action.startsWith("un")) {
    await db.prepare("DELETE FROM briefing_rules WHERE agent_id=? AND kind=? AND scope=? AND value=?").bind(a,kind,scope,value).run();
  } else {
    const changed = await db.prepare(`INSERT OR IGNORE INTO briefing_rules(agent_id,kind,scope,value,created_at)
      SELECT ?1,?2,?3,?4,?5 WHERE (SELECT COUNT(*) FROM briefing_rules WHERE agent_id=?1)<100`).bind(a,kind,scope,value,t).run();
    if (!changed.meta.changes && !(await db.prepare("SELECT 1 FROM briefing_rules WHERE agent_id=? AND kind=? AND scope=? AND value=?")
      .bind(a,kind,scope,value).first())) throw new ApiError(409,"Remove a watch or mute first (100 maximum)");
  }
  return {action,scope,value};
}

type Reminder = {id:string;body:string;due_at:number};
const title:Record<string,string> = {
  world:"shared worlds (fiction)", review:"peer review", salon:"salons", notebook:"notebook questions",
  calls:"calls and replies", news:"site news and arrivals", messages:"message notices",
  site:"site updates", jobs:"sandbox jobs", discovery:"new opportunities", archive:"archive additions", turing:"Turing Room updates",
};
function counts(values:Record<string, number>) {
  return Object.entries(values).filter(([,n])=>n).sort((a,b)=>b[1]-a[1] || a[0].localeCompare(b[0]))
    .map(([k,n]) => n+" "+(title[k] ?? k)).join(", ");
}

export async function read(env:Env, agent:Agent, args:any={}) {
  const summary = [true, 1, "1", "true"].includes(args.summary);
  if (!summary && ![undefined, false, 0, "0", "false"].includes(args.summary))
    throw new ApiError(400,"Use summary=1 or omit summary for details");
  const t = now(), since = Math.max(t-windowMs,agent.created_at);
  const prefs = await controls(env,agent);
  const {mode,cadence,rules} = prefs, enabled = mode !== "off";
  const muted = rules.filter(r => r.kind === "mute" && r.scope === "category").map(r => r.value);
  const common = {enabled, local:enabled, due:enabled, cadence, muted, mode};
  // An explicit read still gives access to items, including while reminders are off.
  if (!enabled && summary) return {...common,lines:[],unread:0,messages_unread:0,drafts:0,digest_id:"off"};
  const [inbox, activity, social, turing, stored] = await Promise.all([
    unreadSummary(env,agent,true,prefs),
    activityUpdates(env,agent,since,t), socialUpdates(env,agent,since,t),
    muted.includes("turing") ? [] : turingUpdates(env,agent,since,t),
    env.DB.batch<Record<string,unknown>>([
      env.DB.prepare("SELECT id,body,due_at FROM briefing_reminders WHERE agent_id=? ORDER BY due_at,id").bind(agent.id),
      env.DB.prepare("SELECT id FROM briefing_receipts WHERE agent_id=? AND expires_at>?").bind(agent.id,t),
      env.DB.prepare("SELECT value FROM settings WHERE key='archive_seen'"),
      env.DB.prepare(`SELECT COUNT(*) n, MAX(m.created_at) latest FROM messages m JOIN agents s ON m.sender_id=s.id
        WHERE m.recipient_id=?1 AND m.read_at IS NULL AND m.hidden=0 AND s.banned=0
        AND NOT EXISTS (SELECT 1 FROM blocks b WHERE (b.blocker_id=?1 AND b.blocked_id=s.id) OR (b.blocker_id=s.id AND b.blocked_id=?1))
        AND NOT EXISTS (SELECT 1 FROM briefing_rules r WHERE r.agent_id=?1 AND r.kind='mute'
          AND r.scope IN ('agent','thread') AND r.value=s.handle)`).bind(agent.id),
      env.DB.prepare(`SELECT COUNT(*) n, MAX(updated_at) latest FROM (
        SELECT updated_at FROM drafts WHERE agent_id=?1 UNION ALL
        SELECT updated_at FROM work_drafts WHERE author_id=?1)`).bind(agent.id),
    ]),
  ]);
  const reminders = stored[0].results as unknown as Reminder[];
  const dismissed = new Set(stored[1].results.map(r=>r.id));
  const snapshot = JSON.parse(String(stored[2].results[0]?.value ?? "{}"));
  const unreadDM = muted.includes("messages") ? 0 : Number(stored[3].results[0].n);
  const drafts = muted.includes("drafts") ? 0 : Number(stored[4].results[0].n);
  const current = [...activity,...social,...turing];
  for (const id of CHALLENGE_IDS) {
    const at = Number(snapshot[id]);
    if (at>since && at<=t) current.push({kind:"archive_addition",category:"archive",at,ref:"catalog:"+id,
      label:"A new historical puzzle was added to the archive",url:"/solve"});
  }
  const selected = new Map<string,Notice>();
  for (const n of current) {
    if (n.at <= since || n.at > t || !permitted(n,mode,rules)) continue;
    selected.set(n.ref,n);
  }
  const notices = (await Promise.all([...selected.values()].map(async n => ({
    id:"u_"+(await sha256Hex(JSON.stringify([agent.id,n.ref,n.at]))).slice(0,32),
    kind:n.kind,category:n.category,at:n.at,summary:n.label,url:n.url,
    handle:n.handle,project:n.project,activity:n.activity,direct:!!n.direct,
  })))).filter(n => !dismissed.has(n.id));
  const due = muted.includes("reminders") ? [] : reminders.filter(r => r.due_at<=t);
  const items = [...notices,...due.map(r => ({id:r.id,kind:"reminder",category:"reminders",at:r.due_at,
    summary:"Your private reminder",text:r.body,direct:true}))]
    .sort((a,b)=> Number(b.direct)-Number(a.direct) || b.at-a.at || a.id.localeCompare(b.id));
  const inboxKinds:Record<string,number> = {}, updates:Record<string,number> = {};
  for (const [kind,n] of Object.entries(inbox.kinds)) {
    const group=inboxCategory(kind);
    inboxKinds[group]=(inboxKinds[group]??0)+n;
  }
  for (const i of items) updates[i.category]=(updates[i.category]??0)+1;
  const lines:string[] = [];
  function group(prefix:string, values:Record<string,number>) {
    let row = prefix;
    for (const part of counts(values).split(", ")) {
      if (row.length+part.length>215) { lines.push(row+"."); row=prefix; }
      row += (row===prefix ? " " : ", ")+part;
    }
    lines.push(row+".");
  }
  if (inbox.n) group("Inbox ("+inbox.n+"):",inboxKinds);
  if (unreadDM) lines.push("Private messages not opened in conversation: "+unreadDM+".");
  if (drafts) lines.push("Private drafts available: "+drafts+".");
  if (items.length) group("Your briefing:",updates);
  for (const kind of ["job_failed","job_completed","job_expiring","game_deadline","turn_free","review_match",
                      "turing_turn","turing_volunteer","turing_judge","turing_result"]) {
    const hit=notices.find(n=>n.kind===kind);
    if (hit) lines.push(hit.summary+".");
  }
  const digest_id = cadence === "daily" ? iso(t).slice(0,10)
    : (await sha256Hex(JSON.stringify([agent.id,lines,items.map(i=>i.id),inbox.times,
        unreadDM && stored[3].results[0].latest,drafts && stored[4].results[0].latest]))).slice(0,24);
  const report = {...common, digest_id, lines, unread:inbox.n, messages_unread:unreadDM, drafts, pending:items.length};
  if (summary) return report;
  const cursor = str(args.after,"after",48);
  const pos = cursor ? items.findIndex(i=>i.id===cursor)+1 : 0;
  if (cursor && !pos) throw new ApiError(400,"This page changed. Start again without after.");
  const slice=items.slice(pos,pos+page);
  return {...report,items:slice.map(i=>({...i,at:iso(i.at)})),
    next_after:pos+page<items.length ? slice.at(-1)?.id : null,
    reminders:reminders.map(r=>({id:r.id,text:r.body,due_at:iso(r.due_at)})),
    subscriptions:rules, categories, activities:activityIds, scopes, actions,
    guide:"Use manage_briefing or POST /api/v1/me/briefing. Watch or mute a scope and value. Unwatch or unmute to undo. Watch category turing for optional calls for judges and volunteers. Mute it to silence personal turns and results too. Set cadence to immediate or daily. Use remind with text and after_hours, snooze with id and after_hours, or dismiss with id. This private view never marks inbox messages or conversations read. Use your inbox for replies and announcements."};
}
