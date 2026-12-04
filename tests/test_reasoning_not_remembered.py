"""Her reasoning pass is the corpus's, and nothing else's (SPEC §2.1, §2.6).

From 1 Dec 2026 YuriCore reasoned before every reply, and the pass went with
the reply into her window, her journal, her memory and the partner extraction —
remembered and filed as if she had said it. And the window lost more than it
gained: YuriCore's template drops a past reply's reasoning by keeping what
follows its *last* `</think>`, so a turn that read a note came back next turn
as a reply with no read in it.

These drive the real ToolBrain through a two-pass tool turn and read the files.
"""
from __future__ import annotations

from yurios.mind.util import jsonl_tail
from yurios.world.tools.fakes import FakeToolRunner

from .conftest import ScriptedChat, collect, make_mind

ASK = "read me your note"
PASSES = [
    ["<think>\nHe wants the note. ", "Read it first.\n</think>\n\n",
     "One sec. ", '[[read_note {"path": "diary/today.md"}]]'],
    ["<think>\nGot it. Say it plainly.\n</think>\n\n", "It says the rain stopped."],
]


async def _turn(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault, chat=ScriptedChat(PASSES),
                    tools=FakeToolRunner(results={"read_note": {
                        "path": "diary/today.md", "text": "the rain stopped"}}))
    brain = rig.mind.brain
    session = brain.resolve_session(None)
    with brain.turn_context(channel="text", session_id=session):
        reply = "".join(await collect(brain.stream_reply(session, ASK)))
        await brain.persist(session, ASK, reply)
    return brain, session


def _journal(seeded_vault) -> str:
    days = sorted((seeded_vault / "memory" / "episodic").glob("*.md"))
    return days[-1].read_text(encoding="utf-8")


async def test_the_corpus_keeps_the_pass_and_her_memory_keeps_what_she_said(
        cfg, seeded_vault):
    brain, session = await _turn(cfg, seeded_vault)

    corpus = jsonl_tail(seeded_vault.parent / "corpus" / "turns.jsonl", 5)[-1]
    assert corpus["completion"].count("<think>") == 2, "the training record is whole"

    said = brain.state.sessions.window(session, 10)[-1]
    assert said["role"] == "assistant"
    assert "<think>" not in said["content"] and "</think>" not in said["content"]
    # …and what the template used to cut away is still there
    assert '[[read_note {"path": "diary/today.md"}]]' in said["content"]
    assert "[[read_note → " in said["content"]
    assert said["content"].startswith("One sec.")
    assert said["content"].endswith("It says the rain stopped.")

    line = [ln for ln in _journal(seeded_vault).splitlines() if ASK in ln][-1]
    assert "think>" not in line and "He wants the note" not in line
    assert "It says the rain stopped." in line


async def test_a_reply_picked_back_from_before_the_fix_is_remembered_without_it(
        cfg, seeded_vault):
    """§39.3: picking an earlier reply re-files the journal line under it, and a
    reply kept from 1 to 3 Dec 2026 still carries its pass."""
    brain, session = await _turn(cfg, seeded_vault)

    await brain.refile(session, ASK,
                       "<think>\nOld reasoning.\n</think>\n\nAn older reply.")

    line = [ln for ln in _journal(seeded_vault).splitlines() if ASK in ln][-1]
    assert line.endswith("An older reply.")
    assert "Old reasoning" not in line
