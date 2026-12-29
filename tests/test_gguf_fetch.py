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


async def test_retune_releases_only_the_character_that_left_a_shared_download(cfg, tmp_path, monkeypatch):
    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world import runtime
    from yurios.world.main import Runtime

    hub = Hub(tmp_path, monkeypatch)
    loads = []
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: loads.append(model))
    config = cfg.model_copy(update={"chat_model": MODEL, "utility_model": MODEL,
                                    "gguf_cache_dir": str(tmp_path)})
    rt = Runtime(config, brain=FakeBrain())
    rt.boot = BootBoard()
    other = SimpleNamespace(cfg=config.model_copy(), boot=BootBoard())
    runtime.fetch_gguf(rt, chat=True, utility=True)
    runtime.fetch_gguf(other, chat=True, utility=False)
    fetch = gguf.fetch_for(MODEL, config)
    try:
        assert hub.half.wait(5)
        await rt.retune({"chat_model": "ollama/second"})
        assert not rt.boot.snapshot()["done"]         # utility still needs the same file
        await rt.retune({"utility_model": "ollama/second"})
        switched = rt.boot.snapshot()
        assert switched["done"] and switched["services"][0]["state"] == "skipped"
        assert not other.boot.snapshot()["done"] and fetch.active
    finally:
        hub.go.set()
        _until(lambda: other.boot.snapshot()["done"])
    assert other.boot.snapshot()["services"][0]["state"] == "ready"
    assert rt.boot.snapshot()["services"] == switched["services"]
    assert loads == [MODEL]


async def test_a_character_switched_onto_a_download_gets_its_load_check_in_view(
        cfg, tmp_path, monkeypatch):
    """Started from the picker, so nobody was waiting for it to load. Hers read
    "ready" with nothing loaded, and her next turn stopped for minutes (§31.4)."""
    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world import runtime
    from yurios.world.main import Runtime

    hub = Hub(tmp_path, monkeypatch)
    loads = []
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: loads.append(model))
    config = cfg.model_copy(update={"chat_model": "ollama/first", "utility_model": "ollama/first",
                                    "gguf_cache_dir": str(tmp_path)})
    rt = Runtime(config, brain=FakeBrain())
    rt.boot = BootBoard()
    runtime.fetch_gguf(rt, chat=True, utility=True)          # nothing of hers to fetch
    assert rt.boot.snapshot()["services"] == []
    fetch = gguf.ensure_downloaded(MODEL, config, warm=False)
    try:
        assert hub.half.wait(5)
        await rt.retune({"chat_model": MODEL})
        line, = rt.boot.snapshot()["services"]
        assert line["key"] == "models" and line["state"] == "loading"
        assert gguf.fetch_for(MODEL, config) is fetch and hub.downloads == 1
    finally:
        hub.go.set()
    _until(lambda: rt.boot.snapshot()["done"])
    assert rt.boot.snapshot()["services"][0]["state"] == "ready" and loads == [MODEL]


async def test_moving_off_a_model_that_failed_clears_its_line(cfg, tmp_path, monkeypatch):
    """The room kept saying "Check the chat model…" about a model she had left."""
    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world import runtime
    from yurios.world.main import Runtime

    def refuse(model, cfg, **kw):
        raise gguf.BadGGUF(tmp_path / FILE, "truncated")

    monkeypatch.setattr(gguf, "resolve_model_file", refuse)
    config = cfg.model_copy(update={"chat_model": MODEL, "utility_model": MODEL,
                                    "gguf_cache_dir": str(tmp_path)})
    rt = Runtime(config, brain=FakeBrain())
    rt.boot = BootBoard()
    states = lambda: {s["key"]: s["state"] for s in rt.boot.snapshot()["services"]}  # noqa: E731
    runtime.fetch_gguf(rt, chat=True, utility=True)
    _until(lambda: states() == {"models": "failed"})
    # `models` is what the room reads as the chat model, so what the utility
    # model still says moves to its own line.
    await rt.retune({"chat_model": "gguf/some/other:Q4_K_M"})
    _until(lambda: states() == {"models": "failed", "models-1": "failed"})
    assert "some/other" in rt.boot.snapshot()["services"][0]["detail"]
    await rt.retune({"chat_model": "ollama/second"})
    assert states() == {"models": "skipped", "models-1": "failed"}
    assert "utility" in rt.boot.snapshot()["services"][1]["label"]
    await rt.retune({"chat_model": "ollama/second", "utility_model": "ollama/second"})
    assert states() == {"models": "skipped", "models-1": "skipped"}


def test_shared_failure_follows_utility_only_after_chat_switches_away(cfg, monkeypatch):
    from yurios.world import runtime

    cfg.chat_model = cfg.utility_model = MODEL
    failed = gguf.Fetch(MODEL, *gguf._fetch_key(MODEL, cfg)[:2])
    failed.move(gguf.FAILED, error="offline")
    gguf._fetches[gguf._fetch_key(MODEL, cfg)] = failed
    rt = SimpleNamespace(cfg=cfg, boot=BootBoard())
    runtime.fetch_gguf(rt, chat=True, utility=True)
    cfg.chat_model = "ollama/working"
    runtime.fetch_gguf(rt, chat=True, utility=True)
    chat, utility = rt.boot.snapshot()["services"]
    assert chat["key"] == "models" and chat["state"] == "skipped"
    assert utility["key"] == "models-1" and utility["state"] == "failed"
    assert "utility" in utility["label"] and len(failed.waiting()) == 1


def test_a_download_nobody_needed_is_loaded_when_someone_does(tmp_path, monkeypatch):
    """A picker's download ends at the file. Whoever comes for it afterwards is
    not told "ready" until it has loaded (SPEC §2.4)."""
    loads = []
    monkeypatch.setattr(gguf, "resolve_model_file", lambda *a, **kw: tmp_path / FILE)
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: loads.append(model))
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    picked = gguf.ensure_downloaded(MODEL, cfg, warm=False)
    _until(lambda: picked.state == gguf.READY)
    assert picked.cold and loads == []
    seen = []
    warm = gguf.ensure_downloaded(MODEL, cfg, listener=lambda f: seen.append((f.state, len(loads))))
    _until(lambda: warm.state == gguf.READY)
    assert warm is not picked and loads == [MODEL]
    assert (gguf.READY, 0) not in seen and seen[-1] == (gguf.READY, 1)
    assert gguf.ensure_downloaded(MODEL, cfg) is warm           # once is enough


@pytest.mark.parametrize("failure", [False, True])
def test_an_obsolete_fetch_settles_even_when_the_next_update_is_the_last(tmp_path, monkeypatch, failure):
    from yurios.world import runtime
    from yurios.world.config import Config as WorldConfig

    cfg = WorldConfig(_env_file=None, gguf_cache_dir=str(tmp_path), chat_model=MODEL)
    rt = SimpleNamespace(cfg=cfg, boot=BootBoard())
    loads = []

    def transfer(model, cfg, *, on_download):
        rt.cfg.chat_model = "NONE"
        if failure:
            raise OSError("old transfer failed")
        return tmp_path / FILE

    monkeypatch.setattr(gguf, "resolve_model_file", transfer)
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: loads.append(model))
    runtime.fetch_gguf(rt, chat=True, utility=False)
    fetch = gguf.fetch_for(MODEL, cfg)
    _until(lambda: not fetch.active)
    _until(lambda: rt.boot.snapshot()["done"])
    assert rt.boot.snapshot()["services"][0]["state"] == "skipped"
    assert not loads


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


def test_a_refused_file_says_why_and_is_not_offered_again(tmp_path, monkeypatch):
    """The file is in the cache by then, so a retry would find it and refuse it
    again. Shown as a stopped download it read as a broken connection."""
    hub = Hub(tmp_path, monkeypatch)
    hub.go.set()

    def refuse(path):
        raise gguf.BadGGUF(path, "its chat template contains a shell command")

    monkeypatch.setattr(gguf, "_validate_gguf_file", refuse)
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    fetch = gguf.ensure_downloaded(MODEL, cfg, warm=False)
    _until(lambda: fetch.state == gguf.FAILED)
    snap = fetch.snapshot()
    assert snap["refused"] and not snap["retryable"] and snap["retry_after"] == 0
    assert snap["error"] == "its chat template contains a shell command"   # no cache path
    fetch.finished -= 10 * gguf._RETRY_SECONDS
    assert gguf.ensure_downloaded(MODEL, cfg) is fetch and hub.downloads == 1


def test_progress_ignores_a_partial_another_attempt_left(tmp_path, monkeypatch):
    """Progress never goes back, so an old partial's size stuck: 21 of 24 MB
    shown with nothing written."""
    blobs = tmp_path / "models--Yuri-OS--YuriCore-9B-GGUF" / "blobs"
    blobs.mkdir(parents=True)
    (blobs / "old.incomplete").write_bytes(b"\0" * (SIZE - 1))
    hub = Hub(tmp_path, monkeypatch)
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: None)
    fetch = gguf.ensure_downloaded(MODEL, Config(_env_file=None, gguf_cache_dir=str(tmp_path)))
    assert hub.half.wait(5)
    _until(lambda: fetch.done_bytes)
    assert fetch.done_bytes == SIZE // 2
    hub.go.set()
    _until(lambda: fetch.state == gguf.READY)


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


def _controlled_hub(monkeypatch, transfer):
    """Keep the installed Hub's real locks, temporary file and cache layout.
    Only the network side of the transfer is simulated."""
    from huggingface_hub import HfApi, file_download

    monkeypatch.setattr(HfApi, "list_repo_files", lambda *a, **kw: [FILE])
    monkeypatch.setattr(HfApi, "get_paths_info", lambda *a, **kw: [SimpleNamespace(size=SIZE)])
    monkeypatch.setattr(file_download, "_get_metadata_or_catch_error", lambda **kw: (
        "https://example.invalid/model", "a" * 64, "b" * 40, SIZE, None, None))
    monkeypatch.setattr(file_download, "http_get", transfer)


def _interrupt_setup():
    """Run in a disposable process. Exit inside the transfer to skip cleanup."""
    import os
    from pathlib import Path

    from fastapi import FastAPI
    from starlette.testclient import TestClient

    from yurios.security import install_owner_security
    from yurios.world.routes import onboarding
    from yurios.world.config import Config as WorldConfig

    def interrupt(url, output, **kw):
        output.write(b"x" * (SIZE // 2))
        output.flush()
        os._exit(57)

    with pytest.MonkeyPatch.context() as patch:
        _controlled_hub(patch, interrupt)
        cfg = WorldConfig(_env_file=Path(".env"))
        app = FastAPI()
        install_owner_security(app, cfg)
        app.state.rt = SimpleNamespace(cfg=cfg, model_configured=False)
        app.include_router(onboarding.router)
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
            response = client.post("/api/onboarding", json={"model": MODEL})
            assert response.status_code == 200, response.text
            _until(lambda: gguf.fetches()[0].state == gguf.FAILED)
            raise AssertionError(gguf.fetches()[0].line())


def test_killed_first_run_reopens_offline_then_retries_once_from_the_saved_choice(
        tmp_path, monkeypatch):
    import os
    from pathlib import Path
    import subprocess

    from yurios.world import runtime
    from yurios.world.config import Config as WorldConfig

    root = tmp_path / "유리 home"
    root.mkdir()
    env = root / ".env"
    env.write_text("CHAT_MODEL=NONE\nUTILITY_MODEL=NONE\nGGUF_CACHE_DIR=./models\n"
                   "OPENROUTER_API_KEY=scratch-only\n")
    chat = root / "conversation.jsonl"
    chat.write_text("previous conversation\n")
    child_env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
    child_env.update(HOME=str(root), USERPROFILE=str(root), YURIOS_ROOT=str(root),
                     HF_HUB_OFFLINE="1", PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    child = subprocess.run([sys.executable, "-c",
                            "from tests.test_gguf_fetch import _interrupt_setup; _interrupt_setup()"],
                           cwd=root, env=child_env, timeout=40, capture_output=True, text=True)
    assert child.returncode == 57, child.stderr
    partial, = (root / "models").rglob("*.incomplete")
    assert partial.stat().st_size == SIZE // 2
    saved = env.read_bytes()
    assert b"OPENROUTER_API_KEY=scratch-only" in saved

    # A fresh process, with only the installation files in common.
    monkeypatch.chdir(root)
    config = WorldConfig(_env_file=env)
    assert config.chat_model == config.utility_model == MODEL
    loads, attempts = [], []

    def transfer(url, output, **kw):
        attempts.append(output.tell())
        if len(attempts) == 1:
            raise OSError("offline")
        output.write(b"GGUF" + b"\0" * (SIZE - 4))

    _controlled_hub(monkeypatch, transfer)
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: loads.append(model))
    monkeypatch.setattr(gguf, "_validate_gguf_file", lambda path: None)
    rt = SimpleNamespace(cfg=config, boot=BootBoard())
    runtime.fetch_gguf(rt, chat=True, utility=True)
    _until(lambda: rt.boot.snapshot()["services"][0]["state"] == "failed")
    first = gguf.fetch_for(MODEL, config)
    assert first.error == "offline" and first.snapshot()["retryable"]
    assert not partial.exists() and not loads
    first.finished -= gguf._RETRY_SECONDS
    again = gguf.ensure_downloaded(MODEL, config, warm=False)
    _until(lambda: again.state == gguf.READY)
    _until(lambda: rt.boot.snapshot()["services"][0]["state"] == "ready")
    assert loads == [MODEL]
    assert gguf.downloaded(MODEL, config)
    assert gguf.resolve_model_file(MODEL, config).stat().st_size == SIZE
    assert attempts == [0, 0]
    assert not list((root / "models").rglob("*.incomplete"))
    assert env.read_bytes() == saved and chat.read_text() == "previous conversation\n"


@pytest.mark.parametrize("change", ["stopped", "switched", "during_retry"])
def test_retry_does_not_load_a_model_after_the_last_user_leaves(tmp_path, monkeypatch, change):
    from yurios.world import runtime
    from yurios.world.config import Config as WorldConfig

    cfg = WorldConfig(_env_file=None, gguf_cache_dir=str(tmp_path), chat_model=MODEL)
    rt = SimpleNamespace(cfg=cfg, boot=BootBoard(), stopping=threading.Event())
    attempts, loads = [], []

    def transfer(model, cfg, *, on_download):
        attempts.append(model)
        if len(attempts) == 1:
            raise OSError("Connection lost")
        if change == "during_retry":
            rt.stopping.set()
        return tmp_path / FILE

    monkeypatch.setattr(gguf, "resolve_model_file", transfer)
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: loads.append(model))
    runtime.fetch_gguf(rt, chat=True, utility=False)
    first = gguf.fetch_for(MODEL, cfg)
    _until(lambda: first.state == gguf.FAILED)
    first.finished -= gguf._RETRY_SECONDS
    if change == "stopped":
        rt.stopping.set()
    if change == "switched":
        rt.cfg.chat_model = "NONE"
    second = gguf.ensure_downloaded(MODEL, cfg, warm=False)
    _until(lambda: second.state == gguf.READY)
    assert attempts == [MODEL, MODEL] and not loads
