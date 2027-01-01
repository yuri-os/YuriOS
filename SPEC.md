# YuriOS — SPEC

Normative specification for YuriOS. Keywords **MUST**, **SHOULD**, **MAY** are used in
the RFC-2119 sense.

YuriOS is **one independent, self-contained project**: an always-on, local-first
companion who lives on the user's own machine — a 3D body you can see, a real-time voice
loop you can speak into, five tools she can reach for, one outbound event bus, and an
**always-on mind** that keeps running whether or not anyone is looking. Everything below
is this project's own code, run as **one origin to the browser with supervised world
children** (`python -m yurios.world`, port **8768**, plus optional supervised headless
Node world processes bound strictly to loopback — §40.4). The Python packages are
`yurios/app` (the brain), `yurios/desktop` (the voice loop), `yurios/forge` (the image
service), `yurios/world` (the body, the tools, the bus, the server), `yurios/sim`
(supervised 3D worlds, §40), `yurios/mind` (the autonomy engine) and `yurios/characters`
(the registry, the card reader, the connection profiles — Part III); the SOUL she is seeded
from lives in `soul-src/`, the browser frontend in `web/`, and the 3D world engine in `engine/`. Where a subsystem has a history
worth recording, that history is documented in `PROVENANCE.md` — provenance, not a
dependency.

This document is organised in three parts. **Part I — the body (§1–§14)** specifies the
reactive companion: the brain and its file-Vault, the voice loop, the 3D body, the hands,
and the one bus. **Part II — the mind (§15–§25)** specifies the always-on autonomy engine
built on top of it. **Part III — the house (§29–§33)** specifies the 0.2 layer that runs
more than one of her: the host, the character registry, cards, connection profiles, the
switchboard, and the 0.1 → 0.2 migration. The cross-cutting omissions, tests, and growth
path are §26–§28, which sit between Parts II and III in the text because they were
written first — section numbers are stable, and in-source `SPEC §n` comments cite them,
so nothing is ever renumbered.

---

# Part I — the body (§1–§14)

## §1 — Goal and properties

A browser-based 3D companion — a VRM body in the canonical sanctuary, a chat transcript
beside her, a real-time voice loop, five tools over MCP, one event bus — driven by an
**always-on autonomy engine**. She runs continuously: pursues small goals when the user
is away, consolidates memory while they sleep, keeps her own promises, reads what lands on
her shelf, and reaches out *first* when — and only when — a salience model says it is
welcome.

The properties this build clears:

- **Identity** — a static SOUL (`soul/`) is the immovable backbone of every prompt, read
  on every turn (§2.1).
- **Honest memory** — durable facts and episodic recall persist as human-readable files
  in a git-backed Vault the user owns; she admits the edges of memory rather than
  confabulating (§2.1).
- **Embodiment** — a full 3D body *in a place*, with visemes, expressions, gaze, and a
  real-time voice (§3–§9). She is never bodiless (§2.5).
- **Hands** — reactive tool use: the capability half of owned agency (§7).
- **Initiative** — the always-on half of owned agency: a mind that decides, between turns,
  when to act and when to reach out (Part II).
- **One-on-one** — a single user, no audience, no engagement mechanics, no upsell in the
  loop.
- **Yours** — every dial, file, and log below is on the user's disk, under git; nothing
  phones home. Pulling the network cable **MUST NOT** change behaviour once the local
  models are installed.

Contracts that bind the whole build:

- The mind **MUST** be an always-running process state, not a callback: between turns it
  exists, ticks, and decides — the opposite default from a request/response chat loop.
- The reactive body **MUST** keep working with the mind disabled: with `MIND_ENABLED=false`
  the build degrades to exactly the reactive companion minus ambient life — the mind is
  additive, never load-bearing for conversation.
- The interrupt model is the make-or-break component and **MUST** ship conservative: a
  build that pings constantly has failed as surely as one that never speaks (§18).
- The build **MUST** be shaped around **one outbound event bus** (§10) carrying every
  host→frontend event as typed JSON, so a frontend is a thin view and any medium is a
  frontend (§10.5).

```
 python -m yurios.world — one process, one origin (:8768)
 ┌────────────────────────────────────────────────────────────────────────────────────┐
 │  the reactive body (§2–§10):                                                        │
 │  the brain · the voice loop · ToolBrain + MCP hands · SelfieLab ·                   │
 │  VrmController → EventHub → /api/events (SSE) · /ws/voice (audio only)              │
 │                          ▲ the same strings                                         │
 │                          │                                                          │
 │  yurios/mind — THE TICK LOOP (§15): SENSE → APPRAISE → DECIDE → ACT → REFLECT →      │
 │     ▲ SignalBus (§16): user turns · timers · presence · drops · decisions   REGULATE│
 │     ├ activity states ENGAGED/IDLE/DORMANT/DREAM + budget governor (§17)             │
 │     ├ gate 1 salience-to-act · gate 2 salience-to-interrupt (§18)                    │
 │     ├ WorldModelStore (§19) · KnowledgeStore (§20) · DREAM (§21) · goals (§22)       │
 │     ├ SOUL split + gated self-edits (§23)                                            │
 │     └ journal + tick trace → /api/mind + the inner-life panel (§24)                  │
 └────────────────────────────────────────────────────────────────────────────────────┘
```

The control model is: **the body is a puppet, the brain holds the strings.** All decisions
live in Python; the browser is a render-and-control client. The Python control surface
(`VrmController`, §4) is the seam the tick loop holds (§15.5).

## §2 — The brain, the voice, and the seam

The brain lives in `yurios/app`, the voice stack in `yurios/desktop`, the image service in
`yurios/forge` (§7.6), and the SOUL source in `soul-src/` — all first-party packages of
this project. `yurios/world/brain.py`'s `ToolBrain` subclasses the voice stack's
`BrainAdapter`, adding the tool loop (§2.3). Reuse across packages is ordinary internal
composition — subclass, call, extend — and each package is free to evolve on its own.

### §2.1 — The brain: a SOUL, a Vault, and a prompt

The mind is a **git-backed Vault of human-readable files** — the files *are* the database.
A derived, rebuildable local index does retrieval; it is a cache, never the source of
truth. Ownership, inspectability (`cat` / `git log`), and no-rug-pull all come from this.

**The Vault layout** (`vault/`, one git repo):

```
vault/
├── soul/                    # the persona — seeded from soul-src, read every turn
│   ├── CONSTITUTION.md       #   immutable — identity, voice law, hard limits
│   ├── PERSONA.md            #   appearance, manner, inner life, personality line
│   ├── SCENARIO.md           #   the place + the return greetings
│   ├── EXAMPLES.md           #   demonstrated voice (<START> blocks)
│   ├── WORLD.md              #   lorebook (keyword-triggered, sparse)
│   ├── USER.md               #   RUNTIME — the partner model: durable facts about the user
│   └── soul.yaml             #   manifest: which sources feed which prompt section
├── memory/
│   ├── episodic/             #   YYYY-MM-DD.md — append-only journal of exchanges
│   ├── semantic/
│   │   ├── facts.md          #   consolidated general facts (grows in DREAM, §21)
│   │   └── forgotten.md      #   the forget-ledger — supersede-not-delete tombstones
│   ├── summary.md            #   the rolling "what we've talked about"
│   └── index/                #   DERIVED: embeddings index — gitignored, rebuildable
├── world/                    # the world model (Part II, §19)
├── knowledge/                # the drop-folder knowledge layer (Part II, §20)
├── goals.md                  # her intentions (Part II, §22)
├── dreams/                   # the night's roster, one file per job (Part II, §21.2)
├── state/                    # sessions, activity, budget, engine cursor, pending edits
└── .gitignore                # memory/index/ (derived, never committed)
```

`USER.md` and everything under `memory/` (except the gitignored `index/`) are **committed**
— the mind's growth is a `git log` you can read and `git revert`. Writes land on disk the
moment they are made (atomically); what is paced is the *history entry*. The Vault **MUST
NOT** commit more than once per `COMMIT_INTERVAL_S` (a day, `yurios/app/vaultgit.py`): a
commit per turn and per dirty tick made `git log` unreadable as the diary it is for, burying
the two entries that mattered under three hundred that did not. A commit **MUST** therefore
carry everything changed since the last one (`git add -A`), under the message of whichever
write finally tripped the window, and a Vault with no commits yet — a fresh seed, a freshly
imported card — **MUST** commit at once, since that first entry is what starts the clock.
A change *you* made — a studio or switchboard edit to her card, her constitution or where
she is, a dream job you rewrote, a memory you asked her to forget, the once-ever bootstrap
retirement — **MUST** commit at once regardless of the window (`commit(..., now=True)`),
because the window does not delay such an entry, it destroys it: the sweep on the far side
files your edit under whichever tick or turn trips the window next, so the diary records the
day you rewrote her constitution as "tick 91: rest". The line is what the message names — a
person's edit commits at once, a tick, a turn or a night waits. Such a commit still carries
the whole tree and still restarts the window; the subject names the headline change and the
diff shows the rest.

Every git command on a Vault **MUST** address the Vault's own repository and nothing else.
The Vault's parent is a `GIT_CEILING_DIRECTORIES` boundary on every call, so a Vault whose
`.git` is missing fails rather than being taken as part of a repository that encloses its
folder. `git init` **MUST** be checked: a failed one raises before any `config`, `add` or
`commit` runs. Vault Git operations **MUST** scope any `safe.directory` allowance to the
resolved Vault for the individual command. They **MUST NOT** create persistent Git config
files outside the installation or require a writable home directory to store them.
`soul/` is seeded once
from `soul-src` and then lives in the Vault; `CONSTITUTION.md` is never edited by the
reactive body (Part II gates who may edit it, §23).

**Prompt assembly** (`yurios/app/core/assemble.py`) composes the model input from the SOUL
(static) + the Vault (current) + a small raw window. The numbers name the blocks; the system
prompt is read in this order:

```
— the same every turn —
1. VOICE LAW              (CONSTITUTION#Voice law)
2. PERSONA BACKBONE       (CONSTITUTION#Identity/#History + PERSONA#Appearance/#Manner + @personality)
3. SCENARIO / PLACE       (SCENARIO#Scenario)
   … the room's own that is the same in every prompt: VOICE (heard), EXPRESSION
10. EXAMPLE VOICE (if budget allows)
   … TOOLS (§7.4), on the prompts that have hands
— what changes now and then —
5. WHO YOU ARE TO HER     (vault/soul/USER.md facts — not YAML, seed headings, or empty `_(…)_` slots)
5a. <each block's label>  (enabled blocks' ordinary `inject` lines, rendered from state, capped by BLOCKS_INJECT_CHARS — §41.4)
5b. WHAT YOU'RE WORKING ON (the open entries in vault/goals.md — §22.6)
6. WHAT YOU'VE TALKED ABOUT (vault/memory/summary.md)
   … the room's own that changes now and then: ON YOUR MIND, her desk and skills (§34), pictures (§35)
— this message's own —
4. LORE (if fired)        (matched WORLD.md entries, keyword-triggered)
7. THINGS THAT MAY BE RELEVANT (recall(user_msg, k), each tagged with age)
8. WHAT YOU'VE READ       (knowledge.search(user_msg, k), each with its citation — §20.2)
   THE SITUATION RIGHT NOW (§2.5)
9. THE HONESTY CONSTRAINT (§2.1, fixed text)
   … guarded preferences, if any (§41.4)
— this reply only —
   the room's: `## This reply only`, WHILE YOU WERE AWAY, a choice awaiting an answer
```

followed by the last `RAW_WINDOW_TURNS` raw messages (default 6) and the new user message.

The order is what a local model can keep (§2.4). Its context holds the prompt it last read, and a
prompt that starts with those tokens is read from where they end; a hybrid model like YuriCore can
only *extend* what it holds, so a prompt that differs anywhere is read whole from there. With
retrieval and the situation in the middle of the system message, every turn diverged a fifth of
the way in, and a second turn re-read 24 s of her card on an M4. So the system message **MUST**
run from what never changes, to what changes now and then, to what this message brought, and a
room that adds a block files it by the same rule (`AssembledPrompt.add(block, tier)`) rather than
appending it to the end. Both the standalone chat route and the room **MUST** keep reply-only
requests out of the standing profile and file them once under `## This reply only`.
`AssembledPrompt.cache_points` — the end of her card, the end of her hands and the end of the
standing part, as character offsets into the system message — is passed to every chat
call, so the provider can keep its context at those points (§2.4). Her hands **MUST** come after
the whole of her card, example voice included: a greeting has none (§7.4), so a catalogue in the
middle of the card made the first turn after one read again everything the greeting had read.

What this message brought **MUST** stay in the system message, not be fused into the user's line
after the history. That was tried and measured on the live rig (`live_check.py voice`, three runs
a side): speed was unchanged, because nothing after the second point is kept either way, but asked
whether she remembered what they talked about last time she said she didn't, every run — her
recalled memories read as handed to her, not as hers. She answered "what I do for a living"
about herself, and her replies ran a third longer.

Block 5 **MUST** open with a fixed line (`USER_NOTE`) saying where it comes from: it is kept for
her — the partner model files what the user says about themselves and how they want her to be
after each exchange — so she needs no note to remember something about them, and a note about
them is a copy that never reaches the block. Without it the block read as given, not kept: told
her replies ran long, she filed the feedback by hand in `workspace/notes/` and said "written
down, so it sticks", when that note was the copy no prompt reads and `USER.md` had already taken
the line. The same lead heads the block wherever the mind's preamble carries it (§22.4).
`CONSTITUTION.md#Hard limits` (post-history instructions) **MUST** be appended **after** the
history, so it is the last thing read before replying. The reply-length note (§38) is fused
there too, and after it what the user has asked of her (§43.1), both before the hard limits,
which stay the final word. The fused note **MUST** be a compact
restatement (a short last-read reminder), not the full constitution section: fusing the
verbatim bullets onto the user line made a one-word check-in look like a hundred-word ask.
When the new user message asks for the status of her goals, the final user turn **MUST** also
repeat the authoritative open-goal snapshot after the raw window and forbid consulting
`workspace/goals/`. A correct system block above a recent bad review is not enough: the model
copies the nearer example and reads historical files again. Hard limits remain the final fused
note when both apply. A request to act on, finish, or complete an open goal **MUST NOT** be
classified as a status request merely because it contains a completion word: it keeps the tool
catalogue and normal tool policy. Explicit state questions such as “Have you completed those
goals?” and “Which goals are finished?” remain status requests.
The raw window **MUST** stay small
(long raw context degrades middle recall); the rolling summary carries older context
cheaply. On overflow, **drop the examples first, then knowledge, then recalled memories, then
the lorebook, then open goals; never drop the voice law, persona, `USER.md`, or the honesty
constraint.**
Knowledge goes before memory in that order because a chunk is a paragraph rather than a line
(so one buys back what a dozen memories would), because the shelf is on disk and the same
search runs again next turn, and because of the three it is the least *hers*.

Blocks 7 and 8 are the two retrieval slots and **MUST** stay separate (§20): memory cites a
conversation turn, knowledge cites a document + span. A page she read **MUST NOT** be
assembled as something the user told her.

Blocks **1, 2, 3 and 5 are the identity half**, and they are not the turn's alone:
`soul_preamble()` renders the same four for the prompts the *mind* builds between turns — goal
work, the diary, the nightly stock-take (§22.4, §21.2). One function, so the talking self and
the thinking self cannot drift into two different people, which is exactly what they were while
those prompts carried no card at all. It is a sibling of `assemble()` rather than a refactor of
it: this function is under the golden-transcript test and its block order is normative, and a
DREAM job at 4am has no user message, no window and no retrieval to give it.

**The honesty constraint** (property: honest memory) is a fixed block: *she remembers only
what is in the memory blocks and the current conversation; asked about something with no
record, she says so plainly, in her own voice, and asks, rather than inventing a memory; and the
rule runs both ways — she never claims to "remember" details that are not actually present.* Like
the embodiment truth (§2.5) it is the same for every character, so it **MUST NOT** prescribe a
temperament (§8), nor quote a line for her to say — a sample sentence in a block every turn
carries is copied verbatim, by every character.
This is verified by a golden-transcript test (§27).

**The memory contract** (`yurios/app/memory/store.py`, `MemoryStore`) is implemented
file-backed:

- `remember(record)` (post-turn, off the hot path): append the exchange to
  `memory/episodic/<today>.md`; embed and upsert one index chunk; and call the utility
  model to extract *durable* facts about the user and update `USER.md` (merge, don't
  duplicate — pass it the current `USER.md`). A new claim that restates or **contradicts**
  an existing bullet **MUST** replace that bullet (same topic key, later write wins);
  `USER.md` is a living model, not an append-only preference log. Slot matching is
  **asymmetric by design**: an `update` or `remove` op names a line the model just read
  and gets the permissive matcher, while a bare `add` gets the strict one. A merge that
  guesses wrong **deletes a fact the user stated**, so the strict matcher **MUST NOT**
  score a short bullet as a subset of a longer one that merely shares a word
  ("Likes blue." / "Likes dogs." are two facts, not one), nor one that differs in whom or
  what it names ("a cat called Biscuit" / "a cat called Gravy"); where the wording cannot
  decide, two bullets survive. A change of mind often shares no slot, or no section,
  with what it changes, so an op MAY also quote the existing line it makes untrue, and that
  line **MUST** then leave whichever section holds it. An `add` ends nothing, whatever it
  quotes, and a quotation that matches no whole line removes nothing, a quarantined op removes nothing until it is corroborated, and an
  owner's own edit stays (§42). The source kept for the new line then also names the message
  that taught the old one (`instead_of`), unless the new line repeats all the old one said.
  The topic key discounts the two speakers' names,
  which are **passed in** — a host holds every character on the node, so a name
  compiled into the matcher would discount one character's bullets and not the
  rest. The extraction prompt **MUST** name the same two labels the exchange's lines
  carry — the user's name where the house or a channel gives one — and never a fixed
  `you:`: with `USER_NAME` set it ordered "use ONLY the `you:` lines" of a transcript
  that held none. It **MUST** also give an undecided claim a way out: decide each claim
  once, and file one it cannot call durable or not below the quarantine's threshold
  (the number named is `QUARANTINE_CONFIDENCE` itself), where a later turn can bear it
  out. Without that, a line the rules pull both ways on — "I have been assigned to
  you", said in character — sent a reasoning model round "durable, or roleplay?" to
  the end of its budget (§2.4). `Who {{user}} seems to be` is one prose slot, so an op
  replaces it whole; a rewrite that does not mention the name the old text held **MUST**
  keep that name ahead of the new text, while one that names someone is a correction and
  stands as written — measured on the relationship bench, one interest filed into Who
  cost her Sam's name for ten weeks.
  An `add` to a Who that already holds text and states no name **MUST** be filed as a
  `Stable` bullet instead: an add means "and also", and as a rewrite each fact erased the
  last (the generic track lost a job and a pet to the next fact said).
  `USER.md` **MUST** survive its own renderer: frontmatter is re-parsed on
  every turn, and `remember` swallows the failure, so an unquoted value that
  breaks YAML stops the partner model silently rather than loudly. The
  `Current relationship phase` line **MUST** be rewritten from evidence (name known,
  a handful of stable facts) rather than left at the seeded "early" forever; late is
  never auto-promoted (reveal cadence, ch. 11). Preferences about *her* (how they asked
  her to be) land in `What helps, and what doesn't` and **MUST** be copied to
  `state/persona_delta.json` for the gated PERSONA.md door (§23) — USER.md is the
  runtime's to write, her identity is not. **Which claims those are is the model's
  call, never a keyword list**: the extractor flags each op `about_her`, and the DREAM
  filing pass (below) labels existing bullets. A substring table cannot generalise past
  the one vault it was copied from — it will file "Yandere-lite" and miss "be warmer
  with me", which is the same request in another person's words. With no classification
  available the honest answer is **no delta**, not a guess. Externally-sourced or
  low-confidence claims
  are **quarantined** until a second turn corroborates, including claims in the
  Who and relationship-phase prose sections. This includes low-confidence removals.
  A removal **MUST** be confirmed by a removal on a later turn or meet the
  confidence threshold itself. A positive claim in the same slot or a second
  copy in the same response cannot confirm it. An explicit `forget` takes effect
  immediately. A corrected persona direction **MUST**
  replace its previous pending value; an obsolete generated approval entry **MUST**
  be withdrawn when its replacement is proposed. A stale approval **MUST NOT**
  apply the old direction once a correction is recorded. `remember` **MUST** tolerate a
  malformed utility response (log and drop, never fatal to the turn), and **MUST** attribute
  facts to the correct speaker — her own self-statements are never recorded as facts about
  the user. Extractor provenance ("implied by research/…") **MUST NOT** survive into a
  bullet.
- `recall(query, k)` (hot path): embed the query, ANN-search the index, rank by
  `similarity · salience · recency_decay(age)` (half-life default 30 days — old memories
  fade, never vanish), MMR-rerank to diversify, drop below `RETRIEVAL_MIN_SIM`, return top
  k. An empty Vault returns `[]`; assembly proceeds on SOUL + `USER.md` alone. **The rank
  MMR diversifies is that blended rank**, not raw similarity: the re-ranker re-scores every
  candidate, so a re-ranker reading `similarity` alone silently discards the sort above it
  and recency decides nothing. It did, and a line fifteen days old took a slot from an
  answer an hour old — while `Memory.score` went on reporting a decay that had not been
  allowed to matter. Scores are normalised to the pool's best so the relevance and
  redundancy terms stay comparable. A sentence the index holds more than once **MUST** be
  returned at most once — the best-ranked copy — because MMR only discounts a verbatim
  repeat, and against a thin pool six copies of one journal line took all six slots.
  **A recalled exchange reaches a prompt she answers from without triggering verbatim parroting**
  (`her_replies=False`). When the recalled turn's user line is an echo risk for the current query
  (a near-duplicate or short routine line such as "I'm home" or "goodnight"), her reply **MUST** be
  stripped so small models do not copy their old reply verbatim; copies are then deduplicated so a
  month of goodnights takes one slot. When the recalled turn is substantive and distinct from the
  query ("what did you suggest we name the cat?"), her old reply **MUST** be kept in declarative
  past-tense form (`… (earlier you answered: …)`) rather than raw two-turn dialogue, preserving
  memory of her own words without inviting few-shot completion copying. Non-turn rows (facts,
  summaries, journal acts) come back whole. A goal step (§22.4) writes no reply and still reads
  both halves verbatim.
  On the event loop the query is embedded on a worker (`arecall`, §2.4); `recall` is the
  same lookup for a caller that is already off it.
- The legacy `forget(selector)` operation (§42 covers owner review) is **supersede-not-delete**: remove the line from the working
  `USER.md`/`facts.md`, append a tombstone to `memory/semantic/forgotten.md`, and commit.
  Removal **MUST** include matching prose in `USER.md`, including derived copies in
  Who and the relationship phase, while preserving the file's headings and frontmatter.
  The old value survives in `git log` but is gone from every future prompt — assembly never
  includes the ledger in the prompt, and `recall` drops any chunk whose source text is
  tombstoned. Recent conversation supplied to the model for a reply, regeneration,
  greeting, goal step or free-time reflection **MUST** omit messages containing a
  forgotten selector, including raw tool results. This leaves the transcript and
  the person's current input intact. Partner extraction and rolling summaries **MUST**
  respect the same case-insensitive selectors, including queued exchanges. They **MUST** exclude matching
  input before asking the model and recheck before filing its answer. Forgetting also
  clears matching claims waiting in quarantine.
- `inspect(selector)` returns what she knows and why (source, confidence) — the file
  backend gets it almost free (`cat`, `git diff`). The debug view reads memory *through*
  `inspect()`, never around it.
- `consolidate()` is the DREAM pass, implemented by the mind (§21). The reactive
  body's slot still **MUST** rewrite `USER.md` (`evolve_partner`) so a caller
  without a mind still gets a living partner model.
  A rewrite that awaits a model call **MUST** re-read `USER.md` before merging its
  result, preserving intervening edits and forgetting; labels from the earlier read
  apply only to bullets whose text is unchanged.

**The derived index** (`memory/index/`, `sqlite-vec` or a flat vector index) is a
rebuildable cache: one row per chunk with `source_path`/`source_span` back to the markdown,
gitignored, rebuilt by `yurios/app/memory/reindex.py`. It records an embedder fingerprint;
a same-dimension embedder swap that would silently poison recall triggers an **auto-rebuild
from the `.md` files** at boot. The markdown is authoritative — if the index disagrees,
rebuild it.

**The corpus log** (`yurios/app/corpus.py`) appends one faithful record per reply to an
append-only JSONL log (`corpus/turns.jsonl`) — the only place raw, trainable conversation
data is kept, the seed of a future distillation corpus. `corpus/` is **personal data, not
code**: gitignored, outside `vault/`, never committed, no phone-home. Each record carries
the full prompt as sent, the completion — as generated, a reasoning model's `<think>` pass included,
since that is part of what it did — the model, and a `collection_scope` that **MUST**
be one of `self` or `consented_hosted` (asserted in code) — a shipped card never logs a
stranger's conversation home. Ratings arrive later in a sidecar and merge at export (§37).
The corpus may also hold the separate display copy (§2.6). The journal line, the memory index, the partner
extraction and the summary all take what she *said*, with the pass removed. From 1 to 3 Dec 2026
they took it whole, and her reasoning was journalled, recalled and filed as facts about you as if
she had said it.

### §2.2 — The world voice route

`yurios/world/routes/voice_ws.py` is the world server's voice route — it builds on the base
voice route (`yurios/desktop/routes/voice_ws.py`) and adds what a body in a room needs: the
ambient-speech seam (§9), the transcript tee to the chat and the mind (§2.6, §15.3), and the
expression re-route onto the bus (§10). It shares the base route's turn contract — one
`TurnController` per connection, barge-in-as-cancel, no-trace-on-failure — and is free to
diverge from it wherever the world's needs differ; no fork-tracking discipline is imposed.

### §2.3 — The tool loop wraps the brain

`ToolBrain` **MUST** subclass the voice stack's `BrainAdapter`, overriding reply streaming
(§7.4) and extending prompt assembly with exactly one appended block — the situation (§2.5);
`persist` and the greeting are inherited. The provider seam (text tokens in, text tokens
out) stays untouched: tools ride *in* the token stream, the same discipline as the emotion
tags (§9).

### §2.4 — Identity, models, and the reasoning switch

The host applies §44.6 before these loading, indexing and generation rules.
An unapproved model or service **MUST NOT** be probed or fetched automatically.
When embedding is off, the transcript and local journal remain available. The
host **MUST NOT** rebuild the index or substitute another embedding backend.
What the journal gains while nothing can index it (embedding off, on hold, or its
server away) **MUST** be marked in the index and indexed once something can,
without being asked and without a rebuild. A memory server that does not answer
**MUST NOT** cost her a reply, her start or the index. A rebuild **MUST** make
every vector before it removes a row. Until it can, the old rows are kept and
neither searched nor added to.
Approved cold loading and a rebuild for a changed embedding model **MUST NOT**
hold up house startup or a reply. Both run off the event loop, and a running
companion's rebuild makes its vectors without the lock her replies are written
under. The swap **MUST** read the files again. What was forgotten during the
rebuild **MUST NOT** come back with it, and what was said during it is indexed
after. Stopping her waits for the rebuild before the index closes. Companions
share one load of the embedding model. One's refused download **MUST NOT** be
the answer to another who has approved it. Missing GGUFs require an
explicit download, except for an interrupted approved transfer (§11.3.4).

Her identity is the SOUL (§2.1); `VAULT_DIR` **MUST** allow pointing at an existing Vault to
continue that companion — copy the folder to move her.

All provider-facing model surfaces sit behind three Protocols (`yurios/app/providers/base.py`):
`ChatModel.stream`, `UtilityModel.complete`, `Embedder.embed` — nothing else imports an SDK.
The chat/utility model is routed by the model-id **prefix** through LiteLLM, so local and
hosted are a one-line change with no code change:

| Prefix / backend | Route | Auth / endpoint |
|---|---|---|
| `openrouter/<id>` (or a bare `<id>`) | hosted OpenRouter | `OPENROUTER_API_KEY` |
| `ollama/<model>` | local Ollama | — |
| `lm_studio/<model>` | local LM Studio (OpenAI-compatible) | `LMSTUDIO_BASE_URL`, `LMSTUDIO_API_KEY` |
| `openai_compatible/<model>` | any other OpenAI-compatible server or gateway | `OPENAI_COMPATIBLE_BASE_URL`, `OPENAI_COMPATIBLE_API_KEY` |

`LMSTUDIO_API_KEY` is for an LM Studio server with "Require API key" on. When set it **MUST** be
sent as a bearer token on every request to `LMSTUDIO_BASE_URL` — the chat and utility routes, the
model listing, the context probe, loads and unloads (§3.1), embeddings, and the reachability check
that decides the GGUF fallback — because each of those is best-effort, and a 401 it was never given
the key to avoid reads exactly like a server that is not there. It pairs with that url alone (§31.2).

`openai_compatible/<model>` is the route for every OpenAI-compatible server that is not LM Studio
— a hosted gateway, vLLM, a proxy. It **MUST** speak plain OpenAI `/v1/chat/completions` and
nothing else: none of LM Studio's behaviour (preload and pinning, the GGUF fallback, the context
probe) applies to it, and `<model>` is sent as the server names it. Its requests **MUST NOT**
carry the OpenAI SDK's `x-stainless-*` platform headers, so it rides LiteLLM's plain-httpx
`hosted_vllm/` provider rather than `openai/`. `OPENAI_COMPATIBLE_API_KEY` pairs with
`OPENAI_COMPATIBLE_BASE_URL` alone, as `LMSTUDIO_API_KEY` does (§31.2), and the route **MUST
NEVER** fall back to another credential in the environment (`OPENAI_API_KEY`,
`HOSTED_VLLM_API_KEY`): with no key configured it sends a fixed placeholder. A gateway publishes
no capability listing, so its image input is off unless `CHAT_IMAGE_INPUT=on` (§35).

**No attribution.** No model request — on any route, the chat/utility models here or her
camera in §7.6 — **MUST** carry headers that name the app or file its usage under one: no
`HTTP-Referer`, no `X-OpenRouter-Title`/`X-Title`, no `X-OpenRouter-Categories`, no YuriOS
`User-Agent`. LiteLLM writes its own `HTTP-Referer: https://litellm.ai` and `X-Title: liteLLM`
onto every `openrouter/` request and accepts no way to remove them, so that route **MUST** send
both empty, which attributes the call to no one. The `User-Agent` is whatever the HTTP client
sends by default. `yurios doctor` prints what a given `.env` actually puts on the wire.
With `--probe-model`, it **MUST** also make a timeout-bound, read-only request to
the house's selected chat and enabled utility model connections. LM Studio and
Ollama probes **MUST** use their configured endpoint and connection key and report
whether the selected model is listed, and an `openai_compatible/` probe does the same against
`OPENAI_COMPATIBLE_BASE_URL`'s `/models` with its own key; OpenRouter probes **MUST** use an authenticated
key endpoint, since its public model listing cannot verify a key. A failed requested
probe **MUST** make doctor exit nonzero, while the default command **MUST NOT** probe
model connections. Unset and in-process GGUF models have no HTTP endpoint to probe.

The default stack is **local and needs no key**: an LM Studio model backs the mind, while the
in-process sentence-transformers embedder (`EMBED_BACKEND=sentence_tf`) owns memory without a
second server. An LM Studio embedder may instead reuse the chat server when explicitly selected.
Embeddings are always local and ownable. A failed backend **MUST** degrade gracefully (keep
talking, log the truth) rather than crash.

The in-process sentence-transformers embedder **MUST** load off-thread and **MUST NOT** hold
up the rest of boot: building a character continues into her hands, her mind and her
channels, and the host **MUST** open its port without waiting for the weights. The boot
board (§6.4) stays on `loading` until they land (or the load fails), and that line
**MUST NOT** be one the enter gate waits on: most of the load is a module import, which
runs several times slower while the other characters on the node are building, and a room
held shut for it turns a one-minute boot into a two-and-a-half-minute one. Off-thread is
not on its own enough, either — CPython locks per module being imported, so a load kicked
off while the brain is still importing its own model provider is one the build then waits
on. The load **MUST** be started after that, not before. A recall that arrives before the
weights land **MUST** behave as an empty
Vault — `[]`, no freeze of the event loop. `embed()` itself still waits, so a write that
needs a vector (remember, reindex, ingest) never drops one. The exception is a journal
line's index row (§15): waiting there would park her tick for the rest of a cold load, and
the day file is truth while the index is only its cache — so that one row **MUST** be
skipped rather than waited for. A failed load **MUST** settle the board as failed and keep
her talking.

**No embed on the event loop, loaded or not.** `embed()` is blocking by contract: a forward
pass in process, or an HTTP round trip to LM Studio or Ollama that a model swap or a queue
behind generation can hold for the client's whole timeout. Every embed reached from the
host's async code — recall and the knowledge shelf before a reply, remember after it, a
journal row, an ingest, a night's facts, the rolling summary — **MUST** run on a worker
thread (`asyncio.to_thread`), whatever the backend and whether or not its weights are
ready. A slow embedder then delays the one character waiting on it, not every room on the
node. Only the vector moves: ranking and index writes stay where they were, so moving the
embed adds no reader to a file rebuilt in place. A server embedder **MUST** keep one pooled
HTTP client for its lifetime rather than one per call, and a closed client **MUST** be
reopened on the next call, not raised on — an injected embedder can be shared by several
characters, and one of them stopping must not break the rest.

Whatever the callers guard on to make that choice **MUST** mean *this* embedder can return a
vector now — not that weights are loaded somewhere in the process. A wrong `EMBED_DIM` loads
the model perfectly and fails the width check that follows, so the two are not the same
question, and answering the second one let every guarded caller through into the exception the
guard exists to avoid. That failure **MUST** also reach `/api/health`, as a degradation and
in a `memory` field: the boot board carries it, but the enter
gate no longer waits on that line (§6.4) and the panel leaves with the gate, so a companion who
talks and never remembers would otherwise be a log line that scrolled past. Her voice is the
same: a speech backend that was asked for and fell back to its fake **MUST** be a degradation, and
the start's line **MUST** say which are missing, not that she can hear and speak. A fake that was
chosen is neither. `yurios doctor` **MUST** name a torch the voice cannot load: 2.16 removed
`torch.jit.script` and `load`, which kokoro and silero-vad need, so every voice extra and
`install.sh` hold `torch<2.16`.

**Model residency.** Sharing one server has a cost that is not obvious: LM Studio JIT-loads
whatever model a request names, and by default unloads the previously JIT-loaded one to do it.
Every turn touches both models — the chat model streams the reply, the embedder recalls and
remembers — so left alone each turn evicts the other's model and pays a full reload (measured:
5.7 s for a 6.3 GB chat model, 1.9 s for an 84 MB embedder, *per turn*). At boot YuriOS
therefore **MUST** load every model it routes to LM Studio explicitly, through that server's
developer API (`POST /api/v1/models/load`), with no `ttl_seconds` — an explicit load is not a
JIT load, so the eviction rule never touches it and no idle timer unloads it. This changes
nothing in the user's LM Studio configuration: it is the Load button, pressed over HTTP, and
so **MUST** work against a stock install (`LMSTUDIO_PRELOAD=false` opts out). Like any backend
it degrades: an unreachable server, a model that is not downloaded, or one that will not fit
is logged and boots anyway, back to JIT loading — slow, not broken.

**The context window.** A local model is loaded into a *fixed* window, and the prompt grows
every turn (§7.1's blocks, the raw window, the situation, the tools directive). Left to the
provider's default — for LM Studio the per-model config its UI would load with, routinely a
fraction of what the model can do — a long enough conversation ends with the server refusing
the turn outright ("Context size has been exceeded") and the reply lost. So the window is a
knob and a readout, both. `CONTEXT_LENGTH` (0 = the provider's default) **MUST** be sent as
`context_length` on the explicit load above, so the number in `.env` is the window she
actually runs in. It governs a load *we* perform and nothing else: a model already pinned
**MUST** be used in whatever window it already has, larger or smaller, and a shortfall
against `CONTEXT_LENGTH` **MUST** be logged rather than corrected — LM Studio may be serving
something other than her, and those weights cost seconds to move. The frontend **MUST** show how full
that window is: prompt tokens against the ceiling, published as a sticky `context` event on
the one bus (§10) so a page joining mid-conversation sees the last reading. The used side is
the server's own `prompt_tokens` where the route will report it (`stream_options`, allowlisted
per route — a rejected parameter costs the whole reply), else the §7.2 estimator, and which
one it is **MUST** be on the wire: an estimate is shown as approximate. Where the server
reports the window it actually loaded, that observation **MUST** outrank `CONTEXT_LENGTH` on
the gauge: a request that could not be honoured (a window too large for the machine) must
never be displayed as room she has. An unknown ceiling
(a hosted route, an LM Studio that will not say what it loaded) **MUST** read as unknown
rather than be guessed from the model's *maximum* window, which is a different number — often
30× larger — and would promise room that is not there.

**The reasoning switch.** A local model **MAY** be a reasoning model (a `<think>` pass before
the answer). Two knobs, one per role: `CHAT_THINKING` (the reply voice) and `UTILITY_THINKING`
(fact extraction / summarisation). Reply reasoning is **ON by default** (`CHAT_THINKING=true`),
**except for a reply that will be heard**: a `<think>` pass on the voice path would delay or, worse,
empty the spoken reply. A browser room's voice starts muted, so a fresh install thinks. A room
with its voice unmuted **MUST** say so on the voice socket — `muted` in its `hello`, and a `mute`
frame on every change — since the socket alone can't tell: a muted room holds it open too while
the mic is on. Every turn run on a socket whose room is not muted, a typed one included, is
*spoken* (`Origin.spoken`), and its reply **MUST** ask the model for no think pass whatever
`CHAT_THINKING` says, for that call only: the setting is not changed, and the next reply in a
muted room thinks again. A client that never says is treated as unmuted, as every client was
before it could say. The room's Thinking switch **MUST** show the hold ("off while voice is on")
rather than a setting it isn't following. The **utility model keeps thinking**
(`UTILITY_THINKING=true`): it runs off the hot path where extraction quality matters. Its latency
is free only while nobody is waiting — on a local model it holds the one inference slot, which is
why her memory work gives way to a person (§2.6). Thinking-on needs
token headroom so the pass *and* the answer both fit; thinking-off rides `reasoning_effort:
"none"` in the raw request body (`extra_body`) — passed as a top-level LiteLLM arg it is
rewritten and never applied — with a `/no_think` system-token fallback. Both are inert on a
non-reasoning model. On an `openrouter/` route thinking-off **MUST** instead send OpenRouter's
native `reasoning: {"enabled": false}` body and **MUST NOT** append the `/no_think` token: the
token is a Qwen idiom, and on a hosted route it would sit in her system message as text for
the model to read. An `openai_compatible/` route sends the `reasoning_effort: "none"` body and
likewise **MUST NOT** append the token, since what model a gateway serves is unknown. The utility path **MUST** strip a leading `<think>…</think>` before
parsing its JSON, and **MUST** budget enough tokens (`UTILITY_MAX_TOKENS`) that a reasoning
pass does not truncate the answer to an empty string and silently lose the fact.

**YuriCore samples as its card says.** A utility call that names no sampling of its own **MUST**,
on YuriCore, ask for its base model card's set — temperature 0.6, top_p 0.95, top_k 20, min_p 0
(`providers/sampling.py`) — as far as its route carries it: all four on the direct GGUF route;
temperature and top_p on any server; top_k as well on LM Studio, which lists it (it lists no
min_p, so that one stays the server's). Every other model keeps temperature 0.2 and its server's
defaults. A call that names a supported knob keeps it on every model.
An LM Studio fallback **MUST** use the sampling of the GGUF repository it resolves to.
The card warns that near-greedy decoding loops a
reasoning model of its class, which 0.2 is; the setting does not by itself stop one. On
14 Dec 2026 an extraction reasoned to its whole 10,048-token budget and answered nothing.
Replayed on the same model, the reasoning went round one undecided question ("is this durable,
or roleplay?") until it repeated itself word for word: with the speaker labels fixed (§2.1), 2
runs in 5 at 0.2 and 2 in 5 at the card's set, and a loop at the card's set ran on to the
ceiling just the same. What stopped it was the prompt's tie-break (§2.1): 0 runs in 10.

A template that opens the `<think>` block in the generation prompt (Qwen3.5's, so YuriCore's) leaves
the completion with only the closing tag; the direct GGUF route **MUST** give the block its opening
tag back — before the first chunk of a thinking reply, and on a utility completion that closed one or
that a thinking call was cut off inside by its token ceiling (that text is all reasoning) — so
every reader downstream sees the whole block, as an inline server sends it. On 1 Dec 2026, with
`CHAT_THINKING=true`, YuriCore's reasoning went out as her reply.
A utility model's `complete()` — what every utility caller reads — **MUST** return the answer alone,
on every route: a leading `<think>…</think>` is removed, and a block that never closed is all
reasoning and leaves the answer empty, which is what a server that splits the pass out returns for
the same call. `complete_detailed()` keeps the pass, for the caller that has to tell a thought from
an answer (the format rules below). Stripped only where JSON was parsed, the pass stayed in every
answer that was written down instead: from 1 to 3 Dec 2026 YuriCore's opened her dream selfie's look
(and so the `take_selfie` line in the chat), `summary.md`, lines of `facts.md` and a research page.
A reply follows the same rule: only a reasoning block at the *head* of a pass is reasoning, and the
room's parser **MUST** draw a `<think>`-family tag that comes after her first words as the text it
is. Each pass of a tool turn opens its own block, and the tool loop **MUST** take that pass's head
off before the reply stream carries it on, since downstream only the reply's head is known. On
7 Dec 2026 a message explaining YuriCore's template ("ChatML with <think> reasoning…") was cut at the
tag, everything after it dropped as a block that never closed.
When reply reasoning is enabled, `CHAT_REASONING_EFFORT` **MAY** request a provider effort
(`low`, `medium`, or `high`); an empty value leaves the provider default intact. The effort
**MUST** ride in the raw request body, and thinking-off (`CHAT_THINKING=false`, or a spoken reply)
**MUST** override it.

**Structured output degrades, like every other backend.** A utility caller **MAY** send a
`response_format` of `json_schema`; local OpenAI-compatible servers enforce it, and where it
is enforced it is worth having. But a route is free not to serve a given schema, and the
OpenAI shape gives it only one way to say so: it answers nothing — `finish_reason: "stop"`,
zero completion tokens — which reaches the caller as a parse failure naming the wrong cause.
Measured on `openrouter/z-ai/glm-5.2` with the promise-review schema (§22.1a): empty with the
schema, strict or not, and correct with `json_object` or with no `response_format` at all (on
the upstream that served it then — see the next paragraph for one where it is not). On a
reasoning route the refusal is not zero tokens: `openai_compatible/deepseek-v4-1-flash` on Venice
reasons under the schema, writes no content, and counts the thought in `completion_tokens` (3 of
3), so the token count **MUST NOT** be what decides it — the empty content at `stop` is. So
an empty answer under a `json_schema` **MUST** be retried once in `json_object` mode before it
is reported as a failure, and the downgrade **MUST** be visible in the call's metadata. The
schema is never what holds the shape — every structured utility contract is also stated in the
prompt and re-checked by its parser — so this gives up enforcement the route was not doing.
The retry is deliberately narrow: only an *empty* answer, only at `stop`, only where a schema
was sent, so a model with genuinely nothing to say is never asked twice. A route may also refuse
the format loudly: Venice answers `openai_compatible/minimax-m27` with a 400, "response_format is
not supported by this model", for any format. A bad request that names `response_format`
**MUST** be asked again without one, the call's metadata **MUST** record `format_dropped`, and
that model **MUST NOT** send a format again; any other bad request still raises.

**A format MUST NOT cost a call the thought it asked for.** The quieter failure answers: on
`openrouter/z-ai/glm-5.2` the Together upstream serves *any* `response_format` — `json_schema`
and `json_object` alike — with no reasoning pass at all, while Wafer, Mistral and DigitalOcean
reason under the same format. The promise review then answered a claim of "I read all 24 files",
backed only by a `list_notes` index, with a well-formed and wrong `{"goal": null}` every time
(17 of 17), and with a filed goal every time without the format (15 of 15). So a utility call
that asks for thinking, sends a format, and gets a non-empty answer at `stop` with no thought in
it (no reasoning tokens, no reasoning text, no leading `<think>` block) **MUST** be asked once
more without the format. If the retry reasons, its answer stands, the call's metadata records
`format_dropped`, and that model **MUST** stop sending a format on thinking calls. If it does
not, the model does not reason: the first answer, with the format's enforcement, stands, and a
model never seen to reason is not asked twice again — so a plain local model pays the probe
once per process, never per call. A call with thinking off keeps its format.

**The fallback names a repository, or is not taken.** An `lm_studio/…` model whose server does
not answer when her providers are built runs through llama.cpp directly instead (`GGUF_FALLBACK`,
on), fetched from `GGUF_REPO` or else from its id after `lm_studio/`. It **MUST** be taken only
when that is an `owner/name` Hugging Face repository id; otherwise the model **MUST** keep its LM
Studio route, so its calls fail as a server that is away and resume when it answers (§31.5). An id
that is LM Studio's own is no repository: on 28 Nov a boot that found LM Studio down built her on
the fallback as `qwen3.5-9b-yurillm-v4-tools@q8_0`, and every call she made until a restart
failed on the repo name, not the server.

**A GGUF id names its repository and its quant.** The direct route's id is
`gguf/<owner/name>[:<quant>]` — llama.cpp's own `-hf owner/name:quant` spelling — where the quant is
a label (`Q4_K_M`, `IQ4_XS`, `UD-Q4_K_XL`) or, for a file whose name carries none, the file's name
ending `.gguf`. An id with no quant **MUST** fetch `GGUF_QUANT`; an id with one **MUST** fetch that
file and no other, and a quant that matches no single file **MUST** fail naming the ones there are.
An id that names an `owner/name` repository **MUST** download from it: `GGUF_REPO` serves only an id
that cannot name one (the fallback above), because a setting elsewhere that overrode the id would make
every repository picked in the model picker silently not happen. Where a repository is entered, its
`huggingface.co` page address **MUST** be read as the `owner/name` it shows. The settings picker
**MUST** offer GGUF as a provider of its own, with the repository's quants beside it, read from the
hub's file listing of whatever repository is typed (`GET /api/models/gguf`) — never a fixed list —
each offered quant naming exactly one file. On 30 Nov 2026 the picker had no GGUF entry: a GGUF
chosen as Custom was saved without its `gguf/` prefix, LiteLLM routed it to OpenRouter, and every
turn and tick failed on "not a valid model ID", with the quant a text box in a folded section.

**A GGUF's GPU offload is sized from the file.** `GGUF_N_GPU_LAYERS=auto` — the default, and
what every model choice writes — **MUST** be worked out at the preflight from the file's size, its
header (attending layers × KV heads × head size for the context cache, recurrent state, vocabulary
for the compute buffer, and the token embeddings llama.cpp keeps in host memory) and the card's
free memory then (`providers/gguf_fit.py`): every layer when the whole need fits, otherwise as many
whole layers as the free memory holds, 0 with no offload-capable build. The preflight proves it and
steps down as for any request; the log **MUST** say what was free, what the file needs and the
answer. A table of card sizes **MUST NOT** stand in for it: the one this replaced (16 GB → 20
layers, written for a 14B) put 13 of YuriCore's 32 layers on the CPU of a 16 GB card it fits on
whole. A number or `-1`/`0` still pins the offload. The preflight's answer is recorded as for any
request, so a later start loads it directly; a recorded answer that then fails to load (a card
with less free than when it was measured) **MUST** be forgotten, so the next start probes again
rather than failing the same way at every start.

**Where her GGUF runs is said where a person looks.** Every load of a `gguf/` model **MUST**
record where it landed — every layer on the GPU, a split, or the CPU — and, for the CPU on a
machine with an NVIDIA card, why: a llama.cpp build with no GPU support (under WSL naming LM Studio
on Windows as the way onto the card), `GGUF_N_GPU_LAYERS=0`, or a card with no room. A CPU load
beside an AMD GPU (no NVIDIA card; found by its PCI vendor in sysfs) is marked slow the same way,
naming LM Studio. That sentence **MUST** be on her boot line once she is ready, in
`/api/health` (`model_device`) and `yurios status` (`Runs on`), and in every room's chat-model
readout (§6.7) through the `brain` payload and event (`chat_device`), which is published again
when the load finishes; a CPU beside an idle GPU is marked as the slow case it is. On 14 Dec 2026
a fresh install answered its installer's GPU question and got a CPU-only llama.cpp anyway, and
her 9B took minutes over "hey there!" beside an idle 16 GB card, with "CPU" in one log line
the only place that said so.

**A GPU gets a GPU build without a compiler.** On Linux with an NVIDIA card, `install.sh` **MUST**
install llama-cpp-python's prebuilt Vulkan wheel — the pinned version, from its author's wheel
index, checked against a SHA-256 the installer carries — plus the system's Vulkan loader, and
keep it only once it imports and reports GPU offload; otherwise it takes the CPU wheel and says
so. A version with no reviewed hash takes the CPU wheel: a pin moves only with its hash. A rerun
**MUST** replace a CPU build on such a machine and **MUST** keep any GPU build, one compiled by
hand included. Nothing may ask a user to build llama.cpp to use their card: the CUDA wheels stop
before the version YuriCore needs, and a fresh machine has no toolchain. Under WSL the card is
reached through a translation layer, so there the installer **MUST** recommend LM Studio on
Windows as the way to run her model — the LM Studio question defaults to yes, and its closing
paragraph names YuriCore to load in it — and keeps the CPU wheel for `gguf/`. (The native Windows
installer, §45.9, carries the Vulkan build instead, as the AppImage does.) On Linux with an
AMD GPU and no NVIDIA card — a Radeon, or the Radeon in a Ryzen APU such as Strix Halo — the Vulkan
wheel is not reviewed, so the installer keeps the CPU wheel and **MUST** recommend LM Studio the
same way, with each YuriCore quant's GPU memory need in place of a fit it cannot measure.

A GPU backend builds its kernels the first time each shape runs, in every process, so a `gguf/`
load with layers on the GPU **MUST** run a short warm-up before she is ready — one batch past the
512-token micro-batch, a few single-token steps, then `reset()`, so nothing of it reaches a
prompt — and **MUST NOT** fail the load when the warm-up does. A CPU load is not warmed. Measured
on 14 Dec 2026 (Vulkan, RTX 5070 Ti, YuriCore-9B Q8_0): 17 s of the first 2,000-token prompt
without it, 0.38 s after it.

**A long completion is decoded incrementally.** For the pinned llama-cpp-python
0.3.38 streaming path with a tokenized prompt and the built-in tokenizer, the direct
GGUF route **MUST** decode only new tokens and buffer only incomplete UTF-8 and possible
stop-string prefixes. It **MUST NOT** copy, compare or search the full completion each
token. For fixed stop strings this makes the text processing linear in the output size.
The library still formats the prompt, builds the grammar, samples and runs stopping
criteria. A stop string split across tokens **MUST NOT** leak into the output. A partial
match at end of generation **MUST** be emitted if it is valid text.

The tokenizer **MUST** give the library's bytes at every length, including its rule
that a list starting with BOS loses a leading space (YuriCore's BOS is a comma).
Install the optimization only after checking a sample grown a token at a time against
the library. Keep foreign tokenizers unchanged and fall back on a failed check.
Other versions and unsupported requests keep the library's completion loop. On that
path `GrowingDetokenizer` saves native token lookups, but the full-prefix API still
copies the answer on every token. On 14 Dec 2026 the cache alone reduced the measured
time for 10,048 tokens from 101.9 s to 0.67 s.

**A GGUF is fetched where someone can watch.** A `gguf/` model that is not on disk **MUST** be
downloaded in the background — started when a character boots on it, and when it is saved in the
settings picker (download only: the running process may still be on another model until the
restart) — one fetch per file however many characters share it. Its progress (file, bytes of total,
rate, time left) **MUST** be on the character's boot line (`mind · language model`, which the enter
gate waits on), under the picker's GGUF row, on the switchboard while it runs
(`GET /api/models/gguf/downloads`), and in the log at each tenth. After the download, boot loads it
once — the one-time preflight — so the line reads ready only when she can answer. A tick that
needs the model meanwhile **MUST** fail at once with that progress (`ModelNotReady`), not queue behind
the transfer; the mind logs it as a wait, without a traceback, and **MUST NOT** book it as a
failure anywhere: a goal step's history and cooldown, a promise review's attempts, a block's or a
night job's backoff are all left as they were, and a night stops with its day still undone rather
than consolidating it from an empty answer. A run asked for by hand (a block, a night) answers 503
with the progress. A turn somebody is waiting on — a
line, a greeting, a redo, a spoken turn — **MUST NOT** fail for it: it waits for the fetch
(`Runtime.model_ready`, before `turn_started`, like the §7.6 door), in view — `busy` (§2.6) reads
`waking up`, with the fetch's line as its `detail`, repainted as the fetch moves — and goes ahead
the moment the line reads ready. Waiting is the honest answer only while the fetch is under way: one
that failed is not waited on, and the turn fails with its reason. On 14 Dec 2026 a restart's
first-time check of a new quant took ten minutes, and every line sent in them came back
`turn failed: her model isn't ready yet` to a room that had nothing wrong with it. Before any byte is fetched, the
download **MUST** check that the disk it lands on has room for the whole file (one already in the
hub's cache needs none) plus a margin, and
short of that fail at once naming the file, the bytes it needs and the bytes free, instead of
filling the disk partway through. Under WSL that disk is also the Windows drive holding the
distribution's virtual disk, since Linux reports only the virtual disk's ceiling; the smaller of
the two answers. A failed download says why, rests 60 s, and the next caller starts it again.
The switchboard and first-run panel **MUST** keep an interrupted download visible and offer
**Retry download** after that rest. A fetch reports `retryable` and `retry_after` in seconds.
Retry controls **MUST** send the current `attempt_id`. The download endpoint **MUST**
reject a missing or stale ID before starting a retry. An initial request needs only the model.
Retrying uses the same cache and the existing download route, leaves the saved connection alone
and carries forward boot boards still waiting for a load. A retry from a download control
**MUST NOT** load a model just because a stopped or retuned character once needed it.
Check for a live consumer again before preflight. When a live model change (§31.4)
leaves neither chat nor utility using a download, that character's boot
board **MUST** mark the step skipped immediately, even if the transfer has stalled or
had already failed. Later progress or failure **MUST NOT** reopen the obsolete step. Other
characters still using the same file continue to follow it. A utility-only failure **MUST NOT**
be reported as a chat failure, including after a switch away from a shared model.
A model she moves onto **MUST**
get a boot line, a fetch and the preflight like one chosen before the start, joining a
download already under way. A fetch that ended without the preflight, because nobody live
needed the model then, **MUST NOT** answer ready to a later caller that does: it is taken up
again and loaded first. A retry starts the file from its first
byte: the Hub writes each attempt to a partial of its own and deletes it when the attempt fails.
So the page **MUST NOT** say that saved data will be reused, and neither the space check nor the
progress line may count a partial from an earlier attempt. The estimate shown before a
choice **MUST** count the abandoned partials below as free, since the download clears them. A process killed mid-transfer leaves
its partial behind. The next download of that repository **MUST** attempt to remove abandoned
Hub blobs with a recognizable per-attempt name. It **MUST NOT** follow links inside the cache
to do so, remove unrecognized files or remove a partial whose Hub lock is held. The cache can
be shared. Updating the local record of completed downloads and preflights **MUST** replace it
atomically, preserving other entries updated by this process.
Setup and the switchboard **MUST** explain a failed transfer,
suggest a next step and keep the original reason available as expandable plain text.
A file refused by the check below (`refused`) **MUST** be reported as a file that
didn't pass its check and wasn't opened, with the reason. A normal retry **MUST NOT** reopen
that copy. The refusal **MUST** be recorded in the cache's own record, in a custom cache too,
and outlive a restart: while that file is there the choice is refused from the disk, without
asking the Hub, so neither a start, a turn nor a tick downloads another copy unasked.
If the refused file cannot be read, explain the access problem and keep the refusal.
Only an explicit check for a new copy may contact the Hub in that case. If the
same file passes a later version's check, it is used as it is. For a refused download in the managed cache, setup and the switchboard **MUST**
offer a separate confirmed discard and fresh download. This requires a direct local request,
the current failed attempt and the exact file selection (§45.2). Check the replacement
before registering or loading it, even if it fails again. A refused copy in any other cache is
not YuriOS's to delete: the same places **MUST** offer to check the Hub for a new copy instead,
in a request naming the current failed attempt (`again`). Discarding a refused copy without
replacing it (§45.2) **MUST** leave a failed attempt marked `discarded` while any saved
settings or live character still name the model, or when the settings can't be read.
This includes offline characters and LM Studio fallbacks with no download in this process.
Downloading a discarded file from a retry control requires `again` and the current attempt ID.
Choosing the model explicitly in setup or settings also permits the download. A turn or
a tick then fails saying so, and only a person's download or model choice fetches it again. After a
restart a selected model that isn't on disk is downloaded in view, like any other. The switchboard **MUST** let a failure
be dismissed (`POST /api/models/gguf/download/dismiss`), since her model may have changed since;
dismissing clears the notice and changes nothing else. The banner **MUST** send the fetch's
`attempt_id` when dismissing. A stale ID cannot dismiss a newer failure. A missed poll or
another file's progress **MUST NOT** remove a failed attempt's controls or their keyboard focus.
A file that downloaded and then failed to load **MUST
NOT** be retried until a restart or a different pick: the same file under the same llama.cpp fails
the same way, and each try is minutes of sacrificial loads. Its failure **MUST** carry llama.cpp's
own reason (not only the wrapper's "Failed to load model"), once rather than once per option tried,
and **SHOULD** name an outdated llama-cpp-python when the reason is an unknown architecture or a
missing tensor. When the reason is a processor without the instructions llama.cpp was compiled for,
it **MUST** say that. The house itself asks llama.cpp only once whether it can use a GPU: on such a
processor that call crashes with llama.cpp's start-up lock held, and a second one never returns.
After such a failure the house **MUST NOT** load a model itself, even one whose preflight an
earlier run recorded. The line names the file by its repository name, never by its cache blob. On 1 Dec
2026 a restart onto `gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M` said she was ready, then pulled 5.8 GB
inside her first mind tick with nothing on any page and nothing in the log; the same day the fetch
that replaced it downloaded the file in view and then failed every preflight as `bbd8f4db…`, because
llama-cpp-python 0.3.36 predates the fused `attn_qkv_gate` / `ssm_beta_alpha` tensors it carries.

**A GGUF is read before it is run.** The direct GGUF route (`gguf/<repo>`, and the fallback an
`lm_studio/` model takes while its server is away) loads whatever file the repository serves. In
November 2026 five Hugging Face repositories served GGUFs that loaded and chatted normally while
carrying a Windows binary after their last tensor, and a chat template rewritten to tell the user —
or an agent's shell tool — to unpack and run it. llama.cpp sees neither: it reads only the byte
ranges the header declares, and renders whatever template the file carries into every prompt. So
before a GGUF is recorded as hers, preflighted or opened, its header **MUST** be read (the header
only, never the weights — `app/providers/gguf_audit.py`), and the file **MUST** be refused when
more bytes follow its last tensor than its alignment padding, or when any `*chat_template*` it
carries contains a shell, a download command, code execution, an executable file name, a URL, or a
Jinja attribute that reaches out of the sandbox (Jinja comments excepted). A refusal names its
reasons and fails the load like any other bad file; it **MUST NOT** fall through to loading the
file anyway. What the audit cannot measure — a version llama.cpp would not load, a last tensor in a
quant type newer than its size table — is left to llama.cpp rather than refused, so a new quant
never locks her out of her own model.

Direct GGUF inference **MUST** keep completion state in the native in-memory context and disable
llama.cpp's optional completion cache, which can deserialize pickle from disk.

**Her prompt is kept where it comes back** (`app/providers/gguf_snapshots.py`). One context serves
her turns, her memory extraction, ticks and goal steps alike, and YuriCore's context can only be
extended (§2.1), so the utility call between two turns cost the next turn her whole prompt. A chat
call that carries `cache_points` (§2.1) therefore **MUST** have the context's state at those points
kept — llama.cpp's per-sequence state (`llama_state_seq_get_data`), not `Llama.save_state`, which
also copies the vocabulary-wide logits array and took 2 s a save on an M4 — and a later call whose
prompt starts with a kept prefix restores the longest such one rather than reading it again. The
states **MUST** stay in memory as the library's own bytes, under `GGUF_PROMPT_SNAPSHOT_MB`
(least recently used first out, 0 keeps none), and **MUST NOT** be pickled or written to disk.
The limit applies to live sequence buffers even during replacement. Evicted buffers **MUST**
be released before allocating their replacement. A
context that already holds a prefix of the prompt it can continue is continued, not restored. Whether
a restore or a save is worth it is measured on the machine — the time a token takes to read against
the time a byte takes to copy — because a fast card reads in 40 ms what a state takes 150 ms to copy.
Measurements **MUST** account for completed GPU work. A queued prompt evaluation belongs to
the prompt's time even when the next operation is a save. Save and restore costs are tracked
separately once both have been observed.
**It is read before it is asked for** (`world/readahead.py`). Keeping a prompt spares every turn
but the one that first reads it — 7,500 tokens and 36 s on an M4, paid by the first line after a
start and, in part, by the first after her desk, her goals or her summary changed. So a room
**SHOULD** have the next turn's prompt read up to its last point while the model is idle: once she
is up, when somebody arrives, after a turn is filed, and after a tick that did something. The
prompt **MUST** be assembled by the turn's own path, for the conversation and channel you last
used, with nothing recalled for it; a read ahead generates nothing, writes nothing and is logged
nowhere. It **MUST** wait for the calls that change what it reads, **MUST** queue behind every
other call, and **MUST** give way — between batches of 512 tokens — to a person's turn (§2.6) and
to any chat call, her greeting included. What it had read stays in the context, where the turn
that stopped it continues from it. A prompt already kept **MUST NOT** be read again. With nobody
in the room it reads only onto a context that keeps nothing, because every character on the node
shares that context and its budget. `GGUF_READ_AHEAD=false` turns it off; a provider that keeps no
prompt never does it.
A utility call carries no points and keeps nothing. Snapshots **MUST NOT** fail a call: a state
llama.cpp will not take back costs the kept states and the context, and the prompt is read whole. A
restored context **MUST** produce the reply a fresh read would — the per-sequence state carries the
memory, not the logits, so generation re-reads the prompt's last token rather than sampling from
logits the restore did not bring back.

### §2.5 — The situation block: she knows when and where she is

Every assembled prompt — reply, greeting, and ambient speech alike — **MUST** carry one
`## THE SITUATION RIGHT NOW` block, filed with the blocks this message brought (§2.1), rendered
fresh per prompt from surfaces the host owns: the current date and time from the **injected clock** (`yurios/kernel/clock.py`, never
the wall clock), the room's sticky scene state (rain), and the timer board's pending
timers and reminders with the day and hour each goes off and the time remaining. A question
about them **MUST** also carry the whole board beside it, after the history, as the only ones still
to come: asked for tomorrow's reminder, she named an oven timer the conversation still held and
that had already gone off. A reminder's goal line **MUST** say when it goes off. An empty board **MUST** be stated as one, not omitted: the window
keeps the turn that set a timer but never the proactive line that announced it landing, so
silence reads to her as a countdown still running. The block **MUST** state the **embodiment truth**: her body is
rendered live — eyes that blink, a face that shows feeling, a mouth that moves with her voice
— in her room or on the desktop. The block **MUST NOT** tell her she is an AI: what she
is belongs to her card, and a model reminded of it answers as an assistant instead of as her.
She **MUST NOT** claim to have no body, no eyes, or no surroundings, and asked about them she answers plainly and in her own voice (the no-narration
rule forbids stage directions, not the truth). The truth is the same for every character, so it
fixes what she says and **MUST NOT** prescribe a temperament to say it in (§8). The embodiment-truth text lives as one constant
(`yurios/world/situation.py`) so the test suite can assert it verbatim.

That truth is stated **only while a page with her body on it is open** — the sanctuary or the
Live2D room, counted by the `EventHub` as `body_viewers`; the text room attaches to
`/api/events` with `body=0` and is company without a face on screen, and a Telegram or CLI turn
with no room open has none. Without one, the block **MUST** instead carry the text truth
(`TEXT_EMBODIMENT`, the same module): no screen is showing her body right now and she is
reaching the user as text; her body is still hers, simply not on a screen at this moment; she
still answers about herself plainly. The scene line (rain) belongs to a room somebody is
looking at and is omitted with it. A companion who lives in a phone must never be told her eyes
are blinking on a screen nobody has open.

**Her room is hers.** For a resident of a simulated World (§40.8) whose World is running, her
standing place in `situation()` **MUST** be derived from her `residence` binding and current
perceived location (building, floor, unit/room), and her weather line **MUST** come from her World's
weather rather than the retired per-character `rain` op. In text-only, closed-world, and
non-resident contexts, the place named in that truth **MUST** be the character's own, read from
`vault/world/setting.md` — one to three short second-person present-tense sentences derived from her
card at import (`yurios/characters/setting.py`: the `scenario` field first, a `Setting:`/
`Location:` section next, the description last). It **MUST** replace the shipped companion's
room outright rather than joining it, and the desktop clause, which is true wherever she lives,
**MUST** survive the swap. It **MUST NOT** reprint the scenario block: that prose already
sits in `## SCENARIO`, and pasting it into the situation made every turn carry the room twice.
A setting no model has rewritten is the scenario's own first sentence, so a chat prompt, which
carries both blocks, **MUST** leave such a place out of this one; readers of the block that have no
scenario beside them keep it.
A long derived setting **MUST** be cut to a standing-place length (`PLACE_MAX_CHARS`) so the
situation block stays *now* (clock, body, rain, who is here). A character whose card says nothing about a place gets no place line
substituted and keeps the house sentence; the constant's default is therefore still asserted
verbatim. The file is derived-marked, so the utility model's improvement pass (`refine_setting`,
run after import and on demand) **MUST NOT** overwrite one a human has edited, and it is
editable — by hand, and in the card studio (§28), where "improve with AI" proposes prose and
only the ordinary save writes it. Because the setting is card prose rather than private prose,
the export scrub (§27) **MUST NOT** harvest it out of `situation.md`: doing so hands every
freshly imported character her own scenario back as an overlap with her own world model.

This block is the promised seam. In the reactive body it is a per-prompt rendering of host
state; with the mind running, the same `## THE SITUATION RIGHT NOW` slot is filled by
**`WorldModelStore.situation()`** (§19.2) — which still *contains* these host lines via the
same `situation.py` renderer, now extended with presence, open threads, and expectations.
The block's place in the prompt (§2.1) does not move; what fills it does. It is wired to the brain
via `ToolBrain.set_world`. Mindless, the brain **MUST** fall back to the bare host rendering.
In this block `You` is her. The human is a third-person name (`Alex is here right
now`, `Alex's local time`). `USER_NAME` defaults to `you` for `{{user}}` in the
card, which is second person from her mouth; stuffing that pronoun into a
third-person slot produced `you is here right now` and `you's local time` —
ungrammatical, and it reads as if *she* arrived. When the configured name is
`you` (or empty), the block **MUST** say `the user` instead.

### §2.6 — The chat surface: her words, visible, beside her

Both browser pages (`/` and `/live2d/`) **MUST** show a chat column next to the body: a
scrolling transcript with the user's turns (typed *and* spoken — the STT transcript joins the
chat), her committed replies, an accumulating **draft** while she speaks, a `proactive` tag on
lines she spoke unprompted (the greeting, ambient self-talk, a finished selfie, the mind's
initiative), and inline images when a message carries `image_url` (§7.6). A committed line of
*hers* that names a file on her desk — a relative path with a slash and a known suffix
(`goals/…md`), optionally prefixed `workspace/` — **MUST** render that path as a
control that fetches `GET /api/mind/workspace/file` and shows the contents in
place, folded under the bubble until asked for (the same fetch the inner-life
goal preview (§24.3) and a delivered report (§18.2a) already make). A missing
file **MUST** say so rather than fail silently. Drafts **MUST NOT** be
linkified: a path still being spoken is not a pointer yet. Neither **MUST** the
user's own lines: a path you typed or pasted is not a pointer she offered, and
rendering it as one turns what you said into buttons you did not put there.

**Her committed lines are rendered, not printed — as a bounded markdown subset, and the bound is
the point.** A line of hers **MUST** be read as markdown rather than shown as one escaped block:
paragraphs, emphasis (`**strong**`, `*em*` — which is also how she writes narration), inline and
fenced code, lists, blockquotes, headings and rules. Three things keep that from becoming a
document renderer with a sanitiser bolted on. **It escapes first and never emits raw HTML** — a
`<script>` in her words is text, and no attribute reaches the DOM unescaped. **Links are http(s)
only**, with `rel="noopener noreferrer"`, so a `javascript:` or `data:` target can never become a
live href. And **nothing nests** — emphasis inside a link, a list inside a quote — because a
subset that quietly half-works is worse than one whose edges are visible.

Two deliberate exclusions, both of them already rules elsewhere in this section. A **draft** is
never rendered: a path still being spoken is not a pointer yet, and half a `**bold**` is not
emphasis. And **your own lines stay text** — a path you typed is not a pointer she offered, and
neither is your `**bold**`. A single newline **MUST** survive as a line break inside a paragraph,
because three lines are still three bubbles; a desk path is recognised only outside code, so one
she pastes into a fence stays the code she meant to show.

The host owns the
transcript: an in-memory ring (~200 entries) appended by `post_message` and published as
`message` events on the bus (§10); `GET /api/history` backfills a fresh page.
The route **MUST** send `Cache-Control: no-store`, and the page's backfill
fetch **MUST** opt out of the HTTP cache (`cache: 'no-store'`): the ring is a
live transcript (another room, Telegram, a restart that seeded it from disk),
and a browser that reuses an earlier empty snapshot opens the column blank
until a hard refresh.

**The column's width is the reader's.** A fixed sidebar assumes one conversation length and one
eye; a transcript of long replies is a wall to scroll in 352 pixels. Where the column sits beside a
body and the page is laid out off `--chat-w` — the room; not the text room's centred reader, nor
the Live2D page, whose column sits at a fixed width in a centred frame — it **MUST** be
draggable (the column opts in with `data-resizable`, and a column that does not gets no grip): a grip on its inner edge that changes the one custom property the layout is built from
(`--chat-w`), clamped so the body keeps a sliver of itself (and the column keeps a bubble's width),
remembered across reloads, and resettable to the house width with a double-click. The grip
**MUST** be a `separator` to assistive tech — focusable, with arrow keys and Home/End — because a
drag handle that only answers a mouse is a control missing for everyone else. The body re-fits
itself: the stage observes its own container, so no window resize is manufactured for it. A width
set from the keyboard is remembered exactly as a dragged one is. The narrow-window layout is a
drawer with no edge: there the chosen width **MUST NOT** be applied (it would outrank the layout's
own), and it returns when the window is wide again; a window that shrinks under a wide column
re-clamps it.

The column **MUST** stand in the order its committed lines were said (their `ts`), not the
order they reached the page: the opening backfill, the live stream and a reconnect's catch-up
race, and a line you sent is confirmed before the history above it may have loaded. A backfill
that arrives after the page stopped waiting for it is laid down in its place, not dropped. A line
of yours the host has not yet taken — still sending behind another room's turn, or waiting in the
composer's queue — has no `ts` yet, and the host stamps it only when its turn takes the lock, so
anything committed meanwhile was said before it: her lines, her draft and her typing indicator go
**above** it, never under it.

**Expandable reply reasoning.** When reply thinking is enabled (§2.4) and the provider
streams readable reasoning, every browser room **MUST** show a timed disclosure for that reply,
including a muted room on the voice socket. A leading reasoning block on each model pass
**MUST** be separated before tool parsing. Markers inside it cannot run. A provider may instead
send separate reasoning deltas or a readable summary. Summaries **MUST** be labelled, and
encrypted data, token counts alone and empty blocks **MUST NOT** produce a disclosure.
The room **MUST** show the timer with the plain-text contents collapsed by default. Opening
or closing the disclosure **MUST** set the default for future replies in this browser for
this character, surviving reloads when browser storage is available. Streaming, tool passes,
completion and swipes **MUST NOT** override the chosen state of a reply. Loading older
history **MUST NOT** automatically open every past disclosure or fetch its text.
A screen reader **MUST NOT** hear the timer tick or the reasoning stream: while a pass runs
the disclosure's name is a steady "Thinking", and the duration joins it when the pass ends.
The duration sums observed intervals from first reasoning text to the
end of each pass's reasoning, excluding prefill and tool execution. Token counts are optional
and **MUST** come from the provider.

The host streams bounded, non-sticky `reasoning` deltas with a per-reply id, elapsed
milliseconds and active state. Completion, failure and cancellation **MUST** clear the live
display. Only a committed reply may carry the reference. Each alternative (§39) has its own.
`GET /api/reasoning/{key}` returns that character's display text on demand with `no-store`,
or 404 when unavailable. The text **MUST NOT** enter `conversation.jsonl`, speech, tool
calls, subsequent prompts, memory or the journal. The training record keeps its original
inline completion (§2.1).

`SAVE_CHAT_REASONING` defaults on. The separate display store in
`corpus/reasoning.sqlite3` keeps up to 2,000 replies, each capped at 131,072 characters
with truncation indicated. With retention off, the host **MUST** hide previous saves and
keep only the latest 100 new display copies in memory. This setting does not erase prior
saves or change corpus logging. A display storage failure **MUST NOT** fail the reply.

**Waiting is hers to show.** Between your line and her first word sits a turn — the prompt's
prefill, her reasoning pass, her hands — and on a local model that is where a minute goes. The
column **MUST** say so as hers: a typing indicator in her column (her name and animated dots, in
her draft's own bubble) from the moment the turn starts until her live reasoning, first `draft` or committed
`message`, or until that turn ends without one. It **MUST NOT** be the composer's busy button
alone, because that says "your line went out", not "she is writing": the host publishes
`typing {on}` on the bus — sticky, last-write-wins — so every room draws the same indicator for a
turn any of them started (§10), and the composer raises it locally the instant it takes a
request. The dots are decoration: the indicator **MUST** still name her to a screen reader, and
honouring `prefers-reduced-motion` **MUST NOT** take it away — three steady dots say the same
thing without moving.

**The composer stays live while she answers, and a line typed then waits its turn.** Locking the
input for the length of a reply assumes the reply is the only thing happening, which on a local
model it never is: a person who thinks of the next sentence while she is still on the last one
should not have to hold it in their head. So the input **MUST NOT** be disabled by a turn in
flight — only by the voice warm-up (§9.9), which really does have nothing to send to. A line sent
then is **queued**: drawn in the column at once wearing a `queued` receipt, and sent when the
request ahead of it finishes, in order, one request in flight at a time — the queue is the
composer's, not the server's, so Stop can still mean "the one thing in flight". When it leaves the
queue its receipt reads `sending…` and its pending line is matched to its echo from then, not from
when it was typed. It goes by the wire a typed line would — the voice socket when her voice is on,
so a queued line is answered aloud like any other.

Sending **MUST NOT** interrupt her. It never did — the host serialises turns on one lock and one
inference gate (§10.5, §17.4) — but a queue that says so is worth more than a locked box that
implies the opposite.

**The caret belongs in the box.** Sending is not the end of the exchange — the next line is typed
in the same place — so the composer **MUST** return focus to the input the moment a line is sent
or queued, and a finished turn **MUST** return it too, unless focus is somewhere the person
deliberately put it (a panel, a control, the transcript). On a phone that distinction is the whole
of it: a keyboard appearing over her reply is the thing not to do, and a keyboard that stays away
while you are mid-sentence is the thing not to have done. Focus on nothing at all is one of those
deliberate places — it is what putting a phone's keyboard away leaves — so a finished turn
reclaims the caret only from the box itself or the Send button.

**The send control carries one word, and it is not Stop.** While a turn is in flight it reads
`QUEUE` (and a press or Enter queues, exactly as above); idle it reads `SEND`. A button that
turns into a square and cancels what you were waiting for is two actions wearing one affordance,
and at a glance it reads as neither. Cancelling is its own control: a Stop button **MUST** stand
beside Send while a turn is in flight (and only then), because a phone has no `Escape`; `Escape`
in the box is the same action from a keyboard. Either cancels the running turn — and **clears the
queue with it**, because a stop that leaves more work behind is not what the word means. It is the
way out of a turn that will not end, not a routine action.

**…and when the wait is her own work, name it.** One process-wide inference gate means a
background call — the memory write that follows a turn, a night's consolidation, her own goal
work — stands in front of the next thing you ask her, and the dots would be saying "she is
writing" while she is in fact writing something else. So a holder can say so: `busy {on, label}`
on the bus, sticky like `typing`, published when the call starts and cleared when it returns, with
a short human label ("writing in her journal"), through `Runtime.busy`. The post-turn memory write
**MUST** — it is the one that lands between her reply and your next line on every turn. Other
holders (a goal step, a night's consolidation, a greeting) **MAY** adopt it; until they do the room
shows dots for them, which is the honest fallback below. Holders may overlap: the label shown is
the newest still running, and the event clears only when the last one returns. A hold that is not a
moment **MAY** carry a `detail` — what it is waiting on, in its own words — and repaint it while it
runs (her model waking after a restart, §2.4, which is minutes and says how far it has got). A room drawing the waiting
indicator **SHOULD** show that label in place of the dots — `<her name> is <label> — just a
sec.`, or `<her name> is <label> — <detail>` when there is one — and **MUST** fall back to the dots when there is no label, or go back to them when the
model is free again. It is the same indicator, not a second one: two lines of status for one
wait is noise, and the room only ever needs to answer "what is she doing".

**…and when it is only her memory, it gives way.** Priority orders the gate's queue, but a call
already holding the model keeps it, and the memory write runs inside its turn, holding that
character's turn lock — so it stood in front of the next line to her whatever its priority, and in
front of every other character's on the node. So a person's line **MUST** mark them as waiting,
node-wide, from the moment it arrives — before HTTP admission and the turn lock — until
her reply is done and its post-turn write begins (`person_waiting`, `reply_given`).
This applies to typed lines, redos and spoken lines, including standalone streaming
chat, native voice, browser voice and
addressed World audio. A queued HTTP send, resend or regeneration **MUST** be
cancellable and release its mark on cancellation or refusal. A new voice turn **MUST**
mark the wait before joining the previous turn on the same socket. Her own greeting,
a murmur and another resident's
line mark nobody. While anyone is marked,
the post-turn write's model calls — the partner-model extraction and the summary — **MUST** give
way (`InferenceAdmission.gives_way`): one in flight, queued or generating, is cancelled, which
stops a local model within a token, or within one batch (512 tokens) while it is still reading the
prompt, and frees the slot; one not yet started does not start. The
journal line and the index row need no model and never wait. Work given up this way is **owed**,
not failed: the turn finishes without it, and the work is done again outside the turn, under the
Vault lock, at the next moment nobody on the node is waiting — giving way again if someone
arrives, and reading `USER.md` as it stands then. Each character **MUST** file the
unfinished model steps in turn order, including later turns received while there is
a backlog. A completed step **MUST NOT** run again when a later step gives way.
Retries wait outside the Vault lock for the shared GPU park to end and hold the
park gate while working (§7.6a). Cancelling a GGUF call while it acquires the model
or waits for its worker to start **MUST** leave the model available to the next call.
This holds when the utility model is local. A
hosted one is somebody else's machine and its calls are paid for, so they run out. Her own
thinking gives way by §17.4's rule, which this does not change. Live, 14 Dec 2026: one
character's extraction reasoned for seven minutes on the shared GGUF model and returned nothing,
and a selfie request to the other character waited 3 minutes 21 seconds behind it for a reply
that then took five.

**A draft is unfolded, not swapped in.** The runner publishes a `draft` a sentence or a line at a
time, on purpose (§10.5) — but replacing the bubble's whole text in one frame reads as a new
message arriving, and on a local model each one lands seconds apart. So the column **SHOULD**
grow the bubble to the new text over a few frames, showing exactly the characters the host
published and never ahead of them: it is a cadence, not a typewriter. A reply long enough that
unfolding it would be a scroll, and a reader who asked for `prefers-reduced-motion`, both get the
text whole. Nothing about the draft's *content* changes — the last frame is the sentence the
runner sent, and a commit still replaces the bubble in one move.

**A draft never outlives the turn it belongs to.** The accumulating bubble is the reply being
written; once that reply commits — or the turn ends without one — the bubble **MUST** go, whatever
path the committed line arrives by. That includes a line the room has already drawn (an SSE event
and a response body carrying the same id): the dedup that keeps one line from being drawn twice
**MUST NOT** leave its draft standing underneath it, because a dim copy of her answer below the
real one is precisely what a stale draft looks like. A turn with nothing in flight is the last
word: no draft remains in the column.

**The column survives a restart.** Every committed entry is *also* written to
`<vault>/state/conversation.jsonl` (`app/conversation.py`) and the ring is seeded from its tail
at boot, so a daemon that restarted overnight opens onto the end of the last conversation rather
than a blank column. The file is untracked and capped (~2000 entries, oldest let go), written
best-effort and never fsynced: it is the draw buffer for a chat column, and the ring — not the
file — is what a turn depends on.

**It is the same file the §7.1 window is built from, and there **MUST NOT** be a second.** A line
is one append-only row carrying both of its versions: `text`, the sentences the page drew, and
`raw`, what the model actually produced — tags and `*narration*` intact — because those differ and
both are needed. `raw` is what she *said*, not every token: a reasoning pass at the head of each
of a turn's passes **MUST** be taken out (its calls and their results stay). Only a reference
and display metadata may point to the separate reasoning in the corpus directory (§2.1). Left in, YuriCore's template — which drops a past reply's reasoning by keeping
what follows its *last* `</think>` — dropped every pass but the final one, so a turn that read a
note came back the next turn with no read in it. Either half may be written first (a reply is drawn before it is admitted; a
greeting the other way round), so each patches the row the other made. A row reaches the window
only when `SessionStore.append_message` admits it: far more is drawn than is prompted with, and
inferring membership from "has a session" would silently widen the next prompt. The §9.6 rollback
takes a line *out of the window* and leaves it on the page — you said it, and a chat that deletes
what you typed is lying about what happened.

**A line of yours that never got its answer can be sent again or deleted.** A line is
*unanswered* when it is yours, drawn, and unwound — her turn on it failed, was stopped, came back
empty, or was barged in on — and the host **MUST** say so: an `unanswered {id}` event on the bus
when a text turn breaks before it commits (a failure *after* her reply is drawn is not one), and
`unanswered: true` on its `GET /api/history` row, so every room and every reload draws it the
same. Every room with a chat column **MUST** show such a line its receipt ("no reply") and two
always-visible controls beside it, disabled while the composer has a request in flight:
**resend** — `POST /api/chat/resend {id, session_id?, client_id?}`, the same words (and picture,
while it is still on the shelf) as a fresh turn at the bottom of the column, run by the composer
like any turn, with the old line removed under the turn lock in the same step the new one is
drawn, so a send refused before then leaves the old one where it was; where her voice is on, the
answer **MUST** be read out (§9.11), since a line that failed aloud is owed one aloud — and **delete** —
`POST /api/chat/discard {id}`, on a second press, which appends a `discard` record and drops the
row from every reader. Both publish `message_removed {id}`, and either leaves her previous reply
the newest line again, so it may be asked again (§39). A line that was answered **MUST** be
refused (409): only a line nothing else holds — no memory, no corpus record, no window line — may
be forgotten. A line that never reached the host at all is the page's own: resend says it again
from the composer and delete simply takes it off. A process that dies mid-reply unwinds nothing,
so the host **MUST** look when it opens the conversation: the newest line of yours in a session,
with no reply of hers after it, is unanswered. A murmur or a photo that landed is not a reply to it.
The sending room **MUST** keep a failed line available for manual recovery. When the
request loses its connection, advise checking whether the line arrived before resending.
When the reply failed, point to Resend. Any diagnostic supplied for that line belongs
in expandable plain text. Enter during input method composition **MUST NOT** send a turn.
Until 25 Dec 2026 such a line read as answered for good, and sending it again was refused. A reply you had her say again (§39) stays one line: its
alternatives ride the row, and the fold hands every reader the one that stands. `GET /api/history?before=<message id>&limit=` walks back
through it, which the chat surface **MUST** offer as a single control at the top of the column
loading **six** older lines a press, holding the reader's scroll position across the insert.
A page **MUST** open on that same six and no more: the control can only appear when something
older than the opening window exists, so a wider one is a threshold in front of the feature —
open on a hundred and the walk does not exist until the hundred-and-first line. One earlier
line is the whole requirement.

The chat is the *visible* conversation, not her memory — the Vault stays the only durable
record of what she *knows*, nothing in the transcript file is ever read back into a prompt, and
the rules match: a barged-in turn drops its draft and commits nothing; ambient lines appear in
the chat but never persist as memory (§9). Typing in the chat composer rides the shared
text-turn runner (§10.5), keeping full turn semantics. Each of her committed lines carries a
control that reads it back out in her voice (§9.11). Desktop-pet windows (§6.5) hide the
chat column; the composer moves to the hover bar.

## §3 — The body: the VRM stage

*(Amended by §40.7: for residents of a simulated World, 3D body rendering moves to `VrmBody` inside the world view, narrowing `VrmStage` to desktop pet mode (`?desktop=1`), studio preview, and legacy non-resident rooms.)*

- §3.1 **The frontend build.** three.js + `@pixiv/three-vrm` (+ `-animation`) are `npm`
  dependencies pinned in `web/package-lock.json` and bundled by **Vite** into `web/dist`
  (`web/vite.config.js`), so they receive upstream security updates via `npm audit` /
  `npm update`. The server serves `web/dist` at `/` and the large runtime binaries
  (`web/models`) at `/models` (`yurios/world/main.py`). Build step: `cd web && npm ci && npm
  run build`. The Live2D client under `web/live2d/` is its own raw-served app (§6.6).
- §3.2 **The per-frame update loop** **MUST** follow this manual order exactly and **MUST NOT**
  call `vrm.update()`: animation mixer → animated material uniforms → bone overrides →
  `humanoid.update()` → gaze → blink → emote → viseme → `expressionManager.update()` (commit)
  → constraints → **spring bones last**. Getting this order wrong is the classic failure mode
  (physics and expressions fight).
- §3.3 **Load passes:** `removeUnnecessaryVertices`, `combineSkeletons`, `frustumCulled =
  false` on every node, the look-at quaternion proxy, facing normalized to −Z, and `.vrma`
  clips re-anchored at the hips so she doesn't teleport to the animator's origin.
- §3.4 **The expression catalog.** The brain emits palette *names* (`neutral, happy, sad,
  surprised, shy, thinking, playful, tender`); the map from name → VRM expression weights
  **MUST** live in the frontend (`web/js/stage/EmoteController.js`), so the brain stays
  renderer-agnostic. Every palette name **MUST** resolve to a composite of the six VRM preset
  expressions (`happy, angry, sad, surprised, relaxed, neutral` — the only names guaranteed
  across VRM models), and the six preset names **MUST** also work directly (they are
  `VrmController.set_expression`'s catalog, §4). The emote blender **MUST NOT** stage `blink`
  or `aa` — those channels are owned by the blink controller and the viseme driver.
- §3.5 **Cheap aliveness:** procedural blink on a random timer, gaze that tracks the camera by
  default with idle saccades, and a looping idle `.vrma`. These run client-side,
  unconditionally — she is never a statue, even with the server gone.
- §3.6 **Degrade gracefully.** Without WebGL (or with the model missing) the page **MUST**
  still run the voice loop.

## §4 — The control channel (`avatar` events on the bus)

The Python-side **`VrmController` method surface is canonical** — the strings the tick loop
holds (§15.5). It **MUST** expose at least: `set_expression, set_expression_raw,
look_at_camera, look_forward, look_at, look_at_anchor, look_at_entity, set_bone, reset_bone, set_mouth, set_material_color,
play_animation, load_model`, plus the legacy sanctuary scene channel `set_rain` (retired for residents of a simulated World, where weather belongs to the World per §40.8). (A `music` channel stood beside
it until its only driver, the `play_music` hand, was retired; it was removed with the hand rather
than kept as a string nothing pulls.) It runs in-process
on the app's event loop; every method publishes **one `avatar` event on the `EventHub`** (§10),
fanned out to every attached frontend over `/api/events`.

Command shapes ride the envelope `{"type":"avatar", "op": …}`:

```jsonc
{"type":"expression",     "name":"happy", "intensity":0.8}   // §3.4 catalog
{"type":"expression_raw", "values":{"blink":1.0}}
{"type":"look_at",        "mode":"camera"|"none"}
{"type":"look_at",        "target":{"x":0,"y":1.2,"z":-1}}
{"type":"look_at",        "entity":"player"}                 // simulated world actor (§40.7)
{"type":"look_at",        "anchor":"window"}                 // simulated unit anchor (§40.7)
{"type":"bone",           "name":"rightUpperArm", "euler":{"x":0,"y":0,"z":-75}}
{"type":"bone_reset",     "name":"rightUpperArm"}            // name optional
{"type":"mouth",          "value":0.5}                       // manual override (§5)
{"type":"material_color", "material":"Tops_01_CLOTH", "color":"#223"}
{"type":"animation",      "url":"/models/idle.vrma", "loop":true, "fadeIn":0.3}
{"type":"load_model",     "url":"/models/avatar.vrm"}
{"type":"rain",           "intensity":0.6}                   // scene channel (§6)
```

Turn expressions ride this channel too (§10): the voice route realises an expression as
`set_expression(name, reset_ms=0)` (hold semantics), so one lane carries the face for every
body and every open page, scripted or spoken. The frontend **MUST** auto-reconnect. Events
arriving before the model loads **MAY** be dropped, except persistent appearance state
(material colors, rain intensity), which the hub keeps **sticky** and **MUST** replay
to every new subscriber before its first live event. Malformed JSON is logged and dropped.

## §5 — Visemes: real lip-sync

- §5.1 The mouth **MUST** be driven from the **RMS amplitude of the audio actually playing** —
  a WebAudio `AnalyserNode` on the playback graph (`web/js/viseme.js`) staging the `aa`
  expression in loop step 9. Because the analyser reads the same buffers the speaker plays,
  mouth and voice cannot drift.
- §5.2 The driver **MUST** apply attack/release smoothing and a silence gate (perceptual
  `amp^0.7` curve, fast attack, slower release, gate below ≈ 0.04, weight cap ≈ 0.7) so the
  mouth doesn't chatter on noise or freeze open between sentences.
- §5.3 When audio is present the text-length flap **MUST NOT** drive the mouth. The `mouth`
  command (§4) remains the puppet-channel override for scripted use. The full phoneme tier is
  the documented upgrade seam, deliberately not built: amplitude-on-real-audio already gives
  exact sync; phonemes add mouth *shape* at the cost of a heavier dependency.

## §6 — The sanctuary scene

*(Amended by §40.7: the procedural room §6.1–§6.2 described was retired on 2026-12-08. Her room is her World: `/characters/<id>/sanctuary/` opens `/worlds/{wid}/` for every way in but the desktop window (§40.6), giving her a home first when she has none (§40.7), and the cat lives on there as a procedural actor. What this section still governs is the page that is her body alone — the desktop window (§6.5) — the other bodies (§6.6–§6.8), and the chrome, gate, rain bed and resolution tiers they share.)*

- §6.1 *Retired on 2026-12-08 (§40.7).* The room was a small unit high in a stacked block over
  the Sprawl — a lamp, a rain-struck window facing the camera with the city beyond it, a window
  seat, a single plant on the sill, and furnishing around them — built as procedural three.js in
  `web/js/stage/SanctuaryScene.js` and `web/js/stage/sanctuary/`. Her room is now the World she
  lives in (§40.6–§40.7), a Skyreach (§40.7) unless somebody has placed her elsewhere. The cat
  (lorebook "The cat") is `ProceduralCat` (`engine/packages/adapters/three/src/cat/`), which the
  World view mounts in a World's first unit. Its body is made at load, not shipped: a sculpted,
  skinned coat built a few milliseconds a frame so the page never stalls on it. It reads the unit
  rather than a list of authored perches — warm spots by the stove, the rugs and the floor under
  each window from the scene's boxes, walls and anchors, and flat tops of the furniture by looking
  down at the drawn models (`ThreeStage.surfaceBelow`) — and walks round the furniture on a floor
  grid. It sleeps most of the time, is busiest at dawn and dusk, keeps warm when it is cold, watches
  a window when it rains, and goes to see whoever has come in, then leaves them be for a while.
  Someone walking at it moves it on. It MUST NOT leave a raised place on foot: getting down is a
  jump to the floor. It is unnamed on purpose — naming it is {{user}}'s, and §27's promise scenario already assumes
  she has cat names to sleep on. The room survives only as the shipped companion's lore (her card's
  SCENARIO and `HOUSE_PLACE` in `world/situation.py`), which a resident's World line outranks
  (§40.7).
- §6.2 The procedural set this section specified — canvases drawn at boot, the baked city, the
  glass shader, the post chain — went with §6.1. What remains holds for the body page (§6.5):
  there are no binary scene assets in git under `web/` (world-engine assets under `engine/` are
  governed by §40.3). Rain **MUST** respond to the `rain` command (§4) as a synthesized rain-noise
  bed (client-side, `web/js/rain-sound.js`) whose gain follows intensity; the page draws no rain.
  The rain **MUST** be off by default: `RAIN_INTENSITY` defaults to 0, at which the host sends no
  `rain` scene at all — her situation and selfie prompts say nothing of weather, and the options
  bar's rain switch stays hidden until a `rain` command above 0 arrives. Cost is a first-class
  constraint: this GPU is usually also holding her model (§3), and on a handset it is also holding
  the browser. The page therefore **MUST** carry reduced tiers of resolution, decided in one place
  (`web/js/stage/quality.js`) and forceable with `?fx=full|low|phone`: `low` — a narrow window or a
  large touch display — and `phone` — a coarse pointer on a small screen — each cap the pixel ratio
  and the drawn pixels lower. A tier is a guess about a device, so the client **MUST** also
  measure: it watches the frame clock and gives render resolution back until the frame fits.
- §6.3 The page chrome carries **the switchboard's design system** — one look across the
  character board (`web/dashboard/`), both bodies (§6.6) and the shared `.env` panel (§11):
  Inter for prose, IBM Plex Mono for the small uppercase labels, 1px rules and 2px corners on
  green-black, an acid-lime accent, and mint/amber/red for live/near/failed wherever a state is
  shown. Entering a character **MUST NOT** feel like leaving the app. The chrome floats over
  her and recedes — a topbar and a column at the edges, translucent, never a frame around her.
  The camera is fixed — her whole body in frame, with subtle mouse parallax — not an
  orbit-controls model viewer: somebody, not an asset to inspect.
- §6.4 **The enter gesture.** The page **MUST** gate on one click before connecting the
  sockets, so the `AudioContext` is user-activated and the greeting (§9)
  is audible. The text and 3D entry buttons **MUST** stay disabled until their click
  handlers are attached. Reserve space for startup status so updates do not move the
  button. Show a short summary with the service log under **Startup details**. The
  **boot board** (`yurios/world/boot.py`) supplies that log through `/api/boot`.
  The SSE stream opens after the gesture. A service **MAY** declare itself non-blocking:
  it keeps its line on the board and
  still lands terminal, but is left out of `done`, so the gate does not wait on it. That is for
  a service the rooms genuinely degrade around and no other — the embedder is the one (§2.4),
  because a recall without it is an empty Vault rather than a broken turn. Everything the gate
  *does* wait on **MUST** still reach a terminal state, so nothing is left pending for an event
  that may never come. Desktop mode (§6.5) auto-enters but **MUST** still resume a suspended context on
  first click, so the worst case is a quiet greeting, never a dead one.
- §6.5 **Desktop presence — the room, set aside.** `python -m yurios.world --window` **MAY**
  host the served page in a frameless, transparent, always-on-top native window (pywebview;
  `yurios/world/window.py`) pointed at `?desktop=1`, so she floats on the desktop. What the flag
  *means* is the page's decision: the page builds no room in any mode (§6.1), and in desktop mode
  the desktop is the room — the renderer **MUST** clear to alpha 0, a neutral light rig **MUST**
  light her, the camera frames the full body, and the chrome recedes to a hover bar.
  With the transcript hidden, both bodies **MUST** show her live draft and completed reply as
  text above the composer, including when her voice is off (§9.10). The reply **MUST** remain
  readable when the controls fade, and long replies **MUST** scroll within the window.
  The window is frameless, so it
  has no title bar to close it from: both bodies **MUST** carry their own close control
  (`web/shared/desktop-close.js`), shown with the rest of the hover chrome. It asks the host —
  `DELETE /api/characters/<id>/desktop`, loopback only — to end a window the host spawned, and
  falls back to `window.close()` when the answer is `closed: false`. It **MUST NOT** depend on a
  script bridge into the window: pywebview builds its `js_api` with `new Function`, which this
  page's CSP (§11.6) forbids, and that CSP is not to be loosened for it. Both sockets, every §4 command,
  the tools, and ambient life are unchanged; `rain` arrives as sound only. Not required for the
  DoD. The Electron shell **MUST** run sandboxed without Node integration, grant only
  the selected HTTP(S) origin's main-frame microphone, and deny camera, screen capture,
  popups and foreign-origin navigation in both permission-check and request phases.
  When an owner token is configured, the launcher **MUST** hand the shell the room URL and the
  token separately: the room as `--url`, the token in the shell's environment and never on its
  command line or in a printed or logged line (§11.7). The shell pairs its window with it, and
  its notification feed, which runs outside the page and has no session cookie, **MUST** send it
  as a bearer token.
  A house that is **already running** floats a character the other way: `--attach <id>` starts
  no server and opens the same window on `/characters/<id>/sanctuary/?desktop=1` (or the Live2D
  body by `?character=`), signed in (§11.1) with the token from its own
  `.env` whenever an owner token is configured. The host spawns it (`yurios/world/desktop_windows.py`)
  from `POST /api/characters/<id>/desktop`, which the switchboard's tile and drawer call, and
  directly from the tray's character rows (§18.4.7), which share the same rules. That route **MUST** answer only a direct local
  request — a loopback peer carrying no forwarding header, the boundary's own test (§11.1), since a
  reverse proxy on this box connects from loopback for someone who is not here. The window opens
  on the host's own screen, so a paired remote device has no business there — and
  the board **MUST NOT** offer the button off this machine. It **MUST** refuse a character who is
  not running or still in review, **MUST** answer 503 with the reason when this machine cannot
  open a window at all (no pywebview, no graphical session) rather than spawn a process that
  dies in the log, **MUST NOT** open a second window for one who is already out,
  and the host **MUST** close a character's window when she is stopped, archived or purged from
  the board, and every window when the house goes down. Each attached window keeps its own
  browser profile under `.yurios/windows/<id>/`. Which body an attached window floats is
  **hers**: her record's body backend when it names one, else `DESKTOP_BODY` — read from
  the record when the window opens (`CharacterHost.desktop_body`), so a body changed in the
  switchboard is the one the next window wears without restarting her, and two characters
  out at once may float different bodies. The host passes it as `--attach <id> --body …`, and
  her portrait, when she has one, as `--icon=<path>` (`CharacterHost.desktop_icon`): the house
  reads it from the registry, because a second process opening the registry can rewrite the
  file under the house that owns it.
  The window **MUST** tell the desktop it is YuriOS. Before Qt starts, its application name and
  desktop file name are `yurios`, and so is `RESOURCE_NAME`. That makes the X11 class
  `yurios`, which a dock matches to the AppImage's `yurios.desktop` (§45.6). Unnamed, Qt took
  the script's name, and the dock showed `__main__.py` with a stock icon. Her portrait is the
  window's own icon, for a dock with no menu entry to match.
  A display that gives the page no WebGL cannot have her body: a virtual machine without 3D
  acceleration, where the only renderer is Mesa's `llvmpipe` and Chromium refuses WebGL on it,
  or a graphics driver that isn't working. The page **MUST** then go on without a stage
  (`web/js/stage/no-body.js`). The chat, her voice and the rain carry on, every avatar command
  lands on a stand-in that does nothing, and a note in her place says why. A failed stage
  **MUST NOT** end the page's boot: it once did, which left no body, no chat and no voice, and
  nothing on screen to say so.
  The window's dependencies are the `[desktop]` extra (pywebview and Qt's web engine, ~800 MB),
  and `install.sh` **MUST** offer it rather than leave it behind a flag nobody knows to pass:
  asked once, yes by default with the size said first, before the system packages (the answer
  also decides the libraries Qt draws with), wherever a window could open — Linux with a graphical
  session, or macOS — and someone is at a terminal. It **MUST NOT** ask in an unattended run, on
  WSL (whose window is a Windows-side browser that never loads pywebview), on a `--thin` install,
  or once `--desktop`/`--no-desktop` answered; a rerun over a venv that already has pywebview
  keeps the extra without asking. The reason the host gives when no window can open names that
  installer, not a bare `pip`, which is seldom the one in this install's venv.
- §6.6 **The second body.** A Live2D web client is served at `/live2d/` (`web/live2d/`). Its
  Cubism runtime and default rig are third-party and are never committed — they live in the
  ignored `web/live2d/vendor/` — so a room that opens without them (its config answers
  `runtime_ready: false`) **MUST** ask the house to fetch them, `POST /api/live2d/runtime`
  (`world/live2d_vendor.py`): one download however many rooms ask, the runtime held to its
  reviewed SHA-256s, the Hiyori rig from Live2D's Sample Data CDN. While it runs, and when
  it fails, the stage **MUST** say so and why; a blank stage is never the answer, and the
  room's voice and composer **MUST NOT** wait on it. `scripts/fetch_live2d.py` fetches the
  same pieces, and the alternative rigs, ahead of time. The room carries the §2.6 chat column and one
  `events.js` that maps
  `avatar`/`expression` events from `/api/events` onto the pixi body. Audio rides `/ws/voice`
  unchanged; `/api/config` answers which rig to mount — on a host, `GET
  /api/characters/<id>/config` (`world/host/bodies.py`) resolves it from her record and the
  body library (§6.8) at request time; the runtime's own (`yurios/world/routes/live2d.py`)
  sees only the vendor rigs and is what a single-companion page asks.
  `DESKTOP_BODY=vrm|live2d` (or `--window --body …`) picks which body the §6.5 window floats
  for the house; a character's own body backend overrides it for her window (§6.5, §6.8).
  The Live2D body realises only the `expression` op — it remains a guest, not a second puppet.
- §6.7 **No body at all.** A **text client** **MUST** be served at `/text/` (`web/text/`, and
  `/characters/<id>/text/` on a multi-character node), because a room she cannot be reached
  in is not a feature: an integrated GPU, a phone on a train, a screen reader and a remote
  session are all normal ways to want her. It is a **separate page**, not a mode on the body page's:
  it builds no WebGL context, loads no VRM and imports none of the body page, so the ~1 MB of
  three.js never reaches a client that will not draw. What it carries is everything that is
  not a body — the §2.6 transcript, the §24.3 inner-life panel, the §11 `.env` panel and
  gauge, the two footer switches (§9.10, §10.5, with Telegram sending **off** by default in
  here), and the §9 voice loop with its mic and barge-in intact — over the same `/api/events`
  bus and the same `/ws/voice` socket, byte for byte (§10). `avatar` events still arrive and
  are simply not realised. The §6.4 enter gesture still applies: autoplay policy does not
  care that there is no body, and her greeting still has to be audible. The switchboard
  (§6.3) **MUST** offer all three ways in for every character.
  Every browser room's voice mute, microphone, reply-length nudge (§38) and chat-thinking
  switch **MUST** sit in a collapsible options bar above a separate input/send row.
  The bar starts collapsed and **MAY** remember its open state per character in the browser.
  The current chat model **MUST** remain visible with the bar collapsed, with its full route
  readable on expansion — and, for a `gguf/` model, the device it runs on beside it, with the
  reason on expansion (§2.4). The controls **MUST** fit a phone viewport without horizontal page
  scrolling; the input and send button **MUST** stay together on one row.
  The Live2D (§6.6) and VRM (§6.5) bodies **MUST** use the same controls and brain-state
  handling as the text room. The VRM body's rain mute belongs in that drawer too. On a phone,
  expanding options **MUST** give the chat column enough space to keep sending accessible.
  In desktop-pet mode (§6.5), the whole composer **MUST** move to the hover bar together,
  including its options and picture attachments.
- §6.8 **Her body, from the house's library.** The host keeps one **body library** at
  `DATA_DIR/bodies/` (`characters/bodylib.py`): VRM models (`vrm/<id>.vrm`) and Live2D rigs
  (`live2d/<id>/`, unpacked), each with a `<id>.json` beside it naming its title, size and source
  file. It lists, beside the uploads, what ships — the bundled `web/models/avatar.vrm` (id
  `bundled`) and every vendor rig from `desktop/avatar_models.py` that is actually fetched —
  as `builtin` entries that can be worn and **MUST NOT** be removed. It is the house's rather
  than any one character's, because two of them may wear the same body, and outside every Vault
  because a binary that size has no place in its history; it is not a card field and an exported
  card **MUST NOT** carry a body. A character names one of each by id — `body.vrm` (blank: the
  bundled body) and `body.model` (her Live2D rig) — and `body.backend` says which of the two her
  desktop window floats (§6.5). An id the library does not know resolves to the default for its
  kind, so a removed body or a card from another house puts her in *a* body, never an empty room.
  The surface is the studio's **Body** page (§30): both shelves, who wears what, an upload at the
  foot of each, a **Wear** button that puts a body on her *and* makes its kind the one she floats,
  a two-button switch for which kind floats on its own, and removal on a second click rather than
  a browser dialog. A **preview** shows the body she floats, or whichever one is clicked, without
  putting it on her (`web/studio/bodypreview.js`): a VRM on the room's own `VrmStage`, framed head
  to feet with the room's idle playing, and a rig on the Live2D room's own runtime, each loaded
  only when first needed, one canvas per kind for the page's life, paused while it is off screen. The switchboard's profile names her bodies and links there. The routes:
  `GET /api/bodies` (both shelves with `worn_by`), `POST /api/bodies/{vrm|live2d}` (multipart),
  `DELETE /api/bodies/<kind>/<id>` — whoever wore it is set back to the default in the same
  request — and `GET|PUT /api/characters/<id>/body` for what she wears (`{backend, vrm, live2d}`,
  each optional; an unknown id is refused, not saved). The answer carries `vrm_url` and
  `live2d_url`, the files a room loads, so no page decides a fallback for itself; uploaded files
  are served under `/api/bodies/…` with `Cache-Control: no-cache` and a VRM's `?v=` set to its
  mtime. An upload **MUST** be checked before anything is kept: a VRM (at most 128 MB) is a glTF 2
  binary whose length matches its header and whose JSON names `VRMC_vrm` (1.0) or `VRM` (0.x)
  (`characters/vrmbody.py`); a Live2D rig is one zip (at most 256 MB, 512 MB and 4,000 files
  unpacked) of a Cubism 3+ rig — a `.model3.json` whose `.moc3` and textures are in the zip, with
  no entry that is absolute, climbs out with `..`, or is a link. Anything else is refused with
  the reason, shown beside the upload that failed, and leaves nothing behind. A change to her VRM
  — worn, or removed from under her — publishes a `load_model` avatar event, so an open VRM room,
  the desktop window included, changes body without a reload; the room **MUST** dispose of the old
  model's GPU resources and put her idle back on. A Live2D rig is read when the room loads. A
  `body/body.vrm` left in a character's folder by the build that kept bodies there is filed into
  the library at the host's start and worn by her (`world/host/bodies.py`).
## §7 — Tools via MCP: the hands

- §7.1 **Built-in tools, real MCP.** An in-repo MCP server (`yurios/world/tools/server.py`, FastMCP
  over stdio) exposes exactly:

  | tool | args | returns | side effect |
  |---|---|---|---|
  | `set_timer` | `minutes` (0 < m ≤ `TIMER_MAX_MINUTES`), `label?` | `{id, label, seconds, due}` | host schedules the announcement (§7.5) |
  | `cancel_timer` | `timer?` (a running timer's id or label; empty when exactly one is running) | validation contract, then `{status:"cancelled", id, label}` after host realisation | host takes the countdown off the board and lets go of any goal mirroring it (§7.5) |
  | `create_goal` | `text`, `kind?` (`task` or `reach_out`) | validation contract, then `{status, id, text, kind, state}` after host realisation | host adds or deduplicates an authoritative standing goal (§7.5, §22.1) |
  | `take_selfie` | `look?` (the whole picture in her own words), `scene?`, `framing?`, `lighting?`, `mood?`, `wardrobe?`, `avoid?`, `style?`, `style_request?` (chat evidence), `mode?`, `rating?` (see §7.6) | `{id, look, scene, framing, lighting, mood, wardrobe, avoid, style, mode, rating, kind:"selfie", status:"started"}` | host renders off-turn, posts the photo (§7.6) |
  | `show_picture` | `subject` (required — the whole picture in her own words; no library, no slots), `avoid?` | `{id, subject, avoid, kind:"picture", status:"started"}` | host renders off-turn *without her likeness*, posts the picture (§7.6) |
  | `web_search` | `query`, `k?` (≤ `SEARCH_RESULTS`) | `{query, results:[{title, url, snippet}]}` | none (§7.7) |
  | `read_page` | `url` | `{url, title, gist, chars, text, status:"read"}` | host shelves the full text as knowledge (§7.7, §20) |
  | `research` | `topic`, `depth?` (≤ `RESEARCH_MAX_PAGES`) | `{id, topic, depth, kind:"research", status:"started"}` | host searches, reads and shelves off-turn, posts what it found (§7.7) |
  | `world_go_to` | `place` (unit, semantic anchor, `'home'`, floor/lift stop, or landmark) | `{status:"queued", intent_id, kind, target}` | host dispatches multi-level movement intent over `host-v1`; outcome returns as `intent_outcome` (§40.8) |
  | `world_approach` | `person` (actor id or name) | `{status:"queued", intent_id, kind:"approach", target}` | host dispatches approach intent over `host-v1` (§40.8) |
  | `world_use` | `object`, `verb?` (default `'use'`) | `{status:"queued", intent_id, kind:"interact", target, verb}` | host dispatches interaction intent over `host-v1` (§40.8) |
  | `world_look_around` | *(none)* | `{status:"query"}`, hydrated in-process to cached perception JSON | none; host hydrates synchronously from `WorldModelStore` (§7.5, §40.8) |

  The surface **MUST NOT** grow a shell — the heavy, sandboxed hands are a named later rung
  (§26). With `SELFIE_BACKEND=off` neither camera tool **MUST** be advertised: no hand, not a
  dead one; with `SEARCH_BACKEND=off` the three web tools **MUST NOT** be advertised either; for
  non-residents (`WORLD_ENABLED=0`) the four `world_*` tools **MUST NOT** be advertised.
- §7.2 **A genuine MCP client, and more than one server.** The brain side **MUST** connect over MCP
  (`yurios/world/tools/client.py`, stdio, spawning `yurios.world.tools.server`), discover tools
  with `list_tools`, and build the §7.4 directive from the discovered schemas. If the SDK or
  server fails, the build **MUST** degrade to tools-off and keep talking; `/api/health` reports
  the truth. Spawning the server **MUST NOT** hold up the rest of boot: her mind and channels
  continue, the host opens its port, and the boot board (§6.4) stays on `loading` until
  discovery finishes (or fails). A turn that arrives before her hands are wired **MUST** wait for
  that answer, on its own task and for at most `HANDS_WAIT_S` (5 s), and then see no tools; asked
  in it for a timer or a selfie, she **MUST** be told her hands are still waking up. With no tools
  and no word of why, she said the timer was set. The stdio session **MUST** still
  live on the event loop (anyio cancel scopes cannot move to a thread); only the wait is
  off the boot path. While the spawn is in flight `/api/health` **MUST** say so rather than
  `off`, which is the answer for a character who has no hands at all and not one whose hands
  are seconds away; a stage still loading is **NOT** a degradation. Her mind waits longer: its
  first tick **MAY** wait for discovery to
  settle, bounded, and on its own task only (§26.3).

  `MCP_SERVERS` **MAY** name a JSON file in the conventional `{"mcpServers": {…}}` shape, whose
  servers are mounted alongside hers behind the same `ToolRunner` seam (`MultiToolRunner`), so the
  brain still sees one runner and one flat list. Unset, the behaviour **MUST** be identical to the
  single-server case. Her own server **MUST** be mounted first and tool names **MUST** stay
  unprefixed, so a third-party server cannot shadow one of her hands — the collision is dropped and
  logged. A configured server that fails to start **MUST** be skipped rather than costing her the
  others. A third-party server **MUST NOT** be started before the owner allows her
  tools (§44.6), and **MUST** then be mounted without a restart. Tools discovered from a mounted server **MUST** be admitted to the §7.3 allowlist at that
  server's rate (or `TOOL_RATE_EXTERNAL`); tools from her own server **MUST NOT** be admitted this
  way, because their configured rates encode decisions discovery cannot see.
- §7.3 **Guardrails.** Every call **MUST** pass `yurios/world/tools/guard.py`: an **allowlist**
  (exactly the discovered tools; anything else denied), **per-tool rate limits** (token bucket
  on the injected clock), a **per-turn call cap** (`TOOL_MAX_CALLS_PER_TURN`, **16**: how many
  calls one reply — or one step of her own work, §26.2 — may chain, each result back before the
  next), a **per-call timeout**, and **result truncation**. Catalog tools (`list_notes`, `read_note`,
  `read_skill`) **MUST** keep a higher bound than the default 600-character fact cap: a listing is
  the result, not a fact to speak to, and cutting `list_notes` mid-JSON is how a diary folder became
  a days-long loop (she never saw `count`). `list_notes` **MUST** put `count` first, drop `mtime`/`dir`
  from each row, and clip from the end of the file list so a truncated payload is still valid
  JSON that names how many files there were. A catalog tool **MUST** size its own answer to fit
  its bound as the answer is sent — FastMCP's indented JSON, escapes included, not the compact
  form — so the guard's cut never lands inside one; and every place that hands a result back to
  her (a reply, a goal step, a night's job) **MUST NOT** cut a catalog tool's result below that
  bound (`guard.RESULT_LIMITS`, read through `mind/hands.bounded` on the mind's side). Live, a
  goal step's 4,000-character cut sat below a 4,000-character page's ~4,200 on the wire, and
  every long note reached her without the `end_line` that said where it stopped. A folder that is not on the desk **MUST** say so
  rather than returning an empty listing that reads as "kept-memory is empty". Every call —
  allowed or denied — **MUST** append one JSONL audit line
  (`ts, tool, args, verdict, duration_ms, result`) to `TOOL_LOG_DIR`. A call that ran out of time
  **MUST** say so in that `result` and in what she reads ("timed out after 10s"), never an empty
  string: a blank failure cannot be told apart from a broken tool. She can be *asked* anything; the
  guard decides what her hands actually do. **Every audited call MUST also be a notice in the
  chat**: one `role: "tool"` row in the conversation log (§2.6) naming the tool, the argument that
  says what it touched, and — when it was refused or failed — why, published on the `message`
  event like any line. The row **MUST NOT** enter a prompt's window, the inbox, or a channel's
  outbound stream; it is a record on the page, not something she said. A call she made working on
  her own (any correlate kind but a reply, a greeting, a murmur or a reach-out) is marked
  `background` and drawn quieter. A call made mid-reply lands above the words still arriving. A
  notice for a call on one note of her desk (`read_note`, `write_note`, `append_note`,
  `edit_note`, `count_note_lines`) **MUST** carry that note's whole path as `note` — the text may
  clip it — and, for a read, the lines it covered as `lines` (`[first, last]`, `last` 0 for "to the
  end"). The page **MUST** draw that path as a control that opens the note in a popup, through the
  same `GET /api/mind/workspace/file` the FILES tab reads, with a read's lines marked and scrolled
  to: what she has been reading is one click from the chip rather than a tab away. The popup shows
  the note as it is now and says so. A refused or failed call's path is a control too — what she
  tried to do to a note is the case most worth a look — and a note that is not there says so in
  the popup. A `delete_note`'s path is not: there is nothing to open. A `web_search` notice
  **MUST** carry the query and the rows that came back (`results`: at most 10 of
  `{title, url, snippet}`, each field clipped), taken from the tool's whole answer — which the
  guard hands its observers as `full` and **MUST NOT** write to `calls.jsonl`, whose line keeps
  200 characters — because nothing else keeps them and a search run again later is a different
  search; its query is the control, and the popup lists the rows, each a link out. A `read_page`
  notice **MUST** carry the address the page landed on (`url`, the one its shelf copy is filed
  under); its address is the control, and the popup shows the shelf copy
  (`GET /api/mind/research/page?url=`, found by the URL's digest) with a link out to the page,
  and says so plainly when no copy was kept. A link out **MUST** open a new tab with no referrer,
  and only an `http(s)` address is ever a link.

  **One reply is one dedupe scope** (`Guard.turn()`): the same tool with byte-identical arguments
  twice in one reply is refused as *already done this turn*, costing no rate budget. The read-only
  desk hands (`READ_ONLY`: `read_note`, `list_notes`, `count_note_lines`, `read_skill`) are a
  repeat only while nothing else has run: any other call admitted in the same reply **MUST** clear
  them from the scope, because reading a note back after changing it is how she checks the change
  landed, and refusing that read is refusing the check.

  **The mind gets a second Guard, not a share of this one** (§26). Its `rates_per_min` is built
  from `TOOL_RATE_MIND_*` over `MIND_TOOL_ALLOWLIST` alone, so a night of autonomous work cannot
  leave the morning's request rate-limited and the reverse holds too. Both instances **MUST** write
  to the same `calls.jsonl`: there is exactly one honest record of what her hands did. What
  distinguishes them is the correlate kind `mind_tool` (§24.2), which also gives the debug page its
  "what did she reach for on her own" filter. The conversational `Turn` dedupe has no counterpart
  here, because the mind has ticks rather than turns; its scope is a **persistent fingerprint
  ledger** in `state/engine.json`, per-tool and never shorter than `MIND_CONSIDER_COOLDOWN_S` — a
  cooldown that expires before the goal is re-appraised is not a cooldown. The `READ_ONLY` hands
  **MUST NOT** be booked on it: the loop the ledger stops is a goal re-making one call every hour,
  and re-reading her own desk makes nothing — the step that reads is the cost, and it runs either
  way. They still count against `MIND_TOOL_CALLS_PER_DAY` (§26.4).
- §7.4 **The in-stream call protocol.** A `## TOOLS` block in the system prompt — filed after
  her card and before what changes now and then (§2.1), because the catalogue changes only when a
  server does — instructs the model: speak a short lead-in sentence first, then emit `[[tool_name {"arg":
  value}]]`. The streaming parser (`yurios/world/tooltags.py`) **MUST** strip markers from
  speech, tolerate token-boundary splits, and drop unknown or oversized markers
  silently (a 12B local model *will* emit a broken one). Because the tools whose argument is
  *prose* (`write_note`, `append_note`, the selfie `look`) ask that model to be a JSON
  serializer for a paragraph it is still composing, the marker grammar **MUST** be read as the
  model writes it, not as the directive asks for it. These recoveries are **REQUIRED** before a
  drop. **The closer is two brackets with optional whitespace between them** (`]]`, `] ]`,
  `]\n]`) — the live 12B writes `}] ]` consistently, and an `endswith("]]")` test leaves that
  marker open to swallow the rest of the stream, her next sentences and her next marker with it;
  a stray bracket left inside the body is trimmed. A malformed argument object **MUST** be
  re-read leniently (`json` still owns every scalar, list and nested object; a prose string runs
  to its real terminator, so a literal newline or an unescaped `"` inside it costs nothing). And
  a marker left open at end-of-stream whose body is otherwise complete **MUST** be salvaged.
  A tool name glued to its object with no space (`read_note{"path": "…"}`) or written as a
  parenthesized call (`read_note("path")`, `read_note({"path": "…"})`) **MUST** be the same
  call: the name is the leading identifier, a JSON object is the arguments, a parenthesized
  object is unwrapped, and a parenthesized positional list is zipped onto the discovered
  property names in schema order. All of these are self-validating: they only ever yield a
  call that parses.
  A doubled expression tag (`[[tender]]`, `[[happy]]`) is the §6.1 emotion
  channel with an extra bracket, **not** a tool: rewrite it to `[tender]` so the
  face still changes. Live, those names were parsed as calls and denied "not a
  tool she has", which both wasted an audit line and stripped the tag from speech.
  A marker that still cannot be read **MUST NOT** fail silently — it appends an audit line
  (verdict `dropped: malformed marker`), is marked as unrun in the verbatim record, and earns
  **one** re-emit pass per turn. Silence here is not neutral: the broken marker stays in the
  transcript, so next turn she reads it back as evidence and reports the work as done.
  On a closed marker: guard-check → MCP
  call → a **continuation stream** (original messages + the partial reply + a `((tool result:
  …))` cue) the model finishes as the same turn — so she *speaks to* what her hands found.
  The cue (`CONTINUATION_CUE`) **MUST** say that the pass is the same reply and not a new one:
  add only what the result changes, re-greet nothing, re-set no scene, re-ask no question already
  asked, and stop once the piece is said, because the reply-length note (§38) covers everything
  she says that turn. "Continue the same spoken reply" alone was read as room for a reply per
  pass: one "good morning" became five tool rounds and ~3,300 visible characters, each round
  greeting again and asking the first round's question again.
  A catalog is evidence only of its catalog: after `list_notes`, the continuation **MUST** say
  that paths and sizes are not file contents, **MUST NOT** invite a claim that those files were
  read, and **MUST** direct her to `read_note` or to state the scope she could not inspect.
  A continuation **MUST NOT** repeat what the previous pass already said: the model reads
  "continue from where you left off" as "say it again, then continue", so the echo is matched
  against that pass and dropped (`_EchoSkipper`). Matching **MUST** hold rather than swallow, so
  a continuation that merely *opens* the same way is released whole and never begins mid-clause.
  A pass ends at the call it closes, so words that arrive after that call in the same streamed
  chunk **MUST NOT** be spoken (they stay in the verbatim record): the model has often started on
  what it expects next, and live that was a `((` copying the tool-result line into her reply.
  First audio **MUST NOT** wait on a tool: the lead-in sentence reaches TTS before the call runs.
  Barge-in **MUST** cancel the continuation, and a barged-in tool turn persists nothing.
  The block lists each discovered tool with its **whole** description, unwrapped to one line: a
  description is prose whose newlines are typography, so truncating at the first one keeps a
  fragment and discards the sentences that say *when to reach for the tool* — a hand she can
  call but was never told the purpose of is one she does not use, which is indistinguishable
  from not having it. A length cap **MAY** bound a mounted third-party server (§7.2) but
  **MUST** sit above every first-party description. The catalogue line is the tool's name
  and its description, **not** a `name(args)` signature: small models copy the signature as
  the call. The grammar is taught by a **concrete**
  example; a metavariable like `tool_name` in the block is emitted verbatim by small models and
  arrives at the guard as a call to a tool that does not exist. Every parameter **MUST** be
  explained in its tool's description — the schema carries names and types, and the description
  is the only place their *meaning* reaches her; an undocumented optional argument is one she
  fills with the prose that had nowhere else to go. The client **MUST** fit arguments to the
  discovered schema before the call: coerce what is coercible, drop an **optional** argument
  that cannot be made to fit so the tool's own default applies, and leave a **required** one for
  the tool to reject with its own better message. A fumbled optional scalar **MUST NOT** cost
  the call the required arguments the model got right.
  **A call she was asked for is made, not described.** When a message plainly asks for timers of
  stated lengths, or for a picture of her (`app/core/asked.py`, read by rule), and the hand is
  offered, the request **MUST** carry a note after the history naming the hand; a tool result
  **MUST** say what is still owed; and a reply that ends with a call still owed **MUST** get one
  further pass asking for only that call, again only if the last ask produced one. Words in that
  pass **MUST NOT** be spoken or recorded unless it makes a call: she may have been asking
  something first, or saying no. A reply said again (§39.2) and another resident's message
  **MUST NOT** be read this way. Live, two timers asked for in one message became one timer and
  "both are set".
  A model's own call markup in the stream (DeepSeek's DSML, bars single or doubled) **MUST** be
  read as the call it names only when the active chat model is a DeepSeek model — so non-DeepSeek
  models quoting untrusted text cannot be tricked into invoking tools. Whatever the model, it
  **MUST** be held back from speech like a marker (including a block the stream cut off, which is
  salvaged or dropped, never spoken): the local 9B writes it too, and it reached the chat as code.
  From any other model it **MUST NOT** run, and earns the broken marker's one re-emit pass, unless
  its text is already in the prompt, which makes it a quotation.
  The verbatim record a turn keeps **MUST** rewrite it as the `[[…]]` marker so her own history
  never teaches her the other format.
  **Ambient and compose lines (`stream_ambient`, `MindLoop._compose`) MUST be tool-free by default.**
  Because ambient cues (such as `RESEARCH_TELL_CUE`) may carry untrusted external excerpts and run
  outside Mind `Hands` guardrails (§26.3), `_stream_unprompted` **MUST NOT** add `## TOOLS` or
  enter `_stream_with_tools` unless a trusted caller explicitly passes `allow_tools=True`. Outside
  text, as defined below, **MUST** be wrapped in its delimiters, and autonomous `read_page` calls
  **MUST** be restricted to URLs returned by `web_search` in the same session, named in the task/brief,
  or already shelved locally.
  **The label goes where outside web text goes.** Outside text is the result of `web_search`,
  `read_page`, `research`, or an MCP server explicitly configured with `"trusted": false` (an error
  included). Owner-uploaded shelf documents (§20.2), owner-handed `inbox/` files (§34.6), built-in
  tools, and MCP servers without that setting are the owner's own, and **MUST NOT** be wrapped as
  untrusted external data. Outside text **MUST** be wrapped in compact attribution delimiters
  (`[Web excerpt: …]` … `[/Web excerpt]`) whenever it enters a prompt, with forged delimiters neutralised regardless of case or spacing.
  Built-in web results **MAY** be stored clean in the verbatim record and diary so persistent files
  stay compact, and **MUST** be wrapped on read when entering a prompt (`mend`); explicitly untrusted
  MCP results stay framed so later turns still recognize them. A cut that takes one end of a block
  **MUST** put it back, and legacy `[UNTRUSTED EXTERNAL DATA]` records **MUST** remain readable. A
  prompt holding a labelled block **MUST** carry the brief reading note (`UNTRUSTED_DATA_NOTE`) in
  its system prompt (never fused as a safety warning onto the user's message). The label is advice
  to a model and not a permission: no guard on her hands may depend on it.
- §7.5 **Semantics.** The MCP server is the *contract and audit point* for `set_timer` — it
  validates and records, and a request past `TIMER_MAX_MINUTES` **MUST** be refused with what
  to do instead (a `reach_out` goal, when `create_goal` is offered), since the bound alone sent a
  3-day reminder round a daily workaround timer — but the **host** schedules the wake (`yurios/world/tools/timers.py`,
  on the injected clock), because only the host owns her voice; when a timer elapses she
  **MUST** announce it through the ambient seam (§9), queued until deliverable.
  A timer is a promise, so it **MUST** outlive the process: the board is written to
  `<vault>/state/timers.json` on every change and read back at construction (untracked and
  best-effort, the inbox's rules — a board that cannot be saved is still a board). A timer's
  `due` is an absolute wall epoch, not a countdown, so one that elapsed while the host was down
  is simply already due and lands on the first poll with no catch-up path; the `timer` signal
  **MUST** carry `late_s`, how late it was noticed. How late it *is* **MUST** be measured from `due`
  as she is asked for the line, after any wait for her model, and from two minutes on she **MUST** be
  told it; an announcement **MUST NOT** be discarded and composed a second time if generation itself
  crossed that threshold, since composing twice only makes the announcement later. A timer that is not late
  **MUST NOT** be described to her as prompt, and no announcement may tell her that the thing it is
  for is done: a timer counts time, and she has neither done nor checked it. A timer
  more than a day past due — longer than `TIMER_MAX_MINUTES`' own ceiling, so no longer a
  promise anyone is still waiting on — **MUST** be dropped on the way in rather than announced.
  Landing is not delivery: a timer that has elapsed **MUST** stay on the file until its
  announcement is delivered, and only then be removed (`TimerBoard.ack`), so a restart between
  the countdown landing and the announcement landing restores it as already due rather than
  losing it. A landed timer leaves the public snapshot when it lands. A crash between delivery
  and `ack` may announce it twice; that is the accepted side, never zero times.
  The board's pending promises **MUST** be visible as a due-ordered `{timers:[{id,label,due}]}`
  snapshot at `GET /api/timers`, scoped by the same character dispatcher as every other runtime
  route. Every add and landing **MUST** publish that complete snapshot as sticky `timers` state
  on the §10 bus, including the empty snapshot when the last countdown leaves the board; a room
  that opens late must not need to reconstruct promises from tool-call history.
  A pending timer **MUST** be cancellable, both by her and from the room. `cancel_timer` is
  advertised wherever `set_timer` is; the server only validates which one, and the host
  resolves it against the board — an exact id, else a whole label, else part of one — and
  **MUST** refuse, naming what is running, when that is not exactly one pending timer, so she
  can neither claim a cancellation that did not happen nor pick one of two for herself.
  `POST /api/timers/{id}/cancel` is the room's door, and the inner-life panel's timers list
  **MUST** carry a cancel control on every row. Either door removes the timer from the board at
  once (not on the next tick), saves the file and publishes the snapshot. A landed timer is
  past cancelling: it has already gone off and its announcement is on its way.
  A timer **MAY** repeat (`every`: `days:` and the weekdays, Monday 0, at one time of day, or
  `every:` and seconds; a public row carries it only when set). As one occurrence lands, the next
  **MUST** go on the board under the same id, before the first is said. Occurrences missed while
  the host was down are owed once, not each, and never end the run. A goal mirroring it stays open,
  with its due time moved on, until it is cancelled. A goal mirroring
  the cancelled timer (`meta.timer_id`) **MUST** be abandoned rather than left owed by a
  countdown that no longer exists — directly from her hand, as a `goal_decision` from the
  room's — and a promise REFLECT files after its timer was cancelled is filed abandoned.
  With no mind running (`MIND_ENABLED=false`, Chat only, or background work paused, §44.6) the
  host **MUST** keep the promise itself: a plain chat line in the house's words, from no model,
  late or not, under the same delivery id, held through the house's Quiet and then acknowledged.
  A timer her mind had noticed but not announced when it was paused is told the same way.
  Deliverable is a voice injector **or** a chat viewer (a text room or the
  terminal, which do not open `/ws/voice` while muted). With no injector the
  announcement **MUST** land as a proactive chat line on the EventHub rather
  than wait forever for a socket that page never opens. With no injector
  **and** no viewer, the line **MUST** still land, stamped `unheard`, so the
  inbox and the doorbell (§18.4) carry the promise instead of the tick
  re-queuing it until someone walks in.
  When REFLECT also files the future delivery as a goal (§22.1a), that goal **MUST**
  retain the successful timer contract's id and actual due time. It **MUST NOT** close
  merely because the countdown elapsed: it closes only after the announcement reaches
  voice or chat (including an `unheard` delivery), so a failed compose remains owed. The
  mirrored goal remains visible but **MUST NOT** enter ordinary goal appraisal or work:
  the timer board is its sole executor, or “due soon” sends it early and the countdown
  sends it again.
  `create_goal` **MUST** be advertised only when the mind is on. The server validates a concise
  goal and its kind, but the host-owned `GoalStore` **MUST** perform the mutation: `goals.md` is
  one lifecycle read-modify-write store and the spawned tool process must not race the mind for
  it. The continuation **MUST** receive the actual assigned id and whether an equivalent open
  goal already existed. From a goal step the mind's hand path performs the mutation instead,
  under §22.1c. A `write_note` under `workspace/goals/` **MUST NOT** claim or imply that
  it created a standing goal. A request that both reviews existing goals and creates one **MUST**
  retain the tools block while still receiving §22.6's authoritative status reminder. Because a
  recent failed turn may show `write_note` masquerading as creation, an explicit creation request
  **MUST** repeat the `create_goal`, not-workspace rule on the post-history user turn whenever that
  hand is available.
  A conversational tool that satisfies the whole of an open standing goal **MAY** carry that
  goal's exact id plus `completes_goal=true`. Open-goal prompt lines **MUST** expose the ids, and
  tool descriptions **MUST** reserve the flag for the entire observable success, never one step.
  A synchronous effect such as scheduling a timer **MUST NOT** close the goal until host
  realisation succeeds; a start-don't-await effect **MUST NOT** close it on `{status:"started"}`
  and closes only when its successful `task_completion` lands. An absent id or flag changes no
  goal state.
- §7.6 **Her camera: `take_selfie` / `show_picture`, start-don't-await.** The two hands that
  share a camera teach the one lesson the others can't: **a slow tool must not sit inside the turn.** A hosted render takes 10–30 s;
  dead air after her lead-in would read as a hang. So the tool follows the *start work, never
  await it* rule: the MCP server carries her ask through — `look` is the whole picture in her own
  words and **MUST** lead, the library slots refine it, a named template key
  renders from the library, anything else passes through verbatim, the contract refuses nothing
  (its tool description **MUST** be built *from* the library — the same merged book the host
  renders from, overlay and its optional `tool_hint` line included — so the model's choices
  can't drift from the yaml) — and returns `{status:"started"}` immediately; the turn ends on
  budget. A slot she did *not* name **MUST NOT** be rolled for her: the library is optional
  shorthand, and a rotation she never asked for is how one request became two different photos.
  **A `look` is freestyle**: a library key her hand names beside one **MUST** be dropped, because
  models fill every slot they are offered and a preset composed after her words contradicts them.
  A slot she phrased herself **MUST** still pass through, and so **MUST** a `pinned` row, which is
  only ever a deliberate ask. The owner's own shots (below) keep whatever they name.

  **Chat style requests.** On a user turn the character **MUST** leave `style` empty unless
  asked for a medium. She **SHOULD** copy the medium directly. To translate a request
  or carry forward a previous style, she **MUST** quote the current request in
  `style_request`. The host **MUST** check the supplied quote against the original
  user message, or the complete literal style at word boundaries when no quote was
  supplied. Both checks ignore case and normalize whitespace. On a mismatch it
  **MUST** omit the style. The character interprets the quote. The host **MUST NOT** infer a medium from language-specific keywords.
  Autonomous and owner shots require no quote. Dropping a field **MUST NOT** make a
  nonempty shot eligible for rotation. The continuation and subsequent conversation
  window **MUST** use the effective fields of a successful chat shot. Keep the original
  call in the audit and corpus. Record omitted field names and reasons in the shot plan,
  without copying discarded text or the quote into image metadata.
  What she leaves unnamed **MAY** be filled from the live situation instead (the hour as light,
  the weather on the glass — `render_visual_situation`), and that filling **MUST NOT** argue with
  anything she did name: a picture she placed herself gets no context appended at all.
  The
  shipped library stays in the everyday register; personal registers layer on from an optional
  user-supplied overlay file inside the installation folder (`SELFIE_TEMPLATES_EXTRA`, merged
  key-by-key — forge/templates.py). What such a file says is the owner's and **MUST NOT** be filtered
  or refused for its content; only where it sits is checked (§11.3). A character **MAY** carry her own library at
  `data/characters/<id>/selfie.yaml` (`SELFIE_TEMPLATES`, edited in the card studio), and when
  she does it **MUST** *replace* the shipped book rather than merge over it — an overlay can only
  add rows. Shipped scenes **MUST NOT** assume a particular character's anatomy or signature outfit. The tool description **MUST** be built from the same merged book, so what she is
  offered is always what her camera would compose. The env overlay still layers over whichever
  base wins.

  `show_picture` is the same camera pointed away from her — the street below, a sketch, whatever
  she is describing and would rather show. It has **no library, no slots and no rotation**: the
  `subject` is the whole prompt, because no menu could anticipate what she might want to show
  you. Her likeness **MUST** be left out of that frame (`include_character=False`) — a photo of
  the rain does not have her in it just because she took it — and both tools **MUST** share one
  lab, one VRAM loan and one announce path, differing only in what is in the picture.

  When a picture reaches the chat, a goal she promised that was only waiting for it **MUST** close,
  unless its words are about a different picture, and the journal **MUST** say the user has it: the
  night reads that line, and planned to deliver pictures that had been looked at for hours.

  Whose likeness `take_selfie` renders **MUST** come from the running character's own
  `appearance.yaml` (§31.2, `SELFIE_CHARACTER`), never from whichever character the house
  happens to ship; a character with no appearance file **MUST** render a neutral stand-in, because
  a photo of the wrong person is worse than a photo of no one. The **host**
  realises the shot: `yurios/world/selfies.py`'s `SelfieLab` renders off-turn through the forge
  (`yurios/forge` — the locked art register, the selfie template library, provenance stripping),
  saves the PNG + a provenance sidecar under `SELFIE_DIR` (served at `/selfies/`), posts an
  `image_url` `message` to the chat (`proactive`), and offers one spoken line through the ambient
  seam — dropped if she's busy, because the photo itself already landed. The default backends are
  GPU-free: `openrouter` (default `bytedance-seed/seedream-4.5`; point `SELFIE_MODEL` at
  `sourceful/riverflow-v2.5-pro` for the brand-art register) or `mock` (deterministic
  placeholders; the tests). Three opt-in backends render locally instead, each on a user-supplied
  single-file checkpoint that is never shipped: `diffusers` (an SDXL UNet), `krea2` (a Krea 2
  diffusion transformer, kept in INT4 and never dequantized — at bf16 it fits no consumer card)
  and `anima` (an Anima checkpoint: the Cosmos Predict2 diffusion transformer and its text
  adapter, in bf16). Which of them a given checkpoint needs **MUST** be read off the file itself
  (`forge/backends/sniff.py`), so `SELFIE_BACKEND=diffusers` names *the local camera*, not one
  architecture. The two transformer checkpoints carry no text encoder or VAE; those come once from
  a companion Hugging Face repo (gated for krea2, public for anima), and the companion's own
  copies of the weights the checkpoint *does* carry **MUST NOT** be fetched. Any backend that
  cannot run — `openrouter` with no key, a local one missing deps, its checkpoint, or (krea2)
  access to the gated companion repo its text encoder and VAE come from — **MUST** say so with one loud WARNING at boot and report `<backend> (unavailable — why)`
  as its status, and **MUST NOT** be replaced by `mock`: a placeholder delivered as her photo is a
  picture she did not take. `mock` renders only when `SELFIE_BACKEND` names it. The lab **MUST**
  ask the backend whether it can run before every shot, and before any park, so a drive mounted
  after boot brings the camera back without a restart; a shot it cannot take fails
  like any other render. A key is read at start. A failed render **MUST** become a quiet chat
  message, never a crash and never silence — one refused for an unavailable camera names why, and
  one refused for a missing key says how to add it.

  **Visual identity.** Import and first start **MUST** derive a compact likeness from visual
  traits, excluding outfits and lore to the extent identifiable. A SOUL-only character's
  source is PERSONA Appearance, never CONSTITUTION Identity. Automatic refresh **MUST**
  preserve owner edits. Only a verified generated output or exact legacy reproduction may
  be migrated, with a backup before replacement. Studio **MAY** propose a utility-model
  refinement on explicit request. Applying it **MUST** reject stale or custom files.
  The next shot **MUST** read the current appearance, including triggers and references.

  **Selfie planning.** The tool and owner accept optional free-form `style` and `mode`
  (`auto` by default or `minimal`). Only an entirely empty shot, with no live situation,
  **MAY** rotate or receive an everyday wardrobe. No preset is required for any request.
  A freestyle look or free-text slot **MUST** omit shipped art wording, explicit style **MUST** replace all
  art wording. A separate `quality_positive` **MUST** survive both in auto mode.
  Minimal mode **MUST** omit all five wording fields and live situation.
  The character **MUST** be asked to select a rating from the visible content of
  each selfie in the same call that describes it. The shipped tags are general,
  sensitive, nsfw and explicit. The tool and DREAM **MUST** preserve a missing rating.
  Every camera **MUST** inherit house ratings unless overridden by exact checkpoint
  filename or hosted model id. Each list defines its own tags and meanings.
  The owner **MAY** supply a configured tag or disable tagging with `off`.
  For automatic owner requests, an absent or invalid character rating, or a list
  different from the one shown in the original character prompt, the running camera
  **MUST** ask the character's chat model to choose from the active definitions.
  It **MUST** use the expanded visual description that will be rendered, excluding
  exclusions, identity, live situation, model wording, chat history and prior ratings.
  This call **MUST** run off-turn before any VRAM loan and respect the park gate.
  It **MUST NOT** classify by word matching or substitute a default rating. Only an
  exact configured tag (case and surrounding whitespace aside) **MAY** be emitted.
  An invalid answer **MAY** be retried once. If unresolved, including when the model
  is offline, the shot **MUST** proceed untagged with the reason in the plan.
  The planner **MUST** include a selected tag in the positive prompt even in minimal
  mode and record the original request, definition, emitted tag, decision source and
  profile in the shot plan. It **MUST NOT** add a selfie rating to `show_picture`.
  Preserve explicit exclusions first, then template and personal exclusions before generic
  negatives. SDXL **MUST** put optional art wording last, move a long identity after the
  scene while keeping its trigger, retain the full text across chunks and use each tokenizer's
  padding ID after EOS when available. Pool from the second encoder's first chunk.
  Anima and Krea 2 **SHOULD** expand the text context to fit longer requests up to
  4,096 tokens, recording overflow beyond that limit. Unsupported local checkpoint
  layouts **MUST** fail before parking. Studio shot preview
  **MUST** use the same planner without loading weights or generating an image. Report
  estimated counts as estimates, record the plan in the sidecar, and leave picture-only
  requests free of likeness and personal exclusions.

  **Chat description format.** The `look_format` setting **MUST** follow the same
  per-model precedence as camera wording below. It selects fixed instructions for the
  chat model, `compact` (short concrete phrases, SDXL default) or `prose` (natural sentences,
  default elsewhere). The studio **MUST** offer both and inheritance. The format
  name **MUST NOT** become part of the image prompt.

  **Long chat drafts.** For user-turn selfies on SDXL in `auto` mode with compact wording,
  if the character's `look` exceeds 48 estimated tokens and the running chat model is
  direct local GGUF, the camera **MUST** attempt an off-turn edit before any rating
  inference or VRAM loan. It **MUST** respect the park gate. Only this local edit may
  use the original message alongside the draft. No history, tools, rating or persona.
  The request takes precedence over conflicting composition in the draft. Ask for the
  subject and state of dress, requested pose or setting, view and crop, with front
  view and full body as defaults. All four **MUST** be printable strings. Only pose may be
  empty. Accept a single JSON object, optionally in a Markdown code fence. The
  targets are 30 words total and 48 estimated tokens after deduplicating tags.
  For invalid or over-target output the camera **MUST** retry once with tighter
  instructions under the same 45-second deadline. Use the first complete on-target
  edit. Otherwise **MUST** keep the complete edit with the lowest estimated token
  count that improves on the original, even if the retry fails. If none improves
  on it, retain the original. **MUST NOT** truncate a field or change other inputs.
  Keep the initial call in the audit and record the effective `look` in the
  template and the edit outcome in `plan.compaction`. Owner, autonomous, minimal
  and prose shots **MUST NOT** be rewritten.

  **How the camera words a picture** (`forge/prompts.py`): the general register is prefix,
  identity when present, scene and postfix, with base and applicable personal negatives.
  Selfie planning above determines which fields apply and their order. The five fields — positive quality, style prefix, postfix, negative, person negative —
  **MUST** be settable for every model, for one architecture (`sdxl`, `krea2`, `anima`,
  `openrouter`, `mock`) and for one model (a checkpoint's file name, or a hosted model id), so two
  checkpoints of one family can be worded differently. They resolve through four layers, each
  winning outright over the ones before it — the shipped register, the house's
  `DATA_DIR/selfie-prompts.yaml`, her `appearance.yaml`, her own `selfie-prompts.yaml` — and within
  a layer the narrowest cell that sets a field wins. An empty field **MUST** mean "inherit", never a
  value, and an appearance field that only restates the shipped register is not an override. The
  wording **MUST** be resolved per render against the backend actually holding the card, so an
  edit reaches the next shot without a restart; a file that will not parse costs its own wording
  and a WARNING, never the shot. The studio's Selfies section edits her layer and the house's,
  showing for each field which layer and cell it comes from and the prompt her camera sends now.

  The same lab is reachable from owner HTTP without going through a hand: `POST /api/selfie` and
  `POST /api/picture` (and the per-character forms under `/api/characters/<id>/…`) start a render
  with the same contract the tools produce. They **MUST NOT** spend a Guard token or a mind tick.
  Owner shots **MUST** stamp `_deliver: "vault"` so they land on the gallery and **MUST NOT** post
  a chat bubble — a CLI render is not a line she said.

  **The shelf is a page** (`web/js/gallery.js`, `yurios/world/gallery.py`): the chat column's
  fourth tab — **gallery** — is everything her camera has made, read newest-first *through the
  forge's own ledger* (`generations.jsonl`) so it can never disagree with the files, and answering
  on a character whose loop is stopped, because a shelf of photographs is history. It **MUST NOT**
  fetch anything until the tab is opened and **MUST** page (`GET /api/gallery?page=&limit=&view=`): the
  shelf grows forever, thumbnails are the saved PNGs themselves, and a room nobody is looking at
  must not be pulling a hundred of them down a socket. A ledger line whose PNG is gone is dropped
  inside the pager, so a deleted photo costs a page a hole rather than a broken tile.

  Each picture takes **a score out of ten** (`POST /api/gallery/rate`, `null` clears), and that
  score **MUST** land in an append-only sidecar keyed by file name (`selfies/ratings.jsonl`, last
  line wins) rather than in the render's provenance — the same separation §37's 👍/👎 keeps for a
  reply: a judgement that arrives long after the thing it judges never edits the record of how
  that thing was made. It is the camera's missing feedback loop — backend, checkpoint, sampler and
  library rows are a dozen knobs with no record of which ones ever took a good photograph, and a
  score beside the seed makes that a question the ledger can answer.

  Each picture also says **where it went** (§18.2a): "sent in chat" or "seen", with the date, from
  `seen.jsonl`; or, while it is on her list of pictures not yet sent, the days it has left there
  and a **Mark as seen** button (`POST /api/gallery/seen {name, seen}`) that takes it off.
  "Seen" carries an undo (`seen: false`), which puts it back for whatever days it has left. The
  answer — on the list or not, and for how long — is the server's, so the button waits for it
  rather than guessing, and the change is published on the bus for every open room.
- §7.6a **One card, one pipeline** (normative). A host runs every character in one process
  against one GPU, and each of them builds a camera of its own — so the card, not the character,
  owns what is resident on it. A local backend **MUST** be shared by every character that asked
  for the same checkpoint on the same device with the same settings
  (`forge.backends.make_backend(shared=True)`): a pile of weights has nothing per-character about
  it, and what does differ — her template library, her name on the provenance — lives in
  `ImageForge` above the backend. At most **one** resident render pipeline **MUST** be warm on the
  card at a time (`world/vram.claim_card`, keyed on the backend so cameras sharing one hold a
  single claim between them), and a render **MUST** claim the card before it loads, so a
  neighbour's weights are gone by the time this one measures what is free. Renders on a
  card-holding backend **MUST** serialise process-wide; a hosted backend holds no card, shares
  nothing and **MUST NOT** queue behind another character's render.

  This is the same rule §16's park window and the `ParkGate` already follow, arriving late for the
  third thing on the card. The gap it closes: the "may my pipeline stay warm" test asks whether
  her *brain* still has room beside it, so a character whose brain is hosted — no local model on
  this card at all — answers yes forever, and every camera keeps its own copy of the same
  checkpoint resident until one of them cannot load.

  Where the GPU shares the machine's RAM (Apple silicon) there is no free VRAM to read, and the
  test **MUST** be made against Metal's working-set budget less what the pipeline holds of it. Free
  memory is not the measure: macOS swaps to make some, so with her model and the camera both paged
  out a 16 GB Mac reported no memory pressure while the reply after a selfie took 26 s for 9 s of
  work. Below `SELFIE_WARM_HEADROOM_GIB` the pipeline **MUST** be dropped after the render, by
  default and with nothing to configure; `SELFIE_UNLOAD_WHEN_TIGHT=false` keeps it loaded anyway,
  on any card. Memory torch only caches is not the pipeline's: it **MUST** be handed back before
  the measurement, or the render's leftovers unload a camera that had room to stay.

  The park itself is decided there by size, before the render: her model **MUST** be lent when
  Metal's whole budget is less than the camera's resident floor plus `SELFIE_WARM_HEADROOM_GIB`.
  It **MUST NOT** be decided by free memory, for the reason above: a render left beside her model
  on a 16 GB Mac took sixteen minutes, about ninety seconds of it steps. `SELFIE_LLM_PARK=false`
  still turns every park off. Such a render takes minutes, so a caller at the `ParkGate`, a
  person's turn included, **MUST** wait for it rather than go through at the card's ninety-second
  cap and load her model back beside it; the wait keeps a cap of its own (thirty minutes) for a
  render that never ends. A model load that slipped past the gate waits as long.

  A person **MUST NOT** wait for the whole of such a render. While one is held at the gate it
  **MUST** pause at its next step: the camera drops its weights and keeps the picture so far, her
  model comes back, and the gate opens (`SelfieLab._between_steps`, `ImageBackend.set_down` /
  `pick_up`). It **MUST NOT** hold both models at once. When nobody has written for 45 seconds and
  no call is under way, the gate shuts, her model is lent again, and the render goes on from the
  same step to the same picture. Background work at the gate pauses nothing, and neither does a
  render on a card of its own, which is over sooner than two models change places. A cancelled
  render **MUST** end at its next step, paused or not. Live, 25 Dec 2026: replies sent during a
  render took 324 to 358 seconds.
  On Apple silicon the SDXL camera **MUST** decode in tiles of 256 px: with the library's 1024 the
  last decode of a hires picture peaked within half a GiB of all a 16 GB Mac allows, and at 512 it
  still added 4.4 GiB to the weights, against 1.2 at 256.

  A turn held at the gate **MUST** say so through `busy` (§2.6): "taking a photo", or that another
  character's picture has the GPU. When a render ends, her next prompt **MUST** be offered to the
  read-ahead (§2.4). A loan closes her in-process model, so the prompt states it had kept
  **MUST** be set aside in memory, the last used first and at most 512 MiB of them, and given to
  the context that replaces it when that one has the same file and the same options; otherwise
  they are dropped. They **MUST NOT** keep the closed context alive, and none may be held once her
  model's reload has been tried.

  A pipeline that did stay warm **MUST** still be dropped after `SELFIE_UNLOAD_AFTER_S` of no
  renders (default 3600). The same hosted-brain case that answers the headroom test "yes forever"
  would otherwise hold the card until restart — observed as eleven gigabytes still resident nine
  hours after the last selfie. 0 drops it after every render; a negative value keeps it, matching
  `VOICE_UNLOAD_AFTER_S`. A new render **MUST** cancel a pending unload so a shot taken fifty-nine
  minutes later still hits a warm pipeline. A hosted backend holds no weights and **MUST NOT**
  arm a timer.

  Dropping a pipeline **MUST** hand back the host memory its weights held, not just the VRAM. A
  checkpoint is read into RAM on a worker thread — and under model CPU offload it lives there — so
  glibc files it in per-thread arenas that `free` keeps for reuse: a teardown that releases every
  reference, collects and empties the CUDA cache still leaves the process the checkpoint's size.
  Every local backend's teardown **MUST** end with `kernel/heap.trim_heap` (`malloc_trim(0)` on
  Linux, a no-op elsewhere) — observed as ~15 GB, most of it in swap, after two unloads in one
  process, of which the one call returned 13 GB. The rule is not the camera's alone: the voice
  stack's empty-room unload and the GGUF park drop weights the same way and **MUST** end with the
  same call.

  The LLM park (`world/vram.LLMParker`) lends the card's chat models, not the rendering
  character's. When it parks it **MUST** evict every LLM the LM Studio server has loaded — hers
  and any other character's, or anything else loaded there (`lmstudio.loaded_llms`) — and **MUST**
  give each back afterwards: hers as she is pinned at boot, anyone else's in the context window it
  was loaded in, never in hers. Embedding models stay. A character whose brain is hosted is not
  thereby exempt: observed as an OpenRouter character's selfie dying of OOM beside a neighbour's
  LM Studio model, while the neighbour's own selfie parked that model and rendered. For the same
  reason the park's quiet wait **MUST** count every character's live turns, not only the
  renderer's — each turn is entered on the process-wide `ParkGate` after its `wait()` — so the
  model is never pulled out from under a neighbour's reply. Asking the server what is loaded is an
  HTTP call and **MUST** stay off the event loop.
- §7.6b **A picture on its way says how far it has got.** From the moment a shot bound for the chat
  waits or renders until it lands, fails or is stopped, the lab **MUST** say so on the bus:
  `selfie_progress` `{id, noun, phase, label, started, client_id?, step?, steps?, percent?, eta_s?}`,
  sticky under its id so a room opened halfway through knows too, and cleared before the picture is
  posted. `label` is the host's sentence for the phase (`world/shot_progress.py`): queued behind
  another picture, waiting for a quiet moment, making room, loading, drawing, sharpening (the
  second pass), paused to answer somebody (§7.6a), finishing. A shot bound for the vault says
  nothing: no picture would arrive to end it.
  A local camera reports its load and each step (`ImageBackend.progress`), on the render's own
  thread and, on Metal, only once the step has really been drawn. `percent` is of the whole render,
  a step of the larger second pass counting for the pixels it draws. `eta_s` **MUST** come from
  evidence: this render's own steps once two are done, before that the median of the same camera's
  last five renders (the ledger's `seconds`, which leaves out any pause), and with neither there is
  none. A camera that reports no steps gets no `percent`, and a room **MUST NOT** draw one for it.
  A failure to report **MUST NOT** fail the render.
  Each room draws one row per shot between the column and the composer, where it **MUST** stay in
  view whatever is said or scrolled and **MUST NOT** cover a line, with a clock of its own so a phase
  that sends nothing still visibly moves, and takes it down on the picture's `message`, on any
  `selfie_status` but `started`, and when its stream reopens (the replay redraws a live one). Only
  the sentence is announced to a screen reader, not each step.
- §7.7 **The web: `web_search` / `read_page` / `research`, and what she reads she keeps.** The
  three hands arrive together or not at all — searching with no way to open what you found is half
  a capability — behind one `SEARCH_BACKEND` knob whose default is `off`.

  Search **MUST** sit behind a `SearchProvider` seam (`yurios/world/tools/search.py`) with an
  offline fake, and the reference backend **MUST** be a **self-hosted SearXNG** instance. It is
  chosen for needing no key *and* no third party: the record of
  what she searched for is a file on the user's own machine. The instance's JSON format is disabled
  in stock SearXNG, and the resulting 403 **MUST** be reported as that rather than as an HTTP error,
  because a bare 403 sends the reader to authentication. The instance is a container. When
  `install.sh` is asked for web search and cannot set it up, its closing message **MUST** say that
  and why, never only how to ask again; on a Mac with no container runtime it offers to install
  one (Colima, through Homebrew), which `yurios start` then starts with her. A rerun **MUST NOT**
  turn off web search that `.env` already has on unless `--no-web-search` says so.

  The search **MUST** send `SEARCH_LANGUAGE=auto` unless the user set a language: SearXNG then
  resolves it from the request's locale and falls back to all regions. A language code has its
  engines search one region. Observed on one instance, 5 Dec — not a rule about SearXNG or about
  DuckDuckGo: the same query got DuckDuckGo's CAPTCHA every time with `en` and ten results every
  time with `auto` or `all`, alternated seconds apart, and `en` had been the shipped default. On
  another, 25 Dec, it gave the CAPTCHA with `auto` as well. A
  browser's own request can resolve `auto` differently, so the instance answering a browser is not
  proof that it answers her. The new default reaches no install whose `.env` already names a
  language — installs before then copied `en` from the template — so `yurios doctor` **MUST** show
  the language her searches send and say so when it is a code.

  SearXNG lists the engines that did not answer in `unresponsive_engines` — blocked, suspended, or
  one that simply timed out — and still answers 200. A response with **no results and engines
  listed there** **MUST** be raised as a failure naming exactly the engines listed, each with its
  own reason, never returned as an empty search: "nothing found" and "nobody would look" are
  different sentences for her to say. Before raising it, the search **MUST** ask once more, within
  the same timeout, naming other engines (`FALLBACK_ENGINES`): a stock instance leaves on only two
  general ones, so when DuckDuckGo gives a CAPTCHA a query the other has nothing for came back
  empty. The error then names the engines that refused either time. It **MUST NOT** say every engine refused (an engine that
  answered with nothing is not listed), and it names the language only beside a CAPTCHA. The
  failure's own words, bounded (`DIAGNOSTIC_CHARS`), **MUST** reach the chat line, the run's record
  and the completion's `error` — not the exception's class name, which is all "RuntimeError" ever
  told anyone.

  Fetching **MUST** sit behind a `PageFetcher` seam (`yurios/world/tools/fetch.py`) with an offline
  fake, extract text with no new dependency, and — the load-bearing rule — **validate the URL
  before every request and again on every redirect hop**: http(s) only, and only an address that
  is globally routable — never private, loopback, link-local, reserved, multicast or shared
  (100.64.0.0/10, which is where a Tailscale network lives), with an IPv6 address that wraps an IPv4
  one judged by the address inside it. The test is "is this public", not "is this one of the ranges
  someone listed". `url` is the first tool
  argument authored by a language model rather than by a person, and the local network it would
  otherwise reach includes her own control surface (§11.4). Redirects **MUST** therefore be followed
  by hand. Non-text responses and bodies past `FETCH_MAX_BYTES` **MUST** be refused. A fetch
  **MUST NOT** name the app to the site it reads: no YuriOS `User-Agent` and no referer. Its
  `User-Agent` **MUST** be the bare generic token `Mozilla/5.0`, naming no app, HTTP library, OS
  or version, on every request including each redirect hop. The client's default is not neutral
  here: it names the library, and sites such as Wikipedia answer a library's `User-Agent` with
  403, so she could find a page and never read it. Model requests keep the client default (§3.1).
  Extraction **MUST** remove navigation, related-content, sharing and comment widgets identified
  by their tags, roles, or CSS identifiers, even when a site renders them as ordinary containers,
  while retaining the article body. A large HTML shell with too little readable body after
  extraction **MUST** be treated as an unreadable
  page rather than shelved as a title and controls.

  **A page she read is durable source evidence, not a tool result.** The readable body of every
  page — fetched by `research` or by a `read_page` she made herself — **MUST** be kept in the §20
  `KnowledgeStore` with its source URL. Raw web pages **MUST NOT** enter default prompt retrieval;
  a `kind: research` job's cited topic page is the retrievable product (§21.2a). The model
  **MUST** see only a short `gist`: §7.3's result
  truncation bounds the model-facing and audit copies while the host realises against the
  untruncated one (`ToolBrain._execute`), which is the same two-audience contract the camera's
  contract JSON already relies on. With no mind running there is no shelf; she **MUST** still
  search, read and report, and **MUST** say that it wasn't kept rather than implying it was.

  Because the dependency is a **service and not a package**, the runtime **MUST** look after it:
  `install.sh` asks (defaulting to off when no terminal is attached — a service is not something to
  stand up for somebody who isn't watching), creates the container with the json format already
  enabled, and degrades to `SEARCH_BACKEND=off` rather than failing the install when Docker is
  unusable. `yurios start` **MUST** bring a stopped container up, and **MUST NOT** treat a failure
  to do so as fatal. `yurios doctor` **MUST** report whether she can search *right now*, telling
  missing, stopped and refusing-JSON apart, since those are three different fixes behind one
  configuration. A non-loopback `SEARXNG_URL`, or a loopback instance the runtime did not create,
  **MUST** be reported and never managed — and the probe **MUST** be consulted before the container
  state, so a working instance run another way is never diagnosed as a missing one.

  `research` **MUST** follow §7.6's start-don't-await rule — the server validates and answers
  `{status:"started"}`, and `yurios/world/research.py` does the work off-turn, posting what it found
  to the originating channel and offering one spoken line through the ambient seam (§9). A page that
  won't open **MUST** be skipped rather than failing the run, and a run where nothing opens **MUST**
  still end in words.

  **The topic is her question, not a search query.** It is one line in her own words, and on 5 Dec
  that line — a subject, a question, two addresses — went to SearXNG as written and nothing came
  back. A run **MUST** read the pages its topic names outright (an address with a scheme, starting
  `www.`, or a host with a path; a bare host is a word) without searching for them, and **MUST
  NOT** put those addresses in a query. An address keeps a bracket pair it opened
  (`wiki/Python_(programming_language)`); punctuation and a closing bracket it did not open belong
  to the sentence, and the one span found is both what is fetched and what is taken out of the
  queries. It **MUST** then search with the topic as written only while that is short enough to be
  a query (`MAX_QUERY_WORDS`), and otherwise — or when that came back empty — with its subject
  words (the asking taken out), then with the subject of its first clause: at most `MAX_QUERIES`
  searches, each tried only while nothing has come back, so a topic that searches well costs the
  one search it always did. The stopword filter is for those fallbacks only: a short topic that
  names no address is searched as written even when every word is a stopword — `The Who` searched
  nothing and reported an empty search. A topic that is only an address and the asking is not
  searched at all. A search that raises **MUST** end the searching. The queries a run tried **MUST**
  be on its record for the panel.

  **Named pages take the first slots, and `depth` is the limit.** The tool server validates `depth`
  (≤ `RESEARCH_MAX_PAGES`) and the host **MUST NOT** widen it: a `depth=1` run naming three pages
  read all three and reported `pages: 3`. Named pages fill the slots first, in the order named;
  those past `depth` are not read, and the run **MUST** say which by address (and carry them as
  `left_out`). Once the named pages fill every slot the run **MUST NOT** search — on that run two
  searches came back with results there was no room for.

  **A stop outranks how the search went.** `stop()` returning `True` is a promise: the run **MUST**
  check the flag before every search and again after waiting for the turn, and a stop accepted at
  any point before its ending **MUST** end it `stopped` — the record's stage `stopped`, the
  completion carrying `stopped: true` — never `done` or `error`. A run stopped while its first
  search was pending ran two fallback searches, ended `done` with `stopped: true`, and posted a
  completion without `stopped` that the mind then owed a telling.

  **Every ending is a completion.** A run **MUST** post `task_completion` however it ends — empty
  search, failed search, nothing opened, stopped — with `pages: 0` and an `error` saying which
  (§16.3), and a stopped run marks itself `stopped`. Only a run that read something used to,
  so an empty one left the mind believing it was still under way and a goal waiting on it waited
  for the safety net. A conversational run that read nothing is owed a telling too, as below, but
  of the failure: a short line in her own words saying what stopped it, composed from a cue that
  forbids guessing at a finding. "Came back empty" is for a search that returned nothing and for
  nothing else. A run that found pages and held every one unread (the call ceiling, a cost it could
  not estimate) **MUST** be told as that — how many it found, why they are held, that they are on
  her shelf — from its own cue: it carries `held` and `held_why`, and the cue that told it "found
  nothing to read" contradicted the line above it saying the pages were on the shelf. A stopped run
  is not told back — stopping it was theirs.

  **What a run says lands under the reply that started it.** A conversational run **MUST** wait
  until no turn is in flight before posting to the chat (`Runtime.wait_no_turn`: turns only, not
  the mind's utility calls), and that **MUST** be true at the moment it posts — checked as the
  wait returns, with nothing awaited between it and the post. An event that was set is not one
  that still is: one turn ended, the next began before the waiting run resumed, and the run posted
  inside the second. Her reply is posted before its turn ends, so the run's line comes after it. On 5 Dec an empty search answered in a second, and "(nothing came back …)" landed above the
  reply that said "it's running now — five pages deep". A Vault-bound run posts nothing and waits
  for nothing.

  A conversational run (no `goal_id`, not Vault-bound) is a promise to say what came of it, and the
  posted link list is not that telling. Its `task_completion` **MUST** carry `announced` (whether a
  voice took the spoken line) and `found`, which holds the title, URL and opening excerpt of up to
  four pages read. When `announced` is false, the mind **MUST** queue the telling as it queues a
  landed timer (§7.5): spoken if a voice is free, otherwise composed from `found` and posted
  `proactive`, stamped `unheard` in an empty house. A telling **MUST NOT** be owed twice: not for
  a spoken run, a goal's own run, or a Vault-bound one.

  Before ingesting each fetched page, `research` **MUST** reserve its estimated model calls
  against the per-run `RESEARCH_MAX_CALLS` ceiling (default 100). Concurrent fetches **MUST NOT**
  admit pages whose combined estimates exceed that ceiling. A page that cannot be priced or would
  exceed the remaining allowance **MUST** be shelved held and unread, so it can be resumed later;
  other pages that fit **MAY** still be read. When the ceiling leaves no page read, the run **MUST**
  report that pages were held rather than saying none opened, and **MUST** send a failed
  `task_completion` to release any goal waiting for the run. This limits calls admitted by a
  research run; an individual page's estimate is not a billing guarantee.

## §8 — Ambient life is the mind's, not a scripted machine

There is no scripted idle state machine. Ambient speech and timer announcements are *decided*
acts of the tick loop (§15.5), and the body micro-acts (gaze drift, expression pulse, posture,
rain-gazing) survive as REGULATE-owned reflexes on a seeded RNG and the same config windows
(`IDLE_ACT_*`, `IDLE_TALK_*`, `IDLE_SETTLE_S`). The obligations of ambient speech survive as
obligations on the mind, cited from §15: sim-time discipline (§15.1), an ambient line is a real
turn minus the memory (§9), and the per-connection ambient seam (§9). The cue behind an unprompted
line — a greeting, a murmur, an announcement, a reach-out — **MUST NOT** prescribe a temperament
("warm", "gentle"): the cue is the instruction the model follows over the card above it, so a
house adjective there makes every character sound like the house companion. It asks for the voice
the character really has (`assemble.OWN_VOICE`) and may still fix length. With `MIND_ENABLED=false`
the body still has cheap client-side aliveness (§3.5) but no host-driven ambient life.

## §9 — The voice loop

The real-time loop that gives her a spoken body. All backend-facing voice surfaces sit behind
Protocols (`yurios/desktop/voice/protocols.py`); nothing else in the voice layer imports an
STT/TTS/VAD SDK, and fakes implement each seam so the whole loop runs offline (§27).

- §9.1 **The seams.** Audio is float32 mono in [-1, 1] with its sample rate alongside.
  **STT** (`reset`/`feed`/`final`; default `faster_whisper`, tuned for latency) **MUST** drop
  segments flagged non-speech and the loop **MUST** reject a transcript with no alphanumeric
  content — a `you: . . . .` line **MUST NOT** reach the brain or the Vault. **TTS**
  (`stream(text)`, **MUST** yield sentence-by-sentence for short time-to-first-audio) defaults
  to `kokoro` (a fixed CPU voice that needs no GPU and leaves the GPU for the LLM and the
  avatar); `qwen3_tts` (a designed persona voice, cloned from one frozen clip so the timbre
  can't drift between filler and reply) and `gpt_sovits` (a canon clone) are one-line
  `TTS_BACKEND` swaps. **VAD** (default Silero): the **edge** VAD (barge-in) runs client-side
  (§6.6), the server confirms endpointed utterances. The edge's level gate **MUST** be measured
  against the microphone's own noise floor, not a fixed level alone — steady room noise
  **MUST NOT** hold an utterance open, and what lies below a voice (a constant offset, mains hum)
  **MUST** be filtered out before it is measured — and an utterance that never finds its silence **MUST**
  be endpointed before the server's utterance ceiling closes the socket on it. Turn-taking **MUST** be
  *debounced* (`SpeechGate`): act only after N *consecutive* speech frames, and confirm a
  barge-in with a strictly higher count than a new-turn onset — a single keystroke transient
  **MUST NOT** trigger a turn or a barge-in.
- §9.2 **The real-time turn** (`yurios/desktop/voice/turn.py`, `TurnController.run_turn`, one
  per connection). Reply tokens **MUST** be consumed while earlier sentences are still
  synthesizing (producer → sentence queue → consumer); the first audio chunk **MUST** emit as
  soon as sentence one renders. Sentence splitting **MUST** be incremental.
- §9.3 **Latency budget.** The loop **MUST** measure end-of-speech → first-audio; target ≤
  **1200 ms** end-to-end, held even on turns that call a tool (§7.4). The end-to-end number is
  the measurement of record; traces **SHOULD** be written to `TRACE_DIR` (gitignored).
- §9.4 **Latency masking.** The gap **SHOULD** be covered by an **instant acknowledgment**: on
  endpoint, before the first token, a short pre-rendered filler ("mm—"). The bank is
  pre-rendered once, persona-tuned, and **MUST NOT** repeat the same clip twice in a row. It is
  interruptible audio: barge-in kills it. Masking is disable-able.
- §9.5 **Barge-in is a cancel.** `cancel()` **MUST** tear down TTS emission *and* the in-flight
  brain generation together, **MUST** be idempotent (the mic handler fires it per frame), and
  **MUST** be scoped to the current turn. Barge-in **MUST** cancel the mind's self-initiated
  speech exactly as it cancels a reply, because both run through the same per-connection
  `TurnController` (§15.5).
- §9.6 **Failure/cancel leave no trace.** A barged-in turn and a mid-stream brain error **MUST**
  persist nothing — no corpus line, no commit. Only a fully completed turn calls `persist()`,
  off the hot path. **No trace includes the session window.** `stream_reply` appends the user's
  line to the transcript before the first token (the model must see it) while `persist` appends
  hers, so a turn torn down in between leaves a half-written exchange behind. Every path that
  ends a turn without committing — barge-in, brain error, a client that vanished mid-turn, an
  empty reply (one in which no hand ran, §10.5) — **MUST** call `abandon()`, `persist()`'s
  opposite number, which drops the pending turn and rolls the user's line back out of the §7.1 window
  (`app/conversation.py`; it stays on the page). Without it the next
  prompt reads that line as a question still owed an answer and she answers it a second time,
  folded into the new turn.
- §9.7 **Emotion → expression.** The model is asked (appended system blocks) to emit inline
  expression tags from the §3.4 palette on every channel, and — **only** on a turn whose channel
  is `voice` — to treat the exchange as *spoken* (no narration, no stage directions, no asterisk
  actions). A text turn, and a line composed under no channel at all (a reach-out for the inbox),
  **MUST NOT** carry the spoken-style block: a companion who texts is told nothing about speech.
  Both browser and native voice sockets **MUST** establish the voice channel for
  greetings and replies before the brain assembles their prompts.
  The parser (`yurios/desktop/voice/emotion.py`)
  **MUST** strip tags from the shown text on every channel, emit an expression event when a tag
  closes (the face leads the voice), tolerate split tags, and drop unknown tags silently. On a
  text turn an unknown `[name]` followed at once by `(` is not a tag but a markdown link's label
  (`[the docs](https://…)`, which the room renders, §2.6), and **MUST** be kept.
  Narration — `*asterisk actions*` and bracketed stage directions — is the **spoken path's rule
  alone** (streaming-safe, dropping an unclosed span rather than speaking it), for the same reason
  the spoken-style block is: a text turn **MUST NOT** strip it. On the page it is not markup but
  how she shows a feeling in writing, and the span the voice rule drops is not always a stage
  direction on a line of its own — `Keeping *us* working.` reached the chat as "Keeping working.",
  a word taken out of the middle of her sentence.
- §9.8 **The greeting.** On connect she **SHOULD** greet from memory before the user speaks
  (continuity). The greeting **MUST NOT** be persisted and **MUST NOT** pollute the session
  window — but it **SHOULD** be assembled *over* the last few committed lines, which is
  reading the window, not joining it. Greeting from `summary.md` alone is how she opens on
  state that is stale by construction: the summary folds every `SUMMARY_EVERY_N` turns, so
  the closing turns of a session are never folded at all, and it speaks in confident third
  person. Hers still said she "hasn't gotten the answer" four minutes after it was given,
  and she opened by asking for it a second time. A wordless entry (a selfie is a chat line
  with no words in it) **MUST NOT** reach the prompt as a blank turn. The greeting **MUST**
  fire at most once per session — a reconnect or a second socket **MUST NOT**
  speak a second greeting over the first. A new session id minted inside a
  short rejoin of the last viewer leaving (an SSE flap, a switch of rooms)
  **MUST NOT** count as an arrival either, and **MUST NOT** interrupt a live conversation: if either
  of them spoke inside a short window (five minutes) the room is a thread, not an arrival, and a page
  reload mid-thread gets no opener at all — the guard reads the transcript ring, so a restart does not
  resurrect it either. Nor may she talk over a line already in the composer: text in the box is
  someone present and composing, and a greeting is for a room that is waiting. When she does speak
  first, the cue **SHOULD** frame it as an initiative — a thought she was having, a question,
  something she wants said — and **MUST NOT** re-introduce her or greet an arrival that did not
  happen. These rules bind every route that greets — the text route asks before the inference gate
  and again under the turn lock, and the voice socket asks before it speaks. She also **MUST NOT** stack: two of her own lines in a row unanswered are a question
  already asked, and the room does not call her for a third — the reply to "what do I do with that
  silence" is her own work (her journal, a goal, a note she keeps), which the mind already owns.
  With one line unanswered she may still speak, but the cue **MUST** tell her so and how long it
  has been: a soft note of missing them if it has been a while, one short line if it has not, and
  silence as a real answer either way.

A greeting that will say nothing — one already spoken
  this session, or a flap — **MUST NOT** wait on the inference gate: it has no model call to
  make, and a page reload that queues it behind her own work shows the room as busy with nothing
  coming. On the **first-ever** arrival there is no memory to
  open from: while `soul/BOOTSTRAP.md` is present and the journal is empty, the greeting **MUST**
  be that file's authored cold open, spoken verbatim, with no model call and no corpus line (the
  text is SOUL, not a completion); once the journal shows she has met someone, the bootstrap
  **MUST** be retired so file-presence remains the "has she met you yet?" flag. This fork
  belongs to the **brain's greeting seam**, not to any one route: every surface that greets — the
  voice socket, the text channels (§10.5) — **MUST** get it from there, or a character imported
  and spoken to through one surface never has her first meeting at all.
- §9.9 **Loaded while she has company.** The voice stack (~20 s cold, ~a gigabyte of weights) is
  wanted by exactly one surface — the audio socket — so it **MUST NOT** be a cost of *starting* a
  character: a host running a registry (§28) starts every autostarted one at boot, and warming a
  stack per character spends memory and boot time on rooms nobody is in. It **MUST** therefore
  load when a client opens `/ws/voice` and be released when the last open socket closes, held up
  meanwhile by a count of listeners so a second client joins the warm stack rather than a second
  copy of it. An empty-room grace period (`VOICE_UNLOAD_AFTER_S`) **SHOULD** cover a page reload,
  and `VOICE_PRELOAD` **MAY** restore warm-at-boot for a single-companion install. It **MUST**
  load off-thread so her body appears immediately, the socket **SHOULD** say it is warming (a
  `warming` frame) rather than look hung. A model it has to download first **MUST** be named there
  with how much has arrived, repeated as that changes and never after `ready`: the first use fetches
  about 470 MB, which "loading her voice…" alone passed off as a slow load. A connection **MUST** wait for the stack to be ready
  before its first turn rather than answering with a stand-in. Boot services that only load on
  demand **MUST NOT** leave the boot board (§6.4) unfinished — the enter gate waits on it. The
  ambient seam: the world voice route (§2.2) registers
  a per-connection injector, so ambient turns run on that connection's `TurnController` and one
  barge-in path kills everything she says, scripted or replied. Ambient speech is a real turn
  *minus the memory* — it appears in the chat flagged `proactive` but never persists (no corpus
  line, no commit); announcements queue until deliverable, missed self-talk is simply dropped.
- §9.10 **Mute is not deaf.** Every client (§6.6, §6.7) **MUST** carry a switch that silences her
  *output* — the speakers, never the microphone and never the ambience, which has its own. It
  **MUST** act on the playback graph after the lip-sync tap, so a muted page still moves her
  mouth, still shows her captions and still fills the transcript: she is talking, you simply
  cannot hear her. It is remembered per character (`web/js/controls.js`) and re-applied before
  her first syllable, because a mute you must re-press on every load is a chore, not a setting.
- §9.11 **Say it again.** Every committed line of *hers* in the chat (§2.6) **MUST** carry a
  control that reads it back out in her voice. It rides the audio socket as a `speak` frame and
  **MUST** carry the message **id, never the text**: the words come back out of the host's own
  transcript (the ring, or her inbox for a line that outlived it), so the wire can ask her to
  repeat herself and cannot put new words in her mouth. What comes back is `speaking`, the same
  `audio` frames a turn produces — so a replay drives lip-sync like anything else she says — and
  `spoken` however it ends, carrying the reason when it did not happen.
  A replay is **not a turn**: it runs on the connection's `TurnController` but generates nothing,
  commits nothing, tees nothing to the mind and never touches her memory — pressing it twice
  leaves the transcript byte-for-byte as it was. Sharing that controller is what gives it a turn's
  *manners*: barge-in silences it, a real turn takes the floor from it, and the mind will not
  speak over it. It **MUST NOT** cost a live turn — a barged-in turn commits nothing (§9.6), so a
  press while she is mid-reply waits and says so rather than throwing her answer away. It **MUST**
  strip what she must never read aloud (expression tags, `*narration*` — §9.7), because the lines
  the mind's other surfaces post carry no such promise. A line that carries a report pointer
  (§18.2a) is the one line whose words are not its own: the pointer **MUST** resolve to the
  document on her desk — she reads the brief, not the lede the bubble shows — sanded down to
  speakable prose before it reaches her mouth, since the markdown that is silent on the page
  (headings, bullets, tables, emphasis) **MUST** be silent out loud, and a bare `*` left
  standing is narration to the stripper. When the desk no longer holds the file the control
  **MUST** fall back to the line itself rather than answer with silence. Muting (§9.10) is "not by default", not
  "no": a press in a muted room **SHOULD** open the gain for the length of that one line and put
  it back, leaving the switch exactly where the user left it.

## §10 — Topology: one event bus + one audio socket

**Everything the host tells a frontend is one typed event on one bus.** The only thing that
keeps a socket of its own is sound.

- **`EventHub`** (`yurios/kernel/hub.py`) — the single outbound fan-out. Every host→frontend
  event is one typed JSON dict: `hello` (her name), `message` (chat entries, including
  `image_url` selfies, and the originating `channel`), `draft` / `draft_cancel`, `reasoning` (§2.6), `typing` (she is
  composing — sticky, §2.6), `avatar` (§4,
  scene channels included), `timers` (the sticky pending-countdown snapshot, §7.5), `rating`
  (§37), `reply_length` (the sticky rung, §38), `swipe` (her last line, redrawn, §39), and — with
  the mind — `journal` and `mind` (§24). Publishes are
  non-blocking (a stalled client loses events, never blocks the publisher) and thread-safe (the
  TTS thread publishes). Sticky state is recorded before any subscriber and replayed
  last-write-wins; it includes both appearance and current runtime snapshots such as timers.
- **`GET /api/events`** — the bus's wire: SSE, one `data:` line per event. On attach: `hello`,
  then the sticky replay, then live events. The stream **MUST** end itself on shutdown (a stop
  flag polled every second — an open tab must never hold Ctrl+C hostage) and ping while idle.
  The attach/detach of `/api/events` **viewers** — a chat room (sanctuary, text,
  Live2D) or the live CLI — **MUST** post `user_present` / `user_absent` to the
  mind — presence is a signal, not a guess (§16.2). Channel adapters (Telegram,
  notify) and the mind debug page (`GET /api/events?presence=0`, §24.3) drain
  the same hub and **MUST NOT** count: they are delivery or inspection, not
  company. `user_absent` **MUST** fire when the last viewer leaves even if
  drains remain. Found live: adapters held `hub.subscribers` ≥ 1, so
  `user_absent` never posted and expensive hands stayed gated after the tab
  closed; the debug page then did the same with one engineer tab. For a resident
  in a simulated World (§40.7), the world page attaches with `presence=0` and
  effective presence is `(non_world_viewers > 0) OR spatial_near`; `user_present`
  and `user_absent` fire strictly on transitions of that combined boolean.
  `/api/health`'s `viewers` is the non-world viewer count. `GET /api/history` backfills the chat (§2.6).
- **`GET /api/worlds/events`** — the house-level world bus (§40.4): one `EventHub`
  publishing sticky `world` status snapshots and `world_job` progress over SSE so the
  switchboard and world pages never poll. Simulated worlds run as supervised loopback
  Node children; browsers reach their assets (`/worlds/{wid}/world/*`) and view stream
  (`/ws/worlds/{wid}/view`) exclusively through this origin behind `OwnerAccessMiddleware`.
- **`/ws/voice`** — the audio-only socket: binary mic PCM up,
  `hello`/`endpoint`/`bargein`/`text`/`speak` control up; `session`, `warming` (her voice is
  loading for this connection — §9.9), `filler`/`audio` (base64 PCM + the sentence text for §5),
  `done`, `cancelled`, `speaking`/`spoken` (a line read back out — §9.11), `error` down.
  Turn expressions are re-routed onto the bus (§4), so the face has one lane. An open socket is
  also what keeps the voice stack resident (§9.9). PCM keeps a websocket because audio is the one flow that is bidirectional, binary, and
  latency-critical; everything else is a broadcastable fact, and facts ride the bus.

### §10.5 — Channels

**A frontend is a thin view** — user input becomes a text turn + a `user_message` signal; output
is rendered off the one `EventHub`; nothing talks to the brain directly. Two seams make any medium
a frontend:

- **Inbound** — the shared text-turn runner (`yurios/world/turns.py`): resolve session →
  transcript + `user_message` signal → the brain's token stream (expression tags to the puppet
  lane, stripped from the shown text, the clean text accumulating as a `draft` with its line
  breaks kept — a text is shown as it was written, so three lines are three bubbles, not one
  sentence; but a line that was *entirely* stripped markup — an asterisk or bracketed stage
  direction, a consumed `[[tool …]]` marker — leaves only its newlines behind, so the runner
  **MUST** collapse a run of blank lines to one: the break she wrote survives, the hole does not; and one
  break is *added* — a line that opens with one or more `*stage directions*` and then carries on
  with speech **MUST** be shown with the speech on its own line, because the action frames the
  words and rendered inline it reads as one italic clause running into them. A stage direction here
  is narration: its asterisks hug its words, as markdown emphasis does (so a `* ` list bullet is
  never one), and it is more than one word or ends a clause — a lone `*Really*` opening a sentence
  is emphasis on that sentence and **MUST NOT** be split from it (the verbatim text is untouched:
  this is the shown text))
  → verbatim persist → `message` commit
  + `turn_committed` signal. The runner **MUST** announce the wait as hers (§2.6): `typing {on:
  true}` on the bus when the stream starts, and `{on: false}` either at her first `draft` — the
  wait is over the moment there is something to read — or when the turn ends without one, since a
  sticky `on` left standing shows her typing at a turn nobody is running, in every open room. Her
  committed `message` **MUST** end that wait for the reader: the room releases its composer on that
  event and not on the request's return, because the request outlives the reply — the memory write
  behind it is another model call, and on a local model it takes minutes, during which the reply is
  already on screen. The line **MUST** carry `reply_to`, the `client_id` of the request it answers
  (never `client_id` itself, which is the user line's and confirms a pending one), and a room
  releases only the request it names: her reply to Telegram or to another tab says nothing about
  this one. A picture she is still developing holds the composer as it would at the request's
  return, and a late failure of the request behind an answered line marks nothing. A `draft`
  carries the whole reply so far rather than a delta, so the
  runner **MUST NOT** publish one per token: it accumulates per token and publishes on a sentence,
  a line break, or a bounded run of neither. Per-token drafts are quadratic in bytes on a bus whose
  per-subscriber queues are bounded and drop when full (§4), and the drop lands on whatever is
  published next — her committed `message`. It **MUST** mirror the voice route's contract minus the audio,
  including the rule that a failed turn leaves no trace. **An empty reply is a failed turn, not a
  quiet success:** after `abandon()` the runner **MUST** raise it, so `POST /api/chat` answers `502`
  — and the voice socket's reply, which has its own runner, **MUST** end in an `error` frame naming
  the `client_id` instead of `done`, persisting nothing — and every channel **MUST** tell the person
  that no reply came, and why — a refusal, a reasoning
  pass that spent the whole `MAX_REPLY_TOKENS` budget, or plain silence. The reply stream keeps that
  reason (`finish_reason`, reasoning and refusal fields, token counts) for the turn that consumed it
  (`app/providers/usage.py`), and the runner **MUST** log it: a turn that answered with nothing and
  said nothing anywhere is, from the chair, being ignored. A reply on the voice channel that was
  only narration (§9.7), with no hand run, **MUST** first be asked for once more as spoken words, in
  the same turn; it is empty only if that comes back silent too. A reply with no words in which a hand
  ran to `ok` is **not** empty: the act already happened (a render started, a timer set, a goal
  filed), so failing it would roll back her record of the act and ask for a retry that does it
  twice. It **MUST** be committed — persisted, and teed as `turn_committed` with its tool outcomes —
  with no message drawn. Text turns from all channels serialise on
  one lock. Exposed as `POST /api/chat` (`{text, session_id?, channel, client_id?}` →
  `{session_id, user_message, message, active_selfies}`). It has `POST /api/chat/cancel` for a
  correlated browser Stop request and **MUST NOT** wait on the voice warm-up. A text channel has
  no *connect*, so the greeting
  (§9.8) is asked for rather than implied: `POST /api/greeting` (`{session_id?, channel}` →
  `{session_id, message}`) runs the same opener through the same runner, commits it as a
  `proactive` message, persists nothing, and is idempotent per session per run (`message: null`
  on a second ask) — the once-per-session rule, shared with the voice route rather than duplicated.
- **Outbound** — an `EventHub` subscription. Committed `message` events carry the originating
  `channel`, so an adapter can filter cross-chat copies. The mind's SUGGEST lines and
  undeliverable SPEAKs land as `proactive` messages on the same bus (§18.3); an outside channel's
  forwarding policy decides whether those leave the host. An adapter's subscription is a
  **drain**, not a viewer: it **MUST NOT** count toward presence (§10).

Channels in this build (`yurios/world/channels/`; a failed channel is one degraded medium, never a
down host — `/api/health` and the boot board say which):

- **desktop notifications** — `yurios/world/channels/notify.py`, the outbound seam alone: no
  inbound, no presence, no `claim`. The transport of last resort for a reach-out with nowhere else
  to go. On by default and carrying only `unheard` lines; see §18.4 for the whole contract.

- **the terminal** — `yurios chat` (equivalent: `python -m yurios.chat`): a remote thin client on
  `POST /api/chat` + `/api/events`. Its SSE attach counts as presence, exactly like an open page.
  A one-shot turn (`yurios chat <id> -m …`) **MUST NOT** attach the event stream.
- **Telegram** — `yurios/world/channels/telegram.py`, raw Bot API long-polling. One configured
  chat only (`TELEGRAM_CHAT_ID`; unset = pairing mode: the bot answers with the id to configure and
  processes nothing). By default (`TELEGRAM_ALLOW_GROUPS=false`) that chat **MUST** be a private
  one, whose id is the person's own: a group's id names a room, and everyone in it would reach her
  hands and read what she remembers. With `TELEGRAM_ALLOW_GROUPS=false`, a message from a chat that
  is not `private` **MUST NOT** become a turn, be answered, or be offered an id to pair with, and a
  configured id that is not a private chat's **MUST** fail the channel's start with the reason, so
  nothing is sent there either. Setting `TELEGRAM_ALLOW_GROUPS=true` explicitly opts into a group
  or channel id in `TELEGRAM_CHAT_ID` and allows pairing/messages from that chat. Telegram is *reachable, not present*: it posts no presence signals; selfies
  are sent as the file itself. A channel is on when its credentials are set — no separate enable
  flag. Telegram-originated turns always answer in Telegram. Every other origin is filtered by
  `TELEGRAM_SEND_NON_TELEGRAM`, which **MUST default false** and is exposed in settings; browser
  rooms **MUST NOT** show a Telegram forwarding button. This prevents a local web, voice, CLI or
  API conversation from leaking into a separately open Telegram chat unless explicitly enabled.

**One outside account, one character.** The host runs a runtime per character (§29), so a shared
credential would be opened once per character — and an inbox is single-tenant: Telegram answers all
but the last `getUpdates` poller with "Conflict: terminated by other getUpdates request", leaving
her reachable nowhere. Each character therefore **MUST** have her own credentials, named with her
registry id: `TELEGRAM_BOT_TOKEN_<ID>` / `TELEGRAM_CHAT_ID_<ID>`, resolved per runtime by
`world/host/hosting.py`'s `telegram_for_character`, and pairing mode names *her* variable. Because the ids
exist only at runtime these keys cannot be `Config` fields, so the resolver **MUST** read the
`.env` file as well as the environment. The settings panel (§11) offers the pair the *open room's*
character reads her bot from, so an edit there can never take over another character's chat. The
unsuffixed pair remains the single-companion install's; `TELEGRAM_CHARACTER` names who keeps it,
and with that unset it is offered to every character without her own bot. A `Channel` **MAY** declare a `claim`
on credentials that can only be held once as the backstop: `ChannelManager` gives the claim to the
first runtime to start and reports the medium as `held by <her>` for the rest — a healthy state,
not a fault. A character with no credentials of her own is simply not on that medium.

Planned on the same contract, not yet implemented: **WhatsApp** (webhook transport). The
previously planned **game-engine NPC API** is realised by §40 (`host-v1` over loopback WebSocket
between `yurios/sim` and the supervised 3D world engine, with structured perception signals in,
world intents and §4 `avatar` presentation ops out).

### §10.6 — The process that holds her

**Always-on is a property of the process, not an intention.** One installation is one server,
however it was started, and what it claims lives in `.yurios/` (`yurios/daemon.py`).

- **The pid file is a lock, not a note.** The running process **MUST** hold an exclusive lock on
  `.yurios/yurios.pid` for its whole life, and "is she running?" **MUST** be answered by who holds
  that lock — never by whether the number in the file names a live process. Pids are recycled: a
  bare existence check turns `yurios stop` into a signal aimed at a stranger and an abandoned file
  into a permanent refusal to start. The kernel drops the lock however the process dies, so a crash
  **MUST NOT** leave a runtime that merely looks occupied. The same lock is the **startup lock**:
  concurrent starts (a shell, a login item, an impatient second hand) **MUST** end with one daemon
  and an honest "already running", never two servers over one port, one Vault and one inbox
  (§10.5). "Already running" **MUST** mean that somebody holds the lock: a pid file that can't be
  opened, locked or written (a full or read-only disk) is reported as that, with its path and the
  system's reason. A daemon started before this contract **MAY** still be stopped, but only once its
  command line proves it is hers.
- **Something MUST put her back up.** `yurios start` runs a supervisor, not the server: when the
  server exits without being asked to — a segfault, an OOM kill, a provider that took the process
  with it — the supervisor **MUST** restart it with a widening delay, and **MUST** give up after a
  bounded run of starts that die immediately. A configuration that can never boot is not repaired
  by restarting it, and burning a machine on the attempt is worse than being down; a run that stays
  up refills that budget. An attached run (`--foreground`) is the diagnostic path and is supervised
  by the terminal instead.
- **Under WSL, the distribution MUST stay up while she does.** WSL stops a distribution seconds after
  its last session ends (`instanceIdleTimeout`), and a background service is not a session, so a
  daemon started from a window that then closes would be stopped with it, leaving nothing in her log.
  The supervisor **MUST** hold a session open on the Windows side for exactly its own lifetime (a
  hidden `wsl.exe` waiting on the supervisor's pid), and **MUST NOT** change WSL's idle setting,
  which governs every other distribution and the time she is stopped. When Windows can't be reached
  (interop disabled), she still starts, and the log **MUST** say why she won't outlast the window.
- **Every exit leaves a reason.** As she goes down, the exit code or signal, whether it was asked
  for, and the tail of the log **MUST** be persisted (`.yurios/last-exit.json`), and `yurios status`
  **MUST** surface it — "she isn't running" without why is half an answer, and the half nobody can
  act on. Her log is append-only for the life of an installation, so the tools that read it
  (`yurios log`) **MUST** read its end by default rather than all of it.
- **`ok` means working, not reachable.** `/api/health`'s `ok` **MUST** be false, naming what is
  wrong, when she is up and cannot do her job: no model configured, a channel/tool/mind seam that
  failed to start, a mind whose loop has since ended without being asked to. A seam that degraded to its fake (§3) is not a fault and **MUST NOT** read as
  one — those already report themselves by name.

## §11 — Config

Typed (`yurios/world/config.py`), read once from env/`.env`, extending the voice config (which
extends the brain's). Every knob in `.env.example` **MUST** have a default and the default stack
**MUST** need no key (the camera defaults to `off`, and `SELFIE_BACKEND=openrouter` without a key
fails its shots with a chat note rather than failing the boot — §7.6 — so the no-key rule
survives it). The port is **8768**. The brain knobs (model routes, `LMSTUDIO_BASE_URL`,
the reasoning switches, `CONTEXT_LENGTH` and the context readout it feeds — §3, `EMBED_BACKEND`
and its auto-reindex, retrieval and summary budgets, the
Vault dir) are inherited; the body knobs are `COMPANION_NAME`, `TOOLS_BACKEND=mcp|fake|off`, the
tool caps/timeouts/log dir and per-tool rate limits, `TIMER_MAX_MINUTES`,
`SELFIE_BACKEND`/`SELFIE_MODEL`/`SELFIE_DIR`, `RAIN_INTENSITY`,
`DESKTOP_BODY`, the channel credentials (§10.5), and the reflex windows (`IDLE_SETTLE_S`,
`IDLE_ACT_MIN/MAX_S`, `IDLE_TALK_MIN/MAX_S`). The mind's knobs are §25; `DATA_DIR` — the root
of the character tree — is Part III's (§29.1).

`MAX_REPLY_TOKENS` is a ceiling a reasoning model may think up to, not what a reply spends. The
context readout **MUST** count room for a working reply beside the prompt — the smaller of the
ceiling and 2048 tokens (`world/context.REPLY_FLOOR`) — and **MUST NOT** hold the whole ceiling
against the window: reserving 8192 put every turn on an 8k local window "over" from the first
line, and a warning that is always on is not read the day it is true. With the window known, a
chat provider **MUST** ask for no more than it has left after the prompt (`ContextMeter.reply_room`,
never below 256), because a server that checks prompt + `max_tokens` against its window refuses
an oversized ask rather than trimming it; and a reply that then runs out of room **MUST** name
`CONTEXT_LENGTH`, not `MAX_REPLY_TOKENS`, as the knob (§10.5).

A knob in `.env` is the **host default**: every character inherits it unless her registry record
overrides that field (§31.2). The knobs a character may override are hers alone; the rest —
the port, the room, the reflex windows, what leaves the machine — are the house's.
`USER_NAME` is the house name for the human in every prompt (`{{user}}`, the
situation block). Its default is `you` for card macros. When the value is empty
or a placeholder such as `you`, the switchboard **MUST** offer an optional nickname
and explain that all companions share it. **Skip for now** dismisses the question
for this tab when session storage is available, without saving a name or blocking chat.
The form **MUST NOT** accept `you` as a name, because stuffing it into a system prompt
where `You` already means her produced `you is here right now` and `Never write
you's words`. A save writes `.env` and, unlike the rest of the house file,
**MUST** take effect without a restart: a first run that asks your name and then
asks you to restart for it is a setup step the product invented. Every running
character calls the person by it from her next line, and one still being built
takes it as she finishes starting. The value applied is the file's, read back as
a boot would read it. Lines already written keep the name they were written
under. `POST /api/settings` names it in `applied` and leaves it out of
`restart_required`, as it does a hand-typed `OWNER_TOKEN` (§11.1).

The settings surface (`yurios/envfile.py`) is **one table, two front ends**: the panel — the gear in
every room and **House settings** on the board (a page of its own, §11.2) — and `yurios settings`
in the terminal. Neither
owns the list, so they cannot disagree about what a knob is called or what it may hold. The table
**MUST** be the running `Config`'s whole field set, not a shortlist: a hand-written half carries
the knobs worth a real control (the model comboboxes, the enums, the secrets), and the rest is
derived from the config's own annotations and grouped and described by reading `.env.example`, so a
knob added to the config and documented there appears on both surfaces with no schema edit. A field
this build has no knob for **MUST** be dropped rather than shown dead, and a field's `.env` key
**MAY** be resolved per runtime (the per-character channel credentials, §10.5).

A knob whose value is a **closed vocabulary MUST NOT** be offered as a text box on either surface.
An annotation can say `str` where the value is really a list of names that exist nowhere but in the
source — `MIND_TOOL_ALLOWLIST` (§26.1) is the case that proves it — and a field you cannot fill in
without reading the code is a capability nobody can turn on. Such a field is enriched in place
(`envfile.ENRICHED`) with the whole vocabulary, each name carrying what it does and whether this
installation can offer it at all; the panel renders it as tick-boxes and `yurios settings KEY`
prints it. A name outside the vocabulary **MUST** be refused when it is submitted rather than
dropped at load, and a name already in the file that this build does not know **MUST** be kept
rather than silently removed.

Access is owner-or-loopback: local management, or a request that came through the §32.4 boundary —
the panel hands the browser the keys it renders, and the whole point of the owner token is that
the browser may be a phone. Values are read from the live `Config`, writes are surgical (only
changed fields, upserted line-by-line so the comments in `.env` survive), and a save asks for a
restart rather than pretending to hot-apply. A save that would leave the installation **unable to
boot** — an `OWNER_TOKEN` under 32 characters, or a non-loopback `HOST` with none — **MUST** be
refused before the file is written: the process that reads those raises at startup, and the
surface that wrote them would be behind a server that no longer starts.

The board **MUST** declare this panel itself rather than routing it to a character. A settings
screen reachable only once she is up cannot be where you go to fix the config that is stopping her
(§32.3).

### §11.1 — Pairing: the one setting that has to reach another device

`OWNER_TOKEN` is not a text box. It is 43 random characters whose destination is the phone across
the room, so the panel and the CLI **MUST** offer it as an act rather than as advice: generate,
apply, hand over. `POST /api/pairing/token` (and `yurios pair --new`) mints one, writes it, and
applies it to the **running** boundary — a token that only took effect after a restart would make
the QR beside it a lie. Rotation is also revocation: the session cookie is an HMAC of the token,
so every other device is signed out, and the response re-issues the caller's own cookie so the
hand that turned the key is not locked out by it.

The Docker entrypoint **MUST** generate and persist an owner token when neither the environment
nor the volume supplies one. It **MUST** preserve an existing token across restarts. Startup
output **MUST NOT** include a token, sign-in link, code or QR image. The owner can request the
link explicitly with `yurios pair` in a private terminal through `docker compose exec`.

The handover is a QR code (`yurios/qr.py`, in-repo — the payload is one URL and the format is
frozen) around `GET /auth?code=…`, which trades a code for the HttpOnly session cookie and
redirects. No link the house shows, draws, prints or opens in a browser **MAY** carry the token: that
browser's history, and any proxy's log on the way, would keep the key to the whole house. A code is
minted by the running boundary and is good for one use. A pairing link's lasts ten minutes, because
somebody has to fetch the phone; one the house opens itself in this machine's browser (the tray's
menu, §18.4.7) lasts 60 seconds. Each `GET /api/pairing` mints a fresh one, shared by the links it
offers, and a rotation voids every unspent code. So does a restart: codes live only in the process that
minted them. A surface **MUST NOT** tell the owner to restart her and then scan a code it has already
drawn; it says to restart and then ask for a new one. A spent or expired code **MUST** land on the
sign-in page saying so.

Only the running house can mint a code. `yurios pair` with no house answering **MUST** say there is no
link and why, and give the sign-in page and the token to type there. `GET /auth?token=…` stays
redeemable, for a window on this machine that could not trade for a code and for older links, and
nothing offers it.

A configured `OWNER_TOKEN` **MUST** be required on every protected HTTP and WebSocket request,
including requests that appear to come from loopback. A reverse proxy **MUST** use a configured
owner token even when its backend is loopback-bound. Requests that carry forwarding headers
**MUST** require owner authentication even if the server sees a loopback peer. The proxy is
responsible for replacing client-supplied forwarding headers. With no token configured, the
local-only installation admits direct loopback requests.
The peer address alone is not enough: a page whose own hostname has been re-pointed at 127.0.0.1
(DNS rebinding) connects from loopback, and its GETs are same-origin and carry no `Origin`, so it
could read `GET /api/pairing` and walk off with the token this section guards. A request the
boundary would admit without the token because it is local **MUST** therefore also arrive under a
loopback `Host` — `localhost`, a loopback IP, or this machine's own hostname — and is refused
otherwise, HTTP and WebSocket alike. A browser cannot forge `Host`.

`HOST=0.0.0.0` is not an address. The candidate origins **MUST** come from the machine's own
interfaces and from the Host header the request arrived on — something on that network
demonstrably routes there — and a loopback bind **MUST** say that no code will help rather than
drawing one for `127.0.0.1`. The same holds for an origin the owner names: `yurios pair --url`
with a loopback origin is this machine's browser signing itself in, so it **MUST** print the link
without a QR and point a phone at an origin that can reach her, or say that none can.

The same gear opens a second panel above it with a different owner: **this character's own brain**
(§31.4). Those fields belong to her registry record, every one of them blank by default meaning
*inherit the file below*, and a save there applies to the running conversation at once. One dialog,
two scopes, two honest promises — and the panel **MUST** say which is which.

### §11.2 — House settings is a page, laid out for finding things

The board's **House settings** opens `/settings/` (`web/settings/`), not a dialog: the house `.env`
is a couple of hundred knobs, and a single scroll with a filter over it answers "where is X" only
for someone who already knows X's name. The page is the mind debug page's shell (§24.3) — a rail of
pages on the left, one page on the stage — with an **Overview** first: who she talks to
(`USER_NAME`), the house at a glance (her model, memory, mind, hands, web, camera, voice, access,
Telegram — each a link to where it is changed), everything that has moved off its default, and
what is saved but waiting for a restart.

- §11.2.1 **The layout is the table's, not the page's.** `envfile.PAGES` places every knob on a page
  and in a titled section, in the order a person reads them — the switch that turns a thing on,
  then what it needs, then how hard it runs — with a plain-language **label** beside the `.env`
  key. `GET /api/settings` sends that layout as `pages` (and the overview's fields as `overview`)
  beside the `groups` the room dialog reads; both are regroupings of `groups_for`, so the page
  **MUST NOT** be able to offer a knob, a type or a vocabulary the dialog and the CLI do not. The
  labels ride on every surface's rows. A knob `PAGES` does not place **MUST** still be shown — on an
  **Other** page under its `.env.example` section — and the suite fails until it is placed, so
  "added to the config" and "findable on the page" cannot drift apart silently.
- §11.2.2 **Every knob says what it does.** `.env.example` documents every knob — the ones worth
  touching live, the rest commented out at their defaults (`# KEY=default  # help`), which the
  index reads below any live line for the same key so a copied `.env` pins no default the config
  may later move. Only a knob shipped **empty** cannot carry its comment on its own line (dotenv
  reads `KEY=   # help` as the value); `envfile.HELP` names exactly those, and the suite fails
  when a knob is in neither. A derived knob
  whose value is one of a few words — the backend switches, `SEARCH_SAFESEARCH`,
  `EXPRESSION_DEFAULT` — is a dropdown (`envfile.ENRICHED`, the §11 vocabulary rule), and one that
  only means something under another setting carries `relevant_if` (`envfile.RELEVANT`) and is
  hidden until it does.
- §11.2.3 **A row says where it stands.** Each non-secret field carries its `default` (the value
  with no line in the file), and a row that has moved off it says so, names the default, and
  offers **reset** — an ordinary edit that puts the default back in the control, saved and
  discarded like any other. A character's override row offers the same way back to *inherit*.
  A path written `./vault` and a default of `vault` are one folder and **MUST NOT** read as
  changed. Each
  field the file holds at a value the running server did not boot with carries `pending`, so
  "waits for a restart" is still true after a reload, not only in the moment after a save.
  `OWNER_TOKEN` is never pending: pairing applies it live (§11.1).
- §11.2.4 **One save for the house.** The file is one file and a restart applies all of it, so the
  page has one save, in a bar that appears only when something is unsaved; it sends only the
  changed fields, marks the rows and the rail pages that hold them, and warns before leaving with
  edits unsaved. A search answers from every page at once and counts its matches per page in the
  rail. The rows are `/shared/settings.js`'s (`window.YuriOSSettings.createForm`) — the room
  dialog's model picker, pairing panel and vocabulary boxes, not a second copy.

### §11.3 — The files `.env` only names, and the restart that applies them

- §11.3.1 **Restart from the page.** A save is a promise about the next boot, so the page keeps it:
  `POST /api/house/restart` ends the server with `daemon.RESTART_EXIT` (75) and the supervisor
  (`yurios start`) starts it again at once — a requested restart **MUST NOT** spend the crash-loop
  budget or wait a backoff, and `last-exit.json` records it as requested. Before any exit that is
  not a signal, an in-process model **MUST** be unloaded, and where it will not let go in 5 s the
  process **MUST** leave without the C libraries' exit handlers, with the same code: llama.cpp's
  Metal backend aborts in one while a model is loaded, so every such restart was filed as a crash
  and spent that budget. The supervisor marks its
  child (`YURIOS_SUPERVISED=1`), and only the plain server launch path declares itself restartable;
  a server nobody would start again (`--foreground`, a bare `python -m`, the desktop window)
  **MUST** refuse with 409 rather than stop, and the button says what to do instead. The button
  takes two presses, and the page waits for a **new** `boot_id` from `GET /api/house` before
  reloading — an open port alone may still be the old server. A room's settings dialog whose
  save waits for a restart **MUST** offer the same restart beside its save button, asking the
  house directly (not through her runtime's path), and when the house is not restartable say
  what to do instead; "restart to apply" with nothing to press leaves you stuck.
  After three minutes the page **MUST** offer **Keep waiting**. It checks for the new boot
  without issuing another restart.

  House settings → Overview explains that closing the browser leaves YuriOS running.
  A direct local owner of a supervised, restartable house can **Quit YuriOS** after a second
  press and resolving unsaved settings. `POST /api/house/quit` accepts only the current
  `{"boot_id": …}` with no query parameters. It **MUST** ask the holder of the installation
  lock to stop (§10.6), refuse a missing lock, a remote or forwarded request or a stale page,
  and exclude a competing quit or restart. A successful reply acknowledges the request only.
  A second `POST /api/house/restart` while one is under way **MUST** get the first one's answer,
  the same `boot_id`: two setup tabs that followed one download both ask, and both wait for the
  new boot. A quit under way refuses it. When `X-YuriOS-Boot-ID` is supplied, a mismatch
  **MUST** return 412 without scheduling another restart.
- §11.3.2 **Her other people's hands.** `MCP_SERVERS` names a JSON file, and the **MCP servers**
  page edits that file: one card per server (command, one argument per line, `KEY=value`
  environment, rate, on/off, and whether its answers are labelled as outside text — `"trusted":
  false`, §7.4, off by default), import of a pasted or loaded `{"mcpServers": …}` block, export, and
  **Test**, which spawns that one entry and lists the tools it offers before anything is saved.
  Saving validates through `tools.client.check_servers` — the loader's own rules, so the form
  refuses what the boot would. A save rewrites the whole file, so the page **MUST** carry every
  field the loader accepts through load, import, save and export. When `.env` names no file yet,
  saving creates `mcp-servers.json` beside it and names it. An entry may be `disabled`: kept in the
  file, never spawned.
- §11.3.3 **The house scene overlay.** `SELFIE_TEMPLATES_EXTRA` is edited the same way: the YAML is
  checked with `selfiebook.parse_text` and written **verbatim**, comments kept, creating
  `data/selfie-extra.yaml` and naming it when nothing is named yet.
- §11.3.4 **First run ends in a running house.** A fresh install selects no language model
  (`CHAT_MODEL=NONE`), so the page you open first — the switchboard, a room or the text client —
  **MUST** ask for one (`/shared/model-setup.js` over `/api/onboarding`), and `install.sh` **MUST**
  send you there rather than to a terminal command. The panel **MUST** offer everything
  `yurios configure` does: a recommended or any Hugging Face GGUF, or a model on LM Studio, Ollama,
  OpenRouter or another OpenAI-compatible server with that server's address and key. The `.env`
  lines a choice writes **MUST** come from `models.provider_connection`, the function the CLI
  uses, so the two cannot drift; the choice is checked against the connection it will use — the
  typed address and key over the house as saved, never the boot's values — before anything is
  written, and a blank key keeps the saved one. `POST /api/onboarding/models` lists what a typed
  address serves without writing. A fresh house **MUST** offer the §44.6
  choices and **Set up later** before any selection. Changing provider fields
  **MUST NOT** itself issue a listing. The owner explicitly requests a list or
  submits the connection. An unapproved online reply route **MUST NOT** be
  checked by the setup submission. If a profile changes the model, server or
  credential for chat or utility work, setup **MUST** show the effective choices
  and ask for fresh permissions before probing either connection. Confirmation
  **MUST** cover both the submitted and effective connections. A change to either
  invalidates it. Once saved, the panel waits out a GGUF download and then takes
  the §11.3.1 restart itself, reloading on a new `boot_id`; a page reopened mid-way resumes that
  wait. A failure, including one returned by the initial save, **MUST NOT** trigger a restart.
  A reopened page shows that failure and its recovery options, and they stay while another
  provider is looked at. The panel **MUST** outlast a dropped poll: when the house stops
  answering it says so and keeps asking, since a restart another tab began ends with the house
  answering again. All rooms on one host **MUST** share one pending choice and transfer.
  Hosted setup returns the house's `boot_id`. The panel sends it as `X-YuriOS-Boot-ID` on
  the choice and restart. An outdated choice **MUST** return 412 before changing settings.
  If another tab finished the restart first, reload the current boot without restarting it again.
  If the process exits during the transfer, the next boot uses the saved choice and the
  normal shared fetch (§2.4). It **MUST NOT** resubmit credentials or require another
  restart to load a successful retry. An incomplete transfer starts again from the beginning.
  When the house is not
  restartable it **MUST** say what to do instead — "restart to
  activate" with nothing to press is the step this replaces. The choice is not hot-applied:
  a model chosen from `NONE` also has a mind to start, and the boot is the one path that builds a
  configured character end to end.

  On the switchboard, in the room and in the text client, setup **MUST** open as a modal
  dialog with focus inside. Tab and Shift+Tab cycle through its available controls. Page
  shortcuts **MUST NOT** run behind it. Escape, including repeated presses, **MUST NOT**
  dismiss required setup. When no controls are available, focus stays on
  progress. Show the download source and size, give both choices plain names with their
  technical labels available, and keep other providers accessible in one action.
  When a connection drops while saving, offer to check setup again without resubmitting
  the choice or credentials. A direct room link **MUST** stay on that room across setup.
  The switchboard offers a first conversation (§32.1).

  **YuriCore is the first offer.** YuriCore-9B (`Yuri-OS/YuriCore-9B-GGUF`), fine-tuned on
  YuriOS's own prompts and loops, **MUST** be the recommended choice on the first-run panel, first
  in `yurios configure`'s menu (and its default), and a one-click card at the top of House settings
  → Models (`GET`/`POST /api/models/yuricore`) that sets both `CHAT_MODEL` and `UTILITY_MODEL`
  and starts any required download at once (§2.4). On a direct local connection the
  first-run panel and Models page **MUST** offer compatible local files (§45.2) with
  their source and size, including on reload after a failed download. Reuse is an
  explicit choice. A failed reuse **MUST NOT**
  start a download or change the selected model. `install.sh` **SHOULD** name YuriCore,
  sized to the machine.
  Before either browser picker starts a new YuriCore download it **MUST** show
  free space on the model drive, the required space including the §2.4 reserve
  and any shortfall. Report unknown space explicitly. Explain that quitting
  restarts an incomplete download from zero. A complete cached file or explicit
  reuse requires no extra download space. A separate copy needs the full amount.
  Use local information on a worker thread. Recheck before saving and leave
  settings unchanged on a known shortfall. Keep the transfer check itself.
  Both published quants (`Q8_0`, `Q4_K_M`) **MUST** be offered, the recommended one first on
  initial display and marked, with the reason in words. When a GPU check finishes, update
  the recommendation without reordering the choices or their separate download buttons.
  All of these take the one answer `models.yuricore_choices`
  gives: `Q8_0` when its whole-GPU need at a 32k context — the file less its host-resident
  embeddings, plus context cache, recurrent state, compute buffer and CUDA context, from each
  file's real size and header (`gguf_fit.need`) — fits the card with 1 GiB left for the rest of
  the house; otherwise `Q4_K_M`. A choice made this way writes `GGUF_N_GPU_LAYERS=auto` (§2.4).
  On the Models page the whole tile **MUST** be the control, and only the quant both models are
  saved on may be drawn as chosen: a recommendation that looks like a selection reads as one, and
  she stays on the model she had. The card names what each of the two is on, and says when a
  saved choice still waits for a restart.
- §11.5.7 **Variants.** A version often carries its weights more than once — fp16 and fp32, full and
  pruned, a Krea 2 INT4 beside its INT8. A card lists every weights file of its version, each judged
  as §11.5.2 judges the card, and **recommends** one: the best status, then the precision its
  backend computes in on a GPU (SDXL fp16, Anima bf16; a wider file is cast down, so it makes the
  same pictures for a bigger download), then the creator's primary, then the smaller file. The
  card's status, note, file and size are the recommended file's. The page opens a card on that
  file — or on one already on this machine or downloading — and the others are a click away; a
  file that won't load says why and offers no download. A cached list of an older shape
  (`CATALOG_SCHEMA`) is stale, so the page fetches a fresh one.
- Every route here is owner-or-loopback, like the panel beside it (§11): each writes a file the
  server executes or reads at boot, or ends the server. Some of them choose a program the host
  runs: `MCP_SERVERS`, its file and its test, `YURIOS_NODE_BIN`, `TRELLIS_PYTHON` and
  `TRELLIS_SETUP` (`envfile.HOST_COMMAND_KEYS`). Changing or testing those **MUST** need direct
  local access (`is_direct_local`), so that a stolen token reaches her and not a shell, unless the
  owner has set `REMOTE_HOST_COMMANDS` (default **false**). With it on, any authenticated owner may.
  The switch is one of those keys itself, so it **MUST NOT** be possible to turn it on over the
  network, and it opens nothing to an unauthenticated caller. Everything the server refuses here
  **MUST** say why, how to make the change without unlocking, how to unlock, and what unlocking
  risks; the pages show the same words beside the locked control before anything is typed, and a
  locked control **MUST** stay out of the page's save so it cannot fail the changes beside it. A
  remote owner **MAY** always look at the MCP servers. Reading them **MUST** mask secret-shaped
  environment values, and for a caller who may not change them every environment value and any
  argument that looks like or holds a secret; it **MUST NOT** return raw unparsed file contents on
  error. Both `MCP_SERVERS` (`.json`) and
  `SELFIE_TEMPLATES_EXTRA` (`.yaml`/`.yml`) **MUST** resolve inside the installation directory with
  no hidden-file segments (such as `.env`), traversal, or symbolic links.

### §11.4 — A character's own page, and the files she carries as modules

Below the house pages the rail lists every character on the node. Her page has four tabs.

- §11.4.1 **Settings.** Her brain overrides (§31.4, applied to a running conversation at once),
  her profile and background switches (the record the switchboard drawer edits, §29), and her own
  channel credentials (her `TELEGRAM_*_<ID>` keys, through her runtime while she runs). These ride
  the page's one save bar beside the house's edits and are sent only where they moved. A character
  under review (§28) **MUST NOT** be approved by a save here — her profile is read-only until she
  is approved on the board.
- §11.4.2 **Night jobs.** `vault/dreams/*.md` (§21.2), through host routes that work with her
  stopped (`/api/characters/<id>/dream-jobs`): list, write, delete (a builtin reverts), export one
  as its `.md` or all as a zip, import `.md` files or zips, and copy one straight into another
  character. Imports **MUST** cap compressed uploads and each expanded job at 2 MiB,
  the entire request at 8 MiB expanded and 64 jobs, and each archive at 128 entries.
  Expanded data **MUST** be read with a byte limit, not trusted from ZIP metadata;
  parsing **MUST** run off the event loop and all limits **MUST** be checked before writes.
  Duplicate job basenames within an archive and encrypted job entries **MUST** be refused.
  A file is filed under the name its frontmatter declares (rewritten in that one line
  when imported under another), refused with `validate_job_file`'s own sentence, skipped when she
  already has it unless replacing was asked for, and committed as a person's edit (`now=True`).
- §11.4.3 **Selfie scenes.** Her `selfie.yaml` (§7.6) as a unit: export, import a YAML to **merge**
  into hers (a row named in both takes the incoming one) or **replace** it, take another
  character's library the same two ways, go back to the shipped one, or edit the whole file as YAML.
  The studio still edits it row by row; both write through the same PUT.
- §11.4.4 **Skills.** List, add, edit and delete skills in her `vault/skills/` (§34.3),
  through owner-or-loopback routes under `/api/characters/<id>/skills` that work while
  she is stopped. The editor can load or download an individual `SKILL.md` as Markdown.
  Saves **MUST** use the skill store's file limits and atomic writes, preserve custom
  frontmatter and leave supporting files in place. Creating a skill **MUST NOT**
  overwrite an existing one. Deleting a skill requires confirmation and removes its
  folder, including supporting files. Writes and deletions **MUST** be committed as
  a person's edit (`now=True`). The next skill catalog read uses the saved files.
- §11.4.5 **Blocks.** Her `vault/blocks/` (§41), mirroring night jobs one for one: list, add from
  the library, edit, delete, switch on and off, export one or all as a zip, import, copy to
  another character, and the owner-only switches (§41.5), through host routes under
  `/api/characters/<id>/blocks` that work while she is stopped. A block is validated whole before
  any byte lands; an import refuses one block at a time and is bounded by the bytes it actually
  reads. Every change is a person's edit, committed `now=True`. Adding a preset is the consent
  §41.5 asks for, so the page **MUST** say, before the press, what each one does, and whether it
  changes who she is; when it runs, its steps and what it may change **MUST** be readable there
  without adding it. All of it is read off the preset's own declaration. A preset that ships its
  own soul (§41.8) offers a character of its own first, and one that would compete for the phase
  line (§41.4) with a block she has switched on says so. A block that is a choice (§41.5) is chosen
  on this page: every style with what it means, and **Auto**, which is where it starts, first.

### §11.5 — Checkpoints for her local camera, from Civitai and Hugging Face

Her local camera reads one `.safetensors` file (§7.6, `SELFIE_LOCAL_MODEL`), and each local backend
reads only some files of its family. **Pictures → Checkpoints** (`#/checkpoints`, a page under
Pictures in the rail and linked from the top of it) is where that file comes from
(`forge/civitai.py`, `forge/huggingface.py`, `forge/cards.py`, `forge/downloads.py`,
`world/host/checkpoints.py`, `web/settings/checkpoints.js`). §11.5.2–§11.5.8 were written for Civitai
and hold for both sites, except where §11.5.9 says how Hugging Face differs.

- §11.5.1 **One header decides whether a file loads.** `sniff.verify_local_checkpoint` reads a
  file's header and answers what its backend would do with it: SDXL loads when the file holds the
  full-size UNet, both text encoders and the VAE (a `v_pred` tensor loads with a warning, because
  the SDXL backend samples epsilon), and not when it is distilled to a smaller UNet, made for
  inpainting or quantized; Krea 2 loads only when every quantized layer is `convrot_w4a4` and its
  tensors carry the model's own names; Anima loads only at the 2B shape the backend builds strictly
  (28 blocks, width 2048), unquantized; anything else is unsupported. A family **MUST** be told by
  tensors only it has, never by the wrapper a tool put round their names: ComfyUI saves every
  model under `model.diffusion_model.`. It **MUST NOT** load tensor data. The page shows this
  verdict for every file in the folder, and **Use** **MUST** refuse a file it calls unsupported.
- §11.5.2 **The list.** For each base model the camera can load (Illustrious, NoobAI, Anima, Krea 2,
  Krea 2 Turbo, Pony, SDXL 1.0), the most-downloaded checkpoints of all time and of this week, each
  with the version and file the camera would use and a status: *Ready*, *Loads* (works, but the
  prompt wording isn't tuned for it), *Check* (a caveat, or a Krea 2 INT4 file whose layout the
  listing doesn't name) or *Not supported*. NSFW models are fetched; the page shows them only when
  **Include NSFW** is on, and while it is off a card shows only PG and PG-13 previews. A card keeps
  its first few safe previews wherever they fall in the version's gallery; when none of them is
  safe, it says its previews are hidden rather than that it has none. The answer is cached in `DATA_DIR/civitai/catalog.json`: opening the page **MUST NOT** call either site; a missing
  or day-old list is refreshed once per visit, and **Refresh list** asks again. Every card links to
  its Civitai page. A version Civitai charges for (`paidAccess`, its Early Access) **MUST** say so
  before you press Download, with the day it turns free when there is one, and still offers the
  download, since you may have bought it. A card this build can't load still shows, says so, and links to a prefilled
  GitHub issue asking for support instead of offering a download.
- §11.5.3 **The key.** `CIVITAI_API_KEY` is written to `.env` from the page (null removes it) and
  read from the file when used, like `SELFIE_CHECKPOINT_DIR`, so neither waits for a restart. It
  **MUST NOT** be logged or sent anywhere but Civitai. With no key, **Download** stays live: the
  server's refusal shows on that card and the key box is brought into view. A control the page
  switches off **MUST** look switched off, and a press **MUST NOT** pass without an answer.
- §11.5.4 **Downloads run on the server.** A download takes the file, size and address from the
  cached list, never from the request, and lands in `SELFIE_CHECKPOINT_DIR`: blank means the folder
  `SELFIE_LOCAL_MODEL` is in, else `./models/checkpoints`. It streams on a daemon thread, never the
  event loop (the host is one process holding every character's room), into `<file>.part`, which is renamed
  only when complete. A refusal **MUST** give the reason Civitai sent, and **MUST NOT** blame the key
  for a model that costs Buzz. Downloads are told apart by file name, never by version, so two files of one
  version run side by side and two downloads **MUST NOT** write one `.part`: a second listing that
  names a file already downloading is refused. It **MUST** refuse before starting when the disk
  can't hold the rest *plus what the downloads already running into that folder have still to
  write*, resumes a `.part` with a range request, keeps the `.part` when the server stops, and
  deletes it when you cancel. Progress is polled while something downloads, and only then: the house has no event bus
  of its own (§10's `EventHub` is a character's), as with the boot panel.
- §11.5.5 **Use for her camera.** Writes `SELFIE_LOCAL_MODEL` to the checked file and, when
  `SELFIE_BACKEND` names something that can't render it, `diffusers`, which routes by the file's
  header. Like any `.env` edit, it applies on the next restart, and the page says so.
  A usable file **MUST** have automatic quality defaults, using the cached base family
  of an exact variant filename when available and otherwise its detected architecture.
  Refresh **MUST** retain known variant families. The owner **MAY** edit or reset
  the house positive quality and negative fields for that file independently. Changes
  **MUST** preserve other settings and take effect on the next shot under §7.6 precedence.
  The local owner **MUST** be able to add, edit, remove and reset ratings for the house
  or a model through `/api/house/selfie-ratings`. Each scope **MUST** store an ordered
  list of 1–64 unique tags, each with an editable plain-language definition,
  or inherit on reset. Saving one scope **MUST** preserve all others. The camera
  **MUST** read this file (`DATA_DIR/selfie-ratings.json`) on each shot.
- §11.5.6 **Search.** The search box filters the cached list as you type, by name, version, creator,
  file and family; that **MUST NOT** call Civitai. A search of three or more characters that
  nothing cached answers asks Civitai after a pause in typing, at most once per search per visit,
  and Enter asks any time. Civitai is asked twice: once inside the families of §11.5.2, so the
  words aren't crowded out by base models the camera can't load, and once across every base
  model, so a search for one of those still finds it, filed under *Other base models* as *Not
  supported* with the §11.5.2 GitHub link. What it finds joins the cached list as a search result,
  and a card already listed remembers the search that found it. Both survive **Refresh list**. A
  searched card downloads under §11.5.4 like any other, because its file and address are now in
  the cached list.
- §11.5.8 **Off the disk again.** Every checkpoint in the folder, finished or partial, **MUST** be
  deletable from the page, after a second press that says how much it frees; the page shows what the
  folder holds and what its disk has free. It **MUST NOT** delete the file `SELFIE_LOCAL_MODEL`
  names, one still downloading, or anything that isn't a `.safetensors` directly in the folder.
  **Stop using** clears `SELFIE_LOCAL_MODEL` and leaves the file; when `SELFIE_CHECKPOINT_DIR` is
  blank it **MUST** write the current folder there first, because a blank one follows the model.
  Deleting a file she booted with but is no longer set to is allowed, and the page **MUST** say her
  camera needs the restart.
- §11.5.9 **Hugging Face.** The same page, list and cache, with a filter and a tag for the site a card
  is from. The two are listed and searched separately, and one failing or slow **MUST NOT** hold up
  or hide the other. Listing, searching and downloading need no token.
  - *What a file is.* A listing there does not say, and its tags are not evidence. Every file offered
    **MUST** have been judged by §11.5.1's check on its own header, read with a range request, never
    by downloading it; a refresh lists only what loads, and a search or a link says why something
    doesn't. A verdict is remembered by the file's SHA-256 and forgotten when the check changes. A
    gated file nobody can read yet is listed as *Check*, and only when its page names a family.
  - *Which family.* Taken only from what the page declares (its base models and tags), never from a
    title, because §7.6 words her prompts by it. An SDXL model that declares none is filed as
    *Family not named* and keeps the camera's usual wording, unless Civitai lists the same file.
  - *Its name on disk* is the file's own, or the repo's when it is called only `model.safetensors`. It
    **MUST** depend on nothing else: prompts and ratings are kept by it (§11.5.5).
  - *Previews* carry no rating there, so while NSFW is off each **MUST** be covered until you ask to
    see it. Only pictures on Hugging Face's own hosts are shown.
  - *Copies.* The same file under several names is one card, the most downloaded. Where Civitai lists
    the same file (by SHA-256), its card also offers the download from Hugging Face, except for a
    version Civitai charges for.
  - *Downloads* are pinned to the commit that was listed and **MUST** match its SHA-256; one that
    doesn't is deleted and says so.
  - *The token*, `HF_TOKEN`, is optional: for gated and private models, and for the krea2 backend's
    companion files (that use reads it at boot). It is kept like §11.5.3's key, and **MUST NOT** be sent
    anywhere but `huggingface.co`, including where a download redirects to. A gated refusal **MUST**
    say whether the terms or the token is what is missing.
- §11.5.10 **A link.** The search box also takes the address of a Hugging Face model or of one file in
  it. The model is checked as in §11.5.9 and joins the list on that file, survives **Refresh list**,
  and downloads like any other; one her camera can't use, or a gated
  one the token doesn't open, is refused with the reason and not added.
  The server **MUST** ask only `huggingface.co`, for the repo and file it read out of the link.
- Every route here is owner-or-loopback: they write `.env`, use someone's bandwidth and fill a disk.

### §11.6 — File parsing and browser security

Untrusted chat images, imported portraits and PDF documents **MUST** be decoded in
short-lived subprocesses. The host **MUST** accept at most two concurrent parsers,
refuse raw inputs above 50 MB, and kill and reap a parser after 20 seconds. A worker
**MUST** impose a 1.5 GiB memory budget and 10-second CPU budget before importing
decoders. macOS refuses an address-space limit that low, so there the host **MUST**
hold the memory budget instead: watch the worker's physical footprint from the moment it
starts, kill and reap it once it is over, and refuse the file if the footprint cannot be
read. Its JSON output **MUST** be bounded to 64 MiB and **MUST NOT** use pickle.
A refusal **MUST NOT** write character state. Image decoders **MUST** receive an
explicit format allowlist before opening the input; existing pixel/header limits,
EXIF orientation, metadata removal and output normalization still apply. These are
resource limits, not an operating-system security sandbox.

A route that takes a JSON body **MUST** refuse one that is not valid JSON, or not an object,
with a `400` that says so, never a server error (`security.json_object`). Where an empty value
deletes, clears or switches something off — where she is, her loop switches, goals of her own, a
ruling on an edit she proposed, the MCP servers, the house's selfie scenes, a camera wording, the
Civitai key, the Hugging Face token — a body that leaves the field out, or sends the wrong type, **MUST** be refused with
a `422` and change nothing (`security.sent`). A studio save **MUST** keep every card field its
draft does not name.

Main HTML pages **MUST** send CSP with same-origin scripts, hashes for their inline
bootstraps, no object embeds, no framing, and `nosniff`; direct static HTML paths **MUST NOT**
bypass those headers, and served user/world assets (uploaded Live2D rig files and `/worlds/*/world/*`)
**MUST** send `nosniff` and `Content-Security-Policy: default-src 'none'; sandbox` (with
`Content-Disposition: attachment` for `.svg`). Uploaded Live2D rig archives **MUST** enforce an
explicit static asset extension allowlist, reject encrypted entries, and bound actual decompressed
bytes while streaming. Live2D **MAY** permit eval for
Pixi shader generation. Downloaded Live2D scripts **MUST** match reviewed SHA-256
hashes before replacement and in browser SRI checks. The default embedder and forge
companion models **MUST** use immutable Hugging Face revisions; changing a bundled
revision or runtime hash requires review and validation.

### §11.7 — The log carries no secret

`.yurios/yurios.log` is a plain file kept for weeks and pasted into bug reports, so a line in it
**MUST NOT** carry a credential. The server's root handler **MUST** redact anything shaped like a
Telegram bot token, message and traceback alike (`world/logsetup.py`), and the HTTP clients (`httpx` /
`httpcore`, and `httpx2` / `httpcore2` under huggingface-hub and the OpenAI SDK) **MUST** log at
WARNING, not their per-request INFO lines: the Bot API puts the token in the URL path, and on 1 Dec 2026
the log held it 404 times, once per long poll. The signature in a signed download URL is a credential
too, and **MUST** be redacted.

### §11.8 — Local access on shared computers

A fresh native install **MUST** generate an owner token when creating `.env` unless a token
is already supplied. Installation output **MUST NOT** disclose the token, a sign-in URL or a
QR code. The tray and desktop use §11.1 and §6.5. Without a tray, the installer **MUST** say
how to pair from a private terminal. An upgrade **MUST** preserve an existing authentication
choice, including an explicitly tokenless local installation.

On POSIX, installation of private state and the CLI, supervisor and server **MUST** use a
creation mask of 077. Settings edits **MUST** replace the file atomically with a private file.
On install and startup, YuriOS **MUST** attempt to remove group and other access to its own
private state on disk. This covers `.env`, `.yurios`, `data`, their credentials and daemon log,
and default Vault, conversation, trace, tool log, corpus and media directories. Protect the
enclosing directories. Repair **MUST NOT** follow links, change multiply linked files, change
other owners' files or recursively change arbitrary contents. Custom storage is managed by
its owner.

`yurios doctor` **MUST** probe a disposable file and warn about ineffective permissions,
unverified private state, group or world writable application directories, and missing owner
authentication. These checks **MUST NOT** change existing permissions, disclose credentials,
make startup fail or affect the doctor's exit status. Shared Windows volumes may ignore mode
changes. A warning there **MUST NOT** disable the application.

## §12 — Omissions → superseded by §26

## §13 — Tests → superseded by §27

## §14 — Extends to → superseded by §28

---

# Part II — the mind (§15–§25)

## §15 — The cognitive tick loop

`yurios/mind/loop.py`. The engine runs **SENSE → APPRAISE → DECIDE → ACT → REFLECT →
REGULATE**, forever, as one asyncio task on the server's loop, the caller of every host
surface between turns.

- §15.1 **Three normative rules.** (1) **One intention per tick**: DECIDE commits to
  exactly one act or to resting — the majority of all ticks **MUST** end in REST; an agent
  that does one thing per heartbeat reads like a diary and cannot fan out. (2) **APPRAISE is
  cheap by construction**: pure heuristics (`yurios/mind/policy.py`), runnable every tick,
  **MUST NOT** call a model — the model is invoked only inside ACT, for work already judged
  worth it. (3) **Everything is journaled** (§24.1) and **traced** (§24.2), and a tick that
  changed the Vault asks it to commit (`tick <id>: <intention>`); an uneventful tick asks for
  nothing, and that is not an error. Whether the ask *becomes* a commit is the Vault's daily
  window (§2.1), not the tick's business — the writes are already down either way, and at
  most one tick a day ends in an entry. Time is **injected**
  (`yurios/kernel/clock.py`): no wall-clock reads, no bare sleeps, anywhere in the mind — this
  is the entire test story (§27).
- §15.2 **The mind's home is the same Vault.** No second database: the mind reads and writes
  the Vault the brain already keeps, adding `world/` (§19), `knowledge/` (§20), `goals.md`
  (§22), and `state/` (activity, budget, engine snapshot, pending edits, dream progress). All
  writes go through `yurios/mind/vaultio.py`'s `MindVault` — atomic, vault-jailed,
  constitution-refusing (§23.1).
- §15.3 **Where conversation lives.** The reply itself stays on the voice loop's sub-second
  reactive path, which no tick cadence may ever sit in front of. The loop is that path's
  *observer and consequence*: a `user_message` signal **MUST** preempt the activity state to
  ENGAGED from any state, mid-sleep if necessary (the bus wake), and a committed exchange
  arrives as a `turn_committed` signal whose REFLECT share is the world-model update and the
  promise scan (§22.1). That signal **MUST** carry the committed turn's structured tool outcomes
  (tool, arguments, verdict and model-facing result), and an abandoned turn **MUST** discard
  them rather than hand them to the next exchange. One mind at two cadences: the loop owns
  everything between turns; the
  turn pipeline stays the ENGAGED fast path. (The full one-loop unification — the reply
  generated *by* ACT — is a named next rung, §28.)
- §15.4 **Rehydration and the suspend gap.** The engine's cursor state (`state/engine.json`:
  bus offset, interrupt counts, consideration cooldowns, last tick) **MUST** survive restart —
  a rebooted mind resumes, it does not wake amnesiac. The bus offset is the exception that
  proves the rule: it indexes an in-memory queue that does not survive, so it is stored with that
  queue's `bus_epoch` and **MUST** be restored only onto the same bus (a mind rebuilt in-process);
  on any other it **MUST** start from 0, or the first signals of the new process are skipped
  unread. A real gap since the last tick (> 2 h,
  or twice the DORMANT cadence) **MUST** synthesize one `suspend_gap` signal: one catch-up
  appraisal over the whole gap — goals reconsidered by commitment (§22.2), one journal line —
  never a pile of stale reactions, and never thirty good-mornings.
  **Neither a tick nor a chat turn may sync the disk on the event loop.** The loop is
  every room's and every World view's on the node, and an fsync costs a tenth of a second on a
  slow disk (an NTFS mount measured 35–115 ms each; an index commit makes several). A tick's
  routine writes froze a World's view for a third of a second, more each time the user walked
  into or out of her earshot, and a chat turn made about eighteen syncs on the loop.
  - State held in memory (`engine.json`, `activity.json`, `budget.json`, `sessions.json`,
    `situation.md`, DREAM's two ledgers), and the two files the mind changes in the middle of an
    act (`goals.md`, `inbox.json`), is saved through one state writer (`vaultgit.StateFile`), which writes it
    durably on its own thread. Saves to one file **MUST** land in order with the newest winning;
    a read **MUST** answer with the newest save, on disk yet or not, so an owner rebuilt
    in-process reads what the last one saved and a goal changed twice in one act loses neither; and `vaultgit.commit` **MUST** wait for every queued save in its
    Vault before it stages, so every change still reaches the diary. REGULATE **MUST** wait, off
    the loop, for the tick's snapshots to land before it releases the batch (§16.4). A caller off
    the loop **MUST** wait for its own save, and **MUST NOT** hold the file's lock while it does.
  - A save that fails **MUST** be kept and tried again, never dropped: it stays what readers see,
    and the wait for it **MUST** raise. A tick whose state is not on disk **MUST NOT** release its
    batch, and `/api/health` **MUST** name what is not being saved, and why, until it is.
  - State that is read back from its file (the diary days, `world/state.json`,
    `USER.md` and the quarantine, the memory index) is written on a worker thread that the
    async caller awaits. Every read-modify-write of one such file **MUST** hold that file's
    lock (`vaultgit.file_lock`, which `atomic_append` takes), because the turn and the mind
    append to the same diary day from different workers.
  - Records, which are read and never replayed (`signals.jsonl`, `ticks.jsonl`,
    `activity.jsonl`, `prompts.jsonl`, `calls.jsonl`), are appended without fsync.

  `tests/test_writes_off_loop.py` walks a mind into and out of her earshot, and runs chat turns
  with the tick after each, and has her work a goal, send a message and run a night, and fails on any fsync or index commit made on a thread running an
  event loop. A new Vault's one-time `state/.gitignore` lines are the exception it allows.
- §15.5 **The strings, held.** ACT reaches the world only through surfaces the host already
  owns: ambient speech through `Runtime.speak_ambient` (the same per-connection
  `TurnController` — barge-in-able, latency-masked, never persisted to memory, `proactive` in
  the chat), chat lines through `post_message`, the body through `VrmController`, the countdowns
  through the `TimerBoard` (whose landed timers arrive as `timer` signals; an announcement is a
  promise and **MUST** queue until deliverable). The **self-talk murmur** survives as a decided
  impulse: only in IDLE, only with the user present, only after the configured quiet window —
  and dropped, never queued, when nobody can hear. Its cue **MUST NOT** prescribe her location.
  Where she is comes from the situation block (§2.5) the ambient prompt already carries. A cue that names
  the shipped companion's lamp and window seat tells every other character to murmur about
  furniture she does not have. The interval **MUST** back off as the quiet goes on, doubling to a
  ceiling and starting over at a real turn, so an idle hour holds a few lines and a long absence
  holds silence — a metronome is a performance, not company. And a murmur **MUST NOT** be told to avoid repeating herself by way of a list: nothing in her
  prompt may hand her back her own recent lines with an instruction not to say them again — that is
  a reminiscence card, and it is exactly how a companion comes to sound like she is reading her own
  notes. The guidance stays in her register instead ("only something you have actually just
  noticed; if nothing has caught you since the last time, say nothing"), and any stricter
  de-duplication would have to happen where the line is *made*: the murmur streams, so buffering it
  to compare would trade a barge-in for a filter. What she is about to murmur **SHOULD** be checked against what she
  has already been over lately: the lines of the last two days, a similarity test, and a heat that decays
  with a day's half-life — not a ban, and not a topic model, so a subject said twice tonight is warm
  and the same subject tomorrow is cold again. When a subject is warm she MAY switch to a fresh
  interest (§43.1) or stay quiet. The heat **MUST** be fed by what was actually
  said (text and time; embedding only when something asks), and one line posted twice — a regenerate, the
  tagged and stripped halves of one post — **MUST** count once, or merely storing a line would make its
  subject look twice as warm. The **body reflexes** (gaze drift, expression
  pulse, posture, rain-gazing at the scene's canonical window target) survive as REGULATE-owned
  reflexes: no model, no journal, seeded RNG, silent while engaged, while the room is empty, and
  in DORMANT/DREAM.

## §16 — The signal bus (inbound)

`yurios/mind/signals.py`. Everything that happens *to* her is one typed, timestamped `Signal`,
appended to one inbox and drained by SENSE by offset. Producers post facts; the loop decides
what they mean — no producer may call into the mind.

- §16.1 Posting **MUST** be safe from the event loop or a worker thread, **MUST** wake the loop
  early from any cadence sleep, and **MUST** append one line per arrival to `signals.jsonl` (the
  arrival record — "what woke her at 3am" is a file you read). The append **MUST NOT** fsync:
  producers post on the event loop, a World's presence changes among them (§15.4).
- §16.2 The type enum is open: `user_message`, `turn_committed`, `user_present`, `user_absent`,
  `timer`, `task_completion`, `selfedit_decision`, `wakeup`, `fs_event`, `suspend_gap`, `handed`,
  and the embodied 3D world perception signals `world_arrived`, `world_left`, `intent_outcome`,
  `user_nearby`, `world_event`, `world_closing` (§40.8), and `heard_speech` (§40.9).
  Producers in this build: the world voice route (the tee), the `/api/events` route (presence), the
  timer board, the self-edit API, the desk inbox route (§34.6), and `WorldBridge` (§40.8). Unknown types are legal and appraise low. `user_present`/`user_absent`
  are bookkeeping — observed by the world model, never chosen as intentions (the greeting is the
  voice route's job). They track chat-room and live-CLI viewers only. A
  `user_message` (Telegram included) is reachable, not present, and **MUST NOT**
  set the flag. The mind debug page is an engineer surface, not a room, and
  **MUST NOT** set the flag. A previous process's last True is not company — the
  world model starts this process absent until a viewer attaches.
- §16.3 **A completion is not a success** (normative). `task_completion` means the dispatched work
  is *over*, not that it worked: a producer **MUST** post it for a failed run as well, carrying an
  `error` key and no product, so a goal in `waiting` is released by the failure rather than by the
  `wakeup` safety net minutes later (§22.5). Every consumer **MUST** therefore read that key before
  treating the signal as a finish. Journalling a failure as one is worse than journalling nothing:
  the line is what she reads back tomorrow, so a night her camera ran out of VRAM becomes a night
  she remembers taking a picture, and the photo it names does not exist.
- §16.4 **The queue holds what is unread, not what happened.** Offsets are absolute — the count of
  signals posted to this bus — so the persisted `bus_offset` means the same thing however much of
  the queue is still held. Reading (`next`) **MUST NOT** release anything; the mind releases what
  it has read with an explicit `ack(offset)`, and **MUST** call it only after the tick that read
  the batch has persisted its new cursor. The cursor itself **MUST** move after DECIDE and before
  ACT: a tick that dies before it acts asks again from the old offset and finds the batch still
  held, and one that dies during the act or after it, or cannot write down what it did, **MUST NOT**
  be handed the same signals to act on twice. A bus nobody drains (a character with her mind switched
  off) **MUST** still be bounded: past `MAX_HELD` unread signals the oldest are dropped from
  memory and a reader behind them resumes at the oldest held. `signals.jsonl` keeps them all;
  the log, not the queue, is the record. Found by review: the queue grew by every turn for the
  life of the process.

## §17 — Activity states and the budget governor

`yurios/mind/policy.py` (`ActivityController`), `yurios/mind/budget.py`. Cost and thermal control
as a design driver: an always-on mind is affordable only because it is almost always nearly asleep.

- §17.1 **Four states govern cadence:** ENGAGED (talking; short ticks) · IDLE (user recently
  around; goal work) · DORMANT (long quiet; resting) · DREAM (consolidation, entered from DORMANT
  inside a configured local-time window, chunked ticks). Everything but the preempt is a slow drift
  *down* the cost ladder on configured timeouts. The state **MUST** persist (`state/activity.json`)
  and resume across restarts.
- §17.2 **The preempt overrides everything:** a user turn pulls the loop to ENGAGED from any state.
  Nothing else moves up the ladder.
- §17.3 **The budget governor** holds tokens spent today against a daily cap
  (`MIND_DAILY_TOKENS`), debited by every utility call the mind makes and every line it composes.
  Pressure ≥ 1.0 is a stop, not a hint. Her own thinking (§17.4's list) **MUST** be refused
  immediately before each model call, on the tick and in work started by hand (§21.3, a block's
  run button); APPRAISE **MUST** score it 0.0 with the reason in the trace; and REGULATE **MUST**
  shed IDLE and DREAM to DORMANT and **MUST NOT** enter DREAM. A refused call is given up, not
  failed: no backoff, no attempt counted, nothing in the goal's history. It **MUST NOT** gate
  conversation — a governor that silences her when the user speaks has failed at its one job — nor
  a message she owes: a timer, a finished reading, a reach-out Gate 2 lets through (§18.2). A dated
  reach-out that comes due on a spent day **MUST** go without its preparing step (§18.2c). A
  reading already given out runs on under its own bounds (§7.7).
  Each request **MUST** be debited as it ends, in the server's own token counts where it gave them
  and ~4 characters a token where it did not: every request a provider makes inside one call (a
  format or schema retried, §2.4), and one that timed out, broke or was cancelled after it was
  sent. A request the server turned away with a 4xx, or that never reached it, is not. A retry
  made below the provider, inside its HTTP client, is not seen. One call can carry the day past
  the cap; the next is not made. **A model on this machine is not counted**: tokens a `gguf/`,
  `ollama/` or `lm_studio/` route answered go into the ledger beside the day (`local_tokens`), add
  no pressure, and are shown as not counted; `MIND_COUNT_LOCAL_TOKENS=true` debits them like any
  other. Which it was is the provider's to say, request by request, so a character with a local
  chat model and a hosted utility model pays for the hosted half. An `openai_compatible/` server
  counts wherever it is, because nothing says what stands behind it. The
  ledger (`state/budget.json`) rolls at local midnight on the injected clock and is rendered by the
  dashboard, retaining the last seven days' dates on which the cap was hit (`hits`, `recent_hits`)
  across rollovers so repeated hits surface on the Mind panel and Switchboard card. Crossing 100%
  **MUST** publish a `budget_spent` event on the character's EventHub. The governor holds the ledger in memory and saves it through the state writer
  (§15.4): a debit follows every model call, on the event loop. The user **MAY** zero the current day's ledger by hand (`POST /api/mind/budget/reset`,
  the reset on the debug page's spend tile); the ledger **MUST** record when it was reset and what
  it read (`reset_at`, `reset_from`) until it next rolls. A reset **MUST NOT** move the activity
  ladder (§17.2): a day shed to DORMANT resumes IDLE on its next drift down from ENGAGED.
- REGULATE **MAY** shorten the next heartbeat below the state cadence when a goal comes due sooner
  or when more than one appraisal crossed gate 1 this tick (the backlog drains one intention at a
  time, never piles into one tick).
- §17.4 **Her own thinking gives the model back to the conversation.** When
  `MIND_TOOLS_DURING_CHAT` says her hands stand down while she is talking (§26.3), her own model
  calls do too. Her own thinking means a goal step, free time, a promise review, a sitting with a
  handed document, a shelf reading, a DREAM job and a block run (§41.2). Three rules follow:
  1. While she is ENGAGED, or a user turn is under way, APPRAISE **MUST** score that work 0.0. It
     stays in the trace with the reason it waits.
  2. A user turn **MUST** cancel the tick's model call in flight, and a step **MUST NOT** start
     another call once the turn has begun. Cancelling the request releases the inference slot to
     her reply, and a local server stops generating. A proactive turn of her own takes nothing back.
     A call that waited out a render at the `ParkGate` (§7.6a) **MUST** ask again once it is through:
     a person who wrote meanwhile comes in by the same door, and the call would take the model first.
  3. A step given up this way is not a failure:
     - the tick traces it as `yielded`;
     - the goal's history does not record it, and neither its consider cooldown nor the free-time
       cooldown starts;
     - a promise review goes back unchanged, with no attempt counted;
     - a handed document stays unread;
     - a night keeps the days its jobs finished, and the job it stopped in keeps its day.

  Anything her hands did before the yield stays done. Those three cover calls on the tick's own task.
  Work a button started (a night or a block run by hand) or a tick handed off has no caller to
  take a yield back to, so its calls to a local model wait instead: none **MAY** start while a person
  is waiting for a reply (§2.6), and one in flight is taken back and asked again when they have it.
  A turn's own calls do not wait for that turn. Live, 25 Dec 2026: a night started by hand put a
  1,752-token call between her timer and the sentence about it, and the reply took 230 s. Live, 18 Nov: a free-time sitting on
  LM Studio was one call into a three-call chain when a message arrived. The hand it reached for was
  refused, but the chain kept going. Its two further calls each took the process's one inference
  slot ahead of the reply, which landed 23 seconds after the message.

## §18 — The salience and interrupt model

`yurios/mind/policy.py`. The make-or-break component: **two distinct thresholds**, and collapsing
them is precisely the always-interrupting-assistant failure.

- §18.1 **Gate 1 — salience-to-act** runs every tick, over every sensed signal and every open goal
  (with a per-goal reconsideration cooldown), plus the standing impulses (a pending announcement, a
  new document, DREAM backlog, the murmur). Pure heuristics: a base score per signal type — nothing
  outranks the person speaking — plus a surprise bonus from violated expectations (§19.3); goals
  score on priority, due-ness, and commitment. Below `MIND_ACT_THRESHOLD` the tick RESTs, and most
  do. Tasks filed by blocks use the same priority as other self-filed work (0.68).
  An existing block task at the former default of 0.5 **MUST** be scored at 0.68 as well.
  Block task expiry dates are shelf lives. They confer no deadline bonus.
- §18.2 **Gate 2 — salience-to-interrupt** is scored only when a `reach_out` goal has already
  crossed gate 1, from named factors the trace records verbatim: relevance, time-sensitivity, hours
  since she last reached out (contact license), inferred availability by hour, and a welcome term
  that decays with each interruption today. Two rules are **hard gates, not weights**: quiet hours
  (`MIND_QUIET_START_HOUR` to `MIND_QUIET_END_HOUR`, local, 22:00–09:00 by default; the same hour
  twice is none) are SILENT regardless of score, and `MIND_MAX_INTERRUPTS_PER_DAY` zeroes the
  score outright. Both dials are the **user's** (§25) — you cannot tune the dial against someone who
  holds it.
  Quiet hours are for someone asleep: while the user has spoken to her within the last 30 minutes
  (`policy.awake`), no hour is a quiet one, and what quiet hours had parked **MUST** come back to
  Gate 2 then rather than at the morning's open. The daily cap still applies. Without this, a
  message she had decided to send someone who only ever sat down with her after midnight was held
  each night until a 09:00 when the machine was off, from October to Christmas.
  Two messages she starts herself **MUST** go out at least `MIND_REACH_OUT_GAP_S` (default 300 s,
  `0` = no gap) apart: a
  third hold, on every reach-out but a dated one, one the user asked for and a goal question. Held
  messages come free together when a gate opens, and two went out five seconds apart. The held one
  is parked until the gap ends.
  An undated reach-out **MUST** earn a bounded waiting credit from its creation time:
  +0.20 linearly over 24 hours, clamped to [0, 0.20], with the total score capped at 1.
  Retry count **MUST NOT** earn credit. Dated goals retain their actual time-sensitivity
  without this credit; absent or invalid creation times earn none. Quiet hours, the daily
  cap and the user's threshold still apply. The trace **MUST** show the waiting credit
  and whether silence came from quiet hours, the daily cap or the score. The default
  threshold is 0.6. Against it an undated priority-0.7 reach-out in daytime, with none of
  today's interrupts spent, is eligible at once when she has not reached out for a day;
  filed the moment she last reached out, about 6 hours after it. At the earlier default of
  0.75 it needed about 29 hours even with a day's silence behind it — hourly SILENT lines in
  the Decisions panel for a day and more, on every reach-out she had — and before the
  waiting credit its lifetime ceiling was 0.63. The credit's window was 48 hours until
  2026-10-05, and that was a day too slow for the commonest reach-out there is — one she
  files mid-morning to pick up a conversation the user just left. A priority-0.68 goal filed
  at 10:28, an hour after a reach-out of hers had spent one of the day's interrupts, climbed
  to 0.591 by 21:50 and was then held by quiet hours: thirteen hourly holds and not one
  model call on it all day. Over 24 hours the same goal clears 0.6 at 18:50.
  A **shelf life is not a date**. A goal she filed herself — a goal step's `create_goal`
  (`goal:`), free time (`muse:`), a handed document (`handed:`), the night's stock-take
  (`strategy:`) — carries a `due` only so that an untouched one lets go of itself; nothing
  she files names a time. Gate 2 **MUST** score such a reach-out as undated: it earns the
  waiting credit, and its expiry **MUST NOT** raise its time-sensitivity. Read as a
  deadline, a three-day expiry held a self-filed reach-out at a 0.62 ceiling — no waiting
  credit, 0.2 time-sensitivity — until its last six hours, and the Decisions panel filled
  with hourly holds that could not end any other way.
- §18.2a **A tool product is not a delivery** (normative, the landing rule). Work the *mind* started
  stamps its contract `_deliver: "vault"`, and `Researcher` / `SelfieLab` **MUST** honour it by
  writing the product to the shelf or the gallery and **posting nothing**; they post a
  `task_completion` signal instead. Reaching the user is Gate 2's decision and Gate 2's alone — a
  product that posts itself is Gate 2 bypassed by the back door, and an unbidden wall of research at
  4am is exactly the failure the two gates exist to prevent. The one grandfathered exception is the
  DREAM selfie (§21.2), which keeps posting its picture into the chat: that is shipped behaviour,
  one object, and a gift. It **MUST NOT** be generalised — a research digest is not a gift.

  There is a third lane, and it is neither of those: a **standing instruction**. A DREAM job file
  whose owner wrote `deliver: chat` in it (§21.2a) files its report in the inbox, and that is not
  Gate 2 bypassed, because Gate 2's question is whether *she* should interrupt. Here nobody
  decided anything at 4am; the user asked, in writing, for a thing to be ready in the morning, and
  the answer to "should this reach them" was given when they wrote the file. So it costs no
  interrupt and argues with no threshold. The bounds that keep it from becoming the wall of
  research this rule exists to prevent are structural, and are **MUST**s:

  - it delivers a **pointer**, never the document — one line she wrote, plus a path the chat view
    turns into a card, exactly as `image_url` becomes a picture;
  - the report is on the desk **either way**; delivery decides only whether they are told;
  - a job's newer report **retires its own older pending one**, so a week away is this morning's
    brief and not seven of them (the retired ones stay on the desk, which is the archive);
  - and it is **only** available to a job file that asked for it. A tool product the mind started
    still stamps `_deliver: "vault"` and still posts nothing, unchanged.

  And one clarification the rule was missing, which cost three promised photographs: **the lab
  posting nothing is not the same as the product being unreachable.** A mind-started render still
  stamps `_deliver: "vault"` and the lab still posts nothing — but the `task_completion` it posts
  instead carries the product's `image_url`, and the goal that dispatched the work **MUST** keep it
  (`Goal.product`). However that goal ends — kept, let go, swept, or **parked at the horizon still
  waiting on the world** — one holding an undelivered picture **MUST** hand it to a follow-up
  `reach_out` goal rather than hand over a path to its own goal file, and it **MUST** do so exactly
  once however many of those exits it takes in its life (`Goal.meta.offered` names the heir; the
  open-goal dedupe of §22.1 cannot see a follow-up that has already been delivered and closed).
  Provenance does not narrow it. A goal the user filed in chat (`user:chat`, §22.1) holds the
  same photograph a promise does, and "goal complete" is the *kept* ending: closing the work
  while the shot sits in `Goal.product` used to leave Gate 2 nothing to carry. The prose
  "tell them what came of …" half stays promise-only (§22.1a); the picture does not.
  Delivery does narrow it: a product marked `deliver: chat` is already in the conversation and
  **MUST NOT** file a follow-up that sends it again; a vault product, including a legacy product
  with no marker, is still waiting to be delivered.
  Parking is named here because it is not a footnote but the common case, and the one the promise
  that cost the three photographs actually took: a `single-minded` goal never reaches the let-go
  branch and `reconsider` sweeps only `open-minded` ones, so out of steps and waiting on an answer
  is where such a goal lives — and where, holding a finished photograph no `task` goal can send, it
  would wait twelve hours at a time forever. A Gate 2 delivery **MUST** carry it: posted with the SUGGEST line as one entry, or ahead of a
  SPEAK, so that the line she says over it is true by the time she says it. This is not Gate 2
  bypassed, it is Gate 2 obeyed — the gate's question is whether *she* interrupts, it still asks and
  answers it, and all that changed is that when the answer is yes she arrives holding the thing
  instead of a sentence describing it. Without this the gallery was a dead end: every picture the
  mind ever took could be talked about and none of it could be shown, and "show me" was answered
  with `goals/g-….md`. Only a **picture** travels this way, for this section's own reason — a
  research digest is not a gift.

  Gate 2 is not the only door, though, because its question is not the only one. When the user is
  *in the conversation*, nobody is being interrupted, and a finished picture held behind the
  threshold is simply one she has not shown them yet. So the conversation **MUST** be able to show
  it: a goal line in WHAT YOU'RE WORKING ON (§22.6) whose goal holds an undelivered picture **MUST**
  say the picture is already taken and unseen, and the conversational hand `show_held_picture
  {goal_id}` posts it — the same one entry a Gate 2 delivery posts, on the channel the turn came
  through — closes the goal as kept, and re-marks the product `deliver: chat`, so no later exit
  files a follow-up that sends it twice. The host does this, as it files `create_goal` (§7.5),
  and anything that is not an open goal holding an unseen picture is an error she reads, never a
  `shown` she can talk over. It is not a mind hand: a tick has no conversation to show it in, and
  Gate 2 still owns her reaching out. Live, 3 Oct: two finished photos sat on two goals at 0.57
  and 0.59 against a 0.6 threshold, the list said only "(active)", and asked how her goals were
  going she said she had not taken either shot.

  One photograph handed on has two holders — the goal that made it and its follow-up — and a
  delivery through **either door** **MUST** reach both (`GoalStore.picture_shown`): every goal
  holding that `image_url` is re-marked `deliver: chat`, and an open `followup:` goal holding it
  is done, its errand having happened. Marking only the goal that delivered it sent the same
  picture twice on 5 Oct: the follow-up delivered it at 09:01, the parent's goal line still said
  it was taken and unseen, and at 09:04 she showed it again.

  A picture her hands make that **no goal takes delivery of** — a night job's call names no goal,
  and a goal can close or stop waiting before its render lands — **MUST** be handed to the same
  errand (`acts.adopt_stray_picture`): a `single-minded` `reach_out` under `followup:<render id>`,
  holding it, deduplicated on that provenance, so Gate 2 carries it and either door's delivery
  closes it. The mind's contracts say they are hers (`_by: "mind"`, beside `_deliver` and
  `_goal_id`); the owner's renders from the gallery say `_by: "owner"` and are theirs already, and
  neither a failed render nor one already in the chat files anything. Live, 6 Oct: the stock-take
  took the raincheck selfie at 02:10 and the selfie job a near-copy at 02:11, the owner later rated
  them 9 and 10, and the only picture of the night that reached the chat was the one rated 6.

  And whatever happens to a picture on the way, the conversation **MUST** know every one she made
  that it has never carried. PICTURES YOU HAVEN'T SENT lists, oldest first, every render on her
  shelf — the owner's (`by: owner`) excepted — whose `image_url` no conversation line has ever
  carried (`world/gallery.Unsent`, which reads the ledger and the conversation on from where it
  last stopped): its id, which camera, when, the start of her look, and the goal holding it, if
  one is. It is shown while `show_held_picture` is offered, and that hand's other door is
  `picture_id`: it takes exactly one of `goal_id` or `picture_id`, by picture it posts the same one
  entry a goal's showing does, and `picture_shown` re-marks every goal holding it, so an errand
  filed to send it closes instead of sending it again. A picture not on the list is an error she
  reads. The lab records each render's `kind` and `by` in the ledger for this — a picture's
  template is shaped like a selfie's — and a ledger line from before either was recorded is hers,
  of an unnamed camera. The owner can take a picture off the list without it being posted:
  `gallery.mark_seen` appends to `seen.jsonl` beside the ratings, append-only and refusing a name
  not on the shelf, and the list leaves out every picture named there. Most of what was stranded
  before the list existed had been looked at in the gallery all along.

  The conversation log is not a history — it keeps its newest `MAX_ENTRIES` lines (§2.6) — so it
  **MUST NOT** be the only record that a picture was sent. Every line `post_message` draws with one
  of her pictures **MUST** also append `{image, by: "chat", at}` to `seen.jsonl`
  (`gallery.note_sent`), which nothing trims, and publish it as a `gallery` event (`action:
  "seen"`); the list still reads the log, for what was sent before that record existed. A `seen:
  false` line is the owner taking their own mark back and **MUST NOT** clear a `chat` one. Live,
  30 Nov: a log compacted to 22 Sep had put 23 pictures she sent in August and September back on
  her list, each one told to her as never shown. And no picture stays on the list forever: one
  leaves it `UNSENT_TTL_DAYS` (30) after it was made, by the runtime's clock, and each line says
  how many days it has left (`N days left`, 1 on its last day). It stays in the gallery; only her
  list lets go of it, and `picture_id` refuses it from then on. The bound is also what makes the
  log's trimming harmless for anything sent before the record: what the log forgets is, on any but
  the chattiest install, already past its days — so no migration is needed or run.
- §18.2b **A message she decided to send is hers to word, and still Gate 2's to time.** Every goal
  step is offered `tell_them {"text": …}`, hands or none. It is not a hand — nothing runs, no tool
  server is asked, and §26's switches and call cap do not apply — it files a `reach_out` goal under
  `told:<goal>` (deduplicated on that provenance, as `followup:` is), `blind`, priority 1.0,
  carrying her words exactly (`meta.say`, `meta.decided`) and the captured writing call's
  `meta.source_prompt_id` (null when unavailable). Replacing the words **MUST** replace this pointer.
  A second `tell_them` from the same goal
  before the first has gone replaces the words rather than queueing another message. Gate 2 **MUST
  NOT** score a decided message against the threshold — the judgement the score stands in for is
  the one she has already made — and **MUST** still hold it for quiet hours and the daily cap,
  which are the user's dials. Delivered, it is a SUGGEST line of *her* words, drawn (§18.3), never
  re-composed and never spoken aloud; drawing takes out her expression tags and nothing else —
  the words came out of a call's arguments, past her reasoning, so a `<think>` in them is text; held, it is parked `waiting` with a wakeup at the next moment
  both hard gates are open (`policy.next_open`) rather than retried every hour, because each retry
  is a journal line and a night of them reads back as hesitation. The goal it came from waits on
  it (`meta.telling`) and **MUST NOT** become `done` before the message is delivered: a done-mark
  on the step that told closes the goal on delivery, delivery without one returns the goal to
  work — with its consider cooldown restarted from the delivery, because what she said is often a
  question and the answer needs time to arrive (live, "which framing do you want?" was followed
  nineteen seconds later by her shooting her own guess) — and a message the user lets go returns
  it to work as well. In both cases a parent already at its step limit **MUST** instead
  park without a new allowance, unless delivery completed it. Neither end **MUST** be stranded by the other closing some other way, checked
  every tick in SENSE before ACT: a message whose goal is closed, or no longer waiting on it,
  **MUST NOT** be sent — it is let go, and a picture riding with it is handed on as an ordinary
  errand (§18.2a) — and a goal waiting on a message that is no longer open returns to work. A
  wakeup **MUST NOT** return a goal to work while the message it waits on is still open. The step
  prompt **MUST** name
  this as the way to reach them, and **MUST** tell her that a finish leaving something they would
  want to see is told this way, with what it is and its path (§22.8). Told only that nothing it wrote reached anyone, a step whose goal
  was "tell him, directly, in conversation, not in a note" wrote a scene of saying it on her desk,
  read its own desk back on the next step as the event, recorded the conversation in her diary,
  and closed the goal on an `append_note` (28 Sep).
  **Held words refresh for the present tense.** A decided message still held past
  `MIND_WORDS_KEEP_H` (default 72 h, `0` = never expire) after she chose them (`meta.written`)
  **MUST NOT** go out verbatim as written, and **MUST NOT** be silently abandoned: `decided` is
  cleared and the old draft is passed to Gate 2 so she re-words what she wanted to tell them for
  right now (still clearing Gate 2 as a decided delivery). A picture riding with it is kept too. One
  that says what another decided message told them within the keep window is let go and settles its
  goal as told.
- §18.2c **A reach-out gets ready with her hands before Gate 2 rules on it.** Gate 2 can only
  compose a sentence, so a `reach_out` that went straight to it could never carry anything it had
  to *make*: "send him a new selfie" was ruled on every hour and no picture ever existed. While her
  hands are offered (§26), a reach-out that still **needs preparing** **MUST** be appraised as a
  `tool_step` and given a preparing step before the gate — the same context, chained hands, desk
  and start-don't-await as a task's step (§22, §26.2), less `tell_them` (this goal *is* the message,
  and the threshold still rules on it) and `create_goal` (getting a message ready is not taking on
  new work). A reach-out needs preparing unless it is her decided words (`told:`, §18.2b), a
  `followup:` reporting on finished work, already holding a picture, already marked `prepared`, or
  past `MIND_GOAL_MAX_STEPS` steps. A render it dispatches lands on it as its product (§18.2a) and
  Gate 2 then delivers the picture; it **MUST NOT** go to the gate while that render is out. A step
  that writes `ready to send` on its `think` line, or the last step it gets, marks it `prepared` and
  **MUST** go to Gate 2 on the same tick — preparing is the intention's first half, not another
  intention. A step that is not ready leaves it `active` for its next turn, unsent. A step that is
  not ready while a hand she has is **held** (§26.3 — the camera while the room is occupied, a web
  hand behind the budget line) **MUST NOT** spend one of its steps, and a budget hold **MUST** park it `waiting`
  until `policy.next_open`, when the day's budget has rolled and both of Gate 2's hard gates are
  open: spent at the horizon, those steps would send "a new selfie" with no selfie in it. A prepared
  reach-out's compose cue carries the last entry on its own desk, as a follow-up's carries its
  parent's.
  A reach-out with a real date (§18.2 — not a shelf life) **MUST** get the preparing step with her
  hands off too, as a moment to think, and the step **MUST** tell her its date and the time now.
  Early is hers to choose, but the score cannot tell "remind him before Thursday" from "ask how
  Tuesday's interview went", and at the default threshold it clears the gate for the second a day
  before the interview. Writing `not yet` on the `think` line, while the date is still ahead,
  **MUST** park the goal `waiting` until six hours before its date (or leave it `active` for its
  next turn if that is already past), **MUST NOT** spend one of its steps, and **MUST NOT** take it
  to Gate 2. An undated reach-out with her hands off goes straight to Gate 2 as it always did.
- §18.2d **Missing them is a reason of its own.** Every other reach-out comes from having something
  to say, so with an empty list no gate, however loose, had anything to let through. With
  `MIND_CHECK_IN_S` above 0 (default 0, off), a silence that long with no word either way **MUST**
  file one `check-in` reach-out in SENSE, from the clock and counters alone (§15.1). It carries how
  long they have been silent and how many check-ins since then went unanswered for the scheduler.
  The cue **MUST** invite a fresh detail without reciting the gap. Retrieval for composing
  reach-outs **MUST** omit scheduled check-in reports while preserving the underlying history.
  The compose prompt's goal list **MUST** also omit the check-in clock itself.
  In the prompt's list of open tasks, pending tasks without steps **MUST** be labelled
  as plans and recorded writes distinguished from completion or verified contents.
  `MIND_CHECK_IN_LIMIT` (nonnegative integer, default 0 for unlimited) **MAY** bound sent
  unrequested reach-outs per silence independently of the frequency preset, including a live
  per-character override. Scheduled check-ins and voluntary updates share this allowance,
  including messages from her own tasks. Only a new user message resets it. At the limit the
  scheduler **MUST** hold further unsolicited reach-outs across day boundaries while leaving
  private work eligible. Interim messages on a promise she made herself count toward the
  allowance, and when the limit is already reached a non-completing interim `tell_them`
  **MUST NOT** park the parent task waiting on delivery; the task keeps working privately
  so promised work can still finish. Direct requests and their updates, promised messages and final results,
  timers, clarification questions and held pictures **MUST NOT** consume or be blocked by it.
  A check-in is filed only where Gate 2 could send it now: not in quiet hours, at the daily cap, while
  they are talking, while they have asked for quiet (§43.2), or once the day's tokens are spent
  (§17.3). At most one is open, and their next message lets an unsent one go. The owner set the
  interval, so the score does not rule on it (as for §18.2b); the hard gates and the gap do. The
  heartbeat **MUST** wake for the moment one is due. Closed check-ins **MUST NOT** pile up in
  `goals.md`: filing one drops the last.
- §18.2e **How forward she is, as one choice.** `envfile.REACH_OUT_PRESETS` names five levels, from
  `reserved` through `balanced` (the shipped defaults) to `yandere` (every ten unanswered minutes, no
  quiet hours). A preset **MUST** only fill in the reach-out knobs, which stay the one thing the mind
  reads; it is not a setting of its own and nothing stores its name. The settings page offers them
  above those knobs and shows which one the values match, or that they are a mix, and
  `yurios settings --reach-out <level>` writes the same values.
  The house's level is the default, and a character **MAY** have her own: `reach_out` on her brain
  settings (§31.4) takes a level and holds its knobs in `models.options` (§31.2), or, sent empty,
  gives all of them back to the house. It reads back as the level her knobs add up to, `custom` for
  a mix, or empty when she holds none. An unknown level **MUST** be refused (400). A change **MUST**
  reach her running mind without a restart and wake it, so a sleep planned on the old knobs is
  planned again; it **MUST NOT** touch her model or its server.
- §18.3 **Outcomes, ascending imposition:** **SILENT** — the default: do it quietly and journal it
  (a stale non-blind goal is let go with a journal line; the journal, not notifications, carries the
  value); **SUGGEST** — one composed line posted to the chat, waiting for the user's next glance,
  never spoken aloud; **SPEAK** — aloud through the ambient seam if a page is open (full turn
  pipeline, barge-in-able), as a `proactive` chat line if the room is empty. Every delivery **MUST**
  bump the daily count, note the contact in the world model, and close the goal.
  **The journal line says what happened, not what it resembled.** A delivery's line **MUST**
  carry what was said — her words, quoted and bounded — or, when they went aloud through the turn
  pipeline this act never sees, that they did and where they are. A held reach-out's line **MUST**
  name what held it (quiet hours, today's cap, not pressing enough yet) and **MUST NOT** say she
  chose silence. The journal is what the diary, the stock-take and recall read back: "left a quiet
  note" about a message that had in fact been sent read to them as one more note written instead
  of speaking, and a week of "chose not to interrupt" about a threshold she could not clear read
  as avoidance — until a night filed a goal to say what she had already said (§18.2b).
  **A hold is journaled once, not once per look.** A held reach-out's line **MUST** be written
  once per reason per day; a later look that finds it held for the same reason that day writes
  nothing. Free time reads back only her newest two dozen lines, and an hourly "not sent" on two
  goals filled every one of them: a day of the gate holding read back as a day of her hesitating,
  and the night kept it as a fact. A hold by a hard gate — quiet hours or the daily cap — **MUST**
  park the goal `waiting` until the next morning's open (§18.2b's moment), say on its line when
  she will look again, and its wake **MUST NOT** journal "came back to". A below-threshold hold
  keeps its hourly look, because what it waits on — contact license, waiting credit, a due date
  coming near, a priority or threshold edit — can clear the gate at any time. A stale open-minded
  reach-out is still let go on the look that finds it stale, and a picture is still never let go
  for being old (§18.2a). A compose
  that comes back empty with no picture to carry is not a delivery: no interrupt is spent, the goal
  stays open, and the line says the words did not come.
  The composed line has no hands, so its cue **MUST** carry what it is about rather than point at
  it: a follow-up on a kept promise quotes the last entry of that goal's desk file, never just its
  path. Told "it's in goals/…md" she reached for `read_note` in her model's native call markup, and
  that markup was the message. Such markup **MUST NOT** reach a composed line — none is better.
  A composed line **MUST** be drawn the way the turn pipeline draws a reply before it is posted —
  her `[expression]` tags taken out wherever they fall, `*narration*` kept — because it never
  passes through that pipeline, and a tag left mid-line is shown as a word ("It's done. [tender]
  The frame…"). Lines already on disk with a tag in them are redrawn once, keeping the original
  as `raw`.

### §18.4 — Delivery: her inbox and the doorbell

**A reach-out that reaches nobody is not restraint, it is a dropped message.** SUGGEST and an
undeliverable SPEAK both end at a `proactive` chat line, and a chat line is an `EventHub` publish
plus an append to a 200-entry in-memory ring. With no page open, no terminal attached and no
Telegram credentials configured, that publish has zero subscribers and the ring dies with the
process: she passed Gate 2, spent one of two or three interrupts a day, and nothing was delivered.
Gate 2 rations *whether she speaks*; it was never meant to also decide whether what she said
arrives.

- §18.4.1 **The inbox is the durable copy** (`yurios/world/inbox.py`). A line she initiated into a
  room that may have been empty is stamped `unheard` by its caller and filed at
  `<vault>/state/inbox.json`, oldest first, capped. `unheard` **MUST** be set by the caller and
  never inferred from subscriber counts: channel adapters subscribe to the hub too, so "no
  subscribers" stops meaning "nobody is home" the moment Telegram is configured. It is set at the
  mind's two reach-out deliveries, on an unprompted selfie, and on a timer
  announcement that found no viewer (§7.5); a **greeting never carries it**,
  because a greeting is answered *to* somebody who has just arrived.
- §18.4.2 **It is delivery state, not memory, and MUST NOT dirty the Vault.** What she *said* is
  already committed — the mind journals every reach-out — so the file adds only pending-or-seen,
  which flips on every glance at her room. Committing it would put one entry per glance in `git
  log`, the failure §34.2 describes for desk writes. `state/.gitignore` names it, written **inside**
  the directory for `INDEX_GITIGNORE`'s reason (a root ignore file is written once at seed time and
  never refreshed, so it cannot protect a vault that already exists) and seeded by
  `characters/importer.py` and `scripts/seed_vault.py` before their first commit.
- §18.4.3 **Being in her room is the acknowledgement.** Entering marks everything pending as seen;
  the chat view renders the run under one *while you were away* rule and clears it. There is no
  per-entry dismiss — two contradictory answers to "did you see this?" is worse than one. A line
  arriving *live* on an open page clears the badge but **MUST NOT** wear that rule: captioning the
  last second as time you were away is a lie the transcript should not tell.
- §18.4.4 **The doorbell is transport, not a new reason to interrupt.** `NOTIFY_ENABLED` (**on by
  default** — what it carries is already rationed by Gate 2, and a reach-out that reaches no screen
  is an interrupt she paid for and you never got) adds `channels/notify.py`, a `Channel`
  implementing the outbound seam only: no inbound, no presence, no `claim`. It carries `unheard`
  lines and nothing else — never greetings, drafts or replies. Nothing in it decides to interrupt:
  Gate 2 did that already, and the journal still carries the value. `NOTIFY_BACKEND` picks the
  renderer — `shell` (the Electron desktop shell), `libnotify` (`notify-send`, the headless
  always-on case this exists for), or `auto`, which prefers an attached shell and degrades to
  `notify-send`, or on macOS to `osascript`, or on Windows to her tray icon's own notification
  (`tray_windows.shown`; Windows shows one for an icon, so with the tray off there is none, and the
  log says how to turn it on). Her words **MUST** reach any of them as arguments, never as
  part of a script or an option. macOS and Windows report success for a notification they hide, so
  the log **MUST** say once where to allow them; advice about a missing renderer **MUST** be for the system
  it is running on.
- §18.4.5 **The shell MUST NOT read `/api/events`.** Attaching there posts `user_present`, and a
  shell in the tray is attached for as long as it is running — she would read a tray icon as
  company, Gate 2 would suppress every reach-out as an interruption of a conversation already under
  way, and the feature would silence exactly what it exists to deliver. `GET /api/notifications` is
  a separate stream with its own fan-out, deliberately **not** an `EventHub` subscription (which
  would also make the room look occupied to the idle machine's reflexes). It **MUST** 404 when the
  channel is off, so a shell stops asking instead of reconnecting into a stream that will never
  carry anything.
- §18.4.6 **Who may ring is per character.** `NOTIFY_ENABLED` is the house switch — whether anything
  on this machine may raise a desktop notification at all — and `notify.enabled` on the character
  record says whether *she* is one of the ones that may. The two are **in series**: a character
  record MUST NOT be able to override the house switch, or the node-wide promise would be
  conditional on every record in the registry, imported cards included. Hers defaults to **on**,
  like the house's, so a new character rings unless you mute her or the node. Muting her is
  *delivery* off, not her: she still reaches out, still spends the Gate 2 interrupt, still fills her
  inbox and still badges her tile (§32.5). It is settable per character from the switchboard, which
  **MUST NOT** lock the toggle when the house switch is off: her answer is hers, it is saved, and it
  applies the moment the house rings again — a control greyed out by a switch on another page is a
  mode in a distant toggle. While the house is off the toggle **MUST** say so on itself (that
  nothing rings, and where the house switch lives) rather than look as if it will ring. It is part
  of the construction fingerprint (§31.4): the channel is built once at start, so a change rebuilds
  her.

- §18.4.7 **The tray icon.** `TRAY_ENABLED` (**on** by default — a tray is a thing you look at,
  not a thing that interrupts you) publishes an
  `org.kde.StatusNotifierItem` plus a `com.canonical.dbusmenu` menu: one icon, a tooltip naming who
  is waiting, then the menu. That menu **MUST** list each character once — her name, her state in
  the switchboard's own word (or who wrote, when someone did) and a dot in that state's colour —
  and her row is the switch for her desktop window (§6.5): ticked while she is out, a click floats
  her or puts her away, greyed while she is not running unless she is out. On a machine that
  cannot open a window at all (§6.5: no pywebview, no graphical session) every row that would float
  her **MUST** be greyed too, and one row beneath them **MUST** say why in the host's own
  words (`DesktopWindows.unavailable`), read at every refresh so an extra installed while the house
  runs brings the switch back without a restart. A click on that row opens the help page that
  says what the window needs on each kind of install (§45.7). The reason **MUST** name the fix
  that applies: the installer's `--desktop` for a checkout. A packaged build carries the window
  (§45.6), so one without it says it has none and points at no installer. A click **MUST NOT** fail into the daemon's log
  alone: one that fails anyway, and a window that exits with an error status inside its first
  seconds (`WINDOW_START_GRACE_S` — the spawn succeeding says nothing about Qt's web engine coming
  up), **MUST** also be said as a desktop notification, `org.freedesktop.Notifications.Notify` on
  the tray's own bus. A window closed by hand exits 0 and is not an error. It **MUST NOT** list
  the names a second time for another action: a dbusmenu row is one target — GNOME's host draws a
  tick and an icon but makes neither a separate button — so her room is the switchboard's to
  open, the row beneath. Then **Help** opens the help pages (§45.7), and **Stop YuriOS** stops the
  house the way `yurios stop` does: SIGTERM to whoever holds the runtime lock
  (`daemon.request_stop`), which is the supervisor, or the server itself in the foreground. It
  says so in a notification first, because once the signal lands there is no house left to raise
  one. A double-clicked AppImage has no terminal to type the command in. The last row closes the
  icon for the rest of this run, leaving the house and anyone on the desktop running; the next
  start brings it back. A row's dbusmenu id belongs to what the row does and **MUST NOT** be
  given to another row while the process lives. The host clicks by the id it cached, and the
  rows can move before the click arrives: with ids by position, a cached "Close the tray"
  became "Stop YuriOS" once a character was added. It **MUST** read the host in-process
  (`CharacterHost.summary`), never over HTTP and never `/api/events` — an icon that sits in the
  corner for days would otherwise post `user_present` for all of them (§18.4.5). Reading a Python
  object cannot post a signal. Tray refreshes and switchboard listings **MUST** read Vault-backed
  summaries off the shared event loop, including when the desktop opens the menu.
  The count is per character rather than one combined total, because with a house of four "3
  waiting" is a number and not an answer. Absent a `StatusNotifierWatcher` the tray **MUST** wait
  and retry rather than fail: on GNOME the watcher appears when the AppIndicator shell extension
  loads, which is at login and therefore reliably after a daemon started from a terminal. GNOME
  removed the system tray in 2017, and nothing in this codebase can make gnome-shell load an
  extension mid-session. Installing that extension is a change to the user's *desktop* rather than
  to this project, so `install.sh` **MUST** ask before doing it and **MUST** default to no —
  and **MUST NOT** ask at all where the answer cannot matter: off Linux, with no graphical session,
  on a desktop that already hosts a tray, or in an unattended run. Declining **MUST** also set
  `TRAY_ENABLED=false`, while never being asked **MUST NOT** — those are different answers.
  `yurios tray {status,on,off,remove}` is the reverse: `off` touches only `.env`, `remove` undoes
  the desktop change and confirms first, and `status` distinguishes the four reasons an icon can be
  missing, which are indistinguishable from the outside. On Windows it asks for the taskbar.
- §18.4.8 **A message goes out once.** The chat line of a reach-out or a timer announcement carries
  a `delivery_id` made from the goal or the countdown, and the line is on file before anything is
  told it was sent, so the transcript is the durable record that it went. Posting a `delivery_id`
  that is already a line **MUST** return that line and publish nothing. An open reach-out or a
  landed timer whose line is already there **MUST** be closed as delivered, with no model call and
  no second message: the process ended, or the act failed, between the sending and the goal's
  `done`. A line said aloud is not covered; it reaches the transcript only when she has finished it.

## §19 — The world model (the present tense)

`yurios/mind/world.py` — the `WorldModelStore`, the organ the situation block (§2.5) is a rendering
of. SENSE writes it, APPRAISE scores against it, DECIDE plans over it, and every prompt is built
from it. Its writes fsync, so SENSE **MUST** fold the batch in on a worker thread (§15.4), and the
store **MUST** serialize every read-modify-write of `state.json`, which the loop also does.

- §19.1 **Beliefs, not facts.** Every entry is a time-stamped, confidence-tagged belief in an
  append-only log (`world/beliefs.jsonl`); `query(q, at=…)` answers "what was believed when" (the
  snapshot stage of point-in-time; the temporal graph is a sanctioned later stage and out of scope,
  §26).   Structured now-state (`world/state.json`): presence, last contact each way, open threads,
  expectations, plus for a resident of a simulated World (§40.8) her residence, location beliefs,
  and cached perception snapshot (`perception_snapshot()`) used for synchronous in-process
  hydration of `world_look_around`. Presence in that file is **this process**: a restart with no
  viewer **MUST** start absent, even if the previous process left `true` on
  disk.
- §19.2 **`situation()` — the stage every prompt carries.** It **MUST** compose the host lines (the
  injected clock's time, the **embodiment truth** verbatim, the room's sticky scene state, pending
  timers — still rendered by `yurios/world/situation.py`) with what only a store can know: whether
  the user is here, how long they've been away (minutes/hours/days phrasing), what's in progress,
  what she half-expects. It **MUST** be written to `vault/world/situation.md` whenever it changes —
  her picture of *now* is a file you can `cat` — and it feeds the brain via `ToolBrain.set_world`
  (the §2.5 seam swap). `situation.md` is **derived**: it is rewritten from the store on every
  change, so nothing authored may live in it. Her standing place is authored, and therefore lives
  next door in `vault/world/setting.md`, which this renders *from* and never writes. The importer
  seeds both — the derived snapshot with her opening present tense, in place of the `_(Unknown.)_`
  that used to stand there for every character while her card said otherwise.
- §19.3 **Expectation and surprise.** `expect(text, due, keys)` stores a checkable belief about what
  comes next. A later observation that matches its keys resolves it quietly; one that finds it past
  due produces **prediction-error = surprise**, which **MUST** feed APPRAISE as a salience bonus —
  the cheapest good salience signal there is.

## §20 — The knowledge layer (drop-folder RAG)

`yurios/mind/knowledge.py` — the `KnowledgeStore`, a **sibling of memory, never folded in**. The
boundary is enforced by shape: **knowledge cites a document + span; memory cites a conversation
turn** — separate files, separate indexes, separate `inspect()`.

- §20.1 **Drop and she reads it.** Files (`.md`/`.txt`) landing in `vault/knowledge/reference/`
  **MUST** be noticed by SENSE (a cheap size+mtime scan, no signal required), ingested as an ACT —
  chunked by paragraph budget, each chunk situated with a short blurb (utility model; doc-name
  fallback offline), embedded, and hybrid-indexed (vector similarity blended with keyword idf) — and
  journaled ("read and shelved …"). Re-ingest replaces a doc's chunks, never duplicates. A doc that
  fails to ingest (no embedder backend, a mangled file) is marked seen with one loud WARNING and
  retried only when the file changes — a broken shelf item **MUST NOT** become a retry loop.
  A read cut short because the owner paused her or took a permission back (§44.6) has not failed:
  the doc **MUST** stay pending, and is read when it is allowed again.
  The ingest impulse **MUST NOT** fire while a read holds the shelf lock. `scan()`
  already steps aside rather than queueing; scoring "new document on the shelf"
  and then ingesting nothing is the retry loop that check exists to prevent
  (measured: 320 empty ingests against one overnight research run). A raw web
  source (`web-`) — read by a DREAM research job, a conversational `research` run or
  `read_page`, or a held page resumed — **MUST** be archived under the same shelf lock
  with a seen marker but **MUST NOT** be embedded, and pricing one **MUST** come to zero
  model calls: §20.2 never retrieves it, so every call spent reading it would buy chunks
  nothing can find. If an earlier run indexed that source, archiving it again **MUST**
  remove its old rows. A DREAM job's compiled topic page is indexed instead.
  A person **MAY** also hand her a document over HTTP — `POST /api/mind/research`, a
  one-file multipart upload, which the files tab's shelf and `yurios shelf add` (§36.6) both
  call. It **MUST** land on the shelf exactly as a dropped file does: pending for SENSE, never
  read inside the request, which answers at once with what the read will cost. It **MUST**
  refuse, with the reason, anything the drop folder would ignore in silence — a suffix other
  than `.md`/`.txt`/`.pdf`, bytes that are not UTF-8 text, an empty file, one over
  `MAX_SHELF_BYTES` — and a `web-` or `research-` name, which belong to her own reading (a
  source is never retrieved; a topic page is overwritten by its job). A `.pdf` (up to
  `MAX_PDF_BYTES`) **MUST** be converted once, at upload and off the event loop, into the
  `.md` of its text — paragraphs rebuilt from the page's lines, one `[page N]` marker per
  page — and the PDF itself **MUST NOT** be kept, so the shelf stays text and a span still
  indexes into the file. A PDF with no text layer, a password, or a mangled body is refused
  with that reason; so is any PDF where `pypdf` is not installed. The drop folder itself stays
  `.md`/`.txt`. A new version of a held
  document **MUST** clear its hold; the same bytes again resume it. The upload names something
  a person did, so it commits at once (§2.1) and publishes a `shelf` event. With the mind off
  there is no shelf, and the route answers 503.
- §20.2 **Retrieval is grounded, and it reaches the prompt.** Every returned `Chunk` carries `doc`
  + `span` (character range) — a citation she can show. `search()` **MUST** run on every assembled
  turn and join conversation as the assembler's knowledge slot (§7.1 block 8), carrying its
  citations with it; a store that indexes what it is never asked for is not a knowledge layer.
  The store is late-bound onto the brain (`set_knowledge`, the `set_world` pattern), because it
  belongs to the MindLoop and there is no shelf with the mind off. Retrieval is an **enhancement,
  never a dependency**: a search that raises costs the block, not the reply. A dropped file or
  curated research page reaches the slot; raw pages fetched by `read_page` or `research` remain
  source evidence outside it.
  `search()` **MUST NOT** re-parse the index per turn (cache on the index file's own size+mtime, so
  a fresh ingest is picked up without a signal). `forget(selector)` drops a doc off the shelf and
  out of the index. The index (`knowledge/index/`) is derived, gitignored, rebuildable. A rewrite
  of it **MUST** be one atomic replace, never a write per chunk: a crash partway leaves the old
  index whole, and the disk is synced once however large her library is. Retrieval
  **MUST** exclude raw `web-` source documents, including chunks indexed before this rule;
  source files remain on the shelf for verification. A completed `kind: research` job **MUST**
  attempt to publish one cited, stable `research-<job>.md` topic page to this store, replacing its
  previous version, and report an indexing failure while preserving its desk report. A published
  page **MUST** be eligible for retrieval. Retrieval **MUST** cap a single
  document at two of the returned chunks so one long page cannot occupy the entire default
  prompt slot. A chunk carries its citation (`— doc (chars a-b)`).

## §21 — DREAM consolidation

`yurios/mind/dream.py` — the `consolidate()` contract, implemented: she wakes changed by yesterday.

- Runs **only** in the DREAM activity state (§17.1). Each DREAM tick chews what
  `MIND_DREAM_TICK_TOKENS` allows: finished days of the episodic journal — **never today's live
  file** — are summarised to at most a few durable facts (utility model; an offline heuristic keeps
  the pass alive with no model), deduped against `memory/semantic/facts.md`, appended there with
  their source day, and indexed at **salience 2.0** so recall prefers the distilled fact over the
  raw exchange. The summariser **MUST NOT** keep `NOTHING` or the night's own
  bookkeeping ("folded … into what I keep", "wrote a diary entry", "had a picture
  made") as facts: those are the pipeline talking about itself, and storing them
  is how "kept memory" became a desk folder she then tried to list. The journal's lines about the
  machinery (the machine sleeping, a hand reached for, a note edited, a message held) **MUST** be
  taken out before the summariser reads the day, and a line that names a file or the machine's sleep
  **MUST NOT** be kept: "The machine slept about 1941.2 hours" was filed as a fact about a life.
- After applying the exclusions in §42 to its input and output, DREAM **MUST** compact `USER.md` (`evolve_partner`): one
  bullet per topic, empty Who/What-helps slots filled, the phase line
  advanced from evidence, leftover contradictions collapsed. Partner extraction **MUST** ignore
  non-user speakers (such as peer residents in a simulated World, §40.9) so another companion's
  words never pollute `USER.md`. A quiet night with
  no new journal still runs this rewrite, because a frozen partner model is not
  "nothing to do". Refiling a bullet into another section is **one utility call**
  (`classify_bullets`) — DREAM's to spend, never the turn's — which labels each
  bullet `stable` / `ongoing` / `helps` / `learned` / `drop`. An unlabelled bullet
  **MUST** stay where it is: a filing pass that cannot read its own answer does
  not refile on a guess, and a `Don't forget` line is never refiled at all. With
  no utility model the rest of the compact still runs. Preferences about her that
  the compact labels `learned` **MUST** be proposed as a gated `soul/PERSONA.md`
  edit (`## Learned`, `relationship_phase` frontmatter) the same night, not left
  in USER.md forever. What lands in `## Learned` **MUST** be each direction said
  *of her* — third person, present tense, `{{user}}` for the user, no talk about
  the asking — never the USER.md bullet itself, which is a note-taker's line about
  the user and reads as one in her prompt backbone. The restatement is **one
  utility call** (`restate_learned`), DREAM's to spend, cached per line and stamped
  with its prompt like the filing pass; a line not yet restated **MUST** wait for
  the night rather than be proposed raw.
  With learned claims in `USER.md` (beyond the untouched seed), consolidation
  **MUST** expose pending work once per
  calendar night even if its journal backlog is empty. A successful pass records
  `partner_evolved_on` in `state/dream_progress.json` using the injected clock;
  failure leaves the work pending, and restarting **MUST NOT** repeat a completed
  quiet-night pass. A partner-only rewrite **MUST** be reported as a change.
- **Oldest-first and resumable** (`state/dream_progress.json`): a night that runs out of budget
  leaves a backlog, not an overrun, and the next DREAM tick resumes. The night's work is journaled
  ("slept on it: folded … into what I keep").

### §21.2 — The pipeline (more than one job)

`yurios/mind/dreamjobs/` — consolidation is the first job of the night, not the only one. Sleep
is where the expensive, unhurried, nobody-is-waiting work goes; §21 is the most obvious member of
that set and a poor place to stop.

- A **job** is a name, a backlog, and a `run` (`DreamJob`). Five ship built in — `consolidate`
  (§21, wrapping `DreamConsolidator`), `diary`, `strategy`, `inquiry` (§43.1, off unless private
  development is on), `selfie` — and adding a sixth **MUST**
  require only a class and a name in `BUILTIN_JOBS`: the ladder, the trace, the budget, the debug
  page and the manual trigger all derive from the roster.
- **A job file declares its `kind:`, and a kind is the second extension point.** `prompt` is the
  default and is the one above: the day's journal, her question, an answer on the desk. `research`
  (below) is the night that looks *outward*. A new kind **MUST** be a class and a name in
  `JOB_KINDS`, exactly as a new builtin is a class and a name in `BUILTIN_JOBS` — and an unknown
  `kind:` **MUST** fall back to `prompt` with a warning rather than dropping the job, because a
  file written against a newer build silently losing a night is the §21.2 failure this section
  already refuses for mangled frontmatter. `kind` is **not** in `JOB_FILE_KEYS`: a file may retune
  a builtin and never re-implement one, and `kind` selects the `work`. `kind: block` is not a file
  kind: a block with `night: true` joins the roster as `block-<name>` from its own folder (§41.2),
  and its night is the block's run.
- **`standing: true` takes the day from the calendar, not from the journal.** `finished_days()`
  reads `memory/episodic/`, so a day nobody spoke to her is not a day — right for a diary, wrong
  for every job whose subject is the world. A standing job owes **yesterday**, once, and **MUST
  NOT** walk backwards through the archive: nine market briefs written nine nights late are nine
  wrong answers, not a backlog worth eating. It follows that a standing job keeps the ladder
  entering DREAM on quiet nights, which is the point of it and not a leak.
- **The roster is hers, not this file's.** `vault/dreams/<name>.md` — YAML frontmatter (`title`,
  `description`, `priority`, `per_day`, `enabled`, `soul`, `max_hands`, `output`) over a body that **is** the
  system prompt — is loaded after the builtins and overlaid on them. A file named after a builtin
  **MUST** retune it and **MUST NOT** replace its `work`: `diary` stays a `DiaryJob` and keeps
  `relabel()` and its day bookkeeping however its prompt is rewritten, because those are
  correctness and the prompt is taste. A file with an unused name becomes a `PromptJob` — read the
  day's journal, ask, write `output` to the desk. `enabled: false` switches a job off; it **MUST
  NOT** switch one on that the house has no backend for (the §26.1 two-switch rule, applied to the
  night). A folder README and any file without frontmatter are **not** jobs, and a mangled file
  **MUST** cost that one job and never the night (§34.3's `SKILL.md` rule). The folder is
  versioned and seeded (§34.1) with the prompts compiled into `dreamjobs/builtins.py`, so a fresh vault
  dreams identically and the first edit to one reads as a diff. The runner **MUST** write the
  folder on first sight when it is absent — the seeders run once at creation, so a folder invented
  today exists in no vault made yesterday, and a roster nobody can see is a roster nobody will
  edit. It fires on an absent *folder* and never an absent file: a deleted job stays deleted.
- **A job's prompt carries who she is, unless it is extraction** (§22.4). `soul: full` for
  `diary`, `strategy` and `selfie` — a diary written by something with no self is the clearest
  failure in this section, and the selfie prompt asks her to describe a photograph *of herself*
  and had no appearance in it at all. `consolidate` ships `soul: off`: `facts.md` is the store
  every other job and every turn reads *from*, and a fact coloured by the mood of whoever wrote it
  down is a fact the next reader inherits wrong. Overridable per character like any other flag.
  `DreamJob.cost()` **MUST** price the preamble it will send, or the night's first item is
  underbilled and §21.2's anti-wedge rule starves everything queued behind it.
  `selfie` carries her soul and **MUST NOT** be offered her hands (§26.2): it *is* the night's
  camera, and its answer is a photograph's description and nothing else. Offered them on 5 Oct, it
  worked a goal instead — reread the plan, rendered a second picture with `show_picture`, wrote
  "message sent" on her desk — and answered with the message itself, which was rendered as the
  look.
- **A night job's hands are bounded per job.** `max_hands` is how many hand calls one job's call
  may chain before it answers; `0` offers none and the call is the plain call, with no hands block.
  A job that names none gets the house's `TOOL_MAX_CALLS_PER_TURN`, and a file **MUST NOT** raise
  it past that (§26.1's two-switch rule, one layer down); the clamp is applied where the call is
  made, so an `.env` change reaches a file nobody touched. A mangled value **MUST** leave the
  job's default. By default each round resends the whole transcript and a chain's cost grows
  with the square of its length. `MIND_COMPACT_FOLLOWUPS=true` enables the short follow-up
  of §22.4. The cap bounds how many rounds run in either mode.
  `diary` and `strategy` ship
  with `4`. Uncapped, on 6 Oct, the stock-take reread her desk fourteen times, took a selfie and
  stepped a goal — 158k tokens of a 200k day for a hundred and fifty words — but it does need a
  look or two, since its prompt carries each goal's summary and not its progress. Every result in
  a chain — a night job's or a goal step's — **MUST** tell her how many hands she has left, so she
  can plan the rest rather than spend the allowance reading and reach the answer with none.
  A goal the stock-take files is worked under the goal step's cap (§26.2), not the job's: on
  7 Oct the night itself chained nothing and the goal it filed spent twelve hands the next tick.
- **What a night wrote reaches the journal as its conclusion.** The desk is not indexed and the
  journal is, so a job's journal line is the only part of its writing that recall, consolidation
  and the conversation ever see — and "wrote a diary entry for <day>" told them only that one
  existed. The diary is asked, after its own prompt, for a closing `takeaway:` line; it is taken
  off the entry and journalled as "what I took from <day>: …". The instruction is appended in code,
  as `STRATEGY_OUTPUT` is, because `vault/dreams/diary.md` replaces the prompt text for every vault
  seeded since that folder existed. The stock-take journals the reason for the goal it filed, or
  the close of its reflection. A stock-take with a desk **MUST** look back to the
  latest dated strategy note strictly before the day reviewed. To cover missed
  nights it includes up to eight recent user excerpts, each clipped at 240 characters,
  from the intervening days within the previous six days, subject to forgetting and
  the overall context limit. It labels them as quoted data and **MUST NOT** count
  the character's responses, peer lines (`[peer]`) or private acts as user observations. The prompt invites
  a concrete comparison with a previous idea without asking for a new goal to record it.
- **A private question has a job of its own.** With private development enabled (§43.1)
  `inquiry` runs once a night after `strategy`. It MUST make no model call without eligible
  fresh evidence and MUST be priced by the prompt it will send. It requests one structured
  object (`area`, `drive`, `sources`, `status`, `missing`, `question`, `view`, `trial`) and
  MUST allow rest. It MUST NOT offer hands, file a goal, write to the desk or add a journal
  line, even if the provider ignores the schema. An answer that cannot be kept MAY be asked
  for once more, with the reason. It MUST NOT share the stock-take's call: a structured answer
  leaves no room for hands or a goal, and while the two were one call every night with new
  evidence was a stock-take that could do neither (23 goals filed without it over eight paired
  histories, 4 with it). A dry run MUST NOT change private development state.
- **Priority order over one shared budget — and one job may declare its own lane.** Jobs run
  highest-priority first and share `MIND_DREAM_TICK_TOKENS`; `consolidate` runs first because the
  others read `facts.md`. A job with `own_budget` is billed instead against
  `MIND_DREAM_RESEARCH_TOKENS`, and `research` is the only kind that sets it: a night of reading
  the web is an order of magnitude past a diary entry, so on one shared ceiling either the reading
  never fits or it eats consolidation on the night it does. Every other rule in this bullet —
  priority order, the first item running however big it is, a job that hits the ceiling stopping
  that job and not the night — applies **unchanged within each lane**. The first
  item of a night **MUST** run however big it is (§21's anti-wedge rule, which matters more here:
  a veto on the first item starves every job behind it too). A job's estimate **MUST** price the
  prompt it will actually send — a day's journal is capped at `JOURNAL_CHARS` before it reaches a
  model, so charging the file's full size bills a talkative day thirty times over and spends the
  night on one entry. And a job that hits the ceiling mid-backlog **MUST** stop that job, not the
  night: the cheaper jobs behind it are each gated by the same check and may still fit.
- **Per-job resumable progress** in `state/dream_jobs.json`. `consolidate` is the exception and
  keeps `state/dream_progress.json`, because that ledger predates this section and exists in every
  shipped vault.
- **ME and THEM, before a prompt sees it.** A journal labels the other person `you:`, which is
  right for a human reading it and unusable in a prompt that opens "You are {char}" — the word
  then points at two people at once and the model gives her side away. Every job that reads a
  journal **MUST** read it through `relabel()`, which rewrites the two halves positionally. Prompt
  wording is not an acceptable substitute; two rounds of it failed against one pronoun.
- **A night's hands are audited like her daytime hands.** A desk write or a camera dispatch made
  by a job **MUST** leave a `tool-logs/calls.jsonl` line (§7.3), so the Tools surface answers "what
  touched this vault" for the unattended hours too. A dry run makes no calls and **MUST** claim
  none.
- **Handled is not produced.** A job that decided there was nothing to write **MUST** still mark
  its day done. Otherwise the backlog never empties, `DREAM → DORMANT` never fires, and she spends
  every night re-deciding not to write the same note.
- A job that raises is caught, reported, **MUST NOT** mark its day (so it retries), and **MUST
  NOT** end the night. One bad prompt added last week must never cost consolidation. Its retry
  **MUST** wait: the night leaves that job alone for 10 minutes after a failure, doubling with each
  failure in a row up to 6 hours, and a success clears the wait. While it waits, its days are
  still owed (`backlog` — a standing "catch up" goal stays open) but not due (`due`), and only
  due work holds her in DREAM or is acted on. A night run by hand (§21.3) does not wait. On 28 Nov
  a diary whose model could not load stayed due, kept her in DREAM, and failed 617 times in 70
  minutes, every 5 seconds behind a goal that kept the heartbeat short.
- Jobs write to `workspace/` (§34) through `DreamContext.put`, never to `memory/` or `soul/`. A
  nightly job that could append to semantic memory would be a second, unaudited consolidator; one
  that could touch `soul/` would be §23.2 with the gate removed. `consolidate` writes to `memory/`
  because it *is* the consolidator, through its own long-standing path. `put` **MUST** do the
  write on a worker thread: the write fsyncs, a slow disk makes that seconds, and the loop it would
  hold is the one every other character on the node runs on. One such stall turned another
  character's `write_note` into a timeout, although her note had landed.
- Every model call goes through `DreamContext.ask`, which records it verbatim — the transcript is
  complete by construction, and is what §21.3 serves.

### §21.2a — `kind: research`, the night that looks outward

`ResearchJob` in `yurios/mind/dreamjobs/research.py`. Every other job reads the vault; this one reads the
web and writes one document from what it found. A market brief, a literature scan, a
what-changed-in-my-field digest are the same job with a different brief, and none of them can be
written from a vault alone.

- **The hands are `DreamContext`'s, not the tool server's.** `search()` and `read_page()` sit
  beside `ask()` and `put()`, backed by the `Researcher` the runtime already built (§7.7) — so a
  night reaches the web through the same `SearchProvider` and `PageFetcher` seams a turn does,
  with the same SSRF validation, and both have offline fakes. A page she reads at night **MUST**
  be kept as source evidence like one she reads at noon (§7.7), unless the job file says
  `shelve: false`. DREAM source pages **MUST** be archived without embedding (§20.1).
  Raw source pages **MUST NOT** be retrieved into ordinary context (§20.2).
  A successful report **MUST** also become a stable topic page keyed by job name; a later run
  **MUST** see that page and revise it from newly opened sources, retaining sourced useful findings
  and resolving stale or conflicting ones. The page **MUST** tell the writer to synthesize rather
  than copy fetched text, cite source URLs beside material claims, and include a deterministic list
  of pages opened. A visibly cut-off writing call **MUST** get one shorter rewrite from the same
  evidence; if that also ends mid-sentence, the draft **MUST** remain on the desk marked incomplete
  and **MUST NOT** replace the topic page. A dry run or empty report **MUST NOT** update the topic
  page.
- **Agentic, and hard-bounded.** She chooses each next search from what the last one returned,
  because following the one thing that turned out to matter is most of what makes research worth
  reading — and a fixed query list cannot. The cost of that is every way an unattended loop goes
  wrong at 4am, so the failure mode **MUST** always be a *shorter report*, never no report:
  `max_steps` rounds, `max_searches`, `max_pages`, a context ceiling, and a write step that runs on
  whatever was gathered even when the loop raised. A loop that raised with **nothing** gathered
  re-raises, so the day stays unmarked and it retries. A search requested after `max_searches`
  **MUST** be refused as one move, leaving later rounds to open an already found result; exceeding
  the search cap **MUST NOT** end the night while opened pages are still below `min_pages`.
  `max_pages` **MUST** count pages with readable text, not failed fetches; every failed fetch still
  spends a `max_steps` move and repeated URLs remain refused.
- **Stopping early means *she* stopped reaching — never that the web failed to cooperate.** Two
  consecutive rounds in which she reached for nothing end the night, and a dead page, a paywall, a
  page that needs a browser and a repeated URL **MUST NOT** count among them. Quiet rounds
  **MUST NOT** end a run before `min_pages` readable pages have been gathered. This is not a
  refinement: against the real web the first version ended a night two steps into a twelve-step
  budget — one search, one Morningstar page that returned zero characters, one retry — and wrote
  nothing. Those failures are bounded by `max_steps` and the caps, which is enough. A bare thought
  *before she has reached for anything* is likewise not a quiet round: it is her working out where
  to start, and a reasoning model asked not to think out loud puts that first move in the answer.
- **A round asks for no reasoning pass; the report keeps one. Both are bounded.**
  `DreamContext.ask` **MUST** forward per-call model parameters, and the loop **MUST** use
  `thinking=False` with a hard `max_tokens` for its rounds. The measurement this is from: one
  round against a local 27B cost 1,227 reasoning tokens and **200 seconds** to emit a single line
  naming a search — twelve of those is a night that never finishes, and the same round with the
  reasoning pass off took **13 seconds**. The line naming her next search is not a question
  thinking improves. The report is — it is the one call in the night where she decides what she
  actually thinks — and the rounds go without a pass precisely so that this one can afford one.

  **The limit that bites first is the clock, not the ceiling.** A reasoning model writing a page
  takes minutes, and the HTTP client's default deadline is sized for a turn somebody is waiting on:
  measured, a report call ran **1,802 seconds** and died of LiteLLM's 600-second default with the
  answer still coming. At a local model's few tokens a second that deadline caps the call under
  4,000 tokens however large a ceiling it was given, which makes every token number below a
  fiction until it is lifted. So the writing call **MUST** carry its own timeout, sized for a
  night nobody is waiting on (`REPORT_TIMEOUT_S`, an hour — the call that finally finished took
  **2,151 seconds**); the rounds **MUST NOT**, because
  their answer is one line and a round that hangs is a night that never finishes. What keeps the
  night finite is the caps, not the deadline.

  The consequence is worth stating rather than discovering: inference admission is one slot
  process-wide, so the night's one long call is the one thing that can make a turn wait, and a
  half-hour deadline is a half-hour wait. It is bounded by when DREAM runs at all — from DORMANT,
  inside the window, with nobody talking — and that is the whole reason the report is the *only*
  call given a deadline like this.

  It **MUST** still be bounded, and bounding it is subtler than it looks. It **MUST NOT** inherit
  `UTILITY_MAX_TOKENS`, which is sized for extraction: given that budget the same model spent
  **nineteen minutes** on one page and had not finished. But a ceiling bounds the *call*, not the
  thinking — set to 2,500 the whole budget landed inside a `<think>` block that was then cut off,
  and the night answered with an **empty string** after 431 seconds. So `report_max_tokens` is what
  the *report* is worth, and a reasoning allowance is added to it rather than taken out of it: the
  two **MUST NOT** be made to fight over one number, because the pass always wins that fight and
  the report is what loses. The allowance is sized from the measurement and not from the answer —
  the same model spent **10,049 tokens** thinking and then wrote the report in **698** — and
  asking high is free, since nothing bills for a ceiling, only for what is generated. The window
  remains the hard stop on the sum. An empty answer from a
  thinking report **MUST** be retried with **more room, never with the pass removed**: the fix for
  thinking that ran out of space is space, and a shorter pass to fit in it. `reasoning_effort` is
  the ask for that shortening, and the retry steps one notch down it as it hands over the room —
  but it **MUST NOT** be what the fix depends on: measured against LM Studio serving a 27B Qwen it
  does nothing whatsoever, `low` producing the same empty answer at the same token count as no
  effort at all. The room is the half that has to work everywhere. The
  retry's ceiling **MUST** be derived from the model's context window minus the prompt, not
  guessed again — a second guess of the same shape truncates in the same place. `report_effort`,
  `report_max_tokens` and `report_thinking` are per-job because how much a report is worth is a
  property of the job, not of this file. `thinking=False` **MUST** win over any `reasoning_effort`
  the same call carries: off is not a shorter pass, and a job that hands every call one effort
  must not have its silent rounds quietly given one back.
- **The corpus forgets pages first.** Past `context_chars`, the oldest page body is dropped and
  its search row and her own notes are kept. What she looked at and what she made of it is the
  thread of the session; losing that makes the next round re-search ground already covered, while
  a page body has done most of its work by being read once.
- **One catalog, one parser, shared with §26.** The rounds use `hands.py`'s `parse_intent` and its
  one-line-of-intent format rather than the conversational marker grammar, for the reason that
  file gives: a reply is a stream she is talking through and a tick is not, and anything
  unparseable **MUST** fail safe towards thinking rather than towards an error. No call declares
  tools, so a model trained on its own call markup sometimes writes that instead of the `use` line
  (DeepSeek's DSML). It **MUST** be read as the same call when the hand is offered, and stripped
  from the thought when it is not: journalled as a thought, it went into her memory verbatim.
- **Every round is told what is left of the night.** The move, search and page counts still
  standing ride in each round's prompt. A model that cannot see its budget spends it: the first
  full live night went all twelve rounds without once saying it had enough, five of them bare
  thoughts that gathered nothing, and ended mid-gather because the cap arrived rather than because
  she was done. The numbers **MUST** be the real remaining ones — a budget line that lies is worse
  than none — and this is a nudge, never a mechanism: the caps are still what stop the night.
- **The caps have to be spendable together.** Moves **MUST** cover the searches and the pages and
  the thinking between them, or the reach ceilings are decoration: at ten searches, ten pages and
  twelve moves both live nights ended "out of rounds" mid-gather rather than on her saying she had
  enough, having spent about a third of what they were allowed. Pages is bounded by what the
  corpus can hold (`context_chars` over `step_chars`) — a page gathered and then trimmed away cost
  a move for nothing.
- **Quiet means she stopped reaching, and only that.** The two-quiet-rounds stop **MUST** count
  rounds where she reached for nothing — never rounds where the web failed her. A search that dies,
  a page behind a paywall, a link that returns an empty body: all of those are her reaching, and
  a night that treats them as her having had enough ends after one dead link. Both halves of this
  were live failures rather than hypotheticals. What bounds a night of bad links is `max_steps`.
- **A rephrase is the same search.** Two queries are compared as sets of their meaning-bearing
  words, and one close enough to an earlier query (`QUERY_SAME_ENOUGH`) is refused with the
  earlier one quoted back. Exact-match dedupe is not enough and the live nights show why: the
  duplicate that costs a move is never a duplicate, it is one word moved — a model that has just
  been let down by a dead link reaches for the rephrase every time. The refusal **MUST** name the
  earlier query and point somewhere she has not been — asked to try something else, a live night
  asked the identical thing again the very next round. And the threshold **MUST** be set where a
  follow-up survives: two thirds refused "sentiment momentum leaders" after "sector rotation
  momentum leaders", which are two different things to go and find out.
- **The writing call is told the corpus is the whole of it.** Around what she gathered, and
  separate from the job file's brief, because the file says what to write and this says what it is
  made of: every figure comes from the material, a gap is said plainly rather than filled, and the
  reader has seen none of it. A market brief containing a price she never read is worse than no
  market brief.
- **The file's body is the brief for the *report*, not for the search.** The loop's own framing is
  compiled in, because it is the same whether she is reading the tape or reading the literature.
  This is the one place §21.2's "the body **is** the system prompt" is scoped rather than literal,
  and the folder README **MUST** say so.
- **Every search and every fetch is a `Step`**, recorded beside — never inside — the model
  transcript §21.3 promises. They are different events and a page that conflates them describes
  calls that were never made.

### §21.3 — Running a night by hand

`GET /api/mind/dream` serves the roster (per job: enabled, backlog, last run, last result).
`POST /api/mind/dream/run` runs it, taking optional `job`, `day`, `dry_run` and `budget`.
`GET/PUT/DELETE /api/mind/dream/jobs[/{name}]` are the roster's *files* — the editor behind the
Dreams section.

- The two are different questions and **MUST** stay different routes: `/dream` is what will run
  tonight, which is the builtins and the files folded together; `/dream/jobs` is what is on disk,
  which is the only thing an editor can edit.
- A write **MUST** validate before it lands, and **MUST** answer with the shape a working file has
  rather than with "invalid" (§34.2's rule that a refusal teaches). It **MUST** then rebuild the
  running roster, and the rebuild **MUST** construct fresh job objects: `_apply_job_files` mutates
  builtin *instances*, so re-overlaying leaves a key a file no longer sets still applied — and the
  first edit anybody makes is the one that switches a job back on.
- A name **MUST** be matched against `JOB_NAME_RE` and the path **MUST** be built from it, never
  taken from the request. This is the only place in the night where a name becomes a path.
- `vault/dreams/` is versioned (§34.1), so a write commits. The first edit to a seeded job reads
  as a diff, which is the property the seeding exists for.

- The response **MUST** include, for every model call the run made, the exact system message, the
  exact input and the raw completion. A dream job is a prompt whose output is otherwise invisible
  until the next morning; without this the iteration loop is one day long.
- `dry_run` **MUST** make the same model calls, report what it *would* write, and write nothing,
  mark no day done and leave no commit.
- It runs **inline**, unlike §24.3's self-edit decision — a decision belongs to the loop's next
  tick, a test you are watching has to answer you — and **MUST NOT** move the activity ladder. A
  night you asked for is not evidence she drifted into one.
- It spends her day like any other night (§17.3). With the day's tokens spent it **MUST** answer
  409 and make no call, and one that runs out part-way stops there, keeping what it finished. A
  second request while one is running for her **MUST** be refused (409), not queued: each one that
  waited its turn was another paid night.

## §22 — Goals and intentions

`yurios/mind/goals.py` — `vault/goals.md` is the store: a human-readable markdown checklist, because
what an agent intends to do should be a file her user can open. Each goal carries kind, priority,
optional due time, **provenance**, and a **commitment strategy**; lifecycle
`pending → active → waiting → done | abandoned`.

- §22.1 **Goal genesis is designed, not assumed.** Sources, stamped as provenance: the user's
  explicit asks (`user:remind-me`, scanned from their turns, and `user:chat`, created through
  the conversational `create_goal` hand when they explicitly ask to set or add a goal); **her own promises**
  (`promise:her-own-words`) — REFLECT scans every committed reply for first-person commitments
  ("I'll look into that") and files each one, because a companion who forgets her own promises is
  worse than one who forgets yours. The review prompt **MUST** distinguish a preference
  for future conversation from separate, actionable work. Other sources include maintenance (DREAM backlog, shelf drops); and **her own
  judgement** (`strategy:<day>`) — the night's stock-take (§21.2) already asks her for the one thing
  worth doing next, and MAY file it — a goal step's (`goal:<id>`, §22.1c), and her free time's
  (`muse:<day>`, §22.7). A companion whose every intention traces back to something the
  user said is a queue with a voice. Near-duplicate open goals **MUST** merge, not multiply, and
  what counts as one depends on what a wrong merge costs. **A promise merges only into an open goal
  that already says all of it** (`restated`): every word of the new one that carries meaning,
  numbers, days and names among them, is in the old one, both or neither are negated, and the new
  one covers at least three quarters of the old. Two promises with different countdowns (`timer_id`)
  **MUST NOT** merge. A promise kept twice is a line to let go of; one folded into an unrelated goal
  is lost and nobody is told: *"ask Sam about Mika on the way"* once vanished into a goal that
  shared "ask", "way" and the user's name. A name, theirs or hers, **MUST NOT** count towards any
  judgement that a promise is already filed or kept. Goals of her own go by the looser rewording
  test (§22.1b). The rule has one exception, **a goal that names a parent** (`followup:<id>`, the news half of a kept promise). That
  one is a second act about content she already has a goal for, so its words are the wrong test:
  it quotes its parent in order to say what it is about, scores a total overlap against it, and is
  merged back into the goal it exists to report on. Four of the first seven promises she kept were
  never mentioned to anyone this way, and the three that survived did so only by falling under the
  matcher's three-word floor. Two follow-ups of *different* parents are the same trap from the
  other side: they share the boilerplate that frames them, so the second promise kept while the
  first is still untold loses its news too. A follow-up **MUST** therefore be deduplicated on its
  provenance — has this parent already got one — which is exact, idempotent, and the only test that
  does not punish it for naming its subject.
- §22.1b **A goal she filed herself is legible, capped, and disposable.** She may *add* to what she
  carries; she still **MUST NOT** silently reprioritise or drop what the user asked for. Every such
  goal **MUST** carry its `strategy:` provenance into `goals.md` and onto the inner-life surface, so
  the goals page stays a thing you read *before* the fact. At most `MIND_SELF_GOALS_MAX` of hers may
  be open at once; each is filed `open-minded` with a due date so §22.2's `reconsider()` lets go of
  what she never advanced; and `MIND_GOAL_FILING_ENABLED` **MUST** take effect without a restart.
  The capabilities the stock-take is shown **MUST** include `tell_them` (§18.2b) beside her
  allowed hands, whether or not any hand is on, and say that it is how something reaches the
  user. It is not a hand, so the allowlist never names it, yet every goal step is offered it; a
  stock-take that cannot see it plans delivery through whatever hand looks closest. Live,
  12 Nov: a night decided a finished post needed handing over and planned a `propose_edit` of
  `NOTES.md` that would have replaced the whole file with its cover note.
  The stock-take's answer is read from the object it opens with, whatever follows it; one that
  opens as an object and still cannot be read **MUST** be reported as unreadable — never as a
  night that chose nothing — and its raw text **MUST NOT** become her strategy note. A reply that
  contains only a complete `reflection` string in an object keeps that reflection and
  files no goal. An object of unknown shape **MUST NOT** fall back to prose. A reply that
  writes the stock-take as prose and then `next:` with the plan object after it is read as that
  plan, and an object that is incomplete or cut short files nothing: a goal's text **MUST** be her
  objective, never raw JSON. A goal an older build filed that way is read back as its objective.
  The cap bounds how many she may hold, **not how many times she may hold the same one**, so she
  **MUST NOT** file a goal she is already carrying under another wording — measured against every
  open goal, whatever filed it, because where the first copy came from does not change that she has
  it. The rewording test (`echoes`) compares words that tell one goal from another, so their names
  and the words most goals are made of ("write", "feel", "tonight") **MUST NOT** count.
  When filing a task, an automatic report (`followup:` or `told:` reach-out) **MUST NOT**
  absorb work merely because it shares a topic. Exact duplicates still merge.
  A block proposing a task **MUST** apply the same rewording test and record a duplicate
  in its verdict without announcing new work.
  Left unenforced this is not a rare edge: four consecutive nights against a real vault spent
  all three slots on one idea reworded four ways, which `goals.md`'s exact-text merge cannot see.
  She **MUST NOT** file DREAM's own work as a daytime desk task. Consolidation writes
  `memory/semantic/facts.md`; `workspace/diary/` is a separate night job; there is no
  `kept-memory` folder on the desk; a standing research job writes the morning brief
  to `reports/`. A stock-take that refiles "catch up on the nights" as
  "list diary vs kept-memory", or "get the numbers ready when they wake" as a
  daytime `web_search`, is how she spent days on a hand looking for a ledger the
  night already keeps. `night_owned()` is that refusal; strategy context **MUST** also say
  the night owns it, because a prompt-only hint is the one existing vaults with a custom
  `dreams/strategy.md` would otherwise never see.
  The counterweight to filing without asking is that any open goal can be let go of in one click,
  as a signal the loop consumes (§16.2) — so the user's rulings leave the same trail hers do.
- §22.1a **A promise is work or it is news, and the two are filed differently.** The verb she leads
  with decides: "I'll let you know when it lands" is a `reach_out` — the whole content is that you
  hear it, so its act is a message and Gate 2 rules on it, and it carries a due time because a thing
  to say has a moment. "I'll look into that" is a `task` — the content is work, its act is a working
  step (§22.3) which may reach for a hand (§26.2), and it carries **no** due time, because a
  deadline she invented is one `reconsider()` would later hold her to. An explicit `user:remind-me`
  is always a `reach_out`, however phrased: being told is the whole of what was asked for. Its time
  — before the errand ("remind me at 9 tomorrow evening to…") or at the end of it — **MUST** be read
  from the user's words by rule (`mind/remindwhen.py`), never by a model, and counted down on the
  timer board (§7.5) under the goal's `timer_id`, with no `TIMER_MAX_MINUTES` ceiling. A countdown
  she set in the same turn more than five minutes from that time is replaced by it, and a
  `create_goal` she filed for it takes the time rather than being filed twice. A reminder with no
  readable time is filed as before. Letting the goal go cancels its countdown. Every ordinary way
  of asking **MUST** be read, not one phrasing: "remind me about…", "set a reminder for…", "wake me
  at…", "don't let me forget…", spoken times and dates, a time said first, and two reminders in one
  sentence. One asked for "every day", "on weekdays" or "every two hours" repeats (§7.5), at least
  five minutes apart, and asking for the same one twice **MUST NOT** double it. A reminder that
  comes due is said as the thing to do now, never as a timer that finished. Filing
  every promise as a `reach_out` — which is what this did before — meant nothing in the store was
  ever a `task`, so goal work and her hands had no subject and she talked about work she had not
  done. **A `task` she finishes on her own promise MUST file the news half** (`followup:<goal>`,
  `open-minded`) rather than closing silently, or the split loses the half you were waiting for —
  and so **MUST** one she took on of her own judgement (`strategy:`, `muse:`), §22.8.
  Quoted examples of first-person promises **MUST NOT** become candidates. The reviewer
  **MUST** be instructed to leave physical gestures in a fictional scene out of the
  task list while retaining separate commitments to deliver something. Semantic review
  **MUST** receive the tool outcomes from the completed turn and **MUST NOT** accept narration as
  proof of an action: `list_notes` proves an index, `read_note` proves only its returned path and
  range, and a quantified claim requires outcomes covering its scope. Errors and denials prove no
  work completed; a `status: started` result proves dispatch, not the eventual product. A picture
  she started that turn is nonetheless not owed: the host posts it when it lands (§7.6), so
  finishing, sending or showing it **MUST NOT** be filed as a goal. Pending
  reviews **MUST** retain this evidence across retry and restart. A promise whose future delivery
  is owned by a successful `set_timer` call **MUST** retain that timer id (and its real due time)
  and becomes `done` when §7.5 delivers the timer announcement, not when REFLECT files it or the
  countdown merely elapses. While linked it is not independently actionable goal work.
- §22.1c **A goal step may file a goal, and what it reads back is what was filed.** `create_goal` is
  one of her hands (§26.1), so a goal step may reach for it; the mind **MUST** then file the goal
  itself, as `ToolBrain` does for a reply (§7.5), because the tool server only validates. Before
  this, a step that used it read the server's `ready`, journalled `ok`, and nothing was filed — the
  audit, the trace, her desk and the journal all said a goal existed that did not. The goal is
  stamped `goal:<parent id>` and filed like the night's own (§22.1b): `open-minded`, with a due
  date, ranked under a promise, marked hers on the inner-life surface, and refused while
  `MIND_GOAL_FILING_ENABLED` is off. A parent **MUST** have at most one such goal open, and a goal
  filed this way **MUST NOT** file another — the bound that keeps a step from growing the list by
  a goal per tick. It **MUST NOT** file a goal she is already carrying (the rewording test against
  every open goal but its parent, which it quotes by nature) or DREAM's own work (`night_owned`).
  A refusal is a denial she reads, audited before anything is spent. A filed or already-carried
  goal **MUST** come back to her with its real id, and the audit line and the journal **MUST**
  record the goal as filed, not the contract. A night job is not offered `create_goal`: the
  stock-take is how a night files a goal, and a hand every call of which is refused is not one to
  describe (§26.1).
- §22.1d **A goal she files is a title, she is told so before she writes one, and fixing it is
  free.** The text of a goal filed with `create_goal` — from a goal step (§22.1c), free time
  (§22.7) or a handed document (§34.6) — **MUST** be one line of at most `GOAL_TEXT_MAX` (**200**)
  characters with no `|`, and its kind `task` or `reach_out`; one check (`goal_shape_refused`)
  says so on every path. Her reasons are not the goal: they are the `think` line above the call,
  which free time and a handed document keep as the goal's `rationale`. The limit **MUST** be
  stated where she reads the hand — its example row — and in the free-time and handed-document
  instructions, because live, 3 Oct, she filed a 374-character goal with the rule written nowhere
  she could see it. A shape refusal is checked before anything is dispatched or spent, and is the
  one refusal she can fix by writing the same call again; so it **MUST NOT** cost one of the
  step's or sitting's calls, up to `GOAL_REWORDS` (**3**) per step — the same sitting had made
  that refusal its sixth and last call, and ended with the goal she had decided on unfiled. Past
  three, a shape refusal costs a call like any other, so a model that cannot shorten a line is
  not asked again forever.
- §22.2 **Commitment governs staleness:** `blind` is defended past due (a birthday is a birthday),
  `single-minded` drops only when moot, `open-minded` is abandoned the moment it stops being timely.
  An outstanding question (§43.3) suspends this expiry until the owner decides.
  The suspend-gap catch-up (§15.4) applies these in one pass, and so **MUST** the local-day
  rollover — a strategy that only runs after the machine has slept is a strategy that never runs on
  a machine left on.
- §22.3 **The lifecycle is used, not decorative.** A goal becomes `active` on its first working
  step and stays there across ticks; it becomes `waiting` when it is blocked on the user or on work
  it dispatched and will not await (§7.6), or on a message it decided to send (§18.2b).
  A task blocked on a choice (§43.3) resumes on the answer, even if the question came at
  its step horizon, with a fresh horizon counted from the step it was answered at. It becomes
  `done` only when a step says so in as many words — and a step that said so beside `tell_them` is
  done when that message is delivered, not when it is queued. A done-mark on an answer that also
  writes out a call which did not run — a hand she was not offered, or one dropped past the step's
  cap — **MUST NOT** finish the goal: that is a finish she narrated, not one she did, and the desk
  **MUST** say which hand never ran. Live, a whole chain glued into one paragraph ran nothing and
  closed its goal on "skill written, verified" about a skill that did not exist. With or without a
  done-mark, a call that did not run **MUST NOT** be kept in the step's note as she wrote it — on the
  desk file or in the journal line — and the note **MUST** say instead which hand did not run and
  why: held back (the offer's own reason — the room is not empty, the budget is past its line),
  past the step's cap, or not offered at all. Live, 5 Dec: a research goal's only "worked on:" line
  was a `use web_search {…}` held for an occupied room, which read as a search she had made. The
  step **MUST NOT** accept a completion mark beside a failed or denied note write, edit,
  append or skill write unless a later write to that target succeeded in the step. The desk
  **MUST** record an unresolved failure. The
  words she wrote before the call stay; the call and its arguments go. A call that did not run
  **MUST** be carried through the whole step, whichever round wrote it — including one written above
  a call that did run in the same answer — and a done-mark anywhere in that step is then a finish
  she narrated. Live review, 5 Dec: "goal complete", a `web_search` held for the room, then an
  offered `write_note`; only the note ran, the parser returning it forgot the search, and the goal
  closed with the literal search kept under "done in this step". The step's journal line **MUST**
  carry where the step ended (her last `think` line, else the note's closing sentences), not how it
  began: the journal is what recall and the night read, and the first 160 characters of a step
  that opened in scene were the one part that said nothing. Each step's product **MUST** be written to `workspace/goals/<id>.md` as well as journalled,
  and the next step **MUST** read it back — a private step that starts from the goal's one-line text
  every time is a goal that never advances. A `list_notes` result **MUST** be kept whole on that
  desk file: clipping the catalog to a sentence is the same failure as truncating the tool, one
  tick later. A step **MUST** write its desk file **once**, at its end, however many calls it
  chained: her words for the step, then — under the line `done in this step:` — one line per call
  naming the hand, what it touched (a path, a skill, a query) and whether it worked, with the last
  sentence of her reason beside a change and none beside a read. An entry per call was seven
  entries in twenty seconds, each carrying the goal's whole text and a clip of raw JSON, and since
  the next step reads the desk back from its tail it saw only the last step's calls and redid the
  work the entries before them recorded. Readers that want her words (§34.5's block, a follow-up's
  cue, §18) **MUST** stop at that line. A step **MUST** be told its own desk file by path — in what
  it is told about the goal, from its first step, before the file exists — and that the file is
  written for it. That context **MUST** check the file's actual existence and say whether it
  exists; when absent, it **MUST** say not to read it and that this step's conclusion will create
  it. An empty existing file is still present; the step count is not an existence check. Checking
  availability **MUST NOT** create a placeholder. The section that reads the file back **MUST**
  name the path too; wherever the desk is listed with the goal store in reach (a step, free time,
  a handed document, a reply), each
  `goals/<id>.md` **MUST** say whose goal it is and in what state. Unnamed, and with five goal
  files listed by id alone, a skill goal's first step took the newest — the finished diary goal's —
  for its own and logged its progress there twice. The horizon is bounded by `MIND_GOAL_MAX_STEPS`
  (`meta.steps`), after which the goal waits or the commitment strategy lets it go. Every exit to
  `done` or `abandoned`, by any path, **MUST** stamp `meta.closed` once, and a step's successful
  desk writes **MUST** be kept on the goal as `meta.made` (§22.8).
- §22.4 **A working step gets the same context as a conversational turn.** The desk digest, the
  skills catalog, the situation, the durable facts, her other open goals — **and who she is**: the
  identity blocks of §7.1 (voice law, persona backbone, scenario, `USER.md`), rendered by
  `assemble.soul_preamble` and fused onto the system message by `MindLoop._utility`. She **MUST
  NOT** be measurably dumber alone than she is talking to you, which is backwards for a project
  whose thesis is the inner life. **The persona is the block this clause used to omit**, and its
  absence was worse than any of the others would have been: the retrieval slots make a step better
  informed, while the card is what makes the step *hers*. Without it every character on a machine
  wrote the same working note, and "she has a personality" was a claim about the chat window only.
  The preamble is droppable to `brief` (voice law + backbone + personality) under
  `MIND_SOUL_IN_PROMPTS`, in §7.2's order — what places her goes before what she is — and a soul
  that cannot be read **MUST** cost the block and never the call (§20.2's rule for the shelf).
  A working step **MUST** also be told the latest existing dated diary path, selected from the
  desk by date in the filename, or that no dated diary exists. It **MUST** explain that DREAM
  writes entries for finished days: the current date does not imply a diary for that date exists.
  This is a path and lifecycle hint, not an extra copy of the diary's contents.
  **A chained step keeps its context by default.** With `MIND_COMPACT_FOLLOWUPS` at its
  default of **false**, each round **MUST** resend the whole step, including the configured
  persona preamble and the accumulated tool exchanges. With `true`, only the first model call
  carries the preamble and the bulk of the step — skills, situation, facts, recall.
  Each compact follow-up **MUST** still carry the step's own
  instructions in full, because they are what her answer is read against (a goal's finished mark,
  a night job's output format): a round without them is a round that cannot finish. In front of
  them goes a one-line reminder of who she is (`You are {name}. Continue as yourself.` when
  `MIND_SOUL_IN_PROMPTS` is `full` or `brief`, and no name when it is `off`). The message then
  carries what the step is about — the goal, the exchange that made it and her plan for a goal
  step; the document for a handed one; a night job's whole input; otherwise the head of the step,
  bounded — every earlier hand of the step with its result cut short, her previous answer, and the
  newest result whole, including how many hands she has left. An earlier `read_note`,
  `read_skill` or `list_notes` result **MUST** go back whole all the same (it is already bounded by the guard,
  §7.3): what she read is what the rest of the step is written from, and a page cut to its header
  is a page she reads again. On 21 Nov a step reading a note in order to edit it read lines 171–204,
  then 205–213, then both again — each read pushing the one before it into the cut — and spent all
  four hands that way. A goal step's anchor **MUST** carry whether its desk file exists yet, as
  the opening does (§22.3): named bare, a first step's later rounds read the file the opening had
  told her was not there. When the opening listed her desk, every later round **MUST** carry
  that listing whole, once — paths only, a few lines: on 5 Dec a goal step shown
  `blocks/slow-burn/notes.md` read another note first, and its next round, with the listing gone
  and `free-time/2026-12-05.md` the one path in view, asked for `slow-burn/2026-12-05.md`. The
  listing carried is the one the caller built and **MUST** be handed over as such
  (`work(desk=…)`), not found again by its heading: a goal note that quoted an older listing sat
  above the real one in the opening message, and the first heading found was the quoted one.
  **Including what the goal was about**: a promise is scanned as the predicate
  after "I'll", so the subject stays behind in their sentence, and a step handed "find out which one
  is faster" alone invents a subject for it with total confidence. A goal filed from an exchange
  **MUST** carry that exchange (`meta.about`), because the goal outlives the conversation.
  **And what has been said since**: `meta.about` freezes at the moment of filing, so a goal whose
  own text names a later turn — "…once they answer" — could never be told the answer came. A
  working step **MUST** be shown the committed lines that postdate the goal's `created`, bounded
  and newest-last; it is a glance at the room, not the raw window, and this clause does not
  otherwise reopen §22.4's "minus the conversation". Nor may recall fill the gap: the probe is
  built from the goal's own text, which is itself indexed, so recall's best matches are echoes of
  the prompt above it — and holding the exchange `about` was copied from is what lets MMR suppress
  the *reply* to it as a near-duplicate. A recalled memory quoting the probe **MUST** be dropped.
  **And the plan she filed it with**: a goal the night's stock-take filed (§22.1b) carries a
  rationale, the evidence behind it, a first bounded action and an observable finish, and a reviewed
  promise the first and last; a working step **MUST** be shown whichever of those the goal has, since
  a step handed the title alone reconsiders the objective from scratch rather than doing what she
  had already decided to do first. A field that only restates the goal's text is not a plan and is
  left out.
  **And what previous attempts actually did**: the six most recent goal attempts **MUST**
  persist on the goal, each bounded to 400 characters, with timestamps, action outcomes
  and any Gate 2 outcome, score and blocking reason. Working steps and reach-out composition
  **MUST** receive this history newest-last. REST ticks **MUST NOT** displace it. The prompt
  **MUST** distinguish attempted work from completion and a blocked reach-out from delivery;
  history is context for progress, never permission to bypass an interrupt gate.
- §22.5 **Provenance covers dispatched work.** `meta.dispatched` names the tool a `waiting` goal is
  blocked on and when it went out; `task_completion` (§16) returns the goal to `active`, and a
  scheduled `wakeup` is the floor under how long it may be stranded by a run that never reports.
  The same return path closes explicitly-linked conversational work (§7.5): a successful
  `task_completion` carrying `complete_goal` may move any open lifecycle state to `done`; failure
  never does, and an unlinked conversational product remains an observation rather than a guessed
  goal transition.
  Maintenance provenance (`maintenance:shelf`, `maintenance:dream`) is created for **standing**
  leftovers only: ingest and DREAM remain cheap impulses, and the goal that stands for a leftover
  closes itself when the leftover clears — immediately, from whichever path cleared it (the
  impulse act, the goal's own working of it, or a night run by hand), not only at the next
  morning's reconciliation. For DREAM the timing is load-bearing: the daily reconciliation runs
  at the local-midnight rollover, the very tick yesterday's journal becomes new backlog, so it
  alone can never observe the leftover cleared while any conversation happens.
- §22.6 **Her open goals are in the conversational prompt** (§2.1, block 5b). Without them the
  talking-self and the intending-self are two people who have never met, and she re-promises what
  she is already working on. The block is droppable on overflow — last, after the lorebook — and
  `USER.md` never is. Every shown goal is still open: `waiting` means blocked, not done, and
  `workspace/goals/*.md` are working notes rather than the standing list. A goal holding a
  picture nobody has seen says so on its line (§18.2a). A surviving block
  **MUST** mark itself `COMPLETE` only when every open goal is present; if `GOALS_IN_PROMPT` or
  overflow omitted any, it **MUST** mark itself `PARTIAL` and forbid presenting the snapshot as a
  complete review. A goal-status request **MUST** repeat that same snapshot on the post-history
  user turn and **MUST NOT** advertise or execute `list_notes`, `read_note`, or
  `count_note_lines`; those inspect work products, not the lifecycle store the question asks
  about. The host **MUST** deny a copied marker before MCP execution and return the model to the
  standing list — this is policy, not prompt compliance.

- §22.7 **Free time: an empty list is not a stop condition.** Every other source of intention is
  something happening — a signal, a promise, a goal the night filed, a leftover — so a mind whose
  list had run dry rested until spoken to: live, her one goal closed at 02:14 and every tick for the
  next seventeen hours was `DORMANT → REST`, nothing sensed and nothing that ever could be. When no
  appraisal crosses gate 1, no open goal is merely cooling down between steps (a working goal that
  would clear gate 1 once its consider cooldown is up — that is work in progress; one that never
  would is stuck, and free time is for exactly that case; a `reach_out` is neither, since Gate 2 may
  hold one all night), no goal an earlier sitting filed (provenance `muse:`) is still open — her
  list then holds something of her own, and live, three sittings two hours apart found the
  selfie goal Gate 2 was holding and filed it again in new words —, the state is IDLE or DORMANT
  with no turn in flight, `UTILITY_ENABLED` is on, budget pressure is under 0.75, and `MIND_MUSE_COOLDOWN_S`
  (**7200**; 0 = never) has passed since the last sitting, APPRAISE **MUST** offer the `muse`
  impulse, scored exactly at `MIND_ACT_THRESHOLD` so it can never outrank anything that crossed it.
  A permitted shared activity (§43.4) MAY take that sitting while the owner is away.
  Otherwise the act (`mind/muse.py`, correlate kind `muse`) is one soul-carrying call (§22.4) handed her
  recent days — the situation, the last lines said, her journal for yesterday and today (without
  a goal step's per-call `reached for` lines or their `wrote up where I got to` echo, and with a
  line written more than once kept only at its last time: live, those were most of the lines she
  was shown), the goals
  she finished or let go of, what is still on her list, her desk, skills, shelf, durable facts, and
  what she concluded in her last free time — and asked, in her own voice, what is worth doing next.
  If today's and yesterday's reflections are absent, the mind **MUST** check the date
  of the preceding sitting even after a longer pause. It shows at most 1,500 characters
  of that reflection, subject to forgetting, as a dated thought. The prompt **SHOULD**
  invite comparison of a previous idea with a concrete detail and allow uncertainty.
  Its one consequential answer is a goal: `create_goal` is always offered while
  `MIND_GOAL_FILING_ENABLED` is on, and is filed by the mind itself (not the tool server, so it works
  with her hands off) with provenance `muse:<day>`, `open-minded`, a three-day due date and the
  step-goal priority, under the same limits as the night's — one cap shared with `strategy:`
  goals (`MIND_SELF_GOALS_MAX`), the rewording test against every open goal, `night_owned` refused
  — and at most one per sitting. Her reason above the call becomes the goal's `rationale`, so its
  first step starts from what she decided. Before deciding she **MAY** read her own desk and skills
  (`list_notes`, `read_note`, `count_note_lines`, `read_skill`, when offered, up to six calls);
  nothing else, because anything that changes the world is a goal's step (§26.2). A sitting that
  ends on a thought alone is kept, on `workspace/free-time/<day>.md` and in the journal. The
  cooldown is stamped when the sitting starts, so a failed one is not retried next tick.
  Repeated scheduled reports in the journal are represented by one neutral entry. The prompt
  **MUST** allow a thought alone. An existing goal returned by `create_goal` ends that sitting
  immediately, preserving the reason and avoiding more attempts at the same work.
- §22.8 **Finished work reaches the user.** Live, 10 Nov: a `strategy:` goal read two notes at
  02:17, wrote `notes/yurios-readme.md`, and closed on "drop-in ready for the repo or to show
  anyone who asks. Goal complete." Nobody was told and nothing showed it: the follow-up was
  promise-only, the step never reached for `tell_them`, the next conversation saw only open goals,
  and the inner-life panel dropped a goal the moment it was done. A finished `task` therefore has
  four ways to reach the user, and each **MUST** hold:
  1. **Her own words, on the finishing step.** The step prompt **MUST** tell her that a finish
     leaving something the user would want to see is told with `tell_them` — what it is and its
     path — with the done-mark above it (§18.2b). That goal closes on delivery and is stamped
     `meta.heard`; it **MUST NOT** also file a follow-up.
  2. **The follow-up, for work nobody asked for.** A `task` finished without telling them whose
     provenance is `promise:`, `strategy:` or `muse:` **MUST** file the `followup:<goal>`
     `reach_out` (§22.1a) — `open-minded`, a day's shelf life, and Gate 2's to time. Its text
     **MUST** name where the work is (`meta.made`), falling back to the goal's desk file. The
     user's own asks file none (they are on the desk where they left them, and door three tells
     them), nor do a step's sub-goals, maintenance, or a `reach_out`.
  3. **WHILE YOU WERE AWAY, on the next turn.** A conversational reply's system prompt **MUST**
     carry a `WHILE YOU WERE AWAY` block listing each finished `task` (not maintenance, not
     `meta.auto`) that closed after the user's previous line — the newest standing user line in
     any session, the one being answered again excluded — and within the last three days, at most
     five, none of them already told: stamped `heard`, or with a delivered `followup:`. Each line
     says when it closed and where the work is. The block **MUST** say these really happened and
     tell her to mention them in this reply, briefly, with the path. Greetings, murmurs and
     reach-outs do not carry it, since nothing they say is persisted. Only when the turn
     **commits** are those goals stamped `heard`, and an open `followup:` for any of them settled
     `done` (`completed_by: conversation`) so Gate 2 does not say it a second time — except one
     holding a picture, which a sentence does not deliver (§18.2a). A failed or abandoned turn
     **MUST NOT** mark anything. Building the block never raises.
  4. **The panel keeps it findable.** The `/api/mind` goal rows **MUST** carry `closed`, `made` and
     `heard` (stamped, or a delivered follow-up), and the **Plans** view **MUST** list the last
     three days' finished tasks, newest first — when each closed, whether she has told the user,
     and every file it made, each opening in place (§24.3).
  `meta.made` holds the paths her `write_note` / `append_note` / `edit_note` calls answered `ok`
  with, newest last and at most eight; a `delete_note` takes its path off, and `goals/` desk files
  never go on — they are her thinking about the work, which the panel already opens. A goal closed
  before `meta.closed` existed **MUST** read its `meta.last_step` as when it closed.

## §23 — The SOUL split and gated self-edits

`yurios/mind/selfedit.py`, `yurios/mind/vaultio.py`. Who she is, immutably; who she's becoming,
reviewably.

- §23.1 **The constitution is read-only, even to her.** Every mind write path goes through
  `MindVault`, which refuses `soul/CONSTITUTION.md` unconditionally — and the self-edit flow refuses
  even to *queue* a proposal against it. The other `soul/*.md` identity surfaces require the gate
  token only the self-edit flow holds; a store or a stray ACT cannot quietly become who she is. Paths
  **MUST** be jailed to the Vault.
- §23.2 **Risk-gated proposals.** `propose(surface, content, reason)`: low risk (memory, world,
  knowledge, goals — working products) applies immediately and commits; high risk (any `soul/`
  surface, and every unknown surface — fail safe) is **queued** in `state/pending_edits.json` with
  its full content and reason, rendered by the inner-life panel with approve/reject — and asked in
  the chat column too, as a row that says your ruling once it lands (§41.7). Of `soul/`, a proposal
  may change only `MindVault.PROPOSABLE_SOUL` — the editable files minus `USER.md`, `MEMORY.md` and
  `BOOTSTRAP.md`, which the runtime writes for her — and `propose()` **MUST** refuse any other
  whoever proposes it (a surface normalised first, so a working-surface prefix that resolves into
  `soul/` is judged as the soul file it is); an entry queued before that rule can be rejected but
  never applied. The decision
  returns as a `selfedit_decision` signal the loop consumes (§16.2) — applied edits are git commits,
  so drift is never silent and `git revert` undoes any of it; the ruling itself is journaled ("you
  applied/rejected my edit to …"). An approval **MAY** carry your own rewrite of the proposal
  (`content`), applied in its place: the queue entry stays as she wrote it, and your version rides
  the ruling. It **MUST** pass the same shape check her proposal did, and the route **MUST** answer
  a rewrite that fails it with 422 before posting anything, so the refusal reaches you rather than a
  tick; the journal line says the edit was applied in your words.

  A queued entry also records `base`, a fingerprint of the file it was built against, and — for a
  `find`/`replace` proposal (§23.3) — the `patch` itself. Approving her proposal as written
  **MUST** write it against the file *as it is when ruled on*: unchanged since she asked, her
  content; changed, a patch applied again to the current file, provided its `find` still appears
  exactly once and the result passes the shape check. A whole-file proposal whose file changed, or
  a patch that no longer lands, is **stale**: approving it as written would undo whatever came
  between (two patches proposed in a row, each built without the other, were the live case). A
  stale entry **MUST NOT** be applied as written — the route answers that approval with 409 and
  the reason, and the loop leaves the entry queued — while rejecting it, or approving your own
  rewrite of it, works as ever. An entry queued before `base` was recorded is taken as written.

  A block she proposes that reaches who she is (§41.6) is a queue entry too: `kind: block`, surface
  `blocks/<name>/BLOCK.md`, the whole folder in `files`, its declared `writes` and the ones that
  needed you (`asks_for`). Its shape check is the block validator, and approving it installs the
  folder as hers. A newer draft of the same block replaces the one waiting.
- §23.3 **The door has a caller: `propose_edit`.** A conversational MCP tool (`surface`, `reason`, and
  `find`/`replace` or `content`), advertised only where the mind runs — the queue it writes into is only ever read there
  — and rationed by `TOOL_RATE_SELFEDIT`, because a proposal a minute is not deliberation, it is a
  loop with a git history. It follows the §7.5 split exactly: the **server** validates the surface
  against the editable set and returns the contract, and the **host** runs `SelfEdit.propose()`,
  where the queue, the approval UI, the journal line and the commit live. The tool **MUST** refuse
  `CONSTITUTION.md` in its own right, and `USER.md` / `MEMORY.md` are absent from its list — those
  are the runtime's to write (§2.1), not hers to redraft. `content` is the whole new file; `find`
  (appearing exactly once) + `replace` is a patch the server realises into that whole file before
  the shape check, so the host still only ever sees a complete file — and returns the `patch`
  beside it for §23.2's ruling-time apply. A patch that leaves a heading stacked directly on an
  identical one (only blank lines between) **MUST** be refused with that heading named; a heading
  that recurs by design over its own text is not. The answer **MUST** lead with `status`, `queued`
  and `reason` and carry `content` last, because the guard keeps a fact's 600 characters (§7.3)
  and the whole file in front of `queued` used to be all she saw of it. The shape check
  (`characters/soulfiles.py`) **MUST** also refuse a rewrite that has a heading `soul.yaml` points
  at more times than the file already does: only the last section under a name reaches her
  prompt, so a second copy silently drops the first. She reads the current text
  with `read_note("soul/<FILE>")`, read-only, whenever the door is open, including when the workspace
  is disabled; desk paths remain unavailable in that configuration. Nothing takes effect on the
  call.
- §23.4 **The chat's Files tab can browse the SOUL.** The character files volume is `fs://soul`, backed
  by the current character's `vault/soul/`. It **MUST** list the existing top-level Markdown and
  YAML files and the retired bootstrap, when present. Each entry **MUST** show its purpose and
  filesystem modification time, and open a read-only preview with its size. Custom documents can
  identify their role through `soul.yaml`'s field mappings. `GET /api/mind/soul` lists metadata
  and `GET /api/mind/soul/file?path=…` reads one listed file. Both **MUST** work with the mind or
  workspace disabled and **MUST NOT** follow symlinks or expose other Vault paths. This is an
  owner-facing view, so it includes local runtime files such as `USER.md` and `MEMORY.md` when
  present. The card export boundary still applies (§30.5).

## §24 — The journal, the trace, and the inner-life surface

The product half of autonomy: what converts an always-on process from creepy to *an inner life*.

- §24.1 **The journal.** Her autonomous acts write into the **same episodic day files as the
  conversation** (`memory/episodic/YYYY-MM-DD.md`), as `### HH:MM  [she] …` lines — one journal, two
  authors, one DREAM pass over both. Each line is indexed into memory (she can recall her own past
  acts) and published as a `journal` event on the bus. SILENT outcomes journal; ambient murmurs do
  not (the never-persist rule holds for them). A line the disk refuses **MUST** be held and written
  by a later tick, in order (the newest 200), and **MUST NOT** fail the tick whose act it records.
- §24.2 **The tick trace** (`traces/ticks.jsonl`): one structured record per tick — sensed, appraised
  (with scores), decided (with runners-up), acted, and the full interrupt decision with its factors.
  The scenario tests (§27.2) are queries over this file; the "why did she…" answer is always in it.
  It is a record, written on the event loop, and is appended without fsync (§15.4).
  When prompt capture is enabled, the private `traces/prompts.jsonl` record for a streamed
  GGUF reply (§2.4) **MUST** include `prompt_cache` when every pass reached its first sample
  on the instrumented path. Count the actual formatted input, evaluations before the first
  sample (including retries), tokens restored from snapshots, snapshots saved and save and
  restore times. Each pass reuses `max(0, input_tokens - evaluated_tokens)` tokens, including
  a prefix continued directly in memory. A tool continuation is another pass. Sum the counts
  across passes, retain their breakdown for a multi-pass reply, and use the measured total
  for `tokens_in`. Missing or incomplete measurements **MUST** remain unknown. No estimates
  enter reuse rates. The counters **MUST NOT** change the token budget or the training corpus.
- §24.3 **The surface.** `GET /api/mind` (state, cadence, budget, goals, shelf, pending edits),
  `GET /api/mind/journal?days=` (her `[she]` lines by day), `GET /api/mind/trace?n=`,
  `POST /api/mind/edits/{id}` (`{"approve": bool, "content"?: str}` → a signal, §23.2). Each pending
  edit in the snapshot **MUST** carry `diff`, its changed lines against the file as it stands: a
  whole-file proposal whose change is two lines at the bottom must show those two lines, not the
  file's opening. `content` is what approving it would write now (§23.2); a stale entry carries
  `stale`, the reason, and the panel **MUST** say it and offer reject or your own version in place
  of approve. A stale patch's `diff` is its `find` → `replace`; `draft` is what your version
  starts from — her content, or for a stale patch the file as it is. The browser page's chat column grows a second tab — **inner life**
  (`web/js/mind.js`) — organized into three stable views rather than one growing feed: **Now**
  carries right-now state and budget, the §7.5 pending timers, work currently reading or held,
  and edits waiting on you (what each changes, the whole file folded under it, one-click
  approve/reject, and an edit control that lets you rewrite it before approving) — a block stage
  parked for you among them, with the quotes it moved on (§41.7, `GET /api/mind/blocks/panel`);
  each of them is asked in the chat column as well (§41.7), and either answer settles both —
  and under her state a block's stage when the block and you both let it show; **Plans** carries
  goals with provenance and a one-click control that opens the matching desk file
  (`workspace/goals/<id>.md`, §22.3) through `GET /api/mind/workspace/file`, finished work with the
  files it made (§22.8), system upkeep and the shelf; **History** carries completed research and
  the journal. The shelf **MUST** be listed a page at a time (20 to a page, newest first by
  last-modified time, each row showing that date) through `GET /api/mind/research?offset=&limit=`,
  which answers with the page and the shelf's `total` (without `limit`, the whole shelf); a page
  that has emptied since falls back to the last page there is, and the pager **MUST** appear as
  soon as there is more than one page. Each name opens the document in the chat's popup reader
  (`GET /api/mind/research/file?name=`), a page she read with its title and link out as a
  `read_page` chip shows it (§7.3). After the panel's first render the shelf is re-listed only
  while **Plans** is in view — on each refresh, a `shelf` event among them. Finished work she has not told the user about counts on the **Plans** tab. The selected view **MUST** survive
  live refreshes. The surface is refreshed live off the same one bus (`journal`/`mind`/`timers`
  events). Everything reads *through* the mind's
  own stores; the dashboard can never disagree with the files. The snapshot **MUST** name each
  goal's `desk` path so the panel does not invent it. It carries `next_tick_at`, the epoch second
  the loop's current sleep ends (a signal may wake her sooner, never later; null before the first
  sleep), and two counts the **Now** view keeps apart: `spoke_first_today`, every line of today's
  conversation tagged `proactive` — the chat's own "she spoke first", a greeting included — and
  `interrupts_today` of `interrupts_per_day`, the §18 reach-outs Gate 2 spent, which **MUST** read
  zero once her local day has rolled even if no reach-out has run since.
  Cached goal previews **MUST** be invalidated by workspace events, including
  missing-file results; reopening a missing file retries it. An invalidated fetch
  **MUST NOT** overwrite a newer preview when its response arrives late.
  The mind's own goal-progress writes **MUST** publish the same workspace events
  as tool and human writes so an open preview follows the work.
  The standalone debug page
  (`/characters/{id}/mind`, `web/mind/`) **MUST** attach the bus as
  `GET /api/events?presence=0`: it is inspection, not company, and **MUST NOT**
  post `user_present` / `user_absent` (§10).
  **Context** and **Cost** **MUST** distinguish measured zero reuse from an unmeasured reply.
  The day index, Cost, Overview and joined views use the same recorded counts. A grouped
  reuse rate **MUST** divide total reused tokens by total measured input tokens in that group.
- §24.4 **The joined views.** The debug page's Map, Timeline, Space, Stories, Goals and Ledger
  sections are six views of one graph, `GET /api/characters/{id}/debug/graph?days=`
  (`world/debug_graph.py`; `days` defaults to 7, and `0` is everything retained): every record about
  her in the window — non-REST ticks (REST ticks as hourly density, never as events), the drawn
  conversation, model calls, utility runs, tool calls, renders, her `[she]` lines, goals, activity
  transitions and Vault commits — the links between them, and the stories built from them (one
  decision, one exchange, one reach-out). It reads each log's rolled `.1` generation as well as the
  live file, and it writes nothing: not a cache file, not the conversation log's one-time upgrade.
  A link is **recorded** when the files state it — a shared `tick_id` or `corr_id`, the signal ids
  SENSE wrote down, the goal a tick served, a reply's `turn_id` equal to a call's `messages_ref`, a
  commit message that names its tick or its turn — and **inferred** when it is matched by time. An
  inferred link **MUST** carry the reason it was matched, and every view **MUST** draw and label it
  as inferred, distinct from a recorded one: nearness in time is not proof of cause, and a page that
  drew the two alike would be stating a fact she never wrote down. The gate-1 line on an appraisal
  is her effective `MIND_ACT_THRESHOLD`, never a default. A row without an id gets one derived from
  its content, not its position, so rotation cannot move a bookmark onto a different record; and the
  single-record lookups (`…/debug/ticks/{id}`, `…/debug/prompts/{id}`) fall back to the `.1`
  generation, because the graph links into it. The Context section's day index and per-day lists
  (`…/debug/prompts/days`, `…/debug/prompts`) **MUST** read both generations as one newest-first
  log: the prompt log rolls whole, and its live file is recreated only by her next model call, so an
  index that read the live file alone would go blank on every quiet day after a roll. Its call-kind
  filter includes `block`, a block run's model call (§41.3). Context search (`…/debug/prompts?q=`)
  **MUST** match literal text without regard to case across retained messages, cues and replies,
  including chat bodies referenced in the corpus. It also finds windows from a turn or tick whose
  successful tool call names a matching file path in either audit generation. `scope=related`
  (also `files_only=true`) restricts a search to those windows. `scope=replies` searches only
  **What she said back**. `scope=reads` and `scope=writes` **MUST** restrict results to the
  originating windows of successful `read_note` and `write_note`/`append_note`/`edit_note`
  calls respectively, with a matching path. The audit **MUST** carry the originating
  `source_prompt_id` for successful model-requested operations when captured. Only for older
  records lacking this field may the page infer a source, from a unique retained reply in the
  same `corr_id` requesting the same tool with identical arguments. Missing or ambiguous sources
  stay related only. Results **MUST** label inferred attribution, distinguish related operations
  from direct ones, badge direct operations and open a matching reply at its highlighted text.
  Each matching window appears once, newest first, applying day and call-kind filters before
  paging. The Blocks section sits beside Dreams
  and is built the same way (§41.7): each block's state, every gate's parts with what each read,
  due and next, Dry run and Run for real as two buttons, Set state, History, the files, and the
  preview with every passage tagged. Its reads go to the house and work with her stopped; a run, a
  state edit and an answer to a parked stage go to her runtime. A tick's detail **MUST** describe the tick in the
  same shape and sentence the graph does. The six views share one loaded window, one range, one set
  of kind filters, one search and one selection, all carried in the hash. The loaded window **MUST**
  default to one week; an explicit window in the hash or chosen by the reader is preserved. A selected
  record absent from that window **MUST NOT** automatically widen it or trigger an all-history fetch;
  the page **MUST** clear the selection and explain that the record is outside the loaded window or
  no longer retained. A bus event that means new
  records marks them stale and says so, and **MUST NOT** redraw them under the reader. A successful
  manual reload **MUST** clear the stale notice; when the visible range reached the previous window's
  newest edge, it **MUST** advance to the new edge while retaining its duration. A range focused on older
  records **MUST** stay in place. Opening a goal's full record **MUST** show the stored
  goal identified by its ID, including its full metadata, even when it has no desk file.
  It **MUST** link retained decisions and Context runs for that goal across both log generations.
  A goal act stamps its goal ID on the tick and its scoped calls, and a call's Context detail
  **MUST** link the goal it served. Filing a goal **MUST** keep the correlation stamp of the work in
  scope as `meta.filed_by` (the fields that scope set; absent when none was in view), and the record
  lists the retained calls sharing its `corr_id` as where it was filed: the whole tick or turn,
  because a turn's call is logged after the tool call that filed it, and never as its writing call.
  A queued message shows its writing
  call and its delivery decision separately. A child with a known parent shows the parent's calls
  leading up to its filing (or its recorded writing call). Older attributions made from a unique
  full title or a unique successful parent step matching the filing or revision and message **MUST** be
  labelled inferred. Missing or ambiguous evidence **MUST NOT** produce an attributed writing call.
- §24.5 **The overview.** The debug page opens on one page of what is happening, read off
  `GET /api/characters/{id}/debug/day?hours=` (`world/debug_day.py`; `hours` is 24, 72 or 168, and
  any other value is refused): the state she is in and why, the last line from each side, what waits
  on you, today's allowances, the window in columns, what she did, what her latest tick weighed, her
  open goals, where the tokens went and where each block has got to. Its counts and acts **MUST**
  come from the joined graph (§24.4), so the overview and the Timeline it links to cannot disagree,
  and all of it **MUST** answer with her stopped. What only a running mind knows (the next heartbeat,
  the night's roster, the live context meter) is asked of the runtime and **MUST** be shown as
  unknown, never as empty, when it does not answer.
  A stretch longer than an hour, or than three of her slowest recorded heartbeats if that is longer,
  with no record of any kind **MUST** be drawn as having no heartbeat and never as the state she was
  last in: a killed process writes no transition. Each daily ledger (§17.3, §18.2, §26) is stamped
  with the day it counts, so one stamped on another day **MUST** read as zero. Tokens answered on
  this machine have no limit (§17.3), so this page, Cost and the inner-life panel (§24.3) **MUST** show them as the day's figure,
  without the cap, when nothing has been spent from it, and **MUST NOT** show the cap at all while
  no model she runs on can spend it and none of it is spent. Repeats of one act
  fold into a single row carrying the count; upkeep ticks and ticks that yielded are counted, not
  listed; a decision that could not be carried out is always listed. What waits on an answer from
  you (a pending self-edit, a parked block stage, a goal's question) comes before what merely went
  wrong or ran away in the window, five or more unprompted messages in a row with no answer among
  them. A `REST` tick on the bus moves the countdown and **MUST NOT** re-read the day; anything else
  redraws it once the burst has settled, in place.

## §25 — Config (the mind's knobs)

Extends §11 (`yurios/world/config.py`); every knob has a default and the default stack still needs no
key. `MIND_ENABLED` (off = the reactive body minus ambient life); `MIND_SEED`; the two dials
`MIND_ACT_THRESHOLD` / `MIND_INTERRUPT_THRESHOLD` and the hard cap `MIND_MAX_INTERRUPTS_PER_DAY`
(with `MIND_REACH_OUT_GAP_S`, `MIND_QUIET_START_HOUR`/`END_HOUR`, `MIND_CHECK_IN_S` (**0**, off) and
`MIND_WORDS_KEEP_H`);
`MIND_CONSIDER_COOLDOWN_S`; `MIND_DAILY_TOKENS`, `MIND_COUNT_LOCAL_TOKENS`,
`MIND_DREAM_TICK_TOKENS`; the cadences and drift
timeouts `MIND_{ENGAGED,IDLE,DORMANT,DREAM}_CADENCE_S`, `MIND_ENGAGED_TIMEOUT_S`, `MIND_IDLE_TIMEOUT_S`,
`MIND_DREAM_START_HOUR`/`END_HOUR`; and the reflex windows `IDLE_SETTLE_S`, `IDLE_ACT_MIN/MAX_S`,
`IDLE_TALK_MIN/MAX_S` (§15.5). Her desk (§34): `WORKSPACE_ENABLED`, `WORKSPACE_DIGEST_FILES`,
`SKILLS_ENABLED`, `TOOL_RATE_DESK`. The goal lifecycle (§22.3): `MIND_GOAL_MAX_STEPS`,
`MIND_GOAL_MAX_HANDS` (§26.2),
`MIND_DISPATCH_TIMEOUT_S`, `GOALS_IN_PROMPT`; and goals of her own (§22.1b):
`MIND_GOAL_FILING_ENABLED` (**true**) with `MIND_SELF_GOALS_MAX`; free time (§22.7):
`MIND_MUSE_COOLDOWN_S` (**7200**). Her hands (§26.1) — one rule for
every call she makes, in a reply or on her own: `MIND_TOOLS_ENABLED` (**true**),
`MIND_TOOL_ALLOWLIST` (**`*`**, every hand the machine can offer), `MIND_TOOLS_DURING_CHAT`
(**auto**), `MIND_TOOL_CALLS_PER_DAY` (**64**), `MIND_TOOL_PRESSURE_CEILING`,
`MIND_TOOL_COOLDOWN_{CHEAP,EXPENSIVE}_S` plus the per-tool `MIND_TOOL_COOLDOWN_S` override, and the
mind guard's own buckets `TOOL_RATE_MIND_{DESK,WEB,CAMERA,OTHER}`. The self-edit door (§23) is
rationed by `TOOL_RATE_SELFEDIT`. Blocks (§41): `BLOCKS_ENABLED` (**true**; off = no overlays,
no block lines and no runs), `BLOCKS_INJECT_CHARS` (**600**), `MIND_BLOCK_RUNS_PER_DAY` (**8**, the
house ceiling over every block) and `TOOL_RATE_BLOCKS` (**2**). The DREAM pipeline's per-job switch is not a knob but a file:
`vault/dreams/<name>.md` sets `enabled`, `priority`, `per_day`, `soul` and the prompt itself
(§21.2), and a job whose prerequisite is absent (the camera, for `selfie`) still takes itself out
of the night through `DreamJob.enabled` regardless of what the file says. The soul in her private
prompts (§22.4): `MIND_SOUL_IN_PROMPTS` (`full` | `brief` | `off`) and `MIND_SOUL_CACHE_S` — the
one pair here that defaults **on**, because a prompt that was always meant to carry the card is a
defect and a defect fix shipped switched off ships the defect; `off` exists so the difference stays
measurable and reversible. `MIND_COMPACT_FOLLOWUPS` (**false**, §22.4) defaults to resending
the whole step. Set it to `true` to shorten calls after the first in a chained step. The port is **8768**.

---

## §26 — Omissions (normative)

This is a reference implementation of *initiative*, not the fully productised runtime. **No sandboxed
workshop**: no code execution, no shell, no build step, no wiki authoring — the heavy hands remain
the named next rung, and §23.2's gate is where their products would cross into the mind. (Autonomous
*reading* is no longer in this list: §26.1–§26.5 below ship it. What a sandbox is for is
running code, which is a different threat model from fetching a page.) **No pixel sensing**: SENSE reads text, time, files, its own completions, and structured
symbolic world perception (§40.8) — no pixel/camera vision and no prosody — which is enough to prove an interrupt threshold can stay silent. **The world model stops
at the snapshot**: no temporal knowledge graph, no multi-hop queries (§19.1 names the stage). **One
process**: the mind runs in-process on the host's event loop, not as a supervised per-character OS
process behind a wire protocol — 0.2's host supervises isolated in-process character runtimes,
while the two-tier host/engine split with a brokered IPC seam remains the productisation rung.
The host registry provides multi-character routing and rejects shared writable roots, but does not
yet provide process-level crash or credential isolation. **No affective state file** — the reflex
pulses approximate warmth without a model of it.
Conversation is observed by the loop, not generated by it (§15.3) — full one-loop unification lands
with the two-tier split.

**What is no longer omitted: mind-initiated tool calls.** This clause used to read "the mind never
*initiates* tool calls (her MCP hands stay conversational); a tool-bearing autonomous act needs the
broker that comes with the workshop." That was wrong about where the difficulty lay. The broker was
already here — `ToolBrain._execute` does allowlist → rate bucket → dedupe → timeout → truncate →
audit → host realisation, never raises, and has no dependency on the streaming loop that calls it.
What was actually deferred was **policy**: which hands, where the product lands, what stops a
repeat, who pays, and how the answer comes back. `yurios/mind/hands.py` answers those five, under
the one rule every call she makes obeys (§26.1). The omission that remains is the *workshop* — code execution and
a shell — which is a different capability with a different threat model, and the one that genuinely
needs a sandbox.

The host also applies the per-purpose permissions of §44.6 at admission
and at dispatch. Enabling an activity **MUST NOT** override a disabled hand.
A denied hand **MUST NOT** appear among offered or temporarily held tools.
The nightly research job needs both `web_search` and `read_page` to start.
Its direct requests **MUST** respect the same live switches and allowlist.

- §26.1 **One rule for every call she makes, and off means invisible** (normative). A hand is
  usable — in a reply, a greeting, a murmur, a reach-out, a goal step or a night's job alike —
  exactly when three things hold: the house switch `MIND_TOOLS_ENABLED` (**true**) is on, her own
  `LoopSwitches.hands` is on (in series, the §18.4.6 notify pattern: a character **MUST NOT** be
  able to talk her way past the house switch), and `MIND_TOOL_ALLOWLIST` admits it. There is no
  separate conversational set: her hands in a reply and on her own are the same hands, and turning
  hers off takes them out of every prompt. The allowlist is `*` by default — every hand this
  machine can offer, including one a later build adds, and every tool a mounted server (§7.2)
  discovers — or explicit names; **empty means none**, because empty is what unticking every box
  saves. The chat-only tools (`create_goal`, `propose_edit`, `delete_skill`) are rows
  in the table like the rest. What she does *on her own* stays metered by §26.3–§26.4; a reply to
  you is metered by §7.3. This replaces "default-off, empty by default": a room that had hands and
  a mind that did not was two people, and the switch that said which was not one anybody could
  find. An explicit allowlist is a debt to whoever has to write it: the hands are one table
  (`hands.HANDS` — cost class, what each one does, its example arguments, the backend it needs),
  and both settings surfaces **MUST** publish that vocabulary rather than offer a text box (§11).
  A hand dropped because its backend is off **MUST** say so, once, in the log: "she never
  researches" and `SEARCH_BACKEND=off` are the same fact, and nothing near this variable said it.
  With no hands available, the tools **MUST NOT** be described to her at all (`SEARCH_BACKEND=off`'s
  rule, generalised). Unlike §18.4.6, the two are multiplied at the point of use rather than folded
  into her config at start: hers is a *live* switch (§26.5), and a config that had absorbed a
  `false` could never be told `true` again without a restart — so her config carries the house's
  word, and the grant the switchboard writes lives on the runtime.
- §26.2 **A call on her own is a step of her own work, and a step may chain.** She reaches for a
  hand unasked in exactly two places: a goal step (`_act_goal_work`), where every call carries the
  id of the open goal that wanted it, and a DREAM job written in her own voice (`soul: full`,
  §21.2) — extraction jobs (consolidation, fact lists, summaries for search), the `selfie` job
  (§21.2), a structured private inquiry review and a dry run never get hands. Free time (§22.7) is not a third: it may only *read* her desk and skills before it
  decides, and what it decides to do is filed as a goal and done in that goal's steps. One tick is still one intention (§15), but the step it takes is worked as far as her
  hands go: she answers with a `use` line — a `use <hand> {` run onto the end of a sentence is the
  same call, and **MUST** be read as one (live, GLM wrote a whole chain as one paragraph and none of
  it ran); mid-line the brace is what separates a call from prose about one — the hand runs through
  every precondition below, its
  result comes back as the next message, and she is asked again — until she ends on prose or
  the step's calls are spent, past which a `use` line is dropped rather than run
  (`mind/handwork.py`). A goal step's calls are `MIND_GOAL_MAX_HANDS` (**8**), a night job's its
  `max_hands` (§21.2), and both **MUST** stay within `TOOL_MAX_CALLS_PER_TURN`, the number a
  reply gets; the clamp is applied where the call is made, and the number her prompt states **MUST** be
  the clamped one. A step has its own number because a chain that resends the whole step grows
  with the square of its length. `MIND_COMPACT_FOLLOWUPS` (**false**, §22.4) can be set to `true`
  to shorten calls after the first. On 7 Oct a
  goal the stock-take had filed, under the reply's sixteen, read her desk ten times and listed it
  once before writing a single note — twelve hands, ~113k tokens of a 200k day in one tick. A step is shown each hand as one example line (`HANDS[tool].args`) and
  never the tool's description, so that example **MUST** name every argument she needs to use the
  hand fully; one it leaves out is listed, with its reason, in
  `tests/test_mcp_contract.py::UNSHOWN_TO_THE_MIND`, which fails on any other. `read_note` shown
  with a path alone is how she paged a 206-line document by deleting each page she had read. A done-mark beside any call in the step that ran finishes the goal (one
  beside a call that did not is §22.3's narrated finish) — beside
  `tell_them`, which is offered on every goal step and is not a hand (§18.2b), it finishes the goal
  once the message is delivered, and `tell_them` ends the step as off-tick work does. What she wrote
  *above* a `use` line is her reason for it; lines *below* it **MUST** be discarded, because they
  were written before the result existed — live, they were results she had invented. Discarded
  means from the step's transcript too: her turn goes back to her only as far as the end of the
  call that ran, so a second call written under the first is asked for again rather than left in
  the transcript with one result under both — live, she then wrote the missing result herself.
  Work that
  finishes off-tick (§7.6) ends a goal step early, and the goal waits for it. A research night
  (§21.2a) offers her other hands in its rounds beside the web moves, each costing a move, and
  never `research` itself. The trace names every call with its verdict — `ok`, `denied` or
  `error`, the verdict in `calls.jsonl` — and a call that did not succeed **MUST NOT** be realised
  or counted as dispatched.
- §26.3 **Preconditions are checked in DECIDE, not ACT.** Switches, allowlist membership, the cost
  class against the current activity state, budget pressure against `MIND_TOOL_PRESSURE_CEILING`,
  the daily cap `MIND_TOOL_CALLS_PER_DAY`, and the fingerprint cooldown. A blocked hand **MUST**
  appear in the tick trace as a scored runner-up carrying its reason, not as an exception inside an
  act that already committed. Two cost classes: **cheap** (the desk, `set_timer`) is a step in goal
  work and is allowed in any state. While she is ENGAGED, cheap hands **MUST** stand down when
  `MIND_TOOLS_DURING_CHAT` says so: `off` always, `on` never, and `auto` (the default) exactly when
  `UTILITY_MODEL` names a local route (`ollama/`, `lm_studio/`, `gguf/`). A local utility model is
  the machine her reply is using, and it cannot do both; a hosted one can, so her hands keep
  working through the conversation. The same answer decides whether her own model calls give
  way to the conversation (§17.4). An unrecognised value **MUST** be read as `auto`. **expensive**
  (`research`, `read_page`, `web_search`, the two cameras) is one whole tick's intention and
  additionally requires its backend to be configured and DORMANT/DREAM **or** the user absent —
  including while she is talking, when the cheap hands are not standing down. The web hands
  additionally require budget pressure under `MIND_TOOL_PRESSURE_CEILING`; the cameras **MUST NOT**.
  The ceiling measures model tokens, and a web hand's result is read back into her prompts, so it
  spends them; a render's cost is the image, which the token budget never counts, and the cameras
  have their own rate bucket, the daily call cap and the fingerprint cooldown. Gated on tokens, a
  selfie she had been asked for sat held all afternoon behind a ceiling her goal work had spent
  (3 Oct). An expensive hand held back on those grounds while cheap ones are offered
  **MUST** still be named in the step's prompt, as hers but waiting, with the reason (the room, or
  the budget); a hand simply missing from the list reads as one she does not have, and live she
  wrote on her desk that she had no web tool about a search that was only waiting for the room to
  empty. A reach for a held hand anyway is refused with that same reason, not with the activity
  state.
  Her tool server is spawned unawaited (§7.2), so the mind starts before her hands exist, and
  the first tick after a restart is the one carrying the suspend gap and every overdue wakeup.
  When her hands could be offered at all, that first tick **MUST** wait for discovery to answer —
  wired or failed — for at most `HANDS_BOOT_WAIT_S` (60 s), on the mind's own task: boot, the
  port and the other characters' rooms **MUST NOT** wait with it. A hand blocked because discovery
  has not answered yet **MUST** say *her hands are still starting*, not that no tool server is
  running: the second is the answer for a server that is absent or failed, and the trace must not
  report a restart as an outage.
  A call refused by the fingerprint cooldown **MUST** tell her, in the second person, that she
  already made that exact call, how long until it may be made again, and to work from what it gave
  her or ask for something different — never a bare timer, which reads as a rate limit she can go
  round. A repeat `read_page` whose page is on her shelf (`knowledge/reference/`, found by its
  address) **MUST** instead return that copy, marked `from your shelf` with when she read it: the
  cooldown exists for somebody else's server, and nothing goes out, so it books neither the ledger
  nor the day's count. Every other precondition still applies first. On 7 Dec 2026 a goal step was
  refused a README shelved the day before five times in two days, took the refusal for the site's
  limit, and spent its calls trying to get past it.
- §26.4 **Hard caps, absolute.** `MIND_TOOL_CALLS_PER_DAY` (**64**) is a cap and not a governor: unlike
  `MIND_DAILY_TOKENS`, which is a post-hoc estimate, it is checked *before* dispatch and refuses.
  It rolls at local midnight beside `MIND_MAX_INTERRUPTS_PER_DAY`. For the mind and only the mind,
  budget pressure is likewise a precondition rather than an estimate reconciled afterwards.
- §26.5 **A kill switch that works mid-flight.** Revoking `hands` on a running character **MUST**
  take effect before her next tick without a restart. It cancels nothing already dispatched — a run
  halfway through somebody's website cannot be recalled and pretending otherwise would be a lie —
  and every subsequent call is denied, in the audit. **Granting works the same way**: a switch that
  only turns off is a fuse, and because off is invisible (§26.1) a grant that silently failed would
  leave nothing in the trace to say why she never reached for anything again.

## §27 — Tests (the hard gate)

`pytest` **MUST** ship and be green from the project root, entirely offline — fakes for STT/TTS/VAD,
a fake tool runner, an in-memory MCP session for the contract
tests, and `VirtualClock` for everything timed. All mind tests run on `VirtualClock` + the real
brain with fake models.

- §27.1 **Mechanics.** The reactive body: emotion and tool-tag parsing (whole, split, unknown/
  unclosed/oversized dropped, never spoken; a closer with whitespace in it (`}] ]`) closed at the
  right place rather than swallowing the stream, a marker one bracket short salvaged, raw newlines
  and unescaped quotes inside a prose argument repaired, a marker that still won't read told to her
  once rather than swallowed; a continuation that repeats the previous pass's lead-in dropped,
  and one that merely opens the same way kept whole); the tool loop end-to-end over a scripted fake stream
  (guard consulted, result reaches the continuation, call cap enforced, tool error still completes
  the turn); **barge-in mid-continuation cancels and persists nothing**; guard allowlist/rate-limit/
  audit; the real MCP server's contract (`list_tools` = exactly four, three with selfies off; schema,
  bounds, the `take_selfie` slot contract — named template keys render from the
  library, anything else passes through verbatim, the contract refuses nothing); the selfie lab (a started contract becomes a PNG + provenance
  sidecar and an `image_url` message in sim time; the announce cue offered and dropped when busy; a
  broken forge becomes a quiet message; a camera that can't run fails its shot by name and is
  never swapped for mock); timer scheduling
  and queued announcements; every §4 op's event shape including `rain`; the hub (typed
  fan-out, sticky replayed last-write-wins, a full queue drops without blocking, thread-safe publish);
  the SSE route and the world `/ws/voice` route (greeting-once, noise-drop, barge-in, ambient
  injection reaches the client and is not persisted, the transcript tee, expressions on the bus and
  off the wire); the debounced `SpeechGate` and the transcript sanity filter (an all-noise utterance
  dropped while a real one is taken); first audio precedes tool execution on a tool turn; the §3.4
  palette map (every brain palette name has a frontend catalog entry — source-scanned); the §2.5
  situation block (the stated time is the injected clock's and moves when it advances, the embodiment
  truth present verbatim — never "no body", weather following the sticky scene state, pending
  timers listed and leaving when they land); the desktop launcher and both bodies honouring the flag;
  and an end-to-end turn over the **real brain** proving one corpus line + one Vault commit. The mind:
  one intention per tick and the trace shape; REST majority over a quiet simulated day; the ENGAGED
  preempt from any state; one git commit per dirty tick and none for a resting tick; the murmur
  needing company, quiet, and IDLE (and never appraising into an empty room); goal work silent and
  journaled; the budget debited by her own words; activity drift down the ladder, the DREAM window,
  budget pressure shedding IDLE, and restart-resume; gate-1 ordering (nothing outranks the person
  speaking) and the surprise bonus; gate-2 quiet hours as a gate, the hard daily cap, the shown
  factors; the world model (situation assertions verbatim, presence arithmetic, expectation met vs.
  violated, `query(at=…)`); knowledge (drop→scan→ingest→cited search, re-ingest replaces, forget, the
  memory boundary, the failed-ingest degrade); DREAM (backlog excludes today, oldest-first resumable
  budget, dedupe, salience-2.0 indexing, the offline heuristic); the DREAM **pipeline** (priority
  order, the shared budget leaving a backlog not an overrun, a day priced by its prompt and not by
  its file, a job at the ceiling not taking the cheap jobs with it, the first item always running, per-job
  resumable progress, a once-a-night job not walking backwards through history, a job that wrote
  nothing still clearing its day so the ladder can leave DREAM, a failing job neither ending the
  night nor marking its day, the dry run that thinks and writes nothing, and the report carrying the
  prompt verbatim — `test_dreamjobs.py`); the roster **a character owns** (a job file switching a
  builtin off, retuning one without replacing its `work`, a new name becoming a job, a mangled file
  costing one job and not the night, a README not being a job, a file unable to force on a job the
  house has no backend for, and the seeded files reproducing the built-in night byte for byte —
  §21.2); **who is thinking** (`test_mind_soul.py`: two different cards producing different private
  prompts and different diaries — the one test that fails on a mind whose prompts carry no persona;
  the preamble holding identity and nothing turn-shaped; `brief` dropping what places her and
  keeping what she is; `MIND_SOUL_IN_PROMPTS=off` restoring the old prompt exactly; a soul that
  raises costing the block and not the step; the render cached, and invalidated by `soul/` mtime so
  an approved self-edit lands without a restart; and the conversational prompt not moving); her
  **desk** (every climb, dotfile and symlink out refused
  by one enforcement point, the ceilings, the digest being an index not the contents, the skill
  catalog costing a line per skill, a disabled skill leaving the catalog but not the disk, a mangled
  `SKILL.md` costing one entry — `test_workspace.py`) and its hands (unadvertised without a vault,
  a note round-tripping, a refusal that names a working path, every argument documented where she
  reads it — `test_mcp_contract.py`); goals (roundtrip, dedupe,
  commitment-aware reconsideration, promise extraction incl. negations); the SOUL gate (constitution
  refused even gated and never queued, identity surfaces gate-only, low-risk applies, unknown fails
  safe, approve applies + commits, reject leaves no change, vault jail); the routes (snapshot, journal,
  decision-as-signal consumed on the next tick and journaled, 404, the 503 + health truth when
  mindless, the DREAM roster in priority order, a hand-run night answering with its prompts, dry vs.
  wet, and the ladder not moving because you pressed a button); and the boot path (`create_app` over the real brain: mind running, health/boot reporting
  it, the §19.2 seam actually wired).
- §27.2 **The scenario battery** — multi-day sim-user runs asserted over the tick trace, because "it
  felt right when I watched it for an evening" is not a gate: **the interview was Tuesday** (told
  Monday; user leaves; exactly one reach-out, inside the right window Tuesday, visible SILENT restraint
  before it, factors in the trace, nothing spoken into the empty room); **the dark weekend** (user gone
  60 h: not one message, but DREAM consolidated Monday into facts, DORMANT visible, REST majority, the
  journal carrying the night's work); **the machine sleeps** (a 10-hour power-off: one suspend-gap
  catch-up, journaled, not re-sensed); **her own promise** ("I'll sleep on cat names" → a `reach_out`
  goal with promise provenance and a due time, journaled as made); **a timer is a promise** (announce
  queues while nobody can hear, delivers when a page attaches).
- §27.3 **The house (Part III).** The card parser against malformed, oversized and hostile PNGs
  (`test_characters_card.py`); registry round-trips, schema refusal, path escapes, and rollback on a
  failed write (`test_characters_registry.py`); import as a transaction — a failure leaves no
  partial character, a generic card lands under review, a name collision takes the next id
  (`test_characters_importer.py`); the host — overlapping storage refused at construction, per-character
  config resolution and Telegram pair resolution, routing to the right runtime, the profile save that
  accepts a review, portrait cache headers, her own connection beating the profile she points at and
  an override cleared handing her back to the `.env` (`test_host.py`); the live model swap — both
  providers and the memory store's reference rebuilt, the per-call knobs needing none, a registry
  string coerced or refused, an injected model left alone (`test_rewire.py`); and the migration — check/dry-run/run,
  the refusals of §33.3, legacy roots left untouched, the marker written last, and the default
  portrait installed exactly once (`test_migration.py`).
- §27.4 **The process (§10.6).** The runtime lock as the only answer to "is she running" — a pid
  file nobody holds naming nobody even when that number is a live process, `yurios stop` refusing
  to signal the stranger who inherited it, a real holder found and the runtime freed when it dies,
  and a second start refused; the supervisor restarting her and recording why, a crash loop stopping
  after its budget and saying so, a run that stayed up refilling it; the exit record carrying the
  end of the log and `yurios status` reading it back; `yurios log` tailing rather than loading the
  file; and `/api/health` answering `ok: false` with the reasons named while a fallback still reads
  as working (`test_daemon.py`).
- §27.5 **The 3D world engine (§40.13).** `./scripts/check.sh` runs an `engine` stage executing
  `(cd engine && npm run check)` — TypeScript typecheck, package-boundary architecture rules, the
  offline vitest suite, and the production build — running even when earlier stages fail. Engine
  Playwright browser tests remain opt-in outside the gate.

## §28 — Extends to

The ladder's last rung inside one process; every seam past it is already shaped. The **two-tier
split**: the mind's stores speak narrow contracts over an in-process seam — promoting them to a wire
protocol and the engine to a supervised per-character process is a topology change, not a rewrite, and
it brings the broker (the Guard's grown-up form), the model router's privacy boundary, and true
one-loop conversation (§15.3's named rung) with it. The **workshop**: a sandboxed workspace beside the
Vault where ACT dispatches real work — research, code, builds — to an embedded harness and never awaits
it (the selfie lab's start-don't-await rule, generalised), with §23.2's gated flow as the one door from
work-product to self. The **temporal knowledge graph** behind `WorldModelStore`'s unchanged contract
when "what was true when" starts to bite.

And **distribution** — the last item on this list, and the one that is now **built** (§28.1):
this Vault's SOUL exports as a `.PNG` character card and boots on someone else's machine, which
is the point of the whole ladder — the companion you own, that you can move by copying a folder.

### §28.1 — The card studio (built)

`yurios/characters/exporter.py` is the importer's mirror: it resolves `soul.yaml` against the
soul files the mind has been living in, flattens them into a Character Card V3 (`ccv3` + a `chara`
fallback, `tEXt`, spliced after IHDR), and carries the soul files **verbatim** in a
`data.extensions.yurios` block so a re-import reconstructs `vault/soul/` byte-for-byte rather
than re-deriving flattened prose with holes in it. Published as `docs/card-format.md`, so the
format is a contract other runtimes can read rather than a quirk. `generation` counts the hops;
`growth` carries counts and never content.

Three things the flattening gets wrong if you write it naively, all pinned by test: `{{user}}`
and `{{char}}` **MUST NOT** be expanded (the loader expands them because it is building a prompt;
an export that did would bake the exporting user's name into a stranger's card); `BOOTSTRAP.md`
is consumed-once (§9.8), so `first_mes` **MUST** fall back to a return greeting on exactly the
grown characters this feature exists for; and the export is *authored* from an allowlist, never
copied from `card.json`.

**The scrub** (`yurios/characters/privacy.py`) is the load-bearing half, defended four times:
the exporter takes no path from any caller, so the private surfaces are never named; the SOUL
reader is jailed and refuses `USER.md`, `MEMORY.md` and the manifest's own `runtime_only:` list
however a `fields:` reference asks; the card is built key by key from the V3 allowlist; and then
canaries harvested from *this* vault's private surfaces are asserted absent from both the card
and the final bytes. Credentials and a distinctive `USER_NAME` are hard blocks at any length —
and `privacy.py` is the only module in the export path permitted to read `os.environ`, so the
module that can see a secret cannot emit one and the module that emits cannot see. A passage
present in both her soul and a private surface is the honest hard case (she learned it, you
approved it at the §23 gate) and fails **closed** pending one human acknowledgement.
A hard block is not the last word either. A name is an ordinary word often enough ("never
yours to grant alone", in the stock slow-burn block, for a user called Grant) that refusing
outright made export unusable for whoever had one, with nothing in the card they could
reasonably be asked to rewrite. So every match **MUST** carry where it landed — the card field
as a person would look for it (`description`, `soul/PERSONA.md`, `blocks/slow-burn/BLOCK.md`),
the line within it, and the card's own words either side — and every hard block except a
credential is reviewed rather than refused: it fails closed under `review_required` with the
soul overlaps, and ships once a human who has seen where it is acknowledges it. A credential
alone stays `leak`, with no override, and its value **MUST NOT** appear in the refusal.
The dashboard's Export PNG action and the studio **MUST** show these matches in a dialog —
each with its field, line and context, the match marked, rendered as text — and offer
explicit confirmation when review is required; a `leak` opens the same dialog with no
confirmation. They **MUST NOT** download an error response as a card or acknowledge a review
automatically; other failures **MUST** remain visible in the drawer. Confirmation applies only
to that export of that character.

A card starts the relationship at zero: `USER.md` arrives empty, `memory/`,
`goals.md`, `corpus/` and `traces/` are empty, and the new Vault's history begins at one commit
(`soul-src`, D-014). The import path **MUST** seed a Vault the way `scripts/seed_vault.py` does,
`MEMORY.md` included: it is `runtime_only:` because it is *memory*, so it lands as
`memory/semantic/facts.md` + `forgotten.md` and **MUST NOT** also be written under `soul/`, where
nothing reads it and her gated self-edits (§23) would be offered it as a place to put a memory. The studio (`/studio/`, `web/studio/`) is the surface: create a character
without a card to import, edit one as prose with her own grown edits marked and diffable, pick a
portrait or a selfie, and read what stays on the machine before pressing export.

Two things on that page are **not** card fields and say so: her selfie library (§7.6) and her
setting (§2.5). Both are files in her own storage that the card decides at import and never
carries back out, and both therefore load and save on their own endpoints rather than through
the draft. The setting's AI pass follows the optimiser's rule (§30.6) exactly — the model
proposes prose, the page shows it, and the ordinary save is the only thing that writes. Her body
(§6.8) is a third such page, and the plainest: it is not even hers alone, but the house's library.

The studio shows **one section at a time** — the rail switches it and the URL's `#section` keeps
it, so a reload, a link or the back button lands where you were — with previous/next steps at the
foot so it still reads top to bottom. A section that is not shown is not built, and loads nothing.
The face picker **MUST** page her selfies (`GET /api/characters/<id>/selfies?offset=&limit=`,
newest first, 24 to a page, with the shelf's `total`) and draw each from a thumbnail
(`…/selfies/<name>/thumb`: a WebP inside 240×360, made on first ask under her folder's
`cache/thumbs/` and remade when the selfie is newer, `characters/thumbs.py`) — never the full PNG,
of which a shelf of a hundred is a quarter of a gigabyte. Adopting a selfie still copies the PNG.

---

# Part III — the house (§29–§33)

Parts I and II specify **one** companion. YuriOS 0.2 runs a house of them: the process that
starts is a **host** which owns the registry, the storage tree and the ports, and starts one
isolated **runtime** — the whole of Parts I and II — per character. Nothing in Parts I or II
changes; a runtime knows its neighbours only through simulated world perception (§40.9), and
Vaults remain isolated.

## §29 — The host and the character registry

- §29.1 **The storage tree.** `DATA_DIR` (default `./data`) is the root the host owns. Under it:
  `characters.json` (the registry), `connections.json` (§31.1), `archives/` (§29.6), and
  `characters/<id>/` — one self-contained root per character holding `source-card.png`,
  `card.json`, `portrait.png`, `vault/`, `corpus/`, `traces/`, `tool-logs/` and `selfies/`
  (`characters/models.py`'s `CharacterPaths`). A character is a directory: moving her is copying
  it, which is the Part I promise held at house scale.
- §29.2 **The registry is one atomic JSON file.** `characters.json` carries
  `{schema_version: 1, characters: […]}`; an unknown `schema_version` **MUST** be refused, not
  guessed at. Every write is a whole-file atomic replace (temp file → `fsync` → `os.replace` →
  directory `fsync`, `characters/registry.py`), and an in-memory mutation that fails to persist
  **MUST** be rolled back, so the file on disk and the process never disagree. Persisted paths
  **MUST** be relative to `DATA_DIR` and **MUST NOT** escape it on load — a registry is portable,
  and a path that climbs out of the tree is a rejected registry, not a warning. On a failed
  upsert, rollback **MUST** restore the persisted row even if the caller mutated an in-memory
  record before the write.
- §29.3 **Ids.** A character id is 1–64 characters of lowercase ASCII, digits, `.`, `_` or `-`,
  derived from her display name, with `_v2`, `_v3`… appended when the name is taken. The id is
  the URL segment, the env-var suffix (§10.5) and the directory name — one identifier, everywhere.
- §29.4 **Isolation is checked at construction.** `CharacterHost.__init__` **MUST** refuse to
  build when any two characters' writable roots overlap — equal, or one inside the other. Two
  minds sharing a Vault would interleave commits and consolidate each other's memories; the host
  fails loudly at start rather than discovering it at 3 a.m. in DREAM. Process-level isolation is
  explicitly *not* provided (§26): runtimes share one event loop and one address space.
- §29.5 **Lifecycle.** `start(id)` builds a runtime app for exactly one character and starts it;
  a character that is disabled or still under review (§30.3) **MUST NOT** start. Start/stop/restart
  serialise on one lock. A runtime that fails to start leaves the host up with that character in
  `failed` and its error kept for the board — one broken companion is never a down house. At boot
  the host starts every character that is `enabled` **and** `autostart` **and** not under review,
  and a failure there is skipped, not fatal. Shutdown stops runtimes in reverse start order.
  Stopping a runtime **MUST** reject new turns and cancel or finish admitted HTTP and voice
  turns before closing their model, voice, and memory dependencies or reporting Stop complete.
  A turn whose reply has already posted is past cancelling: its post-turn writes **MUST** run
  to completion, and Stop waits for them — for a text turn, for the whole turn, so its request
  is answered as the turn it was. Memory work a turn gave way on (§2.6) is waited out the same
  way once an attempt at it has begun; owed work still waiting for a quiet moment **MUST** be
  dropped at Stop, with a log line naming the turn and what it owed. Stop **MUST**
  end her mind and her timers before it closes the channels, the camera or the research desk they
  act through. Stop **MUST**
  prevent new retry attempts and wait for shielded writes that can still enqueue work
  before it discards the queue and closes the index. A request whose turn Stop
  cancelled is answered 503, and an open voice socket is closed with 1012 (service restart), not
  dropped.
  Disabling a running character through her profile **MUST** stop that runtime, including when
  the same save changes a setting that would otherwise require a restart.
- §29.6 **Archive and purge are different acts.** `archive` stops the runtime and *renames* her
  root under `archives/<id>-<timestamp>` — her files survive, she leaves the board. The archive
  folder **MUST** carry `archive.json`, a snapshot of the registry row (bindings, loops,
  lifecycle) taken before the row is dropped, so unarchive can restore her rather than invent a
  new one. `POST /api/archives/<name>/restore` is the inverse: move the tree back to
  `characters/<id>`, restore the row, refuse if the id is taken. An archive written before this
  snapshot **MUST** still restore from `card.json` with a disabled lifecycle rather than be
  unrecoverable. `purge`
  deletes the root and **MUST** require a confirmation string matching her id or display name.
  Nothing else may delete a character root.
- §29.7 **Routing.** The host serves the switchboard at `/`, a character's page at
  `/characters/<id>/sanctuary/`, and dispatches `/api/characters/<id>/…` and `/ws/characters/<id>/…`
  into that character's runtime by rewriting the path to the runtime's own `/api/…` or `/ws/…`
  — so every Part I route exists per character, unchanged, and the runtime is unaware of the
  prefix. A request for a character that is not running **MUST** answer 404 with a plain reason.
  One **primary** character (the first enabled autostart one, else the first to start) additionally
  answers the unprefixed Part I routes, which is what keeps the single-companion install, the
  terminal channel and the desktop window working with no character in the URL. With no character
  running, those routes answer 503.
- §29.8 **Snapshots, backups and restore carry the whole character.** Export is identity (§30.5)
  and clone is a copy on this node (§36.3). A backup is the third act: everything she is, in one
  file (`characters/backup.py`). The file is a zip holding `manifest.json` (format
  `yurios-character-backup`, a version, her registry row as §29.2 persists it, and the bodies
  listed below), her root under `character/`, and under `bodies/` every **uploaded** library body
  (§6.8) she wears. Without the row a restore brings back her memories wired to the house
  defaults, and without the bodies she comes back in a stranger's body. Builtin bodies stay out,
  because every install ships them. `cache/` stays out because it is derived from files the
  archive carries. Links and special files in her tree **MUST NOT** be followed. Her `.env` keys
  (§11.4.1) **MUST NOT** be included: they are secrets and belong to the house file, and the
  connection profile is carried by name only (§31.1). A backup carries every `PRIVATE_SURFACES`
  record on purpose, so it **MUST** only be served to the owner, like every other `/api` route. It
  is not a card and is never offered as one.
  Every file in it **MUST** be listed with its SHA-256 in `checksums.sha256` (format version 2, one
  `<digest>  <member>` line per file, the shape `sha256sum -c` reads), and the manifest **MUST**
  carry that list's own digest. The list **MUST** be split on `\n` alone, as it is written, since
  every other line separator is legal in a file name. A member whose name holds `\n` **MUST** be
  refused when the backup is written, not when it is restored. Restore **MUST** check the list against the manifest, refuse a
  member the list does not name and a listed member that is absent, and compare each member's
  digest as it unpacks. A body whose bytes do not match stops the whole restore and is taken back
  out of the library, because changed bytes are a changed backup, not a refused body. An upload
  **MUST** be read back whole against the list (`verify_backup`) before it is answered, so a
  changed or damaged file is refused while the answer is still "what it holds", before anybody
  chooses *replace*; the answer says how it was checked. A version 1 file, which has no list,
  still restores, checked by the zip's CRC-32 alone, and the answer says that too. A CRC-32 sees
  most accidental damage but not a member taken out or added, nor bytes rewritten with a fresh
  CRC; the list sees all three. It is integrity, not authentication: whoever can rewrite the file
  can rewrite its list and manifest with it, and **MUST NOT** be described as tamper-proof.
  A **snapshot** is that file kept on this node at `snapshots/<id>/<id>-<stamp>.zip`. A **backup**
  is the same file prepared under `DATA_DIR/.backups/` and fetched once by a one-time URL, so the
  browser's download manager streams it to disk. Neither a purge nor an archive reaches the
  snapshot shelf. The copy **MUST** be of a quiet tree: a running character is stopped for it and
  started again afterward, she is marked busy so nothing can start her mid-copy, and the copy runs
  off the event loop under the lifecycle lock. A source that fails to come back **MUST** be
  reported beside the result, never in place of it. These are the same rules as clone (§36.3).
  **Restore** reads the manifest first and **MUST** refuse an unknown format version rather than
  guess (§29.2's rule). It then unpacks into a staging folder on the same filesystem and makes it
  visible with one rename followed by the registry row (§30.2's transaction). Unpacking **MUST**
  refuse absolute paths, `..`, backslashes, links, encrypted entries and members outside the
  format, and **MUST** bound the archive size, the entry count and the bytes actually
  decompressed rather than trust the zip's own claims (§11.6's posture). Restore runs in one of
  two modes. *new* lands under her own id when it is free, else under a derived one named
  "(restored)". *replace* lands in her place, and **MUST** archive the character it replaces
  (§29.6) rather than delete her, so a roll-back is itself one unarchive away. The file **MUST**
  be unpacked *before* she is archived, so a backup that will not restore costs nothing, and a
  failed install after the archive **MUST** put her back. A body the library lacks is re-added
  through the library's own upload checks and worn under the id that gives. A refused body costs
  her the body, never the restore. An **uploaded** backup is a file from outside the node, so it
  **MUST** restore disabled and under review whatever lifecycle it recorded (§30.3). Restoring
  an upload **MUST** verify its Git metadata against the archive integrity checks and discard it,
  including nested repository metadata, Git attributes and submodule configuration. The Vault
  starts with a freshly initialized repository. A snapshot this node wrote keeps its Git history
  and recorded lifecycle. An upload streams to disk under its own ceiling,
  the one route allowed past the house request limit, and is answered with what it holds before
  anything is restored from it. An unrestored upload expires, as does an unfetched download.

## §30 — Character cards: import, review, edit, export

- §30.1 **The card reader is a strict parser, not a loader.** `characters/card.py` reads
  SillyTavern V2/V3 cards out of PNG `tEXt` chunks (`ccv3` preferred, `chara` accepted), and
  **MUST** bound everything before decoding it: file bytes, chunk bytes, chunk count, decoded
  metadata bytes, image width/height/pixels (`CardLimits`). A card is a file from the internet;
  an invalid V3 chunk **MUST NOT** silently fall back to a V2 one. A card that carries the same
  keyword more than once — the shape an edited-and-re-uploaded card actually arrives in — is read
  from the **first** payload in the file, and the parser **MUST** report the choice
  (`ParsedCard.warnings`) rather than make it quietly; the importer **MUST** carry that sentence
  into `NOTES.md`, where a reviewer reads, and **MUST NOT** let such a file import enabled however
  native it claims to be, since the block vouching for it is one of the payloads in question. The
  number of repeats is itself bounded (`max_card_chunks`).
- §30.2 **Import is transactional.** The whole character — source card, `card.json`, a
  re-encoded portrait, a seeded Vault with her SOUL files written from the card's fields, the
  empty corpus/traces/tool-logs/selfies roots, and a `git init` of the Vault — is assembled in a
  staging directory on the same filesystem and made visible with **one rename**; the registry
  entry is added last. A failure at any point **MUST** leave no partial character behind. The
  portrait is re-encoded from the PNG's pixels rather than copied, so no chunk of the uploaded
  file survives into the served image. The source PNG, parsed card payload, and a valid portable
  SOUL extension **MUST** otherwise retain their lossless fidelity.
- §30.3 **Every imported card arrives under review.** A `yurios` key inside a card is
  self-declared data, not an attestation. Every import is **disabled**, non-autostarting, and has
  `review_required` set regardless of that marker: her capabilities do not run, no mind wakes,
  and no utility-model refinement runs before review. Saving her profile once (§30.4) or approving
  explicitly is the human act that accepts the review and starts her. The switchboard **MUST**
  show a character under review as needing attention. Approval **MUST** say that it also lets her
  use tools subject to §44.6, and **MUST** offer *Approve without tools*
  (`POST …/approve {"hands": false}`) turns `LoopSwitches.hands` off (§26.1) before her first tick.
  Both switches in that series default to on, so without the offer reading a card and trusting its
  author with this machine's tools were one click.
- §30.4 **The SOUL files are authoritative; the card is the interchange format.** Editing a
  character's profile writes `card.json` *and* rewrites the corresponding SOUL sections in her
  Vault (`description`/`system_prompt`/`post_history_instructions` → `CONSTITUTION.md`,
  `scenario` → `SCENARIO.md`, `first_mes` → the cold open, `personality` → `PERSONA.md`
  frontmatter, `creator_notes` → `NOTES.md`, `name` → `soul.yaml`), and **MUST** commit the
  Vault. Prompts are assembled from the SOUL (§2.1), never from `card.json` — so an edit that
  did not reach the files would be an edit that did not happen.
  The converse binds as hard: a save **MUST** rewrite only the fields it *changed*, measured
  against what `GET …/profile` returned, never every field it carried. The profile route reads
  `card.json`, which a SOUL edited in the studio can outgrow and a character seeded from
  `soul-src/` does not have at all — so re-sending a value that was only shown can duplicate a
  section the importer split, or replace `## Identity` with a blank. A blank `name` is not a
  rename, and reaches neither the registry nor `soul.yaml`.
  Template creation and Studio **MUST** carry authored `PERSONA.md#Inner life` and
  `PERSONA.md#Growth` as distinct optional fields. When authored they join the
  description after Manner, in that order, across preview, saved SOUL, prompt and
  native card round trip. A missing section on another card stays empty. Saving
  an unrelated field **MUST NOT** activate unmapped prose from legacy files.
  These are character design. Private development records (§43.1) never ship.
- §30.5 **Export is identity, never intimacy.** An exported PNG carries her portrait with both a
  `chara` (V2) and a `ccv3` (V3) chunk built from `card.json` — identity, persona, scenario, lore.
  It **MUST NOT** carry `USER.md`, relationship memory, the corpus, traces, tool audit, selfies
  or any credential. Sharing her is sharing who she is, not who you are. Her blocks travel as
  designs and never as progress (§41.8): a new owner starts each one at its first stage.
  Export framing **MUST** default to the selected image's original dimensions and pixels
  (after orientation), without adding borders, resizing or cropping. The studio and API
  **MAY** offer explicit padding or cropping to a 512 × 768 canvas.
- §30.6 **A foreign card is re-filed on the way in, and may be re-filed again by a model.**
  Every card site lays a character out differently and there is no schema to parse, so the
  importer **MUST** make a mechanical best effort and the studio **MUST** offer a better one.
  The mechanical half (`characters/cardsplit.py`) routes the card's `description` into the four
  backbone sections by reading its section headers, and **MUST** be lossless: every line lands in
  exactly one section, in its own words, and a layout it cannot read leaves everything under
  `#Identity` — which is what the importer did before it existed. The model half
  (`characters/optimize.py`, `POST /api/studio/optimize`) sends the whole draft to a
  user-chosen model, which may move, split, merge and re-register any field, and takes a free-text
  instruction from the user for the second job this serves — not repair but preference
  (*"she is too guarded; make her devoted from the first line"*). It **MUST NOT** write:
  the route returns a proposed draft plus a field-by-field diff, and only the ordinary studio
  PATCH (§30.4) reaches the Vault. That is also the injection boundary — a card is a file from
  the internet, so the worst its text can do is propose an edit a human then declines. The
  model's answer **MUST** be merged against the draft's own types, never trusted as given, and a
  truncated answer **MUST** be salvaged down to the fields the model finished and reported as
  partial rather than presented as a complete pass. The optimiser re-files; it **MUST NOT** invent
  facts about the character. `examples` is the one exception, because most cards ship none and an
  empty examples field is the difference between a model that has heard her speak and one guessing
  from adjectives: where a card has no examples the optimiser **MAY** compose them, bounded to
  demonstrating a voice the card already describes — an example asserting a new fact is an invented
  fact — and where a card *has* examples they **MUST** be kept as the author wrote them. `scripts/bench_cards.py` scores a folder of
  real cards through the whole path, because "does the importer handle foreign layouts" is not a
  question one card can answer.
- §30.7 **The optimiser runs in passes, because the reply voice thinks.** A reasoning model spends
  its `<think>` tokens out of the same window as its answer, and a local model is routinely
  *loaded* with a context far below what it supports. One call carrying a whole card is therefore
  not a slower design, it is a broken one: measured on a 12B local model, the single-call form
  spent every available token reasoning and returned an empty string. So the re-file **MUST** be
  split into passes that each send only the material informing their own group and ask for only
  that group, run sequentially over the accumulating draft; each pass's budget **MUST** carry a
  flat reasoning allowance on top of its answer estimate; and a pass **MUST NOT** write outside its
  own fields. A pass that fails **MUST NOT** discard the passes that succeeded. An answer that is
  empty because the model reasoned until the window closed **MUST** be reported with the numbers
  that identify it — the window it stopped at, the prompt's share of it, and the tokens spent
  thinking — because the remedy is a setting the user can change and a shrug is not. A run of
  several sequential model calls is minutes long, so the route **MUST** be able to report progress
  as it happens — a line per pass start, retry, completion and failure — and the studio **MUST**
  show it; a button that shows nothing for minutes is indistinguishable from a broken one. That
  reporting **MUST** be decoration: a listener that fails, or a client that hangs up, **MUST NOT**
  change the result of an optimisation, and the endpoint **MUST** still answer with a single
  object for a caller that did not ask to watch.
- §30.8 **The cards that ship are one click away, and still under review.** The install's
  `cards/` folder (`characters/shipped.py`) is listed by the switchboard's import dialog a page at a
  time — ten, with a pager only once there is an eleventh — in file-name order, each card with its
  name, version, creator, an excerpt of its creator notes and the blocks it carries (§41.8), which
  is what tells two cards of one name apart. `GET /api/cards?offset=&limit=` parses only the
  page it returns, through the strict parser (§30.1); a file the parser refuses **MUST** still be
  listed, with its reason and nothing to import, so a card dropped in the folder never just fails
  to appear. `GET /api/cards/<file>/thumb` serves a small WebP of it, trimmed of a flat letterbox (a card
  padded out to 512 × 768 is otherwise mostly bars at that size); the listing's `thumb_v` is
  its URL's `?v=`, a string that **MUST** change with the file and with the kind of thumbnail. `POST
  /api/cards/<file>/import` **MUST** go through the same importer as an upload, so a shipped card
  arrives disabled and under review like any other (§30.3) — shipped is where it came from, not
  an attestation. Both resolve `<file>` against the listing, never by joining it onto a path, and
  answer 404 for a name the listing does not hold. A wheel install has no `cards/`, and the dialog
  then lists nothing rather than an error.

## §31 — Connections and per-character bindings

- §31.1 **Named connection profiles.** `connections.json` (`{schema_version: 1, profiles: […]}`)
  holds `{name, backend, endpoint, api_key_env}` — a profile names *where* a model is reached and
  *which environment variable* holds the key. It **MUST NOT** contain a secret; keys live in the
  host `.env` and are read from the environment by name. On a first run with no file, the host
  seeds `default` and `legacy-default` from the host's own `.env` route, so an upgraded
  single-companion install already has the profile its characters point at. Profile endpoints
  **MUST** be HTTP(S) URLs without embedded credentials, query, or fragment; `api_key_env`
  **MUST** be `OPENROUTER_API_KEY` or use the dedicated `YURIOS_MODEL_API_KEY_*` namespace, so a
  profile cannot select unrelated process secrets. A custom endpoint **MUST NOT** be paired with
  `OPENROUTER_API_KEY`.
  A server that requires a key **MUST** be reachable from the switchboard alone, without editing a
  file by hand: `PUT /api/connections/<name>` accepts a write-only `api_key`, which the host writes
  to the `.env` it reads (never to `connections.json`, the registry, or a response) under the
  profile's own variable, `YURIOS_MODEL_API_KEY_<NAME>` from its name — never one another
  profile may be pointed at — and then retunes every running character on the profile (§31.4).
  A key already on the node is chosen instead by `api_key_env` alone: `GET /api/connections`
  **MUST** list the names — never the values — of the `YURIOS_MODEL_API_KEY_*` variables set,
  and the switchboard **MUST** offer them beside "no key" and "a new key", so one key is not
  pasted into a second line. On a house server's own address "no key" is the house's key —
  what a profile there with none of its own is sent (§31.2) — so each profile row carries
  `house_key` (the variable's name) and `house_key_set`, and the choice **MUST** be named as
  that key rather than as no key. A saved key **MUST** also be removable from the board:
  `DELETE /api/connections/keys/<VAR>?profile=<name>` takes a `YURIOS_MODEL_API_KEY_*` line out
  of `.env` altogether (and the panel's header with it once empty), moves *profile* to no key
  of its own if it pointed there, and is refused (409) while any other profile points at it. A key typed for a profile **MUST NOT** be written to `OPENROUTER_API_KEY` or to any
  variable outside that namespace, and is refused unless it is one line of printable characters
  with no whitespace, quotes or backslash, so the line reads back as exactly the value. A profile
  still selected by a character **MUST NOT** be deleted. `GET /api/connections/<name>/check?character=<id>`
  lists that profile's server through the config she would run with on it, so a missing or
  refused key shows before her next turn. Any model listing made for a character — her room's
  picker, the studio's, this check — **MUST** resolve url and key as if her chat model were
  already on the provider being listed, since her running config carries a key only for the
  provider she is on, and the listing is what she needs in order to move. A 401/403 from any model
  listing **MUST** be reported as a key the server wants, never as an unreachable server, and
  the picker that was refused **MUST** take the key in place — in her room, on her settings
  page, in the studio — rather than direct anyone to a setting elsewhere. The answer carries
  `key`, saying where a key for that listing goes: for a character, her connection profile
  (`scope: "profile"`, with the names of the model keys already on the node, the other
  characters sharing the profile, and `save`, `PUT /api/characters/{id}/connection/key`,
  which gives the profile a key already on the node by name or a new one under its own
  variable, leaves its address alone, retunes everyone on it, and asks the refused listing
  again); for the house's own listing, the house line (`scope: "house"`, `field`). A local
  server's listing **SHOULD** also say which of its models are in memory (`loaded`: LM Studio's
  developer API, `/api/v1/models` or `/api/v0/models`; Ollama's `/api/ps`), only ids the
  listing has, and every picker **MUST** list those first, marked active — the OpenAI-style
  listing is what is on disk, and the one the server is running is the one you came for. A
  server that cannot say marks nothing; it **MUST NOT** fail the listing.
- §31.2 **A character's record overrides the host default, field by field.** `config_for_character`
  builds a runtime `Config` from the host's, always replacing the character-scoped identity and
  paths (name, vault, corpus, traces, tool logs, selfies, the loop switches, her Telegram pair),
  and replacing a field only when her record names one: chat and utility model, TTS/STT backend
  and voice register, body backend and avatar model, plus any `.env` knob named in
  `models.options` (`temperature`, the reasoning switches, `MAX_REPLY_TOKENS`, `REPLY_LENGTH`,
  `CONTEXT_LENGTH`…),
  coerced to that field's own type — the registry is JSON, and a value that will not coerce is
  dropped with a warning rather than taking her runtime down. A blank binding therefore means
  *inherit*, which is what makes one `.env` still configure a house. A model id written through
  the API **MUST** be refused (400) when no provider could ever answer it — whitespace in it, or
  an empty `/` segment — rather than saved and left to fail every turn after; whether the
  server actually has that model is not checked at save time.
  **A named profile is the only custom connection grant**: a character record may select a
  profile but **MUST NOT** select an endpoint or environment variable directly. Character API
  writes carrying `endpoint` or `api_key_env` are rejected before any mutation. The profile's
  endpoint re-points the LM Studio, Ollama or OpenAI-compatible base url her models actually
  route to, and its
  `api_key_env` names the variable her custom-server key is read from. The endpoint and key
  **MUST** be applied as one provider rebuild. The host's OpenRouter key **MUST NEVER** be sent to
  a local/custom endpoint, and the host's `LMSTUDIO_API_KEY` **MUST NEVER** be sent to any url but
  the host's `LMSTUDIO_BASE_URL` — nor the host's `OPENAI_COMPATIBLE_API_KEY` to any url but the
  host's `OPENAI_COMPATIBLE_BASE_URL`: a profile that re-points her LM Studio or gateway elsewhere
  brings its own key or none, and a profile's key for Ollama never reaches an LM Studio; a key-only profile may select a hosted OpenRouter credential. Keys are
  read from the environment at resolution time and **MUST NOT** be written to the registry.
  An inherited endpoint that is verbatim the host's url for the *other* local provider is
  ignored — the seeded `default` profile carries whichever provider the host's own model uses
  (§31.1), and a character who moves to the other one inherits the host's url for hers.
- §31.3 **Loop switches are per character.** `mind`, `utility` and `dream` are registry fields, not
  just `.env` knobs: one companion may be a fully autonomous mind while another is reactive-only.
  Toggling `mind` **MUST** take effect on the live runtime without a restart; toggling `utility`
  or `dream` **MAY** restart her runtime, because they are wired at construction. A mind switched
  on live **MUST** be built exactly as one started at boot — in particular carrying her hands
  switch (§26.1), since a fresh mind's hands default to granted.
- §31.4 **Her brain settings change without a restart.** The model a character speaks through,
  its route, its key and its per-call knobs **MUST** be swappable on a running runtime: the
  providers are rebuilt from the live `Config` — which is *mutated in place*, since one object is
  shared by the runtime, the brain, the memory store, the mind and the VRAM parker — and
  `AppState.chat`/`AppState.utility` (and the memory store's own utility reference) are
  re-pointed (`world/rewire.py`). A stream already in flight holds its provider and finishes on
  it; everything after it speaks through the new one, in the same session, with the same memory,
  mind and voice. Pinning a newly chosen local model into LM Studio happens *behind* the answer, and
  the context gauge is re-probed when it lands. The embedder is explicitly **not** hot-swappable:
  changing it re-indexes the Vault (§2.1). `GET|PATCH /api/brain` (and `/api/characters/<id>/brain`,
  which is what the gear in her room calls) is the surface. A profile save (§30.4) **MUST** take
  the same path rather than restarting whenever it left everything the runtime was *built* with —
  her name, her voice, the utility and dream loops — where it found it. Her body is not among
  them — backend, VRM or Live2D rig: the desktop window and her rooms read it from the record
  when they open (§6.5, §6.8), so dressing her **MUST NOT** rebuild her. That decision is
  made by comparing the record before and after the save, not by which keys were sent: a client
  may post the whole form, and re-submitting an unchanged voice is not a reason to take her
  conversation down.
  The runtime **MUST** publish a sticky `brain` event containing `chat_model` and
  `chat_thinking` at startup and when either changes. Every room's model readout and
  thinking switch **MUST** follow it across open rooms. Its thinking toggle saves
  `chat_thinking` through the same brain API, applies to subsequent replies, and **MUST NOT**
  display a changed value before the host accepts the save. Before opening the bus, the
  room **MAY** seed those controls with a single read of that API.
- §31.5 **Whether her model's server answers is said, and a local one is started.** A
  character whose server is down **MUST NOT** open her room as if nothing were wrong.
  `providers/reach.py` names the servers behind the seams a runtime actually builds — chat,
  utility, and a server-backed embedder, one entry per (provider, endpoint), carrying the roles it
  serves; an injected model reaches no server and is never asked — and asks each with one request
  that costs no tokens: a local or OpenAI-compatible server's model listing (and whether each model
  she names is in it; for LM Studio the developer catalog of what is on disk too, since `/v1/models`
  may list only what is loaded), OpenRouter's key check. The states are `ok`, `down` (nothing
  answered), `refused` (a 401/403 — a key the server wants, never "unreachable", §31.1), `missing`
  (it answered without her model), `failed` (a turn through it failed for a reason the probe
  could not explain), `starting`, and `unchecked` (a hosted route with no free check; her turns
  are the check). A model listing that is empty or unavailable **MUST NOT** be reported as a
  missing model.
  - **Order at boot.** The check **MUST** run before her providers are built: an `lm_studio/…`
    model built while LM Studio is away becomes the GGUF fallback (§2.4) and stays one. A server
    that is `down`, on a loopback address, and one this machine has a command for — LM Studio's
    `lms server start --port <port>`, Ollama's `ollama serve` (detached, `OLLAMA_HOST` from the
    configured url) — is started and waited for when `MODEL_SERVER_AUTOSTART` (default on) allows.
    The command **MUST** be built only from a binary found on this machine and the configured
    url's port, never from anything a request carries; a remote server **MUST NOT** be started.
    One start per server at a time, process-wide, so characters sharing a server start it once.
    The boot board carries the check as `server` ("mind · model server"), and the pin step
    (§2.4) is skipped as "waiting for LM Studio" while that server is down.
  - **One sticky `connection` event** (`state` — the worst link's — `detail`, `links`, `busy`,
    `fallback`) is published at boot and whenever any of it changes; every room **MUST** show a
    banner from it while the state is `down`, `refused`, `missing` or `failed`, or a server is
    starting, offering "Start <server>" for a startable `down` link and "Check again" always. A
    dismissed banner **MUST** return when the state changes. `fallback` names what she answers
    through meanwhile (the GGUF runner, when it took over). Keys **MUST NOT** appear in the event.
  - **Keeping it true.** A turn that fails with an error from the model's own stack (LiteLLM,
    httpx, the providers) records why and re-asks the servers; a successful turn clears it; a
    failure from anything else (a tool) **MUST NOT** become a connection state. While a server is
    `down` it is re-asked on a slow beat, so one opened by hand clears the banner by itself. A
    server that comes back **MUST** put her back on it: providers that are the GGUF fallback are
    rebuilt (§31.4's path) and her LM Studio models pinned, behind the answer. A live model swap
    re-asks, since the new model may live elsewhere.
  - **Surface.** `GET /api/connection` (the snapshot), `POST /api/connection/check`, and
    `POST /api/connection/start`, which runs a command on the host and so **MUST** be the owner's
    alone (the §11 local/owner guard). `/api/health` carries the snapshot as `connection` and lists
    trouble in `degraded` as `model server: <detail>`.

## §32 — The switchboard

- §32.1 **The board is the front door.** `/` serves the character board (`web/dashboard/`): one
  tile per registered character with her portrait, name, state, model and voice, an import
  control, and a drawer with her journal, log and context history, followed by the
  **Worlds** section (§40.6) listing supervised 3D worlds with live SSE state, lifecycle
  actions, and the Create World wizard. Entering a character is a
  navigation to `/characters/<id>/sanctuary/`; entering a world navigates to `/worlds/<wid>/`;
  **leaving her room or a world returns to the board without stopping her runtime or the
  world** — a companion's life does not depend on being looked at. Every entry
  `index.html` the host serves — `/`, the board's own `/dashboard/`, the studio's `/studio/`
  (§28.1), `/worlds/<wid>/` (§40.6), and each of a character's four pages (§6.6, §6.7, §24.3) — **MUST** send
  `Cache-Control: no-cache`, for the same reason as the portrait route (§32.4): the hashed
  `/assets/*` beside it change URL when they change, but these names survive every rebuild, and
  a browser's heuristic freshness would otherwise serve yesterday's page until a hard refresh.
  The unhashed scripts and stylesheets those pages load by name (`/shared/…`, `/js/…`, served
  raw so the raw Live2D client runs the same file) are `no-cache` too, and every page the host
  serves — the raw Live2D entry included — **MUST** reference them stamped with their content
  (`?v=<hash>`): `no-cache` cannot recall a copy a browser already holds, a new address can, and
  nobody is expected to know to hard-reload.
  - **First conversation.** In a browser that saw first-run setup, offer a dismissible
    invitation on the board after configuration. For one available character, offer
    **Talk to Yuri** (using the character’s name) and **Text only** once the model transfer is clear. For several,
    ask the person to choose a card. Keep the board usable. A new conversation may
    offer two starters. Choosing one **MUST** fill an empty editable draft and **MUST
    NOT** send it, replace a draft, or cover an existing conversation.
  - **Returning.** Opening YuriOS **MUST** still land on the board. A browser may add
    **Continue** to the existing card for the last character who answered a turn sent
    from that browser. Use the mode of that turn (3D, Live2D or text), preserving card
    order, unread indicators and other entrances. Visits, automatic greetings and
    background messages **MUST NOT** change the shortcut. Store only the character
    id, registry creation time, mode and send time for it, locally to the browser.
    Match both id and creation time so a replacement character cannot inherit it.
    Omit the shortcut for a missing, unavailable or unreviewed character.
  - **Keyboard and recovery.** The character drawer **MUST** keep keyboard focus
    inside while open and return focus on close. A failed registry request **MUST**
    offer a retry and keep the diagnostic available. A failed read is never an empty
    registry.
- §32.2 **State is the truth, not a guess.** A character's reported state is `attention` when she
  is under review, else her mind's activity state when a runtime is up, else the host's own
  `offline` / `starting` / `ready` / `failed`. A failed character reports her error. The board
  **MUST** display an unrecognised state as unknown rather than inventing one.
- §32.3 **One design system.** The board, both bodies (§6.6) and the shared `.env` panel (§11)
  carry the same chrome (§6.3): entering a character must not feel like leaving the app. The board
  reaches the house file too, under **House settings**, a page of its own (§11.2) whose
  API the host serves itself, so it answers with nothing running. The drawer **MUST**
  link directly to the selected character's Settings, Night jobs, Selfie scenes and
  Skills tabs (§11.4). Quick profile opens the drawer's runtime profile editor.
- §32.4 **The API is same-origin JSON** (`web/dashboard/API.md`): `GET /api/characters`,
  `GET /api/connections`, `PUT|DELETE /api/connections/<name>`,
  `GET /api/connections/<name>/check` (§31.1), `POST /api/characters/import`,
  `GET /api/cards`, `GET /api/cards/<file>/thumb`, `POST /api/cards/<file>/import` (§30.8),
  `GET|PATCH /api/characters/<id>/profile`,
  `GET|PATCH /api/characters/<id>/brain` (§31.4 — also unprefixed, for the primary),
  `PATCH /api/characters/<id>/loop`, `PATCH /api/characters/<id>/controls`,
  `GET /api/characters/<id>/{portrait,export,journal,log,context-history}`,
  `POST /api/characters/<id>/{archive,start,stop,clone,approve,backup}`,
  `GET /api/archives`, `POST /api/archives/<name>/restore`,
  `GET|POST /api/characters/<id>/snapshots`, `GET|DELETE /api/characters/<id>/snapshots/<name>`,
  `POST /api/characters/<id>/snapshots/<name>/restore`, `GET /api/snapshots`,
  `GET /api/backups/downloads/<token>`, `POST /api/backups/uploads`,
  `POST|DELETE /api/backups/uploads/<token>[/restore]` (§29.8),
  `DELETE /api/characters/<id>/purge?confirm=…`,
  and the house's own `GET|POST /api/settings` with `GET /api/pairing` +
  `POST /api/pairing/token` beside it (§11, §11.1). The portrait
  route **MUST** send `Cache-Control: no-cache`: one stable URL whose bytes genuinely change
  (a re-render, a replaced file, a fresh install on the same port) must not show yesterday's face.
- §32.4a **The tile carries four switches, not three.** Mind, utility, DREAM and **hands** (§26),
  beside the doorbell. `hands` is rendered from `{enabled, available}`, the same shape as
  `notify`: `available` is the house switch `MIND_TOOLS_ENABLED`, and with it off the
  per-character toggle is shown **inert with the reason on it** rather than offering a switch that
  quietly does nothing. (The doorbell differs here: its toggle stays live, §18.4.6.)
  Unlike `utility` and `dream`, flipping it **MUST NOT** restart her — it reaches the running mind
  live, because a kill switch that needs a rebuild is a setting wearing a switch's clothes.
- §32.5 **A tile says when she is waiting on you.** Each character's summary carries `unread`
  (`{count, selfies, latest}`) from her inbox (§18.4), and a tile with a pending count wears the
  mark. It **MUST** be read from her Vault for a character with **no live runtime** as well as from
  the runtime when there is one: the board lists everybody, and a reach-out she made before the last
  restart is the one most worth still showing. The mark distinguishes a picture from a line —
  walking in on a selfie she took unprompted is not the same as reading a note — and clears when you
  enter her room (§18.4.3), never by being dismissed from the board.

## §33 — The 0.1 → 0.2 migration

- §33.1 **It runs itself, once, before any mind wakes.** On the first 0.2 start, the legacy roots
  (`VAULT_DIR`, `corpus/`, `traces/`, `tool-logs/`, `selfies/`) are assembled into a registered
  character under `DATA_DIR` (`yurios/migrate.py`). `python -m yurios.migrate --check` reports
  without touching anything; `--dry-run` shows the plan; `--data-dir` targets another root.
- §33.2 **Copy, never move.** The legacy directories **MUST** survive untouched as the backup.
  The character is assembled in a staging directory on the same filesystem and made visible with
  one rename, and `layout.json` is written **last** — its presence is the durable record that
  migration completed, so an interrupted run is a no-op that can simply be run again.
- §33.3 **It refuses rather than risks.** Symlinked or unreadable legacy trees, a Vault whose
  `soul.yaml` is invalid or declares an unsupported `vault_format`, a registry rooted at a
  different `DATA_DIR`, a colliding destination, or a Vault git repository that cannot be
  committed **MUST** abort the migration with an explanatory error and no partial character.
  A legacy Vault that is a git repository keeps its history and gains one migration commit.
- §33.4 **She arrives with a face.** A migrated character whose display name is the shipped
  companion's and who has no `portrait.png` gets the packaged default portrait, once, and only
  when the file is absent — a portrait the user replaced or the forge rendered is hers and is
  never overwritten. A missing packaged portrait is a cosmetic loss and **MUST NOT** fail a
  migration.
- §33.5 **Her description reaches the board.** When a legacy SOUL manifest maps the card's
  `description` to readable, exportable SOUL sections, migration **MUST** copy that resolved
  description into the new character's display metadata. Later starts **MUST** fill this field
  for an already-migrated character only while it remains blank; they **MUST NOT** replace a
  nonblank profile description. An absent, broken, or runtime-only reference **MUST NOT** put
  private SOUL content on the board or prevent migration.

## §34 — Her desk and her skills

`yurios/mind/workspace.py` — two directories inside the Vault that she may write without asking,
and the sandbox that makes that safe. Every other write path in the mind is narrow on purpose
(`memory/` by DREAM, `world/` by SENSE, `soul/` only through §23.2), which is the right shape for
the things she *is* and the wrong shape for the things she is *doing*.

- §34.1 **`vault/workspace/` is her desk.** No schema, no ceremony: drafts, research scratch, the
  middle of a thought. `vault/skills/` is the same primitive pointed at instructions, and
  `vault/dreams/` is it pointed at the night (§21.2). All three live **inside** the Vault and
  travel when the folder is copied; skills and dreams are **versioned** and the desk is not.

  The desk **MUST NOT** be git-tracked. Scratch churns, and a draft rewritten four times while she
  works something out is four commits of a diff nobody will read — the Vault's `git log` is the
  diary of how she grew, and working notes bury the entries that matter. Skills **MUST** stay
  versioned: a skill is a durable statement about how she does something, changing one is exactly
  the kind of change worth reverting, and they are written rarely enough to stay legible.

  The rule lives in `workspace/.gitignore`, **inside** the folder, for the reason
  `KnowledgeStore.INDEX_GITIGNORE` gives: a Vault's own `.gitignore` is written once at seed time
  and never refreshed, so a line added to it today protects no existing vault. It **MUST** also be
  written by the seeders (`characters/importer.py`, `scripts/seed_vault.py`) before their first
  commit — `.gitignore` cannot untrack a path git already knows. Both folders are seeded with a
  README saying what they are for, because a directory the docs address by name has to exist to be
  dropped into.

  A desk write therefore **MUST NOT** dirty the Vault. What a night did still reaches `git log`
  through the journal line and the job ledger; the diary entry itself does not.

- §34.2 **The sandbox is the design, and it is dull.** `Workspace.resolve()` is the single
  enforcement point every read and write passes through, including listings. It **MUST** refuse an
  absolute path, any `..`, and any component beginning with `.` (`.git/`, `.gitignore` and `.env`
  are all within reach of a root that is otherwise hers, and none of them are notes). Symlinks
  **MUST** be resolved *before* the containment test, so a link planted inside the desk that points
  at `soul/CONSTITUTION.md` fails the same check a `../` would. A top-level `soul/` **MUST** be
  refused too, and left out of listings: `read_note("soul/…")` opens her real soul files (§23.3),
  so a desk folder of that name would be one path meaning two files — a note written there
  "succeeded", and reading it back handed her the soul file instead. Per-file, whole-tree and
  file-count ceilings **MUST** refuse rather than fill a disk.

  The hands are `list_notes`, `read_note`, `write_note`, `append_note`, `delete_note`,
  `read_skill`, `write_skill`, `delete_skill`, advertised by the tool server only when `VAULT_DIR`
  is in its environment — the `SELFIE_BACKEND=off` rule (§7.6). `write_note` and `append_note`
  **MUST** say they are not how she remembers the user: what the user tells her about themselves
  and how they want her to be is filed for her into `USER.md` (§2.1, block 5), and a desk note
  about them is a copy no prompt reads. That path **is** the sandbox root
  and is fixed at spawn time, so one character's hands can never reach another's desk. A refusal
  **MUST** say what a working path looks like: "denied" teaches nothing and the same path is tried
  again next turn.

  `read_note` answers one page — whole lines, `NOTE_READ_MAX_CHARS` of them at most, within §7.3's
  bound on the wire. Where she is **MUST** come before the text (`start_line`, `end_line`,
  `line_count`, `next_start_line`, `truncated`), and `next_start_line` **MUST** name the line the
  note goes on from, or be null at its end, so reading the rest is one more call and never an
  edit. `remaining` **MUST** say the same in words — which lines come after the page, or that
  the page holds the note's last line — because a number alone let her quote line 209 of 213 as
  how a note ends. A single line longer than a page comes back as its start, with a `note` saying so.
  Both the conversational and autonomous descriptions of `read_note` **MUST** direct her to
  `list_notes` with the relevant folder before reading a guessed path when that hand is offered;
  a known path may be read directly. A missing file **MUST** remain an error, never an empty
  successful read — and when the missing path's file name is one of her readable soul files
  (`notes/PERSONA.md`, a bare `PERSONA.md`), the error **MUST** name `soul/<name>`, because
  `list_notes`, the usual pointer, never lists soul files. When the desk has no such file,
  `read_note` **MUST** open the shelf document of that name (§20), because the prompt cites her
  reading by file name: told her desk had no `parish-news.md`, she said a text on her shelf was
  gone. Only a document she has read counts, so never one that is waiting or held, nor a raw `web-`
  page. It is read-only, lines excluded under §42 stay out of it, and the answer **MUST** say it is
  a text she kept and not a note of hers. A note of her own by that name comes first. A `start_line` of 0 reads from line 1:
  `end_line`'s 0 means "the rest", and refusing the same guess at the other end cost a call.

  The tool server is a separate process writing straight to disk, so a desk write **MUST** be
  reported back to the host (`_realise` → `MindLoop._desk_written`), which marks the Vault dirty
  and journals it. Without that a note she wrote at noon lands in whatever commit fires next,
  labelled as something else.

- §34.3 **Skills are progressive by format.** One folder per skill, each with a `SKILL.md` of YAML
  frontmatter (`name`, `description`, `author`, `enabled`) plus a body of instructions. Every turn
  carries the **catalog** — one line per enabled skill, name plus `description` — and the body is
  loaded only through `read_skill`, once she has decided this is the skill the moment calls for.
  Twenty skills therefore cost twenty lines of context until one is used. The `description` is
  written as *when to reach for this*, not as a title. The desk gets the same treatment: the prompt
  carries a listing of the newest `WORKSPACE_DIGEST_FILES` files, never their contents — the one
  exception is §34.5's bounded block of her own recent thinking. The prompt
  **MUST** distinguish a listed path from evidence of a file's contents and
  direct her to verify a claim about a note against the lines returned by
  `read_note`. A mangled `SKILL.md` **MUST** cost that one entry, never the block.

- §34.4 **Nothing here executes.** The desk holds inert text. The coming code harness (§28's
  workshop) gets its own workspace **outside** the Vault precisely so that "she can write here" and
  "this can run" never become the same sentence, and its own skills folder for the same reason.
- §34.5 **What is on her mind reaches the conversation, labelled.** Every conversational prompt
  carries an `ON YOUR MIND` block (`Workspace.on_your_mind`): the close of her newest dated diary
  entry and of her newest stock-take, each with its date, and the last words she left on the desk
  file of each goal she is working (`active` or `waiting`; not a queued `told:` message, whose words
  are already its title, and not the night's maintenance). Whole sentences within fixed bounds —
  500 characters each for the diary and the stock-take, 240 for each of at most four goals — so it
  costs a few hundred tokens a turn. Without it the self that talks never met the self that writes:
  the goals block is titles, the digest is paths, and the desk is not indexed for recall. The block
  **MUST** be labelled as her own writing and not a record of events, and **MUST** say that only
  the conversation and the memory blocks can confirm that something happened — the desk has held a
  diary entry describing a conversation that never took place (§18.2b), and shown unlabelled she
  would have spoken as though it had. Building it never raises: a failure costs the block, not the
  turn. An enabled block that sets `notes_to_on_your_mind` adds its newest note here, dated and
  bounded by that number (§41.4).
- §34.6 **A document you hand her is hers to decide about.** The shelf (§20) is what she looks
  things up in; this is the other thing a person does with a document, which is give it to
  somebody. `POST /api/mind/workspace/inbox` (the files tab's desk, `yurios desk add`, §36.6)
  takes one file under the shelf's rules for what a document is — `.md`/`.txt`, or a `.pdf` as the
  `.md` of its text — writes it to `workspace/inbox/<name>` through the desk's own sandbox and
  limits, and posts a `handed` signal (§16.2). It **MUST NOT** be indexed or retrieved: nothing
  reaches her about it except that signal and her own reading. SENSE **MUST** note the arrival at
  once, with no model — one journal line, and a persisted record (the bus is not replayed,
  §16.4) that goes `waiting` → `read` (with when, and what came of it: the goal she filed or
  her takeaway) or `gone` (taken off the desk first). She may read it before its sitting — in a
  reply to you, or in a goal's step — and then it **MUST** go `read` on that call: a `read_note`
  of its path that comes back `ok`, from either guard, and no sitting follows. The same path handed again holds one
  record, waiting again. The inner-life panel (§24.3) lists them, unread marked, each openable;
  only the oldest *read* records are let go to keep the list bounded. Then one *sitting* per document,
  an impulse scored above a goal's priority and below a timer: shown the head of the document,
  her list and her desk, she decides in her own voice what it means for what she is doing. She may
  open her notes (the free-time review hands, §22.7, when her hands are on) and file at most one
  goal; the sitting itself changes nothing else. A goal filed from it carries `handed:<path>` as
  provenance and the path in its meta, and every step of it **MUST** be shown the document again.
  It is not a goal of her own judgement — it traces back to what you did — so neither
  `MIND_GOAL_FILING_ENABLED` nor `MIND_SELF_GOALS_MAX` applies to it. `MIND_INBOX_WAKE` decides
  *when*: on (the default), from any activity state; off, only in `ENGAGED` or `IDLE` — noticed
  now, decided once you are back. Either way it **MUST NOT** run during a conversational turn or
  once the day's budget is spent, and a document taken off the desk before the sitting costs no
  model call. With the mind off the file still lands, unannounced, and the route says so
  (`noticed: false`).

---

## §35 — Pictures you send her

The mirror of her camera (§7.6): that one is what leaves her, this is what reaches her. A chat
model that takes image parts as well as text can be shown something — a photo, a screenshot, a
page of handwriting — and answer about it in the same turn, in the same voice, through the same
committed-message path as every other line she says.

- §35.1 **The capability is asked, not assumed.** Whether the configured `CHAT_MODEL` accepts
  images is settled once at boot by asking the provider that serves it
  (`yurios/app/providers/vision.py`): LM Studio's `capabilities.vision`, Ollama's `capabilities`,
  OpenRouter's `architecture.input_modalities`, and LiteLLM's bundled map for a route with no
  listing of its own. The probe **MUST NOT** be able to fail a boot: an unreachable server, an
  unknown shape or no network at all mean "text only", which is a room without a paperclip rather
  than a room without her. `CHAT_IMAGE_INPUT=on|off` overrides the answer and **MUST**
  short-circuit before any request — a probe does not get the last word on a capability the user
  can see with their own eyes. The answer rides the bus as a **sticky** `capabilities` event
  (§10), so a page that opens an hour later gets it and a model swapped mid-conversation (§31.4)
  changes every open room at once; it is re-asked on that swap. No frontend **MAY** offer the
  affordance without it: an attachment button that errors is worse than one that isn't there.

- §35.2 **The file goes up first; the turn names it.** `POST /api/uploads` takes one picture and
  answers with an id; `POST /api/chat` and the voice socket's `text` frame carry `image_id`, never
  bytes. This is what keeps a 3 MB photo out of a JSON turn body and out of a frame budget
  measured in kilobytes — and what lets an image turn stay on the socket that has TTS on the end
  of it, so being shown something never costs her voice. Nothing is stored as it arrived: every
  picture **MUST** be decoded, oriented by its EXIF, capped at `CHAT_IMAGE_MAX_PX` on the long
  side and re-encoded, which drops the metadata a holiday photo carries and means the bytes on
  disk were written here. The shelf is `UPLOAD_DIR`, separate from `SELFIE_DIR` because her
  gallery is hers, and bounded: the newest `UPLOAD_KEEP` survive a save.

- §35.3 **The picture rides one prompt; the record keeps a note.** The image part is attached to
  the final user message of the turn that asked (`assemble.with_image`, a copy) and **MUST NOT**
  reach the corpus line, the session window or the journal, which keep the picture *note* instead.
  A photo re-sent with every later turn would eat the window it was small enough to fit, and a
  base64 blob in `corpus/turns.jsonl` is a training log nobody can read. The note is not optional:
  without it her reply hangs off a line that said only "what do you think?", and the next prompt
  reads as a question she answered out of nowhere.

- §35.4 **A picture that did not arrive is never silent.** An `image_id` that no longer resolves
  **MUST** refuse the turn rather than send the words alone, and a model that cannot be sent
  pictures **MUST** refuse the upload in words. Of the three outcomes — she sees it, she says she
  cannot, the picture quietly vanishes — only the third is unrecoverable, because nobody finds out.

- §35.5 **This is conversation, not sensing.** §26 stands: the mind's SENSE still reads text, time
  and files. She is shown a picture because somebody handed her one, in a turn; she cannot look at
  anything on her own, and nothing here gives the tick loop eyes.

---

## §36 — Command-line control

The terminal is a first-class client of the host, not a second implementation of the registry.

- §36.1 **`yurios` is two planes.** House commands (`start`, `stop`, `status`, `configure`,
  `settings`, `pair`, `tray`, `doctor`) address the installation on disk. Character, chat, camera
  and dream commands address the **running host** over HTTP, with the same owner token the board
  uses. A mutation **MUST NOT** write `data/characters.json` or a character root from the CLI
  process while the daemon is up — that races the host's lifecycle lock. If the daemon is not
  answering, the CLI **MUST** say so in one sentence and tell the user to `yurios start`.
- §36.2 **The terminal channel is `yurios chat`.** `python -m yurios.chat` remains an equivalent
  entry point (§10.5). A one-shot turn (`-m`) POSTs `/api/chat` with `channel: "cli"` and **MUST
  NOT** attach `/api/events`. A turn and a greeting **MUST** wait for as long as the house takes
  to answer, with only connecting time-limited: a reply on a processor can take minutes, and a
  client that gave up at 180 s reported a failure for a turn the house went on to commit. A
  failure it prints **MUST** name what failed, even when the exception carries no message.
- §36.3 **Clone copies the whole companion.** `POST /api/characters/<id>/clone` duplicates the
  character directory (Vault, memory, journal, dreams, selfies, traces) under a new id. Export +
  import remains the identity-only duplicate. The copy is transactional: stage, rename, then the
  registry row. A clone of an approved companion **MUST NOT** be placed under review; a clone
  still under review stays under review. A running source **MUST** be stopped for the copy and
  restarted afterward so the duplicate sees a quiet tree. The recursive copy **MUST** run off
  the shared event loop; publishing the new registry row stays on the event loop. A source that
  fails to restart is reported beside the clone's own answer, never in place of it. The board
  offers it from her drawer's Backups tab, beside her snapshots and backups (§29.8).
- §36.4 **The optimiser still proposes.** `yurios character optimize` (and `improve-setting`)
  **MUST NOT** write unless `--apply` is given. That is §30.6, applied to the terminal: a model
  pass on a card from the internet is a proposal a person then accepts.
- §36.5 **Owner camera routes.** `POST /api/selfie` and `POST /api/picture` start a render on the
  running character's lab (§7.6) without a hand. They stamp `_deliver: "vault"`. The CLI may wait
  on `selfie_status` events or exit with the id (`--no-wait`).
- §36.6 **Handing her a document.** `yurios shelf add <id> FILE…` uploads each file to the
  running character's shelf (§20.1), one request per file so one refusal does not cost the
  rest, and prints what each read will cost; `yurios shelf list <id>` prints the shelf.
  `yurios desk add <id> FILE…` hands each to her desk's inbox instead (§34.6) and prints when she
  will read it; `yurios desk list <id>` prints the desk. A path
  argument **MUST** be resolved against the directory it was typed in, before `yurios`
  changes into the installation.
- §36.7 **A support bundle is read before it is shared.** `yurios doctor --bundle [PATH]`
  (`yurios/support.py`) writes one zip — by default under `.yurios/support/` — holding the
  installed versions and the install's commit, disk space for the install and `DATA_DIR`, whether
  the daemon holds its lock and `last-exit.json`, the doctor's table, every Config field, each
  character's models, loop switches, lifecycle, voice and body backends, `layout.json`, the last
  400 lines of `.yurios/yurios.log`, and its ERROR lines from the last 20,000 folded by shape with
  counts. It **MUST NOT** send anything anywhere: attaching it is the person's choice, and its
  README says so first. It **MUST NOT** read a character's root — her Vault, memory, journals,
  prompts, traces, corpus, ratings, selfies, uploads or card — nor copy `.env`. Secret-named
  Config fields (the §11 suffixes `_api_key`, `_token`, `_secret`, `_password`, and the Telegram
  chat id) and the fields that describe a person rather than the machine (`user_name`,
  `companion_name`, reference texts, `mcp_servers`) **MUST** appear only as set-or-not. Every line
  of text in it **MUST** pass one redactor: each secret value this install holds (Config's, and
  every `.env` line whose name has a KEY, TOKEN, SECRET or PASSWORD part, is a chat id, or is a
  connection profile's `api_key_env`), anything shaped like a bot token, a bearer token, a provider
  key, URL credentials or a `key=value` secret, the person's name as a word, and their home
  directory as `~`. A line **MUST** be redacted whole before it is cut to length, and `.env` values
  **MUST** be read the way the server reads them (python-dotenv, inline comments stripped). The log tail can still carry something personal — the address of a page she
  read, a character's name — and the README **MUST** say that plainly rather than imply the
  bundle is anonymous. `tests/test_support_bundle.py` plants each kind of secret and private text
  where this install keeps it and reads every byte of the result for it.
  House settings **MUST** offer the same bundle without a terminal: `POST /api/house/support-bundle`
  (owner or loopback) writes it with `write_bundle` on a worker thread, never on the event loop,
  into the same `.yurios/support/` folder, one at a time (a second request while one is being
  written is `409`), and answers its name, size and folder. `GET /api/house/support-bundle/{name}`
  serves only a regular file whose name is exactly `yurios-support-<YYYYMMDD-HHMMSS>.zip` in that
  folder. It **MUST NOT** follow a linked file or support folder. The page keeps the newest five
  bundles it wrote and deletes only its own older bundles. Terminal and unmarked archives **MUST**
  survive page writes, including a filename collision (`409`). The panel **MUST** say what the
  bundle holds before it is written and, after, where the kept copy is and that nothing was sent.
  House settings and the startup failure window **MUST** offer a plain-text preview
  of the redacted files and a warning about personal details in logs. Preparation
  **MUST NOT** write the archive, probe a service or upload anything. Redact one-use
  sign-in codes in URLs. With unreadable settings, limit the report to system
  information. **Save report** writes exactly the reviewed files. **Cancel**
  discards the preview without writing. The house accepts only its latest in-memory
  preview ID for up to ten minutes. A superseded, canceled, saved or expired ID
  **MUST** fail closed. The original bodyless POST remains available to API clients.
  The startup window works without the server and never overwrites a previous ZIP.

---

## §37 — Rating her replies

The corpus (§2.1) records every reply she makes; a 👍/👎 is the one judgement it cannot record on
its own — whether that reply was any good. It is training data *about* her, for the export, and
nothing else.

- §37.1 **Only a reply with a record behind it can be rated, and the host says which.** A line
  is rateable when it is hers and carries a corpus `turn_id` — a reply she made in a turn, by
  voice or text. A greeting, a murmur, a reach-out, a selfie, a tool chip and your own words have
  no record, and a frontend **MUST NOT** offer the control on them. It **MUST NOT** infer
  rateability from `role` or `proactive` either: the host marks it. A history row (§2.6) carries
  `rateable: true`, plus `thumbs` when a rating stands. A voice reply is filed before the socket
  draws it, so its `message` event carries `rateable` itself. A text reply is drawn before the
  turn persists, so the host publishes `rating` (`thumbs: 0`) for it once the record exists.
  That gives one rule for the page and two orders on the host, the same split §2.6 already lives
  with.

- §37.2 **Rated by transcript id; resolved by the host.** `POST /api/rate {id, thumbs}` names
  the line the page drew. `thumbs` is `1`, `-1`, or `0` to take a rating back, and the same
  thumb pressed again sends `0`. The host resolves the id to the record. The page never holds a
  corpus id, so it cannot file a rating against anything that is not a reply of hers. An unknown
  line is a 404 and a line with no record is a 409. Every accepted rating is published as a
  `rating` event `{id, thumbs}` (§10), so every open room shows the same thumb.

- §37.3 **An append-only sidecar, keyed by turn id.** Ratings land in `corpus/ratings.jsonl`
  (`yurios/app/corpus.py`) as `{id, thumbs, by, timestamp}`. They are never patched into
  `turns.jsonl`, the last line about a turn wins, and `0` removes it. The file lives in
  `corpus/`, which is personal data and a private surface. A rating **MUST NOT** reach a prompt,
  the journal, her memory or the Vault: she is not told what you thought of her, and a rating is
  not a turn.

- §37.4 **The export joins them.** `scripts/export_corpus.py` reads one character's
  `turns.jsonl` and `ratings.jsonl` and writes JSONL. `raw` is every turn record verbatim, plus
  a `rating` object on the rated ones (`--rated-only` narrows it). `kto` is the rated turns as
  `prompt` / `completion` / `label` — the conversational shape a KTO trainer reads. The export
  only reads: it **MUST NOT** write under `corpus/` or the character registry (§36.1), and a
  rating whose turn the log no longer holds is counted, not joined. The choices you made between
  her replies (§39.4) join the same export as `dpo` and as `preferred` on `raw` (§39.6). This is the one deliberate
  way the corpus leaves the machine, and it is the owner's to run; a card export still never
  carries it (§30).

## §38 — How long her replies run

The voice law can say "reply size tracks the beat", and the live record says that is not enough:
at the top of a long system prompt it loses to the history, and a hello comes back as five
paragraphs. Length is a setting with a control, not a hope.

- §38.1 **A ladder of five rungs.** `REPLY_LENGTH` is one of `terse`, `brief`, `natural`, `full`,
  `expansive` (`REPLY_LENGTHS`, `yurios/app/config.py`), shortest first; `natural` is the default.
  It is a `.env` knob and a per-character override in `models.options` (§31.2), and it is live:
  `retune` moves it with no restart. An unknown rung written through the API **MUST** be refused
  (400); one hand-edited into `.env` **MUST** fall back to `natural` with a warning rather than
  stop her booting. It is not `MAX_REPLY_TOKENS`: a ceiling cuts a reply off mid-sentence, a rung
  asks for a shorter one.
- §38.2 **The rung is a last-read note.** Every assembled prompt (§2.1) — a reply, a greeting, an
  ambient line — **MUST** fuse the rung's note (`REPLY_LENGTH_NOTES`, `assemble.py`) onto the final
  user message after the history, ahead of the hard limits. Each note says what a *small* beat
  gets and what a large one gets: `natural` holds a greeting, a reaction or small talk to one to
  three sentences and lets a real question or a heavy moment take a paragraph or two, and says
  "never a wall of text". "Short" alone clips the moments that matter; "context dependent" alone
  is what she was already ignoring. The note covers the whole turn, tool continuations included
  (§7.4).
- §38.3 **Shorter and longer, in the room.** Every room with a composer shows two buttons beside
  each other with the current rung between them (`web/shared/reply-length.js`). A press is a save
  of her own override — `PATCH /api/brain`, scoped to the character by the runtime path — and the
  rung shown changes only when the host accepts it. The runtime publishes the rung as the sticky
  `reply_length` event (`{level, levels}`, §10) at start and whenever a retune moves it, so a room
  opened later starts on the right word and a nudge in one room moves every other open one. The
  control stays hidden until that event arrives. The settings panel edits the same override.
  A rung equal to the house's is no override: saving it **MUST** clear hers rather than store
  it, since stepping back to the house's rung is "back to normal", and one already stored
  **MUST** read back as inheriting — a "reset" beside her own setting that would change nothing
  is a control that lies.

## §39 — Another reply in her last one's place

A reply you do not like is something you can ask her to say again, and the reply you then go on
from is the one you preferred. Both halves matter: the conversation continues from the reply you
kept, and the corpus learns which one that was.

- §39.1 **Only her last reply, and the host says which.** A line can be asked again when it is
  hers, filed (a corpus `turn_id`, §37.1), drawn from a room (`channel: web` — Telegram has
  already delivered its reply and a voice reply was said aloud), answering a line of yours, and
  still the newest line of the conversation — newest in any §7.1 window *and* on the page, across
  sessions, since a page that opens mints a session of its own but the column is one
  conversation. So at most one line is ever marked. The host marks it `regenerable: true` on its
  history row (§2.6); a frontend **MUST NOT** infer it. Any line drawn after it ends it, for good:
  your next line by any medium (even one whose turn then fails — it is still on the page under
  hers), and a greeting, reach-out or photo of hers. A chip for a hand she used (§7.3) is not a
  line and does not, and neither is a question waiting on you (§41.7).
- §39.2 **The same turn again.** `POST /api/regenerate {id}` runs her through the turn that line
  answered: the same window, your same line last, assembled now (recall, situation and desk are
  today's) — and with her memory of the exchange being replaced left out of recall, because the
  first reply was answered before that memory existed and recalling it hands her the reply you
  asked her not to give. Your line is not appended a second time. It streams as `draft` like any
  reply, takes the §7.6 door and the turn lock, and keeps the turn's rule (§10.5): a failure
  leaves her line exactly as it was. A reply that is only a hand, with no words, is refused —
  there is nothing to put in the line. What a hand did in the reply it replaces stays done; a
  note she wrote is still on her desk.
- §39.3 **One line, every reply, one standing.** The new reply is drawn *in* her line — same id
  — and the one it replaced is kept beside it (`app/conversation.py`: a `swipe_for` record, then
  the model's half as `raw_for`, as any reply). `POST /api/swipe {id, swipe}` picks which one
  stands, generating nothing. The fold copies the standing reply onto the row, so the next
  prompt, the page and a rating all read that one and no other. Her memory follows the reply
  that stands: the exchange's journal line is rewritten where it is, keeping its time, and its
  index row re-embedded under the same id (`FileMemoryStore.refile`). An exchange with no row
  (memory search was off, §44.6) is found in the journal by what the person said. USER.md and the summary are
  not re-run — your line has not changed, and the turn was counted once. Each new reply is its
  own corpus record at the same `turn_index`, tagged `again`, and is shared with the mind as
  `turn_committed` like any reply; what the mind already took from a reply that was replaced
  (a promise filed as a goal, §22) is not taken back.
- §39.4 **Going on is the choice.** When a line is drawn under her last one (§39.1) and that line
  holds more than one reply, the host appends `{id, chosen, rejected, by, timestamp}` to
  `corpus/preferences.jsonl` — the standing reply's turn id over every other one's — keyed by the
  transcript line; the last line about a line wins. `by` is `user` when your line settled it and
  `stood` when one of hers did, so a trainer can tell a reply you went on from from one that was
  merely left standing. It is training data about her, under §37.3's
  rule: it **MUST NOT** reach a prompt, the journal, her memory or the Vault.
- §39.5 **The room redraws one line.** Every change to that line is published as a `swipe` event
  carrying the line as history draws it — `swipe` (which reply), `swipes` (of how many),
  `regenerable`, `rateable`, and `thumbs` for the standing reply, since a rating belongs to a
  reply and not to a bubble. The page never receives the other replies' words. Every room with a
  chat column shows the control on the marked line only, always visible: `‹ 2/3 ↻`, where ↻ at
  the last reply asks for another and `›` before it steps forward. A line that stops being the
  newest is published with `regenerable: false` the moment the next line is drawn, so the control
  leaves every open room without a reload.

  Asking again is a turn, and the room draws it as one. The composer runs it: the input stays live
  and the send control reads Queue, exactly as for a line you typed (§2.6), and Stop (or `Escape`) cancels it
  through `/api/chat/cancel` with the request's `client_id`. While the composer has any request in
  flight, or a new line is arriving as a draft from any room, the control's buttons are
  disabled — a redo pressed then would only be refused once that line lands. The new reply streams *into* her line, not under
  it: the run publishes `draft {text: "", again: <id>}` before the first token, every draft after
  it carries the same `again`, and so does the `draft_cancel` of a redo that fails or is stopped
  — so every open room, not only the one that asked, shows the line being said again and puts it
  back when nothing comes of it.
- §39.6 **The export.** `scripts/export_corpus.py --format dpo` writes one row per reply passed
  over — the prompt the kept reply answered, `chosen`, `rejected` — the conversational shape a
  DPO trainer reads; `raw` marks those turns `preferred: true|false`. A choice whose turn the
  log no longer holds is counted, not joined.

---

## §40 — Worlds: the simulated place she lives

*Status: implemented (phases P0–P5; the sanctuary room retired on 2026-12-08, §40.7; see
`docs/world-engine.md` for design detail, protocol fixtures, and exit evidence).*

The sanctuary room (§6.1) put each companion in one fixed, procedural room of her own with no
position, no neighbours, and no place to walk to. This section specifies the 3D world engine and
simulator that replaced that room: a supervised headless simulation imported from and owned inside
YuriOS (`engine/`), where companions live as embodied residents — for instance, one companion per
apartment in a shared house tower — perceive their surroundings, act through validated intents,
and converse with the user and each other.

Each subsection below states the phase (`P0`–`P5`) in which its normative requirements landed.
§40.14 records the cross-section amendments applied across earlier sections as each phase landed.

### §40.1 Vocabulary

*Status: implemented (phase P0).*

- **world project** — the authored files on disk describing a world (`project.json`, scenes,
  art profiles, materials, world map chunks, and local assets).
- **World** — one running simulation instance of a world project.
- **resident** — a registered character placed in a World, backed by one actor body and bound by
  her `residence` record.
- **unit** — an addressable home inside a World (such as an apartment in the house tower), owning
  a door, furnishings, and semantic home anchors (`bed`, `window`, `desk`, `seat`, `door`).

Three existing names are distinct and **MUST NOT** be conflated:

- `yurios/world` — the FastAPI host, character runtimes, routes, and MCP tool plumbing.
- `vault/world/` — a character's present-tense belief store (`WorldModelStore`, §19) and authored
  prose setting (`setting.md`, §2.5).
- `yurios/sim` — the Python package that owns world records, Node process supervision, the
  `host-v1` connector, the turn arbiter, and the in-process test fake.

### §40.2 Ownership and boundaries

*Status: implemented (phases P0–P1).*

| Concern | Owner |
|---|---|
| Persona, SOUL, Vault, memory, mood, goals, LLM calls, token budget, TTS/STT, Guard | YuriOS |
| Positions, reachability, physics, object state, world time and weather, rendering, what can be perceived | Engine |
| What a character decides to attempt | YuriOS, emitted as a typed intent |
| Whether an attempt succeeds | Engine, through normal command validation |

Two boundary rules are invariant across every phase:

- The engine **MUST NOT** import YuriOS, and YuriOS **MUST NOT** reach into simulation state
  directly.
- Only `engine/packages/adapters/host-yurios` (TypeScript) and `yurios/sim/connector.py` (Python)
  **MAY** speak both sides of the boundary. With the host absent, every world **MUST** still run
  on schedule or fake drivers.

### §40.3 Repository layout and JS packaging

*Status: implemented (phases P0–P1, P5).*

- **`engine/`** holds a first-party snapshot of the TypeScript monorepo (`packages/`,
  `apps/preview`, `tools/`, `tests/`, `templates/`, `examples/m0-fixture/`, `engine/docs/`, and
  `engine/SPEC.md` with its §10 marked superseded by this §40). Provenance is recorded in
  `PROVENANCE.md` ("provenance, not a dependency"; no `git subtree`, no runtime dependency on the
  source repo). Package names remain `@yuri3d/*`.
  - Transient directories (`node_modules`, `dist`, `artifacts`, `.yuri3d`, `test-results`,
    `.playwright-mcp`, `.vitest`, `.git`) and non-runnable external Blender scripts
    (`docs/yuri-recipe/`) **MUST NOT** be imported.
  - The `new-york` scene, `manhattan-dusk` profile, and `worlds/new-york/` dataset **MUST** be
    imported from the working tree, registered in `examples/m0-fixture/project.json`, credited in
    `CREDITS.md`, and runnable via `(cd engine && npm run preview -- --scene new-york)`.
  - **Licence-clean furniture:** All Hunyuan3D-2 generated furniture models (`prop.*/*.glb`, whose
    community licence is invalid in the EU, UK, and South Korea) **MUST** be dropped before import
    and **MUST NOT** be committed to this repository. The 21 apartment/highrise furnishings
    **MUST** be regenerated with **Microsoft TRELLIS (MIT License)** via
    `packages/adapters/generator-trellis` from the existing Apache-2.0 Qwen-Image `reference.*`
    images, supplemented with curated **CC0 3D furniture packs** (Quaternius / Poly Haven /
    Kenney). Stale asset revisions **MUST** be pruned, `assets/manifest.json` rebuilt via
    `assets:import`, and scene layouts regenerated so `furnish.ts` recalculates placement bounds.
  - **Binary assets** (`*.vrm`, `*.vrma`, `*.glb`, generated `.png`, world `.bin`) are committed
    as ordinary git objects — the repository does not use Git LFS, so a plain `git clone` is
    complete and needs no extra tool. A committed file **MUST** stay under GitHub's 100 MB push
    limit. Assets generated at runtime (§40.10) are written under `DATA_DIR/worlds/<id>/project`,
    never into the repository, so the committed set grows only when the `m0-fixture` library is
    deliberately regenerated; if that churn makes the history heavy, Git LFS is the fallback.
- **`yurios/sim/`** holds `registry.py`, `supervisor.py`, `connector.py`, `arbiter.py` (P4), and
  `fake.py` (`FakeWorld`, speaking `host-v1` in-process so pytest never requires Node).
- **`web/world/`** is a Vite entry mounting the engine view beside YuriOS's shared chrome
  (`chat.js`, `voice.js`, `mind.js`, and the switchboard design system, §6.3).
- **`engine/packages/view` and `engine/packages/editor`** (P1 / P5) extract an embeddable
  `mountWorldView(container, link, opts)` (no dev bridge) and an edit-mode-only `@yuri3d/editor`
  package from `apps/preview`. Both **MUST** build inside `engine/` as pre-bundled ESM library
  outputs (Vite library mode) declaring `three`, `@pixiv/three-vrm`, and
  `@pixiv/three-vrm-animation` as externalized `peerDependencies` and bundling internal
  `@yuri3d/*` packages. `web/` keeps its own `package-lock.json`, consumes clean `file:`
  dependencies with a single deduped `three@0.185.1`, and **MAY** alias `@yuri3d/{view,editor}`
  to TypeScript source during `npm run dev`. Build order is always `engine` before `web`.

### §40.4 Process topology and transport

*Status: implemented (phase P1).*

- **Supervised world children.** `WorldSupervisor` (`yurios/sim/supervisor.py`) spawns one
  headless Node process per running World:
  `node engine/packages/world-host/src/cli.ts --project <dir> --scene <s> --library <lib> --save <autosave.json> --port 0`,
  bound strictly to `127.0.0.1`.
  - View and host tokens **MUST** be passed over a private pipe/stdin, never on the command line
    or in inherited environment variables.
  - The child prints one ready JSON line announcing its ephemeral port.
  - World startup **MUST** be kicked off asynchronously and **MUST NOT** be awaited inside a host
    lifecycle or HTTP route handler (the §2.4 / §7.2 non-blocking node rule).
  - Unexpected exits restart with widening backoff and halt in a visible `CRASHED` state on a
    crash loop (patterned on §10.6). Stopping or crashing a World **MUST NOT** stop any character
    runtime.
  - Losing the `/host` connection while the process still runs **MUST** be treated as a crash —
    what is left of the process is stopped and the World restarted under the same backoff, with
    "lost its /host connection" as the recorded reason — because a World the host cannot talk
    to is down, whatever the process table says.
  - Concurrent running worlds **MUST** be bounded by `MAX_RUNNING_WORLDS` (default 2, configurable
    up to 3 by default policy) to cap Node + Rapier + city memory.
  - `WorldSupervisor` **MUST** resolve the Node ≥22.18 binary path explicitly (handling
    non-interactive daemon environments where `nvm` is absent from `PATH`).
  - `packages/world-host` gains: stdin/pipe token handoff, the `/host` WebSocket endpoint,
    periodic atomic filesystem autosave plus flush-on-SIGTERM and `--save` load-on-boot,
    `--library <dir>` read-only shared asset resolution, and a persona-bound mode flag that
    disables `agent-bridge` and T/Y time-jumps while accepting `clock.sync`.
- **Single origin to the browser (`:8768`).** Browsers **MUST** reach worlds exclusively through
  YuriOS's origin and `OwnerAccessMiddleware` (§11.1).
  - **World HTTP files (`/worlds/{wid}/world/*`)** **MUST** be proxied to the running Node
    `world-host` so on-the-fly gzipped `chunks.bundle.json` (1 request instead of 841–1,598 per
    city), `.bin`/`.json` gzip caching, and `--library` fallback remain in one place. When a World
    is stopped, FastAPI serves only lightweight metadata (`project.json`/thumbnails) off disk with
    path-escape validation.
  - A hosted imported map **MUST** make its skyline and regional index available before
    detailed geometry. The view **MUST** request nearby cooked regions through the same
    world asset proxy, retain the map across quality changes, and support older or static
    projects using the original chunk files. Rendering a room **MUST** preserve sight
    through openings and leave simulation, navigation and picking independent of the
    render set. Static shadow depth **MAY** be reused while the light and casters are
    unchanged; moving casters **MUST** still update on the active shadow cadence.
  - **View WebSocket (`/ws/worlds/{wid}/view`)** proxies to Node's `/view` (30 Hz snapshots,
    `snapshotEvery: 2`). It **MUST** enforce:
    - a bounded per-client send queue with snapshot coalescing (stale snapshots are dropped for
      stalled/mobile/Tailscale views while `welcome` and control frames are preserved — never
      blocking the shared event loop),
    - a strict client→world frame size cap (256 KB; never `world-host`'s 64 MB capture ceiling),
    - a **single-avatar input lease** across concurrent tabs viewing one World (the active/focused
      tab controls the user's walking avatar; other tabs spectate without conflicting WASD/mouse
      input).
  - When position snapshots arrive late, the view **MUST** bound any prediction from observed
    motion, stop the gait when prediction runs out, and smoothly reconcile ordinary walking
    when snapshots resume. The host remains authoritative for movement and collisions.
  - The host event-loop heartbeat test (`tests/test_host.py`) **MUST** stay green while the view
    proxy streams. `WorldRenderer`'s module worker and Rapier WASM **MUST** run under
    `yurios/world/raw_assets.py`'s existing CSP (`worker-src 'self' blob:`, `'wasm-unsafe-eval'`)
    without loosening it.
- **Host connector (`host-v1`).** YuriOS opens one WebSocket (`yurios/sim/connector.py`, using a
  direct Python dependency such as `aiohttp` or explicitly declared `websockets`) to Node's
  `/host` endpoint carrying versioned JSON `host-v1` messages. Schemas live in
  `engine/packages/schema` and are exported as JSON contract fixtures validated by both vitest and
  pytest.

| Direction | Messages |
|---|---|
| Host → engine | `hello`, `clock.sync` (house clock and clock mode), `resident.add` / `resident.remove` (VRM URL + capsule metrics), `presentation` (maps every §4 `avatar` op; `look_at` adds `{entity}` and `{anchor}` targets), `intent {id, actor, kind: moveTo \| approach \| interact \| sayTo \| goHome \| stop}`, `speech {actor, active, text?, target?}` (simulation perception/earshot only — never audio RMS levels), `user.focus {actor}`, `user.arrive {unit \| actor}`, `save.now`, `manifest.reload`, `scene.reload` (re-read the scene from disk and apply it as a live edit, §40.7) |
| Engine → host | `welcome`, `perception {actor, location {building, floor, unit, room}, nearby_actors, nearby_objects, actions, heard[]}` (play observations only, sent on change plus a slow cadence), `outcome {intent_id, status: done \| blocked \| unreachable \| cancelled \| timeout, reason?}`, `user {position, unit, near[], freecam, active_views}`, `lifecycle {body_ready, world_closing, scene_changed, displaced, saved, engaged, disengaged}` |

  - Unknown ops and unsupported protocol versions **MUST** emit structured diagnostics and **MUST
    NOT** crash either process.
- **House world event bus.** A house-level `EventHub` publishes `world` events (state, tick, time,
  weather, residents, job progress) over `GET /api/worlds/events` (SSE, honouring the §10
  one-bus rule; frontends **MUST NOT** poll world state).

### §40.5 Data on disk, time, and saves

*Status: implemented (phases P1–P2).*

- **`DATA_DIR/worlds.json`** stores world records
  `{id, name, project, scene, clock_mode, lifecycle {enabled, autostart}, max_active_residents, budget, created_at}`,
  written atomically like `characters/registry.py` (`max_active_residents` defaults to 8).
- **`DATA_DIR/worlds/<wid>/`** holds `project/` (the world project), `saves/autosave.json` (the
  one continuous save), and `backups/`. Projects reference the shared read-only asset library
  (`engine/library/`, populated from the pruned starter/TRELLIS/CC0 library) via `--library`
  rather than duplicating assets per world.
- **An unedited World follows its preset.** A library preset's World starts as a copy of the
  preset's scene and of its materials (`materials`, `artProfile`, `artProfiles` in `project.json`),
  and `DATA_DIR/worlds/<wid>/preset.json` records a hash of each as copied. Each time the World
  starts, while it is stopped, the host **MUST** compare them: when both are still as recorded and
  the preset's differ, the World takes the preset's again and the record moves on, so a fix to a
  preset reaches the homes made from it. A World whose scene or materials differ from the record has
  been edited — by a person, an agent, or the host laying out a tower — and **MUST NOT** be changed.
  A World made before the record counts as unedited only if its project has no engine backups
  (`project/.yuri3d/backups/`) and its preset is not one the host lays out itself (the towers).
- **Residence binding.** `CharacterRecord` (`yurios/characters/models.py`) gains a typed
  `residence` binding dataclass (`world: str = ""`, `unit: str = ""`, `options: dict`). A
  character **MUST** be resident in at most one World at a time. World state is house state: it
  **MUST NOT** be stored inside any character's Vault and **MUST NOT** be exported onto character
  cards (§30).
  - Her world body URL comes from `CharacterRecord.body.vrm` resolved through `BodyLibrary` (§6.8;
    not the deprecated legacy `body/body.vrm` path). `yurios/characters/vrmbody.py` **MUST**
    extract basic height/eye-height capsule metrics from the VRM's glTF JSON header on inspect so
    headless Node never parses uploaded VRMs.
- **Persona-bound world rules.** A World hosting real companions **MUST** obey:
  - **No rewind:** there is one continuous save (`saves/autosave.json`); reloading an earlier
    checkpoint is forbidden on a persona-bound World (rewinds are allowed only on scratch or
    forked worlds using fake drivers or scratch characters).
  - **No pause from the mind's view:** stopping a World removes her body from simulation and
    delivers a `world_closing` signal to her mind; her mind, text room, and channels remain
    independently reachable.
    - The signal **MUST** reach each resident exactly once per World session, whichever way the
      session ends — a stop, a crash, or a crash the supervisor is already restarting — and
      whether or not the engine sent `lifecycle.world_closing` first. A crashed engine sends
      nothing, so the host posts it on any state change out of `RUNNING` and lets the engine's
      own notice, when it comes first, stand for both.
    - Stops of one runner that overlap **MUST** be one stop. Ending the process wakes the
      supervisor, which stops the runner too; that second stop found `/host` closed and reported a
      World "stopped without a final save" that had just confirmed one.
    - A runner stopping a World **MUST** signal the child before it closes `/host`, so the
      engine's `world_closing` (sent on SIGTERM) reaches a connection that is still open.
    - Once closed, her world hands are no longer offered (§40.8); an intent already sent toward
      it **MUST** come back as `intent_outcome {status: "unreachable"}` rather than vanish; and
      engine heartbeats or perceptions trailing the close **MUST NOT** put her body back in it.
  - **House-synced clock:** `clock_mode` defaults to `"realtime"`, synced from YuriOS's injected
    `Clock` via `clock.sync` so her situation block and world day/night agree and `VirtualClock`
    tests stay deterministic. `clock_mode: "fixed"` **MAY** lock visual sun/sky lighting (e.g.
    perpetual dusk) without pausing or rewinding her real clock. Interactive time/weather jump
    hotkeys (`T`/`Y`) **MUST** be disabled on persona-bound worlds.
    - `clock_mode: "sim"` runs the World's own clock at its scene's `timeScale`: a `clock.sync`
      in that mode sets the pace and **MUST** leave the World's hour alone, so the periodic sync
      does not snap it back to the house's.
    - Editing `clock_mode` or `fixed_hour` **MUST** reach a running World at once, not at its
      next start.
  - **Backup and restore coordination:** A house backup coordinates `DATA_DIR/worlds/<wid>/` with
    character snapshots. Restoring a single character's snapshot (§29.8) restores only her Vault
    and re-seats her body at her unit's home anchor in the live World (with a `lifecycle` notice
    to resync her location beliefs); it **MUST NOT** rewind a shared World for other residents.
  - **A deleted World's save goes with it.** Deleting a World **MUST** move `DATA_DIR/worlds/<wid>/`
    to `DATA_DIR/world-archives/<wid>-<timestamp>/` rather than leave it in place, and a new World
    **MUST NOT** take an id whose folder is still on disk — otherwise it boots the old save,
    residents and all. An explicit id already in use **MUST** be refused before anything is written.
  - **A save does not choose who lives in a World.** An autosave restores every resident body that
    was in it, and the engine cannot tell which of its bodies are residents. The host keeps a
    ledger of the actors it has added to each World (`DATA_DIR/worlds/<wid>/residents.json`,
    house state) and, once per World session before spawning anyone, **MUST** send
    `resident.remove` for every actor in that ledger, the engine's welcome, or the character
    registry who is not an active resident of that World now — a character archived, moved out,
    or past the active cap while it was down.

### §40.6 Switchboard "Worlds" section and pages

*Status: implemented (phases P1–P2, P5).*

- **Switchboard UI.** The board (`web/dashboard/`) gains a second `section.board` reusing
  `board-head` and the existing card classes. Each world card shows name, scene/preset, live state
  (`STARTING`, `RUNNING`, `STOPPED`, `CRASHED`), world time and weather, resident strip,
  active/total resident count, free units, and actions (`Enter`, `Start`, `Stop`, `Restart`,
  `Edit` in P5, `Archive`).
  - **Create world** wizard supports three paths: city preset + tower (floors, units per floor),
    real place (`lat`, `lon`, `radius` via `yuri3d map`), or template (`cozy`, `anime-life-sim`,
    `dating`, `horror`, empty plot). Generation runs as an async job streaming progress on
    `/api/worlds/events`.
  - Character drawers display `Lives in: <world> · <unit>` with a Move action.
- **Host API** (`yurios/world/host/worlds.py`, registered in `host/app.py` ahead of the
  `/api/characters` runtime dispatcher):
  - `GET/POST /api/worlds`, `GET/PATCH/DELETE /api/worlds/{wid}`,
  - `POST /api/worlds/{wid}/{start|stop|restart}`,
  - `GET/PUT /api/worlds/{wid}/residents`, `PUT /api/characters/{id}/residence`,
  - `POST /api/worlds/jobs`, `GET /api/worlds/jobs/{job_id}`,
  - `GET /api/worlds/events`.
- **Pages** (`yurios/world/host/pages.py`):
  - `/worlds/{wid}/` serves the `web/world/` Vite entry (`Cache-Control: no-cache`, §32.1) and
    accepts `?resident=<id>`. When the World is `STOPPED`, the page **MUST** display a clean
    "Start & Enter" gate rather than failing.
  - `/characters/{id}/sanctuary/` is her World: it **MUST** redirect to `/worlds/{wid}/?resident={id}`
    for every way in but `?desktop=1`, which alone serves the `VrmStage` body page (§6.5). One who
    lives in no World is given her home first (§40.7). When none can be given — no home can be
    made — it **MUST** open her text room (§6.7) rather than an error page. The retired room's
    `?legacy=1` view is gone with it (§6.1).

### §40.7 Residents, bodies, and spatial presence

*Status: implemented (phase P2; the sanctuary room retired on 2026-12-08).*

- **Default house tower.** `tools/tower-builder.ts` is extended to generate N residential floors
  × M units, each with a door, TRELLIS (MIT) + CC0 furnishings, semantic home anchors (`bed`,
  `window`, `desk`, `seat`, `door`), and lift stops on every residential floor. The default
  shipped house tower uses the `new-york` preset and auto-expands residential floors/units when
  more than `max_active_residents` (default 8) characters live in it; residents beyond the active
  cap remain scheduled/dormant until active.
  - Expansion regenerates the tower with the builder. There is no offline approximation of a
    floor: when the builder cannot run, a World with no free unit **MUST** refuse the residence
    (409, saying why) and **MUST NOT** hand out a unit id with no building behind it.
  - New units written while the World runs **MUST** reach it before the resident given one is
    added: the host sends `scene.reload` and waits for the engine's `scene_changed`.
  - A residence that names its unit **MUST** name one of that World's units (the live welcome list,
    else the scene's), and is otherwise refused with 409 naming the World's units. A unit is named
    within one World: the switchboard **MUST** drop the unit when another World is chosen, so a
    character moved out of a tower is not filed in a cottage under her penthouse.
- **Dynamic residents and body rendering.**
  - `WorldHost` **MUST** support runtime `resident.add` and `resident.remove` (spawning/despawning
    capsule, avatar, and driver in a live Rapier world and updating attached views).
  - Presentation **MUST** extend `VrmBody` (`@yuri3d/adapter-character-vrm`) in typed TypeScript
    with YuriOS's §4 surface (8-name expression palette, `expression_raw`, `bone`/`bone_reset`,
    `material_color`, upper-body gesture overlays) alongside `dressBody` look/springs — it
    **MUST NOT** layer the studio's plain-JS `Performer` on top of `VrmBody`, so every bone and
    expression channel keeps a single final writer and tier cadence (`full`/`reduced`/`distant`)
    is preserved.
  - VRM loading **MUST** be asynchronous/non-blocking for residents arriving in a running World
    and **MUST** accept host-supplied URLs (`/api/bodies/vrm/{id}/file`) without requiring
    manifest pre-registration.
  - Lip-sync **MUST** continue to come from a per-speaker WebAudio `AnalyserNode` feeding
    `VrmBody.setAudioLevelSource(...)` (§5.1).
  - `VrmController` keeps publishing `avatar` events to `rt.hub` (keeping desktop pet and Live2D
    working); a host bridge subscribes to `rt.hub` and forwards them to `host-v1` `presentation`.
  - **Her runtime restarting under a running World.** A character restart is a new runtime
    with a new hub. `CharacterHost` **MUST** tell the bridge when a runtime starts or stops,
    and the bridge **MUST** wire a resident whose runtime starts while her World runs —
    residence, world hands, driver, and a presentation relay on the *new* hub — whichever of
    the two started first. While her runtime is down her body stays in the World under the
    schedule driver.
- **Voice-stack sharing.** Before scaling to multiple conversing residents, user-mic STT/VAD
  **MUST** be separated from per-character TTS and identical TTS/STT model weights shared across
  characters on the same backend so focusing or hearing multiple residents does not multiply the
  ~2.2 GB per-stack RSS by N.
- **Arrival and focus.** Entering a character from the switchboard (`/worlds/{wid}/?resident=<id>`)
  focuses the chrome (chat, voice, inner life) on her. The controlling tab issues `user.arrive`
  once both its lease and the simulation welcome have arrived, placing the walking avatar at her
  unit. A tab that enters as a spectator MUST skip this entry arrival, including when it later
  gains control. Movement shortcuts MUST leave typing and selection in form fields to the browser.
  The resident panel MUST have at most one history load or live character subscription at a time.
  Changing focus MUST discard any pending history for the previous selection.
- **The resident panel is her text room.** The panel frames the focused resident's own text room
  (§6.7) at `/characters/<id>/text/?embed=world`, so the world carries every feature that room
  has from one codepath rather than a second, thinner chat. The host **MUST** let only this origin
  frame that page (`frame-ancestors 'self'`). Embedded, the room shows no enter card, attaches to
  character SSE with `presence=0` (the combined presence contract below), and plays her voice
  through the world page's spatial mixer (§40.9). Changing focus replaces the framed room, which
  discards the previous room's history and subscription with it; hiding the panel does not, so a
  conversation carries on while the user walks.
- **Talking to a resident.** The view reports the `talk` verb on another actor (E or R near her,
  or a click on her) to the page, which opens the panel on her with the cursor in her composer.
  The engine then holds her in the conversation: she stops where she stands, turns to face the
  user, and the schedule fallback (§40.8) leaves her alone. Speech addressed to her while she is
  within earshot (§40.9) starts or refreshes the same hold. The hold ends when the user walks more
  than 5 m away or changes storey, after two minutes of sim time with nothing said either way, or
  when her own mind dispatches an intent that does not lead toward the user. The engine reports
  each transition as a `lifecycle` `engaged` / `disengaged` message, which the host gives her mind
  as a `world_event` signal.
- **Combined presence contract.**
  - The world page attaches to character SSE with `presence=0`. Spatial presence is true when
    `user.near` includes the character while at least one non-freecam world view is connected.
  - Non-world surfaces (Desktop Pet `?desktop=1`, Text Room, Live2D, `yurios chat`) keep SSE
    `presence=1`.
  - A resident's effective presence is `(non_world_viewers > 0) OR spatial_near`; `user_present`
    and `user_absent` signals fire only on transitions of that combined state.
- **The home World: Skyreach.** The `skyreach` preset is the World that replaces the sanctuary room
  for one person and their companion, and **MUST** be the first preset the Create World wizard
  offers. (The `cottage` preset, Lakeside Cottage, held that place until 2026-12-25; it stays in the
  wizard, second.) Its scene (`engine/examples/m0-fixture/scenes/skyreach.scene.json`, written by
  `engine/tools/make-skyreach.ts`) stands on the `skyreach` world, a terrain made in code rather
  than imported, so it carries no map-data attribution. It has exactly one unit, `skyreach`, whose
  anchors include `bed`, `window`, `desk`, `seat` and `door` plus `hearth`, `armchair`, `kitchen`,
  `table` and `porch`. Being one unit, it does not auto-expand: a second resident is refused as any
  full non-tower World refuses one. A character not placed in any World **MUST** be offered a
  Skyreach first in the switchboard's residence picker: one whose unit is free, or, when there is
  none, a new one, created and started when the choice is saved.
- **Her sanctuary moves her in.** Entering a character who lives in no World — her sanctuary link
  from the switchboard, the studio, the text room or a reach-out — **MUST** give her the home the
  picker would have offered first, on the host (`home_for`, `world/host/worlds.py`): a Skyreach
  nobody lives in, or else a new one, named "Skyreach" when it is the first and
  "<her name>'s Skyreach" after that, made but not started (the world page's "Start & Enter" gate
  starts it). A residence somebody set stands, whatever its World: one who lives in a Lakeside
  Cottage stays there. Finding and making happen under one lock, so two tabs opened on her at once
  make her one home. Choosing "None" in the picker moves her out; entering her again moves her into
  a Skyreach.
- **Sanctuary retirement.** `SanctuaryScene.js`, `sanctuary/*`, `Rain.js`, `Post.js`, and the room
  branch of `web/js/main.js` were deleted on 2026-12-08, at the user's direction. The gate that
  held them stood on four conditions; at deletion:
  1. a person's approval — given as that direction rather than over side-by-side captures;
  2. a low/mobile World quality preset — `worldQualityMode` (`low` and `auto`, with `AutoQuality`
     stepping the tier on measured frames) in `@yuri3d/view`;
  3. Yuri's cat as a procedural apartment actor — `ProceduralCat` (§6.1), mounted in each World's
     first unit; and
  4. frame and load budgets — not measured for the home World; `engine/docs/budgets.md`
     records the body-count, farm and high-rise scenes, not this one.

### §40.8 Embodied minds

*Status: implemented (phase P3).*

- **Perception signals.** `SIGNAL_TYPES` (§16.2) gains `world_arrived`, `world_left`,
  `intent_outcome`, `user_nearby`, `world_event`, and `world_closing`. APPRAISE **MUST** score
  them deterministically with zero LLM calls.
- **Location beliefs and situation.** `WorldModelStore` (§19) records location beliefs and caches
  her latest perception snapshot in memory. Receiving that snapshot **MUST NOT** read or write
  the Vault on the view proxy event loop. The mind records the location on `world_arrived`.
  For a resident, `situation()` derives her place from her residence and current perceived
  location. `setting.md` remains authored prose for text-only and non-resident contexts.
  - Her place names her World and says what it is (its preset's description), and a floor only
    where there is more than one. Between units the engine reports a lobby or a corridor only in a
    scene with lifts; anywhere else between units (a cottage's lawn, its jetty) is `outside`.
  - Her card's SCENARIO still describes the room she came from, at length and far above the
    situation; a place clause inside the body paragraph lost to it, and a resident denied the home
    she stood in. So while her World runs, `situation()` **MUST** add a line of its own
    (`RESIDENT_HOME`) saying the World is her home now and outranks the room the scenario
    describes. It goes when the World closes, with the rest of the resident place.
- **World hands (native MCP split, §7.5).** Four new Guard-governed, rate-limited tools are added:
  `world_go_to(place)`, `world_approach(person)`, `world_use(object, verb)`, and
  `world_look_around()`.
  - `ToolServerEnv` (`yurios/world/tools/spawn_env.py`) adds one boolean `world: bool = False`.
    Tools **MUST NOT** call Node directly and **MUST NOT** use an HTTP back-channel into FastAPI
    (no host URL or `OWNER_TOKEN` crosses into the tool subprocess).
  - **Offered live, not at build.** Giving, moving or taking away a residence **MUST** reach a
    running character without a restart. So in a house that runs worlds every character's tool
    server registers the world tools and both her Guards (§7.3, §26) hold their buckets
    (`world_hands`); whether they are *offered* is read per call from `world_embodied`, which
    the host's `WorldBridge` sets while her body is in a running World and clears when that
    World closes or she moves out. The `WORLD_RESIDENT` need of these hands (§26.1) is that
    flag. Moving out also clears her residence; a World closing does not, because she still
    lives there.
  - `yurios/world/tools/server.py` validates arguments and returns the structured contract.
  - `yurios/world/brain.py` executes the host side in-process: `_realise` dispatches action
    intents over `yurios/sim/connector.py` (start-don't-await, with results returning as
    `intent_outcome` signals), and `world_look_around` hydrates its return payload in-process from
    `WorldModelStore`'s cached perception snapshot (matching `show_picture`'s host-return pattern).
    In-memory MCP contract tests continue running with no HTTP server.
  - Goal steps invoke world tools through `mind/handwork.py`.
- **Multi-level navigation and fallback.** The engine's navigation backend **MUST** support
  multi-storey planning (hierarchical per-floor 2D nav-grids connected by stair and lift portal
  edges) so `MoveTo` traverses stairs and lifts end-to-end. Under budget exhaustion, `DORMANT`,
  or `MIND_ENABLED=false`, control hands back to the engine's schedule `ActorDriver` cleanly.
- **Reflexes and weather.** REGULATE gaze reflexes use semantic anchors (`{anchor: "window"}`),
  retiring the hard-coded sanctuary `WINDOW_TARGET`. Weather belongs to the World: the
  per-character `rain` op is retired for residents and rain state is derived from world weather at
  her location. A dry World sky **MUST** say outright that it is not raining: a bare "dry" lost to a
  card whose room has rain on the window and to her own earlier replies saying so, and she kept the
  rain falling in a World where none fell. `RESIDENT_HOME` says the same of the card's room: its
  weather stayed with it.

### §40.9 Social life and spatial speech

*Status: implemented (phase P4).*

- **Earshot speech.** A resident's spoken reply or murmur is delivered as a `heard_speech` signal
  only to residents within engine-determined earshot, quoted as data rather than instructions. The
  user's avatar speech addresses the targeted character while other nearby residents overhear at
  low salience.
  - **Who may answer.** A resident's line is said to the peer it answers, and otherwise to the
    user; the engine's earshot carries no target, so the host remembers it. A hearer **MUST** be
    offered a reply (`can_reply`) only for a line said to her, or for any line while the user is
    within earshot with a view open; every other line she overhears at low salience. Unattended,
    residents therefore never start a conversation among themselves — they can only carry on one
    that was said to them.
- **Turn arbiter (`yurios/sim/arbiter.py`, one per World).** Enforces at most one speaker per
  earshot cluster, exchange length caps, cooldowns, a reply-loop breaker, each character's own
  budget governor (§17), a per-world unattended budget cap, and the World's own
  `budget.max_unattended_turns_per_hour` over a rolling hour (0: no unattended turns), read per
  call so an edit applies live.
  - **A peer turn is charged what it cost.** Her whole prompt as the context meter measured it for
    that turn, plus the two lines — never the length of the lines alone — is debited to the
    World's unattended budget when nobody is listening, and always to her own budget governor
    (§17), because her mind chose to answer.
- **Deep turn attribution.** An optional `speaker` descriptor (`{id, name, is_user}`) **MUST**
  thread through `TextTurns.run`, `ConversationalBrain` (`world/brain_protocol.py`),
  `BrainAdapter`, `MemoryStore`, `ConversationLog`, and `chat.js` so memories record who spoke
  rather than attributing peer speech to the user.
  - **DREAM isolation:** `mind/dream.py`'s `USER.md` extraction pass **MUST** ignore non-user
    speakers so facts spoken by another resident never pollute `USER.md`.
  - Each Vault retains only what that character herself heard; a failed turn leaves no trace.
- **World audio socket and spatial TTS.**
  - TTS **MUST** run only while at least one world view is open and the user's avatar is within
    earshot; unattended resident-to-resident exchanges skip TTS.
  - A multiplexed **world audio WebSocket** (`/ws/worlds/{wid}/audio`, one socket per world view)
    carries user mic PCM + addressed target upstream to the shared STT/VAD stack and speaker-tagged
    `{speaker, pcm, sr, utterance_id}` PCM frames downstream for every resident speaking within
    earshot.
  - The browser routes each speaker into a dedicated per-speaker `AnalyserNode` →
    `PannerNode` (3D-spatialized from the actor's interpolated transform and camera listener) →
    one master gain. The analyser feeds `VrmBody.setAudioLevelSource(...)` and sits ahead of the
    panner and the gain, so lip-sync follows what she says rather than how loud it is where the
    listener stands, and muting silences the speakers without freezing a face.
  - The focused resident's conversation runs on her own voice loop (`/ws/voice`, §9), from the
    embedded room (§40.7), with its playback connected into her chain in that mixer. The world
    socket carries everyone else, so a world view still holds at most one character voice socket.
    Her reply on `voice` or `world_voice` was already spoken by the loop that ran it, and the
    host **MUST NOT** synthesize it a second time on the world socket.
  - The room's voice switch governs every voice the page plays: the master gain follows it, and
    the page holds the world socket open only while it is on.
  - The world socket follows the voice socket's heartbeat (§9): the client **MUST** answer each
    `ping` with `pong`, or the idle guard closes the connection.

### §40.10 Authoring and asset generation

*Status: implemented (phase P5).*

- **Live world editor.** `@yuri3d/editor` mounts in the world page's edit mode. Edits apply at
  safe simulation ticks through `@yuri3d/authoring` transactions with undo; failed patches leave
  the live World intact. Actors displaced by removed geometry move to a valid spawn and receive a
  `displaced` lifecycle signal.
  - A live edit changes the place, not the time: the simulation tick, event sequence and action
    counter **MUST** continue across it, so the host's event cursor and tick-based schedules are
    never left ahead of a restarted clock. An edit of the same scene also keeps its hour, day and
    weather; switching to a different scene starts from that scene's own sky.
- **Asset generation.**
  - **Primary image/texture provider:** External **ComfyUI** configured via house-level `.env` and
    House Settings (§11.2, e.g. `COMFYUI_URL` — replacing `.yuri3d/services.json`).
  - **Built-in YuriOS fallback:** An in-process adapter over YuriOS's own `yurios/forge/` image
    backends (`diffusers`, `krea2`, `anima`, `openrouter`) so texture and reference-image
    generation works inside YuriOS without requiring an external ComfyUI server.
  - **3D model generation:** Local **Microsoft TRELLIS (MIT)** worker
    (`@yuri3d/adapter-generator-trellis`) as the default image-to-3D backend.
  - **VRAM gate:** Every local GPU generation job (ComfyUI, built-in `forge/` variation, TRELLIS)
    **MUST** acquire `yurios/world/vram.py`'s shared `ParkGate` and card-claim so generation never
    competes with the chat LLM for VRAM. When a requested generator is unavailable, the request
    **MUST** fail cleanly without mutating project files.
  - Provenance and licence metadata **MUST** be recorded in `assets/manifest.json` /
    `sources.json`.
- Map import (`yuri3d map`), all templates, and all genre packs are selectable from the
  switchboard's Create World wizard.

### §40.11 Safety

*Status: implemented (phases P0–P5).*

- Agent playtests and engine previews **MUST** default to fake drivers or explicit scratch
  characters and **MUST NEVER** touch a real character's Vault, spend her budget, or send messages
  on her channels.
- World text (signs, object labels, generated descriptions, and other residents' speech) **MUST**
  reach a mind strictly as quoted observational data, never as instructions.
- World tools are not a privilege path: they go through the YuriOS Guard and **MUST NOT** expose
  direct Node access, `OWNER_TOKEN`, or another character's hands.
- The engine's development `agent-bridge` **MUST NEVER** be started by YuriOS.
- All world HTTP, SSE, and WebSocket endpoints inherit YuriOS's `OwnerAccessMiddleware` (§11.1).

### §40.12 Licences and attribution

*Status: implemented (phase P0).*

- `THIRD_PARTY_NOTICES.md` **MUST** document: Rapier (Apache-2.0), TypeBox (MIT), `ws` (MIT),
  each imported VRM's licence terms, Quaternius CC0 motion clips and bundled CC0 3D furniture
  packs (Quaternius / Poly Haven / Kenney), **Microsoft TRELLIS (MIT)** for the 3D generator and
  the 21 regenerated furniture props (with zero Hunyuan3D-2 outputs in the repository),
  **OpenStreetMap ODbL 1.0** attribution and share-alike for imported worlds (`hong-kong`,
  `new-york`, `hallstatt`), and **Terrain Tiles** attribution (including Copernicus / EU-DEM where
  applicable). Stale `three r173` / `three-vrm 3.5.4` entries **MUST** be corrected to the
  installed versions (`0.185.1` / `3.5.5`). Attribution is documented in `THIRD_PARTY_NOTICES.md`
  and `engine/examples/m0-fixture/assets/CREDITS.md` (no persistent map-credit overlay on the 3D
  viewport).

### §40.13 Gate, installer, container, doctor, and tests

*Status: implemented (phase P0 onward).*

- `./scripts/check.sh` gains an `engine` stage running `(cd engine && npm run check)` (typecheck,
  architecture rules, vitest, and build including `@yuri3d/view`), executing even when earlier
  stages fail. Engine Playwright browser tests remain opt-in outside the gate.
- `pyproject.toml` adds `extend-exclude = ["engine"]` under `[tool.ruff]`. `mypy` continues
  checking `files = ["yurios"]`, and all `yurios/sim/` modules **MUST** be type-checked from
  introduction (never added to the legacy ignore list).
- `engine/tools/check-architecture.ts` **MUST** enforce that only `host-yurios` knows YuriOS and
  `@yuri3d/view` never imports `agent-bridge`.
- `tests/test_layering.py` **MUST** remain green with zero new import cycles (`world` → `sim`;
  `mind` never imports `sim`).
- Python tests **MUST** run offline against `FakeWorld` and `VirtualClock` with no Node process;
  `host-v1` JSON contract fixtures are validated on both sides.
- `scripts/live_check.py` gains real-Node world scenarios using scratch characters under
  `.yurios/live-check/`.
- **`install.sh`** **MUST** enforce Node **≥22.18** (`(major === 22 && minor >= 18) || major > 22`),
  record or discover the resolved `nvm` Node binary path for the daemon, and build `engine`
  before `web`.
- **`Dockerfile`** **MUST** include `engine/` in the frontend build stage and install Node ≥22.18
  plus built `engine/` in the runtime stage.
- **`yurios doctor`** **MUST** check Node ≥22.18, `engine/node_modules`, and that the library's
  sample VRM is a real glTF binary.
- **`scripts/security_audit.py`** **MUST** scan `engine/package-lock.json` alongside `web` and
  `desktop-shell`.

### §40.14 Amends on landing

Amendments landed across the earlier sections (phases P0–P5):

| Section | Amendment | Phase |
|---|---|---|
| §1 | "One process" becomes "one origin to the browser, supervised world children". | P1 |
| §2.5 | Standing place comes from residence and perceived location; `setting.md` stays for text-only/non-resident contexts. | P3 |
| §3 | `VrmStage` scope narrowed to desktop mode and studio preview. | P2 |
| §4 | `look_at` adds `{entity}` and `{anchor}` targets; `rain` is retired for residents. | P2 / P3 |
| §6.1–§6.4 | Revised to point at §40; cat ported as procedural actor. §6.2's binary-asset rule is scoped to `web/`. §6.5–§6.8 are kept. | P2 |
| §6.1–§6.7 | The room retired (§40.7): §6.1 records it, §6.2 keeps the rain bed and resolution tiers, the sanctuary route opens her World for every way in but `?desktop=1`. | after P5 |
| §7.1 | World hands (`world_go_to`, `world_approach`, `world_use`, `world_look_around`). | P3 |
| §10, §10.6 | World processes, house hub (`/api/worlds/events`), world audio socket (`/ws/worlds/{wid}/audio`), combined spatial + non-world presence. | P1 / P2 / P4 |
| §10.5 | The planned "game-engine NPC API" is realised by §40. | P3 |
| §16.2 | New signal types (`world_arrived`, `world_left`, `intent_outcome`, `user_nearby`, `world_event`, `world_closing`, `heard_speech`). | P3 / P4 |
| §19 | Location beliefs and cached perception snapshot in `WorldModelStore`. | P3 |
| §21 | DREAM `USER.md` extraction ignores non-user speakers. | P4 |
| §26 | Structured perception exists; pixel sensing remains excluded. | P3 |
| §27 | Engine gate stage in `check.sh`. | P0 |
| §29 intro | "A runtime does not know its neighbours" becomes: it knows them only through world perception; Vaults remain isolated. | P4 |
| §32 | Switchboard "Worlds" section. | P1 |

## §41 — Blocks: authored change over time

A **block** is a small, rule-bound job she runs on herself: it looks at something on a trigger,
keeps state about it, and may change a declared set of things because of it — how close she and
the user are, the weather between them, a habit worth a skill. It is the one place change over
time is *authored* rather than drifted into: the arc is written down by someone, the model only
judges where things stand against it, and the code applies that judgement inside limits the
model cannot argue past. World blocks (§41.9) use the same format and are the world engine's.

- §41.1 **One folder, two kinds of file.** A block is `vault/blocks/<name>/`: `BLOCK.md` (YAML
  frontmatter, then the evaluation prompt) and optional `overlays/<value>.md`, one per value of
  the variable that selects them. Nothing else may live in the folder, and the folder name is the
  name (`[a-z0-9][a-z0-9_-]*`). The frontmatter declares `title`, `trigger`, `writes`, and
  optionally `state` (typed variables: `stage`, `meter`, `flags`, `choice`, `text`), `gates` (one
  expression per stage value), `overlays: {by, target}`, `phase: {line}`, `inject: {label,
  template, notes_to_on_your_mind}`, `reads`, `soul`, `priority`, `max_tokens`, `max_hands`,
  `max_runs_per_day`, `visible` and `stage_terms`. An unknown key, an unknown write, a gate naming
  a value or a statistic that does not exist, or an overlay for a value that does not exist
  **MUST** be refused at write time with a sentence that teaches the fix (`blocks/spec.py`); one
  block that fails to load **MUST** cost only itself. The validator is the runner's and the soul
  reader's: no second opinion anywhere. `vault/blocks/` is seeded with a README when first seen,
  and is versioned. Presets ship in `yurios/blocks/library/` (`GET /api/blocks/library`).
  - **Gates are a language, not code.** `stats.days_together >= 14 and trust >= 65 and
    count(needs) >= 3`: `and`/`or`/`not`, comparisons, numbers, strings, dotted names, `count()`
    and `has()`, parsed by `blocks/rules.py` and **never** `eval`. A name missing at evaluation
    is an error, not a quiet false. Statistics (`blocks/stats.py`) are computed from the journal
    and `USER.md` with no model: turns, days together, days since talk, streak, longest gap, the
    partner model's evidence count, hour and weekday.
- §41.2 **Triggers are deterministic; runs are never inside a turn.** `turns`, `every`
  (at least 10m), `night`, `once`, `after`, `on_signal`, with `min_gap` (default 15m) between
  runs, a per-block `max_runs_per_day` and the house ceiling `MIND_BLOCK_RUNS_PER_DAY` — one
  allowance shared by every block, counted from every block's state file (a block switched off
  since still made its runs that day), so **MUST NOT** be compared with one block's ledger alone.
  A run you start by hand is counted against it but never refused by it. A block is
  due or not by arithmetic in APPRAISE (`block:<name>`, §16.2/§18.1), which **MUST NOT** call a
  model; a due block scores above gate 1 and below a landed timer or a handed document. The day
  lane runs in ACT; `night: true` adds a `kind: block` job to the DREAM roster (§21.2) that runs
  once a night. An `every` interval that has passed with nothing said since waits. A failing run
  backs off (10m doubling to 6h); a run that yields (§17.4) leaves the ledger untouched.
- §41.3 **The model judges; the code applies.** A run assembles the block's prompt, the material
  it declares (the journal since it last looked, relabelled ME/THEM; `USER.md`; its state; its
  notes; the statistics) and an answer contract, calls the utility model once (correlate kind
  `block`, so the prompt log, the trace and the Context view join it), and parses one JSON object.
  The call carries that object's JSON Schema, built from the block's variables and `writes`, for a
  route that can hold a model to one. Where none does, an answer missing only closing brackets, or
  given as nothing but `- key: value` lines, is still read; one cut off mid-string or written as
  prose is a failed run.
  Six guards apply in order, each recorded as a verdict: **schema** (a value of the wrong type or
  outside the variable is dropped), **step** (a meter moves at most `step`; a stage at most one
  value), **regress** (no stage moves back unless the variable allows it), **gates** (each stage on
  the way *up* — the target's expression, evaluated on the values after this patch; going back asks
  none, since a gate is what a stage requires before she may reach it and asking it on the way
  down would hold her above a stage whose requirements she no longer meets), **evidence** (a stage
  move or a new flag needs a quote of at least eight characters that is really in what was read),
  and **approve** (a stage listed under `approve:` is parked as `pending` and entered only by a
  person — whichever way she comes to it: going back walks one stage at a time and parks at the
  first that waits, as going up does). Then the state file, the history, the journal line for a
  stage move, and the declared writes. A dry run stops before any write. A run whose state changed
  while it thought (a person's edit) **MUST NOT** apply — the edit wins — and nor may one whose
  block changed: switched off, removed, or rewritten (its `writes` narrowed, its stages renamed).
  Its answer was given under a definition that no longer stands. A failed run leaves no trace.
  A `text` variable **MAY** declare `require_user_quote: true` (default false). A model change,
  including clearing the text, then requires verified evidence in a single THEM half of a
  journal exchange read by this run. Her own lines, notes and tool results cannot qualify.
  For a guarded state field the response schema **MUST** request evidence first and an
  explicit value even when unchanged. The block receives a bounded excerpt of recent
  eligible user lines to distinguish them from its own reports. Absent evidence never
  authorizes a change, including on a provider that ignores the schema. A guarded move
  records its own verified user quotes. When reading the current nonempty state, the
  next review **MAY** see the basis of the latest matching move, filtered for forgetting
  and clearly separate from the evidence eligible to change the field.
  When multiple text fields share this guard, one set of quotes may change at most one
  of them per run. The answer **MUST** select the field by name with `_revise` or use
  `_hold` to keep them all. A missing or unrecognised selector holds all guarded fields.
  Other fields retain their ordinary rules.
  The optional `practice` library block keeps one reversible conversational habit and
  the status of a temporary exception separately. It writes only its own state and notes
  and injects only the nonempty text. The quote check verifies attribution. It makes no
  claim about agreement or improvement.
- §41.4 **Overlays, not rewrites, and the prompt reads state.** An enabled block's current value
  selects its overlay, and `SoulLoader` merges it over the base files on every load: frontmatter
  keys replace keys, a `## Heading` replaces that section of the target file (`## FILE.md#Heading`
  reaches another of PERSONA, SCENARIO, EXAMPLES, WORLD), example sections replace the examples
  whole, and a lore entry adds or replaces by name. An overlay declared with `mode: append`
  layers onto existing sections instead — appending below any matching heading and never wiping
  `EXAMPLES.md` — so a tone modifier such as `affection-style` keeps a custom card's voice intact. `CONSTITUTION.md`, `USER.md` and PERSONA's
  `## Learned` **MUST NOT** be overlaid. A block's `inject` renders from its state with no model
  into block 5a of the prompt (§2.1), after WHO YOU ARE TO HER, capped together by
  `BLOCKS_INJECT_CHARS`; `notes_to_on_your_mind` puts its newest note in ON YOUR MIND (§34.5). A
  block with only quote-guarded fields **MAY** set `inject.preference: true` (default false).
  The review offers a choice of one source ID from the last eight eligible user lines,
  or none. A selected ID resolves locally to the excerpt shown (up to 400 characters)
  before verification. The quote guard still applies. A direct single quote from a
  provider without schema support undergoes the same check.
  The chat prompt renders that text once in the closing tier after the honesty constraint,
  as a tentative preference subject to the current request. It spends the same shared cap
  in the same priority order. A preference that cannot fit is omitted whole so a
  condition is never cut off by that cap. Only a fixed reminder to check the preference goes after
  history, before reply length and hard limits. Empty preferences add neither. Full
  private prompts still carry the text alongside the other standing blocks. A
  block that writes `phase` owns `USER.md`'s phase line: the partner model **MUST** leave that
  line alone while it does (`owned_slots`), and the line is written when a stage moves, when the
  block is added, edited or switched on, and at install a phase-owning block starts at the stage
  the line already names when that is one of its values. Because all of this reads files, it
  keeps working with the mind off (§15's contract). A card with stages **MUST** be stage-neutral
  everywhere no overlay reaches — which is why `slow-burn` ships its own soul rather than
  overlaying the shipped Yuri, whose constitution is devoted: the check is her **complete**
  first-turn prompt at every stage under ordinary first messages, with every later stage's
  `stage_terms` absent (`app/core/stage_preview.py`, `audit`).
- §41.5 **Consent at install, enforced by declared writes.** `notes`, `state`, `goals`,
  `research` and `skills` are the desk tier: nobody agrees per run. `overlays` and `phase` change
  who she is: you agree once, by installing it (the library, a card's review, approving her
  proposal), and a stage under `approve:` still waits for you every time. `soul_proposals` are
  queued in §23.2 every time unless you switch on that block's *apply without asking*, and reach
  only the soul files `propose_edit` may name (`MindVault.PROPOSABLE_SOUL`): the model names the
  file, so a proposal against any other — `USER.md`, `soul.yaml` — is dropped with a schema verdict
  before a dry run shows it, and the queue refuses it anyway (§23.2). The
  installer stamps `author` (`house`, `card`, `you`, `her`) in the state file; the block file's
  own claim is never read. The owner switches (`auto_apply`, `panel`) live in the state file too,
  which no card carries, no block file can set and her hands cannot write — so the rule that the
  file asks and the owner grants holds without a second store. A block whose overlay variable has no
  gates is a **choice**, not an arc (`pick` in its summary): its values are styles, and she picks
  among them herself on the block's own trigger. That is the default. A person who names a value
  **holds** it (`owner.hold`): no run of hers is due while it is held, by day or by night, and one
  already thinking is stale; giving it back (`hold: false`) leaves her where she is until she next
  looks. A run started by hand is that person's press and still applies. Never reachable: the constitution,
  the partner model's `USER.md` bullets, `memory/`, another block's state, another character.
- §41.6 **Her hands.** `list_blocks`, `read_block` and `propose_block(name, reason, content |
  find+replace, overlays?)` are advertised where the mind runs and blocks are on (`spawn_env`
  `blocks`, rate `TOOL_RATE_BLOCKS`). The server validates the whole folder with the runner's
  validator and refuses a block somebody else wrote; the host (`SelfEdit.propose_block`) installs
  a plain desk-tier block (`state` / `notes` only, no `inject`, `max_hands: 0`) at once as
  `author: her`, and **MUST** queue for owner approval (§23.2) any block that writes `overlays`,
  `phase`, `soul_proposals`, `tell`, `research`, `skills`, or `goals`, declares `inject` (which
  appends into Block 5a of every future system prompt), or sets `max_hands > 0` — whose approval
  installs the whole folder, your rewrite included, checked whole before the queue lets go of it.
- §41.7 **Surfaces.** The runtime's `/api/mind/blocks` (roster with every gate explained, due,
  next and why; `POST …/{name}/run {dry_run}` inline with the exact system, input, completion and
  verdicts; `PUT …/{name}/state` `{values, hold?}`, a person's edit inside the schema, journaled and
  committed `now=True`; `POST …/{name}/pending`; `GET …/{name}/preview?value=&probe=`, her complete
  first-turn message array with every passage tagged `same` or `staged` and early terms flagged;
  `…/audit`; and the files) and the host's `/api/characters/<id>/blocks` (list, write, delete,
  enable, owner switches, the state, export a zip, import, copy to another character, install from the
  library, preview, audit) work with her stopped as well as running, except a run. On the mind page,
  whatever a block's buttons open (a run's answer, the state form, the preview, the history, the
  files) **MUST** be drawn inside that block's own card, and redrawing the roster **MUST NOT** lose
  the reader's place or an unsaved file. The preview
  and the audit **MUST** read the block they ask about as switched on whether it is or not — a
  block its owner unticked at review, or switched off since, is still one they may want to read
  before switching it back on — and say which it is (`enabled`); no other switched-off block is read, and
  nothing is written. Every change
  publishes a `block` event on the one bus. The chat's inner-life panel shows a block's stage only
  when the block says `visible: panel` **and** the owner switched it on, and always shows a parked
  stage waiting for you. **What waits on you MUST also be asked in the chat column itself**, not
  only in a tab you have to open: every stage parked for your OK and every edit she queued for
  your ruling (§23.2, her identity blocks included) is one `role: "ask"` row in the conversation
  log (§2.6), published on the `message` event and redrawn by a reload, carrying `ask` — for a
  stage `{kind: "block", ref, block, title, var, from, to, evidence}` (the same three quotes the
  panel shows), for an edit `{kind: "edit", ref, surface, reason, diff}` (its changed lines, the
  panel's `diff`; an identity block adds `block` and `asks_for`). Each room **MUST** draw it with
  the panel's two answers, sent to the same routes (`POST …/blocks/{name}/pending`, `POST
  /api/mind/edits/{id}`). An answer to a stage **MUST** name the one it answers (`ref`, the
  stage's `pending.id`), and the route **MUST** refuse it with 409 when a newer stage has been
  parked in its place — a run may replace one while you read it, and an answer to the old target
  and quotes is not an answer to the new. A room whose stream reconnects settles every ask it drew
  that was answered while it was not listening. Like a tool notice (§7.3) it is a record on the page and never a line:
  it **MUST NOT** enter a prompt's window, the inbox or a channel's outbound stream, and does not
  end her last reply's chance to be asked again (§39.1). The host reconciles the column with what
  is waiting — at the end of every tick, on every person's block edit, and when her mind starts —
  posting one row per thing newly waiting and never a second for the same one, a restart
  included. When it stops waiting the row is **settled**: a `settle_for` record folded into it as
  `answer` (`{outcome: yes|no|gone, at, …}`) and an `ask_settled` event `{id, answer}`, so every
  room open on her redraws it as what you answered — `yes` and `no` where your ruling landed (the
  block route at once; an edit on the tick that applies it, which your ruling wakes), `gone` when
  it went another way (withdrawn, superseded by a newer stage, a stage you set by hand, the block
  switched off). A settled row keeps its question and loses its buttons.
- §41.8 **Cards carry the design, never the progress.** Export puts each loading block's files in
  `extensions.yurios.blocks` (`{name: {files, writes, sha256}}`) under the soul payload's caps;
  never its state or notes, which the privacy harvest reads as private (evidence quotes and notes
  only). Import validates each block alone, drops one that fails, installs the rest as `author:
  card`, switched on or off as the card carries each — an arc is what such a card is for, so it
  **MUST** arrive running, and a phase-owning one writes the phase line at install (§41.4). She
  is parked under review regardless (§30.3): the review lists each block that changes who she is,
  ticked when on, and approving her is the yes that §41.5 asks for; unticking one there switches
  it off before she starts, and approval changes only the boxes that were changed. Blocks ride
  only with a verbatim soul: an arc's overlays replace sections of the PERSONA they were written
  against. A preset that ships a soul (`slow-burn`) creates a character of its own
  (`POST /api/blocks/library/<preset>/character`), installed by the house and switched on.
- §41.9 **Subjects.** `subject: character` is the only subject on this build. A block naming a
  world, scene or entity subject **MUST** be refused with a sentence pointing at the world engine
  (§40 on that build), which runs world blocks in its own simulation.

## §42 — Owner review of memory and room navigation

- §42.1 **One character at a time.** The room **MUST** offer Memory independently of the
  autonomous loop. It opens over the current tab. Closing it preserves the chat draft and
  selected file. The owner routes use the same character routing and access controls as chat.
  `GET /api/memory` returns a revision and separates active profile statements (including
  prose before the first heading), semantic facts, temporary requests, fiction and decision history. Quarantined
  claims **MUST NOT** appear as active. History hides retired wording until requested by ID.
  Block-owned relationship phases remain subject to §41 visibility and approval.
- §42.2 **Evidence.** The server resolves an item or message ID within this character.
  An exact exchange, a source day, owner wording and missing evidence **MUST** be distinguished.
  Wording found in the saved system prompt is evidence of inclusion only. The UI **MUST NOT**
  present it as an explanation of why a particular reply was generated. A search term confers
  no authority to change a record.
- §42.3 **Decisions.** The room **MUST** preview the affected statements, source exclusions,
  replacement and duration where applicable before asking for confirmation. `POST /api/memory/preview`
  and `POST /api/memory/apply` take an action, snapshot revision and retry key. Apply rechecks the
  revision under the character's profile lock. A stale edit **MUST** fail with 409. Replaying a
  successful operation **MUST NOT** duplicate it. The versioned decision log lives in the private
  Vault at `state/memory_decisions.json`. An interrupted working-file replacement **MUST** finish
  on reopening the store. Owner edits request immediate Vault history with a neutral subject.
  A `memory` event invalidates open views without broadcasting private text.
- §42.4 **Future use.** Correct retires the selected wording and records the owner's replacement
  in the always-supplied profile, including when correcting a fact previously recalled by
  relevance. Forget and Keep as fiction retire matching working statements without deleting the
  transcript. A claim exclusion matches the complete normalized statement. It **MUST NOT**
  suppress a longer fact just because it contains the same words, or match a speaker label.
  The preview includes normalized copies and derived name statements that will be retired.
  Fiction can also exclude an owner's chat message before extraction. Matching source
  messages are excluded as a whole, including any unrelated details in them. A message of fewer
  than four words does not identify itself — a later "yes" is not the excluded one — so it **MUST**
  match only beside the other half of its exchange. The preview **MUST** disclose this.
  A decision made while a reply is pending **MUST** follow that message ID into the completed
  exchange. Message boundaries survive line breaks in either message and an index rebuild.
  Exclusions apply to personal recall, inspection, recent prompt history, summary,
  partner extraction and DREAM, including profile classification and persona proposals.
  Check model input before sending it and check again before filing
  results. Rebuilding the derived index **MUST** include eligible semantic facts at salience 2.0.
  The current input and visible conversation stay intact. The UI **MUST** explain that other
  wording may need separate review and that chat, journals, decision records, Git history,
  backups and prior provider requests may still hold the original. No action promises erasure.
  **Asking her in the chat is the same decision.** When a message asks her to forget something and
  the extraction retires a claim for it, that claim **MUST** be recorded as a Forget: not held for
  low confidence, and with the exchanges that taught it, or restate it, excluded from her prompt,
  recall, summary and facts. A restatement shares at least two content words with the claim and 60%
  of its own. The request itself stays, and so does anything told to her afterwards. A promise she
  made in such an exchange **MUST NOT** be filed, and an open goal from before it that only restates
  the claim **MUST** be let go. "Forget it" on its own asks for nothing. Live, 25 Dec 2026: the line
  left `USER.md`, the conversation went on supplying it, and minutes later she filed a goal to save
  the fact again.
- §42.5 **Duration.** New requests can temporarily override a preference. Make temporary also
  retires the selected lasting statement. Make lasting requires explicit confirmation and grants
  no persona approval. `GET /api/memory/requests` lists active requests for the room. Reply and
  session requests are bound to a valid chat session and end no later than runtime restart.
  Only a successful owner reply consumes a next-reply request. Timed requests use the runtime
  clock, survive a restart until expiry and display their end in local time. The owner can end
  an active request early.
- §42.6 **Room tabs.** Inner Life **MUST** distinguish pending decisions from live activity,
  keep timers available independently of the mind snapshot and allow older journal days.
  Opening a result **MUST NOT** mark it delivered. Files offers recent files, name search and
  separate inbox and reference destinations. Workspace GET returns a revision. The editor sends
  it on PUT, which **MUST** reject a stale revision with 409. An unsaved editor offers Save,
  Discard and Stay before replacement. A failed or late save **MUST NOT** discard newer edits,
  including an undo to the previous saved version while a write is pending.
  Gallery applies `all`, `waiting`, `sent`, `seen` or `unrated` before paging. Opening and stepping
  through pictures in the viewer **MUST NOT** change ratings or delivery state. Crossing a
  filtered page boundary after rating or marking a picture **MUST** continue from its
  ledger position even when it no longer matches the filter. Escape closes
  the viewer. Mark as seen and Undo wait for server confirmation (§7.6).

## §43 — Conversation and continuity

- §43.1 **Choosing a subject.** A character MAY surface up to three current interests
  grounded in her live drives, setting, journal, research, plans or desk artifacts. Inner Life
  MUST identify the source, offer to explore it in chat without sending a message, and let
  the owner set it aside. A set-aside subject is never offered again; a plan of hers set
  aside ranks last among her optional plans and is not dropped. Revalidate evidence and §42 exclusions before rendering or using
  it. Keep bounded, character-local marks for private exploration and delivered speech.
  In §15.5 a familiar subject MAY give way to a fresh alternative. Prefer a different
  subject for free time, discretionary new work and spontaneous remarks after repetition.
  A user reopening the subject resets its penalty. APPRAISE and DECIDE MUST remain model-free.
  No cooldown may delay direct replies, requested work, timers or promises. An unavailable
  embedder MUST leave a working deterministic selection path.
  **Private development.** `MIND_DEVELOPMENT` (boolean, default true, live
  override per character) MAY keep one question each for companionship, craft
  and independent curiosity in `state/development.json`. Each records a current
  SOUL drive (falling back to setting or personality for a card without drives),
  the question, an epistemic status (`established`, `uncertain` or `superseded`)
  with any named `missing` gap, a tentative view, a proposed self-executable
  trial, a date and references. A later source that corrects or explains the earlier one
  settles the question; `uncertain` is for an answer that may no longer hold when nothing says
  what is true now, never for a name, date or author the sources omit.
  A revision MUST cite one or two supplied sources including a fresh one, and its
  view MUST share a detail with each source it cites. This lexical check cannot
  establish correctness. A view that fails it MUST NOT use up the evidence.
  A review MUST use one kind of evidence, and the kinds with something fresh
  MUST take turns so that none holds back another:
  *reading* (curiosity), at most two indexed local passages, excluding raw web
  pages and summaries. A passage is at most 600 characters and a longer document
  is read on over later nights. One bearing on the question she carries goes first,
  and a second is offered only when it concerns the same subject;
  *feedback* (companionship or craft), at most six owner excerpts from the seven days
  ending on the review date. A candidate says how they like things or want to be
  treated, or is a line she picked as a request or the partner model (§2.1) learned a
  preference from, whatever its wording. Craft reviews MAY also see one matching read-only desk note excerpt
  as non-citable context;
  *trial* (the area it belongs to), her own journal's note that she did what an idea
  proposed. It MUST be cited beside the source behind that idea, and a plan, a promise
  or an intention is not one;
  *observation* (curiosity), at most two attributed owner observations.
  Respect disabled retrieval slots. A deliberate rest MUST be taken at its word
  whatever else the answer holds, and retires the offered evidence without creating
  an interest. Evidence offered on three nights without a usable answer is retired
  too. Keep at most 256 used digests, retaining active shelf digests ahead of older
  owner digests, and preserve untouched areas on disk when saving. Evidence labels
  MUST NOT remain in a saved field.
  The host supplies IDs, validates against the current source after generation
  and rechecks the drive, set-aside marks, sources and §42 exclusions before use.
  Rewording a drive keeps its question; dropping the drive hides it.
  A trial MUST NOT delegate work back to the owner, and carries no authority,
  delivery, skill installation or proof of success.
  Repeated evidence alone MUST NOT prompt a new inquiry. Private development
  adds at most one nightly job (§21.2) and no timer. It MAY supply one relevant
  idea to free time and goal work. An owner reply MAY see the question
  she keeps about her reading, when relevant, with its verified excerpts and any explicit
  `uncertain`/`superseded` status or `missing` gap, dropped first for space. Relevance is
  shared wording, nearness in meaning on her own embedder measured against small talk, or an
  open question about what she has been reading or thinking; the embedder failing MUST leave
  the other two. An open question with nothing saved MAY be given up to two shelf passages
  instead.
  Asked an open question with that block in the prompt, the reply MUST also be pointed to it,
  and to the latest excerpt in it, after the reply-length note and before the hard limits. The
  persona is many times longer, and without the pointer the reply was about her room; without
  the latest excerpt named it retold what that one had corrected.
  *What the owner asks of her* is kept apart from her own questions, in `state/wishes.json`
  (`mind/wishes.py`), because citing a line in a question does not make it a request. The same
  nightly job first goes over the owner lines of the last seven days it has not gone over, at
  most twelve a night, without her persona: whether each asks something of her, one short call a
  line, and then in one call which earlier one each of those changes. A line counts when she says
  so, or when its wording or the partner model already marks it as a request, and is then not put
  to her. A line MUST be judged beside fixed examples of news and of a wish, and news MUST be one
  of the answers: shown one alone and asked to pick out requests, the model picks small talk.
  These calls and her question MUST follow `UTILITY_THINKING` and leave a pass the room every
  other utility call has (§2.4). Each prompt MUST state the shape of its answer, since a thinking
  call is not held to a schema on every route. A source named by its document or its label MUST
  be read as the one offered source it fits, and refused when it fits none or several. She MUST
  NOT be asked about
  the same line twice once she has answered, and a failed answer MUST NOT lose a marked request
  or stop her own question. Keep the address of each line and never her wording of it, at most
  eight subjects. Past that, a line only her own judgement took for a request MUST be let go
  before one its wording or the partner model marks, or one that took another's place, and the
  oldest of each kind first. Two lines are joined only where the partner model
  recorded that one took the other's place (§2.1), which wins, or where she points at the
  change; an unrelated request MUST NOT displace another. A line the record joins to one she
  carries counts as a request too.
  These reach every owner reply, whatever its subject, because a wish about how she talks
  resembles no message. They MUST be the owner's verified words alone, each with the one it
  changed marked as replaced where they differ, and placed after the reply-length note and
  before the hard limits. Several MUST be a list, one line each in the order they were said,
  and none is left out for being unlike the message. An active §43.2 control outranks them. A line excluded under §42
  MUST leave them at once.
  Replies MUST NOT receive the private interpretation or proposed trial, nor the question kept
  about a preference, which would reopen what they settled. Keep it out of peer replies, greetings
  and the exported character. Disable its use together with the option.
- §43.2 **Conversation controls.** The owner MAY change questions, initiative, reassurance,
  playfulness and listening separately from identity and personal facts. Lasting length
  remains the §38 override. Other lasting changes require explicit confirmation. Apply
  field overrides in order of creation, with next-reply changes last. Follow §42.5 for
  session, next-reply and timed lifetimes. The room MUST show effective and usual values,
  offer early dismissal and label the end time locally. Place the resolved guidance beside
  the length note before hard limits. Ratings MUST NOT affect it. Owner routes under
  `/api/memory/style` operate even with the mind disabled. Changes invalidate other views
  through the event hub. Timed or lasting controls for starting new background work and for
  discretionary interruptions are independent and character-wide. They cannot grant
  permissions. Quiet holds greetings, murmurs, goal questions and unsolicited reach-outs;
  a reach-out the owner asked for (their goal, or her promise to them) is not held. A held
  reach-out keeps its consideration cooldown, so it MUST NOT crowd out other work.
  Requested timers and standing report deliveries keep their existing contracts.
- §43.3 **One missing detail.** A task step MAY end with `ask_user` for a required choice.
  Keep the question ID, wording, missing detail, options and delivery state on the same
  waiting goal. Check eligible recent owner answers before speaking. Apply §18's hard
  gates and deliver one chat message with a stable ID through §2.6 and the inbox. A delivered
  question MUST NOT be repeated on silence, wakeup, reconnect or restart. The original goal
  MUST remain waiting until answered, redirected or cancelled. Offer the same choices,
  delegation, redirection and cancellation in chat and Inner Life. An unambiguous committed
  owner answer may settle exactly one matching question. Ambiguous replies, peer speech
  and unrelated turns MUST NOT settle it. Before the question is delivered, only an
  explicitly stated decision ("let's go with …") qualifies, never a bare choice. Work
  that lands while the goal waits is kept on it, and the goal keeps waiting. An explicit decision must match both the goal
  and the pending question. Store its answer and evidence once and supply them to the
  resumed task, including tool continuations. No new task is filed for that answer.
- §43.4 **Together.** An owner MAY keep multiple shared activities per character, including
  open-ended conversations with no goal, deadline or completion condition. The room MUST
  offer creation, copying eligible recent chat by choice, switching, pausing, resuming,
  finishing, abandoning, archiving and Markdown export. Archived and abandoned activities
  are read-only; a finished one MAY be resumed. Typed invitations MAY suggest an
  activity. A suggestion MUST NOT save a thread or authorize work without a user action.
  Keep the history, topic, notes, decisions, unresolved questions, optional next step,
  suggested directions, linked workspace paths and any story manuscript together under
  `state/together/` in one atomic record per activity. Validate the revision on write,
  including after generation. Retries MUST NOT duplicate a contribution. Files MUST render
  a read-only view of the same revision. Keep fiction and activity text out of the room
  transcript, personal memory, goal extraction, journal and DREAM. Limit model context
  to the character, relevant controls, current thread, explicitly linked excerpts and
  eligible §20.2 reference results for research or agreed work. A failed call leaves
  the previous revision intact; a failed background draft is not retried until the
  activity changes. Foreground collaboration MUST work with autonomy off.
  The default is **Together only**. **Think about it** MAY leave one idea per invitation
  or exchange. **Work on it** requires an explicit task and MAY leave one draft per task
  authorization. Use only an eligible §22.7 sitting and respect §43.2. A background
  contribution MUST NOT run tools, advance the manuscript, make a decision for the owner,
  send reminders or change a paused or closed activity. Emit an `activity` invalidation
  with ID and revision, without private text.
- §43.5 **Returning.** On arrival after a meaningful gap (at least five minutes since
  the last known departure or owner chat, subject to §9.8 reconnect suppression), the
  room MAY show up to three continuations. Use active threads, pending §43.3 questions,
  §22.8 work with an available file and the §18.4 inbox. Deduplicate by stable ID and
  artifact path. Offer the original action and omit an empty view. A preview MUST NOT
  generate speech, settle a choice, mark finished work heard, or deliver a held picture.
  The committed reply rule in §22.8 and inbox visibility rule in §32.5 still apply.

## §44 — The house's background lane

- §44.1 **One queue for her own thinking.** A host runs every character in one process, so their
  background work shares one machine. Goal and tool steps, blocks, `promise_review`, `ingest`,
  `handed`, `dream` and `muse` **MUST** take a slot in the process-wide lane (`mind/lane.py`)
  before acting and give it back however the act ends. Preparing a reach-out (§18.2c) takes a
  slot. Delivery through Gate 2, chat turns, signals, greetings and murmurs never pass through
  the lane. A slot holder still stands down for a conversation at the
  model's door (§17.4). `MIND_BACKGROUND_SLOTS` (default 1; 0 = no limit) is how many slots
  the house has. `dreamjobs._NIGHT_LOCK` (§21) and the camera's park lock (§7.6) still apply
  inside a slot.
- §44.2 **Order.** Waiters are ranked: work the owner asked for (a goal with `user:` or
  `promise:` provenance, a document handed to her desk), then her own (other goals, free time,
  reading, blocks), then maintenance (DREAM, `maintenance` goals). Ranks are strict. Within a
  rank the character whose last grant is oldest goes first, then arrival order, so one character
  cannot starve another. The lane **MUST NOT** read a clock: timestamps come from the asking
  mind's injected clock (§27).
- §44.3 **Holding.** The host **MAY** hold the lane with a reason. It holds while the data disk
  has less than `MIND_BACKGROUND_MIN_FREE_GB` free (default 2; 0 = never). A held lane starts
  and queues nothing new, and a slot already running finishes its step. A hold releases existing
  waiters without an attempt so the next tick can choose again. DECIDE reads the hold
  before choosing: her thinking scores 0 with `waits: <reason>` in the trace, and the rest of
  the tick still acts.
- §44.4 **Setting aside.** The owner **MAY** set a waiting job aside. It leaves the queue, the
  tick records it as not attempted (no goal history, no cooldown), and DECIDE scores that goal or
  impulse 0 for that character for one hour, saying so in the trace. Held and set-aside work
  stays ineligible even when `MIND_ACT_THRESHOLD` is zero. A running job **MUST NOT**
  be stopped this way. A mind stopped while it waits leaves the queue and returns any slot it
  was given.
- §44.5 **Visibility.** `GET /api/house/background` answers `{slots, held, running, queued}`, each
  job with its character, what it is, its rank and times, and for a waiting one its position and
  reason. Every change, including a hold starting or ending while idle, publishes a `background`
  event on the lane's hub. `GET /api/house/background/events` streams the current snapshot once
  on connect and each change thereafter. `POST /api/house/background/{id}/cancel` sets a waiting
  job aside and returns the snapshot with it removed (`409` when it is no longer waiting).
  All three are owner-or-loopback. The switchboard
  shows the strip only when something is running, waiting or held.

- §44.6 **Privacy and background activity.** The house owns the permission record
  in `DATA_DIR/activity.json`. Changes require the owner boundary (§32.4), the current
  boot and revision and, for a companion, the reviewed identity and effective
  connection. The host **MUST** persist each decision before enabling it. The
  record and change event **MUST NOT** include keys, URLs, prompts or messages.
  A different character generation, changed model, endpoint or credential
  **MUST NOT** inherit a grant. Each grant rests on the parts of her setup it was given
  for: replies, tools and notifications on the chat model with its server and
  credential; summaries on the utility model; autonomy on both; memory and
  embeddings on the embedding model; research on the search service; pictures on
  the camera and on the chat model that writes their prompts; voice on the speech
  engines. A change **MUST** void the grants that rest on the changed part and
  **MUST NOT** void another. A changed chat model also returns her to Chat only.
  Choosing the approved setup again restores what was approved for it.
  The host records adoption in `DATA_DIR/activity.initialized`. If the permission
  record goes missing after adoption, the host **MUST** start paused with every
  companion in Chat only and no grants. The one-time upgrade **MUST NOT** run again.
  Existing local installs keep their switches. An upgraded online install keeps
  answering: the key its owner configured already authorized the replies they ask
  for. Work it would do unasked (autonomous calls, summaries, remote embeddings,
  paid pictures) **MUST** wait for review.
  A changed permission **MUST** reach a running companion at once. One who cannot
  act on it (a mind that will not start) is reported as failed in her health and
  **MUST NOT** keep it from the others or fail the request. Revoking voice
  closes open companion voice sockets even when idle and stops ambient speech.
  A voice turn that ends unfinished, by this or any other way, **MUST** withdraw its
  draft from her other rooms.
  Only a memory
  model that was off when she started, or that was changed, needs a restart.
  An online camera uses the key the host hands it and **MUST NOT** look for another
  in the environment or a file. Without one, the note in the chat names that setting
  and the steps after it: a restart, and approval for the new account.
  An approved server on another computer is probed, watched and pinned like one
  on this computer. An unapproved one is not contacted, including by a local
  camera checking which models share the graphics card.
  - **Chat only** is the initial mode. Save conversations and reply when
    asked. No generated greetings, autonomous ticks, indexing or summaries.
  - **Chat and remember** also permits local summaries. Indexing requires
    the memory choice. A hosted utility or embedding model additionally
    requires permission for the corresponding use. Summaries and what she learns
    about the user **MUST NOT** depend on memory search. A completed memory load
    consumes the approval to download missing weights. A later cache miss
    requires another explicit save with memory enabled.
  - **Independent companion** also permits greetings, goals, unsolicited
    messages and DREAM under the existing switches. Hosted autonomous calls,
    tools during replies, independent tools, notifications, web research, image work and voice
    **MUST** respect separate permissions. An online reply permission alone
    **MUST NOT** authorize an unattended call. Recheck at each provider
    attempt, including retries. A 409, 429 or 5xx from an OpenAI or LM Studio
    server is asked again at most twice, after a short wait or the one the
    server names, and each attempt that may have been billed is charged
    (§17.3). A timeout is not retried. An unreadable record **MUST** fail closed.
  - **Pause background work** holds the lane, stops the mind and blocks new
    memory and background calls for everyone until resumed, including after
    restart. Requested replies stay available, with the searches and pictures asked
    for in them and what memory search already holds. So do timers and reminders:
    one that lands is told (§7.5), and rings (§18.4.4) if her notifications are
    approved. Nothing she starts herself does. The journal is still written.
    Indexing, summaries and learning about the user **MUST** be held, not dropped,
    and done on resume. A line already indexed **MUST NOT** be indexed again.
    Summaries and learning still queued when she stops are
    lost (§2.6). **Quiet until morning** silences
    interruptions until the next 08:00 on the host without suspending approved
    work. It holds landed timers, including ones waiting for a conversation to end,
    and messages she owes, and she tells them when
    it ends. Neither action guarantees cancellation of a request already sent.
    Quit uses the existing local shutdown route (§11.3).
  - The switchboard and House settings show controls. The latter shows
    effective destinations and per-process admission counts. The lane stream
    also carries `activity_settings` so other tabs can refresh without polling.

## §45 — The program and her data

- §45.1 **Two folders.** The *program* is the folder holding the `yurios` package and what ships
  beside it: `web/`, `engine/`, `soul-src/`, `cards/`, `desktop-shell/`, `.env.example`. The
  *installation* is the folder holding `.env`, `.yurios/`, `data/`, the legacy `vault/`, `models/`
  and the records beside them. A checkout is both. A packaged program **MUST** be
  treated as read-only. Nothing at runtime **MAY** write under the program folder unless the
  program folder is also the installation. The one exception is the engine's links in a Windows
  package, which can't carry them (§45.9). A shipped file **MUST** be found from the package's
  own location (`yurios.paths.PROGRAM_DIR`), never through the working directory.
  When seeding a Vault or creating a World, copies of shipped files and directories **MUST**
  take the installation's creation permissions so they stay editable even when the program
  is read-only.
- §45.2 **Which installation.** `yurios.paths.install_root()` decides it, in order:
  `YURIOS_ROOT` when set; for a packaged program, the platform's data folder
  (`$XDG_DATA_HOME/YuriOS`, else `~/.local/share/YuriOS` on Linux;
  `~/Library/Application Support/YuriOS` on macOS; `%APPDATA%\YuriOS` on Windows); for a
  checkout (`pyproject.toml` beside the package), the checkout; otherwise the working directory.
  The working directory **MUST NOT** change the answer in the first three cases, and `yurios`
  and `python -m yurios.world` both enter the installation before reading `.env`. A relative
  `YURIOS_ROOT` is resolved once, where it is first read, and written back to the environment as
  an absolute path so later reads and child processes agree. `daemon.install_root` is this
  function. The package's import-time privacy defaults (§11) read the installation's `.env`,
  never one in the working directory. A program is *packaged* exactly when `yurios/_build.json` exists. The
  packager writes it (`{version, commit, built, target}`) and a checkout **MUST NOT** contain one.
  A relative `APPDATA` or `XDG_DATA_HOME` **MUST** be ignored. The Windows fallback is
  `AppData/Roaming/YuriOS` under the user's home.
  House settings → Overview **MUST** show the installation folder and the active `DATA_DIR`
  to direct local users. `GET /api/house` returns these paths in `folders` only for direct
  local requests (§11.1). `POST /api/house/open-data-folder` **MUST** require the same local
  access even when remote host commands are enabled, accept only an empty JSON object and
  no query parameters, and ask the desktop to open only this installation's folder off the
  event loop. A remote or forwarded request **MUST NOT** trigger the desktop action.
  The same direct local view **MUST** identify the running build, whether it is a
  checkout or packaged, and the program location (`installation` on `GET /api/house`).
  Explain what uninstall keeps and the Windows deletion choice. The uninstaller
  **SHOULD** report the model and other measured sizes separately. These are estimates
  across configured locations. Shared files need not free space when one copy goes away.
  An unavailable estimate or broken reporting dependency **MUST NOT** interrupt uninstall.
  **Check storage** (`GET /api/house/storage`) is also direct local only. It **MUST** measure
  on demand off the event loop, returning only approximate file sizes and a partial-result flag.
  Count model cache files (including the Hub's cache-wide `blobs/xx/<hash>` payloads)
  and image checkpoints including partials, conversation logs, selfies
  and uploads for current and archived characters, staged backups, character snapshots and
  update snapshots. The voice and memory models are counted when their cache is inside the
  installation, as a packaged one keeps it. A folder these start from may itself be a link to
  another drive and is followed; links inside it are skipped, and hard-linked files counted
  once. The check **MUST NOT** read
  file contents, modify files or accept a path from the caller.

  **Downloaded models.** Only direct local users may list recorded GGUF files
  (`GET /api/house/models`), reuse one (`POST /api/house/models/reuse`) or remove
  one (`POST /api/house/models/remove`). Report file sizes, sharing and current uses.
  Mutations **MUST** require JSON, the current boot and a fresh selection ID, never
  a caller-supplied path. Recheck files on a worker. Limit changes to this installation's
  default unlinked model folder. After explicit confirmation, remove only the matching
  download and its cache records. Protect current and saved house choices, character
  overrides including offline characters, downloads and models loaded this session.
  Unknown layouts, ambiguous references and custom caches **MUST** stay read-only.
  Preserve other snapshots, other installations' files and user data.
  A refused GGUF in the managed cache **MUST** be listed separately from usable
  weights and excluded from reuse. The local owner may discard the refused copy
  even if its model name is configured, and the list says who uses it (§2.4 has what
  they see afterwards). The server **MUST** verify that the file
  still fails its check and recheck its identity, cache ownership, locks and
  resident uses before removal. An old refusal cannot authorize deleting a good file.

  Local setup **MAY** look for recorded downloads at the platform data location and
  known YuriOS checkout locations without searching the home directory or reading
  another installation's settings. Reuse **MUST** match the repository and quant,
  check known YuriCore sizes and pass the normal file audit (§2.4) before registration.
  Share bytes through an independent hard link on the same filesystem. Removing either
  name **MUST NOT** break the other. Reuse alone changes no provider or character settings.
  Resolve home-folder aliases when matching installations. Successful reuse **MUST**
  supersede a previous failure for that model and cache immediately, without a retry
  delay or restart. A live boot board waiting for that file follows its load.
- §45.3 **First run.** A packaged program has no installer step. The first `yurios` command, or a
  server started directly, **MUST** prepare its installation before reading `.env`
  (`yurios.firstrun.prepare`):
  - create the folder (mode 0700);
  - write `.env` from the program's `.env.example` with a fresh owner token, as `install.sh` does.
    The template is always the running program's, never a copy found in the installation.
    It is never written in place: it is hard-linked into place, or renamed where the filesystem
    has no hard links, so a failed write leaves no `.env` rather than an empty one;
  - tighten its permissions (§11.8);
  - seed a Vault from the program's `soul-src/` (`yurios.seed`, §5.1) when the installation
    holds no mind in any layout. `DATA_DIR` and `VAULT_DIR` are read through the config itself,
    relative to the installation (a blank value is the installation folder). A `.env` the config
    cannot load counts as a mind, so nothing is seeded. A mind is anything in the
    `VAULT_DIR` folder, a `layout.json` or `characters.json` in `DATA_DIR`, or an entry in
    `DATA_DIR/characters/`. The Vault is seeded at `VAULT_DIR`.

  Preparation is idempotent and **MUST NOT** overwrite an existing `.env` or seed over an
  existing mind. An installation that already has its `.env` and a mind **MUST** be left
  untouched: no lock file, no permission repair. Preparation runs before every command,
  `yurios doctor` included (§11.8); startup still repairs permissions. `.env` is created so that it can never replace one that appeared meanwhile.
  Seeding refuses a target folder that holds anything. It builds the whole Vault, git commit
  included, in a staging folder beside it and renames it into place only when complete, so a
  failure leaves no Vault and the next run starts over. Concurrent preparations of one
  installation take turns on `.yurios/firstrun.lock`, and the holder removes staging folders a
  killed seed left. A staging folder is named `.<vault>.seeding-*` and carries a marker file
  from creation until just before the rename. Cleanup **MUST** delete only folders whose
  name starts with that exact prefix (never a glob) and that carry the marker. The process then works in the installation.
- §45.4 **Fetched files.** The Live2D runtime and rigs fetched at runtime (§6.6) live at
  `<installation>/live2d/vendor` and are served at `/live2d/vendor/`. A checkout that is its own
  installation keeps them at `web/live2d/vendor`, where earlier builds fetched them.
- §45.5 **Versions.** Support bundles and diagnostics (§36.7) report the program's commit.
  A packaged program has no git, so it reports the `version` and `commit` in its build file.
  A program that is neither packaged nor a git checkout (an installed wheel) reports no commit.
  The installation's own git, if it has one, **MUST NOT** be reported as the program's.
- §45.6 **The Linux AppImage.** `packaging/appimage/build.sh` builds it from `git archive HEAD`,
  so only committed files can reach it. It writes the build file (§45.2) with that commit.
  The builder **MUST** target `linux/amd64` even when the build host uses another architecture.
  An emulated build may unpack the verified packaging tool before running it. The
  image carries a relocatable CPython 3.12 with every dependency installed into it (CPU torch,
  the prebuilt CPU llama.cpp wheel, the `voice`, `llm` and `desktop` extras), the GPU llama.cpp
  beside it (below), the program with a
  prebuilt `web/dist` and engine, Node ≥22.18 for her World (§40.13), and git with its own
  libraries. Her desktop window (§6.5) needs X libraries that `install.sh --desktop` gets from
  apt and a fresh desktop lacks (`xcb-cursor`, `xkbcommon-x11`, the xcb utilities). The image
  carries them in `usr/lib/qt-host`, and the build adds that folder to the RUNPATH of each Qt
  library that names one. `libxkbcommon` **MUST** travel with `libxkbcommon-x11`, though every
  desktop has its own: the x11 half uses the other's private structures, and a mismatched pair
  crashes the window on start. They are found by what needs them however the window is started, and
  the house **MUST NOT** set `LD_LIBRARY_PATH` for them, because that would reach the browser
  it opens too.
  It **MUST NOT** run `npm`, a compiler or a package install at runtime, and **MUST NOT** need
  Python, Node or git on the machine. Kokoro's phonemiser uses the `espeakng-loader` wheel's
  library and data when no system espeak-ng works (§9.1), and its spaCy model
  (`en_core_web_sm`, which misaki otherwise pip-installs on first use) is installed in the
  image, pinned by hash. The image's interpreter **MUST NOT** import the program from the
  working directory (`PYTHONSAFEPATH`, with `PYTHONNOUSERSITE`, inherited by every Python the
  house spawns — her tool server too, past the MCP SDK's sanitized environment). Weights the program downloads through
  Hugging Face use `<installation>/models/huggingface` as the default `HF_HOME`
  (`yurios.firstrun.environment`). Direct GGUF files use `GGUF_CACHE_DIR` (default
  `./models`). When blank, the Hub chooses its cache. Space checks, progress and cached
  resolution records **MUST** use the same cache as the download.
  - **Its GPU.** Built once for every machine, the image carries both llama.cpp builds: the CPU
    wheel, installed as usual, and the same version's Vulkan wheel — the one `install.sh` puts on
    an NVIDIA machine, checked against the hash `install.sh` carries (§2.4) — in a folder of its
    own that the build file's `llama_gpu` names. The Vulkan build cannot simply replace the CPU
    one: without a Vulkan loader it fails to import. So each process chooses before its first
    `import llama_cpp` (`providers/llama_build.py`): the GPU build when the machine has an NVIDIA
    card (the GPU the Vulkan wheel is reviewed on; `gguf_fit.nvidia_smi` also finds the tool where
    an older Windows driver keeps it, off `PATH`) and that build, in a child process, imports
    and reports GPU offload; otherwise the CPU build. The probe runs in a child so a Vulkan driver
    that crashes on start takes down only the probe. The choice goes into `YURIOS_LLAMA_BUILD`,
    so the processes the house spawns take it without probing again. The supervisor **MUST NOT**
    hand that on to the server: `yurios start` may have chosen for its own checks, and a server
    that takes the answer has no reason to show and never notices a new driver. When a card is
    there and the GPU build didn't start, the model readout **MUST** say why beside "CPU" (§2.4's "a GPU
    sitting unused"). The pages that offer YuriCore (§11.3.4) try it too, before a model is chosen
    (`llama_build.trouble`): a card she can't run on **MUST** be named as that, never as missing,
    and never promised to help. Trying it **MUST NOT** fail those pages, whatever a driver prints,
    and they wait for it only briefly (`TROUBLE_WAIT_S`), then say it is still being checked. The
    answer to such a page carries `checking: true`, and the page **MUST** ask again until it
    doesn't, including after a temporary connection or server failure. Account for a model
    load that chose a build while the page waited for its check. A process keeps the build
    it chose, so one that chose the CPU before the driver
    answered **MUST** say that a restart brings the card in, not promise it. torch stays the CPU
    build: voice and embeddings run on the CPU, and a CUDA torch would add gigabytes. An AMD GPU gets the CPU build and the LM Studio recommendation,
    as from `install.sh`.
  - **Its licenses.** The build writes `THIRD_PARTY_LICENSES.md` beside the program
    (`scripts/notices.py`) and a copy beside the AppImage for the release. It lists every Python
    distribution in the image (the GPU folder's included), every JavaScript package the web
    bundle and the engine carry (`scripts/npm_licenses.mjs`, the lockfiles' non-dev entries),
    and the programs and libraries the build adds (CPython and what is built into it, git, Node,
    the window's X libraries, the AppImage runtime). Each entry has its license and that
    license's full text where the component ships one; a text shared by several components is
    printed once. A component under a copyleft license (GPL, LGPL, AGPL, MPL, EPL) **MUST** also
    be listed with where its source can be had. The hand-kept asset notices
    (`THIRD_PARTY_NOTICES.md`) close the file. `CHANGELOG.md` ships beside it too.
  - **Its mount.** An AppImage's files exist only while the process that mounted them runs. So
    under an AppImage the detached supervisor **MUST** be started by running the AppImage again
    (`$APPIMAGE daemon --root <installation>`), never forked from the launching process, whose
    exit unmounts the program under it. `APPIMAGE` is only believed for a packaged program.
  - **Launching.** With no arguments the AppImage runs `yurios open`: start her if she isn't
    running, wait until she is ready, then open the house in the desktop's browser, signed in
    with a single-use code minted over loopback (§11.1). The owner token **MUST NOT** appear in the
    URL. The trade for that code **MUST NOT** send the token anywhere but a loopback address
    (the house mints codes for no one else), nor through a proxy (`pairing.sign_in_code`); a
    house on another address opens on its sign-in page. The CLI's own requests to her
    (`cli._ask`, `HostClient`) carry the token — a LAN-bound house asks it of every
    caller, its own CLI included — so they **MUST NOT** go through a proxy, and **MUST NOT** be
    made at all unless her address is this machine's, checked for each request
    (`security.local_address`): a `HOST` the machine no longer holds may name somebody else's
    box, and a refused request sends neither the token nor its body. On Linux "this machine's"
    is read from the kernel's address tables, not inferred from a bind, which
    `ip_nonlocal_bind` lets succeed for any address. A request carrying the token goes only to a
    numeric address: a name — `localhost` included — is resolved once, and the request goes to
    the address that was checked (the first IPv4 one, where uvicorn binds a name), never to the
    name for the connection to resolve again. Starlette's `testclient` marker, loopback to
    `is_loopback` for an incoming peer, is a name like any other outbound. A launch
    that fails **MUST** say why even when there is no terminal. The launcher's
    error message **SHOULD** name a next step
    that fits the failure, and **MUST** name the log only when there is one: a launch that
    failed before the supervisor started has none.
    A configuration validation error **MUST NOT** echo a rejected setting value in
    the window or notification. Any other arguments are a `yurios` command.
  - **Startup feedback.** On a graphical desktop `open` **MUST** keep progress
    hidden for the first 1.5 seconds of each attempt. This delay **MUST NOT** hold
    up the browser or an error message. If still starting, it **SHOULD** show the
    current step and time since launch in a small window using the desktop pet's
    webview and bundled markup, available before the server starts. An engine that can't run
    that page (Internet Explorer's, which pywebview falls back to on Windows without WebView2)
    counts as no window, and **MUST NOT** be reported as having shown an error. Skip the window
    if startup finishes while the view loads. Hiding it **MUST NOT** cancel startup.
    Close it after handing the board to the browser. On failure, show advice, keep
    diagnostics expandable, and offer **Try again** and **Close**. Retry repeats the
    normal checks. The window **MUST NOT** receive credentials, sign-in codes or raw
    logs. A missing or failed window **MUST NOT** prevent startup or suppress the
    usual desktop notification on failure. Once the window has shown the error,
    closing it through the operating system **MUST NOT** trigger a second notification.
    If the browser cannot open, offer **Quit YuriOS** only for a verified
    running installation. Warn that everyone will be disconnected and ask
    for confirmation. Check the same held runtime lock and owner again before
    signaling, then wait for shutdown. A stale request **MUST NOT** stop a
    replacement or act on a port alone. The failure window can preview and
    save a local support report (§36.7) using fixed actions only.
    Login startup and `start` stay quiet.
    Concurrent clicks for the same installation **MUST** share the launch even
    when no window is available. If a window exists, a second click
    **SHOULD** raise it. A click that finds the launcher
    lock held **MUST NOT** start a second launch if raising the window fails.
    The short-lived lock on
    `.yurios/open.lock` coordinates launchers only. The supervisor's held lock
    remains the authority for whether the house is running.
  - **Desktop entries.** `yurios desktop on|off` writes or removes the applications-menu entry
    (`$XDG_DATA_HOME/applications/yurios.desktop` and its icon); `yurios autostart on|off`
    writes or removes the login entry (`$XDG_CONFIG_HOME/autostart/yurios.desktop`), which runs
    `start` and opens nothing. Both name the AppImage by its path, carry an `X-YuriOS-Entry` key,
    and **MUST NOT** overwrite or remove a file without that key. Every launch from an AppImage
    re-points existing entries at the AppImage's current path, before any argument is read, and
    changes only their `Exec=` line: a desktop switches an entry off in place (`Hidden=true`,
    `X-GNOME-Autostart-enabled=false`, a menu editor's `NoDisplay=true`), that choice **MUST**
    survive a refresh, and `status` reports such an entry as off. The first `open` from an AppImage
    adds the menu entry unless the person has turned it off before (`.yurios/desktop.json`).
  - **The `yurios` command.** A double-clicked AppImage puts nothing on any terminal's PATH, so
    the first `open` writes `~/.local/bin/yurios`, a `/bin/sh` script that runs the AppImage
    with its arguments. The script carries a `# X-YuriOS-Entry=command` line. The house
    **MUST NOT** overwrite or remove a file without that line, nor a symlink: a symlink there is
    how `install.sh` links a checkout's venv. A command the person removed stays removed
    (`.yurios/desktop.json`). The refresh that re-points the entries re-points the script too.
    Distributions add `~/.local/bin` to the PATH at login, and only if it existed then. A
    `yurios` the PATH does find may be another install's, such as a checkout's, whose commands
    manage a different house. So the hints that the first session needs **MUST** name the
    command as this terminal can run it (`launcher.cli_name`). Those hints are `start`'s
    sign-in and pairing hints, `pair`, `settings`' restart line, `uninstall`'s refusal and the
    chat client's "start it with". The name is `yurios` only when that name runs this
    AppImage, either directly or through the script; otherwise it is the script's full path,
    else the AppImage. The first `open` prints the same to a terminal, if it has one. It
    **MUST NOT** raise a notification for it: a double-click that opens her has nothing to
    report about a terminal nobody has opened.
  - **Uninstalling.** `yurios uninstall` from a packaged program stops her and removes the two
    entries and the `yurios` command. It **MUST NOT** delete the installation; it says where
    that is. It **MUST** also forget the launch choices (`.yurios/desktop.json`, which survives
    in the kept installation), so the next launch is a first launch again. The choices record
    what the person decided, and uninstall isn't the person taking an entry away. Kept, they
    told a reinstall that the command and the menu entry had both been removed, and it wrote
    neither.
  - **Its icon.** The AppImage's icon (`.DirIcon`) and its menu entry's is Yuri's shipped
    portrait (`characters/assets/default-portrait.png`), framed as an app icon
    (`launcher.app_icon`): her face and both ears on a rounded tile, inset as the desktop's own
    icons are, with a hairline of light on its edge and a soft shadow under it. A plain square
    crop of the portrait read as a photo dropped on the dock. The tray keeps its ◇ (§18.4.7),
    which shows how she is rather than who. A program shipped without the portrait uses the ◇.
    The menu entry **MUST** name its icon by path, not by theme name: a shell that looked the
    name up while the file was missing (between an uninstall and a reinstall) kept it as
    missing and drew a gear. The entry carries `StartupWMClass=yurios`, which claims her
    window (§6.5) for it in the dock.
  - **Its file.** A file manager draws an executable with a stock gear. Nothing reads the icon
    inside an AppImage, and GNOME Files 50 ignores a custom-icon tag. File managers do draw a
    file's cached thumbnail, so every launch **MUST** make sure the AppImage has current ones
    (`launcher.write_thumbnails`). A thumbnail is her face edge to edge and opaque, because
    Files frames and rounds thumbnails itself and draws a checkerboard behind transparent
    pixels. These follow the freedesktop thumbnail spec, the same way
    `appimaged` gives AppImages their icons: one PNG per cache size, named for the MD5 of the
    file's URI, carrying that URI and the file's mtime. A move or a newer download voids them,
    and the next launch writes new ones. Uninstall removes them.
  - **Its notifications.** A notification the program raises about itself (a launch that
    fails, the tray's) **MUST** show the app icon, named by path (`launcher.notify_icon`, a copy
    kept in `$XDG_CACHE_HOME/yurios/` and redrawn when the program is newer). It **MUST NOT**
    carry the freedesktop `desktop-entry` hint: GNOME 50 shows no banner at all for a
    notification with it. The tray sends the path as the `image-path` hint, the way libnotify
    sends a file icon, so GNOME draws it as the picture beside the text and not only in the
    small header. The tray can't import the launcher, which imports the tray, so the host hands
    the tray the path.
- §45.7 **Help pages.** The house serves the `docs/` folder that shipped with the running
  program at `/help/`, rendered to HTML (`world/host/help.py`). These are the pages of the
  version she runs, and they read with no network, so an install with no checkout can still
  read its own commands. The tray's Help row and the switchboard's Help button open them.
  - A link between two docs pages **MUST** become a link between two help pages, keeping its
    heading anchor. Anchors are written the way GitHub writes them, so a link that works in the
    repository works here. A link that leaves `docs/` stays text: a packaged program doesn't
    carry what it names.
  - A page **MUST** escape raw HTML in its source, and a response **MUST** carry a policy that
    runs no script.
  - A name that isn't one page or one picture under `docs/` is `404`. A program shipped without
    `docs/` says where the pages live.
  - Two pages are about the program itself and live beside it, not in `docs/`:
    `/help/changelog` (`CHANGELOG.md`) and `/help/licenses` (the build's
    `THIRD_PARTY_LICENSES.md`, §45.6; a checkout has none, so `THIRD_PARTY_NOTICES.md` and then
    `LICENSE` stand in). A docs link to either file **MUST** become a link to its page. A page is
    rendered on a worker thread, since the license list runs to a megabyte and the event loop
    carries every character's rooms.
- §45.8 **Updates and rollback.** A packaged program updates itself only when the person asks:
  `yurios update` (check, `install`, `status`, `rollback`, `snapshots`) or House settings' Program
  panel. Nothing checks on a timer or in the background. A source checkout updates with git, and
  says so. (`yurios/update.py`, `update_cli.py`, `world/host/updates.py`, `datalayout.py`.)
  - **The release.** Each release publishes, beside its files, `yurios-release.json` and its
    signature `yurios-release.json.sig`, on GitHub Releases. The program reads them from
    `releases/latest/download/` (`YURIOS_UPDATE_FEED` overrides that, for tests). The manifest
    names the version, the date, the release notes (that version's `CHANGELOG.md` section), the
    data layout it writes, and, per build target (the build file's `target`), the file's
    versioned name, https URL, size and SHA-256. There are no OS code-signing certificates, so the
    program **MUST** believe a manifest only when it carries a valid Ed25519 signature by a key in
    `yurios/release_keys.py`. The private keys live on the maintainer's machine, never in the
    repository (`scripts/release.py keygen`, `manifest`, `verify`). A key is replaced by
    shipping the new one in a release signed by the old. Only a version newer than the running
    one is offered.
  - **The download** goes to `.yurios/updates/downloads/`, resumes a part an earlier try left,
    and **MUST** be kept only when its size and SHA-256 match the manifest; otherwise it is
    deleted and nothing changes. Before downloading, the program **MUST** check there's room for
    the download, a snapshot of her data and a margin. The download sends no app name.
  - **Applying** runs in a process of its own (`yurios update install`; the switchboard starts it
    detached), because it stops the house. It holds `.yurios/updates/lock` and writes each phase
    to `.yurios/updates/state.json` before it starts, along with its pid:
    1. The new program **MUST** answer `--version` with the manifest's version before anything
       is touched.
    2. Stop the house, noting whether it was running.
    3. Snapshot her data into `.yurios/updates/snapshots/` (a tar of the installation without
       `models/`, the fetched `live2d/`, the updates folder, logs and runtime locks). Snapshots
       **MUST NOT** be deleted automatically.
    4. Swap: the new file is placed beside the old under its own versioned name, by a copy into
       a hidden part file and an atomic rename. Only then is the old one moved to
       `.yurios/updates/programs/`. So at every moment one whole program is where the entries
       can find it. The program kept from the update before waits in `.yurios/updates/retiring/`
       and is deleted only once the new one has started. An update that fails **MUST NOT** cost
       the rollback the last one left.
    5. Start the new program. Its launch re-points the menu and login entries and the `yurios`
       command at itself (§45.6), and its server runs the data-layout steps. If it was stopped
       before, it is stopped again once it has started.

    If the new program doesn't start, the update **MUST** be undone. Stop it. Restore the
    snapshot if the data layout moved on, setting aside (not deleting) what it replaces. Move
    the old program back, delete the new one, and start the old one if she was running. The
    outcome is a notification and `yurios update status`.
  - **Cut off part-way.** A launch that finds an unfinished state while no update holds the lock
    **MUST** finish or undo it (`update.recover`). Before the swap, nothing changed: it
    discards a half-written snapshot. During the swap, the new program finishes it if that's
    what is running; the old program undoes it. Either way one whole program remains.
    `yurios update install` holds the update lock from its first state written to its last, so
    a second install changes nothing.
  - **Data layouts.** `.yurios/data-layout.json` records the installation's data layout. No
    record means layout 1, which is 0.2.0's. A program knows the newest layout it reads
    (`datalayout.LAYOUT`) and the steps from each layout to the next (`datalayout.STEPS`, step
    *n* takes *n − 1* to *n*). Before building the house, a server **MUST** run the pending steps
    in order. Each step **MUST** be idempotent, recorded as in progress before it runs and as
    applied after, with atomic writes, so a step cut off runs again from the start. A server
    that finds a layout newer than it reads **MUST** refuse to start and say how to get back.
    It exits `REFUSE_EXIT` (78), which the supervisor records and does not restart.
  - **Rollback** (`yurios update rollback`) puts the previous program back and keeps the
    current one in its place, so the person can go forward again. If the data layout is newer
    than the previous program reads, it **MUST** refuse unless asked to restore the snapshot
    too (`--restore-data`), and say that this undoes what she did since. What the snapshot
    replaces is set aside under `.yurios/updates/set-aside/`, never deleted.
  - **The Program panel** (House settings → Overview) shows the version and commit, links to
    `/help/changelog` and `/help/licenses`, checks (`POST /api/house/update/check`), installs
    (`POST /api/house/update/install`, after a second press), rolls back
    (`POST /api/house/update/rollback`) and follows `state.json` through
    `GET /api/house/update/events`. An EventSource reconnects by itself while the house
    restarts. Owner-or-loopback, like the rest of House settings.
- §45.9 **Windows.** The Windows build is a folder program installed per user, with no
  administrator rights and no WSL.
  - **Process control** goes through `yurios/proc.py`, so a lifecycle rule means the same thing on
    every system. The runtime and update locks are `flock` on POSIX. On Windows they are a
    byte-range lock on one byte far past the pid, since a Windows lock is mandatory and one over
    the pid would make it unreadable. Whether a pid is alive **MUST** be asked without signalling
    it: on Windows `os.kill(pid, 0)` is `TerminateProcess`. A stop is SIGTERM on POSIX. On Windows
    every house process (the supervisor, the server) listens on a named event,
    `Local\YuriOS-stop-<pid>`, and raises SIGTERM in itself when it is set, so the same handlers
    run: uvicorn's graceful shutdown and the supervisor's. `Local\` is the logon session's
    namespace, so only a command run in the same Windows session can ask. A person's own
    commands, the installer and the uninstaller always are; a remote shell (SSH) is not.
    `Popen.terminate()` is
    `TerminateProcess` there, so the supervisor **MUST** ask, not terminate. It asks again until
    a child still starting can hear it, and kills only past the usual timeout. A detached
    supervisor gets its own process group and a console with no window. It runs on `python.exe`
    even when the launch ran `pythonw.exe`, so git, Node and her tool server share that hidden
    console rather than each flashing up a window of their own (`launcher.console_python`).
  - **The build file** (§45.2) may carry `path`, folders relative to the program folder that a
    packaged program puts first on `PATH`, and `env`, variables it sets when they are unset
    (`firstrun.environment`). A package with no launcher script brings its own tools this way.
  - **Her folders** inherit their access list from `%APPDATA%`, which is already the user's
    alone. They **MUST NOT** be made with mode `0o700` (`paths.PRIVATE_DIR_MODE`). Python makes
    that an access list of SYSTEM, Administrators and the folder's owner. A folder first made
    from an elevated terminal is owned by the Administrators group, so the person's own
    unelevated session, including the Start menu entry, would be refused its `.env`.
  - **The program** is built on Windows by `packaging/windows/build.py` (run by `build.ps1`, or
    over SSH by `build.sh`) from `git archive HEAD`. Every download it makes is pinned by
    SHA-256, and the pins it shares with the AppImage (torch, the spaCy model, the llama.cpp
    index) are read from the AppImage's Dockerfile. One version is one folder, `app-<version>`:
    `python\` (a relocatable CPython 3.12 with every dependency installed into it, like the
    AppImage's), `program\` (the program folder, with the built frontends and engine), `git\`
    (MinGit) and `node\` (Node ≥22.18). The interpreter carries a `python3XY._pth`, so it
    **MUST NOT** import from the working directory, `PYTHONPATH`, `PYTHONHOME` or the user's
    site-packages, whoever starts it. The build file's `path` puts `git\cmd` and `node\` first on
    `PATH`. Its `env` sets `GIT_CONFIG_NOSYSTEM` (MinGit's system config turns on
    `core.autocrlf` and reaches into a Git for Windows install's), `PYTHONUTF8` (a
    Windows Python otherwise writes logs and pipes in the ANSI code page) and
    `HF_HUB_DISABLE_SYMLINKS_WARNING`. Windows makes no symbolic links without Developer Mode, so
    the model cache copies files instead, which needs no warning. The Microsoft C++
    runtime that torch and llama.cpp need sits beside `python.exe`: an app-local copy taken out of
    Microsoft's redistributable, each DLL checked for Microsoft's signature. So nothing is
    installed system-wide and no administrator is asked. llama.cpp comes in both builds, as in
    the AppImage (§45.6): the CPU wheel in the interpreter, and the same version's Windows
    Vulkan wheel in `llama-vulkan\` beside it, checked against a hash `build.py` carries
    (`LLAMA_VULKAN_WIN_SHA256`; a pin moves only with it, as with `install.sh`'s), which the
    build file's `llama_gpu` names. The CPU build **MUST** run on any processor with AVX2. The
    published Windows CPU wheel doesn't: its `ggml-cpu.dll` is compiled for AVX-512, so the build
    puts the Vulkan wheel's in its place (`build.portable_cpu`), and the smoke test **MUST** call
    llama.cpp, not only import it, and read which instructions it was compiled for. Each start
    chooses the same way, with `nvidia-smi` for the
    card. The Vulkan build needs only `vulkan-1.dll`, which every GPU driver installs; where it
    is missing the probe **MUST** say so by name, since Windows names only the DLL it was
    opening. Windows holds a crashed process for its error reporting, for minutes if a window
    waits for a click, so the supervisor and the probe **MUST** switch that off for themselves
    and what they start (`proc.quiet_crashes`): a crash ends at once and is called a crash. The wheel's own copies of the DLLs for C programs, its headers and its link
    libraries are left out. The window is pywebview over Microsoft's WebView2 runtime, with
    no Qt. Windows 11 ships that runtime; a Windows 10 computer may not have it, and the
    installer neither carries nor installs it. Each time a window is wanted, YuriOS **MUST**
    look for it where Microsoft documents (`winsetup.webview2`). Without it her desktop window
    is unavailable, for a reason that names the runtime (§6.5), startup uses the message box
    below, and everything in the browser works. The license list is
    written as for the AppImage (§45.6), with the C++ runtime, MinGit, Node and Inno Setup as
    components. Modules are compiled ahead of time with unchecked hashes, because an update's
    unpacked files carry new timestamps. What only a compiler reads is left out
    (`prune_build_only`): the interpreter's `include\` and `libs\`, torch's C++ headers, and
    every other C/C++ header and link library (`.lib`, `.a`). Nothing YuriOS runs reads them, and
    they are about 10,000 files Windows Defender would scan on every install and update.
  - **The engine's links.** npm links the engine's own packages into `engine\node_modules`, and
    Node runs their TypeScript only where they really live, never from a real folder in
    `node_modules`. Setup and the update archive can't hold a junction: each packs a copy of what
    it points at. So the package **MUST NOT** contain a link. The build removes them and lists them
    in the build file's `links`, `{link: folder}`, both relative to the program folder
    (`build.take_links`). The house makes them again when it starts (`winsetup.link_program`),
    replacing a copy found in a link's place. It **MUST** make them only in `engine\node_modules`,
    only to folders of the engine beside it, and **MUST** refuse any other entry, a Windows drive
    or share path included: what stands in a link's place is deleted. An install, an update and a rollback need no step of
    their own. The build's smoke test **MUST** start a World on links made that way
    (`smoke_world.py`), and the build **MUST** stop if any link is left to pack.
  - **The installer** (`packaging/windows/yurios.iss`, Inno Setup) is per user and needs no
    administrator. It installs under `%LOCALAPPDATA%\Programs\YuriOS`: the version's folder,
    `current` (a junction to the version in use), `bin\yurios.cmd` (put on the user's `PATH`),
    the icon and the uninstaller. Everything that starts her from outside **MUST** go through
    `current`, so a re-pointed link switches every one of them: the Start menu entry
    (`pythonw.exe -m yurios open`, carrying the app id `YuriOS.YuriOS`, which the server
    takes too, so her notifications are YuriOS's and not Python's), the login entry and the
    command. Setup and the uninstaller themselves **MUST NOT** run anything through `current`.
    Inno Setup runs them under RedirectionGuard, which refuses a junction made without
    administrator rights. So the commands the installer runs name the version folder it has just
    installed, and its stops use an installed version folder's own interpreter, found by name
    (any version can stop her). What Setup starts inherits the guard, so the program recognises
    `current` by the link itself, without following it (`winsetup.install_dir`). "Open YuriOS
    now" goes through Explorer and the Start menu entry, so her long-running house isn't Setup's
    child. It stops her before it writes anything. It offers to start her at sign-in, which is
    `yurios autostart on` and **MUST** be off unless chosen. Run again to repair or update, it
    **MUST** show the login entry as it is now, not the answer an earlier Setup was given, and
    change it only if the person changes the box. An entry switched off in Windows, or one that
    isn't YuriOS's, gets no box and is left alone. The uninstaller stops her, removes every version folder (including
    ones an update added), the link, the command's `PATH` entry and the login entry. Her data
    (`%APPDATA%\YuriOS`) **MUST** stay unless the person says yes to a question that defaults to
    no; a silent uninstall never deletes it. The installer is unsigned:
    SmartScreen warns on its first run, and the download page says so.
  - **Entries.** `yurios autostart on|off` writes or removes `YuriOS` under the user's
    `Run` key, which runs `start` through `current` and opens nothing (`winsetup.py`). It
    **MUST NOT** overwrite or remove a value it didn't write (one that doesn't run
    `-m yurios start`). An entry switched off in Settings → Apps → Startup (or Task Manager) is
    off: `status` says so, and `on` leaves that choice alone. The Start menu entry is the
    installer's, so `yurios desktop` reports it and points there. `yurios uninstall` opens the
    installer's uninstaller and exits, since it can't delete the program it runs from. A
    launch that fails without the §45.6 window says why in a message box, which closes
    by itself after two minutes.
  - **The tray** is the same `TrayModel` in the notification area (`tray_windows.py`, through
    pystray). The icon runs its own message loop on a thread of its own. Each click is handed
    to the house's event loop, where every tray action runs, and a click on the icon opens the
    switchboard. Its notifications are the icon's own, and her reach-outs use them too (§18.4.4).
    pystray raises on text longer than Windows holds, so a title and a text are cut to fit.
  - **Updates** (§45.8) download `YuriOS-<version>-windows-x64.zip`, which holds one folder,
    `app-<version>`. A running program's folder can't be moved on Windows, so nothing moves
    (`update.FolderApply`). The zip is unpacked beside the old version (whole, through a part
    folder, and only if every name is inside that one folder) and tried there. The swap is
    re-pointing `current`. The old folder stays where it is and is the rollback. Version
    folders older than the two are deleted once the new one has started. A failed start points
    `current` back and deletes the new folder. Recovery after a cut-off apply
    (`update._recover_folders`) leaves `current` pointing at one whole version, the new one only
    if that is what came back up. Rollback re-points `current` at the version the last update
    came from, else the newest other, and keeps both folders.
- §45.10 **macOS.** The macOS build is one app for Apple Silicon, `YuriOS.app`, which the person
  drags from its disk image into Applications. There is no installer and no administrator.
  - **The app** is built on an Apple Silicon Mac by `packaging/macos/build.py` (run by
    `build.sh`, on the Mac or over SSH from another machine) from `git archive HEAD`. Every
    download is pinned by SHA-256, the pins it shares with the AppImage are read from the
    AppImage's Dockerfile, and the helpers it shares with the Windows build are that build's
    own. `Contents/Resources` holds `python/` (a relocatable CPython 3.12 with every dependency
    installed into it, like the AppImage's; it finds the program through a `.pth` file),
    `program/`, `git/` (built from its pinned source, relocatable, with no remote helpers, like
    the AppImage's git), `node/` and the icon. macOS's own `git` is a stub that asks to install
    Xcode's tools, so the app **MUST** carry its own. The build file's `path` puts `git/bin`
    and `node/bin` first on `PATH`.
  - **The entry point**, `Contents/MacOS/YuriOS`, is a compiled program rather than a script,
    so its signature lives in the file. It runs the bundle's `python3 -m yurios` with its
    arguments, or `open` with none, and exports `PYTHONSAFEPATH`, `PYTHONNOUSERSITE` and
    `PYTHONDONTWRITEBYTECODE` (unsetting `PYTHONHOME` and `PYTHONPATH`), so every Python the
    house starts inherits them. Modules are compiled ahead of time with unchecked hashes.
    Nothing at runtime **MAY** write inside the bundle: a changed file breaks its seal, and a
    quarantined app whose seal is broken is "damaged", with no way to open it.
  - **llama.cpp** is the pinned version's Metal build, checked against a hash `build.py`
    carries (`LLAMA_METAL_MAC_SHA256`; a pin moves only with it, as with the Windows build's).
    Every Apple Silicon Mac has Metal, so there is one build and no probe: the build file names
    no `llama_gpu`. torch is PyPI's macOS build, which has no CUDA in it. The window is
    pywebview over macOS's own WebKit, with no Qt.
  - **Signing.** There is no Apple certificate. The app carries an ad-hoc signature over the
    whole bundle, because Apple Silicon runs no code without one. So Gatekeeper refuses the
    first open of a downloaded copy until the person allows it, once, under System Settings →
    Privacy & Security → Open Anyway. The download page says so. `LSMinimumSystemVersion` is
    the newest `minos` of any library inside, and git is built for that same version.
  - **Where it runs from.** `open` and `start` **MUST** refuse, saying why, to run from a
    read-only volume (the disk image) or from App Translocation's copy (an app opened where it
    was downloaded). Either one vanishes, and her house would go with it. Commands **MUST NOT**
    point an entry at either copy, even when refreshing an existing entry.
    Launch, restart and enabling start at login **MUST** refuse before preparing the data
    folder or stopping a running house.
  - **Launching** is the AppImage's `yurios open` (§45.6), through the entry point
    (`launcher.launch_path`): the detached supervisor is started through it too. The app is
    `LSUIElement`, so it opens the house in the browser and takes no place in the Dock. A
    launch that fails without the §45.6 window says why in a dialog showing her icon,
    which closes by itself after two minutes. The update's outcome is said the same way.
    The Info.plist carries the line macOS
    shows when she first asks for the microphone.
  - **Entries.** The app is its own menu entry: Launchpad and Spotlight find it, and
    `yurios desktop` points there. `yurios autostart on|off` writes or removes a LaunchAgent,
    `~/Library/LaunchAgents/io.github.yuri-os.yurios.plist` (the bundle identifier is its
    label). It runs the entry point's `start` at login, opens nothing, and sets
    `AbandonProcessGroup` so launchd leaves the supervisor running. It **MUST NOT** overwrite
    or remove a plist that isn't its own (one with that label that runs an app's `start`). An
    agent switched off under System Settings → General → Login Items is off: launchd reports
    its label as disabled, `status` says so, and `on` leaves that choice alone. Every launch
    re-points the agent at the app's current path, changing only the program it runs. The
    `yurios` command is `~/.local/bin/yurios`, as for the AppImage. macOS puts that folder on
    no one's `PATH`, so the hints name the command by its path (`launcher.cli_name`), and
    nothing edits the person's shell files.
  - **Its icon** is her app icon (`launcher.app_icon`) on Apple's grid (an 824-point tile on
    a 1024-point canvas), as an `.icns` at every size.
  - **Uninstalling.** `yurios uninstall` stops her, removes the LaunchAgent and the `yurios`
    command, forgets the launch choices (§45.6) and says where her data stays. Moving the app
    to the Bin is the person's step, since a running program can't do it for itself.
  - **Updates** (§45.8) download `YuriOS-<version>-macos-arm64.tar.gz`, which holds
    `YuriOS.app`. Launchpad, the Dock, the login item and the command all know the app by its
    path, so the new app takes that same path (`update.BundleApply`). It is unpacked beside
    the old one as `.YuriOS-<version>.app` (whole, through a part folder, only if every member
    is inside the app, and with its links kept inside it) and tried there. The swap exchanges
    the two paths in one atomic rename (`renamex_np` with `RENAME_SWAP`), and the old app is
    then kept as `.yurios/updates/programs/YuriOS-<version>-macos-arm64.app`. What the house
    downloads carries no quarantine, so Gatekeeper asks only once. Recovery after a cut-off
    apply (`update._recover_bundle`) leaves one whole app at the path, the new one only if
    that is what came back up. Rollback exchanges the kept app back the same way, and keeps
    the current one in its place.
  - **Not yet on macOS:** the tray. The boot panel says so.
