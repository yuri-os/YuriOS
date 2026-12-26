"""Pictures → Checkpoints: Hugging Face, for her local camera (SPEC §11.5.9, §11.5.10).

Hugging Face says who uploaded what and little else, so most of this is about what
the source settles for itself: reading a file's header without the file, which
family a page declares, one card for one file however many people uploaded it, and
what a pasted link leads to. The site is an httpx MockTransport holding a few
repos; nothing here touches the network.
"""
from __future__ import annotations

import asyncio
import hashlib
import time
from types import SimpleNamespace

import httpx
import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from yurios.characters import CharacterRegistry
from yurios.forge import cards, civitai, downloads, huggingface
from yurios.world.config import Config
from yurios.world.host import create_host_app

from tests.support.checkpoints import SDXL_KEYS, write_safetensors_header
from tests.test_host import fake_character_app, record

BIG = 7_000_000_000
TOKEN = "hf_secret"
LTX = ["model.diffusion_model.transformer_blocks.0.attn1.to_k.weight"]


class Site:
    """A few repos, answered the way huggingface.co does: the listing without
    sizes, the page with them, and files from another host."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.repos: dict[str, dict] = {}
        self.bytes: dict[str, bytes] = {}
        self.asked: list[httpx.Request] = []

    def add(self, repo, files, *, keys=SDXL_KEYS, tags=(), base=None, gated=False, downloads=100,
            images=(), widget=None, readme="", same_as=None, metadata=None):
        siblings = [{"rfilename": n, "size": 1000} for n in (*images, "README.md")]
        for name in files:
            blob = self.bytes[same_as] if same_as else write_safetensors_header(
                self.tmp / "made.safetensors", keys, {"of": f"{repo}/{name}", **(metadata or {})}
            ).read_bytes()
            self.bytes[f"{repo}/{name}"] = blob
            siblings.append({"rfilename": name, "size": BIG,
                             "lfs": {"sha256": hashlib.sha256(blob).hexdigest()}})
        self.bytes[f"{repo}/README.md"] = readme.encode()
        self.repos[repo] = {
            "id": repo, "sha": "c0ffee", "tags": list(tags), "gated": gated, "downloads": 5,
            "downloadsAllTime": downloads, "lastModified": "2026-10-25T00:00:00.000Z",
            "cardData": {"base_model": base, "widget": widget}, "siblings": siblings}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        path = request.url.path
        if request.url.host == "cdn.example.com":
            return self.file(request, path.lstrip("/"))
        if path == "/api/models":
            words = (request.url.params.get("search") or "").split()
            found = [r for r in self.repos.values() if all(w in r["id"].lower() for w in words)]
            return httpx.Response(200, json=[
                {**r, "siblings": [{"rfilename": s["rfilename"]} for s in r["siblings"]]}
                for r in found])
        if path.startswith("/api/models/"):
            repo = self.repos.get("/".join(path.split("/")[3:5]))
            return httpx.Response(200, json=repo) if repo else httpx.Response(401)
        owner, name, _kind, _commit, *rest = path.strip("/").split("/")
        key = f"{owner}/{name}/{'/'.join(rest)}"
        if key not in self.bytes:
            return httpx.Response(404)
        if rest == ["README.md"]:
            return httpx.Response(200, content=self.bytes[key])
        if self.repos[f"{owner}/{name}"]["gated"] \
                and request.headers.get("authorization") != f"Bearer {TOKEN}":
            signed_in = "authorization" in request.headers
            return httpx.Response(403 if signed_in else 401, headers={"x-error-code": "GatedRepo"})
        return httpx.Response(302, headers={"location": f"https://cdn.example.com/{key}?sig=x"})

    def file(self, request, key):
        blob, wanted = self.bytes[key], request.headers.get("range")
        if not wanted:
            return httpx.Response(200, content=blob)
        start, _, end = wanted.removeprefix("bytes=").partition("-")
        return httpx.Response(206, content=blob[int(start):int(end) + 1 if end else None])

    def reads(self):
        """Header reads that reached the files' own host."""
        return [r for r in self.asked if r.url.host == "cdn.example.com"]


@pytest.fixture
def site(tmp_path, monkeypatch):
    site = Site(tmp_path)
    monkeypatch.setattr(huggingface, "ASYNC_TRANSPORT", httpx.MockTransport(site))
    return site


def listed(headers=None, token=""):
    found, errors = asyncio.run(huggingface.fetch_catalog(token, {} if headers is None else headers))
    assert not errors
    return {c["id"]: c for c in found}


# --- what a repo is --------------------------------------------------------------------


def test_only_repos_her_camera_can_load_are_listed_whatever_they_are_tagged(site):
    # a 7 GB checkpoint tagged `lora` by its page's template is a checkpoint
    site.add("one/whole", ["whole.safetensors"], tags=["lora"], base="OnomaAIResearch/Illustrious-xl")
    site.add("two/video", ["video.safetensors"], keys=LTX, tags=["stable-diffusion-xl"])
    site.add("three/parts", ["unet/model.safetensors", "vae/model.safetensors"])
    site.add("four/shards", ["model-00001-of-00002.safetensors"])
    found = listed()
    assert list(found) == ["one/whole"]
    card = found["one/whole"]
    assert (card["family"], card["base_model"], card["status"]) == (
        "SDXL · Illustrious", "Illustrious", "best")
    assert (card["creator"], card["name"], card["downloads"]) == ("one", "whole", 100)
    assert card["origin"] == "huggingface" and card["precision"] == ""
    # pinned to the commit the page was read at
    assert card["download_url"] == "https://huggingface.co/one/whole/resolve/c0ffee/whole.safetensors"


def test_a_small_file_is_a_lora_and_is_not_even_opened(site):
    site.add("one/style", ["style.safetensors"])
    site.repos["one/style"]["siblings"][-1]["size"] = 200_000_000
    assert listed() == {} and site.reads() == []


def test_the_family_comes_from_what_the_page_declares_and_never_its_title(site):
    site.add("a/pony-in-the-title", ["a.safetensors"])
    site.add("b/plain", ["b.safetensors"], tags=["pony"])
    site.add("c/both", ["c.safetensors"], tags=["illustrious"], base=["Laxhar/noobai-XL-1.1"])
    found = listed()
    assert {i: c["base_model"] for i, c in found.items()} == {
        "a/pony-in-the-title": cards.UNNAMED_SDXL, "b/plain": "Pony", "c/both": "NoobAI"}
    # her prompts are worded from this map: an undeclared one keeps the camera's own
    families = cards.catalog_families({"models": list(found.values())})
    assert families == {"b.safetensors": "Pony", "c.safetensors": "NoobAI"}


def test_a_refresh_reads_only_files_it_has_not_seen_and_forgets_when_the_checker_changes(
        site, monkeypatch):
    site.add("one/whole", ["whole.safetensors"])
    known: dict = {}
    listed(known)
    first = len(site.reads())
    assert first and len(known) == 1
    catalog = huggingface.remember({"models": []}, known)
    listed(huggingface.remembered(catalog))
    assert len(site.reads()) == first
    monkeypatch.setattr(huggingface, "VERDICTS_VERSION", huggingface.VERDICTS_VERSION + 1)
    assert huggingface.remembered(catalog) == {}


def test_a_header_longer_than_the_first_read_is_fetched_in_two(site, monkeypatch):
    monkeypatch.setattr(huggingface, "HEADER_READ", 64)
    site.add("one/whole", ["whole.safetensors"])
    assert listed()["one/whole"]["status"] == "works"
    assert len(site.reads()) == 2


def test_the_same_file_uploaded_three_times_is_one_card(site):
    site.add("first/model", ["m.safetensors"], downloads=10)
    site.add("second/model", ["n.safetensors"], downloads=900, same_as="first/model/m.safetensors")
    site.add("third/model", ["o.safetensors"], downloads=5, same_as="first/model/m.safetensors")
    found = listed()
    assert list(found) == ["second/model"] and found["second/model"]["copies"] == 2


def test_a_gated_model_is_listed_unchecked_and_its_token_goes_only_to_hugging_face(site):
    site.add("one/gated", ["g.safetensors"], gated="auto", tags=["illustrious"])
    site.add("two/silent", ["s.safetensors"], gated="auto")
    found = listed()
    assert list(found) == ["one/gated"]          # one that says nothing could be anything
    assert (found["one/gated"]["status"], found["one/gated"]["gated"]) == ("likely", True)
    assert listed(token=TOKEN)["one/gated"]["status"] == "best"
    carrying = {r.url.host for r in site.asked if "authorization" in r.headers}
    assert carrying == {"huggingface.co"} and site.reads()


def test_a_distilled_model_says_it_wants_other_settings(site):
    site.add("one/fast", ["fast_Lightning_4steps.safetensors"])
    card = listed()["one/fast"]
    assert card["status"] == "caution" and "Guidance" in card["note"]


@pytest.mark.parametrize("path, saved", [
    ("model.safetensors", "Repo.safetensors"),
    ("sub/model.fp16.safetensors", "Repo.fp16.safetensors"),
    ("sub/animeMix_v10.safetensors", "animeMix_v10.safetensors"),
    ("we/ird:na*me.safetensors", "ird_na_me.safetensors"),
])
def test_a_file_is_saved_under_a_name_that_says_what_it_is(path, saved):
    assert huggingface.saved_name("owner/Repo", path) == saved


# --- previews ----------------------------------------------------------------------------


def test_previews_come_from_the_page_unrated_and_only_from_hugging_face(site):
    site.add("a/outputs", ["a.safetensors"], images=["other.png"],
             widget=[{"text": "hi"}, {"output": {"url": "images/one 1.png"}}])
    site.add("b/text", ["b.safetensors"], readme=(
        "![x](https://img.shields.io/badge.png) ![y](./shots/y.webp) "
        '<img width=3 src="https://cdn-uploads.huggingface.co/z.jpg"> ![t](https://evil.example/t.png)'))
    found = listed()
    base = "https://huggingface.co/{}/resolve/c0ffee/"
    assert [i["url"] for i in found["a/outputs"]["images"]] == [
        base.format("a/outputs") + "images/one%201.png", base.format("a/outputs") + "other.png"]
    assert [i["url"] for i in found["b/text"]["images"]] == [
        base.format("b/text") + "shots/y.webp",
        "https://cdn-uploads.huggingface.co/z.jpg"]
    assert all(i["unrated"] for c in found.values() for i in c["images"])


def test_a_model_is_nsfw_by_its_tag_or_by_its_name(site):
    site.add("a/tagged", ["a.safetensors"], tags=["not-for-all-audiences"])
    site.add("b/named", ["lustifyNSFW_v2.safetensors"])
    site.add("c/plain", ["c.safetensors"])
    assert {i: c["nsfw"] for i, c in listed().items()} == {
        "a/tagged": True, "b/named": True, "c/plain": False}


# --- links ---------------------------------------------------------------------------------


@pytest.mark.parametrize("text, parsed", [
    ("https://huggingface.co/owner/Name", ("owner/Name", "", "")),
    ("huggingface.co/owner/Name/tree/main/sub", ("owner/Name", "main", "")),
    (" hf.co/owner/Name?x=1#files ", ("owner/Name", "", "")),
    ("owner/Name", ("owner/Name", "", "")),
    ("https://huggingface.co/owner/Name/blob/main/sub/a%20b.safetensors?download=true",
     ("owner/Name", "main", "sub/a b.safetensors")),
])
def test_a_link_is_read_in_every_shape_the_site_gives_it(text, parsed):
    assert huggingface.parse_link(text) == parsed


@pytest.mark.parametrize("text", [
    "", "hello", "https://civitai.com/models/1", "https://huggingface.co/datasets/a/b",
    "https://huggingface.co.evil.example/a/b", "https://huggingface.co/a/../b",
    "https://huggingface.co/a/b/blob/main/../../x.safetensors",
    "https://huggingface.co/a/b/blob/main/model.ckpt",
])
def test_what_is_not_a_model_link_is_refused(text):
    with pytest.raises(huggingface.LinkError):
        huggingface.parse_link(text)


def test_a_link_to_a_file_picks_that_file(site):
    site.add("one/many", ["a.safetensors", "b.safetensors"])
    card = asyncio.run(huggingface.from_link(
        "https://huggingface.co/one/many/blob/main/b.safetensors", "", {}))
    assert card["file"] == "b.safetensors" and card["variants"][0]["recommended"]
    assert [v["label"] for v in card["variants"]] == ["b", "a"]


def test_a_link_her_camera_cant_use_says_why(site):
    site.add("one/video", ["v.safetensors"], keys=LTX)
    site.add("one/parts", ["unet/model.safetensors"])
    site.add("one/gated", ["g.safetensors"], gated="auto", tags=["illustrious"])
    assert asyncio.run(huggingface.from_link("one/gated", TOKEN, {}))["status"] == "best"
    for link, says in (("one/gated", "save a Hugging Face token"), ("one/video", "recognizes"), ("one/parts", "separate parts"),
                       ("no/body", "no public model")):
        with pytest.raises(huggingface.LinkError, match=says):
            asyncio.run(huggingface.from_link(link, "", {}))


# --- both sites together --------------------------------------------------------------------


def civitai_card(sha, **extra):
    return {"origin": "civitai", "id": 1, "version_id": 10, "name": "Ill", "family": "SDXL · Illustrious",
            "base_model": "Illustrious", "status": "best", "note": "As-is.", "paid": None,
            "variants": [{"file": "ill.safetensors", "sha256": sha, "loads": True, "size_bytes": 9,
                          "download_url": "https://civitai.com/api/download/models/10"}], **extra}


def test_the_same_file_on_both_sites_is_offered_without_a_key_and_names_the_family(site):
    site.add("someone/copy", ["copy.safetensors"])
    theirs = listed()["someone/copy"]
    sha = theirs["variants"][0]["sha256"]
    ours, copy = cards.link_copies({"models": [civitai_card(sha), theirs]})["models"]
    assert ours["variants"][0]["mirror"]["download_url"] == theirs["download_url"]
    assert (copy["base_model"], copy["status"]) == ("Illustrious", "best")
    # not one Civitai charges for, nor a copy that wants a token
    paid = cards.link_copies({"models": [civitai_card(sha, paid={"until": ""}), theirs]})
    gated = cards.link_copies({"models": [civitai_card(sha), {**theirs, "gated": True}]})
    assert not any("mirror" in c["models"][0]["variants"][0] for c in (paid, gated))


def test_listing_one_site_again_leaves_the_other_and_what_you_added(site):
    site.add("one/listed", ["a.safetensors"])
    theirs = listed()["one/listed"]
    old = cards.refreshed(None, "civitai", [civitai_card("x")], [], now=5)
    old = cards.refreshed(old, "huggingface", [theirs], [], now=6)
    old = cards.add_link(old, {**theirs, "id": "one/linked", "version_id": "hf:one/linked"})
    new = cards.refreshed(old, "huggingface", [], ["trouble"], now=7)
    assert [(m["id"], m.get("source")) for m in new["models"]] == [(1, None), ("one/linked", "link")]
    assert new["sources"] == {"civitai": {"fetched_at": 5, "errors": []},
                              "huggingface": {"fetched_at": 7, "errors": ["trouble"]}}
    assert cards.stale_sources(new, ["civitai", "huggingface"], 7 + cards.CATALOG_TTL_S) == ["civitai"]
    assert cards.stale_sources({"models": []}, ["civitai"], 1) == ["civitai"]     # an older shape


# --- the routes ---------------------------------------------------------------------------------


@pytest.fixture
def board(tmp_path, monkeypatch, site):
    from yurios.desktop.routes import settings as panel

    folder = tmp_path / "ckpt"
    folder.mkdir()
    env = tmp_path / ".env"
    env.write_text(f"SELFIE_BACKEND=off\nSELFIE_CHECKPOINT_DIR={folder}\n", encoding="utf-8")
    monkeypatch.setattr(panel, "ENV_PATH", env)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    monkeypatch.setattr(civitai, "ASYNC_TRANSPORT",
                        httpx.MockTransport(lambda request: httpx.Response(200, json={"items": []})))
    monkeypatch.setattr(downloads, "TRANSPORT", httpx.MockTransport(site))
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri", enabled=False))
    app = create_host_app(Config(_env_file=None, data_dir=tmp_path, hf_token=""), registry)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, env=env, folder=folder, root=tmp_path, site=site)


def fetch(board, version_id, **body):
    return board.client.post("/api/house/checkpoints/downloads", json={"version_id": version_id, **body})


def finished(board, file, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        jobs = board.client.get("/api/house/checkpoints/downloads").json()["downloads"]
        job = next((j for j in jobs if j["file"] == file), None)
        if job and job["state"] not in ("queued", "downloading"):
            return job
        time.sleep(0.02)
    raise AssertionError("the download never finished")


@pytest.fixture(autouse=True)
def roomy(monkeypatch):
    """A listed 7 GB fits, whatever this machine has free."""
    monkeypatch.setattr(downloads.shutil, "disk_usage",
                        lambda _: SimpleNamespace(total=1 << 50, used=0, free=1 << 50))


def test_a_model_downloads_with_no_key_and_is_checked_against_its_listing(board):
    board.site.add("one/whole", ["model.safetensors"], tags=["pony"])
    answer = board.client.post("/api/house/checkpoints/refresh?source=huggingface")
    assert [m["id"] for m in answer.json()["models"]] == ["one/whole"]
    assert answer.json()["stale_sources"] == ["civitai"]       # that one wasn't asked
    assert "headers" not in answer.json()
    assert fetch(board, "hf:one/whole").status_code == 200
    job = finished(board, "whole.safetensors")
    assert (job["state"], job["verdict"]["status"]) == ("done", "ok")
    assert (board.folder / "whole.safetensors").read_bytes() == board.site.bytes[
        "one/whole/model.safetensors"]
    # and the camera words its pictures for the family the page declared
    fields = board.client.get("/api/house/checkpoints/prompts/whole.safetensors").json()["fields"]
    assert fields["quality_positive"]["inherited"].startswith("score_9")


@pytest.mark.parametrize("resumed", [False, True])
def test_a_file_that_is_not_the_one_listed_is_deleted(board, resumed):
    board.site.add("one/whole", ["whole.safetensors"])
    board.client.post("/api/house/checkpoints/refresh?source=huggingface")
    blob = board.site.bytes["one/whole/whole.safetensors"]
    part = board.folder / "whole.safetensors.part"
    if resumed:                                  # half of something else is in the way
        part.write_bytes(b"\0" * (len(blob) // 2))
    else:
        board.site.bytes["one/whole/whole.safetensors"] = blob[:-1] + b"!"
    fetch(board, "hf:one/whole")
    job = finished(board, "whole.safetensors")
    assert job["state"] == "failed" and "SHA-256" in job["error"]
    assert not part.exists() and not (board.folder / "whole.safetensors").exists()


def test_a_stopped_download_resumes_and_still_checks_out(board):
    board.site.add("one/whole", ["whole.safetensors"])
    board.client.post("/api/house/checkpoints/refresh?source=huggingface")
    blob = board.site.bytes["one/whole/whole.safetensors"]
    (board.folder / "whole.safetensors.part").write_bytes(blob[:len(blob) // 2])
    fetch(board, "hf:one/whole")
    assert finished(board, "whole.safetensors")["state"] == "done"
    assert (board.folder / "whole.safetensors").read_bytes() == blob
    assert board.site.asked[-1].headers["range"] == f"bytes={len(blob) // 2}-"


def test_a_gated_model_wants_a_token_and_says_what_is_missing(board):
    board.site.add("one/gated", ["g.safetensors"], gated="auto", tags=["illustrious"])
    board.client.post("/api/house/checkpoints/refresh?source=huggingface")
    refused = fetch(board, "hf:one/gated")
    assert refused.status_code == 409 and "accept its terms" in refused.json()["detail"]
    url = "/api/house/huggingface-token"
    assert board.client.put(url, json={"key": "hf_other"}).json() == {"token_configured": True}
    fetch(board, "hf:one/gated")
    assert "hasn't been let in" in finished(board, "g.safetensors")["error"]
    board.client.put(url, json={"key": TOKEN})
    assert dotenv_values(board.env)["HF_TOKEN"] == TOKEN
    before = len(board.site.asked)
    fetch(board, "hf:one/gated")
    assert finished(board, "g.safetensors")["state"] == "done"
    sent_to = {r.url.host: "authorization" in r.headers for r in board.site.asked[before:]}
    assert sent_to == {"huggingface.co": True, "cdn.example.com": False}
    board.client.put(url, json={"key": None})
    assert board.client.get("/api/house/checkpoints").json()["token_configured"] is False


def test_a_civitai_file_can_come_from_its_copy_without_a_key(board):
    board.site.add("someone/copy", ["copy.safetensors"])
    board.client.post("/api/house/checkpoints/refresh?source=huggingface")
    store = cards.CatalogStore(board.root / cards.CATALOG_FILE)
    catalog = store.load()
    sha = catalog["models"][0]["variants"][0]["sha256"]
    store.save(cards.link_copies({**catalog, "models": [civitai_card(sha), *catalog["models"]]}))
    assert "Civitai API key" in fetch(board, 10).json()["detail"]
    assert fetch(board, "hf:someone/copy", mirror=True).status_code == 404
    assert fetch(board, 10, mirror=True).status_code == 200
    assert finished(board, "ill.safetensors")["state"] == "done"      # under Civitai's own name


def test_a_link_joins_the_list_and_outlives_a_refresh(board):
    board.site.add("one/linked", ["l.safetensors"])
    answer = board.client.post("/api/house/checkpoints/link",
                               json={"link": "https://huggingface.co/one/linked"})
    assert answer.status_code == 200 and answer.json()["file"] == "l.safetensors"
    del board.site.repos["one/linked"]
    models = board.client.post("/api/house/checkpoints/refresh").json()["models"]
    assert [(m["id"], m["source"]) for m in models] == [("one/linked", "link")]
    refused = board.client.post("/api/house/checkpoints/link", json={"link": "one/nothing"})
    assert refused.status_code == 422 and "no public model" in refused.json()["detail"]


def test_one_site_failing_does_not_hide_what_the_other_found(board, monkeypatch):
    board.site.add("one/gem", ["gem.safetensors"])
    monkeypatch.setattr(civitai, "ASYNC_TRANSPORT",
                        httpx.MockTransport(lambda request: httpx.Response(503)))
    answer = board.client.post("/api/house/checkpoints/search", json={"query": "gem"}).json()
    assert (answer["found"], answer["added"]) == (1, 1) and "503" in answer["errors"][0]
    alone = {"query": "gem", "source": "civitai"}
    assert board.client.post("/api/house/checkpoints/search", json=alone).status_code == 502
    assert board.client.post("/api/house/checkpoints/refresh?source=elsewhere").status_code == 422
