# Yuri3DEngine

An AI-first local game engine with VRM characters and a simulation that runs with or without a browser. [SPEC.md](SPEC.md) is the plan. M0 to M5 are complete, and each milestone's status document lists what it leaves open: [M1](docs/m1-status.md), [M2](docs/m2-status.md), [M3](docs/m3-status.md), [M4](docs/m4-status.md) and [M5](docs/m5-status.md). M6, the first stable toolkit, is built and awaiting review: see [docs/m6-status.md](docs/m6-status.md). H1, the engine in YuriOS, is on hold and still planned. [docs/budgets.md](docs/budgets.md) records the measurements.

Since M6 the engine draws scenes on more than a flat floor: rooms built from data, real places imported from OpenFreeMap, and a 34-storey tower on the Hong Kong waterfront that puts both together. [Running the high-rise](#running-the-hong-kong-high-rise) shows how to walk round it, and [docs/worlds.md](docs/worlds.md) how it is made.

## Getting started

You need:

- Node.js 22.18 or newer. It runs the TypeScript directly, with no build step.
- A browser with WebGL 2. Chrome on Linux with an NVIDIA GPU is what has been measured.

```sh
npm ci
npm run preview
```

Open the URL it prints. Move with WASD or the arrow keys, and hold Shift to run. The world starts ticking when the server starts and keeps running when you close the page. Stop the server with Ctrl+C.

The URL carries a token, and the server listens on loopback only. It also prints a second token for the [agent bridge](#agent-bridge) and the address of the [character studio](docs/characters.md).

`npm run check` runs the typecheck, the architecture rules, all the tests and the production build. It should pass on a fresh clone.

## Running the Hong Kong high-rise

```sh
npm run preview -- --scene highrise
```

You start in a duplex on the 30th floor, by a two-storey window onto Victoria Harbour, at half past nine at night. The page loads all of Hong Kong's 1,579 chunk files (18 MB) before it draws the city, and builds their meshes in a worker. The frame rate is uneven until that is done, which took up to about half a minute in the measurements on the reference machine.

**Controls.** The scene opens in the follow camera. Click the view to take the mouse, then move it to look. Escape gives the mouse back.

| Key | Does |
| --- | --- |
| WASD or the arrows, Shift | Walk, run |
| V | The next camera: follow, first person, life-sim |
| E, R | Use what you are looking at, with its first or second verb. In life-sim, click it instead |
| Tab | Take control of the next person in the scene |
| T, Y | Move the clock on an hour; change the weather |
| F5, F9 | Save, load |
| F2, F3, F4, F6, F7 | Inspector, world editor, character page, asset library, character studio |

**A walk round.** In the duplex, the stairs by the east wall go up to the bedroom on the mezzanine, where the other character waits. The front door, in the north wall downstairs, opens onto the floor-30 corridor. At its west end are the stairwell, which runs from the lobby to the roof, and the lift:

1. Look at the pink button beside the lift doors and press E to call the car. The doors open when it arrives.
2. Step in, look at the cyan panel and press E or R. Each panel offers the two other stops, in the order G, 30, R: on floor 30, E goes down to G and R up to the roof.
3. The doors close, the trip takes a few seconds, and they open at the other stop.

The lobby on G has doors north to the forecourt and the street, and south to the harbour promenade. The roof has a hologram facing the harbour.

**Options.** `&quality=low` or `medium` on the page's URL draws less grass and fewer whole buildings and trees, for a slower GPU. `--port`, `--seed` and `--paused` work as for any scene, and are listed under [Scenes and scenarios](#scenes-and-scenarios).

**From the agent bridge.** The same walk can be driven over HTTP. These use the bridge token the preview printed:

```sh
curl -X POST -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8770/v1/game.act \
  -d '{"type":"Interact","actor":"player","target":"lift-call-30","verb":"call"}'
curl -X POST -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8770/v1/game.act \
  -d '{"type":"Interact","actor":"player","target":"lift-panel-30","verb":"go to G"}'
curl -X POST -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8770/v1/game.act \
  -d '{"type":"SetTime","time":6}'
```

An `Interact` is queued, so a `Move` sent straight after it cancels it. `game.observe` returns the player's position and recent events, among them `lift.arrived`.

**Tests.** `npx vitest run tests/integration/highrise.test.ts` walks the scene headless: both staircases, out of the front door, the lift down to the lobby and up to the roof, and out of the street doors.

**Making it again.** The scene file is written by a script, so change `tools/make-highrise.ts`, not `scenes/highrise.scene.json`, which the script overwrites:

```sh
node tools/make-highrise.ts examples/m0-fixture             # the scene, its materials and the kowloon-night profile
node tools/make-textures.ts examples/m0-fixture --set highrise   # textures, through ComfyUI
node tools/make-props.ts examples/m0-fixture --set highrise      # furniture, through ComfyUI and Hunyuan3D-2
```

The textures and furniture are already in the repository. Making them again needs the [local generators](#local-generators). `--leave-out-missing` on `make-highrise` writes the scene without the furniture not made yet. The Hong Kong world was imported with:

```sh
npm run yuri3d -- map examples/m0-fixture --id hong-kong --lat 22.2875 --lon 114.165 --radius 2500 --name "Hong Kong, Victoria Harbour"
```

The world is plain JSON and binary files in `examples/m0-fixture/worlds/hong-kong`. [docs/worlds.md](docs/worlds.md#a-high-rise) describes the tower, its lift and what limits its frame rate.

The apartment (`--scene apartment`) is the high-rise's smaller sibling: one room over a painted city, with the same kind of generated furniture, made by `node tools/make-apartment.ts examples/m0-fixture`.

To start a game of your own from a template:

```sh
npm run yuri3d -- templates
npm run yuri3d -- new cozy ../my-room
npm run yuri3d -- play ../my-room
```

`npm run yuri3d -- help` lists the commands: `templates`, `new`, `validate`, `play`, `scenario`, `build`, `world`, `profile`, `import`, `map` and `character`. Each takes the project folder. A project from a template gets only the starter assets its scenes use, with their credits. The templates are `anime-life-sim`, `survival-horror`, `dating-sim` and `cozy`.

| Document | Covers |
| --- | --- |
| [docs/cli.md](docs/cli.md) | Every command, dry runs, backups, building a game, profiling and the regression run |
| [docs/project-format.md](docs/project-format.md) | The files of a project, their versions, scenarios and saves |
| [docs/agent-api.md](docs/agent-api.md) | The agent bridge: requests, errors and every operation |
| [docs/worlds.md](docs/worlds.md) | Imported worlds from OpenFreeMap: terrain, roads, buildings you can enter, water, trees, grass, sky, time and weather, and how they are drawn. Rooms and apartments from data: generated furniture, glowing materials, lights and bloom. The Hong Kong high-rise: upper floors, stairs and a lift |
| [docs/budgets.md](docs/budgets.md) | Performance measurements and budgets, for characters and for the high-rise |
| [docs/characters.md](docs/characters.md) | Characters and the character studio: look, physics, outfit, custom animations, versions, clones, and the companion commands a host such as YuriOS sends |
| [docs/yuri-character.md](docs/yuri-character.md) | How the character Yuri was built and imported, and how to improve her or make another |
| [docs/companion-spec.md](docs/companion-spec.md) | How the AI Companion Animation Specification is met |
| [docs/known-limits.md](docs/known-limits.md) | What the engine does not do yet |

| Command | What it does |
| --- | --- |
| `npm run preview -- --scene village` | Previews another scene. [Scenes and scenarios](#scenes-and-scenarios) lists them |
| `&profile=atmospheric-horror` on the preview URL | Previews another art profile in that view: `anime-life-sim`, `atmospheric-horror`, `cozy-painted` or `neon-night` |
| `&quality=medium` on the preview URL | Draws an imported world with less grass and fewer whole buildings and trees: `low`, `medium` or `high`, the default |
| `npm run cook:map -- examples/m0-fixture new-york` | Prepares all render regions before visitors arrive. The host reuses them from the project’s `.yuri3d/render-v1/` directory and cooks missing or changed regions on demand. A project using shared map assets can pass `--library <shared-project-dir>`. |
| `npm run yuri3d -- map examples/m0-fixture --id <id> --lat <lat> --lon <lon> --radius <m> --scene <name>` | Imports a square of the real world once, with a scene that stands on it. See [docs/worlds.md](docs/worlds.md) |
| `node tools/make-textures.ts examples/m0-fixture --set world` | Generates the world's textures through ComfyUI. `--set apartment` makes the apartment's, and `--set highrise` the high-rise's |
| `node tools/make-props.ts examples/m0-fixture --set apartment` | Generates the apartment's furniture: a picture of each piece through ComfyUI, then a model from it through Hunyuan3D-2. `--pictures` or `--models` runs one step. `--set highrise` makes the high-rise's |
| `node tools/make-apartment.ts examples/m0-fixture` | Writes the apartment scene, placing the generated furniture in the room |
| `node tools/make-cottage.ts examples/m0-fixture` | Writes the lakeside cottage: its world, its roof, and the scene with its furniture. Its textures and furniture come from `make-textures.ts --set cottage` and `make-props.ts --set cottage`. See [docs/worlds.md](docs/worlds.md#a-lakeside-cottage) |
| `node tools/make-highrise.ts examples/m0-fixture` | Writes the high-rise scene: a tower on the Hong Kong waterfront with a duplex on floors 30 and 31, stairs and a lift. See [docs/worlds.md](docs/worlds.md#a-high-rise) |
| F2 or Inspect in the preview | Opens the inspector, described in [docs/m2-status.md](docs/m2-status.md) |
| F3 or Build in the preview | Opens the world editor: build rooms and walls, cut doors and windows, paint, furnish, and generate models and textures. It edits the project's files, with undo |
| F4 or Characters in the preview | Opens the character page: take clothes and other parts off a character, and put on parts of other characters' models. It saves to the scene file, with undo |
| F7 or Studio in the preview | Opens the [character studio](docs/characters.md) in a new tab: one character on a stage, with its look, physics, outfit, custom animations, versions and the companion layer (states, emotions, gestures, lip sync) |
| F6 or Assets in the preview | Opens the asset library: every model, character, clip, texture and picture in categories, with search. Import files by dropping them on it, name and file assets, place a model, and delete what nothing uses, with restore |
| `npm run world -- --project examples/m0-fixture` | Runs a world headless, with no development tools |
| `npm run yuri3d -- character examples/m0-fixture list` | Lists the project's characters. `new`, `clone`, `version`, `restore-version`, `model`, `delete` and `undelete` change them |
| `npm run yuri3d -- validate examples/m0-fixture` | Checks every scene, asset file, character and scenario of a project, and lists all the problems |
| `npm run check` | Typecheck, architecture rules, unit and integration tests, production build |
| `npm run regress` | All of `check`, then a fresh project from every template made, validated, played and built, then the browser tests. `-- --no-browser` skips those |
| `npm run test:e2e` | Browser tests. Set `YURI3D_HEADED=1` to use a visible window and the real GPU |
| `npm run scale-test` | Measures one player and eight NPCs. Set `YURI3D_HEADED=1` for meaningful numbers |
| `npm run assets:import -- examples/m0-fixture` | Validates assets, then regenerates the manifest and import report |
| `npm run assets:props` | Regenerates the starter props |
| `npm run scenario -- examples/m0-fixture village-day-loop` | Plays a scenario headless and keeps its report and replay |
| `npm run build:game -- examples/m0-fixture village` | Packages a scene to run offline, with no development tools |

## Scenes and scenarios

`npm run preview` opens the project's entry scene, `main`. Add `-- --scene <name>` for any scene below. Other options:

- `--project <dir>` previews another project folder.
- `--port <n>` serves on another port (the default is 8770).
- `--seed <n>` fixes the random seed.
- `--paused` starts the world stopped.

| Scene | What it is | How to play |
| --- | --- | --- |
| `main` | Two characters on a floor | WASD or the arrows to move, Shift to run |
| `vrm1` | One VRM 1.0 character | As `main` |
| `trio` | Three characters | As `main` |
| `scale` | The player and eight others, for measuring | As `main` |
| `m1` | The cameras and interaction: a person to talk to, a lever and a sealed chest | V switches between life-sim and first person. In life-sim, click to walk or use. In first person, click or press E. F5 and F9 save and load. All the controls are in [docs/m1-status.md](docs/m1-status.md) |
| `farm` | A farm with a house, a well, trees, rocks and a fenced field. Nothing in it can be used | As `m1` |
| `farm-crowd` | The farm with nine characters, for measuring | As `m1` |
| `village` | The playable farm day | Click soil to plant and water it. Click a person to talk or give a gift. Use the stall and the bed. The number keys choose what is in your hand. In first person, E and R are the first and second action on what you are looking at |
| `horror-room` | Survival horror: a key, a locked door, an enemy, ammunition and a checkpoint | WASD to walk. E uses what is in front of you. V cycles the cameras, including the fixed ones |
| `cozy-room` | Decorating a room, and brewing tea | Pick a furnishing in the panel and click the floor to place it. Undo, redo and turn are in the same panel. Use the pot of tea, and press Space to stop the marker |
| `dating-route` | A conversation with choices and two endings | Click or press Space to read on, and click a choice. F5 and F9 save and load |
| `house` | A brick house with two rooms, built from walls, doors, windows, floors and a ceiling | Walk in through the front door. F3 opens the world editor on it |
| `plot` | An empty plot of grass, to build on from nothing | F3 opens the world editor |
| `apartment` | A neon-lit apartment over a city at night, built from data, with furniture generated by Hunyuan3D-2 and a hallway | Start in the hallway and walk in through the door. V cycles the cameras |
| `highrise` | A 34-storey tower on the Hong Kong waterfront at night, in an imported world: a duplex on floors 30 and 31 looking across Victoria Harbour, a lobby, a stairwell and a lift | Start in the duplex. The front door leads to the corridor, the stairwell and the lift: E on its call button, then E or R on the panel inside. See [Running the high-rise](#running-the-hong-kong-high-rise) |
| `cottage` | A log cabin in a woodland clearing above a lake, on a small world made in code: porch, kitchen garden, fire pit and jetty outside; stove, sofa, bed, desk, kitchen and dining table inside, with furniture generated by TRELLIS. | Start on the path, walk up the porch steps and in at the front door. V cycles the cameras, T moves the clock on and Y changes the weather |
| `skyreach` | An open pavilion on a highland terrace, looking over a lake at a great broken ring among rock spires, on a world made in code. The home YuriOS offers first | Start on the grass before the terrace. The trail to the left goes down to the shore. V cycles the cameras, T moves the clock on and Y changes the weather |
| `hallstatt` | A square kilometre of Hallstatt imported from OpenFreeMap: terrain, lake, roads, 241 buildings you can enter, trees and grass, with the clock and weather running | T moves the clock on an hour and Y changes the weather. Add `&quality=low` on a slower GPU |

The fixture has four scenarios. Each one plays a scene through scripted steps and checks the results:

- `village-day-loop`
- `horror-room`
- `cozy-room`
- `dating-route`

To run one without a browser:

```sh
npm run scenario -- examples/m0-fixture horror-room
```

It prints whether the scenario passed and whether its replay matched. Its report is written to `artifacts/scenarios/<id>.json`. To watch a scenario play instead, start the preview on its scene and open the page. Then POST `{"scenario":"horror-room"}` to `scenario.run` on the [agent bridge](#agent-bridge). Its report and pictures are saved to `artifacts/captures/`.

## Agent bridge

`npm run preview` prints a bridge token. Every operation is a POST to `/v1/<operation>` on loopback with `Authorization: Bearer <token>`. Start with `project.capabilities`, which lists them all.

```sh
curl -X POST -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8770/v1/game.act \
  -d '{"type":"MoveTo","actor":"player","x":2,"z":1}'
curl -X POST -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8770/v1/game.capture
```

`world.build` takes the same building steps as the world editor, such as `{"build":[{"op":"room","min":[0,0],"max":[4,3],"outside":"brick","inside":"plaster"}]}`. A step that leaves a room with no way in still applies, and its result has `warnings`.

`character.parts` with `{"actor":"player"}` lists what a character wears and what it could borrow from the other character models. `character.outfit` changes it, as the character page does: `{"actor":"player","hide":["F00_002_01_Tops_01_CLOTH"],"wear":[{"asset":"vrm.avatar-sample-d","part":"Accessory_FoxTail_01_CLOTH (Instance)"}]}`.

`game.capture` needs a page open on the world, because a headless world has nothing rendered to capture. It returns `NO_VIEW` otherwise.

## Local generators

Generation runs on local services, which the world editor and `asset.generate` use. Say where they are on your machine in `.yuri3d/services.json`, which is not committed:

```json
{
  "comfyui": { "url": "http://127.0.0.1:8188" },
  "hunyuan3d": { "worker": "tools/generators/hunyuan3d-worker.py", "setup": "/path/to/activate-hunyuan3d.sh" }
}
```

ComfyUI needs the Qwen-Image GGUF model and its loader node, the Qwen text encoder and VAE, and the 8-step Lightning LoRA, named in [packages/adapters/generator-comfyui](packages/adapters/generator-comfyui/src/index.ts). Hunyuan3D-2 needs about 16 GB of free system memory and most of a 16 GB GPU. A request to a service that is not running fails with `GENERATOR_UNAVAILABLE` and says what to do.

## Licence

The engine is licensed under [Apache-2.0](LICENSE). Most assets under `examples/*/assets` are third-party works under their own terms, listed in [CREDITS.md](examples/m0-fixture/assets/CREDITS.md). The engine reports a VRM's licence metadata but does not enforce it, so a project's authors are responsible for the content they use.

## Layout

| Path | Contents |
| --- | --- |
| `packages/schema`, `packages/core` | Data formats and the simulation. No browser or rendering code |
| `packages/world`, `packages/world-import` | Imported worlds: terrain, buildings, roads, trees, sky and streaming, with no browser code; and the importer from OpenFreeMap and Terrain Tiles |
| `packages/structures` | Walls, openings, floors, ceilings and stairs as data, turned into meshes, colliders and navigation, and the building steps the editor sends |
| `packages/camera` | The camera rigs: life-sim, follow, first person and fixed zones |
| `packages/authoring` | Editing project files as transactions, with validation and backups, for the editor, the CLI and the bridge |
| `packages/gameplay/*` | Gameplay packs: movement, interaction, time and weather, lifts, inventory, farming, quests, dialogue, horror, building, dating and activities |
| `packages/adapters/*` | Rapier physics, the Three.js stage and world renderer, VRM bodies, keyboard input, the navigation grid, and the ComfyUI, Hunyuan3D-2 and procedural generators |
| `packages/adapters/companion` | The companion performance layer: procedural walk, gestures, face, lip sync, states and reactions, wardrobe, skin look and custom animations for one VRM |
| `packages/runtime` | `WorldHost`, which runs one world with or without views |
| `packages/world-host` | Serves a world to views over WebSocket |
| `packages/agent-bridge` | Development-only control API |
| `packages/asset-pipeline`, `tools/` | Asset validation and the import, scale-test, profile and architecture tools |
| `tools/make-*.ts`, `tools/furnish.ts` | The scripts that write the apartment and the high-rise, and generate their textures and furniture |
| `apps/preview` | The browser view, and the character studio (`studio.html`) |
| `templates/*` | Starting points for new projects, made with `npm run yuri3d -- new` |
| `examples/m0-fixture` | Test project and the starter asset kit, with asset terms in `assets/CREDITS.md`. Its imported worlds, Hallstatt and Hong Kong, are in `worlds/` |
