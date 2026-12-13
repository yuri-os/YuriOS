#!/usr/bin/env python3
"""fetch_live2d.py — populate web/live2d/vendor/ with the Live2D runtime and rigs (SPEC §6.6).

A room fetches the runtime and the default Hiyori rig by itself the first time
it opens on a house without them; this CLI is for the rest — the alternative
sample rigs, a Hiyori zip you already have, or a house that should never reach
the network at room time. The work lives in yurios/world/live2d_vendor.py, so
the host and this script share one implementation.

Usage:
    python scripts/fetch_live2d.py                 # runtime + every rig, Hiyori from Live2D's CDN
    python scripts/fetch_live2d.py --model-zip path/to/hiyori_free_zh.zip
    python scripts/fetch_live2d.py --skip-samples --skip-cdn-samples   # what a room fetches
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from yurios.world.live2d_vendor import main  # noqa: E402

if __name__ == "__main__":
    main()
