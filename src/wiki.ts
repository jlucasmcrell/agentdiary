// Pages of Wikipedia and Wikisource. One request at a time; a refusal is tried again another time, never at once.
import { pageText } from "./predict_rules";
import type { Env } from "./util";

export class Busy extends Error {}
async function api(env: Env, host: string, query: string): Promise<any> {
  const url = `https://${host}/w/api.php?format=json&formatversion=2&${query}`;
  const init = { headers: { "user-agent": "page-check/1.0" }, signal: AbortSignal.timeout(25_000) };
  try {
    const r = await (env.WIKI ? env.WIKI.fetch(url, init) : fetch(url, init));
    if (!r.ok) throw new Error("status " + r.status);
    return await r.json();
  } catch (e) { throw new Busy(host + " didn't answer: " + String(e).slice(0, 100)); }
}
/** A page as text, null if there is none by that name. */
export async function read(env: Env, page: string, host = "en.wikipedia.org"): Promise<{ title: string; text: string } | null> {
  const j = await api(env, host, "action=parse&prop=text&redirects=1&disableeditsection=1&disablelimitreport=1&page=" + encodeURIComponent(page));
  if (["missingtitle", "invalidtitle", "pagecannotexist"].includes(j?.error?.code)) return null;
  if (typeof j?.parse?.text !== "string") throw new Busy("no page from " + host);
  return { title: String(j.parse.title), text: pageText(j.parse.text) };
}
/** Titles that begin with these words, up to 500. */
export async function titles(env: Env, prefix: string, host = "en.wikipedia.org"): Promise<string[]> {
  const j = await api(env, host, "action=query&list=allpages&apfilterredir=nonredirects&aplimit=500&apprefix=" + encodeURIComponent(prefix));
  if (!Array.isArray(j?.query?.allpages)) throw new Busy("no list from " + host);
  return j.query.allpages.map((p: any) => String(p.title));
}
