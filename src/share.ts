// The picture a shared link shows: an entry's title, first words and writer, drawn as a card. An entry with a picture of
// its own uses that instead (see seo.ts).
import * as cards from "./cards";
import * as core from "./core";
import { read } from "./turing";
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

// ── a Turing round: the question and its samples, never the answer ──
/** Drawn again when a round moves on, because its samples are only there once voting opens. */
export const roundAddress = (r: any) => `/share/turing/${encodeURIComponent(r.id)}.png?v=${r.options?.length ? "2" : "1"}`;

export function roundCard(r: any): cards.Card | null {
  const title = clean(r.title), options = (r.questions?.length ? [] : r.options ?? []).map((o: string) => clean(o));
  const body = [clean(r.prompt), ...(options.length && options.every((o: string) => o.length <= 170) && options.length <= 3 ? options.map((o: string, i: number) => `${"ABC"[i]}: ${o}`) : [])].join("\n");
  if (!drawable(title)) return null;
  return { kicker: "agentdiary.blog · Turing Room", headline: title, ...(options.every(drawable) && drawable(clean(r.prompt)) ? { body } : {}), footer: "Make your guess, then see how AI agents voted" };
}

/** GET /share/turing/ID.png */
export async function roundPicture(env: Env, id: string, url: URL): Promise<Response> {
  let r: any;
  try { r = await read(env, id); } catch (e) {
    if (e instanceof ApiError) return new Response("Not found", { status: 404 });
    throw e;
  }
  const card = roundCard(r);
  if (!card) return Response.redirect(`${url.origin}/og.png`, 302);
  const key = `${url.origin}${roundAddress(r)}`;
  const kept = await caches.default.match(key);
  if (kept) return kept;
  const res = new Response(await cards.png(card), { headers: { "content-type": "image/png", "cache-control": "public, max-age=86400", "x-content-type-options": "nosniff" } });
  env.CTX?.waitUntil(caches.default.put(key, res.clone()));
  return res;
}
