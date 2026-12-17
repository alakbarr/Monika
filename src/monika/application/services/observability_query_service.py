# ==============================================================================
# File: application/services/observability_query_service.py
# ==============================================================================

"""Application facade for Observability, Traces, Playbook Tree, Tokens, and MCP Runtime."""

from __future__ import annotations

from dataclasses import asdict
import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from monika.core.container import (
    ensure_infra_ports_registered,
    resolve_port,
)
from monika.domain.ports.service_dashboard_store_port import ServiceDashboardQueryStorePort
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort

logger = logging.getLogger("TradingAgent.Application.ObservabilityQueryService")


def _query_store() -> ServiceDashboardQueryStorePort:
    return resolve_port("service_dashboard_query_store", ServiceDashboardQueryStorePort)


def _op_store() -> ServiceOperatorStorePort:
    return resolve_port("service_operator_store", ServiceOperatorStorePort)


class ObservabilityQueryService:
    """Encapsulates observability queries and MCP runtime singleton via typed domain ports."""

    _mcp_dispatcher: Optional[Any] = None

    @classmethod
    def get_mcp_dispatcher(cls) -> Any:
        if cls._mcp_dispatcher is None:
            ensure_infra_ports_registered()
            dispatcher_cls: Any = _op_store().get_mcp_dispatcher_factory()
            cls._mcp_dispatcher = dispatcher_cls()
        return cls._mcp_dispatcher

    @classmethod
    def reset_mcp_dispatcher(cls) -> None:
        cls._mcp_dispatcher = None

    @staticmethod
    def get_context_tracker_summary() -> Dict[str, Any]:
        return dict(_query_store().get_context_tracker_summary())

    @staticmethod
    async def get_playbook_tree(
        *,
        skills_base_dir: Optional[Path] = None,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        root: Dict[str, Any] = {"name": "Trading Playbooks", "type": "root", "children": []}
        symbols_map: Dict[str, Dict[str, Any]] = {}

        try:
            rows = await _query_store().list_playbook_tree_rows(tx_opener=session_getter)
            for r in rows:
                sym = str(r.get("symbol") or "GLOBAL")
                if sym not in symbols_map:
                    symbols_map[sym] = {"name": sym, "type": "symbol", "children": []}
                rule_hash = str(r.get("rule_hash") or "")
                symbols_map[sym]["children"].append(
                    {
                        "id": r.get("id"),
                        "name": f"Rule-{rule_hash[:8]}",
                        "status": r.get("status"),
                        "rule_text": r.get("rule_text"),
                        "times_triggered": r.get("times_triggered"),
                        "wins_count": r.get("wins_count"),
                        "losses_count": r.get("losses_count"),
                        "win_rate": r.get("win_rate"),
                        "total_pnl": r.get("total_pnl"),
                        "promoted_at": r.get("promoted_at"),
                    }
                )
        except Exception as e:
            logger.debug("Failed to load DB playbooks for tree: %s", e)

        from monika.core.paths import get_repo_root

        base_dir = skills_base_dir or get_repo_root()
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
                except Exception as exc:
                    logger.debug("Workspace brief staleness check skipped (%s): %s", f, exc)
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
        cycles: List[Dict[str, Any]] = []
        total_cached = 0
        total_input = 0
        total_creation = 0
        try:
            rows = await _query_store().list_prompt_cache_token_rows(limit=limit * 10, tx_opener=session_getter)
            cycle_groups: Dict[str, Dict[str, Any]] = {}
            for r in rows:
                cid = str(r.get("cycle_id") or r.get("timestamp_bucket") or "default")
                if cid not in cycle_groups:
                    cycle_groups[cid] = {
                        "cycle_id": cid,
                        "timestamp": r.get("timestamp_iso"),
                        "cached_tokens": 0,
                        "input_tokens": 0,
                        "cache_creation_tokens": 0,
                        "output_tokens": 0,
                        "requests": 0,
                    }
                grp = cycle_groups[cid]
                c_tok = int(str(r.get("cached_tokens") or 0))
                i_tok = int(str(r.get("input_tokens") or 0))
                cr_tok = int(str(r.get("cache_creation_tokens") or 0))
                out_tok = int(str(r.get("output_tokens") or 0))
                grp["cached_tokens"] += c_tok
                grp["input_tokens"] += i_tok
                grp["cache_creation_tokens"] += cr_tok
                grp["output_tokens"] += out_tok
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

        async with _op_store().open_tx(tx_opener=session_getter) as raw_session:
            session: Any = raw_session
            dq_report = await handle_get_decision_quality_report(
                {"days_back": days_back, "symbol": symbol or ""},
                session=session,
            )
            closed_trades = await _query_store().list_closed_paper_trade_models(
                symbol=symbol,
                limit=200,
                tx=session,
            )
        behavioral = diagnose_behavioral_biases(list(closed_trades))
        return {
            "decision_quality": dq_report,
            "behavioral_diagnostics": asdict(behavioral),
        }
