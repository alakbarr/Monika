"""Shared models and text helpers for the hermetic agent-harness audit suite."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

AUDIT_VERSION = 1


@dataclass(frozen=True)
class AuditResult:
    """Outcome of one harness invariant probe."""

    check_id: str
    title: str
    passed: bool
    detail: str
    metrics: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AuditReport:
    """Aggregated audit output suitable for CI artifacts and dashboards."""

    generated_at: str
    duration_ms: float
    checks: List[AuditResult]
    mast_telemetry: Dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c.passed)

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if not c.passed)

    @property
    def all_passed(self) -> bool:
        return self.failed == 0

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "version": AUDIT_VERSION,
            "generated_at": self.generated_at,
            "duration_ms": self.duration_ms,
            "summary": {
                "total": len(self.checks),
                "passed": self.passed,
                "failed": self.failed,
                "all_passed": self.all_passed,
            },
            "checks": [
                {
                    "check_id": c.check_id,
                    "title": c.title,
                    "passed": c.passed,
                    "detail": c.detail,
                    "metrics": c.metrics,
                }
                for c in self.checks
            ],
        }
        if self.mast_telemetry:
            payload["mast_telemetry"] = dict(self.mast_telemetry)
        return payload


# ------------------------------------------------------------------------------
# Pure helpers (unit-testable without touching production components)
# ------------------------------------------------------------------------------


def count_macro_duplicate_headers(text: str) -> Dict[str, int]:
    """Counts macro skill headers that must appear at most once in a prompt."""
    return {
        "authoritative_event": text.count("## AUTHORITATIVE EVENT PROBABILITY PLAYBOOK"),
        "authoritative_central_banks": text.count("## AUTHORITATIVE CENTRAL BANKS FRAMEWORK"),
        "activated_event": text.count("ACTIVATED SPECIALIZATION SKILL: EVENT-PROBABILITY-PLAYBOOK"),
        "activated_central_banks": text.count("ACTIVATED SPECIALIZATION SKILL: CENTRAL-BANKS-FRAMEWORK"),
    }


def has_macro_duplication(text: str) -> bool:
    """True when a macro playbook is injected more than once in the same prompt."""
    counts = count_macro_duplicate_headers(text)
    return (
        counts["authoritative_event"] > 1
        or counts["authoritative_central_banks"] > 1
        or counts["activated_event"] > 0
        or counts["activated_central_banks"] > 0
    )
