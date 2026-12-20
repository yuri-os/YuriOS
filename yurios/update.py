"""Updates and rollback for a packaged program (SPEC §45.8).

An update is only ever started by the person (`yurios update`, or the
switchboard's Program panel); nothing here runs on a timer. It goes:

1. **Check.** Fetch the release manifest from the feed (GitHub Releases), and
   believe it only if it carries an Ed25519 signature by a key in
   `release_keys.KEYS`. The manifest names, per platform, the file, its size and
   its SHA-256, the version, the release notes and the data layout it writes.
   An older version is never offered.
2. **Download.** Into `.yurios/updates/downloads/`, resumable, then checked
   against the manifest's size and SHA-256. A file that doesn't match is deleted.
3. **Apply**, in a process of its own (`yurios update apply`), since the house is
   stopped under it. Each phase is written to `.yurios/updates/state.json` before
   it starts, so a run cut off part-way can be finished or undone:
   - try the new program (`--version` must name the manifest's version);
   - stop the house;
   - snapshot her data (`.yurios/updates/snapshots/`, never deleted automatically);
   - swap the programs: the new file is put beside the old one under its own
     versioned name by an atomic rename, and only then is the old one moved
     into `.yurios/updates/programs/`, so there is always one whole program;
   - start the new program, which runs its data-layout steps (datalayout.py)
     and re-points the menu and login entries and the `yurios` command at
     itself. If it doesn't come up, the old program goes back, the snapshot is
     restored if the data had already moved on, and the old program starts.
4. **Rollback** (`yurios update rollback`) puts the previous program back. If
   the new one had moved the data to a layout the previous one can't read, it
   refuses unless asked to restore the snapshot too, since that undoes what she
   did since; the data it replaces is set aside, never deleted.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from yurios import datalayout, paths, release_keys

FEED_ENV = "YURIOS_UPDATE_FEED"
FEED_URL = "https://github.com/yuri-os/YuriOS/releases/latest/download/yurios-release.json"
SCHEMA = 1
MANIFEST_MAX = 1 << 20
#: A download's chunk, and how often progress is reported.
CHUNK = 1 << 20
#: How long the new program may take to answer `--version`, and to start.
TRY_TIMEOUT_S = 180.0
START_TIMEOUT_S = 600.0
#: Room kept free beyond the snapshot and the download.
SPARE_BYTES = 1 << 30

#: Phases of an install, in order: the first two are `yurios update install`'s
#: before it applies. A state at "done", "rolled-back" or "failed" is finished.
PHASES = ("checking", "downloading", "trying", "stopping", "snapshot", "swapping", "starting")
FINISHED = ("done", "rolled-back", "failed")

#: Never in a snapshot: weights (gigabytes, and downloadable again), the
#: fetched Live2D runtime, the updates folder itself, logs and runtime locks.
_SKIP_TOP = {"models", "live2d"}
_SKIP_RUNTIME = re.compile(r"^(updates|yurios\.log(\.\d+)?|yurios\.pid|firstrun\.lock|.*\.sock)$")
_VERSION = re.compile(r"^\d+(\.\d+){1,3}([.-]?(a|b|rc|dev|post)\d*)?$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,160}$")
#: Where a feed or a file may come from: https, or this machine (a test feed).
#: The signature covers each URL and the SHA-256 each file, so plain http on
#: loopback reveals nothing and can change nothing.
_ALLOWED = ("https://", "http://127.0.0.1:", "http://127.0.0.1/", "http://localhost:",
            "http://localhost/")


class UpdateError(RuntimeError):
    """What went wrong, said for a person."""


# ---- the manifest ----------------------------------------------------------

@dataclass(frozen=True)
class Artifact:
    target: str             # the build file's `target`, e.g. linux-x86_64-appimage
    name: str               # the file's versioned name
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Release:
    version: str
    date: str
    notes: str
    layout: int
    artifacts: dict[str, Artifact]
    key: str = ""           # the key that signed it

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "date": self.date, "notes": self.notes,
                "layout": self.layout, "key": self.key,
                "artifacts": {k: asdict(v) for k, v in self.artifacts.items()}}


def parse(manifest: bytes) -> Release:
    """A release from manifest bytes, every field checked."""
    try:
        doc = json.loads(manifest)
    except ValueError as exc:
        raise UpdateError("The release manifest isn't JSON.") from exc
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise UpdateError("The release manifest is in a format this program doesn't read; "
                          "download the new version from the releases page instead.")
    version, layout = doc.get("version"), doc.get("layout")
    if not isinstance(version, str) or not _VERSION.match(version):
        raise UpdateError(f"The release manifest names no usable version ({version!r}).")
    if not isinstance(layout, int) or layout < 1:
        raise UpdateError("The release manifest names no data layout.")
    artifacts = {}
    for target, item in (doc.get("artifacts") or {}).items():
        if not isinstance(item, dict):
            raise UpdateError(f"The release manifest's entry for {target} is malformed.")
        name, url, size, sha = item.get("name"), item.get("url"), item.get("size"), item.get("sha256")
        if not (isinstance(name, str) and _NAME.match(name)
                and isinstance(url, str) and url.startswith(_ALLOWED)
                and isinstance(size, int) and size > 0
                and isinstance(sha, str) and _SHA256.match(sha)):
            raise UpdateError(f"The release manifest's entry for {target} is malformed.")
        artifacts[str(target)] = Artifact(str(target), name, url, size, sha)
    return Release(version, str(doc.get("date") or ""), str(doc.get("notes") or ""),
                   layout, artifacts)


def verify(manifest: bytes, signature: bytes, keys: dict[str, str] | None = None) -> str:
    """The id of the trusted key that signed *manifest*, or UpdateError."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    keys = release_keys.KEYS if keys is None else keys
    try:
        doc = json.loads(signature)
        key_id, raw = str(doc["key"]), base64.b64decode(doc["signature"], validate=True)
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError("The release's signature file is malformed.") from exc
    if key_id not in keys:
        raise UpdateError(f"The release is signed with a key this program doesn't know "
                          f"({key_id}); it was not installed.")
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(keys[key_id])).verify(raw, manifest)
    except InvalidSignature as exc:
        raise UpdateError("The release manifest's signature doesn't match; it was not "
                          "installed. Someone may have changed it.") from exc
    return key_id


def _client():
    import httpx

    # No app name in the User-Agent (it would say which program asks), and
    # the system's proxy settings apply: this is a download like any other.
    return httpx.Client(timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=True,
                        headers={"User-Agent": "python-httpx"})


def _get_small(client, url: str) -> bytes:
    with client.stream("GET", url) as response:
        if response.status_code == 404:
            raise UpdateError("No release has been published yet.")
        if response.status_code != 200:
            raise UpdateError(f"The update server answered {response.status_code}.")
        body = b""
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > MANIFEST_MAX:
                raise UpdateError("The release manifest is too large.")
        return body


def feed() -> str:
    return os.environ.get(FEED_ENV) or FEED_URL


def fetch(client=None, url: str | None = None) -> Release:
    """The latest release, verified, or UpdateError."""
    import httpx

    url = url or feed()
    if not url.startswith(_ALLOWED):
        raise UpdateError(f"The update feed must be https ({url}).")
    own = client is None
    client = client or _client()
    try:
        manifest = _get_small(client, url)
        signature = _get_small(client, url + ".sig")
    except httpx.HTTPError as exc:
        raise UpdateError(f"Couldn't reach the update server: {exc}") from exc
    finally:
        if own:
            client.close()
    key = verify(manifest, signature)
    release = parse(manifest)
    return Release(release.version, release.date, release.notes, release.layout,
                   release.artifacts, key)


# ---- what is offered -------------------------------------------------------

def compare(current: str, offered: str) -> int:
    """-1, 0 or 1 as *offered* is older, the same, or newer."""
    from packaging.version import InvalidVersion, Version

    try:
        a, b = Version(current), Version(offered)
    except InvalidVersion:
        return 0 if current == offered else 1
    return (b > a) - (b < a)


def target() -> str | None:
    """This program's build target, or None for a checkout (which `git pull`s)."""
    info = paths.build_info()
    value = info.get("target") if info else None
    return str(value) if value else None


@dataclass(frozen=True)
class Offer:
    current: str
    release: Release
    artifact: Artifact | None
    verdict: str            # "newer" | "current" | "older" | "no-artifact"

    def to_dict(self) -> dict[str, Any]:
        return {"current": self.current, "verdict": self.verdict,
                "release": self.release.to_dict(),
                "artifact": asdict(self.artifact) if self.artifact else None}


def offer(release: Release, *, current: str | None = None, build: str | None = None) -> Offer:
    current = current or paths.program_version()
    build = target() if build is None else build
    order = compare(current, release.version)
    artifact = release.artifacts.get(build or "")
    if order <= 0:
        return Offer(current, release, artifact, "current" if order == 0 else "older")
    return Offer(current, release, artifact, "newer" if artifact else "no-artifact")


def notes_for(changelog: str, version: str) -> str:
    """The `## <version> — …` section of a changelog (CHANGELOG.md's shape)."""
    lines, keep, out = changelog.splitlines(), False, []
    for line in lines:
        if line.startswith("## "):
            if keep:
                break
            keep = line[3:].split(" ")[0].strip() == version
            continue
        if keep:
            out.append(line)
    return "\n".join(out).strip()


# ---- the updates folder ----------------------------------------------------

def updates_dir(root: Path) -> Path:
    return root / ".yurios" / "updates"


def state_path(root: Path) -> Path:
    return updates_dir(root) / "state.json"


def read_state(root: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(state_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def write_state(root: Path, state: dict[str, Any]) -> None:
    path = state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {**state, "updated": _now()}
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextlib.contextmanager
def update_lock(root: Path) -> Iterator[bool]:
    """Held while anything changes the program or her data for an update.
    Yields False when another update holds it."""
    import fcntl

    path = updates_dir(root) / "lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ---- download --------------------------------------------------------------

def download(artifact: Artifact, folder: Path, *, client=None,
             progress: Callable[[int, int], None] = lambda done, total: None) -> Path:
    """The verified file in *folder*. Resumes a part left by an earlier try."""
    import httpx

    folder.mkdir(parents=True, exist_ok=True)
    final, part = folder / artifact.name, folder / (artifact.name + ".part")
    if final.is_file() and _sha256(final) == artifact.sha256:
        progress(artifact.size, artifact.size)
        return final
    have = part.stat().st_size if part.is_file() else 0
    if have > artifact.size:
        part.unlink()
        have = 0
    own = client is None
    client = client or _client()
    try:
        if have < artifact.size:
            headers = {"Range": f"bytes={have}-"} if have else {}
            with client.stream("GET", artifact.url, headers=headers) as response:
                if response.status_code == 200:
                    have = 0                       # the server ignored the range
                elif response.status_code != 206:
                    raise UpdateError(f"The download failed: the server answered "
                                      f"{response.status_code}.")
                with open(part, "ab" if have else "wb") as handle:
                    last = 0.0
                    for chunk in response.iter_bytes(CHUNK):
                        handle.write(chunk)
                        have += len(chunk)
                        if have > artifact.size:
                            break
                        if time.monotonic() - last > 0.5:
                            progress(have, artifact.size)
                            last = time.monotonic()
                    handle.flush()
                    os.fsync(handle.fileno())
    except httpx.HTTPError as exc:
        raise UpdateError(f"The download was interrupted ({exc}); run it again to resume.") from exc
    finally:
        if own:
            client.close()
    size = part.stat().st_size
    if size != artifact.size or _sha256(part) != artifact.sha256:
        part.unlink(missing_ok=True)
        raise UpdateError("The download doesn't match the release's checksum, so it was "
                          "deleted. Nothing was changed.")
    progress(size, artifact.size)
    os.replace(part, final)
    return final


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


# ---- snapshots -------------------------------------------------------------

def _snapshot_filter(root: Path) -> Callable[[tarfile.TarInfo], tarfile.TarInfo | None]:
    def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(info.name).parts
        if not parts:
            return info
        if parts[0] in _SKIP_TOP:
            return None
        if parts[0] == ".yurios" and len(parts) > 1 and _SKIP_RUNTIME.match(parts[1]):
            return None
        if not (info.isfile() or info.isdir() or info.issym()):
            return None                      # sockets, fifos, devices
        return info
    return keep


def snapshot_size(root: Path) -> int:
    """About how many bytes a snapshot of *root* takes."""
    keep, total = _snapshot_filter(root), 0
    for folder, dirs, files in os.walk(root):
        rel = Path(folder).relative_to(root)
        dirs[:] = [d for d in dirs if keep(_dir_info(rel / d)) is not None]
        for name in files:
            info = tarfile.TarInfo(str(rel / name))
            if keep(info) is not None:
                with contextlib.suppress(OSError):
                    total += (Path(folder) / name).lstat().st_size
    return total


def _dir_info(rel: Path) -> tarfile.TarInfo:
    info = tarfile.TarInfo(str(rel))
    info.type = tarfile.DIRTYPE
    return info


def snapshot(root: Path, label: str) -> Path:
    """A copy of her data, before an update changes anything. Never deleted here."""
    folder = updates_dir(root) / "snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    final = folder / f"{stamp}-{label}.tar"
    part = final.with_suffix(".tar.part")
    keep = _snapshot_filter(root)
    with tarfile.open(part, "w") as archive:
        for entry in sorted(root.iterdir()):
            archive.add(entry, arcname=entry.name, filter=keep)
    with open(part, "rb") as handle:
        os.fsync(handle.fileno())
    os.replace(part, final)
    return final


def latest_snapshot(root: Path) -> Path | None:
    found = sorted((updates_dir(root) / "snapshots").glob("*.tar"))
    return found[-1] if found else None


def restore(root: Path, snapshot_file: Path) -> Path:
    """Put a snapshot's data back. What it replaces is moved aside, not deleted:
    returns the folder it went to."""
    aside = updates_dir(root) / "set-aside" / datetime.now(timezone.utc).strftime(
        "%Y%m%dT%H%M%SZ")
    with tarfile.open(snapshot_file, "r") as archive:
        tops = sorted({Path(m.name).parts[0] for m in archive.getmembers()
                       if Path(m.name).parts})
        for top in tops:
            here = root / top
            if top == ".yurios":
                # the updates folder (this snapshot among it) stays where it is
                for child in sorted(here.iterdir()) if here.is_dir() else []:
                    if not _SKIP_RUNTIME.match(child.name):
                        (aside / top).mkdir(parents=True, exist_ok=True)
                        os.replace(child, aside / top / child.name)
            elif here.exists() or here.is_symlink():
                aside.mkdir(parents=True, exist_ok=True)
                os.replace(here, aside / top)
        archive.extractall(root, filter="data")
    return aside


# ---- the program swap (AppImage) -------------------------------------------

Runner = Callable[[list[str], float], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("APPIMAGE", "APPDIR", "ARGV0", "OWD", "PYTHONSAFEPATH",
                        "PYTHONNOUSERSITE", "GIT_EXEC_PATH", "GIT_TEMPLATE_DIR",
                        "YURIOS_NODE_BIN", "YURIOS_LLAMA_BUILD")}
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env,
                          stdin=subprocess.DEVNULL, check=False)


@dataclass
class Apply:
    """One apply, as `state.json` records it."""
    root: Path
    old: Path                 # the program running now (an AppImage file)
    staged: Path              # the verified download
    version: str
    from_version: str
    from_layout: int
    run: Runner = field(default=_run)
    log: Callable[[str], None] = field(default=lambda line: None)
    is_running: Callable[[], bool] | None = None
    state: dict[str, Any] = field(default_factory=dict)

    @property
    def new(self) -> Path:
        return self.old.parent / self.staged.name

    @property
    def kept(self) -> Path:
        return updates_dir(self.root) / "programs" / self.old.name

    def phase(self, name: str, **extra: Any) -> None:
        self.state.update(phase=name, **extra)
        write_state(self.root, self.state)
        self.log(name)

    def _fail(self, why: str) -> None:
        self.state.update(error=why)

    def go(self) -> dict[str, Any]:
        self.state = {"from_version": self.from_version, "to_version": self.version,
                      "from_layout": self.from_layout, "old": str(self.old),
                      "new": str(self.new), "kept": str(self.kept), "started": _now(),
                      "pid": os.getpid()}
        # 1. the new program answers before anything is touched
        self.phase("trying")
        os.chmod(self.staged, 0o755)
        tried = self._try(self.staged)
        if tried:
            self.phase("failed", error=f"The new program didn't run here, so nothing was "
                                       f"changed: {tried}")
            return self.state
        # 2. stop her, remembering whether she was running
        self.phase("stopping")
        was_running = (self.is_running or (lambda: running(self.root)))()
        self.state["was_running"] = was_running
        if was_running:
            stopped = self.run([str(self.old), "stop"], 120)
            if stopped.returncode != 0:
                self.phase("failed", error="She couldn't be stopped, so nothing was changed: "
                           + _last_line(stopped))
                return self.state
        # 3. her data, as it is now
        self.phase("snapshot")
        made = snapshot(self.root, f"{self.from_version}-to-{self.version}")
        self.state["snapshot"] = str(made)
        # 4. the swap: new in place first, then old put away
        self.phase("swapping")
        _place(self.staged, self.new)
        self.kept.parent.mkdir(parents=True, exist_ok=True)
        for older in self.kept.parent.iterdir():          # only the one before this…
            if older != self.kept:                        # …once this one has started
                _move(older, _retiring(self.root) / older.name)
        if self.old != self.new:
            _move(self.old, self.kept)
        # 5. the new program starts her (its layout steps run, its entries take over)
        self.phase("starting")
        started = self.run([str(self.new), "start"], START_TIMEOUT_S)
        if started.returncode == 0:
            if not was_running:
                self.run([str(self.new), "stop"], 120)
            self.phase("done", finished=_now())
            self.staged.unlink(missing_ok=True)
            shutil.rmtree(_retiring(self.root), ignore_errors=True)
            return self.state
        self._fail("The new version didn't start: " + _last_line(started))
        return self._roll_back()

    def _try(self, program: Path) -> str:
        try:
            done = self.run([str(program), "--version"], TRY_TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return str(exc)
        if done.returncode != 0:
            return _last_line(done)
        if self.version not in (done.stdout or ""):
            return f"it says it is {(done.stdout or '').strip()!r}, not {self.version}"
        return ""

    def _roll_back(self) -> dict[str, Any]:
        self.run([str(self.new), "stop"], 120)
        layout = datalayout.read(self.root)["layout"]
        if layout != self.from_layout and self.state.get("snapshot"):
            aside = restore(self.root, Path(self.state["snapshot"]))
            self.state["set_aside"] = str(aside)
        if self.kept.exists() and self.old != self.new:
            _move(self.kept, self.old)
            self.new.unlink(missing_ok=True)
        _unretire(self.root)
        if self.state.get("was_running"):
            self.run([str(self.old), "start"], START_TIMEOUT_S)
        else:
            self.run([str(self.old), "--version"], TRY_TIMEOUT_S)   # re-points the entries
        self.phase("rolled-back", finished=_now())
        return self.state


def _retiring(root: Path) -> Path:
    """Where the program kept from the update before waits while this one is
    tried: deleted when the new one starts, put back when it is undone, so an
    update that fails never costs the rollback the last one left."""
    return updates_dir(root) / "retiring"


def _unretire(root: Path) -> None:
    folder = _retiring(root)
    if not folder.is_dir():
        return
    for program in folder.iterdir():
        _move(program, updates_dir(root) / "programs" / program.name)
    folder.rmdir()


def _last_line(done: subprocess.CompletedProcess[str]) -> str:
    text = ((done.stderr or "") + "\n" + (done.stdout or "")).strip().splitlines()
    return text[-1].strip() if text else f"exit status {done.returncode}"


def _place(source: Path, target: Path) -> None:
    """Copy *source* to *target* so that *target* is either absent or whole."""
    part = target.with_name(f".{target.name}.part")
    shutil.copyfile(source, part)
    os.chmod(part, 0o755)
    with open(part, "rb") as handle:
        os.fsync(handle.fileno())
    os.replace(part, target)


def _move(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(source, target)
    except OSError:                          # another filesystem
        _place(source, target)
        source.unlink()


def recover(root: Path, running: Path | None) -> str:
    """Finish or undo an apply that was cut off (a reboot mid-update). Called on
    a packaged launch when no update holds the lock. Returns what it did."""
    state = read_state(root)
    if not state or state.get("phase") in FINISHED:
        return ""
    phase = state.get("phase")
    if phase in ("checking", "downloading") or "old" not in state:
        state.update(phase="failed", error="The update was interrupted before anything "
                                           "changed; run it again to resume the download.")
        state["finished"] = _now()
        write_state(root, state)
        return str(state["error"])
    old, new, kept = Path(state["old"]), Path(state["new"]), Path(state["kept"])
    if phase in ("trying", "stopping", "snapshot"):
        for part in (updates_dir(root) / "snapshots").glob("*.part"):
            part.unlink(missing_ok=True)
        state.update(phase="failed", error="The update was interrupted before the program "
                                           "changed; nothing was changed.")
    elif running is not None and running == new and new.is_file():
        if old != new and old.exists():
            _move(old, kept)
        shutil.rmtree(_retiring(root), ignore_errors=True)
        state.update(phase="done", note="The update was interrupted after the new version "
                                        "was in place; it was finished on the next start.")
    else:
        if old != new and not old.exists() and kept.exists():
            _move(kept, old)
        if old != new and old.exists():
            new.unlink(missing_ok=True)
        _unretire(root)
        state.update(phase="rolled-back", error="The update was interrupted; the previous "
                                                "version was kept.")
    state["finished"] = _now()
    write_state(root, state)
    return str(state.get("error") or state.get("note") or "")


def running(root: Path) -> bool:
    """Whether her house is up: the supervisor's lock, the one answer (AGENTS.md)."""
    from yurios import daemon

    return daemon.running_pid(daemon.pid_path(root)) is not None


def rollback(root: Path, current: Path, *, restore_data: bool = False, run: Runner = _run,
             log: Callable[[str], None] = lambda line: None,
             is_running: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Put the previous program back (and, if asked, the data from before the update)."""
    state = read_state(root) or {}
    kept_dir = updates_dir(root) / "programs"
    previous = sorted(kept_dir.glob("*")) if kept_dir.is_dir() else []
    if not previous:
        raise UpdateError("There is no previous version to go back to.")
    program = previous[-1]
    from_layout = int(state.get("from_layout") or 1)
    now_layout = datalayout.read(root)["layout"]
    if now_layout > from_layout and not restore_data:
        raise UpdateError(
            f"Since the update her data is in a newer layout ({now_layout}) than "
            f"{program.name} reads ({from_layout}). Going back means restoring the copy of "
            f"her data from before the update, which undoes what she has done since. Run "
            f"`yurios update rollback --restore-data` to do that; the data it replaces is "
            f"set aside, not deleted.")
    was_running = (is_running or (lambda: running(root)))()
    if was_running:
        run([str(current), "stop"], 120)
    result: dict[str, Any] = {"from": current.name, "to": program.name}
    if restore_data:
        snap = Path(state["snapshot"]) if state.get("snapshot") else latest_snapshot(root)
        if snap is None or not snap.is_file():
            raise UpdateError("There is no snapshot of her data to restore.")
        result["set_aside"] = str(restore(root, snap))
        log(f"restored her data from {snap.name}")
    target_path = current.parent / program.name
    _move(program, target_path)
    _move(current, kept_dir / current.name)
    run([str(target_path), "start" if was_running else "--version"],
        START_TIMEOUT_S if was_running else TRY_TIMEOUT_S)
    write_state(root, {**state, "phase": "rolled-back", "rolled_back_to": program.name,
                       "rolled_back_to_version": version_of(program.name),
                       "error": "", "finished": _now()})
    result["program"] = str(target_path)
    return result


_VERSIONED = re.compile(r"^YuriOS-(\d[0-9A-Za-z.+]*)-")


def version_of(name: str) -> str | None:
    """The version in a release file's name (`YuriOS-<version>-<arch>.AppImage`)."""
    found = _VERSIONED.match(name)
    return found.group(1) if found else None


def in_progress(state: dict[str, Any] | None) -> bool:
    """An unfinished state whose process is still alive."""
    if not state or state.get("phase") in FINISHED:
        return False
    pid = state.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def room_needed(root: Path, artifact: Artifact) -> int:
    return snapshot_size(root) + artifact.size + SPARE_BYTES


def free_bytes(root: Path) -> int:
    return shutil.disk_usage(root).free
