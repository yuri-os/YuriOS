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
