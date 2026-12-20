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
import threading
from collections.abc import Callable
from typing import Any

log = logging.getLogger("world.tray")

#: Windows draws a notification-area icon at 16px (32 at 200%); it scales what
#: it gets, so one drawing big enough for both is kept sharp.
ICON_SIZE = 64
#: A notification-area tooltip holds 127 characters (NOTIFYICONDATAW.szTip).
TOOLTIP_MAX = 127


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
    text = f"{title}\n{body}" if body else title
    return text if len(text) <= TOOLTIP_MAX else text[:TOOLTIP_MAX - 1] + "…"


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

    def start(self, timeout: float = 10.0) -> bool:
        self._thread = threading.Thread(target=self._run, name="tray-windows", daemon=True)
        self._thread.start()
        return self._ready.wait(timeout) and self._icon is not None

    def _run(self) -> None:
        try:
            import pystray

            lit = bool(self.model.waiting)
            self._icon = pystray.Icon("YuriOS", _image(self._draw, lit),
                                      tooltip_text(*self.model.tooltip()),
                                      menu=pystray.Menu(lambda: self.items()))
            self._lit = lit
        except Exception:                        # noqa: BLE001 - a tray must not take the house down
            log.warning("tray: the notification-area icon could not be made", exc_info=True)
            self._ready.set()
            return

        def setup(icon) -> None:
            icon.visible = True
            self._ready.set()

        try:
            self._icon.run(setup=setup)
        except Exception:                        # noqa: BLE001
            log.warning("tray: the notification-area icon stopped", exc_info=True)
        finally:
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
        if self._icon is not None:
            self._icon.notify(body or summary, summary if body else "YuriOS")

    def stop(self) -> None:
        icon, self._icon = self._icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:                    # noqa: BLE001
                log.debug("tray: stopping the icon failed", exc_info=True)
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
