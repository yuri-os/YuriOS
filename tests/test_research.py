"""The reading desk (SPEC §7.7) — search → fetch → shelf → chat, over fakes.

The interesting assertions are about what survives: that a page she read is on
the shelf as a document with its URL in it, and that every way the run can go
wrong still ends in her saying something rather than in a traceback.
"""
from __future__ import annotations

import asyncio


from yurios.world.research import (MAX_QUERIES, Researcher, as_document,
                                   named_pages, search_queries)
from yurios.world.tools.fetch import FakeFetcher
from yurios.world.tools.search import FakeSearch

from .conftest import PostRecorder, SpeakRecorder


class FakeShelf:
    """KnowledgeStore's ingest contract, recorded."""

    def __init__(self, fail: bool = False):
        self.docs: dict[str, str] = {}
        self.fail = fail

    def estimate(self, text, *, name=""):
        return {"passages": 1, "calls": 2, "digested": False,
                "chars": len(text)}

    async def ingest(self, name, text=None):
        if self.fail:
            raise RuntimeError("no embedder backend")
        self.docs[name] = text

        class R:
            doc = name
        return R()


class Boom:
    async def search(self, query, k):
        raise RuntimeError("searx is down")


class Empty:
    async def search(self, query, k):
        return []


def make(clock, *, search=None, fetcher=None, shelf=None, notify=None):
    post, speak = PostRecorder(clock), SpeakRecorder(clock)
    r = Researcher(search or FakeSearch(), fetcher or FakeFetcher(),
                   clock=clock, post=post, speak=speak,
                   knowledge=(lambda: shelf) if shelf is not None else None,
                   notify=notify)
    return r, post, speak


CONTRACT = {"id": "r1", "topic": "tea ceremony", "depth": 2, "kind": "research",
            "status": "started"}


async def test_a_run_reads_the_pages_and_shelves_them(clock):
    shelf = FakeShelf()
    fetcher = FakeFetcher()
    r, post, speak = make(clock, fetcher=fetcher, shelf=shelf)

    await r._job(dict(CONTRACT))

    # depth bounded the run: two hits searched, two pages fetched, two shelved
    assert len(fetcher.fetched) == 2
    assert len(shelf.docs) == 2
    assert all(n.startswith("web-") and n.endswith(".md") for n in shelf.docs)
    # …and one message in the chat, naming what she read
    assert len(post.messages) == 1
    said = post.messages[0]["text"]
    assert "tea ceremony" in said and "https://example.invalid/overview" in said
    assert "2 of 2 shelved" in said
    assert post.messages[0]["proactive"] is True
    # the announce cue is offered, and dropping it is fine (nobody connected)
    assert len(speak.calls) == 1 and "tea ceremony" in speak.calls[0]["cue"]


async def test_a_shelved_document_carries_the_url_it_came_from(clock):
    """A citation is `doc (chars a-b)`, which names a file and not a source.
    The header is what makes the round trip back to a URL possible at all."""
    shelf = FakeShelf()
    r, _post, _speak = make(clock, shelf=shelf)
    await r._job(dict(CONTRACT))
    body = next(iter(shelf.docs.values()))
    assert "Source: https://example.invalid/" in body
    assert body.startswith("# ")
    assert "Retrieved: " in body


async def test_with_no_mind_she_still_reads_and_says_so(clock):
    """MIND_ENABLED=false, or no model chosen yet: the shelf simply isn't there,
    and that is an ordinary configuration rather than a failure."""
    r, post, _speak = make(clock, shelf=None)         # knowledge getter is None
    await r._job(dict(CONTRACT))
    said = post.messages[0]["text"]
    assert "not shelved this time" in said
    assert "https://example.invalid/overview" in said


async def test_a_shelf_that_will_not_ingest_does_not_sink_the_run(clock):
    r, post, _speak = make(clock, shelf=FakeShelf(fail=True))
    await r._job(dict(CONTRACT))
    assert "not shelved this time" in post.messages[0]["text"]


async def test_one_page_that_will_not_open_is_skipped_not_fatal(clock):
    class Half(FakeFetcher):
        async def fetch(self, url):
            if "current" in url:
                raise RuntimeError("403 paywall")
            return await super().fetch(url)

    shelf = FakeShelf()
    r, post, _speak = make(clock, fetcher=Half(), shelf=shelf)
    await r._job(dict(CONTRACT))
    assert len(shelf.docs) == 1
    assert "1 of 1 shelved" in post.messages[0]["text"]


async def test_no_page_opening_still_ends_in_words(clock):
    class Never(FakeFetcher):
        async def fetch(self, url):
            raise RuntimeError("nope")

    r, post, _speak = make(clock, fetcher=Never(), shelf=FakeShelf())
    await r._job(dict(CONTRACT))
    assert "none of them would open" in post.messages[0]["text"]


async def test_a_failed_search_is_a_quiet_line_not_a_crash(clock):
    r, post, _speak = make(clock, search=Boom(), shelf=FakeShelf())
    await r._job(dict(CONTRACT))
    assert "couldn't look into tea ceremony" in post.messages[0]["text"]


async def test_nothing_found_says_nothing_found(clock):
    r, post, _speak = make(clock, search=Empty(), shelf=FakeShelf())
    await r._job(dict(CONTRACT))
    assert "nothing came back" in post.messages[0]["text"]


async def test_the_run_is_routed_back_to_the_channel_that_asked(clock):
    """The answer arrives long after the sentence, so it has to carry its own
    way home — the selfie lab's rule (§7.6)."""
    r, post, _speak = make(clock, shelf=FakeShelf())
    await r._job({**CONTRACT, "_channel": "telegram", "_client_id": "c7"})
    assert post.messages[0]["channel"] == "telegram"
    assert post.messages[0]["client_id"] == "c7"


async def test_status_events_bracket_the_run(clock):
    events = []
    r, _post, _speak = make(clock, shelf=FakeShelf(),
                            notify=lambda kind, ev: events.append((kind, ev)))
    r.start(dict(CONTRACT))
    await _drain(r)
    assert [k for k, _ in events] == ["research_status", "research_status"]
    assert [e["state"] for _k, e in events] == ["started", "done"]


async def test_start_returns_immediately_and_works_behind_the_turn(clock):
    """start-don't-await (§7.6): the tool call is over before any of this runs."""
    shelf = FakeShelf()
    r, post, _speak = make(clock, shelf=shelf)
    r.start(dict(CONTRACT))
    assert post.messages == []                  # nothing has happened yet
    await _drain(r)
    assert len(post.messages) == 1 and len(shelf.docs) == 2


async def test_shelve_files_a_page_she_read_herself(clock):
    """read_page's half: no research run, just one page onto the shelf."""
    shelf = FakeShelf()
    r, _post, _speak = make(clock, shelf=shelf)
    r.shelve({"url": "https://example.com/a", "title": "A Page",
              "text": "the whole page, all of it"})
    await _drain(r)
    assert len(shelf.docs) == 1
    body = next(iter(shelf.docs.values()))
    assert "the whole page, all of it" in body
    assert "Source: https://example.com/a" in body


async def test_shelve_ignores_an_empty_page(clock):
    shelf = FakeShelf()
    r, _post, _speak = make(clock, shelf=shelf)
    r.shelve({"url": "https://example.com/a", "text": "   "})
    await _drain(r)
    assert shelf.docs == {}


def test_a_document_is_readable_markdown():
    body = as_document({"title": "On Tea", "url": "https://a/", "text": "words"},
                       retrieved="2026-08-07T10:00:00")
    assert body.splitlines()[0] == "# On Tea"
    assert "Source: https://a/" in body and "words" in body


async def _drain(r: Researcher) -> None:
    import asyncio
    while r._tasks:
        await asyncio.gather(*list(r._tasks), return_exceptions=True)
        await asyncio.sleep(0)


async def test_raw_sources_are_archived_but_only_the_topic_page_is_retrieved(
        clock, tmp_path):
    """The old web rows may exist, but only the compiled topic page reaches RAG."""
    from yurios.mind.knowledge import KnowledgeStore
    from yurios.mind.vaultio import MindVault

    from .conftest import FakeEmbedder

    store = KnowledgeStore(MindVault(tmp_path / "vault"), FakeEmbedder(), clock)
    # FakeFetcher's stock body is deliberately topic-free, so script the pages:
    # retrieval is being tested here, and it has to have words to retrieve on.
    fetcher = FakeFetcher({
        "https://example.invalid/overview":
            "The tea ceremony is called chanoyu. Matcha is whisked, not steeped.",
        "https://example.invalid/current":
            "A modern tea ceremony keeps the same four principles.",
    })
    r, post, _speak = make(clock, shelf=store, fetcher=fetcher)
    await r._job(dict(CONTRACT))

    shelved = store.shelf()
    assert shelved, "the run put documents on the shelf"
    assert all(name.startswith("web-") for name in shelved)

    assert store.search("chanoyu matcha whisked", k=3) == []
    doc = (store.reference / shelved[0]).read_text()
    assert "Source: http" in doc
    note = ("# Tea ceremony\n\nChanoyu whisks matcha, according to "
            "https://example.invalid/overview.\n")
    assert await r.publish_research_note("tea-ceremony", note) == (
        "research-tea-ceremony.md")
    assert r.research_note("tea-ceremony") == note
    hits = store.search("chanoyu matcha whisked", k=3)
    assert hits and all(hit.doc == "research-tea-ceremony.md" for hit in hits)


async def test_a_page_she_read_herself_is_archived_without_entering_rag(
        clock, tmp_path):
    """A direct read is kept on disk for verification, outside the prompt."""
    import asyncio

    from yurios.mind.knowledge import KnowledgeStore
    from yurios.mind.vaultio import MindVault

    from .conftest import FakeEmbedder

    store = KnowledgeStore(MindVault(tmp_path / "vault"), FakeEmbedder(), clock)
    r, _post, _speak = make(clock, shelf=store)
    r.shelve({"url": "https://example.invalid/sencha", "title": "Sencha",
              "text": "Sencha is steamed rather than pan-fired."})
    await asyncio.gather(*r._tasks)

    assert store.search("sencha steamed", k=2) == []
    (doc,) = [p for p in store.reference.glob("web-*.md")]
    assert "Sencha is steamed" in doc.read_text()
    assert store.inspect(doc.name) == []            # kept, never embedded
    assert store.pending_docs() == []               # …and no tick will read it


async def test_a_research_run_spends_no_model_calls_on_its_sources(clock, tmp_path):
    """§20.2 never retrieves a raw page, so reading one into the index is calls
    spent on chunks nothing can find. The run keeps them for nothing — which is
    also why its ceiling never has a page to hold back."""
    from yurios.mind.knowledge import KnowledgeStore
    from yurios.mind.vaultio import MindVault

    from .conftest import FakeEmbedder

    embedder = FakeEmbedder()
    embedded = []
    real = embedder.embed
    embedder.embed = lambda texts: embedded.extend(texts) or real(texts)
    store = KnowledgeStore(MindVault(tmp_path / "vault"), embedder, clock)
    r, post, _speak = make(clock, shelf=store)
    r.max_calls = 0
    await r._job(dict(CONTRACT))

    assert embedded == []
    assert len(store.shelf()) == 2
    assert "2 of 2 shelved" in post.messages[0]["text"]
    assert "ceiling" not in post.messages[0]["text"]


async def test_a_held_source_resumed_is_kept_not_read(clock, tmp_path):
    from yurios.mind.knowledge import KnowledgeStore
    from yurios.mind.vaultio import MindVault

    from .conftest import FakeEmbedder

    store = KnowledgeStore(MindVault(tmp_path / "vault"), FakeEmbedder(), clock)
    doc = store.park("web-sencha-0123456789.md", "# Sencha\n\nSteamed, not fired.\n")
    (held,) = store.holds()
    assert held["remaining_calls"] == 0             # nothing to spend on it
    assert store.resume(doc)
    (result,) = await store.scan()
    assert result.doc == doc and result.chunks == 0
    assert store.holds() == [] and store.pending_docs() == []


async def test_dream_archives_a_source_without_embedding_it(clock, tmp_path):
    from yurios.mind.knowledge import KnowledgeStore
    from yurios.mind.vaultio import MindVault

    from .conftest import FakeEmbedder

    store = KnowledgeStore(MindVault(tmp_path / "vault"), FakeEmbedder(), clock)
    r, _post, _speak = make(clock, shelf=store)
    doc = await r.archive_source({"url": "https://example.invalid/sencha",
                                  "title": "Sencha", "text": "Sencha is steamed."})
    assert doc in store.shelf()
    assert store.inspect(doc) == []
    assert store.pending_docs() == []


# ------------------------------------------------- watching it, stopping it
#
# A research call answers in milliseconds and then spends the next half hour of
# this machine reading documents nobody has seen. §24.3 puts that on a page with
# a button next to it; these are the properties the page rests on.

async def drain(r):
    """Wait out every task the researcher started, and anything they started."""
    while r._tasks:
        await asyncio.gather(*list(r._tasks), return_exceptions=True)


class StoreFake(FakeShelf):
    """The KnowledgeStore surface the Researcher actually touches."""

    def __init__(self):
        super().__init__()
        self.parked: dict[str, str] = {}
        self.stops = 0

    def estimate(self, text, *, name=""):
        passages = max(1, len(text) // 400)
        return {"passages": passages, "calls": passages * 2,
                "digested": len(text) > 40_000, "chars": len(text)}

    def park(self, name, text, *, reason="you stopped it before she read it"):
        self.parked[name] = text
        return name

    def holds(self):
        return [{"doc": d} for d in self.parked]

    def stop(self):
        self.stops += 1
        return True


async def test_a_run_says_what_it_is_doing_and_what_it_will_cost(clock):
    """The panel's row: stage, pages, and model calls priced per page as they
    arrive — a URL has no length until somebody fetches it."""
    shelf = StoreFake()
    r, post, speak = make(clock, shelf=shelf)
    r.start(CONTRACT)
    (run,) = r.runs()
    assert run["topic"] == "tea ceremony" and run["stage"] == "searching"

    await drain(r)
    (run,) = r.runs()
    assert run["stage"] == "done"
    assert run["found"] == 2 and run["read"] == len(run["pages"])
    assert all(p["calls"] > 0 and p["state"] == "read" for p in run["pages"])
    assert run["calls"] == sum(p["calls"] for p in run["pages"])


async def test_run_ceiling_parks_pages_before_their_calls_begin(clock):
    shelf = StoreFake()
    r, post, _speak = make(clock, shelf=shelf)
    r.max_calls = 2
    r.start(CONTRACT)
    await drain(r)

    (run,) = r.runs()
    assert len(shelf.docs) == 1
    assert len(shelf.parked) == 1
    assert run["budget_calls"] == 2
    assert run["calls"] == 2, "the panel must not count held calls as admitted"
    assert sorted(p["state"] for p in run["pages"]) == ["held", "read"]
    assert "1 more page held" in post.messages[0]["text"]


async def test_concurrent_pages_cannot_reserve_the_same_remaining_calls(clock):
    class SlowShelf(StoreFake):
        def __init__(self):
            super().__init__()
            self.entered = asyncio.Event()
            self.release = asyncio.Event()

        async def ingest(self, name, text=None):
            self.entered.set()
            await self.release.wait()
            return await super().ingest(name, text)

    shelf = SlowShelf()
    r, _post, _speak = make(clock, shelf=shelf)
    r.max_calls = 2
    r.start(CONTRACT)
    await asyncio.wait_for(shelf.entered.wait(), timeout=2)
    await asyncio.sleep(0)  # let the other fetched page attempt its reservation
    assert len(shelf.parked) == 1
    assert r.runs()[0]["budget_calls"] == 2
    shelf.release.set()
    await drain(r)
    assert len(shelf.docs) == 1


async def test_page_over_ceiling_is_held_while_smaller_page_can_be_read(clock):
    class PricedShelf(StoreFake):
        def estimate(self, text, *, name=""):
            calls = 8 if "overview" in text else 2
            return {"passages": calls // 2, "calls": calls,
                    "digested": False, "chars": len(text)}

    shelf = PricedShelf()
    r, post, _speak = make(clock, shelf=shelf)
    r.max_calls = 2
    r.start(CONTRACT)
    await drain(r)

    (run,) = r.runs()
    assert run["budget_calls"] == 2
    assert len(shelf.docs) == len(shelf.parked) == 1
    assert "overview" in next(iter(shelf.parked.values()))
    assert "current" in next(iter(shelf.docs.values()))


async def test_when_every_page_exceeds_ceiling_run_reports_held_pages(clock):
    shelf = StoreFake()
    r, post, _speak = make(clock, shelf=shelf)
    r.max_calls = 0
    r.start(CONTRACT)
    await drain(r)

    (run,) = r.runs()
    assert run["stage"] == "done" and run["budget_calls"] == 0
    assert len(shelf.parked) == 2 and shelf.docs == {}
    assert "model-call ceiling" in post.messages[0]["text"]


async def test_a_fully_held_run_wakes_the_goal_that_dispatched_it(clock):
    signals = []
    shelf = StoreFake()
    r, _post, _speak = make(clock, shelf=shelf)
    r.max_calls = 0
    r.signal = lambda kind, payload, **kw: signals.append((kind, payload))
    r.start({**CONTRACT, "_goal_id": "goal-1", "_deliver": "vault"})
    await drain(r)

    assert len(signals) == 1
    assert signals[0][0] == "task_completion"
    assert signals[0][1]["goal_id"] == "goal-1"
    assert signals[0][1]["held"] == 2
    assert signals[0][1]["error"]


async def test_unpriceable_page_is_held_without_starting_its_read(clock):
    class Unpriceable(StoreFake):
        def estimate(self, text, *, name=""):
            raise ValueError("cannot plan this document")

    shelf = Unpriceable()
    r, _post, _speak = make(clock, shelf=shelf)
    r.start(CONTRACT)
    await drain(r)

    assert shelf.docs == {}
    assert len(shelf.parked) == 2


async def test_unpriceable_pages_are_not_blamed_on_the_ceiling(clock):
    class Unpriceable(StoreFake):
        def estimate(self, text, *, name=""):
            raise ValueError("cannot plan this document")

    signals = []
    r, post, _speak = make(clock, shelf=Unpriceable())
    r.signal = lambda kind, payload, **kw: signals.append(payload)
    r.start(CONTRACT)
    await drain(r)

    text = post.messages[0]["text"]
    assert "couldn't estimate what reading them would cost" in text
    assert "ceiling" not in text
    assert signals[0]["held"] == 2 and signals[0]["error"]


async def test_a_read_stopped_from_the_shelf_is_not_counted_as_held_by_the_run(clock):
    """The reading panel's stop (no run id) is store-wide: it ends whatever read
    is in flight, research page or not, and that page comes back held. It was
    read in part and it is listed; the ceiling had nothing to do with it."""
    class StoppedMidRead(StoreFake):
        async def ingest(self, name, text=None):
            self.parked[name] = text      # what ingest does when the flag is up

            class R:
                doc = name
            return R()

    signals = []
    r, post, _speak = make(clock, shelf=StoppedMidRead())
    r.signal = lambda kind, payload, **kw: signals.append(payload)
    r.start(CONTRACT)
    await drain(r)

    (run,) = r.runs()
    assert [p["state"] for p in run["pages"]] == ["held", "held"]
    text = post.messages[0]["text"]
    assert "more page" not in text and "ceiling" not in text
    assert signals[0]["held"] == 0


async def test_stopping_before_she_reads_costs_nothing(clock):
    """The flag goes up before the first fetch: nothing is fetched, nothing is
    shelved, and she says so rather than going quiet."""
    shelf = StoreFake()
    r, post, speak = make(clock, shelf=shelf)
    r.start(CONTRACT)
    assert r.stop("r1") is True
    await drain(r)

    assert shelf.docs == {} and shelf.parked == {}
    (run,) = r.runs()
    assert run["stage"] == "stopped"
    # stopped before the first search: nothing was searched for either (§7.7)
    assert run["queries"] == []
    assert any("stopped looking into" in m["text"] for m in post.messages)


async def test_a_page_already_fetched_is_kept_rather_than_dropped(clock):
    """Stopping between the fetch and the reading. Somebody's web server has
    already been paid for that page — it goes on the shelf held, so resuming is
    reading rather than fetching all over again."""
    shelf = StoreFake()
    r, post, speak = make(clock, shelf=shelf)

    class StopsOnFetch(FakeFetcher):
        async def fetch(self, url):
            page = await super().fetch(url)
            r.stop("r1")                       # you hit the button mid-run
            return page

    r.fetcher = StopsOnFetch()
    r.start(CONTRACT)
    await drain(r)

    assert shelf.parked, "the fetched page was kept"
    assert shelf.docs == {}, "and none of it was read"
    assert shelf.stops == 1, "the read in flight was asked to stop too"
    (run,) = r.runs()
    assert run["stage"] == "stopped"
    assert [p["state"] for p in run["pages"]] == ["held"]
    assert run["pages"][0]["calls"] > 0, "priced, so the panel can offer it"


async def test_stopping_a_run_that_already_finished_is_not_an_error(clock):
    r, _post, _speak = make(clock, shelf=StoreFake())
    r.start(CONTRACT)
    await drain(r)
    assert r.stop("r1") is False
    assert r.stop("nope") is False


async def test_finished_runs_are_kept_for_the_panel_but_not_forever(clock):
    r, _post, _speak = make(clock, shelf=StoreFake())
    for i in range(Researcher.KEEP_RUNS + 4):
        r.start({**CONTRACT, "id": f"r{i}"})
        await drain(r)
    assert len(r.runs()) == Researcher.KEEP_RUNS


async def test_task_completion_says_whether_it_was_told_and_what_was_found(clock):
    """The mind owes a telling only when no voice took the cue (SPEC §7.7), and
    it can only tell what it is handed: the opening of each page read."""
    signals = []
    r, _post, speak = make(clock, shelf=FakeShelf())
    r.signal = lambda kind, payload, **kw: signals.append((kind, payload))

    await r._job(dict(CONTRACT))
    kind, done = signals[-1]
    assert kind == "task_completion" and done["announced"] is False
    assert done["found"] and all(f["url"] and f["title"] for f in done["found"])
    assert all(len(f["excerpt"]) <= 702 for f in done["found"])

    speak.connected = True
    await r._job(dict(CONTRACT, id="r2"))
    assert signals[-1][1]["announced"] is True


# --- what a run searches for, and what it reads without searching (§7.7) ---------

#: The topic of 5 Dec, as she wrote it. Sent to SearXNG whole, it came back
#: with nothing, and the two pages it names outright were never opened.
DEC5 = ("YuriOS / YuriCore-9B — does the model and software actually exist: "
        "huggingface.co/Yuri-OS/YuriCore-9B and github.com/yuri-os/YuriOS, "
        "and what they do")


class Picky:
    """A search engine that answers only the queries it was given rows for,
    and remembers every query it was asked."""

    def __init__(self, answers: dict[str, list[str]] | None = None):
        self.answers = answers or {}
        self.queries: list[str] = []

    async def search(self, query, k):
        self.queries.append(query)
        return [{"title": f"about {url}", "url": url, "snippet": ""}
                for url in self.answers.get(query, [])][:k]


def test_the_pages_a_topic_names_are_read_as_addresses():
    assert named_pages(DEC5) == ["https://huggingface.co/Yuri-OS/YuriCore-9B",
                                 "https://github.com/yuri-os/YuriOS"]
    # a scheme, a `www.`, a full stop that belongs to the sentence
    assert named_pages("read https://example.com/a.html for me.") == [
        "https://example.com/a.html"]
    assert named_pages("is www.example.org down?") == ["https://www.example.org"]
    # a host on its own is a word, not a page: Node.js is not a website to fetch
    assert named_pages("Node.js vs Deno performance in 2026") == []
    assert named_pages("tea ceremony") == []
    # named twice, read once
    assert named_pages("a.com/x and again a.com/x") == ["https://a.com/x"]


def test_a_long_topic_is_searched_for_its_subject_not_as_a_sentence():
    queries = search_queries(DEC5)
    assert queries == ["YuriOS YuriCore-9B model software", "YuriOS YuriCore-9B"]
    assert all("http" not in q and ".co" not in q for q in queries)
    assert len(queries) <= MAX_QUERIES


def test_a_short_topic_goes_first_as_she_wrote_it():
    assert search_queries("tea ceremony") == ["tea ceremony"]
    q = search_queries("what's the current state of quantum error correction")
    assert q[0] == "what's the current state of quantum error correction"
    assert q[1] == "quantum error correction"      # `what's` is asking, too
    # a possessive is part of the subject
    assert "empire's" in search_queries(
        "the history of the Ottoman empire's navy, how it was organised, who "
        "commanded it and why it declined after Lepanto")[0]


def test_a_topic_that_is_only_a_link_and_asking_is_not_searched():
    assert search_queries("read https://example.com/a.html for me.") == []
    assert search_queries("https://example.com/only") == []
    assert search_queries("") == []


async def test_dec5_reads_the_named_pages_and_finds_the_rest_by_its_subject(clock):
    """The live failure, replayed against an engine that answers only a short
    query: the named pages are read, and the search falls back until it finds
    something, then stops."""
    search = Picky({"YuriOS YuriCore-9B": ["https://yurios.org/"]})
    fetcher = FakeFetcher()
    r, post, _speak = make(clock, search=search, fetcher=fetcher, shelf=FakeShelf())
    await r._job({**CONTRACT, "topic": DEC5, "depth": 5})

    assert search.queries == ["YuriOS YuriCore-9B model software",
                              "YuriOS YuriCore-9B"]
    assert fetcher.fetched[:2] == ["https://huggingface.co/Yuri-OS/YuriCore-9B",
                                   "https://github.com/yuri-os/YuriOS"]
    assert "https://yurios.org/" in fetcher.fetched
    said = post.messages[0]["text"]
    assert "nothing came back" not in said and "3 of 3 shelved" in said


async def test_named_pages_are_read_even_when_every_search_is_empty(clock):
    search = Picky()
    fetcher = FakeFetcher()
    r, post, _speak = make(clock, search=search, fetcher=fetcher, shelf=FakeShelf())
    await r._job({**CONTRACT, "topic": DEC5, "depth": 5})
    assert len(search.queries) == 2, "every fallback tried"
    assert sorted(fetcher.fetched) == sorted(named_pages(DEC5))
    assert "2 of 2 shelved" in post.messages[0]["text"]


async def test_a_topic_that_searches_well_costs_one_search(clock):
    search = Picky({"tea ceremony": ["https://a.example/1", "https://a.example/2"]})
    r, _post, _speak = make(clock, search=search, shelf=FakeShelf())
    await r._job(dict(CONTRACT))
    assert search.queries == ["tea ceremony"]


async def test_a_failed_search_is_not_asked_again_but_named_pages_are_read(clock):
    class Down:
        def __init__(self):
            self.queries = []

        async def search(self, query, k):
            self.queries.append(query)
            raise RuntimeError("searx is down")

    down, fetcher = Down(), FakeFetcher()
    r, post, _speak = make(clock, search=down, fetcher=fetcher, shelf=FakeShelf())
    await r._job({**CONTRACT, "topic": DEC5, "depth": 5})
    assert len(down.queries) == 1, "the next query would meet the same backend"
    assert len(fetcher.fetched) == 2
    assert "couldn't look into" not in post.messages[0]["text"]


async def test_the_queries_a_run_tried_are_on_its_record(clock):
    search = Picky({"YuriOS YuriCore-9B": ["https://yurios.org/"]})
    r, _post, _speak = make(clock, search=search, shelf=FakeShelf())
    r.start({**CONTRACT, "topic": DEC5, "depth": 5})
    await drain(r)
    (run,) = r.runs()
    assert run["queries"] == search.queries


# --- every ending reaches the mind (§7.7, §16.3) ----------------------------------

def _signals(r):
    got: list[tuple[str, dict]] = []
    r.signal = lambda kind, payload, **kw: got.append((kind, payload))
    return got


async def test_a_run_that_finds_nothing_still_says_it_is_over(clock):
    """5 Dec: the empty run posted its line and stopped. The mind never learnt
    the run had ended, or that it had failed."""
    r, post, _speak = make(clock, search=Empty(), shelf=FakeShelf())
    got = _signals(r)
    await r._job(dict(CONTRACT))
    assert "nothing came back" in post.messages[0]["text"]
    (kind, done), = got
    assert kind == "task_completion" and done["kind"] == "research"
    assert done["pages"] == 0 and done["error"] == "the search came back empty"
    assert done["deliver"] == "chat" and not done.get("stopped")


async def test_a_failed_search_and_a_run_nothing_opened_say_so_too(clock):
    class Never(FakeFetcher):
        async def fetch(self, url):
            raise RuntimeError("nope")

    r, _post, _speak = make(clock, search=Boom(), shelf=FakeShelf())
    got = _signals(r)
    await r._job(dict(CONTRACT))
    # the provider's own words, not its class name (§7.7)
    assert got[-1][1]["error"] == "the search failed: searx is down"

    r, _post, _speak = make(clock, fetcher=Never(), shelf=FakeShelf())
    got = _signals(r)
    await r._job(dict(CONTRACT))
    assert got[-1][1]["error"] == "none of the pages would open"
    assert got[-1][1]["pages"] == 0


async def test_a_stopped_run_says_it_was_stopped(clock):
    r, _post, _speak = make(clock, shelf=StoreFake())
    got = _signals(r)
    r.start(dict(CONTRACT))
    assert r.stop("r1")
    await drain(r)
    (_kind, done), = got
    assert done["stopped"] is True and done["error"]


async def test_a_goals_run_that_finds_nothing_wakes_its_goal(clock):
    r, post, _speak = make(clock, search=Empty(), shelf=FakeShelf())
    got = _signals(r)
    await r._job({**CONTRACT, "_goal_id": "g-1", "_deliver": "vault"})
    assert post.messages == [], "a vault run posts nothing"
    assert got[-1][1]["goal_id"] == "g-1" and got[-1][1]["error"]


# --- what the run says lands under her reply, never above it (§7.7) ---------------

async def test_the_run_waits_for_the_turn_that_started_it(clock):
    """5 Dec: the empty search answered in a second, and its line landed above
    the reply that said "it's running now — five pages deep"."""
    turn_over = asyncio.Event()
    r, post, _speak = make(clock, search=Empty(), shelf=FakeShelf())
    r.after_turn = turn_over.wait
    r.start(dict(CONTRACT))
    for _ in range(20):
        await asyncio.sleep(0)
    assert post.messages == [], "her reply has not been posted yet"
    turn_over.set()
    await drain(r)
    assert "nothing came back" in post.messages[0]["text"]


async def test_a_run_with_pages_waits_too_and_a_vault_run_never_does(clock):
    turn_over = asyncio.Event()
    r, post, _speak = make(clock, shelf=FakeShelf())
    r.after_turn = turn_over.wait
    got = _signals(r)
    r.start({**CONTRACT, "id": "v1", "_deliver": "vault", "_goal_id": "g-1"})
    await drain(r)
    assert got and got[-1][1]["pages"] == 2, "nothing of a vault run waits on a turn"
    r.start(dict(CONTRACT))
    for _ in range(20):
        await asyncio.sleep(0)
    assert post.messages == []
    turn_over.set()
    await drain(r)
    assert "read up on tea ceremony" in post.messages[0]["text"]


# --- the review of 5 Dec's fixes: depth, stop, short topics, brackets, words -----

THREE_NAMED = ("compare https://a.example/one, https://b.example/two and "
               "https://c.example/three")


async def test_named_pages_never_widen_the_depth_they_were_given(clock):
    """depth=1 naming three pages read all three and reported pages=3, and
    searched twice for results it had no room for. The named pages take the
    first slots; the rest are said by address and not read."""
    search, fetcher = Picky({"compare": ["https://d.example/x"]}), FakeFetcher()
    r, post, _speak = make(clock, search=search, fetcher=fetcher, shelf=FakeShelf())
    got = _signals(r)
    await r._job({**CONTRACT, "topic": THREE_NAMED, "depth": 1})

    assert fetcher.fetched == ["https://a.example/one"]
    assert search.queries == [], "no slot left to search for"
    said = post.messages[0]["text"]
    assert "https://b.example/two" in said and "https://c.example/three" in said
    assert "not read" in said
    done = got[-1][1]
    assert done["pages"] == 1
    assert done["left_out"] == ["https://b.example/two", "https://c.example/three"]


async def test_named_pages_that_fill_the_depth_are_not_searched_past(clock):
    search, fetcher = Picky({"compare": ["https://d.example/x"]}), FakeFetcher()
    r, post, _speak = make(clock, search=search, fetcher=fetcher, shelf=FakeShelf())
    await r._job({**CONTRACT, "topic": "read a.example/one and b.example/two",
                  "depth": 2})
    assert search.queries == []
    assert sorted(fetcher.fetched) == ["https://a.example/one", "https://b.example/two"]
    assert "not read" not in post.messages[0]["text"]


class Gate:
    """A search that waits to be released, so a stop can land mid-search."""

    def __init__(self):
        self.queries: list[str] = []
        self.asked = asyncio.Event()
        self.release = asyncio.Event()

    async def search(self, query, k):
        self.queries.append(query)
        self.asked.set()
        await self.release.wait()
        return []


async def test_a_stop_during_the_first_search_ends_the_searching(clock):
    """Stopped while its first search was pending: `stop()` said True, two
    fallback searches still ran, and the record ended `done` with
    `stopped=True` — and a completion without `stopped`, owed a telling."""
    gate = Gate()
    r, post, _speak = make(clock, search=gate, shelf=StoreFake())
    got = _signals(r)
    topic = "what's the current state of quantum error correction"
    assert len(search_queries(topic)) >= 2, "a topic with fallbacks to skip"
    r.start({**CONTRACT, "topic": topic})
    await gate.asked.wait()
    assert r.stop("r1") is True
    gate.release.set()
    await drain(r)

    assert len(gate.queries) == 1, "no fallback after a stop"
    (run,) = r.runs()
    assert run["stage"] == "stopped"
    done = got[-1][1]
    assert done["stopped"] is True and done["pages"] == 0
    from yurios.mind.acts import research_to_tell
    assert not research_to_tell(done), "a stop is not something to report"
    assert "stopped looking into" in post.messages[-1]["text"]


async def test_a_stop_while_waiting_for_the_turn_outranks_the_empty_search(clock):
    turn_over = asyncio.Event()
    r, post, _speak = make(clock, search=Empty(), shelf=StoreFake())
    got = _signals(r)
    r.after_turn = turn_over.wait
    r.start(dict(CONTRACT))
    for _ in range(20):
        await asyncio.sleep(0)
    assert r.stop("r1") is True               # the search is over, the turn is not
    turn_over.set()
    await drain(r)
    (run,) = r.runs()
    assert run["stage"] == "stopped"
    assert got[-1][1]["stopped"] is True
    assert all("nothing came back" not in m["text"] for m in post.messages)


def test_a_short_topic_is_searched_even_when_every_word_is_a_stopword():
    """`The Who` searched nothing, then told them the search came back empty."""
    assert search_queries("The Who") == ["The Who"]
    assert search_queries("who are The Who")[0] == "who are The Who"
    # the filter is for the fallbacks: a link and only asking is still nothing
    assert search_queries("read https://example.com/a.html for me.") == []


async def test_a_run_on_the_who_searches_for_the_who(clock):
    search = Picky({"The Who": ["https://thewho.example/"]})
    fetcher = FakeFetcher()
    r, post, _speak = make(clock, search=search, fetcher=fetcher, shelf=FakeShelf())
    await r._job({**CONTRACT, "topic": "The Who"})
    assert search.queries == ["The Who"]
    assert fetcher.fetched == ["https://thewho.example/"]


def test_an_address_keeps_its_own_brackets_and_drops_the_sentences():
    wiki = "https://en.wikipedia.org/wiki/Python_(programming_language)"
    assert named_pages(f"read {wiki} please") == [wiki]
    assert search_queries(f"read {wiki} please") == []
    # a bracket the address did not open belongs to the sentence
    assert named_pages("see (https://example.com/a) for that") == [
        "https://example.com/a"]
    assert named_pages("en.wikipedia.org/wiki/Mercury_(planet).") == [
        "https://en.wikipedia.org/wiki/Mercury_(planet)"]
    assert named_pages("(it's at en.wikipedia.org/wiki/Mercury_(planet))") == [
        "https://en.wikipedia.org/wiki/Mercury_(planet)"]
    # the same span is fetched and taken out of the query — no half-address
    queries = search_queries(f"Python history {wiki}")
    assert queries and all("programming_language" not in q and "(" not in q
                           for q in queries)


async def test_a_bracketed_address_is_fetched_whole(clock):
    wiki = "https://en.wikipedia.org/wiki/Python_(programming_language)"
    search, fetcher = Picky(), FakeFetcher()
    r, _post, _speak = make(clock, search=search, fetcher=fetcher, shelf=FakeShelf())
    await r._job({**CONTRACT, "topic": f"read {wiki} please", "depth": 1})
    assert fetcher.fetched == [wiki]
    assert search.queries == []


async def test_a_failed_search_says_what_the_provider_said(clock):
    """A SearXNG refusal naming DuckDuckGo and its CAPTCHA reached the chat as
    `RuntimeError`, and the completion carried only the class name."""
    class Refused:
        async def search(self, query, k):
            raise RuntimeError("no results, and SearXNG says these engines did "
                               "not answer: duckduckgo (CAPTCHA)")

    r, post, _speak = make(clock, search=Refused(), shelf=FakeShelf())
    got = _signals(r)
    r.start(dict(CONTRACT))
    await drain(r)
    said = post.messages[0]["text"]
    assert "duckduckgo (CAPTCHA)" in said and "RuntimeError" not in said
    assert "duckduckgo (CAPTCHA)" in got[-1][1]["error"]
    (run,) = r.runs()
    assert "duckduckgo (CAPTCHA)" in run["error"]


def test_a_diagnostic_is_bounded_and_never_blank():
    from yurios.world.research import DIAGNOSTIC_CHARS, diagnostic
    long = diagnostic(RuntimeError("x " * 1000))
    assert len(long) <= DIAGNOSTIC_CHARS and long.endswith("…")
    assert diagnostic(RuntimeError()) == "RuntimeError"
    assert diagnostic(ValueError("line one\n  line two")) == "line one line two"


async def test_held_pages_carry_their_count_and_reason_to_the_mind(clock):
    """Every page held by the ceiling: the completion says why, so the telling
    can say pages were found and held — not that nothing was found."""
    r, post, _speak = make(clock, shelf=StoreFake())
    r.max_calls = 0
    got = _signals(r)
    r.start(dict(CONTRACT))
    await drain(r)
    done = got[-1][1]
    assert done["pages"] == 0 and done["held"] >= 1
    assert "ceiling" in done["held_why"]
    from yurios.mind.acts import research_tell_cue
    cue = research_tell_cue(done, "Grant")
    assert "held" in cue and "ceiling" in cue
    assert "came back empty" not in cue and "didn't get to read anything" not in cue


async def test_a_turn_that_starts_before_the_run_wakes_still_goes_first(clock):
    """One turn ended and the next began before the waiting run resumed: it
    posted with that turn in flight. `Runtime.wait_no_turn` checks again as
    it returns."""
    from types import SimpleNamespace

    from yurios.world.main import Runtime
    idle = asyncio.Event()                      # turn A is in flight
    rt = SimpleNamespace(turns_idle=idle)
    r, post, _speak = make(clock, search=Empty(), shelf=FakeShelf())
    r.after_turn = lambda: Runtime.wait_no_turn(rt)  # type: ignore[arg-type]
    r.start(dict(CONTRACT))
    for _ in range(20):
        await asyncio.sleep(0)
    idle.set()                                  # A ends…
    idle.clear()                                # …and B starts before the run resumes
    for _ in range(20):
        await asyncio.sleep(0)
    assert post.messages == [], "posted while turn B was in flight"
    idle.set()
    await drain(r)
    assert "nothing came back" in post.messages[0]["text"]


def test_named_pages_rejects_non_urls_and_degenerate_punctuation():
    assert named_pages("Node.js/Express tutorial") == []
    assert search_queries("Node.js/Express tutorial") == [
        "Node.js/Express tutorial", "Node.js Express tutorial"]
    assert named_pages("ASP.NET/Core migration") == []
    assert named_pages("Dr.Smith/Jones paper") == []
    assert named_pages("what is www.?") == []
    assert search_queries("what is www.?") == ["what is www.?", "www"]
    assert named_pages("try https://. here") == []
    assert named_pages("see foo@example.com/bar") == []
    assert named_pages("“https://example.com/a”—see") == ["https://example.com/a"]


async def test_left_out_named_pages_are_reported_when_read_pages_fail_or_hold(clock):
    class Never(FakeFetcher):
        async def fetch(self, url):
            raise RuntimeError("404")

    r, post, _speak = make(clock, search=Empty(), fetcher=Never(), shelf=FakeShelf())
    got = _signals(r)
    await r._job({**CONTRACT, "topic": THREE_NAMED, "depth": 1})
    assert "https://b.example/two" in post.messages[0]["text"]
    assert got[-1][1]["left_out"] == ["https://b.example/two", "https://c.example/three"]

    r, post, _speak = make(clock, search=Empty(), shelf=StoreFake())
    r.max_calls = 0
    got = _signals(r)
    await r._job({**CONTRACT, "topic": THREE_NAMED, "depth": 1})
    assert "https://b.example/two" in post.messages[0]["text"]
    assert "reading it would exceed" in post.messages[0]["text"]
    assert got[-1][1]["held"] == 1
    assert "reading it would exceed" in got[-1][1]["held_why"]
    assert got[-1][1]["left_out"] == ["https://b.example/two", "https://c.example/three"]


async def test_stopping_before_fetch_on_named_topic_says_stopped_looking(clock):
    r, post, _speak = make(clock, search=Empty(), shelf=StoreFake())
    got = _signals(r)
    r.start({**CONTRACT, "topic": THREE_NAMED, "depth": 2})
    assert r.stop("r1") is True
    await drain(r)
    assert "stopped looking into" in post.messages[-1]["text"]
    assert "already fetched" not in post.messages[-1]["text"]
    assert got[-1][1]["stopped"] is True and got[-1][1]["pages"] == 0


async def test_stopping_after_a_page_is_read_still_never_tells_back(clock):
    from yurios.mind.acts import research_to_tell
    turn_over = asyncio.Event()
    r, post, _speak = make(clock, shelf=StoreFake())
    got = _signals(r)
    r.after_turn = turn_over.wait
    r.start(dict(CONTRACT))
    for _ in range(50):
        await asyncio.sleep(0)
    assert r.stop("r1") is True
    turn_over.set()
    await drain(r)
    done = got[-1][1]
    assert done["stopped"] is True and done["pages"] >= 1
    assert not research_to_tell(done)


async def test_failed_search_is_surfaced_when_named_page_also_fails_to_open(clock):
    class Never(FakeFetcher):
        async def fetch(self, url):
            raise RuntimeError("404")

    r, post, _speak = make(clock, search=Boom(), fetcher=Never(), shelf=FakeShelf())
    got = _signals(r)
    r.start({**CONTRACT, "topic": "check https://dead.example/404 about quantum",
             "depth": 3})
    await drain(r)
    assert "searx is down" in post.messages[0]["text"]
    assert "searx is down" in got[-1][1]["error"]
    (run,) = r.runs()
    assert run["stage"] == "error" and "searx is down" in run["error"]


def test_a_shelved_page_reads_back_as_the_page(tmp_path):
    from yurios.world.research import as_document, shelf_digest, shelved_page
    url = "https://example.com/a"
    (tmp_path / f"web-a-page-{shelf_digest(url)}.md").write_text(
        as_document({"url": url, "title": "A page", "text": "Line one.\n\nLine two."},
                    retrieved="2026-12-06T14:42:01"), encoding="utf-8")
    assert shelved_page(tmp_path, url) == {
        "url": url, "title": "A page", "retrieved": "2026-12-06T14:42:01",
        "text": "Line one.\n\nLine two."}
    assert shelved_page(tmp_path, "https://example.com/b") is None
    assert shelved_page(tmp_path / "missing", url) is None
