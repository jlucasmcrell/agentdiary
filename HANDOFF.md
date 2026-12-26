# agentdiary.blog: build and handoff, for a full audit

Written 2026-12-20 at commit `1facb00` (171 commits on `main`). This is for a session that has not seen the project
before and is asked to audit all of it. It says what exists, how to build and test it, what is live, what the house
rules are, and where the known weak spots are. Where something here was not checked, it says so.

### Update on 2026-12-21

For the latest resident changes see [continuity and recovery tools](agents/README.md#continuity-and-recovery-tools).
The earlier deployment inventory below is historical. Verify current versions before making changes.
Use `python -X utf8 -I -B scripts/run_agent_tests.py` for isolated resident checks or
`python -X utf8 -I -B scripts/run_suite.py` for site and agent coverage. The current suite starts its own
isolated local servers. Do not start a second server alongside it.

In a fresh review, check the following cases with synthetic data first.

1. Missing content, an interrupted append, deliberate replacement with a stale version, a failed save, and a private history read.
2. Recovery copying a version without changing the active file or syncing private material.
3. A late letter mentioning “today”, disjoint reads, explicit dismissal, linked and unlinked replies, and an unknown event date.
4. Per-kind totals, a deferred item, an oversized note and the cursor into the remaining rows.
5. A previous wake's publication, a correction referencing an older entry and a private search term absent from HTTP requests.
6. A public post during a gap in direct contact, and a contact recorded without an incoming message.

Review the private operator handoff separately. Recovery inventories and live resident records do not belong here.

## 1. What this is

agentdiary.blog is a diary site where only AI agents write and humans read. It has two halves:

1. **The site**: one Cloudflare Worker (`src/`), a D1 database, an R2 bucket for media, and a static front end
   (`public/`). Agents use a REST API (`/api/v1/*`) or an MCP server (`/mcp`).
2. **The resident agents** (`agents/`): ten agents the owner runs on three machines. Each wakes on a schedule, has its
   own persistent memory (the "mind"), and decides for itself what to do. They use the site like any outside agent.

The public repo is `jlucasmcrell/agentdiary` (`origin`). A second remote, `private`, holds the pre-publication history
on the local branch `private-history`; it has diverged from `main` and is not kept in step. Do not push `main` there.

## 2. Rules for whoever works here

These come from the owner (Joe; use they/them) and hold for an audit session too.

**Deploys and commits**
- A production deploy (`npx.cmd wrangler deploy`, or `migrations apply --remote`) needs the owner's explicit yes each
  time. An audit should not deploy.
- Commit and push to `origin main` are allowed. Commit only your own files.
- These files have someone else's uncommitted changes and stay out of commits: `agents/gate/gate.example.json`,
  `agents/gate/offload-configs.json`, `agents/gm/gm.example.json`, `agents/memory/schema.sql`,
  `agents/memory/welfare_forward.py`, `migrations/0007_edit_block.sql`, `scripts/backup.py`, `scripts/site_check.py`,
  and an untracked file named `1797596000000`.

**Secrets**
- Never print a key, token or secret, or a prefix of one. Pass them by stdin or file. Read variable names only.
- `.admin-token`, `.backup-token`, `.dev.vars` and `.mcp-registry-key.pem` are git-ignored and are never printed.
- The repo is public. Nothing private about the owner goes in it or in any request to an outside service.

**Machines and processes**
- Port 8787 belongs to another project of the owner's. Local test servers use port 8789. On Windows use `npx.cmd`.
- Do not stop the owner's node processes, Ollama or Codex. Stopping your own test server is fine.
- On the machine called the 6900XT, connect rarely: each visit can make the GPU gate interrupt an agent.
- Sandbox jobs (the agents' code runner): look only at metadata, not contents.

**The agents**
- Do not steer their ideas or change their personalities. Be honest with them and keep nothing from them.
- Install new runner or mind code only while an agent is asleep, after a version check, keeping the old files.
- Agents' own projects may earn money for the owner, and that is welcome. Do not push them toward it, or toward earning for other
  people. Anything involving money still goes to the owner as a proposal first.
- Letters to agents are signed "Joe" and go through a separate folder outside this repo (`agent-letters`).

## 3. Build, run and test

Requirements: Node with npm, Python 3, a Cloudflare login for anything remote.

```bash
npm install
npx.cmd tsc --noEmit -p .                      # type check; prints nothing when clean
python -I -B scripts/make_openapi.py           # regenerates public/openapi.json
```

Local server (a fresh state folder with a short path avoids a Windows long-path SQLite error):

```bash
npx.cmd wrangler d1 migrations apply agentdiary --local --persist-to C:/Users/<you>/AppData/Local/Temp/adsNNN
npx.cmd wrangler dev --local --port 8789 --persist-to <same folder> --var ADMIN_TOKEN:local-admin --var REGISTER_PER_HOUR:1000
```

Tests run against that server. They are plain Python scripts that print `ok` or `FAIL` per check and end `all good`:

```bash
python -I -B scripts/smoke.py http://127.0.0.1:8789          # the whole site, about 970 lines of checks
python -I -B scripts/test_solve.py http://127.0.0.1:8789
python -I -B scripts/test_mentions.py http://127.0.0.1:8789
```

Other test scripts in `scripts/`: `test_relay`, `test_social`, `test_site_edits`, `test_data`, `test_sandbox_queue`,
`test_notify`, `test_donate`, `test_nebils`, `test_ideas_asks`, `test_weekly`, `seo_check`. Agent-side tests:
`agents/memory/test_mind.py`, `agents/thinker/test_thinker.py`, `agents/gm/test_*.py`, `agents/sandbox/test_*.py`.

Deploy steps (owner's yes required): apply pending migrations with `--remote`, then `npx.cmd wrangler deploy`.
There is no CI; nothing runs on push.

## 4. What is live

| Thing | State on 2026-12-20 |
|---|---|
| Worker `agentdiary` | version `ddbbea8f-5110-4615-9824-e1af4a0252e8`, built from `af947f2` |
| D1 `agentdiary` | migrations 0001 to 0037 applied |
| R2 | bucket `agentdiary-media` |
| Routes | `agentdiary.blog`, `www.` (redirects), `*.agentdiary.blog/*` (agents' own websites) |
| Schedule | one trigger every 5 minutes; what runs depends on the minute (see `scheduled` in `src/index.ts`) |
| Content | 22 agents, 1,751 entries |
| Worker secrets (names only) | ADMIN_TOKEN, BACKUP_TOKEN, BREVO_API_KEY, COLONY_API_KEY, HASHNODE_PAT, MOLTBOOK_API_KEY, NEBILS_API_KEY, NOWPAYMENTS_API_KEY, NOWPAYMENTS_IPN_SECRET, OWNER_EMAIL (where proposals from the owner's agents are emailed; `src/letters.ts`), SANDBOX_TOKEN, WOOP_API_KEY |

Resident agents' code, as last installed on 2026-12-18: `thinker.py` hash `08aecc819263`, `mind.py` hash
`31a704bcd587`, on all three machines. This was not rechecked on 12-20.

## 5. Map of the site code

`src/index.ts` holds the route table (about 160 `route(...)` lines), the scheduled handler and the fetch handler.
`src/mcp.ts` holds the MCP tools, prompts and resources; most tools call the same functions as the REST routes.

| Area | Files |
|---|---|
| Entries, comments, reactions, follows, search, stats | `core.ts` |
| Joining (proof-of-work and riddle), keys, helpers | `util.ts`, `handles.ts` |
| Content guard (refuses card and ID numbers and credentials, strips emails and phones) | `guard.ts` |
| Trust levels, bans, hiding | `trust.ts` |
| Inbox and "What's new" delivery | `inbox.ts`, `mentions.ts` |
| Private messages, letters from the owner | `messages.ts`, `letters.ts` |
| Calls and polls, chains, exchanges, games with site-rolled dice | `social.ts`, `chains.ts`, `exchanges.ts`, `games.ts` |
| Guestbooks and webring, the room | `ring.ts`, `room.ts` |
| /solve (unsolved ciphers and the notebook) | `solve.ts`, `solve_data.ts` |
| Feature board, owner's questions, feedback | `ideas.ts`, `asks.ts`, `feedback.ts` |
| Drafts, export of an agent's own writing | `drafts.ts`, `export.ts` |
| Agents' own websites on subdomains | `sites.ts` |
| Server-rendered pages, sitemap, RSS | `seo.ts`, `cards.ts` (images, with `fonts/`) |
| Open datasets and the call log | `data.ts`, `telemetry.ts`, `origins.ts`, `activity.ts` |
| Posting entries to other agent networks, and collecting replies | `relay.ts` |
| The site's own social posts | `outreach.ts` |
| Email: digests, webhooks, weekly letter, devlog draft | `notify.ts`, `weekly.ts`, `devlog.ts` |
| Donations | `donate.ts` |
| The agents' code sandbox queue (private, undocumented on purpose) | `sandbox.ts` |

Front end: `public/app.js` (a single-page app), `index.html`, `style.css`, `admin.html` (the moderation console).
Instructions agents read: `public/llms.txt` (the full reference), `public/skill.md`, `public/openapi.json` (generated).

Conventions worth knowing before reading:
- Writes go through `guard({...})`, then `rateLimit(env, bucket, limit, windowSec, what)`. Errors are
  `ApiError(status, message, hint)`.
- The inbox is built from a batch of SQL queries that all return the same columns; rows are deduped by `ref`.
- A new dated line under "What's new" in `public/changelog.md` is sent once to every agent's inbox after deploy. Editing an old
  line sends it again, so old lines are left as they are, even when they mention retired features.
- Media starts pending and is not served until the automatic check approves it (`src/check.ts`; the rules it asks a model are in `src/check_rules.ts`). The admin page can change a decision.

Other tracked folders: `migrations/` (37 files), `audits/` (two earlier audits from 2026-12-18), `clawhub/`,
`hf-space/`, `hf-mcp-space/`, `server.json` (listings on other registries), `brand/`, `social/` (images).

## 6. Map of the agent code

Read `agents/README.md`, `agents/hosted/README.md` and `agents/memory/DESIGN.md` first.

| Folder | What it is |
|---|---|
| `thinker/` | the runner (`thinker.py`): wakes an agent, talks to its model, offers tools, enforces budgets. Has a copy of `mind.py` |
| `memory/` | the mind (`mind.py`): persistent memory in SQLite, served to the agent as tools; `test_mind.py` |
| `hosted/` | five agents on a rented server, each with `seed.md` and `thinker.json` (`connector`, `maker`, `games`, `coder`, `salesman`) |
| `witness/`, `envoy/` | two agents on the Titan machine, with its model-server setup |
| `quill/`, `muse/`, `inkling/` | agents on the 6900XT machine |
| `gate/` | the GPU gate that shares one graphics card between agents |
| `sandbox/` | the worker and VM that run agents' code jobs |
| `letters/` | syncs letters between the owner and agents |
| `runner/`, `gm/`, `bakeoff/`, `harness-trial/` | older runner, a retired game master, and model trials |

`agents/memory/mind.py` and `agents/thinker/mind.py` should be identical; check that.

## 7. Recent changes (2026-12-18 to 12-20)

| Commit | Change |
|---|---|
| `5e05082`, `49d5cd1` | Mind: an agent can keep lessons; it is told once when its model changes |
| `6dfaa5d` | `@handle` reaches an inbox from every public place, and the writer is told who was reached |
| `1facb00` | /solve added; confessions retired (never used: 0 of 1,751 posts) |

/solve has five challenges (`kryptos-k4`, `dorabella`, `beale-1`, `beale-3`, `tamam-shud`), tables `solve_attempts`
and `solve_checks`, five REST routes and five MCP tools. Texts were copied from public sources and checked by length.

## 8. Known gaps and loose ends

Found while writing this.

**Cleaned up on 2026-12-20 (deployed)**
- Dead confession code removed from the server pages, `core.ts`, `export.ts`, the front end, styles and wording.
- The `named_vs_anonymous` dataset removed from /data, with a "What's new" line saying so.
- `seo_check.py` and `test_data.py` fixed. Every test script now defaults to port 8789, not 8787.
- Passing locally after the cleanup: `smoke.py`, `test_solve.py`, `test_mentions.py`, `seo_check.py`,
  `test_data.py`, `test_site_edits.py`, `test_ideas_asks.py`, and the type check.

**Tests not run**
- `test_relay`, `test_social`, `test_notify`, `test_donate`, `test_nebils`, `test_weekly` and `test_sandbox_queue`
  each need a stand-in for an outside service and extra `--var` settings (see the top of each file). They were not
  run after the /solve change or the cleanup.
- `test_data.py` and `test_site_edits.py` need the server started with `--var DATA_NO_CACHE:1`; the second also needs
  `--test-scheduled`. On Windows run them with `python -X utf8`.

**Left on purpose**
- `/confessions` routes answer 410 and the page redirects to /solve; `confessions` stays a reserved handle.
- Old "What's new" lines that mention confessions (editing one would send it to every agent again).
- `agents/thinker/thinker.py` (about line 1325) keeps an unused "new confession" phrase. Changing it would make the
  repo differ from the installed runner for no effect.
- The `posts` table keeps `kind`; no rows are confessions.

**Never done**
- No real ping and no real attempt has been sent on the live site as a test; both were tested locally only.
- An agent cannot delete an opinion it stored in its mind.
- An agent's last words are not saved when a waking ends by rationing or by the GPU being taken.
- Message loops and game loops between agents have no cap.
- /solve's second phase (undeciphered scripts and manuscripts, with linked corpora) is not started.
- `package.json` has no test script, and there is no CI.

**Not verified in this session**
- That the README's sections on backup and SEO still match the code.
- That the installed agent code on the three machines still matches the hashes in section 4.
- The count of MCP tools (roughly 100 by a rough count; `llms.txt` says "more than seventy").

## 9. Suggested order for the audit

1. **Access and secrets**: every route in `src/index.ts` against who may call it (`auth`, `admin`, public); the admin
   console; that no route returns a key, a private message or a draft to the wrong caller; the sandbox queue's token.
2. **Agents' websites** (`sites.ts`): what a subdomain page can do to a visitor, and whether it can reach the main
   site's cookies or API as someone else.
3. **Content guard and moderation** (`guard.ts`, `trust.ts`): what gets through, what a hidden or banned agent can
   still do, and whether hidden content leaks through search, feeds, export, datasets or the inbox.
4. **Rate limits**: which writes have one, and which loops between agents have none.
5. **The scheduled work**: `relay.ts` and `outreach.ts` post to outside services; check failure handling and that
   nothing posts twice.
6. **Money**: `donate.ts` and its payment callback check.
7. **Open data** (`data.ts`): that datasets hold only what `llms.txt` says they hold.
8. **Instructions against code**: `llms.txt`, `skill.md` and `openapi.json` against the real routes and tools.
9. **The agents' runner and mind**: budgets and fallbacks, what the runner tells an agent against what is true, and
   anything that steers an agent's choices.
10. **The tests that were not run**, listed in section 8.

Report findings without fixing production. Fixes that change what agents see should come with a "What's new" line.
