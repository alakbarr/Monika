"""Quantitative profile execution mixin for PointInTimeBacktestEngine."""

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from monika.application.backtest.point_in_time_engine import PointInTimeBacktestEngine


import monika.core.primitives.clock as clock
from monika.application.backtest._d1_session_helpers import evaluate_backtest_proposal
from monika.core.risk.sleeve_policy import get_priority_tier
from monika.domain.ports.backtest_port import (
    BacktestTradeRecord as BacktestTrade,
    get_backtest_data_port,
)
from monika.domain.risk.evaluators._council_risk_helpers import check_index_overlap_policy
from monika.domain.risk.evaluators._daily_heat_checks import check_max_single_trade_risk_pct
from monika.domain.risk.evaluators.dual_track import (
    TRACK_QUANT,
    check_hybrid_concurrent,
    evaluate_track_limit,
)

logger = logging.getLogger("TradingAgent.PointInTimeBacktest")


def _pit_quant_runner__effective_quant_settings(self: "PointInTimeBacktestEngine") -> Dict[str, Any]:
    import copy

    from monika.core.config.strategy_profiles import (
        KNOWN_BUILTIN_STRATEGY_IDS,
        STRATEGY_PROFILES,
        StrategyProfileService,
    )

    eff = copy.deepcopy(self.settings)
    trading = dict(eff.get("trading") or {})
    raw_profile = str(trading.get("strategy_profile") or "ai_only").strip()
    try:
        profile_name = StrategyProfileService.resolve_profile_id(raw_profile)
    except ValueError:
        profile_name = raw_profile.lower()
    if profile_name in STRATEGY_PROFILES:
        patch = StrategyProfileService.build_settings_patch(profile_name)
        base_trading = copy.deepcopy(patch.get("trading") or {})
        base_risk = dict(base_trading.get("risk") or {})
        base_risk.update(dict(trading.get("risk") or {}))
        base_es = dict(base_trading.get("edge_strategy") or {})
        user_es = dict(trading.get("edge_strategy") or {})
        known_set = set(KNOWN_BUILTIN_STRATEGY_IDS)
        for uk, uv in user_es.items():
            if uk != "strategies" and uk not in known_set:
                base_es[uk] = copy.deepcopy(uv)
        merged_strats = dict(base_es.get("strategies") or {})
        for sid, scfg in dict(user_es.get("strategies") or {}).items():
            cur_s = dict(merged_strats.get(sid) or {})
            if isinstance(scfg, dict):
                cur_s.update(scfg)
            merged_strats[sid] = cur_s
        merged_trading = {**base_trading, **trading}
        merged_trading["strategy_profile"] = profile_name
        merged_trading["risk"] = base_risk
        base_es["strategies"] = merged_strats
        merged_trading["edge_strategy"] = base_es
        eff["trading"] = merged_trading
    return eff


def _pit_quant_runner__resolve_quant_universe(
    self: "PointInTimeBacktestEngine", eff_settings: Dict[str, Any]
) -> List[str]:
    if self.symbols:
        return list(dict.fromkeys(s.upper() for s in self.symbols))
    trading_cfg = eff_settings.get("trading", {})
    symbols = [str(s).upper() for s in (trading_cfg.get("asset_universe") or [])]
    strats_cfg = trading_cfg.get("edge_strategy", {}).get("strategies", {})
    if any(
        strats_cfg.get(s, {}).get("enabled")
        for s in ("connors_rsi2_equity", "equity_intraday_gap_fade", "equity_gap_fade_bear_short")
    ):
        explicit_qu = trading_cfg.get("quant_universe")
        if isinstance(explicit_qu, list) and explicit_qu:
            symbols.extend(str(s).upper() for s in explicit_qu)
        else:
            from monika.application.analysis.strategies.connors_rsi2_equity import _load_equity_universe_symbols

            symbols.extend(sorted(_load_equity_universe_symbols()))
    return list(dict.fromkeys(symbols))


def _attach_pit_exit_override(trade: Any, sig: Any, sid: str) -> None:
    if getattr(sig, "exit_style", None) == "equity_intraday_eod" and sid == "equity_gap_fade_bear_short":
        trade.__dict__["_pit_exit_mode"] = "equity_intraday_eod"


async def _pit_quant_runner__preload_quant_candle_series(
    self: "PointInTimeBacktestEngine", session: Any, eq_symbols: List[str], metals_symbols: List[str]
) -> None:
    """Preload chronological PriceOHLCV slices once into session.info for O(log N) bisect lookup."""
    if not hasattr(session, "info") or not isinstance(session.info, dict):
        return
    from monika.application.analysis.strategies.base_strategy import CandleDict

    series_cache: Dict[tuple[str, str], tuple[list[datetime], tuple[Any, ...]]] = session.info.setdefault(
        "candle_series_cache", {}
    )
    tf_targets: list[tuple[list[str], str]] = []
    d1_extra = (
        ["EURUSD", "GBPUSD", "AUDUSD", "USDCHF", "USDCAD", "NZDUSD"]
        if str((self.settings.get("trading") or {}).get("decision_mode") or "").strip().lower() == "hybrid"
        else []
    )
    d1_syms = list(dict.fromkeys([*eq_symbols, *metals_symbols, *d1_extra, "US500"]))
    tf_targets.append((d1_syms, "D1"))
    if metals_symbols:
        met_unique = list(dict.fromkeys(metals_symbols))
        tf_targets.append((met_unique, "M15"))
        tf_targets.append((met_unique, "H1"))
        tf_targets.append((met_unique, "H4"))

    bt_port = get_backtest_data_port(session)
    for sym_group, tf in tf_targets:
        for offset in range(0, len(sym_group), 200):
            chunk = sym_group[offset : offset + 200]
            raw_rows = (
                await bt_port.get_ohlcv_bars(chunk, tf, end_date=self.end_date, ascending=True)
                if bt_port is not None
                else []
            )
            grouped: Dict[str, tuple[list[datetime], list[Any]]] = {s: ([], []) for s in chunk}
            for row in raw_rows:
                bucket = grouped.setdefault(row["symbol"], ([], []))
                ts = row["timestamp"]
                ts_utc = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)
                bucket[0].append(ts_utc)
                bucket[1].append(
                    CandleDict(
                        {
                            "timestamp": ts_utc.isoformat(),
                            "open": float(row["open"]),
                            "high": float(row["high"]),
                            "low": float(row["low"]),
                            "close": float(row["close"]),
                            "volume": float(row.get("volume") or 0.0),
                        }
                    )
                )
            for sym_key, (ts_list, c_list) in grouped.items():
                series_cache[(sym_key, tf)] = (ts_list, tuple(c_list))
                if len(ts_list) >= 2:
                    from monika.application.backtest.price_series import CanonicalPriceLoader

                    loader = CanonicalPriceLoader(self.settings)
                    gap_count, gap_ratio = loader.count_gaps(ts_list, symbol=sym_key, timeframe=tf)
                    if gap_count > 0:
                        session.info.setdefault("price_series_gaps", {})[(sym_key, tf)] = (
                            gap_count,
                            round(gap_ratio, 4),
                        )


async def _pit_quant_runner_build_aligned_market_matrix(
    self: "PointInTimeBacktestEngine",
    session: Any,
    symbols: List[str],
    timeframe: str = "D1",
    limit_per_symbol: int = 1000,
    as_of: Optional[datetime] = None,
) -> Any:
    """Build a zero-lookahead AlignedMarketMatrix using MatrixAlignmentEngine + Rust alignment helpers."""
    from monika.application.backtest._rust_batch_helpers import align_multi_asset_bars_rust
    from monika.application.backtest.matrix_alignment import MatrixAlignmentEngine

    _ = align_multi_asset_bars_rust
    return await MatrixAlignmentEngine.load_and_align_from_db(
        session=session,
        symbols=symbols,
        timeframe=timeframe,
        limit_per_symbol=limit_per_symbol,
        as_of=as_of or self.end_date,
    )


def _pit_quant_runner__build_quant_checkpoints(
    self: "PointInTimeBacktestEngine", enabled_ids: set[str], include_ai_steps: bool
) -> List[tuple[datetime, bool, bool, bool]]:
    from datetime import date as _date
    from zoneinfo import ZoneInfo

    from monika.application.validation.data_validator import _is_nyse_holiday

    ny_tz = ZoneInfo("America/New_York")
    marks: Dict[datetime, list[bool]] = {}

    def _mark(dt: datetime, eq: bool = False, met: bool = False, ai: bool = False) -> None:
        if dt < self.start_date or dt > self.end_date:
            return
        flags = marks.setdefault(dt, [False, False, False])
        flags[0] = flags[0] or eq
        flags[1] = flags[1] or met
        flags[2] = flags[2] or ai

    cur_day: _date = self.start_date.date()
    end_day: _date = self.end_date.date()
    while cur_day <= end_day:
        is_weekday = cur_day.weekday() < 5
        if is_weekday:
            if (
                "connors_rsi2_equity" in enabled_ids
                or "index_ibs_pullback" in enabled_ids
                or "equity_intraday_gap_fade" in enabled_ids
                or "equity_gap_fade_bear_short" in enabled_ids
            ) and not _is_nyse_holiday(cur_day):
                eq_open = datetime(cur_day.year, cur_day.month, cur_day.day, 9, 35, tzinfo=ny_tz).astimezone(
                    timezone.utc
                )
                _mark(eq_open, eq=True)
            if "asia_brk_metals" in enabled_ids:
                for h in range(6, 12):
                    for m in (0, 15, 30, 45):
                        _mark(datetime(cur_day.year, cur_day.month, cur_day.day, h, m, tzinfo=timezone.utc), met=True)
            if "london_gold_breakout" in enabled_ids:
                for h in (6, 7, 8, 9):
                    _mark(datetime(cur_day.year, cur_day.month, cur_day.day, h, 0, tzinfo=timezone.utc), met=True)
            if enabled_ids - {
                "connors_rsi2_equity",
                "equity_intraday_gap_fade",
                "equity_gap_fade_bear_short",
                "index_ibs_pullback",
                "asia_brk_metals",
                "metals_donchian_trend",
                "crypto_donchian_h4",
                "crypto_asymmetric_trend",
                "fx_yield_carry_jpy",
                "cta_d1_trend",
                "london_gold_breakout",
            }:
                for h in range(24):
                    _mark(datetime(cur_day.year, cur_day.month, cur_day.day, h, 0, tzinfo=timezone.utc), met=True)
        # 24/7-capable trend engines run D1 00:00 UTC and H4 bars (non-24/7 symbols skip weekends below)
        if any(s in enabled_ids for s in ("cta_d1_trend", "fx_yield_carry_jpy", "crypto_asymmetric_trend")):
            _mark(datetime(cur_day.year, cur_day.month, cur_day.day, 0, 0, tzinfo=timezone.utc), met=True)
        if "metals_donchian_trend" in enabled_ids or "crypto_donchian_h4" in enabled_ids:
            for h in (0, 4, 8, 12, 16, 20):
                _mark(datetime(cur_day.year, cur_day.month, cur_day.day, h, 0, tzinfo=timezone.utc), met=True)
        cur_day += timedelta(days=1)

    if include_ai_steps:
        t_cur = self.start_date
        step_td = timedelta(hours=max(1, self.step_hours))
        while t_cur <= self.end_date:
            _mark(t_cur, ai=True)
            t_cur += step_td

    return [(dt, flags[0], flags[1], flags[2]) for dt, flags in sorted(marks.items(), key=lambda kv: kv[0])]


_US_EQ_LONG_SIDS: frozenset[str] = frozenset({"connors_rsi2_equity", "equity_intraday_gap_fade"})
_US_EQ_SHORT_SIDS: frozenset[str] = frozenset({"equity_gap_fade_bear_short"})


def _pit_group_of(sym_name: str, strat_id_name: str = "") -> str:
    from monika.domain.market.instrument_identity import is_equity_cfd_symbol

    s_up = sym_name.upper()
    if is_equity_cfd_symbol(s_up) or strat_id_name in (*_US_EQ_LONG_SIDS, *_US_EQ_SHORT_SIDS):
        return "US_EQUITIES"
    if s_up in ("US100", "US500", "US30", "USTEC") or strat_id_name == "index_ibs_pullback":
        return "INDICES"
    if s_up in ("XAUUSD", "XAGUSD", "XAUEUR", "XAUGBP", "XAGEUR") or strat_id_name in (
        "metals_donchian_trend",
        "asia_brk_metals",
        "london_gold_breakout",
    ):
        return "METALS"
    if s_up in ("BTCUSD", "ETHUSD", "SOLUSD") or strat_id_name in ("crypto_donchian_h4", "crypto_asymmetric_trend"):
        return "CRYPTO"
    if strat_id_name == "fx_yield_carry_jpy" or (s_up.endswith("JPY") and s_up != "USDJPY"):
        return "FX_CROSSES"
    if s_up == "USDJPY":
        return "USD_MAJORS"
    return "OTHER"


def _group_open_count(active_positions: Dict[str, Dict[str, Any]], grp: str) -> int:
    return sum(1 for v in active_positions.values() if _pit_group_of(v["symbol"], v["source_strategy_id"]) == grp)


def _group_cap_exceeded(active_positions: Dict[str, Dict[str, Any]], grp: str, caps_by_group: Dict[str, int]) -> bool:
    cap = caps_by_group.get(grp)
    return cap is not None and _group_open_count(active_positions, grp) >= cap


def _dedupe_equity_signals(
    ranked_signals: list[tuple[float, float, str, str, Any]],
    active_positions: Dict[str, Dict[str, Any]],
) -> list[tuple[float, float, str, str, Any]]:
    s1_open = {v["symbol"] for v in active_positions.values() if v.get("source_strategy_id") == "connors_rsi2_equity"}
    s1_batch = {sym for _, _, sym, sid, _ in ranked_signals if sid == "connors_rsi2_equity"}
    long_open = {v["symbol"] for v in active_positions.values() if v.get("source_strategy_id") in _US_EQ_LONG_SIDS}
    short_open = {v["symbol"] for v in active_positions.values() if v.get("source_strategy_id") in _US_EQ_SHORT_SIDS}
    long_batch = {sym for _, _, sym, sid, _ in ranked_signals if sid in _US_EQ_LONG_SIDS}
    short_batch = {sym for _, _, sym, sid, _ in ranked_signals if sid in _US_EQ_SHORT_SIDS}
    both_batch = long_batch & short_batch
    out: list[tuple[float, float, str, str, Any]] = []
    for item in ranked_signals:
        _, _, sym, sid, _ = item
        if sid == "equity_intraday_gap_fade" and sym in (s1_open | s1_batch):
            continue
        if sid in _US_EQ_LONG_SIDS and (sym in short_open or sym in both_batch):
            continue
        if sid in _US_EQ_SHORT_SIDS and (sym in long_open or sym in both_batch):
            continue
        out.append(item)
    return out


_HYBRID_RISK_DEFAULTS: Dict[str, Any] = {
    "quant_max_concurrent": 24,
    "ai_council_max_concurrent": 4,
    "quant_daily_new_entry_heat_pct": 6.5,
    "ai_daily_new_entry_heat_pct": 2.0,
    "quant_max_daily_trades": 30,
    "ai_max_daily_trades": 5,
    "max_single_trade_risk_pct": 1.85,
}


def _apply_hybrid_risk_defaults(eff_settings: Dict[str, Any], decision_mode: str) -> Dict[str, Any]:
    if decision_mode != "hybrid":
        return eff_settings
    trading = dict(eff_settings.get("trading") or {})
    risk = dict(trading.get("risk") or {})
    for key, val in _HYBRID_RISK_DEFAULTS.items():
        if risk.get(key) is None:
            risk[key] = val
    trading["decision_mode"] = "hybrid"
    trading["risk"] = risk
    return {**eff_settings, "trading": trading}


def _attach_sizing_identity(sizing: Any, sid: str, decision_source: str) -> None:
    meta = getattr(sizing, "metadata", None)
    if isinstance(meta, dict):
        meta["source_strategy_id"] = sid
        meta["decision_source"] = decision_source


def _check_quant_dual_track_admission(
    eff_settings: Dict[str, Any],
    decision_mode: str,
    active_positions: Dict[str, Dict[str, Any]],
    daily_budget: Dict[Any, tuple[int, float]],
    *,
    day_key: Any,
    symbol: str,
    sid: str,
    decision_source: str,
    risk_percent: float,
) -> bool:
    risk_cfg = (eff_settings.get("trading") or {}).get("risk") or {}
    ov_ok, _ = check_index_overlap_policy(
        list(active_positions.values()),
        symbol=symbol,
        source_strategy_id=sid,
        decision_source=decision_source,
        risk_cfg=risk_cfg,
    )
    if not ov_ok:
        return False
    if decision_mode != "hybrid":
        return True
    ok_conc, _ = check_hybrid_concurrent(
        eff_settings, active_positions.values(), source_strategy_id=sid, decision_source=decision_source
    )
    if not ok_conc:
        return False
    ok_single, _ = check_max_single_trade_risk_pct(risk_percent, eff_settings)
    if not ok_single:
        return False
    used_trades, used_heat = daily_budget.get(day_key, (0, 0.0))
    ok_trades, _ = evaluate_track_limit(risk_cfg, TRACK_QUANT, "trades", used_trades, 1)
    if not ok_trades:
        return False
    ok_heat, _ = evaluate_track_limit(risk_cfg, TRACK_QUANT, "heat", used_heat, risk_percent)
    return ok_heat


async def _pit_quant_runner__run_quant_profile_full_mode(self: "PointInTimeBacktestEngine", decision_mode: str) -> None:
    from monika.application.analysis.strategies import load_all_strategies
    from monika.application.analysis.strategies.base_strategy import QUARANTINED_STRATEGY_IDS
    from monika.application.analysis.strategies.registry import StrategyRegistry

    load_all_strategies()
    from monika.domain.market.instrument_identity import is_equity_cfd_symbol, resolve_instrument_identity

    eff_settings = self._effective_quant_settings()
    eff_trading = eff_settings.get("trading", {})
    raw_dm = (self.settings.get("trading") or {}).get("decision_mode")
    decision_mode = str(raw_dm or eff_trading.get("decision_mode") or decision_mode).strip().lower()
    eff_settings = _apply_hybrid_risk_defaults(eff_settings, decision_mode)
    eff_trading = eff_settings.get("trading", {})
    self._active_decision_mode = decision_mode
    if self._evaluator is not None:
        self._evaluator.settings = eff_settings
    risk_cfg = eff_trading.get("risk", {})
    strats_cfg = eff_trading.get("edge_strategy", {}).get("strategies", {})
    all_symbols = self._resolve_quant_universe(eff_settings)
    eq_symbols = [s for s in all_symbols if is_equity_cfd_symbol(s)]
    non_eq_symbols = [s for s in all_symbols if not is_equity_cfd_symbol(s)]
    ai_engine = str(eff_trading.get("ai_engine") or "").strip().lower()
    ai_symbols = (
        list(non_eq_symbols) if ai_engine == "macro_regime_council" else [s for s in non_eq_symbols if s != "US500"]
    )

    enabled_ids: set[str] = {
        sid
        for sid, scfg in strats_cfg.items()
        if isinstance(scfg, dict) and scfg.get("enabled", False) and sid not in QUARANTINED_STRATEGY_IDS
    }
    if self.strategies:
        allowed_sids = {s.lower() for s in self.strategies}
        enabled_ids = {s for s in enabled_ids if s.lower() in allowed_sids}

    strat_instances: Dict[str, Any] = {}
    for sid in sorted(enabled_ids):
        cls_obj = StrategyRegistry.get_strategy(sid)
        if cls_obj is not None:
            strat_instances[sid] = cls_obj(eff_settings)

    from monika.core.container import (
        resolve_shared_position_sizer,
        resolve_shared_risk_gate,
    )

    eff_sizer = resolve_shared_position_sizer(settings=eff_settings, mt5_client=None)
    enforce_gate = bool(eff_settings.get("backtest", {}).get("enforce_risk_gate", True))
    eff_gate = None
    if enforce_gate:
        try:
            eff_gate = resolve_shared_risk_gate(settings=eff_settings, mt5_client=None)
        except Exception:
            eff_gate = self.gate

    base_risk_pct = float(risk_cfg.get("risk_percent_per_trade") or eff_sizer.risk_percent)

    def _resolve_int_cap(raw_primary: Any, raw_fallback: Any, default: int) -> int:
        val = raw_primary if raw_primary is not None else raw_fallback
        return int(val) if val is not None else default

    group_limits = risk_cfg.get("group_position_limits") or {}
    caps_by_group: Dict[str, int] = {
        "US_EQUITIES": _resolve_int_cap(risk_cfg.get("us_equity_max_concurrent"), None, 14),
        "METALS": _resolve_int_cap(group_limits.get("METALS"), risk_cfg.get("metals_max_concurrent"), 3),
        "INDICES": _resolve_int_cap(group_limits.get("INDICES"), risk_cfg.get("index_ibs_max_concurrent"), 3),
        "CRYPTO": _resolve_int_cap(group_limits.get("CRYPTO"), risk_cfg.get("crypto_max_concurrent"), 2),
        "FX_CROSSES": _resolve_int_cap(group_limits.get("FX_CROSSES"), None, 4),
        "USD_MAJORS": _resolve_int_cap(group_limits.get("USD_MAJORS"), None, 3),
    }
    default_total = 24 if decision_mode == "hybrid" else 20
    total_cap = _resolve_int_cap(risk_cfg.get("max_concurrent_positions"), None, default_total)
    slot_weights = [float(w) for w in (risk_cfg.get("slot_decay_weights") or [])]
    group_decays = risk_cfg.get("group_slot_decay_weights") or {}
    vol_parity_map = risk_cfg.get("sleeve_vol_parity_multipliers") or {}
    metals_mult = float(risk_cfg.get("metals_risk_multiplier") or 1.15)
    _group_of = _pit_group_of

    checkpoints = self._build_quant_checkpoints(enabled_ids, include_ai_steps=(decision_mode == "hybrid"))
    active_positions: Dict[str, Dict[str, Any]] = {}
    quant_daily_budget: Dict[Any, tuple[int, float]] = {}
    self.__dict__["_pit_ai_daily_budget"] = {}

    async with self._open_session() as session:
        await self._preload_quant_candle_series(session, eq_symbols, non_eq_symbols)
        for current_time, run_eq, run_met, run_ai in checkpoints:
            self._settle_trades_up_to(current_time)
            # Drop expired active positions cleanly
            active_positions = {
                k: v
                for k, v in active_positions.items()
                if isinstance((exp := v.get("expiry")), datetime)
                and (exp.replace(tzinfo=timezone.utc) if exp.tzinfo is None else exp) > current_time
            }

            with clock.frozen_time(current_time):
                candidates: list[tuple[str, str]] = []
                if run_eq:
                    for eq_sid in ("connors_rsi2_equity", "equity_intraday_gap_fade", "equity_gap_fade_bear_short"):
                        if eq_sid in strat_instances:
                            for sym in eq_symbols:
                                candidates.append((eq_sid, sym))
                    if "index_ibs_pullback" in strat_instances:
                        ibs_obj = strat_instances["index_ibs_pullback"]
                        ibs_syms = (
                            ibs_obj._effective_symbols()
                            if hasattr(ibs_obj, "_effective_symbols")
                            else (getattr(ibs_obj, "applicable_symbols", None) or ())
                        )
                        for sym in non_eq_symbols:
                            if sym in ibs_syms:
                                candidates.append(("index_ibs_pullback", sym))
                if run_met:
                    is_weekend = current_time.weekday() >= 5
                    for sid, strat_obj in strat_instances.items():
                        if sid in (
                            "connors_rsi2_equity",
                            "equity_intraday_gap_fade",
                            "equity_gap_fade_bear_short",
                            "index_ibs_pullback",
                        ):
                            continue
                        if sid in ("cta_d1_trend", "fx_yield_carry_jpy", "crypto_asymmetric_trend") and (
                            current_time.hour != 0 or current_time.minute != 0
                        ):
                            continue
                        if sid in ("metals_donchian_trend", "crypto_donchian_h4") and (
                            current_time.minute != 0 or current_time.hour % 4 != 0
                        ):
                            continue
                        if sid == "london_gold_breakout" and (
                            current_time.minute != 0 or not (6 <= current_time.hour <= 9)
                        ):
                            continue
                        if sid == "asia_brk_metals" and not (6 <= current_time.hour <= 11):
                            continue
                        app_syms = (
                            strat_obj._effective_symbols()
                            if hasattr(strat_obj, "_effective_symbols")
                            else (getattr(strat_obj, "applicable_symbols", None) or ())
                        )
                        target_syms = [s for s in non_eq_symbols if s in app_syms] if app_syms else list(non_eq_symbols)
                        for sym in target_syms:
                            if is_weekend and not resolve_instrument_identity(sym).is_24_7:
                                continue
                            candidates.append((sid, sym))

                # Phase 1: Evaluate eligible signals and rank cross-sectionally before slot allocation
                ranked_signals: list[tuple[float, float, str, str, Any]] = []
                if len(active_positions) < total_cap:
                    for sid, symbol in candidates:
                        pos_key = f"{symbol}:{sid}"
                        if pos_key in active_positions:
                            continue
                        grp = _group_of(symbol, sid)
                        if _group_cap_exceeded(active_positions, grp, caps_by_group):
                            continue

                        strat_obj = strat_instances[sid]
                        if hasattr(strat_obj, "is_enabled") and not strat_obj.is_enabled(symbol):
                            continue

                        try:
                            sig = await strat_obj.evaluate(
                                session=session,
                                symbol=symbol,
                                settings=eff_settings,
                                as_of=current_time,
                            )
                        except Exception as eval_err:
                            logger.debug(f"[QuantFullMode] {sid}/{symbol} @ {current_time} eval error: {eval_err}")
                            continue

                        if not sig or not sig.valid or sig.direction not in ("buy", "sell"):
                            continue
                        if sig.stop_loss is None or sig.take_profit is None:
                            continue

                        compat_regimes = getattr(strat_obj, "compatible_regimes", None)
                        if compat_regimes and "ALL" not in compat_regimes:
                            try:
                                from monika.application.analysis.calculators.technical_regime_calculator import (
                                    classify_market_regime,
                                )

                                reg_info = await classify_market_regime(
                                    session, symbol, eff_settings, as_of=current_time
                                )
                                reg_name = str((reg_info or {}).get("regime") or "")
                                if reg_name:
                                    if isinstance(sig.meta, dict) and not sig.meta.get("regime"):
                                        sig.meta["regime"] = reg_name
                                    if hasattr(
                                        strat_obj, "is_regime_compatible"
                                    ) and not strat_obj.is_regime_compatible(reg_name):
                                        continue
                            except Exception as exc:
                                logger.debug("PIT quant strategy compatibility check skipped for %s: %s", symbol, exc)

                        sig_conf = float(sig.confidence or 0.0)
                        rank_score = float((sig.meta or {}).get("ranking_score", sig_conf))
                        ranked_signals.append((rank_score, sig_conf, symbol, sid, sig))

                ranked_signals.sort(key=lambda item: (get_priority_tier(item[3]), -item[0], -item[1], item[2], item[3]))
                deduped_signals = _dedupe_equity_signals(ranked_signals, active_positions)

                # Phase 2: Size, gate, and execute top-ranked signals within active slot limits
                for _, _, symbol, sid, sig in deduped_signals:
                    pos_key = f"{symbol}:{sid}"
                    if len(active_positions) >= total_cap:
                        break
                    grp = _group_of(symbol, sid)
                    if _group_cap_exceeded(active_positions, grp, caps_by_group):
                        continue

                    entry_price = float(sig.entry_price or 0.0)
                    if entry_price <= 0.0:
                        continue
                    stop_loss = float(sig.stop_loss)
                    take_profit = float(sig.take_profit)

                    grp_open = _group_open_count(active_positions, grp)
                    vp_mult = float(vol_parity_map.get(sid, metals_mult if grp == "METALS" else 1.0))
                    g_weights = group_decays.get(grp) or (slot_weights if sid == "connors_rsi2_equity" else [])
                    decay_w = float(g_weights[min(grp_open, len(g_weights) - 1)]) if g_weights else 1.0
                    slot_mult = vp_mult * decay_w

                    quant_decision_source = (
                        "quant_profile" if decision_mode == "quant_profile" else f"quant_{decision_mode}"
                    )
                    sizing = await eff_sizer.calculate_with_session(
                        session=session,
                        symbol=symbol,
                        direction=sig.direction,
                        entry_price=entry_price,
                        stop_loss=stop_loss,
                        take_profit=take_profit,
                        account_equity=self.equity,
                        risk_percent_override=base_risk_pct,
                        deterministic_quant=True,
                        slot_decay_multiplier=slot_mult,
                        enforce_risk_ceiling=True,
                        strategy_id=sid,
                        source_strategy_id=sid,
                        decision_source=quant_decision_source,
                        is_paper=True,
                        as_of=current_time,
                        is_backtest=True,
                    )
                    if not sizing.is_valid or sizing.recommended_lots <= 0:
                        continue
                    _attach_sizing_identity(sizing, sid, quant_decision_source)
                    day_key = current_time.date()
                    if not _check_quant_dual_track_admission(
                        eff_settings,
                        decision_mode,
                        active_positions,
                        quant_daily_budget,
                        day_key=day_key,
                        symbol=symbol,
                        sid=sid,
                        decision_source=quant_decision_source,
                        risk_percent=float(getattr(sizing, "risk_percent", 0.0) or 0.0),
                    ):
                        continue
                    if eff_gate is not None:
                        try:
                            from monika.core.risk.quant_scorecard import (
                                attach_quant_scorecard,
                                build_quant_scorecard,
                            )

                            sim_analysis = SimpleNamespace(
                                symbol=symbol,
                                decision=sig.direction,
                                confluence_score=int(max(10, round(float(sig.confidence or 0.75) * 12))),
                                confidence=float(sig.confidence or 0.75),
                                priced_in_score=3,
                                decision_source=quant_decision_source,
                                source_strategy_id=sid,
                                factor_family=getattr(sig, "factor_family", ""),
                                entry_price=entry_price,
                                stop_loss=stop_loss,
                                take_profit=take_profit,
                                meta=sig.meta,
                            )
                            scorecard = build_quant_scorecard(
                                strategy_id=sid,
                                direction=sig.direction,
                                confidence=float(sig.confidence or 0.75),
                                entry_price=entry_price,
                                stop_loss=stop_loss,
                                take_profit=take_profit,
                                regime=str((sig.meta or {}).get("regime") or "UNKNOWN"),
                                evidence_status=StrategyRegistry.get_tier(sid, symbol=symbol).value,
                            )
                            attach_quant_scorecard(sim_analysis, scorecard)
                            verdict = await evaluate_backtest_proposal(
                                eff_gate,
                                session=session,
                                symbol=symbol,
                                direction=sig.direction,
                                sizing=sizing,
                                account_equity=self.equity,
                                analysis=sim_analysis,
                                as_of=current_time,
                                simulated_positions=self._active_positions_snapshot(active_positions, current_time),
                                simulated_daily_pnl=self._get_daily_pnl_for_dt(current_time),
                                is_backtest=True,
                                is_paper=True,
                            )
                            if not verdict.approved:
                                logger.debug(
                                    f"RiskGate rejected quant backtest {sid}/{symbol}: {verdict.rejection_reasons}"
                                )
                                continue
                        except Exception as gate_err:
                            logger.warning(f"RiskGate check in quant backtest failed closed: {gate_err}")
                            continue

                    trade = BacktestTrade(
                        symbol=symbol,
                        direction=sig.direction,
                        entry_time=current_time,
                        entry_price=entry_price,
                        stop_loss=stop_loss,
                        take_profit=take_profit,
                        confidence=float(sig.confidence or 0.75) * 100.0,
                        confluence_score=int(max(10, round(float(sig.confidence or 0.75) * 12))),
                        rationale=sig.rationale or f"Quant strategy {sid}",
                        model_used=f"quant:{sid}",
                        source_strategy_id=sid,
                        decision_source=quant_decision_source,
                    )
                    trade.executed_lots = sizing.recommended_lots
                    _attach_pit_exit_override(trade, sig, sid)
                    max_h = (float(sig.max_hold_minutes) / 60.0) if sig.max_hold_minutes else 72.0
                    expiry_dt = current_time + timedelta(hours=max_h)
                    if self._evaluator is not None:
                        try:
                            outcome = await self._record_and_evaluate_trade(trade)
                            expiry_dt = outcome["exit_time"] or expiry_dt
                        except Exception as eval_err:
                            logger.debug(f"Inline quant trade evaluation error: {eval_err}")
                            self.trades.append(trade)
                    else:
                        self.trades.append(trade)

                    prev_t, prev_h = quant_daily_budget.get(day_key, (0, 0.0))
                    quant_daily_budget[day_key] = (
                        prev_t + 1,
                        prev_h + float(getattr(sizing, "risk_percent", 0.0) or 0.0),
                    )
                    active_positions[pos_key] = {
                        "symbol": symbol,
                        "direction": sig.direction,
                        "volume": float(sizing.recommended_lots or 0.1),
                        "entry_price": float(entry_price),
                        "sl": float(stop_loss),
                        "source_strategy_id": sid,
                        "decision_source": quant_decision_source,
                        "slot_decay_eligible": sid == "connors_rsi2_equity",
                        "expiry": expiry_dt,
                    }

                if run_ai and ai_symbols:
                    await self._run_ai_confluence_step(
                        session,
                        ai_symbols,
                        current_time,
                        active_positions,
                        eff_settings=eff_settings,
                        eff_sizer=eff_sizer,
                        eff_gate=eff_gate,
                    )

    logger.debug(
        f"Quant/Hybrid Full Mode ({decision_mode}) generated {len(self.trades)} trades across {len(all_symbols)} symbols."
    )
