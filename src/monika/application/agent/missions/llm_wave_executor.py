"""Real LLM-backed multi-wave executor for AutonomousMissionService."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import json
import logging
import math
import re
from typing import Any

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.agent.missions.mission_runner import WaveExecutionOutcome
from monika.application.analysis.tools.executor import ToolExecutor
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.config.settings import load_all_config
from monika.core.container import get_container
from monika.domain.ports.mission_store_port import (
    MissionApprovalRecord,
    MissionArchetype,
    MissionRecord,
)
from monika.domain.ports.runtime_ports import create_llm_client, resolve_task_client_or_fallback

logger = logging.getLogger("Monika.Application.Agent.Missions.LlmWaveExecutor")

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)

_ARCHETYPE_TASK_ROLE: dict[MissionArchetype, str] = {
    MissionArchetype.STRATEGY_DISCOVERY: "strategy_discovery",
    MissionArchetype.MT5_PERFORMANCE_AUDIT: "chat_deep",
    MissionArchetype.DEEP_RESEARCH_DELIVERABLE: "deep_research_synthesizer",
    MissionArchetype.GENERAL_AUTONOMOUS: "chat_deep",
}

_ARCHETYPE_CONCRETE_TOOLS: dict[MissionArchetype, frozenset[str]] = {
    MissionArchetype.STRATEGY_DISCOVERY: frozenset(
        {
            "run_strategy_backtest",
            "run_custom_strategy_backtest",
            "list_custom_strategies",
            "evaluate_custom_indicator",
            "manage_custom_indicator",
            "get_price_history",
            "get_technical_indicators",
            "search_system_docs",
            "inspect_monika_runtime",
            "skills_list",
            "skill_view",
        }
    ),
    MissionArchetype.MT5_PERFORMANCE_AUDIT: frozenset(
        {
            "get_mt5_trade_history",
            "get_price_history",
            "get_technical_indicators",
            "inspect_monika_runtime",
            "search_system_docs",
        }
    ),
    MissionArchetype.DEEP_RESEARCH_DELIVERABLE: frozenset(
        {
            "web_search",
            "read_url",
            "search_academic",
            "evaluate_custom_indicator",
            "manage_custom_indicator",
            "get_price_history",
            "search_system_docs",
            "inspect_monika_runtime",
            "skills_list",
            "skill_view",
        }
    ),
    MissionArchetype.GENERAL_AUTONOMOUS: frozenset(
        {
            "search_system_docs",
            "inspect_monika_runtime",
            "web_search",
            "read_url",
            "skills_list",
            "skill_view",
        }
    ),
}

_MISSION_WAVE_SYSTEM_PROMPT = (
    "Anda adalah eksekutor gelombang Misi Otonom Monika. Jalankan SATU gelombang terukur menggunakan "
    "tool riset/backtest/evaluasi yang tersedia (JANGAN melakukan eksekusi order broker atau bypass HITL). "
    "Di akhir respons Anda, sertakan blok JSON tunggal yang memuat kunci berikut:\n"
    '{"summary": "<ringkasan singkat>", "best_score": <float>=0.0, "trials_added": <int>=0, '
    '"completed": <bool>, "winning_profile_id": <str|null>, "deliverable_paths": [<str>], '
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
    allowed = _ARCHETYPE_CONCRETE_TOOLS.get(archetype, _ARCHETYPE_CONCRETE_TOOLS[MissionArchetype.GENERAL_AUTONOMOUS])
    all_schemas = unified_tool_registry.get_anthropic_tools()
    return [dict(schema) for schema in all_schemas if str(schema.get("name") or "") in allowed]


class LlmMissionWaveExecutor:
    """Bounded LLM wave executor wired into UnifiedAgentLoop + read/eval Mission tools."""

    def __init__(
        self,
        *,
        settings: Mapping[str, Any] | None = None,
        client_resolver: ClientResolverFn | None = None,
        max_turns_per_wave: int = 8,
    ) -> None:
        self._explicit_settings = dict(settings) if settings is not None else None
        self._client_resolver = client_resolver
        self._max_turns_per_wave = max(1, min(20, int(max_turns_per_wave)))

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
            if _is_rate_limit_error(exc):
                return WaveExecutionOutcome(summary=f"Rate limit saat resolve LLM: {exc}", transient_rate_limited=True)
            return WaveExecutionOutcome(summary=f"Gagal resolve LLM untuk {task_role}: {exc}", failed=True)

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

        tools = _select_tools_for_archetype(mission.archetype)
        tool_executor = ToolExecutor(session=None, settings=settings)
        loop = UnifiedAgentLoop(
            llm_client=client,
            tool_executor=tool_executor,
            settings=settings,
            max_tool_turns=self._max_turns_per_wave,
            domain_profile="trading"
            if mission.archetype in {MissionArchetype.STRATEGY_DISCOVERY, MissionArchetype.MT5_PERFORMANCE_AUDIT}
            else "research",
            task_role=task_role,
            require_approval=False,
        )

        try:
            res = await loop.run_agent(
                session=None,
                system_prompt=_MISSION_WAVE_SYSTEM_PROMPT,
                user_message=user_prompt,
                tools=tools,
                stage_name=f"mission_{mission.archetype.value}",
                max_turns=self._max_turns_per_wave,
                timeout_seconds=float(mission.budget.wave_timeout_seconds),
                steering_queue=steering_queue,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if _is_rate_limit_error(exc):
                return WaveExecutionOutcome(
                    summary=f"Rate limit saat eksekusi gelombang: {exc}", transient_rate_limited=True
                )
            return WaveExecutionOutcome(summary=f"Eksekusi gelombang gagal: {exc}", failed=True)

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
            err_msg = str(error_text or final_text or "Agent loop execution failed.")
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
                failed=True,
            )

        envelope = _extract_json_envelope(final_text)
        if envelope is None:
            summary_txt = final_text.strip() or f"Gelombang {mission.current_wave + 1} selesai."
            return WaveExecutionOutcome(
                summary=summary_txt[:2000],
                best_score=mission.best_score,
                paid_cost_usd=paid_cost,
                free_tier_tokens=free_tokens,
                completed=False,
            )

        raw_profile = envelope.get("winning_profile_id")
        win_profile = str(raw_profile).strip() if raw_profile else None
        raw_delivs = envelope.get("deliverable_paths")
        deliv_paths = (
            [str(p).strip() for p in raw_delivs if str(p).strip()]
            if isinstance(raw_delivs, Sequence) and not isinstance(raw_delivs, (str, bytes))
            else []
        )
        approval_rec = _parse_approval_record(envelope.get("approval_record"), mission, win_profile)
        completed_flag = bool(envelope.get("completed", False))
        failed_flag = bool(envelope.get("failed", False))
        summary_str = str(envelope.get("summary") or final_text or f"Gelombang {mission.current_wave + 1} selesai.")
        return WaveExecutionOutcome(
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
        )


__all__ = ["ClientResolverFn", "LlmMissionWaveExecutor"]
