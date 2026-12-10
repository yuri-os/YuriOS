"""Keep WSL from stopping the distribution under her (SPEC §10.6).

WSL stops a distribution 15 s after its last session ends — `instanceIdleTimeout`
in `.wslconfig` — and a background service is not a session. A daemon started
from a terminal that is then closed (or from `install.bat`, whose window ends
when the install does) was therefore gone 15 s later with nothing in her log.
On 11 Dec 2026 she answered 10 s after `yurios start` returned and was stopped
by 30 s.

What counts as a session is a `wsl.exe` running on the Windows side. So the
supervisor asks Windows for one: a hidden `wsl.exe` whose only command is
`tail --pid=<supervisor>`, which ends when the supervisor does. The distribution
stays up for exactly as long as she runs, and WSL's own idle rule is untouched
for every other distribution and for the time she is stopped.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

# Where Windows PowerShell lives when interop is on but `appendWindowsPath` is not.
_POWERSHELL = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def command(distro: str, pid: int) -> str:
    """The PowerShell that starts the hidden session: detached, so it outlives
    the PowerShell and the WSL interop call that started it."""
    args = ["-d", distro, "--exec", "tail", f"--pid={pid}", "-f", "/dev/null"]
    return ("Start-Process -WindowStyle Hidden -FilePath wsl.exe -ArgumentList "
            + ",".join(_ps_quote(a) for a in args))


def _powershell() -> str | None:
    found = shutil.which("powershell.exe")
    if found:
        return found
    return str(_POWERSHELL) if _POWERSHELL.is_file() else None


def hold_distro(pid: int, log: Callable[[str], None]) -> bool:
    """Under WSL, keep the distribution running while process `pid` lives.

    Returns True when the hidden session was started, False off WSL or when
    Windows could not be reached (interop disabled): then she still runs, but
    only as long as some WSL window stays open, and the log says so.
    """
    distro = os.environ.get("WSL_DISTRO_NAME")
    if not distro:
        return False
    shell = _powershell()
    if shell is None:
        log("WSL: Windows interop is unavailable, so WSL will stop this distribution "
            "about 15s after its last window closes, and her with it")
        return False
    try:
        done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command",
                               command(distro, pid)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"WSL: could not start the session that keeps {distro} running: {e}")
        return False
    if done.returncode != 0:
        reason = done.stderr.decode("utf-8", "replace").strip().splitlines()
        log(f"WSL: could not start the session that keeps {distro} running: "
            f"{reason[0] if reason else f'exit {done.returncode}'}")
        return False
    log(f"WSL: holding {distro} open while she runs (a hidden wsl.exe waits on pid {pid})")
    return True
