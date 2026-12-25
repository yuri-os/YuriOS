"""The search seam (SPEC §7.7) — the parser pinned over httpx.MockTransport."""
from __future__ import annotations

import json

import httpx
import pytest

from yurios.world.tools.search import (SNIPPET_MAX_CHARS, FakeSearch,
                                       SearxngProvider, build_provider)

HITS = {"results": [
    {"title": "Tea", "url": "https://a.example/tea", "content": "About tea."},
    {"title": "More tea", "url": "https://b.example/tea", "content": "Also tea."},
]}


def transport(payload=HITS, status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=json.dumps(payload))
    return httpx.MockTransport(handler)


async def test_results_map_to_title_url_snippet():
    out = await SearxngProvider("http://searx.local",
                                transport=transport()).search("tea", 5)
    assert out == [
        {"title": "Tea", "url": "https://a.example/tea", "snippet": "About tea."},
        {"title": "More tea", "url": "https://b.example/tea", "snippet": "Also tea."},
    ]


async def test_the_query_reaches_the_instance_as_json_format():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(dict(request.url.params))
        seen["path"] = request.url.path
        return httpx.Response(200, text=json.dumps(HITS))

    await SearxngProvider("http://searx.local/",          # trailing slash trimmed
                          language="ja", safesearch=2,
                          transport=httpx.MockTransport(handler)).search("tea", 3)
    assert seen["path"] == "/search"
    assert seen["format"] == "json" and seen["q"] == "tea"
    assert seen["language"] == "ja" and seen["safesearch"] == "2"


async def test_a_403_names_the_disabled_json_format():
    """The one failure worth a sentence: SearXNG ships with json off, and the
    status code alone sends you looking at authentication instead."""
    provider = SearxngProvider("http://searx.local", transport=transport(status=403))
    with pytest.raises(RuntimeError, match="settings.yml"):
        await provider.search("tea", 3)


async def test_other_http_errors_still_raise():
    provider = SearxngProvider("http://searx.local", transport=transport(status=500))
    with pytest.raises(httpx.HTTPStatusError):
        await provider.search("tea", 3)


async def test_a_row_with_no_url_does_not_cost_a_real_result():
    payload = {"results": [{"title": "junk", "url": "", "content": "x"},
                           *HITS["results"]]}
    out = await SearxngProvider("http://searx.local",
                                transport=transport(payload)).search("tea", 1)
    assert [r["url"] for r in out] == ["https://a.example/tea"]


async def test_long_snippets_are_trimmed_before_the_model_sees_them():
    payload = {"results": [{"title": "T", "url": "https://a.example",
                            "content": "x" * 900}]}
    out = await SearxngProvider("http://searx.local",
                                transport=transport(payload)).search("tea", 1)
    assert len(out[0]["snippet"]) <= SNIPPET_MAX_CHARS
    assert out[0]["snippet"].endswith("…")


async def test_an_empty_query_is_refused_before_the_network():
    def explode(request):                       # never reached
        raise AssertionError("asked the instance about nothing")
    provider = SearxngProvider("http://searx.local",
                               transport=httpx.MockTransport(explode))
    with pytest.raises(ValueError, match="empty"):
        await provider.search("   ", 3)


async def test_fake_search_is_deterministic_and_respects_k():
    a = await FakeSearch().search("tea", 2)
    b = await FakeSearch().search("tea", 2)
    assert a == b and len(a) == 2
    assert all(r["url"].startswith("https://example.invalid/") for r in a)


def test_build_provider_off_means_no_provider_at_all():
    """`off` returning None is what keeps the tools unadvertised (§7.7)."""
    assert build_provider("off", base_url="http://x") is None
    assert isinstance(build_provider("fake", base_url="http://x"), FakeSearch)
    assert isinstance(build_provider("searxng", base_url="http://x"),
                      SearxngProvider)


# ---- engines that refused are a failure, not an empty search (SPEC §7.7) ----

BLOCKED = {"results": [], "unresponsive_engines": [
    ["duckduckgo", "CAPTCHA"], ["google cse", "Suspended: too many requests"]]}


async def test_every_engine_refusing_is_raised_naming_each_one():
    """The 5 Dec shape: SearXNG answered 200 with nothing because DuckDuckGo
    CAPTCHA'd and Google CSE was suspended — and she said "came back empty"."""
    provider = SearxngProvider("http://searx.local", language="auto",
                               transport=transport(BLOCKED))
    with pytest.raises(RuntimeError) as err:
        await provider.search("yurios.org", 5)
    said = str(err.value)
    assert "duckduckgo (CAPTCHA)" in said
    assert "google cse (Suspended: too many requests)" in said
    assert "SEARCH_LANGUAGE" not in said           # auto is not the cause
    assert "every" not in said, "only the engines SearXNG listed are named"


async def test_a_captcha_under_a_language_code_names_the_language():
    provider = SearxngProvider("http://searx.local", language="en",
                               transport=transport(BLOCKED))
    with pytest.raises(RuntimeError, match="language=en.*SEARCH_LANGUAGE=auto"):
        await provider.search("yurios.org", 5)


async def test_a_lone_timeout_is_named_as_a_timeout_and_nothing_more():
    """SearXNG's unresponsive list can hold one engine that timed out while
    the others answered with nothing: that is not "every engine refused", and
    it is not a CAPTCHA, whatever language the search sent."""
    payload = {"results": [], "unresponsive_engines": [["brave", "timeout"]]}
    provider = SearxngProvider("http://searx.local", language="en",
                               transport=transport(payload))
    with pytest.raises(RuntimeError) as err:
        await provider.search("zzqx", 5)
    said = str(err.value)
    assert "brave (timeout)" in said
    assert "CAPTCHA" not in said and "SEARCH_LANGUAGE" not in said
    assert "every" not in said


async def test_some_engines_refusing_still_returns_what_the_others_found():
    payload = {**HITS, "unresponsive_engines": [["duckduckgo", "CAPTCHA"]]}
    out = await SearxngProvider("http://searx.local",
                                transport=transport(payload)).search("tea", 5)
    assert [r["url"] for r in out] == ["https://a.example/tea", "https://b.example/tea"]


async def test_nothing_found_with_nobody_refusing_is_still_an_empty_search():
    for payload in ({"results": []}, {"results": [], "unresponsive_engines": []}):
        out = await SearxngProvider("http://searx.local",
                                    transport=transport(payload)).search("zzqx", 5)
        assert out == []


async def test_the_default_language_is_the_one_searxng_decides():
    """`en` got DuckDuckGo's CAPTCHA every time; `auto` is what a browser sends."""
    from yurios.world.config import Config
    from yurios.world.tools.spawn_env import ToolServerEnv

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(dict(request.url.params))
        return httpx.Response(200, text=json.dumps(HITS))

    await SearxngProvider("http://searx.local",
                          transport=httpx.MockTransport(handler)).search("tea", 3)
    assert seen["language"] == "auto"
    assert Config.model_fields["search_language"].default == "auto"
    assert ToolServerEnv.from_environ({}).search_language == "auto"
    # blank SEARCH_LANGUAGE= normalizes to `auto` everywhere
    assert ToolServerEnv.from_environ({"SEARCH_LANGUAGE": "  "}).search_language == "auto"
    seen.clear()
    await SearxngProvider("http://searx.local", language="  ",
                          transport=httpx.MockTransport(handler)).search("tea", 3)
    assert seen["language"] == "auto"


async def test_captcha_language_hint_survives_diagnostic_truncation():
    """Many unresponsive engines must not push SEARCH_LANGUAGE=auto past
    `DIAGNOSTIC_CHARS`."""
    from yurios.world.research import diagnostic
    many = {"results": [], "unresponsive_engines": [
        [f"engine-{i}", "Suspended: too many requests for this long reason"]
        for i in range(8)] + [["duckduckgo", "CAPTCHA"]]}
    provider = SearxngProvider("http://searx.local", language="en",
                               transport=transport(many))
    with pytest.raises(RuntimeError) as err:
        await provider.search("yurios.org", 5)
    clipped = diagnostic(err.value)
    assert "language=en" in clipped and "SEARCH_LANGUAGE=auto" in clipped


# ---- when the engines refuse (SPEC §7.7) ----------------------------------------

CAPTCHA = {"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"]]}


def _instance(*answers):
    """An instance that gives each payload in turn, and what it was asked for."""
    asked: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params.get("engines"))
        answer = answers[len(asked) - 1]
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, text=json.dumps(answer))
    return SearxngProvider("http://searx.local",
                           transport=httpx.MockTransport(handler)), asked


async def test_a_refused_search_is_asked_of_other_engines():
    provider, asked = _instance(CAPTCHA, HITS)
    assert [r["title"] for r in await provider.search("tea", 5)] == ["Tea", "More tea"]
    assert asked == [None, "brave,google,mwmbl"]


async def test_results_beside_a_refusal_are_not_asked_for_again():
    provider, asked = _instance({**HITS, **{"unresponsive_engines": [["duckduckgo", "CAPTCHA"]]}})
    assert len(await provider.search("tea", 5)) == 2 and asked == [None]


async def test_nothing_found_is_an_answer_and_not_asked_again():
    provider, asked = _instance({"results": []})
    assert await provider.search("tea", 5) == [] and asked == [None]


async def test_everyone_refusing_names_them_all():
    provider, _ = _instance(CAPTCHA, {"results": [], "unresponsive_engines": [
        ["brave", "too many requests"]]})
    with pytest.raises(RuntimeError) as e:
        await provider.search("tea", 5)
    assert "duckduckgo (CAPTCHA), brave (too many requests)" in str(e.value)


async def test_a_second_request_that_breaks_reports_the_first_refusal():
    provider, asked = _instance(CAPTCHA, httpx.ReadTimeout("slow"))
    with pytest.raises(RuntimeError, match="duckduckgo"):
        await provider.search("tea", 5)
    assert len(asked) == 2


async def test_no_second_request_without_time_for_it():
    provider, asked = _instance(CAPTCHA)
    provider._timeout = 1.0
    with pytest.raises(RuntimeError, match="duckduckgo"):
        await provider.search("tea", 5)
    assert asked == [None]
