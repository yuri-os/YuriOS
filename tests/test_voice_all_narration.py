"""A voice reply that is only `*narration*` is silence to a listener, so she is
asked once to say it (SPEC §9.7, §10.5)."""
from __future__ import annotations

import pytest

from yurios.app.core.asked import read
from yurios.desktop.voice.emotion import EmotionParser
from yurios.kernel import correlate
from yurios.world.brain import ALOUD_CUE
from yurios.world.tools.fakes import FakeToolRunner

from .conftest import ScriptedChat, collect, make_toolbrain


async def _reply(cfg, guard, timers, controller, passes, *, text="hello", **origin):
    chat = ScriptedChat(passes)
    brain = make_toolbrain(cfg, guard, timers, controller, chat, runner=FakeToolRunner())
    raw: list[str] = []
    with correlate.scope(**{"kind": correlate.CHAT_TURN, "channel": "voice", **origin}):
        out = "".join(await collect(brain._stream_with_tools(
            [{"role": "user", "content": text}], raw, [], asks=read(text))))
    parser = EmotionParser()
    return (parser.push(out) + parser.finish()).strip(), "".join(raw), chat


@pytest.mark.parametrize("silent", [
    "[tender] *She looks up.*", "*She looks up", "[She goes very still, looking]",
    "[She goes very still, looking"])
async def test_narration_alone_is_asked_for_again_as_speech(
        cfg, guard, timers, controller, silent):
    heard, raw, chat = await _reply(
        cfg, guard, timers, controller, [[silent], ["[happy] Hello, you."]])
    assert heard == "Hello, you."
    assert len(chat.calls) == 2
    assert chat.calls[1][-1]["content"] == ALOUD_CUE
    assert chat.calls[1][-2] == {"role": "assistant", "content": silent}
    assert raw.startswith(silent) and raw.endswith("Hello, you.")


async def test_it_is_asked_only_once(cfg, guard, timers, controller):
    heard, _raw, chat = await _reply(
        cfg, guard, timers, controller, [["*nods*"], ["*smiles*"], ["never reached"]])
    assert heard == ""
    assert len(chat.calls) == 2


@pytest.mark.parametrize("passes, origin", [
    ([["*nods* Yes."]], {}),                          # some of it was said
    ([["*nods*"]], {"channel": "web"}),               # read, not heard
    ([["*nods*"]], {"proactive": True}),              # nobody is waiting on it
    ([[""]], {}),                                     # the model sent nothing
])
async def test_every_other_reply_is_left_alone(
        cfg, guard, timers, controller, passes, origin):
    _heard, _raw, chat = await _reply(cfg, guard, timers, controller, passes, **origin)
    assert len(chat.calls) == 1


async def test_a_hand_that_ran_is_the_reply(cfg, guard, timers, controller):
    heard, _raw, chat = await _reply(
        cfg, guard, timers, controller, [['[[set_timer {"minutes": 10}]]'], ["*nods*"]])
    assert heard == ""
    assert len(chat.calls) == 2


async def test_an_owed_call_that_never_came_still_gets_its_words(
        cfg, guard, timers, controller):
    heard, raw, chat = await _reply(
        cfg, guard, timers, controller, [["*nods*"], ["NONE"], ["Later, maybe."]],
        text="Take a selfie for me?")
    assert heard == "Later, maybe."
    assert "NONE" not in raw
    assert chat.calls[2][-1]["content"] == ALOUD_CUE
