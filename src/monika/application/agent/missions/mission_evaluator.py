"""Independent Skeptic Evaluator (Planner -> Generator -> Skeptic Evaluator Dual Gate)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import re
import subprocess
from typing import Any

from monika.application.agent.missions.mission_acceptance_verifier import (
    VerificationResult,
    verify_coding_or_contract_mission,
    verify_coding_or_contract_mission_async,
    verify_deliverable_mission,
    verify_strategy_8_point_proof,
)
from monika.application.agent.missions.mission_initializer import format_head_tail
from monika.core.config.settings import load_all_config
from monika.core.container import get_container
from monika.domain.ports.mission_store_port import (
    MissionArchetype,
    MissionRecord,
    MissionWaveRecord,
)
from monika.core.primitives.decision_primitives import (
    Noul,
    extract_binary_prob,
    normalize_decisions_questions,
)
from monika.domain.ports.runtime_ports import (
    create_llm_client,
    resolve_native_decision_client,
    resolve_task_client_or_fallback,
)

# Lazy-bound on demand to preserve cold-start import boundaries while supporting test patching
ToolExecutor: Any = None
UnifiedAgentLoop: Any = None

logger = logging.getLogger("Monika.Application.Agent.Missions.MissionEvaluator")

_EVAL_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)

EVALUATOR_READONLY_TOOLS: tuple[str, ...] = (
    "read_file",
    "search_files",
    "lsp_query",
    "search_system_docs",
    "inspect_monika_runtime",
    "terminal",
)

_SKEPTIC_SYSTEM_PROMPT = (
    "You are an independent, skeptical QA & Code Acceptance Evaluator verifying a completed autonomous mission. "
    "You work in a strictly READ-ONLY sandbox (0 file edits, 0 broker actions). Do NOT trust the Generator's claims "
    "without checking actual files, diffs, deliverables, and contract items. Default to FAIL unless concrete evidence proves "
    "every requirement passed.\n"
    "End your response with ONE strict JSON object:\n"
    '{"passed": <bool>, "score": <float 0..1>, "passed_items": [<str>], "failed_items": [<str>], '
    '"evidence": [<str>], "remediation_brief": "<concise actionable fix list if failed>"}'
)

EvaluatorClientResolverFn = Callable[[str, Mapping[str, Any]], Any]


@dataclass(frozen=True)
class MissionEvaluationVerdict:
    """Structured Dual-Gate acceptance verdict persisted in mission_waves.evaluation_json."""

    passed: bool = False
    score: float = 0.0
    passed_items: list[str] = field(default_factory=list)
    failed_items: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    remediation_brief: str = ""
    diff_summary: str = ""
    deterministic_passed: bool = False
    evaluator_mode: str = "dual_gate"

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "score": self.score,
            "passed_items": list(self.passed_items),
            "failed_items": list(self.failed_items),
            "evidence": list(self.evidence),
            "remediation_brief": self.remediation_brief,
            "diff_summary": self.diff_summary,
            "deterministic_passed": self.deterministic_passed,
            "evaluator_mode": self.evaluator_mode,
        }


def _git_diff_summary_sync(workspace_root: str) -> str:
    ws = Path(workspace_root)
    if not ws.is_dir() or not (ws / ".git").exists():
        return ""
    status_proc = subprocess.run(
        ["git", "-C", str(ws), "status", "--short"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5.0,
        check=False,
    )
    diff_proc = subprocess.run(
        ["git", "-C", str(ws), "diff", "--stat"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5.0,
        check=False,
    )
    hunk_proc = subprocess.run(
        ["git", "-C", str(ws), "diff", "-U3"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5.0,
        check=False,
    )
    parts: list[str] = []
    if status_proc.stdout.strip():
        parts.append("STATUS:\n" + format_head_tail(status_proc.stdout.strip(), max_chars=1800))
    if diff_proc.stdout.strip():
        parts.append("DIFF:\n" + format_head_tail(diff_proc.stdout.strip(), max_chars=2000))
    if hunk_proc.stdout.strip():
        parts.append("PATCH:\n" + format_head_tail(hunk_proc.stdout.strip(), max_chars=8000))
    return format_head_tail("\n".join(parts), max_chars=12000)


async def capture_workspace_diff_summary(workspace_root: str | None) -> str:
    """Capture bounded read-only git status/diff summary for Skeptic Evaluator context."""
    root = (workspace_root or "").strip()
    if not root:
        return ""
    try:
        async with asyncio.timeout(8.0):
            return await asyncio.to_thread(_git_diff_summary_sync, root)
    except asyncio.CancelledError:
        raise
    except (OSError, subprocess.SubprocessError, TimeoutError) as exc:
        logger.debug("Read-only workspace diff capture skipped for %s: %s", root, exc)
        return ""


def _extract_eval_json(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    fenced = _EVAL_JSON_BLOCK_RE.findall(raw)
    decoder = json.JSONDecoder()
    for cand in [*reversed(fenced), raw]:
        cand_s = cand.strip()
        try:
            obj = json.loads(cand_s)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            idx = cand_s.rfind("{")
            while idx >= 0:
                try:
                    parsed, _ = decoder.raw_decode(cand_s[idx:])
                    return dict(parsed)
                except json.JSONDecodeError:
                    idx = cand_s.rfind("{", 0, idx)
                    continue
    return None


def _select_readonly_eval_tools() -> list[dict[str, Any]]:
    from monika.application.analysis.tools.unified_registry import unified_tool_registry

    unified_tool_registry._ensure_builtins_loaded()
    allowed = set(EVALUATOR_READONLY_TOOLS)
    all_schemas = unified_tool_registry.get_anthropic_tools()
    return [dict(schema) for schema in all_schemas if str(schema.get("name") or "") in allowed]


def _resolve_deterministic_gate_kind(
    mission: MissionRecord,
    deliverable_paths: Sequence[str],
) -> str:
    criteria = mission.criteria
    if mission.archetype == MissionArchetype.DEEP_RESEARCH_DELIVERABLE and not criteria.contract_items:
        has_deliv_reqs = bool(
            deliverable_paths
            or criteria.required_deliverable_extensions
            or criteria.required_sections
            or criteria.min_verified_sources > 0
        )
        return "deliverable" if has_deliv_reqs else "none"
    if mission.archetype in {MissionArchetype.CODING_ENGINEERING, MissionArchetype.GENERAL_AUTONOMOUS} or (
        bool(criteria.contract_items) or bool(criteria.workspace_root) or bool(criteria.required_checks)
    ):
        return "coding_contract"
    if deliverable_paths or criteria.required_deliverable_extensions or criteria.required_sections:
        return "deliverable"
    return "none"


def _run_deterministic_gate(
    mission: MissionRecord,
    *,
    deliverable_paths: Sequence[str],
    completed_checks: Mapping[str, str],
    diff_summary: str,
    verified_sources_count: int,
) -> VerificationResult | None:
    kind = _resolve_deterministic_gate_kind(mission, deliverable_paths)
    if mission.archetype == MissionArchetype.STRATEGY_DISCOVERY and "strategy_8pt_payload" in completed_checks:
        try:
            payload = json.loads(str(completed_checks["strategy_8pt_payload"]))
            if isinstance(payload, Mapping):
                return verify_strategy_8_point_proof(**dict(payload), criteria=mission.criteria)
        except Exception as exc:
            return VerificationResult(
                passed=False,
                failed_gates=["P1_INVALID_8PT_PAYLOAD"],
                scorecard_lines_id=[f"Invalid strategy_8pt_payload: {exc}"],
                certification=None,
                metrics_summary={},
            )
    if kind == "deliverable":
        return verify_deliverable_mission(
            deliverable_paths,
            mission.criteria,
            verified_sources_count=verified_sources_count,
        )
    if kind == "coding_contract":
        return verify_coding_or_contract_mission(
            deliverable_paths,
            mission.criteria,
            completed_checks=completed_checks,
            diff_summary=diff_summary,
            verified_sources_count=verified_sources_count,
        )
    return None


async def _run_deterministic_gate_async(
    mission: MissionRecord,
    *,
    deliverable_paths: Sequence[str],
    completed_checks: Mapping[str, str],
    diff_summary: str,
    verified_sources_count: int,
    verified_evidence: Sequence[Mapping[str, Any]] | None = None,
) -> VerificationResult | None:
    kind = _resolve_deterministic_gate_kind(mission, deliverable_paths)
    if mission.archetype == MissionArchetype.STRATEGY_DISCOVERY and "strategy_8pt_payload" in completed_checks:
        try:
            payload = json.loads(str(completed_checks["strategy_8pt_payload"]))
            if isinstance(payload, Mapping):
                return verify_strategy_8_point_proof(**dict(payload), criteria=mission.criteria)
        except Exception as exc:
            return VerificationResult(
                passed=False,
                failed_gates=["P1_INVALID_8PT_PAYLOAD"],
                scorecard_lines_id=[f"Invalid strategy_8pt_payload: {exc}"],
                certification=None,
                metrics_summary={},
            )
    if kind == "deliverable":
        return verify_deliverable_mission(
            deliverable_paths,
            mission.criteria,
            verified_sources_count=verified_sources_count,
        )
    if kind == "coding_contract":
        return await verify_coding_or_contract_mission_async(
            deliverable_paths,
            mission.criteria,
            completed_checks=completed_checks,
            diff_summary=diff_summary,
            verified_sources_count=verified_sources_count,
            verified_evidence=verified_evidence,
        )
    return None


class MissionEvaluator:
    """Clean-context Dual-Gate Skeptic Evaluator (deterministic checks + read-only LLM audit)."""

    def __init__(
        self,
        *,
        settings: Mapping[str, Any] | None = None,
        client_resolver: EvaluatorClientResolverFn | None = None,
        max_turns: int = 12,
        task_role: str = "plan_architect",
        default_auto_policy: bool = False,
        decision_client: Any = None,
    ) -> None:
        self._explicit_settings = dict(settings) if settings is not None else None
        self._client_resolver = client_resolver
        self._max_turns = max(1, min(25, int(max_turns)))
        self._task_role = task_role
        self._default_auto_policy = bool(default_auto_policy)
        self._decision_client = decision_client

    def _load_settings(self) -> dict[str, Any]:
        if self._explicit_settings is not None:
            return dict(self._explicit_settings)
        container = get_container()
        if container.has("settings"):
            cfg = container.get("settings")
            if isinstance(cfg, Mapping):
                return dict(cfg)
        try:
            loaded = load_all_config()
            return dict(loaded) if isinstance(loaded, Mapping) else {}
        except Exception:
            return {}

    async def _run_decision_pregate(
        self,
        *,
        mission: MissionRecord,
        generator_summary: str,
        diff_summary: str,
        recent_waves: Sequence[MissionWaveRecord],
        settings: Mapping[str, Any],
        deterministic_passed: bool,
        timeout_seconds: float = 6.0,
    ) -> MissionEvaluationVerdict | None:
        """System-1 fast-reject pre-gate before spawning 12-turn Skeptic (only when p_fail >= 0.80)."""
        harness_cfg = settings.get("harness") if isinstance(settings, Mapping) else None
        if isinstance(harness_cfg, Mapping) and harness_cfg.get("mission_evaluator_pregate_enabled") is False:
            return None
        dec_client = resolve_native_decision_client(
            settings=settings,
            primary_client=self._decision_client,
            gateway_role="decision_trigger_validator",
            task_role="decision_trigger_validator",
        )
        if dec_client is None:
            return None

        contract_lines = [
            f"- [{item.get('id', '?')}] {item.get('description', '')}" for item in mission.criteria.contract_items
        ]
        state = {
            "goal": mission.goal[:800],
            "archetype": mission.archetype.value,
            "contract_items": "\n".join(contract_lines)[:1500],
            "generator_summary": format_head_tail(generator_summary, max_chars=2500),
            "diff_summary": diff_summary[:1200],
            "recent_waves": [f"w{w.wave_number}[{w.status}]: {w.summary[:200]}" for w in recent_waves[-3:]],
        }
        questions = normalize_decisions_questions(
            {
                "obviously_fails_contract": Noul(
                    instructions=(
                        "Return YES ONLY when the generator summary/evidence blatantly violates explicit contract "
                        "requirements, leaves obvious unimplemented stubs, or fabricates passing claims; return NO when valid "
                        "or borderline requiring full read-only Skeptic inspection."
                    )
                )
            },
            allow_indeterminate=False,
        )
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
        except Exception as exc:
            logger.debug("MissionEvaluator Decision pre-gate bypassed to Skeptic: %s", exc)
            return None

        if not isinstance(res, Mapping) or not res:
            return None
        p_fail = extract_binary_prob(res, "obviously_fails_contract")
        if p_fail is not None and p_fail >= 0.80:
            return MissionEvaluationVerdict(
                passed=False,
                score=0.0,
                passed_items=[],
                failed_items=["DECISION_PREGATE_CONTRACT_BREACH"],
                evidence=[f"decision_pregate p_fail={p_fail:.2f}"],
                remediation_brief=(
                    f"System-1 Decision pre-gate fast-rejected blatant contract failure (p_fail={p_fail:.2f})."
                ),
                diff_summary=diff_summary,
                deterministic_passed=deterministic_passed,
                evaluator_mode="decision_pregate_fail",
            )
        return None

    def _resolve_client(self, settings: dict[str, Any]) -> Any:
        if self._client_resolver is not None:
            return self._client_resolver(self._task_role, settings)
        client = resolve_task_client_or_fallback(self._task_role, settings=settings)
        if client is not None:
            return client
        fallback_role = "chat_deep" if self._task_role != "chat_deep" else "deep_research_synthesizer"
        client = resolve_task_client_or_fallback(fallback_role, settings=settings)
        if client is not None:
            return client
        try:
            return create_llm_client(self._task_role, settings=settings)
        except Exception:
            return None

    def should_enforce(self, mission: MissionRecord, deliverable_paths: Sequence[str]) -> bool:
        """Return True when Dual Gate enforcement applies for this mission completion claim."""
        if not mission.criteria.require_independent_evaluator:
            return False
        if not self._default_auto_policy:
            return True
        c = mission.criteria
        return bool(
            mission.archetype == MissionArchetype.CODING_ENGINEERING
            or c.contract_items
            or c.workspace_root
            or c.required_checks
            or c.required_deliverable_extensions
            or c.required_sections
            or c.min_verified_sources > 0
            or deliverable_paths
        )

    async def evaluate_mission(
        self,
        mission: MissionRecord,
        *,
        generator_summary: str,
        deliverable_paths: Sequence[str] = (),
        completed_checks: Mapping[str, str] | None = None,
        verified_sources_count: int = 0,
        diff_summary: str = "",
        recent_waves: Sequence[MissionWaveRecord] = (),
        verified_evidence: Sequence[Mapping[str, Any]] | None = None,
    ) -> MissionEvaluationVerdict:
        """Execute deterministic acceptance checks + fresh read-only LLM skeptic audit."""
        eff_diff = diff_summary.strip() or await capture_workspace_diff_summary(mission.criteria.workspace_root)
        checks_map = dict(completed_checks or {})
        delivs = [str(p) for p in deliverable_paths if str(p).strip()]

        det = await _run_deterministic_gate_async(
            mission,
            deliverable_paths=delivs,
            completed_checks=checks_map,
            diff_summary=eff_diff,
            verified_sources_count=verified_sources_count,
            verified_evidence=verified_evidence,
        )
        if det is not None and not det.passed:
            brief = "; ".join(det.scorecard_lines_id) if det.scorecard_lines_id else ", ".join(det.failed_gates)
            return MissionEvaluationVerdict(
                passed=False,
                score=0.0,
                passed_items=[],
                failed_items=list(det.failed_gates),
                evidence=list(det.scorecard_lines_id),
                remediation_brief=f"Deterministic acceptance gate failed: {format_head_tail(brief, max_chars=500)}",
                diff_summary=eff_diff,
                deterministic_passed=False,
                evaluator_mode="deterministic_fail",
            )

        settings = self._load_settings()
        pregate_verdict = await self._run_decision_pregate(
            mission=mission,
            generator_summary=generator_summary,
            diff_summary=eff_diff,
            recent_waves=recent_waves,
            settings=settings,
            deterministic_passed=(det.passed if det is not None else True),
        )
        if pregate_verdict is not None:
            return pregate_verdict

        try:
            client = self._resolve_client(settings)
        except Exception as exc:
            return MissionEvaluationVerdict(
                passed=False,
                score=0.0,
                failed_items=["EVALUATOR_UNAVAILABLE"],
                remediation_brief=(
                    f"Evaluator client resolution failed (default FAIL): {format_head_tail(str(exc), max_chars=500)}"
                ),
                diff_summary=eff_diff,
                deterministic_passed=(det.passed if det is not None else True),
                evaluator_mode="default_fail",
            )

        if client is None:
            return MissionEvaluationVerdict(
                passed=False,
                score=0.0,
                failed_items=["EVALUATOR_UNAVAILABLE"],
                remediation_brief="Independent Evaluator LLM client not configured; failing closed.",
                diff_summary=eff_diff,
                deterministic_passed=(det.passed if det is not None else True),
                evaluator_mode="default_fail",
            )

        contract_lines = [
            f"- [{item.get('id', '?')}] {item.get('description', '')}" for item in mission.criteria.contract_items
        ]
        wave_notes = [
            f"- w{w.wave_number} [{w.status}]: {format_head_tail(w.summary, max_chars=250)}" for w in recent_waves[-3:]
        ]
        eval_prompt = "\n".join(
            [
                f"GOAL: {mission.goal}",
                f"ARCHETYPE: {mission.archetype.value}",
                f"GENERATOR SUMMARY: {format_head_tail(generator_summary, max_chars=3000)}",
                f"DELIVERABLE PATHS: {delivs}",
                "CONTRACT ITEMS:\n" + ("\n".join(contract_lines) if contract_lines else "(none)"),
                "DETERMINISTIC SCORECARD:\n" + ("\n".join(det.scorecard_lines_id) if det else "(none)"),
                "WORKSPACE DIFF:\n"
                + (format_head_tail(eff_diff, max_chars=12000) if eff_diff else "(no diff provided)"),
                "RECENT WAVES:\n" + ("\n".join(wave_notes) if wave_notes else "(first wave)"),
            ]
        )

        from monika.application.agent.harness.session_surface import SessionSurface

        loop_cls = UnifiedAgentLoop
        if loop_cls is None:
            from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop as _UnifiedAgentLoop

            loop_cls = _UnifiedAgentLoop
        executor_cls = ToolExecutor
        if executor_cls is None:
            from monika.application.analysis.tools.executor import ToolExecutor as _ToolExecutor

            executor_cls = _ToolExecutor

        fresh_surface = SessionSurface(session_id=f"{mission.mission_id}_eval_w{mission.current_wave + 1}")
        loop = loop_cls(
            llm_client=client,
            tool_executor=executor_cls(session=None, settings=settings),
            settings=settings,
            max_tool_turns=self._max_turns,
            domain_profile="coding"
            if mission.archetype == MissionArchetype.CODING_ENGINEERING
            else ("research" if mission.archetype != MissionArchetype.STRATEGY_DISCOVERY else "trading"),
            task_role=self._task_role,
            require_approval=False,
            guard_context={
                "allow_broker_write": False,
                "autonomy_mode": "strict_readonly",
                "mission_id": mission.mission_id,
                "session_id": fresh_surface.session_id,
                "workspace_cwd": mission.criteria.workspace_root or None,
            },
        )
        try:
            res = await loop.run_agent(
                session=None,
                system_prompt=_SKEPTIC_SYSTEM_PROMPT,
                user_message=eval_prompt,
                tools=_select_readonly_eval_tools(),
                stage_name="mission_independent_evaluator",
                surface=fresh_surface,
                max_turns=self._max_turns,
                timeout_seconds=min(float(mission.budget.wave_timeout_seconds), 180.0),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return MissionEvaluationVerdict(
                passed=False,
                score=0.0,
                failed_items=["EVALUATOR_RUNTIME_ERROR"],
                remediation_brief=f"Independent Evaluator error (default FAIL): {format_head_tail(str(exc), max_chars=500)}",
                diff_summary=eff_diff,
                deterministic_passed=(det.passed if det is not None else True),
                evaluator_mode="default_fail",
            )

        res_ok = bool(res.get("success", True)) if isinstance(res, Mapping) else bool(getattr(res, "success", True))
        final_text = str(
            res.get("final_text", "") if isinstance(res, Mapping) else getattr(res, "final_text", "") or ""
        )
        if not res_ok:
            err_tail = format_head_tail(
                str(res.get("error") if isinstance(res, Mapping) else getattr(res, "error", "") or final_text),
                max_chars=500,
            )
            return MissionEvaluationVerdict(
                passed=False,
                score=0.0,
                failed_items=["EVALUATOR_LOOP_FAILED"],
                remediation_brief=f"Evaluator loop failed (default FAIL): {err_tail}",
                diff_summary=eff_diff,
                deterministic_passed=(det.passed if det is not None else True),
                evaluator_mode="default_fail",
            )

        parsed = _extract_eval_json(final_text)
        if parsed is None:
            return MissionEvaluationVerdict(
                passed=False,
                score=0.0,
                failed_items=["EVALUATOR_UNPARSEABLE_VERDICT"],
                remediation_brief=(
                    f"Evaluator omitted strict JSON verdict (default FAIL): {format_head_tail(final_text, max_chars=500)}"
                ),
                diff_summary=eff_diff,
                deterministic_passed=(det.passed if det is not None else True),
                evaluator_mode="default_fail",
            )

        passed_items = [str(x) for x in (parsed.get("passed_items") or []) if str(x).strip()]
        failed_items = [str(x) for x in (parsed.get("failed_items") or []) if str(x).strip()]
        evidence = [str(x) for x in (parsed.get("evidence") or []) if str(x).strip()]
        raw_score = parsed.get("score", 0.0)
        try:
            score_val = (
                max(0.0, min(1.0, float(raw_score))) if not isinstance(raw_score, bool) else (1.0 if raw_score else 0.0)
            )
        except TypeError, ValueError:
            score_val = 0.0
        remediation = str(parsed.get("remediation_brief") or "").strip()
        explicit_pass = parsed.get("passed") is True and len(failed_items) == 0
        if not explicit_pass and not remediation:
            remediation = (
                f"Rejected by Independent Evaluator: "
                f"{', '.join(failed_items) or format_head_tail(final_text, max_chars=350)}"
            )
        return MissionEvaluationVerdict(
            passed=explicit_pass,
            score=score_val,
            passed_items=passed_items,
            failed_items=failed_items if not explicit_pass else [],
            evidence=evidence,
            remediation_brief=format_head_tail(remediation, max_chars=500) if remediation else "",
            diff_summary=eff_diff,
            deterministic_passed=(det.passed if det is not None else True),
            evaluator_mode="dual_gate",
        )


__all__ = [
    "EVALUATOR_READONLY_TOOLS",
    "EvaluatorClientResolverFn",
    "MissionEvaluationVerdict",
    "MissionEvaluator",
    "capture_workspace_diff_summary",
]
