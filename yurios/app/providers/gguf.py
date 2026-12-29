"""Direct GGUF chat and utility providers.

The configured ``gguf/<repo>[:<quant>]`` name doubles as the Hugging Face
repository and the file in it. We resolve the quant it names (else GGUF_QUANT's
Q4_K_M) on first use, preflight the llama.cpp
options out of process so a native assertion cannot kill the daemon, then keep
one context per file/options tuple for both chat and utility work. Both facts —
which file a repo resolved to, and which option tuples already proved they load
— are recorded next to the weights, so a daemon restart works offline and never
re-runs a preflight that already passed.

Because those contexts live in THIS process, a local selfie render that needs
their VRAM can't evict them over HTTP the way it does LM Studio's models —
`park()` / `unpark()` below close and reload them in place (world/vram.py's
in-process half of the loan).
"""
from __future__ import annotations

from yurios import activity

import asyncio
import atexit
import contextlib
import contextvars
import gc
import hashlib
import json
import logging
import math
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
import traceback
import uuid
import weakref
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import AsyncIterator, Callable, Iterator

from yurios import paths
from yurios.app import vaultgit
from yurios.app.providers import (gguf_audit, gguf_fit, gguf_room, gguf_snapshots,
                                  gguf_stream, llama_build)
from yurios.app.providers.admission import (
    CHAT_PRIORITY, IDLE_PRIORITY, UTILITY_PRIORITY, inference_admission,
)
from yurios.app.providers.gguf_stream import GivenUp
from yurios.app.providers.reasoning import answer_of
from yurios.app.providers.sampling import sampling_params, utility_sampling
from yurios.app.providers.usage import SPEND, StreamTally
from yurios.kernel.heap import trim_heap


log = logging.getLogger(__name__)
_models: dict[tuple[Path, int, int, int, bool], "_LoadedModel"] = {}
_models_lock = threading.Lock()
# Signalled when a park ends. Every load decision is made while holding this,
# which is what makes "is the card lent out right now?" answerable without a race.
_models_cv = threading.Condition(_models_lock)
_PROBE_TIMEOUT_SECONDS = 600
_SAFE_CONTEXT_LENGTH = 8192

# --- parking the in-process brain for a local render (world/vram.py's mirror) ----
#
# A resident llama.cpp context holds gigabytes of VRAM that a local selfie
# pipeline needs for its duration. LM Studio models are evicted over HTTP; the
# direct route's contexts live in THIS process, so parking them means closing
# the contexts here. `_load_gate` is the door: cleared for the render's whole
# window, so a mind tick or a turn that slips past the ParkGate queues its load
# instead of putting her brain back onto the card the render is filling.
#
# The door alone is not enough, and the failure log says why. `_load_gate` used
# to be checked once, at the top of `get_model`, BEFORE the slow part — HF
# resolution, a network round trip or two. A mind tick that passed the door a
# quarter-second before `park()` shut it went on to build a fresh 5.7 GiB
# context straight into the render's window: "park: lending the GPU (8.9 GiB
# free)" and, eleven seconds later, "diffusers: 8.9 GiB VRAM free" — the loan
# handed over nothing, and the render died with 132 MiB left. So the *decision*
# to load is now made under `_models_cv`, where `_parked` cannot change
# underneath it, and the gate above is only an optimisation that keeps a queued
# caller from doing its network work twice.
_providers: weakref.WeakSet = weakref.WeakSet()      # live chat/utility providers
_registry: dict[tuple, tuple[str, object]] = {}      # key → (model, cfg), for reload
_probed: dict[tuple, "_Options"] = {}                # key → preflight that passed
_load_gate = threading.Event()                       # clear = parked; loads wait
_load_gate.set()
_parked = False                                      # authoritative; _models_cv guards it
_ending = False                                      # `release` ran; _models_cv guards it
#: Every context built and not yet collected. `_models` is not that list: a park
#: empties it before it has closed what it held.
_alive: weakref.WeakSet = weakref.WeakSet()
#: Her prompt as each parked context had kept it, until that model is loaded
#: again (SPEC §7.6a): key → what it was read with, and the states.
_aside: dict[tuple, tuple[tuple, gguf_snapshots.Aside]] = {}
# How long a load will hold for a render before going through anyway. A park
# window is evict + render + re-pin; past this something is wedged, and a late
# reply beats a mute companion (world/vram.py's ParkGate makes the same trade).
_PARK_WAIT_SECONDS = 180.0
#: The same for the park under way. Where the GPU shares the machine's memory a
#: render takes minutes, and a load let through at 180 s swapped against it.
_park_patience = _PARK_WAIT_SECONDS
_THINKING_CONDITION = re.compile(
    r"enable_thinking\s+is\s+defined\s+and\s+enable_thinking\s+is\s+false")


@dataclass(frozen=True)
class _Options:
    context_length: int
    gpu_layers: int
    threads: int
    flash_attn: bool


def _candidate_options(requested: _Options) -> list[_Options]:
    """Order load attempts by speed, while keeping every step crash-isolated.

    llama.cpp can fail a partial CPU/GPU graph split with a native ``abort()`` —
    notably Gemma 4 edge models before the dynamic split-input fix. Never learn
    that in the daemon process. Try what the user asked for first, then a full
    offload, then CPU; only after those device choices fail relax Flash Attention
    and finally the context window.
    """
    candidates = [requested]
    if requested.gpu_layers > 0:
        candidates.extend((replace(requested, gpu_layers=-1),
                           replace(requested, gpu_layers=0)))
    elif requested.gpu_layers < 0:
        candidates.append(replace(requested, gpu_layers=0))
    if requested.flash_attn:
        candidates.extend(replace(candidate, flash_attn=False)
                          for candidate in list(candidates))
    if requested.context_length > _SAFE_CONTEXT_LENGTH:
        device_layers = (-1, 0) if requested.gpu_layers else (0,)
        flash_modes = dict.fromkeys((requested.flash_attn, False))
        candidates.extend(
            replace(requested, context_length=_SAFE_CONTEXT_LENGTH,
                    gpu_layers=gpu_layers, flash_attn=flash_attn)
            for gpu_layers in device_layers for flash_attn in flash_modes)
    return list(dict.fromkeys(candidates))


def _describe_options(options: _Options) -> str:
    device = ("CPU" if options.gpu_layers == 0 else "full GPU"
              if options.gpu_layers < 0 else f"{options.gpu_layers} GPU layers")
    flash = "Flash Attention on" if options.flash_attn else "Flash Attention off"
    return f"{options.context_length} ctx, {device}, {flash}"


# ---- where she runs, said where a person looks (§2.4) ----
#
# On 14 Dec 2026 a fresh install chose CUDA at the installer's GPU question and
# got a CPU-only llama.cpp anyway: that question is torch's, and llama.cpp came
# as the prebuilt CPU wheel. Her 9B then answered "hey there!" in minutes, from
# 11.7 GB of system RAM, beside an idle 16 GB card — and the only place that said
# so was a "CPU" inside one boot log line. So every load records where it landed
# and, when that is the CPU on a machine with a GPU, why; `yurios status`, the
# boot line and every room's model readout show it.

@dataclass(frozen=True)
class Placement:
    """Where one loaded GGUF runs, for a person: the device, and why if it matters."""
    device: str             # "gpu" | "split" | "cpu"
    gpu_layers: int         # as loaded: -1 every layer, 0 none, else how many
    detail: str             # the sentence `status`, the boot line and the rooms show
    warn: bool              # a GPU is sitting unused — slow, and fixable

    def to_dict(self) -> dict[str, object]:
        return {"device": self.device, "gpu_layers": self.gpu_layers,
                "detail": self.detail, "warn": self.warn}


def place(options: _Options, *, asked: int | str, offload: bool,
          card: gguf_fit.GPU | None, wsl: bool = False, amd: bool = False,
          no_gpu_build: str = "") -> Placement:
    """Say where a load landed. *asked* is GGUF_N_GPU_LAYERS as the key holds it
    (`auto` or a number), *offload* whether this llama.cpp can use a GPU at all,
    *card* the machine's NVIDIA card, None for none, *wsl* whether this is WSL
    and *amd* whether an AMD GPU is here: in both the installer keeps the CPU
    build and recommends LM Studio (SPEC §2.4). *no_gpu_build* is why a packaged
    program that carries a GPU build left it unused (SPEC §45.6)."""
    layers = options.gpu_layers
    name = card.name if card is not None else ""
    if layers < 0:
        return Placement("gpu", layers, f"GPU ({name})" if name else "GPU", False)
    if layers > 0:
        on = f"on the {name}" if name else "on the GPU"
        return Placement("split", layers,
                         f"GPU + CPU — {layers} layers {on}, the rest on the CPU", False)
    if not offload:
        if card is None and amd:
            return Placement("cpu", 0, "CPU — this llama.cpp build has no GPU support, so "
                                       "the AMD GPU sits unused; LM Studio runs her on it",
                             True)
        if card is None:
            return Placement("cpu", 0, "CPU", False)
        if no_gpu_build:
            return Placement("cpu", 0, f"CPU — {no_gpu_build}, so the {name} sits unused",
                             True)
        where = "; on Windows, LM Studio runs her on it" if wsl else ""
        return Placement("cpu", 0, f"CPU — this llama.cpp build has no GPU support, "
                                   f"so the {name} sits unused{where}", True)
    if asked == 0:
        return Placement("cpu", 0, "CPU — GGUF_N_GPU_LAYERS=0", False)
    if card is None:
        return Placement("cpu", 0, "CPU — loading on the GPU failed, so she fell back "
                                   "to the CPU", True)
    return Placement("cpu", 0, f"CPU — the {name} had no room for her when she loaded",
                     True)


_placements: dict[str, Placement] = {}               # model id → where it last loaded


def placement(model: str) -> Placement | None:
    """Where her GGUF `model` runs — None until it has loaded in this process."""
    return _placements.get(model)


def device_of(model: str | None) -> dict[str, object] | None:
    """`placement` on the wire: the health route, the brain payload and its event."""
    found = placement(model) if model and model.startswith("gguf/") else None
    return found.to_dict() if found is not None else None


def _record_placement(model: str, key: tuple, options: _Options) -> None:
    """Called once per load, on the loading thread: nvidia-smi is a subprocess."""
    try:
        card = gguf_fit.gpu()
    except Exception:  # noqa: BLE001 — a driver that won't answer is no card
        card = None
    choice = llama_build.chosen()
    found = place(options, asked=key[2], offload=_gpu_offload(), card=card,
                  wsl=bool(os.environ.get("WSL_DISTRO_NAME")),
                  amd=card is None and gguf_fit.amd_gpu(),
                  no_gpu_build=choice.failed if choice else "")
    _placements[model] = found
    (log.warning if found.warn else log.info)("GGUF %s runs on: %s", model, found.detail)


class BadGGUF(RuntimeError):
    """The file itself is the problem, so fetching or opening it again ends the
    same way. `reason` leaves out the cache path, for the line a person reads."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"GGUF {path} refused: {reason}")
        self.reason = reason
        self.discard_id = ""


class UnreadableRefusal(BadGGUF):
    """An earlier refusal stands, but we cannot verify the file for removal."""

    def __init__(self, path: Path) -> None:
        super().__init__(path, "Cannot recheck the refused file. Check access to the model folder.")


def _validate_gguf_file(path: Path) -> None:
    """Reject a bad cache entry before llama.cpp gets a chance to abort on it —
    or to render a poisoned chat template into her prompt (SPEC §2.4)."""
    try:
        with path.open("rb") as file:
            header = file.read(24)
        size = path.stat().st_size
    except OSError as exc:
        raise RuntimeError(f"GGUF is not readable: {path}: {exc}") from exc
    if len(header) < 24 or not header.startswith(b"GGUF"):
        raise BadGGUF(path, "this is not a GGUF file")
    if size < 1024 * 1024:
        raise BadGGUF(path, f"the file is truncated ({size} bytes)")
    try:
        findings = gguf_audit.audit(path)
    except OSError as exc:
        raise RuntimeError(f"GGUF is not readable: {path}: {exc}") from exc
    if findings:
        raise BadGGUF(path, "; ".join(findings))


def _load_llama(path: Path, options: _Options):
    # A CUDA llama-cpp-python wheel dynamically loads the CUDA runtime bundled
    # with torch even for a CPU context. Import it first when it is available.
    try:
        import torch  # noqa: F401
    except Exception:
        pass
    llama_build.select()
    try:
        import llama_cpp
    except ImportError as e:
        raise RuntimeError("GGUF fallback needs `pip install -e '.[llm]'`") from e
    kwargs = {"model_path": str(path), "n_ctx": options.context_length,
              "n_batch": min(2048, max(1, options.context_length)),
              "n_gpu_layers": options.gpu_layers,
              "flash_attn": options.flash_attn, "verbose": False}
    if options.threads > 0:
        kwargs["n_threads"] = options.threads
    llama = gguf_stream.llama_class(llama_cpp, GrowingDetokenizer)(**kwargs)
    # SPEC §2.4: keep state in the native context. The optional disk cache deserializes pickle.
    llama.set_cache(None)
    _install_growing_detokenizer(llama)
    return llama


class GrowingDetokenizer:
    """llama-cpp-python's own tokenizer, minus re-reading what it just read.

    `Llama._create_completion` (0.3.x) detokenizes the *whole* completion so far
    for every token it generates (`all_text = self.detokenize(completion_tokens,
    …)`), and `LlamaTokenizer.detokenize` is a Python loop of one ctypes call
    per token growing a `bytes`. So the cost of each token grows with the
    reply: on YuriCore's vocabulary 18 ms a call at 10,000 tokens, about 104 s
    of one core across a 10,048-token completion with the GPU waiting on it —
    the bulk of a 7-minute memory extraction on 14 Dec 2026 (SPEC §2.4).

    This keeps the last long answer and decodes only the tokens added since.
    Short calls (the loop's per-token pieces, which run between the long ones)
    go straight through and leave the kept answer alone. The library's answer
    is the tokens' pieces end to end — which `agrees` checks against it before
    this is installed — except that a list *starting* with BOS loses a leading
    space. So the kept bytes are the raw pieces, each new run decoded behind a
    guard token that is not BOS (the strip never fires mid-text), and the strip
    is applied on the way out exactly where the library applies it. BOS is not
    always a special token: YuriCore's is 11, which is `,`.
    """

    #: Below this, the library's own loop is as cheap as checking the cache.
    MIN_TOKENS = 64

    def __init__(self, inner, bos: int):
        self._inner = inner
        self._bos = bos
        self._guard = 1 if bos == 0 else 0
        self._lock = threading.Lock()      # a tokenizer call can come from any thread
        self._tokens: list[int] = []
        self._bytes = bytearray()
        self._special = False

    def tokenize(self, text: bytes, add_bos: bool = True,
                 special: bool = True) -> list[int]:
        return self._inner.tokenize(text, add_bos=add_bos, special=special)

    def _raw(self, tokens: list[int], special: bool) -> bytes:
        """The pieces of `tokens` end to end, with no BOS strip."""
        guard = self._inner.detokenize([self._guard], special=special)
        return self._inner.detokenize([self._guard, *tokens],
                                      special=special)[len(guard):]

    def piece(self, token: int) -> bytes:
        """An append-only stream knows its prefix, so it never has to copy it."""
        if token == self._bos:
            return self._raw([token], False)
        return self._inner.detokenize([token], special=False)

    def detokenize(self, tokens, prev_tokens=None, special: bool = False) -> bytes:
        if not isinstance(tokens, list) or len(tokens) < self.MIN_TOKENS:
            return self._inner.detokenize(tokens, prev_tokens=prev_tokens,
                                          special=special)
        with self._lock:
            kept = len(self._tokens)
            if (special == self._special and 0 < kept <= len(tokens)
                    and tokens[:kept] == self._tokens):
                added = tokens[kept:]
            else:                          # another text: keep this one instead
                self._tokens, self._bytes, self._special = [], bytearray(), special
                added = list(tokens)
            if added:
                self._bytes += self._raw(added, special)
                self._tokens.extend(added)
            if tokens[0] == self._bos and self._bytes[:1] == b" ":
                return bytes(memoryview(self._bytes)[1:])
            return bytes(self._bytes)

    def agrees(self, sample: list[int]) -> bool:
        """Whether growing `sample` a token at a time reads exactly as the
        library reads it whole, at every length — from a BOS start too. Forgets
        the sample after."""
        try:
            return all(
                self.detokenize(seq[:n]) == self._inner.detokenize(seq[:n])
                for seq in (sample, [self._bos, *sample])
                for n in range(1, len(seq) + 1))
        finally:
            with self._lock:
                self._tokens, self._bytes, self._special = [], bytearray(), False

    def __getattr__(self, name: str):      # encode, decode, …: the library's own
        return getattr(self._inner, name)


#: Text for the self-check: words, spaces, a line break and multi-byte
#: characters, long enough to cross `GrowingDetokenizer.MIN_TOKENS` twice over.
_DETOKENIZE_SAMPLE = (
    "She looks up from the window seat — rain on the glass, the city's lights "
    "still running below. “You’re up early,” she says, and smiles; café, naïve, "
    "日本語, 🌧️.\n" * 3)


def _install_growing_detokenizer(llama) -> None:
    """Give `llama` a `GrowingDetokenizer` when its tokenizer is the library's
    own and the wrapper reads the self-check sample exactly as it does."""
    try:
        from llama_cpp.llama_tokenizer import LlamaTokenizer
    except ImportError:
        return
    inner = getattr(llama, "tokenizer_", None)
    if type(inner) is not LlamaTokenizer:
        return
    try:
        wrapper = GrowingDetokenizer(inner, llama.token_bos())
        sample = llama.tokenize(_DETOKENIZE_SAMPLE.encode("utf-8"),
                                add_bos=False, special=False)
        if not wrapper.agrees(sample):
            log.warning("GGUF: this llama-cpp-python reads tokens differently "
                        "in pieces; keeping its own detokenizer")
            return
    except Exception:
        log.exception("GGUF: detokenizer self-check failed; keeping the library's")
        return
    llama.tokenizer_ = wrapper


#: An illegal instruction: Windows' status code for it, as an exit code and as
#: ctypes words it when llama.cpp raised it inside a call.
_ILLEGAL_INSTRUCTION = 0xC000001D
_CANT_RUN = ("this processor can't run the llama.cpp installed here (it needs AVX2). "
             "Choose a model on another computer or an online service")


def _illegal_instruction(output: str, returncode: int = 0) -> bool:
    return (returncode == -signal.SIGILL or returncode & 0xFFFFFFFF == _ILLEGAL_INSTRUCTION
            or f"{_ILLEGAL_INSTRUCTION:#x}" in output.lower())


def _process_detail(output: str | bytes | None, returncode: int) -> str:
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    if _illegal_instruction(output or "", returncode):
        return _CANT_RUN
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    detail = lines[-1][:300] if lines else "no llama.cpp diagnostic"
    if returncode < 0:
        try:
            signame = signal.Signals(-returncode).name
        except ValueError:
            signame = f"signal {-returncode}"
        return f"{signame}: {detail}"
    return f"exit {returncode}: {detail}"


def _probe_options(path: Path, options: _Options,
                   timeout: float = _PROBE_TIMEOUT_SECONDS) -> tuple[bool, str]:
    """Load one option tuple in a sacrificial process.

    A native GGML assertion is not catchable in-process. The child proves that
    this exact file/context/offload combination can create its llama context;
    only a passing tuple is then loaded by the daemon itself.
    """
    command = [sys.executable, "-m", "yurios.app.providers.gguf", "--probe",
               str(path), str(options.context_length), str(options.gpu_layers),
               str(options.threads), "1" if options.flash_attn else "0"]
    env = {**os.environ, "GGML_NO_BACKTRACE": "1"}
    try:
        completed = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", timeout=timeout, env=env,
            check=False)
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout.decode("utf-8", errors="replace") if isinstance(
            exc.stdout, bytes) else exc.stdout
        lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
        detail = f" — {lines[-1][:300]}" if lines else ""
        return False, f"timed out after {int(timeout)} seconds{detail}"
    if completed.returncode == 0:
        return True, ""
    return False, _process_detail(completed.stdout, completed.returncode)


def _probe_model(path: Path, requested: _Options) -> _Options:
    _validate_gguf_file(path)
    failures = []
    deadline = time.monotonic() + _PROBE_TIMEOUT_SECONDS
    for candidate in _candidate_options(requested):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            failures.append(("preflight", f"budget exhausted after {_PROBE_TIMEOUT_SECONDS} seconds"))
            break
        ok, detail = _probe_options(path, candidate, timeout=remaining)
        if ok:
            if candidate != requested:
                log.warning("GGUF %s did not load with %s; using %s instead",
                            path.name, _describe_options(requested),
                            _describe_options(candidate))
            return candidate
        failures.append((_describe_options(candidate), detail))
    raise RuntimeError("GGUF failed every llama.cpp preflight: " + _failure_summary(failures))


#: What llama.cpp says about a file written by a newer converter than itself:
#: an architecture it has never heard of, or one whose tensors have since been
#: renamed or fused (YuriCore's `attn_qkv_gate` / `ssm_beta_alpha` under 0.3.36).
_TOO_OLD = re.compile(r"unknown model architecture|tensor '[^']+' not found"
                      r"|wrong number of tensors", re.I)


def _failure_summary(failures: list[tuple[str, str]]) -> str:
    """Every option tried and why it failed — once, when the why is the same.

    A file this llama.cpp cannot read fails identically at every context size
    and offload, and four copies of one reason pushed the reason itself past
    the 300 characters a boot line keeps."""
    if not failures:
        return "no option was tried"
    reasons = {detail for _, detail in failures}
    if len(reasons) == 1:
        (detail,) = reasons
        hint = ""
        if _TOO_OLD.search(detail):
            hint = (f" — the installed llama-cpp-python ({_llama_version()}) is likely "
                    f"older than this GGUF; upgrading it is the fix")
        tried = "; ".join(name for name, _ in failures)
        return f"{detail}{hint} (tried {tried})"
    return "; ".join(f"{name} — {detail}" for name, detail in failures)


def _llama_version() -> str:
    try:
        from importlib.metadata import version
        return version("llama-cpp-python")
    except Exception:  # noqa: BLE001 — a hint, never a failure of its own
        return "unknown version"


#: The child's llama.cpp log callback, kept alive for as long as llama.cpp
#: may call it (a collected ctypes callback is a crash, not an exception).
_error_hook: list = []


def _collect_llama_errors() -> list[str]:
    """llama.cpp's own ERROR lines, from here on, into the returned list.

    `verbose=False` sends them to /dev/null, so a load that failed said only
    "Failed to load model from file" — the Python wrapper's line. On 1 Dec 2026
    that hid the one fact that mattered: `check_tensor_dims: tensor
    'blk.0.ssm_beta.weight' not found`, i.e. this llama.cpp predates the file.
    """
    import ctypes

    try:
        import torch  # noqa: F401 — before llama_cpp, as in _load_llama
    except Exception:
        pass
    llama_build.select()
    import llama_cpp
    import llama_cpp._logger  # noqa: F401 — installs its own hook on import; ours replaces it

    errors: list[str] = []
    last = [0]

    @llama_cpp.llama_log_callback
    def hook(level: int, text: bytes, user_data) -> None:
        if level != 5:                       # 5 continues the previous line
            last[0] = level
        # GGML_LOG_LEVEL_ERROR is 4 in today's ggml (NONE, DEBUG, INFO, WARN,
        # ERROR, CONT) — not the 3 llama_cpp/_logger.py's stale comment says
        if last[0] == 4:
            errors.append(text.decode("utf-8", errors="replace").strip())

    _error_hook.append(hook)
    llama_cpp.llama_log_set(hook, ctypes.c_void_p(0))
    return errors


def _probe_main(argv: list[str]) -> int:
    if len(argv) != 6 or argv[0] != "--probe":
        print("usage: python -m yurios.app.providers.gguf --probe "
              "<file> <ctx> <gpu-layers> <threads> <flash-attn>", file=sys.stderr)
        return 2
    options = _Options(context_length=int(argv[2]), gpu_layers=int(argv[3]),
                       threads=int(argv[4]), flash_attn=argv[5] == "1")
    try:
        errors = _collect_llama_errors()
    except Exception:  # noqa: BLE001 — a diagnostic, never a reason to fail the probe
        errors = []
    try:
        # Closed, not dropped: one still loaded as this process ends aborts it on
        # Metal (`release`), and the parent reads that as a load that failed.
        _load_llama(Path(argv[1]), options).close()
    except Exception:
        traceback.print_exc()
        cause = next((line for line in errors if line), "")
        if cause:                            # the parent reads the last line
            print(f"llama.cpp: {cause}", file=sys.stderr, flush=True)
        return 1
    return 0


def _template_without_thinking(template: str) -> str | None:
    """Make a Qwen3 template prefill its empty no-think block.

    Qwen3's own template already knows how to emit ``<think>\n\n</think>``
    before an answer. llama-cpp-python 0.3.34 renders that template but does
    not expose its ``enable_thinking`` argument, so force just that condition.
    Other model templates stay untouched.
    """
    rewritten, count = _THINKING_CONDITION.subn("true", template, count=1)
    return rewritten if count else None


def _no_think_handler(llama):
    template = _template_without_thinking(
        str(getattr(llama, "metadata", {}).get("tokenizer.chat_template", "")))
    if template is None:
        return None
    from llama_cpp.llama_chat_format import Jinja2ChatFormatter

    eos = llama.token_eos()
    bos = llama.token_bos()

    def token_text(token: int) -> str:
        return llama.detokenize([token], special=True).decode("utf-8") if token >= 0 else ""

    return Jinja2ChatFormatter(
        template=template,
        eos_token=token_text(eos),
        bos_token=token_text(bos),
        stop_token_ids=[eos],
    ).to_chat_handler()


def _opens_think(llama) -> bool:
    """Does this model's template open the `<think>` block *in the prompt*?

    Qwen3.5-style templates (YuriCore's among them) end the generation prompt
    with `<think>\n`, so the completion carries the reasoning, then `</think>`,
    then the answer — a block with no opening tag. Every reader downstream (the
    reply parser, the `<think>…</think>` strippers) looks for the opening tag,
    and on 1 Dec 2026 YuriCore's reasoning went out as her reply. Rendered, not
    pattern-matched: the template's own output is the only reliable answer.
    """
    template = str(getattr(llama, "metadata", {}).get("tokenizer.chat_template", ""))
    if "<think>" not in template:
        return False
    try:
        from llama_cpp.llama_chat_format import Jinja2ChatFormatter
        prompt = Jinja2ChatFormatter(template=template, eos_token="", bos_token="")(
            messages=[{"role": "user", "content": "hi"}]).prompt
    except Exception:  # noqa: BLE001 — an unrenderable template opens nothing
        return False
    return prompt.rstrip().endswith("<think>")


def _with_open_think(content: str, *, cut_off: bool = False) -> str:
    """Put back the `<think>` a prompt-opened block lost — when the completion
    closed it, or when a thinking call ran out of tokens before it could
    (`cut_off`): that text is all reasoning, and without its tag it reads as
    the answer. A grammar-forced JSON answer never reasoned and is left alone."""
    if "<think>" in content.split("</think>", 1)[0]:
        return content
    if "</think>" in content or cut_off:
        return "<think>\n" + content
    return content


#: One part of a Hugging Face repo id, as `huggingface_hub.validate_repo_id`
#: reads it: word characters, `.` and `-`, neither of those two at an end.
_REPO_PART = r"[A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?"
_REPO_ID = re.compile(rf"{_REPO_PART}/{_REPO_PART}")
_HF_PAGE = re.compile(r"^(?:https?://)?(?:www\.)?(?:huggingface\.co|hf\.co)/", re.IGNORECASE)


def repo_id(text: str) -> str:
    """`owner/name` from what a person pastes: the id itself, or its page.

    A repository's address is what the browser shows, so it is what gets
    pasted — `https://huggingface.co/owner/name`, or a deeper page of it —
    and the hub refuses it as an id. Anything that is not such a page comes
    back as it went in (trimmed)."""
    text = (text or "").strip()
    if not _HF_PAGE.match(text):
        return text
    return "/".join([part for part in _HF_PAGE.sub("", text).split("/") if part][:2])


def split_model(model: str) -> tuple[str, str]:
    """(repository, quant) of `gguf/<owner/name>[:<quant>]` (SPEC §2.4).

    The quant is llama.cpp's own `-hf owner/name:quant` spelling: a label
    (`Q4_K_M`, `IQ4_XS`, `UD-Q4_K_XL`) or a file name ending `.gguf`, for a
    file whose name carries no label. "" when the id names none — then
    GGUF_QUANT decides."""
    rest = repo_id((model or "").strip().removeprefix("gguf/"))
    repo, _, quant = rest.partition(":")
    return repo_id(repo), quant.strip()


def join_model(repo: str, quant: str = "") -> str:
    repo, quant = repo_id(repo), (quant or "").strip()
    return f"gguf/{repo}:{quant}" if quant else f"gguf/{repo}"


def _repo_for(model: str, cfg) -> str:
    """The repository a model downloads from.

    A `gguf/` id that names an `owner/name` is the repository: the picker
    writes it there, and a GGUF_REPO that overrode it would make every
    choice made in the picker silently not happen. GGUF_REPO is for an id
    that cannot name one — an `lm_studio/` fallback (SPEC §2.4)."""
    if model.startswith("gguf/"):
        repo, _ = split_model(model)
        if _REPO_ID.fullmatch(repo) or not cfg.gguf_repo:
            return repo
        return repo_id(cfg.gguf_repo)
    if cfg.gguf_repo:
        return repo_id(cfg.gguf_repo)
    if model.startswith("lm_studio/"):
        return model.split("/", 1)[1]
    raise ValueError(f"GGUF needs a gguf/<Hugging Face repo> model, got {model!r}")


def _quant_for(model: str, cfg) -> str:
    quant = split_model(model)[1] if model.startswith("gguf/") else ""
    return quant or cfg.gguf_quant


#: A model split across files (`…-00001-of-00003.gguf`) is not one download,
#: and a vision projector is not a chat model — neither is offered as hers.
_SPLIT_PART = re.compile(r"-\d{5}-of-\d{5}\.gguf$", re.IGNORECASE)
_QUANT_LABEL = re.compile(
    r"[._-]((?:UD-)?(?:I?Q\d+(?:_[A-Z0-9]+)*|BF16|F16|F32|FP16|FP32))$", re.IGNORECASE)


def _weights(files) -> list[str]:
    return [name for name in files
            if name.lower().endswith(".gguf") and "mmproj" not in name.lower()
            and not _SPLIT_PART.search(name)]


def _matching(files, quant: str) -> list[str]:
    if quant.lower().endswith(".gguf"):
        return [name for name in files
                if name.rsplit("/", 1)[-1].lower() == quant.rsplit("/", 1)[-1].lower()]
    # GGUF publishers use dots, dashes, or underscores before quant labels.
    quant_file = re.compile(rf"(?:^|[._-]){re.escape(quant)}\.gguf$", re.IGNORECASE)
    return [name for name in files if quant_file.search(name)]


def quant_choices(files) -> list[str]:
    """What the picker offers for a repository's file list: each weights
    file's quant label, or its file name where the label would not name that
    one file and no other — so every choice resolves back to exactly it."""
    weights = _weights(files)
    choices: list[str] = []
    for name in weights:
        base = name.rsplit("/", 1)[-1]
        label = _QUANT_LABEL.search(base[:-len(".gguf")])
        choice = label.group(1) if label and len(_matching(weights, label.group(1))) == 1 else base
        if choice not in choices:
            choices.append(choice)
    return choices


def list_quants(repo: str) -> list[str]:
    """The quants a Hugging Face repository serves — one network round trip."""
    repo = repo_id(repo)
    if not _REPO_ID.fullmatch(repo):
        raise ValueError(f"{repo!r} is not a Hugging Face repository id (owner/name)")
    try:
        from huggingface_hub import HfApi
    except ImportError as e:
        raise RuntimeError("GGUF needs `pip install -e '.[llm]'`") from e
    return quant_choices(HfApi().list_repo_files(repo_id=repo, repo_type="model"))


def fallback_repo(model: str, cfg) -> str:
    """The repository an `lm_studio/…` fallback would fetch, or "" for none.

    `GGUF_REPO`, else the id after `lm_studio/` — and only when that is an
    `owner/name` Hugging Face could serve (SPEC §2.4). LM Studio's own ids
    are often not: `qwen3.5-9b-yurillm-v4-tools@q8_0` is a local name, and on
    28 Nov a boot that found LM Studio down built her on this fallback with
    it, so every call she made failed on the repo name rather than waiting
    for a server that came back."""
    repo = repo_id(cfg.gguf_repo) or (model.split("/", 1)[1]
                                      if model.startswith("lm_studio/") else "")
    if (len(repo) > 96 or "--" in repo or ".." in repo
            or not _REPO_ID.fullmatch(repo)):
        return ""
    return repo


# --- the sidecar: what a previous run already proved --------------------------
#
# A cold load used to pay two network round trips (list_repo_files, then the
# hf_hub_download etag HEAD) and a sacrificial-process preflight on EVERY
# daemon start, though neither answer ever changes for a cached file. Both are
# recorded in a small JSON sidecar next to the weights: the repo → file
# resolution, so later loads work fully offline, and the option tuple the
# preflight actually settled on — fallbacks included — so it runs once per
# file/options, ever. State for weights outside the cache dir (tests, ad-hoc
# paths) stays in memory: the record belongs with the weights it describes.
_STORE_NAME = "yurios-gguf.json"


def cache_directory(cfg) -> Path:
    if cfg.gguf_cache_dir:
        return Path(cfg.gguf_cache_dir).expanduser()
    # A blank setting delegates to the Hub. Its cache can be on a different
    # volume (including a packaged install's HF_HOME). Measure that same one.
    return hub_cache()


def hub_cache() -> Path:
    """Where the Hub keeps what is not given a folder: her voice and memory models."""
    try:
        from huggingface_hub.constants import HF_HUB_CACHE
    except ImportError:  # offline, without the Hub installed
        return Path.home() / ".cache" / "huggingface" / "hub"
    return Path(HF_HUB_CACHE).expanduser()


def _store_path_for(cfg, path: Path | None = None) -> Path | None:
    """The sidecar file, or None when `path` lives outside the cache dir."""
    base = cache_directory(cfg)
    if path is not None:
        try:
            path.resolve().relative_to(base.resolve())
        except (OSError, ValueError):
            return None
    return base / _STORE_NAME


def _read_store(store: Path | None) -> dict:
    if store is None:
        return {}
    try:
        data = json.loads(store.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _recorded(store: Path | None, group: str, key: str) -> Path | None:
    """The file on disk that a past run recorded for this choice, if it is still there."""
    records = _read_store(store).get(group, {})
    raw = records.get(key) if isinstance(records, dict) else None
    if not isinstance(raw, str) or not raw:
        return None
    path = Path(raw)
    if group == "refused":
        # Only a missing file permits a new lookup. is_file() can also be
        # false for an inaccessible path on some platforms.
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                raise UnreadableRefusal(path)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise UnreadableRefusal(path) from exc
        return path
    return path if path.is_file() else None


def _record(store: Path | None, key: str, path: Path) -> None:
    """This file passed its check: later loads open it directly."""
    if store is None:
        return
    with vaultgit.file_lock(store):
        data = _read_store(store)
        data.setdefault("resolved", {})[key] = str(path)
        if data.get("refused", {}).get(key) == str(path):
            del data["refused"][key]
        _write_store(store, data)


def _write_store(store: Path, data: dict) -> None:
    try:
        # A crash here must leave earlier, fully downloaded models usable offline.
        vaultgit.atomic_write(store, json.dumps(data, indent=1) + "\n")
    except OSError as e:
        log.warning("could not record GGUF state at %s (%s)", store, e)


def _probed_key(key: tuple) -> str:
    return json.dumps([str(key[0]), *key[1:]])


def _preflight_lookup(store: Path | None, key: tuple) -> "_Options | None":
    """The options a previous run's preflight settled on for this tuple."""
    record = _read_store(store).get("probed", {}).get(_probed_key(key))
    if not isinstance(record, list) or len(record) != 4:
        return None
    try:
        return _Options(context_length=int(record[0]), gpu_layers=int(record[1]),
                        threads=int(record[2]), flash_attn=bool(record[3]))
    except (TypeError, ValueError):
        return None


def _preflight_mark(store: Path | None, key: tuple, options: _Options) -> None:
    if store is None:
        return
    with vaultgit.file_lock(store):
        data = _read_store(store)
        data.setdefault("probed", {})[_probed_key(key)] = [
            options.context_length, options.gpu_layers, options.threads,
            options.flash_attn]
        _write_store(store, data)


def _preflight_forget(store: Path | None, key: tuple) -> None:
    """A reload with the recorded options FAILED — the proof is stale, so the
    next load re-probes and can fall back to gentler options again."""
    if store is None:
        return
    with vaultgit.file_lock(store):
        data = _read_store(store)
        if data.get("probed", {}).pop(_probed_key(key), None) is not None:
            _write_store(store, data)


def selection_id(key: str, path: Path, info: os.stat_result, *, refused: bool) -> str:
    signature = (key, str(path), refused, info.st_dev, info.st_ino, info.st_mtime_ns,
                 info.st_ctime_ns, info.st_size, info.st_nlink)
    return hashlib.sha256(repr(signature).encode()).hexdigest()


def _check_download(path: Path, store: Path | None, key: str) -> None:
    """Keep refused weights out of the usable index. A separate record keeps
    the refusal across a restart, wherever the cache is, so nothing goes looking
    for another copy until someone asks for one. It never grants permission to
    delete the file: only a copy in this installation's own cache gets a
    `discard_id`, and the library checks ownership again."""
    try:
        _validate_gguf_file(path)
    except BadGGUF as exc:
        try:
            cache = paths.install_root().resolve() / "models"
            if store is not None and not _linked(store):
                ours = (not _linked(store.parent) and store.parent.resolve() == cache
                        and path.is_relative_to(cache) and not _linked(path))
                with vaultgit.file_lock(store):
                    data = _read_store(store)
                    if not all(isinstance(data.get(k, {}), dict) for k in ("resolved", "refused")):
                        raise ValueError("Malformed model record")
                    resolved = data.get("resolved", {})
                    if resolved.get(key) == str(path):
                        del resolved[key]
                    data.setdefault("refused", {})[key] = str(path)
                    vaultgit.atomic_write(store, json.dumps(data, indent=1) + "\n")
                    if ours:
                        exc.discard_id = selection_id(key, path, path.lstat(), refused=True)
        except (OSError, ValueError, RuntimeError, TypeError):
            log.warning("Could not record the refused GGUF", exc_info=True)
        raise


def resolve_model_file(model: str, cfg, *, on_download=None, again: bool = False) -> Path:
    """The configured repo's matching quant — resolved once, then offline.

    The first resolution asks Hugging Face which file matches GGUF_QUANT and
    downloads it; the answer is recorded in the cache sidecar, and every later
    load — restart included — opens the recorded file directly, no network.

    A refused file stays the answer too, and is refused again from the disk: the
    publisher may have replaced it since, but that is a whole new download, and
    only `again` (someone asked for it) goes to look. One that passes now, under
    a newer YuriOS's check, is hers without fetching anything.
    """
    repo, quant = _repo_for(model, cfg), _quant_for(model, cfg)
    store = _store_path_for(cfg)
    record_key = f"{repo} :: {quant}"
    for group in () if again else ("resolved", "refused"):
        cached = _recorded(store, group, record_key)
        if cached is None:
            continue
        try:
            _check_download(cached, store, record_key)
        except BadGGUF:
            # A second network lookup can mask the refusal as an outage.
            raise
        except RuntimeError as e:
            if group == "refused":
                raise UnreadableRefusal(cached) from e
            log.warning("recorded GGUF %s failed validation (%s) — resolving "
                        "again from Hugging Face", cached.name, e)
            continue
        if group == "refused":
            _record(store, record_key, cached)
        return cached.resolve()
    with activity.transfer(cfg, record_key):
        try:
            from huggingface_hub import HfApi, hf_hub_download
        except ImportError as e:
            raise RuntimeError("GGUF fallback needs `pip install -e '.[llm]'`") from e

        _sweep_partials(cfg, repo)
        files = _weights(HfApi().list_repo_files(repo_id=repo, repo_type="model"))
        matches = _matching(files, quant)
        if len(matches) != 1:
            raise RuntimeError(
                f"{repo} has no unambiguous {quant} GGUF file; pick one of: "
                f"{', '.join(quant_choices(files)) or '(no single-file GGUF there)'}")
        _check_room(repo, matches[0], cfg)
        # the one slow step: whoever watches is told, and may hand back a progress
        # bar for the hub to report bytes to as they arrive
        bar = on_download(repo, matches[0]) if on_download is not None else None
        path = hf_hub_download(repo_id=repo, filename=matches[0], repo_type="model",
                               cache_dir=cfg.gguf_cache_dir or None,
                               **({"tqdm_class": bar} if bar is not None else {}))
        path = Path(path).resolve()
        _check_download(path, store, record_key)
        _record(store, record_key, path)
        return path


def _check_room(repo: str, filename: str, cfg) -> None:
    """Refuse a download the disk can't hold, before any of it is fetched.

    A file the hub has cached whole needs nothing. An interrupted one needs all
    of its room again: the hub starts every attempt at the first byte."""
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:          # a hub without it: count the whole file
        pass
    else:
        cached = try_to_load_from_cache(repo, filename, cache_dir=cfg.gguf_cache_dir or None)
        if isinstance(cached, str):
            return
    gguf_room.check_room(cache_directory(cfg), _remote_size(repo, filename),
                         filename.rsplit("/", 1)[-1])


def _concrete_key(path: Path, options: _Options) -> tuple:
    """Preflight cache key for a concrete option tuple (never the literal `auto`)."""
    return (path, options.context_length, options.gpu_layers,
            options.threads, options.flash_attn)


def preflight_pending(model: str, cfg) -> bool:
    """Would the next load of this model run the sacrificial-process preflight?

    Backs the `yurios start` heads-up: True until some run has recorded a
    passing preflight for the resolved file and the configured options."""
    try:
        store = _store_path_for(cfg)
        data = _read_store(store)
        recorded = data.get("resolved", {}).get(
            f"{_repo_for(model, cfg)} :: {_quant_for(model, cfg)}")
        if not recorded:
            return True
        path = Path(recorded)
        key = _key_for(path, cfg)
        probe_key = _concrete_key(path, _requested(path, key)) if key[2] == "auto" else key
        return _preflight_lookup(store, probe_key) is None
    except Exception:
        return False


#: A GPU backend builds its kernels the first time each shape runs, in every new
#: process (SPEC §2.4). Measured 14 Dec 2026 (Vulkan llama.cpp, RTX 5070 Ti,
#: YuriCore-9B Q8_0): 17 s of a first 2,000-token prompt, and 0.38 s once a
#: 600-token batch and a few single-token steps had run. One batch past the
#: 512-token micro-batch compiles the prompt path and the steps the decode path,
#: so that cost lands in her boot line ("loading … into memory…"), not in the
#: first reply somebody waits on.
_WARM_PROMPT_TOKENS = 600
_WARM_STEPS = 4


def _warm_up(llama, context_length: int) -> None:
    """Run her GPU kernels once, then forget it: nothing of this reaches a prompt.

    `reset()` zeroes the evaluated tokens and, for a recurrent or hybrid model
    like YuriCore, clears its memory too, so her first prompt evaluates whole
    rather than matching a prefix of this. Never fails her load: a cold first
    reply is slower, not broken."""
    n = min(_WARM_PROMPT_TOKENS, max(1, context_length - _WARM_STEPS - 8))
    started = time.monotonic()
    try:
        seed = llama.tokenize(b" warm" * (n + 8))[:n]
        llama.eval(seed)
        for _ in range(_WARM_STEPS):
            llama.eval(seed[-1:])
        llama.reset()
    except Exception:  # noqa: BLE001
        log.warning("GGUF warm-up failed; her first reply pays for it instead",
                    exc_info=True)
        with contextlib.suppress(Exception):
            llama.reset()
        return
    log.info("GGUF warm-up: %.1fs (the GPU's kernels, built once per start)",
             time.monotonic() - started)


class _LoadedModel:
    def __init__(self, path: Path, *, context_length: int, gpu_layers: int, threads: int,
                 flash_attn: bool, snapshot_bytes: int = 0):
        self.options = _Options(context_length=context_length, gpu_layers=gpu_layers,
                                threads=threads, flash_attn=flash_attn)
        self.context_length = context_length
        self.llama = _load_llama(path, self.options)
        if gpu_layers != 0:             # the CPU has nothing to build, and minutes to lose
            _warm_up(self.llama, context_length)
        _keep_prompts(self.llama, snapshot_bytes)
        self.no_think_handler = _no_think_handler(self.llama)
        self.opens_think = _opens_think(self.llama)
        self.lock = threading.Lock()
        self.closed = False             # parked out from under a stale holder
        if not _alive:
            atexit.unregister(release)  # once, however often the last one is replaced
            atexit.register(release)
        _alive.add(self)


def _keep_prompts(llama, budget: int) -> None:
    """Give her context its kept prompt states (SPEC §2.4) — where the
    library is the one `gguf_stream` knows how to hook, and has the
    per-sequence state calls they are made of."""
    if budget <= 0 or not getattr(type(llama), "prepares_prompts", False):
        return
    try:
        import llama_cpp
        if not hasattr(llama_cpp, "llama_state_seq_set_data"):
            return
        llama.snapshots = gguf_snapshots.PromptSnapshots(llama, budget_bytes=budget)
    except Exception:  # noqa: BLE001 — a turn reads her whole prompt, as it did
        log.warning("GGUF: no kept prompt states for this model", exc_info=True)


def _reads_alike(key: tuple, loaded: _LoadedModel) -> tuple:
    """What has to match for one context's state to mean the same in another:
    the options it ran with, and the very file (a path can be written over)."""
    try:
        stat = key[0].stat()
        return loaded.options, stat.st_size, stat.st_mtime_ns
    except OSError:
        return loaded.options, None, None


def _set_prompts_aside(key: tuple, loaded: _LoadedModel) -> None:
    """Before a park closes her context: hold on to the prompt it had read.
    Called with the context's lock held. Never stands in the way of the close."""
    try:
        snapshots = getattr(loaded.llama, "snapshots", None)
        if snapshots is None or not snapshots.kept:
            return
        aside = snapshots.set_aside()
        if aside.kept:
            _aside[key] = (_reads_alike(key, loaded), aside)
    except Exception:  # noqa: BLE001 — her prompt is read again, as it was
        log.warning("GGUF park: her kept prompt could not be set aside", exc_info=True)


def _take_prompts_back(key: tuple, loaded: _LoadedModel) -> None:
    """The other half: the context built after a render starts from it."""
    alike, aside = _aside.pop(key, (None, None))
    if aside is None:
        return
    snapshots = getattr(loaded.llama, "snapshots", None)
    if snapshots is None:
        return
    if alike != _reads_alike(key, loaded):
        log.info("GGUF unpark: her model came back with other options, so her "
                 "prompt is read again")
        return
    snapshots.take_back(aside)
    log.info("GGUF unpark: her prompt was kept through the render (%d tokens, %.0f MB)",
             max(len(k.tokens) for k in aside.kept),
             sum(k.size for k in aside.kept) / 1e6)


def _snapshot_bytes(cfg) -> int:
    return max(0, int(getattr(cfg, "gguf_prompt_snapshot_mb", 0) or 0)) * 1024 * 1024


def _context_length(cfg) -> int:
    return cfg.gguf_context_length or cfg.context_length or 8192


def _gpu_layers(cfg) -> int | str:
    """GGUF_N_GPU_LAYERS as the preflight key holds it: a number, or `auto`
    (also what a blank or unreadable value means — a typo must not put her on
    the CPU without a word, so it is said once in the log)."""
    text = str(getattr(cfg, "gguf_n_gpu_layers", "auto")).strip().lower()
    if text in ("", "auto"):
        return "auto"
    try:
        return int(text)
    except ValueError:
        log.warning("GGUF_N_GPU_LAYERS=%r is not a number or `auto` — using auto", text)
        return "auto"


def _key_for(path: Path, cfg) -> tuple:
    return (path, _context_length(cfg), _gpu_layers(cfg), cfg.gguf_n_threads,
            cfg.gguf_flash_attn)


def _requested(path: Path, key: tuple) -> _Options:
    """The options a key asks for, `auto` worked out for this file now."""
    layers = key[2]
    if layers == "auto":
        try:
            shape = gguf_audit.read_shape(path)
        except OSError:
            shape = None
        layers = gguf_fit.auto_layers(shape, path.stat().st_size, key[1],
                                      offload=_gpu_offload())
    return _Options(context_length=key[1], gpu_layers=int(layers), threads=key[3],
                    flash_attn=key[4])


#: llama.cpp's answer, asked for once in a process (`_gpu_offload`).
_offload: bool | None = None
#: Why that first call failed, or "". After a failure nothing in this process
#: may call llama.cpp again, which is not the same as having no GPU.
_llama_failed = ""
_offload_lock = threading.Lock()


def _gpu_offload() -> bool:
    """Whether the llama.cpp here can use a GPU at all.

    Asked once. This is the first call into llama.cpp outside the sacrificial
    process. A build this processor can't run fails inside it, on Windows as an
    `OSError`, with llama.cpp's own start-up lock still held. A second call then
    waits on that lock for good: her model said "checking it loads" and never
    finished. With the answer kept, the preflight runs next and says why. A model
    whose preflight is on record skips that, so the load asks `_llama_failed`."""
    global _offload, _llama_failed
    with _offload_lock:
        if _offload is None:
            try:
                llama_build.select()
                import llama_cpp
            except Exception:  # noqa: BLE001 — no llama.cpp yet: the load says why
                return False
            try:
                _offload = bool(llama_cpp.llama_supports_gpu_offload())
            except Exception as exc:  # noqa: BLE001 — kept: the load says why
                log.warning("GGUF: llama.cpp failed its first call", exc_info=True)
                _offload = False
                _llama_failed = (_CANT_RUN if _illegal_instruction(str(exc))
                                 else f"llama.cpp failed to start: {exc}")
        return _offload


def get_model(model: str, cfg) -> _LoadedModel:
    """Her loaded model — or `ModelNotReady` while it is still being fetched.

    A call that arrives while her weights are downloading gets told so at once,
    rather than queueing behind a 6 GB transfer it cannot see. A tick takes that
    as its answer; a turn somebody is waiting on has already waited for the
    fetch at its door, in view (`Runtime.model_ready`, SPEC §2.4)."""
    gate(model, cfg)
    return _load_model(model, cfg)


def _load_model(model: str, cfg) -> _LoadedModel:
    loaded, fresh = _load_model_locked(model, cfg)
    if fresh is not None:
        # outside the lock: saying where she landed asks nvidia-smi
        _record_placement(model, fresh[0], fresh[1])
    return loaded


def _load_model_locked(model: str, cfg) -> tuple[_LoadedModel, tuple[tuple, _Options] | None]:
    """Her model, and — when this call is the one that loaded it — its key and options."""
    started = time.monotonic()

    def left() -> float:
        return max(0.0, started + max(_PARK_WAIT_SECONDS, _park_patience) - time.monotonic())

    # Outside the cache lock: a parked render holds this gate for its whole
    # window, and a load that queues here must not freeze every other reader.
    # Cheap and advisory — the binding check is `_parked`, under the lock below.
    _load_gate.wait(left())
    path = resolve_model_file(model, cfg)
    key = _key_for(path, cfg)
    with _models_cv:
        if _ending:
            raise RuntimeError("YuriOS is stopping; not loading a model")
        _registry[key] = (model, cfg)
        loaded = _models.get(key)
        if loaded is not None:
            return loaded, None                # already resident: nothing to load
        # The park may have started while we resolved the file above — that gap
        # is a network round trip wide, and it is where the OOM lived. Building
        # the context now would put her brain back onto the card the render is
        # filling, so wait for the render to give it back, then look again.
        if _parked:
            log.info("GGUF: a load is waiting for the render to give the card "
                     "back (%s)", model)
            while _parked and left() > 0:
                _models_cv.wait(left())
            if _parked:
                log.warning("GGUF: still parked after %.0fs — loading %s anyway "
                            "(it may take VRAM the render is using)",
                            time.monotonic() - started, model)
            loaded = _models.get(key)
            if loaded is not None:
                return loaded, None            # unpark() reloaded it while we waited
        # From here to the `return` the lock is never dropped, and `park()` needs
        # it to declare itself — so no park can begin underneath this load. One
        # already waiting for the lock gets a live context to close, which is the
        # outcome the loan wants.
        # A reload after a park skips the sacrificial-process preflight:
        # this exact tuple already proved it loads, earlier this run — or in
        # any earlier run, per the sidecar record next to the weights. The
        # recorded options are the ones the probe SETTLED on, fallbacks and
        # all, so a restart goes straight to the configuration that worked.
        # Resolve `auto` against the card's free memory *now* before consulting
        # the preflight cache: caching under the literal "auto" would freeze a
        # temporary low-VRAM partial offload across every later start even when
        # the full card is free again.
        requested = _requested(path, key)
        probe_key = _concrete_key(path, requested)
        options = _probed.get(probe_key)
        store = _store_path_for(cfg, path)
        recorded = options is not None
        if options is None:
            options = _preflight_lookup(store, probe_key)
            recorded = options is not None
            if options is not None:
                _probed[probe_key] = options
                log.info("GGUF %s: preflight already proven (%s) — loading "
                         "directly", path.name, _describe_options(options))
            else:
                log.warning(
                    "GGUF %s: one-time llama.cpp preflight starting — the model "
                    "loads in a sacrificial process first, so this can take "
                    "minutes. It runs once per model and options, then never "
                    "again.", path.name)
                options = _probe_model(path, requested)
                _probed[probe_key] = options
                _preflight_mark(store, probe_key, options)
                if options != requested:
                    log.warning("GGUF %s: preflight settled on %s — recorded, "
                                "and future starts use it directly",
                                path.name, _describe_options(options))
        # The preflight on record may be another llama.cpp's: an update brings a
        # new one. So this process's first call is made here, where failing is
        # an answer, and never inside the load, where the next one would hang.
        _gpu_offload()
        if _llama_failed:
            raise RuntimeError(_llama_failed)
        try:
            loaded = _LoadedModel(path, context_length=options.context_length,
                                  gpu_layers=options.gpu_layers, threads=options.threads,
                                  flash_attn=options.flash_attn,
                                  snapshot_bytes=_snapshot_bytes(cfg))
        except Exception:
            if recorded:
                # A proven answer that no longer loads — most often a card with
                # less free than when `auto` was sized. Kept, it would fail the
                # same way at every start; forgotten, the next start probes
                # again against the card as it is then.
                log.warning("GGUF %s: the recorded preflight (%s) no longer loads — "
                            "forgotten; the next start probes again",
                            path.name, _describe_options(options))
                _probed.pop(probe_key, None)
                _preflight_forget(store, probe_key)
            raise
        _take_prompts_back(key, loaded)
        _models[key] = loaded
        return loaded, (key, options)


# ---- fetching: her weights onto the disk, where someone can watch (§2.4) ----
#
# A first GGUF is gigabytes. It used to download inside whichever call first
# needed it — usually a mind tick seconds after boot — on a thread nobody could
# see: the boot panel had already said "ready" (an in-process route has no
# server to ask), the log said nothing between the hub's HEAD request and the
# end, and every turn in the meantime queued behind a transfer it could not
# name. So a fetch is now a thing of its own: started in the background at boot
# or the moment a GGUF is saved in the picker, one per file however many
# characters share it, its progress read off the growing `.incomplete` blob,
# and every caller that arrives meanwhile told at once how far along it is.

class ModelNotReady(RuntimeError):
    """Her model is still being fetched or checked — a wait, not a fault."""


#: How often the watcher looks at the partial file, and how much has to change
#: before the log hears about it (once per 10%, not once a second per character).
_WATCH_SECONDS = 1.0
_LOG_STEP = 0.10
#: How long a failed download rests before the next caller starts it again.
#: A file that downloaded and then failed to *load* is not retried at all:
#: the same file under the same llama.cpp fails the same way, and each try is
#: minutes of sacrificial loads. It waits for a restart or a different pick.
_RETRY_SECONDS = 60.0
#: How long a transfer runs before its speed and time left are worth saying.
_SETTLE_SECONDS = 10.0

STARTING, DOWNLOADING, CHECKING, READY, FAILED = (
    "starting", "downloading", "checking", "ready", "failed")


def _human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} GB"


def _human_wait(seconds: float) -> str:
    if seconds < 90:
        return f"~{max(1, round(seconds))}s"
    if seconds < 90 * 60:
        return f"~{round(seconds / 60)} min"
    return f"~{seconds / 3600:.1f} h"


@dataclass
class BootListener:
    """A boot board follows retries only while its runtime still uses this file."""

    notify: Callable[[Fetch], None]
    wanted: Callable[[], bool]
    skip: Callable[[], None] | None = None
    # Its character moved to another model, and the board's line may be someone
    # else's by now. Moving back gets a listener of its own.
    retired: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, compare=False)

    def live(self) -> bool:
        return not self.retired and self.wanted()

    def retire(self) -> None:
        """Settle this line and hear nothing more, whatever the fetch does next."""
        with self._lock:
            if self.skip is not None and not self.retired:
                self.skip()
            self.retired = True

    def __call__(self, fetch: Fetch | None = None) -> None:
        # A live retune can arrive on the event loop while the download
        # thread is updating this same line. Serialize only this listener.
        with self._lock:
            if self.retired:
                return
            if not self.wanted():
                if self.skip is not None:
                    self.skip()
            elif fetch is not None:
                self.notify(fetch)


class Fetch:
    """One file being brought onto the disk and proven to load.

    Thread-safe: the worker thread writes it, routes and boot boards read it,
    and listeners — a character's boot board — hear every change."""

    def __init__(self, model: str, repo: str, quant: str):
        self.model, self.repo, self.quant = model, repo, quant
        self.filename = ""
        self.state = STARTING
        self.done_bytes = 0
        self.total_bytes = 0
        self.error = ""
        self.started = time.monotonic()
        self.finished: float | None = None
        self._rate_mark = (self.started, 0)
        self.rate = 0.0                      # bytes/s, smoothed
        self.since = 0.0                     # when the bytes began to move
        self.first_load = False              # the one-time preflight runs on this load
        self.retryable = True                # False once it failed loading, not fetching
        self.refused = False                 # the file arrived and was not fit to open
        self.unreadable = False              # a previous refusal couldn't be checked again
        self.discard_id = ""
        self.discarded = False               # …and the owner has deleted that copy
        self.again = False                   # someone asked for a fresh look at the hub
        self.load = False                    # somebody live needs it loaded, not just here
        self.cold = False                    # it finished without that load
        self.dismissed = False               # its failure was read and put away
        self.attempt_id = uuid.uuid4().hex   # a stale banner cannot dismiss a later failure
        self._logged = -1.0
        self._lock = threading.Lock()
        self._listeners: list = []
        # Only boot boards follow another attempt. A turn waiting on this
        # particular fetch must still finish when this attempt fails.
        self.boot_listeners: list[BootListener] = []

    def waiting(self) -> list[BootListener]:
        return [board for board in self.boot_listeners if board.live()]

    # -- reading ------------------------------------------------------------
    @property
    def active(self) -> bool:
        return self.state in (STARTING, DOWNLOADING, CHECKING)

    @property
    def ask_again(self) -> bool:
        """A failure only a person's click may answer with another download: the
        copy was refused where it is not ours to delete, or was deleted already."""
        return self.state == FAILED and (self.discarded or (self.refused and not self.discard_id))

    def line(self) -> str:
        """What a person is shown: which file, how far, how long."""
        name = self.filename or f"{self.repo}:{self.quant}"
        if self.state == STARTING:
            return f"asking Hugging Face for {name}…"
        if self.state == DOWNLOADING:
            if not self.total_bytes:
                return f"downloading {name} — {_human_bytes(self.done_bytes)} so far"
            pct = 100 * self.done_bytes / self.total_bytes
            left = ""
            # a speed off the first trickle is fiction ("893 B/s · ~1814 h"),
            # so neither it nor the wait is said until the transfer has settled
            settled = self.since and time.monotonic() - self.since >= _SETTLE_SECONDS
            if settled and self.rate > 0 and self.done_bytes < self.total_bytes:
                left = f" · {_human_wait((self.total_bytes - self.done_bytes) / self.rate)} left"
            speed = f" · {_human_bytes(self.rate)}/s" if settled and self.rate > 0 else ""
            return (f"downloading {name} — {_human_bytes(self.done_bytes)} / "
                    f"{_human_bytes(self.total_bytes)} ({pct:.0f}%){speed}{left}")
        if self.state == CHECKING:
            return (f"{name} downloaded — checking it loads (first time only, can take minutes)…"
                    if self.first_load else f"loading {name} into memory…")
        if self.state == READY:
            where = placement(self.model)
            return f"{name} ready · {where.detail}" if where is not None else f"{name} ready"
        if self.discarded:
            return f"{name} was discarded. Download it again, or choose another model."
        return f"{name} failed: {self.error}"

    def snapshot(self) -> dict:
        with self._lock:
            retryable = self.state == FAILED and self.retryable
            after = (max(0, math.ceil(self.finished + _RETRY_SECONDS - time.monotonic()))
                     if retryable and self.finished is not None else 0)
            return {"model": self.model, "repo": self.repo, "quant": self.quant,
                    "filename": self.filename, "state": self.state,
                    "done_bytes": self.done_bytes, "total_bytes": self.total_bytes,
                    "retryable": retryable, "retry_after": after,
                    "refused": self.refused, "unreadable": self.unreadable,
                    "dismissed": self.dismissed,
                    "discard_id": self.discard_id, "discarded": self.discarded,
                    "ask_again": self.ask_again,
                    "attempt_id": self.attempt_id,
                    "rate": round(self.rate), "error": self.error,
                    "detail": self.line()}

    # -- writing ------------------------------------------------------------
    def listen(self, listener) -> None:
        """`listener(fetch)` on every change — and once now, with where it is."""
        with self._lock:
            self._listeners.append(listener)
        self._tell(listener)

    def unlisten(self, listener) -> None:
        """Stop telling `listener`. A fetch outlives every turn that waits on
        it, so a waiter that leaves takes its listener with it."""
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _tell(self, listener) -> None:
        try:
            listener(self)
        except Exception:  # a listener's fault is never the fetch's
            log.exception("GGUF fetch listener failed")

    def _changed(self) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            self._tell(listener)

    def move(self, state: str, *, error: str = "") -> None:
        with self._lock:
            self.state, self.error = state, error
            if state in (READY, FAILED):
                self.finished = time.monotonic()
        (log.warning if state == FAILED else log.info)("boot: her model · %s", self.line())
        self._changed()

    def progress(self, done: int) -> None:
        now = time.monotonic()
        with self._lock:
            if done <= self.done_bytes:
                return
            if not self.since:
                self.since = now
            mark_t, mark_b = self._rate_mark
            if now - mark_t >= 3.0:          # bursts of ~64 MB: average over a few
                fresh = (done - mark_b) / (now - mark_t)
                self.rate = fresh if not self.rate else 0.5 * self.rate + 0.5 * fresh
                self._rate_mark = (now, done)
            self.done_bytes = done
            fraction = done / self.total_bytes if self.total_bytes else 0.0
            say = self.total_bytes and fraction - self._logged >= _LOG_STEP
            if say:
                self._logged = fraction
        if say:
            log.info("boot: her model · %s", self.line())
        self._changed()


_fetches: dict[tuple, Fetch] = {}
_fetches_lock = threading.Lock()


def _fetch_key(model: str, cfg) -> tuple:
    return (_repo_for(model, cfg), _quant_for(model, cfg), str(cache_directory(cfg)))


def downloaded(model: str, cfg) -> bool:
    """Is this model's file already on disk, as a past run recorded it? No network."""
    try:
        recorded = _read_store(_store_path_for(cfg)).get("resolved", {}).get(
            f"{_repo_for(model, cfg)} :: {_quant_for(model, cfg)}")
    except Exception:
        return False
    return bool(recorded) and Path(recorded).is_file()


def fetch_for(model: str, cfg) -> Fetch | None:
    """The fetch this model's file has had in this process, if any."""
    try:
        key = _fetch_key(model, cfg)
    except ValueError:
        return None
    with _fetches_lock:
        return _fetches.get(key)


def fetches() -> list[Fetch]:
    with _fetches_lock:
        return list(_fetches.values())


def _linked(path: Path) -> bool:
    """Links and Windows junctions inside a shared cache are not ours to clean."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _partials(cfg, repo: str) -> dict[Path, int]:
    """The `.incomplete` blobs in the repo's hub-cache folder, and their sizes."""
    if not _REPO_ID.fullmatch(repo):
        return {}
    blobs = cache_directory(cfg) / f"models--{repo.replace('/', '--')}" / "blobs"
    if _linked(blobs.parent) or _linked(blobs):
        return {}
    found = {}
    for path in blobs.glob("*.incomplete"):
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and not _linked(path):
                found[path] = info.st_size
        except OSError:                      # moved into place as we looked
            continue
    return found


#: A partial as the hub names it: the blob's etag, then a tag unique to the attempt.
_PARTIAL_NAME = re.compile(r"(?P<etag>[0-9a-f]+)\.[0-9a-f]{8}\.incomplete")


def _abandoned(cfg, repo: str) -> Iterator[tuple[Path, int]]:
    """What a killed download of this repo left behind, each with its lock held.

    The hub writes each attempt to a name of its own and deletes it when the
    attempt fails, so only a process that died mid-transfer leaves one: gigabytes
    that no later attempt can use. The hub holds the blob's lock while it writes,
    so a partial whose lock is free has no writer. One still being written, by us
    or by another program sharing the cache, is left alone."""
    try:
        from filelock import Timeout
        from huggingface_hub.utils import WeakFileLock
    except ImportError:
        return
    for path, size in _partials(cfg, repo).items():
        named = _PARTIAL_NAME.fullmatch(path.name)
        if named is None:
            continue
        locks = cache_directory(cfg) / ".locks" / path.parent.parent.name
        lock = locks / f"{named['etag']}.lock"
        if any(_linked(p) for p in (locks.parent, locks, lock)):
            continue
        try:
            locks.mkdir(parents=True, exist_ok=True)
            with WeakFileLock(lock, timeout=0.1):
                if any(_linked(p) for p in (path.parent.parent, path.parent, path)):
                    continue
                yield path, size
        except (Timeout, OSError) as e:
            log.debug("left the partial download %s in place: %s", path.name, e)


def _sweep_partials(cfg, repo: str) -> None:
    """Remove them, before a new attempt needs the room."""
    for path, _ in _abandoned(cfg, repo):
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            log.debug("left the partial download %s in place: %s", path.name, e)
        else:
            log.info("removed an abandoned partial download: %s", path.name)


def abandoned_bytes(cfg, repo: str) -> int:
    """The room the next download of this repo frees before it starts."""
    return sum(size for _, size in _abandoned(cfg, repo))


def _progress_bar(fetch: Fetch) -> type:
    """A stand-in for tqdm that tells `fetch` what the hub reports.

    The partial file alone lags: xet assembles it in ~64 MB bursts, so the
    first minute of a download read "0 B" while 4 MB/s was arriving. Handed
    as `tqdm_class`, this hears both counts — bytes received off the network
    (`update_transfer`, continuous) and bytes written (`update`) — and the
    fetch shows whichever is further along. huggingface_hub gives a class
    that is not its own tqdm only the keyword arguments, and calls only
    these methods (utils/_xet_progress_reporting.py, file_download.http_get)."""

    class Bar:
        def __init__(self, *args, total=None, initial=0, **kwargs):
            self.total, self.n, self.received = total, int(initial or 0), 0

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> bool:
            return False

        def update(self, n=1) -> None:
            self.n += n or 0
            fetch.progress(self.n)

        def update_transfer(self, n=1) -> None:
            self.received += n or 0
            fetch.progress(self.received)

        def set_postfix_str(self, *args, **kwargs) -> None:
            pass

        set_transfer_postfix_str = set_postfix_str

        def refresh(self, *args, **kwargs) -> None:
            pass

        def close(self) -> None:
            pass

    return Bar


def _remote_size(repo: str, filename: str) -> int:
    try:
        from huggingface_hub import HfApi
        info = HfApi().get_paths_info(repo, [filename], repo_type="model")
        return int(getattr(info[0], "size", 0) or 0) if info else 0
    except Exception:  # a size is nice to have; the download does not need it
        return 0


class StaleDownload(ValueError):
    """A download control no longer names the attempt it would replace."""


def choose_download(model: str, cfg) -> Fetch | None:
    """An explicit picker choice can bring back a model after a discard."""
    prior = fetch_for(model, cfg)
    if prior is not None and prior.discarded:
        return ensure_downloaded(model, cfg, warm=False, recovered=prior)
    return ensure_downloaded(model, cfg, warm=False)


def ensure_downloaded(model: str, cfg, *, listener=None, warm: bool = True,
                      recovered: Fetch | None = None, again: bool = False,
                      request_id: str | None = None) -> Fetch | None:
    """Start fetching this model in the background unless it is under way.

    Returns the fetch to watch, or None when the file is already on disk and
    `warm` is off. With `warm`, a finished download is also loaded once —
    the one-time preflight — so "ready" means she can answer, not merely that
    a file exists. Any number of characters sharing one file share one fetch,
    and one that finished with nobody waiting is taken up again here to load it.
    A confirmed discard or verified replacement may supersede the exact
    failed attempt in `recovered` without waiting for a normal retry.

    The download endpoint passes the attempt ID from the control, or "" for
    a first request. Internal callers (boot, model selection, turns and ticks)
    use None. Check the ID under the lock that starts the replacement.
    """
    if not model.startswith("gguf/"):
        return None
    key = _fetch_key(model, cfg)
    following = []
    with _fetches_lock:
        fetch = _fetches.get(key)
        rested = (fetch is not None and fetch.state == FAILED and fetch.retryable
                  and fetch.finished is not None
                  and time.monotonic() - fetch.finished >= _RETRY_SECONDS)
        replaced = recovered is not None and recovered is fetch and fetch.state == FAILED
        if request_id is not None:
            if request_id and (fetch is None or fetch.attempt_id != request_id
                               or fetch.state != FAILED or fetch.model != model):
                raise StaleDownload
            if (rested and not request_id) or (fetch is not None and fetch.discarded and not replaced):
                raise StaleDownload
        # Read under this lock, where `_run_fetch` settles it: a listener that
        # arrives as a download ends is never told "ready" for an unloaded file.
        cold = warm and fetch is not None and fetch.cold
        fresh = fetch is None or rested or replaced or cold
        if fresh:
            if fetch is not None:
                following = fetch.waiting()
                # A retry from the switchboard is still a boot download when
                # a character is waiting for the file to load.
                warm = warm or bool(following)
            if not warm and not replaced and downloaded(model, cfg):
                return None
            fetch = Fetch(model, key[0], key[1])
            fetch.again = again
            fetch.boot_listeners.extend(following)
            _fetches[key] = fetch
        assert fetch is not None                 # `fresh` made one where there was none
        fetch.load = fetch.load or warm
        if warm and listener is not None:
            fetch.boot_listeners.append(listener if isinstance(listener, BootListener)
                                        else BootListener(listener, lambda: True))
    for board in following:
        fetch.listen(board)
    if listener is not None:
        fetch.listen(listener)
    if fresh:
        threading.Thread(target=_run_fetch, args=(fetch, model, cfg), daemon=True,
                         name=f"gguf-fetch-{key[0]}").start()
    return fetch


def reused(model: str, cfg) -> None:
    """A verified local file supersedes a failed transfer immediately. Wake
    only the boards still waiting for it. A library-only choice stays cold."""
    key = _fetch_key(model, cfg)
    with _fetches_lock:
        fetch = _fetches.get(key)
        if fetch is None or fetch.state != FAILED:
            return
        if not fetch.waiting():
            ready = Fetch(model, key[0], key[1])
            ready.cold = True
            ready.move(READY)
            _fetches[key] = ready
            return
    ensure_downloaded(model, cfg, warm=False, recovered=fetch)


def discarded(model: str, repo: str, quant: str, previous: Fetch | None = None) -> Fetch:
    """What stands in for a refused fetch once its copy is deleted, while a
    character or the saved settings still name the model. Without it the next
    message found no fetch and no file, and downloaded gigabytes inside the turn.
    Called with `_fetches_lock` held; tell its boards after releasing that."""
    gone = Fetch(model, repo, quant)
    gone.discarded, gone.retryable = True, False
    gone.state, gone.finished = FAILED, time.monotonic()
    gone.error = "its refused copy was discarded"
    if previous is not None:
        gone.filename = previous.filename
        gone.boot_listeners.extend(previous.waiting())
    return gone


def _run_fetch(fetch: Fetch, model: str, cfg) -> None:
    stop = threading.Event()
    others: set[Path] = set()                # partials that are not this attempt's

    def watch() -> None:
        # Read off the disk, so it holds whatever transport the hub chose:
        # plain HTTP, or xet's bursts of whole chunks.
        while not stop.wait(_WATCH_SECONDS):
            fetch.progress(max((size for path, size in _partials(cfg, fetch.repo).items()
                                if path not in others), default=0))

    def on_download(repo: str, filename: str):
        others.update(_partials(cfg, repo))
        fetch.filename = filename.rsplit("/", 1)[-1]
        fetch.total_bytes = _remote_size(repo, filename)
        fetch.move(DOWNLOADING)
        threading.Thread(target=watch, daemon=True, name=f"gguf-watch-{repo}").start()
        return _progress_bar(fetch)

    try:
        resolve_model_file(model, cfg, on_download=on_download,
                           **({"again": True} if fetch.again else {}))
        stop.set()
        # the name stays the hub's: the resolved path is a content-addressed
        # blob (`bbd8f4db…`), which is what the boot line said on 1 Dec
        if fetch.total_bytes:
            fetch.progress(fetch.total_bytes)
        # Whoever needs it now decides, not whoever started it: a character that
        # switched onto this file midway still gets the check (§31.4).
        with _fetches_lock:
            fetch.cold = not (fetch.load and (not fetch.boot_listeners or fetch.waiting()))
        if not fetch.cold:
            fetch.first_load = preflight_pending(model, cfg)
            fetch.move(CHECKING)
            fetch.retryable = False          # from here a failure is the file's, not the wire's
            _load_model(model, cfg)
        fetch.move(READY)
    except Exception as e:  # noqa: BLE001 — told to every watcher, never raised
        stop.set()
        log.exception("GGUF fetch of %s failed", model)
        if isinstance(e, BadGGUF):           # the cached file would only be refused again
            fetch.retryable, fetch.refused = False, True
            fetch.unreadable = isinstance(e, UnreadableRefusal)
            fetch.discard_id = e.discard_id
        fetch.move(FAILED, error=(e.reason if isinstance(e, BadGGUF) else str(e))[:300])


def gate(model: str, cfg) -> None:
    """Raise `ModelNotReady` while this model's fetch is under way (or resting
    after a failure); return when there is none, or it is done."""
    fetch = fetch_for(model, cfg)
    if fetch is None or fetch.state == READY:
        return
    if fetch.active:
        raise ModelNotReady(f"her model isn't ready yet — {fetch.line()}")
    if fetch.discarded:
        raise ModelNotReady("her model isn't here: its copy didn't pass the safety check and was "
                            "discarded — download it again from the switchboard, or choose another")
    if fetch.refused:
        raise ModelNotReady(f"her model didn't pass its safety check ({fetch.error}) — replace it "
                            f"from the switchboard, or choose another")
    if fetch.state == FAILED and not fetch.retryable:
        raise ModelNotReady(f"her model failed to load ({fetch.error}) — not retried "
                            f"until a restart or another model is picked")
    if fetch.state == FAILED:
        retry = ensure_downloaded(model, cfg)        # after its rest, a new attempt
        if retry is not None and retry.active:
            raise ModelNotReady(f"her model isn't ready yet — {retry.line()}")
        raise ModelNotReady(f"her model's download failed ({fetch.error}) — "
                            f"trying again within {_RETRY_SECONDS:.0f}s")


# ---- parking: lend the LLM's VRAM to a local render, then take it back -------

def resident_count() -> int:
    """How many llama contexts this process is holding right now."""
    with _models_lock:
        return len(_models)


def park(*, patience_s: float = 0.0) -> list[tuple[str, object]]:
    """Close every resident llama context so the card belongs to the camera.

    The in-process half of world/vram.py's loan: LM Studio models are evicted
    over HTTP, these are closed here. The load gate drops FIRST and stays down
    for the whole render window, so no completion — a turn that slipped the
    ParkGate, a mind tick — can start loading her brain back onto the card the
    render is filling. Each context's own lock waits out a generation already
    in flight before its weights are freed.

    `patience_s` is how long a render on this machine may take: a load that
    slipped the ParkGate waits at least that long before it goes ahead.

    Returns the (model, cfg) registrations `unpark()` reloads. Never raises:
    a context that will not close cleanly is dropped all the same, and the
    render keeps its offload fallback.
    """
    global _parked, _park_patience
    _park_patience = max(_PARK_WAIT_SECONDS, patience_s)
    _load_gate.clear()
    with _models_cv:
        # Declared under the lock, so a load that is mid-decision either sees it
        # and waits, or holds the lock and finishes — never both. Taking the
        # snapshot in the same critical section is what closes the old race: a
        # context built between "the gate shut" and "the snapshot" no longer
        # exists to be missed.
        _parked = True
        snapshot = list(_models.items())
        _models.clear()
    for provider in list(_providers):
        provider._loaded = None
    handles = []
    for key, loaded in snapshot:
        try:
            with loaded.lock:            # wait out an in-flight completion
                loaded.closed = True     # stale holders reload instead of crashing
                _set_prompts_aside(key, loaded)
                close = getattr(loaded.llama, "close", None)
                if callable(close):
                    close()
                loaded.llama = None
        except Exception as e:
            log.warning("GGUF park: %s would not close cleanly (%s)", key[0].name, e)
        handle = _registry.get(key)
        if handle is not None:
            handles.append(handle)
    gc.collect()
    try:                                 # release torch's cached blocks too;
        import torch                     # never required — best effort only
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass
    trim_heap()                          # the host side of a closed context
    if handles:
        log.info("GGUF park: closed %d context(s) — the card belongs to the "
                 "camera for one render", len(handles))
    return handles


def release(*, timeout: float = 5.0) -> bool:
    """Free every context, for a process about to end (SPEC §2.4).

    llama.cpp's Metal backend cleans up in a C exit handler and aborts there if a
    model still holds memory (`GGML_ASSERT([rsets->data count] == 0)`). A SIGTERM
    never runs that handler; an ordinary exit does, so every restart from House
    settings with her model loaded ended in SIGABRT and was filed as a crash.

    True when nothing is left. False when a load or a generation would not let go
    within `timeout`: the caller must then leave without the C handlers. No model
    loads after this is called.
    """
    global _ending
    deadline = time.monotonic() + timeout
    if not _models_lock.acquire(timeout=timeout):
        return False                    # a load is under way, with the lock held
    try:
        _ending = True
        held = {*_alive, *_models.values()}
        _models.clear()
        _aside.clear()
    finally:
        _models_lock.release()
    done = True
    for loaded in held:
        if not loaded.lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            done = False
            continue
        try:
            loaded.closed = True
            close = getattr(loaded.llama, "close", None)
            if callable(close):
                close()
            loaded.llama = None
        except Exception:  # noqa: BLE001 — the caller leaves the hard way instead
            log.warning("GGUF: a model would not close at exit", exc_info=True)
            done = False
        finally:
            loaded.lock.release()
    return done


def unpark(handles: list[tuple[str, object]]) -> None:
    """Bring her brain back after the render: reopen the door, reload what
    `park()` closed. Best-effort like the LM Studio mirror — a context that
    will not reload drops its cached preflight, so the next turn re-probes and
    can fall back to fewer GPU layers; the gate opens either way, so a failed
    restore never leaves her mute."""
    global _parked
    with _models_cv:
        _parked = False
        _models_cv.notify_all()      # release the loads queued in `get_model`
    _load_gate.set()
    for model, cfg in handles:
        try:
            get_model(model, cfg)
            log.info("GGUF unpark: %s is resident again", model)
        except Exception as e:
            log.warning("GGUF unpark: %s would not reload (%s) — the next turn "
                        "retries with a fresh preflight", model, e)
            try:
                path = resolve_model_file(model, cfg)
                key = _key_for(path, cfg)
                probe_key = _concrete_key(path, _requested(path, key))
                store = _store_path_for(cfg, path)
                for k in (key, probe_key):
                    _probed.pop(k, None)
                    _preflight_forget(store, k)
            except Exception:
                pass
    # What no reload claimed is memory held for a model that did not come back.
    _aside.clear()


def _without_thinking(messages: list[dict]) -> list[dict]:
    if messages and messages[0].get("role") == "system":
        return [{**messages[0], "content": messages[0]["content"] + "\n/no_think"},
                *messages[1:]]
    return messages


def _llama_response_format(response_format: dict | None) -> dict | None:
    """Translate OpenAI JSON Schema into llama-cpp-python's JSON grammar shape."""
    if response_format is None or response_format.get("type") != "json_schema":
        return response_format
    wrapper = response_format.get("json_schema")
    schema = wrapper.get("schema") if isinstance(wrapper, dict) else None
    if not isinstance(schema, dict):
        raise ValueError("json_schema response format requires a schema object")
    return {"type": "json_object", "schema": schema}


def _stream_content(chunk: dict) -> str:
    choices = chunk.get("choices") or []
    if not choices:
        return ""
    delta = choices[0].get("delta") or {}
    return delta.get("content") or ""


async def _acquire_current(provider) -> _LoadedModel:
    """The resident context with its lock held, riding out a mid-park swap.

    The gap between `_load()` and `lock.acquire()` is exactly where a park can
    close the context under us: take the lock, and if the model died on the way
    in, let it go and load again — the reload queues at the load gate until the
    render gives her brain back, then returns a live context.
    """
    while True:
        loaded = await asyncio.to_thread(provider._load)
        await _take(loaded.lock)
        if not loaded.closed:
            return loaded
        loaded.lock.release()


class _Claim:
    """Who ends up holding a lock taken on a worker thread for a caller."""

    def __init__(self) -> None:
        self.settle = threading.Lock()
        self.taken = False
        self.abandoned = False


def _hears_a_cancel(loaded, cancelled) -> None:
    """Have the context ask `cancelled` while it reads a prompt (gguf_stream).
    Only under `loaded.lock`, and taken off again before that is released."""
    llama = getattr(loaded, "llama", None)
    if llama is not None:
        llama.given_up = cancelled


async def _take(lock) -> None:
    """`lock.acquire()` on a worker thread, safe to cancel.

    Cancelling an awaited `to_thread` stops the waiting, not the thread: left
    alone, it takes the lock the moment the holder lets go — usually the last
    call's worker finishing its token after giving way — with nobody left to
    hand it back, and every later call on the model waits forever. A person
    arriving cancels exactly such a waiting call (SPEC §2.6), and so does Stop.
    So the thread and the caller settle it between them: whichever of them is
    second to know releases it."""
    claim = _Claim()

    def take() -> None:
        lock.acquire()
        with claim.settle:
            if claim.abandoned:
                lock.release()
            else:
                claim.taken = True

    try:
        await asyncio.to_thread(take)
    except BaseException:
        with claim.settle:
            claim.abandoned = True
            if claim.taken:             # taken, but the caller was cancelled first
                lock.release()
        raise


def _safe_put(loop: asyncio.AbstractEventLoop,
              queue: asyncio.Queue[tuple[str, object]],
              item: tuple[str, object]) -> None:
    try:
        loop.call_soon_threadsafe(queue.put_nowait, item)
    except RuntimeError:
        pass


class GGUFChatModel:
    def __init__(self, model: str, cfg, *, temperature: float, meter=None):
        self.model = model
        self._cfg = cfg
        self.temperature = temperature
        self.meter = meter
        self._loaded: _LoadedModel | None = None
        self.thinking = cfg.chat_thinking
        _providers.add(self)

    @property
    def context_limit(self) -> int:
        """The requested window before load; the preflighted window after it."""
        return self._loaded.context_length if self._loaded else _context_length(self._cfg)

    def _load(self) -> _LoadedModel:
        if self._loaded is None or self._loaded.closed:
            self._loaded = get_model(self.model, self._cfg)
        return self._loaded

    async def stream(self, messages: list[dict], **params) -> AsyncIterator[str]:
        async with inference_admission().slot(CHAT_PRIORITY):
            activity.check(self._cfg, params.get("activity_purpose", "autonomy"))
            loaded = await _acquire_current(self)
            try:
                handler = getattr(loaded, "no_think_handler", None)
                # a call may ask for none (a spoken reply, SPEC §2.4)
                thinking = bool(params.get("thinking", self.thinking))
                use_no_think = not thinking and handler is not None
                send_messages = (
                    _without_thinking(messages)
                    if not thinking and not use_no_think else messages
                )
                if self.meter is not None:
                    self.meter.note_prompt(send_messages)
                set_limit = getattr(self.meter, "set_limit", None)
                if callable(set_limit):
                    set_limit(loaded.context_length, "direct gguf")
                max_tokens = asked = params.get("max_tokens", 1024)
                room = getattr(self.meter, "reply_room", None)
                if callable(room):
                    # llama.cpp trims an oversized ask itself; asking for what fits
                    # keeps the tally's "whole N-token budget" honest (usage.py).
                    max_tokens = room(max_tokens)
                args = {"messages": send_messages,
                        "temperature": params.get("temperature", self.temperature),
                        "max_tokens": max_tokens,
                        "repeat_penalty": params.get("repeat_penalty", 1.0),
                        "stream": True}
                # Where her prompt comes back turn after turn (SPEC §2.1): the
                # context starts from there, not from her first word (§2.4).
                head = send_messages[0] if send_messages else {}
                system = (head.get("content") if head.get("role") == "system"
                          and isinstance(head.get("content"), str) else None)
                cache_points = tuple(params.get("cache_points") or ())
                tally = StreamTally(max_tokens, window_bound=max_tokens < asked)
                loop = asyncio.get_running_loop()
                queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
                cancel = threading.Event()
            except BaseException:
                loaded.lock.release()
                raise

            # Ownership of `loaded.lock` moves to the worker thread from here:
            # if the caller closes or cancels mid-decode, the lock stays held
            # until C++ llama_decode finishes its current token and the iterator
            # closes, so a second turn can never race on the same llama_context.
            def _worker() -> None:
                response = None
                snapshots = getattr(loaded.llama, "snapshots", None)
                stats = params.get("prompt_stats")
                try:
                    if stats is not None:
                        loaded.llama.prompt_stats = stats
                    _hears_a_cancel(loaded, cancel.is_set)
                    if snapshots is not None:
                        snapshots.plan(system, cache_points)
                    response = (handler(llama=loaded.llama, **args)
                                if use_no_think
                                else loaded.llama.create_chat_completion(**args))
                    for chunk in response:
                        if cancel.is_set():
                            break
                        _safe_put(loop, queue, ("chunk", chunk))
                except BaseException as exc:
                    if not cancel.is_set():
                        _safe_put(loop, queue, ("error", exc))
                finally:
                    if stats is not None:
                        loaded.llama.prompt_stats = None
                    _hears_a_cancel(loaded, None)
                    if snapshots is not None:
                        snapshots.plan(None)     # a call that never reached it
                    close = getattr(response, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:
                            pass
                    loaded.lock.release()
                    _safe_put(loop, queue, ("done", None))

            try:
                threading.Thread(target=_worker, daemon=True,
                                 name="gguf-chat").start()
            except BaseException:
                loaded.lock.release()
                raise

            spend = SPEND.get()               # read here: a close runs elsewhere
            try:
                if not use_no_think and getattr(loaded, "opens_think", False):
                    # the prompt opened her reasoning block; the reader
                    # downstream sees it whole, as an inline server sends it
                    yield "<think>\n"
                while True:
                    kind, payload = await queue.get()
                    if kind == "done":
                        break
                    if kind == "error":
                        assert isinstance(payload, BaseException)
                        raise payload
                    assert isinstance(payload, dict)
                    text = _stream_content(payload)
                    tally.note(payload, text)
                    if text:
                        yield text
                tally.settle()                # why, if that was nothing (usage.py)
            finally:
                cancel.set()
                if spend is not None:
                    tally.charge(spend, send_messages, local=True)


    async def read_ahead(self, messages: list[dict], *,
                         cache_points: tuple[int, ...] = (),
                         spare: bool = False, **params) -> bool:
        """Her next prompt's kept part, read while nobody waits (SPEC §2.4).

        The turn's own path up to generation — the same template, the same
        tokens — so what is kept is what the turn will ask for. Gives way to
        any chat call, between batches."""
        gate = inference_admission()
        return await gate.gives_way(
            lambda: self._read_ahead(messages, tuple(cache_points), spare, params),
            idle=True)

    async def _read_ahead(self, messages: list[dict], cache_points: tuple[int, ...],
                          spare: bool, params: dict) -> bool:
        async with inference_admission().slot(IDLE_PRIORITY):
            loaded = await _acquire_current(self)
            cancel = threading.Event()

            def run() -> bool:
                try:
                    llama = loaded.llama
                    snapshots = getattr(llama, "snapshots", None)
                    if snapshots is None or cancel.is_set() or (spare and snapshots.kept):
                        return False
                    thinking = bool(params.get("thinking", self.thinking))
                    handler = None if thinking else getattr(loaded, "no_think_handler", None)
                    sent = messages if thinking or handler is not None \
                        else _without_thinking(messages)
                    args = {"messages": sent, "max_tokens": 1, "stream": True}
                    before = snapshots.read
                    snapshots.plan(sent[0]["content"], cache_points, ahead=cancel.is_set)
                    try:
                        response = (handler(llama=llama, **args) if handler is not None
                                    else llama.create_chat_completion(**args))
                        for _chunk in response:
                            pass
                    finally:
                        snapshots.plan(None)
                    return snapshots.read > before
                finally:
                    loaded.lock.release()

            try:
                # The lock is run()'s from here, as in `complete_detailed`.
                worker = asyncio.get_running_loop().run_in_executor(None, run)
            except BaseException:
                loaded.lock.release()
                raise
            try:
                return await asyncio.shield(worker)
            except BaseException:
                cancel.set()
                worker.add_done_callback(lambda f: None if f.cancelled() else f.exception())
                raise


class GGUFUtilityModel:
    def __init__(self, model: str, cfg, *, max_tokens: int, thinking: bool):
        self.model = model
        self._cfg = cfg
        self.max_tokens = max_tokens
        self.thinking = thinking
        #: Temperature and the truncation around it, when a call names none —
        #: YuriCore's card's, or 0.2 and llama.cpp's own (SPEC §2.4).
        # GGUF_REPO can name a different model from LM Studio's route.
        resolved = getattr(cfg, "gguf_repo", "") and _repo_for(model, cfg)
        self.sampling = utility_sampling(resolved or model)
        self._loaded: _LoadedModel | None = None
        _providers.add(self)

    def _load(self) -> _LoadedModel:
        if self._loaded is None or self._loaded.closed:
            self._loaded = get_model(self.model, self._cfg)
        return self._loaded

    async def complete(self, messages: list[dict], **params) -> str:
        """The answer alone, as `LiteLLMUtilityModel.complete` gives it
        (SPEC §2.4): the reasoning pass is `complete_detailed`'s to keep."""
        text, _meta = await self.complete_detailed(messages, **params)
        return answer_of(text)

    async def complete_detailed(self, messages: list[dict], **params) -> tuple[str, dict]:
        async with inference_admission().slot(UTILITY_PRIORITY):
            activity.check(self._cfg, "autonomy" if activity.autonomous.get() else "summaries")
            loaded = await _acquire_current(self)
            try:
                # Per-call override, like the LiteLLM route's: DREAM's research
                # loop wants no reasoning pass for the line naming its next search
                # and the full one for the report it writes at the end.
                thinking = bool(params.get("thinking", self.thinking))
                handler = getattr(loaded, "no_think_handler", None)
                use_no_think = not thinking and handler is not None
                send_messages = (
                    _without_thinking(messages)
                    if not thinking and not use_no_think else messages
                )
                response_format = _llama_response_format(params.get("response_format"))
                opens_think = bool(getattr(loaded, "opens_think", False))
                if response_format is not None and thinking and opens_think:
                    # A prompt that already opened `<think>\n` fights a JSON
                    # GBNF grammar starting at `{`: the grammar forbids closing
                    # `</think>` and forces JSON inside the reasoning block.
                    # Drop the grammar just like LiteLLMUtilityModel's
                    # `format_costs_thought` policy; every caller parses JSON
                    # after stripping `<think>…</think>`.
                    log.debug("GGUF %s: omitting response_format while "
                              "prompt-opened thinking is on", self.model)
                    response_format = None
                args = {
                    "messages": send_messages,
                    **sampling_params(self.sampling, params),
                    "max_tokens": params.get("max_tokens", self.max_tokens),
                    "repeat_penalty": params.get("repeat_penalty", 1.0),
                    "stream": True,
                    "response_format": response_format,
                }
                cancel = threading.Event()
            except BaseException:
                loaded.lock.release()
                raise

            # Stream token-by-token inside the worker so a YieldedToChat
            # cancellation aborts on the next token (~10 ms) instead of burning
            # up to max_tokens, while holding `loaded.lock` until C++ finishes.
            def run() -> tuple[str, dict]:
                raw = None
                try:
                    if cancel.is_set():
                        return "", {}
                    _hears_a_cancel(loaded, cancel.is_set)
                    raw = (handler(llama=loaded.llama, **args)
                           if use_no_think
                           else loaded.llama.create_chat_completion(**args))
                    if isinstance(raw, dict):
                        choices = raw.get("choices") or []
                        message = choices[0].get("message") if choices else {}
                        usage = raw.get("usage") or {}
                        content = (message or {}).get("content") or ""
                        return content, {
                            "finish_reason": (choices[0].get("finish_reason") if choices else "") or "",
                            "prompt_tokens": usage.get("prompt_tokens", 0) or 0,
                            "completion_tokens": usage.get("completion_tokens", 0) or 0,
                            "total_tokens": usage.get("total_tokens", 0) or 0,
                            "reasoning_tokens": 0,
                        }
                    parts: list[str] = []
                    finish_reason = ""
                    prompt_tokens = completion_tokens = total_tokens = 0
                    for chunk in raw:
                        if cancel.is_set():
                            break
                        choices = chunk.get("choices") or []
                        if choices:
                            choice = choices[0]
                            finish_reason = choice.get("finish_reason") or finish_reason
                            delta = choice.get("delta") or {}
                            piece = delta.get("content") or ""
                            if piece:
                                parts.append(piece)
                                completion_tokens += 1
                        usage = chunk.get("usage")
                        if isinstance(usage, dict):
                            prompt_tokens = usage.get("prompt_tokens", 0) or prompt_tokens
                            completion_tokens = usage.get("completion_tokens", 0) or completion_tokens
                            total_tokens = usage.get("total_tokens", 0) or total_tokens
                    return "".join(parts), {
                        "finish_reason": finish_reason,
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": total_tokens or (prompt_tokens + completion_tokens),
                        "reasoning_tokens": 0,
                    }
                except GivenUp:
                    return "", {}               # nobody is left to read it
                finally:
                    _hears_a_cancel(loaded, None)
                    close = getattr(raw, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:
                            pass
                    loaded.lock.release()

            try:
                # The lock already belongs to run(). If the executor is full,
                # cancelling its queued future would skip even its finally.
                worker = asyncio.get_running_loop().run_in_executor(
                    None, contextvars.copy_context().run, run)
            except BaseException:
                loaded.lock.release()
                raise
            spend = SPEND.get()
            try:
                content, meta = await asyncio.shield(worker)
                if spend is not None:
                    spend.note(send_messages, content,
                               prompt_tokens=meta.get("prompt_tokens", 0),
                               completion_tokens=meta.get("completion_tokens", 0),
                               local=True)
            except BaseException:
                if spend is not None:
                    spend.note(send_messages, local=True)
                cancel.set()
                worker.add_done_callback(lambda f: None if f.cancelled() else f.exception())
                raise
            if not use_no_think and opens_think:
                content = _with_open_think(
                    content, cut_off=thinking and meta["finish_reason"] == "length")
            return content, meta


if __name__ == "__main__":
    raise SystemExit(_probe_main(sys.argv[1:]))
