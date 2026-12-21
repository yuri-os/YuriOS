"""Owner-only activity threads and the return view (SPEC §43.4, §43.5)."""
from __future__ import annotations

import asyncio
import re
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from yurios.app import vaultgit
from yurios.app.providers.admission import InferenceBusy
from yurios.mind import questions, together
from yurios.mind.util import ts_of_iso
from yurios.mind.workspace import Workspace
from yurios.security import owner_or_loopback, require_json
from yurios.world.routes.chat import _tracked
from yurios.world.turns import GREET_QUIET_S, RuntimeStopping

router = APIRouter(prefix="/api/mind/together")
Token = Annotated[str, Field(pattern="^[0-9a-f]{32}$")]


class Details(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=120)
    kind: str = "conversation"
    notes: str = Field(default="", max_length=2500)
    decisions: str = Field(default="", max_length=1500)
    questions: str = Field(default="", max_length=1000)
    next: str = Field(default="", max_length=500)
    mode: Literal["together", "think", "work"] = "together"
    task: str = Field(default="", max_length=600)
    files: list[Annotated[str, Field(min_length=1, max_length=300)]] = Field(default_factory=list, max_length=4)


class Start(BaseModel):
    request_id: Token
    details: Details
    recent: int = Field(default=0, ge=0, le=12)


class Change(BaseModel):
    request_id: Token
    revision: StrictInt = Field(ge=1)
    action: Literal["edit", "pause", "resume", "finish", "archive", "abandon",
                    "say", "suggest", "append", "manuscript"]
    text: str = Field(default="", max_length=500_000)
    details: Details | None = None


def owner(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not owner_or_loopback(request):
        raise HTTPException(403, "Owner authentication required.")
    if request.method == "POST":
        require_json(request)
    return request.app.state.rt


def desk_of(rt) -> Workspace | None:
    if not rt.cfg.workspace_enabled:
        return None
    return rt.mind.workspace if rt.mind else Workspace(rt.cfg.vault_dir / "workspace")


def details_of(rt, details: Details) -> dict:
    if details.kind not in together.GUIDES:
        raise HTTPException(422, "Choose an activity type.")
    if details.mode == "work" and not details.task:
        raise HTTPException(422, "Specify the task to work on.")
    if details.files:
        desk = desk_of(rt)
        if not desk or any(not desk.exists(p) for p in details.files):
            raise HTTPException(422, "One of the linked workspace files is unavailable.")
    return details.model_dump()


def recent(rt, n: int) -> list[dict]:
    if not n or not rt.autonomous:
        return []
    rows = rt.brain.state.store.prompt_history(rt.chatlog.said(60))
    return [dict(author="You" if r["role"] == "user" else rt.cfg.companion_name,
                 text=r["text"][:4000], kind="import",
                 **({"raw": r["raw"]} if r.get("raw") and r["raw"] != r["text"][:4000] else {}))
            for r in rows if r.get("text") and not r.get("unwound")
            and not r.get("proactive") and (r.get("speaker") or {}).get("is_user") is not False][-n:]


async def changed(rt, item: dict, action: str) -> dict:
    rt.hub.publish("activity", {"id": item["id"], "revision": item["revision"]})
    await asyncio.to_thread(vaultgit.commit, rt.cfg.vault_dir, "Together: " + action,
                            now=action not in ("say", "suggest"))
    return item


def file_name(item: dict) -> str:
    title = re.sub(r"[^\w .-]", "_", item["title"]).strip(". ") or "Activity"
    return f"{title} ({item['id'][:8]}).md"


@router.get("")
def index(request: Request, response: Response) -> dict:
    rt = owner(request, response)
    rows = rt.activities.cards()
    return {"items": rows, "kinds": list(together.GUIDES),
            "background": bool(rt.mind and rt.cfg.utility_enabled and rt.cfg.mind_muse_cooldown_s > 0),
            "files": [dict(path=file_name(row), mtime=row["updated"], id=row["id"],
                           bytes=row["bytes"])
                      for row in rows]}


@router.get("/file")
def file(request: Request, response: Response, path: str, manuscript: bool = False) -> dict:
    rt = owner(request, response)
    for row in rt.activities.cards():
        if file_name(row) == path:
            return {"path": path, "text": together.markdown(rt.activities.read(row["id"]),
                                                            manuscript=manuscript)}
    raise HTTPException(404, "Activity unavailable.")


@router.post("")
async def create(body: Start, request: Request, response: Response) -> dict:
    rt = owner(request, response)
    details = details_of(rt, body.details)
    history = await asyncio.to_thread(recent, rt, body.recent)
    try:
        row = await asyncio.to_thread(rt.activities.start, body.request_id, details, history)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(409, "Unable to start that activity.") from exc
    return await changed(rt, row, "started activity")


@router.get("/return")
def returning(request: Request, response: Response) -> dict:
    rt = owner(request, response)
    if rt.still_in_the_room():
        return {"items": []}
    return {"items": returns(rt)}


def returns(rt) -> list[dict]:
    """A preview never calls mark_heard, settles a question or delivers a picture."""
    now = rt.clock.now()
    mind = rt.mind
    last = rt.chatlog.last_said("user")
    try:
        since = ts_of_iso(last) if last else None
    except (TypeError, ValueError):
        since = None
    if now - max(since or 0, rt.presence_left_at or 0) < GREET_QUIET_S:
        return []
    rows = []
    paths = set()
    inbox = rt.inbox.pending()
    settled = set()
    if mind:
        settled = {a["id"] for goal in mind.goals.all() if (a := goal.meta.get("answer"))}
        for q in questions.pending(mind):
            rows.append(dict(kind="question", id=q["id"], title=q["text"]))
        for goal in reversed(mind.goals.unheard(since=since, oldest=now - rt.brain.AWAY_HORIZON_S)):
            if mind.workspace:
                path = next((p for p in reversed(goal.made) if mind.workspace.exists(p)), "")
                if path and path not in paths:
                    paths.add(path)
                    rows.append(dict(kind="file", id=goal.id, title=goal.text, path=path))
    active = next((a for a in rt.activities.cards() if a["status"] == "active"), None)
    if active and (now - active["updated"] >= GREET_QUIET_S or active["draft"]):
        rows.insert(min(1, len(rows)), dict(kind="activity", id=active["id"], title=active["title"],
                                            detail=active["draft"] or active["next"] or active["recap"]))
    for entry in reversed(inbox):
        key = entry["id"]
        if key in settled or any(r["id"] == key for r in rows) or entry.get("report_path") in paths:
            continue
        rows.append(dict(kind="message", id=key, title=entry.get("report_title")
                         or entry["text"][:120] or "A picture"))
    return rows[:3]


@router.get("/{key}")
def detail(key: Token, request: Request, response: Response) -> dict:
    rt = owner(request, response)
    try:
        return rt.activities.read(key)
    except FileNotFoundError:
        raise HTTPException(404, "Activity unavailable.") from None


STATES = {"pause": "paused", "resume": "active", "finish": "finished",
          "archive": "archived", "abandon": "abandoned"}
#: Where each lifecycle action may start from (§43.4). Archiving or abandoning
#: stops the work for good and keeps the record readable; a finished activity
#: may be reopened.
FROM = {"pause": ("active",), "resume": ("paused", "finished"),
        "finish": ("active", "paused"), "abandon": ("active", "paused", "finished"),
        "archive": ("active", "paused", "finished", "abandoned")}
EDITABLE = ("active", "paused", "finished")


@router.post("/{key}")
async def change(key: Token, body: Change, request: Request, response: Response) -> dict:
    rt = owner(request, response)
    try:
        item = await asyncio.to_thread(rt.activities.read, key)
        if body.request_id in item["requests"]:
            return item
        if item["revision"] != body.revision:
            raise together.Conflict("This thread changed. Reload before saving.")
        action = body.action
        if action in STATES:
            if item["status"] not in FROM[action]:
                raise together.Conflict(f"An activity that is {item['status']} cannot {action}.")
            item["status"] = STATES[action]
        elif action == "edit" and body.details:
            if item["status"] not in EDITABLE:
                raise together.Conflict(f"An activity that is {item['status']} cannot change.")
            fields = details_of(rt, body.details)
            if fields["kind"] != item["kind"]:
                raise ValueError("The activity type cannot change.")
            invited = (item["mode"], item["task"]) != (fields["mode"], fields["task"])
            item.update(fields, pending=fields["mode"] != "together" and (invited or item["pending"]))
        elif item["status"] != "active":
            raise together.Conflict("Resume this activity before contributing.")
        elif action in ("say", "suggest"):
            if action == "say" and not 0 < len(body.text.strip()) <= 6000:
                raise ValueError("Write up to 6,000 characters.")
            if not rt.autonomous:
                raise HTTPException(503, "The chat model is unavailable.")
            saved = await _tracked(request, None, rt.turns.contribute(
                key, body.revision, body.request_id, body.text.strip() if action == "say" else "",
                desk=desk_of(rt), session=request.headers.get("X-Room-Session", ""),
                admission=request.app.state.turn_admission))
            return await changed(rt, saved, action)
        elif action in ("append", "manuscript") and item["kind"] == "story":
            if action == "append":
                item["manuscript"] = (item["manuscript"] + "\n\n" + body.text.strip()).strip()
            else:
                item["manuscript"] = body.text
            if len(item["manuscript"]) > 500_000:
                raise ValueError("Export this volume before starting another.")
        else:
            raise ValueError("Invalid activity change.")
        saved = await asyncio.to_thread(rt.activities.save, item, body.request_id)
        return await changed(rt, saved, action)
    except RuntimeStopping as exc:
        raise HTTPException(503, "Character is stopping.") from exc
    except (HTTPException, InferenceBusy):
        raise
    except FileNotFoundError:
        raise HTTPException(404, "Activity unavailable.") from None
    except together.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "Could not save a contribution. Please retry.") from exc
