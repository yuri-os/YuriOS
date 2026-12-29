"""One rule for every call she makes (SPEC §26.1, §7.3, §7.4).

A hand is usable when the house switch is on, her own switch is on, and the
allowlist admits it — in a reply, a greeting, a reach-out, a goal step or a
night's job alike. A reply and a step may chain calls. Every call is a small
notice in the chat.
"""
from __future__ import annotations

import json

import pytest

from yurios.kernel import correlate
from yurios.mind import handwork
from yurios.mind.hands import EVERY_HAND, HANDS, Hands, configured_names, permits
from yurios.world.tools.fakes import FakeToolRunner

from .conftest import ScriptedChat, ScriptedUtility, collect, make_mind, make_toolbrain

pytest.importorskip("fastapi")
from yurios.desktop.voice.backends.fakes import FakeBrain  # noqa: E402
from yurios.world.main import create_app, tool_notice_text  # noqa: E402

#: The fixture guard's allowlist is set_timer, play_music (a retired name, kept as an arbitrary rated tool) and list_notes.
LOOK = '[[list_notes {"folder": "notes"}]]'


# ---- the allowlist -----------------------------------------------------------

def test_star_is_every_hand_this_machine_can_offer(cfg):
    everything = cfg.model_copy(update={"mind_tool_allowlist": EVERY_HAND,
                                        "search_backend": "off"})
    assert configured_names(everything) is None
    names = Hands(cfg=everything, clock=None).allowlist  # type: ignore[arg-type]
    assert "write_note" in names and "play_music" not in names
    assert "web_search" not in names, "a hand with its backend off is not offered"
    # …and a tool from somebody else's MCP server, which has no row in HANDS
    assert permits(everything, "their_tool")
    assert not permits(everything, "web_search")


def test_empty_is_none_and_a_list_is_exactly_that_list(cfg):
    """Empty is what unticking every box saves, so it cannot mean everything."""
    none = cfg.model_copy(update={"mind_tool_allowlist": ""})
    assert configured_names(none) == ()
    assert not permits(none, "write_note")
    some = cfg.model_copy(update={"mind_tool_allowlist": "read_note, set_timer"})
    assert permits(some, "read_note") and permits(some, "set_timer")
    assert not permits(some, "write_note") and not permits(some, "their_tool")


def test_the_chat_only_tools_are_hands_now():
    for name in ("create_goal", "propose_edit", "delete_skill"):
        assert name in HANDS, f"{name} would be unreachable under one rule"


# ---- a reply: the directive, and the refusal ---------------------------------

async def test_a_reply_is_offered_only_what_the_rule_permits(
        cfg, guard, timers, controller):
    chat = ScriptedChat([[f"Let me look. {LOOK}"], ["Nothing there."]])
    runner = FakeToolRunner()
    tb = make_toolbrain(cfg, guard, timers, controller, chat, runner=runner)
    assert "- list_notes —" in tb.directive()
    tb.set_hands_policy(lambda tool: tool != "list_notes")

    assert "- list_notes —" not in tb.directive()
    assert "- set_timer —" in tb.directive()

    raw: list[str] = []
    outcomes: list[dict] = []
    await collect(tb._stream_with_tools(
        [{"role": "user", "content": "what's in a?"}], raw, outcomes))
    assert runner.calls == [], "a hand she may not use is never dispatched"
    assert outcomes[0]["verdict"].startswith("denied: not one of her hands")


async def test_switching_her_hands_off_takes_them_out_of_every_reply(
        cfg, guard, timers, controller):
    tb = make_toolbrain(cfg, guard, timers, controller, ScriptedChat([]),
                        runner=FakeToolRunner())
    on = {"value": True}
    tb.set_hands_policy(lambda tool: on["value"])
    assert tb.directive()
    on["value"] = False                               # the switchboard, live
    assert tb.directive() == ""
    assert not tb.goal_creation_available


async def test_a_reply_may_chain_calls_up_to_the_cap(cfg, guard, timers,
                                                     controller):
    """Look, then act: two calls in one reply, each result back first."""
    chat = ScriptedChat([
        [f"Let me look. {LOOK}"],
        ['Setting it. [[set_timer {"minutes": 5, "label": "tea"}]]'],
        ["Done."],
    ])
    runner = FakeToolRunner()
    tb = make_toolbrain(cfg, guard, timers, controller, chat, runner=runner)
    spoken = "".join(await collect(tb._stream_with_tools(
        [{"role": "user", "content": "fix a"}], [], [])))
    assert [c[0] for c in runner.calls] == ["list_notes", "set_timer"]
    assert spoken.endswith("Done.")


# ---- a line she says unprompted ------------------------------------------------

async def test_a_line_she_says_unprompted_is_tool_free_by_default(cfg, guard, timers,
                                                                  controller):
    """HIGH-07: ambient/compose calls carry no tools by default so untrusted
    external excerpts (e.g. RESEARCH_TELL_CUE) cannot invoke conversational or
    MCP tools outside Mind Hands guardrails. Trusted callers may still opt in
    explicitly with `allow_tools=True` — `stream_ambient` files the directive
    with the stable blocks (§2.1); a caller that did not gets it at the end."""
    chat = ScriptedChat([[f"One second. {LOOK}"]])
    runner = FakeToolRunner()
    tb = make_toolbrain(cfg, guard, timers, controller, chat, runner=runner)
    messages = [{"role": "system", "content": "you are her"},
                {"role": "user", "content": "((tell them what came of it))"}]

    await collect(tb._stream_unprompted(messages))
    assert runner.calls == []
    assert "## TOOLS" not in chat.calls[0][0]["content"]
    assert "## TOOLS" not in messages[0]["content"]

    chat_opt = ScriptedChat([[f"One second. {LOOK}"], ["It came out lovely."]])
    runner_opt = FakeToolRunner()
    tb_opt = make_toolbrain(cfg, guard, timers, controller, chat_opt, runner=runner_opt)
    messages_opt = [{"role": "system", "content": "you are her"},
                    {"role": "user", "content": "((trusted cue))"}]
    said = "".join(await collect(tb_opt._stream_unprompted(messages_opt, allow_tools=True)))
    assert runner_opt.calls == [("list_notes", {"folder": "notes"})]
    assert "[[" not in said and said.endswith("It came out lovely.")
    assert "## TOOLS" in chat_opt.calls[0][0]["content"]
    assert "## TOOLS" in messages_opt[0]["content"], "the prompt log sees what was sent"


# ---- the chat notice -------------------------------------------------------------

def test_every_call_is_a_notice_in_the_chat_and_nowhere_else(cfg):
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    seen: list[dict] = []
    rt.hub.publish = lambda kind, payload, **kw: seen.append({"type": kind, **payload})

    with correlate.scope(kind=correlate.CHAT_TURN):
        rt.guard.audit("read_note", {"path": "notes/a.md"}, "ok", 3.0, "{}")
    with correlate.scope(kind=correlate.MIND_TOOL):
        rt.guard.audit("web_search", {"query": "tile adhesive"},
                       "denied: rate limit", 0.0, "")
    rt.guard.audit("(unparsed marker)", {}, "dropped: malformed marker", 0.0, "")

    rows = [m for m in rt.transcript if m["role"] == "tool"]
    assert [r["text"] for r in rows] == ["read_note · notes/a.md",
                                         "web_search · tile adhesive"]
    reply, own = rows
    assert "background" not in reply and own["background"] is True
    assert own["verdict"] == "denied" and own["why"] == "rate limit"
    assert [e["type"] for e in seen] == ["message", "message"]
    # …on the page and in the archive, never in the inbox or a prompt's window
    assert rt.inbox.unread()["count"] == 0
    assert any(r.get("role") == "tool" for r in rt.chatlog.tail(10))
    assert not any(r.get("w") for r in rt.chatlog.tail(10) if r.get("role") == "tool")


def test_her_switch_is_part_of_the_rule(cfg):
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    assert rt.hands_permit("write_note")
    rt.set_hands_enabled(False)
    assert not rt.hands_permit("write_note")


def test_a_mind_switched_on_live_keeps_her_hands_revoked(cfg, monkeypatch):
    """SPEC §31.3: the live switch builds the mind boot builds.

    Found live: hands off on the board, then mind switched on from the board —
    and the new mind came up with `granted` at its default, on, because the
    live path built its own MindLoop and never told it. The room's boot panel
    went on saying the mind was skipped, too."""
    import asyncio
    from types import SimpleNamespace

    from yurios.world import main as world_main

    built: list = []

    class Mind:
        def __init__(self, *args, **kwargs):
            self.granted = True
            self.hands = SimpleNamespace(guard=None)
            self.activity = SimpleNamespace(state="DORMANT")
            built.append(self)

        def set_hands_enabled(self, enabled):
            self.granted = enabled

        def set_hands_boot(self, settled):
            pass

        def set_tick_callback(self, cb):
            pass

        def hand_back(self):
            return []

        async def run(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(world_main, "MindLoop", Mind)
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    rt.autonomous = True
    rt.set_hands_enabled(False)

    def mind_line():
        return next(s for s in rt.boot.snapshot()["services"] if s["key"] == "mind")

    async def toggle():
        await rt.set_mind_enabled(True)
        assert mind_line()["state"] == "ready"
        await rt.set_mind_enabled(False)
        assert mind_line()["state"] == "skipped"

    asyncio.run(toggle())
    assert len(built) == 1 and built[0].granted is False


def test_a_notice_names_what_the_call_touched():
    assert tool_notice_text("set_timer", {"minutes": 5}) == "set_timer · 5 min"
    assert tool_notice_text("list_notes", {}) == "list_notes"
    long = tool_notice_text("web_search", {"query": "x" * 200})
    assert len(long) < 80 and long.endswith("…")


def test_a_read_notice_says_which_lines_it_read():
    """Three reads of one long note drew as three identical chips, which
    looked like her reading the same thing over and over."""
    path = "inbox/ClawHeart_Obsession_Archive.md"
    head = ('{\n  "path": "%s",\n  "start_line": 49,\n  "end_line": 142,\n'
            '  "line_count": 206,\n  "next_start_line": 143,' % path)[:200]
    assert tool_notice_text("read_note", {"path": path, "start_line": 49}, head) == (
        f"read_note · {path} · lines 49–142 of 206")
    # refused, so no answer: what she asked for
    assert tool_notice_text("read_note", {"path": "a.md", "start_line": 1,
                                          "end_line": 48}, "") == "read_note · a.md · lines 1–48"
    assert tool_notice_text("read_note", {"path": "a.md", "start_line": 49}) == (
        "read_note · a.md · from line 49")
    assert tool_notice_text("read_note", {"path": "a.md"}) == "read_note · a.md"
    # an empty note is not "lines 0–0"
    empty = '{"path": "a.md", "start_line": 0, "end_line": 0, "line_count": 0'
    assert tool_notice_text("read_note", {"path": "a.md"}, empty) == "read_note · a.md"


def test_a_notice_on_a_note_carries_the_note_so_the_page_can_open_it(cfg):
    """SPEC §7.3: the chip's path is a link to the note. The text clips a long
    path, so the whole one rides beside it, and a read says which lines."""
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    long_path = "research/" + "a" * 70 + ".md"
    head = '{"path": "notes/a.md", "start_line": 30, "end_line": 48, "line_count": 48,'
    rt.guard.audit("read_note", {"path": "notes/a.md", "start_line": 30}, "ok", 1.0, head)
    rt.guard.audit("write_note", {"path": long_path, "text": "x"}, "ok", 1.0, "{}")
    rt.guard.audit("delete_note", {"path": "notes/b.md"}, "ok", 1.0, "{}")
    rt.guard.audit("web_search", {"query": "notes/a.md"}, "ok", 1.0, "{}")

    read, wrote, deleted, searched = [m for m in rt.transcript if m["role"] == "tool"]
    assert read["note"] == "notes/a.md" and read["lines"] == [30, 48]
    assert wrote["note"] == long_path and "lines" not in wrote
    assert wrote["text"].endswith("…")              # the chip clipped it; the link did not
    assert "note" not in deleted                    # nothing left to open
    assert "note" not in searched


def test_a_search_notice_keeps_what_came_back_and_the_log_does_not(cfg):
    """SPEC §7.3: nothing else keeps a search's rows, so the chip does — from
    the whole answer, which reaches the observers and never the audit log."""
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    rows = [{"title": f"Result {i}", "url": f"https://example.com/{i}",
             "snippet": "words " * 200} for i in range(12)]
    full = json.dumps({"query": "tile adhesive", "results": rows})
    rt.guard.audit("web_search", {"query": "tile  adhesive"}, "ok", 1.0,
                   rt.guard.truncate(full), full=full)
    rt.guard.audit("web_search", {"query": "nothing"}, "ok", 1.0, "{}")

    found, empty = [m for m in rt.transcript if m["role"] == "tool"]
    assert found["query"] == "tile adhesive"
    assert len(found["results"]) == 10                      # bounded like a line is
    assert found["results"][3]["url"] == "https://example.com/3"
    assert len(found["results"][0]["snippet"]) <= 400
    assert "results" not in empty                           # nothing to show, no control
    logged = [json.loads(line) for line in rt.guard.log_path.read_text().splitlines()]
    assert all("full" not in line and len(line["result"]) <= 200 for line in logged)


def test_a_page_notice_carries_the_address_it_landed_on(cfg):
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    full = json.dumps({"url": "https://example.com/final", "title": "T",
                       "gist": "g", "text": "x" * 5000})
    rt.guard.audit("read_page", {"url": "https://example.com/start"}, "ok", 1.0,
                   full[:600], full=full)
    rt.guard.audit("read_page", {"url": "https://example.com/refused"},
                   "denied: rate limit", 0.0, "")
    landed, refused = [m for m in rt.transcript if m["role"] == "tool"]
    assert landed["url"] == "https://example.com/final"
    assert refused["url"] == "https://example.com/refused"


def test_a_page_she_read_is_found_on_her_shelf_by_its_address(cfg):
    from fastapi.testclient import TestClient

    from yurios.world.research import _doc_name, as_document

    app = create_app(cfg, brain=FakeBrain())
    shelf = cfg.vault_dir / "knowledge" / "reference"
    shelf.mkdir(parents=True, exist_ok=True)
    page = {"url": "https://example.com/a", "title": "A page", "text": "body"}
    (shelf / _doc_name(page)).write_text(as_document(page, retrieved="2026-11-12T22:00:00"))
    client = TestClient(app)

    got = client.get("/api/mind/research/page", params={"url": page["url"]})
    assert got.status_code == 200 and got.json()["text"].startswith("# A page")
    assert client.get("/api/mind/research/page",
                      params={"url": "https://example.com/b"}).status_code == 404
    assert client.get("/api/mind/research/page",
                      params={"url": "file:///etc/passwd"}).status_code == 400


def test_both_ways_her_hands_run_hand_the_observers_the_whole_answer(
        cfg, clock, timers, controller):
    """The chat's `ToolBrain._execute` and the mind's `Hands.call` each have the
    untruncated answer in hand when they audit; each must pass it on, or a
    search chip has nothing past the first 600 characters to draw."""
    import asyncio

    from yurios.mind.hands import Hands
    from yurios.world.brain import ToolCall
    from yurios.world.tools.guard import Guard

    cfg.search_backend = "fake"
    rows = [{"title": f"R{i}", "url": f"https://e.com/{i}", "snippet": "s" * 300}
            for i in range(5)]
    runner = FakeToolRunner(results={"web_search": {"query": "q", "results": rows}})
    guard = Guard(rates_per_min={"web_search": 60}, log_dir=cfg.tool_log_dir, clock=clock)
    seen: list[dict] = []
    guard.observe(seen.append)

    tb = make_toolbrain(cfg, guard, timers, controller, ScriptedChat([]), runner=runner)
    asyncio.run(tb._execute(ToolCall("web_search", {"query": "q"})))
    hands = Hands(cfg, guard.clock, guard=guard, runner=lambda: runner)
    asyncio.run(hands.execute("web_search", {"query": "q2"}, timeout_s=5))

    assert len(seen) == 2
    for line in seen:
        assert line["verdict"] == "ok", line
        assert len(line["result"]) <= 200
        assert json.loads(line["full"])["results"][4]["url"] == "https://e.com/4"


# ---- her own work: a step chains ---------------------------------------------------

def _hands(rig, **extra):
    from yurios.mind.hands import build_guard
    rig.mind.cfg = rig.mind.cfg.model_copy(update={
        "mind_tools_enabled": True, "mind_tool_allowlist": "*", **extra})
    rig.mind.hands.cfg = rig.mind.cfg
    rig.mind.hands.guard = build_guard(rig.mind.cfg, rig.clock)


async def test_a_goal_step_reads_then_writes_then_finishes(cfg, seeded_vault):
    runner = FakeToolRunner(results={"read_note": json.dumps(
        {"path": "notes/tiles.md", "text": "grout: grey"})})
    utility = ScriptedUtility(
        'think see what I wrote\nuse read_note {"path": "notes/tiles.md"}',
        'use append_note {"path": "notes/tiles.md", "text": "adhesive: C2"}',
        "think both halves are down — goal complete")
    rig = make_mind(cfg, seeded_vault, utility=utility, tools=runner)
    _hands(rig)
    goal = rig.mind.goals.add("finish the tile notes", kind="task", priority=0.95)

    trace = await rig.mind.tick()

    assert [c[0] for c in runner.calls] == ["read_note", "append_note"]
    assert trace["acted"]["result"].endswith("read_note (ok), append_note (ok)")
    assert [t["tool"] for t in trace["acted"]["tools"]] == ["read_note", "append_note"]
    assert rig.mind.goals.get(goal.id).state == "done"
    # the second call was asked with the first one's result in hand
    step = [c for c in utility.calls if "advancing one of your own goals"
            in c[0]["content"].lower()]
    assert "grout: grey" in step[1][-1]["content"]


async def test_a_step_stops_at_the_cap(cfg, seeded_vault):
    line = 'use write_note {{"path": "n{}.md", "text": "x"}}'
    utility = ScriptedUtility(*[line.format(i) for i in range(5)])
    runner = FakeToolRunner()
    rig = make_mind(cfg, seeded_vault, utility=utility, tools=runner)
    _hands(rig, tool_max_calls_per_turn=2)
    rig.mind.goals.add("write five notes", kind="task", priority=0.95)

    await rig.mind.tick()
    assert len(runner.calls) == 2, "past the cap a `use` line is dropped, not run"


# ---- a night's job in her own voice -----------------------------------------------

async def test_a_job_in_her_voice_may_use_her_hands_and_extraction_may_not(
        cfg, seeded_vault):
    runner = FakeToolRunner()
    rig = make_mind(cfg, seeded_vault, tools=runner)
    _hands(rig)
    replies = iter(['use read_note {"path": "diary/2026-07-05.md"}',
                    "Dear diary: the rain again."])

    async def utility(messages, **params):
        return next(replies)

    ctx = rig.mind.dreams._context()
    ctx.utility = utility
    ctx.soul = "full"
    assert await ctx.ask("write your diary", "today") == "Dear diary: the rain again."
    assert runner.calls == [("read_note", {"path": "diary/2026-07-05.md"})]
    # the debug page's transcript is the prompt that was sent, not a summary of it
    assert "## YOUR HANDS" in ctx.exchanges[-1].system

    runner.calls.clear()
    ctx.soul = "off"                                    # consolidation is extraction
    replies = iter(['use read_note {"path": "x.md"}'])
    await ctx.ask("list the facts", "today")
    assert runner.calls == []

    ctx.soul, ctx.dry_run = "full", True                # a rehearsal touches nothing
    replies = iter(['use read_note {"path": "x.md"}'])
    await ctx.ask("write your diary", "today")
    assert runner.calls == []


def test_the_hands_before_answer_block_is_additive():
    text = handwork.HANDS_BEFORE_ANSWER.format(cap=3, catalog="  use x {}")
    assert "give your answer exactly as asked above" in text



def test_a_goal_step_hears_what_was_said_not_the_tool_notices(cfg, seeded_vault):
    """`said_since` labels every row that isn't yours as hers. A notice read
    that way is her "saying" `list_notes · diary` — and forty of them push the
    real conversation out of the window it reads."""
    from types import SimpleNamespace

    from yurios.mind.goalwork import said_since

    loop = make_mind(cfg, seeded_vault).mind
    log = loop.brain.state.sessions.log
    log.add({"id": "u1", "role": "user", "text": "how did the tiles go?",
             "ts": "2026-09-24T10:00:00"})
    for i in range(45):
        log.add({"id": f"t{i}", "role": "tool", "tool": "list_notes",
                 "text": "list_notes · diary", "ts": "2026-09-24T10:01:00"})
    goal = SimpleNamespace(created="2026-09-24T09:00:00")

    heard = said_since(loop, goal)  # type: ignore[arg-type]
    assert "how did the tiles go?" in heard
    assert "list_notes" not in heard




def test_the_read_hand_names_the_soul_path_she_reads_before_an_edit():
    """A goal step sees this row, never the tool's description: without it,
    the `propose_edit` row's "first read it with read_note" pointed at a hand
    that said it only read desk notes."""
    from yurios.mind.hands import HANDS
    assert "soul/PERSONA.md" in HANDS["read_note"].does
    assert "read_note" in HANDS["propose_edit"].does
