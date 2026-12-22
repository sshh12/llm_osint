import pytest

from llm_osint import cache_utils
from llm_osint.tools import search


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def no_cache(monkeypatch, tmp_path):
    monkeypatch.setitem(cache_utils.cache_options, "cache", False)
    monkeypatch.setitem(cache_utils.cache_options, "cache_dir", str(tmp_path))


def test_default_provider_is_serper(monkeypatch):
    monkeypatch.delenv("LLM_OSINT_SEARCH_PROVIDER", raising=False)
    monkeypatch.setenv("SERPER_API_KEY", "s-test")
    tool = search.get_search_tool()
    assert isinstance(tool.func.__self__, search.GoogleSerperSearchWrapper)


def test_keenable_provider_formats_results(monkeypatch):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append((url, headers, json))
        return _Resp({"results": [{"title": "Jane Doe", "url": "https://example.com/jane", "snippet": "Jane\nDoe bio"}]})

    monkeypatch.setenv("KEENABLE_API_KEY", "k-test")
    monkeypatch.setenv("LLM_OSINT_SEARCH_PROVIDER", "keenable")
    monkeypatch.setattr(search.requests, "post", fake_post)

    out = search.get_search_tool(k=3).func('"Jane Doe" site:example.com')

    assert out == "Jane Doe: Jane Doe bio (link https://example.com/jane)"
    url, headers, body = calls[0]
    assert url == search.KEENABLE_SEARCH_URL
    assert headers["X-API-Key"] == "k-test"
    assert body == {"query": '"Jane Doe" site:example.com', "max_results": 3}


def test_keenable_requires_key(monkeypatch):
    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    with pytest.raises(ValueError):
        search.get_search_tool(provider="keenable")


def test_unknown_provider(monkeypatch):
    with pytest.raises(ValueError):
        search.get_search_tool(provider="bing")


def test_firecrawl_provider_formats_results_with_key(monkeypatch):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append((url, headers, json))
        return _Resp(
            {
                "success": True,
                "data": {
                    "web": [
                        {
                            "title": "Jane Doe",
                            "url": "https://example.com/jane",
                            "description": "Jane\nDoe bio",
                        }
                    ]
                },
            }
        )

    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test")
    monkeypatch.setenv("LLM_OSINT_SEARCH_PROVIDER", "firecrawl")
    monkeypatch.setattr(search.requests, "post", fake_post)

    out = search.get_search_tool(k=4).func('"Jane Doe" site:example.com')

    assert out == "Jane Doe: Jane Doe bio (link https://example.com/jane)"
    url, headers, body = calls[0]
    assert url == search.FIRECRAWL_SEARCH_URL
    assert headers["Authorization"] == "Bearer fc-test"
    assert body == {"query": '"Jane Doe" site:example.com', "limit": 4, "origin": "llm_osint"}


def test_firecrawl_provider_works_keyless(monkeypatch):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append((url, headers, json))
        return _Resp({"success": True, "data": {"web": []}})

    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    monkeypatch.setattr(search.requests, "post", fake_post)

    out = search.get_search_tool(provider="firecrawl", k=2).func("jane doe")

    assert out == "No good results found"
    _, headers, _ = calls[0]
    assert "Authorization" not in headers


def test_firecrawl_search_handles_api_error(monkeypatch):
    def fake_post(url, headers=None, json=None, timeout=None):
        return _Resp({"success": False, "error": "rate limit exceeded"})

    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    monkeypatch.setattr(search.requests, "post", fake_post)

    out = search.get_search_tool(provider="firecrawl").func("jane doe")
    assert "Search failed" in out
    assert "rate limit exceeded" in out


def test_firecrawl_scrape_provider(monkeypatch):
    from llm_osint import link_scraping

    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append((url, headers, json))
        return _Resp({"success": True, "data": {"html": "<p>Jane Doe profile</p>"}})

    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-scrape-test")
    monkeypatch.setenv("LLM_OSINT_SCRAPE_PROVIDER", "firecrawl")
    monkeypatch.setattr(link_scraping.requests, "post", fake_post)

    out = link_scraping.scrape_text("https://example.com/jane")

    assert out == "<p>Jane Doe profile</p>"
    url, headers, body = calls[0]
    assert url == link_scraping.FIRECRAWL_SCRAPE_URL
    assert headers["Authorization"] == "Bearer fc-scrape-test"
    assert body == {"url": "https://example.com/jane", "formats": ["html"], "origin": "llm_osint"}


def test_scrape_provider_defaults_to_scrapingbee(monkeypatch):
    from llm_osint import link_scraping

    calls = []

    def fake_get(url=None, params=None):
        calls.append((url, params))
        resp = _Resp({})
        resp.text = "<p>Bee</p>"
        return resp

    monkeypatch.delenv("LLM_OSINT_SCRAPE_PROVIDER", raising=False)
    monkeypatch.setenv("SCRAPINGBEE_API_KEY", "sb-test")
    monkeypatch.setattr(link_scraping.requests, "get", fake_get)

    assert link_scraping.scrape_text("https://example.com/a") == "<p>Bee</p>"
    assert calls[0][0] == "https://app.scrapingbee.com/api/v1/"
