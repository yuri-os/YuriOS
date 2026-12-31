"""What the mind sends a model, and how it sounds like her (SPEC §22.4, §17.3).

Everything the mind sent a model used to be characterless. `utility` below is
the seam the knowledge store, every DREAM job and the goal-work step are handed,
and it passed the caller's messages through untouched — so her diary's whole
character content was the string "You are {char}", and two Vaults with
completely different cards produced byte-identical prompts for their private
thinking. Fixing that is `soul_text`, and the reason these three live together:
the persona blocks, the cache that makes them affordable at ten calls a night,
and the one call that spends the budget.

Split out of `loop.py` because a tick's *decisions* and a tick's *prompts* are
different work — one is read when the ladder misbehaves, the other when she
stops sounding like herself. `loop` keeps thin methods over these; see the note
there on why.

`loop` is deliberately unannotated, for the reason `world/runtime.py` gives:
naming its type means importing `MindLoop`, and `tests/test_layering.py` reads a
`TYPE_CHECKING` import off the parse tree like any other.
"""
from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar

from yurios.app.memory import governance, policy as gov
from yurios.app.core.assemble import soul_preamble
from yurios.app.core.untrusted import reading_rules
from yurios.app.providers.admission import GaveWay, inference_admission, waited_on
from yurios.models import model_is_local
from yurios.kernel import correlate
from yurios.world.vram import PATIENT_WAIT_S

from . import development
from .hands import stands_down_while_talking
from .withheld import BudgetSpent, Withheld as Withheld, YieldedToChat

log = logging.getLogger("mind.prompts")

#: Set while a later round of a chained step is asked (SPEC §22.4,
#: mind/handwork.py): that round already opens with a one-line reminder of
#: who she is, so `utility` leaves the card off it.
FOLLOWUP: ContextVar[bool] = ContextVar("mind_compact_followup", default=False)
# A hand round reads this in the same task as its ask, before dispatching it.
PROMPT_ID: ContextVar[str | None] = ContextVar("mind_prompt_id", default=None)


def goal_history(goal) -> str:
    """A bounded record of actual attempts, including gate refusals (SPEC §22.4)."""
    history = goal.meta.get("decisions", [])
    if not isinstance(history, list):
        return ""
    lines = [str(line)[:400] for line in history[-6:] if isinstance(line, str)]
    if not lines:
        return ""
    return ("RECENT DECISIONS ON THIS GOAL (newest last)\n\n"
            + "\n".join(f"- {line}" for line in lines)
            + "\n\nThese are outcomes, not evidence that the work was completed. "
              "Use them to advance the goal rather than repeating an unchanged "
              "attempt. A blocked reach-out has not been delivered; do not "
              "invent urgency or another delivery route to evade the gate.")


def with_soul(messages: list[dict], preamble: str) -> list[dict]:
    """Prepend the persona blocks to a prompt's system message (SPEC §22.4).

    Fused onto the existing system message rather than added as a second one:
    a chat template renders two system turns however it likes, and half the
    local models this runs on silently drop the second. The instruction the
    caller wrote stays *after* the persona, because it is the part that says
    what this particular call is for and the last thing read wins ties.
    """
    out = [dict(m) for m in messages]
    for m in out:
        if m.get("role") == "system":
            m["content"] = f"{preamble}\n\n{m.get('content', '')}".strip()
            return out
    return [{"role": "system", "content": preamble}, *out]


def soul_text(loop, *, full: bool = True) -> str:
    """The persona blocks her private prompts open with (SPEC §22.4, §7.1).

    Cached, because `SoulLoader.load()` re-reads the whole soul directory
    on every call by design (§5) — correct for a turn, wasteful for a night
    that makes ten of them. Keyed on the newest mtime in `soul/`, so an
    edit she made through the self-edit gate is picked up without a
    restart and without a signal, the way `KnowledgeStore.search` watches
    its index.

    Never raises. A missing or mangled soul costs the block and not the
    call, which is §20.2's rule for the shelf applied to the self.
    """
    mode = str(getattr(loop.cfg, "mind_soul_in_prompts", "full") or "full").lower()
    if mode == "off":
        return ""
    full = full and mode != "brief"
    try:
        soul_dir = loop.cfg.vault_dir / "soul"
        # …and the blocks' files and state (§41.4): a stage that moved is a
        # different self, and must not wait out the cache to be her
        blocks_dir = loop.cfg.vault_dir / "blocks"
        state_dir = loop.cfg.vault_dir / "state" / "blocks"
        stamp = max((p.stat().st_mtime for p in
                     [*soul_dir.glob("*.md"), soul_dir / "soul.yaml",
                      loop.cfg.vault_dir / gov.LEDGER,
                      loop.cfg.vault_dir / "memory/semantic/forgotten.md",
                      *blocks_dir.glob("*/BLOCK.md"),
                      *blocks_dir.glob("*/overlays/*.md"),
                      *state_dir.glob("*.json")]
                     if p.is_file()),
                     default=0.0)
    except OSError:
        stamp = 0.0
    key = (stamp, full)
    cached_key, cached_text, cached_at = loop._soul_cache
    ttl = float(getattr(loop.cfg, "mind_soul_cache_s", 300.0) or 0.0)
    if cached_key == key and (loop.clock.now() - cached_at) < ttl:
        return cached_text
    text = ""
    try:
        loader = getattr(loop.brain.state, "soul_loader", None)
        if loader is not None:
            text = soul_preamble(
                loader.load(),
                user_md=governance.clean_profile(gov.Policy(loop.vault.vault),
                                                     loop.vault.read("soul/USER.md")),
                user_name=loop.cfg.user_name, full=full)
    except Exception:  # noqa: BLE001 — an absent self is not a dead tick
        log.warning("soul preamble unavailable", exc_info=True)
        text = ""
    loop._soul_cache = (key, text, loop.clock.now())
    return text


def soul_drives(loop) -> list[str]:
    """Current durable motives, loaded live like every other SOUL surface."""
    try:
        loader = getattr(loop.brain.state, "soul_loader", None)
        if loader is None:
            return []
        soul = loader.load()
        return development.motives(soul) if development.enabled(loop.cfg) else list(soul.drives)
    except Exception:  # noqa: BLE001 — absent drives cost context, not a night
        log.warning("character drives unavailable", exc_info=True)
        return []


async def utility(loop, messages: list[dict], *, soul: bool = False,
                   **params) -> str:
    """Local-tier utility call, debited against the governor. The loop's
    only other model use is inside deliberate ACT speech (SPEC §17.3).

    One instrumentation point covers five callers: the knowledge store, the
    dream consolidator and the goal-work step are all handed `MindLoop._utility`
    (which is this) as their `utility` seam, so the prompt each of them sends is
    recorded here, labelled by whichever ACT opened the scope.

    `soul` opts a caller into the persona blocks (§22.4). It defaults off
    rather than on because the two callers that reach this method *without*
    going through a job flag — the knowledge store's chunk blurbs and the
    consolidator — are the two doing mechanical extraction, and a shelf
    blurb written in character is a shelf that lies about what it read.
    Everything that thinks as *her* passes `soul=True` explicitly.

    `params` are the provider's, not this method's, and they are handed
    over untouched — `thinking`, `reasoning_effort`, `max_tokens`,
    `timeout`. This used to take `soul` and nothing else, and a seam that
    accepts no parameters is a seam that *rejects* them: a DREAM research
    round asking for `thinking=False` did not get a thoughtless call, it
    got a `TypeError` and a job that failed every night. Nothing here reads
    them, and that is the point — the knob a job turns is the provider's
    knob, and this method's job is to not be in the way of it.
    """
    utility = loop.brain.state.utility
    if utility is None:
        return ""
    yields = loop.yields_to_chat()
    if yields and loop.chat_has_model():
        raise YieldedToChat                 # don't start what would be given up
    # A follow-up round already carries the one-line reminder (§22.4). Fusing
    # the card again here is the resend `MIND_COMPACT_FOLLOWUPS` exists to stop.
    if soul and not FOLLOWUP.get():
        preamble = soul_text(loop)
        if preamble:
            messages = with_soul(messages, preamble)
    # A diary line, a recalled memory, a document: outside text can stand in
    # any of these, and every call the mind makes passes here (§7.4).
    material = "\n".join(str(m.get("content") or "") for m in messages[1:])
    if messages and messages[0].get("role") == "system":
        messages = [{**messages[0], "content": reading_rules(
            messages[0]["content"], material)}, *messages[1:]]
    # Work a button started or handed off has nobody to take a yield back to,
    # so it waits for the person instead, and asks again if one arrives (§17.4).
    # Not when it is part of their own turn: that would wait for itself.
    waits = not yields and stands_down_while_talking(loop.cfg)
    gate = inference_admission()
    while True:
        if waits and not waited_on():
            await gate.quiet()
        # A selfie may be holding her brain's VRAM right now (§7.6). Wait at
        # the door rather than JIT-loading the chat model back onto a card the
        # render hasn't finished with — the OOM that killed half of one night's
        # dreamt selfies, because the DREAM selfie job starts a render and then
        # immediately asks the model about the next day. Patiently: nothing
        # here is a person waiting for an answer. Then `hold`, so a park that
        # starts now waits for this call instead of evicting under it — and in
        # that order, or the park's quiet wait would be waiting for a call
        # that is waiting for the park.
        await loop.park_gate.wait(timeout_s=PATIENT_WAIT_S)
        # Asked again: a render is minutes, and whoever wrote during it is let in
        # by the same door at the same moment. Their turn may not have reached her
        # model yet, so a person waiting counts as well as a turn under way.
        if yields and (loop.chat_has_model() or gate.persons_waiting):
            raise YieldedToChat
        try:
            async with loop.park_gate.hold():
                if loop.governed() and loop.budget.spent():
                    raise BudgetSpent           # the last thing before the call
                # Debited request by request, as each one ends (providers/usage.py):
                # a retry inside the provider is a second bill, and so is a call
                # that timed out or was given up half way.
                with loop.budget.meter() as spend:
                    if yields:
                        text = await _yielding(loop, utility.complete(messages, **params))
                    elif waits and not waited_on():
                        text = await gate.gives_way(
                            lambda: utility.complete(messages, **params))
                    else:
                        text = await utility.complete(messages, **params)
                if not spend.calls:             # a provider that reports nothing
                    loop.budget.debit("".join(str(m.get("content") or "")
                                              for m in messages), text,
                                      local=model_is_local(loop.cfg.utility_model))
            break
        except GaveWay:
            log.info("background work gave the model to a person's turn")
    origin = correlate.current()
    prompt_id = loop.prompt_log.record(
        kind=(origin.kind if origin and origin.kind != correlate.TICK
              else correlate.UTILITY),
        messages=messages, completion=text, model=loop.cfg.utility_model,
        tier="utility")
    PROMPT_ID.set(prompt_id)
    return text


async def _yielding(loop, call) -> str:
    """Run one model call that a user turn may take back (SPEC §17.4).

    It runs as a task of its own, so `MindLoop.turn_started` can cancel it.
    Cancelling the task cancels the request: LiteLLM's HTTP client drops the
    connection, a local server stops generating, and the place this call held
    in the process-wide inference queue goes to her reply.

    A cancel can also come from outside, when the tick itself is cancelled at
    shutdown. Only the cancel that `turn_started` asked for, while the tick
    was not being cancelled, becomes `YieldedToChat`. Any other cancel goes
    on as a cancel.
    """
    task = asyncio.ensure_future(call)
    loop._model_call, loop._model_yielded = task, False
    try:
        return await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if loop._model_yielded and not (current and current.cancelling()):
            raise YieldedToChat from None
        raise
    finally:
        loop._model_call = None
