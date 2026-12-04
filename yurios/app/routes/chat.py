"""POST /api/chat — the §10.1 handler, SSE.

The hot path is recall + assembly + the model stream, nothing else (§2.2).
Journal, index, USER.md, summary, the git commit, and the corpus line all
happen after the reply streams — they never delay the first token.
"""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from yurios.app.providers.admission import InferenceBusy
from yurios.app.providers.reasoning import answer_of
from yurios.app.core import assemble as asm
from yurios.app.memory import summarise
from yurios.app.memory.store import Record
from yurios.app import vaultgit

log = logging.getLogger("mvw.chat")
router = APIRouter()


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=128,
                            pattern=r"^[A-Za-z0-9._:-]+$")
    message: str = Field(min_length=1, max_length=16_384)


def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


_settling: set[asyncio.Task] = set()      # post-turn writes a cancel walked away from


async def post_turn(state, record: Record, session_id: str, turn_count: int) -> None:
    """§10.1 step 9 — the post-turn pipeline, off the critical path (§2.2):
    remember, consume bootstrap, maybe summarise, then ONE git commit.

    Shielded. By now her reply is in the transcript, and the steps below run on
    workers a cancel cannot stop: cancelling here would only release
    `vault_lock` while a worker is still writing the index. The pipeline keeps
    the lock until its last write lands, so a runtime that is stopping waits on
    that lock before it closes her memory (SPEC §29.5)."""
    task = asyncio.create_task(_post_turn(state, record, session_id, turn_count))
    _settling.add(task)
    task.add_done_callback(_settling.discard)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        task.add_done_callback(_log_orphan)    # nobody is left to raise it to
        raise


def _log_orphan(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.error("post-turn pipeline failed after its turn was cancelled",
                  exc_info=task.exception())


async def _post_turn(state, record: Record, session_id: str, turn_count: int) -> None:
    async with state.vault_lock:
        retired_bootstrap = False
        try:
            await state.store.remember(record)
            bootstrap = state.cfg.vault_dir / "soul" / "BOOTSTRAP.md"
            if bootstrap.is_file():
                try:
                    await asyncio.to_thread(
                        vaultgit.mv, state.cfg.vault_dir, "soul/BOOTSTRAP.md",
                        "soul/onboarded/BOOTSTRAP.done.md", force=True)
                    retired_bootstrap = True
                except Exception:
                    log.exception("bootstrap retirement failed (will retry next greeting)")
            if state.utility is not None and turn_count % state.cfg.summary_every_n == 0:
                window = state.sessions.window(
                    session_id, state.cfg.summary_every_n * 2)

                def _who(m: dict) -> str:
                    if m["role"] != "user":
                        return state.soul_name
                    sp = m.get("speaker")
                    if isinstance(sp, dict) and sp.get("is_user") is False:
                        return str(sp.get("name") or sp.get("id") or "resident")
                    return state.cfg.user_name

                exchanges = "\n".join(
                    f"{_who(m)}: {m['content']}" for m in window)
                text = await summarise.update_summary(
                    state.utility,
                    prev_summary=state.store.read_summary(),
                    exchanges=exchanges,
                    char_name=state.soul_name, user_name=state.cfg.user_name,
                    budget_tokens=state.cfg.summary_budget_tokens)
                state.utility_log.log(kind="summarise", exchanges=exchanges,
                                      raw_reply=text)
                # a worker: indexing the summary embeds it (§2.4)
                await asyncio.to_thread(
                    summarise.write_summary, state.cfg.vault_dir, text,
                    state.store.index, state.embedder)
        except Exception:
            log.exception("post-turn pipeline error (turn already served)")
        finally:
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


async def refile_turn(state, record: Record) -> None:
    """The exchange again, with the reply of hers that now stands (SPEC §39.3):
    its journal line and its index row, rewritten under the Vault lock, then
    the day's commit. Not the partner model or the summary — a different reply
    is not a different you, and the turn was already counted. Shielded for
    `post_turn`'s reason: a cancel must not release the lock mid-write."""
    task = asyncio.create_task(_refile_turn(state, record))
    _settling.add(task)
    task.add_done_callback(_settling.discard)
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


@router.post("/api/chat")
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
        memories = await state.store.arecall(req.message, state.cfg.retrieval_k)
        prompt = asm.assemble(
            soul,
            user_md=state.store.read_user_md(),
            summary=state.store.read_summary(),
            memories=memories,
            lore=soul.lorebook_hits(req.message),
            window=state.sessions.window(req.session_id, state.cfg.raw_window_turns),
            user_msg=req.message,
            user_name=state.cfg.user_name,
            reply_length=state.cfg.reply_length,
            system_budget_tokens=state.cfg.system_budget_tokens,
            lorebook_budget_tokens=state.cfg.lorebook_budget_tokens)
        # step 5: the user message enters the transcript before the model speaks
        state.sessions.append_message(req.session_id, "user", req.message)
    except BaseException:
        await release_admission()
        raise

    tokens = state.chat.stream(
        prompt.messages, temperature=state.cfg.temperature,
        max_tokens=state.cfg.max_reply_tokens)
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
