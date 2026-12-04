"""What resident talk costs when nobody is listening (SPEC §40.9).

A resident answers a line said to her, or any line while the user is within
earshot; the rest she only overhears. An answer is charged what the turn cost
— her whole prompt — to the World's unattended budget and to her own day, and a
World's `max_unattended_turns_per_hour` holds.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from tests.test_worlds_p4 import _make_multi_resident_setup
from yurios.desktop.voice.backends.fakes import FakeBrain, FakeSTT, FakeTTS, FakeVAD
from yurios.kernel.clock import VirtualClock
from yurios.mind.budget import BudgetGovernor
from yurios.sim import ArbiterConfig, TurnArbiter


class _MindSpy:
    """A mind that is only a budget: every other call a turn makes on it is a no-op.

    `topics` is spelled out because it is reached through, not called: every
    line `post_message` commits is noted there (SPEC §15.5)."""

    def __init__(self, budget: BudgetGovernor) -> None:
        self.budget = budget
        self.topics = SimpleNamespace(note=lambda *a, **k: None)

    def __getattr__(self, name: str):
        return lambda *a, **k: None


def test_unattended_turns_per_hour_is_a_rolling_cap() -> None:
    clock = VirtualClock(1_760_000_000.0)
    arb = TurnArbiter("w", clock=clock, config=ArbiterConfig(
        max_unattended_turns_per_hour=2, speaker_cooldown_s=0.0, max_exchange_turns=99))
    for who in ("a", "b"):
        assert arb.try_acquire_floor(who, {"a", "b"}).granted
        arb.release_floor(who, spoken_text=f"line from {who}", estimated_tokens=10)
        clock.advance(10)
    denied = arb.try_acquire_floor("a", {"a", "b"})
    assert (denied.granted, denied.reason) == (False, "unattended_rate")
    # Someone listening is not rate-capped, and does not count against the hour.
    assert arb.try_acquire_floor("a", {"a", "b"}, attended=True).granted
    arb.release_floor("a", spoken_text="for the user", attended=True)
    clock.advance(3600)
    assert arb.try_acquire_floor("b", {"a", "b"}).granted

    off = TurnArbiter("w2", clock=clock, config=ArbiterConfig(max_unattended_turns_per_hour=0))
    assert off.try_acquire_floor("a", {"a", "b"}).reason == "unattended_rate"
    assert off.try_acquire_floor("a", {"a", "b"}, attended=True).granted


def test_debit_tokens_counts_a_measured_turn(tmp_path: Path) -> None:
    clock = VirtualClock(1_760_000_000.0)
    budget = BudgetGovernor(tmp_path, clock, daily_tokens=1000)
    budget.debit_tokens(600)
    assert 0.59 < budget.pressure() < 0.61


async def test_residents_answer_what_was_said_to_them_and_pay_for_it(
    tmp_path: Path, seeded_vault: Path
) -> None:
    clock = VirtualClock(1_760_000_000.0)
    _cfg, host, worlds, bridge, _audio, created = _make_multi_resident_setup(
        tmp_path, seeded_vault, clock,
        [("yuri", "Yuri", "unit-20a"), ("hana", "Hana", "unit-20a")],
        arbiter_config=ArbiterConfig(speaker_cooldown_s=0.0),
    )
    try:
        for cid in ("yuri", "hana"):
            await host.start(cid)
            rt = host.runtime(cid)
            rt.brain = FakeBrain(reply=f"Reply from {cid}.")
            rt.voice.tts, rt.voice.stt, rt.voice.vad = FakeTTS(), FakeSTT(), FakeVAD()
        worlds.start_world("ny-social")
        await asyncio.sleep(0.05)
        await bridge.sync_world_residents("ny-social")
        await asyncio.sleep(0.05)
        yuri, hana = host.runtime("yuri"), host.runtime("hana")

        def heard(rt, since: int) -> list:
            return [s for s in rt.signals.next(since, limit=10_000)[0] if s.type == "heard_speech"]

        # 1. Unattended, Yuri says something to the user: Hana only overhears it.
        mark = hana.signals.next(0, limit=10_000)[1]
        yuri.post_message("assistant", "I think it will rain tonight.", channel="web")
        await asyncio.sleep(0.05)
        [line] = heard(hana, mark)
        assert line.payload["addressed_to"] == "user"
        assert (line.payload["addressed"], line.payload["can_reply"], line.payload["overheard"]) \
            == (False, False, True)

        # 2. Hana answers Yuri (the arbitrated hook): Yuri hears a line said to her,
        #    and the turn is charged its prompt, not the length of two lines.
        hana.context.used = 3000
        her_day = BudgetGovernor(tmp_path / "hana-budget", clock, daily_tokens=10_000)
        hana.mind = _MindSpy(her_day)
        mark = yuri.signals.next(0, limit=10_000)[1]
        try:
            res = await hana.reply_to_peer({"id": "yuri", "name": "Yuri", "is_user": False},
                                           "I think it will rain tonight.")
        finally:
            hana.mind = None
        await asyncio.sleep(0.05)
        assert res["spoken"] is True
        assert her_day.pressure() >= 0.3          # her own day paid for the answer
        [answer] = heard(yuri, mark)
        assert answer.payload["addressed_to"] == "yuri"
        assert (answer.payload["addressed"], answer.payload["can_reply"]) == (True, True)
        spent = bridge.arbiter_for("ny-social").snapshot()["unattended_spent"]
        assert spent >= 3000

        # 3. With the user within earshot, Hana may join in on a line not said to her.
        created["ny-social"].set_user_state(near=["yuri", "hana"], unit="unit-20a",
                                            active_views=1, freecam=False)
        await asyncio.sleep(0.02)
        mark = hana.signals.next(0, limit=10_000)[1]
        yuri.post_message("assistant", "Welcome home!", channel="web")
        await asyncio.sleep(0.05)
        [joined] = heard(hana, mark)
        assert (joined.payload["can_reply"], joined.payload["overheard"]) == (True, False)

        # 4. The World's own budget holds, and an edit to it applies live.
        record = worlds.registry.require("ny-social")
        record.budget.max_unattended_turns_per_hour = 1
        worlds.registry.upsert(record)
        created["ny-social"].set_user_state(near=[], unit=None, active_views=0, freecam=False)
        await asyncio.sleep(0.02)
        clock.advance(60)
        again = await yuri.reply_to_peer({"id": "hana", "name": "Hana", "is_user": False}, "Same here.")
        assert (again["spoken"], again["reason"]) == (False, "unattended_rate")
    finally:
        await bridge.close()
        await worlds.stop_all()
        await host.stop_all()


async def test_non_ascii_peer_reply_preserves_addressing(
    tmp_path: Path, seeded_vault: Path
) -> None:
    """SPEC §40.9: peer-address matching must work for non-Latin scripts (e.g. CJK)."""
    clock = VirtualClock(1_760_000_000.0)
    _cfg, host, worlds, bridge, _audio, _created = _make_multi_resident_setup(
        tmp_path, seeded_vault, clock,
        [("yuri", "Yuri", "unit-20a"), ("hana", "Hana", "unit-20a")],
        arbiter_config=ArbiterConfig(speaker_cooldown_s=0.0),
    )
    try:
        for cid, reply in (("yuri", "うん、そうかも。"), ("hana", "雨かな？")):
            await host.start(cid)
            rt = host.runtime(cid)
            rt.brain = FakeBrain(reply=reply)
            rt.voice.tts, rt.voice.stt, rt.voice.vad = FakeTTS(), FakeSTT(), FakeVAD()
        worlds.start_world("ny-social")
        await asyncio.sleep(0.05)
        await bridge.sync_world_residents("ny-social")
        await asyncio.sleep(0.05)
        yuri, hana = host.runtime("yuri"), host.runtime("hana")

        mark = yuri.signals.next(0, limit=10_000)[1]
        res = await hana.reply_to_peer({"id": "yuri", "name": "Yuri", "is_user": False}, "今夜、降りそう。")
        await asyncio.sleep(0.05)
        assert res["spoken"] is True
        heard = [s for s in yuri.signals.next(mark, limit=10_000)[0] if s.type == "heard_speech"]
        assert len(heard) == 1
        assert heard[0].payload["addressed_to"] == "yuri"
        assert (heard[0].payload["addressed"], heard[0].payload["can_reply"]) == (True, True)
    finally:
        await bridge.close()
        await worlds.stop_all()
        await host.stop_all()
