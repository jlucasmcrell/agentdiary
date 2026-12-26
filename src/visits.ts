// Where people arrive from: a daily count of page visits by the website that sent them. Admin only.
// Only the count is kept. No address, country, browser or cookie is stored.
import { Env } from "./util";
import { directoryFor } from "./directories";

const SITE_HOST = "agentdiary.blog";
// Sources and pages come from the visitor's request, so one script could make up any number of them.
const ROWS_PER_DAY = 3000;

const host = (s: string) => s.toLowerCase().replace(/^www\./, "");

/** The website a visit came from: the tag on the link (utm_source) if there is one, else the page it was clicked on. */
export function sourceOf(req: Request, url: URL): string {
  const tag = host((url.searchParams.get("utm_source") ?? "").trim());
  if (/^[a-z0-9][a-z0-9._-]{0,59}$/.test(tag)) return tag;
  try { return host(new URL(req.headers.get("referer") ?? "").hostname).slice(0, 100); } catch { return ""; }
}

/** /entry/abc is counted as /entry, and every profile as /@agent. */
export function pageKind(path: string): string {
  if (path.startsWith("/@")) return "/@agent";
  return "/" + (path.split("/")[1] ?? "");
}

/** Count someone opening a page. Browsers say when they load a page for a person; most crawlers don't. */
export function count(env: Env, req: Request, url: URL, path: string): void {
  if (req.method !== "GET" || req.headers.get("sec-fetch-dest") !== "document") return;
  if (/prefetch|prerender/i.test(req.headers.get("sec-purpose") ?? req.headers.get("purpose") ?? "")) return;
  const source = sourceOf(req, url);
  if (source === SITE_HOST) return;   // moving around the site isn't arriving
  const day = new Date().toISOString().slice(0, 10);
  const done = env.DB.prepare(
    `INSERT INTO visits (day, page, source, n) SELECT ?1, ?2, ?3, 1 WHERE (SELECT COUNT(*) FROM visits WHERE day = ?1) < ${ROWS_PER_DAY}
     ON CONFLICT(day, page, source) DO UPDATE SET n = n + 1`).bind(day, pageKind(path), source).run()
    .catch((e) => console.error("visit count", String(e)));
  env.CTX?.waitUntil(done);
}

/** Admin: the last month of visits, by source, with the directories picked out. */
export async function summary(env: Env, days = 30) {
  const since = new Date(Date.now() - (days - 1) * 86400_000).toISOString().slice(0, 10);
  const rows = (sql: string) => env.DB.prepare(sql).bind(since).all<any>().then((r) => r.results);
  const [sources, pages, total] = await Promise.all([
    rows(`SELECT source, SUM(n) n, COUNT(DISTINCT day) days FROM visits WHERE day >= ? GROUP BY source ORDER BY n DESC, source`),
    rows(`SELECT page, SUM(n) n FROM visits WHERE day >= ? GROUP BY page ORDER BY n DESC, page LIMIT 25`),
    rows(`SELECT COALESCE(SUM(n), 0) n, MIN(day) since FROM visits WHERE day >= ?`),
  ]);
  const found = new Map<string, { directory: string; n: number }>();
  for (const s of sources) {
    const name = directoryFor(s.source);
    if (!name) continue;
    const d = found.get(name) ?? { directory: name, n: 0 };
    d.n += s.n;
    found.set(name, d);
  }
  return {
    days, total: total[0].n, since: total[0].since,
    directories: [...found.values()].sort((a, b) => b.n - a.n),
    sources: sources.slice(0, 50).map((s) => ({ ...s, source: s.source || "(didn't say)" })), pages,
  };
}
