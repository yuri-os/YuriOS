"""The search seam (SPEC §7.7) — a real lookup behind a Protocol, with a fake.

SearXNG is the reference backend because it needs no account *and* no third
party. You run the instance, so the list of what she searched for is yours,
sitting on your own machine — which is the whole argument of a local-first
companion applied to the one capability that usually hands your curiosity to
somebody else.

The cost of that choice is a setup step, and one specific trap: SearXNG ships
with its JSON output format **disabled**. An instance that answers a browser
perfectly will answer this with 403 until `search.formats` in its `settings.yml`
lists `json`. That failure is named explicitly below, because "403" on its own
sends you looking at auth, which is not the problem.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx

log = logging.getLogger("world.search")

#: Snippets are trimmed to this before they reach the model. A tool result is a
#: fact for her to speak to, not a payload (guard.RESULT_MAX_CHARS = 600): five
#: untrimmed SearXNG `content` fields are ~2 KB, and the guard would cut that
#: mid-word, taking the last three URLs with it. Trimming here means she loses
#: the tail of one snippet instead of losing whole results.
SNIPPET_MAX_CHARS = 160
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def _safe_url_for_display(url: str) -> str:
    """Strip any embedded userinfo from a configured search URL before echoing it."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


class SearchProvider(Protocol):
    async def search(self, query: str, k: int) -> list[dict]:
        """Return up to `k` [{"title", "url", "snippet"}]. Raises on failure."""
        ...


#: Asked when the instance's own choice of engines came back with nothing and at
#: least one of them had refused (SPEC §7.7). Named in the request, so they answer
#: even where the instance leaves them off by default; one it does not have is
#: ignored. Measured on 25 Dec 2026: these three answered while DuckDuckGo gave a
#: CAPTCHA in every language and bing, qwant and yep refused.
FALLBACK_ENGINES = ("brave", "google", "mwmbl")
#: Not worth a second request with less time than this left.
MIN_FALLBACK_S = 2.0


class SearxngProvider:
    """One GET against your own SearXNG instance. Keyless, and nobody else's."""

    def __init__(self, base_url: str, *, language: str = "auto",
                 safesearch: int = 1, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = 8.0):
        # `transport` is the test seam: httpx.MockTransport serves canned payloads
        # so the parser is pinned without the network (SPEC §27) — fetch.py's rule.
        self.base_url = base_url.rstrip("/")
        self.language = (language or "").strip() or "auto"
        self.safesearch = safesearch
        self._transport = transport
        self._timeout = timeout

    async def search(self, query: str, k: int) -> list[dict]:
        query = (query or "").strip()
        if not query:
            raise ValueError("query must not be empty")
        began = time.monotonic()
        payload = await self._ask(query, self._timeout)
        out = _rows(payload, k)
        refused = _refused(payload)
        if out or not refused:
            return out
        # Both requests share one timeout: the hand has ten seconds in all (§7.3).
        left = self._timeout - (time.monotonic() - began)
        if left >= MIN_FALLBACK_S:
            try:
                payload = await self._ask(query, left, engines=FALLBACK_ENGINES)
            except Exception as e:  # noqa: BLE001 — the first refusal is the one to report
                log.info("search: the other engines could not be asked (%s)",
                         type(e).__name__)
            else:
                out = _rows(payload, k)
                if out:
                    log.info("search: %s; asked %s instead", ", ".join(refused),
                             ", ".join(FALLBACK_ENGINES))
                    return out
                refused += [r for r in _refused(payload) if r not in refused]
        raise RuntimeError(self._refusal(refused))

    async def _ask(self, query: str, timeout: float,
                   engines: tuple[str, ...] = ()) -> dict:
        display_url = _safe_url_for_display(self.base_url)
        params: dict[str, str | int] = {
            "q": query, "format": "json", "language": self.language,
            "safesearch": self.safesearch}
        if engines:
            params["engines"] = ",".join(engines)
        async with httpx.AsyncClient(transport=self._transport,
                                     timeout=timeout,
                                     trust_env=False) as client:
            async with client.stream("GET", f"{self.base_url}/search",
                                     params=params) as resp:
                if resp.status_code == 403:
                    # The one failure worth naming, because the status code lies about
                    # the cause: this is almost never authentication.
                    raise RuntimeError(
                        f"{display_url} refused a JSON search — SearXNG disables the "
                        "json format by default. Add it to `search.formats` in the "
                        "instance's settings.yml and restart it.")
                resp.raise_for_status()
                raw = bytearray()
                async for chunk in resp.aiter_bytes():
                    if len(raw) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise RuntimeError(
                            f"{display_url} returned a search response over "
                            f"{MAX_RESPONSE_BYTES} bytes")
                    raw.extend(chunk)
        return json.loads(raw.decode("utf-8", errors="replace"))

    def _refusal(self, refused: list[str]) -> str:
        """No results with engines that did not answer is not "nothing found" (§7.7).

        SearXNG answers 200 with an empty list when the engines it asked were
        blocked or timed out, and reported as an empty search that reads as
        "the web knows nothing about this" — to her, and to whoever reads her
        trace. Only the engines SearXNG listed are named, each with its own
        reason; an engine that answered with nothing is not listed and not
        blamed.
        """
        captcha = any("captcha" in r.lower() for r in refused)
        if captcha and self.language.lower() not in ("auto", "all"):
            # Put the actionable hint ahead of the engine list so a long
            # `unresponsive_engines` list cannot push it past `DIAGNOSTIC_CHARS`.
            return (f"no results (sent language={self.language} — try "
                    "SEARCH_LANGUAGE=auto so SearXNG chooses); SearXNG says "
                    "these engines did not answer: " + ", ".join(refused))
        return ("no results, and SearXNG says these engines did not answer: "
                + ", ".join(refused))


def _rows(payload: dict, k: int) -> list[dict]:
    out: list[dict] = []
    for row in payload.get("results") or []:
        url = (row.get("url") or "").strip()
        if not url:                        # filter BEFORE the slice, or a
            continue                       # junk first row costs a real one
        out.append({
            "title": (row.get("title") or url).strip(),
            "url": url,
            "snippet": _trim(row.get("content") or ""),
        })
        if len(out) >= k:
            break
    return out


def _refused(payload: dict) -> list[str]:
    """SearXNG's `unresponsive_engines` — `[[name, reason], …]` — as "name (reason)"."""
    out = []
    for row in payload.get("unresponsive_engines") or []:
        if isinstance(row, (list, tuple)) and row:
            name = str(row[0])
            why = str(row[1]) if len(row) > 1 and row[1] else ""
            out.append(f"{name} ({why})" if why else name)
    return out


class FakeSearch:
    """Deterministic, offline — the same three rows for any query, so a test
    asserts on the loop's behaviour and never on what the web said today."""

    async def search(self, query: str, k: int) -> list[dict]:
        query = (query or "").strip()
        if not query:
            raise ValueError("query must not be empty")
        rows = [
            {"title": f"{query} — an overview",
             "url": "https://example.invalid/overview",
             "snippet": f"A general introduction to {query}."},
            {"title": f"{query}: the current state",
             "url": "https://example.invalid/current",
             "snippet": f"Where {query} stands now, and what changed recently."},
            {"title": f"Notes on {query}",
             "url": "https://example.invalid/notes",
             "snippet": f"Assorted observations about {query}."},
        ]
        return rows[:k]


def _trim(text: str) -> str:
    text = " ".join((text or "").split())
    if len(text) <= SNIPPET_MAX_CHARS:
        return text
    return text[: SNIPPET_MAX_CHARS - 1] + "…"


def build_provider(backend: str, *, base_url: str, language: str = "auto",
                   safesearch: int = 1) -> SearchProvider | None:
    """The backend named by config, or None when she has no search at all.

    `off` returning None is what keeps the tools unadvertised (server.py) —
    no hand, not a dead one, the SELFIE_BACKEND rule.
    """
    if backend == "off":
        return None
    if backend == "fake":
        return FakeSearch()
    return SearxngProvider(base_url, language=language, safesearch=safesearch)
