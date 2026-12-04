"""The [[tool {json}]] marker parser (SPEC §7.4) — streaming-safe, junk-proof."""
from __future__ import annotations

import json

import pytest

from yurios.world.tooltags import MAX_MARKER_LEN, ToolTagParser, native_to_markers


def push_all(parser: ToolTagParser, tokens: list[str]):
    spoken, calls = [], []
    for t in tokens:
        s, c = parser.push(t)
        spoken.append(s)
        calls.extend(c)
    return "".join(spoken) + parser.finish(), calls


def test_plain_text_passes_through():
    text, calls = push_all(ToolTagParser(), ["Hello ", "there."])
    assert text == "Hello there." and calls == []


def test_emotion_tags_pass_through_untouched():
    """Single brackets are B2's emotion channel — this parser runs upstream of
    the EmotionParser and must hand `[happy]` through byte-identical."""
    text, calls = push_all(ToolTagParser(), ["[happy] ", "Hey ", "you."])
    assert text == "[happy] Hey you." and calls == []


def test_a_doubled_expression_tag_is_not_a_tool():
    """Found live: `[[tender]]` was parsed as a call and denied 'not a tool
    she has', which also stripped the face tag from speech."""
    text, calls = push_all(ToolTagParser(),
                           ["[[tender]] I missed you. [[happy]] There."])
    assert calls == []
    assert text == "[tender] I missed you. [happy] There."


def test_whole_marker_in_one_token():
    text, calls = push_all(ToolTagParser(),
                           ['One sec. [[set_timer {"minutes": 10, "label": "tea"}]]'])
    assert text == "One sec. "
    assert len(calls) == 1
    assert calls[0].tool == "set_timer"
    assert calls[0].args == {"minutes": 10, "label": "tea"}


def test_marker_split_across_any_token_boundary():
    tokens = ["Sure. [", "[set_ti", 'mer {"min', 'utes": 1', "0}]", "] done"]
    text, calls = push_all(ToolTagParser(), tokens)
    assert text == "Sure. " + " done"
    assert calls[0].tool == "set_timer" and calls[0].args == {"minutes": 10}


def test_marker_with_no_args():
    _, calls = push_all(ToolTagParser(), ["[[list_notes]]"])
    assert calls[0].tool == "list_notes" and calls[0].args == {}


def test_bad_json_dropped_silently():
    text, calls = push_all(ToolTagParser(), ['ok [[set_timer {minutes: ten}]] fine'])
    assert calls == [] and text == "ok  fine"


def test_bad_tool_name_dropped():
    _, calls = push_all(ToolTagParser(), ['[[set timer! {"minutes": 1}]]'])
    assert calls == []


def test_args_not_an_object_dropped():
    _, calls = push_all(ToolTagParser(), ['[[set_timer [1, 2]]]'])
    assert calls == []


def test_detailed_freeform_selfie_look_is_not_treated_as_oversized():
    look = "Amethyst skin in soft afternoon rain light. " * 20
    marker = '[[take_selfie {"look": ' + json.dumps(look) + '}]]'

    text, calls = push_all(ToolTagParser(), [marker])

    assert text == ""
    assert len(marker) > 400
    assert [(call.tool, call.args) for call in calls] == [
        ("take_selfie", {"look": look}),
    ]


def test_oversized_marker_dropped_never_spoken():
    huge = "[[set_timer " + "x" * (MAX_MARKER_LEN + 50) + "]] after"
    text, calls = push_all(ToolTagParser(), [huge])
    assert calls == []
    assert "x" not in text and text.endswith(" after")


def test_unclosed_marker_dropped_at_end_of_stream():
    """Truncated mid-JSON is still half a call, and half a call still drops."""
    p = ToolTagParser()
    text, calls = push_all(p, ['So [[set_timer {"minutes": 5'])
    assert calls == [] and text == "So "
    assert p.salvaged == [] and p.dropped == 1


def test_lone_open_bracket_at_end_is_flushed_as_text():
    p = ToolTagParser()
    s, _ = p.push("hmm [")
    assert s == "hmm "
    assert p.finish() == "["


# -- what a 12B model actually emits (see the module docstring) ----------------

def test_the_closer_may_have_a_space_in_it():
    """The live shape, verbatim from the model on every desk tool it was given:
    `}] ]`. `endswith("]]")` never fires on it, so the marker used to stay open
    and swallow the rest of the stream — her next sentences and her next marker
    with it."""
    p = ToolTagParser()
    text, calls = push_all(
        p, ['[tender] Let me see... ',
            '[[read_note {"path": "research/probe.md"}] ]'])
    assert text == "[tender] Let me see... "
    assert len(calls) == 1 and p.dropped == 0
    assert calls[0].tool == "read_note"
    assert calls[0].args == {"path": "research/probe.md"}


def test_a_split_closer_does_not_swallow_what_comes_after_it():
    """The consequence that made one stray space cost the whole turn: everything
    after the unclosed marker became marker body instead of speech."""
    p = ToolTagParser()
    text, calls = push_all(p, ['[[list_notes {"folder": ""}] ]',
                               " [shy] Oh, just the one for now."])
    assert calls[0].tool == "list_notes"
    assert text == " [shy] Oh, just the one for now."


def test_a_leftover_bracket_is_never_spoken():
    """Live, she writes `}] ]]` often enough that the third bracket reached the
    transcript as `. ][happy] Right now…` — and TTS then said it."""
    p = ToolTagParser()
    text, calls = push_all(
        p, ['before I tell you. [[list_notes {"folder": ""}] ]]', " more"])
    assert calls[0].tool == "list_notes"
    assert "]" not in text and text == "before I tell you.  more"


def test_a_bracket_that_is_not_adjacent_is_still_prose():
    """Only brackets touching the closer are eaten; a `]` in her sentence stays."""
    text, _ = push_all(ToolTagParser(), ["a [[list_notes]] ] b"])
    assert text == "a  ] b"


def test_a_newline_between_the_brackets_closes_too():
    _, calls = push_all(ToolTagParser(), ['[[set_timer {"minutes": 10}]\n]'])
    assert calls[0].args == {"minutes": 10}


def test_marker_a_bracket_short_is_salvaged():
    """The observed failure: object closed, `]]` written as `]`, stream ends.
    The call is whole — only the marker isn't — so it comes back in `salvaged`."""
    p = ToolTagParser()
    text, calls = push_all(p, ['One sec. [[set_timer {"minutes": 10}]'])
    assert text == "One sec. "
    assert calls == []                       # push had already returned for good
    assert len(p.salvaged) == 1 and p.dropped == 0
    assert p.salvaged[0].tool == "set_timer"
    assert p.salvaged[0].args == {"minutes": 10}
    assert p.calls == p.salvaged             # `calls` stays the whole record


def test_raw_newlines_inside_a_string_are_repaired():
    """A note is prose, and prose has line breaks. She escapes some of them."""
    body = '# Title\nline one\nline two'
    _, calls = push_all(ToolTagParser(),
                        ['[[write_note {"path": "a.md", "text": "%s"}]]' % body])
    assert calls[0].args == {"path": "a.md", "text": body}


def test_unescaped_quotes_inside_a_string_are_repaired():
    """`the way your "tired" changes` — verbatim from the transcript that started
    this. No leniency flag on `json.loads` recovers an inner bare quote."""
    _, calls = push_all(ToolTagParser(),
                        ['[[write_note {"path": "a.md", "text": "your "tired" '
                         'changes"}]]'])
    assert calls[0].args["text"] == 'your "tired" changes'


def test_repair_keeps_every_non_string_value_typed():
    """`json` still owns the scalars, lists and nested objects — the repair pass
    only takes the prose, so a repaired marker's numbers are numbers."""
    _, calls = push_all(ToolTagParser(), [
        '[[take_selfie {"look": "me, smiling\nby the window", "n": 2, '
        '"hd": true, "avoid": null, "tags": ["a", "b"], "size": {"w": 512}}]]'])
    assert calls[0].args == {"look": "me, smiling\nby the window", "n": 2,
                             "hd": True, "avoid": None, "tags": ["a", "b"],
                             "size": {"w": 512}}


def test_repair_refuses_anything_that_is_not_a_flat_object():
    """Loose about content, strict about shape: junk still drops."""
    for junk in ['[[set_timer {minutes: ten}]]',
                 '[[set_timer [1, 2]]]',
                 '[[set_timer {"minutes"}]]',
                 '[[set_timer {"a": 1,,}]]']:
        p = ToolTagParser()
        _, calls = push_all(p, [junk])
        assert calls == [] and p.dropped == 1, junk


def test_salvage_only_accepts_a_call_that_parses():
    """The salvage is self-validating — it cannot invent a call out of a
    fragment, so an unclosed marker holding junk is dropped, and counted."""
    p = ToolTagParser()
    _, calls = push_all(p, ['[[write_note {"path": "a.md", "text": '])
    assert calls == [] and p.salvaged == [] and p.dropped == 1


READ_NOTE_NAMES = {"read_note": ("path", "start_line", "end_line")}
SET_TIMER_NAMES = {"set_timer": ("minutes", "label")}


def test_a_name_glued_to_the_object_still_parses():
    """Live GLM re-emit: `[[read_note{"path":"…"}]]` — no space. `_close` used
    to `partition(" ")` and treat the whole body as a bad tool name."""
    _, calls = push_all(ToolTagParser(),
                        ['[[read_note{"path":"research/intimacy_and_spice_findings.md"}]]'])
    assert calls[0].tool == "read_note"
    assert calls[0].args == {"path": "research/intimacy_and_spice_findings.md"}


def test_a_parenthesized_object_is_unwrapped():
    _, calls = push_all(ToolTagParser(),
                        ['[[read_note({"path": "research/probe.md"})]]'])
    assert calls[0].args == {"path": "research/probe.md"}


def test_a_positional_call_zips_onto_schema_order():
    """Live GLM first try: `[[read_note("research/…")]]`, copied off a
    `read_note(path)` listing. Without property names this still drops."""
    p = ToolTagParser(arg_names=READ_NOTE_NAMES)
    _, calls = push_all(p, ['[[read_note("research/intimacy_and_spice_findings.md")]]'])
    assert calls[0].args == {"path": "research/intimacy_and_spice_findings.md"}
    p2 = ToolTagParser()
    _, calls2 = push_all(p2, ['[[read_note("research/probe.md")]]'])
    assert calls2 == [] and p2.dropped == 1


def test_positional_timer_and_kwargs_parse():
    p = ToolTagParser(arg_names=SET_TIMER_NAMES)
    _, a = push_all(p, ['[[set_timer(10, "tea")]]'])
    assert a[0].args == {"minutes": 10, "label": "tea"}
    _, b = push_all(ToolTagParser(), ['[[set_timer(minutes=10, label="tea")]]'])
    assert b[0].args == {"minutes": 10, "label": "tea"}


def test_a_positional_list_longer_than_the_schema_still_drops():
    p = ToolTagParser(arg_names=SET_TIMER_NAMES)
    _, calls = push_all(p, ['[[set_timer(10, "tea", "extra")]]'])
    assert calls == [] and p.dropped == 1


# ---- DeepSeek's own call markup (SPEC §7.4) ---------------------------------

#: Verbatim from a live test, 24 Sep 23:47: the first call of the reply was a
#: marker, the second — in the continuation pass — was DSML, bars doubled.
LIVE_DSML = ('<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="list_notes">\n'
             '<｜｜DSML｜｜ parameter name="folder" string="true">diary'
             '</｜｜DSML｜｜ parameter>\n</｜｜DSML｜｜ invoke>\n'
             '</｜｜DSML｜｜ calls>')


@pytest.mark.parametrize("size", [1, 2, 5, 1000])
def test_the_stream_reads_native_markup_as_a_call_and_never_says_it(size):
    text = "I'll look.\n\n" + LIVE_DSML
    parser = ToolTagParser()
    said, calls = "", []
    for i in range(0, len(text), size):
        out, closed = parser.push(text[i:i + size])
        said, calls = said + out, calls + closed
    said += parser.finish()
    assert said.strip() == "I'll look."
    assert [(c.tool, c.args) for c in calls] == [("list_notes", {"folder": "diary"})]


def test_single_bars_an_unwrapped_invoke_and_a_stray_closer():
    parser = ToolTagParser()
    out, calls = parser.push(
        'ok <｜DSML｜invoke name="set_timer"><｜DSML｜parameter name="minutes" '
        'string="false">5</｜DSML｜parameter></｜DSML｜invoke> and </｜DSML｜ calls>done')
    assert out + parser.finish() == "ok  and done"
    assert [(c.tool, c.args) for c in calls] == [("set_timer", {"minutes": 5})]


def test_a_native_block_cut_off_by_the_stream_is_salvaged_not_said():
    parser = ToolTagParser()
    out, calls = parser.push('ok <｜DSML｜ calls>\n<｜DSML｜ invoke name="read_note">\n'
                             '<｜DSML｜ parameter name="path" string="true">a.md'
                             '</｜DSML｜ parameter>\n')
    assert out + parser.finish() == "ok "
    assert calls == [] and [c.tool for c in parser.salvaged] == ["read_note"]


def test_an_ordinary_angle_bracket_is_still_speech():
    parser = ToolTagParser()
    out, calls = parser.push("<3 you, and 2 < 3. [[set_timer {\"minutes\": 1}]]")
    assert out + parser.finish() == "<3 you, and 2 < 3. "
    assert [c.tool for c in calls] == ["set_timer"]


def test_the_record_she_reads_back_says_it_the_way_she_was_shown():
    assert native_to_markers("ok " + LIVE_DSML) == \
        'ok [[list_notes {"folder": "diary"}]]'


def test_the_parser_says_where_in_a_chunk_the_call_closed():
    """`said_before`: how much of this push's speech came before its first call —
    what a caller that ends its pass on that call may keep (SPEC §7.4)."""
    parser = ToolTagParser()
    text, calls = parser.push('Sure. [[set_timer {"minutes": 2}]]((set_timer')
    assert calls and text[:parser.said_before] == "Sure. "
    assert text == "Sure. ((set_timer", "the parser itself still hands it all on"

    text, calls = parser.push("no call here")
    assert not calls and parser.said_before is None

    # a `<` that turned out to be words, before a call in the same chunk
    parser = ToolTagParser()
    text, calls = parser.push('a <3 for you [[set_timer {"minutes": 2}]] then')
    assert calls and text[:parser.said_before] == "a <3 for you "

    # …and a call in a model's own markup
    parser = ToolTagParser()
    text, calls = parser.push("Looking. " + LIVE_DSML + "((list_notes")
    assert calls and text[:parser.said_before] == "Looking. "


# ---- what she said, of what she generated (SPEC §2.6) -------------------------

def test_each_pass_loses_its_reasoning_and_keeps_its_call_and_result():
    from yurios.world.tooltags import without_reasoning
    record = ("<think>\nHe wants the note.\n</think>\n\nOne sec. "
              '[[read_note {"path": "a.md"}]]\n'
              '[[read_note → {"text": "rain"}]]\n'
              "<think>\nSay it plainly.\n</think>\n\nIt says rain.")
    assert without_reasoning(record) == (
        'One sec. [[read_note {"path": "a.md"}]]\n'
        '[[read_note → {"text": "rain"}]]\n'
        "It says rain.")


def test_a_tag_inside_what_a_tool_returned_is_text_and_stays():
    from yurios.world.tooltags import without_reasoning
    result = '[[read_note → {"text": "# diary\\n\\n<think>old</think>\\n\\nA day."}]]'
    record = f"<think>x</think>\n\nReading. [[read_note {{}}]]\n{result}\nDone."
    assert without_reasoning(record) == f"Reading. [[read_note {{}}]]\n{result}\nDone."


def test_a_pass_cut_off_inside_its_reasoning_said_nothing():
    from yurios.world.tooltags import without_reasoning
    assert without_reasoning("<think>\nLet me plan the") == ""
    # cut off by a call she wrote inside it: the call's result is still hers
    assert without_reasoning("<think>I'll look\n[[read_note → {}]]\nFound it.") == (
        "\n[[read_note → {}]]\nFound it.")


def test_a_reply_with_no_reasoning_is_the_same_string():
    from yurios.world.tooltags import without_reasoning
    plain = "[happy] Hey. *waves* [[set_timer {\"minutes\": 5}]]"
    assert without_reasoning(plain) is plain
