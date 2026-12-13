"""A turn that arrives while her model is still loading waits, in view (SPEC §2.4).

On 14 Dec 2026 a restart onto a new quant spent ten minutes on its one-time
check that the file loads, and every line sent in them came back as
`turn failed: her model isn't ready yet` — a red error in a room that had
nothing wrong with it. These pin the door that replaced it: the turn waits for
the fetch, the room reads "waking up" with how far the load has got, and she
answers the moment it is done. A fetch that failed is not waited on.

The brain here is the scripted fake with one change: it asks the provider's
own gate before its first token, exactly as `GGUFChatModel` does through
`get_model`. So a turn that reached the brain mid-load fails here the way it
failed in the room."""
from __future__ import annotations

import asyncio
import time

import pytest

pytest.importorskip("fastapi")

from yurios.app.providers import gguf                        # noqa: E402
from yurios.desktop.voice.backends.fakes import FakeBrain    # noqa: E402
from yurios.world.main import Runtime, create_app            # noqa: E402

MODEL = "gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0"
FILE = "YuriCore-9B-Q8_0.gguf"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(gguf, "_fetches", {})


class GatedBrain(FakeBrain):
    """The fake, behind the door a GGUF provider has (`gguf.get_model`)."""

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg

    async def stream_reply(self, session_id, text, image=None, speaker=None):
        gguf.gate(self.cfg.chat_model, self.cfg)
        async for tok in super().stream_reply(session_id, text, image, speaker=speaker):
            yield tok

    async def stream_greeting(self, session_id):
        gguf.gate(self.cfg.chat_model, self.cfg)
        async for tok in super().stream_greeting(session_id):
            yield tok


def room(cfg, tmp_path):
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False,
                                 "chat_model": MODEL,
                                 "gguf_cache_dir": str(tmp_path / "hub")})
    return create_app(cfg, brain=GatedBrain(cfg)).state.rt


def loading(rt, state=gguf.CHECKING) -> gguf.Fetch:
    """Her model's fetch, part way: registered where `gate` and the runtime look."""
    key = gguf._fetch_key(MODEL, rt.cfg)
    fetch = gguf.Fetch(MODEL, key[0], key[1])
    fetch.filename = FILE
    fetch.first_load = True
    fetch.state = state
    gguf._fetches[key] = fetch
    return fetch


async def until(check, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.005)


def busy_of(rt) -> dict:
    return rt.hub.sticky.get("busy", {})


async def test_a_line_sent_while_she_wakes_waits_for_her_and_is_answered(cfg, tmp_path):
    rt = room(cfg, tmp_path)
    fetch = loading(rt)
    q = rt.hub.subscribe()

    turn = asyncio.create_task(rt.turns.run("hello", channel="web"))
    await until(lambda: busy_of(rt).get("on"))
    # the room says what she is doing and how far it has got — not an error
    assert busy_of(rt) == {"type": "busy", "on": True, "label": "waking up",
                           "detail": f"{FILE} downloaded — checking it loads "
                                     "(first time only, can take minutes)…"}
    await asyncio.sleep(0.05)
    assert not turn.done(), "a turn must wait for her model, not fail on it"

    fetch.move(gguf.READY)
    out = await asyncio.wait_for(turn, 5)
    assert out["message"] and out["message"]["text"]

    events = []
    while not q.empty():
        events.append(q.get_nowait())
    kinds = [e["type"] for e in events]
    labels = [(e["on"], e["label"]) for e in events if e["type"] == "busy"]
    assert labels[0] == (True, "waking up")
    # the wait is over before she says a word: her reply follows the all-clear
    first_off = next(i for i, e in enumerate(events)
                     if e["type"] == "busy" and not e["on"])
    assert first_off < kinds.index("message", kinds.index("message") + 1)
    assert "draft_cancel" not in kinds
    assert fetch._listeners == [], "a waiter takes its listener with it"


async def test_a_download_repaints_how_far_it_has_got(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(Runtime, "MODEL_WAIT_REPAINT_S", 0.01)
    rt = room(cfg, tmp_path)
    fetch = loading(rt, gguf.DOWNLOADING)
    fetch.total_bytes = 1000

    turn = asyncio.create_task(rt.turns.run("hello", channel="web"))
    fetch.progress(250)
    await until(lambda: "(25%)" in busy_of(rt).get("detail", ""))
    fetch.progress(750)
    await until(lambda: "(75%)" in busy_of(rt).get("detail", ""))

    fetch.move(gguf.CHECKING)              # a step: shown at once, no repaint tick
    await until(lambda: "checking it loads" in busy_of(rt).get("detail", ""))
    fetch.move(gguf.READY)
    await asyncio.wait_for(turn, 5)


async def test_a_load_that_fails_ends_the_wait_with_its_reason(cfg, tmp_path):
    rt = room(cfg, tmp_path)
    fetch = loading(rt)

    turn = asyncio.create_task(rt.turns.run("hello", channel="web"))
    await until(lambda: busy_of(rt).get("on"))
    fetch.retryable = False
    fetch.move(gguf.FAILED, error="unknown model architecture: 'qwen35'")

    with pytest.raises(gguf.ModelNotReady, match="unknown model architecture"):
        await asyncio.wait_for(turn, 5)
    assert busy_of(rt)["on"] is False
    assert fetch._listeners == []


async def test_a_failed_fetch_is_not_waited_on(cfg, tmp_path):
    """Waiting is honest only while there is something on its way."""
    rt = room(cfg, tmp_path)
    fetch = loading(rt, gguf.FAILED)
    fetch.retryable, fetch.error = False, "no such tensor"

    with pytest.raises(gguf.ModelNotReady, match="no such tensor"):
        await asyncio.wait_for(rt.turns.run("hello", channel="web"), 5)
    assert "busy" not in rt.hub.sticky or busy_of(rt)["label"] != "waking up"


async def test_a_rested_download_is_tried_again_and_waited_on(cfg, tmp_path, monkeypatch):
    """A broken download is started again by the next caller after its rest.
    A turn that is that caller waits on the retry; it is not the one told
    "not yet" by the gate that started it."""
    monkeypatch.setattr(gguf, "_run_fetch", lambda fetch, model, cfg, warm: None)
    rt = room(cfg, tmp_path)
    broke = loading(rt, gguf.FAILED)
    broke.error = "no network"
    broke.finished = time.monotonic() - 2 * gguf._RETRY_SECONDS

    turn = asyncio.create_task(rt.turns.run("hello", channel="web"))
    await until(lambda: busy_of(rt).get("on"))
    again = gguf.fetch_for(MODEL, rt.cfg)
    assert again is not broke and again.active
    assert busy_of(rt)["detail"].startswith("asking Hugging Face")
    again.move(gguf.READY)
    out = await asyncio.wait_for(turn, 5)
    assert out["message"] and out["message"]["text"]


async def test_stop_while_she_wakes_takes_the_wait_down(cfg, tmp_path):
    rt = room(cfg, tmp_path)
    fetch = loading(rt)

    turn = asyncio.create_task(rt.turns.run("hello", channel="web"))
    await until(lambda: busy_of(rt).get("on"))
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert busy_of(rt) == {"type": "busy", "on": False, "label": ""}
    assert fetch._listeners == []
    assert rt.transcript[-1]["role"] == "user", "your line stays, unanswered"


async def test_her_greeting_waits_for_her_too(cfg, tmp_path):
    rt = room(cfg, tmp_path)
    fetch = loading(rt)

    hello = asyncio.create_task(rt.turns.greet(channel="web"))
    await until(lambda: busy_of(rt).get("on"))
    assert busy_of(rt)["label"] == "waking up"
    fetch.move(gguf.READY)
    out = await asyncio.wait_for(hello, 5)
    assert out["message"] and "there you are" in out["message"]["text"]


async def test_nothing_to_wait_for_says_nothing(cfg, tmp_path):
    """A model already loaded — or one with a server of its own — is no wait."""
    rt = room(cfg, tmp_path)
    loading(rt, gguf.READY)
    q = rt.hub.subscribe()
    await rt.turns.run("hello", channel="web")
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert [e["label"] for e in events if e["type"] == "busy" and e["on"]] \
        == ["writing in her journal"]
