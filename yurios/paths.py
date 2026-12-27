"""Where the program is, and where the person's data is (SPEC §45).

Two folders, which a checkout happens to make one:

- **The program** (`PROGRAM_DIR`): the folder that holds the `yurios` package and
  the files shipped beside it — `web/dist`, `engine/`, `soul-src/`, `cards/`,
  `desktop-shell/`, `.env.example`. A packaged install treats it as read-only
  and may move it: nothing here may be written at runtime, and nothing here may
  be found through the working directory.
- **The installation** (`install_root()`): `.env`, `.yurios/`, `data/`, the
  legacy `vault/`, `models/` and the records beside them. Everything she
  remembers lives here, so here is what a backup, an upgrade and an uninstall
  must never lose.

Which installation a process belongs to, in order:

1. `YURIOS_ROOT`, when set: a second checkout, a test, or a launcher's choice. A
   relative value is pinned to an absolute one the first time it is read.
2. A packaged program (`yurios/_build.json` exists, written by the packager):
   the platform's data folder — `$XDG_DATA_HOME/YuriOS` (else
   `~/.local/share/YuriOS`) on Linux, `~/Library/Application Support/YuriOS` on
   macOS, `%APPDATA%\\YuriOS` on Windows. Moving or replacing the program never
   moves her.
3. A checkout (`pyproject.toml` beside the package): the checkout itself, as
   `install.sh` has always laid it out.
4. Otherwise, the working directory.

Standard library only, and nothing from `yurios`: `daemon`, the CLI and the
server all ask this before anything else is importable or configured.
"""
from __future__ import annotations

import json
import os
import platform
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: The folder holding the `yurios` package and everything shipped beside it.
PROGRAM_DIR = Path(__file__).resolve().parent.parent

#: The mode a folder of hers is made with: hers alone (SPEC §11.8). Not on
#: Windows, where Python turns 0o700 into an ACL of SYSTEM, Administrators and
#: the folder's owner. A folder made from an elevated terminal is owned by the
#: Administrators group, so the person's own, unelevated session is then locked
#: out of it. There a new folder inherits its parent's ACL instead, and
#: %APPDATA% is already the user's alone (SPEC §45.9).
PRIVATE_DIR_MODE = 0o777 if os.name == "nt" else 0o700
#: Written by the packager, never by a checkout: its presence is what makes this
#: a packaged program, and it carries the version and commit git can't supply.
BUILD_FILE = Path(__file__).resolve().parent / "_build.json"
APP_NAME = "YuriOS"
ROOT_ENV = "YURIOS_ROOT"


def build_info(path: Path | None = None) -> dict[str, Any] | None:
    """The packager's record ({version, commit, built, target}), or None in a checkout."""
    try:
        value = json.loads((path or BUILD_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def program_version() -> str:
    """The program's version: the build file's, else the installed metadata's."""
    build = build_info()
    if build and build.get("version"):
        return str(build["version"])
    from importlib import metadata
    try:
        return metadata.version("yurios")
    except metadata.PackageNotFoundError:
        return "unknown"


def packaged(path: Path | None = None) -> bool:
    return (path or BUILD_FILE).is_file()


def platform_data_dir(system: str | None = None, env: Mapping[str, str] | None = None,
                      home: Path | None = None) -> Path:
    """Where this platform keeps an application's per-user data."""
    system = system or platform.system()
    env = os.environ if env is None else env
    home = home or Path.home()
    if system == "Windows":
        base = env.get("APPDATA")
        # A relative value would change meaning after the launcher enters it.
        if base and Path(base).is_absolute():
            return Path(base) / APP_NAME
        return home / "AppData" / "Roaming" / APP_NAME
    if system == "Darwin":
        return home / "Library" / "Application Support" / APP_NAME
    base = env.get("XDG_DATA_HOME")
    # XDG: a relative value is invalid and must be ignored.
    if base and Path(base).is_absolute():
        return Path(base) / APP_NAME
    return home / ".local" / "share" / APP_NAME


def install_root(env: Mapping[str, str] | None = None, *,
                 program_dir: Path | None = None, is_packaged: bool | None = None,
                 cwd: Path | None = None) -> Path:
    """The installation this process addresses (see the module docstring).

    A relative `YURIOS_ROOT` means relative to where it was first read. The
    answer is written back to the environment as an absolute path, so a later
    `chdir` (the CLI enters the installation) and every child process (the
    daemon's server) keep addressing the same folder rather than `house/house`.
    """
    live = env is None
    env = os.environ if env is None else env
    override = env.get(ROOT_ENV)
    if override:
        root = (cwd or Path.cwd()) / Path(override).expanduser()
        resolved = root.resolve()
        if live and override != str(resolved):
            os.environ[ROOT_ENV] = str(resolved)
        return resolved
    if packaged() if is_packaged is None else is_packaged:
        return platform_data_dir(env=env)
    program = program_dir or PROGRAM_DIR
    if (program / "pyproject.toml").exists():
        return program
    return cwd or Path.cwd()


def is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True
