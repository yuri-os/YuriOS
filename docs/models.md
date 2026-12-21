# Models & connections

YuriOS talks to models through [LiteLLM](https://docs.litellm.ai/) or its bundled direct llama.cpp
provider. **The model id's prefix picks the provider** and swapping provider is a one-line change.
Fresh installs set both chat roles to `NONE`, which deliberately makes no connection until the first
dashboard load or `yurios configure` chooses a model.

The easiest start is **YuriCore**, the model made for YuriOS: the first page, House settings →
Models and `yurios configure` all offer its two quants in one click, with the one your GPU should
run marked — see the README's [YuriCore](../README.md#yuricore) section, which also covers running
it on LM Studio.

The terminal configurator has guided choices for direct GGUF, LM Studio, Ollama, and OpenRouter.
For local servers it records the endpoint and checks that the named model is available; for
OpenRouter it asks for the API key without echoing it and verifies the key before saving.

```
CHAT_MODEL=lm_studio/HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive
             ^^^^^^^^^ the route      ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ the id on that provider
```

| Prefix | Goes to | Endpoint knob |
|---|---|---|
| `lm_studio/…` | a local LM Studio server (OpenAI-compatible) | `LMSTUDIO_BASE_URL` (default `http://localhost:1234/v1`) |
| `gguf/owner/repo[:quant]` | a local GGUF through llama.cpp | `GGUF_*` |
| `ollama/…` | a local Ollama server | `OLLAMA_BASE_URL` (default `http://localhost:11434`) |
| `openai_compatible/…` | any other OpenAI-compatible server or gateway | `OPENAI_COMPATIBLE_BASE_URL`, `OPENAI_COMPATIBLE_API_KEY` |
| `openrouter/…` | hosted OpenRouter | `OPENROUTER_API_KEY` |
| `openai/…`, `anthropic/…` | their LiteLLM routes — untested, not recommended ([why](#other-providers-and-servers)) | that provider's own env vars |
| *(no prefix)* | assumed OpenRouter — the prefix is added for you | `OPENROUTER_API_KEY` |
| `NONE` | no language-model connection | choose one with `yurios configure` |

There are three model roles:

| Knob | Role | Notes |
|---|---|---|
| `CHAT_MODEL` | her reply voice | on the hot path; `CHAT_THINKING=true` by default, but a reply spoken aloud skips the think pass so a reasoning model answers at once |
| `UTILITY_MODEL` | fact extraction, summarisation, DREAM | off the hot path; `UTILITY_THINKING=true`, because quality matters more than latency here |
| `EMBED_MODEL` | her memory's vectors | see [Embeddings](#embeddings) |

The chat and utility models are usually the same id. They don't have to be — a small fast model
for the voice and a larger one for consolidation is a reasonable split.

## LM Studio

Start the server (Developer tab → **Start Server**, or `lms server start`), then:

```bash
lms get HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive   # her thinking
lms get text-embedding-nomic-embed-text-v1.5                  # her memory's embeddings
```

```ini
CHAT_MODEL=lm_studio/HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive
UTILITY_MODEL=lm_studio/HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive
LMSTUDIO_BASE_URL=http://localhost:1234/v1
EMBED_BACKEND=lm_studio
EMBED_MODEL=text-embedding-nomic-embed-text-v1.5
EMBED_DIM=768
```

**A server that requires a key.** With *Require API key* on in LM Studio's server settings, set
the key it gave you — in House settings → Models → Local model servers, with `yurios configure`
(it asks), or in `.env`:

```ini
LMSTUDIO_API_KEY=sk-lm-…
```

Every call to `LMSTUDIO_BASE_URL` carries it — chat, the model list, preloading, the context probe,
embeddings — and nothing else does: a [connection profile](characters.md#connection-profiles)
that points a character's LM Studio at another server brings that server's key, or none. Without
it each call is a 401, which YuriOS can't tell from a server that isn't running: no preload, a
context window of `CONTEXT_LENGTH` rather than the loaded one, and — with the direct GGUF runtime
installed — her turns moved to llama.cpp.

**Why an uncensored model:** she's a companion, not an assistant. A refusal-trained model plays
her badly — it breaks character to decline, which is the one thing a person in the room never
does. Any model works; this is a recommendation about *voice*, not a requirement.

### Preloading and the eviction problem

`LMSTUDIO_PRELOAD=true` (the default) loads the chat model — and the embedder, if
`EMBED_BACKEND=lm_studio` — at boot and **pins** them, with no idle unload.

Leave it on. Chat and embeddings share one server, and LM Studio's JIT loader unloads the last
JIT-loaded model to serve the next request: without pinning, every turn evicts one model to load
the other and pays the reload — seconds per turn, forever. Nothing in your LM Studio config is
touched; this is the Load button over HTTP. `LMSTUDIO_LOAD_TIMEOUT_S` (600) only has to cover a
cold load off disk.

### Direct GGUF, no LM Studio

The first-run picker and `yurios configure` offer YuriCore first (`yurios/models.py`), with the
quant that fits your GPU marked as recommended. Choosing it writes:

```ini
CHAT_MODEL=gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0      # or :Q4_K_M
UTILITY_MODEL=gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0
```

Any other Hugging Face GGUF repository works the same way, as `gguf/<owner>/<repo>`; with no
`:quant` on the id, `GGUF_QUANT` (default `Q4_K_M`) picks the file.

YuriOS resolves the matching `*.<quant>.gguf` file in that Hugging Face repository, downloads it
once to the ignored `./models` Hugging Face cache, and runs it directly with llama.cpp. Chat and
utility work share one loaded context. Before the daemon loads the file, YuriOS checks the GGUF
header and creates a llama context in a sacrificial child process. A native llama.cpp failure —
including an offload assertion that Python cannot catch — therefore fails one preflight instead of
killing the server. The loader then falls back in order from the requested profile to full GPU
offload, CPU, Flash Attention off, and finally an 8192-token window; the first passing profile is
what the daemon loads and reports on the context gauge. The default installer includes this runtime;
a manual install needs `pip install -e ".[llm]"`.

For another GGUF source, make `CHAT_MODEL` and `UTILITY_MODEL` its `gguf/<Hugging Face repo>` name.
To pick a quant other than `GGUF_QUANT`, put it after a colon, as llama.cpp's own `-hf` flag does:
`gguf/owner/repository:Q8_0`. A file whose name carries no quant label is named whole —
`gguf/owner/repository:model.gguf`. In Settings → Models, choose **GGUF (built-in)**, type or paste
the repository (its `huggingface.co` address works too), and the box beside it lists the quants that
repository actually serves. A model split across several `-0000N-of-0000M.gguf` files is not offered:
it is not one download.

A GGUF that is not on disk yet downloads in the background — from the moment you save it in
Settings, and again at boot if a restart cut it short. You can watch it under the picker, on the
switchboard's banner, on her room's boot gate (`mind · language model`), and in `yurios log`. Until
it has downloaded and loaded once, she answers "her model isn't ready yet" with how far along it is.
Before the download starts, YuriOS checks there is room for the file, plus half a gigabyte to
spare. If there isn't, the download fails at once, naming the file, what it needs and what's free.
It tries again a minute later, so freeing space is all it takes. Under WSL the room that counts is
also the Windows drive holding WSL's virtual disk: inside WSL, `df` reports the virtual disk's
maximum size (hundreds of GB), not what Windows has left.

`GGUF_REPO` is for an id that cannot name its repository — the `lm_studio/…` fallback below. A
`gguf/owner/repository` id always downloads from the repository it names.

The same rule decides the fallback an `lm_studio/…` model takes while LM Studio is down: it is
fetched from `GGUF_REPO`, or else from the id after `lm_studio/`. An id that cannot be a
repository — one with no `owner/`, or LM Studio's own `name@q8_0` form — takes no fallback at all.
Her calls then fail the way a down server does, and she is back as soon as it answers, instead of
being parked on a runner that can never find her model.
**How much goes on the GPU.** `GGUF_N_GPU_LAYERS=auto`, the default, is worked out when the model
loads, from three real numbers: the file's size, what its header says the context cache and any
recurrent state cost at your context length, and how much of the card is free right now — so her
embedder, a voice, or another program already on the card is counted. If it all fits, every layer
goes on the GPU; if not, as many whole layers as the free memory holds. The one-time preflight then
proves that choice in a sacrificial process, and steps down (full GPU, then CPU, then without
Flash Attention, then a shorter context) if it is wrong. The log says what it found:

```text
GGUF fit: 10.1 GiB free of 15.9 GiB on NVIDIA GeForce RTX 5070 Ti; this file needs 7.4 GiB at 32768 tokens → every layer on the GPU
```

The answer is recorded with the preflight, so later starts load directly. If a recorded answer
stops loading — the card has less free than when it was measured — it is forgotten, and the next
start measures and probes again. `-1` forces every layer,
`0` the CPU, and a number that many layers. Offload needs a GPU build of `llama-cpp-python`
(Vulkan, CUDA or Metal); with the CPU-only wheel, `auto` means the CPU. A model choice made through
the first page, Settings or `yurios configure` writes `auto`, a 32k context and Flash Attention.

For a YuriCore quant the same arithmetic runs before the download, which is how the first page,
Settings → Models and `yurios configure` know which quant to recommend for your card (see the
README's [YuriCore](../README.md#yuricore) section).

### GPU offload

PyPI ships only `llama-cpp-python`'s source, and building it needs a compiler a fresh machine does
not have, so `./install.sh` takes a prebuilt wheel from its author's index instead:

- **Linux with an NVIDIA card:** the **Vulkan** wheel, checked against a hash the installer
  carries, plus the system's Vulkan loader (`libvulkan1`). It reaches the card through the
  graphics driver's own Vulkan support, so there is no CUDA toolkit to install. On an RTX 5070 Ti,
  YuriCore-9B Q8_0 runs with every layer on the card at about 5,000 tokens a second reading a
  prompt and 63 writing. If it won't install or load, the installer says so and takes the CPU
  wheel; a rerun tries again.
- **Windows (the installer):** nothing to choose. It carries the CPU build and the Windows
  Vulkan wheel, and each start takes the Vulkan one when there is an NVIDIA card and it loads,
  as the Linux AppImage does. It needs only the Vulkan support every GPU driver installs.
- **Mac (the app):** nothing to choose. It carries the **Metal** wheel, checked against a hash
  its build carries, and every Apple silicon Mac has Metal, so her model runs on the Mac's GPU.
  The GPU shares the Mac's memory, so on a 16 GB Mac take YuriCore's Q4_K_M.
- **Windows (WSL):** the CPU wheel. Inside WSL the card is reached through a translation layer,
  so the installer recommends **LM Studio on Windows** as the way to run her model (it asks, and
  yes is the default), with YuriCore loaded in it.
- **Linux with an AMD GPU** (a Radeon, or a Ryzen AI Max / Strix Halo) and no NVIDIA card: the CPU
  wheel, because the Vulkan wheel is reviewed on NVIDIA only. The installer recommends **LM
  Studio** instead, on its Vulkan or ROCm runtime. It can't measure an AMD card, so it lists the
  GPU memory each YuriCore quant needs.
- **No GPU:** the CPU wheel.

Where a gguf/ model would land on the CPU, a server can run it on the GPU instead. Any of them is
one choice on the first page: [LM Studio](#lm-studio), [Ollama](#ollama) (NVIDIA, Apple silicon,
and the Radeon cards its ROCm build supports), or [any OpenAI-compatible
server](#other-providers-and-servers) such as llama.cpp's own `llama-server`. With no GPU, a
hosted model on [OpenRouter](#openrouter) is the fast answer.

A GPU build compiles its kernels the first time each shape runs, about 17 seconds for YuriCore on
the card above. She does that as she loads, before her boot line says she is ready, so your first
message doesn't wait on it.

`yurios status` (`Runs on`), `/api/health` and the chat-model readout in every room say where her
model landed, and why when it is the CPU beside a card.

Reruns of `./install.sh` replace a CPU build on a machine with a card and keep any GPU build. That
includes a CUDA build you compiled yourself, which needs the CUDA toolkit (`nvcc`) and takes tens
of minutes:

```bash
CMAKE_ARGS="-DGGML_CUDA=on -DGGML_NATIVE=off -DCMAKE_CUDA_ARCHITECTURES=75-real;80-real;86-real;89-real;90" \
  uv pip install --python .venv/bin/python --no-binary llama-cpp-python \
  --reinstall-package llama-cpp-python "llama-cpp-python==$(sed -n 's/^llama-cpp-python==//p' constraints.txt)"
.venv/bin/python -c "import llama_cpp; print(llama_cpp.llama_supports_gpu_offload())"   # True
```

### Context length

`CONTEXT_LENGTH` is her context window in tokens. `GGUF_FLASH_ATTN=true` is enabled by
default for direct GGUF models; it is required for Gemma 4 to use a long context efficiently.
Set `GGUF_CONTEXT_LENGTH=0` to inherit `CONTEXT_LENGTH`. `CONTEXT_LENGTH=0` means
"whatever the provider defaults to" —
for LM Studio that's the per-model config its own UI would load with, often far below what the
model can do, which is how a good long conversation ends in *"Context size has been exceeded"*
and a lost reply.

Set it and the number becomes real twice over: her model is pinned at that size, and the masthead
shows prompt tokens against it, so you watch the window fill instead of finding out when a turn
fails. Bigger costs RAM/VRAM for the KV cache — **8192 is a floor, 32768 is comfortable**; your
machine decides. `GET /api/context` reports the same numbers to anything that isn't the page.

## Ollama

```bash
ollama pull <your-model>
ollama pull nomic-embed-text
```

```ini
CHAT_MODEL=ollama/<your-model>
UTILITY_MODEL=ollama/<your-model>
OLLAMA_BASE_URL=http://localhost:11434
EMBED_BACKEND=ollama
EMBED_MODEL=nomic-embed-text
EMBED_DIM=768
```

`OLLAMA_BASE_URL` is also what the settings panel queries to list the models you've actually
pulled (`GET {base}/api/tags`), so the model field becomes a browse instead of a guess.

## OpenRouter

```ini
OPENROUTER_API_KEY=sk-or-…
CHAT_MODEL=openrouter/<vendor>/<model>
UTILITY_MODEL=openrouter/<vendor>/<model>
```

No route sends app-attribution headers: nothing on a request names YuriOS, and LiteLLM's own
`HTTP-Referer`/`X-Title` defaults are sent blank, so the spend is billed to your key and filed
under no app. Note that a hosted chat model means
her conversation leaves your machine — the local routes above are the default for a reason.

Embeddings never go to OpenRouter: YuriOS has no OpenRouter embedding backend. Keep
`EMBED_BACKEND` on `lm_studio`, `ollama` or `sentence_tf` so the memory index stays local.

## Other providers and servers

YuriOS passes `openai/…` and `anthropic/…` model ids through to LiteLLM, and has a route of its
own for every other OpenAI-compatible server:

**OpenAI and Anthropic (not recommended).** These routes are passed through and connect, but
they have not been tested with YuriOS. Their safety tuning is likely to be too restrictive for a
companion: a refusal-trained model breaks character to decline. For a hosted model, use
OpenRouter or an OpenAI-compatible service with an uncensored or roleplay-tuned model instead.
If you still want to try one, use the prefix and set its environment variable:

```ini
CHAT_MODEL=openai/gpt-4o-mini        # OPENAI_API_KEY in the environment
CHAT_MODEL=anthropic/claude-…        # ANTHROPIC_API_KEY
```

**Any OpenAI-compatible server or gateway** (Venice, Orca, vLLM, llama.cpp's server, LocalAI,
a proxy). Use the `openai_compatible/` route:

```ini
CHAT_MODEL=openai_compatible/<model-id-that-server-serves>
UTILITY_MODEL=openai_compatible/<model-id>
OPENAI_COMPATIBLE_BASE_URL=https://<host>/v1
OPENAI_COMPATIBLE_API_KEY=…          # if it wants a bearer token
```

It is plain OpenAI chat completions and nothing else — no LM Studio preload, no GGUF fallback,
no context probe — and its key goes to `OPENAI_COMPATIBLE_BASE_URL` alone. A server with no key
is sent a fixed placeholder, never some other key from your environment. Settings → *browse*
lists what the server's `/models` serves. Two things it cannot learn from a plain OpenAI server:
whether the model sees pictures (set `CHAT_IMAGE_INPUT=on` if it does), and the exact prompt
size, so the context gauge estimates. Thinking-off sends `reasoning_effort: "none"` and puts
nothing in her prompt. `yurios configure --provider openai_compatible --base-url … --api-key-stdin`
saves all of it, reading the key from standard input so it never sits in your shell history or the
process list (`--api-key …` also works).
Additional LiteLLM provider prefixes are not currently passed through unchanged.

## Embeddings

Her memory's vectors are always computed locally. Three backends:

| `EMBED_BACKEND` | Where it runs | Needs |
|---|---|---|
| `sentence_tf` *(default)* | **in-process**, via sentence-transformers | included with YuriOS; model weights download once |
| `lm_studio` | the same LM Studio server as the chat model | a running server with an embedding model loaded |
| `ollama` | a local Ollama server | nothing beyond the base install |

`EMBED_MODEL` and `EMBED_DIM` must match the backend — a mismatch fails at reindex. Common pairs:
`text-embedding-nomic-embed-text-v1.5` @ 768, `BAAI/bge-small-en-v1.5` @ 384.

### Switching embedding backends

The default is fully local and requires no server:

```ini
EMBED_BACKEND=sentence_tf
EMBED_MODEL=BAAI/bge-small-en-v1.5
EMBED_DIM=384
```

To reuse an LM Studio embedding model, start its server, load the model, then set:

```ini
EMBED_BACKEND=lm_studio
EMBED_MODEL=text-embedding-nomic-embed-text-v1.5
EMBED_DIM=768
```

For Ollama, pull `nomic-embed-text` and set `EMBED_BACKEND=ollama`,
`EMBED_MODEL=nomic-embed-text`, and `EMBED_DIM=768`. There is no OpenRouter embedding option:
OpenRouter can power chat, but memory vectors always remain local.

Changing any of the three re-indexes the Vault from its `.md` files automatically (there's a
fingerprint check), so switching later is safe — it just costs one reindex. You can force one
with `python scripts/reindex.py`.

## Per-character models

Everything above sets the **house default**. Each character may take her own chat model, utility
model, named connection profile and model knobs (temperature, the reasoning switches, the reply
cap, the context window) in her registry record; a blank model field means "inherit the `.env`".
So one companion can run on a 4 B local model while another answers from OpenRouter, on one node,
from one config file.

Two front ends edit exactly the same record:

- **The gear in her room** — the top panel of the settings dialog is hers, the rest is the house's
  `.env`. Each field's placeholder names what she would inherit if you left it blank.
- **The switchboard's profile drawer** — the same fields on the character board.

[Characters → connection profiles](characters.md#connection-profiles) explains the host-owned
endpoint and credential grants. A character selects one by name; she cannot write an endpoint or
choose an environment variable directly. The key itself never enters either registry file — the
profile's `api_key_env` names the environment variable it is read from. Custom keys use
`YURIOS_MODEL_API_KEY_*`; OpenRouter may use `OPENROUTER_API_KEY`. The dedicated namespace keeps
unrelated process secrets out of model connections while allowing a character to be copied to
another machine without carrying a secret.

Because her record wins, changing `CHAT_MODEL` in `.env` does **not** move a character who has one
of her own — she keeps connecting where her record says, which is how an install whose `.env` reads
`gguf/…` ends up dialling LM Studio at boot. So `yurios start` prints who connects where before it
launches anything:

```
Characters and the model each one connects with:
  * Adia [adia]  gguf/HauhauCS/Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced
  * Yuri [yuri]  lm_studio/gemma4-12b-…  → http://localhost:1234/v1
      her own settings, not the house's:
        chat_model    = lm_studio/gemma4-12b-…  (house: gguf/HauhauCS/Gemma4-12B-…)
        chat_thinking = False  (house: True)
  Those are character settings, not .env — `yurios configure` can clear them.
```

`yurios configure` offers the same thing at the moment it matters: after saving a new house model it
lists any character who does not use it and asks whether to clear her own settings.
`yurios configure --clear-character-models` does it without prompting, and on its own — with no
`--model` — it puts every character back on whatever `.env` already says. Clearing takes her model
bindings, endpoint, key variable and model knobs; her voice, body, loops and Vault are untouched.
Restart for it to take effect.

## Can she see pictures?

A multimodal chat model takes an image alongside the words, and where the model can take one,
the composer in every room grows a paperclip: click it, paste a screenshot into the line you are
typing, or drop a file on the bar. Telegram photos become the same kind of turn. She keeps her
voice on an image turn — the picture goes up over `POST /api/uploads` first and the turn carries
only its id, so nothing changes about the path the reply is spoken on.

Whether she can is asked at boot, of the provider, not guessed from the model's name:

| Route | what is asked |
|---|---|
| LM Studio | `GET /api/v1/models` → `capabilities.vision` (older builds: `/api/v0/models` → `type: vlm`) |
| Ollama | `POST /api/show` → `vision` in `capabilities` |
| OpenRouter | `GET /api/v1/models` → `image` in `architecture.input_modalities` |
| anything else | LiteLLM's bundled model map |

`/api/health` reports the answer as `image_input`, with `image_input_detail` saying who said so.
Set `CHAT_IMAGE_INPUT=on` or `off` in `.env` to override it — a probe does not get the last word
on something you can see with your own eyes. The answer is re-asked when you change her model
mid-conversation, so the paperclip appears and disappears with the model rather than at the next
restart.

Every picture is re-encoded before she sees it: capped at `CHAT_IMAGE_MAX_PX` on the long side,
EXIF orientation applied and the rest of the metadata dropped. The image rides one prompt — the
turn it came with — and what stays behind in her memory is a note that there was one, because a
photo re-sent with every later turn would eat the window it was small enough to fit.

## Changing models mid-conversation

**Her** model, route, key and knobs apply the moment you save — no restart, no lost session.
Whatever she is mid-sentence about finishes on the model it started on; the next thing she says
comes from the new one, with the same memory, the same mind and the same voice. A newly chosen
LM Studio model is pinned in the background, so the first turn after a swap may wait on the load.

The **house** knobs in `.env` are still read once at boot — the gear panel says so after a save,
rather than pretending to hot-apply — as is the embedder, which re-indexes the Vault when it
changes. Her memory, persona and history are model-independent either way: swapping the model
does not cost you the companion.

## Checking what's wired

```bash
yurios doctor                      # what .env selects vs what's installed
curl localhost:8768/api/health     # what's actually running right now
```
