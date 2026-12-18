"""Character-scoped, owner-only review and correction (SPEC §42)."""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from yurios.app.memory import manage
from yurios.mind.util import jsonl_reverse
from yurios.security import owner_or_loopback, require_json

router = APIRouter(prefix="/api/memory")


class Decision(BaseModel):
    id: str = Field(default="", max_length=64)
    revision: str = Field(max_length=64)
    retry: str = Field(pattern=r"^[a-zA-Z0-9-]{12,64}$")
    action: Literal["correct", "forget", "fiction", "temporary", "lasting", "dismiss", "add"]
    message: str = Field(default="", max_length=160)
    text: str = Field(default="", max_length=600)
    scope: Literal["until", "reply", "session"] = "until"
    expires: float = Field(default=0, allow_inf_nan=False)


def _context(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not owner_or_loopback(request):
        raise HTTPException(403, "Owner authentication required.")
    rt = request.app.state.rt
    if not rt.autonomous:
        raise HTTPException(503, "Memory is unavailable for this character.")
    state = rt.brain.state
    sid = request.headers.get("X-Room-Session", "")
    return rt, state.store, sid if sid and state.sessions.get(sid) else ""


@router.get("/requests")
async def requests(request: Request, response: Response) -> dict:
    _, store, sid = _context(request, response)
    rows = await asyncio.to_thread(store.directives, sid)
    return {"items": [{k: v for k, v in row.items() if k != "session"} for row in rows]}


def _message(rt, mid: str) -> dict:
    return rt.chatlog.line(mid) or {}


def _context_for(rt, mid: str, result: dict) -> None:
    row = _message(rt, mid)
    if row.get("role") == "user" and (row.get("speaker") or {}).get("is_user") is not False:
        result["statement"] = row["text"]
    elif row.get("role") == "assistant" and row.get("turn_id"):
        for turn in jsonl_reverse(rt.corpus.turns):
            if turn.get("id") == row["turn_id"]:
                system = "\n".join(m["content"] for m in turn.get("messages", [])
                                   if m.get("role") == "system" and isinstance(m.get("content"), str))
                result["included"] = [r["id"] for r in result["items"]
                                      if r["group"] == "active" and r["text"] in system]
                return


@router.get("")
async def memory(request: Request, response: Response, id: str = "", message: str = "") -> dict:
    rt, store, sid = _context(request, response)
    try:
        result = await asyncio.to_thread(manage.view, store, sid, id)
        if message and not id:
            await asyncio.to_thread(_context_for, rt, message, result)
        return result
    except manage.Changed:
        raise HTTPException(409, "Memory changed. Reopen the item.") from None


class StyleEdit(BaseModel):
    scope: Literal["reply", "session", "until", "always"] = "session"
    values: dict[str, str] = Field(default_factory=dict, max_length=8)
    expires: float = Field(default=0, allow_inf_nan=False)
    confirm: bool = False
    dismiss: str = Field(default="", max_length=32)


@router.get("/style")
async def style(request: Request, response: Response) -> dict:
    rt, store, sid = _context(request, response)
    return store.style.view(rt.clock.now(), sid, rt.cfg.reply_length)


@router.post("/style")
async def edit_style(body: StyleEdit, request: Request, response: Response) -> dict:
    rt, store, sid = _context(request, response)
    require_json(request)
    try:
        await asyncio.to_thread(store.style.apply, rt.clock.now(), sid, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    rt.hub.publish("style", {})
    return store.style.view(rt.clock.now(), sid, rt.cfg.reply_length)


@router.post("/{operation}")
async def decide(operation: Literal["preview", "apply"], body: Decision,
                 request: Request, response: Response) -> dict:
    rt, store, sid = _context(request, response)
    require_json(request)
    proposal = body.model_dump()
    if body.message:
        row = await asyncio.to_thread(_message, rt, body.message)
        if (body.action != "fiction" or row.get("role") != "user" or not row.get("text")
                or (row.get("speaker") or {}).get("is_user") is False):
            raise HTTPException(422, "Choose a statement from your chat.")
        proposal["statement"] = row["text"]
    try:
        result = await asyncio.to_thread(
            manage.change, store, sid, proposal, preview=operation == "preview", logbook=rt.chatlog)
    except manage.Changed:
        raise HTTPException(409, "Memory changed. Refresh and review it before saving.") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if operation == "apply":
        rt.hub.publish("memory", {"revision": result["revision"]})
    return result
