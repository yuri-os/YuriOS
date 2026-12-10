"""She thinks before replying, except when her reply will be heard (SPEC §2.4).

`CHAT_THINKING` is on by default. Voice starts muted, so a fresh install
thinks. A room with her voice unmuted says so on the voice socket, and every
reply made there asks the model for no think pass: a reasoning model thinking
first on the voice path delays the first word, or empties the spoken reply.
Until 11 Dec 2026 the default was a flat `false` and nothing followed mute.
"""
from __future__ import annotations

import asyncio
import types

import pytest

from yurios.app.config import Config as BrainConfig
from yurios.app.providers import gguf, openrouter
from yurios.desktop.brain import spoken_params
from yurios.desktop.voice.backends.fakes import FakeBrain, _wordish
from yurios.kernel import correlate
from yurios.world.config import Config as WorldConfig

from .conftest import collect, make_toolbrain


def test_a_fresh_install_thinks():
    assert WorldConfig(_env_file=None).chat_thinking is True
    assert BrainConfig(_env_file=None).chat_thinking is True


def test_only_a_spoken_turn_asks_for_no_think_pass():
    assert spoken_params() == {}
    with correlate.scope(kind=correlate.CHAT_TURN, channel="voice"):
        assert spoken_params() == {}                          # a muted voice room
    with correlate.scope(kind=correlate.CHAT_TURN, channel="voice", spoken=True):
        assert spoken_params() == {"thinking": False}


class RecordingChat:
    def __init__(self):
        self.params: list[dict] = []

    async def stream(self, messages, **params):
        self.params.append(params)
        yield "Hello."


async def test_the_brain_passes_it_to_the_model(cfg, guard, timers, controller):
    chat = RecordingChat()
    tb = make_toolbrain(cfg, guard, timers, controller, chat)
    messages = [{"role": "user", "content": "hi"}]
    await collect(tb._stream_with_tools(messages, [], []))
    with tb.turn_context(channel="voice", spoken=True):
        await collect(tb._stream_with_tools(messages, [], []))
    assert "thinking" not in chat.params[0]
    assert chat.params[1]["thinking"] is False


async def test_a_hosted_model_drops_its_think_pass_for_that_call_only(monkeypatch):
    sent: list[dict] = []

    async def acompletion(**kwargs):
        sent.append(kwargs)

        async def chunks():
            if False:
                yield None
        return chunks()

    monkeypatch.setattr(openrouter.litellm, "acompletion", acompletion)
    model = openrouter.LiteLLMChatModel("openai/gpt-oss-20b", thinking=True,
                                        reasoning_effort="high")
    [_ async for _ in model.stream([{"role": "user", "content": "hi"}])]
    [_ async for _ in model.stream([{"role": "user", "content": "hi"}], thinking=False)]
    assert sent[0]["extra_body"] == {"reasoning_effort": "high"}
    assert sent[1]["extra_body"] != {"reasoning_effort": "high"}
    assert model.thinking is True                              # the setting is untouched


async def test_a_gguf_model_drops_its_think_pass_for_that_call_only(monkeypatch):
    seen: list[list[dict]] = []

    class Llama:
        def create_chat_completion(self, *, stream, **kwargs):
            seen.append(kwargs["messages"])
            return iter([{"choices": [{"delta": {"content": "Hi."}, "finish_reason": "stop"}]}])

    import threading
    loaded = types.SimpleNamespace(lock=threading.Lock(), llama=Llama(), closed=False)
    monkeypatch.setattr(gguf, "get_model", lambda *args: loaded)
    cfg = BrainConfig(_env_file=None, chat_model="gguf/o/m-GGUF", chat_thinking=True)
    chat = gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8)
    messages = [{"role": "system", "content": "You are her."}, {"role": "user", "content": "hi"}]
    [_ async for _ in chat.stream(messages)]
    [_ async for _ in chat.stream(messages, thinking=False)]
    assert not seen[0][0]["content"].endswith("/no_think")
    assert seen[1][0]["content"].endswith("/no_think")


# ---- the room says whether she will be heard ---------------------------------

pytest.importorskip("fastapi")
from starlette.testclient import TestClient                    # noqa: E402

from yurios.world.main import create_app                       # noqa: E402


class HearingBrain(FakeBrain):
    """Records, per reply, whether the turn it ran in was marked spoken."""

    def __init__(self):
        super().__init__()
        self.spoken: list[bool] = []

    def turn_context(self, *, channel, client_id=None, session_id=None,
                     proactive=False, spoken=False):
        return correlate.scope(kind=correlate.CHAT_TURN, channel=channel,
                               client_id=client_id, session_id=session_id,
                               proactive=proactive, spoken=spoken)

    async def stream_reply(self, session_id: str, text: str,
                           image: str | None = None,
                           speaker: dict | None = None):
        self.spoken.append(spoken_params() == {"thinking": False})
        for tok in _wordish("Okay."):
            yield tok
            await asyncio.sleep(0)


@pytest.fixture
def rig(cfg, controller):
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    brain = HearingBrain()
    app = create_app(cfg, brain=brain, controller=controller)
    with TestClient(app) as client:
        yield client, brain


def _turn(ws, text):
    ws.send_json({"type": "text", "text": text, "client_id": text})
    for _ in range(80):
        if ws.receive_json()["type"] in ("done", "error", "cancelled"):
            return


def _open(ws, **hello):
    ws.send_json({"type": "hello", **hello})
    while ws.receive_json()["type"] != "session":
        pass


def test_a_muted_room_thinks_and_an_unmuted_one_does_not(rig):
    client, brain = rig
    with client.websocket_connect("/ws/voice") as ws:
        _open(ws, muted=True)                  # muted, mic on: the socket is open
        _turn(ws, "first")
        ws.send_json({"type": "mute", "muted": False})
        _turn(ws, "second")
        ws.send_json({"type": "mute", "muted": True})
        _turn(ws, "third")
    assert brain.spoken == [False, True, False]


def test_a_client_that_never_says_is_heard(rig):
    """Every client before this frame existed held the socket only to talk."""
    client, brain = rig
    with client.websocket_connect("/ws/voice") as ws:
        _open(ws)
        _turn(ws, "hello there")
    assert brain.spoken == [True]
