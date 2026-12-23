import asyncio
from collections.abc import Mapping
import copy
import inspect
import json
import logging
import math
import time
from pathlib import Path
from typing import Any, Optional, Type

from monika.application.analysis.strategies.base_strategy import (
    QUARANTINED_STRATEGY_IDS,
    EdgeSignal,
    EdgeStrategy,
    StrategyTier,
)
from monika.core.paths import get_runtime_strategies_dir, get_static_strategies_dir
from monika.domain.ports.analysis_repository import get_analysis_data_port

logger = logging.getLogger("TradingAgent.StrategyRegistry")


class _LazyRuntimeStrategiesDir:
    """Resolve runtime strategies directory lazily without creating directories at import time."""

    def __get__(self, instance: Any, owner: Any = None) -> Path:
        return get_runtime_strategies_dir()


class StrategyRegistry:
    _registry: dict[str, Type[EdgeStrategy]] = {}
    _dynamic_params: dict[str, dict] = {}
    _dynamic_symbol_params: dict[tuple[str, str], dict] = {}
    _blacklisted_ids: set[str] = set()
    QUARANTINED_STRATEGY_IDS: set[str] = set(QUARANTINED_STRATEGY_IDS)
    _last_load_time: float = 0.0
    _load_interval: float = 60.0
    MAX_SYNTHESIZED_PER_SYMBOL: int = 5
    SYNTHESIZED_DIR: Any = _LazyRuntimeStrategiesDir()
    _tier_cache: dict[str | tuple[str, Optional[str]], tuple[float, StrategyTier]] = {}
    _tier_cache_ttl: float = 60.0
    _instance_cache: dict[Any, Any] = {}

    @classmethod
    def invalidate_tier_cache(cls, strategy_id: Optional[str] = None) -> None:
        """Invalidate strategy tier cache for one strategy or all strategies."""
        cls._instance_cache.clear()
        if strategy_id:
            cls._tier_cache.pop(strategy_id, None)
            for k in [k for k in list(cls._tier_cache.keys()) if isinstance(k, tuple) and k[0] == strategy_id]:
                cls._tier_cache.pop(k, None)
        else:
            cls._tier_cache.clear()

    @classmethod
    def get_tier(
        cls, strategy_id: str, symbol: Optional[str] = None, *, is_paper: Optional[bool] = None
    ) -> StrategyTier:
        return cls._resolve_tier(strategy_id, symbol=symbol, is_paper=is_paper)

    @classmethod
    def _resolve_tier(
        cls, strategy_id: str, symbol: Optional[str] = None, *, is_paper: Optional[bool] = None
    ) -> StrategyTier:
        if strategy_id in cls.QUARANTINED_STRATEGY_IDS:
            return StrategyTier.QUARANTINED
        try:
            from monika.domain.ports import get_default_evidence_store
            from monika.application.analysis.strategies.decay_monitor import (
                get_strategy_decay_monitor,
                safe_call_decay,
            )

            decay_mon = get_strategy_decay_monitor()
            if safe_call_decay(decay_mon.is_monitored, strategy_id, is_paper=is_paper) and not safe_call_decay(
                decay_mon.is_tradeable, strategy_id, is_paper=is_paper
            ):
                return StrategyTier.QUARANTINED

            evidence_store = get_default_evidence_store()
            if evidence_store is None:
                return StrategyTier.EXPERIMENTAL
            try:
                eligible, reason = evidence_store.is_strategy_eligible_to_trade(strategy_id, symbol=symbol)
            except TypeError:
                eligible, reason = evidence_store.is_strategy_eligible_to_trade(strategy_id)
            if eligible:
                if safe_call_decay(decay_mon.is_monitored, strategy_id, is_paper=is_paper) and not safe_call_decay(
                    decay_mon.is_live_ready, strategy_id, is_paper=is_paper
                ):
                    logger.debug(f"[StrategyRegistry] {strategy_id} has evidence but pending paper incubation")
                    return StrategyTier.EXPERIMENTAL
                return StrategyTier.VALIDATED
            logger.debug(f"[StrategyRegistry] {strategy_id} ({symbol or '*'}) remains experimental: {reason}")
        except Exception as exc:
            logger.warning(f"[StrategyRegistry] Evidence lookup failed for {strategy_id}: {exc}")
        return StrategyTier.EXPERIMENTAL

    @classmethod
    def register(cls, strategy_cls: Type[EdgeStrategy], overwrite: bool = True) -> Type[EdgeStrategy]:
        if strategy_cls.strategy_id in cls._registry and not overwrite:
            raise ValueError(f"Duplicate strategy_id: {strategy_cls.strategy_id}")
        cls._registry[strategy_cls.strategy_id] = strategy_cls
        logger.debug(f"[StrategyRegistry] Registered strategy: {strategy_cls.strategy_id}")
        return strategy_cls

    @classmethod
    def _ensure_loaded(cls, *, force: bool = False) -> None:
        if force or not cls._registry:
            from monika.core.container import get_runtime_hook

            hook = get_runtime_hook("ensure_strategies_loaded")
            if callable(hook):
                hook()

    @classmethod
    def get_strategy_counts(cls) -> tuple[int, dict[str, int]]:
        """Returns total registered count and count per instrument."""
        cls._ensure_loaded()
        counts: dict[str, int] = {}
        for strat_cls in cls._registry.values():
            symbols = getattr(strat_cls, "applicable_symbols", set())
            if isinstance(symbols, (set, list, tuple)) and symbols:
                for sym in symbols:
                    sym_upper = str(sym).upper()
                    counts[sym_upper] = counts.get(sym_upper, 0) + 1
            else:
                strat_id = getattr(strat_cls, "strategy_id", "")
                parts = strat_id.split("_")
                if len(parts) >= 3 and parts[0] == "alpha":
                    sym_upper = parts[1].upper()
                    counts[sym_upper] = counts.get(sym_upper, 0) + 1
                else:
                    counts["GLOBAL"] = counts.get("GLOBAL", 0) + 1
        sorted_counts = dict(sorted(counts.items(), key=lambda x: (-x[1], x[0])))
        return len(cls._registry), sorted_counts

    @classmethod
    def log_summary(cls) -> None:
        """Logs concise summary of registered strategies: total and per instrument."""
        cls._ensure_loaded()
        total, counts = cls.get_strategy_counts()
        if total == 0:
            logger.info("[StrategyRegistry] Registered strategies: 0")
            return
        details = ", ".join(f"{k}: {v}" for k, v in counts.items())
        logger.info(f"[StrategyRegistry] Registered {total} strategies total across instruments: {details}")

    @classmethod
    def get_strategy(cls, strategy_id: str) -> Optional[Type[EdgeStrategy]]:
        cls._ensure_loaded()
        if strategy_id not in cls._registry:
            cls._ensure_loaded(force=True)
        return cls._registry.get(strategy_id)

    @classmethod
    def get(cls, strategy_id: str) -> Optional[Type[EdgeStrategy]]:
        cls._ensure_loaded()
        if strategy_id not in cls._registry:
            cls._ensure_loaded(force=True)
        return cls._registry.get(strategy_id)

    @classmethod
    def list_strategies(cls) -> list[str]:
        cls._ensure_loaded()
        return list(cls._registry.keys())

    @classmethod
    def list_all(cls) -> list[str]:
        """Return all registered strategy IDs, lazily loading built-in strategies when empty."""
        return cls.list_strategies()

    @classmethod
    def _validate_dynamic_params(cls, parameters: dict) -> dict:
        """Validates parameter boundaries before dynamic override injection."""
        protected_methods = {
            "evaluate",
            "is_enabled",
            "is_regime_compatible",
            "get_historical_candles",
            "derive_atr_brackets",
            "build_bracket",
            "set_parameters",
        }
        valid: dict[str, Any] = {}
        for k, v in parameters.items():
            k_str = str(k).strip()
            if not k_str or k_str.startswith("_") or k_str in protected_methods:
                logger.warning(f"[StrategyRegistry] Discarded protected/private param key '{k_str}'")
                continue
            # Guard against boolean trap: bool is subclass of int in Python
            if isinstance(v, bool):
                valid[k_str] = v
                continue
            if isinstance(v, (int, float)):
                if math.isnan(v) or math.isinf(v):
                    logger.warning(f"[StrategyRegistry] Discarded invalid param '{k_str}'={v} (NaN/Inf)")
                    continue
                k_lower = k_str.lower()
                if any(k_lower.endswith(s) for s in ("_period", "_window", "_lookback", "_length", "_bars")) and v <= 0:
                    logger.warning(f"[StrategyRegistry] Discarded non-positive period '{k_str}'={v}")
                    continue
                if any(k_lower.endswith(s) for s in ("_mult", "_multiplier", "_threshold", "_std")) and v < 0:
                    logger.warning(f"[StrategyRegistry] Discarded negative multiplier '{k_str}'={v}")
                    continue
            valid[k_str] = v
        return valid

    @classmethod
    def _apply_dynamic_params_to_strategy(cls, strat: Any, dyn_params: dict) -> None:
        """Applies dynamic parameter overrides to both strat.cfg and instance attributes."""
        if not dyn_params:
            return
        strat.cfg = dict(getattr(strat, "cfg", {}))
        strat.cfg.update(dyn_params)
        for k, v in dyn_params.items():
            if hasattr(strat, k) and not callable(getattr(strat, k)):
                try:
                    setattr(strat, k, v)
                except Exception as attr_err:
                    logger.debug(f"[StrategyRegistry] Failed setting attribute {k} on strategy: {attr_err}")
        if hasattr(strat, "set_parameters") and callable(getattr(strat, "set_parameters")):
            try:
                strat.set_parameters(dyn_params)
            except Exception as set_err:
                logger.debug(f"[StrategyRegistry] set_parameters hook failed: {set_err}")

    @classmethod
    def hot_reload(cls, strategy_id: str, parameters: dict, symbol: Optional[str] = None) -> None:
        """Hot-reloads dynamic parameter overrides for a specific strategy into active memory."""
        if not isinstance(parameters, dict):
            return
        sanitized = cls._validate_dynamic_params(parameters)
        if not sanitized:
            return
        if symbol:
            cls._dynamic_symbol_params.setdefault((strategy_id, symbol.upper()), {}).update(sanitized)
        cls._dynamic_params.setdefault(strategy_id, {}).update(sanitized)
        target = f"'{strategy_id}' on {symbol.upper()}" if symbol else f"'{strategy_id}'"
        logger.info(f"[StrategyRegistry] Hot-reloaded dynamic parameters for {target}: {sanitized}")

    @classmethod
    async def _call_load_dynamic_parameters(
        cls,
        session: Any,
        settings: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, dict]:
        """Forward settings to load_dynamic_parameters unless patched with a legacy 1-arg test callable."""
        params = inspect.signature(cls.load_dynamic_parameters).parameters
        if "settings" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return await cls.load_dynamic_parameters(session, settings=settings)
        return await cls.load_dynamic_parameters(session)

    @classmethod
    async def load_dynamic_parameters(
        cls,
        session: Any,
        settings: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, dict]:
        """
        Loads dynamic strategy parameters and promoted candidate alpha parameters
        directly from PostgreSQL SystemConfig into active registry memory.
        Also loads and compiles synthesized strategies if not yet registered.
        """
        try:
            from monika.core.primitives import clock

            now_clk = clock.now()
            port = get_analysis_data_port(session)

            # 1. Load direct strategy parameter overrides (key: strategy_params_<strat_id> or strategy_params_<strat_id>_<sym>)
            rows_params = (
                await port.list_system_configs_by_prefix("strategy_params_", as_of=now_clk) if port is not None else []
            )
            for r in rows_params:
                r_key = r.get("key")
                r_val = r.get("value")
                if not r_key or not r_val:
                    continue
                raw_key = str(r_key).replace("strategy_params_", "")
                sym = None
                strat_id = raw_key
                parts = raw_key.rsplit("_", 1)
                if len(parts) == 2:
                    sym_cand = parts[1].strip()
                    clean_sym = sym_cand.lstrip("#").replace(".", "")
                    if (
                        1 <= len(clean_sym) <= 12
                        and clean_sym.isalnum()
                        and any(ch.isalpha() for ch in clean_sym)
                        and clean_sym == clean_sym.upper()
                    ):
                        strat_id = parts[0]
                        sym = sym_cand

                try:
                    p_data = json.loads(str(r_val))
                    if isinstance(p_data, dict):
                        cls.hot_reload(strat_id, p_data, symbol=sym)
                except Exception as parse_err:
                    logger.debug(f"[StrategyRegistry] Failed parsing params for {raw_key}: {parse_err}")

            # 2. Load promoted candidate alpha proposals with PAPER_ACTIVE or ACCEPTED status
            rows_alphas = (
                await port.list_system_configs_by_prefix("candidate_alpha_", as_of=now_clk) if port is not None else []
            )
            for r in rows_alphas:
                r_val = r.get("value")
                if not r_val:
                    continue
                try:
                    prop_data = json.loads(str(r_val))
                    status = prop_data.get("status", "")
                    if status in ("PAPER_ACTIVE", "ACCEPTED", "DEPLOYED"):
                        hyp = prop_data.get("hypothesis", {})
                        strat_type = hyp.get("strategy_type", "")
                        sym = hyp.get("symbol", "")
                        params = hyp.get("parameters", {})
                        if strat_type and params:
                            cls.hot_reload(strat_type, params, symbol=sym or None)
                except Exception as prop_err:
                    logger.debug(f"[StrategyRegistry] Failed loading candidate alpha proposal: {prop_err}")

            # 3. Load StrategyDecayMonitor state first to evaluate live operational health
            decay_mon = None
            try:
                from monika.application.analysis.strategies.decay_monitor import get_strategy_decay_monitor

                decay_mon = get_strategy_decay_monitor()
                await decay_mon.load_from_db(session)
            except Exception as decay_err:
                logger.debug(f"[StrategyRegistry] Early decay monitor load non-fatal: {decay_err}")

            # 4. Load registered synthesized strategies with per-instrument dynamic health quota limit
            if port is None:
                return dict(cls._dynamic_params)
            rows_synths = await port.list_system_configs_by_prefix("synthesized_strategy_", as_of=now_clk)
            loaded_synths_count = 0
            symbol_active_synths: dict[str, int] = {}

            # Sort candidate rows by dynamic health status and Sharpe ratio descending
            parsed_synths = []
            for r in rows_synths:
                r_val = r.get("value")
                if not r_val:
                    continue
                try:
                    s_data = json.loads(str(r_val))
                    s_id = s_data.get("strategy_id", "")
                    health_status = "HEALTHY"
                    if decay_mon and s_id:
                        h = decay_mon.get_health(s_id)
                        health_status = getattr(h.state, "value", "healthy").upper()

                    # Penalize degraded and ignore disabled from quota priority
                    health_score = 100.0
                    if health_status in ("DISABLED", "HALTED", "REJECTED"):
                        health_score = -1000.0
                    elif health_status == "DEGRADED":
                        health_score = -50.0
                    elif health_status == "INCUBATING":
                        health_score = 50.0

                    base_sharpe = float(s_data.get("sharpe_ratio", 0.0) or 0.0)
                    total_rank = health_score + base_sharpe
                    parsed_synths.append((total_rank, health_status, s_data))
                except Exception as exc:
                    logger.debug("Skipping unparseable synthesized strategy entry: %s", exc)
                    continue
            parsed_synths.sort(key=lambda x: x[0], reverse=True)

            for _, h_stat, s_data in parsed_synths:
                try:
                    s_id = s_data.get("strategy_id")
                    sym = str(s_data.get("symbol", "")).upper()
                    if not s_id or s_id in cls._registry or s_id in cls._blacklisted_ids:
                        continue

                    # Guard: do not resurrect quarantined strategies
                    from monika.core.paths import get_quarantine_dir, get_repo_root, is_packaged_runtime

                    quarantine_file = get_quarantine_dir() / f"{s_id}.py"
                    legacy_quarantine = (
                        get_repo_root() / "archive" / "strategies" / "quarantine" / f"{s_id}.py"
                        if not is_packaged_runtime()
                        else quarantine_file
                    )
                    if quarantine_file.exists() or legacy_quarantine.exists() or s_data.get("is_quarantined", False):
                        logger.debug(f"[StrategyRegistry] Skipping {s_id}: strategy is quarantined.")
                        continue

                    # Skip strategies permanently disabled by decay monitor
                    if h_stat in ("DISABLED", "HALTED", "REJECTED"):
                        logger.debug(f"[StrategyRegistry] Skipping {s_id}: decay status is {h_stat}")
                        continue

                    if sym and symbol_active_synths.get(sym, 0) >= cls.MAX_SYNTHESIZED_PER_SYMBOL:
                        logger.debug(
                            f"[StrategyRegistry] Quota reached for {sym} ({cls.MAX_SYNTHESIZED_PER_SYMBOL}), skipping {s_id}"
                        )
                        continue

                    py_code = s_data.get("python_code")
                    cls_name = s_data.get("class_name")
                    if s_id and py_code and cls_name:
                        # Reject stub templates and mock strategies with hardcoded static signals
                        is_stub = (
                            s_id.lower().startswith("mock")
                            or cls_name.lower().startswith("mock")
                            or (
                                ('direction="buy"' in py_code or "direction='buy'" in py_code)
                                and ("confidence=0.8" in py_code)
                            )
                        )
                        if is_stub:
                            cls._blacklisted_ids.add(s_id)
                            logger.info(
                                f"[StrategyRegistry] Skipping and purging blacklisted stub/mock strategy: {s_id}"
                            )
                            try:
                                await port.delete_system_config(f"synthesized_strategy_{s_id}")
                                if hasattr(session, "commit"):
                                    res_com = session.commit()
                                    if inspect.isawaitable(res_com):
                                        await res_com
                            except Exception as purge_err:
                                logger.debug(f"[StrategyRegistry] Failed purging stub {s_id} from DB: {purge_err}")
                            continue
                        from monika.core.container import invoke_runtime_hook

                        StrategySynthesisScheduler = invoke_runtime_hook("get_strategy_synthesis_scheduler_cls")

                        synth_sched = StrategySynthesisScheduler({})
                        loaded_cls = await asyncio.to_thread(synth_sched.compile_strategy_class, py_code, cls_name)
                        if loaded_cls:
                            cls.register(loaded_cls, overwrite=True)
                            loaded_synths_count += 1
                            if sym:
                                symbol_active_synths[sym] = symbol_active_synths.get(sym, 0) + 1
                        else:
                            # Self-healing fallback: Check if a valid version exists on disk
                            disk_path = cls.SYNTHESIZED_DIR / f"{s_id}.py"
                            if not disk_path.exists():
                                static_p = get_static_strategies_dir() / f"{s_id}.py"
                                if static_p.exists():
                                    disk_path = static_p
                            healed = False
                            if disk_path.exists():
                                try:
                                    disk_code = await asyncio.to_thread(disk_path.read_text, encoding="utf-8")
                                    disk_cls = await asyncio.to_thread(
                                        synth_sched.compile_strategy_class, disk_code, cls_name
                                    )
                                    if disk_cls:
                                        cls.register(disk_cls, overwrite=True)
                                        loaded_synths_count += 1
                                        if sym:
                                            symbol_active_synths[sym] = symbol_active_synths.get(sym, 0) + 1
                                        healed = True
                                        logger.info(
                                            f"[StrategyRegistry] Self-healed strategy '{s_id}' from disk version."
                                        )
                                        s_data["python_code"] = disk_code
                                        await port.set_system_config(f"synthesized_strategy_{s_id}", json.dumps(s_data))
                                        if hasattr(session, "commit"):
                                            res_c = session.commit()
                                            if inspect.isawaitable(res_c):
                                                await res_c
                                except Exception as heal_err:
                                    logger.debug(
                                        f"[StrategyRegistry] Disk self-healing attempt failed for {s_id}: {heal_err}"
                                    )
                            if not healed:
                                cls._blacklisted_ids.add(s_id)
                                logger.warning(
                                    f"[StrategyRegistry] Quarantined corrupted synthesized strategy '{s_id}': compilation failed."
                                )
                except Exception as synth_err:
                    logger.debug(f"[StrategyRegistry] Failed restoring synthesized strategy: {synth_err}")

            if loaded_synths_count > 0:
                cls.log_summary()

            from monika.application.analysis.strategies.custom_adapter import load_custom_strategies_into_registry

            await load_custom_strategies_into_registry(session, settings=settings)

        except Exception as e:
            logger.warning(f"[StrategyRegistry] load_dynamic_parameters non-fatal error: {e}")

        return dict(cls._dynamic_params)

    @classmethod
    async def evaluate_all(
        cls,
        session,
        symbol: str,
        settings: dict,
        force_reload: bool = False,
        current_regime: Optional[str] = None,
        as_of: Optional[Any] = None,
    ) -> list[EdgeSignal]:
        # Optionally load or sync dynamic params if session is available (throttled to avoid DB storms)
        if session and hasattr(session, "execute"):
            now_ts = time.time()
            if force_reload or (now_ts - cls._last_load_time >= cls._load_interval):
                try:
                    await cls._call_load_dynamic_parameters(session, settings=settings)
                    cls._last_load_time = now_ts
                except Exception as e:
                    logger.debug(f"[StrategyRegistry] dynamic param check during evaluate_all non-fatal: {e}")

        cls._ensure_loaded()
        out = []
        for strat_cls in list(cls._registry.values()):
            strat_name = getattr(strat_cls, "strategy_id", getattr(strat_cls, "__name__", "unknown"))
            try:
                base_strat = cls._instance_cache.get(strat_cls)
                if base_strat is None:
                    # Resilient instantiation hierarchy (positional -> kwargs -> no-args)
                    if callable(strat_cls):
                        try:
                            base_strat = strat_cls(settings)
                        except TypeError:
                            try:
                                base_strat = strat_cls(**(settings if isinstance(settings, dict) else {}))
                            except TypeError:
                                base_strat = strat_cls()
                    else:
                        base_strat = strat_cls
                    if base_strat is not None:
                        cls._instance_cache[strat_cls] = base_strat

                if base_strat is None:
                    continue

                # Isolate per-symbol / per-cycle evaluation copy so dynamic overrides never leak across symbols
                strat = copy.deepcopy(base_strat)
                strat.settings = settings if isinstance(settings, dict) else getattr(base_strat, "settings", {})
                strat_id = getattr(strat, "strategy_id", None) or strat_name
                strat.cfg = EdgeStrategy.resolve_strategy_cfg(strat.settings, strat_id)

                from monika.application.analysis.strategies.pretrade_gate import TOXIC_PAIRS, TOXIC_STRATEGIES

                if (
                    strat_id in cls.QUARANTINED_STRATEGY_IDS
                    or strat_id in cls._blacklisted_ids
                    or strat_id in TOXIC_STRATEGIES
                    or (strat_id, symbol.upper()) in TOXIC_PAIRS
                ):
                    logger.debug(f"[{strat_name}] Suppressed: Quarantined due to empirical negative expectancy.")
                    continue

                # Apply dynamic parameter overrides from DB SystemConfig / hot-reload
                dyn_p = dict(cls._dynamic_params.get(strat_id, {}))
                sym_key = (strat_id, symbol.upper())
                if sym_key in cls._dynamic_symbol_params:
                    dyn_p.update(cls._dynamic_symbol_params[sym_key])
                if dyn_p:
                    cls._apply_dynamic_params_to_strategy(strat, dyn_p)

                if not strat.is_enabled(symbol):
                    continue

                # Regime compatibility check
                if current_regime and hasattr(strat, "is_regime_compatible"):
                    if not strat.is_regime_compatible(current_regime):
                        logger.debug(f"[{strat_name}] Suppressed: incompatible with current regime '{current_regime}'")
                        continue

                from monika.application.analysis.strategies.decay_monitor import (
                    get_strategy_decay_monitor,
                    safe_call_decay,
                )
                from monika.core.config.trading_mode import resolve_trading_mode

                is_paper = resolve_trading_mode(strat.settings).is_paper
                decay_mon = get_strategy_decay_monitor()
                if not safe_call_decay(decay_mon.is_tradeable, strat_id, is_paper=is_paper):
                    peeked = safe_call_decay(decay_mon.peek_health, strat_id, is_paper=is_paper)
                    state_label = peeked.state.value if peeked is not None else "unmonitored"
                    logger.debug(f"[{strat_name}] Suppressed by StrategyDecayMonitor (state={state_label})")
                    continue

                try:
                    sig_params = inspect.signature(strat.evaluate).parameters
                    eval_kwargs = {}
                    if "as_of" in sig_params:
                        eval_kwargs["as_of"] = as_of
                    if "current_regime" in sig_params:
                        eval_kwargs["current_regime"] = current_regime
                    sig = await strat.evaluate(session, symbol, settings, **eval_kwargs)
                except TypeError:
                    sig = await strat.evaluate(session, symbol, settings)
                if sig is not None and not isinstance(sig, EdgeSignal):
                    logger.warning(
                        f"[{strat_name}] evaluate returned non-EdgeSignal ({type(sig)}) for {symbol}, discarding"
                    )
                    continue
                if sig and sig.valid:
                    # Guard against static uncalculated synthesized stub signals and mocks
                    if strat_id.lower().startswith("mock") or getattr(sig, "strategy_id", "").lower().startswith(
                        "mock"
                    ):
                        logger.warning(f"[{strat_name}] Discarding mock strategy signal for {symbol}")
                        continue
                    if "synthesized_alpha" in getattr(sig, "tags", []) and sig.confidence in (0.8, 0.82):
                        logger.warning(f"[{strat_name}] Discarding unvalidated stub synthesized signal for {symbol}")
                        continue
                    if getattr(sig, "factor_family", None) is None or sig.factor_family == "trend":
                        sig.factor_family = getattr(strat, "factor_family", "trend")

                    # Robust ATR bracket injection for valid signals lacking numeric SL/TP
                    if sig.valid and (sig.stop_loss is None or sig.entry_price is None):
                        try:
                            if hasattr(strat, "get_historical_candles"):
                                candles = await strat.get_historical_candles(session, symbol, "H1", 20, as_of=as_of)
                                if candles:
                                    current_price = float(candles[-1].close)
                                    if sig.entry_price is None or sig.entry_price <= 0:
                                        sig.entry_price = current_price
                                    if sig.stop_loss is None and sig.direction:
                                        sl, tp = EdgeStrategy.derive_atr_brackets(
                                            entry_price=sig.entry_price,
                                            candles=candles,
                                            direction=sig.direction,
                                        )
                                        sig.stop_loss = sl
                                        if sig.take_profit is None:
                                            sig.take_profit = tp
                        except Exception as sl_err:
                            logger.debug(f"[{strat_name}] Dynamic ATR SL/TP injection non-fatal: {sl_err}")

                    # Tier assignment & execution geometry validation
                    tier = cls.get_tier(strat_id, symbol=symbol)
                    sig.meta["strategy_tier"] = tier.value
                    if tier == StrategyTier.EXPERIMENTAL:
                        sig.meta["is_incubating"] = True
                        sig.meta["is_experimental"] = True

                    sig.meta["is_executable"] = sig.is_executable(min_rr=1.0)
                    out.append(sig)
            except Exception as e:
                logger.warning(f"[{strat_name}] evaluate_all failed for {symbol}: {e}")
                if "sqlalchemy" in type(e).__module__ and hasattr(session, "rollback"):
                    try:
                        rb = session.rollback()
                        if inspect.isawaitable(rb):
                            await rb
                    except Exception as rb_err:
                        logger.debug(f"[{strat_name}] rollback after failure (non-fatal): {rb_err}")
        return out

    @classmethod
    async def evaluate_strategy(
        cls,
        strategy_id: str,
        session,
        symbol: str,
        settings: dict,
        force_reload: bool = False,
        current_regime: Optional[str] = None,
        as_of: Optional[Any] = None,
    ) -> Optional[EdgeSignal]:
        """Evaluate a single specific strategy by its strategy_id."""
        strat_cls = cls.get_strategy(strategy_id)
        if not strat_cls:
            logger.warning(f"[StrategyRegistry] Strategy '{strategy_id}' not found in registry.")
            return None

        if strategy_id in cls.QUARANTINED_STRATEGY_IDS or strategy_id in cls._blacklisted_ids:
            logger.debug(
                f"[StrategyRegistry] Suppressed: Strategy '{strategy_id}' is quarantined due to empirical negative expectancy."
            )
            return None

        from monika.application.analysis.strategies.decay_monitor import (
            get_strategy_decay_monitor,
            safe_call_decay,
        )
        from monika.core.config.trading_mode import resolve_trading_mode

        is_paper = resolve_trading_mode(settings).is_paper
        decay_mon = get_strategy_decay_monitor()
        if not safe_call_decay(decay_mon.is_tradeable, strategy_id, is_paper=is_paper):
            logger.debug(
                f"[StrategyRegistry] Suppressed by StrategyDecayMonitor: Strategy '{strategy_id}' is not tradeable."
            )
            return None

        if session and hasattr(session, "execute"):
            now_ts = time.time()
            if force_reload or (now_ts - cls._last_load_time >= cls._load_interval):
                try:
                    await cls._call_load_dynamic_parameters(session, settings=settings)
                    cls._last_load_time = now_ts
                except Exception as e:
                    logger.debug(f"[StrategyRegistry] dynamic param check non-fatal: {e}")

        strat = None
        if callable(strat_cls):
            try:
                strat = strat_cls(settings)
            except TypeError:
                try:
                    strat = strat_cls(**(settings if isinstance(settings, dict) else {}))
                except TypeError:
                    strat = strat_cls()
        else:
            strat = copy.copy(strat_cls)
            if hasattr(strat, "settings"):
                strat.settings = settings or {}
                if hasattr(strat, "cfg"):
                    strat.cfg = EdgeStrategy.resolve_strategy_cfg(strat.settings, strategy_id)

        if strat is None:
            return None

        dyn_params = dict(cls._dynamic_params.get(strategy_id, {}))
        sym_key = (strategy_id, symbol.upper())
        if sym_key in cls._dynamic_symbol_params:
            dyn_params.update(cls._dynamic_symbol_params[sym_key])
        if dyn_params:
            cls._apply_dynamic_params_to_strategy(strat, dyn_params)

        if current_regime and hasattr(strat, "is_regime_compatible"):
            if not strat.is_regime_compatible(current_regime):
                return None

        try:
            sig_params = inspect.signature(strat.evaluate).parameters
            kwargs = {}
            if "current_regime" in sig_params:
                kwargs["current_regime"] = current_regime
            if "as_of" in sig_params:
                kwargs["as_of"] = as_of
            res = getattr(strat, "evaluate")(session, symbol, settings, **kwargs)
        except ValueError, TypeError:
            res = strat.evaluate(session, symbol, settings)
        if inspect.isawaitable(res):
            res = await res
        if res and isinstance(res, EdgeSignal) and res.valid and (res.stop_loss is None or res.entry_price is None):
            try:
                if hasattr(strat, "get_historical_candles"):
                    candles = await strat.get_historical_candles(session, symbol, "H1", 20, as_of=as_of)
                    if candles:
                        current_price = float(candles[-1].close)
                        if res.entry_price is None or res.entry_price <= 0:
                            res.entry_price = current_price
                        if res.stop_loss is None and res.direction:
                            sl, tp = EdgeStrategy.derive_atr_brackets(
                                entry_price=res.entry_price,
                                candles=candles,
                                direction=res.direction,
                            )
                            res.stop_loss = sl
                            if res.take_profit is None:
                                res.take_profit = tp
            except Exception as sl_err:
                logger.debug(f"[StrategyRegistry] Dynamic ATR SL/TP injection non-fatal: {sl_err}")
        return res


STRATEGY_REGISTRY = StrategyRegistry._registry
QUARANTINED_STRATEGY_IDS = StrategyRegistry.QUARANTINED_STRATEGY_IDS
# Deprecated compatibility alias; promotion is evidence-store driven.
PROMOTED_EMPIRICAL_STRATEGIES: set[str] = set()

from monika.application.governance.run_manifest import register_strategy_names_provider

register_strategy_names_provider(lambda: sorted(StrategyRegistry.list_strategies()))
