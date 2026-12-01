# M6 status

M6 is the first stable toolkit, as planned in SPEC section 13. Its exit evidence is that a fresh project from each template validates, builds and plays, that development services are absent from a release, and that known limits are documented. All eight steps below are done, and the full regression run passed on 2026-11-05. Your review is what remains. H1, the engine in YuriOS, is on hold and still planned. M6 keeps its guardrails.

## Plan

| Step | What | State |
| --- | --- | --- |
| 1 | One command, `npm run yuri3d`, for the steps that are separate scripts today, plus `templates`, `new` and `validate`. `--json` prints results for programs, and the exit code is 0 for success, 1 for failure and 2 for wrong use | Done |
| 2 | Four templates in `templates/`: `anime-life-sim`, `survival-horror`, `dating-sim` and `cozy`. Each is a small working project of JSON files. Its assets come from the starter kit when a project is made from it | Done |
| 3 | `validate` checks every scene, its content, the asset files on disk and their hashes, and the scenarios, and lists every problem it finds | Done |
| 4 | Safety: a refusal of files from a newer engine, dry runs for `new`, `build` and `import`, and backups of files before the editor, generation or import first replace them. Upgrading older formats waits until after the first stable release | Done |
| 5 | `profile`: frame and tick times, draw calls, triangles, heap and load time for a scene in Chromium, compared with `docs/budgets.md`, with an optional CPU profile | Done |
| 6 | Release checks after every build: no development strings in scripts or the page, nothing in the game its files do not name, every asset its stated size. The page leaves out the development tools' buttons and panels. A browser test starts each template's game offline | Done |
| 7 | `npm run regress`: types, architecture, tests, the production build, a fresh project from every template through the command line, and the browser tests | Done |
| 8 | [cli.md](cli.md), [project-format.md](project-format.md), [agent-api.md](agent-api.md) and [known-limits.md](known-limits.md) | Done |

## Done so far

A project made from each template on 2026-11-05 validated, played its scenario headless with a matching replay, and built as an offline game:

| Template | Scene | Starter assets | Size | Scenario |
| --- | --- | --- | --- | --- |
| `anime-life-sim` | `village` | 20 | 49 MB | `village-day-loop`: 68 steps, 5,279 ticks |
| `survival-horror` | `horror-room` | 13 | 26 MB | `horror-room`: 52 steps, 2,426 ticks |
| `dating-sim` | `dating-route` | 6 | 108 KB | `dating-route`: 24 steps |
| `cozy` | `cozy-room` | 10 | 15 MB | `cozy-room`: 46 steps, 316 ticks |

`tests/integration/templates.test.ts` makes a project from each template and plays its scenario. It also checks that a folder with files in it is refused and left alone, that an unknown template is refused, and that a project's provenance matches its assets. Finally, it checks that `validate` lists a missing asset file, a changed one, a broken scene and a scenario for a scene the project lacks, all in one report.

## Regression run

On 2026-11-05, `YURI3D_HEADED=1 npm run regress` passed all 21 stages on the reference machine in [budgets.md](budgets.md):

| Stage | Result |
| --- | --- |
| Types, architecture rules, production build | Passed |
| Unit and integration tests | 388 passed |
| Each template, through the command line: `new`, `validate`, its scenario, and `build` with release checks | Passed, 16 steps |
| Browser tests, in a visible window | 41 passed, in 9.7 minutes |

The browser tests include `tests/e2e/templates.spec.ts`. It opens a fresh project from each template in the preview, then its built game offline, with no page errors and no requests beyond loopback. Captures are in `artifacts/m6/`.

Problems the run found and fixed:

- **Clicks in life-sim missed objects near the top of the screen.** Since M5 added the Characters button, the toolbar wraps to two rows at 1280 px wide, and its empty corner took the clicks. Two browser tests failed on it. The toolbar now passes clicks through everywhere but its buttons.
- **A built game's page still held the development tools' empty panels and buttons,** hidden by code. The release check found it, and the build now leaves them out of the page.

`profile` on a fresh `anime-life-sim` project, in a visible window, measured 60 fps with a 16.8 ms p95 frame, 0.8 ms p95 tick work, 3 characters and 119 draw calls. All four are within budget.

## Choices

- **The starter kit is the fixture's committed assets** for now: the VRM models, clips, starter props, textures and story stand-ins in `examples/m0-fixture/assets`, with their credits. A template names no files. Making a project copies only the assets its scene uses, with their provenance and credits.
- **A project from a template gets the template's whole material library and its textures,** so the editor can paint at once. Its release build still keeps only the materials its scene uses.
- **No format upgrades until a stable release exists.** Every format is at version 1. A newer file is refused by name and never written over, and there is nothing older to upgrade yet.
- **Templates are copies of the tested genre scenes,** not links to the fixture, so a template can change without changing the tests' fixture.
