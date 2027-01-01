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


async def test_limit_survives_rollover_and_only_a_user_reply_resets_it(cfg, seeded_vault):
    rig = _rig(cfg, seeded_vault, mind_check_in_s=HOUR, mind_check_in_limit=1)
    await run_mind(rig, hours=25)
    assert _sent(rig) == 1
    _said(rig, "back for a moment")
    await run_mind(rig, hours=3)
    assert _sent(rig) == 2
    assert _check_ins(rig)[-1].meta["unanswered"] == 0


async def test_lowered_limit_releases_queued_check_in_without_losing_count(cfg, seeded_vault):
    from yurios.mind.housekeeping import check_in, check_in_at

    rig = _rig(cfg, seeded_vault, mind_check_in_s=HOUR)
    await run_mind(rig, hours=1.5)
    assert _sent(rig) == 1
    rig.clock.advance(HOUR)
    check_in(rig.mind, rig.clock.now())
    assert _check_ins(rig)[-1].state == "pending"
    rig.mind.cfg.mind_check_in_limit = 1
    check_in(rig.mind, rig.clock.now())
    assert _check_ins(rig)[-1].state == "abandoned"
    assert check_in_at(rig.mind) is None


def test_limit_is_per_character_and_independent_of_preset(house):
    client, registry = house
    path = "/api/characters/yuri/brain"
    for bad in (-1, 1.5):
        assert client.patch(path, json={"mind_check_in_limit": bad}).status_code == 400
    assert client.patch(path, json={"mind_check_in_limit": "2"}).status_code == 200
    assert client.patch(path, json={"reach_out": "clingy"}).status_code == 200
    assert registry.require("yuri").models.options["mind_check_in_limit"] == 2
    assert client.app.state.host.runtime("yuri").cfg.mind_check_in_limit == 2
    assert client.app.state.host.runtime("mia").cfg.mind_check_in_limit == 0


def test_composing_omits_the_clock_but_keeps_other_work(cfg, seeded_vault):
    from yurios.kernel import correlate

    rig = _rig(cfg, seeded_vault)
    rig.mind.goals.add("finish the index")
    rig.mind.goals.add("missing Sam", kind="reach_out", provenance=CHECK_IN)
    assert len(rig.mind.brain._open_goals()[0]) == 2
    with correlate.scope(kind=correlate.COMPOSE):
        lines, complete = rig.mind.brain._open_goals()
        assert complete and len(lines) == 1 and "finish the index" in lines[0]


def test_open_task_labels_distinguish_plans_and_writes(cfg, seeded_vault):
    rig = _rig(cfg, seeded_vault)
    task = rig.mind.goals.add("draft an index", kind="task")
    assert "planned, no work step yet" in rig.mind.brain._open_goals()[0][0]
    rig.mind.goals.update(task.id, state="active", meta={"steps": 1, "made": ["notes/index.md"]})
    line = rig.mind.brain._open_goals()[0][0]
    assert "(active)" in line and "recorded writes: notes/index.md" in line
    assert "planned" not in line


async def test_one_allowance_for_scheduled_messages_and_optional_updates(cfg, seeded_vault):
    rig = _rig(cfg, seeded_vault, mind_check_in_s=HOUR, mind_check_in_limit=1)
    await run_mind(rig, hours=1.5)
    assert _sent(rig) == 1
    own = rig.mind.goals.add("say hello from the garden", priority=1.0, kind="reach_out",
                             provenance="muse:today", meta={"decided": True, "say": "New bud!"})
    await run_mind(rig, hours=2)
    assert _sent(rig) == 1 and rig.mind.goals.get(own.id).state == "pending"
    requested = rig.mind.goals.add("share requested index", priority=1.0, kind="reach_out",
                                   provenance="user:chat", meta={"decided": True, "say": "Index!"})
    await run_mind(rig, hours=0.5)
    assert _sent(rig) == 2 and rig.mind.goals.get(requested.id).state == "done"
    assert rig.mind.world.snapshot()["unanswered_initiatives"] == 1
    _said(rig, "back now")
    await run_mind(rig, hours=2)
    assert _sent(rig) == 3 and rig.mind.goals.get(own.id).state == "done"


def test_origin_of_task_controls_whether_its_message_spends_a_slot(cfg, seeded_vault):
    from yurios.mind.acts import optional_contact
    from yurios.mind.goals import Goal

    rig = _rig(cfg, seeded_vault, mind_check_in_limit=1)
    for origin, expected in [("muse:today", True), ("strategy:yesterday", True),
                             ("user:chat", False), ("promise:her-own-words", False)]:
        parent = rig.mind.goals.add(f"project {origin}", provenance=origin)
        for kind in ("told", "followup"):
            msg = Goal("child", "news", kind="reach_out", provenance=f"{kind}:{parent.id}")
            assert optional_contact(rig.mind, msg) is expected


@pytest.mark.parametrize("complete", [False, True])
async def test_promised_result_still_arrives_after_the_last_optional_slot(
        cfg, seeded_vault, complete):
    from yurios.mind import acts

    rig = _rig(cfg, seeded_vault, mind_check_in_limit=1)
    loop = rig.mind
    await run_mind(rig, hours=1)
    parent = loop.goals.add("finish the draft", kind="task", provenance="promise:her-own-words")
    _, _, child = acts.queue_telling(loop, {"text": "Here is the draft."}, goal_id=parent.id)
    loop.goals.update(parent.id, state="waiting",
                      meta={"telling": {"goal": child, "completes": complete}})
    loop.world.note_contact_out(initiative=True)
    await run_mind(rig, hours=1)
    if not complete:
        assert _sent(rig) == 0 and loop.goals.get(child).state == "pending"
        _said(rig, "hello")
        await run_mind(rig, hours=1)
    assert _sent(rig) == 1
    assert loop.world.snapshot()["unanswered_initiatives"] == 1
    assert loop.goals.get(parent.id).state == ("done" if complete else "active")


def test_development_switch_does_not_change_other_characters(house):
    client, registry = house
    path = "/api/characters/yuri/brain"
    assert client.app.state.host.runtime("yuri").cfg.mind_development is True      # the default
    assert client.patch(path, json={"mind_development": "false"}).status_code == 200
    assert registry.require("yuri").models.options["mind_development"] is False
    assert client.app.state.host.runtime("yuri").cfg.mind_development is False
    assert client.app.state.host.runtime("mia").cfg.mind_development is True


async def test_interim_progress_tell_them_at_limit_does_not_deadlock_promised_task(
        cfg, seeded_vault):
    from yurios.mind.goalwork import goal_work
    from yurios.mind.hands import Offer

    replies = [
        'think making progress\nuse tell_them {"text": "Still working on the guide."}',
        'think goal complete\nuse tell_them {"text": "Here is the finished guide."}',
    ]

    class Stepper:
        async def complete(self, messages, **kwargs):
            return replies.pop(0)

    rig = _rig(cfg, seeded_vault, mind_check_in_limit=1)
    loop = rig.mind
    loop.brain.state.utility = Stepper()
    loop.world.note_contact_out(initiative=True)
    parent = loop.goals.add("write the guide", kind="task", provenance="promise:her-own-words")
    # Step 1: interim progress update at limit must NOT park parent waiting on delivery.
    await goal_work(loop, parent, Offer(tools=()))
    after_step1 = loop.goals.get(parent.id)
    assert after_step1.state == "active" and not after_step1.meta.get("telling")
    # Step 2: completing delivery on the promised task IS queued and sent despite the limit.
    await goal_work(loop, after_step1, Offer(tools=()))
    assert loop.goals.get(parent.id).state == "waiting"
    await run_mind(rig, hours=1)
    assert _sent(rig) == 1
    assert loop.goals.get(parent.id).state == "done"
