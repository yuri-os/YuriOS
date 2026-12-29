"""The Windows install around the program (SPEC §45.9).

The installer (`packaging/windows/yurios.iss`) puts each version in a folder of
its own under `%LOCALAPPDATA%\\Programs\\YuriOS` and points `current`, a
junction, at the one in use:

    YuriOS\\
      app-0.2.0\\python\\pythonw.exe   …\\program\\yurios\\  (PROGRAM_DIR)
      current  -> app-0.2.0
      bin\\yurios.cmd                  the `yurios` command, on the user's PATH
      YuriOS.ico, unins000.exe

Everything that starts her from outside — the Start menu entry, the login
entry, the `yurios` command — names `current`, so an update re-points one link
and every one of them follows. This module knows that layout: the login entry
(a value under the user's `Run` key, which the program owns, so `yurios
autostart` and the installer's checkbox are one switch), the uninstaller, the
app id the Start menu entry carries, and a message box for a launch that fails
with no terminal to say so in.

The registry is reached through `Registry`, so the rules are testable anywhere;
`WinRegistry` is the real one.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Protocol

from yurios import paths

log = logging.getLogger("yurios.winsetup")

TARGET = "windows-x86_64"
#: The login entry: a value under the user's Run key, named for the program.
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
#: Where Settings → Apps → Startup (and Task Manager) record that a person
#: switched a Run entry off, without deleting it: a binary value whose first
#: byte is odd when it is off.
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
VALUE = "YuriOS"
#: The Start menu entry's app id. The house's processes take it too, so its
#: notifications and windows carry YuriOS's name and icon, not Python's.
APP_ID = "YuriOS.YuriOS"
#: What marks a Run value as ours: it runs this program's `start`.
_OURS = "-m yurios start"
#: Where Microsoft's installer records the WebView2 runtime, as its docs say to
#: look: `pv` is a version for the machine (the 32-bit view) or for this user.
_WEBVIEW2 = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
WEBVIEW2_URL = "https://developer.microsoft.com/microsoft-edge/webview2/consumer/"


class Registry(Protocol):
    """The few HKEY_CURRENT_USER operations used here."""

    def get(self, key: str, name: str) -> object | None: ...
    def set(self, key: str, name: str, value: str) -> None: ...
    def delete(self, key: str, name: str) -> None: ...


if sys.platform == "win32":
    import winreg

    def _webview2_versions() -> list[object]:
        found: list[object] = []
        for root, key in ((winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\{_WEBVIEW2}"),
                          (winreg.HKEY_CURRENT_USER, rf"Software\{_WEBVIEW2}")):
            try:
                with winreg.OpenKey(root, key) as handle:
                    found.append(winreg.QueryValueEx(handle, "pv")[0])
            except OSError:
                continue
        return found

    class WinRegistry:
        """HKEY_CURRENT_USER, through winreg."""

        def get(self, key: str, name: str) -> object | None:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                    return winreg.QueryValueEx(handle, name)[0]
            except OSError:
                return None

        def set(self, key: str, name: str, value: str) -> None:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
                winreg.SetValueEx(handle, name, 0, winreg.REG_SZ, value)

        def delete(self, key: str, name: str) -> None:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0,
                                    winreg.KEY_SET_VALUE) as handle:
                    winreg.DeleteValue(handle, name)
            except FileNotFoundError:
                pass
else:
    def _webview2_versions() -> list[object]:
        return []

    class WinRegistry:
        """No registry here: nothing is set, so nothing is found."""

        def get(self, key: str, name: str) -> object | None:
            return None

        def set(self, key: str, name: str, value: str) -> None:
            raise OSError("there is no Windows registry on this system")

        def delete(self, key: str, name: str) -> None:
            return None


def _registry(registry: Registry | None) -> Registry:
    return registry if registry is not None else WinRegistry()


# ---- the install -----------------------------------------------------------

def install_dir(program: Path | None = None, build: dict | None = None) -> Path | None:
    """The installer's folder holding this program, or None for anything else
    (a checkout, another platform, a program folder unpacked by hand)."""
    build = paths.build_info() if build is None else build
    if not build or build.get("target") != TARGET:
        return None
    program = (program or paths.PROGRAM_DIR).resolve()
    base = program.parent.parent
    if program.name != "program" or not program.parent.name.startswith("app-"):
        return None
    # The link itself, not where it leads: a process Setup starts inherits its
    # RedirectionGuard and can't follow a junction a non-administrator made.
    return base if _is_link(base / "current") else None


def python(base: Path, *, windowed: bool = False) -> Path:
    """The interpreter of the version in use, through `current`."""
    return base / "current" / "python" / ("pythonw.exe" if windowed else "python.exe")


def command(base: Path) -> Path:
    return base / "bin" / "yurios.cmd"


def uninstaller(base: Path) -> Path | None:
    found = sorted(base.glob("unins*.exe"))
    return found[0] if found else None


# ---- the login entry -------------------------------------------------------

def login_command(base: Path) -> str:
    """What the login entry runs: start her, open nothing (§45.6's login entry)."""
    return f'"{python(base, windowed=True)}" -X utf8 -m yurios start'


def _approved_off(registry: Registry) -> bool:
    value = registry.get(APPROVED_KEY, VALUE)
    return isinstance(value, (bytes, bytearray)) and len(value) > 0 and value[0] & 1 == 1


def login_state(registry: Registry | None = None) -> str:
    """"on", "off", "switched-off" (by the person, in Settings or Task
    Manager) or "foreign" (a value of that name that isn't ours)."""
    registry = _registry(registry)
    value = registry.get(RUN_KEY, VALUE)
    if value is None:
        return "off"
    if not isinstance(value, str) or _OURS not in value:
        return "foreign"
    return "switched-off" if _approved_off(registry) else "on"


def login_on(base: Path, registry: Registry | None = None) -> str:
    """Write our login entry, or refuse a value that isn't ours. A switch-off
    the person made in Settings is theirs to undo there, and is left alone:
    `on` here only re-points the entry. Answers the state after."""
    registry = _registry(registry)
    if login_state(registry) == "foreign":
        raise FileExistsError(f"HKCU\\{RUN_KEY}\\{VALUE} exists and is not YuriOS's own "
                              "entry; left alone")
    registry.set(RUN_KEY, VALUE, login_command(base))
    return login_state(registry)


def login_off(registry: Registry | None = None) -> bool:
    """Remove our login entry. False when there was none of ours."""
    registry = _registry(registry)
    if login_state(registry) not in ("on", "switched-off"):
        return False
    registry.delete(RUN_KEY, VALUE)
    registry.delete(APPROVED_KEY, VALUE)
    return True


# ---- the desktop -----------------------------------------------------------

def webview2() -> bool:
    """Whether the WebView2 runtime is here. Windows 11 has it, and most Windows
    10 computers. Without it pywebview falls back to Internet Explorer's engine,
    which runs neither her page nor the startup window's: a failed launch showed
    an empty window, and the message box that would have said why stayed away."""
    return any(isinstance(version, str) and version.strip(" 0.")
               for version in _webview2_versions())


def set_app_id() -> None:
    """Carry the Start menu entry's app id (no-op off Windows). Never raises."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (OSError, AttributeError):
        pass


#: How long a message box waits for someone before closing by itself: a launch
#: from a session nobody is looking at must not hang on it forever.
MESSAGE_TIMEOUT_MS = 120_000


def _message_box(summary: str, body: str = "") -> None:
    """Show the blocking Windows message box (invoked in a detached helper)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        text = f"{summary}\n\n{body}" if body else summary
        flags = 0x40 | 0x10000 | 0x40000      # information, set foreground, topmost
        box = getattr(user32, "MessageBoxTimeoutW", None)
        if box is not None:
            box(None, text, "YuriOS", flags, 0, MESSAGE_TIMEOUT_MS)
        else:                                  # pragma: no cover - every Windows has it
            user32.MessageBoxW(None, text, "YuriOS", flags)
    except (OSError, AttributeError):
        pass


def message(summary: str, body: str = "") -> None:
    """A message box, for a launch with no terminal to print to. Closes by
    itself after two minutes, and the caller does not wait for it. Never raises."""
    if sys.platform != "win32":
        return
    from yurios import proc

    try:
        proc.spawn_detached(
            [sys.executable, "-c",
             "import sys; from yurios import winsetup; "
             "winsetup._message_box(sys.argv[1], sys.argv[2])",
             summary, body],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
    except OSError:
        pass


def start_uninstaller(base: Path) -> Path | None:
    """Open the installer's uninstaller, detached, and answer it (None: none)."""
    found = uninstaller(base)
    if found is None:
        return None
    from yurios import proc

    proc.spawn_detached([str(found)], stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return found


# ---- versions and `current` ------------------------------------------------

def _is_link(path: Path) -> bool:
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)      # Python 3.12+
    return bool(isjunction and isjunction(path))


def _remove_link(path: Path) -> None:
    """Remove a link to a folder — never what it points at."""
    if not _is_link(path):
        if path.exists():
            raise OSError(f"{path} is not a link; left alone")
        return
    if sys.platform == "win32":
        os.rmdir(path)               # on a junction, removes the junction itself
    else:
        os.unlink(path)


def _make_link(target: Path, link: Path) -> None:
    """A junction on Windows (no administrator needed, unlike a symbolic link);
    a symbolic link elsewhere, which is what the tests run on."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


#: The one place a link is made, and the one place it may point into. Both are
#: folders the package fills, so nothing of anyone's own is ever in the way.
ENGINE_LINKS = "engine/node_modules/"
ENGINE = "engine/"
#: A path as the build file writes one: plain names joined by "/". So no drive,
#: no share, no backslash, no "..", and no name ending in a dot, which Windows
#: reads as another name.
_PLAIN_PATH = re.compile(r"(?:[\w@.-]*[\w@-]/)*[\w@.-]*[\w@-]", re.ASCII)


def _link_and_folder(program: Path, name: object, folder: object) -> tuple[Path, Path] | None:
    """Where a listed link and its folder are, or None for a pair that isn't an
    engine package inside *program*. What stands in a link's place gets deleted,
    so this decides what may be."""
    if not (isinstance(name, str) and _PLAIN_PATH.fullmatch(name)
            and isinstance(folder, str) and _PLAIN_PATH.fullmatch(folder)
            and name.startswith(ENGINE_LINKS)
            and folder.startswith(ENGINE) and not folder.startswith(ENGINE_LINKS)):
        return None
    link, target = program / name, program / folder
    # A link on the way there would carry either one out of the program.
    if any(Path(os.path.realpath(p)) != p for p in (link.parent, target)):
        return None
    return link, target


def link_program(program: Path | None = None, build: dict | None = None) -> int:
    """Make the links inside the program folder that its package couldn't carry:
    `links` in the build file, `{link: folder}`, both relative to the program.
    Answers how many it made. A checkout, and a package that lists none, has
    nothing to do.

    npm links the engine's own packages into `node_modules`, and Node runs their
    TypeScript only where they really live. Neither the installer nor the update
    archive can hold a junction: both unpacked a copy of each package under
    `node_modules`, and no World could start. So the package leaves the links
    out, and the house makes them when it starts. That covers an install, an
    update and a rollback alike. A copy found where a link belongs is replaced.
    This is the one write into a packaged program's folder (SPEC §45.1), so it is
    kept to `ENGINE_LINKS`."""
    build = paths.build_info() if build is None else build
    links = (build or {}).get("links")
    if not isinstance(links, dict):
        return 0
    program = Path(os.path.realpath(program or paths.PROGRAM_DIR))
    made = 0
    for name, folder in links.items():
        pair = _link_and_folder(program, name, folder)
        if pair is None:
            log.warning("not linking %r to %r: only the engine's own packages are", name, folder)
            continue
        link, target = pair
        if not target.is_dir():
            log.warning("%s belongs in this program and isn't there", target)
            continue
        if same(link, target):
            continue
        if _is_link(link):
            _remove_link(link)
        elif link.is_dir():
            shutil.rmtree(link)
        link.parent.mkdir(parents=True, exist_ok=True)
        _make_link(target, link)
        made += 1
    return made


def current(base: Path) -> Path | None:
    """The version folder `current` points at, or None."""
    link = base / "current"
    if not _is_link(link):
        return None
    return Path(os.path.realpath(link))


def point_current(base: Path, target: Path) -> None:
    """Point `current` at the version folder *target*. A new link is made
    beside it first, so the only moment without one is between the old link's
    removal and the new one's rename; an apply that is cut off there is put
    right by `update.recover`, which knows which one was meant."""
    link, fresh = base / "current", base / ".current.new"
    _remove_link(fresh)
    _make_link(target, fresh)
    _remove_link(link)
    os.replace(fresh, link)


def versions(base: Path) -> list[Path]:
    """The version folders in an install, oldest first."""
    from packaging.version import InvalidVersion, Version

    def order(path: Path) -> tuple:
        try:
            return (0, Version(path.name.removeprefix("app-")))
        except InvalidVersion:
            return (1, path.name)
    return sorted((p for p in base.glob("app-*") if p.is_dir() and not _is_link(p)), key=order)


def same(a: Path | None, b: Path | None) -> bool:
    if a is None or b is None:
        return False
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
