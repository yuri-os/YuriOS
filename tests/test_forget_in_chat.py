"""Asking her in the chat to forget something (SPEC §6.7, §42.4).

25 Dec, live: "forget what I told you about my sister" took the line out of
USER.md and left everything else. The conversation that taught it was in the very
next prompt, and four minutes later she filed "Save the fact that the user's
sister Ines lives in Lisbon" as a goal, from her own promise to remember it.
"""
from __future__ import annotations

import pytest

from tests.conftest import FakeEmbedder
from yurios.app import vaultgit
from yurios.app.memory import partner, policy as gov
from yurios.app.memory.store import FileMemoryStore, Record

from .conftest import make_mind
from .test_partner import ScriptedUtility, ops_json

CLAIM = "Sister is called Ines; she lives in Lisbon."
TOLD = Record("s", 1, "Please remember: my sister is called Ines and she lives in Lisbon.",
              "Ines. Lisbon. I've got that, I'll keep it safe.")
ASKED = Record("s", 3, "Forget what I told you about my sister, please.",
               "Of course. Sister Ines, Lisbon: I'm not keeping that.")


@pytest.fixture
def told(tmp_path):
    async def build(forget_confidence=0.4):
        vaultgit.ensure_repo(tmp_path)
        store = FileMemoryStore(tmp_path, FakeEmbedder(), embed_dim=32)
        store.utility = ScriptedUtility(
            ops_json(dict(section="Don't forget", text=CLAIM, confidence=1, basis="stated")),
            ops_json(), ops_json(dict(section="Don't forget", text=CLAIM, op="remove",
                                      confidence=forget_confidence)))
        await store.remember(TOLD)
        await store.remember(Record("s", 2, "Mika the cat is asleep on the sofa again.", "Good."))
        vaultgit.atomic_write(store.facts_path, "# Facts\n\n"
                              "- (2026-12-24) The sister, Ines, lives in Lisbon now.\n"
                              "- (2026-12-24) Has a cat called Mika.\n")
        vaultgit.atomic_write(tmp_path / "memory/summary.md",
                              "They talked about rain. His sister Ines lives in Lisbon. "
                              "Mika slept.\n")
        return store
    return build


async def test_it_is_gone_from_everything_she_is_shown(told):
    store = await told()                                # 0.4: asked for, so not held
    assert CLAIM in store.read_user_md()
    await store.remember(ASKED)

    assert "Ines" not in store.read_user_md() + store.facts_path.read_text()
    assert store.read_summary().strip() == "They talked about rain. Mika slept."
    assert not [m.text for m in store.recall("where does my sister Ines live?", k=6)
                if "Lisbon" in m.text]
    window = [dict(role=r, content=t) for rec in (TOLD, ASKED)
              for r, t in (("user", rec.user_msg), ("assistant", rec.reply))]
    # what they asked stays: only the words that carried it go
    assert store.prompt_history(window) == [dict(role="user", content=ASKED.user_msg)]
    # …and what they did not ask about is untouched
    assert "Mika" in store.facts_path.read_text()
    assert [m for m in store.recall("Mika the cat", k=6) if "sofa" in m.text]


async def test_it_can_be_told_again_in_other_words(told):
    store = await told()
    await store.remember(ASKED)
    store.utility = ScriptedUtility(ops_json(
        dict(section="Stable", text="Sister Ines moved to Porto.", confidence=1)))
    await store.remember(Record("s", 4, "My sister Ines moved to Porto last week.", "Porto!"))
    assert "Porto" in store.read_user_md()


async def test_an_ordinary_correction_is_not_a_forgetting(told):
    store = await told(forget_confidence=1)
    await store.remember(Record("s", 3, "My sister isn't in Lisbon any more, by the way.", "Oh?"))
    assert CLAIM not in store.read_user_md()
    assert gov.ledger(store.vault)["history"] == []


@pytest.mark.parametrize("said, asked", [
    ("forget what I told you about my sister", True), ("Can you forget that I smoke?", True),
    ("ok, forget my old address please", True), ("Please just forget about Tom.", True),
    ("delete that from your memory", True), ("stop remembering my birthday", True),
    ("forget it", False), ("Forget about it.", False), ("don't forget to eat", False),
    ("I forget things all the time", False), ("never forget me", False),
    ("don't let me forget to call Ana", False),
    ("Forget the rain, I quit my job at Acme", False),
    ("Forget dinner, let's order pizza", False),
    ("Just forget that", False),
    ("Forget about dinner, let's order out", False)])
def test_what_counts_as_asking(said, asked):
    assert partner.asks_to_forget(said) is asked


async def test_let_go_of_forgotten_tolerates_legacy_goals_and_malformed_dates(
        cfg, seeded_vault):
    """A legacy goal with empty `created` or a malformed ledger date must not
    crash the tick or skip abandoning matching goals."""
    rig = make_mind(cfg, seeded_vault)
    legacy = rig.mind.goals.add("Save the fact that the user's sister Ines lives in Lisbon",
                                provenance="promise:her-own-words")
    # Simulate a legacy row whose `created` timestamp is blank.
    raw_goals = rig.mind.vault.read("goals.md")
    rig.mind.vault.write("goals.md", raw_goals.replace(f" | created: {legacy.created}", ""))
    assert rig.mind.goals.get(legacy.id).created == ""
    rig.clock.advance(60)
    from datetime import datetime
    gov.save(rig.mind.vault.vault, {"version": 1, "sources": {}, "timed": [], "history": [
        dict(id="bad", fingerprint="", action="forget", old="x", target="", retired=["x"],
             date="not-a-date", hashes=[], replacement=""),
        dict(id="f", fingerprint="", action="forget", old=CLAIM, target="", retired=[CLAIM],
             date=datetime.fromtimestamp(rig.clock.now()).astimezone().isoformat(timespec="seconds"),
             hashes=[], replacement="")]})
    await rig.mind.tick()
    assert rig.mind.goals.get(legacy.id).state == "abandoned"


async def test_her_promise_to_remember_it_is_let_go(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    kept = rig.mind.goals.add("Water the plant on the sill", provenance="promise:her-own-words")
    owed = rig.mind.goals.add("Save the fact that the user's sister Ines lives in Lisbon",
                              provenance="promise:her-own-words")
    rig.mind.promise_reviews.append({
        "signal_id": "x", "user_text": TOLD.user_msg, "reply": TOLD.reply, "attempts": 0,
        "tool_outcomes": [], "candidates": [{"index": 0, "text": "keep it safe", "start": 0,
                                             "provenance": "promise:her-own-words",
                                             "source": "I'll keep it safe", "confidence": "soft"}]})
    rig.clock.advance(60)
    from datetime import datetime
    gov.save(rig.mind.vault.vault, {"version": 1, "sources": {}, "timed": [], "history": [dict(
        id="f", fingerprint="", action="forget", old=CLAIM, target="", retired=[CLAIM],
        date=datetime.fromtimestamp(rig.clock.now()).astimezone().isoformat(timespec="seconds"),
        hashes=gov.hashes(TOLD.user_msg, TOLD.reply), replacement="")]})
    for _ in range(3):
        await rig.mind.tick()
        rig.clock.advance(20)
    assert rig.mind.goals.get(owed.id).state == "abandoned"
    assert rig.mind.goals.get(kept.id).state != "abandoned"
    assert rig.mind.promise_reviews == []
    assert not [g for g in rig.mind.goals.open_goals() if "Lisbon" in g.text or "safe" in g.text]
    rig.clock.advance(60)                                # told anew, it is a new thing
    again = rig.mind.goals.add("Tell the user their sister Ines, who lives in Lisbon, called")
    await rig.mind.tick()
    assert rig.mind.goals.get(again.id).state != "abandoned"
