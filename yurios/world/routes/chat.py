"""POST /api/chat — one text turn over plain HTTP (SPEC §10.5).

The remote face of the `TextTurns` runner: the CLI chat (`python -m
yurios.chat`), a script, or any future thin frontend POSTs a line and gets the
committed reply back. Live token progress and her proactive lines ride the one
outbound bus (`/api/events`: `draft` and `message` events) — this route only
starts the turn and returns its commit, so a caller that never opens the
stream still gets a working conversation.

Unlike `/ws/voice` this path never waits on the voice stack: the brain is up
as soon as the server is, so a text channel talks while TTS models are still
warming.

A turn may carry a picture as well as words (`image_id`, SPEC §35): the file
goes up separately (`POST /api/uploads`) and this body names it, so the shape
of a turn stays one small JSON object whatever is attached to it.

`POST /api/greeting` is the other half of the same seam: the voice route greets
on connect, and a text channel has no connect — so it asks. Same runner, same
once-per-session rule, same first-arrival cold open (§5.4).
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StrictInt

from yurios.app.providers.admission import InferenceBusy
from yurios.desktop.voice.transcript import is_meaningful_transcript
from yurios.desktop.brain import NothingToRedo
from yurios.world.turns import EmptyReply, NotSwipeable, NotUnanswered, RuntimeStopping

log = logging.getLogger("world.chat")
router = APIRouter()


class ChatRequest(BaseModel):
    # Empty is allowed only with a picture: sending a photo with nothing typed
    # is an ordinary thing to do, and `chat()` below is what enforces the pair.
    text: str = Field(default="", max_length=16_384)
    session_id: str | None = Field(default=None, max_length=128,
                                   pattern=r"^[A-Za-z0-9._:-]+$")
    client_id: str | None = Field(default=None, max_length=64,
                                  pattern=r"^[A-Za-z0-9_-]+$")
    # who's asking (shows up on the transcript + signal source): cli, api, …
    channel: str = Field(default="api", max_length=24, pattern=r"^[a-z0-9_-]+$")
    # a picture already on the shelf (POST /api/uploads, SPEC §35) — the id it
    # answered with, never the bytes: this body is small on purpose
    image_id: str | None = Field(default=None, max_length=64,
                                 pattern=r"^[A-Za-z0-9._-]+$")


class GreetRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=128,
                                   pattern=r"^[A-Za-z0-9._:-]+$")
    channel: str = Field(default="api", max_length=24, pattern=r"^[a-z0-9_-]+$")
    client_id: str | None = Field(default=None, max_length=64,
                                  pattern=r"^[A-Za-z0-9_-]+$")


class AgainRequest(BaseModel):
    """Another reply in the place of her last one (SPEC §39.2)."""
    # the transcript id of her line, as the page drew it
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    client_id: str | None = Field(default=None, max_length=64,
                                  pattern=r"^[A-Za-z0-9_-]+$")
    channel: str = Field(default="web", max_length=24, pattern=r"^[a-z0-9_-]+$")


class SwipeRequest(BaseModel):
    """Which of the replies on her last line stands (SPEC §39.3)."""
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    swipe: StrictInt = Field(ge=0, le=999)


class LineRequest(BaseModel):
    """A line of yours that never got its answer (SPEC §2.6), by transcript id."""
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class ResendRequest(LineRequest):
    session_id: str | None = Field(default=None, max_length=128,
                                   pattern=r"^[A-Za-z0-9._:-]+$")
    client_id: str | None = Field(default=None, max_length=64,
                                  pattern=r"^[A-Za-z0-9_-]+$")
    channel: str = Field(default="web", max_length=24, pattern=r"^[a-z0-9_-]+$")


class CancelRequest(BaseModel):
    client_id: str = Field(max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    selfie_ids: list[str] = Field(default_factory=list, max_length=16)


def _tasks(request: Request) -> dict[str, asyncio.Task]:
    tasks = getattr(request.app.state, "chat_tasks", None)
    if tasks is None:
        tasks = request.app.state.chat_tasks = {}
    return tasks


def _cancelled(request: Request) -> set[str]:
    cancelled = getattr(request.app.state, "chat_cancelled", None)
    if cancelled is None:
        cancelled = request.app.state.chat_cancelled = set()
    return cancelled


def _stopped(request: Request) -> set[str]:
    """Turns `/api/chat/cancel` cancelled on purpose.

    The discriminator `_tracked` needs. A `CancelledError` at `await task` has
    two sources — the Stop button, and Starlette cancelling the handler because
    the client disconnected or the server is shutting down — and only the first
    is a 409. Answering both with one meant an ordinary disconnect was reported
    as a user-initiated stop and, worse, the cancellation stopped propagating,
    so shutdown had to wait out a turn that nobody was listening to.
    """
    stopped = getattr(request.app.state, "chat_stopped", None)
    if stopped is None:
        stopped = request.app.state.chat_stopped = set()
    return stopped


def _stopped_by_runtime(rt) -> bool:
    """The turn was cancelled by her Stop, not this handler's own cancellation.

    Stop cancels the turn task, not the request waiting on it, so the waiter
    sees a `CancelledError` it was never sent. Let that escape and uvicorn logs
    it as a crash and answers 500; it is a 503 (SPEC §29.5)."""
    current = asyncio.current_task()
    return (rt is not None and rt.stopping.is_set()
            and current is not None and not current.cancelling())


async def _tracked(request: Request, client_id: str | None, coroutine):
    rt = getattr(request.app.state, "rt", None)
    if not client_id:
        task = (rt.start_live_task(coroutine, name="chat-anonymous") if rt
                else asyncio.create_task(coroutine))
        try:
            return await task
        except asyncio.CancelledError:
            if _stopped_by_runtime(rt):
                raise HTTPException(503, "character is stopping") from None
            task.cancel()                      # the handler's own: take the turn too
            raise
    cancelled = _cancelled(request)
    if client_id in cancelled:
        cancelled.discard(client_id)
        coroutine.close()
        raise HTTPException(409, "turn cancelled")
    tasks = _tasks(request)
    if client_id in tasks:
        coroutine.close()
        raise HTTPException(409, "request already processing")
    task = (rt.start_live_task(coroutine, name=f"chat-{client_id}") if rt
            else asyncio.create_task(coroutine, name=f"chat-{client_id}"))
    tasks[client_id] = task
    stopped = _stopped(request)
    try:
        return await task
    except asyncio.CancelledError:
        if client_id in stopped:
            raise HTTPException(409, "turn cancelled") from None
        if _stopped_by_runtime(rt):
            raise HTTPException(503, "character is stopping") from None
        raise                                 # the client left, or we're closing
    finally:
        stopped.discard(client_id)
        if tasks.get(client_id) is task:
            tasks.pop(client_id, None)


@router.post("/api/chat")
async def chat(req: ChatRequest, request: Request):
    rt = request.app.state.rt
    if req.channel == "telegram":
        raise HTTPException(422, "telegram origin is reserved for the bot adapter")
    # A picture IS a turn, with or without words on it — the meaningfulness test
    # exists to keep an STT hallucination from waking her, and a file somebody
    # deliberately chose is not one. Without the picture the old rule stands.
    if not req.image_id and not is_meaningful_transcript(req.text):
        raise HTTPException(422, "not a meaningful turn")
    if req.image_id and not rt.image_input:
        raise HTTPException(409, f"this model can't be sent pictures "
                                 f"({rt.image_input_status})")
    try:
        async with request.app.state.turn_admission:
            return await _tracked(request, req.client_id, rt.turns.run(
                req.text, channel=req.channel, session_id=req.session_id,
                client_id=req.client_id, image_id=req.image_id))
    except HTTPException:
        raise
    except InferenceBusy:
        raise
    except RuntimeStopping as e:
        raise HTTPException(503, str(e)) from e
    except LookupError as e:   # the picture was pruned between upload and turn
        raise HTTPException(404, str(e))
    except EmptyReply as e:    # already says what happened, in words for the room
        raise HTTPException(502, str(e))
    except Exception as e:  # noqa: BLE001 — the turn left no trace (turns.py)
        raise HTTPException(502, f"turn failed: {e}")


async def _unanswered(rt, message_id: str) -> dict:
    try:
        return await asyncio.to_thread(rt.unanswered_line, message_id)
    except KeyError:
        raise HTTPException(404, "no such line in this conversation") from None
    except NotUnanswered:
        raise HTTPException(409, "only a line of yours that got no reply can be "
                                 "sent again or deleted") from None


@router.post("/api/chat/discard")
async def discard(req: LineRequest, request: Request):
    """Delete a line of yours whose turn never happened (SPEC §2.6) — from the
    conversation and every room. Nothing else held it: no memory, no corpus
    record, no window line. An answered line is refused."""
    rt = request.app.state.rt
    await _unanswered(rt, req.id)
    rt.discard_line(req.id)
    return {"discarded": req.id}


@router.post("/api/chat/resend")
async def resend(req: ResendRequest, request: Request):
    """Send a line of yours that got no reply again (SPEC §2.6): the same words
    (and picture, while it is still on the shelf) as a new turn at the bottom of
    the conversation, the old line leaving as the new one is drawn. Answers as
    `/api/chat` does."""
    rt = request.app.state.rt
    if req.channel == "telegram":
        raise HTTPException(422, "telegram origin is reserved for the bot adapter")
    row = await _unanswered(rt, req.id)
    image_url = str(row.get("image_url") or "")
    image_id = image_url.removeprefix("/api/uploads/") if image_url.startswith(
        "/api/uploads/") else None
    if image_id and rt.uploads.get(image_id) is None:
        raise HTTPException(404, "the picture on that line has left the shelf — "
                                 "send it again from the composer")
    if image_id and not rt.image_input:
        raise HTTPException(409, f"this model can't be sent pictures "
                                 f"({rt.image_input_status})")
    text = str(row.get("text") or "")
    if not image_id and not is_meaningful_transcript(text):
        raise HTTPException(422, "not a meaningful turn")
    try:
        async with request.app.state.turn_admission:
            return await _tracked(request, req.client_id, rt.turns.run(
                text, channel=req.channel, session_id=req.session_id,
                client_id=req.client_id, image_id=image_id, replaces=req.id))
    except HTTPException:
        raise
    except InferenceBusy:
        raise
    except RuntimeStopping as e:
        raise HTTPException(503, str(e)) from e
    except KeyError:
        raise HTTPException(404, "no such line in this conversation") from None
    except NotUnanswered:
        raise HTTPException(409, "that line was already sent again or deleted") from None
    except LookupError as e:
        raise HTTPException(404, str(e))
    except EmptyReply as e:
        raise HTTPException(502, str(e))
    except Exception as e:  # noqa: BLE001 — the new line is marked unanswered (turns.py)
        raise HTTPException(502, f"turn failed: {e}")


@router.post("/api/greeting")
async def greeting(req: GreetRequest, request: Request):
    """She speaks first (SPEC §7): the text channels' half of the voice route's
    greeting fork. A terminal or a thin client calls this once on arrival and
    renders the `message` it gets back (or watches it land on `/api/events`,
    like every other line she says).

    Idempotent per session per run — a second call returns `message: null`
    rather than greeting twice — so a client that reconnects can simply call it
    again. On the very first arrival this is the path that plays `BOOTSTRAP.md`'s
    cold open and then retires it (§5.4).
    """
    rt = request.app.state.rt
    if req.channel == "telegram":
        raise HTTPException(422, "telegram origin is reserved for the bot adapter")
    # A greeting that will say nothing is answered before the inference gate
    # (SPEC §9.8): it has no model call to make, so a reload must not queue
    # behind her own work — on a local model that is minutes, and the room shows
    # the whole of it as a busy composer with nothing coming.
    session_id = rt.brain.resolve_session(req.session_id)
    if rt.turns.greet_is_moot(session_id):
        return {"session_id": session_id, "message": None}
    try:
        async with request.app.state.turn_admission:
            return await _tracked(request, req.client_id, rt.turns.greet(
                channel=req.channel, session_id=session_id))
    except HTTPException:
        raise
    except InferenceBusy:
        raise
    except RuntimeStopping as e:
        raise HTTPException(503, str(e)) from e
    except Exception as e:  # noqa: BLE001 — nothing was committed (turns.py)
        raise HTTPException(502, f"greeting failed: {e}")


@router.post("/api/regenerate")
async def regenerate(req: AgainRequest, request: Request):
    """Ask her for another reply to the line she just answered (SPEC §39.2).
    The reply streams as a `draft` like any other and lands in her line as a
    `swipe` event; this answers with the line as it now stands."""
    rt = request.app.state.rt
    try:
        async with request.app.state.turn_admission:
            return await _tracked(request, req.client_id, rt.turns.regenerate(
                req.id, channel=req.channel, client_id=req.client_id))
    except HTTPException:
        raise
    except InferenceBusy:
        raise
    except RuntimeStopping as e:
        raise HTTPException(503, str(e)) from e
    except KeyError:
        raise HTTPException(404, "no such line in this conversation") from None
    except (NotSwipeable, NothingToRedo):
        raise HTTPException(409, "only her last reply can be said again") from None
    except LookupError as e:   # the picture it answered has left the shelf
        raise HTTPException(404, str(e))
    except EmptyReply as e:
        raise HTTPException(502, str(e))
    except Exception as e:  # noqa: BLE001 — her line is as it was (turns.py)
        raise HTTPException(502, f"another reply failed: {e}")


@router.post("/api/swipe")
async def swipe(req: SwipeRequest, request: Request):
    """Make one of the replies on her last line the one that stands (SPEC
    §39.3) — what the ‹ › on her line press. Nothing is generated."""
    rt = request.app.state.rt
    try:
        return await rt.turns.pick(req.id, req.swipe)
    except RuntimeStopping as e:
        raise HTTPException(503, str(e)) from e
    except KeyError:
        raise HTTPException(404, "no such line in this conversation") from None
    except NotSwipeable:
        raise HTTPException(409, "only her last reply can be swiped") from None
    except IndexError:
        raise HTTPException(404, "that line has no such reply") from None


@router.post("/api/chat/cancel")
async def cancel_chat(req: CancelRequest, request: Request):
    """Stop one browser request and any camera work it started."""
    task = _tasks(request).get(req.client_id)
    if task and not task.done():
        # Marked before the cancel, so `_tracked` knows this one was the Stop
        # button and not a disconnect (see `_stopped`).
        _stopped(request).add(req.client_id)
        task.cancel()
    elif len(_cancelled(request)) < 256:
        # The stop POST can beat the original request after AbortController
        # closes its connection. Keep a short tombstone so that late request
        # cannot start generation after the UI has already reported it stopped.
        cancelled = _cancelled(request)
        cancelled.add(req.client_id)
        asyncio.get_running_loop().call_later(30, cancelled.discard, req.client_id)
    rt = request.app.state.rt
    cancelled_selfies = await rt.selfies.cancel(
        req.selfie_ids, client_id=req.client_id) if rt.selfies else []
    return {"cancelled": bool(task) or bool(cancelled_selfies),
            "selfie_ids": cancelled_selfies}
