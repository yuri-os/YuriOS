"""Process control that means the same on every system (SPEC §45.9).

The Windows halves run on Windows; what runs here is the POSIX half and the
rules both share: a probe never signals, a stop is a request its handlers see,
and a detached process leaves the session it was started from.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys

import pytest

from yurios import proc


def test_a_lock_is_one_holder_at_a_time_and_leaves_the_pid_readable(tmp_path):
    path = tmp_path / "yurios.pid"
    first = os.open(path, os.O_RDWR | os.O_CREAT)
    second = os.open(path, os.O_RDWR)
    try:
        assert proc.try_lock(first)
        os.write(first, b"4242\n")
        assert not proc.try_lock(second)
        assert proc.read_head(second).strip() == b"4242"
        proc.unlock(first)
        assert proc.try_lock(second)
    finally:
        os.close(first)
        os.close(second)


def test_alive_answers_without_signalling(monkeypatch):
    sent = []
    real = os.kill
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append(sig) or real(pid, sig))
    assert proc.alive(os.getpid())
    assert not proc.alive(0) and not proc.alive(-5)
    assert sent == [0]                    # the probe, and nothing else


def test_a_process_that_has_exited_is_not_alive():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert not proc.alive(child.pid)


def test_a_stop_is_sigterm_here(monkeypatch):
    sent = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append((pid, sig)))
    proc.request_stop(4242)
    assert sent == [(4242, signal.SIGTERM)]


def test_a_child_is_asked_to_stop_once_it_runs():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert proc.stop_child(child)
        assert child.wait(timeout=10) == -signal.SIGTERM
    finally:
        if child.poll() is None:
            child.kill()
    assert proc.stop_child(child)         # already gone: nothing to ask


def test_a_detached_process_has_a_session_of_its_own(tmp_path):
    out = tmp_path / "sid"
    child = proc.spawn_detached([sys.executable, "-c",
                                 f"import os; open({str(out)!r}, 'w').write(str(os.getsid(0)))"])
    child.wait(timeout=15)
    assert int(out.read_text()) == child.pid != os.getsid(0)


def test_listening_for_a_stop_is_a_no_op_where_sigterm_arrives_by_itself():
    proc.listen_for_stop()
    assert proc._listening == []
    assert proc.windowless() == {}


def test_a_lock_that_cannot_be_taken_at_all_is_not_somebody_elses(tmp_path, monkeypatch):
    """A filesystem with no locks answered False, which every caller reads as
    "another process holds it"."""
    import errno
    import fcntl

    def refuse(fd, op):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(fcntl, "flock", refuse)
    fd = os.open(tmp_path / "yurios.pid", os.O_RDWR | os.O_CREAT)
    try:
        with pytest.raises(OSError, match="not supported"):
            proc.try_lock(fd)
    finally:
        os.close(fd)
