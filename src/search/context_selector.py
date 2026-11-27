from typing import Dict, List


class ContextSelector:
    """Select the most relevant project files for the LLM context."""

    def __init__(self, max_files: int = 6):
        self.max_files = max_files

    def select(
        self,
        semantic_results: List[Dict],
        text_results: List[Dict],
    ) -> List[Dict]:
        output = []
        seen = set()

        # Semantic results are already ranked by relevance.
        for item in semantic_results:
            self._add(item, output, seen)

            if len(output) >= self.max_files:
                return output

        # Text matches provide an additional source of relevance.
        for item in text_results:
            self._add(item, output, seen)

            if len(output) >= self.max_files:
                break

        return output

    @staticmethod
    def _add(
        item: Dict,
        output: List[Dict],
        seen: set,
    ) -> None:
        path = item.get("path")

        if not path or path in seen:
            return

        seen.add(path)
        output.append(item)