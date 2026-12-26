# Selfies that follow the request across characters and cameras

Independent design review of `selfie_proposal.md` against YuriOS `7921f95`, 2026-12-26. Proposed behavior only.

## Decision

Keep the existing free-form camera. Fix what YuriOS adds to a request, first at character import and then at render time. An owner should be able to import a character, select a compatible checkpoint and describe a shot in ordinary language. Changing the outfit, style or framing should take one request and leave the next shot alone. The same rule applies to adult NSFW requests. No wardrobe catalogue, rating switch, model-specific keywords or character YAML should be required.

There are three separate questions to debug. Did the chat model ask for the right picture? Did the forge preserve that ask? Did the backend render it? The saved prompts establish a problem in the second step. They cannot settle the other two.

## What I could reproduce

I read the two latest sidecars cited in the report and counted content tokens with the repo's `_tokens` helper and both cached SDXL base tokenizers. Both gave the same counts. Each has 75 content positions per chunk. No images were generated or graded.

| Positive prompt construction | Before look | Look lengths, earlier / later | Total, earlier / later | Chunks |
|---|---:|---:|---:|---:|
| Saved prompts | 378 | 121 / 111 | 499 / 489 | 7 |
| Proposed Tier 1 prefix, identity, original look, proposed pinned row | 94 | 121 / 111 | 237 / 227 | 4 |
| Illustrative short identity, original look, short style suffix | 18 | 121 / 111 | 145 / 135 | 2 |

The saved prefix takes 96 tokens, identity 282, negative 154. Only `look` is recorded in each template. The first word of the request occupies position four of **chunk six**, counting from one. Tier 1's prefix and identity alone take 42 and 52 tokens. Even before adding the pinned row, they push the entire request out of chunk one. The last row is a placement experiment using the identity “slight build, long dark hair with faint light traces, soft luminous eyes, soft features.” and the suffix “semi-realistic anime illustration.”. It demonstrates room for improvement, without predicting image quality.

I also reproduced the current appearance file byte for byte in memory from the SOUL using the existing generator. This confirms the source of the stray outfit and lore. Leave the SOUL alone.

## What I would change in the original proposal

* **Keep the source fix, extend it to imports.** `characters/appearance.py:soul_material` joins appearance and constitution. `mechanical_identity` can also take 1,200 characters from an unstructured card. `characters/importer.py` uses this path even for fresh imports. Removing one heading leaves both inline clothing and mixed card prose unresolved. The proposed hand-written replacement also adds physical traits and exclusions unsupported by the quoted source.
* **Wire the repair into production.** I found no production caller of `refine_appearance` and no `yurios.characters` module entry point for the suggested repair command. Existing files generally short-circuit `ensure_appearance`. The header says owners can edit the file, so its presence cannot prove an untouched file. Also, `ImageForge.dressed` refreshes four wording fields while retaining the character loaded at construction. A disk edit alone can leave the live identity stale.
* **Keep pinned rows optional.** A character book replaces the shipped book. A wardrobe-only replacement loses all other presets. The tool tells the model that keys beside a look are ignored even though pinned keys survive. A global clothing negative could contradict a precisely requested outfit. Missing such a negative is not evidence of a defect.
* **Keep pooling stable initially.** In `forge/backends/diffusers.py`, pooled conditioning comes from the second encoder's first chunk, while hidden states from all chunks reach the pipeline. The later text is still present. Changing pooling and prompt content together would obscure which helped. The cached second tokenizer does report pad ID 0 and EOS 49407. Test padding independently.
* **Do not diagnose censorship from these results.** I found no content filter in the inspected local tool-to-forge path. Strong style defaults, conflicting inputs, ambiguous wording, framing and model behavior remain distinct explanations. A local backend flag cannot predict a checkpoint's output.

## Proposed implementation

### 1. Derive a small visual identity once

Use one pure extractor for import, first start and repair. Prefer explicit visual fields or appearance sections. For SOUL-only characters read the appearance section alone. For mixed text, keep supported, stable traits such as build, hair, eyes, species and distinguishing marks at clause boundaries. Separate variable details like clothing, pose and setting. Preserve unusual anatomy. Never infer traits from a name or insert generic skin tone, gender, species or body exclusions. Fall back to a neutral description when there is no reliable evidence. Keep original source material intact.

A deterministic extractor cannot understand every free-form or multilingual card. For ambiguous sources, allow the existing configured utility model to extract traits once off the event loop, with source excerpts for validation. Respect existing data-sharing choices. No new remote transfer by default. On failure retain the conservative result. Never delay startup, hold the camera lock or add a mandatory inference to each shot.

For legacy files, reproduce the old generator from the same source and compare bytes. Automatically refresh only exact mechanical matches. Write atomically after rechecking the original, preserve a rollback copy and record generator version plus source and output digests separately. A changed source with a known unchanged generated output can then refresh safely. Leave ambiguous or edited files intact and offer a preview of the difference. Preserve owner overrides, LoRAs, triggers and references. Use the same character snapshot for Studio and rendering, refreshed between shots.

Make shipped fallback scenes and outfits character-neutral. Today's `forge/templates/selfie.yaml` can give unrelated imports a tail or signature techwear. Preserve existing keys and custom books.

### 2. Give the request first claim on prompt space

Create one pure planning function shared by `ImageForge` and Studio. Its inputs are the existing shot fields, their origin, the character snapshot, resolved wording and backend capabilities. Keep the parts separate until final assembly. The planner should know whether a phrase came from the owner, a tool slot, a template or a default.

1. Preserve the existing tool/owner distinction for freestyle presets, free text and pinned rows. Tell the chat model to lead with the decisive visible detail, then framing and setting. Keep conversational narration outside the tool. Use `avoid` for exclusions. No required vocabulary, content classifier or automatic escalation from ambiguous words.
2. Preserve direct requests and explicit exclusions. When a style is specified, omit inherited style defaults as a group. Add an optional free-text style field to make this explicit for tools and owners. For free-form looks without a separate field, use minimal style by default so no style detection is required. For example, a monochrome ink portrait should not inherit saturated anime lighting. Offer **automatic** and **minimal** wording. Minimal retains likeness and the request while omitting inherited style and generic negatives. Keep empty profile fields meaning inherit. Make the mode independent of those fields.
3. Centralize defaults. Today `SelfieLab` supplies everyday clothing whenever look and wardrobe are absent, the direct forge defaults wardrobe to everyday even with a look, and `ImageForge.selfie` omits wardrobe from its rotation check. A wardrobe-only shot without situation can roll unrelated slots. Decide whether the shot is empty before adding defaults. Reserve rotation for genuinely empty shots. Keep context out of placed shots.
4. Preserve the full request even on overflow. For SDXL, aim for a short trigger and identity followed immediately by the look, with roughly 50 of the first 75 positions available for the request. Move optional style behind it. Put explicit exclusions first on the negative side. Budget with both actual tokenizers when loaded. Never split a required trigger or silently truncate an owner's text. Report overflow and allow more chunks. Treat this budget as a testable starting point.

Example tool wording

> Describe what the camera should see. Start with the detail the person asked for most, then give the framing and surroundings. Put unwanted elements in avoid. With a look, ordinary presets are ignored. Pinned presets and your own phrases still apply.

### 3. Adapt once per backend, with a useful unknown-model default

Extend the existing backend capabilities with input format, negative handling, text budget and optional token counting. Keep `forge/prompts.py` precedence and per-render camera resolution. A model override remains available to enthusiasts. Do not select a vocabulary by filename, assume every SDXL model uses the same tags or execute instructions from checkpoint metadata.

| Camera | Automatic behavior |
|---|---|
| SDXL | Compact concrete phrases, short structural negatives, first-chunk accounting. Use each tokenizer's own pad ID after EOS, falling back only when absent. |
| Anima and Krea 2 | Keep natural descriptions and existing separate negative inputs. Respect each pipeline's actual length limit. |
| OpenRouter | Send one coherent description. Fold exclusions in once as the adapter does today. Surface provider failures. |
| Unknown model on a supported endpoint | Preserve plain text with minimal additions. Use only declared capabilities. |
| Unsupported local architecture or layout | Explain incompatibility before parking the language model. A new loader or compatible serving endpoint is required. |

The promise is zero routine tuning for **compatible** models. New architectures need execution support. Architecture detection cannot reveal a fine-tune's preferred vocabulary, provider restrictions or whether it learned a particular concept. Never silently switch providers, send a local request elsewhere or substitute mock output.

### 4. Make failures observable

Show a dry-run preview from the same planner, including source of each addition, omitted defaults, effective positive and negative text, camera and token boundaries. Label estimates when tokenizers are unavailable. Do not load weights to preview. Add planner version, counts and omission reasons to existing private sidecars. Avoid copying chat history or raw card material into logs. Preserve the picture path's exclusion of character identity.

Compare the same request via chat and the owner CLI. The CLI bypasses chat interpretation and keeps owner-named slots, so match the actual tool fields before comparing. If the tool already lost the request, repair tool guidance. If assembly changed it, fix the planner. If both agree, isolate backend behavior.

## Rollout and evidence required

1. **First change** — capture synthetic regression cases, repair identity derivation and exact-match migration, neutralize shipped presets and unify empty-shot handling. Verify edited files survive, repair is idempotent, and a running camera sees the repaired identity.
2. **Second change** — implement shared planning, preview and backend defaults. Revise SPEC §7.6 in the same change for prompt order, minimal mode, defaults and preview. Update the selfie guide and affected reference pages. Keep asynchronous delivery, owner gallery isolation and parking unchanged.
3. **Separate encoder change** — use fake tokenizers with different pad IDs, test boundary lengths 74/75/76, unequal positive/negative lengths and parity with native short-prompt encoding. Keep pooling unchanged unless controlled image comparisons justify it.
4. **Evaluate** — use synthetic cards including a SOUL-only character, a mixed-language import, a nonhuman character and an edited file. Test a precise outfit change, a stylized adult NSFW request, ordinary portraits, a conflicting style, long prose, wardrobe alone, a blank shot and scenery. Require no unrequested wardrobe or borrowed traits, preserved explicit details, and preview/render agreement. Include two different SDXL checkpoints without model overrides and a prose backend. Hold seed, sampler, dimensions, steps and guidance fixed within each comparison. Compare baseline, identity repair alone, new ordering and padding separately over several seeds. Score likeness, requested detail, framing and unwanted additions separately. Record actual refusals separately from poor adherence.

The current offline baseline passed 146 tests across `test_appearance.py`, `test_selfie_templates.py`, `test_forge_prompts.py`, `test_selfie.py` and `test_forge_diffusers.py`. Those tests establish current behavior. The proposed changes and visual outcomes remain untested.
