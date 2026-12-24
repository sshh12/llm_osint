import pytest

from llm_osint import cache_utils
from llm_osint.tools import search


class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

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


@pytest.fixture
def searchapi(monkeypatch):
    """Answers SearchApi requests with `calls.resp` and records them."""

    class Calls(list):
        resp = None

    calls = Calls()

    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append((url, headers, params))
        return calls.resp

    monkeypatch.setenv("SEARCHAPI_API_KEY", "sa-test")
    monkeypatch.setenv("LLM_OSINT_SEARCH_PROVIDER", "searchapi")
    monkeypatch.setattr(search.requests, "get", fake_get)
    return calls


def _ok(**payload):
    return _Resp({"search_metadata": {"status": "Success"}, **payload})


def test_searchapi_provider_formats_results(searchapi):
    redirect = "https://www.google.com/goto?url=abc"
    searchapi.resp = _ok(
        organic_results=[
            {"title": "No link", "snippet": "skipped"},
            {"title": "Jane Doe", "link": "https://example.com/jane", "domain": "example.com", "snippet": "Jane\nDoe bio"},
            {"title": "Jane's blog", "link": redirect, "domain": "www.jane.dev", "source": "Jane"},
            {"title": "Jane's post", "link": redirect, "source": "Medium"},
            {"title": "Over k", "link": "https://example.com/4"},
        ]
    )

    out = search.get_search_tool(k=3).func('"Jane Doe" site:example.com')

    assert out == (
        "Jane Doe: Jane Doe bio (link https://example.com/jane)\n\n"
        f"Jane's blog (jane.dev):  (link {redirect})\n\n"
        f"Jane's post (Medium):  (link {redirect})"
    )
    url, headers, params = searchapi[0]
    assert url == "https://www.searchapi.io/api/v1/search"
    assert headers == {"Authorization": "Bearer sa-test"}
    assert params == {"engine": "google", "q": '"Jane Doe" site:example.com'}


@pytest.mark.parametrize("payload", [{"error": search.SEARCHAPI_NO_RESULTS}, {"organic_results": []}, {}])
def test_searchapi_empty_search(searchapi, payload):
    searchapi.resp = _ok(**payload)
    assert search.get_search_tool().func("jane") == "No good results found"


@pytest.mark.parametrize(
    "resp, reason",
    [
        (_Resp({"error": "bad key sa-test"}, status_code=401), "HTTP 401"),
        (_Resp({"search_metadata": {"status": "Processing"}, "organic_results": []}), "did not finish"),
        (_Resp({"organic_results": []}), "did not finish"),
        (_Resp({"search_metadata": {"status": "Error"}, "error": search.SEARCHAPI_NO_RESULTS}), "did not finish"),
        (_ok(error="Something else"), "reported an error"),
        (_ok(organic_results=[{"title": "No link"}]), "without links"),
    ],
)
def test_searchapi_failure_is_reported_and_not_cached(monkeypatch, searchapi, resp, reason):
    monkeypatch.setitem(cache_utils.cache_options, "cache", True)
    run = search.get_search_tool().func

    searchapi.resp = resp
    out = run("jane")
    assert out.startswith("Search failed for 'jane'") and reason in out
    assert "sa-test" not in out

    searchapi.resp = _ok(organic_results=[{"title": "Jane", "link": "https://example.com"}])
    assert run("jane") == "Jane:  (link https://example.com)"
    run("jane")
    assert len(searchapi) == 2


@pytest.mark.parametrize("key", [None, " ", "sa test", "sa\u2013test"])
def test_searchapi_requires_valid_key(monkeypatch, key):
    if key is None:
        monkeypatch.delenv("SEARCHAPI_API_KEY", raising=False)
    else:
        monkeypatch.setenv("SEARCHAPI_API_KEY", key)
    with pytest.raises(ValueError, match="SEARCHAPI_API_KEY") as error:
        search.get_search_tool(provider="searchapi")
    assert "test" not in str(error.value)


def test_unknown_provider(monkeypatch):
    with pytest.raises(ValueError):
        search.get_search_tool(provider="bing")
