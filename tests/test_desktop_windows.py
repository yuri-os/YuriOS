"""Floating a character from the running house (SPEC §6.5).

The switchboard and the tray ask the host for a window; the host spawns
`python -m yurios.world --attach <id>` and keeps the handle. Nothing here starts
a real window: the spawn is a fake, and the attach-side URL is a pure function.
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from yurios.characters import CharacterRegistry
from yurios.desktop import window as desktop_window
from yurios.world import window
from yurios.world.config import Config
from yurios.world import desktop_windows
from yurios.world.desktop_windows import DesktopWindows, WindowUnavailable
from yurios.world.host import create_host_app

from tests.test_host import fake_character_app, record


class FakeProc:
    _next_pid = 1000

    def __init__(self, argv, **kwargs):
        self.argv = argv
        self.kwargs = kwargs
        self.returncode = None
        self.terminated = False
        FakeProc._next_pid += 1
        self.pid = FakeProc._next_pid

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class Spawner:
    def __init__(self):
        self.procs: list[FakeProc] = []

    def __call__(self, argv, **kwargs):
        proc = FakeProc(argv, **kwargs)
        self.procs.append(proc)
        return proc


# --- the window manager ------------------------------------------------------


def test_a_window_is_the_attach_entry_point_aimed_at_this_house():
    spawn = Spawner()
    windows = DesktopWindows("0.0.0.0", 9100, spawn=spawn, python="/py", check=lambda: None)

    assert windows.open("yuri", title="Yuri") is True

    proc = spawn.procs[0]
    assert proc.argv == ["/py", "-m", "yurios.world", "--attach", "yuri", "--title", "Yuri"]
    # The window must reach the server that is running, not whatever .env says now.
    assert proc.kwargs["env"]["HOST"] == "0.0.0.0"
    assert proc.kwargs["env"]["PORT"] == "9100"
    assert proc.kwargs["stdin"] is subprocess.DEVNULL


def test_a_second_click_does_not_stack_a_second_copy_of_her():
    spawn = Spawner()
    windows = DesktopWindows("127.0.0.1", 8768, spawn=spawn, check=lambda: None)

    assert windows.open("yuri") is True
    assert windows.open("yuri") is False
    assert len(spawn.procs) == 1
    assert windows.open("mika") is True            # another character is another window


def test_a_window_closed_by_hand_can_be_opened_again():
    spawn = Spawner()
    windows = DesktopWindows("127.0.0.1", 8768, spawn=spawn, check=lambda: None)
    windows.open("yuri")
    spawn.procs[0].returncode = 0                  # the user closed it

    assert windows.is_open("yuri") is False
    assert windows.open("yuri") is True
    assert len(spawn.procs) == 2


def test_the_windows_go_when_the_house_does():
    spawn = Spawner()
    windows = DesktopWindows("127.0.0.1", 8768, spawn=spawn, check=lambda: None)
    windows.open("yuri")
    windows.open("mika")

    windows.close_all()

    assert all(proc.terminated for proc in spawn.procs)
    assert not windows.is_open("yuri") and not windows.is_open("mika")


def test_a_machine_that_cannot_open_a_window_says_so_instead_of_spawning():
    spawn = Spawner()
    windows = DesktopWindows("127.0.0.1", 8768, spawn=spawn, check=lambda: "no pywebview")
    with pytest.raises(WindowUnavailable, match="no pywebview"):
        windows.open("yuri")
    assert spawn.procs == []


def test_pywebview_missing_is_named(monkeypatch):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    monkeypatch.setattr(desktop_windows.paths, "packaged", lambda: False)
    reason = desktop_windows.unavailable()
    assert "desktop window isn't installed" in reason
    # The installer, not a bare pip: the first pip on the PATH is seldom this venv's.
    assert "./install.sh --desktop" in reason and "pip install" not in reason


def test_a_packaged_build_without_the_window_does_not_send_anyone_to_an_installer(monkeypatch):
    """An AppImage has no install.sh beside it and nothing can be added to it
    (SPEC §45.6): the window is in the build or it is not."""
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    monkeypatch.setattr(desktop_windows.paths, "packaged", lambda: True)
    reason = desktop_windows.unavailable()
    assert reason == "this build of YuriOS has no desktop window"


@pytest.mark.parametrize("versions, here", [
    ([], False), ([""], False), (["0.0.0.0"], False), ([None], False),
    (["150.0.4078.65"], True), (["0.0.0.0", "150.0.4078.65"], True)])
def test_windows_without_webview2_offers_no_window_and_says_what_is_missing(
        monkeypatch, versions, here):
    """pywebview would open Internet Explorer's engine instead, on a page it
    can't run (SPEC §45.9). Asked again at each click, so installing the runtime
    is enough: nothing has to restart."""
    from yurios import startup, winsetup

    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: object())
    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setattr(winsetup, "_webview2_versions", lambda: versions)
    reason = desktop_windows.unavailable()
    assert (reason is None) is here
    assert here or "WebView2" in str(reason)
    assert startup.available() is here


def test_the_reason_can_be_asked_before_anyone_clicks():
    """The tray greys her row with it rather than offering a switch that fails."""
    windows = DesktopWindows("127.0.0.1", 8768, spawn=Spawner(), check=lambda: "no pywebview")
    assert windows.unavailable() == "no pywebview"
    assert DesktopWindows("127.0.0.1", 8768, check=lambda: None).unavailable() is None


def test_a_window_that_ended_on_its_own_says_how():
    """What lets the tray notice a window that died as it opened (SPEC §18.4.7)."""
    spawn = Spawner()
    windows = DesktopWindows("127.0.0.1", 8768, spawn=spawn, check=lambda: None)
    assert windows.exit_code("yuri") is None               # never opened

    windows.open("yuri")
    assert windows.exit_code("yuri") is None               # still open
    spawn.procs[0].returncode = 1                          # Qt could not start
    assert windows.exit_code("yuri") == 1
    assert windows.is_open("yuri") is False

    windows.open("yuri")                                   # a fresh one forgets it
    assert windows.exit_code("yuri") is None
    spawn.procs[1].returncode = 0                          # closed by hand
    assert windows.exit_code("yuri") == 0


def test_a_window_the_host_closed_did_not_end_on_its_own():
    spawn = Spawner()
    windows = DesktopWindows("127.0.0.1", 8768, spawn=spawn, check=lambda: None)
    windows.open("yuri")
    windows.close("yuri")
    assert spawn.procs[0].terminated
    assert windows.exit_code("yuri") is None


def test_the_default_interpreter_is_the_one_running_the_house():
    assert DesktopWindows("127.0.0.1", 8768)._python == sys.executable


# --- the route ---------------------------------------------------------------


@pytest.fixture
def house(tmp_path, monkeypatch):
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)

    def build(*, in_review=False, check=None, **cfg):
        registry = CharacterRegistry(tmp_path)
        yuri = record(tmp_path, "yuri")
        yuri.lifecycle.review_required = in_review
        registry.add(yuri)
        registry.add(record(tmp_path, "mika", enabled=False))
        app = create_host_app(Config(_env_file=None, data_dir=tmp_path, tray_enabled=False,
                                     **cfg), registry)
        spawn = Spawner()
        app.state.desktop_windows = DesktopWindows("127.0.0.1", 8768, spawn=spawn,
                                                   check=check or (lambda: None))
        return app, spawn

    return build


def test_the_board_floats_a_running_character(house):
    app, spawn = house()
    with TestClient(app) as client:
        first = client.post("/api/characters/yuri/desktop")
        again = client.post("/api/characters/yuri/desktop")

    assert first.status_code == 200
    assert first.json() == {"id": "yuri", "opened": True, "already_open": False}
    assert again.json()["already_open"] is True
    assert len(spawn.procs) == 1
    assert spawn.procs[0].argv[-2:] == ["--title", "Yuri"]


def test_a_character_who_is_not_running_is_refused(house):
    app, spawn = house()
    with TestClient(app) as client:
        refused = client.post("/api/characters/mika/desktop")
        missing = client.post("/api/characters/nobody/desktop")

    assert refused.status_code == 409
    assert "not running" in refused.json()["detail"]
    assert missing.status_code == 404
    assert spawn.procs == []


def test_a_character_in_review_is_refused(house):
    app, spawn = house(in_review=True)
    with TestClient(app) as client:
        refused = client.post("/api/characters/yuri/desktop")

    assert refused.status_code == 409
    assert "review" in refused.json()["detail"]
    assert spawn.procs == []


def test_a_paired_remote_device_cannot_put_her_on_this_screen(house):
    """Owner-authenticated is not enough: the window opens on the host's display."""
    token = secrets.token_urlsafe(32)
    app, spawn = house(owner_token=token)
    with TestClient(app, client=("192.168.1.40", 5555)) as client:
        refused = client.post("/api/characters/yuri/desktop",
                              headers={"Authorization": f"Bearer {token}"})

    assert refused.status_code == 403
    assert spawn.procs == []


@pytest.mark.parametrize("proxy", [{"X-Forwarded-Proto": "https"}, {"Forwarded": "for=10.0.0.5"},
                                   {"Via": "1.1 caddy"}])
def test_a_device_behind_a_local_proxy_cannot_put_her_on_this_screen(house, proxy):
    """A reverse proxy on this box connects from 127.0.0.1 for someone who is not
    here: the route draws the line where the owner boundary does."""
    token = secrets.token_urlsafe(32)
    app, spawn = house(owner_token=token)
    with TestClient(app, base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5555)) as client:
        refused = client.post("/api/characters/yuri/desktop",
                              headers={"Authorization": f"Bearer {token}", **proxy})

    assert refused.status_code == 403
    assert spawn.procs == []


def test_a_local_browser_can_float_and_close_her_on_a_lan_bind(house):
    """Binding HOST=0.0.0.0 for LAN pairing must not lock this machine out of its
    own desktop windows or their close button."""
    token = secrets.token_urlsafe(32)
    app, spawn = house(host="0.0.0.0", owner_token=token)
    auth = {"Authorization": f"Bearer {token}"}
    with TestClient(app, base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5555)) as client:
        opened = client.post("/api/characters/yuri/desktop", headers=auth)
        proxied = client.post("/api/characters/yuri/desktop",
                              headers={**auth, "X-Forwarded-Proto": "https"})
        closed = client.delete("/api/characters/yuri/desktop", headers=auth)

    assert opened.status_code == 200 and opened.json()["opened"] is True
    assert proxied.status_code == 403
    assert closed.status_code == 200 and closed.json()["closed"] is True
    assert spawn.procs[0].terminated


def test_the_board_hears_why_no_window_can_open(house):
    app, spawn = house(check=lambda: "the house has no graphical session")
    with TestClient(app) as client:
        refused = client.post("/api/characters/yuri/desktop")

    assert refused.status_code == 503
    assert "graphical session" in refused.json()["detail"]
    assert spawn.procs == []


def test_stopping_her_from_the_board_closes_her_window(house):
    app, spawn = house()
    with TestClient(app) as client:
        client.post("/api/characters/yuri/desktop")
        assert client.post("/api/characters/yuri/stop").status_code == 200

    assert spawn.procs[0].terminated


# --- the attach side ---------------------------------------------------------


def test_the_attached_window_opens_her_own_sanctuary_in_desktop_mode():
    assert window.character_url(Config(_env_file=None, port=8768), "yuri") \
        == "http://127.0.0.1:8768/characters/yuri/sanctuary/?desktop=1"


def test_the_attached_window_honours_the_live2d_body():
    assert window.character_url(Config(_env_file=None, port=8768, desktop_body="live2d"), "yuri") \
        == "http://127.0.0.1:8768/live2d/?character=yuri&desktop=1"


def test_the_attached_window_never_targets_the_wildcard():
    url = window.character_url(Config(host="0.0.0.0", port=9000, owner_token=""), "a b")
    assert url.startswith("http://127.0.0.1:9000/")
    assert "/characters/a%20b/" in url


def test_beyond_loopback_the_window_goes_in_through_the_pairing_link():
    token = secrets.token_urlsafe(32)
    url = window.character_url(Config(host="0.0.0.0", port=9000, owner_token=token), "yuri")
    assert url.startswith("http://127.0.0.1:9000/auth?token=")
    assert "next=%2Fcharacters%2Fyuri%2Fsanctuary%2F%3Fdesktop%3D1" in url


def test_the_window_pairs_when_loopback_requires_the_owner():
    token = secrets.token_urlsafe(32)
    cfg = Config(port=9000, owner_token=token)
    assert window.character_url(cfg, "yuri").startswith("http://127.0.0.1:9000/auth?token=")
    assert window.desktop_url(cfg).endswith("&next=%2F%3Fdesktop%3D1")


def test_each_window_keeps_a_profile_of_its_own(monkeypatch, tmp_path):
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    assert window.window_storage("yuri") == tmp_path / ".yurios" / "windows" / "yuri"
    assert window.window_storage("../evil").parent == tmp_path / ".yurios" / "windows"


def test_attach_refuses_when_no_house_is_running(monkeypatch):
    monkeypatch.setattr(window, "_wait_for_server", lambda *a, **k: False)
    with pytest.raises(SystemExit, match="yurios start"):
        window.attach(Config(port=9), "yuri")


def test_the_entry_point_routes_attach_without_booting_a_server(monkeypatch):
    from yurios.world import __main__ as entry

    seen = []
    monkeypatch.setattr(window, "attach",
                        lambda cfg, cid, *, title=None, icon=None: seen.append((cid, title, icon)))
    monkeypatch.setattr(entry, "build_server",
                        lambda *a, **k: pytest.fail("attach must not start a server"))
    entry.main(["--attach", "yuri", "--title", "Yuri", "--icon=/data/yuri/portrait.png"])
    assert seen == [("yuri", "Yuri", "/data/yuri/portrait.png")]


# --- who the window says it is -------------------------------------------------


def test_her_portrait_goes_to_the_window_as_its_icon():
    spawn = Spawner()
    windows = DesktopWindows("127.0.0.1", 8768, spawn=spawn, python="/py", check=lambda: None,
                             icon_for=lambda cid: f"/data/{cid}/portrait.png")
    windows.open("yuri", title="Yuri")
    assert spawn.procs[0].argv[-1] == "--icon=/data/yuri/portrait.png"


def test_no_portrait_no_icon_argument():
    spawn = Spawner()
    DesktopWindows("127.0.0.1", 8768, spawn=spawn, python="/py",
                   check=lambda: None).open("yuri", title="Yuri")
    assert not any(arg.startswith("--icon") for arg in spawn.procs[0].argv)


def test_the_house_answers_her_portrait_only_when_she_has_one(house, tmp_path):
    app, _ = house()
    host = app.state.host
    portrait = host.registry.get("yuri").paths.portrait
    assert host.desktop_icon("yuri") == str(portrait)
    portrait.unlink()
    assert host.desktop_icon("yuri") is None
    assert host.desktop_icon("nobody") is None


class _QtApp:
    names: dict = {}

    @classmethod
    def setApplicationName(cls, name):
        cls.names["application"] = name

    @classmethod
    def setDesktopFileName(cls, name):
        cls.names["desktop_file"] = name


def test_the_window_names_itself_for_the_dock_before_qt_starts(monkeypatch):
    """Unnamed, Qt took the script's name: the dock showed `__main__.py` with a
    stock icon. Named `yurios`, a dock matches it to the menu entry."""
    from types import SimpleNamespace

    modules = {"qtpy.QtCore": SimpleNamespace(QCoreApplication=_QtApp),
               "qtpy.QtGui": SimpleNamespace(QGuiApplication=_QtApp)}
    monkeypatch.setattr(desktop_window.importlib, "import_module", modules.__getitem__)
    monkeypatch.delenv("RESOURCE_NAME", raising=False)
    _QtApp.names.clear()
    window._name_the_app("qt")
    assert _QtApp.names == {"application": "yurios", "desktop_file": "yurios"}
    assert os.environ["RESOURCE_NAME"] == "yurios"


def test_a_window_on_another_engine_is_not_given_qt(monkeypatch):
    monkeypatch.setattr(desktop_window.importlib, "import_module",
                        lambda name: pytest.fail(f"imported {name}"))
    window._name_the_app("gtk")
    window._name_the_app(None)


def test_the_icon_reaches_the_window_only_when_the_file_is_there(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace

    started = []
    fake = SimpleNamespace(create_window=lambda *a, **k: None,
                           start=lambda **k: started.append(k))
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setattr(window, "_pick_gui", lambda cfg: None)
    portrait = tmp_path / "portrait.png"
    portrait.write_bytes(b"\x89PNG")
    window._float(Config(_env_file=None), "http://127.0.0.1:8768/", title="Yuri",
                  icon=str(portrait))
    window._float(Config(_env_file=None), "http://127.0.0.1:8768/", title="Yuri",
                  icon=str(tmp_path / "gone.png"))
    assert started[0]["icon"] == str(portrait)
    assert "icon" not in started[1]


# --- the way out --------------------------------------------------------------


def test_the_windows_own_close_button_asks_the_host_to_end_it(house):
    """A frameless window has no title bar, and a page cannot close a window it
    did not open — so its ✕ asks the host, which spawned the process."""
    app, spawn = house()
    with TestClient(app) as client:
        client.post("/api/characters/yuri/desktop")
        closed = client.delete("/api/characters/yuri/desktop")
        again = client.delete("/api/characters/yuri/desktop")
        reopened = client.post("/api/characters/yuri/desktop")

    assert closed.json() == {"id": "yuri", "closed": True}
    assert spawn.procs[0].terminated
    assert again.json()["closed"] is False         # nothing of ours left: page falls back
    assert reopened.json()["opened"] is True       # and she can be floated again


def test_only_this_machine_can_put_her_away(house):
    token = secrets.token_urlsafe(32)
    app, spawn = house(owner_token=token)
    with TestClient(app, client=("192.168.1.40", 5555)) as client:
        refused = client.delete("/api/characters/yuri/desktop",
                                headers={"Authorization": f"Bearer {token}"})
    assert refused.status_code == 403


def test_the_window_is_built_without_a_script_bridge():
    """pywebview builds `js_api` with `new Function`, which the page's CSP
    (SPEC §11.6) refuses — a bridge there would only ever fail, noisily."""
    from pathlib import Path

    source = Path(window.__file__).read_text(encoding="utf-8")
    assert "js_api=" not in source


def test_both_bodies_load_the_close_button():
    from pathlib import Path

    web = Path(__file__).resolve().parent.parent / "web"
    for page in (web / "index.html", web / "live2d" / "index.html"):
        html = page.read_text(encoding="utf-8")
        assert '<script src="/shared/desktop-close.js"></script>' in html, page
        assert 'href="/shared/desktop-close.css"' in html, page
