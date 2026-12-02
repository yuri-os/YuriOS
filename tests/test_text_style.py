"""Text is text (SPEC §9.7, §10.5): the spoken-style directive belongs to the
voice channel only, and a text keeps its line breaks. A texting companion told
"this is a spoken conversation" on every browser and Telegram turn cannot text
like one, and one whose three bubbles arrive glued into a sentence cannot
double-text at all."""
from __future__ import annotations

import pytest

from tests.conftest import CannedChat, FakeEmbedder, FakeUtility, collect
from yurios.world.brain import ToolBrain
from yurios.world.tools.guard import Guard
from yurios.world.tools.timers import TimerBoard

pytest.importorskip("fastapi")
from starlette.testclient import TestClient                   # noqa: E402

from yurios.desktop.voice.backends.fakes import FakeBrain     # noqa: E402
from yurios.world.main import create_app                      # noqa: E402
from yurios.world.turns import _text_of                       # noqa: E402
from yurios.desktop.voice.emotion import EmotionParser                # noqa: E402


def test_a_leading_stage_direction_gets_its_own_line():
    """The shape a stage direction means (SPEC §10.5): an action that opens a
    line and runs straight into speech reads as one italic clause, so the shown
    text breaks after it. Her verbatim text keeps what she wrote."""
    assert _text_of(["*She nods, already filing it away.* Less frequent, then."]) == (
        "*She nods, already filing it away.*\nLess frequent, then.")
    assert _text_of(["*laughs* *leans in* okay, then"]) == "*laughs* *leans in*\nokay, then"
    assert _text_of(["*Sighs.* Fine."]) == "*Sighs.*\nFine."


def test_the_break_does_not_touch_an_action_that_stands_alone():
    """No speech after it, nothing to move — and an aside mid-sentence is not a
    leading action either."""
    assert _text_of(["*She nods.*"]) == "*She nods.*"
    assert _text_of(["she said *quietly* that it was fine"]) == (
        "she said *quietly* that it was fine")


def test_the_break_does_not_touch_markdown_that_only_looks_like_an_action():
    """Her lines render as markdown (§2.6), so the break must not cut through
    it: a list bullet is `* ` — an asterisk that hugs nothing — and a lone word
    in asterisks opening a sentence is emphasis on that sentence, not a beat."""
    for line in ["* item with *emphasis* inside",
                 "*Really* nice of you",
                 "*a* and *b* both mid-line",
                 "**Bold** opener"]:
        assert _text_of([line]) == line
    assert _text_of(["- one\n* two with *stress* here\n*Nods slowly.* Three."]) == (
        "- one\n* two with *stress* here\n*Nods slowly.*\nThree.")


def make_brain(cfg, vault, chat, clock, controller):
    cfg = cfg.model_copy(update={
        "vault_dir": vault, "embed_dim": FakeEmbedder.dim,
        "corpus_dir": vault.parent / "corpus",
        "trace_dir": vault.parent / "traces",
        "tool_log_dir": vault.parent / "tool-logs"})
    return ToolBrain.build(
        cfg, guard=Guard(rates_per_min={}, log_dir=cfg.tool_log_dir, clock=clock),
        timers=TimerBoard(clock), controller=controller, chat_model=chat,
        utility_model=FakeUtility(), embedder=FakeEmbedder())


def system_of(chat: CannedChat) -> str:
    return chat.calls[-1][0]["content"]


# ---- the spoken-style directive is voice-only (§9.7) ------------------------

async def test_a_text_turn_is_not_told_it_is_spoken(cfg, seeded_vault, clock, controller):
    chat = CannedChat("[happy] hi")
    brain = make_brain(cfg, seeded_vault, chat, clock, controller)
    session = brain.resolve_session(None)
    with brain.turn_context(channel="browser"):
        await collect(brain.stream_reply(session, "hey"))
    assert "## VOICE\n" not in system_of(chat)
    assert "spoken conversation" not in system_of(chat)
    assert "## EXPRESSION" in system_of(chat)      # tags still drive a body


async def test_a_voice_turn_still_is(cfg, seeded_vault, clock, controller):
    chat = CannedChat("[happy] hi")
    brain = make_brain(cfg, seeded_vault, chat, clock, controller)
    session = brain.resolve_session(None)
    with brain.turn_context(channel="voice"):
        await collect(brain.stream_reply(session, "hey"))
    assert "## VOICE\n" in system_of(chat)
    assert "## EXPRESSION" in system_of(chat)


def test_native_voice_marks_greetings_and_replies_as_spoken(cfg, seeded_vault):
    from yurios.desktop.brain import BrainAdapter
    from yurios.desktop.main import create_app as desktop_app

    cfg = cfg.model_copy(update={"vault_dir": seeded_vault,
                                 "embed_dim": FakeEmbedder.dim})
    chat = CannedChat("[happy] Hello there.")
    brain = BrainAdapter.build(cfg, chat_model=chat,
                               utility_model=FakeUtility(), embedder=FakeEmbedder())
    # A returning greeting calls the model; the authored cold open does not.
    brain.cold_open = lambda: None
    with TestClient(desktop_app(cfg, brain=brain)) as client:
        with client.websocket_connect("/ws/voice") as ws:
            ws.send_json({"type": "hello"})
            for request in (None, {"type": "text", "text": "Hello"}):
                if request:
                    ws.send_json(request)
                for _ in range(100):
                    event = ws.receive_json()
                    assert event["type"] != "error", event
                    if event["type"] == "done":
                        break
                else:
                    pytest.fail("voice turn did not finish")
                assert "## VOICE\n" in system_of(chat)


async def test_an_ambient_line_with_no_channel_is_text(cfg, seeded_vault, clock, controller):
    """A reach-out composed for the inbox has no channel; it is read, not heard."""
    chat = CannedChat("[tender] thinking of you")
    brain = make_brain(cfg, seeded_vault, chat, clock, controller)
    session = brain.resolve_session(None)
    await collect(brain.stream_ambient(session, "say hi"))
    assert "## VOICE\n" not in system_of(chat)


# ---- a text keeps its line breaks (§10.5) ------------------------------------

class LinesBrain(FakeBrain):
    """A brain that texts in three bubbles."""

    async def stream_reply(self, session_id, text, image=None):
        for tok in self.reply.split(" "):
            yield tok + " "


def test_a_multi_line_text_arrives_as_written(cfg):
    raw = "[happy] wait\n\ni did mean it\n\nokay?"
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    app = create_app(cfg, brain=LinesBrain(raw))
    with TestClient(app) as c:
        r = c.post("/api/chat", json={"text": "did you?", "channel": "browser"})
        assert r.status_code == 200, r.text
        assert r.json()["message"]["text"] == "wait\n\ni did mean it\n\nokay?"


def test_a_text_keeps_her_narration(cfg):
    """`*she leans in*` is writing, not markup (§9.7).

    The parser's narration strip is the *spoken* path's rule — aloud she must
    not read her own stage directions. A text turn ran the same rule and it
    took words out of the middle of her sentences, because a `*…*` span is not
    always a stage direction on a line of its own: `Keeping *us* working.`
    reached the chat as "Keeping working." Tags still go (they drive her face);
    everything she wrote stays."""
    raw = ("[tender] That's you keeping me working. Keeping *us* working.\n\n"
           "[neutral] *She reaches for her desk, just to write one line down.*\n\n"
           "[shy] So next time I don't forget it has to *leave the room*.")
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    app = create_app(cfg, brain=LinesBrain(raw))
    with TestClient(app) as c:
        r = c.post("/api/chat", json={"text": "you fixed it?", "channel": "browser"})
        assert r.status_code == 200, r.text
        assert r.json()["message"]["text"] == (
            "That's you keeping me working. Keeping *us* working.\n\n"
            "*She reaches for her desk, just to write one line down.*\n\n"
            "So next time I don't forget it has to *leave the room*.")


def _shown(chunks: list[str], *, strip_narration: bool = False) -> tuple[str, list[str]]:
    parser = EmotionParser(strip_narration=strip_narration)
    out = "".join(parser.push(c) for c in chunks) + parser.finish()
    return out, [e.expression for e in parser.events]


def test_a_text_keeps_a_link_label_and_still_drops_unknown_tags():
    """A markdown link's label is writing, not an expression tag (§9.7, §2.6):
    `[docs](url)` reaches the page whole, split across tokens or not, while an
    unknown `[name]` that no `(` follows is still dropped, a palette tag still
    moves her face, and the spoken path keeps its own rule."""
    link = "See [the docs](https://example.com) now."
    assert _shown([link]) == (link, [])
    assert _shown(["See [the do", "cs]", "(https://example.com) now."])[0] == link
    assert _shown(["[happy] hi [wobble] there [x]"]) == (" hi  there ", ["happy"])
    assert _shown(["[happy](not a link) ok"]) == ("(not a link) ok", ["happy"])
    assert _shown([link], strip_narration=True)[0] == "See (https://example.com) now."


def test_a_line_that_was_all_markup_leaves_no_hole():
    """What is left of a stripped-out line is its two newlines (§10.5).

    Some of what the parsers take out sits on a line of its own — a
    `[[append_note {…}]]` marker the tool loop already consumed, a `<think>`
    block — and removing it empties the line without removing it, so its
    newlines join the ones around it. Seen live in a reply with two
    four-newline gaps, one of them where a tool call she *successfully* made
    had been. The paragraph break she wrote survives; the hole does not."""
    assert _text_of(["So the next one arrives.\n\n", "", "\n\n",
                     "There. Written where I'll find it."]) == (
        "So the next one arrives.\n\nThere. Written where I'll find it.")
    # a single break is still a single break — three lines, three bubbles
    assert _text_of(["wait\n", "i did mean it\n\n", "okay?"]) == (
        "wait\ni did mean it\n\nokay?")


# ---- no body on any screen (§2.5) --------------------------------------------

async def test_a_turn_with_no_body_on_screen_is_told_so(cfg, seeded_vault, clock, controller):
    chat = CannedChat("[happy] hi")
    brain = make_brain(cfg, seeded_vault, chat, clock, controller)
    brain.set_body_probe(lambda: False)
    session = brain.resolve_session(None)
    with brain.turn_context(channel="telegram"):
        await collect(brain.stream_reply(session, "hey"))
    assert "in your body right now" not in system_of(chat)
    assert "as text" in system_of(chat)
