"""`python -m yurios` is the `yurios` command: what a launcher runs when no
console script is on PATH (an AppImage, a login entry for a checkout, the
Windows Start menu and login entries)."""
import os
import sys

# Under pythonw.exe (the Windows Start menu and login entries, SPEC §45.9)
# there is no console and both streams are None: print() skips them, but
# anything that writes to one directly would fail. Give them a place to go.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115

from yurios.cli import main  # noqa: E402

raise SystemExit(main())
