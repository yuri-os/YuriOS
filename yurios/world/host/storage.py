"""On-demand file sizes for House settings (SPEC §45.2).

Measure only named parts of the data layout. DATA_DIR may be the installation
itself, and a custom cache can be shared with other programs. Never walk the
checkout, a whole home directory, or the contents of a conversation.
"""
from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterable
from pathlib import Path


def usage(root: Path, data: Path, caches: Iterable[Path], checkpoints: Path) -> dict:
    sizes = dict(models=0, conversations=0, media=0, backups=0)
    seen: set[tuple[int, int]] = set()
    partial = False

    def count(category: str, folder: Path, pattern: str, *, shared: bool = False) -> None:
        """Match relative components one at a time, checking for links *before*
        descending. A final ** means all files in this dedicated subtree. The
        folder itself is where the person put it, so a link to another drive
        there is followed. Links found inside it are not."""
        nonlocal partial
        pending = [(Path(os.path.realpath(folder)), pattern)]
        while pending:
            path, remaining = pending.pop()
            try:
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode) or (
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    continue
                if stat.S_ISREG(info.st_mode) and remaining in ("", "**"):
                    # Hub's cache-wide Xet payloads. Ignore .refs, locks and
                    # unrelated files even when the cache is a custom folder.
                    if shared and (not re.fullmatch("[0-9a-f]{64}", path.name)
                                   or path.parent.name != path.name[:2]):
                        continue
                    key = info.st_dev, info.st_ino
                    if info.st_ino and key in seen:
                        continue
                    seen.add(key)
                    sizes[category] += info.st_size
                elif stat.S_ISDIR(info.st_mode) and remaining:
                    name, _, rest = remaining.partition("/")
                    if "*" in name or "[" in name:
                        pending.extend((child, remaining if name == "**" else rest)
                                       for child in path.iterdir() if child.match(name))
                    else:
                        pending.append((path / name, rest))
            except FileNotFoundError:
                pass                         # optional folder or a file moved mid-scan
            except OSError:
                partial = True

    for shelf in ("characters", "archives"):
        count("conversations", data, f"{shelf}/*/vault/state/conversation.jsonl")
        for kind in ("selfies", "uploads"):
            count("media", data, f"{shelf}/*/{kind}/**")
    count("backups", data, "snapshots/**")
    count("backups", data, ".backups/**")
    count("backups", root, ".yurios/updates/snapshots/**")
    # Hub snapshots normally link to blobs. On systems without link support
    # the snapshot can hold the file itself. Both layouts include partials.
    for cache in caches:
        count("models", cache, "blobs/[0-9a-f][0-9a-f]/*", shared=True)
        count("models", cache, "models--*/blobs/**")
        count("models", cache, "models--*/snapshots/**")
        count("models", cache, "*.gguf")
    for suffix in (".safetensors", ".safetensors.part"):
        count("models", checkpoints, f"*{suffix}")
    return {"bytes": sizes, "partial": partial}


def measure(root: Path, cfg, checkpoints: Path) -> dict:
    """Use the same model folders in Settings and at uninstall."""
    from yurios.app.providers import gguf

    caches = [root / gguf.cache_directory(cfg)]
    hub = gguf.hub_cache()
    if hub.is_relative_to(root):
        caches.append(hub)
    return usage(root, root / cfg.data_dir, caches, checkpoints)


def retained(root: Path) -> str:
    """Uninstall can still proceed when settings or a drive are unavailable."""
    from yurios.world.config import Config

    try:
        cfg = Config(_env_file=str(root / ".env"))  # type: ignore[call-arg]
        shots = (Path(cfg.selfie_checkpoint_dir).expanduser() if cfg.selfie_checkpoint_dir
                 else Path(cfg.selfie_local_model).expanduser().parent if cfg.selfie_local_model
                 else Path("models/checkpoints"))
        report = measure(root, cfg, root / shots)
    except (OSError, ValueError, RuntimeError):
        return "Storage estimate unavailable. Check your data and model folders before deleting anything."

    def size(n: int) -> str:
        for unit, scale in (("GB", 10**9), ("MB", 10**6), ("kB", 1000)):
            if n >= scale:
                return f"{n / scale:.2f} {unit}"
        return f"{n} B"

    sizes = report["bytes"]
    return (f"Estimated model files: {size(sizes['models'])}. Conversation logs, photos, uploads "
            f"and backups: {size(sum(sizes.values()) - sizes['models'])}. "
            "Includes shared and custom locations. Other files are excluded."
            + (" Some folders could not be checked." if report["partial"] else ""))
