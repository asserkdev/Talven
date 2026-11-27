from typing import Any, Dict, List


class SemanticSearch:
    """
    Lightweight relevance search.

    This is intentionally not tied to a specific embedding model.
    A real vector/embedding backend can replace this later.
    """

    def __init__(self):
        self.documents: List[Dict[str, Any]] = []

    def add(self, path: str, content: str):
        self.documents.append(
            {
                "path": path,
                "content": content,
            }
        )

    def search(self, query: str, limit: int = 5):
        if not query:
            return []

        query_words = {
            word.lower().strip(".,!?():;[]{}\"'")
            for word in query.split()
            if len(word.strip(".,!?():;[]{}\"'")) > 1
        }

        scored = []

        for document in self.documents:
            path = document["path"].lower()
            content = document["content"].lower()

            score = 0

            # Match against both filename/path and file contents.
            for word in query_words:
                if word in path:
                    score += 5

                if word in content:
                    score += 1

            # Code-related queries mentioning a class should favor
            # Python files containing class definitions.
            if "class" in query_words and "class " in content:
                score += 4

            if score > 0:
                scored.append((score, document))

        scored.sort(
            key=lambda item: item[0],
            reverse=True,
        )

        return [
            {
                **document,
                "score": score,
            }
            for score, document in scored[:limit]
        ]