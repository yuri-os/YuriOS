"""Bounded subprocess seam for untrusted image/PDF parsing (SPEC §11.6).

The parent never unpickles worker output. A private scratch directory carries
raw input and a size-bounded JSON result; stdout/stderr cannot fill host RAM.
Async callers use a worker thread, just as they do for the surrounding disk IO.
"""
from __future__ import annotations

import base64
import ctypes
import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

MAX_INPUT_BYTES = 50_000_000
MAX_RESULT_BYTES = 64 * 1024 * 1024
WALL_TIMEOUT = 20
MEMORY_BYTES = 1536 * 1024 * 1024
WATCH_INTERVAL = 0.02            # macOS only: how often the parser's memory is read
_slots = threading.BoundedSemaphore(2)


class ParseRejected(ValueError):
    """The parser refused the file or exceeded its resource budget."""


def _command(kind: str, source: Path, target: Path, options: dict) -> list[str]:
    return [sys.executable, "-I", "-m", "yurios.parse_worker", kind,
            str(source), str(target), json.dumps(options)]


class _RusageInfo(ctypes.Structure):
    """`struct rusage_info_v0` from macOS's <sys/resource.h>."""
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(name, ctypes.c_uint64) for name in (
        "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins",
        "wired_size", "resident_size", "phys_footprint", "start_abstime", "exit_abstime")]


def _footprint(pid: int) -> int | None:
    """The memory a macOS process really uses, in bytes; None if it can't be read."""
    info = _RusageInfo()
    try:
        failed = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pid_rusage(
            ctypes.c_int(pid), ctypes.c_int(0), ctypes.byref(info))
    except (OSError, AttributeError):
        return None
    return None if failed else info.phys_footprint


def _run_watched(argv: list[str]) -> int:
    """Run a parser under a memory budget kept from outside it.

    macOS counts the address space every process reserves (hundreds of GB) against
    RLIMIT_AS, so it refuses the limit the worker sets on itself elsewhere.
    """
    deadline = time.monotonic() + WALL_TIMEOUT
    # Leaving the block waits for the child, so a killed one is reaped here too.
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as child:
        try:
            while True:
                used = _footprint(child.pid)
                try:
                    # An unreadable child has usually just exited; give it a moment.
                    return child.wait(WATCH_INTERVAL if used is not None else 1)
                except subprocess.TimeoutExpired:
                    pass
                if used is None:
                    raise ParseRejected("file parser's memory use could not be checked")
                if used > MEMORY_BYTES:
                    raise ParseRejected("file parsing exceeded the memory limit")
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(argv, WALL_TIMEOUT)
        finally:
            child.kill()             # does nothing once the child has been waited for


def _run(argv: list[str]) -> int:
    if sys.platform == "darwin":
        return _run_watched(argv)
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=WALL_TIMEOUT).returncode


def parse_file(kind: str, data: bytes, **options) -> dict:
    """Return a bounded result from a disposable parser; never write user state."""
    if kind not in {"image", "portrait", "pdf"}:
        raise ValueError("unknown parser")
    if len(data) > MAX_INPUT_BYTES:
        raise ParseRejected("file exceeds the parsing size limit")
    if not _slots.acquire(timeout=2):
        raise ParseRejected("file parsers are busy; retry shortly")
    try:
        with tempfile.TemporaryDirectory(prefix="yurios-parse-") as scratch:
            source, target = Path(scratch) / "input", Path(scratch) / "result"
            source.write_bytes(data)
            try:
                returncode = _run(_command(kind, source, target, options))
            except subprocess.TimeoutExpired as exc:
                # _run kills AND waits for the child before raising.
                raise ParseRejected("file parsing exceeded the time limit") from exc
            if returncode or not target.is_file():
                raise ParseRejected("file parsing failed or exceeded its resource limits")
            if target.stat().st_size > MAX_RESULT_BYTES:
                raise ParseRejected("parsed file exceeds the output size limit")
            try:
                payload = json.loads(target.read_text(encoding="utf-8"))
            except (ValueError, UnicodeError) as exc:
                raise ParseRejected("file parser returned an invalid result") from exc
            if not isinstance(payload, dict):
                raise ParseRejected("file parser returned an invalid result")
            if payload.get("error"):
                raise ParseRejected(str(payload["error"])[:500])
            return payload
    finally:
        _slots.release()


def image_bytes(result: dict) -> bytes:
    """Decode only the worker's bounded JSON wire payload."""
    try:
        return base64.b64decode(result["image"], validate=True)
    except (KeyError, ValueError, TypeError) as exc:
        raise ParseRejected("file parser returned invalid image data") from exc
