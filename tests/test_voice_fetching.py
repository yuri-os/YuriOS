"""A voice model's first download, said in the room (SPEC §9.9)."""
from __future__ import annotations

import sys
import time
from types import SimpleNamespace

import pytest

from yurios.desktop.voice import fetching
from yurios.world import voicestack
from yurios.world.boot import BootBoard

pytest.importorskip("fastapi")
from starlette.testclient import TestClient                       # noqa: E402

from yurios.desktop.voice.backends.fakes import FakeBrain, FakeTTS   # noqa: E402
from yurios.world.main import create_app                          # noqa: E402
from yurios.world.routes import voice_ws                          # noqa: E402


@pytest.fixture
def hub(monkeypatch):
    """A hub with nothing cached; `download` is what one fetch does with its bar."""
    state = SimpleNamespace(cached=None, asked=[], download=lambda bar: None)

    def get(repo, filename, *, tqdm_class):
        state.asked.append((repo, filename))
        with tqdm_class(total=327_000_000, initial=0, desc="x") as bar:
            state.download(bar)

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        hf_hub_download=get, try_to_load_from_cache=lambda *_: state.cached))
    return state


def test_a_download_says_how_far_along_it_is(hub):
    def download(bar):
        bar.update_transfer(100_000_000)
        bar.update(60_000_000)                   # written lags received
        bar.update_transfer(300_000_000)         # retried chunks count twice

    hub.download, said = download, []
    with fetching.telling(said.append):
        fetching.fetch("a/b", "w.bin", "her voice")
    head = "downloading her voice (first time only)"
    assert said == [f"{head}…", f"{head}: 100 of 327 MB", f"{head}: 100 of 327 MB",
                    f"{head}: 327 of 327 MB", ""]


def test_what_is_already_here_is_not_announced(hub):
    hub.cached, said = "/cache/w.bin", []
    with fetching.telling(said.append):
        fetching.fetch("a/b", "w.bin", "her voice")
    assert said == [] and hub.asked == []


def test_nobody_listening_leaves_it_to_the_library(hub):
    fetching.fetch("a/b", "w.bin", "her voice")
    assert hub.asked == []


def test_a_failed_download_is_left_for_the_library_to_report(hub):
    def broken(bar):
        raise OSError("offline")

    hub.download, said = broken, []
    with fetching.telling(said.append):
        fetching.fetch("a/b", "w.bin", "her voice")
    assert said[-1] == ""


def test_the_room_hears_the_download_and_nothing_after_ready(cfg, hub, monkeypatch):
    def download(bar):
        for _ in range(4):
            bar.update(50_000_000)
            time.sleep(0.05)

    def build_tts(_cfg):
        fetching.fetch("a/b", "w.bin", "her voice")
        time.sleep(0.05)                         # then loads it
        return FakeTTS(), "fake"

    hub.download = download
    monkeypatch.setattr(voicestack, "build_tts", build_tts)
    monkeypatch.setattr(voice_ws, "WARMING_EVERY_S", 0.01)
    app = create_app(cfg.model_copy(update={"voice_preload": False}), brain=FakeBrain())
    with TestClient(app) as c, c.websocket_connect("/ws/voice") as ws:
        ws.send_json({"type": "hello", "session_id": None})
        frames = []
        while not frames or frames[-1]["type"] != "done":
            frames.append(ws.receive_json())
    kinds = [f["type"] for f in frames]
    notes = [f["message"] for f in frames if f["type"] == "warming"]
    assert notes[0] == voice_ws.LOADING_VOICE
    assert any("of 327 MB" in n for n in notes)
    assert "warming" not in kinds[kinds.index("ready"):]


def test_the_boot_panel_shows_it_too(cfg, hub, monkeypatch):
    seen = []
    board = BootBoard()

    def build_tts(_cfg):
        with_note = fetching._listener.get()
        assert with_note is not None
        with_note("downloading her voice (first time only): 5 of 327 MB")
        seen.append(next(s["detail"] for s in board.snapshot()["services"]
                         if s["key"] == "tts"))
        with_note("")
        return FakeTTS(), "fake"

    monkeypatch.setattr(voicestack, "build_tts", build_tts)
    stack = voicestack.VoiceStack(cfg, board)
    stack.load()
    assert seen == ["downloading her voice (first time only): 5 of 327 MB"]
    assert stack.fetching == ""
