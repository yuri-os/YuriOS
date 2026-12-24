"""A character's blocks, from the house (SPEC §41.7, §11.4).

The settings tab and the studio's Growth section work here, with her stopped
as well as running: list, write, delete, switch on and off, the owner-only
switches, export one block or all of them as a zip, import, copy to another
character, add one from the library, and the preview — her whole first-turn
prompt at any stage. It mirrors the night-jobs routes in `modules.py` one for
one; the operations themselves are `world/blockfiles.py`'s, shared with the
runtime's `/api/mind/blocks`.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
from starlette.datastructures import UploadFile

from yurios import blocks
from yurios.app.core import stage_preview
from yurios.blocks.report import describe, panel_rows
from yurios.blocks.spec import BlockError
from yurios.characters import CharacterRecord

from .. import blockfiles
from .hosting import CharacterHost


def register(app: FastAPI, host: CharacterHost, require) -> None:

    def vault_of(record: CharacterRecord) -> Path:
        return Path(record.paths.vault)

    def her_mind(record: CharacterRecord):
        rt = host.runtime(record.id)
        return getattr(rt, "mind", None) if rt is not None else None

    def her_hub(record: CharacterRecord):
        rt = host.runtime(record.id)
        return getattr(rt, "hub", None) if rt is not None else None

    def her_asks(record: CharacterRecord):
        rt = host.runtime(record.id)
        return getattr(rt, "asks", None) if rt is not None else None

    def now_for(record: CharacterRecord) -> float:
        mind = her_mind(record)
        return mind.clock.now() if mind is not None else time.time()

    def name_ok(name: str) -> str:
        try:
            return blockfiles.check_name(name)
        except BlockError as e:
            raise HTTPException(400, str(e)) from None

    def loaded(record: CharacterRecord, name: str) -> blocks.Block:
        block = blocks.get(vault_of(record), name_ok(name))
        if block is None:
            raise HTTPException(404, f"{record.display.name} has no block called {name}")
        return block

    async def body_of(request: Request) -> Mapping:
        body = await request.json() if await request.body() else {}
        if not isinstance(body, Mapping):
            raise HTTPException(422, "send a JSON object")
        return body

    @app.get("/api/blocks/library")
    async def block_library():
        """The presets that ship with YuriOS (`yurios/blocks/library/`)."""
        return {"blocks": await asyncio.to_thread(blocks.library)}

    @app.post("/api/blocks/library/{preset}/character")
    async def character_from_preset(preset: str, request: Request):
        """A new character built for one preset: its own stage-neutral soul,
        the block installed by the house and switched on (§41.8). The
        shipped Yuri cannot carry slow-burn — she is devoted in her
        constitution — so the arc comes with a soul that can start at
        stranger."""
        from fastapi.responses import JSONResponse

        from yurios.characters.creator import create_from_preset
        from yurios.characters.importer import CharacterImportError
        name_ok(preset)
        body = await body_of(request)
        try:
            record = await asyncio.to_thread(
                create_from_preset, host.registry, preset,
                character_id=str(body.get("character_id") or "") or None)
        except (CharacterImportError, ValueError) as e:
            raise HTTPException(400, str(e)) from None
        if record.lifecycle.enabled and body.get("start", True):
            await host.start(record.id)
        return JSONResponse({"character": host.summary(record)}, status_code=201)

    @app.get("/api/characters/{character_id}/blocks")
    async def character_blocks(character_id: str):
        record = require(character_id)
        vault = vault_of(record)
        now = now_for(record)
        mind = her_mind(record)
        enabled = bool(getattr(host.effective_config(record), "blocks_enabled", True))

        def rows():
            if mind is not None and getattr(mind, "blocks", None) is not None:
                return mind.blocks.status()
            return [describe(vault, b, now) for b in blocks.load(vault)]
        return {"character": record.id, "name": record.display.name,
                "enabled": enabled,
                "running": mind is not None,
                "blocks": await asyncio.to_thread(rows),
                "panel": panel_rows(vault, blocks.load(vault), now) if enabled else [],
                "library": [r["name"] for r in blocks.library()]}

    # collection operations first: `/blocks/export` is not a block called export

    @app.get("/api/characters/{character_id}/blocks/export")
    async def export_all(character_id: str):
        """Every block she has, as one zip — definitions only, never where
        she is in them (§41.8)."""
        record = require(character_id)
        vault = vault_of(record)
        names = [b.name for b in blocks.load(vault)]
        data = await asyncio.to_thread(blockfiles.zip_blocks, vault, names)
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{record.id}-blocks.zip"'})

    @app.post("/api/characters/{character_id}/blocks/import")
    async def import_blocks(character_id: str, request: Request):
        """A zip of block folders, or a bare BLOCK.md. Each block stands
        alone: one that is refused costs only itself, with the validator's own
        sentence; one she already has is skipped unless `overwrite`."""
        record = require(character_id)
        form = await request.form()
        overwrite = str(form.get("overwrite") or "").lower() in ("1", "true", "on")
        found: dict[str, dict[str, str]] = {}
        refused: list[dict] = []
        total_raw_bytes = 0
        total_expanded_bytes = 0
        upload_count = 0
        max_uploads = 32
        for upload in form.getlist("files"):
            if not isinstance(upload, UploadFile):
                continue
            upload_count += 1
            if upload_count > max_uploads:
                raise HTTPException(413, f"too many files in one block import (max {max_uploads})")
            remaining = blockfiles.MAX_IMPORT_BYTES - total_raw_bytes
            if remaining <= 0:
                raise HTTPException(413, "block import exceeds cumulative byte limit")
            data = await upload.read(remaining + 1)
            total_raw_bytes += len(data)
            if total_raw_bytes > blockfiles.MAX_IMPORT_BYTES:
                raise HTTPException(413, "block import exceeds cumulative byte limit")
            filename = Path(upload.filename or "BLOCK.md").name
            try:
                parsed = await asyncio.to_thread(blockfiles.read_upload, data, filename)
            except BlockError as e:
                refused.append({"file": filename, "reason": str(e)})
                continue
            for bname, bfiles in parsed.items():
                expanded = sum(len(v.encode("utf-8")) for v in bfiles.values())
                total_expanded_bytes += expanded
                if total_expanded_bytes > blockfiles.MAX_IMPORT_BYTES:
                    raise HTTPException(413, "block import exceeds cumulative expanded size limit")
                if bname in found:
                    refused.append({"file": filename,
                                    "reason": f"duplicate block {bname!r} in the same upload"})
                else:
                    found[bname] = bfiles
        if not found and not refused:
            raise HTTPException(422, "no blocks in that upload")
        imported, skipped = [], []
        vault = vault_of(record)
        mind = her_mind(record)
        for name, files in found.items():
            if blocks.get(vault, name) is not None and not overwrite:
                skipped.append(name)
                continue
            try:
                await asyncio.to_thread(blockfiles.save, vault, name, files,
                                        now=now_for(record), author="you", mind=mind)
            except BlockError as e:
                refused.append({"file": name, "reason": str(e).split("\n")[0]})
                continue
            imported.append(name)
        if imported:
            await blockfiles.commit(vault, mind, f"blocks: imported {', '.join(imported)}",
                                    name=imported[0], hub=her_hub(record), asks=her_asks(record))
        return {"imported": imported, "skipped": skipped, "refused": refused}

    @app.post("/api/characters/{character_id}/blocks/install")
    async def install_from_library(character_id: str, request: Request):
        """Add a preset. Installing is the consent (§41.5): a preset that
        changes who she is runs inside its declared writes from here on."""
        record = require(character_id)
        body = await body_of(request)
        name = name_ok(str(body.get("library") or ""))
        try:
            files = blocks.library_files(name)
        except KeyError:
            raise HTTPException(404, f"no preset called {name}") from None
        as_name = name_ok(str(body.get("name") or name))
        if as_name != name and blocks.BLOCK_FILE in files:
            files = dict(files)
            files[blocks.BLOCK_FILE] = blocks.set_name(files[blocks.BLOCK_FILE], as_name)
        vault = vault_of(record)
        if blocks.get(vault, as_name) is not None:
            raise HTTPException(409, f"{record.display.name} already has a block "
                                     f"called {as_name}")
        mind = her_mind(record)
        try:
            spec, _ = await asyncio.to_thread(blockfiles.save, vault, as_name, files,
                                              now=now_for(record), author="house",
                                              mind=mind)
        except BlockError as e:
            raise HTTPException(422, str(e)) from None
        await blockfiles.commit(vault, mind, f"blocks: added {as_name} from the library",
                                name=as_name, hub=her_hub(record), asks=her_asks(record))
        return {"name": as_name, "spec": spec.summary()}

    # one block

    @app.get("/api/characters/{character_id}/blocks/{name}")
    async def block_files(character_id: str, name: str):
        record = require(character_id)
        block = loaded(record, name)
        return {"name": name, "files": blocks.read_files(vault_of(record), name),
                "error": block.error,
                "row": describe(vault_of(record), block, now_for(record))}

    @app.put("/api/characters/{character_id}/blocks/{name}")
    async def save_block(character_id: str, name: str, request: Request):
        record = require(character_id)
        body = await body_of(request)
        files = body.get("files")
        if not isinstance(files, Mapping) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
            raise HTTPException(422, "files is the whole folder: "
                                     '{"BLOCK.md": "...", "overlays/<value>.md": "..."}')
        vault = vault_of(record)
        mind = her_mind(record)
        try:
            spec, created = await asyncio.to_thread(
                blockfiles.save, vault, name_ok(name), dict(files),
                now=now_for(record), author="you", mind=mind)
        except BlockError as e:
            raise HTTPException(422, str(e)) from None
        await blockfiles.commit(vault, mind,
                                f"blocks: {'added' if created else 'edited'} {name}",
                                name=name, hub=her_hub(record), asks=her_asks(record))
        return {"name": name, "created": created, "spec": spec.summary()}

    @app.delete("/api/characters/{character_id}/blocks/{name}")
    async def delete_block(character_id: str, name: str):
        record = require(character_id)
        vault = vault_of(record)
        mind = her_mind(record)
        if not blockfiles.remove(vault, name_ok(name), now=now_for(record), mind=mind):
            raise HTTPException(404, f"no block called {name}")
        await blockfiles.commit(vault, mind, f"blocks: removed {name}",
                                name=name, hub=her_hub(record), asks=her_asks(record))
        return {"name": name, "deleted": True}

    @app.post("/api/characters/{character_id}/blocks/{name}/enabled")
    async def enable_block(character_id: str, name: str, request: Request):
        record = require(character_id)
        loaded(record, name)
        enabled = bool((await body_of(request)).get("enabled"))
        vault = vault_of(record)
        mind = her_mind(record)
        try:
            await asyncio.to_thread(blockfiles.toggle, vault, name, enabled,
                                    now=now_for(record), mind=mind)
        except BlockError as e:
            raise HTTPException(422, str(e)) from None
        await blockfiles.commit(vault, mind,
                                f"blocks: {'enabled' if enabled else 'disabled'} {name}",
                                name=name, hub=her_hub(record), asks=her_asks(record))
        return {"name": name, "enabled": enabled}

    @app.put("/api/characters/{character_id}/blocks/{name}/owner")
    async def owner_switches(character_id: str, name: str, request: Request):
        """The switches only you hold (§41.5): apply its soul proposals
        without asking, and show its stage in the chat's inner-life panel."""
        record = require(character_id)
        body = await body_of(request)
        vault = vault_of(record)
        mind = her_mind(record)
        try:
            owner = blockfiles.set_owner(vault, name_ok(name), dict(body),
                                         now=now_for(record), mind=mind)
        except blockfiles.NotABlock:
            raise HTTPException(404, f"no block called {name}") from None
        await blockfiles.commit(vault, mind, f"blocks: owner switches for {name}",
                                name=name, hub=her_hub(record), asks=her_asks(record))
        return {"name": name, "owner": owner}

    @app.put("/api/characters/{character_id}/blocks/{name}/state")
    async def set_state(character_id: str, name: str, request: Request):
        """Your choice of where she is in it, her stopped or not. For a block
        that is a choice, a value holds it there and `{"hold": false}` gives
        it back to her (§41.5)."""
        record = require(character_id)
        block = loaded(record, name)
        if block.spec is None:
            raise HTTPException(422, f"{name} does not load: {block.error}")
        body = await body_of(request)
        hold = body.get("hold")
        if hold is not None and not isinstance(hold, bool):
            raise HTTPException(422, "hold: true or false")
        try:
            return await blockfiles.person_sets(
                vault_of(record), name, body.get("values") or {}, hold=hold,
                now=now_for(record), mind=her_mind(record), hub=her_hub(record),
                asks=her_asks(record))
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @app.get("/api/characters/{character_id}/blocks/{name}/export")
    async def export_one(character_id: str, name: str):
        record = require(character_id)
        loaded(record, name)
        data = await asyncio.to_thread(blockfiles.zip_blocks, vault_of(record), [name])
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{name}.zip"'})

    @app.post("/api/characters/{character_id}/blocks/{name}/copy")
    async def copy_block(character_id: str, name: str, request: Request):
        """The design, to another character — never the state: she starts it
        from its first stage."""
        record = require(character_id)
        loaded(record, name)
        body = await body_of(request)
        target = require(str(body.get("to") or ""))
        if target.id == record.id:
            raise HTTPException(400, "that is the same character")
        files = blocks.read_files(vault_of(record), name)
        tvault = vault_of(target)
        if blocks.get(tvault, name) is not None and not body.get("overwrite"):
            raise HTTPException(409, f"{target.display.name} already has {name}")
        tmind = her_mind(target)
        try:
            await asyncio.to_thread(blockfiles.save, tvault, name, files,
                                    now=now_for(target), author="you", mind=tmind)
        except BlockError as e:
            raise HTTPException(422, str(e)) from None
        await blockfiles.commit(tvault, tmind,
                                f"blocks: copied {name} from {record.display.name}",
                                name=name, hub=her_hub(target), asks=her_asks(target))
        return {"name": name, "to": target.id}

    @app.get("/api/characters/{character_id}/blocks/{name}/preview")
    async def preview(character_id: str, name: str, value: str = "", probe: str = "hi"):
        record = require(character_id)
        block = loaded(record, name)
        if block.spec is None:
            raise HTTPException(422, f"{name} does not load: {block.error}")
        spec = block.spec
        var = spec.state.get(spec.overlays_by or spec.gate_var or "")
        if var is None:
            raise HTTPException(422, f"{name} has no stage or choice to preview")
        vault = vault_of(record)
        value = value or str(blocks.read_state(vault, spec)["values"].get(var.name))
        eff = host.effective_config(record)
        user = eff.user_name
        inject_chars = int(getattr(eff, "blocks_inject_chars", blocks.DEFAULT_INJECT_CHARS))
        try:
            return await asyncio.to_thread(stage_preview.tagged, vault, name, value,
                                           probe=probe[:400] or "hi", user_name=user,
                                           inject_chars=inject_chars)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @app.get("/api/characters/{character_id}/blocks/{name}/audit")
    async def audit(character_id: str, name: str):
        record = require(character_id)
        loaded(record, name)
        eff = host.effective_config(record)
        user = eff.user_name
        inject_chars = int(getattr(eff, "blocks_inject_chars", blocks.DEFAULT_INJECT_CHARS))
        try:
            return await asyncio.to_thread(stage_preview.audit, vault_of(record), name,
                                           user_name=user, inject_chars=inject_chars)
        except (ValueError, KeyError) as e:
            raise HTTPException(422, str(e)) from None
