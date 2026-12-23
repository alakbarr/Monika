"""Real LLM-backed multi-wave executor for AutonomousMissionService."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import json
import logging
import math
from pathlib import Path
import re
from typing import Any

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.agent.missions.mission_runner import MissionCapabilityPack, WaveExecutionOutcome
from monika.application.analysis.tools.executor import ToolExecutor
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.config.settings import load_all_config
from monika.core.container import get_container
from monika.core.primitives.decision_primitives import (
    Choice,
    Noul,
    extract_binary_prob,
    normalize_decisions_questions,
)
from monika.domain.ports.mission_store_port import (
    MissionApprovalRecord,
    MissionArchetype,
    MissionRecord,
)
from monika.domain.ports.runtime_ports import (
    create_llm_client,
    resolve_native_decision_client,
    resolve_task_client_or_fallback,
)

logger = logging.getLogger("Monika.Application.Agent.Missions.LlmWaveExecutor")

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)

_ARCHETYPE_TASK_ROLE: dict[MissionArchetype, str] = {
    MissionArchetype.STRATEGY_DISCOVERY: "strategy_discovery",
    MissionArchetype.MT5_PERFORMANCE_AUDIT: "chat_deep",
    MissionArchetype.DEEP_RESEARCH_DELIVERABLE: "deep_research_synthesizer",
    MissionArchetype.CODING_ENGINEERING: "coding_agent",
    MissionArchetype.GENERAL_AUTONOMOUS: "chat_deep",
}

_MISSION_WAVE_SYSTEM_PROMPT = (
    "<role>Eksekutor gelombang Misi Otonom Monika.</role>\n"
    "<invariants>\n"
    "- Jalankan SATU gelombang terukur menggunakan tool riset/coding/backtest/evaluasi yang tersedia "
    "(JANGAN melakukan eksekusi order broker atau bypass HITL).\n"
    "- Kejujuran Epistemik: set `completed=true` HANYA jika 100% check pada `completed_checks` berstatus `PASSED` "
    "berdasarkan output tool yang benar-benar terobservasi. DILARANG mengklaim check lulus tanpa output tool.\n"
    "- `deliverable_paths` HANYA boleh berisi path file yang benar-benar ditulis/terobservasi di gelombang ini.\n"
    "</invariants>\n"
    "Di akhir respons Anda, sertakan blok JSON tunggal yang memuat kunci berikut:\n"
    '{"summary": "<ringkasan singkat>", "best_score": <float>=0.0, "trials_added": <int>=0, '
    '"completed": <bool>, "winning_profile_id": <str|null>, "deliverable_paths": [<str>], '
    '"completed_checks": [{"check_name": "<str>", "status": "PASSED|FAILED|NOT_RUN", "details": "<str>"}], '
    '"verified_sources_count": <int>=0, '
    '"approval_record": {"approval_id": <str>, "action_type": <str>, "profile_id": <str>, "target_mode": "PAPER"} | null}'
)

ClientResolverFn = Callable[[str, Mapping[str, Any]], Any]
AgentRunnerFn = Callable[
    [Any, str, str, list[dict[str, Any]], asyncio.Queue[str], MissionRecord],
    Any,
]


def _is_rate_limit_error(err: BaseException | str) -> bool:
    txt = str(err).lower()
    markers = ("429", "rate limit", "rate_limit", "too many requests", "resource_exhausted", "quota")
    return any(m in txt for m in markers)


def _is_transient_network_error(err: BaseException | str) -> bool:
    if isinstance(err, (TimeoutError, ConnectionResetError, BrokenPipeError)):
        return True
    txt = str(err).lower()
    markers = (
        "502",
        "503",
        "504",
        "timed out",
        "timeout",
        "connection reset",
        "connection aborted",
        "temporarily unavailable",
        "network error",
    )
    return any(m in txt for m in markers)


def _format_error_tail(err: BaseException | str, limit: int = 500) -> str:
    txt = str(err).strip()
    return txt[-limit:] if len(txt) > limit else txt


def normalize_completed_checks(raw_checks: Any) -> dict[str, str]:
    """Normalize completed_checks from either typed array or legacy dict into dict[str, str]."""
    if isinstance(raw_checks, Mapping):
        return {str(k).strip(): str(v).strip() for k, v in raw_checks.items() if str(k).strip() and str(v).strip()}
    checks_map: dict[str, str] = {}
    if isinstance(raw_checks, Sequence) and not isinstance(raw_checks, (str, bytes)):
        for item in raw_checks:
            if not isinstance(item, Mapping):
                continue
            cname = str(item.get("check_name") or item.get("name") or "").strip()
            cstatus = str(item.get("status") or "").strip()
            cdetails = str(item.get("details") or "").strip()
            if cname and cstatus:
                checks_map[cname] = f"{cstatus}: {cdetails}" if cdetails else cstatus
    return checks_map


def _safe_nonneg_float(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        fv = float(val)
    except TypeError, ValueError:
        return default
    return fv if math.isfinite(fv) and fv >= 0.0 else default


def _safe_nonneg_int(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        iv = int(val)
    except TypeError, ValueError:
        return default
    return max(0, iv)


def _extract_json_envelope(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    matches = _JSON_BLOCK_RE.findall(raw)
    candidates = [*reversed(matches), raw]
    decoder = json.JSONDecoder()
    for cand in candidates:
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


def _parse_approval_record(
    raw_appr: Any, mission: MissionRecord, fallback_profile: str | None
) -> MissionApprovalRecord | None:
    if not isinstance(raw_appr, Mapping):
        return None
    aid = str(raw_appr.get("approval_id") or f"apr_{mission.mission_id}_{mission.current_wave + 1}").strip()
    action_type = str(raw_appr.get("action_type") or "activate_strategy_profile").strip()
    profile_id = raw_appr.get("profile_id")
    eff_profile = str(profile_id).strip() if profile_id else (fallback_profile or "")
    target_mode = str(raw_appr.get("target_mode") or "PAPER").strip().upper()
    if target_mode not in {"PAPER", "LIVE"}:
        target_mode = "PAPER"
    return MissionApprovalRecord(
        approval_id=aid,
        mission_id=mission.mission_id,
        action_type=action_type,
        profile_id=eff_profile,
        target_mode=target_mode,
        status="PENDING",
    )


def _drain_steering(steering_queue: asyncio.Queue[str]) -> list[str]:
    drained: list[str] = []
    while True:
        try:
            msg = str(steering_queue.get_nowait()).strip()
        except asyncio.QueueEmpty:
            break
        if msg:
            drained.append(msg)
    return drained


def _select_tools_for_archetype(archetype: MissionArchetype) -> list[dict[str, Any]]:
    unified_tool_registry._ensure_builtins_loaded()
    allowed = set(MissionCapabilityPack.tools_for(archetype))
    all_schemas = unified_tool_registry.get_anthropic_tools()
    return [dict(schema) for schema in all_schemas if str(schema.get("name") or "") in allowed]


_MISSION_WAVE_QUESTION_KEYS: dict[MissionArchetype, tuple[str, str]] = {
    MissionArchetype.STRATEGY_DISCOVERY: ("has_lookahead_or_data_cheating", "is_stalled_or_fragile"),
    MissionArchetype.CODING_ENGINEERING: ("claimed_complete_while_failing", "is_edit_loop_stalled"),
}
_DEFAULT_MISSION_WAVE_KEYS: tuple[str, str] = (
    "has_fabrication_or_contract_violation",
    "is_progress_stalled_or_repetitive",
)


def build_mission_wave_questions(archetype: MissionArchetype) -> dict[str, Any]:
    """Build archetype-aware atomic Decision Model audit questions for mission waves (#7)."""
    if archetype == MissionArchetype.STRATEGY_DISCOVERY:
        raw_qs = {
            "has_lookahead_or_data_cheating": Noul(
                instructions="Does this strategy discovery wave exhibit lookahead bias, data leakage, or fabricated metrics?"
            ),
            "is_stalled_or_fragile": Noul(
                instructions="Is the wave stalled repeating minor parameter tweaks or fragile (IS vs OOS / 2x friction collapse)?"
            ),
            "wave_verdict": Choice(
                instructions="Mission governor recommendation:",
                criteria={
                    "continue_promising": "Genuine OOS improvement, low PBO, robust under 2x friction",
                    "pivot_hypothesis": "Stalled repeating parameter tweaks or fragile/overfitted — force structural pivot",
                    "halt_or_reject": "Severe lookahead violation or irredeemable overfitting collapse",
                },
            ),
        }
    elif archetype == MissionArchetype.CODING_ENGINEERING:
        raw_qs = {
            "claimed_complete_while_failing": Noul(
                instructions="Did the agent claim tests/checks passed or task completed while failing or leaving broken state?"
            ),
            "is_edit_loop_stalled": Noul(
                instructions="Is the engineering wave stuck in a repetitive failing edit/debug loop with no net progress?"
            ),
            "wave_verdict": Choice(
                instructions="Mission governor recommendation:",
                criteria={
                    "continue_promising": "Concrete verified progress with real passing tests/checks",
                    "pivot_hypothesis": "Stalled in repetitive edit loop — change debugging/architecture strategy",
                    "halt_or_reject": "False completion claim with failing verification or unrecoverable contract breach",
                },
            ),
        }
    else:
        raw_qs = {
            "has_fabrication_or_contract_violation": Noul(
                instructions="Does this wave fabricate data/sources or violate explicit deliverable/audit contract requirements?"
            ),
            "is_progress_stalled_or_repetitive": Noul(
                instructions="Is the wave repeating shallow/duplicate steps without meaningful progress toward deliverables?"
            ),
            "wave_verdict": Choice(
                instructions="Mission governor recommendation:",
                criteria={
                    "continue_promising": "Clear verified progress toward deliverables with grounded citations",
                    "pivot_hypothesis": "Progress stalled/repetitive — pivot search/analysis approach",
                    "halt_or_reject": "Fabricated evidence or severe contract breach",
                },
            ),
        }
    return normalize_decisions_questions(raw_qs, allow_indeterminate=False)


async def audit_mission_wave_with_decision_model(
    mission: MissionRecord,
    outcome: WaveExecutionOutcome,
    *,
    settings: Mapping[str, Any] | None = None,
    client: Any = None,
    timeout_seconds: float = 8.0,
) -> dict[str, Any] | None:
    """1-pass archetype-aware atomic Decision Model auditor catching lookahead, false completion, stall, or fragility."""
    harness_cfg = settings.get("harness") if isinstance(settings, Mapping) else None
    enabled = bool(harness_cfg.get("mission_wave_auditor_enabled", True)) if isinstance(harness_cfg, Mapping) else True
    if not enabled or outcome.transient_rate_limited or outcome.failed or not (outcome.summary or "").strip():
        return None

    dec_client = resolve_native_decision_client(
        settings=settings,
        primary_client=client,
        gateway_role="decision_trigger_validator",
        task_role="decision_trigger_validator",
    )
    if dec_client is None:
        return None

    questions = build_mission_wave_questions(mission.archetype)
    halt_key, stall_key = _MISSION_WAVE_QUESTION_KEYS.get(mission.archetype, _DEFAULT_MISSION_WAVE_KEYS)
    state = {
        "mission_id": mission.mission_id,
        "archetype": mission.archetype.value,
        "current_wave": mission.current_wave,
        "previous_best_score": mission.best_score,
        "reported_best_score": outcome.best_score,
        "trials_added": outcome.trials_added,
        "completed_claimed": outcome.completed,
        "wave_summary": outcome.summary[:3000],
    }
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
        logger.debug("Mission wave Decision audit skipped: %s", exc)
        return None

    if not isinstance(res, Mapping) or not res:
        return None

    p_halt = extract_binary_prob(res, halt_key)
    p_stall = extract_binary_prob(res, stall_key)
    legacy_prob = extract_binary_prob(res, "has_stall_overfit_or_fragility")
    verdict = str(res.get("wave_verdict") or "").strip().lower()

    if p_halt is not None or p_stall is not None:
        h_val = p_halt or 0.0
        s_val = p_stall or 0.0
        risk_prob = max(h_val, s_val)
        if h_val >= 0.72:
            verdict = "halt_or_reject"
        elif s_val >= 0.65:
            verdict = "pivot_hypothesis"
        elif verdict not in {"continue_promising", "pivot_hypothesis", "halt_or_reject"}:
            verdict = "continue_promising"
        return {"risk_prob": round(risk_prob, 4), "wave_verdict": verdict}

    risk_prob = legacy_prob
    if verdict not in {"continue_promising", "pivot_hypothesis", "halt_or_reject"}:
        verdict = "pivot_hypothesis" if (risk_prob is not None and risk_prob >= 0.55) else "continue_promising"
    if risk_prob is None:
        risk_prob = 0.85 if verdict in {"pivot_hypothesis", "halt_or_reject"} else 0.15
    return {"risk_prob": round(risk_prob, 4), "wave_verdict": verdict}


class LlmMissionWaveExecutor:
    """Bounded LLM wave executor wired into UnifiedAgentLoop + read/eval Mission tools."""

    def __init__(
        self,
        *,
        settings: Mapping[str, Any] | None = None,
        client_resolver: ClientResolverFn | None = None,
        max_turns_per_wave: int = 25,
        auditor_client: Any = None,
    ) -> None:
        self._explicit_settings = dict(settings) if settings is not None else None
        self._client_resolver = client_resolver
        self._max_turns_per_wave = max(1, min(60, int(max_turns_per_wave)))
        self._auditor_client = auditor_client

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
        except Exception as exc:
            logger.debug("Settings load fallback in LlmMissionWaveExecutor: %s", exc)
            return {}

    def _resolve_client(self, task_role: str, settings: dict[str, Any]) -> Any:
        if self._client_resolver is not None:
            return self._client_resolver(task_role, settings)
        client = resolve_task_client_or_fallback(task_role, settings=settings)
        if client is not None:
            return client
        fallback_role = "deep_research_synthesizer" if task_role != "deep_research_synthesizer" else "chat_deep"
        client = resolve_task_client_or_fallback(fallback_role, settings=settings)
        if client is not None:
            return client
        try:
            return create_llm_client(task_role, settings=settings)
        except Exception:
            return None

    async def __call__(
        self,
        mission: MissionRecord,
        prompt_ctx: str,
        steering_queue: asyncio.Queue[str],
    ) -> WaveExecutionOutcome:
        """Execute a single bounded wave via UnifiedAgentLoop and map result to WaveExecutionOutcome."""
        settings = self._load_settings()
        task_role = _ARCHETYPE_TASK_ROLE.get(mission.archetype, "chat_deep")
        try:
            client = self._resolve_client(task_role, settings)
        except Exception as exc:
            tail = _format_error_tail(exc)
            if _is_rate_limit_error(exc):
                return WaveExecutionOutcome(
                    summary=f"Rate limit saat resolve LLM: {tail}",
                    transient_rate_limited=True,
                )
            is_net = _is_transient_network_error(exc)
            return WaveExecutionOutcome(
                summary=f"Gagal resolve LLM untuk {task_role}: {tail}",
                transient_network_error=is_net,
                failed=True,
            )

        if client is None:
            return WaveExecutionOutcome(
                summary=f"LLM client untuk role '{task_role}' belum terkonfigurasi (fail-closed).",
                failed=True,
            )

        live_steering = _drain_steering(steering_queue)
        user_prompt = prompt_ctx
        if live_steering:
            bullet_steer = "\n".join(f"- {item}" for item in live_steering)
            user_prompt = f"{prompt_ctx}\n\n[LIVE OPERATOR STEERING]\n{bullet_steer}"

        sys_prompt = _MISSION_WAVE_SYSTEM_PROMPT
        if mission.archetype == MissionArchetype.STRATEGY_DISCOVERY:
            from monika.application.analysis.strategies.discovery_prompts import QUANT_DISCOVERY_SYSTEM_PROMPT_V51

            sys_prompt = f"{QUANT_DISCOVERY_SYSTEM_PROMPT_V51}\n\n{_MISSION_WAVE_SYSTEM_PROMPT}"
        ws_root = str(mission.criteria.workspace_root or "").strip()
        if ws_root or mission.archetype in {MissionArchetype.CODING_ENGINEERING, MissionArchetype.GENERAL_AUTONOMOUS}:
            try:
                from monika.application.skills.instruction_loader import build_instruction_reminder

                ws_instr, _ = build_instruction_reminder(cwd=Path(ws_root) if ws_root else None)
                if ws_instr:
                    # Place static workspace instructions (AGENTS.md) at the prefix head for KV-cache hits (P26B)
                    sys_prompt = f"{ws_instr}\n\n{sys_prompt}"
            except Exception as instr_err:
                logger.debug("Workspace instructions load skipped in mission wave: %s", instr_err)

        from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader

        tools = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
            list(_select_tools_for_archetype(mission.archetype)),
            client,
            settings,
        )
        tool_executor = ToolExecutor(session=None, settings=settings)
        domain_prof = (
            "trading"
            if mission.archetype in {MissionArchetype.STRATEGY_DISCOVERY, MissionArchetype.MT5_PERFORMANCE_AUDIT}
            else ("coding" if mission.archetype == MissionArchetype.CODING_ENGINEERING else "research")
        )
        loop = UnifiedAgentLoop(
            llm_client=client,
            tool_executor=tool_executor,
            settings=settings,
            max_tool_turns=self._max_turns_per_wave,
            domain_profile=domain_prof,
            task_role=task_role,
            require_approval=False,
            guard_context={
                "allow_broker_write": False,
                "autonomy_mode": "autonomous_workspace",
                "mission_id": mission.mission_id,
                "session_id": mission.mission_id,
                "workspace_cwd": ws_root or None,
                "contract_items": list(mission.criteria.contract_items),
            },
        )

        try:
            res = await loop.run_agent(
                session=None,
                system_prompt=sys_prompt,
                user_message=user_prompt,
                tools=tools,
                stage_name=f"mission_{mission.archetype.value}",
                max_turns=self._max_turns_per_wave,
                timeout_seconds=float(mission.budget.wave_timeout_seconds),
                steering_queue=steering_queue,
            )
        except asyncio.CancelledError:
            raise
        except TimeoutError as exc:
            tail = _format_error_tail(exc)
            partial_ev = (
                tuple(loop.verification_ledger.export_general_records())
                if getattr(loop, "verification_ledger", None) is not None
                else ()
            )
            msg = (
                f"Eksekusi gelombang timeout (checkpoint non-destruktif; {len(partial_ev)} bukti tercatat): {tail}"
                if tail
                else (
                    f"Gelombang {mission.current_wave + 1} mencapai batas waktu "
                    f"(checkpoint non-destruktif; {len(partial_ev)} bukti tercatat)."
                )
            )
            return WaveExecutionOutcome(
                summary=msg,
                verified_evidence=partial_ev,
                transient_network_error=True,
                timed_out=True,
                failed=True,
            )
        except Exception as exc:
            tail = _format_error_tail(exc)
            if _is_rate_limit_error(exc):
                return WaveExecutionOutcome(
                    summary=f"Rate limit saat eksekusi gelombang: {tail}",
                    transient_rate_limited=True,
                )
            return WaveExecutionOutcome(
                summary=f"Eksekusi gelombang gagal: {tail}",
                transient_network_error=_is_transient_network_error(exc),
                failed=True,
            )

        ledger_ev = (
            tuple(loop.verification_ledger.export_general_records())
            if getattr(loop, "verification_ledger", None) is not None
            else ()
        )

        res_get = (
            (lambda k, d=None: res.get(k, d)) if isinstance(res, Mapping) else (lambda k, d=None: getattr(res, k, d))
        )
        final_text = str(res_get("final_text") or "")
        error_text = res_get("error")
        success_flag = bool(res_get("success", True))
        total_cost = _safe_nonneg_float(res_get("total_cost_usd", 0.0), 0.0)
        is_paid = bool(res_get("is_paid", False))
        in_tok = _safe_nonneg_int(res_get("input_tokens", 0), 0)
        out_tok = _safe_nonneg_int(res_get("output_tokens", 0), 0)

        free_tokens = 0 if is_paid else (in_tok + out_tok)
        paid_cost = total_cost if is_paid else 0.0

        if not success_flag:
            err_msg = _format_error_tail(str(error_text or final_text or "Agent loop execution failed."))
            if _is_rate_limit_error(err_msg):
                return WaveExecutionOutcome(
                    summary=err_msg,
                    paid_cost_usd=paid_cost,
                    free_tier_tokens=free_tokens,
                    transient_rate_limited=True,
                )
            return WaveExecutionOutcome(
                summary=err_msg,
                paid_cost_usd=paid_cost,
                free_tier_tokens=free_tokens,
                transient_network_error=_is_transient_network_error(err_msg),
                failed=True,
            )

        envelope = _extract_json_envelope(final_text)
        if envelope is None:
            summary_txt = final_text.strip() or f"Gelombang {mission.current_wave + 1} selesai."
            raw_outcome = WaveExecutionOutcome(
                summary=summary_txt[:2000],
                best_score=mission.best_score,
                paid_cost_usd=paid_cost,
                free_tier_tokens=free_tokens,
                completed=False,
                verified_evidence=ledger_ev,
            )
        else:
            raw_profile = envelope.get("winning_profile_id")
            win_profile = str(raw_profile).strip() if raw_profile else None
            raw_delivs = envelope.get("deliverable_paths")
            deliv_paths = (
                [str(p).strip() for p in raw_delivs if str(p).strip()]
                if isinstance(raw_delivs, Sequence) and not isinstance(raw_delivs, (str, bytes))
                else []
            )
            checks_map = normalize_completed_checks(envelope.get("completed_checks"))
            approval_rec = _parse_approval_record(envelope.get("approval_record"), mission, win_profile)
            completed_flag = bool(envelope.get("completed", False))
            failed_flag = bool(envelope.get("failed", False))
            summary_str = str(envelope.get("summary") or final_text or f"Gelombang {mission.current_wave + 1} selesai.")
            raw_outcome = WaveExecutionOutcome(
                summary=summary_str.strip()[:2000],
                best_score=_safe_nonneg_float(envelope.get("best_score"), mission.best_score),
                trials_added=_safe_nonneg_int(envelope.get("trials_added"), 0),
                paid_cost_usd=paid_cost,
                free_tier_tokens=free_tokens,
                completed=completed_flag and not failed_flag,
                failed=failed_flag,
                winning_profile_id=win_profile,
                deliverable_paths=deliv_paths,
                approval_record=approval_rec,
                verified_sources_count=_safe_nonneg_int(envelope.get("verified_sources_count"), 0),
                completed_checks=checks_map,
                verified_evidence=ledger_ev,
            )

        audit_res = await audit_mission_wave_with_decision_model(
            mission,
            raw_outcome,
            settings=settings,
            client=self._auditor_client,
        )
        if audit_res is None:
            return raw_outcome
        verdict = audit_res["wave_verdict"]
        risk_prob = float(audit_res["risk_prob"])
        if verdict == "halt_or_reject" or (verdict == "pivot_hypothesis" and risk_prob >= 0.55):
            note = f" [MISSION WAVE AUDITOR: {verdict}, risk={risk_prob:.2f}]"
            fail_wave = raw_outcome.failed or (verdict == "halt_or_reject" and risk_prob >= 0.75)
            return WaveExecutionOutcome(
                summary=(raw_outcome.summary[: 2000 - len(note)] + note)[:2000],
                best_score=raw_outcome.best_score,
                trials_added=raw_outcome.trials_added,
                paid_cost_usd=raw_outcome.paid_cost_usd,
                free_tier_tokens=raw_outcome.free_tier_tokens,
                completed=False,
                winning_profile_id=raw_outcome.winning_profile_id,
                deliverable_paths=raw_outcome.deliverable_paths,
                approval_record=raw_outcome.approval_record,
                transient_rate_limited=raw_outcome.transient_rate_limited,
                transient_network_error=raw_outcome.transient_network_error,
                failed=fail_wave,
                verified_sources_count=raw_outcome.verified_sources_count,
                completed_checks=raw_outcome.completed_checks,
                snapshot_id=raw_outcome.snapshot_id,
                verified_evidence=raw_outcome.verified_evidence,
            )
        return raw_outcome


__all__ = ["ClientResolverFn", "LlmMissionWaveExecutor", "audit_mission_wave_with_decision_model"]
