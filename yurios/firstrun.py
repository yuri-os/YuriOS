"""A packaged program's first run: make her data folder what `install.sh` makes (SPEC §45).

A checkout is prepared by `install.sh`, which writes a private `.env` from
`.env.example` (with a fresh owner token), tightens the state it holds, and seeds
the first Vault from `soul-src/`. A packaged program has no installer step and
a read-only program folder, so the same three things happen here, into the
platform's data folder, the first time any `yurios` command runs.

Idempotent, and it never overwrites: an existing `.env` is kept, and a house
that already has a mind of any kind — anything in its Vault folder, a migrated
layout, a character registry, wherever `.env` puts `VAULT_DIR` and `DATA_DIR` —
is not seeded again. Seeding a Vault over a relationship would start it over at
zero, and seeding one beside a registry adds a character nobody asked for.

Two first runs at once (a launcher and the tray, say) take turns: preparation
holds `.yurios/firstrun.lock` from start to finish.
"""
from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from yurios import paths, private_state

log = logging.getLogger("yurios.firstrun")

LOCK_NAME = Path(".yurios") / "firstrun.lock"
#: How long a second first run waits for the first before giving up.
LOCK_WAIT_S = 600.0


@contextmanager
def locked(path: Path, *, wait_s: float = LOCK_WAIT_S) -> Iterator[None]:
    """Hold an exclusive lock on `path` across processes, waiting for it."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=paths.PRIVATE_DIR_MODE)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if sys.platform == "win32":
            import msvcrt

            deadline = time.monotonic() + wait_s
            while True:
                try:
                    # LK_LOCK itself retries for about ten seconds before raising.
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def configured_dirs(root: Path) -> tuple[Path, Path] | None:
    """(DATA_DIR, VAULT_DIR) exactly as the server will read them, relative to `root`.

    Read through `Config` itself, so the two can't drift: a blank `DATA_DIR=`
    is the installation folder, and `~` is not expanded, because that is what
    the server does with them. None when `.env` doesn't load. The caller then
    assumes a mind is there, because the safe mistake is to seed nothing.
    """
    from yurios.world.config import Config

    env = root / ".env"
    try:
        cfg = Config(_env_file=env if env.is_file() else None)  # type: ignore[call-arg]
    except Exception as exc:                 # pydantic's ValidationError, a bad file
        log.warning("can't read %s to see where her data is: %s", env, exc)
        return None

    def place(value: Path) -> Path:
        return value if value.is_absolute() else root / value

    return place(Path(cfg.data_dir)), place(Path(cfg.vault_dir))


def has_a_mind(dirs: tuple[Path, Path] | None) -> bool:
    """Whether this house already holds a character in any layout (or may: None)."""
    from yurios.seed import holds_anything

    if dirs is None:
        return True
    data_dir, vault_dir = dirs

    characters = data_dir / "characters"
    try:
        has_characters = characters.is_dir() and any(characters.iterdir())
    except OSError:
        has_characters = True
    return (holds_anything(vault_dir)
            or (data_dir / "layout.json").exists()
            or (data_dir / "characters.json").exists()
            or has_characters)


def prepared(root: Path) -> bool:
    """Whether `root` has its `.env` and a mind already: nothing left to do."""
    env = root / ".env"
    if not (env.exists() or env.is_symlink()):
        return False
    try:
        return has_a_mind(configured_dirs(root))
    except OSError:
        return False


def prepare(root: Path, *, soul_src: Path | None = None) -> list[str]:
    """Make `root` a working installation. Answers what it created.

    A house that is already prepared is not touched at all — no lock file, no
    permission repair — because this runs before every command of a packaged
    program, `yurios doctor` included, and §11.8 forbids a diagnostic changing
    permissions. Startup still repairs them (the supervisor and the server do).
    """
    if prepared(root):
        return []
    created: list[str] = []
    try:
        root.mkdir(parents=True, mode=paths.PRIVATE_DIR_MODE)
        created.append(str(root))
    except FileExistsError:
        pass
    # Her Vault and .env are hers alone, as under install.sh's umask (SPEC §11.8).
    previous = os.umask(0o077)
    try:
        with locked(root / LOCK_NAME):
            env_existed = (root / ".env").exists() or (root / ".env").is_symlink()
            private_state.install(root)      # .env from the template, then tighten
            if not env_existed:
                created.append(".env")
            dirs = configured_dirs(root)
            from yurios.seed import seed, sweep

            if dirs is not None:
                sweep(dirs[1])
            if dirs is not None and not has_a_mind(dirs):
                seed(soul_src or paths.PROGRAM_DIR / "soul-src", dirs[1])
                created.append("vault")
                private_state.tighten(root)
    finally:
        os.umask(previous)
    if created:
        log.info("prepared %s: %s", root, ", ".join(created))
    return created


def environment(root: Path) -> None:
    """What a packaged program sets for itself and every process it starts.

    `HF_HOME`: the embedder's and the voice's downloaded weights belong to her
    data folder (SPEC §45.1), not to a cache an uninstall or a cleaner sweeps,
    and not to `~/.cache` where a checkout keeps them. Set only when unset, so
    a person's own choice stands.

    The build file's `path` and `env` (SPEC §45.9): the tools a package carries
    beside the program (git, Node), put first on `PATH`, and the variables they
    need, for a package with no launcher script to set them in — Windows runs
    `python.exe` straight from a shortcut. Each `path` entry is relative to the
    program folder; one that isn't there is skipped. `env` is set only when
    unset, like `HF_HOME`."""
    os.environ.setdefault("HF_HOME", str(root / "models" / "huggingface"))
    build = paths.build_info() or {}
    extra = build.get("path")
    if isinstance(extra, list):
        current = os.environ.get("PATH", "").split(os.pathsep)
        known = {os.path.normcase(entry) for entry in current}
        tools = [str((paths.PROGRAM_DIR / item).resolve()) for item in extra
                 if isinstance(item, str) and item]
        tools = [entry for entry in tools
                 if Path(entry).is_dir() and os.path.normcase(entry) not in known]
        if tools:
            os.environ["PATH"] = os.pathsep.join([*tools, *current])
    variables = build.get("env")
    if isinstance(variables, dict):
        for key, value in variables.items():
            if isinstance(key, str) and isinstance(value, str):
                os.environ.setdefault(key, value)
