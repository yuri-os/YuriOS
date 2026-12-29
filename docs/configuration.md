# Configuration

Every knob lives in `.env` at the project root, is typed
(`yurios/world/config.py` → `yurios/desktop/config.py` → `yurios/app/config.py`), and is read
**once at boot**. The installer creates `.env` from the annotated `.env.example`. For manual
installation, run this inside the installed environment from the project root.

```bash
python -m yurios.private_state
```

Every knob has a default, and **the default stack needs no cloud key**. After local model weights
have downloaded and cached, it can run offline; a fresh install still needs network access for
first-use Hugging Face and model downloads.

Config is read once, so a change takes effect on the next restart. The settings panel and
`yurios settings` both say so out loud after a save rather than pretending to hot-apply.
`USER_NAME` is the exception: saved from the switchboard or the settings page, every running
character calls you by it from her next line.

A knob here is the **house default**: every character inherits it unless her own record overrides
that field. Her brain settings are the exception to the restart rule — see
[her own brain](#her-own-brain) below.

## From the terminal

The same table, no browser. Every knob this build declares is on it (secrets print as
`configured` / `not configured`, never the value):

```bash
yurios settings                       # common knobs + whatever this install changed
yurios settings --all                 # every one
yurios settings --group room          # one group (any part of its name)
yurios settings RAIN_INTENSITY        # one key, with help
yurios settings RAIN_INTENSITY=0.4
yurios settings --unset RAIN_INTENSITY
yurios restart                        # she reads .env at boot
```

A closed vocabulary (`MIND_TOOL_ALLOWLIST`, backend enums) prints the legal names under the
value. Per-character model and loop overrides are **not** `.env` — `yurios character set yuri
model …` and `yurios character set yuri mind false` write her registry row and apply live.
Full command reference: [Command line](cli.md).

## The settings panel

The gear in every room opens a form over these same `.env` keys. One schema drives the form *and*
validates the POST, so the two can never disagree; values are read from the live config, so you
always see the effective setting; and writes are surgical — only changed fields, upserted line by
line, so the comments in your `.env` survive.

Secret controls are write-only: the API reports `configured: true` but never returns the value.
Leaving one blank preserves it, typing replaces it, and the separate remove action clears it. A
field the running build has no knob for is dropped rather than shown dead, and a key that differs
per companion (her Telegram pair) resolves to *hers*. The panel is available on loopback or to an
authenticated remote owner. A few settings that choose programs to run are
[locked on other devices](#programs-that-run-on-this-computer) unless you allow it.

Groups: Brain · Embeddings · Storage · Server · Speech-to-text · Text-to-speech · Turn-taking ·
The loop · Channels · Desktop window.

## Her own brain

Above the `.env` groups, the same dialog carries a panel that is **hers**: chat model, utility
model, endpoint, the environment variable her API key is read from, the two reasoning switches,
temperature, the reply cap and the context window. Leave a field empty and she inherits the house's
— the placeholder tells you what that is.

The difference that matters: **these apply immediately**. Save while you are talking to her and the
next thing she says comes from the new model, in the same session, with the same memory and mind.
Nothing restarts, nothing is lost. (A local model that isn't loaded yet is pinned in the
background, so that first turn may be slow.)

The values live in her registry record (`data/characters.json`), not in `.env`, which is what lets
two companions on one node run two different models. The key itself is never stored — only the
name of the variable holding it. The same fields are on the switchboard's profile drawer.

## Brain

| Key | Default | |
|---|---|---|
| `CHAT_MODEL` | `NONE` | her reply voice; select a model on the first-run page or with `yurios configure` |
| `UTILITY_MODEL` | `NONE` | summaries, extraction, DREAM — the configurator normally sets it to the selected chat model |
| `LMSTUDIO_BASE_URL` | `http://localhost:1234/v1` | the LM Studio server behind `lm_studio/…` |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | routes `ollama/…` and lists your pulled models |
| `OPENAI_COMPATIBLE_BASE_URL` | *(empty)* | any other OpenAI-compatible server or gateway, for `openai_compatible/…` |
| `OPENAI_COMPATIBLE_API_KEY` | *(empty)* | that server's key; sent to `OPENAI_COMPATIBLE_BASE_URL` alone |
| `OPENROUTER_API_KEY` | *(empty)* | needed for `openrouter/…` routes and hosted selfies |
| `LMSTUDIO_API_KEY` | *(empty)* | only for an LM Studio server with *Require API key* on; sent to `LMSTUDIO_BASE_URL` alone |
| `LMSTUDIO_PRELOAD` | `true` | load + pin her models at boot; stops LM Studio's JIT eviction thrash |
| `LMSTUDIO_LOAD_TIMEOUT_S` | `600` | only has to cover a cold load off disk |
| `MODEL_SERVER_AUTOSTART` | `true` | start a local LM Studio (through `lms`) or Ollama (`ollama serve`) that isn't running — at boot, and from the room's banner when it says the server is down. `false` = only report it |
| `CONTEXT_LENGTH` | `32768` in `.env.example`, `0` in code | her context window in tokens; `0` = the provider's default |
| `CHAT_THINKING` | `true` | the reply's `<think>` pass. Skipped anyway while a room's voice is unmuted, so speech stays real-time |
| `SAVE_CHAT_REASONING` | `true` | keep each reply's expandable reasoning with the conversation. `false` keeps only the latest 100 in memory, hides earlier saves, and leaves the training corpus unchanged |
| `CHAT_REASONING_EFFORT` | blank | `low`, `medium`, or `high` when reply thinking is enabled; blank uses the provider default |
| `UTILITY_THINKING` | `true` | on: it runs off the hot path, where quality beats latency |
| `UTILITY_MAX_TOKENS` | `10048` in `.env.example`, `2048` in code | room for the `<think>` block *and* the JSON answer |
| `MAX_REPLY_TOKENS` | `8192` | a ceiling, not a target — a reasoning model's thinking is spent inside it |
| `REPLY_LENGTH` | `natural` | `terse` · `brief` · `natural` · `full` · `expansive` — how long she aims to answer (SPEC §38). The house default; each character keeps her own, which the room's shorter/longer buttons move live |
| `GOALS_IN_PROMPT` | `12` | newest N of her open goals in every reply's prompt; `0` turns the block off |
| `TEMPERATURE` | `0.9` | |

### Pictures you send her

The mirror of her camera: whether **you** can show **her** something. See
[Models](models.md#can-she-see-pictures).

| Key | Default | |
|---|---|---|
| `CHAT_IMAGE_INPUT` | `auto` | `auto` asks the provider at boot, or once you allow online replies; `on`/`off` override it |
| `CHAT_IMAGE_MAX_PX` | `1024` | the long side every sent picture is re-encoded down to |
| `UPLOAD_MAX_BYTES` | `12000000` | what `POST /api/uploads` accepts, before the re-encode |
| `UPLOAD_KEEP` | `200` | newest N kept on the shelf; older ones pruned on save |

### Direct GGUF

| Key | Default | |
|---|---|---|
| `GGUF_FALLBACK` | `true` | use llama.cpp for an unavailable `lm_studio/…` route |
| `GGUF_REPO` | *(empty)* | the Hugging Face repository for an id that cannot name one (an `lm_studio/…` fallback); a `gguf/owner/name` id always wins |
| `GGUF_QUANT` | `Q4_K_M` | the quant a `gguf/` id without `:quant` fetches — the matching filename suffix |
| `GGUF_CACHE_DIR` | `./models` | Folder for direct GGUF files. Leave blank to use the Hugging Face Hub cache for downloads, free space checks and offline model records. |
| `GGUF_CONTEXT_LENGTH` | `0` | inherit `CONTEXT_LENGTH`; llama.cpp otherwise uses 8192 |
| `GGUF_N_GPU_LAYERS` | `auto` | sized when the model loads, from the file's header and the card's free memory, then proven by the preflight; `-1` all layers, `0` CPU only, or a number |
| `GGUF_N_THREADS` | `0` | let llama.cpp choose automatically |
| `GGUF_FLASH_ATTN` | `true` | efficient KV cache; required for Gemma 4 at a long context |
| `GGUF_PROMPT_SNAPSHOT_MB` | `1024` | Maximum live snapshot buffers per GGUF context in MiB, including during replacement (SPEC §2.4). Restoring a shared prefix saves reading it again after a tick or utility call. A YuriCore state at 5,000 tokens takes about 200 MiB. Set `0` to disable snapshots. |
| `GGUF_READ_AHEAD` | `true` | read her next prompt into those snapshots while the model is idle: at start, when a room opens, and after her notes change. A first reply then starts in seconds, not after the whole prompt is read. It stops the moment you write. `false` saves the GPU time |

Full explanation: [Models & connections](models.md).

## Memory & embeddings

| Key | Default | |
|---|---|---|
| `EMBED_BACKEND` | `sentence_tf` | `sentence_tf` (in-process) · `lm_studio` · `ollama`; OpenRouter embeddings are not supported |
| `EMBED_MODEL` | `BAAI/bge-small-en-v1.5` | must match the backend |
| `EMBED_DIM` | `384` | must equal the model's vector width |
| `RAW_WINDOW_TURNS` | `6` | raw messages kept in-prompt |
| `RETRIEVAL_K` | `6` | recalled memories injected |
| `RETRIEVAL_MIN_SIM` | `0.25` | drop below this cosine similarity |
| `HALF_LIFE_DAYS` | `30` | recency-decay half-life |
| `SUMMARY_EVERY_N` | `8` | summarise cadence, in turns |
| `SUMMARY_BUDGET_TOKENS` | `300` | |
| `LOREBOOK_BUDGET_TOKENS` | `400` | |
| `KNOWLEDGE_K` | `3` | shelf chunks injected per turn — `0` turns the slot off |
| `KNOWLEDGE_MIN_SCORE` | `0.05` | hybrid-score floor, below which a chunk is noise |
| `KNOWLEDGE_BUDGET_TOKENS` | `900` | ceiling on the knowledge block |
| `SYSTEM_BUDGET_TOKENS` | `8000` | overflow ceiling for the system block |

`RETRIEVAL_K` and `KNOWLEDGE_K` are the two retrieval slots, and they are separate on purpose:
memory cites a conversation turn, knowledge cites a document and a character span. Everything
that reaches the shelf goes through the second one — a file you dropped in
`vault/knowledge/reference/`, a page she read with `read_page`, a `research` run — so raising
`KNOWLEDGE_K` widens all three at once. Keep it small: a chunk is a paragraph, so three of them
already outweigh every recalled memory put together, and on overflow knowledge is the first
thing dropped after the example voice.

Changing the backend, model or dimension re-indexes the Vault from its `.md` files automatically.
See [Models & connections](models.md#switching-embedding-backends) for compatible LM Studio and
Ollama settings.

## Storage

| Key | Default | |
|---|---|---|
| `DATA_DIR` | `./data` | the host's character tree — see [Characters](characters.md#where-a-character-lives) |
| `VAULT_DIR` | `./vault` | legacy import source; changing it does not move an existing character's Vault |
| `SOUL_SRC` | `./soul-src` | legacy SOUL source used while seeding or importing |
| `CORPUS_DIR` | `./corpus` | the raw conversation log — outside the Vault, append-only |
| `TRACE_DIR` | `./traces` | tick traces, latency traces, context history |
| `TOOL_LOG_DIR` | `./tool-logs` | the tool audit |
| `SELFIE_DIR` | `./selfies` | her photos + the provenance ledger |
| `UPLOAD_DIR` | `./uploads` | pictures you sent her — a separate shelf, not her gallery |
| `USER_NAME` | `you` | Optional name or nickname shared by all companions. When the value is still `you`, the switchboard offers to set it. **Skip for now** leaves the setting unchanged. Saving a name applies it immediately to new prompts and `{{user}}`. |
| `COMPANION_NAME` | `yuri` | the fallback name for a bare single-companion install (the chat header, the `hello` event); every registered character uses her own |
| `UTILITY_ENABLED` | `true` | the off-hot-path model work |
| `DREAM_ENABLED` | `true` | nightly consolidation |

Under the 0.2 host, active character paths are set from the registry under
`DATA_DIR/characters/<id>/`. The other path values above are standalone defaults or legacy sources
used by migration; they do not relocate an existing registered character.

### Her records

Every record *about* her rotates to a single `.1` generation at its cap and then goes — an
always-on mind writes these forever, so the cap is the difference between a log and a leak. See
[Architecture → the Vault](architecture.md#the-vault).

| Key | Default | |
|---|---|---|
| `MIND_TRACE_MAX_BYTES` | `2000000` | `traces/ticks.jsonl` |
| `MIND_ACTIVITY_LOG_MAX_BYTES` | `512000` | `traces/activity.jsonl` (state transitions) |
| `MIND_SIGNAL_MAX_BYTES` | `2000000` | `traces/signals.jsonl` |
| `MIND_PROMPT_LOG_MAX_BYTES` | `32000000` | `traces/prompts.jsonl` — whole prompts, so it is the big one |
| `TOOL_LOG_MAX_BYTES` | `2000000` | `tool-logs/calls.jsonl` |
| `MIND_PROMPT_CAPTURE` | `true` | keep every assembled prompt for the mind debug page's context view. `false` = no prompts on disk. A captured prompt holds `USER.md` and recalled memories verbatim |
| `MIND_PROMPT_MAX_CHARS` | `200000` | longest single message kept inside a captured prompt |

### The night's budgets

| Key | Default | |
|---|---|---|
| `MIND_DREAM_TICK_TOKENS` | `40000` | one DREAM tick's allowance, shared by the roster in priority order |
| `MIND_DREAM_RESEARCH_TOKENS` | `120000` | the research lane's own allowance — a night of reading the web is an order of magnitude past a diary entry, so it is billed apart or it eats consolidation |
| `MIND_DREAM_RESEARCH_SEARCHES` | `8` | house ceiling on one research job's searches in a night |
| `MIND_DREAM_RESEARCH_PAGES` | `6` | …and on the pages it opens |
| `MIND_DREAM_RESEARCH_STEPS` | `16` | …and on the rounds it gets before it must write |

The three ceilings are the house's. A job file in `vault/dreams/` may ask for less and never for
more — the same two-switch rule that stops a file switching on a camera the house doesn't have.
A `kind: research` job also needs `SEARCH_BACKEND` to be something other than `off`, or it is not
in the night's list at all.

What a night *actually* costs is mostly her hands, not the tick budget. A job in her own voice may
read notes, search or reach for the camera before it answers, and every one of those rounds resends
the whole conversation so far — so a chain's cost grows with the square of its length. The dial is
`max_hands:` in that job's file: `0` is none, and leaving it out means `TOOL_MAX_CALLS_PER_TURN`,
which is also the most a file may ask for. `diary` and `strategy` ship with `4`, and she is told
how many she has left after each one.

The same arithmetic applies by day. A goal step chains up to `MIND_GOAL_MAX_HANDS` (**8**, never
past `TOOL_MAX_CALLS_PER_TURN`) — and that matters at night too, because the stock-take files goals
and the next tick works them under this cap, not the job's.

## Server

| Key | Default | |
|---|---|---|
| `HOST` | `127.0.0.1` | keeps her local-only; a non-loopback value refuses to start without `OWNER_TOKEN` |
| `PORT` | `8768` | chosen to dodge the local-AI stack's defaults |
| `OWNER_TOKEN` | generated by the installer | 32+ character owner secret required for remote access |
| `REMOTE_HOST_COMMANDS` | `false` | let a signed-in owner on another device change the settings that choose which programs run here. **Less secure**: [read this first](#programs-that-run-on-this-computer) |

To sign in, open the dashboard from the tray or run `yurios pair --url http://localhost:8768`
in a private terminal while she is running. The link works once, within ten minutes. This command
also creates a token for an older tokenless installation.
Use `yurios pair --new` to revoke existing sessions.

Once configured, the token protects pages, APIs, SSE streams and WebSockets on every bind,
including loopback. Opening the
site in a browser shows a login form that exchanges it for an HttpOnly, `SameSite=Lax` session
cookie that outlives the browser (rotation is what revokes it, not expiry). API clients send `Authorization: Bearer <token>`; terminal chat accepts the safer
`YURIOS_OWNER_TOKEN` environment variable. Cross-site browser origins are rejected in both local
and remote modes.

The token is authentication, not transport encryption. Prefer Tailscale or an SSH tunnel. If a
reverse proxy exposes YuriOS beyond a trusted private network, terminate TLS and authentication at
that proxy; YuriOS intentionally does not own public certificates or Internet-facing TLS.

Tailscale Serve can publish the default loopback bind without changing `HOST`:

```bash
tailscale serve --bg http://127.0.0.1:8768
```

Open settings through the resulting `https://<node>.<tailnet>.ts.net` address before showing the
pairing panel. The generated QR uses that HTTPS origin. `yurios pair --url
https://<node>.<tailnet>.ts.net` does the same from the terminal.

Generate an `OWNER_TOKEN` before enabling Serve or any reverse proxy, even when `HOST` stays
loopback. Serve forwards the tailnet peer in `X-Forwarded-For`. For other proxies, replace
client-supplied forwarding headers with values set by the proxy. A tokenless installation is for
direct local access only. YuriOS cannot distinguish a headerless loopback proxy from a direct
local client.

### Programs that run on this computer

`MCP_SERVERS` and the MCP servers page, `YURIOS_NODE_BIN`, `TRELLIS_PYTHON` and `TRELLIS_SETUP`
choose programs that run on the computer YuriOS runs on. From a phone, another computer, Tailscale
or a reverse proxy you can see them, but they are locked. Every other setting saves as usual.

To change one without unlocking anything, do it on that computer:

- open `http://localhost:8768/settings/` there;
- with no screen on it, run `ssh -L 8768:127.0.0.1:8768 you@that-computer` and open the same address
  on the device you are using; or
- run `yurios settings KEY=value` there, over SSH if you like.

To unlock them for every device you sign in on, run this on that computer:

```bash
yurios settings REMOTE_HOST_COMMANDS=true
yurios restart
```

It is also on House settings → *Access*, where it can only be turned on from that computer.

**Why it is less secure.** Off, somebody who gets your owner token or picks up a phone you paired
can reach her, her memories and your settings. On, they can also run any program on that computer
as you, which means reading or deleting your files. A paired device stays signed in until the token
changes, and over plain `http://` others on the network can read the token. Use Tailscale or HTTPS,
and set it back to `false` and restart when you no longer need it. `yurios pair --new` signs every
device out.

## Voice

| Key | Default | |
|---|---|---|
| `STT_BACKEND` | `faster_whisper` | `faster_whisper` · `fake` |
| `STT_MODEL` | `base.en` | `tiny.en` … `large-v3` |
| `STT_COMPUTE` | `int8` | CTranslate2 quantization |
| `TTS_BACKEND` | `kokoro` | `kokoro` · `qwen3_tts` · `gpt_sovits` · `fake` |
| `TTS_REGISTER` | `default` | `default` · `late_night` · `expressive`, or a kokoro voice id |
| `TTS_SAMPLE_RATE` | `24000` | |
| `VAD_BACKEND` | `silero` | `silero` · `fake` |
| `VAD_THRESHOLD` | `0.5` | speech-probability gate |
| `VAD_MIN_SILENCE_MS` | `250` | endpointing dead air |
| `VAD_ONSET_FRAMES` | `3` | frames that confirm a new turn |
| `VAD_BARGEIN_FRAMES` | `5` | frames that confirm an interruption |
| `VAD_CONFIRM` | `true` | require confirmed speech in an endpointed utterance |
| `FRAME_MS` | `32` | audio frame size |
| `MASK_LATENCY` | `true` | play a filler while the model spins up |
| `EXPRESSION_DEFAULT` | `neutral` | her resting face |
| `VOICE_PRELOAD` | `false` | warm the stack at boot instead of on unmute/listen |
| `VOICE_UNLOAD_AFTER_S` | `60` | empty-room grace before her voice is freed; `0` at once, `-1` never |

Backend-specific keys (`QWEN_*`, `SOVITS_*`) are in [Voice](voice.md).

### The voice socket

Bounds on `/ws/voice`. The connection cap is shared by every character on the node; the rest
apply per socket. Both voice routes (the browser's and the native window's) read these.

| Key | Default | |
|---|---|---|
| `VOICE_WS_MAX_CONNECTIONS` | `8` | voice connections the whole node accepts at once |
| `VOICE_WS_INITIAL_TIMEOUT_S` | `10` | a connection that never says `hello` is closed after this |
| `VOICE_WS_IDLE_TIMEOUT_S` | `60` | one that sends nothing, not even a pong, is closed after this |
| `VOICE_WS_HEARTBEAT_S` | `20` | how often an open connection is pinged |
| `VOICE_WS_MAX_FRAME_BYTES` | `2048` | largest audio frame (2048 = 32 ms at 16 kHz) |
| `VOICE_WS_MAX_UTTERANCE_S` | `60` | longest single utterance |
| `VOICE_WS_MAX_MESSAGE_BYTES` | `65536` | largest control message |
| `VOICE_WS_MAX_QUEUE` | `16` | messages queued per connection |

## Tools

| Key | Default | |
|---|---|---|
| `TOOLS_BACKEND` | `mcp` | `mcp` · `fake` · `off` |
| `TOOL_MAX_CALLS_PER_TURN` | `16` | calls one reply may chain; also the ceiling on a night job's `max_hands` and on `MIND_GOAL_MAX_HANDS` |
| `TOOL_TIMEOUT_S` | `10` | |
| `TOOL_RATE_TIMER` / `_GOAL` / `_SELFIE` / `_PICTURE` / `_DESK` | `6` / `6` / `2` / `2` / `20` | calls per minute |
| `TIMER_MAX_MINUTES` | `1440` | `set_timer`'s ceiling, in minutes — a day. The board is `<vault>/state/timers.json`; a restart does not drop pending timers. |
| `WORKSPACE_ENABLED` | `true` | enables `list_notes`, `read_note`, `count_note_lines`, `write_note`, `append_note`, `edit_note`, and `delete_note` |
| `WORKSPACE_DIGEST_FILES` | `20` | newest workspace files named in Yuri's prompt |
| `SKILLS_ENABLED` | `true` | enables `read_skill`, `write_skill`, and `delete_skill` |
| `TOOL_RATE_SELFEDIT` | `1` | `propose_edit` — the one hand that reaches at her identity |
| `MCP_SERVERS` | *(unset)* | path to `mcp-servers.json` — third-party servers; must be inside the installation folder |
| `TOOL_RATE_EXTERNAL` | `4` | default bucket for a tool found by discovery |

See [Tools](tools.md).

## The web

| Key | Default | |
|---|---|---|
| `SEARCH_BACKEND` | `off` | `searxng` · `fake` · `off` — off leaves all three unadvertised |
| `SEARXNG_URL` | `http://localhost:8080` | a loopback URL is the container YuriOS manages; anything else is yours |
| `SEARCH_RESULTS` | `5` | rows per `web_search` |
| `SEARCH_LANGUAGE` | `auto` | `auto` · `all` · a language code. A code has SearXNG's engines search one region; on one instance DuckDuckGo answered that with a CAPTCHA every time where `auto` got results. **Upgrading:** installs before 2026-12-05 copied `en` from the template and keep it — unless you chose it, set `auto`; `yurios doctor` shows the value |
| `SEARCH_SAFESEARCH` | `0` | `0` none · `1` moderate · `2` strict. **Upgrading:** installs before 2026-12-26 copied `1` from the template and keep it — set `0` to turn the filter off |
| `FETCH_TIMEOUT_S` | `8` | one page, kept inside `TOOL_TIMEOUT_S` |
| `FETCH_MAX_BYTES` | `2000000` | `read_page` stops here |
| `RESEARCH_MAX_PAGES` | `5` | ceiling on `research(depth=…)` |
| `RESEARCH_MAX_CALLS` | `100` | estimated model calls per research run; excess pages are held unread |
| `TOOL_RATE_SEARCH` / `_READ` / `_RESEARCH` | `6` / `6` / `2` | calls per minute |

`SEARCH_BACKEND` is the one knob on this page that can turn into a bill: `research` keeps reading
long after it has answered, and `MIND_DAILY_TOKENS` stops the mind's own thinking rather than
capping spend. See [what it costs](README.md#experimental--and-it-can-spend) before turning it on against a
metered API.

Don't set these by hand for a fresh install — `./install.sh --web-search` pulls and configures the
SearXNG container, then writes `SEARCH_BACKEND` and `SEARXNG_URL` for you. `yurios start` brings the
container up with her; `yurios doctor` says whether she can actually search right now.

See [Tools](tools.md) — including the SearXNG JSON-format trap, which is the one thing that
reliably goes wrong when you point her at an instance you already run.

## Selfies

| Key | Default | |
|---|---|---|
| `SELFIE_BACKEND` | `off` | `openrouter` · `diffusers` · `krea2` · `anima` · `mock` · `off`. New installs leave her camera off. |
| `SELFIE_MODEL` | `bytedance-seed/seedream-4.5` | the hosted route's model |
| `SELFIE_CHARACTER` | *(empty)* | the appearance yaml the house camera renders; empty = the shipped Yuri. Each character's runtime points it at her own `appearance.yaml`, so this matters only for a bare install |
| `SELFIE_TEMPLATES_EXTRA` | *(empty)* | your own template overlay yaml, inside the installation folder |
| `SELFIE_TEMPLATES` | *(empty)* | a library that **replaces** the shipped one (a character runtime points this at her own `selfie.yaml`) |
| `SELFIE_LOCAL_MODEL` | *(empty)* | path to a `.safetensors` checkpoint — **Use for her camera** on the Checkpoints page sets it |
| `SELFIE_CHECKPOINT_DIR` | *(empty)* | where the Checkpoints page downloads to; blank = the folder `SELFIE_LOCAL_MODEL` is in, else `./models/checkpoints`. Read on every download, no restart |
| `HF_TOKEN` | *(empty)* | optional, for gated or private Hugging Face models on the Checkpoints page and for Krea 2's gated companion files (that one after a restart); saved from the page, sent only to huggingface.co |
| `CIVITAI_API_KEY` | *(empty)* | for Checkpoints-page downloads (most Civitai checkpoints need one); saved from the page, read on every call, sent only to Civitai |
| `SELFIE_LOCAL_DEVICE` | `cuda` | |
| `SELFIE_LOCAL_STEPS` / `_CFG` | `30` / `5.0` | SDXL and Anima sampling |
| `SELFIE_LOCAL_HIRES` / `_SCALE` / `_DENOISE` | `true` / `1.5` / `0.35` | the second pass |
| `SELFIE_LOCAL_CPU_OFFLOAD` | `false` | ~2× slower, much less VRAM |
| `SELFIE_KREA2_STEPS` / `_CFG` | `0` / `-1` | `0`/`-1` = read it off the checkpoint |
| `SELFIE_LLM_PARK` | `true` | lend the LLM's VRAM to a local render when the two don't fit together; on a Mac a message from you pauses the picture while she answers |
| `SELFIE_WARM_HEADROOM_GIB` | `7.5` | VRAM her brain needs beside a warm render pipeline; below it the pipeline is dropped after each render |
| `SELFIE_UNLOAD_WHEN_TIGHT` | `true` | drop the render pipeline after a shot when it leaves her brain less than that room — free VRAM on a card, Metal's memory budget on a Mac. `false` keeps it loaded however little is left |
| `SELFIE_UNLOAD_AFTER_S` | `3600` | idle timeout for a warm local pipeline; 0 = drop after every render, negative = keep it loaded |

See [Selfies](selfies.md).

## The mind

Cadences, gates, DREAM hours, and the rest of `MIND_*` — the full table is in
[The mind → the knobs](mind.md#the-knobs). The ones that decide whether she can act unasked:

| Key | Default | |
|---|---|---|
| `MIND_TOOLS_ENABLED` | `true` | house switch: may anything on this machine reach for a tool unasked? |
| `MIND_TOOLS_DURING_CHAT` | `auto` | `auto` stands down mid-conversation only when `UTILITY_MODEL` is local; `on` keeps working; `off` always stands down. Standing down also cancels her own model call in flight when you speak, and holds her own thinking until the conversation is over (SPEC §17.4) |
| `MIND_TOOL_ALLOWLIST` | `*` | every hand this build can offer; set explicit names or empty to narrow/disable. `yurios settings MIND_TOOL_ALLOWLIST` prints the vocabulary |
| `MIND_TOOL_CALLS_PER_DAY` | `64` | a cap, checked before the call |
| `MIND_TOOL_PRESSURE_CEILING` | `0.5` | over it, the expensive hands are not offered |
| `MIND_TOOL_COOLDOWN_CHEAP_S` | `21600` | desk / `set_timer` fingerprint (six hours) |
| `MIND_TOOL_COOLDOWN_EXPENSIVE_S` | `172800` | web / camera (two days) |
| `MIND_TOOL_COOLDOWN_S` | *(empty)* | per-tool overrides of the two above, as `tool=seconds` pairs: `web_search=3600,research=604800` |
| `TOOL_RATE_MIND_DESK` / `_WEB` / `_CAMERA` / `_OTHER` | `20` / `4` / `1` / `1` | the mind's own buckets, not conversation's |
| `MIND_ENGAGED_CADENCE_S` | `10` in `.env.example`, `2` in code | tick while talking |
| `MIND_DREAM_CADENCE_S` | `120` in `.env.example`, `5` in code | DREAM works in capped chunks |
| `MIND_INBOX_WAKE` | `true` | a document handed to her desk inbox wakes her to read it and decide (model calls, any hour); `false` = noticed at once, decided when she's next active |
| `MIND_BLOCK_RUNS_PER_DAY` | `8` | house ceiling on [block](blocks.md) runs a day, every block together |
| `MIND_MUSE_COOLDOWN_S` | `7200` | free time (SPEC §22.7): with nothing on her list ready and nothing to react to, how often she looks back over her days and decides what to do next. `0` = never |
| `MIND_SOUL_CACHE_S` | `300` | how long the mind reuses her rendered card between calls; an approved self-edit still applies at once |

### Blocks

| Key | Default | |
|---|---|---|
| `BLOCKS_ENABLED` | `true` | off = no overlays, no block lines in her prompt, no runs ([Blocks](blocks.md)) |
| `BLOCKS_INJECT_CHARS` | `600` | cap on every block's line in her prompt (block 5a), together |
| `TOOL_RATE_BLOCKS` | `2` | per-minute rate for `list_blocks` / `read_block` / `propose_block` |

See [the cost note](README.md#experimental--and-it-can-spend) before turning the house switch on
against a metered API. Her tile's `hands` toggle is the per-character grant and takes effect live.

## Channels

| Key | Default | |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | *(empty)* | the single-companion pair |
| `TELEGRAM_BOT_TOKEN_<ID>` / `TELEGRAM_CHAT_ID_<ID>` | — | one companion's own bot, by registry id |
| `TELEGRAM_CHARACTER` | *(empty)* | who keeps the unsuffixed pair |
| `TELEGRAM_SEND_NON_TELEGRAM` | `false` | copy web/voice/CLI/API replies to Telegram |
| `TELEGRAM_ALLOW_GROUPS` | `false` | opt in to allow a group or channel id in `TELEGRAM_CHAT_ID` |
| `NOTIFY_ENABLED` | `true` | desktop notifications when she reaches out |
| `NOTIFY_BACKEND` | `auto` | `auto` · `shell` · `libnotify` · `off` |
| `TRAY_ENABLED` | `true` | the daemon's tray icon. Not company: it never counts as you being in the room |

See [Channels](channels.md).

`NOTIFY_ENABLED` is the one channel with no credentials to switch it on, so it gets a flag — and
the flag is on. It carries only the lines she decided to say into an empty room, never greetings
or replies, so it rings two or three times a day at most; `false` mutes the whole node, and the
**Notify** toggle on her switchboard tile mutes just her. `auto` uses the Electron desktop shell when one is running, otherwise macOS's own notifications on a Mac, her tray icon's on Windows (so not with `TRAY_ENABLED=false`) and `notify-send` elsewhere;
`libnotify` needs `notify-send` on `PATH` (Debian/Ubuntu: `libnotify-bin`). Without either, her
reach-outs are still filed in her inbox and show the next time you open her room.

## Worlds

Her home is a World run by a headless Node process (SPEC §40, [World engine](world-engine.md)).

| Key | Default | |
|---|---|---|
| `MAX_RUNNING_WORLDS` | `2` | Worlds that may run at once on this machine; each Node + Rapier process takes a few hundred MB |
| `YURIOS_NODE_BIN` | *(empty)* | an explicit Node ≥ 22.18 binary, for a daemon whose `PATH` lacks `nvm`'s. `install.sh` records it when it has to |
| `TOOL_RATE_WORLD` | `12` | calls per minute for her world hands (`world_go_to`, `world_look_around`, …) |

### World authoring

Texture and prop generation in the world editor (SPEC §40.10). Every local GPU job here shares
the camera's park gate, so her chat model is lent out rather than run out of memory.

| Key | Default | |
|---|---|---|
| `COMFYUI_URL` | *(empty)* | the ComfyUI server for world textures and prop reference images — the primary provider |
| `COMFYUI_UNET` | `qwen-image-Q4_K_M.gguf` | Qwen-Image diffusion model, by its ComfyUI file name |
| `COMFYUI_LORA` | `Qwen-Image-Lightning-8steps-V1.0.safetensors` | optional speed-up LoRA; empty = none |
| `COMFYUI_CLIP` | `qwen_2.5_vl_7b_fp8_scaled.safetensors` | Qwen-Image text encoder |
| `COMFYUI_VAE` | `qwen_image_vae.safetensors` | Qwen-Image VAE |
| `COMFYUI_STEPS` | `8` | diffusion steps per image |
| `WORLD_IMAGE_FALLBACK` | `forge` | `forge` (her camera's own backends, when ComfyUI is unset or down) · `off` |
| `TRELLIS_PYTHON` | *(empty)* | a Python with Microsoft TRELLIS installed, for image-to-3D props; empty = no 3D generation |
| `TRELLIS_SETUP` | *(empty)* | optional shell script sourced before the TRELLIS worker runs |
| `TRELLIS_MODEL` | `microsoft/TRELLIS-image-large` | Hugging Face model id |
| `TRELLIS_FACES` | `16000` | triangle ceiling for a generated prop (at most 19500) |
| `TRELLIS_TEXTURE_SIZE` | `1024` | baked texture resolution, 256–2048 |
| `TRELLIS_MIN_FREE_GB` | `10.0` | free system RAM (GiB) required before TRELLIS is spawned |

## The room and the window

| Key | Default | |
|---|---|---|
| `RAIN_INTENSITY` | `0` | 0..1; 0 turns the rain off |
| `DESKTOP_BODY` | `vrm` | `vrm` · `live2d` |
| `AVATAR_MODEL` | `hiyori` | which Live2D rig |
| `WINDOW_WIDTH` / `WINDOW_HEIGHT` | `360` / `640` | |
| `WINDOW_ON_TOP` | `true` | |
| `WINDOW_GUI` | *(auto)* | `""` · `qt` · `gtk` |

See [Bodies](bodies.md).

## What leaves the machine

Two knobs that are not hers — they're knobs on two *libraries* that reach the network on nothing
but an `import`, and read these from the environment at that moment. YuriOS applies the quiet
setting itself, because a typed config field would arrive too late. They're listed in
`.env.example` so they're visible, and so uncommenting one takes it back.

| Key | Applied value | What the other value does |
|---|---|---|
| `LITELLM_LOCAL_MODEL_COST_MAP` | `True` | `False` re-enables a 1.67 MB price map litellm GETs from GitHub on every start — nothing here reads it, and litellm ships the same file in the wheel |
| `HF_HUB_DISABLE_TELEMETRY` | `1` | `0` lets Hugging Face model downloads report your torch build and which AI harness is running |

Neither disables anything of hers. `yurios doctor` prints what this section and your
model choices add up to on the wire.

## Set by the host, not by you

Seven fields exist on the config but are written by the host as it builds each character's
runtime, so neither `yurios settings` nor the settings panel shows them, and a value in `.env` is
ignored: `CHARACTER_ID`, `TELEGRAM_BOT_TOKEN_ENV`, `TELEGRAM_CHAT_ID_ENV`, `CONNECTION_API_KEY`,
`WORLD_RESIDENT`, `WORLD_HANDS` and `WORLD_EMBODIED`.

## Per-character overrides

A knob in `.env` is the **house default**. A character's registry record may override her own
name, storage paths, loop switches, chat model, utility model, how often she writes first
([her level](mind.md#one-level-for-each-character)), TTS/STT backend, voice register,
body backend, avatar model and Telegram pair; a blank binding means *inherit*. Everything else —
the port, the room, the reflex windows, what leaves the machine — belongs to the house.

See [Characters → connection profiles](characters.md#connection-profiles).
