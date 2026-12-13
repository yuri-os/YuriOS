"""Where her GGUF runs is said where a person looks (SPEC §2.4).

On 14 Dec 2026 a fresh install answered the installer's GPU question and still got
a CPU-only llama.cpp: her 9B took minutes over "hey there!" from system RAM beside an
idle 16 GB card, and "CPU" inside one boot log line was the only place that said so.
These pin the sentence each load records, and the three places it must reach:
the boot line, /api/health + `yurios status`, and the rooms' brain payload.
"""
from __future__ import annotations

import threading

import pytest

from yurios import cli
from yurios.app.providers import gguf, gguf_fit
from yurios.app.providers.gguf_fit import GPU

CARD = GPU("NVIDIA GeForce RTX 5070 Ti", 16 << 30, 14 << 30)


def options(layers: int) -> gguf._Options:
    return gguf._Options(context_length=32768, gpu_layers=layers, threads=0, flash_attn=True)


# ---- the sentence ---------------------------------------------------------------

def test_a_cpu_build_beside_a_card_says_the_card_sits_unused():
    found = gguf.place(options(0), asked="auto", offload=False, card=CARD)
    assert found.device == "cpu" and found.warn
    assert found.detail == ("CPU — this llama.cpp build has no GPU support, "
                            "so the NVIDIA GeForce RTX 5070 Ti sits unused")


def test_under_wsl_the_unused_card_points_at_lm_studio():
    """The installer keeps the CPU build there and recommends LM Studio (SPEC §2.4)."""
    found = gguf.place(options(0), asked="auto", offload=False, card=CARD, wsl=True)
    assert found.warn
    assert found.detail.endswith("sits unused; on Windows, LM Studio runs her on it")


def test_an_amd_gpu_beside_the_cpu_build_points_at_lm_studio():
    """No NVIDIA card to name, but the card is idle all the same (SPEC §2.4)."""
    found = gguf.place(options(0), asked="auto", offload=False, card=None, amd=True)
    assert found.warn
    assert found.detail == ("CPU — this llama.cpp build has no GPU support, so the AMD GPU "
                            "sits unused; LM Studio runs her on it")


@pytest.mark.parametrize("layers, asked, offload, card, device, warn, says", [
    (-1, "auto", True, CARD, "gpu", False, "GPU (NVIDIA GeForce RTX 5070 Ti)"),
    (20, "auto", True, CARD, "split", False, "20 layers on the NVIDIA GeForce RTX 5070 Ti"),
    (0, "auto", False, None, "cpu", False, "CPU"),                # no card: nothing is idle
    (0, 0, True, CARD, "cpu", False, "GGUF_N_GPU_LAYERS=0"),      # she was told to
    (0, "auto", True, CARD, "cpu", True, "had no room for her"),  # auto, or a step-down
    (0, -1, True, None, "cpu", True, "fell back to the CPU"),
])
def test_every_landing_is_named(layers, asked, offload, card, device, warn, says):
    found = gguf.place(options(layers), asked=asked, offload=offload, card=card)
    assert (found.device, found.warn) == (device, warn)
    assert says in found.detail


# ---- recorded by the load, outside its lock -------------------------------------

@pytest.fixture
def stub_load(monkeypatch, tmp_path):
    path = tmp_path / "brain.gguf"
    path.write_bytes(b"GGUF" + b"\0" * 4096)

    class _Stub:
        def __init__(self, *_a, gpu_layers, **_kw):
            self.options = options(gpu_layers)
            self.context_length = 32768
            self.lock = threading.Lock()
            self.closed = False

    monkeypatch.setattr(gguf, "_LoadedModel", _Stub)
    monkeypatch.setattr(gguf, "resolve_model_file", lambda model, cfg: path)
    monkeypatch.setattr(gguf, "_probe_model", lambda p, requested: requested)
    for name in ("_models", "_registry", "_probed", "_placements"):
        monkeypatch.setattr(gguf, name, {})
    monkeypatch.setattr(gguf, "_parked", False, raising=False)
    gguf._load_gate.set()


def test_a_load_records_where_it_landed(cfg, stub_load, monkeypatch):
    held = []                              # a card, and (conftest) a CPU llama.cpp

    def card_while_locked():
        held.append(gguf._models_lock.locked())
        return CARD

    monkeypatch.setattr(gguf_fit, "gpu", card_while_locked)
    gguf.get_model("gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0", cfg)

    found = gguf.placement("gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0")
    assert found is not None and found.device == "cpu" and found.warn
    assert "sits unused" in found.detail
    assert held == [False]                 # nvidia-smi is never asked under the lock
    assert gguf.device_of("gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0") == found.to_dict()
    assert gguf.device_of("lm_studio/some-model") is None     # a server places its own


def test_the_boot_line_says_it_once_she_is_ready(monkeypatch):
    model = "gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0"
    monkeypatch.setattr(gguf, "_placements", {
        model: gguf.place(options(0), asked="auto", offload=False, card=CARD)})
    fetch = gguf.Fetch(model, "Yuri-OS/YuriCore-9B-GGUF", "Q8_0")
    fetch.move(gguf.READY)
    assert fetch.line() == ("Yuri-OS/YuriCore-9B-GGUF:Q8_0 ready · CPU — this llama.cpp "
                            "build has no GPU support, so the NVIDIA GeForce RTX 5070 Ti "
                            "sits unused")


# ---- status ---------------------------------------------------------------------

def test_status_has_a_runs_on_row_and_marks_the_slow_case():
    device = gguf.place(options(0), asked="auto", offload=False, card=CARD).to_dict()
    rows = cli._runtime_rows({"model": "gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0",
                              "model_device": device}, indent="  ")
    assert rows[1] == ("  Runs on    CPU — this llama.cpp build has no GPU support, so the "
                       "NVIDIA GeForce RTX 5070 Ti sits unused  ← slow")
    gpu = gguf.place(options(-1), asked="auto", offload=True, card=CARD).to_dict()
    rows = cli._runtime_rows({"model": "m", "model_device": gpu}, indent="  ")
    assert rows[1] == "  Runs on    GPU (NVIDIA GeForce RTX 5070 Ti)"
    rows = cli._runtime_rows({"model": "lm_studio/m", "model_device": None}, indent="  ")
    assert not any("Runs on" in row for row in rows)


# ---- the rooms and the health route ---------------------------------------------

YURICORE = "gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0"


@pytest.fixture
def on_cpu(monkeypatch):
    found = gguf.place(options(0), asked="auto", offload=False, card=CARD)
    monkeypatch.setattr(gguf, "_placements", {YURICORE: found})
    return found


def test_health_names_where_her_model_runs(cfg, on_cpu):
    from fastapi.testclient import TestClient

    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world.main import create_app
    app = create_app(cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False}),
                     brain=FakeBrain())
    with TestClient(app) as client:
        before = client.get("/api/health").json()["model_device"]
        client.app.state.rt.cfg.chat_model = YURICORE      # live, as a rewire leaves it
        after = client.get("/api/health").json()["model_device"]
    assert before is None                                   # not a gguf/ route
    assert after == on_cpu.to_dict()


def test_the_rooms_hear_it_in_the_brain_payload(tmp_path, monkeypatch, on_cpu):
    from fastapi.testclient import TestClient

    from tests.test_host import fake_character_app, record
    from yurios.characters import CharacterRegistry
    from yurios.world.config import Config
    from yurios.world.host import create_host_app
    registry = CharacterRegistry(tmp_path)
    her = record(tmp_path, "yuri")
    her.models.chat = YURICORE
    registry.add(her)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    base = Config(data_dir=tmp_path, _env_file=None, chat_model="lm_studio/house")
    with TestClient(create_host_app(base, registry)) as client:
        panel = client.get("/api/characters/yuri/brain").json()
    assert panel["effective"]["chat_device"] == on_cpu.to_dict()


def test_the_rooms_are_told_again_when_her_load_finishes(cfg, monkeypatch, on_cpu):
    """Where she landed is known only once she has loaded — after the rooms that
    were open at boot read a payload with no device in it."""
    from types import SimpleNamespace

    from yurios.world import runtime as runtime_mod

    published, board = [], []
    rt = SimpleNamespace(
        cfg=cfg.model_copy(update={"chat_model": YURICORE, "utility_model": YURICORE}),
        boot=SimpleNamespace(declare=lambda *a, **k: None, progress=lambda *a: None,
                             done=lambda key, **k: board.append(k.get("detail"))),
        _publish_brain=lambda: published.append(gguf.device_of(YURICORE)))

    def ensure_downloaded(model, cfg, listener=None):
        fetch = gguf.Fetch(model, "Yuri-OS/YuriCore-9B-GGUF", "Q8_0")
        fetch.state = gguf.READY
        listener(fetch)

    monkeypatch.setattr(gguf, "ensure_downloaded", ensure_downloaded)
    runtime_mod.fetch_gguf(rt, chat=True, utility=True)

    assert published == [on_cpu.to_dict()]
    assert board and "sits unused" in board[0]


# --- the warm-up (SPEC §2.4): a GPU backend builds its kernels on first use -----

class _Warming:
    def __init__(self, fail: bool = False):
        self.calls: list[tuple[str, int]] = []
        self.fail = fail

    def tokenize(self, text: bytes) -> list[int]:
        return list(range(len(text.split())))

    def eval(self, tokens: list[int]) -> None:
        if self.fail:
            raise RuntimeError("vk::DeviceLostError")
        self.calls.append(("eval", len(tokens)))

    def reset(self) -> None:
        self.calls.append(("reset", 0))


def _loaded(monkeypatch, tmp_path, llama, gpu_layers):
    monkeypatch.setattr(gguf, "_load_llama", lambda _p, _o: llama)
    return gguf._LoadedModel(tmp_path / "m.gguf", context_length=32768,
                             gpu_layers=gpu_layers, threads=4, flash_attn=True)


def test_a_gpu_load_runs_its_kernels_once_and_forgets_them(monkeypatch, tmp_path):
    """One batch past the micro-batch, a few single-token steps, then reset:
    the shader compile lands in her boot, and nothing of it in a prompt."""
    llama = _Warming()
    _loaded(monkeypatch, tmp_path, llama, gpu_layers=-1)

    assert llama.calls[0] == ("eval", gguf._WARM_PROMPT_TOKENS)
    assert gguf._WARM_PROMPT_TOKENS > 512
    assert llama.calls[1:-1] == [("eval", 1)] * gguf._WARM_STEPS
    assert llama.calls[-1] == ("reset", 0)


def test_a_cpu_load_is_not_warmed(monkeypatch, tmp_path):
    """Nothing to build on the CPU, and 600 tokens there cost real time."""
    llama = _Warming()
    _loaded(monkeypatch, tmp_path, llama, gpu_layers=0)

    assert llama.calls == []


def test_a_failed_warm_up_still_loads_her(monkeypatch, tmp_path, caplog):
    llama = _Warming(fail=True)
    loaded = _loaded(monkeypatch, tmp_path, llama, gpu_layers=-1)

    assert loaded.llama is llama
    assert llama.calls == [("reset", 0)]
    assert "warm-up failed" in caplog.text
