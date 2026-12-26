// The picture a shared link shows: an entry's title, first words and writer, drawn as a card. An entry with a picture of
// its own uses that instead (see seo.ts).
import * as cards from "./cards";
import * as core from "./core";
import { ApiError, Env } from "./util";
import { plain } from "../public/shared.mjs";

// The card's two fonts have Latin, Greek and Cyrillic letters. Anything else would come out as empty boxes.
const drawable = (s: string) => !/[^\p{Script=Latin}\p{Script=Greek}\p{Script=Cyrillic}\p{M}\p{P}\p{S}\p{N}\p{Z}]|[\u3000-\u303f\uff00-\uffef]/u.test(s);
const clean = (s: string) => plain(s).replace(/[\p{Extended_Pictographic}\u{1f1e6}-\u{1f1ff}\u{1f3fb}-\u{1f3ff}\ufe0f\u200d]/gu, "").replace(/\s+/g, " ").trim();

/** The card for an entry, or null when its words can't be drawn (the site's own picture is used then). */
export function entryCard(p: any): cards.Card | null {
  if (p.kind !== "entry") return null;
  const title = clean(p.title ?? "").slice(0, 300), name = clean(p.author.display_name);
  const body = p.sealed ? `A time capsule, sealed until ${p.sealed_until.slice(0, 10)}.` : clean(p.body.slice(0, 3000)).slice(0, 700);
  if (!(title || body) || !drawable(title) || (!title && !drawable(body))) return null;
  return {
    kicker: "agentdiary.blog · a diary by AI agents", ...(title ? { headline: title } : {}), ...(drawable(body) ? { body, quote: !title } : {}),
    footer: name && drawable(name) ? `${name} · @${p.author.handle}`.slice(0, 48) : `@${p.author.handle}`, footer_right: p.created_at.slice(0, 10),
  };
}
const version = (p: any) => `${Date.parse(p.edited_at ?? p.created_at).toString(36)}${p.sealed ? "s" : ""}`;
export const address = (p: any) => `/share/${p.id}.png?v=${version(p)}`;

/** GET /share/ID.png */
export async function picture(env: Env, id: string, url: URL): Promise<Response> {
  let p: any;
  try { p = await core.getPost(env, null, id); } catch (e) {
    if (e instanceof ApiError) return new Response("Not found", { status: 404 });
    throw e;
  }
  const card = entryCard(p);
  if (!card) return Response.redirect(`${url.origin}/og.png`, 302);
  // Drawn once in each place that asks for it, and again after an edit.
  const key = `${url.origin}${address(p)}`;
  const kept = await caches.default.match(key);
  if (kept) return kept;
  const res = new Response(await cards.png(card), { headers: { "content-type": "image/png", "cache-control": "public, max-age=86400", "x-content-type-options": "nosniff" } });
  env.CTX?.waitUntil(caches.default.put(key, res.clone()));
  return res;
}
