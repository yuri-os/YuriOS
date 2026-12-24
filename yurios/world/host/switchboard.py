"""The switchboard's own API (SPEC §29, §32).

The house rather than any one companion: who exists, what state each is in,
the connection profiles they share, and the four things you can do to a
character from her tile — approve her, switch her loops, archive her, or
delete her for good. Her *settings* are here too, because the tile is where
you change them.

The two destructive ones are the reason this module is worth reading before
editing: `archive` and `purge` are the only routes in the host that can lose
something, and purge is deliberately a two-step with a challenge that expires.
"""
from __future__ import annotations

import asyncio
import copy
import datetime
import json
import logging
import os
import secrets
import shutil
import time
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (JSONResponse)

from yurios.characters import (
    CharacterCloneError,
    CharacterRecord,
    ConnectionProfile,
    clone_character,
    normalize_tags,
)
from yurios.characters import archive as archive_model
from yurios.characters.connections import (MODEL_KEY_ENV_PREFIX, is_model_key_env,
                                           key_env_for_profile, valid_saved_key)
from yurios.app.providers.catalog import SERVER_URL_FIELDS, provider_for_route
from yurios.envfile import remove_env, update_env
from yurios.models import same_provider_origin, validate_provider_url
from yurios.security import is_direct_local, owner_or_loopback, require_json

from .. import rewire
from ..desktop_windows import WindowUnavailable
from .hosting import (_OPTION_KEYS, PURGE_CHALLENGE_TTL_S,
                      CharacterBusy, CharacterHost, _env_values, _card_values, _construction_fingerprint,
                      _update_soul, config_for_character, config_for_listing, env_file_path,
                      house_key_for, model_key_names, models_for, save_brain_overrides)

log = logging.getLogger("world.host")

# The card fields a profile save may carry, each with a SOUL home (§30.4).
_CARD_FIELDS = ("name", "description", "personality", "scenario", "first_mes",
                "system_prompt", "post_history_instructions", "creator_notes")


def register(app: FastAPI, host: CharacterHost, require) -> None:
    """Declare this module's routes on the host app.

    A plain closure rather than an `APIRouter` because these routes read the
    host and the registry out of the enclosing scope the way they always did,
    and rebinding them here keeps the bodies byte-identical to the single
    function they were extracted from. Declaration order is the order these
    `register` calls run in, which matters: every explicit route has to be on
    the app before `create_host_app` mounts the runtime dispatcher over
    `/api/characters`.
    """
    registry = host.registry
    base = host.base

    @app.get("/api/tray")
    async def tray_status():
        """Whether the icon is up, and if not, which of the four reasons it is.

        "I don't see the tray" is the only symptom this feature has, and it
        covers off-in-.env, no session bus, no dbus-fast and no tray host. The
        launcher prints this after start so that question is answered before it
        is asked.
        """
        tray = getattr(app.state, "tray", None)
        if tray is None:
            return {"state": "off",
                    "detail": "TRAY_ENABLED is false" if not base.tray_enabled
                              else "no session bus, or dbus-fast is not installed"}
        return tray.status()

    @app.get("/api/characters")
    async def characters():
        records = registry.list()
        rows = await asyncio.to_thread(lambda: [host.summary(record) for record in records])
        return {"version": "0.2.0", "primary": host.primary_id, "characters": rows}

    def _profile_row(item: ConnectionProfile, env: Mapping[str, str]) -> dict:
        house_key, house_set = house_key_for(base, item.endpoint)
        return {"name": item.name, "backend": item.backend, "endpoint": item.endpoint,
                "api_key_env": item.api_key_env,
                "secret_configured": bool(item.api_key_env
                                          and env.get(item.api_key_env, "").strip()),
                # the house's key for this address, which a profile here with
                # no key of its own is sent (SPEC §31.2) — by name, never value
                "house_key": house_key, "house_key_set": house_set,
                "used_by": [record.id for record in registry
                            if record.connection.profile == item.name]}

    @app.get("/api/connections")
    async def connections():
        """The profiles, and the names — never the values — of the model keys
        already set on this node, so a profile can be pointed at one rather
        than have the same key pasted into a second line."""
        env = _env_values(base, None)
        return {"profiles": [_profile_row(item, env) for item in host.connections.list()],
                "key_envs": model_key_names(base)}

    def _typed_key(body: Mapping) -> str:
        api_key = body.get("api_key")
        if api_key is not None and not isinstance(api_key, str):
            raise HTTPException(400, "api_key must be a string")
        api_key = (api_key or "").strip()
        if api_key and not valid_saved_key(api_key):
            raise HTTPException(400, "an API key is one line of printable characters, "
                                     "with no spaces, quotes or backslashes")
        return api_key

    async def _store_key(profile_name: str, api_key: str) -> tuple[str, str]:
        """Write a typed key to the host `.env` under the profile's own variable
        — never the house OpenRouter line, or one another profile may be
        pointed at — and say if the process environment shadows it."""
        key_env = key_env_for_profile(profile_name)
        await asyncio.to_thread(update_env, env_file_path(base), {key_env: api_key})
        shadow = os.environ.get(key_env)
        warning = ""
        if shadow is not None and shadow.strip() != api_key:
            warning = (f"{key_env} is also set in the server's environment, which "
                       "wins over .env — the saved key is not the one in use")
        return key_env, warning

    async def _save_profile(profile: ConnectionProfile, *,
                            rebind_key: bool = False) -> dict[str, list[str]]:
        """Upsert, then move every running character on it onto it (§31.4)."""
        host.connections.upsert(profile, rebind_key=rebind_key)
        applied: dict[str, list[str]] = {}
        for record in registry:
            if record.connection.profile == profile.name and host.runtime(record.id) is not None:
                applied[record.id] = (await host.retune(record))["applied"]
        return applied

    def _check_key_origin(key_env: str, endpoint: str, *,
                          profile_name: str,
                          existing: ConnectionProfile | None) -> None:
        """Prevent repointing an existing secret env var at a different origin (HIGH-09)."""
        if not key_env or not endpoint:
            return
        bound = host.connections.key_origin(key_env)
        if bound and not same_provider_origin(bound, endpoint):
            raise HTTPException(
                400,
                f"{key_env} is already bound to another endpoint origin — "
                "enter api_key for this endpoint instead",
            )
        if (existing is not None and existing.api_key_env == key_env
                and existing.endpoint
                and not same_provider_origin(existing.endpoint, endpoint)):
            raise HTTPException(
                400,
                f"changing {profile_name}'s endpoint origin requires re-entering "
                f"api_key rather than reusing {key_env}",
            )
        for other in host.connections.list():
            if other.name == profile_name or other.api_key_env != key_env or not other.endpoint:
                continue
            if not same_provider_origin(other.endpoint, endpoint):
                raise HTTPException(
                    400,
                    f"{key_env} is already bound to another endpoint origin — "
                    "enter api_key for this endpoint instead",
                )

    @app.put("/api/connections/{profile_name}")
    async def save_connection(profile_name: str, request: Request):
        """Save a profile, and with it — when `api_key` is sent — its key (SPEC §31.1).

        The key is write-only: it goes to the host `.env` under the profile's
        `YURIOS_MODEL_API_KEY_*` variable and is never stored in the profile,
        never returned, and never written to the registry. Without this, a
        server with "Require API key" on could only be reached by hand-editing
        two files the switchboard otherwise owns."""
        if not owner_or_loopback(request):
            raise HTTPException(403, "owner access required")
        require_json(request)
        body = await request.json()
        if not isinstance(body, Mapping):
            raise HTTPException(400, "connection profile must be a JSON object")
        api_key = _typed_key(body)
        key_env = key_env_for_profile(profile_name) if api_key \
            else str(body.get("api_key_env") or "").strip()
        endpoint = str(body.get("endpoint") or "").strip()
        try:
            if endpoint:
                endpoint = validate_provider_url(endpoint, label="endpoint")
            profile = ConnectionProfile(
                name=profile_name,
                backend=str(body.get("backend") or "litellm").strip(),
                endpoint=endpoint,
                api_key_env=key_env,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not api_key and key_env:
            _check_key_origin(
                key_env, profile.endpoint,
                profile_name=profile_name,
                existing=host.connections.get(profile_name),
            )
        warning = ""
        if api_key:
            _, warning = await _store_key(profile_name, api_key)
        applied = await _save_profile(profile, rebind_key=bool(api_key))
        env = _env_values(base, None)
        return {"profile": _profile_row(profile, env), "applied": applied,
                "warning": warning}

    @app.put("/api/characters/{character_id}/connection/key")
    async def give_her_connection_a_key(character_id: str, request: Request):
        """Give her connection profile a key, from the picker that was refused
        for want of one (SPEC §31.1) — her room, her settings page, the studio.

        Either a new key (`api_key`, written under the profile's own variable)
        or one already on the node by name (`api_key_env`). The profile's
        address is untouched, every character on it is retuned, and with
        `provider` the listing that was refused is asked again, so the picker
        fills in the same step."""
        if not owner_or_loopback(request):
            raise HTTPException(403, "owner access required")
        require_json(request)
        record = require(character_id)
        body = await request.json()
        if not isinstance(body, Mapping):
            raise HTTPException(400, "a key must be sent as a JSON object")
        api_key = _typed_key(body)
        chosen = str(body.get("api_key_env") or "").strip()
        house = body.get("house_key") is True       # the house's key: none of its own
        if not api_key and not chosen and not house:
            raise HTTPException(400, "send api_key, api_key_env naming a key on this node, "
                                     "or house_key")
        if chosen and chosen not in model_key_names(base):
            raise HTTPException(422, f"{chosen} is not a model key set on this node")
        name = record.connection.profile
        current = host.connections.get(name)
        if not api_key and chosen and current and current.endpoint:
            _check_key_origin(chosen, current.endpoint, profile_name=name, existing=current)
        warning = ""
        try:
            profile = ConnectionProfile(
                name=name, backend=current.backend if current else "litellm",
                endpoint=current.endpoint if current else "",
                api_key_env=key_env_for_profile(name) if api_key else chosen)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if api_key:
            _, warning = await _store_key(name, api_key)
        applied = await _save_profile(profile, rebind_key=bool(api_key))
        result: dict = {"profile": _profile_row(profile, _env_values(base, None)),
                        "applied": applied, "warning": warning}
        provider = str(body.get("provider") or "").strip()
        if provider:
            result["listing"] = await host.list_models(record, provider)
        return result

    @app.delete("/api/connections/keys/{key_env}")
    async def forget_model_key(key_env: str, profile: str = ""):
        """Take a saved model key out of `.env` altogether (SPEC §31.1).

        A key typed on the board is written under a profile's own name; moving
        that profile to another key used to leave the line there for good, with
        nothing on the board that could clear it. Only a `YURIOS_MODEL_API_KEY_*`
        line goes, and only once no profile but *profile* points at it — that
        one is moved to no key of its own (the house's, on the house's address)
        and everyone on it retuned."""
        if not key_env.startswith(MODEL_KEY_ENV_PREFIX) or not is_model_key_env(key_env):
            raise HTTPException(400, f"only a {MODEL_KEY_ENV_PREFIX}* key can be forgotten here")
        users = [item.name for item in host.connections.list()
                 if item.api_key_env == key_env and item.name != profile]
        if users:
            raise HTTPException(409, f"{', '.join(users)} still use{'s' if len(users) == 1 else ''} "
                                     f"{key_env} — point {'it' if len(users) == 1 else 'them'} "
                                     "at another key first")
        removed = await asyncio.to_thread(remove_env, env_file_path(base), [key_env])
        host.connections.forget_key_origin(key_env)
        applied: dict[str, list[str]] = {}
        row = None
        mine = host.connections.get(profile) if profile else None
        if mine is not None and mine.api_key_env == key_env:
            moved = ConnectionProfile(name=mine.name, backend=mine.backend,
                                      endpoint=mine.endpoint, api_key_env="")
            applied = await _save_profile(moved)
            row = _profile_row(moved, _env_values(base, None))
        warning = ""
        if key_env in os.environ:
            warning = (f"{key_env} is also set in the server's environment, which this "
                       "cannot clear — it stays in use until the server starts without it")
        return {"forgotten": key_env, "removed": bool(removed), "profile": row,
                "applied": applied, "key_envs": model_key_names(base), "warning": warning}

    @app.delete("/api/connections/{profile_name}")
    async def delete_connection(profile_name: str):
        if host.connections.get(profile_name) is None:
            raise HTTPException(404, f"no connection profile named {profile_name}")
        users = [record.display.name or record.id for record in registry
                 if record.connection.profile == profile_name]
        if users:
            raise HTTPException(409, f"{', '.join(users)} still use{'s' if len(users) == 1 else ''} "
                                     f"{profile_name} — move them to another profile first")
        host.connections.remove(profile_name)
        return {"deleted": profile_name}

    @app.get("/api/connections/{profile_name}/check")
    async def check_connection(profile_name: str, character: str, provider: str = ""):
        """Ask the profile's server what it serves, as she would reach it (SPEC §31.1).

        The same listing her model picker reads (SPEC §11), through the config
        she would have on this profile with her model on that server — so a key
        that is missing, wrong, or meant for another url shows up here, before
        her next turn. The server is the one named (`provider`), else the house
        server whose url the profile names, else the one her model is on."""
        record = require(character)
        profile = host.connections.get(profile_name)
        if profile is None:
            raise HTTPException(404, f"no connection profile named {profile_name}")
        if not provider:
            endpoint = profile.endpoint.rstrip("/")
            provider = next((name for name, field in SERVER_URL_FIELDS.items()
                             if endpoint and str(getattr(base, field) or "").rstrip("/") == endpoint),
                            "")
        if not provider:
            mine = provider_for_route(config_for_character(base, record, profile).chat_model)
            provider = mine if mine in SERVER_URL_FIELDS or not profile.endpoint \
                else "openai_compatible"
        if not provider:
            return {"provider": "", "url": "", "models": [],
                    "error": "her model is not served by a server this profile can point at"}
        cfg = config_for_listing(base, record, profile, provider)
        field = SERVER_URL_FIELDS.get(provider)
        result = await models_for(base, record, profile, provider)
        return {"provider": provider, "url": str(getattr(cfg, field) or "") if field else "",
                **result}

    @app.get("/api/characters/{character_id}/profile")
    async def get_settings(character_id: str):
        record = require(character_id)
        _, card = _card_values(record)
        profile = host.connections.get(record.connection.profile)
        return {"settings": {
            "name": record.display.name, "description": record.display.description,
            "tags": list(record.display.tags),
            "model": record.models.chat, "utility_model": record.models.utility,
            "voice": record.voice.voice_id,
            "connection": profile.backend if profile else "",
            "connection_profile": record.connection.profile,
            "body_backend": record.body.backend, "body_model": record.body.model,
            "enabled": record.lifecycle.enabled, "review_required": record.lifecycle.review_required,
            "mind": record.loops.mind, "utility": record.loops.utility,
            "dream": record.loops.dream, "hands": record.loops.hands,
            "notify": record.notify.enabled,
            # The house switch behind her hands, read-only here: a toggle that
            # quietly does nothing is worse than one shown inert with the
            # reason on it.
            "hands_available": base.mind_tools_enabled,
            # The house switch behind her doorbell, read-only here. Her toggle
            # stays live either way (SPEC §18.4.6); this only lets the form say
            # that nothing rings while the house is muted.
            "notify_available": base.notify_enabled,
            "personality": card.get("personality", ""),
            "scenario": card.get("scenario", ""),
            "first_mes": card.get("first_mes", ""),
        }}

    @app.patch("/api/characters/{character_id}/profile")
    async def save_settings(character_id: str, request: Request):
        current = require(character_id)
        body = await request.json()
        if not isinstance(body, Mapping):
            raise HTTPException(400, "character profile must be a JSON object")
        forbidden = {"endpoint", "api_key_env"}.intersection(body)
        if forbidden:
            field = sorted(forbidden)[0]
            raise HTTPException(
                400, f"{field} is host-owned; select a connection_profile instead")
        record = copy.deepcopy(current)
        built_with = _construction_fingerprint(current, base.notify_enabled)
        # A blank name is not a rename: the registry has always ignored one, and
        # the card and `soul.yaml` must not take the blank the registry refused.
        name = str(body.get("name") or "").strip()
        if name:
            record.display.name = name
        if "description" in body:
            record.display.description = str(body["description"])
        tags_changed = False
        if "tags" in body:
            try:
                next_tags = normalize_tags(body["tags"])
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            if next_tags != list(current.display.tags):
                record.display.tags = next_tags
                tags_changed = True
        try:
            if "model" in body:
                record.models.chat = rewire.model_route(body["model"])
            if "utility_model" in body:
                record.models.utility = rewire.model_route(body["utility_model"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if "voice" in body:
            record.voice.voice_id = str(body["voice"])
        if "connection_profile" in body:
            profile = str(body["connection_profile"])
            if host.connections.get(profile) is None:
                raise HTTPException(400, "unknown connection profile")
            record.connection.profile = profile
        if "body_backend" in body:
            backend = str(body["body_backend"])
            if backend not in {"", "vrm", "live2d"}:
                raise HTTPException(400, "body backend must be vrm or live2d")
            record.body.backend = backend
        if "body_model" in body:
            record.body.model = str(body["body_model"])
        # …and her own model knobs, accepted here too, so one save can move a
        # model and the temperature it wants together (an empty value clears).
        try:
            save_brain_overrides(record, {key: value for key, value in body.items()
                                          if key in _OPTION_KEYS}, base)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        for key in ("mind", "utility", "dream", "hands"):
            if key in body:
                setattr(record.loops, key, bool(body[key]))
        if "notify" in body:
            record.notify.enabled = bool(body["notify"])
        if "enabled" in body:
            record.lifecycle.enabled = bool(body["enabled"])
        if "autostart" in body:
            record.lifecycle.autostart = bool(body["autostart"])
        # A card field reaches the SOUL only where the save *moved* it (§30.4).
        # "Moved" is measured against what `get_settings` showed, read the same
        # way: a client that posts the whole form must not rewrite her sections
        # with what it was handed — for a character with no card.json (one seeded
        # from `soul-src/`) that is blanks, and replacing `## Identity` with a
        # blank erases who she is.
        _, shown_card = _card_values(current)
        shown = {key: str(shown_card.get(key) or "") for key in _CARD_FIELDS}
        shown["name"] = current.display.name
        shown["description"] = current.display.description
        card_fields: dict[str, Any] = {}
        for key in _CARD_FIELDS:
            if key not in body:
                continue
            value = name if key == "name" else str(body[key])
            if key == "name" and not value:
                continue
            if value != shown[key]:
                card_fields[key] = value
        if tags_changed:
            card_fields["tags"] = list(record.display.tags)
        if card_fields:
            wrapper, card = _card_values(record)
            for key, value in card_fields.items():
                card[key] = list(value) if key == "tags" else str(value)
            record.paths.card_json.parent.mkdir(parents=True, exist_ok=True)
            record.paths.card_json.write_text(
                json.dumps(wrapper, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8")
            _update_soul(record, card_fields)
            try:
                from yurios.app import vaultgit
                await asyncio.to_thread(vaultgit.commit, record.paths.vault,
                                        "user: edit character card", now=True)
            except Exception:
                log.exception("could not commit character-card edit")
        was_running = host.runtime(character_id) is not None
        if record.lifecycle.review_required:
            record.lifecycle.review_required = False
            record.lifecycle.enabled = True
            record.lifecycle.autostart = True
        registry.upsert(record)
        applied: list[str] = []
        if was_running and not record.lifecycle.enabled:
            await host.stop(character_id)
        elif was_running:
            # Which model she thinks with is not worth a rebuild (SPEC §31.4):
            # unless this save moved something the runtime was *built* with, she
            # keeps her session, her mind and her voice, and simply answers the
            # next line through the new brain.
            if _construction_fingerprint(record, base.notify_enabled) != built_with:
                await host.restart(character_id)
            else:
                applied = (await host.retune(record))["applied"]
                if "mind" in body:
                    await host.runtime(character_id).set_mind_enabled(record.loops.mind)
                if "hands" in body:
                    host.runtime(character_id).set_hands_enabled(record.loops.hands)
        elif record.lifecycle.enabled:
            await host.start(character_id)
        return {"character": host.summary(record), "applied": applied}

    @app.put("/api/characters/{character_id}/tags")
    async def save_tags(character_id: str, request: Request):
        """Update only a character's user-defined tags — persists to registry,
        card.json, and soul.yaml without restarting a running character or
        approving a parked one."""
        current = require(character_id)
        body = await request.json()
        if not isinstance(body, Mapping) or "tags" not in body:
            raise HTTPException(400, "send a JSON object with a 'tags' field")
        try:
            next_tags = normalize_tags(body["tags"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        record = copy.deepcopy(current)
        if next_tags != list(current.display.tags):
            record.display.tags = next_tags
            wrapper, card = _card_values(record)
            card["tags"] = list(next_tags)
            record.paths.card_json.parent.mkdir(parents=True, exist_ok=True)
            record.paths.card_json.write_text(
                json.dumps(wrapper, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8")
            _update_soul(record, {"tags": list(next_tags)})
            try:
                from yurios.app import vaultgit
                await asyncio.to_thread(vaultgit.commit, record.paths.vault,
                                        "user: edit character tags", now=True)
            except Exception:
                log.exception("could not commit character-tags edit")
            registry.upsert(record)
        return {"character": host.summary(record), "tags": list(record.display.tags)}

    @app.post("/api/characters/{character_id}/approve")
    async def approve(character_id: str, body: dict[str, Any] | None = None):
        """Say out loud what saving her settings has always said quietly.

        A card written elsewhere imports parked (SPEC §28) and the only way out
        used to be a side effect of some other save — nothing on the switchboard
        named the act. This does the one thing and nothing else: review cleared,
        enabled, autostart on, runtime up. A start that fails leaves her approved
        and reports why, because "she is allowed to run" and "she ran" are two
        different facts and the dashboard shows both.

        `{"hands": false}` is the narrower yes (SPEC §30.3): she runs, and her
        `hands` switch is off before her first tick, so somebody else's card gets
        to talk without also getting this machine's tools. Left out, the switch
        stays as her record has it."""
        hands = (body or {}).get("hands")
        if hands is not None and not isinstance(hands, bool):
            raise HTTPException(422, "hands is true or false")
        record = copy.deepcopy(require(character_id))
        if hands is not None:
            record.loops.hands = hands
        record.lifecycle.review_required = False
        record.lifecycle.enabled = True
        record.lifecycle.autostart = True
        registry.upsert(record)
        started, detail = True, None
        running = host.runtime(character_id)
        if running is not None:
            running.set_hands_enabled(record.loops.hands)
        else:
            try:
                await host.start(character_id)
            except Exception as exc:                       # already logged by start()
                started, detail = False, str(exc)
        return {"character": host.summary(record), "started": started, "error": detail}

    @app.post("/api/characters/{character_id}/start")
    async def start_character(character_id: str):
        """Bring a reviewed, enabled character up without changing her review."""
        record = require(character_id)
        if record.lifecycle.review_required or not record.lifecycle.enabled:
            raise HTTPException(
                409, "character is disabled or still requires review")
        started, detail = True, None
        if host.runtime(character_id) is None:
            try:
                await host.start(character_id)
            except CharacterBusy:
                raise                                      # the host answers 409
            except Exception as exc:                       # already logged by start()
                started, detail = False, str(exc)
                raise HTTPException(500, detail) from exc
        return {"character": host.summary(record), "started": started, "error": detail}

    @app.post("/api/characters/{character_id}/stop")
    async def stop_character(character_id: str):
        """Take her runtime down without archiving the tree."""
        record = require(character_id)
        await host.stop(character_id)
        await _close_window(character_id)
        return {"character": host.summary(record), "stopped": True}

    async def _close_window(character_id: str) -> None:
        await close_window(app, character_id)

    def _on_this_machine(request: Request) -> None:
        if not is_direct_local(request):
            raise HTTPException(403, "the desktop window opens on the machine the house "
                                     "runs on — use this from that machine")

    @app.delete("/api/characters/{character_id}/desktop")
    async def put_away(character_id: str, request: Request):
        """Close her desktop window — what the window's own ✕ calls (SPEC §6.5).

        The page cannot close a frameless window it did not open, so it asks the
        host, which spawned the process and can end it. `closed: false` means
        there was no window of the host's to close, and the page falls back to
        `window.close()`, which is right for a frame the host did not open.
        """
        _on_this_machine(request)
        require(character_id)
        closed = await asyncio.to_thread(app.state.desktop_windows.close, character_id)
        return {"id": character_id, "closed": closed}

    @app.post("/api/characters/{character_id}/desktop")
    async def float_on_desktop(character_id: str, request: Request):
        """Float her on this machine's desktop (SPEC §6.5), from the board or the tray.

        Loopback only, and not merely owner-only: the window opens on the screen
        of the machine the house runs on, so a phone that is paired and
        authenticated still has no business putting her there.
        """
        _on_this_machine(request)
        record = require(character_id)
        if record.lifecycle.review_required:
            raise HTTPException(409, "she still requires review")
        if host.runtime(character_id) is None:
            raise HTTPException(409, f"{record.display.name} is not running")
        try:
            opened = app.state.desktop_windows.open(character_id,
                                                    title=record.display.name)
        except WindowUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        return {"id": character_id, "opened": opened, "already_open": not opened}

    @app.post("/api/characters/{character_id}/clone")
    async def clone(character_id: str, request: Request):
        """Duplicate the whole companion under a new id (SPEC §36.3)."""
        require(character_id)
        body = await request.json() if await request.body() else {}
        if body and not isinstance(body, Mapping):
            raise HTTPException(400, "clone request must be a JSON object")
        body = body or {}
        async with app.state.lifecycle_lock:
            host._busy[character_id] = "cloned"
            was_running = host.runtime(character_id) is not None
            source_error = None
            try:
                if was_running:
                    await host.stop(character_id)
                try:
                    # Copy a quiet tree. The worker may take minutes for a
                    # lived-in Vault; the other rooms must keep answering.
                    copy_task = asyncio.create_task(asyncio.to_thread(
                        clone_character, registry, character_id,
                        name=str(body.get("name") or "") or None,
                        character_id=str(body.get("character_id") or "") or None,
                        publish=False))
                    try:
                        record = await asyncio.shield(copy_task)
                    except asyncio.CancelledError:
                        # A cancelled HTTP request cannot abandon a worker
                        # still copying into the character directory.
                        abandoned = await copy_task
                        await asyncio.to_thread(shutil.rmtree, abandoned.paths.root)
                        raise
                    try:
                        registry.add(record)
                    except Exception:
                        await asyncio.to_thread(shutil.rmtree, record.paths.root)
                        raise
                except CharacterCloneError as exc:
                    raise HTTPException(400, str(exc)) from exc
            finally:
                host._busy.pop(character_id, None)
                if was_running:
                    # Reported, never raised: raising here would replace the
                    # clone's own answer — a 201 for a copy already in the
                    # registry, or the 400 that says why there is none.
                    try:
                        await host.start(character_id)
                    except Exception as exc:       # already logged by start()
                        source_error = str(exc)
            started, detail = False, None
            if record.lifecycle.enabled and not record.lifecycle.review_required:
                try:
                    await host.start(record.id)
                    started = True
                except Exception as exc:                   # already logged by start()
                    started, detail = False, str(exc)
            return JSONResponse(
                {"character": host.summary(record), "started": started,
                 "error": detail, "source_error": source_error},
                status_code=201)

    @app.patch("/api/characters/{character_id}/loop")
    async def set_loop(character_id: str, request: Request):
        record = copy.deepcopy(require(character_id))
        enabled = bool((await request.json()).get("enabled"))
        record.loops.mind = enabled
        registry.upsert(record)
        rt = host.runtime(character_id)
        if rt is None and record.lifecycle.enabled:
            await host.start(character_id)
            rt = host.runtime(character_id)
        if rt is not None:
            await rt.set_mind_enabled(enabled)
        return {"character": host.summary(record)}

    @app.patch("/api/characters/{character_id}/controls")
    async def controls(character_id: str, request: Request):
        record = copy.deepcopy(require(character_id))
        body = await request.json()
        restart = False
        for key in ("mind", "utility", "dream", "hands"):
            if key in body:
                value = bool(body[key])
                # `hands` reaches a running mind live (`set_hands_enabled`), so
                # it is not a reason to take her conversation down — and it must
                # not be, because revoking it is the kill switch and a kill
                # switch that needs a restart is not one.
                restart = restart or (key not in ("mind", "hands")
                                      and value != getattr(record.loops, key))
                setattr(record.loops, key, value)
        # Her doorbell rides the same endpoint as the loop switches because it is
        # the same kind of thing to the person flipping it. It restarts her for
        # the same reason `utility`/`dream` do: the NotifyChannel is built once,
        # when the channel manager starts, so nothing else picks this up. With
        # the house switch off no channel is built either way, so the toggle —
        # live then too (SPEC §18.4.6) — only records her answer.
        if "notify" in body:
            value = bool(body["notify"])
            restart = restart or (base.notify_enabled and value != record.notify.enabled)
            record.notify.enabled = value
        registry.upsert(record)
        if restart and host.runtime(character_id):
            await host.restart(character_id)
        else:
            rt = host.runtime(character_id)
            if rt is not None and "mind" in body:
                await rt.set_mind_enabled(record.loops.mind)
            if rt is not None and "hands" in body:
                rt.set_hands_enabled(record.loops.hands)
        return {"character": host.summary(record)}

    @app.post("/api/characters/{character_id}/archive")
    async def archive(character_id: str):
        async with app.state.lifecycle_lock:
            target = await archive_character(app, host, require(character_id))
            return {"archived": True, "id": character_id, "archive": target}

    @app.get("/api/archives")
    async def archives():
        """Every parked companion under `data/archives/` (SPEC §29.6, §36)."""
        return {"archives": archive_model.list_archives(registry.data_root)}

    @app.post("/api/archives/{name}/restore")
    async def restore_archive(name: str, request: Request):
        """Move an archived tree back onto the board (SPEC §29.6)."""
        parsed = archive_model.parse_archive_name(name)
        if parsed is None or "/" in name or "\\" in name or name in (".", ".."):
            raise HTTPException(400, "not an archive name")
        source = (registry.data_root / "archives" / name).resolve()
        archives_root = (registry.data_root / "archives").resolve()
        try:
            source.relative_to(archives_root)
        except ValueError:
            raise HTTPException(400, "not an archive name") from None
        if not source.is_dir():
            raise HTTPException(404, f"no archive called {name}")
        body = await request.json() if await request.body() else {}
        if body and not isinstance(body, Mapping):
            raise HTTPException(400, "restore request must be a JSON object")
        body = body or {}
        snapshot = archive_model.read_snapshot(source)
        default_id = parsed[0]
        if snapshot and isinstance(snapshot.get("record"), Mapping):
            default_id = str(snapshot["record"].get("id") or default_id)
        character_id = str(body.get("id") or default_id).strip() or default_id
        start = bool(body.get("start"))
        dest = registry.data_root / "characters" / character_id
        # Build the row before anything moves: constructing it is what validates the
        # id, and an id that reaches the filesystem first can name a path outside
        # characters/.
        try:
            if snapshot is not None:
                record = archive_model.record_from_snapshot(
                    snapshot, character_id=character_id, dest_root=dest,
                    data_root=registry.data_root)
            else:
                record = archive_model.record_from_tree(source, character_id, dest)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        async with app.state.lifecycle_lock:
            if registry.get(character_id) is not None or dest.exists():
                raise HTTPException(409, f"character already exists: {character_id}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.replace(source, dest)
            except OSError as exc:
                raise HTTPException(500, "could not move archive back onto the board") \
                    from exc
            try:
                registry.add(record)
            except Exception as exc:
                try:
                    os.replace(dest, source)
                except OSError as rollback:
                    log.exception("unarchive rollback failed for %s", name)
                    raise HTTPException(
                        500, "unarchive registry update failed and data rollback failed") \
                        from rollback
                raise HTTPException(
                    500, "unarchive registry update failed; archive restored") from exc
            started, detail = False, None
            if start:
                record.lifecycle.review_required = False
                record.lifecycle.enabled = True
                record.lifecycle.autostart = True
                registry.upsert(record)
                try:
                    await host.start(record.id)
                    started = True
                except Exception as exc:                   # already logged by start()
                    started, detail = False, str(exc)
            return {"character": host.summary(record), "started": started,
                    "error": detail}

    @app.post("/api/characters/{character_id}/purge/prepare")
    async def prepare_purge(character_id: str):
        require(character_id)
        now = time.monotonic()
        challenges: dict[str, tuple[str, float]] = app.state.purge_challenges
        for token, (_owner, expires) in list(challenges.items()):
            if expires <= now:
                challenges.pop(token, None)
        while len(challenges) >= 128:
            challenges.pop(next(iter(challenges)))
        challenge = secrets.token_urlsafe(24)
        challenges[challenge] = (character_id, now + PURGE_CHALLENGE_TTL_S)
        return JSONResponse(
            {"challenge": challenge, "expires_in": PURGE_CHALLENGE_TTL_S},
            headers={"Cache-Control": "no-store"})

    @app.delete("/api/characters/{character_id}/purge")
    async def purge(character_id: str, request: Request):
        if request.headers.get("content-type", "").split(";", 1)[0].lower() != \
                "application/json":
            raise HTTPException(415, "purge confirmation must be a JSON body")
        try:
            body = await request.json()
        except (TypeError, ValueError):
            raise HTTPException(400, "purge confirmation must be valid JSON") from None
        challenge = body.get("challenge") if isinstance(body, Mapping) else None
        if not isinstance(challenge, str) or len(challenge) > 128:
            raise HTTPException(400, "valid purge challenge required")
        entry = app.state.purge_challenges.pop(challenge, None)
        if (entry is None or entry[0] != character_id or
                entry[1] <= time.monotonic()):
            raise HTTPException(400, "purge challenge is invalid or expired")

        async with app.state.lifecycle_lock:
            record = require(character_id)
            was_running = host.runtime(character_id) is not None
            await host.stop(character_id)
            tombstone_root = registry.data_root / ".purging"
            tombstone_root.mkdir(parents=True, exist_ok=True)
            tombstone = tombstone_root / f"{record.id}-{secrets.token_hex(12)}"
            try:
                os.replace(record.paths.root, tombstone)
            except OSError as exc:
                if was_running:
                    await host.start(character_id)
                raise HTTPException(500, "could not stage character for purge") from exc
            try:
                registry.remove(character_id)
            except Exception as exc:
                try:
                    os.replace(tombstone, record.paths.root)
                except OSError as rollback:
                    log.exception("purge rollback failed for %s", character_id)
                    raise HTTPException(
                        500, "purge registry update failed and data rollback failed") \
                        from rollback
                if was_running:
                    try:
                        await host.start(character_id)
                    except Exception:
                        log.exception("purge runtime restore failed for %s", character_id)
                raise HTTPException(500, "purge registry update failed; data restored") from exc

            host.states.pop(character_id, None)
            if host.primary_id == character_id:
                host.primary_id = next((r.id for r in registry if r.lifecycle.enabled), None)
            await _close_window(character_id)
            cleanup_pending = False
            try:
                shutil.rmtree(tombstone)
            except OSError:
                cleanup_pending = True
                log.exception("purge tombstone cleanup failed for %s", character_id)
            return {"purged": True, "id": character_id,
                    "cleanup_pending": cleanup_pending}


async def close_window(app: FastAPI, character_id: str) -> None:
    """A window left floating over a character who is gone is a broken one.

    Only where *you* took her down — stop, archive, purge. A restart for a
    profile change also passes through `host.stop`, and the page rides that
    out on its own reconnect, so the host's stop is not the place for this.
    """
    await asyncio.to_thread(app.state.desktop_windows.close, character_id)


async def archive_character(app: FastAPI, host: CharacterHost,
                            record: CharacterRecord) -> str:
    """Stop her and move her root under `archives/` with its row (SPEC §29.6).

    The caller holds `app.state.lifecycle_lock`. Restoring a backup in her place
    archives her through this first, so the state it replaces is one unarchive
    away rather than gone. Answers the archive folder's name.
    """
    registry = host.registry
    character_id = record.id
    was_running = host.runtime(character_id) is not None
    await host.stop(character_id)
    archive_root = registry.data_root / "archives"
    archive_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = archive_root / f"{record.id}-{stamp}"
    if target.exists():
        if was_running:
            await host.start(character_id)
        raise HTTPException(409, "archive target already exists")
    snapshot = archive_model.snapshot_payload(record, registry.data_root)
    try:
        os.replace(record.paths.root, target)
    except OSError as exc:
        if was_running:
            await host.start(character_id)
        raise HTTPException(500, "could not move character into archive") from exc
    try:
        archive_model.write_snapshot(target, snapshot)
    except OSError:
        log.exception("could not write archive snapshot for %s", character_id)
    try:
        registry.remove(character_id)
    except Exception as exc:
        try:
            os.replace(target, record.paths.root)
        except OSError as rollback:
            log.exception("archive rollback failed for %s", character_id)
            raise HTTPException(
                500, "archive registry update failed and data rollback failed") \
                from rollback
        if was_running:
            try:
                await host.start(character_id)
            except Exception:
                log.exception("archive runtime restore failed for %s", character_id)
        raise HTTPException(500, "archive registry update failed; data restored") from exc
    host.states.pop(character_id, None)
    if host.primary_id == character_id:
        host.primary_id = next((r.id for r in registry if r.lifecycle.enabled), None)
    await close_window(app, character_id)
    return target.name
