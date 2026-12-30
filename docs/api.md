# HTTP & event API

One process, one origin, port **8768**. Everything is same-origin JSON unless noted.

Direct loopback access without a configured token requires no credential. A non-loopback bind or
a reverse proxy requires a 32+ character `OWNER_TOKEN`. A configured token protects HTTP, SSE and
WebSocket routes on every bind. Browsers authenticate at
`/auth`; API clients send `Authorization: Bearer <token>`. Cross-origin browser requests and
WebSocket handshakes are rejected. Use an encrypted private transport such as Tailscale or SSH, or
put an authenticated TLS reverse proxy in front; the built-in server is plain HTTP.

All app factories enforce a streaming 48 MiB HTTP request-body ceiling. Oversized
`Content-Length` values or chunked bodies return JSON `413`; SSE responses and
WebSockets are not wrapped by this limiter. Interactive inference overload returns
JSON `503` with `Retry-After: 1`.

The topology is deliberately small: **one outbound event bus** carrying every host→frontend event
as typed JSON, and **one websocket** for audio, because sound is the only flow that's
bidirectional, binary and latency-critical. Everything else is a broadcastable fact, and facts
ride the bus.

## Two address spaces

The host owns `/` and the registry; each character's runtime owns the Part I routes. A character's
routes are reachable two ways:

| Form | Example |
|---|---|
| Per character | `GET /api/characters/yuri/health` |
| Via the **primary** character | `GET /api/health` |

The primary is the first enabled autostart character (else the first to start). The unprefixed
form is what keeps the single-companion install, the terminal client and the desktop window
working with no character in the URL. With nothing running it answers `503`; a request for a
character that isn't running answers `404`.

Websockets follow the same shape: `/ws/voice` and `/ws/characters/<id>/voice`.

## Host routes

| Route | |
|---|---|
| `GET /` | the character switchboard (`?desktop=…` redirects to the primary's sanctuary) |
| `GET /characters/{id}/sanctuary/` | redirects to her World, `/worlds/{wid}/?resident={id}`, moving her into a Skyreach first if she lives nowhere; `?desktop=1` serves her VRM body page instead |
| `GET /characters/{id}/live2d` | redirects to `/live2d/?character={id}` |
| `GET /studio/` | the card studio — `?character={id}` edits her, no parameter creates one |
| `GET /api/characters` | `{version, primary, characters: […]}`. Each row includes its registry creation time (`created_at`) so a reused id cannot inherit an old conversation shortcut. |
| `GET /api/connections` | named connection profiles; `secret_configured` says whether the key env var is set, `used_by` which characters pick it; `house_key`/`house_key_set` name the house's key for a profile on a house server's own address; `key_envs` names (never values) the `YURIOS_MODEL_API_KEY_*` keys set on the node |
| `PUT /api/connections/{name}` | validate and save a host-owned `{backend, endpoint, api_key_env}` profile; an optional write-only `api_key` is saved to `.env` as `YURIOS_MODEL_API_KEY_<NAME>` (always the profile's own); an existing key is chosen by `api_key_env` alone; retunes bound runtimes |
| `DELETE /api/connections/keys/{VAR}?profile={name}` | take a saved `YURIOS_MODEL_API_KEY_*` key out of `.env`; `profile`, if it pointed there, moves to no key of its own (the house's key on the house's address); 409 while another profile points at it |
| `DELETE /api/connections/{name}` | delete a profile no character uses (409 while one does) |
| `PUT /api/characters/{id}/connection/key` | give her connection profile a key from a picker refused for want of one: `{api_key}` (new, written as the profile's own `YURIOS_MODEL_API_KEY_<NAME>`, never echoed), `{api_key_env}` (one already on the node, by name) or `{house_key: true}` (none of its own: the house's key on the house's address); the address is untouched, every character on the profile is retuned, and with `provider` the answer carries `listing`, that listing asked again |
| `GET /api/connections/{name}/check?character={id}` | list that profile's server as she would reach it — `{provider, url, models, error?}`; `provider=` picks the server, else the house server the profile's url names, else her model's |
| `GET /api/characters/{id}/brain` | the character's effective brain connection and tuning settings |
| `PATCH /api/characters/{id}/brain` | save model/tuning overrides and her `reach_out` level (`reserved` … `yandere`, `""` = the house's) and apply them immediately; direct `endpoint`/`api_key_env` writes are rejected |
| `GET /api/brain` | the primary character's brain settings |
| `PATCH /api/brain` | save and immediately apply the primary character's brain overrides |
| `POST /api/characters/import` | `multipart/form-data`, the card PNG in `file` |
| `GET /api/cards?offset=&limit=` | the cards in the install's `cards/`, a page at a time: `{cards: [{file, name, creator, version, tags, note, blocks, thumb_v, error?}], total, offset, limit}` |
| `GET /api/cards/{file}/thumb?v={thumb_v}` | a small WebP of one shipped card, trimmed of any flat letterbox |
| `POST /api/cards/{file}/import` | import one shipped card, exactly as an upload of it — under review |
| `POST /api/characters` | create from a studio draft: `{draft, portrait?, character_id?}` → 201 |
| `GET /api/studio/template` | `{draft, sections, constitution_fields}` — a starting draft |
| `GET /api/characters/{id}/studio` | `{draft, provenance, grown, images, sections}` |
| `PATCH /api/characters/{id}/studio` | save a draft into the SOUL; one commit; restarts her |
| `POST /api/characters/{id}/studio/preview` | the card, report and privacy pane — no file |
| `POST /api/studio/optimize` | re-file a card with a model: `{draft, instructions?, model?, character?}` → `{draft, changes, notes, model, truncated, failed}`. **Proposes only** — nothing is written until the PATCH above. 502 with a readable reason if the model can't be reached or answers with nothing usable. Send `Accept: application/x-ndjson` to watch it instead (below) |
| `GET /api/studio/models?provider=&character=` | the optimize dialog's picker, same shape as `/api/models` but answered by the host, so it works for a character still under review |
| `POST /api/characters/{id}/export` | the card PNG, with export options in the body |
| `GET /api/characters/{id}/selfies` | `{selfies: [{name, url, bytes, taken_at}]}` |
| `POST /api/characters/{id}/portrait` | adopt a face: `{selfie}` or `{image}` (base64) |
| `GET /api/characters/{id}/profile` | `{settings: {…}}` |
| `PATCH /api/characters/{id}/profile` | edit; also accepts the review |
| `POST /api/characters/{id}/approve` | accept the review and start her: `{character, started, error}`. Optional body `{"hands": false}` starts her with her `hands` switch off |
| `PATCH /api/characters/{id}/loop` | `{"enabled": bool}` — her mind, live |
| `PATCH /api/characters/{id}/controls` | `{"mind"?, "utility"?, "dream"?, "hands"?, "notify"?}` — `mind` and `hands` apply live; `utility`, `dream` and `notify` restart her |
| `GET /api/characters/{id}/portrait` | PNG, `Cache-Control: no-cache` |
| `GET /api/characters/{id}/export` | her V2+V3 card PNG, as a download, with defaults |
| `GET /api/characters/{id}/selfies/{name}` | one saved photo |
| `GET /api/characters/{id}/journal?page=` | the diary index, 20 days a page, newest first: `{days: [{day, count}], page, has_more, total}` |
| `GET /api/characters/{id}/journal?day=` | one day's entries, newest first: `{day, entries: [{time, hers, text}]}` |
| `GET /api/characters/{id}/log` | the tail of her tick trace + tool audit, interleaved |
| `GET /api/characters/{id}/context-history` | `{context, history}` |
| `POST /api/characters/{id}/archive` | stop + move her root to `data/archives/`; writes `archive.json` so she can be restored |
| `GET /api/archives` | parked companions under `data/archives/` |
| `POST /api/archives/{name}/restore` | `{id?, start?}` — move her back onto the board |
| `POST /api/characters/{id}/clone` | duplicate the whole companion under a new id |
| `GET\|POST /api/characters/{id}/snapshots` | list her snapshots / take one (she is paused for the copy if running) |
| `GET\|DELETE /api/characters/{id}/snapshots/{name}` | download / delete one snapshot |
| `POST /api/characters/{id}/snapshots/{name}/restore` | `{mode: "new"\|"replace"}`. `replace` archives her first |
| `GET /api/snapshots` | every snapshot on the node, with `on_board` |
| `POST /api/characters/{id}/backup` | write a whole-character backup; answers a one-time `url` to fetch it |
| `GET /api/backups/downloads/{token}` | the backup file, once |
| `POST /api/backups/uploads` | raw `.zip` body, streamed to disk and read back whole against its checksums; answers what it holds and `verified: {checksums, files}`, restores nothing. A changed or damaged file is a 400 |
| `POST /api/backups/uploads/{token}/restore` | `{mode}`. An uploaded backup restores under review |
| `DELETE /api/backups/uploads/{token}` | forget an upload that will not be restored |
| `POST /api/characters/{id}/start` | start a reviewed, enabled character |
| `POST /api/characters/{id}/stop` | stop her runtime without archiving |
| `POST /api/characters/{id}/purge/prepare` | issue a high-entropy, short-lived, single-use deletion challenge |
| `DELETE /api/characters/{id}/purge` | permanently delete using `{"challenge":"…"}` in the JSON body; no query secret |
| `GET /api/onboarding` | First-run model state for local or owner-authenticated requests. Returns `{configured, model, character_id, character_created_at, boot_id, gpu, recommendations, checking, providers, download, local_models, space}`. `checking` is true while the graphics card is still being tried: ask again for the final recommendations. While choosing a model, `space` gives the available and required bytes as on the YuriCore card. Otherwise it is null. Hosted first run includes an activity plan with the revision, affected names and optional services. Hosted setup identifies the character by id and registry creation time. The creation time is null outside a host. Only a direct local first-run request can receive reuse offers in `local_models`. Include the offer’s `id` as `reuse_id` with the matching `model` on POST to reuse that file. Hosted rooms share setup progress. The `boot_id` is null on a standalone runtime. Each provider reports its saved `base_url` and `key_saved` where applicable. The key stays private. A GGUF transfer includes progress and retry fields alongside `{state, detail, model}` in `download` |
| `POST /api/onboarding` | local or owner-authenticated model choice: `{"model": "…"}`, or `{"provider", "model", "base_url"?, "api_key"?}` (a blank key keeps the saved one). Checks the connection with the typed address and key, saves the house selection and its connection lines, starts a GGUF download when applicable (409 while one is running), and answers `{ok, model, state, detail, restart_required: true}`. The hosted first-run panel sends `X-YuriOS-Boot-ID` with the choice and includes an activity object with revision, mode and allow as for the activity route. If a profile changes a model, server or credential, 409 returns `detail.message` and `detail.review` with the house and companion labels, permission options and a token. Show these choices and ask again before either connection is checked. Supply the token as `activity.token` alongside the new choices. A successful save returns `activity.revision` for a second choice. An old revision returns 409. A stale boot returns 412 and leaves settings unchanged. The panel then waits for `state: ready` and calls `POST /api/house/restart` itself (SPEC §11.3.4) |
| `POST /api/onboarding/models` | local or owner-authenticated: `{"provider", "base_url"?, "api_key"?}` → what that server lists, as `GET /api/models` answers; writes nothing |
| `GET /api/house/checkpoints` | the Checkpoints page: `{key_configured, token_configured, sources, folder, current, hosted_model, backend, catalog, local, free_bytes, downloads, families}`. `catalog` is the cached list of both sites (`null` before the first fetch): `models`, `errors`, `stale` and `stale_sources` (older than a day). Each card carries its `origin`, `status`, `note` and `variants` (every weights file, the recommended one first, with a `mirror` where Hugging Face has the same file). Never calls either site |
| `POST /api/house/checkpoints/refresh` | list both sites again, or `?source=civitai\|huggingface`, and cache it, keeping what searches and links found; 502 if none can be listed |
| `POST /api/house/checkpoints/search` | `{"query": "…", "source"?: "…"}` → `{query, found, added, errors, catalog}`; asks both sites, or one, and folds the answer into the cache |
| `POST /api/house/checkpoints/link` | `{"link": "…"}` — a Hugging Face model, or one file of it → `{id, name, file, catalog}`; 422 with the reason when her camera can't load it |
| `PUT /api/house/civitai-key` | `{"key": "…"}` writes `CIVITAI_API_KEY` to `.env`; `{"key": null}` removes it |
| `PUT /api/house/huggingface-token` | `{"key": "…"}` writes `HF_TOKEN` to `.env`; `{"key": null}` removes it |
| `GET /api/house/checkpoints/downloads` | `{downloads: [{version_id, file, total, done, state, error, verdict, speed}]}`, polled while one runs |
| `POST /api/house/checkpoints/downloads` | `{"version_id": …, "file"?: "…", "mirror"?: true}` — fetch the recommended file of a cached version, or another of its `variants`, or its copy on Hugging Face; the address, size and checksum come from the cache, never the request |
| `DELETE /api/house/checkpoints/downloads/{file}` | stop one and delete its `.part` |
| `GET /api/house/selfie-ratings` | Optional `?model=` checkpoint filename or hosted id. Returns the effective rating rows, source and inherited rows. Omit model for house defaults |
| `PUT /api/house/selfie-ratings` | Local owner only. `{model, ratings}` replaces one list with ordered `{tag, meaning}` rows. Use an empty model string for house defaults and `null` ratings to reset that scope |
| `GET /api/house/checkpoints/prompts/{file}` | positive quality and negative fields for a usable local checkpoint, with house overrides and inherited values |
| `PUT /api/house/checkpoints/prompts/{file}` | `{quality_positive, base_negative}` strings for that filename only. An empty string restores inheritance |
| `POST /api/house/checkpoints/use` | `{"file": "…"}` — check the file's header and set `SELFIE_LOCAL_MODEL` (and `SELFIE_BACKEND=diffusers` if needed); `restart_required: true`. `{"file": null}` stops using the current one and keeps the file |
| `DELETE /api/house/checkpoints/files/{file}` | delete a checkpoint, and any partial download of it, from the folder → `{deleted, freed_bytes, restart_required}`; 409 for the one her camera is set to or one still downloading |
| `GET /api/house` | `{boot_id, restartable, why_not, folders, installation}` reports whether the supervisor can restart YuriOS. Direct local callers receive `folders` with `{root, data}` and `installation` with `{kind, version, program, uninstall}`. Both are null for other callers. Owner or loopback |
| `GET /api/house/models` | Direct local only. Returns `{boot_id, cache, files, available}`. Recorded GGUF files include a selection ID, model, bytes, sharing, uses, `refused` and any removal block. Refused files are excluded from local reuse offers. |
| `POST /api/house/models/reuse` | Direct local only. Send `{boot_id, id, model}` from the list to register a checked hard link without changing the selected model. |
| `POST /api/house/models/remove` | Direct local only. Send `{boot_id, id}` after confirmation. Returns `{removed, shared}` or 409 if the selection changed or is protected. |
| `POST /api/house/open-data-folder` | Direct local access only. Send `{}` with no query parameters to ask the host file manager to open the installation folder. Returns `{ok: true}` on handoff or 503 if no opener could start. |
| `GET /api/house/storage` | Direct local access only. Measures file sizes on demand. Returns `{bytes: {models, conversations, media, backups}, partial}`. A true `partial` indicates unreadable entries. Returns 409 during another scan. |
| `POST /api/house/quit` | Direct local access only. Send only `{"boot_id": "…"}` from the current house. Returns `{stopping: true}` after asking the supervisor to stop. Returns 409 for a stale page, an unmanaged run or a pending shutdown, and 503 if the supervisor could not be signalled. |
| `POST /api/house/restart` | restart the whole node; `409` when nothing would start it again (foreground or desktop-window runs). Answers `{restarting, boot_id}` — poll `GET /api/house` for a new `boot_id`. Duplicate requests during the same restart get the same answer. Returns 409 if quitting or 412 if the optional `X-YuriOS-Boot-ID` header names another boot |
| `GET /api/house/mcp-servers` | `{configured, path, exists, servers, error, locked}` — the third-party MCP servers file, with secret-looking `env` values masked. `locked` is `null`, or `{why, instead, unlock, risk}` when this caller may look and not change; then every `env` value and secret-looking argument is hidden too |
| `PUT /api/house/mcp-servers` | `{servers}` — validated and written whole; a masked value keeps the saved secret. `restart_required: true`. **Direct local only** unless `REMOTE_HOST_COMMANDS` is on; the 403 says why and how to unlock |
| `POST /api/house/mcp-servers/test` | `{name, server}` — spawn that one entry, list its tools, close it: `{ok, tools}` or `{ok: false, error}`. Direct local only, as above |
| `POST /api/house/support-bundle/preview` | Owner or loopback. Prepare an in-memory snapshot and return `{preview_id, summary, files}` with no caching. Each filename maps to redacted plain text. A newer preview replaces it after which the old ID cannot save. Expires after ten minutes. |
| `DELETE /api/house/support-bundle/preview` | Owner or loopback. Send `{preview_id}` to discard the matching preview without writing a ZIP. |
| `POST /api/house/support-bundle` | Send `{preview_id}` to save the exact reviewed contents once. An invalid or expired preview returns 409. With no body, prepare a fresh report. Both forms write a redacted support bundle into `.yurios/support/` (SPEC §36.7) and answer `{filename, size, folder, url}`. Returns `409` while writing or if the timestamp is taken. Keeps the newest five page bundles and preserves CLI archives. Sends nothing. Owner or loopback |
| `GET /api/house/support-bundle/{name}` | fetch a bundle by its `yurios-support-<stamp>.zip` name. Other names and symbolic links return `404`. Owner or loopback |
| `GET /api/house/update` | the Program panel (SPEC §45.8): `{version, commit, packaged, target, program, can_update, state, busy, previous, rollback_needs_data, snapshots}`. Owner or loopback |
| `POST /api/house/update/check` | fetch and verify the signed release manifest and answer what is offered: `{current, verdict, release, artifact}`, with `verdict` one of `newer`, `current`, `older`, `no-artifact`. Installs nothing. `409` in a source checkout, `502` with the reason when the check fails. Owner or loopback |
| `POST /api/house/update/install` | start `yurios update install --yes` as a process of its own, which stops and restarts the house. `409` while an update runs or when the program isn't an AppImage. Owner or loopback |
| `POST /api/house/update/rollback` | start `yurios update rollback --yes`, with `{"restore_data": true}` to restore the pre-update snapshot too. `409` while an update runs. Owner or loopback |
| `GET /api/house/update/events` | `.yurios/updates/state.json` as it changes: SSE `data:` lines `{type: "update", state, busy}`, the first at once. Owner or loopback |
| `GET /api/house/activity` | Owner or loopback. Boot, revision, persistent pause, quiet expiry (epoch seconds), and each reviewed companion’s token, routes, mode, choices, review state and local attempt counts (§44.6). |
| `POST /api/house/activity` | Send `boot_id` and `revision` plus either `action` (pause, resume, quiet, unquiet) or `id`, `token`, `mode` (chat, remember, independent) and `allow` (a list drawn from replies, reply_tools, memory, summaries, embeddings, autonomy, notify, tools, images, research, voice). Returns the new snapshot. Refresh on 409. Changing part of her setup voids the choices that rest on it and sets `review` (§44.6). |
| `GET /api/house/background` | the house's background lane (SPEC §44): `{slots, held, running, queued}`. Each job carries `id`, `character`, `name`, `what`, `rank` (`asked for`, `her own`, `maintenance`), `queued_at` and `started_at`; a waiting one also has `position` and `reason`. Owner or loopback |
| `GET /api/house/background/events` | SSE: the same snapshot as a `background` event on connect and on every change. Owner or loopback |
| `POST /api/house/background/{id}/cancel` | set a waiting job aside for an hour; answers the new snapshot. `409` once it has started or finished. Owner or loopback |
| `GET\|PUT /api/house/selfie-overlay` | the house's selfie template overlay (`SELFIE_TEMPLATES_EXTRA`) as `{text}`, with its `slots`; a PUT that would not parse is `422` |
| `GET /api/tray` | `{state, detail}` — whether her tray icon is up, and if not, why |
| `PUT /api/characters/{id}/tags` | `{tags: […]}` — her user-defined tags, written to the registry, `card.json` and `soul.yaml` without restarting or approving her |
| `POST\|DELETE /api/characters/{id}/desktop` | float her on this machine's desktop, or close that window: `{id, opened, already_open}` / `{id, closed}`. **Direct local only** — the window opens on the host's screen. `409` while she is under review or not running |
| `GET /api/characters/{id}/selfies/{name}/thumb` | a small WebP of one selfie, for the face picker |
| `GET\|PUT /api/characters/{id}/setting` | where she is (`vault/world/setting.md`): `{setting}`. A PUT saves your words as authored, commits at once, and reaches her next prompt with no restart; `""` deletes the file so a fresh one is derived at her next start, and a body without `setting` is a `422` |
| `POST /api/characters/{id}/setting/derive` | `{model?}` → `{setting, model}` — a better *where she is*, written from her card by the utility model. Proposed, never saved; `502` when the model has nothing |

### Signing in

| Route | |
|---|---|
| `GET /auth?next=` | the owner-token form. A single-use `?code=` (the pairing link and QR, and the tray's links) signs the browser in with a session cookie and redirects to `next`. `?token=` still works, but nothing hands it out |
| `POST /api/auth/session` | `{token, next?}` (JSON or form) → the session cookie; `401` for a wrong token, `429` when rate-limited |
| `POST /api/auth/sign-in-code` | an owner-authenticated, **direct-local** caller mints a single-use, 60-second sign-in code — how the tray opens a signed-in browser without putting the token in its history |

### Pages

| Route | |
|---|---|
| `GET /settings/` | the house settings page |
| `GET /help/` | the help pages: this `docs/` folder as shipped with the running program, rendered to HTML. `GET /help/{page}` is one page (`/help/cli` for `cli.md`), `GET /help/img/{file}` its pictures. Links between pages stay inside `/help/`, and a link that leaves `docs/` stays text. Raw HTML in a page is escaped, and the pages run no script. The tray's and the switchboard's Help open it (SPEC §45.7) |
| `GET /characters/{id}/text/` | her text room — no WebGL ([Bodies](bodies.md#the-text-room--no-body)) |
| `GET /characters/{id}/mind/` | her mind debug page ([below](#the-mind-debug-page)) |
| `GET /worlds/{wid}/?resident={id}` | a World's page; a stopped World shows the **Start & Enter** gate |

### Bodies

| Route | |
|---|---|
| `GET /api/bodies` | the body library: every VRM and Live2D rig the node has |
| `POST /api/bodies/{kind}` | multipart `file` — add a `vrm` (a `.vrm`) or a `live2d` rig (its folder, zipped); checked before it is kept. `400` with the reason |
| `DELETE /api/bodies/{kind}/{body_id}` | take one out of the library; whoever wore it goes back to the default |
| `GET /api/bodies/vrm/{body_id}.vrm` · `GET /api/bodies/live2d/{body_id}/files/{path}` | the files themselves; a rig's files are served sandboxed, by an extension allowlist |
| `GET\|PUT /api/characters/{id}/body` | what she wears: `{backend?, vrm?, live2d?}`, each optional; an id the library does not know is `400`. A new VRM is put on in her open rooms at once |
| `GET /api/characters/{id}/config` | the Live2D room's question — `{avatar_model, avatar_model_url, avatar_available, runtime_ready}` from her record and the library |
| `POST /api/live2d/runtime` | fetch what the default Live2D body lacks (`{fetched}`); concurrent callers share one download. Owner or loopback; `502` with the reason |

### Her modules: night jobs, skills, camera

These are the host's, so they work with her stopped. Each write commits to her Vault.

| Route | |
|---|---|
| `GET /api/characters/{id}/dream-jobs` | `{jobs: [{name, front, text, builtin}], kinds, builtins, running}` — her job files on disk |
| `PUT /api/characters/{id}/dream-jobs/{name}` | `{text}` — the whole file, validated; `422` with the shape of one that would work |
| `DELETE /api/characters/{id}/dream-jobs/{name}` | remove it; `reverted: true` when a builtin goes back to its shipped prompt |
| `GET /api/characters/{id}/dream-jobs/export` | every job file, as one zip |
| `POST /api/characters/{id}/dream-jobs/import` | multipart `files` (`.md` or zips of them), `overwrite?` → `{imported, skipped, refused}`; each file stands alone. Size, count and expansion limits apply (`413`) |
| `GET /api/characters/{id}/skills` · `GET …/skills/{name}` | her skills, and one `SKILL.md` as `{folder, text}` |
| `PUT /api/characters/{id}/skills/{name}` | `{text, create?}` — write one `SKILL.md` |
| `DELETE /api/characters/{id}/skills/{name}` | remove a skill folder |
| `GET /api/characters/{id}/selfie-templates` | `{book, source, slots, shipped}` — her scene library (`source` is `character` or `shipped`) |
| `PUT\|DELETE /api/characters/{id}/selfie-templates` | `{book}` — save hers (at least one row); `DELETE` throws hers away and she uses the shipped one |
| `GET /api/characters/{id}/selfie-templates/export` | her library as YAML |
| `POST /api/selfie-templates/parse` | `{text}` — a YAML library as the studio's rows, for an import; refuses what the camera would |
| `POST /api/characters/{id}/selfie-prompts/preview` | owner selfie fields with optional rating (auto, off or configured tag), returns prompt, negative, template and plan without rendering. Automatic rating uses the running character’s chat model |
| `POST /api/characters/{id}/appearance/preview` | `{utility?: boolean}` extracts a candidate identity, locally unless explicitly sent to the configured utility model |
| `PUT /api/characters/{id}/appearance` | `{revision, identity, negative}` applies a reviewed identity to an unchanged generated file |
| `GET /api/characters/{id}/selfie-prompts` | the camera's wording layers (`house` and `her` editable), the fields, architectures and the resolved `effective` prompt |
| `PUT /api/characters/{id}/selfie-prompts` | `{scope: "her"\|"house", profile}`; `DELETE …?scope=` resets that layer |

### Worlds

Host routes (SPEC §40.6); the design is in [World engine](world-engine.md).

| Route | |
|---|---|
| `GET /api/worlds` | every World with its live state (`STARTING`, `RUNNING`, `STOPPED`, `CRASHED`) |
| `POST /api/worlds` | `{name, preset?, clock_mode?, fixed_hour?, autostart?, start?, max_active_residents?, id?}` — create one from a preset (`new-york` if none) |
| `GET\|PATCH\|DELETE /api/worlds/{wid}` | one World; `PATCH` takes `name`, `clock_mode`, `fixed_hour` and the like |
| `POST /api/worlds/{wid}/start` · `POST /api/worlds/{wid}/stop` · `POST /api/worlds/{wid}/restart` | its Node process |
| `POST /api/worlds/jobs` · `GET /api/worlds/jobs/{job_id}` | create a World as a background job — `{kind, name, preset?, lat?, lon?, radius?, …}` for a city preset, a real place or a template — and follow it |
| `GET /api/worlds/events` | the house-level SSE stream for Worlds (below) |
| `GET\|PUT /api/worlds/{wid}/residents` | who lives there |
| `PUT /api/characters/{id}/residence` | `{world, unit?}` — move her; `""` for no World. A unit is named within one World, and an unknown one is `409` |
| `POST /api/characters/{id}/home` | give her the default home (a Skyreach) if she lives nowhere; answers the World her room opens on |
| `POST /api/worlds/{wid}/arrive` | `{actor_id?, unit_id?}` — put your walking avatar at a resident's door |
| `POST /api/worlds/{wid}/focus` | `{actor_id}` — focus a resident in the running World |
| `GET /api/worlds/{wid}/assets/providers` | which generators can run here (ComfyUI, the built-in forge fallback, TRELLIS) and why not |
| `POST /api/worlds/{wid}/assets/generate` | `{assetId, category?, provider?, prompt, seed?, references?, size?}` — a texture or prop, as a job; `503` when generation is unavailable |
| `GET /api/worlds/{wid}/assets/jobs` · `…/jobs/{job_id}` · `POST …/jobs/{job_id}/cancel` | follow or cancel those jobs |
| `GET /worlds/{wid}/world/{path}` | the World's static files, proxied from its Node process |
| `WS /ws/worlds/{wid}/view` | the view, proxied with bounded, coalescing queues; one tab at a time holds the walking avatar's input lease |
| `WS /ws/worlds/{wid}/audio` | spatial speech for the residents near your avatar |

`/api/worlds/events` carries `world` (one World's state; sticky per World), `world_lifecycle`
(its process: started, stopped, `scene_changed`, …), `world_removed`, `world_job` (creation jobs)
and `world_asset_job` (generation jobs). It is the house's bus, separate from each character's
`/api/events`.

`/api/house/background/events` also carries `activity_settings` with the new revision. Read the activity snapshot again after this event or reconnection. It still carries `background`: the lane's whole snapshot (SPEC §44),
sticky, on connect and on every change.

A character summary looks like:

```json
{
  "id": "yuri", "name": "Yuri", "description": "…", "creator": "", "tags": [],
  "state": "engaged", "runtime_state": "ready", "error": null,
  "enabled": true, "review_required": false, "loop_enabled": true,
  "loops": {"mind": true, "utility": true, "dream": true, "hands": true},
  "hands": {"enabled": true, "available": false},
  "notify": {"enabled": true, "available": true},
  "unread": 0,
  "model": "lm_studio/…", "voice": "kokoro", "connection_profile": "default",
  "body_backend": "vrm", "body_model": "",
  "portrait_url": "/api/characters/yuri/portrait",
  "context": {"used": 4211, "limit": 32768, "exact": true},
  "activity": "engaged"
}
```

### Watching an optimisation

`POST /api/studio/optimize` re-files a card in three sequential calls to a model,
which on a local one is minutes. Send `Accept: application/x-ndjson` and it
answers with one JSON object per line as the run happens:

```
{"event":"pass","state":"start","index":1,"total":3,"name":"persona","label":"who she is"}
{"event":"pass","state":"retry","index":1,"total":3,"name":"persona","label":"who she is"}
{"event":"pass","state":"done","index":1,"total":3,"name":"persona","label":"who she is","fields":["identity","history"]}
…
{"event":"done","result":{"draft":{…},"changes":[…],"notes":"…"}}
```

The last line is always `done` or `error`. The status is 200 before the first
pass has run, so a failure arrives as `{"event":"error","message":…}` rather than
as a code — the same sentence the JSON route would have put in `detail`. Closing
the connection cancels the run. Everything else about the endpoint is unchanged:
without that Accept header it answers with the single object above.

Errors use a non-2xx status with `detail` in the body.

A refused export is the one place `detail` is an object rather than a string, because the client
has to act on it — see [Characters → When the export refuses](characters.md#when-the-export-refuses):

```json
{"detail": {"detail": "…why…", "code": "review_required",
            "surface": "vault/soul/USER.md", "field": "",
            "overlaps": [{"surface": "…", "excerpt": "…", "hard": false, "overridable": true,
                          "where": [{"field": "soul/PERSONA.md", "line": 12,
                                     "before": "…", "match": "…", "after": "…"}]}]}}
```

`code` is one of `leak` (a credential — never overridable), `review_required` (re-send with
`{"acknowledged": true}` once a human has read the passages), `manifest`, `validation` or
`invalid`. Each overlap's `where` lists the places it landed in the card (up to eight): the
field, the line within it, and the card's own text either side of `match`. A credential's
`excerpt` and `match` are `[redacted]`.

## Runtime routes

### Conversation

| Route | |
|---|---|
| `POST /api/chat` | `{text, session_id?, channel?, client_id?, image_id?}` → `{session_id, user_message, message, active_selfies}`. Mirrors the voice route minus audio; `telegram` is a reserved origin |
| `POST /api/chat/cancel` | `{client_id, selfie_ids?}` → cancel that browser turn and its correlated camera work |
| `POST /api/chat/resend` | `{id, session_id?, client_id?, channel?}` → send a line of yours that got no reply again: a fresh turn at the bottom, the old line removed as the new one is drawn; answers as `/api/chat`. 409 for an answered line |
| `POST /api/chat/discard` | `{id}` → delete a line of yours that got no reply, from the conversation and every room (`message_removed` event). 409 for an answered line |
| `POST /api/regenerate` | `{id, client_id?, channel?}` — another reply in place of her last one (SPEC §39.2). It streams as `draft` like any reply and lands on her line as a `swipe` event; answers with the line as it now stands. `409` for any line but her last reply, `404` for an unknown id |
| `POST /api/swipe` | `{id, swipe}` — make reply number `swipe` (from 0) the one that stands on her last line, as the ‹ › on it do (SPEC §39.3). Nothing is generated; publishes `swipe` |
| `GET /api/reasoning/{key}` | `{text}` — one reply's reasoning, fetched only when its disclosure is opened; `404` once it is gone (`SAVE_CHAT_REASONING=false` keeps only the latest 100) |
| `POST /api/greeting` | `{session_id?, channel?}` → `{session_id, message}`. She speaks first: the voice route greets on connect, a text client asks. Committed `proactive`, never persisted. A new `session_id` is **not** an arrival if another viewer is already in the room, or if the last one left within 60 s (`GREET_REJOIN_S`) — the skip still marks the session greeted (`message: null`) so a flap does not fire again. The first-ever call plays her cold open |
| `GET /api/history?limit=&before=` | `{messages, has_more}`, oldest first, `Cache-Control: no-store`. A hosted room also includes `character_created_at` when known on requests without `before`. No arguments is the end of the conversation (100 entries) — the catch-up window a reconnecting page asks for. A page *opening* asks for `limit=6`, the same six the walk-back control loads, so one earlier line is enough to offer it. Either way it survives a restart: the ring is seeded from `<vault>/state/conversation.jsonl`, the one log the chat column and the §7.1 window are both read from. `before=<message id>` is the `limit` entries just *older* than that one — the walk back at the top of the column, six a press. `limit` is capped at 200 |
| `POST /api/rate` | `{id, thumbs}` → `{rating: {id, thumbs}}`. 👍 (`1`) or 👎 (`-1`) on one of her replies, by the transcript id the page drew; `0` takes it back. Appends to `corpus/ratings.jsonl` under the reply's corpus id and publishes a `rating` event. `404` for a line the conversation does not hold, `409` for one with no corpus record (a greeting, a reach-out, a selfie, your own line) |
| `GET /api/inbox` | `{entries, unread}`, `Cache-Control: no-store` — what she reached out about while the room was empty, oldest first. `?all=1` includes what has already been seen |
| `POST /api/inbox/read` | `{marked, unread}` — everything pending has now been seen. Owner-gated |

A history row of hers with a corpus record behind it carries `rateable: true`, plus `thumbs`
when a rating stands on it; only those lines may offer 👍/👎 (SPEC §37). A text reply is drawn
before its turn is filed, so it gains `rateable` through a `rating` event a moment after its
`message`; a voice reply's `message` carries it already. The ratings are training data for
`scripts/export_corpus.py` — she never sees them.

`image_id` sends a picture with the line (SPEC §35) — the id `POST /api/uploads` answered with,
never the bytes. `text` may be empty when one is attached. An id that no longer resolves is a
`404` rather than a turn with the words alone, and a model that cannot be sent pictures answers
`409`. See [Models](models.md#can-she-see-pictures).

`/api/history` is an in-memory ring **seeded from** `<vault>/state/conversation.jsonl` at boot, so
the catch-up window survives a restart. The inbox is a separate file, on disk, of lines she
started into a room that may have been empty. A page opening merges the two by message id and
shows what it has not seen under a *while you were away* rule, then marks it read — being in her
room is the acknowledgement, so there is no per-entry dismiss. See [The mind](mind.md) and
[Channels](channels.md#desktop-notifications).

Text turns from all channels serialise on one lock. HTTP text and session fields are
bounded, and each character admits one active HTTP turn plus two waiters; further
turns receive the retryable `503` response above. Typed WebSocket text is capped at
16 KiB and session IDs at 128 bytes.

### The event bus

`GET /api/events` — Server-Sent Events, one `data:` line per event.

On attach you get `hello`, then a replay of sticky state (last-write-wins), then live
events. The stream pings while idle and ends itself on shutdown, so an open tab never holds Ctrl+C
hostage. **A chat room attaching counts as presence**: it posts `user_present` to the mind, and
the last room or live-CLI detach posts `user_absent`. Telegram, notify, and the mind debug page
(`?presence=0`) drain the same bus and are not viewers — `/api/health`'s `viewers` is the room
count, not every hub subscriber. The text room attaches with `?body=0` so it is company without
claiming a body on a screen.

| Event | Payload |
|---|---|
| `hello` | `{character: "<name>"}` |
| `capabilities` | `{image_input, detail}` — whether her model can be sent a picture; sticky, and re-published when the model is swapped |
| `message` | a chat entry — including `image_url` selfies, the originating `channel`, and `unheard` on a line she started into a room that may have been empty. Two roles are records rather than lines: `tool` (a hand she used) and `ask` (something waiting on you — a block stage parked for your OK or an edit she queued — carrying `ask: {kind: "block"|"edit", ref, …}`) |
| `rating` | `{id, thumbs}` — one of her replies was rated (`0`: taken back), or a text reply was just filed and can now be rated |
| `memory` | reload the character’s current memory or requests. A manual change carries a revision and no private wording |
| `gallery` | a picture was scored (`{action: "rate", image, score, by, at}`) — so a second open room stops showing the old number |
| `draft` / `draft_cancel` | streaming sentence drafts |
| `unanswered` | `{id}` — her turn on a line of yours broke before it committed; the line stays, with resend and delete |
| `message_removed` | `{id}` — a line of yours that got no reply was deleted or sent again; take it off the column |
| `avatar` | expression, gaze, posture, visemes, `rain` — the puppet lane |
| `journal` | a new `[she]` journal line |
| `mind` | activity/budget/goal updates for the inner-life tab |
| `budget_spent` | `{date, spent_tokens, daily_tokens, recent_hits}` — fired when her daily thinking budget (`MIND_DAILY_TOKENS`) crosses 100% |
| `timers` | complete `{timers: [{id, label, due}]}` pending-countdown state, with `every` on one that repeats; sticky and re-published on add or landing |
| `context` | current `{used, limit, limit_source, reserve, exact, pct}` context-meter snapshot; sticky |
| `selfie_status` | `{id, state, client_id?}` for asynchronous camera work: `started`, `done`, `cancelled`, or `error` |
| `selfie_progress` | `{id, noun, phase, label, started, client_id?, step?, steps?, percent?, eta_s?}` — what her camera is doing about a picture bound for the chat, and how long is left when it can tell; sticky until the picture lands, fails or is stopped |
| `workspace` | a desk file was written (`{action: "write", path, …}`) |
| `shelf` | a document was added to her shelf (`{action: "add", name, bytes, replaced, unchanged, passages, calls, digested, chars}`) |
| `block` | a block ran or was changed: a run's `{name, lane, values, moved}`, a person's edit `{name, change, by: "you"}` — the inner-life panel and the mind page redraw on it |
| `ask_settled` | `{id, answer: {outcome: "yes"\|"no"\|"gone", at, …}}` — an `ask` row stopped waiting; every room redraws it as what you answered |
| `swipe` | her last line as it now stands — `text`, which reply of how many (`swipe`, `swipes`), whether it can be asked again, and the rating on *this* reply — after a regenerate or a swipe |
| `reasoning` | a reply's reasoning as it streams, for the disclosure under her line (`again` set on a regenerate) |
| `typing` | `{on}` — she is composing a reply; sticky |
| `busy` | `{on, label, detail?}` — her model is occupied (loading, downloading, another turn), and with what; sticky |
| `connection` | `{state, busy, links, detail, fallback}` — whether her model's server answers; the banner in every room follows it. Sticky ([`GET /api/connection`](#health-and-boot)) |
| `brain` | `{chat_model, chat_device, chat_thinking}` — the model she runs on and where; sticky, re-published when it is swapped |
| `reply_length` | `{level, levels}` — her reply-length setting (SPEC §38); sticky |
| `style` | `{}` — conversation controls changed; refetch `GET /api/memory/style` |
| `activity` | `{id, revision}` — a Together activity changed; refetch it |
| `goal_question` | `{id, settled?}` — a question waiting on you was asked, or settled; refetch `GET /api/mind/questions` |

Publishes are non-blocking (a stalled client loses events, never blocks the publisher) and
thread-safe.

`GET /api/notifications` is a second, much smaller stream, present only when `NOTIFY_ENABLED` is
on (`404` otherwise, so a client stops asking). It carries `{type: "notify", character, title,
body, message_id, kind}` for `unheard` lines and nothing else, and the Electron desktop shell
reads it. **Attaching does not count as presence** — that is the whole reason it is not
`/api/events`. A shell sits in the tray for hours, and presence there would make her believe you
were in the room permanently, which would suppress the very reach-outs the stream exists to
deliver.

### Audio

`WS /ws/voice` — the audio-only socket.

- **Up:** binary mic PCM, plus `hello` / `endpoint` / `bargein` / `text` control frames. A `text`
  frame may carry `image_id` (from `POST /api/uploads`) — the id, never the bytes, which is what
  keeps a picture turn on the path that has TTS on the end of it.
- **Down:** `session`, `warming`, `ready`, `processing`, `filler` / `audio` (base64 PCM plus the
  sentence text, for visemes), `speaking` / `spoken` (a replayed line was accepted, or why it
  wasn't), `done`, `cancelled`, `error`. `ready` means the voice stack is available;
  `processing` includes the accepted turn's optional `client_id`.

Turn expressions are re-routed onto the event bus, so the face has exactly one lane.

Opening this socket is what loads her voice, and closing the last one frees it (see
[voice](voice.md#when-she-loads-it)): the first client into a cold room gets a `warming` frame and
waits ~20 s for the models rather than being answered by a stand-in.

### Health and boot

| Route | |
|---|---|
| `GET /api/health` | what's actually wired: character, channels, voice (loaded/listeners/stt/tts/vad), tools, mind, activity, selfies, `image_input` (+ `image_input_detail`), viewers, context |
| `GET /api/boot` | the startup board the enter gate polls: each service pending → loading → ready/failed/skipped, with timings |
| `GET /api/context` | `{used, limit, exact}` — prompt tokens against the window |
| `GET /api/connection` | the `connection` event's snapshot, for a caller not holding the stream |
| `POST /api/connection/check` | ask her model's server again, now |
| `POST /api/connection/start` | start her local model server (LM Studio through `lms`, or `ollama serve`), as the banner's button does. Owner or loopback |

`degraded` lists what is wrong with her in words, including anything she cannot save to disk
(`her state is not being saved: …`) and a voice backend that could not load; `ok` is false while
it has an entry.

Backends degrade rather than fail, so `/api/health` is where "why is she silent / why won't she
set a timer?" gets answered without reading logs.

### Memory

Use the room’s character prefix and send its session ID in `X-Room-Session` for reply and
session requests. See [Review a character’s memory](memory.md) for scope and retention.

| Route | Purpose |
|---|---|
| `GET /api/memory` | Snapshot with `revision` and `items`. Use `?id=` for evidence or `?message=` for chat context. |
| `GET /api/memory/style` | Owner's effective settings, lasting values, options and active overrides. |
| `POST /api/memory/style` | Send `scope` and a map of `values`, or `{"dismiss":"<id>"}`. Use `expires` for `until` and `confirm: true` for `always`. Lasting reply length uses `PATCH /api/brain`. Refresh on `style`, `memory` and `reply_length` events. |
| `GET /api/memory/requests` | Active requests for the session and timed requests for this character. |
| `POST /api/memory/preview` | Show the impact of a proposed action. |
| `POST /api/memory/apply` | Submit the same JSON after review. A stale snapshot returns 409. |

Send `revision`, a unique `retry` string of 12–64 letters, digits or hyphens, and an `action`
of `correct`, `forget`, `fiction`, `temporary`, `add`, `lasting` or `dismiss`. Supply the selected
`id` except for a new request or fiction on a chat `message`. Correction and new requests
take `text`. For temporary use choose `scope` of `reply`, `session`, or `until` with an `expires`
Unix timestamp in seconds. Reuse the entire body on transport retry.

### Together

Owner-only routes under `/api/mind/together` use the character's Vault even with
the mind off. Send JSON for writes. Supply a unique `request_id` (32 lowercase hex
digits) per operation and reuse it on retry. A stale revision returns 409.
The `activity` event carries `id` and `revision` for refresh.

| Method and path | Result or input |
|---|---|
| `GET /api/mind/together` | Activity cards, type names, background availability and read-only Files entries. |
| `POST /api/mind/together` | Send `request_id`, `details` with a title and optional `recent` line count from 0 through 12. |
| `GET /api/mind/together/{id}` | Full saved record, including contributions and revision. |
| `POST /api/mind/together/{id}` | Send `request_id`, `revision` and `action`. Use `say` with `text`, `suggest`, `edit` with complete `details`, `pause`, `resume`, `finish`, `abandon` or `archive`. Story actions `append` and `manuscript` append or replace `text`. |
| `GET /api/mind/together/file?path=…` | Markdown from a listed activity. Add `manuscript=true` for the story alone. |
| `GET /api/mind/together/return` | Up to three continuation items. No acknowledgement. |

Details include `title`, `kind`, `notes`, `decisions`, `questions`, `next`, `files` (up to four
workspace paths), `mode` (`together`, `think` or `work`) and `task` (required for `work`).
Set `X-Room-Session` for session-specific conversation controls.

### The mind

| Route | |
|---|---|
| `GET /api/mind/questions` | Pending owner choices and recent resolutions by question ID. Match a message's `question_id` and refresh on `goal_question`. |
| `POST /api/mind/questions/{id}` | Owner sends `goal`, `value` and optionally `cancel: true`. A stale or mismatched question returns 409. |
| `POST /api/mind/interests/{id}/aside` | Send `{}` as the owner to set aside a current interest. |
| `GET /api/mind` | Owner interests and pending questions, activity state, cadence, budget (`capped` is false when no model she runs on can spend the daily cap), goals (each with its `desk` path), shelf, pending self-edits, `goal_filing` (the switch, plus how many of her own goals are open against the cap), `handed` (documents handed to her desk: `path`, `name`, `at`, `state` `waiting`/`read`/`gone`, and once read `read_at`, `outcome`, `goal`) and `inbox_wake` |
| `GET /api/timers` | due-ordered `{timers: [{id, label, due}]}` pending countdowns, with `every` (`days:0123456`, Monday 0, or `every:7200` seconds) on one that repeats; runtime state available even when the mind is off |
| `POST /api/timers/{id}/cancel` | take one countdown off her board now, and let go of the goal mirroring it; publishes `timers`. `404` for one that is not running |
| `POST /api/mind/budget/reset` | zero today's token ledger (SPEC §17.3). It does not move her up the ladder |
| `GET /api/mind/soul` · `…/soul/file?path=` | her SOUL documents, listed with sizes and what each supplies, and one read-only preview (`truncated` past the preview size) |
| `GET /api/mind/journal?days=` | her `[she]` lines by day (max 30) |
| `GET /api/mind/trace?n=` | the tick-trace tail (max 200) |
| `POST /api/mind/edits/{id}` | `{"approve": bool}` — queued as a signal the loop consumes next tick |
| `POST /api/mind/goals/{id}/abandon` | let go of one open goal; a signal like the ruling above, so the loop applies and journals it |
| `POST /api/mind/goals/filing` | `{"enabled": bool}` — may the night file goals of her own (§22.1b)? A permission, so it lands at once rather than on the next tick |
| `GET /api/mind/reading` | research runs, the document being read right now with its passage and model-call counts, and everything held |
| `POST /api/mind/reading/stop` | `{"run": "<id>"}` to stop a research run, `{}` to stop just the read in flight |
| `POST /api/mind/reading/resume` | `{"doc": "<name>"}` — let a held document be read again, from where it stopped |
| `GET /api/mind/workspace` | `{files: […]}` — her desk listing |
| `GET /api/mind/workspace/file?path=` | `{path, text, revision}` — one desk file; the same GET a chat-line control and a report card make |
| `PUT /api/mind/workspace/file` | `{path, text, revision?}` — writes a desk file and publishes `workspace`. A stale revision returns 409 |
| `POST /api/mind/workspace/inbox` | multipart `file` — hand her a `.md`/`.txt`/`.pdf` document: written to `inbox/` on her desk (never indexed), publishes `workspace`, and posts a `handed` signal so she reads it and decides what to do with it. Answers `{path, name, bytes, replaced, noticed, wakes}`; `413` past the desk's per-file limit |
| `GET /api/mind/research` · `…/research/file?name=` | the research corpus, and one document |
| `GET /api/mind/research/page?url=` | a page she read, found on her shelf by its address — what a `read_page` chip opens; `404` for one read without being kept |
| `POST /api/mind/research` | multipart `file` — put a `.md`/`.txt`/`.pdf` document on her shelf for SENSE to read (a PDF goes on as the `.md` of its text); answers with its shelf name and the model calls the read will cost, commits, publishes `shelf`. `415` unreadable, `409` a `web-`/`research-` name, `413` too big (5 MB text, 50 MB PDF), `503` no mind |
| `GET /api/mind/dream` | tonight's roster, builtins and files folded together |
| `POST /api/mind/dream/run` | manually run DREAM; `day` must be canonical `YYYY-MM-DD`, and `budget` is typed then clamped to `1..MIND_DREAM_TICK_TOKENS`. 409 while one is already running, or once the day's tokens are spent (SPEC §17.3) |
| `GET /api/mind/dream/jobs` | every job file on disk, parsed, plus the kinds and builtin names this build knows |
| `GET /api/mind/dream/jobs/{name}` | one job file, raw |
| `PUT /api/mind/dream/jobs/{name}` | `{"text": "<the whole file>"}` — validated, committed, and the running roster rebuilt |
| `DELETE /api/mind/dream/jobs/{name}` | remove it; a builtin reverts to its shipped prompt |

Blocks ([Blocks](blocks.md), SPEC §41.7) — the runtime's half. The roster, the files, the state
and the preview work with the mind off; a run and your answer to a parked stage need it (`503`).

| Route | |
|---|---|
| `GET /api/mind/blocks` | `{enabled, running, runs_per_day, blocks, panel, library}` — each block's spec, state, stats, every gate's parts with what each read (`holds` is the expression's answer), and with the mind running `due`, `why`, `next`, `retry_at` |
| `GET /api/mind/blocks/panel` | `{rows}` — only what the chat's panel may show: a stage the block (`visible: panel`) and you both let it, and every stage parked for you |
| `POST /api/mind/blocks/{name}/run` | `{"dry_run": true}` (the default) — the exact system, input and raw completion, every guard's verdict, before and after. A real run journals and commits. `409` when blocks are off or she is talking (§17.4) |
| `PUT /api/mind/blocks/{name}/state` | `{"values": {…}, "hold"?: bool}` — a person's edit inside the schema, journaled as yours, committed now; `422` on a value the block does not have. For a block that is a choice (`spec.pick`), naming a style holds it against her own runs and `{"hold": false}` lets her choose again |
| `POST /api/mind/blocks/{name}/pending` | `{"approve": bool, "ref": str}` — your answer to a parked stage, `ref` its `pending.id` (a chat ask's `ref`); `409` when nothing waits or a newer stage has replaced the one you answered, `422` without `ref` |
| `GET /api/mind/blocks/{name}/preview?value=&probe=` | her complete first-turn messages at that value, every passage tagged `same` or `staged`, later-stage terms flagged (`{term, belongs_to}`); a switched-off block is read as on, and `enabled` says which it is |
| `GET /api/mind/blocks/{name}/audit` | every stage × the ordinary first messages: which later-stage terms arrive early; reads a switched-off block as on, with `enabled` |
| `GET /api/mind/blocks/files/{name}` · `PUT` · `DELETE` | the whole folder (`{"files": {"BLOCK.md": …, "overlays/<value>.md": …}}`), validated whole before a byte lands |
| `PUT /api/mind/blocks/files/{name}/{path}` · `DELETE` | one file of it, validated as part of the whole; `BLOCK.md` alone cannot be deleted |

The house's half works with her stopped. Every change publishes a `block` event.

| Route | |
|---|---|
| `GET /api/blocks/library` | the presets that ship with YuriOS |
| `POST /api/blocks/library/{preset}/character` | a preset that ships its own soul, as a new character (`201`) |
| `GET /api/characters/{id}/blocks` | her blocks |
| `GET\|PUT\|DELETE /api/characters/{id}/blocks/{name}` | one block: `{files, error, row}`; a `PUT` sends `{files}`, validated whole |
| `POST /api/characters/{id}/blocks/{name}/enabled` | switch it on or off |
| `PUT /api/characters/{id}/blocks/{name}/owner` | `{auto_apply?, panel?}` — the two switches only you hold |
| `PUT /api/characters/{id}/blocks/{name}/state` | `{values?, hold?}` — as the runtime's, with her stopped too |
| `GET /api/characters/{id}/blocks/export` · `GET /api/characters/{id}/blocks/{name}/export` | every block, or one, as a zip — definitions only, never where she is in them |
| `POST /api/characters/{id}/blocks/import` | multipart `files`, `overwrite?`; each block stands alone |
| `POST /api/characters/{id}/blocks/install` | `{library, name?}` — add a preset. Installing is the consent |
| `POST /api/characters/{id}/blocks/{name}/copy` | `{to, overwrite?}` — the design to another character, never the state |
| `GET /api/characters/{id}/blocks/{name}/preview` · `GET /api/characters/{id}/blocks/{name}/audit` | as the runtime's, with her stopped |

`/api/mind/dream` and `/api/mind/dream/jobs` answer different questions and are not
interchangeable: the first is the roster that will run tonight, builtins and files folded
together; the second is what is on disk, which is the only thing an editor can edit. A name is
matched against `^[a-z0-9_-]{1,64}$` and the path is built from it, so `vault/dreams/` is the only
directory these four can reach. A file that would not work is refused `422` with the shape of one
that would.

All of it reads *through* the mind's own stores, so the dashboard can never disagree with the
files. With the mind off, these answer `503` and `/api/health` says so — except
`GET /api/mind/reading`, which answers either way (`"mind": false`), because a panel that 503s
tells you nothing about whether anything is being spent.

A stop is cooperative — it lands after the passage she is on, and a run winds down through its own
ending — so both surfaces carry the asked-for-but-not-yet state: `reading.stopping` is `true` from
the POST until the read notices, and a run sits at `stage: "stopping"` for the same stretch. The
panel shows **busy pausing** on the button for exactly that gap.

### The mind debug page

Served at `/characters/{id}/mind` (`web/mind/`), over a read-only API on the **host**:

| Route | |
|---|---|
| `GET …/debug/overview` | activity, budget, vault head, row counts, and a manifest of every log with a `rotated` flag |
| `GET …/debug/day?hours=` | the overview's digest (SPEC §24.5) for the last `24` (default), `72` or `168` hours: her `state` and the `ribbon` of states (`OFF` where nothing was recorded), counts in `buckets` with their `totals`, `acts` with repeats folded, `weighing` (the latest tick's scores against her gate), open `goals`, `spend` by kind of call, today's `limits` (`tokens.capped` is false when no model she runs on can spend the daily cap), `blocks`, and `attention` (`ask` waits on you, `warn` went wrong) |
| `GET …/debug/activity?page=` | the activity-state timeline — one row per real transition, with the reason that fired it |
| `GET …/debug/graph?days=` | the joined graph behind Map, Timeline, Space, Stories, Goals and Ledger (SPEC §24.4): every record in the window (`days` 7 by default, `0` for everything retained), the links between them — each `explicit` or `inferred`, with its reason — and the stories built from them; reads the rolled `.1` logs too |
| `GET …/debug/ticks?page=&state=&q=` | full tick records; `…/ticks/{tick_id}` joins the calls, prompts and signals it caused, and adds the graph's `event` and `why` for it |
| `GET …/debug/signals?page=&type=` · `…/debug/goals` · `…/debug/self-edits` | the inbox, her intentions, the queue waiting on your ruling |
| `GET …/debug/goals/{goal_id}` | one goal's whole record |
| `GET …/debug/calls?page=&tool=&verdict=&corr_id=` | the tool audit, with the rendered photo joined on `corr_id` |
| `GET …/debug/selfies?page=` | the render ledger |
| `GET …/debug/prompts/days?page=` | days that have model calls, counted by kind, with measured `prompt_cache` totals when available |
| `GET …/debug/prompts?day=&kind=&page=` | the index — `messages` stripped, `preview` kept |
| `GET …/debug/prompts/{id}` | one whole context window; a `chat_turn` resolves its pointer into `corpus/turns.jsonl` |
| `GET …/debug/vault/commits?page=&path=` · `…/vault/commits/{sha}` | the Vault's history, and one commit's patch |
| `GET …/debug/vault/tree?path=` · `…/vault/file?path=&rev=` · `…/vault/history?path=` | browse it, read a file now or at a commit, and see every edit to it |
| `GET …/debug/memory` · `…/debug/memory/chunks?page=&kind=&q=` · `…/memory/chunks/{id}` | her memory, and the recall index (never with embeddings in a list) |
| `GET …/debug/economics` · `…/debug/utility?page=&kind=` | context pressure, the budget, and what the small model produced. Economics includes `by_kind` counts and up to five `recent_chat` summaries from the latest 200 prompt records in the current log |

Streamed GGUF prompt records can carry `prompt_cache` (§24.2). The object gives `passes`,
`input_tokens`, `reused_tokens`, `evaluated_tokens`, `restored_tokens`, `saved` (snapshot count),
`save_ms` and `restore_ms`. Multi-pass replies include `by_pass` counts. When measured,
`tokens_in` is the sum of the formatted inputs across passes. Otherwise it remains an
estimate. The graph carries just the token and pass counts. Day, Overview and Cost totals
sum those counts and include `calls`, the number of measured records. Omitted or null
`prompt_cache` means no measurement. A measured cold prompt has `reused_tokens: 0`.

Two rules hold across all of it. Every route **reads files** — none needs her running, because a
stopped or crashed character is exactly the one you need to inspect; the only live value
(`overview.live`) is `null` when she is down and never blended into history. And paging is
newest-first over `mind/util.jsonl_page`, which reads backwards from the end of the file, so a
32 MB prompt log is never pulled into memory to show its last twenty rows. The graph reads the same
way and stops once rows are past its window's edge, so a week of a year-long log costs a week.

The namespace is `debug/` and not `mind/` deliberately: `/api/characters/{id}/mind` already
dispatches to the child app's `/api/mind` above, and a host route by that name would shadow it.

### Channels

| Route | |
|---|---|
| `GET /api/channels/telegram/sending` | `{configured, sending_enabled}` |
| `POST /api/channels/telegram/sending` | `{"enabled": bool}` — gates outbound only; she keeps reading |

### Settings

| Route | |
|---|---|
| `GET /api/settings` | the schema-driven form and current values. A field this caller may not change carries `locked: {why, instead, unlock, risk}` |
| `POST /api/settings` | surgical `.env` write of changed fields only. 403, with nothing written, if one of them chooses a program to run and the caller is on another device ([which, and how to allow it](configuration.md#programs-that-run-on-this-computer)) |
| `GET /api/models/yuricore` | `{gpu, apple_silicon, choices, checking, chat_model, utility_model, restart_pending, space}`. `checking` is as in `GET /api/onboarding`. `space.free_bytes` measures the model drive or is null when unknown. `space.required_bytes` maps each model ID to the full transfer plus reserve, or zero for a complete file. The first-run and Models POSTs return 409 before saving a choice that no longer fits. The choices cover both YuriCore quants for this machine, the recommended one first, each with `downloaded` and `download` (the fetch under way, else null). The two models are what is saved; `restart_pending` when she isn't running them yet |
| `POST /api/models/yuricore` | Send `{quant}` to save both models and the GGUF profile and start any required download. A direct local caller can include `reuse_id` from the choice’s `reuse` offer to check and share an existing file instead. Returns `restart_required` when anything changed |
| `GET /api/models/gguf?repo=` | `{repo, quants}` — what a Hugging Face repository serves, or `error` |
| `GET /api/models/gguf/download?model=` | `{model, state, detail}` — how far a GGUF's download is (`downloaded`/`missing` when this process is not fetching it) |
| `POST /api/models/gguf/download` | Send `{model: "gguf/owner/name[:quant]"}` to start. An interrupted download requires `{model, attempt_id}` to retry after its 60-second delay. A missing or stale retry ID returns 409 when starting a retry. A request with just the model during a transfer or the delay returns the current attempt. After confirmation, a direct local client may send `{model, attempt_id, discard_id}` to discard the exact refused file and download a fresh copy for verification. For a failed attempt with `ask_again`, send `{model, attempt_id, again: true}` to check Hugging Face for a new copy and download it. A changed or protected file, or an attempt that is no longer the current one, returns 409. Connection settings stay unchanged. |
| `POST /api/models/gguf/download/dismiss` | Send `{model, attempt_id}` to remove a failed attempt from the switchboard. Leaves settings and retry state intact. Returns 404 when that model has no failed attempt or 409 if a supplied attempt ID is stale |
| `GET /api/models/gguf/downloads` | In-progress and failed attempts in this process, without dismissed ones. Snapshots include `attempt_id`, `done_bytes`, `total_bytes`, `retryable`, `retry_after` in seconds and `refused`. A refusal means the file failed its safety check. `unreadable` means YuriOS could not recheck the refused file and will leave it in place. A nonempty `discard_id` identifies the copy for a confirmed replacement. `discarded` means that copy has been deleted while the model is still chosen. `ask_again` means the retry control must send `again: true` with the current `attempt_id` for a discarded, unreadable or externally managed copy. A load failure requires a restart or another model. |
| `GET /api/pairing` | one-use sign-in links with their QR codes, one per address that might reach this machine, all sharing a fresh ten-minute `code`; also the bare `origins`, and the owner `token` to type where there is no camera; `no-store` |
| `POST /api/pairing/token` | generate a new owner token and honour it at once. Every session under the old one is revoked |
| `GET /api/models?provider=` | what a provider can serve right now: `lm_studio` · `ollama` · `openrouter`. A local server adds `loaded` — the ids it has in memory (LM Studio's developer API, Ollama's `/api/ps`) — which the picker lists first, marked active. A failure returns an empty list plus an `error` string, never a 500; a 401/403 adds `key` — where a key for this listing goes (`scope: "profile"` with `save`, or `scope: "house"` with `field`) — so the picker takes it in place |

**Owner or loopback only** — these read and write secrets. A non-loopback caller without the
owner token or session gets `403`. Secrets are write-only: the form reports `configured`, never
the value.

### Assets

| Route | |
|---|---|
| `GET /selfies/{name}` | one saved photo from the runtime's `SELFIE_DIR` |
| `POST /api/selfie` | owner-requested selfie: `{look?, scene?, framing?, lighting?, mood?, wardrobe?, avoid?, style?, mode?, rating?}` → `{id, kind, status: "started"}`. Gallery only; does not post a chat bubble |
| `POST /api/picture` | owner-requested picture of something else: `{subject, avoid?}` |
| `GET /api/gallery?page=&limit=&view=` | Apply `all`, `waiting`, `sent`, `seen` or `unrated` before paging. For viewer navigation supply `anchor` (picture name) and `direction` (`next` or `previous`) to request the page containing the adjacent matching picture. Its name is returned in `target`. Counts cover the whole gallery. Returns `{items: [{name, url, caption, created_at, backend, model, seed, prompt, negative, bytes, score, rated_at}], page, limit, has_more, total, rated}`. Limit caps at 60; a shelf with no ledger is an empty page, not a 404 |
| `POST /api/gallery/seen` | `{name, seen}` marks a picture as seen or undoes an owner mark |
| `POST /api/gallery/rate` | `{name, score}` — a score of 1–10 for one picture, or `null` to clear it. Appends to `selfies/ratings.jsonl` and publishes a `gallery` event; `404` for a name that is not on the shelf |
| `POST /api/uploads` | multipart `file=` → `{id, url, media_type, width, height, bytes}`. A picture to send her: decoded, oriented, capped at `CHAT_IMAGE_MAX_PX` and stripped of metadata. `409` when her model can't see, `413` over `UPLOAD_MAX_BYTES`, `415` when it isn't an image |
| `GET /api/uploads/{name}` | one picture you sent, for the transcript to render |
| `GET /api/config` | the Live2D rig registry: `{avatar_model, avatar_model_url, avatar_available}` |
| `/assets/`, `/dashboard/`, `/studio/`, `/live2d/`, `/models/`, `/shared/`, `/js/` | static |

## Notes for client authors

- Render off `/api/events`; never poll. Filter your own echoes with `message.channel`.
- Send turns to `POST /api/chat` with your own `channel` string.
- Holding the SSE stream open makes her think you're present. That's usually what you want; a
  channel that is *reachable but not present* (Telegram) deliberately doesn't.
- Her proactive lines arrive as ordinary `message` events flagged `proactive`, so initiative comes
  free with the bus.
