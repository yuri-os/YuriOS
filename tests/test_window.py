"""The desktop window + the second body (SPEC §6.5–§6.6).

world/window.py must import with no GUI backend installed (pywebview is lazy
inside run()), reuse the shared B2 launcher helpers rather than copy them,
build a URL that carries ?desktop=1 for whichever body is configured and never
points at 0.0.0.0, and refuse an occupied port. The pages must actually honour
the flag, and the Live2D client must be served with its two API needs
answered — all source-scanned or driven over the real app, the §3.4 palette-map
discipline.
"""
from __future__ import annotations

import os
import re
import socket
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("fastapi")
from starlette.testclient import TestClient           # noqa: E402

from yurios.desktop import window as b2_window               # noqa: E402
from yurios.desktop.voice.backends.fakes import FakeBrain    # noqa: E402
from yurios.world import window                              # noqa: E402
from yurios.world.config import Config                       # noqa: E402
from yurios.world.main import create_app                     # noqa: E402
from yurios.world import live2d_vendor                       # noqa: E402

WEB = Path(__file__).resolve().parent.parent / "web"


@pytest.fixture
def client(cfg):
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    app = create_app(cfg, brain=FakeBrain())
    # loopback client host so the settings router's local-only gate opens
    with TestClient(app, base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5555)) as c:
        c.app = app
        yield c


# ---- the launcher (§6.5) ----------------------------------------------------

def test_module_imports_without_pywebview():
    # importing world.window at the top of this file already proves it; assert
    # the public helpers are present so the loader can't silently no-op.
    assert callable(window.run) and callable(window.desktop_url)


def test_window_builds_the_migrated_character_host(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path)
    calls = []
    registry = object()
    app = object()
    monkeypatch.setattr(window, "migrate_legacy_data",
                        lambda config, root: calls.append((config, root)))
    monkeypatch.setattr(window, "CharacterRegistry", lambda root: registry)
    monkeypatch.setattr(window, "create_host_app",
                        lambda config, loaded: app if loaded is registry else None)

    assert window._host_app(cfg) is app
    assert calls == [(cfg, tmp_path)]


def test_desktop_url_carries_flag_and_is_local():
    assert window.desktop_url(Config(_env_file=None, port=8767)) == "http://127.0.0.1:8767/?desktop=1"


def test_desktop_url_never_targets_wildcard_host():
    # a browser can't connect to 0.0.0.0 — it must be rewritten to loopback
    url = window.desktop_url(Config(_env_file=None, host="0.0.0.0", port=9000))
    assert url == "http://127.0.0.1:9000/?desktop=1"


def test_desktop_url_picks_the_body():
    assert window.desktop_url(Config(_env_file=None, port=8767, desktop_body="live2d")) \
        == "http://127.0.0.1:8767/live2d/?desktop=1"
    with pytest.raises(SystemExit, match="DESKTOP_BODY"):
        window.desktop_url(Config(port=8767, desktop_body="hologram"))


def test_wsl_browser_frame_flag_survives_pairing():
    cfg = Config(_env_file=None, owner_token="a" * 32, port=8767)
    url = b2_window._framed(window.desktop_url(cfg))
    assert parse_qs(urlsplit(url).query)["next"] == ["/?desktop=1&framed=1"]


def test_reuses_the_shared_launcher_helpers():
    # §2.2's discipline: shared code is called, not copied — the readiness
    # probe and the engine pick are the desktop module's own functions, reused.
    assert window._wait_for_server is b2_window._wait_for_server
    assert window._pick_gui is b2_window._pick_gui
    assert window._run_wsl_window is b2_window._run_wsl_window
    assert window._require_webview is b2_window._require_webview
    assert window._is_wsl is b2_window._is_wsl
    assert window._wsl_bind_host is b2_window._wsl_bind_host


@pytest.fixture
def spy_run(monkeypatch):
    """Catch the one subprocess the WSL launcher ends up spawning."""
    called = {}

    def run(command, **kwargs):
        called.update(command=command, **kwargs)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(b2_window.subprocess, "run", run)
    return called


def test_the_electron_shell_gets_the_room_and_the_token_by_environment(
        monkeypatch, spy_run):
    """The token goes in no argv the shell logs; the room is what it opens and
    what its notification feed is derived from (an attached character's own)."""
    token = "t/ok+en-with-at-least-thirty-two-characters"
    monkeypatch.setattr(b2_window, "_wsl_electron_shell", lambda: ("electron.exe", "C:\\shell"))
    monkeypatch.setenv("WSLENV", "PATH/l")
    cfg = Config(_env_file=None, port=8768, owner_token=token)
    b2_window._run_wsl_window(window.character_url(cfg, "mia"), cfg)

    command, env = spy_run["command"], spy_run["env"]
    assert "--url=http://127.0.0.1:8768/characters/mia/sanctuary/?desktop=1" in command
    assert not any(token in arg for arg in command)
    assert env[b2_window.SHELL_TOKEN_ENV] == token
    assert env["WSLENV"] == f"PATH/l:{b2_window.SHELL_TOKEN_ENV}/u"


def test_a_tokenless_house_hands_the_shell_no_token(monkeypatch, spy_run):
    monkeypatch.setattr(b2_window, "_wsl_electron_shell", lambda: ("electron.exe", "C:\\shell"))
    monkeypatch.setenv(b2_window.SHELL_TOKEN_ENV, "stale")
    cfg = Config(_env_file=None, port=8768, owner_token="")
    b2_window._run_wsl_window(window.desktop_url(cfg), cfg)

    assert "--url=http://127.0.0.1:8768/?desktop=1" in spy_run["command"]
    assert b2_window.SHELL_TOKEN_ENV not in spy_run["env"]


def test_a_printed_window_url_never_carries_the_token():
    token = "owner-token-with-at-least-thirty-two-characters"
    cfg = Config(_env_file=None, port=8768, owner_token=token)
    assert b2_window.shown(window.character_url(cfg, "mia")) \
        == "http://127.0.0.1:8768/characters/mia/sanctuary/?desktop=1"
    assert b2_window.shown("http://127.0.0.1:8768/?desktop=1") \
        == "http://127.0.0.1:8768/?desktop=1"


def test_wsl_window_uses_windows_edge(monkeypatch, spy_run):
    # no Windows shell installed → the always-available frame
    monkeypatch.setattr(b2_window, "_wsl_electron_shell", lambda: None)
    cfg = Config(window_width=420, window_height=700, window_on_top=True)
    b2_window._run_wsl_window("http://127.0.0.1:8768/?desktop=1", cfg)

    assert spy_run["command"][:3] == ["powershell.exe", "-NoProfile", "-NonInteractive"]
    script = spy_run["command"][-1]
    assert "Microsoft\\Edge" in script
    # a browser window can't be transparent, so the page is told to paint itself
    assert "http://127.0.0.1:8768/?desktop=1&framed=1" in script
    assert "$size = '420,700'" in script
    assert "$onTop = $true" in script
    # …and her ears need the origin whitelisted: getUserMedia is secure-context only
    assert "$origin = 'http://127.0.0.1:8768'" in script
    assert "--unsafely-treat-insecure-origin-as-secure=$origin" in script
    # PowerShell owns $profile and $args — the script must not assign either
    assert "\n$args =" not in script and "\n$profile =" not in script

    # and it must wait on the profile's processes, not on the launcher pid Edge
    # discards a second after handoff (that would kill her server under her)
    assert "while (Get-YuriProcesses)" in script and "WaitForExit" not in script


def test_wsl_browser_fallback_keeps_the_token_out_of_powershell_argv_and_errors(
        monkeypatch, spy_run):
    token = "owner-token-with-at-least-thirty-two-characters"
    monkeypatch.setattr(b2_window, "_wsl_electron_shell", lambda: None)
    monkeypatch.setattr(b2_window, "_exchange_sign_in_code",
                        lambda origin, tok: "one-time-sign-in-code")
    monkeypatch.setenv("WSLENV", "PATH/l")
    cfg = Config(_env_file=None, port=8768, owner_token=token)
    b2_window._run_wsl_window(window.desktop_url(cfg), cfg)

    assert not any(token in arg for arg in spy_run["command"])
    assert "http://127.0.0.1:8768/?desktop=1&framed=1" in spy_run["command"][-1]
    assert b2_window.SHELL_TOKEN_ENV not in spy_run["env"]
    assert spy_run["env"][b2_window.SIGN_IN_CODE_ENV] == "one-time-sign-in-code"
    assert spy_run["env"]["WSLENV"] == f"PATH/l:{b2_window.SIGN_IN_CODE_ENV}/u"

    def fail(command, **_kwargs):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(b2_window.subprocess, "run", fail)
    with pytest.raises(SystemExit) as exited:
        b2_window._run_wsl_window(window.desktop_url(cfg), cfg)
    assert token not in str(exited.value)
    assert "status 1" in str(exited.value)


def test_wsl_prefers_the_windows_shell(monkeypatch, spy_run):
    # installed → she gets the frame Windows can actually draw, and the URL stays
    # unframed: this window IS transparent (desktop-shell/main.js)
    monkeypatch.setattr(b2_window, "_wsl_electron_shell",
                        lambda: ("/mnt/c/y/desktop-shell/node_modules/electron/"
                                 "dist/electron.exe", "C:\\y\\desktop-shell"))
    cfg = Config(window_width=420, window_height=700, window_on_top=False)
    b2_window._run_wsl_window("http://172.20.240.9:8768/?desktop=1", cfg)

    assert spy_run["command"][0].endswith("electron.exe")
    assert spy_run["command"][1] == "C:\\y\\desktop-shell"
    assert "--url=http://172.20.240.9:8768/?desktop=1" in spy_run["command"]
    assert "--width=420" in spy_run["command"] and "--height=700" in spy_run["command"]
    assert "--on-top=false" in spy_run["command"]


def test_the_windows_shell_is_the_transparent_frame():
    # source-scanned (§3.4): the whole reason this folder exists is the three
    # window flags a browser can't offer — and it must load the served page,
    # not carry a copy of the app.
    shell = Path(__file__).resolve().parent.parent / "desktop-shell"
    main = (shell / "main.js").read_text()
    for flag in ("frame: false", "transparent: true", "hasShadow: false"):
        assert flag in main, flag
    assert "?desktop=1" in main and "loadURL" in main
    assert "autoplay-policy" in main            # her greeting, with no gate to click
    assert "unsafely-treat-insecure-origin-as-secure" in main   # her ears, over the VM address
    assert "pywebview-drag-region" in main      # the page's own drag surface, reused
    assert '"main": "main.js"' in (shell / "package.json").read_text()


def test_wsl_is_detected_and_widens_the_bind(monkeypatch):
    cfg = Config(host="127.0.0.1")
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    assert b2_window._is_wsl() is False
    assert b2_window._wsl_bind_host(cfg).host == "127.0.0.1"    # closed elsewhere

    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    assert b2_window._is_wsl() is True
    # the window runs on the Windows side of the VM: loopback-only can't be opened
    assert b2_window._wsl_bind_host(cfg).host == "0.0.0.0"
    # an address the user chose on purpose is left alone
    assert b2_window._wsl_bind_host(Config(host="192.168.1.5")).host == "192.168.1.5"


def test_wsl_window_url_falls_back_to_the_vm_address(monkeypatch):
    url = "http://127.0.0.1:8768/?desktop=1"
    monkeypatch.setattr(b2_window, "_wsl_vm_ip", lambda: "172.20.240.9")
    # the suite runs on Linux/CI, where there is no Windows side to ask
    monkeypatch.setattr(b2_window.shutil, "which", lambda name: "/usr/bin/" + name)

    # localhost forwarding up → keep the portable loopback URL
    monkeypatch.setattr(b2_window, "_windows_can_reach", lambda host, port: True)
    assert b2_window._wsl_window_url(url) == url

    # down → the VM's own address, which the host can always route to
    monkeypatch.setattr(b2_window, "_windows_can_reach",
                        lambda host, port: host == "172.20.240.9")
    assert b2_window._wsl_window_url(url) == "http://172.20.240.9:8768/?desktop=1"

    # neither answers → say so; a window opened on ERR_CONNECTION_REFUSED just
    # looks like "desktop mode is broken"
    monkeypatch.setattr(b2_window, "_windows_can_reach", lambda host, port: False)
    with pytest.raises(SystemExit, match="Windows can reach neither"):
        b2_window._wsl_window_url(url)


def test_run_refuses_an_occupied_port():
    # if a previous instance still holds the port, run() must die loudly instead
    # of letting the window connect to the stale server (old code, old .env)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        with pytest.raises(SystemExit, match="already in use"):
            window.run(Config(port=port))


def test_bundled_kerberos_is_preloaded_globally_on_linux(tmp_path, monkeypatch):
    """A conda/miniconda base prefix bundles libgssapi_krb5 + libkrb5support;
    preloading libgssapi_krb5 globally stops Qt6 mixing system gssapi with
    bundled krb5support."""
    libdir = tmp_path / "lib"
    libdir.mkdir()
    gssapi = libdir / "libgssapi_krb5.so.2"
    support = libdir / "libkrb5support.so.0"
    loaded: list[tuple[str, int]] = []

    monkeypatch.setattr(b2_window.sys, "platform", "linux")
    monkeypatch.setattr(b2_window.sys, "base_prefix", str(tmp_path))
    monkeypatch.setattr(b2_window.ctypes, "CDLL",
                        lambda path, mode=0: loaded.append((path, mode)))

    b2_window._preload_bundled_kerberos()
    assert loaded == []                      # nothing bundled → no-op

    gssapi.write_bytes(b"")
    support.write_bytes(b"")
    b2_window._preload_bundled_kerberos()
    assert loaded == [(str(gssapi), b2_window.ctypes.RTLD_GLOBAL)]

    loaded.clear()
    monkeypatch.setattr(b2_window.sys, "platform", "darwin")
    b2_window._preload_bundled_kerberos()
    assert loaded == []


def test_wayland_qt_prefers_xwayland_when_display_is_available(monkeypatch):
    monkeypatch.setattr(b2_window.sys, "platform", "linux")
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("DISPLAY", ":0")
    b2_window._prefer_xwayland_for_qt()
    assert os.environ["QT_QPA_PLATFORM"] == "xcb"

    # Explicit user choice is respected.
    monkeypatch.setenv("QT_QPA_PLATFORM", "wayland")
    b2_window._prefer_xwayland_for_qt()
    assert os.environ["QT_QPA_PLATFORM"] == "wayland"

    # Pure Wayland without XWayland leaves QT_QPA_PLATFORM unset.
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    b2_window._prefer_xwayland_for_qt()
    assert "QT_QPA_PLATFORM" not in os.environ


# ---- the VRM page honours the flag (§6.5) ------------------------------------

def test_the_framed_fallback_reaches_both_pages():
    # WSL's window is a browser window: it can't be transparent, so `framed=1`
    # must be understood by whichever body DESKTOP_BODY names, or she stands on
    # a white box (SPEC §6.5–§6.6).
    for page, css in ((WEB / "index.html", WEB / "sanctuary.css"),
                      (WEB / "live2d/index.html", WEB / "live2d/sanctuary.css")):
        assert 'q.has("framed")' in page.read_text(), page
        assert ":root.desktop.framed" in css.read_text(), css


def test_vrm_page_carries_the_desktop_hooks():
    # source-scanned: the flag the window opens with must be the flag the page
    # reads, or desktop mode keeps its chrome and its enter gate in a
    # transparent frame.
    index = (WEB / "index.html").read_text()
    assert '"desktop"' in index and "pywebview-drag-region" in index
    main_js = (WEB / "js" / "main.js").read_text()
    assert "classList.contains('desktop')" in main_js
    css = (WEB / "sanctuary.css").read_text()
    assert ":root.desktop" in css
    stage = (WEB / "js" / "stage" / "VrmStage.js").read_text()
    assert "alpha: transparent" in stage           # the see-through renderer seam


def test_the_sanctuary_room_is_retired():
    # SPEC §40.7: her room is her World. The procedural room is gone from the
    # tree, and nothing left on the body page reaches for it.
    stage_dir = WEB / "js" / "stage"
    for gone in ("SanctuaryScene.js", "Rain.js", "Post.js", "sanctuary"):
        assert not (stage_dir / gone).exists(), gone
    for page in (WEB / "js" / "main.js", WEB / "js" / "bridge.js", stage_dir / "VrmStage.js"):
        text = page.read_text()
        assert "SanctuaryScene" not in text and "Post.js" not in text, page


# ---- the second body: the Live2D client (§6.6) --------------------------------

def test_live2d_client_is_served(client):
    for name in ("index.html", "avatar.js", "voice.js",
                 "sanctuary.css", "README.md"):
        assert (WEB / "live2d" / name).exists(), f"web/live2d/{name} missing"
    # Live2D supplies its audio graph to the same transport implementation as
    # the other rooms, so request/stop/receipt semantics cannot drift.
    live2d_voice = (WEB / "live2d" / "voice.js").read_text()
    assert "import('/js/voice.js')" in live2d_voice
    assert "/ws/voice" in (WEB / "js" / "voice.js").read_text()
    assert ":root.desktop" in (WEB / "live2d" / "sanctuary.css").read_text()
    r = client.get("/live2d/")
    assert r.status_code == 200 and "avatar.js" in r.text
    # the settings panel is now the one shared source, loaded by both frontends
    assert "/shared/settings.js" in r.text


def test_browser_chat_controls_share_safe_defaults():
    pages = [WEB / "index.html", WEB / "text" / "index.html",
             WEB / "live2d" / "index.html"]
    for page in pages:
        html = page.read_text()
        assert 'id="telegram-mute"' not in html
        assert 'class="icon-button voice-mute muted"' in html
        assert 'aria-pressed="true"' in html

    controls = (WEB / "js" / "controls.js").read_text()
    voice = (WEB / "js" / "voice.js").read_text()
    chat = (WEB / "js" / "chat.js").read_text()
    assert "readPref('voiceMuted') ?? true" in controls
    assert "const wantsVoice = () => !muted || listening" in voice
    assert "'/api/chat/cancel'" in voice and "beginProcessing" in voice
    assert "addPendingUser" in chat and "'received'" in chat


def test_a_reconnect_recovers_only_what_the_page_missed():
    """EventSource reconnects silently, so `onopen` fires again on a flaky link.
    Re-fetching and re-announcing the whole transcript each time is duplicate
    work, not recovery: the first open is already covered by the initial
    backfill, and a reconnect only owes the page the messages it never saw."""
    chat = (WEB / "js" / "chat.js").read_text()

    assert "recoverHistory()" in chat
    assert "const missed = history.filter((m) => !m.id || !seen.has(m.id));" in chat
    assert "missed.forEach(addMsg)" in chat
    assert "document.addEventListener('visibilitychange'" in chat


def test_shared_settings_panel_is_served(client):
    for name in ("settings.js", "settings.css"):
        assert (WEB / "shared" / name).exists(), f"web/shared/{name} missing"
    r = client.get("/shared/settings.js")
    assert r.status_code == 200 and "/api/settings" in r.text
    # both frontends load the shared file
    assert "/shared/settings.js" in client.get("/live2d/").text


def test_shared_frontend_scripts_are_served_raw(client):
    """The Live2D page loads /js/chat.js and /js/boot.js by path. The VRM page
    gets them bundled, so nothing under dist/ answers those URLs — without the
    /js mount they fall through to the dist mount and 404, and the second body
    silently loses its chat panel and boot log in every built deploy."""
    for name in ("chat.js", "boot.js"):
        assert f"/js/{name}" in (WEB / "live2d" / "index.html").read_text()
        r = client.get(f"/js/{name}")
        assert r.status_code == 200, f"/js/{name} not served"
        # classic IIFEs on purpose — a bare `import` would not run as a raw
        # <script> on the un-bundled page (see the file headers)
        assert not re.search(r"^\s*(import|export)\s", r.text, re.M)
    chat = client.get("/js/chat.js").text
    assert "/api/events" in chat
    # A room attaching is presence (SPEC §16.2), so chat.js drains only when it
    # is framed in a World's resident panel, where the world page owns presence
    # spatially (SPEC §40.7). The URL each room opens is pinned by behaviour in
    # web/tests/chat-presence.test.js; this is the cheap guard that the drain
    # stays behind that one frame.
    assert chat.count("?presence=0") == 1
    assert "embedded ? '?presence=0'" in chat
    assert "dataset.embed === 'world'" in chat


def test_the_mind_debug_page_attaches_without_presence():
    """The debug page at /characters/{id}/mind watches the bus as a drain
    (SPEC §24.3). A room's chat.js must not."""
    mind = (WEB / "mind" / "mind.js").read_text()
    assert "?presence=0" in mind
    assert 'apiPath("/api/events") + "?presence=0"' in mind


def test_raw_frontend_assets_are_revalidated(client):
    """Unhashed names + heuristic freshness = an edit the browser never sees."""
    for path in ("/js/chat.js", "/shared/settings.js"):
        assert client.get(path).headers.get("Cache-Control") == "no-cache", path


def test_live2d_config_falls_back_to_the_default_rig(client, tmp_path, monkeypatch):
    # nothing fetched (vendor/ absent in a fresh checkout) → the page still gets
    # *a* body URL, relative so it resolves under /live2d/ — and is told it is not
    # there yet, so it asks the host to fetch it rather than drawing nothing (§6.6)
    monkeypatch.setattr(live2d_vendor, "VENDOR", tmp_path / "vendor")
    body = client.get("/api/config").json()
    assert body["avatar_model"] == "hiyori"
    assert not body["avatar_model_url"].startswith("/")
    assert body["avatar_model_url"].endswith(".model3.json")
    assert body["runtime_ready"] is False


def test_live2d_config_resolves_an_installed_rig(client, tmp_path, monkeypatch):
    (tmp_path / "vendor/miara/runtime").mkdir(parents=True)
    (tmp_path / "vendor/miara/runtime/miara_pro_t03.model3.json").write_text("{}")
    monkeypatch.setattr(live2d_vendor, "VENDOR", tmp_path / "vendor")
    client.app.state.rt.cfg.avatar_model = "miara"
    body = client.get("/api/config").json()
    assert body["avatar_model"] == "miara"
    assert body["avatar_model_url"] == "vendor/miara/runtime/miara_pro_t03.model3.json"
    assert body["avatar_available"] == ["miara"]
    assert body["runtime_ready"] is False            # a rig, but no runtime to draw it with
    for name in live2d_vendor.JS:
        (tmp_path / "vendor" / name).write_text("//")
    assert client.get("/api/config").json()["runtime_ready"] is True


def test_settings_router_answers_here_too(client):
    # B2's settings panel works against Build #4's server (and .env) unchanged
    body = client.get("/api/settings").json()
    keys = {f["key"] for g in body["groups"] for f in g["fields"]}
    assert "AVATAR_MODEL" in keys and "CHAT_MODEL" in keys
    # the chat/utility model fields are the provider+model picker type, and the
    # ollama base url is now editable (the panel queries it to list models)
    fields = {f["key"]: f for g in body["groups"] for f in g["fields"]}
    assert fields["CHAT_MODEL"]["type"] == "model"
    assert fields["UTILITY_MODEL"]["type"] == "model"
    assert "OLLAMA_BASE_URL" in keys


def test_models_endpoint_degrades_gracefully(client):
    # lm_studio may or may not be up on the machine running the suite; either way
    # the shape holds — a `models` list, and an `error` string iff it's empty —
    # never a 500 that would break the settings dialog (the panel renders inline).
    r = client.get("/api/models", params={"provider": "lmstudio"})
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["models"], list)
    assert body["models"] or "error" in body
    # an unknown provider is a soft no, not a crash
    body = client.get("/api/models", params={"provider": "nope"}).json()
    assert body["models"] == [] and "error" in body


def test_gguf_quants_come_from_the_repository_typed(client, monkeypatch):
    """The picker's GGUF row lists a repo's real quants (SPEC §2.4) — from a
    pasted address too — and a repo it cannot list is a soft no, not a 500."""
    from yurios.app.providers import gguf

    asked = []

    def listing(repo):
        asked.append(repo)
        if repo == "owner/Missing":
            raise RuntimeError("404 Repository Not Found")
        return ["Q4_K_M", "Q8_0"]

    monkeypatch.setattr(gguf, "list_quants", listing)
    body = client.get("/api/models/gguf", params={
        "repo": "https://huggingface.co/owner/Model-GGUF"}).json()
    assert body == {"repo": "owner/Model-GGUF", "quants": ["Q4_K_M", "Q8_0"]}
    assert asked == ["owner/Model-GGUF"]

    r = client.get("/api/models/gguf", params={"repo": "owner/Missing"})
    assert r.status_code == 200
    assert r.json()["quants"] == [] and "404" in r.json()["error"]
