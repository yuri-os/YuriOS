# Selfies — her camera

`take_selfie` and `show_picture` are the two of her [hands](tools.md) that share a camera, and
the ones that teach the lesson the others can't: **a slow tool must not sit inside the turn.** A render takes 10–30 seconds; dead air
after her lead-in would read as a hang.

So the tool starts work and never awaits it:

```
pass 1   "hold on, let me take one~ [[take_selfie {"scene": "window"}]]"
server   validates the arguments, returns {"status": "started"} immediately
pass 2   she finishes the turn knowing the shot is coming — no dead air
(async)  the lab renders off-turn → saves the PNG + a provenance sidecar →
         posts it into the chat → offers one spoken line about it, if she's free
```

If she's mid-conversation when the photo lands, the spoken line is dropped: the image is already
in the chat, and she never talks over you. A failed render becomes a quiet message in the chat —
never a crash, and never silence about a promise she made.

**While you wait**, a row above the message box says what the camera is doing (waiting its turn, loading,
drawing, sharpening, finishing), how long it has been, and about how long is left. A local camera
counts its steps and works the time out from them; before the first few, and for a hosted camera,
the estimate is what the last renders from the same model took. The first render from a model has
no estimate until its steps give one. The row stays in view while you chat or scroll, and the
picture replaces it. Pictures she takes for herself, and ones you ask for from the gallery,
don't show a row.

## Choosing a backend

```ini
SELFIE_BACKEND=off                # openrouter | diffusers | krea2 | anima | mock | off
```

| Backend | Where it renders | Needs |
|---|---|---|
| **`off`** *(default)* | no camera at all | — |
| `openrouter` | hosted — the GPU stays free for her voice | `OPENROUTER_API_KEY` |
| `diffusers` | **your** GPU, in-process: an SDXL checkpoint | `.[forge-local]` + a checkpoint |
| `krea2` | **your** GPU, in-process: a Krea 2 transformer, INT4 | `.[forge-krea2]` + a checkpoint + HF access |
| `anima` | **your** GPU, in-process: an Anima transformer, bf16 | `.[forge-local]` + a checkpoint |
| `mock` | deterministic placeholder cards | nothing — keyless, offline. Only when this name is set |

With `SELFIE_BACKEND=off` neither tool is advertised to the model: no hand, rather than a dead one.

**A backend that can't run is never swapped for `mock`** — no key, missing dependencies, a
missing checkpoint (say, on a drive that isn't mounted), or no access to a gated repo. Boot logs
one loud WARNING and `/api/health` reports the truth (`"diffusers (unavailable — its checkpoint
isn't there (…))"`). Each shot she takes meanwhile fails with a quiet note in the chat saying why,
rather than arriving as a placeholder card. The camera asks again before every shot, so mounting
the drive brings it back without a restart. A key [takes a restart](#openrouter). `mock` only
renders when `SELFIE_BACKEND=mock` asks for it.

## OpenRouter

```ini
SELFIE_BACKEND=openrouter
OPENROUTER_API_KEY=sk-or-…
SELFIE_MODEL=bytedance-seed/seedream-4.5     # the cheap everyday one
# SELFIE_MODEL=sourceful/riverflow-v2.5-pro  # the brand-art register
```

Any OpenRouter image route works — the backend asks for `["image"]` modalities and retries once
with `["image","text"]`, so no per-vendor registry is needed. Requests carry no app-attribution
headers, so the spend is billed to your key and filed under no app.

Her camera uses `OPENROUTER_API_KEY` and no other key. One in `$OPENROUTER_TOKEN` or
`~/.config/openrouter/key` is ignored, so pictures are never billed to an account you didn't
choose for her. After adding or changing the key, restart YuriOS, then allow her pictures again
under House settings → **Privacy and background activity**: permission given for one account
doesn't carry over to another.

## Choosing a checkpoint

**House settings → Pictures → Checkpoints** does the finding and fetching for you, from Civitai and
from [Hugging Face](#from-hugging-face). It lists
Civitai's most-downloaded checkpoints, of all time and of this week, for every family her camera
can load (SDXL Illustrious, NoobAI, Pony and 1.0, Anima, Krea 2 and Krea 2 Turbo), and the Hugging
Face models whose file it can load. Each card says
what this build will do with it:

| Status | Meaning |
|---|---|
| Ready | loads as-is |
| Loads | works, but her prompt wording isn't tuned for it (Pony, plain SDXL) |
| Check | loads with a caveat (an SDXL v-prediction model, or a Turbo or Lightning one that wants fewer steps), or a file that can only be checked once it's downloaded (a Krea 2 INT4, a gated model) |
| Not supported | this build can't load it yet; the card links to a prefilled GitHub issue to ask for it |

1. For Civitai, paste your API key (civitai.com → Account settings → API keys) into the page. It is
   saved to `.env` as `CIVITAI_API_KEY` and works at once, with no restart.
2. Press **Download** on a card. The file streams on the server into `SELFIE_CHECKPOINT_DIR`
   (blank means the folder `SELFIE_LOCAL_MODEL` is already in, else `./models/checkpoints`). You
   can leave the page. A download the server was stopped in the middle of resumes where it left
   off.
3. When it lands, its header is checked: the right Krea 2 layout, the 2B Anima, no surprises. Press
   **Use for her camera**, then restart. That sets `SELFIE_LOCAL_MODEL`, and `SELFIE_BACKEND` to
   `diffusers` if it named something that can't render the file.

Select **Prompts** beside a downloaded checkpoint to edit its positive quality and negative
prompts. **Restore defaults** followed by **Save prompts** removes both overrides. Clear just
one box to reset that field. Edits apply to the next shot across the house unless the character
has her own override. They work even before you select **Use**.

Illustrious, NoobAI and unlisted SDXL checkpoints start with `masterpiece, best quality, amazing quality`
and the base negative `bad quality, worst quality, worst detail, sketch, censor`. The cached
catalog identifies Pony and plain SDXL variants by exact filename for score tags or general
quality wording. Anima has its own quality tags. Krea 2 and hosted cameras use prose. These
are starting points. For example, remove `sketch` from a model’s negative if you want sketches.

The page shows SFW models and PG/PG-13 previews by default. **Include NSFW** shows the rest.
**Downloaded** narrows the list to what is already on this machine, and **On this machine** lists
every checkpoint in the folder with its check, including ones you fetched yourself.

A card tagged **paid** is in Civitai's Early Access: it costs Buzz, sometimes only until a date the
card shows. Buy it on its Civitai page first, then **Download** works with your key.

**Freeing disk space:** press **Delete** beside a file under **On this machine**, or on its card,
then press again to confirm. Unfinished downloads can be deleted the same way. The heading shows
how much the folder holds and how much the disk has free. The checkpoint her camera is set to can't
be deleted: choose another one, or press **Stop using** first. Without a checkpoint her local camera
can't take pictures.

Many versions come as more than one file: an fp16 and an fp32, a full and a pruned. A card shows
each one as a button with its precision and size, and marks the best match ★. That's the file
already in the precision her camera computes in (fp16 for SDXL, bf16 for Anima). A wider file is
cast down when it loads, so it makes the same pictures for a bigger download. The page recommends
it but doesn't insist: press another file's button and download that instead. Files that are
already here are ticked ✓. A file this build can't load, such as a Krea 2 INT8 beside its INT4,
says why and has no Download button. Several downloads, including two files of one model, run side
by side. Each one checks there is room for itself on top of what the others still have to write.

The search box above the filters narrows the list as you type, matching the name, version,
creator or file. When nothing in the list matches, a pause in typing asks both sites. Press Enter, or
**Search both sites for …**, to ask even when something does match. What they find joins the
cached list tagged *from a search*, stays there after **Refresh list**, and downloads like any
other card. A model built on a base her camera can't load (Flux, SD 1.5…) still turns up, filed
under *Other base models* and marked *Not supported*.

### From Hugging Face

Most checkpoints on Hugging Face download with no account and no key. Its listings don't say
whether a file is a whole checkpoint, so the page reads the header at the front of each file (a few
hundred kB, not the 7 GB behind it) and lists only what her camera loads. That takes about a minute
the first time, and seconds after that. Use **Both sites / Civitai / Hugging Face** to see one at a
time.

- **Paste a link.** Put the address of a model, or of one `.safetensors` file in it, in the search
  box. It joins the list, or the page says why her camera can't use it. The usual reason is that its
  weights are split into separate parts (`unet/`, `vae/`, …): her camera reads a single file.
- **Previews** aren't rated there, so with **SFW only** they are blurred until you press one. Many
  models have no preview at all.
- **The same file on both sites:** a Civitai card then offers **Get it from Hugging Face instead**,
  which needs no key.
- **Family not named** means the page doesn't say which SDXL family the model belongs to. It loads,
  and keeps the camera's usual quality wording; change that with **Prompts**.
- **Gated** models want you to accept their terms first. Do that on the model's page while signed in,
  then make a read token (huggingface.co → Settings → Access Tokens) and paste it into the page. It
  is saved to `.env` as `HF_TOKEN` and sent only to huggingface.co.

Every download is checked against the SHA-256 Hugging Face lists for it.

## Local SDXL (`diffusers`)

Her own camera, on your own GPU, with no third party. The model is loaded **in-process** — there's
no A1111 or ComfyUI to install and run alongside.

It needs torch on a GPU: an NVIDIA card with the CUDA build (the installer's GPU choice), or Apple
silicon. The installer offers only the CPU and CUDA builds of torch, so on an AMD GPU (a Radeon,
or a Ryzen AI Max / Strix Halo) the local camera renders on the CPU, which takes minutes an image.
Use `openrouter` there. Where her language model runs doesn't change this: LM Studio, Ollama or a
hosted model leaves the camera as it was.

```bash
pip install -e ".[forge-local]"      # or ./install.sh --forge-local
```

Then get a checkpoint. The reference pick is an Illustrious-lineage SDXL `.safetensors` from
Civitai — a [Pie Model](https://civitai.com/models/1593793/pie-models) (Lemon = general anime,
Nutella = sharp linework, Blueberry = semi-realistic). ~7 GB; a free Civitai account may be
required; the model's own license applies. Any Illustrious-family base works, and swapping models
later is swapping one path. **LoRA is not wired in this build** — base checkpoint only. The
easiest way is the [Checkpoints page](#choosing-a-checkpoint). It downloads the file
and sets the two lines below for you.

```ini
SELFIE_BACKEND=diffusers
SELFIE_LOCAL_MODEL=/path/to/checkpoint.safetensors
SELFIE_LOCAL_DEVICE=cuda          # cpu is for emergencies — it crawls
SELFIE_LOCAL_STEPS=30
SELFIE_LOCAL_CFG=5.0
SELFIE_LOCAL_HIRES=true           # upscale 1.5× + low-denoise img2img second pass
SELFIE_LOCAL_HIRES_SCALE=1.5
SELFIE_LOCAL_HIRES_DENOISE=0.35
SELFIE_LOCAL_CPU_OFFLOAD=false    # true = ~2× slower, much less VRAM
```

Those defaults are the Pie author's own (DPM++ 2M / Karras / 30 steps / CFG 5 / hires fix on).
VRAM: ~7 GB fp16 next to a ~6.7 GB LLM fits a 16 GB card; turn on `SELFIE_LOCAL_CPU_OFFLOAD` if
you need the headroom.

The shipped `yuri.yaml` already carries the booru-style quality preamble these bases expect, so
prompts need no changes.

## Krea 2 (`krea2`)

Same knob, different architecture. If `SELFIE_LOCAL_MODEL` is a Krea 2 export rather than SDXL,
`SELFIE_BACKEND=diffusers` **notices** — it reads the file's safetensors header without loading a
byte of tensor data — and routes to the krea2 backend. Nothing to change.
`SELFIE_BACKEND=krea2` forces it, for a file whose header doesn't say.

That path needs two extra things:

1. `pip install -e ".[forge-krea2]"` (adds comfy-kitchen), and
2. Hugging Face access to the **text encoder + VAE**, which these single-file checkpoints don't
   carry: accept the licence at <https://huggingface.co/krea/Krea-2-Raw> while signed in, then
   save a Hugging Face token on the [Checkpoints page](#choosing-a-checkpoint) (`HF_TOKEN`) and
   restart, or run `huggingface-cli login`. Fetched once and cached; the repo's own
   transformer weights are skipped — yours replace them.

```ini
SELFIE_KREA2_STEPS=0              # 0 = read it off the checkpoint
SELFIE_KREA2_CFG=-1               # -1 = read it off the checkpoint
```

The weights are **never dequantized**: a Krea 2 transformer is ~12.5 B parameters (~23 GB at
bf16, which fits nothing), so the INT4 file runs as-is at ~6.4 GB resident — smaller *and* faster
than unpacking it. Sampling differs from SDXL's, which is why it gets its own two knobs — roughly
8 steps at guidance 0.0 for a turbo/TDM export, 28 at 4.5 for a base one. Set them only to
override what the checkpoint says.

## Prompt wording — prefix, postfix, negatives, per model

A selfie starts from the current character’s visual traits and the shot you describe.
On import and startup, the camera extracts short visual clauses from the card or the SOUL
appearance section. It leaves the SOUL untouched. At startup, untouched legacy files that
can be reproduced exactly get a one-time backup in `appearance.yaml.bak`. The camera tracks
generated output in `appearance.derived.json`. Custom files stay yours. Use **Review visual
traits** to compare the source with a candidate. Extraction runs locally by default. The
utility button sends the displayed character’s appearance material (up to 6,000 characters,
possibly from an unstructured card) to the configured utility model. Review the suggestion
before applying. An accepted edit becomes your own and automatic refresh stops.

A free-form `look` or slot removes shipped style text. A requested `style` replaces even custom
style prefixes and postfixes. Both keep quality wording. With `mode: minimal` you skip quality, style defaults, generic negatives and live
context. Your `avoid`, selected template exclusions, personal exclusions, trigger and
identity still apply. SDXL moves long identity descriptions behind the shot and style to
the end. Other cameras use prose. OpenRouter appends exclusions once as an Avoid section.
An unfamiliar checkpoint in a supported family needs no separate profile. The camera cannot
guarantee a particular model will follow every description.

**Chat description format** controls how she writes the shot. SDXL defaults to
**Compact phrases** and other cameras to **Natural sentences**. Choose **Inherit**
to follow the broader setting. A format change applies on the next chat turn.

For SDXL with a direct local GGUF chat model, **Compact phrases** gives a long chat
draft a second pass. Above 48 estimated tokens the local model reads just your
message and the draft. It takes the outfit from the draft unless you change it.
Include any pose, setting or framing you want to keep in your message.
The defaults are a front view and full body. If the answer is malformed or exceeds 30 words
or 48 estimated tokens, she tries once more. Both attempts share 45 seconds.
If neither meets the targets, she keeps the shortest complete edit that reduces
the estimated token count, even if the second attempt fails.
Your message stays local during the edit. The usual rating step sees the resulting
scene. Your own Studio, CLI and API shots, autonomous shots and minimal mode skip the edit.

Compare the original tool call with `template.look` in the image sidecar.
`plan.compaction` says `local` for first-pass success, `local-retry` for second-pass
success and `local-over-target` for a shorter edit above the targets. Skipped edits
say `unchanged`. If both edits fail to improve the draft, the last reason is
`invalid-json`, `invalid-fields`, `not-shorter`, `timeout`, `unavailable` or
`model-error`. Select **Natural sentences** to keep the chat
model's initial description.

You can set this format, positive quality, style prefix, postfix, base negative and person negative

- for **every model**, for **one kind of model** (`sdxl`, `krea2`, `anima`, `openrouter`, `mock`),
  or for **one model** — a checkpoint's file name, or a hosted model id — so two checkpoints of the
  same family can differ;
- by **the house** (every character inherits it) or by **her** (beats the house's, everywhere).

Edit them in the studio: her page → **Selfies** → **Prompt wording**. Pick *Her* or *Every
character*, pick what it's for (her camera's own model is preselected), and type. Each field says
where its current value comes from, an empty one inherits, and **Preview saved wording** shows
the prompt, exclusions, sources, omissions and token counts for a sample shot without rendering.
Counts are estimates unless local tokenizers are already loaded. Each SDXL chunk holds 75
content tokens. Krea 2 and Anima expand their usual 512-token context for longer prompts up to
4,096 tokens, which can cost more memory. Longer inputs may be truncated. Check the preview
and the sidecar’s `plan.tokens` for overflow. Empty shots can rotate, and live context can change between preview and render.
The next shot picks up saved wording and identity changes without a restart.

On disk it's YAML, and hand-editable:

```yaml
# data/selfie-prompts.yaml (the house) — or data/characters/<id>/selfie-prompts.yaml (hers)
quality_postfix: "…"                  # every model
architectures:
  anima:
    quality_preamble: "masterpiece, best quality, score_7, …"
models:
  anidreamTruehentai_v10.safetensors:
    base_negative: "worst quality, low quality, score_1, …"
```

Precedence: the shipped register (`forge/characters/_register.yaml`, which already words Anima its
own way) < the house file < her `appearance.yaml` < her own file. Within one of those, the narrowest
setting wins. A file with a typo is skipped with a warning; the shot still renders.

## Anima (`anima`)

Same knob again. An **Anima** checkpoint (Civitai lists its base model as "Anima") is a ~2 B
Cosmos diffusion transformer with a Qwen3 text encoder — not SDXL, so the SDXL loader can't read
it. `SELFIE_BACKEND=diffusers` reads the header and routes it to the anima backend;
`SELFIE_BACKEND=anima` forces it.

Nothing to install beyond `.[forge-local]`. The checkpoint holds the transformer and its text
adapter only; the text encoder, tokenizers and VAE (~1.5 GB) are fetched once from the public
[`circlestone-labs/Anima-Base-v1.0-Diffusers`](https://huggingface.co/circlestone-labs/Anima-Base-v1.0-Diffusers)
repo and cached — its own transformer and adapter weights are skipped, because yours replace them.

Sampling is SDXL's own, so it shares `SELFIE_LOCAL_STEPS` / `SELFIE_LOCAL_CFG`: the model card
recommends 30–50 steps at guidance 4–5 (a Turbo export: ~10 steps at 1.0). The hires pass is
SDXL-only. ~5.3 GB resident, ~9.3 GB at peak for a selfie-sized render.

Anima uses its own quality tags (including `score_7`) and a tag-shaped negative.
The character supplies the rating for each shot.

### VRAM lending

```ini
SELFIE_LLM_PARK=true
```

When a local render is requested and free VRAM won't hold the resident pipeline (~11 GiB) next to
her language model — in LM Studio, or her own `gguf/` model — the LLM is **parked**: evicted for
the render's duration, then re-pinned. LM Studio is asked over its API at `LMSTUDIO_BASE_URL`, so
the loan works with LM Studio on Windows too, through the address the installer set up.
The render drops from a ~70 s offload crawl to ~15 s resident, and her brain always comes back,
even if the render fails.

On a Mac the GPU shares the machine's RAM, so there is no free VRAM to read. Her model is lent
when the memory Metal allows the GPU can't hold the camera (~11 GiB) and her model
(`SELFIE_WARM_HEADROOM_GIB`) together. That is a property of the Mac, so other open apps don't
change it: a 16 GB Mac lends her model for every selfie.

Write to her while a picture renders on a Mac and she stops at the next step, answers you, and
goes on with it once you have been quiet for 45 seconds. Her model has to load again first, so
that reply takes longer than usual, and the room says she is taking a photo until then. The
picture is the same one, later.
The prompt she had already read is kept through the render (up to 512 MiB), so her reply
afterwards doesn't start by reading it all again.

The loan covers whatever chat model LM Studio has loaded, not only hers. A character whose brain
runs on OpenRouter still parks another character's local model when it is the one filling the
card, and that model comes back in the context window it was loaded with.

A park never happens mid-reply: evicting the model while a turn is streaming would kill that
stream and the draft would vanish from the chat, so a render that needs a park waits for a quiet
moment first. Set `SELFIE_LLM_PARK=false` to never unload her model (renders use offload instead;
on a Mac, which has no offload, both stay loaded and swap).

**Ollama is not parked.** With her model in Ollama on the same card, a render that finds too little
room falls back to offload (about twice as slow). And nothing holds her turns back during it, so a
reply that makes Ollama load the model mid-render can run the card out of memory and lose that
picture. On one card shared with the local camera, LM Studio is the server to prefer.

### When memory is tight

After each render the camera asks whether her brain still has room beside the loaded pipeline
(`SELFIE_WARM_HEADROOM_GIB`, 7.5 by default). If not, the pipeline is dropped at once and the next
selfie loads it again. On a graphics card the measure is free VRAM. A Mac's GPU shares the
machine's RAM, so there it is the memory Metal allows the GPU, less what the pipeline holds. A
16 GB Mac unloads after every shot; one with room for both keeps the camera loaded.

```ini
SELFIE_UNLOAD_WHEN_TIGHT=true     # false = keep it loaded however little room is left
```

Turning it off makes the next selfie start sooner. On a card it risks the next render running out
of memory, and on a Mac it slows her replies while the two models swap.

### Idle unload

```ini
SELFIE_UNLOAD_AFTER_S=3600        # seconds; 0 = drop after every render; negative = keep it
```

A local pipeline stays warm between shots on purpose — reloading costs ~25 s. When her brain is
hosted (OpenRouter GLM, a cloud chat model) there is nothing else on the card, so the "does her
brain still fit beside it?" test answers yes forever and the weights would sit in VRAM until
restart. After an hour of no renders they are dropped; the next selfie loads them again. The
timer is process-wide (one card, one pipeline) and a new shot cancels it, so a selfie fifty-nine
minutes later still hits a warm pipeline.

## What she can ask for

When the character describes a selfie in chat, on an autonomous turn or in a dream, she
chooses one rating from what will be visible. The choices are `general` (everyday),
`sensitive` (suggestive), `nsfw` (adult nudity) and `explicit` (graphic adult content).
These four definitions apply to every new model by default. A valid character choice
uses no extra call. For an omitted or invalid answer, the camera asks the character’s
chat model to choose a tag using the full visual description and the current definitions.
The same happens for automatic owner shots and for custom lists, since the original
character prompt describes the built-in choices.

In **Settings → Pictures → Checkpoints**, open **Default ratings** for all models or
**Ratings** beside a checkpoint. **Hosted model ratings** edits the configured hosted
model. Each row has a prompt tag and a description of when to use it. You can add or
remove rows and define entirely different categories. The model reads the definitions.
Only the selected tag goes into the positive image prompt, including in minimal mode.

A model override replaces the whole list. Choose **Use default ratings** and save to
resume inheritance. **Restore built-in ratings** resets the house list. Changes apply to
the next shot for all characters. These settings are separate from the catalog’s
preview filter and the gallery’s 1–10 scores.

Studio previews the resolved tag and its source. Automatic rating can send the scene
and definitions to the configured chat provider, including during preview. A malformed
reply gets one retry. If the model is unavailable, times out or cannot return a valid
tag, the shot continues untagged. A stopped character can preview explicit choices.
The CLI accepts `--rating auto` (the default), a configured tag or `off`.

The saved sidecar records the original choice in `plan.rating_requested`, the definition
in `rating_meaning`, the emitted tag in `rating`, the decision or failure reason in
`rating_source` and the list’s origin in `rating_profile`. The rating describes the
planned scene. No classifier inspects the resulting image.

`look` describes what is visible. Lead with the detail you care most about, then
framing and setting. Use positive descriptions and put exclusions in `avoid`.

In chat, ask for a medium when you want one. For example, “same style as before”
lets her use the earlier medium. She can copy a medium like “watercolor”
directly into `style`. To translate a request or repeat a style, she quotes
the current request in `style_request` in the original language. The host
checks that the quote or, in its absence, the exact medium appears in this
message. She interprets its meaning. If the check fails, the shot proceeds
without the override.
The original call stays in the tool audit. The conversation remembers the fields
that went to the camera. Check `plan.omitted` in the sidecar for discarded styles
and presets. A style you supply through Studio, the CLI or the API always applies.

That makes `look` her freestyle mode: any place, pose, framing, mood or outfit, none of it limited
to the lists below. When she writes one, **library keys she names beside it are ignored**. Chat
models tend to fill in every slot they're offered, and a preset outfit added after her own
description used to override it. Slots she words herself still count, and so do `pinned` rows.

The rest — `scene`, `framing`, `lighting`, `mood`, `wardrobe` — are optional shorthands for a
shot she doesn't describe, and `avoid` is her own "not like that". **A slot she doesn't name stays unnamed.**
Nothing is rolled behind her back: a rotation she never asked for is how one request came back as
two different photos, and how every unprompted shot turned into a costume change.

What she leaves out is filled from *where she actually is* — the hour as light, the rain on the
glass (`render_visual_situation`). Only the gaps: the moment she writes a `look` or names a
`scene` she has placed the picture herself, and the world stops volunteering. Appending "it is
night, rain on the window" to her sunlit meadow is worse than adding nothing.

The library only rotates a shot in when there is genuinely nothing to go on — no words, no slot,
no situation. That's the honest reading of "take a selfie" with no further thought, and it's the
only case that should surprise her.

Shipped keys (`yurios/forge/templates/selfie.yaml`):

| Slot | Keys |
|---|---|
| `scenes` | `portrait`, `window`, `sanctuary`, `kitchen`, `outdoors`, `desk`, `bed` |
| `framings` | `portrait`, `close`, `mid`, `candid`, `mirror` |
| `lighting` | `lamplit`, `neon`, `daylight`, `golden`, `screenglow` |
| `moods` | `happy`, `shy`, `waiting`, `playful`, `sleepy`, `tender` |
| `wardrobe` | `signature`, `everyday`, `cozy`, `dressy`, `swim` |

The library is a starting point, not a limit: **a slot value that names no entry is not rejected**
— it passes through verbatim as the prompt fragment. Her own words describe the moment better
than a refusal would. The tool's description is built *from* the merged library, so what she's
offered can never drift from the yaml.

Settings, palette and props stay inside the canon (the sanctuary high above a rainy megacity;
magenta/cyan/amber), so every shot reads as the same world.

## Adding your own scenes and outfits

Write them on House settings → *Scene overlay*, or point `SELFIE_TEMPLATES_EXTRA` at your own yaml:

```ini
SELFIE_TEMPLATES_EXTRA=./data/selfie-extra.yaml
```

The file has to be a `.yaml` or `.yml` inside the installation folder, not hidden and not behind a
symbolic link; the settings page refuses any other path. `data/` is a good home: git ignores it. That
is a rule about where the file is, never about what it says. Your scenes and outfits are used as
you wrote them.

It's merged over the shipped library **key by key**, so you can add rows or re-skin existing ones
without forking the file. Set-but-missing gets one loud warning and the shipped library alone.

```yaml
# one line the take_selfie tool description carries verbatim
tool_hint: "Prefer the rooftop scenes in the evening."

scenes:
  rooftop: "She sits on a rooftop ledge at 2am, city haze below, jacket over her shoulders."

wardrobe:
  # a tier may be a mapping instead of a string
  raincoat:
    prompt: "Wearing a long translucent raincoat over her everyday clothes."
    negative: "umbrella"        # the negation this look needs to actually render
    pinned: true                # never rotated in unprompted — a named ask only
```

Two mechanics make a tier real rather than decorative. **Per-tier negatives** fix the case where a
tier's look collides with the generator's default and the positive words alone lose to the model's
prior. **Pinned tiers** are named-asks-only: never rotated into an unprompted shot, and the only rows
that still apply when she also writes a `look`.

## A library of her own

The shared library avoids character-specific features. A house overlay can add or replace
rows, but a character may need a completely different library.

So a character may carry her own **`data/characters/<id>/selfie.yaml`**, beside her
`appearance.yaml`. When she does, it *replaces* the shipped book outright — same schema, same
loader, same `tool_hint`, and the `take_selfie` description is built from her rows so she is
never offered a scene her camera would not compose. No file means the shipped defaults,
unchanged, which is where every character starts. `SELFIE_TEMPLATES_EXTRA` still merges over
whichever base wins, so a house-wide register keeps working for characters who never forked.

Edit it in the **card studio** (`/studio/?character=<id>` → *Selfies*): the section shows the
shipped library until she has one of her own, and the first save forks it into hers. Each row is
a key, the fragment it composes, and optionally the `negative` its look needs and a `pinned` flag
for named-asks-only tiers. *Back to the shipped library* deletes her file. Saving restarts her
runtime — the forge and the tool description are both built once at start.

The studio owns the file: it regenerates it from its rows on every save, so hand-written comments
in it will not survive a save from the page. Notes she should actually read belong in `tool_hint`.
Her library stays on this machine — it is not part of an exported card.

## Whose face the camera renders

Her visual identity — her appearance, the quality preamble, the structural negatives — lives in
an **appearance yaml**. The house's own is `yurios/forge/characters/yuri.yaml`; every imported
character gets `data/characters/<id>/appearance.yaml`, derived from her card at import and
hand-editable afterwards. Each inherits the shared register from
`yurios/forge/characters/_register.yaml`, so a derived file is usually two fields long. Edit
`identity` to re-skin her; leave `quality_preamble` alone, since that's the register itself.

A character runtime points `SELFIE_CHARACTER` at her own file. If it's missing, the camera
renders a **neutral stand-in** and says so loudly rather than falling back to whoever the house
ships — a photo of the wrong person is worse than a photo of no one.

## show_picture — the camera pointed away from her

`take_selfie` can only ever answer *"here is a picture of me"*. `show_picture` is the other half:
the street below, a sketch she made, the thing she keeps meaning to show you.

```
"here, look — [[show_picture {"subject": "the rain running down the glass, the city smeared behind it"}]]"
```

It takes a required `subject` and an optional `avoid`, and that's all. **No library, no slots, no
rotation, and no situation fill-in** — her words are the whole prompt, because no menu could
anticipate what she might want to show you, and she has already written the scene.

Her likeness is left out of that frame (`include_character=False`): a photo of the rain doesn't
have her in it just because she took it. Everything else is shared with the selfie path — one
lab, one VRAM loan, one provenance ledger, the same start-don't-await rule, the same quiet
message when a render fails.

## Where the photos go

`SELFIE_DIR` (per character: `data/characters/<id>/selfies/`), served at `/selfies/`. Each render
writes three things:

- the PNG,
- a `.json` sidecar next to it, and
- one appended line in `generations.jsonl` — a scannable ledger of every render.

The record carries backend, model, the full prompt and negative, the seed and every sampler
setting, so any image is reproducible. Provenance metadata is stripped from the PNG itself before
it's saved.

## Asking from the terminal

`take_selfie` and `show_picture` are how *she* asks. You can ask the same camera without a turn:

```bash
yurios selfie yuri --scene window          # waits for the PNG on a TTY
yurios selfie yuri --look "in the rain" --no-wait
yurios selfie yuri --look "green coat on a pier" --style "ink wash" --rating general --mode minimal
yurios picture yuri --subject "rain on the glass"
yurios gallery list yuri
yurios gallery fetch yuri 1763…-a1b2.png -o shot.png
```

Those hit `POST /api/selfie` and `POST /api/picture` on her runtime. They use the same lab, stamp
`_deliver: "vault"` so the shot lands on the shelf and not as a chat bubble, and do not spend a
hand.

## The gallery tab

The chat column's fourth tab is the shelf as a page: every picture she has taken, newest first,
with her own words for the shot and the settings that made it. It reads `generations.jsonl`
through `GET /api/gallery`, and it is deliberately lazy — nothing is fetched until you click the
tab, twelve pictures to a page, `< >` to walk back through them. A shot she takes while the tab is
open drops in on its own.

Choose **Waiting to send**, **Sent in chat**, **Marked seen** or **Unrated** to filter the
whole collection. Open any picture for the full frame and generation details. Use the left
and right arrows to browse and Escape to return to the grid. Viewing a picture leaves its
delivery state unchanged. **Mark as seen** takes a waiting picture off her send list.
**Undo** restores eligibility while the original delivery window remains open.

Each picture takes **a score out of ten**. Click a number to rate it and click the same
number again to clear the score.

```
selfies/ratings.jsonl     {"image": "1763…-a1b2.png", "score": 8, "by": "user", "at": "…"}
```

Append-only and keyed by file name, like the 👍/👎 sidecar on her replies: a judgement that arrives
long after the render never edits the record of how that render was made. The last line for a name
wins, and `null` unrates. What it is *for*: her camera has a dozen knobs — backend, checkpoint,
sampler, the rows in her library — and no other way back from "that one came out badly" to the
settings that did it. The score sits beside the seed and the prompt, so the ledger can answer
which of them actually takes a good picture.

## Rate limits

```ini
TOOL_RATE_SELFIE=2                # calls per minute — images are expensive
TOOL_RATE_PICTURE=2               # show_picture gets its own budget, not a share
```

Separate buckets on purpose: they cost the same GPU, but they're different urges, and spending
her picture budget on the street below shouldn't stop her sending you her face a minute later.

Like every tool call, allowed or denied, each one appends an audit line to `TOOL_LOG_DIR`.
