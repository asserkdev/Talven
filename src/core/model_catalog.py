"""Searchable, multi-source model catalogue for Talven.

Each model source is an explicit adapter with honest capabilities:

* **Hugging Face** — public Hub API for search, details and file metadata;
  downloadable files are the repository's GGUF files.
* **Ollama library** — manifests from the official ``registry.ollama.ai``
  distribution API.  Search covers a maintained list of official library names
  and reads live manifests for their tags; any official ``name:tag`` can still
  be opened directly.  The model layer blob is a GGUF file.
* **ModelScope** — public model details and repository-file endpoints.  Search
  covers a curated list of verified public ModelScope GGUF repositories and
  reads live metadata for them; any ``owner/name`` can still be opened by id.

Only metadata is read here; bytes move in :mod:`src.core.model_download` after a
fit/disk preflight.  Listing a model never implies that this machine can run it.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote

import requests


HF_API = "https://huggingface.co/api"
HF_SITE = "https://huggingface.co"
OLLAMA_LIBRARY = "https://ollama.com"
OLLAMA_REGISTRY = "https://registry.ollama.ai"
MODELSCOPE_API = "https://www.modelscope.cn/api/v1"
MODELSCOPE_SITE = "https://www.modelscope.cn"
USER_AGENT = "Talven/2.1 (+local desktop model manager)"

PROVIDERS = {
    "huggingface": "Hugging Face",
    "ollama": "Ollama library",
    "modelscope": "ModelScope",
}

PROVIDER_INFO: Dict[str, Dict[str, Any]] = {
    "huggingface": {
        "id": "huggingface", "label": "Hugging Face",
        "search": "full", "details": "full", "download": "gguf",
        "terms_url": "https://huggingface.co/terms-of-service",
        "docs_url": "https://huggingface.co/docs/hub/api",
        "note": "Public Hub API. Gated repositories require a user token.",
    },
    "ollama": {
        "id": "ollama", "label": "Ollama library",
        "search": "curated_live", "details": "full", "download": "gguf-layer",
        "terms_url": "https://ollama.com/terms",
        "docs_url": "https://github.com/ollama/ollama/blob/main/docs/api.md",
        "note": "Live manifests from the official registry; search reads live "
                "manifests for a maintained list of official library names. "
                "Any official name:tag can be opened directly.",
    },
    "modelscope": {
        "id": "modelscope", "label": "ModelScope",
        "search": "curated_live", "details": "full", "download": "gguf",
        "terms_url": "https://www.modelscope.cn/terms",
        "docs_url": "https://www.modelscope.cn/docs",
        "note": "Public model details and file-list endpoints; search reads live "
                "metadata for a curated list of verified GGUF repositories.",
    },
}

_QUANT_RE = re.compile(
    r"(?i)(IQ\d(?:_[A-Z0-9]+)*|Q\d(?:_[A-Z0-9]+)*|F16|BF16|F32|Q8_0)"
)
_PARAM_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*[x×]?\s*([bBmM])\b")

# Maintained list of official Ollama library names.  A tag is resolved live.
_OLLAMA_LIBRARY: List[Dict[str, str]] = [
    {"name": "qwen2.5-coder", "description": "Code-specific Qwen2.5 models with tools and long context.",
     "license": "apache-2.0", "tags": "tools,code"},
    {"name": "qwen2.5", "description": "General-purpose Qwen2.5 instruction models.",
     "license": "apache-2.0", "tags": "chat"},
    {"name": "llama3.2", "description": "Meta Llama 3.2 instruction models.",
     "license": "llama3.2", "tags": "chat,meta"},
    {"name": "llama3.1", "description": "Meta Llama 3.1 general models.",
     "license": "llama3.1", "tags": "chat,meta"},
    {"name": "gemma3", "description": "Google Gemma 3 models.",
     "license": "gemma", "tags": "chat,google"},
    {"name": "deepseek-r1", "description": "DeepSeek R1 reasoning distillations.",
     "license": "mit", "tags": "reasoning"},
    {"name": "mistral", "description": "Mistral 7B instruction model.",
     "license": "apache-2.0", "tags": "chat"},
    {"name": "phi4", "description": "Microsoft Phi-4 small language model.",
     "license": "mit", "tags": "reasoning"},
    {"name": "codellama", "description": "Code Llama models for code generation.",
     "license": "llama2", "tags": "code"},
]

# Public ModelScope GGUF repositories verified through the details/files API.
_MODELSCOPE_CURATED: List[Dict[str, str]] = [
    {"id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF", "description": "Qwen2.5 Coder 7B GGUF quantisations.",
     "license": "apache-2.0", "tags": "gguf,code,qwen"},
    {"id": "Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF", "description": "Qwen2.5 Coder 1.5B GGUF quantisations.",
     "license": "apache-2.0", "tags": "gguf,code,qwen"},
    {"id": "Qwen/Qwen2.5-Coder-0.5B-Instruct-GGUF", "description": "Qwen2.5 Coder 0.5B GGUF quantisations.",
     "license": "apache-2.0", "tags": "gguf,code,qwen"},
    {"id": "Qwen/Qwen2.5-7B-Instruct-GGUF", "description": "Qwen2.5 7B Instruct GGUF quantisations.",
     "license": "apache-2.0", "tags": "gguf,chat,qwen"},
    {"id": "Qwen/Qwen2.5-0.5B-Instruct-GGUF", "description": "Qwen2.5 0.5B Instruct GGUF quantisations.",
     "license": "apache-2.0", "tags": "gguf,chat,qwen"},
    {"id": "Qwen/Qwen3-4B-GGUF", "description": "Qwen3 4B GGUF quantisations.",
     "license": "apache-2.0", "tags": "gguf,chat,qwen"},
]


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
    source: str = "huggingface"
    tag: str = ""
    manifest_url: str = ""
    url: str = ""

    @property
    def is_gguf(self) -> bool:
        return self.path.lower().endswith(".gguf")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path, "size": self.size, "sha256": self.sha256,
            "shard": self.shard, "shard_total": self.shard_total,
            "source": self.source, "tag": self.tag,
            "manifest_url": self.manifest_url, "url": self.url,
            "quant": self.quant, "size_mib": self.size_mib,
        }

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
    source: str = "huggingface"
    provider_label: str = "Hugging Face"
    publisher_kind: str = "community"
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        base_url = self.url
        if not base_url:
            if self.source == "ollama":
                base_url = f"{OLLAMA_LIBRARY}/library/{self.id.split(':', 1)[0]}"
            elif self.source == "modelscope":
                base_url = f"{MODELSCOPE_SITE}/models/{self.id}"
            else:
                base_url = f"{HF_SITE}/{self.id}"
        return {
            "id": self.id, "key": f"{self.source}:{self.id}",
            "title": self.title, "publisher": self.publisher,
            "downloads": self.downloads, "likes": self.likes, "tags": self.tags,
            "pipeline_tag": self.pipeline_tag, "library": self.library,
            "updated": self.updated, "gated": self.gated, "private": self.private,
            "gguf": self.gguf,
            "uncensored_label": self.uncensored_label,
            "uncensored_evidence": self.uncensored_evidence,
            "files": [item.to_dict() for item in self.files],
            "license": self.license,
            "model_card_excerpt": self.model_card_excerpt[:1200],
            "url": base_url,
            "context_length": self.context_length,
            "context_source": self.context_source,
            "source": self.source,
            "provider": self.source,
            "provider_label": self.provider_label,
            "publisher_kind": self.publisher_kind,
            "description": self.description[:1200],
            "canonical_key": canonical_model_key(self.id),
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
                "source": self.source,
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
                "context_length": None if self.context_source == "registry config" else self.context_length,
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


def canonical_model_key(model_id: str) -> str:
    """Stable de-duplication key for the same model across registries."""
    text = str(model_id or "").casefold()
    if "/" in text and ":" not in text and not text.startswith("http"):
        text = text.rsplit("/", 1)[-1]
    text = text.replace(":", "-")
    text = re.sub(r"(?i)[-_](gguf|ggml|awq|gptq|imatrix|bnb4|4bit|8bit)\b", "", text)
    text = re.sub(r"(?i)[-_](iq\d(?:_[a-z0-9]+)*|q\d(?:_[a-z0-9]+)*|f16|bf16|f32|fp16)\b", "", text)
    text = re.sub(r"[-_]+", "-", text).strip("-_")
    return text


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
        source="huggingface",
        provider_label="Hugging Face",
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


def _attach_fit(item: ModelSummary, hardware: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Normalize one item and attach a fit for the best fitting file group."""
    data = item.to_dict()
    data["parameters"] = _params_from_id(item.id)
    try:
        from src.core.hardware import detect_hardware
        from src.core.model_fit import select_model_file
        if hardware is None:
            hardware = detect_hardware()
        gguf = [entry.to_dict() for entry in item.files if entry.is_gguf]
        selected = select_model_file(
            gguf, context_size=item.context_length, hardware=hardware,
        )
        if selected:
            data["fit"] = selected["fit"]
            data["selected_file"] = {
                "quant": selected["quant"],
                "path": selected["files"][0]["path"],
                "files": [entry["path"] for entry in selected["files"]],
                "size_bytes": selected["size_bytes"],
                "size_mib": selected["size_mib"],
            }
        else:
            data["fit"] = {"verdict": "unsupported", "reasons": [
                "This listing does not expose a downloadable GGUF file."
            ], "estimated": True, "confidence": "low"}
            data["selected_file"] = None
    except Exception as exc:
        data["fit"] = {"verdict": "unknown", "note": f"Fit estimate unavailable: {exc}"}
    return data


def _request_json(
    session: requests.Session,
    url: str,
    *,
    timeout: int = 20,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    stream: bool = False,
) -> Any:
    merged = {"User-Agent": USER_AGENT}
    if headers:
        merged.update(headers)
    try:
        if stream:
            response = session.get(url, params=params, timeout=timeout, headers=merged, stream=True)
        else:
            response = session.get(url, params=params, timeout=timeout, headers=merged)
    except requests.Timeout as exc:
        raise CatalogError("timeout", f"The model registry timed out: {exc}")
    except requests.ConnectionError:
        raise CatalogError("offline", "No internet connection to the model registry.")
    except requests.RequestException as exc:
        raise CatalogError("request_failed", str(exc))
    if response.status_code == 401:
        raise CatalogError("authentication_required", "This repository requires a sign-in token.", status=401)
    if response.status_code == 404:
        raise CatalogError("not_found", "The model repository was not found.", status=404)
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


class HuggingFaceAdapter:
    id = "huggingface"
    label = "Hugging Face"

    def __init__(self, session: requests.Session, timeout: int = 20) -> None:
        self.session = session
        self.timeout = timeout

    def search(
        self,
        query: str = "",
        *,
        page: int = 1,
        limit: int = 20,
        sort: str = "downloads",
        gguf_only: bool = True,
        uncensored_only: bool = False,
        verified_only: bool = False,
        pipeline_tag: str = "",
        license_filter: str = "",
        min_params: Optional[float] = None,
        max_params: Optional[float] = None,
        **_: Any,
    ) -> List[ModelSummary]:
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
        raw = _request_json(self.session, f"{HF_API}/models", timeout=self.timeout, params=params)
        if not isinstance(raw, list):
            raise CatalogError("malformed_response", "The registry did not return a model list.")
        items: List[ModelSummary] = []
        for payload in raw:
            if not isinstance(payload, dict):
                continue
            try:
                item = normalize_model(payload)
            except CatalogError:
                continue
            if not gguf_only and not item.gguf:
                # keep non-GGUF items if caller asked for everything; they are
                # classified unsupported by fit rather than hidden silently
                pass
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
            items.append(item)
        return items

    def details(self, model_id: str, *, token: str = "", with_files: bool = True) -> ModelSummary:
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        payload = _request_json(
            self.session, f"{HF_API}/models/{model_id}",
            timeout=self.timeout, params={"blobs": "true", "full": "true"},
            headers=headers,
        )
        if not isinstance(payload, dict):
            raise CatalogError("malformed_response", "The registry did not return a model record.")
        return normalize_model(payload, with_files=with_files)


def _ollama_manifest_url(name: str, tag: str) -> str:
    return f"{OLLAMA_REGISTRY}/v2/library/{name}/manifests/{tag}"


def _ollama_actual_blob_url(name: str, digest: str) -> str:
    return f"{OLLAMA_REGISTRY}/v2/library/{name}/blobs/{digest}"


_OLLAMA_MANIFEST_ACCEPT = (
    "application/vnd.docker.distribution.manifest.v2+json, "
    "application/vnd.oci.image.manifest.v1+json, application/json"
)


class OllamaAdapter:
    id = "ollama"
    label = "Ollama library"

    def __init__(self, session: requests.Session, timeout: int = 20) -> None:
        self.session = session
        self.timeout = timeout

    def _manifest(self, name: str, tag: str, token: str = "") -> Dict[str, Any]:
        if not re.fullmatch(r"[a-z0-9._-]+", name or "") or not re.fullmatch(r"[A-Za-z0-9._-]+", tag or ""):
            raise CatalogError("invalid_input", "Ollama ids must look like name or name:tag.")
        headers = {"Accept": _OLLAMA_MANIFEST_ACCEPT}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        payload = _request_json(
            self.session, _ollama_manifest_url(name, tag), timeout=self.timeout, headers=headers,
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("layers"), list):
            raise CatalogError("malformed_response", "The Ollama registry returned an invalid manifest.")
        return payload

    def _summary(self, name: str, tag: str, *, meta: Dict[str, str], token: str = "") -> ModelSummary:
        manifest = self._manifest(name, tag, token)
        layers = [layer for layer in manifest.get("layers", []) if isinstance(layer, dict)]
        model_layers = [
            layer for layer in layers
            if layer.get("mediaType") == "application/vnd.ollama.image.model"
        ]
        if not model_layers:
            raise CatalogError("unsupported_format", "This Ollama manifest has no GGUF model layer.")
        layer = model_layers[0]
        digest = str(layer.get("digest") or "")
        if not digest.startswith("sha256:"):
            raise CatalogError("malformed_response", "The Ollama model layer has no sha256 digest.")
        size = layer.get("size")
        filename = f"{name}-{tag}-{digest.split(':', 1)[1][:12]}.gguf"
        file = ModelFile(
            path=filename,
            size=int(size) if size is not None else None,
            sha256=digest.split(":", 1)[1],
            source="ollama",
            tag=tag,
            manifest_url=_ollama_manifest_url(name, tag),
            url=_ollama_actual_blob_url(name, digest),
        )
        description = meta.get("description", "")
        label, evidence = _uncensored_label(meta.get("tags", "").split(","), description)
        return ModelSummary(
            id=f"{name}:{tag}",
            title=f"{name}:{tag}",
            publisher="Ollama library",
            tags=[item for item in meta.get("tags", "").split(",") if item] + ["ollama", "gguf"],
            pipeline_tag="text-generation",
            library="ollama",
            updated=str(manifest.get("lastUpdated") or ""),
            gguf=True,
            uncensored_label=label,
            uncensored_evidence=evidence,
            files=[file],
            license=meta.get("license", ""),
            model_card_excerpt=description,
            description=description,
            url=f"{OLLAMA_LIBRARY}/library/{name}:{tag}",
            source="ollama",
            provider_label="Ollama library",
            publisher_kind="official registry",
        )

    def search(self, query: str = "", *, limit: int = 20, token: str = "", **_: Any) -> List[ModelSummary]:
        query = str(query or "").strip().casefold()
        results: List[ModelSummary] = []
        for meta in _OLLAMA_LIBRARY:
            name = meta["name"]
            tag = "latest"
            if ":" in query:
                wanted_name, wanted_tag = query.split(":", 1)
                if wanted_name != name:
                    continue
                if wanted_tag:
                    tag = wanted_tag
            elif query and query not in name and query not in meta.get("description", "").casefold():
                continue
            try:
                results.append(self._summary(name, tag, meta=meta, token=token))
            except CatalogError:
                continue
            if len(results) >= limit:
                break
        return results

    def details(self, model_id: str, *, token: str = "", with_files: bool = True) -> ModelSummary:
        raw = str(model_id or "").strip()
        if raw.startswith("ollama:"):
            raw = raw.split(":", 1)[1]
        name, _, tag = raw.partition(":")
        tag = tag or "latest"
        meta = next((entry for entry in _OLLAMA_LIBRARY if entry["name"] == name), {
            "name": name, "description": "", "license": "", "tags": "",
        })
        return self._summary(name, tag, meta=meta, token=token)


class ModelScopeAdapter:
    id = "modelscope"
    label = "ModelScope"

    def __init__(self, session: requests.Session, timeout: int = 20) -> None:
        self.session = session
        self.timeout = timeout

    def _get_data(self, model_id: str, token: str = "") -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        details = _request_json(
            self.session, f"{MODELSCOPE_API}/models/{model_id}",
            timeout=self.timeout, headers=headers,
        )
        if not isinstance(details, dict) or str(details.get("Code")) != "200":
            raise CatalogError("not_found", "The ModelScope repository was not found.")
        files_payload = _request_json(
            self.session,
            f"{MODELSCOPE_API}/models/{model_id}/repo/files",
            timeout=self.timeout, params={"Revision": "master", "Root": ""}, headers=headers,
        )
        if not isinstance(files_payload, dict) or str(files_payload.get("Code")) != "200":
            raise CatalogError("provider_error", "ModelScope did not return the repository files.")
        data = details.get("Data") if isinstance(details.get("Data"), dict) else {}
        raw_files = (files_payload.get("Data") or {}).get("Files") if isinstance(files_payload.get("Data"), dict) else []
        return data, [item for item in (raw_files or []) if isinstance(item, dict)]

    def _summary(self, model_id: str, token: str = "", *, with_files: bool = True) -> ModelSummary:
        data, raw_files = self._get_data(model_id, token)
        curated = next((entry for entry in _MODELSCOPE_CURATED if entry["id"] == model_id), {})
        files: List[ModelFile] = []
        for raw in raw_files:
            name = str(raw.get("Name") or raw.get("Path") or "")
            if not name or str(raw.get("Type") or "blob") != "blob":
                continue
            size = raw.get("Size")
            try:
                size_value = int(size) if size is not None else None
            except (TypeError, ValueError):
                size_value = None
            digest = raw.get("Sha256") or raw.get("SHA256") or raw.get("LfsSha256")
            file = ModelFile(
                path=name,
                size=size_value,
                sha256=str(digest) if digest else None,
                source="modelscope",
                url=f"{MODELSCOPE_SITE}/models/{model_id}/resolve/master/{quote(name)}",
            )
            if file.is_gguf:
                import re as _re
                match = _re.search(r"-(\d{5})-of-(\d{5})\.gguf$", file.path, _re.I)
                if match:
                    file.shard = int(match.group(1))
                    file.shard_total = int(match.group(2))
                files.append(file)
        description = str(data.get("Description") or curated.get("description") or "")
        tags = [tag for tag in curated.get("tags", "").split(",") if tag] + ["modelscope"]
        raw_tags = data.get("Tags") or []
        if isinstance(raw_tags, list):
            tags.extend(str(tag) for tag in raw_tags)
        label, evidence = _uncensored_label(tags, description)
        updated = str(data.get("LastUpdated") or data.get("UpdatedTime") or "")
        return ModelSummary(
            id=model_id,
            title=model_id.split("/")[-1],
            publisher=model_id.split("/")[0] if "/" in model_id else "",
            downloads=int(data.get("Downloads") or 0),
            likes=int(data.get("Stars") or 0),
            tags=tags,
            pipeline_tag="text-generation",
            library="modelscope",
            updated=updated,
            gguf=bool(files),
            uncensored_label=label,
            uncensored_evidence=evidence,
            files=files if with_files else files,
            license=str(data.get("License") or curated.get("license") or ""),
            model_card_excerpt=description,
            description=description,
            url=f"{MODELSCOPE_SITE}/models/{model_id}",
            source="modelscope",
            provider_label="ModelScope",
            publisher_kind="registry mirror",
        )

    def search(self, query: str = "", *, limit: int = 20, token: str = "", **_: Any) -> List[ModelSummary]:
        query = str(query or "").strip().casefold()
        matches = []
        for entry in _MODELSCOPE_CURATED:
            hay = (entry["id"] + " " + entry.get("description", "") + " " + entry.get("tags", "")).casefold()
            if not query or query in hay:
                matches.append(entry)
        results: List[ModelSummary] = []
        for entry in matches[:max(1, min(limit, 6))]:
            try:
                results.append(self._summary(entry["id"], token))
            except CatalogError:
                continue
        return results

    def details(self, model_id: str, *, token: str = "", with_files: bool = True) -> ModelSummary:
        return self._summary(model_id, token, with_files=with_files)


class ModelCatalog:
    """Multi-provider catalogue with search, filters and pagination."""

    def __init__(
        self,
        *,
        timeout: int = 20,
        session: Optional[requests.Session] = None,
        providers: Optional[Iterable[str]] = None,
    ) -> None:
        self.timeout = timeout
        self.session = session or requests.Session()
        if providers is None:
            providers = ["huggingface", "ollama", "modelscope"]
        names = [name for name in dict.fromkeys(providers) if name in PROVIDERS]
        self.providers = names or ["huggingface"]
        self.adapters = {
            "huggingface": HuggingFaceAdapter(self.session, self.timeout),
            "ollama": OllamaAdapter(self.session, self.timeout),
            "modelscope": ModelScopeAdapter(self.session, self.timeout),
        }

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        return _request_json(self.session, f"{HF_API}{path}", timeout=self.timeout, params=params)

    def _provider_for_id(self, model_id: str) -> str:
        prefix = str(model_id or "").split(":", 1)[0]
        if prefix in PROVIDERS:
            return prefix
        return "huggingface"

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
        provider: str = "all",
        token: str = "",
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
        provider_filter = str(provider or "all").casefold()
        selected = [name for name in self.providers
                    if provider_filter in {"all", ""} or name == provider_filter]
        if provider_filter not in {"all", ""} and provider_filter not in PROVIDERS:
            raise CatalogError("invalid_input", f"Unknown model provider: {provider}")
        if not selected:
            selected = [name for name in self.providers if name == provider_filter] or self.providers[:1]

        raw_items: List[ModelSummary] = []
        provider_errors: Dict[str, Dict[str, str]] = {}
        for name in selected:
            adapter = self.adapters[name]
            try:
                if name == "huggingface":
                    raw_items.extend(adapter.search(
                        query, page=page, limit=limit, sort=sort, gguf_only=gguf_only,
                        uncensored_only=uncensored_only, verified_only=verified_only,
                        pipeline_tag=pipeline_tag, license_filter=license_filter,
                        min_params=min_params, max_params=max_params, token=token,
                    ))
                else:
                    # Secondary providers have small live lists; fetch extra so
                    # filters still leave useful results.
                    raw_items.extend(adapter.search(
                        query, limit=min(50, limit * 2), token=token,
                    ))
            except CatalogError as exc:
                provider_errors[name] = {"code": exc.code, "message": exc.message}
            except Exception as exc:  # a broken provider must never hide others
                provider_errors[name] = {"code": "provider_failed", "message": str(exc)}

        hardware: Optional[Dict[str, Any]] = None
        items: List[Dict[str, Any]] = []
        seen_keys: Dict[str, Dict[str, Any]] = {}
        for item in raw_items:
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
            if hardware is None:
                try:
                    from src.core.hardware import detect_hardware
                    hardware = detect_hardware()
                except Exception:
                    hardware = {}
            item_dict = _attach_fit(item, hardware)
            key = item_dict["canonical_key"]
            if key in seen_keys:
                # De-duplicate across registries, retaining every source option.
                existing = seen_keys[key]
                sources = existing.setdefault("sources", [{
                    "provider": existing["source"], "provider_label": existing["provider_label"],
                    "id": existing["id"], "url": existing["url"], "license": existing.get("license", ""),
                }])
                if all(entry["provider"] != item_dict["provider"] or entry["id"] != item_dict["id"]
                       for entry in sources):
                    sources.append({
                        "provider": item_dict["source"], "provider_label": item_dict["provider_label"],
                        "id": item_dict["id"], "url": item_dict["url"],
                        "license": item_dict.get("license", ""),
                    })
                continue
            item_dict["sources"] = [{
                "provider": item_dict["source"], "provider_label": item_dict["provider_label"],
                "id": item_dict["id"], "url": item_dict["url"],
                "license": item_dict.get("license", ""),
            }]
            seen_keys[key] = item_dict
            items.append(item_dict)

        # Pagination is applied after de-duplication.  Secondary providers are
        # small, so only HF honours a real page offset.
        if page > 1 and selected == ["huggingface"]:
            # HF already applied skip/limit server-side.
            paged = items
        else:
            start = (page - 1) * limit
            paged = items[start:start + limit]
        has_more = len(items) > page * limit if selected != ["huggingface"] else len(items) >= limit
        return {
            "success": True,
            "query": query,
            "page": page,
            "limit": limit,
            "count": len(paged),
            "has_more": has_more,
            "category": category,
            "provider": provider_filter,
            "providers_available": [dict(PROVIDER_INFO[name]) for name in self.providers],
            "provider_errors": provider_errors,
            "categories": [
                {"id": "all", "label": "All models"},
                {"id": "uncensored", "label": "Uncensored / less-restrictive (publisher label)"},
                {"id": "verified", "label": "Checksummed files only"},
            ],
            "results": paged,
            "source": " + ".join(PROVIDERS[name] for name in selected),
            "verified_metadata": "File names, sizes and digests come from the registry. "
                                 "Parameters are inferred from the repository name when the card does not state them.",
            "metadata_note": "An 'uncensored' label is a publisher claim, not proof that a model never refuses.",
        }

    def details(self, model_id: str, *, token: str = "", provider: str = "") -> Dict[str, Any]:
        model_id = str(model_id or "").strip()
        if not model_id:
            raise CatalogError("invalid_input", "A model id is required.")
        source = str(provider or "").strip().casefold() or self._provider_for_id(model_id)
        if source not in PROVIDERS:
            raise CatalogError("invalid_input", f"Unknown model provider: {provider}")
        adapter = self.adapters[source]
        item = adapter.details(model_id, token=token, with_files=True)
        data = _attach_fit(item, None)
        files = [entry.to_dict() for entry in item.files if entry.is_gguf]
        data["gguf_files"] = files
        total_bytes = sum(entry.get("size") or 0 for entry in files)
        data["gguf_total_bytes"] = total_bytes
        data["gguf_total_mib"] = round(total_bytes / (1024 * 1024), 1) if total_bytes else None
        data["metadata"] = item.metadata_provenance()
        return {"success": True, "model": data, "source": PROVIDERS[source]}


def provider_capabilities() -> List[Dict[str, Any]]:
    return [dict(value) for value in PROVIDER_INFO.values()]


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
