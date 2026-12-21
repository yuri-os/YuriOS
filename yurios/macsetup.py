"""The macOS app around the program (SPEC §45.10).

The build (`packaging/macos/build.py`) makes one app, and the person drags it
from the disk image into Applications:

    YuriOS.app/Contents/
      MacOS/YuriOS          the entry point: `yurios <args>`, or `open` with none
      Resources/program/    the program (PROGRAM_DIR)
      Resources/python/     its interpreter; Resources/git/, Resources/node/
      Info.plist            the bundle: its identifier, version, microphone line

The app is the menu entry: Launchpad, Spotlight and the Dock find it by
itself. What this module adds around it:

- **Where it is running from.** An app opened straight from the disk image, or
  from Downloads before Finder has moved it (App Translocation runs it from a
  read-only copy at a random path), would be gone the moment the image is
  ejected, or at the next launch. Such an app says so and starts nothing.
- **The login entry**: a LaunchAgent, `~/Library/LaunchAgents/<id>.plist`,
  that runs the app's `start` at login and opens nothing. Re-pointed when the
  app moves, like the AppImage's entries. macOS lists it in System Settings →
  General → Login Items, where it can be switched off without deleting it;
  launchd then reports its label as disabled, and that choice stands.
- **A dialog** for a launch that fails, since a double-click has no terminal.
"""
from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from yurios import paths

TARGET = "macos-arm64"
#: The bundle identifier (packaging/macos/build.py's BUNDLE_ID), which is also
#: the LaunchAgent's label: one name for YuriOS in launchd and in Settings.
LABEL = "io.github.yuri-os.yurios"
APP_NAME = "YuriOS.app"
#: How long a launch's dialog waits for an answer before it closes itself.
DIALOG_SECONDS = 120


def app_bundle(program: Path | None = None, build: dict | None = None) -> Path | None:
    """The app this program runs from, or None for anything else (a checkout,
    another platform, a program folder copied out by hand)."""
    build = paths.build_info() if build is None else build
    if not build or build.get("target") != TARGET:
        return None
    program = program or paths.PROGRAM_DIR
    contents = program.parent.parent
    if (program.name != "program" or program.parent.name != "Resources"
            or contents.name != "Contents" or contents.parent.suffix != ".app"):
        return None
    return contents.parent


def executable(app: Path) -> Path:
    """The app's entry point, which runs `yurios` with the bundle's interpreter."""
    return app / "Contents" / "MacOS" / "YuriOS"


def _read_only(path: Path) -> bool:
    try:
        return bool(os.statvfs(path).f_flag & os.ST_RDONLY)
    except OSError:
        return False


def misplaced(app: Path) -> str:
    """Why the app can't keep her running from where it is, or "".

    A disk image and App Translocation's copy are both read-only mounts that
    vanish: on eject, and at the next launch. Her house would outlive neither."""
    if "/AppTranslocation/" in str(app) or _read_only(app):
        return ("YuriOS is running from the disk image or the Downloads folder. Drag "
                "YuriOS into Applications, then open it from there.")
    return ""


# ---- the login entry ----------------------------------------------------------

def agent_path(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    home = env.get("HOME")
    base = Path(home) if home and Path(home).is_absolute() else Path.home()
    return base / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def agent(app: Path) -> dict:
    """The LaunchAgent: `start` at login, nothing opened. The supervisor
    detaches into a session of its own and the job exits; AbandonProcessGroup
    keeps launchd from sweeping up what it started."""
    return {"Label": LABEL, "ProgramArguments": [str(executable(app)), "start"],
            "RunAtLoad": True, "AbandonProcessGroup": True}


def _read(path: Path) -> dict | None:
    try:
        with open(path, "rb") as handle:
            value = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return value if isinstance(value, dict) else None


def ours(path: Path) -> bool:
    """Whether the plist at *path* is YuriOS's login entry: our label, running
    an app's `start`. Anything else there is left alone."""
    value = _read(path)
    if value is None or value.get("Label") != LABEL:
        return False
    argv = value.get("ProgramArguments")
    return (isinstance(argv, list) and len(argv) == 2 and argv[1] == "start"
            and isinstance(argv[0], str) and argv[0].endswith("/Contents/MacOS/YuriOS"))


def _launchctl_disabled(uid: int) -> set[str]:
    """The labels launchd has switched off in this user's GUI domain: Login
    Items in System Settings switches an agent off this way."""
    try:
        out = subprocess.run(["launchctl", "print-disabled", f"gui/{uid}"],
                             capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return set(re.findall(r'"([^"]+)"\s*=>\s*(?:disabled|true)', out))


def login_state(env: Mapping[str, str] | None = None, *,
                disabled: set[str] | None = None) -> str:
    """`on`, `off`, `switched-off` (in System Settings, kept) or `foreign`."""
    path = agent_path(env)
    if not path.exists():
        return "off"
    if not ours(path):
        return "foreign"
    if disabled is None:
        disabled = _launchctl_disabled(os.getuid())
    return "switched-off" if LABEL in disabled else "on"


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    with open(temp, "wb") as handle:
        plistlib.dump(value, handle)
    os.replace(temp, path)


def login_on(app: Path, env: Mapping[str, str] | None = None, *,
             disabled: set[str] | None = None) -> str:
    """Write the login entry for *app*. A stranger's file is refused; an entry
    switched off in System Settings stays off (that is where it is turned back
    on). Answers the state afterwards."""
    path = agent_path(env)
    if path.exists() and not ours(path):
        raise FileExistsError(f"{path} exists and is not YuriOS's own login entry; left alone")
    _write(path, agent(app))
    return login_state(env, disabled=disabled)


def login_off(env: Mapping[str, str] | None = None) -> bool:
    """Remove our login entry. False when there was none of ours."""
    path = agent_path(env)
    if not ours(path):
        return False
    path.unlink(missing_ok=True)
    return True


def refresh(app: Path, env: Mapping[str, str] | None = None) -> bool:
    """Re-point our login entry at *app*, if the app has moved. Only the
    program changes: launchd keeps its switched-off record by label."""
    path = agent_path(env)
    if not ours(path):
        return False
    value = _read(path) or {}
    wanted = agent(app)["ProgramArguments"]
    if value.get("ProgramArguments") == wanted:
        return False
    _write(path, {**value, "ProgramArguments": wanted})
    return True


# ---- saying so ----------------------------------------------------------------

_DIALOG = """on run argv
    set message to item 1 of argv
    if (count of argv) > 1 then
        display dialog message with title "YuriOS" buttons {"OK"} default button 1 ¬
            with icon (POSIX file (item 2 of argv)) giving up after (item 3 of argv as integer)
    else
        display dialog message with title "YuriOS" buttons {"OK"} default button 1 ¬
            with icon caution giving up after 120
    end if
end run
"""


def message(summary: str, body: str = "", app: Path | None = None) -> None:
    """A dialog, for a launch with no terminal to print to, showing her icon.
    It closes by itself after two minutes, and the launch doesn't wait for it.
    Never raises."""
    if sys.platform != "darwin":
        return
    text = f"{summary}\n\n{body}" if body else summary
    app = app or app_bundle()
    icon = app / "Contents" / "Resources" / "YuriOS.icns" if app else None
    argv = ["osascript", "-e", _DIALOG, text]
    if icon is not None and icon.is_file():
        argv += [str(icon), str(DIALOG_SECONDS)]
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass
