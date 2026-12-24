"""A turn that arrives during a lent render waits, and the room says why (SPEC §7.6a).

On a Mac a render has her model for minutes. The dots would claim she is
writing for all of them."""
from __future__ import annotations

import asyncio
import types

import pytest

pytest.importorskip("fastapi")

from yurios.desktop.voice.backends.fakes import FakeBrain    # noqa: E402
from yurios.world.main import create_app                     # noqa: E402


def room(cfg):
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False,
                                 "chat_model": ""})
    return create_app(cfg, brain=FakeBrain()).state.rt


@pytest.mark.parametrize("ids, label", [
    (["p1"], "taking a photo"), ([], "waiting for the camera")])
async def test_a_line_sent_during_a_render_waits_and_says_why(cfg, ids, label):
    rt = room(cfg)
    rt.selfies = types.SimpleNamespace(active_ids=lambda client_id=None: ids,
                                       can_pause=lambda: True)
    rt.park_gate.bind(asyncio.get_running_loop())
    rt.park_gate.close("render", patience_s=60.0)
    turn = asyncio.create_task(rt.turns.run("hello", channel="web"))
    async with asyncio.timeout(5):
        while not rt.hub.sticky.get("busy", {}).get("on"):
            await asyncio.sleep(0.005)
    assert rt.hub.sticky["busy"]["label"] == label
    assert ("answer you first" in rt.hub.sticky["busy"]["detail"]) is bool(ids)
    assert rt.park_gate.wanted, "what a render that can pause looks for"
    assert rt._turns_in_flight == 0, "the park waits on this: it must not count yet"
    assert not turn.done()

    rt.park_gate.open("render")
    out = await asyncio.wait_for(turn, 5)
    assert out["message"]["text"]
    assert rt.hub.sticky["busy"]["on"] is False


async def test_an_open_gate_says_nothing(cfg):
    rt = room(cfg)
    await rt.camera_done()
    assert "busy" not in rt.hub.sticky
