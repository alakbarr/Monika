# ==============================================================================
# File: application/services/observability_query_service.py
# ==============================================================================

"""Application facade for Observability, Traces, Playbook Tree, Tokens, and MCP Runtime."""

from __future__ import annotations

from dataclasses import asdict
import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import desc, select

logger = logging.getLogger("TradingAgent.Application.ObservabilityQueryService")


def _default_session_getter() -> Any:
    from monika.infrastructure.database.db import AsyncSessionLocal

    return AsyncSessionLocal


class ObservabilityQueryService:
    """Encapsulates observability DB/infrastructure queries and MCP runtime singleton."""

    _mcp_dispatcher: Optional[Any] = None

    @classmethod
    def get_mcp_dispatcher(cls) -> Any:
        if cls._mcp_dispatcher is None:
            from monika.application.bootstrap import ensure_infra_ports_registered
            from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher

            ensure_infra_ports_registered()
            cls._mcp_dispatcher = MonikaMcpDispatcher()
        return cls._mcp_dispatcher

    @classmethod
    def reset_mcp_dispatcher(cls) -> None:
        cls._mcp_dispatcher = None

    @staticmethod
    def get_context_tracker_summary() -> Dict[str, Any]:
        from monika.infrastructure.llm.context_tracker import get_context_tracker

        return dict(get_context_tracker().get_summary())

    @staticmethod
    async def get_playbook_tree(
        *,
        skills_base_dir: Optional[Path] = None,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import PlaybookRuleAttribution

        root: Dict[str, Any] = {"name": "Trading Playbooks", "type": "root", "children": []}
        symbols_map: Dict[str, Dict[str, Any]] = {}

        getter = session_getter or _default_session_getter()
        try:
            async with getter() as session:
                rows = (
                    (
                        await session.execute(
                            select(PlaybookRuleAttribution).order_by(
                                PlaybookRuleAttribution.symbol, PlaybookRuleAttribution.promoted_at.desc()
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for r in rows:
                    sym = r.symbol or "GLOBAL"
                    if sym not in symbols_map:
                        symbols_map[sym] = {"name": sym, "type": "symbol", "children": []}
                    symbols_map[sym]["children"].append(
                        {
                            "id": r.id,
                            "name": f"Rule-{r.rule_hash[:8]}",
                            "status": r.status,
                            "rule_text": r.rule_text,
                            "times_triggered": r.times_triggered,
                            "wins_count": r.wins_count,
                            "losses_count": r.losses_count,
                            "win_rate": r.win_rate,
                            "total_pnl": r.total_pnl,
                            "promoted_at": r.promoted_at.isoformat() if r.promoted_at else None,
                        }
                    )
        except Exception as e:
            logger.debug("Failed to load DB playbooks for tree: %s", e)

        from monika.core.paths import REPO_ROOT

        base_dir = skills_base_dir or REPO_ROOT
        playbooks_dir = base_dir / "skills" / "trading" / "playbooks"
        if playbooks_dir.exists():
            for f in list(playbooks_dir.glob("*.md")) + list(playbooks_dir.glob("*/SKILL.md")):
                name = f.parent.name if f.name == "SKILL.md" else f.name
                sym = "GENERIC"
                for part in ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "BTCUSD", "XTIUSD"]:
                    if part.lower() in name.lower():
                        sym = part
                        break
                if sym not in symbols_map:
                    symbols_map[sym] = {"name": sym, "type": "symbol", "children": []}
                is_stale = False
                try:
                    content = f.read_text(encoding="utf-8")
                    is_stale = "[STATUS: STALE]" in content
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
                symbols_map[sym]["children"].append(
                    {
                        "name": name,
                        "status": "stale" if is_stale else "active",
                        "source": "file",
                        "path": str(f.relative_to(base_dir)),
                    }
                )
            archive_dir = playbooks_dir / "archive"
            if archive_dir.exists():
                for f in archive_dir.glob("*.md"):
                    if "ARCHIVE" not in symbols_map:
                        symbols_map["ARCHIVE"] = {"name": "ARCHIVE", "type": "symbol", "children": []}
                    symbols_map["ARCHIVE"]["children"].append(
                        {"name": f.name, "status": "archived", "source": "file_archive"}
                    )

        root["children"] = list(symbols_map.values())
        return root

    @staticmethod
    async def get_prompt_cache_metrics(
        *,
        limit: int = 20,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import TokenUsageLog

        cycles: List[Dict[str, Any]] = []
        total_cached = 0
        total_input = 0
        total_creation = 0
        getter = session_getter or _default_session_getter()
        try:
            async with getter() as session:
                rows = (
                    (
                        await session.execute(
                            select(TokenUsageLog).order_by(desc(TokenUsageLog.timestamp)).limit(limit * 10)
                        )
                    )
                    .scalars()
                    .all()
                )
                cycle_groups: Dict[str, Dict[str, Any]] = {}
                for r in rows:
                    cid = r.cycle_id or (r.timestamp.strftime("%Y-%m-%d %H:%M") if r.timestamp else "default")
                    if cid not in cycle_groups:
                        cycle_groups[cid] = {
                            "cycle_id": cid,
                            "timestamp": r.timestamp.isoformat() if r.timestamp else None,
                            "cached_tokens": 0,
                            "input_tokens": 0,
                            "cache_creation_tokens": 0,
                            "output_tokens": 0,
                            "requests": 0,
                        }
                    grp = cycle_groups[cid]
                    c_tok = r.cached_tokens or 0
                    i_tok = r.input_tokens or 0
                    cr_tok = r.cache_creation_tokens or 0
                    grp["cached_tokens"] += c_tok
                    grp["input_tokens"] += i_tok
                    grp["cache_creation_tokens"] += cr_tok
                    grp["output_tokens"] += r.output_tokens or 0
                    grp["requests"] += 1
                    total_cached += c_tok
                    total_input += i_tok
                    total_creation += cr_tok

                for grp in list(cycle_groups.values())[:limit]:
                    inp = grp["input_tokens"]
                    cached = grp["cached_tokens"]
                    grp["hit_rate_pct"] = min(100.0, round((cached / inp * 100), 2)) if inp > 0 else 0.0
                    cycles.append(grp)
        except Exception as e:
            logger.debug("Failed to fetch prompt cache metrics: %s", e)

        overall_hit_rate = min(100.0, round((total_cached / total_input * 100), 2)) if total_input > 0 else 0.0
        return {
            "overall_hit_rate_pct": overall_hit_rate,
            "total_cached_tokens": total_cached,
            "total_input_tokens": total_input,
            "total_cache_creation_tokens": total_creation,
            "cycles": cycles,
        }

    @staticmethod
    async def get_decision_quality_and_behavioral(
        *,
        days_back: int = 30,
        symbol: Optional[str] = None,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.trade_intel.performance import (
            handle_get_decision_quality_report,
        )
        from monika.application.analytics.trade_autopsy import diagnose_behavioral_biases
        from monika.infrastructure.database.models import PaperTradeRecord

        getter = session_getter or _default_session_getter()
        async with getter() as session:
            dq_report = await handle_get_decision_quality_report(
                {"days_back": days_back, "symbol": symbol or ""},
                session=session,
            )
            pt_stmt = (
                select(PaperTradeRecord)
                .where(PaperTradeRecord.status == "closed")
                .order_by(PaperTradeRecord.closed_at.desc())
                .limit(200)
            )
            if symbol:
                pt_stmt = pt_stmt.where(PaperTradeRecord.symbol == symbol.upper())
            closed_trades = (await session.execute(pt_stmt)).scalars().all()
        behavioral = diagnose_behavioral_biases(list(closed_trades))
        return {
            "decision_quality": dq_report,
            "behavioral_diagnostics": asdict(behavioral),
        }
