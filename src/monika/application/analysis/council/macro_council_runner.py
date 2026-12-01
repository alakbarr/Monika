"""Self-contained 8-agent Macro-Regime Archetype Council runner.

Routes strictly grounded archetype candidates across the 8 canonical LLM task roles with
6h UTC Stage-1 macro caching, Top-K CAP8 slot budgeting, fail-closed timeout/429/hallucination
guards, and direct canonical ``AssetAnalysis`` emission into ``ExecutionService``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import json
import logging
from typing import Any, Optional

from monika.application.analysis.calculators.macro_regime_grounding import build_grounding_packet
from monika.application.analysis.prompt.macro_council_schemas import (
    ADJUDICATOR_SCHEMA,
    DEBATE_ADVOCATE_SCHEMA,
    JUDGE_SCHEMA,
    JUDGE_TIER_MULTIPLIERS,
    SPECIALIST_SCHEMA,
    STAGE1_REGIME_SCHEMA,
    build_adjudicator_prompt,
    build_debate_prompt,
    build_judge_prompt,
    build_specialist_prompt,
    build_stage1_macro_prompt,
    validate_zero_hallucination_payload,
)
from monika.core.risk.quant_scorecard import (
    MACRO_COUNCIL_SCORECARD_KEY,
    MACRO_COUNCIL_SLOT,
    build_macro_council_scorecard,
)
from monika.domain.market._global_council_specs import GLOBAL_SUB_CLUSTER_MAP
from monika.domain.market.instrument_identity import canonical_symbol
from monika.domain.ports.analysis_repository import AnalysisDataPort
from monika.domain.ports.macro_data_port import MacroDataPort
from monika.domain.ports.memory_store_port import MemoryStorePort
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

logger = logging.getLogger("TradingAgent.MacroCouncilRunner")

_STAGE1_CACHE_HOURS = 6
_MAX_TOP_K_PER_CYCLE = 4


class MacroCouncilRunner:
    """Orchestrates deterministic grounding + 8-agent Council deliberation + fail-closed execution."""

    def __init__(
        self,
        *,
        settings: Mapping[str, Any],
        model_gateway: ModelProviderGatewayPort,
        analysis_data: AnalysisDataPort,
        macro_data: MacroDataPort,
        memory_store: Optional[MemoryStorePort] = None,
        per_call_timeout_seconds: Optional[float] = None,
    ) -> None:
        self.settings = settings
        self.model_gateway = model_gateway
        self.analysis_data = analysis_data
        self.macro_data = macro_data
        self.memory_store = memory_store
        self._explicit_timeout_seconds: Optional[float] = (
            max(1.0, float(per_call_timeout_seconds)) if per_call_timeout_seconds is not None else None
        )
        self.per_call_timeout_seconds = (
            self._explicit_timeout_seconds if self._explicit_timeout_seconds is not None else 90.0
        )
        self._stage1_cache: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _stage1_bucket_key(ts_utc: datetime) -> str:
        aware = ts_utc if ts_utc.tzinfo is not None else ts_utc.replace(tzinfo=UTC)
        bucket = aware.hour // _STAGE1_CACHE_HOURS
        return f"{aware.strftime('%Y-%m-%d')}:B{bucket}"

    def _resolve_role_timeout(self, task_role: str) -> float:
        if self._explicit_timeout_seconds is not None:
            return self._explicit_timeout_seconds
        llm_cfg = self.settings.get("llm")
        role_cfg = llm_cfg.get("task_roles", {}).get(task_role) if isinstance(llm_cfg, Mapping) else None
        if isinstance(role_cfg, Mapping):
            for key in ("max_wall_clock_seconds", "per_model_timeout_seconds"):
                raw_timeout = role_cfg.get(key)
                if isinstance(raw_timeout, int | float) and not isinstance(raw_timeout, bool) and raw_timeout > 0:
                    return min(180.0, max(30.0, float(raw_timeout)))
            thinking = str(role_cfg.get("thinking") or "").strip().lower()
            if thinking == "xhigh":
                return 180.0
            if thinking == "high":
                return 120.0
        return self.per_call_timeout_seconds

    async def _invoke_role_json(
        self,
        task_role: str,
        system_prompt: str,
        user_prompt: str,
        schema: dict[str, Any],
    ) -> Optional[dict[str, Any]]:
        """Invoke a single canonical LLM role with strict timeout and fail-closed error handling."""
        eff_timeout = self._resolve_role_timeout(task_role)
        per_slot_timeout = (
            min(max(25.0, eff_timeout * 0.45), max(25.0, eff_timeout - 15.0)) if eff_timeout > 25.0 else eff_timeout
        )
        try:
            client = self.model_gateway.resolve_client_with_fallback(task_role, settings=self.settings)
            async with asyncio.timeout(eff_timeout):
                res = await client.generate_json(
                    prompt=user_prompt,
                    system=system_prompt,
                    schema=schema,
                    _per_model_timeout=per_slot_timeout,
                )
            return res if isinstance(res, dict) else None
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            logger.warning(
                f"[MacroCouncil] Role '{task_role}' failed closed: TimeoutError (exceeded {eff_timeout:.0f}s)"
            )
            return None
        except Exception as exc:
            logger.warning(f"[MacroCouncil] Role '{task_role}' failed closed: {type(exc).__name__}: {exc}")
            return None

    async def _get_or_compute_stage1(
        self,
        grounding: Mapping[str, Any],
        decision_time_utc: datetime,
    ) -> Optional[dict[str, Any]]:
        bucket_key = self._stage1_bucket_key(decision_time_utc)
        cached = self._stage1_cache.get(bucket_key)
        if cached is not None:
            ok, _, _, _ = validate_zero_hallucination_payload(
                grounding, cached, check_symbol_fields=False, check_scores=True
            )
            if ok:
                return cached
        sys_p, usr_p = build_stage1_macro_prompt(grounding)
        raw = await self._invoke_role_json("stage1_fundamental", sys_p, usr_p, STAGE1_REGIME_SCHEMA)
        ok, _, _, reason = validate_zero_hallucination_payload(
            grounding, raw, check_symbol_fields=False, check_scores=True
        )
        if not ok or raw is None:
            logger.warning(f"[MacroCouncil] Stage 1 failed zero-hallucination check ({reason}); failing closed.")
            return None
        self._stage1_cache[bucket_key] = raw
        return raw

    async def evaluate_candidate(
        self,
        grounding: Mapping[str, Any],
        *,
        decision_time_utc: datetime,
    ) -> dict[str, Any]:
        """Run the full 8-agent council for one grounded candidate; fail closed on any anomaly."""
        sym = str(grounding["symbol"])
        if grounding.get("hard_veto"):
            return {"symbol": sym, "approved": False, "reason": "hard_veto_macro_news"}

        stage1 = await self._get_or_compute_stage1(grounding, decision_time_utc)
        if stage1 is None:
            return {"symbol": sym, "approved": False, "reason": "stage1_failed_closed"}

        specialist_roles = ("specialist_technical", "specialist_sentiment", "specialist_macro")
        spec_results: dict[str, dict[str, Any]] = {}
        for role in specialist_roles:
            sp_sys, sp_usr = build_specialist_prompt(role, grounding, stage1)
            payload = await self._invoke_role_json(role, sp_sys, sp_usr, SPECIALIST_SCHEMA)
            ok, _, _, reason = validate_zero_hallucination_payload(grounding, payload, check_symbol_fields=True)
            if not ok or payload is None:
                return {"symbol": sym, "approved": False, "reason": f"{role}_failed_closed:{reason}"}
            spec_results[role] = payload

        adj_sys, adj_usr = build_adjudicator_prompt(grounding, stage1, spec_results)
        adjudicator = await self._invoke_role_json("stage2_adjudicator", adj_sys, adj_usr, ADJUDICATOR_SCHEMA)
        adj_ok, _, _, adj_reason = validate_zero_hallucination_payload(
            grounding, adjudicator, check_symbol_fields=True, check_scores=True
        )
        if not adj_ok or adjudicator is None:
            return {"symbol": sym, "approved": False, "reason": f"adjudicator_failed_closed:{adj_reason}"}
        if not adjudicator.get("proceed_to_debate"):
            return {"symbol": sym, "approved": False, "reason": "adjudicator_rejected"}

        bull_sys, bull_usr = build_debate_prompt("BULL", grounding, adjudicator)
        bear_sys, bear_usr = build_debate_prompt("BEAR", grounding, adjudicator)
        bull = await self._invoke_role_json("debate_bull", bull_sys, bull_usr, DEBATE_ADVOCATE_SCHEMA)
        bear = await self._invoke_role_json("debate_bear", bear_sys, bear_usr, DEBATE_ADVOCATE_SCHEMA)
        bull_ok, _, _, bull_r = validate_zero_hallucination_payload(grounding, bull, check_symbol_fields=True)
        bear_ok, _, _, bear_r = validate_zero_hallucination_payload(grounding, bear, check_symbol_fields=True)
        if not bull_ok or bull is None:
            return {"symbol": sym, "approved": False, "reason": f"debate_bull_failed_closed:{bull_r}"}
        if not bear_ok or bear is None:
            return {"symbol": sym, "approved": False, "reason": f"debate_bear_failed_closed:{bear_r}"}

        jdg_sys, jdg_usr = build_judge_prompt(grounding, adjudicator, bull, bear)
        judge = await self._invoke_role_json("debate_judge", jdg_sys, jdg_usr, JUDGE_SCHEMA)
        jdg_ok, h_cnt, s_drift, jdg_r = validate_zero_hallucination_payload(
            grounding, judge, check_symbol_fields=True, check_scores=True
        )
        if not jdg_ok or judge is None:
            return {"symbol": sym, "approved": False, "reason": f"debate_judge_failed_closed:{jdg_r}"}

        decision = str(judge.get("judge_decision") or "REJECT").upper()
        tier = str(judge.get("judge_tier") or "CAUTIOUS").upper()
        tier_mult = JUDGE_TIER_MULTIPLIERS.get(tier)
        if decision != "APPROVE" or tier_mult is None:
            return {"symbol": sym, "approved": False, "reason": "judge_rejected"}

        scorecard = build_macro_council_scorecard(
            asset_class=str(grounding["asset_class"]),
            archetype_id=str(grounding["archetype_id"]),
            direction=str(grounding["direction"]),
            judge_decision="EXECUTE",
            judge_tier=tier,
            judge_tier_mult=tier_mult,
            entry_price=float(grounding["entry_price"]),
            stop_loss=float(grounding["stop_loss"]),
            take_profit=float(grounding["take_profit"]),
            hard_veto=False,
            hallucination_count=h_cnt,
            score_drift=s_drift,
            ev_positive=bool(grounding["ev_positive"]),
            trailing_override=dict(grounding["trailing_override"]),
        )
        raw_ev = judge.get("key_evidence")
        evidence = [str(x).strip() for x in raw_ev if str(x).strip()] if isinstance(raw_ev, list) else []
        if len(evidence) < 2:
            evidence = [
                f"Archetype {grounding['archetype_id']} on {sym} ({grounding['asset_class']})",
                f"Macro regime {grounding['macro_regime']} TW={grounding['macro_tailwind_score']} RK={grounding['macro_risk_score']}",
            ]
        return {
            "symbol": sym,
            "approved": True,
            "direction": str(grounding["direction"]).lower(),
            "asset_class": str(grounding["asset_class"]),
            "archetype_id": str(grounding["archetype_id"]),
            "entry_price": float(grounding["entry_price"]),
            "stop_loss": float(grounding["stop_loss"]),
            "take_profit": float(grounding["take_profit"]),
            "confidence": float(grounding["p_cal"]),
            "judge_tier": tier,
            "judge_tier_mult": tier_mult,
            "scorecard": scorecard,
            "key_evidence": evidence,
            "rationale": str(judge.get("rationale") or f"Macro Council {tier} approval on {grounding['archetype_id']}"),
            "trailing_override": dict(grounding["trailing_override"]),
        }

    async def run_cycle(
        self,
        *,
        symbols: Sequence[str],
        decision_time_utc: datetime,
        open_council_positions: int = 0,
        spreads_by_symbol: Optional[Mapping[str, float]] = None,
        open_symbols: Optional[Sequence[str]] = None,
        max_per_sub_cluster: int = 1,
    ) -> dict[str, Any]:
        """Scan symbols causally, rank Top-K within CAP8 budget, and run sub-cluster-aware Council deliberation."""
        risk_cfg = self.settings.get("trading", {}).get("risk", {})
        raw_cap8 = risk_cfg.get("ai_council_max_concurrent")
        cap8 = int(8 if raw_cap8 is None else raw_cap8)
        available_slots = max(0, cap8 - max(0, int(open_council_positions)))
        top_k = min(_MAX_TOP_K_PER_CYCLE, available_slots)
        if top_k <= 0:
            return {"status": "cap_reached", "candidates_scanned": 0, "approved": [], "rejected": []}

        cluster_cap = max(1, int(max_per_sub_cluster))
        occupied_clusters: dict[str, int] = {}
        for osym in open_symbols or ():
            cl = GLOBAL_SUB_CLUSTER_MAP.get(canonical_symbol(str(osym)))
            if cl:
                occupied_clusters[cl] = occupied_clusters.get(cl, 0) + 1

        grounded: list[dict[str, Any]] = []
        spread_map = spreads_by_symbol or {}
        for sym in symbols:
            pkt = await build_grounding_packet(
                symbol=sym,
                decision_time_utc=decision_time_utc,
                analysis_data=self.analysis_data,
                macro_data=self.macro_data,
                settings=self.settings,
                spread_cost=spread_map.get(sym),
                memory_store=self.memory_store,
            )
            if pkt is not None:
                grounded.append(pkt)

        grounded.sort(
            key=lambda g: (
                int(g["macro_tailwind_score"]) - int(g["macro_risk_score"]),
                float(g["p_cal"]),
                -int(g["macro_risk_score"]),
            ),
            reverse=True,
        )
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        deliberated = 0
        for pkt in grounded:
            if deliberated >= top_k:
                break
            sym_cluster = GLOBAL_SUB_CLUSTER_MAP.get(canonical_symbol(str(pkt["symbol"])))
            if sym_cluster and occupied_clusters.get(sym_cluster, 0) >= cluster_cap:
                logger.info(
                    f"[MacroCouncil] Skipping {pkt['symbol']} before LLM deliberation: "
                    f"sub-cluster '{sym_cluster}' already occupied ({occupied_clusters[sym_cluster]}/{cluster_cap})."
                )
                continue
            deliberated += 1
            outcome = await self.evaluate_candidate(pkt, decision_time_utc=decision_time_utc)
            if outcome["approved"]:
                approved.append(outcome)
                if sym_cluster:
                    occupied_clusters[sym_cluster] = occupied_clusters.get(sym_cluster, 0) + 1
            else:
                rejected.append(outcome)

        return {
            "status": "completed",
            "candidates_scanned": len(grounded),
            "candidates_deliberated": deliberated,
            "approved": approved,
            "rejected": rejected,
            "source_strategy_id": MACRO_COUNCIL_SLOT,
            "scorecard_key": MACRO_COUNCIL_SCORECARD_KEY,
        }

    @staticmethod
    def build_analysis_payload(approved_item: Mapping[str, Any], *, generated_at: datetime) -> dict[str, Any]:
        """Build canonical AssetAnalysis kwargs & trailing override for ExecutionService dispatch."""
        trailing_json = json.dumps(approved_item["trailing_override"])
        confluence_json = json.dumps(
            {
                MACRO_COUNCIL_SCORECARD_KEY: approved_item["scorecard"],
                "key_evidence": approved_item["key_evidence"],
            }
        )
        return {
            "symbol": str(approved_item["symbol"]),
            "generated_at": generated_at,
            "decision": str(approved_item["direction"]).lower(),
            "confidence": float(approved_item["confidence"]),
            "entry_zone": json.dumps({"type": "market", "price": float(approved_item["entry_price"])}),
            "price_at_analysis": float(approved_item["entry_price"]),
            "stop_loss": float(approved_item["stop_loss"]),
            "take_profit": float(approved_item["take_profit"]),
            "invalidation": f"Fixed-horizon {approved_item['archetype_id']} SL/time-exit",
            "rationale": str(approved_item["rationale"]),
            "decision_source": MACRO_COUNCIL_SLOT,
            "source_strategy_id": MACRO_COUNCIL_SLOT,
            "risk_multiplier": float(approved_item["judge_tier_mult"]),
            "confluence_factors_json": confluence_json,
            "_trailing_override_json": trailing_json,
        }
