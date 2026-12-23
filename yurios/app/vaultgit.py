"""Vault write + git helpers (SPEC §2.1, B1 §6.5).

Every durable change to the mind reaches a commit — `git -C vault log` reads as
the diary of how she grew, one entry a day rather than one per turn (§2.1).
Vault writes are atomic (write-temp-then-rename) and land immediately, so a
crash leaves whole files, never a half-written one; what waits out the day is
the history entry, not the data (→ ch. 19, crash recovery). `memory/index/` is
gitignored and excluded.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path, PurePath
from typing import Any, Callable

_log = logging.getLogger(__name__)   # `log` is the diary reader below

VAULT_GITIGNORE = """\
# derived, rebuildable — never committed (§4.1); scripts/reindex.py rebuilds it
memory/index/

# scheduler bookkeeping, not memory: a bus cursor and a heartbeat timestamp that
# change on every tick, and the activity ladder's position. Committing these
# turns `git log` into one entry per heartbeat and buries the diary in it.
# Everything else under state/ (sessions, budget, quarantine, dream progress)
# is durable and stays versioned.
state/engine.json
state/activity.json
state/activity.jsonl
state/topics.jsonl
"""


def atomic_write(path: Path, text: str) -> None:
    """Write-temp-then-rename in the same directory (rename is atomic on POSIX)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


_file_locks: dict[Path, threading.RLock] = {}
_file_locks_guard = threading.Lock()


def file_lock(path: Path) -> threading.RLock:
    """The lock every read-modify-write of `path` holds (SPEC §15.4).

    A write fsyncs, so writers run on worker threads, and a read and the write
    after it are no longer back to back: two appends to one diary day, the
    mind's line and a turn's, would each rewrite the file without the other's.
    Re-entrant, so a helper that takes it may call `atomic_append` inside it.
    """
    key = Path(path).absolute()
    with _file_locks_guard:
        lock = _file_locks.get(key)
        if lock is None:
            lock = _file_locks[key] = threading.RLock()
        return lock


def atomic_append(path: Path, text: str) -> None:
    """Append via read + atomic rewrite — the journal and ledgers stay whole on crash."""
    path = Path(path)
    with file_lock(path):
        current = path.read_text(encoding="utf-8") if path.exists() else ""
        atomic_write(path, current + text)


class StateWriteError(OSError):
    """A saved state file is not on disk. It is still held in memory, reads
    still see it, and the next flush tries it again (SPEC §15.4)."""

    def __init__(self, failed: dict[Path, Exception]) -> None:
        self.failed = failed
        super().__init__("; ".join(f"could not write {p.name}: {e}"
                                   for p, e in failed.items()))


def on_event_loop() -> bool:
    """Whether this thread is running one: where a sync stops the node (§15.4)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class _StateWriter:
    """The one thread that writes state files held in memory (SPEC §15.4).

    Each write is the whole-file discipline above — temp file, fsync, rename —
    and the fsync alone is a tenth of a second on a slow disk. Done on the event
    loop, it stalled every room and every World view on the node. Saves to one
    file land in order and the newest wins, so a queue that falls behind writes
    the latest state, never an older one over it.

    A write that fails is kept, not dropped: the text stays the file's newest
    state to every reader here, and each flush tries it once more and raises
    `StateWriteError` while it still cannot land.

    The thread exits when it runs out of work and is not a daemon, so a process
    that is shutting down still writes what was queued before it exits.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._queued: dict[Path, str] = {}
        self._writing: tuple[Path, str] | None = None
        self._failed: dict[Path, tuple[str, Exception]] = {}
        self._thread: threading.Thread | None = None

    def put(self, path: Path, text: str) -> None:
        with self._cond:
            self._failed.pop(path, None)     # superseded by this one
            self._queued[path] = text
            if self._thread is not None:
                return
            thread = threading.Thread(target=self._run, name="state-writer")
            try:
                thread.start()
            except RuntimeError:
                # The interpreter is past the point of starting threads: write here.
                del self._queued[path]
                inline = True
            else:
                self._thread = thread
                inline = False
        if inline:
            atomic_write(path, text)

    def unwritten(self, path: Path) -> str | None:
        """The newest text saved to `path` that is not on disk yet, if any."""
        with self._cond:
            if path in self._queued:
                return self._queued[path]
            if self._writing is not None and self._writing[0] == path:
                return self._writing[1]
            return self._failed[path][0] if path in self._failed else None

    def _run(self) -> None:
        while True:
            with self._cond:
                if not self._queued:
                    self._thread = None
                    self._cond.notify_all()
                    return
                path = next(iter(self._queued))
                text = self._queued.pop(path)
                self._writing = (path, text)
            failure: Exception | None = None
            try:
                atomic_write(path, text)
            except Exception as e:  # noqa: BLE001 — kept below, and flush says so
                failure = e
                _log.warning("could not write %s", path, exc_info=True)
            finally:
                with self._cond:
                    if failure is not None and path not in self._queued:
                        self._failed[path] = (text, failure)
                    self._writing = None
                    self._cond.notify_all()

    def flush(self, wanted: Callable[[Path], bool]) -> None:
        """Wait until every save `wanted` picks has been tried, a failed one
        once more. Raises `StateWriteError` for those that are not on disk."""
        with self._cond:                     # re-entrant, so no newer save slips in
            for path, (text, _) in list(self._failed.items()):
                if wanted(path):
                    self.put(path, text)

        def settled() -> bool:
            busy = [*self._queued, *([self._writing[0]] if self._writing else [])]
            return not any(wanted(p) for p in busy)

        with self._cond:
            self._cond.wait_for(settled)
            failed = {p: e for p, (_, e) in self._failed.items() if wanted(p)}
        if failed:
            raise StateWriteError(failed)


_state_writer = _StateWriter()


def settle(root: Path) -> None:
    """Wait until everything saved inside `root` is on disk. Blocking: call it
    off the loop. Raises `StateWriteError` for what could not be written."""
    # Both spellings: a file may have been saved through a symlinked folder.
    roots = {Path(root).absolute(), Path(root).resolve()}
    _state_writer.flush(lambda p: any(p.is_relative_to(r) for r in roots))


class StateFile:
    """A state file held in memory and rewritten whole (SPEC §15.4).

    `save()` takes the snapshot at once, on the caller's thread, and returns
    before it is on disk: the write itself is `_StateWriter`'s. `flush()` waits
    for it, so call it off the loop (`asyncio.to_thread`). `load()` and
    `read_text()` answer with the newest save, on disk yet or not, so an owner
    rebuilt in the same process reads what the last one saved. `commit`
    flushes everything in its Vault before it stages.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path).absolute()

    def load(self, default: Any = None) -> Any:
        try:
            text = self.read_text()
            return default if text is None else json.loads(text)
        except json.JSONDecodeError:
            return default

    def unwritten(self) -> str | None:
        return _state_writer.unwritten(self.path)

    def read_text(self) -> str | None:
        """The newest contents, or None when there is no such file."""
        # The queue first. A write that lands between the two reads is then
        # found on disk; the other order could miss it in both places.
        text = self.unwritten()
        if text is not None:
            return text
        try:
            return self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def save(self, obj: Any) -> None:
        self.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")

    def write_text(self, text: str) -> None:
        _state_writer.put(self.path, text)

    def flush(self) -> None:
        _state_writer.flush(lambda p: p == self.path)


def _config_path(path: PurePath) -> str:
    """A quoted Git-config value, including Windows paths and comment markers."""
    value = path.as_posix().replace("\\", "\\\\").replace('"', '\\"')
    return '"' + value.replace("\n", "\\n").replace("\t", "\\t") + '"'


def _git_env(vault: Path) -> dict | None:
    """Git refuses to touch a repo owned by a different uid ("dubious
    ownership") — routine on NTFS/exFAT mounts where every file reads as
    root-owned. The Vault is a repo *we* create for the user, and it must stay
    a folder they can copy anywhere (§4.2), so instead of asking them to edit
    their global config per-path, shim a global config that (a) includes their
    real one and (b) marks this Vault safe. The shim lives under the user's
    XDG state dir — git also distrusts a config file that is itself
    foreign-owned, so it cannot live inside the Vault on such a mount."""
    if not (Path(vault) / ".git").is_dir():
        return None
    vault_abs = Path(vault).resolve()
    state = Path(os.environ.get("XDG_STATE_HOME",
                                Path.home() / ".local" / "state")) / "minimum-viable-waifu"
    state.mkdir(parents=True, exist_ok=True)
    tag = hashlib.md5(str(vault_abs).encode()).hexdigest()[:12]
    shim = state / f"gitconfig-{tag}"
    home = Path.home()
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    content = (
        "[include]\n"
        f"\tpath = {_config_path(home / '.gitconfig')}\n"
        f"\tpath = {_config_path(xdg / 'git' / 'config')}\n"
        "[safe]\n"
        f"\tdirectory = {_config_path(vault_abs)}\n")
    # Repair shims written by older versions too: unescaped Windows backslashes
    # made Git reject every subsequent Vault operation, including first seeding.
    if not shim.exists() or shim.read_text(encoding="utf-8") != content:
        atomic_write(shim, content)
    return os.environ | {"GIT_CONFIG_GLOBAL": str(shim)}


class VaultGitError(RuntimeError):
    """Git could not make or address the Vault's own repository."""


def _ceiling(vault: Path) -> str:
    """The Vault's parent, as `GIT_CEILING_DIRECTORIES` wants it.

    Git looks for a repository by walking up from where it is asked to work. A
    Vault whose `.git` is missing (a failed `git init`, a copy made without it)
    would then be addressed as part of whatever repository holds its folder — a
    dotfiles repo, a checkout — and `add -A` and `commit` would write her mind
    into it. The ceiling stops the walk at the Vault: no `.git` there, no repo.
    """
    return str(Path(vault).resolve().parent)


def _git(vault: Path, *args: str) -> subprocess.CompletedProcess:
    env = _git_env(vault) or dict(os.environ)
    env["GIT_CEILING_DIRECTORIES"] = _ceiling(vault)
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(vault), *args],
        capture_output=True, text=True, env=env)


#: Every function here that shells out to git, by name. Each one is a
#: subprocess — tens of milliseconds on a warm repo, seconds on a cold NTFS
#: mount or a Vault with a year of history — and a host is one process holding
#: every character on the node, so running one on the event loop stops all of
#: them: the other rooms' turns, their voice sockets, the SSE bus.
#:
#: So none of these may be called directly from an `async def`. Call them
#: through `await asyncio.to_thread(...)`, the way `desktop/brain.py` retires a
#: bootstrap. `tests/test_vault_off_loop.py` reads this tuple and fails on a
#: direct call, which is why it is a declaration and not a docstring.
BLOCKING = ("commit", "count_commits", "ensure_repo", "head", "head_at",
            "log", "log_records", "mv", "read_at", "show")


def ensure_repo(vault: Path, *, temporary: bool = False) -> None:
    """`git init` the Vault if it isn't one yet (seed step, §4.1).

    `temporary=True` is for a scratch directory whose `.git` is about to be
    moved elsewhere: it passes `safe.directory` inline instead of writing a
    persistent gitconfig shim under XDG state for a directory that will not
    exist a moment later."""
    vault = Path(vault)
    if (vault / ".git").exists():
        return
    env = dict(os.environ, GIT_CEILING_DIRECTORIES=_ceiling(vault))
    if temporary:
        safe = vault.resolve().as_posix()
        init = subprocess.run(["git", "-C", str(vault), "init", "-q"],
                              capture_output=True, text=True, env=env)
        _check_init(vault, init)
        for key, value in (("user.name", "yurios-vault"), ("user.email", "vault@localhost")):
            subprocess.run(["git", "-c", f"safe.directory={safe}", "-C", str(vault),
                            "config", key, value],
                           capture_output=True, text=True, env=env)
        return
    _check_init(vault, _git(vault, "init", "-q"))
    # the Vault is the *user's* repo; give it an identity so commits work anywhere
    _git(vault, "config", "user.name", "yurios-vault")
    _git(vault, "config", "user.email", "vault@localhost")


def _check_init(vault: Path, result: subprocess.CompletedProcess) -> None:
    """Refuse to go on unless `git init` made the Vault its own repository.

    Every command after it (`config`, `add`, `commit`) would otherwise run
    against whatever repository encloses the folder."""
    if result.returncode != 0 or not (vault / ".git").is_dir():
        detail = (result.stderr or result.stdout or "").strip()
        raise VaultGitError(f"git init failed in {vault}" + (f": {detail}" if detail else ""))


#: How long the Vault waits between commits (SPEC §2.1). A commit per turn and
#: per dirty tick made `git log` unreadable as the thing it is for — the diary
#: of how she grew — because a day of ordinary conversation buried the
#: two entries that mattered under three hundred that did not. So the Vault
#: takes one snapshot a day: everything that changed since the last one, in one
#: commit, under the message of whatever finally tripped the window.
#:
#: Nothing is at risk in between. Vault writes are atomic and land immediately;
#: what waits is only the *history entry*, and `git add -A` on the far side
#: picks up every change since regardless of which write asked for it.
COMMIT_INTERVAL_S = 24 * 60 * 60


def head_at(vault: Path) -> tuple[str | None, int]:
    """HEAD's sha and its commit time (epoch seconds), or `(None, 0)` on a repo
    with no commits yet. One subprocess, because the throttle below runs on
    every turn and the answer is two fields of the same log line."""
    result = _git(vault, "log", "-1", "--format=%H %ct")
    if result.returncode != 0:
        return None, 0
    sha, _, when = result.stdout.strip().partition(" ")
    return (sha or None), (int(when) if when.isdigit() else 0)


def commit(vault: Path, message: str, *, now: bool = False) -> str | None:
    """`git add -A && git commit`, at most once per `COMMIT_INTERVAL_S` (§2.1).

    Returns the resulting HEAD sha, or None if there is nothing to return one
    for. Never raises on 'nothing to commit' — an uneventful turn is not an
    error, and neither is one that arrives inside the window.

    The window is measured against the Vault's own HEAD rather than a timer in
    this process, so it survives a restart, is shared by every writer of this
    Vault, and cannot be reset by bouncing the daemon. A Vault with no commits
    yet — a fresh seed, a freshly imported card — has no window and commits at
    once; that first entry is what starts the clock.

    `now=True` skips the window, and the line for when to pass it is what the
    message names. A message that names a *person's* edit — the studio, the
    switchboard, a forget she was asked for — must commit at once, because the
    window does not merely delay that entry, it destroys it: `git add -A` on
    the far side sweeps the edit into whatever tick or turn happens to trip the
    window next, and the diary then records the day you rewrote her
    constitution as "tick 91: rest". A message that names a tick, a turn or a
    night is the machine talking, is one of hundreds, and waits.

    A forced commit still takes the whole tree with it, and still restarts the
    window — everything pending lands under the human message, which is the
    honest trade: the subject names the headline change and the diff shows the
    rest. That is much better than the reverse.
    """
    sha, when = head_at(vault)
    if not now and sha is not None and (time.time() - when) < COMMIT_INTERVAL_S:
        return sha                      # inside the window: the writes stand, the
                                        # history entry waits for the next one
    # A failed add stages nothing, and "nothing staged" below reads as an
    # uneventful turn — so a stale index.lock would stop the history for good
    # without a word. It has to fail here, where it can still be told apart.
    # A state file saved a moment ago may still be on its way to the disk.
    try:
        settle(vault)
    except StateWriteError as e:        # the rest of the Vault still has a history
        _log.warning("committing without the newest state: %s", e)
    added = _git(vault, "add", "-A")
    if added.returncode != 0:
        raise RuntimeError(f"vault add failed: {added.stderr.strip()}")
    staged = _git(vault, "diff", "--cached", "--quiet")
    if staged.returncode == 0:  # nothing staged
        return sha
    result = _git(vault, "commit", "-q", "-m", message)
    if result.returncode != 0:
        raise RuntimeError(f"vault commit failed: {result.stderr.strip()}")
    return head(vault)


def head(vault: Path) -> str | None:
    """Current Vault HEAD sha (surfaced by /api/health as `vault_head`, §10)."""
    result = _git(vault, "rev-parse", "HEAD")
    return result.stdout.strip() if result.returncode == 0 else None


def mv(vault: Path, src: str, dst: str, *, force: bool = False) -> None:
    """Move a file inside the Vault (used to retire BOOTSTRAP.md, §5.4).

    `git mv` first, because that is the operation that reads best afterwards.
    With `force`, git's refusals are treated as bookkeeping rather than as a
    verdict on the move, and the rename happens anyway — the commit that follows
    stages everything (`add -A`), so history records it either way.

    Retirement passes `force`, because both refusals are reachable and neither
    means "don't move this": the destination is occupied when a bootstrap was
    restored to re-run onboarding (a supported move — nothing is lost, the older
    copy stays in `git log`), and the source is *not under version control* for
    the moments between restoring that file by hand and the next commit. Without
    this, either one leaves a greeting trying and failing to retire, on every
    arrival, for good.
    """
    root = Path(vault).resolve()
    source = in_vault(vault, src)
    target = in_vault(vault, dst)
    if source is None or target is None or source == root or target == root:
        raise ValueError(f"vault mv path must stay inside the vault: {src!r} -> {dst!r}")
    if not source.exists():
        raise RuntimeError(f"vault mv failed: {src} is not there to move")
    src_rel = source.relative_to(root).as_posix()
    dst_rel = target.relative_to(root).as_posix()
    target.parent.mkdir(parents=True, exist_ok=True)
    result = _git(vault, "mv", *(["-f"] if force else []), "--", src_rel, dst_rel)
    if result.returncode == 0:
        return
    if not force:
        raise RuntimeError(f"vault mv failed: {result.stderr.strip()}")
    source.replace(target)


def log(vault: Path, n: int = 20) -> list[str]:
    """Last n commit subjects — the diary of how she grew (§4.2)."""
    result = _git(vault, "log", f"-{n}", "--pretty=%h %s")
    return result.stdout.strip().splitlines() if result.returncode == 0 else []


# --- reading the diary back (the mind debug page, SPEC §24.3) -----------------
# One commit per dirty tick and one per turn means `git log` *is* the record of
# every durable change she ever made. These read it structurally so a page can
# show "what changed in USER.md, and when" instead of a list of subject lines.

#: A commit-ish that may be handed to git. Checked before it reaches argv, so a
#: value shaped like a flag can never be read as one.
SHA = re.compile(r"^[0-9a-fA-F]{4,40}$")

_RS, _US = "\x1e", "\x1f"           # record / field separators, absent from git output
_FORMAT = f"{_RS}%H{_US}%h{_US}%at{_US}%an{_US}%s"


def is_rev(value: str) -> bool:
    """Is this something we are willing to pass to git as a revision?"""
    return bool(value) and (value == "HEAD" or bool(SHA.match(value)))


def in_vault(vault: Path, rel: str) -> Path | None:
    """Resolve a caller-supplied path inside the Vault, or None if it escapes.
    The Vault is the jail; `..` and absolute paths are refusals, not surprises
    (the same rule MindVault._check enforces on the write side)."""
    root = Path(vault).resolve()
    try:
        target = (root / (rel or "")).resolve()
    except OSError:
        return None
    if target != root and root not in target.parents:
        return None
    if ".git" in target.relative_to(root).parts:
        return None                      # the plumbing is not part of her mind
    return target


def _parse_log(out: str) -> list[dict]:
    records = []
    for chunk in out.split(_RS):
        head, _, body = chunk.partition("\n")
        if not head.strip():
            continue
        parts = head.split(_US, 4)
        if len(parts) != 5:
            continue
        sha, short, at, author, subject = parts
        files, insertions, deletions = [], 0, 0
        for line in body.splitlines():
            cols = line.split("\t")
            if len(cols) != 3:
                continue
            added, removed, path = cols
            # a binary file reports "-" for both, which is a fact worth showing
            a = int(added) if added.isdigit() else None
            d = int(removed) if removed.isdigit() else None
            insertions += a or 0
            deletions += d or 0
            files.append({"path": path, "insertions": a, "deletions": d,
                          "binary": a is None})
        records.append({"sha": sha, "short": short, "at": int(at or 0),
                        "author": author, "subject": subject, "files": files,
                        "insertions": insertions, "deletions": deletions})
    return records


def log_records(vault: Path, *, skip: int = 0, limit: int = 25,
                rev: str | None = None, path: str | None = None,
                since: float | None = None) -> list[dict]:
    """Structured commits, newest first, with per-file line counts. `since`
    (epoch seconds) stops git at the edge of a window: `--numstat` costs a diff
    per commit, and a week's worth is a fraction of a vault's history."""
    args = ["log", f"--skip={max(0, skip)}", f"-{max(1, limit)}",
            "--no-color", f"--pretty=format:{_FORMAT}", "--numstat"]
    if since is not None:
        args.append(f"--since=@{int(since)}")
    if rev:
        if not is_rev(rev):
            return []
        args.append(rev)
    if path:
        args += ["--follow", "--", path]
    result = _git(vault, *args)
    return _parse_log(result.stdout) if result.returncode == 0 else []


def count_commits(vault: Path, *, path: str | None = None) -> int:
    args = ["rev-list", "--count", "HEAD"]
    if path:
        args += ["--", path]
    result = _git(vault, *args)
    try:
        return int(result.stdout.strip())
    except ValueError:
        return 0


def show(vault: Path, sha: str, *, max_bytes: int = 400_000) -> dict | None:
    """One commit: its metadata, its per-file counts, and its patch.

    The patch is capped because a knowledge drop commits the extracted text of
    whatever you handed her, and a page should not have to render a megabyte of
    it to tell you that is what happened. The counts come back either way, so
    the caller can say how much it is not showing."""
    if not is_rev(sha):
        return None
    records = log_records(vault, limit=1, rev=sha)
    if not records:
        return None
    patch = _git(vault, "show", "--no-color", "-M", "--format=", "--patch", sha, "--")
    diff = patch.stdout if patch.returncode == 0 else ""
    truncated = len(diff) > max_bytes
    return {**records[0], "diff": diff[:max_bytes], "truncated": truncated}


def read_at(vault: Path, rel: str, *, rev: str | None = None,
            max_bytes: int = 512_000) -> dict | None:
    """One file, as it is now (`rev=None`) or as it was at a commit.

    Reads the working tree rather than the index when no revision is asked for,
    because the interesting files — `state/*.json`, the recall index — are
    gitignored on purpose and would otherwise be invisible."""
    if rev is not None and not is_rev(rev):
        return None
    if rev is None:
        target = in_vault(vault, rel)
        if target is None or not target.is_file():
            return None
        raw = target.read_text(encoding="utf-8", errors="replace")
    else:
        target = in_vault(vault, rel)
        root = Path(vault).resolve()
        if target is None or target == root:
            return None
        norm_rel = target.relative_to(root).as_posix()
        result = _git(vault, "show", f"{rev}:{norm_rel}")
        if result.returncode != 0:
            return None
        raw = result.stdout
    return {"path": rel, "rev": rev, "text": raw[:max_bytes],
            "truncated": len(raw) > max_bytes, "bytes": len(raw)}


def tree(vault: Path, rel: str = "") -> list[dict] | None:
    """One directory of the Vault. Walks the filesystem, not the index, so the
    gitignored working state (`state/activity.json`, the chunk db) is listed —
    on a debug page those are exactly what you came to look at."""
    target = in_vault(vault, rel)
    if target is None or not target.is_dir():
        return None
    root = Path(vault).resolve()
    out = []
    for child in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name)):
        if child.name == ".git":
            continue
        stat = child.stat()
        out.append({"name": child.name,
                    "path": str(child.relative_to(root)),
                    "dir": child.is_dir(),
                    "bytes": stat.st_size if child.is_file() else None,
                    "mtime": stat.st_mtime})
    return out
