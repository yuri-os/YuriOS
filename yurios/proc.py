"""Process control that means the same thing on Linux, macOS and Windows.

The house's lifecycle (`daemon.py`, `cli.py`, `update.py`) was written against
POSIX: an `flock` on the pid file says she is running, `os.kill(pid, 0)` says a
process is alive, SIGTERM asks one to stop, and a new session detaches one from
the terminal. Windows has each of those things under another name, and two of
the POSIX spellings are actively dangerous there:

- `os.kill(pid, 0)` is not a probe on Windows. Any signal other than the two
  console events is `TerminateProcess`, so "is she alive?" would kill her.
- `Popen.terminate()` is `TerminateProcess` too: no shutdown at all, so a stop
  would cut off whatever she was writing.

So every one of them goes through here (SPEC §45.9):

- **Locks** are `flock` on POSIX and a byte-range lock on Windows. A Windows
  lock is mandatory, and one over the pid would make the pid unreadable, so it
  sits on a single byte far past the end of anything written to the file.
- **A stop** is SIGTERM on POSIX. On Windows every house process listens on a
  named event, `Local\\YuriOS-stop-<pid>`, and on it raises SIGTERM in itself,
  which runs the same handlers a POSIX SIGTERM would: uvicorn's graceful
  shutdown in the server, the supervisor's `_handle_stop`.
- **Detaching** is a new session on POSIX. On Windows it is a new process group
  with a console of its own that has no window: everything the house starts
  (git, Node, her tool server) inherits that console, so none of them flashes
  a window of its own, and Ctrl+C in the terminal that ran `yurios start`
  doesn't reach her.
"""
from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import threading
from typing import Any

#: Where the Windows lock byte sits: past anything this program writes.
_LOCK_OFFSET = 1 << 30
#: The Windows name each house process listens on for a stop, by pid.
STOP_EVENT = "Local\\YuriOS-stop-{pid}"

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CreateEventW.restype = wintypes.HANDLE
    _kernel32.CreateEventW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL,
                                       wintypes.LPCWSTR)
    _kernel32.OpenEventW.restype = wintypes.HANDLE
    _kernel32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel32.SetEvent.argtypes = (wintypes.HANDLE,)
    _kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    _ERROR_ACCESS_DENIED = 5
    _EVENT_MODIFY_STATE = 0x0002
    _INFINITE = 0xFFFFFFFF

    def _wait_for_stop(handle: int) -> None:
        """The stop listener's thread: each time the event is set, SIGTERM here."""
        while _kernel32.WaitForSingleObject(handle, _INFINITE) == 0:
            signal.raise_signal(signal.SIGTERM)


# ---- locks -----------------------------------------------------------------

def try_lock(fd: int) -> bool:
    """Take this process's exclusive lock on the open file `fd`, without waiting.
    False when another process holds it; any other failure raises, because a disk
    that can't lock is not somebody else holding the lock. The file position is
    left at 0."""
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            # LK_NBLCK reports a held lock as EACCES (EDEADLOCK from LK_LOCK).
            if exc.errno in (errno.EACCES, errno.EDEADLK):
                return False
            raise
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def unlock(fd: int) -> None:
    """Let go of a lock `try_lock` took. Never raises."""
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def read_head(fd: int, size: int = 32) -> bytes:
    """The first `size` bytes of an open file, wherever its position is."""
    if hasattr(os, "pread"):
        return os.pread(fd, size, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    return os.read(fd, size)


# ---- liveness --------------------------------------------------------------

def alive(pid: int) -> bool:
    """Whether a process with this pid exists. Sends it nothing, on any system."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # Denied means it exists and belongs to someone else.
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == _STILL_ACTIVE
        finally:
            _kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# ---- stopping --------------------------------------------------------------

def request_stop(pid: int) -> None:
    """Ask `pid` to stop the way SIGTERM asks a POSIX process: its handlers run.

    Raises OSError when it can't be asked — on Windows, a process that isn't
    listening (`listen_for_stop`), which is every process but the house's own.
    """
    if sys.platform == "win32":
        if pid == os.getpid():
            signal.raise_signal(signal.SIGTERM)
            return
        handle = _kernel32.OpenEventW(_EVENT_MODIFY_STATE, False, STOP_EVENT.format(pid=pid))
        if not handle:
            raise OSError(ctypes.get_last_error(),
                          f"process {pid} is not a YuriOS process that can be asked to stop")
        try:
            if not _kernel32.SetEvent(handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _kernel32.CloseHandle(handle)
        return
    os.kill(pid, signal.SIGTERM)


_listening: list[Any] = []


def listen_for_stop() -> None:
    """On Windows, let `request_stop` reach this process: a thread waits on this
    pid's stop event and raises SIGTERM here when it is set. Call once, early,
    on the main thread, after the SIGTERM handler that should answer it — or
    before, if the default (exit) is the answer. Does nothing on POSIX, where
    SIGTERM arrives by itself."""
    if sys.platform == "win32" and not _listening:
        handle = _kernel32.CreateEventW(None, False, False, STOP_EVENT.format(pid=os.getpid()))
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        _listening.append(handle)
        threading.Thread(target=_wait_for_stop, args=(handle,), name="stop-listener",
                         daemon=True).start()


def stop_child(child: subprocess.Popen) -> bool:
    """Ask a child this process started to stop. False when it couldn't be asked
    yet (a Windows child still starting, not listening): ask again later, or kill."""
    if child.poll() is not None:
        return True
    if sys.platform == "win32":
        try:
            request_stop(child.pid)
        except OSError:
            return False
        return True
    try:
        child.terminate()
    except OSError:
        pass
    return True


# ---- detaching -------------------------------------------------------------

def detached() -> dict[str, Any]:
    """`Popen` arguments for a process that outlives the one starting it."""
    if sys.platform == "win32":
        return {"creationflags": (subprocess.CREATE_NEW_PROCESS_GROUP
                                  | subprocess.CREATE_NO_WINDOW
                                  | subprocess.CREATE_BREAKAWAY_FROM_JOB)}
    return {"start_new_session": True}


def spawn_detached(argv: list[str], **kwargs: Any) -> subprocess.Popen:
    """`Popen(argv, **kwargs)`, detached. On Windows a job that forbids breaking
    away (some terminals and services run everything in one) is stayed in
    rather than failed: the process still detaches from the console."""
    try:
        return subprocess.Popen(argv, **kwargs, **detached())
    except PermissionError:
        if sys.platform != "win32":
            raise
        flags = detached()["creationflags"] & ~subprocess.CREATE_BREAKAWAY_FROM_JOB
        return subprocess.Popen(argv, **kwargs, creationflags=flags)


def quiet_crashes() -> None:
    """End a crash here, and in every process started from here, at once.

    Windows holds a crashed process while its error reporting looks at it, which
    can be a window waiting for a click: a GPU check that called `abort()` was
    still there a minute later (29 Dec 2026), and 0.3 s with this set. Whoever
    waits on the process sees a slow start, not a crash. Nothing on POSIX."""
    if sys.platform == "win32":
        import ctypes

        # SEM_NOOPENFILEERRORBOX | SEM_NOGPFAULTERRORBOX | SEM_FAILCRITICALERRORS
        ctypes.windll.kernel32.SetErrorMode(0x8003)


def windowless() -> dict[str, Any]:
    """`Popen` arguments that keep a console program from opening a window when
    the process starting it has no console (a Start-menu launch). Empty on POSIX."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}
