"""Feedback for a desktop open, before the house can serve a page (SPEC §45.6).

The optional webview has its own process. A missing display, a broken Qt
plugin or a closed panel must never take down startup. The window gets status
and a redacted preview on request. Only fixed actions travel back.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path
from queue import Empty, Queue
from typing import Any, cast

from yurios import launcher, paths, proc, winsetup

_LOCK = ".yurios/open.lock"
_PROGRESS_DELAY = 1.5
_ACTIONS = ("retry", "close", "quit", "preview", "cancel", "save", "folder")
_REPLIES = {action.encode() for action in (*_ACTIONS, "shown")}
_current: ContextVar[Panel | None] = ContextVar("startup_panel", default=None)


def available() -> bool:
    if os.environ.get("WSL_DISTRO_NAME"):
        return False
    if sys.platform.startswith("linux") and not (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    if sys.platform == "win32" and not winsetup.webview2():
        return False                 # errors go to the message box instead (§45.9)
    return importlib.util.find_spec("webview") is not None


class Panel:
    def __init__(self, root: Path):
        self.root = root
        self.quit_service: Callable[[], tuple[bool, str]] | None = None
        self.child = subprocess.Popen(
            [launcher.console_python(), "-P", "-m", "yurios.startup"],
            cwd=paths.PROGRAM_DIR, env={**os.environ, "YURIOS_ROOT": str(root),
                                        "YURIOS_OPEN_STARTED": str(time.monotonic())},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.replies: Queue[bytes] = Queue()
        self.last = ""
        self.retry = False
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        assert self.child.stdout is not None
        try:
            with self.child.stdout as stream:
                for line in stream:
                    if line.strip() in _REPLIES:
                        self.replies.put(line.strip())
        except OSError:
            pass
        finally:
            self.replies.put(b"exit")

    def send(self, **fields: Any) -> bool:
        pipe = self.child.stdin
        if pipe is None or self.child.poll() is not None:
            return False
        try:
            pipe.write(json.dumps(fields).encode("ascii") + b"\n")
            pipe.flush()
            return True
        except OSError:
            return False

    def failure(self, title: str, advice: str, detail: str) -> bool:
        if not self.send(title=title, advice=advice, detail=detail,
                         canQuit=self.quit_service is not None):
            return False
        # A backend may be installed but unable to paint its first page.
        try:
            if self.replies.get(timeout=10) != b"shown":
                return False
        except Empty:
            return False
        # Once shown, quitting through the window manager (EOF) dismisses
        # the error just like Close. Only an explicit retry repeats the launch.
        report = saved = None
        while True:
            action = self.replies.get()
            if action in (b"exit", b"close", b"retry"):
                self.retry = action == b"retry"
                break
            if action == b"quit" and self.quit_service:
                stopped, message = self.quit_service()
                self.quit_service = None
                self.send(stopped=stopped, message=message)
            elif action == b"cancel":
                report = None
            elif action == b"folder" and saved:
                if not launcher.open_url(str(saved.parent)):
                    self.send(problem="Open the folder using the path above.")
            elif action == b"preview":
                report = None
                try:
                    from yurios import support

                    report = support.prepare_report(self.root)
                    self.send(summary=report.summary, files=report.parts)
                except Exception:
                    self.send(problem="Couldn’t prepare diagnostics. Check access to the data folder.")
            elif action == b"save" and report:
                try:
                    saved = support.write_bundle(self.root, report=report, exclusive=True)
                    report = None
                    self.send(saved=str(saved))
                except OSError:
                    self.send(problem="Couldn’t save. Check folder access and free space, then try again.")
        return True

    def close(self) -> None:
        if self.child.stdin:
            try:
                self.child.stdin.close()
            except OSError:
                pass
        try:
            self.child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.child.kill()  # only our disposable view, never the supervisor
            self.child.wait()


def stage(message: str) -> None:
    panel = _current.get()
    if panel and panel.last != message:
        panel.last = message
        panel.send(stage=message)


def failed(title: str, advice: str, detail: str = "", *,
           quit_service: Callable[[], tuple[bool, str]] | None = None) -> bool:
    """Whether the panel handled the error. Keep the notification fallback."""
    panel = _current.get()
    if panel:
        panel.quit_service = quit_service
        if panel.failure(title, advice, detail):
            return True
    launcher.notify(title, f"{advice} {detail}".strip())
    return False


def run(root: Path, start: Callable[[], int]) -> int:
    """Coalesce concurrent clicks. The separate daemon lock still owns runtime state."""
    lock = root / _LOCK
    try:
        root.mkdir(exist_ok=True, parents=True, mode=paths.PRIVATE_DIR_MODE)
        lock.parent.mkdir(exist_ok=True, mode=paths.PRIVATE_DIR_MODE)
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError:
        return start()
    try:
        try:
            acquired = proc.try_lock(fd)
        except OSError:
            return start()
        if not acquired:
            # The first launcher owns the handoff even if we can't signal it.
            # Windows lacks both fd-based utime and follow_symlinks=False.
            try:
                if os.utime in os.supports_fd:
                    os.utime(fd)
                elif os.path.samestat(os.lstat(lock), os.fstat(fd)):
                    os.utime(lock)
            except (OSError, NotImplementedError):
                pass
            return 0
        # The browser handoff and any fallback notification share the lock
        # even when there is no engine to draw a progress window.
        if not available():
            return start()
        while True:
            try:
                panel = Panel(root)
            except OSError:
                return start()
            token = _current.set(panel)
            try:
                stage("Preparing your data…")
                code = start()
            finally:
                _current.reset(token)
                panel.close()
            if not panel.retry:
                return code
    finally:
        os.close(fd)


_Messages = Queue[dict[str, Any] | None]


def _read_messages(messages: _Messages) -> None:
    # A separate reader lets a failure or browser handoff interrupt the delay.
    # Don't hold the interpreter's stdin lock if the GUI quits first.
    try:
        with os.fdopen(os.dup(sys.stdin.fileno()), "rb") as stream:
            for line in stream:
                messages.put(json.loads(line))
    finally:
        messages.put(None)


def _pending(messages: _Messages, latest: dict[str, Any],
             deadline: float) -> dict[str, Any] | None:
    """Coalesce progress until the deadline. Failure and EOF take priority."""
    while "stage" in latest:
        try:
            data = messages.get(timeout=max(0, deadline - time.monotonic()))
        except Empty:
            break
        if data is None:
            return None
        latest = data
    return latest


def _window() -> None:
    started = float(os.environ.get("YURIOS_OPEN_STARTED", time.monotonic()))
    messages = _Messages()
    threading.Thread(target=_read_messages, args=(messages,), daemon=True).start()
    first = messages.get()
    if first is None:
        return
    initial = _pending(messages, first, started + _PROGRESS_DELAY)
    if initial is None:
        return

    import webview

    from yurios.desktop.window import _name_the_app, _pick_gui

    gui = _pick_gui() if sys.platform.startswith("linux") else None
    _name_the_app(gui)
    lock = paths.install_root() / _LOCK
    html = Path(__file__).with_name("desktop").joinpath("startup.html").read_text(encoding="utf-8")
    failure = threading.Event()

    window = webview.create_window("YuriOS", html=html, width=454, height=360,
                                   min_size=(320, 260), hidden=True, frameless=True, easy_drag=False,
                                   background_color="#0c1110", text_select=True, zoomable=True)
    if window is None:
        return

    def hide(event: dict) -> None:
        if failure.is_set():
            print("close", flush=True)
        else:
            window.hide()

    def handler(action: str):
        def send_action(event: dict) -> None:
            if failure.is_set():
                print(action, flush=True)
        return send_action

    def display() -> None:
        try:
            if not window.events.loaded.wait(10):
                return
            if webview.renderer == "mshtml":
                # Internet Explorer's engine can't run this page. Leaving before
                # "shown" hands an error back to the message box.
                return
            # Use the pet's engine with local markup only. No JS API or
            # application session. A button can only signal its fixed action.
            for action in ("hide", *_ACTIONS):
                button = window.dom.get_element("#" + action)
                if button is None:
                    return
                button.on("click", hide if action == "hide" else handler(action))
            # Startup may already have finished while the webview loaded.
            data = _pending(messages, initial, 0)
            first_paint = True
            while data is not None:
                if first_paint:
                    data["elapsed"] = time.monotonic() - started
                if "advice" in data:
                    failure.set()
                window.run_js(f"present({json.dumps(data)})")
                if first_paint or "advice" in data:
                    window.show()
                if first_paint:
                    threading.Thread(target=bring_forward, daemon=True).start()
                    first_paint = False
                if "advice" in data:
                    print("shown", flush=True)
                data = messages.get()
        finally:
            window.destroy()

    def bring_forward() -> None:
        modified = lock.stat().st_mtime_ns
        while not window.events.closed.wait(0.4):
            changed = lock.stat().st_mtime_ns
            if changed != modified:
                window.show()
                modified = changed

    threading.Thread(target=display, daemon=True).start()
    webview.start(gui=cast(Any, gui), private_mode=True)


if __name__ == "__main__":
    _window()
