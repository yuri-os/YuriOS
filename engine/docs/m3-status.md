# M3 status

M3 is complete. Its three exit gates pass, checked 2026-11-03 in visible Chromium on the reference machine in `docs/budgets.md`, and you reviewed the village on 2026-11-04. The items under [Limits](#limits) remain.

Try it with `npm run preview -- --scene village`. Click soil to plant and water, click a person to talk or give a gift, and use the stall and the bed. The number keys choose what is in hand. In first person, E and R use the first and second action on what you are looking at.

## Exit gates

| Gate | State |
| --- | --- |
| Agent plants, waters, sleeps, harvests, sells, gifts, completes the quest, saves and reloads | Done in `scenarios/village-day-loop`, both headless and through the bridge with a page open. Real clicks and keys are tested separately, in both cameras |
| Screenshots, replay and assertions retained | Done. `scenario.run` writes them, and `tests/e2e/m3.spec.ts` keeps them in `artifacts/m3/`, which is not committed. A capture shows the 3D view only, so the interface is covered by page screenshots there |
| Offline build passes | Done. `npm run build:game` output started in the browser, made no requests beyond loopback, and saved and loaded |

The packaged test only starts the game and saves and loads it in the browser. The whole loop runs against the packaged files headless, not in the packaged page.

The last full browser run passed 27 of 29. The other two were M1 first-person tests. One failed on the prompt wording, since fixed, and then passed 3 of 3 alone. The other failed because the browser refused pointer capture, then passed 3 of 3 alone. The cause of that refusal was not established; window focus is the likely one. The whole suite has not had one clean run since the fix.

## What was added

| Pack | What it does |
| --- | --- |
| `gameplay/time` | A clock and day counter. Sleeping starts the next morning, and reaching 02:00 does it anyway |
| `gameplay/inventory` | Items, stacks, money, what is in hand, and shops. A failed trade changes nothing |
| `gameplay/farming` | Soil you plant, water and harvest. A crop only grows on days it was watered |
| `gameplay/social` | Daily schedules and friendship from gifts, one gift per person per day |
| `gameplay/quest` | Quests that start and progress from simulation events, with a money and friendship reward |

A scene names its content with `content` in the scene file, and `examples/m0-fixture/content/village.json` holds the definitions. A scene with no content runs none of these packs, so older scenes and saves are unaffected. Every reference between content, scene and assets is checked before play.

Choices made along the way:

- **Holding items:** planting and gifting use the item in hand, so `Interact` stays the same in both cameras.
- **Conversations and schedules:** a conversation stops the actor, and its schedule resumes when the conversation ends.
- **Controlled NPCs:** selecting a scheduled actor with Tab suspends its schedule until something else is selected.
- **Removed content:** a save that refers to an item, crop or quest the game no longer has is refused with `INVALID_SAVE`, and the running world carries on.
- **Actors in the way:** an actor stuck behind another now steps back and walks around them, twice at most, before reporting `BLOCKED`.

## Agents

| Operation or command | What it does |
| --- | --- |
| `scenario.run` on the bridge | Plays a scenario on the running world and writes its report, replay and captures to the artifact folder. It restarts the world and leaves it paused |
| `npm run scenario -- <project> <id>` | Plays one headless, with no captures |
| `npm run build:game -- <project> <scene>` | Packages one scene in `dist/game`, started with `node dist/game/serve.mjs` |
| `project.edit` with `target: "content:<id>"` | Edits game content in a transaction |

Scenario steps are `use`, `act`, `wait`, `ticks`, `assert`, `capture`, `save` and `load`. An `assert` reads only the player's session, so a scenario cannot pass on hidden state. A replay holds the seed and every command from outside the simulation, and stops at the first `load`, because the steps after it check the reload itself.

## Limits

- **Review:** I checked the scenario captures for correctness: crops grow, wet soil darkens and the panels appear. You reviewed the village on 2026-11-04.
- **Fixture project:** the village lives in `examples/m0-fixture`, to avoid a second copy of 59 MB of assets. SPEC section 12 names `examples/farm-village`, which M5's templates can split out.
- **Art:** the stall and bed are plain boxes and the bed stands outside the house, which has no interior. There is one crop, and the props are still stand-ins.
- **Time of day:** the clock does not change the lighting yet, so midnight looks like noon.
- **Audio:** the game has no sound yet.
- **Not built:** seasons, weather, crafting and needs, which SPEC section 5 allows to follow this loop.
- **Stacks:** one item takes one slot, and a full stack cannot overflow into a second one.
- **Actor avoidance:** navigation only considers other actors after getting stuck, so people bump before going around. It has not been tried with a crowd.
