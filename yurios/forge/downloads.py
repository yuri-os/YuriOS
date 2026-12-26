"""Checkpoints on the disk: the folder, and the downloads into it (SPEC §11.5.4,
§11.5.8).

A file is fetched on a daemon thread, not the event loop — the host is one
process holding every character's room, and a 7 GB stream is minutes of I/O —
into `<name>.part`, resumed from where it stopped if the server dies under it,
and only renamed once complete. Then its header is checked
(`sniff.verify_local_checkpoint`), which settles what the listing could only guess.

Where a file comes from is an `Origin`: which address it may start at, which
hosts may be sent the key, and what a refusal there means. The key is read by the
caller and passed in; nothing here reads `.env` or logs a header that carries it.
"""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import shutil
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urljoin, urlsplit

import httpx

from yurios.forge.backends.sniff import read_safetensors_header, verify_local_checkpoint

log = logging.getLogger("forge.downloads")

CHUNK = 1 << 20

#: Tests replace this with an httpx.MockTransport; None is the network.
TRANSPORT: Optional[httpx.BaseTransport] = None


class Refused(Exception):
    """A download that won't happen, in words for the page."""


@dataclass(frozen=True)
class Origin:
    """A site checkpoints come from, as a download sees it."""
    key: str                                         # what a card's `origin` says
    label: str
    site: str                                        # where its download addresses start
    takes_key: Callable[[str], bool]                 # may this host be sent the key?
    refusal: Callable[[httpx.Response], str]         # why it answered 401 or 403


#: No site at all: nothing is ever sent a key.
NOWHERE = Origin("", "the site", "", lambda host: False, lambda response: "refused")


def why(exc: BaseException, label: str) -> str:
    """A failed request to `label`, in one line."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return f"{label} refused the request ({code}): check the API key"
        if code == 429:
            return f"{label} has had enough requests for now: try again in a few minutes"
        return f"{label} answered {code}"
    if isinstance(exc, httpx.TimeoutException):
        return f"{label} didn't answer in time"
    if isinstance(exc, httpx.HTTPError):
        return f"couldn't reach {label} ({exc.__class__.__name__})"
    return str(exc) or exc.__class__.__name__


# --- where a download may go ---------------------------------------------------------

_MAX_REDIRECTS = 8
#: Hard upper ceiling on a single downloaded checkpoint stream (25 GiB).
MAX_DOWNLOAD_BYTES = 25 * 1024**3
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_IPV4_COMPAT = ipaddress.ip_network("::/96")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _is_public_ip(raw: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_public_ip(str(ip.ipv4_mapped))
        if ip in _IPV4_COMPAT or ip in _NAT64:
            return False
    elif ip in _CGNAT:
        return False
    return ip.is_global


def validate_https_url(url: str, *, resolve_dns: bool = False) -> str:
    """Ensure a download, redirect or preview URL is clean https:// to a public host."""
    text = (url or "").strip()
    if not text or any(ch.isspace() or ch in "\"'<>\\" for ch in text):
        raise Refused("that is not a valid download address")
    parts = urlsplit(text)
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise Refused("the download redirected off HTTPS")
    if parts.username is not None or parts.password is not None:
        raise Refused("a download address may not contain credentials")
    host = parts.hostname.rstrip(".")
    # Always reject literal private/loopback/reserved IP addresses.
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if resolve_dns:
            try:
                infos = socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
            except OSError as exc:
                raise Refused(f"couldn't resolve download host {host}") from exc
            ips = {str(info[4][0]) for info in infos if info[4]}
            if not ips or not all(_is_public_ip(ip) for ip in ips):
                raise Refused("the download redirected to a non-public address")
    else:
        if not _is_public_ip(host):
            raise Refused("the download redirected to a non-public address")
    return text


# --- what is already on this machine -------------------------------------------------

PART = ".part"


def safe_name(name: str) -> str:
    """A listed file name as a file in the checkpoint folder, or "" when it
    isn't one: no folders, no hidden files, only .safetensors."""
    name = str(name or "").strip()
    if not name or name != Path(name).name or name.startswith(".") \
            or not name.endswith(".safetensors"):
        return ""
    return name


def scan_folder(folder: Path) -> dict:
    """The checkpoints in `folder` with their verdicts, and any partial
    downloads. Headers only — this is cheap, but still disk: run it off-loop."""
    files, partial = [], {}
    try:
        entries = sorted(Path(folder).iterdir())
    except OSError:
        entries = []
    for entry in entries:
        try:
            if not entry.is_file():
                continue
            if entry.name.endswith(".safetensors" + PART):
                partial[entry.name[: -len(PART)]] = entry.stat().st_size
            elif entry.name.endswith(".safetensors"):
                verdict = verify_local_checkpoint(entry)
                files.append({"file": entry.name, "size_bytes": entry.stat().st_size,
                              "architecture": verdict.architecture,
                              "status": verdict.status, "note": verdict.note,
                              "title": _title(entry)})
        except OSError:
            continue
    return {"files": files, "partial": partial}


def free_space(folder: Path) -> Optional[int]:
    """Free bytes on the disk `folder` is on, or will be once it exists."""
    for place in (Path(folder), *Path(folder).parents):
        try:
            return shutil.disk_usage(place).free
        except OSError:
            continue
    return None


def _title(path: Path) -> str:
    meta = read_safetensors_header(path).get("__metadata__", {}) or {}
    return str(meta.get("modelspec.title") or "")


# --- downloads ------------------------------------------------------------------------

@dataclass
class Job:
    version_id: int | str
    file: str
    folder: Path
    url: str
    total: int = 0
    done: int = 0
    state: str = "queued"     # queued | downloading | done | failed | cancelled
    error: str = ""
    verdict: Optional[dict] = None
    speed: float = 0.0        # bytes/second, smoothed
    cancel: threading.Event = field(default_factory=threading.Event)
    discard: bool = False
    origin: Origin = NOWHERE
    sha256: str = ""          # what the file must hash to, when the source says

    @property
    def active(self) -> bool:
        return self.state in ("queued", "downloading")

    def as_dict(self) -> dict:
        return {"version_id": self.version_id, "file": self.file, "total": self.total,
                "done": self.done, "state": self.state, "error": self.error,
                "verdict": self.verdict, "speed": round(self.speed)}


class Downloads:
    """Every download this process has started, by file name — the one thing
    two downloads must never share, since it is the `.part` both would write.
    Two files of one version (its fp16 and its fp32) are two downloads."""

    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [job.as_dict() for job in self.jobs.values()]

    def start(self, card: dict, folder: Path, api_key: str, origin: Origin) -> Job:
        """Begin fetching one card's file from `origin` into `folder`. Raises ValueError for
        a card that can't be fetched and FileExistsError for a file that is
        already there."""
        name = safe_name(card.get("file", ""))
        url = str(card.get("download_url") or "")
        if not name:
            raise ValueError("that listing has no .safetensors file to download")
        if not url.startswith(origin.site):
            raise ValueError(f"that listing has no {origin.label} download address")
        if (Path(folder) / name).exists():
            raise FileExistsError(name)
        version_id = card["version_id"]
        with self._lock:
            running = self.jobs.get(name)
            if running and running.active:
                if running.version_id != version_id:
                    raise ValueError(f"{name} is already downloading for another listing")
                return running
            job = Job(version_id=version_id, file=name, folder=Path(folder), url=url,
                      total=int(card.get("size_bytes") or 0), origin=origin,
                      sha256=str(card.get("sha256") or "").lower())
            self.jobs[name] = job
        threading.Thread(target=self._run, args=(job, api_key), daemon=True,
                         name=f"checkpoint-{version_id}").start()
        return job

    def cancel(self, file: str) -> bool:
        job = self.jobs.get(file)
        if job is None or not job.active:
            return False
        job.discard = True
        job.cancel.set()
        return True

    def delete(self, file: str, folder: Path) -> int:
        """Take one checkpoint, and any partial download of it, off the disk,
        and say how many bytes that was. Raises ValueError while it is still
        downloading and FileNotFoundError when there is nothing by that name."""
        with self._lock:
            job = self.jobs.get(file)
            if job is not None and job.active:
                raise ValueError(f"{file} is still downloading: cancel it first")
            self.jobs.pop(file, None)      # a finished or failed one is history now
        freed, found = 0, False
        for path in (Path(folder) / file, Path(folder) / (file + PART)):
            try:
                size = path.lstat().st_size          # a link frees only itself
                path.unlink()
            except FileNotFoundError:
                continue
            freed, found = freed + size, True
        if not found:
            raise FileNotFoundError(file)
        log.info("checkpoints: deleted %s (%s)", file, gb(freed))
        return freed

    def stop_all(self) -> None:
        """Server going down: stop every stream, keep every .part to resume."""
        for job in list(self.jobs.values()):
            job.cancel.set()

    def _promised(self, job: Job) -> int:
        """What the other downloads into the same folder have still to write:
        free space they will fill, which this one can't count on."""
        with self._lock:
            return sum(max(0, other.total - other.done) for other in self.jobs.values()
                       if other is not job and other.active and other.folder == job.folder)

    # -- the worker thread --

    def _run(self, job: Job, api_key: str) -> None:
        target = job.folder / job.file
        part = job.folder / (job.file + PART)
        try:
            job.folder.mkdir(parents=True, exist_ok=True)
            have = part.stat().st_size if part.exists() else 0
            free = shutil.disk_usage(job.folder).free
            promised = self._promised(job)
            if job.total and job.total - have > free - promised:
                raise Refused(f"needs {gb(job.total - have)} free in {job.folder}, and "
                               f"there is {gb(free)}" + (f", {gb(promised)} of it still to be "
                               f"written by the downloads already running" if promised else ""))
            self._stream(job, part, have, api_key)
            if job.cancel.is_set():
                self._cancelled(job, part)
                return
            part.replace(target)
            verdict = verify_local_checkpoint(target)
            job.verdict = {"architecture": verdict.architecture, "status": verdict.status,
                           "note": verdict.note}
            job.state = "done"
            log.info("checkpoints: downloaded %s (%s, %s)", job.file, verdict.architecture,
                     verdict.status)
        except (Refused, httpx.HTTPError, OSError) as exc:
            # A connection that drops while you cancel is still a cancel: called
            # a failure, it would keep the partial file you asked to be rid of.
            if job.cancel.is_set():
                self._cancelled(job, part)
                return
            if isinstance(exc, Refused):
                job.state, job.error = "failed", str(exc)
                return
            job.state, job.error = "failed", why(exc, job.origin.label) if isinstance(exc, httpx.HTTPError) \
                else f"couldn't write the file: {exc.strerror or exc}"
            log.warning("checkpoints: %s failed: %s", job.file, job.error)

    @staticmethod
    def _cancelled(job: Job, part: Path) -> None:
        """Stopped by you (`discard`) or by the server going down, which keeps
        the partial file to resume. The file goes before the job stops being
        active, so a new download of it can't start on what is being deleted."""
        if job.discard:
            try:
                part.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("checkpoints: couldn't delete %s: %s", part.name, exc)
        job.state = "cancelled"

    def _stream(self, job: Job, part: Path, have: int, api_key: str) -> None:
        resolve_dns = TRANSPORT is None
        label = job.origin.label
        current_url = validate_https_url(job.url, resolve_dns=resolve_dns)
        timeout = httpx.Timeout(30.0, read=120.0)
        digest = hashlib.sha256()
        with httpx.Client(follow_redirects=False, timeout=timeout, transport=TRANSPORT) as client:
            for _hop in range(_MAX_REDIRECTS + 1):
                host = (urlsplit(current_url).hostname or "").lower().rstrip(".")
                headers: dict[str, str] = {}
                if api_key and job.origin.takes_key(host):
                    headers["Authorization"] = f"Bearer {api_key}"
                if have:
                    headers["Range"] = f"bytes={have}-"
                with client.stream("GET", current_url, headers=headers) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location", "")
                        if not location:
                            raise Refused(f"{label} sent a redirect without a destination")
                        current_url = validate_https_url(
                            urljoin(current_url, location), resolve_dns=resolve_dns)
                        continue
                    if response.status_code == 416 and have:
                        job.done = job.total = have        # it was already all there
                        self._read_back(job, part, digest)
                        break
                    if response.status_code in (401, 403):
                        raise Refused(job.origin.refusal(response))
                    response.raise_for_status()
                    if "text/html" in response.headers.get("content-type", ""):
                        raise Refused(f"{label} sent a web page instead of the file: the API "
                                      "key is probably missing or wrong")
                    resumed = response.status_code == 206
                    if not resumed:
                        have = 0
                    length = int(response.headers.get("content-length") or 0)
                    if length:
                        if have + length > MAX_DOWNLOAD_BYTES:
                            raise Refused(
                                f"download exceeds maximum size limit ({gb(MAX_DOWNLOAD_BYTES)})")
                        job.total = have + length
                    job.done, job.state = have, "downloading"
                    if resumed:
                        self._read_back(job, part, digest)
                    mark, mark_done = time.monotonic(), have
                    with part.open("ab" if resumed else "wb") as out:
                        for chunk in response.iter_bytes(CHUNK):
                            if job.cancel.is_set():
                                return
                            if job.done + len(chunk) > MAX_DOWNLOAD_BYTES:
                                raise Refused(
                                    f"download exceeded maximum size limit ({gb(MAX_DOWNLOAD_BYTES)})")
                            out.write(chunk)
                            if job.sha256:
                                digest.update(chunk)
                            job.done += len(chunk)
                            now = time.monotonic()
                            if now - mark >= 1.0:
                                rate = (job.done - mark_done) / (now - mark)
                                job.speed = rate if not job.speed else 0.7 * job.speed + 0.3 * rate
                                mark, mark_done = now, job.done
                    break
            else:
                raise Refused(f"{label} download exceeded redirect limit")
        if job.cancel.is_set():
            return
        if job.total and job.done < job.total:
            raise Refused(f"the download stopped at {gb(job.done)} of {gb(job.total)}; "
                          f"start it again to resume")
        if job.sha256 and digest.hexdigest() != job.sha256:
            # Resuming would only build on whatever is wrong with it.
            part.unlink(missing_ok=True)
            raise Refused(f"what arrived isn't the file {label} lists (its SHA-256 is "
                          f"different), so it was deleted. Start it again")

    @staticmethod
    def _read_back(job: Job, part: Path, digest) -> None:
        """Hash what an earlier download left, so the whole file is checked."""
        if not job.sha256:
            return
        with part.open("rb") as kept:
            while chunk := kept.read(CHUNK):
                if job.cancel.is_set():
                    return
                digest.update(chunk)


def gb(n: int) -> str:
    return f"{n / 1e9:.1f} GB"
