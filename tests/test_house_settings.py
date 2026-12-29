"""House settings' own surfaces (SPEC §11.3, §11.4).

The `.env` table is tests/test_envfile.py's. These are the things House settings
does that are not lines in that file: restarting the server it was saved for,
editing the files `.env` only names (her third-party MCP servers, the house
scene overlay), and managing a character's night jobs, scene library and skills.
"""
from __future__ import annotations

import asyncio
import datetime

import httpx

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException

from yurios import daemon
from yurios.app import vaultgit
from yurios.characters import CharacterRegistry
from yurios.mind.workspace import SkillStore
from yurios.world.config import Config
from yurios.world.host import create_host_app
from yurios.world.host import house as house_routes
from yurios.world.host import modules as module_routes
from yurios.world.host.hosting import CharacterHost

from tests.test_host import fake_character_app, record

JOB = """---
name: {name}
title: A small night
enabled: true
---

You are {{char}}. Look back over the day and write one line.
"""


def job_zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return buffer.getvalue()


def test_night_job_zip_limits_expanded_bytes_before_any_write(board):
    archive = job_zip([("oversize.md", JOB.format(name="oversize") +
                        "x" * module_routes.MAX_IMPORT_BYTES)])
    assert len(archive) < module_routes.MAX_IMPORT_BYTES
    result = board.client.post("/api/characters/yuri/dream-jobs/import",
                               files={"files": ("jobs.zip", archive)})
    assert result.status_code == 413
    assert not list(Path(board.registry.require("yuri").paths.vault).rglob("oversize.md"))


def test_night_job_zip_limits_total_bytes_and_member_count(board, monkeypatch):
    monkeypatch.setattr(module_routes, "MAX_IMPORT_TOTAL_BYTES", 300)
    entries = [(f"job{i}.md", JOB.format(name=f"job{i}") + "x" * 100) for i in range(3)]
    result = board.client.post("/api/characters/yuri/dream-jobs/import",
                               files={"files": ("jobs.zip", job_zip(entries))})
    assert result.status_code == 413
    monkeypatch.setattr(module_routes, "MAX_ARCHIVE_MEMBERS", 2)
    result = board.client.post("/api/characters/yuri/dream-jobs/import",
                               files={"files": ("jobs.zip", job_zip(entries))})
    assert result.status_code == 413


def test_night_job_zip_bounds_streamed_bytes_even_when_metadata_lies(monkeypatch):
    archive = job_zip([("audit.md", "short")])
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda *_args, **_kwargs:
                        io.BytesIO(b"x" * 201))
    with pytest.raises(HTTPException) as caught:
        module_routes._read_job_upload(archive, "jobs.zip", remaining_bytes=200,
                                       remaining_files=1)
    assert caught.value.status_code == 413


@pytest.fixture
def board(tmp_path, monkeypatch):
    """A switchboard with one parked character (no runtime: the file routes
    must work without one) and a scratch `.env` every house file hangs off."""
    from yurios.desktop.routes import settings as panel

    env = tmp_path / ".env"
    env.write_text("CHAT_MODEL=old\n", encoding="utf-8")
    monkeypatch.setattr(panel, "ENV_PATH", env)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri", enabled=False))
    registry.add(record(tmp_path, "mia", enabled=False))
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, app=app, env=env, root=tmp_path,
                              registry=registry)


# --- restart ----------------------------------------------------------------------

def test_an_unsupervised_server_will_not_end_itself(board, monkeypatch):
    """Nobody would start it again — so the button says so instead of stopping
    the house."""
    monkeypatch.delenv(daemon.SUPERVISED_ENV, raising=False)
    board.app.state.restartable = True
    assert board.client.get("/api/house").json()["restartable"] is False
    assert board.client.post("/api/house/restart").status_code == 409


def test_a_supervised_server_ends_itself_to_be_started_again(board, monkeypatch):
    monkeypatch.setenv(daemon.SUPERVISED_ENV, "1")
    monkeypatch.setattr(house_routes, "RESTART_DELAY_S", 0.0)
    board.app.state.restartable = True
    server = SimpleNamespace(should_exit=False)
    board.app.state.server = server
    house = board.client.get("/api/house").json()
    assert house["restartable"] is True and house["boot_id"]

    answer = board.client.post("/api/house/restart")
    assert answer.status_code == 200
    assert board.app.state.restart_requested is True
    board.client.get("/api/house")              # let the loop run the scheduled stop
    assert server.should_exit is True


def test_a_second_tab_asking_for_the_same_restart_is_told_it_is_under_way(board, monkeypatch):
    """Two setup tabs follow one download and both ask when it lands. The second
    used to get a 409 and stay on the form while the house restarted under it."""
    monkeypatch.setenv(daemon.SUPERVISED_ENV, "1")
    monkeypatch.setattr(house_routes, "RESTART_DELAY_S", 60.0)
    stops = []
    monkeypatch.setattr(daemon, "request_stop", lambda *a, **kw: stops.append(a))
    board.app.state.restartable = True
    board.app.state.server = SimpleNamespace(should_exit=False)
    boot = board.client.get("/api/house").json()["boot_id"]
    stale = board.client.post("/api/house/restart", headers={"X-YuriOS-Boot-ID": "previous"})
    assert stale.status_code == 412 and not board.app.state.server.should_exit
    assert not getattr(board.app.state, "restart_requested", False)
    first, second = (board.client.post("/api/house/restart") for _ in range(2))
    assert first.status_code == second.status_code == 200
    assert second.json() == {"restarting": True, "boot_id": boot}
    # a quit still waits its turn
    assert board.client.post("/api/house/quit", json={"boot_id": boot}).status_code == 409
    assert not stops


# --- support bundle (SPEC §36.7) ------------------------------------------------------

def test_the_board_writes_a_support_bundle_and_hands_it_back(board, monkeypatch):
    """`yurios doctor --bundle` without a terminal: written where the CLI writes
    it, fetched by name, and only the page's own newest few are kept."""
    monkeypatch.setenv("YURIOS_ROOT", str(board.root))
    written = []
    folder = board.root / ".yurios" / "support"
    folder.mkdir(parents=True)
    cli = folder / "yurios-support-20261219-090000.zip"
    with zipfile.ZipFile(cli, "w") as archive:
        archive.writestr("README.txt", "terminal copy")

    def fake_write(root, *, from_house):
        stamp = f"20261220-1000{len(written):02d}"
        path = daemon.runtime_dir(root) / "support" / f"yurios-support-{stamp}.zip"
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as archive:
            if from_house:
                archive.comment = house_routes.support.HOUSE_BUNDLE
            archive.writestr("README.txt", "browser copy")
        written.append(path)
        return path

    monkeypatch.setattr(house_routes.support, "write_bundle", fake_write)
    for _ in range(house_routes.SUPPORT_KEEP + 2):
        made = board.client.post("/api/house/support-bundle")
        assert made.status_code == 200
    answer = made.json()
    assert answer["filename"] == written[-1].name
    assert answer["size"] == written[-1].stat().st_size
    assert answer["folder"] == str(board.root / ".yurios" / "support")

    fetched = board.client.get(answer["url"])
    assert fetched.status_code == 200 and fetched.content == written[-1].read_bytes()
    assert "attachment" in fetched.headers["content-disposition"]
    kept = sorted(p.name for p in (board.root / ".yurios" / "support").iterdir())
    assert kept == [cli.name] + [p.name for p in written[-house_routes.SUPPORT_KEEP:]]


def test_a_house_bundle_never_overwrites_a_cli_bundle_from_the_same_second(board, monkeypatch):
    monkeypatch.setenv("YURIOS_ROOT", str(board.root))
    support = house_routes.support
    monkeypatch.setattr(support, "doctor_text", lambda cfg: "doctor table\n")
    write = support.write_bundle
    now = datetime.datetime(2026, 12, 20, 10, 0)
    cli = write(board.root, now=now)
    original = cli.read_bytes()
    monkeypatch.setattr(support, "write_bundle", lambda root, **kw: write(root, now=now, **kw))
    assert board.client.post("/api/house/support-bundle").status_code == 409
    assert cli.read_bytes() == original


@pytest.mark.parametrize("linked_folder", [False, True])
def test_support_download_rejects_links_even_with_a_valid_bundle_name(board, monkeypatch, linked_folder):
    monkeypatch.setenv("YURIOS_ROOT", str(board.root))
    folder = board.root / ".yurios" / "support"
    folder.parent.mkdir(parents=True, exist_ok=True)
    name = "yurios-support-20261220-100000.zip"
    try:
        if linked_folder:
            (board.root / name).write_bytes(b"outside the support directory")
            folder.symlink_to(board.root, target_is_directory=True)
        else:
            folder.mkdir()
            (folder / name).symlink_to(board.env)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert board.client.get(f"/api/house/support-bundle/{name}").status_code == 404


def test_a_support_bundle_is_fetched_only_by_its_own_name(board, monkeypatch):
    monkeypatch.setenv("YURIOS_ROOT", str(board.root))
    (board.root / ".env").write_text("SECRET=x\n", encoding="utf-8")
    # A slash never reaches the route at all; it is not served either way.
    escaped = board.client.get("/api/house/support-bundle/..%2F.env")
    assert escaped.status_code != 200 and b"SECRET" not in escaped.content
    for name in (".env", "yurios-support-x.zip", "yurios-support-20261220-100000.zip"):
        assert board.client.get(f"/api/house/support-bundle/{name}").status_code == 404


def test_a_real_bundle_from_the_board_carries_no_env_secret(board, monkeypatch):
    monkeypatch.setenv("YURIOS_ROOT", str(board.root))
    secret = "sk-or-v1-" + "a1b2c3d4" * 6
    (board.root / ".env").write_text(f"OPENROUTER_API_KEY={secret}\n", encoding="utf-8")
    monkeypatch.setattr(house_routes.support, "doctor_text", lambda cfg: "doctor table\n")
    made = board.client.post("/api/house/support-bundle")
    assert made.status_code == 200
    body = board.client.get(made.json()["url"]).content
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        assert archive.comment == house_routes.support.HOUSE_BUNDLE
        names = archive.namelist()
        assert any(n.endswith("/README.txt") for n in names)
        for n in names:
            assert secret not in archive.read(n).decode("utf-8", "replace")


# --- MCP servers --------------------------------------------------------------------

def test_mcp_servers_are_written_where_env_will_look_and_env_is_pointed_at_them(board):
    first = board.client.get("/api/house/mcp-servers").json()
    assert first["configured"] is False and first["servers"] == {}

    saved = board.client.put("/api/house/mcp-servers", json={"servers": {
        "fetch": {"command": "uvx", "args": ["mcp-server-fetch"], "rate": 4},
        "later": {"command": "node", "args": ["x.js"], "disabled": True},
    }})
    assert saved.status_code == 200
    path = board.root / "mcp-servers.json"
    data = json.loads(path.read_text())
    assert data["mcpServers"]["fetch"]["args"] == ["mcp-server-fetch"]
    assert data["mcpServers"]["later"]["disabled"] is True
    assert "MCP_SERVERS=./mcp-servers.json" in board.env.read_text()

    again = board.client.get("/api/house/mcp-servers").json()
    assert again["configured"] is True and set(again["servers"]) == {"fetch", "later"}


def test_an_mcp_server_the_loader_would_refuse_is_refused_at_the_form(board):
    bad = board.client.put("/api/house/mcp-servers",
                           json={"servers": {"x": {"args": ["y"]}}})
    assert bad.status_code == 422 and "no command" in bad.json()["detail"]
    worse = board.client.put("/api/house/mcp-servers",
                             json={"servers": {"../evil": {"command": "sh"}}})
    assert worse.status_code == 422
    assert not (board.root / "mcp-servers.json").exists()


def test_a_disabled_server_stays_in_the_file_and_is_not_spawned(tmp_path):
    from yurios.world.tools.client import load_servers

    path = tmp_path / "mcp-servers.json"
    path.write_text(json.dumps({"mcpServers": {
        "on": {"command": "uvx"}, "off": {"command": "node", "disabled": True}}}))
    assert [s["name"] for s in load_servers(path)] == ["on"]


def test_testing_a_server_reports_why_it_did_not_start(board):
    answer = board.client.post("/api/house/mcp-servers/test", json={
        "name": "nothing", "server": {"command": "/no/such/binary-for-yurios"}}).json()
    assert answer["ok"] is False and answer["error"]


# --- the house scene overlay ------------------------------------------------------------

def test_the_scene_overlay_is_kept_verbatim_and_named_in_env(board):
    text = "# my rooftop\nscenes:\n  rooftop: on a rainy rooftop at night\n"
    assert board.client.put("/api/house/selfie-overlay",
                            json={"text": text}).status_code == 200
    assert (board.root / "data" / "selfie-extra.yaml").read_text() == text
    assert "SELFIE_TEMPLATES_EXTRA=./data/selfie-extra.yaml" in board.env.read_text()
    assert board.client.get("/api/house/selfie-overlay").json()["text"] == text

    broken = board.client.put("/api/house/selfie-overlay", json={"text": "scenes: [a, b"})
    assert broken.status_code == 422


# --- night jobs as modules ------------------------------------------------------------

def test_a_parked_characters_night_can_be_written_and_read_back(board):
    saved = board.client.put("/api/characters/yuri/dream-jobs/stars",
                             json={"text": JOB.format(name="stars")})
    assert saved.status_code == 200
    jobs = board.client.get("/api/characters/yuri/dream-jobs").json()
    stars = next(job for job in jobs["jobs"] if job["name"] == "stars")
    assert stars["front"]["title"] == "A small night" and jobs["running"] is False

    refused = board.client.put("/api/characters/yuri/dream-jobs/stars",
                               json={"text": JOB.format(name="other")})
    assert refused.status_code == 422 and "agree" in refused.json()["detail"]
    assert board.client.put("/api/characters/yuri/dream-jobs/..%2Fsoul",
                            json={"text": "x"}).status_code in (400, 404)

    assert board.client.delete("/api/characters/yuri/dream-jobs/stars").json()["deleted"]


def test_night_jobs_export_as_a_zip_and_import_into_another_character(board):
    for name in ("stars", "letters"):
        board.client.put(f"/api/characters/yuri/dream-jobs/{name}",
                         json={"text": JOB.format(name=name)})
    exported = board.client.get("/api/characters/yuri/dream-jobs/export")
    assert exported.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(exported.content)).namelist()
    assert {"stars.md", "letters.md"} <= set(names)
    # the folder's README is its documentation, not a job: never exported
    assert not any(n.lower() == "readme.md" for n in names)

    imported = board.client.post(
        "/api/characters/mia/dream-jobs/import",
        files=[("files", ("yuri-night-jobs.zip", exported.content, "application/zip")),
               ("files", ("broken.md", b"no frontmatter here", "text/markdown"))]).json()
    assert {"stars", "letters"} <= set(imported["imported"]), imported
    assert imported["refused"][0]["file"] == "broken.md"
    # one line per refusal — the runner's worked example is for its own editor
    assert "\n" not in imported["refused"][0]["reason"]
    assert imported["refused"][0]["reason"].startswith("a job starts with YAML frontmatter")

    # the same again: hers now, so skipped unless asked to replace
    again = board.client.post(
        "/api/characters/mia/dream-jobs/import",
        files=[("files", ("stars.md", JOB.format(name="stars").encode(), "text/markdown"))]).json()
    assert again["skipped"] == ["stars"] and again["imported"] == []


def test_an_imported_job_is_filed_under_the_name_it_declares():
    text = JOB.format(name="diary")
    assert module_routes.declared_name(text, "fallback") == "diary"
    renamed = module_routes.with_name(text, "night-diary")
    assert "name: night-diary" in renamed and "name: diary" not in renamed
    assert renamed.endswith("write one line.\n")
    # only the name line moves: the blank line before the prompt survives
    assert renamed == text.replace("name: diary", "name: night-diary")
    assert module_routes.is_job_file("diary.md")
    assert not module_routes.is_job_file("README.md")
    assert not module_routes.is_job_file("dreams/.hidden.md")
    bare = "---\ntitle: t\n---\n\nbody\n"
    assert module_routes.declared_name(bare, "from-file") == "from-file"
    assert module_routes.with_name(bare, "x").startswith("---\nname: x\ntitle: t\n---\n")


# --- skills --------------------------------------------------------------------------

def test_parked_character_skills_share_the_runtime_store_and_vault_history(board, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(board.root / "state"))
    vault = Path(board.registry.require("yuri").paths.vault)
    store = SkillStore(vault / "skills")
    vaultgit.ensure_repo(vault)
    endpoint = "/api/characters/yuri/skills"
    path = f"{endpoint}/tea-timer"
    text = "---\nname: tea-timer\ndescription: When making tea\nmetadata: keep me\n---\n\nTime a steep.\n"

    assert board.client.put(path, json={"text": text, "create": True}).status_code == 200
    assert "tea-timer" in store.catalog()
    assert board.client.put(path, json={"text": text, "create": True}).status_code == 409
    assert board.client.get(path).json()["text"] == text
    assert board.client.get("/api/characters/mia/skills").json() == {"skills": []}

    store.write("tea-timer/steep-times.md", "For black tea, start with three minutes.\n")
    changed = text.replace("metadata:", "enabled: false\nmetadata:")
    assert board.client.put(path, json={"text": changed}).status_code == 200
    assert board.client.get(path).json()["text"] == changed
    skill, = board.client.get(endpoint).json()["skills"]
    assert skill["enabled"] is False
    assert skill["files"] == ["steep-times.md"]
    assert store.catalog() == ""

    assert board.client.delete(path).json()["deleted"] is True
    assert not (store.root / "tea-timer").exists()
    assert board.client.put(path, json={"text": text}).status_code == 404
    assert [row["subject"] for row in vaultgit.log_records(vault, limit=3)] == [
        "skills: removed tea-timer", "skills: edited tea-timer", "skills: added tea-timer"]


def test_skill_editor_can_repair_a_file_and_cannot_delete_a_linked_folder(board):
    store = SkillStore(Path(board.registry.require("yuri").paths.vault) / "skills")
    store.write("older Skill/SKILL.md", "Legacy prose.\n")
    endpoint = "/api/characters/yuri/skills"
    path = f"{endpoint}/older%20Skill"
    assert board.client.get(path).json()["text"] == "Legacy prose.\n"
    bad = "---\ndescription: broken: YAML\n---\n\nInstructions.\n"
    assert board.client.put(path, json={"text": bad}).status_code == 422
    assert store.read("older Skill/SKILL.md") == "Legacy prose.\n"
    fixed = "---\ndescription: When needed\n---\n\nInstructions.\n"
    assert board.client.put(path, json={"text": fixed}).status_code == 200

    (store.root / "alias").symlink_to(store.root / "older Skill", target_is_directory=True)
    assert board.client.delete(f"{endpoint}/alias").status_code == 400
    assert store.read("older Skill/SKILL.md") == fixed


# --- scene libraries as modules --------------------------------------------------------

def test_a_scene_library_exports_as_yaml_and_parses_back_into_rows(board):
    exported = board.client.get("/api/characters/yuri/selfie-templates/export")
    assert exported.status_code == 200
    assert 'filename="yuri-selfie.yaml"' in exported.headers["content-disposition"]

    parsed = board.client.post("/api/selfie-templates/parse",
                               json={"text": exported.text}).json()["book"]
    assert parsed["slots"]["scenes"], "the shipped library has scenes"
    assert board.client.post("/api/selfie-templates/parse",
                             json={"text": "tool_hint: only words\n"}).status_code == 422
    assert board.client.post("/api/selfie-templates/parse",
                             json={"text": "scenes: [not, a, mapping]\n"}).status_code == 422


# --- the model picker ----------------------------------------------------------------

def test_the_picker_browses_a_gateway_saved_a_moment_ago(board, monkeypatch):
    """Save an address, then browse it: the listing reads what the panel saved,
    not what the process booted with, and the key rides with its own address."""
    from yurios.app.providers import catalog

    asked = []

    async def fetch(url, headers=None):
        asked.append((url, headers))
        return {"data": [{"id": "venice-uncensored"}]}

    monkeypatch.setattr(catalog, "_fetch_json", fetch)
    before = board.client.get("/api/models", params={"provider": "openai_compatible"}).json()
    assert before["models"] == [] and "OPENAI_COMPATIBLE_BASE_URL" in before["error"]

    board.env.write_text("OPENAI_COMPATIBLE_BASE_URL=https://gw.example/v1\n"
                         "OPENAI_COMPATIBLE_API_KEY=gw-key\n", encoding="utf-8")
    after = board.client.get("/api/models", params={"provider": "openai_compatible"}).json()
    assert after == {"models": ["venice-uncensored"]}
    assert asked == [("https://gw.example/v1/models", {"Authorization": "Bearer gw-key"})]


def test_a_saved_address_never_borrows_the_booted_key(board, monkeypatch):
    """The house booted pointing at one server with its key; a new address saved
    without a key is browsed keyless, not with the old server's key."""
    from yurios.app.providers import catalog

    asked = []

    async def fetch(url, headers=None):
        asked.append((url, headers))
        return {"data": []}

    monkeypatch.setattr(catalog, "_fetch_json", fetch)
    booted = board.app.state.host.base
    board.app.state.host.base = booted.model_copy(update={
        "openai_compatible_base_url": "https://old.example/v1",
        "openai_compatible_api_key": "old-key"})
    board.env.write_text("OPENAI_COMPATIBLE_BASE_URL=https://new.example/v1\n"
                         "OPENAI_COMPATIBLE_API_KEY=\n", encoding="utf-8")
    board.client.get("/api/models", params={"provider": "openai_compatible"})
    assert asked == [("https://new.example/v1/models", None)]


def test_import_limits_count_replacement_decoded_text(monkeypatch):
    from yurios.world.host import modules
    monkeypatch.setattr(modules, "MAX_IMPORT_BYTES", 10)
    with pytest.raises(HTTPException) as exc:
        modules._read_job_upload(b"\xff" * 5, "job.md", remaining_bytes=100,
                                 remaining_files=1)
    assert exc.value.status_code == 413


def _refusing(status):
    async def fetch(url, headers=None):
        request = httpx.Request("GET", url)
        raise httpx.HTTPStatusError(str(status), request=request,
                                    response=httpx.Response(status, request=request))
    return fetch


def test_a_401_says_the_server_wants_a_key_and_where_it_goes(monkeypatch):
    """"couldn't reach" for a server that answered is the wrong diagnosis: a
    401 says a key is wanted and carries where it goes, for the picker to take
    it in place — the house line for the house's own listing (SPEC §31.1)."""
    from types import SimpleNamespace as NS

    from yurios.app.providers import catalog

    monkeypatch.setattr(catalog, "_fetch_json", _refusing(401))
    keyless = NS(lmstudio_base_url="http://localhost:1234/v1", lmstudio_api_key="")
    house = asyncio.run(catalog.provider_models(keyless, "lmstudio"))
    assert house["error"] == "LM Studio requires an API key (HTTP 401)"
    assert house["key"] == {"provider": "lmstudio", "label": "LM Studio", "refused": False,
                            "scope": "house", "field": "LMSTUDIO_API_KEY"}
    # listed for a character, the caller says where her key goes instead
    hers = asyncio.run(catalog.provider_models(
        keyless, "lmstudio", key_fix={"scope": "profile", "profile": "gpu"}))
    assert hers["key"]["scope"] == "profile" and "field" not in hers["key"]

    keyed = NS(lmstudio_base_url="http://localhost:1234/v1", lmstudio_api_key="sk-old")
    assert "refused the API key" in asyncio.run(
        catalog.provider_models(keyed, "lmstudio"))["error"]

    monkeypatch.setattr(catalog, "_fetch_json", _refusing(500))
    assert "couldn't reach" in asyncio.run(catalog.provider_models(keyless, "lmstudio"))["error"]


def test_her_room_browses_a_provider_through_her_profile(tmp_path, monkeypatch):
    """The room's picker (her brain panel) asks the host how she would reach the
    provider being browsed, rather than reading the config of the model she is
    on now — which carries no key for a server she has not moved to yet."""
    from fastapi import FastAPI

    from yurios.app.providers import catalog
    from yurios.desktop.routes import settings as panel

    monkeypatch.setattr(panel, "ENV_PATH", tmp_path / ".env")
    house = Config(data_dir=tmp_path, _env_file=None)
    asked, resolved = [], []

    async def fetch(url, headers=None):
        asked.append((url, headers))
        return {"data": [{"id": "gemma"}]}

    async def listing(provider, base):
        resolved.append((provider, base is not None))
        return await catalog.provider_models(
            house.model_copy(update={"lmstudio_base_url": "http://gpu.lan:1234/v1",
                                     "lmstudio_api_key": "sk-profile"}), provider)

    monkeypatch.setattr(catalog, "_fetch_json", fetch)
    app = FastAPI()
    app.include_router(panel.router)
    app.state.rt = SimpleNamespace(cfg=house.model_copy(update={"lmstudio_api_key": ""}))
    app.state.house_config = house
    app.state.list_models = listing
    monkeypatch.setattr(panel, "_require_local", lambda request: None)

    body = TestClient(app).get("/api/models", params={"provider": "lmstudio"}).json()

    assert body == {"models": ["gemma"]}
    assert resolved == [("lmstudio", True)]
    # the listing, then which model is loaded — same server, same profile key
    assert asked[0] == ("http://gpu.lan:1234/v1/models", {"Authorization": "Bearer sk-profile"})
    assert all(url.startswith("http://gpu.lan:1234/") for url, _ in asked)
    assert all(headers == {"Authorization": "Bearer sk-profile"} for _, headers in asked)


def test_a_listing_says_which_models_the_local_server_has_loaded(monkeypatch):
    """`/v1/models` is what LM Studio has on disk; which one it is running is on
    its own API beside it. The picker lists that one first and marks it, so it
    says which (only ids the listing has), and an older server that cannot say
    marks nothing rather than failing the listing. Ollama's is `/api/ps`."""
    from types import SimpleNamespace as NS

    from yurios.app.providers import catalog

    answers = {
        "http://lms/v1/models": {"data": [{"id": "a@q4"}, {"id": "a@q8"}, {"id": "b"}]},
        "http://lms/api/v1/models": {"models": [
            {"key": "a@q8", "loaded_instances": [{"id": "a@q8"}, {"id": "a@q8:2"}]},
            {"key": "b", "loaded_instances": []}]},
        "http://old/v1/models": {"data": [{"id": "a"}, {"id": "b"}]},
        "http://old/api/v0/models": {"data": [{"id": "b", "state": "loaded"},
                                              {"id": "a", "state": "not-loaded"}]},
        "http://ollama/api/tags": {"models": [{"name": "llama3:latest"}, {"name": "qwen:7b"}]},
        "http://ollama/api/ps": {"models": [{"name": "qwen:7b"}]},
    }

    async def server(url, headers=None):
        if url not in answers:
            raise httpx.ConnectError("no such route")
        return answers[url]

    monkeypatch.setattr(catalog, "_fetch_json", server)
    lms = asyncio.run(catalog.provider_models(
        NS(lmstudio_base_url="http://lms/v1", lmstudio_api_key=""), "lmstudio"))
    assert lms == {"models": ["a@q4", "a@q8", "b"], "loaded": ["a@q8"]}
    old = asyncio.run(catalog.provider_models(
        NS(lmstudio_base_url="http://old/v1", lmstudio_api_key=""), "lmstudio"))
    assert old["loaded"] == ["b"]
    answers.pop("http://old/api/v0/models")
    assert "loaded" not in asyncio.run(catalog.provider_models(
        NS(lmstudio_base_url="http://old/v1", lmstudio_api_key=""), "lmstudio"))
    ollama = asyncio.run(catalog.provider_models(
        NS(ollama_base_url="http://ollama", connection_api_key=""), "ollama"))
    assert ollama == {"models": ["llama3:latest", "qwen:7b"], "loaded": ["qwen:7b"]}


def test_saving_a_gguf_starts_its_download_and_the_board_can_watch_it(board, monkeypatch):
    """SPEC §2.4: the download begins at the save, not in the silence after the
    restart — and the picker row and the switchboard banner can see it go."""
    from yurios.app.providers import gguf

    started = []

    class Fetch:
        active = True
        discarded = False

        def __init__(self, model):
            self.model = model

        def snapshot(self):
            return {"model": self.model, "state": "downloading", "done_bytes": 1,
                    "total_bytes": 4, "detail": "downloading YuriCore-9B-Q8_0.gguf (25%)"}

    def ensure(model, cfg, *, warm=True, listener=None):
        started.append((model, warm))
        fetch = Fetch(model)
        monkeypatch.setattr(gguf, "fetch_for", lambda m, c: fetch if m == model else None)
        monkeypatch.setattr(gguf, "fetches", lambda: [fetch])
        return fetch

    monkeypatch.setattr(gguf, "ensure_downloaded", ensure)
    model = "gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0"
    saved = board.client.post("/api/settings", json={"CHAT_MODEL": model,
                                                     "UTILITY_MODEL": model}).json()

    assert started == [(model, False), (model, False)]     # downloaded, never loaded here
    assert [d["model"] for d in saved["downloads"]] == [model]
    status = board.client.get("/api/models/gguf/download", params={"model": model}).json()
    assert status["state"] == "downloading" and "25%" in status["detail"]
    banner = board.client.get("/api/models/gguf/downloads").json()["downloads"]
    assert [d["model"] for d in banner] == [model]


def test_a_gguf_nobody_is_fetching_says_whether_it_is_on_disk(board, monkeypatch):
    from yurios.app.providers import gguf

    monkeypatch.setattr(gguf, "_fetches", {})
    monkeypatch.setattr(gguf, "downloaded", lambda model, cfg: model.endswith(":Q4_K_M"))
    ask = lambda m: board.client.get("/api/models/gguf/download",          # noqa: E731
                                     params={"model": m}).json()["state"]
    assert ask("gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M") == "downloaded"
    assert ask("gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0") == "missing"
    assert board.client.get("/api/models/gguf/downloads").json() == {"downloads": []}


TOKEN = "owner-token-with-at-least-thirty-two-characters"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PHONE = ("192.0.2.4", 5000)
HERE = ("127.0.0.1", 5000)


@pytest.fixture
def house_from(tmp_path, monkeypatch):
    """One open house, and a way to call it from somewhere."""
    from yurios.desktop.routes import settings as panel

    env = tmp_path / ".env"
    env.write_text(f"TEMPERATURE=0.9\nOWNER_TOKEN={TOKEN}\n", encoding="utf-8")
    monkeypatch.setattr(panel, "ENV_PATH", env)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri", enabled=False))

    def client(peer, *, headers=AUTH, **knobs):
        app = create_host_app(Config(data_dir=tmp_path, host="0.0.0.0", owner_token=TOKEN,
                                     _env_file=None, **knobs), registry)
        return TestClient(app, client=peer, headers=headers)

    client.env = env
    return client


def _fields(client) -> dict:
    pages = client.get("/api/settings").json()["pages"]
    return {f["key"]: f for page in pages for s in page["sections"] for f in s["fields"]}


def test_open_data_folder_uses_only_this_installation(house_from, tmp_path, monkeypatch):
    root = tmp_path / "유리의 집"
    root.mkdir()
    monkeypatch.setenv("YURIOS_ROOT", str(root))
    calls = []
    monkeypatch.setattr(house_routes.launcher, "open_url", lambda path: calls.append(path) or True)
    here = house_from(HERE)
    assert here.get("/api/house").json()["folders"] == {
        "root": str(root.resolve()), "data": str(tmp_path)}
    url = "/api/house/open-data-folder"
    assert here.post(url).status_code == 415
    assert here.post(url, json={"path": "/other"}).status_code == 400
    assert here.post(url + "?path=/other", json={}).status_code == 400
    assert here.post(url, json={}).status_code == 200
    assert calls == [str(root.resolve())]
    monkeypatch.setattr(house_routes.launcher, "open_url", lambda path: False)
    assert here.post(url, json={}).status_code == 503


def test_remote_and_forwarded_owners_cannot_open_desktop_folders(house_from, monkeypatch):
    monkeypatch.setattr(house_routes.launcher, "open_url", lambda path: pytest.fail(path))
    for peer, headers in [(PHONE, AUTH), (HERE, {**AUTH, "Forwarded": "for=192.0.2.4"})]:
        client = house_from(peer, headers=headers, remote_host_commands=True)
        assert client.get("/api/house").json()["folders"] is None
        assert client.post("/api/house/open-data-folder", json={}).status_code == 403
    assert house_from(HERE, headers={}).post("/api/house/open-data-folder", json={}).status_code == 401


def test_a_host_command_setting_is_locked_on_another_device_and_says_so(house_from):
    """SPEC §11.3: seen before anything is typed, and again if it is sent anyway."""
    from yurios.envfile import HOST_COMMAND_KEYS

    phone = house_from(PHONE)
    fields = _fields(phone)
    assert {key for key, f in fields.items() if f.get("locked")} == HOST_COMMAND_KEYS
    assert not any(f.get("locked") for f in _fields(house_from(HERE)).values())

    before = house_from.env.read_text()
    for key in HOST_COMMAND_KEYS:
        refused = phone.post("/api/settings", json={"TEMPERATURE": 0.5, key: "true"})
        assert refused.status_code == 403
        said = refused.json()["detail"]
        assert key in said and "Nothing was saved" in said
        assert "http://localhost:8768/settings/" in said                 # change it there
        assert "yurios settings REMOTE_HOST_COMMANDS=true" in said       # or unlock it
        assert "less secure" in said and "delete your files" in said     # at this price
    assert house_from.env.read_text() == before
    assert phone.post("/api/settings", json={"TEMPERATURE": 0.5}).status_code == 200


def test_the_owner_can_unlock_host_commands_for_their_other_devices(house_from):
    here = house_from(HERE)
    assert here.post("/api/settings", json={"REMOTE_HOST_COMMANDS": True}).status_code == 200
    assert "REMOTE_HOST_COMMANDS=true" in house_from.env.read_text()

    phone = house_from(PHONE, remote_host_commands=True)
    assert not any(f.get("locked") for f in _fields(phone).values())
    assert phone.get("/api/house/mcp-servers").json()["locked"] is None
    assert phone.put("/api/house/mcp-servers",
                     json={"servers": {"x": {"command": "echo"}}}).status_code == 200
    # unlocked for the owner, and for nobody else
    stranger = house_from(PHONE, headers={}, remote_host_commands=True)
    assert stranger.put("/api/house/mcp-servers", json={"servers": {}}).status_code == 401


def test_a_locked_look_at_the_servers_hides_every_secret_in_them(house_from):
    entry = {"command": "npx", "args": [
        "-y", "@org/server-postgres", "postgres://me:hunter2@db/app", "redis://:hunter2@r",
        "https://x.example/mcp?key=hunter2", "--api-key", "hunter2", "--token=hunter2",
        "hunter2hunter2hunter2", "--verbose", "/srv/notes"],
        "env": {"DATABASE_URL": "hunter2", "API_KEY": "hunter2"}, "trusted": False}
    assert house_from(HERE).put("/api/house/mcp-servers",
                                json={"servers": {"db": entry}}).status_code == 200
    answer = house_from(PHONE).get("/api/house/mcp-servers")
    assert "hunter2" not in answer.text
    seen = answer.json()["servers"]["db"]
    assert seen["command"] == "npx" and seen["trusted"] is False
    assert set(seen["env"]) == {"DATABASE_URL", "API_KEY"}
    assert [a for a in seen["args"] if "<" not in a] == [
        "-y", "@org/server-postgres", "--api-key", "--verbose", "/srv/notes"]


def test_mcp_servers_require_direct_local_access_and_mask_env_secrets(tmp_path, monkeypatch):
    """Remote owner tokens cannot write or test MCP server commands (HIGH-03)."""
    from yurios.desktop.routes import settings as panel

    env = tmp_path / ".env"
    token = "owner-token-with-at-least-thirty-two-characters"
    env.write_text(f"CHAT_MODEL=old\nOWNER_TOKEN={token}\n", encoding="utf-8")
    monkeypatch.setattr(panel, "ENV_PATH", env)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri", enabled=False))
    app = create_host_app(
        Config(data_dir=tmp_path, host="0.0.0.0", owner_token=token, _env_file=None),
        registry,
    )
    auth = {"Authorization": f"Bearer {token}"}

    # Remote authenticated client is refused on all MCP server routes.
    with TestClient(app, client=("192.0.2.4", 5000)) as remote:
        assert remote.get("/api/house/mcp-servers", headers=auth).json()["locked"]
        assert remote.put(
            "/api/house/mcp-servers",
            headers=auth,
            json={"servers": {"x": {"command": "echo"}}},
        ).status_code == 403
        assert remote.post(
            "/api/house/mcp-servers/test",
            headers=auth,
            json={"name": "x", "server": {"command": "echo"}},
        ).status_code == 403

    # Direct local authenticated client succeeds; secrets are masked on read and preserved on save.
    with TestClient(app, client=("127.0.0.1", 5000)) as local:
        saved = local.put(
            "/api/house/mcp-servers",
            headers=auth,
            json={"servers": {
                "svc": {"command": "uvx", "args": ["tool"],
                        "env": {"API_KEY": "sk-secret-123", "MODE": "fast"}},
            }},
        )
        assert saved.status_code == 200
        assert saved.json()["servers"]["svc"]["env"]["API_KEY"] == house_routes._MASKED_ENV
        assert saved.json()["servers"]["svc"]["env"]["MODE"] == "fast"

        fetched = local.get("/api/house/mcp-servers", headers=auth)
        assert fetched.status_code == 200
        assert fetched.headers["cache-control"] == "no-store"
        assert fetched.json()["servers"]["svc"]["env"]["API_KEY"] == house_routes._MASKED_ENV

        # Saving again with the masked placeholder preserves the real secret on disk.
        updated = local.put(
            "/api/house/mcp-servers",
            headers=auth,
            json={"servers": {
                "svc": {"command": "uvx", "args": ["tool-v2"],
                        "env": {"API_KEY": house_routes._MASKED_ENV, "MODE": "slow"}},
            }},
        )
        assert updated.status_code == 200
        on_disk = json.loads((tmp_path / "mcp-servers.json").read_text(encoding="utf-8"))
        assert on_disk["mcpServers"]["svc"]["env"]["API_KEY"] == "sk-secret-123"
        assert on_disk["mcpServers"]["svc"]["env"]["MODE"] == "slow"


def test_house_file_routes_refuse_env_traversal_symlinks_and_raw_error_text(board):
    """MCP_SERVERS and SELFIE_TEMPLATES_EXTRA cannot read/overwrite .env or escape root (HIGH-04)."""
    board.env.write_text("OPENROUTER_API_KEY=sk-top-secret\nSELFIE_TEMPLATES_EXTRA=.env\n",
                         encoding="utf-8")
    assert board.client.get("/api/house/selfie-overlay").status_code == 400
    assert board.client.put("/api/house/selfie-overlay",
                            json={"text": "scenes:\n  a: b\n"}).status_code == 400

    board.env.write_text("OPENROUTER_API_KEY=sk-top-secret\nMCP_SERVERS=.env\n",
                         encoding="utf-8")
    assert board.client.get("/api/house/mcp-servers").status_code == 400

    # Symlink inside install root pointing outside is refused too.
    outside = board.root.parent / "outside-secret.json"
    outside.write_text("secret", encoding="utf-8")
    link = board.root / "linked.json"
    link.symlink_to(outside)
    board.env.write_text("MCP_SERVERS=./linked.json\n", encoding="utf-8")
    assert board.client.get("/api/house/mcp-servers").status_code == 400

    # Corrupt JSON inside the jailed file reports error without dumping raw file text.
    bad_json = board.root / "mcp-servers.json"
    bad_json.write_text("NOT_JSON_SECRET_CONTENT", encoding="utf-8")
    board.env.write_text("MCP_SERVERS=./mcp-servers.json\n", encoding="utf-8")
    resp = board.client.get("/api/house/mcp-servers")
    assert resp.status_code == 200
    body = resp.json()
    assert body["error"]
    assert "text" not in body
    assert "NOT_JSON_SECRET_CONTENT" not in json.dumps(body)


# --- YuriCore in one click (SPEC §11.3.4) ------------------------------------------

def _yuricore_fetches(monkeypatch):
    """`ensure_downloaded` recorded, never run: one fake fetch per model."""
    from yurios.app.providers import gguf

    started: list[str] = []

    class Fetch:
        def __init__(self, model):
            self.model = model

        def snapshot(self):
            return {"model": self.model, "state": "downloading", "detail": "downloading"}

    monkeypatch.setattr(gguf, "ensure_downloaded",
                        lambda model, cfg, *, warm=True, listener=None:
                        started.append(model) or Fetch(model))
    return started


def test_the_yuricore_card_offers_the_quant_this_gpu_holds(board, monkeypatch):
    from yurios.app.providers import gguf, gguf_fit

    card = gguf_fit.GPU("RTX 4060", 8188 << 20, 7000 << 20)
    monkeypatch.setattr(gguf_fit, "gpu", lambda: card)
    monkeypatch.setattr(gguf, "downloaded", lambda model, cfg: model.endswith(":Q8_0"))

    offer = board.client.get("/api/models/yuricore").json()

    assert offer["gpu"] == {"name": "RTX 4060", "total_gb": 8.0}
    assert [(c["quant"], c["recommended"], c["downloaded"]) for c in offer["choices"]] == [
        ("Q4_K_M", True, False), ("Q8_0", False, True)]
    assert offer["choices"][0]["hardware"] == "Fits in the memory of your RTX 4060 (8 GB) graphics card."
    assert offer["chat_model"] == "old"            # what the .env holds, not the boot
    assert all(c["download"] is None for c in offer["choices"])


def test_the_yuricore_card_says_when_the_graphics_card_is_still_being_tried(board, monkeypatch):
    from yurios.app.providers import gguf_fit, llama_build

    card = gguf_fit.GPU("RTX 4090", 24 << 30, 23 << 30)
    monkeypatch.setattr(gguf_fit, "gpu", lambda: card)
    said = {"now": llama_build.CHECKING}
    monkeypatch.setattr(llama_build, "trouble", lambda card: said["now"])

    offer = board.client.get("/api/models/yuricore").json()
    assert offer["checking"] is True and offer["choices"][0]["quant"] == "Q4_K_M"
    said["now"] = ""
    offer = board.client.get("/api/models/yuricore").json()
    assert offer["checking"] is False and offer["choices"][0]["quant"] == "Q8_0"


def test_the_yuricore_card_shows_a_download_under_way_and_a_restart_still_to_come(
        board, monkeypatch):
    from yurios.app.providers import gguf

    q4 = "gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M"
    fetch = gguf.Fetch(q4, "Yuri-OS/YuriCore-9B-GGUF", "Q4_K_M")
    monkeypatch.setattr(gguf, "fetches", lambda: [fetch])
    monkeypatch.setattr(gguf, "downloaded", lambda model, cfg: False)
    _yuricore_fetches(monkeypatch)
    board.client.post("/api/models/yuricore", json={"quant": "Q4_K_M"})

    offer = board.client.get("/api/models/yuricore").json()

    assert offer["restart_pending"] is True
    going = {c["quant"]: c["download"] and c["download"]["state"] for c in offer["choices"]}
    assert going == {"Q4_K_M": "starting", "Q8_0": None}


def test_one_click_puts_both_models_on_yuricore_and_starts_the_download(board, monkeypatch):
    started = _yuricore_fetches(monkeypatch)
    model = "gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0"

    saved = board.client.post("/api/models/yuricore", json={"quant": "Q8_0"}).json()

    env = board.env.read_text(encoding="utf-8")
    for line in (f"CHAT_MODEL={model}", f"UTILITY_MODEL={model}", "GGUF_CONTEXT_LENGTH=32768",
                 "GGUF_N_GPU_LAYERS=auto", "GGUF_FLASH_ATTN=true"):
        assert line in env.splitlines()
    assert saved["ok"] and saved["restart_required"] and saved["model"] == model
    assert started == [model, model]               # asked for both roles, fetched once
    assert [d["model"] for d in saved["downloads"]] == [model]
    # and the card now reads it as the model in use
    assert board.client.get("/api/models/yuricore").json()["chat_model"] == model


def test_a_second_click_writes_nothing_and_still_reports_the_download(board, monkeypatch):
    """A download that failed, or a page reopened mid-way: the same click must
    start it again even though the .env already says YuriCore."""
    started = _yuricore_fetches(monkeypatch)
    board.client.post("/api/models/yuricore", json={"quant": "Q4_K_M"})
    before = board.env.read_text(encoding="utf-8")

    again = board.client.post("/api/models/yuricore", json={"quant": "Q4_K_M"}).json()

    assert again["written"] == [] and not again["restart_required"]
    assert board.env.read_text(encoding="utf-8") == before
    assert len(started) == 4 and [d["model"] for d in again["downloads"]] == [
        "gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M"]


@pytest.mark.parametrize("body", [{"quant": "Q2_K"}, {"quant": ""}, {}])
def test_a_quant_yuricore_was_not_published_in_is_refused_untouched(board, monkeypatch, body):
    started = _yuricore_fetches(monkeypatch)

    answer = board.client.post("/api/models/yuricore", json=body)

    assert answer.status_code == 400 and "Q8_0, Q4_K_M" in answer.json()["detail"]
    assert board.env.read_text(encoding="utf-8") == "CHAT_MODEL=old\n" and not started


def test_the_settings_form_shows_auto_offload_as_text_not_a_number(board):
    """`auto` must survive the form: a number input would show it blank and
    save a blank back over it."""
    board.client.post("/api/settings", json={"GGUF_N_GPU_LAYERS": "auto"})
    fields = {f["key"]: f for g in board.client.get("/api/settings").json()["groups"]
              for f in g["fields"]}
    assert fields["GGUF_N_GPU_LAYERS"]["type"] == "text"
    assert "GGUF_N_GPU_LAYERS=auto" in board.env.read_text(encoding="utf-8")


# --- your name, live (SPEC §11) ----------------------------------------------------

def test_your_name_reaches_every_running_character_without_a_restart(tmp_path, monkeypatch):
    """The first-run ask used to end in "restart YuriOS for her to use it". Every
    reader takes the name at call time or can be handed it, so a save moves the
    house and each running character at once, and nothing waits for a restart."""
    from yurios.desktop.routes import settings as panel

    env = tmp_path / ".env"
    monkeypatch.setattr(panel, "ENV_PATH", env)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    registry.add(record(tmp_path, "mia"))
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)
    with TestClient(app) as client:
        for cid in ("yuri", "mia"):
            assert client.get(f"/api/characters/{cid}/health").status_code == 200
        host = app.state.host
        assert {host.runtime(cid).cfg.user_name for cid in ("yuri", "mia")} == {"you"}

        saved = client.post("/api/settings", json={"USER_NAME": "Alex"})
        assert saved.status_code == 200
        assert saved.json()["applied"] == ["USER_NAME"]
        assert saved.json()["restart_required"] is False
        assert host.base.user_name == "Alex"
        assert {host.runtime(cid).cfg.user_name for cid in ("yuri", "mia")} == {"Alex"}
        # …and the page does not mark it as waiting for one either
        fields = {f["key"]: f for g in client.get("/api/settings").json()["groups"]
                  for f in g["fields"]}
        assert fields["USER_NAME"]["value"] == "Alex"
        assert not fields["USER_NAME"].get("pending")

        # A save that also moves a boot-time knob still asks for the restart —
        # for that knob — and still renames you now.
        both = client.post("/api/settings", json={"USER_NAME": "Sam", "TEMPERATURE": 0.7})
        assert both.json()["applied"] == ["USER_NAME"]
        assert both.json()["restart_required"] is True
        assert host.runtime("mia").cfg.user_name == "Sam"
    assert "USER_NAME=Sam" in env.read_text()


async def test_a_character_built_while_you_typed_your_name_takes_it(tmp_path, monkeypatch):
    """The first-run ask is answered while she boots. A name saved during her
    build reaches every runtime already in `apps` — which she is not, yet — so
    she takes it as she lands rather than carrying "you" until a restart."""
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri", autostart=False))
    host = CharacterHost(Config(data_dir=tmp_path, _env_file=None), registry)
    real = host.effective_config

    def built_then_renamed(record_):
        cfg = real(record_)
        host.set_user_name("Alex")          # saved mid-build: nobody in `apps` to tell
        return cfg

    monkeypatch.setattr(host, "effective_config", built_then_renamed)
    await host.start("yuri")
    try:
        assert host.runtime("yuri").cfg.user_name == "Alex"
    finally:
        await host.stop("yuri")


def test_her_room_renames_you_for_the_whole_house(tmp_path, monkeypatch):
    """The gear in her room edits the house's USER_NAME, so it goes through the
    host's hook to every character — not only to the runtime it was saved in."""
    from fastapi import FastAPI

    from yurios.desktop.routes import settings as panel

    monkeypatch.setattr(panel, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(panel, "_require_local", lambda request: None)
    house = Config(data_dir=tmp_path, _env_file=None)
    told: list[str] = []
    hers: list[str] = []
    app = FastAPI()
    app.include_router(panel.router)
    app.state.rt = SimpleNamespace(cfg=house.model_copy(), set_user_name=hers.append)
    app.state.house_config = house
    app.state.set_user_name = told.append
    with TestClient(app) as client:
        saved = client.post("/api/settings", json={"USER_NAME": "Alex"}).json()
    assert saved["restart_required"] is False
    assert (told, hers) == (["Alex"], [])


def test_a_runtime_that_cannot_be_told_still_asks_for_the_restart(tmp_path, monkeypatch):
    """The desktop build's runtime has no `set_user_name`: the file is written
    and the answer says, truthfully, that a restart applies it."""
    from fastapi import FastAPI

    from yurios.desktop.routes import settings as panel

    monkeypatch.setattr(panel, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(panel, "_require_local", lambda request: None)
    app = FastAPI()
    app.include_router(panel.router)
    app.state.rt = SimpleNamespace(cfg=Config(data_dir=tmp_path, _env_file=None))
    with TestClient(app) as client:
        saved = client.post("/api/settings", json={"USER_NAME": "Alex"}).json()
    assert (saved["applied"], saved["restart_required"]) == ([], True)


async def test_her_next_prompt_and_journal_line_use_your_new_name(cfg, seeded_vault):
    """A real runtime, renamed live: the four copies taken at build time move —
    the SOUL's `{{user}}`, the memory store's labels and names, the mind's world
    model — and the very next turn is prompted and journalled with the name."""
    from yurios.world.main import create_app

    from tests.conftest import CannedChat, FakeEmbedder, FakeUtility

    chat = CannedChat("[tender] Hi.")
    app_cfg = cfg.model_copy(update={"tools_backend": "off", "vault_dir": seeded_vault,
                                     "embed_dim": FakeEmbedder.dim})
    rt = create_app(app_cfg, chat_model=chat, utility_model=FakeUtility(),
                    embedder=FakeEmbedder()).state.rt
    rt.mind = rt._build_mind()
    assert rt.cfg.user_name == "you"

    rt.set_user_name("Alex")
    state = rt.brain.state
    assert state.soul_loader.user_name == "Alex"
    assert state.store.user_name == "Alex"
    assert state.store.names == (state.store.char_name, "Alex")
    assert state.store.quarantine.names == state.store.names
    assert rt.mind.world.user_name == "Alex"

    await rt.turns.run("Hello there.", channel="web")
    system = chat.calls[-1][0]["content"]
    assert "Alex's local time" in system
    journal = "".join(p.read_text(encoding="utf-8")
                      for p in (seeded_vault / "memory" / "episodic").glob("*.md"))
    assert "Alex" in journal


# --- the Program panel: updates (SPEC §45.8) ----------------------------------------

def test_the_program_panel_reads_the_version_and_a_checkout_cannot_update(board, monkeypatch):
    monkeypatch.setenv("YURIOS_ROOT", str(board.root))
    info = board.client.get("/api/house/update").json()
    assert info["packaged"] is False and info["can_update"] is False
    assert info["previous"] is None and info["state"] is None and info["busy"] is False
    refused = board.client.post("/api/house/update/check")
    assert refused.status_code == 409 and "git pull" in refused.json()["detail"]


def test_a_check_says_what_is_offered_and_installs_nothing(board, monkeypatch):
    from yurios import update
    monkeypatch.setenv("YURIOS_ROOT", str(board.root))
    monkeypatch.setattr("yurios.world.host.updates.paths.packaged", lambda: True)
    release = update.Release("0.3.0", "2027-01-10", "- better", 1, {
        "linux-x86_64-appimage": update.Artifact("linux-x86_64-appimage", "Y.AppImage",
                                                 "https://e.org/Y", 10, "0" * 64)})
    monkeypatch.setattr(update, "fetch", lambda: release)
    monkeypatch.setattr(update, "target", lambda: "linux-x86_64-appimage")
    monkeypatch.setattr(update.paths, "program_version", lambda: "0.2.0")
    offer = board.client.post("/api/house/update/check").json()
    assert offer["verdict"] == "newer" and offer["release"]["notes"] == "- better"
    assert not (board.root / ".yurios" / "updates").exists()

    def offline():
        raise update.UpdateError("No release has been published yet.")
    monkeypatch.setattr(update, "fetch", offline)
    failed = board.client.post("/api/house/update/check")
    assert failed.status_code == 502 and "No release" in failed.json()["detail"]


def test_installing_hands_off_to_a_process_of_its_own(board, monkeypatch, tmp_path):
    from yurios.world.host import updates
    monkeypatch.setenv("YURIOS_ROOT", str(board.root))
    image = tmp_path / "YuriOS-0.2.0-x86_64.AppImage"
    monkeypatch.setattr(updates.update, "running_program", lambda: image)
    started = []
    monkeypatch.setattr(updates.subprocess, "Popen",
                        lambda argv, **kw: started.append((argv, kw["start_new_session"])))
    assert board.client.post("/api/house/update/install").json() == {"started": True}
    assert started == [([str(image), "update", "install", "--yes"], True)]
    assert board.client.post("/api/house/update/rollback",
                             json={"restore_data": True}).status_code == 200
    assert started[-1][0][-3:] == ["rollback", "--yes", "--restore-data"]


def test_a_second_install_while_one_runs_is_refused(board, monkeypatch):
    import os

    from yurios import update
    monkeypatch.setenv("YURIOS_ROOT", str(board.root))
    update.write_state(board.root, {"phase": "downloading", "pid": os.getpid()})
    assert board.client.get("/api/house/update").json()["busy"] is True
    assert board.client.post("/api/house/update/install").status_code == 409


def test_update_routes_are_for_the_owner(board, monkeypatch):
    monkeypatch.setattr("yurios.world.host.updates.owner_or_loopback", lambda request: False)
    assert board.client.get("/api/house/update").status_code == 403
    assert board.client.post("/api/house/update/install").status_code == 403


def test_local_storage_counts_selected_files_once_without_following_links(
        house_from, tmp_path, monkeypatch):
    root = tmp_path / "유리의 집"
    root.mkdir()
    cache = tmp_path / "Model cache"
    shots = tmp_path / "Custom folder"
    monkeypatch.setenv("YURIOS_ROOT", str(root))
    house_from.env.write_text(f'SELFIE_CHECKPOINT_DIR="{shots}"\n', encoding="utf-8")
    here = house_from(HERE, gguf_cache_dir=str(cache))

    def put(path, size):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path

    blob = put(cache / "models--test--one/blobs/file", 140)
    put(cache / "models--test--one/blobs/other.incomplete", 6)
    put(cache / "unrelated/private.txt", 900)
    put(shots / "a.safetensors.part", 4)
    put(shots / "unrelated.txt", 800)
    put(tmp_path / "characters/yuri/vault/state/conversation.jsonl", 11)
    put(tmp_path / "archives/mia-20261228-094000/vault/state/conversation.jsonl", 12)
    put(tmp_path / "characters/yuri/uploads/sent.png", 13)
    put(tmp_path / "characters/yuri/selfies/nested/shot.jpg", 14)
    put(tmp_path / "snapshots/yuri/b.zip", 9)
    put(root / ".yurios/updates/snapshots/upgrade.tar", 31)
    put(tmp_path / ".backups/export.zip", 3)
    (cache / "copy.gguf").hardlink_to(blob)
    (tmp_path / "characters/yuri/uploads/link").symlink_to(root, target_is_directory=True)
    (tmp_path / "characters/yuri/selfies/link.jpg").symlink_to(blob)
    response = here.get("/api/house/storage")
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "bytes": {"models": 150, "conversations": 23, "media": 27, "backups": 43},
        "partial": False}


def test_storage_reports_inaccessible_folders_without_creating_missing_ones(
        house_from, tmp_path, monkeypatch):
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    here = house_from(HERE)
    original = Path.lstat

    def denied(path):
        if path == tmp_path / "snapshots":
            raise PermissionError("private")
        return original(path)

    monkeypatch.setattr(Path, "lstat", denied)
    result = here.get("/api/house/storage").json()
    assert result["partial"] and sum(result["bytes"].values()) == 0
    assert not (tmp_path / "models").exists()


def test_storage_follows_the_folders_themselves_and_finds_the_voice_models(
        house_from, tmp_path, monkeypatch):
    """A models or data folder moved to another drive behind a link read as zero,
    and a packaged install's voice and memory models weren't looked at."""
    from yurios.world.host import storage

    root, drive = tmp_path / "house", tmp_path / "drive"
    hub = root / "models/huggingface/hub"
    for path, size in ((drive / "gguf/models--a--b/blobs/file", 50),
                       (hub / "models--BAAI--bge/blobs/file", 7),
                       (drive / "characters/yuri/selfies/a.png", 5)):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"x" * size)
    (root / "gguf").symlink_to(drive / "gguf", target_is_directory=True)
    (root / "data").symlink_to(drive, target_is_directory=True)
    monkeypatch.setenv("YURIOS_ROOT", str(root))
    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_CACHE", str(hub))
    assert storage.usage(root, root / "data", [root / "gguf", hub], root / "shots") == {
        "bytes": {"models": 57, "conversations": 0, "media": 5, "backups": 0}, "partial": False}
    here = house_from(HERE, gguf_cache_dir="gguf")
    assert here.get("/api/house/storage").json()["bytes"]["models"] == 57
    # outside the installation it is every program's cache, so not hers to count
    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_CACHE", str(drive / "gguf"))
    assert here.get("/api/house/storage").json()["bytes"]["models"] == 50


def test_quit_checks_the_current_boot_and_asks_the_locked_supervisor_once(
        house_from, tmp_path, monkeypatch):
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    monkeypatch.setenv(daemon.SUPERVISED_ENV, "1")
    calls = []
    monkeypatch.setattr(daemon, "request_stop", lambda root, **kw: calls.append((root, kw)))
    here = house_from(HERE)
    body = {"boot_id": here.get("/api/house").json()["boot_id"]}
    url = "/api/house/quit"
    assert here.post(url, json=body).status_code == 409
    here.app.state.restartable = True
    assert here.post(url).status_code == 415
    assert here.post(url, json={"boot_id": "old"}).status_code == 409
    assert here.post(url, json={**body, "pid": 2}).status_code == 409
    assert not calls
    assert here.post(url, json=body).json() == {"stopping": True}
    assert here.post(url, json=body).status_code == 409
    assert here.post("/api/house/restart").status_code == 409
    assert calls == [(tmp_path.resolve(), {"require_lock": True})]


def test_failed_quit_can_be_retried(house_from, monkeypatch):
    monkeypatch.setenv(daemon.SUPERVISED_ENV, "1")
    here = house_from(HERE)
    here.app.state.restartable = True
    body = {"boot_id": here.get("/api/house").json()["boot_id"]}

    def unavailable(*args, **kwargs):
        raise ProcessLookupError()

    monkeypatch.setattr(daemon, "request_stop", unavailable)
    assert here.post("/api/house/quit", json=body).status_code == 503
    monkeypatch.setattr(daemon, "request_stop", lambda *a, **kw: 123)
    assert here.post("/api/house/quit", json=body).status_code == 200


def test_only_direct_local_owners_can_measure_or_quit(house_from, monkeypatch):
    monkeypatch.setattr(daemon, "request_stop", lambda *a, **kw: pytest.fail("asked to quit"))
    for peer, headers, code in [(PHONE, AUTH, 403), (HERE, {**AUTH, "Forwarded": "for=x"}, 403),
                                (HERE, {}, 401)]:
        client = house_from(peer, headers=headers, remote_host_commands=True)
        assert client.get("/api/house/storage").status_code == code
        assert client.post("/api/house/quit", json={}).status_code == code


def test_library_is_direct_only_and_names_the_running_program(house_from, tmp_path, monkeypatch):
    from yurios import paths
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    app = tmp_path / "Applications/YuriOS.app"
    monkeypatch.setattr(paths, "packaged", lambda: True)
    monkeypatch.setattr(house_routes.macsetup, "app_bundle", lambda: app)
    here = house_from(HERE)
    info = here.get("/api/house").json()["installation"]
    assert info["kind"] == "Installed app" and info["program"] == str(app) and info["version"]
    for peer, headers in [(PHONE, AUTH), (HERE, {**AUTH, "Forwarded": "for=192.0.2.4"})]:
        client = house_from(peer, headers=headers, remote_host_commands=True)
        assert client.get("/api/house").json()["installation"] is None
        assert client.get("/api/house/models").status_code == 403
        for action in ("reuse", "remove"):
            assert client.post(f"/api/house/models/{action}", json={}).status_code == 403
        assert client.post("/api/models/yuricore", json={
            "quant": "Q4_K_M", "reuse_id": "private"}).status_code == 403
    assert house_from(HERE, headers={}).get("/api/house/models").status_code == 401


def test_library_protects_offline_characters_saved_choices_and_stale_pages(
        house_from, tmp_path, monkeypatch):
    from tests.test_gguf_library import MODEL, cached
    from yurios.app.providers import gguf
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    monkeypatch.setattr(gguf, "_fetches", {})
    path, snap = cached(tmp_path)
    client = house_from(HERE)
    url = "/api/house/models"
    response = client.get(url)
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    file, = data["files"]
    assert file["model"] == MODEL and file["bytes"] == path.stat().st_size
    assert not file["blocked"]
    body = {"boot_id": data["boot_id"], "id": file["id"]}
    remove = url + "/remove"
    assert client.post(remove, json={**body, "boot_id": "stale"}).status_code == 409
    assert client.post(remove, json={**body, "path": str(path)}).status_code == 409
    assert client.post(remove, json={**body, "id": str(path)}).status_code == 409
    assert client.post(remove + "?force=1", json=body).status_code == 400
    assert client.post(remove).status_code == 415

    current = client.app.state.host.registry.require("yuri")
    current.models.utility = "gguf/test/demo"
    assert "Yuri · utility" in client.get(url).json()["files"][0]["uses"]
    assert client.post(remove, json=body).status_code == 409
    current.models.utility = ""
    house_from.env.write_text(f"CHAT_MODEL={MODEL}\n")
    assert "After restart · chat" in client.get(url).json()["files"][0]["uses"]
    assert client.post(remove, json=body).status_code == 409
    assert path.is_file() and snap.is_file()
    house_from.env.write_text("CHAT_MODEL=NONE\n")
    path.touch()
    assert client.post(remove, json=body).status_code == 409
    body["id"] = client.get(url).json()["files"][0]["id"]
    assert client.post(remove, json=body).json()["removed"] == MODEL
    assert not path.exists() and not snap.exists()
    assert client.get(url).json()["files"] == []


def test_downloaded_models_opens_without_an_env_file(house_from, tmp_path, monkeypatch):
    """A source install can run on defaults and environment variables alone."""
    from tests.test_gguf_library import MODEL, cached
    from yurios.app.providers import gguf
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    monkeypatch.setattr(gguf, "_fetches", {})
    path, _ = cached(tmp_path)
    client = house_from(HERE)
    house_from.env.unlink(missing_ok=True)
    data = client.get("/api/house/models").json()
    assert data["files"][0]["model"] == MODEL
    body = {"boot_id": data["boot_id"], "id": data["files"][0]["id"]}
    assert client.post("/api/house/models/remove", json=body).json()["removed"] == MODEL
    assert not path.exists()


def test_reuse_without_switching_model_and_custom_folder_is_read_only(
        house_from, tmp_path, monkeypatch):
    from tests.test_gguf_library import MODEL, cached
    from yurios.app.providers import gguf, gguf_library
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    original, _ = cached(tmp_path / "other")
    monkeypatch.setattr(gguf_library, "_sources", lambda root: {original.parents[2]: "Git checkout"})
    url = "/api/house/models"
    client = house_from(HERE)
    before = house_from.env.read_bytes()
    info = client.get(url).json()
    found, = info["available"]
    body = {"id": found["id"], "boot_id": info["boot_id"], "model": MODEL}
    assert client.post(url + "/reuse", json=body).status_code == 200
    assert client.get(url).json()["files"][0]["shared"]
    assert gguf.resolve_model_file(MODEL, client.app.state.host.base).samefile(original)
    assert house_from.env.read_bytes() == before
    custom = house_from(HERE, gguf_cache_dir=str(tmp_path / "other/models"))
    info = custom.get(url).json()
    assert info["files"][0]["blocked"]
    assert custom.post(url + "/remove", json={
        "id": info["files"][0]["id"], "boot_id": info["boot_id"]}).status_code == 409
    assert original.is_file()


def test_preview_never_writes_until_saved_and_rejects_old_tabs(board, monkeypatch):
    monkeypatch.setenv("YURIOS_ROOT", str(board.root))
    support = house_routes.support
    report = support.Report({"log-tail.txt": "<sample>"}, "review")
    monkeypatch.setattr(support, "prepare_report", lambda root: report)
    path = "/api/house/support-bundle"
    preview = path + "/preview"
    response = board.client.post(preview)
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["files"] == report.parts
    token = {"preview_id": response.json()["preview_id"]}
    assert board.client.request("DELETE", preview, json=token).status_code == 200
    assert board.client.post(path, json=token).status_code == 409
    stale = board.client.post(preview).json()
    current = board.client.post(preview).json()
    assert board.client.post(path, json={"preview_id": stale["preview_id"]}).status_code == 409
    assert not (board.root / ".yurios/support").exists()
    token = {"preview_id": current["preview_id"]}
    made = board.client.post(path, json=token).json()
    with zipfile.ZipFile(io.BytesIO(board.client.get(made["url"]).content)) as archive:
        assert archive.read(archive.namelist()[0]) == b"<sample>"
    assert board.client.post(path, json=token).status_code == 409
