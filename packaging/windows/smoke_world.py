"""A World starts from the packaged engine (SPEC §40.4, §45.9).

Run by build.py with the program's own interpreter and `YURIOS_ROOT` in a
scratch folder. It makes the program's links the way an installed house does,
then runs the real supervisor and the real Node world-host.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

from yurios import firstrun, winsetup
from yurios.sim.registry import WorldRegistry
from yurios.sim.supervisor import WorldSupervisor
from yurios.world.host.app import ENGINE_DIR

TIMEOUT_S = 120.0


async def main() -> int:
    root = Path(os.environ["YURIOS_ROOT"])
    root.mkdir(parents=True, exist_ok=True)
    firstrun.environment(root)                      # puts the packaged Node on PATH
    print("links made:", winsetup.link_program())
    worlds = WorldSupervisor(WorldRegistry(root / "data"), engine_dir=ENGINE_DIR)
    record = worlds.create_world_from_preset(name="Smoke test", preset="cottage")
    worlds.start_world(record.id)
    deadline = time.monotonic() + TIMEOUT_S
    status = worlds.status(record.id)
    while status.state != "RUNNING" and not status.error and time.monotonic() < deadline:
        await asyncio.sleep(0.25)
        status = worlds.status(record.id)
    await worlds.stop_world(record.id)
    if status.state != "RUNNING":
        print(f"no World started: {status.state} {status.error or ''}", file=sys.stderr)
        return 1
    print("a World started")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
