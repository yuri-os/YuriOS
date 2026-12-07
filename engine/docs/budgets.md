# Performance budgets

Measured 2026-11-03 by `npm run scale-test`. Re-run it after any change to rendering or character code. Results are written to `artifacts/m0/scale-report.json`.

## Reference machine

| Part | Value |
| --- | --- |
| GPU | NVIDIA GeForce RTX 5070 Ti, through ANGLE on OpenGL 4.5 |
| CPU | Intel Core i9-7900X, 20 threads, 31 GB RAM |
| OS and browser | Linux 6.8, Playwright Chromium in a visible window |
| Viewport | 1920 × 1080 |
| Conditions | Normal desktop use, with Firefox open |

## Results

Each scene ran for 30 seconds on the VRoid sample models with spring bones active. The display limit is 60 fps. This baseline was taken on 2026-11-03 at the end of M1, with authored clips, foot planting and the shadow cadence in place.

| Scene | Median fps (worst) | p95 frame, median (worst) | Update CPU | Render CPU | Draw calls | Triangles |
| --- | --- | --- | --- | --- | --- | --- |
| 2 bodies, all full | 60 (59) | 16.8 (16.8) ms | 1.5 ms | 3.8 ms | 57 | 87k |
| **9 bodies, tiers on** | **60 (55)** | **16.8 (33.4) ms** | **4.7 ms** | **10.7 ms** | **387** | **581k** |
| 9 bodies, all full | 59 (56) | 16.8 (33.3) ms | 5.1 ms | 10.0 ms | 499 | 748k |
| 9 bodies, no shadows | 60 (56) | 16.8 (33.3) ms | 5.7 ms | 9.3 ms | 250 | 374k |
| 9 bodies, no outlines | 59 (57) | 16.8 (33.4) ms | 5.8 ms | 9.3 ms | 178 | 266k |
| 9 bodies, neither | 60 (57) | 16.8 (33.4) ms | 6.2 ms | 8.5 ms | 178 | 266k |

Read these with care:

- **Draw calls and triangles depend on the frame sampled.** The shadow map updates every second frame, so these counts alternate between two values. The 178 draws in the no-outlines row is a frame without the shadow pass, not a saving from removing outlines. Use a whole-frame profile to compare passes.
- **Update CPU drifted upward across the run.** It rose from 5.1 to 6.2 ms across the last four rows, although those options do not change update work. Treat differences of about 1 ms between rows as noise.
- **The worst p95 of about 33 ms is at least one 2 s sample in each nine-body scene.** These scenes run close to the frame limit, so one missed frame shows up this way. A soak is the better measure of how often it happens.
- **The machine was not idle.** Other browsers were open, as in earlier runs.

Compared with the M0 run, nine bodies with tiers went from 3.6 to 4.7 ms of update CPU and from 12.1 to 10.7 ms of render CPU. Together that is about 15.4 ms of the 16.7 ms frame, compared with 15.7 ms before. Authored clips account for about 0.6 ms of the update rise, as measured below. The rest has not been attributed.

Merging primitives remains the largest single saving: before it, the nine-body scene with tiers needed 1397 draws and ran at 51 fps (38 at worst).

### With environment art

Measured the same way on 2026-11-03, on the farm scenes. They place 85 models from the generated starter props, including 60 crop and soil models drawn as instances.

| Scene | Median fps (worst) | p95 frame, median (worst) | Update CPU | Render CPU | Draw calls | Triangles |
| --- | --- | --- | --- | --- | --- | --- |
| Farm, 3 bodies | 60 (60) | 16.8 (16.8) ms | 2.0 ms | 6.1 ms | 122 | 120k |
| **Farm, 9 bodies** | **59 (56)** | **16.8 (33.4) ms** | **4.3 ms** | **11.6 ms** | **509** | **620k** |

Nine bodies on the farm use about 15.9 ms of the 16.7 ms frame, leaving about 0.8 ms. In the same run, nine bodies without the farm used 14.8 ms, so the props cost about 1 ms. The farm has no props with textures and few triangles, so heavier art will cost more. A real game with nine characters should expect to need a reduction from the list below.

Three bodies on the farm use about 8 ms, which leaves plenty of room.

## Behaviour over time

`npm run soak -- <scene> <bodies> <minutes> [--walk] [--uncapped]` records a time series in visible Chromium and exits 1 if a frame measure grows by more than both 10% and 1 ms between the first and last thirds of the run. `npm run soak:sim` does the same check for the simulation without a browser. Results go to `artifacts/soak/`.

The display cap hides spare capacity, so `--uncapped` is the better measure of headroom. Uncapped runs are noisy: a 2 minute run reported a 36% rise in p95 that a 7 minute repeat did not reproduce, so use at least 5 minutes before trusting a trend.

No decline over time was reproduced on 2026-11-03:

| Run | Length | Frame p50, first to last third | Frame p95, first to last third | Render CPU, first to last third |
| --- | --- | --- | --- | --- |
| 3 bodies, idle | 9 min | 16.7 to 16.7 ms | 16.8 to 17.4 ms | 5.6 to 5.5 ms |
| 3 bodies, walking | 6 min | 16.7 to 16.7 ms | 16.8 to 16.8 ms | 3.8 to 3.9 ms |
| 3 bodies, idle, uncapped | 3 min | 4.1 to 4.5 ms | 7.2 to 7.8 ms | 2.8 to 3.1 ms |
| 9 bodies, tiers on | 6 min | 16.7 to 16.7 ms | 20.9 to 19.7 ms | 12.0 to 12.0 ms |
| 9 bodies, tiers on, uncapped | 7 min | 10.1 to 9.2 ms | 25.0 to 20.6 ms | 7.8 to 7.0 ms |
| Simulation only, 3 bodies | 60 simulated min | Tick p50 stayed near 0.04 ms | Heap showed no upward trend | Not applicable |

Textures, geometries and heap stayed flat in every run. Only Chromium on the reference machine was tested, so a decline specific to another browser or to the user's session remains possible.

The nine-body scene was the fragile one: its main thread was about 95% busy, so small disturbances showed up as FPS dips. Updating the shadow map every second frame, and removing per-frame allocations and repeated frustum work, gave:

| 9 bodies, tiers on | Before | After |
| --- | --- | --- |
| Capped: frame p95, last third | 19.7 ms | 16.8 ms |
| Capped: missed frames per 2 s sample, last third | 3.3 | 0.2 |
| Capped: main thread busy | 95% | 92% |
| Uncapped: frame p50, last third | 9.2 ms | 8.4 ms |

The "after" capped run lasted 3 minutes, against 6 minutes for "before". Reported draw calls now alternate between frames with and without the shadow pass.

### With authored clips

Replacing the procedural walk with mixed clips raised update CPU for nine bodies from about 3.6 ms to about 4.2 ms. A 3.5 minute run after the change held frame p95 at 16.8 ms, with render CPU at 10.6 ms and the main thread 94% busy. Missed frames rose from 0.46 to 1.61 per 2 s sample within that run, which a longer soak should confirm or rule out. A run started straight after the browser test suite was slow for its first minute (p95 35 ms) and then recovered; the repeat from an idle machine did not show this.

## What the profile showed

The limit is one CPU thread running JavaScript, not the GPU and not the scene's geometry. Frame rates in the table are capped at 60 by the display, so CPU time per frame is the better measure of headroom.

A CPU profile (`node tools/profile-view.ts`) found the main thread saturated by Three.js per-draw work. The sample models split hair into up to 60 primitives. Merging primitives that share a parent, skeleton and materials cut draw calls by about 70%, and was the only change that brought nine characters within the frame target.

After merging, with all nine at full detail, a frame spends about 15 ms of CPU (profiling adds some overhead):

| Work | CPU per frame | Notes |
| --- | --- | --- |
| Rendering | 11.5 ms | 512 draws, of which about 255 are the shadow pass |
| Within that: `setProgram` | 6.2 ms | Binding each material's shader state. Every actor has its own copy of about 16 MToon materials, so nearly every draw re-uploads a full set of uniforms |
| Within that: shader re-checks | 1.4 ms | `getProgram` runs about 55 times per frame, and 18 with shadows off. Far from the main cost |
| Character updates | About 3.5 ms | Pose, expressions and spring bones |

Shadows are the next largest cost, doubling a body's draw calls. Outlines cost little.

Reductions not yet attempted, in the order to try them when a scene needs more headroom:

1. Share material objects between actors using the same VRM, so fewer draws re-upload uniforms. Per-actor tints and material expressions need a separate copy.
2. Use a shared shadow proxy, such as a simple capsule, for reduced-tier actors.
3. Merge a VRM's materials into a texture atlas at import, to reduce draws per body.
4. Move rendering to a worker with `OffscreenCanvas`, so it no longer competes with page work.

## An imported city: the high-rise

Measured 2026-11-26 in Chrome, not Playwright, on the reference machine at 1280 × 720: a minute of laps round the duplex of the `highrise` scene in first person, at half past nine at night in clear weather, with the Hong Kong world around it and two characters.

| | Draw calls | Frame rate | Frames of 30 ms or more | Frames of 50 ms or more | Longest frame |
| --- | --- | --- | --- | --- | --- |
| One mesh per chunk and per piece | 1,432 | 43 fps | 39% | 36 | 100 ms |
| Batched | 251 | 58 fps | 3% | 2 | 50 ms |

The GPU needs about 3 ms a frame here, and halving the resolution saved little, so the page's CPU time decides the frame rate. Batching put the city's shells, roads, bridges and water in four draws and the tower's 315 boxes and structure pieces in 24, with two more for their shadows. The page still spends about 15 ms a frame: the moon's shadow and the spot's, about 4 ms each before the tower's shadows were batched, the player's model, about 2.5 ms in its materials, and about 240 ground tiles drawn one by one.

The stalls when something is first drawn were measured before batching, walking the same duplex: a 2048 texture held the view for 80 to 130 ms, and a character first coming into view for over a second. Both are now sent to the GPU while the scene loads.

## Budgets

| Budget | Limit | Basis |
| --- | --- | --- |
| VRM characters on screen | 9 on the reference machine | Measured above |
| Characters at full detail | 4 | The fixture's natural tier mix; all nine at full detail misses the frame target |
| Draw calls per frame | 450 for characters | Measured above; leaves little room, see below. The nine-body farm reached 509 in total, including props. The high-rise, city included, draws 251 |
| Tick work | p95 under 8 ms | Measured 1.1 ms |
| Body load | About 4.1 to 4.4 s for nine bodies | Measured; parsing blocks the main thread |

## Limits of these numbers

- **No headroom is reserved for the world.** Nine bodies on the farm already use about 15.9 ms of the 16.7 ms available. A larger village or textured art will need more reduction, and the farm's props are simple stand-ins, so re-measure when real art arrives.
- **The CPU limits this, not the GPU.** A faster graphics card will not help, and a slower CPU will miss the target with this same scene.
- **One machine only.** There is no low-preset measurement yet.
- **The distant tier was not exercised.** All nine fixture characters stayed within its thresholds, and visual popping between tiers has not been reviewed.
- **Loading hitches are not fixed.** VRM parsing runs on the main thread. This is acceptable at scene load but not for streaming characters into a running world, which H2 will need.
