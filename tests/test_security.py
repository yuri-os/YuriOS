from __future__ import annotations

import json

import pytest
from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient
from fastapi.responses import StreamingResponse
from starlette.websockets import WebSocketDisconnect
from types import SimpleNamespace

from yurios.desktop.routes import settings as settings_panel
from yurios.app.providers.admission import InferenceBusy
from yurios.security import (
    COOKIE_NAME, boundary_for, decode_bounded_base64, install_http_boundaries,
    install_owner_security,
)
from yurios.world.config import Config


TOKEN = "owner-token-with-at-least-thirty-two-characters"


def test_owner_form_keeps_its_origin_and_still_rejects_a_null_one():
    """Safari and Chromium submit `Origin: null` for a form on a page served
    with `Referrer-Policy: no-referrer`, and the boundary rejected the owner's
    own login as a cross-site post. Same-origin keeps the form usable while
    still withholding referrers from other sites."""
    with TestClient(secured_app()) as client:
        page = client.get("/auth")
        assert page.headers["referrer-policy"] == "same-origin"
        assert client.post("/api/auth/session", data={"token": TOKEN},
                           headers={"Origin": "null"}).status_code == 403
        accepted = client.post("/api/auth/session", data={"token": TOKEN},
                               headers={"Origin": "http://testserver"},
                               follow_redirects=False)
        assert accepted.status_code == 303


def secured_app(*, host: str = "0.0.0.0", token: str = TOKEN) -> FastAPI:
    app = FastAPI()
    install_owner_security(
        app, Config(_env_file=None, host=host, owner_token=token))

    @app.get("/api/private")
    async def private():
        return {"ok": True}

    @app.get("/")
    async def root():
        return {"page": True}

    @app.websocket("/ws/private")
    async def private_ws(ws: WebSocket):
        await ws.accept()
        await ws.send_json({"ok": True})
        await ws.close()

    return app


def test_non_loopback_bind_requires_strong_owner_token():
    for token in ("", "too-short"):
        try:
            secured_app(token=token)
        except ValueError as exc:
            assert "OWNER_TOKEN" in str(exc)
        else:
            raise AssertionError("unsafe non-loopback configuration was accepted")


def test_remote_http_accepts_bearer_and_rejects_unauthenticated_requests():
    with TestClient(secured_app(), client=("192.0.2.4", 5000)) as client:
        denied = client.get("/api/private")
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"] == "Bearer"
        assert client.get("/", headers={"Accept": "text/html"},
                          follow_redirects=False).headers["location"].startswith("/auth?")
        assert client.get("/api/private",
                          headers={"Authorization": f"Bearer {TOKEN}"}).json() == {"ok": True}


def test_remote_browser_login_sets_httponly_session_for_http_and_websocket():
    with TestClient(secured_app(), client=("192.0.2.4", 5000)) as client:
        response = client.post("/api/auth/session", data={"token": TOKEN, "next": "/"},
                               follow_redirects=False)
        assert response.status_code == 303
        cookie = response.headers["set-cookie"]
        assert "HttpOnly" in cookie and TOKEN not in cookie
        # Lax, not Strict: the phone arrives on a navigation the camera app
        # started, and a Strict cookie would sit out the 303 that follows.
        assert "SameSite=lax" in cookie
        # And it outlives the browser, so pairing is a thing you do once.
        assert "Max-Age=" in cookie
        assert client.get("/api/private").status_code == 200
        with client.websocket_connect("/ws/private") as ws:
            assert ws.receive_json() == {"ok": True}


def test_cross_site_origins_are_rejected_in_remote_and_loopback_modes():
    with TestClient(secured_app(), client=("192.0.2.4", 5000)) as remote:
        response = remote.get(
            "/api/private",
            headers={"Authorization": f"Bearer {TOKEN}", "Origin": "https://evil.example"})
        assert response.status_code == 403
        try:
            with remote.websocket_connect(
                    "/ws/private", headers={"Authorization": f"Bearer {TOKEN}",
                                             "Origin": "https://evil.example"}):
                pass
        except WebSocketDisconnect as exc:
            assert exc.code == 4403
        else:
            raise AssertionError("cross-site WebSocket was accepted")

    with TestClient(secured_app(host="127.0.0.1", token=""),
                    base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5000)) as local:
        assert local.get("/api/private").status_code == 200
        assert local.get("/api/private", headers={
            "Origin": "http://attacker.example"}).status_code == 403


def test_loopback_bind_refuses_a_rebound_hostname_that_sends_no_origin():
    """DNS rebinding (SPEC §11.1): a page whose own name now resolves to
    127.0.0.1 makes same-origin GETs, which carry no Origin — so the Host header
    is the only thing that still says whose page this is."""
    with TestClient(secured_app(host="127.0.0.1", token=""),
                    client=("127.0.0.1", 5000)) as local:
        for host in ("127.0.0.1:8768", "localhost:8768", "[::1]:8768"):
            assert local.get("/api/private",
                             headers={"Host": host}).status_code == 200
        assert local.get("/api/private", headers={
            "Host": "attacker.example:8768"}).status_code == 403
        try:
            with local.websocket_connect(
                    "/ws/private", headers={"Host": "attacker.example:8768"}):
                pass
        except WebSocketDisconnect as exc:
            assert exc.code == 4403
        else:
            raise AssertionError("rebound WebSocket was accepted")


def test_loopback_bind_answers_to_this_machines_own_name(monkeypatch):
    monkeypatch.setattr("yurios.security.socket.gethostname", lambda: "Mybox")
    with TestClient(secured_app(host="127.0.0.1", token=""),
                    client=("127.0.0.1", 5000)) as local:
        assert local.get("/api/private", headers={
            "Host": "mybox:8768"}).status_code == 200


def test_testclient_host_sentinel_is_honoured_only_from_the_testclient_peer():
    with TestClient(secured_app(host="127.0.0.1", token=""),
                    client=("127.0.0.1", 5000)) as local:
        assert local.get("/api/private", headers={
            "Host": "testserver"}).status_code == 403


def test_loopback_reverse_proxy_accepts_its_forwarded_public_origin_only():
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Host": "127.0.0.1:8768",
        "Origin": "https://node.tailnet.ts.net",
        "X-Forwarded-For": "100.64.0.2",
        "X-Forwarded-Host": "node.tailnet.ts.net",
        "X-Forwarded-Proto": "https",
    }
    with TestClient(secured_app(host="127.0.0.1"),
                    client=("100.64.0.2", 5000)) as client:
        assert client.get("/api/private", headers=headers).status_code == 200
        headers["Origin"] = "https://evil.example"
        assert client.get("/api/private", headers=headers).status_code == 403

    # A directly exposed server never trusts a client-selected forwarded host.
    with TestClient(secured_app(), client=("192.0.2.4", 5000)) as client:
        headers["Origin"] = "https://node.tailnet.ts.net"
        assert client.get("/api/private", headers=headers).status_code == 403


def test_remote_peer_is_fail_closed_even_if_configured_bind_is_loopback():
    with TestClient(secured_app(host="127.0.0.1", token=""),
                    client=("192.0.2.4", 5000)) as client:
        assert client.get("/api/private").status_code == 401


def test_configured_token_protects_http_and_websocket_on_loopback():
    with TestClient(secured_app(host="127.0.0.1"),
                    base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5000)) as client:
        ws_url = "ws://127.0.0.1:8768/ws/private"
        assert client.get("/api/private").status_code == 401
        with pytest.raises(WebSocketDisconnect) as denied:
            with client.websocket_connect(ws_url):
                pass
        assert denied.value.code == 4401
        assert client.post("/api/auth/session", json={"token": TOKEN}).status_code == 200
        assert client.get("/api/private").status_code == 200
        with client.websocket_connect(ws_url) as ws:
            assert ws.receive_json() == {"ok": True}


@pytest.mark.parametrize("headers", [
    {"Forwarded": "proto=https"},
    {"X-Forwarded-Proto": "https"},
    {"X-Forwarded-For": "127.0.0.1"},
])
def test_forwarded_loopback_requests_require_authentication_without_a_token(headers):
    with TestClient(secured_app(host="127.0.0.1", token=""),
                    base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5000)) as client:
        assert client.get("/api/private").status_code == 200
        assert client.get("/api/private", headers=headers).status_code == 401


def test_a_sign_in_code_opens_one_session_once_and_never_the_token():
    """The tray's links (SPEC §11.1): a code from the boundary itself trades for
    a session exactly once, so the owner token never lands in a browser history."""
    app = secured_app(host="127.0.0.1")
    boundary = boundary_for(app)
    code = boundary.sign_in_code()
    assert code and TOKEN not in code

    with TestClient(app, base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5000)) as client:
        assert client.get("/api/private").status_code == 401
        signed = client.get(f"/auth?code={code}&next=/api/private",
                            follow_redirects=False)
        assert signed.status_code == 303
        assert signed.headers["location"] == "/api/private"
        assert client.get("/api/private").status_code == 200
        client.cookies.clear()
        spent = client.get(f"/auth?code={code}", follow_redirects=False)
        assert spent.status_code == 200 and COOKIE_NAME not in spent.cookies
        assert client.get("/api/private").status_code == 401


def test_a_sign_in_code_expires_and_dies_with_a_rotation(monkeypatch):
    boundary = boundary_for(secured_app(host="127.0.0.1"))
    now = [1000.0]
    monkeypatch.setattr("yurios.security.time.monotonic", lambda: now[0])
    stale = boundary.sign_in_code()
    now[0] += 61
    assert boundary.redeem(stale) is False
    rotated = boundary.sign_in_code()
    boundary.set("another-owner-token-of-thirty-two-plus-chars")
    assert boundary.redeem(rotated) is False
    assert boundary.redeem("") is False
    assert boundary_for(secured_app(host="127.0.0.1", token="")).sign_in_code() == ""


def test_settings_secrets_are_write_only_with_preserve_replace_remove(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("OPENROUTER_API_KEY=original-secret\nHOST=0.0.0.0\n")
    monkeypatch.setattr(settings_panel, "ENV_PATH", env_path)
    cfg = Config(_env_file=None, host="0.0.0.0", owner_token=TOKEN,
                 openrouter_api_key="original-secret",
                 telegram_bot_token="telegram-secret")
    app = FastAPI()
    app.state.rt = SimpleNamespace(cfg=cfg)
    install_owner_security(app, cfg)
    app.include_router(settings_panel.router)

    headers = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(app, client=("192.0.2.4", 5000)) as client:
        response = client.get("/api/settings", headers=headers)
        assert response.status_code == 200
        serialized = response.text
        assert "original-secret" not in serialized
        assert "telegram-secret" not in serialized
        fields = {f["key"]: f for group in response.json()["groups"]
                  for f in group["fields"]}
        for key in ("OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN", "OWNER_TOKEN"):
            assert fields[key]["configured"] is True
            assert "value" not in fields[key]

        preserved = client.post("/api/settings", json={"OPENROUTER_API_KEY": "   "},
                                headers=headers).json()
        assert preserved["written"] == []
        assert "OPENROUTER_API_KEY=original-secret" in env_path.read_text()

        replaced = client.post("/api/settings", json={"OPENROUTER_API_KEY": "replacement"},
                               headers=headers).json()
        assert replaced["written"] == ["OPENROUTER_API_KEY"]
        assert "OPENROUTER_API_KEY=replacement" in env_path.read_text()

        removed = client.post("/api/settings", json={"OPENROUTER_API_KEY": None},
                              headers=headers).json()
        assert removed["written"] == ["OPENROUTER_API_KEY"]
        assert "OPENROUTER_API_KEY=\n" in env_path.read_text()

        ordinary_blank = client.post("/api/settings", json={"HOST": ""},
                                     headers=headers).json()
        assert ordinary_blank["written"] == ["HOST"]
        assert "HOST=\n" in env_path.read_text()


def test_http_body_limit_rejects_content_length_and_chunked_overflow():
    app = FastAPI()
    install_http_boundaries(app, maximum=5)

    @app.post("/body")
    async def body(request: Request):
        return {"size": len(await request.body())}

    @app.get("/events")
    async def events():
        async def stream():
            yield b"data: ok\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.websocket("/socket")
    async def socket(ws: WebSocket):
        await ws.accept()
        await ws.send_text("ok")
        await ws.close()

    with TestClient(app) as client:
        response = client.post("/body", content=b"123456")
        assert response.status_code == 413
        assert response.json() == {"detail": "request body too large"}
        assert client.get("/events").text == "data: ok\n\n"
        with client.websocket_connect("/socket") as socket:
            assert socket.receive_text() == "ok"

    messages = iter([
        {"type": "http.request", "body": b"123", "more_body": True},
        {"type": "http.request", "body": b"456", "more_body": False},
    ])
    sent = []

    async def receive():
        return next(messages)

    async def send(message):
        sent.append(message)

    import asyncio
    asyncio.run(app({"type": "http", "http_version": "1.1", "method": "POST",
                     "scheme": "http", "path": "/body", "raw_path": b"/body",
                     "query_string": b"", "headers": [],
                     "client": ("127.0.0.1", 1), "server": ("test", 80)},
                    receive, send))
    start = next(message for message in sent if message["type"] == "http.response.start")
    payload = b"".join(message.get("body", b"") for message in sent
                       if message["type"] == "http.response.body")
    assert start["status"] == 413
    assert json.loads(payload) == {"detail": "request body too large"}


def test_http_boundaries_map_inference_busy_to_retryable_503():
    app = FastAPI()
    install_http_boundaries(app)

    @app.post("/turn")
    async def turn():
        raise InferenceBusy("full")

    with TestClient(app) as client:
        response = client.post("/turn")
    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"


def test_base64_size_is_rejected_before_decoder_allocation(monkeypatch):
    called = False

    def decode(*_args, **_kwargs):
        nonlocal called
        called = True
        return b""

    monkeypatch.setattr("yurios.security.base64.b64decode", decode)
    with pytest.raises(ValueError, match="size limit"):
        decode_bounded_base64("A" * 9, maximum=4, field="image")
    assert called is False


def test_loopback_origin_check_requires_matching_port():
    """Cross-port localhost pages must not bypass Origin checks (CRIT-02)."""
    with TestClient(secured_app(host="127.0.0.1", token=""),
                    base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5000)) as local:
        assert local.get(
            "/api/private",
            headers={"Origin": "http://127.0.0.1:8768"},
        ).status_code == 200
        assert local.get(
            "/api/private",
            headers={"Origin": "http://127.0.0.1:3000"},
        ).status_code == 403
        assert local.get(
            "/api/private",
            headers={"Origin": "http://localhost:3000"},
        ).status_code == 403
        with pytest.raises(WebSocketDisconnect) as denied:
            with local.websocket_connect(
                "/ws/private",
                headers={"Origin": "http://127.0.0.1:3000"},
            ):
                pass
        assert denied.value.code == 4403


def test_text_plain_api_mutations_are_rejected_with_415():
    app = secured_app(host="127.0.0.1", token="")

    @app.post("/api/mutate")
    async def mutate(request: Request):
        return await request.json()

    with TestClient(app, base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5000)) as local:
        rejected = local.post(
            "/api/mutate",
            content='{"a":1}',
            headers={"Content-Type": "text/plain"},
        )
        assert rejected.status_code == 415
        ok = local.post("/api/mutate", json={"a": 1})
        assert ok.status_code == 200


def test_security_headers_middleware_protects_html_and_svg_responses():
    from fastapi.responses import HTMLResponse, Response

    app = FastAPI()
    install_http_boundaries(app)

    @app.get("/raw.html")
    async def raw_html():
        return HTMLResponse("<p>hi</p>")

    @app.get("/pic.svg")
    async def pic_svg():
        return Response("<svg/>", media_type="image/svg+xml")

    with TestClient(app) as client:
        html = client.get("/raw.html")
        assert html.headers["x-content-type-options"] == "nosniff"
        assert html.headers["x-frame-options"] == "DENY"
        assert "script-src 'self'" in html.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in html.headers["content-security-policy"]

        svg = client.get("/pic.svg")
        assert svg.headers["x-content-type-options"] == "nosniff"
        assert svg.headers["content-security-policy"] == "default-src 'none'; sandbox"


def test_sign_in_code_endpoint_is_direct_local_single_use_and_wsl_never_leaks_token(monkeypatch):
    """HIGH-13: /api/auth/sign-in-code requires direct local auth and mints single-use
    codes; WSL browser fallback passes YURI_SIGN_IN_CODE, never YURI_OWNER_TOKEN."""
    from types import SimpleNamespace
    from yurios.desktop import window as desktop_window

    token = "owner-token-that-is-longer-than-thirty-two-chars"
    app = secured_app(host="0.0.0.0", token=token)
    auth = {"Authorization": f"Bearer {token}"}

    with TestClient(app, client=("192.0.2.9", 5000)) as remote:
        assert remote.post("/api/auth/sign-in-code", headers=auth).status_code == 403

    with TestClient(app, client=("127.0.0.1", 5000)) as local:
        assert local.post("/api/auth/sign-in-code").status_code == 401
        minted = local.post("/api/auth/sign-in-code", headers=auth)
        assert minted.status_code == 200
        assert minted.headers["cache-control"] == "no-store"
        code = minted.json()["code"]
        assert code and code != token

        first = local.get(f"/auth?code={code}&next=/", follow_redirects=False)
        assert first.status_code == 303 and "yurios_owner" in first.cookies
        # Single-use: a second redemption with the same code is rejected (no cookie).
        local.cookies.clear()
        second = local.get(f"/auth?code={code}&next=/", follow_redirects=False)
        assert second.status_code == 200 and "yurios_owner" not in second.cookies

    # WSL Edge/Chrome fallback exchanges token for single-use code, never puts token in env/script.
    captured: dict = {}
    monkeypatch.setattr(desktop_window, "_wsl_electron_shell", lambda: None)
    monkeypatch.setattr(desktop_window, "_exchange_sign_in_code",
                        lambda origin, tok: "single-use-code-xyz")

    def fake_run(cmd, env=None, check=False):
        captured["cmd"] = cmd
        captured["env"] = env
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(desktop_window.subprocess, "run", fake_run)
    cfg = SimpleNamespace(window_on_top=False, window_width=400, window_height=600)
    desktop_window._run_wsl_window(
        f"http://127.0.0.1:8768/auth?token={token}&next=/?desktop=1", cfg)
    assert captured["env"].get("YURI_SIGN_IN_CODE") == "single-use-code-xyz"
    assert "YURI_OWNER_TOKEN" not in captured["env"]
    script_arg = captured["cmd"][-1]
    assert token not in script_arg
    assert "/auth?code=$code&next=$next" in script_arg
    assert "/auth?token=" not in script_arg


@pytest.mark.parametrize("origin", ["http://localhost:99999", "http://localhost:abc"])
def test_an_origin_with_an_impossible_port_is_refused_not_an_error(origin):
    with TestClient(secured_app(host="127.0.0.1", token=""),
                    base_url="http://localhost:8768", client=("127.0.0.1", 5000),
                    raise_server_exceptions=False) as client:
        assert client.get("/api/private", headers={"Origin": origin}).status_code == 403
        assert client.get("/api/private", headers={
            "Origin": "http://localhost:8768", "Host": "localhost:99999"}).status_code == 403
