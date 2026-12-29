"""The reading desk (SPEC §7.7) — her web hands, realised host-side.

`research` is the second tool to learn §7.6's lesson, and it learns it harder
than the camera did. A render is one slow call; this is a search, then several
fetches, then an embedding pass per page — twenty seconds on a good day, and
`TOOL_TIMEOUT_S` is ten. So the MCP server answers `{"status": "started"}` and
the actual going-and-finding-out happens here, off-turn, exactly the way a
selfie renders (world/selfies.py — this file is deliberately its sibling, down
to the callables it's handed).

Every page read — by `research`, or by a plain `read_page` she made herself — is
kept with its source URL in the §20 KnowledgeStore. Raw pages remain there for
verification, while §20.2 keeps their chunks out of ordinary prompt retrieval.
The curated page a DREAM research job writes is what enters that prompt slot.

The store is reached through a **getter**, not a reference, because it belongs
to the MindLoop (mind/loop.py) — built after the tools are wired, and not built
at all with `MIND_ENABLED=false` or no model chosen. Mindless, she still
searches, still reads, still tells you what she found; the reading just isn't
kept, and the message says so rather than pretending.
"""
from __future__ import annotations

from yurios import activity

import asyncio
import hashlib
import logging
import re
from pathlib import Path
from typing import Awaitable, Callable, Optional

from ..kernel.clock import Clock

log = logging.getLogger("world.research")

#: How many pages are fetched at once. Small on purpose: this is somebody's
#: home connection and somebody else's web server, and a research run is never
#: the urgent thing happening on either.
FETCH_CONCURRENCY = 2

#: The announce cue (§8.3), spoken only if she's free — a drop is fine, because
#: the summary itself already landed in the chat.
ANNOUNCE_CUE = (
    "((You've finished reading up on {topic} — {count} page(s), and it's in "
    "the chat now. Say one short line about what you found, nothing else.))")

#: Why a run shelved a fetched page held instead of reading it (`held_by` on the
#: page's entry), as the summary says it. Only these count as "held" there: a
#: page whose read was stopped mid-way is also held, but it was read in part,
#: it is already listed, and the stop was somebody else's (SPEC §7.7).
HELD_BECAUSE = {
    "ceiling": "reading {it} would exceed this run's model-call ceiling",
    "unpriced": "I couldn't estimate what reading {it} would cost",
}


#: A topic longer than this many words is a sentence, not a query (§7.7). Her
#: topic is "the whole thing you want to know, in one line" — on 5 Dec that was
#: "YuriOS / YuriCore-9B — does the model and software actually exist:
#: huggingface.co/… and github.com/…, and what they do", sent to SearXNG as
#: written, and nothing came back. Up to this length it goes as she wrote it.
MAX_QUERY_WORDS = 10

#: How many words a query cut down to its subject keeps.
MAX_KEYWORDS = 6

#: At most this many searches per run: the topic as written (when it is short
#: enough), its keywords, the subject before its first clause break.
MAX_QUERIES = 3

#: Words that carry the asking, not the subject. Small on purpose: a word left
#: in costs a little precision, a word wrongly taken out costs the subject.
_ASKING = frozenset("""
a an the and or but if of to in on at by for from with about into onto as is
are was were be been being do does did done can could should would will may
might must shall it its this that these those there here what which who whom
whose why how when where whether actually really just also very please tell me
my i you your we our they them their he she his her find out look up read
learn know want need current currently state latest anything something
everything exist exists existing see check open visit
""".split())

#: File/tech extensions that are not valid DNS TLDs, so slash-joined terms like
#: `Node.js/Express` or `index.html/section` are not mistaken for URLs.
_NON_TLD = frozenset("""
js ts jsx tsx mjs cjs rb cpp hpp cxx hxx kt kts cs vb go swift java class php
html htm css scss sass less json jsonl yaml yml toml ini cfg conf xml csv tsv
sql txt rtf doc docx xls xlsx ppt pptx pdf png jpg jpeg webp gif bmp ico svg
mp3 mp4 wav ogg flac mkv mov avi webm zip tar gz bz2 xz rar exe dll so dylib
whl deb rpm dmg pkg apk iso env log bak tmp lock vrm glb gltf fbx obj gguf
safetensors ckpt pt pth onnx gd tscn tres mdx rst
""".split())

#: An address she named in the topic: with a scheme, starting `www.`, or a bare
#: host with a path (`github.com/yuri-os/YuriOS`). A bare `node.js` is a word,
#: not a page, so a host alone is not taken. Brackets are let in here and
#: balanced in `_named_spans`: `wiki/Python_(programming_language)` is one
#: address, and `(see https://x.org/a)` is an address inside a sentence's.
_NAMED = re.compile(
    r"(?:https?://|www\.)[^\s<>\"'`“”‘’]+"
    r"|(?<![\w@/.])(?:[a-z0-9-]+\.)+[a-z]{2,}/[^\s<>\"'`“”‘’]*", re.I)

#: The prose punctuation an address can be followed by, and the closing
#: brackets that belong to it only when it opened them.
_TRAILING = ".,;:!?'\"”’"
_CLOSERS = {")": "(", "]": "[", "}": "{"}

#: Where a topic's first clause ends: a dash set off by spaces, a colon, a
#: semicolon, a question mark.
_CLAUSE = re.compile(r"\s[—–-]\s|[—–:;?]")


def _valid_named(raw: str) -> bool:
    """Reject degenerate or non-URL spans left after punctuation trimming."""
    has_scheme = bool(re.match(r"https?://", raw, re.I))
    is_www = raw.lower().startswith("www.")
    rest = re.sub(r"^https?://", "", raw, flags=re.I)
    host = re.split(r"[/?#]", rest, maxsplit=1)[0]
    host = re.sub(r":\d+$", "", host)
    labels = host.split(".")
    if len(labels) < 2 or any(not part for part in labels):
        return False
    tld = labels[-1]
    if not re.fullmatch(r"[a-zA-Z]{2,}", tld):
        return False
    if not has_scheme and not is_www:
        if not tld.islower() or tld in _NON_TLD:
            return False
    return True


def _named_spans(topic: str) -> list[tuple[int, int]]:
    """Where each address in a topic starts and ends (§7.7).

    A trailing full stop, comma or quote belongs to the sentence, and so does
    a closing bracket the address did not open — but a balanced one is part
    of it. The same spans are fetched and taken out of the search queries, so
    nothing is read as half an address and searched for as the other half.
    """
    spans: list[tuple[int, int]] = []
    for m in _NAMED.finditer(topic or ""):
        start, end = m.start(), m.end()
        while end > start:
            last = topic[end - 1]
            if last in _TRAILING:
                end -= 1
            elif last in _CLOSERS and (topic.count(_CLOSERS[last], start, end)
                                       < topic.count(last, start, end)):
                end -= 1
            else:
                break
        if end > start and _valid_named(topic[start:end]):
            spans.append((start, end))
    return spans


def named_pages(topic: str) -> list[str]:
    """The pages a topic names outright, as fetchable URLs, in order (§7.7).

    She named what to read; searching for it instead is a second chance to
    miss it.
    """
    out: list[str] = []
    for start, end in _named_spans(topic or ""):
        url = topic[start:end]
        if not re.match(r"https?://", url, re.I):
            url = "https://" + url
        if url not in out:
            out.append(url)
    return out


def _without_named(topic: str) -> str:
    """The topic with its addresses taken out — and a bracket pair left empty
    by one, so `(https://x.org/a)` does not search for `( )`."""
    topic = topic or ""
    kept, at = [], 0
    for start, end in _named_spans(topic):
        kept.append(topic[at:start])
        at = end
    kept.append(topic[at:])
    text = " ".join(" ".join(kept).split())
    return " ".join(re.sub(r"\(\s*\)|\[\s*\]|\{\s*\}", " ", text).split())


def _words(text: str) -> list[str]:
    return re.findall(r"[^\s/—–:;,()\[\]{}\"“”‘’?!.]+(?:\.[^\s/—–:;,()\[\]{}\"“”‘’?!.]+)*",
                      text)


def _asking(word: str) -> bool:
    """Is this word part of the asking? `what's` is `what`; `empire's` is not."""
    base = word.lower().replace("’", "'").strip("'")
    base = base[:-2] if base.endswith("'s") else base
    return base in _ASKING or base in ("whats", "hows", "whos")


def _keywords(text: str) -> str:
    kept = [w for w in _words(text) if not _asking(w)]
    return " ".join(kept[:MAX_KEYWORDS])


def search_queries(topic: str) -> list[str]:
    """What a run searches for, in the order it tries them (§7.7).

    The topic as she wrote it, when it is short enough to be a query; then its
    subject words, the asking taken out; then the subject of its first clause.
    Addresses are left out of every one — they are read, not searched for.

    The stopword filter is for the fallbacks only. A short topic is searched
    as written even when every word is one the filter knows — `The Who` is a
    band, not two words of asking. Only a topic that named an address can be
    left with nothing but the asking ("read <link> for me"), and that one is
    no query at all.
    """
    named = bool(_named_spans(topic or ""))
    text = _without_named(topic)
    words = _words(text)
    first = _CLAUSE.split(text, maxsplit=1)[0]
    plain = text.strip(" -—–:;,.")
    subject = any(not _asking(w) for w in words)
    candidates = [plain if (subject or not named) and len(words) <= MAX_QUERY_WORDS
                  else "",
                  _keywords(text), _keywords(first)]
    out: list[str] = []
    for q in candidates:
        q = q.strip()
        if q and q.lower() not in (o.lower() for o in out):
            out.append(q)
    return out[:MAX_QUERIES]


#: A failure's words, as far as they go into the chat, the run record and the
#: completion (§7.7): enough to name the engines and why, not a traceback.
DIAGNOSTIC_CHARS = 300


def diagnostic(error: BaseException) -> str:
    """What went wrong, in the provider's own words, bounded (§7.7).

    The class name alone — "RuntimeError" — was all a SearXNG refusal naming
    DuckDuckGo and its CAPTCHA came to in the chat.
    """
    said = " ".join(str(error).split())
    if not said:
        return type(error).__name__
    if len(said) > DIAGNOSTIC_CHARS:
        said = said[:DIAGNOSTIC_CHARS - 1].rstrip() + "…"
    return said


def left_out_line(urls: list[str], depth: int) -> str:
    """The named pages a run had no room for, by address (§7.7)."""
    noun = "page" if depth == 1 else "pages"
    return (f"(you named {len(urls)} more than this run's {depth} {noun} — "
            f"not read: {', '.join(urls)})")


#: How much of each page the mind is handed for the telling (§7.7): enough to
#: say what the reading found, small enough that a signal stays a signal.
FOUND_PAGES = 4
FOUND_CHARS = 700


def found_excerpts(pages: list[dict]) -> list[dict]:
    """Title, url and the opening of each page read — what the telling rests on."""
    out = []
    for p in pages[:FOUND_PAGES]:
        text = " ".join(str(p.get("text") or "").split())
        if len(text) > FOUND_CHARS:
            text = text[:FOUND_CHARS].rsplit(" ", 1)[0] + " …"
        out.append({"title": str(p.get("title") or p.get("url") or ""),
                    "url": str(p.get("url") or ""), "excerpt": text})
    return out


def _to_vault(contract: dict) -> bool:
    """Does this run's product land in the Vault rather than in the chat?

    The stamp is `_deliver: "vault"`, put on the contract by whoever built it
    (SPEC §18, principle 8). A conversational `research` has no stamp and keeps
    the shipped behaviour exactly: the summary lands in the chat the sentence
    came from, because somebody asked and is waiting. The mind stamps every
    contract it builds, because nobody is.
    """
    return str(contract.get("_deliver") or "") == "vault"


def _slug(text: str) -> str:
    """A filename that is still recognisable as the thing it came from — the
    shelf is a directory a human opens, so `web-tea-ceremony-1723.md` beats a
    hash even though a hash would collide less."""
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:48] or "page"


def _doc_name(page: dict) -> str:
    """A stable name for a page's slot on the shelf.

    The old scheme suffixed the wall-clock second (`web-x-{now()}.md`), so
    reading the same URL on two research runs — or once via `research` and
    once via a plain `read_page` — filed it twice under two different names.
    Keying on the URL instead means a re-read lands on the same doc name, and
    `KnowledgeStore.ingest`'s "re-ingest replaces" rule (mind/knowledge.py)
    does the deduplication: same doc, chunks refreshed, no pileup.
    """
    url = page.get("url") or ""
    return f"web-{_slug(page.get('title') or url)}-{shelf_digest(url)}.md"


def shelf_digest(url: str) -> str:
    """The URL's part of a shelved page's name — all a reader needs to find the
    page again from its address alone, since the slug half is the title's."""
    return hashlib.sha1((url or "").encode("utf-8")).hexdigest()[:10]


def shelved_path(root: Path, url: str) -> Path | None:
    """Where a page she read sits on the shelf, found by its address alone —
    or None: read without being kept, or never read."""
    if not url or not root.is_dir():
        return None
    found = sorted(root.glob(f"web-*-{shelf_digest(url)}.md"))
    return found[0] if found else None


#: `as_document`'s header, read back.
_SHELVED = re.compile(r"# (?P<title>[^\n]*)\n\nSource: (?P<url>[^\n]*)\n"
                      r"Retrieved: (?P<retrieved>[^\n]*)\n\n(?P<text>.*)", re.DOTALL)


def shelved_page(root: Path, url: str) -> dict | None:
    """The page as she kept it — `url`, `title`, `retrieved`, `text` — or None.

    Blocking: it reads a file. A document whose header is not `as_document`'s
    is still the page, with its address as its title and no date."""
    path = shelved_path(root, url)
    if path is None:
        return None
    try:
        doc = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    head = _SHELVED.match(doc)
    if head is None:
        return {"url": url, "title": url, "retrieved": "", "text": doc.strip()}
    return {"url": head["url"].strip() or url, "title": head["title"].strip() or url,
            "retrieved": head["retrieved"].strip(), "text": head["text"].strip()}


def as_document(page: dict, *, retrieved: str) -> str:
    """One fetched page, as a source document for the shelf.

    The header is the whole point of writing it this way: `KnowledgeStore`
    citations are `doc (chars a-b)`, which tells you *which file* and *where in
    it* but nothing about where the file came from. A page whose first lines say
    so is a citation that survives the round trip back to a URL.
    """
    return (f"# {page.get('title') or page.get('url')}\n\n"
            f"Source: {page.get('url')}\n"
            f"Retrieved: {retrieved}\n\n"
            f"{page.get('text') or ''}\n")


class Researcher:
    """Owns the reading tasks. `start()` is the §7.5 host-side realisation."""

    #: Finished runs kept for the panel, so "what did that cost?" survives the
    #: end of the run that answers it.
    KEEP_RUNS = 8

    activity_cfg: object | None = None

    def __init__(self, search, fetcher, *, clock: Clock,
                 post: Callable[..., dict],
                 speak: Callable[[str], Awaitable[bool]],
                 max_calls: int = 100,
                 knowledge: Optional[Callable[[], object]] = None,
                 notify: Optional[Callable[[str, dict], None]] = None,
                 signal: Optional[Callable[..., object]] = None,
                 after_turn: Optional[Callable[[], Awaitable[object]]] = None):
        self.search = search
        self.fetcher = fetcher
        self.clock = clock
        self.post = post                       # Runtime.post_message
        self.speak = speak                     # Runtime.speak_ambient (§8.4)
        self.max_calls = max(0, max_calls)      # §7.7, per-run estimated ceiling
        self.knowledge = knowledge             # () -> KnowledgeStore | None
        self.notify = notify                   # EventHub.publish, when hosted
        # SignalBus.post — the return path for work the loop dispatched (§16).
        # `research_status` on the hub is for a page that is *watching*; this is
        # for the mind, which is not, and which has a goal sitting in `waiting`
        # until this fires. Nullable: a runtime with no bus (tests) still reads.
        self.signal = signal
        # Resolves once no turn is in flight (`Runtime.wait_no_turn`). A run
        # is started from inside a turn, and a search that comes back empty in
        # a second posted its line above the reply that said it was running.
        self.after_turn = after_turn
        self._tasks: set[asyncio.Task] = set()
        #: id -> the record the inner-life panel reads (§24.3). Ordered, and
        #: trimmed to the last few finished runs.
        self._runs: dict[str, dict] = {}

    # ------------------------------------------------------------- the shelf

    def _store(self):
        """The KnowledgeStore, or None. Never raises — a mindless runtime is an
        ordinary configuration, not a failure to report."""
        if self.knowledge is None:
            return None
        try:
            return self.knowledge()
        except Exception:
            log.exception("research: couldn't reach the knowledge shelf")
            return None

    def research_note(self, job: str) -> str:
        """The current curated page for a recurring research job (SPEC §21.2a)."""
        store = self._store()
        if store is None:
            return ""
        path = store.reference / f"research-{_slug(job)}.md"
        try:
            return path.read_text(encoding="utf-8") if path.is_file() else ""
        except OSError:
            log.warning("research: couldn't read topic page for %s", job,
                        exc_info=True)
            return ""

    async def publish_research_note(self, job: str, text: str) -> str:
        """Replace a job's topic page and wait until it is retrievable."""
        store = self._store()
        if store is None:
            return ""
        name = f"research-{_slug(job)}.md"
        try:
            return (await store.ingest(name, text)).doc
        except Exception:
            log.warning("research: couldn't index topic page for %s", job,
                        exc_info=True)
            return ""

    def _price(self, entry: dict, page: dict) -> int | None:
        """What reading this page is going to cost, in model calls, before any
        of them are made. No store means no model calls; an unpriceable page
        cannot be admitted under a model-call ceiling."""
        store = self._store()
        if store is None:
            return 0
        try:
            est = store.estimate(as_document(page, retrieved=self._stamp()),
                                 name=_doc_name(page))
            entry["calls"] = est["calls"]
            entry["passages"] = est["passages"]
            entry["digested"] = est["digested"]
            return max(0, int(est["calls"]))
        except Exception:  # noqa: BLE001 — a price tag is not worth a traceback
            log.debug("research: couldn't price %s", page.get("url"),
                      exc_info=True)
            return None

    def _park(self, page: dict, *,
              reason: str = "you stopped it before she read it") -> str:
        """Shelve a fetched page without reading it (KnowledgeStore.park)."""
        store = self._store()
        if store is None:
            return ""
        try:
            return store.park(_doc_name(page),
                              as_document(page, retrieved=self._stamp()),
                              reason=reason)
        except Exception:  # noqa: BLE001
            log.warning("research: couldn't park %s", page.get("url"),
                        exc_info=True)
            return ""

    def _page_state(self, doc: str) -> str:
        """Did that page's reading finish, or did it end up held?"""
        store = self._store()
        if not doc or store is None:
            return "unshelved"
        try:
            if any(h["doc"] == doc for h in store.holds()):
                return "held"
        except Exception:  # noqa: BLE001
            pass
        return "read"

    async def _shelve(self, page: dict) -> str:
        """Ingest one page. Returns the doc name, or "" if it wasn't kept."""
        store = self._store()
        if store is None:
            return ""
        retrieved = self._stamp()
        name = _doc_name(page)
        try:
            result = await store.ingest(name, as_document(page, retrieved=retrieved))
        except Exception:
            # No embedder backend, a mangled page, a full disk. §20.1's rule for
            # a doc that won't ingest: one loud warning, and the rest of the run
            # carries on — she still read it, she just didn't file it.
            log.warning("research: couldn't shelve %s", page.get("url"),
                        exc_info=True)
            return ""
        return result.doc

    async def archive_source(self, page: dict) -> str:
        """Keep a DREAM research source without adding retrieval chunks."""
        store = self._store()
        if store is None:
            return ""
        try:
            return await store.archive_source(
                _doc_name(page), as_document(page, retrieved=self._stamp()))
        except Exception:
            log.warning("research: couldn't archive %s", page.get("url"),
                        exc_info=True)
            return ""

    def _stamp(self) -> str:
        import datetime
        return datetime.datetime.fromtimestamp(
            self.clock.now()).isoformat(timespec="seconds")

    def shelve(self, page: dict) -> None:
        """Fire-and-forget ingestion for a page she read herself (`read_page`).

        Called from `ToolBrain._realise`, which is synchronous and is running
        inside a turn that is still streaming — so this must never be awaited
        there. The turn says what the page said; the filing happens behind it.
        """
        if not (page.get("text") or "").strip():
            return
        task = asyncio.create_task(self._shelve_one(page), name="shelve-page")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _shelve_one(self, page: dict) -> None:
        doc = await self._shelve(page)
        if doc:
            log.info("research: shelved %s as %s", page.get("url"), doc)

    # ------------------------------------------------- research, start-don't-await

    def start(self, contract: dict) -> None:
        """Spawn one research run from the tool's validated contract. Never
        blocks, never raises — the turn that asked is already moving on."""
        run_id = str(contract.get("id") or "?")
        self._runs[run_id] = {
            "id": run_id, "topic": str(contract.get("topic") or ""),
            "depth": int(contract.get("depth") or 3),
            "stage": "searching", "started_at": self.clock.now(),
            "pages": [], "stopped": False, "corr_id": contract.get("_corr_id"),
            "max_calls": self.max_calls, "budget_calls": 0}
        self._trim()
        task = asyncio.create_task(self._job(dict(contract)),
                                   name=f"research-{run_id}")
        self._tasks.add(task)
        self._status(contract, "started")
        task.add_done_callback(self._tasks.discard)

    def _trim(self) -> None:
        finished = [k for k, r in self._runs.items()
                    if r["stage"] in ("done", "error", "stopped")]
        for k in finished[: max(0, len(finished) - self.KEEP_RUNS)]:
            self._runs.pop(k, None)

    def _status(self, contract: dict, state: str) -> None:
        run = self._runs.get(str(contract.get("id", "")))
        if run is not None and state in ("done", "error", "stopped"):
            run["stage"] = state
            run["ended_at"] = self.clock.now()
            self._trim()
        if self.notify is None:
            return
        event = {"id": str(contract.get("id", "")), "state": state,
                 "topic": contract.get("topic", "")}
        if contract.get("_client_id"):
            event["client_id"] = contract["_client_id"]
        self.notify("research_status", event)

    # ------------------------------------------------ watching it, stopping it

    def runs(self) -> list[dict]:
        """Every run this process knows about, newest last — the panel's list.

        `calls` is the estimated cost admitted to this run. Individual page
        estimates remain visible even when a page is held: a search result is
        only a URL, and its length is unknown until the fetch finishes.
        """
        out = []
        for run in self._runs.values():
            pages = run["pages"]
            row = dict(run)
            row["pages"] = list(pages)
            row["calls"] = run["budget_calls"]
            row["read"] = sum(1 for p in pages if p.get("state") == "read")
            row["elapsed_s"] = round(
                (run.get("ended_at") or self.clock.now()) - run["started_at"], 1)
            out.append(row)
        return out

    def stop(self, run_id: str) -> bool:
        """Stop a run: no more fetching, no more reading, nothing lost.

        Not a task cancellation. A run is mostly spent *inside* one long
        `KnowledgeStore.ingest`, and killing that mid-call would throw away the
        passages already paid for and leave the doc claimed by a reader that no
        longer exists. So this raises a flag the run itself honours: the store
        stops after the section it's on and parks the rest (`hold`), pages
        fetched but not yet read are shelved held rather than dropped, and the
        run winds down through its ordinary ending.
        """
        run = self._runs.get(str(run_id))
        if run is None or run["stage"] in ("done", "error", "stopped"):
            return False
        run["stopped"] = True
        run["stage"] = "stopping"
        store = self._store()
        if store is not None:
            store.stop()          # the read in flight, if there is one
        return True

    async def _job(self, c: dict) -> None:
        topic = str(c.get("topic") or "").strip()
        depth = max(1, int(c.get("depth") or 3))
        run = self._runs.get(str(c.get("id", "")),
                             {"pages": [], "stopped": False, "budget_calls": 0})
        max_calls = run.get("max_calls", self.max_calls)
        hits, failed = await self._find(topic, depth, run)
        if not hits or run["stopped"]:
            await self._turn_over(c)
            if run["stopped"]:
                # A stop they asked for outranks what the search did: it is
                # what happened, and it is not something to tell them about.
                self._say(c, f"(stopped looking into {topic})")
                self._completed(c, {**self._nothing("stopped before it finished"),
                                    "stopped": True})
                self._status(c, "stopped")
            elif failed is not None:
                why = diagnostic(failed)
                run["error"] = why
                self._say(c, f"(couldn't look into {topic} — {why})")
                self._completed(c, self._nothing(f"the search failed: {why}"))
                self._status(c, "error")
            else:
                self._say(c, f"(nothing came back about {topic})")
                self._completed(c, self._nothing("the search came back empty"))
                self._status(c, "done")
            return
        run["found"] = len(hits)
        run["stage"] = "reading" if not run["stopped"] else run["stage"]

        sem = asyncio.Semaphore(FETCH_CONCURRENCY)

        async def one(hit: dict) -> dict | None:
            async with sem:
                if run["stopped"]:
                    return None            # never fetched: nothing to keep
                try:
                    activity.check(self.activity_cfg, "research")
                    page = await self.fetcher.fetch(hit["url"])
                except Exception as e:
                    # One page refusing to be read is not a failed run — it is
                    # a paywall, or a 404, or a PDF. Skip it and keep the rest.
                    log.info("research: skipped %s (%s)", hit["url"],
                             type(e).__name__)
                    return None
                if not (page.get("text") or "").strip():
                    return None
                page.setdefault("title", hit.get("title") or hit["url"])
                entry = {"url": page["url"], "title": page["title"],
                         "chars": len(page["text"]), "state": "fetched",
                         "calls": 0, "doc": ""}
                run["pages"].append(entry)
                calls = self._price(entry, page)
                if run["stopped"]:
                    # Fetched between the flag going up and this line. Somebody
                    # already paid a stranger's web server for it — put it on the
                    # shelf held rather than dropping it, so resuming is reading
                    # rather than fetching all over again.
                    entry["doc"] = self._park(page)
                    entry["state"] = "held" if entry["doc"] else "dropped"
                    return None
                # Reservations happen before the first await of an ingest.
                # Fetches can overlap, but two pages cannot both spend the
                # same remaining calls (SPEC §7.7).
                if calls is None or run["budget_calls"] + calls > max_calls:
                    why = "unpriced" if calls is None else "ceiling"
                    entry["doc"] = self._park(page, reason=(
                        "research run couldn't estimate its model calls"
                        if calls is None else
                        "research run reached its model-call ceiling"))
                    entry["state"] = "held" if entry["doc"] else "dropped"
                    if entry["doc"]:
                        entry["held_by"] = why
                    return None
                run["budget_calls"] += calls
                entry["state"] = "reading"   # …for however long the read takes
                entry["doc"] = await self._shelve(page)
                entry["state"] = self._page_state(entry["doc"])
                page["doc"] = entry["doc"]
                return page

        pages = [p for p in await asyncio.gather(*(one(h) for h in hits))
                 if p is not None]
        await self._turn_over(c)
        if run["stopped"]:
            shelved = [p.get("doc") for p in pages if p.get("doc")]
            held_any = sum(1 for p in run["pages"] if p.get("state") == "held")
            self._say(c, (f"(stopped reading about {topic} — what she'd already "
                          "fetched is on her shelf, waiting for you)"
                          if run["pages"] else f"(stopped looking into {topic})"))
            self._completed(c, {
                "pages": len(pages), "shelved": len(shelved),
                "held": held_any, "docs": shelved,
                "error": "stopped before it finished", "stopped": True})
            self._status(c, "stopped")
            return
        held = {why: sum(p.get("held_by") == why for p in run["pages"])
                for why in HELD_BECAUSE}
        left_out = run.get("left_out") or []
        if not pages:
            extra = ("\n" + left_out_line(left_out, depth)) if left_out else ""
            if any(held.values()):
                total_held = sum(held.values())
                it = "it" if total_held == 1 else "them"
                because = ", and ".join(HELD_BECAUSE[why].format(it=it)
                                        for why, n in held.items() if n)
                noun = "a page" if total_held == 1 else "pages"
                they_re = "it's" if total_held == 1 else "they're"
                self._say(c, f"(found {noun} about {topic}, but {because} — "
                             f"{they_re} held on the shelf for you){extra}")
                self._completed(c, {"pages": 0, "shelved": 0,
                                    "held": total_held, "docs": [],
                                    "held_why": because,
                                    "left_out": list(left_out),
                                    "error": "research held every page unread"})
                self._status(c, "done")
            elif failed is not None:
                why = diagnostic(failed)
                run["error"] = why
                self._say(c, f"(couldn't open the named pages about {topic}, "
                             f"and the search failed — {why}){extra}")
                self._completed(c, {**self._nothing(
                    f"none of the pages would open; the search failed: {why}"),
                    "left_out": list(left_out)})
                self._status(c, "error")
            else:
                self._say(c, f"(found some links about {topic}, but none of them "
                             f"would open){extra}")
                self._completed(c, {**self._nothing("none of the pages would open"),
                                    "left_out": list(left_out)})
                self._status(c, "done")
            return

        kept = sum(1 for p in pages if p.get("doc"))
        lines = [f"read up on {topic}:"]
        # A page with no <title> falls back to its own url (fetch.py), and
        # "· https://x — https://x" reads like a bug rather than a page.
        lines += [f"· {p['title']} — {p['url']}" if p["title"] != p["url"]
                  else f"· {p['url']}" for p in pages]
        if kept:
            lines.append(f"({kept} of {len(pages)} shelved — I can pull them "
                         "back up later)")
        else:
            lines.append("(not shelved this time — I'll have to read them "
                         "again if you need the detail)")
        for why, n in held.items():
            if n:
                noun, it = ("page", "it") if n == 1 else ("pages", "them")
                lines.append(f"({n} more {noun} held on the shelf — "
                             f"{HELD_BECAUSE[why].format(it=it)})")
        if left_out:
            lines.append(left_out_line(left_out, depth))
        self._say(c, "\n".join(lines))
        self._status(c, "done")

        # A product she went and got for herself is not a delivery (§18, the
        # landing rule): the shelf has it, `task_completion` says so, and
        # whether the user hears about it is Gate 2's call on a later tick.
        spoken = False
        if not _to_vault(c):
            try:
                spoken = bool(await self.speak(
                    ANNOUNCE_CUE.format(topic=topic, count=len(pages))))
            except Exception:
                log.exception("research announce failed")
        # `announced` and `found` are for the mind (§7.7): a run somebody asked
        # for in the chat is a promise to say what came of it. The link list
        # above is not that, so when no voice took the cue the loop composes
        # the telling itself, from what the pages say (`found`).
        self._completed(c, {"pages": len(pages), "shelved": kept,
                            "held": sum(held.values()),
                            "docs": [p.get("doc") for p in pages if p.get("doc")],
                            "announced": spoken,
                            "left_out": list(left_out),
                            "found": found_excerpts(pages)})

    async def _find(self, topic: str, depth: int,
                    run: dict) -> tuple[list[dict], Exception | None]:
        """The pages a run will read, `depth` of them (§7.7): those the topic
        names take the first slots, then what the search finds.

        `depth` is the validated contract and nothing widens it. Named pages
        past it are not read; they are kept in `run["left_out"]` so the run
        can say which. Once the named pages fill every slot nothing is
        searched for — there would be nowhere to put it.

        Each query is tried only while the search has given nothing, so a
        topic that searches well costs the one search it always did. A stop
        ends the searching before the next query. A search that raises ends it
        too — the next query would meet the same backend — and is returned so
        the run can still report it if none of the named pages open.
        """
        named = named_pages(topic)
        run["left_out"] = named[depth:]
        hits = [{"title": url, "url": url} for url in named[:depth]]
        seen = set(named)
        failed: Exception | None = None
        run["queries"] = []
        for query in search_queries(topic):
            if run.get("stopped") or len(hits) >= depth or len(hits) > len(named):
                break
            run["queries"].append(query)
            try:
                activity.check(self.activity_cfg, "research")
                found = await self.search.search(query, depth)
            except Exception as e:
                log.exception("research: the search failed")
                failed = e
                break
            for hit in found:
                if hit.get("url") and hit["url"] not in seen:
                    seen.add(hit["url"])
                    hits.append(hit)
        return hits[:depth], failed

    @staticmethod
    def _nothing(why: str) -> dict:
        """The completion of a run that read nothing (§7.7, §16.3)."""
        return {"pages": 0, "shelved": 0, "held": 0, "docs": [], "error": why}

    async def _turn_over(self, c: dict) -> None:
        """Wait until the turn that started this run has finished (§7.7).

        Only for a run that answers in the chat. Her reply is posted before the
        turn ends, so whatever the run says lands under it, never above it.
        `after_turn` returns at a moment no turn is in flight
        (`Runtime.wait_no_turn`), so a caller must post with nothing awaited
        between this and the line — or a turn that started meanwhile has its
        reply land under the run's line instead."""
        if _to_vault(c) or self.after_turn is None:
            return
        try:
            await self.after_turn()
        except Exception:  # noqa: BLE001 — a late line beats a lost one
            log.debug("research: couldn't wait for the turn", exc_info=True)

    def _say(self, c: dict, text: str) -> None:
        """One message into the chat the run came from. Mirrors the selfie
        lab's posting rules: proactive, and routed back to the channel and
        client that asked, because the answer arrives long after the sentence.

        Unless the contract says the product lands in the Vault (§18, the
        landing rule) — a run the *mind* started has no chat it came from and
        no turn waiting on it, and a research digest posting itself at 4am is
        Gate 2 bypassed by the back door. Then the shelf is the whole delivery
        and the line goes to the log instead."""
        if _to_vault(c):
            log.info("research: %s (kept in the vault, nothing posted)",
                     text.splitlines()[0] if text else "")
            return
        kw: dict = {"proactive": True}
        if c.get("_channel"):
            kw["channel"] = c["_channel"]
        if c.get("_client_id"):
            kw["client_id"] = c["_client_id"]
        try:
            self.post("assistant", text, **kw)
        except Exception:
            log.exception("research: couldn't post the result")

    def _completed(self, c: dict, detail: dict) -> None:
        """`task_completion` — the return path the tick loop was built for (§16).

        Posted for every finished run, not only the mind's: the loop folds it
        into the world model and journals "finished something I'd started",
        which is true of a run the user asked for as well. Never raises — a
        bus that isn't there is an ordinary configuration.
        """
        if self.signal is None:
            return
        try:
            self.signal("task_completion",
                        {"task": f"reading up on {c.get('topic') or 'something'}",
                         "kind": "research", "id": str(c.get("id", "")),
                         "goal_id": c.get("_goal_id"),
                         "deliver": "vault" if _to_vault(c) else "chat",
                         **detail},
                        source="research")
        except Exception:
            log.exception("research: couldn't post task_completion")

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
