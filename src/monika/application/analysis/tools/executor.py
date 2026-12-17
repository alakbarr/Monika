# ==============================================================================
# File: analysis/tools/executor.py
# ==============================================================================

"""
Core Tool Executor: Primary engine for routing and executing AI Agent tools.
Integrates decorator-based ToolRegistry, domain handlers, dynamic tool dispatch,
monotonic guards, LFSP condensation, and OpenTelemetry tracing.
"""

import asyncio
import json
import logging
from typing import Any, Optional

from pydantic import ValidationError

from monika.application.analysis.schemas import SubmitAssetAnalysisSchema, SubmitFundamentalBriefSchema
from monika.application.analysis.tools._executor_dispatch import (
    execute_tool_dispatch,
    resolve_executor_tool_schema,
)
from monika.application.analysis.tools.mixins import (
    AssetAnalysisSubmissionComponent,
    AssetAnalysisValidationComponent,
    FundamentalBriefComponent,
    SystemToolsComponent,
    _ToolExecutorBase,
)
from monika.application.analysis.tools.registry import ToolRegistry, default_tool_registry
from monika.core.primitives.async_session_lock import get_session_lock, has_active_tx_context_manager
import monika.core.primitives.clock as clock
from monika.domain.ports.tool_submission_runtime_port import ToolSubmissionRuntimePort
from monika.domain.ports.tool_submission_store_port import ToolSubmissionStorePort


def _get_tool_submission_store() -> ToolSubmissionStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_submission_store", ToolSubmissionStorePort)


def _get_tool_submission_runtime() -> ToolSubmissionRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_submission_runtime_port", ToolSubmissionRuntimePort)


logger = logging.getLogger("TradingAgent.ToolExecutor")

FACTOR_POINT_MAP = {
    "fundamental_bias": 2,
    "dxy_confirms": 1,
    "d1_trend": 2,
    "rsi_neutral": 1,
    "near_fvg": 2,
    "near_order_block": 2,
    "in_ote_zone": 1,
    "near_sr_zone": 1,
    "breakout_expansion": 2,
    "volume_expansion": 2,
    "trend_continuation": 2,
    "momentum_expansion": 1,
    "cot_aligned": 1,
    "vix_ok": 1,
    "liquidity_sweep_confirmed": 2,
    "microstructure_ok": 1,
    "microstructure_confirmed": 1,
    "historical_pattern_consensus": 1,
    "pattern_consensus": 1,
    "session_prime": 1,
    "post_event_entry": 0,
    "quant_strategy_edge": 1,
    "rr_ratio_bonus": 1,
    "adr_target_bonus": 1,
    "uncrowded_institutional_synergy": 2,
    "institutional_contrarian_synergy": 2,
    "institutional_alignment": 2,
}
FACTOR_CONSISTENCY_TOLERANCE = 1
FACTORS_WITH_VARIABLE_WEIGHT = {"cot_aligned"}


def get_default_registry() -> ToolRegistry:
    return default_tool_registry


class ToolExecutor(
    FundamentalBriefComponent,
    AssetAnalysisValidationComponent,
    AssetAnalysisSubmissionComponent,
    SystemToolsComponent,
    _ToolExecutorBase,
):
    """Engine utama untuk merutekan dan mengeksekusi pemanggilan tool."""

    def __init__(
        self,
        session: Any,
        settings: Optional[dict] = None,
        model_name: Optional[str] = None,
        prefetch_satisfied_tools: Optional[set] = None,
        symbol: Optional[str] = None,
        registry: Optional[Any] = None,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ):
        self.session = session
        self.submit_attempts = 0
        self.called_tools = set()
        self.prefetch_satisfied_tools = set(prefetch_satisfied_tools or set())
        self.monotonic_restrictions = set()
        self.model_name = model_name
        self.symbol = symbol.strip().upper().replace("/", "") if symbol and isinstance(symbol, str) else None
        self.user_id: Optional[str] = str(user_id) if user_id is not None and str(user_id).strip() else None
        self.principal_id: Optional[str] = None
        self.session_id: Optional[str] = str(session_id) if session_id is not None and str(session_id).strip() else None
        self.untrusted_content_ingested: bool = False
        self.provenance_tags: list[Any] = []
        self._submitted_analysis_id: Optional[int] = None
        self._submitted_brief_id: Optional[int] = None
        self._pending_charts: dict[str, Any] = {}
        self._pending_files: list[dict] = []
        self._spilled_blobs: list[dict[str, str]] = []
        self.verification_ledger: Optional[Any] = None
        self.is_admin: bool = False
        self.settings_path: Optional[Any] = None
        self.reload_llm_settings: Optional[Any] = None
        try:
            from monika.core.llm.data_dedup import DataFetchDeduplicator

            self.deduplicator = DataFetchDeduplicator()
        except Exception:
            self.deduplicator = None
        self._session_lock = get_session_lock(session)
        try:
            import monika.application.analysis.tools.handlers
        except Exception as _e:
            logger.debug(f"Handlers auto-import notice: {_e}")
        self.registry = registry
        if settings is None:
            try:
                from monika.core.config.settings import load_settings

                self.settings = load_settings() or {}
            except Exception:
                self.settings = {}
        else:
            self.settings = settings

        from monika.application.analysis.tools.domain.macro_handlers import MacroToolHandlers
        from monika.application.analysis.tools.domain.position_handlers import PositionToolHandlers
        from monika.application.analysis.tools.domain.pretrade_math_handlers import ExecutionToolHandlers
        from monika.application.analysis.tools.domain.sentiment_handlers import SentimentToolHandlers
        from monika.application.analysis.tools.domain.technical_handlers import TechnicalToolHandlers

        self.execution_handlers = ExecutionToolHandlers(self.settings)
        self.position_handlers = PositionToolHandlers(self.settings)
        self.macro_handlers = MacroToolHandlers(self.settings)
        self.sentiment_handlers = SentimentToolHandlers(self.settings)
        self.technical_handlers = TechnicalToolHandlers(self.settings)

    def _resolve_symbol(self, inp: dict) -> str | None:
        """Extract, resolve alias, or fallback to current bound symbol, and normalize."""
        if not isinstance(inp, dict):
            return self.symbol

        sym = inp.get("symbol")
        if not sym:
            for alias in ("asset", "pair", "ticker", "instrument", "symbol_name", "target_asset", "currency_pair"):
                if inp.get(alias):
                    sym = inp[alias]
                    break

        if not sym:
            sym = self.symbol

        if sym and isinstance(sym, str):
            try:
                from monika.domain.market.instrument_identity import resolve_instrument_identity

                clean_sym = resolve_instrument_identity(sym).canonical_symbol
            except Exception:
                clean_sym = sym.strip().upper().replace("/", "")
            inp["symbol"] = clean_sym
            return clean_sym
        return None

    def add_pending_file(
        self, file_path: str, filename: Optional[str] = None, data: Optional[Any] = None, caption: Optional[str] = None
    ) -> None:
        """Queue a file (document/excel/pdf) to be delivered to the user interface."""
        import io
        import os

        if isinstance(filename, (bytes, io.BytesIO)) and data is None:
            data = filename
            filename = os.path.basename(file_path)
        self._pending_files.append(
            {
                "filepath": file_path,
                "filename": filename or os.path.basename(file_path),
                "data": data,
                "caption": caption,
            }
        )

    def pop_pending_files(self) -> list[tuple[str, Any]]:
        """Menguras dan mengembalikan antrean file dokumen sebagai tuple (filename, BytesIO) untuk Telegram delivery."""
        import io
        import os

        result = []
        for item in list(self._pending_files):
            fn = item.get("filename") or os.path.basename(item.get("filepath", "report.dat"))
            raw_bytes = item.get("data")
            if raw_bytes is not None and hasattr(raw_bytes, "getvalue"):
                raw_bytes = getattr(raw_bytes, "getvalue")()
            if not raw_bytes and item.get("filepath") and os.path.exists(item["filepath"]):
                try:
                    with open(item["filepath"], "rb") as f:
                        raw_bytes = f.read()
                except Exception as e:
                    logger.warning(f"Gagal membaca file pending {item['filepath']}: {e}")
                    continue
            if raw_bytes:
                buf = io.BytesIO(raw_bytes)
                buf.name = fn
                result.append((fn, buf))
        self._pending_files.clear()
        return result

    def record_spilled_blob(self, blob_id: str, tool_name: str = "") -> None:
        """Record a spilled context pointer produced during this executor session (newest first)."""
        clean_id = str(blob_id or "").replace("db://spill/", "").strip()
        if not clean_id:
            return
        entry = {"blob_id": clean_id, "tool_name": str(tool_name or "")}
        self._spilled_blobs = [item for item in self._spilled_blobs if item.get("blob_id") != clean_id]
        self._spilled_blobs.insert(0, entry)
        if len(self._spilled_blobs) > 32:
            self._spilled_blobs = self._spilled_blobs[:32]

    def list_spilled_blobs(self) -> list[dict[str, str]]:
        """Return recorded spilled blob pointers in reverse-chronological order."""
        return list(self._spilled_blobs)

    @property
    def effective_called_tools(self) -> set:
        """Union of tools genuinely called this turn AND tools satisfied via prefetch bundle."""
        return self.called_tools | self.prefetch_satisfied_tools

    async def _get_effective_factor_point_map(self) -> dict:
        """Base FACTOR_POINT_MAP + dynamic overrides dari performance data (clamped >= 0)."""
        effective = dict(FACTOR_POINT_MAP)
        try:
            cfg_val = await _get_tool_submission_store().get_system_config_value(
                "dynamic_factor_point_overrides", tx=self.session
            )
            if cfg_val:
                overrides = json.loads(cfg_val).get("overrides", {})
                for factor, delta in overrides.items():
                    if factor in effective:
                        effective[factor] = max(0, effective[factor] + delta)
        except Exception as e:
            logger.debug(f"Effective factor point map load failed (non-fatal, using static): {e}")
        return effective

    async def _get_cached_tool_result(self, tool_name: str, tool_input: dict, cache_hours: int = 4) -> dict | None:
        TOOL_CACHE_HOURS = {
            "get_treasury_yields": 6,
            "get_bond_yield_spreads": 6,
            "get_interest_rates": 24,
            "get_vix": 1,
            "get_dxy": 0.5,
            "get_fedwatch_probabilities": 2,
            "get_cot_report": 12,
            "get_fear_greed_index": 1,
        }
        actual_cache_hours = TOOL_CACHE_HOURS.get(tool_name, cache_hours)

        if not self.session or self.settings.get("_benchmark_mode"):
            return None
        try:
            cache_key = f"cache_tool_{tool_name}_{json.dumps(tool_input, sort_keys=True)}"
            cfg_val = await _get_tool_submission_store().get_system_config_value(cache_key, tx=self.session)

            if cfg_val:
                try:
                    data = json.loads(cfg_val)
                    from monika.domain.market.feed_validators import is_intraday_cache_expired

                    ttl_sec = actual_cache_hours * 3600
                    if not is_intraday_cache_expired(data["timestamp"], ttl_seconds=ttl_sec, now=clock.now()):
                        return data["result"]
                except Exception as exc:
                    logger.debug("Ignoring invalid intraday tool cache entry: %s", exc)
        except Exception as e:
            logger.debug(f"Tool cache lookup failed (non-fatal): {e}")
        return None

    async def _save_tool_cache(self, tool_name: str, tool_input: dict, result: dict):
        if not self.session or self.settings.get("_benchmark_mode"):
            return
        try:
            cache_key = f"cache_tool_{tool_name}_{json.dumps(tool_input, sort_keys=True)}"
            data_str = json.dumps({"timestamp": clock.now().isoformat(), "result": result})
            await _get_tool_submission_store().upsert_system_config(
                cache_key,
                data_str,
                tx=self.session,
                commit=not has_active_tx_context_manager(self.session),
            )
        except Exception as e:
            logger.debug(f"Tool cache save failed (non-fatal): {e}")

    def _title_tokens(self, title: str) -> frozenset:
        words = title.lower().split()
        return frozenset(words)

    def _is_similar(self, title: str, seen_sets: list[frozenset], threshold=0.7) -> bool:
        tokens = self._title_tokens(title)
        if not tokens:
            return False
        for seen in seen_sets:
            if not seen:
                continue
            intersection = len(tokens & seen)
            union = len(tokens | seen)
            if union > 0 and intersection / union > threshold:
                return True
        return False

    async def _cleanup_stale_caches(self):
        """Hapus cache entries yang expired."""
        now = clock.now()
        deleted = await _get_tool_submission_store().cleanup_stale_tool_caches(
            now=now, max_age_seconds=86400, tx=self.session
        )
        if deleted:
            logger.debug(f"Cleaned up {deleted} stale tool cache entries")

    TOOL_ALIASES = {
        "submit_fundamental": "submit_fundamental_brief",
        "submit_fundamental_analysis": "submit_fundamental_brief",
        "submit_fundamental_brief_schema": "submit_fundamental_brief",
        "submit_asset": "submit_asset_analysis",
        "submit_trade_analysis": "submit_asset_analysis",
        "submit_asset_analysis_schema": "submit_asset_analysis",
        "get_economic_calendars": "get_economic_calendar",
        "get_calendar": "get_economic_calendar",
        "get_open_position": "get_open_positions",
        "get_positions": "get_open_positions",
        "get_treasury_yield": "get_treasury_yields",
        "get_interest_rate": "get_interest_rates",
        "get_technical_indicator": "get_technical_indicators",
        "get_market_sessions": "get_market_session",
        "get_precomputed_cot_signal": "get_precomputed_cot_signals",
        "get_cot_signals": "get_precomputed_cot_signals",
        "cot_signals": "get_precomputed_cot_signals",
        "precomputed_cot": "get_precomputed_cot_signals",
        "surprise_summary": "get_surprise_summary",
        "economic_surprise_summary": "get_surprise_summary",
        "get_economic_surprise_summary": "get_surprise_summary",
        "get_news_item": "get_news_items",
        "get_news": "get_news_digest",
        "search_web": "web_search",
        "google_search": "web_search",
        "academic_search": "search_academic",
        "arxiv_search": "search_academic",
        "fetch_url": "read_url",
        "url_reader": "read_url",
        "save_intelligence": "save_market_intelligence",
        "save_intel": "save_market_intelligence",
        "list_intelligence": "list_active_intelligence",
        "list_intel": "list_active_intelligence",
        "archive_intel": "archive_market_intelligence",
        "get_quote": "get_market_quote",
        "market_quote": "get_market_quote",
        "fetch_quote": "get_market_quote",
        "quote": "get_market_quote",
        "analytical_query": "run_analytical_query",
        "query_analytics": "run_analytical_query",
        "get_inducement": "get_inducements",
        "inducements": "get_inducements",
        "get_breaker_block": "get_breaker_blocks",
        "breaker_blocks": "get_breaker_blocks",
        "get_equal_highs": "get_equal_highs_lows",
        "get_equal_lows": "get_equal_highs_lows",
        "equal_highs_lows": "get_equal_highs_lows",
        "judas_swing": "get_judas_swing",
        "wick_fvg": "get_wick_to_wick_fvg",
        "wick_to_wick_fvg": "get_wick_to_wick_fvg",
        "delegate_specialist": "delegate_specialist_analysis",
        "manage_todo": "todo_write",
        "todo": "todo_write",
        "schedule_cron_job": "manage_cron",
        "cron_manage": "manage_cron",
        "web_fetch": "read_url",
        "tool_search": "search_tools",
        "get_conversation_history": "session_search",
        "conversation_history": "session_search",
        "get_account_balance": "get_account_info",
        "get_market_data": "get_price_history",
        "fetch_market_data": "get_price_history",
        "calculate_technical_indicators": "get_technical_indicators",
        "get_smc_levels": "get_smc_zones",
        "propose_trade": "propose_action",
        "close_positions": "close_position",
        "modify_positions": "modify_position",
    }

    def _normalize_tool_name(self, raw_name: str) -> str:
        """Normalisasi nama tool untuk menangani halusinasi LLM."""
        if not raw_name or not isinstance(raw_name, str):
            return ""

        clean = raw_name.strip()
        clean = clean.strip("\"'` ")
        if clean.endswith("()"):
            clean = clean[:-2].strip()

        for ns in ("tools.", "functions.", "tool.", "fn.", "default.", "modules."):
            if clean.startswith(ns):
                clean = clean[len(ns) :].strip()

        for pfx in ("submit_", "get_", "load_", "calculate_"):
            double_pfx = pfx + pfx
            while clean.startswith(double_pfx):
                clean = clean[len(pfx) :]

        if clean in self.TOOL_ALIASES:
            clean = self.TOOL_ALIASES[clean]

        if clean.startswith("tool_"):
            has_direct = f"_tool_{clean}" in self.__dict__ or hasattr(type(self), f"_tool_{clean}")
            if not has_direct:
                candidate = clean[5:]
                has_cand = f"_tool_{candidate}" in self.__dict__ or hasattr(type(self), f"_tool_{candidate}")
                if has_cand or candidate in self.TOOL_ALIASES:
                    clean = candidate

        if clean in self.TOOL_ALIASES:
            clean = self.TOOL_ALIASES[clean]

        return clean

    def get_tool_schema(self, tool_name: str) -> Optional[dict]:
        """Return tool definition schema from UnifiedToolRegistry, ALL_TOOLS, or default registry."""
        return resolve_executor_tool_schema(self, tool_name)

    async def execute(self, tool_name: str, tool_input: dict) -> Any:
        """Mendelegasikan nama tool ke fungsi handler spesifik dan mengembalikan dictionary JSON."""
        return await execute_tool_dispatch(self, tool_name, tool_input)

    def __getattr__(self, name: str) -> Any:
        """Dynamic dispatch for _tool_* methods to handlers or execute()."""
        if name.startswith("_tool_"):
            raw_name = name[6:]
            tool_name = self._normalize_tool_name(raw_name) or raw_name

            async def _dynamic_tool_caller(*args, **kwargs) -> Any:
                params = {}
                if args and isinstance(args[0], dict):
                    params.update(args[0])
                params.update(kwargs)
                return await self.execute(tool_name, params)

            return _dynamic_tool_caller
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")


__all__ = [
    "FACTORS_WITH_VARIABLE_WEIGHT",
    "FACTOR_CONSISTENCY_TOLERANCE",
    "FACTOR_POINT_MAP",
    "SubmitAssetAnalysisSchema",
    "SubmitFundamentalBriefSchema",
    "ToolExecutor",
    "ToolRegistry",
    "ValidationError",
    "_get_tool_submission_runtime",
    "_get_tool_submission_store",
    "clock",
    "default_tool_registry",
    "get_default_registry",
]
