"""Single-owner access boundary for YuriOS HTTP and WebSocket surfaces.

The secret itself lives in an `OwnerBoundary`, not in the middleware that reads
it: `.env` is editable while she runs (SPEC §11), and a rotated token that only
took effect at the next restart would leave the settings panel — and the QR it
just drew — describing an installation that does not exist yet. One boundary per
process, shared by the host app and every character app mounted under it, so
"the owner token" is one fact with one value everywhere.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import html
import ipaddress
import json
import secrets
import socket
import sys
import time
from collections.abc import Mapping
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse


COOKIE_NAME = "yurios_owner"
MIN_TOKEN_LENGTH = 32
MAX_HTTP_BODY_BYTES = 48 * 1024 * 1024
# How long a paired browser keeps its session cookie. See
# issue_session_cookie: rotation revokes, not expiry.
SESSION_MAX_AGE_SECONDS = 400 * 24 * 60 * 60
# A sign-in code (OwnerBoundary.sign_in_code) is good for one use, this long.
SIGN_IN_CODE_SECONDS = 60.0
# …and one on a phone's QR this long: somebody has to go and find the phone.
PAIRING_CODE_SECONDS = 600.0
_MAX_SIGN_IN_CODES = 16
_SESSION_LABEL = b"yurios-owner-session-v1"


def generate_owner_token() -> str:
    """A fresh owner secret. 32 url-safe bytes — 43 characters, comfortably over
    MIN_TOKEN_LENGTH, and safe in a URL, which is how it reaches a phone."""
    return secrets.token_urlsafe(32)


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    # Starlette's in-process TestClient has no socket address and uses this
    # sentinel. A network server always supplies an IP address here.
    if host == "testclient":
        return True
    if host.lower().rstrip(".") == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _kernel_local_addresses() -> set[ipaddress.IPv4Address | ipaddress.IPv6Address] | None:
    """This machine's own addresses, from the kernel's tables (Linux), or None
    where there are none to read.

    Read rather than probed: Linux binds a socket to an address it doesn't hold
    when `net.ipv4.ip_nonlocal_bind` (or its IPv6 twin) is on, so a successful
    bind proves nothing there. `/proc/net/fib_trie` marks each local IPv4
    address `/32 host LOCAL`; `/proc/net/if_inet6` lists the IPv6 ones. Both
    describe this process's network namespace. Unreadable tables are an empty
    set, which leaves only loopback trusted."""
    if not sys.platform.startswith("linux"):
        return None
    found: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    try:
        with open("/proc/net/fib_trie", encoding="ascii", errors="replace") as table:
            last = ""
            for line in table:
                entry = line.strip()
                if entry.startswith("|-- "):
                    last = entry[4:]
                elif entry.startswith("/32 host LOCAL") and last:
                    try:
                        found.add(ipaddress.IPv4Address(last))
                    except ValueError:
                        pass
    except OSError:
        pass
    try:
        with open("/proc/net/if_inet6", encoding="ascii", errors="replace") as table:
            for line in table:
                field = (line.split() or [""])[0]
                if len(field) == 32:
                    try:
                        found.add(ipaddress.IPv6Address(int(field, 16)))
                    except ValueError:
                        pass
    except OSError:
        pass
    return found


def _bound_here(family: int, address: tuple) -> bool:
    """Whether the kernel lets a socket bind `address` — its own, on systems
    with no non-local bind (macOS, Windows)."""
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.bind((address[0], 0, *address[2:]))
    except OSError:
        return False
    return True


def _numeric(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return None


def local_address(host: str | None) -> str | None:
    """The numeric address to connect to for `host`, if it is this machine's;
    else None. For outbound requests that carry the owner token.

    Decided on numbers alone. A literal is checked as it is. A name —
    `localhost` included — is resolved here, once; every address it resolves to
    must be this machine's, and the answer is the one it will be reached on, so
    the caller connects to what was checked and no second lookup can land
    elsewhere. That is the first IPv4 address, when there is one: uvicorn binds
    a host without a `:` as IPv4, so that is where she listens. Not
    `is_loopback`, which is about who a request came *from* and trusts
    Starlette's `testclient` marker. A `HOST=192.168.1.20` left in `.env` after
    DHCP moved the box may name somebody else's machine by now."""
    if not host:
        return None
    host = host.strip("[]")
    literal = _numeric(host) is not None
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM,
                                   flags=socket.AI_NUMERICHOST if literal else 0)
    except (OSError, UnicodeError):
        return None
    if not infos:
        return None
    local = _kernel_local_addresses()
    for family, _kind, _proto, _canon, address in infos:
        ip = _numeric(str(address[0]))
        if ip is None:
            return None
        if ip.is_loopback:
            continue
        if local is not None:
            if ip not in local:
                return None
        elif not _bound_here(family, address):
            return None
    if literal:
        return host                           # exactly what was checked
    ipv4 = [info for info in infos if info[0] == socket.AF_INET]
    return str((ipv4 or infos)[0][4][0])


def is_local_literal(host: str | None) -> bool:
    """Whether `host` is a numeric address of this machine — what a request
    carrying the owner token may be sent to. A name is never one: the
    connection would resolve it again."""
    return bool(host) and _numeric(str(host).strip("[]")) is not None \
        and local_address(host) is not None


def is_this_machine(host: str | None) -> bool:
    """Whether `host` is an address of this machine (`local_address`)."""
    return local_address(host) is not None


def _session_value(owner_token: str) -> str:
    return hmac.new(owner_token.encode("utf-8"), _SESSION_LABEL,
                    hashlib.sha256).hexdigest()


def _safe_next(value: str | None) -> str:
    if not value or not isinstance(value, str):
        return "/"
    if not value.startswith("/") or value.startswith("//"):
        return "/"
    if "\\" in value or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in value):
        return "/"
    try:
        parsed = urlsplit(value)
    except ValueError:
        return "/"
    if parsed.scheme or parsed.netloc:
        return "/"
    return value


def _header_hostname(value: str) -> str:
    try:
        parsed = urlsplit(f"//{value}")
    except ValueError:
        return ""
    if parsed.username or parsed.password:
        return ""
    return parsed.hostname or ""


def _host_is_local(value: str, peer: str | None) -> bool:
    """Whether a loopback request's Host header names this machine (SPEC §11.1).

    This is the DNS-rebinding door. A page on `attacker.example` that re-points
    its own name at 127.0.0.1 makes *same-origin* requests, and a browser sends
    no `Origin` on a same-origin GET — so the Origin check never sees them, and
    the page reads whatever a loopback caller may read, the owner token from
    `/api/pairing` included. The one thing it cannot forge is `Host`, which
    still names the attacker's domain; so a loopback request must arrive under
    a loopback name, or under this machine's own name (Debian maps it to
    127.0.1.1, and nobody else can make a browser send it).
    """
    hostname = _header_hostname(value).lower().rstrip(".")
    if not hostname:
        return False
    if is_loopback(hostname):
        return True
    # Starlette's in-process TestClient, the same sentinel `is_loopback` takes
    # for the peer — honoured only from that peer, which no socket can claim.
    if peer == "testclient" and hostname == "testserver":
        return True
    return hostname == socket.gethostname().lower().rstrip(".")


def _forwarded_host(headers: dict[str, str], configured_local: bool) -> str:
    """Return a proxy's public host only for a loopback reverse-proxy hop.

    Tailscale Serve terminates HTTPS on loopback and may leave the backend Host
    as 127.0.0.1 while carrying the browser-visible host in X-Forwarded-Host.
    Trusting that header on a directly exposed bind would let a client choose
    its own same-origin boundary, so it is accepted only when the installation
    itself is loopback-bound, the backend Host is loopback, and the proxy also
    supplied its forwarded client chain.
    """
    if not configured_local or not headers.get("x-forwarded-for"):
        return ""
    if not is_loopback(_header_hostname(headers.get("host", ""))):
        return ""
    value = headers.get("x-forwarded-host", "").split(",", 1)[0].strip()
    return value if _header_hostname(value) else ""


def external_request_origin(headers: dict[str, str], configured_host: str,
                            scheme: str) -> str:
    """The browser-visible origin for pairing links behind a local proxy."""
    configured_local = is_loopback(configured_host)
    forwarded = _forwarded_host(headers, configured_local)
    host = forwarded or headers.get("host", "")
    if not _header_hostname(host):
        return ""
    if forwarded:
        forwarded_scheme = headers.get("x-forwarded-proto", "").split(",", 1)[0].strip()
        if forwarded_scheme in ("http", "https"):
            scheme = forwarded_scheme
    if scheme not in ("http", "https"):
        scheme = "http"
    return f"{scheme}://{host}"


def _origin_matches_host(parsed, host: str) -> bool:
    try:
        target = urlsplit(f"//{host}")
        ports = parsed.port, target.port     # read here: a port that is not one raises
    except ValueError:
        return False
    if target.username or target.password or not target.hostname:
        return False
    default_port = 443 if parsed.scheme == "https" else 80
    origin_host = (parsed.hostname or "").lower().rstrip(".")
    target_host = target.hostname.lower().rstrip(".")
    return (origin_host == target_host and
            (ports[0] or default_port) == (ports[1] or default_port))


def _origin_allowed(origin: str, host_headers: list[str], local_only: bool,
                    peer: str | None = None) -> bool:
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    matched = any(_origin_matches_host(parsed, host) for host in host_headers)
    if local_only:
        # Must be a local origin AND match this server's Host (including port):
        # closes DNS rebinding for requests that carry an Origin AND closes
        # cross-port localhost CSRF / WebSocket hijacking from other local apps.
        return _host_is_local(parsed.netloc, peer) and matched
    return matched


_DEFAULT_HTML_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'wasm-unsafe-eval'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob: https:",
    "font-src 'self' data:",
    "connect-src 'self' blob: data: ws: wss: https:",
    "media-src 'self' data: blob:",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "frame-ancestors 'none'",
    "form-action 'self'",
])
_SANDBOX_CSP = "default-src 'none'; sandbox"


class SecurityHeadersMiddleware:
    """Ensure baseline browser security headers on every HTTP response (SPEC §11.6).

    Pages served through `raw_assets.page()` carry their own inline-bootstrap
    SHA-256 CSP and framing policy; this middleware closes direct `StaticFiles`
    bypasses (`/live2d/index.html`, `/dashboard/index.html`, standalone mounts)
    and guarantees `nosniff` and SVG sandboxing everywhere.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message.get("type") == "http.response.start":
                raw = list(message.get("headers", []))
                present = {k.lower() for k, _ in raw}
                ctype = ""
                for k, v in raw:
                    if k.lower() == b"content-type":
                        ctype = v.decode("latin-1").split(";", 1)[0].strip().lower()
                        break
                if b"x-content-type-options" not in present:
                    raw.append((b"x-content-type-options", b"nosniff"))
                if ctype in ("text/html", "application/xhtml+xml"):
                    if b"content-security-policy" not in present:
                        raw.append((b"content-security-policy",
                                    _DEFAULT_HTML_CSP.encode("ascii")))
                    if b"x-frame-options" not in present:
                        raw.append((b"x-frame-options", b"DENY"))
                elif ctype == "image/svg+xml":
                    if b"content-security-policy" not in present:
                        raw.append((b"content-security-policy",
                                    _SANDBOX_CSP.encode("ascii")))
                req_path = scope.get("path", "")
                if (req_path.startswith("/live2d/vendor/")
                        and "/" in req_path[len("/live2d/vendor/"):]
                        and b"content-security-policy" not in present):
                    raw.append((b"content-security-policy",
                                _SANDBOX_CSP.encode("ascii")))
                message = {**message, "headers": raw}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _headers(scope) -> dict[str, str]:
    return {key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])}


def _cookie_value(raw: str, name: str) -> str:
    try:
        cookies = SimpleCookie(raw)
        morsel = cookies.get(name)
        return morsel.value if morsel else ""
    except Exception:
        return ""


def request_is_https(request: Request) -> bool:
    """Whether the browser reached this request over HTTPS, honoring validated loopback proxies."""
    if request.url.scheme == "https":
        return True
    configured_host = str(getattr(request.app.state, "owner_configured_host", "") or "")
    headers = {name.lower(): value for name, value in request.headers.items()}
    return external_request_origin(
        headers, configured_host, request.url.scheme
    ).startswith("https://")


class _RequestBodyTooLarge(BaseException):
    pass


#: Strict body cap for unauthenticated session unlock requests (LOW-02).
AUTH_SESSION_MAX_BYTES = 8192


class HTTPBodyLimitMiddleware:
    """Reject oversized HTTP bodies without buffering or wrapping responses.

    `larger` names the exact paths allowed a bigger ceiling than the rest: a
    character backup (SPEC §29.8) is routinely hundreds of megabytes, and lifting
    the limit for every route to admit it would lift it for every route. Those
    handlers stream the body to disk with a bound of their own.
    """

    def __init__(self, app, *, maximum: int = MAX_HTTP_BODY_BYTES,
                 larger: Mapping[str, int] | None = None):
        self.app = app
        self.default_maximum = max(1, int(maximum))
        self.larger = {path: max(1, int(limit)) for path, limit in (larger or {}).items()}
        self.larger.setdefault("/api/auth/session", min(self.default_maximum, AUTH_SESSION_MAX_BYTES))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        maximum = self.larger.get(scope.get("path", ""), self.default_maximum)

        lengths = [value.decode("latin-1").strip()
                   for key, value in scope.get("headers", [])
                   if key.lower() == b"content-length"]
        if lengths:
            try:
                parsed = [int(value) for value in lengths]
            except ValueError:
                response = JSONResponse({"detail": "invalid Content-Length"},
                                        status_code=400)
                await response(scope, receive, send)
                return
            if any(value < 0 for value in parsed) or len(set(parsed)) != 1:
                response = JSONResponse({"detail": "invalid Content-Length"},
                                        status_code=400)
                await response(scope, receive, send)
                return
            if parsed[0] > maximum:
                response = JSONResponse({"detail": "request body too large"},
                                        status_code=413)
                await response(scope, receive, send)
                return

        consumed = 0

        async def limited_receive():
            nonlocal consumed
            message = await receive()
            if message.get("type") == "http.request":
                consumed += len(message.get("body", b""))
                if consumed > maximum:
                    raise _RequestBodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except _RequestBodyTooLarge:
            response = JSONResponse({"detail": "request body too large"},
                                    status_code=413)
            await response(scope, receive, send)


class OwnerBoundary:
    """This installation's owner secret, and the session value derived from it.

    Held in one mutable object rather than copied into the middleware, so that
    rotating the token (the settings panel, `yurios pair --new`) takes effect on
    the next request instead of the next boot. Rotation is a revocation too: the
    cookie is an HMAC *of* the token, so every session opened under the old one
    stops verifying the moment the new one lands.
    """

    _AUTH_RATE_WINDOW_S = 60.0
    _AUTH_MAX_FAILURES = 15
    _AUTH_MAX_TRACKED_KEYS = 256

    def __init__(self, token: str = "") -> None:
        self.token = ""
        self.session = ""
        self._codes: dict[str, float] = {}
        self._auth_failures: dict[str, list[float]] = {}
        self.set(token)

    def _prune_failures(self, key: str, now: float) -> list[float]:
        cutoff = now - self._AUTH_RATE_WINDOW_S
        hits = [t for t in self._auth_failures.get(key, ()) if t > cutoff]
        if hits:
            self._auth_failures[key] = hits
        else:
            self._auth_failures.pop(key, None)
        return hits

    def auth_retry_after(self, key: str) -> int:
        """Seconds until a rate-limited peer may retry auth, or 0 if allowed."""
        now = time.monotonic()
        hits = self._prune_failures(key, now)
        if len(hits) < self._AUTH_MAX_FAILURES:
            return 0
        wait = self._AUTH_RATE_WINDOW_S - (now - hits[0])
        return max(1, int(wait) + 1)

    def record_auth_failure(self, key: str) -> None:
        now = time.monotonic()
        if len(self._auth_failures) >= self._AUTH_MAX_TRACKED_KEYS and key not in self._auth_failures:
            for k in list(self._auth_failures):
                self._prune_failures(k, now)
            if len(self._auth_failures) >= self._AUTH_MAX_TRACKED_KEYS:
                oldest = next(iter(self._auth_failures))
                self._auth_failures.pop(oldest, None)
        hits = self._prune_failures(key, now)
        hits.append(now)
        self._auth_failures[key] = hits

    def clear_auth_failures(self, key: str) -> None:
        self._auth_failures.pop(key, None)

    def set(self, token: str) -> None:
        token = str(token or "")
        if token and len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(
                f"OWNER_TOKEN must be at least {MIN_TOKEN_LENGTH} characters")
        self.token = token
        self.session = _session_value(token) if token else ""
        self._codes.clear()          # a rotation revokes codes minted under the old token

    def sign_in_code(self, seconds: float = SIGN_IN_CODE_SECONDS) -> str:
        """A single-use, short-lived code to put in a link instead of the token.

        The tray hands its links to the desktop's browser, and the pairing panel
        draws one for a phone (SPEC §11.1). The token itself would stay in that
        browser's history; a code signs the browser in once, within `seconds`, and
        is worth nothing afterwards. Empty when there is no token, because then
        nothing needs one."""
        if not self.token:
            return ""
        now = time.monotonic()
        # Oldest minted first, not soonest to expire: a panel redrawn a few times
        # must not crowd out the one-minute code the tray is opening right now.
        live = [c for c in self._codes.items() if c[1] > now]
        self._codes = dict(live[-(_MAX_SIGN_IN_CODES - 1):])
        code = secrets.token_urlsafe(32)
        self._codes[code] = now + seconds
        return code

    def redeem(self, code: str) -> bool:
        """Spend a sign-in code: true once, while it is fresh, and never again."""
        expires = self._codes.pop(str(code or ""), None)
        return expires is not None and expires > time.monotonic()

    def authenticates(self, headers: dict[str, str]) -> bool:
        if not self.token:
            return False
        authorization = headers.get("authorization", "")
        supplied = (authorization[7:].strip()
                    if authorization.lower().startswith("bearer ") else "")
        if supplied and hmac.compare_digest(supplied, self.token):
            return True
        cookie = _cookie_value(headers.get("cookie", ""), COOKIE_NAME)
        return bool(cookie) and hmac.compare_digest(cookie, self.session)


def boundary_for(app) -> OwnerBoundary | None:
    """The boundary guarding this app, if it has one.

    A character app mounted under the host has no middleware of its own — the
    host's covers it — but it is handed the same object, so a settings save
    served through her runtime rotates the secret the host is checking.
    """
    return getattr(app.state, "owner_boundary", None)


def _proxied(headers: Mapping[str, str]) -> bool:
    """Whether a request says it came through a proxy, whatever its peer."""
    return any(name.startswith("x-forwarded-") or name in ("forwarded", "via", "x-real-ip")
               for name in headers)


def is_direct_local(request: Request) -> bool:
    """Whether this request comes straight from this machine (SPEC §11.1).

    The boundary's own answer, so every route that asks "is this the house's own
    screen?" draws the line where the middleware drew it: a loopback peer with
    no forwarding header. A reverse proxy on this box reaches the house from
    127.0.0.1 too, on behalf of somebody who is not here. With no boundary in
    front of the route, the same test is made from the request."""
    decided = getattr(request.state, "owner_direct_local", None)
    if decided is not None:
        return bool(decided)
    peer = request.client.host if request.client else None
    return is_loopback(peer) and not _proxied(
        {name.lower(): value for name, value in request.headers.items()})


class OwnerAccessMiddleware:
    """Exempt only direct loopback traffic on a tokenless installation."""

    def __init__(self, app, *, configured_host: str, boundary: OwnerBoundary):
        self.app = app
        self.configured_local = is_loopback(configured_host)
        self.boundary = boundary

    def _authenticated(self, headers: dict[str, str]) -> bool:
        return self.boundary.authenticates(headers)

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = _headers(scope)
        peer = (scope.get("client") or (None, None))[0]
        direct_local = is_loopback(peer) and not _proxied(headers)
        local_bind_direct = self.configured_local and direct_local
        origin = headers.get("origin")
        allowed_hosts = [headers.get("host", "")]
        forwarded = _forwarded_host(headers, self.configured_local)
        if forwarded:
            allowed_hosts.append(forwarded)
        if origin and not _origin_allowed(origin, allowed_hosts,
                                          local_only=local_bind_direct,
                                          peer=peer):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 4403,
                            "reason": "origin not allowed"})
            else:
                response = JSONResponse({"detail": "origin not allowed"}, status_code=403)
                await response(scope, receive, send)
            return
        if local_bind_direct and not _host_is_local(headers.get("host", ""), peer):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 4403,
                            "reason": "host not allowed"})
            else:
                response = JSONResponse({"detail": "host not allowed"}, status_code=403)
                await response(scope, receive, send)
            return

        path = scope.get("path", "")
        if (scope["type"] == "http" and path.startswith("/api/")
                and scope.get("method") in ("POST", "PUT", "PATCH")):
            ctype = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if ctype == "text/plain":
                response = JSONResponse(
                    {"detail": "unsupported Content-Type: text/plain"},
                    status_code=415)
                await response(scope, receive, send)
                return

        authenticated = self._authenticated(headers)
        local_access = local_bind_direct and not self.boundary.token
        state = scope.setdefault("state", {})
        state["owner_authenticated"] = authenticated
        state["owner_local_access"] = local_access
        state["owner_direct_local"] = direct_local
        public_auth_path = path in ("/auth", "/api/auth/session")
        if local_access or authenticated or public_auth_path:
            await self.app(scope, receive, send)
            return

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4401,
                        "reason": "owner authentication required"})
            return

        if (scope.get("method") == "GET" and not path.startswith("/api/") and
                "text/html" in headers.get("accept", "")):
            query = scope.get("query_string", b"").decode("latin-1")
            target = path + (f"?{query}" if query else "")
            response = RedirectResponse(f"/auth?next={quote(target, safe='')}", status_code=307)
        else:
            response = JSONResponse(
                {"detail": "owner authentication required"}, status_code=401,
                headers={"WWW-Authenticate": "Bearer"})
        await response(scope, receive, send)


router = APIRouter()


def issue_session_cookie(response, boundary: OwnerBoundary, *, https: bool):
    """Put this boundary's session on a response.

    Also used after a rotation (`desktop/routes/settings.py`): the new token
    revokes every session including the caller's, and re-issuing here is what
    keeps the hand that turned the key from being locked out by it.

    Two attributes here are load-bearing for the flow this cookie exists to
    serve — a phone that scanned a QR code (SPEC §11.1):

    `SameSite=Lax`, not Strict. The pairing link is opened by the camera app,
    so the browser sees a navigation it did not start; a Strict cookie is then
    withheld from the very next hop, and the 303 out of `/auth` lands on `/`
    looking signed out. The phone shows the unlock form, a manual reload sends
    the cookie the browser had all along, and the owner concludes the pairing
    link is broken. Lax rides top-level GET navigations, which is exactly and
    only what pairing needs. It does not weaken the door: cross-site POSTs and
    WebSocket handshakes still carry an `Origin` and are still checked against
    the host above, and no GET route here changes anything.

    `Max-Age`, rather than a cookie that dies with the browser. A session cookie
    is gone the next time a phone reaps its tabs, which reads as "she forgot me
    again" and sends the owner back to a 43-character secret. Expiry is not this
    installation's revocation story anyway — the cookie is an HMAC of the token,
    so rotating the token is what ends a session, and it ends it everywhere at
    once. So keep it as long as browsers will (Chrome caps at 400 days).
    """
    response.set_cookie(COOKIE_NAME, boundary.session, httponly=True,
                        secure=https, samesite="lax", path="/",
                        max_age=SESSION_MAX_AGE_SECONDS)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _auth_rate_key(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    configured_host = str(getattr(request.app.state, "owner_configured_host", "") or "")
    configured_local = not configured_host or is_loopback(configured_host)
    forwarded = request.headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip()
    if forwarded and is_loopback(peer) and configured_local:
        return f"fwd:{forwarded}"
    return peer


@router.get("/auth", include_in_schema=False)
async def login_page(request: Request, next: str = "/", token: str = "",
                     code: str = ""):
    """The unlock page — and, with `?code=`, the pairing link itself.

    That query form is what the QR in the settings panel encodes (SPEC §11.1):
    the phone opens one URL and is inside, with no 43-character secret to read
    off a screen and retype. The code is a single-use one from
    `OwnerBoundary.sign_in_code`, so what stays in the phone's history, or in a
    proxy's log, opens nothing. The tray's links are the same trade.

    `?token=` is still honoured, for a window on this machine that could not get
    a code and for links made before there were any. Nothing hands one out.
    """
    target = _safe_next(next)
    boundary = boundary_for(request.app)
    rate_key = _auth_rate_key(request)
    if boundary and boundary.token and (token or code):
        retry_after = boundary.auth_retry_after(rate_key)
        if retry_after:
            return JSONResponse(
                {"detail": "too many failed authentication attempts"},
                status_code=429,
                headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
            )
        if ((token and hmac.compare_digest(token, boundary.token)) or
                (code and boundary.redeem(code))):
            boundary.clear_auth_failures(rate_key)
            return issue_session_cookie(RedirectResponse(target, status_code=303),
                                        boundary, https=request_is_https(request))
        boundary.record_auth_failure(rate_key)
    if getattr(request.state, "owner_authenticated", False):
        return RedirectResponse(target, status_code=303)
    spent = ("<p>That sign-in link was already used, or it has expired. Make a new "
             "one, or enter the token.</p>" if code else "")
    body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>YuriOS owner access</title></head><body>
<main><h1>YuriOS owner access</h1>{spent}<p>Enter this installation's owner token.</p>
<form method="post" action="/api/auth/session">
<input type="hidden" name="next" value="{html.escape(target, quote=True)}">
<label>Owner token <input name="token" type="password" required autocomplete="current-password"></label>
<button type="submit">Unlock</button></form></main></body></html>"""
    return HTMLResponse(body, headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        # Safari and Chromium submit `Origin: null` for a form on a page that
        # says no-referrer, and the boundary then refuses the owner's own login.
        # Same-origin keeps the form usable and still tells other sites nothing.
        "Referrer-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/api/auth/session", include_in_schema=False)
async def create_owner_session(request: Request):
    boundary = boundary_for(request.app)
    rate_key = _auth_rate_key(request)
    if boundary is not None:
        retry_after = boundary.auth_retry_after(rate_key)
        if retry_after:
            return JSONResponse(
                {"detail": "too many failed authentication attempts"},
                status_code=429,
                headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
            )
    raw = await request.body()
    if len(raw) > AUTH_SESSION_MAX_BYTES:
        return JSONResponse({"detail": "request too large"}, status_code=413)
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    wants_json = content_type == "application/json"
    try:
        if wants_json:
            payload = json.loads(raw or b"{}")
        else:
            payload = {key: values[-1] for key, values in
                       parse_qs(raw.decode("utf-8"), keep_blank_values=True).items()}
    except (UnicodeDecodeError, ValueError, TypeError):
        return JSONResponse({"detail": "invalid request"}, status_code=400)

    supplied = str(payload.get("token", ""))
    if boundary is None or not boundary.token or \
            not hmac.compare_digest(supplied, boundary.token):
        if boundary is not None:
            boundary.record_auth_failure(rate_key)
        return JSONResponse({"detail": "invalid owner token"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})

    boundary.clear_auth_failures(rate_key)
    target = _safe_next(str(payload.get("next", "/")))
    response = (JSONResponse({"ok": True}) if wants_json else
                RedirectResponse(target, status_code=303))
    return issue_session_cookie(response, boundary,
                                https=request_is_https(request))


@router.post("/api/auth/sign-in-code", include_in_schema=False)
async def mint_sign_in_code(request: Request):
    """Mint a single-use 60-second sign-in code for a direct-local launcher (HIGH-13).

    Protected by `OwnerAccessMiddleware` (requires Bearer owner token or session)
    and additionally restricted to direct loopback callers so remote tokens
    cannot mint codes."""
    if not is_direct_local(request):
        return JSONResponse({"detail": "direct local access required"}, status_code=403)
    boundary = boundary_for(request.app)
    if boundary is None or not boundary.token:
        return JSONResponse({"code": ""}, headers={"Cache-Control": "no-store"})
    return JSONResponse(
        {"code": boundary.sign_in_code()},
        headers={"Cache-Control": "no-store"},
    )


def install_owner_security(app, cfg) -> OwnerBoundary:
    """Install the boundary and reject an unsafe advertised bind up front."""
    token = str(getattr(cfg, "owner_token", "") or "")
    configured_host = str(getattr(cfg, "host", "") or "")
    boundary = OwnerBoundary(token)          # raises on a token too short to hold
    if not is_loopback(configured_host) and not token:
        raise ValueError(
            "non-loopback HOST requires OWNER_TOKEN; generate one with "
            "`yurios pair --new`")
    app.state.owner_boundary = boundary
    app.state.owner_configured_host = configured_host
    app.include_router(router)
    app.add_middleware(OwnerAccessMiddleware, configured_host=configured_host,
                       boundary=boundary)
    return boundary


def install_http_boundaries(app, *, maximum: int = MAX_HTTP_BODY_BYTES,
                            larger: Mapping[str, int] | None = None) -> None:
    """Install process-facing HTTP limits and overload mapping once per app."""
    if getattr(app.state, "http_boundaries_installed", False):
        return
    app.state.http_boundaries_installed = True
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(HTTPBodyLimitMiddleware, maximum=maximum, larger=larger)

    from yurios.app.providers.admission import InferenceBusy

    async def inference_busy(_request: Request, _exc: InferenceBusy):
        return JSONResponse(
            {"detail": "inference capacity is busy; retry shortly"},
            status_code=503,
            headers={"Retry-After": "1"},
        )

    app.add_exception_handler(InferenceBusy, inference_busy)


def decode_bounded_base64(value: object, *, maximum: int, field: str) -> bytes:
    """Validate encoded size before allocating a bounded decoded payload."""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be base64")
    comma = value.find(",")
    start = comma + 1 if comma >= 0 else 0
    max_encoded = ((maximum + 2) // 3) * 4
    if len(value) - start > max_encoded:
        raise ValueError(f"{field} exceeds the size limit")
    encoded = value[start:]
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"{field} must be base64") from exc
    if len(decoded) > maximum:
        raise ValueError(f"{field} exceeds the size limit")
    return decoded


def owner_or_loopback(request: Request) -> bool:
    """Whether a sensitive local-management route may serve this request."""
    return bool(getattr(request.state, "owner_local_access", False) or
                getattr(request.state, "owner_authenticated", False))


def may_change_host_commands(request: Request, cfg: Any) -> bool:
    """Whether this request may change what names a program this machine runs
    (SPEC §11.3): from the machine itself, or signed in from anywhere once its
    owner has turned `REMOTE_HOST_COMMANDS` on. Being let in at all is
    `owner_or_loopback`'s question, asked first."""
    return is_direct_local(request) or (
        bool(getattr(cfg, "remote_host_commands", False))
        and bool(getattr(request.state, "owner_authenticated", False)))


def require_json(request: Request) -> None:
    """Reject non-JSON Content-Types on JSON-mutating endpoints (CSRF defense)."""
    ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        raise HTTPException(status_code=415,
                            detail="Content-Type must be application/json")


async def json_object(request: Request, *, optional: bool = False) -> dict[str, Any]:
    """The request's body as a JSON object, or a 400 that says what was wrong.

    `optional`: an empty body is an empty object. Every route reads its body
    here (SPEC §11.6): read bare, a malformed one was a 500, and a list where an
    object belongs was either another or, behind `(body or {}).get`, a blank.
    """
    if optional and not await request.body():
        return {}
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        raise HTTPException(400, "the request body is not valid JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "the request body must be a JSON object")
    return body


def sent(body: Mapping[str, Any], field: str, kind: type, what: str) -> Any:
    """`body[field]`, which must be there and be a `kind`, or a 422 saying `what`.

    For a save where the empty value means something: "" deletes her setting and
    False switches her mind off, so a field left out **MUST NOT** read as either.
    """
    value = body.get(field)
    if not isinstance(value, kind):
        raise HTTPException(422, f"send {field}: {what}")
    return value
