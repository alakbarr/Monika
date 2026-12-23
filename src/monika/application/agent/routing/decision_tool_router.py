# ==============================================================================
# Package: monika.application.agent.routing
# File: decision_tool_router.py
# ==============================================================================

"""Two-Stage Calibrated Decision-Model Router for Monika.

Stage 1 scores high-level ``CapabilityPackRegistry`` packs + execution mode via
the Decision Model (`gemini-decision-1` -> `jev-latest` -> `luna-decision` ->
deterministic hybrid fallback) from a bounded 4,000-character context envelope.
When candidate count exceeds the turn budget (`> target_cap`), Stage 2 re-ranks
compact tool cards; when candidate count fits within budget (`<= target_cap`),
Stage 2 is fast-skipped cleanly (`<= 904` tok/turn routing overhead).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union
import uuid

from monika.application.agent.routing.capability_packs import CapabilityPackRegistry
from monika.core.primitives._decision_parsing import (
    remap_sanitized_decision_answers,
    sanitize_decision_question_map,
)
from monika.core.primitives.decision_primitives import Choice, Noul

if TYPE_CHECKING:
    from monika.application.agent.chat_tool_router import ChatToolRouter

_LEGACY_CAP_TO_PACKS: Dict[str, Tuple[str, ...]] = {
    "cap_fundamental_brief": ("macro_and_calendar",),
    "cap_news_intel": ("news_intel",),
    "cap_calendar_macro_data": ("macro_and_calendar",),
    "cap_technical_opportunity": ("technical_opportunity",),
    "cap_portfolio_trades": ("trading_portfolio",),
    "cap_diagnostics_memory": ("loss_diagnostics",),
    "cap_risk_sizing_action": ("risk_and_execution",),
    "cap_sentiment_volatility": ("news_intel",),
    "cap_system_ops": ("system_self_awareness", "devops_infra"),
    "cap_raw_sql_admin": ("raw_database_sql",),
    "cap_quant_stats": ("strategy_lab",),
    "cap_autonomous_missions": ("autonomous_missions",),
    "cap_strategy_lab": ("strategy_lab",),
    "cap_mt5_toolkit": ("mt5_toolkit",),
    "cap_executive_orchestration": ("executive_orchestration",),
}

_INTENT_TO_DOMAIN: Dict[str, str] = {
    "coding_workspace": "coding",
    "quant_code_lab": "coding",
    "raw_database_sql": "coding",
    "system_ops": "devops",
    "web_research": "research",
    "cua_desktop": "cua",
    "ui_config_control": "general",
    "model_catalog_management": "general",
    "skill_lifecycle": "general",
    "general_chat": "general",
    "macro_outlook": "trading",
    "news_verification": "trading",
    "opportunity_analysis": "trading",
    "portfolio_pnl": "trading",
    "loss_diagnostics": "trading",
    "trade_action": "trading",
    "autonomous_mission": "trading",
    "strategy_lab": "trading",
    "mt5_toolkit": "trading",
    "chart_visual_review": "trading",
    "executive_orchestration": "general",
}

_STAGE1_INTENT_CRITERIA: Dict[str, str] = {
    "macro_outlook": "Macro conditions, economic calendar (NFP, CPI, FOMC), FedWatch, yields, DXY, COT, or pre-news shield",
    "news_verification": "Breaking news verification, geopolitical events, news digest, VIX/sentiment, or market intelligence",
    "opportunity_analysis": "Technical analysis, setups, SMC/FVG/order blocks, price forecasts, market scans, or multi-pair comparison",
    "portfolio_pnl": "Account balance, equity, open positions, pending orders, live quotes, PnL, or trade history",
    "loss_diagnostics": "Post-mortem of losing trades, rejected setups, MT5 execution quality, behavioral audit, or negative constraints",
    "trade_action": "Position sizing, risk limits, proposing trade/pending order actions, trailing stops, or price/behavioral alerts",
    "system_ops": "Bot/server health, doctor diagnostics, token costs, logs, telemetry, playbooks, or self-awareness questions",
    "raw_database_sql": "Explicit operator request to run raw SQL or inspect database table schemas",
    "coding_workspace": "Repository coding, file inspection/edits, pytest, linting, DevOps troubleshooting, or plan execution",
    "cua_desktop": "Desktop GUI interaction, computer use automation, browser navigation, or terminal screenshots",
    "autonomous_mission": "Starting, monitoring, pausing, resuming, cancelling, or steering long-horizon autonomous missions",
    "strategy_lab": "Backtests, custom strategies, walk-forward analysis/optimization, sealed holdout audits, or Monte Carlo",
    "mt5_toolkit": "MT5 deal/order history, EA compile, watchlist scans, execution audit, prop-firm readiness, or broker expenses",
    "chart_visual_review": "Analyzing user-uploaded charts/drawings or capturing MT5 chart screenshots and overlays",
    "skill_lifecycle": "Listing, inspecting, synthesizing, or wiring AI domain skills (e.g. Elliott Wave) to specialist agents",
    "ui_config_control": "Switching UI theme, updating config/risk rules, changing LLM model assignments, or managing profiles",
    "model_catalog_management": "Adding, removing, discovering, web-grounding, or switching AI models and LLM providers/routers/harnesses",
    "web_research": "Internet web search, academic papers, reading URLs, and synthesizing multi-source research reports",
    "quant_code_lab": "Writing Python custom indicators, running iterative quantitative simulations, and exporting market datasets",
    "executive_orchestration": "Supervising agent teams/groups, dispatching directives, briefings, coaching feedback, swarms, or autonomous org status",
    "general_chat": "Pure greeting, thanks, or general conceptual chat needing no operational tools",
}


def build_stage1_pack_questions() -> dict[str, Union[Choice, Noul]]:
    """Build Stage-1 Decision Model probe covering execution mode and all CapabilityPackRegistry packs."""
    questions: dict[str, Union[Choice, Noul]] = {
        "intent": Choice(
            instructions="Classify the user's primary operational intent in this message.",
            criteria=dict(_STAGE1_INTENT_CRITERIA),
        ),
        "model_tier": Choice(
            instructions="What reasoning depth does this request require?",
            criteria={
                "none": "Trivial greeting or simple acknowledgment needing zero operational tools",
                "light": "Direct 1-tool factual lookup, simple UI/theme toggle, or single status check",
                "medium": "Multi-tool synthesis, trade review, config/skill lookup, or single-symbol analysis",
                "heavy": "Deep multi-factor research, coding/simulation iteration, losing-trade post-mortem, or autonomous mission",
            },
        ),
        "execution_mode": Choice(
            instructions="Which execution workflow best fits this request?",
            criteria={
                "direct_lookup": "Read-only factual query answered in one tool step",
                "single_step_action": "Direct configuration, UI update, alert, skill edit, or HITL proposal",
                "multi_step_analysis": "Multi-tool analytical synthesis, debugging, chart review, or coding task",
                "autonomous_mission": "Explicitly iterative background mission or optimization loop",
                "deep_research": "Comprehensive multi-source market/academic/fundamental investigation",
            },
        ),
        "is_urgent": Noul(
            instructions="Does this request involve urgency or time-sensitive market action?",
            criteria={
                "true": "Requests immediate trade action, emergency kill/close, live breaking event, or urgent alert.",
                "false": "Routine research, coding, status query, or non-urgent analysis.",
            },
        ),
        "requires_confirmation": Noul(
            instructions="Does this involve trade orders, rule changes, or mutating ops requiring user confirmation?",
            criteria={
                "true": "Modifies live/paper orders, risk limits, config, DB state, or sends external actions.",
                "false": "Read-only inspection, analysis, calculation, or explanation.",
            },
        ),
    }
    for pack in CapabilityPackRegistry.all_packs():
        questions[f"pack_{pack.pack_id}"] = Noul(
            instructions=f"Needs '{pack.pack_id}' capability pack: {pack.description}",
            criteria={
                "true": f"User task directly requires tools from '{pack.pack_id}' ({pack.description[:80]}).",
                "false": f"User task can be answered without '{pack.pack_id}' tools.",
            },
        )
    return questions


def build_stage2_tool_rerank_questions(
    query: str,
    candidates: Sequence[Dict[str, Any]],
) -> dict[str, Noul]:
    """Build compact per-tool Noul scoring cards with SQL-suppression criteria for Stage-2 re-ranking."""
    clean_q = str(query or "").strip()[:400]
    questions: dict[str, Noul] = {}
    for idx, schema in enumerate(candidates):
        if not isinstance(schema, dict):
            continue
        name = str(schema.get("name") or schema.get("function", {}).get("name") or "").strip()
        if not name:
            continue
        raw_desc = str(schema.get("description") or schema.get("function", {}).get("description") or "").strip()
        short_desc = raw_desc.replace("\n", " ")[:120]
        questions[f"tool_{idx}__{name}"] = Noul(
            instructions=f"Should '{name}' ({short_desc}) be kept for `user_message`: {clean_q}",
            criteria={
                "true": (
                    f"'{name}' is a dedicated domain tool directly answering `user_message`, OR raw SQL ONLY "
                    "when user explicitly asks for raw SQL/DB schema or no dedicated domain tool exists in `available_tools`."
                ),
                "false": (
                    f"'{name}' is unrelated to `user_message`, OR '{name}' is generic `execute_readonly_sql` when "
                    "a dedicated domain tool in `available_tools` already answers `user_message`."
                ),
            },
        )
    return questions


def build_routing_context_envelope(
    user_message: str,
    *,
    recent_history: Optional[Sequence[Mapping[str, Any]]] = None,
    domain_hint: Optional[str] = None,
    interface: Optional[str] = None,
    active_symbol: Optional[str] = None,
    has_image: bool = False,
    prior_tools: Optional[Sequence[str]] = None,
    max_chars: int = 4000,
) -> str:
    """Assemble a bounded (<= 4,000 chars) multi-turn + UI/attachment context envelope."""
    cap = max(600, min(int(max_chars or 4000), 4000))
    parts: List[str] = []

    ui_meta: List[str] = []
    if interface:
        ui_meta.append(f"interface={interface}")
    if domain_hint:
        ui_meta.append(f"domain_hint={domain_hint}")
    if active_symbol:
        ui_meta.append(f"active_symbol={active_symbol}")
    if has_image:
        ui_meta.append("has_image_attachment=true")
    if prior_tools:
        ui_meta.append("prior_tools=" + ",".join(str(t) for t in list(prior_tools)[:5]))
    if ui_meta:
        parts.append("[UI/STATE] " + " | ".join(ui_meta))

    if recent_history:
        turn_lines: List[str] = []
        for item in list(recent_history)[-3:]:
            role = str(item.get("role") or "user").strip()
            raw_content = item.get("content")
            snippet = str(raw_content or "").replace("\n", " ").strip()[:240]
            if snippet:
                turn_lines.append(f"{role}: {snippet}")
        if turn_lines:
            parts.append("[RECENT_TURNS]\n" + "\n".join(turn_lines))

    used = sum(len(p) + 2 for p in parts)
    msg_budget = max(250, cap - used - 16)
    msg_text = str(user_message or "").strip()[:msg_budget]
    parts.append(f"[USER_MESSAGE]\n{msg_text}")
    return "\n\n".join(parts)[:cap]


def extract_pack_probabilities(intent_signals: Mapping[str, Any]) -> Dict[str, float]:
    """Normalize both new ``pack_*`` and legacy ``cap_*`` probability flags into pack weights."""
    raw_probs = intent_signals.get("_probabilities")
    probs_map: Mapping[str, Any] = raw_probs if isinstance(raw_probs, Mapping) else {}
    raw_noul = intent_signals.get("_noul_probs")
    noul_map: Mapping[str, Any] = raw_noul if isinstance(raw_noul, Mapping) else {}
    pack_scores: Dict[str, float] = {}

    def _bump(pack_id: str, prob: float) -> None:
        if pack_id and prob > pack_scores.get(pack_id, 0.0):
            pack_scores[pack_id] = prob

    for pack in CapabilityPackRegistry.all_packs():
        key = f"pack_{pack.pack_id}"
        prob = _read_noul_probability(intent_signals.get(key), probs_map.get(key), noul_map.get(key))
        threshold = 0.75 if pack.admin_only else 0.55
        if prob >= threshold:
            _bump(pack.pack_id, prob)

    for cap_key, target_packs in _LEGACY_CAP_TO_PACKS.items():
        prob = _read_noul_probability(intent_signals.get(cap_key), probs_map.get(cap_key), noul_map.get(cap_key))
        threshold = 0.75 if cap_key == "cap_raw_sql_admin" else 0.55
        if prob >= threshold:
            for pack_id in target_packs:
                _bump(pack_id, prob)

    return pack_scores


def _read_noul_probability(direct_val: Any, prob_entry: Any, noul_prob: Any = None) -> float:
    p_true = 0.0
    if isinstance(prob_entry, Mapping):
        raw = prob_entry.get("true")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(float(raw)):
            p_true = float(raw)
    if (
        p_true == 0.0
        and isinstance(noul_prob, (int, float))
        and not isinstance(noul_prob, bool)
        and math.isfinite(float(noul_prob))
    ):
        p_true = float(noul_prob)
    if p_true == 0.0 and isinstance(direct_val, Mapping):
        raw_d = direct_val.get("true")
        if isinstance(raw_d, (int, float)) and not isinstance(raw_d, bool) and math.isfinite(float(raw_d)):
            p_true = float(raw_d)
    if p_true == 0.0 and (direct_val is True or str(direct_val).upper() in ("YES", "TRUE")):
        p_true = 0.75
    return p_true


def infer_effective_domain(
    *,
    intent: str,
    pack_scores: Mapping[str, float],
    explicit_domain: Optional[str] = None,
) -> str:
    """Resolve effective routing domain without force-overriding non-trading intents."""
    clean_exp = (explicit_domain or "").strip().lower()
    if clean_exp and clean_exp != "trading":
        return clean_exp
    if intent in _INTENT_TO_DOMAIN:
        inferred = _INTENT_TO_DOMAIN[intent]
        if inferred != "trading" or not pack_scores:
            return inferred
    if pack_scores:
        top_pack_id = max(pack_scores.items(), key=lambda kv: kv[1])[0]
        top_pack = CapabilityPackRegistry.get_pack(top_pack_id)
        if top_pack is not None:
            return top_pack.domain
    return clean_exp or "trading"


async def invoke_stage2_rerank(
    query: str,
    candidates: Sequence[Dict[str, Any]],
    *,
    decision_clients: Sequence[Any],
    target_cap: int,
    fallback_scorer: Optional[Callable[[str, Sequence[Dict[str, Any]], int], Sequence[Dict[str, Any]]]] = None,
) -> List[Dict[str, Any]]:
    """Re-rank candidate tools when ``len(candidates) > target_cap`` with Decision failover."""
    cand_list = [dict(c) for c in candidates if isinstance(c, dict)]
    if len(cand_list) <= target_cap:
        return cand_list

    questions = build_stage2_tool_rerank_questions(query, cand_list)
    if questions:
        wire_questions, wire_to_orig = sanitize_decision_question_map(questions)
        avail_summary = [
            {
                "name": str(c.get("name") or c.get("function", {}).get("name") or "").strip(),
                "desc": str(c.get("description") or c.get("function", {}).get("description") or "")
                .replace("\n", " ")
                .strip()[:100],
            }
            for c in cand_list
            if isinstance(c, dict)
        ]
        req_nonce = uuid.uuid4().hex[:12]
        for client in decision_clients:
            classify_fn = getattr(client, "classify_json", None)
            if not callable(classify_fn):
                continue
            try:
                async with asyncio.timeout(3.5):
                    raw = classify_fn(
                        prompt="",
                        state={
                            "user_message": str(query or "")[:1200],
                            "available_tools": avail_summary,
                            "request_nonce": req_nonce,
                        },
                        decision_questions=wire_questions,
                        timeout=3.0,
                    )
                    res = await raw if inspect.isawaitable(raw) else raw
                if isinstance(res, dict) and res:
                    remapped = remap_sanitized_decision_answers(res, wire_to_orig)
                    return _apply_stage2_scores(cand_list, remapped, target_cap=target_cap)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logging.getLogger(__name__).debug("Stage-2 decision classifier failed, trying next candidate: %s", exc)
                continue

    if fallback_scorer is not None:
        return list(fallback_scorer(query, cand_list, target_cap))[:target_cap]
    return cand_list[:target_cap]


def _apply_stage2_scores(
    candidates: List[Dict[str, Any]],
    decision_res: Mapping[str, Any],
    *,
    target_cap: int,
) -> List[Dict[str, Any]]:
    raw_probs = decision_res.get("_probabilities")
    probs_map: Mapping[str, Any] = raw_probs if isinstance(raw_probs, Mapping) else {}
    raw_noul = decision_res.get("_noul_probs")
    noul_map: Mapping[str, Any] = raw_noul if isinstance(raw_noul, Mapping) else {}
    scored: List[Tuple[float, int, Dict[str, Any]]] = []
    for idx, item in enumerate(candidates):
        name = str(item.get("name") or item.get("function", {}).get("name") or "").strip()
        key = f"tool_{idx}__{name}"
        score = _read_noul_probability(decision_res.get(key), probs_map.get(key), noul_map.get(key))
        # Preserve original Stage-1 rank priority smoothly on equal/absent scores.
        scored.append((score, -idx, item))
    scored.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    return [entry[2] for entry in scored[:target_cap]]


def rank_candidates_hybrid_fallback(
    router: ChatToolRouter,
    query: str,
    candidates: Sequence[Dict[str, Any]],
    target_cap: int,
) -> List[Dict[str, Any]]:
    """Deterministic TF-IDF re-ranking fallback when Decision clients are unavailable."""
    cand_list = [dict(c) for c in candidates if isinstance(c, dict)]
    if len(cand_list) <= target_cap:
        return cand_list
    sem_order = router._semantic_vector_search(query, top_k=max(target_cap * 2, 16), min_score=0.05)
    sem_rank = {name: i for i, name in enumerate(sem_order)}
    scored = sorted(
        enumerate(cand_list),
        key=lambda pair: (0 if pair[1].get("name") in sem_rank else 1, sem_rank.get(pair[1].get("name", ""), pair[0])),
    )
    return [pair[1] for pair in scored[:target_cap]]


async def invoke_chat_decision_intent_classifier(
    host: Any,
    clean_key: str,
    *,
    domain_hint: Optional[str] = None,
    history: Optional[Sequence[Mapping[str, Any]]] = None,
    has_image: bool = False,
    replied_text: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Run Stage-1 Decision Model classification with bounded 4k context envelope & failover."""
    primary = getattr(host, "_client_intent", None)
    if primary is not None:
        clients: List[Any] = [primary, *(c for c in (getattr(host, "_client_intent_fallbacks", None) or ()) if c)]
    else:
        lite = getattr(host, "_client_lite", None)
        clients = [lite] if lite is not None else []

    prior_tools: Optional[List[str]] = None
    eff_hist: List[Mapping[str, Any]] = list(history)[-3:] if history else []
    last_ctx_map = getattr(host, "_last_turn_context", None)
    if isinstance(last_ctx_map, dict):
        ctx_key = str(getattr(host, "_active_turn_session_key", None) or getattr(host, "user_id", "") or "")
        last_ctx = last_ctx_map.get(ctx_key)
        if isinstance(last_ctx, dict):
            if last_ctx.get("prior_tools"):
                prior_tools = list(last_ctx["prior_tools"])
            if not eff_hist and isinstance(last_ctx.get("recent_history"), list):
                eff_hist = list(last_ctx["recent_history"])[-3:]
    if replied_text:
        eff_hist.append({"role": "user", "content": f"[replied_message] {str(replied_text)[:300]}"})

    envelope = build_routing_context_envelope(
        clean_key,
        recent_history=eff_hist[-3:] if eff_hist else None,
        domain_hint=domain_hint,
        interface=getattr(host, "interface", None),
        has_image=has_image,
        prior_tools=prior_tools,
        max_chars=4000,
    )
    questions = build_stage1_pack_questions()
    req_nonce = uuid.uuid4().hex[:12]
    for decision_client in clients:
        classify_fn = getattr(decision_client, "classify_json", None)
        if not callable(classify_fn):
            continue
        try:
            async with asyncio.timeout(4.5):
                raw_res = classify_fn(
                    prompt="",
                    state={"user_message": clean_key[:3200], "context_envelope": envelope, "request_nonce": req_nonce},
                    decision_questions=questions,
                    timeout=4.0,
                )
                decision_res = await raw_res if inspect.isawaitable(raw_res) else raw_res
            if isinstance(decision_res, dict) and decision_res:
                host._last_intent_decision = (clean_key, decision_res)
                return decision_res
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.getLogger(__name__).debug("Stage-1 decision intent classifier failed, trying fallback: %s", exc)
            continue
    return None


__all__ = [
    "build_routing_context_envelope",
    "build_stage1_pack_questions",
    "build_stage2_tool_rerank_questions",
    "extract_pack_probabilities",
    "infer_effective_domain",
    "invoke_chat_decision_intent_classifier",
    "invoke_stage2_rerank",
    "rank_candidates_hybrid_fallback",
]
