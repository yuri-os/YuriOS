"""/api/gallery — her pictures as a page you can walk back through (SPEC §7.6).

The chat column's third panel. The bytes themselves still come from
`/selfies/{name}` (routes/events.py) — this is only the index over them, and
the two write paths are a score out of ten and "they've seen this" (§18.2a).

Reads through `world/gallery.py`, which reads the forge's own ledger: like
`/api/mind`, the panel can never disagree with the files, and it answers on a
character whose loop is stopped — a shelf of photographs is history, and
history does not need her running to be looked at.
"""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StrictInt, field_validator

from yurios.world import gallery

router = APIRouter()


class Score(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    #: Strict, so a JSON `true` or `"9"` is a 422 rather than a nine. `None`
    #: clears the score — the way back out of a rating you regret.
    score: StrictInt | None = None

    @field_validator("score")
    @classmethod
    def in_range(cls, value: int | None) -> int | None:
        if value is not None and not gallery.SCORE_MIN <= value <= gallery.SCORE_MAX:
            raise ValueError(f"a score is {gallery.SCORE_MIN}–{gallery.SCORE_MAX}, "
                             f"or null to clear it")
        return value


class Seen(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    #: `false` takes your mark back — a wrong click, not a "never saw it".
    seen: bool = True


def _page(rt, page: int, limit: int, view: str, anchor: str, direction: str) -> dict:
    """A page, with each tile told whether it is on her list (§18.2a). Off the
    loop: the list's first read is the whole conversation."""
    return gallery.page(rt.cfg.selfie_dir, page=page, limit=limit,
                        unsent=rt.unsent.days_left(), view=view, anchor=anchor, direction=direction)


@router.get("/api/gallery")
async def shelf(request: Request, page: int = 0,
                limit: int = gallery.DEFAULT_LIMIT,
                view: Literal["all", "waiting", "sent", "seen", "unrated"] = "all",
                anchor: str = "", direction: Literal["next", "previous"] = "next") -> dict:
    """One newest-first page of everything her camera has made."""
    return await asyncio.to_thread(_page, request.app.state.rt, page, limit, view,
                                   anchor, direction)


@router.post("/api/gallery/rate")
async def rate(body: Score, request: Request) -> dict:
    """Score one shot out of ten (or `null` to take the score back).

    Published on the bus for the same reason a workspace write is: two open
    rooms are one shelf, and the second one should not have to be reloaded to
    stop showing a stale seven.
    """
    rt = request.app.state.rt
    try:
        row = gallery.rate(rt.cfg.selfie_dir, body.name, body.score)
    except gallery.UnknownShot:
        raise HTTPException(404, "no such picture on the shelf") from None
    rt.hub.publish("gallery", {"action": "rate", **row})
    return {"rating": row}


@router.post("/api/gallery/seen")
async def seen(body: Seen, request: Request) -> dict:
    """Say you have seen one of her pictures — in the gallery, say — so it
    leaves her list of pictures not yet sent (§18.2a); or, `seen: false`, take
    that back and let it return for whatever days it has left.

    Published for the rating's reason: two open rooms are one shelf.
    """
    rt = request.app.state.rt
    try:
        row, = gallery.mark_seen(rt.cfg.selfie_dir, [body.name],
                                 seen=body.seen, now=rt.clock.now())
    except gallery.UnknownShot:
        raise HTTPException(404, "no such picture on the shelf") from None
    left = (await asyncio.to_thread(rt.unsent.days_left)).get(body.name)
    marks = gallery.seen_marks(rt.cfg.selfie_dir).get(body.name, {})
    event = {"action": "seen", "image": body.name, "seen": bool(marks),
             "by": marks.get("by"), "at": marks.get("at"), "days_left": left}
    rt.hub.publish("gallery", event)
    return {"seen": {k: v for k, v in event.items() if k != "action"},
            "mark": row}
