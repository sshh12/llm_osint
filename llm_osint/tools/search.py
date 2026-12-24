import os
import re

import requests
from langchain.utilities import GoogleSerperAPIWrapper
from langchain.agents import Tool

from llm_osint import cache_utils


# Free Serper plans reject advanced-operator queries (quotes, site:, etc.) with a
# 400; strip the operators the free tier disallows so a query still returns results.
_FREE_PLAN_DISALLOWED = '"'


def _sanitize_query(query: str) -> str:
    cleaned = query.translate({ord(c): " " for c in _FREE_PLAN_DISALLOWED})
    return " ".join(cleaned.split()).strip() or query


class GoogleSerperSearchWrapper(GoogleSerperAPIWrapper):
    @cache_utils.cache_func
    def run(self, query: str) -> str:
        try:
            return super().run(_sanitize_query(query))
        except Exception as e:
            # Never let a single failed search kill the whole agent run; hand the
            # agent a readable message so it can reformulate or try another step.
            return f"Search failed for {query!r}: {e}. Try a simpler query without quotes or operators."

    def _parse_results(self, results: dict) -> str:
        snippets = []

        if results.get("answerBox"):
            answer_box = results.get("answerBox", {})
            if answer_box.get("answer"):
                return answer_box.get("answer")
            elif answer_box.get("snippet"):
                return answer_box.get("snippet").replace("\n", " ")
            elif answer_box.get("snippetHighlighted"):
                return ", ".join(answer_box.get("snippetHighlighted"))

        if results.get("knowledgeGraph"):
            kg = results.get("knowledgeGraph", {})
            title = kg.get("title")
            entity_type = kg.get("type")
            if entity_type:
                snippets.append(f"{title}: {entity_type}.")
            description = kg.get("description")
            if description:
                snippets.append(description)
            for attribute, value in kg.get("attributes", {}).items():
                snippets.append(f"{title} {attribute}: {value}.")

        for result in results["organic"][: self.k]:
            if "snippet" in result:
                snippets.append(f'{result["title"]}: {result["snippet"]} (link {result["link"]})')
            for attribute, value in result.get("attributes", {}).items():
                snippets.append(f'{result["title"]}: {attribute} = {value}.')

        if len(snippets) == 0:
            return "No good results found"

        return "\n\n".join(snippets)


KEENABLE_SEARCH_URL = "https://api.keenable.ai/v1/search"


@cache_utils.cache_func
def _keenable_search(query: str, k: int) -> str:
    try:
        resp = requests.post(
            KEENABLE_SEARCH_URL,
            headers={"X-API-Key": os.environ["KEENABLE_API_KEY"], "Content-Type": "application/json"},
            json={"query": query, "max_results": k},
            timeout=30,
        )
        resp.raise_for_status()
        results = resp.json().get("results", [])
    except Exception as e:
        return f"Search failed for {query!r}: {e}. Try a simpler query."

    snippets = [
        f'{r.get("title", "")}: {" ".join(r.get("snippet", "").split())} (link {r["url"]})'
        for r in results[:k]
        if r.get("url")
    ]
    if len(snippets) == 0:
        return "No good results found"
    return "\n\n".join(snippets)


class KeenableSearchWrapper:
    """Search with Keenable (https://docs.keenable.ai) instead of Serper.

    Needs KEENABLE_API_KEY. Keenable accepts quotes and site: in queries,
    so no sanitizing is needed.
    """

    def __init__(self, k: int = 10):
        if not os.environ.get("KEENABLE_API_KEY"):
            raise ValueError("KEENABLE_API_KEY is not set")
        self.k = k

    def run(self, query: str) -> str:
        return _keenable_search(query, self.k)


SEARCHAPI_SEARCH_URL = "https://www.searchapi.io/api/v1/search"
SEARCHAPI_NO_RESULTS = "Google didn't return any results."
GOOGLE_REDIRECT_PREFIX = "https://www.google.com/goto?"


@cache_utils.cache_func
def _searchapi_search(query: str, k: int) -> str:
    resp = requests.get(
        SEARCHAPI_SEARCH_URL,
        headers={"Authorization": f"Bearer {os.environ['SEARCHAPI_API_KEY'].strip()}"},
        params={"engine": "google", "q": query},
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"SearchApi returned HTTP {resp.status_code}")
    data = resp.json()
    # An unfinished or failed search can also come back as HTTP 200.
    if (data.get("search_metadata") or {}).get("status") != "Success":
        raise RuntimeError("SearchApi did not finish the search")
    error = data.get("error")
    if error and error != SEARCHAPI_NO_RESULTS:
        raise RuntimeError("SearchApi reported an error for this search")

    results = [] if error else data.get("organic_results") or []
    snippets = []
    for r in results:
        link = r.get("link")
        if not link:
            continue
        title = r.get("title") or ""
        site = (r.get("domain") or r.get("source") or "").removeprefix("www.")
        if site and link.startswith(GOOGLE_REDIRECT_PREFIX):
            # Some links are Google redirects that hide the site, so name it.
            title = f"{title} ({site})"
        snippets.append(f'{title}: {" ".join((r.get("snippet") or "").split())} (link {link})')
    if results and not snippets:
        raise RuntimeError("SearchApi returned results without links")
    if len(snippets) == 0:
        return "No good results found"
    return "\n\n".join(snippets[:k])


class SearchApiSearchWrapper:
    """Search Google with SearchApi (https://www.searchapi.io/docs/google) instead of Serper.

    Needs SEARCHAPI_API_KEY. Quotes and site: work in queries, so no sanitizing
    is needed. Each search reads one page, so at most 10 results.
    """

    def __init__(self, k: int = 10):
        key = os.environ.get("SEARCHAPI_API_KEY", "").strip()
        if not key:
            raise ValueError("SEARCHAPI_API_KEY is not set")
        if not re.fullmatch(r"[!-~]+", key):
            raise ValueError("SEARCHAPI_API_KEY contains characters that are not valid in a key")
        self.k = k

    def run(self, query: str) -> str:
        # Caught here and not in the cached function, so a failure is not cached.
        try:
            return _searchapi_search(query, self.k)
        except Exception as e:
            return f"Search failed for {query!r}: {e}. Try a simpler query."


def get_search_tool(provider: str = None, **kwargs) -> Tool:
    """Build the search tool.

    `provider` is "serper" (default), "keenable" or "searchapi". When not passed,
    it is read from the LLM_OSINT_SEARCH_PROVIDER env var, falling back to "serper".
    """
    provider = (provider or os.environ.get("LLM_OSINT_SEARCH_PROVIDER") or "serper").lower()
    if provider == "keenable":
        search = KeenableSearchWrapper(**kwargs)
    elif provider == "searchapi":
        search = SearchApiSearchWrapper(**kwargs)
    elif provider == "serper":
        search = GoogleSerperSearchWrapper(**kwargs)
    else:
        raise ValueError(f"Unknown search provider {provider!r}; use 'serper', 'keenable' or 'searchapi'")
    return Tool(
        name="search_term",
        func=search.run,
        description="useful for when you need to find information about general things, names, usernames, places, etc. the input should be a search term",
    )
