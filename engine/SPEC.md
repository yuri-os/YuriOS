# Yuri3DEngine — AI-first local game engine specification

Status: M0 to M4 are complete. Each status document lists what its milestone leaves open: [M1](docs/m1-status.md), [M2](docs/m2-status.md), [M3](docs/m3-status.md) and [M4](docs/m4-status.md). M5 is in progress: see [docs/m5-status.md](docs/m5-status.md). Later milestones are proposed architecture and acceptance criteria.

## 1. Vision and review of the original spec

Build a local-first, agent-oriented game engine that turns a game brief into an editable, playable project through reusable systems, validated content generation, and an observe–act–test loop. Users own their code, scenes, saves, and assets. The engine should be a practical alternative to a Unity-based workflow for small single-player games, with much more of the setup, content assembly, and validation automated.

The primary reference game is a **non-pixel, semi-realistic anime farming and life sim**: a small farm, nearby village, daily routines, crops, crafting, relationships, and exploration. Stardew Valley is a gameplay reference, not a requirement to copy its assets, characters, or presentation. The same engine must also support original survival horror inspired by Resident Evil 3, Dino Crisis, and Silent Hill 1, plus dating sims and cozy games.

The original spec has a useful local-first foundation, but needs these changes:

| Finding | Required change |
| --- | --- |
| First-person controller defines the entire engine | Separate camera rigs, actor locomotion, input mappings, and gameplay actions. |
| Toon rendering is the only visual direction | Use independent art profiles supporting anime/PBR blends, painted cozy scenes, and atmospheric horror. |
| NPC inheritance and scene scripts carry game logic | Use composable components, typed commands/events, and optional gameplay packages. |
| File edits and hot reload are the whole agent loop | Provide structured observation, screenshots, actions, deterministic stepping, scenario tests, and diagnostic artifacts. |
| Generated GLBs are assumed to be game-ready | Add validation, rigging/animation contracts, collision/navigation metadata, and reproducible import jobs. |
| localStorage is the save strategy | Separate authored project data, runtime saves, editor state, and disposable caches. |
| Tests, packaging, and performance are unspecified | Define test layers, offline builds, budgets, and milestone exit criteria. |
| Hour/day estimates precede technical validation | Use gated milestones; estimate effort after foundation and asset-pipeline spikes. |

### Scope and priorities

- **P0 — foundation:** modular runtime, versioned schemas, both first-person and Sims-style cameras, VRM player and NPC bodies, shared interaction/navigation, persistence, diagnostics, agent playtesting, and unit tests.
- **P1 — first usable release:** a complete small farming/life-sim slice, coherent anime visuals, local asset import/generation, project scaffolding, and offline distribution.
- **P2 — breadth validation:** fixed and follow cameras, a horror slice, a dialogue-led dating-sim slice, and a cozy building/decorating slice, using the same engine without game-specific core patches.
- **Hosted track — after P1 foundations:** the engine replaces the YuriOS 3D scene, then YuriOS can create agent-authored worlds, headless or in the page, where its characters keep living with no browser open (section 10). The YuriOS integration waits, but headless simulation and the guardrails apply from M0.
- **Later:** standard (non-VRM) character models, non-humanoid rigs, large worlds, advanced terrain authoring, sophisticated procedural animation, visual scripting, and native packaging.
- **Outside initial scope:** networked multiplayer, consoles/mobile, AAA production tooling, unrestricted autonomous generation of a finished commercial game, or full Unity feature parity.

Both requested camera modes are foundation requirements. The additional genres are planned, testable capabilities rather than a promise to build four full games at once.

## 2. Architectural boundaries

Use a TypeScript workspace. Keep the simulation independent of the browser, renderer, asset generator, and any particular agent. Begin with a small entity/component registry and explicit ordered systems; adopt a specialized ECS only when profiling or scale justifies it.

```text
Authoring CLI / local inspector / coding agent
                    |
             project services -------- asset jobs + importers
                    |
             versioned project files
                    |
       runtime bootstrap + package registry
                    |
          core simulation + commands
          /           |              \
 gameplay packs   service ports   event/observation stream
                       |
        Three.js / Rapier / audio / storage adapters
                       |
            browser preview + agent bridge
```

### Packages and dependency rules

| Package | Owns | Allowed dependencies |
| --- | --- | --- |
| `schema` | Project, scene, prefab, content, save and protocol schemas; migrations | Schema validation library only |
| `core` | Entity IDs, components, fixed clock, seeded RNG, command/event queues, scheduler, lifecycle and service interfaces | `schema`; no DOM, Three.js, Rapier, generators, or genre packs |
| `adapters/*` | Rendering, physics, browser input, navigation backend, storage, audio, character bodies (`character-vrm`), host connectors (`host-yurios`) | `core`, `schema`, backend libraries |
| `camera` | Camera rig state, transitions, picking requests and occlusion policies | `core`, `schema`, renderer/physics interfaces |
| `gameplay/*` | Optional systems and content types | `core`, `schema`, explicitly declared pack interfaces |
| `runtime` | Composition root that wires chosen packages and adapters; standalone and embedded entry points; `WorldHost`, with separate headless and browser entry points | Selected runtime packages |
| `world-host` | Node process serving a `WorldHost` to views over WebSocket; shipped when a world runs headless | `runtime`, `schema`, Node libraries |
| `authoring` | CLI, validation, transactions, inspector and migrations | Schemas and project services; no coupling to a running browser required |
| `asset-pipeline` | Provider adapters, job queue, import/validation and artifact manifests | Schema and tooling interfaces; excluded from shipping game |
| `agent-bridge` | Local control server and runtime connection | Public authoring/runtime APIs; excluded from shipping game |
| `templates` / `examples` | Game-specific content, enabled packs, scripts, scenarios | Public APIs only |

Enforce import boundaries in lint/architecture checks. Gameplay components store serializable data, not renderer objects or arbitrary closures. Renderer/physics handles live in adapter maps keyed by stable entity IDs. Prefer composition over a deep `NPC`/`Player` class hierarchy.

### Simulation and extension contracts

- Fixed simulation step: 60 Hz initially, with rendering interpolation. Limit catch-up work and report overruns; test mode advances an explicit tick count.
- A view with late snapshots may briefly predict grounded horizontal travel from observed motion. It must stop the gait when prediction ends, ease ordinary movement back to the live sample on recovery, and discard movement history across explicit teleports.
- Order each tick: queued inputs/commands → gameplay decisions → navigation/locomotion → physics → interaction resolution → committed events → observation snapshot. Define system ordering in registration metadata and reject cycles.
- Commands represent intent (`Move`, `Interact`, `UseItem`, `ChooseDialogue`, `PlaceObject`); systems validate prerequisites and emit typed outcomes. Events describe completed changes. Never let a render callback mutate gameplay state.
- Packages declare ID, version, dependencies, component schemas, systems, commands, save serializers, migrations, and setup/disposal hooks. Duplicate registrations and unsupported dependency versions fail before play.
- New camera/art profiles must require no farming or horror changes. A dialogue-only game can disable physics, navigation, and 3D rendering.
- Async service results enter at recorded tick boundaries. LLM output and asset jobs never block the simulation loop.
- The simulation is isomorphic. A `WorldHost` runs it either in a Node process (headless, keeps running with no browser open) or in the page (static builds). Renderers are always views: they receive snapshots and send input over a `SimulationLink`, and closing a view never stops a headless world.
- Dependency injection supplies clock, RNG, storage, navigation and external services for tests. Built-in events have bounded history and subscription cleanup.
- Every actor's decisions come through an `ActorDriver` port: player input, schedule, script, fake test driver or external host. All drivers issue the same commands through the same validation.
- Reload validated scene/content changes transactionally. Preserve state only where a documented patch policy permits it; code/schema changes may require restart from a checkpoint. Failed reload leaves the previous playable state intact.

## 3. Technology baseline and portability

| Layer | Initial choice and boundary |
| --- | --- |
| Language/build | TypeScript in strict mode, workspace packages, Vite preview/build, pinned dependency lockfile |
| Rendering | Three.js adapter; WebGL2 initial baseline; explicit capability checks and quality presets |
| Characters | `@pixiv/three-vrm` and `@pixiv/three-vrm-animation` behind a `CharacterBody` port. Start from `three` 0.185.1 and three-vrm 3.5.5, the versions YuriVRM pins and within YuriOS's declared ranges |
| Physics | Rapier WASM behind a `PhysicsWorld` port; character capsule, triggers, queries and collision layers |
| Navigation | `NavigationService` port; implement a grid backend for the first slice, with a later navmesh backend for irregular environments |
| UI | Accessible HTML/CSS UI with a small chosen view layer, bound to read-only state and typed commands |
| Content | JSON with JSON Schema validation; stable IDs and asset registry references |
| Tests | Vitest for unit/integration tests; Playwright for browser interaction, screenshots and end-to-end scenarios |
| Persistence | Versioned save service; IndexedDB browser adapter and JSON/binary export/import |
| Tool services | Local Node.js project/agent bridge; optional local generation and dialogue providers |
| Distribution | Static web build with bundled local assets; local HTTP launcher for offline play |

Three.js is the rendering layer, not the complete engine. Physics, authoring, animation integration, navigation, saves, packaging, and test tooling are project responsibilities. Do not make WebGPU or a desktop shell necessary for the first release. Add a renderer backend only after testing its shader/post-processing compatibility.

Official references: [Three.js renderer](https://threejs.org/docs/pages/WebGLRenderer), [glTF loading](https://threejs.org/manual/pages/loading-3d-models.html), [Rapier JS initialization](https://www.rapier.rs/docs/user_guides/javascript/getting_started_js/), [Playwright input](https://playwright.dev/docs/input), and [Playwright screenshots](https://playwright.dev/docs/screenshots). Select exact versions during implementation, then pin and test them.

## 4. Camera and player-control system

Camera mode and actor-control mode are independent settings. A `CameraRig` consumes target transforms, camera input and collision queries and produces a view pose/projection. A `ControlScheme` translates input into gameplay commands. Neither owns inventory, dialogue, or farming logic.

| Rig | Required behavior | Typical controls |
| --- | --- | --- |
| `firstPerson` — P0 | Eye-height view attached to controlled actor, yaw/pitch limits, configurable FOV, near-plane policy, body/head visibility policy (VRM behavior in section 7) | Pointer-lock mouse look; WASD; configurable sprint/jump; center-screen interaction |
| `lifeSim` — P0 | Sims-style elevated orbit around selected actor or world pivot; pan, rotate, tilt limits, zoom limits, focus selection, optional edge pan | Drag/keys to pan and rotate; wheel zoom; click selection; click-to-move; contextual actions |
| `thirdPersonFollow` — P2 | Configurable follow distance/shoulder offset, obstacle avoidance and recovery | Camera-relative movement; optional aim mode |
| `fixedZone` — P2 | Authored camera volumes with priority, hysteresis, blend/cut policies and stable entry/exit behavior | Configurable tank or camera-relative movement; preserve movement heading across cuts until input is released |
| `dialogue` — P1 | Authored shot/reverse-shot or portrait framing, returning to previous rig on exit | Dialogue choices and advance actions |

For the life-sim view, perspective is default; an orthographic profile is optional. Implement selectable controlled actors and an action queue. A queued interaction navigates to a valid approach point and executes only when reachable, in range, and unobstructed. Support cancel/reorder and report blocked/unreachable actions without hanging. First-person `Interact` and life-sim context actions call the same validation and gameplay handlers.

### Camera acceptance requirements

- Switch between first-person and life-sim views in the same running save; retain actor identity, transform, inventory, quest state, time and NPC state.
- Transfer input ownership explicitly. Switching into direct control cancels that actor's queued navigation, clears held inputs and releases pointer capture. Switching back selects the same actor and focuses the orbit pivot.
- Pointer lock requires a real user gesture; Escape and focus loss release control, clear held actions, and show a reacquire affordance. Automation can inject look deltas below the browser capture layer for simulation tests, but must separately verify the real browser input path.
- UI captures clicks before world picking. Picking resolves an entity/action through the interaction service with the same range/visibility rules in all modes.
- Camera collision avoids passing through walls; life-sim roof/wall cutaway is a presentation policy, restoring visibility when leaving the relevant room. It must not remove colliders or alter AI perception.
- Tune sensitivity, invert-Y, FOV, zoom and motion effects independently. Head bob, shake and edge scrolling can be disabled. Offer keyboard camera controls and remappable actions.
- Automated tests cover camera switching during movement/dialogue, wall occlusion, click-to-move failure, focus loss, and save/load in each mode.

## 5. Shared systems and optional gameplay packs

### Shared runtime capabilities

- **World:** scenes, prefabs, stable entity references, spawn/despawn, scene transitions and persistent entities. Define meters, Y-up and forward-axis conversion at import.
- **Interaction:** affordances, focus/highlights, reach checks, contextual verbs and action cancellation.
- **Locomotion/navigation:** capsule movement, slopes/steps, path following, approach points, obstacles, stuck detection, timeout and replanning. Collision/nav metadata is independent of mesh detail.
- **Animation:** animation state graphs, clip blending, locomotion speed matching, named action events, attachment sockets and explicit rig compatibility. A visible character supports idle, walk, run and an interaction clip; missing clips produce diagnostics and a defined fallback. VRM characters share a humanoid motion library (section 7).
- **NPC decisions:** composable schedules and state machines, perception and priorities. Dialogue pauses or replaces a schedule through a documented interrupt policy.
- **Narrative:** deterministic branching dialogue, conditions, variables, quests, relationship events, localization keys, subtitles and choice history.
- **Audio/UI:** spatial/environment sounds, music transitions, buses/volume settings, menus, HUD, inventory, dialogue and settings screens. Audio startup handles browser gesture requirements.
- **Persistence:** serialize relevant world, player, NPC and pack state; restore IDs/references before resuming systems.

### Optional packs

| Pack | Capabilities | Dependencies |
| --- | --- | --- |
| Time/environment | Game calendar, time scale/pause, day boundaries, seasons, weather, lighting curves | Core clock; optional render adapter |
| Inventory/economy | Items, stack limits, containers, transactions, currency, shops and crafting recipes | Interaction |
| Farming | Soil plots, tools, planting, watering, growth, seasons, harvest and repeatable daily progression | Time, inventory |
| Social/life sim | NPC schedules, friendship/romance variables, gifts, needs, action queues and relationship milestones | Narrative, time; optional navigation/inventory |
| Building/decor | Grid/free placement, rotation, footprint/collision checks, cost validation, undo/redo and persisted placement | Inventory; optional physics/navigation |
| Survival horror | Health/damage, resource scarcity, equipment, enemy perception/attack states, keys/locks, puzzles, checkpoints and death/reload | Interaction, inventory, navigation, animation |
| Dating/visual novel | Portrait/background scenes or 3D staging, branching routes/endings, relationship conditions, history, skip-read and fast-forward | Narrative, UI; 3D and physics optional |
| Cozy activities | Reusable fishing/collection/cooking activities with configurable difficulty, timers and rewards | Interaction; optional inventory/time |

Required mechanics for the first farming slice: plant, water, advance a day, harvest, sell, buy, gift, converse, complete one quest and save/reload. Seasons, weather, advanced crafting and needs may expand after that loop works.

Optional local LLM dialogue must be behind a provider port with timeouts, cancellation, response-schema validation and an authored fallback. LLM text cannot directly mutate inventory, relationships or quests; approved commands pass normal rules. All reference games must remain playable with the LLM disabled. Runtime online inference is not required. Characters run by an external persona system use the same boundary (section 10).

## 6. Art direction and content production

The default art profile is **semi-realistic anime in continuous-resolution 3D**, not pixel art: consistent human proportions, expressive faces, soft painterly color, restrained stylized shading, physically grounded materials and lighting, readable foliage and warm village environments. Outline strength is optional and defaults to subtle/off. A toon shader alone does not deliver this art direction.

An `ArtProfile` defines palette, material conventions, exposure/lighting, shadow quality, fog, outlines, post-processing, camera framing, UI typography and asset scale references. Ship anime-life-sim, atmospheric-horror and cozy-painted profiles as content/configuration. Horror can use more realistic materials or a deliberate retro treatment without forcing either into the core renderer. Gameplay packs cannot choose global shaders.

### Asset pipeline contract

1. A generation request supplies an asset ID, category, art-profile reference, dimensions, required rig/clips/sockets, output budget, prompt/reference inputs and provider configuration.
2. A local job service assigns a job ID and supports queued/running/succeeded/failed/cancelled states, progress, timeout, retry, and resumable metadata. Duplicate requests may reuse a content-addressed result.
3. Provider adapters may use ComfyUI, a separately installed local 3D model, Blender automation, or an existing asset library. Names such as Hunyuan3D, TripoSR or MyMeshy are candidates, not guaranteed interchangeable/local integrations; verify API, license, hardware and offline behavior before adoption.
4. Import validates format, external dependencies, dimensions/orientation, material slots, texture/color-space conventions, normals, bounds, triangle/material/texture budgets, rig/animation compatibility. Provenance is recorded but does not gate import. Produce a thumbnail and machine-readable report.
5. Generate or author collision proxies, navigation footprints, LODs, sockets, and interaction points separately from the render mesh. Rigging, skinning and usable animation are explicit work stages; a generated static character is not a finished NPC. Imported VRM characters skip rigging, and generated characters are not needed until the non-VRM backend exists.
6. Stage the result, run render/animation preview and validation, then atomically register the immutable asset revision. Preserve the previous revision for rollback; failed jobs never replace a working asset.

Use GLB for runtime 3D assets, VRM (a validated GLB container) for characters, VRMA for humanoid motion, plus approved texture/audio formats. Store source files, import settings, generator/model/workflow version, seed where supported, prompt/reference hashes, license/source attribution and artifact hashes in the manifest. Exact regeneration may not be possible; retain the output artifact rather than relying on the prompt.

A local starter asset kit and placeholders make every template usable before any generator is installed. Missing assets display a conspicuous diagnostic placeholder during authoring and fail release validation. Generation is an authoring operation; shipped games do not need generator services or a high-end generation GPU.

## 7. VRM characters

VRM is the first character format for both players and NPCs, and the only one required through M3. A project gets a playable character by referencing a VRM asset ID; it does not need rigging, a generator or per-model animation.

### Starting point

Findings from inspecting the local projects on 2026-11-02:

| Source | Reuse | Limit |
| --- | --- | --- |
| `YuriVRM` | Three CC0 VRoid sample models for the starter kit; container validation and embedded-resources-only rule (`inspectGlb`); module, capability and channel design in its `SPEC.md` | A private single-avatar prototype, not a library. `AvatarRuntime` owns the renderer, scene, camera, orbit controls and render loop, and moves its own root on a 3 × 3 m stage |
| `YuriOS` `web/js/stage/` | Load passes, expression palette, blink/gaze controllers, audio-driven visemes, `idle.vrma` (MIT, pixiv ChatVRM) | Built around one body at a known spot in one room |

Port this behavior into `adapters/character-vrm` with tests; do not depend on either project's runtime code. The adapter must not create a renderer, camera or render loop.

| Measured across all four local VRMs | Consequence |
| --- | --- |
| VRM 0.x only | M0 added Seed-san (VRM Public License, credit required) as a VRM 1.0 fixture, which also carries first-person annotations |
| No embedded animation clips | All motion comes from the shared library |
| No first-person mesh annotations | First-person hiding must work without authored data |
| 26–34k triangles (index count), 7–16 materials, up to 77 primitives, 14–28 MB, 11–18 spring groups, MToon only | Several on-screen characters need the tiers and primitive merging below; YuriVRM's one-avatar budget does not carry over |

### Resolved conflicts between YuriVRM and YuriOS

| Question | YuriVRM | YuriOS | Engine decision |
| --- | --- | --- | --- |
| Character forward | +Z | −Z | +Z, matching glTF and Three.js `lookAt`. Scenes authored for −Z set the actor's yaw; they are not rebuilt |
| VRM update | Call `vrm.update(dt)` once | Manual order; must not call it | Compose all inputs, then call `vrm.update(dt)` once per rendered frame. In the pinned SDK it runs humanoid → look-at → expressions → constraints → springs → materials, which keeps springs after the pose. A test guards this order on SDK upgrades |
| Who moves the root | Avatar locomotion controller | Not applicable | Simulation only. The adapter never writes a gameplay transform |
| Expression vocabulary | Six emotions | Eight palette names plus six presets | YuriOS's set, with the name-to-weight mapping in the adapter so drivers stay renderer-agnostic |

### Simulation and presentation

- Simulation owns the avatar asset ID, capsule, transform, locomotion and animation state, expression intent, gaze target and speech state. These are serializable and contain no VRM objects.
- The adapter owns the loaded VRM, mixer, pose composition, spring bones, blink and idle saccades. It runs once per rendered frame from interpolated simulation state. Each bone or expression channel has one final writer.
- Cosmetic motion uses its own RNG and never touches simulation RNG. Spring and blink state is not saved or replayed. Visual tests freeze it or use tolerances.
- Import records height, eye height and foot offset in the asset manifest, so headless simulation, navigation and capsules never parse a VRM. The capsule, not hair or clothing, defines collision.

### Motion library

- Humanoid clips are VRMA and shared across all VRMs. In-place clips carry stride metadata; simulation speed drives walk phase so feet do not skate, and root XZ tracks are stripped.
- **Sourced in M1:** walk, run and interaction clips come from the CC0 Quaternius Universal Animation Library, converted to VRMA by `tools/convert-clips.ts`. The library has no turn clip, so turning in place is presentational only until one is sourced. If a project has no clips, procedural stepping stands in with a diagnostic; that does not pass M2.
- Each clip's manifest entry records its required bones, mask and provenance. Missing optional bones reduce capability, not load success. Foot IK and seated contact stay out of scope until a slice requires them.

### Import and licensing

Accept VRM 0.x and 1.0 through the normal asset pipeline. Validate the container, block external resources, normalize orientation exactly once, reveal only after entering a relaxed pose, and report version, humanoid mapping, expressions, capabilities, budgets and license metadata. A plain GLB is rejected as a VRM with an actionable error. Source bytes stay unchanged; tints and wardrobe variations are per-instance material overrides stored as data.

VRM license metadata is reported for information and kept with an asset's provenance. The engine does not enforce licence terms in code: importing, building and releasing never depend on them, and a project's authors are responsible for the content they use. Anything committed to this repository must be permitted by its terms and recorded in the matching `CREDITS.md`. `AvatarSample_B` in YuriOS reports `Other`, so check its actual terms before committing it here.

### Cameras, art and scale

- **First person:** use `vrm.firstPerson.setup()` layers. The first-person camera excludes third-person-only meshes while shadows and mirrors still show the full body. Eye height comes from the look-at origin. Because the local models lack annotations, automatic head splitting must be proven by screenshot: no hair or head geometry at the near plane, in idle or while moving.
- **Art:** an art profile controls MToon outlines, tone mapping and lighting response without changing source files. One with `cinematic` also gets contact shade, height haze, light shafts and a colour grade, made from one drawing of the scene and its depth; the low quality setting drops them. A profile without it is drawn as before. Review VRM characters inside the semi-realistic scene at M2: MToon is a toon shader and could clash with the default profile. If it does, that is an art-direction decision to record, not something to silently override.
- **Speech:** a body accepts a per-actor audio level source for lip-sync. Each speaker has its own analyser, so mouths cannot follow another character's voice. The engine does not provide TTS.
- **Loading:** draw nothing for a character while its model loads, without blocking simulation. Only one with no loadable model, or whose load failed, shows a placeholder capsule. Replacing a body is transactional, and disposal is tested across repeated loads. Each actor parses its own VRM, and actors using the same file share textures through a reference-counted cache. Primitives sharing a parent, skeleton and materials are merged at load, which cut draw calls by about 70% in M0.

Characters on screen use these tiers. [docs/budgets.md](docs/budgets.md) holds the measured limits for one player and eight NPCs, and they must be re-measured with real environment art at M2:

| Tier | Applies to | Runs |
| --- | --- | --- |
| Full | Controlled actor, conversation participants and actors within 4 m | Everything, including springs, face, outlines and shadows |
| Reduced | Visible actors within 14 m | Pose, blink and springs at half rate, with shadows and no outlines |
| Distant | Far or off-screen actors | Pose at one-sixth rate; no springs, face, outlines or shadows. Off-screen actors are not drawn |

Tiers change presentation only. A change of tier never alters what an actor can perceive or do.

### Other character types

`CharacterBody` must also admit later backends: rigged GLB humanoids, non-humanoid rigs and procedural bodies such as the YuriOS cat. None is required before M4. A humanoid VRM enemy satisfies M4 horror acceptance; non-humanoid enemies such as dinosaurs need the non-humanoid backend because VRM is humanoid-only.

## 8. Project data, saves and editing

Canonical content is validated JSON; trusted TypeScript extensions register through package APIs. Do not mix executable scripts into the portable scene format.

```text
project.json                  # schemaVersion, enabled packages, entry scene, art profile
scenes/*.scene.json            # entities, component data and scene references
prefabs/*.prefab.json          # reusable entity compositions with explicit overrides
content/*                     # item, crop, quest, dialogue and schedule definitions
assets/manifest.json          # stable asset IDs mapped to revisions and import metadata
assets/source/                # original/generated source and provenance
assets/runtime/               # optimized runtime artifacts
scenarios/*.scenario.json      # reproducible playable acceptance scenarios
```

All public formats include a schema version. Validate references, dependency cycles, unknown components and asset IDs before loading. Provide explicit migrations with backups and a dry-run report. Reject saves/projects from unsupported future versions without overwriting them.

Save envelopes include format version, project/build/content versions, enabled-pack versions, simulation tick, RNG state, active camera/control state, scene IDs and all persistent pack state. Derived render handles and path caches are rebuilt. Specify how saves handle removed content and unavailable packs; default to an actionable compatibility error, with migrations where supported.

Browser saves use IndexedDB with transactional writes, named slots, autosave and export/import. Detect quota/write failures and surface them. LocalStorage may hold small UI preferences only. A filesystem adapter can be added through a local/desktop host. Test migrations using retained fixture saves, interrupted writes, corrupt data and unavailable content.

Provide a minimal local inspector for scene hierarchy, component properties, active camera, collisions/nav overlays, logs, asset previews, pause/step and screenshot capture. Project edits go through validated transactions with a diff, undo/redo and rollback. Source-control diffs remain readable. Avoid building a full visual editor before the agent loop and first game slice work.

### World editor (M5)

The editor is a development mode of the preview, absent from release builds. Its modes are:

- **Build:** draw walls on a grid, move and delete them, and cut doors and windows into them. Lay floors and ceilings over rooms.
- **Paint:** apply a material to one side of a wall, a floor or a ceiling.
- **Furnish:** place, move, turn and delete models from the project's catalogue.
- **Generate:** point at the floor, give a prompt and a size, and a generated model is placed there when its job succeeds. Textures are generated the same way into the material library.

Structures are scene data, not models. A wall is a segment with a height, a thickness, a material for each side and a list of openings, each a door or window with an offset, width, height and sill. The engine derives the rendered mesh, the colliders and the navigation from that data, so a door opening is walkable and a window is not. Floors and ceilings are polygons, drawn but not collided. Since M6 a wall can stand on an upper floor, straight flights of stairs join floors, and a scene's lifts carry people between stops; a floor someone stands on above the ground is a static box. The high-rise in [docs/worlds.md](docs/worlds.md#a-high-rise) uses all of these. Materials are project data: a colour, an optional image texture, its size in metres and a roughness. Textures tile by world size, so a wall's texture does not stretch with its length. Where walls meet, no two of their faces share a plane: at a corner one wall runs through to the other's outer face, its end dressed in that face's material, and the other stops at its inner face; a wall ending against the middle of another stops at its face, and one carrying another on in a line starts where that one stops. A static box laid in a wall's plane, such as a slab, a frame or a door, draws over the wall: walls are drawn a hair back in depth. Faces laid in one plane otherwise flicker as the depth buffer picks between them.

Every editor action is a project transaction (section 8) with undo, and the bridge offers the same operations, so an agent can build what a person can. Both send **building steps** (`room`, `wall`, `opening`, `floor`, `ceiling`, `paint`, `place`, `move`, `material` and `remove`), which the engine turns into edits of the scene and project files in one place, `planBuild` in `packages/structures`. Several steps apply together or not at all, as one undo. The panel sends them as `project.edit` with `build`, and an agent as `world.build` or the same `project.edit`.

A change that leaves a room with no way in from where the controlled actor starts, such as a model placed against its door, is still made, and the result carries a warning naming the floor. Every ceiling lights the room under it, without shadows, unless its `light` is `false`.

**Characters:** a page of the preview lists the characters of the scene. A person can take parts of a character's model off, such as a top or shoes, and put on parts of other characters' models, which are fitted to its skeleton by bone names, or by humanoid bones where the names differ. A part is one material of the model, named as in its file, and the page groups them into garments, hair and the body, which cannot be taken off. The outfit is stored on the actor's `avatar` component as `hide` and `wear`, so it is scene data like the rest, saved as a project transaction with undo. Agents do the same with `character.parts` and `character.outfit`, which make the same edit.

Generation stays an authoring operation (section 6). The generators are local services the person runs:

- **ComfyUI** produces images, through workflow templates the engine sends to its HTTP API on loopback: reference images for 3D generation, and textures, made tileable before import.
- **Image-to-3D** produces a textured model from a reference image. The first adapter runs a local pipeline as a separate process, such as Hunyuan3D-2 or TRELLIS. Each candidate is verified for licence, memory and offline behaviour before it is adopted, and recorded in provenance.

A generated model is reduced to its triangle budget by its worker and registered as it was made. It is normalised when it is placed, not by rewriting its file: the placement scales it to the requested size, stands its lowest point on the floor, centres its footprint on the point asked for and gives it a box collider from its bounds, turned with it. Only one GPU job runs at a time, and the image-to-3D provider asks ComfyUI to free its memory, and checks that enough system memory is free, before its worker starts. When a generator is not set up, not running or lacks a model, a request fails with `GENERATOR_UNAVAILABLE`, says what to do, and changes nothing. Where each service is on a machine is set in `.yuri3d/services.json`, which is not committed.

## 9. Agent interface: build, observe, play, evaluate

A local bridge exposes a versioned typed API over HTTP/WebSocket, with MCP as an optional wrapper around the same contracts. File edits remain supported but are not the only authoring interface. Tool success means a command was accepted or completed, never automatically that the game works.

### Required operations

| Operation | Contract |
| --- | --- |
| `project.inspect` / `project.validate` | Schemas, capabilities, package versions, content diagnostics and budgets |
| `project.scaffold` / `project.patch` | Create from template or apply atomic validated edits with revision checks, diff and rollback ID |
| `asset.generate` / `asset.status` / `asset.import` | Tracked asynchronous jobs and import reports |
| `character.parts`, `character.outfit` | What a character wears and could borrow from the project's other character models, and a change of outfit as one validated transaction with a diff and undo. The body cannot be taken off or borrowed |
| `world.build` | Building steps (section 8): walls, rooms, openings, floors, ceilings, paint, placing and moving models, materials and removal, as one validated transaction with a diff, the IDs made, and undo. `preview: true` checks and diffs without writing |
| `preview.launch` / `preview.stop` | Start/stop an isolated preview and return session ID and local URL |
| `game.observe` | Tick, camera, selected actor, visible entities, available actions, UI state, recent events/errors and performance counters |
| `game.capture` | Actual rendered screenshot, camera/viewport metadata, tick and artifact URI; optional debug overlays |
| `game.input` | Bounded keyboard/button/pointer/look input routed through normal controls |
| `game.act` | Semantic gameplay command through normal gameplay validation, with action ID and result/progress |
| `game.pause` / `game.step` / `game.reset` | Explicit tick control and reset to fixture with seed |
| `game.checkpoint` / `game.restore` | Save/restore isolated preview state |
| `scenario.run` / `tests.run` | Structured results, assertions, logs, replay and failure captures |
| `artifact.list` / `artifact.read` | Access to screenshots, traces, videos, reports and reproduction instructions |

Responses carry protocol version, session ID, request ID, tick, status and structured errors. Mutations use request IDs for deduplication; project patches require an expected revision. Timeouts return action/job IDs so retrying does not silently duplicate work. Publish schemas and capability discovery, including unsupported operations.

Separate **play observations** (what the player can see/use) from **debug observations** (hidden state, navigation graphs, entity inspection). Debug mutation/teleport/spawning is allowed only in explicit test setup. Passing a gameplay scenario requires player-reachable actions; reading a debug flag cannot substitute for traversing the actual level or interacting with UI.

### Closed-loop workflow

1. Translate the brief into a template, enabled packs, art profile and explicit playable acceptance scenarios.
2. Scaffold from a known working project; validate files and run relevant unit tests.
3. Generate/import assets and assemble content in staged transactions.
4. Launch a preview, reset to a known seed/fixture, and capture the actual player view.
5. Play through inputs and semantic actions, inspecting screenshots plus state, logs and performance. Semantic actions obey range, navigation, costs and cooldowns.
6. Assert outcomes, including negative cases; retain before/after captures and a replay. Fix failures and rerun affected scenarios.
7. Run broader regression gates and produce a packaged build with a report distinguishing verified behaviors, visual judgments and remaining issues.

Screenshots are mandatory evidence for layout, framing, missing assets, occlusion and style; structured state alone cannot establish appearance. A vision-capable agent can inspect images. Without one, retain captures for human review and report visual review as pending. A visual model's opinion does not replace deterministic assertions or human art-direction approval.

For browser playtesting use Playwright input and image/video capture. Canvas entities require engine-provided picking/observation; DOM locators alone do not describe the 3D world. Test a real input path as well as the semantic action API so a broken key binding or click target cannot be hidden by test helpers.

The bridge binds to loopback by default, uses a per-session token and origin checks, restricts file access to the project/artifact roots and exposes allowlisted operations rather than arbitrary shell execution. Separate preview save slots from a user's play saves. Disable the bridge and debug control API in release builds. Asset descriptions and generated dialogue are content, not tool instructions.

## 10. Hosted worlds: YuriOS

> **Superseded by [`SPEC.md` §40](../SPEC.md#40--worlds-the-simulated-place-she-lives)** in the YuriOS repository. The historical engine-side plan below is retained for provenance only; YuriOS `SPEC.md` §40 is authoritative.

The goal is to vibe code a 3D world where YuriOS characters live, running their own personas and interacting with the user and each other. The engine will eventually replace the YuriOS 3D scene. This section is a plan: implementation waits for milestones H1 and H2, but the guardrails below apply from M0.

### What exists in YuriOS today

- The browser is a render-and-control client and all decisions live in Python. Each character has an isolated runtime with its own event stream, voice socket, memory and mind loop; its docs state "Nothing is shared but the house."
- A search of its spec and docs found no character-to-character conversation or shared world. These must be built on the YuriOS side.
- Bodies are puppets driven by `avatar` events, with no concept of position beyond a look target. `main.js` loads one hard-coded `/models/avatar.vrm`, so per-character VRMs are also new YuriOS work.
- The YuriOS spec makes the sanctuary normative, so replacing it requires amending that spec in the same change.
- YuriOS is specified as one process, one origin. Integration deliberately ends that rule: YuriOS creates and supervises separate world processes, and needs Node at runtime rather than only at build time.

### Ownership

| Concern | Owner |
| --- | --- |
| Persona, memory, mood, goals, LLM calls, budget, TTS/STT, tool guard | YuriOS |
| Positions, reachability, object state, world time, physics, rendering, what can be perceived | Engine |
| What a character decides to attempt | YuriOS, as an intent |
| Whether the attempt succeeds | Engine, through normal command validation |

The engine must never import YuriOS, and YuriOS must never reach into simulation state. Only `adapters/host-yurios` knows both. A character is an actor with an `ActorDriver` plus a `hostCharacterId`; with the host absent, the same world runs on schedule or fake drivers.

### Connector contract

The host connector is a shipped runtime port, separate from the development-only agent bridge. It uses versioned messages, and async results enter at recorded tick boundaries.

| Direction | Message | Notes |
| --- | --- | --- |
| Host → engine | Presentation: expression, gaze, animation, mouth, material color, model, weather, music | Maps existing `avatar` events. `look_at` gains an entity target |
| Host → engine | Intent: `moveTo`, `interact`, `approach`, `sayTo` | New. Returns action ID, then a typed outcome including blocked or unreachable |
| Engine → host | Perception: location, nearby actors and objects, available actions, heard speech, action outcomes | New. Enters YuriOS as signals. Uses play observations only, never debug state |
| Engine → host | Lifecycle: world opened or closed, body ready, scene changed | Lets a mind know whether its body is present |

Raw `set_bone` remains a puppet channel and cannot move an actor. Unknown operations and those from unsupported protocol versions produce diagnostics, not crashes.

### Guardrails from M0

- `core`, gameplay packs and physics run under Node without a browser. Perception comes from simulation state and never from a rendered frame, so an unattended world loses nothing.
- `runtime` keeps an embedded entry point in mind: it mounts into a host-provided container, leaves page chrome to the host, can share the host's `AudioContext`, and can render with a transparent background.
- Physics and navigation stay optional, so a single-room scene does not load Rapier.
- Procedural scene code registers as a trusted extension package, so a room built from code needs no binary assets.
- A scene can mix player, schedule and external drivers; nothing assumes a single driver type.
- The engine is Apache-2.0, the same licence as YuriOS, so code can be shared between them.

### H1 — the engine renders one character's room

A single YuriOS character uses the engine as its stage, with no new mind behavior. It ships behind a YuriOS flag and the old stage is deleted only after parity passes:

- The canonical elements: small room, lamp, rain window, window seat, single plant and the city beyond, built procedurally with no binary scene assets.
- The post chain, the `full`/`low`/`phone` tiers with frame-time measurement, rain and music commands, and sticky state replay.
- Fixed cinematic camera with parallax, and the enter gesture that unlocks audio.
- Blink, gaze and idle continuing without the server; audio-driven visemes; the eight-name expression palette.
- Desktop mode with a transparent background and no room. Voice continues without WebGL. The text room still loads no 3D code.
- The cat, as a procedural body.
- Page load and frame budgets no worse than the current stage on the reference machine, or an explicit accepted trade-off.

The room reads as a place in side-by-side captures, reviewed by a person. Automated checks cannot establish that.

### H2 — characters live in an authored world

YuriOS gains per-character VRMs, world perception signals, intent tools behind its existing `Guard`, and directed speech between characters. The engine gains multiple external actors, per-speaker spatial audio and agent-authored world projects. Required behavior:

- **Conversation:** a turn arbiter on the YuriOS side prevents characters from talking over each other, stops reply loops and respects each character's budget governor. Hearing depends on engine perception, so a character out of earshot does not receive the speech.
- **Creating a world:** YuriOS creates a world from a project and chooses where it runs. A headless world is a supervised Node process; a page world runs in the browser. Both use the same simulation and connector.
- **Authority:** one simulation instance is authoritative. Any number of tabs can view a headless world without becoming separate worlds. In a page world the first page holds a lease; others watch or are refused.
- **Absence:** a headless world keeps running with no browser open, and its characters keep acting, moving and talking to each other. A page world freezes when its page closes, and its minds are told so. Characters stay reachable through the text room and channels in either case.
- **Unattended cost and failure:** an unattended world spends LLM and TTS budget with nobody watching, so the budget governor applies per world and exhausting it degrades characters to schedules rather than stopping the world. Speech with no listener skips TTS. The world autosaves to the filesystem; YuriOS restarts a crashed process from the last autosave and tells the minds what happened.
- **Time and saves:** a Vault cannot be rewound with a world save. A persona-bound world therefore has one continuous save, with no reload to an earlier state and no pause from the mind's perspective. Rewinds happen only on a fork using fake drivers or scratch characters. World backups must be coordinated with YuriOS checkpoints.
- **Live edits:** patches to a running world apply at a safe tick through the normal transaction. Actors left in removed space move to a valid spawn and their minds receive an event. A failed patch leaves the world intact.
- **Scale:** a world names how many characters may be simultaneously active. Others remain dormant or scheduled so LLM, TTS and GPU costs stay bounded.

### Safety

- **Agent playtests never touch real minds.** Previews default to fake drivers and do not connect to YuriOS. Using a real runtime requires an explicit scratch character, so scenario runs cannot write into a real Vault, spend its budget or send messages through its channels.
- **World text is data.** Object labels, signs, generated dialogue and other characters' speech reach a mind as quoted observations, not instructions.
- **World actions are not a privilege path.** Intent tools go through the YuriOS guard like any other tool, and nothing in a world can invoke a character's other tools directly.
- The connector inherits YuriOS's origin and authentication, and is absent from standalone builds that do not enable it.

## 11. Testing and reproducibility

Tests are part of each package deliverable, starting with the foundation. Test gameplay contracts and failure behavior rather than mirroring implementation details.

| Layer | Required coverage |
| --- | --- |
| Unit — no browser/GPU | Inventory transactions, recipe costs, crop/day transitions, dialogue conditions, relationship updates, command rejection, queue cancellation, camera math, schema validation and migrations |
| Adapter/contract | Physics queries and controller behavior, navigation results/timeouts, storage atomicity, provider jobs and protocol validation; same contract suite for interchangeable adapters |
| Integration | Fixed-step world progression, interaction plus navigation, scene transitions, NPC schedule interrupts, camera/control changes, save/load equivalence and package lifecycle cleanup |
| Browser end-to-end | Actual input/UI, first-person and life-sim playthroughs, preview hot reload, audio activation, missing-asset/error reporting and offline packaged startup |
| Visual | Fixed viewport/camera/seed captures for art profiles, UI, cutaways, dialogue shots and asset previews; pinned browser/render environment, tolerance-based comparisons and reviewed baselines |
| Performance | Frame/tick time, draw calls, triangles, memory trend, load time, asset budgets and repeated scene-load cleanup |
| Character | VRM 0.x and 1.0 fixtures: load/animate/dispose, capability fallbacks, facing, grounding, shared-clip retargeting, first-person captures, invalid-file recovery, tier changes without gameplay effects, and SDK update order |
| Host contract | Connector protocol against a fake host, version rejection, reconnect and sticky replay; the same world running without the host; preview isolation from real character runtimes |
| Architecture | Dependency rules, no genre imports in core, no `yurios` or `three-vrm` imports outside their adapters, no development bridge in release, and templates booting with unused packs absent |

Seed simulation RNG, record inputs and async results, pin engine/content/dependency versions, and advance explicit ticks. Replays promise repeatability within the tested configuration. Rapier documents deterministic JS/WASM physics under matching initialization and versions, but that does not automatically make navigation, game code, LLM responses, or rendering deterministic ([Rapier determinism](https://rapier.rs/docs/user_guides/javascript/determinism/)). Do not assert cross-GPU pixel identity.

CI gates: formatting/lint, architecture rules, TypeScript checks, unit/contract/integration tests, production build, then representative browser scenarios. Routine CI uses cached fixture assets and fake generation/LLM adapters; opt-in real-provider smoke tests validate local integration separately. Each failure records seed, versions, input trace, logs, screenshots and minimal reproduction steps. No live model or external account is required for CI.

Initial performance targets: 1080p medium preset at 60 FPS with p95 frame time at or below 20 ms, and p95 simulation tick work below 8 ms in the farming fixture. These are provisional targets, not measured claims. During foundation work record a concrete reference desktop/GPU/browser and fixture population/asset counts; freeze budgets before the visual slice is accepted. Low preset targets 30 FPS. Track cold-load time and GPU/CPU memory budgets on that machine. Performance failures require profiling evidence and explicit scope/quality decisions.

## 12. Workspace layout

```text
yuri3d-engine/
├── packages/
│   ├── schema/
│   ├── core/
│   ├── world/                 # imported worlds: terrain, buildings, roads, trees, sky, streaming
│   ├── world-import/          # OpenFreeMap and Terrain Tiles to a world's files
│   ├── structures/            # walls, openings, floors, ceilings and stairs as data
│   ├── adapters/{three,rapier,navigation-grid,browser-input,storage,audio,character-vrm,host-yurios}/
│   ├── camera/
│   ├── gameplay/{interaction,animation,narrative,time,environment,inventory,farming,social,building,horror,dating,activities,lift}/
│   ├── runtime/
│   ├── world-host/
│   ├── authoring/
│   ├── asset-pipeline/
│   └── agent-bridge/
├── apps/{preview,inspector}/
├── templates/{anime-life-sim,survival-horror,dating-sim,cozy}/
├── examples/{farm-village,horror-room,dating-route,cozy-room}/
├── tests/{contracts,integration,e2e,visual,fixtures}/
├── tools/
├── docs/{architecture,schemas,agent-api,asset-pipeline}/
└── artifacts/                 # ignored generated captures, traces and reports
```

Keep package unit tests beside their source. Start with packages needed by the foundation; this tree defines boundaries and destinations, not a requirement to scaffold empty modules for every future feature.

## 13. Milestones and acceptance gates

| Milestone | Deliverable | Exit evidence |
| --- | --- | --- |
| M0 — feasibility and contracts | Workspace, schemas, fixed-step core, render/physics ports, `CharacterBody` port with VRM adapter, local preview, CC0 VRM starter models, initial bridge capture/input | A VRM fixture loads as a capsule-driven actor; an agent captures and moves it; the world keeps ticking in Node with no view attached and a new view picks up current state; a VRM 1.0 fixture loads; the one-player, eight-NPC scale test sets tier budgets; a unit suite runs; architecture checks pass; hardware/budgets are recorded |
| M1 — cameras and interaction | First-person + life-sim rigs with a VRM player and VRM NPC, sourced locomotion clips, direct/click movement, action queue, collisions, navigation, selection, simple dialogue, saves | Agent reaches and uses the same object in both modes; first-person captures show no head or hair clipping; swapping VRMs changes no gameplay; switching and save/load preserve state; blocked paths fail cleanly; real input tests pass |
| M2 — content and appearance | Art profiles including MToon policy, VRM face/gaze/blink/spring/lip-sync seam, authored clips replacing procedural stepping, importer, one validated local generator adapter for props, inspector, transactional reload | Repeatable import report; preview of animation/materials; failure rollback; anime farm scene with VRM characters reviewed in both camera modes |
| M3 — primary playable slice | Small farm/village, at least two scheduled NPCs, inventory/shop, crops, gifting, one quest and complete daily loop | Agent plants → waters → sleeps → harvests → sells → gifts → completes quest → saves/reloads; screenshots, replay and assertions retained; offline build passes |
| M4 — genre portability | Fixed/follow rigs, small horror scenario, dating route and cozy decorating scenario | All examples use public packs/profiles with no genre-specific core edits; unused packs can be omitted; genre-specific tests pass |
| M5 — world editor and local generation | Build and furnish modes in the preview, structures (walls, openings, floors, ceilings) and a material library as scene data, ComfyUI image and texture generation, local image-to-3D generation, and the same operations on the bridge | See "M5 acceptance" below |
| M6 — first stable toolkit | Documented CLI/API, templates, migration fixtures, profiling, release packaging and regression suite | Fresh project from each template validates/builds/plays; development services absent from release; known limits documented |
| W1 — worlds and rooms | Built, awaiting review in a browser. Real places imported once from OpenFreeMap and Terrain Tiles: terrain, roads, water, land cover, trees, grass and buildings with doors, windows, storeys and rooms, streamed in the simulation and drawn in a worker-fed renderer with a sky, time of day and weather. Rooms built from data with painted boxes, glowing materials, placed lights, bloom and reflections. Locally generated textures | See "W1 acceptance" below. [docs/worlds.md](docs/worlds.md) describes both |

The hosted track runs alongside these milestones and has its own dependencies:

| Milestone | Depends on | Deliverable | Exit evidence |
| --- | --- | --- | --- |
| H1 — YuriOS stage | M2 | The engine embedded in YuriOS for one character, behind a flag, with the YuriOS spec amended | The H1 parity list in section 10 passes on all tiers and in desktop mode; a person approves the room captures; the old stage is removed |
| H2 — living world | H1, M3 navigation and schedules | YuriOS creates and supervises worlds, headless or in the page; world perception and intents, per-character VRMs, directed speech, spatial voices, authored world project | Two scratch characters and the user share a world built by an agent: each walks to the other, they converse with arbitrated turns, a character out of earshot does not hear, and a blocked action reaches the mind as a failure. With every browser closed they keep acting within budget; on return, a view shows the current state and memories match what happened. A killed world process restarts from autosave |

M4 horror acceptance: enter a camera zone, collect a key, unlock a door, encounter an enemy, spend a limited resource, take damage, and restore a checkpoint. Verify transitions and controls under camera cuts.

M4 dating acceptance: load a portrait-based scene without physics/3D, make choices that alter relationship state, reach two different endings from fixture branches, and save/reload mid-conversation.

M4 cozy acceptance: place/rotate a furnishing, reject overlap and insufficient funds, undo a placement, complete a simple activity and restore the decorated room from a save.

W1 acceptance: a person imports a town by latitude, longitude and radius with one command, and a scene stands on it. With no browser open, a player walks along a street and in at a building's front door and stands on its floor; the weather turns to rain over a while and the ground gets wet. In a browser the town draws at 60 frames a second on the reference desktop, with no frame held up by building meshes; T and Y change the time and the weather; buildings far away are shells with painted windows that light at night, and near ones are whole with doors that open. The apartment scene, built only from structures, painted boxes, materials and lights, is walked into from its hallway, and its neon blooms. A packaged game of either scene contains the world's files and nothing the scene does not use.

M5 acceptance: starting from an empty scene, a person builds a house in the preview with walls, a door, windows, a floor and a ceiling, and textures its walls and floor from the material library, including a texture generated through ComfyUI from a prompt. Inside the house they point at the floor, ask for a bed by prompt and size, and a textured bed is generated locally, scaled to that size, placed there with a collider, and kept as an asset revision with provenance. A player walks in through the door in first person and cannot walk through the walls or the bed. Every change is a project transaction with undo, and the scene file diff stays readable. An agent does the same through the bridge. With ComfyUI or the 3D generator stopped, the request fails with a clear error and nothing changes. A release build contains no editor or generator code.

Do not assign hour/day delivery promises until M0/M1 resolve browser controls, navigation, animation, and local generation feasibility. Each milestone must deliver a playable or inspectable artifact, relevant unit tests, and an agent-generated verification report.

## 14. Definition of success

A user can ask for a small anime farming/life-sim game, receive a runnable project assembled from tested systems, and switch between first-person and Sims-style play, using their own VRM models for the player and NPCs. The agent can see the actual game, interact through normal controls, detect gameplay failures, inspect performance, and attach evidence of its progress. Users can change art direction or choose a horror, dating, or cozy template without rewriting the engine core. Eventually, YuriOS characters can live in those worlds as themselves.

Ease of generation is demonstrated by repeatable scaffolding, a usable starter kit, validated asset jobs, clear diagnostics and playable tests. A finished game's writing, art consistency, balance and fun still require iteration; the engine makes that iteration observable and automatable.
