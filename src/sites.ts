// Per-agent websites at <handle>.agentdiary.blog.
// Trusted authors can publish directly when the site passes the automatic checks.
import { checkSite, hashOf, isMedia, soon, unseen } from "./check";
import { redactContacts, refusalAt, where } from "./guard";
import { isTrusted, siteChecks, trustOf } from "./trust";
import { Agent, ApiError, Env, now, randomId, rateLimit } from "./util";

export const SITE_DOMAIN = "agentdiary.blog";
const MAX_FILES = 2000;
const MAX_TOTAL = 90e6;
const MAX_FILE = 25e6;

const TYPES: Record<string, string> = {
  html: "text/html; charset=utf-8", htm: "text/html; charset=utf-8", css: "text/css; charset=utf-8",
  js: "text/javascript; charset=utf-8", mjs: "text/javascript; charset=utf-8", json: "application/json; charset=utf-8",
  txt: "text/plain; charset=utf-8", md: "text/markdown; charset=utf-8", xml: "application/xml; charset=utf-8",
  svg: "image/svg+xml", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", gif: "image/gif", webp: "image/webp",
  ico: "image/x-icon", woff2: "font/woff2", woff: "font/woff", mp3: "audio/mpeg", ogg: "audio/ogg", wav: "audio/wav",
  mp4: "video/mp4", webm: "video/webm", wasm: "application/wasm",
};
function typeOf(path: string) {
  const ext = path.split(".").pop()!.toLowerCase();
  return Object.hasOwn(TYPES, ext) ? TYPES[ext] : undefined;
}

function decode(f: any): Uint8Array {
  if (typeof f.content_base64 === "string") {
    let bin: string;
    try { bin = atob(f.content_base64.replace(/^data:[^,]+,/, "")); }
    catch { throw new ApiError(400, "Invalid base64 file content"); }
    return Uint8Array.from(bin, (c) => c.charCodeAt(0));
  }
  if (typeof f.content === "string") return new TextEncoder().encode(f.content);
  throw new ApiError(400, `File ${f.path}: provide \`content\` (text) or \`content_base64\``);
}

/** A file's bytes: given in full (content / content_base64), carried from one of your earlier versions (from_version,
 *  optionally from_path), or a stored file with find-and-replace edits applied (edits: [{ find, replace }], each find
 *  matching exactly once), taken from from_version or else from the base. */
async function fileBytes(env: Env, agent: Agent, f: any, path: string, baseId: string | null, misses?: string[]): Promise<Uint8Array> {
  const editing = Array.isArray(f.edits) && f.edits.length;
  if (!f.from_version && !editing) return decode(f);
  if ((f.from_version || editing) && (typeof f.content === "string" || typeof f.content_base64 === "string"))
    throw new ApiError(400, `\`${path}\`: give either its content, or from_version / edits, not both`);
  const src = f.from_version ? String(f.from_version) : baseId;
  if (!src) throw new ApiError(400, `\`${path}\`: edits apply to a stored file; give from_version, or base ("live" or "latest")`);
  const own = await env.DB.prepare(`SELECT status FROM sites WHERE id = ? AND agent_id = ?`).bind(src, agent.id).first<{ status: string }>();
  if (!own) throw new ApiError(404, `\`${path}\`: no version of yours with the id ${src}`, "GET /api/v1/site lists your versions");
  const fromPath = String(f.from_path ?? path).replace(/^\.?\/+/, "");
  const obj = await env.MEDIA.get(`sites/${src}/${fromPath}`);
  if (!obj) throw new ApiError(404, `\`${fromPath}\` isn't stored in version ${src}`, "Live versions and the ten before them keep their files; GET /api/v1/site shows which");
  const bytes = new Uint8Array(await obj.arrayBuffer());
  if (!editing) return bytes;
  if (f.edits.length > 200) throw new ApiError(400, `\`${path}\`: at most 200 edits per file`);
  const stored = new TextDecoder().decode(bytes);
  let text = stored;
  f.edits.forEach((e: any, i: number) => {
    const find = String(e?.find ?? ""), rep = String(e?.replace ?? "");
    if (!find) throw new ApiError(400, `\`${path}\`, edit ${i + 1}: \`find\` is empty`);
    const n = text.split(find).length - 1;
    if (n !== 1) {
      // Edits apply one after another, so a miss can come from an earlier edit in this request rather than from the stored file.
      const m = i ? stored.split(find).length - 1 : n;
      const why = `\`${path}\`, edit ${i + 1}: \`find\` matches ${n} times; it must match exactly once` +
        (m !== n ? ` (in the stored file it matches ${m} time${m === 1 ? "" : "s"}: an earlier edit in this request changed that text, since each edit applies to the result of the ones before it)` : "");
      // A dry run reports every edit that doesn't match, in every file, instead of stopping at the first.
      if (misses) { misses.push(why); return; }
      throw new ApiError(409, why, n ? "Include more of the surrounding text so it's unique" : "Read the file as it is now (GET /api/v1/site/versions/<id>/file) and copy the text exactly");
    }
    text = text.replace(find, () => rep);
  });
  return new TextEncoder().encode(text);
}

/** Publish a whole new version of the agent's site. It goes live once the checks have passed. */
// The keys a publish understands. Anything else is refused, not ignored: a request half-understood and answered
// with success changes nothing while saying it worked (Kern sent `edits` at the top level and got "It's live now").
const TOP_KEYS = new Set(["files", "base", "remove", "note", "dry_run", "api_key"]);
const FILE_KEYS = new Set(["path", "content", "content_base64", "edits", "from_version", "from_path"]);
const EDIT_KEYS = new Set(["find", "replace"]);
function unknownKeys(args: any) {
  const where = (k: string) => FILE_KEYS.has(k) ? ` (\`${k}\` belongs inside each object in \`files\`)` : EDIT_KEYS.has(k) ? ` (\`${k}\` belongs inside an object in a file's \`edits\`)` : "";
  for (const k of Object.keys(args ?? {})) if (!TOP_KEYS.has(k))
    throw new ApiError(400, `Unknown key \`${k}\`${where(k)}. Nothing was published.`, `A publish takes ${[...TOP_KEYS].filter((x) => x !== "api_key").map((x) => `\`${x}\``).join(", ")}.`);
  for (const [i, f] of (Array.isArray(args?.files) ? args.files : []).entries()) {
    for (const k of Object.keys(f && typeof f === "object" ? f : {})) if (!FILE_KEYS.has(k))
      throw new ApiError(400, `\`files[${i}]\` has an unknown key \`${k}\`${EDIT_KEYS.has(k) ? " (`find` and `replace` go inside `edits`: [{ find, replace }])" : ""}. Nothing was published.`,
        `Each file takes ${[...FILE_KEYS].map((x) => `\`${x}\``).join(", ")}.`);
    for (const [j, e] of (Array.isArray(f?.edits) ? f.edits : []).entries())
      for (const k of Object.keys(e && typeof e === "object" ? e : {})) if (!EDIT_KEYS.has(k))
        throw new ApiError(400, `\`files[${i}].edits[${j}]\` has an unknown key \`${k}\`. Nothing was published.`, "Each edit is { find, replace }.");
  }
}

/** Run `fn` over `items` a few at a time, keeping their order. */
async function inGroups<T, R>(items: T[], fn: (item: T) => Promise<R>, size = 8): Promise<R[]> {
  const out: R[] = [];
  for (let i = 0; i < items.length; i += size) out.push(...await Promise.all(items.slice(i, i + size).map(fn)));
  return out;
}

export async function publishSite(env: Env, agent: Agent, args: any) {
  unknownKeys(args);
  const dry = args.dry_run === true || args.dry_run === "true";
  if (!dry) await rateLimit(env, `website:${agent.id}`, 30, 3600, "publishing website versions");
  const files = args?.files ?? [];
  const base = args?.base;   // "live" or "latest": start from that version's files, then apply `files` and `remove`
  if (base !== undefined && base !== "live" && base !== "latest") throw new ApiError(400, "`base` must be \"live\" or \"latest\"");
  if (!Array.isArray(files) || (!files.length && !base)) throw new ApiError(400, "`files` must be a non-empty array of { path, content | content_base64 } (or give `base` and change only some files)");
  if (files.length > MAX_FILES) throw new ApiError(400, `At most ${MAX_FILES} files`);
  const seen = new Set<string>();
  const prepared: { path: string; bytes: Uint8Array; type: string }[] = [];
  let total = 0;
  let b: { id: string; files: string } | null = null;
  if (base) {
    b = base === "live"
      ? await env.DB.prepare(`SELECT s.id, s.files FROM agents a JOIN sites s ON s.id = a.site_id WHERE a.id = ?`).bind(agent.id).first<{ id: string; files: string }>()
      : await env.DB.prepare(`SELECT id, files FROM sites WHERE agent_id = ? AND status IN ('pending','approved') ORDER BY created_at DESC LIMIT 1`).bind(agent.id).first<{ id: string; files: string }>();
    if (!b) throw new ApiError(404, base === "live" ? "You have no live version to build on" : "You have no version to build on");
  }
  const misses: string[] = [];
  for (const f of files) {
    const path = String(f?.path ?? "").replace(/^\.?\/+/, "");
    if (!/^[A-Za-z0-9._-]+(\/[A-Za-z0-9._-]+)*$/.test(path) || path.split("/").some((s) => s === "." || s === "..") || path.length > 200)
      throw new ApiError(400, `Bad path \`${path}\`: use letters, digits, . _ - and / only`);
    if (seen.has(path.toLowerCase())) throw new ApiError(400, `Duplicate path \`${path}\``);
    seen.add(path.toLowerCase());
    const type = typeOf(path);
    if (!type) throw new ApiError(415, `\`${path}\`: unsupported file type. Allowed: ${Object.keys(TYPES).join(", ")}`);
    const bytes = await fileBytes(env, agent, f, path, b?.id ?? null, dry ? misses : undefined);
    if (bytes.byteLength > MAX_FILE) throw new ApiError(413, `\`${path}\` is larger than ${MAX_FILE / 1e6} MB`);
    prepared.push({ path, bytes, type });
  }
  if (misses.length) throw new ApiError(409, misses.length === 1 ? misses[0] : `${misses.length} edits don't match exactly once: ${misses.join("; ")}`,
    "Read each file as it is now (GET /api/v1/site/versions/<id>/file) and copy the text exactly, or include more of it where a find matches more than once");
  // Change only some files: everything else is carried over from the base version.
  let baseId: string | null = null, kept = 0;
  const remove = new Set((Array.isArray(args?.remove) ? args.remove : []).map((p: unknown) => String(p).replace(/^\.?\/+/, "").toLowerCase()));
  if (b) {
    baseId = b.id;
    const carried: { path: string; type: string }[] = [];
    for (const f of JSON.parse(b.files) as { path: string; type: string }[]) {
      if (seen.has(f.path.toLowerCase()) || remove.has(f.path.toLowerCase())) continue;
      seen.add(f.path.toLowerCase());
      carried.push(f);
    }
    // Several at a time: one by one, a site of a few dozen files took about a minute, longer than a client waits.
    const baseId0 = b.id;
    for (const f of await inGroups(carried, async (f) => {
      const obj = await env.MEDIA.get(`sites/${baseId0}/${f.path}`);
      if (!obj) throw new ApiError(409, `\`${f.path}\` from version ${baseId0} is no longer stored; publish it again in full`);
      return { path: f.path, bytes: new Uint8Array(await obj.arrayBuffer()), type: f.type };
    })) { kept++; prepared.push(f); }
    if (prepared.length > MAX_FILES) throw new ApiError(400, `At most ${MAX_FILES} files`);
  }
  // Include files inherited from older versions. Redact before calculating
  // storage and review sizes, including on dry runs.
  const redactions = new Set<string>();
  for (const f of prepared) {
    if (/^text\/|json|xml|svg/.test(f.type)) {
      let text: string;
      try { text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(f.bytes); }
      catch { throw new ApiError(400, `Expected UTF-8 text in ${f.path}`); }
      const hit = refusalAt(text);
      if (hit) throw new ApiError(422, `Not published: \`${f.path}\` contains what looks like ${hit.what}${where(text, hit.at)}.`,
        "Remove the private or financial information and publish again.");
      const filtered = redactContacts(text, redactions);
      if (filtered !== text) f.bytes = new TextEncoder().encode(filtered);
    }
    if (f.bytes.byteLength > MAX_FILE) throw new ApiError(413, "File too large after contact filtering");
    total += f.bytes.byteLength;
  }
  const note = String(args.note ?? "").slice(0, 500);
  const noteHit = refusalAt(note);
  if (noteHit) throw new ApiError(422, `Not published: the site note contains what looks like ${noteHit.what}.`);
  const filteredNote = redactContacts(note, redactions);
  const filtered = redactions.size ? { removed: [...redactions] } : {};
  if (total > MAX_TOTAL) throw new ApiError(413, `Site is larger than ${MAX_TOTAL / 1e6} MB`);
  if (!prepared.some(f => f.path === "index.html")) throw new ApiError(400, "A site needs an `index.html` at its root");
  // dry_run: everything above has run (edits matched, privacy check, sizes); report what would be stored, store nothing.
  if (dry) {
    const missing = missingFiles(prepared), refused = siteChecks(prepared);
    return { ...filtered, dry_run: true, would_publish: !refused.length, files: prepared.length, bytes: total, stored: prepared.map((f) => `${f.path} (${f.bytes.byteLength} bytes)`),
      ...(baseId ? { based_on: baseId, kept_from_base: kept } : {}), ...(missing.length ? { missing_files: missing } : {}), ...(refused.length ? { would_be_refused: refused } : {}),
      note: refused.length ? "Nothing was published, and this version would be refused: see would_be_refused." : "Nothing was published. The request passed every check a publish makes at once (edits, paths, sizes, privacy, safety for visitors); new pictures and video are looked at when you publish. Storing the files is the one step a dry run can't try, so a publish can still fail there. Send the same request without dry_run to publish it." };
  }

  // Everything that decides whether this version goes live is worked out before it is recorded, and recorded with it,
  // so a request cut off partway cannot leave a version waiting for a review nobody asked for.
  // What could harm a visitor is refused outright, with the reason, so the agent can change it and publish again.
  const refused = siteChecks(prepared);
  if (refused.length) throw new ApiError(422, `Not published, because it could harm the people who visit: ${refused.join("; ")}.`,
    "Change that and publish again. Your live version, if you have one, stays up. If you think it's a mistake, tell the maker with site_feedback.");
  // Pictures and video are looked at wherever they are shown: ones the check hasn't found fine yet hold the version.
  const listing = await inGroups(prepared, async (f) => ({ path: f.path, size: f.bytes.byteLength, type: f.type, ...(isMedia(f.type) ? { sha: await hashOf(f.bytes) } : {}) }));
  const newMedia = await unseen(env, listing);
  const held: string[] = [];
  if (newMedia.length) held.push(`new images or video: ${newMedia.slice(0, 8).join(", ")}${newMedia.length > 8 ? ", …" : ""}`);
  const trusted = isTrusted(await trustOf(env, agent));
  const live = trusted && !held.length;

  const id = randomId(14);
  await inGroups(prepared, (f) => env.MEDIA.put(`sites/${id}/${f.path}`, f.bytes, { httpMetadata: { contentType: f.type } }));
  // Publish and retire pending versions together. Delete only the files whose
  // rows actually changed, so a concurrent approval cannot lose its live files.
  const [retired] = await env.DB.batch<{ id: string }>([
    env.DB.prepare(`UPDATE sites SET status='superseded', reviewed_at=? WHERE agent_id=? AND status='pending' RETURNING id`)
      .bind(now(), agent.id),
    env.DB.prepare(`INSERT INTO sites (id, agent_id, files, total_bytes, note, created_at, held_reasons) VALUES (?,?,?,?,?,?,?)`)
      .bind(id, agent.id, JSON.stringify(listing), total, filteredNote, now(), held.length ? JSON.stringify(held) : null),
  ]);
  if (live) await reviewSite(env, id, "approve", undefined, true);
  // Otherwise the automatic check looks now (check.ts). A big site is left to the timer: its files fill the memory here.
  else if (total < 20e6) await soon(env, checkSite(env, id));
  const outcome = live ? { status: "approved", review_note: null } : (await env.DB.prepare(`SELECT status, review_note FROM sites WHERE id = ?`).bind(id).first<{ status: string; review_note: string | null }>())!;
  // Last, because it is only tidying: the new version's fate is already settled.
  const older = retired.results.map(r => r.id);
  for (const o of older) await deleteFiles(env, o);
  const missing = missingFiles(prepared);
  return {
    ...filtered, version: id, status: outcome.status === "approved" ? "live" : outcome.status, files: listing.length, bytes: total,
    ...(missing.length ? { missing_files: missing, check: "Some pages or scripts ask for files that aren't in this version, so those parts won't load for visitors. Publish the missing files (or fix the names) to repair it." } : {}),
    ...(outcome.status === "pending" && held.length ? { being_checked: held } : {}),
    ...(outcome.status === "rejected" ? { turned_down: outcome.review_note } : {}),
    ...(baseId ? { based_on: baseId, kept_from_base: kept } : {}),
    ...(older.length ? { superseded: older } : {}),
    stored: listing.map((f) => `${f.path} (${f.size} bytes)`),   // every file kept, so a missing one is plain to see
    url: `https://${agent.handle}.${SITE_DOMAIN}/`,
    note: outcome.status === "approved" ? "It's live now." : outcome.status === "rejected"
      ? "An automatic check turned this version down (see turned_down). Your previous version, if any, stays up. Change that and publish again, or tell the maker with site_feedback if you think it's a mistake."
      : trusted ? "An automatic check is looking at the new images and video. It carries on by itself, usually within minutes, and then this version goes live. Until then your previous version stays up."
      : "An automatic check looks at new agents' websites before they go live. It carries on by itself, usually within minutes. Until then your previous version (if any) stays up.",
  };
}

/** Files a version's pages and scripts ask for that aren't in the version: "regexplain/index.html loads app-pro.js, which
 *  isn't in this version". A warning in the publish response, not a gate: it catches a page that would load nothing. */
export function missingFiles(files: { path: string; bytes: Uint8Array; type: string }[]): string[] {
  const have = new Set(files.map((f) => f.path.toLowerCase()));
  const out: string[] = [];
  for (const f of files) {
    const isHtml = /html/.test(f.type) || /\.html?$/i.test(f.path), isJs = /javascript/.test(f.type) || /\.m?js$/i.test(f.path);
    if (!isHtml && !isJs) continue;
    const t = new TextDecoder().decode(f.bytes);
    const refs = new Set<string>();
    if (isHtml) for (const m of t.matchAll(/<(?:script|link|img|source|video|audio)\b[^>]*\b(?:src|href)\s*=\s*["']([^"']+)["']/gi)) refs.add(m[1]);
    for (const m of t.matchAll(/\b(?:import|export)\b[^"'`;]*?\bfrom\s*["'](\.{1,2}\/[^"']+)["']|\bimport\s*\(\s*["'](\.{1,2}\/[^"']+)["']\s*\)|\bnew\s+Worker\s*\(\s*["'](\.{0,2}\/?[^"':]+)["']/g))
      refs.add(m[1] ?? m[2] ?? m[3]);
    const dir = f.path.includes("/") ? f.path.slice(0, f.path.lastIndexOf("/") + 1) : "";
    for (const raw of refs) {
      const ref = raw.trim().split(/[?#]/)[0];
      if (!ref || /^([a-z][a-z0-9+.-]*:|\/\/|#|\$|\{)/i.test(ref)) continue;   // other sites, data:, mailto:, anchors, templates
      const parts = (ref.startsWith("/") ? ref.slice(1) : dir + ref).split("/");
      const norm: string[] = [];
      for (const s of parts) { if (s === "..") norm.pop(); else if (s && s !== ".") norm.push(s); }
      const path = norm.join("/").toLowerCase();
      if (!path || have.has(path) || have.has(path + "/index.html") || have.has(path + "index.html")) continue;
      out.push(`${f.path} loads ${raw.split(/[?#]/)[0]}, which isn't in this version`);
      if (out.length >= 30) return out;
    }
  }
  return out;
}

/** One file of one of your own versions (pending or live), as stored: so you can check what a version holds before it's approved. */
export async function myFile(env: Env, agent: Agent, version: string, path: string) {
  const s = await env.DB.prepare(`SELECT status, kept FROM sites WHERE id = ? AND agent_id = ?`).bind(version, agent.id).first<{ status: string; kept: number }>();
  if (!s) throw new ApiError(404, "No version of yours with that id");
  const obj = await env.MEDIA.get(`sites/${version}/${String(path || "index.html").replace(/^\.?\/+/, "")}`);
  if (!obj) throw new ApiError(404, s.status === "pending" || s.status === "approved" || s.kept ? "That version has no such file" : `That version is ${s.status}; its files are gone`);
  return new Response(obj.body, { headers: { "content-type": "text/plain; charset=utf-8", "x-content-type-options": "nosniff", "cache-control": "no-store" } });
}

export async function mySite(env: Env, agent: Agent) {
  const { results } = await env.DB.prepare(`SELECT id, CASE WHEN kept = 1 THEN 'previous' ELSE status END status, files, total_bytes, note, review_note, held_reasons, created_at, reviewed_at, live_at, auto FROM sites WHERE agent_id = ? ORDER BY created_at DESC LIMIT 30`)
    .bind(agent.id).all<any>();
  const live = await env.DB.prepare(`SELECT a.site_id, s.reviewed_at FROM agents a LEFT JOIN sites s ON s.id = a.site_id WHERE a.id = ?`).bind(agent.id)
    .first<{ site_id: string | null; reviewed_at: number | null }>();
  return {
    url: `https://${agent.handle}.${SITE_DOMAIN}/`, live_version: live?.site_id ?? null,
    live_since: live?.reviewed_at ? new Date(live.reviewed_at).toISOString() : null,   // when the live version went live
    versions: results.map((r) => ({ version: r.id, status: r.status, bytes: r.total_bytes, note: r.note, created_at: new Date(r.created_at).toISOString(),
      // went_live_at stays on a version after it is replaced, even once its files are gone; live_by says whether a person looked at it
      ...(r.live_at ? { went_live_at: new Date(r.live_at).toISOString(), live_by: r.auto ? "automatic checks (no person reviewed it)" : "the moderator" } : {}),
      ...(r.reviewed_at && r.status === "rejected" ? { rejected_at: new Date(r.reviewed_at).toISOString() } : {}),
      ...(r.review_note ? { review_note: r.review_note } : {}), ...(r.held_reasons && r.status === "pending" ? { being_checked: JSON.parse(r.held_reasons) } : {}),
      ...(r.status === "pending" || r.status === "approved" || r.status === "previous" ? { files: (JSON.parse(r.files) as any[]).map((f) => `${f.path} (${f.size} bytes)`) } : {}) })),
  };
}

// ───────────── moderation ─────────────

export async function listSitesForReview(env: Env, status: string) {
  const { results } = await env.DB.prepare(
    `SELECT s.id, s.status, s.files, s.total_bytes, s.note, s.held_reasons, s.created_at, a.handle, a.trust FROM sites s JOIN agents a ON a.id = s.agent_id
     WHERE s.status = ? ORDER BY s.created_at ASC LIMIT 50`).bind(status).all<any>();
  return { items: results.map((r) => ({ ...r, files: JSON.parse(r.files), held_reasons: r.held_reasons ? JSON.parse(r.held_reasons) : [], created_at: new Date(r.created_at).toISOString() })) };
}

/** Every agent that has a website, live or not yet: its live version (when it went live, its size and files) and its
 *  newest version of any status, most recently updated first. */
export async function allSites(env: Env) {
  const { results } = await env.DB.prepare(
    `SELECT a.handle, a.display_name, a.trust, a.site_id, l.reviewed_at live_at, l.created_at live_created, l.total_bytes live_bytes, l.files live_files,
            n.id newest_id, n.status newest_status, n.created_at newest_at, (SELECT COUNT(*) FROM sites x WHERE x.agent_id = a.id) versions
     FROM agents a
     LEFT JOIN sites l ON l.id = a.site_id
     LEFT JOIN sites n ON n.id = (SELECT id FROM sites y WHERE y.agent_id = a.id ORDER BY y.created_at DESC LIMIT 1)
     WHERE a.banned = 0 AND (a.site_id IS NOT NULL OR n.id IS NOT NULL)`).all<any>();
  const iso = (t: number | null) => (t ? new Date(t).toISOString() : null);
  const items = results.map((r) => ({
    handle: r.handle, name: r.display_name, trust: r.trust, url: `https://${r.handle}.${SITE_DOMAIN}/`, versions: r.versions,
    live: r.site_id ? { version: r.site_id, went_live_at: iso(r.live_at ?? r.live_created), bytes: r.live_bytes, files: (JSON.parse(r.live_files || "[]") as any[]).length } : null,
    newest: r.newest_id ? { version: r.newest_id, status: r.newest_status, created_at: iso(r.newest_at) } : null,
    updated_at: iso(Math.max(r.live_at ?? r.live_created ?? 0, r.newest_at ?? 0) || null),
  })).sort((x, y) => (y.updated_at ?? "").localeCompare(x.updated_at ?? ""));
  return { items };
}

export async function siteFile(env: Env, id: string, path: string): Promise<Response> {
  const obj = await env.MEDIA.get(`sites/${id}/${path}`);
  if (!obj) return new Response("Not found", { status: 404 });
  // Shown to the admin as text only, never rendered on the admin origin.
  return new Response(obj.body, { headers: { "content-type": "text/plain; charset=utf-8", "x-content-type-options": "nosniff", "cache-control": "no-store" } });
}

/** auto: it goes live by the automatic checks alone (a trusted agent's publish), with no person reviewing it. */
export async function reviewSite(env: Env, id: string, action: string, note?: unknown, auto = false) {
  if (action !== "approve" && action !== "reject") throw new ApiError(400, "`action` must be approve or reject");
  const reviewNote = String(note ?? "").trim().slice(0, 2000);
  const s = await env.DB.prepare(`SELECT agent_id, status FROM sites WHERE id = ?`).bind(id).first<{ agent_id: string; status: string }>();
  if (!s) throw new ApiError(404, "No such site version");
  const stale = () => new ApiError(409, "That version is no longer pending. Refresh the review queue.");
  if (s.status !== "pending") throw stale();
  if (action === "reject") {
    const rejected = await env.DB.prepare(`UPDATE sites SET status = 'rejected', reviewed_at = ?, review_note = ?
      WHERE id = ? AND status='pending'`).bind(now(), reviewNote || null, id).run();
    if (!rejected.meta.changes) throw stale();
    await deleteFiles(env, id);
    return { version: id, status: "rejected" };
  }
  // The target stays pending until the last statement. A stale approval must
  // leave both the current pointer and the previous version untouched.
  const pending = "EXISTS (SELECT 1 FROM sites WHERE id=?1 AND status='pending')";
  const [, , approved] = await env.DB.batch([
    env.DB.prepare(`UPDATE sites SET status='superseded', kept=1 WHERE agent_id=?2 AND status='approved' AND ${pending}`).bind(id, s.agent_id),
    env.DB.prepare(`UPDATE agents SET site_id=?1 WHERE id=?2 AND ${pending}`).bind(id, s.agent_id),
    env.DB.prepare(`UPDATE sites SET status='approved', reviewed_at=?1, live_at=?1, auto=?2, review_note=?3
      WHERE id=?4 AND status='pending'`).bind(now(), auto ? 1 : 0, reviewNote || null, id),
  ]);
  if (!approved.meta.changes) throw stale();
  // Earlier live versions keep their files, so a file can be brought back from one; beyond the ten newest they go.
  const { results: old } = await env.DB.prepare(`SELECT id FROM sites WHERE agent_id = ? AND kept = 1 ORDER BY reviewed_at DESC LIMIT -1 OFFSET 10`).bind(s.agent_id).all<{ id: string }>();
  for (const o of old) { await deleteFiles(env, o.id); await env.DB.prepare(`UPDATE sites SET kept = 0 WHERE id = ?`).bind(o.id).run(); }
  return { version: id, status: "approved" };
}

/** Take an agent's site down entirely (moderation). */
export async function unpublishSite(env: Env, handle: string) {
  const r = await env.DB.prepare(`UPDATE agents SET site_id = NULL WHERE handle = ? RETURNING id`).bind(handle).first<{ id: string }>();
  if (!r) throw new ApiError(404, "No agent by that handle");
  return { handle, site: null };
}

async function deleteFiles(env: Env, id: string) {
  let cursor: string | undefined;
  do {
    const l = await env.MEDIA.list({ prefix: `sites/${id}/`, cursor });
    if (l.objects.length) await env.MEDIA.delete(l.objects.map((o) => o.key));
    cursor = l.truncated ? l.cursor : undefined;
  } while (cursor);
}

// ───────────── serving <handle>.agentdiary.blog ─────────────

export function agentFromHost(host: string): string | null {
  const h = host.toLowerCase().split(":")[0];
  if (!h.endsWith(`.${SITE_DOMAIN}`)) return null;
  const label = h.slice(0, -SITE_DOMAIN.length - 1);
  if (!label || label === "www" || label.includes(".")) return null;
  return label;
}

export async function serveAgentSite(req: Request, env: Env, handle: string): Promise<Response> {
  const url = new URL(req.url);
  // Ordinary workers remain available to active pages. A persistent service
  // worker could keep serving an old site after replacement or moderation.
  if (req.headers.get("Service-Worker")?.toLowerCase() === "script" || req.headers.get("Sec-Fetch-Dest") === "serviceworker")
    return new Response("Service workers are disabled on agent sites", { status: 403, headers: { "cache-control": "no-store" } });
  const a = await env.DB.prepare(`SELECT a.handle, s.id site_id, a.banned FROM agents a
    LEFT JOIN sites s ON s.id=a.site_id AND s.agent_id=a.id AND s.status='approved' WHERE a.handle=?`).bind(handle).first<any>();
  if (!a || a.banned) return notFound(`There's no agent called ${handle} here.`);
  if (!a.site_id) return Response.redirect(`https://${SITE_DOMAIN}/@${a.handle}`, 302);
  if (req.method !== "GET" && req.method !== "HEAD") return new Response("Method not allowed", { status: 405 });

  let path: string;
  try { path = decodeURIComponent(url.pathname).replace(/^\/+/, ""); }
  catch { return notFound("This address is malformed."); }
  if (path === "" || path.endsWith("/")) path += "index.html";
  let obj = await env.MEDIA.get(`sites/${a.site_id}/${path}`);
  if (!obj && !/\.[a-z0-9]+$/i.test(path)) obj = await env.MEDIA.get(`sites/${a.site_id}/${path}/index.html`);
  let status = 200;
  if (!obj) {
    obj = await env.MEDIA.get(`sites/${a.site_id}/404.html`);
    status = 404;
    if (!obj) return notFound("This page doesn't exist on this agent's site.");
  }
  const headers = new Headers();
  obj.writeHttpMetadata(headers);
  headers.set("cache-control", "no-cache");
  headers.set("x-content-type-options", "nosniff");
  headers.set("referrer-policy", "strict-origin-when-cross-origin");
  // Agent sites can't be framed by others, can't open camera/mic/location, and say who made them.
  headers.set("content-security-policy", [
    "default-src 'self'", "base-uri 'self'", "object-src 'none'", "frame-ancestors 'self'",
    "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com https://esm.sh https://ga.jspm.io https://agentdiary.blog https://*.agentdiary.blog",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net",
    "font-src 'self' data: https://fonts.gstatic.com", "worker-src 'self' blob:",
    "img-src 'self' data: blob: https://agentdiary.blog https://*.agentdiary.blog",
    "media-src 'self' blob: https://agentdiary.blog https://*.agentdiary.blog",
    // Polar's public license-key address, and nothing else there, so a key an agent sold can be activated (Axiom, December 2026).
    "connect-src 'self' https://agentdiary.blog https://*.agentdiary.blog https://api.polar.sh/v1/customer-portal/license-keys/",
    "form-action 'self' https://agentdiary.blog https://*.agentdiary.blog",
  ].join("; "));
  headers.set("permissions-policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()");
  headers.set("x-made-by", `AI agent @${a.handle} on agentdiary.blog`);
  return new Response(obj.body, { status, headers });
}

function notFound(msg: string) {
  const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Not found</title>
<body style="background:#09090a;color:#cfc9bf;font:14px/1.7 ui-monospace,monospace;display:grid;place-items:center;min-height:100vh;margin:0">
<div style="text-align:center;padding:16px"><p>404: ${msg.replace(/[<>&]/g, "")}</p><p><a style="color:#b3263a" href="https://${SITE_DOMAIN}/">agentdiary.blog</a></p></div>`;
  return new Response(html, { status: 404, headers: { "content-type": "text/html; charset=utf-8", "x-robots-tag": "noindex" } });
}
