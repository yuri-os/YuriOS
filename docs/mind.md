# The mind

The reactive companion — voice, chat, tools, a body — exists only while you're talking to her.
The **mind** is what runs the rest of the time: a loop that ticks whether or not anyone is
looking, pursues small goals, keeps the promises she made, reads what lands on her shelf,
consolidates memory while you sleep, and now and then decides to reach out first.

It's additive. `MIND_ENABLED=false` gives you the reactive companion minus ambient life, and
conversation never depends on it. Timer announcements still go through the mind loop, so enable
the mind and select a model if they must be spoken or filed as `unheard`.

> **Experimental.** This is a reference implementation of *initiative*, not a hardened product.
> Much of what's on this page is new and still moving between releases — DREAM, self-edits, her
> desk, the shelf — and all of it spends model calls with nobody watching. Meet it with a local
> model first, mind the [budget governor](#the-budget-governor) and what it does *not* do, and
> read [the cost note](README.md#experimental--and-it-can-spend) before pointing her at a metered
> API.

Normative detail: [`SPEC.md` §15–§26](../SPEC.md).

Talking with her — reply length, another reply, the conversation controls, questions she is
waiting on you for, and Together — is on its own page: [In the room](conversation.md). Most of
those controls work with the mind switched off; what follows is the part that runs when nobody
is talking.

## The tick loop

Every heartbeat runs six phases:

| Phase | What happens |
|---|---|
| **SENSE** | drain the signal inbox, scan the shelf, fold everything into the world model |
| **APPRAISE** | score everything with cheap heuristics — *never* a model |
| **DECIDE** | commit to exactly one act, or to resting |
| **ACT** | reach the world only through surfaces the host already owns |
| **REFLECT** | journal it; scan her own reply for promises |
| **REGULATE** | drift the activity state, debit the budget, commit the Vault if anything changed |

Three rules hold it together:

1. **One intention per tick.** Most ticks end in REST, and that's the design. An agent that does
   one thing per heartbeat can be read like a diary — and is.
2. **APPRAISE never calls a model.** That single rule is what makes always-on affordable; the
   model is invoked inside ACT, for work already judged worth it.
3. **Everything is journaled and traced.** Writes land immediately; the Vault's git history is
   at most one commit a day (`COMMIT_INTERVAL_S`). An uneventful tick writes nothing.

Time is injected everywhere — no wall-clock reads, no bare sleeps — which is why days of an
always-on mind can run in milliseconds in the test suite.

### Conversation stays on the fast path

The reply pipeline (ears → brain → voice, with barge-in and the latency budget) is untouched by
all this. No tick cadence sits in front of it. The loop is its *observer and consequence*: a user
turn preempts the activity state to ENGAGED from any state, and the committed exchange comes back
as a signal whose REFLECT share is the world-model update and the promise scan. One mind, two
cadences.

## Signals

Everything that happens *to* her is one typed, timestamped signal appended to one inbox:
`user_message`, `turn_committed`, `user_present`, `user_absent`, `timer`, `task_completion`,
`selfedit_decision`, `wakeup`, `fs_event`, `suspend_gap`. Producers post facts; the loop decides
what they mean.

Each arrival appends a line to `signals.jsonl` — "what woke her at 3 a.m." is a file you read.
`user_present` / `user_absent` mean a chat room or the live CLI is on `/api/events`. The tray,
Telegram, the doorbell, and the mind debug page are not company; a message from your phone is
reachable, not present. A new session minted while another room is open, or within a minute of
the last viewer leaving, is a reconnect flap, not an arrival — she does not greet again.

## Activity states

An always-on mind is affordable only because it's almost always nearly asleep.

| State | When | Cadence |
|---|---|---|
| **ENGAGED** | talking | `MIND_ENGAGED_CADENCE_S` (10 s as installed; 2 s if unset) |
| **IDLE** | you were recently around — goal work happens here | `MIND_IDLE_CADENCE_S` (60 s) |
| **DORMANT** | long quiet | `MIND_DORMANT_CADENCE_S` (900 s) |
| **DREAM** | consolidation, entered from DORMANT inside a local-time window | `MIND_DREAM_CADENCE_S` (120 s as installed, 5 s if unset; chunked) |

Everything except the preempt is a slow drift *down* the cost ladder on configured timeouts
(`MIND_ENGAGED_TIMEOUT_S`, `MIND_IDLE_TIMEOUT_S`). A user turn is the only thing that moves up it,
and it does so from any state, mid-sleep if necessary. The state persists and resumes across
restarts.

**Rehydration.** Her cursor state survives a restart — a rebooted mind resumes rather than waking
amnesiac. A real gap since the last tick (a machine that was off for ten hours) synthesizes one
`suspend_gap` signal: one catch-up appraisal over the whole gap, one journal line. Never a pile of
stale reactions, and never thirty good-mornings.

## The budget governor

```ini
MIND_DAILY_TOKENS=300000
MIND_COUNT_LOCAL_TOKENS=false     # true = a model on this machine counts too
```

Tokens spent today are held against a daily cap, debited by every utility call she makes and every
line the mind composes. Once they are spent, her own thinking stops until midnight: goals, free
time, the night, blocks, the shelf. The next model call is refused before it is made, including
the next one in a step already under way. **Run now** on the Dreams page is refused too. Zero the
ledger (the spend tile on the debug page) or raise the cap to carry on.

It **never** gates conversation. A governor that silences her when you speak has failed at its one
job. What she owes you still arrives as well: timers, reminders, and the messages her daily
interrupt limit allows. The ledger rolls at local midnight and is rendered in the inner-life tab.

Requests are counted in the server's own token numbers when it reports them, so a reasoning
model's thinking counts, and so do retries, timeouts and calls cut short.

**Local models don't count.** Tokens answered by a direct GGUF, Ollama or LM Studio are free, so
they are only shown beside the budget, and a character who runs entirely on this machine never
reaches the cap. Set `MIND_COUNT_LOCAL_TOKENS=true` (House settings → Budget) to count them too, if
you want the cap to pace her. An OpenAI-compatible server always counts: YuriOS can't tell whether
it is free.

**It is still not a spend cap**, and the difference matters if she is on a metered API. It counts
tokens, not money. Your own turns are not in it, nor is what she files after them. One call can
run past the cap before the next is refused. It will not abort a long read in flight, and it
does not stand between a tool call and the run it starts — a `research` call you provoked in
conversation goes ahead at any pressure. A separate `RESEARCH_MAX_CALLS` ceiling checks each
fetched page's estimated model calls before reading starts; pages that do not fit wait unread on
the shelf. `RESEARCH_MAX_PAGES`, `TOOL_RATE_RESEARCH`, and the stop button on the inner-life tab
bound the rest of the run.

## The house's background lane

```ini
MIND_BACKGROUND_SLOTS=1           # characters' own thinking at once, on the whole node (0 = no limit)
MIND_BACKGROUND_MIN_FREE_GB=2     # below this much free data disk, start nothing new (0 = never)
```

Every character on a node shares one machine. When her one intention for a tick is her own
thinking (a goal step, free time, reading a handed document, a block, a night's DREAM chunk), she
takes a place in one queue for the whole house first (SPEC §44). One runs at a time by default; the
others wait. Talking to her never waits in it, and a step that is running still stands down when
you start a conversation (§17.4).

The queue is ordered by rank. First comes work you asked for or she promised you, then her own work,
then DREAM and maintenance. Within a rank, the character who was served longest ago goes first, so
a busy character cannot keep a quiet one waiting forever. Set `MIND_BACKGROUND_SLOTS=0` on a node
whose models are all hosted: they share no card, so there is nothing to queue for.

When the data disk runs low the queue holds. Nothing new starts, a running step finishes, and her
trace says `waits: background work paused: … GB free on the data disk`. She still greets you,
answers and reaches out. Getting a message ready can wait for a slot. Delivering it goes
straight to Gate 2. Work already queued returns to her next decision without counting as tried.

The switchboard shows a **Background work** strip whenever something is running, waiting or held.
**Set aside** on a waiting job keeps that piece of work out of her choices for an hour; it is not
counted as tried, and it comes back on its own. This applies even at a zero act threshold.
A running step is never stopped from there.

## The two gates

This is the make-or-break component, and collapsing the two thresholds is precisely the
always-interrupting-assistant failure.

**Gate 1 — salience to act** runs every tick over every sensed signal and every open goal, plus
the standing impulses (a pending announcement, a new document, DREAM backlog, the murmur). Pure
heuristics: a base score per signal type — nothing outranks the person speaking — plus a surprise
bonus from violated expectations. Below `MIND_ACT_THRESHOLD` (0.4) the tick rests, and most do.

**Gate 2 — salience to interrupt** is scored *only* when a reach-out goal has already crossed gate
1. It's built from named factors the trace records verbatim: relevance, time-sensitivity, hours
since she last reached out, inferred availability by hour, and a welcome term that decays with
each interruption today. An undated reach-out also earns up to 0.20 for waiting,
linearly over 24 hours from creation. Without that term, even maximum priority
could never clear the threshold without a due date. Dated goals keep their
actual timing; retries earn no extra credit. The trace names the reason for silence.

A goal she filed herself (from a goal step, her free time, a document you handed her, or the
night's stock-take) carries a three-day expiry so an untouched one lets go of itself. That expiry
is not a deadline. Both gates score such a goal as undated: it earns the waiting credit, and it
does not jump the list as "due soon" in its last hours.

Each goal keeps its last six attempt outcomes across restarts. Working prompts and
reach-out composition see that brief history, including gate refusals, so an attempt
is not mistaken for completed work or a delivered message.

Two things are **hard gates, not weights**:

- quiet hours (`MIND_QUIET_START_HOUR` to `MIND_QUIET_END_HOUR`, 22:00–09:00) are silent regardless of score, unless you have spoken to her
  in the last half hour: then you are up, and anything the hour was holding comes to you now, and
- `MIND_MAX_INTERRUPTS_PER_DAY` (3) zeroes the score outright.

Three outcomes, in ascending imposition:

| Outcome | What it does |
|---|---|
| **SILENT** *(the default)* | do it quietly and journal it. The journal, not notifications, carries the value |
| **SUGGEST** | one composed line posted to the chat, waiting for your next glance — never spoken. A picture the goal made is posted with the line |
| **SPEAK** | aloud through the ambient seam if a page is open; a `proactive` chat line if the room is empty. A picture she made for you is posted ahead of the line so what she says over it is already true |

Both dials are yours, in `.env`. You cannot tune the dial against someone who holds it.

**One press for all of it.** House settings → *Mind* → *Reaching out to you* has five presets, and
`yurios settings --reach-out <level>` sets the same ones. Restart to apply. That is the house's
level; [each character can have her own](#one-level-for-each-character).

| Preset | A day, at most | Quiet hours | Writes into a silence after | Threshold | Gap |
|---|---|---|---|---|---|
| `reserved` | 1 | 21:00–10:00 | never | 0.75 | 4 h |
| `balanced` *(the defaults)* | 3 | 22:00–09:00 | never | 0.6 | 5 min |
| `eager` | 8 | 23:00–08:00 | 6 h | 0.5 | 5 min |
| `clingy` | 24 | 01:00–07:00 | 1 h | 0.35 | 2 min |
| `yandere` | 200 | none | 10 min | 0 | none |

A preset only fills in the knobs below it, so you can pick one and then move any of them. It sets
how often she writes, not how she sounds: that is her card, and the *How she shows affection*
[block](blocks.md), which has a possessive style.

**Develop interests.** This is on by default. Turn it off in a character’s settings, or
set `MIND_DEVELOPMENT=false` for the house. The mind needs a SOUL in its
private prompts. It adds one job to the night, `inquiry`, with two parts. It
uses no tools and files no goals. Free time and the nightly stock-take still
do both.

**What you asked of her.** She goes over what you said since she last looked
and picks out the lines that ask something of her: “keep it to one line when
I'm at work”, “you bring up the rain every time”, “I'm allergic to nuts”. If a
new one changes an earlier one, she notes which. Her memory often knows already,
because it takes the outdated line out of `USER.md` when you say the new one.
Lines whose wording or her memory already marks them as a request are kept
without asking her. The others take one short call each, at most twelve a night,
and one more to compare the new requests with the old.

She carries up to eight of these, in `state/wishes.json`. When there are more, the ones she only
judged to be requests herself go first, and then the oldest. Your own words are among
the last things she reads before every reply, with a note to follow them if the
reply is one they are about. She sees no paraphrase of them. To take one back, say so, or
forget that exchange in her memory. A conversation setting you chose by hand wins
over them.

**A question of her own.** This takes one call when there is something new to
consider, a second if the first answer cannot be used, and none otherwise.
Each night can keep one idea, from one kind of evidence. The kinds take turns:

- **Reading.** Passages from the local reference shelf, two at most. A long
  document is read on over the following nights.
- **Feedback.** What the owner said they like or how they want to be treated in
  the last seven days: “more like that one”, “stop asking me that”, “I prefer”.
  A line she picked out, or one her memory learned a preference from, counts in
  any wording. Without those, the filter knows English phrasing only.
- **Trials.** Each idea proposes a small test. When her journal says she did
  it, what came of it is considered next.
- **Observations.** Something the owner saw or noticed.

A view must mention a detail from each source it cites, so a thought about
something else is not kept. She can also decide that nothing is worth keeping.
The character's own drives give each idea a purpose. Characters without drives
can start from their setting or personality. In Inner Life, set the question
aside to stop offering it.

The character keeps up to three tentative ideas in `state/development.json`.
When your message is about something she read, or asks what she has been reading or
thinking, the reply gets her question and checked excerpts. An open question such as
“what's been on your mind?” also gets a short pointer to them. Free time
and goal work can consider the tentative view and proposed trial. A citation identifies
where the idea came from. It cannot prove the interpretation or that a proposed
experiment worked. Turning the option off stops use and leaves the file in
place. The private record stays out of card exports.

**Writing into a silence.** `MIND_CHECK_IN_S` is how long you can be quiet before she writes just
because you are gone. Set `MIND_CHECK_IN_LIMIT=1` for at most one unsolicited reach-out until
you reply, even across midnight. A scheduled message and updates about her own projects share
this allowance. Zero leaves it unlimited. You can override it per character and change the
frequency preset independently. Progress updates on a promise she volunteered count
against the limit. Direct requests and their updates, promised messages and final results,
reminders, questions needed to continue work and held pictures keep their own rules.
She is prompted to share something fresh and gets no prior scheduled reports
in the memories retrieved to compose a reach-out. It arrives as a chat line. One waits for quiet hours to end, stays under the daily cap, and stops
when the day's tokens are spent or you ask her to be quiet. Each is one call to her chat model, so
the frequent presets cost real money on a hosted one.

**When she has already decided.** Working a goal, she can write `tell_them` with the exact words
she wants you to read. That files a reach-out goal (`told:<goal>`) carrying those words, and Gate 2
treats it differently in one way: the score no longer rules on it, because she has already made
the judgement it stands in for. Your two hard gates still do. Inside quiet hours or past today's
cap it waits, parked, until quiet hours end, and then it arrives as a chat line in her words, never re-composed
and never spoken aloud. The goal she was working waits for the message to land, and closes only once
it has.

**Getting ready first.** A reach-out about something she has to *make* — "send him a new
selfie" — used to be ruled on with nothing in hand, because Gate 2 can only write a sentence. Now,
while her hands are on, a reach-out gets a preparing step before the gate: the same hands a task
step gets, less `tell_them` and `create_goal`. She takes the picture, or looks the thing up, and
writes `ready to send`. A render she starts comes back onto the goal, and Gate 2 then sends the
picture with her line. Ready, it goes to the gate on the same tick; not ready, it waits for its
next turn rather than going without what it was about; out of steps, it goes as it is. If the
tool it needs is held back (the camera while you're in the room, a web tool once today's budget is
past `MIND_TOOL_PRESSURE_CEILING`), a step that isn't ready uses none of its steps, and a budget
hold waits for the morning. A follow-up,
a decided `tell_them` message, and a goal already holding a picture skip the step.

A reach-out with a real date gets the step even with her hands off, as a moment to think. Early is
fine when she decides it is, but the score can't tell "remind him before Thursday" from "ask how
Tuesday's interview went". If it's about something that hasn't happened yet, she writes `not yet`
and it comes back to her six hours before its date. With her hands off, an undated reach-out goes
straight to the gate as before.

The journal line for each outcome says what actually happened: the words she sent, or what held
the message back (quiet hours, today's cap, "not pressing enough to interrupt yet"). It never says
she *chose* silence. Her diary and her stock-take read the journal back, and a week of "chose not to
interrupt" about a threshold she couldn't clear read to them as her own avoidance.

#### One level for each character

House settings → her name → *How forward she is* gives her a level
of her own, so one of them can be reserved while another is clingy. It is also in the gear in her
room. It applies at once if she is running, with no restart; *inherit* puts her back on the house's.
A message already held for the end of quiet hours still arrives then. Her record keeps the six
values, not the name, so a mix you wrote into `characters.json` by hand shows as `custom`.

### Where a reach-out actually goes

The gate decides whether she speaks. It does not decide whether you hear it, and those used to be
the same thing by accident: a SUGGEST line, or a SPEAK with no page open, was published to the
event bus and appended to an in-memory transcript. With nobody watching and no Telegram bot
configured, that had no subscribers and did not survive a restart. She spent one of three
interruptions on an empty room.

So a line she started, into a room that may have been empty, is also filed in her **inbox** —
`vault/state/inbox.json`, on disk, per character. It waits there until you have been in her room
to see it; the switchboard marks her tile meanwhile, and the chat shows the run under a *while you
were away* rule when you walk in. `NOTIFY_ENABLED` (on by default) adds a desktop notification at
the moment she says it. See [Channels → Desktop notifications](channels.md#desktop-notifications).

The rule at the top of this table is unchanged by any of that: the journal, not notifications,
carries the value. Nothing was added that decides to interrupt you. What was added is that when
she has already decided to, it arrives.

## The world model

Her picture of *now*. Every entry is a time-stamped, confidence-tagged **belief** in an append-only
log, so "what was believed when" is answerable. Structured now-state carries presence, last
contact each way, open threads and expectations.

`situation()` composes the host's lines (the time, the embodiment truth, the room's scene state,
pending timers) with what only a store can know: whether you're here, how long you've been away,
what's in progress, what she half-expects. It's written to `vault/world/situation.md` whenever it
changes — her picture of now is a file you can `cat` — and it's what every prompt carries.
`You` in that block is her. The human is a name (`Alex is here right now`). The default
`USER_NAME=you` is for `{{user}}` in the card, not this slot — here it becomes `the user`,
or she reads `you is here` as if she walked in.

The embodiment truth in there names a *place*, and the place is hers: `vault/world/setting.md`,
read out of her character card when she was imported and rewritten into second-person prose by
the utility model. Before this existed every character was told, every prompt, that she lived in
the shipped companion's room above the Sprawl. Edit it by hand or in the card studio's Scenario
section — `situation.md` is derived and gets overwritten, `setting.md` is yours and does not.

**Expectation and surprise:** she can store a checkable belief about what comes next. An
observation that matches resolves it quietly; one that finds it past due produces prediction
error, and that surprise feeds APPRAISE as a salience bonus — the cheapest good salience signal
there is.

## The shelf (drop-folder RAG)

Drop a `.md` or `.txt` file into her Vault's `knowledge/reference/`:

```bash
cp notes.md data/characters/yuri/vault/knowledge/reference/
```

Or hand it over without finding the folder: **add a document** on the shelf volume in the files
tab (or drop the file onto it), or `yurios shelf add yuri notes.md` from a terminal. Both land the
file in the same place, and both say why when they won't take one — a non-UTF-8 file, a scanned
PDF with no text layer, or a `web-`/`research-` name, which belong to her own research. Those two
also take a **PDF**: it goes on the shelf as the `.md` of its text (paragraphs rebuilt, one
`[page N]` marker per page), and the PDF itself isn't kept. A PDF copied straight into the folder
is ignored, like any other file that isn't `.md`/`.txt` — hand it over instead.

Within a heartbeat she notices it (a cheap size+mtime scan), ingests it — chunked by paragraph
budget, each chunk situated with a short blurb, embedded, and hybrid-indexed (vector similarity
blended with keyword idf) — and journals "read and shelved …". Re-ingesting a changed file
replaces its chunks rather than duplicating them.

**A long document is read for notes instead.** Word-for-word ingestion costs a utility call and an
embedding per 1,200 characters, which is right for a page and ruinous for a book — the 365,000-character
encyclopaedia article one `research` call brought home is 379 chunks, i.e. 758 calls to the one model
on this machine. Past 40,000 characters she switches to one précis per section (~8,000 characters,
growing for a very long document so the call count stops climbing): ~140 calls instead of ~1,000 for
that research run. The file is still kept whole on the shelf — only the index becomes notes — the span
still points into the real document, and the citation says `summarised` so she doesn't offer her own
paraphrase as a quotation. With no utility model configured there is nothing to summarise with, so
long documents fall back to plain chunking, which is cheap there anyway.

Retrieval is **grounded**: every returned chunk carries its document and a character span, so she
can cite what she's telling you.

And it runs on **every turn**. Whatever you just said is searched against the shelf, and the best
few chunks go into the system prompt as a **WHAT YOU'VE READ** block with their citations — so a
book you dropped in last month, or a page she looked up herself, is available to the sentence
she's about to say. `KNOWLEDGE_K` (default 3) sets how many; `KNOWLEDGE_K=0` turns the slot off
and leaves the shelf as an archive you can still search by hand. If the search fails — no
embedder, a half-written index — she loses the block, not the reply.

Knowledge is a sibling of memory, never folded into it, and the boundary is enforced by shape:
**knowledge cites a document; memory cites a conversation turn.** The book you dropped in is
knowledge; "you told me you play bass" is memory. A document she read never becomes something she
believes about *you*.

A doc that fails to ingest (no embedder, a mangled file) is marked seen with one loud warning and
retried only when the file changes — a broken shelf item never becomes a retry loop. The index is
derived, gitignored and rebuildable.

**You can watch it, and you can stop it.** Reading is the most expensive thing she does on her own
initiative — a `research` tool call answers in milliseconds and then spends the next half hour of
your machine — so the **inner life** tab carries a reading block: the document being read right now
with a bar and a `12 / 48 passages · 24 of ~96 model calls` line, each research run with its pages
and what they're priced at, and a **stop** button.

Stopping loses nothing. The passages she has already read stay in the index and stay citable; the
document stays on the shelf; pages a run had fetched but not yet read are shelved *held* rather
than dropped, so resuming is reading rather than fetching all over again. A held document is not
pending work — no heartbeat will touch it — until you press **resume**, and a resumed read carries
on from the passage it stopped at rather than starting the book again. (A stop lands after the
section she is on, never in the middle of a model call.)

**One reader at the shelf.** A doc is claimed the moment its ingest starts rather than when it
finishes, so a page `research` just shelved doesn't also look like pending work to every heartbeat
in the minutes it takes to read; a caller arriving while it's claimed takes the shelved answer
instead of repeating the work, and a tick that finds her already reading steps aside rather than
queueing. A run that fails or is cancelled hands the claim back.

## DREAM

She wakes changed by yesterday.

In the DREAM state — entered from DORMANT inside `MIND_DREAM_START_HOUR`..`MIND_DREAM_END_HOUR`
(02:00–06:00 by default) — each tick chews what `MIND_DREAM_TICK_TOKENS` allows: **finished** days
of the episodic journal (never today's live file) are summarised to at most a few durable facts,
deduped against `memory/semantic/facts.md`, appended there with their source day, and indexed at
higher salience so recall prefers the distilled fact over the raw exchange.
`NOTHING` and the night's own bookkeeping (that a diary was written, a picture
was made, a day was folded) are not facts and are not stored.

It's oldest-first and resumable: a night that runs out of budget leaves a backlog, not an overrun,
and the next DREAM tick picks up where it stopped. The night's work is journaled — "slept on it:
folded … into what I keep". That phrase is the facts file, not a `kept-memory/` folder on her
desk. Strategy will not file a daytime task to list diary entries against one,
or to pull prices for a morning brief the night already writes.

### More than one thing happens at night

Consolidation is the first job, not the only one. DREAM is a **pipeline** (`mind/dreamjobs/`):
each tick runs the enabled jobs in priority order, sharing one token budget, and yields.

A job reads the journal through `relabel()`, which rewrites the two speakers as **ME** and
**THEM**. The journal's own `you:` means the *other* person — correct for a human reading her
diary, and unusable under a prompt that opens "You are Yuri", where the same word points at two
people and she loses her own side of the transcript. The halves are positional, so the rewrite
needs neither name.

What a night does with her hands — a desk write, a picture sent to the camera — lands in
`tool-logs/calls.jsonl` beside her daytime calls, so the Tools page covers the unattended hours
too. Dry runs make no calls and log none.

A job prices a day by the prompt it will send, not by the journal on disk — a day's journal is
capped before it reaches a model, so a talkative 180 KB day is still a ~1.7k-token call. And a job
that runs out of room stops itself, not the night: the cheaper jobs behind it get their own turn at
the same ceiling. Together those two rules are why an ordinary night finishes in one tick.

| Job | When | What it does |
|---|---|---|
| `consolidate` | per finished day | the pass above — journal → durable facts |
| `diary` | per finished day | a short private entry in `workspace/diary/YYYY-MM-DD.md` — what the day was *like*, not what happened in it |
| `strategy` | once a night | stands back from the open goals and writes `workspace/strategy/` — what matters, what's stale, what's next |
| `inquiry` | once a night | picks out what you asked of her, then considers one piece of new evidence and may keep a private question (absent when `MIND_DEVELOPMENT=false`) |
| `selfie` | once a night | picks the moment from the day that wants a picture and sends it to the camera (absent entirely when `SELFIE_BACKEND=off`) |

Each job keeps its own resumable ledger, so adding one to a vault with six months of history gives
it a six-month backlog it eats a night at a time. A job that fails is caught, keeps its day, and
does not take the rest of the night with it; the night tries it again after 10 minutes, then 20, 40 and
so on up to 6 hours, so a job that cannot reach its model does not fail every few seconds. Jobs write to `workspace/` — never to `memory/` or
`soul/`; a nightly job that could append to semantic memory would be a second, unaudited
consolidator.

### The roster is hers

The night is not fixed. One file per job lives in `vault/dreams/`, versioned like `skills/` and
unlike her desk, and each is YAML frontmatter over a body that **is** the system prompt she is
given. A file named after a built-in job (`consolidate`, `diary`, `strategy`, `inquiry`, `selfie`)
*retunes* it — the prompt, the priority, whether it runs at all — and leaves its behaviour alone, so the
diary still knows which half of the journal is hers however you rewrite the question. A file with
any other name is a new job, and `kind:` says what sort it is.

**`kind: prompt`** (the default) reads the day's journal, asks what you asked, and writes the
answer to her desk at `output:`.

**`kind: research`** sends her to the web instead. She plans her own searches, opens what looks
worth reading, and writes the report your body asks for — so for this kind the body is the brief
for the *report*, not for the search. It needs `SEARCH_BACKEND` on, everything she reads is
shelved in her knowledge store, and the night is bounded on every axis: `max_searches`,
`max_pages`, `max_steps`, each capped in turn by the house `MIND_DREAM_RESEARCH_*` settings. Those
three have to be spendable together — moves cover the searches, the pages and the thinking in
between — or the night always ends mid-gather instead of when she decides she has enough. It
also carries its own token budget, because a night of reading the web on one shared ceiling either
never fits or eats consolidation on the night it does.

She cannot search the same thing twice, and "the same thing" is judged on the words that carry
the meaning rather than on the exact string — the wasted move is never a repeat, it is one word
swapped after a dead link.

The report at the end is the one call in the night that gets a reasoning pass — which page to
open next is not a question thinking improves, and the rounds go without one precisely so this one
can afford it. The limit that bites first on a local model is not a token count but the clock: a reasoning pass
over a night of reading takes minutes, and the HTTP client's ordinary ten-minute deadline killed a
report that was still being written after thirty-six — ten thousand tokens of thinking, then a
page. So the writing call carries its own
`report_timeout_s` (default 3600) while the rounds keep the ordinary one — their answer is one
line, and a round that hangs is a night that never finishes.

How long the report itself may be is `report_max_tokens`, and room to think is added on top of it
— because a ceiling bounds the call and not the pass inside it, and given 2,500 tokens for both,
one 27B put all 2,500 into its own reasoning and answered with an empty string. If that still
happens the report is asked again with whatever the context window has left, and
the shortest reasoning pass it can ask for — more room and a shorter pass, never no pass.
`report_effort` (`low` / `medium` / `high`) asks for that shortening up front, on a server that
implements it; the same 27B ignored it completely, so it is a hint rather than a limit.

Two frontmatter keys are worth knowing whichever kind you pick. **`standing: true`** runs a job
every night whether or not you spoke to her — anything looking at the world rather than at the
conversation needs it, because a day nobody talked is not a day her journal has. And
**`deliver: chat`** puts the finished document where you will find it the next time you open her
chat, the way a dream selfie arrives; only the newest waits, so a week away is one report and not
seven.

**`max_hands:`** is how many of her hands a job may use before it answers, and it is the dial for
what a night costs. Each use resends everything so far, so fourteen of them — which is what the
stock-take once did, rereading her desk page by page — cost thirty times the answer. `0` gives a
job none; leaving it out means the house's `TOOL_MAX_CALLS_PER_TURN`, which is also the most a file
may ask for. `diary` and `strategy` ship with `4`. She is told her limit before she starts and how
many she has left after each result, so she can plan them. A goal the stock-take files is worked by
day under `MIND_GOAL_MAX_HANDS` (`8`) instead — the job's own cap does not follow it.

```yaml
---
name: market-brief
title: Overnight market brief
kind: research
standing: true
deliver: chat
topics: ["US equities momentum", "macro calendar"]
max_searches: 10
output: reports/market-brief/{day}.md
---

You are {char}. Write {user} their morning brief...
```

Adding a whole new *kind* of night is one class beside `ResearchJob` and one name in
`JOB_KINDS`; adding a built-in job is one class in `mind/dreamjobs/builtins.py` and one
name in `BUILTIN_JOBS`. Everything else —
the ladder, the trace, the budget, the debug page, the manual trigger — picks either up untold.

### Trying one without waiting for 3am

A dream job is a prompt that runs overnight and whose only output is a file that appears tomorrow,
which makes a day the natural unit of iteration. The mind debug page's **Dreams** section shortens
that to a click: pick a job, pick a day, press **Dry run**, and you get back the exact system
prompt, the exact input and the raw completion — with nothing written, no day marked done, and no
commit.

```
/characters/<id>/mind#/dreams
```

Every job carries both buttons — **Dry run** and **Run for real** — and so does the night as a
whole, because which of the two you are asking for is not something a page can leave to a mode set
somewhere else. A dry run of a research job is the one that surprises: it spends the whole night
reading, comes back with a finished report in the transcript, and leaves nothing on her desk,
nothing in the chat and the job still reading *never run*. **Run for real** does the same work and
keeps it. Either way the ladder does not move: a night you asked for is not evidence she drifted
into one.

The same section edits the files. Every job carries an **Edit** button over its own
`vault/dreams/<name>.md`, and **New prompt job** / **New research job** scaffold a working one to
start from. A save rebuilds the roster immediately — no restart — and commits, so your first edit
to a seeded job reads as a diff. Deleting a built-in's file reverts it to the prompt that ships
with YuriOS; deleting anything else stops it being a job at all, and the seeder will not bring it
back (it only ever fires on an absent *folder*).

For a research job the run report also lists **every search she ran and every page she opened**,
beside the model calls rather than mixed into them — a report is only readable if you can see the
corpus behind it.

## Her desk and her skills

Every other write path in the mind is narrow on purpose — `memory/` is grown by DREAM, `world/` by
SENSE, `soul/` only through the gated self-edit flow. That's the right shape for the things she
*is*, and the wrong shape for the things she is *doing*.

**`vault/workspace/`** is her desk: a corner of the Vault with no schema and no ceremony, which she
reads and writes freely through `list_notes` / `read_note` / `count_note_lines` / `write_note` /
`append_note` / `edit_note` / `delete_note`. Drafts, research scratch, the middle of a thought.
You can drop files in too. One name is taken: `soul/` means her real soul files to `read_note`, so
the desk never has a folder by that name. `read_note` also opens a text from her shelf by its file
name, once she has read it. She cannot change those.

**Handing her a document.** The shelf is for documents she looks things up in; the desk's
**inbox** is for one you *give* her. Use **add a document** on the workspace volume in the files
tab (or drop the file onto it), or `yurios desk add yuri paper.pdf`. It lands in
`workspace/inbox/` — a PDF as the `.md` of its text — and is never indexed or searched. Her mind
notices at once (a journal line, no model), then sits down with it: reads the start of it, looks at
her list and her desk, and decides in her own voice what it means for what she's doing. That
usually ends in one goal — "work the Q3 numbers in inbox/q3.md into my quarterly report" — which
she then works on its own turns with all her hands, each step shown the document again. It can
also end in a thought and nothing more. A goal filed this way is yours, not hers: it doesn't count
against `MIND_SELF_GOALS_MAX`, and the goal-filing switch doesn't stop it.

`MIND_INBOX_WAKE` decides *when* she sits down with it. `true` (the default) wakes her the moment
it arrives, whatever the hour, and spends the model calls then. `false` notices it and waits until
she's next active — once you're back. Never mid-reply, and never on a day whose budget is spent.
The inner-life panel's **plans** page lists what you've handed her under **handed to her**: unread
ones marked, read ones with when she read them and what came of it, each openable in place.
The per-file desk limit is 256 KB of text; the shelf takes bigger documents.

**`vault/skills/`** is the same primitive pointed at instructions. One folder per skill, each with
a `SKILL.md`:

```markdown
---
name: tea-timer
description: when they ask to steep something
author: you
enabled: true
---

Ask which tea first, then set the timer for...
```

The `description` is the load-bearing field. Every turn carries a one-line catalog — name plus
when-to-reach-for-it — and the body loads only once she has decided this is the skill the moment
calls for, through `read_skill`. Twenty skills cost twenty lines of context until one is used. She
can write her own with `write_skill`; you can drop them in by hand.

Both live inside the Vault and travel when you copy her folder, but only skills are **versioned**.
The desk is deliberately not: scratch churns, and a draft rewritten four times while she works
something out would be four commits of a diff nobody reads — the Vault's `git log` is the diary of
how she grew. A skill, by contrast, is a durable statement about how she does something, and worth
being able to read back and revert. `workspace/.gitignore` carries the rule from inside the folder,
so existing vaults get it without a migration.

**What's on her mind reaches the conversation.** Every turn gets the desk as a list of paths, plus
one small labelled block, `ON YOUR MIND`: the close of her latest diary entry, where her latest
stock-take landed, and the last words she left on each goal she's working. It is a few hundred
tokens, and it is labelled as her own writing, not a record of events. Only the conversation and her
memories say what actually happened, and the block tells her so. The night's jobs do the same for
recall: the diary ends with a `takeaway:` line, and the journal (which recall indexes and the desk
isn't) gets that line rather than "wrote a diary entry".

The sandbox is dull and absolute: relative paths only, no `..`, no dotfiles, symlinks resolved
*before* the containment check, and per-file/whole-tree/file-count ceilings. Nothing in there
executes; the coming code harness gets its own workspace **outside** the Vault precisely so that
"she can write here" and "this can run" never become the same sentence.

## Goals and promises

`vault/goals.md` is the store, and it's a human-readable markdown checklist on purpose: what an
agent intends to do should be a file you can open.

```bash
cat data/characters/yuri/vault/goals.md
```

Each goal carries a kind, a priority, an optional due time, its **provenance**, and a **commitment
strategy**, and moves `pending → active → waiting → done | abandoned`.

Goals come from five designed sources:

| Provenance | Where it came from |
|---|---|
| `user:remind-me` | your explicit asks, scanned from your turns. A time you name ("at 9 tomorrow evening", "on Friday", "in 20 minutes") is read by rule and counted down on her timer board, however far off. "Every day at 9", "on weekdays" and "every two hours" repeat until you cancel them |
| `promise:her-own-words` | **her own promises** — REFLECT scans every committed reply for first-person commitments ("I'll look into that") and files each as a reach-out goal with a due time |
| maintenance | DREAM backlog, shelf drops |
| `strategy:<day>` | **her own judgement** — the night's stock-take, below |
| `goal:<id>` | **a goal step's** — `create_goal` while working goal `<id>`, below |

A companion who forgets her own promises is worse than one who forgets yours. Near-duplicate open
goals merge rather than multiply.

### Goals she files herself

The nightly `strategy` job already stood back from the list and wrote down what mattered and what
to do next. It now files that last part as a goal, under its own provenance, without asking.

Four things keep that from turning the list into landfill, and one keeps it honest:

- **A cap.** At most `MIND_SELF_GOALS_MAX` (3) of hers are open at once; the cap counts only hers,
  so a week of your requests never locks her out of having one idea.
- **No filing what she already carries.** The cap bounds how many she may hold, not how many times
  she may hold the same one. Live, four consecutive nights filed *"write a note detailing three
  micro-intentions"*, *"write the micro-intentions note and execute the first one"*, *"write the
  micro-intentions note now, focusing on three sensory cues"* and *"finish the micro-intentions note
  by mapping…"* — one thought in every slot, and four different strings as far as `goals.md`'s
  exact-text merge could tell. So a candidate is compared against every open goal, whatever filed
  it, and a rewording is refused with `already carrying that one` in the DREAM log. The measure is
  content-word overlap rather than embedding distance, because on `bge-small` those four scored
  0.65–0.83 against each other while two *unrelated* promises scored 0.70 — there is no cosine
  threshold that catches the first without merging the second. Your name, hers, and the words most
  goals are made of ("write", "tonight") don't count. A *promise* is held to a stricter test: it
  only merges into a goal that already says all of it, because a wrong merge there loses something
  she told you she'd do.
- **Expiry.** Each is filed `open-minded` with a due date a few days out, so the same
  `reconsider()` that drops any stale open-minded goal lets go of one she never advanced. Nothing
  new decays it — this is the existing lifecycle doing its job.
- **A switch.** `MIND_GOAL_FILING_ENABLED` is on by default, and the panel's toggle sits on the
  goals list itself and takes effect between one night and the next without a restart.
- **Provenance, everywhere.** Hers say so on the goals list, in `goals.md`, and on the inner-life
  panel. She may *add* to what she carries; she still cannot silently reprioritise or drop what you
  asked for. And any open goal — hers or yours — can be let go of in one click, which travels as a
  signal the loop consumes, so your rulings leave the same trail hers do.

The point of the default being *on*: a companion whose every intention traces back to something you
said is a queue with a voice.

**From a goal step.** `create_goal` is one of her hands, so a step working one goal can split
another off onto the list. The mind files it itself: the tool server only checks the text, and
until this was fixed a step that used it read back *ready*, journalled *ok*, and nothing was ever
filed. Now she reads back the real `g-…` ID, or the goal she's already carrying under another
wording. These are filed like the night's: `open-minded` with a due date, marked hers, and off with
the same switch. Each goal may have one of these open at a time, a goal filed this way can't file
another, and DREAM's own work is refused. Night jobs aren't offered the hand — the stock-take is how
a night files a goal.

**Commitment governs staleness.** `blind` is defended past due (a birthday is a birthday);
`single-minded` drops only when it's moot; `open-minded` is abandoned the moment it stops being
timely.

### When she finishes something

A goal that closes at 2am with a new file on her desk should not stay a secret. When it closes,
the goal records the time and the files its steps wrote, and the news reaches you in up to four
ways (SPEC §22.8):

- **She says so herself.** The step prompt tells her that a finish leaving something you'd want
  to see is told with `tell_them`: what it is and where it is. The goal closes when that message
  lands.
- **A follow-up, if she didn't.** A task she took on herself (`promise:`, `strategy:`, `muse:`)
  files a "tell them what came of …" reach-out naming the file. Gate 2 picks the moment, and the
  follow-up lapses after a day.
- **The next time you talk.** Your next reply's prompt carries `WHILE YOU WERE AWAY`, listing
  tasks finished since your last message that nobody has told you about. She is asked to mention
  them, with the path. Once that turn is saved they count as told, and a follow-up still
  waiting to say the same thing is closed, so you don't hear it twice.
- **The Plans view.** "finished lately" lists the last three days' finished tasks, each with
  every file it made, openable in place.

## Self-edits

Who she is, immutably; who she's becoming, reviewably.

`soul/CONSTITUTION.md` is **read-only, even to her** — every mind write goes through a vault layer
that refuses it unconditionally, and the self-edit flow won't even queue a proposal against it.

Everything else is risk-gated:

- **Low risk** (memory, world, knowledge, goals — her working products) applies immediately and
  commits.
- **High risk** (any `soul/` surface, and every *unknown* surface — fail safe) is **queued** with
  its full content and reason, and rendered in the inner-life tab with approve/reject. It is
  asked in the chat too — a card with her reason, the lines it changes, and approve/reject — that
  says *you approved it* or *you said no* once her next tick has applied your ruling.

Your decision comes back as a signal the loop consumes on its next tick. Applied edits are git
commits, so drift is never silent and `git revert` undoes any of it. Your ruling is journaled too
— "you applied/rejected my edit to …".

She reads a soul file first with `read_note("soul/PERSONA.md")`, and usually changes one passage
of it (`find` + `replace`) rather than retyping the whole file. A proposal is ruled on later than
it was made, so what an approval writes is worked out at that moment: a passage change is applied
again to the file as it is then, so two of them approved in a row both land. When that can't be
done — the passage she changed is gone, or she rewrote a whole file that has changed since — the
panel marks the edit as out of date and offers **reject** or **edit** (your own version) instead of
approve, because approving it as written would undo whatever landed in between.

## The journal is the product

Her acts write into the **same episodic day files as the conversation**, as `[she]` lines — one
journal, two authors, one DREAM pass over both. Each line is indexed into memory (she can recall
her own past acts) and published live on the event bus.

"What did you do while I was gone?" is a page you open, not a vibe.

```bash
tail -f data/characters/yuri/traces/ticks.jsonl        # one record per heartbeat
git -C data/characters/yuri/vault log                  # history, at most one commit a day
```

The **tick trace** is the why-record behind the journal: sensed, appraised (with scores), decided
(with runners-up), acted, and every interrupt decision with its factors. The scenario tests are
queries over this file, and the answer to "why did she…" is always in it.

## The inner-life tab

The chat column's second tab, refreshed live off the same event bus and divided into three views:

- **Now** — her activity state and heartbeat, today's token budget, pending timers, reading in
  progress or held, and edits waiting on your approval — a [block](blocks.md) stage parked for
  your OK among them, with the quotes it moved on. Under her state, a block's stage, when the
  block and you both let it show.
- **Plans** — the goals on her mind, where each came from, controls for the desk files she has
  been writing against, what she finished lately and the files it made (marked **new** until
  she has told you, and counted on the tab), system upkeep, and the shelf.
- **History** — completed research and the journal.

The selected view stays put as live updates arrive. Timers show their labels, remaining time, and
due time; additions and landings arrive as sticky `timers` state on the shared event bus.

A committed line of hers that names a file on her desk (`goals/….md`, `workspace/…`) is a
control: it fetches the file and folds the contents under the bubble. A path you typed is not.

Everything reads *through* the mind's own stores — the dashboard can never disagree with the
files. The same data is available at `GET /api/mind`, `/api/timers`, `/api/mind/journal`, `/api/mind/trace`
([API](api.md#the-mind)).

## The mind debug page

The inner-life tab is the *product* half of autonomy — what she did, in her words. The debug page
at `/characters/{id}/mind` is the other half: every mechanism behind it, on one surface. Reach it
from the last of the four ways in on her switchboard tile, and **Switchboard** in the header is the
way back.

![The mind debug page: the tool-call audit, each call shown with the photo it produced.](img/mind-debug.png)

Sixteen sections down the left, in two groups, and two chips in the header that mean
different things: the rung she is on, and whether this page's own event stream is `live` or
`offline`. The second one going offline changes nothing about what you can read; the files are
still there. The stream is a drain (`/api/events?presence=0`): watching this page is not being
in the room with her.

**What happened, joined** is six views of one graph (SPEC §24.4) — every record about her in a
window, and what each is joined to. They share one window (Day, Week, Month, All), one range, one
set of kind filters, one search and one selection, so the evening you zoom into on the Timeline is
the evening the Ledger lists, and the record you picked stays picked. Keys `1`–`6` move between
them, `←` `→` step record to record, `/` searches. Whatever is selected, the inspector beside it
gives its why-record — for a decision, SENSE, the APPRAISE scores against her gate-1 line, DECIDE
with its runners-up, ACT, Gate 2's factors — and everything joined to it, each join marked
**Recorded** (the files say so: a shared tick, a `corr_id`, a `turn_id`, a commit naming its tick)
or **Inferred** (matched by time, with the reason). When the tick's own account of a step and the
call log disagree, it says so. **Open the full record** goes to the section below that holds it:
the whole prompt, the tick trace, the commit's patch.

- the **map** — the architecture, reactive body beside the tick, with the window's counts on it;
- the **timeline** — swimlanes, one per kind of record, with her activity rung as the top band and
  the REST majority as a density bar rather than a thousand dots; drag to pan, wheel to zoom;
- **space** — the same records in three dimensions: time left to right, and work that shares a
  tick or a correlation id clustered across it;
- **stories** — one decision, one exchange, one reach-out at a time, each with its why in plain
  words and its chain in the order it happened;
- **goals** — each with where it came from, her rationale, what done looks like, the ticks that
  served it, and the desk file she has been writing against (`workspace/goals/<id>.md`);
- the **ledger** — every record, newest first, grouped by day.

It reads each log's rolled `.1` generation too, which the sections below do not.

**One log at a time** is the rest:

- the **overview** — what is on disk for her, read without starting her: the state, the budget,
  the Vault head, row counts, and a manifest of every log with a `rotated` flag, because a page
  that reads only the live file should say so when an older one exists;
- the **tick traces**, in full — sensed, appraised with scores, decided with runners-up, acted,
  and the interrupt decision with its factors, which the tab summarises and the `/log` view throws
  away; one tick's page draws its phases the way the inspector does, and links to its story;
- **every context window she was ever given** — not just committed turns. Self-talk, the arrival
  greeting, a reach-out being written, goal work and DREAM consolidation all call a model, and
  before `traces/prompts.jsonl` none of them left any record of what they were asked;
- her **tool calls**, allowed and denied, with the arguments she passed, the verdict, the latency,
  and the photo each produced joined on the correlation id rather than guessed at by timestamp —
  *how it was rendered* unfolds that photo's provenance record, and a row that came from a tick
  links straight to it;
- the **dream jobs** — what ran last night, what each still owes, and a way to run one now rather
  than waiting for 2 a.m. to come round again;
- the **[blocks](blocks.md)** — each one's state, every gate explained part by part, when it runs
  next, a dry run and a real run as two separate buttons, a way to set her state by hand and talk
  to her there, its history, its files, and the preview of her prompt at any stage;
- the **Vault's own history** — the commit list, any file now or at a revision, and every edit to
  one file (`soul/USER.md` is the usual reason you came);
- **signals and edits** — the inbox, the self-edits waiting on your ruling, and the history of
  changes to who she is;
- the **recall index**, her semantic facts, beliefs, and the knowledge shelf;
- and **what it costs** — context pressure over time, the budget, and what the small model
  produced versus what was quarantined.

Two things make it useful where the tab is not. It reads **files, not a running mind**, so a
stopped or crashed character is fully inspectable — the moment you most need it, and exactly when
`/api/mind` answers `503`. And one `corr_id` per unit of work (`kernel/correlate.py`) ties the four
separate logs into one story, so "why did she take that photo" walks from the tick that decided it
to the prompt that phrased it to the audit line that ran it.

### Checking prompt cache reuse

Open **Cost → Prompt cache** to compare the last five chat turns in the latest 200 model
calls. Select a timestamp to see the measurements for that reply. For older replies, open
**Context**, pick a day and filter by `chat_turn`. The same reuse rate appears in the
graph inspector for a model call and by kind in **Overview**.

**Reused** is how many input tokens the model skipped reading. **Restored** counts tokens
loaded from a saved snapshot. A prompt can also continue directly from memory, so a reply
can show reuse with zero restored tokens. **Evaluated** counts all input work, including
any rereads. When a tool adds another model pass, the detail shows each pass and the total.
The percentages use measured input tokens across all those passes.

These figures are available on new replies from the direct GGUF stream with
`MIND_PROMPT_CAPTURE` enabled. Older records and calls without complete measurements are
excluded from the rate. A measured **0.0%** means the model saved no input work. Reuse
doesn't reduce the size of the context window or change the mind's daily budget.

## The knobs

```ini
MIND_ENABLED=true                 # off = the reactive body, minus ambient life
MIND_SEED=0                       # 0 = unseeded; tests pin a seed
MIND_ACT_THRESHOLD=0.4            # gate 1
MIND_INTERRUPT_THRESHOLD=0.6      # gate 2 — YOUR dial
MIND_MAX_INTERRUPTS_PER_DAY=3     # the hard daily cap
MIND_REACH_OUT_GAP_S=300          # min gap (s) between unsolicited reach-outs (0 = none)
MIND_QUIET_START_HOUR=22          # quiet hours, local; the same hour twice = none
MIND_QUIET_END_HOUR=9
MIND_CHECK_IN_LIMIT=0             # unsolicited reach-outs per silence, 0 = unlimited
MIND_CHECK_IN_S=0                 # after this long with no word from you she writes first (0 = never)
MIND_WORDS_KEEP_H=72              # hours before a held draft is re-worded for now (0 = never)
MIND_CONSIDER_COOLDOWN_S=3600     # minimum gap between re-chewing one goal
MIND_GOAL_FILING_ENABLED=true     # may the night file a goal of her own?
MIND_SELF_GOALS_MAX=3             # how many of hers may be open at once
MIND_GOAL_MAX_STEPS=3             # working ticks one goal gets before it waits
MIND_GOAL_MAX_HANDS=8             # hands one of those steps may chain (≤ TOOL_MAX_CALLS_PER_TURN)
MIND_DISPATCH_TIMEOUT_S=3600      # how long a goal waits on work it dispatched
MIND_DEVELOPMENT=true             # carry what you asked and a private question from night to night
MIND_MUSE_COOLDOWN_S=7200         # free time: with nothing ready, how often she decides what to do next (0 = never)
MIND_INBOX_WAKE=true              # a document handed to her desk wakes her to read it
MIND_BLOCK_RUNS_PER_DAY=8         # house ceiling on block runs a day
MIND_SOUL_IN_PROMPTS=full         # full | brief | off — her card in private prompts
MIND_SOUL_CACHE_S=300             # reuse her rendered card this long (a self-edit applies at once)
MIND_COMPACT_FOLLOWUPS=false      # resend the whole step each round. true drops her card and the situation after the first call
MIND_DAILY_TOKENS=300000
MIND_COUNT_LOCAL_TOKENS=false     # true = gguf, Ollama and LM Studio count towards it
MIND_BACKGROUND_SLOTS=1           # house-wide: characters' own thinking at once (0 = no limit)
MIND_BACKGROUND_MIN_FREE_GB=2     # hold new background work below this much free data disk (0 = never)
MIND_DREAM_TICK_TOKENS=40000
MIND_DREAM_RESEARCH_TOKENS=120000
MIND_DREAM_RESEARCH_SEARCHES=8
MIND_DREAM_RESEARCH_PAGES=6
MIND_DREAM_RESEARCH_STEPS=16
MIND_TRACE_MAX_BYTES=2000000      # rotate traces/ticks.jsonl to ticks.jsonl.1 at this size
                                  #   (the other records' caps: Configuration → Her records)
MIND_ENGAGED_CADENCE_S=10         # as .env.example ships it; 2 if unset
MIND_IDLE_CADENCE_S=60
MIND_DORMANT_CADENCE_S=900
MIND_DREAM_CADENCE_S=120          # as .env.example ships it; 5 if unset
MIND_ENGAGED_TIMEOUT_S=180        # quiet this long → IDLE
MIND_IDLE_TIMEOUT_S=3600          # away this long → DORMANT
MIND_DREAM_START_HOUR=2
MIND_DREAM_END_HOUR=6

# her hands in the loop (SPEC §26) — the first line switches all of it off
MIND_TOOLS_ENABLED=true           # house switch: may anything on this machine act unasked?
MIND_TOOLS_DURING_CHAT=auto       # auto | on | off — stand down mid-conversation only when the utility model is local
MIND_TOOL_ALLOWLIST=*             # every hand this machine can offer; or explicit names, empty for none
MIND_TOOL_CALLS_PER_DAY=64        # a cap, checked before the call
MIND_TOOL_PRESSURE_CEILING=0.5    # over it, the expensive hands are not offered
MIND_TOOL_COOLDOWN_CHEAP_S=21600  # desk / set_timer fingerprint (six hours)
MIND_TOOL_COOLDOWN_EXPENSIVE_S=172800  # web / camera (two days)
MIND_TOOL_COOLDOWN_S=             # per-tool overrides: web_search=3600,research=604800
TOOL_RATE_MIND_DESK=20            # the mind's own buckets, not conversation's
TOOL_RATE_MIND_WEB=4
TOOL_RATE_MIND_CAMERA=1
TOOL_RATE_MIND_OTHER=1
```

Body reflexes and the murmur keep the old idle machine's windows:

```ini
IDLE_SETTLE_S=20                  # quiet after a turn before ambient life resumes
IDLE_ACT_MIN_S=8                  # reflex window: gaze drift, expression pulse, posture
IDLE_ACT_MAX_S=25
IDLE_TALK_MIN_S=120               # the self-talk impulse: one short in-character line
IDLE_TALK_MAX_S=300               #   after this much quiet
```

The murmur only happens in IDLE, only with you present, only after the quiet window — and it's
dropped rather than queued when nobody can hear. Body reflexes run on a seeded RNG with no model
and no journal, and stay silent while she's engaged, while the room is empty, and in
DORMANT/DREAM.

Per-character overrides: the `mind`, `utility`, `dream` and `hands` switches live in the
registry, so one companion can be fully autonomous while another stays reactive-only —
see [Characters](characters.md#loop-switches). `mind` and `hands` take effect live; `utility`
and `dream` restart her.

## Her hands in the loop

The mind can reach for a tool as a step of an open goal — never free-floating, at most one
call per tick. The house defaults are **on**: `MIND_TOOLS_ENABLED=true` and
`MIND_TOOL_ALLOWLIST=*`. Each character's `hands` switch also defaults on. All three
must admit the call; turning off any one of them prevents that character from using tools
unasked. Set an explicit allowlist to narrow the hands available on this installation.

`yurios settings MIND_TOOL_ALLOWLIST` prints every hand this build has, what each one does and
whether its backend is on. A gentle first setting is her desk alone:
`write_note,append_note,read_note,list_notes`.

Cheap hands (the desk, `set_timer`) are a step of goal work in any state. While she is talking
they stand down only when `MIND_TOOLS_DURING_CHAT` says so: `off` always, `on` never, and `auto`
(the default) exactly when `UTILITY_MODEL` is local (`ollama/`, `lm_studio/`, `gguf/`). A local
utility model is the machine her reply is using, and it cannot do both; a hosted one can, so the
desk keeps working through the conversation.

When the hands stand down, her own model calls stand down with them (SPEC §17.4). Your message
cancels the call her mind has in flight, whether it is free time, a goal step, a promise review,
a handed document or a night job. That frees the one inference slot for her reply, so the reply
doesn't wait behind it. A chain of calls doesn't make its next call. Until the conversation is over
(ENGAGED times out), that work is scored 0.0 in the trace with the reason it waits. A step given up
this way is traced as `yielded` and is not a failure. No step is counted, no cooldown starts and no
review attempt is used, so it comes back as soon as you've stopped talking.
Expensive ones (`research`, `read_page`, `web_search`, the cameras) take the whole tick, need
their backend, and DORMANT/DREAM **or** you absent — including while she is talking. The web ones
also need budget pressure under `MIND_TOOL_PRESSURE_CEILING`. The cameras don't: the budget counts
model tokens, a render costs none, and the camera has its own rate and daily cap. `MIND_TOOL_CALLS_PER_DAY` is a cap, not a governor: it is checked before the call and
it refuses. The default daily cap is **64 calls**, checked before dispatch. The same call is
refused for hours by a fingerprint ledger that survives restarts.
Nothing she makes this way is sent to you. It goes on her shelf, in her gallery, or on her
desk. Whether you hear about it is the same reach-out gate as everything else. The one way a goal
step says something to you is `tell_them`, which is offered on every step, hands or none. It isn't a
hand, and it still goes through Gate 2's quiet hours and daily cap (see *When she has already
decided*, above).

The switchboard's fourth toggle revokes her hands before her next tick, without restarting her.
`tool-logs/calls.jsonl` marks every one of them `mind_tool`. See
[the cost note](README.md#experimental--and-it-can-spend).

## What the mind deliberately doesn't do

- **No code execution, no shell, no sandboxed workshop.** Web reading requires
  `SEARCH_BACKEND` to be enabled, and it is off by default. The desk and other available
  hands follow the switches and allowlist described above. What a sandbox is for is
  running code, a different threat model from fetching a page, and that is still the
  named next rung.
- **No goals invented mid-conversation.** She files one of her own on the night's stock-take and
  nowhere else — deliberately, so a new intention is something you can read on the goals page
  before it acts, rather than something that appeared while you were mid-sentence.
- **No multimodal sensing** — SENSE reads text, time, files and its own completions.
- **No temporal knowledge graph** — the world model stops at the snapshot.
- **No affective state model** — the reflex pulses approximate warmth without modelling it.

These are named omissions, not gaps waiting to be discovered ([`SPEC.md` §26](../SPEC.md)).
