"""Fetching her GGUF where someone can watch (SPEC §2.4, app/providers/gguf.py).

On 1 Dec 2026 a restart onto `gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M` said she
was ready, then downloaded 5.8 GB inside her first mind tick with nothing on
any page and nothing in the log. These pin the fetch that replaced it: in the
background, one per file, its progress read off the partial blob, and every
caller meanwhile told how far along it is instead of queueing behind it."""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import pytest

from yurios.app.config import Config
from yurios.app.providers import gguf
from yurios.world.boot import BootBoard

MODEL = "gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M"
FILE = "YuriCore-9B-Q4_K_M.gguf"
SIZE = 4 * 1024 * 1024


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(gguf, "_fetches", {})
    monkeypatch.setattr(gguf, "_WATCH_SECONDS", 0.01)


class Hub:
    """A hub whose one download lands half, waits to be let go, then finishes."""

    def __init__(self, tmp_path, monkeypatch):
        self.half = threading.Event()
        self.go = threading.Event()
        self.downloads = 0
        blobs = tmp_path / "models--Yuri-OS--YuriCore-9B-GGUF" / "blobs"
        hub = self

        class HfApi:
            def list_repo_files(self, **kwargs):
                return ["README.md", FILE, "YuriCore-9B-Q8_0.gguf"]

            def get_paths_info(self, repo, paths, **kwargs):
                return [SimpleNamespace(size=SIZE)]

        def download(**kwargs):
            hub.downloads += 1
            blobs.mkdir(parents=True, exist_ok=True)
            partial = blobs / "abc.incomplete"
            partial.write_bytes(b"\0" * (SIZE // 2))
            hub.half.set()
            assert hub.go.wait(5)
            partial.unlink()
            # the hub hands back a content-addressed blob, as the real cache does
            out = blobs / "bbd8f4db4d4e6d16e6abbf6d847eda0abf601516bec9a1257ebcf1be0aa68389"
            out.write_bytes(b"GGUF" + b"\0" * (SIZE - 4))
            return str(out)

        monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
            HfApi=HfApi, hf_hub_download=download))
        monkeypatch.setattr(gguf, "_validate_gguf_file", lambda path: None)


def _until(check, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "never happened"
        time.sleep(0.01)


def test_a_fetch_says_how_far_it_is_and_callers_are_told_not_kept(tmp_path, monkeypatch):
    hub = Hub(tmp_path, monkeypatch)
    loaded = []
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: loaded.append(model))
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))

    fetch = gguf.ensure_downloaded(MODEL, cfg)
    assert hub.half.wait(5)
    _until(lambda: fetch.done_bytes == SIZE // 2)
    snap = fetch.snapshot()
    assert (snap["state"], snap["filename"], snap["total_bytes"]) == ("downloading", FILE, SIZE)
    assert "YuriCore-9B-Q4_K_M.gguf" in snap["detail"] and "(50%)" in snap["detail"]

    # a turn or a tick meanwhile is told at once, with the same line
    with pytest.raises(gguf.ModelNotReady, match=r"isn't ready yet — downloading .*50%"):
        gguf.get_model(MODEL, cfg)
    # and a second character on the same file shares this fetch
    assert gguf.ensure_downloaded(MODEL, cfg) is fetch

    hub.go.set()
    _until(lambda: fetch.state == gguf.READY)
    assert hub.downloads == 1
    assert loaded == [MODEL]                 # ready means loaded, not just on disk
    assert gguf.downloaded(MODEL, cfg)
    # named as the hub names it, never as the blob it landed in (1 Dec: "bbd8f4db… ready")
    assert fetch.snapshot()["filename"] == FILE and fetch.line() == f"{FILE} ready"


def test_a_file_that_will_not_load_is_not_loaded_again_every_minute(tmp_path, monkeypatch):
    """1 Dec 2026: YuriCore downloaded, then failed every preflight under a
    llama.cpp too old for it. The 60 s rest is for a network that may come
    back; the same file under the same llama.cpp fails the same way, and each
    try is minutes of sacrificial loads."""
    hub = Hub(tmp_path, monkeypatch)
    hub.go.set()
    loads = []

    def load(model, cfg):
        loads.append(model)
        raise RuntimeError("GGUF failed every llama.cpp preflight: tensor 'x' not found")

    monkeypatch.setattr(gguf, "_load_model", load)
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))

    fetch = gguf.ensure_downloaded(MODEL, cfg)
    _until(lambda: fetch.state == gguf.FAILED)
    fetch.finished -= 10 * gguf._RETRY_SECONDS           # long past any rest
    with pytest.raises(gguf.ModelNotReady, match="failed to load .*tensor 'x' not found"
                                                  ".* not retried until a restart"):
        gguf.get_model(MODEL, cfg)
    assert gguf.ensure_downloaded(MODEL, cfg) is fetch
    assert loads == [MODEL] and hub.downloads == 1
    assert not fetch.snapshot()["retryable"]


def test_a_failed_fetch_says_why_and_is_tried_again_after_a_rest(tmp_path, monkeypatch):
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))

    class HfApi:
        def list_repo_files(self, **kwargs):
            raise OSError("no network")

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        HfApi=HfApi, hf_hub_download=None))
    fetch = gguf.ensure_downloaded(MODEL, cfg)
    _until(lambda: fetch.state == gguf.FAILED)
    assert "no network" in fetch.snapshot()["detail"]
    with pytest.raises(gguf.ModelNotReady, match="download failed .*no network"):
        gguf.get_model(MODEL, cfg)
    assert gguf.ensure_downloaded(MODEL, cfg) is fetch      # resting, not hammering

    fetch.finished -= gguf._RETRY_SECONDS
    again = gguf.ensure_downloaded(MODEL, cfg)
    assert again is not fetch
    # the retry runs on its own thread: let it finish against this fake hub,
    # or it outlives the test and reaches the real one, on the network
    _until(lambda: again.state == gguf.FAILED)


def test_the_boot_board_shows_the_download_and_settles_when_she_can_answer(tmp_path, monkeypatch):
    hub = Hub(tmp_path, monkeypatch)
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: None)
    from yurios.world import runtime as runtime_mod
    from yurios.world.config import Config as WorldConfig

    cfg = WorldConfig(_env_file=None, gguf_cache_dir=str(tmp_path),
                      chat_model=MODEL, utility_model=MODEL)
    rt = SimpleNamespace(cfg=cfg, boot=BootBoard(who="yuri"))
    runtime_mod.fetch_gguf(rt, chat=True, utility=True)

    line = lambda: rt.boot.snapshot()["services"][0]           # noqa: E731
    assert line()["label"] == "mind · language model"          # one file, one line
    assert hub.half.wait(5)
    _until(lambda: "(50%)" in line()["detail"])
    assert line()["state"] == "loading" and not rt.boot.snapshot()["done"]

    hub.go.set()
    _until(lambda: line()["state"] == "ready")
    assert rt.boot.snapshot()["done"]


def test_a_model_already_here_is_not_fetched_for_the_picker(tmp_path, monkeypatch):
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    monkeypatch.setattr(gguf, "downloaded", lambda model, cfg: True)
    assert gguf.ensure_downloaded(MODEL, cfg, warm=False) is None
    assert gguf.ensure_downloaded("openrouter/some/model", cfg) is None


def test_no_fetch_means_get_model_loads_as_it_always_did(tmp_path, monkeypatch):
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: "loaded")
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    assert gguf.get_model(MODEL, cfg) == "loaded"


def test_bytes_still_on_the_wire_count_before_the_file_grows(tmp_path, monkeypatch):
    """xet writes the partial file in ~64 MB bursts, so on 1 Dec it read "0 B"
    for the first minute while 4 MB/s arrived. The hub's own byte counts, heard
    through the progress bar it is handed, show the download moving at once."""
    heard = threading.Event()
    go = threading.Event()

    class HfApi:
        def list_repo_files(self, **kwargs):
            return [FILE]

        def get_paths_info(self, repo, paths, **kwargs):
            return [SimpleNamespace(size=SIZE)]

    def download(**kwargs):
        bar = kwargs["tqdm_class"](desc="downloading bytes", total=SIZE, unit="B")
        bar.update_transfer(SIZE // 4)             # on the wire; nothing on disk yet
        heard.set()
        assert go.wait(5)
        bar.update(SIZE)
        out = tmp_path / FILE
        out.write_bytes(b"GGUF" + b"\0" * (SIZE - 4))
        return str(out)

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        HfApi=HfApi, hf_hub_download=download))
    monkeypatch.setattr(gguf, "_validate_gguf_file", lambda path: None)
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))

    fetch = gguf.ensure_downloaded(MODEL, cfg, warm=False)
    assert heard.wait(5)
    assert fetch.done_bytes == SIZE // 4 and "(25%)" in fetch.line()
    go.set()
    _until(lambda: fetch.state == gguf.READY)


def test_no_speed_or_wait_is_guessed_from_the_first_trickle(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(gguf.time, "monotonic", lambda: clock[0])
    fetch = gguf.Fetch(MODEL, "Yuri-OS/YuriCore-9B-GGUF", "Q4_K_M")
    fetch.filename, fetch.total_bytes, fetch.state = FILE, 5_000_000_000, gguf.DOWNLOADING
    fetch.progress(3_000)
    clock[0] += 3.5
    fetch.progress(6_000)
    assert "/s" not in fetch.line() and "left" not in fetch.line()
    clock[0] += 10
    fetch.progress(120_000_000)
    assert "MB/s" in fetch.line() and "min left" in fetch.line()


def test_a_retry_from_the_switchboard_updates_boot_and_checks_the_model(tmp_path, monkeypatch):
    from yurios.world import runtime
    from yurios.world.config import Config as WorldConfig

    monkeypatch.setattr(gguf, "downloaded", lambda *a: False)
    loads = []
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: loads.append(model))
    config = WorldConfig(_env_file=None, gguf_cache_dir=str(tmp_path), chat_model=MODEL)
    rt = SimpleNamespace(cfg=config, boot=BootBoard())
    again = threading.Event()
    attempts = []

    def transfer(model, cfg, *, on_download):
        attempts.append(model)
        if len(attempts) == 1:
            raise OSError("Connection lost")
        assert again.wait(5)
        return tmp_path / FILE

    monkeypatch.setattr(gguf, "resolve_model_file", transfer)
    runtime.fetch_gguf(rt, chat=True, utility=False)
    first = gguf.fetch_for(MODEL, config)
    _until(lambda: rt.boot.snapshot()["services"][0]["state"] == "failed")
    snapshot = first.snapshot()
    assert snapshot["retryable"] and 0 < snapshot["retry_after"] <= 60
    assert gguf.ensure_downloaded(MODEL, config, warm=False) is first
    first.finished -= gguf._RETRY_SECONDS
    assert first.snapshot()["retry_after"] == 0
    second = gguf.ensure_downloaded(MODEL, config, warm=False)
    assert second is not first
    assert rt.boot.snapshot()["services"][0]["state"] == "loading"
    again.set()
    _until(lambda: rt.boot.snapshot()["services"][0]["state"] == "ready")
    assert attempts == [MODEL, MODEL] and loads == [MODEL]
