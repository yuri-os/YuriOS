"""`yurios update`: check, install, roll back (SPEC §45.8; the machinery is yurios/update.py).

    yurios update                 what's offered (the same as `update check`)
    yurios update install [--yes] download, check and install it
    yurios update status          how the last update went
    yurios update rollback [--restore-data] [--yes]
    yurios update snapshots       the copies of her data taken before each update

Only a packaged program updates itself; a checkout is updated with git.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from yurios import datalayout, launcher, paths, update


def register(sub) -> None:
    parser = sub.add_parser("update", help="check for, install or roll back an update")
    actions = parser.add_subparsers(dest="update_action")
    actions.add_parser("check", help="say whether a newer version is out")
    install = actions.add_parser("install", help="download and install the newer version")
    install.add_argument("--yes", action="store_true", help="don't ask first")
    actions.add_parser("status", help="how the last update went")
    back = actions.add_parser("rollback", help="go back to the version before the last update")
    back.add_argument("--restore-data", action="store_true",
                      help="also restore her data from before the update")
    back.add_argument("--yes", action="store_true", help="don't ask first")
    actions.add_parser("snapshots", help="list the copies of her data taken before updates")
    apply = actions.add_parser("apply", help=argparse.SUPPRESS)
    apply.add_argument("--staged", required=True, type=Path)
    apply.add_argument("--version", required=True)
    parser.set_defaults(func=command_update)


def _root() -> Path:
    return paths.install_root()


def _human(size: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _confirm(question: str, args, command: str) -> bool | None:
    """True to go on, False when declined, None when it can't ask."""
    if getattr(args, "yes", False):
        return True
    if not sys.stdin.isatty():
        print(f"Refusing to {command} unattended; rerun with "
              f"`{launcher.cli_name()} update {command} --yes`.", file=sys.stderr)
        return None
    return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}


def _not_packaged() -> int:
    print("This YuriOS runs from a source checkout, which updates with git: "
          "`git pull`, then `./install.sh`.")
    return 0


def command_update(args) -> int:
    action = getattr(args, "update_action", None) or "check"
    if action == "status":
        return _status()
    if action == "snapshots":
        return _snapshots()
    if not paths.packaged():
        return _not_packaged()
    if action == "check":
        return _check()
    if action == "install":
        return _install(args)
    if action == "apply":
        return _apply(args.staged, args.version)
    if action == "rollback":
        return _rollback(args)
    return 2


def _fetch() -> update.Offer | None:
    try:
        return update.offer(update.fetch())
    except update.UpdateError as exc:
        print(f"Couldn't check for updates: {exc}", file=sys.stderr)
        return None


_ROLLBACK_KEYS = ("from_layout", "snapshot", "old", "kept", "kind")


def _kept_rollback(root: Path) -> dict:
    """Preserve rollback metadata from the last update across pre-swap state writes."""
    prev = update.read_state(root) or {}
    return {k: prev[k] for k in _ROLLBACK_KEYS if k in prev}


def _say_failed(root: Path, why: str, **known) -> None:
    """A failed install, where the switchboard reads it (state.json)."""
    update.write_state(root, {**_kept_rollback(root), **known,
                              "phase": "failed", "error": why, "pid": os.getpid()})


def _describe(found: update.Offer) -> None:
    release = found.release
    if found.verdict == "current":
        print(f"YuriOS {found.current} is the latest version.")
    elif found.verdict == "older":
        print(f"YuriOS {found.current} is newer than the latest release ({release.version}).")
    elif found.verdict == "no-artifact":
        print(f"YuriOS {release.version} is out, but not yet for this kind of install "
              f"({update.target()}).")
    else:
        assert found.artifact is not None
        print(f"YuriOS {release.version} is out (you have {found.current}); "
              f"{_human(found.artifact.size)} to download.")
        if release.notes:
            print("\nWhat's new:\n")
            print(release.notes)
            print()


def _check() -> int:
    found = _fetch()
    if found is None:
        return 1
    _describe(found)
    if found.verdict == "newer":
        print(f"Install it with `{launcher.cli_name()} update install`.")
    return 0


def _install(args) -> int:
    root = _root()
    # Held from the first state written to the last, so a second install (a
    # double press, the CLI beside the panel) neither overwrites this one's
    # state nor downloads into the same file. Notify only after releasing the
    # lock so a desktop dialog never blocks subsequent update/rollback actions.
    outcome: tuple[str, str] | None = None
    with update.update_lock(root) as mine:
        if not mine:
            print("Another update is already running.", file=sys.stderr)
            return 1
        rc, outcome = _install_locked(args, root)
    if outcome is not None:
        launcher.notify(*outcome)
    return rc


def _install_locked(args, root: Path) -> tuple[int, tuple[str, str] | None]:
    kept = _kept_rollback(root)
    update.write_state(root, {**kept, "phase": "checking", "pid": os.getpid()})
    found = _fetch()
    if found is None:
        _say_failed(root, "Couldn't check for updates; see the log.")
        return 1, None
    _describe(found)
    known = {"to_version": found.release.version, "from_version": found.current}
    if found.verdict != "newer" or found.artifact is None:
        update.write_state(root, {**kept, **known, "phase": "done",
                                  "note": "Nothing newer to install."})
        return 0, None
    program = update.running_program()
    if program is None:
        why = ("This program can't replace itself here: it isn't running from its AppImage "
               "file, the macOS app or the Windows installer's folder.")
        print(why, file=sys.stderr)
        _say_failed(root, why, **known)
        return 1, None
    need = update.room_needed(root, found.artifact, unpacked=program.is_dir())
    if update.free_bytes(root) < need:
        what = ("the download, the new version and a copy of her data" if program.is_dir()
                else "the download and a copy of her data")
        why = (f"Not enough free disk space: the update needs about {_human(need)} for "
               f"{what}, and {_human(update.free_bytes(root))} is free.")
        print(why, file=sys.stderr)
        _say_failed(root, why, **known)
        return 1, None
    ok = _confirm(f"Install YuriOS {found.release.version}? Her house stops while it "
                  f"installs, and a copy of her data is kept first.", args, "install")
    if not ok:
        update.write_state(root, {**kept, **known, "phase": "failed", "error": "Cancelled."})
        if ok is False:
            print("Update cancelled.")
        return (0 if ok is False else 2), None

    # A terminal redraws one line; a log (the switchboard's update.log) gets a
    # line per tenth, not a carriage-return smear of every chunk.
    live = sys.stdout.isatty()
    said = [-1]

    def progress(done: int, total: int) -> None:
        pct = 100 * done // max(total, 1)
        line = f"  downloading {_human(done)} of {_human(total)} ({pct}%)"
        if live:
            print(f"\r{line}", end="", flush=True)
        elif pct // 10 > said[0]:
            said[0] = pct // 10
            print(line, flush=True)
        update.write_state(root, {**kept, **known, "phase": "downloading", "done": done,
                                  "total": total, "pid": os.getpid()})

    try:
        staged = update.download(found.artifact, update.updates_dir(root) / "downloads",
                                 progress=progress)
    except update.UpdateError as exc:
        print(f"\n{exc}", file=sys.stderr)
        _say_failed(root, str(exc), **known)
        return 1, None
    print(("\n" if live else "") + "  the download matches the release's checksum")
    return _apply_locked(root, staged, found.release.version)


def _apply(staged: Path, version: str) -> int:
    root = _root()
    outcome: tuple[str, str] | None = None
    with update.update_lock(root) as mine:
        if not mine:
            print("Another update is already running.", file=sys.stderr)
            return 1
        rc, outcome = _apply_locked(root, staged, version)
    if outcome is not None:
        launcher.notify(*outcome)
    return rc


def _apply_locked(root: Path, staged: Path, version: str) -> tuple[int, tuple[str, str] | None]:
    program = update.running_program()
    if program is None:
        print("Not running from an AppImage, the macOS app or the Windows installer's "
              "folder.", file=sys.stderr)
        return 1, None
    kind = (update.BundleApply if program.suffix == ".app"
            else update.FolderApply if program.is_dir() else update.Apply)
    job = kind(root=root, old=program, staged=staged, version=version,
               from_version=paths.program_version(),
               from_layout=datalayout.read(root)["layout"],
               log=lambda phase: print(f"  {_PHASES.get(phase, phase)}"))
    state = job.go()
    outcome = _outcome(state)
    print(_sentence(*outcome))
    return (0 if state.get("phase") == "done" else 1), outcome


_PHASES = {"trying": "trying the new version", "stopping": "stopping her house",
           "snapshot": "copying her data", "swapping": "putting the new version in place",
           "starting": "starting the new version", "done": "done",
           "rolling-back": "going back to the previous version",
           "rolled-back": "went back to the previous version", "failed": "nothing changed"}


def _outcome(state: dict) -> tuple[str, str]:
    """A notification's title and body for how an update ended."""
    phase = state.get("phase")
    if phase == "done":
        return (f"YuriOS updated to {state.get('to_version')}", str(state.get("note") or ""))
    if phase == "rolled-back":
        if state.get("rolled_back_to_version"):
            return (f"Back on YuriOS {state['rolled_back_to_version']}", "")
        why = str(state.get("error") or "The update didn't work, so it was undone.")
        return ("YuriOS wasn't updated",
                f"{why.rstrip('.')}. YuriOS {state.get('from_version')} is back.")
    return ("YuriOS wasn't updated", str(state.get("error") or ""))


def _sentence(title: str, detail: str) -> str:
    return f"{title}. {detail}" if detail else f"{title}."


def _status() -> int:
    state = update.read_state(_root())
    if not state:
        print("No update has run on this installation.")
        return 0
    title, detail = _outcome(state)
    if state.get("phase") not in update.FINISHED:
        title = f"An update to {state.get('to_version')} is in progress " \
                f"({_PHASES.get(state.get('phase', ''), state.get('phase'))})"
        detail = ""
    print(_sentence(title, detail))
    if state.get("snapshot"):
        print(f"Her data before it: {state['snapshot']}")
    if state.get("set_aside"):
        print(f"Data that was replaced, set aside: {state['set_aside']}")
    return 0


def _snapshots() -> int:
    folder = update.updates_dir(_root()) / "snapshots"
    found = sorted(folder.glob("*.tar")) if folder.is_dir() else []
    if not found:
        print("No copies of her data have been taken; one is taken before each update.")
        return 0
    for path in found:
        print(f"{path}  ({_human(path.stat().st_size)})")
    print("They are never deleted automatically; delete one yourself when you no longer "
          "need to go back to it.")
    return 0


def _rollback(args) -> int:
    root = _root()
    program = update.running_program()
    if program is None:
        print("Not running from an AppImage, the macOS app or the Windows installer's "
              "folder.", file=sys.stderr)
        return 1
    what = ("go back to the previous version and restore her data from before the update "
            "(what she did since is set aside)" if args.restore_data
            else "go back to the previous version")
    ok = _confirm(f"Stop YuriOS and {what}?", args, "rollback")
    if not ok:
        return 0 if ok is False else 2
    with update.update_lock(root) as mine:
        if not mine:
            print("An update is running; wait for it to finish.", file=sys.stderr)
            return 1
        prev = update.read_state(root) or {}
        update.write_state(root, {**prev, "phase": "rolling-back", "error": "",
                                  "pid": os.getpid()})
        try:
            result = update.rollback(root, program, restore_data=args.restore_data,
                                     log=print)
        except (update.UpdateError, OSError) as exc:
            _say_failed(root, str(exc))
            print(exc, file=sys.stderr)
            return 1
    print(f"Back on YuriOS {update.version_of(result['to']) or result['to']}; its program "
          f"is {result['program']}.")
    if result.get("set_aside"):
        print(f"The data it replaced is in {result['set_aside']}.")
    return 0
