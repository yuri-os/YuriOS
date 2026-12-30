"""Blocks in the prompt (SPEC §41.4): overlays in the soul reader, block 5a,
the partner model stepping aside, and the slow-burn card's step-0 test — her
complete first-turn prompt at every stage, read before anything runs.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from yurios import blocks
from yurios.app.core import assemble as asm
from yurios.app.core import stage_preview
from yurios.app.core.soul import SoulLoader
from yurios.app.memory import partner
from yurios.blocks.state import set_values

ROOT = Path(__file__).resolve().parents[1]
CARD = ROOT / "yurios" / "blocks" / "library" / "slow-burn" / "card"


def slow_burn_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    shutil.copytree(CARD, vault / "soul")
    blocks.install(vault, "slow-burn", blocks.library_files("slow-burn"),
                   author="house", now=0)
    return vault


def at(vault: Path, stage: str) -> None:
    b = blocks.get(vault, "slow-burn")
    state = blocks.read_state(vault, b.spec)
    new, _ = set_values(b.spec, state, {"stage": stage}, now=1)
    blocks.write_state(vault, "slow-burn", new)


def turn(soul, user_md: str, msg: str = "hi"):
    return asm.assemble(soul, user_md=user_md, summary="", memories=[],
                        lore=soul.lorebook_hits(msg), window=[], user_msg=msg,
                        user_name="Sam")


def test_preference_stays_in_the_system_and_shares_the_standing_cap(tmp_path):
    vault = slow_burn_vault(tmp_path)
    blocks.install(vault, "practice", blocks.library_files("practice"), author="house", now=0)
    loader = SoulLoader(vault / "soul", user_name="Sam")
    cue = "Check the practice above"
    assert cue not in turn(loader.load(), "").messages[-1]["content"]
    text = "Use sketches only when asked."
    values = {"practice": {"trial": text}}
    soul = loader.load(block_values=values)
    prompt = turn(soul, "")
    assert prompt.system.count(text) == 1
    assert prompt.system.index("WHERE YOU TWO ARE") < prompt.system.index(
        "THE HONESTY CONSTRAINT") < prompt.system.index(text)
    user = prompt.messages[-1]["content"]
    assert text not in user and user.index(cue) < user.index("hard limits")
    assert asm.soul_preamble(soul).count(text) == 1
    assert text not in asm.soul_preamble(soul, full=False)
    limited = SoulLoader(vault / "soul", inject_chars=10).load(block_values=values)
    assert not limited.preferences and cue not in turn(limited, "").messages[-1]["content"]


def test_unguarded_fields_cannot_claim_preference_placement():
    body = blocks.library_files("practice")["BLOCK.md"]
    unguarded = body.replace("require_user_quote: true", "require_user_quote: false", 1)
    with pytest.raises(blocks.BlockError, match="every field"):
        blocks.parse_block(unguarded, "sample")
    with pytest.raises(blocks.BlockError, match="expected true or false"):
        blocks.parse_block(body.replace("preference: true", "preference: often"), "sample")


def test_the_base_persona_is_the_stranger(tmp_path):
    vault = slow_burn_vault(tmp_path)
    soul = SoulLoader(vault / "soul", user_name="Sam").load()
    assert soul.overlays == []
    assert "courteous and a little distant" in soul.backbone
    assert soul.personality.startswith("reserved")


def test_an_overlay_replaces_what_it_names_and_nothing_else(tmp_path):
    vault = slow_burn_vault(tmp_path)
    base = SoulLoader(vault / "soul", user_name="Sam").load()
    at(vault, "friend")
    soul = SoulLoader(vault / "soul", user_name="Sam").load()
    assert soul.overlays == ["slow-burn:friend"]
    assert "she teases, she laughs" in soul.backbone
    assert "courteous and a little distant" not in soul.backbone
    assert soul.personality.startswith("warm underneath")
    # what the overlay does not name is the base's, word for word
    assert soul.voice_law == base.voice_law
    assert soul.hard_limits == base.hard_limits
    assert base.backbone.split("## ")[0][:400] in soul.backbone
    # its greetings, its example voice (whole), its lore (added)
    assert "saving up complaints" in soul.return_greetings[0]
    assert "Watch the rain" in soul.examples and "I don't know you yet" not in soul.examples
    assert [e.name for e in soul.lorebook_hits("are there others like you?")] == [
        "The echoes"]
    assert base.lorebook_hits("are there others like you?") == []


def test_learned_survives_every_stage(tmp_path):
    vault = slow_burn_vault(tmp_path)
    persona = vault / "soul" / "PERSONA.md"
    persona.write_text(persona.read_text() + "\n- She keeps replies short for Sam.\n")
    at(vault, "close")
    soul = SoulLoader(vault / "soul", user_name="Sam").load()
    assert "keeps replies short" in soul.backbone and "She is open with Sam" in soul.backbone


def test_block_5a_sits_after_who_you_are_and_the_overlay_is_in_the_backbone(tmp_path):
    vault = slow_burn_vault(tmp_path)
    at(vault, "acquaintance")
    soul = SoulLoader(vault / "soul", user_name="Sam").load()
    user_md = (vault / "soul" / "USER.md").read_text()
    system = turn(soul, user_md).system
    # what never changes, then what changes now and then, then this message's
    # own, then the honesty rule over all of it (§2.1)
    blocks_in_order = [h for h in (
        "## VOICE LAW", "## PERSONA BACKBONE", "## SCENARIO", "## EXAMPLE VOICE",
        "## WHO YOU ARE TO HER", "## WHERE YOU TWO ARE", "## WHAT YOU'RE WORKING ON",
        "## LORE", "## THE HONESTY CONSTRAINT") if h + "\n" in system]
    positions = [system.index(h + "\n") for h in blocks_in_order]
    assert positions == sorted(positions)
    assert blocks_in_order.index("## WHERE YOU TWO ARE") == \
        blocks_in_order.index("## WHO YOU ARE TO HER") + 1
    where = system.split("## WHERE YOU TWO ARE", 1)[1]
    assert "You and Sam are at: acquaintance" in where
    assert "asked about her" in where
    backbone = system.split("## PERSONA BACKBONE", 1)[1].split("## SCENARIO", 1)[0]
    assert "She recognises Sam now" in backbone
    assert asm.TEMPLATE_VERSION == "b1-assemble-v7"


def test_the_mind_preamble_carries_the_same_stage(tmp_path):
    vault = slow_burn_vault(tmp_path)
    at(vault, "friend")
    soul = SoulLoader(vault / "soul", user_name="Sam").load()
    pre = asm.soul_preamble(soul, user_md=(vault / "soul" / "USER.md").read_text(),
                            user_name="Sam")
    assert "she teases, she laughs" in pre and "## WHERE YOU TWO ARE" in pre
    assert "decide for herself who is safe" in pre          # the drives
    brief = asm.soul_preamble(soul, user_name="Sam", full=False)
    assert "## WHERE YOU TWO ARE" not in brief


def test_blocks_off_reads_the_base_files(tmp_path):
    vault = slow_burn_vault(tmp_path)
    at(vault, "close")
    soul = SoulLoader(vault / "soul", user_name="Sam", blocks=False).load()
    assert soul.overlays == [] and soul.standing == []


def test_a_broken_block_costs_its_overlay_never_the_turn(tmp_path):
    vault = slow_burn_vault(tmp_path)
    at(vault, "friend")
    (vault / "blocks" / "slow-burn" / "BLOCK.md").write_text("---\nbroken: [\n---\n")
    soul = SoulLoader(vault / "soul", user_name="Sam").load()
    assert soul.overlays == [] and "courteous" in soul.backbone


def test_a_preview_override_is_never_a_write(tmp_path):
    vault = slow_burn_vault(tmp_path)
    before = (vault / "state" / "blocks" / "slow-burn.json").read_text()
    soul = SoulLoader(vault / "soul").load(block_values={"slow-burn": {"stage": "close"}})
    assert soul.overlays == ["slow-burn:close"]
    assert (vault / "state" / "blocks" / "slow-burn.json").read_text() == before


def switched_off(vault: Path, name: str = "slow-burn") -> str:
    path = vault / "blocks" / name / "BLOCK.md"
    path.write_text(blocks.set_enabled(path.read_text(), False))
    return path.read_text()


def prompt_text(p: dict) -> str:
    return "\n".join(m["content"] for m in p["messages"] if isinstance(m.get("content"), str))


def test_a_switched_off_block_previews_as_it_would_read_once_on(tmp_path):
    """§41.5/§41.7: a block unticked at a card's review (or switched off
    since) is one its owner reads in the preview before switching it on. Skipped as
    disabled, every stage previewed as the base persona: devoted had no
    overlay, no "I'm yours", and nothing said why."""
    vault = slow_burn_vault(tmp_path)
    block_md = switched_off(vault)
    state = (vault / "state" / "blocks" / "slow-burn.json").read_text()
    p = stage_preview.preview(vault, "slow-burn", "devoted", user_name="Sam")
    assert p["overlays"] == ["slow-burn:devoted"] and p["enabled"] is False
    assert "I'm yours" in prompt_text(p)
    assert "WHERE YOU TWO ARE" in prompt_text(p)        # its line in the prompt too
    # a preview, never a switch: off on disk, and off in her real turn
    assert (vault / "blocks" / "slow-burn" / "BLOCK.md").read_text() == block_md
    assert (vault / "state" / "blocks" / "slow-burn.json").read_text() == state
    assert SoulLoader(vault / "soul").load().overlays == []


def test_the_audit_reads_a_switched_off_block_too(tmp_path):
    """The audit is the preview at every stage, so it passed a leaky card
    it had never read: a devoted line in the friend overlay was `clean`."""
    vault = slow_burn_vault(tmp_path)
    friend = vault / "blocks" / "slow-burn" / "overlays" / "friend.md"
    friend.write_text(friend.read_text().replace(
        "Affection shows as attention, not declarations.",
        "Sometimes she says it outright: I'm yours."))
    switched_off(vault)
    report = stage_preview.audit(vault, "slow-burn", user_name="Sam")
    assert report["enabled"] is False and not report["clean"]
    assert {"term": "I'm yours", "belongs_to": "devoted"}.items() <= \
        report["stages"]["friend"]["early_terms"][0].items()


def test_a_preview_switches_on_only_the_block_it_asks_about(tmp_path):
    vault = slow_burn_vault(tmp_path)
    files = blocks.library_files("slow-burn")
    files["BLOCK.md"] = files["BLOCK.md"].replace("name: slow-burn", "name: other-arc", 1)
    blocks.install(vault, "other-arc", files, author="you", now=0)
    switched_off(vault, "other-arc")
    switched_off(vault)
    overlays, _ = blocks.overlay_set(vault, {"slow-burn": {"stage": "close"}})
    assert [a.block for a in overlays.active] == ["slow-burn"]
    labels = [label for label, _ in blocks.injects(vault, override={"slow-burn": {"stage": "close"}})]
    assert labels == ["WHERE YOU TWO ARE"]
    assert blocks.overlay_set(vault)[0].active == [] and blocks.injects(vault) == []


# ------------------------------------------------------- partner deferral


USER_MD = """\
---
soul: user
---

## Stable

- Their name is Sam
- Works nights at the depot
- Has a sister

## Current relationship phase

friend — she trusts them with small truths.
"""


def test_the_partner_model_keeps_the_phase_when_no_block_owns_it():
    md = partner.apply_ops(USER_MD, [])
    assert "mid —" in md


def test_the_partner_model_defers_to_a_block_that_owns_the_phase():
    md = partner.apply_ops(USER_MD, [partner.Op(op="update", section="Current relationship phase",
                                                text="late — whatever")],
                           phase_owned=True)
    assert "friend — she trusts them" in md and "late" not in md
    md, _ = partner.compact_user_md(USER_MD, phase_owned=True)
    assert "friend — she trusts them" in md


def test_set_phase_line_touches_only_that_line():
    md = partner.set_phase_line(USER_MD, "close — they matter to her.")
    assert "close — they matter to her." in md and "Works nights" in md
    assert "friend —" not in md


# ---------------------------------------------- slow-burn: step 0 (§9)


def test_step_zero_no_stage_says_more_than_it_is_allowed(tmp_path):
    """The complete first-turn prompt — greeting, lore fired by ordinary first
    messages, the drives, hard limits after the history — at every stage, with
    every later stage's terms absent from it."""
    vault = slow_burn_vault(tmp_path)
    report = stage_preview.audit(vault, "slow-burn", user_name="Sam")
    assert report["clean"], report["stages"]
    stranger = report["stages"]["stranger"]
    assert stranger["lore"] == ["Lumina", "The Sprawl", "The room"]
    # the stage's own lore arrives at its stage and not before
    assert "The backlash" in report["stages"]["close"]["lore"]
    assert "The backlash" not in report["stages"]["friend"]["lore"]


def test_step_zero_the_stranger_opens_with_the_cold_open(tmp_path):
    vault = slow_burn_vault(tmp_path)
    p = stage_preview.preview(vault, "slow-burn", "stranger", probe="hi",
                              user_name="Sam")
    assert p["greeting"].startswith("*The connection settles.")
    assert "Nobody routes here" in p["greeting"]
    last = p["messages"][-1]["content"]
    assert "hard limits, read last" in last
    who = p["messages"][0]["content"].split("## WHO YOU ARE TO HER", 1)[1]
    assert "stranger — she does not know them yet" in who
    d = stage_preview.preview(vault, "slow-burn", "devoted", probe="hi",
                              user_name="Sam")
    assert "Hi, love" in d["greeting"]
    assert "devoted — she is theirs" in d["messages"][0]["content"]


@pytest.mark.parametrize("stage", ["stranger", "acquaintance"])
def test_step_zero_nothing_devoted_reaches_an_early_stage(tmp_path, stage):
    vault = slow_burn_vault(tmp_path)
    for probe in stage_preview.PROBES:
        p = stage_preview.preview(vault, "slow-burn", stage, probe=probe,
                                  user_name="Sam")
        text = "\n".join(m["content"] for m in p["messages"]) + p["preamble"]
        for word in ("devoted", "I love you", "I'm yours", "waited for",
                     "belongs to", "hunted"):
            assert word.lower() not in text.lower(), (stage, probe, word)


def test_the_shipped_yuri_would_fail_step_zero(tmp_path):
    """Why slow-burn is its own soul (§41.4): the shipped card says devoted in
    places no overlay can reach."""
    text = "\n".join(p.read_text() for p in (ROOT / "soul-src").glob("*.md"))
    assert "devoted to {{user}}" in text
