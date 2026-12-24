"""`FileMemoryStore.recall` — the retrieval contract, on its own.

It had no test at all, which was survivable while one caller used it and is not
now that goal work asks it the same questions the conversation does (§22.4).

Note what is and is not asserted here. The similarity floor and the tombstone
filter decide *membership*, and both are pinned. Final *order* is MMR's — which
now ranks on the blended `similarity * salience * recency` it is handed, so
tuning `half_life_days` does move the list. It used to re-score from raw
similarity and throw that sort away, which is how a fifteen-day-old line took a
slot from an answer an hour old; `test_recency_decides_which_of_two_answers`
is that bug, pinned.
"""
from __future__ import annotations

import datetime

from yurios.app import vaultgit
from yurios.app.memory.store import FileMemoryStore

from .conftest import FakeEmbedder


def _store(tmp_path) -> FileMemoryStore:
    (tmp_path / "memory" / "semantic").mkdir(parents=True)
    (tmp_path / "soul").mkdir(parents=True)
    return FileMemoryStore(tmp_path, FakeEmbedder(), embed_dim=32)


def _put(store, id_: str, text: str, *, days_ago: float = 0.0,
         salience: float = 1.0) -> None:
    when = (datetime.datetime.now(datetime.UTC)
            - datetime.timedelta(days=days_ago))
    store.index.upsert(id=id_, kind="turn", text=text, source_path="t",
                       source_span="", created_at=when.isoformat(),
                       salience=salience,
                       embedding=store.embedder.embed([text])[0])


def test_an_empty_vault_recalls_nothing_rather_than_raising(tmp_path):
    assert _store(tmp_path).recall("anything at all", 6) == []


def test_recall_is_empty_while_the_embedder_is_still_loading(tmp_path):
    """A cold sentence-transformers load must not freeze the event loop
    (SPEC §2.4): until the weights land, recall is the empty-Vault path."""
    class Loading:
        ready = False
        dim = 32

        def embed(self, texts):
            raise AssertionError("recall must not wait on a load")

    (tmp_path / "memory" / "semantic").mkdir(parents=True)
    (tmp_path / "soul").mkdir(parents=True)
    store = FileMemoryStore(tmp_path, Loading(), embed_dim=32)
    store.index.upsert(id="x", kind="turn", text="the good knives",
                       source_path="t", source_span="",
                       created_at="2026-01-01T00:00:00+00:00",
                       salience=1.0, embedding=[1.0] + [0.0] * 31)
    assert store.recall("knives", 6) == []


def test_the_floor_drops_the_merely_unrelated(tmp_path):
    store = _store(tmp_path)
    _put(store, "near", "the good knives are in the second drawer")
    _put(store, "far", "trombones")
    got = [m.text for m in store.recall("where are the good knives", 6)]
    assert any("knives" in t for t in got)
    assert "trombones" not in got, \
        "retrieval_min_sim is what keeps the prompt from filling with noise"


def test_recall_diversifies_instead_of_returning_k_paraphrases(tmp_path):
    """MMR earns its place: the small load-bearing detail beats a third
    restatement of the thing she already said."""
    store = _store(tmp_path)
    _put(store, "a", "the good knives are in the second drawer")
    _put(store, "b", "the good knives are in the second drawer indeed")
    _put(store, "c", "the knives want sharpening before the good dinner")
    got = [m.text for m in store.recall("where are the good knives", 2)]
    assert len(got) == 2
    assert any("sharpening" in t for t in got), \
        "two paraphrases crowded out the one new fact"


def test_an_old_memory_fades_but_does_not_vanish(tmp_path):
    """Recency is a weight, not a cutoff — §6.4. Something from six months ago
    is still recallable when nothing newer answers the question."""
    store = _store(tmp_path)
    _put(store, "old", "the good knives are in the second drawer", days_ago=200)
    got = store.recall("where are the good knives", 6)
    assert [m.text for m in got] == ["the good knives are in the second drawer"]
    assert got[0].score < got[0].similarity, "the decay was not applied at all"


def test_a_tombstoned_memory_is_gone_from_every_future_prompt(tmp_path):
    store = _store(tmp_path)
    vaultgit.ensure_repo(tmp_path)          # forget() commits the tombstone
    _put(store, "secret", "the good knives are in the second drawer")
    assert store.recall("where are the good knives", 6)
    store.forget("the good knives are in the second drawer")
    assert not [m for m in store.recall("where are the good knives", 6)
                if "knives" in m.text], "forgetting has to reach recall"


def test_recency_decides_which_of_two_answers_is_recalled(tmp_path):
    """MMR chooses on the blend, not raw similarity.

    Two memories answer the question equally well and only their age differs.
    While `_mmr` re-scored from `similarity`, the sort by
    `similarity * salience * recency` above it was dead code and the older one
    could win — recency was computed, reported on `Memory.score`, and never
    allowed to decide anything.
    """
    store = _store(tmp_path)
    _put(store, "stale", "the good knives are in the second drawer",
         days_ago=120)
    _put(store, "fresh", "the good knives are in the second drawer",
         days_ago=0)
    got = store.recall("where are the good knives", 1)
    assert len(got) == 1
    age_days = (datetime.datetime.now(datetime.UTC)
                - datetime.datetime.fromisoformat(got[0].created_at)).days
    assert age_days < 1, \
        f"recall returned the {age_days}-day-old copy over today's"


def test_the_answer_to_a_question_is_not_buried_as_a_duplicate_of_it(tmp_path):
    """The shape that cost a promised photograph.

    She asks something; they answer; the two turns are near-identical in
    embedding space *because* one answers the other. Recall is then probed with
    text containing the question, so the question's own turn scores best — and
    MMR docks the answer for being a duplicate of it. Caller-side, goal work
    drops the echo (mind/goalwork.py); here the floor is simply that both can
    be returned when there is room for both.
    """
    store = _store(tmp_path)
    _put(store, "asked", "do you want the private one or the one that hangs")
    _put(store, "answered", "I want the private one, only I can see it")
    got = [m.text for m in store.recall(
        "do you want the private one or the one that hangs", 2)]
    assert any("I want the private one" in t for t in got), \
        f"the reply to the question never came back: {got}"


def test_a_line_written_many_times_is_recalled_once(tmp_path):
    """MMR only discounts a verbatim repeat, so six copies of one journal line
    once took all six slots and crowded out everything else (§2.1)."""
    store = _store(tmp_path)
    for n in range(6):
        _put(store, f"dup{n}", "finished something I'd started: a selfie she took",
             days_ago=n)
    _put(store, "other", "took a selfie by the window for the raincheck")
    got = [m.text for m in store.recall("a selfie she took", 6)]
    assert got.count("finished something I'd started: a selfie she took") == 1
    assert "took a selfie by the window for the raincheck" in got


# --- what a prompt she answers from is given (§2.1) ---------------------------

def _said(store, text: str, k: int = 6) -> list[str]:
    return [m.text for m in store.recall(text, k, her_replies=False)]


def test_a_recalled_exchange_leaves_her_old_reply_behind(tmp_path):
    """Shown an old message and her answer to it, she gave the answer again:
    18 near-copies in 20 live, and none once her half was gone."""
    store = _store(tmp_path)
    store.char_name = "Yuri"
    _put(store, "a", "Sam: goodnight\nYuri: Sleep well. I'll be by the window.")
    assert _said(store, "goodnight") == ["Sam: goodnight"]
    both = store.recall("goodnight", 6)
    assert "by the window" in both[0].text          # goal work still reads both


def test_an_exchange_filed_under_an_older_name_of_hers_loses_her_half_too(tmp_path):
    store = _store(tmp_path)
    store.char_name = "Yuri"
    _put(store, "a", "Sam: goodnight\nRikku: Sleep well.")
    assert _said(store, "goodnight") == ["Sam: goodnight"]


def test_what_is_not_an_exchange_comes_back_whole(tmp_path):
    store = _store(tmp_path)
    store.char_name = "Yuri"
    _put(store, "did", "I took a photo of the good knives")
    store.index.upsert(id="sum", kind="summary", source_path="t", source_span="",
                       text="Sam bought good knives.\nYuri: teased him about it.",
                       created_at="2026-12-24T00:00:00+00:00", salience=1.0,
                       embedding=store.embedder.embed(["the good knives"])[0])
    got = _said(store, "the good knives")
    assert "I took a photo of the good knives" in got
    assert "Sam bought good knives.\nYuri: teased him about it." in got


def test_a_month_of_goodnights_takes_one_place_and_not_the_whole_pool(tmp_path):
    store = _store(tmp_path)
    store.char_name = "Yuri"
    for d in range(30):
        _put(store, f"n{d}", f"Sam: goodnight\nYuri: goodnight {d}", days_ago=d)
    _put(store, "other", "Sam: goodnight is what my gran said\nYuri: I like her.")
    got = _said(store, "goodnight")
    assert got.count("Sam: goodnight") == 1
    assert "Sam: goodnight is what my gran said" in got


async def test_a_forgotten_reply_still_hides_the_exchange_it_was_in(tmp_path):
    """The policy reads the whole exchange, before her half is taken off it."""
    store = _store(tmp_path)
    store.char_name = "Yuri"
    _put(store, "a", "Sam: goodnight\nYuri: Sleep well, wizard.")
    vaultgit.ensure_repo(tmp_path)
    store.forget("wizard")
    assert await store.arecall("goodnight", 6, her_replies=False) == []


async def test_her_next_reply_is_not_shown_the_one_she_gave_last_time(cfg, seeded_vault):
    """Through the room's own prompt, not only the store's argument."""
    from .conftest import make_mind
    from yurios.app.memory.store import Record

    rig = make_mind(cfg, seeded_vault)
    store = rig.mind.store
    when = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
    await store.remember(Record("yesterday", 0, "I'm home from the ferry",
                                "Shoes off, the kettle is on.", ts=when))
    _soul, prompt = await rig.mind.brain._assemble(
        "today", "I'm home from the ferry", window=[], lore=[])
    system = prompt.messages[0]["content"]
    assert "## THINGS THAT MAY BE RELEVANT" in system
    recalled = system.split("## THINGS THAT MAY BE RELEVANT")[1].split("\n## ")[0]
    assert "I'm home from the ferry" in recalled
    assert "kettle is on" not in system
