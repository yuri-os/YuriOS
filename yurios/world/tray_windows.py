"""Her tray icon on Windows (SPEC §18.4.7, §45.9).

The same icon as on Linux, drawn from the same `TrayModel`, in the notification
area instead of over D-Bus. pystray speaks `Shell_NotifyIcon` from a thread of
its own: the icon's hidden window and its message loop belong to the thread
that made them, so the icon is made there too. A click arrives on that thread
and is handed to the house's event loop, where every tray action already runs,
so nothing the menu does touches the host from a foreign thread.

Not presence, for the same reason as on Linux: the icon reads `host.summary()`
in-process and never opens `/api/events`.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
from collections.abc import Callable
from typing import Any

log = logging.getLogger("world.tray")

#: Windows draws a notification-area icon at 16px (32 at 200%); it scales what
#: it gets, so one drawing big enough for both is kept sharp.
ICON_SIZE = 64
#: What NOTIFYICONDATAW holds, in UTF-16 units and without the closing NUL: the
#: tooltip (szTip), a notification's title (szInfoTitle) and its text (szInfo).
#: pystray raises on anything longer.
TOOLTIP_MAX = 127
NOTIFY_TITLE_MAX = 63
NOTIFY_BODY_MAX = 255

#: The icon this process is showing. Windows draws a notification for an icon,
#: not for a program, so the notification channel borrows this one (SPEC §18.4.4).
_shown: WindowsIcon | None = None


def shown() -> WindowsIcon | None:
    """The icon in the notification area now, or None."""
    return _shown


def area_present() -> bool:
    """Whether this session has a taskbar to hold an icon. The desktop a person
    is signed in to does; a remote shell and a service don't."""
    if sys.platform != "win32":
        return False
    import ctypes

    find = ctypes.windll.user32.FindWindowW
    find.argtypes, find.restype = (ctypes.c_wchar_p, ctypes.c_wchar_p), ctypes.c_void_p
    return bool(find("Shell_TrayWnd", None))


def clip(text: str, limit: int) -> str:
    """*text* in at most *limit* UTF-16 units, ending in "…" when it was cut.
    An emoji is two of them, and is kept or dropped whole."""
    raw = text.encode("utf-16-le", "surrogatepass")
    if len(raw) <= limit * 2:
        return text
    return raw[:(limit - 1) * 2].decode("utf-16-le", "ignore") + "…"


def _image(draw: Callable[[int, bool], bytes], lit: bool):
    """The tray's mark as a Pillow image (pystray turns it into an icon).
    *draw* is the tray's own drawing (ARGB32, `tray._icon`), handed in rather
    than imported: the tray imports this module."""
    from PIL import Image

    argb = draw(ICON_SIZE, lit)
    rgba = bytearray(len(argb))
    rgba[0::4], rgba[1::4], rgba[2::4], rgba[3::4] = (argb[1::4], argb[2::4], argb[3::4],
                                                      argb[0::4])
    return Image.frombytes("RGBA", (ICON_SIZE, ICON_SIZE), bytes(rgba))


def tooltip_text(title: str, body: str) -> str:
    return clip(f"{title}\n{body}" if body else title, TOOLTIP_MAX)


class WindowsIcon:
    """One notification-area icon, run on a thread of its own."""

    def __init__(self, model, loop: asyncio.AbstractEventLoop, *,
                 on_open: Callable[[str], None], on_toggle: Callable[[str, str], None],
                 on_close: Callable[[], None], on_stop: Callable[[], None],
                 draw: Callable[[int, bool], bytes]):
        self.model = model
        self._draw = draw
        self._loop = loop
        self._on_open, self._on_toggle = on_open, on_toggle
        self._on_close, self._on_stop = on_close, on_stop
        self._icon: Any = None
        self._ready = threading.Event()
        self._state = threading.Lock()
        self._up = self._ended = False
        self._thread: threading.Thread | None = None
        self._lit: bool | None = None

    # -- what the menu holds ---------------------------------------------------

    def _later(self, action: Callable[..., None], *args: Any) -> Callable[..., None]:
        """A menu item's action: hand the click to the house's loop."""
        def click(icon=None, item=None) -> None:          # noqa: ARG001 - pystray's API
            self._loop.call_soon_threadsafe(action, *args)
        return click

    def items(self) -> list:
        import pystray

        out: list = []
        rows = self.model.menu()
        for row in rows:
            if row.get("separator"):
                out.append(pystray.Menu.SEPARATOR)
            elif row.get("toggle"):
                checked = bool(row.get("checked"))
                out.append(pystray.MenuItem(
                    row["label"], self._later(self._on_toggle, row["toggle"], row["name"]),
                    checked=lambda item, checked=checked: checked,
                    enabled=bool(row.get("enabled", True))))
            elif row.get("url"):
                out.append(pystray.MenuItem(
                    row["label"], self._later(self._on_open, row["url"]),
                    # A click on the icon itself opens the switchboard.
                    default=row["url"] == "/dashboard/"))
            elif row.get("stop"):
                out.append(pystray.MenuItem(row["label"], self._later(self._on_stop)))
            elif row.get("close"):
                out.append(pystray.MenuItem(row["label"], self._later(self._on_close)))
        return out

    # -- lifetime ------------------------------------------------------------

    @property
    def up(self) -> bool:
        """Whether the icon is in the notification area now."""
        return self._up

    def start(self, timeout: float = 10.0) -> bool:
        self._thread = threading.Thread(target=self._run, name="tray-windows", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            # Whoever asked is told there is no icon and forgets this one, so it
            # must not turn up later with nobody to update it or take it down.
            with self._state:
                self._ended = not self._up
            if self._ended:
                log.warning("tray: Windows took over %.0f s to make the icon; going on "
                            "without it until the next start", timeout)
        return self._up

    def _appeared(self) -> bool:
        """The icon is there, unless it was given up on first. pystray calls this
        from a third thread, which can outlive the icon's."""
        global _shown
        with self._state:
            if not self._ended:
                self._up, _shown = True, self
            return self._up

    def _gone(self) -> None:
        global _shown
        with self._state:
            self._up, self._ended = False, True
            if _shown is self:
                _shown = None

    def _run(self) -> None:
        try:
            import pystray

            lit = bool(self.model.waiting)
            icon = pystray.Icon("YuriOS", _image(self._draw, lit),
                                tooltip_text(*self.model.tooltip()),
                                menu=pystray.Menu(lambda: self.items()))
            self._icon = icon
            self._lit = lit
        except Exception:                        # noqa: BLE001 - a tray must not take the house down
            log.warning("tray: the notification-area icon could not be made", exc_info=True)
            self._gone()
            self._ready.set()
            return

        def setup(icon) -> None:
            if not self._ended:
                icon.visible = True
            if not self._appeared():
                icon.stop()                      # takes it down and ends the thread
            self._ready.set()

        try:
            if not self._ended:
                icon.run(setup=setup)
        except Exception:                        # noqa: BLE001
            log.warning("tray: the notification-area icon stopped", exc_info=True)
        finally:
            self._gone()
            self._ready.set()

    def update(self) -> None:
        """Redraw what moved: the mark, the tooltip, the menu."""
        icon = self._icon
        if icon is None:
            return
        lit = bool(self.model.waiting)
        if lit != self._lit:
            icon.icon = _image(self._draw, lit)
            self._lit = lit
        icon.title = tooltip_text(*self.model.tooltip())
        icon.update_menu()

    def notify(self, summary: str, body: str) -> None:
        icon = self._icon
        if icon is not None:
            icon.notify(clip(body or summary, NOTIFY_BODY_MAX),
                        clip(summary if body else "YuriOS", NOTIFY_TITLE_MAX))

    def stop(self) -> None:
        self._gone()
        icon, self._icon = self._icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:                    # noqa: BLE001
                log.debug("tray: stopping the icon failed", exc_info=True)
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
