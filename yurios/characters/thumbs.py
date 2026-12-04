"""Small copies of her selfies, for pickers that show many at once (SPEC §28.1).

A selfie is a full-resolution PNG — two or three megabytes each — and the
studio's Face page shows a page of them at a time. The page asks for these
instead: a WebP a few kilobytes big, made on first ask and kept beside her
folder's other derived files (`<root>/cache/thumbs/`), remade whenever the
selfie it came from is newer. Nothing here is hers in any sense that matters —
deleting the folder only costs the next page a moment.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PIL.Image import Image as PILImage

#: The box a thumbnail fits inside — a portrait-shaped tile, at twice the
#: size the picker draws it, so it stays sharp on a high-density screen.
BOX = (240, 360)
QUALITY = 80
#: How far a pixel may stray from the border colour and still be border.
TRIM_TOLERANCE = 16


def thumbnail(source: Path, cache_dir: Path, *, trim: bool = False) -> Path:
    """The cached thumbnail of `source`, made (or remade) if it is missing or stale.

    `trim` cuts a flat letterbox off first (`trim_border`): a card exported
    padded to 512 × 768 is a square picture between two bars, and shrunk to a
    picker's tile it shows mostly the bars. A trimmed thumbnail is cached under
    its own name, so one made before the trim is never served in its place.

    Blocking — Pillow decode and encode — so call it off the event loop. Raises
    OSError for a source Pillow cannot read.
    """
    target = cache_dir / f"{source.stem}{'.trim' if trim else ''}.webp"
    try:
        if target.stat().st_mtime_ns >= source.stat().st_mtime_ns:
            return target
    except FileNotFoundError:
        pass
    from PIL import Image                      # lazy: the host imports this module

    cache_dir.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as opened:
        picture = trim_border(opened) if trim else opened
        picture.thumbnail(BOX, Image.Resampling.LANCZOS)
        small = picture if picture.mode in ("RGB", "RGBA") else picture.convert("RGBA")
        fd, tmp_name = tempfile.mkstemp(prefix=".thumb-", suffix=".webp", dir=cache_dir)
        os.close(fd)
        try:
            small.save(tmp_name, "WEBP", quality=QUALITY, method=4)
            os.replace(tmp_name, target)
        finally:
            Path(tmp_name).unlink(missing_ok=True)
    return target


def trim_border(image: PILImage) -> PILImage:
    """`image` without a flat border, or `image` itself when it has none.

    Only a border all four corners agree on is cut — letterbox and pillarbox
    padding is one colour, where a photograph's corners almost never match —
    and a picture that is one colour throughout is left whole.
    """
    from PIL import Image, ImageChops

    rgb = image.convert("RGB")
    w, h = rgb.size
    corners: list[tuple[int, ...]] = []
    for point in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        pixel = rgb.getpixel(point)
        if not isinstance(pixel, tuple):
            return image
        corners.append(tuple(int(v) for v in pixel))
    first = corners[0]
    if any(max(abs(a - b) for a, b in zip(c, first)) > TRIM_TOLERANCE for c in corners):
        return image
    diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, first)).convert("L")
    box = diff.point(lambda v: 255 if v > TRIM_TOLERANCE else 0).getbbox()
    if box is None or box == (0, 0, w, h):
        return image
    return image.crop(box)
