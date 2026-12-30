"""The overview's digest (SPEC §24.5).

What is under test is that the page can be believed at a glance: a stretch with
no record is not drawn as rest, a limit spent yesterday is not shown as spent
today, an act repeated fifty times is one row that says so, and what waits on
you is there with her stopped.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest

from yurios.world import debug_day

from .test_debug_graph import message, tick
from .test_host import record
from .test_host_debug import client, get, write_jsonl  # noqa: F401  (fixture)

NOW = dt.datetime(2026, 8, 10, 12, 0, 0).timestamp()
SETTINGS = {"char_name": "Yuri", "user_name": "Sam", "act_threshold": 0.4}
CAPS = {"tokens": 1000, "reach_outs": 3, "hands": 8}


@pytest.fixture
def rec(tmp_path, monkeypatch):
    # the graph's window is read from the wall clock; the digest is handed `now`
    monkeypatch.setattr("yurios.world.debug_graph.time.time", lambda: NOW)
    monkeypatch.setattr("yurios.world.debug_graph._cache", {})
    return record(tmp_path)


def day(rec, *, hours=24, running=True):
    return debug_day.day(rec, hours=hours, now=NOW, running=running,
                         settings=SETTINGS, caps=CAPS)


def state(rec, name, value):
    path = rec.paths.vault / "state" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def talk(rec, *rows):
    write_jsonl(rec.paths.vault / "state" / "conversation.jsonl", list(rows))


def moved(ago, before, after, cadence=60.0):
    return {"at": NOW - ago, "from": before, "to": after, "reason": "r", "cadence_s": cadence}


def test_a_character_who_never_ran_has_an_empty_day(rec):
    out = day(rec, running=False)
    assert out["ribbon"] == [] and out["acts"] == [] and out["attention"] == []
    assert out["weighing"] is None and out["goals"] == []
    assert len(out["buckets"]) == 25 and not any(out["totals"].values())


@pytest.mark.parametrize("hours", list(debug_day.RANGES))
def test_the_columns_cover_the_window_and_add_up_to_the_totals(rec, hours):
    talk(rec, message("m-1", 7200, role="user"), message("m-2", 7100),
         message("m-3", 60, proactive=True))
    out = day(rec, hours=hours)
    assert out["totals"]["heard"] == out["totals"]["replied"] == out["totals"]["first"] == 1
    assert out["since"] >= NOW - hours * 3600
    last = out["buckets"][-1]["t"]
    assert last <= NOW < last + out["bucket_s"]
    # columns break on the house's own clock, midnight included
    assert dt.datetime.fromtimestamp(out["since"]).hour % (out["bucket_s"] // 3600) == 0


def test_a_stretch_with_no_record_is_no_heartbeat_not_rest(rec):
    """A killed process writes no transition, so the log alone would call the
    night the machine was off a night spent DORMANT."""
    write_jsonl(rec.paths.traces / "activity.jsonl",
                [moved(10 * 3600, "IDLE", "DORMANT"), moved(1800, "DORMANT", "ENGAGED")])
    write_jsonl(rec.paths.traces / "ticks.jsonl",
                [tick("t-1", 9.5 * 3600), tick("t-2", 1900), tick("t-3", 60)])
    ribbon = day(rec)["ribbon"]
    assert [s["state"] for s in ribbon] == ["OFF", "DORMANT", "OFF", "DORMANT", "ENGAGED"]
    assert ribbon[2]["from"] == NOW - 9.5 * 3600 and ribbon[2]["to"] == NOW - 1900
    assert ribbon[-1]["to"] == NOW
    assert all(a["to"] == b["from"] for a, b in zip(ribbon, ribbon[1:]))


def test_a_slow_heartbeat_is_not_mistaken_for_a_stopped_one(rec):
    write_jsonl(rec.paths.traces / "activity.jsonl", [moved(9000, "IDLE", "DORMANT", 3000.0)])
    write_jsonl(rec.paths.traces / "ticks.jsonl", [tick("t-1", 9000), tick("t-2", 100)])
    assert "OFF" not in [s["state"] for s in day(rec)["ribbon"][1:]]


def test_stopped_a_minute_ago_already_reads_as_stopped(rec):
    write_jsonl(rec.paths.traces / "ticks.jsonl", [tick("t-1", 600), tick("t-2", 60)])
    assert day(rec, running=False)["ribbon"][-1] == {
        "from": NOW - 60, "to": NOW, "state": "OFF"}
    assert day(rec, running=True)["ribbon"][-1]["state"] != "OFF"


def test_the_same_act_many_times_is_one_row_that_says_how_many(rec):
    write_jsonl(rec.paths.traces / "ticks.jsonl", [
        tick(f"t-{i}", 6000 - i * 600, what="chat", intention=f"goal:missing them, {i} sent")
        | {"acted": {"what": "chat", "result": f"reached out after {i} hours"}}
        for i in range(8)])
    acts = day(rec)["acts"]
    assert [(a["id"], a["kind"], a["count"]) for a in acts] == [("t-7", "reach", 8)]
    assert acts[0]["first_t"] == NOW - 6000


def test_upkeep_and_giving_way_are_counted_not_listed(rec):
    write_jsonl(rec.paths.traces / "ticks.jsonl", [
        tick("t-1", 300, intention="promise_review", what="promise_review"),
        tick("t-2", 200, intention="muse") | {
            "acted": {"what": "muse", "result": "yielded: she is mid-conversation"}}])
    out = day(rec)
    assert out["acts"] == [] and out["upkeep"] == 2


def test_a_failed_act_is_kept_whatever_it_was(rec):
    write_jsonl(rec.paths.traces / "ticks.jsonl", [
        tick("t-1", 300, intention="promise_review") | {
            "acted": {"what": "error", "result": "her model isn't ready"}}])
    out = day(rec)
    assert out["acts"][0]["failed"] is True
    assert [(a["tone"], a["title"]) for a in out["attention"]] == [
        ("warn", "1 decision could not be carried out")]


def test_messages_with_no_answer_are_remarked_on(rec):
    unprompted = [message(f"m-{i}", 5000 - i, proactive=True) for i in range(6)]
    talk(rec, *unprompted)
    assert day(rec)["attention"][0]["title"] == "She wrote 6 times in a row without an answer"
    talk(rec, *unprompted[:2], message("m-u", 4998.5, role="user"), *unprompted[2:])
    assert day(rec)["attention"] == [], "an answer in between breaks the run"


def test_graph_shares_only_cache_counts_with_the_overview(rec):
    cache = {"input_tokens": 300, "reused_tokens": 260, "evaluated_tokens": 40,
             "restored_tokens": 260, "passes": 2}
    write_jsonl(rec.paths.traces / "prompts.jsonl", [
        {"id": "old", "at": NOW - 200, "kind": "chat_turn", "tokens_in": 60},
        {"id": "new", "at": NOW - 100, "kind": "chat_turn", "tokens_in": 300,
         "prompt_cache": {**cache, "by_pass": [{}, {}], "save_ms": 1}}])
    graph = debug_day.debug_graph.build(rec, days=1, now=NOW)
    event = next(e for e in graph["events"] if e["id"] == "new")
    assert event["detail"]["prompt_cache"] == cache
    [row] = day(rec)["spend"]
    assert row["calls"] == 2 and row["tokens"] == 360
    assert row["prompt_cache"] == {**cache, "calls": 1}


def test_yesterdays_ledgers_are_todays_zero(rec):
    today = dt.datetime.fromtimestamp(NOW).strftime("%Y-%m-%d")
    state(rec, "engine", {"interrupts": {"date": "2026-08-09", "count": 3},
                          "hand_spend": {"date": today, "count": 2}})
    state(rec, "budget", {"date": today, "spent_tokens": 400, "local_tokens": 70, "calls": 5})
    assert day(rec)["limits"] == {
        "reach_outs": {"used": 0, "cap": 3}, "hands": {"used": 2, "cap": 8},
        "tokens": {"used": 400, "cap": 1000, "local": 70, "calls": 5, "capped": True}}


def test_what_waits_on_you_is_there_with_her_stopped(rec):
    state(rec, "pending_edits", [{"id": "e-1", "surface": "PERSONA.md"}])
    out = day(rec, running=False)
    assert out["attention"] == [{
        "tone": "ask", "title": "1 edit to who she is, waiting for your ruling",
        "detail": "PERSONA.md", "href": "#/signals"}]


def test_weighing_is_her_latest_tick_against_her_own_gate(rec):
    write_jsonl(rec.paths.traces / "ticks.jsonl", [
        tick("t-old", 300),
        tick("t-new", 60, intention="REST", what=None) | {
            "appraised": [{"what": "muse", "score_to_act": 0.3, "why": "free time"}]}])
    weighing = day(rec)["weighing"]
    assert (weighing["id"], weighing["gate"], weighing["chose"]) == ("t-new", 0.4, "REST")
    assert weighing["items"] == [{"what": "muse", "score": 0.3, "why": "free time"}]


@pytest.mark.parametrize("chat, utility, count_local, capped", [
    ("gguf/a/b:Q4", "gguf/a/b:Q4", False, False),
    ("gguf/a/b:Q4", "NONE", False, False),
    ("gguf/a/b:Q4", "vendor/hosted", False, True),
    ("ollama/x", "lm_studio/y", True, True),
    ("NONE", "NONE", False, True)])
def test_the_token_cap_applies_only_where_something_can_spend_it(
        client, chat, utility, count_local, capped):  # noqa: F811
    """Two local models never touch the cap, so a page showing it would read a
    full day's thinking as none (SPEC §17.3, §24.5)."""
    base = client.app.state.host.base
    for name, value in (("chat_model", chat), ("utility_model", utility),
                        ("mind_count_local_tokens", count_local)):
        object.__setattr__(base, name, value)
    assert get(client, "/day")["limits"]["tokens"]["capped"] is capped
    assert get(client, "/economics")["capped"] is capped


def test_the_route_takes_the_offered_ranges_and_no_other(client):  # noqa: F811
    assert get(client, "/day")["hours"] == 24
    assert get(client, "/day?hours=168")["running"] is False
    assert client.get("/api/characters/yuri/debug/day?hours=5").status_code == 400
