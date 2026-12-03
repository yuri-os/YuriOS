# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

`README.md` has the commands and the layout, and `SPEC.md` the plan. Read `docs/known-limits.md` before promising a feature.

## Commands

```sh
npm run check                                   # typecheck, architecture rules, tests, production build
npx tsc --noEmit                                # types only
npm run check:architecture                      # which package may import what (tools/check-architecture.ts)
npx vitest run tests/integration/character-studio.test.ts            # one test file
npx vitest run tests/integration/world.test.ts -t "cancels a queued goal"   # one test
npm run preview [-- --scene yuri]               # the preview; prints the page URL, the studio URL and the bridge token
npm run preview -- --scene highrise             # the Hong Kong tower; README "Running the high-rise" has the controls
node tools/make-highrise.ts examples/m0-fixture # rewrites scenes/highrise.scene.json, its materials and its profile
npm run yuri3d -- validate examples/m0-fixture  # every scene, asset, character and scenario of a project
npm run assets:import -- examples/m0-fixture    # rebuild assets/manifest.json from assets/sources.json
node tools/format-json.ts <file>...             # the layout project JSON must be in (a test checks scenes)
npm run test:e2e                                # Playwright; starts a browser
```

Node runs the TypeScript directly (`erasableSyntaxOnly`: no enums, no parameter properties). Indexing is checked (`noUncheckedIndexedAccess`).

## Things that take several files to see

- **The simulation has no browser code.** `packages/schema` and `packages/core` hold formats and the simulation; `packages/runtime` (`WorldHost`) runs a world headless or in a page; views get a `welcome` message with the scene, assets, outfits and characters. Rendering, physics and VRM code live only in `packages/adapters/*`, and `tools/check-architecture.ts` plus `tests/architecture` fail when another package imports them. Adding a package or a dependency means adding a rule there.
- **Project files are the source of truth, edited as transactions.** The editor pages, the CLI (`tools/yuri3d.ts`) and the agent bridge (`packages/agent-bridge`, `POST /v1/<op>`) all go through `packages/authoring`, which validates, backs up and writes in one JSON layout.
- **Characters** are described in `docs/characters.md`: the schema is `packages/schema/src/character.ts`, the store `packages/authoring/src/characters.ts`, the HTTP routes and the companion relay `packages/world-host/src/characters.ts`, the studio page `apps/preview/studio.html` with `apps/preview/src/studio/`.
- **`packages/adapters/companion/src/*.js` is plain JavaScript on purpose** (`allowJs`, not type-checked). It is the companion layer written for Yuri's viewer; `performer.ts` is its typed entry and the only thing other code should construct. `FaceRig` must be applied after `vrm.update`, because three-vrm resets expression-bound morphs; `Performer.finish` does that. Custom animations (`clips.ts`) are laid over the pose after `companion.update` and before `vrm.update`.
- **VRM 0.x and 1.0 differ by a half turn.** Normalized bones have identity rest rotation in both, but rotations about X and Z flip sign on a VRM 0.x rig. Stored animation keys are for +Z forward; `clips.ts` (`signOf`) converts.
- **A scene actor with `avatar.character`** takes the character's model (`packages/runtime` overrides `avatar.asset`) and the world view dresses the body (`dressBody` in `apps/preview/src/world-view.ts`). The companion performance itself runs only in the studio.
- **The apartment and the high-rise are generated.** `tools/make-apartment.ts` and `tools/make-highrise.ts` write their scene files, materials and art profiles, placing furniture with `tools/furnish.ts`; edit the script and run it again, because it overwrites the JSON. Lifts are `packages/gameplay/lift`, stairs and upper-floor walls `packages/structures`. `docs/worlds.md` describes both scenes.
- **What is drawn is batched, but what is picked is not.** A world's chunks are four `BatchedMesh`es (`packages/adapters/three/src/world/batch.ts`), and a scene's boxes and structure pieces are drawn in batches by look (`static-batches.ts`). The single meshes stay in the scene on a layer the camera skips, so picking, hiding and the life-sim cutaway, which draws them one by one, still use them. Count draws when changing either: the frame rate in a city is limited by the page's CPU, not the GPU (`docs/budgets.md`).
- **Things first drawn are sent to the GPU ahead.** `Stage.prepare` compiles a body's shaders, uploads its textures and draws it once off screen; textures loaded for boxes and models are queued and sent one a frame. Without this, a 2048 texture or a character walking into view stalled the frame.
- **Yuri's model is built outside this repository.** `docs/yuri-character.md` says how and how to bring in a new build; `docs/yuri-recipe/` is a copy of the scripts, not runnable here.

## Conventions

- Third-party assets keep their terms in `examples/m0-fixture/assets/CREDITS.md`, and a VRM's author and licence metadata stay in the file. Binary assets (`*.vrm`, `*.vrma`, `*.glb`, world `.bin`) are ordinary git objects — there is no git-lfs.
- `.yuri3d/` is machine-local (settings, backups, deleted assets and characters) and not committed.
- Rendering cannot be checked headless. Say what was and was not seen in a browser when reporting.
