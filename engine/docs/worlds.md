# Worlds and rooms

A scene stands on one of three things:

- **A flat ground** of static boxes. This is the default.
- **Rooms built from data:** walls with doors and windows, floors, ceilings, boxes painted from the project's material library, and lights. The example is the apartment (`npm run preview -- --scene apartment`).
- **An imported world:** a square of the real world with its heights, roads, buildings you can walk into, water, trees and land cover, under a sky with time of day and weather. The example is Hallstatt (`npm run preview -- --scene hallstatt`). A world can also be written in code in the same files, as the [lakeside cottage](#a-lakeside-cottage)'s is.

All three are scene data. The simulation runs each of them headless, and a view draws whatever the welcome message describes. A host such as YuriOS can therefore show any scene of a project in place of a fixed 3D room. That embedding is the on-hold H1 milestone in [SPEC.md](../SPEC.md).

## Importing a world

```sh
npm run yuri3d -- map examples/m0-fixture --id hallstatt --lat 47.5622 --lon 13.6493 --radius 500 --scene hallstatt
```

This downloads two sources once and writes `worlds/<id>/` into the project, with its entry in `project.json`. `--scene <name>` also makes a scene that stands on the world, with a player on the street nearest its middle.

The two sources are:

- [OpenFreeMap](https://openfreemap.org) vector tiles at zoom 14: buildings, roads, railways, water, waterways, land cover and named places, all from OpenStreetMap.
- [Terrain Tiles](https://registry.opendata.aws/terrain-tiles/) elevation.

The tiles stay in `.yuri3d/cache/tiles`, so importing again is offline. `--no-cache` fetches them afresh, and `--dry-run` reports what would be written without writing it. Requests carry the user agent `Yuri3DEngine-world-import/1` and nothing else about you.

Outside Europe and the United States the heights come from SRTM, a radar survey that measured the tops of buildings and left holes where it saw nothing. The importer fills each hole from the ground around it, and lowers the ground where buildings stand close together, so the streets of a dense city are not a buildings' height up. Hong Kong needed both: 1,123 holes were filled, and the ground of Tsim Sha Tsui came down by up to 116 m.

The radius must be between 50 m and 10 km. Up to 1.5 km, the ground has a height every 2 m and land cover every 1 m. Past that, the spacings are 4 m and 2 m, so a large world stays small on disk. Hallstatt, at 500 m, is 1.7 MB.

| File | Holds |
| --- | --- |
| `world.json` | Origin, bounds, grid sizes, the list of chunks, counts, and the sources with their attribution and licence |
| `terrain.bin` | Heights as 16-bit steps between the world's lowest and highest points. Roads and water are cut and levelled into it at import |
| `landcover.bin` | One class per cell, such as grass, forest, scrub, farmland, meadow, park, sand, rock, wetland, ice, paving, water, road, path, rail or building. It decides the ground's texture, where grass grows and how long (a park's lawn is mown short), and where trees stand |
| `chunks/<x>_<z>.json` | The buildings, roads, water and points of each 128 m square |

**Map data is © OpenStreetMap contributors under the ODbL.** A game that shows an imported world must show the attribution its `world.json` lists. `examples/m0-fixture/assets/CREDITS.md` has the wording.

A scene uses a world with `"world": { "id": "hallstatt" }`, and can add three options:

- `viewDistance`: how far buildings and trees are drawn, from 100 m to 20 km. The default is 1500 m.
- `trees: false`: leaves out the generated trees.
- `interiors: false`: makes every building a closed shell.
- `clear`: ground plans, as lists of `[x, z]` points, emptied of the world's buildings, trees, pools and ponds, so the scene can build there. A building goes when the middle of its footprint is inside one. The sea and rivers stay.

People in the scene are placed by `x` and `z`, and the ground decides their height. `environment` sets the clock and the weather:

- `time` (hours) and `dayOfYear`
- `weather`: `clear`, `cloudy`, `overcast`, `fog`, `rain`, `storm` or `snow`
- `timeScale`: game minutes per real second
- `cycle: true`: lets the weather change by itself

## What a world is made of

Everything is derived from the map at load, the same way every time from the world's seed:

- **Buildings** come from their footprint, height and levels. Each has floors, an entrance door on the side nearest a road, windows on every storey, inner rooms, stairs between storeys and a roof: flat, gabled or hipped by its shape. Its walls are brick, plaster, concrete or stone, and its roof tiles, slate or flat, chosen by its use and its seed.
- **Roads** are as wide as their class says, with markings, and bridges where the map says so. Railways have rails and sleepers.
- **Water** is a plane at the level its banks were cut to, with waves and the sky's colours reflected in it.
- **Trees** are of four kinds, placed by land cover, kept off roads and buildings.
- **Grass** grows where land cover is grass or meadow.

The simulation streams colliders and navigation for the chunks near each actor, so a world of any size costs the same to simulate. Actors walk on the ground and in through front doors, and a player can climb the stairs. Paths are planned on the ground floor only. A drawn door swings open as someone nears it.

## How it is drawn

The page draws a world with `@yuri3d/adapter-three/world`. Meshes are built in a web worker and sent to the page as typed arrays, so building never stalls a frame. The shells, roads, bridges and water of every chunk in reach are four batches, each one draw call, and a chunk out of view is still skipped (`WEBGL_multi_draw`, or a draw for each chunk where a browser lacks it). Drawn one mesh a chunk, the city around the high-rise cost about 800 draws.

- **Ground:** tiles of 32 cells in a quadtree, finer near the camera. Each texture is blended by land cover, rock is laid on steep slopes from three sides, and a skirt under each tile hides cracks. The tiles are chosen again after the camera moves 4 m, or when a tile arrives, not every frame, because walking the quadtree of Hong Kong took about a millisecond.
- **Buildings:** far away, each is a closed shell with its windows painted in the shader. About a third of the windows light up at night. Within the detail radius, measured up and down as well as across, a building is drawn whole with its rooms, glass and doors, and its shell is hidden. The same windows stay lit, seen from outside.
- **Trees:** whole near the camera, simpler further out, and flat cards rendered at start-up beyond that. All sway in the wind.
- **Grass:** blades drawn on the GPU around the camera, bent by wind and pushed aside by the player.
- **Sky:** a dome with the sun, the moon in its phase, stars, clouds and haze. It also lights reflections.
- **Weather:** rain and snow fall around the camera, and not under roofs. Wet ground darkens and gathers puddles, snow settles on what faces up, fog thickens the air, and storms flash.

`?quality=low|medium|high` on the preview URL trades detail for speed:

| | low | medium | high (default) |
| --- | --- | --- | --- |
| Grass | none | to 22 m | to 30 m |
| Whole buildings | the nearest 24, to 40 m | the nearest 40, to 55 m | the nearest 64, to 70 m |
| Trees whole / simpler / cards | 25 / 90 / 450 m | 35 / 120 / 700 m | 45 / 160 / 1000 m |
| Ground texture size | 256 | 512 | 512 |
| Raindrops | 5,000 | 9,000 | 14,000 |

In the preview, **T** moves the clock on an hour and **Y** changes the weather. An agent does the same with `game.act`:

- `{ "type": "SetTime", "time": 21 }`
- `{ "type": "SetWeather", "weather": "rain" }`, which changes over a while. Add `"immediate": true` to change it at once.

The textures are generated on this machine by `node tools/make-textures.ts <project> --set world`. Sixteen come from Qwen-Image through ComfyUI, and four are drawn in code by `tools/world-patterns.ts`, because a picture model will not draw them flat and even. A world draws with flat colours where a texture is missing.

## Rooms and apartments

A room is the scene's `structures`, painted from the project's material library, with furniture as models or painted boxes and its own lights. The apartment scene (`scenes/apartment.scene.json`) is a 10 × 8 m room built this way, after the cyberpunk room in `room3d`:

- a window onto a city at night
- a desk with a lit screen and a gaming chair, a kitchenette with a fridge and a kettle, a bed, a bookcase, a plant, and a couch with a coffee table and a floor lamp
- neon along the ceiling
- a door into a hallway with a lift

| What | Where | Notes |
| --- | --- | --- |
| Walls, doors, windows | `structures.walls` with `openings` | Walls follow the x or z axis. Doors and windows are cut through them. `y` stands a wall on an upper floor |
| Stairs | `structures.stairs` | A straight flight along x or z, from `from` at its foot to `to` at its head, steps of about 17 cm, no steeper than 45 degrees |
| Floors and ceilings | `structures.floors`, `structures.ceilings` | A ceiling adds warm bulbs under it unless `"light": false`, or tints them with `{ "color", "intensity" }` |
| Furniture | `models` (GLB props), or `staticBoxes` with a `material` | A box's texture tiles by metres on each face, the same as a wall's |
| Materials | `project.json` `materials` | `color`, `texture`, `tileSize`, `tileHeight`, `roughness`, `metalness`, `emissive` and `emissiveIntensity` |
| Lights | the scene's `lights` | Up to 16: `point` or `spot`, with `color`, `intensity` (candela), `range`, and for a spot `target`, `angle`, `penumbra` and `shadows`. `flicker` from 0 to 1 makes a tired tube |
| Look | an art profile | `bloom` makes what is brighter than its `threshold` glow. `environment` gives metal and shiny surfaces a soft room to reflect |

**Glow:** an `emissive` material glows in its own colour, or in its texture's colours when it has one. Screens, signs and the view outside a window are textured boxes with a black `color` and a white `emissive`. A glowing surface lights nothing else, so put a light beside it.

**Performance:** each light costs every pixel it reaches. A spot with `shadows` draws the scene once more, on the frames the sun's shadow is drawn. Bloom costs a few full-screen passes. The apartment's ten lights, one shadowed spot, bloom and twelve models of 19,000 triangles each are well inside a desktop GPU's budget. For a phone, use fewer lights and no bloom.

The apartment's textures are made by `node tools/make-textures.ts <project> --set apartment`:

- the metal deck, wall panels and fabric tile, through Qwen-Image
- the city at night and the neon sign are whole pictures, through Qwen-Image
- the terminal screen is drawn in code

Its furniture is made by `node tools/make-props.ts <project> --set apartment`, in two steps:

1. `--pictures`: a picture of each piece on white, through Qwen-Image. A bad one is drawn again with `--pictures --replace --only <name>` before any time goes into its model.
2. `--models`: a textured model of each from its picture, through Hunyuan3D-2. Each takes about ten minutes on a 16 GB GPU and needs 15 GB of free memory.

Without either flag, both steps run. Every picture and model is an asset with its prompt, seed and provenance. The monitor and the glow strips stay painted boxes.

`node tools/make-apartment.ts <project>` then writes the scene, its materials and the art profile. It scales each model to a set size (a desk 0.76 m high), turns it to face into the room and stands it against its wall. Things that stand on a piece, such as the kettle on the fridge, go on that piece's top, measured from its model, so after a model is made again the scene is rewritten with the same command. `--dry-run` names the files it would change. Hunyuan3D-2's licence does not cover the European Union, the United Kingdom or South Korea; `assets/CREDITS.md` has its terms.

Its art profile is `neon-night`.

## A lakeside cottage

The cottage scene (`scenes/cottage.scene.json`) is a home for a person and their companion: a log cabin in a clearing in the woods, above a lake. It was the first home YuriOS offered, and is now the second.

It stands on the `lakeside` world, which is not imported. `tools/lakeside-world.ts` writes the same files an import does, from code: a 384 m square of ground that rises gently away from the lake, with low hills at the edges so the woods climb out of sight before the world ends. The land cover puts a mown lawn round the cottage (the `park` class, whose grass the view grows short), then long grass, meadow, scrub and forest, a beach below the porch and reeds in the lake's western bay. The lake is one shoreline cut into the chunks it crosses. Because the world is drawn like any other, it has textured ground, water that reflects the sky, trees that sway, grass, and the clock and weather.

| What | Where |
| --- | --- |
| The cottage | Log walls (`structures.walls`) on a fieldstone plinth, an oak floor and a pine ceiling. Five windows with cream frames and glazing bars. A fieldstone chimney on the west gable with the stove's hearth inside it |
| The roof | `prop.cottage-roof`, built in code by `tools/cottage-roof.ts` because boxes cannot slope: shingles, log gables, board soffits, and a porch roof running on from the south eave. Its textures are stored in the model |
| Inside | A wood stove with a sofa, an armchair, a rug and a reading lamp; a bookcase and a record player; a writing desk under the west window; the bed under the north window, with a bedside table and a wardrobe; a kitchen of counter, range cooker and dresser on the east side, and a farmhouse table under a lit pendant |
| Outside | A porch with railings, rocking chairs, window boxes and festoon lights; a kitchen garden of raised beds behind a picket fence; a fire pit with a bench; lanterns down the path; a jetty with two chairs, a lantern and a rowboat; and a track into the woods |
| The home | One unit, `cottage`, with the anchors `bed`, `window`, `desk`, `seat`, `door`, `hearth`, `armchair`, `kitchen`, `table`, `porch`, `garden`, `firepit` and `jetty` |

Its art profile is `lakeside-evening`, and the scene starts at about half past five on a late-summer afternoon. Unseen walls keep people on the jetty and inside the hills.

`node tools/make-cottage.ts <project>` writes the world, the roof, the scene, its materials and the profile; `--leave-out-missing` leaves out furniture not made yet. The surfaces come from `node tools/make-textures.ts <project> --set cottage`: the logs, boards, floor, shingles, fieldstone, decking and limewash are drawn in code (`tools/world-patterns.ts`), because the picture model will not draw them with straight, even rows, and the tiles, wool, soil and rug are Qwen-Image pictures. The furniture comes from `node tools/make-props.ts <project> --set cottage`: a Qwen-Image picture of each piece, then a TRELLIS model from it. `tests/integration/cottage.test.ts` walks it headless: up the porch steps and in, to every anchor inside, down to the end of the jetty, and back to the bed by the planner.

## Skyreach

Skyreach (`scenes/skyreach.scene.json`) is a home made for its view: an open pavilion on a highland terrace, over a lake with a great broken ring on its island, among rock spires, hanging stones and mountains. It is the first home YuriOS offers when a World is made. Its art profile, `skyreach`, is the one that uses `cinematic`.

It stands on the `skyreach` world, a kilometre square made in code by `tools/skyreach-world.ts`. The ring, spires, stones, boulders and columns are models built in code by `tools/skyreach-models.ts`, and the furniture is the cottage's. The home is one unit, `skyreach`. A trail runs from the terrace to the shore. The spires, the ring and the hanging stones have no colliders.

`node tools/make-skyreach.ts <project>` writes the world, the models, the scene, its materials and the profile. `tests/integration/skyreach.test.ts` walks to every anchor and down the trail.

What a profile's `cinematic` holds, each part optional:

| Field | What it does |
| --- | --- |
| `shade` | Soft shade where surfaces meet, by `strength`, within `radius` metres |
| `haze` | Haze that thins with height: `density` at the height `base`, `falloff` per metre above it, and `glow` toward the sun |
| `shafts` | Light spreading past what stands before the sun |
| `grade` | `contrast`, `saturation`, colours for the `shadows` and `highlights`, `vignette` and `sharpen` |
| `vivid` | How painted the sky and daylight are, from 0 to 1 |

Three character settings go with it: `characters.rim` lights their edges, `characters.light` is how much of a bright scene's light they take, and `characters.clean` keeps `shade` off them.

## A high-rise

The high-rise scene (`scenes/highrise.scene.json`) puts a 34-storey tower on the Tsim Sha Tsui waterfront in the `hong-kong` world, where the InterContinental stands, cleared with `world.clear`. It has:

- a double-height lobby with doors to the forecourt and the street on the north and to the harbour promenade on the south, a reception desk, mailboxes, a vending machine, sofas and palms
- a duplex on floors 30 and 31 behind a two-storey window onto Victoria Harbour: the kitchen, the desk and a server rack under a mezzanine, the living room by the window, and the bedroom on the mezzanine, up a flight of stairs
- a corridor on floor 30 from the duplex's front door to the stairwell and the lift
- a stairwell from the lobby to the roof, two flights a storey, with doors at the lobby, floor 30 and the roof
- a lift that stops at `G`, `30` and `R`
- a roof with a hologram facing the harbour, and neon up the tower's corners

| What | Where | Notes |
| --- | --- | --- |
| Floors above the ground | `staticBoxes` | Floors and ceilings in `structures` are drawn but not collided, so a floor someone stands on is a box |
| Stairs | `structures.stairs` | Each flight is drawn as steps and walked as a ramp |
| A lift | the scene's `lifts` | A car's floor-centre at each stop, with `halfExtents` for who is inside, and `speed` in metres a second (6 by default) |
| Its doors, buttons and panels | scene entities | A door is a `prop` that starts closed. A call button has the verb `call`, and a panel inside the car has `go to <label>` for each other stop |

The clock holds at half past nine at night, and T moves it on an hour. It has 16 lights, the most a scene may have. Pixels are not what limits its frame rate: the GPU needs about 3 ms a frame on an RTX 5070 Ti, and half the resolution saves little. Before the city and the tower were batched, the page spent 15 to 20 ms a frame handing three.js about 1,300 draws, about 800 of them for the city's chunks and up to 315 for the tower's boxes and structure pieces, and the duplex drew at 45 to 55 frames a second in first person.

Batched, the same minute of laps round the duplex in first person (1280×720, half past nine, clear) went from 1,432 draws to 251 and from 43 frames a second to 58. The share of frames that took 30 ms or more fell from 39% to 3%, frames of 50 ms or more from 36 to 2, and the longest from 100 ms to 50. The page now spends about 15 ms a frame, so a busy frame still misses the next screen refresh and shows for 33 ms. What remains is mostly the two shadows (the moon at night casts one too, though faintly: about 4 ms each before the tower's shadows were batched), the player's model (about 2.5 ms in its materials) and about 240 ground tiles drawn one by one.

Pressing `call` opens the doors if the car is there, and otherwise sends it. Inside, `go to 30` closes the doors, waits for the trip (two seconds plus the distance at its speed) and opens them at floor 30 with the riders standing where they stood in the car. Doors stay open eight seconds, and do not close on someone in the doorway. Buttons on another floor are out of reach, however close they are across.

`node tools/make-highrise.ts <project>` writes the scene, its materials and the `kowloon-night` art profile. The furniture comes from `node tools/make-props.ts <project> --set highrise` and the apartment's set. `--leave-out-missing` writes the scene without the pieces not made yet, so the building can be tried while they generate. Its textures come from `node tools/make-textures.ts <project> --set highrise`: the tower's glass, the terrazzo and the concrete are drawn in code, and the stairwell wall and the three neon signs through Qwen-Image.

**Changing the tower.** The scene is written by `tools/make-highrise.ts`, so changes go there and the script is run again; edits to `scenes/highrise.scene.json` are overwritten. The script plans the tower in metres from its north-west corner, `u` east and `v` south, with `X(u)` and `Z(v)` turning a plan point into the world's coordinates. Its constants at the top set the size (`W` by `D`, 32 by 24 m), the ground floor's height (`G`), the storey height (`STOREY`, 3.3 m), the duplex's floor (`HOME`, 30) and the number of storeys (`TOP`, 34). The stairwell, the lift's stops and the lights follow from them. The duplex's stairs are polished concrete with amber step lights in the east wall and a warm light in the opening above them; [Running the high-rise](../README.md#running-the-hong-kong-high-rise) in the README has the controls and a walk round.

A world editor (F3 in the preview) builds rooms with walls, doors, windows, floors, ceilings and materials. It does not edit lights, or the glow and metalness of materials, yet. Edit those in the files, or through the bridge's `project.edit`.
