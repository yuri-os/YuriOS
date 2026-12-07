# Characters and the character studio

A **character** is a VRM model plus everything decided about it afterwards: how its skin is drawn, how its springs move, what it wears, its custom animations and its companion settings. The model file is never changed. Characters belong to a project and are edited in the **character studio**, a page of the preview.

The studio is separate from the character page (F4), which changes what one actor of one scene wears. A character is shared: every scene that names it gets it.

Yuri is the first character made this way. [yuri-character.md](yuri-character.md) says how her model was built and how to bring in its next version. [companion-spec.md](companion-spec.md) maps the AI Companion Animation Specification to this code.

## Open the studio

```sh
npm run preview
```

The server prints a `studio` URL next to the usual one. Open it, or press **Studio (F7)** in the preview. Add `&character=<id>` to open one character directly:

```text
http://127.0.0.1:8770/studio.html?token=<view token>&character=yuri
```

The studio is a development page, served by `npm run preview` like the editors. A built game does not contain it.

The fixture project has six characters: `yuri`, and one for each of the engine's sample models (`victoria`, `darkness`, `vita`, `seed-san`, `avatar-sample-d`).

| Panel | What it edits | Saved with the character |
| --- | --- | --- |
| Character | Name, notes, **Save**, **Revert**, versions, clone, delete, new character, replace the model | Yes |
| Movement and view | Stand, walk in place, roam the room, cameras | No |
| Conversation (mock AI) | Type to her, make her speak, lip-sync an audio file, a demo conversation | No |
| State, emotion, affection | Conversation state, two mixed emotions, affection, personality | Personality and starting affection |
| Reactions | The built-in reactions | No |
| Context | Music with a beat, a shared screen, face tracking, your expression | No |
| Outfit | Each piece on or off, and whether skin under clothing is drawn | Yes |
| Look | Skin shader, lights, tone mapping, glow, grading, with presets | Yes |
| Physics | Firmness, damping and weight of each spring group the model has | Yes |
| Animations | Custom keyframe animations | Yes |
| Performance | Quality level and measured cost | No |

Nothing is written until you press **Save**. The page says "Changes not saved yet" while there is something to save, and it refuses to switch character, clone, restore or replace the model until you save or revert.

### Versions, clones and new models

- **Save** replaces the working copy, `characters/<id>/character.json`.
- **Save as a new version** also keeps a numbered copy in `characters/<id>/versions/`, with a note. Versions are never changed afterwards.
- **Restore** makes a saved version the working copy again. **×** deletes a saved version.
- **Clone this one** makes a new character that starts as a copy, and records which character and version it came from.
- **Create** makes a new character on a VRM that is already an asset of the project. **New from a VRM file…** imports the file first.
- **Replace this model with a VRM file…** imports the file as a new asset (`vrm.<id>-v<n>`), points the character at it and saves that as a new version. Earlier versions keep the model they had, so restoring one brings its model back.
- **Delete this one** needs a second click. It is refused while a scene uses the character. The files move to `.yuri3d/deleted-characters/` and **Put back** restores them. The model stays in the asset library, which deletes unused assets.

### Custom animations

An animation is a list of keys. A key holds rotations of humanoid bones in degrees and weights of face shapes at a time. Rotations are in the VRM's normalized skeleton, where every bone is unrotated at rest, so an animation made on one character plays on any other.

1. Open **Animations** and press **New**.
2. Move **Time**; the page holds her at that moment. Press **Add key at this time**, or pick a key.
3. Pick a **Bone** and move pitch, turn and roll. Pick a face shape and give it a weight.
4. **Play** runs it. **Repeats until stopped** loops it.

**Adds to her pose** lays the rotations over idle, walking and gestures. Turn it off for an animation that replaces the pose. **Capture her pose** fills the key with the pose she is in and turns adding off. Animations rotate bones only: they do not move the hips through space or plant feet.

A host plays an animation with the `animation` command, and learns that it ended from the `animationend` event.

### Other models

The studio works on any VRM of the project, with these differences from Yuri:

| Model | Face | Outfit pieces | Springs |
| --- | --- | --- | --- |
| VRoid, current export (`avatar-sample-d`) | All shapes, by name | Each garment and the hair, found from material names | Bust, hair, skirt and sleeves, found from bone names |
| VRoid, older export (`victoria`, `darkness`, `vita`) | By name; four shapes the export lacks are stood in for by others | As above | As above |
| Not VRoid (`seed-san`) | Through `companion.faceMap` in the character file | As above | Only groups named in `companion.springGroups` |

To set up a model that is not VRoid, list its morph targets, then write `companion.faceMap` in its `character.json`: each face shape of the rig (`FACE_SHAPES` in `packages/adapters/companion/src/face.js`) maps to the model's own morph names with a strength. `seed-san` is the worked example. Without a map, the five vowels and the blink fall back to the VRM's own expressions, and the brows and emotional mouth do not move. The **Performance** panel shows how many face shapes are driven.

## The character file

`characters/<id>/character.json`, checked against `Character` in `packages/schema/src/character.ts`:

| Field | Meaning |
| --- | --- |
| `id`, `name`, `notes` | The folder name, the display name and free text |
| `model.asset` | The VRM, as an asset ID of the project |
| `version`, `parent` | The newest saved version this copy follows, and what it was cloned from. The store sets these |
| `look` | `preset` and `set`: the look settings that differ from the model as built |
| `physics` | Spring group → `stiffness` and `drag` (multiples of the model's own values) and `gravity` (added) |
| `outfit` | `pieces` (what can be taken off, by mesh-name pattern or material name), `off`, `hideSkin`, and `hide` (the materials of the pieces in `off`, written on save for world scenes) |
| `companion` | `personality`, `affection`, `faceMap`, `springGroups` |
| `animations` | The custom animations |
| `provenance` | Where the model came from and how to make it again |

A version file, `characters/<id>/versions/v001.json`, holds `version`, `saved`, `note` and the whole character as it was.

`npm run yuri3d -- validate <project>` checks every character and version, and that each model is a VRM of the project.

## A character in a world scene

Give an actor's `avatar` a `character`:

```json
"avatar": { "asset": "vrm.yuri-r20", "character": "yuri" }
```

The character then decides the model, so a new version of it reaches every scene that uses it; `asset` is what the scene falls back on in tools that do not read characters. The body takes the character's skin look, spring settings and the outfit pieces it has off. `npm run preview -- --scene yuri` shows Yuri as the player.

In a world scene the engine's own body code animates her (shared clips, blink, mouth from an audio level). The companion layer's states, gestures, reactions and custom animations run in the studio only; see [known-limits.md](known-limits.md).

## Command line

```sh
npm run yuri3d -- character <project> list
npm run yuri3d -- character <project> new <asset> --name "Mia"
npm run yuri3d -- character <project> clone yuri --name "Yuri in winter" [--version 1]
npm run yuri3d -- character <project> version yuri --note "Softer skin shadow"
npm run yuri3d -- character <project> restore-version yuri --version 1
npm run yuri3d -- character <project> model yuri vrm.yuri-r21 --note "Revision 21"
npm run yuri3d -- character <project> delete mia
npm run yuri3d -- character <project> undelete <entry>
```

## For agents and hosts

The agent bridge has the same operations as the page: `character.list`, `character.get`, `character.version`, `character.create`, `character.save`, `character.saveVersion`, `character.restoreVersion`, `character.deleteVersion`, `character.clone`, `character.delete` and `character.restore`. [agent-api.md](agent-api.md) lists their parameters.

### Driving a companion

A host drives a character with **companion commands** and hears back through **companion events**. Both are defined in `packages/schema/src/character.ts` (`CompanionCommand`, `CompanionEvent`, protocol version `COMPANION_PROTOCOL_VERSION`). They are presentation only: none of them moves an actor in a world.

| Command | Does |
| --- | --- |
| `state` | `idle`, `listening` or `thinking` |
| `emotion` | A set of weighted emotions, such as `{ "happy": 0.8, "shy": 0.3 }` |
| `affection`, `personality` | Sets them |
| `say` | Speaks `text`. With `visemes` (times in seconds from a speech engine) the mouth follows them; without, the stage's voice speaks it |
| `stop` | Cuts her off, as when the user interrupts |
| `react`, `gesture`, `animation` | Plays a reaction, an arm gesture or a custom animation by name |
| `context` | Music (`bpm`, `energy`), a shared screen, face tracking, the user's expression |
| `outfit`, `look` | Takes a piece off or puts it on; changes look settings |

| Event | Means |
| --- | --- |
| `ready` | A stage has loaded the character |
| `state` | Her activity changed |
| `speechend`, `reactionend`, `animationend` | It finished, or was cut off or replaced |
| `milestone` | Affection crossed a threshold and she reacted |
| `rejected` | A command named something this character does not have; `reason` lists what there is |

With the studio open on a character:

```sh
curl -X POST -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8770/v1/companion.command \
  -d '{"character":"yuri","command":{"type":"say","text":"Hello! How was your day?","emotion":{"happy":0.7}}}'
curl -X POST -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8770/v1/companion.events -d '{"since":0}'
```

`companion.command` answers `NO_STAGE` when no studio page is open, because nothing would receive it.

### What YuriOS will connect to

Nothing of YuriOS is implemented. These are the parts it will use, and they are in place:

| Need | Part |
| --- | --- |
| One object per character that takes commands and reports events | `Performer` in `packages/adapters/companion/src/performer.ts` |
| A versioned message contract | `CompanionCommand` and `CompanionEvent` |
| A process-to-page channel | `CompanionRelay` in `packages/world-host/src/characters.ts`: commands out as a server-sent stream, events back by POST |
| Speech with timing | `say` with `visemes`, or `performer.say`, which a stage sets to its speech engine |
| Speech as sound only | `Companion.speakAudio(analyser)`, which reads the mouth from the sound |
| A stand-in for the AI | `MockBrain` in `packages/adapters/companion/src/mockai.js`: the file a real mind replaces |
| Per-character body, look and outfit | The character file, by ID |

The relay is reached today through the agent bridge, which is a development tool. A shipped connector (`adapters/host-yurios` in [SPEC.md](../SPEC.md) section 10) would hold a `CompanionRelay` itself and map YuriOS `avatar` events to commands.

## Where the code is

| Path | Holds |
| --- | --- |
| `packages/schema/src/character.ts` | The character file, versions, commands and events |
| `packages/authoring/src/characters.ts` | `CharacterStore`: the files on disk |
| `packages/world-host/src/characters.ts` | The `/characters/*` routes and `CompanionRelay` |
| `packages/adapters/companion/` | The performance layer. The `.js` modules are Yuri's viewer code and are not type-checked; `performer.ts`, `clips.ts` and `dress.ts` are |
| `apps/preview/studio.html`, `apps/preview/src/studio/` | The studio page |
| `tests/integration/character-studio.test.ts` | The checks, all without a browser |
