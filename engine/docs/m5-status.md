# M5 status

M5 is complete: the world editor and local generation, as planned in SPEC sections 8 and 13. Structures, the material library, the generation providers, placement, the editor panel and the character page are built and tested. A generated texture and a generated bed went through the providers into the house as an agent on 2026-11-04, and on 2026-11-05 you ran the acceptance in the panel from the empty `plot` scene with no major problems. The choices and limits it leaves are below.

## Done

| Part | State |
| --- | --- |
| Structures as scene data | Walls with doors and windows, floors and ceilings, in `scene.structures`. `packages/structures` derives their collider boxes and mesh data, and the runtime adds the boxes to physics and navigation |
| Material library | `materials` in `project.json`: a colour, an optional image texture, its tile size in metres and a roughness. Five starter textures come from `tools/make-starter-textures.ts`: plaster, wooden floor, brick, tiles and wallpaper |
| Drawing | Textures tile by world size. Walls fade when they hide the actor in life-sim, and ceilings are hidden from the life-sim camera. Walls can be picked |
| Building steps | `room`, `wall`, `opening`, `floor`, `ceiling`, `paint`, `place`, `move`, `material` and `remove`, planned by `planBuild` in `packages/structures` and applied by the project editor as one transaction. The editor panel sends them as `project.edit` with `build`, and agents as `world.build` |
| Placement | `place` scales a model so its longest side, or its height, is the size asked for, stands its lowest point on the floor, centres its footprint on the point and gives it a box collider, turned with it. The model's file is not rewritten |
| ComfyUI provider | `comfyui` makes `texture` and `image` jobs with Qwen-Image and the 8-step Lightning LoRA. Textures are made tileable by blending each edge with the picture's middle, then shrunk to 512 px. Progress comes over ComfyUI's socket, a cancel deletes and interrupts the prompt, and the PNG is written again without ComfyUI's stored graph |
| Hunyuan3D-2 provider | `hunyuan3d` makes `prop` jobs from a reference picture in the project, or from a prompt, drawing the picture with ComfyUI first. It asks ComfyUI to free the GPU, refuses to start with less than 15 GB of system memory free, runs `tools/generators/hunyuan3d-worker.py` as a child process, follows its stages, and stops its whole process group on cancel. Its exporter leaves the material's metalness out, which glTF reads as fully metallic and draws nearly black, so the provider states it as 0. The asset records the model's licence. Jobs get 45 minutes unless the request says otherwise |
| Service settings | `.yuri3d/services.json` says where ComfyUI and the Hunyuan3D-2 environment are on this machine, and is not committed. A provider whose service is not set up, not running or missing a model fails with `GENERATOR_UNAVAILABLE` and a message saying what to do |
| Editor panel | Build (F3) in the preview, in the life-sim camera: Select, Room, Wall, Door, Window, Floor, Paint, Furnish and Generate, with undo and redo, the last change's diff and the generation jobs with progress and cancel. Generate places the model at the point clicked once its job succeeds, and adds a texture to the material library. A model or texture a job makes is offered in the panel as soon as it is registered, without restarting the world. While it is open, every wall between the camera and the point it orbits fades, so rooms can be seen into from above. A packaged game leaves the panel out |
| Packaging | A packaged game keeps only the materials its scene uses, and their textures |
| House scene | `npm run preview -- --scene house`: brick outside, plaster and wallpaper inside, two rooms with a door between, four windows, a wooden and a tiled floor, and a ceiling |
| Empty starter scene | `npm run preview -- --scene plot`: a plot of grass and the player, with nothing built, for building from nothing |
| Rooms with no way in | A change that leaves a floor where the player cannot walk onto it from where the scene starts them, such as a model against a door or a room with no door yet, is still made, and the panel and `world.build` say so in `warnings`. Only floors that were reachable before the change are named |
| Indoor lights | Each ceiling lights the room under it with one to four soft lights on a 3 m grid, without shadows, at most eight in a scene. `"light": false` on a ceiling turns them off, and `{ "intensity", "color" }` changes them |
| Characters | Characters (F4) in the preview: pick a character, take its own garments and hair off, and put on garments from the project's other character models, fitted to its skeleton. Each change saves the actor's `avatar` outfit in the scene file, with undo, and the world shows it at once. Agents use `character.parts` and `character.outfit`. A packaged game keeps the models its characters borrow from, and leaves the page out |

Tests:

- `packages/structures` checks the geometry, the building steps and placement.
- `packages/asset-pipeline` checks PNG reading and writing, and that a tiled picture's edges meet.
- `tests/integration/m5.test.ts` walks into the house and into a shed built by steps, checks the diff is only additions, undoes it to the byte, and checks the panel and an agent make identical files.
- `tests/integration/m5-generation.test.ts` runs both providers against a fake ComfyUI server and a fake worker: success, unavailable, a missing model, a failed run, short memory, references and cancelling.
- `tests/e2e/m5.spec.ts` captures the house in all three cameras, and drives the editor panel with the pointer: a room, a door, paint, a placed model, undo, walking in, and a texture request with ComfyUI stopped.
- `tests/integration/m5.test.ts` also checks the warning for a blocked bedroom door and a new room without one, and builds on the empty plot.
- `tests/integration/outfit.test.ts` loads characters in Node with parts taken off and borrowed, checks that borrowed shoes and a top sit on the wearer's feet and chest and move with its legs, and that their textures are let go.
- `tests/integration/characters.test.ts` dresses a character through the bridge and through the page's edit, checks they write the same file, that undo restores it to the byte, and that unknown parts and the body are refused.
- `tests/e2e/characters.spec.ts` drives the character page with the pointer: a top off, a borrowed top and tail on, undo, and the world wearing the result.

Choices made along the way:

- **Walls follow the grid axes.** Physics and navigation use axis-aligned boxes, so a diagonal wall would need rotated colliders first.
- **Floors and ceilings are drawn, not collided.** A building has one storey on the ground for now.
- **Wall ends reach half their thickness past their points,** so two walls meeting at a corner close it. Where they overlap, faces of two materials can meet in the corner.
- **A model is made in two jobs in the panel:** a picture first, which takes seconds once ComfyUI is warm and can be made again, then the model from the chosen picture, which takes minutes. An agent can ask for both in one job by giving `hunyuan3d` a prompt.
- **Tiling blends, so detail near a texture's edges can look doubled.** A second, low-strength pass in ComfyUI over the blended seams would hide it.
- **A borrowed part follows the wearer's bones, shifted by how far each bone sits from the other model's.** VRoid models fit each other closely. A garment made for a much bigger or smaller body stretches or floats, and its spring bones, such as a skirt's, are held still. Where a borrowed garment would sit inside the wearer's skin it is pushed out, by at most 10 cm, and the skin it covers is not drawn, as under a model's own clothes. Taking a garment off shows the body as its model made it, which on VRoid exports can have gaps where it was always covered.
- **Room lights cast no shadows,** because each one would cost a shadow map. They reach a metre past their room, so ground just outside a wall can catch a little of their light.

## Acceptance run through the providers

On 2026-11-04, on a copy of the fixture, as an agent on the bridge (`asset.generate`, `asset.status`, `world.build`, `game.act`), with ComfyUI 0.43.0 running and 20.8 GB of memory free before the 3D stage:

| Step | Time | Result |
| --- | --- | --- |
| `texture.sage-plaster` by `comfyui`, then `material` and `paint` on two living room walls | 5.1 min, of which about 4.5 loading models | A 512 px tiling texture. One change to `project.json` and the scene |
| `reference.double-bed` by `comfyui` | 2.7 min, mostly loading the text model again | A product shot on white |
| `prop.double-bed` by `hunyuan3d` from that reference | 9.1 min | 19,000 triangles, one material and texture, 1.65 × 0.84 × 1.99 m, with the Hunyuan3D-2 licence on its source |
| `place` at 2.1 m long in the bedroom, then `move` to its south side, turned to face the door | instant | Its lowest point on the floor, a collider from its bounds, a diff of a few lines |

The player then walked in through the front door and the bedroom door, and walking straight at the bed stopped at its collider. `artifacts/m5/acceptance-*.png` hold the pictures. Two problems found on the way were fixed: the bed was drawn nearly black (the metalness above), and the editor's fading hid furniture as well as walls.

The bed's first spot was 0.6 m from the bedroom door, which left no path into the bedroom; the engine reported `NO_PATH`. Nothing yet warns when a placement cuts a room off.

## Generation, proven by hand

On 2026-11-04, before the providers existed, a bed went from a prompt to a textured model by hand:

| Stage | Tool | Time | Result |
| --- | --- | --- | --- |
| Prompt to reference image | ComfyUI 0.43.0 with Qwen-Image (GGUF Q4_K_M) and the 8-step Lightning LoRA, 1024 × 1024 | 5.6 min, mostly loading the model the first time | A clean product shot on white |
| Image to textured model | Hunyuan3D-2 shape and paint, through `tools/generators/hunyuan3d-worker.py` | 9 min | 20,000 triangles, one 2.6 MB GLB with its texture, 1.58 × 0.85 × 1.99 m |

What this costs:

- **Memory:** the 3D stage peaked at 16.7 GB of system memory and needs most of the 16 GB GPU, so ComfyUI must free its models first. ComfyUI itself held 4.7 GB after unloading. Run them one at a time, with other large programs closed.
- **ComfyUI start-up:** about six minutes from the NTFS drive, so it runs as a long-lived service, not per job.
- **Licence:** Hunyuan3D-2 is under the Tencent Hunyuan 3D 2.0 Community License, which does not apply in the EU, the UK or South Korea. Qwen-Image is Apache-2.0.

## ComfyUI between jobs

On 2026-11-04, with 26 GB of memory available, ComfyUI kept its models loaded between jobs. The first picture after starting took 5.8 minutes, nearly all of it loading. After that, a 512 px picture took 24 s, and a texture or reference picture at 1024 px took 42 to 53 s, through the providers, with no model read from disk again. The two-minute reload during the acceptance run above most likely came from ComfyUI's cache, which drops models from earlier prompts when free memory falls below about a tenth of the machine's, as it can with a large browser open. Its log from that run was not kept, so this is not proven. Close large programs before generating, or start ComfyUI with `--cache-ram 2` to let it keep them until only 2 GB is free.

## Acceptance run in the panel

On 2026-11-05 you built a house in the panel from the empty `plot` scene, generated a marble floor texture and a couch through ComfyUI and Hunyuan3D-2, placed them, walked in first person and used undo, with no major problems. One problem found on the way was fixed: a generated model did not appear in Furnish until the next edit, because the running world kept the asset list it started with. The house itself was not committed, so `plot` stays empty.
