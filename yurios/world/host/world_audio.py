"""Multiplexed world audio WebSocket (`/ws/worlds/{wid}/audio`) and spatial TTS fanout (SPEC §40.9).

One audio WebSocket per world view replaces opening N per-character `/ws/voice`
sockets:
  - Upstream: user mic Float32 PCM @ 16 kHz + addressed target resident flow to
    the shared STT/VAD stack (`SharedVoicePool`).
  - Downstream: speaker-tagged `{type: "audio", speaker, speaker_name,
    utterance_id, text, sr, pcm}` Float32 PCM frames for every resident
    speaking within engine-determined earshot of the user's avatar.
  - Unattended rule: TTS **MUST** run only while at least one world view is
    open and the user's avatar is within earshot; unattended resident-to-resident
    exchanges skip TTS completely.
"""
from __future__ import annotations

from yurios import activity

import asyncio
import base64
import logging
import uuid
from typing import Any

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect

from yurios.app.providers.admission import person_waiting
from yurios.desktop.voice.latency import TurnTrace
from yurios.desktop.voice.transcript import is_meaningful_transcript
from yurios.desktop.voice.ws_limits import (
    MAX_TYPED_TEXT_BYTES,
    VoiceSocketClosed,
    VoiceSocketGuard,
    bounded_text,
)
from yurios.desktop.voice.ws_session import (
    Utterance,
    loads_frame,
    make_sender,
    stop_turn,
    turn_controller,
)
from yurios.sim import validate_world_id

from .hosting import CharacterHost
from .world_bridge import WorldBridge

log = logging.getLogger("world.host.audio")


class _AudioClient:
    def __init__(self, client_id: str, send: Any) -> None:
        self.client_id = client_id
        self.send = send


async def _acquire_voice(voice: Any) -> bool:
    """VoiceStack counts a listener before warming. Balance even a failed warm."""
    try:
        await voice.acquire()
    except activity.Denied:
        voice.release()
        return False
    except BaseException:
        voice.release()
        raise
    return True


class WorldAudioHub:
    """Tracks connected `/ws/worlds/{wid}/audio` sockets and fans out spatial TTS (SPEC §40.9)."""

    def __init__(self, host: CharacterHost, bridge: WorldBridge) -> None:
        self.host = host
        self.bridge = bridge
        self._clients: dict[str, dict[str, _AudioClient]] = {}
        self._synth_locks: dict[str, asyncio.Lock] = {}
        self.tts_calls: int = 0
        self.tts_skipped_unattended: int = 0

    def has_listeners(self, world_id: str) -> bool:
        return bool(self._clients.get(world_id))

    def listener_count(self, world_id: str) -> int:
        return len(self._clients.get(world_id, {}))

    def register(self, world_id: str, send: Any) -> str:
        cid = f"wa-{uuid.uuid4().hex[:8]}"
        self._clients.setdefault(world_id, {})[cid] = _AudioClient(cid, send)
        return cid

    def unregister(self, world_id: str, client_id: str) -> None:
        bucket = self._clients.get(world_id)
        if not bucket:
            return
        bucket.pop(client_id, None)
        if not bucket:
            self._clients.pop(world_id, None)

    async def broadcast(self, world_id: str, payload: dict[str, Any]) -> int:
        clients = list(self._clients.get(world_id, {}).values())
        if not clients:
            return 0

        async def _send_one(client: _AudioClient) -> tuple[str, bool]:
            try:
                ok = await asyncio.wait_for(client.send(payload), timeout=2.0)
                return client.client_id, bool(ok)
            except asyncio.TimeoutError:
                return client.client_id, False

        results = await asyncio.gather(*(_send_one(c) for c in clients))
        delivered = 0
        dead: list[str] = []
        for cid, ok in results:
            if ok:
                delivered += 1
            else:
                dead.append(cid)
        for cid in dead:
            self.unregister(world_id, cid)
        return delivered

    async def speak_resident(
        self,
        world_id: str,
        speaker_id: str,
        speaker_name: str,
        text: str,
        *,
        rt: Any,
    ) -> int:
        """Synthesize and fan out spatial PCM for `speaker_id` iff a view is open
        and the user is within earshot (SPEC §40.9). Returns chunks broadcast."""
        clean = (text or "").strip()
        if not clean or not activity.allowed(getattr(rt, "cfg", None), "voice"):
            return 0
        if not self.has_listeners(world_id) or not self.bridge.user_in_earshot(world_id, speaker_id):
            self.tts_skipped_unattended += 1
            return 0

        lock = self._synth_locks.setdefault(speaker_id, asyncio.Lock())
        async with lock:
            if not activity.allowed(getattr(rt, "cfg", None), "voice"):
                return 0
            if not self.has_listeners(world_id) or not self.bridge.user_in_earshot(world_id, speaker_id):
                self.tts_skipped_unattended += 1
                return 0
            acquired = False
            tts = getattr(rt, "tts", None)
            voice = getattr(rt, "voice", None)
            if tts is None and voice is not None:
                if not await _acquire_voice(voice):
                    return 0
                acquired = True
                tts = getattr(rt, "tts", None)
            if tts is None or not activity.allowed(getattr(rt, "cfg", None), "voice"):
                if acquired and voice is not None:
                    voice.release()
                return 0
            utterance_id = f"utt-{uuid.uuid4().hex[:8]}"
            chunks_sent = 0
            self.tts_calls += 1
            try:
                chunks = await asyncio.to_thread(lambda: list(tts.stream(clean)))
                for chunk in chunks:
                    if (not self.has_listeners(world_id)
                            or not activity.allowed(getattr(rt, "cfg", None), "voice")):
                        break
                    pcm_b64 = base64.b64encode(
                        chunk.audio.astype(np.float32).tobytes()
                    ).decode("ascii")
                    await self.broadcast(world_id, {
                        "type": "audio",
                        "speaker": speaker_id,
                        "speaker_name": speaker_name,
                        "utterance_id": utterance_id,
                        "text": chunk.text,
                        "sr": int(chunk.sample_rate),
                        "pcm": pcm_b64,
                    })
                    chunks_sent += 1
                if chunks_sent > 0:
                    await self.broadcast(world_id, {
                        "type": "done",
                        "speaker": speaker_id,
                        "utterance_id": utterance_id,
                    })
            except Exception:  # noqa: BLE001 — TTS failure never breaks the world
                log.warning("world %s: spatial TTS failed for %s", world_id, speaker_id, exc_info=True)
            finally:
                if acquired and voice is not None:
                    voice.release()
            return chunks_sent

    def _pick_resident_id(self, world_id: str, requested: str | None) -> str | None:
        if requested:
            rec = self.host.registry.get(requested)
            if rec is not None and rec.residence.world == world_id and self.host.runtime(requested) is not None:
                return requested
        for cid in self.bridge.near_residents(world_id):
            if self.host.runtime(cid) is not None:
                return cid
        active, _ = self.bridge.active_and_dormant(world_id)
        for cid in active:
            if self.host.runtime(cid) is not None:
                return cid
        return None

    async def handle_socket(self, ws: WebSocket, wid: str) -> None:
        """Serve one multiplexed `/ws/worlds/{wid}/audio` connection (SPEC §40.9)."""
        try:
            validate_world_id(wid)
        except ValueError:
            await ws.close(code=1008, reason="invalid world id")
            return
        if self.bridge.worlds.registry.get(wid) is None:
            await ws.close(code=1008, reason="no such world")
            return

        limiter = getattr(self.host, "voice_ws_limiter", None)
        if limiter is not None and not limiter.try_acquire():
            await ws.close(code=4429, reason="too many voice connections")
            return
        try:
            await self._serve_socket(ws, wid)
        finally:
            if limiter is not None:
                limiter.release()

    async def _serve_socket(self, ws: WebSocket, wid: str) -> None:
        await ws.accept()
        safe_send = make_sender(ws)
        guard = VoiceSocketGuard(ws, self.host.base)

        try:
            first = await guard.receive_initial()
        except VoiceSocketClosed:
            return
        try:
            guard.accept_text_frame(first.get("text"))
        except OverflowError as exc:
            await guard.reject_limit(str(exc))
            return
        hello = loads_frame(first.get("text"))
        if first.get("type") != "websocket.receive" or hello.get("type") != "hello":
            await guard.reject_limit("world audio hello required")
            return

        raw_target = hello.get("target")
        target_id = self._pick_resident_id(
            wid, str(raw_target).strip() if isinstance(raw_target, str) and raw_target.strip() else None
        )
        client_id = self.register(wid, safe_send)

        # Shared STT/VAD holder: acquired once per socket (via SharedVoicePool).
        stt_rt: Any = None
        stt_acquired = False
        utterance: Utterance | None = None

        async def _ensure_stt() -> Utterance | None:
            nonlocal stt_rt, stt_acquired, utterance
            cid = target_id or self._pick_resident_id(wid, None)
            rt = self.host.runtime(cid) if cid else None
            allowed = rt is not None and activity.allowed(rt.cfg, "voice")
            if utterance is not None:
                if allowed and rt is stt_rt:
                    return utterance
                # Discard pending audio when switching residents or losing
                # permission. A new target cannot borrow the previous grant.
                if stt_acquired:
                    stt_rt.voice.release()
                    stt_acquired = False
                stt_rt = utterance = None
            if rt is None or not allowed:
                return None
            if getattr(rt, "stt", None) is None and getattr(rt, "voice", None) is not None:
                if not await _acquire_voice(rt.voice):
                    return None
                stt_acquired = True
            if getattr(rt, "stt", None) is None or not activity.allowed(rt.cfg, "voice"):
                if stt_acquired and getattr(rt, "voice", None) is not None:
                    rt.voice.release()
                    stt_acquired = False
                return None
            stt_rt = rt
            utterance = Utterance(rt, guard)
            return utterance

        active_controller: Any = None
        active_task: asyncio.Task[None] | None = None
        active_speaker: str | None = None
        held_tts_voices: set[Any] = set()

        async def _ensure_voice(rt: Any) -> bool:
            voice = getattr(rt, "voice", None)
            if voice is not None and voice not in held_tts_voices:
                if not await _acquire_voice(voice):
                    return False
                held_tts_voices.add(voice)
            return activity.allowed(rt.cfg, "voice")

        async def _run_addressed_turn(cid: str, text: str,
                                      client_msg_id: str | None) -> asyncio.Task | None:
            nonlocal active_controller, active_task, active_speaker
            rt = self.host.runtime(cid)
            if rt is None:
                await safe_send({"type": "error", "message": f"resident {cid} is not running"})
                return None
            rec = self.host.registry.get(cid)
            speaker_name = rec.display.name if rec is not None else cid
            if active_controller is not None:
                await stop_turn(active_controller, active_task)
                active_controller = None
                active_task = None
                active_speaker = None

            if not activity.allowed(rt.cfg, "voice"):
                await safe_send({"type": "error", "message": "Enable voice in House settings."})
                return None
            if not await _ensure_voice(rt):
                return None
            session_id = rt.brain.resolve_session(None)
            entry = rt.post_message(
                "user",
                text,
                channel="world_voice",
                client_id=client_msg_id,
                session_id=session_id,
            )
            await safe_send({
                "type": "accepted",
                "speaker": cid,
                "message": entry,
                "client_id": client_msg_id,
            })
            rt.signals.post("user_message", {"text": text}, source="world_voice")
            # Notify the engine & earshot neighbours (overheard at low salience, §40.9).
            self.bridge.on_user_spoke(wid, cid, text)

            ctrl = turn_controller(rt, rt.brain)
            active_controller = ctrl
            active_speaker = cid
            utterance_id = f"utt-{uuid.uuid4().hex[:8]}"

            async def _pump() -> None:
                spoken: list[str] = []
                committed_msg: dict[str, Any] | None = None
                drawn = False                      # half a line in her other rooms
                await rt.model_ready()             # her model waking (§2.4)
                await rt.camera_done()
                if not activity.allowed(rt.cfg, "voice"):
                    return
                rt.turn_started(proactive=False)
                try:
                    trace = TurnTrace()
                    async for ev in ctrl.run_turn(session_id, text, trace=trace):
                        if not activity.allowed(rt.cfg, "voice"):
                            ctrl.cancel()
                            return
                        if ev.kind == "expression" and ev.expression:
                            rt.controller.set_expression(ev.expression, 1.0, reset_ms=0)
                            continue
                        if ev.kind in ("audio", "filler") and ev.audio is not None:
                            if ev.kind == "audio" and ev.text:
                                spoken.append(ev.text)
                                rt.hub.publish("draft", {"text": " ".join(spoken)})
                                drawn = True
                            pcm_b64 = base64.b64encode(
                                ev.audio.audio.astype(np.float32).tobytes()
                            ).decode("ascii")
                            await self.broadcast(wid, {
                                "type": ev.kind,
                                "speaker": cid,
                                "speaker_name": speaker_name,
                                "utterance_id": utterance_id,
                                "text": ev.text or "",
                                "sr": int(ev.audio.sample_rate),
                                "pcm": pcm_b64,
                            })
                        elif ev.kind == "done":
                            if spoken:
                                committed_msg = rt.post_message(
                                    "assistant",
                                    " ".join(spoken),
                                    channel="world_voice",
                                    session_id=session_id,
                                )
                                drawn = False
                            rt.signals.post(
                                "turn_committed",
                                {
                                    "text": text,
                                    "reply": " ".join(spoken),
                                    "tool_outcomes": ev.tool_outcomes,
                                },
                                source="world_voice",
                            )
                            await self.broadcast(wid, {
                                "type": "done",
                                "speaker": cid,
                                "utterance_id": utterance_id,
                                "client_id": client_msg_id,
                                "message": committed_msg,
                            })
                        elif ev.kind in ("cancelled", "error"):
                            rt.hub.publish("draft_cancel", {})
                            drawn = False
                            await safe_send({
                                "type": ev.kind,
                                "speaker": cid,
                                "utterance_id": utterance_id,
                                "client_id": client_msg_id,
                                **(ev.detail or {}),
                            })
                except Exception:  # noqa: BLE001
                    log.exception("world %s audio turn failed for %s", wid, cid)
                    rt.hub.publish("draft_cancel", {})
                    drawn = False
                    await safe_send({
                        "type": "error",
                        "speaker": cid,
                        "message": "turn failed",
                        "client_id": client_msg_id,
                    })
                finally:
                    if drawn:                      # voice switched off, or cancelled
                        rt.hub.publish("draft_cancel", {})
                    rt.turn_ended()
                    rt.brain.abandon(session_id)

            active_task = rt.start_live_task(_pump(), name=f"world-audio-{cid}")
            return active_task

        await safe_send({
            "type": "ready",
            "world_id": wid,
            "target": target_id,
            "near": self.bridge.near_residents(wid),
        })

        try:
            while True:
                msg = await guard.receive(safe_send)
                if msg["type"] == "websocket.disconnect":
                    break
                try:
                    guard.accept_text_frame(msg.get("text"))
                except OverflowError as exc:
                    await guard.reject_limit(str(exc))
                    return

                if "bytes" in msg and msg["bytes"] is not None:
                    utt = await _ensure_stt()
                    if utt is None:
                        continue
                    try:
                        utt.feed(msg["bytes"])
                    except (ValueError, OverflowError) as exc:
                        await guard.reject_limit(str(exc))
                        return
                    continue

                data = loads_frame(msg.get("text"))
                kind = data.get("type")
                if kind == "pong":
                    continue
                if kind == "target":
                    req_actor = data.get("actor_id")
                    resolved = self._pick_resident_id(
                        wid, str(req_actor).strip() if isinstance(req_actor, str) else None
                    )
                    target_id = resolved
                    await safe_send({
                        "type": "target_ack",
                        "target": target_id,
                        "near": self.bridge.near_residents(wid),
                    })
                    continue
                if kind == "reset_audio":
                    if utterance is not None:
                        utterance.reset()
                    continue
                if kind == "bargein":
                    if active_controller is not None:
                        active_controller.cancel()
                    await safe_send({"type": "bargein_ack", "speaker": active_speaker})
                    continue
                if kind in ("endpoint", "text"):
                    req_target = data.get("target")
                    resolved = self._pick_resident_id(
                        wid,
                        str(req_target).strip()
                        if isinstance(req_target, str) and req_target.strip()
                        else target_id,
                    )
                    if not resolved:
                        await safe_send({"type": "error", "message": "no active resident to address"})
                        continue
                    target_id = resolved
                    client_msg_id = data.get("client_id")
                    if not isinstance(client_msg_id, str) or len(client_msg_id) > 64:
                        client_msg_id = None
                    if kind == "text":
                        try:
                            text = bounded_text(
                                data.get("text"),
                                maximum=MAX_TYPED_TEXT_BYTES,
                                field="text",
                            )
                        except ValueError as exc:
                            await guard.reject_limit(str(exc))
                            return
                    else:
                        utt = await _ensure_stt()
                        if utt is None:
                            await safe_send({"type": "error", "message": "STT unavailable"})
                            continue
                        text = await utt.transcribe()
                        utt.reset()
                    if not is_meaningful_transcript(text):
                        if kind == "text":
                            await safe_send({
                                "type": "rejected",
                                "client_id": client_msg_id,
                                "message": "not a meaningful turn",
                            })
                        continue
                    async with person_waiting() as waiting:
                        pump = await _run_addressed_turn(target_id, text, client_msg_id)
                        if pump is not None:
                            assert waiting is not None
                            waiting.follow(pump)
        except (WebSocketDisconnect, VoiceSocketClosed):
            pass
        finally:
            self.unregister(wid, client_id)
            if active_controller is not None:
                await stop_turn(active_controller, active_task)
            for voice in list(held_tts_voices):
                voice.release()
            held_tts_voices.clear()
            if stt_acquired and stt_rt is not None and getattr(stt_rt, "voice", None) is not None:
                stt_rt.voice.release()
