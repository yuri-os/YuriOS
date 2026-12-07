# M1 status

Checked 2026-11-03 in visible Chromium on the reference machine in `docs/budgets.md`. Run the scene with `npm run preview -- --scene m1`.

## Exit evidence

| Requirement | Evidence |
| --- | --- |
| Agent reaches and uses the same object in both modes | `tests/e2e/m1.spec.ts` uses the lever with a real click in life-sim, then with the real pointer and E in first person. `tests/integration/m1.test.ts` does the same through commands |
| First-person captures show no head or hair clipping | `artifacts/m1/first-person-*.png`, level and looking down, on all four fixture VRMs including the VRM 1.0 model, plus walking and looking up on one |
| Swapping VRMs changes no gameplay | Identical state and events with two different VRMs, when both use the same authored capsule |
| Switching and save/load preserve state | A restored world continues identically to an uninterrupted one for 1,200 ticks. Camera switches keep identity, position, counts and conversation |
| Blocked paths fail cleanly | Sealed targets, points inside walls and an actor blocking the only corridor all report a failure, and the queue moves on |
| Real input tests pass | Real clicks, keys and pointer lock, including pointer release and focus loss |

## Controls

| Input | Life-sim | First person |
| --- | --- | --- |
| V | Switch to first person | Switch to life-sim |
| WASD or arrows | Pan the camera | Move |
| Shift | | Run |
| Mouse | Left click: walk or use. Right click: cancel the queue. Drag: orbit. Wheel: zoom | Look. Click or E: use what the crosshair is on |
| Q and E | Rotate | |
| F | Focus on the selected actor | |
| Tab | Select the next actor | Select the next actor |
| F5 and F9 | Quick save and load | Quick save and load |

## Left open

These are in SPEC sections 4 and 8 but outside M1's exit evidence.

| Gap | Effect |
| --- | --- |
| No settings for sensitivity, invert-Y, FOV or key remapping | The code takes these values, but nothing lets a player change them |
| Browser saves have one quick slot | Named slots, autosave and export/import are missing. IndexedDB writes are transactional, and failures are shown |
| No migrations or retained fixture saves | An old or incompatible save is refused with a clear error, but cannot yet be upgraded |
| Navigation covers one floor level, and actors are not obstacles | An actor in the way causes a slide or a clean `BLOCKED`, not a detour. Props cannot move |
| Escape is not tested directly | Tests release the pointer through the browser API instead of pressing Escape. It needs a manual check |
| Multiple verbs on one object | The view always offers an object's first verb, though commands accept any |

## Motion limits

- The clips come from a generic rig, so clothing can clip during a run, as the skirt does on the fixture models.
- Feet are held to the ground by leg IK when standing and walking. Running is not corrected: its contact is brief and the planted foot still slides, by about 3 m/s in the measurements from `node tools/measure-feet.ts`.
- There is no turn clip. An actor turning on the spot rotates without stepping.
- The interact clip is full body and gives way to walking. It has no per-bone mask.
- Looking straight down in first person shows the inside of a model's collar on some models. No head or hair is visible, but it has not had an art review.
