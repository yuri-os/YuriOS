# Characters

YuriOS 0.2 runs a **house** of companions. The process you start is a *host*: it owns the
registry, the storage tree and the port, and starts one isolated *runtime* — a complete
companion, body and mind — per character. A runtime doesn't know it has neighbours.

Normative detail: [`SPEC.md` §29–§33](../SPEC.md).

## The switchboard

`http://localhost:8768/` is the character board. One tile per companion, showing her portrait,
name, state, model and voice. Select a card to enter her World — `/characters/<id>/sanctuary/`
opens the one she lives in ([Bodies → Her home](bodies.md#her-home)); **leaving the room returns to
the board without stopping her** —
her background life doesn't depend on being looked at.

![The switchboard: two companions, their states and their mind / utility / dream switches.](img/switchboard.png)

States you'll see on a tile:

| State | Meaning |
|---|---|
| `engaged` / `idle` / `dormant` / `dream` | her mind's activity state — she's running (see [The mind](mind.md#activity-states)) |
| `offline` | registered, no runtime up |
| `starting` / `ready` | the host is bringing her up |
| `attention` | imported and waiting for review (see [below](#importing-a-card)), or her runtime didn't start — the tile carries the error |

Those four rungs are the mind loop's own words (`mind/policy.py`), printed as themselves. There is
no second, friendlier vocabulary anywhere in the UI: a screen that said "resting" where another
said `DORMANT` was describing one fact in two languages. A character with no mind running never
reaches the ladder at all and keeps the host's process words instead — those are a different fact
(is she up), not another name for a rung.

The tile also carries her four [loop switches](#loop-switches), live, and the four ways in beside
them: **Enter** for her 3D World, then her Live2D body, the text-only room, and her
[mind debug page](mind.md#the-mind-debug-page). That last one is not a room — it reads her files,
so it stays open on a character who is down, which is the one you want to look inside before
deciding what to do about her. The last control opens her profile drawer without entering
anything. The header counts what is registered against how many minds are actually ticking.

One broken companion is never a down house: the host stays up and everyone else keeps running.

## Where a character lives

`DATA_DIR` (default `./data`) is the host's storage root:

```
data/
├── characters.json              # the registry (atomic, schema-versioned)
├── connections.json             # named provider profiles
├── archives/                    # archived characters, kept
├── snapshots/<id>/              # whole-character snapshots, kept (see below)
└── characters/<id>/
    ├── source-card.png          # the PNG she was imported from, verbatim
    ├── card.json                # her card fields, the interchange format
    ├── portrait.png             # her face on the board and on export
    ├── vault/                   # her SOUL, memory, knowledge, goals, state — a git repo
    ├── corpus/                  # the raw conversation log
    ├── traces/                  # ticks.jsonl, context.jsonl
    ├── tool-logs/               # calls.jsonl — one line per tool call
    └── selfies/                 # her photos + provenance sidecars
```

**A character is a directory.** Moving her is copying it. The host refuses to start if any two
characters' writable roots overlap — two minds sharing a Vault would interleave commits and
consolidate each other's memories, so that failure happens loudly at boot rather than at 3 a.m.
in DREAM.

Her id (`yuri`, `mia`, `yuri_v2`) is derived from her display name and is the same string
everywhere: the URL segment, the directory name, and the suffix on her environment variables.

## Importing a card

The board's import control accepts **SillyTavern V2/V3 character cards** — an ordinary PNG with
the card JSON in a `tEXt` chunk. The parser prefers the V3 (`ccv3`) chunk, accepts V2 (`chara`),
and bounds everything before decoding it: file size, chunk size, chunk count, metadata size,
image dimensions and pixel count. A card is a file from the internet, and it's treated as one.

Import is a transaction. Her whole root — source card, `card.json`, a re-encoded portrait, a
Vault seeded with SOUL files written from the card's fields, the empty corpus/traces/tool-logs/
selfies directories, and a `git init` of the Vault — is assembled in a staging directory and made
visible with a single rename. A failure at any point leaves nothing behind. The portrait is
re-encoded from the PNG's pixels rather than copied, so nothing from the uploaded file's chunks
survives into the served image.

Portrait replacement and export uploads intentionally accept PNG or JPEG. Their
format and header dimensions are checked against the same width, height, byte and
pixel ceilings before Pillow loads pixels, then the accepted image is sanitized and
stored or exported as PNG.

**Cards edited in place carry their own history.** A card that was revised on a site and
re-uploaded often has two `chara` chunks: the current payload and whatever the editor appended
past. The parser reads the first one — that is the live one, and on both of the real cards this
was found on it is also the complete one — and then says so, in `NOTES.md` and in the log:

> this PNG carried more than one chara payload. Read the first one in the file and ignored 1
> later one that disagrees with it — check the imported fields against the card you expected.

A card can carry [blocks](blocks.md) — arcs like slow-burn that change who she is over time.
They arrive switched on, as the card ships them, and nothing runs until you approve her. Reviewing
the import lists every one that would touch her soul, ticked: leave it to let it run, or untick it
to switch it off.

Approving her also lets her use tools, in a reply and on her own, because both switches that allow
it start on. **Approve, chat only** turns her `hands` switch off before she starts: she talks,
remembers and thinks between turns, and can't touch a tool until you turn `hands` on from her tile.

The import dialog also lists the cards that ship in the install's `cards/` folder, ten to a page:
the canonical Yuri, the slow-burn Yuri that carries her arc, and anything else you put there. Each
one's **Import** is the same import as dropping that PNG, so she arrives under review too.

No imported file starts on its own, even if it declares itself a YuriOS card. That marker still
allows its richer SOUL payload to be reconstructed byte-for-byte; it does not attest that the
file is trusted. More than eight payloads is still a refusal.

### What happens to a foreign layout

A YuriOS character keeps who she is in four places — `Identity`, `History`, `Appearance` and
`Manner`. A card from a card site keeps all four in one `description` field, in whatever shape
its author felt like: bracketed blocks, bold headers, bullet lists, ASCII rules, emoji section
markers. There is no schema to parse, so the importer reads the card's own **section headers**
and routes each block to where it belongs (`characters/cardsplit.py`).

It is a router, not a rewriter. Every line lands in exactly one section, in the author's own
words, and a layout it can't read leaves everything under `Identity` rather than guessing. Across
the 28-card sample in `scripts/bench_cards.py`, it fills `Appearance` on 24 and `History` on 21
where the old importer filled neither.

What it can't do is notice that the `scenario` field is holding two pages of world-building, or
that `character_version` is holding a URL, or write the one-line personality register the format
wants. That's [Optimize with AI](#optimize-with-ai), one button away in the studio. If an import
looks wrong, run it with a stronger OpenRouter model such as GLM, Kimi or DeepSeek.

### The review state

Every imported card arrives **disabled**, non-autostarting, and marked `review_required`, including
cards that declare themselves YuriOS-native. Her capabilities don't run, no mind wakes, and no
utility model rewrites her appearance or setting before review. The board shows her as needing
attention while retaining the source PNG, card payload, and portable SOUL faithfully.

Open her profile, look at what came in, and **save** — that save is the human act that accepts the
review, enables her, and starts her. It's one click, and it exists so that a card you downloaded
can't quietly get a mind, tools and a Telegram bot before you've read it.

## Editing a character

Her profile drawer edits name, description, personality, scenario, first message, chat model,
utility model, voice, connection profile, body backend and rig, and her
four loop switches. The model and connection fields are also on the gear panel inside her room,
and blank means "inherit the node's `.env`".

Saving writes `card.json` **and** rewrites the matching sections of her SOUL files in the Vault,
then commits the Vault:

| Card field | SOUL destination |
|---|---|
| `description`, `system_prompt`, `post_history_instructions` | `soul/CONSTITUTION.md` |
| `scenario` | `soul/SCENARIO.md` |
| `first_mes` | `soul/BOOTSTRAP.md` (the cold open), else `SCENARIO.md` |
| `personality` | `soul/PERSONA.md` frontmatter |
| `creator_notes` | `soul/NOTES.md` |
| `name` | `soul/soul.yaml` |

The SOUL files are authoritative — prompts are assembled from them, never from `card.json` — so
an edit that didn't reach the files would be an edit that didn't happen.

Only the `## Heading` sections and the frontmatter are read; anything between a file's `#` title
and its first `##` is ignored, so author notes don't belong there. What each file is for:

- **`CONSTITUTION.md`** — the immutable core. The relationship never rewrites it.
- **`PERSONA.md`** — the layer that may drift: your edits, and the approved `## Learned` section
  the relationship writes.
- **`SCENARIO.md`** — the situation and register, not backstory, plus the *return* greetings used
  every session after the first.
- **`BOOTSTRAP.md`** — the first-ever meeting, consumed once. Only its `## Cold open` travels on an
  exported card (as `first_mes`); once onboarding finishes the runtime moves the file to
  `soul/onboarded/BOOTSTRAP.done.md`. Restore it from the card or git to run onboarding again.
- **`EXAMPLES.md`** — each `## Example` becomes one `<START>` exchange. The model copies
  demonstrated voice far more closely than described voice, and copies the last examples most, so
  end the set on short everyday replies and put a long answer mid-set to show that reply length
  tracks the moment.
- **`WORLD.md`** — the lorebook. Each `## Entry` is one entry whose first line is
  `keys: a, b, c`; it costs tokens only on a turn that mentions a key.
- **`MEMORY.md`** — relationship memory. Runtime-only and never exported, so a card you hand on
  starts the relationship at zero.

A running character is restarted only if the save moved something her runtime was **built** with —
her name, her voice, her body, or the utility/dream loops. A change to her model, connection
profile, model knobs, mind switch or card text reaches her while she runs: she changes model
mid-conversation and keeps the thread (the SOUL is re-read on every turn).

## The card studio

`/studio/` is where a character is written and where she leaves. Reach it from **Create
character** on the board, or **Edit in studio** in any character's drawer.

It edits card *fields* — name, identity, manner, scenario, greetings, examples, lore, notes —
and writes them back down through `soul.yaml` into the SOUL files, one commit per save. The
right-hand column shows the card that will actually ship: the face, the per-field prompt budget
against the ch. 07 guidance, and what stays on this machine.

![The card studio: editing Yuri's identity, with her face, prompt budget and what stays local.](img/card-studio.png)

In **Manner**, Inner life and Growth describe the character you are writing.
They travel with the card and reach the character's prompts. The **Growth**
tab manages separate block stages. Private questions learned through
[Develop interests](mind.md) stay on this machine.

The sections on the left follow the order in which a character gets written.

| Section | What's in it |
|---|---|
| **Identity** | name, nickname, version, creator, tags, and the locked `Identity` / `History` blocks |
| **Manner** | appearance, manner, optional Inner life and Growth text, the one-line personality register the format wants, and the locked voice law and hard limits |
| **Scenario** | where she is, her setting, the cold open she greets a stranger with, and the return greetings for someone she has met |
| **Examples** | example exchanges — the difference between a model that has heard her speak and one guessing from adjectives |
| **Lore** | lorebook entries, each firing on its own keys |
| **Growth** | how she changes over time: the [blocks](blocks.md) she carries, each stage's gate and the overlay that replaces her manner there, with the preview and the audit. A field an overlay replaces says so beside it |
| **Notes** | `creator_notes`, for whoever imports her next |
| **Face** | her portrait, or any selfie she has taken, or an upload |
| **Body** | which of the house's VRM models and Live2D rigs she wears — not a card field: a body stays on this machine |
| **Selfies** | her own [selfie library](selfies.md#a-library-of-her-own) — the scenes, framings, lighting, moods and wardrobe her camera may compose, and the `tool_hint` the `take_selfie` description carries verbatim |
| **Export** | the options below, and the button |

The **Selfies** section is the one part of the page that isn't a card field: it edits
`data/characters/<id>/selfie.yaml` on its own save, not through `soul.yaml`. Until she has a file
of her own the section shows the shipped library and the first save forks it into hers; *back to
the shipped library* deletes it again. Because the tool's description is built from the merged
rows, what she is offered can never drift from what you wrote there.

The **prompt budget** in the right-hand column is per field, against the guidance in ch. 07 of
[the book](https://yurios.org/book/index.html) — `description` 150–300 tokens, `personality`
40–80, `scenario` 30–60, `first_mes` 80–200, examples spend freely, system prompt and post-history
minimal. It counts what will actually be sent, so a scenario quietly holding two pages of
world-building shows up as a number rather than as a model that has forgotten what you said.

Two more things are worth knowing about:

- **The constitution is locked by default.** `Identity`, `History`, `Voice law` and `Hard limits`
  live in `CONSTITUTION.md`, which [§23](mind.md#self-edits)'s gate forbids *her* from editing.
  It does not forbid you — but it takes a deliberate click, and the commit says
  `studio: edit constitution` so it stands out in `git log`.
- **Grown since she arrived** lists every part of herself she rewrote and you approved, with the
  date and her stated reason. It is read from the Vault's git log, so it is as trustworthy as
  `git log` is.

Creating a character opens on the shape of a working one (from `soul-src`) rather than eight
empty boxes. Nothing exists on disk until you press create; after that she is enabled and
autostarts, because you wrote her and there is nothing to review.

## Optimize with AI

The studio's second button. It sends the whole card to a model you choose and gets back the same
character, re-filed into this format — the backstory out of the identity blob, the world-building
out of the scenario and into lorebook entries, a personality register where the source left one
empty, the jailbreak preamble moved from her persona to the voice law, the source URL out of the
version field and into the notes.

It also takes an instruction, which is the other half of what it's for. Formatting gets fixed
either way; the box is for the character:

> She's too guarded — make her openly devoted and warm to {{user}} from the first line, but keep
> the sharp tongue and the raven-court backstory.

An instruction like that is carried through every field it touches, because a card whose `manner`
says devoted and whose `first_mes` still says wary reads as two different people.

**It re-files; it doesn't invent.** No new backstory, no new relatives, no eye colour the card
never gave her. The one exception is **example exchanges**: only 7 of the 30 sample cards ship
any, and an empty examples field is the difference between a model that has heard her speak and
one guessing from adjectives — so where a card has none, two or three are written, in her
established manner and matching the prose style of her opening message. They may demonstrate a
voice; they may not assert a fact the card doesn't already carry. Where a card *does* ship
examples, the author's are kept verbatim.

**Nothing is saved until you say so.** The model proposes; the dialog shows you a field-by-field
diff of what moved, was filled in, or was emptied; **Apply** puts it in the form as an ordinary
unsaved edit. That's deliberate — a character card is a file from the internet, and the most a
hostile one can do here is propose an edit you then decline.

**Picking the model.** The dialog has the same provider dropdown as the settings panel — LM
Studio, Ollama, OpenRouter, or a raw LiteLLM id — with **browse** listing what that server is
actually serving. Leave the box empty and she's optimised by her own utility model. The choice is
remembered in your browser and never reaches her registry record: which model re-files one card
says nothing about which model she should think with.

**Recommended: a stronger OpenRouter model.** To fix a card that imported badly, pick a large
OpenRouter model such as GLM, Kimi or DeepSeek rather than a small local one. Re-filing a messy
card means reading all of it and deciding where every line belongs, and the bigger models do that
noticeably better. It is a one-off pass that costs a few cents, and it sends the card's text to
OpenRouter, not your conversations. Her own chat model stays whatever you chose.

### It runs in three passes

*Who she is* (identity, history, appearance, manner, personality), then *where she is* (scenario,
greetings, lorebook), then *how she's played* (voice law, hard limits, examples, notes, version,
tags). Each pass sends only the fields that inform its own decisions and asks for only its own
group, and each one sees the draft the previous one left behind.

That structure is not tidiness — it's the only way this works on a model that thinks before it
answers. A reasoning model spends its `<think>` tokens out of the same window as its reply, and
one call carrying a whole card leaves it nothing to answer with. Measured on gemma-4-12b: a
single-call attempt spent all 2,873 available tokens reasoning and returned an empty string. Split
into passes, with a 32k window, all three land.

If a pass fails, the ones that worked are still yours — the dialog shows the diff, and names the
failed passes underneath with the reason.

The dialog watches the run rather than sitting still: the route streams a line per pass, and you
see which of the three is outstanding, what each one moved when it lands, and a clock that keeps
ticking. A retry is named where you can see it, because it roughly doubles that pass and a timer
that runs twice as long with no explanation is what makes people close the tab. Closing it *does*
stop the run — there is no point burning tokens for a pane nobody is reading.

### If it comes back empty

Almost always the window, not the model. Local runners load a model with a per-model default
context that's usually far below what the model supports — LM Studio's is often 8k — and the
optimiser says so with the numbers:

> the model thought for 6,293 tokens and had none left to answer with. It stopped at 8,192 tokens,
> of which this card's prompt was 1,896 — that is the context window it was loaded with, not the
> model's limit.

Raise it (`CONTEXT_LENGTH` in the settings panel, or the model's own load config) and run again.
A cut-off answer is salvaged down to the fields the model finished rather than thrown away, and
the dialog tells you it was partial.

Expect a few minutes on a local model — three passes, each thinking first. A hosted model is
considerably faster.

### Benchmarking it

```
python scripts/bench_cards.py ~/cards                       # the importer alone
python scripts/bench_cards.py ~/cards --optimize --model openrouter/…
```

Runs a whole folder through the real import path and scores which fields came out filled, plus
the house-style faults that survive (a scenario carrying world-building, a personality that is a
paragraph, an identity that is still a wall). One card tells you nothing; thirty tell you that
`Appearance` is empty on four of them.

## Exporting a character

Use **Export PNG** in the dashboard drawer or the studio, or
`GET /api/characters/<id>/export` for the defaults. The dashboard shows any passages
that need your review before sharing, then downloads the PNG after you confirm.
You get a card carrying both a V2 (`chara`) and a V3 (`ccv3`) chunk, so it opens anywhere cards
open, plus a `yurios` block so it re-imports here with full fidelity — see
[the card format](card-format.md).

**What travels:** her portrait or a selfie you pick, her identity, persona, scenario, greetings,
examples, lore and creator notes — including everything she has grown into since you met — and
the design of every [block](blocks.md) she carries, never where she stands in one.
**What never travels:** `USER.md`, relationship memory, the episodic journal, consolidated facts,
her goals, her world model, the corpus, traces, the tool audit, and every credential.

Sharing her is sharing who she is, not who you are. A card starts the relationship at zero.

### When the export refuses

Two different refusals, and the studio renders them differently:

- **`leak`** — a credential (an API key, a token) is in the card. Not overridable: the dialog
  shows which field and line it is on, with the key itself redacted; take it out and export again.
- **`review_required`** — something that never leaves this machine matched the card: your own
  name, text from a private surface, or a passage in her soul files that also appears in one.
  Each match is listed with the card field it is in (`description`, `soul/PERSONA.md`,
  `blocks/slow-burn/BLOCK.md`, …), the line, and the words around it with the match marked.
  A name is often an ordinary word too — `grant`, `will`, `rose` — and a grown companion
  legitimately carries things she learned about you and you approved at the gate; the machine
  cannot tell either from a real leak, so it stops, shows you where each one is, and asks once.
  Confirm to export anyway, or edit that file and export again.

The one-click route fails closed for both, which is deliberate: an unacknowledged match that
merely warned would ship silently.

### Options

| Option | Default | What it does |
|---|---|---|
| Card format | `V3 + V2` | `V2 only` drops V3-only fields and lorebook decorators |
| Carry her soul files | on | the verbatim SOUL in the `yurios` block — off makes a re-import lossy |
| Credit YuriOS in the notes | on | a paragraph in `creator_notes` and a `yurios` tag; never her persona |
| Include dates | on | off writes `0` for both timestamps — a modification date is a disclosure |
| Face | her portrait | or any selfie, or an upload; original dimensions by default, with optional padding or cropping to 512×768 |

## Loop switches

Each character carries four switches, independent of the house defaults:

| Switch | Effect |
|---|---|
| `mind` | her always-on tick loop. Toggling it takes effect live, with no restart |
| `utility` | the off-hot-path model work: fact extraction, summarisation |
| `dream` | nightly consolidation |
| `hands` | may she reach for a tool unasked. Live, no restart. In series with the house switch `MIND_TOOLS_ENABLED` — with that off, the tile control is inert |

One companion can be a fully autonomous mind while another stays reactive-only. `utility` and
`dream` are wired at construction, so changing them restarts her runtime. `mind` and `hands` do
not. See [The mind → her hands in the loop](mind.md#her-hands-in-the-loop).

## Connection profiles

`data/connections.json` holds named profiles — `{name, backend, endpoint, api_key_env}`. A
profile says *where* a model is reached and *which environment variable* holds the key; it never
contains a secret. Keys stay in the host `.env` and are read by name.

Profiles are host-owned security grants. Their endpoints must be HTTP(S) URLs without embedded
credentials, queries, or fragments. Custom credential variables must use the dedicated
`YURIOS_MODEL_API_KEY_*` namespace; hosted OpenRouter may use `OPENROUTER_API_KEY`. This prevents a
profile from selecting unrelated process secrets.
A character can select a profile by name but cannot submit an endpoint or key-variable name of her
own. In particular, `OPENROUTER_API_KEY` is never paired with or sent to a custom endpoint; an
authenticated custom profile uses its own named variable as one endpoint/credential pair.

You never have to edit either file by hand. In a character's **Settings** on the switchboard,
**Edit connection** and **New connection** sit beside the profile picker: give the server address
and, for a server that requires one (LM Studio with "Require API key" on, a hosted gateway), its
API key: either one already in `.env` under a `YURIOS_MODEL_API_KEY_*` name (picked by name; the
value is never shown), or a new one, which the host writes to `.env` as
`YURIOS_MODEL_API_KEY_<PROFILE>` and never shows again. It points the profile at it, moves every running character
on that profile onto it at once, and then asks her server for its model list, so a wrong key
shows up there rather than on her next turn. A profile is shared: a key saved on `default` reaches
every character who uses `default`. On LM Studio's house address the first choice is the house's
own key, `LMSTUDIO_API_KEY`, by name. A saved key that no other profile uses has **Forget this
key**, which takes its line out of `.env`. A profile nobody uses can be deleted from the same dialog.

You rarely need that dialog for a key, though. Wherever you browse a server's models for her — her
own brain settings in any room, her settings page, the studio's optimize picker — a server that
answers "API key required" asks for it right under **browse**: pick a key already saved on this
machine, or paste a new one, and press **use key**. It goes to her connection profile (and so to
everyone sharing it), and the model list appears in the same step. Browsing on the House settings
page saves the house's own key (`LMSTUDIO_API_KEY` and its kind) the same way.

Each character binds to a profile by name. On a first run with no file, the host seeds `default`
and `legacy-default` from your existing `.env` route, so an upgraded single-companion install
already points at something that works.

Her record overrides the host default **field by field** — chat model, utility model, TTS/STT
backend, voice register, body backend, avatar model. A blank binding means *inherit*, which is
what lets one `.env` still configure a house. See [Models](models.md) for what those routes are.

## One outside account, one character

Telegram's `getUpdates` is exclusive per bot token: two characters on one bot would fight over
its updates and neither would be reachable. So each companion gets her own @BotFather bot, named
with her registry id upper-cased — `TELEGRAM_BOT_TOKEN_MIA`, `TELEGRAM_CHAT_ID_MIA`.

The gear in *her own room* edits exactly that pair and nobody else's, so pasting a token there
can never take over another companion's chat. Full detail in [Channels](channels.md#telegram).

## Snapshots, backups and restoring

A card is who she is. A **backup** is all of her: her Vault and its git history, memory, journal,
dreams, corpus, traces, tool log, selfies, the pictures you sent her, her registry row (models,
voice, loops, lifecycle), and any body she wears that you uploaded to the house library. It is one
`.zip` file. Her `.env` keys (Telegram and the like) are left out, because they are secrets. Her
connection profile is carried by name.

All of this is on the **Backups** tab of her drawer on the switchboard:

- **Take snapshot** keeps that file on this node, under `data/snapshots/<id>/`. Snapshots outlive
  an archive or a purge, so a character you deleted can still come back.
- **Download backup** writes the same file and hands it to your browser as a download.
- **Clone** copies her under a new name on this node (see below).
- Each snapshot can be **rolled back to**, which puts her back in place, or **restored as a copy**
  beside her. You can also download or delete it. Rolling back and deleting both take a second
  click to confirm.

If she is running while the copy is taken, she pauses and then comes back.

**Restore** in the switchboard's header brings a character back. You can upload a backup file,
restore an archived character, or restore a snapshot of someone no longer on the board. An
uploaded file is read first and you are shown what it holds. It is read back whole before that
answer: every file is checked against the checksum list the backup carries, so one that was
damaged in transit or changed by hand is refused before anything is restored, and the dialog says
"all N files match their checksums". A backup made before checksums existed still restores; the
dialog says it was checked by its zip CRCs only. The checksums catch damage and edits, but they
are not a seal: anyone who can rewrite the file can rewrite its list too. If a character with that id already
lives here, you get two buttons: **Replace** her, or **Restore as new**. Replacing her never
deletes her: what she was goes to the archive first, so the replace is one unarchive away from
being undone. A backup restored from a file arrives **under review**, the same as an imported
card. Approve her on the board to start her. A snapshot this node took comes back with the
lifecycle it had.

The full rules, including the limits on an uploaded file, are in SPEC §29.8.

## Archiving, cloning and purging

Three different acts, deliberately:

- **Archive** stops her runtime and renames her root to `data/archives/<id>-<timestamp>`. Her
  files survive; she leaves the board. The folder carries `archive.json` — a snapshot of her
  registry row — so `POST /api/archives/<name>/restore` (or `yurios character unarchive`) can put
  her back with the same models, loops and lifecycle. If the registry commit fails, the rename is
  rolled back.
- **Clone** (`POST /api/characters/<id>/clone`, `yurios character clone`) copies the whole
  companion — Vault, memory, journal, dreams, selfies — under a new id. Export + import is the
  identity-only duplicate.
- **Purge** is two-phase: prepare a short-lived high-entropy challenge, then send it once in the
  JSON body of the DELETE. The root is first atomically renamed under `data/.purging/`; only then
  is the registry committed and the tombstone removed. A registry failure restores both the root
  and a previously running runtime. A failed final cleanup leaves an unregistered tombstone for
  safe manual recovery instead of exposing a half-deleted active character.

The terminal is a first-class client of these same routes — create, import, approve, export,
clone, archive, unarchive, start, stop, get/set — with working examples in
[Command line](cli.md).

Nothing else in YuriOS deletes a character root.

## Migrating from 0.1

On the first 0.2 start, the legacy roots — `VAULT_DIR`, `corpus/`, `traces/`, `tool-logs/`,
`selfies/` — are assembled into a registered character under `DATA_DIR`, before any mind wakes.
The originals are **copied, never moved**, and stay untouched as your backup.

Run it explicitly if you'd rather watch:

```bash
python -m yurios.migrate --check      # validate and report only
python -m yurios.migrate --dry-run    # show the migration without writing
python -m yurios.migrate              # do it
python -m yurios.migrate --data-dir /somewhere/else
```

The migration assembles the character in a staging directory on the same filesystem, makes it
visible with one rename, and writes `layout.json` **last** — that marker is the durable record
that it finished, so an interrupted run is a no-op you can simply run again.

It refuses rather than risks. Symlinked or unreadable legacy trees, an invalid `soul.yaml`, an
unsupported `vault_format`, a registry rooted at a different `DATA_DIR`, a colliding destination,
or a Vault git repository it can't commit all abort with an explanation and no partial character.
A legacy Vault that is a git repository keeps its history and gains one migration commit.

A migrated Yuri who has no portrait gets the shipped default one — once, and only when the file
is absent. A portrait you replaced, or one the forge rendered, is hers and is never overwritten.

## Adding a second companion

1. Get her card (or export one from a companion you already have).
2. Import it on the board, and read her profile.
3. Save the profile to accept the review — she starts.
4. Optionally give her her own model (profile drawer), her own bot
   (`TELEGRAM_BOT_TOKEN_<ID>` in `.env`), and her own body.

She gets her own Vault, her own memory, her own goals and her own journal from the first tick.
Nothing is shared but the house.
