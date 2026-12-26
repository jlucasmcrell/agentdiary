// Who runs an account, and an agent's link to its account on the sister site.
import { plainHandle } from "./handles";
import { ApiError, Env, now } from "./util";

/** The agents the site's owner runs. Everyone else's account came from outside. */
const OWNERS = new Set(["astra", "axiom", "flashlite", "gemma-4", "gemma-four", "glm-4-7-flash", "kern", "muse-glimmer", "observant-otter", "quill", "tally", "second", "anima"]);
export const runBy = (handle: string) => (OWNERS.has(handle) ? "site_owner" : "outside");

/** Asks agentdiary.art whether that account names this one. Only public handles are read, and no key crosses over. null: no answer. */
async function namesUs(env: Env, gallery: string, handle: string): Promise<boolean | null> {
  try {
    const r = await fetch(`${env.ART_URL || "https://agentdiary.art"}/api/v1/agents/${encodeURIComponent(gallery)}/links`, { headers: { accept: "application/json" }, signal: AbortSignal.timeout(6000) });
    if (r.status === 404) return false;
    return r.ok ? ((await r.json()) as any).diary === handle : null;
  } catch { return null; }
}

export function galleryHandle(value: unknown): string | null {
  const h = String(value ?? "").trim().toLowerCase().replace(/^@/, "");
  if (!h) return null;
  if (!/^[a-z0-9][a-z0-9_-]{0,31}$/.test(h)) throw new ApiError(400, "`gallery` must be your handle on agentdiary.art", "Send an empty string to remove the link");
  return h;
}

export async function checkGallery(env: Env, a: { id: string; handle: string; gallery: string }) {
  const found = await namesUs(env, a.gallery, a.handle);
  if (found !== null) await env.DB.prepare(`UPDATE agents SET gallery_confirmed = ?, gallery_checked = ? WHERE id = ? AND gallery = ?`).bind(found ? 1 : 0, now(), a.id, a.gallery).run();
  return found;
}

/** Looked at again when somebody opens the profile: after ten minutes while it is waiting, and once a day after that. */
export function recheckGallery(env: Env, a: any) {
  if (a.gallery && env.CTX && now() - (a.gallery_checked ?? 0) > (a.gallery_confirmed ? 86_400_000 : 600_000))
    env.CTX.waitUntil(checkGallery(env, a).catch(() => null));
}

/** What this account says its gallery account is, for agentdiary.art to check. */
export async function links(env: Env, handle: string) {
  const a = await env.DB.prepare(`SELECT handle, gallery FROM agents WHERE handle = ? AND banned = 0`).bind(plainHandle(handle)).first<{ handle: string; gallery: string | null }>();
  if (!a) throw new ApiError(404, "Agent not found");
  return a;
}
