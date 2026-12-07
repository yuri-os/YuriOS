# Known limits

What the engine does not do yet, or does only in part, as of M6. Each milestone's status document has the detail: [M1](m1-status.md), [M2](m2-status.md), [M3](m3-status.md), [M4](m4-status.md), [M5](m5-status.md) and [M6](m6-status.md).

## Projects and files

- **No upgrades between format versions.** Every format is at version 1. A file from a newer engine is refused and left alone. Upgrading older files will come after the first stable release, when there is a released version to upgrade from.
- **The starter kit is the test fixture's assets.** A project from a template copies its assets from `examples/m0-fixture/assets`. A new life-sim project is 49 MB, mostly character models. `CREDITS.md` is copied whole, so it names files a small project may not have.
- **Editor undo lasts while the server runs.** After that, `.yuri3d/backups` and source control are the way back. Writing several files is not atomic if the machine stops partway.
- **The editor changes only the running scene, its content and `project.json`.** Other scenes need a restart on them. The asset manifest belongs to the importer.
- **A build plays one scene.** A game with several scenes cannot be packaged yet.

## Performance

- **Running out of room in a world's batch stalls a frame.** A city's shells, roads, bridges and water are each one batch. A chunk let go leaves a hidden slot for the next one that fits; when none fits and the batch is full, it is packed or grown, and much of it is sent to the GPU again. This happens while a world loads and, rarely, after a long way travelled.
- **The life-sim camera draws a scene's boxes and structure pieces one by one,** each with a material of its own, so it can fade the ones in its way. The high-rise has 315 of them. The other cameras fade nothing and draw them in 24 batches, and cast their shadows from two more.
- **Nine VRM characters on the reference machine,** CPU-bound, with about 1 ms to spare at 60 fps. See [budgets.md](budgets.md). There is no low preset, and one machine has been measured.
- **Loading a character blocks the page** for about half a second each. This is fine at scene load, but not for characters arriving in a running world.
- **All game packs' code is in every bundle,** though a pack a game does not use is not built.

## Characters

- **Clips come from a generic rig.** Clothing can clip while running. Running feet slide. There is no turn-in-place clip, and the interact clip is whole-body.
- **Borrowed garments keep their own shape.** They follow the wearer's bones, shifted, and are pushed out of the skin by at most 10 cm. A garment from a much bigger or smaller body stretches or floats, and its spring bones are held still.
- **Taking a garment off shows the body as its model made it.** On VRoid exports this can leave gaps where it was always covered.
- **The companion layer runs in the character studio only.** In a world scene a character gets its model, skin look, spring settings and removed outfit pieces. Its states, emotions, gestures, lip sync, reactions and custom animations are not played there yet; the engine's clip-driven body animates it.
- **The lights, glow and grading of a character's look are the studio's.** A world scene is lit by its art profile, so only the skin settings carry over.
- **Custom animations rotate bones.** They do not move the hips through space, plant feet or use inverse kinematics, and there is no curve editor: keys are eased or linear.
- **One studio page shows one character.** Companion commands go to every open studio page, or to the one whose character is named.
- **Face maps for models that are not VRoid are written by hand.** Seed-san's is a first guess that nobody has looked at.
- **Yuri's skin shows through her clothes in some gesture poses.** The studio's "hide skin under clothing" option is the remedy.

## Worlds and games

- **Walls and stairs built from data follow the grid axes.** Floors and ceilings in `structures` are drawn, not collided, so an upper floor is a box. Windows are open holes, so glass that stops people is an invisible box.
- **Only a spot light casts shadows.** Ceiling bulbs and placed bulbs do not, and there are no area lights. A scene without an `environment` keeps the light of its art profile, so its midnight looks like noon.
- **The world editor does not edit lights**, or the glow and metalness of materials. They are edited in the files or through `project.edit`.
- **Bloom tone maps characters too**, whatever the art profile's `characters.toneMapped` says.
- **Navigation is one level.** `MoveTo` does not plan up stairs or into a lift, so people on upper floors are steered or stand still. Actors are obstacles only after getting stuck, and props cannot move.
- **A lift's car does not move.** The doors close, the trip takes its time, and the riders are put down at the other stop. There is a car at every stop, so someone looking in from another floor sees an empty car.
- **There is no sound.**
- **The art is stand-in in places:** box furniture in the starter scenes, flat story portraits, doors that vanish, and enemies with no death animation. The apartment's and high-rise's furniture is generated with Microsoft TRELLIS (MIT), supplemented by Kenney CC0 starter furniture.
- **Restoring a horror checkpoint also rewinds quests.**

## Imported worlds

- **The ground covers the imported square only.** From inside it, its edge can be seen, with nothing beyond.
- **Some front doors cannot be reached on foot.** In steep Hallstatt, about a third of the doors stand above or below the street in front of them.
- **Buildings whose footprints overlap in OpenStreetMap overlap in the world.**
- **Heights outside Europe and the United States are approximate.** SRTM measured roofs, and the importer's corrections leave streets in dense blocks a few metres off, and can lower a small hill among tall buildings.
- **Paths are planned on the ground floor only.** A player can climb the stairs, but `MoveTo` will not plan a route up them.
- **Rooms in imported buildings are empty**, and unlit inside at night, though their windows glow from outside.
- **Water has a floor about a metre down**, so people wade rather than swim. Nothing moves in a world but the scene's own actors: there is no traffic.
- **A world needs WebGL 2 and workers.** Without workers, meshes are built on the page's thread, which stalls it.
- **A page loads all of a world's files before drawing it.** Central Vienna at a 2.5 km radius is 1,598 chunk files and 20 MB, and is ready in about 7 seconds on a desktop. The simulation streams only what is near its actors, but the page does not, so worlds much larger than that load slowly and need more of the page's memory.
- **In a dense city, only the nearest buildings are drawn whole:** 64 at high quality. Further ones keep their shells, so someone walking into one of those passes through a painted door.

## Generation

- **One GPU job at a time.** The 3D stage needs about 16 GB of system memory and most of a 16 GB GPU.
- **ComfyUI takes about six minutes to start** from a slow disk.
- **Microsoft TRELLIS (MIT License)** requires a CUDA GPU (~10+ GB free RAM/VRAM) and a local Python environment. Each generated asset records the licence it was made under.
- **Tiled textures can show doubled detail near their edges.**

## Testing

- **One browser and GPU.** Visual results are checked by people from captures, not by pixel comparison.
- **Escape and real mouse turning under pointer capture are not driven automatically.**
- **The character studio has not been checked in a browser by its tests yet.** `tests/e2e/studio.spec.ts` is written and is part of `npm run test:e2e`; the integration test covers everything that needs no rendering.
- **CI uses fake generators.** The real ones are checked by hand. See [M5](m5-status.md).

## Hosted worlds

- **H1, the engine as YuriOS's stage, is on hold, and still planned.** The companion command contract and relay are in place for it ([characters.md](characters.md#what-yurios-will-connect-to)); no YuriOS connector, language model or speech engine is. The engine keeps the guardrails in SPEC section 10 so it can resume.
