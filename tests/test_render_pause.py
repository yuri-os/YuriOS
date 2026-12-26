"""A picture stands aside while she answers somebody (SPEC §7.6a).

25 Dec, live, on a 16 GB Mac: a line sent while a picture was rendering was
answered 324 to 358 seconds later. The render had her model's memory and kept
it to the end."""
from __future__ import annotations

import asyncio
import threading
import types

import pytest

from yurios.app.providers import gguf
from yurios.forge.types import ImageResult
from yurios.world import vram
from yurios.world.selfies import SelfieLab
from yurios.world.vram import LLMParker, ParkGate


class SteppingCamera:
    """A render of `steps`, each let go by the test."""
    name, can_pause, on_step = "stepping", True, None
    RESIDENT_FREE_GIB = 11.0

    def __init__(self, log, steps=4):
        self.log, self.steps, self.go = log, steps, threading.Semaphore(0)

    def set_down(self):
        self.log.append("set down")

    def pick_up(self):
        self.log.append("pick up")

    def _teardown(self):
        self.log.append("teardown")

    def render(self):
        for step in range(self.steps):
            assert self.go.acquire(timeout=5)
            self.log.append(step)
            self.on_step()
        return ImageResult.new(b"\x89PNG", "stepping")


@pytest.fixture
def studio(cfg, clock, tmp_path, monkeypatch):
    log: list = []
    monkeypatch.setattr(vram, "PAUSE_SETTLE_S", 0.05)
    monkeypatch.setattr(ParkGate.lull, "__defaults__", (0.05,))
    monkeypatch.setattr(gguf, "resident_count", lambda: 1)
    monkeypatch.setattr(gguf, "park", lambda **_: log.append("model out") or ["her"])
    monkeypatch.setattr(gguf, "unpark", lambda handles: log.append("model back"))

    def build(budget=11.8, free=None, steps=4):
        camera = SteppingCamera(log, steps)
        gate = ParkGate()
        gate.bind(asyncio.get_running_loop())
        parker = LLMParker(cfg.model_copy(update={"selfie_llm_park": True,
                                                  "chat_model": "gguf/x/y",
                                                  "utility_model": "gguf/x/y"}),
                           free_probe=lambda: free, shared_budget=lambda: budget,
                           resident_free_gib=11.0, gate=gate, neighbours=dict)
        monkeypatch.setattr(parker, "_await_free", lambda before: True)
        posts: list = []

        async def speak(cue):
            return True

        lab = SelfieLab(types.SimpleNamespace(backend=camera, out_dir=tmp_path,
                                              _write_provenance=lambda *a: None),
                        clock=clock, post=lambda *a, **kw: posts.append(kw), speak=speak,
                        parker=parker, quiet=gate.wait_idle)
        monkeypatch.setattr(lab, "_compose", lambda kind, kw: camera.render())
        return types.SimpleNamespace(lab=lab, camera=camera, gate=gate, log=log, posts=posts)
    return build


async def until(ready):
    async with asyncio.timeout(5):
        while not ready():
            await asyncio.sleep(0.002)


async def say(s):
    """A person's turn, as `camera_done` and `turn_started` take it to the door."""
    with s.gate.asking():
        await s.gate.wait()
    s.gate.enter(turn=True)
    s.log.append("reply")
    await asyncio.sleep(0.01)
    s.gate.leave()


async def test_she_answers_between_two_steps_and_the_picture_still_lands(studio):
    s = studio()
    s.lab.start({"id": "a", "status": "started"})
    s.camera.go.release()
    await until(lambda: 0 in s.log)
    turn = asyncio.create_task(say(s))
    await until(lambda: s.gate.wanted)
    s.camera.go.release()                       # the step under way ends…
    await asyncio.wait_for(turn, 5)             # …and she answers, three steps early
    # a second line soon after is part of the same pause: nothing is reloaded for it
    await say(s)
    s.camera.go.release(2)
    await until(lambda: s.posts)
    assert s.log == ["model out", 0, 1, "set down", "model back", "reply", "reply",
                     "model out", "pick up", 2, 3, "teardown", "model back"]
    assert s.posts[0]["image_url"].endswith("-a.png")
    assert s.gate.is_open and s.camera.on_step is None


async def test_the_quiet_is_counted_from_the_end_of_her_reply():
    """Counted from its start, a long reply used it all up: the render went on as
    she finished, and the next line had to pause it again."""
    gate = ParkGate()
    gate.enter(turn=True)
    lull = asyncio.create_task(gate.lull(0.05))
    await asyncio.sleep(0.1)                    # longer than the quiet asked for
    ended = asyncio.get_running_loop().time()
    gate.leave()
    await asyncio.wait_for(lull, 5)
    assert asyncio.get_running_loop().time() - ended >= 0.045


async def test_background_work_at_the_door_pauses_nothing(studio):
    s = studio()
    s.lab.start({"id": "a", "status": "started"})
    await until(lambda: not s.gate.is_open)
    dream = asyncio.create_task(s.gate.wait(timeout_s=5))
    s.camera.go.release(4)
    assert await asyncio.wait_for(dream, 5)
    assert "set down" not in s.log


async def test_a_card_of_its_own_finishes_the_render(studio):
    """Fifteen seconds of render is less than two models changing places."""
    s = studio(free=2.0)
    assert not s.lab.can_pause()
    s.lab.start({"id": "a", "status": "started"})
    await until(lambda: not s.gate.is_open)
    turn = asyncio.create_task(say(s))
    await until(lambda: s.gate.wanted)
    s.camera.go.release(4)
    await asyncio.wait_for(turn, 5)
    assert "set down" not in s.log and s.log.index(3) < s.log.index("reply")


@pytest.mark.parametrize("paused", [False, True])
async def test_a_cancelled_render_stops_at_its_step(studio, paused):
    s = studio()
    s.lab.start({"id": "a", "status": "started"})
    s.camera.go.release()
    await until(lambda: 0 in s.log)
    if paused:
        s.gate._asking += 1                     # somebody who never goes through
        s.camera.go.release()
        await until(lambda: s.lab._pause is not None)
        await asyncio.wait_for(s.lab.cancel(["a"]), 5)
    else:
        stop = asyncio.create_task(s.lab.cancel(["a"]))
        await until(lambda: s.lab._stopping)
        s.camera.go.release()
        await asyncio.wait_for(stop, 5)
    assert 2 not in s.log and s.posts == []
    assert s.log[-1 if not paused else -2:].count("teardown") or "teardown" in s.log
    assert s.log.count("model back") == s.log.count("model out")
    assert s.gate.is_open


def test_the_weights_go_and_come_back_as_they_were(monkeypatch):
    torch = pytest.importorskip("torch")
    from yurios.forge.backends.diffusers import DiffusersBackend

    def pipeline():
        torch.manual_seed(7)
        parts = {"unet": torch.nn.Linear(8, 8), "vae": torch.nn.Conv2d(3, 3, 3),
                 "scheduler": object(), "feature_extractor": None}
        return types.SimpleNamespace(components=parts, **parts)

    camera = DiffusersBackend(model_path="x.safetensors")
    camera._pipe = pipeline()
    loaded_sources = []

    def read_fresh(dtype):
        src = pipeline()
        loaded_sources.append(src)
        return src

    monkeypatch.setattr(camera, "_read_checkpoint", read_fresh)
    unet, x = camera._pipe.unet, torch.ones(1, 8)
    before = unet(x)
    camera.set_down()
    assert sum(p.numel() for p in unet.parameters()) == 0
    camera.pick_up()
    assert torch.equal(unet(x), before), "the same module, mid-render, as it was"
    assert sum(p.numel() for p in loaded_sources[0].unet.parameters()) == 0, (
        "source checkpoint weights must be freed as they transfer")


def test_a_step_is_over_before_anybody_is_asked(monkeypatch):
    """Metal queues a step and returns: all thirty were asked about in a second,
    before a person could have written, and the render then ran on alone."""
    torch = pytest.importorskip("torch")
    from yurios.forge.backends.diffusers import DiffusersBackend
    log = []
    monkeypatch.setattr(torch.mps, "synchronize", lambda: log.append("done"))
    camera = DiffusersBackend(model_path="x.safetensors")
    camera._accel, camera.on_step = "mps", lambda: log.append("asked")
    assert camera._step_done(None, 0, 0, {}) == {}
    assert log == ["done", "asked"]


def test_a_mac_decodes_in_tiles_that_fit(monkeypatch, tmp_path):
    """25 Dec, live: a finished picture died in its last decode, 19.7 GiB of a
    20.1 GiB limit on a 16 GB Mac. Another card keeps the library's own tiles."""
    torch = pytest.importorskip("torch")
    pytest.importorskip("diffusers")
    from yurios.forge.backends.diffusers import DiffusersBackend
    monkeypatch.setattr("diffusers.DPMSolverMultistepScheduler.from_config",
                        lambda *a, **kw: object())
    for mps, tile in ((True, 256), (False, 1024)):
        monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
        monkeypatch.setattr(DiffusersBackend, "_has_mps", staticmethod(lambda t, on=mps: on))
        (tmp_path / "x.safetensors").write_bytes(b"")
        camera = DiffusersBackend(model_path=str(tmp_path / "x.safetensors"))
        vae = types.SimpleNamespace(tile_sample_min_size=1024, tile_latent_min_size=128,
                                    enable_slicing=lambda: None, enable_tiling=lambda: None)
        pipe = types.SimpleNamespace(vae=vae, scheduler=types.SimpleNamespace(config={}))
        pipe.to = lambda device, pipe=pipe: pipe
        monkeypatch.setattr(camera, "_read_checkpoint", lambda dtype, pipe=pipe: pipe)
        camera._load()
        assert (vae.tile_sample_min_size, vae.tile_latent_min_size) == (tile, tile // 8)


def test_a_load_that_slipped_the_door_waits_as_long_as_the_render(monkeypatch):
    monkeypatch.setattr(gguf, "_park_patience", 0.0)
    monkeypatch.setattr(gguf, "_parked", False)
    handles = gguf.park(patience_s=1800.0)
    try:
        assert gguf._park_patience == 1800.0
    finally:
        gguf.unpark(handles)
