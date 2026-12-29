"""Her tray icon on Windows (SPEC §18.4.7, §45.9): the same `TrayModel` menu,
handed to pystray, with every click run on the house's loop.

pystray draws only on Windows (and is installed only there); a stand-in module
records what the icon is built from, which is the part decided here.
"""
from __future__ import annotations

import asyncio
import sys
import threading
import types

import pytest

from yurios.world import tray, tray_windows
from yurios.world.tray_windows import (NOTIFY_BODY_MAX, NOTIFY_TITLE_MAX, TOOLTIP_MAX, WindowsIcon,
                                       _image, clip, tooltip_text)


class Item:
    def __init__(self, text, action, checked=None, enabled=True, default=False):
        self.text, self.action = text, action
        self.checked, self.enabled, self.default = checked, enabled, default


@pytest.fixture
def pystray(monkeypatch):
    module = types.ModuleType("pystray")
    module.MenuItem = Item
    module.Menu = types.SimpleNamespace(SEPARATOR="---")
    monkeypatch.setitem(sys.modules, "pystray", module)
    return module


def house(*characters):
    model = tray.TrayModel()
    model.update([{"id": cid, "name": name, "state": "IDLE", "runtime_state": "ready",
                   "desktop": out} for cid, name, out in characters])
    return model


def icon(model, loop, said):
    return WindowsIcon(model, loop,
                       on_open=lambda url: said.append(("open", url)),
                       on_toggle=lambda cid, name: said.append(("toggle", cid, name)),
                       on_close=lambda: said.append(("close",)),
                       on_stop=lambda: said.append(("stop",)),
                       draw=lambda size, lit: tray._icon(size, lit=lit))


def test_the_menu_is_the_tray_models_and_a_click_on_the_icon_opens_the_switchboard(pystray):
    loop = asyncio.new_event_loop()
    try:
        items = icon(house(("yuri", "Yuri", True), ("mei", "Mei", False)), loop, []).items()
    finally:
        loop.close()
    shape = ["---" if item == "---" else item.text for item in items]
    assert shape == ["Yuri · idle", "Mei · idle", "---", "Open the switchboard", "Help", "---",
                     "Stop YuriOS", "Close the tray"]
    yuri, mei = items[0], items[1]
    assert yuri.checked(yuri) is True and mei.checked(mei) is False
    assert [item.text for item in items if item != "---" and item.default] == \
        ["Open the switchboard"]


def test_a_click_runs_on_the_houses_loop_not_the_icons_thread(pystray):
    said: list = []
    loop = asyncio.new_event_loop()
    try:
        items = icon(house(("yuri", "Yuri", False)), loop, said).items()
        for item in items:
            if item != "---":
                item.action()                 # as pystray calls it, from its own thread
        assert said == []                     # nothing runs until the loop does
        loop.run_until_complete(asyncio.sleep(0))
    finally:
        loop.close()
    assert said == [("toggle", "yuri", "Yuri"), ("open", "/dashboard/"), ("open", "/help/"),
                    ("stop",), ("close",)]


def test_the_icon_is_the_trays_mark_in_rgba():
    resting = _image(lambda size, lit: tray._icon(size, lit=lit), False)
    assert resting.mode == "RGBA" and resting.size == (64, 64)
    argb = tray._icon(64, lit=False)
    middle = (32 * 64 + 32) * 4
    assert resting.getpixel((32, 32)) == (argb[middle + 1], argb[middle + 2], argb[middle + 3],
                                          argb[middle])


def test_a_tooltip_fits_what_the_notification_area_holds():
    assert tooltip_text("YuriOS", "") == "YuriOS"
    long = tooltip_text("YuriOS — 3 waiting", "x" * 400)
    assert len(long) == TOOLTIP_MAX and long.endswith("…")


class Shown:
    """pystray's icon: runs until stopped, and keeps what it was asked to say."""

    def __init__(self, *args, **kwargs):
        self.said, self.visible = [], False
        self._over = threading.Event()

    def run(self, setup):
        setup(self)
        self._over.wait(5)

    def notify(self, message, title=None):
        self.said.append((title, message))

    def stop(self):
        self._over.set()


def test_the_icon_is_there_to_borrow_only_while_it_is_shown(pystray):
    """The notification channel raises her messages through it (SPEC §18.4.4)."""
    pystray.Icon = Shown
    pystray.Menu = lambda build: build
    loop = asyncio.new_event_loop()
    try:
        mine = icon(house(("yuri", "Yuri", False)), loop, [])
        assert tray_windows.shown() is None
        assert mine.start() and tray_windows.shown() is mine
        mine.notify("Yuri", "still awake?")
        assert mine._icon.said == [("Yuri", "still awake?")]
        mine.stop()
        assert tray_windows.shown() is None
    finally:
        loop.close()


def test_a_notification_fits_what_windows_holds(pystray):
    """pystray raises on a title over 63 UTF-16 units or a text over 255, and an
    emoji is two units: a long name lost the whole message."""
    loop = asyncio.new_event_loop()
    try:
        mine = icon(house(("yuri", "Yuri", False)), loop, [])
        mine._icon = Shown()
        mine.notify("\U0001f49c" * 60, "\U0001f49c" * 200)
        (title, body), = mine._icon.said
    finally:
        loop.close()

    def units(text):
        return len(text.encode("utf-16-le")) // 2
    assert units(title) <= NOTIFY_TITLE_MAX and units(body) <= NOTIFY_BODY_MAX
    assert title.endswith("\U0001f49c…") and body.endswith("\U0001f49c…")
    assert clip("Yuri", 63) == "Yuri"


def test_tray_status_asks_windows_for_the_taskbar(monkeypatch):
    """It asked `busctl`, which no Windows has, and always answered that nothing
    could draw an icon, beside one that was there."""
    from yurios import cli

    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    for there in (True, False):
        monkeypatch.setattr(tray_windows, "area_present", lambda there=there: there)
        assert cli._tray_host_present() is there


def test_an_icon_windows_refused_is_not_up(pystray):
    """pystray failed as it started, and the tray still said "on" while her
    notifications went to an icon nobody could see (SPEC §18.4.4)."""
    class Refused:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, setup=None):
            raise OSError("the notification area refused")

    pystray.Icon, pystray.Menu = Refused, lambda *args: None
    loop = asyncio.new_event_loop()
    try:
        made = icon(house(("yuri", "Yuri", False)), loop, [])
        assert made.start() is False
    finally:
        loop.close()
    assert not made.up and tray_windows.shown() is None


def test_an_icon_whose_thread_ends_later_is_no_longer_shown(pystray):
    ending, late = threading.Event(), []

    class Dying:
        visible = False

        def __init__(self, *args, **kwargs):
            pass

        def run(self, setup=None):
            late.append(setup)
            setup(self)
            ending.wait(10)
            raise OSError("Explorer went away")

    pystray.Icon, pystray.Menu = Dying, lambda *args: None
    loop = asyncio.new_event_loop()
    try:
        made = icon(house(("yuri", "Yuri", False)), loop, [])
        assert made.start() is True and made.up and tray_windows.shown() is made
        owner = tray.Tray.__new__(tray.Tray)
        owner._closed, owner._win, owner.model = False, made, made.model
        assert owner.status()["state"] == "on"
        ending.set()
        made._thread.join(10)
    finally:
        loop.close()
    assert not made.up and tray_windows.shown() is None
    assert owner.status()["state"] == "off" and "stopped" in owner.status()["detail"]
    stopped = []                                       # pystray's setup thread, after the end
    late[0](types.SimpleNamespace(visible=False, stop=lambda: stopped.append(1)))
    assert stopped == [1]
    assert not made.up and tray_windows.shown() is None


@pytest.mark.parametrize("slow", ["to be made", "to appear"])
def test_an_icon_given_up_on_never_turns_up_later(pystray, slow):
    """The tray had said there was none, so nobody could update it or take it
    down (SPEC §45.9)."""
    go, stopped = threading.Event(), []

    class Slow:
        def __init__(self, *args, **kwargs):
            self.visible = False
            if slow == "to be made":
                go.wait(10)

        def run(self, setup=None):
            if slow == "to appear":
                go.wait(10)
            setup(self)

        def stop(self):
            stopped.append(self)

    pystray.Icon, pystray.Menu = Slow, lambda *args: None
    loop = asyncio.new_event_loop()
    try:
        made = icon(house(("yuri", "Yuri", False)), loop, [])
        assert made.start(timeout=0.05) is False
        go.set()
        made._thread.join(10)
    finally:
        loop.close()
    assert not made._thread.is_alive() and not made.up and tray_windows.shown() is None
    assert made._icon.visible is False
    assert bool(stopped) is (slow == "to appear")
