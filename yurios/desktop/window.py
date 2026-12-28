"""`python -m desktop --window` — render her on the desktop, not in a browser.

Same app, same page, same WebGL Live2D renderer (web/avatar.js). The only new
piece is the *frame*: instead of you opening a browser tab, we run the FastAPI
server in a background thread and point a native, frameless, transparent,
always-on-top window at it with `?desktop=1`. That query flag tells the page
(web/sanctuary.css `:root.desktop`) to drop its background and chrome, so all
that's left floating on your desktop is the avatar. Her voice loop is unchanged —
the mic/text controls fade in when you hover her.

The window is pywebview (the [desktop] extra). It's imported lazily inside run()
so the rest of `desktop` — and the test suite — never needs a GUI backend
installed. On Linux pywebview[gtk] (WebKit) gives the best transparency; see the
README for the per-platform note.

WSL is the exception (_is_wsl → _run_wsl_window): the window has to be drawn by
Windows, not by the VM, so there is no pywebview at all. Two frames can be had
from over there, and the launcher prefers the first it finds installed:

  1. desktop-shell/ — an Electron window on the Windows side, transparent,
     frameless, on top: the same window Linux gets, drawn by the right OS.
  2. an app-mode Edge/Chrome window — always available, never transparent, so
     the page is told to paint its own background (`framed=1`).

Either way it is the same server, the same page, the same her; only the frame
changes.
"""
from __future__ import annotations

import ctypes
import importlib
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from yurios import winsetup
from yurios.pairing import sign_in_code as pairing_sign_in_code
from yurios.pairing import window_link

from .config import Config
from .voice.ws_limits import uvicorn_ws_options


def desktop_url(cfg: Config) -> str:
    """The page URL the native window loads — the normal app in desktop mode."""
    host = "127.0.0.1" if cfg.host in ("0.0.0.0", "") else cfg.host
    origin = f"http://{host}:{cfg.port}"
    path = "/?desktop=1"
    if cfg.owner_token:
        return window_link(origin, cfg.owner_token, target=path)
    return origin + path


# The environment variable that hands desktop-shell/ the owner token. It goes by
# environment, never argv: a command line is readable by every process on the box,
# and the shell logs its URL (SPEC §11.7: no log line carries a credential).
SHELL_TOKEN_ENV = "YURI_OWNER_TOKEN"
# Single-use sign-in code env var for the WSL Edge/Chrome fallback (HIGH-13).
SIGN_IN_CODE_ENV = "YURI_SIGN_IN_CODE"


def unpaired(url: str) -> tuple[str, str]:
    """Split a pairing link back into the room it opens and the token it carries.

    `("http://h:p/auth?token=t&next=/room", …)` → `("http://h:p/room", "t")`. Any
    other URL comes back as it is, with no token."""
    parts = urlsplit(url)
    if parts.path != "/auth":
        return url, ""
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    token = query.get("token", "")
    if not token:
        return url, ""
    target = query.get("next", "/")
    if not target.startswith("/") or target.startswith("//"):
        target = "/"
    return urlunsplit(parts._replace(path="", query="", fragment="")) + target, token


def shown(url: str) -> str:
    """A window URL fit for a printed line: the room, never the pairing token."""
    return unpaired(url)[0]


def _wait_for_server(host: str, port: int, timeout: float = 15.0) -> bool:
    """Block until the background uvicorn is accepting connections (or time out)."""
    host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.1)
    return False


def _serve(cfg: Config) -> tuple[threading.Thread, list[BaseException]]:
    """Run the FastAPI app in a daemon thread so the GUI can own the main thread.

    create_app() must run INSIDE the thread: the brain opens SQLite connections at
    construction, and sqlite3 objects refuse use from any other thread — built on
    the main thread, every turn died with "SQLite objects created in a thread…".
    That also means the slow part (loading the STT/TTS models, ~half a minute cold)
    happens in here, before the port opens — callers must wait accordingly. Any
    crash lands in the returned error box so run() can report it instead of a
    generic timeout.
    """
    errors: list[BaseException] = []

    def serve() -> None:
        try:
            import uvicorn

            from .main import create_app

            uvicorn.Server(uvicorn.Config(
                create_app(cfg), host=cfg.host, port=cfg.port, log_level="warning",
                **uvicorn_ws_options(cfg))).run()
        except BaseException as e:                      # surfaced by run()
            errors.append(e)

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return t, errors


def _preload_bundled_kerberos() -> None:
    """Keep a bundled Python's Kerberos libraries paired before Qt6 loads.

    A venv built on a conda/miniconda Python inherits the interpreter's
    `DT_RPATH` (`<base_prefix>/lib`). The Qt wheel's `libQt6Network.so.6` carries
    `DT_RUNPATH`, so the dynamic linker skips `DT_RPATH` and pulls system
    `libgssapi_krb5.so.2`, which has no `DT_RUNPATH` of its own and then
    resolves `libkrb5support.so.0` back out of the bundled prefix — crashing
    with `undefined symbol: k5_buf_cstring`. Preloading the prefix's own
    `libgssapi_krb5.so.2` globally keeps the whole Kerberos family matched.
    """
    if not sys.platform.startswith("linux"):
        return
    libdir = Path(sys.base_prefix) / "lib"
    gssapi = libdir / "libgssapi_krb5.so.2"
    if not (gssapi.is_file() and (libdir / "libkrb5support.so.0").is_file()):
        return
    try:
        ctypes.CDLL(str(gssapi), mode=ctypes.RTLD_GLOBAL)
    except OSError:
        pass


def _prefer_xwayland_for_qt() -> None:
    """Use XWayland (`xcb`) for the floating Qt window on Wayland sessions.

    Wayland ignores client-side `QWidget.move()` and `WindowStaysOnTopHint`, so
    a frameless pywebview pet cannot be dragged across the desktop or kept on
    top under the native Wayland QPA plugin. XWayland (`DISPLAY` alongside
    `WAYLAND_DISPLAY`) supports both alongside ARGB transparency. `setdefault`
    lets a user who explicitly set `QT_QPA_PLATFORM` keep their choice.
    """
    if (sys.platform.startswith("linux")
            and os.environ.get("WAYLAND_DISPLAY")
            and os.environ.get("DISPLAY")):
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")


#: Who her window says it is to the desktop (SPEC §6.5): the same name as the
#: AppImage's menu entry, `yurios.desktop`, which is what a dock matches a window
#: to. Unnamed, Qt takes the script's — `__main__.py`, with a stock icon.
APP_ID = "yurios"


def _name_the_app(gui: str | None) -> None:
    """Give the window's process the desktop's name for YuriOS, before Qt starts.

    On X11 (where her window runs, `_prefer_xwayland_for_qt`) the dock matches a
    window by its WM_CLASS: Qt takes the instance from `RESOURCE_NAME` and the
    class from the application name, and both must be set before pywebview makes
    the QApplication. The desktop file name is the same answer for Wayland.
    """
    if gui != "qt":
        return
    os.environ.setdefault("RESOURCE_NAME", APP_ID)
    # By name, as `_pick_gui` probes them: mypy stays out of the binding's stubs.
    qtcore = importlib.import_module("qtpy.QtCore")
    qtgui = importlib.import_module("qtpy.QtGui")
    qtcore.QCoreApplication.setApplicationName(APP_ID)
    qtgui.QGuiApplication.setDesktopFileName(APP_ID)


def _pick_gui(cfg: Config | None = None) -> str | None:
    """WINDOW_GUI (.env) → pywebview's `gui` arg. Default (empty) = auto: prefer
    Qt (QtWebEngine = Chromium) when its stack is importable, else fall back to the
    platform engine (Linux: GTK/WebKitGTK, kept usable by the DMA-BUF quirk in
    run()). A labeled A/B on the reference rig settled the choice: WebKitGTK caps
    rAF at ~30fps and her sway blurs; Chromium holds 60 and is crisp. QT_API stops
    qtpy grabbing another binding (PyQt5 has no WebEngine) when several are installed.

    The binding is PySide6 (LGPL-3.0), not PyQt6 (GPL-3.0): the window ships in
    the AppImage, and a GPL binding would make the whole download GPL."""
    gui = (cfg.window_gui or "").strip().lower() if cfg else ""
    if gui not in ("", "qt"):
        return gui

    # ORDER MATTERS: qtpy picks its binding when it is FIRST imported, and with
    # several installed it prefers PyQt5, then PyQt6, before PySide6 — and PyQt5
    # has no WebEngine, so pywebview prints "QT cannot be loaded" and silently
    # drops to GTK (30fps, blurry sway). QT_API must therefore be in the
    # environment before any qtpy import anywhere in the process.
    os.environ.setdefault("QT_API", "pyside6")
    _preload_bundled_kerberos()
    # By name rather than by `import` statement: these are probes for whether the
    # extra is installed, and a static import is one mypy follows into the
    # binding's own stubs, which are large and not ours to typecheck.
    try:
        importlib.import_module("PySide6.QtWebEngineWidgets")  # the Chromium widget
        qtpy = importlib.import_module("qtpy")                # pywebview's qt shim
    except ImportError as e:
        if gui == "qt":                          # explicitly requested — fail loud
            raise SystemExit(
                f"WINDOW_GUI=qt needs the Qt stack (qtpy, PySide6): {e}")
        return None                              # auto mode → pywebview picks (gtk)
    if qtpy.API_NAME.lower() != "pyside6":       # bound to the wrong Qt → GTK blur
        msg = (f"qtpy bound to {qtpy.API_NAME}, not PySide6 — QT_API was set too "
               "late or overridden; the qt engine would silently fall back to GTK")
        if gui == "qt":
            raise SystemExit(msg)
        print(f"[window] {msg}; using the platform engine instead", flush=True)
        return None
    _prefer_xwayland_for_qt()
    return "qt"


def _is_wsl() -> bool:
    """One answer, asked in several places: are we inside WSL?

    WSL sets WSL_DISTRO_NAME in every session it starts. It decides the whole
    shape of the window path — no pywebview import, no Qt, a Windows-side
    browser instead — so the two run()s ask this once and branch on the answer
    rather than re-testing the environment at each fork.
    """
    return bool(os.environ.get("WSL_DISTRO_NAME"))


def _require_webview() -> None:
    """Fail on a missing [desktop] extra now — not three minutes into the boot.

    Both launchers call this before starting the server so the error arrives
    while the user is still watching, and import it from here rather than
    repeating the instructions (§2.2).
    """
    try:
        import webview                       # noqa: F401  (the [desktop] extra)
    except ImportError as e:
        raise SystemExit(
            "desktop-window mode needs pywebview — install the extra:\n"
            '    pip install -e ".[desktop]"   # or: pip install "pywebview[gtk]"\n'
            f"(import failed: {e})")
    if sys.platform == "win32" and not winsetup.webview2():
        raise SystemExit("the desktop window needs Microsoft's WebView2 runtime. Install it, "
                         f"then try again: {winsetup.WEBVIEW2_URL}")


def _wsl_bind_host(cfg: Config) -> Config:
    """Under WSL, serve on the VM's address too — the window is outside the VM.

    Everywhere else the window is a process on this machine and loopback is the
    right, closed answer. On WSL the browser that carries her runs on Windows,
    so a 127.0.0.1-only bind is reachable *only* through WSL's localhost
    forwarding — the thing that is off in .wslconfig on some setups and broken by
    a VPN on others. 0.0.0.0 inside the VM adds one route: the Windows host over
    the NAT adapter. It is not a LAN address; nothing outside this PC gains a way
    in without a portproxy the user would have to add by hand.
    """
    if not _is_wsl() or cfg.host not in ("127.0.0.1", "localhost", "::1", ""):
        return cfg
    return cfg.model_copy(update={"host": "0.0.0.0"})


def _wsl_vm_ip() -> str | None:
    """This VM's address on the Windows-facing adapter (no packet is sent —
    connect() on a UDP socket only consults the routing table)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 53))
            return s.getsockname()[0]
    except OSError:
        return None


def _windows_can_reach(host: str, port: int) -> bool:
    """Ask WINDOWS to open the socket. Whether *we* can reach it proves nothing:
    the window lives on the other side of the VM boundary."""
    host_literal = str(host).replace("'", "''")
    port_num = int(port)
    script = (f"$c = New-Object Net.Sockets.TcpClient\n"
              f"try {{ $c.Connect('{host_literal}', {port_num}); 'open' }} "
              f"catch {{ 'shut' }} finally {{ $c.Dispose() }}")
    try:
        probe = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return "open" in (probe.stdout or "")


def _wsl_window_url(url: str) -> str:
    """Rewrite the window's URL to an address the Windows side can actually open.

    `127.0.0.1` means the Windows host to a Windows browser, so it only finds her
    when WSL's localhost forwarding is up. When it isn't, the symptom is a window
    that opens on a connection error and looks like "desktop mode is broken" —
    hence the probe: prefer loopback, fall back to the VM's own address (which
    _wsl_bind_host made sure she answers on), and say plainly when neither works.

    (Whether the page is also told `framed=1` depends on which frame ends up
    carrying her — that is _run_wsl_window's call, not this one's.)
    """
    if shutil.which("powershell.exe") is None:
        # Without interop there is no Windows side to open anything on, and the
        # probes below would blame the network for it.
        raise SystemExit(
            "WSL can't see powershell.exe, so it has no way to open a window on "
            "Windows. Enable interop (/etc/wsl.conf → [interop]\\nenabled=true, "
            "then `wsl --shutdown` from Windows), or drop --window and open her "
            "in a browser.")
    parts = urlsplit(url)
    host, port = parts.hostname or "127.0.0.1", parts.port or 80
    if host not in ("127.0.0.1", "localhost", "::1"):
        return url                                   # already an explicit address
    if _windows_can_reach(host, port):
        return url
    vm_ip = _wsl_vm_ip()
    if vm_ip and _windows_can_reach(vm_ip, port):
        print(f"[window] WSL: Windows can't reach {host}:{port} (localhost "
              f"forwarding is off) — going through the VM address {vm_ip}",
              flush=True)
        return urlunsplit(parts._replace(netloc=f"{vm_ip}:{port}"))
    raise SystemExit(
        f"she is up inside WSL, but Windows can reach neither {host}:{port} nor "
        f"{vm_ip or 'this VM'}:{port} — the window runs on the Windows side, so "
        "it has nothing to open.\n"
        "  · HOST in .env must be 127.0.0.1 or 0.0.0.0 (the launcher widens it "
        "to 0.0.0.0 on WSL for exactly this),\n"
        "  · Windows Defender may be blocking inbound traffic on the WSL "
        "adapter — allow it for the private/vEthernet profile,\n"
        "  · `wsl --shutdown` from Windows and relaunch fixes a wedged NAT."
        "\nUntil then she still answers a browser started inside WSL.")


def _wsl_electron_shell() -> tuple[str, str] | None:
    """desktop-shell/, if it has been installed from the Windows side.

    Its electron.exe is a Windows binary, so it exists only when `npm install`
    was run by Windows' node — which is exactly the condition for being able to
    launch it. Returns (electron.exe, the app directory as Windows sees it):
    Electron is a Windows process and cannot follow /mnt/c paths.
    """
    shell = Path(__file__).resolve().parents[2] / "desktop-shell"
    exe = shell / "node_modules" / "electron" / "dist" / "electron.exe"
    if not exe.exists():
        return None
    try:
        win_dir = subprocess.run(["wslpath", "-w", str(shell)],
                                 capture_output=True, text=True,
                                 check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return str(exe), win_dir


def _wsl_env_with(var: str, value: str) -> dict[str, str]:
    """Environment for a Windows process launched from WSL, carrying `var` if set.

    A Windows binary sees only what `WSLENV` forwards (`/u`: from WSL into
    Windows, and no further). A stale value from the parent environment is
    always cleared when no value is passed."""
    env = os.environ.copy()
    env.pop(SHELL_TOKEN_ENV, None)
    env.pop(SIGN_IN_CODE_ENV, None)
    names = [n for n in env.get("WSLENV", "").split(":")
             if n and n.split("/", 1)[0] not in (SHELL_TOKEN_ENV, SIGN_IN_CODE_ENV)]
    if value:
        env[var] = value
        names.append(f"{var}/u")
    if names:
        env["WSLENV"] = ":".join(names)
    else:
        env.pop("WSLENV", None)
    return env


def _wsl_token_env(token: str) -> dict[str, str]:
    """Environment for `desktop-shell/` launched from WSL, carrying `token` if set."""
    return _wsl_env_with(SHELL_TOKEN_ENV, token)


def _exchange_sign_in_code(origin: str, token: str) -> str:
    """Trade the reusable `OWNER_TOKEN` over loopback for a single-use 60s code (HIGH-13)."""
    if not token:
        return ""
    # Loopback only, no proxy (`pairing.sign_in_code`); on failure, degrade to
    # interactive login — never the token in argv.
    code = pairing_sign_in_code(origin, token)
    if code:
        return code
    print("[window] could not mint a single-use sign-in code — sign in once in the window",
          flush=True)
    return ""


def _run_electron_shell(exe: str, app_dir: str, url: str, cfg: Config) -> None:
    """Hand the window to desktop-shell/ — the frame Windows can actually draw:
    transparent, frameless, on top, the same page. Blocks until she is closed.

    A paired URL is split before the hand-over: the shell gets the room itself as
    `--url` and the owner token in its environment. It pairs its own window with
    it, and its notification feed, which runs outside the page and so has no
    cookie, sends it as a bearer token."""
    room, token = unpaired(url)
    env = _wsl_token_env(token)
    try:
        subprocess.run(
            [exe, app_dir, f"--url={room}",
             f"--width={cfg.window_width}", f"--height={cfg.window_height}",
             f"--on-top={'true' if cfg.window_on_top else 'false'}"],
            env=env, check=True)
    except (FileNotFoundError, subprocess.CalledProcessError) as e:
        raise SystemExit(f"the Windows desktop shell wouldn't run: {e}\n"
                         "(reinstall it from Windows: cd desktop-shell && npm ci)"
                         ) from e


def single_use_window_url(url: str) -> str:
    """Trade a `/auth?token=` pairing link for a single-use `/auth?code=` link so
    the reusable OWNER_TOKEN never lands in persistent pywebview history (MED-15)."""
    room, token = unpaired(url)
    if not token:
        return url
    parts = urlsplit(room)
    origin = parts._replace(path="", query="", fragment="").geturl()
    code = _exchange_sign_in_code(origin, token)
    if not code:
        return url
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    return f"{origin}/auth?{urlencode({'code': code, 'next': target or '/'})}"


def _framed(url: str) -> str:
    """Tell the page its frame can't be transparent, so it paints its own night
    instead of the white a browser puts behind a transparent page."""
    parts = urlsplit(url)
    if parts.path == "/auth":
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        target = query.get("next", "")
        if target.startswith("/") and urlsplit(target).path != "/auth":
            query["next"] = _framed(target)
            return urlunsplit(parts._replace(query=urlencode(query)))
    if "framed=1" in parts.query:
        return url
    return urlunsplit(parts._replace(
        query=f"{parts.query}&framed=1" if parts.query else "framed=1"))


def _run_wsl_window(url: str, cfg: Config) -> None:
    """Open her window on the Windows side.

    The Electron shell first (desktop-shell/ — see the module docstring): it is
    the real thing, a transparent cut-out on the wallpaper. Otherwise an app-mode
    browser window, which is always there but opaque and titled — she stands on
    the sanctuary's night in a small window rather than on your desktop.
    """
    shell = _wsl_electron_shell()
    if shell is not None:
        exe, app_dir = shell
        print("[window] WSL: handing her to the Windows shell (desktop-shell/)",
              flush=True)
        _run_electron_shell(exe, app_dir, url, cfg)
        return

    print("[window] WSL: no Windows shell installed — using a browser window "
          "(opaque, titled).\n"
          "[window] For the transparent one: from Windows, "
          "`cd desktop-shell && npm ci` (see desktop-shell/README.md).",
          flush=True)
    url = _framed(url)
    room, token = unpaired(url)
    url_literal = room.replace("'", "''")
    on_top = "$true" if cfg.window_on_top else "$false"
    # Her ears are getUserMedia, which Chromium grants only to secure contexts.
    # `localhost` is exempt; the VM address we fall back to is not, so the origin
    # is named — one origin, one throwaway profile, this run only.
    origin = urlsplit(room)._replace(path="", query="", fragment="").geturl()
    origin_literal = origin.replace("'", "''")
    # Never place the reusable OWNER_TOKEN into Edge/Chrome's `--app=` argv or
    # persistent profile history (HIGH-13): exchange it over loopback for a
    # single-use, 60-second sign-in code (`OwnerBoundary.sign_in_code`).
    code = _exchange_sign_in_code(origin, token) if token else ""
    env = _wsl_env_with(SIGN_IN_CODE_ENV, code)
    script = (f"$url = '{url_literal}'\n"
              f"$size = '{cfg.window_width},{cfg.window_height}'\n"
              f"$origin = '{origin_literal}'\n"
              f"$onTop = {on_top}\n") + r"""
$ErrorActionPreference = 'Stop'
if ($env:YURI_SIGN_IN_CODE) {
  $next = [Uri]::EscapeDataString(([Uri]$url).PathAndQuery)
  $code = [Uri]::EscapeDataString($env:YURI_SIGN_IN_CODE)
  $url = "$origin/auth?code=$code&next=$next"
  Remove-Item Env:YURI_SIGN_IN_CODE
}
$browser = @(
  "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
  "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
  "$env:LOCALAPPDATA\Microsoft\Edge\Application\msedge.exe",
  "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
  "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
  "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $browser) { throw "neither Microsoft Edge nor Google Chrome was found on Windows" }
Write-Host "[window] browser: $browser"

# $profile and $args are PowerShell's own automatic variables; ours are named
# apart so this script never fights the host for them.
$profileDir = Join-Path $env:LOCALAPPDATA "YuriOS\EdgeWindow"
$exeName = [IO.Path]::GetFileNameWithoutExtension($browser)
$browserArgs = @(
  "--user-data-dir=$profileDir",
  "--no-first-run",
  "--no-default-browser-check",
  "--disable-features=msEdgeSidebarV2",
  "--autoplay-policy=no-user-gesture-required",
  "--unsafely-treat-insecure-origin-as-secure=$origin",
  "--app=$url",
  "--window-size=$size"
)

# What Start-Process hands back is only a launcher: it passes the URL to whatever
# browser process owns this profile and then exits, often within the second.
# Waiting on THAT pid would end the run — and take her server down with it —
# while the window is still on screen. Track the profile instead: these are the
# only browser processes started with this --user-data-dir.
function Get-YuriProcesses {
  Get-CimInstance Win32_Process -Filter "Name = '$exeName.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($profileDir) }
}
Start-Process $browser -ArgumentList $browserArgs
$deadline = (Get-Date).AddSeconds(30)
while (-not (Get-YuriProcesses) -and (Get-Date) -lt $deadline) {
  Start-Sleep -Milliseconds 200
}
if (-not (Get-YuriProcesses)) { throw "$exeName never opened the window" }
Write-Host "[window] her window is up on the Windows side"

if ($onTop) {
  Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class YuriWindow {
  [DllImport("user32.dll")]
  public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y,
    int cx, int cy, uint flags);
}
'@
  # The window belongs to whichever of the profile's processes is the browser
  # (not the launcher, not a renderer), so look for the one that has one.
  $handle = [IntPtr]::Zero
  $deadline = (Get-Date).AddSeconds(20)
  while ($handle -eq [IntPtr]::Zero -and (Get-Date) -lt $deadline) {
    foreach ($proc in Get-YuriProcesses) {
      $p = Get-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue
      if ($p -and $p.MainWindowHandle -ne 0) { $handle = $p.MainWindowHandle; break }
    }
    if ($handle -eq [IntPtr]::Zero) { Start-Sleep -Milliseconds 200 }
  }
  if ($handle -ne [IntPtr]::Zero) {
    # HWND_TOPMOST, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
    [void][YuriWindow]::SetWindowPos($handle, [IntPtr](-1), 0, 0, 0, 0,
      0x0001 -bor 0x0002 -bor 0x0010)
  } else {
    Write-Warning "could not find her window to pin it on top"
  }
}

# Block until she is closed, so this launcher owns the session the way pywebview
# does everywhere else: closing the window ends the run and stops the server.
while (Get-YuriProcesses) { Start-Sleep -Seconds 1 }
"""
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env, check=True)
    except FileNotFoundError as e:
        raise SystemExit(f"could not open the Windows desktop window: {e}") from e
    except subprocess.CalledProcessError as e:
        raise SystemExit(f"could not open the Windows desktop window "
                         f"(powershell exited with status {e.returncode})") from e


def run(cfg: Config | None = None) -> None:
    cfg = cfg or Config()
    wsl = _is_wsl()
    if wsl:
        cfg = _wsl_bind_host(cfg)

    # Refuse to start if something already answers on our port. Without this, our
    # uvicorn fails to bind (a one-line ERROR log), the readiness probe happily
    # connects to the FOREIGN server, and the window renders a stale instance —
    # old code, old .env — which looks like "my settings/model changes don't work".
    if _wait_for_server(cfg.host, cfg.port, timeout=0.5):
        raise SystemExit(
            f"port {cfg.port} is already in use — an earlier `python -m desktop` is "
            "probably still running. Close it (e.g. pkill -f 'python -m desktop') "
            "or set PORT in .env, then relaunch.")

    # WebKitGTK's DMA-BUF renderer smears stale frames on NVIDIA (her hair leaves
    # ghost trails as she sways). Falling back to the shared-memory path fixes it;
    # WebGL stays hardware-accelerated. Harmless on non-GTK backends / other GPUs,
    # and setdefault means a user who knows better can override it from the shell.
    os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")

    if not wsl:
        _require_webview()          # WSL's window is a Windows browser, not pywebview

    # The brain builds before the port opens (the voice stack warms in the
    # background after — main.Runtime), so this is normally seconds; the deadline
    # is generous anyway, and a crashed thread aborts the wait with its error.
    print("starting her up… (her voice keeps loading in the background)", flush=True)
    thread, errors = _serve(cfg)
    deadline = time.monotonic() + 180
    while not _wait_for_server(cfg.host, cfg.port, timeout=1.0):
        if errors or not thread.is_alive():
            raise SystemExit(f"server failed to start: "
                             f"{errors[0] if errors else 'server thread exited'}")
        if time.monotonic() > deadline:
            raise SystemExit(f"server didn't come up on {cfg.host}:{cfg.port} "
                             "within 3 minutes")

    if wsl:
        url = _wsl_window_url(desktop_url(cfg))
        print(f"[window] WSL: opening her in a Windows browser window — {shown(url)}\n"
              "[window] (a browser frame can't go transparent; close the window to stop her)",
              flush=True)
        _run_wsl_window(url, cfg)
        return

    import webview                  # already imported by _require_webview above
    webview.create_window(
        "yuri",
        single_use_window_url(desktop_url(cfg)),
        width=cfg.window_width, height=cfg.window_height,
        frameless=True,            # no title bar / border — just her
        easy_drag=False,           # dragging is scoped to the avatar (pywebview-drag-region)
        transparent=True,          # background alpha comes through (canvas is already alpha:0)
        on_top=cfg.window_on_top,
        resizable=True,
    )
    # private_mode=False: pywebview defaults to a private (ephemeral) session, and
    # on WebKitGTK that session has NO localStorage global at all — which used to
    # crash voice.js on load (no body, no voice, "· offline"). Persistent storage
    # also means the session id survives relaunches: same someone every time.
    # `gui` is WINDOW_GUI, a free string from .env that pywebview validates itself;
    # its signature wants the Literal of names it knows, hence the cast.
    webview.start(private_mode=False,
                  gui=cast(Any, _pick_gui(cfg)))   # blocks until the window closes
