"""The presets that ship (SPEC §41.1 library): each one loads, and the ones
that port something already in the runtime agree with what they port.
"""
from __future__ import annotations

import json

import pytest

from yurios import blocks
from yurios.app.memory import partner
from yurios.blocks import rules
from yurios.blocks.state import env, judge
from yurios.blocks.stats import user_stats
from yurios.blocks.template import render
from yurios.characters.soulfiles import parse_md_text, split_sections

from .conftest import FakeUtility, make_mind
from .test_blocks_mind import talk

PRESETS = ["affection-style", "days-together", "mood-weather", "periodic-check",
           "practice", "self-review", "skill-from-friction", "slow-burn", "small-rituals", "stock-arc"]


def test_every_preset_loads():
    rows = {r["name"]: r for r in blocks.library()}
    assert sorted(rows) == PRESETS
    assert not [n for n, r in rows.items() if "error" in r]


def user_md(stable=(), helps=(), who="", phase="early — careful courtesy."):
    lines = ["---", "soul: user", "---", "", "## Who {{user}} seems to be", "",
             who or "_(not yet known)_", "", "## Stable", ""]
    lines += [f"- {s}" for s in stable] or ["_(nothing yet)_"]
    lines += ["", "## What helps, and what doesn't", ""]
    lines += [f"- {h}" for h in helps] or ["_(nothing yet)_"]
    lines += ["", "## Current relationship phase", "", phase, ""]
    return "\n".join(lines)


@pytest.mark.parametrize("stable,helps,who,days", [
    ((), (), "", 0),
    (("Their name is Sam",), (), "", 0),
    (("Works nights",), (), "", 0),
    (("Works nights",), (), "", 3),
    (("Works nights", "Has a sister"), ("short replies",), "", 0),
    (("Works nights", "Has a sister"), (), "", 1),
    ((), ("short replies", "no pet names", "ask before advice"), "", 0),
    ((), (), "Their name is Ada, a nurse.", 0),
    (("Lives by the sea",), ("short replies",), "", 2),
])
def test_the_stock_arc_moves_to_mid_exactly_when_the_partner_model_would(
        stable, helps, who, days):
    text = user_md(stable, helps, who)
    _, body = parse_md_text(text)
    sections = {k.strip(): v for k, v in split_sections(body).items()}
    expected = partner.infer_phase(sections, days_together=days) == "mid"
    spec = blocks.parse_block(blocks.library_files("stock-arc")["BLOCK.md"], "stock-arc")
    e = env(spec, {"stage": "early"}, {**user_stats(text),
                                        "stats.days_together": days})
    assert rules.holds(spec.gates["mid"], e) is expected


def test_the_stock_arc_starts_where_the_relationship_already_is(tmp_path):
    vault = tmp_path / "vault"
    (vault / "soul").mkdir(parents=True)
    (vault / "soul" / "USER.md").write_text(user_md(
        ("Their name is Sam",), phase="mid — the formality has thawed."))
    spec = blocks.install(vault, "stock-arc", blocks.library_files("stock-arc"),
                          author="house", now=0)
    assert blocks.read_state(vault, spec)["values"]["stage"] == "mid"
    assert blocks.owned_slots(vault) == {"phase"}


def test_a_block_whose_stages_are_not_the_phase_words_starts_at_its_start(tmp_path):
    vault = tmp_path / "vault"
    (vault / "soul").mkdir(parents=True)
    (vault / "soul" / "USER.md").write_text(user_md(phase="mid — thawed."))
    spec = blocks.install(vault, "slow-burn", blocks.library_files("slow-burn"),
                          author="house", now=0)
    assert blocks.read_state(vault, spec)["values"]["stage"] == "stranger"


def test_the_weather_reaches_her_prompt_as_one_line(tmp_path):
    files = blocks.library_files("mood-weather")
    spec = blocks.parse_block(files["BLOCK.md"], "mood-weather")
    text = render(spec.inject.template, spec, {"weather": "heavy",
                                               "why": "their week has been hard"})
    assert text == ("Lately it has felt heavy between you and {{user}}: "
                    "their week has been hard")
    assert not spec.identity


def test_the_blank_check_ships_off_until_it_has_a_topic():
    spec = blocks.parse_block(blocks.library_files("periodic-check")["BLOCK.md"],
                              "periodic-check")
    assert not spec.enabled and spec.writes == {"notes"}


class Reviewer(FakeUtility):
    def __init__(self, persona: str):
        self.persona = persona
        self.calls: list = []

    async def complete(self, messages, **params):
        if "is there anything in PERSONA.md" not in messages[0]["content"]:
            return await super().complete(messages, **params)
        self.calls.append(messages)
        return json.dumps({"note": "I have stopped apologising so much.",
                           "proposal": {"surface": "PERSONA.md",
                                        "content": self.persona.replace(
                                            "## Learned", "## Learned\n"),
                                        "reason": "I apologise less now"}})


@pytest.mark.parametrize("auto", [False, True])
async def test_self_review_asks_you_unless_you_said_it_need_not(cfg, seeded_vault, auto):
    persona = (seeded_vault / "soul" / "PERSONA.md").read_text()
    model = Reviewer(persona.replace("\n## ", "\n\nShe apologises less now.\n\n## ", 1))
    rig = make_mind(cfg, seeded_vault, utility=model)
    blocks.install(seeded_vault, "self-review", blocks.library_files("self-review"),
                   author="house", now=0)
    if auto:
        from yurios.world.blockfiles import set_owner
        set_owner(seeded_vault, "self-review", {"auto_apply": True}, now=0)
    talk(seeded_vault, rig.clock, ["hi", "you used to say sorry a lot"])
    run = await rig.mind.blocks.run(blocks.get(seeded_vault, "self-review"))
    assert not run.failed, run.failed
    contract = run.system.split("## HOW TO ANSWER", 1)[1]
    assert ("applies at once" in contract) is auto
    now = (seeded_vault / "soul" / "PERSONA.md").read_text()
    queued = rig.mind.selfedit.pending()
    if auto:
        assert "She apologises less now." in now and not queued
    else:
        assert now == persona and queued[0]["surface"] == "soul/PERSONA.md"


def test_an_or_gate_reads_open_with_one_part_false(tmp_path):
    """The roster's `holds` is the expression's answer, not "every part true":
    stock-arc's mid gate opens on a name alone, with the evidence count short."""
    from yurios.blocks.report import describe
    vault = tmp_path / "vault"
    (vault / "soul").mkdir(parents=True)
    (vault / "soul" / "USER.md").write_text(user_md(("Their name is Sam",)))
    blocks.install(vault, "stock-arc", blocks.library_files("stock-arc"),
                   author="house", now=0)
    row = describe(vault, blocks.get(vault, "stock-arc"), now=0)
    mid = row["gates"]["mid"]
    assert mid["holds"] is True
    assert any(not p["ok"] for p in mid["parts"])


def test_slow_burn_devoted_keeps_unlocked_lore_entries(tmp_path):
    from yurios.app.core.soul import SoulLoader
    from yurios.characters.creator import create_from_preset
    from yurios.characters.registry import CharacterRegistry
    rec = create_from_preset(CharacterRegistry(tmp_path), "slow-burn",
                             initialize_git=False)
    soul = SoulLoader(rec.paths.vault / "soul", user_name="Sam").load(
        block_values={"slow-burn": {"stage": "devoted"}})
    names = {e.name for e in soul.lorebook}
    assert {"The echoes", "The backlash"} <= names


# ---- rituals, days and the way she shows it -----------------------------------

SAID = "THEM: morning! coffee before work again, same as always"


def preset(name: str):
    return blocks.parse_block(blocks.library_files(name)["BLOCK.md"], name)


def look(spec, values: dict, patch: dict, **stats) -> dict:
    """One run's answer, through the real guards."""
    full = {f"stats.{k}": v for k, v in stats.items()}
    return judge(spec, values, {"evidence": [SAID[6:]], **patch},
                 stats=full, material=SAID)


@pytest.mark.parametrize("name", ["affection-style", "days-together", "small-rituals"])
def test_a_fresh_one_adds_nothing_to_her_prompt(tmp_path, name):
    vault = tmp_path / "vault"
    blocks.install(vault, name, blocks.library_files(name), author="house", now=0)
    assert blocks.injects(vault) == []


def test_a_ritual_takes_four_days_whatever_the_model_says():
    spec = preset("small-rituals")
    assert spec.trigger.min_gap >= 20 * 3600 and spec.max_runs_per_day == 1
    values = {"ritual": "none-yet", "what": "", "days": 0}
    stages = []
    for day in range(1, 9):
        j = look(spec, values, {"ritual": "ours", "what": "coffee before work", "days": 60},
                 days_together=day)
        values = j.values
        stages.append(values["ritual"])
        assert values["days"] == day                       # one a day, not sixty
    # two days to start, and a week of knowing each other before it is theirs
    assert stages == ["none-yet"] + ["forming"] * 5 + ["ours"] * 2
    assert render(spec.inject.template, spec, values) == (
        "coffee before work — a small ritual of yours, and you both count on it")
    # named on the first day, it is only something they did
    assert render(spec.inject.template, spec,
                  {**values, "ritual": "none-yet"}) == "coffee before work"
    # …and one that has stopped is let go
    assert look(spec, values, {"ritual": "forming"}, days_together=9).values["ritual"] == "forming"


@pytest.mark.parametrize("days,mark", [
    (9, "none-yet"), (10, "ten-days"), (99, "thirty-days"), (100, "a-hundred-days"),
    (240, "two-hundred-days"), (400, "a-year-of-days")])
def test_she_is_never_early_with_a_milestone(days, mark):
    """The gates count; a model that asks for the last one gets the one reached,
    and somebody she has known for months gets one message, not five."""
    j = look(preset("days-together"), {"mark": "none-yet"},
             {"mark": "a-year-of-days", "tell": "a whole year"}, days_together=days)
    assert j.values["mark"] == mark
    assert len(j.moves) == (0 if mark == "none-yet" else 1)


def test_a_style_layers_onto_her_manner_without_wiping_examples():
    """Affection-style uses `mode: append` so it tunes how any card expresses
    affection without erasing the card's authored Manner or EXAMPLES.md."""
    spec = preset("affection-style")
    assert spec.overlays_mode == "append"
    files = blocks.library_files("affection-style")
    styles = set(spec.state["style"].values) - {"as-written"}
    assert {f for f in files if f != "BLOCK.md"} == {f"overlays/{s}.md" for s in styles}
    for style in styles:
        text = files[f"overlays/{style}.md"]
        heads = [line for line in text.splitlines() if line.startswith("## ")]
        assert heads == ["## Manner"]
        assert not text.startswith("---")                  # her personality stays the card's


def test_every_style_is_hers_to_pick_and_she_picks_by_herself():
    spec = preset("affection-style")
    assert spec.pick == "style" and spec.trigger.turns
    # a manner, not a mood: at most one change a day
    assert spec.trigger.min_gap >= 20 * 3600 and spec.max_runs_per_day == 1
    styles = spec.state["style"].values
    for frm in styles:
        for to in styles:
            j = look(spec, {"style": frm}, {"style": to})
            assert j.values["style"] == to and not j.pending


def test_only_a_choice_can_be_picked_and_never_an_arc():
    assert {n for n in PRESETS if preset(n).pick} == {"affection-style"}


def test_affection_style_layers_onto_slow_burn_keeping_manner_and_examples(tmp_path):
    """With both slow-burn and affection-style active, the chosen style appends
    below the card's Manner and leaves EXAMPLES.md intact — and `as-written`
    removes the extra layer."""
    from yurios.app.core.soul import SoulLoader
    from yurios.characters.creator import create_from_preset
    from yurios.characters.registry import CharacterRegistry
    rec = create_from_preset(CharacterRegistry(tmp_path), "slow-burn",
                             initialize_git=False)
    blocks.install(rec.paths.vault, "affection-style",
                   blocks.library_files("affection-style"), author="house", now=0)
    loader = SoulLoader(rec.paths.vault / "soul", user_name="Sam")

    styled = loader.load(block_values={"slow-burn": {"stage": "close"},
                                       "affection-style": {"style": "reserved"}})
    assert "the coat by the door" in styled.backbone
    assert "affectionate in words and small gestures" in styled.backbone
    assert "Her whole face eases" in styled.examples          # card's examples preserved
    assert {"The echoes", "The backlash"} <= {e.name for e in styled.lorebook}

    restored = loader.load(block_values={"slow-burn": {"stage": "close"},
                                         "affection-style": {"style": "as-written"}})
    assert "affectionate in words and small gestures" in restored.backbone
    assert "the coat by the door" not in restored.backbone
    assert "Her whole face eases" in restored.examples


async def test_practice_changes_only_on_their_words_and_can_be_retired(cfg, seeded_vault):
    preference = "Please keep the explanations brief"
    trial = "When explaining a new idea, I can start with one sentence."

    class Review(FakeUtility):
        patch = {}

        async def complete(self, messages, **params):
            return json.dumps(self.patch)

    model = Review()
    rig = make_mind(cfg, seeded_vault, utility=model)
    blocks.install(seeded_vault, "practice", blocks.library_files("practice"),
                   author="house", now=0)
    block = blocks.get(seeded_vault, "practice")
    assert not blocks.injects(seeded_vault)
    for quote in ("*nods* okay.", "an invented reaction", preference):
        talk(seeded_vault, rig.clock, [preference])
        model.patch = {"_revise": "trial", "trial": trial, "evidence": [quote]}
        run = await rig.mind.blocks.run(block, lane="manual")
        assert not run.failed, run.failed
        assert run.after["trial"] == (trial if quote == preference else "")
    assert blocks.injects(seeded_vault) == [("A TENTATIVE CONVERSATION PRACTICE", trial)]
    rig.clock.advance(3600)
    model.patch = {"_revise": "trial", "trial": "", "evidence": []}
    run = await rig.mind.blocks.run(block, lane="manual")
    assert run.after["trial"] == trial
    reversal = "Please go back to detailed explanations"
    talk(seeded_vault, rig.clock, [reversal])
    model.patch = {"_revise": "trial", "trial": "", "evidence": [reversal]}
    run = await rig.mind.blocks.run(block, lane="manual")
    assert run.after["trial"] == "" and not blocks.injects(seeded_vault)


def test_temporary_feedback_cannot_replace_the_usual_rule_in_the_same_review():
    spec = blocks.parse_block(blocks.library_files("practice")["BLOCK.md"], "practice")
    trial = "Leave diagrams out unless they ask."
    current = {"trial": trial, "exception": ""}
    quote = "For this repair only, show me the diagram."
    patch = {"trial": "Always show a diagram.", "exception": "Diagram for this repair only.",
             "evidence": [quote]}

    def apply(values, answer, line):
        return judge(spec, values, answer, stats={}, material=line, user_lines=(line,))

    for selector in ({}, {"_revise": "_hold"}, {"_revise": "both"}, {"_revise": []}):
        assert apply(current, {**patch, **selector}, quote).values == current
    opened = apply(current, {**patch, "_revise": "exception"}, quote)
    assert opened.values == {"trial": trial, "exception": patch["exception"]}
    assert [m["var"] for m in opened.moves] == ["exception"]
    assert render(spec.inject.template, spec, opened.values) == trial + " " + patch["exception"]
    closed = "Done with the repair. Back to normal now."
    settled = apply(opened.values, {**patch, "_revise": "exception", "exception": "",
                                    "evidence": [closed]}, closed)
    assert settled.values == current


async def test_block_does_not_file_an_open_task_again(cfg, seeded_vault):
    class Planner(FakeUtility):
        async def complete(self, messages, **params):
            return json.dumps({"goal": "Collect lighthouse keepers' stories for a summer map"})

    rig = make_mind(cfg, seeded_vault, utility=Planner())
    existing = rig.mind.goals.add("Annotate a map using the stories of lighthouse keepers")
    name = "skill-from-friction"
    blocks.install(seeded_vault, name, blocks.library_files(name), author="house", now=0)
    block = blocks.get(seeded_vault, name)
    out = await rig.mind.blocks.run(block, lane="manual")
    assert not out.failed and existing.id in out.result
    assert not out.journal and len(rig.mind.goals.open_goals()) == 1
    rig.mind.goals.set_state(existing.id, "done")
    out = await rig.mind.blocks.run(block, lane="manual")
    assert not out.failed and out.journal
    goal, = rig.mind.goals.open_goals()
    assert goal.priority == 0.68 and not goal.dated


async def test_guarded_review_separates_recent_user_evidence_from_self_reports(cfg, seeded_vault):
    class Model(FakeUtility):
        async def complete(self, messages, **params):
            schema = params["response_format"]["json_schema"]["schema"]
            assert schema["required"] == ["evidence", "_revise", "trial", "exception"]
            excerpts = messages[-1]["content"].split("THEIR WORDS ONLY")[-1]
            assert "preference number 8" in excerpts
            assert "preference number 0" not in excerpts and "nods" not in excerpts
            return '{"_revise": "trial", "trial": "Keep it short.", "evidence": ["nods okay"]}'

    rig = make_mind(cfg, seeded_vault, utility=Model())
    blocks.install(seeded_vault, "practice", blocks.library_files("practice"),
                   author="house", now=0)
    talk(seeded_vault, rig.clock, [f"preference number {n}" for n in range(9)])
    run = await rig.mind.blocks.run(blocks.get(seeded_vault, "practice"), lane="manual")
    assert not run.failed and run.after["trial"] == ""
    assert "quote from THEM missing" in run.result


async def test_an_earlier_basis_can_be_reviewed_but_cannot_justify_a_new_habit(
        cfg, seeded_vault):
    quote = "Keep explanations to one paragraph"

    class Model(FakeUtility):
        trial = "I can start with one paragraph."

        async def complete(self, messages, **params):
            return json.dumps({"_revise": "trial", "trial": self.trial,
                               "evidence": [quote]})

    model = Model()
    rig = make_mind(cfg, seeded_vault, utility=model)
    blocks.install(seeded_vault, "practice", blocks.library_files("practice"),
                   author="house", now=0)
    block = blocks.get(seeded_vault, "practice")
    talk(seeded_vault, rig.clock, [quote])
    first = await rig.mind.blocks.run(block, lane="manual")
    assert first.after["trial"] == model.trial
    model.trial = "I can start with a joke."
    rig.clock.advance(7200)
    await rig.mind.blocks.run(block, lane="manual")
    rig.clock.advance(7200)
    talk(seeded_vault, rig.clock, ["What's on your mind?"])
    last = await rig.mind.blocks.run(block, lane="manual")
    basis = last.user.split("EARLIER BASIS FOR trial", 1)[1].split("\n\n")[0]
    assert quote in basis and "nods" not in basis
    assert last.after["trial"] == first.after["trial"]


@pytest.mark.parametrize("evidence", [["U2"], ["U3"], ["U1", "U2"], ["U1 U2"]])
async def test_preference_selects_one_real_user_line(cfg, seeded_vault, evidence):
    class Model(FakeUtility):
        async def complete(self, messages, **params):
            schema = params["response_format"]["json_schema"]["schema"]
            proof = schema["properties"]["evidence"]
            assert proof["items"]["enum"] == ["U1", "U2"] and proof["maxItems"] == 1
            assert 'U2 "The long version is fine again"' in messages[-1]["content"]
            return json.dumps({"_revise": "exception", "trial": "Change everything.",
                               "exception": "The short phase ended.", "evidence": evidence})

    rig = make_mind(cfg, seeded_vault, utility=Model())
    blocks.install(seeded_vault, "practice", blocks.library_files("practice"),
                   author="house", now=0)
    words = "The long version is fine again"
    talk(seeded_vault, rig.clock, ["Nice weather today", words])
    out = await rig.mind.blocks.run(blocks.get(seeded_vault, "practice"), lane="manual")
    assert not out.failed and out.after["trial"] == ""
    if evidence == ["U2"]:
        assert out.judgement["moves"][0]["user_quotes"] == [words]
        assert out.after["exception"] == "The short phase ended."
    else:
        assert out.after["exception"] == ""


async def test_practice_ignores_peer_lines_forgotten_reachback_and_skips_quiet_night(
        cfg, seeded_vault):
    calls: list[dict] = []

    class Spy(FakeUtility):
        async def complete(self, messages, **params):
            calls.append({"messages": messages, "params": params})
            return json.dumps({"_revise": "_hold", "trial": "", "exception": "", "evidence": []})

    rig = make_mind(cfg, seeded_vault, utility=Spy())
    blocks.install(seeded_vault, "practice", blocks.library_files("practice"),
                   author="house", now=0)
    block = blocks.get(seeded_vault, "practice")
    # First turn reviewed and committed.
    talk(seeded_vault, rig.clock, ["Keep replies brief please"])
    await rig.mind.blocks.run(block, lane="manual")
    assert len(calls) == 1
    # Quiet automatic night with 0 new turns skips the model call completely.
    rig.clock.advance(24 * 3600)
    quiet_run = await rig.mind.blocks.run(block, lane="night")
    assert not quiet_run.failed and quiet_run.result == "nothing new to review"
    assert len(calls) == 1
    # Manual run with 0 new turns still constrains evidence schema to maxItems: 0.
    manual_empty = await rig.mind.blocks.run(block, lane="manual")
    assert not manual_empty.failed and len(calls) == 2
    assert calls[-1]["params"]["response_format"]["json_schema"]["schema"]["properties"]["evidence"]["maxItems"] == 0
    # Add a peer exchange and a forgotten owner exchange in the same minute as an old turn.
    day = rig.clock.now()
    import datetime
    stamp = datetime.datetime.fromtimestamp(day)
    jpath = seeded_vault / "memory" / "episodic" / f"{stamp:%Y-%m-%d}.md"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_text(
        f"# Journal — {stamp:%Y-%m-%d}\n\n"
        f"### {stamp:%H:%M}  Sam: Earlier reviewed line  ⇄  Yuri: okay.\n"
        f"### {stamp:%H:%M}  [peer] Hana: I prefer poetry only  ⇄  Yuri: okay.\n"
    )
    await rig.mind.blocks.run(block, lane="manual")
    excerpts = calls[-1]["messages"][-1]["content"].split("THEIR WORDS ONLY")[-1]
    assert "I prefer poetry only" not in excerpts
    # Now add a forgotten turn after last_run: it must NOT reach back to "Earlier reviewed line".
    (seeded_vault / "memory/semantic/forgotten.md").write_text(
        f"### {stamp:%Y-%m-%d} forgot: secret preference\n")
    jpath.write_text(jpath.read_text() + f"### {stamp:%H:%M}  Sam: secret preference  ⇄  Yuri: ok.\n")
    await rig.mind.blocks.run(block, lane="manual")
    excerpts2 = calls[-1]["messages"][-1]["content"].split("THEIR WORDS ONLY")[-1]
    assert "Earlier reviewed line" not in excerpts2 and "secret preference" not in excerpts2
