# Blocks — how she changes over time

A **block** is a small job she runs on herself, by rules someone wrote down. It looks at
something on a schedule, keeps a little state about it, and may change a declared set of things
because of it. The slow-burn preset is the one to read first: she starts as a stranger and,
over weeks, becomes an acquaintance, a friend, close, and — only if you say yes — devoted.

Blocks exist because change over time should be *authored*, not drifted into. The arc is written
down. The model only judges where things stand against it. The code applies that judgement, inside
limits the model cannot argue past. [`SPEC.md` §41](../SPEC.md) is the normative version of this page.

## What one looks like

A block is a folder in her Vault, `vault/blocks/<name>/`:

```
vault/blocks/slow-burn/
  BLOCK.md                 frontmatter (trigger, state, gates, writes…) over the prompt it runs
  overlays/acquaintance.md what replaces sections of her persona at that stage
  overlays/friend.md
  overlays/close.md
  overlays/devoted.md
```

`BLOCK.md` declares:

- **When it runs** — `trigger: {turns: 12, every: 12h, night: true}`. A run never happens inside a
  conversation: it waits until you have stopped talking, and a run that was going yields the
  model back the moment you speak.
- **What it keeps** — `state:` variables: a `stage` that moves one step at a time, a `meter`
  (trust 0–100) that moves at most `step` per run, `flags`, a `choice`, a short `text`.
  On a text field, `require_user_quote: true` holds any change until the answer quotes
  at least eight characters from a single user line in the journal the block read. This
  checks attribution. The model sees the latest eight user excerpts separately and is asked
  to quote the feedback before deciding. Where several fields require user evidence,
  the answer selects one of them in `_revise` or chooses `_hold`. The same evidence
  cannot rewrite all of them at once. A person can disagree with the interpretation
  or edit the field.
- **Where a preference appears** — A block with only quote-guarded fields can set
  `preference: true` inside `inject`. This puts the text near the end of the chat
  system prompt and adds a short reminder to check it. The usual shared character
  limit still applies. A preference that cannot fit is omitted whole. Leave this off
  for ordinary state. The optional `practice` block uses it to help recall conditions
  on an earlier request. For these reviews the model can select one numbered user
  line and YuriOS copies the excerpt for verification. A real quote can still be
  misinterpreted.
- **What lets her in** — `gates:`, one per stage, in a small language that is parsed, never
  evaluated as code: `stats.days_together >= 14 and trust >= 65 and count(needs) >= 3`.
  The statistics (turns, days together, streak, gaps…) are counted from the journal, not guessed.
- **What it may change** — `writes:`. Anything not listed is refused.

The text below the frontmatter is the prompt the run is given. The run answers with one JSON
object, and six checks apply it in order: the value must fit the variable, move no more than its
step, not move backwards unless allowed, pass the target stage's gate on the way up, quote the
conversation as evidence (and the quote must really be there), and — for a stage marked
`approve:` — wait for you, whether she is moving up to it or back down to it.

If you edit a block while it is running — switch it off, delete it, change what it may write — or
put her at a stage by hand, the run's answer is thrown away: it was given about something that no
longer stands.

## Overlays: who she is at each stage

An overlay is a markdown file that replaces parts of her soul while she is at that value:

```markdown
---
personality: "warm underneath the reserve, teasing, dry"
---

## Manner

She is easy with {{user}} now: she teases, she laughs, she asks real questions…

## SCENARIO.md#Scenario
…

## WORLD.md#The echoes
keys: echo, echoes, others like you
…
```

A frontmatter key replaces that key; a `## Heading` replaces that section of `PERSONA.md`;
`## FILE.md#Heading` reaches `SCENARIO.md`, `EXAMPLES.md` or `WORLD.md` (a lore entry is added or
replaced by name). Her constitution, `USER.md` and her `## Learned` section are never overlaid.

Because overlays and the block's line in her prompt are read from files, they work with the mind
switched off too: a block's stage is part of who she is, not something the mind has to be awake for.

### Write the base soul for the first stage

Everything **no** overlay reaches is the same at every stage — her constitution, her voice law,
her hard limits, the examples you did not replace. If those say she is devoted, she is devoted at
`stranger` too, whatever the overlay says. This is why slow-burn ships its own stage-neutral soul
instead of being laid over the shipped Yuri. The **preview** exists to catch it: it shows her
whole first-turn prompt at any stage, marks every passage that is the same at every stage, and
flags any later stage's `stage_terms` that turn up early. It works on a block that is switched off
too — one you unticked at a card's review, say — and shows her as she would be once you switch it on.

## Who decides

| Writes | Tier | Who agrees |
|---|---|---|
| `notes`, `state`, `goals`, `research`, `skills` | her desk | nobody per run — like her diary |
| `tell` | a line to you | queued for you |
| `overlays`, `phase` | who she is | you, once, by adding the block; a stage under `approve:` still asks every time |
| `soul_proposals` | who she is | you, every time — unless you switch on that block's *apply without asking*. Only the soul files her own edits may touch (PERSONA, SCENARIO, EXAMPLES, WORLD, NOTES) — never USER.md or soul.yaml |

Who added a block is stamped on it — `house` (the library), `card` (it came on a card), `you`, or
`her`. Two switches only you can set live beside it: *apply its soul proposals without asking me*,
and *show where she is in it in the chat's panel*. No block file and no card can set either, and
her hands cannot reach them. A block with styles and no gates (`affection-style`) has a third: a style
you choose is held, and she leaves it alone until you set it back to Auto.

She can propose blocks of her own (`propose_block`). One that only keeps notes — `state` and
`notes`, nothing in her prompt, no hands — is hers at once. Everything else waits in the inner-life
panel like any other edit to her soul, and your yes installs it: a block that adds a line to every
prompt (`inject`), gets hands (`max_hands` above 0), or writes overlays, a phase, soul proposals,
a tell, research, skills or goals. What you approve is the whole folder, checked whole. She cannot
rewrite a block somebody else wrote.

## Where to find them

- **Settings → her page → Blocks.** Her blocks at the top, the library under them. Each library card
  says what the block does; **Details** shows its steps, when it runs and what it may change, before
  you add it. The ones that change who she is are in a group of their own. A block she has opens on
  the same explanation, with where she is in it now; a block that is a choice of style is chosen
  right there, **Auto** or one of yours; **Edit its text** holds the files. Switch on and
  off, delete, copy to another character and the two owner switches are there too, and writing your
  own, import and export (`.zip` or a bare `BLOCK.md`) are under **Write, import or export**. Works
  with her stopped.
- **The studio → Growth.** Where a card's author designs an arc: a stage at a time, each stage's
  gate and overlay, the evaluation prompt, the preview and the audit. What you write here travels
  on the card.
- **The mind page → Blocks.** The engineer's view: every gate explained (`trust 62 ≥ 65 ✗`), when it
  runs next, **Dry run** (the real model call, nothing kept) and **Run for real** as separate
  buttons, **Set state…** to put her at a stage and talk to her, History, the preview, and the files.
  Each opens inside the block's own card, one at a time; an unsaved file waits while you look at
  something else. History groups what one run moved, newest first, ten at a time; a block keeps its
  last 60 changes.
- **The chat's inner-life panel.** A stage parked for you — *she thinks she has reached devoted;
  here's why* — with approve and not yet, and, if the block and you both allow it, *Where you two
  are: friend* under her state.
- **The chat itself.** The same question, as a card in the conversation where you will see it:
  the quotes, **approve** and **not yet**. Answer it there or in the panel and both say what you
  answered, in every room you have open — *you said yes — devoted* — and a reload keeps the
  answer rather than asking again. If it stops waiting some other way (you set her stage by hand,
  a newer stage replaced it, you switched the block off) the card says it is no longer waiting.
  It is not something she said: it never reaches her prompt, the inbox or Telegram.
- **The switchboard.** The import dialog lists the cards in `cards/`, among them
  `yuri_slowburn.png`, the slow-burn preset as a card, each marked with the arcs it carries. A
  card's blocks arrive switched on, as the card ships them, and she stays parked until you approve
  her. The review lists every block that would change who she is, ticked: leave it to let it run,
  or untick it to import it switched off.

## The library

| Preset | What it does |
|---|---|
| `slow-burn` | stranger → acquaintance → friend → close → devoted, on evidence; ships its own soul |
| `stock-arc` | the partner model's early → mid → late arc as a block you can see and steer; moves only the phase line, and late waits for your OK |
| `mood-weather` | how the last few conversations felt, as one word — light, easy, heavy or raw — and a line of why; no overlays |
| `self-review` | nightly: is anything in her persona no longer true? She proposes the change; you decide |
| `practice` | nightly review of one optional conversational habit, with the status of a temporary exception kept separately so it can close without replacing the usual rule |
| `skill-from-friction` | nightly: a moment that went badly, written up as a skill for next time — desk only |
| `small-rituals` | notices a small thing the two of you keep doing, and may call it yours only after it has happened on four separate days |
| `days-together` | marks ten, thirty, a hundred, two hundred and a year of days you actually talked, counted from the journal, and says so once |
| `affection-style` | how she shows affection — reserved, open, playful or possessive. On **Auto**, the default, she chooses for herself: after six turns of talk, then at most once a day, from how you two have been. Choose one yourself on her Blocks page and she stays with it until you set it back to Auto. A style stands in for her Manner section and her example dialogues while it is set, on any card, and `as-written` brings hers back |
| `periodic-check` | a blank weekly check on one topic, kept as a running note — off until you give it the topic |

## Cards

An exported card carries each block's **design** — `BLOCK.md` and its overlays — beside her soul
files. It never carries where she is in it: a card cut from a character at `close` imports at
`stranger`, and her notes and the quotes her runs moved on stay on this machine. See
[the card format](card-format.md#blocks--the-arcs-she-runs-on-herself).

## Settings

| Key | Default | |
|---|---|---|
| `BLOCKS_ENABLED` | `true` | off = no overlays, no block lines in her prompt, no runs |
| `BLOCKS_INJECT_CHARS` | `600` | the cap on every block's line in her prompt, together |
| `MIND_BLOCK_RUNS_PER_DAY` | `8` | the house ceiling on runs, across every block together — at 8 with five blocks, 8 runs a day, not 40. A run you start by hand counts but is never refused |
| `TOOL_RATE_BLOCKS` | `2` | per-minute rate for her three block hands |
