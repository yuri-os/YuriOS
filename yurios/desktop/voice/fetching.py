"""Saying what a voice backend is downloading, the first time it is used (SPEC §9.9).

Kokoro's weights are ~330 MB and Whisper's ~145 MB, and both libraries fetch
them inside their own constructors without a word, so the room said "loading her
voice…" for as long as that took. A backend calls `fetch` for its large file
just before it builds: whoever is listening (`telling`) hears the bytes arrive,
and the library then finds the file already in the hub's cache.

Nothing here is needed for the voice to work. With nobody listening `fetch` does
nothing, and a fetch that fails is left for the library to retry and report.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

log = logging.getLogger("desktop.voice.fetching")

Say = Callable[[str], None]
_listener: ContextVar[Say | None] = ContextVar("voice_fetch_listener", default=None)


@contextmanager
def telling(say: Say) -> Iterator[None]:
    """Hear every `fetch` made on this thread inside the block. `say` gets a line
    to show, and "" once the download is over; it may be called from any thread."""
    token = _listener.set(say)
    try:
        yield
    finally:
        _listener.reset(token)


def fetch(repo: str | None, filename: str, what: str) -> None:
    """Bring `filename` into the hub's cache, telling the listener how far along
    it is. Never raises, and silent when the file is already there."""
    say = _listener.get()
    if say is None or not repo:
        return
    try:
        from huggingface_hub import hf_hub_download, try_to_load_from_cache
        if isinstance(try_to_load_from_cache(repo, filename), str):
            return
    except Exception:  # noqa: BLE001 — no hub, or a name it refuses: the library's to say
        return
    try:
        log.info("voice: downloading %s for the first time (%s)", what, repo)
        say(line(what, 0, 0))
        hf_hub_download(repo, filename, tqdm_class=_bar(what, say))
        log.info("voice: %s downloaded", what)
    except Exception as e:  # noqa: BLE001 — the library tries next, and its error is the one shown
        log.info("voice: could not download %s ahead of loading it (%s)", what, e)
    finally:
        say("")


def line(what: str, done: int, total: int) -> str:
    head = f"downloading {what} (first time only)"
    if total <= 0:
        return f"{head}…" if done <= 0 else f"{head}: {done / 1e6:.0f} MB"
    return f"{head}: {min(done, total) / 1e6:.0f} of {total / 1e6:.0f} MB"


def _bar(what: str, say: Say) -> type:
    """A stand-in for tqdm, for the hub's `tqdm_class`. It hears bytes received
    (`update_transfer`, xet only) and bytes written (`update`); whichever is
    further along is the truth, as in `providers/gguf._progress_bar`."""

    class Bar:
        def __init__(self, *args, total=None, initial=0, **kwargs):
            self.total, self.n, self.received = int(total or 0), int(initial or 0), 0

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            pass

        def _tell(self) -> None:
            say(line(what, max(self.n, self.received), int(self.total or 0)))

        def update(self, n=1) -> None:
            self.n += int(n or 0)
            self._tell()

        def update_transfer(self, n=1) -> None:
            self.received += int(n or 0)
            self._tell()

        def set_postfix_str(self, *args, **kwargs) -> None:
            pass

        set_transfer_postfix_str = set_postfix_str
        set_description_str = set_postfix_str

        def refresh(self, *args, **kwargs) -> None:
            pass

        def close(self) -> None:
            pass

    return Bar
