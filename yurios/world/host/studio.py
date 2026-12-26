"""The card studio: writing a companion, and what she looks like (SPEC §30).

Import a card, edit the draft, derive her setting, choose her face, curate the
scenes her camera may compose, and export the whole of her back out as a PNG
somebody else can boot. One surface, because in the studio they are one job.

Two rules run through all of it. A card that did not come from YuriOS stays
disabled until it has been read (`_refused` is the shape of that refusal), and
what leaves in an export is filtered by `characters/privacy.py` — your name,
her memory of you and her journal stay on the machine.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
from pathlib import Path
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import (FileResponse, JSONResponse, Response, StreamingResponse)

from yurios.characters import (
    CharacterImporter,
    CharacterRecord,
)
from yurios.characters import appearance, selfiebook, shipped, thumbs
from yurios.world.routes.camera import SelfieRequest
from yurios.characters import studio as studio_model
from yurios.characters import setting as setting_model
from yurios.characters.creator import create_character, template_draft
from yurios.characters.exporter import ExportOptions, build_export, preview_export
from yurios.characters.optimize import CardOptimizeError, optimize_draft
from yurios.characters.privacy import CardExportError
from yurios.app.providers.catalog import provider_models
from yurios.security import json_object, sent

from .hosting import (_IMAGE_LIMITS, MAX_OPTIMIZER_DRAFT_BYTES,
                      MAX_OPTIMIZER_INSTRUCTIONS, SELFIE_PAGE, CharacterHost, _image_field,
                      _images,
                      _optimize_events, _sync_card_json)

log = logging.getLogger("world.host")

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

    @app.post("/api/characters/import")
    async def import_card(file: UploadFile):
        payload = await file.read(32 * 1024 * 1024 + 1)
        try:
            record = await asyncio.to_thread(CharacterImporter(registry).import_card, payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"character": host.summary(record)}

    # The cards that ship in the install's `cards/` (SPEC §30.8): listed a page
    # at a time by the import dialog, and imported by the same importer as an
    # upload — so under review, like every other card (§30.3).
    def _shipped(name: str) -> Path:
        path = shipped.card_path(name)
        if path is None:
            raise HTTPException(404, f"no shipped card called {name}")
        return path

    @app.get("/api/cards")
    async def shipped_cards(offset: int = 0, limit: int = shipped.PAGE_SIZE):
        return await asyncio.to_thread(shipped.page, offset, limit)

    @app.get("/api/cards/{name}/thumb")
    async def shipped_card_thumb(name: str):
        path = _shipped(name)
        try:
            # trimmed: a card padded out to 512 x 768 is mostly bars at this size
            thumb = await asyncio.to_thread(
                thumbs.thumbnail, path, registry.data_root / "cache" / "cards", trim=True)
        except (OSError, ValueError) as exc:
            raise HTTPException(415, "that card is not an image Pillow can read") from exc
        # the listing stamps the URL with the card's mtime and the thumbnail
        # kind as `?v=` (`thumb_v`), so a day's freshness never shows a stale face
        return FileResponse(thumb, media_type="image/webp",
                            headers={"Cache-Control": "private, max-age=86400"})

    @app.post("/api/cards/{name}/import")
    async def import_shipped_card(name: str):
        path = _shipped(name)
        try:
            record = await asyncio.to_thread(CharacterImporter(registry).import_card, path)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"character": host.summary(record)}

    @app.get("/api/characters/{character_id}/portrait")
    async def portrait(character_id: str):
        path = require(character_id).paths.portrait
        if not path.is_file():
            raise HTTPException(404, "portrait unavailable")
        # One stable URL whose bytes genuinely change — a fresh install on the port
        # a previous one used, a forge re-render, a portrait the user replaced. With
        # only the ETag and Last-Modified FileResponse sends, a browser is free to
        # invent its own freshness window and show yesterday's face for hours;
        # no-cache makes it ask, and the ETag still answers 304 when nothing moved.
        return FileResponse(path, media_type="image/png",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/api/characters/{character_id}/selfies/{name}")
    async def selfie(character_id: str, name: str):
        base = require(character_id).paths.selfies.resolve()
        raw = base / name
        if raw.is_symlink():
            raise HTTPException(404, "no such selfie")
        path = raw.resolve()
        if path.parent != base or path.suffix.lower() != ".png" or not path.is_file():
            raise HTTPException(404, "no such selfie")
        return FileResponse(path, media_type="image/png",
                            headers={"X-Content-Type-Options": "nosniff"})

    @app.get("/api/characters/{character_id}/selfies/{name}/thumb")
    async def selfie_thumb(character_id: str, name: str):
        """A small WebP of one selfie, for the face picker (`characters/thumbs.py`)."""
        record = require(character_id)
        base = record.paths.selfies.resolve()
        raw = base / name
        if raw.is_symlink():
            raise HTTPException(404, "no such selfie")
        path = raw.resolve()
        if path.parent != base or path.suffix.lower() != ".png" or not path.is_file():
            raise HTTPException(404, "no such selfie")
        try:
            thumb = await asyncio.to_thread(
                thumbs.thumbnail, path, record.paths.root / "cache" / "thumbs")
        except OSError as exc:
            raise HTTPException(415, "that selfie is not an image Pillow can read") from exc
        # The URL carries the selfie's mtime as `?v=`, so a cached copy is
        # never stale for its URL — a day's freshness costs nothing.
        return FileResponse(thumb, media_type="image/webp",
                            headers={"Cache-Control": "private, max-age=86400"})

    def _options(body: Mapping[str, Any]) -> ExportOptions:
        image_bytes = None
        if body.get("image_data"):
            image_bytes = _image_field(body["image_data"], "image_data")
        try:
            return ExportOptions(
                spec=str(body.get("spec", "v3")),
                include_soul=bool(body.get("include_soul", True)),
                image=str(body.get("image", "portrait")),
                image_bytes=image_bytes,
                fit=str(body.get("fit", "none")),
                attribution=bool(body.get("attribution", True)),
                timestamps=bool(body.get("timestamps", True)),
                filename=body.get("filename") or None,
                acknowledged=bool(body.get("acknowledged", False)))
        except CardExportError as exc:
            raise HTTPException(400, str(exc)) from exc

    def _sent_draft(value: Any, base: studio_model.Draft | None = None
                    ) -> studio_model.Draft:
        try:
            return studio_model.Draft.from_sent(value, base)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    def _refused(exc: CardExportError) -> HTTPException:
        return HTTPException(422, exc.to_dict())

    @app.get("/api/characters/{character_id}/export")
    async def export_card(character_id: str):
        """The drawer's one-click export: defaults, and the scrub in front."""
        record = require(character_id)
        try:
            result = await asyncio.to_thread(build_export, record, ExportOptions(),
                                             user_name=base.user_name)
        except CardExportError as exc:
            raise _refused(exc) from exc
        return Response(result.png, media_type="image/png", headers={
            "Content-Disposition": f'attachment; filename="{result.filename}"'})

    @app.post("/api/characters/{character_id}/export")
    async def export_card_configured(character_id: str, request: Request):
        record = require(character_id)
        try:
            options = _options(await json_object(request))
            result = await asyncio.to_thread(build_export, record, options,
                                             user_name=base.user_name)
        except CardExportError as exc:
            raise _refused(exc) from exc
        return Response(result.png, media_type="image/png", headers={
            "Content-Disposition": f'attachment; filename="{result.filename}"',
            "X-Yurios-Card-Bytes": str(len(result.png))})

    @app.post("/api/characters/{character_id}/studio/preview")
    async def studio_preview(character_id: str, request: Request):
        """Everything the review pane renders, and no file."""
        record = require(character_id)
        try:
            options = _options(await json_object(request))
            result = await asyncio.to_thread(preview_export, record, options,
                                             user_name=base.user_name)
        except CardExportError as exc:
            raise _refused(exc) from exc
        return result.to_dict()

    @app.get("/api/studio/template")
    async def studio_template():
        return {"draft": template_draft().to_dict(),
                "sections": [{"field": name, "ref": ref, "label": label}
                             for name, ref, label in studio_model.SECTION_FIELDS],
                "constitution_fields": sorted(studio_model.CONSTITUTION_FIELDS)}

    @app.get("/api/studio/models")
    async def studio_models(provider: str = "", character: str = ""):
        """What the chosen provider is serving, for the optimize dialog's picker.

        Declared on the host rather than reached through the primary runtime's
        `/api/models`, because the studio is a host surface: it opens for a
        character under review, who by definition has no runtime yet."""
        record = registry.get(character) if character else None
        if record is not None:
            return await host.list_models(record, provider)
        return await provider_models(base, provider)

    @app.post("/api/studio/optimize")
    async def studio_optimize(request: Request):
        body = await json_object(request)
        try:
            draft_size = len(json.dumps(body.get("draft") or {}, ensure_ascii=False).encode())
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, "draft must be JSON data") from exc
        if draft_size > MAX_OPTIMIZER_DRAFT_BYTES:
            raise HTTPException(422, "draft exceeds the optimizer input limit")
        draft = studio_model.Draft.from_dict(body.get("draft") or {})
        record = registry.get(str(body.get("character") or "")) or None
        cfg = host.effective_config(record) if record else base
        # A model named in the dialog is used as given — it is a full LiteLLM id,
        # prefix and all, so the picker's provider choice is already in it. With
        # none named she is optimised by whatever her own utility model is.
        model = str(body.get("model") or "").strip()
        if len(model) > 512:
            raise HTTPException(422, "model name is too long")
        model = model or cfg.utility_model
        from yurios.app.main import model_api_base, model_api_key
        from yurios.app.providers.openrouter import LiteLLMUtilityModel
        utility = LiteLLMUtilityModel(
            model, model_api_key(cfg, model), thinking=cfg.utility_thinking,
            api_base=model_api_base(cfg, model))
        instructions = str(body.get("instructions") or "")
        if len(instructions) > MAX_OPTIMIZER_INSTRUCTIONS:
            raise HTTPException(422, "optimizer instructions are too long")
        # Three sequential passes over a long card is minutes of nothing to look
        # at. A client that asks for the stream gets one line per pass as it
        # happens; everyone else gets the single JSON object this has always
        # answered with, so a script does not have to learn a protocol to call it.
        if "application/x-ndjson" not in (request.headers.get("accept") or ""):
            try:
                result = await optimize_draft(utility, draft, model=model,
                                              instructions=instructions)
            except CardOptimizeError as exc:
                raise HTTPException(502, str(exc)) from exc
            return result.to_dict()
        return StreamingResponse(
            _optimize_events(utility, draft, model=model, instructions=instructions),
            media_type="application/x-ndjson",
            # Nothing may sit on these lines: the whole point is that they arrive
            # while the run is still going.
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/characters")
    async def create(request: Request):
        body = await json_object(request)
        draft = _sent_draft(body.get("draft") or {})
        portrait = None
        if body.get("portrait"):
            portrait = _image_field(body["portrait"], "portrait")
        try:
            record = create_character(registry, draft, portrait=portrait,
                                      character_id=body.get("character_id") or None)
        except (ValueError, CardExportError) as exc:
            raise HTTPException(400, str(exc)) from exc
        if record.lifecycle.enabled:
            await host.start(record.id)
        return JSONResponse({"character": host.summary(record)}, status_code=201)

    @app.get("/api/characters/{character_id}/studio")
    async def studio_draft(character_id: str):
        record = require(character_id)
        # Reading the draft asks her Vault's history who wrote each soul file —
        # a git subprocess — and none of that may stall the other rooms on the
        # node while it runs.
        try:
            draft, provenance = await asyncio.to_thread(studio_model.read_draft, record)
        except CardExportError as exc:
            raise _refused(exc) from exc
        images = await asyncio.to_thread(_images, record)
        setting = await asyncio.to_thread(setting_model.derived_material, record)
        return {
            "id": record.id,
            "draft": draft.to_dict(),
            "provenance": {name: item.to_dict() for name, item in provenance.items()},
            "grown": studio_model.grown_fields(provenance),
            "sections": [{"field": name, "ref": ref, "label": label}
                         for name, ref, label in studio_model.SECTION_FIELDS],
            "constitution_fields": sorted(studio_model.CONSTITUTION_FIELDS),
            "images": images,
            "portrait_url": f"/api/characters/{record.id}/portrait",
            # Not a card field, and shown on the same page on purpose: where she
            # is (§2.5) is the one thing the card decides that the *card* never
            # carries back out. It rides beside the draft rather than in it —
            # `Draft` is what ships, and this file stays in the Vault.
            "setting": setting,
        }

    @app.get("/api/characters/{character_id}/setting")
    async def get_setting(character_id: str):
        return {"id": character_id,
                **setting_model.derived_material(require(character_id))}

    @app.put("/api/characters/{character_id}/setting")
    async def save_setting(character_id: str, request: Request):
        record = require(character_id)
        body = await json_object(request)
        # "" is a deletion, so a body without the field is not one.
        place = sent(body, "setting", str, "the text, or \"\" to go back to "
                                           "the one from her card").strip()
        try:
            if place:
                # Saved without the derived marker: you wrote it, so no later
                # background pass gets to redecorate it.
                setting_model.write_authored(record.paths.setting, place)
            else:
                # Emptied on purpose. The file goes, and `ensure_setting` will
                # write a fresh mechanical one at her next start rather than
                # leaving her nowhere.
                Path(record.paths.setting).unlink(missing_ok=True)
        except OSError as exc:
            raise HTTPException(500, f"could not write her setting: {exc}") from exc
        try:
            from yurios.app import vaultgit
            await asyncio.to_thread(vaultgit.commit, record.paths.vault,
                                    "studio: edit where she is", now=True)
        except Exception:
            log.exception("could not commit the setting edit")
        # No restart: `WorldModelStore.situation()` reads the file every turn,
        # so the next prompt already has it.
        return {"id": record.id, **setting_model.derived_material(record)}

    @app.post("/api/characters/{character_id}/setting/derive")
    async def derive_setting(character_id: str, request: Request):
        """A better room, from her card — proposed, never saved."""
        record = require(character_id)
        body = await json_object(request, optional=True)
        cfg = host.effective_config(record)
        model = str(body.get("model") or "").strip() or cfg.utility_model
        from yurios.app.main import model_api_base, model_api_key
        from yurios.app.providers.openrouter import LiteLLMUtilityModel
        utility = LiteLLMUtilityModel(
            model, model_api_key(cfg, model), thinking=cfg.utility_thinking,
            api_base=model_api_base(cfg, model))
        name, scenario, description, first_mes = setting_model.card_material(record)
        place = await setting_model.derive_place(
            utility, name=name or record.display.name, scenario=scenario,
            description=description, first_mes=first_mes, busy_is_error=True)
        if not place:
            raise HTTPException(502, "the model had nothing to say about where "
                                     "she is — her card may not say either")
        return {"id": record.id, "setting": place, "model": model}

    @app.patch("/api/characters/{character_id}/studio")
    async def studio_save(character_id: str, request: Request):
        record = copy.deepcopy(require(character_id))
        body = await json_object(request)
        try:
            # What a PATCH leaves out stays as it is: read over a blank draft, a
            # save of one field emptied every other section of her card.
            current, _ = await asyncio.to_thread(studio_model.read_draft, record)
            draft = _sent_draft(body.get("draft", body), current)
            touched = await asyncio.to_thread(studio_model.apply_draft, record, draft)
        except CardExportError as exc:
            raise _refused(exc) from exc
        record.display.name = draft.name
        record.display.description = draft.description
        record.display.creator = draft.creator
        record.display.tags = list(draft.tags)
        # A card edited in the studio has been looked at by definition.
        if record.lifecycle.review_required:
            record.lifecycle.review_required = False
            record.lifecycle.enabled = True
            record.lifecycle.autostart = True
        registry.upsert(record)
        _sync_card_json(record, draft)
        touched_constitution = "CONSTITUTION.md" in touched
        try:
            from yurios.app import vaultgit
            await asyncio.to_thread(
                vaultgit.commit, record.paths.vault,
                "studio: edit constitution" if touched_constitution
                else "studio: edit character card", now=True)
        except Exception:
            log.exception("could not commit studio edit")
        if host.runtime(character_id) is not None:
            await host.restart(character_id)
        elif record.lifecycle.enabled:
            await host.start(character_id)
        return {"character": host.summary(record), "touched": touched}

    @app.get("/api/characters/{character_id}/selfies")
    async def list_selfies(character_id: str, offset: int = 0, limit: int = SELFIE_PAGE):
        """One page of her selfies, newest first, with the shelf's total (SPEC §28.1)."""
        record = require(character_id)
        images = await asyncio.to_thread(_images, record, offset=offset, limit=limit)
        return {key: images[key] for key in ("selfies", "total", "offset", "limit")}

    async def _reload_camera(character_id: str) -> None:
        """Pick a saved selfie library up. The forge is built once at runtime
        start and the `take_selfie` description once at tool-server start, so a
        library nobody restarted for is a page telling you about scenes she
        cannot name."""
        if host.runtime(character_id) is not None:
            await host.restart(character_id)

    # Her camera's vocabulary (§7.6) — a whole library per character, not an
    # overlay: hers *replaces* the shipped book, because the shipped one is one
    # character's world down to the tail in half its scenes and an overlay can
    # only ever add to that. The three verbs are the whole lifecycle: read hers
    # (or ours, until she has one), write hers, throw hers away.
    @app.get("/api/characters/{character_id}/selfie-templates")
    async def selfie_templates(character_id: str):
        record = require(character_id)
        book, source = selfiebook.read_for(record)
        return {
            "id": record.id,
            "book": book,
            "source": source,
            "slots": [{"key": name, "label": label, "hint": hint}
                      for name, label, hint in selfiebook.SLOTS],
            "shipped": selfiebook.shipped(),
        }

    @app.put("/api/characters/{character_id}/selfie-templates")
    async def save_selfie_templates(character_id: str, request: Request):
        record = require(character_id)
        body = await json_object(request)
        book = selfiebook.normalise(body.get("book") if isinstance(body, Mapping)
                                    else None)
        if not any(book["slots"].values()):
            # Every slot empty is not a library, it is a camera with no words:
            # `compose` would fall through to free-form only and an unprompted
            # shot would have nothing at all to rotate in. Deleting is how you
            # say "use the shipped one" — this is how you say it by accident.
            raise HTTPException(400, "a selfie library needs at least one row — "
                                     "delete it to go back to the shipped one")
        try:
            selfiebook.write(record.paths.selfie_templates, book,
                             record.display.name)
        except OSError as exc:
            raise HTTPException(500, f"could not write her selfie library: {exc}") from exc
        await _reload_camera(character_id)
        return {"book": book, "source": "character"}

    @app.delete("/api/characters/{character_id}/selfie-templates")
    async def reset_selfie_templates(character_id: str):
        record = require(character_id)
        Path(record.paths.selfie_templates).unlink(missing_ok=True)
        await _reload_camera(character_id)
        return {"book": selfiebook.shipped(), "source": "shipped"}

    # How her camera words a picture (§7.6) — prefix, postfix and negatives, for
    # every model, one architecture or one checkpoint (forge/prompts.py). Two of
    # the four layers are editable here: hers, and the house's, which every
    # character inherits. Both are read per render, so a save needs no restart.
    def _wording_cfg(record: CharacterRecord):
        return base.model_copy(update={"selfie_character": str(record.paths.appearance)})

    def _wording(record: CharacterRecord) -> dict[str, Any]:
        from yurios.forge import prompts, ratings
        from yurios.world.selfies import (_identity, camera_identity,
                                          local_checkpoints, wording_for)

        cfg = _wording_cfg(record)
        sources = wording_for(cfg)
        layers = sources.layers()
        character = _identity(cfg)
        arch, model = camera_identity(cfg)
        models = dict(local_checkpoints(cfg))
        if arch == "openrouter" and model:
            models.setdefault(model, "openrouter")
        for name, profile in layers:
            if name in ("house", "her"):
                for key in profile.models:
                    models.setdefault(key, "")
        return {
            "fields": [{"key": k, "label": label, "hint": hint}
                       for k, label, hint in prompts.FIELDS],
            "architectures": [{"key": k, "label": label}
                              for k, label in prompts.ARCHITECTURES],
            "camera": {"architecture": arch, "model": model},
            "ratings": ratings.for_camera(Path(cfg.data_dir), model or arch).public()["ratings"],
            "models": [{"key": k, "architecture": a} for k, a in sorted(models.items())],
            "layers": [{"name": name, "profile": profile.to_dict(),
                        "editable": name in ("house", "her")}
                       for name, profile in layers],
            # Who she is and her own guard: not wording, but the preview needs
            # them to show the whole prompt her camera sends.
            "identity": character.identity,
            "negative_extra": character.character_negative_extra,
            "effective": prompts.resolve(layers, arch, model),
            "paths": {"house": str(sources.house), "her": str(sources.character)},
        }

    def _wording_path(record: CharacterRecord, scope: str) -> Path:
        from yurios.world.selfies import wording_for

        sources = wording_for(_wording_cfg(record))
        path = {"house": sources.house, "her": sources.character}.get(scope)
        if path is None:
            raise HTTPException(400, "scope must be 'her' or 'house'")
        return path

    @app.post("/api/characters/{character_id}/selfie-prompts/preview")
    async def preview_selfie(character_id: str, body: SelfieRequest):
        from dataclasses import asdict
        from yurios.world.selfies import build_forge

        record = require(character_id)
        rt = host.runtime(character_id)
        lab = getattr(rt, "selfies", None)
        fields = body.model_dump()
        if lab is not None:
            forge = lab.forge
            fields["situation"] = lab.visual_situation()
        else:
            cfg = host.effective_config(record)
            if cfg.selfie_backend == "off":
                raise HTTPException(409, "Choose a camera to preview a shot.")
            forge, _ = await asyncio.to_thread(build_forge, cfg)
        try:
            if lab is not None:
                fields = {"draft": await lab.rated_draft(fields)}
            shot = await asyncio.to_thread(forge.preview, **fields)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return asdict(shot)

    @app.post("/api/characters/{character_id}/appearance/preview")
    async def preview_identity(character_id: str, request: Request):
        record = require(character_id)
        body = await json_object(request)
        utility = None
        if body.get("utility") is True:
            from yurios.app.main import model_api_base, model_api_key
            from yurios.app.providers.openrouter import LiteLLMUtilityModel
            cfg = host.effective_config(record)
            model = cfg.utility_model
            if not cfg.utility_enabled or not model:
                raise HTTPException(409, "No utility model enabled for this character.")
            utility = LiteLLMUtilityModel(
                model, model_api_key(cfg, model), thinking=cfg.utility_thinking,
                api_base=model_api_base(cfg, model))
        return await appearance.propose_identity(record, utility)

    @app.put("/api/characters/{character_id}/appearance")
    async def save_identity(character_id: str, request: Request):
        record = require(character_id)
        body = await json_object(request)
        changed = await asyncio.to_thread(
            appearance.apply_identity, record, sent(body, "revision", str, "preview revision"),
            sent(body, "identity", str, "visual traits"),
            sent(body, "negative", str, "personal exclusions"))
        if not changed:
            raise HTTPException(409, "Identity unchanged, edited or stale. Review the file again.")
        return await asyncio.to_thread(_wording, record)

    @app.get("/api/characters/{character_id}/selfie-prompts")
    async def selfie_prompts(character_id: str):
        return await asyncio.to_thread(_wording, require(character_id))

    @app.put("/api/characters/{character_id}/selfie-prompts")
    async def save_selfie_prompts(character_id: str, request: Request):
        from yurios.forge import prompts

        record = require(character_id)
        body = await json_object(request)
        path = _wording_path(record, str(body.get("scope") or ""))
        wording = sent(body, "profile", dict, "the whole wording profile, as an object")
        try:
            profile = prompts.parse(wording, strict=True)
            async with app.state.prompt_writes:
                await asyncio.to_thread(prompts.write, path, profile)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"could not write {path.name}: {exc}") from exc
        return await asyncio.to_thread(_wording, record)

    @app.delete("/api/characters/{character_id}/selfie-prompts")
    async def reset_selfie_prompts(character_id: str, scope: str = ""):
        record = require(character_id)
        async with app.state.prompt_writes:
            _wording_path(record, scope).unlink(missing_ok=True)
        return await asyncio.to_thread(_wording, record)

    @app.post("/api/characters/{character_id}/portrait")
    async def set_portrait(character_id: str, request: Request):
        """Adopt an upload or one of her selfies as the character's face."""
        from yurios.characters.importer import _sanitize_portrait

        record = require(character_id)
        body = await json_object(request)
        if body.get("selfie"):
            base_dir = record.paths.selfies.resolve()
            path = (base_dir / str(body["selfie"])).resolve()
            if path.parent != base_dir or not path.is_file():
                raise HTTPException(404, "no such selfie")
            raw = path.read_bytes()
        elif body.get("image"):
            raw = _image_field(body["image"], "image")
        else:
            raise HTTPException(400, "send a selfie name or a base64 image")
        try:
            portrait = await asyncio.to_thread(_sanitize_portrait, raw, _IMAGE_LIMITS)
            record.paths.portrait.parent.mkdir(parents=True, exist_ok=True)
            record.paths.portrait.write_bytes(portrait)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"portrait_url": f"/api/characters/{record.id}/portrait"}
