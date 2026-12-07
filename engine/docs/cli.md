# Command line

Every command runs as `npm run yuri3d -- <command>` from the engine's folder. A command that takes `[dir]` uses the current folder when it is left out. Because npm runs commands from the engine's folder, a relative `[dir]` is relative to it.

Exit codes:

| Code | Meaning |
| --- | --- |
| 0 | The command succeeded |
| 1 | It ran and failed, for example a project with problems, a failed scenario or a build over budget |
| 2 | It was used wrongly. The usage is printed |

`--json` prints a result for programs on `templates`, `new`, `validate` and `profile`.

## Commands

| Command | What it does |
| --- | --- |
| `templates` | Lists the templates: `anime-life-sim`, `cozy`, `dating-sim` and `survival-horror` |
| `new <template> <dir> [--name <n>] [--dry-run]` | Makes a project from a template. See [New projects](#new-projects) |
| `validate [dir]` | Checks the whole project without running it, and lists every problem it finds. See [Validation](#validation) |
| `play [dir] [--scene <s>] [--port <n>] [--seed <n>]` | Runs the preview, with the world editor, the character page, the inspector and the [agent bridge](agent-api.md). It prints the page's URL and the bridge token |
| `scenario [dir] <id>` | Plays `scenarios/<id>.scenario.json` headless, checks that its replay gives the same state, and writes its report to `artifacts/scenarios/<id>.json` |
| `build [dir] [--scene <s>] [--out <d>] [--dry-run]` | Packages one scene as a game that runs offline. See [Building a game](#building-a-game) |
| `world [dir] [--scene <s>] [--port <n>] [--seed <n>]` | Runs the world alone, with no development tools, for views to join over WebSocket |
| `profile [dir] [--scene <s>] [--seconds <n>] [--cpu]` | Measures a scene in Chromium and compares it with the budgets. See [Profiling](#profiling) |
| `import [dir] [--dry-run]` | Rebuilds `assets/manifest.json` and `assets/import-report.json` from `assets/sources.json`. If any asset fails, the manifest is left as it was |
| `map [dir] --id <id> --lat <lat> --lon <lon> [--radius <m>] [--name <n>] [--scene <s>] [--dry-run] [--no-cache]` | Imports a square of the real world into `worlds/<id>/`. See [Importing a world](#importing-a-world) |
| `character <dir> <action> …` | Lists, makes, clones, versions and deletes the project's characters. [characters.md](characters.md#command-line) has every action |

`npm run check` runs types, architecture rules, unit and integration tests and the production build. `npm run regress` runs those plus the [template run and the browser tests](#regression).

## New projects

```sh
npm run yuri3d -- new cozy ../my-room --name "My room"
```

The new project holds the template's scenes, content, art profile and scenario. It also gets the starter assets its scenes and material library use, copied from the starter kit (`examples/m0-fixture/assets`) with their entries in `assets/sources.json` and the kit's `CREDITS.md`. Its ID is the folder's name.

The project is made in a temporary folder beside the target and validated before it is renamed into place. A failure leaves nothing behind. A target folder that has files in it is refused.

`--dry-run` lists the assets it would copy and their size, and writes nothing.

## Importing a world

```sh
npm run yuri3d -- map examples/m0-fixture --id hong-kong --lat 22.2875 --lon 114.165 --radius 2500 --name "Hong Kong, Victoria Harbour"
```

`map` downloads OpenFreeMap vector tiles and Terrain Tiles heights for a square `--radius` metres each side of the point, from 50 m to 10 km, and writes the world into the project with its entry in `project.json`. `--scene <name>` also writes a scene that stands on it. The tiles are cached in `.yuri3d/cache/tiles`, so importing again is offline unless `--no-cache` is given. `--dry-run` reports what would be written. Map data is © OpenStreetMap contributors under the ODbL, and a game that shows it must say so. [worlds.md](worlds.md#importing-a-world) has the file layout, the height corrections and the scene options.

## Validation

`validate` reports, all at once:

- each scene that does not load, with its content and art profile, and why
- each asset file that is missing, outside the project, or no longer the file its manifest entry's size and SHA-256 name
- each scenario that is malformed, or plays a scene the project does not have

A file from a newer version of the engine is reported by name and left alone. See [project-format.md](project-format.md#versions).

## Building a game

```sh
npm run yuri3d -- build ../my-room --out ../my-room-game
node ../my-room-game/serve.mjs
```

The game holds only what its scene can reach: its characters and the models they borrow parts from, its models and pickups, its content's assets, and the materials and textures its structures are painted with. It plays that one scene, and makes no requests beyond its own folder. `serve.mjs` serves it on loopback, because browsers will not run a module from a file.

A game page has no editor, character page, inspector or bridge. Their code is left out of the bundle, and their buttons and panels are left out of the page. After every build, a release check fails the build if any of these are found:

- a development string in a script or page, from the list in `tools/release-check.ts`
- a file in `world/` that the project, scene, content, profiles and manifest do not name
- an asset whose size is not the manifest's

The check also runs alone, as `node tools/release-check.ts <game-dir>`.

The build empties its output folder first. It refuses a folder that has files in it unless that folder is an earlier build, which it recognises by its `serve.mjs`. The default output is `dist/game` in the engine's folder.

`--dry-run` lists the assets that would be packaged and their sizes, and writes nothing.

## Profiling

```sh
YURI3D_HEADED=1 npm run yuri3d -- profile ../my-room --seconds 20 --cpu
```

This starts the preview on the project and opens Chromium at 1920 × 1080. It waits for every character to load, then samples the view once a second. Use `YURI3D_HEADED=1` for a visible window and the real GPU. Headless frame times are not meaningful.

Each measure is compared with its budget from [budgets.md](budgets.md). The command exits with 1 if any is over:

| Measure | Budget |
| --- | --- |
| p95 frame time, median of each second's | 20 ms |
| p95 simulation tick work | under 8 ms |
| VRM characters in the scene | 9 |
| Draw calls, median | 450 |

The report, with frame rate, update and render CPU time, triangles, heap and load time, is written to `artifacts/profile/<project>-<scene>.json` with a screenshot. `--cpu` also writes a `.cpuprofile` of the main thread, which Chrome DevTools opens in its Performance panel.

For the fixed set of measurements in `budgets.md`, use `npm run scale-test`.

## Backups

The files the preview's editor and generation jobs replace are copied first to `<project>/.yuri3d/backups/<time>/`, at their paths in the project. This covers scenes, `project.json`, the asset manifest, `sources.json` and the import report. Each file is copied once per session, as it was before that session first changed it. `import` keeps them the same way. The newest twenty sessions are kept, and older ones are deleted.

Undo in the editor lasts only while the server runs. A backup outlives that. To recover a file, copy it back from the backup folder while the preview is stopped.

## Regression

```sh
YURI3D_HEADED=1 npm run regress
```

The stages are:

1. types
2. architecture rules
3. unit and integration tests
4. the production build
5. for every template, a fresh project through the command line: `new`, `validate`, its scenario, and `build` with its release checks
6. every browser test

Every stage runs, even after a failure. A template stops at its first failed step. A summary ends the run, and `artifacts/regress/report.json` records it. `--no-browser` skips the browser tests. CI runs no real generators: the tests use fake ComfyUI and Hunyuan3D-2 services.
