"""/api/mind — the inner-life surface (SPEC §24.3).

The journal and the dashboard are the product half of autonomy: "what did she
do while I was gone" must be a page you open, not a vibe. Everything here
reads *through* the mind's own stores — the same files she reads — so the
dashboard can never disagree with reality. The one write path is the self-edit
decision, and even that is only a signal: the loop consumes it on its next
tick, exactly like everything else that happens to her.
"""
from __future__ import annotations

import asyncio
import datetime
import hashlib
import os
import stat
from pathlib import Path

import yaml
from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field, StrictInt, field_validator

from yurios.app import vaultgit
from yurios.mind import questions
from yurios.security import json_object, owner_or_loopback, require_json, sent
from yurios.app.providers.gguf import ModelNotReady
from yurios.characters.soulfiles import RETIRED_BOOTSTRAP, SoulReader
from yurios.mind.dreamjobs import (BUILTIN_NAMES, JOB_KINDS, JOB_NAME_RE,
                                  DreamRunner, load_job_files,
                                  validate_job_file)
from yurios.mind.journal import canonical_day
from yurios.mind.loop import DreamInProgress
from yurios.mind.prompts import BudgetSpent
from yurios.mind.documents import (MAX_UPLOAD_BYTES, DocumentRefused, read_document,
                                   shelf_document)
from yurios.mind.selfedit import SoulShapeError
from yurios.mind.workspace import INBOX, DeskFull, OutsideTheDesk, Workspace
from yurios.world.research import shelved_path

router = APIRouter()


class DreamRunRequest(BaseModel):
    job: str | None = Field(default=None, max_length=64,
                            pattern=r"^[a-z0-9_-]+$")
    day: str | None = Field(default=None, max_length=10)
    dry_run: bool = False
    budget: StrictInt | None = None

    @field_validator("day")
    @classmethod
    def valid_day(cls, value: str | None) -> str | None:
        return canonical_day(value) if value is not None else None


def _mind(request: Request):
    mind = request.app.state.rt.mind
    if mind is None:
        raise HTTPException(503, "the mind isn't running (MIND_ENABLED, or a test brain)")
    return mind


def _workspace(request: Request) -> Workspace:
    """The desk only, never the broad Vault debug surface."""
    rt = request.app.state.rt
    if not rt.cfg.workspace_enabled:
        raise HTTPException(409, "the workspace is disabled (WORKSPACE_ENABLED)")
    mind = getattr(rt, "mind", None)
    return mind.workspace if mind is not None and mind.workspace is not None else Workspace(
        rt.cfg.vault_dir / "workspace")


def _research_file(request: Request, name: str) -> Path:
    """One shelf source by basename; research provenance is intentionally read-only."""
    if not name or Path(name).name != name or name.startswith("."):
        raise HTTPException(400, "research document names cannot contain a path")
    root = (request.app.state.rt.cfg.vault_dir / "knowledge" / "reference").resolve()
    path = (root / name).resolve()
    if root not in path.parents or not path.is_file():
        raise HTTPException(404, "that research document is not on the shelf")
    return path


# The owner's read-only SOUL volume (SPEC §23.4).
_SOUL_PURPOSES = {
    "CONSTITUTION.md": "Core identity, history, values, limits, and voice rules.",
    "PERSONA.md": "Appearance, personality, manner, inner life, and growth.",
    "SCENARIO.md": "The setting and greetings for returning conversations.",
    "EXAMPLES.md": "Sample conversations that demonstrate the character's voice.",
    "WORLD.md": "Lore and background that can be recalled when relevant.",
    "NOTES.md": "Creator notes about the character and how to use the card.",
    "USER.md": "Private notes about you, your preferences, and your relationship.",
    "MEMORY.md": "Original memory seed. Open Memory for current facts and past decisions.",
    "BOOTSTRAP.md": "The opening and guidance for the first conversation.",
    RETIRED_BOOTSTRAP.as_posix(): "The archived opening and guidance from the first conversation.",
    "soul.yaml": "The manifest that maps these files to prompts and character card fields.",
}
_SOUL_PREVIEW_BYTES = 512 * 1024


def _soul_path(root: Path, rel: str) -> Path | None:
    if root.is_symlink():
        return None
    if rel == RETIRED_BOOTSTRAP.as_posix():
        if (root / RETIRED_BOOTSTRAP.parent).is_symlink():
            return None
    else:
        name = Path(rel)
        if (name.name != rel or rel.startswith(".") or "\\" in rel or "\x00" in rel
                or name.suffix.lower() not in {".md", ".yaml", ".yml"}):
            return None
    return root / rel


def _soul_fields(root: Path) -> dict[str, list[str]]:
    manifest = _soul_path(root, "soul.yaml")
    if manifest is None:
        return {}
    try:
        if not stat.S_ISREG(manifest.lstat().st_mode):
            return {}
        with manifest.open("rb") as source:
            raw = source.read(_SOUL_PREVIEW_BYTES + 1)
        if len(raw) > _SOUL_PREVIEW_BYTES:
            return {}
        data = yaml.safe_load(raw)
    except (OSError, yaml.YAMLError, ValueError, RecursionError):
        return {}
    fields = data.get("fields") if isinstance(data, dict) else None
    if not isinstance(fields, dict):
        return {}
    uses: dict[str, list[str]] = {}
    reader = SoulReader(root)
    for field, refs in fields.items():
        if isinstance(field, str):
            for name in reader.referenced_files({field: refs}):
                uses.setdefault(name, []).append(field.replace("_", " "))
    return uses


@router.get("/api/mind/soul")
def soul_list(request: Request, response: Response) -> dict:
    """List the current character's SOUL documents without reading their bodies."""
    response.headers["Cache-Control"] = "no-store"
    root = request.app.state.rt.cfg.vault_dir / "soul"
    if root.is_symlink() or not root.is_dir():
        return {"files": []}
    uses = _soul_fields(root)
    files = []
    for rel in [*(child.name for child in root.iterdir()), RETIRED_BOOTSTRAP.as_posix()]:
        path = _soul_path(root, rel)
        if path is None:
            continue
        try:
            info = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        description = _SOUL_PURPOSES.get(rel)
        if description is None:
            description = (f"Supplies {', '.join(uses[rel])} in soul.yaml." if rel in uses
                           else "Additional SOUL document.")
        files.append({"path": rel, "bytes": info.st_size,
                      "mtime": info.st_mtime, "description": description})
    return {"files": files}


@router.get("/api/mind/soul/file")
def soul_file(request: Request, response: Response, path: str = "") -> dict:
    """Preview one SOUL document on the same read-only surface as the index."""
    response.headers["Cache-Control"] = "no-store"
    target = _soul_path(request.app.state.rt.cfg.vault_dir / "soul", path)
    try:
        if target is not None and stat.S_ISREG(target.lstat().st_mode):
            with target.open("rb") as source:
                info = os.fstat(source.fileno())
                raw = source.read(_SOUL_PREVIEW_BYTES + 1)
            return {"path": path, "bytes": info.st_size, "mtime": info.st_mtime,
                    "text": raw[:_SOUL_PREVIEW_BYTES].decode("utf-8", errors="replace"),
                    "truncated": len(raw) > _SOUL_PREVIEW_BYTES}
    except OSError:
        pass
    raise HTTPException(404, "that SOUL file is unavailable")


@router.get("/api/mind")
async def mind_state(request: Request) -> dict:
    """Activity state, cadence, budget, goals, the shelf, pending self-edits."""
    mind = _mind(request)
    snap = mind.snapshot()
    if owner_or_loopback(request):
        snap["interests"] = await asyncio.to_thread(mind.interests.view)
        snap["questions"] = await asyncio.to_thread(questions.pending, mind)
    snap["spoke_first_today"] = await asyncio.to_thread(
        request.app.state.rt.spoke_first_today)
    return snap


class Choice(BaseModel):
    goal: str = Field(max_length=64)
    value: str = Field(min_length=1, max_length=400)
    cancel: bool = False


def _owner_mind(request: Request):
    if not owner_or_loopback(request):
        raise HTTPException(403, "Owner authentication required.")
    return _mind(request)


@router.get("/api/mind/questions")
async def waiting_questions(request: Request, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    mind = _owner_mind(request)

    def read() -> dict:
        settled = {a["id"]: ("Plan cancelled" if goal.state == "abandoned"
                             else "Choice saved · " + a["value"])
                   for goal in mind.goals.all()[-100:] if (a := goal.meta.get("answer"))}
        return {"items": questions.pending(mind), "settled": settled}
    return await asyncio.to_thread(read)


@router.post("/api/mind/questions/{key}")
async def answer_question(key: str, body: Choice, request: Request) -> dict:
    require_json(request)
    mind = _owner_mind(request)
    if not await questions.answer(mind, body.goal, key, body.value, cancel=body.cancel):
        raise HTTPException(409, "This question is no longer waiting. Refresh to see the current plan.")
    await asyncio.to_thread(mind.vault.commit_if_dirty, "goal choice recorded", now=True)
    mind.bus.wake.set()
    return {"settled": True}


@router.post("/api/mind/interests/{key}/aside")
async def set_aside(key: str, request: Request) -> dict:
    require_json(request)
    mind = _owner_mind(request)
    if not await asyncio.to_thread(mind.interests.set_aside, key):
        raise HTTPException(409, "That interest is no longer active.")
    await asyncio.to_thread(mind.vault.commit_if_dirty, "interest set aside", now=True)
    mind.hub.publish("mind", {"intention": "interests"})
    return {"aside": True}


@router.get("/api/timers")
async def timer_state(request: Request, response: Response) -> dict:
    """Pending countdowns exist independently of whether the mind is running."""
    response.headers["Cache-Control"] = "no-store"
    return request.app.state.rt.timers.snapshot()


@router.post("/api/timers/{timer_id}/cancel")
async def cancel_timer(timer_id: str, request: Request) -> dict:
    """Take one running countdown off her board, from the room (SPEC §7.5).

    The board's own write, not a signal: a timer is the host's, not the mind's,
    and it must stop *now* rather than on the next tick — a countdown left
    running until a DORMANT tick comes round could go off in between. The
    `timers` snapshot it publishes is what every open room redraws from. A goal
    mirroring the promise is the mind's, so that half is a `goal_decision`
    exactly as the goal's own "let go" button sends.
    """
    rt = request.app.state.rt
    timer = rt.timers.cancel(timer_id)
    if timer is None:
        raise HTTPException(404, f"no running timer {timer_id}")
    mind = getattr(rt, "mind", None)
    if mind is not None:
        for goal in mind.goals.open_goals():
            if str(goal.meta.get("timer_id") or "") == timer.id:
                rt.signals.post("goal_decision", {"id": goal.id, "abandon": True},
                                source="user")
    return {"cancelled": True, "id": timer.id, "label": timer.label}


@router.get("/api/mind/workspace")
async def workspace_list(request: Request) -> dict:
    """The file index for the user's editable desk."""
    return {"files": [entry.as_dict() for entry in _workspace(request).list()]}


@router.get("/api/mind/workspace/file")
async def workspace_file(request: Request, path: str = "") -> dict:
    """Read one editable desk document through its sandbox."""
    try:
        text = await asyncio.to_thread(_workspace(request).read, path)
        return {"path": path, "text": text, "revision": hashlib.sha256(text.encode()).hexdigest()}
    except FileNotFoundError:
        raise HTTPException(404, "that workspace file does not exist") from None
    except OutsideTheDesk as e:
        raise HTTPException(400, str(e)) from None


@router.put("/api/mind/workspace/file")
async def workspace_write(request: Request) -> dict:
    """Replace one desk document, then tell every connected surface it changed."""
    body = await json_object(request)
    path = str(body.get("path") or "")
    text = body.get("text")
    if not isinstance(text, str):
        raise HTTPException(422, "text must be a string")
    desk = _workspace(request)

    def replace():
        with vaultgit.file_lock(desk.resolve(path)):
            if "revision" in body:
                current = desk.read(path, default="")
                if hashlib.sha256(current.encode()).hexdigest() != body["revision"] or not desk.exists(path):
                    raise HTTPException(409, "This file changed elsewhere. Copy your draft before reloading.")
            entry = desk.write(path, text)
            return entry, hashlib.sha256(desk.read(path).encode()).hexdigest()

    try:
        entry, revision = await asyncio.to_thread(replace)
    except (OutsideTheDesk, DeskFull) as e:
        raise HTTPException(400, str(e)) from None
    rt = request.app.state.rt
    if getattr(rt, "mind", None) is not None:
        rt.mind.workspace_written(entry.path)
    rt.hub.publish("workspace", {"action": "write", **entry.as_dict()})
    return {"file": entry.as_dict(), "revision": revision}


@router.post("/api/mind/workspace/inbox")
async def workspace_inbox(request: Request, file: UploadFile = File(...)) -> dict:
    """Hand her a document: onto her desk, for her to read and decide about (SPEC §34.6).

    Not the shelf — nothing here is indexed or searched. The file lands in
    `inbox/` on her desk (a PDF as the `.md` of its text), and a `handed` signal
    tells her mind it arrived; when she sits down with it is `MIND_INBOX_WAKE`.
    With the mind off it is still on the desk, where her hands can reach it if
    you mention it — `noticed` says which.
    """
    desk = _workspace(request)
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    try:
        # Off the loop: a PDF is converted here, and a book is seconds of CPU.
        doc, text = await asyncio.to_thread(read_document, file.filename or "", data)
    except DocumentRefused as e:
        raise HTTPException(e.status, str(e)) from None
    path = f"{INBOX}/{doc}"
    try:
        replaced = desk.resolve(path).is_file()
        entry = await asyncio.to_thread(desk.write, path, text)
    except DeskFull as e:
        raise HTTPException(413, f"too big for her desk ({e}) — the shelf "
                                 "takes larger documents") from None
    except OutsideTheDesk as e:
        raise HTTPException(400, str(e)) from None
    rt = request.app.state.rt
    rt.hub.publish("workspace", {"action": "write", **entry.as_dict()})
    mind = getattr(rt, "mind", None)
    noticed = mind is not None
    if noticed:
        rt.post_signal("handed", {"path": entry.path,
                                  "name": file.filename or doc,
                                  "bytes": entry.bytes}, source="user")
    return {"path": entry.path, "name": doc, "bytes": entry.bytes,
            "replaced": replaced, "noticed": noticed,
            "wakes": noticed and bool(rt.cfg.mind_inbox_wake)}


#: The most one page of the shelf may ask for. Every page she reads is filed
#: here, so the whole listing grows without bound — a caller that pages has a
#: page size, and one that asks for no limit gets the whole shelf as before.
RESEARCH_PAGE_MAX = 200


def _shelf_listing(root: Path) -> list[dict]:
    """Every source on the shelf, newest first — one stat per file."""
    if not root.is_dir():
        return []
    rows = []
    for path in root.iterdir():
        if path.name.startswith("."):
            continue
        try:
            st = path.stat()
        except OSError:          # gone between the listing and the stat
            continue
        if stat.S_ISREG(st.st_mode):
            rows.append({"name": path.name, "bytes": st.st_size, "mtime": st.st_mtime})
    rows.sort(key=lambda row: (-row["mtime"], row["name"]))
    return rows


@router.get("/api/mind/research")
async def research_list(request: Request, offset: int = 0,
                        limit: int | None = None) -> dict:
    """Durable source documents on the research shelf, newest first (SPEC §24.3).

    `offset`/`limit` page it; `total` is the whole shelf either way, so a
    paged caller knows how many pages there are."""
    if offset < 0:
        raise HTTPException(422, "offset cannot be negative")
    if limit is not None and not 1 <= limit <= RESEARCH_PAGE_MAX:
        raise HTTPException(422, f"limit must be between 1 and {RESEARCH_PAGE_MAX}")
    root = request.app.state.rt.cfg.vault_dir / "knowledge" / "reference"
    # Off the loop: the shelf holds every page she has ever read.
    rows = await asyncio.to_thread(_shelf_listing, root)
    page = rows[offset:] if limit is None else rows[offset:offset + limit]
    return {"files": page, "total": len(rows), "offset": offset, "limit": limit}


@router.post("/api/mind/research")
async def research_add(request: Request, file: UploadFile = File(...)) -> dict:
    """Hand her a document to read: the drop folder, from a browser (SPEC §20.1).

    It lands on the shelf and nothing more — SENSE reads it on a tick, as it
    would a file copied into `knowledge/reference/` — so this answers at once
    with what the read will cost rather than waiting out minutes of model
    calls. A PDF goes on as the `.md` of its text. The shelf belongs to the
    mind, so with the mind off this is a 503.
    """
    mind = _mind(request)
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    try:
        # Off the loop: a PDF is converted here, and a book is seconds of CPU.
        doc, text = await asyncio.to_thread(shelf_document, file.filename or "", data)
    except DocumentRefused as e:
        raise HTTPException(e.status, str(e)) from None
    shelved = await asyncio.to_thread(mind.knowledge.shelve, doc, text)
    # Something a person did: commit it under its own name now, not swept into
    # whichever tick trips the daily window next (AGENTS.md, SPEC §2.1).
    await asyncio.to_thread(mind.vault.commit_if_dirty,
                            f"user: put {doc} on the shelf", now=True)
    request.app.state.rt.hub.publish("shelf", {"action": "add", **shelved})
    return shelved


@router.get("/api/mind/research/file")
async def research_file(request: Request, name: str = "") -> dict:
    """Read an original research source without making its provenance editable."""
    path = _research_file(request, name)
    text = await asyncio.to_thread(path.read_text, encoding="utf-8", errors="replace")
    return {"name": path.name, "text": text, "mtime": path.stat().st_mtime}


@router.get("/api/mind/research/page")
async def research_page(request: Request, url: str = "") -> dict:
    """A page she read, found on the shelf by its address (SPEC §7.3).

    What a `read_page` chip opens. Every page she reads is filed under a name
    ending in its URL's digest (`world/research.py`), so the address alone
    finds it — the title half of the name is not something the chip knows. A
    page that is not there was read without being kept: no mind to keep it, a
    filing still under way, or an ingest that failed."""
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "that is not a web address")
    root = (request.app.state.rt.cfg.vault_dir / "knowledge" / "reference").resolve()
    path = shelved_path(root, url)
    if path is None:
        raise HTTPException(404, "that page is not on her shelf")
    return {"name": path.name, "url": url,
            "text": await asyncio.to_thread(path.read_text, encoding="utf-8",
                                            errors="replace")}


@router.get("/api/mind/reading")
async def reading(request: Request) -> dict:
    """What her reading is doing right now, and what it is going to cost.

    The one thing in here she does entirely on her own initiative and entirely
    out of sight: a `research` tool call returns in milliseconds and then spends
    the next half hour of the machine on a document nobody has seen. This is
    that, on a page — the runs, the page being read this second with its
    passage count, the model calls it will take, and everything parked waiting
    on you (SPEC §24.3, §7.7).

    Tolerant of a mindless runtime and of a build with no search backend, since
    a panel that 503s is a panel that tells you nothing about either.
    """
    rt = request.app.state.rt
    research = getattr(rt, "research", None)
    mind = getattr(rt, "mind", None)
    store = mind.knowledge if mind is not None else None
    return {
        "search": getattr(rt, "research_status", "off"),
        "mind": mind is not None,
        "runs": research.runs() if research is not None else [],
        "reading": store.progress() if store is not None else None,
        "held": store.holds() if store is not None else [],
    }


@router.post("/api/mind/reading/stop")
async def reading_stop(request: Request) -> dict:
    """Stop a run (`{"run": "<id>"}`) or just the read in flight (`{}`).

    Nothing is thrown away: passages already read stay in the index, the
    document stays on the shelf, and both are parked until you resume them.
    """
    body = {}
    try:
        body = await request.json()
    except (ValueError, TypeError):  # an empty/non-JSON body means "whatever she's reading"
        pass
    rt = request.app.state.rt
    research = getattr(rt, "research", None)
    mind = getattr(rt, "mind", None)
    run_id = str(body.get("run") or "") if isinstance(body, dict) else ""
    if run_id:
        if research is None or not research.stop(run_id):
            raise HTTPException(404, f"no run {run_id} still going")
        return {"stopped": True, "run": run_id}
    if mind is None or not mind.knowledge.stop():
        raise HTTPException(409, "she isn't reading anything right now")
    return {"stopped": True}


@router.post("/api/mind/reading/resume")
async def reading_resume(request: Request) -> dict:
    """Let a parked document be read again. Body: {"doc": "<name>"}.

    It goes back to being pending work, and the loop picks it up on a tick like
    any other doc on the shelf — carrying on from the passage it stopped at.
    """
    body = await json_object(request)
    doc = str(body.get("doc") or "")
    mind = _mind(request)
    if not mind.knowledge.resume(doc):
        raise HTTPException(404, f"{doc or 'that'} isn't being held")
    return {"resumed": True, "doc": doc}


@router.get("/api/mind/journal")
async def journal(request: Request, days: int = 3) -> dict:
    """The last `days` of the shared journal — her acts flagged `hers`."""
    mind = _mind(request)
    now = mind.clock.now()
    out = []
    for i in range(max(1, min(days, 30))):
        day = datetime.datetime.fromtimestamp(
            now - i * 86400).strftime("%Y-%m-%d")
        entries = mind.journal.day_entries(day)
        if entries:
            out.append({"day": day, "entries": entries})
    return {"days": out}


@router.get("/api/mind/trace")
async def trace(request: Request, n: int = 40) -> dict:
    """The tick trace tail — the why-record behind the journal."""
    return {"ticks": _mind(request).trace.tail(max(1, min(n, 200)))}


@router.get("/api/mind/dream")
async def dream_status(request: Request) -> dict:
    """The night's roster: every job, whether it's on, and what it still owes.

    Reads the same runner the tick loop uses, so the page can never show a job
    list the loop doesn't have.
    """
    mind = _mind(request)
    return {"jobs": mind.dreams.status(),
            "backlog": mind.dreams.backlog(),
            "state": mind.activity.state,
            "window": [mind.cfg.mind_dream_start_hour,
                       mind.cfg.mind_dream_end_hour],
            "enabled": bool(mind.cfg.dream_enabled and mind.cfg.utility_enabled),
            "tick_budget": mind.cfg.mind_dream_tick_tokens}


@router.post("/api/mind/dream/run")
async def dream_run(request: Request, body: DreamRunRequest | None = None) -> dict:
    """Run DREAM now, by hand.

    Body, all optional:
      {"job": "diary",          — one job instead of the whole night
       "day": "2026-08-07",     — pin the day, instead of taking its backlog
       "dry_run": true,         — do the thinking, write nothing
       "budget": 40000}         — override the per-tick token budget

    Answers with the full report *including the prompts* — the exact system
    message, the exact input and the raw completion for every model call the
    run made. That is the whole point of the button: a dream job is a prompt
    you wrote and cannot otherwise see the output of until tomorrow morning,
    and "run it against yesterday, dry, and show me what came back" is the only
    way to iterate on one in less than a day.

    Runs inline rather than posting a signal, which is the opposite of the
    self-edit route next door and deliberately so: a decision belongs to the
    loop's next tick, but a test you are watching has to answer *you*.
    """
    body = body or DreamRunRequest()
    mind = _mind(request)
    if not mind.cfg.dream_enabled:
        raise HTTPException(409, "DREAM is off for this character (DREAM_ENABLED)")
    configured = max(1, int(mind.cfg.mind_dream_tick_tokens))
    requested = configured if body.budget is None else body.budget
    kw = {"dry_run": body.dry_run,
          "token_budget": max(1, min(requested, configured))}
    if body.job:
        kw["only"] = body.job
    if body.day:
        kw["day"] = body.day
    try:
        report = await mind.dream_now(**kw)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None
    except DreamInProgress as e:
        raise HTTPException(409, str(e)) from None
    except BudgetSpent as e:       # refused, or stopped part-way with what it kept
        raise HTTPException(409, f"{e} — reset it, or wait for midnight") from None
    except ModelNotReady as e:     # still loading (§2.4): try again when she's up
        raise HTTPException(503, str(e)) from None
    return report.as_dict()


# --- the roster a character owns: `vault/dreams/<name>.md` (SPEC §21.2) -------
#
# The Dreams section could always run a job and never write one, which made the
# night editable in principle (drop a file in the Vault) and not in practice.
# These four routes are the file operations, and nothing more: the format, the
# validation rules and the reload are all `dreamjobs/`'s.


def _jobs_dir(request: Request) -> Path:
    root = request.app.state.rt.cfg.vault_dir / DreamRunner.JOBS_DIR
    root.mkdir(parents=True, exist_ok=True)
    return root


def _job_file(request: Request, name: str) -> Path:
    """One job file by name, and the only place a name becomes a path.

    The name is matched against `JOB_NAME_RE` and the path is *built* from it,
    never taken from the request — `../../soul/PERSONA` is not a job that
    doesn't exist, it is a name that is not a name.
    """
    if not JOB_NAME_RE.match(name or ""):
        raise HTTPException(
            400, "a job name is lowercase letters, digits, - and _ "
                 "(it becomes vault/dreams/<name>.md)")
    return _jobs_dir(request) / f"{name}.md"


def _reload(request: Request) -> None:
    """Rebuild the running roster, when there is one to rebuild.

    A file edited with no mind running is still an edit; it lands the next time
    a runner is constructed. So this is best-effort by design and never the
    reason a write is refused.
    """
    mind = getattr(request.app.state.rt, "mind", None)
    if mind is not None and getattr(mind, "dreams", None) is not None:
        mind.dreams.reload()


@router.get("/api/mind/dream/jobs")
async def dream_jobs(request: Request) -> dict:
    """Every job file this character has, parsed, newest-first by name.

    Separate from `/api/mind/dream` on purpose: that one answers "what will run
    tonight and what does it owe", which is the roster *after* the builtins and
    the files have been folded together. This one answers "what is on disk",
    which is the only thing an editor can actually edit.
    """
    jobs = []
    for spec in load_job_files(_jobs_dir(request)):
        jobs.append({"name": spec.name, "front": spec.front,
                     "prompt": spec.prompt.strip(),
                     "builtin": spec.name in BUILTIN_NAMES})
    return {"jobs": jobs, "kinds": sorted(JOB_KINDS),
            "builtins": sorted(BUILTIN_NAMES)}


@router.get("/api/mind/dream/jobs/{name}")
async def dream_job(name: str, request: Request) -> dict:
    """One job file, raw — frontmatter and body exactly as they are on disk."""
    path = _job_file(request, name)
    if not path.is_file():
        raise HTTPException(404, f"no job file called {name}")
    return {"name": name, "text": path.read_text(encoding="utf-8"),
            "builtin": name in BUILTIN_NAMES}


@router.put("/api/mind/dream/jobs/{name}")
async def dream_job_write(name: str, request: Request) -> dict:
    """Write one job file, then rebuild the roster so it takes effect now.

    `vault/dreams/` is versioned, unlike her desk (§34.1): a job is a durable
    statement about how she spends the hours nobody sees, and changing one is
    exactly the kind of change worth reading back. So this commits, and the
    first edit to a seeded job reads as a diff.
    """
    body = await json_object(request)
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(422, "text must be the whole file: YAML "
                                 "frontmatter between --- lines, then the "
                                 "prompt body")
    problem = validate_job_file(name, text)
    if problem:
        raise HTTPException(422, problem)
    path = _job_file(request, name)
    _jobs_dir(request)
    rt = request.app.state.rt
    mind = getattr(rt, "mind", None)
    if mind is not None:
        mind.vault.write(f"{DreamRunner.JOBS_DIR}/{name}.md", text)
        await asyncio.to_thread(mind.vault.commit_if_dirty,
                                f"dreams: edited {name}", now=True)
    else:
        path.write_text(text, encoding="utf-8")
    _reload(request)
    return {"name": name, "text": text}


@router.delete("/api/mind/dream/jobs/{name}")
async def dream_job_delete(name: str, request: Request) -> dict:
    """Remove one job file.

    A builtin reverts to the prompt compiled into `dreamjobs/builtins.py`; anything else
    stops being a job at all. Deliberately not undone by the seeder, which only
    ever fires on an absent *folder* — a job you deleted stays deleted (§21.2).
    """
    path = _job_file(request, name)
    if not path.is_file():
        raise HTTPException(404, f"no job file called {name}")
    path.unlink()
    mind = getattr(request.app.state.rt, "mind", None)
    if mind is not None:
        mind.vault.mark_dirty()
        await asyncio.to_thread(mind.vault.commit_if_dirty,
                                f"dreams: removed {name}", now=True)
    _reload(request)
    return {"name": name, "deleted": True,
            "reverted": name in BUILTIN_NAMES}


@router.post("/api/mind/edits/{edit_id}")
async def decide_edit(edit_id: str, request: Request) -> dict:
    """Rule on a queued self-edit. Body: {"approve": true|false, "content"?: str}.
    The decision is a signal; the loop applies (or rejects) it on its next
    tick, commits it, and journals what you decided — so even your rulings
    leave a trail.

    `content` on an approval is your rewrite of what she proposed, applied in
    its place: the queue entry is hers and stays as she wrote it, and what you
    sent goes out with the ruling. It is checked here, against the same shape
    rule her proposal passed, so a rewrite that would stop her starting is
    refused to you now (422) rather than dropped on a tick you aren't watching.
    """
    body = await json_object(request)
    mind = _mind(request)
    if not any(p["id"] == edit_id for p in mind.selfedit.pending()):
        raise HTTPException(404, f"no pending edit {edit_id}")
    approve = sent(body, "approve", bool, "true to apply it, false to reject it")
    decision = {"id": edit_id, "approve": approve}
    content = body.get("content")
    if approve and content is None:
        # Built against a file that has since changed: as written it would
        # undo what landed in between, so the tick would leave it queued. Say
        # so now — reject it, or approve your own version of it.
        try:
            stale = await asyncio.to_thread(mind.selfedit.stale, edit_id)
        except KeyError:
            raise HTTPException(404, f"no pending edit {edit_id}") from None
        if stale:
            raise HTTPException(409, f"{stale}. Edit it into your own version, "
                                     "or reject it.")
    if approve and content is not None:
        if not isinstance(content, str):
            raise HTTPException(422, "content must be the whole file, as text")
        try:
            await asyncio.to_thread(mind.selfedit.check_revision, edit_id, content)
        except KeyError:
            raise HTTPException(404, f"no pending edit {edit_id}") from None
        except (SoulShapeError, ValueError) as e:
            raise HTTPException(422, str(e)) from None
        decision["content"] = content
    request.app.state.rt.signals.post("selfedit_decision", decision, source="user")
    return {"queued": True, "id": edit_id, "revised": "content" in decision}


@router.post("/api/mind/budget/reset")
async def reset_budget(request: Request) -> dict:
    """Zero today's token ledger (SPEC §17.3).

    Applied straight to the running governor, like the goal-filing switch: it
    is a ruling on her allowance, not a decision for her to weigh. It does not
    move the ladder — nothing but a user turn moves her up it (§17.2) — so a
    day held DORMANT by pressure resumes IDLE the next time she comes down
    from ENGAGED, not this second.
    """
    mind = _mind(request)
    snapshot = mind.budget.reset()
    mind.hub.publish("mind", {"state": mind.activity.state,
                              "intention": "budget_reset"})
    return snapshot


@router.post("/api/mind/goals/filing")
async def set_goal_filing(request: Request) -> dict:
    """Turn goals-of-her-own on or off. Body: {"enabled": true|false}.

    Applied straight to the running mind rather than queued as a signal: this
    is a permission, not a decision she should get a say in, and the same
    property that makes the hands' kill switch a switch — it works without a
    restart — has to hold here. Nothing already filed is touched.
    """
    body = await json_object(request)
    mind = _mind(request)
    enabled = sent(body, "enabled", bool, "true or false")
    mind.set_goal_filing_enabled(enabled)
    return {"enabled": enabled}


@router.post("/api/mind/goals/{goal_id}/abandon")
async def abandon_goal(goal_id: str, request: Request) -> dict:
    """Let go of one open goal — the counterweight to goals she files herself.

    A signal rather than a write, for the same reason ruling on a self-edit is
    one: the loop applies it on its next tick and journals it, so your decision
    leaves a trail in the same place hers do. Works on any open goal, not only
    the ones she filed — "I didn't mean that one" is as true of a promise she
    misheard as of an idea she had at 4am.
    """
    mind = _mind(request)
    goal = mind.goals.get(goal_id)
    if goal is None or goal.state in ("done", "abandoned"):
        raise HTTPException(404, f"no open goal {goal_id}")
    request.app.state.rt.signals.post(
        "goal_decision", {"id": goal_id, "abandon": True}, source="user")
    return {"queued": True, "id": goal_id}
