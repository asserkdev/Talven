"""
ForgeAI Embedding Search

Drop-in replacement for SemanticSearch that uses real vector embeddings
when sentence-transformers is available, falling back to keyword overlap.

Install optional dependency for real embeddings:
    pip install sentence-transformers>=2.2.0
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional


def _cosine(a: List[float], b: List[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na  = math.sqrt(sum(x * x for x in a))
    nb  = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


class EmbeddingSearch:
    """
    Semantic search over project files.

    Uses sentence-transformers (all-MiniLM-L6-v2) for vector embeddings
    when available. Falls back to keyword-overlap scoring otherwise.
    """

    MODEL_NAME = "all-MiniLM-L6-v2"

    def __init__(self):
        self._docs: List[Dict[str, Any]] = []   # {path, content, vector}
        self._model = None
        self._use_embeddings = False
        self._try_load_model()

    def _try_load_model(self) -> None:
        try:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(self.MODEL_NAME)
            self._use_embeddings = True
        except Exception:
            self._model = None
            self._use_embeddings = False

    def _encode(self, text: str) -> Optional[List[float]]:
        if not self._use_embeddings or self._model is None:
            return None
        try:
            vec = self._model.encode(text[:512], normalize_embeddings=True)
            return vec.tolist()
        except Exception:
            return None

    def add(self, path: str, content: str) -> None:
        vector = self._encode(content[:512])
        self._docs.append({"path": path, "content": content, "vector": vector})

    def search(self, query: str, limit: int = 5) -> List[Dict]:
        if not query or not self._docs:
            return []

        if self._use_embeddings:
            return self._vector_search(query, limit)
        return self._keyword_search(query, limit)

    def _vector_search(self, query: str, limit: int) -> List[Dict]:
        q_vec = self._encode(query)
        if q_vec is None:
            return self._keyword_search(query, limit)

        scored = []
        for doc in self._docs:
            vec = doc.get("vector")
            if vec is None:
                score = self._keyword_score(query, doc)
            else:
                score = _cosine(q_vec, vec)
            if score > 0.1:
                scored.append((score, doc))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {**doc, "score": score}
            for score, doc in scored[:limit]
        ]

    def _keyword_search(self, query: str, limit: int) -> List[Dict]:
        words = {
            w.lower().strip(".,!?():;[]{}\"'")
            for w in query.split()
            if len(w.strip(".,!?():;[]{}\"'")) > 1
        }
        scored = []
        for doc in self._docs:
            score = self._keyword_score_from_words(words, doc)
            if score > 0:
                scored.append((score, doc))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {**doc, "score": score}
            for score, doc in scored[:limit]
        ]

    def _keyword_score(self, query: str, doc: Dict) -> float:
        words = {
            w.lower().strip(".,!?():;[]{}\"'")
            for w in query.split()
            if len(w.strip(".,!?():;[]{}\"'")) > 1
        }
        return self._keyword_score_from_words(words, doc)

    @staticmethod
    def _keyword_score_from_words(words: set, doc: Dict) -> float:
        path    = doc.get("path", "").lower()
        content = doc.get("content", "").lower()
        score   = 0.0
        for word in words:
            if word in path:
                score += 5.0
            if word in content:
                score += 1.0
        if "class" in words and "class " in content:
            score += 4.0
        return score

    @property
    def using_embeddings(self) -> bool:
        return self._use_embeddings
