"""The day's tokens are a stop for her own thinking (SPEC §17.3).

The governor used to be read after the fact. IDLE shed, but a goal step was as
eligible in DORMANT as in IDLE and DREAM never looked, so a spent day went on
spending; and the ledger missed what cost most — the second and third request
inside one call, and the ones that timed out. These pin the refusal before the
call, what it does not refuse, and what a call is counted as.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from yurios.app.providers.openrouter import LiteLLMChatModel, LiteLLMUtilityModel
from yurios.app.providers.usage import SPEND, spending
from yurios.mind import prompts
from yurios.mind.loop import WAITS_FOR_TOKENS, DreamInProgress
from yurios.mind.policy import DORMANT, DREAM, IDLE, ActivityController
from yurios.mind.util import iso_of

from .conftest import FakeUtility, ScriptedUtility, make_mind

ASKED = [{"role": "system", "content": "s" * 400}, {"role": "user", "content": "hi"}]


class Counting(FakeUtility):
    def __init__(self):
        self.calls = 0

    async def complete(self, messages, **params):
        self.calls += 1
        return await super().complete(messages, **params)


def spend_the_day(rig) -> None:
    rig.mind.budget.debit_tokens(rig.mind.cfg.mind_daily_tokens)
    assert rig.mind.budget.spent()


def resting(rig, state=DORMANT) -> None:
    rig.mind.activity.state = state
    rig.mind.activity.last_user_msg = rig.clock.now() - 6 * 3600
    rig.mind._last_turn_end = rig.clock.now() - 6 * 3600


def a_night_owed(rig, vault) -> None:
    day = vault / "memory" / "episodic" / "2026-07-05.md"
    day.parent.mkdir(parents=True, exist_ok=True)
    day.write_text("### 09:00  Sam: remember I like tea ⇄ Yuri: I will\n")


# ---- the stop ---------------------------------------------------------------

@pytest.mark.parametrize("state", [IDLE, DORMANT])
async def test_a_goal_makes_no_call_on_a_spent_day(cfg, seeded_vault, state):
    utility = Counting()
    rig = make_mind(cfg, seeded_vault, utility=utility)
    goal = rig.mind.goals.add("work out the kettle question", kind="task",
                              priority=0.9, provenance="user:asked")
    resting(rig, state)
    spend_the_day(rig)

    trace = await rig.mind.tick()

    assert utility.calls == 0
    assert any(WAITS_FOR_TOKENS in a["why"] for a in trace["appraised"]
               if "kettle" in a["what"])
    kept = rig.mind.goals.get(goal.id)
    assert kept.steps == 0 and "decisions" not in kept.meta
    rig.mind.budget.reset()
    await rig.mind.tick()
    assert utility.calls > 0, "it comes back when the day does"


async def test_the_night_is_not_entered_or_kept_on_a_spent_day(cfg, seeded_vault):
    utility = Counting()
    rig = make_mind(cfg.model_copy(update={"mind_dream_start_hour": 0,
                                           "mind_dream_end_hour": 24}),
                    seeded_vault, utility=utility)
    a_night_owed(rig, seeded_vault)
    resting(rig, DREAM)
    spend_the_day(rig)

    await rig.mind.tick()

    assert utility.calls == 0
    assert rig.mind.activity.state == DORMANT
    assert rig.mind.dreams.due(), "still owed"


def test_the_ladder_does_not_climb_into_a_night_it_cannot_pay_for(tmp_path, cfg, clock):
    ladder = ActivityController(tmp_path, clock, cfg.model_copy(update={
        "mind_dream_start_hour": 0, "mind_dream_end_hour": 24}))
    ladder.state = DORMANT
    assert ladder.update(dream_backlog=True, budget_pressure=1.0) == DORMANT
    assert ladder.update(dream_backlog=True, budget_pressure=0.9) == DREAM
    assert ladder.update(dream_backlog=True, budget_pressure=1.0) == DORMANT


async def test_a_step_stops_at_the_call_after_the_one_that_spent_the_day(
        cfg, seeded_vault):
    utility = ScriptedUtility()
    rig = make_mind(cfg, seeded_vault, utility=utility)

    async def steps(*_a, **_kw):
        await rig.mind._utility(ASKED)
        spend_the_day(rig)
        await rig.mind._utility(ASKED)
        raise AssertionError("a second call was made")

    rig.mind.goals.add("think it over", kind="task", priority=0.9,
                       provenance="user:asked")
    rig.mind._act = steps
    resting(rig, IDLE)
    trace = await rig.mind.tick()
    assert len(utility.calls) == 1
    assert trace["acted"]["result"] == f"yielded: {WAITS_FOR_TOKENS}"


async def test_what_is_not_her_own_thinking_is_never_refused(cfg, seeded_vault):
    """A person's turn does not come through here at all; a reading already
    given out does, off the tick's task, and has bounds of its own."""
    utility = ScriptedUtility()
    rig = make_mind(cfg, seeded_vault, utility=utility)
    spend_the_day(rig)
    await rig.mind._utility(ASKED)
    assert len(utility.calls) == 1
    assert await rig.mind._compose("((a timer rang))")


async def test_a_dated_message_still_goes_when_it_is_due(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.mind.goals.add("remind them the train is at six", kind="reach_out",
                       priority=0.9, provenance="user:asked",
                       due=iso_of(rig.clock.now()))
    resting(rig, IDLE)
    spend_the_day(rig)
    await rig.mind.tick()
    assert rig.proactive_messages()


# ---- a night by hand --------------------------------------------------------

async def test_a_night_by_hand_is_refused_on_a_spent_day(cfg, seeded_vault):
    utility = Counting()
    rig = make_mind(cfg, seeded_vault, utility=utility)
    a_night_owed(rig, seeded_vault)
    spend_the_day(rig)
    with pytest.raises(prompts.BudgetSpent):
        await rig.mind.dream_now(day="2026-07-05")
    assert utility.calls == 0


async def test_a_night_by_hand_stops_when_the_day_runs_out(cfg, seeded_vault):
    class Dear(Counting):
        async def complete(self, messages, **params):
            answer = await super().complete(messages, **params)
            spend_the_day(rig)
            return answer

    utility = Dear()
    rig = make_mind(cfg, seeded_vault, utility=utility)
    a_night_owed(rig, seeded_vault)
    with pytest.raises(prompts.BudgetSpent):
        await rig.mind.dream_now()
    assert utility.calls == 1
    assert not rig.mind._dreaming_by_hand and not rig.mind._by_hand


async def test_nights_by_hand_do_not_queue_up(cfg, seeded_vault):
    held = asyncio.Event()

    class Slow(Counting):
        async def complete(self, messages, **params):
            await held.wait()
            return await super().complete(messages, **params)

    rig = make_mind(cfg, seeded_vault, utility=Slow())
    a_night_owed(rig, seeded_vault)
    first = asyncio.create_task(rig.mind.dream_now(only="consolidate"))
    await asyncio.sleep(0)
    for _ in range(3):
        with pytest.raises(DreamInProgress):
            await rig.mind.dream_now(only="consolidate")
    held.set()
    assert (await first).jobs


async def test_the_partner_rewrite_is_on_the_same_meter(cfg, seeded_vault):
    """The night's last call went from the memory store straight to the model:
    never refused, never debited."""
    utility = Counting()
    rig = make_mind(cfg, seeded_vault, utility=utility)
    seen = {}

    async def evolve(**kw):
        seen.update(kw)
        await kw["utility"].complete(ASKED)
        return False

    rig.mind.store.evolve_partner = evolve
    a_night_owed(rig, seeded_vault)
    await rig.mind.dream_now(only="consolidate")
    assert "utility" in seen
    before = rig.mind.budget.snapshot()["calls"]
    assert before == utility.calls


# ---- what a call is counted as ----------------------------------------------

def answer(content="", *, prompt=1000, completion=0, finish="stop", reasoning=""):
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason=finish, message=SimpleNamespace(
            content=content, reasoning_content=reasoning))],
        usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion,
                              total_tokens=prompt + completion,
                              completion_tokens_details=None))


async def spent_on(monkeypatch, replies, **params) -> list[int]:
    """The debits one utility call makes against scripted server replies."""
    replies = iter(replies)

    async def fake(**_call):
        reply = next(replies)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr("litellm.acompletion", fake)
    debits: list[int] = []
    with spending(debits.append):
        try:
            await LiteLLMUtilityModel("some/model").complete(ASKED, **params)
        except Exception:  # noqa: BLE001 — what it cost is the question
            pass
    return debits


async def test_every_request_inside_one_call_is_debited(monkeypatch):
    schema = {"type": "json_schema", "json_schema": {}}
    debits = await spent_on(monkeypatch, [
        answer("", completion=900),               # the schema got nothing
        answer('{"a": 1}', completion=20, reasoning="hm")], response_format=schema)
    assert debits == [1900, 1020]


async def test_a_timeout_is_debited_and_a_refusal_is_not(monkeypatch):
    import litellm
    kw = {"model": "m", "llm_provider": "openrouter"}
    timeout = litellm.Timeout("slow", **kw)
    assert await spent_on(monkeypatch, [timeout]) == [100]       # the prompt, ~chars/4
    assert await spent_on(monkeypatch, [litellm.RateLimitError("no", **kw)]) == []
    away = litellm.APIConnectionError(message="refused", **kw)
    assert await spent_on(monkeypatch, [away]) == []
    # the OpenAI SDK's routes call the same thing a 500
    refused = litellm.InternalServerError(message="Connection error.", **kw)
    refused.__cause__ = httpx.ConnectError("refused")
    assert await spent_on(monkeypatch, [refused]) == []


# ---- a model on this machine -------------------------------------------------

def reports(*requests):
    """A utility model whose one call makes these requests: (tokens, local)."""
    class Reporting(FakeUtility):
        async def complete(self, messages, **params):
            for tokens, local in requests:
                SPEND.get().note(messages, prompt_tokens=tokens, completion_tokens=0,
                                 text="", local=local)
            return "{}"
    return Reporting()


@pytest.mark.parametrize("count, counted, beside", [(False, 300, 5000), (True, 5300, 0)])
async def test_a_local_model_is_counted_only_if_asked(cfg, seeded_vault, count, counted, beside):
    rig = make_mind(cfg.model_copy(update={"mind_count_local_tokens": count}), seeded_vault,
                    utility=reports((5000, True), (300, False)))
    await rig.mind._utility(ASKED)
    ledger = rig.mind.budget.snapshot()
    assert ledger["spent_tokens"] == counted and ledger.get("local_tokens", 0) == beside
    assert ledger["calls"] == 2


async def test_a_character_on_this_machine_never_runs_out(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault,
                    utility=reports((cfg.mind_daily_tokens * 3, True)))
    for _ in range(2):                          # the second would be refused
        await rig.mind._utility(ASKED)
    assert rig.mind.budget.pressure() == 0.0 and not rig.mind.budget.spent()
    assert rig.mind.budget.reset()["spent_tokens"] == 0
    assert "local_tokens" not in rig.mind.budget.snapshot()


@pytest.mark.parametrize("model, local", [
    ("lm_studio/qwen", True), ("ollama/qwen", True),
    ("some/model", False), ("openai_compatible/qwen", False), ("openai/gpt", False)])
async def test_the_provider_says_which_it_was(monkeypatch, model, local):
    async def fake(**_call):
        return answer("ok", completion=1)
    monkeypatch.setattr("litellm.acompletion", fake)
    billed: list[int] = []
    free: list[int] = []
    with spending(billed.append, free.append):
        await LiteLLMUtilityModel(model).complete(ASKED)
    assert (free, billed) == (([1001], []) if local else ([], [1001]))


async def test_a_call_given_up_half_way_is_debited(monkeypatch, cfg, seeded_vault):
    asked = asyncio.Event()

    async def never(**_call):
        asked.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("litellm.acompletion", never)
    rig = make_mind(cfg, seeded_vault, utility=LiteLLMUtilityModel("some/model"))
    call = asyncio.create_task(rig.mind._utility(ASKED))
    await asked.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert rig.mind.budget.snapshot()["spent_tokens"] == 100


async def test_a_composed_line_is_debited_for_its_whole_prompt(
        monkeypatch, cfg, seeded_vault):
    """It used to cost its cue and its words: not her card, her memory of you
    or anything else the model was sent."""
    async def fake(**_call):
        async def stream():
            yield SimpleNamespace(usage=None, choices=[SimpleNamespace(
                delta=SimpleNamespace(content="Hello."), finish_reason="stop")])
            yield SimpleNamespace(choices=[], usage=SimpleNamespace(
                prompt_tokens=5000, completion_tokens=3,
                completion_tokens_details=None))
        return stream()

    monkeypatch.setattr("litellm.acompletion", fake)
    rig = make_mind(cfg, seeded_vault, chat=LiteLLMChatModel("some/model"))
    assert await rig.mind._compose("((say hello))") == "Hello."
    assert rig.mind.budget.snapshot()["spent_tokens"] == 5003


async def test_a_conversation_is_nobody_s_day(monkeypatch, cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    brain = rig.mind.brain
    sid = brain.state.sessions.create()
    spend_the_day(rig)
    before = rig.mind.budget.snapshot()
    assert "".join([t async for t in brain.stream_reply(sid, "hello")])
    assert rig.mind.budget.snapshot() == before


async def test_utility_complete_tolerates_empty_choices(monkeypatch):
    """A provider response with `choices=[]` must return empty text, not IndexError."""
    from yurios.app.providers.openrouter import LiteLLMUtilityModel

    async def fake(**_call):
        return SimpleNamespace(
            choices=[],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=0,
                                  total_tokens=10, completion_tokens_details=None))

    monkeypatch.setattr("litellm.acompletion", fake)
    model = LiteLLMUtilityModel("some/model")
    text, meta = await model._complete({"model": "some/model",
                                        "messages": [{"role": "user", "content": "hi"}]})
    assert text == ""
    assert meta["prompt_tokens"] == 10


async def test_budget_tracks_recent_hits_across_midnight_and_publishes_event(
        cfg, seeded_vault):
    """Hitting MIND_DAILY_TOKENS records the date across midnight rollovers and
    publishes a `budget_spent` EventHub notice once per crossing (§17.3)."""
    rig = make_mind(cfg.model_copy(update={"mind_daily_tokens": 100}), seeded_vault)
    events: list[dict] = []
    q = rig.mind.hub.subscribe()

    rig.mind.budget.debit_tokens(60)
    assert rig.mind.budget.snapshot()["spent"] is False
    assert rig.mind.budget.snapshot()["recent_hits"] == 0
    rig.mind.budget.debit_tokens(50)              # crosses 100
    rig.mind.budget.debit_tokens(20)              # already spent: no duplicate event
    while not q.empty():
        events.append(q.get_nowait())
    spent_events = [e for e in events if e.get("type") == "budget_spent"]
    assert len(spent_events) == 1
    assert spent_events[0]["recent_hits"] == 1

    # Roll to next day: spent resets to 0, but yesterday's hit stays in `hits`.
    rig.clock.advance(86400)
    snap = rig.mind.budget.snapshot()
    assert snap["spent_tokens"] == 0 and snap["recent_hits"] == 1
    rig.mind.budget.debit_tokens(120)
    assert rig.mind.budget.snapshot()["recent_hits"] == 2
    rig.mind.hub.unsubscribe(q)
