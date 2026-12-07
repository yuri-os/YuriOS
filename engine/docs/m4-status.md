# M4 status

M4 is complete. Its three genre scenarios pass, checked 2026-11-03 headless and in visible Chromium on the reference machine in `docs/budgets.md`, and you reviewed the games on 2026-11-04, including the third-person shadow fix. The art is stand-in, and the items under [Limits](#limits) remain.

Try them with `npm run preview -- --scene horror-room`, `--scene cozy-room` or `--scene dating-route`.

- **Horror:** walk with WASD or the arrows. Forward follows the camera you were in until you let go. E uses what is in front of you, and V cycles the cameras, including the fixed ones and a follow camera.
- **Cozy:** pick a furnishing in the panel and click the floor to place it. Undo, redo and turn are in the same panel. Use the pot of tea for the brewing activity, and stop the marker with Space.
- **Dating:** click or press Space to read on, and click a choice. F5 and F9 save and load at any point in the conversation.

## Exit gates

| Gate | State |
| --- | --- |
| Public packs and profiles only, no genre-specific core edits | Done. `packages/core` gained three general hooks: `NavigationService.setBoxes` for props that open or are placed, a package `visuals` hook, and `tick` passed to `observe`. All genre rules live in packs |
| Unused packs can be omitted | Done. Content lists its `packs`, and only those are built. The packaged dating game loads no world view, inspector or Rapier code. Pack code still ships in the bundle, though: see Limits |
| Horror: camera zone, key, door, enemy, limited resource, damage, checkpoint, controls under cuts | Done in `scenarios/horror-room` and `tests/integration/m4.test.ts`. In the browser, a held key keeps moving the same way across a camera cut, the fight runs to death, and the page's checkpoint button brings the player back |
| Dating: portrait scene without physics or 3D, choices change relationships, two endings, save and reload mid-conversation | Done in `scenarios/dating-route` and the browser tests, which play it by clicks and also as a packaged game with no outside requests |
| Cozy: place and turn, refuse overlap and missing money, undo, an activity, decorated room restored from a save | Done in `scenarios/cozy-room` and by real clicks in the browser |

Results for the final code:

- `npm run check`: typecheck, architecture, unit and integration tests and build pass.
- Headless scenarios: `horror-room` 52 steps, `cozy-room` 46, `dating-route` 24 and `village-day-loop` 68. Each replay reaches the recorded state.
- The full visible browser suite passed 32 of 34. One failure was a regression from splitting `main.ts`: a refused view token left the page blank instead of saying why. It is fixed, and the M0 and M1 tests then passed 16 of 16. The other was M1's pointer-capture test, which passed in that rerun; the browser sometimes refuses capture, as noted in M3. M2 to M4 passed in the full run, and the token fix only touches a socket that closes before the world answers.

## What was added

| Pack | What it does |
| --- | --- |
| `gameplay/horror` | Health, enemies that see, chase and attack, pickups, locked doors, weapons with ammunition, healing items and checkpoints |
| `gameplay/building` | Placing, turning, undoing and redoing furniture on a grid. Overlaps and missing money are refused, and placed pieces block the way |
| `gameplay/activities` | A timing activity: stop a moving marker in a window, a few tries and a time limit |
| `gameplay/dating` | Branching conversation with relationship points, conditions, endings, skip-read, history and fast-forward |

Also added:

- **Cameras:** `thirdPerson` keeps the camera on the near side of walls between it and the actor. `fixedZone` cuts between authored cameras as the player crosses zones. Zones are chosen in the simulation, with priority and a margin so the camera does not flicker at a border. The control scheme is either camera-relative or tank.
- **Story presentation:** a scene with `presentation: "story"` runs with no physics, navigation or 3D. Rapier is loaded only when a scene needs it, and the page loads only the view it draws with.
- **Image assets:** PNG, JPEG, WebP and SVG are checked on import, and an SVG with scripts or outside links is refused.
- **Scenario step `until`:** steps until a value the player can see reaches what it should be.

Choices made along the way:

- **Checkpoints:** a checkpoint is a whole-world copy held inside the simulation, so it survives saves and replays. The start of the scene is the first checkpoint, so dying is never a dead end, and the page offers the way back only after death.
- **Money:** the funds label shows only in a game with shops or furnishing, so a horror game's pockets do not show "0 g".
- **Left-side panels:** status, quests and the horror and building panels stack in one column, so a game with several packs does not draw them over each other.
- **Shadows up close:** the shadow map updated every second frame, so in third person a walking character's own shadows jumped every other frame and she looked shaky and blurred. Shadows now update every frame in every camera except life-sim, which keeps the saving for crowds, and the shadow map moves in whole texels so edges stop crawling. The budgets in `docs/budgets.md` were measured in life-sim and are unchanged by this; the cost in the closer cameras has not been measured.
- **Placing:** a click places on the floor plane, not on whatever the pointer hits, so clicking a placed lamp does not put a second one beside it.

## Limits

- **Review:** I checked the screenshots in `artifacts/m4/` for layout and correctness, and fixed what was wrong there. You reviewed the games on 2026-11-04.
- **Art:** portraits and backgrounds are flat SVG stand-ins, furniture is boxes, doors vanish instead of swinging, and a dead enemy stands still because there is no death animation.
- **Horror lighting:** the room is dark enough that the key on the floor is hard to spot. The art profile is shared with M2's tests, so I left it alone.
- **Pack code:** an omitted pack is not built, but its code is still in the bundle. Splitting packs into separate chunks is left for later.
- **Checkpoints and quests:** restoring a checkpoint also rewinds quest progress, so a game combining horror and quests could count a step twice.
- **Not built:** 3D-staged dating, a third-person aiming mode, equipment, and puzzles beyond keys.
- **Bridge captures:** the bridge's `capture` works in the world view only. On a story page, take a page screenshot instead.
- **Test coverage of the pointer:** under pointer capture, Playwright's mouse moves arrive in pairs that cancel out, so the third-person test turns the camera with a dispatched `PointerEvent`. A real mouse turning that camera has not been tested automatically.
- **Fixture project:** the three games live in `examples/m0-fixture`, beside the village, to share its assets. SPEC section 12 names separate example folders, which M5's templates can split out.
