# Agent bridge

The bridge lets an agent build, play, observe and test a project through the running preview. It exists only in the preview (`npm run yuri3d -- play`). The headless `world` command and built games do not have it.

## Requests

```sh
curl -X POST -H "Authorization: Bearer $TOKEN" -H "X-Request-Id: move-1" \
  http://127.0.0.1:8770/v1/game.act -d '{"type":"MoveTo","actor":"player","x":2,"z":1}'
```

- **Address:** every operation is a `POST` to `/v1/<operation>` on loopback, with a JSON body of at most 64 KB. The preview prints its port and token as JSON on its first line.
- **Origin:** requests must come from a loopback origin or have none. A page elsewhere cannot call the bridge.
- **Request IDs:** a mutating request may carry an `X-Request-Id` header. A repeat of a recent ID returns the first result with `"duplicate": true` and does not act twice. The last 512 IDs are remembered.

Every response has the same envelope:

```json
{ "protocol": 1, "session": "world-…", "requestId": "move-1", "tick": 1234, "status": "ok", "result": { … } }
{ "protocol": 1, "session": "world-…", "requestId": null, "tick": 1234, "status": "error", "error": { "code": "INVALID_PARAMS", "message": "…" } }
```

The errors every operation can return:

| HTTP | Code | When |
| --- | --- | --- |
| 400 | `INVALID_PARAMS` | The body does not match the operation's schema. The message gives the first problems by path |
| 400 | an operation's own code | For example `NOT_PAUSED`, `NOT_FOUND`, `CONFLICT`, `GENERATOR_UNAVAILABLE` or `FUTURE_SAVE` |
| 401 | `UNAUTHORIZED` | The token is missing or wrong |
| 403 | `BAD_ORIGIN` | The request came from a page that is not on loopback |
| 404 | `UNSUPPORTED_OPERATION` | No such operation |
| 405 | `METHOD_NOT_ALLOWED` | The method was not `POST` |
| 409 | `NO_VIEW` | A capture needs a page open on the world |
| 500 | `INTERNAL` | A bug. The server log has the details |

Success means the command was accepted or done. It does not mean the game works: check with `game.observe`, `game.capture` and scenarios.

## Operations

`project.capabilities` lists every operation this bridge offers, with the protocol version and the limits on `game.step` and `game.input`.

### Project

| Operation | Body | Does |
| --- | --- | --- |
| `project.capabilities` | `{}` | Lists the operations and limits |
| `project.reload` | `{}` | Reloads the project from disk. If it fails, the old world keeps running |
| `project.edit` | `{ action, … }` | Edits project files as a transaction. See [Editing](#editing) |
| `world.build` | `{ build: [steps], preview?, label? }` | Building steps, as the world editor makes them. See [Building](#building) |
| `character.parts` | `{ actor }` | What a character wears, and the parts it could borrow from the project's other character models |
| `character.outfit` | `{ actor, hide?, wear?, preview? }` | Changes what a character wears, as the character page does. The body cannot be taken off or borrowed |

### Characters

A character is a VRM with its saved look, physics, outfit, animations and versions. [characters.md](characters.md) describes them.

| Operation | Body | Does |
| --- | --- | --- |
| `character.list` | `{}` | The characters, with their versions and the scenes that use them, and the deleted ones that can be restored |
| `character.get` | `{ id }` | One character's working copy |
| `character.version` | `{ id, version }` | One saved version |
| `character.create` | `{ name, asset, id? }` | A new character on a VRM asset of the project |
| `character.save` | `{ character }` | Replaces the working copy. `INVALID_CHARACTER` says which field is wrong |
| `character.saveVersion` | `{ id, note? }` | Keeps the working copy as the next numbered version |
| `character.restoreVersion` | `{ id, version }` | Makes a saved version the working copy |
| `character.deleteVersion` | `{ id, version }` | Deletes a saved version |
| `character.clone` | `{ id, name, newId?, version? }` | A new character that starts as a copy |
| `character.delete` | `{ id }` | Moves a character to `.yuri3d/deleted-characters`. `CHARACTER_IN_USE` names the scenes that use it |
| `character.restore` | `{ entry }` | Puts a deleted character back |
| `companion.command` | `{ command, character? }` | Sends a companion command to the open character studio. `NO_STAGE` when none is open, `INVALID_COMMAND` when it is not a command |
| `companion.events` | `{ since? }` | What the studio's character reported: `ready`, `state`, `speechend`, `reactionend`, `animationend`, `milestone`, `rejected` |

### Assets

| Operation | Body | Does |
| --- | --- | --- |
| `asset.generate` | `{ assetId, category, provider, prompt?, references?, seed?, maxSize?, budget?, … }` | Starts a generation job and returns it. `category` is `prop`, `texture` or `image`. `provider` is `comfyui`, `hunyuan3d` or `procedural` |
| `asset.status` | `{ job? }` | One job, or all of them, with stage and progress |
| `asset.cancel` | `{ job }` | Cancels a job and stops its process |
| `asset.rollback` | `{ asset }` | Returns an asset to its previous revision |
| `asset.import` | `{}` | Re-imports every asset from `sources.json`, and returns the report |
| `asset.add` | `{ file, id?, label?, category?, tags?, texture?, allowLarge? }` | Copies a `.glb`, `.vrm`, `.vrma`, `.png`, `.jpg`, `.webp` or `.svg` file, named by its absolute path, into `assets/runtime/imported/` and registers it, or refuses it and writes nothing. The ID comes from the file's name unless given, with `texture: true` making a picture a `texture.` asset. `allowLarge` takes a model over a prop's budget, such as a building. A file already in the project is refused as `DUPLICATE_ASSET` |
| `asset.describe` | `{ assets, label?, category?, tags? }` | Names, files and tags one or more assets for the editor's library. `null` clears a field. A category is up to four levels, such as `Furniture/Bedroom` |
| `asset.usage` | `{}` | `uses`: where each asset is named, as a file and an edit path. `materials`: where each material is painted. Unused ones are left out |
| `asset.delete` | `{ assets }` | Deletes assets nothing uses, keeping them in `.yuri3d/deleted`. If any is used, it refuses with `ASSET_IN_USE`, says where, and deletes none |
| `asset.deleted` | `{}` | The deleted assets that can be restored, newest first |
| `asset.restore` | `{ entry }` | Puts a deleted asset back, unless another asset has its ID or its file's place by now |

A generator that is not set up, not running or missing a model fails with `GENERATOR_UNAVAILABLE` and says what to do. Nothing changes.

One process at a time runs a project's jobs. It holds `.yuri3d/jobs/runner.lock`. While another process holds it, such as `tools/make-props.ts` generating for the same project, `asset.generate` and `asset.cancel` fail with `BUSY`, naming that process. Once that process has ended, the next request takes over the queue, with the jobs it left unfinished.

### Playing

| Operation | Body | Does |
| --- | --- | --- |
| `game.observe` | `{}` | The tick, actors, camera, what the player can use now, UI state, recent events, and performance: tick timing, dropped steps and the view's frame stats |
| `game.inspect` | `{ nav? }` | Debug state: every entity's components, events and, if asked, the navigation grid. Not what the player can see |
| `game.capture` | `{}` | Saves a screenshot of the open view as an artifact, with its camera, viewport and tick |
| `game.act` | `{ type, actor?, … }` | A gameplay command, under the same rules as the player's: range, paths, costs and cooldowns. Returns a request ID and its outcome |
| `game.input` | `{ keys, ticks?, look? }` | Holds movement keys (`forward`, `back`, `left`, `right` and `run`), for at most 600 ticks on a paused world |
| `game.pause`, `game.resume` | `{}` | Stops and restarts the clock |
| `game.step` | `{ ticks }` | Advances a paused world by up to 3600 ticks |
| `game.reset` | `{ seed? }` | Starts the scene again from its file |
| `game.checkpoint`, `game.restore` | `{ slot }` | Saves to and restores from a named slot, kept apart from the player's saves |
| `scenario.run` | `{ scenario }` | Plays `scenarios/<id>.scenario.json` on the running world, capturing pictures when a page is open |
| `artifact.list`, `artifact.read` | `{}`, `{ name }` | Lists and reads captures, saves and reports. `read` returns base64 |

`game.act` takes the commands a player's input sends. Those every scene has:

| `type` | Fields | Does |
| --- | --- | --- |
| `Move` | `actor, x, z, run?, facing?` | Walks in a direction, as held keys do, with `x` and `z` from -1 to 1. `0, 0` stops |
| `MoveTo` | `actor, x, z, run?` | Plans a path on the ground floor and walks it |
| `Stop` | `actor` | Stops walking |
| `Interact` | `actor, target, verb` | Uses a thing with one of its verbs, such as `call` on a lift button or `go to G` on a lift panel. It is queued, and walks into range first; a following `Move` cancels it |
| `QueueAction`, `CancelAction` | `actor, action` or `actor, actionId?` | Queues a `moveTo` or an `interact` behind what the actor is doing, or cancels one, or all |
| `ChooseDialogue`, `EndDialogue` | `actor, choice` or `actor` | Picks a numbered answer in a conversation, or leaves it |
| `SelectActor` | `actor` | Changes who the player controls |
| `SetTime` | `time, timeScale?` | Sets the clock, in hours, and how many game minutes pass each real second (0 holds it) |
| `SetWeather` | `weather, immediate?, cycle?` | Changes the weather over a while, or at once |

`game.observe` lists the commands of the packs the scene uses under `availableActions`. A lift reports its trips as `lift.arrived` events, with the stop's label and who rode.

## Editing

`project.edit` works on the running scene, `project.json` and the scene's content:

- `preview` and `apply` take `edits`, each a file `target` with `set`, `add` and `remove` operations on paths such as `models/#house/position`, or `build` steps.
- `undo` and `redo` step through this session's history.
- `read` returns a value at a path.
- `history` lists the labels.

A change is validated as the whole project would load, and the new world is built before any file is written. A change that fails at any step leaves the files and the world as they were. Each file is written whole, and is kept in `.yuri3d/backups` before its first change in a session. The result has a unified diff for each file. Undo refuses with `CONFLICT` if something else changed the file since.

## Building

`world.build` and `project.edit` with `build` take building steps:

| Step | Does |
| --- | --- |
| `room` | Four walls around a rectangle, with a floor and, unless `ceiling` is false, a ceiling |
| `wall` | One wall along the x or z axis |
| `opening` | A door or window in a wall |
| `floor`, `ceiling` | A polygon |
| `paint` | A wall side, floor or ceiling, from the material library |
| `material` | Adds or changes a material |
| `place`, `move` | Places a model at a point, scaled to a size and standing on the floor, with a collider, or moves or turns one |
| `remove` | Removes something |

All the steps in one call apply together, as one undo. The result names the IDs made. `preview: true` checks and diffs without writing. A change that leaves a room with no way in still applies, and the result's `warnings` name the floor.

The schemas are `BuildOp` and `EditCall` in `packages/schema/src/index.ts`.
