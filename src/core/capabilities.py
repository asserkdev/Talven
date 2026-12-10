"""One source of truth for Talven capabilities and action safety."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Dict, Iterable, Literal


Safety = Literal["automatic", "review", "confirm", "blocked"]


@dataclass(frozen=True)
class Capability:
    name: str
    description: str
    safety: Safety
    category: str
    requires: tuple[str, ...] = ()


class CapabilityRegistry:
    """Describes what Talven can do and the review threshold for each action."""

    def __init__(self, capabilities: Iterable[Capability] = ()):
        self._items: Dict[str, Capability] = {item.name: item for item in capabilities}

    def register(self, capability: Capability) -> None:
        self._items[capability.name] = capability

    def get(self, name: str) -> Capability | None:
        return self._items.get(name)

    def list(self, category: str = "") -> list[Capability]:
        items = self._items.values()
        if category:
            items = (item for item in items if item.category == category)
        return sorted(items, key=lambda item: (item.category, item.name))

    def describe(self) -> list[dict]:
        return [asdict(item) for item in self.list()]

    def decision(self, name: str) -> Safety:
        item = self.get(name)
        return item.safety if item else "blocked"


DEFAULT_CAPABILITIES = (
    Capability("simulate_plan", "Preview a plan without executing any step", "automatic", "planning"),
    Capability("read_file", "Read project files", "automatic", "project"),
    Capability("search_files", "Search project source", "automatic", "project"),
    Capability("write_file", "Write project files", "review", "project"),
    Capability("self_edit", "Repair Talven source with audit history", "review", "talven"),
    Capability("terminal", "Run an allow-listed development command", "automatic", "execution"),
    Capability("test_runner", "Run project tests", "automatic", "verification"),
    Capability("linter", "Run project linting or compilation", "automatic", "verification"),
    Capability("web_search", "Research public technical sources", "automatic", "research"),
    Capability("read_url", "Read a selected public URL", "automatic", "research"),
    Capability("git_commit", "Create a local Git commit", "confirm", "git"),
    Capability("git_push", "Push a branch to a remote", "confirm", "git"),
    Capability("github_create_pr", "Create a GitHub pull request", "confirm", "git"),
    Capability("delete_file", "Delete a project file", "confirm", "project"),
    Capability("image_generate", "Generate an image through a configured provider", "confirm", "media", ("image_provider",)),
    Capability("desktop_operator", "Operate a visible installed desktop app when explicitly enabled", "confirm", "desktop", ("desktop_operator_enabled",)),
)


def default_registry() -> CapabilityRegistry:
    return CapabilityRegistry(DEFAULT_CAPABILITIES)
