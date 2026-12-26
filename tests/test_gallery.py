"""Her gallery (SPEC §7.6) — the shelf as a paged reader, and the score sidecar.

The reader half runs on files alone: a directory of PNGs and the forge's own
`generations.jsonl` beside them, which is exactly what `world/selfies.py`
leaves behind. The route half runs the same reader through the app, because the
one thing a panel must never do is disagree with the files.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

from yurios.world import gallery

pytest.importorskip("fastapi")
from starlette.testclient import TestClient                   # noqa: E402

from yurios.desktop.voice.backends.fakes import FakeBrain     # noqa: E402
from yurios.world.main import create_app                      # noqa: E402


def shelve(directory, name: str, **meta) -> dict:
    """One saved render: the PNG, its sidecar, and the appended ledger line —
    the three things `_write_provenance` leaves on disk."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_bytes(b"\x89PNG\r\n\x1a\n" + name.encode())
    row = {"image": name, "backend": "mock", "model": "mock/sdxl",
           "created_at": "2026-08-20T21:00:00", "seed": 7,
           "prompt": "a prompt", "negative": "", **meta}
    (directory / name).with_suffix(".json").write_text(
        json.dumps(row) + "\n", encoding="utf-8")
    with (directory / gallery.LEDGER).open("a", encoding="utf-8") as ledger:
        ledger.write(json.dumps(row) + "\n")
    return row


@pytest.fixture
def shelf(tmp_path):
    directory = tmp_path / "selfies"
    for n in range(5):
        shelve(directory, f"{1000 + n}-shot{n}.png", seed=n,
               template={"scene": "window", "mood": "quiet"})
    return directory


# ---- the reader --------------------------------------------------------------

def test_an_empty_shelf_is_an_empty_page_not_an_error(tmp_path):
    page = gallery.page(tmp_path / "never-rendered")
    assert page == {"items": [], "page": 0, "limit": gallery.DEFAULT_LIMIT,
                    "has_more": False, "total": 0, "rated": 0}


def test_pages_are_newest_first_and_say_when_there_is_more(shelf):
    first = gallery.page(shelf, limit=2)
    assert [item["name"] for item in first["items"]] == \
        ["1004-shot4.png", "1003-shot3.png"]
    assert first["has_more"] and first["total"] == 5

    second = gallery.page(shelf, page=1, limit=2)
    assert [item["name"] for item in second["items"]] == \
        ["1002-shot2.png", "1001-shot1.png"]
    assert second["has_more"]

    last = gallery.page(shelf, page=2, limit=2)
    assert [item["name"] for item in last["items"]] == ["1000-shot0.png"]
    assert not last["has_more"]
    assert gallery.page(shelf, page=3, limit=2)["items"] == []


def test_a_tile_carries_the_provenance_and_her_words_for_the_shot(shelf):
    shelve(shelf, "2000-picture.png", template={"look": "the rain, from above"})
    tile = gallery.page(shelf, limit=1)["items"][0]
    assert tile["name"] == "2000-picture.png"
    assert tile["url"] == "/selfies/2000-picture.png"      # the page scopes it
    assert tile["caption"] == "the rain, from above"       # her words win
    assert tile["backend"] == "mock" and tile["seed"] == 7
    assert tile["prompt"] == "a prompt" and tile["bytes"] > 0
    assert tile["score"] is None and tile["rated_at"] is None
    # a shot she never described falls back to the slots she named, in the
    # order selfies.py announces them
    assert gallery.page(shelf, page=1, limit=1)["items"][0]["caption"] == \
        "window, quiet"


def test_a_deleted_image_leaves_no_hole_in_the_page(shelf):
    (shelf / "1003-shot3.png").unlink()
    page = gallery.page(shelf, limit=2)
    # filtered inside the pager: still a full page, and the count follows disk
    assert [item["name"] for item in page["items"]] == \
        ["1004-shot4.png", "1002-shot2.png"]
    assert page["total"] == 4


def test_the_limit_is_bounded_and_the_page_never_goes_negative(shelf):
    assert gallery.page(shelf, limit=10_000)["limit"] == gallery.MAX_LIMIT
    assert gallery.page(shelf, limit=0)["limit"] == 1
    assert gallery.page(shelf, page=-3)["page"] == 0


# ---- the score sidecar -------------------------------------------------------

def test_a_score_is_appended_and_the_last_line_wins(shelf):
    gallery.rate(shelf, "1000-shot0.png", 4)
    gallery.rate(shelf, "1000-shot0.png", 9)
    assert gallery.ratings(shelf)["1000-shot0.png"]["score"] == 9
    # provenance is untouched: opinion never edits the record of the render
    ledger = (shelf / gallery.LEDGER).read_text(encoding="utf-8")
    assert "score" not in ledger
    assert len((shelf / gallery.RATINGS).read_text(
        encoding="utf-8").strip().splitlines()) == 2


def test_null_takes_a_rating_back(shelf):
    gallery.rate(shelf, "1001-shot1.png", 8)
    gallery.rate(shelf, "1001-shot1.png", None)
    assert gallery.ratings(shelf) == {}
    assert gallery.page(shelf, limit=5)["rated"] == 0


def test_scores_land_on_the_tiles_they_belong_to(shelf):
    gallery.rate(shelf, "1004-shot4.png", 10)
    page = gallery.page(shelf, limit=2)
    assert page["items"][0]["score"] == 10
    assert page["items"][0]["rated_at"]
    assert page["items"][1]["score"] is None
    assert page["rated"] == 1


@pytest.mark.parametrize("score", [0, 11, -2])
def test_a_score_outside_one_to_ten_is_refused(shelf, score):
    with pytest.raises(ValueError):
        gallery.rate(shelf, "1000-shot0.png", score)
    assert not (shelf / gallery.RATINGS).exists()


@pytest.mark.parametrize("name", ["", "nope.png", "../secret.png",
                                  "sub/1000-shot0.png"])
def test_only_a_file_on_the_flat_shelf_can_be_rated(shelf, name):
    (shelf.parent / "secret.png").write_bytes(b"not hers")
    with pytest.raises(gallery.UnknownShot):
        gallery.rate(shelf, name, 5)


def test_a_hand_broken_sidecar_line_unrates_rather_than_crashing(shelf):
    gallery.rate(shelf, "1002-shot2.png", 6)
    with (shelf / gallery.RATINGS).open("a", encoding="utf-8") as sidecar:
        sidecar.write('{"image": "1002-shot2.png", "score": "great"}\n')
        sidecar.write("{not json at all\n")
    assert gallery.ratings(shelf) == {}


# ---- the routes, over the real app -------------------------------------------

@pytest.fixture
def client(cfg):
    app = create_app(cfg.model_copy(update={"tools_backend": "off"}),
                     brain=FakeBrain())
    with TestClient(app) as served:
        served.app = app
        yield served


def test_the_route_pages_the_shelf_and_the_bytes_still_come_from_selfies(client, cfg):
    for n in range(3):
        shelve(cfg.selfie_dir, f"{1000 + n}-shot{n}.png")
    body = client.get("/api/gallery", params={"limit": 2}).json()
    assert [item["name"] for item in body["items"]] == \
        ["1002-shot2.png", "1001-shot1.png"]
    assert body["has_more"] and body["total"] == 3
    # the tile's url is the transcript's own selfie route, and it serves
    picture = client.get(body["items"][0]["url"])
    assert picture.status_code == 200 and picture.content.startswith(b"\x89PNG")


def test_rating_over_the_route_lands_on_the_next_page_and_the_bus(
        client, cfg, monkeypatch):
    shelve(cfg.selfie_dir, "1000-shot0.png")
    published: list[tuple[str, dict]] = []
    monkeypatch.setattr(client.app.state.rt.hub, "publish",
                        lambda type_, payload: published.append((type_, payload)))

    saved = client.post("/api/gallery/rate",
                        json={"name": "1000-shot0.png", "score": 8})
    assert saved.status_code == 200
    assert saved.json()["rating"]["score"] == 8
    # the other open room hears about it (world/hub.py), the way a desk write does
    assert published == [("gallery", {"action": "rate", **saved.json()["rating"]})]
    assert client.get("/api/gallery").json()["items"][0]["score"] == 8

    cleared = client.post("/api/gallery/rate",
                          json={"name": "1000-shot0.png", "score": None})
    assert cleared.status_code == 200
    assert client.get("/api/gallery").json()["items"][0]["score"] is None


def test_owner_selfie_starts_the_lab_and_skips_chat(client, cfg):
    import time

    response = client.post("/api/selfie", json={
        "scene": "window", "style": "ink", "rating": "sensitive", "mode": "minimal", "avoid": "fog"})
    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == "selfie" and body["status"] == "started"
    for _ in range(40):
        page = client.get("/api/gallery").json()
        if page["items"]:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("owner selfie never reached the gallery")
    name = page["items"][0]["name"]
    assert name.endswith(".png")
    meta = json.loads((cfg.selfie_dir / name).with_suffix(".json").read_text())
    assert meta["plan"]["mode"] == "minimal" and meta["prompt"].endswith("ink")
    assert meta["negative"].startswith("fog")
    assert meta["plan"]["rating"] == "sensitive" and "sensitive" in meta["prompt"]
    assert "wardrobe" not in meta["template"]


def test_owner_picture_refuses_an_empty_subject(client):
    response = client.post("/api/picture", json={"subject": "   "})
    assert response.status_code == 422


def test_owner_camera_is_gone_when_the_backend_is_off(cfg):
    app = create_app(cfg.model_copy(update={"selfie_backend": "off",
                                            "tools_backend": "off"}),
                     brain=FakeBrain())
    with TestClient(app) as served:
        denied = served.post("/api/selfie", json={"scene": "window"})
        assert denied.status_code == 409
        assert "off" in denied.json()["detail"]


def test_the_route_refuses_a_score_for_a_picture_that_is_not_there(client, cfg):
    cfg.selfie_dir.mkdir(parents=True, exist_ok=True)
    gone = client.post("/api/gallery/rate", json={"name": "ghost.png", "score": 5})
    assert gone.status_code == 404


@pytest.mark.parametrize("score", [0, 11, "9", True])
def test_the_route_refuses_a_score_that_is_not_one_to_ten(client, cfg, score):
    shelve(cfg.selfie_dir, "1000-shot0.png")
    refused = client.post("/api/gallery/rate",
                          json={"name": "1000-shot0.png", "score": score})
    assert refused.status_code == 422
    assert not (cfg.selfie_dir / gallery.RATINGS).exists()


# --- what she hasn't sent (SPEC §18.2a) ---------------------------------------
#
# Live, 6 Oct: three of the night's pictures landed in the gallery, two of them
# the best she had taken, and nothing anywhere said they existed. The list is
# the shelf less everything the conversation ever carried.

#: A morning after the renders below (02:10 on 6 Oct), so they are on the list
#: with their 30 days nearly whole — local, as the ledger stamps them.
DAY_AFTER = datetime.datetime(2026, 10, 6, 9, 0).timestamp()


def _unsent(shelf, chat, now=DAY_AFTER) -> gallery.Unsent:
    return gallery.Unsent(shelf, chat, now=lambda: now)


def _render(shelf: Path, name: str, **row) -> None:
    shelf.mkdir(parents=True, exist_ok=True)
    (shelf / name).write_bytes(b"\x89PNG")
    line = {"image": name, "created_at": "2026-10-06T02:10:53",
            "template": {"look": f"the look of {name}"}, **row}
    with (shelf / "generations.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


def _said(chat: Path, **entry) -> None:
    chat.parent.mkdir(parents=True, exist_ok=True)
    with chat.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"id": "x", "role": "assistant", "text": "", **entry})
                + "\n")


def _refs(unsent: gallery.Unsent) -> list[str]:
    return [shot["ref"] for shot in unsent.pictures()]


def test_unsent_is_the_shelf_less_what_the_chat_carried(tmp_path):
    shelf, chat = tmp_path / "selfies", tmp_path / "state" / "conversation.jsonl"
    _render(shelf, "1-night.png", selfie_id="night", kind="selfie", by="mind")
    _render(shelf, "2-yours.png", selfie_id="yours", by="owner")
    _render(shelf, "3-legacy.png", selfie_id="legacy")
    _render(shelf, "4-sent.png", selfie_id="sent", kind="selfie")
    _render(shelf, "5-gone.png", selfie_id="gone")
    (shelf / "5-gone.png").unlink()
    _said(chat, image_url="/selfies/4-sent.png", selfie_id="sent")

    shots = _unsent(shelf, chat).pictures()
    assert [s["ref"] for s in shots] == ["night", "legacy"]
    night, legacy = shots
    assert night == {"ref": "night", "name": "1-night.png",
                     "url": "/selfies/1-night.png", "selfie_id": "night",
                     "kind": "selfie", "when": "2026-10-06 02:10",
                     "caption": "the look of 1-night.png", "days_left": 30}
    assert legacy["kind"] == "picture", "an unrecorded camera is a 'picture'"


def test_unsent_reads_on_from_where_it_stopped(tmp_path):
    shelf, chat = tmp_path / "selfies", tmp_path / "state" / "conversation.jsonl"
    _render(shelf, "1-a.png", selfie_id="a")
    _said(chat, text="hello")
    unsent = _unsent(shelf, chat)
    assert _refs(unsent) == ["a"]

    _render(shelf, "2-b.png", selfie_id="b")
    assert _refs(unsent) == ["a", "b"]
    _said(chat, image_url="/selfies/1-a.png")
    assert _refs(unsent) == ["b"]
    # half a line is left for the next read, not lost
    with chat.open("a", encoding="utf-8") as f:
        f.write('{"id": "y", "image_url": "/selfies/2-')
    assert _refs(unsent) == ["b"]
    with chat.open("a", encoding="utf-8") as f:
        f.write('b.png"}\n')
    assert _refs(unsent) == []


def test_a_rewritten_conversation_is_read_again_from_the_top(tmp_path):
    shelf, chat = tmp_path / "selfies", tmp_path / "state" / "conversation.jsonl"
    _render(shelf, "1-a.png", selfie_id="a")
    _said(chat, image_url="/selfies/1-a.png", text="a long line " * 20)
    unsent = _unsent(shelf, chat)
    assert _refs(unsent) == []
    chat.write_text(json.dumps({"id": "z", "text": "compacted"}) + "\n")
    assert _refs(unsent) == ["a"]


def test_a_shared_render_id_is_listed_and_found_by_file(tmp_path):
    """A night re-run makes a second `dream-<day>`; her list must name each."""
    shelf = tmp_path / "selfies"
    _render(shelf, "1-dream-2026-08-19.png", selfie_id="dream-2026-08-19")
    _render(shelf, "2-dream-2026-08-19.png", selfie_id="dream-2026-08-19")
    _render(shelf, "3-cb7ec091.png", selfie_id="cb7ec091")
    unsent = _unsent(shelf, None)
    assert _refs(unsent) == ["1-dream-2026-08-19", "2-dream-2026-08-19",
                             "cb7ec091"]
    assert unsent.find("2-dream-2026-08-19")["name"] == "2-dream-2026-08-19.png"
    assert unsent.find("dream-2026-08-19") is None, "ambiguous, so refused"
    assert unsent.find("cb7ec091")["name"] == "3-cb7ec091.png"
    assert unsent.find("3-cb7ec091.png")["ref"] == "cb7ec091"
    assert unsent.find("nope") is None and unsent.find("") is None


def test_a_picture_marked_seen_leaves_the_list(tmp_path):
    """Most of what was stranded before the list existed had been looked at in
    the gallery; the owner's word takes it off without posting it again."""
    shelf, chat = tmp_path / "selfies", tmp_path / "state" / "conversation.jsonl"
    _render(shelf, "1-a.png", selfie_id="a")
    _render(shelf, "2-b.png", selfie_id="b")
    _said(chat, text="hello")
    unsent = _unsent(shelf, chat)
    assert _refs(unsent) == ["a", "b"]

    rows = gallery.mark_seen(shelf, ["1-a.png"])
    assert rows[0]["image"] == "1-a.png" and rows[0]["by"] == "user"
    assert _refs(unsent) == ["b"]
    # a conversation rewritten from the top forgets nothing the owner said
    chat.write_text(json.dumps({"id": "z", "text": "c"}) + "\n")
    assert _refs(unsent) == ["b"]
    with pytest.raises(gallery.UnknownShot):
        gallery.mark_seen(shelf, ["9-not-here.png"])


# --- a list that neither forgets a delivery nor grows forever (§18.2a) --------
#
# Live, 30 Nov: her conversation log had been compacted to its newest 2000
# lines, which started on 22 Sep — and 23 pictures she sent in August and
# September were back on her list, each one told to her as never shown.

def test_a_delivery_outlives_the_conversation_that_carried_it(tmp_path):
    shelf, chat = tmp_path / "selfies", tmp_path / "state" / "conversation.jsonl"
    _render(shelf, "1-a.png", selfie_id="a")
    _render(shelf, "2-b.png", selfie_id="b")
    _said(chat, image_url="/selfies/1-a.png")
    assert gallery.note_sent(shelf, "/selfies/1-a.png")["by"] == "chat"
    unsent = _unsent(shelf, chat)
    assert _refs(unsent) == ["b"]

    # the log keeps its newest lines and lets the rest go
    chat.write_text(json.dumps({"id": "z", "text": "compacted"}) + "\n")
    assert _refs(unsent) == ["b"], "the record of it is not the log"
    assert _refs(_unsent(shelf, chat)) == ["b"], "…nor after a restart"


def test_only_one_of_her_pictures_is_recorded_as_sent(tmp_path):
    shelf = tmp_path / "selfies"
    _render(shelf, "1-a.png", selfie_id="a")
    assert gallery.note_sent(shelf, "/uploads/yours.png") is None
    assert gallery.note_sent(shelf, "/selfies/9-not-here.png") is None
    assert gallery.note_sent(shelf, None) is None
    assert gallery.note_sent(tmp_path / "no-shelf", "/selfies/1-a.png") is None
    assert gallery.seen_marks(shelf) == {}


def test_a_picture_leaves_the_list_when_its_days_run_out(tmp_path):
    shelf = tmp_path / "selfies"
    _render(shelf, "1-a.png", selfie_id="a")          # made 6 Oct, 02:10:53
    at = lambda *when: datetime.datetime(2026, *when).timestamp()  # noqa: E731

    def left(now):
        return [s["days_left"] for s in _unsent(shelf, None, now).pictures()]

    assert left(at(10, 6, 2, 10, 53)) == [30]
    assert left(at(10, 6, 9, 0)) == [30]
    assert left(at(10, 7, 2, 10, 53)) == [29]
    assert left(at(11, 4, 9, 0)) == [1], "its last day"
    assert left(at(11, 5, 2, 10, 52)) == [1]
    assert left(at(11, 5, 2, 10, 53)) == [], "thirty days to the second"
    assert left(at(10, 1, 0, 0)) == [30], "a render from the future is new"
    assert _unsent(shelf, None, at(11, 5, 2, 10, 53)).find("a") is None, \
        "and she can no longer send it by its id"


def test_her_prompt_says_how_many_days_each_has_left(tmp_path):
    shelf = tmp_path / "selfies"
    _render(shelf, "1-a.png", selfie_id="a")
    _render(shelf, "2-b.png", selfie_id="b", created_at="2026-09-07T03:00:00")
    unsent = _unsent(shelf, None)
    assert unsent.days_left() == {"1-a.png": 30, "2-b.png": 1}


def test_the_owner_can_take_their_own_mark_back_but_not_a_delivery(tmp_path):
    shelf = tmp_path / "selfies"
    _render(shelf, "1-a.png", selfie_id="a")
    _render(shelf, "2-b.png", selfie_id="b")
    unsent = _unsent(shelf, None)

    gallery.mark_seen(shelf, ["1-a.png"])
    assert _refs(unsent) == ["b"]
    gallery.mark_seen(shelf, ["1-a.png"], seen=False)
    assert _refs(unsent) == ["a", "b"], "a wrong click undone"

    gallery.note_sent(shelf, "/selfies/2-b.png")
    gallery.mark_seen(shelf, ["2-b.png"], seen=False)
    assert _refs(unsent) == ["a"], "the chat carrying it is not an opinion"
    marks = gallery.seen_marks(shelf)
    assert set(marks) == {"2-b.png"} and marks["2-b.png"]["by"] == "chat"


def test_a_delivery_is_dated_by_the_first_time_it_was_sent(tmp_path):
    shelf = tmp_path / "selfies"
    _render(shelf, "1-a.png", selfie_id="a")
    gallery.mark_seen(shelf, ["1-a.png"], now=1_000.0)
    gallery.note_sent(shelf, "/selfies/1-a.png", now=2_000.0)
    gallery.note_sent(shelf, "/selfies/1-a.png", now=3_000.0)
    gallery.mark_seen(shelf, ["1-a.png"], now=4_000.0)
    mark = gallery.seen_marks(shelf)["1-a.png"]
    assert mark == {"by": "chat", "at": "1970-01-01T00:33:20+00:00"}


def test_a_tile_says_where_its_picture_went(tmp_path):
    shelf = tmp_path / "selfies"
    for name in ("1-sent.png", "2-seen.png", "3-waiting.png"):
        _render(shelf, name, selfie_id=name[2:-4])
    gallery.note_sent(shelf, "/selfies/1-sent.png", now=1_000.0)
    gallery.mark_seen(shelf, ["2-seen.png"], now=2_000.0)
    items = {item["name"]: item for item in gallery.page(
        shelf, unsent=_unsent(shelf, None).days_left())["items"]}
    assert items["1-sent.png"]["seen_by"] == "chat"
    assert items["2-seen.png"]["seen_by"] == "user"
    assert items["2-seen.png"]["seen_at"] == "1970-01-01T00:33:20+00:00"
    assert items["3-waiting.png"]["unsent_days_left"] == 30
    assert items["3-waiting.png"]["seen_by"] is None
    assert items["1-sent.png"]["unsent_days_left"] is None


def test_posting_one_of_her_pictures_records_it_as_sent(client, cfg, monkeypatch):
    shelve(cfg.selfie_dir, "1000-shot0.png")
    rt = client.app.state.rt
    published: list[tuple[str, dict]] = []
    monkeypatch.setattr(rt.hub, "publish",
                        lambda type_, payload: published.append((type_, payload)))

    rt.post_message("assistant", "", image_url="/selfies/1000-shot0.png")
    rt.post_message("user", "", image_url="/uploads/yours.png")
    rt.post_message("assistant", "no picture")

    assert gallery.seen_marks(cfg.selfie_dir)["1000-shot0.png"]["by"] == "chat"
    types = [type_ for type_, _ in published]
    assert types == ["gallery", "message", "message", "message"], \
        "the record is written, and said, before the line is"
    assert published[0][1]["action"] == "seen"
    assert published[0][1]["image"] == "1000-shot0.png"


def test_they_have_seen_this_over_the_route(client, cfg, monkeypatch):
    shelve(cfg.selfie_dir, "1000-shot0.png", created_at="2026-10-06T02:10:53")
    rt = client.app.state.rt
    monkeypatch.setattr(rt.unsent, "now", lambda: DAY_AFTER)
    published: list[tuple[str, dict]] = []
    monkeypatch.setattr(rt.hub, "publish",
                        lambda type_, payload: published.append((type_, payload)))
    tile = lambda: client.get("/api/gallery").json()["items"][0]  # noqa: E731
    assert tile()["unsent_days_left"] == 30 and tile()["seen_by"] is None

    saved = client.post("/api/gallery/seen", json={"name": "1000-shot0.png"})
    assert saved.status_code == 200
    seen = saved.json()["seen"]
    assert seen["seen"] is True and seen["by"] == "user" and seen["at"]
    assert seen["days_left"] is None
    assert published == [("gallery", {"action": "seen", "image": "1000-shot0.png",
                                      **seen})]
    assert tile()["unsent_days_left"] is None and tile()["seen_by"] == "user"

    undone = client.post("/api/gallery/seen",
                         json={"name": "1000-shot0.png", "seen": False}).json()
    assert undone["seen"] == {"image": "1000-shot0.png", "seen": False,
                              "by": None, "at": None, "days_left": 30}
    assert tile()["unsent_days_left"] == 30

    gone = client.post("/api/gallery/seen", json={"name": "ghost.png"})
    assert gone.status_code == 404


def test_filter_precedes_pagination_and_uses_delivery_ledger(tmp_path):
    for name in ("old.png", "middle.png", "new.png"):
        shelve(tmp_path, name)
    gallery.rate(tmp_path, "new.png", 8)
    gallery.mark_seen(tmp_path, ["middle.png"], seen=True, now=DAY_AFTER)
    for view, first in [("unrated", "middle.png"), ("seen", "middle.png"), ("waiting", "old.png")]:
        page = gallery.page(tmp_path, limit=1, view=view, unsent={"old.png": 2})
        assert [item["name"] for item in page["items"]] == [first]
    assert gallery.page(tmp_path, view="sent")["items"] == []


def test_filtered_viewer_relocates_neighbor_when_anchor_leaves_the_page(tmp_path):
    for i in range(13, 0, -1):
        shelve(tmp_path, f"{i}.png")
    first = gallery.page(tmp_path, view="unrated")
    assert first["items"][-1]["name"] == "12.png" and first["has_more"]
    gallery.rate(tmp_path, "12.png", 8)
    next_page = gallery.page(tmp_path, view="unrated", page=1, anchor="12.png")
    assert next_page["page"] == 0 and next_page["target"] == "13.png"
    assert next_page["items"][-1]["name"] == "13.png"
    previous = gallery.page(tmp_path, view="unrated", anchor="12.png", direction="previous")
    assert previous["target"] == "11.png"
