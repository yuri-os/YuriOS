# Character dashboard API contract

The dashboard is a plain static ES-module client over YuriOS's multi-character host.
All routes are same-origin and return JSON unless noted otherwise.

## Registry

`GET /api/characters`

Returns either a JSON array or `{ "characters": [...] }`. Each active character has:

```json
{
  "id": "yuri",
  "created_at": "2026-07-13T11:12:00+00:00",
  "name": "Yuri",
  "state": "awake",
  "loop_enabled": true,
  "description": "Watching rain move over the lower city.",
  "portrait_url": "/api/characters/yuri/portrait",
  "accent": "#88ad9b",
  "model": "openrouter/example/model",
  "voice": "alloy",
  "unread": { "count": 2, "selfies": 1, "latest": "2026-08-14T03:05:00" },
  "loops": { "mind": true, "utility": true, "dream": true, "hands": true },
  "notify": { "enabled": true, "available": false },
  "hands": { "enabled": true, "available": false },
  "updated_at": "2026-07-28T10:42:00Z"
}
```

`notify` and `hands` are the same shape and are read the same way: `enabled` is this
character's switch, `available` is the **house** switch behind it (`NOTIFY_ENABLED`,
`MIND_TOOLS_ENABLED`). The two are in series — a character can never talk her way past the
house. When `hands.available` is false the board shows her hands toggle **inert with the reason
on it**, rather than offering a switch that quietly does nothing. The notify toggle is never
locked (SPEC §18.4.6): with `notify.available` false it stays live, keeps her answer for when the
house rings again, and says on itself that nothing rings meanwhile. `hands` is whether she may
use a tool at all — in a reply and on her own (SPEC §26.1); it is also mirrored in `loops` for
the four-switch stack on the tile.

`created_at` is the registry creation time. The browser matches this value and
`id` to the hosted room's `character_created_at` and character id before offering
**Continue**. Without a match the card keeps only its regular room links.

`updated_at` is when a line last landed in her conversation, from either side and any medium
(the transcript's modification time), or `null` if she has never spoken; the drawer shows it as
*updated 3 hours ago*.

`unread` is what she reached out about while nobody was in the room (SPEC §18.4) — the tile wears
a mark when `count` is above zero, and says *picture* rather than *message* when `selfies` accounts
for them. It is read from her Vault for a character whose runtime is down as well as from a live
one, because a reach-out made before the last restart is the one most worth still showing. A
missing or malformed object normalizes to zero. The mark clears when you enter her room, not from
the board.

Recognized states are `awake`, `engaged`, `dreaming`, `resting`, `attention`, and
`offline`. The UI safely displays unknown values as `unknown`.

## Loop control

`PATCH /api/characters/{id}/loop`

```json
{ "enabled": true }
```

Returns the updated character object, `{ "character": {...} }`, or any successful
JSON acknowledgement. The dashboard updates optimistically and rolls back on a
non-2xx response.

`PATCH /api/characters/{id}/controls` takes any of `mind`, `utility`, `dream`, `hands`
and `notify` as booleans. `utility`, `dream` and `notify` are wired at construction and so
rebuild the runtime; `mind` and `hands` reach the running character live. `hands` in
particular **must** land before her next tick without a restart — it is the kill switch for
autonomous tool use, and one that needed a rebuild would be a setting wearing a switch's
clothes. Revoking it cancels nothing already dispatched and denies everything after it, in
`tool-logs/calls.jsonl`.

## Character detail

The drawer lazily requests the selected tab. This keeps per-character data scoped
and avoids downloading every journal on registry load.

- `GET /api/characters/{id}/journal?page=` — the diary index, 20 days a page, newest
  first: `{ "days": [{ "day": "YYYY-MM-DD", "count": n }], "page", "has_more", "total" }`
- `GET /api/characters/{id}/journal?day=YYYY-MM-DD` — that day, newest entry first:
  `{ "day", "entries": [{ "time", "hers", "text" }] }`
- `GET /api/characters/{id}/log`
- `GET /api/characters/{id}/context-history`

`POST /api/characters/{id}/approve` accepts the review and starts her; `{"hands": false}` starts her with tools off.
`POST /api/characters/{id}/start` / `stop` bring a reviewed character up or down
without archiving. `POST /api/characters/{id}/clone` duplicates the whole tree
under a new id; a running source is stopped for the copy and restarted, and a
restart that fails is reported as `source_error` beside the 201. `POST /api/characters/{id}/archive` parks her under
`data/archives/` with an `archive.json` snapshot; `GET /api/archives` lists
those folders and `POST /api/archives/{name}/restore` puts one back.

Snapshots and backups carry the whole character (SPEC §29.8). See `docs/api.md` for the
route table. The board uses:

- `GET /api/characters/{id}/snapshots` returns `{ "snapshots": [{ "id", "name", "snapshot",
  "created_at", "size", "files", "bodies": [{ "kind", "title" }], "error"? }] }`, newest first.
- `POST /api/characters/{id}/snapshots` returns 201 `{ "snapshot", "source_error" }`.
- `POST /api/characters/{id}/backup` returns `{ "url", "filename", "size", "source_error" }`.
  The board navigates an anchor to `url` so the browser streams the download.
- `POST /api/characters/{id}/snapshots/{name}/restore` and
  `POST /api/backups/uploads/{token}/restore` take `{ "mode": "new" | "replace" }` and return 201
  `{ "character", "started", "error", "archived", "warnings" }`.
- `POST /api/backups/uploads` takes the file as the raw request body and returns
  `{ "upload", "backup": { "id", "name", "created_at", "files", "bytes", "bodies" },
  "exists", "existing_name" }`.

The log route may return an array, `{ "entries": [...] }`, or `{ "logs": [...] }`.
Entry fields are normalized from `title`, `event`, `type`, `body`, `content`,
`message`, `text`, `timestamp`, `created_at`, or `time`.

Context returns a JSON object or `{ "context": {...} }`. Its values are presented
as read-only diagnostics.

## Settings

`GET /api/characters/{id}/profile` returns a settings object or
`{ "settings": {...} }` with `name`, `voice`, `model`, and `description`.

`PATCH /api/characters/{id}/profile` accepts those fields and returns an
updated character, `{ "character": {...} }`, or a successful acknowledgement.
Blank `voice` and `model` values mean inherit the node default.

Model and connection fields — `model`, `utility_model`, `connection_profile`,
`endpoint`, `api_key_env` and the model knobs (`temperature`, `chat_thinking`,
`utility_thinking`, `max_reply_tokens`, `context_length`) — reach a running
character **without a restart**, and the response carries `applied: [...]` naming
what moved on the live runtime. The character is rebuilt only when the save
actually changed something wired at construction — her name, voice, body, or the
utility/dream loops — so posting the whole form with one new model value keeps
her conversation alive. `mind` and `hands` are applied live rather than rebuilding her.

The drawer links to the selected character's Settings, Night jobs, Selfie scenes
and Skills in House settings (SPEC §11.4).

- `GET /api/characters/{id}/skills` returns `{ "skills": [...] }` with the
  folder, name, description, author, enabled state, path and supporting filenames.
- `GET /api/characters/{id}/skills/{folder}` returns `{ "folder", "text" }`
  with the whole `SKILL.md`.
- `PUT /api/characters/{id}/skills/{folder}` takes `{ "text", "create" }`.
  Pass `"create": true` to make a new skill. A duplicate create returns 409,
  and editing a missing skill returns 404.
- `DELETE /api/characters/{id}/skills/{folder}` removes the skill folder and
  its supporting files.

## Connection profiles

`GET /api/connections` lists `{ name, backend, endpoint, api_key_env,
secret_configured, used_by }` — the profile picker in Settings, and the line under
it saying where she points and whether a key goes with it — plus `key_envs`, the
names (never the values) of the `YURIOS_MODEL_API_KEY_*` keys set on this node,
which the Edit connection dialog offers beside "no key" and "type a new key".
A profile on a house server's own address also carries `house_key` and
`house_key_set`: there "no key" is that house key, and the dialog names it so.
`DELETE /api/connections/keys/<VAR>?profile=<name>` forgets a saved model key —
its `.env` line goes, and `profile` moves to no key of its own — refused (409)
while another profile points at it.

`PUT /api/connections/{name}` saves `{ endpoint, api_key_env, api_key? }`. `api_key`
is write-only: the host saves it to its `.env` as `YURIOS_MODEL_API_KEY_<NAME>` —
always the profile's own, whatever `api_key_env` says — sets the profile's
`api_key_env` to that, and never returns it. Without it, `api_key_env` picks a key
already on the node by name, or `""` sends none.
The response is `{ profile, applied: { id: [...] }, warning }` — `warning` is set when
the server's environment shadows the `.env` line just written.

`DELETE /api/connections/{name}` removes a profile; 409 while a character uses it.

`GET /api/connections/{name}/check?character={id}` asks the profile's server for
its list, exactly as she would reach it: `{ provider, url, models, error? }`. The
server is `provider=` if given, else the house server whose url the profile names,
else the one her model is on. The Edit connection dialog runs it after every save.

## Her brain

`GET /api/characters/{id}/brain` returns the same fields as a form:

```json
{ "character": "yuri", "name": "Yuri", "running": true,
  "connection_profile": "default", "key_configured": true,
  "fields": [{ "key": "chat_model", "type": "model", "value": "ollama/llama3",
               "inherited": "lm_studio/…", "help": "…" }],
  "effective": { "chat_model": "…", "utility_model": "…",
                 "endpoint": "…", "api_key_env": "OPENROUTER_API_KEY" } }
```

`value` is her own override (`""` = inherit) and `inherited` is what the node's
`.env` would give her. `PATCH` takes `{ key: value }` with an empty value
clearing an override (`reach_out` takes a level and moves six knobs, and reads back
`custom` for a mix), and answers with the same payload plus `changed` (what was
written to the registry) and `applied` (what moved on the live runtime). Both
routes are also served unprefixed as `/api/brain` for the primary character,
which is what the gear panel in a single-companion install calls. The API key is
never sent or accepted — only the name of the variable holding it.

The dashboard reaches it from **Her brain** in the settings dialog's footer. The
two panels are deliberately never open at once: the profile `PATCH` writes her
model, endpoint and key rows too, so leaving one closes it and coming back
reopens it with a fresh `GET /profile` — a stale copy can never be saved over a
brain change. Leaving with unsaved profile edits takes two presses, the first of
which says what would be lost. What the brain panel adds over the profile form
is the thing a plain text box cannot say — every field is tri-state, and an
empty one names the value it inherits — plus `chat_thinking`,
`utility_thinking`, `temperature`, `max_reply_tokens` and `context_length`,
which the profile form has no row for. Only changed fields are sent.

## The house `.env`

`GET /api/settings` returns the installation's configuration as groups of fields —
the table in `yurios/envfile.py`, which is every knob the running `Config` declares,
not a shortlist. A field is `{ key, type, help, value }`, except a secret, which is
`{ …, configured: bool }` and never carries its value. `POST` takes `{ KEY: value }`
for the fields that changed and answers
`{ written: [...], ignored: [...], restart_required: bool, env_path }`. A blank
string preserves a secret and JSON `null` removes it. A save that would leave the
installation unable to start — an owner token under 32 characters, or a non-loopback
`HOST` with no token — is refused with 422 rather than written.

The board declares these itself rather than passing them to a character runtime, so
**House settings** works on a node with nothing running. Where a primary character is
up, her config answers, since a per-character channel credential resolves to the
variable she actually reads it from.

## Pairing a device

`GET /api/pairing` describes how to get into this installation from somewhere else:

```json
{ "configured": true, "live": true, "reachable": true, "host": "0.0.0.0",
  "port": 8768, "token": "…", "env_path": "…",
  "links": [{ "origin": "http://192.168.1.20:8768",
              "url": "http://192.168.1.20:8768/auth?token=…&next=%2F",
              "qr": "<svg …>" }] }
```

One entry per address a phone might reach her at, most likely first — the Host header
this request arrived on leads, since something on the network demonstrably routes
there. `reachable` is false for a loopback bind, where no code will help.
`live` is false when `.env` holds a token the running server is not honouring yet
(a hand-edited file), so the panel can say which.

`POST /api/pairing/token` generates a token, writes it, and applies it to the running
boundary at once — no restart — returning the same payload. Rotating signs every other
session out; the caller keeps its own, because the response re-issues its cookie.

Both routes hand over the secret in the clear, which is the exception to the
write-only rule above and is the point: the caller is already either on the loopback
interface or holding that same token, and the value has to reach another device.
Scanning the link opens `GET /auth?token=…`, which exchanges the token for the
HttpOnly session cookie and redirects — the phone never stores the token.

## PNG import

`POST /api/characters/import` accepts `multipart/form-data` with the character PNG
in the `file` field. The client accepts PNG files up to 25 MB. A successful response
may contain the imported character; the dashboard refreshes the registry regardless.

## Shipped cards

The import dialog also lists the cards in the install's `cards/` folder (SPEC §30.8).
`GET /api/cards?offset=0&limit=10` returns `{ "cards": [...], "total", "offset", "limit" }`
in file-name order, parsing only the requested page (`limit` is at most 50). Each card is
`{ file, name, creator, version, tags, note, blocks, thumb_v }`: `note` is an excerpt of
its creator notes, and `blocks` names the arcs it carries. A file the card parser refuses
is still listed, as `{ file, name, thumb_v, error }`, so it never just fails to appear.
`GET /api/cards/{file}/thumb?v={thumb_v}` is a small WebP of it, trimmed of any flat
letterbox; `thumb_v` (a string) changes with the file and with the kind of thumbnail. `POST
/api/cards/{file}/import` takes no body and imports it through the same importer as an
upload, answering `{ "character": {...} }` — she arrives under review like any card. Both
answer 404 for a name the listing does not hold.

## Approve

A character whose summary carries `review_required: true` was imported from a card
this node did not write: she is registered, her rooms are served, and nothing is
running behind them. `POST /api/characters/{id}/approve` takes an optional
`{ "hands": bool }` — `false` is the board's **Approve without tools**, which turns her `hands`
switch off before she starts; left out, the switch stays as it was — and returns
`{ "character": {...}, "started": bool, "error": string|null }`. The two flags are
separate on purpose — the review is cleared either way, and a runtime that failed to
come up is reported rather than silently re-parked. The drawer only offers this while
`review_required` is set.

While she is parked the dashboard also refuses to walk into her rooms: every sanctuary,
Live2D and text link on her card and in her drawer opens the approval dialog instead, and
a successful approve continues to the door that was clicked. The room routes themselves
stay reachable by URL — the host's own refusal (a `4404` close on the voice socket,
carrying the reason) is what a client sees if it gets there another way.

## Archive

`POST /api/characters/{id}/archive` takes no body. Archive is intentionally distinct
from permanent deletion: it stops the character loop and removes the character from
the active `GET /api/characters` registry. Any 2xx JSON response is accepted.

Permanent deletion is a separate two-step API and is not currently exposed as a
dashboard button. Call `POST /api/characters/{id}/purge/prepare`, then send the
returned short-lived `challenge` in the JSON body of `DELETE
/api/characters/{id}/purge`. Challenges are character-bound and single-use; they
must never be put in a query string.

## Errors and sanctuary route

Errors should use an appropriate non-2xx status and one of `detail`, `error`, or
`message` in the JSON body. The dashboard enters a character via the stable browser
route `/characters/{id}/sanctuary/`; this is navigation, not an API request.

## The mind debug page

The fourth way off a character card — and the **Debug mind** button in the detail
drawer's action row — is not a room: `/characters/{id}/mind` (`web/mind/`)
reads her files rather than talking to her — the activity timeline, tick traces, every
context window she was given, her tool calls, and the Vault's own history. It is
navigation, like the rooms, and it is **not** gated by the approval dialog: a parked
character is one you may well want to inspect before deciding.

Its API lives on the host under `/api/characters/{id}/debug/*` and is documented in
`docs/api.md`. Note the namespace: `…/{id}/mind` is already dispatched to the runtime's
own `/api/mind` (the sanctuary's inner-life panel), so the debug routes may never
live there.
