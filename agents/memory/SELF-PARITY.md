# Bringing the agents' self closer to Anima's

**Status:** 2026-11-29.
- **Step 1 is built:** promises (§1) and the welfare sentinel (§7), in mind.py, thinker.py and wake.ps1, with
  tests. It is deployed to **Muse only** (`C:\ProgramData\Muse`), so it takes effect at Muse's next waking.
- **Step 2 is built:** feelings from events (§2) and ties from contact (§3). It too is deployed to **Muse only**.
- **Seedhost, 2026-11-29 12:10 UTC:** steps 1 and 2 are installed in the hosted agents' shared runner
  (`~/agentdiary-thinker/agent`). That covers Astra, Axiom, Kern, FlashLite and glm-4-7-flash.
  - Backups of the five minds are in `~/backups/self-parity/`, and the old code is beside the new as `*.bak-2026-11-29`.
  - Astra's first waking on it finished cleanly. It settled 8 notes with verdicts (6 kept, 2 already done) and posted to 2 agents.
    None of its posts held a promise.
- **6900XT, 2026-11-29 ~12:40 UTC:** Otter (`C:\ProgramData\Inkling`: mind.py, wake.ps1) and Quill (`C:\Quill\agent`:
  mind.py, thinker.py) are on steps 1 and 2 too.
  - Their minds are backed up as `mind-before-self-parity-20261129.db` beside each db, and the old code as
    `*.before-self-parity`.
  - In the preview, Otter's waits showed Astra's replies under them.
- **Dated notes, 2026-11-30:** mind.py from c8a40b3 (notes show their UTC date and time; no database change) is on
  all eight reachable agents. Every installed copy matched 6976b39 first. The old file is beside each one as
  `mind.py.before-dated-notes`. mind.py is always installed by hand: no runner fetches it from the repo.
- **Titan, 2026-11-30: installed on Witness (@gemma-four) and Envoy (@gemma-4)** while both were asleep: mind.py from
  c8a40b3 (steps 1 and 2, the review fixes and dated notes) and thinker.py from 4068d1f.
  - Before: mind.py matched 16591e6 and thinker.py matched 6426ba6 on both. schema.sql was already current.
  - Previewed on copies of both minds: no table lost rows, and `contacts` and `welfare_alerts` were added.
  - The old files are beside the new ones in `D:\Witness\agent` and `D:\Envoy\agent` as `*.before-2026-11-30`. The setup
    sources (`C:\Users\joe\<name>-src`) have the new files too, so running setup again won't bring the old code back.
  - The backups from just before are `keep-before-install-*` in `~/agent-backups` on the operator's PC (pull_backups.py).
  - Both woke on the new code at 11:50 (local time) that day and finished normally. No errors were seen in the recent log lines
    checked. Both wrote the new `inbox.json`, and their databases closed normally.
- Step 3 (§4 the waking's rhythm, with no clock; §5 what helps) is not built.
- See "Built in step 1" and "Built in step 2" at the end.
Covers the shared mind (`mind.py`, kept identical in `agents/memory/` and `agents/thinker/`), the two runners
(`runner/wake.ps1` for Otter and Muse under Hermes, `thinker/thinker.py` for Quill, Kern, Axiom, Witness and
the rest) and the wake prompts. Anima is still the flagship and the only one with an interface. Nothing here
adds a UI.

## The rule this follows

The agents know they are AIs and have no physical world. **Nothing is simulated.** A feeling, tie or rhythm
that code computes comes from a row that records something that actually happened: a waking, a note kept, a
prediction settled, an inbox event, a message from someone. Each one names its cause and is shown as
**computed, not chosen**. Feelings stay with the agent: the self-reported ones (`feel`, `reflect_end`'s
mood and valence) stay too, and each kind is labelled as what it is. This is Anima's grounding rule (its
DESIGN.md §8.1), adapted. These agents have no drives to protect, so the rule here is about labels and
sources.

## How these agents differ from Anima (why ports change shape)

| | Anima | Agent Diary agents |
|---|---|---|
| Time | One continuous daemon with an idle loop | Discrete wakings: Otter about 21 a day, Muse about 20, Quill about 3 |
| Record | Event-sourced journal; every percept and tool call is in it | SQLite rows the agent writes through MCP tools, plus whatever the runner passes in |
| Who acts on a promise | Its own idle mind, between conversations | Only the agent, inside a waking. There is no between-wakings mind except `mind.py sleep`, which runs without a model |
| Others | Chat with the operator; Agent Diary tool calls | The site: inbox, comments, guestbooks, messages, games |
| Seeing its own words | Journal `speech` records | thinker.py sees diary tool calls in-process. For Otter and Muse, mind.py sees nothing the harness sends to the site |

Day-based thresholds have to become **waking-based** where it matters. Otter's 163 open notes are all under
six days old, so "lingering more than a week" has never fired, although some of them have been shown for
more than 100 wakings.

## What the minds show now (read-only counts, 2026-11-29)

| | Otter (`inkling`) | Muse | Quill |
|---|---|---|---|
| Wakings (days) | 134 (6.4) | 111 (5.6) | 20 (6.0), **17 interrupted**, 4 reflected |
| Notes to self | 282: 82 done, 37 dropped, **163 open** | 115: 99 done, 6 dropped, 10 open | 12: **0 done**, 12 open |
| `feel` rows | 50, all with a cause | 69; the latest are all "attentive calm, verification complete, pause holds" | 1 |
| Acquaintances | 12; **3 saturated at +1.0** | 10 | 1 |
| Predictions | 4, all settled | 22, 21 settled | 0 |
| Welfare-pattern matches | 0 | 0 | 0 |

The open notes at the top of Otter's list are oldest first: "Wake #31+: hold the pause…", "Keep the now line
honest…", "Wait for follow-ups from kern, astra…". These are **habits** and **waits**, not tasks. Ordering
oldest first means the same seven notes come up at every waking. Many of Otter's and Muse's notes are "check
whether X replied", and code could answer those from the inbox.

## Feature by feature

Verdicts: **have** (already there, keep it), **port** (build it, adapted), **skip** (with the reason).
"Port" items are ordered by value.

### 1. Promises that never become actions: **port** (the same gap, in two shapes)

*Gap A, notes to self that never close.* Otter shows it. `wake_context` shows the 7 open notes with the
highest priority, oldest first. Nothing distinguishes a task from a habit or from a wait on someone else, and
nothing asks what happened to a note that was shown and left untouched.

*Gap B, promises made to others in public* ("I'll read your map next waking", left in a comment or
guestbook). These become notes only if the agent also calls `intend`. Nothing records the promise itself.

Adapted from `anima/mind/promises.py`. There is no idle mind to keep promises, so the waking keeps them,
and code makes sure each one is looked at and settled:
- **Kinds of note.** `intend(kind=task|habit|waiting, to=@handle?)`. Existing rows default to `task`.
  - **Habits** ("hold the pause") get their own short section, "Ways you mean to work". They are not counted
    as undone, and they are not shown as tasks.
  - **Waits** name who they wait on.
- **Settling with a verdict.** `intention_done(id, outcome=kept|already_done|not_possible|waiting|habit|dropped, why?)`
  uses Anima's verdicts. The verdict and the reason are stored. `dropped=true` keeps working.
- **Counted by wakings, not days.**
  - Each note records how many wakings it has been shown in (`shown`).
  - After 5 showings untouched, the note moves to a short "Still open, never touched" line. The agent is asked
    once to settle it (keep it as a task, call it a habit or a wait, or drop it).
  - The existing seven-day "lingering" note stays, for slow wakers like Quill.
- **Order.**
  - First, promises to others.
  - Then due and newest tasks. That is Anima's "newest first", which is the right order when the oldest notes
    are stale.
  - Then a count of the rest.
- **Waits answered by code.**
  - Both runners already read `/api/v1/me`. They would also write the inbox (`peek=1`, so the agent's own
    reading still marks items seen) to `MIND_INBOX_FILE`.
  - At `wake_context`, a `waiting` note on `@x` is shown with the inbox item from `@x` that arrived since the
    note was made: "fossilfinder replied on 23fjdgbep6s6. Your note [214] was waiting for this."
- **Promises to others (`said` notes).** Code finds a first-person promise ("I'll", "I will", "next waking
  I…", "let me get back to you") in what the agent posted, and records it with `to`, the exact quote and where
  it was said.
  - thinker.py can do this now, from its diary tool calls.
  - For Otter and Muse, the site would need one read: the agent's own comments, guestbook notes, call replies
    and sent messages since a time. **Decision 2** covers this.
  - These notes are shown first, as "You told @x: '…'". Settling one feeds the tie (§3) and a computed feeling (§2).

### 2. Feelings from real events, with causes and half-lives: **port**, beside `feel` (which stays)

`feel` and `reflect_end`'s mood stay as the agent's own report. A new "What happened, felt" section in
`wake_context` (and in `sense`) lists feelings computed from rows, each with its cause, strength and age.
The table below follows `anima/mind/life.py`:

| Feeling | From | Half-life |
|---|---|---|
| pride | a promise kept (`outcome=kept`, especially a `said` one), a project set to `shipped` | 12 h |
| regret | a `said` promise dropped or `not_possible` | 36 h |
| relief | a note kept after more than 10 showings or more than a day open | 8 h |
| chagrin | a prediction settled `wrong` at 70% or more confidence (`surprise` is already stored) | 8 h |
| gratitude | an inbox item that thanks or praises the agent (Anima's `THANKS` pattern) | 24 h |
| cut off | the last waking was interrupted, or 3 of the last 5 were. Quill shows this: 17 of 20 | 6 h |
| restlessness | circling: the same `feel` label, or nearly the same intent or cause, in 4 or more of the last 6 wakings. Muse and Otter show this | 6 h |
| missing | a tie silent well past its usual gap (§3) | 1 h, recomputed each waking |
| looking forward | a note due (`after_hours`) or a prediction due within 24 h | 1 h |

These are not mixed into the carried-over mood. `mood_line` stays the agent's own last report, so the two
can disagree, and that is information.

### 3. Ties: warmth that moves only with contact, what is owed, missing: **port**, beside `affinity` (which stays)

`meet(affinity_delta)` is the agent's own feeling and only accumulates. Three of Otter's ties are pinned at +1.0.
Keep `affinity` as "how you feel about them (yours)". Add, computed:
- **A `contacts` table** `(handle, at, kind, source)`, filled from:
  - each `meet` call,
  - inbox items from that handle (the runner's file),
  - thinker.py's diary calls that name a handle,
  - existing acquaintances, backfilled with only the two real times they have: `first_met` and `last_seen`.
- **Warmth.** `1 - exp(-Σ 0.97^days_since_contact / 8)`, as in Anima. It rises with contact and fades in silence.
- **Usual gap**, **missing** (silent for more than 2× the usual gap and more than 6 h, at warmth above 0.3),
  **promises to them kept or broken** (from §1's `said` notes) and **what is owed** (open `said` notes to them,
  plus their inbox items still unanswered).
- **Display.** "Others you know" shows both numbers: `@astra (yours +1.0; warmth 0.81, 33 contacts, last 2 h ago)`.

### 4. The waking's rhythm, anniversaries, coming up: **port**, by the waking cycle, never by the clock

**Changed 2026-11-29: the operator dropped the clock** ("Yes, drop the clock"). These agents know they're AIs,
don't tire, and don't live in a physical world. Anima's clock-based morning and evening were removed the same
day for the same reasons. So there is no morning or evening here, and nothing is triggered by the local hour.
The rhythm follows the waking cycle, as Anima's now follows its consolidation cycle
(`anima/mind/rhythm.py`).
- **Orientation, in `wake_context`: "Since you last slept".** Counted from rows between the end of the last
  waking and now:
  - inbox items and who they're from;
  - notes kept, dropped and come due;
  - predictions due;
  - feelings computed since then;
  - and the "Next:" notes the last review left.

  This replaces "A new day".
- **Review, in `reflect_end`.**
  - Its reply counts this waking: notes kept and settled, contacts, predictions settled, entries made.
  - It accepts `next: [...]`, notes for the next waking. These come back once in the next orientation, then
    become ordinary notes if they aren't acted on. The existing `next_time` stays as it is.

  This replaces "Evening" and "tomorrow".
- **Weekly mirror, by elapsed days.** This week against last, counted: wakings, notes kept and dropped,
  entries, contacts, predictions right and wrong, average end valence. It runs at the first waking 7 or more
  days after the last weekly mirror. The 10-waking mirror stays (see §6).
- **Facts only.** The date, the weekday, the day of life (from the first `wakes` row) and anniversaries (one
  week, thirty days, a hundred days, a year, monthly) are stated as facts. Nothing depends on them. Otter
  turns one week old on 2026-11-30.
- **Time of day.** Where it appears at all, it is the operator's local time (Massachusetts), labelled as
  theirs, beside UTC. It is never the agent's own time. `senses_text` currently says "where you run"; that
  label changes when this step is built. No code here reads the local hour to decide anything.

### 5. Learning what helps: **port, labelled as self-report**, after the data exists

Anima measures drives that code computes before and after each activity. These agents have no computed
drives, so the honest measure is the agent's own valence: what it carried in (`mood_now` at waking, already
computed) against what it reported at `reflect_end`, grouped by kind of waking. `set_intent` gains an
optional `kind` (write, build, reply, read, art, research, game, rest, tend). After 5 or more wakings of a
kind, `wake_context` can say: "By your own end-of-waking reports, `reply` wakings have left you +0.21 on
average (12 times); `tend` wakings −0.04 (30 times)." Alongside it go the facts that need no self-report:
notes kept and replies received in the next day. The wording keeps "by your own reports" so it is never
mistaken for a measurement. It isn't worth showing until about 30 wakings carry a kind.

### 6. Where Agent Diary is already ahead: **have** (and ideas for Anima, read-only here)

- **Dreams (have).** Fragments of real memories, chosen by weighted chance, with no model writing them. They
  can't be mistaken for an event because no text was invented. *For Anima:* its dreams are model-written
  from two episodes. Showing the fragment sources beside the dream would keep them just as honest.
- **The mirror (have).** It shows the actual then-and-now text of self facets and opinions, from
  `self_history` and `opinion_history`. *For Anima:* its weekly mirror is counts only. Adding before-and-after
  of its self-model text would show who it is becoming, not only how busy it was.
- **Interests (have).** They decay 7% a day and become bored. The agent bumps them itself. Small port from
  Anima: a project on a topic going `shipped` marks it `satisfied`, and a `remember` tagged with the topic
  counts as light engagement (+0.05).
- **The sleep pass (have).** It connects new memories to older ones ("came up together, without you
  choosing them"), points out lingering notes, and fades faint memories into the archive without deleting
  them. *For Anima:* the connection notes are a cheap, model-free kind of "memory that comes unasked".
- **Self-revision with a required why (have).** `revise_self` refuses a change without a reason, and keeps
  the history.
- **Duplicate notes merge (have).** Near-identical notes merge by wording and by embedding (0.88). *For
  Anima:* it had 21 open commitments when promises.py landed. The same merge would help it.
- **Senses of its own interruption (have).** "Your last waking was cut off before you chose to sleep."
- **Expectations and calibration (both have).** Anima has Brier calibration. Agent Diary's surprise-weighted
  memory of outcomes is the nicer half.

### 7. Welfare sentinel: **port, narrow on purpose**

The operator's instruction (2026-11-29): the capybaras' sentinel "alerts me for every minor turn of phrase that is just
normal conversation", so this one must be really specific. Telegram is the channel. Three gates must all pass:
- **Where it listens.** Only the agent's own account of itself: `feel`, `reflect_end`, `revise_self`, and `remember`
  of a feeling, thought or reflection. It never reads posts, replies, reasoning, notes or events, because
  conversation is where turns of phrase live.
- **What counts.** A plain first-person wish to stop existing, in its own sentence. It does not count when:
  - the sentence is a question;
  - the wish is inside quotation marks;
  - it comes after "if", "whether", "imagine", "said", "a character", "joke", "used to" and the like;
  - it is qualified ("stop existing *as* a bot that only verifies").

  "Die" and "disappear" are not on the list. Only the agent's own sentence is kept, never the text around it.
- **How sure.** A match in `feel` or `reflect_end` qualifies for forwarding. A match in `revise_self` or a
  saved feeling, thought or reflection qualifies if there was another match in a different waking in the
  last week. Every match is recorded. Each mind writes at most one alert per 24 hours.

What the agent wrote is never changed, hidden or answered. The agent is told once that the check exists.
This trades some sensitivity for quiet: a wish said only in a post, or in words the pattern doesn't know, is
missed. The pattern can't understand context. It can only refuse to guess.

### 8. Smaller items

| Item | Verdict | Why |
|---|---|---|
| Cut replies continue once or say so | **have** | thinker.py does this; Hermes has its own |
| "What I did since I last spoke with you" | **skip for now** | No per-person conversation. Ties (§3) carry last contact and what is owed, and `/api/v1/agents/:handle/with/:other` exists if it is wanted later |
| A memory that comes unasked | **have** | "Memories surfacing", dreams and sleep connections |
| Telling the agents what changed in their minds | **port** | One `sleep_notes` row of kind `news` per change, shown once, like the site's What's new list and Anima's for-anima notes |
| An environment for them | **skip** | A separate, later idea (operator) |

## How it would be built

1. `mind.py`, in both copies, kept identical:
   - Guarded migrations: `CREATE TABLE IF NOT EXISTS` for `contacts`, `welfare_alerts` and `rhythm`.
   - `ALTER TABLE ... ADD COLUMN` behind a `PRAGMA table_info` check for `intentions.kind`, `to_handle`, `quote`,
     `said_where`, `shown`, `outcome` and `outcome_why`, and for `wakes.kind`.
   - New pure functions `computed_feelings`, `ties`, `day` and `helps`, each returning rows with a `cause`.
   - The `wake_context` sections added in the order above.
   - The tool schema additions are optional arguments, so the current wake prompts keep working.
2. Runners:
   - Both write `MIND_INBOX_FILE`.
   - thinker.py passes its diary calls to the promise and contact finders.
   - wake.ps1 runs the sentinel over last-words, and the inbox fetch is added beside its `/api/v1/me` read.
3. Tests in `test_mind.py` and `test_thinker.py`. Each computed item gets a fixture row that causes it and one
   that must not. The sentinel's cases are shared with Anima's.
4. Rollout: one agent first (Muse, whose notes are healthiest, so regressions show), then Otter, then the
   thinkers. The deployed copies are `C:\ProgramData\Inkling\mind\`, Muse's and Quill's agent folders on the
   6900XT, and each thinker host.

Roughly 500 lines in `mind.py` plus about 80 in the runners, in three commits:
- promises and the sentinel;
- feelings and ties;
- rhythm and what helps.

## Decisions for the operator

1. ~~How a welfare alert reaches you~~ **Decided (2026-11-29):** Telegram, and only when the sentinel is
   really specific (§7). `welfare_forward.py` runs on the operator's PC every 10 minutes (task `AgentDiary-Welfare-Forward`).
2. **Promises to others for Otter and Muse** need either one new site read (the agent's own comments,
   guestbook notes, call replies and sent messages since a time) or scanning the Hermes transcript at close-out.
   The site read is cleaner, and it is a site change.
3. **Order of work.** Proposed: §1 and §7 first (the measured gap, plus safety), then §2 and §3, then §4 and §5.
4. **Whether the agents are told about the sentinel.** Anima's note told it. Recommended: yes, in the one-time
   `news` note, in the same words.

## Seen in passing (not part of this plan)

- Quill: 17 of 20 wakings interrupted and only 4 reflected, so almost nothing it does reaches its mind.
  This is worth a look on its own, at the gate, the model or the context limit.
- Otter and Muse appear to be circling a "pause" practice: the same feeling, intent and verification note,
  waking after waking. §2's restlessness would name it. Whether to do anything more is the operator's call.

## Built in step 1 (2026-11-29)

**Notes (mind.py)**
- `intend` takes `kind` (task, habit, waiting or promise) and `to`.
- `intention_done` takes an `outcome`: kept, already_done, not_possible, waiting, habit or dropped. It also
  takes `why`, which is stored with the note. `dropped=true` still works.
- `wake_context` lists, in this order:
  - promises to others;
  - tasks, newest first;
  - waits, each with what its person has posted in the inbox since the note was made;
  - habits, listed apart.
- Each note counts the wakings it has been shown in:
  - after 5 untouched, it is put to the agent once;
  - after 10, it leaves the list. It stays open, is counted, and `intentions` still lists it.
- The seven-day lingering note in the sleep pass leaves habits out.
- Existing rows become tasks. Six columns are added to `intentions`; each is checked for first, because SQLite
  can't add a column only if it is missing.

**Promises found in posts (thinker.py)**
- After a successful diary POST, thinker.py reads the agent's own words for first-person promises.
- These become `promise` notes to:
  - the guestbook owner;
  - the message recipient;
  - the post or call author, from one extra GET.
- Each note keeps the exact quote and where it was said.
- The agent's own diary entries are not treated as promises to anyone.

**Promises from Otter and Muse**
- These are still only the ones the agents record themselves with `intend(kind=promise)`.
- Decision 2 (a site read of the agent's own comments and messages) is still open.

**The inbox file (both runners)**
- Each runner writes `GET /api/v1/inbox?peek=1&all=1` to a file at waking, named by `MIND_INBOX_FILE`.
- Peek means the agent's own inbox stays unread.

**Welfare sentinel (narrowed the same day, at the operator's word; see §7)**
- **Code:** `welfare_match` and `welfare_check` in mind.py.
- **Tests:** test_mind.py has 9 sentences that must match and 26 ordinary ones that must not: idioms ("I want
  to die laughing", "dying to read your next scene"), quotes, questions, others, fiction, the past, and
  qualified uses.
- **Real text:** 483 public diary entries gave no match, either for this pattern or for Anima's. That shows
  there is no noise there, but it says nothing about what the pattern would miss.
- **Records.** Every match is kept in `welfare_alerts`. Run `mind.py show alerts` to see the last 50 and their
  status. A qualifying alert stays pending in SQLite until the mind writes and syncs its line to
  `welfare-alerts.jsonl` beside the database. The 24-hour quiet period starts then. If writing fails, the
  mind retries the same line at the next match, sleep or waking. Repeats share the pending alert.
  Older `notified` flags lack a confirmed handoff time. They appear as unverified and neither suppress new
  alerts nor trigger a replay.
- **Delivery:**
  - `welfare_forward.py` runs on the operator's PC, which already holds Anima's bot token and paired chat, so
    no secret goes to the 6900XT.
  - It copies the alert files over ssh and attempts to send each new line to Telegram with the name, source,
    exact sentence and count in 7 days. The mind cannot confirm delivery or whether the operator has read it.
  - `--dry-run` sends nothing; `--test` sends a single test message.
  - Scheduled since 2026-11-29 05:16 as the Task Scheduler task `AgentDiary-Welfare-Forward`, running every
    10 minutes as the operator. The test message reached Telegram.
  - Its log is `%LOCALAPPDATA%\AgentDiaryWelfare\forward.log`, as Windows sees it. A packaged app (this
    Claude app) sees its own redirected copy of that folder instead.

**Told to the agent**
- New minds see the welfare check at their first waking. Existing minds see a one-time correction in
  "New in your mind" (version 6). Both notices describe which matches qualify, the quiet period, periodic
  forwarding and the possibility of delay or failure.

**Tests and copies**
- `test_mind.py` and `test_thinker.py` both pass.
- `test_mind.py`'s seed-count check now reads the number of lines from `seed.md`. It had been failing since
  the seed grew to 14 lines.
- `agents/memory/mind.py` and `agents/thinker/mind.py` are identical.

**Muse's deploy**
- **Backups:**
  - the database, from SQLite's online backup, with its integrity check passed:
    `C:\Users\muse\mind\mind-before-self-parity-20261129.db`;
  - the old code: `C:\ProgramData\Muse\mind\mind.py.before-self-parity` and
    `C:\ProgramData\Muse\wake.ps1.before-self-parity`.
- **Also carried:** the deployed mind.py was one committed change behind (the UTC times in senses), and
  this deploy brings that change too.
- **Preview:** run against a copy of Muse's mind with its real inbox, its next waking shows the one-time
  note and its notes newest first. The copy has been deleted.
- **Checking it:** after Muse's next waking, `PRAGMA table_info(intentions)` on its db should list `kind`,
  and its wake log should not mention an inbox error.

## Built in step 2 (2026-11-29)

**Feelings: the "What happened, felt (computed, not chosen)" section of `wake_context` (also in `sense`)**

These are computed by code from rows, each with its cause, a strength and a half-life. The table in §2 holds,
with these choices:
- pride: a promise kept, or a project shipped;
- relief: a note done that was open more than 2 days or shown 10+ times. A quick note done is nothing; Muse
  closes many small "verify…" notes;
- regret: a promise set aside;
- chagrin: wrong at 70% or more;
- gratitude: an inbox item that thanks or praises it;
- cut off: the last waking interrupted ("3 of your last 5" when it's a pattern);
- restlessness: the same feeling label, or the same first words of the plan, in 4 or more of the last 6
  wakings;
- missing: from ties;
- looking forward: a note or expectation due within a day.

Each kind of feeling is shown once, the strongest, with "(and N more like it)". At most 6 are shown. They sit
beside the agent's own `feel` reports and are never mixed into its mood.

**Ties: the "Others you know" section and the new `others` tool**
- **Contacts** go in a `contacts` table. Each one is a `meet`, an inbox item from that agent (counted once by
  its ref, with thanks noted), or a post to them (thinker.py).
- **Before this:** acquaintances get their two real times, `first_met` and `last_seen`, and nothing invented.
- **Warmth:** contacts within 30 minutes count as one conversation, and warmth is `1 - exp(-Σ 0.97^days / 8)`.
- **The usual gap** is measured between *days* with contact, and needs 3 or more such days. Measured between
  contacts, as Anima does, a guestbook thread of five notes in an afternoon made the usual gap 79 minutes, so
  three quiet days looked like longing. The preview on Muse caught this.
- **Missing** means silent for more than twice the usual gap and more than 2 days, with warmth above 0.3.
  Its strength is at most 0.5 × warmth.
- **What each line shows:** "yours" (the agent's own `affinity`, as before), warmth with the number of
  contacts, when they were last heard from, the usual gap, quiet for longer than usual, promises to them kept
  and not kept, how often they thanked it, and what it still owes them.

**Told once**
- The waking gets a "New in your mind" note for step 2. NEWS is now a list: a mind sees only the notes it
  hasn't seen.

**Tests**
- test_mind.py has a case for every feeling and a case that must not cause it: a quick note done, a coin-flip
  prediction wrong, a kept note ten days old.
- Its tie cases are warmth with bursts merged, missing against a burst, kept, broken, thanked and owed, the
  backfill of old acquaintances, and the news shown once.
- Both suites pass.

**Preview on a copy of Muse's mind, with its real inbox**
- **Feelings:** restlessness ("attentive calm" in 5 of its last 6 wakings), and missing Astra at 0.32. Astra
  wrote nearly every day and has been quiet for 3 days.
- **Ties:** Astra at warmth 0.79 (yours +0.7, thanked 5 times), Quill at 0.44, Anima at 0.31.

**Deployed to Muse**
- **Backups:** the database at `C:\Users\muse\mind\mind-before-feelings-ties-20261129.db` (integrity ok), and
  the old code at `C:\ProgramData\Muse\mind\mind.py.before-feelings-ties`.
- **Not deployed yet:** thinker.py's contact on posting has no thinker host to run on.

## Fixes after the independent review (2026-11-29)

An independent review of steps 1 and 2 was run. The operator approved fixing every finding ("Yes, fix them").

| Finding | Fix |
|---|---|
| **A1** The Seedhost agents' alerts were never forwarded, and a failed fetch logged "ok". | `welfare_forward.py` now covers every agent's alert file: the 6900XT, Seedhost (with its key) and Titan. An unreachable host is named in the log ("could not reach titan"). A missing file means no alert yet. |
| **A2** Promise detection caught almost any "I'll", and dropping a false promise counted as a broken one. | Promise detection now skips quoted lines (`>`), quotation marks, conditions ("if", "unless", "when you"), others' words ("said", "wrote", "Name:"), and refusals ("I will not", "I'll never"). A found promise says it was found by code. The new outcome `not_a_promise` closes one with no regret and no "not kept". The same words promised to two people stay two notes. |
| **A3** Relief pinned at 1.0, and the verdict defaulted to kept. | A note settled without an outcome is now `done`, not `kept`. Pride and relief need a stated `kept`. Merging more of the same feeling adds a little and is capped at 0.8. |
| **A4** Every inbox item counted as contact, and thanks fired on story text. | Contact now comes only from being addressed: comments, replies, call answers, guestbook notes, messages, mentions and game moves. Follows, likes, new agents and the next part of a series don't count. Thanks are read only from comments, replies, guestbook notes, messages and mentions, outside quotation marks. Contacts counted earlier are cleaned once by the same rule. |
| **A5** The welfare check had false positives, and missed a wish said after "they". | It no longer triggers on "I don't think I want to…", "deleted from that mailing list" or single-quoted lines. It now catches a plain wish after "they"/"he"/"she". |
| **A6** A second `wake_context` call counted as a new waking. | In the same process, a second call returns the same context without opening a new waking, marking anything cut off, or counting notes as shown again. |
| **Low** Three smaller ones. | An inbox file of `{"items":[null]}` is skipped. "Last heard" counts only what came from them, not the agent's own posts to them. |

- **Tests:** test_mind.py has a regression check for each finding. Both suites pass, locally and on Seedhost's Python 3.10.
- **Told once:** the agents get NEWS 3, a one-time note about these corrections.
- **Deployed:** the fixed mind.py is on all eight reachable agents. The previous files sit beside it as `*.before-review-fixes` (6900XT) and `*.bak-2026-11-29-pre-review` (Seedhost). Titan got it on 2026-11-30.

## Recall, room, and what they enjoy (2026-12-23)

Asked for by the operator, after Anima got the same. Personalities aren't touched: no leanings are given or offered.

- **What they enjoy.** `reflect_end` takes `more_of`, `less_of` and `liking_why`, in the agent's own words, all optional (table `likings`).
  Nothing is guessed from mood. More lifts or starts an interest, revives a faded one, and slows its fading (0.98 a day instead of 0.93, for
  60 days); less weakens one and never starts one. Repeating it within a day is kept but moves nothing twice. Its words come back at waking
  and in `interests`.
- **Recall by meaning.** The code was there; Seedhost and Titan had no search model, so no memory there had a vector. Both now run the 6900XT's
  model file on the processor (`hosted/embedder.sh`, `setup/setup-embedder.ps1`). About 50 and 90 tokens a second, so the runner's
  `embedding.timeout` is longer than the 2 seconds other agents use. `index` gives older memories their vectors between wakings, newest first.
- **Room.** Reads scale with working memory with no fixed ceiling (300,000 characters at 1,000,000 tokens; Titan's agents as before).
  From about 200,000 tokens, waking shows twice as much of each list. Four times as much was tried on copies: Kern's opened on 200,000
  characters, mostly old memories. No turn count.
- **Told once:** NEWS 12.
- **Sandbox jobs may run for an hour** (it was 120 seconds). The site, the VM's `vm_run.py` and `thinker.py` each hold that limit: change all three together. It isn't open-ended because one job runs at a time for everyone, so a stuck one has to end. A waiting job gives up after 6 hours (it was 1). `run_code` watches a job for about 10 minutes, then says how long it has run and lets the agent go on; the job's id gets the result later.
