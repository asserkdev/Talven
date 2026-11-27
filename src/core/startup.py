"""
ForgeAI dependency-aware startup system.

Every module declares its dependencies. The startup manager validates
the dependency graph, loads modules in dependency order, waits for
unavailable dependencies, and produces a startup report.

Design rules:
- No project-specific knowledge here; checks are injected callables.
- A module is "critical" or "optional". ForgeAI is not fully activated
  until every critical module reports OK.
- Optional modules may stay in WAITING without blocking activation.

Example report:
    Memory: OK
    Database: OK
    Model: OK
    Tools: OK
    Optional Modules: WAITING
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional


# A health check returns (ok, detail).
HealthCheck = Callable[[], tuple]


@dataclass
class ModuleDescriptor:
    """One startable module and what it needs."""

    name: str
    dependencies: List[str] = field(default_factory=list)
    critical: bool = True
    version: str = "1.0"
    check: Optional[HealthCheck] = None


class StartupError(RuntimeError):
    pass


class StartupManager:
    """Validates a dependency graph and starts modules in order."""

    def __init__(self) -> None:
        self._modules: Dict[str, ModuleDescriptor] = {}

    def register(self, descriptor: ModuleDescriptor) -> None:
        if not descriptor.name:
            raise StartupError("Module descriptor needs a name.")
        self._modules[descriptor.name] = descriptor

    @property
    def modules(self) -> Dict[str, ModuleDescriptor]:
        return dict(self._modules)

    def resolve_order(self) -> List[str]:
        """Topological load order. Raises StartupError on cycles or
        references to undeclared modules (prevents race conditions)."""
        order: List[str] = []
        visiting: List[str] = []
        visited: set = set()

        def visit(name: str) -> None:
            if name in visited:
                return
            if name in visiting:
                cycle = " -> ".join(visiting + [name])
                raise StartupError(f"Circular dependency: {cycle}")
            descriptor = self._modules.get(name)
            if descriptor is None:
                raise StartupError(
                    f"Module '{name}' depends on undeclared module. "
                    "Declare every dependency before startup."
                )
            visiting.append(name)
            for dep in descriptor.dependencies:
                if dep not in self._modules:
                    raise StartupError(
                        f"Module '{name}' depends on unknown module '{dep}'."
                    )
                visit(dep)
            visiting.pop()
            visited.add(name)
            order.append(name)

        for name in self._modules:
            visit(name)
        return order

    def run(
        self,
        wait_seconds: float = 20.0,
        retry_interval: float = 1.0,
    ) -> Dict:
        """Run every health check in load order.

        Unavailable modules are retried until `wait_seconds` expires.
        Returns a startup report dict; never raises for module failures.
        """
        try:
            order = self.resolve_order()
        except StartupError as exc:
            return {
                "ready": False,
                "order": [],
                "modules": {},
                "critical_ok": False,
                "error": str(exc),
            }

        deadline = time.time() + max(wait_seconds, 0)
        results: Dict[str, Dict] = {}

        for name in order:
            descriptor = self._modules[name]
            # A module whose dependencies failed cannot start.
            failed_deps = [
                dep for dep in descriptor.dependencies
                if results.get(dep, {}).get("status") != "OK"
            ]
            if failed_deps:
                results[name] = {
                    "status": "FAILED",
                    "detail": f"Blocked by failed dependencies: {', '.join(failed_deps)}",
                    "attempts": 0,
                    "critical": descriptor.critical,
                    "version": descriptor.version,
                }
                continue
            results[name] = self._start_with_wait(
                descriptor, deadline, retry_interval
            )

        critical_ok = all(
            results[name]["status"] == "OK"
            for name, desc in self._modules.items()
            if desc.critical
        )
        return {
            "ready": critical_ok,
            "order": order,
            "modules": results,
            "critical_ok": critical_ok,
            "error": "",
        }

    def _start_with_wait(
        self,
        descriptor: ModuleDescriptor,
        deadline: float,
        retry_interval: float,
    ) -> Dict:
        attempts = 0
        last_detail = "no check provided"
        check = descriptor.check or (lambda: (True, "no check; assumed ready"))
        while True:
            attempts += 1
            try:
                ok, detail = check()
                last_detail = str(detail)
                if ok:
                    return {
                        "status": "OK",
                        "detail": last_detail,
                        "attempts": attempts,
                        "critical": descriptor.critical,
                        "version": descriptor.version,
                    }
            except Exception as exc:  # a raising check is a failed check
                last_detail = f"{type(exc).__name__}: {exc}"
            if time.time() >= deadline:
                break
            time.sleep(max(retry_interval, 0.05))
        # Wait expired: critical modules FAIL, optional modules WAIT.
        return {
            "status": "FAILED" if descriptor.critical else "WAITING",
            "detail": last_detail,
            "attempts": attempts,
            "critical": descriptor.critical,
            "version": descriptor.version,
        }


def format_report(report: Dict) -> str:
    """One-line-per-module startup report for logs and chat."""
    lines = []
    for name in report.get("order", []):
        info = report["modules"][name]
        lines.append(f"{name}: {info['status']}")
    if report.get("error"):
        lines.append(f"Startup error: {report['error']}")
    lines.append(
        "ForgeAI activated." if report.get("ready")
        else "ForgeAI NOT fully activated — critical modules missing."
    )
    return "\n".join(lines)
