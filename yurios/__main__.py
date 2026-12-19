"""`python -m yurios` is the `yurios` command: what a launcher runs when no
console script is on PATH (an AppImage, a login entry for a checkout)."""
from yurios.cli import main

raise SystemExit(main())
