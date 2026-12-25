"""The channel layer (SPEC §10.5): the shared TextTurns runner over POST
/api/chat, and the Telegram adapter against a scripted Bot API — all offline,
like everything else in the suite."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
import httpx                                                  # noqa: E402
from starlette.testclient import TestClient                   # noqa: E402

from yurios.desktop.voice.backends.fakes import FakeBrain     # noqa: E402
from yurios.app.providers.admission import InferenceBusy      # noqa: E402
from yurios.world.channels.base import Channel                # noqa: E402
from yurios.world.channels.manager import ChannelManager      # noqa: E402
from yurios.world.channels.manager import _claims as claims   # noqa: E402
from yurios.world.channels.telegram import TelegramChannel    # noqa: E402
from yurios.kernel.hub import EventHub                         # noqa: E402
from yurios.world.main import create_app                      # noqa: E402

STRIPPED = "Hey, you made it back. I missed you today."       # FakeBrain, tags gone


class _RefuseGate:
    """An inference gate that refuses to be entered — the gate is held."""

    def __init__(self):
        self.entered = False

    async def __aenter__(self):
        self.entered = True
        raise InferenceBusy("inference queue is full")

    async def __aexit__(self, *exc):
        return False


def make_app(cfg, brain=None):
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    return create_app(cfg, brain=brain or FakeBrain())


def signal_types(rt) -> list[tuple[str, str]]:
    batch, _ = rt.signals.next(0, limit=64)
    return [(s.type, s.source) for s in batch]


# ---- POST /api/chat — the TextTurns runner over HTTP ------------------------

def test_api_chat_runs_one_committed_turn(cfg):
    brain = FakeBrain()
    outcome = {"tool": "list_notes", "args": {"folder": "goals"},
               "verdict": "ok", "result": '{"count":2}'}
    brain.tool_outcomes = [outcome]
    app = make_app(cfg, brain)
    with TestClient(app) as c:
        r = c.post("/api/chat", json={
            "text": "hi there", "channel": "cli", "client_id": "browser-1"})
        assert r.status_code == 200
        data = r.json()
        assert data["session_id"] == "0" * 32
        assert data["message"]["role"] == "assistant"
        assert data["message"]["text"] == STRIPPED       # tags drive the face, not the text
        assert data["message"]["channel"] == "cli"
        assert data["user_message"]["client_id"] == "browser-1"

        rt = app.state.rt
        roles = [(m["role"], m.get("channel")) for m in rt.transcript]
        assert roles == [("user", "cli"), ("assistant", "cli")]
        assert rt.transcript[0]["client_id"] == "browser-1"
        # the verbatim reply (tags kept) persisted — B2's corpus rule
        assert brain.persisted is not None
        assert "[happy]" in brain.persisted[2]
        # the mind's tee: preempt + REFLECT share, stamped with the medium
        assert ("user_message", "cli") in signal_types(rt)
        assert ("turn_committed", "cli") in signal_types(rt)
        signals, _ = rt.signals.next(0, limit=64)
        committed = next(s for s in signals if s.type == "turn_committed")
        assert committed.payload["tool_outcomes"] == [outcome]


def test_api_chat_hides_reasoning_blocks_from_the_message(cfg):
    class ThinkyBrain(FakeBrain):
        async def stream_reply(self, session_id, text):
            yield "<thi"
            yield "nk>private model work</think>"
            yield "[happy] I'm glad you're here."

    brain = ThinkyBrain()
    with TestClient(make_app(cfg, brain)) as c:
        entry = c.post("/api/chat", json={"text": "hi"}).json()["message"]

    assert entry["reasoning"]["id"]
    assert entry["text"] == "I'm glad you're here."
    assert brain.persisted is not None
    assert "<think>private model work</think>" in brain.persisted[2]


def test_api_chat_hides_gemma_channel_markup_from_the_message(cfg):
    """Gemma 4 can regenerate its channel markup in the completion itself
    (llama.cpp renders its template but has no Gemma-4 output parser); the
    thought channel is private model work, exactly like a <think> block."""
    class ChannelBrain(FakeBrain):
        async def stream_reply(self, session_id, text):
            yield "<|chan"
            yield "nel>thought\nprivate model work\n<chan"
            yield "nel|>"
            yield "[happy] I'm glad you're here."

    brain = ChannelBrain()
    with TestClient(make_app(cfg, brain)) as c:
        entry = c.post("/api/chat", json={"text": "hi"}).json()["message"]

    assert entry["text"] == "I'm glad you're here."
    assert brain.persisted is not None
    assert entry["reasoning"]["id"]
    assert "<|channel>thought" in brain.persisted[2]   # raw kept for the corpus


def test_api_chat_strips_turn_markers_but_keeps_a_speech_channel(cfg):
    """Only the *thought* channel is private; turn markers and any other
    channel's markers are structure — dropped, with the content kept."""
    class MarkerBrain(FakeBrain):
        async def stream_reply(self, session_id, text):
            yield "<|turn>model\n<|channel>content\nHello there, you made it back."
            yield "<channel|><turn|>"

    brain = MarkerBrain()
    with TestClient(make_app(cfg, brain)) as c:
        entry = c.post("/api/chat", json={"text": "hi"}).json()["message"]

    assert entry["text"] == "Hello there, you made it back."


def test_api_chat_session_continues_and_rejects_noise(cfg):
    app = make_app(cfg)
    with TestClient(app) as c:
        first = c.post("/api/chat", json={"text": "hello"}).json()
        again = c.post("/api/chat", json={
            "text": "still me", "session_id": first["session_id"]}).json()
        assert again["session_id"] == first["session_id"]
        # a punctuation-only line is not a turn (B2 §3.2, held on this path too)
        assert c.post("/api/chat", json={"text": ". . ."}).status_code == 422
        assert c.post("/api/chat", json={
            "text": "spoof", "channel": "telegram"}).status_code == 422


def test_api_chat_bounds_text_and_session_ids(cfg):
    with TestClient(make_app(cfg)) as c:
        assert c.post("/api/chat", json={"text": "x" * 16_385}).status_code == 422
        assert c.post("/api/chat", json={
            "text": "hello", "session_id": "s" * 129}).status_code == 422


def test_api_chat_maps_provider_overload_to_retryable_503(cfg):
    class BusyBrain(FakeBrain):
        async def stream_reply(self, session_id, text):
            if False:
                yield ""
            raise InferenceBusy("full")

    with TestClient(make_app(cfg, BusyBrain())) as c:
        response = c.post("/api/chat", json={"text": "hello"})
    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"


def test_api_chat_midstream_failure_leaves_no_reply_trace(cfg):
    class BrokenBrain(FakeBrain):
        async def stream_reply(self, session_id, text):
            yield "[happy] one "
            raise RuntimeError("model died")

    brain = BrokenBrain()
    app = make_app(cfg, brain)
    with TestClient(app) as c:
        assert c.post("/api/chat", json={"text": "hi"}).status_code == 502
        rt = app.state.rt
        assert [m["role"] for m in rt.transcript] == ["user"]   # her half never landed
        assert brain.persisted is None
        assert ("turn_committed", "api") not in signal_types(rt)


def test_api_chat_cancel_tombstone_stops_a_late_request(cfg):
    app = make_app(cfg)
    with TestClient(app) as c:
        stopped = c.post("/api/chat/cancel", json={
            "client_id": "late-browser", "selfie_ids": []})
        assert stopped.status_code == 200
        late = c.post("/api/chat", json={
            "text": "do not run", "client_id": "late-browser"})
        assert late.status_code == 409
        assert app.state.rt.transcript == []


def test_a_disconnect_is_not_reported_as_a_stop(cfg):
    """`await task` raises CancelledError for two very different reasons — the
    Stop button, and Starlette tearing the handler down because the client went
    away or the server is closing. Answering both with a 409 also swallowed the
    cancellation, so shutdown waited out a turn nobody was listening to."""
    from fastapi import HTTPException
    from yurios.world.routes.chat import _stopped, _tasks, _tracked

    class Req:
        app = type("App", (), {"state": type("S", (), {})()})()

    async def slow():
        await asyncio.sleep(10)

    async def scenario():
        request = Req()
        stop = asyncio.create_task(_tracked(request, "browser", slow()))
        await asyncio.sleep(0)
        _stopped(request).add("browser")            # what /api/chat/cancel marks
        _tasks(request)["browser"].cancel()
        with pytest.raises(HTTPException) as refused:
            await stop
        assert refused.value.status_code == 409

        gone = asyncio.create_task(_tracked(request, "browser", slow()))
        await asyncio.sleep(0)
        gone.cancel()                               # the client simply left
        with pytest.raises(asyncio.CancelledError):
            await gone
        assert not _tasks(request) and not _stopped(request)

    asyncio.run(scenario())


# ---- POST /api/greeting — she speaks first, in text (SPEC §7) ---------------

def test_api_greeting_opens_the_conversation_once(cfg):
    brain = FakeBrain()
    app = make_app(cfg, brain)
    with TestClient(app) as c:
        r = c.post("/api/greeting", json={"channel": "cli"})
        assert r.status_code == 200
        data = r.json()
        entry = data["message"]
        assert entry["role"] == "assistant"
        assert entry["text"] == "Oh, there you are."      # FakeBrain, tags gone
        assert entry["proactive"] is True                 # she was not answering
        assert entry["channel"] == "cli"

        rt = app.state.rt
        # an opener is not a turn: no user line above it, and nothing persisted
        assert [m["role"] for m in rt.transcript] == ["assistant"]
        assert brain.persisted is None
        assert ("turn_committed", "cli") not in signal_types(rt)

        # …and it is once per session per run: a reconnecting terminal is not a
        # new arrival, so the second ask is quiet rather than a second hello
        again = c.post("/api/greeting", json={
            "channel": "cli", "session_id": data["session_id"]}).json()
        assert again["message"] is None
        assert [m["role"] for m in rt.transcript] == ["assistant"]


def test_a_quiet_greeting_does_not_wait_on_the_inference_gate(cfg):
    """A page reload asks for a greeting every time (SPEC §9.8), and the answer
    is `null` whenever she was already greeted or somebody never left the room.
    That answer must not queue behind her own model work: on a local model the
    queue is minutes, and the room shows the whole of it as a composer stuck on
    "working" with nothing coming. So the route settles it before the gate — the
    gate here refuses to be entered at all, and the quiet greeting still lands.
    """
    brain = FakeBrain()
    app = make_app(cfg, brain)
    with TestClient(app) as c:
        first = c.post("/api/greeting", json={"channel": "web"}).json()
        assert first["message"] is not None

        gate = _RefuseGate()
        app.state.turn_admission = gate
        again = c.post("/api/greeting", json={
            "channel": "web", "session_id": first["session_id"]})
        assert again.status_code == 200
        assert again.json()["message"] is None
        assert gate.entered is False, "a quiet greeting queued on the gate"


def test_a_flap_greeting_is_quiet_without_the_gate(cfg):
    """An SSE flap mints a session id while the viewer never left — no arrival,
    so nothing to say (SPEC §9.8). Same rule: settled before the gate."""
    brain = FakeBrain()
    app = make_app(cfg, brain)
    rt = app.state.rt
    with TestClient(app) as c:
        rt.still_in_the_room = lambda: True       # the page is already here
        app.state.turn_admission = _RefuseGate()
        spoken = c.post("/api/greeting", json={"channel": "web"}).json()
        assert spoken["message"] is None
        assert rt.greeted, "the flap case marks her greeted, as the guarded path does"


def test_api_greeting_commits_a_cold_open_as_written(cfg):
    """Same rule as the voice route (§5.4): the scene is shown whole, and only
    the pipeline's idea of what a voice would say of it is thrown away."""
    brain = FakeBrain()
    brain.cold = ('*The rain traces the window.* "You found the signal." '
                  '*She does not look away.*')
    app = make_app(cfg, brain)
    with TestClient(app) as c:
        entry = c.post("/api/greeting", json={"channel": "cli"}).json()["message"]
        assert entry["text"] == brain.cold
        assert entry["proactive"] is True


def test_api_greeting_midstream_failure_leaves_no_trace(cfg):
    class BrokenBrain(FakeBrain):
        async def stream_greeting(self, session_id):
            yield "[happy] Oh, "
            raise RuntimeError("model died")

    app = make_app(cfg, BrokenBrain())
    with TestClient(app) as c:
        assert c.post("/api/greeting", json={"channel": "cli"}).status_code == 502
        assert app.state.rt.transcript == []


def test_a_greeting_that_failed_is_retried_on_the_next_arrival(cfg):
    """A greeting that dies mid-stream did not happen, and rolls back like every
    other turn here. Marking the session greeted on entry meant one bad stream
    cost her the opener for the whole run — she came up silent and stayed that
    way, with nothing in the transcript to say why."""
    class FlakyBrain(FakeBrain):
        def __init__(self):
            super().__init__()
            self.first = True

        async def stream_greeting(self, session_id):
            if self.first:
                self.first = False
                yield "[happy] Oh, "
                raise RuntimeError("model died")
            async for token in super().stream_greeting(session_id):
                yield token

    app = make_app(cfg, FlakyBrain())
    with TestClient(app) as c:
        assert c.post("/api/greeting", json={"channel": "cli"}).status_code == 502
        assert app.state.rt.transcript == []

        entry = c.post("/api/greeting", json={"channel": "cli"}).json()["message"]
        assert entry is not None and entry["text"] == "Oh, there you are."
        assert [m["role"] for m in app.state.rt.transcript] == ["assistant"]


def test_a_greeting_right_after_the_last_page_left_is_a_reconnect(cfg):
    """SSE flaps and room switches mint a new session_id. That is not arrival
    (SPEC §9.8) — she already said hello a few seconds ago."""
    app = make_app(cfg)
    with TestClient(app) as c:
        rt = app.state.rt
        rt.presence_left_at = rt.clock.now()
        data = c.post("/api/greeting", json={"channel": "cli"}).json()
        assert data["message"] is None
        assert data["session_id"] in rt.greeted
        assert rt.transcript == []


def test_a_greeting_after_the_rejoin_window_is_an_arrival(cfg):
    app = make_app(cfg)
    with TestClient(app) as c:
        rt = app.state.rt
        rt.presence_left_at = rt.clock.now() - rt.GREET_REJOIN_S - 1
        data = c.post("/api/greeting", json={"channel": "cli"}).json()
        assert data["message"] is not None
        assert data["message"]["text"] == "Oh, there you are."


def test_a_second_open_page_does_not_greet_over_the_first(cfg):
    """Two rooms at once (headset + text, two tabs) share one hello."""
    app = make_app(cfg)
    with TestClient(app) as c:
        first = c.post("/api/greeting", json={"channel": "cli"}).json()
        assert first["message"] is not None
        rt = app.state.rt
        attached = threading.Event()

        def attach():
            rt.hub.subscribe(viewer=True)
            rt.hub.subscribe(viewer=True)
            attached.set()

        rt.loop.call_soon_threadsafe(attach)
        assert attached.wait(1)
        again = c.post("/api/greeting", json={
            "channel": "cli", "session_id": "b" * 32}).json()
        assert again["message"] is None
        assert [m["role"] for m in rt.transcript] == ["assistant"]


# ---- the Telegram adapter ---------------------------------------------------

class ScriptedTelegram(httpx.AsyncBaseTransport):
    """A scripted Bot API: records every call, serves getMe/getUpdates, and
    sleeps on an empty poll so the long-poll loop idles instead of spinning."""

    def __init__(self, updates: list[dict] | None = None):
        self.updates = list(updates or [])
        self.calls: list[tuple[str, dict]] = []

    async def handle_async_request(self, request):
        method = request.url.path.rsplit("/", 1)[-1]
        raw = await request.aread()              # multipart bodies stream
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:                       # multipart (sendPhoto)
            body = {"_multipart": True}
        self.calls.append((method, body))
        if "/file/bot" in request.url.path:      # the picture itself, not the API
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\n scripted bytes")
        if method == "getMe":
            result = {"username": "yuri_bot"}
        elif method == "getFile":
            result = {"file_path": "photos/one.jpg"}
        elif method == "getUpdates":
            if self.updates:
                result = [self.updates.pop(0)]
            else:
                await asyncio.sleep(0.05)
                result = []
        else:
            result = {"message_id": 1}
        return httpx.Response(200, json={"ok": True, "result": result})

    def sent(self, method: str) -> list[dict]:
        return [b for m, b in self.calls if m == method]


class StubTurns:
    def __init__(self):
        self.calls: list[tuple[str, str, str | None]] = []
        self.images: list[str | None] = []

    async def run(self, text, *, channel, session_id=None, image_id=None):
        self.calls.append((text, channel, session_id))
        self.images.append(image_id)
        return {"session_id": "s" * 32,
                "message": {"id": "m1", "role": "assistant", "text": "hi"}}


class StubUploads:
    """The upload shelf as the channel sees it: bytes in, an id back."""

    def __init__(self):
        self.saved: list[bytes] = []

    def save(self, data):
        self.saved.append(data)
        return SimpleNamespace(id=f"pic{len(self.saved)}.jpg",
                               url=f"/api/uploads/pic{len(self.saved)}.jpg")


class StubRT:
    def __init__(self, image_input=True):
        self.hub = EventHub()
        self.turns = StubTurns()
        self.uploads = StubUploads()
        self.image_input = image_input
        self.cfg = SimpleNamespace(upload_max_bytes=12_000_000)

    async def save_upload(self, data):
        return self.uploads.save(data)


def tg(transport, chat_id="42", **kw) -> TelegramChannel:
    ch = TelegramChannel("tok", chat_id, transport=transport, **kw)
    ch.rt = StubRT()
    ch._client = httpx.AsyncClient(base_url="https://x/bot-tok",
                                   transport=transport)
    return ch


def update(chat_id=42, text="hello", **extra) -> dict:
    msg: dict = {"chat": {"id": chat_id, "type": "private"}, "from": {"id": chat_id}}
    if text is not None:
        msg["text"] = text
    msg.update(extra)
    return {"update_id": 1, "message": msg}


def photo_update(caption=None) -> dict:
    """What a phone actually sends: the compressed ladder, smallest first, and
    the words (if any) as a caption rather than as text."""
    sizes = [{"file_id": "small", "file_size": 900, "width": 90},
             {"file_id": "big", "file_size": 90_000, "width": 1280}]
    return update(text=None, photo=sizes,
                  **({"caption": caption} if caption else {}))


async def test_telegram_message_becomes_a_text_turn_with_typing():
    tr = ScriptedTelegram()
    ch = tg(tr)
    await ch._handle_update(update())
    assert ch.rt.turns.calls == [("hello", "telegram", None)]
    assert tr.sent("sendChatAction") == [{"chat_id": "42", "action": "typing"}]
    # the session sticks for the next message from the same chat
    await ch._handle_update(update(text="again"))
    assert ch.rt.turns.calls[1] == ("again", "telegram", "s" * 32)
    await ch._client.aclose()


async def test_telegram_strangers_are_ignored_and_unset_id_pairs():
    tr = ScriptedTelegram()
    ch = tg(tr)                                  # bound to chat 42
    await ch._handle_update(update(chat_id=99))
    assert ch.rt.turns.calls == []               # not a turn
    assert tr.sent("sendMessage") == []          # not even a reply

    tr2 = ScriptedTelegram()
    ch2 = tg(tr2, chat_id="")                    # pairing mode
    await ch2._handle_update(update(chat_id=99))
    assert ch2.rt.turns.calls == []
    (pairing,) = tr2.sent("sendMessage")
    assert "TELEGRAM_CHAT_ID=99" in pairing["text"]
    await ch._client.aclose()
    await ch2._client.aclose()


async def test_telegram_a_group_is_never_her_chat():
    """Everyone in a group would share her hands and read what she remembers
    (SPEC §10.5): no turn for anyone in it, no reply, and no id to pair with."""
    group = {"id": -100200, "type": "supergroup"}
    for chat_id in ("-100200", "42", ""):        # configured, not configured, pairing
        tr = ScriptedTelegram()
        ch = tg(tr, chat_id=chat_id)
        for sender in (42, 99):
            await ch._handle_update(update(chat=group, **{"from": {"id": sender}}))
        assert ch.rt.turns.calls == [] and tr.calls == []
        await ch._client.aclose()


@pytest.mark.parametrize("chat_id", ["-100200", "@my_channel"])
async def test_telegram_will_not_start_on_a_group_id(chat_id):
    """Outbound goes to the configured id too, so refusing inbound is not enough."""
    tr = ScriptedTelegram()
    ch = tg(tr, chat_id=chat_id, chat_id_env="TELEGRAM_CHAT_ID_MIA")
    manager = ChannelManager([ch])
    detail, ok = await manager.start_all(ch.rt)
    assert not ok and "failed" in detail
    assert "TELEGRAM_CHAT_ID_MIA is a group or channel" in detail
    assert tr.calls == []
    await ch._client.aclose()


async def test_telegram_allow_groups_opt_in_permits_group_start_and_turns():
    """TELEGRAM_ALLOW_GROUPS=true explicitly opts into binding to a group chat."""
    group = {"id": -100200, "type": "supergroup"}
    tr = ScriptedTelegram()
    ch = tg(tr, chat_id="-100200", allow_groups=True)
    detail = await ch.start(ch.rt)
    assert detail == "@yuri_bot"
    await ch._handle_update(update(chat=group, text="hello group"))
    assert ch.rt.turns.calls == [("hello group", "telegram", None)]
    await ch.stop()

    tr2 = ScriptedTelegram()
    ch2 = tg(tr2, chat_id="", allow_groups=True)
    await ch2._handle_update(update(chat=group, text="pair"))
    (pairing,) = tr2.sent("sendMessage")
    assert "TELEGRAM_CHAT_ID=-100200" in pairing["text"]
    await ch2._client.aclose()


async def test_pairing_names_this_characters_own_variable():
    """Each character has her own bot, so the id to configure is hers too —
    telling the second companion's owner to set TELEGRAM_CHAT_ID would hand her
    chat to the first one."""
    tr = ScriptedTelegram()
    ch = tg(tr, chat_id="", chat_id_env="TELEGRAM_CHAT_ID_MIA")
    await ch._handle_update(update(chat_id=99))
    (pairing,) = tr.sent("sendMessage")
    assert "TELEGRAM_CHAT_ID_MIA=99" in pairing["text"]
    await ch._client.aclose()
    # …and the boot panel asks for the same one
    assert await ch.start(ch.rt) == "@yuri_bot · pairing (TELEGRAM_CHAT_ID_MIA unset)"
    await ch.stop()


async def test_telegram_photo_becomes_a_turn_with_a_picture_on_it():
    """A picture from your pocket (SPEC §35): the biggest size is fetched, put
    on her shelf, and the turn carries its id — with the caption as the words."""
    tr = ScriptedTelegram()
    ch = tg(tr)
    await ch._handle_update(photo_update(caption="found this at the market"))
    assert [b["file_id"] for b in tr.sent("getFile")] == ["big"]
    assert ch.rt.uploads.saved == [b"\x89PNG\r\n\x1a\n scripted bytes"]
    assert ch.rt.turns.calls == [("found this at the market", "telegram", None)]
    assert ch.rt.turns.images == ["pic1.jpg"]
    assert tr.sent("sendMessage") == []          # nothing to apologise for
    await ch._client.aclose()


async def test_telegram_photo_with_no_caption_is_still_a_turn():
    tr = ScriptedTelegram()
    ch = tg(tr)
    await ch._handle_update(photo_update())
    assert ch.rt.turns.calls == [("", "telegram", None)]
    assert ch.rt.turns.images == ["pic1.jpg"]
    await ch._client.aclose()


async def test_telegram_uncompressed_image_document_counts_as_a_picture():
    """Sending a photo "as a file" is the same picture; refusing it would mean
    "I can see your photos unless you sent them properly"."""
    tr = ScriptedTelegram()
    ch = tg(tr)
    await ch._handle_update(update(
        text=None, document={"file_id": "doc", "mime_type": "image/png"}))
    assert ch.rt.turns.images == ["pic1.jpg"]
    await ch._client.aclose()


async def test_telegram_says_so_when_her_model_cannot_see():
    tr = ScriptedTelegram()
    ch = tg(tr)
    ch.rt.image_input = False
    await ch._handle_update(photo_update(caption="look"))
    assert ch.rt.turns.calls == []               # …and the words did not go alone
    (note,) = tr.sent("sendMessage")
    assert "can't see pictures" in note["text"]
    await ch._client.aclose()


async def test_telegram_non_text_gets_the_stock_line():
    tr = ScriptedTelegram()
    ch = tg(tr)
    await ch._handle_update(update(text=None))   # a sticker, a photo…
    assert ch.rt.turns.calls == []
    (note,) = tr.sent("sendMessage")
    assert "only read text" in note["text"]
    await ch._client.aclose()


async def test_telegram_delivers_assistant_lines_only_and_chunks(tmp_path):
    tr = ScriptedTelegram()
    ch = tg(tr, selfie_dir=tmp_path, sending_enabled=True)
    await ch._deliver_event({"type": "message", "role": "user", "text": "me"})
    await ch._deliver_event({"type": "draft", "text": "half a"})
    await ch._deliver_event({"type": "avatar", "op": "rain"})
    assert tr.sent("sendMessage") == []          # none of that is hers to forward
    await ch._deliver_event({"type": "message", "role": "assistant",
                             "text": "x" * 5000, "proactive": True})
    sent = tr.sent("sendMessage")
    assert [len(b["text"]) for b in sent] == [4096, 904]   # the 4096 cap, split
    await ch._client.aclose()


async def test_telegram_sends_a_triple_text_as_three_bubbles(tmp_path):
    """A blank line is where she hit send (SPEC §10.5): one bubble per paragraph."""
    tr = ScriptedTelegram()
    ch = tg(tr, selfie_dir=tmp_path, sending_enabled=True)
    await ch._deliver_event({"type": "message", "role": "assistant",
                             "text": "wait\n\ni did mean it\n\n\nokay?"})
    assert [b["text"] for b in tr.sent("sendMessage")] == ["wait", "i did mean it", "okay?"]
    await ch._client.aclose()

async def test_telegram_sends_the_selfie_file_itself(tmp_path):
    (tmp_path / "shot.png").write_bytes(b"\x89PNG fake")
    tr = ScriptedTelegram()
    ch = tg(tr, selfie_dir=tmp_path, sending_enabled=True)
    await ch._deliver_event({"type": "message", "role": "assistant",
                             "text": "took one!", "image_url": "/selfies/shot.png"})
    assert tr.sent("sendMessage") == []          # the photo carried the caption
    assert len(tr.sent("sendPhoto")) == 1
    await ch._client.aclose()


async def test_telegram_sending_switch_gates_outbound_only(tmp_path):
    """Cross-chat forwarding is opt-in; Telegram itself keeps working."""
    tr = ScriptedTelegram()
    ch = tg(tr, selfie_dir=tmp_path)
    ch.sending_enabled = False
    await ch._deliver_event({"type": "message", "role": "assistant",
                             "text": "you won't see this"})
    assert tr.sent("sendMessage") == []          # outbound gated
    await ch._handle_update(update())            # …but inbound still lands
    assert ch.rt.turns.calls == [("hello", "telegram", None)]
    await ch._deliver_event({"type": "message", "role": "assistant",
                             "text": "telegram reply", "channel": "telegram"})
    assert [b["text"] for b in tr.sent("sendMessage")] == ["telegram reply"]
    ch.sending_enabled = True
    await ch._deliver_event({"type": "message", "role": "assistant",
                             "text": "back on"})
    assert [b["text"] for b in tr.sent("sendMessage")] == ["telegram reply", "back on"]
    await ch._client.aclose()
    assert not TelegramChannel("tok", "42").sending_enabled


def test_telegram_sending_route_flips_the_live_adapter(cfg):
    tr = ScriptedTelegram()
    app = make_app(cfg)
    rt = app.state.rt
    channel = TelegramChannel("tok", "42", transport=tr,
                              selfie_dir=cfg.selfie_dir)
    rt.channels = ChannelManager([channel])
    with TestClient(app) as c:
        assert c.get("/api/channels/telegram/sending").json() == {
            "configured": True, "sending_enabled": False}
        r = c.post("/api/channels/telegram/sending", json={"enabled": False})
        assert r.json()["sending_enabled"] is False
        assert channel.sending_enabled is False
        assert c.get("/api/channels/telegram/sending").json()[
            "sending_enabled"] is False
        r = c.post("/api/channels/telegram/sending", json={"enabled": True})
        assert channel.sending_enabled is True


def test_telegram_sending_route_404s_without_a_channel(cfg):
    app = make_app(cfg)                          # no token → no adapter
    with TestClient(app) as c:
        assert c.get("/api/channels/telegram/sending").json() == {
            "configured": False, "sending_enabled": False}
        assert c.post("/api/channels/telegram/sending",
                      json={"enabled": False}).status_code == 404
    with TestClient(app, client=("192.0.2.1", 5000)) as remote:
        assert remote.post("/api/channels/telegram/sending",
                           json={"enabled": True}).status_code == 401




# ---- one account, one character (SPEC §10.5) --------------------------------

class CountingChannel(Channel):
    """A channel with nothing to poll — just a claim and a start counter."""
    name = "counting"

    def __init__(self, token: str | None):
        self.token = token
        self.started = self.stopped = 0

    @property
    def claim(self):
        return None if self.token is None else (self.name, self.token)

    async def start(self, rt):
        self.started += 1
        return "up"

    async def stop(self):
        self.stopped += 1


def character(name: str):
    return SimpleNamespace(cfg=SimpleNamespace(companion_name=name))


async def test_a_shared_account_is_held_by_the_first_character_only():
    claims.clear()
    first, second = CountingChannel("tok"), CountingChannel("tok")
    yuri, mia = ChannelManager([first]), ChannelManager([second])

    detail, ok = await yuri.start_all(character("yuri"))
    assert (first.started, ok, detail) == (1, True, "counting · up")

    # the second character does NOT open the same bot — that's the fight that
    # showed up as "Conflict: terminated by other getUpdates request"
    detail, ok = await mia.start_all(character("mia"))
    assert second.started == 0
    assert ok and detail == "counting · held by yuri"   # held is healthy, not failed

    await yuri.stop_all()                               # …and it goes back on the table
    detail, ok = await mia.start_all(character("mia"))
    assert (second.started, detail) == (1, "counting · up")
    await mia.stop_all()
    assert claims == {}


async def test_own_credentials_and_unclaimed_transports_both_run():
    claims.clear()
    hers, his = CountingChannel("tok-a"), CountingChannel("tok-b")
    await ChannelManager([hers]).start_all(character("yuri"))
    await ChannelManager([his]).start_all(character("mia"))
    assert (hers.started, his.started) == (1, 1)        # different bots, no contention

    # a transport with nothing to contend over (claim None) never blocks a peer
    open_a, open_b = CountingChannel(None), CountingChannel(None)
    await ChannelManager([open_a]).start_all(character("yuri"))
    await ChannelManager([open_b]).start_all(character("mia"))
    assert (open_a.started, open_b.started) == (1, 1)


async def test_a_channel_that_fails_to_start_releases_its_claim():
    claims.clear()

    class Broken(CountingChannel):
        async def start(self, rt):
            raise RuntimeError("bad token")

    await ChannelManager([Broken("tok")]).start_all(character("yuri"))
    assert claims == {}                                # nothing is holding it
    working = CountingChannel("tok")
    await ChannelManager([working]).start_all(character("mia"))
    assert working.started == 1


# ---- the whole wire: server ↔ Telegram, through the real Runtime ------------

def test_telegram_end_to_end_over_the_running_app(cfg):
    tr = ScriptedTelegram(updates=[update(chat_id=42, text="hey you")])
    app = make_app(cfg)
    rt = app.state.rt
    rt.channels = ChannelManager([TelegramChannel(
        "tok", "42", transport=tr, selfie_dir=cfg.selfie_dir)])
    with TestClient(app) as c:
        for _ in range(100):                     # the poll task runs on the app loop
            time.sleep(0.05)
            if tr.sent("sendMessage"):
                break
        assert c.get("/api/health").json()["channels"] == "telegram · @yuri_bot"
        msgs = c.get("/api/history").json()["messages"]
        assert [(m["role"], m.get("channel")) for m in msgs] == [
            ("user", "telegram"), ("assistant", "telegram")]
        (delivered,) = tr.sent("sendMessage")
        assert delivered == {"chat_id": "42", "text": STRIPPED}


# ---- a reading started inside a turn lands under its reply (SPEC §7.7) -------

def test_a_reading_started_mid_reply_lands_under_it_not_above_it(cfg):
    """5 Dec, end to end through a real Runtime and the TextTurns runner: she
    started `research` partway into her reply, the search came back empty in a
    second, and "(nothing came back about …)" landed in the chat above the
    reply that said "it's running now". The run now waits for the turn."""
    class Empty:
        async def search(self, query, k):
            return []

    class ResearchingBrain(FakeBrain):
        async def stream_reply(self, session_id, text):
            yield "All right, let me look. "
            # the tool's realisation, as ToolBrain does it mid-stream
            rt.research.start({"id": "r-dec5", "topic": "YuriOS / YuriCore-9B",
                               "depth": 5, "kind": "research",
                               "status": "started", "_channel": "cli"})
            await asyncio.sleep(0.2)          # the model still writing
            yield "It's running now — five pages deep."

    cfg = cfg.model_copy(update={"search_backend": "fake"})
    app = make_app(cfg, ResearchingBrain())
    with TestClient(app) as c:
        rt = app.state.rt
        rt.research.search = Empty()
        r = c.post("/api/chat", json={"text": "Do research on it",
                                      "channel": "cli"})
        assert r.status_code == 200
        deadline = time.monotonic() + 5
        while len(rt.transcript) < 3 and time.monotonic() < deadline:
            time.sleep(0.02)
        said = [(m["role"], m["text"]) for m in rt.transcript]
        assert [role for role, _ in said] == ["user", "assistant", "assistant"]
        assert said[1][1].endswith("It's running now — five pages deep.")
        assert said[2][1].startswith("(nothing came back about YuriOS")
        signals, _ = rt.signals.next(0, limit=64)
        done = next(s for s in signals if s.type == "task_completion")
        assert done.payload["pages"] == 0
        assert done.payload["error"] == "the search came back empty"


def test_a_reading_waiting_on_one_turn_does_not_land_inside_the_next(cfg):
    """Two turns back to back, through a real Runtime and its real wiring: the
    first ended and the second started before the waiting run resumed, and the
    run posted with the second turn in flight (§7.7). It now waits that one out
    too."""
    class Empty:
        async def search(self, query, k):
            return []

    cfg = cfg.model_copy(update={"search_backend": "fake"})
    app = make_app(cfg, FakeBrain())
    with TestClient(app) as c:
        rt = app.state.rt
        rt.research.search = Empty()

        async def two_turns() -> tuple[int, int]:
            before = len(rt.transcript)
            rt.turn_started()                                 # turn A
            rt.research.start({"id": "r-2t", "topic": "tea ceremony",
                               "depth": 2, "kind": "research",
                               "status": "started", "_channel": "cli"})
            for _ in range(50):
                await asyncio.sleep(0)
            rt.turn_ended()                                   # A ends…
            rt.turn_started()                                 # …B begins first
            for _ in range(50):
                await asyncio.sleep(0)
            during_b = len(rt.transcript) - before
            rt.turn_ended()
            for _ in range(200):
                await asyncio.sleep(0)
                if len(rt.transcript) > before:
                    break
            return during_b, len(rt.transcript) - before

        during_b, after = c.portal.call(two_turns)
        assert during_b == 0, "the run posted while turn B was in flight"
        assert after == 1


def test_reply_is_posted_before_turn_ends(cfg):
    """`turns.run` must post the assistant reply before `turn_ended()` sets
    `turns_idle` — never relying on cooperative scheduling after `_pump` (§7.7)."""
    app = make_app(cfg, FakeBrain())
    with TestClient(app) as c:
        rt = app.state.rt
        idle_at_post: list[bool] = []
        orig = rt.post_message

        def spy(role, text, **kw):
            if role == "assistant":
                idle_at_post.append(rt.turns_idle.is_set())
            return orig(role, text, **kw)

        rt.post_message = spy
        r = c.post("/api/chat", json={"text": "hello", "channel": "cli"})
        assert r.status_code == 200
        assert idle_at_post == [False]
        assert rt.turns_idle.is_set()
