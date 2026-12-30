"""/ws/voice — the real-time voice loop (SPEC §2.2, §9, §10).

The wire this runs on — the connection cap, the hello exchange, the frame
ceilings, the STT session, the turn teardown — is `desktop/voice/ws_session.py`,
shared with the native window's route. Those are the invariants neither body is
allowed to have its own version of; everything below is this body's own.

The turn spine — the SpeechGate, the greeting-once logic, the barge-in path —
pumps one turn's OutEvents at a time through a TurnController. On top of that
spine:

  1. engagement notifications — `rt.turn_started()` / `rt.turn_ended()` around
     each turn's pump, so the mind knows when she's talking (the ENGAGED
     preempt, SPEC §15.3);
  2. the ambient injector — this connection registers a coroutine that lets the
     mind speak a cue *through this connection's TurnController*, so her
     self-initiated speech gets the same OutEvent stream, the same barge-in
     cancel, and the same latency masking as a real turn (SPEC §15.5);
  3. its unregistration on disconnect;
  4. the transcript tee (SPEC §2.6): the user's turn (typed or transcribed) and
     her committed reply are posted to the EventHub as `message` events, with
     an accumulating `draft` while she speaks — the chat panel's feed. A
     barged-in turn drops its draft and commits nothing, mirroring the corpus
     rule: a turn that didn't happen leaves no trace (§4.4);
  5. expressions leave this wire: an expression OutEvent becomes a
     `controller.set_expression(…, reset_ms=0)` — one lane for the face, so
     both bodies and every open page see turn emotions on the hub (SPEC §10);
  6. the signal tee (SPEC §16): a user turn posts `user_message` (the mind's
     ENGAGED preempt) and a committed exchange posts `turn_committed` (the
     mind's REFLECT share: world model, promise extraction) onto the
     SignalBus. The reply itself still streams on this reactive path — the
     loop observes the conversation, it never sits in front of it (SPEC §15.3);
  7. the replay button (SPEC §9.11): a `speak` frame reads one line out of the
     transcript back out in her voice. It is not a turn and gets none of a
     turn's machinery — no brain, no draft, no commit, no memory — but it runs
     on this connection's TurnController, so barge-in silences it, a real turn
     takes the floor from it, and the mind will not talk over it;
  8. the voice stack's lifetime (SPEC §9.9): this socket is the only thing in
     the process that wants her ears and voice, so it holds them. The first
     connection warms the stack (and says `warming` while it does), every later
     one joins it, and the last one out drops it — otherwise a host running six
     characters warms six of them at boot for nobody (world/voicestack.py).

Client → server messages (JSON, except audio which is binary frames):
    {"type":"hello", "session_id": "<optional prior id>", "muted": <bool>}
    {"type":"mute", "muted": <bool>}   the room's speaker changed; an unmuted
                                 room's replies are heard, so they skip the
                                 think pass (SPEC §2.4)
    (binary)                     one Float32 PCM mic frame @ 16 kHz (during speech)
    {"type":"endpoint"}          the user's turn is done → transcribe + reply
    {"type":"bargein"}           the user talked over her → cancel the current turn
    {"type":"text", "text":...}  typed input (the chat composer; skips STT)
    {"type":"speak", "message_id":...}
                                 read one line she already said back out (§9.11)

Server → client messages (JSON; audio PCM is base64 in `pcm`):
    {"type":"session", "session_id":...}
    {"type":"warming", "message":...}   her voice is loading — first one in (§9.9)
    {"type":"ready", "tts":...}         …and it landed; the composer reopens.
                                        `tts` is the voice ACTUALLY wired —
                                        "fake" when the real one refused to
                                        load, which the room has to caption
    {"type":"filler"|"audio", "text":..., "sr":..., "pcm": <base64 float32>}
    {"type":"done", "latency":..., "message":...} | {"type":"cancelled"}
    {"type":"speaking", "message_id":...}   a replay was accepted; audio follows
    {"type":"spoken", "message_id":..., "message": <why not, if it didn't>}
                                            …and it is over, however it ended
    {"type":"error", "message":...}
(expressions and chat text now ride /api/events — SPEC §10)
"""
from __future__ import annotations

from yurios import activity

import asyncio
import contextlib
import logging
from contextlib import nullcontext

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from yurios.app.providers.admission import person_waiting
from yurios.desktop.voice.latency import TurnTrace
from yurios.desktop.voice.transcript import is_meaningful_transcript
from yurios.desktop.voice.ws_limits import (
    MAX_TYPED_TEXT_BYTES, VoiceSocketClosed, VoiceSocketGuard, bounded_text,
)
from yurios.desktop.voice.ws_session import (
    Utterance, encode_event, heard_mute, loads_frame, make_sender, open_session, serve,
    stop_turn, turn_controller,
)
from yurios.world.thoughts import viewer
from yurios.world.turns import report_turn

log = logging.getLogger("world.ws")

#: What a room shows while her voice comes up, and how often a download's
#: progress is looked at (SPEC §9.9).
LOADING_VOICE = "loading her voice…"
WARMING_EVERY_S = 1.0
router = APIRouter()


@router.websocket("/ws/voice")
async def voice(ws: WebSocket):
    await serve(ws, _connected)


async def _connected(ws: WebSocket, rt) -> None:
    await ws.accept()
    if not activity.allowed(rt.cfg, "voice"):
        await ws.close(code=1008, reason="Enable voice in House settings → Privacy and background activity.")
        return
    room = asyncio.current_task()
    assert room is not None
    rt.voice_rooms.add(room)
    try:
        await _listen(ws, rt)
        return
    except asyncio.CancelledError:
        if room in rt.voice_rooms or rt.stopping.is_set():
            raise                        # normal Stop or transport teardown
    except activity.Denied:
        pass                             # revoked during a cold warm-up
    finally:
        rt.voice_rooms.discard(room)
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        await ws.close(code=1008, reason="Voice disabled in House settings.")


async def _listen(ws: WebSocket, rt) -> None:
    guard = VoiceSocketGuard(ws, rt.cfg)
    brain = rt.brain
    safe_send = make_sender(ws)

    session_id = await open_session(ws, guard, brain)
    if session_id is None:
        return

    # This socket IS "the user entered the room" (SPEC §9.9): her voice loads
    # here, for as long as somebody is holding one open, and is freed a beat
    # after the last one closes — which is what keeps a node full of characters
    # from warming a Kokoro nobody is listening to. Waiting is per connection:
    # the socket stays open, her avatar is already up, and the greeting fires the
    # moment her voice is ready. Never uses a stand-in.
    #
    # Announced FIRST, before even the session id: the notice is what closes the
    # client's composer, and the gap between "socket open" and "server actually
    # reading" is precisely when a typed line is lost. Nothing below this line
    # is read off the wire until `acquire` returns.
    warming = not rt.voice.loaded
    if warming:
        # Say so rather than looking hung: the client captions it and shuts the
        # composer, and a cold stack is ~20 s of silence (web/js/voice.js).
        await safe_send({"type": "warming", "message": LOADING_VOICE})
    await safe_send({"type": "session", "session_id": session_id})
    # `acquire` counts this listener BEFORE it warms anything, so it belongs
    # inside the release scope, not in front of it: a warm that raises would
    # otherwise leave the count above zero for the life of the process, and
    # `unload` returns early forever — her weights pinned by a connection that
    # never actually got into the room. That is the exact leak the split below
    # exists to prevent, so the guard has to start here.
    try:
        await _warm(rt, safe_send, say=warming)
        if not activity.allowed(rt.cfg, "voice"):
            raise activity.Denied()
        # Always send the all-clear. A demand-driven client closes this socket
        # while muted, and a later reconnect may find an already-warm stack
        # without ever receiving the `warming` frame.
        #
        # It carries the voice that actually landed, because a seam that fell
        # back to the fake is INDISTINGUISHABLE from a working one out here: the
        # turn runs, the reply is in the transcript, and no audio ever plays.
        # Until this field existed the only account of it was one WARNING in the
        # log at boot — so "I unmuted her and she said nothing" was a question
        # you had to leave the room to answer.
        await safe_send({"type": "ready", "tts": rt.voice.tts_name})
        await _in_the_room(ws, rt, session_id, safe_send, guard)
    finally:
        # every way out of the room — a clean close, a reload, a raise — puts the
        # stack down; the last one to leave takes her voice with them (§9.9)
        rt.voice.release()


async def _warm(rt, safe_send, *, say: bool) -> None:
    """Take her voice up, passing on what it is downloading meanwhile.

    The narrator is told to stop rather than cancelled, and waited for: a
    `warming` frame that landed after `ready` would shut the composer again."""
    if not say:
        await rt.voice.acquire()
        return
    landed = asyncio.Event()

    async def narrate() -> None:
        said = ""
        while not landed.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(landed.wait(), WARMING_EVERY_S)
            now = rt.voice.fetching
            if now != said and not landed.is_set():
                said = now
                await safe_send({"type": "warming", "message": now or LOADING_VOICE})

    narrator = asyncio.create_task(narrate(), name="voice-warming")
    try:
        await rt.voice.acquire()
    finally:
        landed.set()
        await narrator


async def _in_the_room(ws: WebSocket, rt, session_id: str, safe_send,
                       guard: VoiceSocketGuard) -> None:
    """One connected client's turn machinery, for as long as they're here.

    Split from the handshake above only so the voice stack is acquired and
    released around exactly this — a listener that leaked because something in
    here raised would pin her weights in memory for the life of the process,
    which is the bug this whole seam exists to avoid.
    """
    brain = rt.brain
    heard = Utterance(rt, guard)
    controller = turn_controller(rt, brain)

    turn_task: asyncio.Task | None = None

    async def run(agen, proactive: bool = False, user_text: str = "",
                  commit_text: str | None = None,
                  client_id: str | None = None,
                  origin: str | None = None) -> None:
        """Pump one turn's OutEvents to the client until it ends or the client goes.

        Spoken sentences accumulate into a `draft` on the hub and commit as a
        `message` on `done` (drop on `cancelled`); expression events reroute
        onto the puppet lane instead of this wire. `proactive` marks lines she
        spoke unprompted (greeting, ambient). A committed real turn is teed
        onto the SignalBus as a `turn_committed` signal — the mind's REFLECT
        share of the conversation (world model, promise extraction). A
        barged-in turn posts nothing.

        `commit_text` is the cold open's exemption (§5.4): what she *shows* is
        given, not accumulated from what she said. Everything the pipeline does
        on the way to TTS — the expression tags, the `*narration*` strip — is
        right for speech and wrong for an authored scene, and a scene committed
        from its audio arrives as the fragments that happened to be in quotes.
        So the text goes up once, whole, as the draft, the audio plays under it,
        and `done` commits the same text the card carries."""
        # `agen` hasn't run a line yet (async generators are lazy), so this is
        # still before the brain is touched: hold the turn while a selfie has
        # her VRAM, and hold it before `turn_started` — the park's quiet gate
        # waits on that counter (§7.6, world/vram.py).
        await safe_send({"type": "processing", "client_id": client_id})
        await rt.model_ready()                     # her model waking (§2.4)
        await rt.camera_done()
        if not activity.allowed(rt.cfg, "voice"):
            return
        rt.turn_started(proactive=proactive)       # the mind (§15.3)
        spoken: list[str] = []                     # the draft
        committed_message: dict | None = None
        drawn = False                              # half a line in every other room
        if commit_text:
            rt.hub.publish("draft", {"text": commit_text})
            drawn = True
        try:
            turn_context = getattr(brain, "turn_context", None)
            context = turn_context(channel="voice", client_id=client_id,
                                   session_id=session_id,
                                   proactive=proactive,
                                   spoken=not guard.muted) \
                if turn_context else nullcontext()
            view = viewer(rt)
            capture = guard.muted and not proactive and rt.cfg.chat_thinking
            with context, view.observe() if capture else nullcontext():
                async for ev in agen:
                    if not activity.allowed(rt.cfg, "voice"):
                        controller.cancel()
                        return
                    if ev.kind == "expression":        # one lane for the face (§10)
                        rt.controller.set_expression(ev.expression, 1.0, reset_ms=0)
                        continue                       # …so it never reaches the wire
                    if ev.kind == "audio" and ev.text:  # the draft grows
                        spoken.append(ev.text)
                        if not commit_text:            # …unless the text is given
                            rt.hub.publish("draft", {"text": " ".join(spoken)})
                            drawn = True
                    elif ev.kind == "done" and (spoken or commit_text
                                                or ev.tool_outcomes):  # commit
                        # Wordless with outcomes: a hand ran and that was the
                        # reply (turn.py). Nothing to draw; REFLECT still hears it.
                        if spoken or commit_text:
                            committed_message = rt.post_message(
                                "assistant", commit_text or " ".join(spoken),
                                proactive=proactive, channel="voice",
                                session_id=session_id,
                                origin=origin,
                                reasoning=await rt.thoughts.save(view) if capture else None)
                            drawn = False
                        if user_text:                  # the SignalBus tee
                            rt.signals.post("turn_committed",
                                            {"text": user_text,
                                             "reply": " ".join(spoken),
                                             "tool_outcomes": ev.tool_outcomes},
                                            source="voice")
                    elif ev.kind in ("cancelled", "error"):   # no trace
                        rt.hub.publish("draft_cancel", {})
                        drawn = False
                    payload = encode_event(ev)
                    if ev.kind == "error":         # whose line got no answer
                        payload["client_id"] = client_id
                    if ev.kind == "done":
                        payload["client_id"] = client_id
                        if committed_message:
                            payload["message"] = committed_message
                        payload["active_selfies"] = (
                            rt.selfies.active_ids(client_id)
                            if rt.selfies and client_id else [])
                    if not await safe_send(payload):
                        controller.cancel()        # client vanished → tear the turn down
                        return
        except Exception as e:
            log.exception("turn stream failed")
            report_turn(rt, "turn_failed", e)      # her server? (SPEC §31.5)
            rt.hub.publish("draft_cancel", {})
            drawn = False
            await safe_send({"type": "error", "message": "turn failed",
                             "client_id": client_id})
        finally:
            # Voice switched off, the client gone, the room cancelled: no event
            # says those, and a draft left up locks the buttons under it.
            if drawn:
                rt.hub.publish("draft_cancel", {})
            rt.turn_ended()
            # "no trace" has to mean her memory too. `stream_reply`
            # writes the user's line into the session window before the first
            # token (the model must see it); `persist` writes her half. Every way
            # out of the pump that isn't a clean commit — barge-in, brain error,
            # a client that vanished mid-turn — leaves only the first half, and
            # the next prompt reads it as a question she still owes an answer to:
            # she replies to it a second time, folded into the new turn. This is
            # the rollback. A no-op after a clean turn (persist took the pending)
            # and for greeting/ambient lines (they never append one).
            brain.abandon(session_id)

    replay_task: asyncio.Task | None = None

    async def replay(text: str, message_id: str) -> None:
        """Pump a re-voiced line to the client until it ends or they go.

        Deliberately not `run`: a replay is not a turn. Nothing was generated,
        so there is no draft to grow, nothing to commit, no signal to tee and
        nothing for her memory to hear about — the line being read is already
        in all four places. All it borrows is the TurnController, which is what
        makes barge-in silence it (SPEC §9.11).
        """
        try:
            async for ev in controller.speak(text):
                if not activity.allowed(rt.cfg, "voice"):
                    controller.cancel()
                    return
                if ev.kind in ("done", "cancelled"):
                    break                      # `spoken` is this pump's ending
                if not await safe_send(encode_event(ev)):
                    controller.cancel()        # client vanished → stop synthesizing
                    return
        except Exception:
            log.exception("replay failed")
            await safe_send({"type": "error", "message": "she couldn’t say that again"})
        finally:
            # Always, by every exit: this frame is what puts the button on the
            # message back out. A replay that ends in silence and leaves a
            # spinner turning is worse than one that fails out loud.
            await safe_send({"type": "spoken", "message_id": message_id})

    async def stop_replay() -> None:
        """Take the floor back from a replay, and wait until it has let go."""
        nonlocal replay_task
        await stop_turn(controller, replay_task)
        replay_task = None

    def busy() -> bool:
        """Is she mid-sentence — either answering, or reading a line back out?"""
        return bool((turn_task and not turn_task.done())
                    or (replay_task and not replay_task.done()))

    # the ambient injector (SPEC §15.5). The mind calls this to
    # speak a self-initiated line — a murmur, a timer announcement, a reach-out
    # — THROUGH this connection: same TurnController, so a barge-in cancels her
    # own initiative the same way it cancels a reply. Returns False when a turn
    # is already in flight — the mind treats that as "she's busy".
    async def inject(cue: str, *, origin: str | None = None) -> bool:
        nonlocal turn_task
        if not activity.allowed(rt.cfg, "voice"):
            return False
        if rt.stopping.is_set() or busy():      # …a replay counts: one mouth
            return False
        turn_task = rt.start_live_task(run(
            controller.run_turn(session_id, "", persist=False,
                                tokens=brain.stream_ambient(session_id, cue)),
            proactive=True, origin=origin), name="voice-ambient")  # she reached out
        return True

    rt.attach_ambient(session_id, inject)

    # she speaks first (B2 §7): greet from memory the moment the headset goes on —
    # but only once per session. Check-and-mark is atomic on the event loop.
    # The text route's rules hold here too (SPEC §9.8): greeted already, an SSE
    # flap, a thread that spoke inside five minutes, or two of her lines already
    # unanswered are all quiet, and `greet_is_moot` marks each of them greeted.
    if not rt.turns.greet_is_moot(session_id):
        rt.greeted.add(session_id)
        turn_task = rt.start_live_task(run(
            controller.run_turn(session_id, "", persist=False,
                                tokens=brain.stream_greeting(session_id)),
            proactive=True,                    # she speaks first
            commit_text=brain.cold_open()),     # from the card on first arrival
            name="voice-greeting")

    try:
        while True:
            msg = await guard.receive(safe_send)
            if not activity.allowed(rt.cfg, "voice"):
                await ws.close(code=1008, reason="Voice disabled in House settings.")
                return
            if rt.stopping.is_set():
                break
            if msg["type"] == "websocket.disconnect":
                break

            try:
                guard.accept_text_frame(msg.get("text"))
            except OverflowError as exc:
                await guard.reject_limit(str(exc))
                return

            if "bytes" in msg and msg["bytes"] is not None:
                # a mic frame during the user's turn → feed STT (endpointing on
                # the client); the VAD verdict feeds the gate (B2 §3.4).
                try:
                    heard.feed(msg["bytes"])
                except (ValueError, OverflowError) as exc:
                    await guard.reject_limit(str(exc))
                    return
                continue

            data = loads_frame(msg.get("text"))
            kind = data.get("type")

            if kind == "pong":
                continue

            if kind == "mute":
                heard_mute(guard, data)            # the next turn's think pass (§2.4)
                continue

            if kind == "bargein":
                controller.cancel()                # tears down TTS + generation
                continue

            if kind == "reset_audio":
                heard.reset()
                continue

            if kind == "cancel":
                controller.cancel()
                selfie_ids = data.get("selfie_ids")
                cancel_client = data.get("client_id")
                if rt.selfies and isinstance(cancel_client, str) and cancel_client:
                    ids = [str(i) for i in selfie_ids[:16]] \
                        if isinstance(selfie_ids, list) else []
                    await rt.selfies.cancel(
                        ids, client_id=cancel_client)
                await safe_send({"type": "cancelled",
                                 "client_id": data.get("client_id")})
                continue

            if kind == "speak":
                # Read one of her lines back out (SPEC §9.11) — the button on
                # her chat bubbles. The id, never the words: what comes back is
                # resolved out of her own transcript, so this frame can ask her
                # to repeat herself and cannot put anything else in her mouth.
                message_id = data.get("message_id")
                if not isinstance(message_id, str) or not 0 < len(message_id) <= 64:
                    await guard.reject_limit("message_id required")
                    return
                line = rt.spoken_line(message_id)
                if line is None:
                    # The ring is ~200 lines deep and the process's memory: a
                    # page that has been open a long time can still be showing
                    # one that has fallen off it. Say that, rather than nothing.
                    await safe_send({"type": "spoken", "message_id": message_id,
                                     "message": "that line has fallen out of "
                                                "the transcript"})
                    continue
                if turn_task and not turn_task.done():
                    # She is mid-reply. A barge-in commits nothing (§4.4), so a
                    # replay must never be the thing that throws a live turn
                    # away — pressing the button waits its turn, and says so.
                    await safe_send({"type": "spoken", "message_id": message_id,
                                     "message": "she’s still talking"})
                    continue
                await stop_replay()            # a second press takes the floor
                await safe_send({"type": "speaking", "message_id": message_id})
                replay_task = rt.start_live_task(
                    replay(line, message_id), name="voice-replay")
                continue

            if kind == "endpoint" or kind == "text":
                # The last pump may already be persisting. Stand down its
                # model call before waiting for that pump to finish (§2.6).
                async with person_waiting() as waiting:
                    # a new turn starts: make sure the previous one is torn down
                    # first — a replay reading out loud included, and that one
                    # first, since `run_turn` is about to arm a new cancel token
                    await stop_replay()
                    await stop_turn(controller, turn_task)
                    picture = None
                    if kind == "text":
                        try:
                            text = bounded_text(data.get("text"),
                                                maximum=MAX_TYPED_TEXT_BYTES,
                                                field="text")
                        except ValueError as exc:
                            await guard.reject_limit(str(exc))
                            return
                        # A picture typed with the line (SPEC §35). The id, never
                        # the bytes: the file went up over HTTP before this frame
                        # was sent, which is what keeps this socket's frames small.
                        image_id = data.get("image_id")
                        if isinstance(image_id, str) and image_id:
                            picture = rt.uploads.get(image_id) if rt.image_input else None
                            if picture is None:
                                await safe_send({"type": "rejected",
                                                 "client_id": data.get("client_id"),
                                                 "message": "that picture is gone"})
                                continue
                    else:
                        text = await heard.transcribe()
                    heard.reset()
                    # last net: a punctuation-only hallucination is not a turn (B2 §3.2)
                    # — unless a picture came with it, which nobody hallucinates.
                    if picture is None and not is_meaningful_transcript(text):
                        if kind == "text":
                            await safe_send({"type": "rejected",
                                             "client_id": data.get("client_id"),
                                             "message": "not a meaningful turn"})
                        continue
                    # the user's turn joins the transcript — this is
                    # what makes a *spoken* turn visible in the chat panel (§2.6)
                    client_id = data.get("client_id")
                    if not isinstance(client_id, str) or len(client_id) > 64:
                        client_id = None
                    entry = rt.post_message("user", text, channel="voice",
                                            client_id=client_id,
                                            session_id=session_id,
                                            image_url=picture.url if picture else None)
                    await safe_send({"type": "accepted", "message": entry,
                                     "client_id": client_id})
                    # …and the SignalBus — the ENGAGED preempt rides it
                    rt.signals.post("user_message", {"text": text}, source="voice")
                    trace = TurnTrace()
                    turn_task = rt.start_live_task(
                        run(controller.run_turn(
                                session_id, text, trace=trace,
                                image=rt.uploads.data_url(picture) if picture else None),
                            user_text=text, client_id=client_id), name="voice-turn")
                    assert waiting is not None
                    waiting.follow(turn_task)
    except (WebSocketDisconnect, VoiceSocketClosed):
        pass
    finally:
        rt.detach_ambient(session_id)
        if not activity.allowed(rt.cfg, "voice"):
            controller.cancel()
            for task in (turn_task, replay_task):
                if task and not task.done():
                    task.cancel()
        await stop_turn(controller, replay_task)
        await stop_turn(controller, turn_task)
