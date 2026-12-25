# World Engine: Design and Phase Plan

> **Status:** every phase below (P0–P5) has shipped, and the sanctuary room was retired on 2026-12-08. Read the phase sections as the design record of how it was built; [§11](#11-phase-plan-and-exit-evidence) marks each phase's status.
>
> **Normative authority:** [`SPEC.md` §40](../SPEC.md#40--worlds-the-simulated-place-she-lives) is the normative specification. This document is the plain-language architecture, protocol, data layout, risk register, and phased implementation plan. If anything here disagrees with `SPEC.md`, `SPEC.md` wins.

## 1. Motivation and overview

Before this, each YuriOS companion lived in an isolated, fixed procedural room (`web/js/stage/SanctuaryScene.js`, SPEC §6, retired on 2026-12-08). She had no spatial position, no apartment to walk through, and no shared place where multiple companions could inhabit the same building or city.

The world engine replaces that fixed room with a real 3D simulation owned inside YuriOS (`engine/`), imported as a first-party snapshot of the Apache-2.0 TypeScript engine (`Yuri3DEngine`: Three.js 0.185.1, `@pixiv/three-vrm` 3.5.5, Rapier WASM, TypeBox, headless Node `WorldHost`, OpenFreeMap city importer, parametric tower builder, and live world editor).

What this gives YuriOS:

- **One or more supervised worlds** started, stopped, and created from a new **Worlds** section on the switchboard.
- **A home for every character.** Each one lives in a **Skyreach** by default — the one-unit `skyreach` preset, given to her the first time her World is opened (SPEC §40.7). A **shared house tower** on the `new-york` preset is the multi-resident alternative: every resident gets her own furnished apartment unit, and the tower expands floors/units as the roster grows past 8. Each character is resident in at most one world at a time.
- **Embodied minds:** simulation perception feeds her `SignalBus` and `WorldModelStore`, while Guard-governed MCP tools let her move, approach people, use objects, and look around through her existing mind loop.
- **Living social worlds:** residents within earshot hear each other, take turns through a per-world arbiter, keep isolated Vault memories with true speaker attribution, and speak through 3D spatialized audio when the user's walking avatar is nearby.
- **In-app world authoring:** edit mode in the world page, real-world map import, genre packs/templates, and GPU-gated texture/prop generation via ComfyUI (primary), a built-in YuriOS `forge/` variation (fallback), and Microsoft TRELLIS (MIT) for 3D props.

`VrmStage` is kept for desktop mode (`?desktop=1`) and studio previews; Live2D, the bodyless text room, Telegram, and `yurios chat` continue to work unchanged.

---

## 2. Vocabulary and ownership

| Term | Meaning |
|---|---|
| **world project** | Authored files on disk (`project.json`, scenes, art profiles, materials, map chunks, local assets). |
| **World** | One running headless simulation instance of a world project. |
| **resident** | A registered character placed in a World via her `residence` binding. |
| **unit** | An addressable home inside a World (door, furnishings, semantic home anchors: `bed`, `window`, `desk`, `seat`, `door`). |

Name disambiguation inside YuriOS:

- `yurios/world/` — FastAPI host, character runtimes, routes, MCP tool plumbing.
- `vault/world/` — a character's present-tense belief store (`WorldModelStore`, SPEC §19) and prose `setting.md` (§2.5).
- `yurios/sim/` — new Python package owning world records, Node supervision, the `host-v1` connector, the turn arbiter, and `FakeWorld`.

### Ownership boundary

| Concern | Owner |
|---|---|
| Persona, SOUL, Vault, memory, mood, goals, LLM calls, token budget, TTS/STT, Guard | YuriOS |
| Positions, reachability, physics, object state, world time/weather, rendering, what can be perceived | Engine |
| What a character decides to attempt | YuriOS (emitted as an intent) |
| Whether the attempt succeeds | Engine (normal command validation) |

**Invariant:** the engine never imports YuriOS, and YuriOS never reads simulation internals directly. Only `engine/packages/adapters/host-yurios` (TS) and `yurios/sim/connector.py` (Python) speak both sides. Without YuriOS attached, every world still runs cleanly on schedule or fake drivers.

---

## 3. Repository layout, assets, and JS build topology

### 3.1 Snapshot import (`engine/`)

At P0, `engine/` is imported as a first-party snapshot (no `git subtree`, no ongoing upstream dependency — matching `PROVENANCE.md`).

- **Included:** `packages/`, `apps/preview/`, `tools/`, `tests/`, `templates/`, `examples/m0-fixture/`, `engine/docs/`, and `engine/SPEC.md` (with engine §10 marked superseded by YuriOS SPEC §40).
- **Working-tree additions preserved:** `scenes/new-york.scene.json`, `profiles/manhattan-dusk.json`, and `worlds/new-york/` (8.9 MB, 841 chunks). Registered in `examples/m0-fixture/project.json` and credited in `CREDITS.md` so `(cd engine && npm run preview -- --scene new-york)` works out of the box.
- **Excluded:** `node_modules`, `dist`, `artifacts`, `.yuri3d`, `test-results`, `.playwright-mcp`, `.vitest`, `.git`, and `docs/yuri-recipe/` (non-runnable external Blender scripts).
- **Package names:** remain `@yuri3d/*`.

### 3.2 Licence-clean furniture replacement (TRELLIS + CC0)

In the source engine, the 21 apartment/highrise furniture GLBs (`runtime/generated/prop.*/*.glb`, ~58 MB) were generated with Tencent Hunyuan3D-2, whose community licence is **not valid in the EU, UK, or South Korea** (including generated outputs). Committing those models would restrict distributing YuriOS globally.

At P0:

1. **Drop all Hunyuan3D-2 `.glb` files** and retire `packages/adapters/generator-hunyuan3d` as the default 3D backend.
2. **Add `@yuri3d/adapter-generator-trellis`** backed by **Microsoft TRELLIS (MIT License)** and **regenerate all 21 apartment/highrise props** from the existing Apache-2.0 Qwen-Image `reference.*` images.
3. **Bundle curated CC0 3D furniture packs** (Quaternius / Poly Haven / Kenney, CC0 1.0) into the starter library alongside the TRELLIS-regenerated furnishings.
4. Prune stale asset revisions, rebuild `assets/manifest.json` (`npm run assets:import -- examples/m0-fixture`), re-run `tools/make-apartment.ts`, `tools/make-highrise.ts`, and `tools/make-location.ts --preset new-york --tower` so `furnish.ts` recalculates bounds and tabletop heights against the new meshes, and verify every scene and vitest test passes.

### 3.3 Binary assets in git

The engine's binaries — VRM characters, `.vrma` animations, `.glb` props, generated PNGs (~38 MB) and world `.bin` grids, about 180 MB in all — are ordinary git objects. There is no Git LFS: a plain `git clone` is complete, and nothing in the installer or the doctor depends on a second tool. The largest file is a ~22 MB VRM, well under GitHub's 100 MB push limit.

The cost is that every revision of a binary stays in every clone. That is cheap today because the committed set barely moves: assets generated at runtime (P5) are written to `DATA_DIR/worlds/<id>/project`, not the repository, so history grows only when the `m0-fixture` library is regenerated on purpose. If that churn ever makes clones heavy, move the binaries to Git LFS then (see Section 12).

### 3.4 `web/` ↔ `engine/` build linkage

Engine packages declare internal workspace dependencies like `"@yuri3d/schema": "*"`. Because `web/` has its own `package-lock.json` outside `engine/`'s npm workspace, listing `"@yuri3d/view": "file:../engine/packages/view"` directly against unbundled workspace sources would cause `npm ci` in `web/` to fail resolving `@yuri3d/*` on the public npm registry.

Instead:

- `engine/packages/view` (`mountWorldView(container, link, opts)`, no dev bridge) and `engine/packages/editor` (edit-mode panels) build inside `engine/` as **pre-bundled ESM library outputs** (Vite library mode).
- Both declare `three`, `@pixiv/three-vrm`, and `@pixiv/three-vrm-animation` as externalized `peerDependencies` and bundle internal `@yuri3d/*` code.
- `web/package.json` consumes clean `file:../engine/packages/view` and `file:../engine/packages/editor` dependencies, keeping its own `package-lock.json` and one deduped `three@0.185.1`.
- During development (`cd web && npm run dev`), `web/vite.config.js` aliases `@yuri3d/{view,editor}` to TypeScript source for instant hot reload.
- Build order everywhere (`install.sh`, `Dockerfile`, docs): `(cd engine && npm ci && npm run build)` before `(cd web && npm ci && npm run build)`.

### 3.5 Python package (`yurios/sim/`)

- `yurios/sim/registry.py` — atomic persistence of `DATA_DIR/worlds.json`.
- `yurios/sim/supervisor.py` — non-blocking Node process spawn, widening backoff, crash-loop halt, `MAX_RUNNING_WORLDS` cap, explicit Node ≥22.18 binary discovery (handling non-interactive daemons without `nvm` on `PATH`), autosave restart.
- `yurios/sim/connector.py` — async `host-v1` WebSocket client (using `aiohttp`, already a direct dependency in `pyproject.toml`, or an explicitly declared `websockets` dependency).
- `yurios/sim/arbiter.py` — P4 turn arbiter and earshot speech router.
- `yurios/sim/fake.py` — in-process `FakeWorld` speaking `host-v1`, keeping the entire pytest battery offline and Node-free.

Import layering (`tests/test_layering.py`): `world` → `sim`; `mind` never imports `sim` (it receives `Signal`s, reads `WorldModelStore`, and emits MCP tool calls). Zero new import cycles; all `yurios/sim/` modules are mypy-checked from introduction.

---

## 4. Process topology, proxying, and `host-v1` protocol

```text
Browser (:8768, OwnerAccessMiddleware)
  ├── GET  /worlds/{wid}/                  → web/world/ Vite bundle (no-cache, CSP)
  ├── GET  /worlds/{wid}/world/*           → HTTP proxy → Node world-host (/world/*, chunks.bundle.json, --library)
  ├── WS   /ws/worlds/{wid}/view           → bounded coalescing WS proxy → Node world-host (/view, 30 Hz)
  ├── WS   /ws/worlds/{wid}/audio          → multiplexed spatial TTS + user mic STT (P4)
  ├── SSE  /api/worlds/events              → house world EventHub
  └── SSE  /api/characters/{id}/events?presence=0  → focused character chat/mind stream

YuriOS FastAPI (:8768)
  └── WorldSupervisor (yurios/sim)
        ├── spawns 1 Node process per running World (127.0.0.1, ephemeral port, pipe tokens)
        └── opens 1 WS connector (host-v1) → Node world-host (/host)
```

### 4.1 Required P1 additions to `engine/packages/world-host`

Today `packages/world-host/src/cli.ts` reads `YURI3D_VIEW_TOKEN` from the environment, has no `/host` endpoint, and `WorldHost` only checkpoints in memory. P1 adds:

1. **Private pipe/stdin token handoff** for both `viewToken` and `hostToken` (never in argv or env).
2. **`/host` WebSocket endpoint** wired to `packages/adapters/host-yurios`, speaking `host-v1`.
3. **Filesystem autosave:** `--save <path>` loads existing autosave on boot (if present), periodically writes atomic checkpoints (temp file + rename), and flushes on `SIGTERM` or `save.now`.
4. **Shared asset library root:** `--library <dir>` resolves read-only shared assets (`engine/library/`) when not overridden inside `project/`.
5. **Persona-bound mode flag:** disables `agent-bridge` and `T`/`Y` interactive time/weather jumps, and accepts `clock.sync` from the host.

### 4.2 HTTP & WebSocket proxying on `:8768`

- **HTTP world assets (`/worlds/{wid}/world/*`):** Proxied to the running Node `world-host` rather than served raw from FastAPI. This preserves `world-host`'s on-the-fly gzipped `chunks.bundle.json` (1 request instead of 841–1,598 fetches for New York / Hong Kong), `.bin`/`.json` gzip compression, and `--library` resolution in one place. When a World is stopped, FastAPI serves only lightweight metadata (`project.json`/thumbnails) off disk with path-escape checks.
- **View WebSocket (`/ws/worlds/{wid}/view`):**
  - Snapshots arrive at 30 Hz (`snapshotEvery: 2`).
  - **Bounded per-client send queue with snapshot coalescing:** if a slow/mobile/Tailscale tab falls behind, older queued `snapshot` frames are replaced by the newest snapshot while `welcome` and control frames are never dropped. A stalled tab can never block the shared FastAPI event loop.
  - **Tight client→world frame limit:** 256 KB max frame size from browser to Node (never `world-host`'s 64 MB 4K capture ceiling).
  - **Single-avatar input lease:** when multiple browser tabs view the same World, only the active/focused tab holds input control over the user's walking avatar; other tabs spectate cleanly without fighting WASD/mouse input (with an explicit take-control transition on focus/click).
- **Event-loop budget & CSP:** P1 validates the `tests/test_host.py` heartbeat test while the proxy streams active 30 Hz traffic, and verifies `WorldRenderer`'s module worker (`worker-src 'self' blob:`) and Rapier WASM (`'wasm-unsafe-eval'`) work cleanly under `yurios/world/raw_assets.py`'s existing CSP.

### 4.3 `host-v1` protocol contract

Schemas live in `engine/packages/schema` and export JSON contract fixtures validated by both vitest and pytest.

#### Host → Engine

| Message | Payload & notes |
|---|---|
| `hello` | `{protocol: "host-v1", worldId, personaBound: true}` |
| `clock.sync` | `{mode: "realtime" \| "fixed" \| "sim", epochMs, hourOfDay}` — driven by YuriOS's injected `Clock` |
| `resident.add` | `{actorId, characterId, name, unitId, vrmUrl, metrics?: {height, eyeHeight, radius}, driver: "external" \| "schedule"}` |
| `resident.remove` | `{actorId}` |
| `presentation` | `{actorId, op, ...}` — maps every SPEC §4 `avatar` op (`expression`, `expression_raw`, `look_at` with `{mode}`, `{target}`, `{entity}`, or `{anchor}`, `bone`, `bone_reset`, `mouth`, `material_color`, `animation`, `load_model`) |
| `intent` | `{id, actorId, kind: "moveTo" \| "approach" \| "interact" \| "sayTo" \| "goHome" \| "stop", target?, verb?, text?}` |
| `speech` | `{actorId, active: boolean, text?, target?}` — drives simulation perception/earshot and speaking state only; **never** carries audio RMS levels (lip-sync comes client-side from `AnalyserNode` per SPEC §5.1) |
| `user.focus` | `{actorId \| null}` |
| `user.arrive` | `{unitId \| actorId}` — places the user's walking avatar at a safe arrival spot in/outside the target unit |
| `save.now` | `{requestId}` — triggers an immediate atomic autosave flush |

#### Engine → Host

| Message | Payload & notes |
|---|---|
| `welcome` | `{protocol: "host-v1", session, tick, sceneId, units[], residents[]}` |
| `perception` | `{actorId, tick, location: {building, floor, unit, room}, nearby_actors[], nearby_objects[], actions[], heard[]}` — play observations only, emitted on change plus a slow cadence |
| `outcome` | `{intent_id, actorId, status: "done" \| "blocked" \| "unreachable" \| "cancelled" \| "timeout", reason?}` |
| `user` | `{position, unit, near: actorId[], freecam: boolean, active_views: number}` |
| `lifecycle` | `{kind: "body_ready" \| "world_closing" \| "scene_changed" \| "displaced", actorId?, detail?}` |

Unknown ops and unsupported protocol versions log structured diagnostics and never crash either side.

---

## 5. Data layout, time, and save semantics

```text
DATA_DIR/
├── characters.json                 # CharacterRecord gains `residence: {world, unit, options}`
├── worlds.json                     # Atomic registry of world records
├── bodies/                         # Shared VRM & Live2D library (SPEC §6.8)
└── worlds/
    └── <wid>/
        ├── project/                # Engine world project (references engine/library/ via --library)
        ├── saves/
        │   └── autosave.json       # One continuous save for persona-bound worlds
        └── backups/                # House-coordinated world backups
```

- **World record (`worlds.json`):** `{id, name, project, scene, clock_mode ("realtime"|"fixed"|"sim"), lifecycle: {enabled, autostart}, max_active_residents: 8, budget, created_at}`.
- **One body, one place:** a character may have at most one `residence.world`. World state is house state — never placed inside any character's Vault and never exported onto character cards (§30).
- **VRM bodies & capsule metrics:** a resident's model comes from `CharacterRecord.body.vrm` resolved through `BodyLibrary` (`/api/bodies/vrm/<id>/file` or bundled fallback). `yurios/characters/vrmbody.py` extracts height/eye-height metadata from the VRM's glTF JSON header on inspect so headless Node never parses user VRMs.
- **Persona-bound rules:**
  - **No rewind / no save-scumming:** one continuous `autosave.json`. Rewinds exist only on scratch or forked worlds using fake drivers or scratch characters.
  - **No pause from the mind's view:** stopping a World emits `world_closing`; her mind, text room, and channels keep running.
  - **House-synced clock:** `clock_mode: "realtime"` syncs to YuriOS's injected `Clock` (`VirtualClock` stays deterministic in tests). `clock_mode: "fixed"` may lock visual lighting (e.g. perpetual Manhattan dusk) without pausing or rewinding real time.
  - **Coordinated backups vs. single-character restore:** A **house backup** pairs `DATA_DIR/worlds/<wid>/` with character snapshots. Restoring a **single character's snapshot** restores only her Vault and re-seats her body at her unit's home anchor in the live World (with a `lifecycle` notice so her location beliefs resync) — never rewinding a shared World for her neighbours.

---

## 6. Switchboard, API, and pages

### Switchboard "Worlds" section

A second `section.board` reusing `board-head` and the existing card classes:

- **World card:** name, scene/preset, live state badge (`STARTING`, `RUNNING`, `STOPPED`, `CRASHED`), world time & weather, resident portrait strip, active/total residents, free units, and actions (`Enter`, `Start`, `Stop`, `Restart`, `Edit` [P5], `Archive`).
- **Create world wizard:**
  1. **City preset + tower** (`new-york`, `hong-kong`, `seoul`, `tokyo`, etc. with storeys and units per floor),
  2. **Real place** (`lat`, `lon`, `radius` via `yuri3d map`),
  3. **Template / genre pack** (`cozy`, `anime-life-sim`, `dating`, `horror`, empty plot).
  Generation runs as an async background job streaming progress on `/api/worlds/events`.
- **Character drawer:** shows `Lives in: <world> · <unit>` with a **Move** control.

### Routes

Registered in `yurios/world/host/worlds.py` and `pages.py` ahead of the `/api/characters` runtime dispatcher:

- `GET/POST /api/worlds`, `GET/PATCH/DELETE /api/worlds/{wid}`
- `POST /api/worlds/{wid}/{start|stop|restart}`
- `GET/PUT /api/worlds/{wid}/residents`, `PUT /api/characters/{id}/residence`
- `POST /api/worlds/jobs`, `GET /api/worlds/jobs/{job_id}`
- `GET /api/worlds/events` (house-level SSE `EventHub`)
- `GET /worlds/{wid}/` (serves `web/world/`, `Cache-Control: no-cache`, supports `?resident=<id>`; if the World is `STOPPED`, renders a clean "Start & Enter" gate)
- `GET /characters/{id}/sanctuary/` (since P2, redirects to `/worlds/{wid}/?resident={id}`, moving her into a Skyreach first if she lives nowhere; `?desktop=1` continues serving the `VrmStage`-only page)

The full route list is in [HTTP & event API → Worlds](api.md#worlds).

---

## 7. Residents, bodies, and spatial presence (P2)

### Multi-unit tower and default house world

> The tower is the shared, multi-resident World. A character's *own* default home is the one-unit Skyreach (SPEC §40.7, [Bodies → Her home](bodies.md#her-home)); she lives in the tower only if she is moved there.

`tools/tower-builder.ts` is extended from a single duplex penthouse into a parametric multi-unit residential tower: N residential floors × M units per floor, each unit with a door, TRELLIS (MIT) + CC0 furnishings, semantic home anchors (`bed`, `window`, `desk`, `seat`, `door`), and lift stops on every residential floor. The default house world uses the `new-york` preset. If the roster exceeds `max_active_residents` (default 8), the tower auto-expands units; up to `max_active_residents` run active minds/full detail while extras stay scheduled/dormant.

### Extending `VrmBody` (not layering `Performer`)

In the engine, `VrmBody` (`@yuri3d/adapter-character-vrm`) already implements authored locomotion clips, foot planting, tier cadence (`full` / `reduced` / `distant`), blink, gaze, expressions, and `AudioLevelSource` lip-sync. Meanwhile `packages/adapters/companion/src/performer.ts` wraps plain-JS studio scripts with their own `WalkRig` and `FaceRig`. Layering `Performer` on top of `VrmBody` in world scenes would create competing bone/expression writers and break the 9-VRM frame budget.

Instead, P2 extends `VrmBody` cleanly in typed TypeScript with the missing SPEC §4 presentation operations — YuriOS's 8-name expression palette, `expression_raw`, `bone`/`bone_reset` overrides, `material_color`, and upper-body gesture overlays — alongside `dressBody` look/spring settings.

Additional P2 body requirements:

- **Dynamic `resident.add` / `resident.remove`** in `WorldHost` + live view actor spawn/despawn.
- **Asynchronous VRM load** so residents arriving in a running world never hitch the main thread for ~0.5 s.
- **Host-supplied VRM URLs** (`/api/bodies/vrm/{id}/file`) without manifest pre-registration.
- **Voice-stack sharing groundwork:** separate user-mic STT/VAD from per-character TTS and share identical TTS/STT model weights across characters on the same backend (preventing N × ~2.2 GB RSS multiplication).
- **Yuri's cat (`Cat.js`)** ported as a procedural apartment actor (perches, walking, jumping) so §6.1 lore and §27's promise scenario stay intact.
- **Low / mobile quality preset** in `worldQualityMode`, measured on constrained viewports before retiring the sanctuary.

### Combined presence truth table

| Surface open | Character SSE `presence` param | Contributes to `user_present`? |
|---|---|---|
| World page — user avatar near resident (same unit or earshot), non-freecam | `presence=0` | **Yes** (`spatial_near = true`) |
| World page — user avatar far away or in free camera | `presence=0` | **No** (`spatial_near = false`) |
| Desktop pet (`?desktop=1`), Text room, Live2D, `yurios chat` | `presence=1` | **Yes** (`non_world_viewers > 0`) |
| Mind debug page, Telegram, notify channel | `presence=0` | **No** (drain only) |

Effective presence is `(non_world_viewers > 0) OR spatial_near`. `user_present` / `user_absent` fire only on transitions of that combined state.

### Sanctuary deletion

`SanctuaryScene.js`, `sanctuary/*`, `Rain.js`, `Post.js`, and the room branch of `web/js/main.js` were deleted on 2026-12-08, at the user's direction. The gate had asked for four things:

1. Human approval of side-by-side captures — given as that direction instead.
2. Verified low/mobile quality preset in the engine view — `worldQualityMode` `low`/`auto`.
3. Yuri's cat ported as a procedural apartment actor — `ProceduralCat`, in each World's first unit.
4. Frame and load budgets hold (and `HOUSE_PLACE` / default `setting.md` updated) — neither done: the home World has no budget run, and `HOUSE_PLACE` still describes the Sprawl room, which a resident's World line outranks.

Since then `/characters/<id>/sanctuary/` opens her World for every way in but `?desktop=1`, moving a character who lives nowhere into a Skyreach first (a Lakeside Cottage until 2026-12-25) (SPEC §40.7).

---

## 8. Embodied minds (P3)

- **Signals:** `world_arrived`, `world_left`, `intent_outcome`, `user_nearby`, `world_event`, `world_closing` join `SIGNAL_TYPES` (§16.2). APPRAISE scores them with zero LLM calls.
- **Location & situation:** `WorldModelStore` tracks location beliefs and caches the latest `perception` payload. `situation()` renders her residence and current perceived location; `setting.md` stays for text-only / non-resident contexts.
- **World hands (native MCP split, SPEC §7.5):**
  - Tools: `world_go_to(place)`, `world_approach(person)`, `world_use(object, verb)`, `world_look_around()` — all behind the Guard, allowlist, and per-tool rates, usable in goal steps via `mind/handwork.py`.
  - `ToolServerEnv` (`world/tools/spawn_env.py`) adds one boolean `world: bool = False`. No host URL or `OWNER_TOKEN` is ever passed to the MCP subprocess.
  - `world/tools/server.py` validates arguments and returns structured contracts; `world/brain.py._realise` dispatches action intents in-process via `yurios/sim/connector.py` (start-don't-await, outcomes returning as `intent_outcome` signals), and `world_look_around` hydrates its return payload in-process from `WorldModelStore`'s cached perception snapshot (the `show_picture` pattern). In-memory MCP contract tests keep running without an HTTP server.
- **Hierarchical multi-level navigation:** `NavGrid` is currently single-level 2D. P3 adds a hierarchical floor-graph (per-floor 2D nav-grids joined by stair and lift portal edges) so `MoveTo` plans seamlessly across storeys, stairs, and lifts.
- **Graceful degradation:** Budget exhaustion, `DORMANT`, or `MIND_ENABLED=false` falls back to the engine's schedule `ActorDriver`.
- **Reflexes & weather:** REGULATE gaze reflexes target semantic anchors (`{anchor: "window"}`), replacing hard-coded `WINDOW_TARGET`. Per-character `rain` is retired for residents; rain state derives from world weather at her location.

---

## 9. Social life and spatial speech (P4)

- **Earshot speech:** Spoken replies and murmurs deliver `heard_speech` signals (quoted as data, never instructions) only to residents within engine-determined earshot. User speech addresses the targeted character; nearby residents overhear at low salience.
- **Turn arbiter (`yurios/sim/arbiter.py`, one per World):** enforces one speaker per earshot cluster, exchange length caps, cooldowns, a reply-loop breaker, individual character budget governors, and a per-world unattended budget cap.
- **Deep turn attribution:** Thread `speaker: {id, name, is_user} | None` across `TextTurns.run`, `ConversationalBrain` (`world/brain_protocol.py`), `BrainAdapter`, `MemoryStore`, `ConversationLog`, and `chat.js`.
  - **DREAM isolation:** `mind/dream.py`'s `USER.md` update pass ignores non-user speakers so peer conversation never contaminates `USER.md`.
  - Each Vault records only what she herself heard; a failed turn leaves no trace.
- **World audio socket (`/ws/worlds/{wid}/audio`):** One multiplexed WebSocket per world view replaces opening N `/ws/voice` sockets.
  - Upstream: user mic PCM + addressed character → house-shared STT/VAD.
  - Downstream: speaker-tagged `{speaker, pcm, sr, utterance_id}` PCM frames for every resident speaking within earshot (only synthesized when a world view is open and the user's avatar is within earshot; unattended exchanges skip TTS).
  - Browser: each speaker connects to a dedicated WebAudio `PannerNode` (3D spatialized from actor transform and camera listener) → per-speaker `AnalyserNode` → `VrmBody.setAudioLevelSource(...)`.

---

## 10. Authoring and asset generation (P5)

- **World editor:** `@yuri3d/editor` mounts in edit mode inside the world page. Patches apply at safe simulation ticks through `@yuri3d/authoring` transactions with undo; failed patches leave the live World intact. Displaced actors relocate to a valid spawn and receive a `displaced` lifecycle event.
- **Asset generation:**
  - **Primary image/texture provider:** External **ComfyUI** configured via house-level `.env` and House Settings (§11.2, e.g. `COMFYUI_URL`, replacing `.yuri3d/services.json`).
  - **Built-in YuriOS fallback:** An in-process adapter over YuriOS's own `yurios/forge/` image backends (`diffusers`, `krea2`, `anima`, `openrouter`) so texture and reference-image generation works out of the box inside YuriOS without requiring ComfyUI.
  - **3D model generation:** Local **Microsoft TRELLIS (MIT)** worker (`@yuri3d/adapter-generator-trellis`) as the default image-to-3D backend.
  - **VRAM coordination:** Every local GPU job (ComfyUI, built-in `forge/` variation, TRELLIS) acquires `yurios/world/vram.py`'s shared `ParkGate` and card-claim so generation never OOMs against the chat LLM. Unavailable generators fail cleanly without changing project files.
  - Provenance and licence metadata are recorded in `assets/manifest.json` / `sources.json`.
- **Map import & templates:** `yuri3d map`, all templates, and all genre packs are selectable from the switchboard's Create World wizard.

---

## 11. Phase plan and exit evidence

| Phase | Status | Delivers | Exit evidence |
|---|---|---|---|
| **P0 Import** | Shipped | `engine/` snapshot (Hunyuan3D-2 props dropped; `@yuri3d/adapter-generator-trellis` added and all 21 apartment/highrise props regenerated with TRELLIS [MIT] + CC0 starter furniture packs bundled; `new-york` registered & credited), binary assets (`.vrm`/`.vrma`/`.glb`/generated `.png`/world `.bin`) as ordinary git objects, `THIRD_PARTY_NOTICES.md`, `PROVENANCE.md`, `pyproject.toml` ruff exclude, `install.sh` (Node ≥22.18 + `nvm` path resolution), `Dockerfile`, `yurios doctor`, `scripts/security_audit.py`, `check.sh` engine stage | `./scripts/check.sh` green including the `engine` stage. Inside YuriOS, `(cd engine && npm run preview -- --scene new-york)` and `--scene highrise` render cleanly with TRELLIS + CC0 furnishings and zero Hunyuan3D assets, verified in a browser by a person. `./scripts/smoke_install.sh` passes. |
| **P1 Worlds service** | Shipped | `yurios/sim` (`registry`, `supervisor` with `MAX_RUNNING_WORLDS`, `connector`, `FakeWorld`), `world-host` additions (pipe tokens, `/host`, atomic disk autosave + SIGTERM flush, `--library`, `clock.sync`, persona-bound lockouts), `/api/worlds*`, house hub `/api/worlds/events`, HTTP `/world/*` proxy (`chunks.bundle.json` + gzip), bounded/coalescing `/ws/worlds/{wid}/view` proxy + single-avatar input lease, `web/world/`, `@yuri3d/view` ESM library bundle, switchboard Worlds section with create-from-preset | Create "New York" from the switchboard, start it, enter it, and walk; open a second tab and confirm single-avatar input lease prevents fighting. Close every tab and verify the world keeps ticking. Kill the Node process and verify restart from autosave. `test_host.py` heartbeat test holds while the proxy streams. Module worker and Rapier WASM run cleanly under existing CSP. |
| **P2 Residents** | Shipped | Multi-unit auto-expanding tower, default house tower, `residence` binding, `vrmbody.py` capsule metrics + host-supplied VRM URLs, dynamic `resident.add`/`remove`, `VrmBody` extended with §4 presentation (no `Performer` layering), async VRM load, low/mobile quality preset, Yuri's cat ported, shared/deduped voice-stack groundwork, combined spatial + non-world presence, switchboard arrival fast-travel, sanctuary redirect (+ Start & Enter gate when stopped), then sanctuary deletion | Three characters in three units (plus >8 auto-expansion test). Walk to one (or enter from switchboard) and talk by voice, with lip sync on the right body while others idle. Desktop pet, Live2D, text room, and Yuri's cat all work. Low/mobile preset verified. A person approves side-by-side captures before `SanctuaryScene.js` is removed. |
| **P3 Embodied minds** | Shipped | Perception signals, location beliefs in `WorldModelStore` + `situation()`, native MCP world tools (`server.py` + `brain.py._realise` / cached perception, no HTTP back-channel), outcomes, hierarchical multi-level navigation (stairs + lifts), schedule fallback, semantic anchor REGULATE reflexes, world weather | Asked to, a character takes the lift to another unit. A blocked action reaches her mind as a failure. With her budget exhausted she follows her schedule. In-memory MCP contract tests pass with no HTTP server. |
| **P4 Social** | Shipped | `heard_speech`, `TurnArbiter`, deep `speaker` attribution (`TextTurns` → `ConversationalBrain` → `MemoryStore` → `ConversationLog` → `DREAM` `USER.md` isolation), `/ws/worlds/{wid}/audio` multiplexed spatial TTS + shared STT/TTS stack, earshot filtering | Engine H2 acceptance: two scratch characters walk to each other and converse with arbitrated turns; spatial TTS plays with per-speaker lip sync when the user is near. One out of earshot does not hear. With browsers closed they keep acting within budget and skip TTS. Memories match what happened and `USER.md` is never polluted by peer speech. |
| **P5 Authoring** | Shipped | `@yuri3d/editor` bundle in edit mode, live patches at safe ticks, ComfyUI primary provider (`.env` + House Settings) + built-in YuriOS `forge/` variation fallback + TRELLIS (MIT) local 3D worker all gated by `ParkGate`, map import, templates | A person builds and furnishes a room in a running world with undo. A generated prop/texture lands with a collider and provenance while parking the chat LLM cleanly without OOM. With ComfyUI stopped, either the built-in `forge/` fallback runs or the request fails cleanly with nothing changed. |

---

## 12. Risk register and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| **Upstream engine drift** | Engine evolves separately after snapshot | Owned first-party in `engine/` (`PROVENANCE.md`); no silent sync dependency. |
| **Node ≥22.18 runtime dependency** | Daemon `PATH` misses `nvm`; Docker final stage lacks Node | `install.sh` enforces ≥22.18 and records/resolves Node path for `WorldSupervisor`; `Dockerfile` installs Node ≥22.18 in runtime stage; `yurios doctor` verifies it. |
| **Multi-world RAM footprint** | Each Node + Rapier + city process takes ~200–400 MB | Cap concurrent running worlds via `MAX_RUNNING_WORLDS` (default 2–3). |
| **WS proxy backpressure** | Slow/Tailscale tabs stall the shared FastAPI event loop | Bounded per-client queues with snapshot coalescing, 256 KB client frame cap, verified against `test_host.py` heartbeat test. |
| **CPU-bound 9-VRM ceiling & mobile** | Engine benchmarks are desktop-only (RTX 5070 Ti / i9-7900X) | Default `max_active_residents=8`; extend `VrmBody` directly (preserving tiers); gate sanctuary deletion on a verified low/mobile preset. |
| **Multi-level navigation (P3)** | Current `NavGrid` is 2D single-level; lift cars teleport | Design hierarchical floor-graph (per-floor nav-grids + stair/lift portal edges) as a dedicated P3 engine milestone. |
| **Multi-speaker voice memory (P2/P4)** | Per-character `VoiceStack` is ~2.2 GB RSS | Separate user-mic STT/VAD from TTS and share model weights across characters on the same backend. |
| **Peer speech contaminating `USER.md` (P4)** | Other residents' utterances misattributed to human user | Thread `speaker` through `MemoryStore`/`ConversationLog` and explicitly exclude non-user speakers from `mind/dream.py`'s `USER.md` pass. |
| **Forward-axis mismatch** | Engine faces +Z, YuriOS −Z | Semantic `{entity}`/`{anchor}` gaze targets on `host-v1`; VRM load normalization handles bone orientation. |
| **Binary history growth** | ~180 MB of engine binaries are ordinary git objects; every regenerated revision of the `m0-fixture` library stays in every clone for good | Runtime-generated assets live under `DATA_DIR`, never in the repo; regenerate the fixture library sparingly and prune stale revisions before committing. If clones grow heavy, move the binaries to Git LFS or a GitHub Releases asset fetch script (like `scripts/fetch_live2d.py`). |
| **ODbL share-alike on map data** | Kept OSM worlds (`new-york`, `hong-kong`, `hallstatt`) require attribution and share-alike on derived map databases | Credit in `THIRD_PARTY_NOTICES.md` and `CREDITS.md`; display live attribution in the world page. |
| **GPU contention in P5** | Generation OOMs against resident LLM | Route ComfyUI, built-in `forge/`, and TRELLIS through `world/vram.py`'s shared `ParkGate` and card-claim. |
| **Vault vs. world save asymmetry** | Vaults cannot rewind with a world save | Continuous autosave only on persona-bound worlds; single-character snapshot restore re-seats only that character without rewinding neighbours. |
