from typing import List, Optional
import requests
import os
from bs4 import BeautifulSoup

from llm_osint import cache_utils

MAX_LINK_LEN = 120
FIRECRAWL_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"
FIRECRAWL_ORIGIN = "llm_osint"


def _scrape_with_firecrawl(url: str) -> str:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    api_key = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    resp = requests.post(
        FIRECRAWL_SCRAPE_URL,
        headers=headers,
        json={"url": url, "formats": ["html"], "origin": FIRECRAWL_ORIGIN},
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("success") is False:
        raise RuntimeError(payload.get("error") or "Firecrawl scrape failed")
    data = payload.get("data") or {}
    return data.get("html") or data.get("markdown") or ""


@cache_utils.cache_func
def scrape_text(url: str, retries: Optional[int] = 2, provider: Optional[str] = None) -> str:
    scrape_provider = (provider or os.environ.get("LLM_OSINT_SCRAPE_PROVIDER") or "scrapingbee").lower()
    if scrape_provider == "firecrawl":
        return _scrape_with_firecrawl(url)
    if scrape_provider != "scrapingbee":
        raise ValueError(f"Unknown scrape provider {scrape_provider!r}; use 'scrapingbee' or 'firecrawl'")
    try:
        resp = requests.get(
            url="https://app.scrapingbee.com/api/v1/",
            params={
                "api_key": os.environ["SCRAPINGBEE_API_KEY"],
                "url": url,
                "premium_proxy": "true",
                "country_code": "us",
            },
        )
    except RuntimeError as e:
        if retries > 0:
            return scrape_text(url, retries=retries - 1, provider=provider)
        else:
            raise e
    return resp.text


def _element_to_text(element) -> str:
    elem_text = element.get_text()
    lines = (line.strip() for line in elem_text.splitlines())
    parts = (phrase.strip() for line in lines for phrase in line.split("  "))
    text = "\n".join(c for c in parts if c)

    links = []
    for link in element.find_all("a", href=True):
        if len(link["href"]) <= MAX_LINK_LEN:
            links.append(link["href"])

    return text + "\n\nLinks: " + " ".join(list(set(links)))


def _chunk_element(element, max_size: int) -> List[str]:
    text = _element_to_text(element)
    if len(text) == 0:
        return []
    if len(text) <= max_size:
        return [text]
    else:
        chunks = []
        for child in element.findChildren(recursive=False):
            chunks.extend(_chunk_element(child, max_size))
        return chunks


def _merge_text_chunks(vals: List[str], max_size: int) -> List[str]:
    combined_strings = []
    current_string = ""

    for s in vals:
        if len(current_string) + len(s) <= max_size:
            current_string += s
        else:
            combined_strings.append(current_string)
            current_string = s

    if current_string:
        combined_strings.append(current_string)

    return combined_strings


def chunk_and_strip_html(raw_html: str, max_size: int) -> List[str]:
    soup = BeautifulSoup(raw_html, features="html.parser")

    for script in soup(["script", "style"]):
        script.extract()

    chunks = _chunk_element(soup, max_size)
    chunks = _merge_text_chunks(chunks, max_size)
    return chunks
