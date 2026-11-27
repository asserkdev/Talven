from abc import ABC, abstractmethod
from typing import Any, Dict


class LLMProvider(ABC):
    @abstractmethod
    def generate(
        self,
        prompt: str,
        context: Dict[str, Any],
    ) -> str:
        raise NotImplementedError

    def stream(
        self,
        prompt: str,
        context: Dict[str, Any],
    ):
        yield self.generate(prompt, context)

    def is_simple_request(self, request: str) -> bool:
        """Heuristic: short conversational messages don't need full context."""
        simple = {
            "hi", "hello", "hey", "yo", "thanks",
            "thank you", "ok", "okay", "ping",
        }
        return request.strip().lower() in simple
