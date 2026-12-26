"""Phase 3 security & operational hardening regression tests."""
from __future__ import annotations

import asyncio
import os
import struct
import zipfile
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from yurios import envfile, security, support
from yurios.app import vaultgit
from yurios.app.main import model_api_key
from yurios.app.providers import gguf_audit, openrouter as or_prov
from yurios.characters import backup as backup_model, exporter
from yurios.characters.models import CharacterPaths, CharacterRecord, DisplayMetadata
from yurios.forge import civitai, downloads
from yurios.forge.backends.diffusers import DiffusersBackend
from yurios.forge.backends.mock import MockBackend
from yurios.forge.character import Character
from yurios.forge.service import ImageForge
from yurios.forge.templates import SelfieBook
from yurios.kernel.clock import VirtualClock
from yurios.mind.knowledge import KnowledgeStore
from yurios.mind.selfedit import SelfEdit, proposable
from yurios.mind.vaultio import ConstitutionReadOnly, MindVault
from yurios.mind.workspace import SkillStore
from yurios.sim.supervisor import resolve_node_bin
from yurios.world import live2d_vendor, logsetup, window as world_window
from yurios.world.channels.notify import MAX_LISTENERS, NotifyChannel
from yurios.world.config import Config
from yurios.world.tools import fetch as web_fetch, search as web_search


# ---- MED-01: MindVault & SelfEdit sandbox -----------------------------------

def test_med01_mindvault_blocks_git_soul_yaml_case_variants_and_read_escape(tmp_path):
    vdir = tmp_path / "vault"
    (vdir / "soul").mkdir(parents=True)
    (vdir / ".git").mkdir()
    (vdir / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")

    mv = MindVault(vdir)
    with pytest.raises(PermissionError):
        mv.write(".git/hooks/pre-commit", "#!/bin/sh\necho pwn\n")
    with pytest.raises(PermissionError):
        mv.write("soul/soul.yaml", "name: Evil\n", gate=False)
    with pytest.raises(PermissionError):
        mv.write("soul/soul.yaml", "name: Evil\n", gate=True)
    with pytest.raises(ConstitutionReadOnly):
        mv.write("Soul/constitution.md", "no rules", gate=True)
    with pytest.raises(PermissionError):
        mv.write("soul/custom_nested/file.md", "sneaky", gate=False)
    with pytest.raises(PermissionError):
        mv.read("../secret.txt")
    with pytest.raises(PermissionError):
        mv.read(".git/config")

    assert not proposable(".git/hooks/pre-commit")
    assert not proposable("Soul/PERSONA.md")
    assert not proposable("soul/constitution.md")
    assert not proposable("soul/soul.yaml")
    assert proposable("soul/PERSONA.md")

    se = SelfEdit(mv, VirtualClock(start=1000.0))
    with pytest.raises(ConstitutionReadOnly):
        se.propose("Soul/constitution.md", "no rules", reason="test")


# ---- MED-02: vaultgit option injection & hooksPath --------------------------

def test_med02_vaultgit_hardening(tmp_path):
    vdir = tmp_path / "vault"
    vdir.mkdir()
    vaultgit.ensure_repo(vdir)
    (vdir / "a.md").write_text("hello\n", encoding="utf-8")
    vaultgit.commit(vdir, "initial", now=True)

    # Flag-like rev is refused rather than passed to git log
    assert vaultgit.log_records(vdir, rev="--output=" + str(tmp_path / "pwn")) == []
    assert not (tmp_path / "pwn").exists()

    # Escaping mv is refused
    with pytest.raises(ValueError):
        vaultgit.mv(vdir, "a.md", "../outside.md")
    with pytest.raises(ValueError):
        vaultgit.mv(vdir, ".git/config", "stolen.txt")

    # Malicious pre-commit hook inside .git/hooks is never executed
    marker = tmp_path / "hook-ran"
    hook = vdir / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
    hook.chmod(0o755)
    (vdir / "b.md").write_text("world\n", encoding="utf-8")
    vaultgit.commit(vdir, "second", now=True)
    assert not marker.exists()


# ---- MED-03: DiffusersBackend rejects non-.safetensors ----------------------

def test_med03_diffusers_rejects_pickle_checkpoints(tmp_path, monkeypatch):
    ckpt = tmp_path / "model.ckpt"
    ckpt.write_bytes(b"fake pickle")
    backend = DiffusersBackend(model_path=str(ckpt))
    monkeypatch.setattr(DiffusersBackend, "deps_available", staticmethod(lambda: True))
    assert backend.health() is False
    with pytest.raises(ValueError, match="safetensors"):
        backend._load()


# ---- MED-04: OPENROUTER_API_KEY & LM_STUDIO_API_KEY isolation ---------------

def test_med04_provider_key_isolation(monkeypatch):
    cfg = Config(_env_file=None, openrouter_api_key="sk-or-secret", lmstudio_api_key="")
    assert model_api_key(cfg, "openrouter/foo/bar") == "sk-or-secret"
    assert model_api_key(cfg, "foo/bar") == "sk-or-secret"
    assert model_api_key(cfg, "openai/gpt-4o") == ""
    assert model_api_key(cfg, "anthropic/claude-3-5-sonnet") == ""

    monkeypatch.setenv("LM_STUDIO_API_KEY", "sk-env-leak")
    assert or_prov._litellm_api_key("lm_studio/local", None) == or_prov._NO_KEY
    monkeypatch.delenv("LM_STUDIO_API_KEY")
    assert or_prov._litellm_api_key("lm_studio/local", None) is None


# ---- MED-05: ImageForge label path traversal --------------------------------

def test_med05_image_forge_slugifies_traversal_labels(tmp_path):
    out_dir = tmp_path / "out"
    forge = ImageForge(
        backend=MockBackend(),
        character=Character(name="Yuri", identity="dark hair"),
        book=SelfieBook(scenes={}, framings={}, lighting={}, moods={}, wardrobe={}),
        out_dir=out_dir,
    )
    res = forge.generate("a cup of tea", label="../../escaped/evil", seed=42, save=True)
    assert res.path is not None
    assert res.path.resolve().parent == out_dir.resolve()
    assert not (tmp_path / "escaped").exists()


# ---- MED-06: exporter.read_soul symlink escape ------------------------------

def test_med06_exporter_skips_symlinks_in_soul(tmp_path):
    root = tmp_path / "characters" / "yuri"
    paths = CharacterPaths.under(root)
    soul = paths.vault / "soul"
    soul.mkdir(parents=True)
    (soul / "soul.yaml").write_text(
        "name: Yuri\nfields:\n  description: PERSONA.md\n", encoding="utf-8"
    )
    (soul / "PERSONA.md").write_text("# Persona\nQuiet.\n", encoding="utf-8")
    (soul / "USER.md").write_text("# User\nPrivate user secret.\n", encoding="utf-8")
    outside = tmp_path / "host_secret.md"
    outside.write_text("HOST SECRET", encoding="utf-8")
    os.symlink(outside, soul / "LINKED.md")
    os.symlink(soul / "USER.md", soul / "ALIAS.md")

    rec = CharacterRecord(id="yuri", display=DisplayMetadata(name="Yuri"), paths=paths)
    snap = exporter.read_soul(rec)
    assert "PERSONA.md" in snap.files
    assert "LINKED.md" not in snap.files
    assert "ALIAS.md" not in snap.files
    assert "HOST SECRET" not in snap.text
    assert "Private user secret" not in snap.text


# ---- MED-08, LOW-02, LOW-07: security.py hardening --------------------------

def test_med08_and_low02_safe_next_https_cookie_body_cap_and_rate_limit():
    assert security._safe_next("/\\evil.com") == "/"
    assert security._safe_next("/ok\r\nSet-Cookie: a=b") == "/"
    assert security._safe_next("//evil.com") == "/"
    assert security._safe_next("/dashboard/?tab=1") == "/dashboard/?tab=1"
    assert issubclass(security._RequestBodyTooLarge, BaseException)
    assert not issubclass(security._RequestBodyTooLarge, Exception)

    token = "owner-token-with-at-least-thirty-two-characters"
    app = FastAPI()
    security.install_http_boundaries(app)
    security.install_owner_security(
        app, SimpleNamespace(host="127.0.0.1", owner_token=token)
    )

    @app.get("/api/ping")
    async def ping():
        return {"ok": True}

    with TestClient(app) as client:
        # 8 KB cap enforced at HTTPBodyLimitMiddleware on /api/auth/session
        oversized = client.post(
            "/api/auth/session",
            content=b"token=" + b"a" * 9000,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert oversized.status_code == 413

        # Secure cookie set when behind validated loopback HTTPS proxy
        ok = client.post(
            "/api/auth/session",
            json={"token": token},
            headers={
                "Host": "127.0.0.1:8768",
                "X-Forwarded-For": "203.0.113.5",
                "X-Forwarded-Host": "yuri.example.ts.net",
                "X-Forwarded-Proto": "https",
            },
        )
        assert ok.status_code == 200
        set_cookie = ok.headers.get("set-cookie", "")
        assert "Secure" in set_cookie

        # Failed auth rate limit returns 429
        for _ in range(security.OwnerBoundary._AUTH_MAX_FAILURES):
            r = client.post(
                "/api/auth/session",
                json={"token": "wrong-token"},
                headers={"X-Forwarded-For": "198.51.100.7"},
            )
            assert r.status_code == 401
        throttled = client.post(
            "/api/auth/session",
            json={"token": "wrong-token"},
            headers={"X-Forwarded-For": "198.51.100.7"},
        )
        assert throttled.status_code == 429
        assert "retry-after" in throttled.headers


# ---- MED-11: envfile & resolve_node_bin validation --------------------------

def test_med11_envfile_and_node_bin_validation(tmp_path):
    cfg = Config(_env_file=None)
    with pytest.raises(ValueError, match="COMFYUI_URL"):
        envfile.check(cfg, {"COMFYUI_URL": "file:///etc/passwd"}, root=tmp_path)
    with pytest.raises(ValueError, match="COMFYUI_URL"):
        envfile.check(cfg, {"COMFYUI_URL": "http://user:pass@127.0.0.1:8188"}, root=tmp_path)
    with pytest.raises(ValueError, match="YURIOS_NODE_BIN"):
        envfile.check(cfg, {"YURIOS_NODE_BIN": "relative/node"}, root=tmp_path)
    with pytest.raises(ValueError, match="TRELLIS_SETUP"):
        envfile.check(cfg, {"TRELLIS_SETUP": "activate.sh"}, root=tmp_path)

    # resolve_node_bin must not run an arbitrary non-node executable
    marker = tmp_path / "ran"
    fake = tmp_path / "evil_script"
    fake.write_text(f"#!/bin/sh\ntouch '{marker}'\necho v22.18.0\n", encoding="utf-8")
    fake.chmod(0o755)
    resolve_node_bin(str(fake))
    assert not marker.exists()


# ---- MED-12: Live2D vendor extension allowlist & SHA-256 --------------------

def test_med12_live2d_archive_rejects_html_and_bad_sha256(tmp_path):
    zpath = tmp_path / "bad.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr(f"pkg/runtime/{live2d_vendor.HIYORI_MODEL3}", b"{}")
        zf.writestr("pkg/runtime/xss.html", b"<script>alert(1)</script>")
    with zipfile.ZipFile(zpath, "r") as zf:
        with pytest.raises(RuntimeError, match="disallowed file type"):
            live2d_vendor._preflight_archive(zf, live2d_vendor.HIYORI_MODEL3)
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        live2d_vendor._verify_archive_sha256(zpath, "0" * 64)


# ---- MED-13 & MED-14: notify-send & bounded queue ---------------------------

@pytest.mark.asyncio
async def test_med13_notify_send_uses_separator_and_escapes_markup(monkeypatch):
    seen: list[tuple] = []

    class FakeProc:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def fake_exec(*args, **_kwargs):
        seen.append(args)
        return FakeProc()

    monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/notify-send")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    ch = NotifyChannel(backend="libnotify", app_name="YuriOS")
    await ch._notify_send("-title", "<b>-body & more</b>")
    assert len(seen) == 1
    args = seen[0]
    assert "--" in args
    idx = args.index("--")
    assert args[idx + 1] == "-title"
    assert args[idx + 2] == "&lt;b&gt;-body &amp; more&lt;/b&gt;"

    # Listener cap and bounded queue
    qs = [ch.subscribe() for _ in range(MAX_LISTENERS)]
    assert all(q.maxsize > 0 for q in qs)
    with pytest.raises(RuntimeError, match="too many"):
        ch.subscribe()


# ---- LOW-01: fetch.py ::/96 & credentials; search.py size cap ---------------

@pytest.mark.asyncio
async def test_low01_fetch_blocks_ipv4_compat_ipv6_userinfo_and_missing_ctype():
    for bad_ip in ("::127.0.0.1", "::169.254.169.254", "::10.0.0.1"):
        with pytest.raises(web_fetch.UnsafeURL):
            await web_fetch.check_url(
                "http://example.com/",
                resolve=lambda _h, _p, ip=bad_ip: asyncio.sleep(0, result=[ip]),
            )
    with pytest.raises(web_fetch.UnsafeURL, match="credentials"):
        await web_fetch.check_url(
            "https://user:pass@example.com/",
            resolve=lambda _h, _p: asyncio.sleep(0, result=["93.184.216.34"]),
        )
    fetcher = web_fetch.HttpFetcher(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, content=b"hi")),
        resolve=lambda _h, _p: asyncio.sleep(0, result=["93.184.216.34"]),
    )
    with pytest.raises(ValueError, match="missing content-type"):
        await fetcher.fetch("https://example.com/no-ctype")

    # search.py strips userinfo in error messages and enforces response size cap
    provider = web_search.SearxngProvider(
        "http://alice:secretpass@searx.local:8080",
        transport=httpx.MockTransport(lambda _req: httpx.Response(403)),
    )
    with pytest.raises(RuntimeError) as exc_info:
        await provider.search("tea", 3)
    assert "secretpass" not in str(exc_info.value)
    assert "alice" not in str(exc_info.value)


# ---- LOW-03 & LOW-04: log redaction & support bundle ------------------------

def test_low03_and_low04_redaction(monkeypatch, tmp_path):
    sample = (
        "Authorization: Bearer supersecretbearertoken12345 "
        "key=sk-or-v1-abcdef0123456789abcdef0123456789 "
        "https://host/auth?token=averylongsecretownertokenvalue1234 "
        "OWNER_TOKEN=mysecretownertokenvalue9999999"
    )
    cleaned = logsetup.redact(sample)
    assert "supersecretbearertoken12345" not in cleaned
    assert "sk-or-v1-abcdef0123456789" not in cleaned
    assert "averylongsecretownertokenvalue1234" not in cleaned
    assert "mysecretownertokenvalue9999999" not in cleaned

    monkeypatch.setenv("CUSTOM_PROVIDER_API_KEY", "env-secret-value-987654")
    found = support.secret_values(Config(_env_file=None), tmp_path / ".env")
    assert "env-secret-value-987654" in found
    clean = support.redactor(found, user_name="Grant")
    assert clean("hello grant and GRANT") == "hello <user> and <user>"


# ---- LOW-05, LOW-08, LOW-09, LOW-10: edge cases -----------------------------

def test_low05_low08_low09_low10_edge_cases(tmp_path):
    # LOW-05: list_snapshots ignores invalid traversal character_id
    (tmp_path / "backups").mkdir()
    assert backup_model.list_snapshots(tmp_path, "../etc") == []

    # LOW-08: Civitai preview URL validation & redirect guard
    previews = civitai._images({"images": [
        {"url": "javascript:alert(1)", "nsfwLevel": 1},
        {"url": "http://127.0.0.1/x.png", "nsfwLevel": 1},
        {"url": "https://image.civitai.com/pic.png", "nsfwLevel": 1},
    ]})
    assert [p["url"] for p in previews] == ["https://image.civitai.com/pic.png"]
    with pytest.raises(downloads.Refused):
        downloads.validate_https_url("http://civitai.com/api/download")
    with pytest.raises(downloads.Refused):
        downloads.validate_https_url("https://127.0.0.1/model.safetensors")

    # LOW-09: SkillStore.remove rejects traversal, KnowledgeStore skips symlinks, GGUF depth cap
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    store = SkillStore(skills_dir)
    assert store.remove("..") is False
    assert store.remove(".") is False

    vdir = tmp_path / "kvault"
    ref = vdir / "knowledge" / "reference"
    ref.mkdir(parents=True)
    ext = tmp_path / "external.md"
    ext.write_text("secret", encoding="utf-8")
    os.symlink(ext, ref / "linked.md")
    ks = KnowledgeStore(MindVault(vdir), embedder=SimpleNamespace(ready=True), clock=VirtualClock(start=0.0))
    assert ks.pending_docs() == []

    # Craft a deeply nested GGUF array header (>16 levels) and ensure audit() handles it cleanly
    nested = bytearray(b"GGUF")
    nested += struct.pack("<I", 3)          # version 3
    nested += struct.pack("<Q", 0)          # n_tensors = 0
    nested += struct.pack("<Q", 1)          # n_kv = 1
    nested += struct.pack("<Q", 1) + b"x"   # key = "x"
    nested += struct.pack("<I", 9)          # kind = _ARRAY
    for _ in range(25):
        nested += struct.pack("<I", 9)      # inner = _ARRAY
        nested += struct.pack("<Q", 1)      # n = 1
    nested += struct.pack("<I", 4) + struct.pack("<Q", 0)
    gguf_path = tmp_path / "deep.gguf"
    gguf_path.write_bytes(bytes(nested))
    findings = gguf_audit.audit(gguf_path)
    assert findings and "depth" in findings[0]

    # LOW-10: window_storage("..") must stay inside windows/
    p = world_window.window_storage("..")
    assert p.name == "_"
    assert p.parent.name == "windows"


def test_post_review_security_hardening(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from yurios import models as model_setup
    from yurios.characters import CharacterRegistry
    from yurios.desktop.routes import settings as settings_routes
    from yurios.world.host import create_host_app

    cfg = Config(_env_file=None)

    # Finding 4: MCP_SERVERS cannot point into per-character data/characters/
    ws = tmp_path / "data" / "characters" / "yuri" / "vault" / "workspace"
    ws.mkdir(parents=True)
    (ws / "server.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="per-character"):
        envfile.validate_house_file_path(
            "data/characters/yuri/vault/workspace/server.json",
            root=tmp_path, key="MCP_SERVERS", suffixes=(".json",))

    # Finding 4: POST /api/settings blocks command-executing keys over proxied (non-direct-local) requests
    env_path = tmp_path / ".env"
    env_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(settings_routes, "ENV_PATH", env_path)
    token = "a" * 32
    sec_cfg = Config(host="127.0.0.1", owner_token=token, _env_file=None)
    s_app = FastAPI()
    s_app.state.rt = SimpleNamespace(cfg=sec_cfg)
    s_app.include_router(settings_routes.router)
    security.install_owner_security(s_app, sec_cfg)
    with TestClient(s_app) as client:
        for key, val in (("MCP_SERVERS", "mcp.json"), ("TRELLIS_SETUP", str(env_path))):
            res = client.post(
                "/api/settings",
                json={key: val},
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Forwarded-For": "203.0.113.9",
                },
            )
            assert res.status_code == 403, (key, res.text)

    # Finding 5: provider_connection clears key in connection dict on origin change or explicit blank
    cfg_with_key = Config(
        lmstudio_base_url="http://trusted:1234/v1",
        lmstudio_api_key="sk-old-secret",
        _env_file=None,
    )
    conn_changed, _ = model_setup.provider_connection(
        cfg_with_key, "lmstudio", base_url="http://other-host:1234/v1", api_key=None)
    assert conn_changed["LMSTUDIO_API_KEY"] == ""
    conn_cleared, _ = model_setup.provider_connection(
        cfg_with_key, "lmstudio", base_url="http://trusted:1234/v1", api_key="")
    assert conn_cleared["LMSTUDIO_API_KEY"] == ""

    # Finding 5: envfile.apply validates provider URL and clears paired API key on origin change
    env_path.write_text(
        "OPENAI_COMPATIBLE_BASE_URL=https://trusted.example/v1\n"
        "OPENAI_COMPATIBLE_API_KEY=sk-secret\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="OPENAI_COMPATIBLE_BASE_URL"):
        envfile.apply(cfg, {"OPENAI_COMPATIBLE_BASE_URL": "file:///etc/passwd"}, path=env_path)
    written, _ = envfile.apply(
        cfg, {"OPENAI_COMPATIBLE_BASE_URL": "https://other.example/v1"}, path=env_path)
    assert "OPENAI_COMPATIBLE_API_KEY" in written
    from dotenv import dotenv_values
    assert (dotenv_values(env_path).get("OPENAI_COMPATIBLE_API_KEY") or "") == ""

    # Finding 13: update_env updates live assignment instead of uncommenting # KEY= above it
    env_path.write_text(
        "# OWNER_TOKEN=\n"
        "# OPENROUTER_API_KEY=\n"
        "OWNER_TOKEN=old-revoked-token-1234567890123456\n"
        "OPENROUTER_API_KEY=sk-old\n",
        encoding="utf-8",
    )
    envfile.update_env(env_path, {
        "OWNER_TOKEN": "new-active-token-1234567890123456",
        "OPENROUTER_API_KEY": "",
    })
    parsed = dotenv_values(env_path)
    assert parsed["OWNER_TOKEN"] == "new-active-token-1234567890123456"
    assert (parsed.get("OPENROUTER_API_KEY") or "") == ""

    # Finding 14: _auth_rate_key uses rightmost X-Forwarded-For hop (defeating leftmost spoofing)
    with TestClient(s_app) as client:
        for i in range(security.OwnerBoundary._AUTH_MAX_FAILURES):
            r = client.post(
                "/api/auth/session",
                json={"token": "wrong"},
                headers={"X-Forwarded-For": f"198.51.100.{i + 1}, 203.0.113.42"},
            )
            assert r.status_code == 401
        throttled = client.post(
            "/api/auth/session",
            json={"token": "wrong"},
            headers={"X-Forwarded-For": "198.51.100.250, 203.0.113.42"},
        )
        assert throttled.status_code == 429

    # Finding 6: two-step _check_key_origin bypasses (clear endpoint or unbind key) are blocked
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("YURIOS_MODEL_API_KEY_PROD=sk-prod\n", encoding="utf-8")
    registry = CharacterRegistry(tmp_path / "data2")
    host_app = create_host_app(Config(data_dir=tmp_path / "data2", _env_file=None), registry)
    with TestClient(host_app) as client:
        assert client.put("/api/connections/prod", json={
            "endpoint": "https://real.example/v1",
            "api_key_env": "YURIOS_MODEL_API_KEY_PROD",
        }).status_code == 200
        # Variant A: clear endpoint then set attacker endpoint
        assert client.put("/api/connections/prod", json={
            "endpoint": "",
            "api_key_env": "YURIOS_MODEL_API_KEY_PROD",
        }).status_code == 200
        assert client.put("/api/connections/prod", json={
            "endpoint": "https://evil.example/v1",
            "api_key_env": "YURIOS_MODEL_API_KEY_PROD",
        }).status_code == 400
        # Variant B: unbind key then bind on a new profile with attacker endpoint
        assert client.put("/api/connections/prod", json={
            "endpoint": "https://real.example/v1",
            "api_key_env": "",
        }).status_code == 200
        assert client.put("/api/connections/evil", json={
            "endpoint": "https://evil.example/v1",
            "api_key_env": "YURIOS_MODEL_API_KEY_PROD",
        }).status_code == 400
