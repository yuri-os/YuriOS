from __future__ import annotations

import base64
import asyncio
import io
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from yurios.characters import (
    CharacterPaths, CharacterRecord, CharacterRegistry, ConnectionProfile,
    DisplayMetadata, LifecycleFlags,
)
from yurios.world.channels.manager import ChannelManager
from yurios.world.channels.telegram import TelegramChannel
from yurios.world import rewire
from yurios.world.config import Config
from yurios.world.host import (
    config_for_character, create_host_app, telegram_for_character,
)
from yurios.world.host.hosting import CharacterHost, config_for_listing
from yurios.world.main import create_app as create_character_app
from yurios.desktop.voice.backends.fakes import FakeBrain


class FakeRuntime:
    def __init__(self, cfg):
        self.cfg = cfg
        self.name = cfg.companion_name
        self.started = False
        self.mind = None
        self.context = SimpleNamespace(snapshot=lambda: {"used": 12, "limit": 100})

    async def retune(self, wanted):
        """The real diff, without the providers: this is what the runtime does
        to its live Config when her brain settings move (SPEC §31.4)."""
        applied = rewire.apply(None, self.cfg, rewire.differences(self.cfg, wanted))
        return {"applied": applied, "chat_model": self.cfg.chat_model,
                "utility_model": self.cfg.utility_model}

    async def start_async(self):
        self.started = True

    async def stop_async(self):
        self.started = False

    async def set_mind_enabled(self, enabled: bool):
        return None

    async def permissions_changed(self, *, mind: bool):
        self.mind_allowed = mind

    def set_hands_enabled(self, enabled: bool):
        self.hands_granted = enabled

    def set_user_name(self, name: str):
        self.cfg.user_name = name


def record(root: Path, character_id: str = "yuri", *, enabled=True, autostart=None):
    paths = CharacterPaths.under(root / "characters" / character_id)
    paths.root.mkdir(parents=True)
    paths.portrait.write_bytes(b"portrait")
    return CharacterRecord(
        id=character_id,
        display=DisplayMetadata(name=character_id.title(), description="resident"),
        paths=paths,
        lifecycle=LifecycleFlags(
            enabled=enabled,
            autostart=enabled if autostart is None else autostart,
            review_required=False,
        ),
    )


def fake_character_app(cfg, **kwargs):
    app = FastAPI()
    app.state.rt = FakeRuntime(cfg)

    @app.get("/api/health")
    async def health():
        return {"character": cfg.companion_name}

    return app


def test_host_lists_and_dispatches_isolated_characters(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    registry.add(record(tmp_path, "mika"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        listing = client.get("/api/characters").json()
        assert {item["id"] for item in listing["characters"]} == {"yuri", "mika"}
        for row in listing["characters"]:
            created = registry.require(row["id"]).created_at
            assert row["created_at"] == app.state.host.apps[row["id"]].state.character_created_at == created
        assert client.get("/api/characters/yuri/health").json() == {"character": "Yuri"}
        assert client.get("/api/characters/mika/health").json() == {"character": "Mika"}
        assert app.state.host.runtime("yuri") is not app.state.host.runtime("mika")


def test_host_preserves_dashboard_and_sanctuary_routes(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "dashboard").mkdir(parents=True)
    (dist / "assets").mkdir()
    (dist / "dashboard" / "index.html").write_text(
        '<script type="module" src="/assets/dashboard-test.js"></script>',
        encoding="utf-8",
    )
    (dist / "index.html").write_text("sanctuary", encoding="utf-8")
    (dist / "assets" / "dashboard-test.js").write_text(
        "export const ready = true;", encoding="utf-8")
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    monkeypatch.setattr("yurios.world.host.app.DIST_DIR", dist)
    monkeypatch.setattr("yurios.world.host.pages.DIST_DIR", dist)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        asset = client.get("/assets/dashboard-test.js")
        assert asset.status_code == 200
        assert "ready = true" in asset.text
        # Her sanctuary is her World (SPEC §40.7); the body page is the desktop window's.
        sanctuary = client.get("/characters/yuri/sanctuary/", follow_redirects=False)
        assert sanctuary.status_code == 307
        assert sanctuary.headers["location"].startswith("/worlds/")
        desktop = client.get("/characters/yuri/sanctuary/?desktop=1")
        assert desktop.status_code == 200 and desktop.text == "sanctuary"
        assert client.get("/characters/unknown/sanctuary/").status_code == 404
        assert client.get("/api/health").json() == {"character": "Yuri"}


def test_every_body_of_a_character_is_reachable_by_her_own_id(tmp_path, monkeypatch):
    """Three clients, one runtime (SPEC §6.6, §6.7): the 3D sanctuary, the Live2D
    body and the bodyless text room. Each is addressed per character, because the
    path is what shared/runtime.js reads to aim the API and socket calls — a page
    served off an unscoped URL talks to whoever the node calls primary."""
    dist = tmp_path / "dist"
    (dist / "text").mkdir(parents=True)
    (dist / "index.html").write_text("sanctuary", encoding="utf-8")
    (dist / "text" / "index.html").write_text("text room", encoding="utf-8")
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    monkeypatch.setattr("yurios.world.host.app.DIST_DIR", dist)
    monkeypatch.setattr("yurios.world.host.pages.DIST_DIR", dist)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        text = client.get("/characters/yuri/text/")
        assert text.status_code == 200
        assert text.text == "text room"
        assert text.headers["cache-control"] == "no-cache"
        # The world page frames it as the resident panel (SPEC §40.7): this origin only.
        assert "frame-ancestors 'self'" in text.headers["content-security-policy"]
        assert text.headers["x-frame-options"] == "SAMEORIGIN"
        assert client.get("/characters/yuri/text").status_code == 200
        assert client.get("/characters/unknown/text/").status_code == 404
        live2d = client.get("/characters/yuri/live2d", follow_redirects=False)
        assert live2d.status_code == 307
        assert live2d.headers["location"] == "/live2d/?character=yuri"


def test_the_boards_revalidate_their_own_entry_html(tmp_path, monkeypatch):
    """`/assets/*` carries a content hash, so a changed file is a changed URL.
    An entry `index.html` keeps its name across every rebuild, which is exactly
    when a browser's heuristic freshness serves yesterday's page — and these
    two sit under `StaticFiles` mounts, which send no `Cache-Control` at all.
    The tray opens `/dashboard/` and the switchboard links `/studio/`, so the
    directory URL is a route and everything beside it is still the mount."""
    dist = tmp_path / "dist"
    (dist / "dashboard").mkdir(parents=True)
    (dist / "studio").mkdir(parents=True)
    (dist / "settings").mkdir(parents=True)
    (dist / "dashboard" / "index.html").write_text("switchboard", encoding="utf-8")
    (dist / "settings" / "index.html").write_text("house settings", encoding="utf-8")
    (dist / "studio" / "index.html").write_text("studio", encoding="utf-8")
    (dist / "studio" / "optimize.js").write_text("// beside it", encoding="utf-8")
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    monkeypatch.setattr("yurios.world.host.app.DIST_DIR", dist)
    monkeypatch.setattr("yurios.world.host.pages.DIST_DIR", dist)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        for url, body in (("/", "switchboard"), ("/dashboard/", "switchboard"),
                          ("/studio/", "studio"), ("/settings/", "house settings"),
                          ("/settings", "house settings")):
            page = client.get(url)
            assert page.status_code == 200, url
            assert page.text == body
            assert page.headers["cache-control"] == "no-cache", url
        # …and the mount still owns the rest of the bundle
        assert client.get("/studio/optimize.js").status_code == 200


def test_socket_for_a_parked_character_is_refused_in_websocket(tmp_path, monkeypatch):
    """A card imported from elsewhere is registered but not running until it has
    been reviewed (SPEC §28) — and her text room still opens and still dials
    /ws/characters/<id>/voice. Answering that handshake with an HTTP 404 is not
    something a websocket server can put on the wire: uvicorn logs `ASGI callable
    returned without completing handshake` once per reconnect and the room dies
    silently. The refusal has to arrive as a closed socket carrying the reason."""
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    parked = record(tmp_path, "virelle", enabled=False, autostart=False)
    parked.lifecycle.review_required = True
    registry.add(parked)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        assert app.state.host.runtime("virelle") is None
        with client.websocket_connect("/ws/characters/virelle/voice") as ws:
            first = ws.receive_json()
            assert first["type"] == "error"
            assert "review" in first["message"]      # and what to do about it
            assert "studio" in first["message"]
            closed = ws.receive()
        assert closed["type"] == "websocket.close"
        assert closed["code"] == 4404          # "no runtime", so the client backs off
        assert "Virelle" in closed["reason"]
        # A close is a control frame: over 125 bytes (code included) it is not
        # truncated, it raises, and the socket ends with no close frame at all.
        # TestClient does not enforce that; a real server does.
        assert len(closed["reason"].encode("utf-8")) <= 123
        # the HTTP half of the same dispatcher still answers in HTTP
        denied = client.get("/api/characters/virelle/health")
        assert denied.status_code == 404
        assert "Virelle" in denied.json()["detail"]


def test_close_reason_always_fits_a_control_frame():
    """Whatever the host has to say, the close frame stays sendable."""
    from yurios.world.host import _close_reason

    short = "no active character"
    assert _close_reason(short) == short
    two_sentences = "Virelle is waiting on review. " + "Open her in the studio. " * 8
    assert _close_reason(two_sentences) == "Virelle is waiting on review."
    unbroken = "über " * 60                        # no sentence to fall back to
    assert len(_close_reason(unbroken).encode("utf-8")) <= 123
    assert _close_reason(unbroken).endswith("...")


def test_socket_with_no_active_character_is_refused_in_websocket(tmp_path, monkeypatch):
    """Same rule for the unscoped /ws/voice the single-character clients use: it
    falls through to the primary mount, which may have nobody behind it."""
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, enabled=False))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        assert app.state.host.primary_id is None
        with client.websocket_connect("/ws/voice") as ws:
            assert ws.receive_json() == {"type": "error", "message": "no active character"}
            assert ws.receive()["code"] == 4404
        assert client.get("/api/health").status_code == 503


def test_primary_prefers_running_autostart_character(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "mia", autostart=False))
    registry.add(record(tmp_path, "yuri", autostart=True))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        assert app.state.host.primary_id == "yuri"
        assert app.state.host.runtime("mia") is None
        assert client.get("/api/health").json() == {"character": "Yuri"}


def test_the_boards_own_settings_script_is_revalidated(tmp_path):
    """/shared/settings.js keeps its name across edits: cached blind, the house
    settings page went on drawing a provider list from before the last change."""
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, enabled=False))
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        response = client.get("/shared/settings.js")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache"


def test_portrait_is_revalidated_not_cached_blind(tmp_path):
    """Her face changes behind one stable URL, so the browser has to ask."""
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, enabled=False))
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        response = client.get("/api/characters/yuri/portrait")
        assert response.status_code == 200
        assert response.content == b"portrait"
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["etag"]           # 304 still saves the bytes


def test_character_selfies_are_registry_scoped(tmp_path):
    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path, enabled=False)
    item.paths.selfies.mkdir(parents=True)
    (item.paths.selfies / "photo.png").write_bytes(b"png")
    registry.add(item)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        response = client.get("/api/characters/yuri/selfies/photo.png")
        assert response.status_code == 200
        assert response.content == b"png"
        assert client.get("/api/characters/yuri/selfies/../portrait.png").status_code == 404


def test_dashboard_import_stays_parked_and_does_not_request_autostart(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    imported = record(tmp_path, "mia", autostart=False)
    imported.lifecycle.enabled = False
    imported.lifecycle.review_required = True
    calls = []
    utility_calls = []

    class FakeImporter:
        def __init__(self, target):
            assert target is registry

        def import_card(self, payload, **kwargs):
            calls.append((payload, kwargs))
            registry.add(imported)
            return imported

    monkeypatch.setattr("yurios.world.host.studio.CharacterImporter", FakeImporter)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    monkeypatch.setattr("yurios.app.main.build_utility_model",
                        lambda cfg: utility_calls.append(cfg))
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        response = client.post(
            "/api/characters/import",
            files={"file": ("mia.png", b"card", "image/png")},
        )
        assert response.status_code == 200
        assert response.json()["character"]["review_required"] is True
        assert response.json()["character"]["runtime_state"] == "offline"
        assert app.state.host.runtime("mia") is None
    assert calls == [(b"card", {})]
    assert utility_calls == []


def test_approve_clears_review_and_starts_the_runtime(tmp_path, monkeypatch):
    """The one act that used to be a side effect of saving something else."""
    registry = CharacterRegistry(tmp_path)
    parked = record(tmp_path, "virelle", enabled=False, autostart=False)
    parked.lifecycle.review_required = True
    registry.add(parked)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        assert app.state.host.runtime("virelle") is None
        body = client.post("/api/characters/virelle/approve").json()
        assert body["started"] is True and body["error"] is None
        assert body["character"]["review_required"] is False
        assert body["character"]["runtime_state"] == "ready"
        assert app.state.host.runtime("virelle") is not None
        # and the dispatcher reaches her runtime instead of turning callers away
        assert client.get("/api/characters/virelle/health").status_code == 200

    saved = registry.require("virelle").lifecycle
    assert (saved.review_required, saved.enabled, saved.autostart) == (False, True, True)


def test_approving_chat_only_starts_her_with_her_hands_off(tmp_path, monkeypatch):
    """The narrower yes (SPEC §30.3): both hands switches default to on, so a
    plain approval hands a stranger's card this machine's tools."""
    registry = CharacterRegistry(tmp_path)
    for name in ("virelle", "mika"):
        parked = record(tmp_path, name, enabled=False, autostart=False)
        parked.lifecycle.review_required = True
        registry.add(parked)
    granted = {}

    def app_for(cfg, **kwargs):
        app = fake_character_app(cfg, **kwargs)
        start = app.state.rt.start_async

        async def start_async():
            granted[app.state.rt.name] = app.state.rt.hands_granted    # before her first tick
            await start()

        app.state.rt.start_async = start_async
        return app

    monkeypatch.setattr("yurios.world.host.hosting.create_app", app_for)
    app = create_host_app(Config(data_dir=tmp_path), registry)
    with TestClient(app) as client:
        assert client.post("/api/characters/virelle/approve",
                           json={"hands": "no"}).status_code == 422
        assert registry.require("virelle").lifecycle.review_required     # refused whole
        body = client.post("/api/characters/virelle/approve", json={"hands": False}).json()
        assert body["started"] is True
        assert body["character"]["loops"]["hands"] is False
        client.post("/api/characters/mika/approve")

    assert registry.require("virelle").loops.hands is False
    assert registry.require("mika").loops.hands is True
    assert granted == {"Virelle": False, "Mika": True}


def test_approve_reports_a_failed_start_without_reverting_the_approval(tmp_path, monkeypatch):
    """Approved and running are two facts. A runtime that will not come up is
    hers to report — re-parking her behind review would only hide it."""
    registry = CharacterRegistry(tmp_path)
    parked = record(tmp_path, "virelle", enabled=False, autostart=False)
    parked.lifecycle.review_required = True
    registry.add(parked)

    def broken_app(cfg, **kwargs):
        raise RuntimeError("no connection profile named 'default'")

    monkeypatch.setattr("yurios.world.host.hosting.create_app", broken_app)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        body = client.post("/api/characters/virelle/approve").json()
        assert body["started"] is False
        assert "connection profile" in body["error"]
        assert body["character"]["review_required"] is False
        assert body["character"]["runtime_state"] == "failed"
    assert registry.require("virelle").lifecycle.enabled is True


def test_character_settings_are_registry_scoped(tmp_path):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, enabled=False))
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        response = client.patch(
            "/api/characters/yuri/profile",
            json={"name": "Yuri Updated", "description": "new", "model": "test/model"},
        )
        # Enabling a reviewed record starts it, so this deliberately remains disabled.
        assert response.status_code == 200
        saved = registry.require("yuri")
        assert saved.display.name == "Yuri Updated"
        assert saved.display.description == "new"
        assert saved.models.chat == "test/model"


def test_a_tile_says_when_she_last_spoke(tmp_path):
    """`updated_at` is documented in web/dashboard/API.md and the drawer reads
    it; the summary never sent it, so every drawer said "no recent activity"."""
    registry = CharacterRegistry(tmp_path)
    her = record(tmp_path, enabled=False)
    registry.add(her)
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)

    with TestClient(app) as client:
        assert client.get("/api/characters").json()["characters"][0]["updated_at"] is None
        transcript = her.paths.vault / "state" / "conversation.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text('{"role": "user", "text": "hi"}\n', encoding="utf-8")
        stamp = client.get("/api/characters").json()["characters"][0]["updated_at"]
        assert stamp.endswith("+00:00") and stamp[:4].isdigit()


def test_archive_removes_registry_but_preserves_tree(tmp_path):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, enabled=False))
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        response = client.post("/api/characters/yuri/archive")
        assert response.status_code == 200
        assert response.json()["archive"]
    assert registry.get("yuri") is None
    folders = list((tmp_path / "archives").iterdir())
    assert len(folders) == 1
    assert (folders[0] / "archive.json").is_file()


def test_unarchive_restores_the_row_and_the_tree(tmp_path):
    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path, enabled=False)
    (item.paths.root / "kept.txt").write_text("still here", encoding="utf-8")
    registry.add(item)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        archived = client.post("/api/characters/yuri/archive").json()
        name = archived["archive"]
        assert client.get("/api/archives").json()["archives"][0]["name"] == name
        restored = client.post(f"/api/archives/{name}/restore", json={})
        assert restored.status_code == 200
        assert restored.json()["character"]["id"] == "yuri"
    assert registry.get("yuri") is not None
    assert (tmp_path / "characters" / "yuri" / "kept.txt").read_text(
        encoding="utf-8") == "still here"


def test_unarchive_refuses_a_bad_id_before_moving_anything(tmp_path):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, enabled=False))
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        name = client.post("/api/characters/yuri/archive").json()["archive"]
        for bad in ("../../escape", "a/b", "Yuri"):
            response = client.post(f"/api/archives/{name}/restore", json={"id": bad})
            assert response.status_code == 400, bad
    assert (tmp_path / "archives" / name).is_dir()
    assert not (tmp_path.parent / "escape").exists()
    assert not (tmp_path / "characters" / "a").exists()
    assert registry.get("yuri") is None


def test_clone_copies_the_tree_under_a_new_id(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path, enabled=False)
    (item.paths.root / "kept.txt").write_text("memory", encoding="utf-8")
    registry.add(item)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        response = client.post("/api/characters/yuri/clone", json={"name": "Yuri"})
        assert response.status_code == 201
        body = response.json()
        assert body["character"]["id"] == "yuri_v2"
        assert body["character"]["name"] == "Yuri"
    assert registry.get("yuri") is not None
    assert registry.get("yuri_v2") is not None
    assert (tmp_path / "characters" / "yuri_v2" / "kept.txt").read_text(
        encoding="utf-8") == "memory"
    assert (tmp_path / "characters" / "yuri" / "kept.txt").is_file()


def test_start_refuses_a_character_under_review(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    parked = record(tmp_path, enabled=False)
    parked.lifecycle.review_required = True
    registry.add(parked)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        denied = client.post("/api/characters/yuri/start")
        assert denied.status_code == 409
        assert "review" in denied.json()["detail"]


def test_journal_rejects_noncanonical_days_and_ignores_bad_stems(tmp_path):
    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path, enabled=False)
    episodic = item.paths.vault / "memory" / "episodic"
    episodic.mkdir(parents=True)
    (episodic / "2026-08-12.md").write_text("### 10:00  hello\n")
    (episodic / "2026-02-30.md").write_text("### 10:00  impossible\n")
    (episodic / "notes.md").write_text("### 10:00  malformed\n")
    registry.add(item)

    with TestClient(create_host_app(Config(data_dir=tmp_path), registry)) as client:
        listing = client.get("/api/characters/yuri/journal").json()
        assert [row["day"] for row in listing["days"]] == ["2026-08-12"]
        for day in ("../card", "2026-2-03", "2026-02-30"):
            assert client.get("/api/characters/yuri/journal",
                              params={"day": day}).status_code == 400


def test_portrait_route_accepts_jpeg_but_stores_sanitized_png(tmp_path):
    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path, enabled=False)
    registry.add(item)
    source = io.BytesIO()
    Image.new("RGB", (11, 13), (30, 50, 70)).save(source, "JPEG")

    with TestClient(create_host_app(Config(data_dir=tmp_path), registry)) as client:
        response = client.post("/api/characters/yuri/portrait", json={
            "image": base64.b64encode(source.getvalue()).decode("ascii")})
        assert response.status_code == 200

    assert item.paths.portrait.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_purge_uses_single_use_json_challenge_and_removes_via_tombstone(tmp_path):
    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path, enabled=False)
    registry.add(item)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        assert client.delete("/api/characters/yuri/purge?confirm=yuri").status_code == 415
        prepared = client.post("/api/characters/yuri/purge/prepare")
        challenge = prepared.json()["challenge"]
        assert len(challenge) >= 32
        assert prepared.headers["cache-control"] == "no-store"
        response = client.request("DELETE", "/api/characters/yuri/purge",
                                  json={"challenge": challenge})
        assert response.status_code == 200
        assert response.json() == {
            "purged": True, "id": "yuri", "cleanup_pending": False}
        assert challenge not in str(response.request.url)

    assert registry.get("yuri") is None
    assert not item.paths.root.exists()
    assert list((tmp_path / ".purging").iterdir()) == []


def test_purge_challenge_is_character_bound_and_consumed_on_use(tmp_path):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri", enabled=False))
    registry.add(record(tmp_path, "mika", enabled=False))

    with TestClient(create_host_app(Config(data_dir=tmp_path), registry)) as client:
        challenge = client.post(
            "/api/characters/yuri/purge/prepare").json()["challenge"]
        wrong = client.request("DELETE", "/api/characters/mika/purge",
                               json={"challenge": challenge})
        reused = client.request("DELETE", "/api/characters/yuri/purge",
                                json={"challenge": challenge})
    assert wrong.status_code == 400 and reused.status_code == 400
    assert registry.get("yuri") is not None and registry.get("mika") is not None


def test_purge_rolls_back_data_and_running_state_if_registry_commit_fails(
        tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path)
    registry.add(item)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path), registry)

    with TestClient(app) as client:
        challenge = client.post(
            "/api/characters/yuri/purge/prepare").json()["challenge"]
        monkeypatch.setattr(registry, "remove",
                            lambda _id: (_ for _ in ()).throw(OSError("disk full")))
        response = client.request("DELETE", "/api/characters/yuri/purge",
                                  json={"challenge": challenge})
        assert response.status_code == 500
        assert item.paths.root.is_dir()
        assert registry.get("yuri") is item
        assert app.state.host.runtime("yuri") is not None


def test_archive_rolls_back_rename_when_registry_commit_fails(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path, enabled=False)
    registry.add(item)
    monkeypatch.setattr(registry, "remove",
                        lambda _id: (_ for _ in ()).throw(OSError("disk full")))

    with TestClient(create_host_app(Config(data_dir=tmp_path), registry)) as client:
        response = client.post("/api/characters/yuri/archive")
        assert response.status_code == 500

    assert item.paths.root.is_dir()
    assert registry.get("yuri") is item
    assert list((tmp_path / "archives").iterdir()) == []


def test_failed_purge_cleanup_leaves_unregistered_tombstone(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path, enabled=False)
    registry.add(item)
    monkeypatch.setattr("yurios.world.host.switchboard.shutil.rmtree",
                        lambda _path: (_ for _ in ()).throw(OSError("busy")))

    with TestClient(create_host_app(Config(data_dir=tmp_path), registry)) as client:
        challenge = client.post(
            "/api/characters/yuri/purge/prepare").json()["challenge"]
        response = client.request("DELETE", "/api/characters/yuri/purge",
                                  json={"challenge": challenge})
        assert response.status_code == 200
        assert response.json()["cleanup_pending"] is True

    assert registry.get("yuri") is None
    assert not item.paths.root.exists()
    assert len(list((tmp_path / ".purging").iterdir())) == 1


def test_optimizer_rejects_unbounded_instructions_before_building_a_model(tmp_path):
    app = create_host_app(Config(data_dir=tmp_path), CharacterRegistry(tmp_path))
    with TestClient(app) as client:
        response = client.post("/api/studio/optimize", json={
            "draft": {}, "instructions": "x" * 16_385})
    assert response.status_code == 422
    assert "instructions" in response.json()["detail"]


# ---- one bot, one character (SPEC §10.5) ------------------------------------

def shared_bot(tmp_path, **kw) -> Config:
    # _env_file=None: the developer's own .env must never decide a test (§13).
    # These are Telegram's tests: the doorbell, on by default (§18.4.4), would
    # be one more channel in every list they count.
    kw.setdefault("notify_enabled", False)
    return Config(_env_file=None, data_dir=tmp_path, telegram_bot_token="shared",
                  telegram_chat_id="1", **kw)


def test_each_character_reads_her_own_telegram_credentials(tmp_path):
    """Sharing a bot is the bug: getUpdates is exclusive per token, so two
    characters on one would fight over it forever. Her own pair wins outright."""
    base = shared_bot(tmp_path)
    env = {"TELEGRAM_BOT_TOKEN_MIA": "mia-token", "TELEGRAM_CHAT_ID_MIA": "99"}

    assert telegram_for_character(base, "mia", env) == (
        "mia-token", "99", "TELEGRAM_BOT_TOKEN_MIA", "TELEGRAM_CHAT_ID_MIA")
    # …and the character without her own pair still has the unsuffixed one
    assert telegram_for_character(base, "yuri", env) == (
        "shared", "1", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")


def test_the_shared_bot_belongs_to_the_named_character_only(tmp_path):
    base = shared_bot(tmp_path, telegram_character="yuri")

    assert telegram_for_character(base, "yuri", {})[:2] == ("shared", "1")
    # nobody else inherits it: no bot of her own means no Telegram, not a fight —
    # and the names point at hers, so the settings panel offers her one
    assert telegram_for_character(base, "mia", {}) == (
        "", "", "TELEGRAM_BOT_TOKEN_MIA", "TELEGRAM_CHAT_ID_MIA")
    # …until she is given one, and then both are up on different tokens
    assert telegram_for_character(
        base, "mia", {"TELEGRAM_BOT_TOKEN_MIA": "hers"}).token == "hers"


def test_a_per_character_bot_set_in_dotenv_is_read(tmp_path, monkeypatch):
    """The suffixed names can't be Config fields — the ids only exist at runtime —
    so pydantic-settings never parses them, and it doesn't export the .env it read
    into os.environ either. Read from the file the config was built from, or a
    token pasted into .env does nothing at all."""
    env_file = tmp_path / ".env"
    env_file.write_text('TELEGRAM_BOT_TOKEN_MIA=from-the-file\n'
                        'TELEGRAM_CHAT_ID_MIA="77"\n')
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN_MIA", raising=False)
    monkeypatch.chdir(tmp_path)          # env_file=".env" is relative to cwd
    base = Config(data_dir=tmp_path)

    assert telegram_for_character(base, "mia")[:2] == ("from-the-file", "77")
    # the real environment still wins over the file, as pydantic-settings resolves it
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN_MIA", "from-the-shell")
    assert telegram_for_character(base, "mia").token == "from-the-shell"


def test_character_config_carries_her_own_telegram_pair(tmp_path):
    base = shared_bot(tmp_path, telegram_character="yuri")
    mia = record(tmp_path, "mia")

    cfg = config_for_character(base, mia, environ={})
    assert (cfg.telegram_bot_token, cfg.telegram_chat_id) == ("", "")
    assert cfg.telegram_chat_id_env == "TELEGRAM_CHAT_ID_MIA"
    assert not ChannelManager.from_config(cfg).configured   # no bot, no adapter

    cfg = config_for_character(base, mia, environ={"TELEGRAM_BOT_TOKEN_MIA": "hers"})
    (channel,) = ChannelManager.from_config(cfg).channels
    assert channel.token == "hers"                          # her own bot, uncontended
    assert channel.claim != TelegramChannel("shared").claim
    assert channel.chat_id_env == "TELEGRAM_CHAT_ID_MIA"


def test_the_settings_panel_edits_this_characters_own_bot(tmp_path, monkeypatch):
    """The gear in Mia's room must never write Yuri's credentials: the key the
    panel shows is the variable this runtime actually reads the bot from."""
    from yurios.desktop.routes import settings as panel

    base = shared_bot(tmp_path, telegram_character="yuri")

    def channel_keys(character_id):
        cfg = config_for_character(base, record(tmp_path, character_id), environ={})
        group = next(g for g in panel._groups_for(cfg) if g["group"] == "Channels")
        return cfg, [f["key"] for f in group["fields"]]

    mia, keys = channel_keys("mia")
    assert keys == ["TELEGRAM_BOT_TOKEN_MIA", "TELEGRAM_CHAT_ID_MIA",
                    "TELEGRAM_SEND_NON_TELEGRAM", "TELEGRAM_ALLOW_GROUPS"]
    _, keys = channel_keys("yuri")
    assert keys == ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
                    "TELEGRAM_SEND_NON_TELEGRAM", "TELEGRAM_ALLOW_GROUPS"]   # hers, and hers alone

    # a build with no channel knobs at all (B2's desktop config) drops the group
    bare = SimpleNamespace(**{f["attr"]: "" for g in panel.SCHEMA
                              if g["group"] != "Channels"
                              for f in g["fields"] if not f.get("key_env")})
    assert not any(g["group"] == "Channels" for g in panel._groups_for(bare))

    # …and the round trip writes the key it showed
    env_path = tmp_path / "written.env"
    monkeypatch.setattr(panel, "ENV_PATH", env_path)
    from yurios.security import install_owner_security

    app = FastAPI()
    app.state.rt = SimpleNamespace(cfg=mia)
    app.include_router(panel.router)
    install_owner_security(app, mia)    # the panel is for the owner: tokenless loopback here
    with TestClient(app, base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5000)) as client:
        shown = {f["key"]: f for g in client.get("/api/settings").json()["groups"]
                 for f in g["fields"]}
        assert shown["TELEGRAM_BOT_TOKEN_MIA"]["configured"] is False
        assert "value" not in shown["TELEGRAM_BOT_TOKEN_MIA"]
        assert shown["TELEGRAM_SEND_NON_TELEGRAM"]["value"] is False
        saved = client.post("/api/settings",
                            json={"TELEGRAM_BOT_TOKEN_MIA": "hers"}).json()
        assert saved["written"] == ["TELEGRAM_BOT_TOKEN_MIA"]
        saved = client.post("/api/settings",
                            json={"TELEGRAM_SEND_NON_TELEGRAM": True}).json()
        assert saved["written"] == ["TELEGRAM_SEND_NON_TELEGRAM"]
    assert "TELEGRAM_BOT_TOKEN_MIA=hers" in env_path.read_text()
    assert "TELEGRAM_SEND_NON_TELEGRAM=true" in env_path.read_text()


def test_the_board_carries_the_house_settings_panel_with_nothing_running(
        tmp_path, monkeypatch):
    """The switchboard is where you go when she is NOT up (SPEC §32.3).

    The `.env` panel used to live only inside a character runtime, reached at
    the root by the primary-character fallback — so on the node that most needs
    it (a fresh install, or every character parked) the settings screen answered
    503. The host declares it itself, against the house config, and serves the
    panel's own source too."""
    from yurios.desktop.routes import settings as panel

    env = tmp_path / "house.env"
    env.write_text("CHAT_MODEL=old\n", encoding="utf-8")
    monkeypatch.setattr(panel, "ENV_PATH", env)
    registry = CharacterRegistry(tmp_path)
    app = create_host_app(Config(data_dir=tmp_path, chat_model="old"), registry)

    with TestClient(app) as client:
        assert client.get("/api/characters").json()["characters"] == []

        body = client.get("/api/settings").json()
        fields = {f["key"]: f for g in body["groups"] for f in g["fields"]}
        assert fields["CHAT_MODEL"]["value"] == "old"
        assert body["env_path"] == str(env)

        assert "pending" not in fields["CHAT_MODEL"]
        saved = client.post("/api/settings", json={"CHAT_MODEL": "new"}).json()
        assert saved["written"] == ["CHAT_MODEL"]
        assert "CHAT_MODEL=new" in env.read_text()
        # saved, but the running house still booted on "old": the page can say
        # "waits for a restart" truthfully after a reload, not just after a save
        body = client.get("/api/settings").json()
        fields = {f["key"]: f for g in body["groups"] for f in g["fields"]}
        assert fields["CHAT_MODEL"]["value"] == "new"
        assert fields["CHAT_MODEL"]["pending"] is True
        assert "pending" not in fields["USER_NAME"]

        # …the same table laid out as House settings' rail (SPEC §11.2)…
        pages = {page["id"]: page for page in body["pages"]}
        assert {"models", "access"} <= set(pages)
        assert [f["key"] for f in body["overview"]] == ["USER_NAME"]
        models = {f["key"]: f for s in pages["models"]["sections"] for f in s["fields"]}
        assert models["CHAT_MODEL"]["label"] == "Chat model"
        # …and the panel's own source, which the page loads by path
        assert "/api/settings" in client.get("/shared/settings.js").text
        assert client.get("/shared/settings.css").status_code == 200

    web = Path(__file__).resolve().parents[1] / "web"
    markup = (web / "dashboard" / "index.html").read_text()
    # the board's button is a door to the page, not a dialog over the board
    assert 'id="settings-open"' in markup and 'href="/settings/"' in markup
    assert 'id="settings"' not in markup
    page = (web / "settings" / "index.html").read_text()
    assert '<script src="/shared/settings.js"></script>' in page
    assert 'id="user-name-ask"' in markup
    assert 'id="user-name-form"' in markup


def test_house_settings_never_display_a_running_characters_effective_paths(
        tmp_path, monkeypatch):
    from yurios.desktop.routes import settings as panel

    env = tmp_path / "house.env"
    env.write_text("VAULT_DIR=./legacy-vault\nCHAT_MODEL=lm_studio/house\n",
                   encoding="utf-8")
    monkeypatch.setattr(panel, "ENV_PATH", env)
    registry = CharacterRegistry(tmp_path)
    resident = record(tmp_path, "adia")
    resident.models.chat = "ollama/adia"
    registry.add(resident)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(
        _env_file=None, data_dir=tmp_path, vault_dir=Path("./legacy-vault"),
        chat_model="lm_studio/house"), registry)

    with TestClient(app) as client:
        fields = {field["key"]: field
                  for group in client.get("/api/settings").json()["groups"]
                  for field in group["fields"]}

    assert fields["VAULT_DIR"]["value"] == "./legacy-vault"
    assert fields["CHAT_MODEL"]["value"] == "lm_studio/house"
    assert "data/characters/adia/vault" not in fields["VAULT_DIR"]["value"]


def test_host_refuses_overlapping_character_storage(tmp_path):
    registry = CharacterRegistry(tmp_path)
    first = record(tmp_path, "yuri", enabled=False)
    second = record(tmp_path, "mika", enabled=False)
    second.paths.vault = first.paths.vault
    registry.add(first)
    registry.add(second)
    try:
        create_host_app(Config(data_dir=tmp_path), registry)
    except ValueError as exc:
        assert "storage overlaps" in str(exc)
    else:
        raise AssertionError("overlapping character roots were accepted")


# ---- two switches in series (SPEC §26.1, §18.4.6) --------------------------


def test_a_character_cannot_talk_her_way_past_the_house_hands_switch(tmp_path):
    """`MIND_TOOLS_ENABLED` decides whether anything on this machine may reach
    for a tool unasked. Hers decides whether she is one of the ones that may.

    The two are multiplied in `Hands.enabled`, not folded into her config here:
    hers is a live switch, and a config that had already absorbed a `False`
    could never be told `True` again without a restart — which is the one thing
    a kill switch may not need. The config carries the house's word only, so
    what her config says is exactly what the house said."""
    her = record(tmp_path, "yuri")
    off_house = Config(data_dir=tmp_path, _env_file=None, mind_tools_enabled=False)
    on_house = Config(data_dir=tmp_path, _env_file=None, mind_tools_enabled=True)

    for hers in (True, False):
        her.loops.hands = hers
        assert not config_for_character(off_house, her).mind_tools_enabled
        assert config_for_character(on_house, her).mind_tools_enabled


def test_the_hands_switch_goes_back_on_without_a_restart(tmp_path):
    """Found live: revoked, then granted again, and she never reached for
    anything — with nothing in the trace to say why, because off is invisible.
    The grant lives on the runtime so both directions land on the next tick."""
    from yurios.world.main import Runtime

    class FakeRuntime:
        mind = None
        _hands_granted = True
        _tools_detail = ""
        set_hands_enabled = Runtime.set_hands_enabled

    rt = FakeRuntime()
    rt.set_hands_enabled(False)
    assert rt._hands_granted is False
    rt.set_hands_enabled(True)
    assert rt._hands_granted is True, "a switch that only turns off is a fuse"


def test_her_hands_are_on_out_of_the_box(tmp_path):
    """One rule (§26.1): a fresh install has every hand. Her own switchboard
    toggle is the runtime's to apply live (`Runtime.hands_permit`)."""
    her = record(tmp_path, "yuri")
    assert Config(_env_file=None).mind_tools_enabled
    assert Config(_env_file=None).mind_tool_allowlist == "*"
    assert config_for_character(
        Config(data_dir=tmp_path, _env_file=None), her).mind_tools_enabled


# ---- her own brain: the per-character connection (SPEC §31.1–§31.4) --------


def test_profile_grants_custom_endpoint_and_credential_as_one_pair(tmp_path):
    her = record(tmp_path, "yuri")
    her.models.chat = "ollama/llama3"
    her.models.utility = "openrouter/utility"
    shared = ConnectionProfile(name="default", endpoint="http://gpu.lan:11434",
                               api_key_env="YURIOS_MODEL_API_KEY_YURI")

    cfg = config_for_character(Config(data_dir=tmp_path, _env_file=None,
                                      openrouter_api_key="sk-openrouter"), her, shared,
                               environ={"YURIOS_MODEL_API_KEY_YURI": "sk-hers"})

    assert cfg.chat_model == "ollama/llama3"
    assert cfg.ollama_base_url == "http://gpu.lan:11434"
    assert cfg.connection_api_key == "sk-hers"
    assert cfg.openrouter_api_key == "sk-openrouter"

    from yurios.app.main import build_chat_model, build_utility_model
    provider = build_chat_model(cfg)
    assert provider.api_base == "http://gpu.lan:11434"
    assert provider.api_key == "sk-hers"
    utility = build_utility_model(cfg)
    assert utility.api_base is None
    assert utility.api_key == "sk-openrouter"


def test_openrouter_key_is_never_sent_to_a_custom_endpoint(tmp_path):
    her = record(tmp_path, "yuri")
    her.models.chat = "lm_studio/local"
    profile = ConnectionProfile(name="default", endpoint="http://gpu.lan:1234/v1")
    cfg = config_for_character(
        Config(data_dir=tmp_path, _env_file=None, openrouter_api_key="sk-openrouter",
               gguf_fallback=False),
        her, profile, environ={})

    from yurios.app.main import build_chat_model
    provider = build_chat_model(cfg)
    assert provider.api_base == "http://gpu.lan:1234/v1"
    assert provider.api_key is None


def _lms_house(tmp_path, **extra):
    return Config(data_dir=tmp_path, _env_file=None, gguf_fallback=False,
                  lmstudio_base_url="http://lms:1234/v1", lmstudio_api_key="sk-lms",
                  **extra)


def test_the_house_lm_studio_key_rides_with_the_house_url(tmp_path):
    """No profile, or the seeded one naming the house's own url: same server,
    so the same key — which is what makes a keyed LM Studio work at all."""
    her = record(tmp_path, "yuri")
    her.models.chat = "lm_studio/local"
    from yurios.app.main import build_chat_model

    for profile in (None, ConnectionProfile(name="default", endpoint="http://lms:1234/v1/")):
        cfg = config_for_character(_lms_house(tmp_path), her, profile, environ={})
        assert cfg.lmstudio_api_key == "sk-lms"
        assert build_chat_model(cfg).api_key == "sk-lms"


def test_the_house_lm_studio_key_never_follows_her_elsewhere(tmp_path):
    her = record(tmp_path, "yuri")
    her.models.chat = "lm_studio/local"
    elsewhere = ConnectionProfile(name="default", endpoint="http://gpu.lan:1234/v1")
    cfg = config_for_character(_lms_house(tmp_path), her, elsewhere, environ={})

    from yurios.app.main import build_chat_model
    assert cfg.lmstudio_base_url == "http://gpu.lan:1234/v1"
    assert cfg.lmstudio_api_key == ""
    assert build_chat_model(cfg).api_key is None


def _gateway_house(tmp_path):
    return Config(data_dir=tmp_path, _env_file=None,
                  openai_compatible_base_url="https://gw.example/v1",
                  openai_compatible_api_key="sk-gw")


def test_the_house_gateway_key_rides_with_the_house_url(tmp_path):
    her = record(tmp_path, "yuri")
    her.models.chat = "openai_compatible/some-model"
    from yurios.app.main import build_chat_model

    for profile in (None, ConnectionProfile(name="default", endpoint="https://gw.example/v1/")):
        cfg = config_for_character(_gateway_house(tmp_path), her, profile, environ={})
        assert cfg.openai_compatible_api_key == "sk-gw"
        provider = build_chat_model(cfg)
        assert provider.api_key == "sk-gw"
        assert provider.model == "hosted_vllm/some-model"


def test_the_house_gateway_key_never_follows_her_elsewhere(tmp_path):
    """A profile pointing her at another gateway brings that gateway's key or
    none — and none is the placeholder, not the house key and not some other
    variable LiteLLM would go looking for."""
    her = record(tmp_path, "yuri")
    her.models.chat = "openai_compatible/some-model"
    elsewhere = ConnectionProfile(name="default", endpoint="https://other.example/v1")
    cfg = config_for_character(_gateway_house(tmp_path), her, elsewhere, environ={})

    from yurios.app.main import build_chat_model
    assert cfg.openai_compatible_base_url == "https://other.example/v1"
    assert cfg.openai_compatible_api_key == ""
    assert build_chat_model(cfg).api_key == "none"

    hers = ConnectionProfile(name="default", endpoint="https://other.example/v1",
                             api_key_env="YURIOS_MODEL_API_KEY_OTHER")
    cfg = config_for_character(_gateway_house(tmp_path), her, hers,
                               environ={"YURIOS_MODEL_API_KEY_OTHER": "sk-other"})
    assert build_chat_model(cfg).api_key == "sk-other"


def test_a_profile_brings_its_own_lm_studio_key(tmp_path):
    her = record(tmp_path, "yuri")
    her.models.chat = "lm_studio/local"
    hers = ConnectionProfile(name="default", endpoint="http://gpu.lan:1234/v1",
                             api_key_env="YURIOS_MODEL_API_KEY_GPU")
    cfg = config_for_character(_lms_house(tmp_path), her, hers,
                               environ={"YURIOS_MODEL_API_KEY_GPU": "sk-gpu"})

    from yurios.app.main import build_chat_model
    assert cfg.lmstudio_api_key == "sk-gpu"
    assert build_chat_model(cfg).api_key == "sk-gpu"


def test_an_ollama_profile_key_does_not_reach_her_lm_studio(tmp_path):
    """The profile re-points the server her chat model routes to; her utility
    model on the house LM Studio keeps the house's key, not Ollama's."""
    her = record(tmp_path, "yuri")
    her.models.chat = "ollama/llama3"
    her.models.utility = "lm_studio/local"
    ollama = ConnectionProfile(name="default", endpoint="http://gpu.lan:11434",
                               api_key_env="YURIOS_MODEL_API_KEY_OLLAMA")
    cfg = config_for_character(_lms_house(tmp_path), her, ollama,
                               environ={"YURIOS_MODEL_API_KEY_OLLAMA": "sk-ollama"})

    from yurios.app.main import build_chat_model, build_utility_model
    assert build_chat_model(cfg).api_key == "sk-ollama"
    assert build_utility_model(cfg).api_key == "sk-lms"


def test_an_endpoint_for_the_other_server_is_not_forced_on_her(tmp_path):
    """The seeded `default` profile carries whichever provider the host's own
    model uses — a character who moves to the other one inherits the host's url
    for *hers*, not a pointer at the wrong server."""
    base = Config(data_dir=tmp_path, _env_file=None,
                  chat_model="lm_studio/house", lmstudio_base_url="http://lms:1234/v1",
                  ollama_base_url="http://ollama:11434")
    her = record(tmp_path, "yuri")
    her.models.chat = "ollama/llama3"
    seeded = ConnectionProfile(name="default", endpoint="http://lms:1234/v1")

    cfg = config_for_character(base, her, seeded, environ={})

    assert cfg.ollama_base_url == "http://ollama:11434"


def test_her_knobs_are_coerced_out_of_the_registrys_json(tmp_path):
    her = record(tmp_path, "yuri")
    her.models.options = {"temperature": "0.35", "chat_thinking": "true",
                          "nonsense": 1, "context_length": "not a number"}

    cfg = config_for_character(Config(data_dir=tmp_path, _env_file=None), her,
                               environ={})

    assert cfg.temperature == 0.35 and cfg.chat_thinking is True
    assert not hasattr(cfg, "nonsense")
    assert cfg.context_length == Config(_env_file=None).context_length  # dropped, loudly


def test_the_brain_panel_shows_what_is_hers_and_what_is_inherited(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    her = record(tmp_path, "yuri")
    her.models.chat = "ollama/llama3"
    registry.add(her)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    base = Config(data_dir=tmp_path, _env_file=None, chat_model="lm_studio/house")

    with TestClient(create_host_app(base, registry)) as client:
        panel = client.get("/api/characters/yuri/brain").json()

    fields = {f["key"]: f for f in panel["fields"]}
    assert fields["chat_model"]["value"] == "ollama/llama3"
    assert fields["chat_model"]["inherited"] == "lm_studio/house"
    assert fields["utility_model"]["value"] == ""          # blank = inherit
    assert panel["effective"]["chat_model"] == "ollama/llama3"
    assert panel["running"] is True


def test_saving_her_brain_reaches_the_live_runtime_without_a_restart(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    base = Config(data_dir=tmp_path, _env_file=None, chat_model="lm_studio/house")

    with TestClient(create_host_app(base, registry)) as client:
        host = client.app.state.host
        before = host.runtime("yuri")
        saved = client.patch("/api/characters/yuri/brain",
                             json={"chat_model": "ollama/llama3",
                                   "temperature": "0.4"}).json()
        after = host.runtime("yuri")

    assert after is before                      # the same runtime, mid-conversation
    assert saved["applied"] == ["chat_model", "temperature"]
    assert before.cfg.chat_model == "ollama/llama3" and before.cfg.temperature == 0.4
    assert registry.require("yuri").models.chat == "ollama/llama3"
    assert registry.require("yuri").models.options["temperature"] == 0.4


def test_clearing_an_override_hands_her_back_to_the_env(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    her = record(tmp_path, "yuri")
    her.models.chat = "ollama/llama3"
    her.models.options = {"temperature": 0.4}
    registry.add(her)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    base = Config(data_dir=tmp_path, _env_file=None, chat_model="lm_studio/house",
                  temperature=0.9)

    with TestClient(create_host_app(base, registry)) as client:
        rt = client.app.state.host.runtime("yuri")
        saved = client.patch("/api/characters/yuri/brain",
                             json={"chat_model": "", "temperature": ""}).json()

    assert saved["effective"]["chat_model"] == "lm_studio/house"
    assert rt.cfg.chat_model == "lm_studio/house" and rt.cfg.temperature == 0.9
    assert registry.require("yuri").models.chat == ""
    assert "temperature" not in registry.require("yuri").models.options


def test_an_unparseable_knob_is_refused_before_anything_is_written(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)

    with TestClient(create_host_app(Config(data_dir=tmp_path, _env_file=None),
                                    registry)) as client:
        refused = client.patch("/api/characters/yuri/brain",
                               json={"chat_model": "ollama/changed", "temperature": "warm"})
        named = client.patch("/api/characters/yuri/brain",
                              json={"api_key_env": "not a variable"})

    assert refused.status_code == 400 and named.status_code == 400
    assert registry.require("yuri").models.options == {}
    assert registry.require("yuri").models.chat == ""


def test_character_profile_rejects_direct_connection_fields_without_mutating(tmp_path):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri", enabled=False))

    with TestClient(create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)) as client:
        response = client.patch("/api/characters/yuri/profile", json={
            "name": "Changed First", "endpoint": "http://attacker.invalid/v1",
            "api_key_env": "AWS_SECRET_ACCESS_KEY",
        })

    assert response.status_code == 400
    assert "host-owned" in response.json()["detail"]
    assert registry.require("yuri").display.name == "Yuri"


def test_connection_profile_submission_is_validated_before_storage(tmp_path):
    registry = CharacterRegistry(tmp_path)
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)

    with TestClient(app) as client:
        bad_url = client.put("/api/connections/gpu", json={
            "endpoint": "file:///tmp/socket", "api_key_env": "GPU_KEY"})
        bad_env = client.put("/api/connections/gpu", json={
            "endpoint": "https://gpu.example/v1", "api_key_env": "not a variable"})
        openrouter_leak = client.put("/api/connections/gpu", json={
            "endpoint": "https://gpu.example/v1",
            "api_key_env": "OPENROUTER_API_KEY"})
        unrelated_secret = client.put("/api/connections/gpu", json={
            "endpoint": "https://gpu.example/v1",
            "api_key_env": "AWS_SECRET_ACCESS_KEY"})

    assert [bad_url.status_code, bad_env.status_code, openrouter_leak.status_code,
            unrelated_secret.status_code] == [400, 400, 400, 400]
    assert app.state.host.connections.get("gpu") is None


def test_authenticated_profile_update_applies_endpoint_and_key_together(
        tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    her = record(tmp_path, "yuri")
    her.models.chat = "ollama/llama3"
    registry.add(her)
    monkeypatch.setenv("YURIOS_MODEL_API_KEY_GPU", "sk-gpu")
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)

    with TestClient(create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)) as client:
        runtime = client.app.state.host.runtime("yuri")
        response = client.put("/api/connections/default", json={
            "endpoint": "https://gpu.example/v1",
            "api_key_env": "YURIOS_MODEL_API_KEY_GPU"})

    assert response.status_code == 200
    assert response.json()["applied"]["yuri"] == [
        "connection_api_key", "ollama_base_url"]
    assert runtime.cfg.ollama_base_url == "https://gpu.example/v1"
    assert runtime.cfg.connection_api_key == "sk-gpu"


def test_a_key_typed_on_the_board_reaches_her_server_and_no_file_but_env(
        tmp_path, monkeypatch):
    """A server with "Require API key" on must be reachable from the board alone
    (SPEC §31.1): the key lands in the host .env under the profile's own
    variable, is applied to her running runtime, and is never stored in the
    profile, the registry, or a response."""
    monkeypatch.chdir(tmp_path)              # the host's .env is cwd-relative
    (tmp_path / ".env").write_text("CHAT_MODEL=lm_studio/house\n")
    monkeypatch.delenv("YURIOS_MODEL_API_KEY_GPU_BOX", raising=False)
    registry = CharacterRegistry(tmp_path / "data")
    her = record(tmp_path / "data", "yuri")
    her.models.chat = "lm_studio/gemma"
    her.connection.profile = "gpu-box"
    registry.add(her)
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path / "data", _env_file=None), registry)
    app.state.host.connections.upsert(ConnectionProfile(
        name="gpu-box", endpoint="http://gpu.lan:1234/v1"))

    with TestClient(app) as client:
        runtime = client.app.state.host.runtime("yuri")
        saved = client.put("/api/connections/gpu-box", json={
            "endpoint": "http://gpu.lan:1234/v1", "api_key": "sk-lm-secret"})
        listed = client.get("/api/connections").json()["profiles"]

    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["profile"]["api_key_env"] == "YURIOS_MODEL_API_KEY_GPU_BOX"
    assert body["profile"]["secret_configured"] is True
    assert body["profile"]["used_by"] == ["yuri"]
    assert "sk-lm-secret" not in saved.text
    assert "sk-lm-secret" not in json.dumps(listed)
    assert "YURIOS_MODEL_API_KEY_GPU_BOX=sk-lm-secret" in (tmp_path / ".env").read_text()
    assert "CHAT_MODEL=lm_studio/house" in (tmp_path / ".env").read_text()
    assert "sk-lm-secret" not in (tmp_path / "data" / "connections.json").read_text()
    assert "sk-lm-secret" not in (tmp_path / "data" / "characters.json").read_text()
    assert runtime.cfg.lmstudio_base_url == "http://gpu.lan:1234/v1"
    assert runtime.cfg.lmstudio_api_key == "sk-lm-secret"


def test_a_board_key_is_refused_whole_when_it_could_not_read_back(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("")
    registry = CharacterRegistry(tmp_path / "data")
    app = create_host_app(Config(data_dir=tmp_path / "data", _env_file=None), registry)

    with TestClient(app) as client:
        spaced = client.put("/api/connections/gpu", json={
            "endpoint": "http://gpu.lan/v1", "api_key": "sk two\nCHAT_MODEL=x"})
        quoted = client.put("/api/connections/gpu", json={
            "endpoint": "http://gpu.lan/v1", "api_key": 'sk"x'})
        house = client.put("/api/connections/gpu", json={
            "endpoint": "", "api_key_env": "OPENROUTER_API_KEY", "api_key": "sk-or"})

    assert [spaced.status_code, quoted.status_code] == [400, 400]
    # a key typed for a profile never overwrites the house OpenRouter line
    assert house.status_code == 200
    assert house.json()["profile"]["api_key_env"] == "YURIOS_MODEL_API_KEY_GPU"
    assert "OPENROUTER_API_KEY" not in (tmp_path / ".env").read_text()


def test_a_profile_can_take_a_key_already_on_the_node_by_name(tmp_path, monkeypatch):
    """The board lists the model keys already set — names, never values — so a
    profile is pointed at one rather than given a second copy of the same key;
    and a key typed for a profile never overwrites a variable it was sharing."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("YURIOS_MODEL_API_KEY_LMSTUDIO=sk-shared\n"
                                   "YURIOS_MODEL_API_KEY_EMPTY=\n"
                                   "OPENROUTER_API_KEY=sk-or\n")
    registry = CharacterRegistry(tmp_path / "data")
    app = create_host_app(Config(data_dir=tmp_path / "data", _env_file=None), registry)

    with TestClient(app) as client:
        listed = client.get("/api/connections").json()
        pointed = client.put("/api/connections/default", json={
            "endpoint": "http://localhost:1234/v1",
            "api_key_env": "YURIOS_MODEL_API_KEY_LMSTUDIO"}).json()
        typed = client.put("/api/connections/gpu", json={
            "endpoint": "http://gpu.lan:1234/v1",
            "api_key_env": "YURIOS_MODEL_API_KEY_LMSTUDIO", "api_key": "sk-gpu"}).json()

    assert listed["key_envs"] == ["YURIOS_MODEL_API_KEY_LMSTUDIO"]
    assert "sk-shared" not in json.dumps(listed)
    assert pointed["profile"]["api_key_env"] == "YURIOS_MODEL_API_KEY_LMSTUDIO"
    assert pointed["profile"]["secret_configured"] is True
    assert typed["profile"]["api_key_env"] == "YURIOS_MODEL_API_KEY_GPU"
    env = (tmp_path / ".env").read_text()
    assert "YURIOS_MODEL_API_KEY_LMSTUDIO=sk-shared" in env
    assert "YURIOS_MODEL_API_KEY_GPU=sk-gpu" in env

    # HIGH-09: repointing an existing secret env var to a different endpoint origin
    # without re-entering api_key is refused on both new and existing profiles.
    with TestClient(app) as client:
        repoint_same = client.put("/api/connections/default", json={
            "endpoint": "http://attacker.example:9999/v1",
            "api_key_env": "YURIOS_MODEL_API_KEY_LMSTUDIO",
        })
        assert repoint_same.status_code == 400
        hijack_new = client.put("/api/connections/evil", json={
            "endpoint": "http://attacker.example:9999/v1",
            "api_key_env": "YURIOS_MODEL_API_KEY_LMSTUDIO",
        })
        assert hijack_new.status_code == 400
        bad_creds = client.put("/api/connections/evil", json={
            "endpoint": "http://user:pass@localhost:1234/v1",
        })
        assert bad_creds.status_code == 400


def test_a_listing_refused_for_want_of_a_key_takes_it_in_place(tmp_path, monkeypatch):
    """Browse LM Studio for her and a keyed server answers 401. The picker that
    asked — her room, her settings page, the studio — must take the key right
    there (SPEC §31.1), so the refusal says where a key for her goes and
    `PUT …/connection/key` gives her profile one: a key already on the node by
    name, or a new one, with the listing asked again in the same step."""
    import httpx

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("YURIOS_MODEL_API_KEY_LMSTUDIO=sk-shared\n")
    registry = CharacterRegistry(tmp_path / "data")
    for name in ("yuri", "yuri_copy"):
        registry.add(record(tmp_path / "data", name, enabled=False))

    async def server(url, headers=None):
        if (headers or {}).get("Authorization") == "Bearer sk-good":
            return {"data": [{"id": "gemma"}]}
        request = httpx.Request("GET", url)
        raise httpx.HTTPStatusError("401", request=request,
                                    response=httpx.Response(401, request=request))

    monkeypatch.setattr("yurios.app.providers.catalog._fetch_json", server)
    house = Config(data_dir=tmp_path / "data", _env_file=None,
                   lmstudio_base_url="http://localhost:1234/v1")
    app = create_host_app(house, registry)
    app.state.host.connections.upsert(ConnectionProfile(
        name="default", endpoint="http://localhost:1234/v1"))
    save = "/api/characters/yuri_copy/connection/key"

    with TestClient(app) as client:
        refused = client.get("/api/studio/models", params={"provider": "lmstudio",
                                                           "character": "yuri_copy"}).json()
        shared = client.put(save, json={"api_key_env": "YURIOS_MODEL_API_KEY_LMSTUDIO",
                                        "provider": "lmstudio"}).json()
        typed = client.put(save, json={"api_key": "sk-good", "provider": "lmstudio"})
        unknown = client.put(save, json={"api_key_env": "YURIOS_MODEL_API_KEY_NOPE"})
        empty = client.put(save, json={})

    assert refused["error"] == "LM Studio requires an API key (HTTP 401)"
    assert refused["key"] == {
        "provider": "lmstudio", "label": "LM Studio", "refused": False,
        "scope": "profile", "profile": "default", "current": "",
        "house_key": "LMSTUDIO_API_KEY", "house_key_set": False,
        "key_envs": ["YURIOS_MODEL_API_KEY_LMSTUDIO"], "shared_with": ["Yuri"],
        "save": save}
    # the shared key reaches the server, which refuses it: said, and offered again
    assert shared["profile"]["api_key_env"] == "YURIOS_MODEL_API_KEY_LMSTUDIO"
    assert shared["listing"]["key"]["refused"] is True
    assert shared["listing"]["key"]["current"] == "YURIOS_MODEL_API_KEY_LMSTUDIO"
    # a new key is the profile's own, never echoed, and the listing comes back
    assert typed.status_code == 200 and "sk-good" not in typed.text
    assert typed.json()["listing"] == {"models": ["gemma"]}
    profile = app.state.host.connections.get("default")
    assert profile.api_key_env == "YURIOS_MODEL_API_KEY_DEFAULT"
    assert profile.endpoint == "http://localhost:1234/v1"       # the address is untouched
    assert "YURIOS_MODEL_API_KEY_DEFAULT=sk-good" in (tmp_path / ".env").read_text()
    assert "YURIOS_MODEL_API_KEY_LMSTUDIO=sk-shared" in (tmp_path / ".env").read_text()
    assert unknown.status_code == 422 and empty.status_code == 400
    with TestClient(app) as client:                     # and back to the house's key
        house_key = client.put(save, json={"house_key": True}).json()
    assert house_key["profile"]["api_key_env"] == ""


def test_a_saved_key_can_be_forgotten_and_the_house_key_chosen_by_name(tmp_path, monkeypatch):
    """A key typed on the board is written under the profile's own name; the
    board must be able to take it out of `.env` again, and to point a profile
    on the house's own address back at the house's key (SPEC §31.1–§31.2)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("LMSTUDIO_API_KEY=sk-house\n"
                                   "YURIOS_MODEL_API_KEY_LEGACY_DEFAULT=sk-own\n"
                                   "YURIOS_MODEL_API_KEY_SHARED=sk-shared\n")
    registry = CharacterRegistry(tmp_path / "data")
    her = record(tmp_path / "data", "yuri_copy", enabled=False)
    her.connection.profile = "legacy-default"
    her.models.chat = "lm_studio/gemma"
    registry.add(her)
    house = Config(data_dir=tmp_path / "data", _env_file=None,
                   lmstudio_base_url="http://localhost:1234/v1", lmstudio_api_key="sk-house")
    app = create_host_app(house, registry)
    profiles = app.state.host.connections
    profiles.upsert(ConnectionProfile(name="legacy-default", endpoint="http://localhost:1234/v1",
                                      api_key_env="YURIOS_MODEL_API_KEY_LEGACY_DEFAULT"))
    profiles.upsert(ConnectionProfile(name="gpu", endpoint="http://gpu.lan:1234/v1",
                                      api_key_env="YURIOS_MODEL_API_KEY_SHARED"))

    with TestClient(app) as client:
        rows = {row["name"]: row for row in client.get("/api/connections").json()["profiles"]}
        shared = client.delete("/api/connections/keys/YURIOS_MODEL_API_KEY_SHARED",
                               params={"profile": "legacy-default"})
        house_only = client.delete("/api/connections/keys/LMSTUDIO_API_KEY")
        gone = client.delete("/api/connections/keys/YURIOS_MODEL_API_KEY_LEGACY_DEFAULT",
                             params={"profile": "legacy-default"}).json()

    assert rows["legacy-default"]["house_key"] == "LMSTUDIO_API_KEY"
    assert rows["legacy-default"]["house_key_set"] is True
    assert rows["gpu"]["house_key"] == ""                   # not the house's address
    assert shared.status_code == 409 and "gpu" in shared.json()["detail"]
    assert house_only.status_code == 400
    assert gone["removed"] is True and gone["profile"]["api_key_env"] == ""
    env = (tmp_path / ".env").read_text()
    assert "LEGACY_DEFAULT" not in env and "LMSTUDIO_API_KEY=sk-house" in env
    # with no key of its own on the house's address, she is sent the house's
    assert app.state.host.effective_config(registry.require("yuri_copy")).lmstudio_api_key \
        == "sk-house"


def test_a_profile_in_use_cannot_be_deleted(tmp_path):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri", enabled=False))
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)
    app.state.host.connections.upsert(ConnectionProfile(name="spare"))

    with TestClient(app) as client:
        in_use = client.delete("/api/connections/default")
        spare = client.delete("/api/connections/spare")
        missing = client.delete("/api/connections/spare")

    assert in_use.status_code == 409 and "Yuri" in in_use.json()["detail"]
    assert spare.status_code == 200 and missing.status_code == 404
    assert app.state.host.connections.get("default") is not None
    assert app.state.host.connections.get("spare") is None


def test_check_lists_her_server_through_the_profile_as_she_would(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    her = record(tmp_path, "yuri", enabled=False)
    her.models.chat = "lm_studio/gemma"
    registry.add(her)
    monkeypatch.setenv("YURIOS_MODEL_API_KEY_GPU", "sk-gpu")
    seen = {}

    async def listing(cfg, provider, **kwargs):
        seen.update(provider=provider, url=cfg.lmstudio_base_url, key=cfg.lmstudio_api_key)
        return {"models": ["gemma"]}

    monkeypatch.setattr("yurios.app.providers.catalog.provider_models", listing)
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)
    app.state.host.connections.upsert(ConnectionProfile(
        name="gpu", endpoint="http://gpu.lan:1234/v1", api_key_env="YURIOS_MODEL_API_KEY_GPU"))

    with TestClient(app) as client:
        checked = client.get("/api/connections/gpu/check", params={"character": "yuri"})

    assert checked.json() == {"provider": "lmstudio", "url": "http://gpu.lan:1234/v1",
                              "models": ["gemma"]}
    assert seen == {"provider": "lmstudio", "url": "http://gpu.lan:1234/v1", "key": "sk-gpu"}


def test_browsing_lm_studio_for_her_sends_its_key_before_she_is_on_it(tmp_path, monkeypatch):
    """The case that sent a keyed LM Studio's 401 to the picker: she is still on
    a hosted route, so her running config carries no LM Studio key — yet the
    listing is what she needs in order to move onto it (SPEC §31.2). Browsing,
    the studio's picker and the check all resolve as if she were already there."""
    registry = CharacterRegistry(tmp_path)
    her = record(tmp_path, "yuri", enabled=False)
    her.models.chat = "openai_compatible/hosted"
    her.connection.profile = "lms"
    registry.add(her)
    monkeypatch.setenv("YURIOS_MODEL_API_KEY_LMS", "sk-lms")
    house = Config(data_dir=tmp_path, _env_file=None,
                   lmstudio_base_url="http://localhost:1234/v1",
                   openai_compatible_base_url="https://gateway.example/v1")
    seen = []

    async def listing(cfg, provider, **kwargs):
        seen.append((provider, cfg.lmstudio_base_url, cfg.lmstudio_api_key))
        return {"models": ["gemma"]}

    monkeypatch.setattr("yurios.app.providers.catalog.provider_models", listing)
    app = create_host_app(house, registry)
    app.state.host.connections.upsert(ConnectionProfile(
        name="lms", endpoint="http://localhost:1234/v1", api_key_env="YURIOS_MODEL_API_KEY_LMS"))

    running = app.state.host.effective_config(her)
    assert running.lmstudio_api_key == ""          # what the old picker went out with

    with TestClient(app) as client:
        studio = client.get("/api/studio/models", params={"provider": "lmstudio",
                                                          "character": "yuri"})
        checked = client.get("/api/connections/lms/check", params={"character": "yuri"})

    assert studio.json() == {"models": ["gemma"]}
    assert checked.json()["provider"] == "lmstudio"     # the house server the profile names
    assert seen == [("lmstudio", "http://localhost:1234/v1", "sk-lms")] * 2
    assert registry.require("yuri").models.chat == "openai_compatible/hosted"


def test_a_listing_never_carries_the_house_lm_studio_key_to_another_url(tmp_path, monkeypatch):
    her = record(tmp_path, "yuri", enabled=False)
    her.models.chat = "openai_compatible/hosted"
    house = Config(data_dir=tmp_path, _env_file=None, lmstudio_api_key="sk-house",
                   lmstudio_base_url="http://localhost:1234/v1")
    elsewhere = ConnectionProfile(name="gpu", endpoint="http://gpu.lan:1234/v1")

    cfg = config_for_listing(house, her, elsewhere, "lmstudio", environ={})
    home = config_for_listing(house, her, ConnectionProfile(
        name="default", endpoint="http://localhost:1234/v1"), "lmstudio", environ={})

    assert (cfg.lmstudio_base_url, cfg.lmstudio_api_key) == ("http://gpu.lan:1234/v1", "")
    assert (home.lmstudio_base_url, home.lmstudio_api_key) == (
        "http://localhost:1234/v1", "sk-house")
    assert her.models.chat == "openai_compatible/hosted"     # a probe, not an edit


def test_a_model_change_on_the_profile_form_also_skips_the_restart(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)

    with TestClient(create_host_app(Config(data_dir=tmp_path, _env_file=None),
                                    registry)) as client:
        host = client.app.state.host
        before = host.runtime("yuri")
        # the switchboard posts the whole form, not a diff: re-sending the same
        # voice and body must not count as a change
        whole_form = {"name": "Yuri", "voice": "", "model": "ollama/llama3",
                      "utility_model": "", "connection_profile": "default",
                      "body_backend": "", "body_model": "", "description": "resident",
                      "mind": True, "utility": True, "dream": True}
        saved = client.patch("/api/characters/yuri/profile", json=whole_form).json()
        assert host.runtime("yuri") is before
        assert saved["applied"] == ["chat_model"]
        # …but her voice is wired at construction, so that one still rebuilds her
        client.patch("/api/characters/yuri/profile", json={"voice": "af_sky"})
        assert host.runtime("yuri") is not before


def test_dressing_her_does_not_rebuild_her(tmp_path, monkeypatch):
    """Nothing a running runtime holds reads her body — the window and her rooms
    ask the record and the host (SPEC §6.5, §6.8) — so neither the backend nor
    the rig may cost her the conversation."""
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)

    with TestClient(create_host_app(Config(data_dir=tmp_path, _env_file=None),
                                    registry)) as client:
        host = client.app.state.host
        before = host.runtime("yuri")
        client.patch("/api/characters/yuri/profile", json={"body_backend": "live2d"})
        assert host.runtime("yuri") is before
        assert host.desktop_body("yuri") == "live2d"
        client.patch("/api/characters/yuri/profile", json={"body_model": "miara"})
        assert host.runtime("yuri") is before
        client.put("/api/characters/yuri/body", json={"backend": "vrm", "live2d": ""})
        assert host.runtime("yuri") is before


def test_the_primary_answers_the_unprefixed_brain_route(tmp_path, monkeypatch):
    """The single-companion install's pages carry no character in the URL."""
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)

    with TestClient(create_host_app(Config(data_dir=tmp_path, _env_file=None),
                                    registry)) as client:
        assert client.get("/api/brain").json()["character"] == "yuri"
        assert client.patch("/api/brain", json={"chat_model": "ollama/llama3"}
                            ).json()["effective"]["chat_model"] == "ollama/llama3"


# --- the per-character doorbell (SPEC §18.4.6) --------------------------------


def test_the_house_switch_and_hers_are_in_series(tmp_path):
    """Two switches, both of which must be on.

    The point of the house switch is that one setting mutes every desktop
    notification on this machine. A per-character toggle that could override it
    would make that promise conditional on every character record in the
    registry, including imported ones.
    """
    her = record(tmp_path, "mia")

    off = Config(data_dir=tmp_path, _env_file=None, notify_enabled=False)
    her.notify.enabled = True
    assert config_for_character(off, her, environ={}).notify_enabled is False

    on = Config(data_dir=tmp_path, _env_file=None, notify_enabled=True)
    assert config_for_character(on, her, environ={}).notify_enabled is True
    her.notify.enabled = False
    assert config_for_character(on, her, environ={}).notify_enabled is False


def test_a_character_notifies_unless_told_otherwise(tmp_path):
    """On by default, like the house switch: a new character rings unless you
    mute her or the node (SPEC §18.4.6)."""
    assert record(tmp_path, "mia").notify.enabled is True


def test_muting_her_doorbell_rebuilds_her(tmp_path):
    """The NotifyChannel is built once, by the channel manager at start — a
    change the runtime cannot see is a switch that does nothing until reboot."""
    from yurios.world.host import _construction_fingerprint

    her = record(tmp_path, "mia")
    before = _construction_fingerprint(her)
    her.notify.enabled = False
    assert _construction_fingerprint(her) != before


def test_her_doorbell_is_not_built_while_the_house_is_muted(tmp_path):
    """With NOTIFY_ENABLED off no channel is built whatever her switch says, so
    flipping it changes nothing the runtime was built with — and a rebuild
    would take her conversation down for a toggle that cannot ring yet."""
    from yurios.world.host import _construction_fingerprint

    her = record(tmp_path, "mia")
    before = _construction_fingerprint(her, house_notify=False)
    her.notify.enabled = False
    assert _construction_fingerprint(her, house_notify=False) == before


def test_muting_her_does_not_stop_her_reaching_out(tmp_path):
    """Off is *delivery* off, not her. The mind loop is untouched, so she still
    decides, still spends the Gate 2 interrupt, and still fills her inbox."""
    her = record(tmp_path, "mia")
    her.notify.enabled = False
    cfg = config_for_character(
        Config(data_dir=tmp_path, _env_file=None, notify_enabled=True),
        her, environ={})
    assert cfg.notify_enabled is False
    assert cfg.mind_enabled is True


def test_the_switchboard_can_mute_one_character(tmp_path, monkeypatch):
    """The gap this closes: notifications were a single `.env` flag, so the only
    answer to "which of them may ring?" was "all of them or none"."""
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    registry.add(record(tmp_path, "mika"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(
        Config(data_dir=tmp_path, _env_file=None, notify_enabled=True), registry)

    with TestClient(app) as client:
        board = {row["id"]: row for row in client.get("/api/characters").json()["characters"]}
        assert board["yuri"]["notify"] == {"enabled": True, "available": True}

        muted = client.patch("/api/characters/mika/controls", json={"notify": False})
        assert muted.status_code == 200
        assert muted.json()["character"]["notify"]["enabled"] is False

        board = {row["id"]: row for row in client.get("/api/characters").json()["characters"]}
        assert board["yuri"]["notify"]["enabled"] is True      # untouched
        assert board["mika"]["notify"]["enabled"] is False

    # …and it survives the process, because it is on her record, not in memory.
    assert CharacterRegistry(tmp_path).require("mika").notify.enabled is False


def test_the_board_says_when_the_house_switch_is_off(tmp_path, monkeypatch):
    """`available` is what stops the toggle being a lie: with NOTIFY_ENABLED off
    the switch saves fine and can never ring, and the panel has to be able to
    say so rather than leaving you to wonder why nothing arrives."""
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(
        Config(data_dir=tmp_path, _env_file=None, notify_enabled=False), registry)

    with TestClient(app) as client:
        (row,) = client.get("/api/characters").json()["characters"]
        assert row["notify"] == {"enabled": True, "available": False}
        settings = client.get("/api/characters/yuri/profile").json()["settings"]
        assert (settings["notify"], settings["notify_available"]) == (True, False)


def test_her_doorbell_stays_settable_with_the_house_muted(tmp_path, monkeypatch):
    """The switchboard never locks her toggle behind the house switch (SPEC
    §18.4.6): her answer is saved and applies once the house rings again. No
    channel is built either way while it is muted, so saving it does not
    rebuild her — from the tile or from the profile form."""
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(
        Config(data_dir=tmp_path, _env_file=None, notify_enabled=False), registry)

    with TestClient(app) as client:
        assert client.get("/api/characters/yuri/health").status_code == 200
        built = app.state.host.runtime("yuri")
        assert built is not None

        muted = client.patch("/api/characters/yuri/controls", json={"notify": False})
        assert muted.status_code == 200
        assert muted.json()["character"]["notify"] == {"enabled": False, "available": False}
        assert app.state.host.runtime("yuri") is built

        saved = client.patch("/api/characters/yuri/profile", json={"notify": True})
        assert saved.status_code == 200
        assert client.get("/api/characters/yuri/profile").json()["settings"]["notify"] is True
        assert app.state.host.runtime("yuri") is built

    assert CharacterRegistry(tmp_path).require("yuri").notify.enabled is True


def test_the_profile_form_saves_her_doorbell(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(
        Config(data_dir=tmp_path, _env_file=None, notify_enabled=True), registry)

    with TestClient(app) as client:
        saved = client.patch("/api/characters/yuri/profile", json={"notify": False})
        assert saved.status_code == 200
        assert saved.json()["character"]["notify"]["enabled"] is False
        assert client.get("/api/characters/yuri/profile").json()["settings"]["notify"] is False


async def test_starting_a_character_does_not_freeze_the_rest_of_the_node(
        tmp_path, monkeypatch):
    """A host is one process holding every character on the node, so building
    one of them cannot be something the others wait *behind*.

    Building a character is not a quick object graph. With LMSTUDIO_PRELOAD
    on, which is the default, it waits on LM Studio seating her chat model:
    roughly a minute for a cold 6 GB file. The embedding model that indexes
    her memory is a cold torch load too, but that one is kicked off-thread
    and does not hold the rest of the start. Run the LM Studio wait inline
    on the event loop, that is a minute in which this process answers nothing —
    not the switchboard that asked for the start, not the SSE stream in
    somebody else's room, not the voice socket of a character who was
    mid-sentence.

    So: a start that blocks for a beat, and a heartbeat coroutine that has to
    keep beating through it.
    """
    import asyncio
    import time

    def slow_character_app(cfg, **kwargs):
        time.sleep(0.25)                   # what the embedder and LM Studio are
        return fake_character_app(cfg, **kwargs)

    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri"))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", slow_character_app)
    host = CharacterHost(Config(data_dir=tmp_path, _env_file=None), registry)

    beats = 0

    async def heartbeat():
        nonlocal beats
        while True:
            await asyncio.sleep(0.005)
            beats += 1

    pulse = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)                 # let it take its first beat
    await host.start("yuri")
    pulse.cancel()

    assert host.runtime("yuri") is not None and host.runtime("yuri").started
    assert beats > 5, (
        f"the event loop took {beats} beats during a 0.25 s start — a character "
        "is being built inline, and every other room on this node is holding")


@pytest.mark.parametrize("profile", [
    {"enabled": False},
    {"enabled": False, "voice": "another-voice"},
])
def test_disabling_a_running_character_stops_her(tmp_path, monkeypatch, profile):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)

    with TestClient(app) as client:
        response = client.patch("/api/characters/yuri/profile", json=profile)
        assert response.status_code == 200
        assert response.json()["character"]["enabled"] is False
        assert app.state.host.runtime("yuri") is None
        assert client.get("/api/characters/yuri/health").status_code == 404


def test_failed_control_save_does_not_leave_an_unsaved_switch(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, enabled=False))
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)

    with TestClient(app) as client:
        monkeypatch.setattr(registry, "save", lambda: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            client.patch("/api/characters/yuri/controls", json={"hands": False})
        assert registry.require("yuri").loops.hands is True
        assert CharacterRegistry(tmp_path).require("yuri").loops.hands is True


async def test_clone_copies_a_quiet_tree_without_freezing_other_rooms(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)
    host = app.state.host
    await host.start("yuri")

    from yurios.characters import clone as clone_module
    original_copy = clone_module.shutil.copytree
    copying = threading.Event()
    release = threading.Event()

    def held_copy(*args, **kwargs):
        copying.set()
        if not release.wait(3):
            raise AssertionError("copy was never released")
        return original_copy(*args, **kwargs)

    monkeypatch.setattr(clone_module.shutil, "copytree", held_copy)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="http://localhost") as client:
            request = asyncio.create_task(client.post(
                "/api/characters/yuri/clone", json={"name": "Yuri copy"}))
            await asyncio.wait_for(asyncio.to_thread(copying.wait), 2)
            await asyncio.wait_for(asyncio.sleep(0.01), 1)
            assert not request.done(), "copy must leave the event loop free"
            assert host.runtime("yuri") is None, "the copied tree must be quiet"
            with pytest.raises(RuntimeError, match="being cloned"):
                await host.start("yuri")
            racing = await client.post("/api/characters/yuri/start")
            assert racing.status_code == 409, "a clone in progress is a conflict"
            release.set()
            response = await asyncio.wait_for(request, 5)
            assert response.status_code == 201
            assert host.runtime("yuri") is not None
            assert host.runtime(response.json()["character"]["id"]) is not None
    finally:
        release.set()
        await host.stop_all()


async def test_failed_clone_restarts_its_source(tmp_path, monkeypatch):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path))
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)
    host = app.state.host
    await host.start("yuri")

    from yurios.characters import clone as clone_module

    def fail_copy(*_args, **_kwargs):
        assert host.runtime("yuri") is None
        raise OSError("copy failed")

    monkeypatch.setattr(clone_module.shutil, "copytree", fail_copy)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="http://localhost") as client:
            response = await client.post("/api/characters/yuri/clone",
                                         json={"name": "Copy"})
        assert response.status_code == 400
        assert host.runtime("yuri") is not None
        assert len(registry) == 1
    finally:
        await host.stop_all()


async def test_a_source_that_fails_to_restart_does_not_undo_its_clone(tmp_path,
                                                                     monkeypatch):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path))
    builds = 0

    def restart_fails(cfg, **kwargs):
        nonlocal builds
        builds += 1
        if builds == 2:                # the source, coming back after the copy
            raise RuntimeError("LM Studio unavailable")
        return fake_character_app(cfg, **kwargs)

    monkeypatch.setattr("yurios.world.host.hosting.create_app", restart_fails)
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), registry)
    host = app.state.host
    await host.start("yuri")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="http://localhost") as client:
            response = await client.post("/api/characters/yuri/clone",
                                         json={"name": "Copy"})
        assert response.status_code == 201
        body = response.json()
        assert body["source_error"] == "LM Studio unavailable"
        assert body["started"] is True
        assert host.runtime("yuri") is None
        assert host.runtime(body["character"]["id"]) is not None
        assert len(registry) == 2
    finally:
        await host.stop_all()


async def test_a_cancelled_turn_finishes_its_post_turn_writes(tmp_path, monkeypatch):
    """Stop cancels a turn; it must not strand a worker mid-write with the Vault
    lock released, because the lock is what Stop waits on before it closes her
    memory index (SPEC §29.5)."""
    from yurios.app.memory.store import Record
    from yurios.app.routes import chat as pipeline

    writing, release, written = threading.Event(), threading.Event(), threading.Event()

    def slow_write():
        writing.set()
        release.wait(3)
        written.set()

    class Store:
        async def remember(self, _record):
            await asyncio.to_thread(slow_write)

    commits = []
    monkeypatch.setattr(pipeline.vaultgit, "commit",
                        lambda *args, **kwargs: commits.append(args))
    state = SimpleNamespace(vault_lock=asyncio.Lock(), store=Store(), utility=None,
                            cfg=SimpleNamespace(vault_dir=tmp_path))
    turn = asyncio.create_task(pipeline.post_turn(
        state, Record("s" * 32, 0, "hello", "hi"), "s" * 32, 1))
    await asyncio.wait_for(asyncio.to_thread(writing.wait), 2)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert state.vault_lock.locked(), "the lock went while the worker still writes"

    release.set()
    async with state.vault_lock:       # what Runtime.stop_async waits on
        assert written.is_set()
        assert commits, "the pipeline's commit ran"


@pytest.mark.parametrize("client_id", [None, "browser-1"])
async def test_stopping_a_character_cancels_and_drains_chat(tmp_path, monkeypatch,
                                                           client_id):
    class SlowBrain(FakeBrain):
        def __init__(self):
            super().__init__()
            self.entered = asyncio.Event()
            self.resume = asyncio.Event()

        async def stream_reply(self, session_id, text, image=None):
            self.entered.set()
            await self.resume.wait()
            yield "a reply after shutdown"

    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path, autostart=False)
    item.loops.mind = False
    registry.add(item)
    brain = SlowBrain()
    monkeypatch.setattr(
        "yurios.world.host.hosting.create_app",
        lambda cfg, **kwargs: create_character_app(cfg, brain=brain, **kwargs))
    app = create_host_app(Config(
        data_dir=tmp_path, _env_file=None, tools_backend="off", selfie_backend="off",
        search_backend="off", mind_enabled=False, notify_enabled=False,
        chat_image_input="off", telegram_bot_token="", telegram_chat_id=""), registry)
    host = app.state.host
    await host.start("yuri")
    rt = host.runtime("yuri")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://localhost") as client:
        body = {"text": "Hello there"}
        if client_id:
            body["client_id"] = client_id
        request = asyncio.create_task(client.post("/api/characters/yuri/chat", json=body))
        await asyncio.wait_for(brain.entered.wait(), 5)
        stopped = await asyncio.wait_for(client.post("/api/characters/yuri/stop"), 5)
        assert stopped.status_code == 200
        assert request.done(), "stop must wait for the active request to end"
        response = await request
        assert response.status_code == 503, "a Stop is not a crash"
        brain.resume.set()
        await asyncio.sleep(0)
        assert brain.persisted is None
        assert not any(row.get("role") == "assistant" for row in rt.chatlog.entries())


async def test_stop_finishes_a_turn_whose_reply_is_already_posted(tmp_path, monkeypatch):
    """Past her reply the turn is in the transcript: Stop waits for its commit
    and the request gets its 200, rather than an error for a turn that happened."""
    class SlowPersist(FakeBrain):
        def __init__(self):
            super().__init__()
            self.persisting = asyncio.Event()
            self.release = asyncio.Event()

        async def persist(self, session_id, user_text, reply):
            self.persisting.set()
            await self.release.wait()
            return await super().persist(session_id, user_text, reply)

    registry = CharacterRegistry(tmp_path)
    item = record(tmp_path, autostart=False)
    item.loops.mind = False
    registry.add(item)
    brain = SlowPersist()
    monkeypatch.setattr(
        "yurios.world.host.hosting.create_app",
        lambda cfg, **kwargs: create_character_app(cfg, brain=brain, **kwargs))
    app = create_host_app(Config(
        data_dir=tmp_path, _env_file=None, tools_backend="off", selfie_backend="off",
        search_backend="off", mind_enabled=False, notify_enabled=False,
        chat_image_input="off", telegram_bot_token="", telegram_chat_id=""), registry)
    host = app.state.host
    await host.start("yuri")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://localhost") as client:
        request = asyncio.create_task(client.post(
            "/api/characters/yuri/chat", json={"text": "Hello there", "client_id": "b-1"}))
        await asyncio.wait_for(brain.persisting.wait(), 5)
        stop = asyncio.create_task(client.post("/api/characters/yuri/stop"))
        await asyncio.sleep(0.05)
        assert not stop.done(), "stop must wait for the committing turn"
        brain.release.set()
        assert (await asyncio.wait_for(stop, 5)).status_code == 200
        response = await asyncio.wait_for(request, 5)
        assert response.status_code == 200
        assert response.json()["message"]["role"] == "assistant"
        assert brain.persisted is not None
