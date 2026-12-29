"""How much of a GGUF goes on the GPU, worked out from the file (SPEC §2.4).

`GGUF_N_GPU_LAYERS=auto` — the default — is answered here, at load time, from
three real numbers rather than a table of card sizes: the file's size, what its
header says the context cache and recurrent state cost (`gguf_audit.Shape`),
and how much of the card is free right now (so her embedder, a voice, or
another program already on it is counted). The answer is a starting point the
preflight proves in a sacrificial process before the daemon loads it, and steps
down from if it is wrong.

The table it replaced (16 GB → 20 layers, written for a 14B) ran a 5.8 GB
YuriCore with 13 of its 32 layers on the CPU of a 16 GB card. Measured there,
Q4_K_M at 32k, fully offloaded: weights 4862 MiB on the card (the token
embeddings stay in host memory), KV 1024 MiB, recurrent state 50 MiB, compute
549 MiB, CUDA's own context ~300 MiB — 6747 MiB in all. `need` reproduces that
from the header and the tensor table, erring high: 7023 MiB.

Stdlib only, and `nvidia-smi` before torch: asking it costs no CUDA context in
the asking process.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from yurios.app.providers.gguf_audit import Shape

log = logging.getLogger(__name__)

MIB = 1 << 20
GIB = 1 << 30

#: CUDA's own context in the process that loads, and a margin under the line.
_CUDA_CONTEXT = 320 * MIB
_HEADROOM = 256 * MIB
#: llama.cpp's compute buffer is mostly one batch of output logits (vocab ×
#: 512-token micro-batch × fp32), plus the activations of a layer: 549 MiB for
#: YuriCore's 248k vocabulary, which this puts at 613.
_UBATCH = 512
_ACTIVATIONS = 128 * MIB


@dataclass(frozen=True)
class GPU:
    name: str
    total: int
    free: int


def nvidia_smi() -> str | None:
    """The NVIDIA driver's own tool. Windows drivers of recent years put it on
    PATH; an older one keeps it in a folder of its own, and a card behind such
    a driver isn't "no card"."""
    found = shutil.which("nvidia-smi")
    if found or sys.platform != "win32":
        return found
    for variable in ("ProgramW6432", "ProgramFiles"):
        base = os.environ.get(variable)
        if base:
            tool = Path(base) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe"
            if tool.is_file():
                return str(tool)
    return None


def gpu() -> GPU | None:
    """The first CUDA card and its memory now — None when there is none."""
    smi = nvidia_smi()
    if smi:
        try:
            out = subprocess.run(
                [smi, "--query-gpu=name,memory.total,memory.free",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, errors="replace", timeout=5,
                check=True).stdout
            name, total, free = [part.strip() for part in out.splitlines()[0].split(",")]
            return GPU(name, int(total) * MIB, int(free) * MIB)
        except Exception:  # noqa: BLE001 — a driver that won't answer is no card
            pass
    try:
        import torch
        if torch.cuda.is_available():
            free_bytes, total_bytes = torch.cuda.mem_get_info(0)
            return GPU(torch.cuda.get_device_name(0), int(total_bytes), int(free_bytes))
    except Exception:  # noqa: BLE001
        pass
    return None


#: Where Linux lists display devices; each card's PCI vendor id is a file.
DRM = Path("/sys/class/drm")
_AMD_VENDOR = "0x1002"


def amd_gpu(drm: Path | None = None) -> bool:
    """An AMD GPU on this Linux machine — a Radeon card, or the Radeon in a
    Ryzen APU like Strix Halo — read from sysfs, so it needs no driver tool.
    Nothing here measures it: YuriOS's own llama.cpp runs on the CPU there,
    and LM Studio is the recommended way onto the card (SPEC §2.4)."""
    try:
        return any(vendor.read_text().strip() == _AMD_VENDOR
                   for vendor in (drm or DRM).glob("card*/device/vendor"))
    except OSError:
        return False


def compute_bytes(shape: Shape) -> int:
    return shape.vocab * _UBATCH * 4 + _ACTIVATIONS


def need(shape: Shape, file_size: int, context_length: int) -> int:
    """Card memory to run this file wholly on the GPU at this context."""
    return (file_size - shape.host_bytes + shape.kv_bytes(context_length)
            + shape.state_bytes + compute_bytes(shape) + _CUDA_CONTEXT)


def fit_layers(shape: Shape, file_size: int, context_length: int, free: int) -> int:
    """`n_gpu_layers` for this much free memory: -1 when all of it fits, else
    as many whole layers (their weights, cache and state) as the rest holds."""
    room = free - _HEADROOM
    if need(shape, file_size, context_length) <= room:
        return -1
    per_layer = (file_size - shape.host_bytes + shape.kv_bytes(context_length)
                 + shape.state_bytes) / shape.layers
    budget = room - compute_bytes(shape) - _CUDA_CONTEXT
    return max(0, min(shape.layers - 1, int(budget // per_layer)))


def auto_layers(shape: Shape | None, file_size: int, context_length: int,
                *, offload: bool, card: Any = ...) -> int:
    """`GGUF_N_GPU_LAYERS=auto` for one load. *offload* is whether this
    llama.cpp build can use a GPU at all; with no card to measure it asks for
    everything and lets the preflight step down (a Metal Mac has no
    nvidia-smi, and its memory is the machine's). *card* is a `GPU`, None for
    none; left out, the machine is asked."""
    if not offload:
        return 0
    if card is ...:
        card = gpu()
    if card is None or shape is None:
        log.info("GGUF fit: %s — asking for every layer; the preflight steps down if "
                 "it does not fit", "no NVIDIA card to measure" if card is None
                 else "this file's header could not be read")
        return -1
    layers = fit_layers(shape, file_size, context_length, card.free)
    log.info("GGUF fit: %s free of %s on %s; this file needs %s at %d tokens → %s",
             _gb(card.free), _gb(card.total), card.name,
             _gb(need(shape, file_size, context_length)), context_length,
             "every layer on the GPU" if layers < 0 else f"{layers} of {shape.layers} layers")
    return layers


def _gb(n: int) -> str:
    return f"{n / GIB:.1f} GiB"
