"""`python -m yurios.world` — boot the world companion (SPEC §2).

Default: serve on HOST/PORT from .env (§11); open the sanctuary in a browser.
`--window`: set the room aside and float her on the desktop instead — a
            frameless, transparent native window (world/window.py, SPEC §6.5;
            needs the [desktop] extra).
`--body`:   which body the window floats (SPEC §6.6): `vrm` (the 3D stage) or
            `live2d` (the Build #2 client). Default: DESKTOP_BODY
            from .env.
`--attach ID`: the window alone, for one character on the house that is
            already running — what the switchboard's and the tray's Desktop
            buttons spawn (world/desktop_windows.py, SPEC §6.5).
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from yurios import datalayout, paths, private_state, proc, winsetup

from .config import Config
from .logsetup import configure as configure_logging
from .main import build_server


log = logging.getLogger("world")


def _warn_missing(cfg) -> None:
    """One consolidated line naming the seams .env selects but hasn't installed,
    with the command that fixes all of them. The per-seam warnings still fire from
    desktop.main._graceful as each backend fails to build, but those land minutes
    into a cold voice warmup — this arrives before anything else does."""
    from yurios.doctor import collect, venv_gap
    missing = [c for c in collect(cfg) if not c.ok and not c.advisory]
    if not missing:
        return
    seams = ", ".join(c.seam for c in missing)
    knobs = ", ".join(f"{c.knob}={c.want}" for c in missing)
    # The commonest cause of a "missing" seam on a machine that installed one is
    # a different interpreter, not a missing package — name the venv instead of
    # sending them to pip a second time (yurios.doctor.venv_gap).
    gap = venv_gap(missing)
    if gap:
        log.warning("%s not importable here (%s) — those seams fall back to the "
                    "fakes. %s", seams, knobs, gap)
        return
    extras = sorted({c.extra for c in missing if c.extra})
    log.warning("%s not installed (%s) — those seams fall back to the fakes. "
                "Fix: pip install -e \".[%s]\"  ·  details: yurios doctor",
                seams, knobs, ",".join(extras))


def _leave(code: int) -> None:
    """End the server with `code`, her model unloaded first (SPEC §11.3).

    Where it will not unload in time, the process ends without the C libraries'
    own exit handlers: one of them aborts over a loaded model, and an asked-for
    restart then reads as a crash. Everything that saves has already run."""
    gguf = sys.modules.get("yurios.app.providers.gguf")
    if gguf is not None and not gguf.release():
        log.warning("her model was still busy at exit; leaving without unloading it")
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    if code:
        raise SystemExit(code)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m yurios.world")
    ap.add_argument("--window", action="store_true",
                    help="float her on the desktop in a native transparent window (§6.5)")
    ap.add_argument("--body", choices=("vrm", "live2d"), default=None,
                    help="which body --window or --attach floats (§6.6; default: DESKTOP_BODY)")
    ap.add_argument("--attach", metavar="CHARACTER", default=None,
                    help="float one character from the running house; starts no server (§6.5)")
    ap.add_argument("--title", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--icon", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--check", action="store_true",
                    help="print the dependency check (yurios.doctor) and exit")
    args = ap.parse_args(argv)
    # On Windows a stop (`yurios stop`, the supervisor, an update) arrives as a
    # named event rather than SIGTERM; this turns it into one (proc.py).
    proc.listen_for_stop()
    # On Windows, the Start menu entry's app id: her tray's notifications and
    # windows then carry YuriOS's name and icon rather than Python's (§45.9).
    winsetup.set_app_id()

    # Stand in the installation before .env is read, by the same rule as the CLI
    # (SPEC §45.2). The package's privacy defaults were already read from there
    # at import, so a server that kept the launch folder would take its config
    # from one installation and those from another. A second house is
    # `YURIOS_ROOT`, not a different working directory.
    root = paths.install_root()
    if paths.packaged():
        # A desktop launcher may start the server straight from the read-only
        # program: prepare her data folder first.
        from yurios.firstrun import environment, prepare
        environment(root)        # first: seeding runs the package's git (§45.9)
        prepare(root)
    os.chdir(root)
    configure_logging()       # redacted, and no per-request URLs (logsetup.py)
    cfg = Config()
    if args.check:
        from yurios.doctor import collect, report
        raise SystemExit(1 if report(collect(cfg), cfg=cfg) else 0)
    # The heavy backends are opt-in extras and the seams degrade to fakes rather
    # than refusing to boot (§3), so say up front which ones .env selected but
    # can't have — one line before the log fills with warmup chatter. Cheap:
    # find_spec only, nothing heavy is imported.
    if args.body:
        cfg = cfg.model_copy(update={"desktop_body": args.body})
    if args.attach:
        # Only a frame: the seams are the running house's, so their warnings are too.
        from .window import attach
        attach(cfg, args.attach, title=args.title, icon=args.icon)
        return
    if __name__ == "__main__":
        os.umask(0o077)
        private_state.tighten(Path.cwd())
    _warn_missing(cfg)
    if args.window:
        from .window import run
        run(cfg)
        return
    from yurios.characters import CharacterRegistry
    from yurios.migrate import migrate_legacy_data
    from .host import create_host_app

    result = migrate_legacy_data(cfg, cfg.data_dir)
    log.info("data layout 0.2: %s", result.status)
    datalayout.ensure_or_exit(root, log=log)
    app = create_host_app(cfg, CharacterRegistry(cfg.data_dir))
    # This launch path, and only this one, can end itself to be started again
    # (House settings' Restart, SPEC §11.3): the window path owns a native
    # event loop that an exit code would not get back to the supervisor through.
    app.state.restartable = True
    print(f"\n  YuriOS dashboard → http://{cfg.host}:{cfg.port}\n")
    # uvicorn shuts down gracefully on SIGINT, then re-raises it (its
    # capture_signals contract) — swallow that final KeyboardInterrupt so a
    # single Ctrl+C exits clean, no traceback (§10).
    try:
        build_server(app, cfg).run()
    except KeyboardInterrupt:
        pass
    from yurios.daemon import RESTART_EXIT
    _leave(RESTART_EXIT if getattr(app.state, "restart_requested", False) else 0)


if __name__ == "__main__":
    main()
