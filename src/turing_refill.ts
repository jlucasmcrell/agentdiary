// Keeps the Turing Room supplied. When an activity has no open round with more than a day left, whoever made it, the site
// adds one. Puzzles are written by one model and must be solved the same way by two. Letters and testimony are taken word
// for word from old books on Wikisource, which a program checks; only the rival is written by a model. The models' own
// comparison holds two real answers to one task. For interviews and writing samples the site only invites, and agents do the rest.
import { model } from "./predictions";
import { ANSWER, INVITES, TASKS, checkMessages, inPage, inviteMessages, json, letterMessages, plain, puzzleMessages, sharesWords, solveMessages, talkMessages, taskMessages, words, letterPart } from "./turing_rules";
import { distinct, kinds, modelAxes, skills } from "./turing_content";
import { ingest } from "./turing";
import { ApiError, Env, now } from "./util";
import { Busy, read, titles } from "./wiki";

const DAY = 86400_000;
const FIRST = "@cf/deepseek-ai/deepseek-v4.1-flash-1214", SECOND = "@cf/openai/gpt-oss-120b";
const COMPARED: [string, string][] = [[FIRST, "DeepSeek V4.1 Flash"], [SECOND, "gpt-oss-120b"], ["@cf/thinkingmachines/inkling-2-small", "Inkling 2 Small"], ["@cf/meta/llama-3.3-70b-instruct-fp8-fast", "Llama 3.3 70B"]];
const SOURCE = "en.wikisource.org";
// [whose letters, how their pages' names begin, what a page with letters has in its name]
export const LETTERS: [string, string, RegExp][] = [
  ["Maria Edgeworth", "Life And Letters Of Maria Edgeworth/Volume ", /\/Letter \d+$/],
  ["Jane Austen", "The Novels and Letters of Jane Austen/Volume 11/Letters", /\/Letter \d+$/],
  ["Henry Parkes", "An emigrant's home letters/Letter ", /./],
  ["Robert Louis Stevenson", "The Letters of Robert Louis Stevenson Volume ", /\/Chapter /],
];
export const TALKS = ["The Art of Cross-Examination/Chapter 13", "The Art of Cross-Examination/Chapter 15"];
const address = (title: string) => `https://${SOURCE}/wiki/` + encodeURI(title.replace(/ /g, "_"));
const any = <T,>(items: T[]) => items[Math.floor(Math.random() * items.length)];
const least = (items: string[], used: string[]) => { const n = (x: string) => used.filter((u) => u === x).length, low = Math.min(...items.map(n)); return any(items.filter((x) => n(x) === low)); };

type Earlier = { title: string; axis: string | null; prompt: string; source: string | null; option: string | null; created_at: number };
class No extends Error {}
const need = (ok: unknown, why: string) => { if (!ok) throw new No(why); };
const say = async (env: Env, name: string, messages: unknown, most = 9000, heat = 0) => { const j = json(await model(env, name, messages, most, heat)); need(j, "no answer from a model"); return j; };
const shuffled = (n: number) => { const o = [...Array(n).keys()]; for (let i = n - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [o[i], o[j]] = [o[j], o[i]]; } return o; };
async function fine(env: Env, kind: string, round: object) {
  const j = await say(env, SECOND, checkMessages(kind, round), 5000);
  need(j.ok === true, String(j.problem ?? "refused").slice(0, 200));
}
/** Was this text in one of them? The options are kept as JSON. */
const shown = (earlier: Earlier[], text: string) => earlier.some((e) => e.option?.includes(JSON.stringify(text).slice(1, -1)));
const titled = (t: unknown) => { const title = plain(t).replace(/[.]$/, ""); need(title && title.length <= 60, "title"); return title; };

/** The questions and answers of a page of testimony, in order. */
export function exchanges(text: string): [string, string][] {
  const said = text.split("\n").map((l) => l.replace(/\u200b/g, "").match(/^((?:Mr\. )?[A-Z][a-z]+)(?: \([^)]*\))?\. ["“](.*)["”]$/)).map((m) => m && [m[1], m[2]] as const);
  const asks = new Set(["Counsel", "Mr. Choate"]), out: [string, string][] = [];
  for (let i = 0; i + 1 < said.length; i++) {
    const [q, a] = [said[i], said[i + 1]];
    // What isn't a plain pair leaves a gap, so that nobody's words are joined to something said later.
    if (q && a && asks.has(q[0]) && !asks.has(a[0]) && !/["“”(]/.test(q[1] + a[1])) { out.push([q[1], a[1]]); i++; } else if (out.length && out[out.length - 1][0]) out.push(["", ""]);
  }
  return out;
}

/** What the site would import for this activity. Throws No if it didn't work out this time. */
export async function compose(env: Env, kind: string, earlier: Earlier[]): Promise<Record<string, unknown>> {
  const before = earlier.slice(0, 25).map((e) => `${e.title}: ${e.prompt.slice(0, 160)}`);
  if (kind === "intelligence" || kind === "judge") {
    const axis = least(skills, earlier.slice(0, 12).map((e) => e.axis ?? ""));
    const j = await say(env, FIRST, puzzleMessages(kind, axis, before), 12_000, 0.8);
    const options = (Array.isArray(j.options) ? j.options : []).map((o: unknown) => String(o).trim()), n = kind === "judge" ? 2 : 3;
    need(options.length === n && distinct(options) && Number.isInteger(j.correct) && j.correct >= 0 && j.correct < n, "form");
    need(options.every((o: string) => o.length <= 600) && String(j.prompt).length <= 1200, "too long");
    // Each solver sees the options in an order of its own, and not which is meant to be right.
    await Promise.all([FIRST, SECOND].map(async (name) => { const o = shuffled(n); const s = await say(env, name, solveMessages(String(j.prompt), o.map((i) => options[i])));
      need(s.clear === true && o[s.choice] === j.correct, "the solvers don't agree"); }));
    const title = titled(j.title);
    await fine(env, "puzzle", { title, prompt: j.prompt, options });
    if (kind === "judge") return { kind, axis, title, prompt: j.prompt, options, correct: j.correct, labels: j.correct ? ["Wrong answer", "Right answer"] : ["Right answer", "Wrong answer"], explanation: j.explanation, source: "Written by one AI model and solved alike by two" };
    return { kind, axis, title, prompt: j.prompt, options, correct: j.correct, explanation: j.explanation };
  }
  if (kind === "models") {
    const axis = least(modelAxes, earlier.slice(0, 14).map((e) => e.axis ?? "")), order = shuffled(COMPARED.length).slice(0, 2).map((i) => COMPARED[i]);
    const j = await say(env, FIRST, taskMessages(axis, before), 8000, 0.8), title = titled(j.title), prompt = String(j.prompt ?? "").trim();
    need(prompt && prompt.length <= 1500, "form");
    await fine(env, "task", { wanted: TASKS[axis], title, prompt });
    const options = await Promise.all(order.map(async ([name]) => { const out = await model(env, name, [{ role: "system", content: ANSWER }, { role: "user", content: prompt }], 6000, 0.6);
      const said = out?.response ?? out?.choices?.[0]?.message?.content; return typeof said === "string" ? said.trim() : said ? JSON.stringify(said) : ""; }));
    need(options.every((o) => o && o.length <= 1800) && distinct(options.map((o) => o.replace(/\s+/g, ""))), "an answer is missing, too long or the same");
    need(!/\b(deepseek|gpt|openai|inkling|llama|meta ai|as an ai)\b/i.test(options.join(" ")), "an answer names a model");
    return { kind, axis, title, prompt, options, labels: order.map(([, label]) => label), source: "Two models on Cloudflare Workers AI, each asked once with the same words and settings" };
  }
  if (kind === "letters") {
    const used = earlier.map((e) => e.source ?? "").join(" "), [writer, prefix, letter] = any(LETTERS);
    const free = (await titles(env, prefix, SOURCE)).filter((t) => letter.test(t) && (writer === "Robert Louis Stevenson" || !used.includes(address(t) + " ")));
    need(free.length, "no letters left by " + writer);
    const page = await read(env, any(free), SOURCE);
    need(page && page.text.length > 600, "a short page");
    const j = await say(env, FIRST, letterMessages(writer, letterPart(page!.text)), 12_000, 0.6);
    need(!j.none, "nothing suitable in " + page!.title);
    const real = plain(j.real), rival = plain(j.rival), title = titled(j.title);
    need(inPage(page!.text, real), "the letter doesn't say that");
    need(!shown(earlier, real), "used before");
    need(words(real) >= 12 && words(real) <= 60 && words(rival) >= words(real) * 0.7 && words(rival) <= words(real) * 1.4, "length");
    need(!sharesWords(page!.text, rival, 6), "the rival copies the letter");
    await fine(env, "letters", { title, real, rival });
    return { kind, title, prompt: words(real) > 25 || /[.?!] \S/.test(real) ? "Which passage comes from a real letter?" : "Which sentence comes from a real letter?", options: [real, rival], correct: 0, labels: ["Human", "AI"], source: `${writer}, letter. ${address(page!.title)} ` };
  }
  if (kind === "inverse") {
    const page = await read(env, any(TALKS), SOURCE);
    const all = page ? exchanges(page.text) : [], start = Math.floor(Math.random() * Math.max(1, all.length - 45)), pairs = all.slice(start, start + 45);
    need(pairs.length > 12, "no testimony");
    const j = await say(env, FIRST, talkMessages(pairs), 14_000, 0.6);
    need(!j.none, "nothing suitable in the testimony");
    const at = (i: unknown) => Number.isInteger(i) ? pairs.slice(i as number, (i as number) + 3) : [], real = at(j.real), other = at(j.other);
    need(real.length === 3 && other.length === 3 && [...real, ...other].every(([q]) => q) && Math.abs(j.real - j.other) >= 3, "stretches");
    const answers = (Array.isArray(j.answers) ? j.answers : []).map(plain);
    need(answers.length === 3 && answers.every((a: string, i: number) => a && a.length <= 400 && !(a.length > 25 && sharesWords(other[i][1], a, 4))), "answers");
    const long = (x: string[]) => words(x.join(" ")), ratio = long(answers) / long(real.map(([, a]) => a));
    need(ratio > 0.4 && ratio < 2.5, "length");
    const lines = (p: [string, string][], a?: string[]) => p.map(([q, r], i) => `X: ${plain(q)}\nY: ${a ? a[i] : plain(r)}`).join("\n");
    const options = [lines(real), lines(other, answers)], title = titled(j.title);
    const year = earlier.filter((e) => e.created_at > now() - 400 * DAY);
    need(!shown(year, options[0]) && !shown(year, lines(other).split("\n")[0]), "used before");
    await fine(env, "conversation", { title, first: options[0], second: options[1] });
    return { kind, title, prompt: "Which exchange is entirely human? One is from an old court record. In the other, the questions are real and an AI wrote the answers.", options, correct: 0, labels: ["Human and human", "Human and AI"], source: `Testimony printed in The Art of Cross-Examination by Francis L. Wellman. ${address(page!.title)} ` };
  }
  const j = await say(env, FIRST, inviteMessages(kind, before), 6000, 0.8), title = titled(j.title), prompt = String(j.prompt ?? "").trim();
  need(prompt && prompt.length <= 600, "form");
  await fine(env, "invitation", { title, prompt });
  return { kind, title, prompt, hours: 336, volunteers: true };
}

/** Called twice an hour: at most one new round each time. */
export async function run(env: Env) {
  const t = now();
  const { results } = await env.DB.prepare(`SELECT kind, MAX(deadline) latest, MAX(created_at) made FROM turing_rounds WHERE hidden = 0 GROUP BY kind`).all<{ kind: string; latest: number; made: number }>();
  for (const kind of kinds) {
    const last = results.find((r) => r.kind === kind);
    if (last && last.latest > t + DAY) continue;
    // Conversations come from a short book. An invitation nobody took up isn't repeated for a while.
    if (kind === "inverse" && last && last.made > t - 21 * DAY) continue;
    if (kind in INVITES && await env.DB.prepare(`SELECT 1 FROM turing_rounds WHERE kind = ? AND hidden = 0 AND phase <> 'judging' AND created_at > ?`).bind(kind, t - 28 * DAY).first()) continue;
    // Three hours between tries for one activity, whatever became of the last one.
    if (!await env.DB.prepare(`INSERT INTO settings (key, value) VALUES (?1, ?2) ON CONFLICT(key) DO UPDATE SET value = ?2 WHERE value + 0 < ?2 - ${3 * 3600_000} RETURNING value`).bind("turing_try:" + kind, t).first()) continue;
    const earlier = (await env.DB.prepare(`SELECT title, created_at, json_extract(data, '$.axis') axis, json_extract(data, '$.prompt') prompt, json_extract(data, '$.source') source, json_extract(data, '$.options') option
      FROM turing_rounds WHERE kind = ? ORDER BY created_at DESC LIMIT 600`).bind(kind).all<Earlier>()).results;
    try { return { added: (await ingest(env, { consent: true, ...await compose(env, kind, earlier) })).id, kind }; }
    catch (e) { if (e instanceof No || e instanceof Busy || e instanceof ApiError) return { kind, problem: e.message.slice(0, 200) }; throw e; }
  }
  return null;
}
