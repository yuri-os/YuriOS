# Troubleshooting

Two commands answer most questions:

```bash
yurios doctor                      # what .env selects vs what's actually installed
yurios doctor --probe-model        # also check the house model endpoints and keys
curl localhost:8768/api/health     # what's actually running right now
```

The doctor reads the same `.env` the server reads, checks each selected backend against what's
importable, and prints the exact install command for anything missing — plus the `.env` change
that avoids the download altogether where one exists.
`--probe-model` checks the selected house chat model and enabled utility model with a
three-second timeout per request. It reports connection, authentication and missing-model
failures, and exits nonzero for a failed probe. An untagged Ollama name counts as `:latest`, the
way Ollama itself reads it. GGUF and unset models have no HTTP endpoint to check. `yurios
configure` and the first-run panel run the same check before saving a model, and refuse one that
fails it. Character-specific connections are configured separately from the house `.env`.
`/api/health` reports the live truth:
voice, tools, mind, selfies, channels, viewers and context. Its `ok` is up **and** working —
`false` with a `degraded` list naming what's wrong (no model chosen, a channel or tool server that
failed) rather than a flat `true` for anything that answers at all.

## Installing on Windows

Use `install.bat`, not `./install.sh` (see [Installation → Windows](installation.md#windows)). Here
is what goes wrong when you don't, and a few other Windows problems:

- **`./install.sh` flashes a window and closes it, or Windows asks how to open the file.** PowerShell
  hands `.sh` files to Git Bash, or to whatever app is associated with them. Git Bash now explains
  the problem and starts `install.bat`. With no association, run `install.bat` yourself.
- **`/usr/bin/env: 'bash\r': No such file or directory`, or `$'\r': command not found`.** The
  clone has Windows (CRLF) line endings. Clones made before the repository pinned LF have them, and
  running from `/mnt/c` in WSL reads them as they are. `install.bat` avoids this by cloning into
  WSL. To fix the Windows clone itself, `git pull`, then run `git rm -r -q --cached .` and
  `git reset --hard`. That rewrites every file with the right endings and discards uncommitted
  edits in that clone.
- **WSL won't start, with `0x80370102` or a message about virtualization.** Hardware
  virtualization is off. Turn on Intel VT-x or AMD-V (also called SVM) in the BIOS/UEFI, and make
  sure **Virtual Machine Platform** is ticked in *Turn Windows features on or off*.
- **She stops a few seconds after you close the window.** WSL stops a distribution once no
  window uses it. YuriOS holds it open with a hidden `wsl.exe` while she runs. If `yurios log`
  says `Windows interop is unavailable`, interop is off in `/etc/wsl.conf` (`[interop]
  enabled=false`). Turn it back on, or start her with `yurios start --foreground` and keep that
  window open.
- **The installer window closed before you could read it.** Everything the Windows side said is
  in `%LOCALAPPDATA%\YuriOS\install-windows.log`. Run `install.bat` again from a PowerShell
  window to see `./install.sh`'s own output as well, since a finished step is skipped on a rerun.

## She stopped, or keeps restarting

`yurios start` runs a supervisor, not just the server: if she dies — a segfault, an OOM kill, a
provider that took the process down — it puts her back up with a widening delay, and writes what
happened to `.yurios/last-exit.json`.

```bash
yurios status                      # "Last exit" when she's down; "Restarted after" when she came back
yurios log -n 200                  # the end of the log (default); --all for all of it, -f to follow
```

After six starts in a row that die within 30 seconds, the supervisor stops trying and leaves the
reason on disk — a configuration that can never boot is not fixed by restarting it. Read
`yurios log`, fix the cause, `yurios start`.

The pid file is *held* (an exclusive lock) for as long as she runs, so a stale `.yurios/yurios.pid`
never blocks a start, `yurios stop` can't signal a process that merely inherited her old pid, and
two `yurios start`s race to one daemon rather than two servers on one port.

## She won't start

**`frontend not built; run npm run build in web`** — the frontend isn't compiled:

```bash
cd web && npm ci && npm run build
```

**`ModuleNotFoundError`** — you're probably outside the venv. `source .venv/bin/activate`. The
doctor names the venv you didn't activate.

**A resolver that hangs or drags in an ancient dependency** — check your Python version. YuriOS
requires **3.11–3.13**; the upper bound is real, and installing on 3.14 makes pip walk years of
litellm releases looking for one that accepts it.

**`character storage overlaps: … and …`** — two characters point at the same Vault, corpus,
traces, tool-log or selfie directory. The host refuses to start rather than let two minds
interleave commits in one Vault. Fix the paths in `data/characters.json`.

**`unsupported character registry schema`** — `characters.json` was written by a different version.
It's refused rather than guessed at.

**A start that takes minutes** — that can be normal, and `yurios start` no longer gives up on it.
Cold-loading a 27B in LM Studio is ~3½ minutes by itself. The in-process embedder and each
character's MCP tool server warm without holding the rest of boot; you will still see
`  … yuri · memory · embedding model…` and `  … yuri · hands · tool server…` while they land.
The wait runs on progress, not a stopwatch: every boot step is echoed as it lands and the
same lines go to the log.
It stops for two things — a log that has said nothing for five minutes (or `LMSTUDIO_LOAD_TIMEOUT_S`,
whichever is longer, since a model load is one silent call), and any answer from the port.

**`she answered 503: no active character`** — the host is up and every character failed to start,
so there is nothing to wait for. Read `yurios log` back to the first `boot: … failed`. On a
single-card machine the usual cause is CUDA out of memory: the chat model fills the card and what
loads next can't get a slice of it. Her embedder falls back to the CPU rather than take the boot
down with it, but the real fix is a context window the card can afford — a 27B at
`CONTEXT_LENGTH=32768` leaves nothing behind it on 16 GB, where 24576 does. That number governs a
load *she* performs; a model you loaded in LM Studio yourself keeps the window you gave it, so
unload it there once for a new `CONTEXT_LENGTH` to take.

## She's silent

Check `/api/health`'s `voice` block first.

- `"tts": "unloaded"`, `"listeners": 0` — she's at rest, not broken. Her voice loads when a
  client opens `/ws/voice` (enter one of her rooms) and is freed `VOICE_UNLOAD_AFTER_S` after
  the last one leaves, so a node hosting several characters keeps one voice resident instead of
  one per character. `VOICE_PRELOAD=1` warms it at boot instead.
- The first person into a cold room waits ~20 s for the models; the room captions it
  ("loading her voice…") rather than looking hung.
- `"tts": "fake"` — the voice extra isn't installed. `./install.sh` (without `--thin`), or
  `pip install -e ".[voice]"`.
- kokoro falls back to the fake — install `espeak-ng` as a **system** package. The pip wheel
  bundles a copy whose phoneme data loses espeak-ng's own path-resolution race, and its answer to
  data it can't read is to `exit(1)` the process; kokoro checks in a child process and falls back
  rather than taking the server down.
- You haven't clicked **start listening** (the mic button, bottom-left). Voice won't work until
  the page has your microphone.
- No greeting at all — the page hasn't had a click yet. A click (**Start & Enter**, the text
  room's enter card, or anywhere in her World) is what user-activates the `AudioContext`.

## She can't hear me

- The status stays on **listening** after you stop talking — the room is loud next to your voice.
  The page measures the background over about three seconds and needs you to be twice as loud as
  it; move closer to the mic, or turn down whatever is humming.
- Lower `VAD_THRESHOLD` (default `0.5`) for a quiet mic.
- Set `VAD_CONFIRM=false` if an over-strict VAD is dropping real speech; the transcript filter
  still catches punctuation-only hallucinations.
- She cuts off mid-sentence when you type — raise `VAD_BARGEIN_FRAMES`.
- She starts turns on keyboard noise — raise `VAD_ONSET_FRAMES`.

## Turns fail, or replies vanish

**"Context size has been exceeded"** — set `CONTEXT_LENGTH`. With `0`, LM Studio serves whatever
its per-model config defaults to, often far below what the model can do. Set it and the model is
pinned at that size *and* the masthead shows prompt tokens against it.

**A direct GGUF model used to stop the whole daemon while loading** — llama.cpp can reject a
CPU/GPU split with a native `GGML_ASSERT`/`SIGABRT`, which Python cannot catch in-process. YuriOS
now preflights each GGUF in a child process and falls back from partial GPU offload to full GPU,
then CPU, then safer Flash Attention/context settings. Check `yurios log` for a line beginning
`did not load with …; using … instead` to see which profile was chosen. If every preflight fails,
the log keeps all candidate errors and the daemon stays up; try `GGUF_N_GPU_LAYERS=0` and
`GGUF_CONTEXT_LENGTH=8192`, or update `llama-cpp-python` to a build containing llama.cpp's dynamic
split-input fix.

**Every turn is slow, with a reload each time** — `LMSTUDIO_PRELOAD=false`, or a non-LM-Studio
server. LM Studio's JIT loader unloads the last JIT-loaded model to serve the next request, so
without pinning, chat and embeddings evict each other every turn. Set `LMSTUDIO_PRELOAD=true`.

**She takes a while to start replying in text** — she thinks before replying (`CHAT_THINKING=true`,
the default), which a reasoning model takes time over. Turn the room's **Thinking** switch off, or
set `CHAT_THINKING=false`. With her voice unmuted she skips it anyway, and the switch reads
*off while voice is on*. The utility model keeps thinking either way, off the hot path.

**She doesn't answer** — your line is marked *no reply* and the composer says why; the log has a
`text turn came back empty` line with the numbers. *She ran out of room thinking* means
`MAX_REPLY_TOKENS` is too small for a reasoning model: the `<think>` block ate the budget. Raise it
(the default is 8192), or lower `CHAT_REASONING_EFFORT`. *The model refused to answer* is the
provider's content filter; a different `CHAT_MODEL` is the fix. Your line is kept on the page but
out of her window, so sending it again doesn't make her read it twice.

**A hosted model refuses to stay in character** — that's the model, not the runtime. See the note
about refusal-trained models in [Models → LM Studio](models.md#lm-studio).

## The room is black, or the body doesn't load

- `her body failed to load — check web/models/` — `web/models/avatar.vrm` is missing.
- The room renders but crawls — add `?fx=low`, or `?fx=phone` for the cheapest tier of all. Both
  turn on by themselves (a window under 900 px wide is `low`; a touch screen that small is
  `phone`), and the page drops render resolution on its own when frames slip, so a crawl on a
  desktop card usually means something else is holding the GPU. See
  [Bodies → Performance](bodies.md#performance). If this machine simply has no GPU to spare,
  open her [text room](bodies.md#the-text-room--no-body) instead — same conversation, no renderer.
- The Live2D stage says it couldn't fetch her body — the first time a Live2D room opens, the
  house downloads the Cubism runtime and the Hiyori rig (~46 MB) from Live2D's CDN, and the
  stage names whatever stopped it: no network, the CDN moved, or a `web/live2d/vendor/` it
  can't write. **Try again** retries; `python scripts/fetch_live2d.py` does the same from a
  shell, and `--model-zip` installs a Hiyori zip you already have.
- A Live2D rig shows the default body — that key isn't installed. `GET /api/config` lists which
  ones are.

## A change to the frontend doesn't show up

**A stylesheet edit that seems to do nothing, or JS and CSS that disagree** — the two halves of
`web/shared/` reach the page by different routes, and only one of them is live. `settings.js` is
served raw from disk (`/shared/…`, mounted by `world/main.py`), so a reload has it. `settings.css`
is linked root-absolute, which Vite *resolves and bundles*, so the page loads it out of
`web/dist/assets/` as it was at build time. Edit both and reload, and you get new behaviour under
old styling — which looks like broken CSS rather than a stale build:

```bash
cd web && npm run build
```

The raw Live2D client at `/live2d/` is not bundled and never has this problem, which is a useful
way to tell the two apart.

## The desktop window

- `--window` does nothing / import error — `./install.sh --desktop` (or `pip install -e
  ".[desktop]"` with the venv's own pip). The doctor reports this as advisory, since it only
  matters if you pass `--window`.
- Her names are greyed in the tray menu, under a line that says the desktop window needs the
  `[desktop]` extra — the same fix, `./install.sh --desktop`. The menu notices the install
  without a restart. A window that opens and closes at once raises a notification; `yurios log`
  has the reason (usually a system library Qt's web engine could not load).
- She judders on Linux — `WINDOW_GUI=qt`. WebKitGTK caps `requestAnimationFrame` at ~30 fps.
- **On WSL** you get an opaque, titled Edge window — install the Electron shell from **Windows**
  (not from WSL): `cd desktop-shell && npm.cmd install`. See [Bodies → WSL](bodies.md#wsl).
- The mic doesn't work in the WSL window — the WSL VM's address isn't a secure context. The shell
  passes a per-run switch scoped to exactly that origin; the Edge fallback doesn't.

## Selfies fail instead of arriving as placeholder cards

An unavailable camera is never swapped for `mock`. `/api/health`'s `selfies` field names the
backend and why it can't run; each shot she takes meanwhile fails with a quiet note in the chat
saying so, and never a placeholder card. Boot logs one WARNING with the fix. The camera asks
again before every shot, so mounting the drive brings it back without a restart. After adding
an OpenRouter key, restart, then allow her pictures again under House settings → **Privacy and
background activity**.

| Value | Cause |
|---|---|
| `off` | `SELFIE_BACKEND=off` — the shipped default; neither camera hand is advertised |
| `openrouter (unavailable — no key)` | `SELFIE_BACKEND=openrouter` with no `OPENROUTER_API_KEY` |
| `diffusers (unavailable — …)` | missing `.[forge-local]`, or `SELFIE_LOCAL_MODEL` doesn't point at a checkpoint |
| `krea2 (unavailable — …)` | missing `.[forge-krea2]`, or no Hugging Face access to the gated `krea/Krea-2-Raw` |
| `anima (unavailable — …)` | missing `.[forge-local]`, or `SELFIE_LOCAL_MODEL` doesn't point at a checkpoint |

**Renders take ~70 s** — the pipeline is being CPU-offloaded because VRAM is full. Turn on
`SELFIE_LLM_PARK` (the default) to lend the LLM's VRAM for the render's duration; it drops to
~15 s and her brain is always re-pinned afterwards, even on a failed render.

**A render never starts while she's talking** — that's deliberate. A park mid-reply would kill the
streaming turn, so a render that needs one waits for a quiet moment.

**Some of the night's dreamt selfies fail with CUDA out of memory** — she reaches her own brain
off-turn too. The DREAM selfie job describes a day, starts the render, and then asks the model
about the next day — and that request used to JIT-load the whole chat model straight back onto the
card the render was still filling, so a night with four days of backlog lost the selfies whose
render happened to overlap the next job. The mind loop's model calls now wait at the same door her
turns do, and a park waits for a call that is already running rather than evicting under it. The
log line is `park: a caller is waiting for the render to give the LLM back`; a whole render queue
is worth waiting out, because nobody is sitting there watching a dream.

**With several characters running, some of the night's selfies fail with CUDA out of memory** —
one host process, one GPU, one LM Studio server, but the park window used to be per character.
Her camera would park her *own* brain and start rendering, and the character whose night began
thirty seconds later would ask the utility model a question, which loaded the shared chat model
straight back onto the card mid-render. Every park in the log reports success while it happens,
because from each character's point of view it did. The door is now process-wide, and so is the
lock that stops two cameras rendering on one card at once.

**The first selfie after a restart works and the rest fail with CUDA out of memory** — the camera
keeps its pipeline warm between renders, and on a card that can't hold the pipeline *and* her
brain, that warmth is what fills the card. Parking frees her brain and nothing else, so it can
never reach a floor that assumes an empty card. YuriOS now measures after each render and drops
the pipeline when her brain would have nowhere to come home to; if your chat model is larger than
~6 GiB on the card, raise `SELFIE_WARM_HEADROOM_GIB` to match it. The log tells you which case you
are in: a successful park reads `park: N GiB free — enough for a resident render`, and one that
came up short now says so with a WARNING instead of going quiet.

A daemon already wedged in that state stays wedged — the VRAM is held by the running process, so
`yurios restart` is the way out.

**Replies are slow on a Mac after a selfie** — her model and the camera share the Mac's RAM. By
default the camera unloads after each shot when the two don't fit together; the log says
`not keeping the camera loaded`. If replies are still slow, check that
`SELFIE_UNLOAD_WHEN_TIGHT` is not `false`, and raise `SELFIE_WARM_HEADROOM_GIB` if her model is
bigger than about 7 GiB.

**She is slow to answer while a selfie renders on a Mac** — her model is unloaded for the render
when the two don't fit together. Your message pauses the picture at its next step and brings her
model back; the log says `pausing the render`, then `going on with the render` once you have been
quiet for 45 seconds. A message sent while the camera is still loading waits for its first step.
`SELFIE_LOCAL_HIRES=false` makes the render itself shorter.

**The local camera is still on the GPU long after the last selfie** — a hosted chat model never
trips the warm-headroom test, so the pipeline would otherwise stay in VRAM until restart.
`SELFIE_UNLOAD_AFTER_S` (default 3600) drops it after that many seconds of no renders; 0 drops
it after every shot, and a negative value keeps it loaded.

## A Checkpoints download fails

The card says why, and **Try again** (or **Resume download** for a `.part` that survived a
restart) picks up from where it stopped.

| The card says | Cause |
|---|---|
| `Civitai refused the download: check your API key…` | no `CIVITAI_API_KEY`, a wrong one, or a model that wants you signed in or its terms accepted on civitai.com first |
| `Civitai sent a web page instead of the file…` | the key is missing or wrong, and Civitai answered with its login page |
| `this model is gated…` | a Hugging Face model whose terms you accept on its page first; then save a Hugging Face token on the Checkpoints page |
| `what arrived isn't the file Hugging Face lists…` | the download was damaged, or an unfinished one of the same name was something else. It has been deleted; start it again |
| `needs … free in …, and there is …` | not enough disk for the rest of the file, counting what the downloads already running still have to write. Free space, or set `SELFIE_CHECKPOINT_DIR` to a bigger drive |
| `… is already downloading for another listing` | two cards name the same file; wait for the first |
| `the download stopped at … of …` | the connection dropped; press it again to resume |

The list itself is cached in `DATA_DIR/civitai/catalog.json`. A failed **Refresh list** keeps the
last good one, and `Some lists didn't load: …` names the lists that didn't answer. A full
refresh of Hugging Face makes up to 160 requests of the 500 it allows every five minutes, so `Hugging
Face has had enough requests for now` means what it says.

## She never says anything on her own

That's the default, and it's the conservative half of the design: most ticks end in REST, and the
default gate-2 outcome is SILENT — do it quietly and journal it.

Check the journal and the trace before turning dials:

```bash
curl localhost:8768/api/mind/journal
tail -f data/characters/yuri/traces/ticks.jsonl
```

If you genuinely want more initiative, pick a stronger preset: House settings → *Mind* → *Reaching
out to you*, or `yurios settings --reach-out eager` ([what each one sets](mind.md)). For one
character only, set it on her own page there ([how](mind.md#one-level-for-each-character)). Quiet hours
(22:00–09:00 unless you move them) are a **hard gate**, not a weight — no score gets through them.

## She talks too much

Pick a quieter preset (`yurios settings --reach-out reserved`, or on her own page for just her), or
lengthen `IDLE_TALK_MIN_S`/`IDLE_TALK_MAX_S` for the self-talk murmur. `MIND_ENABLED=false` turns the
whole autonomous half off and leaves the reactive companion intact.

## A setting is locked, or won't save from my phone

A few settings choose which programs run on the computer YuriOS runs on: her MCP servers, the Node.js
binary and the TRELLIS paths. They change only on that computer. The page marks them *Locked on this
device* and says how to change them there, or how to unlock them for your other devices with
`REMOTE_HOST_COMMANDS`. Unlocking is less secure:
[read why first](configuration.md#programs-that-run-on-this-computer).

## Telegram

- **Nothing happens** — she's in pairing mode. Message the bot; it replies with the
  `TELEGRAM_CHAT_ID` to set. Then restart.
- **`is a group or channel, not a private chat`** — she only talks in a private chat. Clear `TELEGRAM_CHAT_ID`, restart,
  message the bot directly, and set the id it replies with.
- **`Conflict: terminated by other getUpdates request`** — two runtimes on one token. Give each
  companion her own bot (`TELEGRAM_BOT_TOKEN_<ID>`), or name the owner with `TELEGRAM_CHARACTER`.
- **`held by <her>`** — healthy, not failed: the shared unsuffixed bot went to whoever started
  first. Give this one her own.
- **A local chat is not copied to Telegram** — this is the safe default. Enable
  `TELEGRAM_SEND_NON_TELEGRAM` in settings if you intentionally want cross-chat forwarding.

## Memory and the index

- Recall looks wrong after changing embeddings — the auto-reindex should have run; force it with
  `python scripts/reindex.py`.
- `EMBED_DIM` must equal the model's vector width (bge-small = 384, nomic = 768). A mismatch fails
  at reindex.
- The markdown is authoritative and the index is a cache. Hand-edit the files freely, then
  reindex.

## Migration from 0.1

`python -m yurios.migrate --check` reports without touching anything. It refuses rather than
risks: symlinked or unreadable legacy trees, an invalid `soul.yaml`, an unsupported
`vault_format`, a registry rooted at a different `DATA_DIR`, or a Vault git repo it can't commit
all abort with an explanation and **no partial character**. Your legacy directories are copied,
never moved, so nothing is lost while you sort it out.

## Still stuck

- `git -C data/characters/<id>/vault log` — every change she made to herself (history at most once a day; the files themselves are current).
- `data/characters/<id>/tool-logs/calls.jsonl` — every tool call, allowed or denied.
- `data/characters/<id>/traces/ticks.jsonl` — why she did or didn't do a thing.
- `signals.jsonl` — what woke her.

The answer to "why did she…" is in the trace. That's what it's for.

## Asking for help

```bash
yurios doctor --bundle             # writes .yurios/support/yurios-support-<stamp>.zip
yurios doctor --bundle ~/Desktop   # …or into a folder you name
```

Choose **House settings → Overview → Support bundle → Preview report**.
Open each filename to read what the ZIP will contain. Check logs for personal
details. **Cancel** leaves no file. **Save report** writes the reviewed files
to `.yurios/support/` and downloads a copy in your browser. If ten minutes
pass or another tab prepares a report, cancel and preview again. The page keeps
its last five bundles. Terminal archives and older unmarked copies stay put.

If the switchboard won’t open, choose **Preview support report** in the startup
error window. **Save report** works offline. Choose **Show in folder** to find
the ZIP. If YuriOS can’t read its settings you’ll see a limited system report.
Nothing is uploaded.

The bundle is versions, disk space, why she last stopped, the doctor's table, your settings with
every key, token and password shown only as set or not, each character's models and switches, and
the end of the server log with errors counted. It is written on your machine and sent nowhere. It
never reads her Vault, memories, journals, prompts, traces or pictures. Secrets are scrubbed from
the log too, your name is written `<user>` and your home folder `~`, but a log can still name a
page she read: open `log-tail.txt` before you attach the zip to an issue.
