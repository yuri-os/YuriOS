"""POST /api/chat — the §10.1 handler, SSE.

The hot path is recall + assembly + the model stream, nothing else (§2.2).
Journal, index, USER.md, summary, the git commit, and the corpus line all
happen after the reply streams — they never delay the first token.
"""
from __future__ import annotations

from yurios import activity

import asyncio
import json
import logging
from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass, field

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from yurios.app.providers.admission import (
    GaveWay, InferenceBusy, inference_admission, person_waiting, reply_given,
)
from yurios.app.providers.reasoning import answer_of
from yurios.app.core import assemble as asm
from yurios.app.core.untrusted import mend
from yurios.app.memory import summarise
from yurios.app.memory.store import Record, one_line
from yurios.app import vaultgit
from yurios.models import model_is_local

log = logging.getLogger("mvw.chat")
router = APIRouter()


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=128,
                            pattern=r"^[A-Za-z0-9._:-]+$")
    message: str = Field(min_length=1, max_length=16_384)


def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@dataclass
class MemoryWrites:
    """One character's in-flight file writes and FIFO of deferred model work."""
    settling: set[asyncio.Task] = field(default_factory=set)
    queue: deque[_Owed] = field(default_factory=deque)
    worker: asyncio.Task | None = None
    stopping: bool = False
    attempting: bool = False


def _writes(state) -> MemoryWrites:
    writes = getattr(state, "writes", None)
    if writes is None:                   # a standalone brain or test state
        state.writes = writes = MemoryWrites()
    return writes


async def post_turn(state, record: Record, session_id: str, turn_count: int) -> None:
    """§10.1 step 9 — the post-turn pipeline, off the critical path (§2.2):
    remember, consume bootstrap, maybe summarise, then ONE git commit.

    Shielded. By now her reply is in the transcript, and the steps below run on
    workers a cancel cannot stop: cancelling here would only release
    `vault_lock` while a worker is still writing the index. The pipeline keeps
    the lock until its last write lands, so a runtime that is stopping waits on
    that lock before it closes her memory (SPEC §29.5).

    Her reply is done by the time this runs, so the person who asked for it is
    no longer waiting (`reply_given`), and the model calls below give way to
    anyone who still is, on any character on the node (SPEC §2.6)."""
    # Schedule the journal/index write before waking the FIFO. Otherwise a
    # retry can take the Vault for an entire generation ahead of this write.
    task = asyncio.create_task(_post_turn(state, record, session_id, turn_count))
    reply_given()
    settling = _writes(state).settling
    settling.add(task)
    task.add_done_callback(settling.discard)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        task.add_done_callback(_log_orphan)    # nobody is left to raise it to
        raise


def _log_orphan(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.error("post-turn pipeline failed after its turn was cancelled",
                  exc_info=task.exception())


def _gives_way(state):
    """The gate's `gives_way` when her memory's model calls stand down for a
    person (SPEC §2.6), else None. A local utility model is the machine their
    reply needs; a hosted one is somebody else's, and its calls are paid for."""
    if getattr(state, "utility", None) is None:
        return None
    if not model_is_local(str(getattr(state.cfg, "utility_model", "") or "")):
        return None
    return inference_admission().gives_way


async def _summarise(state, exchanges: str, gives_way) -> None:
    """The rolling summary over `exchanges`, written and indexed. Raises
    `GaveWay` when its model call stood down for a person (SPEC §2.6)."""
    exchanges = state.store.without_forgotten(exchanges)
    if not exchanges.strip():
        return

    previous = state.store.read_summary()
    # line by line, and only now: the forget rules above match whole lines
    shown = "\n".join(mend(line) for line in exchanges.splitlines())

    def call():
        return summarise.update_summary(
            state.utility,
            prev_summary=previous,
            exchanges=shown,
            char_name=state.soul_name, user_name=state.cfg.user_name,
            budget_tokens=state.cfg.summary_budget_tokens)

    text = await (gives_way(call) if gives_way is not None else call())
    if state.store.without_forgotten(exchanges) != exchanges:
        return
    text = state.store.without_forgotten(text)
    if not text.strip():
        return
    state.utility_log.log(kind="summarise", exchanges=exchanges, raw_reply=text)
    # a worker: indexing the summary embeds it (§2.4)
    await asyncio.to_thread(
        summarise.write_summary, state.cfg.vault_dir, text,
        state.store.index, state.embedder, inputs=previous + "\n" + exchanges)


async def _defer(call):
    """Keep a new model call behind a previous turn's unfinished work, or until
    the owner resumes background work (SPEC §44.6)."""
    raise GaveWay("not now")


async def _post_turn(state, record: Record, session_id: str, turn_count: int) -> None:
    writes = _writes(state)
    owed_partner = owed_exchanges = ""
    async with state.vault_lock:
        # Check and enqueue under the same lock the worker holds while filing.
        # Reading the exchange is the utility model's work: queued through a
        # pause, and simply not done when it isn't allowed (§44.6).
        held = activity.held(state.cfg, "summaries")
        reads = held or activity.allowed(state.cfg, "summaries")
        gives_way = _defer if writes.queue or held or not reads else _gives_way(state)
        retired_bootstrap = False
        try:
            if gives_way is None:
                await state.store.remember(record)
            else:
                written = await state.store.remember(record, gives_way=gives_way)
                owed_partner = (getattr(written, "partner_owed", "") or "") if reads else ""
            bootstrap = state.cfg.vault_dir / "soul" / "BOOTSTRAP.md"
            if bootstrap.is_file():
                try:
                    await asyncio.to_thread(
                        vaultgit.mv, state.cfg.vault_dir, "soul/BOOTSTRAP.md",
                        "soul/onboarded/BOOTSTRAP.done.md", force=True)
                    retired_bootstrap = True
                except Exception:
                    log.exception("bootstrap retirement failed (will retry next greeting)")
            if (state.utility is not None and reads
                    and turn_count % state.cfg.summary_every_n == 0):
                window = state.store.prompt_history(state.sessions.window(
                    session_id, state.cfg.summary_every_n * 2))

                def _who(m: dict) -> str:
                    if m["role"] != "user":
                        return state.soul_name
                    sp = m.get("speaker")
                    if isinstance(sp, dict) and sp.get("is_user") is False:
                        return str(sp.get("name") or sp.get("id") or "resident")
                    return state.cfg.user_name

                exchanges = "\n".join(
                    f"{_who(m)}: {one_line(m['content'])}" for m in window)
                try:
                    await _summarise(state, exchanges, _defer if owed_partner else gives_way)
                except GaveWay:
                    owed_exchanges = exchanges
        except Exception:
            log.exception("post-turn pipeline error (turn already served)")
        finally:
            if owed_partner or owed_exchanges:
                _owe(state, _Owed(record, partner=owed_partner, exchanges=owed_exchanges))
            # every durable change reaches a commit — the diary of how she grew,
            # one entry a day rather than one a turn (§2.1)
            message = f"turn {session_id[:8]}:{record.turn_index}"
            if retired_bootstrap:
                message += "; first session complete"
            # off the loop: git is a subprocess, and this host is holding every
            # other character's room open while it runs (§2.2). A turn waits out
            # the daily window; the once-ever retirement does not (§2.1).
            await asyncio.to_thread(vaultgit.commit, state.cfg.vault_dir, message,
                                    now=retired_bootstrap)


@dataclass
class _Owed:
    """What a turn's memory write gave way on (SPEC §2.6), still to be done."""
    record: Record
    partner: str = ""          # the exchange whose partner-model update is owed
    exchanges: str = ""        # the window whose summary update is owed

    def pending(self) -> bool:
        return bool(self.partner or self.exchanges)

    def __str__(self) -> str:
        what = [name for name, owed in (("partner-model update", self.partner),
                                        ("summary", self.exchanges)) if owed]
        return (f"turn {self.record.session_id[:8]}:{self.record.turn_index} "
                + " and ".join(what))


def _owe(state, owed: _Owed) -> None:
    """Append under the Vault lock. A later turn cannot pass the head."""
    _writes(state).queue.append(owed)
    resume_owed(state)


def resume_owed(state) -> None:
    """Start on what is owed, if nothing is already. Called for each new debt,
    and again when the owner resumes background work (SPEC §44.6)."""
    writes = _writes(state)
    if (writes.queue and not writes.stopping and not activity.held(state.cfg, "summaries")
            and (writes.worker is None or writes.worker.done())):
        writes.worker = asyncio.create_task(_pay_owed(state, writes))


async def _pay_owed(state, writes: MemoryWrites) -> None:
    """Wait outside the Vault. Stop may cancel these waits, never a write."""
    gate = inference_admission()
    park = getattr(state, "park_gate", None)
    # A pause leaves the queue as it is: `resume_owed` comes back to it.
    while writes.queue and not writes.stopping and not activity.held(state.cfg, "summaries"):
        await gate.quiet()
        if park is not None and not await park.wait():
            continue
        async with state.vault_lock:
            # A person or a render may have arrived while we waited for the lock.
            if writes.stopping:
                return
            if gate.persons_waiting or (park is not None and not park.is_open):
                continue
            owed = writes.queue[0]
            writes.attempting = True
            try:
                async with park.hold() if park is not None else nullcontext():
                    await _settle_owed(state, owed)
                if not owed.pending():
                    writes.queue.popleft()
            finally:
                writes.attempting = False


async def _settle_owed(state, owed: _Owed) -> None:
    """Clear each completed step before the next one can give way."""
    if activity.held(state.cfg, "summaries"):
        return
    if not activity.allowed(state.cfg, "summaries"):
        owed.partner = owed.exchanges = ""
        return
    done = False
    try:
        if owed.partner:
            await state.store.update_partner(owed.record, gives_way=_gives_way(state))
            owed.partner, done = "", True
        if owed.exchanges:
            await _summarise(state, owed.exchanges, _gives_way(state))
            owed.exchanges, done = "", True
    except GaveWay:
        pass
    except Exception:
        log.exception("%s failed (turn already served)", owed)
        owed.partner = owed.exchanges = ""
    finally:
        if done:
            try:
                await asyncio.to_thread(
                    vaultgit.commit, state.cfg.vault_dir,
                    f"turn {owed.record.session_id[:8]}:{owed.record.turn_index}")
            except Exception:
                log.exception("deferred memory commit failed")


async def drop_owed(state) -> None:
    """Close admission before draining shielded writes (SPEC §29.5).

    A cancelled voice turn may still be filing and enqueue more work. Wait for
    that producer as well as an active consumer before discarding the queue.
    """
    writes = getattr(state, "writes", None)
    if writes is None:
        return
    writes.stopping = True
    worker = writes.worker
    if worker is not None:
        if not writes.attempting:
            worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
    # Standalone SSE schedules post_turn in a task that may not yet have
    # created its shielded child.
    if pending := getattr(state, "pending_tasks", None):
        await asyncio.gather(*pending, return_exceptions=True)
    if writes.settling:
        await asyncio.gather(*writes.settling, return_exceptions=True)
    while writes.queue:
        log.warning("%s dropped at stop: it was still waiting for a quiet moment "
                    "or for background work to be resumed", writes.queue.popleft())


async def refile_turn(state, record: Record) -> None:
    """The exchange again, with the reply of hers that now stands (SPEC §39.3):
    its journal line and its index row, rewritten under the Vault lock, then
    the day's commit. Not the partner model or the summary — a different reply
    is not a different you, and the turn was already counted. Shielded for
    `post_turn`'s reason: a cancel must not release the lock mid-write.
    Like `post_turn`, it runs once her reply is done (`reply_given`)."""
    task = asyncio.create_task(_refile_turn(state, record))
    reply_given()
    settling = _writes(state).settling
    settling.add(task)
    task.add_done_callback(settling.discard)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        task.add_done_callback(_log_orphan)
        raise


async def _refile_turn(state, record: Record) -> None:
    async with state.vault_lock:
        try:
            await state.store.refile(record)
        except Exception:
            log.exception("re-filing a reply failed (the page already shows it)")
        finally:
            message = f"turn {record.session_id[:8]}:{record.turn_index} re-filed"
            await asyncio.to_thread(vaultgit.commit, state.cfg.vault_dir, message)


async def _waiting_for_stream():
    # Request scope includes waiting for admission, streaming and disconnect.
    async with person_waiting():
        yield


@router.post("/api/chat", dependencies=[Depends(_waiting_for_stream)])
async def chat(req: ChatRequest, request: Request):
    state = request.app.state.mvw
    session = state.sessions.get(req.session_id)
    if session is None:
        raise HTTPException(404, "unknown session")

    admission = request.app.state.turn_admission
    await admission.__aenter__()
    admitted = True

    async def release_admission() -> None:
        nonlocal admitted
        if admitted:
            admitted = False
            await admission.__aexit__(None, None, None)

    # ---- §10.1 steps 2–4: everything the prompt needs, before the stream ----
    turn_index = session["turn_count"]
    try:
        soul = state.soul_loader.load()                       # read every turn (§5)
        memories = await state.store.arecall(
            req.message, state.cfg.retrieval_k, her_replies=False)
        prompt = asm.assemble(
            soul,
            user_md=state.store.prompt_profile(req.session_id, reply=False),
            summary=state.store.read_summary(),
            memories=memories,
            lore=soul.lorebook_hits(req.message),
            window=state.store.prompt_history(
                state.sessions.window(req.session_id, state.cfg.raw_window_turns)),
            user_msg=req.message,
            user_name=state.cfg.user_name,
            reply_length=state.cfg.reply_length,
            system_budget_tokens=state.cfg.system_budget_tokens,
            lorebook_budget_tokens=state.cfg.lorebook_budget_tokens)
        prompt.add_reply_directives(state.store.directives(req.session_id))
        # step 5: the user message enters the transcript before the model speaks
        state.sessions.append_message(req.session_id, "user", req.message)
    except BaseException:
        await release_admission()
        raise

    tokens = state.chat.stream(
        prompt.messages, temperature=state.cfg.temperature,
        max_tokens=state.cfg.max_reply_tokens, cache_points=prompt.cache_points,
        **({"activity_purpose": "reply"} if getattr(state.cfg, "_activity", None) else {}))
    first_token: str | None = None
    initial_error: Exception | None = None
    try:
        first_token = await anext(tokens)
    except StopAsyncIteration:
        pass
    except InferenceBusy:
        state.sessions.drop_last(req.session_id, "user")
        await release_admission()
        raise
    except Exception as exc:
        initial_error = exc
    except BaseException:
        await release_admission()
        raise

    async def stream():
        reply = ""
        try:
            if initial_error is not None:
                raise initial_error
            if first_token is not None:
                reply += first_token
                yield sse({"token": first_token})
            async for token in tokens:
                reply += token
                yield sse({"token": token})
        except Exception as e:
            # §10.1: a mid-stream failure emits an error event and writes NO
            # corpus record and NO partial commit.
            log.exception("model stream failed")
            yield sse({"error": str(e)})
            return

        # ---- steps 7–8: transcript + corpus + bookkeeping ----
        # The corpus keeps what she generated; the rest keeps what she said
        # (SPEC §2.1) — a reasoning pass is neither the window nor her memory.
        said = answer_of(reply)
        turn_id = state.corpus.log_turn(
            session_id=req.session_id, turn_index=turn_index,
            messages=prompt.messages, completion=reply,
            model=state.cfg.chat_model,
            card_version=soul.card_version,
            companion=soul.name.lower(),
            template_version=prompt.template_version,
            gen_params={"temperature": state.cfg.temperature})
        state.sessions.append_message(req.session_id, "assistant", said,
                                      turn_id=turn_id)
        state.sessions.bump_turn(req.session_id)
        if prompt.directive_ids:
            await asyncio.to_thread(state.store.consume, prompt.directive_ids)

        # step 9: schedule the post-turn pipeline; never blocks the stream
        record = Record(session_id=req.session_id, turn_index=turn_index,
                        user_msg=req.message, reply=said)
        task = asyncio.create_task(
            post_turn(state, record, req.session_id, turn_index + 1))
        state.pending_tasks.add(task)
        task.add_done_callback(state.pending_tasks.discard)

        yield sse({"done": True, "turn_id": turn_id})

    async def admitted_stream():
        try:
            async for event in stream():
                yield event
        finally:
            try:
                close = getattr(tokens, "aclose", None)
                if close is not None:
                    await close()
            finally:
                await release_admission()

    return StreamingResponse(admitted_stream(), media_type="text/event-stream")
