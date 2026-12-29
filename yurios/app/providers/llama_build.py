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
#: The longest a page waits for that probe. Setup has to open on a slow disk too.
TROUBLE_WAIT_S = 8.0
#: `trouble`'s answer until the probe has one.
CHECKING = "still being checked"
#: `trouble`'s answer when the card works but this process already took the CPU
#: build: the driver didn't answer when it chose, or the choice was handed to it.
RESTART = "in use after a restart"

#: Run in a child with the GPU folder first on sys.path. Exit 0: that build
#: loaded and can offload; 3: loaded but no GPU; 4: another llama_cpp answered.
#: The error mode is `proc.quiet_crashes`, for a probe no supervisor is above.
_PROBE = """\
import sys
if sys.platform == "win32":
    import ctypes
    ctypes.windll.kernel32.SetErrorMode(0x8003)
sys.path.insert(0, sys.argv[1])
import llama_cpp
if not llama_cpp.__file__.startswith(sys.argv[1]):
    sys.exit(4)
sys.exit(0 if llama_cpp.llama_supports_gpu_offload() else 3)
"""


#: The reason of a choice this process was handed. The real one stayed behind.
INHERITED = "chosen by the process that started this one"


@dataclass(frozen=True)
class Choice:
    build: str          # "gpu" | "cpu" | "installed" (a checkout: whatever pip put there)
    reason: str         # why, for the log
    failed: str = ""    # why the GPU build was tried beside a card and didn't start


_lock = threading.Lock()
_choice: Choice | None = None


class _Trial:
    """The GPU build tried once for `trouble`, on a thread of its own."""

    def __init__(self, card) -> None:
        self.failed = "the GPU build could not be tried"
        self.done = threading.Event()
        threading.Thread(target=self._run, args=(card,), name="llama-trial",
                         daemon=True).start()

    def _run(self, card) -> None:
        try:
            self.failed = decide(gpu_dir(), card=card).failed
        finally:
            self.done.set()


_trial: _Trial | None = None
_trial_lock = threading.Lock()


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
                              capture_output=True, text=True, errors="replace",
                              timeout=timeout)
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
    if done.returncode < 0:
        return f"its Vulkan start crashed (signal {-done.returncode})"
    if done.returncode >= 0xC0000000:            # how Windows ends a crashed process
        return f"its Vulkan start crashed ({done.returncode:#x})"
    if sys.platform == "win32" and not vulkan_loader():
        # Windows names only the DLL it was opening, not the dependency it missed.
        return "this system has no Vulkan loader (vulkan-1.dll, from the graphics driver)"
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
        return Choice("gpu", INHERITED)
    if inherited == "cpu":
        return Choice("cpu", INHERITED)
    if card is ...:
        try:
            card = gguf_fit.gpu()
        except Exception:  # noqa: BLE001 — a driver that won't answer is no card
            card = None
    if card is None:
        return Choice("cpu", "no NVIDIA card")
    try:
        why = tried(folder)
    except Exception as exc:  # noqa: BLE001 — a build that can't be tried isn't used
        why = f"it could not be tried ({exc})"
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


def trouble(card, *, wait: float = TROUBLE_WAIT_S) -> str:
    """Why this package's GPU build can't use *card*, or "" when it can, when
    there is no card, or when there is no such build. For the pages that offer a
    model before one is chosen. So it makes no choice for this process and leaves
    nothing in the environment for the ones it starts; it tries the build once.
    A build that takes longer than *wait* answers `CHECKING`, and is still tried:
    a later call has the answer. A process loads one llama.cpp for its life, so
    one that chose the CPU before the card was seen answers `RESTART`."""
    global _trial
    if card is None:
        return ""
    choice = _choice
    if choice is not None and (choice.failed or choice.build != "cpu"):
        return choice.failed
    with _trial_lock:
        if _trial is None:
            _trial = _Trial(card)
        trial = _trial
    finished = trial.done.wait(wait)
    # A concurrent model load can commit this process to a build while the
    # page waits. Its decision takes precedence over the independent trial.
    choice = _choice
    if choice is not None and (choice.failed or choice.build != "cpu"):
        return choice.failed
    if not finished:
        return CHECKING
    return trial.failed or (RESTART if choice is not None else "")


def _reset_for_tests() -> None:
    global _choice, _trial
    _choice = _trial = None
