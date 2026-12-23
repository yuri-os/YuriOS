"""WSL must not stop the distribution under a running daemon (SPEC §10.6,
yurios/wsl_keepalive.py).

On 11 Dec 2026, on a fresh Windows install, she answered 10 s after
`yurios start` returned and was gone by 30 s: WSL stops a distribution 15 s
after its last session ends, and a background service is not a session. The
supervisor now asks Windows for a hidden `wsl.exe` that waits on it.
"""
from __future__ import annotations

import signal
import subprocess
import sys
import threading
import time

import pytest

from yurios import daemon, wsl_keepalive


class Ran:
    def __init__(self, code: int = 0, stderr: bytes = b""):
        self.calls: list[list[str]] = []
        self.code, self.stderr = code, stderr

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.code, b"", self.stderr)


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setattr(wsl_keepalive.shutil, "which",
                        lambda name: "/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/"
                                     "powershell.exe" if name == "powershell.exe" else None)
    ran = Ran()
    monkeypatch.setattr(wsl_keepalive.subprocess, "run", ran)
    return ran


def test_off_wsl_nothing_is_started(monkeypatch):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(wsl_keepalive.subprocess, "run",
                        lambda *a, **k: pytest.fail("ran something off WSL"))
    assert wsl_keepalive.hold_distro(1234, print) is False


def test_under_wsl_a_hidden_session_waits_on_the_supervisor(windows):
    lines: list[str] = []
    assert wsl_keepalive.hold_distro(1234, lines.append) is True
    [argv] = windows.calls
    assert argv[0].endswith("powershell.exe") and "-NonInteractive" in argv
    script = argv[-1]
    assert script.startswith("Start-Process -WindowStyle Hidden -FilePath wsl.exe ")
    assert "'-d','Ubuntu','--exec','tail','--pid=1234','-f','/dev/null'" in script
    assert "holding Ubuntu open" in lines[0]


def test_a_distribution_name_is_quoted_for_powershell():
    script = wsl_keepalive.command("Bob's Ubuntu", 7)
    assert "'Bob''s Ubuntu'" in script


def test_without_interop_she_runs_and_the_log_says_why(monkeypatch):
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setattr(wsl_keepalive.shutil, "which", lambda name: None)
    monkeypatch.setattr(wsl_keepalive, "_POWERSHELL", wsl_keepalive.Path("/nonexistent"))
    lines: list[str] = []
    assert wsl_keepalive.hold_distro(1234, lines.append) is False
    assert "15s after its last window closes" in lines[0]


def test_a_refused_launch_is_logged_with_windows_reason(windows):
    windows.code, windows.stderr = 1, b"Start-Process : This command cannot be run.\r\nmore"
    lines: list[str] = []
    assert wsl_keepalive.hold_distro(1234, lines.append) is False
    assert lines == ["WSL: could not start the session that keeps Ubuntu running: "
                     "Start-Process : This command cannot be run."]


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS's tail has no --pid")
def test_the_wait_ends_when_the_supervisor_does():
    """What runs in the hidden session: it must end with the process it names,
    or the distribution is held open after she stops."""
    target = subprocess.Popen(["sleep", "0.3"])
    # reaped as it ends, as init reaps the real supervisor: a zombie still
    # answers kill(pid, 0), which is all `tail --pid` asks
    threading.Thread(target=target.wait, daemon=True).start()
    started = time.monotonic()
    waiter = subprocess.run(["tail", f"--pid={target.pid}", "-f", "/dev/null"], timeout=10,
                            check=False)
    assert waiter.returncode == 0
    assert time.monotonic() - started < 5


def test_the_supervisor_asks_once_with_its_own_pid(tmp_path, monkeypatch):
    saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        supervisor = daemon.Supervisor(tmp_path)
        held: list[int] = []
        supervisor.hold = lambda pid, log: held.append(pid)

        class Child:
            pid, returncode = 9, None

            def wait(self, timeout=None):
                supervisor.stopping = True
                return 0

            def poll(self):
                return 0

        class Handle:
            def close(self):
                pass

        supervisor._spawn = lambda: (Child(), Handle())
        assert supervisor.run() == 0
        deadline = time.monotonic() + 5
        while not held and time.monotonic() < deadline:
            time.sleep(0.01)
        assert held == [daemon.os.getpid()]
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)
