"""The host itself: the registry, the per-character config, the dispatcher.

`CharacterHost` owns the storage tree and one isolated runtime per character —
starting them, stopping them, retuning a running one onto new brain settings —
and `_RuntimeDispatcher` is what puts a request in front of the right one.

Everything above the class is the configuration arithmetic that answers one
question: given the house `.env` and this character's record, what `Config` does
she actually run on. The two paths are deliberately separate and must not be
conflated — `.env` is the house, `characters.json` is hers (SPEC §31.2).

The routes that used to live below all this are in the sibling modules, and
`app.py` composes them.
"""

from __future__ import annotations

import asyncio
import copy
import datetime
import json
import logging
import os
import re
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from dotenv import dotenv_values

from fastapi import FastAPI, HTTPException
from fastapi.responses import (JSONResponse)

from yurios import blocks as blockstore
from yurios import activity, envfile
from yurios.characters import (
    CardLimits, CharacterRecord, CharacterRegistry,
    ConnectionProfile, ConnectionProfiles,
)
from yurios.app.providers import catalog
from yurios.app.providers.catalog import HOUSE_KEYS, SERVER_URL_FIELDS, provider_prefix
from yurios.characters import overrides as model_overrides
from yurios.characters.connections import MODEL_KEY_ENV_PREFIX, is_model_key_env
from yurios.characters import studio as studio_model
from yurios.characters.appearance import ensure_appearance
from yurios.characters.setting import ensure_setting
from yurios.characters.optimize import CardOptimizeError, optimize_draft
from yurios.mind.util import jsonl_page
from yurios.desktop.voice.ws_limits import VoiceConnectionLimiter
from yurios.security import OwnerBoundary


from .. import rewire
from ..config import Config
from ..inbox import Inbox
from ..main import create_app

log = logging.getLogger("world.host")


def _card_values(record: CharacterRecord) -> tuple[dict[str, Any], dict[str, Any]]:
    if record.paths.card_json.is_file():
        wrapper = json.loads(record.paths.card_json.read_text(encoding="utf-8"))
    else:
        wrapper = {"spec": "chara_card_v3", "spec_version": "3.0", "data": {}}
    data = wrapper.get("data") if isinstance(wrapper.get("data"), dict) else wrapper
    return wrapper, data


# The soul writers live in `characters/studio.py` — the settings modal below and
# the studio page must move a section the same way, and two copies of a markdown
# section-replacer that disagree would show up as a persona that silently loses a
# heading depending on which surface last saved it.
_replace_section = studio_model._replace_section
_set_frontmatter = studio_model._set_frontmatter


def _update_soul(record: CharacterRecord, fields: dict[str, Any]) -> None:
    soul = record.paths.vault / "soul"
    if not soul.is_dir():
        return
    section_map = {
        "description": (soul / "CONSTITUTION.md", "Identity"),
        "scenario": (soul / "SCENARIO.md", "Scenario"),
        "system_prompt": (soul / "CONSTITUTION.md", "Voice law"),
        "post_history_instructions": (soul / "CONSTITUTION.md", "Hard limits"),
    }
    for key, (path, heading) in section_map.items():
        if key in fields:
            _replace_section(path, heading, str(fields[key]))
    if "first_mes" in fields:
        bootstrap = soul / "BOOTSTRAP.md"
        _replace_section(bootstrap if bootstrap.exists() else soul / "SCENARIO.md",
                         "Cold open" if bootstrap.exists() else "First message",
                         str(fields["first_mes"]))
    if "personality" in fields:
        _set_frontmatter(soul / "PERSONA.md", "personality", str(fields["personality"]))
    if "creator_notes" in fields:
        (soul / "NOTES.md").write_text(str(fields["creator_notes"]).rstrip() + "\n",
                                       encoding="utf-8")
    if "name" in fields:
        manifest = soul / "soul.yaml"
        if manifest.is_file():
            text = manifest.read_text(encoding="utf-8")
            replacement = "name: " + json.dumps(str(fields["name"]), ensure_ascii=False)
            text, count = re.subn(r"(?m)^name\s*:.*$", replacement, text, count=1)
            if count:
                manifest.write_text(text, encoding="utf-8")
    if "tags" in fields:
        manifest = soul / "soul.yaml"
        if manifest.is_file():
            studio_model._set_manifest(manifest, {"tags": list(fields["tags"])})


#: One page of the studio's face picker (SPEC §28.1): enough to choose from,
#: few enough that opening the page does not fetch a hundred thumbnails.
SELFIE_PAGE = 24


def _images(record: CharacterRecord, *, offset: int = 0,
            limit: int = SELFIE_PAGE) -> dict[str, Any]:
    """Every picture that could become the card's face — one page of them, newest first.

    `total` is the whole shelf, so the picker can page; each selfie carries the
    full image's `url` (what adopting it copies) and a `thumb` to draw it with.
    """
    selfies: list[dict[str, Any]] = []
    shelf: list[tuple[Path, os.stat_result]] = []
    if record.paths.selfies.is_dir():
        shelf = sorted(((path, path.stat()) for path in record.paths.selfies.glob("*.png")),
                       key=lambda pair: pair[1].st_mtime, reverse=True)
    offset, limit = max(0, offset), max(1, min(limit, 96))
    for path, stat in shelf[offset:offset + limit]:
        selfies.append({
            "name": path.name,
            "url": f"/api/characters/{record.id}/selfies/{path.name}",
            "thumb": f"/api/characters/{record.id}/selfies/{path.name}/thumb"
                     f"?v={stat.st_mtime_ns}",
            "bytes": stat.st_size,
            "taken_at": datetime.datetime.fromtimestamp(
                stat.st_mtime, datetime.timezone.utc).isoformat(),
        })
    return {"portrait": record.paths.portrait.is_file(), "selfies": selfies,
            "total": len(shelf), "offset": offset, "limit": limit}


def _sync_card_json(record: CharacterRecord, draft: "studio_model.Draft") -> None:
    """Keep `card.json` in step with a studio save.

    It is not the export's source — the exporter reads the SOUL (§7.3) — but the
    settings modal and the dashboard tiles still read it, so a studio edit that
    left it stale would show the old description on the card grid.
    """
    wrapper, data = _card_values(record)
    data.update({
        "name": draft.name, "description": draft.description,
        "personality": draft.personality, "scenario": draft.scenario,
        "first_mes": draft.first_mes, "system_prompt": draft.system_prompt,
        "post_history_instructions": draft.post_history_instructions,
        "creator_notes": draft.creator_notes, "creator": draft.creator,
        "character_version": draft.character_version, "tags": list(draft.tags),
    })
    wrapper["data"] = data
    record.paths.card_json.parent.mkdir(parents=True, exist_ok=True)
    record.paths.card_json.write_text(
        json.dumps(wrapper, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")


def _tail_jsonl(path: Path, limit: int = 100) -> list[dict[str, Any]]:
    """The last `limit` records, oldest-first. Reads backwards from the end
    rather than pulling the whole file in — these logs are bounded by rotation,
    but the prompt sink is 32 MB of assembled contexts and the debug page pages
    over all of them (mind/util.py)."""
    rows, _, _ = jsonl_page(path, limit=limit)
    rows.reverse()
    return rows


JOURNAL_PAGE_SIZE = 20  # diary days per page, newest first
PURGE_CHALLENGE_TTL_S = 60
MAX_OPTIMIZER_INSTRUCTIONS = 16_384
MAX_OPTIMIZER_DRAFT_BYTES = 1024 * 1024
_IMAGE_LIMITS = CardLimits()


def _image_field(value: object, field: str) -> bytes:
    from yurios.security import decode_bounded_base64
    try:
        return decode_bounded_base64(
            value, maximum=_IMAGE_LIMITS.max_file_bytes, field=field)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _log_sort_key(row: dict[str, Any]) -> float:
    """Tick traces stamp `ts` as a local ISO string (`iso_of`); tool-call audits
    stamp it as the raw epoch-seconds float underneath. Both come from the same
    clock, so this recovers one comparable epoch value to interleave the two
    logs chronologically instead of ticks-then-calls."""
    ts = row.get("ts")
    if isinstance(ts, (int, float)):
        return float(ts)
    if isinstance(ts, str):
        try:
            return datetime.datetime.fromisoformat(ts).timestamp()
        except ValueError:
            return 0.0
    return 0.0


class TelegramCredentials(NamedTuple):
    """What one character answers on, and the two variables it is written in —
    the names travel with the values so pairing mode and the settings panel both
    name the pair that actually feeds this runtime."""
    token: str
    chat_id: str
    token_env: str
    chat_id_env: str


def telegram_env_suffix(character_id: str) -> str:
    """The env-var tail that names one character's own bot: `mia` → `MIA`,
    `yuri-2` → `YURI_2`."""
    return re.sub(r"[^A-Z0-9]+", "_", character_id.upper()).strip("_")


def env_file_path(base: Config) -> Path:
    """The `.env` this host reads its configuration from — and so the one a key
    saved from the board must be written to, or it would be saved and never read."""
    # pydantic-settings allows a sequence of files here; `dotenv_values` takes one,
    # and this project configures exactly one. Take the first rather than guess.
    configured = base.model_config.get("env_file") or ".env"
    if isinstance(configured, (str, Path)):
        return Path(configured)
    return Path(next(iter(configured), ".env"))


def _env_values(base: Config, environ: Mapping[str, str] | None) -> Mapping[str, str]:
    """Every variable in play, `.env` under the real environment.

    The per-character names are not Config fields — they can't be, the ids are
    only known at runtime — so pydantic-settings never reads them, and it does
    not export the `.env` it parsed into `os.environ` either. Left to
    `os.environ` alone, a `TELEGRAM_BOT_TOKEN_MIA` line in `.env` would be
    silently ignored: read the file ourselves, with the real environment winning
    the same way pydantic-settings resolves it.
    """
    if environ is not None:
        return environ
    values = {k: v for k, v in dotenv_values(env_file_path(base)).items() if v is not None}
    values.update(os.environ)
    return values


def telegram_for_character(base: Config, character_id: str,
                           environ: Mapping[str, str] | None = None,
                           ) -> TelegramCredentials:
    """Her Telegram credentials, and where they are configured.

    An outside account belongs to exactly one character (SPEC §10.5) — Telegram
    answers all but the last long-poller with "Conflict: terminated by other
    getUpdates request" — so sharing one bot between characters leaves her
    reachable nowhere. Every character therefore has her own pair,
    `TELEGRAM_BOT_TOKEN_<ID>` / `TELEGRAM_CHAT_ID_<ID>`, and nothing is shared.

    The unsuffixed pair is the single-companion install's, kept working:
    `TELEGRAM_CHARACTER` names who keeps it once there are others, and with that
    unset it is offered to everyone and the first runtime to start holds it
    (channels/manager.py's claim). A character the shared bot isn't offered to
    is simply not on Telegram — one medium she doesn't have, not a fault — and
    the names come back pointing at her own pair, so the settings panel offers
    her a bot of her own rather than an edit to somebody else's.
    """
    env = _env_values(base, environ)
    suffix = telegram_env_suffix(character_id)
    token_env = f"TELEGRAM_BOT_TOKEN_{suffix}" if suffix else "TELEGRAM_BOT_TOKEN"
    chat_env = f"TELEGRAM_CHAT_ID_{suffix}" if suffix else "TELEGRAM_CHAT_ID"
    token = env.get(token_env, "").strip()
    if token:
        return TelegramCredentials(token, env.get(chat_env, "").strip(),
                                   token_env, chat_env)
    owner = base.telegram_character.strip().casefold()
    if owner and owner != character_id.casefold():
        return TelegramCredentials("", "", token_env, chat_env)
    return TelegramCredentials(base.telegram_bot_token, base.telegram_chat_id,
                               "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")


_HOUSE_KEY_ATTRS = {"lmstudio": "lmstudio_api_key",
                    "openai_compatible": "openai_compatible_api_key"}


def house_key_for(base: Config, endpoint: str) -> tuple[str, bool]:
    """`(LMSTUDIO_API_KEY, set?)` when *endpoint* is a house server's own
    address with a house key — the key a profile there with none of its own
    is sent (SPEC §31.2), as the house started with it — else `("", False)`."""
    address = (endpoint or "").rstrip("/")
    for provider, attr in _HOUSE_KEY_ATTRS.items():
        house = str(getattr(base, SERVER_URL_FIELDS[provider]) or "").rstrip("/")
        if address and address == house:
            return HOUSE_KEYS[provider], bool(str(getattr(base, attr) or "").strip())
    return "", False


def _apply_connection(update: dict[str, Any], base: Config, record: CharacterRecord,
                       profile: ConnectionProfile | None,
                       env: Mapping[str, str]) -> None:
    """Point her models at *her* server, with *her* key (SPEC §31.1–§31.2).

    Which url that is — the profile's, or none at all — is decided by
    `characters.overrides.resolve_endpoint`, so the report `yurios start` prints
    and the config her runtime is built from cannot drift apart.

    A hosted route has no base url to move; it has a key, and the host-owned
    profile names the variable holding it. The value is read here and never
    stored: the registry is a file people copy between machines, and a card must
    never carry a secret (§30.5)."""
    field, endpoint = model_overrides.resolve_endpoint(
        update.get("chat_model", base.chat_model),
        update.get("utility_model", base.utility_model),
        profile_endpoint=profile.endpoint if profile else "",
        lmstudio_url=base.lmstudio_base_url, ollama_url=base.ollama_base_url,
        compatible_url=base.openai_compatible_base_url)
    if field:
        update[field] = endpoint
    update["connection_api_key"] = ""
    key_env = profile.api_key_env if profile else ""
    if field:
        # Endpoint and credential come from the same host-owned profile. Never
        # substitute the house OpenRouter key when the profile key is absent.
        if key_env:
            update["connection_api_key"] = env.get(key_env, "").strip()
        # LMSTUDIO_API_KEY is the house url's key and travels nowhere else, so
        # her `lmstudio_api_key` always belongs to her `lmstudio_base_url`: the
        # profile's key when it names one, else the house's only while the url
        # is still the house's.
        if field == "lmstudio_base_url":
            if key_env:
                update["lmstudio_api_key"] = update["connection_api_key"]
            elif endpoint.rstrip("/") != base.lmstudio_base_url.rstrip("/"):
                update["lmstudio_api_key"] = ""
        # OPENAI_COMPATIBLE_API_KEY follows the same rule against its own url.
        elif field == "openai_compatible_base_url":
            if key_env:
                update["openai_compatible_api_key"] = update["connection_api_key"]
            elif endpoint.rstrip("/") != base.openai_compatible_base_url.rstrip("/"):
                update["openai_compatible_api_key"] = ""
    elif profile and not profile.endpoint and key_env:
        # A key-only profile is an explicit hosted-OpenRouter credential grant.
        update["openrouter_api_key"] = (
            base.openrouter_api_key if key_env == "OPENROUTER_API_KEY"
            else env.get(key_env, "").strip()
        )


def config_for_listing(base: Config, record: CharacterRecord,
                       profile: ConnectionProfile | None, provider: str,
                       *, environ: Mapping[str, str] | None = None) -> Config:
    """Her config as it would be were her chat model on *provider* (SPEC §31.2).

    What a model picker browsing that provider for her has to ask with. Her
    running config carries a server's url and key only for the provider her
    model is on now, so browsing LM Studio for a character still on a hosted
    route would go out with no key at all — and a server with "Require API
    key" on would refuse the very listing she needs to move onto it. The same
    profile rules apply: the profile's key, or the house's only for the
    house's own url."""
    prefix = provider_prefix(provider)
    if not prefix:
        return config_for_character(base, record, profile, environ=environ)
    probe = copy.deepcopy(record)
    probe.models.chat = f"{prefix}listing"
    return config_for_character(base, probe, profile, environ=environ)


def model_key_names(base: Config, environ: Mapping[str, str] | None = None) -> list[str]:
    """The names — never the values — of the model keys set on this node."""
    env = _env_values(base, environ)
    return sorted(name for name, value in env.items()
                  if name.startswith(MODEL_KEY_ENV_PREFIX) and is_model_key_env(name)
                  and str(value or "").strip())


def listing_fix(base: Config, record: CharacterRecord, profile: ConnectionProfile | None,
                *, shared_with: list[str] | None = None,
                environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Where a key goes for a listing refused for her (SPEC §31.1): her
    connection profile, taken in place by the picker that asked — a key
    already on the node by name, or a new one — through `save`."""
    house_key, house_set = house_key_for(base, profile.endpoint if profile else "")
    return {"scope": "profile", "profile": record.connection.profile,
            "current": profile.api_key_env if profile else "",
            "house_key": house_key, "house_key_set": house_set,
            "key_envs": model_key_names(base, environ),
            "shared_with": list(shared_with or []),
            "save": f"/api/characters/{record.id}/connection/key"}


async def models_for(base: Config, record: CharacterRecord,
                     profile: ConnectionProfile | None, provider: str,
                     *, shared_with: list[str] | None = None) -> dict:
    """What *provider* serves her, reached the way she would reach it on
    *profile* — every model listing made for a character goes through this."""
    cfg = config_for_listing(base, record, profile, provider)
    return await catalog.provider_models(
        cfg, provider, key_fix=listing_fix(base, record, profile, shared_with=shared_with))


def config_for_character(base: Config, record: CharacterRecord,
                         profile: ConnectionProfile | None = None,
                         *, environ: Mapping[str, str] | None = None) -> Config:
    update: dict[str, Any] = {
        "companion_name": record.display.name,
        "character_id": record.id,
        "vault_dir": record.paths.vault,
        "corpus_dir": record.paths.corpus,
        "trace_dir": record.paths.traces,
        "tool_log_dir": record.paths.tool_logs,
        "selfie_dir": record.paths.selfies,
        "upload_dir": record.paths.uploads,
        "selfie_character": str(record.paths.appearance),
        "selfie_templates": str(record.paths.selfie_templates),
        "mind_enabled": record.loops.mind,
        "utility_enabled": record.loops.utility,
        "dream_enabled": record.loops.dream,
        # Two switches in series, not one overriding the other (SPEC §18.4.6).
        # The house switch says whether anything on this machine may put a
        # notification on your desktop; hers says whether she is one of the ones
        # that may. A character can never talk her way past `NOTIFY_ENABLED`.
        "notify_enabled": base.notify_enabled and record.notify.enabled,
        # …and the same two-switches-in-series rule for her hands (SPEC §26, as
        # amended). The house switch says whether anything on this machine may
        # reach for a tool unasked; hers says whether she is one of the ones
        # that may. A character can never talk her way past MIND_TOOLS_ENABLED.
        #
        # Multiplied at the *point of use* (`Hands.enabled`) rather than here,
        # unlike `notify_enabled` above, because hers is a live switch: folded
        # into the config at boot, revoking it and granting it again inside one
        # process would leave the config saying no forever, and the grant is the
        # only half a running mind can be told about. `start()` seeds the grant
        # from her record before the first tick; this stays the house's word.
        "mind_tools_enabled": base.mind_tools_enabled,
        # Embodied 3D world hands (SPEC §40.8). This house runs worlds, so every
        # character's tool server registers them; the WorldBridge offers them live
        # (`world_embodied`) only while her body is in a running World — a
        # residence given or taken while she runs needs no restart.
        "world_hands": True,
        "world_resident": bool(record.residence.world),
        "world_embodied": False,
    }
    env = _env_values(base, environ)       # read once; both resolutions want it
    (update["telegram_bot_token"], update["telegram_chat_id"],
     update["telegram_bot_token_env"], update["telegram_chat_id_env"]) = (
        telegram_for_character(base, record.id, env))
    if record.models.chat:
        update["chat_model"] = record.models.chat
    if record.models.utility:
        update["utility_model"] = record.models.utility
    if record.voice.tts_backend:
        update["tts_backend"] = record.voice.tts_backend
    if record.voice.stt_backend:
        update["stt_backend"] = record.voice.stt_backend
    if record.voice.voice_id:
        update["tts_register"] = record.voice.voice_id
    if record.body.backend in {"vrm", "live2d"}:
        update["desktop_body"] = record.body.backend
    if record.body.model:
        update["avatar_model"] = record.body.model
    _apply_connection(update, base, record, profile, env)
    # Her own knobs (SPEC §31.2): anything the record names that is a real Config
    # field. Coerced against that field's type — the registry is JSON and a
    # hand-edited `"0.8"` must not reach LiteLLM as text — and a value that will
    # not coerce is dropped with a warning rather than taking her runtime down.
    for key, value in record.models.options.items():
        if key not in Config.model_fields:
            continue
        try:
            update[key] = rewire.coerce(base, key, value)
        except ValueError as exc:
            log.warning("character %s: ignoring %s — %s", record.id, key, exc)
    return base.model_copy(update=update)


# The knobs that live in `models.options` rather than in a named binding — the
# profile form accepts them alongside the two model ids (SPEC §31.2).
_OPTION_KEYS = frozenset(
    spec["key"] for spec in rewire.OVERRIDE_SCHEMA if spec["store"] == "options")


def _construction_fingerprint(record: CharacterRecord, house_notify: bool = True) -> tuple:
    """What a runtime bakes in when it is built (SPEC §31.4).

    Her name (it is the runtime's `companion_name`), her voice, the two loops
    that are wired rather than switched, and her doorbell — the
    NotifyChannel is built once by the channel manager at start, so a change here
    is invisible until she is rebuilt. The doorbell counts as built only when the
    house switch lets it be (`house_notify`, the node's `notify_enabled`): with
    the house off no channel is built either way, and flipping her toggle — which
    the switchboard keeps live then (SPEC §18.4.6) — must not take her
    conversation down for nothing. Everything else a profile save
    can touch reaches her while she runs: her brain settings through `retune`,
    the mind switch through `set_mind_enabled`, and the card fields through the
    SOUL, which the brain re-reads on every turn (§5).

    Compared before and after the save rather than by which keys were *sent* —
    a client may post every field on every save, and re-submitting the same
    voice is not a reason to take her conversation down.

    Her body is not here at all — backend, VRM or Live2D rig: nothing a running
    runtime holds reads it. The desktop window asks the record when it opens
    (`desktop_body`), her VRM rooms ask `/body` and her Live2D room asks the
    host's `/config` (SPEC §6.8) — so dressing her must not take her
    conversation down for a setting she never sees."""
    return (record.display.name, record.voice.tts_backend, record.voice.stt_backend,
            record.voice.voice_id,
            record.loops.utility, record.loops.dream,
            house_notify and record.notify.enabled)


def brain_overrides(record: CharacterRecord, effective: Config) -> dict[str, Any]:
    """What this character has taken for herself — blank fields left out.

    The inverse of `save_brain_overrides`, and the reason both live here: the
    settings screen must round-trip, and an override that reads back as
    something the record does not hold is a form that lies.

    *effective* is her resolved config, which is what names her reach-out level:
    her record holds only the knobs, and may hold some of them (§18.2e)."""
    values: dict[str, Any] = {}
    for spec in rewire.OVERRIDE_SCHEMA:
        key, store = spec["key"], spec["store"]
        if store == "options":
            if key in record.models.options:
                values[key] = record.models.options[key]
            continue
        if store == "reach_out":
            if any(field in record.models.options for field in envfile.REACH_OUT_FIELDS):
                values[key] = envfile.reach_out_level(effective)
            continue
        current = getattr(record.models, store, "") or ""
        if current:
            values[key] = current
    return values


def save_brain_overrides(record: CharacterRecord, body: Mapping[str, Any],
                          base: Config) -> list[str]:
    """Write the submitted overrides onto *record*; return the keys that moved.

    A key that is absent is left alone; a key sent **empty** is *cleared*, which
    is how the screen says "go back to inheriting the house's". Values are
    coerced and validated here, before anything is persisted — a bad number must
    fail the request, not the next turn."""
    forbidden = {"endpoint", "api_key_env"}.intersection(body)
    if forbidden:
        raise ValueError(
            f"{sorted(forbidden)[0]} is host-owned; select a connection_profile instead"
        )
    touched: list[str] = []
    for spec in rewire.OVERRIDE_SCHEMA:
        key, store = spec["key"], spec["store"]
        if key not in body:
            continue
        raw = body[key]
        blank = raw is None or (isinstance(raw, str) and not raw.strip())
        if store == "reach_out":
            level = {} if blank else envfile.reach_out_values(str(raw).strip().lower())
            options = {k: v for k, v in record.models.options.items()
                       if k not in envfile.REACH_OUT_FIELDS}
            options.update({k: rewire.coerce(base, k, v) for k, v in level.items()})
            if options != record.models.options:
                record.models.options = options
                touched.append(key)
            continue
        if store == "options":
            previous = record.models.options.get(key)
            if blank:
                record.models.options.pop(key, None)
                if previous is not None:
                    touched.append(key)
                continue
            value = rewire.coerce(base, key, raw)
            if key == "reply_length" and value == base.reply_length:
                # The room's shorter/longer buttons write this as they go, so
                # stepping back to the house's rung is "back to normal", not a
                # pin: kept, it read as her own setting with a reset beside it
                # that would change nothing (SPEC §38).
                record.models.options.pop(key, None)
                if previous is not None:
                    touched.append(key)
                continue
            if previous != value:
                record.models.options[key] = value
                touched.append(key)
            continue
        value = "" if blank else rewire.model_route(raw)
        if (getattr(record.models, store) or "") != value:
            setattr(record.models, store, value)
            touched.append(key)
    return touched


class CharacterBusy(RuntimeError):
    """She is mid-way through a lifecycle act (a clone, a snapshot) and cannot start yet.

    A conflict, not a failure: the board answers it 409 wherever it surfaces."""


class CharacterHost:
    def __init__(self, base: Config, registry: CharacterRegistry, *, embedder=None):
        self.base = base
        # Every room edits the same .env. Two tabs on different characters
        # must follow one choice and restart only the boot that saved it.
        self.boot_id = uuid.uuid4().hex
        self.model_setup: dict = {}
        #: The embedding model every character on this node indexes her memory
        #: with, or None to let each build her own. The same seam `create_app`
        #: has had all along (SPEC §27) — the host is simply the one caller that
        #: could not reach it, so a test wanting a node had no way to avoid a
        #: cold torch model. Not a house setting: characters share the *model*
        #: only because they share a process, and nothing here is per-character.
        self._embedder = embedder
        # The one owner secret in this process (SPEC §32.4). Installed on the
        # host app, handed to every character app below it, so a token rotated
        # from the gear in her room is the token the host's boundary checks.
        self.owner_boundary: OwnerBoundary | None = None
        self.registry = registry
        self.activity = activity.Policy(registry.data_root)
        self.activity_lock = asyncio.Lock()
        self.activity_nonce = uuid.uuid4().hex
        claimed: list[tuple[str, Path]] = []
        for record in registry:
            for path in (record.paths.vault, record.paths.corpus, record.paths.traces,
                         record.paths.tool_logs, record.paths.selfies):
                resolved = path.resolve()
                for owner, existing in claimed:
                    if (resolved == existing or resolved in existing.parents
                            or existing in resolved.parents):
                        raise ValueError(
                            f"character storage overlaps: {owner} and {record.id}: {resolved}")
                claimed.append((record.id, resolved))
        self.connections = ConnectionProfiles(registry.data_root)
        if not self.connections.list():
            model = base.chat_model
            endpoint = (base.lmstudio_base_url if model.startswith("lm_studio/")
                        else base.ollama_base_url if model.startswith("ollama/")
                        else base.openai_compatible_base_url
                        if model.startswith("openai_compatible/") else "")
            self.connections.upsert(ConnectionProfile(
                name="legacy-default", endpoint=endpoint,
                api_key_env="" if endpoint else "OPENROUTER_API_KEY"))
            self.connections.upsert(ConnectionProfile(
                name="default", endpoint=endpoint,
                api_key_env="" if endpoint else "OPENROUTER_API_KEY"))
        # Only characters present at upgrade can keep their existing local
        # settings. An import or restore after this point always starts fresh.
        if not self.activity.data["revision"] and not self.activity.problem:
            rows = {}
            for record in (() if self.activity.paused else registry):
                if record.lifecycle.review_required or (record.models.chat or base.chat_model) in ("", "NONE"):
                    continue
                try:
                    cfg = self.effective_config(record)
                except ValueError:
                    continue
                old = activity.Binding(self.activity, activity.key(record), legacy=True)
                rows[old.character] = dict(activity.choice(old.mode(cfg), list(old.grants(cfg)), cfg),
                                           review=activity.uses_online(cfg))
                rows[old.character].pop("weights", None)
            self.activity.initialize(rows)
        self.apps: dict[str, FastAPI] = {}
        # One process-wide budget, not one allowance per character runtime.
        self.voice_ws_limiter = VoiceConnectionLimiter(base.voice_ws_max_connections)
        self.states: dict[str, str] = {r.id: "offline" for r in registry}
        self.errors: dict[str, str] = {}
        self.primary_id: str | None = next((
            r.id for r in registry
            if r.lifecycle.enabled and r.lifecycle.autostart
            and not r.lifecycle.review_required
        ), None)
        self._lock = asyncio.Lock()
        #: Characters whose tree is being copied (a clone, a snapshot, a backup),
        #: mapped to what is happening. A start while one is listed is refused,
        #: because a mind waking mid-copy writes into the tree being copied.
        self._busy: dict[str, str] = {}
        #: `(character_id, "started" | "stopped")`, told after her runtime joins
        #: or leaves `apps`. A restart is a new Runtime, and whatever wired the
        #: old one (the WorldBridge, SPEC §40.8) has to hear about it to wire it.
        self._runtime_listeners: list[Callable[[str, str], None]] = []

    def add_runtime_listener(self, cb: Callable[[str, str], None]) -> None:
        self._runtime_listeners.append(cb)

    def remove_runtime_listener(self, cb: Callable[[str, str], None]) -> None:
        try:
            self._runtime_listeners.remove(cb)
        except ValueError:
            pass

    def _tell_runtime(self, character_id: str, event: str) -> None:
        for cb in list(self._runtime_listeners):
            try:
                cb(character_id, event)
            except Exception:  # noqa: BLE001 — a listener must not fail a start
                log.exception("runtime listener failed on %s %s", event, character_id)

    def runtime(self, character_id: str):
        app = self.apps.get(character_id)
        return app.state.rt if app is not None else None

    def desktop_body(self, character_id: str) -> str | None:
        """Which body her desktop window floats (SPEC §6.5–§6.6): hers, else the house's.

        Read from her record at the moment the window opens rather than from her
        runtime's config, so changing her body in the switchboard takes effect on
        the next float without restarting her. None for a character who is not on
        the board, which leaves the window to the house default.
        """
        record = self.registry.get(character_id)
        if record is None:
            return None
        if record.body.backend in {"vrm", "live2d"}:
            return record.body.backend
        return self.base.desktop_body if self.base.desktop_body in {"vrm", "live2d"} else "vrm"

    def desktop_icon(self, character_id: str) -> str | None:
        """Her portrait, for her desktop window's icon (SPEC §6.5), or None.

        The house answers it, not the window: opening the registry from a
        second process could rewrite the file under the house that owns it.
        """
        record = self.registry.get(character_id)
        if record is None or not record.paths.portrait.is_file():
            return None
        return str(record.paths.portrait)

    def effective_config(self, record: CharacterRecord, base: Config | None = None) -> Config:
        """Her `.env`, with her record's overrides laid over it (SPEC §31.2).
        `base` is a house about to be saved, where the caller has one."""
        profile = self.connections.get(record.connection.profile)
        if profile is None:
            raise ValueError(f"unknown connection profile: {record.connection.profile}")
        cfg = config_for_character(base or self.base, record, profile)
        identity = activity.key(record)
        cfg._activity = activity.Binding(self.activity, identity)
        return cfg

    async def list_models(self, record: CharacterRecord, provider: str,
                          base: Config | None = None) -> dict:
        """`models_for` on her current profile, against *base* — the house as
        saved, when the caller has newer values than the boot's."""
        return await models_for(base or self.base, record,
                                self.connections.get(record.connection.profile), provider,
                                shared_with=self.sharing_profile(record))

    def sharing_profile(self, record: CharacterRecord) -> list[str]:
        """The other characters on her connection profile, by name: a key
        given to it is theirs too, and the picker taking it says so."""
        return [other.display.name or other.id for other in self.registry
                if other.id != record.id
                and other.connection.profile == record.connection.profile]

    def publish_activity(self) -> None:
        from yurios.mind.lane import shared_lane
        shared_lane().hub.publish("activity_settings", {"revision": self.activity.data["revision"]},
                                  sticky="activity_settings")

    async def reset_activity(self, record: CharacterRecord) -> None:
        """A replacement can carry the same creation time as the original."""
        async with self.activity_lock:
            if not self.activity.problem:
                await asyncio.to_thread(self.activity.change, self.activity.data["revision"],
                                        character=activity.key(record), action="forget")
            self.publish_activity()

    async def retune(self, record: CharacterRecord) -> dict[str, Any]:
        """Move a *running* character onto her current brain settings, live.

        The registry has already been written by the time this is called, so a
        character with no runtime is not a failure — she will read the same
        settings the moment she starts. What this buys is the other case: she is
        mid-conversation, and the next thing she says comes from the new model
        without her losing the thread (SPEC §31.4)."""
        rt = self.runtime(record.id)
        result: dict[str, Any] = {"applied": []}
        if rt is not None:
            result = await rt.retune(rewire.snapshot(self.effective_config(record)))
            await rt.permissions_changed(mind=record.loops.mind)
        self.publish_activity()
        return {**result, "running": rt is not None}

    def why_not_running(self, character_id: str) -> str:
        """The reason a character has no runtime, in words for the client.

        "not running" is the one thing the room already knows; which of the four
        reasons it is decides what the user does next, and only the host can
        tell them apart."""
        record = self.registry.get(character_id)
        if record is None:
            return "no such character on this node"
        name = record.display.name or character_id
        if record.lifecycle.review_required:
            # First sentence carries the whole reason on its own: it is what fits
            # in a close frame once _close_reason has had it (SPEC §28).
            return (f"{name} is waiting on review, so nothing is running behind this "
                    f"room. Open her in the studio, or save her settings from the "
                    f"dashboard, and she starts.")
        if not record.lifecycle.enabled:
            return f"{name} is disabled on this node."
        error = self.errors.get(character_id)
        if error:
            return f"{name} failed to start: {error}"
        return f"{name} is not running yet."

    async def start(self, character_id: str) -> None:
        async with self._lock:
            if character_id in self._busy:
                raise CharacterBusy(f"character is being {self._busy[character_id]}")
            if character_id in self.apps:
                return
            record = self.registry.require(character_id)
            if record.lifecycle.review_required or not record.lifecycle.enabled:
                raise RuntimeError("character is disabled or still requires review")
            self.states[character_id] = "starting"
            ensure_setting(record)      # …and her own room, before her prompt (§2.5)
            try:
                await asyncio.to_thread(ensure_appearance, record)
                # Off the event loop. Building a character is not a quick
                # object graph: with LMSTUDIO_PRELOAD on — the default — it
                # waits on LM Studio seating her chat model, which for a cold
                # 6 GB file is about a minute. The embedding model that indexes
                # her memory is a cold torch load too (~20 s the first time in
                # a process) but that one is kicked off-thread and does not
                # hold the rest of the start (SPEC §2.4). Done inline, a minute
                # of LM Studio is a minute in which this process answers
                # nothing: not the switchboard that asked for it, not the SSE
                # stream in somebody else's room, not the voice socket of a
                # character who was mid-sentence. A host is one process
                # holding every character on the node, so a start has to be
                # something the others can be served *through*.
                #
                # Safe in a thread because nothing here needs a running loop:
                # the `asyncio.Event`s a Runtime builds have been loop-agnostic
                # since 3.10, and everything that does bind one waits for
                # `start_async` below. The lock above still serialises starts.
                app = await asyncio.to_thread(
                    create_app, self.effective_config(record),
                    embedder=self._embedder,
                    manage_lifespan=False, mount_frontend=False,
                    protect_access=False, limit_http_body=False)
                # The settings route edits the house .env, not this character's
                # registry-derived effective paths and backend overrides.
                app.state.house_config = self.base
                app.state.activity_host = self
                app.state.house_boot_id = self.boot_id
                app.state.character_created_at = record.created_at
                app.state.model_setup = self.model_setup
                app.state.owner_boundary = self.owner_boundary
                app.state.owner_configured_host = self.base.host
                # Her room's model picker browses a provider through her
                # profile, not through the config of the model she is on now.
                app.state.list_models = (
                    lambda provider, house, _id=character_id: self.list_models(
                        self.registry.require(_id), provider, house))
                # The gear in her room saves the house's USER_NAME, and every
                # character on the node is called by it, not just her (§11).
                app.state.set_user_name = self.set_user_name
                app.state.rt.voice_ws_limiter = self.voice_ws_limiter
                # The second of the two switches, before the first tick can run
                # (§26.1). It lives on the runtime rather than in the config so
                # that the switchboard can revoke and restore it live.
                app.state.rt.set_hands_enabled(record.loops.hands)
                await app.state.rt.start_async()
                self.apps[character_id] = app
                # Built from the house as it stood when the build began. A name
                # saved during the build (the first-run ask is answered while
                # she boots) reached every runtime in `apps`, which she was not
                # yet in — so she takes it now. There is no await between
                # registering her and this check, so no save can slip between.
                if app.state.rt.cfg.user_name != self.base.user_name:
                    app.state.rt.set_user_name(self.base.user_name)
                self.states[character_id] = "ready"
                self.errors.pop(character_id, None)
                if self.primary_id not in self.apps:
                    self.primary_id = character_id
                self._tell_runtime(character_id, "started")
            except Exception as exc:
                self.states[character_id] = "failed"
                self.errors[character_id] = str(exc)
                log.exception("character %s failed to start", character_id)
                raise

    def set_user_name(self, name: str) -> None:
        """Call the person by a new name across the node, live (SPEC §11).

        The house `Config` takes it, because that is what every character is
        built from and what the settings routes read back (so the page stops
        saying it waits for a restart). Each running character takes it on her
        own copy; one still being built takes it as she lands in `start`."""
        self.base.user_name = name
        for app in list(self.apps.values()):
            app.state.rt.set_user_name(name)

    async def stop(self, character_id: str) -> None:
        async with self._lock:
            app = self.apps.pop(character_id, None)
            if app is not None:
                await app.state.rt.stop_async()
                self._tell_runtime(character_id, "stopped")
            self.states[character_id] = "offline"
            if self.primary_id == character_id:
                self.primary_id = next(iter(self.apps), None)

    async def restart(self, character_id: str) -> None:
        await self.stop(character_id)
        await self.start(character_id)

    async def start_all(self) -> None:
        for record in self.registry:
            if record.lifecycle.enabled and record.lifecycle.autostart and not record.lifecycle.review_required:
                try:
                    await self.start(record.id)
                except Exception:
                    continue

    async def stop_all(self) -> None:
        for character_id in list(self.apps)[::-1]:
            try:
                await self.stop(character_id)
            except Exception:
                log.exception("character %s failed to stop", character_id)

    def summary(self, record: CharacterRecord) -> dict[str, Any]:
        rt = self.runtime(record.id)
        activity = rt.mind.activity.state.lower() if rt and rt.mind else None
        state = "attention" if record.lifecycle.review_required else (
            activity or self.states.get(record.id, "offline"))
        return {
            "id": record.id,
            "name": record.display.name,
            "description": record.display.description,
            "creator": record.display.creator,
            "tags": list(record.display.tags),
            "blocks": _summary_blocks(record, self.base.blocks_enabled),
            "blocks_available": self.base.blocks_enabled,
            "state": state,
            "runtime_state": self.states.get(record.id, "offline"),
            "created_at": record.created_at,
            "error": self.errors.get(record.id),
            "enabled": record.lifecycle.enabled,
            "review_required": record.lifecycle.review_required,
            "loop_enabled": record.loops.mind and self.states.get(record.id) == "ready",
            "loops": {"mind": record.loops.mind, "utility": record.loops.utility,
                      "dream": record.loops.dream, "hands": record.loops.hands},
            # Her doorbell (SPEC §18.4.6). `available` is the house switch, sent
            # so the board can say on her toggle when the house is muted — the
            # toggle itself stays live, and her answer applies once it rings.
            "notify": {"enabled": record.notify.enabled,
                       "available": self.base.notify_enabled},
            # …and the same shape for her hands (SPEC §26, as amended), for the
            # same reason: `available` is the house switch MIND_TOOLS_ENABLED,
            # and the tile shows hers inert-with-a-reason when the house has not
            # installed the capability at all.
            "hands": {"enabled": record.loops.hands,
                      "available": self.base.mind_tools_enabled},
            "model": record.models.chat or self.base.chat_model,
            "voice": record.voice.voice_id or record.voice.tts_backend or self.base.tts_backend,
            "connection_profile": record.connection.profile,
            "body_backend": record.body.backend,
            "body_model": record.body.model,
            "residence": {"world": record.residence.world, "unit": record.residence.unit},
            "portrait_url": f"/api/characters/{record.id}/portrait",
            "context": rt.context.snapshot() if rt else None,
            "budget": rt.mind.budget.snapshot() if rt and rt.mind else None,
            "activity": activity,
            # what she is waiting to tell you (SPEC §32.5). Read from the live
            # runtime when there is one and from her Vault when there isn't —
            # the board lists offline characters too, and a reach-out made
            # before the last restart is exactly the one still worth showing.
            # (via getattr: a runtime mid-construction, or a stand-in, must not
            # be able to 500 the board over a badge)
            "unread": (getattr(rt, "inbox", None) or Inbox(record.paths.vault)).unread(),
            "updated_at": _last_spoken(record),
        }


def _summary_blocks(record: CharacterRecord, blocks_enabled: bool) -> list[dict[str, Any]]:
    """Installed blocks on this character for the switchboard tile (SPEC §41.8).

    `blockstore.load` is stat-cached (a character with no `vault/blocks/` pays
    one `is_dir()` stat), and a broken state file never 500s the board."""
    vault = record.paths.vault
    try:
        loaded = blockstore.load(vault)
    except Exception:
        log.exception("could not read blocks summary for %s", record.id)
        return []
    rows: list[dict[str, Any]] = []
    for item in loaded:
        spec = item.spec
        stage: str | None = None
        if spec is not None and spec.gate_var:
            try:
                val = blockstore.read_state(vault, spec)["values"].get(spec.gate_var)
                if isinstance(val, str) and val:
                    stage = val
            except Exception:
                stage = None
        enabled = bool(spec.enabled) if spec is not None else False
        rows.append({
            "name": item.name,
            "title": spec.title if spec is not None else item.name,
            "enabled": enabled,
            "active": bool(blocks_enabled and enabled),
            "stage": stage,
            "error": bool(item.error),
        })
    return rows


def _last_spoken(record: CharacterRecord) -> str | None:
    """When a line last landed in her conversation — either side of it, any
    medium — as UTC ISO, or None if she has never spoken. The transcript's mtime
    rather than its last row: one stat per tile on a board that polls, not a
    read of a file that grows for as long as she lives."""
    path = record.paths.vault / "state" / "conversation.jsonl"
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return None
    return datetime.datetime.fromtimestamp(
        stamp, datetime.timezone.utc).isoformat(timespec="seconds")


async def _turn_away(scope, receive, send, detail: str, *, status: int = 404) -> None:
    """Refuse a request in the protocol it arrived in.

    A websocket handshake cannot be answered with an HTTP response: uvicorn has
    no wire to put one on, so it logs `ASGI callable returned without completing
    handshake` and drops the connection — one line per retry, and a browser left
    with a bare 1006 that says nothing about why her room is empty. A character
    who imported as a foreign card sits exactly there: registered, page served,
    no runtime behind it until she has been reviewed (§28).

    So the socket is accepted and closed with a reason, and the frame in between
    is the `{"type":"error"}` every client already knows how to read (js/voice.js,
    world/routes/voice_ws.py). `4404` is the private-range code for "this
    character has no runtime" — a client can back off on it instead of
    reconnecting into the same wall every 1.5 seconds."""
    if scope.get("type") == "websocket":
        await receive()                          # the handshake's websocket.connect
        await send({"type": "websocket.accept"})
        await send({"type": "websocket.send",
                    "text": json.dumps({"type": "error", "message": detail})})
        await send({"type": "websocket.close", "code": 4404,
                    "reason": _close_reason(detail)})
        return
    await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)


_CLOSE_REASON_LIMIT = 123      # a close frame carries 125 bytes; 2 of them are the code


def _close_reason(detail: str) -> str:
    """*detail* cut down to what a close frame can actually carry.

    A websocket close is a control frame, and an oversized one is a protocol
    error the server raises on rather than sends — the connection then ends with
    no close frame at all, which is worse than the truncation. The whole sentence
    already went out in the error frame ahead of this; the close keeps its
    first line so a client that only ever sees `onclose` still learns something."""
    if len(detail.encode("utf-8")) <= _CLOSE_REASON_LIMIT:
        return detail
    head = detail.split(". ")[0] + "."
    if len(head.encode("utf-8")) <= _CLOSE_REASON_LIMIT:
        return head
    return detail.encode("utf-8")[:_CLOSE_REASON_LIMIT - 3].decode("utf-8", "ignore") + "..."


async def _optimize_events(utility, draft, *, model: str, instructions: str):
    """`/api/studio/optimize` as NDJSON: one line per pass, then the result.

    The run has to keep going while its lines go out, so it is a task feeding a
    queue and this generator only drains. Two consequences are deliberate. The
    status is 200 before the first pass has happened, so a failure arrives as a
    final `{"event": "error"}` line rather than as an HTTP code — the dialog
    reads the last line either way. And a client that closes the tab cancels the
    task on the way out, because there is nobody left to hand the answer to.
    """
    queue: asyncio.Queue = asyncio.Queue()

    async def run() -> None:
        try:
            result = await optimize_draft(utility, draft, model=model,
                                          instructions=instructions,
                                          on_progress=queue.put)
            await queue.put({"event": "done", "result": result.to_dict()})
        except CardOptimizeError as exc:
            await queue.put({"event": "error", "message": str(exc)})
        except asyncio.CancelledError:
            raise
        except Exception as exc:                       # pragma: no cover - defensive
            log.exception("studio: optimize failed")
            await queue.put({"event": "error",
                             "message": f"the optimisation failed: {exc}"})
        finally:
            await queue.put(None)

    task = asyncio.create_task(run())
    try:
        while True:
            event = await queue.get()
            if event is None:
                break
            yield json.dumps(event, ensure_ascii=False) + "\n"
    finally:
        task.cancel()


class _RuntimeDispatcher:
    def __init__(self, host: CharacterHost, kind: str):
        self.host = host
        self.kind = kind

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "/")
        mounted_prefix = "/api/characters/" if self.kind == "api" else "/ws/characters/"
        if path.startswith(mounted_prefix):
            path = path[len(mounted_prefix):]
        else:
            path = path.lstrip("/")
        character_id, separator, remainder = path.partition("/")
        child = self.host.apps.get(character_id)
        if not separator or child is None:
            await _turn_away(scope, receive, send, self.host.why_not_running(character_id))
            return
        target = ("/api/" if self.kind == "api" else "/ws/") + remainder
        child_scope = dict(scope)
        child_scope["path"] = target
        child_scope["raw_path"] = target.encode("utf-8")
        child_scope["root_path"] = ""
        await child(child_scope, receive, send)

