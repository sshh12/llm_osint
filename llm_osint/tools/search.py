import os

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


FIRECRAWL_SEARCH_URL = "https://api.firecrawl.dev/v2/search"
FIRECRAWL_ORIGIN = "llm_osint"


@cache_utils.cache_func
def _firecrawl_search(query: str, k: int) -> str:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    api_key = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        resp = requests.post(
            FIRECRAWL_SEARCH_URL,
            headers=headers,
            json={"query": query, "limit": k, "origin": FIRECRAWL_ORIGIN},
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("success") is False:
            raise ValueError(payload.get("error") or "Firecrawl search failed")
        data = payload.get("data") or {}
        results = data.get("web", []) if isinstance(data, dict) else data
    except Exception as e:
        return f"Search failed for {query!r}: {e}. Try a simpler query."

    snippets = [
        f'{r.get("title", "")}: {" ".join((r.get("description") or r.get("snippet") or "").split())} (link {r["url"]})'
        for r in results[:k]
        if isinstance(r, dict) and r.get("url")
    ]
    if len(snippets) == 0:
        return "No good results found"
    return "\n\n".join(snippets)


class FirecrawlSearchWrapper:
    """Search with Firecrawl (https://docs.firecrawl.dev/api-reference/endpoint/search) instead of Serper.

    Uses FIRECRAWL_API_KEY when set; otherwise runs keyless within Firecrawl's daily per-IP limits.
    Firecrawl accepts quotes and site: in queries, so no sanitizing is needed.
    """

    def __init__(self, k: int = 10):
        self.k = k

    def run(self, query: str) -> str:
        return _firecrawl_search(query, self.k)


def get_search_tool(provider: str = None, **kwargs) -> Tool:
    """Build the search tool.

    `provider` is "serper" (default), "keenable", or "firecrawl". When not passed,
    it is read from the LLM_OSINT_SEARCH_PROVIDER env var, falling back to "serper".
    """
    provider = (provider or os.environ.get("LLM_OSINT_SEARCH_PROVIDER") or "serper").lower()
    if provider == "keenable":
        search = KeenableSearchWrapper(**kwargs)
    elif provider == "firecrawl":
        search = FirecrawlSearchWrapper(**kwargs)
    elif provider == "serper":
        search = GoogleSerperSearchWrapper(**kwargs)
    else:
        raise ValueError(f"Unknown search provider {provider!r}; use 'serper', 'keenable', or 'firecrawl'")
    return Tool(
        name="search_term",
        func=search.run,
        description="useful for when you need to find information about general things, names, usernames, places, etc. the input should be a search term",
    )
