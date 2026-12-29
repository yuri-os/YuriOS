<div align="center">

<img src="docs/img/banner.jpg" alt="YuriOS" width="100%" />

# YuriOS

**A local-first companion that runs on your own machine.**

[yurios.org](https://yurios.org) · [Getting started](docs/getting-started.md) · [Documentation](docs/README.md)

</div>

## What it does

YuriOS gives your companion a browser-based body, voice and text chat, memory, and an
autonomous inner life. Your data stays on your machine, with no account required.

The part that makes her feel alive runs whether or not you're looking: she pursues
small goals while you're away, consolidates memory while you sleep, keeps the promises
she makes in conversation, reads whatever you drop on her shelf, and — only when it's
genuinely welcome — reaches out *first*. Everything she does lands in a journal you can
read, so "what did you do while I was gone?" is a page you open, not a vibe.

![Her World in the browser: Yuri in a Lakeside Cottage by the wood stove, another resident by the window.](docs/img/browser-mode.png)

![The desktop variant: the same companion floating transparently on your desktop.](docs/img/desktop-mode.png)

## What she is

| | |
|---|---|
| **[A body](docs/bodies.md)** | A VRM body that lives in a 3D World — a highland pavilion by default — with visemes, gaze and expression; or a Live2D body, or just her, floating transparently on your desktop |
| **[A voice](docs/voice.md)** | A real-time loop with barge-in: faster-whisper ears, the kokoro voice, silero turn-taking — all CPU-only, all local |
| **[A mind](docs/mind.md)** | SENSE → APPRAISE → DECIDE → ACT → REFLECT → REGULATE, forever. Activity states, a budget governor, salience gates, a DREAM pipeline that consolidates and keeps a diary, a desk and skills she writes herself, goals with provenance, gated self-edits |
| **[Hands](docs/tools.md)** | Tools over real MCP — timer, `take_selfie`, `show_picture`, and the web hands `web_search` / `read_page` / `research` — behind an allowlist, rate limits and a JSONL audit of every call |
| **[A shelf](docs/mind.md)** | Drop a document in and she reads it — in notes if it's long. What she is reading, what it will cost in model calls, and a stop button that loses nothing, all on the inner-life tab |
| **[A camera](docs/selfies.md)** | Selfies through a hosted route, or on your own GPU with an SDXL, Krea 2 or Anima checkpoint, from a composable template library — and a [Checkpoints](#settings) page that finds her one on Civitai or Hugging Face |
| **[Eyes](docs/models.md#can-she-see-pictures)** | Show her something: attach, paste or drop a picture in any room — or send one to her Telegram — whenever the model she runs on can take one. She keeps her voice on a picture turn, and the photo is asked about, not stored in her memory |
| **[A house](docs/characters.md)** | Multiple companions, each with her own Vault, memory, models, bot and journal. Import SillyTavern V2/V3 cards; export her as one |
| **[Any medium](docs/channels.md)** | The web page, a terminal client, Telegram. One conversation, one event bus, thin views |

For dependency scans, deployment guidance and remaining upstream advisories, see
[security maintenance](docs/security.md).

## The three surfaces

**[The switchboard](docs/characters.md#the-switchboard)** is the front door: one tile per
companion, her portrait, the rung of the ladder she is actually on — `ENGAGED`, `IDLE`,
`DORMANT`, `DREAM`, in the mind loop's own words — and her four loop switches (`mind`,
`utility`, `dream`, `hands`) on the tile itself. One companion can be a fully autonomous mind
while the one beside her stays reactive-only. Enter her room, leave it again, and she keeps
running: her life doesn't depend on being looked at.

![The switchboard: two companions, their states and their mind / utility / dream switches.](docs/img/switchboard.png)

**[The card studio](docs/characters.md#the-card-studio)** is where a companion is written.
**Import** takes a SillyTavern V2/V3 card — an ordinary `.PNG` with the card JSON in a text
chunk — and files its wall of description into identity, history, appearance and manner. Every
imported card arrives *disabled*, even one that declares itself a YuriOS card: a card off the
internet does not get a mind, tools and a Telegram bot before you've read it. **Create
character** opens the same page on the shape of a working companion. There you write her
against a live per-field prompt budget, give her a face, and edit her
[selfie library](docs/selfies.md#a-library-of-her-own). **Export PNG** takes her back out as one
card that opens anywhere cards open — who she is travels; your name, her memory of you and her
journal stay on the machine.

![The card studio: editing Yuri's identity, with her face, prompt budget and what stays local.](docs/img/card-studio.png)

**[The mind debug page](docs/mind.md#the-mind-debug-page)** is the honest one. The inner-life
tab tells you what she did, in her words; this tells you *why*, in the machine's. Every record
she left is joined into one timeline: tick traces with the scores and the runners-up, every
context window any model was handed (self-talk, dreams and reach-outs, not just chat), the tool
audit with the photo each call produced, the Vault's git history, her recall index, and what the
day cost. It reads files rather than a running mind, so the companion who just crashed is the
one you can still take apart.

![The mind debug page: the tool-call audit, each call with the photo it produced.](docs/img/mind-debug.png)

## Experimental — and it can spend

This is a reference implementation of *initiative*, not a hardened product. The autonomous
half — the tick loop, DREAM, self-edits, the desk, the shelf, and above all the web hands — is
new and still moving. Expect rough edges, and meet it with a local model first.

**The reading is the expensive part.** `research` answers the conversation in milliseconds and
then keeps going on its own: searching, fetching pages, reading each one. One sentence said in
passing can become dozens to hundreds of model calls over half an hour. On a local model that is
fan noise. On a metered API it is a bill, and nothing in the loop stops to ask you first.

- **The web hands are off by default.** Until you set `SEARCH_BACKEND`, they are not advertised
  to her at all — she can't call what she can't see.
- **Her hands are on when you're not in the room.** `MIND_TOOLS_ENABLED=true` and
  `MIND_TOOL_ALLOWLIST=*` ship as the defaults. Before each autonomous call the guard checks the
  backend, budget pressure, a cooldown, her own rate limits and a hard daily cap
  (`MIND_TOOL_CALLS_PER_DAY`, 64). Narrow the allowlist — `yurios settings MIND_TOOL_ALLOWLIST`
  lists every hand — or flip the `hands` switch on her tile to revoke them before her next tick.
- **`MIND_DAILY_TOKENS` is a governor, not a cap.** It is an estimate that sheds her to
  `DORMANT`; it never gates conversation and does not abort a read in flight.
  `RESEARCH_MAX_CALLS` (100) bounds a single run.
- **The inner-life tab is the meter**: what she's reading, what it costs, and a stop button that
  keeps what she has read. Every call is in `tool-logs/calls.jsonl`.

If you point her at a paid API — chat, utility or embeddings — set a spend limit with the
provider as well. [The documentation](docs/README.md#experimental--and-it-can-spend) has every
guard and what it does and doesn't stop.

## Install

Supports Linux, macOS, and Windows. From a checkout, Windows runs her through WSL.

```bash
cd YuriOS
./install.sh
```

**On Windows**, there is also a native installer that needs no WSL. It isn't available to download
yet; [Installation → The installer](docs/installation.md#the-installer) describes it. Until then,
install from a checkout: double-click `install.bat` in the cloned folder, or run `.\install.bat` in
PowerShell. From a checkout, YuriOS runs inside WSL. If WSL isn't installed, the script says so and
offers to install it, which takes one UAC approval and one restart. It then reopens by itself, sets
up Ubuntu, copies YuriOS into it (`~/YuriOS`, where it runs much faster than on `C:`) and runs
`./install.sh` there. See [Installation → Windows](docs/installation.md#windows). On Windows,
[LM Studio](https://lmstudio.ai) is the recommended way to run her model: it uses your GPU, while a
model loaded inside WSL runs on the processor. The installer offers it, and
[On LM Studio instead](#on-lm-studio-instead) walks through it. The same goes for Linux with an
AMD GPU (a Radeon, or a Ryzen AI Max / Strix Halo). Ollama, OpenRouter and any OpenAI-compatible
server are the alternatives; [Which way to run her model](docs/installation.md#which-way-to-run-her-model)
says which suits your machine.

> **She lives in the cloned folder.** Her memories, your conversations, your settings and downloaded
> models are kept there, beside the code (on Windows, in `~/YuriOS` inside Ubuntu). **Deleting that
> folder deletes her**, and so does removing Ubuntu from WSL. `git pull` leaves her alone, but
> `git clean -x` deletes files Git ignores, and hers are among them. To remove the program and keep
> her, run `yurios uninstall` and leave the folder where it is. To back everything up, run
> `yurios stop` and copy the whole folder.

Open the dashboard from the tray to sign in automatically. Without a tray, run
`yurios pair --url http://localhost:8768` in a private terminal (Ubuntu on Windows) and open the
link. Keep the link and QR code private. [Local access](docs/security.md#local-access) explains
the owner token and shared computers.

A fresh install selects no model, so the first page asks which
one she should use, and starts her on it. The easiest answer is **[YuriCore](#yuricore)**, one
click there — or connect any GGUF, or a model on LM Studio, Ollama, OpenRouter or any
OpenAI-compatible server, with its address and key. There is nothing else to run. (`yurios
configure` asks the same questions in the terminal if you prefer; `yurios restart` then loads the
choice.)

For Docker, run `docker compose up -d --build`, then request the sign-in link in a private terminal
with `docker compose exec yurios yurios pair --url http://localhost:8768`.
See [Installation → Docker](docs/installation.md#docker).

Use `yurios doctor` if something is not working.

## YuriCore

**[YuriCore-9B](https://huggingface.co/Yuri-OS/YuriCore-9B)** is the model made for YuriOS: a
9B companion roleplay and tool-use model, fine-tuned on YuriOS's own prompts, hands and background
loops. It runs on your machine — no account, no API key — and it is the simplest way to start.

### Two quants: which one

| File | Download | GPU memory to run wholly on the GPU at 32k context (estimate) | For |
|---|---|---|---|
| [`YuriCore-9B-Q8_0.gguf`](https://huggingface.co/Yuri-OS/YuriCore-9B-GGUF) | 9.8 GB | ~10.1 GiB | 12 GB cards and up — near-lossless, her best tool use and honesty |
| [`YuriCore-9B-Q4_K_M.gguf`](https://huggingface.co/Yuri-OS/YuriCore-9B-GGUF) | 5.8 GB | ~6.9 GiB | 8 GB cards, partial offload, or the CPU |

You don't have to work this out. The first page, `yurios configure` and **House settings →
Models** all look at your GPU and mark the one it should run, with the reason ("fits wholly on
your RTX 5070 Ti (16 GB)"). The memory figures come from the files themselves — their size and
what their headers say the context cache, recurrent state and compute buffer cost — and err a
little high: measured on an RTX 5070 Ti, Q4_K_M at 32k used 6.6 GiB. The same arithmetic sizes the
GPU offload when she loads (`GGUF_N_GPU_LAYERS=auto`), against the memory free at that moment.

### One click

- **First run:** the first page offers both quants, the recommended one first. Click it; the
  download runs with its progress on the page, then she restarts onto it.
- **Later:** **House settings → Models → YuriCore — one-click setup** puts both her reply model and
  her utility model on the quant you click, and starts the download at once (progress shows under
  the model rows). Restart when it finishes.
- **Terminal:** `yurios configure` lists YuriCore first, the recommended quant as the default; or
  name it outright:

  ```bash
  yurios configure --model gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0     # or :Q4_K_M
  yurios restart
  ```

All three run it directly through llama.cpp inside YuriOS: nothing else to install. On Linux
or Windows with an NVIDIA card the installer puts a prebuilt GPU (Vulkan) build of it in, so she
runs on the card; on a Mac it is built with Metal. With an AMD GPU, or on Windows through WSL, use
LM Studio instead (below); Ollama or any OpenAI-compatible server works too.

### On LM Studio instead

This is the recommended way with an AMD GPU and on Windows through WSL, and works anywhere you already run
[LM Studio](https://lmstudio.ai): YuriOS uses it like any LM Studio model.

1. **Download it.** In LM Studio's *Discover* tab search `Yuri-OS/YuriCore-9B-GGUF` and download
   `Q8_0` or `Q4_K_M` (the table above says which). Or from a terminal:

   ```bash
   lms get https://huggingface.co/Yuri-OS/YuriCore-9B-GGUF --select   # choose the quant
   lms ls                                                             # the key it was given
   ```

2. **Start LM Studio's server** — the *Developer* tab, or `lms server start`. There is no need to
   load the model yourself: YuriOS asks LM Studio to load it, pinned so it isn't unloaded when
   idle, in her `CONTEXT_LENGTH` window (32768 in the `.env` the installer writes — keep it
   there: her prompts are typically 7–14k tokens and a long conversation passes 16k). If you have
   already loaded it yourself, YuriOS uses it in the window you loaded it in rather than reloading
   it.

3. **Point YuriOS at it.** On the first page choose *LM Studio* and pick YuriCore from the list
   of models LM Studio has — or **House settings → Models**, provider *LM Studio*, *browse* — or
   name the key `lms ls` showed:

   ```bash
   yurios configure --provider lmstudio --model <key from lms ls>
   yurios restart
   ```

   Use LM Studio's key, not a custom name given with `lms load --identifier`: the key is what
   YuriOS looks the model up by to load and pin it.

   Setting `GGUF_REPO=Yuri-OS/YuriCore-9B-GGUF` as well lets her keep running through llama.cpp
   while LM Studio is closed. That downloads a second copy, into YuriOS's own `models/` folder,
   the first time LM Studio is found down (the `GGUF_QUANT` file — `Q4_K_M` unless you change it).

### How it was made

YuriCore started from [`petruhonk/Qwen3.8-9B-Distill-uncensored-heretic`](https://huggingface.co/petruhonk/Qwen3.8-9B-Distill-uncensored-heretic),
a Qwen3.5-9B hybrid (Gated-DeltaNet layers with full attention every fourth layer, so its context
cache is small) with a `<think>` chat template. It went through six rounds of training, each one
aimed at what the last did wrong when it ran inside YuriOS.

- **Roleplay first.** Round one was pure role-play, from [CoSER](https://huggingface.co/datasets/Neph0s/CoSER)'s
  771 novels cleaned into chat turns so it can play any SillyTavern card. Live in YuriOS it then
  called a tool once in twelve tries and narrated actions instead ("*She renders the selfie…*").
- **Then her hands and her inner life.** Later rounds added teacher-distilled episodes built from
  YuriOS itself: real prompt shapes for chat, goal work, DREAM, research and the utility loop;
  scenario specs (timers, reminders, long notes, picture requests, date and time questions) run
  through a simulator that answers tool calls the way YuriOS's tools do; and open
  function-calling and abstention data (ToolACE, When2Call, Hermes-style tasks), plus filtered PIPPA
  and character archetypes for range. The teacher writes the reasoning that leads to each reply.
- **Honesty filters.** Every row passes through YuriOS's own parsers, and automated checks
  reject a reply that claims an action it didn't take — "cancelled", "there you go" with no
  picture, a search result nobody searched for — as well as wrong clock times and day counts,
  leaked instructions, and reasoning that is boilerplate or clipped. Evaluation prompts are kept out of training.
- **Training.** BF16 rsLoRA (`r=32`, `alpha=32`) on every attention, Gated-DeltaNet and MLP
  projection, one epoch at a 16,384-token context, loss on the final turn only (its `<think>` and
  the reply), on a rented GPU. Merged into BF16, then converted and quantized with llama.cpp.

On YuriOS's own benchmark suites ([details](https://huggingface.co/Yuri-OS/YuriCore-9B#internal-evaluation-summary)):

| Suite | Q8_0 | Q4_K_M |
|---|---|---|
| Held-out blind tool suite (21 cases) | 95% | 90% |
| Result-bearing outcomes — does she report what really happened (68) | 84% | 74% |
| Background loops (45) | 93% | 87% |

YuriCore thinks before it answers: with `CHAT_THINKING=true` (the default) its reasoning stays
private and only the reply reaches the room. Its fused tensors need a recent llama.cpp —
llama-cpp-python 0.3.37 or newer; YuriOS pins 0.3.38. An older build refuses the file, and the log
says the installed llama-cpp-python is likely too old.

## Settings

Everything in `.env` is editable from the browser as well as the terminal. **House settings** on
the switchboard sorts every knob into pages — Models, Memory, Mind, Hands, Web, Pictures, Voice,
Room & body, Channels, Access, System — with a search across all of them and a **Restart** button
for applying saves (when started with `yurios start`). It also edits the files `.env` only points
at (third-party MCP servers, the house selfie-scene overlay), and has a page per character for her
own model, switches, night jobs and selfie scenes. The gear in every room opens the same table as
a dialog.

```bash
yurios settings                       # the common knobs, and whatever you have changed
yurios settings --all                 # every one of them
yurios settings CHAT_THINKING=false   # …and a restart applies it
yurios character list                 # the house, from the same client
yurios chat yuri -m "hello"           # one turn, then exit
```

**Checkpoints** (House settings → Pictures → Checkpoints) is where her local camera's model comes
from. It lists the checkpoints on Civitai and Hugging Face for every family the camera can load, each
marked *Ready*, *Loads*, *Check* or *Not supported*, and recommends the file her camera computes
in. Downloads run on the server with live progress, resume if interrupted, and are header-checked
before **Use for her camera** points `SELFIE_LOCAL_MODEL` at them. Civitai needs an API
key, Hugging Face doesn't, and it shows SFW only by default — see
[Selfies → Choosing a checkpoint](docs/selfies.md#choosing-a-checkpoint).

![The Checkpoints page: once a Civitai API key is in, Civitai's checkpoints for every family her camera loads, each card with its status and a Download button.](docs/img/checkpoints.png)

## From your phone

Bind her to the network and pair the device. The owner token is generated and applied, and the phone
signs in by scanning a QR code that works once, so nothing gets typed; the same button sits beside `OWNER_TOKEN` in House
settings.

```bash
yurios settings HOST=0.0.0.0
yurios restart
yurios pair                           # prints a link and a QR; scan it
```

For private HTTPS without a LAN bind, confirm an owner token is set with `yurios doctor`, then
publish the loopback server with Tailscale Serve —
`tailscale serve --bg http://127.0.0.1:8768` — and open House settings through the resulting
`https://…ts.net` address; its QR keeps that origin (from the terminal,
`yurios pair --url https://…ts.net`). SSH and authenticated TLS reverse proxies work too — see
[Configuration → Server](docs/configuration.md#server).

## Learn more

- [Getting started](docs/getting-started.md)
- [Installation options](docs/installation.md)
- [Models and connections](docs/models.md)
- [Configuration](docs/configuration.md) and [the CLI](docs/cli.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Full documentation](docs/README.md)

<div align="center">

**The companion is yours. Not theirs.**

[yurios.org](https://yurios.org) · [Substack](https://yurios.substack.com) · [X @yuriosshell](https://x.com/yuriosshell)

</div>
