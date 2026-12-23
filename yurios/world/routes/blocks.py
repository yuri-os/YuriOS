"""/api/mind/blocks — her blocks while she runs (SPEC §41.7).

Built the way the Dreams routes next door are, around "a prompt whose output is
otherwise invisible until it next runs": the roster with every gate explained,
a run you can watch (dry or real, inline, answering *you*), the state a person
may set to test ("put her at close and talk to her"), your answer to a parked
stage, and the preview — her complete first-turn prompt at any stage.

The roster, the files, the state and the preview work with the mind off: a
block's overlay is part of the reactive body (§41.4), so editing it must be
too. Only a run needs the mind.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from yurios import blocks
from yurios.app.core import stage_preview
from yurios.app.providers.gguf import ModelNotReady
from yurios.blocks.report import describe, panel_rows
from yurios.blocks.spec import BlockError
from yurios.mind.blockwork import Replaced
from yurios.mind.prompts import BudgetSpent, YieldedToChat

from .. import blockfiles

router = APIRouter()


class RunRequest(BaseModel):
    dry_run: bool = True


class StateRequest(BaseModel):
    values: dict = Field(default_factory=dict)


class PendingRequest(BaseModel):
    approve: bool
    #: The id of the parked stage you were shown (`pending.id`, a chat ask's
    #: `ref`). Required: an answer that does not say which question it
    #: answers would decide whatever a run parked since (§41.7).
    ref: str


class FilesRequest(BaseModel):
    files: dict[str, str]


class TextRequest(BaseModel):
    text: str


def _rt(request: Request):
    return request.app.state.rt


def _vault(request: Request) -> Path:
    return Path(_rt(request).cfg.vault_dir)


def _mind(request: Request):
    return getattr(_rt(request), "mind", None)


def _said(value) -> str:
    """A value as the history says it: a flags list as `[a, b]`, not a repr."""
    return "[" + ", ".join(map(str, value)) + "]" if isinstance(value, list) else str(value)


def _hub(request: Request):
    return getattr(_rt(request), "hub", None)


def _asks(request: Request):
    return getattr(_rt(request), "asks", None)


def _now(request: Request) -> float:
    mind = _mind(request)
    if mind is not None:
        return mind.clock.now()
    import time
    return time.time()


def _block(request: Request, name: str) -> blocks.Block:
    try:
        blockfiles.check_name(name)
    except BlockError as e:
        raise HTTPException(400, str(e)) from None
    block = blocks.get(_vault(request), name)
    if block is None:
        raise HTTPException(404, f"no block called {name}")
    return block


def _working(request: Request, name: str) -> tuple[blocks.Block, blocks.BlockSpec]:
    """A block that loads, with its spec — a route that needs the spec says
    so with a 422 and the validator's sentence, not an AttributeError."""
    block = _block(request, name)
    if block.spec is None:
        raise HTTPException(422, f"{name} does not load: {block.error}")
    return block, block.spec


def _refused(e: Exception) -> HTTPException:
    return HTTPException(422, str(e))


@router.get("/api/mind/blocks")
async def roster(request: Request) -> dict:
    """Every block: spec, state, gates explained, and — with the mind
    running — due now, next run and backoff."""
    vault = _vault(request)
    mind = _mind(request)
    cfg = _rt(request).cfg
    if mind is not None and getattr(mind, "blocks", None) is not None:
        rows = await asyncio.to_thread(mind.blocks.status)
    else:
        now = _now(request)
        rows = await asyncio.to_thread(
            lambda: [describe(vault, b, now) for b in blocks.load(vault)])
    enabled = bool(getattr(cfg, "blocks_enabled", True))
    return {"enabled": enabled,
            "running": mind is not None,
            "runs_per_day": int(getattr(cfg, "mind_block_runs_per_day", 0) or 0),
            "blocks": rows,
            "panel": panel_rows(vault, blocks.load(vault), _now(request)) if enabled else [],
            "library": [r["name"] for r in blocks.library()]}


@router.get("/api/mind/blocks/panel")
async def panel(request: Request) -> dict:
    """Only what the chat's inner-life panel may show (§41.7)."""
    cfg = _rt(request).cfg
    if not getattr(cfg, "blocks_enabled", True):
        return {"rows": []}
    vault = _vault(request)
    return {"rows": panel_rows(vault, blocks.load(vault), _now(request))}


@router.post("/api/mind/blocks/{name}/run")
async def run(name: str, request: Request, body: RunRequest | None = None) -> dict:
    """Run one block now, inline: the exact system, input and raw answer,
    every guard's verdict, and what it would change (or did). Dry by default
    — the button exists to iterate on a prompt, and a real run is the second
    click, not the first."""
    body = body or RunRequest()
    mind = _mind(request)
    if mind is None or getattr(mind, "blocks", None) is None:
        raise HTTPException(503, "the mind isn't running — a block run needs it "
                                 "(the overlay and its state work without)")
    if not mind.blocks.enabled:
        raise HTTPException(409, "blocks are off for this character "
                                 "(BLOCKS_ENABLED, or no utility model)")
    block, _ = _working(request, name)
    try:
        out = await mind.blocks.run(block, lane="manual", dry_run=body.dry_run)
    except YieldedToChat:
        raise HTTPException(409, "she's talking — a block run waits for the "
                                 "conversation (§17.4)") from None
    except BudgetSpent as e:
        raise HTTPException(409, f"{e} — reset it, or wait for midnight") from None
    except ModelNotReady as e:     # still loading (§2.4): try again when she's up
        raise HTTPException(503, str(e)) from None
    if not body.dry_run and not out.failed and not out.stale:
        for line in out.journal:
            await mind.journal.write(line)
        await blockfiles.commit(_vault(request), mind,
                                f"blocks: ran {name} by hand — {out.result}"[:200],
                                name=name, hub=_hub(request), asks=_asks(request),
                                publish=False)
    return out.as_dict()


@router.put("/api/mind/blocks/{name}/state")
async def put_state(name: str, body: StateRequest, request: Request) -> dict:
    """A person's edit, inside the block's schema — committed now, journaled
    as yours."""
    block, _ = _working(request, name)
    mind = _mind(request)
    try:
        if mind is not None and getattr(mind, "blocks", None) is not None:
            res = mind.blocks.set_state(block.name, body.values, publish=False)
            for line in res["journal"]:
                await mind.journal.write(line)
            state, moves = res["state"], res["moves"]
        else:
            state, moves = blockfiles.set_state(_vault(request), block.name,
                                                body.values, now=_now(request))
    except ValueError as e:
        raise _refused(e) from None
    what = "; ".join(f"{m['var']} {_said(m['to'])}" for m in moves) or "nothing"
    await blockfiles.commit(_vault(request), mind, f"blocks: you set {name} — {what}",
                            name=name, hub=_hub(request), asks=_asks(request))
    return {"name": name, "state": state, "moves": moves}


@router.post("/api/mind/blocks/{name}/pending")
async def pending(name: str, body: PendingRequest, request: Request) -> dict:
    """Your answer to a stage that waits for you."""
    _working(request, name)
    mind = _mind(request)
    if mind is None or getattr(mind, "blocks", None) is None:
        raise HTTPException(503, "the mind isn't running")
    try:
        res = mind.blocks.decide(name, body.approve, ref=body.ref, publish=False)
    except Replaced as e:
        raise HTTPException(409, str(e)) from None
    except KeyError:
        raise HTTPException(409, f"{name} has nothing waiting for you") from None
    asked = res.get("asked") or {}
    for line in res["journal"]:
        await mind.journal.write(line)
    if (asks := _asks(request)) is not None:
        # said where it landed, so the chat's row reads "you said yes" in
        # every room, not just "no longer waiting" (§41.7)
        await asyncio.to_thread(
            asks.settle, "block", str(asked.get("id") or body.ref),
            "yes" if body.approve else "no", to=asked.get("to"))
    verb = "approved" if body.approve else "declined"
    await blockfiles.commit(_vault(request), mind,
                            f"blocks: you {verb} {name} → {asked.get('to')}",
                            name=name, hub=_hub(request), asks=_asks(request))
    return {"name": name, "state": res["state"], "move": res["move"]}


@router.get("/api/mind/blocks/{name}/preview")
async def preview(name: str, request: Request, value: str = "", probe: str = "hi") -> dict:
    """Her complete first-turn prompt with this block at `value` — greeting
    to hard limits, the lore `probe` fires, the mind's preamble — every passage
    tagged as the same at every stage or not, and early terms flagged."""
    _, spec = _working(request, name)
    var = spec.state.get(spec.overlays_by or spec.gate_var or "")
    if var is None:
        raise HTTPException(422, f"{name} has no stage or choice to preview")
    value = value or str(blocks.read_state(_vault(request), spec)["values"]
                         .get(var.name))
    cfg = _rt(request).cfg
    inject_chars = int(getattr(cfg, "blocks_inject_chars", blocks.DEFAULT_INJECT_CHARS))
    try:
        return await asyncio.to_thread(
            stage_preview.tagged, _vault(request), name, value,
            probe=probe[:400] or "hi", user_name=cfg.user_name,
            inject_chars=inject_chars)
    except ValueError as e:
        raise _refused(e) from None


@router.get("/api/mind/blocks/{name}/audit")
async def audit(name: str, request: Request) -> dict:
    """Every stage × the ordinary first messages: which later-stage terms
    reach a stage early (the step-0 check, §41.4)."""
    _working(request, name)
    cfg = _rt(request).cfg
    inject_chars = int(getattr(cfg, "blocks_inject_chars", blocks.DEFAULT_INJECT_CHARS))
    try:
        return await asyncio.to_thread(stage_preview.audit, _vault(request), name,
                                       user_name=cfg.user_name,
                                       inject_chars=inject_chars)
    except (ValueError, KeyError) as e:
        raise _refused(e) from None


# --- the files ------------------------------------------------------------------


@router.get("/api/mind/blocks/files/{name}")
async def files(name: str, request: Request) -> dict:
    block = _block(request, name)
    return {"name": name, "files": blocks.read_files(_vault(request), name),
            "error": block.error}


@router.put("/api/mind/blocks/files/{name}")
async def put_files(name: str, body: FilesRequest, request: Request) -> dict:
    """The whole folder at once — validated together, written together.
    Overlay files the new set does not name are removed."""
    mind = _mind(request)
    try:
        spec, created = await asyncio.to_thread(
            blockfiles.save, _vault(request), name, body.files,
            now=_now(request), author="you", mind=mind)
    except BlockError as e:
        raise _refused(e) from None
    await blockfiles.commit(_vault(request), mind,
                            f"blocks: {'added' if created else 'edited'} {name}",
                            name=name, hub=_hub(request), asks=_asks(request))
    return {"name": name, "created": created, "spec": spec.summary()}


@router.put("/api/mind/blocks/files/{name}/{rel:path}")
async def put_file(name: str, rel: str, body: TextRequest, request: Request) -> dict:
    mind = _mind(request)
    try:
        spec = await asyncio.to_thread(blockfiles.save_one, _vault(request), name,
                                       rel, body.text, now=_now(request), mind=mind)
    except blockfiles.NotABlock:
        raise HTTPException(404, f"no block called {name}") from None
    except BlockError as e:
        raise _refused(e) from None
    await blockfiles.commit(_vault(request), mind, f"blocks: edited {name}/{rel}",
                            name=name, hub=_hub(request), asks=_asks(request))
    return {"name": name, "path": rel, "spec": spec.summary()}


@router.delete("/api/mind/blocks/files/{name}")
async def delete_block(name: str, request: Request) -> dict:
    mind = _mind(request)
    try:
        gone = blockfiles.remove(_vault(request), name, now=_now(request), mind=mind)
    except BlockError as e:
        raise HTTPException(400, str(e)) from None
    if not gone:
        raise HTTPException(404, f"no block called {name}")
    await blockfiles.commit(_vault(request), mind, f"blocks: removed {name}",
                            name=name, hub=_hub(request), asks=_asks(request))
    return {"name": name, "deleted": True}


@router.delete("/api/mind/blocks/files/{name}/{rel:path}")
async def delete_file(name: str, rel: str, request: Request) -> dict:
    mind = _mind(request)
    try:
        gone = blockfiles.remove(_vault(request), name, rel, now=_now(request),
                                 mind=mind)
    except BlockError as e:
        raise _refused(e) from None
    if not gone:
        raise HTTPException(404, f"{name} has no {rel}")
    await blockfiles.commit(_vault(request), mind, f"blocks: removed {name}/{rel}",
                            name=name, hub=_hub(request), asks=_asks(request))
    return {"name": name, "path": rel, "deleted": True}
