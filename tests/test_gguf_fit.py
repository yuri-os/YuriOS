"""How much of a GGUF goes on the GPU, and which YuriCore to recommend (SPEC §2.4, §11.3.4).

The table these replace (16 GB → 20 layers, written for a 14B) put 13 of
YuriCore's 32 layers on the CPU of a 16 GB card it fits on whole. The fit now
reads the file: its header says what the context cache, the recurrent state and
the compute buffer cost; its tensor table says what stays in host memory. The
files here are real GGUF v3 headers, written byte for byte, in YuriCore's shape
(qwen35, from its published header, 1 Dec 2026) and a dense model's.

Measured on an RTX 5070 Ti, YuriCore Q4_K_M at 32k, fully offloaded (llama.cpp's
own buffer lines): KV 1024.00 MiB, recurrent state 50.25 MiB, compute 549 MiB,
CPU-mapped embeddings 545.62 MiB; 6747 MiB of card memory in all.
"""
from __future__ import annotations

import logging
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from yurios import models
from yurios.app.config import Config
from yurios.app.providers import gguf, gguf_audit, gguf_fit
from yurios.app.providers.gguf_fit import GPU

# the real function, before conftest's `no_gpu_here` replaces it for each test
REAL_GPU = gguf_fit.gpu

MIB, GIB = 1 << 20, 1 << 30
U32, F32_T, BOOL, STRING, ARRAY = 4, 6, 7, 8, 9
F32, Q4_K, Q8_0 = 0, 12, 8
SIZES = {F32: (1, 4), Q4_K: (256, 144), Q8_0: (32, 34)}

# YuriCore's header, as published: 33 blocks, the last a next-token-prediction
# head; full attention every fourth layer, Gated-DeltaNet between.
YURICORE_RECURRENT = [(i + 1) % 4 != 0 for i in range(32)] + [False]


def _str(text: str) -> bytes:
    raw = text.encode()
    return struct.pack("<Q", len(raw)) + raw


def _kv(key: str, kind: int, value) -> bytes:
    out = _str(key) + struct.pack("<I", kind)
    if kind == STRING:
        return out + _str(value)
    if kind == ARRAY:
        inner, items = value
        out += struct.pack("<IQ", inner, len(items))
        if inner == STRING:
            return out + b"".join(_str(v) for v in items)
        fmt = {U32: "<I", BOOL: "<?"}[inner]
        return out + b"".join(struct.pack(fmt, v) for v in items)
    return out + struct.pack({U32: "<I", F32_T: "<f", BOOL: "<?"}[kind], value)


def _write(path: Path, metadata: list[bytes], tensors: list[tuple[str, tuple, int]]) -> Path:
    infos, offset = b"", 0
    for name, dims, kind in tensors:
        elements = 1
        for d in dims:
            elements *= d
        per_block, block_bytes = SIZES[kind]
        nbytes = elements // per_block * block_bytes
        infos += (_str(name) + struct.pack("<I", len(dims))
                  + b"".join(struct.pack("<Q", d) for d in dims)
                  + struct.pack("<IQ", kind, offset))
        offset += -(-nbytes // 32) * 32
    head = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(metadata)) + b"".join(metadata) + infos
    path.write_bytes(head + b"\0" * (-len(head) % 32) + b"\0" * offset)
    return path


VOCAB = 1024


def _yuricore_like(path: Path, embed_type: int = Q4_K) -> Path:
    q = "qwen35"
    return _write(path, [
        _kv("general.architecture", STRING, q),
        _kv(f"{q}.block_count", U32, 33),
        _kv(f"{q}.nextn_predict_layers", U32, 1),
        _kv(f"{q}.embedding_length", U32, 4096),
        _kv(f"{q}.attention.head_count", U32, 16),
        _kv(f"{q}.attention.head_count_kv", U32, 4),
        _kv(f"{q}.attention.key_length", U32, 256),
        _kv(f"{q}.attention.value_length", U32, 256),
        _kv(f"{q}.attention.recurrent_layers", ARRAY, (BOOL, YURICORE_RECURRENT)),
        _kv(f"{q}.full_attention_interval", U32, 4),
        _kv(f"{q}.ssm.conv_kernel", U32, 4),
        _kv(f"{q}.ssm.state_size", U32, 128),
        _kv(f"{q}.ssm.group_count", U32, 16),
        _kv(f"{q}.ssm.inner_size", U32, 4096),
        _kv("tokenizer.ggml.tokens", ARRAY, (STRING, [f"t{i}" for i in range(VOCAB)])),
    ], [("token_embd.weight", (4096, VOCAB), embed_type),
        ("output.weight", (4096, VOCAB), Q8_0),
        ("output_norm.weight", (4096,), F32)])


def _dense(path: Path, *, tied: bool) -> Path:
    """A llama-style model: every layer attends, head size from the width,
    a per-layer KV-head array, and (tied) no separate output projection."""
    tensors = [("token_embd.weight", (512, VOCAB), Q4_K)]
    if not tied:
        tensors.append(("output.weight", (512, VOCAB), Q4_K))
    return _write(path, [
        _kv("general.architecture", STRING, "llama"),
        _kv("llama.block_count", U32, 4),
        _kv("llama.embedding_length", U32, 512),
        _kv("llama.attention.head_count", U32, 8),
        _kv("llama.attention.head_count_kv", ARRAY, (U32, [2, 2, 4, 4])),
        _kv("tokenizer.ggml.tokens", ARRAY, (STRING, [f"t{i}" for i in range(VOCAB)])),
    ], tensors)


# ---- the header ----------------------------------------------------------------

def test_yuricores_header_gives_llama_cpps_own_numbers(tmp_path):
    shape = gguf_audit.read_shape(_yuricore_like(tmp_path / "y.gguf"))

    assert shape is not None
    assert shape.layers == 32                       # the MTP head carries no cache
    # 8 attending layers × 4 KV heads × (256 + 256) × f16 = 32 KiB per token,
    # so 32k tokens is llama.cpp's "KV buffer size = 1024.00 MiB"
    assert shape.kv_bytes(32768) == 1024 * MIB
    assert shape.state_bytes == 52_690_944          # "RS buffer size = 50.25 MiB"
    assert shape.vocab == VOCAB
    assert shape.host_bytes == 4096 * VOCAB // 256 * 144   # the Q4_K token embeddings


def test_the_host_resident_embeddings_follow_the_files_own_quant(tmp_path):
    shape = gguf_audit.read_shape(_yuricore_like(tmp_path / "y8.gguf", embed_type=Q8_0))
    assert shape is not None and shape.host_bytes == 4096 * VOCAB // 32 * 34


def test_the_published_yuricore_constants_are_what_the_header_says(tmp_path):
    """models.yuricore_shape is what the recommendation uses with no file on
    disk; it must agree with the header it was copied from."""
    read = gguf_audit.read_shape(_yuricore_like(tmp_path / "y.gguf"))
    kept = models.yuricore_shape("Q4_K_M")
    assert read is not None
    assert (read.layers, read.kv_bytes_per_token, read.state_bytes) == (
        kept.layers, kept.kv_bytes_per_token, kept.state_bytes)
    # the published files' embeddings, as their headers state them (1 Dec 2026)
    assert kept.host_bytes == 248_320 * 4096 // 256 * 144
    assert models.yuricore_shape("Q8_0").host_bytes == 248_320 * 4096 // 32 * 34


def test_a_dense_model_attends_in_every_layer_with_per_layer_heads(tmp_path):
    shape = gguf_audit.read_shape(_dense(tmp_path / "d.gguf", tied=False))
    assert shape is not None
    # head size 512 / 8 = 64; K and V per head 128 values × f16; heads 2,2,4,4
    assert shape.kv_bytes_per_token == (2 + 2 + 4 + 4) * 128 * 2
    assert shape.state_bytes == 0
    assert shape.host_bytes == 512 * VOCAB // 256 * 144


def test_tied_embeddings_go_on_the_card_so_nothing_is_subtracted(tmp_path):
    shape = gguf_audit.read_shape(_dense(tmp_path / "t.gguf", tied=True))
    assert shape is not None and shape.host_bytes == 0


def test_a_file_that_is_not_a_gguf_has_no_shape(tmp_path):
    (tmp_path / "x.gguf").write_bytes(b"not a model")
    assert gguf_audit.read_shape(tmp_path / "x.gguf") is None


# ---- the fit -------------------------------------------------------------------

Q4 = 5_831_992_864
Q8 = 9_786_058_272


def test_the_estimate_errs_high_and_stays_close_to_the_measurement():
    need = gguf_fit.need(models.yuricore_shape("Q4_K_M"), Q4, 32768)
    assert 6747 * MIB <= need <= 6747 * MIB * 1.05


@pytest.mark.parametrize("free_gib, expected", [
    (16, -1), (8, -1),           # all of it: 6.86 GiB plus 256 MiB headroom
    # A layer is (file − host embeddings + 1 GiB cache + 50 MiB state) / 32
    # = 190.3 MiB; 6 GiB less headroom, 613 MiB compute and 320 MiB CUDA
    # context leaves 4955 MiB → 26 layers; 4 GiB leaves 2907 MiB → 15.
    (7, 31), (6, 26), (4, 15),
    (1, 0), (0.5, 0),            # not even the compute buffer
])
def test_whole_layers_fit_in_the_free_memory(free_gib, expected):
    shape = models.yuricore_shape("Q4_K_M")
    assert gguf_fit.fit_layers(shape, Q4, 32768, int(free_gib * GIB)) == expected


def test_more_free_memory_never_means_fewer_layers():
    shape = models.yuricore_shape("Q8_0")
    answers = [gguf_fit.fit_layers(shape, Q8, 32768, n * 256 * MIB) for n in range(0, 64)]
    as_layers = [shape.layers if a == -1 else a for a in answers]
    assert as_layers == sorted(as_layers)
    assert answers[0] == 0 and answers[-1] == -1
    assert all(a == -1 or 0 <= a < shape.layers for a in answers)


def test_auto_asks_the_card_and_says_what_it_found(caplog):
    shape = models.yuricore_shape("Q4_K_M")
    card = GPU("RTX 5070 Ti", 16303 * MIB, 10297 * MIB)
    with caplog.at_level(logging.INFO, logger=gguf_fit.__name__):
        layers = gguf_fit.auto_layers(shape, Q4, 32768, offload=True, card=card)
    assert layers == -1
    assert "10.1 GiB free of 15.9 GiB on RTX 5070 Ti" in caplog.text
    assert "every layer on the GPU" in caplog.text


def test_auto_without_offload_is_the_cpu_and_without_a_card_is_everything():
    shape = models.yuricore_shape("Q4_K_M")
    assert gguf_fit.auto_layers(shape, Q4, 32768, offload=False) == 0
    # a Metal Mac: offload, but no nvidia-smi — ask for all, the preflight steps down
    assert gguf_fit.auto_layers(shape, Q4, 32768, offload=True, card=None) == -1
    assert gguf_fit.auto_layers(None, Q4, 32768, offload=True,
                                card=GPU("x", 16 * GIB, 16 * GIB)) == -1


def test_the_card_is_read_from_nvidia_smi(monkeypatch):
    seen = {}

    def run(cmd, **kwargs):
        seen["cmd"] = cmd
        return SimpleNamespace(stdout="NVIDIA GeForce RTX 5070 Ti, 16303, 10297\n")

    monkeypatch.setattr(gguf_fit.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(gguf_fit.subprocess, "run", run)
    assert REAL_GPU() == GPU("NVIDIA GeForce RTX 5070 Ti", 16303 * MIB, 10297 * MIB)
    assert "--query-gpu=name,memory.total,memory.free" in seen["cmd"]


def test_no_nvidia_smi_and_no_cuda_torch_is_no_card(monkeypatch):
    def broken(*a, **k):
        raise subprocess.CalledProcessError(9, "nvidia-smi")

    monkeypatch.setattr(gguf_fit.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(gguf_fit.subprocess, "run", broken)
    monkeypatch.setitem(sys.modules, "torch",
                        SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)))
    assert REAL_GPU() is None


# ---- GGUF_N_GPU_LAYERS ---------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("auto", "auto"), ("", "auto"), ("AUTO", "auto"), ("20", 20), ("-1", -1), ("0", 0), (12, 12),
])
def test_gpu_layers_is_a_number_or_auto(value, expected):
    assert gguf._gpu_layers(Config(_env_file=None, gguf_n_gpu_layers=value)) == expected


def test_a_typo_is_auto_and_said_not_the_cpu(caplog):
    with caplog.at_level(logging.WARNING, logger=gguf.__name__):
        assert gguf._gpu_layers(Config(_env_file=None, gguf_n_gpu_layers="al")) == "auto"
    assert "not a number or `auto`" in caplog.text


def test_auto_is_the_default_and_is_sized_for_the_file_at_its_preflight(tmp_path, monkeypatch):
    path = _yuricore_like(tmp_path / "y.gguf")
    monkeypatch.setattr(gguf_fit, "gpu", lambda: GPU("card", 16 * GIB, int(0.3 * GIB) + 0))
    monkeypatch.setattr(gguf, "_gpu_offload", lambda: True)
    cfg = Config(_env_file=None, gguf_context_length=32768)
    assert cfg.gguf_n_gpu_layers == "auto"

    key = gguf._key_for(path, cfg)
    assert key[2] == "auto"                 # the record is kept for `auto`, not a guess
    requested = gguf._requested(path, key)
    assert requested.gpu_layers == 0        # 0.3 GiB free holds no layer of it
    monkeypatch.setattr(gguf_fit, "gpu", lambda: GPU("card", 16 * GIB, 15 * GIB))
    assert gguf._requested(path, key).gpu_layers == -1


def test_a_pinned_number_is_never_second_guessed(tmp_path, monkeypatch):
    path = _yuricore_like(tmp_path / "y.gguf")
    asked = []
    monkeypatch.setattr(gguf_fit, "gpu", lambda: asked.append(1))
    cfg = Config(_env_file=None, gguf_n_gpu_layers="20")
    assert gguf._requested(path, gguf._key_for(path, cfg)).gpu_layers == 20
    assert not asked


# ---- which YuriCore ------------------------------------------------------------

@pytest.mark.parametrize("card, first, why", [
    (GPU("RTX 5070 Ti", 16303 * MIB, 0), "Q8_0", "Fits in the memory of your RTX 5070 Ti (16 GB)"),
    (GPU("RTX 3060", 12288 * MIB, 0), "Q8_0", "Fits in the memory of your RTX 3060 (12 GB)"),
    (GPU("RTX 4060", 8188 * MIB, 0), "Q4_K_M", "Fits in the memory of your RTX 4060 (8 GB)"),
    (GPU("GTX 1650", 4096 * MIB, 0), "Q4_K_M",
     "Best fit for your GTX 1650 (4 GB). Your processor will help"),
    (None, "Q4_K_M", "No NVIDIA graphics card detected"),
])
def test_the_recommended_quant_is_the_one_the_card_holds(card, first, why):
    choices = models.yuricore_choices(card, apple=False)
    assert [c["quant"] for c in choices][0] == first
    assert [c["recommended"] for c in choices] == [True, False]
    assert choices[0]["hardware"].startswith(why)
    assert {c["id"] for c in choices} == {"gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0",
                                          "gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M"}


def test_q8_is_recommended_only_with_a_gib_to_spare_for_the_house():
    need = gguf_fit.need(models.yuricore_shape("Q8_0"), Q8, 32768)
    just = GPU("card", need + GIB, 0)
    short = GPU("card", need + GIB - 1, 0)
    assert models.yuricore_choices(just)[0]["quant"] == "Q8_0"
    assert models.yuricore_choices(short)[0]["quant"] == "Q4_K_M"


def test_a_choice_says_what_it_downloads_and_needs():
    q8 = next(c for c in models.yuricore_choices(None) if c["quant"] == "Q8_0")
    assert q8["size"] == "9.8 GB"
    assert q8["needs"] == "10.1 GiB of GPU memory at 32k context"
    assert q8["label"] == "YuriCore 9B · Q8_0"


def test_the_installer_names_both_quants_recommended_first():
    text = models.describe_yuricore(GPU("RTX 4060", 8188 * MIB, 0))
    lines = [line for line in text.splitlines() if "YuriCore 9B ·" in line]
    assert "Q4_K_M" in lines[0] and "recommended — Fits in the memory of your RTX 4060" in lines[0]
    assert "Q8_0" in lines[1] and "recommended" not in lines[1]
    assert "huggingface.co/Yuri-OS/YuriCore-9B" in text


def test_on_windows_the_installer_recommends_lm_studio_with_yuricore_in_it():
    """WSL runs a gguf/ model on the processor; LM Studio on Windows has the card."""
    text = models.describe_yuricore(GPU("RTX 4060", 8188 * MIB, 0), lm_studio="windows")
    assert text.startswith("On Windows, LM Studio is the best way to run her model")
    assert "Yuri-OS/YuriCore-9B-GGUF" in text
    lines = [line for line in text.splitlines() if "YuriCore 9B ·" in line]
    assert "Q4_K_M" in lines[0] and "recommended" in lines[0]
    assert "one click on that first page" not in text


def test_with_an_amd_gpu_the_installer_recommends_lm_studio_and_says_what_each_quant_needs():
    """Nothing measures an AMD card, so no CPU-sized guess: each quant's need."""
    text = models.describe_yuricore(None, lm_studio="amd")
    assert text.startswith("With an AMD GPU, LM Studio is the best way to run her model")
    lines = [line for line in text.splitlines() if "YuriCore 9B ·" in line]
    assert "Q8_0" in lines[0] and "needs 10.1 GiB of GPU memory" in lines[0]
    assert "Q4_K_M" in lines[1]
    assert "No NVIDIA graphics card detected" not in text


def _drm(tmp_path, *vendors: str):
    for i, vendor in enumerate(vendors):
        device = tmp_path / f"card{i}" / "device"
        device.mkdir(parents=True)
        (device / "vendor").write_text(vendor + "\n")
    return tmp_path


def test_an_amd_gpu_is_found_by_its_pci_vendor(tmp_path):
    from yurios.app.providers import gguf_fit
    assert gguf_fit.amd_gpu(_drm(tmp_path / "a", "0x1002"))              # Radeon / Strix Halo
    assert gguf_fit.amd_gpu(_drm(tmp_path / "b", "0x10de", "0x1002"))    # beside an NVIDIA
    assert not gguf_fit.amd_gpu(_drm(tmp_path / "c", "0x8086"))          # Intel graphics
    assert not gguf_fit.amd_gpu(tmp_path / "none")                       # no sysfs at all


def test_on_an_apple_silicon_mac_yuricore_runs_on_its_gpu_and_the_smaller_file_leaves_room():
    """Metal has no NVIDIA card to measure, and shares the Mac's memory: Q4_K_M,
    said as the GPU it runs on, never as a GPU missing (SPEC §45.10)."""
    choices = models.yuricore_choices(None, apple=True)
    assert choices[0]["quant"] == "Q4_K_M" and choices[0]["recommended"]
    assert all("NVIDIA" not in c["hardware"] for c in choices)
    assert "Mac's GPU" in choices[0]["hardware"]


def test_an_older_windows_driver_keeps_nvidia_smi_off_the_path(tmp_path, monkeypatch):
    """A 2017 driver answers from a folder of its own; her setup page said there
    was no NVIDIA card in a machine that had one."""
    tool = tmp_path / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe"
    tool.parent.mkdir(parents=True)
    tool.write_bytes(b"")
    monkeypatch.setattr(gguf_fit.shutil, "which", lambda name: None)
    monkeypatch.delenv("ProgramW6432", raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setattr(gguf_fit.sys, "platform", "linux")
    assert gguf_fit.nvidia_smi() is None
    monkeypatch.setattr(gguf_fit.sys, "platform", "win32")
    assert gguf_fit.nvidia_smi() == str(tool)


def test_a_card_she_cannot_run_on_is_promised_nothing():
    """The setup page reads this before a model is chosen (SPEC §11.3.4)."""
    from yurios.models import yuricore_choices

    card = GPU("NVIDIA GeForce RTX 3090", 24 * 1024 * MIB, 23 * 1024 * MIB)
    assert yuricore_choices(card, apple=False)[0]["quant"] == "Q8_0"
    first, second = yuricore_choices(card, apple=False, trouble="it found no GPU through Vulkan")
    assert first["quant"] == "Q4_K_M" and first["recommended"] and not second["recommended"]
    for choice in (first, second):
        assert "can't use your NVIDIA GeForce RTX 3090 yet" in choice["hardware"]
        assert "driver" in choice["hardware"] and "processor" in choice["hardware"]
