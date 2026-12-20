"""The tray icon (SPEC §18.4.7).

The model half is tested everywhere. The wire half is tested against a stub
`StatusNotifierWatcher` published on the real session bus — which is the only
way to check an SNI implementation without a desktop, because the thing that
would otherwise tell you it is wrong is a GNOME shell extension silently
declining to draw anything.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import threading

import pytest

from yurios.world.tray import (
    ICON_SIZE, ITEM_PATH, MENU_PATH, WATCHER, WATCHER_PATH, Tray, TrayModel,
    _gem_argb,
)

dbus_fast = pytest.importorskip("dbus_fast")

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DBUS_SESSION_BUS_ADDRESS")
         or (os.environ.get("XDG_RUNTIME_DIR")
             and os.path.exists(f"{os.environ['XDG_RUNTIME_DIR']}/bus"))),
    reason="no session bus on this machine",
)


# --- the model, which needs no bus at all ------------------------------------


def test_an_empty_house_says_so():
    assert TrayModel().tooltip() == ("YuriOS", "No characters registered.")


def test_nobody_waiting_is_not_an_alarm():
    """`NeedsAttention` is the one status a host is allowed to make louder. It
    has to mean something, or it means nothing."""
    model = TrayModel()
    model.update([{"id": "yuri", "name": "Yuri", "state": "ready",
                   "unread": {"count": 0, "selfies": 0}}])
    assert model.status == "Active"
    assert model.tooltip()[1] == "1 of 1 awake · nobody waiting"


def test_the_tooltip_names_who_is_waiting():
    """With four in the house "3 waiting" is a number, not an answer — who is
    the part that decides whether you open it now."""
    model = TrayModel()
    model.update([
        {"id": "yuri", "name": "Yuri", "state": "ready",
         "unread": {"count": 2, "selfies": 1}},
        {"id": "adia", "name": "Adia", "state": "offline",
         "unread": {"count": 1, "selfies": 0}},
    ])
    title, body = model.tooltip()
    assert title == "YuriOS — 3 waiting"
    assert body == "Yuri · 2 waiting, one a picture\nAdia · a message"


def test_update_reports_only_real_movement():
    """The tray signals the host on change. If "no change" ever returned True
    it would redraw every few seconds forever."""
    model = TrayModel()
    rows = [{"id": "yuri", "name": "Yuri", "state": "ready",
             "unread": {"count": 0, "selfies": 0}}]
    assert model.update(rows) is True          # first sight of the house
    assert model.update(rows) is False         # nothing moved
    rows[0]["unread"] = {"count": 1, "selfies": 0}
    assert model.update(rows) is True


def _house(*rows):
    return [{"unread": {"count": 0, "selfies": 0}, "runtime_state": "ready", **row}
            for row in rows]


def test_the_menu_lists_each_character_once_then_the_board_then_close():
    """One row per name: no second list of the same names under a submenu."""
    model = TrayModel()
    model.update(_house(
        {"id": "yuri", "name": "Yuri", "state": "idle",
         "unread": {"count": 2, "selfies": 0}},
        {"id": "adia", "name": "Adia", "state": "dormant", "desktop": True},
    ))
    rows = model.menu()
    assert [r.get("label") for r in rows] == [
        "Yuri · 2 messages", "Adia · dormant", None,
        "Open the switchboard", "Help", None, "Stop YuriOS", "Close the tray"]
    assert [r.get("toggle") for r in rows[:2]] == ["yuri", "adia"]
    assert [r["checked"] for r in rows[:2]] == [False, True]
    assert rows[2] == {"separator": True}
    assert rows[3]["url"] == "/dashboard/"
    assert rows[4]["url"] == "/help/"
    assert rows[6]["stop"] is True
    assert rows[7]["close"] is True
    assert not any("children" in r for r in rows)


def test_a_row_says_the_ladder_word_and_who_wrote():
    """The switchboard's words (web/shared/activity-state.js), not new ones."""
    model = TrayModel()
    model.update(_house(
        {"id": "a", "name": "A", "state": "engaged"},
        {"id": "b", "name": "B", "state": "failed", "runtime_state": "failed"},
        {"id": "c", "name": "C", "state": "idle",
         "unread": {"count": 1, "selfies": 1}},
    ))
    rows = model.menu()
    assert [r["label"] for r in rows[:3]] == ["A · engaged", "B · attention", "C · a picture"]
    assert [r["dot"] for r in rows[:3]] == ["engaged", "attention", "waiting"]


def test_someone_not_running_is_greyed_unless_she_is_out():
    """A window over a character who is not up opens on nothing (SPEC §6.5) —
    but one already out can always be put away."""
    model = TrayModel()
    model.update(_house(
        {"id": "yuri", "name": "Yuri", "state": "idle"},
        {"id": "adia", "name": "Adia", "state": "offline", "runtime_state": "offline"},
        {"id": "mika", "name": "Mika", "state": "attention", "review_required": True},
        {"id": "sora", "name": "Sora", "state": "offline", "runtime_state": "offline",
         "desktop": True},
    ))
    assert [r["enabled"] for r in model.menu()[:4]] == [True, False, False, True]


def test_a_machine_that_cannot_open_a_window_greys_her_and_says_why_in_the_menu():
    """The click used to fail into the daemon's log (SPEC §18.4.7). The menu
    can see it coming, so it greys the switch and says why where the click was
    — a row that opens the help page — and one already out can still be put away."""
    model = TrayModel()
    house = _house({"id": "yuri", "name": "Yuri", "state": "idle"},
                   {"id": "sora", "name": "Sora", "state": "idle", "desktop": True})
    reason = "the desktop window isn't installed — ./install.sh --desktop adds it"
    assert model.update(house) is True
    assert model.update(house, window_blocked=reason) is True     # the menu moved
    assert model.update(house, window_blocked=reason) is False

    rows = model.menu()
    assert [r.get("label") for r in rows] == [
        "Yuri · idle", "Sora · idle",
        "The desktop window isn't installed — ./install.sh --desktop adds it",
        None, "Open the switchboard", "Help", None, "Stop YuriOS", "Close the tray"]
    assert [r.get("enabled", True) for r in rows[:3]] == [False, True, True]
    assert rows[2]["url"] == "/help/bodies#if-the-desktop-window-is-unavailable"
    assert not any(key in rows[2] for key in ("toggle", "close", "stop"))

    # Installed while the house runs: the next read offers her again.
    model.update(house)
    assert [r.get("label") for r in model.menu()][2] is None
    assert model.menu()[0]["enabled"] is True


def test_an_empty_house_does_not_explain_a_window_nobody_can_ask_for():
    model = TrayModel()
    model.update([], window_blocked="the house has no graphical session to open a window on")
    assert [r.get("label") for r in model.menu()] == [
        "Open the switchboard", "Help", None, "Stop YuriOS", "Close the tray"]


def test_the_reason_row_is_served_as_a_link_to_the_help_that_explains_it():
    from yurios.world.tray import _build_interfaces

    model = TrayModel()
    model.update(_house({"id": "yuri", "name": "Yuri", "state": "idle"}),
                 window_blocked="the house has no graphical session to open a window on")
    opened: list[str] = []
    toggled: list[tuple[str, str]] = []
    _, menu = _build_interfaces(model, opened.append,
                                lambda cid, name: toggled.append((cid, name)))
    _, (_, _, children) = _as_the_host_calls_it(menu, "GetLayout")(0, -1, [])
    yuri, why = (child.value for child in children[:2])
    assert yuri[1]["enabled"].value is False
    assert why[1]["label"].value == "The house has no graphical session to open a window on"
    assert why[1]["enabled"].value is True
    assert "toggle-type" not in why[1] and "icon-data" not in why[1]

    event = _as_the_host_calls_it(menu, "Event")
    for item in (yuri, why):
        event(item[0], "clicked", dbus_fast.Variant("s", ""), 0)
    assert toggled == []
    assert opened == ["/help/bodies#if-the-desktop-window-is-unavailable"]


def test_the_rows_are_served_as_ticks_with_a_dot_and_a_click_toggles_her():
    from yurios.world.tray import _build_interfaces

    model = TrayModel()
    model.update(_house(
        {"id": "yuri", "name": "Yuri", "state": "idle", "desktop": True},
        {"id": "adia", "name": "Adia", "state": "idle"},
        {"id": "sora", "name": "Sora", "state": "offline", "runtime_state": "offline"},
    ))
    opened: list[str] = []
    toggled: list[tuple[str, str]] = []
    closed: list[bool] = []
    stopped: list[bool] = []
    _, menu = _build_interfaces(model, opened.append,
                                lambda cid, name: toggled.append((cid, name)),
                                lambda: closed.append(True),
                                on_stop=lambda: stopped.append(True))
    get_layout = _as_the_host_calls_it(menu, "GetLayout")
    event = _as_the_host_calls_it(menu, "Event")

    _, (root, _, children) = get_layout(0, -1, [])
    assert root == 0
    top = [child.value for child in children]
    yuri, adia, sora = top[:3]
    assert yuri[1]["toggle-type"].value == "checkmark"
    assert yuri[1]["toggle-state"].value == 1
    assert adia[1]["toggle-state"].value == 0
    assert sora[1]["enabled"].value is False
    assert yuri[1]["icon-data"].value.startswith(b"\x89PNG\r\n\x1a\n")
    assert all(not item[2] for item in top)          # no submenus at all

    click = dbus_fast.Variant("s", "")
    event(adia[0], "clicked", click, 0)
    event(yuri[0], "clicked", click, 0)
    event(sora[0], "clicked", click, 0)              # greyed: nothing happens
    assert toggled == [("adia", "Adia"), ("yuri", "Yuri")]
    assert opened == []                              # a name is not a room any more

    board, help_row, stop, close = top[-5], top[-4], top[-2], top[-1]
    event(board[0], "clicked", click, 0)
    event(help_row[0], "clicked", click, 0)
    assert opened == ["/dashboard/", "/help/"]
    assert stopped == []
    event(stop[0], "clicked", click, 0)
    assert stopped == [True] and closed == []
    event(close[0], "clicked", click, 0)
    assert closed == [True]


def test_a_row_icon_is_a_png_gdkpixbuf_can_read():
    """GNOME decodes `icon-data` with GdkPixbuf from an encoded stream, so it
    has to be a real PNG, not the raw pixmap the tray icon itself uses."""
    import struct
    import zlib

    from yurios.world.tray import ROW_ICON_SIZE, _dot

    png = _dot("idle")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    width, height, depth, colour = struct.unpack(">IIBB", png[16:26])
    assert (width, height, depth, colour) == (ROW_ICON_SIZE, ROW_ICON_SIZE, 8, 6)
    length = struct.unpack(">I", png[33:37])[0]
    assert png[37:41] == b"IDAT"
    pixels = zlib.decompress(png[41:41 + length])
    assert len(pixels) == ROW_ICON_SIZE * (1 + ROW_ICON_SIZE * 4)
    middle = ROW_ICON_SIZE // 2 * (1 + ROW_ICON_SIZE * 4) + 1 + ROW_ICON_SIZE // 2 * 4
    assert pixels[middle:middle + 4] == bytes((0x76, 0xE8, 0xBD, 0xFF))   # --mint, opaque


@pytest.mark.asyncio
async def test_opening_the_menu_reads_the_house_fresh():
    """A window closed from its own ✕ between two polls must not still be
    ticked the moment you look."""
    from yurios.world.tray import _build_interfaces

    model = TrayModel()
    house = _house({"id": "yuri", "name": "Yuri", "state": "idle", "desktop": True})
    model.update(house)

    async def refresh():
        model.update(house)

    _, menu = _build_interfaces(model, lambda url: None, refresh=refresh)
    about_to_show = _as_the_host_calls_it(menu, "AboutToShow")
    get_layout = _as_the_host_calls_it(menu, "GetLayout")
    await about_to_show(0)
    get_layout(0, -1, [])

    house[0]["desktop"] = False                     # she was closed from her ✕
    assert await about_to_show(0) is True
    _, (_, _, children) = get_layout(0, -1, [])
    assert children[0].value[1]["toggle-state"].value == 0


def _as_the_host_calls_it(interface, name):
    """Call a `@method` and get its reply.

    Called from Python, dbus-fast's wrapper runs the method and drops what it
    returns; the reply the host actually receives comes from the descriptor the
    decorator left behind. `AboutToShow` is a method whose *return value* is the
    whole behaviour, so the test has to ask for it the way the wire does.
    """
    from dbus_fast.service import ServiceInterface

    for descriptor in ServiceInterface._get_methods(interface):
        if descriptor.name == name:
            return lambda *args: descriptor.fn(interface, *args)
    raise AssertionError(f"no such method: {name}")


@pytest.mark.asyncio
async def test_a_menu_nothing_has_moved_in_is_not_rebuilt_between_click_and_popup():
    """What `AboutToShow` returns is what the click waits for.

    True means "drop the copy you are holding and re-read the layout", so a host
    that asks it on every open — GNOME's does, right before drawing — was tearing
    the popup down and rebuilding it from the wire every time, including the
    common case where nobody had written since the last look.
    """
    from yurios.world.tray import _build_interfaces

    model = TrayModel()
    house = [{"id": "yuri", "name": "Yuri", "state": "ready",
              "unread": {"count": 0, "selfies": 0}}]
    model.update(house)
    _, menu = _build_interfaces(model, lambda url: None)
    about_to_show = _as_the_host_calls_it(menu, "AboutToShow")
    get_layout = _as_the_host_calls_it(menu, "GetLayout")

    assert await about_to_show(0) is True               # read nothing, so keep nothing
    revision = get_layout(0, -1, [])[0]

    assert await about_to_show(0) is False              # keep the one you have
    assert get_layout(0, -1, [])[0] == revision   # …it is still current

    house[0]["unread"] = {"count": 1, "selfies": 0}
    model.update(house)

    assert await about_to_show(0) is True               # a message arrived
    assert get_layout(0, -1, [])[0] > revision
    assert await about_to_show(0) is False              # and once redrawn, drawn


def test_the_item_offers_no_activate_so_the_menu_opens_on_the_press():
    """An `Activate` method is what makes a left click slow.

    GNOME's AppIndicator extension introspects for one and, finding it, refuses
    to open the menu until the double-click interval has elapsed — in case a
    second click is coming that it should turn into an Activate instead. That
    interval is a desktop setting, three quarters of a second where this was
    found, and it is the whole of the delay between the click and the names.
    """
    from dbus_fast.service import ServiceInterface

    from yurios.world.tray import _build_interfaces

    item, _ = _build_interfaces(TrayModel(), lambda url: None)
    offered = {descriptor.name for descriptor in ServiceInterface._get_methods(item)}

    assert "Activate" not in offered
    assert "SecondaryActivate" in offered      # the middle click still goes there


def test_the_icon_is_a_well_formed_argb_pixmap():
    """SNI takes raw ARGB32, not a PNG — a wrong length is a blank tray icon
    and no error anywhere."""
    for size in (ICON_SIZE, ICON_SIZE * 2):
        for lit in (False, True):
            px = _gem_argb(size, lit=lit)
            assert len(px) == size * size * 4
            assert px[0] == 0                      # corner is outside the ◇
            centre = (size // 2 * size + size // 2) * 4
            assert px[centre] == 255               # …and its heart is opaque
    heart = (ICON_SIZE // 2 * ICON_SIZE + ICON_SIZE // 2) * 4
    assert _gem_argb(ICON_SIZE, lit=True)[heart + 1:heart + 4] == bytes((0xD7, 0xFF, 0x58))
    assert _gem_argb(ICON_SIZE)[heart + 1:heart + 4] != bytes((0xD7, 0xFF, 0x58))


def test_the_lit_icon_glows_and_the_resting_one_does_not():
    """Waiting is the same mark switched on: at the very edge of the canvas,
    past the ink, the lit one has a halo the resting one has not — and the menu
    row's copy, drawn without it, is as clear there as the resting one."""
    edge = ICON_SIZE // 2 * ICON_SIZE * 4              # the middle row's first pixel
    resting = _gem_argb(ICON_SIZE)[edge]
    assert _gem_argb(ICON_SIZE, lit=True)[edge] > resting + 32
    assert _gem_argb(ICON_SIZE, lit=True, glow=False)[edge] == resting


# --- the wire ----------------------------------------------------------------


class FakeRegistry:
    def __init__(self, records):
        self._records = records

    def list(self):
        return self._records


class FakeHost:
    """Just enough host: the tray only ever calls `registry.list()` and
    `summary()`. That it needs nothing else is the presence guarantee — there is
    no client, no request and no subscriber anywhere in this object."""

    def __init__(self, rows):
        self.rows = rows
        self.registry = FakeRegistry(list(rows))
        self.summary_calls = 0

    def summary(self, record):
        self.summary_calls += 1
        return record


async def _skip_if_a_real_watcher_is_running():
    """For the tests whose premise is that nothing is hosting a tray.

    Once the AppIndicator extension is installed, gnome-shell owns the watcher
    name and the tray registers with it for real — which is the feature working,
    and would read as these tests failing.
    """
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus

    bus = await MessageBus(bus_type=BusType.SESSION).connect()
    try:
        reply = await bus.call(
            __import__("dbus_fast").Message(
                destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus", member="NameHasOwner",
                signature="s", body=[WATCHER]))
        if reply.body[0]:
            pytest.skip("a real tray host is running on this session")
    finally:
        bus.disconnect()


async def _stub_watcher(bus):
    """A StatusNotifierWatcher that records who registered with it.

    Skips rather than fails when the name is already taken. The two ways that
    happens are both real: a second copy of this suite running concurrently,
    and — the one that matters — a machine where the AppIndicator extension is
    actually installed, so gnome-shell owns the name. A test that goes red on
    the only desktop where the feature works is worse than no test.
    """
    from dbus_fast import NameFlag, RequestNameReply
    from dbus_fast.service import ServiceInterface, method

    registered: list[str] = []

    class Watcher(ServiceInterface):
        def __init__(self):
            super().__init__(WATCHER)

        @method()
        def RegisterStatusNotifierItem(self, service: "s"):   # noqa: N802
            registered.append(service)

    bus.export(WATCHER_PATH, Watcher())
    reply = await bus.request_name(WATCHER, NameFlag.DO_NOT_QUEUE)
    if reply != RequestNameReply.PRIMARY_OWNER:
        pytest.skip("a real StatusNotifierWatcher already owns the name here")
    return registered


@pytest.mark.asyncio
async def test_the_tray_registers_and_serves_what_a_host_would_ask_for():
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus

    watcher_bus = await MessageBus(bus_type=BusType.SESSION).connect()
    registered = await _stub_watcher(watcher_bus)

    opened: list[str] = []
    host = FakeHost([
        {"id": "yuri", "name": "Yuri", "state": "ready",
         "unread": {"count": 2, "selfies": 1}},
        {"id": "adia", "name": "Adia", "state": "ready",
         "unread": {"count": 0, "selfies": 0}},
    ])
    tray = Tray(host, base_url="http://127.0.0.1:8768",
                poll_seconds=0.05, opener=opened.append)
    try:
        detail = await tray.start()
        assert detail == "on · registered"
        # `in`, not `==`: publishing the watcher name on a real session bus
        # collects every indicator on the machine that has been waiting for a
        # tray host — on a stock Ubuntu desktop, update-notifier and livepatch
        # arrive within milliseconds. Only our own registration is ours to assert.
        assert tray.bus.unique_name in registered

        # Read it back exactly as a tray host does.
        reader = await MessageBus(bus_type=BusType.SESSION).connect()
        name = tray.bus.unique_name
        introspection = await reader.introspect(name, ITEM_PATH)
        item = reader.get_proxy_object(name, ITEM_PATH, introspection).get_interface(
            "org.kde.StatusNotifierItem")

        assert await item.get_id() == "yurios"
        assert await item.get_category() == "ApplicationStatus"
        assert await item.get_status() == "NeedsAttention"      # two are waiting
        assert await item.get_menu() == MENU_PATH

        pixmaps = await item.get_icon_pixmap()
        assert [(w, h) for w, h, _ in pixmaps] == [(ICON_SIZE, ICON_SIZE),
                                                   (ICON_SIZE * 2, ICON_SIZE * 2)]
        for width, height, pixels in pixmaps:
            assert len(pixels) == width * height * 4

        _, _, title, body = await item.get_tool_tip()
        assert title == "YuriOS — 2 waiting"
        assert "Yuri" in body

        # …and the menu, through com.canonical.dbusmenu.
        menu_introspection = await reader.introspect(name, MENU_PATH)
        menu = reader.get_proxy_object(
            name, MENU_PATH, menu_introspection).get_interface(
                "com.canonical.dbusmenu")
        assert await menu.call_about_to_show(0) is True
        revision, layout = await menu.call_get_layout(0, -1, [])
        assert await menu.call_about_to_show_group([0]) == [[], []]
        assert revision >= 1
        root_id, _, children = layout
        assert root_id == 0
        labels = [child.value[1]["label"].value for child in children
                  if "label" in child.value[1]]
        assert labels == ["Yuri · 2 waiting, one a picture", "Adia · ready",
                          "Open the switchboard", "Close the tray"]

        # The board row opens the board.
        board = next(child.value[0] for child in children
                     if child.value[1].get("label")
                     and child.value[1]["label"].value == "Open the switchboard")
        await menu.call_event(board, "clicked", dbus_fast.Variant("s", ""), 0)
        assert opened == ["http://127.0.0.1:8768/dashboard/"]

        reader.disconnect()
    finally:
        await tray.stop()
        watcher_bus.disconnect()


@pytest.mark.asyncio
async def test_the_tray_takes_no_presence_and_opens_no_socket():
    """The constraint the whole design turns on (SPEC §18.4.5).

    A tray sits in the corner for days. If reading it counted as being in the
    room, Gate 2 would suppress every reach-out as an interruption of a
    conversation already under way — the icon would silence exactly what it
    exists to advertise. It reads the host in-process, so there is no request to
    post a signal from.
    """
    host = FakeHost([{"id": "yuri", "name": "Yuri", "state": "ready",
                      "unread": {"count": 0, "selfies": 0}}])
    host.signals_posted = 0
    tray = Tray(host, poll_seconds=0.05, opener=lambda _: None)
    try:
        await tray.start()
        await asyncio.sleep(0.2)               # several polls
        assert host.summary_calls > 1          # it really did poll
        assert host.signals_posted == 0        # …and told her nothing about it
    finally:
        await tray.stop()


@pytest.mark.asyncio
async def test_no_tray_host_is_not_an_error():
    """On GNOME the watcher appears when the shell extension loads, at login —
    reliably after a daemon started from a terminal. Booting into "no watcher"
    is the normal case, not a failure, and the tray has to keep looking."""
    await _skip_if_a_real_watcher_is_running()
    host = FakeHost([])
    tray = Tray(host, poll_seconds=0.05, opener=lambda _: None)
    try:
        detail = await tray.start()            # nothing owns the watcher name
        assert detail == "on · waiting for a tray host"
        assert tray._registered is False
        await asyncio.sleep(0.15)              # keeps polling rather than dying
        assert tray._task is not None and not tray._task.done()
    finally:
        await tray.stop()


@pytest.mark.asyncio
async def test_the_daemon_brings_the_tray_up_on_its_own(tmp_path, monkeypatch):
    """End to end: `yurios restart` and the icon is there.

    The protocol tests above prove the wire is right; this proves the daemon
    actually walks it. Between them is the failure this feature kept having —
    every piece correct, and nothing on screen.
    """
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus

    from yurios.characters.registry import CharacterRegistry
    from yurios.world.config import Config
    from yurios.world.host import create_host_app
    from tests.test_host import fake_character_app, record

    watcher_bus = await MessageBus(bus_type=BusType.SESSION).connect()
    registered = await _stub_watcher(watcher_bus)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)

    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    app = create_host_app(
        Config(data_dir=tmp_path, _env_file=None, tray_enabled=True), registry)
    try:
        # The lifespan directly, not through TestClient: TestClient drives the
        # app on its own event loop in a portal thread, and a D-Bus connection
        # belongs to the loop that opened it — mixing the two hands asyncio a
        # file descriptor its selector never registered.
        async with app.router.lifespan_context(app):
            tray = app.state.tray
            assert tray is not None, "the daemon did not build a tray"
            assert tray.bus.unique_name in registered
            assert [c["name"] for c in tray.model.characters] == ["Yuri"]
    finally:
        watcher_bus.disconnect()


@pytest.mark.asyncio
async def test_the_tray_can_be_turned_off(tmp_path, monkeypatch):
    from yurios.characters.registry import CharacterRegistry
    from yurios.world.config import Config
    from yurios.world.host import create_host_app
    from tests.test_host import fake_character_app, record

    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    app = create_host_app(
        Config(data_dir=tmp_path, _env_file=None, tray_enabled=False), registry)
    async with app.router.lifespan_context(app):
        assert app.state.tray is None


@pytest.mark.asyncio
async def test_it_finds_a_tray_host_that_arrives_later():
    """The sequence a first install actually goes through.

    `install.sh` installs the shell extension, but gnome-shell only reads
    extensions at session start — so the daemon comes up with no watcher on the
    bus, and the watcher appears at the next login, with the daemon already
    running. If registration were a one-shot at startup the icon would need a
    `yurios restart` that nobody would know to run, and the honest description
    of the feature would be "works on the third try".
    """
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus

    await _skip_if_a_real_watcher_is_running()
    host = FakeHost([{"id": "yuri", "name": "Yuri", "state": "ready",
                      "unread": {"count": 1, "selfies": 0}}])
    tray = Tray(host, poll_seconds=0.05, opener=lambda _: None)
    watcher_bus = None
    try:
        assert await tray.start() == "on · waiting for a tray host"

        # …the user logs out and back in; gnome-shell loads the extension.
        watcher_bus = await MessageBus(bus_type=BusType.SESSION).connect()
        registered = await _stub_watcher(watcher_bus)

        for _ in range(40):                     # ~2s of polling
            await asyncio.sleep(0.05)
            if tray._registered:
                break
        assert tray._registered, "the tray never noticed the host appear"
        assert tray.bus.unique_name in registered
    finally:
        await tray.stop()
        if watcher_bus is not None:
            watcher_bus.disconnect()


# --- the switch, from the command line ---------------------------------------


def test_tray_off_and_on_write_the_env(tmp_path, monkeypatch, capsys):
    """`yurios tray off` has to be the reversible one: it touches this project's
    .env and nothing on the desktop."""
    from yurios import cli

    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    (tmp_path / ".env").write_text("PORT=8768\n", encoding="utf-8")

    assert cli.command_tray(argparse.Namespace(action="off", yes=False)) == 0
    assert "TRAY_ENABLED=false" in (tmp_path / ".env").read_text()

    assert cli.command_tray(argparse.Namespace(action="on", yes=False)) == 0
    body = (tmp_path / ".env").read_text()
    assert "TRAY_ENABLED=true" in body
    assert "TRAY_ENABLED=false" not in body      # replaced, not appended twice
    assert "PORT=8768" in body                   # …and nothing else disturbed


def test_removing_the_tray_host_refuses_to_run_unattended(tmp_path, monkeypatch, capsys):
    """`remove` uninstalls a system package other programs may be using for
    their own icons. That is not something to do to a pipe."""
    from yurios import cli

    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    (tmp_path / ".env").write_text("PORT=8768\n", encoding="utf-8")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    ran: list[list[str]] = []
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: ran.append(a[0]))

    assert cli.command_tray(argparse.Namespace(action="remove", yes=False)) == 1
    assert ran == []
    assert "TRAY_ENABLED" not in (tmp_path / ".env").read_text()
    assert "Refusing unattended removal" in capsys.readouterr().err


class FakeWindows:
    """`DesktopWindows`' calls the tray makes, and nothing else."""

    def __init__(self, *out, blocked=None):
        self.out = set(out)
        self.blocked = blocked
        self.ended: dict[str, int] = {}
        self.calls: list[tuple] = []

    def unavailable(self):
        return self.blocked

    def is_open(self, character_id):
        return character_id in self.out

    def exit_code(self, character_id):
        return self.ended.get(character_id)

    def open(self, character_id, *, title=None):
        self.calls.append(("open", character_id, title))
        self.out.add(character_id)
        return True

    def close(self, character_id):
        self.calls.append(("close", character_id))
        return self.out.discard(character_id) is None


class Said:
    """A notifier that records instead of raising a real notification."""

    def __init__(self):
        self.lines: list[tuple[str, str]] = []

    async def __call__(self, summary, body):
        self.lines.append((summary, body))


async def _settle(tray):
    """Let a click's background work — a window being watched — finish."""
    while tray._jobs:
        await asyncio.gather(*list(tray._jobs))


@pytest.mark.asyncio
async def test_slow_tray_summary_leaves_host_loop_responsive():
    main_thread = threading.get_ident()
    started = threading.Event()
    release = threading.Event()

    class SlowHost(FakeHost):
        def summary(self, record):
            assert threading.get_ident() != main_thread
            started.set()
            assert release.wait(3)
            return super().summary(record)

    tray = Tray(SlowHost([{"id": "yuri", "name": "Yuri", "state": "idle"}]))
    refresh = asyncio.create_task(tray._refresh())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        assert not refresh.done()
    finally:
        release.set()
        await refresh
    assert tray.model.characters[0]["id"] == "yuri"


@pytest.mark.asyncio
async def test_the_tray_marks_who_is_out_on_the_desktop():
    host = FakeHost(_house({"id": "yuri", "name": "Yuri", "state": "idle"},
                           {"id": "adia", "name": "Adia", "state": "idle"}))
    tray = Tray(host, opener=lambda _: None, windows=FakeWindows("adia"))
    await tray._refresh()
    assert [r["checked"] for r in tray.model.menu()[:2]] == [False, True]
    assert "desktop" not in host.rows[0]           # the host's own rows are untouched


@pytest.mark.asyncio
async def test_a_click_floats_her_and_the_next_puts_her_away():
    windows = FakeWindows()
    said = Said()
    tray = Tray(FakeHost(_house({"id": "yuri", "name": "Yuri", "state": "idle"})),
                opener=lambda _: None, windows=windows, notifier=said,
                start_grace=0.01)
    await tray._toggle_now("yuri", "Yuri")
    assert tray.model.menu()[0]["checked"] is True
    await _settle(tray)                            # watched as it opened: still up
    await tray._toggle_now("yuri", "Yuri")
    assert windows.calls == [("open", "yuri", "Yuri"), ("close", "yuri")]
    assert tray.model.menu()[0]["checked"] is False
    assert said.lines == []                        # nothing went wrong, nothing said


@pytest.mark.asyncio
async def test_the_menu_greys_her_before_the_click_when_no_window_can_open():
    """Read off the host's own `DesktopWindows` at every refresh, so installing
    the extra while the house runs brings the switch back without a restart."""
    windows = FakeWindows(blocked="the house has no graphical session to open a window on")
    tray = Tray(FakeHost(_house({"id": "yuri", "name": "Yuri", "state": "idle"})),
                opener=lambda _: None, windows=windows)
    await tray._refresh()
    rows = tray.model.menu()
    assert rows[0]["enabled"] is False
    assert rows[1]["label"] == "The house has no graphical session to open a window on"

    windows.blocked = None
    await tray._refresh()
    assert tray.model.menu()[0]["enabled"] is True
    assert tray.model.menu()[1] == {"separator": True}


@pytest.mark.asyncio
async def test_a_window_that_cannot_open_is_said_not_only_logged():
    """It used to be logged and nothing else: the row ticked, unticked, and the
    reason sat in `yurios log`. A click the menu could not foresee — the reason
    arriving between a refresh and the click — is now a notification."""
    from yurios.world.desktop_windows import WindowUnavailable

    class NoScreen(FakeWindows):
        def open(self, character_id, *, title=None):
            raise WindowUnavailable("the house has no graphical session to open a window on")

    said = Said()
    tray = Tray(FakeHost(_house({"id": "yuri", "name": "Yuri", "state": "idle"})),
                opener=lambda _: None, windows=NoScreen(), notifier=said)
    await tray._toggle_now("yuri", "Yuri")         # said, not raised
    assert tray.model.menu()[0]["checked"] is False
    assert said.lines == [("Couldn't float Yuri",
                           "The house has no graphical session to open a window on")]
    assert tray._jobs == set()                     # nothing opened, nothing to watch


@pytest.mark.asyncio
async def test_a_window_that_will_not_close_is_said_too():
    class Stuck(FakeWindows):
        def close(self, character_id):
            raise OSError("permission denied")

    said = Said()
    tray = Tray(FakeHost(_house({"id": "yuri", "name": "Yuri", "state": "idle"})),
                opener=lambda _: None, windows=Stuck("yuri"), notifier=said)
    await tray._toggle_now("yuri", "Yuri")
    assert said.lines == [("Couldn't put Yuri away", "Permission denied")]


@pytest.mark.asyncio
async def test_a_window_that_dies_as_it_opens_is_said():
    """The spawn succeeding says nothing about the window: Qt's web engine can
    still fail to come up, and the process exits with its reason in the log."""
    class DiesOnStart(FakeWindows):
        def open(self, character_id, *, title=None):
            super().open(character_id, title=title)
            self.out.discard(character_id)
            self.ended[character_id] = 1
            return True

    said = Said()
    tray = Tray(FakeHost(_house({"id": "yuri", "name": "Yuri", "state": "idle"})),
                opener=lambda _: None, windows=DiesOnStart(), notifier=said,
                start_grace=0.01)
    await tray._toggle_now("yuri", "Yuri")
    await _settle(tray)
    assert said.lines == [("Yuri's window closed as it opened",
                           "It exited with status 1. `yurios log` has the reason.")]
    assert tray.model.menu()[0]["checked"] is False


@pytest.mark.asyncio
async def test_a_window_closed_by_hand_straight_away_is_not_an_error():
    class ClosedByHand(FakeWindows):
        def open(self, character_id, *, title=None):
            super().open(character_id, title=title)
            self.out.discard(character_id)
            self.ended[character_id] = 0
            return True

    said = Said()
    tray = Tray(FakeHost(_house({"id": "yuri", "name": "Yuri", "state": "idle"})),
                opener=lambda _: None, windows=ClosedByHand(), notifier=said,
                start_grace=0.01)
    await tray._toggle_now("yuri", "Yuri")
    await _settle(tray)
    assert said.lines == []


@pytest.mark.asyncio
async def test_a_window_still_being_watched_goes_with_the_tray():
    tray = Tray(FakeHost(_house({"id": "yuri", "name": "Yuri", "state": "idle"})),
                opener=lambda _: None, windows=FakeWindows(), notifier=Said(),
                start_grace=60)
    await tray._toggle_now("yuri", "Yuri")
    (watch,) = tray._jobs
    await tray.stop()
    await asyncio.gather(watch, return_exceptions=True)
    assert watch.cancelled()


@pytest.mark.asyncio
async def test_closing_the_tray_from_its_menu_is_not_cancelled_by_itself():
    """"Close the tray" is one of the click jobs `stop()` cancels — all but itself."""
    tray = Tray(FakeHost([]), opener=lambda _: None)
    tray._close()
    await _settle(tray)
    assert tray.status()["state"] == "off"


@pytest.mark.asyncio
async def test_a_notification_goes_out_on_the_trays_own_bus(monkeypatch):
    """freedesktop `Notify`, over the bus the tray already holds. Aimed at a stub
    here rather than at the notification daemon of whoever runs the suite."""
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import ServiceInterface, method

    from yurios.world import tray as tray_module

    heard: list[tuple] = []

    class Notifications(ServiceInterface):
        def __init__(self):
            super().__init__(tray_module.NOTIFY_INTERFACE)

        @method()
        def Notify(self, app_name: "s", replaces_id: "u", app_icon: "s",   # noqa: N802
                   summary: "s", body: "s", actions: "as", hints: "a{sv}",
                   expire_timeout: "i") -> "u":
            heard.append((app_name, hints["image-path"].value, summary, body,
                          hints["urgency"].value, expire_timeout, "desktop-entry" in hints))
            return 7

    stub = await MessageBus(bus_type=BusType.SESSION).connect()
    stub.export(tray_module.NOTIFY_PATH, Notifications())
    monkeypatch.setattr(tray_module, "NOTIFY_SERVICE", stub.unique_name)
    tray = Tray(FakeHost([]), opener=lambda _: None, icon="/cache/yurios/icon.png")
    tray.bus = await MessageBus(bus_type=BusType.SESSION).connect()
    try:
        await tray._notify_on_bus("Couldn't float Yuri", "a <reason> & more")
        # YuriOS's icon by path, as the picture beside the text; no
        # desktop-entry hint, which GNOME 50 silences.
        assert heard == [("YuriOS", "/cache/yurios/icon.png", "Couldn't float Yuri",
                          "a &lt;reason&gt; &amp; more", 1, tray_module.NOTIFY_TIMEOUT_MS,
                          False)]

        # No notification daemon answering is an error the click logs, not a crash.
        monkeypatch.setattr(tray_module, "NOTIFY_SERVICE", "org.yurios.NobodyHere")
        with pytest.raises(RuntimeError):
            await tray._notify_on_bus("Couldn't float Yuri", "why")
        await tray._say("Couldn't float Yuri", "why")         # swallowed and logged
    finally:
        tray.bus.disconnect()
        stub.disconnect()


@pytest.mark.asyncio
async def test_closing_the_tray_says_so_on_the_boot_panel():
    tray = Tray(FakeHost([]), opener=lambda _: None)
    await tray._close_now()
    assert tray.status()["state"] == "off"
    assert "closed from its menu" in tray.status()["detail"]


def test_a_tray_link_signs_the_browser_in_with_a_one_time_code():
    """With an owner token, loopback is asked for it too (SPEC §11.1); the tray's
    browser may never have been paired. Its link carries a single-use code from
    the host's own boundary — and never the token itself."""
    from urllib.parse import parse_qs, urlsplit

    from yurios.security import OwnerBoundary

    token = "owner-token-with-at-least-thirty-two-characters"
    host = FakeHost([])
    host.owner_boundary = OwnerBoundary(token)
    opened: list[str] = []
    tray = Tray(host, base_url="http://127.0.0.1:8768", opener=opened.append)
    tray._open_path("/characters/yuri/text/")

    (url,) = opened
    assert token not in url
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    assert parts.path == "/auth"
    assert query["next"] == ["/characters/yuri/text/"]
    assert host.owner_boundary.redeem(query["code"][0]) is True
    assert host.owner_boundary.redeem(query["code"][0]) is False


def test_a_tokenless_house_opens_the_page_itself():
    opened: list[str] = []
    tray = Tray(FakeHost([]), base_url="http://127.0.0.1:8768", opener=opened.append)
    tray._open_path("/dashboard/")
    assert opened == ["http://127.0.0.1:8768/dashboard/"]


def test_the_cli_asks_the_daemon_about_the_tray_as_the_owner(monkeypatch, capsys):
    """`/api/tray` sits behind the owner boundary, loopback included once a token
    is set: an unauthenticated ask reads as a broken tray."""
    from types import SimpleNamespace

    import httpx

    from yurios import cli

    token = "owner-token-with-at-least-thirty-two-characters"
    seen: list[dict] = []

    def get(url, **kwargs):
        seen.append(kwargs.get("headers") or {})
        return httpx.Response(200, json={"state": "on", "detail": "registered"})

    monkeypatch.setattr(cli.httpx, "get", get)
    cli._report_tray(SimpleNamespace(host="127.0.0.1", port=8768, owner_token=token))
    assert seen == [{"Authorization": f"Bearer {token}"}]
    assert "Her tray icon is up" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_stop_yurios_says_so_and_then_stops_the_house():
    """A double-clicked AppImage has no terminal to type `yurios stop` in, so the
    menu stops the house the same way (SPEC §18.4.7) — and says so first, since
    once the signal lands there is no house left to raise a notification from."""
    order: list[str] = []

    async def said(summary, body):
        order.append(f"said: {summary}")

    tray = Tray(FakeHost(_house({"id": "yuri", "name": "Yuri", "state": "idle"})),
                opener=lambda _: None, notifier=said,
                stopper=lambda: order.append("stopped"))
    tray._stop_house()
    while tray._jobs:
        await asyncio.gather(*list(tray._jobs))
    assert order == ["said: Stopping YuriOS", "stopped"]


@pytest.mark.asyncio
async def test_a_stop_that_cannot_signal_says_why():
    said_lines: list[tuple[str, str]] = []

    async def said(summary, body):
        said_lines.append((summary, body))

    def refused():
        raise PermissionError("Operation not permitted")

    tray = Tray(FakeHost([]), opener=lambda _: None, notifier=said, stopper=refused)
    tray._stop_house()
    while tray._jobs:
        await asyncio.gather(*list(tray._jobs))
    assert said_lines[-1] == ("YuriOS could not stop", "Operation not permitted")


def test_request_stop_signals_whoever_holds_the_house(tmp_path, monkeypatch):
    """The supervisor when there is one — it stops the server and starts nothing
    again — and the server itself when it runs in the foreground."""
    from yurios import daemon

    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(daemon.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    monkeypatch.setattr(daemon, "running_pid", lambda path: 4242)
    assert daemon.request_stop(tmp_path) == 4242
    monkeypatch.setattr(daemon, "running_pid", lambda path: None)
    assert daemon.request_stop(tmp_path) == daemon.os.getpid()
    assert sent == [(4242, daemon.signal.SIGTERM), (daemon.os.getpid(), daemon.signal.SIGTERM)]


def test_a_click_the_host_cached_lands_on_the_same_action_after_the_rows_move():
    """The host clicks by the id it drew the menu with. Ids by position made a
    cached "Close the tray" the new "Stop YuriOS" once a character was added
    between the drawing and the click."""
    from yurios.world.tray import _build_interfaces

    model = TrayModel()
    model.update(_house({"id": "yuri", "name": "Yuri", "state": "idle"}))
    stopped: list[bool] = []
    closed: list[bool] = []
    toggled: list[str] = []
    _, menu = _build_interfaces(model, lambda path: None,
                                lambda cid, name: toggled.append(cid),
                                lambda: closed.append(True), None,
                                lambda: stopped.append(True))
    event = _as_the_host_calls_it(menu, "Event")
    drawn = {row.get("label"): item_id for item_id, row in menu._items.items()}

    model.update(_house({"id": "adia", "name": "Adia", "state": "idle"},
                        {"id": "yuri", "name": "Yuri", "state": "idle",
                         "unread": {"count": 2, "selfies": 0}}),
                 window_blocked="the house has no graphical session to open a window on")
    assert menu.rebuild()

    click = dbus_fast.Variant("s", "")
    event(drawn["Close the tray"], "clicked", click, 0)
    assert closed == [True] and stopped == []
    event(drawn["Stop YuriOS"], "clicked", click, 0)
    assert stopped == [True]
    assert menu._items[drawn["Yuri · idle"]]["label"] == "Yuri · 2 messages"


def test_a_row_that_has_gone_keeps_its_id_and_a_click_on_it_does_nothing():
    from yurios.world.tray import _build_interfaces

    model = TrayModel()
    model.update(_house({"id": "yuri", "name": "Yuri", "state": "idle"},
                        {"id": "adia", "name": "Adia", "state": "idle"}))
    toggled: list[str] = []
    _, menu = _build_interfaces(model, lambda path: None,
                                lambda cid, name: toggled.append(cid))
    adia = next(i for i, row in menu._items.items() if row.get("toggle") == "adia")
    model.update(_house({"id": "yuri", "name": "Yuri", "state": "idle"}))
    assert menu.rebuild()
    assert adia not in menu._items
    _as_the_host_calls_it(menu, "Event")(adia, "clicked", dbus_fast.Variant("s", ""), 0)
    assert toggled == []
    # …and it is never handed to another row, however the menu grows.
    model.update(_house({"id": "yuri", "name": "Yuri", "state": "idle"},
                        {"id": "sora", "name": "Sora", "state": "idle"}))
    menu.rebuild()
    assert adia not in menu._items
