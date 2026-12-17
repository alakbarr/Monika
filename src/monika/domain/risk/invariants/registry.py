"""
Runtime Invariant Registry Framework.
Coordinates runtime checks, guarantees failure attribution, and enforces non-negotiable safety rules.
"""

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from collections.abc import Callable

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)


class InvariantViolationError(RuntimeError):
    """Raised when a non-negotiable trading safety invariant is breached."""

    pass


logger = logging.getLogger(__name__)


class InvariantStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    WARN = "WARN"


@dataclass
class InvariantResult:
    name: str
    status: InvariantStatus
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    package_name: str = "monika.domain.risk.invariants"

    @property
    def passed(self) -> bool:
        return self.status == InvariantStatus.PASS

    @property
    def failed(self) -> bool:
        return self.status == InvariantStatus.FAIL


class InvariantRegistry(metaclass=ContainerSingletonMeta):
    """Registry coordinating non-negotiable quantitative and runtime invariants."""

    _singleton_key = "singleton:invariant_registry"
    _default_registrations: list[Callable[[InvariantRegistry], None]] = []

    def __init__(self):
        self._invariants: dict[str, Callable[[dict[str, Any]], InvariantResult]] = {}

    @classmethod
    def register_default_provider(cls, provider: Callable[[InvariantRegistry], None]) -> None:
        """Register a callback that populates default invariants without circular imports."""
        if provider not in cls._default_registrations:
            cls._default_registrations.append(provider)

    @classmethod
    def get_instance(cls, with_defaults: bool = False) -> InvariantRegistry:
        inst = resolve_container_singleton("singleton:invariant_registry", cls)
        if with_defaults and not inst._invariants:
            inst.register_defaults()
        return inst

    def register_defaults(self) -> None:
        """Register default built-in invariants (fail-closed on registration error)."""
        try:
            import importlib

            importlib.import_module("monika.domain.risk.invariants.risk_gate_invariant")
            importlib.import_module("monika.domain.risk.invariants.position_count_invariant")
        except Exception as e:
            logger.error(f"[InvariantRegistry] Critical failure importing default invariants: {e}", exc_info=True)
            raise RuntimeError(f"Critical failure importing default invariants: {e}") from e

        for provider in self._default_registrations:
            try:
                provider(self)
            except Exception as e:
                logger.error(f"[InvariantRegistry] Critical failure registering default invariant: {e}", exc_info=True)
                raise RuntimeError(f"Critical failure registering default invariant: {e}") from e

    @classmethod
    def reset_instance(cls) -> None:
        """Reset singleton (primarily for testing)."""
        clear_container_singleton("singleton:invariant_registry")

    def register(
        self,
        name: str,
        check_fn: Callable[[dict[str, Any]], InvariantResult],
    ) -> None:
        """Register an invariant evaluation callable."""
        if name in self._invariants:
            logger.warning(f"Invariant '{name}' already registered, overwriting")
        self._invariants[name] = check_fn
        logger.debug(f"[InvariantRegistry] Registered invariant: '{name}'")

    def unregister(self, name: str) -> None:
        """Remove a registered invariant."""
        self._invariants.pop(name, None)

    def list_invariants(self) -> list[str]:
        """Return list of registered invariant names."""
        return list(self._invariants.keys())

    def run_all(
        self,
        context: dict[str, Any],
        fail_fast: bool = False,
    ) -> list[InvariantResult]:
        """
        Execute all registered invariants against provided runtime context.

        Args:
            context: Dictionary containing state to validate (e.g. proposal, positions, drawdown).
            fail_fast: If True, immediately raises InvariantViolationError on first failure.
        """
        results: list[InvariantResult] = []

        for name, fn in self._invariants.items():
            try:
                res = fn(context)
                results.append(res)
                if res.failed:
                    logger.warning(f"[InvariantRegistry] Invariant '{name}' FAILED: {res.message}")
                    if fail_fast:
                        raise InvariantViolationError(
                            f"Invariant failure in '{name}' [{res.package_name}]: {res.message}"
                        )
            except InvariantViolationError:
                raise
            except Exception as e:
                logger.error(f"[InvariantRegistry] Exception during '{name}' evaluation: {e}", exc_info=True)
                err_res = InvariantResult(
                    name=name,
                    status=InvariantStatus.FAIL,
                    message=f"Evaluation error: {str(e)}",
                    details={"exception": str(e)},
                )
                results.append(err_res)
                if fail_fast:
                    raise InvariantViolationError(f"Invariant '{name}' crashed: {e}") from e

        return results

    def assert_all(self, context: dict[str, Any]) -> None:
        """Runs all invariants and raises InvariantViolationError if any fail."""
        results = self.run_all(context, fail_fast=False)
        failures = [r for r in results if r.failed]
        if failures:
            summary = "; ".join(f"[{f.name}]: {f.message}" for f in failures)
            raise InvariantViolationError(f"Runtime invariant assertion failed: {summary}")


def get_global_invariant_registry(with_defaults: bool = True) -> InvariantRegistry:
    """Return the singleton InvariantRegistry instance with defaults populated."""
    return InvariantRegistry.get_instance(with_defaults=with_defaults)


def reset_global_invariant_registry() -> None:
    """Reset the singleton InvariantRegistry instance."""
    InvariantRegistry.reset_instance()
