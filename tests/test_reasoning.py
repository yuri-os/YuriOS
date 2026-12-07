"""A completion's answer without its reasoning pass (SPEC §2.4).

What `complete()` hands every utility caller. Pinned on its own because the
callers that broke on it were the ones that never parsed anything — a selfie's
look, a summary, a research page — and wrote the pass down as the answer.
"""
from __future__ import annotations

from yurios.app.providers.reasoning import answer_of


def test_a_leading_pass_is_not_the_answer():
    raw = ("<think>\nThe task: pick one moment.\n</think>\n\n"
           "The console light is the only thing on.")
    assert answer_of(raw) == "The console light is the only thing on."


def test_an_answer_with_no_pass_is_untouched():
    assert answer_of("  She is at the console.\n") == "  She is at the console.\n"
    assert answer_of('{"goal": null}') == '{"goal": null}'
    assert answer_of("") == ""


def test_a_pass_that_never_closed_leaves_no_answer():
    """Cut off by its ceiling: all of it is reasoning, and "" is what tells the
    caller to ask again with more room."""
    assert answer_of("<think>\nLet me plan the page. First") == ""


def test_only_a_leading_tag_is_the_pass():
    said = "I wrote <think> in my note, and then </think>, to see."
    assert answer_of(said) == said


def test_the_tag_is_read_whatever_its_case():
    assert answer_of("  <THINK>hm</Think>answer") == "answer"


# --- a reply: the head of the reply, and the head of each pass ------------------

from yurios.app.providers.reasoning import PassHead  # noqa: E402
from yurios.desktop.voice.emotion import EmotionParser  # noqa: E402


def _drawn(chunks: list[str], **kw) -> str:
    parser = EmotionParser(strip_narration=False, **kw)
    return "".join(parser.push(c) for c in chunks) + parser.finish()


def _pass(chunks: list[str]) -> str:
    head = PassHead()
    return "".join(head.push(c) for c in chunks) + head.finish()


def test_a_reply_drops_the_pass_it_opens_with():
    assert _drawn(["<th", "ink>\nplan it\n</thi", "nk>\n\n[happy] Hi."]).strip() == "Hi."
    assert _drawn(["  <THINK>hm</Think>", "answer"]).strip() == "answer"


def test_a_think_tag_in_the_middle_of_her_reply_is_a_word():
    """7 Dec 2026: "…ChatML with <think> reasoning…" ended her message there —
    a block that never closed runs to the end, so everything after it went."""
    said = "Chat template is ChatML with <think> reasoning embedded. Sources: hf."
    assert _drawn([said]) == said
    assert _drawn(["ChatML with <th", "ink> reasoning", " embedded."]) == (
        "ChatML with <think> reasoning embedded.")
    pair = "I wrote <think> in my note, and then </think>, to see."
    assert _drawn([pair]) == pair


def test_a_stray_closer_is_still_markup():
    """A prompt-opened pass that arrived without its opener ends in a bare
    `</think>`; that tag was never hers."""
    assert _drawn(["Hello.</think> There."]) == "Hello. There."


def test_words_already_answered_keep_every_reasoning_tag():
    said = "<think> is how the pass opens, and </think> how it ends."
    assert _drawn([said], strip_reasoning=False) == said
    assert _drawn(["[tender] <think> opens it."], strip_reasoning=False) == (
        " <think> opens it.")


def test_a_pass_loses_its_leading_block_and_nothing_else():
    assert _pass(["<think>\n", "look it up", "</thi", "nk>\n\nIt says ten."]) == (
        "\n\nIt says ten.")
    assert _pass(["\n", "<", "thought>x</thought>", "Here."]) == "Here."
    assert _pass(["Right — ", "<think> is the tag."]) == "Right — <think> is the tag."
    assert _pass(["<b>bold</b>"]) == "<b>bold</b>"


def test_a_pass_that_never_closed_says_nothing():
    assert _pass(["<think>\nLet me plan the page. First"]) == ""


def test_a_head_that_never_became_a_tag_is_text():
    assert _pass(["  <thi"]) == "  <thi"
    assert _pass(["\n"]) == "\n"
