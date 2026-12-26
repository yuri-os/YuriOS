"""She writes into a silence, as often as the owner lets her (SPEC §18.2d, §18.2e)."""
from __future__ import annotations

import asyncio
import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from yurios.characters import CharacterRegistry
from yurios.envfile import REACH_OUT_FIELDS, REACH_OUT_PRESETS
from yurios.kernel.clock import VirtualClock
from yurios.mind.goals import CHECK_IN
from yurios.world.config import Config
from yurios.world.host import create_host_app

from .conftest import make_mind, run_mind
from .test_host import fake_character_app, record

NOON = datetime.datetime(2026, 7, 6, 12, 0).timestamp()
HOUR = 3600.0


def _knobs(level: str) -> dict:
    values = next(p["values"] for p in REACH_OUT_PRESETS if p["id"] == level)
    return {key.lower(): value for key, value in values.items()}


def _rig(cfg, vault, *, start: float = NOON, **knobs):
    """Somebody who said one thing at `start` and then went quiet."""
    rig = make_mind(cfg.model_copy(update={
        "dream_enabled": False, "user_name": "Sam", "mind_muse_cooldown_s": 0.0, **knobs}),
        vault, clock=VirtualClock(start=start))
    _said(rig, "back later")
    return rig


def _said(rig, text: str) -> None:
    rig.mind.bus.post("turn_committed", {"text": text, "reply": "Okay."})


def _sent(rig) -> int:
    return len(rig.post.proactive())


def _check_ins(rig) -> list:
    return [g for g in rig.mind.goals.all() if g.provenance == CHECK_IN]


async def test_it_is_off_unless_asked_for(cfg, seeded_vault):
    rig = _rig(cfg, seeded_vault)
    await run_mind(rig, hours=8)
    assert _check_ins(rig) == [] and _sent(rig) == 0


async def test_she_writes_once_the_silence_is_long_enough_and_not_before(cfg, seeded_vault):
    rig = _rig(cfg, seeded_vault, mind_check_in_s=2 * HOUR)
    await run_mind(rig, hours=1.9)
    assert _sent(rig) == 0
    await run_mind(rig, hours=0.2)              # woken for it, not by a DORMANT heartbeat
    assert _sent(rig) == 1


async def test_what_she_is_told_builds_and_the_list_does_not(cfg, seeded_vault):
    rig = _rig(cfg, seeded_vault, mind_check_in_s=HOUR)
    await run_mind(rig, hours=3.5)
    assert _sent(rig) == 3
    (last,) = _check_ins(rig)
    assert "nothing from them for 3 hours" in last.text
    assert "2 messages like this" in last.text


async def test_a_reply_starts_the_count_over(cfg, seeded_vault):
    rig = _rig(cfg, seeded_vault, mind_check_in_s=HOUR)
    await run_mind(rig, hours=2.5)
    _said(rig, "here now")
    await run_mind(rig, hours=1.5)
    assert "like this" not in _check_ins(rig)[-1].text


async def test_one_that_never_went_is_let_go_when_they_write(cfg, seeded_vault):
    rig = _rig(cfg, seeded_vault, mind_check_in_s=HOUR)
    rig.mind.goals.add("missing Sam", kind="reach_out", priority=0.1, provenance=CHECK_IN)
    rig.clock.advance(60)
    _said(rig, "hello")
    await rig.mind.tick()
    assert [g.state for g in _check_ins(rig)] == ["abandoned"] and _sent(rig) == 0


@pytest.mark.parametrize("why", ["quiet hours", "the cap", "the tokens"])
async def test_a_shut_gate_files_nothing(cfg, seeded_vault, why, monkeypatch):
    late = datetime.datetime(2026, 7, 6, 22, 30).timestamp()
    rig = _rig(cfg, seeded_vault, start=late if why == "quiet hours" else NOON,
               mind_check_in_s=HOUR,
               mind_max_interrupts_per_day=0 if why == "the cap" else 3)
    if why == "the tokens":
        monkeypatch.setattr(rig.mind.budget, "spent", lambda: True)
    await run_mind(rig, hours=6)
    assert _check_ins(rig) == [] and _sent(rig) == 0


async def test_the_presets_run_from_almost_nothing_to_all_night(cfg, seeded_vault, tmp_path):
    import shutil
    counts = []
    for i, preset in enumerate(REACH_OUT_PRESETS):
        vault = tmp_path / str(i) / "vault"
        shutil.copytree(seeded_vault, vault)
        rig = _rig(cfg, vault, mind_count_local_tokens=False,
                   mind_daily_tokens=10**9, **_knobs(preset["id"]))
        await run_mind(rig, hours=24)
        counts.append(_sent(rig))
    assert counts[:2] == [0, 0]                 # nothing to say, and no check-ins
    assert counts == sorted(counts) and 0 < counts[2] < counts[3]
    assert counts[4] > 100, counts              # every ten minutes, 3am included


# --- a level of her own (§18.2e) ------------------------------------------------

@pytest.fixture
def house(tmp_path, monkeypatch):
    """Two running characters under a `balanced` house."""
    registry = CharacterRegistry(tmp_path)
    for name in ("yuri", "mia"):
        registry.add(record(tmp_path, name))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    base = Config(data_dir=tmp_path, _env_file=None)
    with TestClient(create_host_app(base, registry)) as client:
        yield client, registry


def _level(client, who: str) -> dict:
    fields = client.get(f"/api/characters/{who}/brain").json()["fields"]
    return next(f for f in fields if f["key"] == "reach_out")


def test_one_character_takes_a_level_and_the_other_keeps_the_houses(house):
    client, registry = house
    host = client.app.state.host
    saved = client.patch("/api/characters/yuri/brain", json={"reach_out": "yandere"})

    assert saved.status_code == 200 and saved.json()["changed"] == ["reach_out"]
    assert set(saved.json()["applied"]) == set(REACH_OUT_FIELDS)
    hers, other = host.runtime("yuri").cfg, host.runtime("mia").cfg
    assert {k: getattr(hers, k) for k in REACH_OUT_FIELDS} == _knobs("yandere")
    assert {k: getattr(other, k) for k in REACH_OUT_FIELDS} == _knobs("balanced")
    # her record holds the knobs, never the level's name
    assert registry.require("yuri").models.options == _knobs("yandere")
    assert (_level(client, "yuri")["value"], _level(client, "yuri")["inherited"]) == (
        "yandere", "balanced")
    assert _level(client, "mia")["value"] == ""


def test_clearing_it_gives_back_every_knob_and_nothing_else(house):
    client, registry = house
    client.patch("/api/characters/yuri/brain", json={"reach_out": "clingy", "temperature": 0.4})
    client.patch("/api/characters/yuri/brain", json={"reach_out": ""})

    assert registry.require("yuri").models.options == {"temperature": 0.4}
    cfg = client.app.state.host.runtime("yuri").cfg
    assert {k: getattr(cfg, k) for k in REACH_OUT_FIELDS} == _knobs("balanced")


def test_an_unknown_level_is_refused_and_a_mix_reads_as_custom(house):
    client, registry = house
    refused = client.patch("/api/characters/yuri/brain", json={"reach_out": "obsessed"})
    assert refused.status_code == 400 and "yandere" in refused.json()["detail"]
    assert registry.require("yuri").models.options == {}

    registry.require("mia").models.options["mind_check_in_s"] = 900     # by hand
    assert _level(client, "mia")["value"] == "custom"


async def test_a_new_level_wakes_her_mind_and_leaves_her_model_alone(cfg):
    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world.main import create_app

    rt = create_app(cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False,
                                           "chat_model": "lm_studio/hers"}),
                    brain=FakeBrain()).state.rt
    wake = asyncio.Event()
    rt.mind = SimpleNamespace(bus=SimpleNamespace(wake=wake))
    before = list(rt._tasks)
    result = await rt.retune(_knobs("clingy"))

    assert set(result["applied"]) == set(REACH_OUT_FIELDS)
    assert wake.is_set() and rt.cfg.mind_check_in_s == HOUR
    assert rt._tasks == before                  # no LM Studio repin, no server re-asked


async def test_a_running_mind_follows_the_new_level(cfg, seeded_vault):
    rig = _rig(cfg, seeded_vault)
    await run_mind(rig, hours=3)
    assert _sent(rig) == 0
    for field, value in _knobs("clingy").items():
        setattr(rig.mind.cfg, field, value)     # as `rewire.apply` lands them
    rig.mind.bus.wake.set()
    await run_mind(rig, hours=0.2)
    assert _sent(rig) == 1
