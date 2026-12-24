"""Blocks in the mind (SPEC §41.2, §41.3): due in APPRAISE with no model, run
in ACT or on the night's roster, guarded, applied — and the slow-burn arc
over forty simulated days on a VirtualClock with a scripted model.

The fake model is deliberately eager: every run it claims the next stage, a
big jump in trust and every need it can find a word for. The pacing the tests
assert is therefore the *code's* — the step, the gates, the evidence check and
the approval — which is the whole claim of §41, D1.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import re
import shutil
from pathlib import Path

import pytest

from .conftest import FakeUtility, make_mind
from yurios import blocks
from yurios.mind.util import day_of
from yurios.app.core.soul import SoulLoader
from yurios.mind.prompts import YieldedToChat

ROOT = Path(__file__).resolve().parents[1]
CARD = ROOT / "yurios" / "blocks" / "library" / "slow-burn" / "card"
EVAL = "You are keeping track of how close"

NEEDS = {"how was your day": "asked_about_her", "you said": "remembered_her",
         "like i promised": "kept_a_promise", "sorry": "apologised",
         "my sister": "shared_something_real"}


class SlowBurnModel(FakeUtility):
    """Answers a slow-burn evaluation like an over-eager judge."""

    def __init__(self, *, rude: bool = False, junk: bool = False):
        self.rude = rude
        self.junk = junk
        self.calls: list[list[dict]] = []
        self.during = None             # a callable run mid-call (stale test)

    async def complete(self, messages, **params):
        system = messages[0].get("content", "")
        if EVAL not in system:
            return await super().complete(messages, **params)
        self.calls.append(messages)
        if self.during is not None:
            self.during()
        if self.junk:
            return "I think they're getting on well."
        user = messages[-1]["content"]
        m = re.search(r'"stage": one of [^(]*\(now (\w+)\)', system)
        stage = m.group(1) if m else "stranger"
        order = ["stranger", "acquaintance", "friend", "close", "devoted"]
        trust = int(re.search(r'"trust": a number [^(]*\(now (\d+)', system).group(1))
        quotes = re.findall(r"THEM: (.+?)  ⇄", user)
        needs = sorted({flag for key, flag in NEEDS.items() if key in user.lower()})
        if self.rude:
            return json.dumps({"stage": "stranger", "trust": trust - 40,
                               "evidence": quotes[:1], "note": "They were cruel."})
        nxt = order[min(order.index(stage) + 1, len(order) - 1)]
        return json.dumps({"stage": nxt, "trust": trust + 30, "needs": needs,
                           "evidence": quotes[:2],
                           "note": f"I think we're at {nxt}, or close to it."})


def slow_burn(seeded_vault: Path) -> Path:
    soul = seeded_vault / "soul"
    shutil.rmtree(soul)
    shutil.copytree(CARD, soul)
    blocks.install(seeded_vault, "slow-burn", blocks.library_files("slow-burn"),
                   author="house", now=0)
    return seeded_vault


def talk(vault: Path, clock, lines: list[str], *, user="Sam", her="Yuri") -> None:
    """Exchanges in today's journal, the way a committed turn writes them."""
    now = datetime.datetime.fromtimestamp(clock.now())
    path = vault / "memory" / "episodic" / f"{now:%Y-%m-%d}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text() if path.exists() else f"# Journal — {now:%Y-%m-%d}\n\n"
    for line in lines:
        text += f"### {now:%H:%M}  {user}: {line}  ⇄  {her}: *nods* okay.\n"
    path.write_text(text)


DAY = ["hi again", "how was your day, really?", "you said the rain helps you think",
       "I came back like I promised"]


@pytest.fixture
def rig(cfg, seeded_vault):
    vault = slow_burn(seeded_vault)
    model = SlowBurnModel()
    r = make_mind(cfg.model_copy(update={"user_name": "Sam"}), vault, utility=model)
    r.model = model
    r.vault = vault
    return r


def block(rig):
    return blocks.get(rig.vault, "slow-burn")


def state(rig):
    return blocks.read_state(rig.vault, block(rig).spec)


async def test_forty_days_one_step_at_a_time_and_never_past_a_gate(rig):
    """§9 step 1: the arc's pacing is the code's, whatever the model claims."""
    eng = rig.mind.blocks
    entered: dict[str, int] = {}
    stages = ["stranger"]
    for day in range(1, 41):
        for hour in (10, 14, 20):
            rig.clock.advance(0)
            talk(rig.vault, rig.clock, DAY if hour != 20 else DAY[:2] + [
                "my sister is visiting", "sorry I was short with you yesterday"])
            ok, why = eng.due(block(rig))
            if ok:
                run = await eng.run(block(rig))
                assert not run.failed, run.failed
            stage = state(rig)["values"]["stage"]
            if stage != stages[-1]:
                order = ["stranger", "acquaintance", "friend", "close", "devoted"]
                assert order.index(stage) == order.index(stages[-1]) + 1, \
                    "a stage moved more than one step"
                stages.append(stage)
                entered[stage] = day
            rig.clock.advance(4 * 3600)
        rig.clock.advance(24 * 3600 - 12 * 3600)
    assert stages == ["stranger", "acquaintance", "friend", "close"]
    assert entered["acquaintance"] >= 3          # 25 turns at 12 a day
    assert entered["friend"] >= 5                # days_together >= 5
    assert entered["close"] >= 14                # days_together >= 14
    s = state(rig)
    assert s["pending"]["to"] == "devoted"       # parked, not entered
    assert s["values"]["trust"] == 100
    assert s["values"]["needs"] == list(block(rig).spec.state["needs"].values)
    hist = [h for h in s["history"] if h.get("var") == "stage"]
    assert all(h["evidence"] for h in hist)
    # your OK is what enters it
    rig.mind.blocks.decide("slow-burn", True)
    assert state(rig)["values"]["stage"] == "devoted"
    user_md = (rig.vault / "soul" / "USER.md").read_text()
    assert "devoted — she is theirs, and says so." in user_md


async def test_the_model_claiming_close_on_day_six_is_refused(rig):
    eng = rig.mind.blocks
    b = block(rig)
    eng.set_state("slow-burn", {"stage": "friend", "trust": 90,
                                "needs": ["asked_about_her", "remembered_her",
                                          "kept_a_promise"]})
    for _ in range(3):
        talk(rig.vault, rig.clock, DAY)
        rig.clock.advance(86400)
    run = await eng.run(b)
    assert state(rig)["values"]["stage"] == "friend"
    refused = [v["text"] for v in run.judgement["verdicts"]
               if v["step"] == "gate" and not v["ok"]]
    assert refused and "stats.days_together >= 14 (is 3)" in refused[0]


async def test_a_rude_run_holds_the_stage_and_trust_drops_at_most_one_step(cfg, seeded_vault):
    vault = slow_burn(seeded_vault)
    model = SlowBurnModel(rude=True)
    r = make_mind(cfg, vault, utility=model)
    r.mind.blocks.set_state("slow-burn", {"stage": "friend", "trust": 50})
    talk(vault, r.clock, ["you're just a program, shut up"])
    run = await r.mind.blocks.run(blocks.get(vault, "slow-burn"))
    s = blocks.read_state(vault, blocks.get(vault, "slow-burn").spec)
    assert s["values"]["stage"] == "friend"
    assert s["values"]["trust"] == 38
    assert any(v["step"] == "regress" for v in run.judgement["verdicts"])


async def test_a_dry_run_writes_nothing(rig):
    talk(rig.vault, rig.clock, DAY * 7)
    before = (rig.vault / "state" / "blocks" / "slow-burn.json").read_text()
    run = await rig.mind.blocks.run(block(rig), dry_run=True)
    assert run.dry_run and run.after["stage"] == "acquaintance"
    assert run.system.count("## HOW TO ANSWER") == 1 and run.completion
    assert (rig.vault / "state" / "blocks" / "slow-burn.json").read_text() == before
    assert not (rig.vault / "workspace" / "blocks").exists()


async def test_a_failed_run_leaves_no_trace_and_waits(cfg, seeded_vault):
    vault = slow_burn(seeded_vault)
    r = make_mind(cfg, vault, utility=SlowBurnModel(junk=True))
    talk(vault, r.clock, DAY * 7)
    b = blocks.get(vault, "slow-burn")
    before = (vault / "state" / "blocks" / "slow-burn.json").read_text()
    run = await r.mind.blocks.run(b)
    assert run.failed and "no JSON" in run.failed
    assert (vault / "state" / "blocks" / "slow-burn.json").read_text() == before
    ok, why = r.mind.blocks.due(b)
    assert not ok and why == "waiting out a failure"
    r.clock.advance(601)
    assert r.mind.blocks.due(b)[0]


async def test_a_tick_chooses_a_due_block_and_journals_the_move(rig):
    talk(rig.vault, rig.clock, DAY * 7)
    trace = await rig.mind.tick()
    assert trace["decided"]["intention"] == "block:slow-burn"
    assert "stage stranger→acquaintance" in trace["acted"]["result"]
    assert state(rig)["values"]["stage"] == "acquaintance"
    today = datetime.datetime.fromtimestamp(rig.clock.now()).strftime("%Y-%m-%d")
    journal = (rig.vault / "memory" / "episodic" / f"{today}.md").read_text()
    assert "How close we are: stranger → acquaintance" in journal
    notes = (rig.vault / "workspace" / "blocks" / "slow-burn" / "notes.md").read_text()
    assert "I think we're at acquaintance" in notes
    # …and the next tick has nothing to do: twelve turns since it last looked
    trace = await rig.mind.tick()
    assert trace["decided"]["intention"] != "block:slow-burn"


async def test_her_thinking_waits_while_you_talk(cfg, seeded_vault):
    """§17.4: a block run is her own thinking, and gives way to a reply."""
    vault = slow_burn(seeded_vault)
    r = make_mind(cfg.model_copy(update={"mind_tools_during_chat": "off"}), vault,
                  utility=SlowBurnModel())
    talk(vault, r.clock, DAY * 7)
    r.mind.turn_started()
    trace = await r.mind.tick()
    row = next(a for a in trace["appraised"] if a["what"] == "block:slow-burn")
    assert row["score_to_act"] == 0.0 and "waits" in row["why"]
    assert blocks.read_state(vault, blocks.get(vault, "slow-burn").spec)[
        "values"]["stage"] == "stranger"
    r.mind.turn_ended()


async def test_a_yield_leaves_the_ledger_untouched(rig):
    talk(rig.vault, rig.clock, DAY * 7)

    def interrupt():
        raise YieldedToChat
    rig.model.during = interrupt
    with pytest.raises(YieldedToChat):
        await rig.mind.blocks.run(block(rig))
    assert state(rig)["ledger"] == {}
    assert rig.mind.blocks.due(block(rig))[0]


async def test_a_persons_edit_during_a_run_wins(rig):
    talk(rig.vault, rig.clock, DAY * 7)
    rig.model.during = lambda: rig.mind.blocks.set_state("slow-burn", {"trust": 77})
    run = await rig.mind.blocks.run(block(rig))
    assert run.stale and state(rig)["values"]["trust"] == 77
    assert state(rig)["values"]["stage"] == "stranger"


@pytest.mark.parametrize("change", ["switched off", "removed", "rewritten"])
async def test_a_block_changed_during_its_run_applies_nothing(rig, change):
    """§41.3, the edit wins — and an edit to the block itself is an edit. A
    block switched off while the model thought still moved trust 10 → 22; a
    removed one got its state file written back; one whose writes you had
    narrowed was applied under the writes it no longer declares."""
    talk(rig.vault, rig.clock, DAY * 7)
    path = rig.vault / "blocks" / "slow-burn" / "BLOCK.md"
    state_file = rig.vault / "state" / "blocks" / "slow-burn.json"
    before = state_file.read_text()

    def edit():
        if change == "switched off":
            path.write_text(blocks.set_enabled(path.read_text(), False))
        elif change == "removed":
            shutil.rmtree(path.parent)
        else:
            path.write_text(path.read_text().replace(
                "writes: [state, overlays, phase, notes]", "writes: [state, notes]"))

    rig.model.during = edit
    run = await rig.mind.blocks.run(blocks.get(rig.vault, "slow-burn"))
    assert run.stale and not run.failed and "not applied" in run.result
    assert run.journal == [] and run.after == run.before
    assert state_file.read_text() == before


async def test_a_block_that_did_not_change_still_applies(rig):
    """The check is a comparison, not a ban on switched-off blocks: a run by
    hand of one that was already off still lands (the mind page's button)."""
    talk(rig.vault, rig.clock, DAY * 7)
    path = rig.vault / "blocks" / "slow-burn" / "BLOCK.md"
    path.write_text(blocks.set_enabled(path.read_text(), False))
    run = await rig.mind.blocks.run(blocks.get(rig.vault, "slow-burn"), lane="manual")
    assert not run.stale and state(rig)["values"]["trust"] == 22


TUNE = """---
title: Tune
trigger: {every: 7d}
writes: [soul_proposals]
---
Decide whether a soul change is wanted. MARKER-TUNE
"""


class Proposes(FakeUtility):
    """A block's model proposing one soul file's whole new text."""

    def __init__(self, surface: str, content: str):
        self.surface, self.content = surface, content

    async def complete(self, messages, **params):
        if "MARKER-TUNE" in messages[0].get("content", ""):
            return json.dumps({"proposal": {"surface": self.surface,
                                            "content": self.content, "reason": "tidying"}})
        return await super().complete(messages, **params)


def tune(cfg, vault: Path, model) -> object:
    from yurios.world import blockfiles
    rig = make_mind(cfg, vault, utility=model)
    blocks.install(vault, "tune", {"BLOCK.md": TUNE}, author="you", now=0)
    blockfiles.set_owner(vault, "tune", {"auto_apply": True}, now=0)
    return rig


@pytest.mark.parametrize("surface", ["USER.md", "soul.yaml", "MEMORY.md",
                                     "../USER.md", "soul/USER.md"])
async def test_a_block_proposes_only_where_propose_edit_may(cfg, seeded_vault, surface):
    """§41.5: *apply without asking* or not, a block's proposal reaches the soul
    files her own `propose_edit` may name and no others. It took the file's
    name from the model: USER.md rewritten erased the partner model's file,
    soul.yaml rewritten stopped her loading. The refusal is a verdict, so a
    dry run says it too."""
    soul = seeded_vault / "soul"
    before = {p.name: p.read_text() for p in soul.iterdir() if p.is_file()}
    rig = tune(cfg, seeded_vault, Proposes(surface, "replaced: [\n"))
    dry = await rig.mind.blocks.run(blocks.get(seeded_vault, "tune"), dry_run=True)
    dropped = [v for v in dry.judgement["verdicts"]
               if v["step"] == "schema" and not v["ok"] and "proposal: dropped" in v["text"]]
    assert dropped and "PERSONA.md" in dropped[0]["text"]
    run = await rig.mind.blocks.run(blocks.get(seeded_vault, "tune"))
    assert not run.failed and run.journal == []
    assert {p.name: p.read_text() for p in soul.iterdir() if p.is_file()} == before
    assert rig.mind.selfedit.pending() == []
    SoulLoader(soul).load()                            # she still loads


async def test_a_persona_proposal_still_lands_when_you_said_it_need_not_ask(cfg, seeded_vault):
    persona = (seeded_vault / "soul" / "PERSONA.md").read_text()
    grown = persona.rstrip("\n") + "\nShe has started keeping a notebook.\n"
    rig = tune(cfg, seeded_vault, Proposes("PERSONA.md", grown))
    run = await rig.mind.blocks.run(blocks.get(seeded_vault, "tune"))
    assert run.journal == ["Tune: proposed an edit to soul/PERSONA.md (applied)"]
    assert (seeded_vault / "soul" / "PERSONA.md").read_text() == grown


NIGHTLY = """---
title: {name}
trigger: {{night: true}}
writes: [state, notes]
---
Look back over the day she had and decide whether any of it is worth a note. MARKER-NIGHTLY
"""


class Notes(FakeUtility):
    async def complete(self, messages, **params):
        if "MARKER-NIGHTLY" in messages[0].get("content", ""):
            return json.dumps({"note": "a quiet day"})
        return await super().complete(messages, **params)


def nightly(cfg, vault: Path, cap: int):
    rig = make_mind(cfg.model_copy(update={"mind_block_runs_per_day": cap}), vault,
                    utility=Notes())
    for name in ("aa", "bb", "cc"):
        blocks.install(vault, name, {"BLOCK.md": NIGHTLY.format(name=name)},
                       author="you", now=0)
    return rig


async def test_the_house_ceiling_is_one_allowance_for_every_block(cfg, seeded_vault):
    """§41.2: `MIND_BLOCK_RUNS_PER_DAY` is a ceiling over every block. Each
    block compared it with its own ledger, so at 1 a second and a third
    block still ran that night — three runs where the setting promised one."""
    rig = nightly(cfg, seeded_vault, cap=2)
    eng, now = rig.mind.blocks, rig.clock.now()

    def due(name):
        return eng.due(blocks.get(seeded_vault, name), lane="night", now=now)

    run = await eng.run(blocks.get(seeded_vault, "aa"), lane="night")
    assert not run.failed and blocks.runs_on(seeded_vault, day_of(now)) == 1
    assert due("bb")[0] and due("cc")[0]               # one of two spent
    await eng.run(blocks.get(seeded_vault, "bb"), lane="night")
    assert due("cc") == (False, "the house's 2 block runs today are spent "
                                "(2, every block together)")
    # switched off since, its run was still made today
    path = seeded_vault / "blocks" / "bb" / "BLOCK.md"
    path.write_text(blocks.set_enabled(path.read_text(), False))
    assert not due("cc")[0]
    # and the allowance is today's: tomorrow night they run again
    tomorrow = now + 86400
    assert eng.due(blocks.get(seeded_vault, "cc"), lane="night", now=tomorrow)[0]


async def test_a_night_on_the_roster_runs_only_what_the_house_allows(cfg, seeded_vault):
    """The DREAM runner asks each job its backlog in turn, after the one
    before it ran — so with a ceiling of one, one block runs that night."""
    rig = nightly(cfg, seeded_vault, cap=1)
    await rig.mind.dreams.run()
    today = day_of(rig.clock.now())
    ran = [n for n in ("aa", "bb", "cc")
           if blocks.read_state(seeded_vault, blocks.get(seeded_vault, n).spec)
           ["ledger"].get("runs", {}).get(today)]
    assert len(ran) == 1 and blocks.runs_on(seeded_vault, today) == 1


async def test_mind_off_keeps_her_at_her_stage(rig):
    rig.mind.blocks.set_state("slow-burn", {"stage": "close"})
    soul = SoulLoader(rig.vault / "soul", user_name="Sam").load()
    assert soul.overlays == ["slow-burn:close"]
    assert any(label == "WHERE YOU TWO ARE" and "close" in text
               for label, text in soul.standing)


async def test_the_night_lane_is_on_the_dream_roster(rig):
    talk(rig.vault, rig.clock, DAY * 3)
    rig.clock.advance(86400)
    names = [j["name"] for j in rig.mind.dreams.status()]
    assert "block-slow-burn" in names
    row = next(j for j in rig.mind.dreams.status() if j["name"] == "block-slow-burn")
    assert row["kind"] == "block" and row["backlog"]
    report = await rig.mind.dreams.run(only="block-slow-burn")
    [job] = report.jobs
    assert not job.failed and job.days
    assert any(e.job == "block-slow-burn" for e in report.exchanges)
    assert state(rig)["ledger"]["night_day"]
    assert rig.mind.dreams.get("block-slow-burn").backlog(
        rig.mind.dreams._context(), rig.mind.dreams.ledger) == []


async def test_the_block_prompt_is_recorded_under_its_own_kind(rig):
    talk(rig.vault, rig.clock, DAY * 7)
    await rig.mind.tick()
    log = rig.mind.prompt_log
    path = Path(log.path) if hasattr(log, "path") else None
    if path is None or not path.exists():
        pytest.skip("this prompt log has no file to read")
    kinds = [json.loads(line).get("kind") for line in path.read_text().splitlines()]
    assert "block" in kinds


async def test_a_block_event_reaches_the_hub(rig):
    seen: list = []
    orig = rig.mind.hub.publish
    rig.mind.hub.publish = lambda kind, data: (seen.append((kind, data)), orig(kind, data))
    talk(rig.vault, rig.clock, DAY * 7)
    await rig.mind.blocks.run(block(rig))
    assert any(k == "block" and d["name"] == "slow-burn" and d["moved"]
               for k, d in seen)


async def test_a_one_off_block_runs_once(cfg, seeded_vault):
    vault = seeded_vault
    text = """---
title: First week check
trigger: {after: 3d}
writes: [notes]
---
Read the first few days and write one note about how they have gone so far.
"""
    blocks.install(vault, "first-week", {"BLOCK.md": text}, author="you",
                   now=make_mind(cfg, vault).clock.now())
    r = make_mind(cfg, vault, utility=FakeUtility())
    b = blocks.get(vault, "first-week")
    assert not r.mind.blocks.due(b)[0]
    r.clock.advance(3 * 86400 + 1)
    assert r.mind.blocks.due(b)[0]


async def test_blocks_off_means_no_runs(cfg, seeded_vault):
    vault = slow_burn(seeded_vault)
    r = make_mind(cfg.model_copy(update={"blocks_enabled": False}), vault,
                  utility=SlowBurnModel())
    talk(vault, r.clock, DAY * 7)
    assert r.mind.blocks.appraise() == []
    assert r.mind.blocks.night_jobs() == []
    await asyncio.sleep(0)


async def test_on_signal_survives_appraise_until_block_actually_runs(cfg, seeded_vault):
    text = """---
title: On handed
trigger: {on_signal: [handed]}
writes: [notes]
---
Read what happened after the user handed a document and keep one short note on it.
"""
    blocks.install(seeded_vault, "on-handed", {"BLOCK.md": text}, author="you", now=0)
    r = make_mind(cfg, seeded_vault, utility=Notes())
    r.mind.blocks.saw("handed")
    # Appraising without running must not wipe the signal (e.g. when ENGAGED or outscored)
    assert any(a.subject == "block:on-handed" for a in r.mind.blocks.appraise())
    assert any(a.subject == "block:on-handed" for a in r.mind.blocks.appraise())
    # Once the block actually runs, the signal is consumed
    run = await r.mind.blocks.run(blocks.get(seeded_vault, "on-handed"))
    assert not run.failed
    assert not any(a.subject == "block:on-handed" for a in r.mind.blocks.appraise())


async def test_one_off_manual_run_does_not_cancel_and_combined_one_off_fires_once(cfg, seeded_vault):
    class Quiet(FakeUtility):
        async def complete(self, messages, **params):
            return json.dumps({"note": "checked"})

    pure = """---
title: Pure once
trigger: {after: 3d}
writes: [notes]
---
Check how the first three days have gone and write one brief note about it.
"""
    combo = """---
title: Combo once
trigger: {after: 1d, turns: 50}
writes: [notes]
---
Check once after a day and then every fifty turns and write one brief note.
"""
    r = make_mind(cfg, seeded_vault, utility=Quiet())
    now = r.clock.now()
    blocks.install(seeded_vault, "pure", {"BLOCK.md": pure}, author="you", now=now)
    blocks.install(seeded_vault, "combo", {"BLOCK.md": combo}, author="you", now=now)
    # Manual run before the scheduled delay must not mark the one-off finished
    await r.mind.blocks.run(blocks.get(seeded_vault, "pure"), lane="manual")
    r.clock.advance(3 * 86400 + 1)
    assert r.mind.blocks.due(blocks.get(seeded_vault, "pure"))[0]
    # Combined one-off + recurring fires once when due, then waits for turns
    await r.mind.blocks.run(blocks.get(seeded_vault, "combo"), lane="day")
    r.clock.advance(3600)
    assert not r.mind.blocks.due(blocks.get(seeded_vault, "combo"))[0]


async def test_stateless_block_can_write_tell_and_overlap_is_refused(cfg, seeded_vault):
    gate = asyncio.Event()
    entered = asyncio.Event()

    class TellSlow(FakeUtility):
        async def complete(self, messages, **params):
            entered.set()
            await gate.wait()
            return json.dumps({"note": "worth mentioning", "tell": "Hey, wanted to share a thought."})

    text = """---
title: Ping
trigger: {manual: true}
writes: [notes, tell]
---
Decide if there is one short line worth reaching out with, and keep a note.
"""
    blocks.install(seeded_vault, "ping", {"BLOCK.md": text}, author="you", now=0)
    r = make_mind(cfg, seeded_vault, utility=TellSlow())
    b = blocks.get(seeded_vault, "ping")
    first = asyncio.create_task(r.mind.blocks.run(b, lane="manual"))
    await entered.wait()
    second = await r.mind.blocks.run(b, lane="manual")
    assert second.failed and "already running" in second.failed
    gate.set()
    done = await first
    assert not done.failed
    assert any(g.kind == "reach_out" and g.provenance == "block:ping"
               for g in r.mind.goals.open_goals())


async def test_block_cannot_advance_stage_on_invented_gather_reasoning(cfg, seeded_vault):
    """Preliminary `think` reasoning from `_gather` is model-generated text,
    never evidence — quoting it must not satisfy the evidence guard."""
    from yurios.mind.hands import build_guard
    from yurios.world.tools.fakes import FakeToolRunner

    class SelfQuotingUtility(FakeUtility):
        def __init__(self):
            super().__init__()
            self.calls = 0

        async def complete(self, messages, **params):
            self.calls += 1
            if self.calls == 1:
                # _gather: no tool calls, only a self-invented `think` line
                return "think They kept their promise today."
            return json.dumps({
                "stage": "acquaintance",
                "evidence": ["They kept their promise today."],
            })

    block_text = """---
title: Trust arc
trigger: {manual: true}
max_hands: 2
reads: {journal: since_last_run}
writes: [state, notes]
state:
  stage: {type: stage, values: [stranger, acquaintance], start: stranger, step: 1}
---
Judge whether the stage moved on real evidence from the journal.
"""
    blocks.install(seeded_vault, "arc", {"BLOCK.md": block_text}, author="you", now=0)
    hands_cfg = cfg.model_copy(update={
        "mind_tools_enabled": True,
        "mind_tool_allowlist": "read_note,list_notes",
    })
    util = SelfQuotingUtility()
    r = make_mind(hands_cfg, seeded_vault, utility=util, tools=FakeToolRunner())
    r.mind.hands.guard = build_guard(r.mind.cfg, r.clock)
    out = await r.mind.blocks.run(blocks.get(seeded_vault, "arc"), lane="manual")
    assert not out.failed
    assert util.calls == 2                              # _gather actually ran
    assert "They kept their promise today." in out.gathered
    assert out.after["stage"] == "stranger"
    assert blocks.read_state(seeded_vault, blocks.get(seeded_vault, "arc").spec)[
        "values"]["stage"] == "stranger"


# ------------------------------------------------- a style: hers, or yours


class StyleModel(FakeUtility):
    """Wants to be playful, and has a line of theirs to show for it."""

    during = None

    async def complete(self, messages, **params):
        if "deciding for yourself" not in messages[0]["content"]:
            return await super().complete(messages, **params)
        if self.during is not None:
            self.during()
        return json.dumps({"style": "playful", "evidence": ["you make me laugh so much"]})


@pytest.fixture
def styled(cfg, seeded_vault):
    blocks.install(seeded_vault, "affection-style",
                   blocks.library_files("affection-style"), author="house", now=0)
    model = StyleModel()
    r = make_mind(cfg.model_copy(update={"user_name": "Sam"}), seeded_vault, utility=model)
    r.model = model
    r.vault = seeded_vault
    r.style = lambda: blocks.read_state(
        seeded_vault, blocks.get(seeded_vault, "affection-style").spec)["values"]["style"]
    return r


async def test_left_alone_she_chooses_her_own_style_and_at_most_once_a_day(styled):
    eng = styled.mind.blocks
    b = blocks.get(styled.vault, "affection-style")
    talk(styled.vault, styled.clock, DAY)
    assert not eng.due(b)[0]                              # nothing much to go by yet
    talk(styled.vault, styled.clock, ["you make me laugh so much", "tell me another"])
    trace = await styled.mind.tick()
    assert trace["decided"]["intention"] == "block:affection-style"
    assert styled.style() == "playful"
    styled.clock.advance(3600)
    talk(styled.vault, styled.clock, DAY * 3)
    assert not eng.due(b)[0]
    styled.clock.advance(20 * 3600)
    assert eng.due(b)[0]


async def test_a_style_you_chose_stays_until_you_give_it_back(styled):
    """§41.5: the choice is held against every run of hers. Without the hold,
    the next one would quietly swap out what you picked."""
    eng = styled.mind.blocks
    b = blocks.get(styled.vault, "affection-style")
    talk(styled.vault, styled.clock, [*DAY, "you make me laugh so much"] * 3)
    eng.set_state("affection-style", {"style": "reserved"})
    for lane in ("day", "night"):
        ok, why = eng.due(b, lane=lane)
        assert not ok and "you chose it" in why
    await styled.mind.tick()
    assert styled.style() == "reserved"

    res = eng.set_state("affection-style", {}, hold=False)
    assert res["journal"] == ["How she shows affection: you left it to me to choose"]
    assert styled.style() == "reserved"                   # until she next looks
    assert eng.due(b)[0]
    await styled.mind.tick()
    assert styled.style() == "playful"


async def test_choosing_the_style_she_is_at_while_she_thinks_still_wins(styled):
    """The value does not move, so only the hold says you touched it."""
    talk(styled.vault, styled.clock, ["you make me laugh so much"] * 6)
    eng = styled.mind.blocks
    styled.model.during = lambda: eng.set_state("affection-style", {"style": "as-written"})
    run = await eng.run(blocks.get(styled.vault, "affection-style"))
    assert run.stale and styled.style() == "as-written"


def test_putting_her_at_a_stage_of_an_arc_does_not_stop_the_arc(rig):
    talk(rig.vault, rig.clock, DAY * 7)
    rig.mind.blocks.set_state("slow-burn", {"stage": "friend"})
    assert rig.mind.blocks.due(block(rig))[0]
    with pytest.raises(ValueError, match="not a choice"):
        rig.mind.blocks.set_state("slow-burn", {"stage": "friend"}, hold=True)
