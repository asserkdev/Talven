"""Real web search and readable page extraction for Talven.

A general query must not be answered from Wikipedia or DuckDuckGo's
instant-answer API alone.  This module provides:

* configurable real search providers (Brave, Tavily, Exa);
* a DuckDuckGo HTML fallback that really parses titles, URLs, snippets and
  result positions;
* an explicit failure taxonomy — a timeout, bad key, quota error, blocked
  response, offline machine, malformed payload, and a genuine empty result are
  different outcomes and are never collapsed into "no results";
* bounded caching, pagination where the provider supports it, and result
  metadata (domain, source, published date only when actually supplied).

Network access is read-only: Talven never submits forms, purchases, or
authenticates on the user's behalf here.
"""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import requests


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE = PROJECT_ROOT / "data" / "search_cache.json"
DEFAULT_SETTINGS = PROJECT_ROOT / "data" / "talven_settings.json"
USER_AGENT = "Talven/2.1 (+local desktop research assistant)"
MAX_RESULTS = 20


class SearchError(Exception):
    def __init__(self, code: str, message: str, *, status: int = 0, retryable: bool = False):
        self.code = code
        self.message = message
        self.status = status
        self.retryable = retryable
        super().__init__(message)


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    source: str = ""
    domain: str = ""
    published: str = ""
    retrieved: str = ""
    position: int = 0
    score: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        data = {
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
            "source": self.source or self.domain,
            "domain": self.domain,
            "retrieved": self.retrieved or time.strftime("%Y-%m-%dT%H:%M:%S"),
            "position": self.position,
        }
        if self.published:
            data["published"] = self.published
        if self.score is not None:
            data["score"] = self.score
        return data


# ── configuration ──────────────────────────────────────────────────────────

def load_search_settings(path: Path | str = DEFAULT_SETTINGS) -> Dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def search_config(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    settings = settings if isinstance(settings, dict) else load_search_settings()
    env = os.environ
    provider = str(
        env.get("TALVEN_SEARCH_PROVIDER")
        or settings.get("web_search_provider")
        or "auto"
    ).strip().lower()
    keys = {
        "brave": env.get("BRAVE_API_KEY") or settings.get("brave_api_key") or "",
        "tavily": env.get("TAVILY_API_KEY") or settings.get("tavily_api_key") or "",
        "exa": env.get("EXA_API_KEY") or settings.get("exa_api_key") or "",
    }
    return {"provider": provider, "keys": {k: str(v or "").strip() for k, v in keys.items()}}


def provider_status(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Connectivity/key status for the Settings diagnostics panel."""
    config = search_config(settings)
    configured = [name for name, key in config["keys"].items() if key]
    return {
        "provider": config["provider"],
        "configured_providers": configured,
        "active": (
            config["provider"] if config["provider"] in configured
            else (configured[0] if config["provider"] == "auto" and configured else "duckduckgo-html")
        ),
        "keys_present": {name: bool(key) for name, key in config["keys"].items()},
        "note": (
            "Keys are stored in Settings. Without a provider key Talven uses the "
            "public DuckDuckGo HTML endpoint, which can rate-limit."
        ),
    }


# ── cache ──────────────────────────────────────────────────────────────────
class SearchCache:
    def __init__(self, path: Path | str = DEFAULT_CACHE, ttl: int = 600) -> None:
        self.path = Path(path)
        self.ttl = int(ttl)
        self._lock = threading.Lock()

    def _read(self) -> Dict[str, Any]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            item = self._read().get(key)
        if not isinstance(item, dict):
            return None
        if time.time() - float(item.get("at", 0)) > self.ttl:
            return None
        payload = item.get("payload")
        return payload if isinstance(payload, dict) else None

    def put(self, key: str, payload: Dict[str, Any]) -> None:
        with self._lock:
            data = self._read()
            data[key] = {"at": time.time(), "payload": payload}
            if len(data) > 200:
                # Keep the newest 150 entries.
                ordered = sorted(data.items(), key=lambda pair: pair[1].get("at", 0), reverse=True)
                data = dict(ordered[:150])
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
            try:
                tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass


# ── HTTP helper ────────────────────────────────────────────────────────────
def _request_json(method: str, url: str, *, params=None, data=None, headers=None,
                  timeout: int = 20) -> Any:
    try:
        response = requests.request(
            method, url, params=params, json=data, headers=headers, timeout=timeout,
        )
    except requests.Timeout as exc:
        raise SearchError("timeout", f"Search provider timed out: {exc}", retryable=True)
    except requests.ConnectionError as exc:
        text = str(exc).lower()
        if "getaddrinfo" in text or "name resolution" in text or "nodename" in text:
            raise SearchError("offline", "No internet connection (DNS lookup failed).", retryable=True)
        raise SearchError("connection_error", f"Could not connect to the search provider: {exc}", retryable=True)
    except requests.RequestException as exc:
        raise SearchError("request_failed", str(exc), retryable=True)

    status = response.status_code
    if status in (401, 403):
        raise SearchError("invalid_key", f"The provider rejected the API key (HTTP {status}).", status=status)
    if status == 429:
        raise SearchError("quota", "The search provider's rate limit or quota was reached (HTTP 429).",
                          status=status, retryable=True)
    if status >= 500:
        raise SearchError("provider_error", f"The search provider failed (HTTP {status}).",
                          status=status, retryable=True)
    if status >= 400:
        raise SearchError("bad_request", f"Search provider rejected the request (HTTP {status}).",
                          status=status)
    try:
        return response.json()
    except ValueError:
        raise SearchError("malformed_response", "The search provider returned a non-JSON response.")


def _domain(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def _result(title: str, url: str, snippet: str, source: str, position: int,
            published: str = "", score: Optional[float] = None) -> Optional[SearchResult]:
    url = str(url or "").strip()
    if not url.startswith(("http://", "https://")):
        return None
    return SearchResult(
        title=re.sub(r"\s+", " ", html.unescape(str(title or url))).strip()[:300],
        url=url,
        snippet=re.sub(r"\s+", " ", html.unescape(str(snippet or ""))).strip()[:1200],
        source=str(source or ""),
        domain=_domain(url),
        published=str(published or "")[:40],
        retrieved=time.strftime("%Y-%m-%dT%H:%M:%S"),
        position=position,
        score=score,
    )


# ── providers ──────────────────────────────────────────────────────────────
def _brave(query: str, key: str, count: int, page: int) -> Tuple[List[SearchResult], Dict[str, Any]]:
    offset = max(0, (page - 1) * count)
    payload = _request_json(
        "GET", "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": count, "offset": offset, "safesearch": "moderate"},
        headers={"Accept": "application/json", "X-Subscription-Token": key,
                 "User-Agent": USER_AGENT},
    )
    results = []
    for index, item in enumerate((payload.get("web") or {}).get("results", []) or []):
        if not isinstance(item, dict):
            continue
        parsed = _result(
            item.get("title", ""), item.get("url", ""), item.get("description", ""),
            "Brave", offset + index + 1, item.get("age", "") or item.get("page_age", ""),
        )
        if parsed:
            results.append(parsed)
    return results, {"provider": "brave", "total": len(results), "pagination": "offset"}


def _tavily(query: str, key: str, count: int, page: int) -> Tuple[List[SearchResult], Dict[str, Any]]:
    payload = _request_json(
        "POST", "https://api.tavily.com/search",
        data={"api_key": key, "query": query, "max_results": count,
              "search_depth": "basic", "include_answer": False},
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    results = []
    for index, item in enumerate(payload.get("results", []) or []):
        if not isinstance(item, dict):
            continue
        parsed = _result(
            item.get("title", ""), item.get("url", ""), item.get("content", ""),
            "Tavily", index + 1, item.get("published_date", ""),
            float(item["score"]) if isinstance(item.get("score"), (int, float)) else None,
        )
        if parsed:
            results.append(parsed)
    return results, {
        "provider": "tavily", "total": len(results),
        "pagination": "not_supported" if page > 1 else "none",
        "note": "Tavily returns a bounded top result set; increase result count to see more." if page > 1 else "",
    }


def _exa(query: str, key: str, count: int, page: int) -> Tuple[List[SearchResult], Dict[str, Any]]:
    offset = max(0, (page - 1) * count)
    payload = _request_json(
        "POST", "https://api.exa.ai/search",
        data={"query": query, "numResults": count, "start": offset,
              "contents": {"text": {"maxCharacters": 600}}},
        headers={"x-api-key": key, "Content-Type": "application/json",
                 "User-Agent": USER_AGENT},
    )
    results = []
    for index, item in enumerate(payload.get("results", []) or []):
        if not isinstance(item, dict):
            continue
        text = item.get("text") or item.get("summary") or ""
        parsed = _result(
            item.get("title", ""), item.get("url", ""), text,
            "Exa", offset + index + 1, item.get("publishedDate", ""),
            float(item["score"]) if isinstance(item.get("score"), (int, float)) else None,
        )
        if parsed:
            results.append(parsed)
    return results, {"provider": "exa", "total": len(results), "pagination": "offset"}


class _DuckDuckGoParser(HTMLParser):
    """Small, dependency-free parser for the DuckDuckGo HTML endpoint.

    DuckDuckGo emits the title anchor and the snippet anchor as siblings:

        <a class="result__a" href="...">Title</a>
        <a class="result__snippet">Snippet</a>

    The previous version flushed the result when the title anchor closed, so
    the snippet was always lost.  This keeps one pending result alive until the
    next title starts (or the document ends).
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: List[Dict[str, str]] = []
        self._pending: Optional[Dict[str, str]] = None
        self._capture: Optional[str] = None
        self._capture_tag = ""
        self._capture_depth = 0

    def _flush(self) -> None:
        if self._pending is not None and str(self._pending.get("url", "")).strip():
            self.results.append(dict(self._pending))
        self._pending = None

    def finish(self) -> None:
        self._flush()

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if self._capture:
            if tag == self._capture_tag:
                self._capture_depth += 1
            return
        values = {key: value or "" for key, value in attrs}
        classes = values.get("class", "").split()
        if tag == "a" and "result__a" in classes:
            self._flush()
            self._pending = {"url": values.get("href", ""), "title": "", "snippet": ""}
            self._capture, self._capture_tag, self._capture_depth = "title", tag, 1
        elif "result__snippet" in classes and tag in ("a", "div", "td"):
            if self._pending is not None and not self._pending.get("snippet"):
                self._capture, self._capture_tag, self._capture_depth = "snippet", tag, 1

    def handle_endtag(self, tag: str) -> None:
        if not self._capture or tag != self._capture_tag:
            return
        self._capture_depth -= 1
        if self._capture_depth <= 0:
            self._capture = None
            self._capture_tag = ""
            self._capture_depth = 0

    def handle_data(self, data: str) -> None:
        if self._pending is not None and self._capture:
            self._pending[self._capture] = (
                self._pending.get(self._capture, "") + data
            )


def _duckduckgo(query: str, count: int, page: int) -> Tuple[List[SearchResult], Dict[str, Any]]:
    offset = max(0, (page - 1) * count)
    try:
        response = requests.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query, **({"s": offset} if offset else {})},
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
            timeout=20,
        )
    except requests.Timeout as exc:
        raise SearchError("timeout", f"DuckDuckGo timed out: {exc}", retryable=True)
    except requests.ConnectionError as exc:
        raise SearchError("offline", f"No internet connection: {exc}", retryable=True)
    except requests.RequestException as exc:
        raise SearchError("connection_error", str(exc), retryable=True)

    if response.status_code in (403, 429):
        raise SearchError("blocked", "DuckDuckGo blocked or rate-limited this request.", status=response.status_code,
                          retryable=True)
    if response.status_code >= 400:
        raise SearchError("provider_error", f"DuckDuckGo failed (HTTP {response.status_code}).",
                          status=response.status_code, retryable=True)

    parser = _DuckDuckGoParser()
    try:
        parser.feed(response.text)
        parser.finish()
    except Exception as exc:
        raise SearchError("parse_error", f"Could not parse DuckDuckGo results: {exc}")

    results: List[SearchResult] = []
    for item in parser.results:
        href = html.unescape(item.get("url", ""))
        # DDG wraps links as //duckduckgo.com/l/?uddg=<encoded target>
        if href.startswith("//"):
            href = "https:" + href
        parsed = urlparse(href)
        if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
            target = parse_qs(parsed.query).get("uddg", [""])[0]
            href = unquote(target) or href
        result = _result(item.get("title", ""), href, item.get("snippet", ""),
                         "DuckDuckGo", len(results) + 1)
        if result:
            results.append(result)
        if len(results) >= count:
            break
    return results, {"provider": "duckduckgo-html", "total": len(results), "pagination": "offset"}


# ── page extraction ────────────────────────────────────────────────────────
class _ReadableParser(HTMLParser):
    BLOCKED = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "aside"}
    BLOCK_TAGS = {
        "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "article", "pre", "blockquote", "table",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self._skip_depth = 0
        self._parts: List[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in self.BLOCKED:
            self._skip_depth += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self.BLOCKED and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip_depth:
            return
        text = data.strip()
        if text:
            self._parts.append(text + " ")

    def text(self) -> str:
        raw = "".join(self._parts)
        raw = re.sub(r"[ \t]+", " ", raw)
        raw = re.sub(r"\n\s*\n\s*\n+", "\n\n", raw)
        return raw.strip()


def extract_readable_html(markup: str, *, max_chars: int = 20_000) -> Dict[str, str]:
    parser = _ReadableParser()
    try:
        parser.feed(markup)
    except Exception:
        # Fall back to a conservative tag strip rather than failing the read.
        text = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", markup)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        return {"title": "", "text": re.sub(r"\s+", " ", html.unescape(text)).strip()[:max_chars]}
    return {"title": re.sub(r"\s+", " ", parser.title).strip(),
            "text": parser.text()[:max_chars]}


def read_url(url: str, *, max_bytes: int = 1_000_000, timeout: int = 20) -> Dict[str, Any]:
    """Fetch and extract a page with content-type, redirect and size handling."""
    parsed = urlparse(str(url or ""))
    if parsed.scheme not in ("http", "https"):
        raise SearchError("invalid_url", "Only http:// and https:// URLs can be read.")
    try:
        response = requests.get(
            url, timeout=timeout, allow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain"},
            stream=True,
        )
    except requests.Timeout:
        raise SearchError("timeout", "The page took too long to respond.", retryable=True)
    except requests.ConnectionError as exc:
        raise SearchError("offline", f"Could not connect to the page: {exc}", retryable=True)
    except requests.RequestException as exc:
        raise SearchError("request_failed", str(exc), retryable=True)

    if response.status_code in (401, 403):
        raise SearchError("blocked", f"The page refused access (HTTP {response.status_code}).")
    if response.status_code >= 400:
        raise SearchError("http_error", f"The page returned HTTP {response.status_code}.",
                          status=response.status_code)

    content_type = (response.headers.get("Content-Type") or "").lower()
    if "application/pdf" in content_type:
        raise SearchError("unsupported_content", "PDF reading is not available here; open it in a PDF reader.")
    if not any(kind in content_type for kind in ("text/", "application/xhtml", "application/json")):
        raise SearchError("unsupported_content", f"Unsupported content type: {content_type or 'unknown'}")

    chunks: List[bytes] = []
    total = 0
    try:
        for chunk in response.iter_content(65_536):
            if not chunk:
                continue
            chunks.append(chunk)
            total += len(chunk)
            if total >= max_bytes:
                break
    finally:
        response.close()
    raw = b"".join(chunks)
    encoding = response.encoding or "utf-8"
    try:
        text = raw.decode(encoding, errors="replace")
    except LookupError:
        text = raw.decode("utf-8", errors="replace")

    if "json" in content_type:
        extracted = {"title": "", "text": text}
    elif "html" in content_type or text.lstrip().startswith("<"):
        extracted = extract_readable_html(text)
    else:
        extracted = {"title": "", "text": text}
    return {
        "success": True,
        "url": response.url,
        "status": response.status_code,
        "content_type": content_type,
        "title": extracted.get("title", ""),
        "content": extracted.get("text", "")[:20_000],
        "truncated": total >= max_bytes,
        "retrieved": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


# ── public tool ────────────────────────────────────────────────────────────
class WebSearchTool:
    """General web search with provider fallback and honest error reporting."""

    def __init__(self, settings: Optional[Dict[str, Any]] = None,
                 cache: Optional[SearchCache] = None) -> None:
        self.settings = settings if isinstance(settings, dict) else None
        self.cache = cache or SearchCache()

    VALID_SOURCES = {"", "auto", "web", "brave", "tavily", "exa", "duckduckgo", "wikipedia"}

    def validate(self, inputs: Dict[str, Any]) -> bool:
        if not str(inputs.get("query", "")).strip():
            return False
        source = str(inputs.get("source", "") or "").strip().lower()
        return source in self.VALID_SOURCES

    def execute(self, project_id, inputs, project_path=None):
        query = str(inputs.get("query", "")).strip()
        if not query:
            return {"success": False, "error_code": "invalid_input",
                    "error": "A search query is required."}
        try:
            count = min(max(int(inputs.get("count", inputs.get("limit", 8)) or 8), 1), MAX_RESULTS)
            page = max(int(inputs.get("page", 1) or 1), 1)
        except (TypeError, ValueError):
            return {"success": False, "error_code": "invalid_input",
                    "error": "count and page must be numbers."}
        source = str(inputs.get("source", "auto")).lower()
        if source == "wikipedia":
            return self._wikipedia(query, count)

        config = search_config(self.settings)
        provider = source if source in {"brave", "tavily", "exa", "duckduckgo"} else config["provider"]
        if provider in ("auto", "web", ""):
            provider = next((name for name, key in config["keys"].items() if key), "duckduckgo")
        if provider == "duckduckgo":
            provider = "duckduckgo"

        cache_key = f"{provider}|{query.casefold()}|{page}|{count}"
        cached = self.cache.get(cache_key)
        if cached:
            cached = dict(cached)
            cached["cached"] = True
            return cached

        attempts: List[Dict[str, str]] = []
        order = [provider]
        # If a direct provider fails for a non-key reason, try DuckDuckGo once.
        if provider != "duckduckgo":
            order.append("duckduckgo")

        for name in order:
            try:
                if name in ("brave", "tavily", "exa"):
                    key = config["keys"].get(name, "")
                    if not key:
                        attempts.append({"provider": name, "error_code": "missing_api_key",
                                         "error": f"{name.title()} is selected but no API key is configured."})
                        continue
                    fn = {"brave": _brave, "tavily": _tavily, "exa": _exa}[name]
                    results, meta = fn(query, key, count, page)
                else:
                    results, meta = _duckduckgo(query, count, page)
            except SearchError as exc:
                attempts.append({"provider": name, "error_code": exc.code, "error": exc.message})
                if exc.code in {"invalid_key", "invalid_input"}:
                    # Do not hide a configuration problem behind a fallback.
                    break
                continue

            payload = {
                "success": True,
                "query": query,
                "provider": meta.get("provider", name),
                "page": page,
                "count": len(results),
                "results": [result.to_dict() for result in results],
                "retrieved": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "pagination": meta.get("pagination", "none"),
                "note": meta.get("note", ""),
                "attempts": attempts,
            }
            if not results:
                payload.update({
                    "error_code": "empty",
                    "message": ("The provider returned no results for this query. "
                                "Try different or broader terms."),
                })
            self.cache.put(cache_key, payload)
            return payload

        # Every attempt failed. Report the most actionable error.
        last = attempts[-1] if attempts else {
            "error_code": "provider_error", "error": "No search provider was available."}
        return {
            "success": False,
            "error_code": last["error_code"],
            "error": last["error"],
            "attempts": attempts,
            "message": _failure_message(last["error_code"]),
        }

    @staticmethod
    def _wikipedia(query: str, count: int) -> Dict[str, Any]:
        try:
            response = requests.get("https://en.wikipedia.org/w/api.php", params={
                "action": "query", "generator": "search", "gsrsearch": query,
                "gsrnamespace": 0, "gsrlimit": count, "prop": "extracts|info",
                "exintro": 1, "explaintext": 1, "inprop": "url", "format": "json",
            }, timeout=15, headers={"User-Agent": USER_AGENT})
        except requests.Timeout:
            return {"success": False, "error_code": "timeout", "error": "Wikipedia timed out."}
        except requests.RequestException as exc:
            return {"success": False, "error_code": "connection_error", "error": str(exc)}
        if response.status_code >= 400:
            return {"success": False, "error_code": "provider_error",
                    "error": f"Wikipedia returned HTTP {response.status_code}."}
        try:
            pages = response.json().get("query", {}).get("pages", {}).values()
        except ValueError:
            return {"success": False, "error_code": "malformed_response",
                    "error": "Wikipedia returned invalid JSON."}
        results = []
        for index, page in enumerate(pages):
            if not isinstance(page, dict):
                continue
            results.append({
                "title": page.get("title", ""),
                "url": page.get("fullurl", "https://en.wikipedia.org/"),
                "snippet": page.get("extract", "")[:1200],
                "source": "Wikipedia", "domain": "en.wikipedia.org",
                "retrieved": time.strftime("%Y-%m-%dT%H:%M:%S"), "position": index + 1,
            })
        return {"success": True, "query": query, "provider": "wikipedia",
                "results": results, "count": len(results), "page": 1}


def _failure_message(code: str) -> str:
    return {
        "missing_api_key": "No compatible search provider key is configured. Add a Brave, Tavily, or Exa key in Settings, or leave the provider on Auto to use DuckDuckGo.",
        "invalid_key": "The search provider rejected the API key. Replace it in Settings.",
        "quota": "The search provider quota or rate limit was reached. Wait and retry, or use another provider.",
        "timeout": "Web search timed out. Check the connection and retry.",
        "offline": "No internet connection is available. Talven can search the local project instead.",
        "blocked": "The search provider blocked this request. Try a different provider.",
        "malformed_response": "The provider returned an unreadable response; this is not an empty result set.",
        "parse_error": "The provider response could not be parsed; this is not an empty result set.",
        "empty": "The provider returned no results for this query.",
    }.get(code, "Web search failed; this is not an empty result set.")
