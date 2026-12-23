"""The delivery chain under the mind, end to end and offline (SPEC §2.6, §18.2a, §18.4, §32.5).

Every mind test builds its loop with `make_mind`, which hands `MindLoop` a
`PostRecorder` where the host hands it `Runtime.post_message`. So everything
below that seam — the transcript ring, `conversation.jsonl`, the `message`
event, the inbox, its unread count, the room's acknowledgement — was mocked by
the whole battery and exercised by none of it. A picture that reached
`post_message` and got no further was, to the suite, indistinguishable from one
that landed in the chat. `scripts/live_check.py` covers the chain with a real
model; these cover it with none, so the ordinary gate sees it too.

Each test builds one real `Runtime` the way `start_async` does — the real
ToolBrain on fake models, its mind from `_build_mind()`, on a VirtualClock —
and asserts against the files on disk and the event a subscriber receives.
Removing any one link (the ring append, the log write, the publish, the inbox
filing, the acknowledgement) fails at least one of them.
"""
from __future__ import annotations

import asyncio
import datetime
import json

import pytest

pytest.importorskip("fastapi")
from starlette.testclient import TestClient                   # noqa: E402

from yurios.app import vaultgit                               # noqa: E402
from yurios.kernel.clock import VirtualClock                  # noqa: E402
from yurios.mind.acts import deliver_report                   # noqa: E402
from yurios.mind.lane import OWN, BackgroundLane              # noqa: E402
from yurios.world.main import create_app                      # noqa: E402

from .conftest import SIM_START, CannedChat, FakeEmbedder, FakeUtility  # noqa: E402

LINE = "Hey — how did it go?"
SHOT = {"image_url": "/selfies/1791023350-03ab0cad.png", "selfie_id": "03ab0cad",
        "detail": "window seat, rain behind", "deliver": "vault"}


def _house(cfg, vault, clock):
    """One character's app and runtime, built the host's way, minus the
    wall-clock task: the test ticks her mind itself."""
    app_cfg = cfg.model_copy(update={
        "tools_backend": "off", "vault_dir": vault, "mind_seed": 7,
        "embed_dim": FakeEmbedder.dim,
        "corpus_dir": vault.parent / "corpus",
        "trace_dir": vault.parent / "traces",
        "tool_log_dir": vault.parent / "tool-logs"})
    app = create_app(app_cfg, chat_model=CannedChat(f"[tender] {LINE}"),
                     utility_model=FakeUtility(), embedder=FakeEmbedder(),
                     clock=clock)
    rt = app.state.rt
    rt.mind = rt._build_mind()
    return app, rt


def _drain(q, into: list[dict]) -> None:
    """Keep what a room would have drawn. Drained every tick, because a full
    subscriber queue drops events by design and forty hours of ticks fill it."""
    while not q.empty():
        event = q.get_nowait()
        if event.get("type") == "message":
            into.append(event)


async def _run(rt, q, seen: list[dict], *, hours: float) -> None:
    end = rt.clock.now() + hours * 3600
    for _ in range(4000):
        if rt.clock.now() >= end:
            break
        await rt.mind.tick()
        _drain(q, seen)
        rt.clock.advance(max(rt.mind.cadence(), 1.0))
        rt.timers.poll()
    _drain(q, seen)


def _promise_a_reach_out(rt) -> None:
    """The case the inbox exists for (test_inbox.py): a promise to ask how the
    interview went, falling due while nobody is in the room."""
    bus = rt.mind.bus
    bus.post("user_message", {"text": "the big interview is tomorrow evening. "
                                      "wish me luck"}, source="voice")
    bus.post("turn_committed", {"text": "the big interview is tomorrow evening. "
                                        "wish me luck",
                                "reply": "You'll be great.", "tool_outcomes": []},
             source="voice")


async def _absent_with_a_due_goal(rt, *, product: dict | None = None):
    _promise_a_reach_out(rt)
    await rt.mind.tick()
    rt.mind.bus.post("user_absent", {}, source="frontend")
    due = datetime.datetime(2026, 7, 7, 18, 0)
    goal = rt.mind.goals.add("ask how the interview went", kind="reach_out",
                             priority=0.8, due=due.isoformat(timespec="seconds"),
                             commitment="single-minded",
                             provenance="promise:her-own-words")
    if product:
        rt.mind.goals.update(goal.id, meta={"product": dict(product)})
    return goal


def _conversation_rows(vault) -> list[dict]:
    path = vault / "state" / "conversation.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _inbox_rows(vault) -> list[dict]:
    vaultgit.settle(vault)      # filed on the loop, written on the writer's thread (§15.4)
    path = vault / "state" / "inbox.json"
    return json.loads(path.read_text(encoding="utf-8"))["entries"]


def _assert_reached_every_link(rt, vault, seen: list[dict], entry: dict) -> dict:
    """The four links of one delivered line, each checked on its own by id.
    Returns the inbox row."""
    mid = entry["id"]
    assert any(e.get("id") == mid for e in rt.transcript), \
        "the line never reached the transcript ring"
    rows = [r for r in _conversation_rows(vault) if r.get("id") == mid]
    assert rows, "the line never reached conversation.jsonl — the next boot draws nothing"
    assert rows[0].get("proactive") is True and rows[0].get("unheard") is True
    events = [e for e in seen if e.get("id") == mid]
    assert len(events) == 1, f"a room got {len(events)} `message` events for the line"
    assert events[0].get("unheard") is True, "an open page could never clear its badge"
    filed = [r for r in _inbox_rows(vault) if r.get("id") == mid]
    assert len(filed) == 1, "the line never reached the inbox on disk"
    assert filed[0]["read"] is False
    assert rt.inbox.unread()["count"] >= 1
    return filed[0]


def _acknowledge(app, vault) -> int:
    """What the chat view does once it has drawn the pending run (§32.5)."""
    marked = TestClient(app).post("/api/inbox/read").json()["marked"]
    assert all(r["read"] for r in _inbox_rows(vault)), \
        "the acknowledgement never reached the inbox on disk"
    return marked


# ---- the mind's own deliveries, through the real runtime --------------------

@pytest.mark.parametrize("held", [False, True])
async def test_a_decided_reach_out_bypasses_a_busy_or_held_lane(cfg, seeded_vault, held):
    clock = VirtualClock(start=SIM_START.timestamp())
    _, rt = _house(cfg, seeded_vault, clock)
    lane = rt.mind.lane = BackgroundLane()
    q = rt.hub.subscribe()
    goal = rt.mind.goals.add("send the reply", kind="reach_out", priority=0.95,
                             meta={"say": LINE, "decided": True})
    async with lane.slot(character="mia", name="Mia", key="muse", what="muse",
                         rank=OWN, clock=clock):
        if held:
            lane.configure(hold=lambda: "disk low")
        await asyncio.wait_for(rt.mind.tick(), timeout=5)
        assert rt.mind.goals.get(goal.id).state == "done"
        assert not lane.snapshot()["queued"]
    seen = []
    _drain(q, seen)
    entry = next(e for e in rt.transcript if e.get("text") == LINE)
    _assert_reached_every_link(rt, seeded_vault, seen, entry)


async def test_a_reach_out_into_an_empty_room_reaches_every_link(cfg, seeded_vault):
    clock = VirtualClock(start=SIM_START.timestamp())
    app, rt = _house(cfg, seeded_vault, clock)
    q = rt.hub.subscribe()           # an adapter on the bus — not company (§16.2)
    seen: list[dict] = []
    assert rt.hub.viewers == 0

    await _absent_with_a_due_goal(rt)
    await _run(rt, q, seen, hours=40)

    filed = [e for e in rt.transcript if e.get("proactive") and e.get("unheard")]
    assert filed, "she never reached out into the empty room"
    entry = filed[0]
    assert LINE in entry["text"]
    row = _assert_reached_every_link(rt, seeded_vault, seen, entry)
    assert row["kind"] != "report" and row["text"] == entry["text"]

    assert _acknowledge(app, seeded_vault) >= 1
    assert rt.inbox.unread()["count"] == 0


async def test_a_held_picture_reaches_every_link(cfg, seeded_vault):
    clock = VirtualClock(start=SIM_START.timestamp())
    app, rt = _house(cfg, seeded_vault, clock)
    q = rt.hub.subscribe()
    seen: list[dict] = []

    await _absent_with_a_due_goal(rt, product=SHOT)
    await _run(rt, q, seen, hours=40)

    pictures = [e for e in rt.transcript
                if e.get("image_url") == SHOT["image_url"] and e.get("unheard")]
    assert pictures, "the picture the goal was holding was never sent"
    entry = pictures[0]
    row = _assert_reached_every_link(rt, seeded_vault, seen, entry)
    assert row["image_url"] == SHOT["image_url"]
    assert row["selfie_id"] == SHOT["selfie_id"]
    conv = next(r for r in _conversation_rows(seeded_vault) if r["id"] == entry["id"])
    assert conv["image_url"] == SHOT["image_url"], \
        "a restored picture must not come back as a blank line"
    assert rt.inbox.unread()["selfies"] >= 1   # the tile says a picture is waiting

    _acknowledge(app, seeded_vault)
    assert rt.inbox.unread() == {"count": 0, "selfies": 0, "latest": None}


async def test_a_nights_report_reaches_every_link(cfg, seeded_vault):
    clock = VirtualClock(start=SIM_START.timestamp())
    app, rt = _house(cfg, seeded_vault, clock)
    q = rt.hub.subscribe()
    seen: list[dict] = []

    deliver_report(rt.mind, title="Morning brief", path="workspace/brief.md",
                   summary="Your morning brief is on my desk.", job="brief")
    _drain(q, seen)

    entry = next(e for e in rt.transcript if e.get("report_path"))
    row = _assert_reached_every_link(rt, seeded_vault, seen, entry)
    assert row["kind"] == "report"
    assert (row["report_path"], row["report_title"], row["report_job"]) == \
        ("workspace/brief.md", "Morning brief", "brief")
    assert seen[-1]["report_path"] == "workspace/brief.md"   # the card the page opens

    assert _acknowledge(app, seeded_vault) == 1


# ---- across a restart ---------------------------------------------------------

async def test_a_line_posted_before_a_restart_is_still_waiting_after_it(
        cfg, seeded_vault):
    """She files it at 4am; the daemon restarts at 6; you open the room at 9.
    The ring is rebuilt from `conversation.jsonl` and the badge from
    `inbox.json` — and the acknowledgement made after the restart holds
    across the next one."""
    clock = VirtualClock(start=SIM_START.timestamp())
    app, rt = _house(cfg, seeded_vault, clock)
    deliver_report(rt.mind, title="Morning brief", path="workspace/brief.md",
                   summary="Your morning brief is on my desk.", job="brief")
    mid = next(e for e in rt.transcript if e.get("report_path"))["id"]
    del app, rt                                    # the process goes away

    app2, rt2 = _house(cfg, seeded_vault, clock)
    c = TestClient(app2)
    history = c.get("/api/history").json()["messages"]
    restored = [m for m in history if m.get("id") == mid]
    assert restored, "the line is gone from the column after a restart"
    assert restored[0]["report_path"] == "workspace/brief.md"
    waiting = c.get("/api/inbox").json()
    assert [e["id"] for e in waiting["entries"]] == [mid]
    assert waiting["unread"]["count"] == 1

    assert c.post("/api/inbox/read").json()["marked"] == 1

    _, rt3 = _house(cfg, seeded_vault, clock)
    assert rt3.inbox.unread()["count"] == 0, "the acknowledgement did not survive a restart"
    assert any(e.get("id") == mid for e in rt3.transcript), \
        "reading the line must not take it out of the column"


async def test_goal_question_has_one_delivery_even_after_an_interrupted_save(cfg, seeded_vault):
    from yurios.mind import questions

    clock = VirtualClock(start=SIM_START.timestamp())
    _, rt = _house(cfg, seeded_vault, clock)
    queue = rt.hub.subscribe()
    goal = rt.mind.goals.add("Make us a picture", priority=.9)
    q = questions.prepare(rt.mind, goal.id, {"question":"Where?", "choices":["café","roof"],
                                              "missing_detail":"location"})
    rt.mind.goals.update(goal.id, state="waiting", meta={"question":q})
    clock.advance(60)
    await rt.mind.tick()
    seen = []
    _drain(queue, seen)
    entry, = seen
    assert entry["question_id"] == q["id"]
    _assert_reached_every_link(rt, seeded_vault, seen, entry)
    # A crash after transcript append, before the parent could be stamped.
    rt.mind.goals.update(goal.id, meta={"question":q})
    _, restarted = _house(cfg, seeded_vault, clock)
    clock.advance(60)
    await restarted.mind.tick()
    assert len([r for r in _conversation_rows(seeded_vault) if r.get("id") == q["id"]]) == 1
    assert questions.pending(restarted.mind)[0]["message"] == entry["id"]
