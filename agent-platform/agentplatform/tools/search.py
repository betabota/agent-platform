"""Web search for A2. Every request goes through the policy-checked egress (ctx.web_fetch).

wikipedia: free, no key (encyclopedic sources only). brave: whole web, needs AP_SEARCH_API_KEY."""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from urllib.parse import quote, quote_plus

from ..config import get_settings
from ..errors import AgentError




@dataclass
class Hit:
    title: str
    url: str
    snippet: str


def _strip(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def parse_wikipedia(payload: str, lang: str) -> list[Hit]:
    data = json.loads(payload)
    return [Hit(r["title"], f"https://{lang}.wikipedia.org/wiki/{quote(r['title'].replace(' ', '_'))}",
                _strip(r.get("snippet", "")))
            for r in (data.get("query") or {}).get("search", [])]


def search(ctx, query: str, n: int = 5) -> list[Hit]:
    cfg = get_settings()
    backend = cfg.search_backend
    if backend == "brave":
        if not cfg.search_api_key:
            raise AgentError("permanent", "search_not_configured", "AP_SEARCH_API_KEY manquant pour Brave Search")
        res = ctx.web_fetch(f"https://api.search.brave.com/res/v1/web/search?q={quote_plus(query)}&count={n}",
                            headers={"Accept": "application/json", "X-Subscription-Token": cfg.search_api_key})
        data = json.loads(res.text)
        return [Hit(r.get("title", ""), r["url"], _strip(r.get("description", "")))
                for r in (data.get("web") or {}).get("results", [])][:n]
    if backend == "wikipedia":
        lang = cfg.search_lang
        res = ctx.web_fetch(f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search&format=json"
                            f"&srlimit={n}&srsearch={quote_plus(query)}")
        return parse_wikipedia(res.text, lang)[:n]
    raise AgentError("permanent", "search_not_configured", f"moteur de recherche inconnu : {backend}")
