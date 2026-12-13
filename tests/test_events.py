"""The event hub + /api/events (SPEC §4, §10, §2.6) — the one outbound bus,
over the unit surface and the real SSE route."""
from __future__ import annotations

import asyncio
import json

import pytest

from yurios.kernel.hub import EventHub

pytest.importorskip("fastapi")
from starlette.testclient import TestClient           # noqa: E402

from yurios.desktop.voice.backends.fakes import FakeBrain    # noqa: E402
from yurios.world.main import create_app                     # noqa: E402


# ---- the hub itself --------------------------------------------------------

async def test_publish_reaches_every_subscriber_typed():
    hub = EventHub()
    q1, q2 = hub.subscribe(), hub.subscribe()
    hub.publish("message", {"role": "user", "text": "hi"})
    for q in (q1, q2):
        ev = q.get_nowait()
        assert ev == {"type": "message", "role": "user", "text": "hi"}


async def test_sticky_recorded_before_any_subscriber_then_replayed():
    hub = EventHub()
    # nobody listening yet (startup: set_rain runs before the first page opens)
    hub.publish("avatar", {"op": "rain", "intensity": 0.6}, sticky=("rain", ""))
    q = hub.subscribe()
    assert q.get_nowait() == {"type": "avatar", "op": "rain", "intensity": 0.6}


async def test_sticky_last_write_per_key_wins():
    hub = EventHub()
    hub.subscribe()
    hub.publish("avatar", {"op": "rain", "intensity": 0.2}, sticky=("rain", ""))
    hub.publish("avatar", {"op": "rain", "intensity": 0.9}, sticky=("rain", ""))
    q = hub.subscribe()
    replayed = [q.get_nowait() for _ in range(q.qsize())]
    assert replayed == [{"type": "avatar", "op": "rain", "intensity": 0.9}]


async def test_unsubscribe_stops_delivery_and_counts():
    hub = EventHub()
    q = hub.subscribe()
    assert hub.subscribers == 1
    hub.unsubscribe(q)
    assert hub.subscribers == 0
    hub.publish("message", {"text": "x"})
    assert q.empty()


async def test_a_drain_is_not_a_viewer():
    """Telegram and notify subscribe for delivery. They are not company."""
    hub = EventHub()
    drain = hub.subscribe()
    page = hub.subscribe(viewer=True)
    assert hub.subscribers == 2
    assert hub.viewers == 1
    hub.unsubscribe(page)
    assert hub.viewers == 0
    assert hub.subscribers == 1
    hub.unsubscribe(drain)
    assert hub.subscribers == 0


async def test_turns_idle_gates_on_the_turn_lifecycle(cfg):
    """Runtime.wait_turns_idle — the selfie parker's quiet gate (§7.6): set
    while no turn is in flight, cleared from turn_started until the matching
    turn_ended, counting overlapping turns (a reply + her ambient line)."""
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    assert rt.turns_idle.is_set()
    rt.turn_started()
    assert not rt.turns_idle.is_set()
    rt.turn_started()
    rt.turn_ended()
    assert not rt.turns_idle.is_set()          # one turn still in flight
    rt.turn_ended()
    assert rt.turns_idle.is_set()
    await asyncio.wait_for(rt.wait_turns_idle(), 1)   # returns at once when idle


async def test_a_text_turn_says_she_is_typing_until_her_first_word(cfg):
    """SPEC §2.6: the wait between your line and her first draft is hers to
    show. Sticky `typing` on when the stream starts, off the moment the first
    draft lands — so a room opened mid-turn draws it and no room is left with
    dots for a turn nobody is running."""
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    q = rt.hub.subscribe()
    await rt.turns.run("hello", channel="web")
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    wire = [(e["type"], e.get("on")) for e in events
            if e["type"] in ("typing", "draft", "message")]
    assert wire[0] == ("message", None)           # your line is drawn first
    typing_on = wire.index(("typing", True))
    first_draft = wire.index(("draft", None))
    assert typing_on < first_draft                # before a word of hers
    # and gone the instant there is something to read, not at the commit
    assert wire[first_draft + 1] == ("typing", False)
    assert rt.hub.sticky["typing"] == {"type": "typing", "on": False}


async def test_a_turn_that_says_nothing_does_not_leave_her_typing(cfg):
    """The `on` is sticky, so it is the turn's job to take it down on every
    path — a reply that never came must not leave every open room showing her
    typing forever (§2.6)."""
    from yurios.world.turns import EmptyReply

    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain(reply="")).state.rt
    with pytest.raises(EmptyReply):
        await rt.turns.run("hello", channel="web")
    assert rt.hub.sticky["typing"] == {"type": "typing", "on": False}


async def test_a_conversation_that_just_spoke_is_not_an_arrival(cfg):
    """SPEC §9.8: a page reload inside a live thread must not be greeted — the
    opener would say "there you are" over the sentence you were typing. The ring
    is what is read, so a restart (which empties `greeted`) cannot resurrect the
    arrival either."""
    import datetime

    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain()).state.rt

    fresh = rt.brain.resolve_session(None)
    assert rt.turns.greet_is_moot(fresh) is False      # nothing said yet

    now = datetime.datetime.fromtimestamp(rt.clock.now()).isoformat(timespec="seconds")
    rt.transcript.append({"role": "user", "text": "still here", "ts": now})
    assert rt.turns.greet_is_moot(rt.brain.resolve_session(None)) is True

    old = datetime.datetime.fromtimestamp(rt.clock.now() - 3600).isoformat(timespec="seconds")
    rt.transcript[-1]["ts"] = old                      # an hour of silence
    rt.greeted.clear()                                 # a fresh arrival, as after a restart
    assert rt.turns.greet_is_moot(rt.brain.resolve_session(None)) is False


async def test_greet_itself_keeps_the_rules_not_only_the_route(cfg):
    """SPEC §9.8: the web route asks `greet_is_moot` before the gate, but a
    turn can land while the greeting waits — and `greet` has other callers. So
    `greet` asks again under its own lock: a live thread gets no opener, and
    no model call is made for one."""
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    rt.post_message("user", "one sec")
    before = len(rt.transcript)
    out = await rt.turns.greet(channel="web")
    assert out["message"] is None
    assert len(rt.transcript) == before


async def test_two_of_her_lines_into_silence_are_not_an_invitation(cfg):
    """SPEC §9.8: two unanswered bubbles are already a question. The room does
    not call her for a third — her own work (journal, a goal) is the place for
    it, and the mind already owns that."""
    import datetime

    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    old = datetime.datetime.fromtimestamp(rt.clock.now() - 3600).isoformat(timespec="seconds")

    rt.transcript.extend([
        {"role": "user", "text": "hey", "ts": old},
        {"role": "assistant", "text": "one", "ts": old},
        {"role": "assistant", "text": "two", "ts": old},
    ])
    assert rt.turns.greet_is_moot(rt.brain.resolve_session(None)) is True

    rt.transcript[-1]["role"] = "user"                 # the second one answered
    rt.greeted.clear()
    assert rt.turns.greet_is_moot(rt.brain.resolve_session(None)) is False


async def test_a_murmur_is_not_a_bubble_waiting_for_an_answer(cfg):
    """SPEC §9.8/§15.5: a line she said to herself wants nothing back, so three
    of them are not a stack of questions — only lines addressed to you count."""
    import datetime

    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    old = datetime.datetime.fromtimestamp(rt.clock.now() - 3600).isoformat(timespec="seconds")

    rt.transcript.extend([
        {"role": "user", "text": "hey", "ts": old},
        *[{"role": "assistant", "text": "quiet in here", "ts": old,
           "proactive": True, "origin": "murmur"} for _ in range(3)],
    ])
    assert rt.turns.greet_is_moot(rt.brain.resolve_session(None)) is False

    rt.transcript.append({"role": "assistant", "text": "you there?", "ts": old,
                          "proactive": True})
    rt.transcript.append({"role": "assistant", "text": "still there?", "ts": old,
                          "proactive": True})
    rt.greeted.clear()
    assert rt.turns.greet_is_moot(rt.brain.resolve_session(None)) is True


async def test_the_memory_write_names_itself_in_the_room(cfg):
    """SPEC §2.6: the post-turn memory write holds the one inference gate, so
    the room is told what is holding it — a sticky `busy {on, label}` — and told
    when it lets go. Without it the wait reads as her composing, which is not
    what she is doing."""
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    q = rt.hub.subscribe()
    await rt.turns.run("hello", channel="web")
    events = []
    while not q.empty():
        events.append(q.get_nowait())

    busy = [(e["on"], e["label"]) for e in events if e["type"] == "busy"]
    assert busy == [(True, "writing in her journal"), (False, "")]

    kinds = [e["type"] for e in events]
    last_message = len(kinds) - 1 - kinds[::-1].index("message")
    assert kinds.index("busy") > last_message, "the label must follow her reply"
    assert rt.hub.sticky["busy"] == {"type": "busy", "on": False, "label": ""}


async def test_overlapping_holders_keep_the_room_told(cfg):
    """SPEC §2.6: holders of the model may overlap. The newest label is the
    one shown, and the first to return must not announce the model free while
    the other still holds it."""
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    async with rt.busy("writing in her journal"):
        async with rt.busy("dreaming"):
            assert rt.hub.sticky["busy"]["label"] == "dreaming"
        assert rt.hub.sticky["busy"] == {"type": "busy", "on": True,
                                         "label": "writing in her journal"}
    assert rt.hub.sticky["busy"] == {"type": "busy", "on": False, "label": ""}


async def test_her_reply_names_the_request_it_answers(cfg):
    """SPEC §10.5: the room releases its composer on her committed line, so the
    line has to say *whose* request it answers — a reply to Telegram or to
    another tab must not unlock this one. The key is `reply_to`, never
    `client_id`: that one is the user line's, and the column confirms a
    pending line by it."""
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    await rt.turns.run("hello", channel="web", client_id="tab-1")
    user, her = rt.transcript[-2], rt.transcript[-1]
    assert user["role"] == "user" and user["client_id"] == "tab-1"
    assert "reply_to" not in user
    assert her["role"] == "assistant" and her["reply_to"] == "tab-1"
    assert "client_id" not in her

    await rt.turns.run("and from the bot", channel="telegram")
    assert "reply_to" not in rt.transcript[-1]


async def test_a_turn_is_counted_on_the_process_wide_door(cfg):
    """A neighbour's camera may lend out the model THIS character's turn is
    streaming from (§7.6a — the park lends every LLM LM Studio has loaded),
    and it waits on the shared door's count, not on this runtime's
    `turns_idle`. So a live turn must hold the door's idle flag too — and a
    stray `turn_ended` must not spend somebody else's count."""
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    rt = create_app(cfg, brain=FakeBrain()).state.rt
    rt.turn_ended()                            # stray: nothing to give back
    rt.park_gate.enter()                       # a neighbour's live turn
    rt.turn_started()
    rt.turn_ended()
    assert not rt.park_gate._idle.is_set()     # the neighbour's still counts
    rt.park_gate.leave()
    assert rt.park_gate._idle.is_set()
    rt.turn_started()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(rt.park_gate.wait_idle(timeout_s=5), 0.05)
    rt.turn_ended()
    await asyncio.wait_for(rt.park_gate.wait_idle(timeout_s=5), 1)


# ---- the SSE route over the real app ---------------------------------------
# Neither starlette's TestClient nor httpx's ASGITransport can read a response
# that never ends (both buffer to completion), so the route is exercised with
# the stop flag pre-set: the stream yields the hello + the sticky replay and
# terminates cleanly — exactly the shutdown discipline the route promises.
# Live fan-out (publish → every subscriber queue) is the hub tests above; the
# whole wire is driven for real by scripts/demo_avatar.py and the live run.

@pytest.fixture
def client(cfg):
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    app = create_app(cfg, brain=FakeBrain())
    with TestClient(app) as c:
        c.app = app
        yield c


def sse_events(body: str) -> list[dict]:
    return [json.loads(line[len("data: "):])
            for line in body.splitlines() if line.startswith("data: ")]


def test_stream_opens_with_hello_then_sticky_and_honours_the_stop_flag(client):
    rt = client.app.state.rt
    rt.loop.call_soon_threadsafe(rt.stopping.set)   # shutdown began: stream must end
    r = client.get("/api/events")
    assert r.headers["content-type"].startswith("text/event-stream")
    events = sse_events(r.text)
    assert events[0] == {"type": "hello", "character": "yuri"}
    assert {"type": "brain", "chat_model": rt.cfg.chat_model, "chat_device": None,
            "chat_thinking": rt.cfg.chat_thinking} in events
    # The rain is off by default (SPEC §6.2): no weather, so no scene to replay.
    assert not [e for e in events if e.get("op") == "rain"]
    assert rt.hub.subscribers == 0                 # unsubscribed on the way out


def test_rain_the_house_asked_for_is_the_startup_scene(cfg):
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False,
                                 "rain_intensity": 0.4})
    app = create_app(cfg, brain=FakeBrain())
    with TestClient(app) as c:
        rt = app.state.rt
        rt.loop.call_soon_threadsafe(rt.stopping.set)
        events = sse_events(c.get("/api/events").text)
    assert {"type": "avatar", "op": "rain",       # startup scene, replayed sticky
            "intensity": 0.4} in events


def test_pending_timers_have_a_read_route_and_sticky_state(client):
    rt = client.app.state.rt
    rt.timers.add(id="t1", label="tea", seconds=600)

    response = client.get("/api/timers")
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["timers"][0] == {
        "id": "t1", "label": "tea", "due": rt.timers.pending()[0].due}
    assert rt.hub.sticky["timers"] == {
        "type": "timers", **response.json()}

    rt.timers.pending()[0].due = rt.clock.now()
    rt.timers.poll()
    assert rt.hub.sticky["timers"] == {"type": "timers", "timers": []}


def test_the_room_can_cancel_a_running_timer(client):
    """§7.5: the panel's cancel button. The board's own write, at once, and the
    sticky snapshot every open room redraws from goes with it."""
    rt = client.app.state.rt
    rt.timers.add(id="t1", label="tea", seconds=600)
    rt.timers.add(id="t2", label="the oven", seconds=900)

    response = client.post("/api/timers/t1/cancel")

    assert response.json() == {"cancelled": True, "id": "t1", "label": "tea"}
    assert [t["id"] for t in client.get("/api/timers").json()["timers"]] == ["t2"]
    assert [t["id"] for t in rt.hub.sticky["timers"]["timers"]] == ["t2"]
    assert client.post("/api/timers/t1/cancel").status_code == 404


def test_a_message_posted_before_attach_is_in_the_sticky_free_backfill(client):
    """Chat history is /api/history's job, not the stream's: a late page gets
    hello + sticky scene only, and backfills the transcript over HTTP."""
    rt = client.app.state.rt
    rt.loop.call_soon_threadsafe(rt.post_message, "user", "before attach")
    rt.loop.call_soon_threadsafe(rt.stopping.set)
    events = sse_events(client.get("/api/events").text)
    assert all(e["type"] != "message" for e in events)
    assert any(m["text"] == "before attach"
               for m in client.get("/api/history").json()["messages"])


def test_history_backfills_the_transcript_ring(client):
    rt = client.app.state.rt
    rt.loop.call_soon_threadsafe(rt.post_message, "user", "hello there")
    rt.loop.call_soon_threadsafe(
        lambda: rt.post_message("assistant", "hi~", proactive=True))
    for _ in range(50):
        if len(rt.transcript) == 2:
            break
        import time
        time.sleep(0.02)
    r = client.get("/api/history")
    assert r.headers["cache-control"] == "no-store"   # SPEC §2.6: live transcript
    d = r.json()
    roles = [(m["role"], m.get("proactive", False)) for m in d["messages"]]
    assert roles == [("user", False), ("assistant", True)]
    assert all(m["id"] and m["ts"] for m in d["messages"])   # dedup + clock keys


def test_transcript_ring_is_bounded(client):
    rt = client.app.state.rt

    def flood():
        for i in range(250):
            rt.post_message("user", f"m{i}")
    rt.loop.call_soon_threadsafe(flood)
    for _ in range(100):
        if len(rt.transcript) == 200 and rt.transcript[-1]["text"] == "m249":
            break
        import time
        time.sleep(0.02)
    assert len(rt.transcript) == 200                    # the ring holds


def test_selfie_route_404s_outside_the_flat_dir(client):
    assert client.get("/selfies/nope.png").status_code == 404
    assert client.get("/selfies/..%2F.env").status_code in (400, 404)


def _types(rt) -> list[str]:
    return [s.type for s in rt.signals.next(0, 1000)[0]]


class _Req:
    """All `/api/events` reads off a request: the runtime, and the uvicorn
    server that TestClient does not have."""

    def __init__(self, app):
        self.app = app


def test_shutdown_does_not_post_user_absent(client):
    """`stopping` is what ends the stream loop, so the `finally` under it runs on
    every shutdown. Posting there wrote `traces/signals.jsonl` after the runtime
    had stopped, for a mind already cancelled — and since archive moves the
    character's directory the moment `host.stop` returns, the write recreated it
    and left a phantom folder for a character no longer in the registry.
    """
    rt = client.app.state.rt
    rt.loop.call_soon_threadsafe(rt.stopping.set)
    client.get("/api/events")
    assert rt.hub.subscribers == 0            # it still tidied up after itself
    assert "user_present" in _types(rt)       # …and the arrival still counted
    assert "user_absent" not in _types(rt)


async def test_the_last_page_leaving_still_posts_user_absent(client):
    """The signal the guard must not cost. A page closing is not a shutdown: the
    generator is closed under it, which is a different way out of the same
    `finally`, and her world model still needs to hear the room emptied (§16.2).

    Driven directly rather than over HTTP — under TestClient the stream only
    ends when `stopping` is set, which is the case this one is not about.
    """
    from yurios.world.routes.events import events as events_route

    rt = client.app.state.rt
    response = await events_route(_Req(client.app))
    stream = response.body_iterator
    assert "hello" in await stream.__anext__()
    assert rt.hub.subscribers == 1
    await stream.aclose()                     # the page went away

    assert rt.hub.subscribers == 0
    assert not rt.stopping.is_set()
    assert "user_absent" in _types(rt)
    assert rt.presence_left_at is not None


async def test_a_channel_adapter_does_not_keep_the_room_occupied(client):
    """Found live: Telegram + notify held hub.subscribers ≥ 1, so closing the
    tab never posted user_absent and expensive hands stayed gated."""
    from yurios.world.routes.events import events as events_route

    rt = client.app.state.rt
    drain = rt.hub.subscribe()
    assert rt.hub.viewers == 0
    response = await events_route(_Req(client.app))
    stream = response.body_iterator
    assert "hello" in await stream.__anext__()
    assert rt.hub.viewers == 1
    assert rt.hub.subscribers == 2
    present = [s for s in rt.signals.next(0, 1000)[0] if s.type == "user_present"]
    assert present[-1].payload.get("viewers") == 1
    await stream.aclose()
    assert rt.hub.viewers == 0
    assert rt.hub.subscribers == 1
    assert not rt.stopping.is_set()
    assert "user_absent" in _types(rt)
    rt.hub.unsubscribe(drain)


async def test_the_mind_debug_page_is_not_company(client):
    """`/characters/{id}/mind` is an engineer surface. Watching her ticks
    must not look like sitting in the room (SPEC §24.3)."""
    from yurios.world.routes.events import events as events_route

    rt = client.app.state.rt
    response = await events_route(_Req(client.app), presence=False)
    stream = response.body_iterator
    assert "hello" in await stream.__anext__()
    assert rt.hub.viewers == 0
    assert rt.hub.subscribers == 1
    assert "user_present" not in _types(rt)
    await stream.aclose()
    assert rt.hub.subscribers == 0
    assert "user_absent" not in _types(rt)


def test_presence_query_zero_is_a_drain(client):
    rt = client.app.state.rt
    rt.loop.call_soon_threadsafe(rt.stopping.set)
    client.get("/api/events?presence=0")
    assert rt.hub.viewers == 0
    assert "user_present" not in _types(rt)
    assert "user_absent" not in _types(rt)


async def test_a_text_room_is_company_but_not_a_body():
    """The text room and Telegram put nobody's face on a screen (SPEC §2.5):
    they count as company, never as a rendered body."""
    hub = EventHub()
    text = hub.subscribe(viewer=True, body=False)
    assert hub.viewers == 1
    assert hub.body_viewers == 0
    stage = hub.subscribe(viewer=True)
    assert hub.body_viewers == 1
    hub.unsubscribe(stage)
    assert hub.body_viewers == 0
    hub.unsubscribe(text)
    assert hub.viewers == 0


async def test_body_query_zero_is_a_room_without_a_body(client):
    from yurios.world.routes.events import events as events_route

    rt = client.app.state.rt
    response = await events_route(_Req(client.app), body=False)
    stream = response.body_iterator
    assert "hello" in await stream.__anext__()
    assert rt.hub.viewers == 1
    assert rt.hub.body_viewers == 0
    await stream.aclose()
    assert rt.hub.viewers == 0
