"""She writes into a silence, as often as the owner lets her (SPEC §18.2d, §18.2e)."""
from __future__ import annotations

import datetime

import pytest

from yurios.envfile import REACH_OUT_PRESETS
from yurios.kernel.clock import VirtualClock
from yurios.mind.goals import CHECK_IN

from .conftest import make_mind, run_mind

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
