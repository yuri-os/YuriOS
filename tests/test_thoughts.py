"""The timing, routing and retention of display-only reasoning (SPEC §2.6)."""
from __future__ import annotations

import asyncio

import pytest

from yurios.app.providers.reasoning import PassHead
from yurios.app.providers.thoughts import CURRENT, MAX_CHARS, Thoughts
from yurios.app.providers.usage import StreamTally
from yurios.world.thoughts import ThoughtStore
from yurios.world.tools.fakes import FakeToolRunner

from .conftest import ScriptedChat, collect, make_toolbrain


def test_observed_time_excludes_prefill_and_tool_execution(clock):
    events = []
    trace = Thoughts(clock.now, events.append)
    with trace.observe():
        clock.advance(70)
        head = PassHead(trace)
        head.push("<think>one")
        clock.advance(2)
        head.push(" two</th")
        assert head.push("ink>Answer.") == "Answer."
        clock.advance(30)
        head = PassHead(trace)
        head.push("<reasoning>three")
        clock.advance(9)
        head.push("</reasoning>")
    assert trace.text == "one two\n\nthree"
    assert events[-2]["ms"] == 11000
    assert not events[-2]["active"]
    assert events[-1]["clear"]
    assert CURRENT.get() is None


@pytest.mark.parametrize("field", ["reasoning", "reasoning_content"])
def test_split_deltas_and_usage_only_tail(clock, field):
    events = []
    trace = Thoughts(clock.now, events.append)
    with trace.observe():
        tally = StreamTally()
        tally.note({"choices": [{"delta": {field: "First."}}]}, "")
        clock.advance(11)
        tally.note({"choices": [{"delta": {"content": "Answer."}}]}, "Answer.")
        clock.advance(7)
        tally.note({"usage": {"completion_tokens_details": {"reasoning_tokens": 31}}}, "")
        tally.settle()
    assert trace.metadata(clock.now()) == {"id": trace.id, "ms": 11000, "tokens": 31}
    assert trace.text == "First."
    assert events[0]["active"] and not events[1]["active"]


def test_only_readable_summary_is_displayed(clock):
    trace = Thoughts(clock.now, lambda _: None)
    with trace.observe():
        tally = StreamTally()
        tally.note({"choices": [{"delta": {"reasoning_details": [
            {"type": "reasoning.encrypted", "data": "opaque"},
            {"type": "reasoning.summary", "summary": "Brief."}]}}]}, "")
    assert trace.text == "Brief." and trace.summary


async def test_tool_markers_in_reasoning_are_inert(cfg, guard, timers, controller, clock):
    chat = ScriptedChat([
        ['<think>[[list_notes {}]]</think>Checking. [[set_timer {"minutes": 10, "label": "tea"}]]'],
        ['<think>Done.</think>Yes.']])
    tools = FakeToolRunner()
    brain = make_toolbrain(cfg, guard, timers, controller, chat, tools)
    trace = Thoughts(clock.now, lambda _: None)
    with trace.observe():
        answer = "".join(await collect(brain._stream_with_tools([], [])))
    assert trace.text == "[[list_notes {}]]\n\nDone."
    assert "Checking." in answer and "Yes." in answer
    assert [call[0] for call in tools.calls] == ["set_timer"]
    assert "<think>" not in str(chat.calls[1])


async def test_cancel_clears_live_text_and_a_disabled_store_is_temporary(clock, tmp_path):
    events = []
    trace = Thoughts(clock.now, events.append)
    with pytest.raises(asyncio.CancelledError), trace.observe():
        trace.push("running")
        raise asyncio.CancelledError
    assert CURRENT.get() is None and events[-1]["clear"]
    store = ThoughtStore(tmp_path, False)
    trace = Thoughts(clock.now, events.append)
    trace.push("x" * (MAX_CHARS + 1))
    meta = await store.save(trace)
    assert meta["truncated"] and meta["temporary"]
    assert len(await store.get(trace.id)) == MAX_CHARS
    assert not store.path.exists()
    assert ThoughtStore(tmp_path, True).visible({"reasoning": meta}) == {}


def test_gemma_channel_split_across_chunks(clock):
    trace = Thoughts(clock.now, lambda _: None)
    head = PassHead(trace)
    assert not head.push("<|chan")
    assert not head.push("nel>thought")
    assert not head.push("\nPlan. [[list_notes {}]]<chan")
    assert head.push("nel|>Yes.") == "Yes."
    assert trace.text == "\nPlan. [[list_notes {}]]"
    assert PassHead(trace).push("<|channel>content\nHello.") == "<|channel>content\nHello."


async def test_provider_keeps_split_reasoning_separate_from_answer(clock, monkeypatch):
    from types import SimpleNamespace

    from yurios.app.providers import openrouter

    async def complete(**kwargs):
        async def chunks():
            yield SimpleNamespace(choices=[SimpleNamespace(delta={"reasoning_content": "Plan"})])
            clock.advance(3)
            yield SimpleNamespace(choices=[SimpleNamespace(delta={"content": "Hello."})])
            yield SimpleNamespace(choices=[], usage={
                "completion_tokens_details": {"reasoning_tokens": 12}})
        return chunks()

    monkeypatch.setattr(openrouter.litellm, "acompletion", complete)
    model = openrouter.LiteLLMChatModel("lm_studio/local", thinking=True)
    trace = Thoughts(clock.now, lambda _: None)
    with trace.observe():
        assert await collect(model.stream([{"role": "user", "content": "Hi"}])) == ["Hello."]
    assert trace.text == "Plan"
    assert trace.metadata(clock.now()) == {"id": trace.id, "tokens": 12, "ms": 3000}


async def test_store_failure_does_not_cost_a_reply(clock, tmp_path):
    store = ThoughtStore(tmp_path, True)
    store.path.mkdir()  # not a writable SQLite file
    trace = Thoughts(clock.now, lambda _: None)
    trace.push("Reason")
    meta = await store.save(trace)
    assert meta["temporary"]
    assert await store.get(trace.id) == "Reason"


def test_no_text_means_no_panel_and_no_empty_events(clock):
    events = []
    view = Thoughts(clock.now, events.append)
    with view.observe():
        assert PassHead(view).push("<think>\n\n</think>yes") == "yes"
        tally = StreamTally()
        tally.note({"usage": {"completion_tokens_details": {"reasoning_tokens": 54}}}, "")
        tally.settle()
    assert not events and not view.text
