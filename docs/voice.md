# Voice

Her voice loop is three seams — **ears** (STT), **voice** (TTS) and **turn-taking** (VAD) — behind
one real-time websocket. Every one of them has a fake, so she boots and runs with none of them
installed; a fake seam is simply silent, and says so on startup.

The default install gives you all three, CPU-only, no CUDA: faster-whisper ears, the kokoro voice,
silero turn-taking. Allow voice for the companion in **House settings → Overview →
Privacy and background activity**. The models can download at first use or on
startup if you configured preloading. Playback works without microphone access.
Turning off voice in House settings closes that companion’s open voice connections,
including idle ones. Text chat stays available.
That first download is about 470 MB, and the room shows how much of it has arrived.

## Using it

Open her (her World from the switchboard's **Enter**, or her text room), click into the page, then
click **start listening** (the mic button) to grant the page your microphone. Then just talk. You can interrupt her mid-sentence
— barge-in kills whatever she's saying, scripted or replied, and a barged-in turn persists
nothing: no memory line, no commit.

### Reading a line back out

Every line **she** said in the chat carries a small speaker button in its header, beside the
timestamp. Press it and she reads that line out loud again — her mouth moves with it on both
bodies, talking over her stops it, and pressing it a second time stops it too. It is not a turn:
nothing is generated, nothing is committed, and her memory never hears about it. Pressing it
while she is mid-reply waits instead — a turn cut short commits nothing, and re-reading an old
line is never worth throwing a live answer away.

It works in a muted room. Muting is "not by default", not "no": pressing the button opens the
speakers for the length of that one line and closes them again, and the mute switch itself never
moves. If her voice is not loaded yet the button pulses while it warms (the same ~20 s the room's
"loading her voice…" notice covers), and on a `fake` TTS it simply reports that she has no voice
to read with.

The wire carries the *message id*, never the text, so what comes back is always something out of
her own transcript. A line old enough to have fallen off the ring (~200 entries) says so rather
than reading out silence.

One line is the exception to "she reads the line": a report she delivered overnight shows in the
bubble as its lede with the document folded behind a card. Pressing the speaker button on one of
those reads the whole report off her desk, not the lede — headings, bullets, tables and emphasis
sanded down to plain sentences, since what is silent on the page should be silent out loud. If
the report has since left her desk, she reads the line as it stands.

### Muting her

The speaker button beside the mic is on every page (her World's panel, Live2D, text room, the
desktop window). It starts muted
on first visit and is remembered per character. While muted and not listening, typed chat takes
the text-only route and does not load the voice stack. Unmuting or starting the microphone opens
the audio socket; muting again closes it once the mic is off. The desktop window's rain is a separate
control.

## Ears (STT)

```ini
STT_BACKEND=faster_whisper        # faster_whisper | fake
STT_MODEL=base.en                 # tiny.en | base.en | small.en | medium.en | large-v3
STT_COMPUTE=int8                  # CTranslate2 quantization
```

faster-whisper runs on CTranslate2 and pulls **no torch at all** — it's the cheapest real backend
in the build (564 MB installed). Smaller models trade accuracy for latency; `base.en` is the
shipped compromise. On WSL her ears stay on the CPU, where the GPU passthrough can't reliably load
them.

An utterance that the VAD didn't confirm as real speech is dropped, and a transcript that is only
punctuation (whisper's favourite hallucination on silence) is dropped too — that's what keeps a
mechanical keyboard from starting a turn.

## Voice (TTS)

```ini
TTS_BACKEND=kokoro                # kokoro | qwen3_tts | gpt_sovits | fake
```

| Backend | What it is | Cost |
|---|---|---|
| **`kokoro`** *(default)* | CPU, faster-than-real-time, needs no GPU — leaves the whole GPU for the LLM and the body | `.[tts]`, 1.3 GB |
| `qwen3_tts` | the *designed* persona voice — authored from words once, then cloned so every utterance shares one timbre | `.[tts-qwen]`, wants CUDA |
| `gpt_sovits` | a zero-shot cloner: a client for a GPT-SoVITS server you run yourself | `.[tts-sovits]`, +2 MB |
| `fake` | silence, honestly reported | free |

### kokoro

Needs `espeak-ng` as a **system** package — install it even though a pip wheel bundles a copy.
The bundled phoneme data loses espeak-ng's own path-resolution race, and its answer to data it
can't read is to `exit(1)` the process. Kokoro checks for a working one in a child process and
falls back to the fake rather than take the server down with it.

`TTS_REGISTER` picks the voice: `default`, `late_night`, `expressive` — or any kokoro voice id
directly.

It runs on the CPU **by force**, not by preference: `KPipeline` autodetects, and its autodetect
says CUDA the moment a CUDA torch is installed for the body. On a box where the LLM already holds
the card there is nothing left to take, so the voice OOMs on its first few megabytes, degrades to
the fake, and she is silent for the rest of the session. That is what the pin prevents.

**She answers but you hear nothing?** A fake voice is silent by design, so read what actually
landed rather than what you asked for. The room captions *her voice didn't load — she's answering
in text only* the moment the socket opens on a fake; `curl localhost:8768/api/health` says the
same in `voice.tts` (while somebody is in the room — the stack is unloaded when nobody is); and
`.yurios/yurios.log` carries the reason, one WARNING at the load that failed. `yurios doctor` names
the usual one: torch 2.16 removed something kokoro and silero-vad need, so the voice wants an
older torch. Running `./install.sh --voice` again puts one in.

### qwen3_tts

The voice is **designed** once (that render is the bundled `designed.wav`) and then **cloned**
from it, because designing per-turn drifts and every utterance would sound like a slightly
different person.

```ini
TTS_BACKEND=qwen3_tts
QWEN_MODE=clone                   # clone (default, stable) | design (authors each turn, drifts)
QWEN_MODEL=Qwen/Qwen3-TTS-12Hz-1.7B-Base
QWEN_REF_AUDIO=                   # "" = the bundled designed clip
QWEN_REF_TEXT=                    # its transcript
QWEN_INSTRUCT=A warm, gentle young woman in her twenties; …
QWEN_LANGUAGE=English
QWEN_DEVICE=cuda:0
QWEN_DTYPE=bfloat16
QWEN_ATTN=sdpa                    # flash_attention_2 for lower VRAM, if installed
```

### gpt_sovits

An HTTP client for a server you run, so no model runs in-process. It's a zero-shot cloner, so
every call needs a reference clip **and its exact transcript** — the server holds no default. The
defaults reuse the bundled designed clip so it works standalone; swap `SOVITS_REF_AUDIO` for the
voice you want. That path is on the *server's* filesystem.

```ini
TTS_BACKEND=gpt_sovits
SOVITS_BASE_URL=http://127.0.0.1:9880
SOVITS_REF_AUDIO=                 # "" → the bundled designed.wav
SOVITS_PROMPT_TEXT=               # "" → its transcript
SOVITS_PROMPT_LANG=en
SOVITS_TEXT_LANG=en
```

## Turn-taking (VAD)

```ini
VAD_BACKEND=silero                # silero | fake
VAD_THRESHOLD=0.5                 # speech-probability gate
VAD_MIN_SILENCE_MS=250            # endpointing dead air
VAD_ONSET_FRAMES=3                # consecutive speech frames that confirm a new turn
VAD_BARGEIN_FRAMES=5              # …and that confirm an interruption (stricter, on purpose)
VAD_CONFIRM=true                  # server-side: require confirmed speech in an endpointed turn
FRAME_MS=32                       # audio frame size fed to VAD/STT
```

The debounce is what makes it livable. A mechanical-keyboard click is a 1–2 frame transient; real
speech sustains, so requiring a *run* of frames rejects "I typed and she stopped". Interrupting
her is held to a higher bar than starting a new turn, because a false barge-in cuts her off
mid-sentence.

If a quiet mic or an over-strict VAD is dropping real speech, lower `VAD_THRESHOLD` or turn
`VAD_CONFIRM` off — the transcript filter still catches the punctuation-only hallucinations.

## Latency

The bar is **≤ ~1.2 s from end-of-speech to first audio**. Five stages stack up to it (endpoint →
STT → prompt assembly → first token → first TTS chunk), so the loop is measured rather than
assumed: every turn writes a trace with per-stage marks *and* the one number that matters,
end-of-speech → first sample out of the speaker. Traces land in `TRACE_DIR`.

`MASK_LATENCY=true` (the default) covers the gap with a **filler**: the instant your turn ends,
before the model has produced a token, she plays a short content-free reaction ("mm—", a breath).
Real conversation is full of these and it reads as attentiveness, not lag. Two rules keep it
honest: the clips are pre-rendered once and cached (firing one is tens of milliseconds), and
filler is real audio, so the same barge-in path that kills a reply kills a filler.

`MAX_REPLY_TOKENS` (8192) is a roomy ceiling, not a target — it leaves room for a heartfelt turn,
and for a reasoning model's thinking.
A no-think reply stops when it's done and rarely nears it.

Skipping the think pass is the other half of real-time: a reasoning model that thinks before it
speaks stalls the voice loop. So while a room's voice is unmuted, her replies there skip it, typed
ones included, whatever `CHAT_THINKING` says. The room tells the server on the voice socket, and the
Thinking switch reads *off while voice is on*. Mute her and the next reply thinks again. The utility
model keeps thinking on, because it runs off the hot path.

## When she loads it

Her voice is the heaviest thing a runtime holds — on the shipped CPU defaults a warm stack costs
about **2.2 GB of RSS** and most of a minute — and nothing but `/ws/voice` ever wants it: muted
typed chat, `/api/chat`, the channels and the whole mind run on the brain alone. Browser rooms
start muted, so it loads only when someone **unmutes her or starts listening**, and is freed when
the last audio socket closes. A node with six characters registered keeps one voice resident, not
six.

```ini
VOICE_PRELOAD=false               # true = warm at boot instead (single-companion installs)
VOICE_UNLOAD_AFTER_S=60           # empty-room grace before it's freed; 0 = at once, -1 = never
```

The grace period exists because a page reload is a disconnect too, and paying twenty seconds of
model loading for an F5 is worse than holding the memory a minute longer. The first client into a
cold room waits for the models and is told so — the room captions "loading her voice…" instead of
sitting silent. `/api/health`'s `voice` block reports `loaded`, `listeners` and how many times it
has warmed this run.

What the two halves are actually worth: **not loading** saves the whole 2.2 GB for every character
nobody visits, which is the point. **Unloading** is the smaller half — it returns the weights and
some of the heap (~2.3 GB → ~2.1 GB RSS on the CPU defaults), because most of the footprint is
torch's own allocator arena, which the process keeps and re-uses; the numbers plateau across
repeated entries rather than climbing. On a CUDA voice (`qwen3_tts` on the GPU) unloading is worth
far more: the VRAM goes back to the LLM and the image forge, which is the memory that's genuinely
scarce there.

## Lip-sync

Visemes are derived from the audio she's actually producing and ride the event bus alongside it,
so her mouth matches her voice on both bodies rather than approximating it from text.

## Text only

Skip the voice stack entirely:

```ini
STT_BACKEND=fake
TTS_BACKEND=fake
VAD_BACKEND=fake
```

On a newly created `.env`, `./install.sh --thin` writes those values. It preserves an existing
`.env`, so set them yourself when converting an existing install to text-only. She's silent and
says so; the chat column, the tools, the bodies and the whole mind work exactly as before. Rerun
`./install.sh` to add the real backends later — everything is additive.

## Checking what's actually loaded

```bash
yurios doctor                      # what .env selects vs what's installed
curl localhost:8768/api/health     # {"voice": {"loaded", "listeners", "stt", "tts", "vad"}, …}
```

A missing dependency is never a hard failure: the seam falls back to its fake and logs the exact
command that fixes it.
