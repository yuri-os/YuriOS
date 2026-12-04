"""The cards in the install's `cards/` folder, as the import dialog lists them (SPEC §30.8)."""
from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from tests.conftest import FakeEmbedder
from tests.support.cards import card_data, png_bytes, png_card, wrapper
from yurios.characters import CharacterRegistry, shipped
from yurios.world.config import Config
from yurios.world.host import create_host_app


def _write(folder, filename, **fields):
    (folder / filename).write_bytes(png_card(wrapper(card_data(**fields)), size=(20, 30)))


@pytest.fixture
def cards(tmp_path, monkeypatch):
    folder = tmp_path / "cards"
    folder.mkdir()
    monkeypatch.setattr(shipped, "CARDS_DIR", folder)
    return folder


@pytest.fixture
def node(tmp_path, cards):
    cfg = Config(_env_file=None, data_dir=tmp_path / "data",
                 telegram_bot_token="", telegram_chat_id="")
    registry = CharacterRegistry(tmp_path / "data")
    with TestClient(create_host_app(cfg, registry, embedder=FakeEmbedder())) as client:
        yield client, registry


def test_the_listing_reads_who_each_card_is_and_what_she_carries(cards):
    _write(cards, "b.png", name="Bee", creator="Lab", character_version="2.0.0",
           creator_notes="  A long\n\nnote " + "word " * 100,
           extensions={"yurios": {"blocks": {"slow-burn": {}, "mood-weather": {}}}})
    _write(cards, "A.png", name="Ay")
    (cards / "README.md").write_text("not a card")
    (cards / "nested").mkdir()
    _write(cards / "nested", "c.png", name="Deep")

    page = shipped.page()

    assert page["total"] == 2
    assert [c["file"] for c in page["cards"]] == ["A.png", "b.png"]
    bee = page["cards"][1]
    assert (bee["name"], bee["creator"], bee["version"]) == ("Bee", "Lab", "2.0.0")
    assert bee["blocks"] == ["mood-weather", "slow-burn"]
    assert bee["note"].startswith("A long note word")
    assert bee["note"].endswith("…") and len(bee["note"]) <= shipped.NOTE_CHARS + 1
    assert "error" not in bee and bee["mtime_ns"] > 0


def test_a_page_parses_only_its_own_cards_and_counts_them_all(cards, monkeypatch):
    for index in range(23):
        _write(cards, f"card{index:02d}.png", name=f"Card {index}")
    parsed = []
    real = shipped.describe
    monkeypatch.setattr(shipped, "describe", lambda path: parsed.append(path.name) or real(path))

    page = shipped.page(offset=20, limit=10)

    assert page["total"] == 23 and page["offset"] == 20
    assert [c["name"] for c in page["cards"]] == ["Card 20", "Card 21", "Card 22"]
    assert parsed == ["card20.png", "card21.png", "card22.png"]


def test_a_card_the_parser_refuses_is_listed_with_its_reason(cards):
    (cards / "plain.png").write_bytes(png_bytes())
    _write(cards, "nameless.png", name="")

    rows = {c["file"]: c for c in shipped.page()["cards"]}

    assert rows["plain.png"]["error"] and rows["plain.png"]["name"] == "plain"
    assert rows["nameless.png"]["error"] == "card has no character name"


def test_no_cards_folder_lists_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(shipped, "CARDS_DIR", tmp_path / "missing")
    assert shipped.page() == {"cards": [], "total": 0, "offset": 0, "limit": 10}


def test_a_name_resolves_only_to_a_file_the_listing_holds(cards, tmp_path):
    _write(cards, "yuri.png", name="Yuri")
    (tmp_path / "outside.png").write_bytes(png_bytes())

    assert shipped.card_path("yuri.png") == cards / "yuri.png"
    assert shipped.card_path("../outside.png") is None
    assert shipped.card_path("yuri") is None


def test_importing_a_shipped_card_lands_her_under_review(node, cards):
    client, registry = node
    _write(cards, "yuri.png", name="Yuri")

    listing = client.get("/api/cards").json()
    assert listing["total"] == 1 and listing["cards"][0]["name"] == "Yuri"

    response = client.post("/api/cards/yuri.png/import")

    assert response.status_code == 200, response.text
    character = response.json()["character"]
    assert character["name"] == "Yuri"
    assert character["review_required"] is True
    record = registry.get(character["id"])
    assert record is not None and record.lifecycle.enabled is False
    # the same bytes an upload of the file would have kept (§30.2)
    assert (record.paths.root / "source-card.png").read_bytes() == (cards / "yuri.png").read_bytes()


def test_a_shipped_card_has_a_thumbnail(node, cards):
    client, _ = node
    _write(cards, "yuri.png", name="Yuri")

    response = client.get("/api/cards/yuri.png/thumb?v=1")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    assert response.content[:4] == b"RIFF"


def test_a_name_off_the_listing_is_refused(node, cards):
    client, registry = node
    _write(cards, "yuri.png", name="Yuri")

    assert client.post("/api/cards/wren.png/import").status_code == 404
    assert client.get("/api/cards/wren.png/thumb").status_code == 404
    assert list(registry) == []


def test_a_card_that_will_not_import_says_why(node, cards):
    client, registry = node
    (cards / "plain.png").write_bytes(png_bytes())

    response = client.post("/api/cards/plain.png/import")

    assert response.status_code == 400
    assert response.json()["detail"]
    assert list(registry) == []


def test_the_shipped_folder_holds_readable_cards():
    """The real `cards/`: every file in it is a card the importer would take."""
    rows = shipped.page(limit=shipped.MAX_PAGE)["cards"]
    assert rows, "cards/ ships at least the canonical Yuri"
    assert [r["file"] for r in rows if r.get("error")] == []
    assert any(r["file"] == "yuri.png" for r in rows)
