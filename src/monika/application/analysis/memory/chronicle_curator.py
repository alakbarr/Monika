"""
==============================================================================
File: analysis/memory/chronicle_curator.py
==============================================================================

Cognitive Memory Consolidation & Promotion Engine.
Task Role: macro_chronicle_curator

Responsibilities:
1. Evaluates matured tactical events (> 30 days old) in market_chronicle.
2. Compares against existing permanent structural regimes and milestones.
3. Uses LLM reasoning to determine:
   - MERGE: Enrich an existing permanent regime (no new row).
   - CREATE_NEW: Promote to an independent, novel permanent milestone (source_news_id = NULL).
   - RETIRE: Discard transitory micro-noise.
4. Ensures 0% amnesia gap across multi-year trading history while keeping the database
   compact, high-density, and cleanly bounded.
"""

from datetime import datetime, timedelta
from enum import Enum
import json
import logging
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence

from pydantic import BaseModel, Field

import monika.core.primitives.clock as clock
from monika.core.primitives.decision_primitives import (
    Choice,
    Noul,
    normalize_decisions_questions,
    parse_noul_bool,
    safe_finite_float,
)
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.runtime_ports import (
    get_llm_client_for_task as get_client_for_task,
    resolve_native_decision_client,
)

logger = logging.getLogger("TradingAgent.ChronicleCurator")

CURATOR_SYSTEM_PROMPT = """You are the Senior Quantitative Macro Historian & Regime Architect for Monika algorithmic trading system.
Your mission is to perform weekly cognitive macroeconomic memory consolidation, ensuring Monika retains permanent, high-density, institutional-grade memory across years without memory gaps (anti-amnesia) and without redundant clutter.

DECISION PROTOCOL:
You are provided with:
1. [PERMANENT GROUND TRUTH REGIMES & MILESTONES]: Existing permanent macro memory entries in the database.
2. [MATURED TACTICAL EVENTS (> 30 DAYS OLD)]: Tactical breaking news flashes that have concluded their active market cycle.

For each group/theme in the matured events, analyze causal macro drivers and output ONE of three actions:
1. MERGE (Dilebur): If the matured events represent ongoing development, escalation, or nuance of an EXISTING permanent regime (e.g., additional maritime drone strikes in Strait of Hormuz, continuation of Warsh higher-for-longer guidance, or tariff litigation), MERGE them into that target regime. Provide an enriched, comprehensive updated narrative. DO NOT create duplicate rows.
2. CREATE_NEW (Buat Point Baru): If the matured events represent a genuinely NOVEL macroeconomic paradigm shift, systemic crisis, or historic turning point with independent significance (e.g., unexpected sovereign debt default, major global peace treaty, emergency central bank reversal, or new banking collapse), CREATE A NEW permanent milestone.
3. RETIRE (Pensiunkan): If the event was transitory daily noise or routine economic chatter (e.g., weekly inventory fluctuation, fleeting spokesperson jawboning) that left no lasting macroeconomic structural imprint, mark it for retirement.

CRITICAL INVARIANTS:
- Narratives must be authoritative, dense, 2-3 sentences explaining the overarching theme, fundamental transmission mechanism, and asset price impact.
- Avoid low-quality squawk style. Write in professional financial English.
- Be selective: Aim for high signal-to-noise ratio.
"""


class ActionDecision(str, Enum):
    MERGE = "merge"
    CREATE_NEW = "create_new"
    RETIRE = "retire"


class CuratedMilestoneProposal(BaseModel):
    action: ActionDecision = Field(..., description="Action: merge into existing, create_new milestone, or retire")
    target_existing_chronicle_id: Optional[int] = Field(None, description="Existing chronicle ID if action is merge")
    event_date: str = Field(..., description="ISO-8601 UTC timestamp of the peak event")
    category: str = Field(..., description="policy_change | geopolitical | data_shock | regime_shift | institutional")
    headline: str = Field(..., description="Authoritative, concise, executive headline (<= 180 chars)")
    narrative: str = Field(..., description="Deep analytical macro narrative explaining causality (2-3 sentences)")
    currencies_affected: str = Field(..., description="Comma-separated assets/currencies (e.g. USD,XAUUSD,EUR)")
    severity: str = Field(default="high", description="high or critical")
    is_ongoing: bool = Field(
        default=False, description="True if condition is an active structural reality, False if resolved"
    )
    rationale: str = Field(..., description="Detailed macroeconomic rationale for the decision")


class WeeklyConsolidationOutput(BaseModel):
    proposals: List[CuratedMilestoneProposal]
    processed_tactical_ids: List[int]
    synthesis_summary: str


class ChronicleCurator:
    """Agentic Curator for weekly macro memory consolidation."""

    def __init__(self, settings: Optional[Dict[str, Any]] = None):
        self.settings = settings or {}
        try:
            self._client = get_client_for_task("macro_chronicle_curator", self.settings)
        except Exception as e:
            logger.warning(f"[ChronicleCurator] Failed to load macro_chronicle_curator client: {e}")
            self._client = None

    async def consolidate_matured_tactical_events(self, session: Any, force: bool = False) -> Dict[str, Any]:
        """
        Executes weekly cognitive consolidation on Monday mornings:
        1. Selects tactical entries older than 30 days (source_news_id IS NOT NULL).
        2. Compares against permanent structural regimes (source_news_id IS NULL).
        3. Uses LLM to decide MERGE vs CREATE_NEW vs RETIRE.
        4. Commits consolidated entries and cleans up processed tactical micro-events.
        """
        now = clock.now()

        # Guard: Run only on Monday morning (weekday == 0) unless forced
        if not force and now.weekday() != 0:
            return {"status": "skipped", "reason": "Weekly consolidation scheduled only for Monday morning."}

        cutoff_date = now - timedelta(days=30)
        mem_port = get_memory_store_port(session)
        inputs = (
            await mem_port.get_chronicle_curation_inputs(cutoff_date)
            if mem_port is not None
            else {"tactical": [], "permanent": []}
        )
        tactical_events = [SimpleNamespace(**r) for r in inputs.get("tactical", [])]

        if not tactical_events:
            logger.info("[ChronicleCurator] No matured tactical events (> 30 days) to consolidate.")
            return {"status": "noop", "matured_count": 0}

        permanent_regimes = [SimpleNamespace(**r) for r in inputs.get("permanent", [])]

        logger.info(
            f"[ChronicleCurator] Found {len(tactical_events)} matured tactical events and "
            f"{len(permanent_regimes)} permanent ground truth regimes. Initiating consolidation..."
        )

        # 2b. Optional 1-Pass Decision Pre-Triage
        pretriage_map = await self.pretriage_tactical_events_with_decision_model(permanent_regimes, tactical_events)
        decision: Optional[WeeklyConsolidationOutput] = self._build_decision_from_pretriage(
            pretriage_map, permanent_regimes, tactical_events
        )

        # 3. Call LLM for cognitive consolidation when pretriage leaves unresolved ambiguity or extra items
        if decision is None:
            decision = await self._run_llm_synthesis(permanent_regimes, tactical_events, pretriage_hints=pretriage_map)

        # 4. Fallback if LLM is unavailable or unparseable
        if not decision:
            logger.warning("[ChronicleCurator] LLM synthesis returned empty. Using deterministic fallback.")
            decision = self._deterministic_fallback_synthesis(permanent_regimes, tactical_events)

        # 5. Apply decisions atomically
        applied_stats = await self._apply_consolidation_decisions(session, decision, tactical_events)
        return {"status": "success", "stats": applied_stats}

    async def pretriage_tactical_events_with_decision_model(
        self,
        permanent_regimes: Sequence[Any],
        tactical_events: Sequence[Any],
        *,
        client: Any = None,
    ) -> Optional[dict[int, dict[str, Any]]]:
        """Classify matured tactical events across MERGE/CREATE_NEW/RETIRE/INDETERMINATE in 1 pass."""
        ms_cfg = self.settings.get("memory_supervisor") if isinstance(self.settings, dict) else None
        enabled = (
            bool(ms_cfg.get("chronicle_decision_pretriage_enabled", True))
            if isinstance(ms_cfg, dict) and ms_cfg.get("chronicle_decision_pretriage_enabled") is not None
            else True
        )
        if not enabled or not tactical_events:
            return None

        dec_client = resolve_native_decision_client(
            settings=self.settings,
            primary_client=client,
            gateway_role="macro_chronicle_curator",
            task_role="macro_chronicle_curator",
            fallback_decision_role="news_classification",
        )
        if dec_client is None:
            return None

        perm_lines = [
            f"- ID [{r.id}] ({getattr(r, 'category', 'macro')}): {str(getattr(r, 'headline', ''))[:140]}"
            for r in permanent_regimes[:12]
        ]
        batch = list(tactical_events[:8])
        questions: dict[str, Any] = {}
        tact_payload: list[dict[str, Any]] = []
        for idx, ev in enumerate(batch, start=1):
            ev_id = int(getattr(ev, "id", idx))
            tact_payload.append(
                {
                    "idx": idx,
                    "id": ev_id,
                    "category": getattr(ev, "category", ""),
                    "severity": getattr(ev, "severity", ""),
                    "headline": str(getattr(ev, "headline", ""))[:180],
                }
            )
            questions[f"ev{idx}_action"] = Choice(
                instructions=f"For tactical event idx={idx} (ID={ev_id}): choose consolidation action against permanent regimes:",
                criteria={
                    "merge": "Ongoing extension or nuance of an existing permanent regime",
                    "create_new": "Novel independent macroeconomic paradigm shift or structural milestone",
                    "retire": "Transitory daily chatter/noise leaving no structural imprint",
                },
            )
            questions[f"ev{idx}_is_structural"] = Noul(
                instructions=f"Does tactical event idx={idx} carry lasting structural macroeconomic significance?"
            )

        norm_q = normalize_decisions_questions(questions, allow_indeterminate=True)
        try:
            res = await dec_client.classify_json(
                prompt="",
                state={"permanent_regimes": perm_lines, "matured_tactical_events": tact_payload},
                decision_questions=norm_q,
                task_role="macro_chronicle_curator",
            )
            if not isinstance(res, dict) or not res:
                return None

            out: dict[int, dict[str, Any]] = {}
            confs = res.get("_confidences") or {}
            for idx, ev in enumerate(batch, start=1):
                ev_id = int(getattr(ev, "id", idx))
                act = str(res.get(f"ev{idx}_action") or "indeterminate").strip().lower()
                conf = safe_finite_float(confs.get(f"ev{idx}_action")) or 0.0
                is_struct = parse_noul_bool(res.get(f"ev{idx}_is_structural"), default=False)
                out[ev_id] = {"action": act, "confidence": conf, "is_structural": is_struct}
            return out
        except Exception as exc:
            logger.debug(f"[ChronicleCurator] Decision pretriage bypassed: {exc}")
            return None

    @staticmethod
    def _build_decision_from_pretriage(
        pretriage_map: Optional[dict[int, dict[str, Any]]],
        permanent_regimes: Sequence[Any],
        tactical_events: Sequence[Any],
    ) -> Optional[WeeklyConsolidationOutput]:
        """Short-circuit System-2 LLM when all tactical items are retired unambiguously in 1 pass."""
        if not pretriage_map or len(pretriage_map) < len(tactical_events):
            return None
        for ev in tactical_events:
            info = pretriage_map.get(int(ev.id))
            if not info or info["action"] != "retire" or info["confidence"] < 0.85 or info["is_structural"]:
                return None
        return WeeklyConsolidationOutput(
            proposals=[],
            processed_tactical_ids=[int(t.id) for t in tactical_events],
            synthesis_summary=f"Decision Pre-Triage retired {len(tactical_events)} transitory tactical noise items.",
        )

    async def _run_llm_synthesis(
        self,
        permanent_regimes: Sequence[Any],
        tactical_events: Sequence[Any],
        *,
        pretriage_hints: Optional[dict[int, dict[str, Any]]] = None,
    ) -> Optional[WeeklyConsolidationOutput]:
        """Calls macro_chronicle_curator task role with structured prompt."""
        if not self._client:
            return None

        perm_text_lines = []
        for r in permanent_regimes:
            status = "ACTIVE ONGOING" if r.is_ongoing else "RESOLVED HISTORICAL"
            perm_text_lines.append(
                f"- ID [{r.id}] [{r.category.upper()}] [{status}] (Date: {r.event_date.strftime('%Y-%m-%d')}): {r.headline}\n"
                f"  Narrative: {r.narrative or ''}"
            )
        permanent_context = "\n".join(perm_text_lines)

        tactical_lines = []
        for t in tactical_events[:60]:  # Limit batch to top 60 items per prompt
            tactical_lines.append(
                f"- ID [{t.id}] (Date: {t.event_date.strftime('%Y-%m-%d')}) [{t.category}] [{t.severity}]: {t.headline}\n"
                f"  Context: {(t.narrative or t.headline)[:200]}"
            )
        tactical_context = "\n".join(tactical_lines)
        hint_block = (
            f"\n[DECISION MODEL PRE-TRIAGE HINTS]:\n{json.dumps(pretriage_hints, sort_keys=True)}\n"
            if pretriage_hints
            else ""
        )

        user_prompt = f"""[PERMANENT GROUND TRUTH REGIMES & MILESTONES (Current Database)]:
{permanent_context}

[MATURED TACTICAL EVENTS TO CONSOLIDATE (> 30 DAYS OLD)]:
{tactical_context}
{hint_block}
TASK:
Analyze the matured tactical events against the permanent regimes.
Synthesize and produce a structured consolidation decision adhering to the Decision Directives:
- Which events should be MERGED into existing permanent regimes (enriching their narrative)?
- Which events represent NOVEL, independent milestones that should be CREATED as new permanent milestones?
- Which events are redundant daily noise that should simply be RETIRED?

Return your response in valid JSON matching the WeeklyConsolidationOutput schema.
"""

        try:
            from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

            sys_prompt = PromptCompiler.compile_role_system_prompt(
                CURATOR_SYSTEM_PROMPT,
                task_role="macro_chronicle_curator",
                client=self._client,
                settings=self.settings,
                domain_profile="trading",
                force_anchor_for_capable=True,
            )
            resp = await self._client.generate(
                prompt=user_prompt,
                system=sys_prompt,
                response_format={"type": "json_object"},
                task_role="macro_chronicle_curator",
            )
            raw_text = getattr(resp, "text", "") or str(resp)

            # Parse JSON
            # Extract JSON block if surrounded by markdown code fences
            cleaned_text = raw_text.strip()
            if cleaned_text.startswith("```"):
                lines = cleaned_text.splitlines()[1:]
                if lines and lines[-1].startswith("```"):
                    lines = lines[:-1]
                cleaned_text = "\n".join(lines).strip()

            parsed = json.loads(cleaned_text)
            return WeeklyConsolidationOutput.model_validate(parsed)
        except Exception as e:
            logger.warning(f"[ChronicleCurator] LLM synthesis generation/parsing failed: {e}")
            return None

    def _deterministic_fallback_synthesis(
        self, permanent_regimes: Sequence[Any], tactical_events: Sequence[Any]
    ) -> WeeklyConsolidationOutput:
        """Deterministic safety net ensuring zero crash in offline mode."""
        from collections import defaultdict

        monthly_groups = defaultdict(list)
        for t in tactical_events:
            ym = t.event_date.strftime("%Y-%m")
            monthly_groups[ym].append(t)

        proposals: List[CuratedMilestoneProposal] = []
        processed_ids = [t.id for t in tactical_events]

        for ym, items in monthly_groups.items():
            critical_items = [it for it in items if it.severity == "critical"]
            top_item = critical_items[0] if critical_items else items[0]

            # Check if this top_item category matches an active permanent regime
            matching_regime = None
            for r in permanent_regimes:
                if r.is_ongoing and r.category == top_item.category:
                    matching_regime = r
                    break

            if matching_regime:
                # Merge into existing regime
                enriched_narrative = (
                    f"{matching_regime.narrative or ''} | Synthesis update ({ym}): "
                    f"Reflected ongoing developments including {top_item.headline[:100]}."
                )[:600]
                proposals.append(
                    CuratedMilestoneProposal(
                        action=ActionDecision.MERGE,
                        target_existing_chronicle_id=matching_regime.id,
                        event_date=top_item.event_date.isoformat(),
                        category=matching_regime.category,
                        headline=matching_regime.headline,
                        narrative=enriched_narrative,
                        currencies_affected=matching_regime.currencies_affected or "MACRO",
                        severity=matching_regime.severity,
                        is_ongoing=True,
                        rationale=f"Deterministic fallback: Merged into existing active {matching_regime.category} regime.",
                    )
                )
            else:
                # Create as new monthly consolidated milestone
                headlines_sample = " | ".join(dict.fromkeys(it.headline[:70] for it in items[:3]))
                proposals.append(
                    CuratedMilestoneProposal(
                        action=ActionDecision.CREATE_NEW,
                        target_existing_chronicle_id=None,
                        event_date=top_item.event_date.isoformat(),
                        category=top_item.category,
                        headline=f"Macro Synthesis ({ym}): {top_item.headline[:120]}",
                        narrative=f"Historical milestone for {ym}. Core catalysts: {headlines_sample}.",
                        currencies_affected=top_item.currencies_affected or "MACRO",
                        severity=top_item.severity,
                        is_ongoing=False,
                        rationale="Deterministic fallback: Promoted representative monthly milestone.",
                    )
                )

        return WeeklyConsolidationOutput(
            proposals=proposals,
            processed_tactical_ids=processed_ids,
            synthesis_summary=f"Deterministic fallback processed {len(tactical_events)} items into {len(proposals)} proposals.",
        )

    async def _apply_consolidation_decisions(
        self,
        session: Any,
        decision: WeeklyConsolidationOutput,
        tactical_events: Sequence[Any],
    ) -> Dict[str, int]:
        """Applies the consolidation decisions to the database transactionally."""
        now = clock.now()
        merges: List[Dict[str, Any]] = []
        creates: List[Dict[str, Any]] = []

        for prop in decision.proposals:
            if prop.action == ActionDecision.MERGE and prop.target_existing_chronicle_id:
                merges.append(
                    {
                        "id": prop.target_existing_chronicle_id,
                        "headline": prop.headline,
                        "narrative": prop.narrative,
                        "is_ongoing": prop.is_ongoing,
                    }
                )
            elif prop.action == ActionDecision.CREATE_NEW:
                try:
                    dt_str = prop.event_date
                    if dt_str.endswith("Z"):
                        dt_str = dt_str[:-1] + "+00:00"
                    ev_date = datetime.fromisoformat(dt_str)
                except Exception:
                    ev_date = now - timedelta(days=31)

                creates.append(
                    {
                        "event_date": ev_date,
                        "category": prop.category,
                        "headline": prop.headline[:300],
                        "narrative": prop.narrative,
                        "currencies_affected": prop.currencies_affected or "MACRO",
                        "severity": prop.severity,
                        "source_news_id": None,
                        "is_ongoing": prop.is_ongoing,
                        "resolved_at": None if prop.is_ongoing else ev_date,
                        "created_at": now,
                    }
                )

        ids_to_retire = list(set(decision.processed_tactical_ids or [t.id for t in tactical_events]))
        mem_port = get_memory_store_port(session)
        stats = (
            await mem_port.apply_chronicle_curation(
                merges=merges,
                creates=creates,
                retire_ids=ids_to_retire,
                now=now,
            )
            if mem_port is not None
            else {"merged": 0, "created": 0, "retired": 0}
        )
        logger.info(
            f"[ChronicleCurator] Consolidation complete: {stats['merged']} merged, "
            f"{stats['created']} new milestones promoted, {stats['retired']} tactical items retired."
        )
        return stats
