"""Which llama.cpp a packaged program loads: its GPU build or its CPU one (SPEC §45.6, §45.9).

`install.sh` picks a llama.cpp for the machine it runs on (SPEC §2.4). A packaged
program is built once for every machine, so it carries both: the CPU wheel
installed as usual, and the Vulkan wheel in a folder of its own beside the
program, named by `_build.json`'s `llama_gpu`. Which one this process imports is
decided here, once, before anything imports `llama_cpp`:

- the GPU build when the machine has an NVIDIA card (the one GPU the Vulkan
  wheel is reviewed on, as in the installer) and that build, in a process of
  its own, imports and reports GPU offload. A Vulkan driver that crashes on
  start takes down only the probe, never her house;
- otherwise the CPU build, and the reason is kept for the model readout.

The decision is written to `YURIOS_LLAMA_BUILD`, so a process the house spawns
(the GGUF preflight probe) takes the same build without asking again. A checkout
has no GPU folder and nothing here changes what it imports.

Stdlib only: this runs before llama.cpp, and before torch.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from yurios import paths

from . import gguf_fit

log = logging.getLogger(__name__)

#: The decision, for this process and every Python it spawns: "gpu" or "cpu".
BUILD_ENV = "YURIOS_LLAMA_BUILD"
#: The longest a probe may take: a first Vulkan start compiles nothing, but a
#: slow driver can take seconds to enumerate its devices.
PROBE_TIMEOUT_S = 60.0

#: Run in a child with the GPU folder first on sys.path. Exit 0: that build
#: loaded and can offload; 3: loaded but no GPU; 4: another llama_cpp answered.
_PROBE = """\
import sys
sys.path.insert(0, sys.argv[1])
import llama_cpp
if not llama_cpp.__file__.startswith(sys.argv[1]):
    sys.exit(4)
sys.exit(0 if llama_cpp.llama_supports_gpu_offload() else 3)
"""


@dataclass(frozen=True)
class Choice:
    build: str          # "gpu" | "cpu" | "installed" (a checkout: whatever pip put there)
    reason: str         # why, for the log
    failed: str = ""    # why the GPU build was tried beside a card and didn't start


_lock = threading.Lock()
_choice: Choice | None = None


def gpu_dir(info: dict | None = None, program: Path | None = None) -> Path | None:
    """The packaged GPU build's folder (it holds a `llama_cpp` package), or None.
    *info* is the build record, read from `_build.json` when not given."""
    if info is None:
        info = paths.build_info() or {}
    relative = info.get("llama_gpu")
    if not isinstance(relative, str) or not relative:
        return None
    folder = ((program or paths.PROGRAM_DIR) / relative).resolve()
    return folder if (folder / "llama_cpp").is_dir() else None


def probe(folder: Path, *, timeout: float = PROBE_TIMEOUT_S) -> str:
    """"" when the build in *folder* loads and offloads here, else why not."""
    try:
        done = subprocess.run([sys.executable, "-c", _PROBE, str(folder)],
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"its Vulkan start took longer than {timeout:.0f} s"
    except OSError as exc:
        return f"it could not be tried ({exc})"
    if done.returncode == 0:
        return ""
    if done.returncode == 3:
        return "it found no GPU through Vulkan"
    if done.returncode == 4:
        return "another llama.cpp answered in its place"
    tail = (done.stderr or "").strip().splitlines()
    last = tail[-1].strip() if tail else ""
    if "libvulkan" in (done.stderr or ""):
        return "this system has no Vulkan loader (libvulkan1)"
    if sys.platform == "win32" and not vulkan_loader():
        # Windows names only the DLL it was opening, not the dependency it missed.
        return "this system has no Vulkan loader (vulkan-1.dll, from the graphics driver)"
    if done.returncode < 0:
        return f"its Vulkan start crashed (signal {-done.returncode})"
    return f"it failed to load ({last or f'exit {done.returncode}'})"


def vulkan_loader() -> bool:
    """Whether Windows can find vulkan-1.dll, which every GPU driver installs
    into System32 and nothing else does."""
    import ctypes.util
    return ctypes.util.find_library("vulkan-1") is not None


def decide(folder: Path | None, *, inherited: str | None = None, card=...,
           tried=probe) -> Choice:
    """The build for this process. Pure but for *card* and *tried*, for tests."""
    if folder is None:
        return Choice("installed", "")
    if inherited == "gpu":
        return Choice("gpu", "chosen by the process that started this one")
    if inherited == "cpu":
        return Choice("cpu", "chosen by the process that started this one")
    if card is ...:
        try:
            card = gguf_fit.gpu()
        except Exception:  # noqa: BLE001 — a driver that won't answer is no card
            card = None
    if card is None:
        return Choice("cpu", "no NVIDIA card")
    why = tried(folder)
    if why:
        return Choice("cpu", f"the GPU build didn't start: {why}",
                      failed=f"the GPU build didn't start ({why})")
    return Choice("gpu", f"Vulkan on the {card.name}")


def select() -> Choice:
    """Decide once per process and put the GPU build first on sys.path if chosen.

    Call before every first `import llama_cpp`; later calls return the same answer."""
    global _choice
    with _lock:
        if _choice is not None:
            return _choice
        folder = gpu_dir()
        inherited = os.environ.get(BUILD_ENV)
        choice = decide(folder, inherited=inherited)
        if choice.build == "gpu" and folder is not None:
            if "llama_cpp" in sys.modules:
                choice = Choice("cpu", "llama.cpp was already loaded before the choice")
            else:
                sys.path.insert(0, str(folder))
        if choice.build in ("gpu", "cpu"):
            os.environ[BUILD_ENV] = choice.build
            if inherited not in ("gpu", "cpu"):
                log.info("llama.cpp: the %s build — %s", choice.build.upper(), choice.reason)
        _choice = choice
        return choice


def chosen() -> Choice | None:
    """The decision this process made, or None before the first `select()`."""
    return _choice


def _reset_for_tests() -> None:
    global _choice
    _choice = None
