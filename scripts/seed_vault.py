#!/usr/bin/env python3
"""seed_vault.py — create the Vault from the sibling SOUL (SPEC §2.1, §28.1).

Seed ONCE: persona files + soul.yaml → vault/soul/. The two `runtime_only`
files route to their runtime homes, not soul-prose:

  * USER.md    → vault/soul/USER.md            (the partner model)
  * MEMORY.md  → the memory tier:
        "## What I know that matters"            → memory/semantic/facts.md
        "## Things {{user}} asked me to forget"  → memory/semantic/forgotten.md

Both start empty in a fresh Vault — a card handed to someone else begins the
relationship at zero (→ D-014). Then `git init` the Vault: from here on, every
durable change to her mind is a commit (§6.5).

Usage:  python scripts/seed_vault.py  [--soul ../yuri-soul]  [--vault ./vault]

The work is `yurios.seed.seed`.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from yurios.seed import SeedError, seed  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--soul", default="./soul-src")   # SOUL (Build #2 is standalone)
    ap.add_argument("--vault", default="./vault")
    args = ap.parse_args()
    soul, vault = Path(args.soul), Path(args.vault)
    try:
        seed(soul, vault)
    except SeedError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"seeded {vault} from {soul}")
    print(f"  git -C {vault} log --oneline   ← the diary of how she grows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
