"""Getting the owner token onto a phone (SPEC §11.1).

`OWNER_TOKEN` is the one setting whose value has to end up on another device,
and the honest way to do that is not to make somebody read 43 random characters
off a screen. So: generate it server-side, apply it to the live boundary, and
hand the phone a QR code that opens `/auth?code=…` — a one-use code, never the
token, because the phone's browser keeps the URL it was sent to.

Two properties matter more than the drawing. Rotation is *live* — the running
boundary honours the new token on the next request, because a token that only
worked after a restart would make the QR a lie. And rotation is a *revocation* —
the session cookie is an HMAC of the token, so every device signed in under the
old one is out.
"""
from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from yurios import pairing
from yurios.desktop.routes import settings as panel
from yurios.security import (COOKIE_NAME, PAIRING_CODE_SECONDS,
                             generate_owner_token, install_owner_security)
from yurios.world.config import Config

TOKEN = "owner-token-with-at-least-thirty-two-characters"


def _app(tmp_path, monkeypatch, host="0.0.0.0", token=TOKEN):
    env = tmp_path / ".env"
    env.write_text(f"HOST={host}\nOWNER_TOKEN={token}\n", encoding="utf-8")
    monkeypatch.setattr(panel, "ENV_PATH", env)
    # Pairing tests describe only the network topology they set up. The
    # developer machine may itself have a live Tailscale Serve configuration.
    monkeypatch.setattr(pairing, "tailscale_origins", lambda _cfg: [])
    cfg = Config(_env_file=None, host=host, port=8768, owner_token=token)
    app = FastAPI()
    app.state.rt = SimpleNamespace(cfg=cfg)
    boundary = install_owner_security(app, cfg)
    app.include_router(panel.router)
    return app, env, boundary


def test_a_generated_token_is_written_live_and_scannable(tmp_path, monkeypatch):
    app, env, boundary = _app(tmp_path, monkeypatch)
    headers = {"Authorization": f"Bearer {TOKEN}"}

    with TestClient(app, client=("192.0.2.4", 5000)) as client:
        body = client.post("/api/pairing/token", headers=headers).json()

        assert len(body["token"]) >= 32 and body["token"] != TOKEN
        assert f"OWNER_TOKEN={body['token']}" in env.read_text()
        assert boundary.token == body["token"]          # honoured without a restart
        assert body["live"] is True and body["reachable"] is True

        link = body["links"][0]
        assert link["url"].startswith(link["origin"] + "/auth?code=")
        assert body["token"] not in link["url"]
        assert link["qr"].startswith("<svg") and "<path" in link["qr"]

        # the old token is gone the moment the new one lands (the caller keeps
        # its own session — see the next test — so drop the cookie to ask as
        # somebody else)
        client.cookies.clear()
        assert client.get("/api/settings", headers=headers).status_code == 401
        assert client.get("/api/settings", headers={
            "Authorization": f"Bearer {body['token']}"}).status_code == 200


def test_the_caller_that_rotated_the_token_is_not_signed_out(tmp_path, monkeypatch):
    app, _, _ = _app(tmp_path, monkeypatch)

    with TestClient(app, client=("192.0.2.4", 5000)) as client:
        client.post("/api/auth/session", json={"token": TOKEN})
        assert client.get("/api/settings").status_code == 200

        client.post("/api/pairing/token")            # rides the cookie it holds
        assert client.get("/api/settings").status_code == 200


def test_the_browser_setting_the_first_token_receives_a_session(tmp_path, monkeypatch):
    app, _, _ = _app(tmp_path, monkeypatch, host="127.0.0.1", token="")

    with TestClient(app) as client:
        response = client.post("/api/pairing/token")
        assert response.status_code == 200
        assert COOKIE_NAME in response.cookies
        assert client.get("/api/settings").status_code == 200
        client.cookies.clear()
        assert client.get("/api/settings").status_code == 401


def test_scanning_the_link_signs_a_browser_in_without_typing_anything(
        tmp_path, monkeypatch):
    app, _, boundary = _app(tmp_path, monkeypatch)

    with TestClient(app, client=("192.0.2.4", 5000)) as client:
        wrong = client.get("/auth?token=nope", follow_redirects=False)
        assert wrong.status_code == 200 and "owner token" in wrong.text.lower()
        assert COOKIE_NAME not in wrong.cookies

        code = boundary.sign_in_code(PAIRING_CODE_SECONDS)
        landing = client.get(f"/auth?code={code}&next=%2Fdashboard%2F",
                             follow_redirects=False)
        assert landing.status_code == 303
        assert landing.headers["location"] == "/dashboard/"
        cookie = landing.headers["set-cookie"]
        assert "HttpOnly" in cookie and boundary.token not in cookie
        # The two attributes the QR flow lives or dies by: the camera app hands
        # the phone a navigation the browser did not start, so a Strict cookie
        # would be withheld from the 303 that follows and the phone would land
        # on the unlock form holding a session it could not spend. And it has to
        # outlive the browser process, or the next reap of the tab means pairing
        # the same phone again.
        assert "SameSite=lax" in cookie and "Max-Age=" in cookie
        assert client.get("/api/settings").status_code == 200


def test_a_pairing_link_opens_once_and_never_carries_the_token(tmp_path, monkeypatch):
    """What is left in the phone's history has to be worth nothing (SPEC §11.1)."""
    app, _, boundary = _app(tmp_path, monkeypatch)
    owner = {"Authorization": f"Bearer {TOKEN}"}

    with TestClient(app, client=("192.0.2.4", 5000)) as client:
        body = client.get("/api/pairing", headers=owner).json()
        assert body["links"] and all(TOKEN not in link["url"] for link in body["links"])
        path = body["links"][0]["url"].removeprefix(body["links"][0]["origin"])

        assert COOKIE_NAME in client.get(path, follow_redirects=False).cookies
        client.cookies.clear()
        again = client.get(path, follow_redirects=False)
        assert again.status_code == 200 and COOKIE_NAME not in again.cookies
        assert "already used" in again.text          # says why, and offers the form

        # the next look at the panel is a link for the next device
        assert client.get("/api/pairing", headers=owner).json()["code"] != body["code"]


def test_a_pairing_code_outlasts_the_walk_to_the_phone_and_not_much_more(
        tmp_path, monkeypatch):
    _, _, boundary = _app(tmp_path, monkeypatch)
    now = [1000.0]
    monkeypatch.setattr("yurios.security.time.monotonic", lambda: now[0])
    kept, late = (boundary.sign_in_code(PAIRING_CODE_SECONDS) for _ in range(2))
    now[0] += PAIRING_CODE_SECONDS - 1
    assert boundary.redeem(kept)
    now[0] += 2
    assert not boundary.redeem(late)


def test_redrawing_the_panel_does_not_crowd_out_the_trays_code(tmp_path, monkeypatch):
    _, _, boundary = _app(tmp_path, monkeypatch)
    for _ in range(40):
        boundary.sign_in_code(PAIRING_CODE_SECONDS)
    tray = boundary.sign_in_code()                   # expires first, minted last
    boundary.sign_in_code(PAIRING_CODE_SECONDS)
    assert boundary.redeem(tray)


def test_the_token_typed_into_the_form_behaves_like_a_generated_one(
        tmp_path, monkeypatch):
    app, env, boundary = _app(tmp_path, monkeypatch)
    typed = generate_owner_token()

    with TestClient(app, client=("192.0.2.4", 5000)) as client:
        saved = client.post("/api/settings", json={"OWNER_TOKEN": typed},
                            headers={"Authorization": f"Bearer {TOKEN}"}).json()

        assert saved["written"] == ["OWNER_TOKEN"] and saved["owner_token_applied"]
        assert saved["restart_required"] is False    # this one really did apply
        assert boundary.token == typed
        assert f"OWNER_TOKEN={typed}" in env.read_text()


def test_a_token_that_would_lock_the_installation_out_is_refused(tmp_path, monkeypatch):
    app, env, boundary = _app(tmp_path, monkeypatch)
    headers = {"Authorization": f"Bearer {TOKEN}"}

    with TestClient(app, client=("192.0.2.4", 5000)) as client:
        short = client.post("/api/settings", json={"OWNER_TOKEN": "too-short"},
                            headers=headers)
        cleared = client.post("/api/settings", json={"OWNER_TOKEN": None},
                              headers=headers)

    assert short.status_code == 422 and "32 characters" in short.json()["detail"]
    # HOST is 0.0.0.0 here, so removing the token would mean a server that
    # refuses to start — with the panel that did it on the far side of the door
    assert cleared.status_code == 422 and "not loopback" in cleared.json()["detail"]
    assert boundary.token == TOKEN and f"OWNER_TOKEN={TOKEN}" in env.read_text()


def test_a_loopback_bind_says_so_rather_than_drawing_a_useless_code(
        tmp_path, monkeypatch):
    app, _, _ = _app(tmp_path, monkeypatch, host="127.0.0.1")

    with TestClient(app) as client:
        assert client.get("/api/pairing").status_code == 401
        body = client.get("/api/pairing", headers={"Authorization": f"Bearer {TOKEN}"}).json()

    assert body["configured"] is True
    assert body["reachable"] is False                # nothing off this box can reach her
    assert body["links"] == []


def test_the_address_the_browser_already_used_is_offered_first():
    cfg = Config(_env_file=None, host="0.0.0.0", port=8768)

    origins = pairing.candidate_origins(
        cfg, request_origin="http://192.168.7.9:8768")
    assert origins[0] == "http://192.168.7.9:8768"
    # …and a loopback Host header is not a candidate, however the browser got here
    assert all("127.0.0.1" not in origin for origin in
               pairing.candidate_origins(
                   cfg, request_origin="http://127.0.0.1:8768"))


def test_the_panel_and_the_terminal_build_the_same_link():
    cfg = Config(_env_file=None, host="0.0.0.0", port=8768)
    token = generate_owner_token()

    described = pairing.describe(cfg, token, live=True, code="c0de",
                                 request_origin="http://10.0.0.5:8768")
    assert described["links"][0]["url"] == pairing.link("http://10.0.0.5:8768", "c0de")
    assert described["links"][0]["url"].endswith("&next=%2F")
    # with nobody to mint a code there is an address to name and no link to draw
    down = pairing.describe(cfg, token, live=False, request_origin="http://10.0.0.5:8768")
    assert down["links"] == [] and down["origins"][0] == "http://10.0.0.5:8768"


def test_an_https_tailscale_request_produces_an_https_pairing_link(
        tmp_path, monkeypatch):
    app, _, _ = _app(tmp_path, monkeypatch)

    with TestClient(app, base_url="https://node.tailnet.ts.net",
                    client=("100.64.0.2", 5000)) as client:
        body = client.get("/api/pairing", headers={
            "Authorization": f"Bearer {TOKEN}"}).json()

    assert body["links"][0]["origin"] == "https://node.tailnet.ts.net"
    assert body["links"][0]["url"].startswith(
        "https://node.tailnet.ts.net/auth?code=")


def test_tailscale_serve_can_publish_a_loopback_bound_installation(
        tmp_path, monkeypatch):
    app, _, _ = _app(tmp_path, monkeypatch, host="127.0.0.1")
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Host": "127.0.0.1:8768",
        "Origin": "https://node.tailnet.ts.net",
        "X-Forwarded-For": "100.64.0.2",
        "X-Forwarded-Host": "node.tailnet.ts.net",
        "X-Forwarded-Proto": "https",
    }

    with TestClient(app, client=("100.64.0.2", 5000)) as client:
        response = client.get("/api/pairing", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["reachable"] is True
    assert body["links"][0]["origin"] == "https://node.tailnet.ts.net"


def test_a_proxy_that_sends_only_forwarded_still_gets_its_own_origin(
        tmp_path, monkeypatch):
    """`Forwarded:` alone marks a proxied request as surely as X-Forwarded-For —
    the boundary says so, and the panel must not blank the origin it came by."""
    app, _, _ = _app(tmp_path, monkeypatch, host="127.0.0.1")
    headers = {"Authorization": f"Bearer {TOKEN}", "Host": "house.example:8443",
               "Forwarded": "for=10.0.0.5;proto=https"}

    with TestClient(app, client=("127.0.0.1", 5000)) as client:
        body = client.get("/api/pairing", headers=headers).json()

    assert body["reachable"] is True
    assert body["links"][0]["origin"].endswith("://house.example:8443")


def test_local_settings_discovers_a_configured_tailscale_serve_qr(
        tmp_path, monkeypatch):
    app, _, _ = _app(tmp_path, monkeypatch, host="127.0.0.1")
    monkeypatch.setattr(
        pairing, "tailscale_origins",
        lambda _cfg: ["https://device.example.ts.net"])

    with TestClient(app) as client:
        body = client.get("/api/pairing", headers={"Authorization": f"Bearer {TOKEN}"}).json()

    assert body["reachable"] is True
    assert body["links"][0]["origin"] == "https://device.example.ts.net"
    assert body["links"][0]["qr"].startswith("<svg")


def test_tailscale_discovery_only_accepts_a_root_proxy_to_this_port(monkeypatch):
    status = {
        "Web": {
            "device.example.ts.net:443": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:8768"}}},
            "other.tailnet.ts.net:443": {
                "Handlers": {"/": {"Proxy": "http://127.0.0.1:9000"}}},
            "subpath.tailnet.ts.net:443": {
                "Handlers": {"/yurios": {"Proxy": "http://127.0.0.1:8768"}}},
        },
    }
    monkeypatch.setattr(pairing.subprocess, "run", lambda *_args, **_kwargs:
                        SimpleNamespace(returncode=0, stdout=__import__("json").dumps(status)))

    cfg = Config(_env_file=None, host="127.0.0.1", port=8768)
    assert pairing.tailscale_origins(cfg) == ["https://device.example.ts.net"]


def test_pairing_is_owner_only(tmp_path, monkeypatch):
    app, _, _ = _app(tmp_path, monkeypatch)

    with TestClient(app, client=("192.0.2.4", 5000)) as client:
        assert client.get("/api/pairing").status_code == 401
        assert client.post("/api/pairing/token").status_code == 401


CODE = "a-one-use-code"


def _pair_in_terminal(tmp_path, monkeypatch, capsys, *, url=None, origins=(), up=True):
    """`yurios pair` against a loopback bind, with what the server would answer —
    or, not `up`, with nobody answering."""
    from yurios import cli

    cfg = Config(_env_file=None, host="127.0.0.1", port=8768, owner_token=TOKEN)
    monkeypatch.setattr(pairing, "tailscale_origins", lambda _cfg: list(origins))
    described = pairing.describe(cfg, TOKEN, live=True, code=CODE)
    described["token"] = TOKEN
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_configured_cfg", lambda root: cfg)
    monkeypatch.setattr(cli, "_pair_over_api",
                        lambda cfg, rotate: described if up else None)
    code = cli.command_pair(SimpleNamespace(new=False, url=url, no_color=True))
    return code, capsys.readouterr().out


def test_a_localhost_link_is_for_this_machine_and_sends_the_phone_elsewhere(
        tmp_path, monkeypatch, capsys):
    """The tray-less sign-in `yurios start` suggests is not a phone link: a code
    for localhost sends the phone to itself. The phone is pointed at the origin
    that does reach her — here, the Tailscale Serve address."""
    code, out = _pair_in_terminal(tmp_path, monkeypatch, capsys,
                                  url="http://localhost:8768",
                                  origins=["https://device.example.ts.net"])

    assert code == 0
    assert pairing.link("http://localhost:8768", CODE) in out
    assert "█" not in out and "phone's camera" not in out    # no code drawn
    assert "`yurios pair`: its code opens https://device.example.ts.net" in out


def test_the_pair_hint_names_the_command_as_this_terminal_can_run_it(
        tmp_path, monkeypatch, capsys):
    """Under an AppImage before the next login, `yurios` may find nothing — or
    another install's launcher (SPEC §45.6)."""
    from yurios import launcher

    monkeypatch.setattr(launcher, "cli_name", lambda env=None: "~/.local/bin/yurios")
    code, out = _pair_in_terminal(tmp_path, monkeypatch, capsys,
                                  url="http://localhost:8768",
                                  origins=["https://device.example.ts.net"])
    assert code == 0
    assert "`~/.local/bin/yurios pair`: its code opens" in out
    assert "`yurios pair`" not in out


def test_a_localhost_link_on_a_walled_in_bind_says_how_a_phone_gets_in(
        tmp_path, monkeypatch, capsys):
    code, out = _pair_in_terminal(tmp_path, monkeypatch, capsys,
                                  url="http://127.0.0.1:8768")

    assert code == 0
    assert "█" not in out
    assert "tailscale serve --bg http://127.0.0.1:8768" in out


def test_a_plain_pair_draws_the_tailscale_serve_code_for_a_phone(
        tmp_path, monkeypatch, capsys):
    code, out = _pair_in_terminal(tmp_path, monkeypatch, capsys,
                                  origins=["https://device.example.ts.net"])

    assert code == 0
    assert pairing.link("https://device.example.ts.net", CODE) in out
    assert f"token={TOKEN}" not in out
    assert "█" in out
    assert "phone's camera. It opens https://device.example.ts.net" in out


def test_pair_without_a_running_house_gives_the_sign_in_page_not_a_token_link(
        tmp_path, monkeypatch, capsys):
    """Only her boundary can mint a code. The token is typed, never put in a URL."""
    for url in ("http://localhost:8768", None):
        code, out = _pair_in_terminal(tmp_path, monkeypatch, capsys, url=url, up=False,
                                      origins=["https://device.example.ts.net"])
        assert code == 0
        assert "No sign-in link: she isn't running" in out
        assert f"{url or 'https://device.example.ts.net'}/auth and enter the token" in out
        assert f"Owner token: {TOKEN}" in out
        assert "?token=" not in out and "█" not in out


def test_a_restart_voids_an_unspent_code(tmp_path, monkeypatch):
    """Why no surface may say "restart, then scan this" (SPEC §11.1)."""
    _, _, before = _app(tmp_path, monkeypatch)
    code = before.sign_in_code(PAIRING_CODE_SECONDS)
    app, _, _ = _app(tmp_path, monkeypatch)              # the same token, a new process

    with TestClient(app, client=("192.0.2.4", 5000)) as client:
        landing = client.get(f"/auth?code={code}", follow_redirects=False)
    assert COOKIE_NAME not in landing.cookies and "already used" in landing.text


def test_an_address_that_needs_a_restart_gets_no_code_drawn_before_it(
        tmp_path, monkeypatch, capsys):
    for up in (True, False):
        code, out = _pair_in_terminal(tmp_path, monkeypatch, capsys, up=up,
                                      url="http://192.168.1.20:8768/")
        assert code == 0
        assert "set HOST=0.0.0.0 and restart" in out
        assert "Then run `yurios pair --url http://192.168.1.20:8768`" in out
        assert "█" not in out and "/auth?code=" not in out and "scan this" not in out
        assert f"Owner token: {TOKEN}" in out


def test_a_proxy_in_front_of_a_loopback_bind_needs_no_restart(
        tmp_path, monkeypatch, capsys):
    """A proxy on this machine reaches her as she is, so its code is good now."""
    for url in ("https://house.example", "http://192.168.1.20:8080"):
        code, out = _pair_in_terminal(tmp_path, monkeypatch, capsys, url=url)
        assert code == 0
        assert pairing.link(url, CODE) in out and "█" in out
        assert "only if a proxy on this machine forwards it" in out
        assert "restart" not in out


def test_only_loopback_and_wildcard_origins_belong_to_this_machine():
    assert pairing.only_this_machine("http://localhost:8768")
    assert pairing.only_this_machine("http://127.0.0.1:8768")
    assert pairing.only_this_machine("http://[::1]:8768")
    assert pairing.only_this_machine("http://0.0.0.0:8768")
    assert not pairing.only_this_machine("https://device.example.ts.net")
    assert not pairing.only_this_machine("http://100.64.0.2:8768")
    assert not pairing.only_this_machine("not a url")
