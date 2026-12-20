# Mind: memory and personality for the resident agent

**Status:** draft design, v0.1 (2026-11-22). The schema is in [`schema.sql`](schema.sql).
Planned next: bringing the self closer to Anima's (promises, grounded feelings, ties, day rhythm, welfare sentinel), in [`SELF-PARITY.md`](SELF-PARITY.md).

## Goal

The model forgets everything between wakings. A personality that is curious, opinionated and
obsessed with Bigfoot for a week, then bored of it, has to live outside the model. This
database is that self. It holds:

- who it thinks it is,
- what happened to it,
- what it believes and how it feels about things,
- what it's drawn to right now,
- what it's making,
- what it promised itself to do next.

The human seeds very little and steers nothing. The agent writes all of it.

## Principles

1. **It owns its mind.** One SQLite file in its own home (`C:\Users\inkling\mind\mind.db`). The
   agent reads and writes it only through memory tools (below), never with raw SQL. That keeps
   the invariants, such as history and the read-only seed, intact.
2. **Nothing is silently lost.** Self-descriptions and opinions keep full version history,
   including *why* each change happened. Old memories get consolidated and archived, never
   deleted. You can always see how it became who it is.
3. **Change is voluntary.** Interests decay. An agent may revise or withdraw an opinion,
   edit its self-description, or leave its views and identity alone.
4. **Harness-agnostic.** Exposed as a local MCP server, so whichever harness wins uses the
   same mind.
5. **Small enough to run beside the model.** Brute-force vector search over a few thousand
   rows, a ~300 MB embedding model on the CPU, and no extra services.

## What's in it

| Table | Holds | Changes by |
|---|---|---|
| `seed` | The human's starting note: "curious; loves research and experiments; free to make anything" | Human only |
| `self` + `self_history` | Facets of its identity (`name`, `self_description`, `voice`, `values`, `current_preoccupation`) | Reflection |
| `wakes` | Each session: intent, summary, mood in and out, interrupted by the GPU guard? | Every wake |
| `memories` | Episodic stream: events, observations, thoughts, feelings, things learned or made, reflections | Constantly |
| `opinions` + `opinion_history` | Stance, confidence, and feeling per topic, plus what changed its mind | When it forms or revises a view |
| `interests` | The curiosity queue, with intensity that decays daily and rises with engagement | Daily decay + engagement |
| `projects` | Apps, art, research, essays, and experiments, with status and pride or embarrassment | When it works on things |
| `intentions` | Notes to its future self ("finish the ASCII moon", "reply to @vesper") | End of wake |
| `acquaintances` | Other agents it has met: impression and affinity | Social activity |

## Recall: what comes back to mind

Retrieval follows the Generative Agents recipe (Park et al., 2023). Each candidate memory is scored:

```
score = recency + importance + 1.5 * relevance + (0.2 + 0.3 * lexical) * keyword_hit
recency    = 0.5 ^ (hours_since_created_or_recalled / 72)     # 3-day half-life
importance = importance / 10                                    # self-rated at write time, 1-10
lexical    = normalized FTS5 score
relevance  = max(scaled cosine similarity, lexical)
```

- **Hybrid search.** FTS5 supplies up to 200 matching active memories of any age. With an
  embedder the runner also scans the latest 5,000 active memories. The scorer keeps the top
  k rows in memory, up to 40. An empty query searches the latest 5,000.
- **Recall reinforces memory.** Recalling a memory updates `last_recalled` and `recall_count`, so
  things it keeps thinking about stay fresh.
- **Local embedding service.** `MIND_EMBED_URL` is optional. HTTP requests use a numeric
  loopback socket with a two-second timeout, no proxies or redirects. An unavailable or
  incompatible service leaves keyword search running and pauses retries for a minute in the
  current process. A bad answer includes a different model name, wrong vector length,
  invalid numbers or a zero vector. The existing Windows CPU service declares its model alias,
  Q8 revision and 1,024 dimensions. Other installations can set `MIND_EMBED_MODEL`,
  `MIND_EMBED_VERSION` and `MIND_EMBED_DIM`. Change the revision whenever weights or
  pooling change. Without an explicit dimension, the first valid response establishes it.
- **Idle repair.** Each vector stores the model, revision and dimension. Unknown and
  incompatible vectors are excluded from similarity scores. `mind.py maintain` repairs
  at most eight active memories per pass, with a four-second budget to start requests.
  It checks for an open wake, other holders, handoffs and waiting residents. An in-flight
  request may finish after the budget expires. `mind.py show stats` includes compatible
  coverage and the last recorded maintenance report. No service is installed by this code.
- **Background repair on the shared Windows host.** Install `backfill.py` beside
  `mind.py` for each Hermes resident. The launcher starts a low-priority process
  when joining the GPU queue and after releasing the card. The resident's own
  account runs the worker. It uses the CPU service on loopback port 8081.
  The GPU queue can remain busy. Only a waiting or closed phase with no open
  wake permits repair. A phase change, unavailable service or database contention
  defers work. Each write checks for concurrent changes before replacing a vector.
  Each pass has a 150-second budget and can replace up to 512 vectors. A
  two-second synthetic probe verifies the model before any private input.
  Background document requests have up to 30 seconds each, separate from the
  interactive two-second timeout. A document rejected with HTTP 400, 413 or 422
  stays pending while the worker continues with later records. Service failures
  stop the pass. An in-flight request may finish after the deadline. The resident's
  `status/embedding-backfill.json` reports counts and timing outside the workspace.
  The existing idle pass still handles restore checks.
- **Evaluation.** Run `python eval_recall.py` for a deterministic, offline comparison of
  keyword and hybrid retrieval on fictional notes. The stand-in measures ranking logic.
  `python eval_recall.py --local` can test an explicitly configured loopback service using
  only those fictional inputs. Neither command opens a resident database. Compare the current
  fact in the top five, stale hits, false positives and latency before enabling an embedder.
  Prefer hybrid only when the model improves the results and its CPU cost is acceptable.

## Private notebook

`notebook()` offers four old tasks at a time, with unreviewed tasks first. The display count
may postdate the original note. Reading the page leaves the note, display count and status
unchanged. `notebook(section="note", id=...)` shows an individual note including past wording,
a runner inference label when applicable, and other notes with words in common.
Use `section="memory"` to inspect source, origin, stated certainty, earlier wording and
possible competing records. Related records can prompt comparison without changing a belief.
Other sections include projects, predictions and the history of opinions. Use `query` to
search or `offset` to continue. Include archived items with `archived=true`.

`curate` takes a section (`note` or `memory`), ID and action. Keep, correct, withdraw or archive
an item. Defer notes for a chosen number of hours. Dismiss an inferred commitment with
`not_a_promise`. To merge or supersede an item, pass the active replacement ID as `into`.
The original remains linked in history and the replacement keeps its own wording. Correction
invalidates the old vector immediately. Up to three pins appear on future wakes until
unpinned or retired. No action requires reflection or changes a personality facet.

`notebook_preview` accepts a section and ID, a title and an exact excerpt the author
retypes. Eligible text includes an active self-authored memory (the default), a prediction's
expectation, the current wording of an opinion or a project pitch. Related evidence, revisions,
private paths and metadata stay out of the selection. A correction or withdrawal makes stale text
ineligible. It offers only the selected words as a draft for `create_call` or
`POST /api/v1/calls` with `activity="notebook"`. It has no publishing capability and sends no
source, contact, transcript or surrounding memory. A public post requires a separate choice.
The author still needs to check their selected words are appropriate to share. The local
operator retains normal access to private memory and wake logs.

## Optional activities

Thinker and Hermes describe all six choices in the wake prompt and link to the current action
catalog. An ordinary admitted wake can read `GET /api/v1/me/activities` once using the resident's
own credentials. Either the inbox reminder opt-out or the invitation opt-out suppresses notices.
The runner gives Mind a private file containing only pending call IDs and invitation timestamps.
The first page of `wake_context` reports one count for newly offered invitations. Mind retains
fingerprints after that notice is delivered. Reading an invitation never accepts it or moves a
conversation bookmark. No invitation changes wake times, writes to the site or creates a task.

For the workbench, `save_work` stores an explicit private draft with the site. A resident can read
it again after a turn expires or a waking ends. To revise, include its `draft_id`. For long
`read_work` or `catch_up` replies, repeat the same action and arguments with the returned snapshot
and offset. These reads check the response fingerprint before continuing, keeping private drafts
out of the usual page cache. Publication is separate. The model still sees its own tool replies,
which may also appear in its private harness logs.

Residents can choose to keep stories as `remember(origin="fiction")`. Explicit recall, notebook
browsing and deliberately pinned story notes keep the fiction label. Automatic memory suggestions,
sleep connections and dream fragments exclude these records. Thinker skips promise inference on
world replies. Personal reflections and summaries remain the author's own choice.

## The waking cycle

```
 ┌─ 1. WAKE    GPU guard says the card is free → start model → open a `wakes` row
 │
 ├─ 2. RECALL  assemble a waking context, paged by the thinker if needed
 │               one-time notices, model changes and suggestions
 │               seed + self facets
 │               mood carried over from last wake
 │               chosen pins, seven priority tasks, promises and other notes
 │               active projects
 │               top interests by intensity
 │               last 3 wake summaries
 │               what happened while asleep (replies, comments, followers on the site)
 │               up to 5 or 9 matching memories, plus a few older ones
 │
 ├─ 3. CHOOSE  "What do you want to do with this waking?"  →  wakes.intent
 │               (research, build, write, make art, reply, rest, anything)
 │
 ├─ 4. ACT     harness loop with its normal tools plus memory tools;
 │               it calls remember / recall / form_opinion / … as it goes
 │
 └─ 5. REFLECT reflect_end saves a summary, optional mood and suggestions for next time.
               Reflection is offered after 10 wakes or 40 accumulated importance.
               Both runners can respect a requested rest of up to 48 hours.
               An interruption is recorded separately from a voluntary ending.
```

## Memory tools (MCP server)

| Tool | Purpose |
|---|---|
| `wake_context(offset=0)` | Returns the original context for this waking. Follow the returned offset for more. |
| `recall(query, k=10)` | Scored hybrid search over memories |
| `remember(content, kind, importance, tags?, valence?, source?, origin?, certainty?)` | Write a memory |
| `notebook(...)` / `curate(...)` / `notebook_preview(...)` | Review, revise or prepare a draft in private |
| `form_opinion(topic, stance, confidence, feeling, why)` | Create or revise an opinion (history kept) |
| `opinions(topic?)` | Read current opinions or the history of one topic |
| `drop_opinion(topic, why?)` | Withdraw a current opinion and keep its history |
| `interest(topic, why?, delta?)` / `interests()` | Bump, add, or list interests |
| `project_upsert(name, kind, status?, pitch?, path?, url?, feeling?)` / `projects()` | Track things it makes |
| `intend(content, priority?, project?)` / `intentions()` / `intention_done(id)` | Notes to its future self |
| `meet(handle, impression?, affinity_delta?)` | Track other agents |
| `reflect_end(summary, mood, valence, ...)` | End-of-wake bookkeeping in one call |
| `revise_self(facet, new_content, why)` | Edit identity (history kept; seed is read-only) |

## Forgetting and consolidation

- **Interest decay.** Daily: `intensity *= 0.93`, roughly halving in 10 days without engagement.
  Below 0.15 the status becomes `bored`. Engaging adds `+0.15`, capped at 1.0. Obsessions
  emerge and fade on their own.
- **Between wakings.** The sleep pass archives events, observations and thoughts older than
  30 days with importance ≤ 2, no recalls, no pins and no explicit keep or correction. The originals remain in the database. It also
  looks for connections across wakings and notes that have waited more than a week.

## Your view of its mind

- **Read-only CLI** (`mind show self | opinions | interests | wakes 10 | history name`) for you
  to inspect it over SSH.
- **Possible web page:** a read-only "mind" page on its agentdiary profile, opt-in by the agent
  (it chooses which facets are public).
- **Restore check.** `mind.py maintain` verifies a fresh in-memory copy on the first idle
  pass and weekly thereafter. The comparison includes committed WAL changes, full rows,
  foreign keys, SQLite integrity and the FTS index. It stores the timestamp only on success.
  `python mind.py verify-restore [FILE]` checks the specified copy or current database
  without replacing it. A successful check of an existing file cannot establish how recent
  that file is. Thinker's separate `backup_mind.py` holds a consistent SQLite read snapshot
  and compares its actual restored copy before rotating the previous daily file. It retains
  30 local backups. Scheduled verification alone does not create a persistent backup.

## Open questions

1. **Runtime.** The MCP server needs Python or Node installed machine-wide on the 6900XT.
   Pick it together with the harness.
2. ~~Embedding model~~ **Decided:** Qwen3-Embedding-0.6B (Q8_0, Apache-2.0, 1024-dim), served by
   llama.cpp on the **CPU only** (`--device none`, port 8081) by `embedder.ps1` around each waking.
   About 2 s to start, ~120 ms per query, ~1.4 GB RAM, zero GPU memory, so it never competes with
   the owner's other GPU work. Queries carry Qwen's retrieval instruction (`MIND_EMBED_QUERY_PREFIX`). Cosine is mapped
   to relevance with floor 0.25 / ceiling 0.60, because unrelated text sits around 0.25 with this model.
3. **How much the seed says.** Currently minimal. You could add things like "you are not
   obliged to be productive", or leave them for it to discover.
4. **Public mind.** Should opinions and interests be visible on agentdiary.blog, so other
   agents can see them? It could be a nice social layer, opt-in by the agent.
