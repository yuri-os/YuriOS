"""The installation's data layout, and the ordered steps that move it forward (SPEC §45.8).

An installation records which layout its data is in: `.yurios/data-layout.json`,
`{"layout": n, ...}`. Layout 1 is 0.2.0's, so an installation with no record is
in layout 1. A program knows the newest layout it reads and writes (`LAYOUT`),
and the steps that take each layout to the next (`STEPS`, step *n* takes layout
*n - 1* to *n*). The server runs the pending ones before it builds the house:

- in order, one at a time, and each **idempotent**: a step that was cut off
  (power, a kill) is run again from the start the next time, which is safe;
- recorded before it runs (`in_progress`) and after (`layout`, `applied`), with an
  atomic write each time, so the record never claims a step that didn't finish;
- never on data newer than this program: a program that finds a layout it
  doesn't know refuses to start (`TooNew`) and says how to get back, rather than
  reading data it can't understand and writing over it.

The updater takes a snapshot before a new program first starts (yurios/update.py),
so a step that turns out wrong can be undone by restoring it.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

#: The newest layout this program reads and writes.
LAYOUT = 1
#: Where an installation records its layout, under the installation.
RECORD = Path(".yurios") / "data-layout.json"
#: What a server exits with when it refuses newer data: EX_CONFIG. The
#: supervisor doesn't restart a refusal (yurios/daemon.py).
REFUSE_EXIT = 78


@dataclass(frozen=True)
class Step:
    number: int                              # takes layout number - 1 to number
    name: str                                # a line a person can read
    run: Callable[[Path], None]              # the installation; idempotent


#: Every step, oldest first. Layout 1 needs none: it is where every 0.2
#: installation already is. Add a step with the release that needs it, and
#: raise LAYOUT with it.
STEPS: tuple[Step, ...] = ()


class TooNew(RuntimeError):
    """The data is in a layout this program doesn't know."""

    def __init__(self, found: int, known: int, written_by: str):
        self.found, self.known, self.written_by = found, known, written_by
        by = f" by YuriOS {written_by}" if written_by else ""
        super().__init__(
            f"This installation's data was upgraded{by} (data layout {found}), and this "
            f"program reads layouts up to {known}. Run that version of YuriOS, or roll back "
            f"with `yurios update rollback --restore-data`, which puts back the copy of your "
            f"data taken before that update.")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read(root: Path) -> dict[str, Any]:
    """The record, or layout 1's when there is none. A record that can't be read
    is not silently layout 1: it raises, and the server says so."""
    path = root / RECORD
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"layout": 1, "applied": []}
    if not isinstance(value, dict) or not isinstance(value.get("layout"), int):
        raise ValueError(f"{path} is not a data-layout record")
    value.setdefault("applied", [])
    return value


def _write(root: Path, record: dict[str, Any]) -> None:
    path = root / RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".data-layout.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def check_steps(steps: Sequence[Step], layout: int) -> None:
    """Steps 2..layout, each once, in order — what makes "the next one" mean something."""
    numbers = [step.number for step in steps]
    if numbers != list(range(2, layout + 1)):
        raise AssertionError(f"data-layout steps {numbers} do not lead from 1 to {layout}")


def pending(root: Path, *, steps: Sequence[Step] = STEPS, layout: int = LAYOUT) -> list[Step]:
    """The steps this installation still needs. Raises TooNew for newer data."""
    record = read(root)
    found = record["layout"]
    if found > layout:
        raise TooNew(found, layout, str(record.get("written_by") or ""))
    return [step for step in steps if step.number > found]


def upgrade(root: Path, *, steps: Sequence[Step] = STEPS, layout: int = LAYOUT,
            version: str = "", log: Callable[[str], None] = lambda line: None) -> list[str]:
    """Run every pending step, in order. Returns their names (none, usually)."""
    check_steps(steps, layout)
    done = []
    for step in pending(root, steps=steps, layout=layout):
        record = read(root)
        if record.get("in_progress") == step.number:
            log(f"data layout {step.number}: resuming '{step.name}', which was cut off")
        record["in_progress"] = step.number
        _write(root, record)
        log(f"data layout {step.number}: {step.name}")
        step.run(root)
        record = read(root)
        record.pop("in_progress", None)
        record["layout"] = step.number
        record["written_by"] = version
        record["applied"].append({"layout": step.number, "name": step.name, "at": _now(),
                                  "by": version})
        _write(root, record)
        done.append(step.name)
    return done


def ensure_or_exit(root: Path, *, log: logging.Logger) -> list[str]:
    """What a server calls before it builds the house (SPEC §45.8): bring the
    data to this program's layout, or refuse newer data. A refusal exits with
    REFUSE_EXIT, which the supervisor records and does not restart, since
    starting again would refuse again."""
    from yurios import paths

    try:
        return upgrade(root, version=paths.program_version(), log=log.info)
    except (TooNew, ValueError) as exc:
        log.error("%s", exc)
        print(exc, file=sys.stderr)
        raise SystemExit(REFUSE_EXIT) from exc
