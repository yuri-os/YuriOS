# Project format

A project is a folder of JSON files and assets. The schemas are TypeBox definitions: `packages/schema/src/index.ts` for projects, scenes, manifests, art profiles and saves, `packages/runtime/src/game-content.ts` for game content, and `packages/runtime/src/scenario.ts` for scenarios. A file that does not match its schema, or that names something the project lacks, is refused before anything loads. `npm run yuri3d -- validate` lists every such problem in a project.

```text
project.json                   the project: its scenes, content, art profiles and material library
scenes/<name>.scene.json       one scene: its entities, models, structures, cameras and content
content/<id>.json              what a scene's game packs play with: items, shops, crops, quests and so on
profiles/<id>.json             art profiles: lighting, exposure, outlines, shadows, bloom and reflections
worlds/<id>/                   an imported world: world.json, terrain.bin, landcover.bin and chunks/
scenarios/<id>.scenario.json   a playable acceptance test of one scene
characters/<id>/character.json a character: a VRM with its look, physics, outfit and animations
characters/<id>/versions/      its saved versions, v001.json and up
assets/sources.json            where each asset came from, its hash and its revisions
assets/manifest.json           the asset list the engine loads, made from sources.json by import
assets/import-report.json      what the last import found, including warnings
assets/runtime/                the asset files. Imported files go in runtime/imported/<id>/
assets/CREDITS.md              the terms each third-party asset is under
.yuri3d/                       this machine's settings, generation jobs, backups, deleted assets and deleted characters. Not committed
```

## Versions

Every format carries a version: `schemaVersion` on project, scene, manifest, content, art profile, scenario and template files, and `formatVersion` on saves. This engine reads and writes version 1 of all of them.

The engine refuses a file whose version is newer than it reads. It says which file it is, which version, and that the engine needs updating. Such a file is never read in part or written over:

- `validate` lists it.
- The preview and `world` do not start on it.
- `import` leaves a newer manifest alone.
- A newer save is refused as `FUTURE_SAVE` before its contents are looked at.

Older versions do not exist yet. Upgrading files from one version to the next will be added after the first stable release, when there is a released version to upgrade from.

## project.json

| Field | Meaning |
| --- | --- |
| `id`, `name` | The project's ID, which saves are tied to, and its display name |
| `entryScene` | The scene played when none is named |
| `scenes` | Scene names to their files |
| `content` | Content IDs to their files. A scene names the content it plays |
| `assetManifest` | Normally `assets/manifest.json` |
| `artProfile`, `artProfiles` | The default art profile, and profile IDs to their files |
| `seed` | The default random seed |
| `materials` | The material library: each with a `name`, a `color`, an optional `texture` asset, its `tileSize` in metres (and `tileHeight` where that differs), a `roughness` and `metalness`, and an `emissive` colour and `emissiveIntensity` for surfaces that glow |
| `worlds` | Imported world IDs to their `world.json`. [worlds.md](worlds.md) describes the files |

## Scenes

| Field | Meaning |
| --- | --- |
| `id` | The scene's ID, which saves and scenarios name |
| `controlled` | The entity the player controls |
| `camera`, `cameras` | The starting camera, and the cameras the player can switch between: `lifeSim`, `firstPerson`, `thirdPerson`, `follow` and `fixedZone` |
| `cameraZones`, `controlScheme` | The volumes and cameras of the `fixedZone` camera, and whether keys move relative to the camera or as tank controls |
| `presentation` | `world`, the default, or `story`: portraits and backgrounds drawn in the page, with no physics, navigation or 3D |
| `artProfile` | Overrides the project's |
| `content` | The content this scene plays. A scene without it runs no game packs |
| `staticBoxes` | Boxes that collide and, unless `invisible`, are drawn: ground, walls of stand-in buildings, colliders for models. A box with a `material` is painted from the library |
| `models` | Placed GLB assets, each with a `position`, `yaw`, `scale` and optional `collider` box |
| `structures` | `walls` with doors and windows, `floors`, `ceilings` and `stairs`, painted from the material library. A wall's `y` stands it on an upper floor. The world editor makes walls, floors and ceilings |
| `lifts` | Up to 16 lifts, each with its car's size, `speed` and 2 to 200 `stops`. A stop names its door, call button and panel, which are scene entities. [worlds.md](worlds.md#a-high-rise) describes them |
| `lights` | Up to 16 placed lights, `point` or `spot`, besides the art profile's sun and ambient light. Presentation only |
| `world` | An imported world to stand on, by `id`, with optional `viewDistance`, `trees`, `interiors` and `clear` |
| `environment` | The clock and weather: `time`, `dayOfYear`, `latitude`, `weather`, `timeScale` and `cycle` |
| `entities` | Things with components: `transform`, `avatar` (a VRM, with an optional outfit), `capsule`, `locomotion`, `actionQueue`, `prop`, `interactable`, `pickup`, `lock`, `dialogue`, `conversation`, `inventory`, `shop`, `soil`, `friendship`, `enemy` and `activity` |

The editor writes files in one layout, with short number lists on one line, so moving a model is a one-line diff. `node tools/format-json.ts <file>...` rewrites a hand-made file in that layout.

An `avatar` may name a `character` of the project instead of deciding the model itself: `{ "asset": "vrm.yuri-r20", "character": "yuri" }`. The character's model, skin look, spring settings and removed outfit pieces then apply. [characters.md](characters.md) describes the character file.

## Content

`packs` turns game packs on: `time`, `inventory`, `farming`, `social`, `quest`, `horror`, `building`, `activities` and `dating`. A pack that is not listed is not built. Each pack reads its own section: `time`, `items` and `shops`, `crops`, `quests`, `horror`, `building`, `activities` or `story`. The templates show each one in use.

## Assets

`assets/sources.json` is the record that is edited. Each entry gives an asset's `id`, `kind` (`vrm`, `vrma`, `glb` or `image`), `file`, `sha256` and `source`, and generated assets carry their prompt, provider, licence and earlier `revisions`. `npm run yuri3d -- import` checks every file against its hash and its kind's limits, and only then rewrites `manifest.json`. A failure leaves the manifest as it was.

Asset IDs are what scenes, content and materials name. A file's path appears only in the manifest.

An entry can also carry `label`, a name people read; `category`, up to four levels separated by `/`, such as `Furniture/Bedroom`; and `tags`. They only file the asset in the editor's library, and import copies them into the manifest. An asset without them shows its ID without its prefix, as `prop.pink-couch-d315b5` reads as "Pink couch", under the usual shelf for its kind: Characters, Animations, Props, Textures, Images or References.

### The asset library

Assets (F6) in the preview shows every asset in its category, with search, a kind filter, and lists of generated, imported, unused and deleted ones. Models and characters show a picture drawn from the file, which the browser keeps until the file changes.

- **Import:** the Import button, or files dropped on the page. Each is checked as `import` checks it before anything is written, and goes to `assets/runtime/imported/<id>/`.
- **Name and file:** a name, category and tags for one asset, or a category and a tag for several at once.
- **Delete:** refused while a scene, content, scenario or material names the asset, or while the engine needs it, as it needs the four walking clips. A texture whose only use is a material that no scene paints is deleted together with that material, which is an edit that undo takes back. A deleted asset's record and files go to `.yuri3d/deleted/`, and Lists › Deleted puts it back. When the project is the starter kit, the templates' uses count too.

## Scenarios

```json
{ "schemaVersion": 1, "id": "cozy-room", "scene": "cozy-room", "seed": 5, "steps": [ ... ] }
```

Each step is one of:

| Step | Effect |
| --- | --- |
| `act` | Sends a gameplay command |
| `use` | Has the controlled actor walk to a target and use a verb on it, as a player would |
| `wait` | Runs until an event happens |
| `ticks` | Runs a number of ticks |
| `until` | Runs until a state path equals a value |
| `assert` | Checks a state path's value |
| `capture` | Takes a picture when a view is attached |
| `save`, `load` | Saves to and restores from a named slot |

`act` and `use` take `fails` to expect a refusal. A scenario passes only if every step does. Its replay must then reach the same state hash.

## Saves

A save holds the format version, the project and scene IDs, the version of every game pack, the tick, the random state and every entity's persistent state. Render and navigation data are rebuilt on load. A save is refused, and the running game left alone, if it is:

- for another project or scene
- from a pack with a different major version
- malformed
- from a newer engine
