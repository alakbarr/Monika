"""Analysis strategies package with explicit lazy registry loading."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("TradingAgent.StrategiesInit")

_LOAD_LOCK = threading.RLock()
_STRATEGIES_LOADED = False
_LOADING_STRATEGIES = False
_BUILTIN_STRATEGY_CLASSES: list[Any] = []


def is_loading_strategies() -> bool:
    """Return True while built-in strategy modules are actively being imported."""
    return _LOADING_STRATEGIES


def _import_strategy_module(name: str, loader: Callable[[], object]) -> None:
    try:
        loader()
    except Exception as exc:
        logger.debug(f"{name} not loaded: {exc}")


def _load_gap_fade() -> None:
    import monika.application.analysis.strategies.gap_fade as _m

    _ = _m


def _load_tsm_momentum() -> None:
    import monika.application.analysis.strategies.tsm_momentum as _m

    _ = _m


def _load_liquidity_sweep_edge() -> None:
    import monika.application.analysis.strategies.liquidity_sweep_edge as _m

    _ = _m


def _load_xau_trend_engine() -> None:
    import monika.application.analysis.strategies.xau_trend_engine as _m

    _ = _m


def _load_btc_donchian_breakout() -> None:
    import monika.application.analysis.strategies.btc_donchian_breakout as _m

    _ = _m


def _load_xti_pairs_readiness() -> None:
    import monika.application.analysis.strategies.xti_pairs_readiness as _m

    _ = _m


def _load_tri_convergent_alpha() -> None:
    import monika.application.analysis.strategies.tri_convergent_alpha as _m

    _ = _m


def _load_smc_fvg() -> None:
    import monika.application.analysis.strategies.smc_fvg as _m

    _ = _m


def _load_bb_volume_profile() -> None:
    import monika.application.analysis.strategies.bb_volume_profile as _m

    _ = _m


def _load_asian_range_fade() -> None:
    import monika.application.analysis.strategies.asian_range_fade as _m

    _ = _m


def _load_smt_divergence() -> None:
    import monika.application.analysis.strategies.smt_divergence as _m

    _ = _m


def _load_tokyo_sweep() -> None:
    import monika.application.analysis.strategies.tokyo_sweep as _m

    _ = _m


def _load_vwap_reversion() -> None:
    import monika.application.analysis.strategies.vwap_reversion as _m

    _ = _m


def _load_bollinger_reversion() -> None:
    import monika.application.analysis.strategies.bollinger_reversion as _m

    _ = _m


def _load_usdjpy_atr_exhaustion() -> None:
    import monika.application.analysis.strategies.usdjpy_atr_exhaustion as _m

    _ = _m


def _load_xtiusd_atr_exhaustion() -> None:
    import monika.application.analysis.strategies.xtiusd_atr_exhaustion as _m

    _ = _m


def _load_xauusd_atr_exhaustion() -> None:
    import monika.application.analysis.strategies.xauusd_atr_exhaustion as _m

    _ = _m


def _load_btcusd_dynamic_donchian() -> None:
    import monika.application.analysis.strategies.btcusd_dynamic_donchian as _m

    _ = _m


def _load_gbpusd_trend_breakout() -> None:
    import monika.application.analysis.strategies.gbpusd_trend_breakout as _m

    _ = _m


def _load_london_trend_breakout() -> None:
    import monika.application.analysis.strategies.london_trend_breakout as _m

    _ = _m


def _load_london_gold_breakout() -> None:
    import monika.application.analysis.strategies.london_gold_breakout as _m

    _ = _m


def _load_crude_london_breakout() -> None:
    import monika.application.analysis.strategies.crude_london_breakout as _m

    _ = _m


def _load_btc_us_momentum() -> None:
    import monika.application.analysis.strategies.btc_us_momentum as _m

    _ = _m


def _load_tokyo_range_fade() -> None:
    import monika.application.analysis.strategies.tokyo_range_fade as _m

    _ = _m


def _load_connors_rsi2_equity() -> None:
    import monika.application.analysis.strategies.connors_rsi2_equity as _m

    _ = _m


def _load_asia_brk_metals() -> None:
    import monika.application.analysis.strategies.asia_brk_metals as _m

    _ = _m


def _load_metals_donchian_trend() -> None:
    import monika.application.analysis.strategies.metals_donchian_trend as _m

    _ = _m


def _load_cta_d1_trend() -> None:
    import monika.application.analysis.strategies.cta_d1_trend as _m

    _ = _m


def _load_index_ibs_pullback() -> None:
    import monika.application.analysis.strategies.index_ibs_pullback as _m

    _ = _m


def _load_crypto_donchian_h4() -> None:
    import monika.application.analysis.strategies.crypto_donchian_h4 as _m

    _ = _m


def _load_equity_intraday_gap_fade() -> None:
    import monika.application.analysis.strategies.equity_intraday_gap_fade as _m

    _ = _m


def _load_equity_gap_fade_bear_short() -> None:
    import monika.application.analysis.strategies.equity_gap_fade_bear_short as _m

    _ = _m


def _load_fx_yield_carry_jpy() -> None:
    import monika.application.analysis.strategies.fx_yield_carry_jpy as _m

    _ = _m


def _load_crypto_asymmetric_trend() -> None:
    import monika.application.analysis.strategies.crypto_asymmetric_trend as _m

    _ = _m


_BUILTIN_LOADERS: tuple[tuple[str, Callable[[], None]], ...] = (
    ("gap_fade", _load_gap_fade),
    ("tsm_momentum", _load_tsm_momentum),
    ("liquidity_sweep_edge", _load_liquidity_sweep_edge),
    ("xau_trend_engine", _load_xau_trend_engine),
    ("btc_donchian_breakout", _load_btc_donchian_breakout),
    ("xti_pairs_readiness", _load_xti_pairs_readiness),
    ("tri_convergent_alpha", _load_tri_convergent_alpha),
    ("smc_fvg", _load_smc_fvg),
    ("bb_volume_profile", _load_bb_volume_profile),
    ("asian_range_fade", _load_asian_range_fade),
    ("smt_divergence", _load_smt_divergence),
    ("tokyo_sweep", _load_tokyo_sweep),
    ("vwap_reversion", _load_vwap_reversion),
    ("bollinger_reversion", _load_bollinger_reversion),
    ("usdjpy_atr_exhaustion", _load_usdjpy_atr_exhaustion),
    ("xtiusd_atr_exhaustion", _load_xtiusd_atr_exhaustion),
    ("xauusd_atr_exhaustion", _load_xauusd_atr_exhaustion),
    ("btcusd_dynamic_donchian", _load_btcusd_dynamic_donchian),
    ("gbpusd_trend_breakout", _load_gbpusd_trend_breakout),
    ("london_trend_breakout", _load_london_trend_breakout),
    ("london_gold_breakout", _load_london_gold_breakout),
    ("crude_london_breakout", _load_crude_london_breakout),
    ("btc_us_momentum", _load_btc_us_momentum),
    ("tokyo_range_fade", _load_tokyo_range_fade),
    ("connors_rsi2_equity", _load_connors_rsi2_equity),
    ("asia_brk_metals", _load_asia_brk_metals),
    ("metals_donchian_trend", _load_metals_donchian_trend),
    ("cta_d1_trend", _load_cta_d1_trend),
    ("index_ibs_pullback", _load_index_ibs_pullback),
    ("crypto_donchian_h4", _load_crypto_donchian_h4),
    ("crypto_asymmetric_trend", _load_crypto_asymmetric_trend),
    ("equity_intraday_gap_fade", _load_equity_intraday_gap_fade),
    ("equity_gap_fade_bear_short", _load_equity_gap_fade_bear_short),
    ("fx_yield_carry_jpy", _load_fx_yield_carry_jpy),
)


def load_all_strategies(*, force: bool = False) -> None:
    """Eagerly import and register all built-in quantitative strategies once per process."""
    global _STRATEGIES_LOADED, _LOADING_STRATEGIES

    from monika.application.analysis.strategies.registry import StrategyRegistry

    with _LOAD_LOCK:
        if _LOADING_STRATEGIES:
            return
        if _STRATEGIES_LOADED and not force:
            if _BUILTIN_STRATEGY_CLASSES and len(StrategyRegistry._registry) < len(_BUILTIN_STRATEGY_CLASSES):
                for strat_cls in _BUILTIN_STRATEGY_CLASSES:
                    StrategyRegistry._registry.setdefault(strat_cls.strategy_id, strat_cls)
            return

        _LOADING_STRATEGIES = True
        try:
            for name, loader in _BUILTIN_LOADERS:
                _import_strategy_module(name, loader)
            _BUILTIN_STRATEGY_CLASSES[:] = list(StrategyRegistry._registry.values())
            _STRATEGIES_LOADED = True
            try:
                StrategyRegistry.log_summary()
            except Exception as exc:
                logger.debug(f"StrategyRegistry summary not logged: {exc}")
        finally:
            _LOADING_STRATEGIES = False


__all__ = ["is_loading_strategies", "load_all_strategies"]
