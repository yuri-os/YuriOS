"""What the room is told about a picture on its way (SPEC §7.6b)."""
from __future__ import annotations

import asyncio
import json
import types

import pytest

from yurios.forge.backends.anima import AnimaBackend
from yurios.forge.backends.diffusers import DiffusersBackend
from yurios.forge.types import ImageResult
from yurios.kernel.clock import VirtualClock
from yurios.world.selfies import SelfieLab
from yurios.world.shot_progress import ShotProgress, typical_seconds


@pytest.fixture
def shot():
    clock, said = VirtualClock(), []
    return types.SimpleNamespace(clock=clock, said=said,
                                 it=ShotProgress(clock, said.append, id="a", noun="selfie"))


def test_the_time_left_comes_from_this_renders_own_steps(shot):
    shot.it.begin()
    shot.it.say("drawing", 0, 30, 0, 50)
    shot.clock.advance(20)                       # the first step carries the setup
    shot.it.say("drawing", 1, 30, 1, 50)
    assert "eta_s" not in shot.said[-1]          # one step is no pace, and no history
    shot.clock.advance(3)
    shot.it.say("drawing", 2, 30, 2, 50)
    assert shot.said[-1]["eta_s"] == 48 * 3
    assert (shot.said[-1]["step"], shot.said[-1]["steps"], shot.said[-1]["percent"]) == (2, 30, 4)
    shot.it.say("sharpening", 0, 10, 30, 50)     # until it has a pace of its own
    assert shot.said[-1]["eta_s"] == 20 * 3


def test_before_that_it_is_what_the_last_ones_took(shot):
    shot.it.typical = 90.0
    shot.it.say("waiting")
    assert shot.said[-1]["eta_s"] == 90
    shot.it.begin()
    shot.clock.advance(30)
    shot.it.say("loading")
    assert shot.said[-1]["eta_s"] == 60
    shot.clock.advance(100)
    shot.it.say("loading")                       # longer than ever: no claim
    assert "eta_s" not in shot.said[-1]


def test_standing_still_costs_neither_the_pace_nor_the_record(shot):
    shot.it.begin()
    shot.it.say("drawing", 1, 10, 1, 10)
    shot.clock.advance(2)
    shot.it.say("drawing", 2, 10, 2, 10)
    shot.it.pause()
    assert shot.said[-1]["phase"] == "paused" and "eta_s" not in shot.said[-1]
    assert shot.said[-1]["percent"] == 20
    shot.clock.advance(500)
    shot.it.resume()
    assert shot.said[-1]["phase"] == "drawing" and shot.said[-1]["eta_s"] == 16
    shot.clock.advance(2)
    shot.it.say("drawing", 3, 10, 3, 10)
    assert shot.said[-1]["eta_s"] == 14 and shot.it.seconds == 4


def test_nothing_is_said_after_the_end(shot):
    shot.it.end()
    shot.it.say("finishing")
    shot.it.end()
    assert shot.said == [None]


def test_typical_is_the_middle_of_this_cameras_recent_renders():
    camera = types.SimpleNamespace(name="diffusers", model_path="/m/a.safetensors")
    row = {"backend": "diffusers", "model": "a.safetensors"}
    ledger = [{**row, "seconds": 100}, {**row, "seconds": 900}, {**row, "seconds": 120}, row,
              {**row, "model": "b.safetensors", "seconds": 5}, {"backend": "mock", "seconds": 1}]
    assert typical_seconds(ledger, camera) == 120
    assert typical_seconds(ledger[3:], camera) is None


class Camera:
    name, model = "stepper", "m"
    progress = None


class Forge:
    def __init__(self, out_dir):
        self.out_dir, self.backend, self.meta = out_dir, Camera(), None

    def selfie(self, **kw):
        self.backend.progress("loading", 0, 0, 0, 0)
        self.backend.progress("drawing", 1, 2, 1, 2)
        return ImageResult.new(b"\x89PNG", "stepper")

    def _write_provenance(self, path, meta):
        self.meta = meta


async def _run(cfg, clock, contract):
    shown, posts = [], []

    async def speak(cue):
        return True

    forge = Forge(cfg.selfie_dir)
    lab = SelfieLab(forge, clock=clock, speak=speak,
                    post=lambda *a, **kw: posts.append((kw, list(shown))),
                    show=lambda shot_id, event: shown.append((shot_id, event)))
    lab.start(contract)
    await asyncio.gather(*lab._tasks)
    return forge, shown, posts


async def test_the_lab_passes_it_on_and_takes_it_down_before_the_picture(cfg, clock):
    forge, shown, posts = await _run(cfg, clock, {"id": "s1", "_client_id": "tab"})
    assert [e["phase"] for _, e in shown[:-1]] == ["drawing", "loading", "drawing"]
    assert shown[0][1]["client_id"] == "tab" and shown[0][1]["noun"] == "selfie"
    assert shown[-1] == ("s1", None) and posts[0][1][-1] == ("s1", None)
    assert forge.backend.progress is None and "seconds" in forge.meta


async def test_a_picture_for_the_vault_is_not_announced_in_the_chat(cfg, clock):
    _, shown, posts = await _run(cfg, clock, {"id": "s1", "_deliver": "vault"})
    assert shown == [] and posts == []


def test_a_room_opened_halfway_through_is_told(cfg):
    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world.main import create_app

    rt = create_app(cfg.model_copy(update={"selfie_backend": "mock", "mind_enabled": False}),
                    brain=FakeBrain()).state.rt
    rt.selfies.show("s1", {"id": "s1", "phase": "drawing"})
    assert rt.hub.sticky[("selfie_progress", "s1")]["type"] == "selfie_progress"
    rt.selfies.show("s1", None)
    assert ("selfie_progress", "s1") not in rt.hub.sticky


def test_the_two_passes_add_up_to_one_picture():
    camera, said = DiffusersBackend(model_path="x.safetensors"), []
    camera.progress = lambda *a: said.append(a)
    camera._start_pass("drawing", 30, 0.0, 1.0, 52.5)
    camera._step_done(None, 29, 0, {})
    camera._start_pass("sharpening", 10, 30.0, 2.25, 52.5)
    camera._step_done(None, 9, 0, {})
    assert said == [("drawing", 0, 30, 0.0, 52.5), ("drawing", 30, 30, 30.0, 52.5),
                    ("sharpening", 0, 10, 30.0, 52.5), ("sharpening", 10, 10, 52.5, 52.5),
                    ("finishing", 0, 0, 0.0, 0.0)]


def test_a_modular_pipeline_is_counted_by_its_scheduler():
    class Scheduler:
        def step(self, x):
            return x * 2

    camera, said = AnimaBackend(model_path="x.safetensors"), []
    camera.progress = lambda *a: said.append(a[:3])
    pipe = types.SimpleNamespace(scheduler=Scheduler())
    with camera._counting(pipe, 2):
        assert [pipe.scheduler.step(1), pipe.scheduler.step(2)] == [2, 4]
    assert said == [("drawing", 1, 2), ("drawing", 2, 2)]
    assert "step" not in vars(pipe.scheduler)


def test_a_records_line_is_json(cfg, tmp_path):
    from yurios.mind.util import jsonl_reverse

    ledger = tmp_path / "generations.jsonl"
    ledger.write_text(json.dumps({"backend": "stepper", "model": "m", "seconds": 7.5}) + "\n")
    assert typical_seconds(jsonl_reverse(ledger), Camera()) == 7.5
