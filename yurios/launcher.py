"""How a packaged YuriOS is launched and sits on the desktop (SPEC §45.6).

A checkout is started from a terminal. A packaged program is started by a
double-click, a menu entry or the login session, so it needs four things a
checkout never did:

- **Its version**, from the packager's build file (or the checkout's metadata).
- **A supervisor that outlives the click.** An AppImage is a mounted image: the
  mount lasts exactly as long as the process the AppImage started. A supervisor
  forked from that process and left running loses its own program files the
  moment the click's process exits. So under an AppImage the supervisor is
  started by running the AppImage *again* (`$APPIMAGE daemon …`): that run has a
  mount of its own, held for as long as the supervisor lives.
- **A way into her room**, signed in: the owner token is traded over loopback
  for a single-use code, as the tray does, so the token never reaches the
  browser's history.
- **Desktop entries**: a menu entry, and an open-at-login entry that starts her
  without opening anything. Both are freedesktop `.desktop` files that name the
  AppImage by its path, and both are re-pointed when that file has moved.
- **A `yurios` command** for a terminal: `~/.local/bin/yurios`, a two-line
  script that runs the AppImage, re-pointed the same way.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import quote

from yurios import macsetup, pairing, paths

#: Written into every entry this module writes: how it knows a file is its own.
ENTRY_KEY = "X-YuriOS-Entry"
ENTRY_NAME = "yurios.desktop"
ICON_NAME = "yurios"
ICON_SIZE = 256
#: Remembers what the person chose about the menu entry, so a removed one stays removed.
CHOICES = Path(".yurios") / "desktop.json"
#: The line that marks a `yurios` command script as this module's own.
COMMAND_KEY = f"# {ENTRY_KEY}=command"


def version() -> str:
    """The program's version: the build file's, else the installed metadata's."""
    return paths.program_version()


def version_text() -> str:
    build = paths.build_info() or {}
    commit = str(build.get("commit") or "")[:12]
    return f"YuriOS {version()}" + (f" ({commit})" if commit else "")


def appimage(env: Mapping[str, str] | None = None) -> Path | None:
    """The AppImage file this program was started from, or None.

    The AppImage runtime sets `APPIMAGE` to the file's absolute path. It is only
    believed for a packaged program, so a stray variable in a checkout's shell
    can't make `yurios start` launch some other file."""
    env = os.environ if env is None else env
    value = env.get("APPIMAGE")
    if not value or not paths.packaged():
        return None
    path = Path(value)
    return path if path.is_absolute() and path.is_file() else None


def launch_path(env: Mapping[str, str] | None = None) -> Path | None:
    """What runs this program from outside it: the AppImage file, or the macOS
    app's entry point (SPEC §45.10). None for a checkout, and for the Windows
    install, whose entries go through its installer's `current` (§45.9)."""
    image = appimage(env)
    if image is not None:
        return image
    app = macsetup.app_bundle()
    return macsetup.executable(app) if app is not None else None


def console_python(executable: str | None = None) -> str:
    """This Python, as a console program. A Windows launch from the Start menu
    runs `pythonw.exe`, which has no console; a house run on it would give every
    git or Node it starts a console window of its own, flashing up and away.
    `python.exe` beside it, started detached (`proc.detached`), has a console
    with no window that all of them share."""
    exe = Path(executable or sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").is_file():
        return str(exe.with_name("python.exe"))
    return str(exe)


def self_command(env: Mapping[str, str] | None = None) -> list[str]:
    """argv that runs this program's CLI from outside it: the AppImage or the
    app's entry point, or this Python."""
    entry = launch_path(env)
    if entry is not None:
        return [str(entry)]
    return [console_python(), "-m", "yurios"]


def supervisor_command(root: Path, env: Mapping[str, str] | None = None) -> list[str]:
    """argv for a detached supervisor of the installation at `root`."""
    entry = launch_path(env)
    if entry is not None:
        return [str(entry), "daemon", "--root", str(root)]
    return [console_python(), "-m", "yurios.daemon", "--root", str(root)]


# --- her room -----------------------------------------------------------------

def origin(host: str, port: int) -> str:
    """Where this machine reaches the server: a wildcard bind is reached on loopback."""
    if host in ("", "0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}"


def local_origin(host: str, port: int) -> str | None:
    """`origin`, when its address is this machine's — pinned to the address that
    was checked (`security.local_address`) — else None: nothing is sent there."""
    from yurios.security import local_address

    if host in ("", "0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    address = local_address(host.strip("[]"))
    return None if address is None else origin(address, port)


def signed_in_url(base: str, token: str, path: str = "/") -> str:
    """A link into the house that signs this browser in, or the bare page.

    The reusable owner token is spent only on loopback, never through a proxy,
    for a single-use code (`pairing.sign_in_code`); the link carries the code.
    With no token there is nothing to sign in to, and if the trade fails — or
    the house is on an address that isn't loopback — the page asks."""
    code = pairing.sign_in_code(base, token)
    if code:
        return f"{base}/auth?code={quote(code, safe='')}&next={quote(path, safe='')}"
    return f"{base}{path}"


def open_url(url: str) -> bool:
    """Hand a URL to the desktop's browser. False when there is nothing to hand it to."""
    if sys.platform == "win32":                  # pragma: no cover - not Linux
        try:
            os.startfile(url)                    # type: ignore[attr-defined]
        except OSError:
            return False
        return True
    opener = shutil.which("xdg-open") or shutil.which("open")
    if opener is None:
        return False
    try:
        subprocess.Popen([opener, url], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        return False
    return True


def notify_icon(env: Mapping[str, str] | None = None) -> str | None:
    """The app icon as a file a notification can name (SPEC §45.6), or None.

    Named by path, not tied to the menu entry by the `desktop-entry` hint:
    GNOME 50 shows no banner at all for a notification carrying that hint. It
    is kept in the cache rather than borrowed from the menu entry, whose icon
    goes when the person turns the entry off, and redrawn when the program is
    newer than it."""
    env = os.environ if env is None else env
    cache = Path(env.get("XDG_CACHE_HOME") or Path(env.get("HOME") or Path.home()) / ".cache")
    path = cache / "yurios" / "icon.png"
    try:
        if not path.is_file() or path.stat().st_mtime < Path(__file__).stat().st_mtime:
            write_icon(path)
    except (OSError, ValueError):
        return None
    return str(path)


def notify(summary: str, body: str = "") -> None:
    """A desktop notification, for a launch with no terminal to print to. Never raises.
    On Windows a message box (SPEC §45.9): a launch from the Start menu has
    nothing else to answer in."""
    if sys.platform == "win32":
        from yurios import winsetup

        winsetup.message(summary, body)
        return
    if sys.platform == "darwin":
        macsetup.message(summary, body)       # a dialog, as on Windows (SPEC §45.10)
        return
    sender = shutil.which("notify-send")
    if sender is None:
        return
    icon = notify_icon()
    try:
        subprocess.run([sender, "--app-name=YuriOS", *([f"--icon={icon}"] if icon else []),
                        "--", summary, body], timeout=5,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


# --- desktop entries ----------------------------------------------------------

def _data_home(env: Mapping[str, str]) -> Path:
    base = env.get("XDG_DATA_HOME")
    return Path(base) if base and Path(base).is_absolute() else Path.home() / ".local" / "share"


def _config_home(env: Mapping[str, str]) -> Path:
    base = env.get("XDG_CONFIG_HOME")
    return Path(base) if base and Path(base).is_absolute() else Path.home() / ".config"


def menu_path(env: Mapping[str, str] | None = None) -> Path:
    return _data_home(os.environ if env is None else env) / "applications" / ENTRY_NAME


def login_path(env: Mapping[str, str] | None = None) -> Path:
    return _config_home(os.environ if env is None else env) / "autostart" / ENTRY_NAME


def icon_path(env: Mapping[str, str] | None = None) -> Path:
    return (_data_home(os.environ if env is None else env) / "icons" / "hicolor"
            / f"{ICON_SIZE}x{ICON_SIZE}" / "apps" / f"{ICON_NAME}.png")


def exec_quote(arg: str) -> str:
    """One argument of a desktop entry's `Exec=` key, quoted per the spec.

    Inside double quotes, `"`, `` ` ``, `$` and `\\` take a backslash; and since
    the whole value is also a string value, every backslash is then doubled
    again. A literal `%` is `%%` (a lone one would be a field code)."""
    inner = "".join("\\" + ch if ch in '"`$\\' else ch for ch in arg)
    return '"' + inner.replace("\\", "\\\\").replace("%", "%%") + '"'


def exec_line(command: list[str]) -> str:
    return "Exec=" + " ".join(exec_quote(arg) for arg in command)


def entry_text(command: list[str], *, kind: str, icon: str = ICON_NAME) -> str:
    """A `.desktop` file for `command`. kind: "menu" (opens her) or "login".

    The menu entry names its icon by path rather than by theme name: a shell
    that looked `yurios` up while it was missing (an uninstall, then a
    reinstall) keeps it as missing and draws a gear, where a path is read when
    it is drawn. `StartupWMClass` claims her window, whose X11 class is
    `yurios` (`world/window.py`), so the dock shows it as YuriOS."""
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=YuriOS",
        "Comment=Your companion, running on this computer",
        exec_line(command),
        f"Icon={icon}",
        "Terminal=false",
        "Categories=Utility;",
    ]
    if kind == "login":
        # Starts her for the session; opens nothing (SPEC §45.6).
        lines += ["NoDisplay=true", "X-GNOME-Autostart-enabled=true"]
    else:
        lines += ["StartupNotify=false", f"StartupWMClass={ICON_NAME}"]
    lines.append(f"{ENTRY_KEY}={kind}")
    return "\n".join(lines) + "\n"


def _main_group(text: str) -> dict[str, str]:
    """The `[Desktop Entry]` group's keys (the first value of each)."""
    keys: dict[str, str] = {}
    group = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            group = stripped[1:-1]
        elif group == "Desktop Entry" and "=" in stripped and not stripped.startswith("#"):
            key, _, value = stripped.partition("=")
            keys.setdefault(key.strip(), value.strip())
    return keys


def switched_off(path: Path, kind: str) -> bool:
    """Whether the desktop has turned our entry off without deleting it.

    A desktop's own settings switch an autostart entry off in place —
    GNOME's Startup Applications and Tweaks write `X-GNOME-Autostart-enabled=false`,
    KDE and the spec write `Hidden=true` — and a menu editor hides a menu entry
    with `NoDisplay=true` (our login entry carries that one on purpose)."""
    try:
        keys = _main_group(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return False
    if keys.get("Hidden", "").lower() == "true":
        return True
    if kind == "login":
        return keys.get("X-GNOME-Autostart-enabled", "").lower() == "false"
    return keys.get("NoDisplay", "").lower() == "true"


def ours(path: Path) -> bool:
    """Whether `path` is an entry this module wrote (never touch anyone else's)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return any(line.startswith(f"{ENTRY_KEY}=") for line in text.splitlines())


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text, encoding="utf-8")
    temp.chmod(0o644)
    os.replace(temp, path)


#: Her face and both ears, in the shipped 832-pixel portrait: the part of it
#: that still reads as her at 32 pixels.
ICON_FACE = (130, 20, 650, 540)

#: The freedesktop thumbnail cache's folders and their sizes. File managers
#: draw a cached thumbnail in place of a file's icon, and a GNOME Files that
#: ignores custom icons (50 does) still draws these.
THUMBNAIL_SIZES = (("normal", 128), ("large", 256), ("x-large", 512), ("xx-large", 1024))


def app_icon(size: int = ICON_SIZE, inset: float = 0.07):
    """YuriOS's application icon: Yuri's shipped portrait, framed as an app icon
    (SPEC §45.6). Her face on a rounded tile, inset the way the desktop's own
    icons are, with a hairline of light on the edge so it reads on a dark dock
    and a soft shadow under it. *inset* is the share of the canvas left on each
    side: GNOME's icons sit at about 7%, macOS's grid at 100/1024 (§45.10). A
    program shipped without the portrait gets the tray's ◇. Returns an RGBA PIL
    image."""
    import io

    from PIL import Image, ImageChops, ImageDraw, ImageFilter

    from yurios.characters.defaults import default_portrait_bytes

    portrait = default_portrait_bytes()
    if portrait is None:
        from yurios.world.tray import _gem_argb

        argb = _gem_argb(size, glow=False)
        rgba = bytearray(len(argb))
        rgba[0::4], rgba[1::4], rgba[2::4], rgba[3::4] = (argb[1::4], argb[2::4],
                                                          argb[3::4], argb[0::4])
        return Image.frombytes("RGBA", (size, size), bytes(rgba))

    with Image.open(io.BytesIO(portrait)) as source:
        image = source.convert("RGB")
    face = ICON_FACE if image.size == (832, 832) else _centre_square(image.size)
    scale = 4 if size <= 256 else 2 if size <= 512 else 1   # draw large, shrink once
    big = size * scale
    margin = round(big * inset)
    tile = big - 2 * margin
    radius = round(tile * 0.22)
    box = (margin, margin, margin + tile, margin + tile)

    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius, fill=255)
    art = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    art.paste(image.crop(face).resize((tile, tile), Image.Resampling.LANCZOS), (margin, margin))
    art.putalpha(mask)

    shadow = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    drop = round(big * 0.012)
    ImageDraw.Draw(shadow).rounded_rectangle(
        (box[0], box[1] + drop, box[2], box[3] + drop), radius, fill=(0, 0, 0, 110))
    shadow = shadow.filter(ImageFilter.GaussianBlur(big * 0.018))

    ring = Image.new("L", (big, big), 0)
    ImageDraw.Draw(ring).rounded_rectangle(box, radius, outline=255,
                                           width=max(1, round(big * 0.008)))
    highlight = Image.new("RGBA", (big, big), (255, 255, 255, 0))
    highlight.putalpha(ImageChops.multiply(ring, mask).point(lambda v: v * 46 // 255))

    out = Image.alpha_composite(Image.alpha_composite(shadow, art), highlight)
    return out if scale == 1 else out.resize((size, size), Image.Resampling.LANCZOS)


def _face(size: int):
    """Her face edge to edge, opaque, for a file manager's thumbnail: Files
    frames and rounds a thumbnail itself, and draws a checkerboard behind any
    transparent pixel, which turned the icon's inset into a grey border."""
    import io

    from PIL import Image

    from yurios.characters.defaults import default_portrait_bytes

    portrait = default_portrait_bytes()
    if portrait is None:
        return app_icon(size)
    with Image.open(io.BytesIO(portrait)) as source:
        image = source.convert("RGB")
    face = ICON_FACE if image.size == (832, 832) else _centre_square(image.size)
    return image.crop(face).resize((size, size), Image.Resampling.LANCZOS)


def _centre_square(size: tuple[int, int]) -> tuple[int, int, int, int]:
    side = min(size)
    left, top = (size[0] - side) // 2, (size[1] - side) // 2
    return (left, top, left + side, top + side)


def write_icon(path: Path, size: int = ICON_SIZE) -> None:
    """The application icon as a PNG: the AppImage's `.DirIcon` and the menu
    entry's (SPEC §45.6). The tray keeps its ◇, which says how she is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    app_icon(size).save(temp, format="PNG")
    temp.chmod(0o644)
    os.replace(temp, path)


def _thumbnail_paths(image: Path, env: Mapping[str, str]) -> tuple[str, list[tuple[Path, int]]]:
    import hashlib

    uri = image.resolve().as_uri()
    name = hashlib.md5(uri.encode("utf-8")).hexdigest() + ".png"
    cache = Path(env.get("XDG_CACHE_HOME") or Path(env.get("HOME") or Path.home()) / ".cache")
    return uri, [(cache / "thumbnails" / folder / name, size)
                 for folder, size in THUMBNAIL_SIZES]


def _thumbnail_current(path: Path, uri: str, mtime: int) -> bool:
    from PIL import Image

    try:
        with Image.open(path) as png:
            text = getattr(png, "text", {})
            return text.get("Thumb::URI") == uri and text.get("Thumb::MTime") == str(mtime)
    except (OSError, ValueError):
        return False


def write_thumbnails(env: Mapping[str, str] | None = None) -> bool:
    """Give the AppImage file her icon in the file manager (SPEC §45.6).

    A file manager draws an executable with a stock gear: nothing reads the
    icon inside an AppImage, and GNOME Files 50 ignores a custom-icon tag. It
    does draw a file's cached thumbnail — the freedesktop thumbnail spec,
    which is how `appimaged` gives AppImages theirs: a PNG named for the MD5 of
    the file's URI, carrying that URI and the file's mtime, and void when
    either moves. So every launch checks them, and writes them when the
    AppImage is new, moved or replaced. True when it wrote any."""
    env = os.environ if env is None else env
    image = appimage(env)
    if image is None:
        return False
    try:
        mtime = int(image.stat().st_mtime)
    except OSError:
        return False
    uri, targets = _thumbnail_paths(image, env)
    if all(_thumbnail_current(path, uri, mtime) for path, _ in targets):
        return False
    from PIL import Image, PngImagePlugin

    master = _face(max(size for _, size in targets))
    for path, size in targets:
        info = PngImagePlugin.PngInfo()
        info.add_text("Thumb::URI", uri)
        info.add_text("Thumb::MTime", str(mtime))
        info.add_text("Software", "YuriOS")
        path.parent.mkdir(parents=True, exist_ok=True, mode=paths.PRIVATE_DIR_MODE)
        temp = path.with_name(f".{path.name}.tmp")
        master.resize((size, size), Image.Resampling.LANCZOS).save(temp, format="PNG",
                                                                    pnginfo=info)
        temp.chmod(0o600)
        os.replace(temp, path)
    return True


def remove_thumbnails(env: Mapping[str, str] | None = None) -> None:
    """Take the AppImage's thumbnails back, at uninstall."""
    env = os.environ if env is None else env
    image = appimage(env)
    if image is None:
        return
    for path, _ in _thumbnail_paths(image, env)[1]:
        path.unlink(missing_ok=True)


def install_entry(kind: str, command: list[str],
                  env: Mapping[str, str] | None = None) -> Path:
    """Write the menu ("menu") or open-at-login ("login") entry. Refuses a stranger's file."""
    path = menu_path(env) if kind == "menu" else login_path(env)
    if (path.exists() or path.is_symlink()) and not ours(path):
        raise FileExistsError(f"{path} exists and is not YuriOS's own entry; left alone")
    icon = str(icon_path(env)) if kind == "menu" else ICON_NAME
    _write(path, entry_text(command, kind=kind, icon=icon))
    if kind == "menu":
        write_icon(icon_path(env))
    return path


def remove_entry(kind: str, env: Mapping[str, str] | None = None) -> bool:
    """Remove our entry of this kind. False when there was none of ours."""
    path = menu_path(env) if kind == "menu" else login_path(env)
    if not ours(path):
        return False
    path.unlink(missing_ok=True)
    if kind == "menu":
        icon = icon_path(env)
        icon.unlink(missing_ok=True)
    return True


def entry_command(kind: str, env: Mapping[str, str] | None = None) -> list[str]:
    """What each entry runs: the menu opens her room, login only starts her."""
    return [*self_command(env), "open" if kind == "menu" else "start"]


def refresh_entries(env: Mapping[str, str] | None = None) -> list[Path]:
    """Re-point our existing entries at this program, if it has moved. Answers what changed.

    An AppImage is one file a person can move or replace with a newer one; an
    entry naming the old path would start nothing at the next login.

    Only the `Exec=` line is ours to change. Everything else in the file may be
    the desktop's by now — switching an autostart entry off writes
    `X-GNOME-Autostart-enabled=false` or `Hidden=true` into it in place — and a
    refresh that rewrote the whole file would quietly turn it back on."""
    changed: list[Path] = []
    for kind in ("menu", "login"):
        path = menu_path(env) if kind == "menu" else login_path(env)
        if not ours(path):
            continue
        try:
            current = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        updated = _with_exec(current, exec_line(entry_command(kind, env)))
        if updated != current:
            _write(path, updated)
            changed.append(path)
    app = macsetup.app_bundle()
    if app is not None and macsetup.refresh(app, env):
        changed.append(macsetup.agent_path(env))
    command = command_path(env)
    if command_is_ours(command) and launch_path(env) is not None:
        wanted = command_text(self_command(env))
        try:
            current = command.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            current = wanted
        if current != wanted:
            _write_command(command, wanted)
            changed.append(command)
    return changed


def _with_exec(text: str, wanted: str) -> str:
    """`text` with its `[Desktop Entry]` group's `Exec=` line replaced (or added)."""
    lines = text.splitlines(keepends=True)
    group = None
    header = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            group = stripped[1:-1]
            if group == "Desktop Entry":
                header = index
        elif group == "Desktop Entry" and stripped.split("=", 1)[0].strip() == "Exec":
            ending = line[len(line.rstrip("\r\n")):] or "\n"
            lines[index] = wanted + ending
            return "".join(lines)
    if header is None:
        return text                         # not an entry we can make sense of
    lines.insert(header + 1, wanted + "\n")
    return "".join(lines)


# --- the terminal command -------------------------------------------------------

def command_path(env: Mapping[str, str] | None = None) -> Path:
    """`~/.local/bin/yurios`: the user's own bin, which Ubuntu, Debian and
    Fedora put on the PATH by themselves (from the next login when the folder
    is new)."""
    env = os.environ if env is None else env
    home = env.get("HOME")
    base = Path(home) if home and Path(home).is_absolute() else Path.home()
    return base / ".local" / "bin" / "yurios"


def command_text(command: list[str]) -> str:
    """The `yurios` script: run `command` with whatever arguments it was given."""
    return ("#!/bin/sh\n"
            f"{COMMAND_KEY}\n"
            "# Written by YuriOS, which re-points it when the program moves;\n"
            "# `yurios uninstall` removes it.\n"
            "exec " + " ".join(shlex.quote(arg) for arg in command) + ' "$@"\n')


def command_is_ours(path: Path) -> bool:
    """Whether `path` is a command script this module wrote. A symlink never is:
    that is how `install.sh` links a checkout's venv, and it is not ours to take."""
    if path.is_symlink():
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return COMMAND_KEY in text.splitlines()


def _write_command(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text, encoding="utf-8")
    temp.chmod(0o755)
    os.replace(temp, path)


def install_command(env: Mapping[str, str] | None = None) -> Path:
    """Write `~/.local/bin/yurios` for this AppImage. Refuses anyone else's file."""
    path = command_path(env)
    if (path.exists() or path.is_symlink()) and not command_is_ours(path):
        raise FileExistsError(f"{path} exists and is not YuriOS's own command; left alone")
    _write_command(path, command_text(self_command(env)))
    return path


def remove_command(env: Mapping[str, str] | None = None) -> bool:
    """Remove our command script. False when there was none of ours."""
    path = command_path(env)
    if not command_is_ours(path):
        return False
    path.unlink(missing_ok=True)
    return True


def cli_name(env: Mapping[str, str] | None = None) -> str:
    """How a person can run this program's CLI from a terminal *right now*, for
    the hints it prints: `yurios` when that name runs *this* AppImage (or macOS
    app), else our command's full path, else the AppImage or the app's entry
    point itself. A terminal opened before the
    command's folder existed won't find it until the next login — and a `yurios`
    it does find may be a checkout's, whose commands manage a different house."""
    env = os.environ if env is None else env
    if sys.platform == "win32":
        return _windows_cli_name(env)
    image = launch_path(env)
    if image is None:
        return "yurios"
    command = command_path(env)
    found = shutil.which("yurios", path=env.get("PATH"))
    if found:
        target = Path(found).resolve()
        if target == image.resolve() or (command_is_ours(command)
                                         and target == command.resolve()):
            return "yurios"
    home = env.get("HOME") or str(Path.home())
    if command_is_ours(command):
        shown = str(command)
        if home and shown.startswith(home.rstrip("/") + "/"):
            return "~/" + shown[len(home.rstrip("/")) + 1:]
        return shlex.quote(shown)
    return shlex.quote(str(image))


def _windows_cli_name(env: Mapping[str, str]) -> str:
    """`cli_name` for the Windows install (SPEC §45.9): `yurios` once this
    terminal's PATH reaches the installer's command, which a terminal opened
    before the install doesn't, else that command's full path."""
    from yurios import winsetup

    base = winsetup.install_dir()
    if base is None:
        return "yurios"
    ours = winsetup.command(base)
    found = shutil.which("yurios", path=env.get("PATH"))
    if found and os.path.normcase(str(Path(found).resolve())) == os.path.normcase(
            str(ours.resolve())):
        return "yurios"
    return f'"{ours}"' if " " in str(ours) else str(ours)


def _choices(root: Path) -> dict:
    try:
        value = json.loads((root / CHOICES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def remember(root: Path, **choices: bool) -> None:
    path = root / CHOICES
    value = {**_choices(root), **choices}
    path.parent.mkdir(parents=True, exist_ok=True, mode=paths.PRIVATE_DIR_MODE)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def forget(root: Path) -> None:
    """Drop every launch choice, so the next launch is a first launch again.

    The choices record what a person decided — the menu entry they removed
    stays removed — and `uninstall` is the one remover that isn't them
    deciding against an entry. Left behind, the record would tell a reinstall
    that the person had already taken the command and the menu entry away:
    the reinstalled AppImage started and wrote neither (SPEC §45.6).
    """
    try:
        (root / CHOICES).unlink()
    except FileNotFoundError:
        pass


def integrate(root: Path, env: Mapping[str, str] | None = None) -> Path | None:
    """On an AppImage's launch: add the menu entry the first time, unless the
    person has removed it before, and re-point the entries that exist. Answers
    the menu entry when this call added it. The macOS app is its own menu
    entry (SPEC §45.10): its launch only re-points the rest."""
    if appimage(env) is None:
        if launch_path(env) is not None:
            refresh_entries(env)
        return None
    added = None
    if "menu" not in _choices(root) and not menu_path(env).exists():
        try:
            added = install_entry("menu", entry_command("menu", env), env)
        except OSError:
            added = None
        remember(root, menu=added is not None)
    refresh_entries(env)
    return added


def integrate_command(root: Path, env: Mapping[str, str] | None = None) -> Path | None:
    """On an AppImage's launch: add the `yurios` command the first time, unless
    the person has removed it before or the name is someone else's. Answers the
    command when this call added it."""
    if launch_path(env) is None or "command" in _choices(root):
        return None
    path = command_path(env)
    if path.exists() or path.is_symlink():
        return None                        # a checkout's link, or theirs: leave it
    try:
        added: Path | None = install_command(env)
    except OSError:
        added = None
    remember(root, command=added is not None)
    return added
