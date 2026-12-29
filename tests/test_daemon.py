"""The always-on process: who holds the runtime, what happens when she dies,
and why `yurios status` can always say what went wrong (yurios/daemon.py)."""
from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import time
from argparse import Namespace
from pathlib import Path

import pytest

from yurios import cli, daemon, datalayout


@pytest.fixture(autouse=True)
def not_under_wsl(monkeypatch):
    """A suite run inside WSL must not ask Windows for a keepalive per test."""
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)


@pytest.fixture
def restore_signals():
    """Supervisor.run installs handlers in whatever process runs it."""
    saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    yield
    for sig, handler in saved.items():
        signal.signal(sig, handler)


class FakeHandle:
    def close(self) -> None:
        pass


class FakeChild:
    """A world server that exits with `code` the moment it is waited on."""

    def __init__(self, pid: int, code: int, on_wait=None) -> None:
        self.pid = pid
        self.returncode = None
        self._code = code
        self._on_wait = on_wait
        self.terminated = False
        self.killed = False

    def wait(self, timeout=None):
        if self._on_wait is not None:
            self._on_wait(self)
        self.returncode = self._code
        return self._code

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


def _fake_children(supervisor, children):
    spawned = []

    def spawn():
        child = children[len(spawned)]
        spawned.append(child)
        return child, FakeHandle()

    supervisor._spawn = spawn
    return spawned


# ---- which installation ----------------------------------------------------

def test_the_installation_is_found_from_the_package_not_the_shell(tmp_path, monkeypatch):
    """`yurios` is on $PATH and gets typed from anywhere; the installation it
    controls is the one it was installed from, not the directory it was typed in."""
    monkeypatch.delenv("YURIOS_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)

    assert daemon.install_root() == Path(daemon.__file__).resolve().parent.parent


def test_yurios_root_names_a_second_installation(tmp_path, monkeypatch):
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))

    assert daemon.install_root() == tmp_path.resolve()


def test_a_command_typed_anywhere_runs_inside_the_installation(tmp_path, monkeypatch):
    """Finding the installation is not the same as standing in it: `.env` and the
    relative roots it holds are read against the working directory."""
    elsewhere = (tmp_path / "elsewhere").resolve()
    install = (tmp_path / "install").resolve()
    elsewhere.mkdir()
    install.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr(cli, "_root", lambda: install)
    seen = []
    monkeypatch.setattr(cli, "command_status", lambda args: seen.append(Path.cwd()) or 0)

    assert cli.main(["status"]) == 0

    assert seen == [install]


# ---- identity: the lock, not the number ------------------------------------

def test_a_pid_file_nobody_holds_names_nobody(tmp_path):
    """The recycled-pid bug: an abandoned file whose number now belongs to a
    live stranger (this test process) must not read as "she is running"."""
    path = daemon.pid_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(f"{os.getpid()}\n", encoding="utf-8")

    assert daemon.running_pid(path) is None


def test_stop_refuses_to_signal_a_process_that_only_inherited_her_pid(
        tmp_path, monkeypatch, capsys):
    path = daemon.pid_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(f"{os.getpid()}\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    sent, real_kill = [], os.kill
    # `os.kill(pid, 0)` is the liveness probe; anything else is a real signal.
    monkeypatch.setattr(cli.os, "kill",
                        lambda pid, sig: real_kill(pid, sig) if sig == 0
                        else sent.append((pid, sig)))

    assert cli.command_stop(Namespace()) == 0

    assert sent == []
    assert "not running" in capsys.readouterr().out
    assert not path.exists()


def test_a_live_holder_is_found_and_releases_the_runtime_when_it_dies(tmp_path):
    repo = str(Path(daemon.__file__).resolve().parent.parent)
    holder = subprocess.Popen([sys.executable, "-c", (
        f"import sys, time; sys.path.insert(0, {repo!r})\n"
        "from pathlib import Path\n"
        "from yurios import daemon, datalayout\n"
        f"daemon.acquire(Path({str(tmp_path)!r}))\n"
        "time.sleep(30)\n")])
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if daemon.running_pid(daemon.pid_path(tmp_path)) == holder.pid:
                break
            time.sleep(0.05)
        assert daemon.running_pid(daemon.pid_path(tmp_path)) == holder.pid
    finally:
        holder.terminate()
        holder.wait(timeout=15)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and daemon.running_pid(daemon.pid_path(tmp_path)):
        time.sleep(0.05)

    assert daemon.running_pid(daemon.pid_path(tmp_path)) is None


def test_an_upgraded_installation_can_still_stop_the_daemon_it_started(tmp_path, monkeypatch):
    """A daemon from before the lock holds nothing, but is hers to stop once its
    command line proves it — the pid alone never is."""
    path = daemon.pid_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("4242\n", encoding="utf-8")
    monkeypatch.setattr(daemon, "_pid_if_alive", lambda _: 4242)

    monkeypatch.setattr(daemon, "_looks_like_yurios", lambda pid: False)
    assert daemon.unlocked_pid(path) is None           # a stranger with her old pid

    monkeypatch.setattr(daemon, "_looks_like_yurios", lambda pid: True)
    assert daemon.unlocked_pid(path) == 4242


def test_a_process_is_only_hers_when_its_command_line_says_so(tmp_path):
    """The installation directory is full of the word; that is not consent."""
    assert daemon._looks_like_yurios(os.getpid()) is False   # this pytest run


def test_the_runtime_lock_admits_one_start(tmp_path):
    first = daemon.acquire(tmp_path)
    try:
        assert first is not None
        assert daemon.acquire(tmp_path) is None            # the second `yurios start`
        assert daemon.running_pid(daemon.pid_path(tmp_path)) == os.getpid()
    finally:
        first.release()

    assert daemon.acquire(tmp_path) is not None            # released, so free again


def test_a_lock_on_a_file_released_under_it_is_retaken_on_the_live_one(tmp_path, monkeypatch):
    """A start that opens the pid file just before the old holder unlinks and
    releases it would otherwise lock a file no longer at the path — and the
    next start, finding no file, would create one and lock that too: two
    daemons, each sure it is the only one."""
    import fcntl
    real = fcntl.flock
    raced = []

    def flock(fd, op):
        if op & fcntl.LOCK_EX and not raced:
            raced.append(fd)
            daemon.pid_path(tmp_path).unlink()    # the old holder's release lands here
        return real(fd, op)

    monkeypatch.setattr(fcntl, "flock", flock)
    lock = daemon.acquire(tmp_path)
    try:
        assert lock is not None and raced
        path = daemon.pid_path(tmp_path)
        held, here = os.fstat(lock._fd), os.stat(path)
        assert (held.st_dev, held.st_ino) == (here.st_dev, here.st_ino)
        assert daemon.acquire(tmp_path) is None            # the next start sees her
    finally:
        lock.release()


def test_a_disk_error_is_not_reported_as_already_running(tmp_path, monkeypatch, capsys):
    """A full disk came back from `acquire` as None, the answer that means
    somebody else holds the lock — so `yurios start` said "already running"
    about a house with nobody in it."""
    real = os.fsync

    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="No space left"):
        daemon.acquire(tmp_path)
    assert daemon.Supervisor(tmp_path).run() == 1
    said = capsys.readouterr().err
    assert "already running" not in said
    assert "No space left on device" in said and str(daemon.pid_path(tmp_path)) in said
    assert "No space left on device" in daemon.log_path(tmp_path).read_text(encoding="utf-8")

    monkeypatch.setattr(os, "fsync", real)
    lock = daemon.acquire(tmp_path)                        # and the failure held nothing
    assert lock is not None
    lock.release()


def test_detached_start_reports_a_disk_error_without_spawning(tmp_path, monkeypatch, capsys):
    """Detached `yurios start` sends the supervisor's stderr to /dev/null, and
    the same full or read-only disk stops the log too — probe the lock first."""
    from types import SimpleNamespace
    from yurios import cli, proc

    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    spawned = []
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_start_search_instance", lambda root: None)
    monkeypatch.setattr(os, "fsync", full)
    monkeypatch.setattr(proc, "spawn_detached",
                        lambda *a, **k: spawned.append(a))

    assert cli.command_start(SimpleNamespace(foreground=False)) == 1
    said = capsys.readouterr().err
    assert not spawned
    assert "already running" not in said
    assert "No space left on device" in said and str(daemon.pid_path(tmp_path)) in said


# ---- restarts and the reason she stopped -----------------------------------

def test_the_supervisor_restarts_her_and_records_why(tmp_path, monkeypatch, restore_signals):
    monkeypatch.setattr(daemon, "BACKOFF_SECONDS", (0.0,) * 6)
    supervisor = daemon.Supervisor(tmp_path)
    crashed = FakeChild(101, -signal.SIGSEGV)
    stopped = FakeChild(102, 0, on_wait=lambda child: supervisor._handle_stop(
        signal.SIGTERM, None))
    spawned = _fake_children(supervisor, [crashed, stopped])

    assert supervisor.run() == 0

    assert [c.pid for c in spawned] == [101, 102]          # she was put back up
    assert supervisor.restarts == 1
    assert stopped.terminated                              # the stop was forwarded
    record = daemon.last_exit(tmp_path)
    assert record["requested"] and record["pid"] == 102
    assert not daemon.pid_path(tmp_path).exists()          # runtime handed back


def test_a_crash_loop_stops_restarting_and_says_so(tmp_path, monkeypatch, restore_signals):
    monkeypatch.setattr(daemon, "BACKOFF_SECONDS", (0.0,) * 6)
    monkeypatch.setattr(daemon, "MAX_FAST_FAILURES", 2)
    supervisor = daemon.Supervisor(tmp_path)
    spawned = _fake_children(supervisor, [FakeChild(200 + n, 1) for n in range(5)])

    assert supervisor.run() == 1

    assert len(spawned) == 3                               # budget + the one that spent it
    record = daemon.last_exit(tmp_path)
    assert record["restarting"] is False and record["requested"] is False
    assert record["reason"] == "exit status 1"
    assert "not restarting" in record["detail"]
    assert daemon.exit_summary(record).startswith("exit status 1; ")


def test_a_restart_she_asked_for_is_not_a_crash(tmp_path, monkeypatch, restore_signals):
    """House settings' Restart ends the server with RESTART_EXIT (SPEC §11.3).
    That is a request, not a death: no backoff, no crash-loop budget spent —
    five in a row must not read as a crash loop — and the record says so."""
    monkeypatch.setattr(daemon, "BACKOFF_SECONDS", (60.0,) * 6)    # would hang if used
    monkeypatch.setattr(daemon, "MAX_FAST_FAILURES", 1)
    supervisor = daemon.Supervisor(tmp_path)
    asked = [FakeChild(400 + n, daemon.RESTART_EXIT) for n in range(5)]
    last = FakeChild(499, 0, on_wait=lambda child: (
        daemon.last_exit(tmp_path)["detail"] == "restart requested"
        and supervisor._handle_stop(signal.SIGTERM, None)))
    spawned = _fake_children(supervisor, [*asked, last])

    assert supervisor.run() == 0
    assert len(spawned) == 6
    assert supervisor.restarts == 5


def test_a_refusal_of_newer_data_is_not_restarted(tmp_path, monkeypatch, restore_signals):
    """A server that finds data newer than it reads exits REFUSE_EXIT (SPEC
    §45.8): starting again would refuse again, so the supervisor stops."""
    monkeypatch.setattr(daemon, "BACKOFF_SECONDS", (60.0,) * 6)    # would hang if used
    supervisor = daemon.Supervisor(tmp_path)
    spawned = _fake_children(supervisor, [FakeChild(500, datalayout.REFUSE_EXIT),
                                          FakeChild(501, 0)])
    assert supervisor.run() == 1
    assert len(spawned) == 1
    record = daemon.last_exit(tmp_path)
    assert record["restarting"] is False and "newer than this program" in record["detail"]


def test_the_supervised_child_knows_it_is_supervised(tmp_path, monkeypatch):
    seen = {}

    def popen(argv, **kwargs):
        seen.update(kwargs["env"])
        raise OSError("not really spawning")

    monkeypatch.setattr(daemon.subprocess, "Popen", popen)
    with pytest.raises(OSError):
        daemon.Supervisor(tmp_path)._spawn()
    assert seen[daemon.SUPERVISED_ENV] == "1"


def test_a_crash_ends_at_once_for_the_supervisor_and_what_it_starts(tmp_path, monkeypatch,
                                                                    restore_signals):
    """Windows held a crashed process for over a minute, and a restart waited on
    it (SPEC §45.9)."""
    order = []
    monkeypatch.setattr(daemon.proc, "quiet_crashes", lambda: order.append("quiet"))
    supervisor = daemon.Supervisor(tmp_path)
    spawned = _fake_children(supervisor, [FakeChild(
        500, 0, on_wait=lambda child: supervisor._handle_stop(signal.SIGTERM, None))])
    spawn = supervisor._spawn
    supervisor._spawn = lambda: order.append("spawn") or spawn()
    supervisor.run()
    assert order == ["quiet", "spawn"] and len(spawned) == 1


def test_the_server_chooses_its_own_llama_cpp_at_each_start(tmp_path, monkeypatch):
    """`yurios start` had chosen for its own checks, and the server took "cpu"
    from it: the readout lost why the card sat unused (SPEC §45.6)."""
    from yurios.app.providers import llama_build

    assert daemon.LLAMA_BUILD_ENV == llama_build.BUILD_ENV
    monkeypatch.setenv(llama_build.BUILD_ENV, "cpu")
    seen = {}

    def popen(argv, **kwargs):
        seen.update(kwargs["env"])
        raise OSError("not really spawning")

    monkeypatch.setattr(daemon.subprocess, "Popen", popen)
    with pytest.raises(OSError):
        daemon.Supervisor(tmp_path)._spawn()
    assert llama_build.BUILD_ENV not in seen


def test_a_run_that_stayed_up_refills_the_crash_budget(tmp_path, monkeypatch, restore_signals):
    monkeypatch.setattr(daemon, "BACKOFF_SECONDS", (0.0,) * 6)
    monkeypatch.setattr(daemon, "MAX_FAST_FAILURES", 1)
    monkeypatch.setattr(daemon, "HEALTHY_SECONDS", 0.0)    # every run counts as real
    supervisor = daemon.Supervisor(tmp_path)
    children = [FakeChild(300 + n, 1) for n in range(4)]
    children[-1] = FakeChild(399, 0, on_wait=lambda child: supervisor._handle_stop(
        signal.SIGTERM, None))
    spawned = _fake_children(supervisor, children)

    assert supervisor.run() == 0

    assert len(spawned) == 4                               # no crash loop declared


def test_status_reports_the_reason_she_is_not_running(tmp_path, monkeypatch, capsys):
    (tmp_path / ".env").write_text("CHAT_MODEL=ollama/qwen3\n", encoding="utf-8")
    daemon.record_exit(tmp_path, pid=7, code=-9, requested=False, restarting=False,
                       detail="3 starts in a row died within 30s; not restarting")
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)

    def unreachable(*args, **kwargs):
        raise cli.httpx.ConnectError("no daemon")

    monkeypatch.setattr(cli.httpx, "get", unreachable)

    assert cli.command_status(Namespace()) == 1

    output = capsys.readouterr().out
    assert "Daemon     stopped" in output
    assert "Last exit  killed by SIGKILL; 3 starts in a row died" in output


def test_the_exit_record_carries_the_end_of_the_log(tmp_path):
    log = daemon.log_path(tmp_path)
    log.parent.mkdir(parents=True)
    log.write_text("".join(f"line {n}\n" for n in range(200)), encoding="utf-8")

    record = daemon.record_exit(tmp_path, pid=5, code=1, requested=False, restarting=True)

    assert record["log_tail"].endswith("line 199\n")
    assert record["log_tail"].count("\n") == daemon.EXIT_TAIL_LINES


# ---- the log --------------------------------------------------------------

def test_log_prints_the_end_of_a_long_log_not_all_of_it(tmp_path, monkeypatch, capsys):
    log = daemon.log_path(tmp_path)
    log.parent.mkdir(parents=True)
    log.write_text("".join(f"line {n}\n" for n in range(5000)), encoding="utf-8")
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)

    assert cli.command_log(Namespace(lines=10, all=False, follow=False)) == 0

    output = capsys.readouterr().out
    assert output.splitlines() == [f"line {n}" for n in range(4990, 5000)]

    assert cli.command_log(Namespace(lines=10, all=True, follow=False)) == 0
    assert len(capsys.readouterr().out.splitlines()) == 5000


def test_tail_of_a_log_shorter_than_the_window(tmp_path):
    log = tmp_path / "yurios.log"
    log.write_text("one\ntwo\n", encoding="utf-8")

    assert daemon.tail(log, 200) == "one\ntwo\n"
    assert daemon.tail(log, 1) == "two\n"
    assert daemon.tail(log, 0) == ""


# ---- "ok" means working, not reachable -------------------------------------

def _health(cfg, **overrides):
    from starlette.testclient import TestClient

    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world.main import create_app

    app = create_app(cfg.model_copy(update={"tools_backend": "off",
                                            "mind_enabled": False}),
                     brain=FakeBrain())
    with TestClient(app) as client:
        for name, value in overrides.items():
            setattr(client.app.state.rt, name, value)
        return client.get("/api/health").json()


def test_health_is_not_ok_without_a_model(cfg):
    # An injected brain counts as configured (main.py), so say what a fresh
    # install is: reachable, answering, and with nothing to think with.
    health = _health(cfg, model_configured=False)

    assert health["ok"] is False
    assert health["degraded"] == ["no language model configured"]


def test_health_names_the_seams_that_failed(cfg):
    health = _health(cfg, model_configured=True,
                     channels_status="telegram failed: bad token",
                     tools_status="failed: no such server")

    assert health["ok"] is False
    assert health["degraded"] == ["channels: telegram failed: bad token",
                                  "tools: failed: no such server"]


def test_health_names_a_memory_that_never_loaded(cfg):
    """The one failure with no other surface left. The boot board carries it,
    but the enter gate no longer waits on that line (§6.4) and the panel goes
    with the gate — so a wrong EMBED_DIM, which is a companion who talks and
    never remembers, would otherwise be a log line that scrolled past."""
    health = _health(cfg, model_configured=True,
                     memory_status="failed: EMBED_DIM=768 but BAAI/bge-small-en-v1.5 "
                                   "produces 384-d vectors")

    assert health["ok"] is False
    assert health["degraded"] == [
        "memory: failed: EMBED_DIM=768 but BAAI/bge-small-en-v1.5 "
        "produces 384-d vectors"]


def test_loading_seams_are_not_degradations(cfg):
    """A spawn in flight and weights on their way are boot, not breakage —
    `/api/health` said "tools: off" about a character whose hands were coming."""
    health = _health(cfg, model_configured=True, tools_status="loading",
                     memory_status="loading: BAAI/bge-small-en-v1.5")

    assert health["ok"] is True and health["degraded"] == []
    assert health["tools"] == "loading"
    assert health["memory"] == "loading: BAAI/bge-small-en-v1.5"


def test_a_working_companion_on_fallbacks_is_still_ok(cfg):
    """Degrading loudly is her design (§3): a fake voice or a mock selfie lab is
    working, and must not read as broken."""
    health = _health(cfg, model_configured=True, selfies_status="mock (no key)",
                     research_status="fake")

    assert health["ok"] is True and health["degraded"] == []


def test_browser_quit_never_signals_a_stale_pid_or_falls_back_to_self(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(daemon.proc, "request_stop", calls.append)
    path = daemon.pid_path(tmp_path)
    path.parent.mkdir()
    path.write_text("1234")
    with pytest.raises(ProcessLookupError):
        daemon.request_stop(tmp_path, require_lock=True)
    assert not calls
    monkeypatch.setattr(daemon, "running_pid", lambda _: 5678)
    assert daemon.request_stop(tmp_path, require_lock=True) == 5678
    assert calls == [5678]
