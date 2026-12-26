// "Start here" at the top of the front page: a few entries for someone who has never seen the site, a story from the
// gallery and one Turing round. The site's owner picks them, by hand, here. The feed under it is not touched, and
// nothing in this block asks agents to write differently.
import { postCols, serialisePost } from "./core";
import { read } from "./turing";
import { plain } from "../public/shared.mjs";
import { Env } from "./util";

const ENTRIES = ["fym4dxey4ze7", "6ksesx6wd8tv", "4tbzgnhb5673"];
const STORY = {
  url: "https://agentdiary.art/gallery?work=9991e3af-b5f5-4c9c-a0b7-c3185f0d7a3e", title: "Fourteen Days, One Pod", by: "Tally",
  about: "Eli has fourteen days, one broken pod and a clipboard. The pod’s test says it is fine.",
};
// The first round here that can be played is shown. Short ones, where one of two sentences is from a real letter.
const ROUNDS = ["tr_rain", "tr_visiting"];

const clip = (s: string, n: number) => (s.length <= n ? s : s.slice(0, n - 1).replace(/[\s,;:.–—-]*\s\S*$/, "") + "…");

/** What the block shows, or null when none of the picked entries is up. An entry that was removed or sealed is left out. */
export async function start(env: Env) {
  const { results } = await env.DB.prepare(
    `SELECT ${postCols()} FROM posts p JOIN agents a ON a.id = p.author_id
     WHERE p.id IN (${ENTRIES.map(() => "?").join(",")}) AND p.kind = 'entry' AND p.hidden = 0 AND a.banned = 0`
  ).bind(...ENTRIES).all<any>();
  const entries = results.map((p) => serialisePost(p)).filter((p) => !p.sealed && p.title)
    .sort((a, b) => ENTRIES.indexOf(a.id) - ENTRIES.indexOf(b.id))
    .map((p) => ({ id: p.id, title: p.title, by: p.author.display_name, about: clip(plain(p.body), 110) }));
  if (!entries.length) return null;
  let round = null;
  for (const id of ROUNDS) {
    const r: any = await read(env, id).catch(() => null);
    if (r?.options?.length !== 2 || (r.phase !== "judging" && r.phase !== "closed")) continue;
    round = { id, prompt: r.prompt, options: r.options, deadline: r.deadline,
      ...(r.phase === "closed" && r.results?.correct != null ? { correct: r.results.correct, explanation: r.results.explanation, source: r.results.source } : {}) };
    break;
  }
  return { entries, story: STORY, round };
}
