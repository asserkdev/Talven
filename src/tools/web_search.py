"""Resilient public-web search with structured and HTML fallbacks."""
from __future__ import annotations

import html
import re
from urllib.parse import parse_qs, unquote, urlparse
from typing import Any, Dict, List

import requests


class WebSearchTool:
    """Search Wikipedia first when requested, then use two DuckDuckGo formats."""

    USER_AGENT = "ForgeAI/2.0 (+local development assistant)"

    def validate(self, inputs: Dict[str, Any]) -> bool:
        source = str(inputs.get("source", "auto")).lower()
        return bool(str(inputs.get("query", "")).strip()) and source in {"auto", "wikipedia", "web"}

    def execute(self, project_id, inputs, project_path=None):
        query = str(inputs.get("query", "")).strip()
        source = str(inputs.get("source", "auto")).lower()
        if not self.validate(inputs):
            return {"success": False, "error": "Invalid web search inputs"}
        try:
            if source == "wikipedia":
                return self._wikipedia(query)
            if source == "web":
                return self._web(query)
            wiki = self._wikipedia(query)
            return wiki if wiki.get("results") else self._web(query)
        except requests.RequestException as exc:
            return {"success": False, "error": f"Web request failed: {exc}"}

    @classmethod
    def _wikipedia(cls, query: str) -> Dict[str, Any]:
        response = requests.get("https://en.wikipedia.org/w/api.php", params={
            "action": "query", "generator": "search", "gsrsearch": query,
            "gsrnamespace": 0, "gsrlimit": 5, "prop": "extracts|info",
            "exintro": 1, "explaintext": 1, "inprop": "url", "format": "json",
        }, timeout=15, headers={"User-Agent": cls.USER_AGENT})
        response.raise_for_status()
        pages = response.json().get("query", {}).get("pages", {}).values()
        return {"success": True, "source": "Wikipedia", "query": query, "results": [
            {"title": page.get("title", ""), "url": page.get("fullurl", "https://en.wikipedia.org/"),
             "snippet": page.get("extract", "")[:1200], "source": "Wikipedia"}
            for page in pages
        ]}

    @classmethod
    def _web(cls, query: str) -> Dict[str, Any]:
        api = requests.get("https://api.duckduckgo.com/", params={"q": query, "format": "json", "no_html": 1, "no_redirect": 1}, timeout=15, headers={"User-Agent": cls.USER_AGENT})
        api.raise_for_status()
        data = api.json()
        results: List[Dict[str, str]] = []
        if data.get("AbstractURL"):
            results.append({"title": data.get("Heading") or query, "url": data["AbstractURL"], "snippet": data.get("AbstractText", "")[:1200], "source": "DuckDuckGo"})
        for topic in data.get("RelatedTopics", []):
            items = topic.get("Topics", []) if isinstance(topic, dict) and "Topics" in topic else [topic]
            for item in items:
                if isinstance(item, dict) and item.get("FirstURL"):
                    results.append({"title": item.get("Text", "")[:160], "url": item["FirstURL"], "snippet": item.get("Text", "")[:1200], "source": "DuckDuckGo"})
                if len(results) >= 5:
                    break
            if len(results) >= 5:
                break
        if not results:
            results = cls._html_fallback(query)
        return {"success": True, "source": "Web", "query": query, "results": results[:5]}

    @classmethod
    def _html_fallback(cls, query: str) -> List[Dict[str, str]]:
        response = requests.get("https://html.duckduckgo.com/html/", params={"q": query}, timeout=15, headers={"User-Agent": cls.USER_AGENT})
        response.raise_for_status()
        matches = re.findall(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', response.text, flags=re.I | re.S)
        results = []
        for href, title in matches[:5]:
            parsed = parse_qs(urlparse(html.unescape(href)).query)
            url = unquote(parsed.get("uddg", [href])[0])
            results.append({"title": html.unescape(re.sub(r"<.*?>", "", title)).strip(), "url": url, "snippet": "", "source": "DuckDuckGo"})
        return results
