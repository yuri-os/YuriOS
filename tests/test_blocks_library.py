"""The presets that ship (SPEC §41.1 library): each one loads, and the ones
that port something already in the runtime agree with what they port.
"""
from __future__ import annotations

import json

import pytest

from yurios import blocks
from yurios.app.memory import partner
from yurios.blocks import rules
from yurios.blocks.state import env
from yurios.blocks.stats import user_stats
from yurios.blocks.template import render
from yurios.characters.soulfiles import parse_md_text, split_sections

from .conftest import FakeUtility, make_mind
from .test_blocks_mind import talk

PRESETS = ["mood-weather", "periodic-check", "self-review", "skill-from-friction",
           "slow-burn", "stock-arc"]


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
