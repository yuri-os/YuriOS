"""GET /api/greeting — the continuity greeting (SPEC §9.8), SSE.

The DoD headline: close the tab, come back tomorrow, she opens with something
you told her before — unprompted. First-ever run (empty Vault) uses
BOOTSTRAP.md's cold open instead; once the relationship exists the bootstrap
is retired (`git mv` → soul/onboarded/, §5.4) and every opener is
memory-grounded, falling back to SCENARIO.md's return greetings on error.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from yurios.app.core import assemble as asm
from yurios.app import vaultgit

log = logging.getLogger("mvw.greeting")
router = APIRouter()


def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _has_history(state) -> bool:
    """Has she met you yet? The journal knows (file-presence semantics, §5.4)."""
    episodic = state.cfg.vault_dir / "memory" / "episodic"
    return episodic.exists() and any(episodic.glob("*.md"))


async def _retire_bootstrap(state) -> None:
    """Consumed once (§5.4): git mv soul/BOOTSTRAP.md soul/onboarded/… and
    commit. From now on, file-absence means 'she has met you'.

    Both halves are git, so both go on a worker thread — a greeting is the
    first thing a page asks for, and this is a host serving every character."""
    def retire() -> None:
        vaultgit.mv(state.cfg.vault_dir, "soul/BOOTSTRAP.md",
                    "soul/onboarded/BOOTSTRAP.done.md", force=True)
        vaultgit.commit(state.cfg.vault_dir, "first session complete", now=True)
    try:
        await asyncio.to_thread(retire)
    except Exception:
        log.exception("bootstrap retirement failed (will retry next greeting)")


GREET_CUE = ("((The room is quiet: {user} is here, and has not spoken. You may speak "
             "first if you have something to say — a thought you were having, a question, "
             "something you want them to hear. Continue the thread you were on; this is "
             "not an arrival, so do not greet them or reintroduce yourself. {context}"
             f"{asm.OWN_VOICE}))")


#: How many of the previous conversation's lines a greeting opens on. Small on
#: purpose: this is a glance back over her shoulder, not the raw window.
GREETING_LOOKBACK = 6


def _last_words(state) -> list[dict]:
    """The tail of the conversation she is greeting them back into.

    This was `[]`, and the greeting ran on `summary.md` alone — which folds
    every `summary_every_n` turns, so the *last* turns of any session are never
    folded at all and the summary can assert, in confident prose, something the
    transcript settled an hour ago. It did: "she asked which one he saw and
    hasn't gotten the answer", four minutes after he answered, and she opened
    with "I never got my answer, you know."

    `raw or text` for `window()`'s reason — the model must see what it
    produced. Empty lines are dropped: a selfie is a chat entry with no words
    in it, and a blank turn in the window teaches her to send one.
    """
    try:
        # `SessionStore` keeps the per-session window; the whole room's
        # transcript is the `ConversationLog` underneath it.
        rows = state.sessions.log.said(GREETING_LOOKBACK)
    except Exception:  # noqa: BLE001 — no transcript is not a failed greeting
        log.debug("greeting: no transcript to open on", exc_info=True)
        return []
    out = []
    for r in rows:
        content = (r.get("raw") or r.get("text") or "").strip()
        if content:
            out.append({"role": r.get("role", "assistant"), "content": content})
    return out


@router.get("/api/greeting")
@router.post("/api/greeting")
async def greeting(session_id: str, request: Request):
    if request.method == "GET":
        # Block cross-site top-level GET navigations from triggering bootstrap
        # retirement or LLM calls under SameSite=Lax cookies (MED-07).
        if (request.headers.get("sec-fetch-site", "").lower() == "cross-site"
                or request.headers.get("sec-fetch-mode", "").lower() == "navigate"):
            raise HTTPException(403, "cross-site GET greeting not allowed; use POST /api/greeting")
    state = request.app.state.mvw
    session = state.sessions.get(session_id)
    if session is None:
        raise HTTPException(404, "unknown session")

    soul = state.soul_loader.load()

    # first-ever meeting: the authored cold open, verbatim (§5.4). Not corpus-
    # logged — it is hand-authored SOUL text, not a model completion (§8 logs
    # what the model generates; the cold open already lives in the card).
    if soul.bootstrap is not None and not _has_history(state):
        async def stream_bootstrap():
            for chunk in soul.bootstrap.split(" "):
                yield sse({"token": chunk + " "})
            state.sessions.append_message(session_id, "assistant", soul.bootstrap)
            yield sse({"done": True})
        return StreamingResponse(stream_bootstrap(),
                                 media_type="text/event-stream")

    # she has met you: retire the bootstrap if it is still around (§5.4)…
    if soul.bootstrap is not None and _has_history(state):
        await _retire_bootstrap(state)

    # …and open from memory (§9.3): persona + USER.md + summary + a top recall.
    user_md = state.store.prompt_profile(reply=False)
    summary = state.store.read_summary()
    probe = summary or user_md or "what matters lately"
    memories = await state.store.arecall(probe, state.cfg.retrieval_k, her_replies=False)
    cue = GREET_CUE.format(user=state.cfg.user_name, context="")
    prompt = asm.assemble(
        soul, user_md=user_md, summary=summary, memories=memories,
        lore=[], window=state.store.prompt_history(_last_words(state)), user_msg=cue,
        user_name=state.cfg.user_name,
        reply_length=state.cfg.reply_length,
        system_budget_tokens=state.cfg.system_budget_tokens,
        lorebook_budget_tokens=state.cfg.lorebook_budget_tokens)

    async def stream_greeting():
        reply = ""
        try:
            async for token in state.chat.stream(
                    prompt.messages, temperature=state.cfg.temperature,
                    max_tokens=state.cfg.max_reply_tokens,
                    cache_points=prompt.cache_points):
                reply += token
                yield sse({"token": token})
        except Exception:
            # fall back to a static return greeting (§9.3) — she still greets
            log.exception("greeting model call failed; using return greeting")
            hour = datetime.datetime.now().hour
            fallback = (soul.return_greetings[0] if hour >= 15
                        else soul.return_greetings[-1]) if soul.return_greetings else ""
            for chunk in fallback.split(" "):
                yield sse({"token": chunk + " "})
            state.sessions.append_message(session_id, "assistant", fallback)
            yield sse({"done": True})
            return

        turn_id = state.corpus.log_turn(
            session_id=session_id, turn_index=session["turn_count"],
            messages=prompt.messages, completion=reply,
            model=state.cfg.chat_model, card_version=soul.card_version,
            companion=soul.name.lower(),
            template_version=prompt.template_version,
            tags=["greeting"])
        state.sessions.append_message(session_id, "assistant", reply,
                                      turn_id=turn_id)

        async def commit_later():
            async with state.vault_lock:
                await asyncio.to_thread(vaultgit.commit, state.cfg.vault_dir,
                                        f"greeting {session_id[:8]}")
        task = asyncio.create_task(commit_later())
        state.pending_tasks.add(task)
        task.add_done_callback(state.pending_tasks.discard)
        yield sse({"done": True, "turn_id": turn_id})

    return StreamingResponse(stream_greeting(), media_type="text/event-stream")
