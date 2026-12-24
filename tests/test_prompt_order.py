"""The order her prompt is read in (SPEC §2.1).

A local model's context can be kept only as a prefix (§2.4), and YuriCore's
only as one that is extended, so where a block sits decides what a turn reads
again. These pin the layout — what never changes, what changes now and then,
what this message brought, the honesty rule over all of it, what holds for
this reply — and the points the provider keeps the context at.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from yurios.app.core import assemble as asm
from yurios.app.core.soul import LoreEntry, Soul
from yurios.app.memory.store import Memory


@dataclass
class Chunk:
    text: str
    doc: str = "tea.md"
    span: str = "chars 0-80"

    @property
    def citation(self) -> str:
        return f"{self.doc} ({self.span})"


def soul(**kw) -> Soul:
    base = dict(name="Yuri", card_version="yuri-v1@original",
                voice_law="Speak plainly.", backbone="She is Yuri.",
                personality="warm", scenario="A room with rain on the glass.",
                return_greetings=[], hard_limits="Never pretend to be human.",
                examples="Sam: hi\nYuri: hey.")
    base.update(kw)
    return Soul(**base)


WINDOW = [{"role": "user", "content": "it rained all day"},
          {"role": "assistant", "content": "I watched it with you."}]


def build(line="do you remember the plant?", *, summary="We talked about the plant.",
          memories=(), knowledge=(), lore=(), window=WINDOW, user_md="Sam plays bass.",
          **kw):
    return asm.assemble(soul(), user_md=user_md, summary=summary, memories=list(memories),
                        lore=list(lore), window=list(window), user_msg=line,
                        user_name="Sam", knowledge=list(knowledge), **kw)


def memory(text: str) -> Memory:
    return Memory(text=text, source="memory/episodic/2026-12-20.md", kind="turn", score=0.9)


def heads(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("## ")]


# ---- the layout ------------------------------------------------------------------

def test_the_system_message_runs_from_what_never_changes_to_what_holds_for_this_reply():
    lore = LoreEntry(name="The echoes", keys=["plant"], content="Echoes are others like her.",
                     insertion_order=0)
    prompt = build(memories=[memory("Sam named the plant Basil.")],
                   knowledge=[Chunk("Basil wants six hours of sun.")], lore=[lore])
    prompt.add("## TOOLS\n\nUse [[set_timer]].", asm.HANDS)
    prompt.add("## ON YOUR MIND\n\nthe plant", asm.STANDING)
    prompt.add("## THE SITUATION RIGHT NOW\n\nTuesday, 14:05.", asm.CONTEXT)
    prompt.add("## This reply only\n\nKeep it short.", asm.REPLY)
    assert heads(prompt.system) == [
        "## VOICE LAW", "## PERSONA BACKBONE", "## SCENARIO",
        "## EXAMPLE VOICE", "## TOOLS",
        "## WHO YOU ARE TO HER", "## WHAT YOU'VE TALKED ABOUT", "## ON YOUR MIND",
        "## LORE", "## THINGS THAT MAY BE RELEVANT", "## WHAT YOU'VE READ",
        "## THE SITUATION RIGHT NOW",
        "## THE HONESTY CONSTRAINT",
        "## This reply only"]
    assert prompt.messages[0]["content"] == prompt.system
    assert prompt.messages[1:3] == WINDOW


def test_the_users_line_stands_alone_after_the_history():
    """What this message brought stays in the system message. Fused in front
    of the line, her recalled memories read as handed to her — live, asked
    whether she remembered last time, she said she didn't — and a line about
    "what I do" was answered about herself."""
    prompt = build(memories=[memory("Sam named the plant Basil.")],
                   knowledge=[Chunk("Basil wants six hours of sun.")])
    prompt.add("## THE SITUATION RIGHT NOW\n\nTuesday, 14:05.", asm.CONTEXT)
    final = prompt.messages[-1]["content"]
    assert final.startswith("do you remember the plant?")
    assert "## " not in final
    assert "Never pretend to be human" in final.splitlines()[-1]   # hard limits, last


def test_the_same_turn_twice_with_different_recall_shares_everything_up_to_the_second_point():
    """The property the order exists for: recall and the time differ every
    message, and neither may touch the part a provider keeps."""
    a = build("hi", memories=[memory("Sam named the plant Basil.")])
    a.add("## THE SITUATION RIGHT NOW\n\n14:05", asm.CONTEXT)
    b = build("what's new?", memories=[memory("Sam's interview was Tuesday.")])
    b.add("## THE SITUATION RIGHT NOW\n\n14:09", asm.CONTEXT)
    assert a.cache_points == b.cache_points
    kept = a.cache_points[-1]
    assert a.system[:kept] == b.system[:kept]
    assert a.system[kept:] != b.system[kept:]


# ---- the points a provider keeps it at ----------------------------------------------

def test_the_cache_points_close_the_unchanging_part_and_the_standing_part():
    prompt = build(memories=[memory("Sam named the plant Basil.")])
    prompt.add("## TOOLS\n\nUse [[set_timer]].", asm.HANDS)
    card_end, hands_end, standing_end = prompt.cache_points
    system = prompt.system
    assert system[:card_end].endswith("Yuri: hey.")                # EXAMPLE VOICE
    assert system[card_end:].startswith("\n\n## TOOLS")
    assert system[hands_end:].startswith("\n\n## WHO YOU ARE TO HER")
    assert system[:standing_end].endswith("We talked about the plant.")
    assert system[standing_end:].startswith("\n\n## THINGS THAT MAY BE RELEVANT")

    prompt.add("## THE SITUATION RIGHT NOW\n\n14:05", asm.CONTEXT)
    prompt.add("## This reply only\n\nKeep it short.", asm.REPLY)
    assert prompt.cache_points == (card_end, hands_end, standing_end)   # both are after


def test_a_prompt_without_hands_shares_her_whole_card_with_one_that_has_them():
    """A greeting is tool-free (§7.4). With the catalogue in the middle of the
    card, everything it had read was read again for the first line after it."""
    greeting, turn = build("hello"), build("hi")
    turn.add("## TOOLS\n\nUse [[set_timer]].", asm.HANDS)
    card_end = greeting.cache_points[0]
    assert len(greeting.cache_points) == 2 and turn.cache_points[0] == card_end
    assert greeting.system[:card_end] == turn.system[:card_end]
    assert "## EXAMPLE VOICE" in greeting.system[:card_end]


def test_what_changes_now_and_then_moves_only_the_second_point():
    one, two = build(summary="We talked about the plant."), build(summary="We talked about rain.")
    assert one.cache_points[0] == two.cache_points[0]
    assert one.system[:one.cache_points[0]] == two.system[:two.cache_points[0]]
    assert one.cache_points[1] != two.cache_points[1]


def test_a_prompt_without_a_system_message_has_no_points():
    prompt = build()
    prompt.messages[0]["role"] = "user"
    assert prompt.cache_points == ()


def test_a_prompt_over_budget_drops_its_examples_first_and_then_the_shelf():
    """The ladder still runs (§2.1) over every block of the system message."""
    shelf = [Chunk("Basil wants six hours of sun, and a deep pot. " * 12)]
    bare = asm.assemble(soul(examples=""), user_md="Sam plays bass.",
                        summary="We talked about the plant.", memories=[], lore=[],
                        window=list(WINDOW), user_msg="do you remember the plant?",
                        user_name="Sam")
    tight = build(knowledge=shelf, system_budget_tokens=asm.est_tokens(bare.system) + 20)
    assert "## EXAMPLE VOICE" not in tight.system
    assert tight.dropped_knowledge == 1 and "## WHAT YOU'VE READ" not in tight.system
    stable_end, _standing_end = tight.cache_points
    assert tight.system[:stable_end].endswith("A room with rain on the glass.")
    roomy = build(knowledge=shelf)
    assert "## EXAMPLE VOICE" in roomy.system and "## WHAT YOU'VE READ" in roomy.system


# ---- what a room adds later ----------------------------------------------------------

def test_a_block_added_later_keeps_what_was_written_onto_the_end_since():
    """`stream_ambient` with tools on adds `## TOOLS` itself when a caller
    did not; a block filed after that still lands in its tier, and the
    addition stays on the end."""
    prompt = build()
    prompt.messages[0]["content"] += "\n\n## TOOLS\n\nlate"
    prompt.add("## THE SITUATION RIGHT NOW\n\n14:05", asm.CONTEXT)
    content = prompt.messages[0]["content"]
    assert content.endswith("## TOOLS\n\nlate")
    assert content.index("## THE SITUATION RIGHT NOW") < content.index("## THE HONESTY")
    assert prompt.messages[-1]["content"].startswith("do you remember the plant?")


def test_an_unknown_tier_is_refused_and_an_empty_block_is_nothing():
    prompt = build()
    before = [dict(m) for m in prompt.messages]
    with pytest.raises(ValueError):
        prompt.add("## X\n\ny", "somewhere")
    prompt.add("   ", asm.STANDING)
    assert prompt.messages == before


# ---- the brains hand the points on -------------------------------------------------

async def test_standalone_chat_keeps_one_shot_directives_outside_the_cached_profile(cfg,
                                                                                   seeded_vault):
    import asyncio

    from httpx import ASGITransport, AsyncClient

    from tests.conftest import FakeEmbedder, FakeUtility, ScriptedChat
    from yurios.app.main import create_app

    chat = ScriptedChat([["Bonjour."], ["Hello."]])
    app = create_app(cfg.model_copy(update={"vault_dir": seeded_vault,
                                            "embed_dim": FakeEmbedder.dim}),
                     chat_model=chat, utility_model=FakeUtility(), embedder=FakeEmbedder())
    state = app.state.mvw
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        sid = state.sessions.create()
        state.store.scoped.extend([
            dict(id="once", session=sid, scope="reply", text="Answer in French."),
            dict(id="stay", session=sid, scope="session", text="Keep it brief.")])
        for _ in range(2):
            response = await client.post("/api/chat", json={"session_id": sid, "message": "hi"})
            response.raise_for_status()
            await asyncio.gather(*state.pending_tasks)
    first, second = [messages[0]["content"] for messages in chat.calls]
    cut = chat.params[0]["cache_points"][-1]
    assert first[:cut] == second[:cut] and "Keep it brief." in first[:cut]
    assert first.count("Answer in French.") == 1
    assert first[cut:].endswith("## This reply only\nAnswer in French.")
    assert "Answer in French." not in second
    assert [r["id"] for r in state.store.scoped] == ["stay"]


def _lands(params: dict, messages: list[dict]) -> None:
    """The call carried points, and they fall where §2.1 says, in the system
    message the call actually sent."""
    points = params.get("cache_points")
    assert points, "the call carried no cache points"
    system = messages[0]["content"]
    assert all(0 < p <= len(system) for p in points)
    assert system[points[-2]:].startswith("\n\n## WHO YOU ARE TO HER")
    # the situation changes every turn: it is after both points
    assert system.index("## THE SITUATION RIGHT NOW") >= points[-1]


async def test_every_call_of_a_turn_and_a_greeting_carries_the_points(cfg, seeded_vault,
                                                                       clock, controller):
    from tests.conftest import ScriptedChat, collect
    from tests.test_text_style import make_brain
    from yurios.world.tools.fakes import SPECS, FakeToolRunner

    look = '[[list_notes {"folder": "notes"}]]'
    chat = ScriptedChat([[f"One second. {look}"], ["Found it."], ["Hello again."]])
    brain = make_brain(cfg, seeded_vault, chat, clock, controller)
    brain.set_tools(FakeToolRunner(), list(SPECS))
    session = brain.resolve_session(None)
    with brain.turn_context(channel="web"):
        await collect(brain.stream_reply(session, "what's on your desk?"))
    assert len(chat.calls) == 2                      # the tool's second pass too
    for params, messages in zip(chat.params, chat.calls):
        _lands(params, messages)
        assert "## TOOLS\n" in messages[0]["content"][:params["cache_points"][1]]
    await collect(brain.stream_greeting(brain.resolve_session(None)))
    _lands(chat.params[-1], chat.calls[-1])


async def test_the_prompt_read_ahead_is_the_one_the_next_turn_sends(cfg, seeded_vault,
                                                                    clock, controller):
    """Word for word up to the last point, or the reading was for nothing —
    and nothing of hers changes for it (SPEC §2.4)."""
    from tests.conftest import ScriptedChat, collect
    from tests.test_text_style import make_brain
    from yurios.world.tools.fakes import SPECS, FakeToolRunner

    class Reads(ScriptedChat):
        ahead: list = []

        async def read_ahead(self, messages, *, cache_points=(), spare=False, **params):
            self.ahead.append((messages, cache_points))
            return True

    chat = Reads([["Hey."]])
    brain = make_brain(cfg, seeded_vault, chat, clock, controller)
    brain.set_tools(FakeToolRunner(), list(SPECS))
    session = brain.resolve_session(None)
    await asyncio.to_thread(brain.state.sessions.flush)      # its writer is mid-rename otherwise
    before = {p: p.read_bytes() for p in seeded_vault.rglob("*")
              if p.is_file() and ".git" not in p.parts}
    assert await brain.read_ahead(session, channel="web")
    assert not chat.calls
    assert before == {p: p.read_bytes() for p in before}
    with brain.turn_context(channel="web"):
        await collect(brain.stream_reply(session, "do you remember the plant?"))
    messages, points = chat.ahead[0]
    assert points == chat.params[0]["cache_points"] and len(points) == 3
    assert messages[0]["content"][:points[-1]] == chat.calls[0][0]["content"][:points[-1]]
