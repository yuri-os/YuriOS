"""Pictures → Checkpoints: Civitai, for her local camera (SPEC §11.5). Hugging Face is
test_checkpoints_huggingface.py.

Three layers, each against fakes: the header check that settles whether this
build loads a file (`sniff.verify_local_checkpoint`), the listing's sorting of
Civitai's models into what this build will do with them (`civitai.classify`),
and the host routes — the key into `.env`, the cached list, a download that
lands and resumes, and pointing the camera at a file. Civitai itself is an
httpx MockTransport; nothing here touches the network.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import httpx
import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from yurios.characters import CharacterRegistry
from yurios.forge import cards, civitai, downloads, huggingface
from yurios.forge.backends.sniff import verify_local_checkpoint
from yurios.world.config import Config
from yurios.world.host import create_host_app

from tests.support.checkpoints import SDXL_KEYS, write_safetensors_header
from tests.test_host import fake_character_app, record

ANIMA_PROBE = "model.diffusion_model.blocks.0.adaln_modulation_mlp.1.weight"


def anima_keys(blocks=28):
    return ([f"model.diffusion_model.blocks.{i}.self_attn.q_proj.weight" for i in range(blocks)]
            + ["model.diffusion_model.llm_adapter.blocks.0.cross_attn.k_proj.weight", ANIMA_PROBE])


def krea2_file(path, layout="convrot_w4a4"):
    quant = {"format_version": "1.0", "layers": {
        "blocks.0.attn.qkv": {"format": layout}, "blocks.1.attn.qkv": {"format": layout}}}
    return write_safetensors_header(path, ["blocks.0.attn.qkv.weight", "txtfusion.x"],
                                    {"_quantization_metadata": json.dumps(quant)})


# --- does this build load it? --------------------------------------------------

def test_an_sdxl_file_loads_and_a_v_prediction_one_says_why_it_may_not_look_right(tmp_path):
    assert verify_local_checkpoint(write_safetensors_header(tmp_path / "a.safetensors",
                                                            SDXL_KEYS)).status == "ok"
    vpred = verify_local_checkpoint(write_safetensors_header(tmp_path / "b.safetensors",
                                                             [*SDXL_KEYS, "v_pred"]))
    assert (vpred.architecture, vpred.status) == ("sdxl", "warn")
    assert vpred.usable and "v-prediction" in vpred.note


def test_krea2_loads_only_in_the_one_int4_layout_the_backend_runs(tmp_path):
    assert verify_local_checkpoint(krea2_file(tmp_path / "a.safetensors")).status == "ok"
    int8 = verify_local_checkpoint(krea2_file(tmp_path / "b.safetensors", "int8_tensorwise"))
    assert int8.status == "unsupported" and "int8_tensorwise" in int8.note
    assert not int8.usable


def test_anima_loads_only_at_the_2b_shape_the_backend_builds(tmp_path):
    ok = write_safetensors_header(tmp_path / "a.safetensors", anima_keys(),
                                  shapes={ANIMA_PROBE: [256, 2048]})
    assert verify_local_checkpoint(ok).status == "ok"
    bigger = write_safetensors_header(tmp_path / "b.safetensors", anima_keys(36),
                                      shapes={ANIMA_PROBE: [256, 2560]})
    verdict = verify_local_checkpoint(bigger)
    assert verdict.status == "unsupported" and "36 blocks" in verdict.note


@pytest.mark.parametrize("prefix", ["net.", "diffusion_model."])
def test_anima_counts_its_blocks_under_every_wrapper_the_backend_strips(tmp_path, prefix):
    # The original release ships under `net.`; counting only ComfyUI's prefix
    # called a stock 2B file "0 blocks at width ?".
    keys = [k.replace("model.diffusion_model.", prefix) for k in anima_keys()]
    probe = ANIMA_PROBE.replace("model.diffusion_model.", prefix)
    path = write_safetensors_header(tmp_path / "a.safetensors", keys,
                                    shapes={probe: [256, 2048]})
    assert verify_local_checkpoint(path).status == "ok"


WRAPPED = "model.diffusion_model."


@pytest.mark.parametrize("keys, architecture, says", [
    # LTX, saved from ComfyUI: SDXL's wrapper round a video transformer
    ([WRAPPED + "transformer_blocks.0.attn1.to_k.weight"], "unknown", "recognizes"),
    # MiniMax: blocks numbered like Krea 2's, and nothing else of it
    (["blocks.10.adaln_proj.linear.weight"], "unknown", "recognizes"),
    # Krea 2 from ComfyUI: the krea2 backend maps only the bare names
    ([WRAPPED + "blocks.0.mod.lin", WRAPPED + "txtfusion.projector.weight"], "krea2", "not quantized"),
    # Stable Diffusion 1.5 has a UNet and a VAE like SDXL's
    ([WRAPPED + "input_blocks.0.0.weight", "cond_stage_model.x", "first_stage_model.x"],
     "unknown", "recognizes"),
    ([k for k in SDXL_KEYS if not k.startswith("first_stage_model")], "sdxl", "without its VAE"),
    ([k for k in SDXL_KEYS if k.startswith(WRAPPED)], "sdxl", "second text encoder"),
    ([k for k in SDXL_KEYS if "middle_block" not in k], "sdxl", "cut-down"),
    ([*SDXL_KEYS, WRAPPED + "input_blocks.4.1.proj_in.weight_scale"], "sdxl", "quantized"),
])
def test_a_file_saved_like_an_sdxl_or_a_krea2_one_is_not_taken_for_it(tmp_path, keys,
                                                                      architecture, says):
    """Real files on Hugging Face were called "SDXL, ok" by the wrapper round their names."""
    verdict = verify_local_checkpoint(write_safetensors_header(tmp_path / "a.safetensors", keys))
    assert (verdict.architecture, verdict.status) == (architecture, "unsupported")
    assert says in verdict.note


def test_a_quantized_anima_and_an_inpainting_sdxl_are_refused(tmp_path):
    packed = write_safetensors_header(
        tmp_path / "a.safetensors",
        [*anima_keys(), WRAPPED + "blocks.1.cross_attn.k_proj.weight_scale"],
        shapes={ANIMA_PROBE: [256, 2048]})
    assert "quantized" in verify_local_checkpoint(packed).note
    paints = write_safetensors_header(tmp_path / "b.safetensors", SDXL_KEYS,
                                      shapes={SDXL_KEYS[0]: [320, 9, 3, 3]})
    assert "inpainting" in verify_local_checkpoint(paints).note


def test_a_krea2_under_comfyuis_names_is_refused_even_in_the_right_layout(tmp_path):
    quant = {"layers": {"blocks.0.attn.wq": {"format": "convrot_w4a4"}}}
    path = write_safetensors_header(tmp_path / "a.safetensors", [WRAPPED + "txtfusion.x"],
                                    {"_quantization_metadata": json.dumps(quant)})
    verdict = verify_local_checkpoint(path)
    assert verdict.status == "unsupported" and "ComfyUI" in verdict.note


def test_a_file_that_is_not_a_checkpoint_is_refused(tmp_path):
    junk = tmp_path / "junk.safetensors"
    junk.write_bytes(b"<html>sign in</html>")
    assert verify_local_checkpoint(junk).status == "unsupported"


# --- the listing, sorted -------------------------------------------------------

def listed(model_id, name, base, files, *, version="v1", nsfw=False, downloads=10, images=()):
    return {"id": model_id, "name": name, "nsfw": nsfw, "stats": {"downloadCount": downloads},
            "creator": {"username": "someone"},
            "modelVersions": [{"id": model_id * 10, "name": version, "baseModel": base,
                               "publishedAt": "2026-10-25T00:00:00Z", "images": list(images),
                               "files": [{"name": n, "sizeKB": kb, "type": "Model",
                                          "primary": i == 0, "metadata": {"fp": "fp16"},
                                          "downloadUrl": f"https://civitai.com/api/download/models/{model_id * 10}"}
                                         for i, (n, kb) in enumerate(files)]}]}


FAM = {f.base_model: f for f in cards.FAMILIES}


def test_each_family_is_sorted_by_what_its_backend_will_do():
    gb = 1048576
    cases = [
        (listed(1, "Ill", "Illustrious", [("ill.safetensors", 6.5 * gb)]), "Illustrious", "best"),
        (listed(2, "Vp", "NoobAI", [("noob_vpred.safetensors", 6.5 * gb)]), "NoobAI", "caution"),
        (listed(3, "Pony", "Pony", [("pony.safetensors", 6.5 * gb)]), "Pony", "works"),
        (listed(4, "Small", "Anima", [("a.safetensors", 3.9 * gb)]), "Anima", "best"),
        (listed(5, "Big", "Anima", [("b.safetensors", 5.4 * gb)]), "Anima", "no"),
        (listed(6, "Conv", "Krea 2", [("k_int8.safetensors", 12 * gb),
                                      ("k_int4_convrot.safetensors", 7 * gb)]), "Krea 2", "best"),
        (listed(7, "Int4", "Krea 2", [("k_int4.safetensors", 7 * gb)]), "Krea 2", "likely"),
        (listed(8, "SVDQuant", "Krea 2", [("k_int4.safetensors", 7 * gb)]), "Krea 2", "no"),
    ]
    for model, base, status in cases:
        card = civitai.classify(model, FAM[base])
        assert card["status"] == status, model["name"]
    # the INT4 file is the one picked, not the primary INT8
    assert civitai.classify(cases[5][0], FAM["Krea 2"])["file"] == "k_int4_convrot.safetensors"


def test_weights_filed_as_a_diffusion_model_count_and_a_text_encoder_does_not():
    model = listed(10, "Conv", "Krea 2", [("k_int4_convrot.safetensors", 7 * 1048576)])
    model["modelVersions"][0]["files"][0]["type"] = "Diffusion Model"
    assert civitai.classify(model, FAM["Krea 2"])["file"] == "k_int4_convrot.safetensors"
    anima = listed(11, "A", "Anima", [("a_txt.safetensors", 2.2 * 1048576),
                                      ("a.safetensors", 3.9 * 1048576)])
    anima["modelVersions"][0]["files"][0].update(type="Text Encoder")
    assert civitai.classify(anima, FAM["Anima"])["file"] == "a.safetensors"


def test_a_krea2_model_with_only_formats_the_backend_cant_read_is_left_out():
    model = listed(9, "Fp8", "Krea 2", [("k_fp8.safetensors", 12 * 1048576),
                                         ("k.gguf", 7 * 1048576)])
    assert civitai.classify(model, FAM["Krea 2"]) is None


def test_previews_keep_their_rating_and_shrink_to_a_thumbnail():
    images = [{"url": "https://image.civitai.com/x/original=true/1.jpeg", "nsfwLevel": 1,
               "type": "image"},
              {"url": "https://image.civitai.com/x/original=true/2.jpeg", "nsfwLevel": 8,
               "type": "image"},
              {"url": "https://image.civitai.com/x/original=true/3.mp4", "nsfwLevel": 1,
               "type": "video"}]
    card = civitai.classify(listed(1, "Ill", "Illustrious", [("i.safetensors", 1)],
                                   images=images), FAM["Illustrious"])
    assert [(i["nsfw_level"], "/width=450/" in i["url"]) for i in card["images"]] == \
        [(1, True), (8, True)]


def test_a_safe_preview_deep_in_the_gallery_is_kept():
    # Realism Illustrious by Stable Yogi v5.5: its one PG shot is the eighth
    levels = [8, 8, 4, 16, 8, 4, 16, 1, 8, 8]
    images = [{"url": f"https://image.civitai.com/x/original=true/{n}.jpeg", "nsfwLevel": level,
               "type": "image"} for n, level in enumerate(levels)]
    card = civitai.classify(listed(1, "Ill", "Illustrious", [("i.safetensors", 1)],
                                   images=images), FAM["Illustrious"])
    assert [i["nsfw_level"] for i in card["images"]] == [8, 8, 4, 1]


def test_a_version_listed_twice_is_filed_under_the_first_listing():
    model = listed(1, "Ill", "Illustrious", [("i.safetensors", 1)])
    built = civitai.build_catalog([(FAM["Illustrious"], "top", [model]),
                                   (FAM["Illustrious"], "week", [model])])
    assert [c["source"] for c in built] == ["top"]


def with_files(model, *metas):
    """`model` with its version's files given these (fp, primary) pairs."""
    for f, (fp, primary) in zip(model["modelVersions"][0]["files"], metas):
        f.update(metadata={"fp": fp}, primary=primary)
    return model


def test_a_version_with_several_files_recommends_the_one_her_camera_runs_in():
    gb = 1048576
    # the creator's primary is the fp32; the camera computes SDXL in fp16
    sdxl = civitai.classify(with_files(listed(30, "Iv", "NoobAI", [
        ("iv_fp32.safetensors", 12.92 * gb), ("iv_fp16.safetensors", 6.46 * gb)]),
        ("fp32", True), ("fp16", False)), FAM["NoobAI"])
    assert sdxl["file"] == "iv_fp16.safetensors"
    assert [(v["file"], v["recommended"], v["loads"]) for v in sdxl["variants"]] == [
        ("iv_fp16.safetensors", True, True), ("iv_fp32.safetensors", False, True)]
    assert "fp16" in sdxl["variants"][0]["note"]
    assert "twice the download" in sdxl["variants"][1]["note"]
    assert sdxl["variants"][1]["download_url"]
    # an fp32 2B Anima is twice the size and still the 2B model
    anima = civitai.classify(with_files(listed(31, "A", "Anima", [
        ("a_fp32.safetensors", 7.8 * gb), ("a_bf16.safetensors", 3.9 * gb)]),
        ("fp32", True), ("bf16", False)), FAM["Anima"])
    assert (anima["file"], anima["status"]) == ("a_bf16.safetensors", "best")
    assert [v["loads"] for v in anima["variants"]] == [True, True]
    # a Krea 2 version's INT8 is listed, and says it won't load
    krea = civitai.classify(listed(32, "K", "Krea 2", [
        ("k_int8.safetensors", 12 * gb), ("k_int4_convrot.safetensors", 7 * gb)]), FAM["Krea 2"])
    assert [(v["file"], v["loads"]) for v in krea["variants"]] == [
        ("k_int4_convrot.safetensors", True), ("k_int8.safetensors", False)]
    assert "INT4" in krea["variants"][1]["note"]


def test_two_downloads_never_share_a_file_and_count_each_others_space(tmp_path, monkeypatch):
    shelf = downloads.Downloads()
    running = downloads.Job(version_id=1, file="big.safetensors", folder=tmp_path,
                          url="https://civitai.com/api/download/models/1", total=900,
                          state="downloading")
    shelf.jobs[running.file] = running
    card = {"version_id": 2, "file": "big.safetensors", "size_bytes": 200,
            "download_url": "https://civitai.com/api/download/models/2"}
    with pytest.raises(ValueError, match="another listing"):
        shelf.start(card, tmp_path, "k", civitai.ORIGIN)
    # 1000 free, 900 of it the running download's still to write: 200 more won't fit
    monkeypatch.setattr(downloads.shutil, "disk_usage",
                        lambda _: SimpleNamespace(total=2000, used=1000, free=1000))
    job = shelf.start({**card, "file": "small.safetensors"}, tmp_path, "k", civitai.ORIGIN)
    deadline = time.monotonic() + 5
    while job.active and time.monotonic() < deadline:
        time.sleep(0.01)
    assert job.state == "failed" and "already running" in job.error


def test_a_searched_model_is_filed_under_a_family_the_camera_loads_or_says_why_not():
    both = listed(20, "Both", "Flux.1 D", [("flux.safetensors", 1)])
    both["modelVersions"].append({**listed(20, "Both", "Illustrious", [("ill.safetensors", 1)])
                                  ["modelVersions"][0], "id": 201})
    assert (civitai.classify_any(both)["family"], civitai.classify_any(both)["file"]) == \
        ("SDXL · Illustrious", "ill.safetensors")
    flux = civitai.classify_any(listed(21, "Flux", "Flux.1 D", [("f.safetensors", 1)]))
    assert (flux["family"], flux["base_model"], flux["status"]) == \
        (cards.OTHER_FAMILY, "Flux.1 D", "no")
    fp8 = civitai.classify_any(listed(22, "Fp8", "Krea 2", [("k_fp8.safetensors", 1)]))
    assert (fp8["family"], fp8["status"]) == ("Krea 2", "no")
    assert civitai.classify_any(listed(23, "Gguf", "Flux.1 D", [("f.gguf", 1)])) is None


def test_what_a_search_found_joins_the_cache_and_outlives_a_refresh():
    listed_card = {"id": 1, "version_id": 10, "name": "Top", "source": "top"}
    found = [{"id": 1, "version_id": 10, "name": "Top"}, {"id": 2, "version_id": 20, "name": "New"}]
    catalog, added = cards.merge_search({"fetched_at": 5, "models": [listed_card]}, found, "q")
    assert added == 1
    assert [(m["name"], m["source"], m["queries"]) for m in catalog["models"]] == [
        ("Top", "top", ["q"]), ("New", "search", ["q"])]
    again, added = cards.merge_search(catalog, found, "q")
    assert added == 0 and again["models"][0]["queries"] == ["q"]
    fresh = cards.carry_searches(again, {"fetched_at": 9, "models": [
        {"id": 1, "version_id": 11, "name": "Top", "source": "top"}]})
    assert [(m["version_id"], m["source"], m["queries"]) for m in fresh["models"]] == [
        (11, "top", ["q"]), (20, "search", ["q"])]
    assert cards.normalize_query("  Hidden\t GEM ") == "hidden gem"


# --- the routes ------------------------------------------------------------------


def checkpoint_bytes(tmp_path):
    """A complete, tiny SDXL file, as a download would deliver it."""
    path = write_safetensors_header(tmp_path / "src.safetensors", SDXL_KEYS)
    return path.read_bytes()


def civitai_listing(request: httpx.Request) -> httpx.Response:
    if request.url.params.get("query"):
        gem = listed(3, "Hidden gem", "Illustrious", [("gem.safetensors", 1)], nsfw=True)
        if request.url.params.get_list("baseModels"):          # inside the camera's families
            return httpx.Response(200, json={"items": [
                listed(1, "Ready one", "Illustrious", [("ready.safetensors", 1)]), gem]})
        return httpx.Response(200, json={"items": [               # across every base model
            gem, listed(4, "Fluxy", "Flux.1 D", [("fluxy.safetensors", 1)])]})
    base = request.url.params.get("baseModels")
    if base == "Illustrious" and request.url.params.get("period") is None:
        ready = listed(1, "Ready one", "Illustrious", [("ready.safetensors", 1),
                                                       ("ready_fp32.safetensors", 2)])
        ready["modelVersions"][0]["files"][1]["metadata"] = {"fp": "fp32"}
        return httpx.Response(200, json={"items": [ready]})
    if base == "Anima" and request.url.params.get("period") is None:
        return httpx.Response(200, json={"items": [
            listed(2, "Too big", "Anima", [("big.safetensors", 5.4 * 1048576)], nsfw=True),
        ]})
    return httpx.Response(200, json={"items": []})


@pytest.fixture
def board(tmp_path, monkeypatch):
    from yurios.desktop.routes import settings as panel

    folder = tmp_path / "ckpt"
    folder.mkdir()
    env = tmp_path / ".env"
    env.write_text(f"SELFIE_BACKEND=off\nSELFIE_CHECKPOINT_DIR={folder}\n", encoding="utf-8")
    monkeypatch.setattr(panel, "ENV_PATH", env)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    monkeypatch.setattr(civitai, "ASYNC_TRANSPORT", httpx.MockTransport(civitai_listing))
    monkeypatch.setattr(huggingface, "ASYNC_TRANSPORT",     # nothing there: its own tests say more
                        httpx.MockTransport(lambda request: httpx.Response(200, json=[])))
    payload = checkpoint_bytes(tmp_path)
    seen = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.headers))
        if request.headers.get("authorization") != "Bearer secret-key":
            return httpx.Response(401)
        start = int(request.headers.get("range", "bytes=0-")[6:-1] or 0)
        if start:
            return httpx.Response(206, content=payload[start:],
                                  headers={"content-type": "application/octet-stream"})
        return httpx.Response(200, content=payload,
                              headers={"content-type": "application/octet-stream"})

    monkeypatch.setattr(downloads, "TRANSPORT", httpx.MockTransport(serve))
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri", enabled=False))
    # _env_file=None: this machine's .env may hold a real CIVITAI_API_KEY
    app = create_host_app(Config(_env_file=None, data_dir=tmp_path), registry)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, env=env, folder=folder, payload=payload,
                              seen=seen, root=tmp_path)


def wait_for(client, version_id, state="done", timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        jobs = client.get("/api/house/checkpoints/downloads").json()["downloads"]
        job = next((j for j in jobs if j["version_id"] == version_id), None)
        if job and job["state"] not in ("queued", "downloading"):
            assert job["state"] == state, job
            return job
        time.sleep(0.02)
    raise AssertionError("the download never finished")


def test_the_key_is_saved_to_env_and_can_be_taken_out_again(board):
    assert board.client.get("/api/house/checkpoints").json()["key_configured"] is False
    assert board.client.put("/api/house/civitai-key", json={"key": "has space"}).status_code == 422
    assert board.client.put("/api/house/civitai-key",
                            json={"key": "secret-key"}).json()["key_configured"] is True
    assert dotenv_values(board.env)["CIVITAI_API_KEY"] == "secret-key"
    # no restart: the next call already has it
    assert board.client.get("/api/house/checkpoints").json()["key_configured"] is True
    board.client.put("/api/house/civitai-key", json={"key": None})
    assert not dotenv_values(board.env).get("CIVITAI_API_KEY")


def test_the_list_is_fetched_on_request_and_cached(board):
    first = board.client.get("/api/house/checkpoints").json()
    assert first["catalog"] is None                 # opening the page fetches nothing
    catalog = board.client.post("/api/house/checkpoints/refresh").json()
    assert {(m["name"], m["status"], m["nsfw"]) for m in catalog["models"]} == {
        ("Ready one", "best", False), ("Too big", "no", True)}
    assert catalog["stale"] is False
    again = board.client.get("/api/house/checkpoints").json()["catalog"]
    assert [m["version_id"] for m in again["models"]] == [m["version_id"] for m in catalog["models"]]


def test_a_download_lands_in_the_folder_checked_and_then_sets_her_camera(board):
    board.client.post("/api/house/checkpoints/refresh")
    assert board.client.post("/api/house/checkpoints/downloads",
                             json={"version_id": 10}).status_code == 409     # no key yet
    board.client.put("/api/house/civitai-key", json={"key": "secret-key"})
    assert board.client.post("/api/house/checkpoints/downloads",
                             json={"version_id": 10}).status_code == 200
    job = wait_for(board.client, 10)
    assert job["verdict"]["status"] == "ok"
    assert (board.folder / "ready.safetensors").read_bytes() == board.payload
    assert not (board.folder / "ready.safetensors.part").exists()

    view = board.client.get("/api/house/checkpoints").json()
    assert [f["file"] for f in view["local"]["files"]] == ["ready.safetensors"]
    assert board.client.post("/api/house/checkpoints/downloads",
                             json={"version_id": 10}).status_code == 409     # already here

    used = board.client.post("/api/house/checkpoints/use", json={"file": "ready.safetensors"})
    assert used.status_code == 200 and used.json()["restart_required"] is True
    env = dotenv_values(board.env)
    assert env["SELFIE_LOCAL_MODEL"] == str(board.folder / "ready.safetensors")
    assert env["SELFIE_BACKEND"] == "diffusers"      # was off: the local renderer now
    assert board.client.get("/api/house/checkpoints").json()["current"]["pending"] is True


def test_a_download_stopped_halfway_resumes_where_it_left_off(board):
    board.client.post("/api/house/checkpoints/refresh")
    board.client.put("/api/house/civitai-key", json={"key": "secret-key"})
    half = len(board.payload) // 2
    (board.folder / "ready.safetensors.part").write_bytes(board.payload[:half])
    assert board.client.get("/api/house/checkpoints").json()["local"]["partial"] == {
        "ready.safetensors": half}
    board.client.post("/api/house/checkpoints/downloads", json={"version_id": 10})
    wait_for(board.client, 10)
    assert board.seen[-1]["range"] == f"bytes={half}-"
    assert (board.folder / "ready.safetensors").read_bytes() == board.payload


def test_what_cant_be_fetched_or_used_is_refused_with_a_reason(board):
    board.client.post("/api/house/checkpoints/refresh")
    board.client.put("/api/house/civitai-key", json={"key": "secret-key"})
    assert board.client.post("/api/house/checkpoints/downloads",
                             json={"version_id": 20}).status_code == 422     # Anima 2.9B
    assert board.client.post("/api/house/checkpoints/downloads",
                             json={"version_id": 999}).status_code == 404
    assert board.client.post("/api/house/checkpoints/use",
                             json={"file": "../.env"}).status_code == 422
    krea2_file(board.folder / "int8.safetensors", "int8_tensorwise")
    refused = board.client.post("/api/house/checkpoints/use", json={"file": "int8.safetensors"})
    assert refused.status_code == 422 and "ConvRot" in refused.json()["detail"]
    assert "SELFIE_LOCAL_MODEL" not in dotenv_values(board.env)


def test_a_wrong_key_is_a_failed_download_that_says_so(board):
    board.client.post("/api/house/checkpoints/refresh")
    board.client.put("/api/house/civitai-key", json={"key": "wrong"})
    board.client.post("/api/house/checkpoints/downloads", json={"version_id": 10})
    job = wait_for(board.client, 10, state="failed")
    assert "API key" in job["error"]
    assert not (board.folder / "ready.safetensors").exists()


def test_a_search_asks_civitai_and_its_answer_is_cached_and_downloadable(board):
    board.client.post("/api/house/checkpoints/refresh")
    assert board.client.post("/api/house/checkpoints/search", json={"query": " x "}).status_code == 422
    answer = board.client.post("/api/house/checkpoints/search",
                               json={"query": "  Hidden   GEM "}).json()
    assert (answer["query"], answer["found"], answer["added"]) == ("hidden gem", 3, 2)
    listed_now = {m["name"]: m for m in answer["catalog"]["models"]}
    assert (listed_now["Hidden gem"]["source"], listed_now["Hidden gem"]["status"]) == ("search", "best")
    assert (listed_now["Fluxy"]["family"], listed_now["Fluxy"]["status"]) == (cards.OTHER_FAMILY, "no")
    assert (listed_now["Ready one"]["source"], listed_now["Ready one"]["queries"]) == ("top", ["hidden gem"])
    # cached: the page has it without asking again, and a refresh keeps it
    board.client.post("/api/house/checkpoints/refresh")
    page = board.client.get("/api/house/checkpoints").json()
    assert cards.OTHER_FAMILY in page["families"]
    kept = {m["name"]: m for m in page["catalog"]["models"]}
    assert kept["Hidden gem"]["queries"] == ["hidden gem"]
    # and a searched card downloads like a listed one
    board.client.put("/api/house/civitai-key", json={"key": "secret-key"})
    assert board.client.post("/api/house/checkpoints/downloads",
                             json={"version_id": 30}).status_code == 200
    wait_for(board.client, 30)
    assert (board.folder / "gem.safetensors").is_file()


def test_a_search_civitai_doesnt_answer_says_so(board, monkeypatch):
    for source in (civitai, huggingface):
        monkeypatch.setattr(source, "ASYNC_TRANSPORT",
                            httpx.MockTransport(lambda request: httpx.Response(503)))
    answer = board.client.post("/api/house/checkpoints/search", json={"query": "anything"})
    assert answer.status_code == 502 and "503" in answer.json()["detail"]
    assert board.client.get("/api/house/checkpoints").json()["catalog"] is None


def test_another_file_of_a_version_downloads_beside_the_recommended_one(board):
    board.client.post("/api/house/checkpoints/refresh")
    board.client.put("/api/house/civitai-key", json={"key": "secret-key"})
    card = next(m for m in board.client.get("/api/house/checkpoints").json()["catalog"]["models"]
                if m["version_id"] == 10)
    assert [(v["file"], v["recommended"]) for v in card["variants"]] == [
        ("ready.safetensors", True), ("ready_fp32.safetensors", False)]
    assert board.client.post("/api/house/checkpoints/downloads", json={
        "version_id": 10, "file": "elsewhere.safetensors"}).status_code == 404
    for name in ("ready_fp32.safetensors", None):            # None: the recommended one
        body = {"version_id": 10, **({"file": name} if name else {})}
        assert board.client.post("/api/house/checkpoints/downloads", json=body).status_code == 200
    for name in ("ready_fp32.safetensors", "ready.safetensors"):
        deadline = time.monotonic() + 10
        while not (board.folder / name).is_file() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert (board.folder / name).read_bytes() == board.payload
    assert board.client.delete("/api/house/checkpoints/downloads/ready.safetensors").status_code == 404


def put_file(board, name):
    path = board.folder / name
    path.write_bytes(board.payload)
    return path


def test_a_checkpoint_comes_off_the_disk_and_can_be_fetched_again(board):
    board.client.post("/api/house/checkpoints/refresh")
    board.client.put("/api/house/civitai-key", json={"key": "secret-key"})
    board.client.post("/api/house/checkpoints/downloads", json={"version_id": 10})
    wait_for(board.client, 10)
    other = put_file(board, "other.safetensors")
    answer = board.client.delete("/api/house/checkpoints/files/ready.safetensors").json()
    assert answer == {"deleted": "ready.safetensors", "freed_bytes": len(board.payload),
                      "restart_required": False}
    assert other.exists()
    view = board.client.get("/api/house/checkpoints").json()
    assert [f["file"] for f in view["local"]["files"]] == ["other.safetensors"]
    assert view["downloads"] == [] and view["free_bytes"] > 0
    assert board.client.post("/api/house/checkpoints/downloads",
                             json={"version_id": 10}).status_code == 200


def test_an_unfinished_download_can_be_deleted_but_not_a_running_one(board):
    part = board.folder / "ready.safetensors.part"
    part.write_bytes(b"half")
    job = downloads.Job(10, "ready.safetensors", board.folder, "", state="downloading")
    jobs = board.client.app.state.checkpoint_downloads.jobs
    jobs[job.file] = job
    url = "/api/house/checkpoints/files/ready.safetensors"
    assert board.client.delete(url).status_code == 409 and part.exists()
    job.state = "failed"
    assert board.client.delete(url).json()["freed_bytes"] == 4
    assert not part.exists() and not jobs
    assert board.client.delete(url).status_code == 404


def test_delete_reaches_only_checkpoints_in_the_folder(board):
    (board.folder / "notes.txt").write_text("mine")
    outside = board.root / "outside.safetensors"
    outside.write_bytes(b"x")
    for name in ("notes.txt", ".hidden.safetensors", "..%2Foutside.safetensors", "..%2F.env"):
        assert board.client.delete(f"/api/house/checkpoints/files/{name}").status_code >= 400
    assert outside.exists() and board.env.exists() and (board.folder / "notes.txt").exists()


def test_the_checkpoint_in_use_is_kept_until_she_stops_using_it(board):
    path = put_file(board, "hers.safetensors")
    put_file(board, "other.safetensors")
    # a blank folder follows the model, as on an install that never set one
    board.env.write_text(f"SELFIE_BACKEND=diffusers\nSELFIE_LOCAL_MODEL={path}\n")
    url = "/api/house/checkpoints/files/hers.safetensors"
    refused = board.client.delete(url)
    assert refused.status_code == 409 and "stop using" in refused.json()["detail"]
    assert path.exists()

    assert board.client.post("/api/house/checkpoints/use", json={}).status_code == 422
    stopped = board.client.post("/api/house/checkpoints/use", json={"file": None})
    assert stopped.status_code == 200 and stopped.json()["restart_required"] is True
    assert path.exists() and not dotenv_values(board.env)["SELFIE_LOCAL_MODEL"]
    view = board.client.get("/api/house/checkpoints").json()
    assert view["current"]["file"] == "" and view["folder"] == str(board.folder)
    assert len(view["local"]["files"]) == 2         # the folder didn't move away
    assert board.client.delete(url).status_code == 200 and not path.exists()


@pytest.mark.parametrize("status, body, says, not_says", [
    (403, {"error": "Early Access", "message": "You can use Buzz access it now!"},
     "Early Access", "check your API key"),
    (401, {"error": "Unauthorized", "message": "requires you to be logged in"},
     "requires you to be logged in", "Buzz"),
    (403, None, "check your API key", "Buzz"),
])
def test_a_refused_download_says_what_civitai_said(board, monkeypatch, status, body, says, not_says):
    """A model that costs Buzz was reported as a key to check, and the key was fine."""
    monkeypatch.setattr(downloads, "TRANSPORT", httpx.MockTransport(
        lambda request: httpx.Response(status, json=body) if body
        else httpx.Response(status, text="<Error>AccessDenied</Error>")))
    board.client.post("/api/house/checkpoints/refresh")
    board.client.put("/api/house/civitai-key", json={"key": "secret-key"})
    board.client.post("/api/house/checkpoints/downloads", json={"version_id": 10})
    error = wait_for(board.client, 10, state="failed")["error"]
    assert says in error and not_says not in error


def test_a_version_civitai_charges_for_is_marked():
    model = listed(1, "Ill", "Illustrious", [("ill.safetensors", 1)])
    version = model["modelVersions"][0]
    assert civitai.classify(model, FAM["Illustrious"])["paid"] is None
    version.update(availability="Public", paidAccess={"permanent": True, "endsAt": None})
    assert civitai.classify(model, FAM["Illustrious"])["paid"] == {"until": ""}
    version["paidAccess"] = {"permanent": False, "endsAt": "2027-01-05T10:00:00.000Z"}
    assert civitai.classify(model, FAM["Illustrious"])["paid"] == {"until": "2027-01-05"}


@pytest.mark.parametrize("pressed, left", [(True, False), (False, True)])
def test_a_cancel_the_connection_drops_under_is_still_a_cancel(tmp_path, monkeypatch,
                                                                pressed, left):
    """Cancelled as the stream broke, a download was called failed and its
    partial file stayed. A server going down stops it too, and keeps the file."""
    shelf = downloads.Downloads()
    job = downloads.Job(10, "a.safetensors", tmp_path, "https://civitai.com/x")
    shelf.jobs[job.file] = job
    part = tmp_path / "a.safetensors.part"

    def dropped(job, part, have, api_key):
        part.write_bytes(b"half")
        if pressed:
            shelf.cancel(job.file)
        else:
            shelf.stop_all()
        raise httpx.ReadError("gone")

    monkeypatch.setattr(shelf, "_stream", dropped)
    shelf._run(job, "key")
    assert (job.state, job.error, part.exists()) == ("cancelled", "", left)


def test_prompts_are_scoped_to_one_local_file_and_reset_without_losing_other_fields(board):
    from yurios.forge import prompts
    from yurios.world.selfies import build_forge

    name = "first.safetensors"
    path = write_safetensors_header(board.folder / name, SDXL_KEYS)
    second = write_safetensors_header(board.folder / "second.safetensors", SDXL_KEYS)
    url = "/api/house/checkpoints/prompts/"
    house = board.root / prompts.HOUSE_FILE
    prompts.write(house, prompts.parse({"models": {
        name: {"quality_postfix": "finish"}, second.name: {"base_negative": "unchanged"}}}))
    camera, _ = build_forge(Config(_env_file=None, data_dir=board.root, selfie_backend="diffusers",
                                  selfie_local_model=str(path)))
    fields = board.client.get(url + name).json()["fields"]
    assert fields["quality_positive"]["inherited"] == "masterpiece, best quality, amazing quality"
    assert fields["base_negative"]["inherited"] == "bad quality, worst quality, worst detail, sketch, censor"
    assert board.client.put(url + name, json={"base_negative": "missing positive"}).status_code == 422
    assert board.client.get(url + "absent.safetensors").status_code == 404
    payload = {"base_negative": "blur", "quality_positive": "crisp focus"}
    assert board.client.put(url + name, json=payload).status_code == 200
    shot = camera.preview(look="at the lake", rating="general", style="oil painting")
    assert shot.prompt.startswith("crisp focus, general, ") and "oil painting" in shot.prompt
    assert "blur" in shot.negative and "worst quality" not in shot.negative
    assert board.client.get(url + second.name).json()["fields"]["base_negative"]["override"] == "unchanged"
    assert board.client.put(url + name, json=dict.fromkeys(payload, "")).status_code == 200
    assert prompts.load(house).models[name] == {"quality_postfix": "finish"}
    assert camera.preview(look="outside").prompt.startswith("masterpiece, best quality")


def test_catalog_family_defaults_cover_variants_and_survive_refresh(board):
    from yurios.world.host.checkpoints import CATALOG_FILE

    path = write_safetensors_header(board.folder / "variant.safetensors", SDXL_KEYS)
    catalog = {"models": [{"base_model": "Pony", "variants": [{"file": path.name}]}]}
    store = cards.CatalogStore(board.root / CATALOG_FILE)
    url = "/api/house/checkpoints/prompts/" + path.name
    for contents in (catalog, cards.carry_searches(catalog, {"models": []})):
        store.save(contents)
        fields = board.client.get(url).json()["fields"]
        assert fields["quality_positive"]["inherited"].startswith("score_9, score_8_up")
        assert fields["base_negative"]["inherited"].startswith("score_1")


def test_ratings_edit_live_across_cameras_and_can_revert_one_scope(board):
    from yurios.world.selfies import build_forge

    url = "/api/house/selfie-ratings"
    name = "one & two.safetensors"
    path = write_safetensors_header(board.folder / name, SDXL_KEYS)
    camera, _ = build_forge(Config(_env_file=None, data_dir=board.root, selfie_backend="diffusers",
                                  selfie_local_model=str(path)))

    def save(model, rows):
        response = board.client.put(url, json={"model": model, "ratings": rows})
        assert response.status_code == 200, response.text
        return response.json()

    initial = board.client.get(url, params={"model": name}).json()
    assert initial["source"] == "shipped"
    assert [row["tag"] for row in initial["ratings"]] == ["general", "sensitive", "nsfw", "explicit"]
    house = initial["ratings"]
    house[2]["tag"] = "rating:adult"
    save("", house)
    assert camera.preview(look="portrait", rating="rating:adult").plan["rating"] == "rating:adult"
    local = house[:-1] + [{"tag": "studio", "meaning": "A professionally staged scene"}]
    local[2] = {"tag": "custom_adult", "meaning": "Artistic adult nudity"}
    assert save(name, local)["inherited"] == house
    assert camera.preview(look="portrait", rating="custom_adult").prompt.startswith(
        "masterpiece, best quality, amazing quality, custom_adult, ")
    with pytest.raises(ValueError):
        camera.preview(look="portrait", rating="explicit")
    assert camera.preview(look="portrait", rating="studio").plan["rating"] == "studio"
    camera.set_backend("openrouter", model="vendor/another")
    assert camera.preview(look="adult nudity").plan["rating_profile"] == "house"
    save("vendor/another", [{"tag": "adults", "meaning": "For adult audiences"}])
    assert "Content rating: adults." in camera.preview(look="portrait", rating="adults").prompt
    assert save(name, None)["source"] == "house"
    assert save("", None)["source"] == "shipped"
    assert camera.preview(look="portrait", rating="adults").plan["rating"] == "adults"
    camera.set_backend("diffusers", model_path=str(path))
    assert camera.preview(look="portrait", rating="nsfw").plan["rating"] == "nsfw"


def test_rating_errors_never_clobber_saved_profiles(board):
    from yurios.forge import ratings
    url = "/api/house/selfie-ratings"
    row = {"tag": "safe", "meaning": "Everyday"}
    valid = {"model": "", "ratings": [row]}
    assert board.client.put(url, json=valid).status_code == 200
    path = board.root / ratings.FILE
    original = path.read_bytes()
    for rows in ([], [row, dict(row, tag="SAFE")], [None], [dict(row, tag="")],
                 [dict(row, meaning="")], [dict(row, tag="off")], [dict(row, cues=42)]):
        assert board.client.put(url, json=dict(valid, ratings=rows)).status_code == 422
    assert board.client.put(url, json={"ratings": None}).status_code == 422
    assert path.read_bytes() == original
    path.write_text("{")
    assert board.client.put(url, json=valid).status_code == 422
    assert path.read_text() == "{"
    assert ratings.for_camera(board.root, "new").rows == ratings.DEFAULTS
