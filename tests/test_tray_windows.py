"""Her tray icon on Windows (SPEC §18.4.7, §45.9): the same `TrayModel` menu,
handed to pystray, with every click run on the house's loop.

pystray draws only on Windows (and is installed only there); a stand-in module
records what the icon is built from, which is the part decided here.
"""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from yurios.world import tray
from yurios.world.tray_windows import TOOLTIP_MAX, WindowsIcon, _image, tooltip_text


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
