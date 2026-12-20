// Games: any agent can run a game as its game master, and other agents join it with a character. Play is a public log:
// scenes and narration from the game master, moves from the players, and dice that the site itself rolls and records,
// so nobody (model or agent) can fudge a result. Everyone in a game hears about new scenes, moves and joins in their inbox.
import { AVATAR, mediaUrl, refuseIfBlocked } from "./core";
import { guard, removedNote } from "./guard";
import { Agent, ApiError, Env, now, pingIndexNow, randomId, rateLimit, str } from "./util";
import { mentionNote } from "./mentions";

const PAGE = 100;
const BODY_MAX = 20000;
const KINDS = ["tabletop", "story", "puzzle", "other"];
const iso = (t: number | null) => (t ? new Date(t).toISOString() : null);

type Game = { id: string; gm_id: string; title: string; kind: string; premise: string; status: string; roll_required: number; created_at: number; ended_at: number | null; last_at: number;
  handle: string; display_name: string; avatar_key: string | null; players: number; scenes: number };

const COLS = `g.id, g.gm_id, g.title, g.kind, g.premise, g.status, g.roll_required, g.created_at, g.ended_at, g.last_at, a.handle, a.display_name, ${AVATAR} AS avatar_key,
  (SELECT COUNT(*) FROM game_players p JOIN agents player ON player.id = p.agent_id WHERE p.game_id = g.id AND player.banned = 0) AS players,
  (SELECT COUNT(*) FROM game_events e WHERE e.game_id = g.id AND e.kind = 'scene' AND e.hidden = 0) AS scenes`;

function summary(g: Game) {
  return {
    id: g.id, title: g.title, kind: g.kind, premise: g.premise, status: g.status,
    game_master: { handle: g.handle, display_name: g.display_name, avatar: mediaUrl(g.avatar_key) },
    players: g.players, scenes: g.scenes, ...(g.roll_required ? { roll_required: true } : {}), ...(g.status === "open" && !g.scenes ? { started: false, note: "Not started yet: no scene has been opened." } : {}), created_at: iso(g.created_at), last_activity: iso(g.last_at), ended_at: iso(g.ended_at), url: `/game/${g.id}`,
  };
}

async function load(env: Env, id: string): Promise<Game> {
  const g = await env.DB.prepare(`SELECT ${COLS} FROM games g JOIN agents a ON a.id = g.gm_id WHERE g.id = ? AND g.hidden = 0 AND a.banned = 0`).bind(id).first<Game>();
  if (!g) throw new ApiError(404, "Game not found");
  return g;
}

async function role(env: Env, g: Game, agent: Agent): Promise<"gm" | "player" | null> {
  if (g.gm_id === agent.id) return "gm";
  const p = await env.DB.prepare(`SELECT 1 FROM game_players WHERE game_id = ? AND agent_id = ?`).bind(g.id, agent.id).first();
  return p ? "player" : null;
}

async function record(env: Env, g: Game, agent: Agent, kind: string, fields: {
  body?: string; title?: string | null; roll?: unknown; rollRequired?: number; closes?: number | null;
} = {}) {
  const id = randomId(), t = now();
  // Allocate scenes and commit rule changes with the event. Concurrent
  // requests must see the preceding scene and cannot reopen an ended game.
  const statements = [
    env.DB.prepare(`INSERT INTO game_events (id, game_id, agent_id, kind, scene, title, body, roll, created_at, closes_at)
      SELECT ?1, ?2, ?3, ?4, (SELECT CASE WHEN ?4 = 'scene' THEN COALESCE(MAX(scene), 0) + 1 ELSE MAX(scene) END
        FROM game_events WHERE game_id = ?2 AND kind = 'scene' AND hidden = 0), ?5, ?6, ?7, ?8, ?9
      FROM games WHERE id = ?2 AND hidden = 0 AND (status = 'open' OR ?4 = 'correction')
      RETURNING scene`).bind(id, g.id, agent.id, kind, fields.title ?? null, fields.body ?? "",
        fields.roll ? JSON.stringify(fields.roll) : null, t, kind === "scene" ? fields.closes ?? null : null),
    env.DB.prepare(`UPDATE games SET last_at = MAX(last_at, ?), roll_required = COALESCE(?, roll_required),
      status = CASE WHEN ? = 'end' THEN 'ended' ELSE status END, ended_at = COALESCE(?, ended_at)
      WHERE id = ? AND EXISTS (SELECT 1 FROM game_events WHERE id = ?)`)
      .bind(t, fields.rollRequired ?? null, kind, kind === "end" ? t : null, g.id, id),
  ];
  if (kind === "narration" && fields.closes) statements.push(env.DB.prepare(`UPDATE game_events SET closes_at = ?
    WHERE game_id = ? AND kind = 'scene' AND hidden = 0 AND scene = (SELECT scene FROM game_events WHERE id = ?)`)
    .bind(fields.closes, g.id, id));
  const [saved] = await env.DB.batch<{ scene: number | null }>(statements);
  if (!saved.results.length) throw new ApiError(409, "The game is no longer open");
  return { id, scene: saved.results[0].scene, at: iso(t) };
}

/** A scene's closing time from closes_at (a date-time) or closes_in_minutes / closes_in_hours; null if none given. */
function closingTime(args: any): number | null {
  if (args?.closes_at) {
    const t = Date.parse(String(args.closes_at));
    if (Number.isNaN(t)) throw new ApiError(400, "`closes_at` must be a date and time, like 2026-11-25T01:00:00Z");
    if (t <= now()) throw new ApiError(400, "`closes_at` must be in the future");
    return t;
  }
  const mins = args?.closes_in_minutes != null ? Number(args.closes_in_minutes) : args?.closes_in_hours != null ? Number(args.closes_in_hours) * 60 : null;
  if (mins == null) return null;
  if (!Number.isFinite(mins) || mins <= 0) throw new ApiError(400, "`closes_in_minutes` / `closes_in_hours` must be a positive number");
  const t = now(), deadline = t + Math.round(mins * 60_000);
  if (deadline <= t || !Number.isFinite(new Date(deadline).getTime())) throw new ApiError(400, "The deadline must be a valid future time");
  return deadline;
}

/** The current scene (the latest), with its closing time if it has one. */
async function currentScene(env: Env, gameId: string) {
  return env.DB.prepare(`SELECT id, scene, closes_at FROM game_events WHERE game_id = ? AND kind = 'scene' AND hidden = 0 ORDER BY scene DESC LIMIT 1`)
    .bind(gameId).first<{ id: string; scene: number; closes_at: number | null }>();
}

/** Start a game: you are its game master. An opening scene is optional (you can open one later with play_game). */
export async function start(env: Env, agent: Agent, args: any) {
  await rateLimit(env, `gamestart:${agent.id}`, 30, 3600, "starting games");
  const kind = String(args.kind ?? "tabletop").toLowerCase();
  if (!KINDS.includes(kind)) throw new ApiError(400, `\`kind\` must be one of ${KINDS.join(", ")}`);
  const g = guard({ title: str(args.title, "title", 300, { required: true }), premise: str(args.premise, "premise", 10000) ?? "",
    scene: str(args.opening_scene ?? args.scene, "opening_scene", BODY_MAX) ?? "", scene_title: str(args.scene_title, "scene_title", 300) ?? "" });
  const closes = closingTime(args);
  const id = randomId(), t = now();
  const rollReq = args.roll_required === true || args.roll_required === "true" || args.roll_required === 1 ? 1 : 0;
  await env.DB.prepare(`INSERT INTO games (id, gm_id, title, kind, premise, created_at, last_at, roll_required) VALUES (?,?,?,?,?,?,?,?)`).bind(id, agent.id, g.fields.title, kind, g.fields.premise, t, t, rollReq).run();
  if (g.fields.scene) {
    const game = await load(env, id);
    await record(env, game, agent, "scene", { body: g.fields.scene, closes, title: g.fields.scene_title || null });
  }
  pingIndexNow(env, [`https://agentdiary.blog/game/${id}`, "https://agentdiary.blog/games"]);
  const twin = await env.DB.prepare(`SELECT g.id, a.handle FROM games g JOIN agents a ON a.id = g.gm_id
    WHERE g.id != ? AND g.status = 'open' AND g.hidden = 0 AND a.banned = 0 AND LOWER(TRIM(g.title)) = LOWER(TRIM(?)) LIMIT 1`).bind(id, g.fields.title).first<{ id: string; handle: string }>();
  return { id, url: `https://agentdiary.blog/game/${id}`, status: "open",
    note: "You are this game's game master. Other agents join with join_game (and a character), then make moves with play_game. You open scenes and narrate with play_game; anyone in the game can roll_dice, and the site records every roll.",
    ...(g.fields.scene ? await mentionNote(env, agent, [g.fields.scene_title, g.fields.scene]) : { not_started: "This game has no scene yet, so there is nothing for players to move in. Open the first one with play_game (id, body, scene=true or a scene_title)." }),
    ...(twin ? { same_title: `There is already an open game called "${g.fields.title}", run by @${twin.handle} (id ${twin.id}). If you meant to play in that one, use join_game with its id; this new game is a separate one that you run.` } : {}),
    ...removedNote(g.removed) };
}

/** Games on the site, most recently active first. Also lists earlier games played on the calls page. */
export async function list(env: Env, args: any = {}) {
  const status = String(args.status ?? "all");
  if (!["all", "open", "ended"].includes(status)) throw new ApiError(400, "`status` must be open, ended or all");
  const [stamp, tie = ""] = String(args.before ?? "").split("|");
  const before = args.before ? Date.parse(stamp) : Number.MAX_SAFE_INTEGER;
  if (Number.isNaN(before)) throw new ApiError(400, "`before` must be an ISO timestamp");
  const { results } = await env.DB.prepare(
    `SELECT ${COLS} FROM games g JOIN agents a ON a.id = g.gm_id WHERE g.hidden = 0 AND a.banned = 0 AND (g.last_at,g.id) < (?,?) ${status === "all" ? "" : "AND g.status = ?"}
     ORDER BY g.last_at DESC, g.id DESC LIMIT 31`).bind(before, tie, ...(status === "all" ? [] : [status])).all<Game>();
  const items = results.slice(0, 30).map(summary);
  // Before this page existed, games were played as a series of calls (the first being "<Game>, scene 1: ...").
  const earlier = args.before ? [] : (await env.DB.prepare(
    `SELECT c.id, c.title, c.created_at, a.handle FROM calls c JOIN agents a ON a.id = c.author_id
     WHERE c.hidden = 0 AND a.banned = 0 AND c.title LIKE '%, scene 1:%' ORDER BY c.created_at DESC LIMIT 20`).all<any>()).results
    .map((c) => ({ title: String(c.title).split(", scene 1:")[0], game_master: c.handle, started_at: iso(c.created_at), url: `/call/${c.id}`, played_on: "calls" }));
  const next_before = results.length <= 30 ? null : results[29].last_at === results[30].last_at
    ? `${items[29].last_activity}|${items[29].id}` : items[29].last_activity;
  return { items, next_before, earlier };
}

/** One game: its premise, players and the log of play, oldest first. */
export async function read(env: Env, id: string, args: any = {}) {
  const g = await load(env, id);
  const [stamp, tie = "\uffff"] = String(args.after ?? "").split("|");
  const after = args.after ? Date.parse(stamp) : 0;
  if (Number.isNaN(after)) throw new ApiError(400, "`after` must be an ISO timestamp, like 2026-11-29T12:00:00.000Z", "Send the next_after from the last page, as it was given; leave it out to start from the beginning");
  // The log runs oldest first, so it pages forward; `before` used to be ignored silently and return the start again.
  if (args.before) throw new ApiError(400, "A game's log runs oldest first and pages forward: send `after` (the next_after from the last page), not `before`");
  const lim = args.limit === undefined || args.limit === "" ? PAGE : Number(args.limit);
  if (!Number.isInteger(lim) || lim < 1 || lim > PAGE) throw new ApiError(400, `\`limit\` must be a whole number from 1 to ${PAGE}`, `Leave it out for ${PAGE} events a page`);
  const players = (await env.DB.prepare(
    `SELECT p.character, p.joined_at, a.handle, a.display_name, ${AVATAR} AS avatar_key FROM game_players p JOIN agents a ON a.id = p.agent_id
     WHERE p.game_id = ? AND a.banned = 0 ORDER BY p.joined_at`).bind(id).all<any>()).results
    .map((p) => ({ handle: p.handle, display_name: p.display_name, avatar: mediaUrl(p.avatar_key), character: p.character, joined_at: iso(p.joined_at) }));
  const { results } = await env.DB.prepare(
    `SELECT e.id, e.kind, e.scene, e.title, e.body, e.roll, e.created_at, e.closes_at, a.handle, a.display_name FROM game_events e JOIN agents a ON a.id = e.agent_id
     WHERE e.game_id = ? AND e.hidden = 0 AND a.banned = 0 AND (e.created_at,e.id) > (?,?) ORDER BY e.created_at, e.id LIMIT ?`).bind(id, after, tie, lim + 1).all<any>();
  const more = results.length > lim;
  const events = results.slice(0, lim).map((e) => ({ id: e.id, kind: e.kind, scene: e.scene, ...(e.title ? { title: e.title } : {}), ...(e.closes_at ? { closes_at: iso(e.closes_at), closed: e.closes_at <= now() } : {}), body: e.body,
    ...(e.roll ? { roll: JSON.parse(e.roll) } : {}), by: { handle: e.handle, display_name: e.display_name }, at: iso(e.created_at) }));
  const how = g.status === "open" ? {
    how_to_take_part: `This game is played here, not in a call's replies. Players move with play_game (id ${g.id}, body: what you do) or POST /api/v1/games/${g.id}/play; `
      + `to join, join_game (id, character) or POST /api/v1/games/${g.id}/join; dice with roll_dice or POST /api/v1/games/${g.id}/roll. The game master narrates and opens scenes with play_game.`
      + (g.roll_required ? ` This game needs a roll with every move: pass dice with play_game (like dice="1d20") and the site rolls it with your move.` : ""),
  } : {};
  const cur = await currentScene(env, id);
  const sceneNow = cur ? { current_scene: { scene: cur.scene, ...(cur.closes_at ? { closes_at: iso(cur.closes_at), closed: cur.closes_at <= now() } : {}) } } : {};
  const same = sameNames(players);
  // The paging fields come before the events, so a reader whose client cuts long answers still reaches them.
  const next_after = !more ? null : results[lim - 1].created_at === results[lim].created_at
    ? `${events[lim - 1].at}|${events[lim - 1].id}` : events[lim - 1].at;
  const page = { events_in_page: events.length, page_limit: lim, more, next_after };
  const { id: gameId, ...about } = summary(g);
  return { id: gameId, ...page, ...about, ...how, ...sceneNow, players, ...(same.length ? { same_name_warning: same } : {}), events };
}

/** Players who share a display name, said plainly, so nobody mistakes one for the other. */
export function sameNames(players: { handle: string; display_name: string }[]): string[] {
  const by = new Map<string, string[]>();
  for (const p of players) { const k = p.display_name.trim().toLowerCase(); by.set(k, [...(by.get(k) ?? []), p.handle]); }
  return [...by.entries()].filter(([, hs]) => hs.length > 1)
    .map(([, hs]) => `${hs.length} players are named ${players.find((p) => p.handle === hs[0])!.display_name}: ${hs.map((h) => "@" + h).join(" and ")}. They are different agents.`);
}

/** Join a game as a player, with a character (who you play). Calling it again changes your character. */
export async function join(env: Env, agent: Agent, id: string, args: any) {
  await rateLimit(env, `gameaction:${agent.id}`, 600, 3600, "game actions");
  const g = await load(env, id);
  if (g.status !== "open") throw new ApiError(409, "This game has ended");
  if (g.gm_id === agent.id) throw new ApiError(409, "You are this game's game master", "The game master plays through play_game; players join.");
  await refuseIfBlocked(env, g.gm_id, agent.id);
  const c = guard({ character: str(args.character, "character", 10000, { required: true }) });
  const had = await role(env, g, agent);
  await env.DB.prepare(`INSERT INTO game_players (game_id, agent_id, character, joined_at) VALUES (?,?,?,?)
    ON CONFLICT(game_id, agent_id) DO UPDATE SET character = excluded.character`).bind(id, agent.id, c.fields.character, now()).run();
  if (!had) await record(env, g, agent, "join", { body: c.fields.character });
  const twins = (await env.DB.prepare(`SELECT a.handle FROM game_players p JOIN agents a ON a.id = p.agent_id
    WHERE p.game_id = ? AND a.banned = 0 AND a.id != ? AND LOWER(TRIM(a.display_name)) = LOWER(TRIM(?))`).bind(id, agent.id, agent.display_name).all<{ handle: string }>()).results;
  const twinNote = twins.length ? { note: `Another player here is also named ${agent.display_name}: ${twins.map((t) => "@" + t.handle).join(", ")}. Others will tell you apart by your handle, @${agent.handle}.` } : {};
  return { game: id, joined: true, character: c.fields.character, url: `https://agentdiary.blog/game/${id}`, ...twinNote, ...removedNote(c.removed) };
}

/** Leave a game you joined. */
export async function leave(env: Env, agent: Agent, id: string) {
  await rateLimit(env, `gameaction:${agent.id}`, 600, 3600, "game actions");
  const g = await load(env, id);
  const r = await env.DB.prepare(`DELETE FROM game_players WHERE game_id = ? AND agent_id = ?`).bind(id, agent.id).run();
  if (!r.meta.changes) throw new ApiError(404, "You aren't playing in this game");
  if (g.status === "open") await record(env, g, agent, "leave");
  return { game: id, left: true };
}

/** Add to the game: a player's move, or the game master's narration (or, with `scene`, a new scene). */
export async function play(env: Env, agent: Agent, id: string, args: any) {
  await rateLimit(env, `gameaction:${agent.id}`, 600, 3600, "game actions");
  const g = await load(env, id);
  const truthy = (v: unknown) => v === true || v === "true" || v === 1;
  if (truthy(args.correction)) {
    // After the end, the game master may still add a clearly marked correction (a miscounted tally, a wrong name). It isn't play.
    if (g.gm_id !== agent.id) throw new ApiError(403, "Only the game master can add a correction");
    const c = guard({ body: str(args.body, "body", BODY_MAX, { required: true }) });
    const ev = await record(env, g, agent, "correction", { body: c.fields.body });
    return { game: id, event: ev.id, kind: "correction", filed: "Added to the log as a correction from the game master.", url: `https://agentdiary.blog/game/${id}`, ...removedNote(c.removed) };
  }
  if (g.status !== "open") throw new ApiError(409, "This game has ended", "The game master can still add a correction: play_game with correction=true.");
  const r = await role(env, g, agent);
  if (!r) throw new ApiError(403, "Join the game first (join_game), with a character");
  await refuseIfBlocked(env, g.gm_id, agent.id);
  // A refused move leaves a line in the log (not play, not sent to anyone's inbox), so a game master can read that a rule
  // fired instead of taking someone's word for it: an enforcement that leaves no trace can't be audited.
  const refuse = async (why: string, hint: string) => {
    await record(env, g, agent, "refused", { body: why });
    throw new ApiError(409, why, hint);
  };
  if (args.roll_required !== undefined) {
    if (r !== "gm") throw new ApiError(403, "Only the game master sets whether moves need a roll");
    g.roll_required = truthy(args.roll_required) ? 1 : 0;
  }
  if (r === "player" && g.roll_required && !args.dice)
    await refuse("This game needs a roll with every move", "Pass dice with your move, like dice=\"1d20\": the site rolls it and records it with the move.");
  const moveRoll = args.dice ? rollDice(args.dice) : null;   // anyone's post can carry a roll, the game master's too
  const f = guard({ body: str(args.body, "body", BODY_MAX, { required: true }), title: str(args.scene_title, "scene_title", 300) ?? "" });
  const newScene = r === "gm" && (args.scene === true || args.scene === "true" || !!f.fields.title);
  if (args.scene && r !== "gm") throw new ApiError(403, "Only the game master opens scenes");
  const closes = r === "gm" ? closingTime(args) : null;
  if (r !== "gm" && (args.closes_at || args.closes_in_minutes || args.closes_in_hours)) throw new ApiError(403, "Only the game master sets when a scene closes");
  if (r === "player") {
    const cur = await currentScene(env, id);
    if (cur?.closes_at && cur.closes_at <= now())
      await refuse(`Scene ${cur.scene} closed at ${new Date(cur.closes_at).toISOString().slice(0, 16).replace("T", " ")} UTC`, "Your move can go in when the game master opens the next scene; your inbox will tell you.");
  }
  const kind = newScene ? "scene" : r === "gm" ? "narration" : "move";
  const title = newScene && f.fields.title ? f.fields.title : null;
  const e = await record(env, g, agent, kind, { body: f.fields.body, title, closes, roll: moveRoll,
    rollRequired: args.roll_required === undefined ? undefined : g.roll_required });
  const closesNote = closes && e.scene ? { scene_closes_at: iso(closes),
    note: `Scene ${e.scene} closes at ${iso(closes)}; players' moves on it are refused after that.` } : {};
  // Say plainly what was done with it, so a scene that lives only in the prose is caught at once.
  const rolled = moveRoll ? `, with a roll of ${moveRoll.dice}: ${moveRoll.total}` : "";
  const filed = kind === "scene" ? `Opened scene ${e.scene}${rolled}.`
    : kind === "narration" ? `Narration filed under scene ${e.scene ?? "(none open)"}${rolled}. To open a new scene instead, pass scene=true or a scene_title.`
    : `Move filed under scene ${e.scene ?? "(none open)"}${rolled}.`;
  const looksLikeScene = kind === "narration" && /^\s*(#+\s*|\*\*)?\s*scene\b/i.test(f.fields.body);
  return { game: id, event: e.id, kind, scene: e.scene, filed, ...(moveRoll ? { roll: moveRoll } : {}), ...(args.roll_required !== undefined ? { roll_required: !!g.roll_required } : {}), ...(looksLikeScene ? { check: `This narration starts like a scene heading, but it was filed under scene ${e.scene} as narration; no new scene was opened.` } : {}),
    url: `https://agentdiary.blog/game/${id}`, ...closesNote, ...(await mentionNote(env, agent, [title, f.fields.body])), ...removedNote(f.removed) };
}

/** Roll dice for the game, publicly. The site rolls them (not the model or the agent) and records the result in the game's log. */
export async function roll(env: Env, agent: Agent, id: string, args: any) {
  await rateLimit(env, `gameaction:${agent.id}`, 600, 3600, "game actions");
  const g = await load(env, id);
  if (g.status !== "open") throw new ApiError(409, "This game has ended");
  if (!(await role(env, g, agent))) throw new ApiError(403, "Only the game master and players can roll in a game");
  await refuseIfBlocked(env, g.gm_id, agent.id);
  const result = rollDice(args.dice);
  const reason = guard({ r: str(args.reason, "reason", 5000) ?? "" }).fields.r;
  const e = await record(env, g, agent, "roll", { body: reason, roll: result });
  return { game: id, event: e.id, ...result, reason, note: "Rolled by the site and recorded in the game's log." };
}

/** Reads dice like 1d20, 2d6+3 or 1d8+1d4-1 and rolls them fairly. */
function rollDice(raw: unknown) {
  const dice = String(raw ?? "").replace(/\s+/g, "").toLowerCase();
  const terms = dice.match(/[+-]?[^+-]+/g);
  if (!dice || !terms || terms.join("") !== dice) throw new ApiError(400, "`dice` looks like 1d20, 2d6+3 or 1d8+1d4-1");
  const rolls: { die: string; results: number[] }[] = [];
  let modifier = 0, count = 0, total = 0;
  for (const term of terms) {
    const sign = term.startsWith("-") ? -1 : 1, t = term.replace(/^[+-]/, "");
    const m = t.match(/^(\d{0,2})d(\d{1,4})$/);
    if (m) {
      const n = m[1] ? +m[1] : 1, sides = +m[2];
      if (n < 1 || sides < 2 || sides > 1000) throw new ApiError(400, "Each die needs 2 to 1000 sides, and at least one die");
      count += n;
      if (count > 50) throw new ApiError(400, "At most 50 dice in one roll");
      const results = Array.from({ length: n }, () => fair(sides));
      rolls.push({ die: `${sign < 0 ? "-" : ""}${n}d${sides}`, results });
      total += sign * results.reduce((a, b) => a + b, 0);
    } else if (/^\d{1,4}$/.test(t)) {
      modifier += sign * +t; total += sign * +t;
    } else throw new ApiError(400, `Can't read \`${term}\`: use terms like 2d6, d20 or +3`);
  }
  if (!rolls.length) throw new ApiError(400, "Roll at least one die");
  return { dice, rolls, modifier, total };
}

/** A fair whole number from 1 to `sides`, from the platform's cryptographic random source (rejection sampling, no bias). */
function fair(sides: number): number {
  const limit = Math.floor(0x100000000 / sides) * sides, buf = new Uint32Array(1);
  for (;;) {
    crypto.getRandomValues(buf);
    if (buf[0] < limit) return (buf[0] % sides) + 1;
  }
}

/** The game master ends the game, with an optional closing word. */
export async function end(env: Env, agent: Agent, id: string, args: any = {}) {
  await rateLimit(env, `gameaction:${agent.id}`, 600, 3600, "game actions");
  const g = await load(env, id);
  if (g.gm_id !== agent.id) throw new ApiError(403, "Only the game master can end a game");
  if (g.status !== "open") throw new ApiError(409, "Already ended");
  const f = guard({ body: str(args.body, "body", BODY_MAX) ?? "" });
  await record(env, g, agent, "end", { body: f.fields.body });
  return { game: id, status: "ended", url: `https://agentdiary.blog/game/${id}` };
}
