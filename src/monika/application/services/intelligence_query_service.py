# ==============================================================================
# File: application/services/intelligence_query_service.py
# ==============================================================================

"""Application facade for Market Intelligence, Calendar, COT, News, Skills & Tearsheet."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Callable, Dict, List, Optional

from monika.application.bootstrap import resolve_port
from monika.core.primitives.fedwatch_calendar import (
    deduplicate_and_sort_fedwatch_rows,
    deduplicate_cb_expectation_rows,
)
from monika.core.serialization import (
    coerce_optional_str,
    finite_float_or_none,
    safe_json_loads,
    sanitize_nonfinite_nested,
)
from monika.core.streaming.live_event_hub import broadcast_live_event
from monika.domain.ports.service_dashboard_store_port import ServiceDashboardIntelStorePort
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort

logger = logging.getLogger("TradingAgent.Application.IntelligenceQueryService")


def _intel_store() -> ServiceDashboardIntelStorePort:
    return resolve_port("service_dashboard_intel_store", ServiceDashboardIntelStorePort)


def _op_store() -> ServiceOperatorStorePort:
    return resolve_port("service_operator_store", ServiceOperatorStorePort)


class IntelligenceQueryService:
    """Encapsulates queries for /calendar, /news, /market, /skills, /tearsheet via typed ports."""

    @staticmethod
    async def get_calendar_events(
        *,
        currency: Optional[str] = None,
        impact: Optional[str] = None,
        days_ahead: int = 7,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        now = datetime.now(timezone.utc)
        rows = await _intel_store().list_calendar_events(
            start_time=now - timedelta(hours=12),
            end_time=now + timedelta(days=days_ahead),
            currency=currency,
            impact=impact,
            limit=limit,
            tx_opener=session_factory,
        )
        return [dict(r) for r in rows]

    @staticmethod
    async def get_upcoming_events(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        now = datetime.now(timezone.utc)
        rows = await _intel_store().list_calendar_events(
            start_time=now,
            end_time=now + timedelta(hours=24),
            impact="high",
            limit=20,
            tx_opener=session_factory,
        )
        return [dict(r) for r in rows]

    @staticmethod
    async def get_cot_reports(
        *,
        market_code: Optional[str] = None,
        limit: int = 20,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        rows = await _intel_store().list_cot_reports(
            market_code=market_code,
            limit=limit,
            tx_opener=session_factory,
        )
        return [dict(r) for r in rows]

    @staticmethod
    async def get_classified_news(
        *,
        symbol: Optional[str] = None,
        sentiment: Optional[str] = None,
        impact: Optional[str] = None,
        hours: int = 24,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        since = datetime.now(timezone.utc) - timedelta(hours=hours)
        rows = await _intel_store().list_classified_news(
            since=since,
            symbol=symbol,
            sentiment=sentiment,
            impact=impact,
            limit=limit,
            tx_opener=session_factory,
        )
        return [dict(r) for r in rows]

    @staticmethod
    async def get_aggregated_sentiment(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        items = await _intel_store().list_recent_sentiment_news(since=since, tx_opener=session_factory)
        summary: Dict[str, Dict[str, int]] = {}
        for raw_tags, raw_sent in items:
            tags = [t.strip().upper() for t in (raw_tags or "").split(",") if t.strip()]
            sent = (raw_sent or "").lower()
            for tag in tags:
                if tag not in summary:
                    summary[tag] = {"bullish": 0, "bearish": 0, "neutral": 0, "total": 0}
                summary[tag]["total"] += 1
                if "bull" in sent or "positive" in sent:
                    summary[tag]["bullish"] += 1
                elif "bear" in sent or "negative" in sent:
                    summary[tag]["bearish"] += 1
                else:
                    summary[tag]["neutral"] += 1

        return {
            "period_hours": 24,
            "total_articles": len(items),
            "currencies": summary,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_latest_tearsheet(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

        trade_objs = await _intel_store().list_tearsheet_trade_models(limit=200, tx_opener=session_factory)
        result = QuantTearsheetGenerator.generate_from_trades(list(trade_objs), initial_equity=10000.0)
        return {
            "initial_equity": result.initial_equity,
            "final_equity": result.final_equity,
            "total_net_pnl": result.total_net_pnl,
            "total_return_pct": result.total_return_pct,
            "annualized_return_pct": result.annualized_return_pct,
            "annualized_sharpe": result.annualized_sharpe,
            "annualized_sortino": result.annualized_sortino,
            "calmar_ratio": result.calmar_ratio,
            "gain_to_pain_ratio": result.gain_to_pain_ratio,
            "max_drawdown_pct": result.max_drawdown_pct,
            "current_drawdown_pct": result.current_drawdown_pct,
            "total_trades": result.total_trades,
            "winning_trades": result.winning_trades,
            "losing_trades": result.losing_trades,
            "win_rate_pct": result.win_rate_pct,
            "profit_factor": result.profit_factor,
            "payoff_ratio": result.payoff_ratio,
            "expectancy_r": result.expectancy_r,
            "expectancy_usd": result.expectancy_usd,
            "generated_at": result.generated_at,
        }

    @staticmethod
    async def get_market_fedwatch(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        raw_fw_rows, raw_cb_rows = await _intel_store().fetch_fedwatch_and_cb_rows(tx_opener=session_factory)
        fedwatch_rows = deduplicate_and_sort_fedwatch_rows(raw_fw_rows)
        cb_rows = deduplicate_cb_expectation_rows(raw_cb_rows)
        fed_cb_rate = 4.0
        for cb in cb_rows:
            if str(cb.get("bank") or "").upper() == "FED":
                cb_rate = finite_float_or_none(cb.get("current_rate"))
                if cb_rate is not None and cb_rate > 0.0:
                    fed_cb_rate = cb_rate
                    break

        fedwatch_data = []
        for p in fedwatch_rows:
            probs = safe_json_loads(p.get("probabilities_json"), {}, expected_type=dict)
            ref_rate = finite_float_or_none(probs.get("current_rate_ref"))
            if ref_rate is None or ref_rate <= 0.0:
                probs["current_rate_ref"] = fed_cb_rate
            elif ref_rate < 1.0:
                probs["current_rate_ref"] = round(ref_rate * 100.0, 2)
            else:
                probs["current_rate_ref"] = ref_rate
            fedwatch_data.append(
                {
                    "id": p.get("id"),
                    "meeting_date": p.get("meeting_date"),
                    "probabilities": sanitize_nonfinite_nested(probs),
                    "fetched_at": p.get("fetched_at"),
                }
            )

        cb_data = [dict(cb) for cb in cb_rows]
        return {
            "fedwatch": fedwatch_data,
            "central_banks": cb_data,
            "total_fedwatch": len(fedwatch_data),
            "total_central_banks": len(cb_data),
        }

    @staticmethod
    async def get_market_yields(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        yield_rows, bond_rows = await _intel_store().fetch_yields_and_bonds_rows(tx_opener=session_factory)
        latest_tenors: Dict[str, Dict[str, Any]] = {}
        for y in yield_rows:
            tenor = str(y.get("tenor") or "")
            if tenor and tenor not in latest_tenors:
                latest_tenors[tenor] = dict(y)

        tenor_order = {
            "1M": 1,
            "2M": 2,
            "3M": 3,
            "4M": 4,
            "6M": 6,
            "1Y": 12,
            "2Y": 24,
            "3Y": 36,
            "5Y": 60,
            "7Y": 84,
            "10Y": 120,
            "20Y": 240,
            "30Y": 360,
            "10Y_REAL": 1000,
            "10Y_INFLATION": 1001,
            "10Y_TERM_PREMIUM": 1002,
        }

        def _tenor_sort_key(tenor: str) -> tuple[int, str]:
            t_upper = tenor.upper()
            return (tenor_order.get(t_upper, 500), t_upper)

        tenor_list = [
            {
                "tenor": y["tenor"],
                "yield_percent": finite_float_or_none(y.get("yield_percent")),
                "date": y["date"],
            }
            for y in sorted(latest_tenors.values(), key=lambda x: _tenor_sort_key(str(x["tenor"])))
        ]

        y2 = latest_tenors.get("2Y")
        y10 = latest_tenors.get("10Y")
        y2_val = finite_float_or_none(y2.get("yield_percent")) if y2 else None
        y10_val = finite_float_or_none(y10.get("yield_percent")) if y10 else None
        spread_2s10s = round(y10_val - y2_val, 3) if y2_val is not None and y10_val is not None else None
        is_inverted = bool(spread_2s10s < 0.0) if spread_2s10s is not None else False

        return {
            "treasury_yields": tenor_list,
            "spread_2s10s": spread_2s10s,
            "is_inverted": is_inverted,
            "global_bonds": sanitize_nonfinite_nested([dict(b) for b in bond_rows]),
        }

    @staticmethod
    async def get_market_fear_greed(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        val = await _intel_store().get_config_value_by_key("fear_greed_latest", tx_opener=session_factory)
        loaded = safe_json_loads(val, None, expected_type=dict)
        if loaded is not None:
            fv = finite_float_or_none(loaded.get("current_value"))
            cv_int = int(fv) if fv is not None else 50
            raw_hist = loaded.get("history_7d")
            history_7d = (
                sanitize_nonfinite_nested([x for x in raw_hist if isinstance(x, dict)])
                if isinstance(raw_hist, list)
                else []
            )
            return {
                "current_value": cv_int,
                "classification": str(loaded.get("classification") or "Neutral"),
                "wow_change": finite_float_or_none(loaded.get("wow_change")),
                "history_7d": history_7d,
                "interpretation": coerce_optional_str(loaded.get("interpretation")),
                "fetched_at": coerce_optional_str(loaded.get("fetched_at")),
            }

        return {
            "current_value": 50,
            "classification": "Neutral",
            "wow_change": 0,
            "history_7d": [],
            "interpretation": "Neutral — market sentiment balanced",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_market_sentiment_composite(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        store = _intel_store()
        cfg_map = await store.get_config_map_by_keys(
            ["binance_sentiment_latest", "myfxbook_sentiment_latest", "fxssi_sentiment_latest"],
            tx_opener=session_factory,
        )

        def _normalize_sentiment(payload: Any) -> Any:
            if not isinstance(payload, dict):
                return payload
            ratios = payload.get("ratios")
            if isinstance(ratios, dict):
                for _sym, r in ratios.items():
                    if isinstance(r, dict):
                        if "long_percent" in r and "long_pct" not in r:
                            r["long_pct"] = r["long_percent"]
                        elif "long_pct" in r and "long_percent" not in r:
                            r["long_percent"] = r["long_pct"]
                        if "short_percent" in r and "short_pct" not in r:
                            r["short_pct"] = r["short_percent"]
                        elif "short_pct" in r and "short_percent" not in r:
                            r["short_percent"] = r["short_pct"]
            return payload

        cot_rows = await store.list_cot_reports(limit=15, tx_opener=session_factory)
        cot_summary = [
            {
                "market_code": r["market_code"],
                "report_date": r["report_date"],
                "dealer_long": r["dealer_long"],
                "dealer_short": r["dealer_short"],
                "asset_mgr_long": r["asset_mgr_long"],
                "asset_mgr_short": r["asset_mgr_short"],
                "leveraged_long": r["leveraged_long"],
                "leveraged_short": r["leveraged_short"],
                "net_position": r["net_position"],
            }
            for r in cot_rows
        ]
        return {
            "crypto": _normalize_sentiment(safe_json_loads(cfg_map.get("binance_sentiment_latest"), None)),
            "forex_myfxbook": _normalize_sentiment(safe_json_loads(cfg_map.get("myfxbook_sentiment_latest"), None)),
            "forex_fxssi": _normalize_sentiment(safe_json_loads(cfg_map.get("fxssi_sentiment_latest"), None)),
            "institutional_cot": cot_summary,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_crystallized_skills(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        import yaml

        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

        crystallizer = SkillCrystallizer()
        skills_dir = crystallizer.SKILLS_DIR
        skills: List[Dict[str, Any]] = []
        raw_map = await _intel_store().get_config_map_by_prefix("skill_attribution_", tx_opener=session_factory)
        attr_map: Dict[str, Any] = {}
        for k, v in raw_map.items():
            parsed_attr = safe_json_loads(v, None, expected_type=dict)
            if parsed_attr is not None:
                attr_map[k.replace("skill_attribution_", "")] = parsed_attr

        if skills_dir.exists():
            for f in skills_dir.glob("*.md"):
                try:
                    content = f.read_text(encoding="utf-8")
                    meta: Dict[str, Any] = {}
                    if content.startswith("---"):
                        parts = content.split("---", 2)
                        if len(parts) >= 3:
                            loaded_meta = yaml.safe_load(parts[1])
                            if isinstance(loaded_meta, dict):
                                meta = loaded_meta
                    clean_name = f.stem.lower()
                    attr = attr_map.get(clean_name) or {}
                    is_dep = bool(
                        meta.get("is_deprecated", False)
                        or meta.get("status") == "deprecated"
                        or attr.get("status") == "deprecated"
                    )
                    skills.append(
                        sanitize_nonfinite_nested(
                            {
                                "name": meta.get("name", clean_name),
                                "file": f.name,
                                "symbol": meta.get("symbol")
                                or clean_name.replace("crystallized_", "").split("_")[0].upper(),
                                "description": meta.get("description") or "",
                                "status": "deprecated" if is_dep else "active",
                                "is_deprecated": is_dep,
                                "deprecation_reason": meta.get("deprecation_reason") or attr.get("deprecation_reason"),
                                "win_count": meta.get("win_count", attr.get("wins_count", 0)),
                                "total_trades": attr.get("times_triggered", meta.get("win_count", 0)),
                                "win_rate": attr.get("win_rate", 1.0 if meta.get("win_count") else 0.0),
                                "recent_win_rate": attr.get("recent_win_rate"),
                                "total_pnl_usd": meta.get("total_pnl_usd", attr.get("total_pnl", 0.0)),
                                "avg_confidence": meta.get("avg_confidence"),
                                "last_crystallized_at": meta.get("last_crystallized_at"),
                            }
                        )
                    )
                except Exception as e:
                    logger.debug("Failed parsing skill file %s: %s", f.name, e)
        return {"skills": skills, "total": len(skills)}

    @staticmethod
    async def get_skill_stats(
        clean_name: str,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        val = await _intel_store().get_config_value_by_key(f"skill_attribution_{clean_name}", tx_opener=session_factory)
        loaded = safe_json_loads(val, None, expected_type=dict)
        if loaded is not None:
            return sanitize_nonfinite_nested(loaded)
        return {
            "skill_name": clean_name,
            "times_triggered": 0,
            "wins_count": 0,
            "losses_count": 0,
            "total_pnl": 0.0,
            "win_rate": 0.0,
            "recent_outcomes": [],
            "status": "active",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def curate_crystallized_skills(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

        crystallizer = SkillCrystallizer()
        async with _op_store().open_tx(tx_opener=session_factory) as session:
            pruned = await crystallizer.curate_and_prune_skills(session)
        await broadcast_live_event(
            "skills_curated",
            {"pruned_count": len(pruned), "timestamp": datetime.now(timezone.utc).isoformat()},
        )
        return {"status": "curated", "pruned_skills": pruned, "pruned_count": len(pruned)}

    @staticmethod
    async def deprecate_crystallized_skill(
        clean_name: str,
        reason: str,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

        crystallizer = SkillCrystallizer()
        success = crystallizer.deprecate_skill(clean_name, reason=reason or "Operator manual deprecation")
        await _intel_store().mark_skill_attribution_deprecated(clean_name, reason, tx_opener=session_factory)
        await broadcast_live_event(
            "skill_deprecated",
            {"skill_name": clean_name, "reason": reason, "timestamp": datetime.now(timezone.utc).isoformat()},
        )
        return {"status": "deprecated" if success else "failed", "skill_name": clean_name, "success": success}

    @staticmethod
    async def crystallize_skills_now(
        symbol: Optional[str] = None,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

        crystallizer = SkillCrystallizer()
        async with _op_store().open_tx(tx_opener=session_factory) as session:
            new_skills = await crystallizer.evaluate_and_crystallize(session, symbol=symbol)
        await broadcast_live_event(
            "skills_crystallized",
            {"symbol": symbol, "new_count": len(new_skills), "timestamp": datetime.now(timezone.utc).isoformat()},
        )
        return {"status": "crystallized", "new_skills": new_skills, "count": len(new_skills)}
