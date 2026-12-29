# YuriOS documentation

Everything about running, configuring and extending YuriOS. The [README](../README.md) is the
short version; [`SPEC.md`](../SPEC.md) is the normative specification these pages describe in
plain language. Where the two disagree, the SPEC wins — and that is a bug worth reporting.

## Experimental — and it can spend

Start in **Chat only**. Review the [three activity modes](getting-started.md#2-give-her-a-brain)
under **House settings → Overview → Privacy and background activity**. Requested
replies, summaries, independent calls, embeddings, web searches and images
can involve different services. Check each permission and the provider’s
billing page. **Pause background work** persists until resumed. **Quiet until
morning** leaves approved work running.

This is a reference implementation of *initiative*, not a hardened product. Much of the autonomous
half is new and still moving: the tick loop, DREAM, self-edits, [her desk](mind.md#her-desk-and-her-skills),
[the shelf](mind.md#the-shelf-drop-folder-rag), and above all [the web hands](tools.md#web_search-read_page-and-research).
Expect rough edges, expect the shape of it to change between releases, and meet it with a local
model first.

**The reading is the expensive part.** `research` answers the conversation in milliseconds and
then keeps going on its own for as long as it takes — searching, fetching pages, and reading each
one. A long document is a model call per passage plus an embedding per chunk: dozens to hundreds
of calls, over half an hour, from one sentence you said in passing. On a local model that is fan
noise. On a metered API an approved run can incur charges without asking again for each page.

What stands between you and that:

- **`SEARCH_BACKEND=off` is the default.** Until you turn it on, the three web hands are not
  advertised to her at all — she can't call what she can't see.
- **`MIND_DAILY_TOKENS` stops her own thinking, not your spending.** Once the day's tokens are
  gone, her goals, free time and nights make no more model calls until midnight. It counts tokens
  rather than money, a model on this machine isn't counted unless `MIND_COUNT_LOCAL_TOKENS` is
  on, it never gates conversation, it does not abort a read already in flight, and
  it does not stand between a tool call and the run it starts.
- **The inner-life tab is the meter.** Every run, the document being read right now, its passage
  and model-call counts, and a stop button that keeps what she has already read.
- **`RESEARCH_MAX_CALLS=100`** caps estimated model calls admitted to one run; pages that do
  not fit wait unread on the shelf. `RESEARCH_MAX_PAGES` and `TOOL_RATE_RESEARCH` also bound
  how far one run and one minute can reach.
- **The underlying tool switches also apply**. Their defaults are `MIND_TOOLS_ENABLED=true`,
  `MIND_TOOL_ALLOWLIST=*`, and each character's `hands` switch is on by default. The
  guard still checks the backend, budget pressure, cooldown, rate limit, and daily cap
  before dispatch. To restrict her, set an explicit `MIND_TOOL_ALLOWLIST` or turn off
  the house or character switch. `yurios settings MIND_TOOL_ALLOWLIST` lists this
  build's hands and their backend status; the settings panel renders the same list as
  tick-boxes. A narrower starting allowlist is her desk alone:
  `write_note,append_note,read_note,list_notes`.

For autonomous calls, the numbers that stop a runaway night are different from the
estimates above, because they are *preconditions* checked before dispatch:

- **`MIND_TOOL_CALLS_PER_DAY` (64) is a cap, not a governor.** It is checked before the call
  and it refuses. `MIND_TOOL_PRESSURE_CEILING` (0.5) does the same thing with the budget:
  over it, the expensive hands — `research`, `read_page`, `web_search`, the cameras — are
  simply not offered.
- **The same call is refused for hours.** A persistent fingerprint ledger survives restarts,
  so "she re-dispatched the same research every tick all night" cannot happen.
- **Her buckets are not your buckets.** The mind gets its own rate limits
  (`TOOL_RATE_MIND_*`), so a busy night cannot leave your morning request denied.
- **Nothing she makes this way is sent to you.** It goes on her shelf, in her gallery, or on
  her desk. Whether you ever hear about it is the same reach-out gate as everything else,
  with the same quiet hours and the same daily cap.
- **`tool-logs/calls.jsonl` marks every one of them `mind_tool`.** "What did she do at 4am"
  is a file you read, not a vibe — and the switchboard's fourth toggle revokes her hands
  before her next tick, without restarting her.

If you point her at a paid API — chat, utility or embeddings — set a spend limit with the provider
as well. For the first few days, watch the numbers on the inner-life tab.

## Start here

| Page | What's in it |
|---|---|
| [Getting started](getting-started.md) | Install, first run, and the first ten minutes with her |
| [Installation](installation.md) | Every install path, the extras table, the doctor, and WSL |
| [Command line](cli.md) | `yurios` as a first-class client: settings, characters, chat, camera, dreams |
| [Models & connections](models.md) | Direct GGUF, LM Studio, Ollama, OpenRouter, supported LiteLLM routes, embeddings, context |
| [Configuration](configuration.md) | The complete `.env` reference, group by group, and the settings panel |

## Features

| Page | What's in it |
|---|---|
| [In the room](conversation.md) | Reply length, another reply, the conversation controls, questions she is waiting on you for, Together |
| [Memory](memory.md) | Check what she remembers about you, correct it, keep fiction apart, make a request temporary, forget |
| [Characters](characters.md) | The switchboard, importing and writing cards in the studio, per-character storage, connection profiles, migration |
| [Bodies](bodies.md) | The VRM body, her home World, Live2D, the transparent desktop window |
| [World engine](world-engine.md) | The 3D Worlds she lives in: the engine, the Node process, residents, world hands, authoring |
| [Voice](voice.md) | Ears, voice and turn-taking: faster-whisper, kokoro, Qwen3-TTS, GPT-SoVITS, silero |
| [Selfies](selfies.md) | Her camera: OpenRouter, local SDXL, Krea 2, Anima, choosing and downloading a checkpoint from Civitai or Hugging Face, the template library, provenance |
| [Tools](tools.md) | Every built-in and third-party MCP call, the guard, the audit log |
| [The mind](mind.md) | The tick loop, activity states, the two gates, goals, DREAM, her hands in the loop, the shelf, self-edits, the debug page |
| [Blocks](blocks.md) | How she changes over time: authored arcs like slow-burn, overlays by stage, gates, who decides, the library |
| [Channels](channels.md) | The web page, the terminal client, Telegram, and what's planned |

## Reference

| Page | What's in it |
|---|---|
| [HTTP & event API](api.md) | Every route, the SSE event bus, the voice websocket |
| [The card format](card-format.md) | The V3 card YuriOS writes, the `yurios` block, and what is never on it |
| [Architecture](architecture.md) | The packages, the seams, the file layout, running the tests |
| [Security](security.md) | Local and remote access, the owner token, uploaded backups, advisory scans |
| [Troubleshooting](troubleshooting.md) | She's silent / she won't start / the room is black / turns fail |

For contributors, two generated indexes (regenerate, never hand-edit):
[SPEC → code](spec-map.md) (`scripts/spec_map.py`) and [module → tests](test-map.md)
(`scripts/test_map.py`). `tests/test_docs_reference.py` checks these pages against the build:
every config key, route and event type is listed, every stated default is the shipped one, every
`§n` resolves, and this index links every page.

## Background

- [White paper](whitepaper.md) — the design argument, at length.
- [`SPEC.md`](../SPEC.md) — the normative specification. Section numbers (`§7.6`) are stable and
  cited from the source.
- [`PROVENANCE.md`](../PROVENANCE.md) — where subsystems came from.
- [Changelog](../CHANGELOG.md) — what changed in each release.
- [Licenses](../THIRD_PARTY_NOTICES.md) — the components and assets YuriOS ships, and their
  licenses. A packaged build lists everything it carries.
- [Building Agentic Waifus](https://yurios.org/book/index.html) — how she was built, chapter by
  chapter.
