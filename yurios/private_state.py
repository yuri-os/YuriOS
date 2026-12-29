"""Owner-only installation state and the advisory permission check (SPEC §11.8).

Restrict the enclosing directories, then a small set of sensitive files that
older versions created directly. Never walk a Vault, workspace or model tree.
Only names in the installation layout are eligible for repair. Configured
external directories are the operator's to administer.
"""
from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from yurios import paths
from yurios.app.vaultgit import atomic_write
from yurios.security import generate_owner_token

# None is a regular file. An empty directory protects its whole subtree
# without changing the contents. Only the characters directory has dynamic IDs.
_Layout = dict[str, "_Layout | None"]
_CHARACTER: _Layout = {
    "vault": {"state": {"conversation.jsonl": None}},
    "corpus": {"turns.jsonl": None},
    "traces": {"activity.jsonl": None, "signals.jsonl": None,
               "context.jsonl": None, "prompts.jsonl": None},
    "tool-logs": {"calls.jsonl": None},
    "selfies": {},
    "uploads": {},
}
_HOUSE: _Layout = {
    ".env": None,
    ".yurios": {"yurios.log": None, "last-exit.json": None, "yurios.pid": None},
    "data": {"activity.json": None, "activity.initialized": None,
             "characters.json": None, "connections.json": None, "characters": {"*": _CHARACTER}},
    **_CHARACTER,
}


def write_settings(path: Path, text: str) -> None:
    """Replace via a private temporary file, even under a permissive umask."""
    if path.is_symlink():
        raise ValueError("Cannot replace a linked .env. Edit its target directly.")
    atomic_write(path, text)


def create_settings(path: Path, text: str) -> bool:
    """Write a new `.env` only if none exists; False when one already did.

    Never replaces: the file is finished under a private temporary name and then
    hard-linked into place, which fails if another process got there first.
    Checking first and replacing after would let a second first run overwrite the
    owner token a first one had already written and started serving.
    """
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env.", suffix=".new")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            return False
        except OSError:
            # No hard links on this filesystem (FAT, some network shares). Rename
            # the finished file into place instead: a write that fails leaves no
            # .env at all, never an empty one a retry would keep — and an empty
            # one is a house with no owner token. Rename can replace, so look
            # again first; a first run holds `firstrun.LOCK_NAME` across this,
            # so the only other writer it could miss is one that holds no lock.
            if path.exists() or path.is_symlink():
                return False
            os.replace(tmp, path)
        return True
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def install(root: Path, *, template: Path | None = None) -> None:
    """Create a fresh native .env, or retain the existing authentication choice.

    The template is the running program's own `.env.example` (SPEC §45.3), never
    one found in the installation: a leftover copy there (an old checkout moved
    into the data folder) would hand a new install stale settings, or a token
    someone wrote into it, in place of the shipped defaults and a fresh one. In
    a checkout the two are the same file.
    """
    path = root / ".env"
    if not path.exists() and not path.is_symlink():
        example = template or paths.PROGRAM_DIR / ".env.example"
        text = example.read_text(encoding="utf-8")  # normalise Windows newlines
        values = {k.upper(): v for k, v in dotenv_values(example).items()}
        if not (os.environ.get("OWNER_TOKEN") or values.get("OWNER_TOKEN")):
            token = generate_owner_token()
            if "OWNER_TOKEN=" in text.splitlines():
                text = "\n".join("OWNER_TOKEN=" + token if line == "OWNER_TOKEN=" else line
                                 for line in text.splitlines()) + "\n"
            else:
                text = text.rstrip("\n") + "\nOWNER_TOKEN=" + token + "\n"
        create_settings(path, text)
    tighten(root)


def _state_issues(root: Path, *, repair: bool) -> set[str]:
    """Open each component relative to its parent. Never chmod through a link."""
    issues: set[str] = set()
    if os.name != "posix":
        return {"POSIX permissions unavailable"}

    def visit(parent: int, name: str, label: str, children: _Layout | None) -> None:
        directory = children is not None
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        if directory:
            flags |= os.O_DIRECTORY
        try:
            fd = os.open(name, flags, dir_fd=parent)
        except FileNotFoundError:
            return
        except OSError:
            issues.add(label)
            return
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or (not directory and (
                    not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)):
                issues.add(label)
                return
            allowed = 0o700 if directory else 0o600
            if stat.S_IMODE(info.st_mode) & ~allowed:
                if repair:
                    os.fchmod(fd, info.st_mode & allowed)
                if stat.S_IMODE(os.fstat(fd).st_mode) & ~allowed:
                    issues.add(label)
            for child, layout in (children or {}).items():
                if child == "*":
                    with os.scandir(fd) as entries:
                        for entry in entries:
                            if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."):
                                visit(fd, entry.name, f"{label}/<id>", layout)
                else:
                    visit(fd, child, f"{label}/{child}", layout)
        except OSError:
            issues.add(label)
        finally:
            os.close(fd)

    try:
        base = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return {"installation directory"}
    try:
        for name, layout in _HOUSE.items():
            visit(base, name, name, layout)
    finally:
        os.close(base)
    return issues


def tighten(root: Path) -> None:
    """Best effort on shared filesystems. Doctor reports remaining exposure."""
    _state_issues(root, repair=True)


def _probe(root: Path) -> bool:
    """Test a disposable file, never change real permissions in doctor."""
    with tempfile.NamedTemporaryFile(dir=root) as probe:
        os.fchmod(probe.fileno(), 0o600)
        return stat.S_IMODE(os.fstat(probe.fileno()).st_mode) == 0o600


def permission_lines(root: Path, cfg: Any) -> list[str]:
    lines = ["\nLocal access"]
    try:
        if os.name != "posix" or not _probe(root):
            lines.append("  [WARN] Filesystem does not enforce private file permissions. "
                         "Other local accounts may access YuriOS data. Use private storage on shared computers.")
    except OSError:
        lines.append("  [WARN] Cannot verify private file permissions in the installation directory.")
    for name in (".", "yurios", ".venv", "web", "engine", "scripts"):
        try:
            info = (root / name).stat()
        except FileNotFoundError:
            continue
        except OSError:
            lines.append(f"  [WARN] Cannot check application directory {name}.")
            continue
        if info.st_mode & 0o022:
            lines.append(f"  [WARN] Application directory {name} is group or world writable. "
                         "Restrict write access to trusted accounts.")
    issues = _state_issues(root, repair=False)
    if issues:
        lines.append("  [WARN] Private access could not be verified for " + ", ".join(sorted(issues))
                     + ". Check ownership, links and permissions.")
    for key, default in (("data_dir", "data"), ("vault_dir", "vault"), ("trace_dir", "traces"),
                         ("tool_log_dir", "tool-logs"), ("corpus_dir", "corpus"), ("selfie_dir", "selfies")):
        path = root / Path(getattr(cfg, key, default)).expanduser()
        if path != root / default:
            try:
                info = path.stat()
            except FileNotFoundError:
                continue
            except OSError:
                lines.append(f"  [WARN] Cannot check {key.upper()}.")
                continue
            if info.st_mode & 0o077 or os.name != "posix" or info.st_uid != os.geteuid():
                lines.append(f"  [WARN] Check access to custom {key.upper()}. "
                             "YuriOS leaves its permissions unchanged.")
    if not cfg.owner_token:
        lines.append("  [WARN] No owner token. Other local accounts can access a loopback server. "
                     "Run yurios pair in a private terminal to enable authentication.")
    if len(lines) == 1:
        lines.append("  Owner token configured and local permission checks passed.")
    return lines


if __name__ == "__main__":
    os.umask(0o077)
    install(Path.cwd())
