"""The /ws/voice handshake, asserted against BOTH bodies (SPEC §9, §10).

There are two voice routes — the browser's and the native window's — and they
are different on purpose. The wire underneath them is not: the connection cap,
the "say hello first" rule, the size ceilings on the first frame, and the rule
that a session id is something the client *asks* for and the brain grants.

Those live in `desktop/voice/ws_session.py` now, and every test here runs
twice, once against each app. A fork that drifts on any of them fails on the
side that drifted, which is exactly what the previous arrangement — the same
handshake typed out in two files — could not do.
"""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
from starlette.testclient import TestClient                          # noqa: E402
from starlette.websockets import WebSocketDisconnect                 # noqa: E402

from yurios.desktop.voice.backends.fakes import FakeBrain           # noqa: E402
from yurios.desktop.voice.ws_limits import (                        # noqa: E402
    CAPACITY_CLOSE, LIMIT_CLOSE, MAX_SESSION_ID_BYTES,
)

GRANTED = "a-session-the-server-chose"


class RecordingBrain(FakeBrain):
    """A brain that records what was asked for and hands back its own id.

    `resolve_session` is the seam that stops a client naming somebody else's
    conversation, so a fake that echoes the request (FakeBrain's default) can't
    tell whether the route consulted it at all.
    """

    def __init__(self):
        super().__init__()
        self.requested: list[str | None] = []

    def resolve_session(self, session_id: str | None) -> str:
        self.requested.append(session_id)
        return GRANTED


def _make(kind: str, cfg, controller, brain):
    if kind == "world":
        from yurios.world.main import create_app
        return create_app(
            cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False}),
            brain=brain, controller=controller)
    from yurios.desktop.main import create_app
    return create_app(cfg, brain=brain)


@pytest.fixture(params=["world", "desktop"])
def rig(request, cfg, controller):
    brain = RecordingBrain()
    with TestClient(_make(request.param, cfg, controller, brain)) as client:
        yield client, brain


def session_frame(ws) -> dict:
    """The `session` frame, skipping the browser's cold-voice notice (§9.9)."""
    for _ in range(4):
        m = ws.receive_json()
        if m["type"] == "session":
            return m
        assert m["type"] in ("warming", "ready"), f"unexpected {m['type']}"
    raise AssertionError("no session frame")


def expect_rejected(ws, code: int = LIMIT_CLOSE) -> str:
    """The guard's error frame, and the close code the socket ends on.

    Read to the close rather than expecting the error to be the last frame on
    the wire. She greets on arrival, so on the paths that reject *after* the
    handshake a turn is already streaming down this same socket, and the
    refusal is interleaved with it — the pump can put another `audio` frame out
    between the error and the close. What is guaranteed is that the error
    arrives and the socket then closes with the guard's code; that the greeting
    stops mid-word is the point, not a detail to assert the shape of.
    """
    message = None
    for _ in range(400):
        try:
            frame = ws.receive_json()
        except WebSocketDisconnect as exc:
            assert exc.code == code
            assert message is not None, "the socket closed without saying why"
            return message
        if frame["type"] == "error":
            message = frame["message"]
    raise AssertionError(f"the socket never closed (error so far: {message!r})")


def test_the_first_frame_must_be_a_hello(rig):
    """No hello, no room — and the brain is never even asked for a session."""
    client, brain = rig
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json({"type": "text", "text": "let me in"})
        assert expect_rejected(ws) == "voice hello required"
    assert brain.requested == []


def test_the_session_id_is_the_brains_to_give_not_the_clients(rig):
    """The client asks; `resolve_session` decides. That is the whole binding."""
    client, brain = rig
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json({"type": "hello", "session_id": "someone-elses-session"})
        assert session_frame(ws)["session_id"] == GRANTED
    assert brain.requested == ["someone-elses-session"]


def test_an_oversized_session_id_never_reaches_the_brain(rig):
    client, brain = rig
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json({"type": "hello",
                      "session_id": "x" * (MAX_SESSION_ID_BYTES + 1)})
        assert "session_id" in expect_rejected(ws)
    assert brain.requested == []


def test_an_oversized_hello_frame_is_refused_before_it_is_parsed(rig, cfg):
    """The size check runs on the raw text, ahead of `json.loads` — a frame that
    breaks the ceiling costs a length, not a parse."""
    client, brain = rig
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json({"type": "hello",
                      "session_id": "x" * (cfg.voice_ws_max_message_bytes + 64)})
        assert expect_rejected(ws) == "voice text frame is too large"
    assert brain.requested == []


def test_a_misaligned_audio_frame_is_refused(rig):
    """Float32 or nothing: a length that isn't a multiple of 4 is not audio, and
    is thrown out before a single sample is copied."""
    client, _brain = rig
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json({"type": "hello", "session_id": None})
        session_frame(ws)
        ws.send_bytes(b"\x00" * 7)
        assert expect_rejected(ws) == "invalid float32 audio frame"


@pytest.mark.parametrize("kind", ["world", "desktop"])
def test_the_connection_cap_refuses_the_next_socket(kind, cfg, controller):
    """The slot is taken before the socket is even accepted — and the refusal is
    a completed handshake with a close code, so a browser can caption it."""
    capped = cfg.model_copy(update={"voice_ws_max_connections": 1})
    brain = RecordingBrain()
    with TestClient(_make(kind, capped, controller, brain)) as client:
        with client.websocket_connect("/ws/voice") as first:
            first.send_json({"type": "hello", "session_id": None})
            session_frame(first)
            with client.websocket_connect("/ws/voice") as second:
                assert expect_rejected(second, CAPACITY_CLOSE) == \
                    "voice connection limit reached"


def test_the_slot_is_given_back_when_the_socket_closes(rig):
    """Every exit releases the count — otherwise a cap of eight becomes a cap of
    zero after eight reloads."""
    import time
    client, _brain = rig
    limiter = client.app.state.rt.voice_ws_limiter
    for _ in range(3):
        with client.websocket_connect("/ws/voice") as ws:
            ws.send_json({"type": "hello", "session_id": None})
            session_frame(ws)
        for _ in range(100):                # the release runs on the server's loop
            if limiter.active == 0:
                break
            time.sleep(0.02)
        assert limiter.active == 0


def test_stopping_her_closes_an_open_voice_socket_with_1012(cfg, controller):
    """Stop cancels the connection (SPEC §29.5). The client must see a close
    frame saying so, not a dropped socket (1006) and a traceback in the log."""
    app = _make("world", cfg, controller, FakeBrain())
    with TestClient(app) as client:
        with client.websocket_connect("/ws/voice") as ws:
            ws.send_json({"type": "hello"})
            session_frame(ws)
            client.portal.call(app.state.rt.stop_async)
            for _ in range(500):               # her greeting may still be streaming
                message = ws.receive()
                if message["type"] == "websocket.close":
                    break
            assert message == {"type": "websocket.close", "code": 1012,
                               "reason": "character is stopping"}


def test_next_line_preempts_persistence_on_the_same_socket(rig):
    import asyncio
    import threading

    from yurios.app.providers.admission import GaveWay, inference_admission, reply_given

    client, brain = rig
    started = threading.Event()
    preempted = threading.Event()
    second = threading.Event()
    counts = []

    async def persist(session_id, user_text, reply):
        gate = inference_admission()
        counts.append(gate.persons_waiting)
        reply_given()
        if user_text == "first":
            started.set()
            try:
                await asyncio.wait_for(gate.gives_way(asyncio.Event().wait), 2)
            except GaveWay:
                preempted.set()
            except TimeoutError:
                pass
        else:
            second.set()
        return []

    brain.persist = persist
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json({"type": "hello"})
        session_frame(ws)
        ws.send_json({"type": "text", "text": "first"})
        assert started.wait(3)
        ws.send_json({"type": "text", "text": "second"})
        assert preempted.wait(1)
        assert second.wait(3)
    assert counts == [1, 1]
