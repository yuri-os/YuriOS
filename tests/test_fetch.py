"""The page-fetch seam (SPEC §7.7).

Two halves, and the first one matters more: `read_page` takes a URL a language
model wrote, so the tests that count are the ones proving it won't follow that
URL into the machine it is running on.
"""
from __future__ import annotations

import ssl

import httpcore
import httpx
import pytest

from yurios.world.tools.fetch import (FakeFetcher, HttpFetcher, UnsafeURL,
                                       _PinnedTransport, build_fetcher, check_url,
                                       extract, gist)

PAGE = """<html><head><title> Tea &amp; Cake </title></head><body>
<nav>menu menu</nav><script>var tracking = 1;</script><style>p{color:red}</style>
<h1>On Tea</h1>
<p>Tea is a   drink.
It is warm.</p>
<div><p>Second paragraph.</p></div>
<footer>copyright</footer></body></html>"""


def public(*addrs):
    """A resolver that answers with public addresses — the DNS seam only."""
    async def resolve(host, port):
        return list(addrs) or ["93.184.216.34"]
    return resolve


def pointing_at(addr):
    async def resolve(host, port):
        return [addr]
    return resolve


# ---------------------------------------------------------------- the guard

@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "ftp://example.com/x",
    "javascript:alert(1)",
    "data:text/html,<b>hi</b>",
])
async def test_only_http_and_https_can_be_read(url):
    with pytest.raises(UnsafeURL, match="http"):
        await check_url(url, public())


@pytest.mark.parametrize("addr", [
    "127.0.0.1",        # her own API is on 8768
    "::1",
    "10.0.0.5",         # the LAN
    "192.168.1.1",      # the router's admin page
    "169.254.169.254",  # cloud metadata, the classic
    "0.0.0.0",
    "100.64.0.2",       # carrier-grade NAT: a Tailscale peer…
    "100.100.100.100",  # …and MagicDNS — neither private nor global to Python
    "::ffff:127.0.0.1", # IPv4 wrapped in IPv6 is judged by what it wraps
    "64:ff9b::7f00:1",  # NAT64's spelling of 127.0.0.1, which Python calls global
    "224.0.0.251",      # multicast, also "global" to Python
])
async def test_private_and_local_addresses_are_refused(addr):
    with pytest.raises(UnsafeURL, match="this machine or this network"):
        await check_url("http://somewhere.example/page", pointing_at(addr))


async def test_a_public_address_passes():
    assert await check_url("https://example.com/x",
                           pointing_at("93.184.216.34")) == "https://example.com/x"


@pytest.mark.parametrize("addr", ["2001:4860:4860::8888", "64:ff9b::5db8:d822"])
async def test_a_public_ipv6_address_passes(addr):
    assert await check_url("https://example.com/x",
                           pointing_at(addr)) == "https://example.com/x"


async def test_a_name_that_will_not_resolve_is_refused_not_attempted():
    async def nxdomain(host, port):
        raise UnsafeURL(f"couldn't resolve {host}")
    with pytest.raises(UnsafeURL, match="resolve"):
        await check_url("http://nope.invalid/", nxdomain)


async def test_a_redirect_into_the_private_range_is_caught_on_the_second_hop():
    """The reason follow_redirects is off: hop one is a perfectly good public
    host, and hop two is the metadata endpoint."""
    hops = []

    def handler(request: httpx.Request) -> httpx.Response:
        hops.append(str(request.url))
        return httpx.Response(302, headers={
            "location": "http://169.254.169.254/latest/meta-data/"})

    async def resolve(host, port):
        return ["93.184.216.34"] if host == "good.example" else ["169.254.169.254"]

    fetcher = HttpFetcher(transport=httpx.MockTransport(handler), resolve=resolve)
    with pytest.raises(UnsafeURL):
        await fetcher.fetch("http://good.example/start")
    assert hops == ["http://good.example/start"]      # the second was never sent


# ---------------------------------------------------------------- the fetch

async def test_a_fetch_does_not_name_the_app_to_the_site():
    """Every page she reads is a request to somebody's server; nothing on it may
    say which app sent her (SPEC §7.7)."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=PAGE, headers={"content-type": "text/html"})

    async def resolve(host, port):
        return ["93.184.216.34"]

    await HttpFetcher(transport=httpx.MockTransport(handler),
                      resolve=resolve).fetch("http://good.example/")
    agent = seen[0].headers.get("user-agent", "")
    assert agent == "Mozilla/5.0"
    assert "yurios" not in agent.lower() and "companion" not in agent.lower()
    assert "referer" not in seen[0].headers


async def test_every_redirect_hop_carries_the_same_generic_user_agent():
    """A site that refuses a library's user-agent (Wikipedia answers
    `python-httpx/…` with 403) refuses it on hop two as well — so the generic
    one has to ride every request the fetch makes, not just the first."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent", ""))
        if request.url.path == "/start":
            return httpx.Response(301, headers={"location": "http://good.example/end"})
        return httpx.Response(200, text=PAGE, headers={"content-type": "text/html"})

    async def resolve(host, port):
        return ["93.184.216.34"]

    await HttpFetcher(transport=httpx.MockTransport(handler),
                      resolve=resolve).fetch("http://good.example/start")
    assert seen == ["Mozilla/5.0", "Mozilla/5.0"]
    assert not any("httpx" in a or "python" in a for a in seen)


def html_response(body=PAGE, ctype="text/html; charset=utf-8", status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=body, headers={"content-type": ctype})
    return httpx.MockTransport(handler)


async def test_a_page_comes_back_as_title_and_readable_text():
    out = await HttpFetcher(transport=html_response(),
                            resolve=public()).fetch("https://example.com/tea")
    assert out["title"] == "Tea & Cake"
    assert "# On Tea" in out["text"]
    assert "Tea is a drink. It is warm." in out["text"]
    assert "Second paragraph." in out["text"]
    # furniture and scripts are gone, not merely deprioritised
    assert "tracking" not in out["text"] and "menu" not in out["text"]
    assert "copyright" not in out["text"] and "color:red" not in out["text"]


async def test_something_that_is_not_text_is_refused():
    fetcher = HttpFetcher(transport=html_response(ctype="application/pdf"),
                          resolve=public())
    with pytest.raises(ValueError, match="can't read"):
        await fetcher.fetch("https://example.com/paper.pdf")


async def test_plain_text_comes_through_without_the_html_parser():
    out = await HttpFetcher(transport=html_response("just words\n\nmore words",
                                                    ctype="text/plain"),
                            resolve=public()).fetch("https://example.com/a.txt")
    assert out["text"] == "just words\n\nmore words"
    assert out["title"] == "https://example.com/a.txt"      # nothing better to use


async def test_a_huge_page_stops_at_the_byte_cap():
    body = "<p>" + ("word " * 100_000) + "</p>"
    out = await HttpFetcher(transport=html_response(body), resolve=public(),
                            max_bytes=5_000).fetch("https://example.com/big")
    assert len(out["text"]) < 5_000


async def test_the_byte_cap_stops_consuming_the_response_stream():
    class CountingStream(httpx.AsyncByteStream):
        def __init__(self):
            self.read = 0

        async def __aiter__(self):
            for chunk in (b"1234", b"5678", b"should not be read"):
                self.read += 1
                yield chunk

    stream = CountingStream()

    def handler(request):
        return httpx.Response(200, stream=stream,
                              headers={"content-type": "text/plain"})

    out = await HttpFetcher(transport=httpx.MockTransport(handler),
                            resolve=public(), max_bytes=6).fetch(
                                "https://example.com/large")
    assert out["text"] == "123456"
    assert stream.read == 2


async def test_production_connects_to_pinned_ip_without_proxy_host_or_tls_bypass(
        monkeypatch):
    class RecordingStream(httpcore.AsyncMockStream):
        def __init__(self):
            super().__init__([
                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                b"Content-Length: 2\r\n\r\nok"
            ])
            self.writes = []
            self.server_hostname = None
            self.ssl_context = None

        async def write(self, buffer, timeout=None):
            self.writes.append(buffer)

        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            self.server_hostname = server_hostname
            self.ssl_context = ssl_context
            return self

    class RecordingBackend(httpcore.AsyncNetworkBackend):
        def __init__(self):
            self.stream = RecordingStream()
            self.connections = []

        async def connect_tcp(self, host, port, timeout=None,
                              local_address=None, socket_options=None):
            self.connections.append((host, port))
            return self.stream

        async def sleep(self, seconds):
            pass

    backend = RecordingBackend()
    monkeypatch.setattr(httpcore, "AnyIOBackend", lambda: backend)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9999")
    await HttpFetcher(resolve=pointing_at("2001:4860:4860::8888")).fetch(
        "https://example.com/page")

    request_bytes = b"".join(backend.stream.writes)
    assert backend.connections == [("2001:4860:4860::8888", 443)]
    assert backend.stream.server_hostname == "example.com"
    assert backend.stream.ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert backend.stream.ssl_context.check_hostname
    assert b"Host: example.com\r\n" in request_bytes


async def test_pinned_transport_falls_back_across_ipv6_and_ipv4():
    class FallbackBackend(httpcore.AsyncNetworkBackend):
        def __init__(self):
            self.connections = []

        async def connect_tcp(self, host, port, timeout=None,
                              local_address=None, socket_options=None):
            self.connections.append(host)
            if len(self.connections) == 1:
                raise httpcore.ConnectError("unreachable")
            return httpcore.AsyncMockStream([
                b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
            ])

        async def sleep(self, seconds):
            pass

    backend = FallbackBackend()
    transport = _PinnedTransport(backend)
    transport.pin("http://example.com/", ["2001:4860:4860::8888", "8.8.8.8"])
    async with httpx.AsyncClient(transport=transport) as client:
        assert (await client.get("http://example.com/")).status_code == 200
    assert backend.connections == ["2001:4860:4860::8888", "8.8.8.8"]


async def test_an_error_status_raises():
    fetcher = HttpFetcher(transport=html_response(status=404), resolve=public())
    with pytest.raises(httpx.HTTPStatusError):
        await fetcher.fetch("https://example.com/gone")


async def test_endless_redirects_give_up_rather_than_spin():
    def handler(request):
        return httpx.Response(302, headers={"location": "https://example.com/loop"})
    fetcher = HttpFetcher(transport=httpx.MockTransport(handler), resolve=public())
    with pytest.raises(ValueError, match="too many redirects"):
        await fetcher.fetch("https://example.com/loop")


# ------------------------------------------------------------- extraction

def test_paragraph_breaks_survive_because_the_shelf_chunks_on_them():
    _title, text = extract(PAGE)
    assert "\n\n" in text                       # KnowledgeStore._chunk needs these
    assert "   " not in text                    # …and nothing else does


def test_extraction_never_raises_on_broken_markup():
    title, text = extract("<p>half a <b>page")
    assert "half a" in text and isinstance(title, str)


def test_article_keeps_its_text_without_related_posts_or_comment_widgets():
    html = ("<title>Tea</title><main><article><h1>Brewing</h1>"
            "<p>Gyokuro needs cooler water to preserve its sweet flavor.</p>"
            "<div class='related'><div><p>Buy a kettle today.</p></div></div>"
            "<section id='comments'><div><p>Nice post!</p></div></section>"
            "<p>A second steep can be a little warmer.</p></article></main>"
            "<div role='complementary'>Subscribe now</div>")
    title, body = extract(html)
    assert title == "Tea"
    assert "Gyokuro needs cooler water" in body
    assert "second steep" in body
    assert not any(s in body for s in ("Buy a kettle", "Nice post", "Subscribe"))


async def test_large_app_shell_with_no_article_is_not_shelved():
    html = "<title>Tea</title><script>" + "x" * 6_000 + "</script><p>Open app</p>"
    fetcher = HttpFetcher(transport=html_response(html), resolve=public())
    with pytest.raises(ValueError, match="no substantive readable text"):
        await fetcher.fetch("https://example.com/empty")


def test_gist_cuts_on_a_word_not_mid_name():
    out = gist("Kagoshima is a prefecture in southern Kyushu", 20)
    assert out.endswith("…") and "Kagoshim…" not in out


def test_gist_leaves_short_text_alone():
    assert gist("short", 100) == "short"


async def test_fake_fetcher_is_scriptable_and_records():
    f = FakeFetcher({"https://a/": "the real body"})
    assert (await f.fetch("https://a/"))["text"] == "the real body"
    assert "https://b/" in (await f.fetch("https://b/"))["text"]
    assert f.fetched == ["https://a/", "https://b/"]


def test_build_fetcher_off_means_none():
    assert build_fetcher("off") is None
    assert isinstance(build_fetcher("fake"), FakeFetcher)
    assert isinstance(build_fetcher("http"), HttpFetcher)


def test_only_the_first_title_counts():
    """Real pages carry a stray second <title> more often than you'd think, and
    appending them put the same title in the doc name twice."""
    title, _text = extract("<html><head><title>Real</title></head>"
                           "<body><title>Again</title><p>x</p></body></html>")
    assert title == "Real"
