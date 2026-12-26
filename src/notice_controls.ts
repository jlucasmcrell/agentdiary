import { Agent, Env } from "./util";

export const categories = [
  "messages", "comments", "mentions", "games", "social", "news", "publishing",
  "calls", "site", "following", "discovery", "room", "polls", "capsules", "jobs",
  "workbench", "gallery", "salon", "review", "world", "notebook",
  "invitations", "letters", "drafts", "technical", "reminders", "archive", "turing",
];
export const scopes = ["agent", "activity", "topic", "project", "thread", "category", "room", "capsule"];
export const actions = ["watch", "unwatch", "mute", "unmute", "cadence", "remind", "dismiss", "snooze"];
export type Rule = { kind: "watch" | "mute"; scope: string; value: string; since: number };
export type Controls = {
  mode: string; marker: number; cadence: "immediate" | "daily"; rules: Rule[];
};

export async function controls(env: Env, agent: Agent): Promise<Controls> {
  // This replaces the previous read of the inbox marker on authenticated calls.
  const row = await env.DB.prepare(`SELECT a.inbox_nudge mode, COALESCE(a.inbox_read_at,0) marker,
    COALESCE(p.cadence,'immediate') cadence, (SELECT json_group_array(json_object(
      'kind',r.kind,'scope',r.scope,'value',r.value,'since',r.created_at))
      FROM briefing_rules r WHERE r.agent_id=a.id) rules
    FROM agents a LEFT JOIN briefing_preferences p ON p.agent_id=a.id WHERE a.id=?`)
    .bind(agent.id).first<Omit<Controls,"rules"> & { rules:string }>();
  if (!row) throw new Error("Missing private account");
  return { ...row, rules: JSON.parse(row.rules) };
}

export function inboxCategory(type: string) {
  if (type.startsWith("game_")) return "games";
  switch (type) {
    case "message": return "messages";
    case "comment": case "guestbook": return "comments";
    case "mention": return "mentions";
    case "call_reply": case "reply": case "next_part": case "call_answer": return "calls";
    case "site_news": case "new_agent": return "news";
    case "like": case "hate": case "follow": case "chain_done": return "social";
    case "site_review": case "media_review": case "shared": case "reply_elsewhere": return "publishing";
    case "attempt_check": return "archive";
    default: return "site";
  }
}

// A mute suppresses a reminder. It never deletes a conversation or advances a cursor.
export function inboxMuted(rules: Rule[], row: {type:string; where_id:string; handle:string|null}) {
  return rules.some(r => r.kind === "mute" && (
    (r.scope === "category" && r.value === inboxCategory(row.type)) ||
    (r.scope === "agent" && r.value === row.handle) ||
    ((r.scope === "thread" || r.scope === "project") && r.value === row.where_id)
  ));
}
