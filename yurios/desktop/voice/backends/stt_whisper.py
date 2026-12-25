"""faster-whisper STT (SPEC §9.1) — the ears.

CTranslate2 Whisper; real-time on a laptop CPU at tiny/base (→ ch. 24 STT short
list). Tuned for latency over accuracy: a companion needs "close enough, now,"
not a perfect transcript (ch. 32 §4.2 — "tune for latency, not accuracy").

faster-whisper doesn't stream partials natively, so this buffers the utterance's
frames and transcribes on endpoint — correct, and simple. For true streaming
partials (words landing as you speak), swap to Moonshine or Parakeet behind this
same STT seam; nothing above it changes (SPEC §9.1).
"""
from __future__ import annotations

import os
import threading

import numpy as np

from ..fetching import fetch

_INSTALL_HINT = ("faster-whisper not installed. `pip install -e '.[stt]'` — it is "
                 "CTranslate2, not torch, so this one is a ~200 MB install with no "
                 "CUDA. Or run against the fake ears: STT_BACKEND=fake.")


def _repo(model: str) -> str | None:
    """The hub repo faster-whisper loads `model` from; None for a folder on disk."""
    if os.path.isdir(model):
        return None
    if "/" in model:
        return model
    try:
        from faster_whisper.utils import _MODELS
        return _MODELS.get(model)
    except Exception:  # noqa: BLE001 — only the download's progress line needs it
        return None


class WhisperSTT:
    def __init__(self, model: str = "base.en", compute_type: str = "int8",
                 no_speech_threshold: float = 0.6):
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:  # pragma: no cover
            raise RuntimeError(_INSTALL_HINT) from e
        fetch(_repo(model), "model.bin", "her speech recognition")
        # Keep STT on CPU. Under WSL, CTranslate2's auto detection can select the
        # Windows-visible GPU even when the Linux CUDA runtime is unavailable,
        # then fail lazily on the first utterance while loading libcublas.
        self._model = WhisperModel(model, device="cpu", compute_type=compute_type)
        # faster-whisper returns a lazy segment iterator. Hold this lock while it
        # is consumed, not merely while transcribe() constructs it: CTranslate2's
        # model instance is shared, but concurrent inference on it is not.
        self._inference_lock = threading.Lock()
        # Drop segments Whisper itself flags as probably-not-speech. Non-speech
        # (keyboard clatter, a cough) is where Whisper hallucinates text out of
        # nothing; its own `no_speech_prob` is the cheapest signal that a segment
        # is noise (ch. 32 §4.2, with SpeechGate + the transcript filter behind it).
        self._no_speech_threshold = no_speech_threshold

    def create_session(self) -> "WhisperSTTSession":
        return WhisperSTTSession(self)

    def _transcribe(self, audio: np.ndarray) -> str:  # pragma: no cover - real model
        with self._inference_lock:
            segments, _ = self._model.transcribe(
                audio, language="en", beam_size=1, vad_filter=False)
            kept = (seg.text for seg in segments
                    if getattr(seg, "no_speech_prob", 0.0) < self._no_speech_threshold)
            return "".join(kept).strip()


class WhisperSTTSession:
    def __init__(self, engine: WhisperSTT):
        self._engine = engine
        self._frames: list[np.ndarray] = []
        self._sr = 16000

    def reset(self) -> None:
        self._frames = []

    def feed(self, frame: np.ndarray, sample_rate: int) -> None:
        self._sr = sample_rate
        self._frames.append(np.asarray(frame, dtype=np.float32).reshape(-1))

    def final(self) -> str:  # pragma: no cover — needs the real model; fakes cover the loop
        if not self._frames:
            return ""
        audio = np.concatenate(self._frames)
        return self._engine._transcribe(audio)
