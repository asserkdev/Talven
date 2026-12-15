"""Searchable model catalogue backed by the Hugging Face Hub API.

Only metadata is read from the registry.  Files are downloaded separately by
:mod:`src.core.model_download`, after a compatibility and disk preflight.
Listing a model here never implies that it runs: compatibility is classified by
:mod:`src.core.model_fit`.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import requests


HF_API = "https://huggingface.co/api"
HF_SITE = "https://huggingface.co"
USER_AGENT = "Talven/2.1 (+local desktop model manager)"

_QUANT_RE = re.compile(r"(?i)\b(IQ\d(?:_[A-Z0-9]+)*|Q\d(?:_[A-Z0-9]+)*|F16|BF16|F32|Q8_0)\b")
_PARAM_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*[x×]?\s*([bBmM])\b")


class CatalogError(Exception):
    def __init__(self, code: str, message: str, *, status: int = 0):
        self.code = code
        self.message = message
        self.status = status
        super().__init__(message)


@dataclass
class ModelFile:
    path: str
    size: Optional[int] = None
    sha256: Optional[str] = None
    shard: int = 0
    shard_total: int = 1

    @property
    def is_gguf(self) -> bool:
        return self.path.lower().endswith(".gguf")

    @property
    def quant(self) -> str:
        match = _QUANT_RE.search(Path(self.path).stem)
        return match.group(1).upper() if match else ""

    @property
    def size_mib(self) -> Optional[float]:
        return round(self.size / (1024 * 1024), 1) if self.size else None


@dataclass
class ModelSummary:
    id: str
    title: str
    publisher: str = ""
    downloads: int = 0
    likes: int = 0
    tags: List[str] = field(default_factory=list)
    pipeline_tag: str = ""
    library: str = ""
    updated: str = ""
    gated: Any = False
    private: bool = False
    gguf: bool = False
    uncensored_label: str = ""
    uncensored_evidence: List[str] = field(default_factory=list)
    files: List[ModelFile] = field(default_factory=list)
    license: str = ""
    model_card_excerpt: str = ""
    url: str = ""
    context_length: Optional[int] = None
    context_source: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "title": self.title, "publisher": self.publisher,
            "downloads": self.downloads, "likes": self.likes, "tags": self.tags,
            "pipeline_tag": self.pipeline_tag, "library": self.library,
            "updated": self.updated, "gated": self.gated, "private": self.private,
            "gguf": self.gguf,
            "uncensored_label": self.uncensored_label,
            "uncensored_evidence": self.uncensored_evidence,
            "files": [vars(item) | {"quant": item.quant, "size_mib": item.size_mib}
                      for item in self.files],
            "license": self.license,
            "model_card_excerpt": self.model_card_excerpt[:1200],
            "url": self.url or f"{HF_SITE}/{self.id}",
            "context_length": self.context_length,
            "context_source": self.context_source,
            "metadata": self.metadata_provenance(),
        }

    def metadata_provenance(self) -> Dict[str, Any]:
        """Split what the registry *reports* from what the publisher *claims*.

        File names, sizes, digests, download counts and timestamps come from the
        registry response.  An "uncensored" label, a licence copied from a model
        card, or a context length taken from free text are publisher claims, not
        independent verification.  In particular, no metadata can prove a model
        never refuses; only a local behavioural test can.
        """
        verified_files = [
            {"path": item.path, "size": item.size, "sha256": item.sha256}
            for item in self.files
            if item.is_gguf and item.size is not None
        ]
        has_digest = any(item.get("sha256") for item in verified_files)
        return {
            "registry_reported": {
                "id": self.id,
                "publisher": self.publisher,
                "downloads": self.downloads,
                "likes": self.likes,
                "updated": self.updated,
                "gated": self.gated,
                "files": verified_files,
                "has_checksum": has_digest,
            },
            "publisher_claimed": {
                "uncensored_label": self.uncensored_label,
                "uncensored_evidence": self.uncensored_evidence,
                "license": self.license,
                "context_length": self.context_length if self.context_source != "registry config" else None,
                "description": self.model_card_excerpt[:600],
            },
            "inferred": {
                "parameters": _params_from_id(self.id),
                "context_length": self.context_length if self.context_source == "registry config" else None,
            },
            "refusal_behaviour_verified": False,
            "note": (
                "Registry-reported facts are not independently guaranteed. A publisher's "
                "'uncensored' label is not proof that the model never refuses; only a "
                "local behavioural test can show that."
            ),
        }


def _params_from_id(model_id: str) -> Optional[float]:
    match = _PARAM_RE.search(model_id.replace("-", " "))
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2).lower()
    return value * (1_000_000_000 if unit == "b" else 1_000_000)


def _uncensored_label(tags: Iterable[str], card_text: str) -> tuple[str, List[str]]:
    tag_set = {str(tag).casefold() for tag in tags}
    lowered = card_text.casefold()
    evidence: List[str] = []
    for tag in ("uncensored", "abliterated", "unfiltered", "low-refusal", "uncensored-model"):
        if tag in tag_set:
            evidence.append(f"registry tag: {tag}")
    for phrase in ("uncensored", "abliterated", "low refusal", "low-refusal", "unfiltered",
                   "less restrictive", "less-restrictive", "no refusals"):
        if phrase in lowered:
            evidence.append(f"model card mentions: {phrase}")
    if not evidence:
        return "", []
    if any(item.startswith("registry tag") or "card mentions" in item for item in evidence):
        if "fine-tune" in lowered or "finetune" in lowered:
            return "Less-restrictive fine-tune", evidence[:5]
        return "Publisher-described as uncensored", evidence[:5]
    return "Unverified claim", evidence[:5]


_CONTEXT_KEYS = (
    "max_position_embeddings", "max_sequence_length", "context_length",
    "n_ctx", "seq_length", "n_ctx_train",
)


def _context_length(payload: Dict[str, Any], card: Dict[str, Any]) -> tuple[Optional[int], str]:
    """Best-effort context window with the source that stated it."""
    config = payload.get("config")
    sources = []
    if isinstance(config, dict):
        sources.append((config, "registry config"))
    sources.append((card, "model card"))
    for source, label in sources:
        for key in _CONTEXT_KEYS:
            try:
                value = int(source.get(key))
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value, label
    text = " ".join(str(card.get(key, "")) for key in ("description", "summary"))
    match = re.search(r"(?i)(\d{3,6})\s*(?:token|context)", text)
    if match:
        return int(match.group(1)), "model card text"
    return None, ""


def _license_from_card(card: Dict[str, Any], tags: Iterable[str]) -> str:
    data = card.get("cardData") if isinstance(card.get("cardData"), dict) else {}
    license_value = data.get("license")
    if isinstance(license_value, list):
        license_value = ", ".join(str(item) for item in license_value)
    if license_value:
        return str(license_value)
    for tag in tags:
        if str(tag).startswith("license:"):
            return str(tag).split(":", 1)[1]
    return ""


def normalize_model(payload: Dict[str, Any], *, with_files: bool = False) -> ModelSummary:
    model_id = str(payload.get("id") or payload.get("modelId") or "").strip()
    if not model_id:
        raise CatalogError("malformed_response", "The registry returned a model without an id.")
    tags = [str(tag) for tag in (payload.get("tags") or []) if str(tag).strip()]
    card = payload.get("cardData") if isinstance(payload.get("cardData"), dict) else {}
    card_text = ""
    for key in ("model-index", "description"):
        if isinstance(card.get(key), str):
            card_text += " " + card[key]
    siblings = payload.get("siblings") or []
    files: List[ModelFile] = []
    for sibling in siblings:
        if not isinstance(sibling, dict):
            continue
        name = str(sibling.get("rfilename") or sibling.get("path") or "")
        if not name:
            continue
        size = sibling.get("size")
        if size is None and isinstance(sibling.get("lfs"), dict):
            size = sibling["lfs"].get("size")
        sha = sibling.get("sha256")
        if sha is None and isinstance(sibling.get("lfs"), dict):
            sha = sibling["lfs"].get("sha256")
        files.append(ModelFile(path=name, size=int(size) if size else None,
                               sha256=str(sha) if sha else None))
    gguf_files = [item for item in files if item.is_gguf]
    for item in gguf_files:
        shard_match = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", item.path, re.I)
        if shard_match:
            item.shard = int(shard_match.group(1))
            item.shard_total = int(shard_match.group(2))
    label, evidence = _uncensored_label(tags, card_text)
    license_text = _license_from_card(payload, tags)
    context_length, context_source = _context_length(payload, card)
    return ModelSummary(
        id=model_id,
        title=model_id.split("/")[-1],
        publisher=model_id.split("/")[0] if "/" in model_id else "",
        downloads=int(payload.get("downloads") or 0),
        likes=int(payload.get("likes") or 0),
        tags=tags,
        pipeline_tag=str(payload.get("pipeline_tag") or ""),
        library=str(payload.get("library_name") or ""),
        updated=str(payload.get("lastModified") or payload.get("last_modified") or ""),
        gated=payload.get("gated", False),
        private=bool(payload.get("private", False)),
        gguf=bool(gguf_files) or "gguf" in {tag.casefold() for tag in tags},
        uncensored_label=label,
        uncensored_evidence=evidence,
        files=files if with_files else gguf_files,
        license=license_text,
        model_card_excerpt=_card_excerpt(payload),
        context_length=context_length,
        context_source=context_source,
        url=f"{HF_SITE}/{model_id}",
    )


def _card_excerpt(payload: Dict[str, Any]) -> str:
    card = payload.get("cardData")
    if isinstance(card, dict):
        for key in ("description", "summary", "model-index"):
            value = card.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:1000]
    text = payload.get("readme") or payload.get("description") or ""
    return str(text)[:1000]


class ModelCatalog:
    """Hugging Face catalogue client with search, filters, and pagination."""

    def __init__(self, *, timeout: int = 20, session: Optional[requests.Session] = None) -> None:
        self.timeout = timeout
        self.session = session or requests.Session()

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = f"{HF_API}{path}"
        try:
            response = self.session.get(url, params=params, timeout=self.timeout,
                                        headers={"User-Agent": USER_AGENT})
        except requests.Timeout as exc:
            raise CatalogError("timeout", f"The model registry timed out: {exc}")
        except requests.ConnectionError as exc:
            raise CatalogError("offline", "No internet connection to the model registry.")
        except requests.RequestException as exc:
            raise CatalogError("request_failed", str(exc))
        if response.status_code == 401:
            raise CatalogError("authentication_required", "This repository requires a Hugging Face token.", status=401)
        if response.status_code == 429:
            raise CatalogError("rate_limited", "The model registry rate limit was reached.", status=429)
        if response.status_code >= 500:
            raise CatalogError("provider_error", f"The model registry failed (HTTP {response.status_code}).",
                               status=response.status_code)
        if response.status_code >= 400:
            raise CatalogError("bad_request", f"The model registry rejected the request (HTTP {response.status_code}).",
                               status=response.status_code)
        try:
            return response.json()
        except ValueError:
            raise CatalogError("malformed_response", "The model registry returned invalid JSON.")

    def search(
        self,
        query: str = "",
        *,
        page: int = 1,
        limit: int = 20,
        sort: str = "downloads",
        gguf_only: bool = True,
        uncensored_only: bool = False,
        category: str = "all",
        verified_only: bool = False,
        pipeline_tag: str = "",
        license_filter: str = "",
        min_params: Optional[float] = None,
        max_params: Optional[float] = None,
    ) -> Dict[str, Any]:
        page = max(1, int(page or 1))
        limit = min(max(int(limit or 20), 1), 50)
        category = str(category or "all").strip().casefold()
        if category not in {"all", "uncensored", "verified"}:
            category = "all"
        if category == "uncensored":
            uncensored_only = True
        if category == "verified":
            verified_only = True
        params: Dict[str, Any] = {
            "limit": limit,
            "sort": sort if sort in {"downloads", "likes", "lastModified", "createdAt"} else "downloads",
            "direction": -1,
            "full": "true",
            "config": "false",
        }
        if page > 1:
            params["skip"] = (page - 1) * limit
        if query.strip():
            params["search"] = query.strip()
        filters = []
        if gguf_only:
            filters.append("gguf")
        if uncensored_only:
            filters.append("uncensored")
        if pipeline_tag:
            params["pipeline_tag"] = pipeline_tag
        if filters:
            params["filter"] = filters

        raw = self._get("/models", params)
        if not isinstance(raw, list):
            raise CatalogError("malformed_response", "The registry did not return a model list.")
        hardware = None
        items: List[ModelSummary] = []
        for payload in raw:
            if not isinstance(payload, dict):
                continue
            try:
                item = normalize_model(payload)
            except CatalogError:
                continue
            if uncensored_only and not item.uncensored_label:
                continue
            if verified_only:
                gguf_files = [entry for entry in item.files if entry.is_gguf]
                if not gguf_files or not all(entry.sha256 and entry.size for entry in gguf_files):
                    continue
            if license_filter and license_filter.casefold() not in item.license.casefold():
                continue
            params_count = _params_from_id(item.id)
            if min_params is not None and params_count is not None and params_count < min_params:
                continue
            if max_params is not None and params_count is not None and params_count > max_params:
                continue
            item_dict = item.to_dict()
            item_dict["parameters"] = params_count
            if hardware is None:
                try:
                    from src.core.hardware import detect_hardware
                    hardware = detect_hardware()
                except Exception:
                    hardware = {}
            try:
                from src.core.model_fit import estimate_fit
                item_dict["fit"] = estimate_fit(
                    [vars(file) | {"quant": file.quant} for file in item.files],
                    context_size=item.context_length,
                    hardware=hardware,
                )
            except Exception as exc:
                item_dict["fit"] = {"verdict": "unknown", "note": f"Fit estimate unavailable: {exc}"}
            items.append(item_dict)
        return {
            "success": True,
            "query": query,
            "page": page,
            "limit": limit,
            "count": len(items),
            "has_more": len(raw) >= limit,
            "category": category,
            "categories": [
                {"id": "all", "label": "All GGUF repositories"},
                {"id": "uncensored", "label": "Uncensored / less-restrictive (publisher label)"},
                {"id": "verified", "label": "Checksummed files only"},
            ],
            "results": items,
            "source": "Hugging Face Hub API",
            "verified_metadata": "File names, sizes and digests come from the registry. "
                                 "Parameters are inferred from the repository name when the card does not state them.",
            "metadata_note": "An 'uncensored' label is a publisher claim, not proof that a model never refuses.",
        }

    def details(self, model_id: str, *, token: str = "") -> Dict[str, Any]:
        model_id = str(model_id or "").strip()
        if not model_id:
            raise CatalogError("invalid_input", "A model id is required.")
        headers = {"User-Agent": USER_AGENT}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = self.session.get(
                f"{HF_API}/models/{model_id}",
                params={"blobs": "true", "full": "true"},
                timeout=self.timeout, headers=headers,
            )
        except requests.Timeout as exc:
            raise CatalogError("timeout", f"The model registry timed out: {exc}")
        except requests.ConnectionError:
            raise CatalogError("offline", "No internet connection to the model registry.")
        except requests.RequestException as exc:
            raise CatalogError("request_failed", str(exc))
        if response.status_code == 401:
            raise CatalogError("authentication_required", "This repository requires a Hugging Face token.", status=401)
        if response.status_code == 404:
            raise CatalogError("not_found", "The model repository was not found.", status=404)
        if response.status_code == 429:
            raise CatalogError("rate_limited", "The model registry rate limit was reached.", status=429)
        if response.status_code >= 400:
            raise CatalogError("provider_error", f"The registry returned HTTP {response.status_code}.",
                               status=response.status_code)
        payload = response.json()
        item = normalize_model(payload, with_files=True)
        data = item.to_dict()
        data["parameters"] = _params_from_id(item.id)
        data["gguf_files"] = [vars(file) | {"quant": file.quant, "size_mib": file.size_mib}
                              for file in item.files if file.is_gguf]
        total_bytes = sum(file.size or 0 for file in item.files if file.is_gguf)
        data["gguf_total_bytes"] = total_bytes
        data["gguf_total_mib"] = round(total_bytes / (1024 * 1024), 1) if total_bytes else None
        try:
            from src.core.model_fit import estimate_fit
            data["fit"] = estimate_fit(
                [vars(file) | {"quant": file.quant} for file in item.files if file.is_gguf],
                context_size=item.context_length,
            )
        except Exception as exc:
            data["fit"] = {"verdict": "unknown", "note": f"Fit estimate unavailable: {exc}"}
        data["metadata"] = item.metadata_provenance()
        return {"success": True, "model": data, "source": "Hugging Face Hub API"}


# ── deterministic offline fixtures for tests / first run ──────────────────
def sample_models() -> List[Dict[str, Any]]:
    """Small metadata fixture used by tests; never presented as the catalogue."""
    return [
        {
            "id": "bartowski/Qwen2.5-Coder-7B-Instruct-GGUF",
            "downloads": 120000, "likes": 900,
            "tags": ["gguf", "text-generation", "license:apache-2.0"],
            "pipeline_tag": "text-generation", "lastModified": "2025-03-01T00:00:00Z",
            "siblings": [
                {"rfilename": "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf", "size": 4_680_000_000,
                 "lfs": {"sha256": "a" * 64}},
                {"rfilename": "README.md", "size": 1000},
            ],
        },
        {
            "id": "TheBloke/Llama-2-7B-Chat-GGUF",
            "downloads": 50000, "likes": 200,
            "tags": ["gguf", "uncensored", "license:llama2"],
            "pipeline_tag": "text-generation",
            "siblings": [{"rfilename": "llama-2-7b-chat.Q4_K_M.gguf", "size": 4_100_000_000}],
        },
        {
            "id": "example/vision-model",
            "downloads": 10, "tags": ["safetensors", "license:mit"],
            "siblings": [{"rfilename": "model.safetensors", "size": 1_000_000}],
        },
    ]
