"""Is there room on the disk for the GGUF about to be downloaded? (SPEC §2.4)

A model file is gigabytes. Started without the room for it, the download
runs for many minutes and then dies near the end with nothing to show for it.
So the fetch asks first, and a short disk is said up front with both numbers.

Under WSL the obvious question has the wrong answer. Linux sees its own
virtual disk, whose size is the most it may ever grow to (1 TB by default), so
`df` reports hundreds of GB free on a machine whose Windows drive has five.
Every byte written into WSL lands in that virtual disk's file on the Windows
drive, and filling that drive under a running distribution can damage it.
Under WSL the room that counts is therefore the smaller of the two: Linux's,
and the Windows drive holding the distribution's virtual disk.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

# What a download should leave free besides itself: the rest of the system
# keeps writing too (logs, her Vault, the hub's own metadata).
HEADROOM = 512 * 1000 * 1000

_LXSS = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Lxss"


def free_space(directory: Path) -> tuple[int, str]:
    """Bytes free where `directory` lives, and a name for that place.

    `directory` need not exist yet (a fresh cache): its nearest existing
    parent is on the same filesystem.
    """
    probe = Path(directory).expanduser()
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    free, where = shutil.disk_usage(probe).free, f"the disk holding {directory}"
    host = wsl_host_drive()
    if host is not None:
        letter, mount = host
        try:
            host_free = shutil.disk_usage(mount).free
        except OSError:
            return free, where
        if host_free < free:
            free, where = host_free, f"Windows drive {letter}: (where WSL keeps its disk)"
    return free, where


def check_room(directory: Path, needed: int, filename: str) -> None:
    """Raise `RuntimeError` when `needed` bytes and the headroom will not fit."""
    if needed <= 0:
        return
    try:
        free, where = free_space(directory)
    except OSError as e:          # can't tell: let the download find out itself
        log.debug("could not measure free space for %s: %s", directory, e)
        return
    if free < needed + HEADROOM:
        raise RuntimeError(
            f"not enough disk space for {filename}: it needs {_gb(needed)} more and "
            f"{where} has {_gb(free)} free. Free up {_gb(needed + HEADROOM - free)} "
            f"and the download starts again")


def _gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB"


@functools.lru_cache(maxsize=1)
def wsl_host_drive() -> tuple[str, str] | None:
    """Under WSL: the drive letter holding this distribution's virtual disk, and
    where that drive is mounted in Linux. None anywhere else.

    The distribution's folder is in the registry (`BasePath`), read through
    `reg.exe`. It is the system drive unless the distribution was installed or
    moved elsewhere (`wsl --install --location`, `wsl --manage --move`), and
    the system drive is the answer when Windows can't be asked.
    """
    distro = os.environ.get("WSL_DISTRO_NAME")
    if not distro:
        return None
    letter = _base_path_drive(distro) or "C"
    return letter, _mount_of(letter)


def _base_path_drive(distro: str) -> str | None:
    try:
        out = subprocess.run(["reg.exe", "query", _LXSS, "/s"], capture_output=True,
                             timeout=10, check=False).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_base_path_drive(out, distro)


def parse_base_path_drive(reg_output: str, distro: str) -> str | None:
    """The drive letter of `distro`'s BasePath in `reg.exe query /s` output."""
    for block in re.split(r"\r?\n(?=HKEY_)", reg_output):
        values = dict(re.findall(r"^\s+(\w+)\s+REG_\w+\s+(.*?)\s*$", block, re.M))
        if values.get("DistributionName") != distro:
            continue
        m = re.match(r"^(?:\\\\\?\\)?([A-Za-z]):", values.get("BasePath", ""))
        return m.group(1).upper() if m else None
    return None


def _mount_of(letter: str) -> str:
    """Where Windows drive `letter` is mounted: /mnt/c unless wsl.conf moved it."""
    try:
        out = subprocess.run(["wslpath", "-u", f"{letter}:\\"], capture_output=True,
                             text=True, timeout=5, check=False).stdout.strip()
        if out:
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    return f"/mnt/{letter.lower()}"
