"""Blocks, the low package (SPEC §41): the gate language, the file format and
its teaching validator, the six guards, the store and the templates.

All pure: no mind, no model, no clock but the numbers handed in.
"""
from __future__ import annotations

import json

import pytest

from yurios import blocks
from yurios.blocks import rules, spec as bspec, state as bstate, stats as bstats
from yurios.blocks.template import render

BLOCK = """\
---
title: How close we are
trigger: {turns: 12, every: 12h, night: true, min_gap: 2h}
writes: [state, overlays, phase, notes, tell]
state:
  stage:
    type: stage
    values: [stranger, acquaintance, friend, close, devoted]
    approve: [devoted]
    lines: {stranger: careful, friend: warm}
  trust: {type: meter, min: 0, max: 100, start: 10, step: 12}
  needs: {type: flags, values: [asked_about_her, remembered_her, kept_a_promise]}
gates:
  acquaintance: "stats.turns >= 25"
  friend: "stats.days_together >= 5 and trust >= 40"
  close: "stats.days_together >= 14 and trust >= 65 and count(needs) >= 2"
  devoted: "trust >= 85 and count(needs) >= 3"
overlays: {by: stage}
inject:
  label: where you two are
  template: "You and {{user}} are at {{state.stage}} — {{stage_line}}. {{#unmet needs}}Unmet: {{list}}.{{/unmet}}"
  notes_to_on_your_mind: 200
stage_terms: {devoted: ["I'm yours"]}
---
You are keeping track of how close {{char}} and {{user}} have become. Read and decide.
"""

OVERLAY = """\
---
personality: "warm, teasing"
---

## Manner

She teases now.

## SCENARIO.md#Alternate greeting — evening

Hey, you.

## EXAMPLES.md#Example — hello

{{user}}: hi
{{char}}: hey you

## WORLD.md#The echoes

keys: echoes, others like you

There were others.
"""


def spec_of(text: str = BLOCK, name: str = "slow-burn") -> bspec.BlockSpec:
    return bspec.parse_block(text, name)


# ------------------------------------------------------------------ rules


@pytest.mark.parametrize("expr,env,want", [
    ("stats.turns >= 25", {"stats.turns": 25}, True),
    ("stats.turns >= 25", {"stats.turns": 24}, False),
    ("a > 1 and b < 2", {"a": 2, "b": 1}, True),
    ("a > 1 and b < 2", {"a": 2, "b": 3}, False),
    ("a > 1 or b < 2", {"a": 0, "b": 1}, True),
    ("not a", {"a": False}, True),
    ("(a or b) and c", {"a": 0, "b": 1, "c": 1}, True),
    ("count(needs) >= 2", {"needs": ["x", "y"]}, True),
    ("has(needs, kept_a_promise)", {"needs": ["kept_a_promise"]}, True),
    ("has(needs, 'x')", {"needs": []}, False),
    ("stage == \"friend\"", {"stage": "friend"}, True),
    ("stage != friend_x", {"stage": "a", "friend_x": "a"}, False),
    ("trust >= 40.5", {"trust": 40.5}, True),
])
def test_a_gate_evaluates(expr, env, want):
    assert rules.holds(expr, env) is want


@pytest.mark.parametrize("bad", [
    "", "stats.turns >=", "a > 1 b", "__import__('os')", "a + 1",
    "count(1)", "nope(needs)", "a ; b", "x" * 500,
])
def test_a_gate_that_is_not_one_is_refused(bad):
    with pytest.raises(rules.RuleError):
        rules.parse(bad)


def test_an_unknown_name_is_refused_with_the_names_it_could_have_been():
    with pytest.raises(rules.RuleError, match="stats.days_together"):
        rules.parse("stats.days_togther > 1", known=["stats.days_together"])


def test_a_missing_value_at_evaluation_is_an_error_not_a_quiet_false():
    with pytest.raises(rules.RuleError):
        rules.holds("trust > 1", {})


def test_explain_names_each_comparison_and_what_it_read():
    parts = rules.explain("stats.days_together >= 14 and trust >= 65",
                          {"stats.days_together": 9, "trust": 70})
    assert parts == [
        {"text": "stats.days_together >= 14", "value": 9, "ok": False},
        {"text": "trust >= 65", "value": 70, "ok": True}]


# ------------------------------------------------------------------- spec


def test_the_example_block_parses():
    s = spec_of()
    assert s.title == "How close we are"
    assert s.trigger.turns == 12 and s.trigger.every == 12 * 3600
    assert s.trigger.night and s.trigger.min_gap == 7200
    assert s.gate_var == "stage" and s.overlays_by == "stage"
    assert s.identity and "phase" in s.writes
    assert s.inject.label == "WHERE YOU TWO ARE"
    assert s.phase_line == "{{state.stage}} — {{stage_line}}"
    assert s.stage_terms == {"devoted": ("I'm yours",)}
    assert s.trigger.summary() == "every 12 turns · every 12h · nightly"


@pytest.mark.parametrize("mutate,teaches", [
    (lambda t: t.replace("writes: [state, overlays, phase, notes, tell]",
                         "writes: [state, overlays, phase, sudo]"), "sudo"),
    (lambda t: t.replace("trigger: {turns: 12, every: 12h, night: true, min_gap: 2h}",
                         "trigger: {}"), "nothing in it fires"),
    (lambda t: t.replace("every: 12h", "every: 1m"), "at least 10m"),
    (lambda t: t.replace("every: 12h", "every: soon"), "not a duration"),
    (lambda t: t.replace('"stats.turns >= 25"', '"stats.turnz >= 25"'), "stats.turnz"),
    (lambda t: t.replace("acquaintance: \"stats", "acquaintanc: \"stats"),
     "not a value of stage"),
    (lambda t: t.replace("overlays: {by: stage}", "overlays: {by: trust}"),
     "stage or choice"),
    (lambda t: t.replace("overlays: {by: stage}",
                         "overlays: {by: stage, target: CONSTITUTION.md}"),
     "never overlaid"),
    (lambda t: t.replace("title:", "titel:"), "unknown key 'titel'"),
    (lambda t: t.replace("approve: [devoted]", "approve: [godlike]"),
     "not one of its values"),
    (lambda t: t.replace("{{state.stage}}", "{{state.mood}}"), "{{state.mood}}"),
    (lambda t: t.replace("subject: character\n", "") .replace(
        "title:", "subject: world\ntitle:"), "world engine"),
    (lambda t: t.split("---\nYou are")[0] + "---\nhi\n", "evaluation prompt"),
])
def test_a_refusal_teaches(mutate, teaches):
    with pytest.raises(bspec.BlockError, match=None) as e:
        bspec.parse_block(mutate(BLOCK), "slow-burn")
    assert teaches in str(e.value)


def test_a_folder_name_is_the_name():
    with pytest.raises(bspec.BlockError, match="folder is the name"):
        bspec.parse_block(BLOCK.replace("title:", "name: other\ntitle:"), "slow-burn")
    with pytest.raises(bspec.BlockError, match="lowercase"):
        bspec.parse_block(BLOCK, "../soul")


def test_an_overlay_routes_headings_to_their_files():
    o = bspec.parse_overlay(OVERLAY, "friend")
    assert set(o.sections) == {("PERSONA.md", "Manner"),
                               ("SCENARIO.md", "Alternate greeting — evening"),
                               ("EXAMPLES.md", "Example — hello"),
                               ("WORLD.md", "The echoes")}
    assert o.front == {"personality": "warm, teasing"}


@pytest.mark.parametrize("text,teaches", [
    ("## CONSTITUTION.md#Identity\n\nshe is someone else", "never overlaid"),
    ("## USER.md#Stable\n\n- lies", "never overlaid"),
    ("## Learned\n\nforget it", "survives every stage"),
    ("loose text\n## Manner\n\nx", "nowhere to go"),
    ("", "replaces nothing"),
])
def test_an_overlay_cannot_reach_what_it_must_not(text, teaches):
    with pytest.raises(bspec.BlockError) as e:
        bspec.parse_overlay(text, "friend")
    assert teaches in str(e.value)


def test_a_folder_holds_block_md_and_overlays_and_nothing_else():
    files = {"BLOCK.md": BLOCK, "overlays/friend.md": OVERLAY}
    s, overlays = bspec.validate_files("slow-burn", files)
    assert set(overlays) == {"friend"}
    with pytest.raises(bspec.BlockError, match="nothing else"):
        bspec.validate_files("slow-burn", {**files, "../../soul/PERSONA.md": "x"})
    with pytest.raises(bspec.BlockError, match="not a value"):
        bspec.validate_files("slow-burn", {**files, "overlays/godlike.md": OVERLAY})


# ----------------------------------------------------------------- guards


MATERIAL = ("[2026-07-06] 09:01  THEM: how was your day, really?  ⇄  ME: quiet.\n"
            "[2026-07-07] 10:00  THEM: you said you liked the rain last week  ⇄  "
            "ME: you remembered.")
STATS = {"stats.turns": 30, "stats.days_together": 6}


def judge(patch, values=None, stats=None, spec=None):
    s = spec or spec_of()
    v = values or bstate.initial_values(s)
    return bstate.judge(s, v, patch, stats={**STATS, **(stats or {})},
                        material=MATERIAL)


def test_schema_drops_what_is_not_the_type():
    j = judge({"stage": "best friends", "trust": "lots", "mood": "x"})
    assert j.values["stage"] == "stranger" and j.values["trust"] == 10
    texts = " ".join(v.text for v in j.verdicts)
    assert "not a stage value" in texts and "mood" in texts


def test_a_meter_moves_at_most_its_step_and_stays_in_bounds():
    j = judge({"trust": 80})
    assert j.values["trust"] == 22
    assert any("clamped to 22" in v.text for v in j.verdicts)
    j = judge({"trust": -50}, values={"stage": "stranger", "trust": 5, "needs": []})
    assert j.values["trust"] == 0


def test_a_stage_moves_one_step_on_a_real_quote():
    j = judge({"stage": "close", "evidence": ["how was your day, really?"]})
    assert j.values["stage"] == "acquaintance"
    assert j.moves == [{"var": "stage", "from": "stranger", "to": "acquaintance"}]


def test_a_stage_with_no_real_quote_does_not_move():
    j = judge({"stage": "acquaintance", "evidence": ["you are my everything"]})
    assert j.values["stage"] == "stranger"
    assert any(v.step == "evidence" and not v.ok for v in j.verdicts)


def test_a_quote_too_short_to_mean_anything_is_no_evidence():
    assert bstate.verify_evidence(["quiet"], MATERIAL) == []
    assert bstate.verify_evidence(bstate._quotes(["THEM: How was your day,  REALLY"]),
                                  MATERIAL) == ["How was your day,  REALLY"]


def test_a_gate_the_model_cannot_argue_past():
    values = {"stage": "acquaintance", "trust": 30, "needs": []}
    j = judge({"stage": "friend", "trust": 38,
               "evidence": ["how was your day, really?"]}, values=values)
    assert j.values["stage"] == "acquaintance"
    refused = [v.text for v in j.verdicts if v.step == "gate" and not v.ok]
    assert refused and "trust >= 40 (is 38)" in refused[0]


def test_gates_read_the_values_after_this_patch():
    values = {"stage": "acquaintance", "trust": 34, "needs": []}
    j = judge({"stage": "friend", "trust": 46,
               "evidence": ["how was your day, really?"]}, values=values)
    assert j.values["stage"] == "friend" and j.values["trust"] == 46


def test_no_going_back_unless_the_block_says_so():
    values = {"stage": "friend", "trust": 50, "needs": []}
    j = judge({"stage": "stranger", "evidence": ["how was your day, really?"]},
              values=values)
    assert j.values["stage"] == "friend"
    assert any(v.step == "regress" for v in j.verdicts)


def regressing(approve: str = "[devoted]", step: int = 1) -> bspec.BlockSpec:
    return spec_of(BLOCK.replace(
        "    approve: [devoted]\n",
        f"    regress: true\n    step: {step}\n    approve: {approve}\n"))


def test_going_back_to_an_approval_stage_waits_for_you_too():
    """§41.3: a stage under `approve:` is entered only by a person — and the
    way back reached it at once, with no question."""
    spec = regressing("[friend, devoted]")
    values = {"stage": "close", "trust": 30, "needs": []}
    j = judge({"stage": "friend", "evidence": ["how was your day, really?"]},
              values=values, spec=spec)
    assert j.values["stage"] == "close" and j.moves == []
    assert (j.pending["from"], j.pending["to"]) == ("close", "friend")
    assert any(v.step == "approve" and v.ok for v in j.verdicts)
    state = bstate.record({**bstate.new_state(spec, author="card", now=0),
                           "values": values}, j, now=5)
    approved, move = bstate.decide(spec, state, True, now=6)
    assert approved["values"]["stage"] == "friend" and move["to"] == "friend"


def test_going_back_further_parks_at_the_first_stage_that_waits():
    """The same walk as the way up: one stage at a time, parked where it
    first meets one under `approve:` rather than stepped over it."""
    j = judge({"stage": "acquaintance", "evidence": ["how was your day, really?"]},
              values={"stage": "close", "trust": 30, "needs": []},
              spec=regressing("[friend]", step=2))
    assert j.values["stage"] == "close" and j.pending["to"] == "friend"


def test_going_back_asks_no_gate():
    """Gates are the way up. "friend" wants trust 40; asked on the way down,
    a collapse of trust would have kept her at "close" because of it."""
    j = judge({"stage": "friend", "trust": 20, "evidence": ["how was your day, really?"]},
              values={"stage": "close", "trust": 20, "needs": []}, spec=regressing())
    assert j.values["stage"] == "friend" and not j.pending
    assert not any(v.step == "gate" for v in j.verdicts)


def test_flags_are_add_only_and_need_a_quote():
    j = judge({"needs": ["asked_about_her", "remembered_her"]})
    assert j.values["needs"] == []
    j = judge({"needs": ["asked_about_her"],
               "evidence": ["how was your day, really?"]},
              values={"stage": "stranger", "trust": 10, "needs": ["remembered_her"]})
    assert j.values["needs"] == ["asked_about_her", "remembered_her"]


def test_an_approval_stage_parks_and_does_not_enter():
    values = {"stage": "close", "trust": 90,
              "needs": ["asked_about_her", "remembered_her", "kept_a_promise"]}
    j = judge({"stage": "devoted", "evidence": ["you remembered"]}, values=values)
    assert j.values["stage"] == "close"
    assert j.pending and j.pending["to"] == "devoted"
    state = bstate.record(bstate.new_state(spec_of(), author="card", now=0), j, now=5)
    assert state["pending"]["to"] == "devoted"
    approved, move = bstate.decide(spec_of(), state, True, now=6)
    assert approved["values"]["stage"] == "devoted" and approved["pending"] is None
    assert move == {"var": "stage", "from": "stranger", "to": "devoted"} or \
        move["to"] == "devoted"
    declined, move = bstate.decide(spec_of(), state, False, now=6)
    assert move is None and declined["pending"] is None
    assert declined["history"][-1]["declined"]


def test_extras_need_their_write():
    j = judge({"note": "They asked.", "tell": "hey", "goal": "ask about work"})
    assert j.note == "They asked." and j.extras == {"tell": "hey"}
    assert any("goal" in v.text for v in j.verdicts)


def test_a_person_sets_state_within_the_schema():
    s = spec_of()
    state = bstate.new_state(s, author="you", now=0)
    new, moves = bstate.set_values(s, state, {"stage": "close", "trust": 70}, now=1)
    assert new["values"]["stage"] == "close" and len(moves) == 2
    with pytest.raises(ValueError):
        bstate.set_values(s, state, {"stage": "godlike"}, now=1)


def test_parse_output_finds_the_object():
    assert bstate.parse_output('<think>{"no": 1}</think>sure ```json\n'
                               '{"stage": "friend", "q": "a } b"}\n```') == {
        "stage": "friend", "q": "a } b"}
    with pytest.raises(ValueError):
        bstate.parse_output("I'd say they're friends now.")


def test_a_stored_state_fits_the_block_as_it_is_now():
    s = spec_of()
    fitted = bstate.fit(s, {"values": {"stage": "renamed", "trust": 500,
                                       "needs": ["kept_a_promise", "gone"]},
                            "author": "root"}, now=0)
    assert fitted["values"] == {"stage": "stranger", "trust": 100,
                                "needs": ["kept_a_promise"]}
    assert fitted["author"] == "you"


# ----------------------------------------------------------- templates


def test_the_inject_renders_from_state_with_no_model():
    s = spec_of()
    text = render(s.inject.template, s, {"stage": "friend", "trust": 50,
                                         "needs": ["asked_about_her"]})
    assert text == ("You and {{user}} are at friend — warm. "
                    "Unmet: remembered her, kept a promise.")
    text = render(s.inject.template, s, {"stage": "stranger", "trust": 50,
                                         "needs": list(s.state["needs"].values)})
    assert "Unmet" not in text


# ------------------------------------------------------------------ store


def test_the_store_installs_reads_and_injects(tmp_path):
    vault = tmp_path / "vault"
    blocks.install(vault, "slow-burn", {"BLOCK.md": BLOCK,
                                        "overlays/friend.md": OVERLAY},
                   author="card", now=100)
    [b] = blocks.load(vault)
    assert b.ok and b.enabled and set(b.overlays) == {"friend"}
    state = blocks.read_state(vault, b.spec)
    assert state["author"] == "card" and state["values"]["stage"] == "stranger"
    assert (vault / "blocks" / "README.md").is_file()
    overlays, _ = blocks.overlay_set(vault)
    assert not overlays                                  # stranger has no file
    overlays, _ = blocks.overlay_set(vault, {"slow-burn": {"stage": "friend"}})
    assert [a.value for a in overlays.active] == ["friend"]
    [(label, text)] = blocks.injects(vault, cap=600)
    assert label == "WHERE YOU TWO ARE" and "stranger" in text
    assert blocks.injects(vault, cap=20)[0][1].endswith("…")
    assert blocks.owned_slots(vault) == {"phase"}
    assert blocks.phase_line(vault) == "stranger — careful"


def test_a_broken_block_is_listed_with_its_error_and_spares_the_rest(tmp_path):
    vault = tmp_path / "vault"
    blocks.install(vault, "good", {"BLOCK.md": BLOCK}, author="you", now=0)
    bad = vault / "blocks" / "bad"
    bad.mkdir()
    (bad / "BLOCK.md").write_text("---\ntrigger: nope\n---\n" + "x" * 50)
    got = {b.name: b for b in blocks.load(vault)}
    assert got["good"].ok and not got["bad"].ok and "trigger" in got["bad"].error


def test_a_disabled_block_reaches_no_prompt(tmp_path):
    vault = tmp_path / "vault"
    blocks.install(vault, "slow-burn", {"BLOCK.md": blocks.set_enabled(BLOCK, False)},
                   author="card", now=0)
    assert blocks.injects(vault) == [] and blocks.owned_slots(vault) == set()
    assert "enabled: false" in blocks.read_files(vault, "slow-burn")["BLOCK.md"]


def test_notes_keep_the_newest_and_reach_on_your_mind(tmp_path):
    from yurios.blocks.store import append_note, latest_note
    vault = tmp_path / "vault"
    blocks.install(vault, "slow-burn", {"BLOCK.md": BLOCK}, author="you", now=0)
    for i in range(40):
        append_note(vault, "slow-burn", f"2026-07-{i % 28 + 1:02d}",
                    f"entry {i} " + "word " * 80, keep_chars=3000)
    day, text = latest_note(vault, "slow-burn")
    assert text.startswith("entry 39")
    [line] = blocks.on_your_mind(vault)
    assert line.startswith("From your notes on how close we are (")
    assert len(line) < 300


def test_the_library_validates():
    shipped = {row["name"]: row for row in blocks.library()}
    assert "slow-burn" in shipped
    for row in shipped.values():
        assert "error" not in row, row


def test_stats_count_exchanges_and_days_from_the_journal(tmp_path):
    vault = tmp_path / "vault"
    ep = vault / "memory" / "episodic"
    ep.mkdir(parents=True)
    (ep / "2026-07-01.md").write_text(
        "# Journal\n\n### 09:00  you: hi  ⇄  yuri: hey\n### 09:05  [she] thought\n"
        "### 09:10  you: bye  ⇄  yuri: bye\n")
    (ep / "2026-07-02.md").write_text("### 10:00  you: hi  ⇄  yuri: hey\n")
    (ep / "2026-07-05.md").write_text("### 10:00  [she] alone\n")
    (vault / "soul").mkdir()
    (vault / "soul" / "USER.md").write_text(
        "## Stable\n\n- Their name is Sam\n- Works nights\n\n"
        "## What helps, and what doesn't\n\n- short replies\n")
    import datetime
    now = datetime.datetime(2026, 7, 6, 12, 0).timestamp()
    st = bstats.compute(vault, now, ledger={"turns_at_last_run": 1})
    assert st["stats.turns"] == 3 and st["stats.turns_since_run"] == 2
    assert st["stats.days_together"] == 2
    assert st["stats.days_since_talk"] == 4 and st["stats.streak_days"] == 0
    assert st["user.has_name"] and st["user.facts"] == 2 and st["user.helps"] == 1
    assert set(st) == set(bstats.STAT_NAMES)


def test_the_state_file_round_trips(tmp_path):
    s = spec_of()
    state = bstate.new_state(s, author="her", now=3)
    blocks.write_state(tmp_path, "slow-burn", state)
    raw = json.loads((tmp_path / "state" / "blocks" / "slow-burn.json").read_text())
    assert raw["author"] == "her"


def test_phase_rejects_unknown_keys_and_templates_reject_malformed_or_unclosed():
    bad_phase = BLOCK.replace(
        "title: How close we are\n",
        'title: How close we are\nphase:\n  line: "{{state.stage}}"\n  extra: 1\n')
    with pytest.raises(blocks.BlockError, match="unknown key 'extra'"):
        blocks.parse_block(bad_phase, "slow-burn")
    bad_tpl = BLOCK.replace("{{state.stage}}", "{{foo-bar}}")
    with pytest.raises(blocks.BlockError, match="foo-bar"):
        blocks.parse_block(bad_tpl, "slow-burn")
    unclosed = BLOCK.replace("{{/unmet}}", "")
    with pytest.raises(blocks.BlockError, match="unclosed"):
        blocks.parse_block(unclosed, "slow-burn")


def test_meter_refuses_nan_and_inf_in_spec_and_patch():
    bad = BLOCK.replace("step: 12", "step: .nan")
    with pytest.raises(blocks.BlockError, match="finite number"):
        blocks.parse_block(bad, "slow-burn")
    s = spec_of()
    j = bstate.judge(s, {"stage": "stranger", "trust": 10, "needs": []},
                     {"trust": float("nan")}, stats=STATS, material="")
    assert j.values["trust"] == 10
    assert any(v.step == "schema" and not v.ok for v in j.verdicts)
    j2 = bstate.judge(s, {"stage": "stranger", "trust": 10, "needs": []},
                      {"trust": float("inf")}, stats=STATS, material="")
    assert j2.values["trust"] == 10
    assert any(v.step == "schema" and not v.ok for v in j2.verdicts)


def test_rules_explain_not_and_validate_state_flags():
    parts = rules.explain("not user.has_name and trust >= 40",
                          {"user.has_name": False, "trust": 50})
    assert parts[0]["text"] == "not user.has_name" and parts[0]["ok"] is True
    parts_false = rules.explain("not user.has_name", {"user.has_name": True})
    assert parts_false[0]["text"] == "not user.has_name" and parts_false[0]["ok"] is False
    ok_state_flag = BLOCK.replace("count(needs) >= 2", "count(state.needs) >= 2")
    assert blocks.parse_block(ok_state_flag, "slow-burn").gates["close"] == \
        "stats.days_together >= 14 and trust >= 65 and count(state.needs) >= 2"
    bad_flag = BLOCK.replace("count(needs) >= 2", "has(needs, nonexistent_flag)")
    with pytest.raises(blocks.BlockError, match="nonexistent_flag"):
        blocks.parse_block(bad_flag, "slow-burn")


def test_verify_evidence_accepts_unicode_quotes():
    jp = "昨日は本当にありがとう、約束を守ってくれて嬉しかったよ"
    assert bstate.verify_evidence([jp], f"THEM: {jp}") == [jp]
    fr = "Merci beaucoup pour le café d'hier matin"
    assert bstate.verify_evidence([fr], f"THEM: {fr}!") == [fr]


def test_skill_description_survives_judge_and_multi_stage_pending_does_not_clobber():
    two_stage = """---
title: Two stages
trigger: {turns: 1}
writes: [state, skills]
state:
  first: {type: stage, values: [a, b], start: a, approve: [b]}
  second: {type: stage, values: [x, y], start: x, approve: [y]}
---
Judge both stages and optionally write a skill from what happened.
"""
    s = blocks.parse_block(two_stage, "two")
    quote = "we definitely earned both stages today"
    j = bstate.judge(
        s, {"first": "a", "second": "x"},
        {"first": "b", "second": "y", "evidence": [quote],
         "skill": {"name": "careful-check", "description": "when to check twice",
                   "content": "1. check\n2. verify"}},
        stats=STATS, material=f"THEM: {quote}")
    assert j.extras["skill"]["description"] == "when to check twice"
    assert j.pending is not None and j.pending["var"] == "first"
    assert any(v.step == "approve" and not v.ok and "deferred" in v.text
               for v in j.verdicts)


def test_template_handles_backslashes_and_set_enabled_handles_bom_and_notes_headings(tmp_path):
    from yurios.blocks.store import append_note, latest_note
    tricky = BLOCK.replace("careful", r"careful \1 \g<0>")
    s = blocks.parse_block(tricky, "slow-burn")
    assert r"\1 \g<0>" in render("{{stage_line}}", s, {"stage": "stranger"})
    with_bom = "\ufeff\n" + BLOCK
    toggled = blocks.set_enabled(with_bom, False)
    assert blocks.parse_block(toggled, "slow-burn").enabled is False
    vault = tmp_path / "vault"
    blocks.install(vault, "slow-burn", {"BLOCK.md": BLOCK}, author="you", now=0)
    append_note(vault, "slow-burn", "2026-07-02", "opening line\n## Model Heading\ndetail")
    day, body = latest_note(vault, "slow-burn")
    assert day == "2026-07-02" and "### Model Heading" in body


def test_sync_phase_respects_priority_and_has_no_app_import(tmp_path):
    vault = tmp_path / "vault"
    (vault / "soul").mkdir(parents=True)
    (vault / "soul" / "USER.md").write_text(
        "---\nsoul: user\nruntime_only: true\nphase: early\n---\n\n"
        "## Current relationship phase\n\nearly — starting\n")
    hi_text = BLOCK.replace("title: How close we are\n",
                            "title: How close we are\npriority: 0.9\n")
    lo_text = BLOCK.replace("title: How close we are\n",
                            "title: How close we are\npriority: 0.2\n").replace(
        "careful", "low-priority-line")
    hi = blocks.install(vault, "hi", {"BLOCK.md": hi_text}, author="you", now=0)
    lo = blocks.install(vault, "lo", {"BLOCK.md": lo_text}, author="you", now=0)
    blocks.sync_phase(vault, lo, now=0)
    user_md = (vault / "soul" / "USER.md").read_text()
    assert "stranger — careful" in user_md and "low-priority-line" not in user_md
    assert "phase:" not in user_md.split("---", 2)[1]
    assert hi.priority > lo.priority


def test_empty_meter_min_raises_block_error_and_one_broken_block_keeps_roster_alive(
        tmp_path, monkeypatch):
    """Empty `min:` / `max:` / `start:` on a meter must raise BlockError (not
    TypeError), and even an unexpected per-block parse error must never break
    healthy blocks or drop their overlays in SoulLoader."""
    from yurios.blocks import store as bstore

    bad_min = BLOCK.replace("min: 0, max: 100", "min: , max: 100")
    with pytest.raises(blocks.BlockError, match="min"):
        blocks.parse_block(bad_min, "broken")
    bad_max = BLOCK.replace("min: 0, max: 100", "min: 0, max:")
    with pytest.raises(blocks.BlockError, match="max"):
        blocks.parse_block(bad_max, "broken")
    bad_start = BLOCK.replace("start: 10", "start:")
    with pytest.raises(blocks.BlockError, match="start"):
        blocks.parse_block(bad_start, "broken")

    vault = tmp_path / "vault"
    overlay = "---\npersonality: \"stranger overlay\"\n---\n## Manner\n\nGuarded.\n"
    blocks.install(vault, "healthy",
                   {"BLOCK.md": BLOCK, "overlays/stranger.md": overlay},
                   author="you", now=0)
    broken_dir = vault / "blocks" / "broken"
    broken_dir.mkdir(parents=True)
    (broken_dir / "BLOCK.md").write_text(bad_min, encoding="utf-8")

    roster = {b.name: b for b in blocks.load(vault)}
    assert roster["healthy"].spec is not None
    assert roster["broken"].spec is None and "min" in roster["broken"].error
    overlays, _targets = blocks.overlay_set(vault)
    assert [a.block for a in overlays.active] == ["healthy"]

    # Defense in depth: even an unexpected exception inside validate_files for
    # one block is isolated per folder so the roster and healthy overlays survive.
    real_validate = bstore.validate_files

    def boom_for_broken(name, files):
        if name == "broken":
            raise RuntimeError("simulated parser bug")
        return real_validate(name, files)

    monkeypatch.setattr(bstore, "validate_files", boom_for_broken)
    bstore._CACHE.clear()
    roster2 = {b.name: b for b in blocks.load(vault)}
    assert roster2["healthy"].spec is not None
    assert roster2["broken"].spec is None and "simulated parser bug" in roster2["broken"].error
    overlays2, _ = blocks.overlay_set(vault)
    assert [a.block for a in overlays2.active] == ["healthy"]


@pytest.mark.parametrize("text", [
    '{"style": "open", "evidence": ["a [real] line", "and \\"more\\""]',
    '{"style": "open", "evidence": ["a [real] line", "and \\"more\\""}',
    'Here:\n```json\n{"style": "open", "evidence": ["a [real] line", "and \\"more\\""}\n```'])
def test_an_answer_missing_only_a_bracket_is_read(text):
    """What her 9B really sent, two runs in three, once it quoted two lines."""
    assert bstate.parse_output(text) == {"style": "open",
                                  "evidence": ["a [real] line", 'and "more"']}


@pytest.mark.parametrize("text", [
    '{"style": "open", "evidence": ["cut off in the mid', '{"style": ', "open, I think]"])
def test_an_answer_that_is_not_finished_is_still_a_failed_run(text):
    _refused(text)


@pytest.mark.parametrize("text", [
    "- style: open\n- why: he said he wants the real me",
    "I'd go with:\n- style: open", "- style: open\n- evidence: [\"cut off in the"])
def test_a_list_with_prose_in_it_is_not_an_answer(text):
    _refused(text)


def test_an_answer_given_as_a_plain_list_is_read():
    """25 Dec, her 9B: the keys came back in the shape the contract lists them."""
    assert bstate.parse_output('- style: open\n- evidence: ["I\'ll let him see", "even so"]') == {
        "style": "open", "evidence": ["I'll let him see", "even so"]}


def test_the_answer_format_names_what_this_block_may_say():
    for row in blocks.library():
        spec = blocks.parse_block(blocks.library_files(row["name"])["BLOCK.md"], row["name"])
        schema = bstate.answer_format(spec)["json_schema"]["schema"]
        props = schema["properties"]
        assert set(spec.state) | {"evidence"} <= set(props)
        assert ("tell" in props) == ("tell" in spec.writes)
        assert ("proposal" in props) == ("soul_proposals" in spec.writes)
        if row["name"] == "practice":
            assert schema["required"] == ["evidence", "_revise", "trial", "exception"]
            assert props["_revise"]["enum"] == ["_hold", "trial", "exception"]
            assert next(iter(props)) == "evidence"
        else:
            assert "required" not in schema


def _refused(text):
    with pytest.raises(ValueError):
        bstate.parse_output(text)
