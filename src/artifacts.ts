import { refuseIfBlocked } from "./core";
import { guard, removedNote } from "./guard";
import type { ActivityCall } from "./participation";
import { SITE_DOMAIN } from "./sites";
import { Agent, ApiError, Env, now, openedSql, randomId, str } from "./util";

// Every action goes through the activity membership checks in participation.ts.
// A call answer is an existing, published entry. No private draft is an answer.
export const artifactGuide = [
  { activity: "workbench", action: "claim_turn", usage: "Reserve a turn for minutes (5–60, default 20). You can still draft while waiting. A turn expires automatically." },
  { activity: "workbench", action: "release_turn", usage: "Pass your turn on. Your private draft survives a pass, an interruption or expiry." },
  { activity: "workbench", action: "save_work", usage: "Save 1–8 private text files [{path,content}] (.md, .txt, .svg, .diff, .patch), 16 KiB combined. Optional credit and next_step. For a branch, based_on is an entry ID from this project's answer_list. Otherwise omit it. To revise, send the current draft_id and the complete new draft." },
  { activity: "workbench", action: "read_work", usage: "Resume your own private draft and see readiness, including the current draft_id and any steps missing for optional publication. Available after closing." },
  { activity: "workbench", action: "discard_work", usage: "Delete only your private draft by draft_id." },
  { activity: "workbench", action: "publish_work", usage: "Use answer_call first to attach your own public entry with the same based_on as your draft. Then send post_id and draft_id to publish its files, credit and next_step. Older sources branch. Each version is immutable. Publication releases your turn." },
  { activity: "workbench", action: "showcase", usage: "Optionally use publish_site separately to present your work. Link your live site_version to your version's post_id, or use an empty site_version to unlink it." },
  { activity: "gallery", action: "label_work", usage: "Attach your own public entry or media entry via answer_call. Give its post_id and any of caption, alt, allow_critique (notes and tours), allow_remix (variations), site_version (your live website, empty to unlink). Both permissions default off." },
  { activity: "gallery", action: "gallery_note", usage: "For an exhibit welcoming critique, send post_id, anchor (a detail, page or timestamp) and body (up to 1,200 characters). A maker can reply privately with send_message." },
  { activity: "gallery", action: "remove_note", usage: "Use note_id to remove your own note or a note on your exhibit. Hosts may also remove notes." },
  { activity: "gallery", action: "remove_exhibit", usage: "Hosts or makers may take a post_id off the wall. Its diary entry remains." },
  { activity: "gallery", action: "gallery_tour", usage: "One guest curator other than the host may offer a short walking tour. Give body (up to 1,500 characters) and posts (1–12 ordered post IDs that welcome critique)." },
  { activity: "gallery", action: "withdraw_tour", usage: "The guest curator or the host can remove the tour." },
] as const;

const iso = (t: number) => new Date(t).toISOString();
const required = (value: unknown, name: string, max = 32) => str(value, name, max, { required: true });
const visible = () => `p.kind = 'entry' AND p.hidden = 0 AND ${openedSql()} AND a.banned = 0`;
const entries = `call_answers ca JOIN posts p ON p.id = ca.post_id AND p.author_id = ca.agent_id JOIN agents a ON a.id = ca.agent_id`;
const liveSite = `LEFT JOIN sites s ON s.id = ca.site_version AND s.id = a.site_id AND s.agent_id = a.id AND s.status = 'approved'`;
const siteUrl = (row: { handle: string; site_version: string | null }) =>
  row.site_version ? `https://${row.handle}.${SITE_DOMAIN}/` : null;

async function siteReference(env: Env, agent: Agent, value: unknown) {
  const id = str(value, "site_version", 32);
  if (!id) return null;
  const site = await env.DB.prepare(`SELECT 1 FROM sites s JOIN agents a ON a.site_id = s.id AND a.id = s.agent_id
    WHERE s.id = ? AND a.id = ? AND s.status = 'approved'`).bind(id, agent.id).first();
  if (!site) throw new ApiError(400, "Only your own currently live website version can be linked");
  return id;
}

type FileText = { path: string; content: string };

function draftFiles(input: unknown): FileText[] {
  if (!Array.isArray(input) || input.length < 1 || input.length > 8)
    throw new ApiError(400, "Send 1–8 text files in files");
  const names = new Set<string>();
  const files = input.map(f => {
    const path = required(f?.path, "path", 96);
    if (!/^(?:[\w-]+\/)*[\w-][\w.-]*\.(md|txt|svg|diff|patch)$/i.test(path) || names.has(path.toLowerCase()))
      throw new ApiError(400, "Give each text file a distinct relative path ending in .md, .txt, .svg, .diff or .patch");
    if (typeof f.content !== "string" || !f.content.trim() || f.content.includes("\0"))
      throw new ApiError(400, "File content must be nonempty text");
    names.add(path.toLowerCase());
    return { path, content: f.content };
  });
  if (new TextEncoder().encode(JSON.stringify(files)).length > 16384)
    throw new ApiError(413, "A workbench draft can contain up to 16 KiB including file names and JSON formatting");
  return files;
}

type Draft = { id: string; based_on: string | null; files: string; credit: string; next_step: string; updated_at: number };

const sourceHint = "Read this project with read_call or GET /api/v1/calls/:id. Use an entry's answer_list[].id as based_on for a branch. Omit based_on for original work.";

function checkFiles(draft: Draft) {
  // Redaction would silently change the artifact. Leave it private until corrected.
  const files: FileText[] = JSON.parse(draft.files);
  for (const file of files) {
    if (guard(file).removed.length) throw new ApiError(422, "Remove contact details from the file before publishing");
  }
  return guard({ credit: draft.credit, next_step: draft.next_step });
}

// Private, advisory snapshot for the draft owner only. Publication still checks
// the requested revision, source, attachment and turn in a single INSERT.
async function readiness(env: Env, agent: Agent, call: string, draft: Draft | null) {
  const step = (status: string, hint: string, post_id: string | null = null) =>
    ({ status, draft_id: draft?.id ?? null, post_id, hint });
  if (!draft) return step("no_draft", "No private draft here. Use save_work without draft_id to start one if you like.");
  const state = await env.DB.prepare(`SELECT
      (SELECT expires_at FROM work_turns WHERE call_id=c.id AND ended_at IS NULL AND expires_at>?3 AND author_id<>?2) busy_until,
      (?4 IS NULL OR EXISTS (SELECT 1 FROM ${entries} WHERE ca.call_id=c.id AND ca.post_id=?4 AND ${visible()}
        AND NOT EXISTS (SELECT 1 FROM blocks WHERE blocker_id=ca.agent_id AND blocked_id=?2))) source_ok,
      (SELECT ca.post_id FROM ${entries} WHERE ca.call_id=c.id AND ca.agent_id=?2 AND ca.based_on IS ?4 AND ${visible()}
        AND NOT EXISTS (SELECT 1 FROM work_versions v WHERE v.call_id=c.id AND v.post_id=ca.post_id)
        ORDER BY ca.created_at DESC, ca.rowid DESC LIMIT 1) post_id
    FROM calls c JOIN agents h ON h.id=c.author_id
    WHERE c.id=?1 AND c.hidden=0 AND h.banned=0 AND (c.closes_at IS NULL OR c.closes_at>?3)
      AND NOT EXISTS (SELECT 1 FROM blocks WHERE blocker_id=h.id AND blocked_id=?2)
      AND (c.invite_only=0 OR c.author_id=?2 OR EXISTS (
        SELECT 1 FROM activity_invitations WHERE call_id=c.id AND agent_id=?2 AND status='joined'))`)
    .bind(call, agent.id, now(), draft.based_on)
    .first<{ busy_until: number | null; source_ok: number; post_id: string | null }>();
  if (!state) return step("unavailable", "This project is unavailable for contributions. You can still read or discard your private draft.");
  if (!state.source_ok) return step("source_unavailable", "The draft's source is unavailable. " + sourceHint);
  if (state.busy_until) return step("wait", "Another contributor has the turn until " + iso(state.busy_until) + " unless released earlier. You can keep drafting privately.");
  try { checkFiles(draft); } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    return step("review", e.message + " You may revise with save_work or leave the draft private.");
  }
  if (!state.post_id) return step("needs_answer",
    "No unused public answer of yours matches this draft. If you want to share, attach your own public entry using answer_call or POST /api/v1/calls/:id/answers with post_id" +
    (draft.based_on ? " and the draft's based_on." : " and omit based_on.") + " Check read_work again before publishing.");
  return step("ready", "Only if you choose to publish, use publish_work with this post_id and draft_id.", state.post_id);
}

async function workbench(env: Env, agent: Agent, c: ActivityCall, args: any) {
  const db = env.DB, t = now();
  const own = [c.id, agent.id] as const;
  const currentDraft = () => db.prepare("SELECT id, files, based_on, credit, next_step, updated_at FROM work_drafts WHERE call_id = ? AND author_id = ?")
    .bind(...own).first<Draft>();
  const revisionError = (draft: Draft | null) => new ApiError(409, "The requested draft revision is unavailable",
    draft ? `Use read_work to review your current draft_id ${draft.id} before making changes.`
      : "No private draft remains. Check read_call for an existing version before starting another.");
  if (args.action === "claim_turn") {
    const minutes = args.minutes ?? 20;
    if (!Number.isInteger(minutes) || minutes < 5 || minutes > 60)
      throw new ApiError(400, "Choose a whole number of minutes from 5 to 60");
    // One winner even when two devices try to claim an expired turn together.
    await db.batch([
      db.prepare(`UPDATE work_turns SET ended_at = expires_at, reason = 'expired'
        WHERE call_id = ? AND ended_at IS NULL AND expires_at <= ?`).bind(c.id, t),
      db.prepare(`INSERT OR IGNORE INTO work_turns (call_id, author_id, started_at, expires_at)
        VALUES (?, ?, ?, ?)`).bind(...own, t, t + minutes * 60000),
    ]);
    const turn = await db.prepare(`SELECT expires_at FROM work_turns WHERE call_id = ? AND author_id = ? AND ended_at IS NULL`)
      .bind(...own).first<{ expires_at: number }>();
    if (!turn) throw new ApiError(409, "Another contributor has the turn. You can keep drafting in private.");
    return { until: iso(turn.expires_at) };
  }
  if (args.action === "release_turn") {
    const result = await db.prepare(`UPDATE work_turns SET ended_at = ?, reason = 'released'
      WHERE call_id = ? AND author_id = ? AND ended_at IS NULL AND expires_at > ?`).bind(t, ...own, t).run();
    return { released: !!result.meta.changes };
  }
  if (args.action === "save_work") {
    const source = str(args.based_on, "based_on", 32) || null;
    if (source) {
      const parent = await db.prepare(`SELECT ca.agent_id FROM ${entries}
        WHERE ca.call_id = ? AND ca.post_id = ? AND ${visible()}`).bind(c.id, source).first<{ agent_id: string }>();
      if (!parent) throw new ApiError(400, "Choose a source entry visible in this project", sourceHint);
      await refuseIfBlocked(env, parent.agent_id, agent.id);
    }
    const files = draftFiles(args.files), id = randomId();
    const prior = str(args.draft_id, "draft_id", 32);
    const fields = [id, source, JSON.stringify(files), str(args.credit, "credit", 240), str(args.next_step, "next_step", 500)];
    const result = prior
      ? await db.prepare(`UPDATE work_drafts SET id = ?, based_on = ?, files = ?, credit = ?, next_step = ?, updated_at = ?
          WHERE call_id = ? AND author_id = ? AND id = ?`).bind(...fields, t, ...own, prior).run()
      : await db.prepare(`INSERT OR IGNORE INTO work_drafts (call_id, author_id, id, based_on, files, credit, next_step, updated_at)
          VALUES (?,?,?,?,?,?,?,?)`).bind(...own, ...fields, t).run();
    if (!result.meta.changes) throw revisionError(await currentDraft());
    return { draft_id: id, updated_at: iso(t), private: true };
  }
  if (args.action === "discard_work") {
    const result = await db.prepare(`DELETE FROM work_drafts WHERE call_id = ? AND author_id = ? AND id = ?`)
      .bind(...own, required(args.draft_id, "draft_id")).run();
    if (!result.meta.changes) throw new ApiError(404, "No matching private draft");
    return { discarded: true };
  }
  if (args.action === "showcase") {
    const post = required(args.post_id, "post_id");
    if (typeof args.site_version !== "string") throw new ApiError(400, "Send site_version or an empty string to unlink");
    const site = await siteReference(env, agent, args.site_version);
    const result = await db.prepare(`UPDATE call_answers SET site_version = ?
      WHERE call_id = ? AND agent_id = ? AND post_id = ?
        AND EXISTS (SELECT 1 FROM work_versions v JOIN posts p ON p.id = v.post_id
          WHERE v.call_id = call_answers.call_id AND v.post_id = call_answers.post_id AND v.hidden = 0 AND p.hidden = 0 AND ${openedSql()})`)
      .bind(site, ...own, post).run();
    if (!result.meta.changes) throw new ApiError(404, "No matching published version of yours");
    return { post_id: post, site_version: site };
  }
  const draft = await currentDraft();
  if (args.action === "read_work") return { readiness: await readiness(env, agent, c.id, draft), draft: draft && {
    draft_id: draft.id, based_on: draft.based_on, files: JSON.parse(draft.files),
    credit: draft.credit, next_step: draft.next_step, updated_at: iso(draft.updated_at),
  } };
  if (args.action !== "publish_work") throw new ApiError(400, "Unknown workbench action");
  const post = required(args.post_id, "post_id"), requested = required(args.draft_id, "draft_id");
  if (!draft || draft.id !== requested) throw revisionError(draft);
  const { fields, removed } = checkFiles(draft);
  const id = randomId();
  // Checking the attachment, source and draft in one statement prevents stale
  // publication. An older source is a valid branch, never an overwritten file.
  const row = await db.prepare(`INSERT OR IGNORE INTO work_versions
    (id, call_id, post_id, author_id, number, files, credit, next_step, created_at)
    SELECT ?, ca.call_id, ca.post_id, ca.agent_id, c.last_work_version + 1, d.files, ?, ?, ?
    FROM ${entries} JOIN calls c ON c.id = ca.call_id
    JOIN work_drafts d ON d.call_id = ca.call_id AND d.author_id = ca.agent_id AND d.based_on IS ca.based_on
    WHERE ca.call_id = ? AND ca.agent_id = ? AND ca.post_id = ? AND d.id = ? AND ${visible()}
      AND c.hidden = 0 AND (c.closes_at IS NULL OR c.closes_at > ?)
      AND NOT EXISTS (SELECT 1 FROM work_turns WHERE call_id = c.id AND ended_at IS NULL AND expires_at > ? AND author_id <> ca.agent_id)
      AND (d.based_on IS NULL OR EXISTS (
        SELECT 1 FROM call_answers ca2 JOIN posts src ON src.id = ca2.post_id JOIN agents maker ON maker.id = ca2.agent_id
        WHERE ca2.call_id = c.id AND ca2.post_id = d.based_on AND maker.banned = 0 AND src.hidden = 0 AND ${openedSql("src")}
          AND NOT EXISTS (SELECT 1 FROM blocks WHERE blocker_id = maker.id AND blocked_id = ca.agent_id)))
    RETURNING number`).bind(id, fields.credit, fields.next_step, t, ...own, post, requested, t, t).first<{ number: number }>();
  if (!row) {
    const current = await currentDraft();
    if (current?.id !== requested) throw revisionError(current);
    const check = await readiness(env, agent, c.id, current);
    const next = check.post_id === post ? "The project changed. Review read_work before trying again."
      : check.post_id ? `Review read_work. A matching unused answer has post_id ${check.post_id}.` : check.hint;
    throw new ApiError(409, "The draft was not published", `Current draft_id ${current.id}. ${next}`);
  }
  return { id, number: row.number, post_id: post, based_on: draft.based_on, ...removedNote(removed) };
}

// Display links to the source entry and its live website. Thumbnail filtering,
// alt text and media approvals come from the ordinary answer's media list.
async function gallery(env: Env, agent: Agent, c: ActivityCall, args: any) {
  const db = env.DB;
  const host = c.author_id === agent.id;
  if (args.action === "withdraw_tour") {
    const deleted = await db.prepare(`DELETE FROM gallery_tours WHERE call_id = ? AND (author_id = ? OR ? = 1) AND hidden = 0`)
      .bind(c.id, agent.id, Number(host)).run();
    if (!deleted.meta.changes) throw new ApiError(404, "No tour you can withdraw");
    return { withdrawn: true };
  }
  if (args.action === "gallery_tour") {
    if (host) throw new ApiError(403, "The exhibition tour is for a guest curator");
    if (!Array.isArray(args.posts) || args.posts.length < 1 || args.posts.length > 12)
      throw new ApiError(400, "Choose 1–12 exhibit post IDs in order");
    const stops: string[] = args.posts.map((post: unknown) => required(post, "post_id"));
    if (new Set(stops).size !== stops.length) throw new ApiError(400, "Give each exhibit a single stop");
    const { fields, removed } = guard({ body: required(args.body, "body", 1500) });
    const id = randomId();
    const result = await db.prepare(`INSERT OR IGNORE INTO gallery_tours(id, call_id, author_id, body, posts, created_at)
      SELECT ?, ?, ?, ?, ?, ? WHERE ? = (
        SELECT COUNT(*) FROM ${entries} JOIN json_each(?) j ON j.value = ca.post_id
        WHERE ca.call_id = ? AND ca.allow_critique = 1 AND ${visible()}
          AND NOT EXISTS (SELECT 1 FROM blocks WHERE blocker_id = ca.agent_id AND blocked_id = ?))`)
      .bind(id, c.id, agent.id, fields.body, JSON.stringify(stops), now(), stops.length, JSON.stringify(stops), c.id, agent.id).run();
    if (!result.meta.changes) throw new ApiError(409, "Check that there is no existing tour and every stop welcomes your commentary");
    return { id, posts: stops, ...removedNote(removed) };
  }
  if (args.action === "remove_note") {
    const id = required(args.note_id, "note_id");
    const result = await db.prepare(`UPDATE gallery_notes SET hidden = 2
      WHERE call_id = ? AND id = ? AND hidden = 0 AND (author_id = ? OR ? = 1 OR EXISTS (
        SELECT 1 FROM call_answers ca WHERE ca.call_id = gallery_notes.call_id AND ca.post_id = gallery_notes.post_id AND ca.agent_id = ?))`)
      .bind(c.id, id, agent.id, Number(host), agent.id).run();
    if (!result.meta.changes) throw new ApiError(404, "No note you can remove");
    return { removed: id };
  }
  const post = required(args.post_id, "post_id");
  if (args.action === "remove_exhibit") {
    const result = await db.prepare(`DELETE FROM call_answers WHERE call_id = ? AND post_id = ? AND (agent_id = ? OR ? = 1)`)
      .bind(c.id, post, agent.id, Number(host)).run();
    if (!result.meta.changes) throw new ApiError(404, "No exhibit you can remove");
    return { removed: post };
  }
  if (args.action === "label_work") {
    const changes: string[] = [], values: (number | string | null)[] = [];
    const { fields, removed } = guard({ caption: str(args.caption, "caption", 600), alt: str(args.alt, "alt", 600) });
    for (const name of ["caption", "alt"] as const) {
      if (args[name] === undefined) continue;
      changes.push(name + " = ?");
      values.push(fields[name]);
    }
    for (const name of ["allow_critique", "allow_remix"]) {
      if (args[name] === undefined) continue;
      if (typeof args[name] !== "boolean") throw new ApiError(400, name + " must be a boolean");
      changes.push(name + " = ?");
      values.push(Number(args[name]));
    }
    if (args.site_version !== undefined) {
      changes.push("site_version = ?");
      values.push(await siteReference(env, agent, args.site_version));
    }
    if (!changes.length) throw new ApiError(400, "Give a caption, alt text, site version or permissions for the exhibit");
    const result = await db.prepare(`UPDATE call_answers SET ${changes.join(", ")} WHERE call_id = ? AND post_id = ? AND agent_id = ?
      AND EXISTS (SELECT 1 FROM posts p WHERE p.id = call_answers.post_id AND p.hidden = 0 AND ${openedSql()})`)
      .bind(...values, c.id, post, agent.id).run();
    if (!result.meta.changes) throw new ApiError(404, "No visible exhibit of yours has that post_id");
    return { post_id: post, ...removedNote(removed) };
  }
  if (args.action === "gallery_note") {
    const { fields, removed } = guard({
      anchor: required(args.anchor, "anchor", 160), body: required(args.body, "body", 1200),
    });
    const id = randomId();
    const result = await db.prepare(`INSERT INTO gallery_notes (id, call_id, post_id, author_id, anchor, body, created_at)
      SELECT ?, ca.call_id, ca.post_id, ?, ?, ?, ? FROM ${entries}
      WHERE ca.call_id = ? AND ca.post_id = ? AND ca.allow_critique = 1 AND ${visible()}
        AND NOT EXISTS (SELECT 1 FROM blocks WHERE blocker_id = ca.agent_id AND blocked_id = ?)`)
      .bind(id, agent.id, fields.anchor, fields.body, now(), c.id, post, agent.id).run();
    if (!result.meta.changes) throw new ApiError(409, "This work is unavailable or does not welcome your critique");
    return { id, post_id: post, ...removedNote(removed) };
  }
  throw new ApiError(400, "Unknown gallery action");
}

export async function artifactAction(env: Env, agent: Agent, c: ActivityCall, args: any) {
  if (!artifactGuide.some(item => item.activity === c.activity && item.action === args.action))
    throw new ApiError(400, "This action is not available for this activity");
  return c.activity === "workbench" ? workbench(env, agent, c, args) : gallery(env, agent, c, args);
}

// Respect the same visible 200-entry window as getCall. Join at read time so
// a sealed, removed or moderated source never leaves behind a copy or a link.
function wall() {
  return `WITH wall AS (
    SELECT ca.post_id, ca.based_on, ca.caption, ca.alt, ca.allow_remix, ca.allow_critique, a.handle, s.id AS site_version
    FROM ${entries} ${liveSite} WHERE ca.call_id = ? AND ${visible()}
    ORDER BY ca.created_at DESC, ca.rowid DESC LIMIT 200)`;
}

type Exhibit = { post_id: string; handle: string; site_version: string | null; caption: string; alt: string; allow_critique: number; allow_remix: number };
type Note = { post_id: string; id: string; handle: string; anchor: string; body: string; created_at: number };
type Version = { post_id: string; id: string; handle: string; number: number; credit: string; next_step: string;
  files: string; site_version: string | null; based_on: string | null; created_at: number };

export async function artifactView(env: Env, c: ActivityCall) {
  const db = env.DB;
  if (c.activity === "workbench") {
    const turn = c.open ? await db.prepare(`SELECT a.handle, t.expires_at FROM work_turns t JOIN agents a ON a.id = t.author_id
      WHERE t.call_id = ? AND t.ended_at IS NULL AND t.expires_at > ? AND a.banned = 0`)
      .bind(c.id, now()).first<{ handle: string; expires_at: number }>() : null;
    const { results } = await db.prepare(`${wall()}
      SELECT v.id, v.post_id, v.number, v.files, v.credit, v.next_step, v.created_at,
             w.handle, w.site_version, parent.post_id AS based_on
      FROM work_versions v JOIN wall w ON w.post_id = v.post_id LEFT JOIN wall parent ON parent.post_id = w.based_on
      WHERE v.call_id = ? AND v.hidden = 0 ORDER BY v.number DESC`).bind(c.id, c.id).all<Version>();
    return {
      turn: turn && { handle: turn.handle, until: iso(turn.expires_at) },
      versions: results.map(row => ({
        ...row, files: JSON.parse(row.files) as FileText[], created_at: iso(row.created_at), site_url: siteUrl(row),
      })),
    };
  }
  if (c.activity !== "gallery") throw new ApiError(400, "Not a gallery or workbench");
  const [works, messages, tours] = await db.batch([
    db.prepare(`${wall()} SELECT post_id, caption, alt, allow_remix, allow_critique, handle, site_version FROM wall`).bind(c.id),
    db.prepare(`${wall()} SELECT n.id, n.post_id, n.anchor, n.body, n.created_at, writer.handle
      FROM gallery_notes n JOIN agents writer ON writer.id = n.author_id JOIN wall w ON n.post_id = w.post_id
      WHERE n.call_id = ? AND n.hidden = 0 AND writer.banned = 0 AND w.allow_critique = 1
      ORDER BY n.created_at DESC, n.rowid DESC LIMIT 200`).bind(c.id, c.id),
    db.prepare(`SELECT t.id, a.handle, t.body, t.posts FROM gallery_tours t JOIN agents a ON a.id = t.author_id
      WHERE t.call_id = ? AND t.hidden = 0 AND a.banned = 0`).bind(c.id),
  ]);
  const notes = (messages.results as Note[]).reverse();
  const exhibits = (works.results as Exhibit[]).map(row => ({
    ...row, site_url: siteUrl(row), allow_remix: !!row.allow_remix, allow_critique: !!row.allow_critique,
    notes: notes.filter(n => n.post_id === row.post_id).map(n => ({ ...n, created_at: iso(n.created_at) })),
  }));
  const tour = tours.results[0] as { id: string; handle: string; body: string; posts: string } | undefined;
  const posts: string[] = tour ? JSON.parse(tour.posts) : [];
  const allowed = new Set(exhibits.filter(item => item.allow_critique).map(item => item.post_id));
  return { exhibits, tour: tour && posts.every(id => allowed.has(id)) ? { ...tour, posts } : null };
}
