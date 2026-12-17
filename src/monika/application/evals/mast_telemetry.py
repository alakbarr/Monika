"""UC Berkeley MAST 14-mode multi-agent failure taxonomy & telemetry collector."""

from __future__ import annotations

import asyncio
from collections import Counter, deque
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import threading
from typing import Any

from monika.core.container import clear_container_singleton, resolve_container_singleton

_MAST_SINGLETON_KEY = "singleton:mast_telemetry_collector"


class MastCategory(str, Enum):
    """Three high-level failure clusters from UC Berkeley MAST taxonomy."""

    SPECIFICATION = "specification_issues"
    MISALIGNMENT = "inter_agent_misalignment"
    VERIFICATION = "task_verification"


class MastFailureMode(str, Enum):
    """All 14 canonical MAST failure mode codes (FM-1.1 .. FM-3.3)."""

    FM_1_1 = "FM-1.1"
    FM_1_2 = "FM-1.2"
    FM_1_3 = "FM-1.3"
    FM_1_4 = "FM-1.4"
    FM_1_5 = "FM-1.5"
    FM_2_1 = "FM-2.1"
    FM_2_2 = "FM-2.2"
    FM_2_3 = "FM-2.3"
    FM_2_4 = "FM-2.4"
    FM_2_5 = "FM-2.5"
    FM_2_6 = "FM-2.6"
    FM_3_1 = "FM-3.1"
    FM_3_2 = "FM-3.2"
    FM_3_3 = "FM-3.3"


@dataclass(frozen=True)
class MastModeSpec:
    """Descriptor for one MAST failure mode and Monika's harness defense."""

    code: MastFailureMode
    category: MastCategory
    title: str
    harness_defense: str


MAST_TAXONOMY_SPECS: dict[MastFailureMode, MastModeSpec] = {
    MastFailureMode.FM_1_1: MastModeSpec(
        MastFailureMode.FM_1_1,
        MastCategory.SPECIFICATION,
        "Disobey task specification",
        "Capability packs, structured contracts, and Dual-Gate MissionEvaluator",
    ),
    MastFailureMode.FM_1_2: MastModeSpec(
        MastFailureMode.FM_1_2,
        MastCategory.SPECIFICATION,
        "Disobey role specification",
        "PermissionPolicy + RoleCapabilityProfile fail-closed scoping",
    ),
    MastFailureMode.FM_1_3: MastModeSpec(
        MastFailureMode.FM_1_3,
        MastCategory.SPECIFICATION,
        "Step repetition",
        "StallGuard + anti-oscillation tool signature dedup",
    ),
    MastFailureMode.FM_1_4: MastModeSpec(
        MastFailureMode.FM_1_4,
        MastCategory.SPECIFICATION,
        "Loss of conversation history",
        "Tree-structured SessionSurface + spill ledger + post-compaction state restoration",
    ),
    MastFailureMode.FM_1_5: MastModeSpec(
        MastFailureMode.FM_1_5,
        MastCategory.SPECIFICATION,
        "Unaware of termination conditions",
        "TurnStopAuditor mandatory tool & deliverable completion enforcement",
    ),
    MastFailureMode.FM_2_1: MastModeSpec(
        MastFailureMode.FM_2_1,
        MastCategory.MISALIGNMENT,
        "Conversation reset",
        "WAL turn crash recovery + deterministic role alternation repair",
    ),
    MastFailureMode.FM_2_2: MastModeSpec(
        MastFailureMode.FM_2_2,
        MastCategory.MISALIGNMENT,
        "Fail to ask for clarification",
        "PlanModeGuard & operator HITL clarification prompts",
    ),
    MastFailureMode.FM_2_3: MastModeSpec(
        MastFailureMode.FM_2_3,
        MastCategory.MISALIGNMENT,
        "Task derailment",
        "Mid-mission steering queue + Pareto / contract plateau detection",
    ),
    MastFailureMode.FM_2_4: MastModeSpec(
        MastFailureMode.FM_2_4,
        MastCategory.MISALIGNMENT,
        "Information withholding",
        "Full handoff summaries, LSP diagnostics, and distilled subagent briefs",
    ),
    MastFailureMode.FM_2_5: MastModeSpec(
        MastFailureMode.FM_2_5,
        MastCategory.MISALIGNMENT,
        "Ignored other agent input",
        "Parent dirty-WIP detection & Dual-Gate Skeptic remediation feedback",
    ),
    MastFailureMode.FM_2_6: MastModeSpec(
        MastFailureMode.FM_2_6,
        MastCategory.MISALIGNMENT,
        "Action-reasoning mismatch",
        "VerificationEvidenceLedger + inner grounding provenance checks",
    ),
    MastFailureMode.FM_3_1: MastModeSpec(
        MastFailureMode.FM_3_1,
        MastCategory.VERIFICATION,
        "Premature termination",
        "PhysicalDeliverableGate + TodoList unfinished item guard",
    ),
    MastFailureMode.FM_3_2: MastModeSpec(
        MastFailureMode.FM_3_2,
        MastCategory.VERIFICATION,
        "No or incomplete verification",
        "Post-edit diagnostics + MissionAcceptanceVerifier independent checks",
    ),
    MastFailureMode.FM_3_3: MastModeSpec(
        MastFailureMode.FM_3_3,
        MastCategory.VERIFICATION,
        "Incorrect verification",
        "Adversarial critic holdout probes & fail-closed oracle contracts",
    ),
}

_SIGNAL_KEYWORDS: tuple[tuple[tuple[str, ...], MastFailureMode], ...] = (
    (("repeat", "oscillat", "stall", "duplicate_call"), MastFailureMode.FM_1_3),
    (("context_loss", "compaction_loss", "missing_history"), MastFailureMode.FM_1_4),
    (("role_violation", "forbidden_tool", "permission_denied"), MastFailureMode.FM_1_2),
    (("termination", "mandatory_tool"), MastFailureMode.FM_1_5),
    (("premature", "unfinished_todo", "missing_deliverable"), MastFailureMode.FM_3_1),
    (("unverified", "missing_check", "syntax_error", "post_edit"), MastFailureMode.FM_3_2),
    (("wrong_verdict", "false_pass", "incorrect_verification"), MastFailureMode.FM_3_3),
    (("derail", "off_task"), MastFailureMode.FM_2_3),
    (("withheld", "missing_handoff"), MastFailureMode.FM_2_4),
    (("ignored_feedback", "dirty_worktree"), MastFailureMode.FM_2_5),
    (("mismatch", "ungrounded", "hallucinated_claim"), MastFailureMode.FM_2_6),
    (("clarif", "ambiguous"), MastFailureMode.FM_2_2),
    (("reset", "truncated_turn"), MastFailureMode.FM_2_1),
)


def classify_harness_signal(signal_text: str) -> MastFailureMode:
    """Deterministically map a harness failure signal string onto a MAST mode code."""
    low = str(signal_text or "").strip().lower()
    for tokens, mode in _SIGNAL_KEYWORDS:
        if any(tok in low for tok in tokens):
            return mode
    return MastFailureMode.FM_1_1


def _has_explicit_signal_keyword(signal_text: str) -> bool:
    low = str(signal_text or "").strip().lower()
    return any(any(tok in low for tok in tokens) for tokens, _ in _SIGNAL_KEYWORDS)


async def classify_harness_signals_batch_async(
    signals: Sequence[str],
    *,
    client: Any = None,
    settings: Mapping[str, Any] | None = None,
    timeout_seconds: float = 10.0,
) -> list[MastFailureMode]:
    """Classify runtime harness failure signals onto 14 MAST modes, batching ambiguous strings via Decision Model (#13)."""
    items = [str(s or "") for s in signals]
    if not items:
        return []
    results: list[MastFailureMode] = [classify_harness_signal(s) for s in items]
    ambiguous_indices = [idx for idx, s in enumerate(items) if not _has_explicit_signal_keyword(s)]
    if not ambiguous_indices:
        return results

    from monika.core.primitives.decision_primitives import Choice, normalize_decisions_questions
    from monika.domain.ports.runtime_ports import resolve_native_decision_client

    dec_client = resolve_native_decision_client(
        settings=settings,
        primary_client=client,
        gateway_role="decision_trigger_validator",
        task_role="decision_trigger_validator",
    )
    if dec_client is None:
        return results

    mode_by_code = {m.value: m for m in MastFailureMode}
    criteria = {
        spec.code.value: f"{spec.title} ({spec.category.value}; defense: {spec.harness_defense})"
        for spec in (MAST_TAXONOMY_SPECS[m] for m in MastFailureMode)
    }
    raw_qs = {
        f"sig_{pos}": Choice(
            instructions=f"Classify ambiguous harness failure signal #{pos + 1} onto the best matching MAST taxonomy mode:",
            criteria=criteria,
        )
        for pos in range(len(ambiguous_indices))
    }
    questions = normalize_decisions_questions(raw_qs, allow_indeterminate=False)
    state = {"signals": {f"sig_{pos}": items[idx][:400] for pos, idx in enumerate(ambiguous_indices)}}
    try:
        async with asyncio.timeout(timeout_seconds):
            res = await dec_client.classify_json(
                prompt="",
                state=state,
                decision_questions=questions,
                task_role="decision_trigger_validator",
            )
    except asyncio.CancelledError:
        raise
    except Exception:
        return results

    if not isinstance(res, Mapping) or not res:
        return results
    for pos, idx in enumerate(ambiguous_indices):
        raw_code = str(res.get(f"sig_{pos}") or "").strip().upper()
        if raw_code in mode_by_code:
            results[idx] = mode_by_code[raw_code]
    return results


@dataclass(frozen=True)
class MastTelemetryEvent:
    """Single observed or prevented MAST failure-mode incident."""

    mode: MastFailureMode
    category: MastCategory
    source: str
    detail: str
    prevented: bool
    timestamp: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.value,
            "category": self.category.value,
            "source": self.source,
            "detail": self.detail,
            "prevented": self.prevented,
            "timestamp": self.timestamp,
            "metadata": dict(self.metadata),
        }


class MastTelemetryCollector:
    """Bounded thread-safe collector tracking all 14 MAST failure modes across runs."""

    _singleton_key = _MAST_SINGLETON_KEY

    def __init__(self, *, max_events: int = 1000) -> None:
        self._max_events = max(1, int(max_events))
        self._events: deque[MastTelemetryEvent] = deque(maxlen=self._max_events)
        self._lock = threading.Lock()

    def record(
        self,
        mode: MastFailureMode,
        *,
        source: str,
        detail: str = "",
        prevented: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> MastTelemetryEvent:
        spec = MAST_TAXONOMY_SPECS[mode]
        evt = MastTelemetryEvent(
            mode=mode,
            category=spec.category,
            source=source.strip() or "harness",
            detail=detail.strip()[:300],
            prevented=bool(prevented),
            timestamp=datetime.now(timezone.utc).isoformat(),
            metadata=dict(metadata) if metadata else {},
        )
        with self._lock:
            self._events.append(evt)
        return evt

    def record_signal(
        self,
        signal_text: str,
        *,
        source: str,
        detail: str = "",
        prevented: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> MastTelemetryEvent:
        mode = classify_harness_signal(signal_text)
        return self.record(
            mode,
            source=source,
            detail=detail or signal_text,
            prevented=prevented,
            metadata=metadata,
        )

    async def arecord_signal(
        self,
        signal_text: str,
        *,
        source: str,
        detail: str = "",
        prevented: bool = True,
        metadata: dict[str, Any] | None = None,
        client: Any = None,
        settings: Mapping[str, Any] | None = None,
    ) -> MastTelemetryEvent:
        """Async variant falling back to 14-mode Decision taxonomy when keyword heuristic misses."""
        modes = await classify_harness_signals_batch_async([signal_text], client=client, settings=settings)
        mode = modes[0] if modes else MastFailureMode.FM_1_1
        return self.record(
            mode,
            source=source,
            detail=detail or signal_text,
            prevented=prevented,
            metadata=metadata,
        )

    def list_events(self, limit: int = 50) -> list[MastTelemetryEvent]:
        if limit <= 0:
            return []
        with self._lock:
            return list(self._events)[-limit:]

    def clear(self) -> None:
        with self._lock:
            self._events.clear()

    def summarize(self) -> dict[str, Any]:
        with self._lock:
            snapshot = list(self._events)
        by_mode: Counter[str] = Counter(e.mode.value for e in snapshot)
        by_category: Counter[str] = Counter(e.category.value for e in snapshot)
        prevented_count = sum(1 for e in snapshot if e.prevented)
        return {
            "taxonomy_modes_defined": len(MAST_TAXONOMY_SPECS),
            "total_events": len(snapshot),
            "prevented_count": prevented_count,
            "unmitigated_count": len(snapshot) - prevented_count,
            "by_mode": {m.value: by_mode.get(m.value, 0) for m in MastFailureMode},
            "by_category": {c.value: by_category.get(c.value, 0) for c in MastCategory},
            "specs": [
                {
                    "code": spec.code.value,
                    "category": spec.category.value,
                    "title": spec.title,
                    "harness_defense": spec.harness_defense,
                }
                for spec in (MAST_TAXONOMY_SPECS[m] for m in MastFailureMode)
            ],
            "recent": [asdict(e) for e in snapshot[-10:]],
        }


def get_mast_telemetry_collector() -> MastTelemetryCollector:
    """Resolve process-wide container singleton MastTelemetryCollector."""
    return resolve_container_singleton(_MAST_SINGLETON_KEY, MastTelemetryCollector)


def clear_mast_telemetry_collector() -> None:
    """Clear MastTelemetryCollector singleton cleanly in tests."""
    clear_container_singleton(_MAST_SINGLETON_KEY)


__all__ = [
    "MAST_TAXONOMY_SPECS",
    "MastCategory",
    "MastFailureMode",
    "MastModeSpec",
    "MastTelemetryCollector",
    "MastTelemetryEvent",
    "classify_harness_signal",
    "classify_harness_signals_batch_async",
    "clear_mast_telemetry_collector",
    "get_mast_telemetry_collector",
]
