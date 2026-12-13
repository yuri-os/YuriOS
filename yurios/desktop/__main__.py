"""`python -m desktop` — serve on HOST/PORT from .env (§11).

Default: run the server; open http://HOST:PORT in a browser yourself.
`--window`: render her as a frameless, transparent desktop pet instead
            (desktop/window.py; needs the [desktop] extra).
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

import uvicorn

from yurios import private_state

from .config import Config
from .main import create_app
from .voice.ws_limits import uvicorn_ws_options

if __name__ == "__main__":
    ap = argparse.ArgumentParser(prog="python -m desktop")
    ap.add_argument("--window", action="store_true",
                    help="float her on the desktop in a native transparent window")
    args = ap.parse_args()

    os.umask(0o077)
    private_state.tighten(Path.cwd())
    cfg = Config()
    if args.window:
        from .window import run
        run(cfg)
    else:
        uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port,
                    **uvicorn_ws_options(cfg))
