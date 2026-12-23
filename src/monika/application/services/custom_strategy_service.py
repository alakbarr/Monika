# ==============================================================================
# File: application/services/custom_strategy_service.py
# ==============================================================================

"""Application service for Custom Strategy Lab CRUD, AST validation, AI drafting, and analytics."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Callable, Mapping, Optional, Sequence

from monika.application.backtest.custom_strategy_backtester import CustomStrategyBacktestRunner
from monika.application.backtest.indicator_catalog import list_indicator_catalog
from monika.application.backtest.visual_strategy_compiler import (
    compile_to_python,
    validate_visual_rules,
)
from monika.core.container import resolve_port
from monika.application.scheduler._sandbox_security import check_sandbox_ast_escapes
from monika.core.config.settings import load_all_config
from monika.domain.ports.service_market_store_port import ServiceBenchmarkStorePort

logger = logging.getLogger("TradingAgent.Application.CustomStrategyService")

_CODE_FENCE_RE = re.compile(r"```(?:python|json)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def _strip_code_fence(text: str) -> str:
    match = _CODE_FENCE_RE.search(text or "")
    return match.group(1).strip() if match else (text or "").strip()


def _fallback_draft_for_prompt(
    prompt: str, symbol: str, timeframe: str, mode: str
) -> tuple[str, dict[str, Any] | None, str]:
    p_low = (prompt or "").lower()
    if "smc" in p_low or "fvg" in p_low or "order block" in p_low or "bos" in p_low:
        visual = {
            "entry_logic": "ALL",
            "long_rules": [
                {
                    "id": "l1",
                    "left": {"indicator": "smc_bullish_bos", "params": {}},
                    "op": "==",
                    "right": {"type": "constant", "value": 1},
                },
                {
                    "id": "l2",
                    "left": {"indicator": "rsi", "params": {"period": 14}},
                    "op": "<",
                    "right": {"type": "constant", "value": 65},
                },
            ],
            "short_rules": [
                {
                    "id": "s1",
                    "left": {"indicator": "smc_bearish_bos", "params": {}},
                    "op": "==",
                    "right": {"type": "constant", "value": 1},
                },
                {
                    "id": "s2",
                    "left": {"indicator": "rsi", "params": {"period": 14}},
                    "op": ">",
                    "right": {"type": "constant", "value": 35},
                },
            ],
            "risk": {
                "sl_mode": "atr",
                "sl_atr_mult": 1.5,
                "tp_atr_mult": 3.0,
                "risk_per_trade_pct": 1.0,
                "max_holding_bars": 48,
                "cooldown_bars": 2,
            },
        }
        name = f"{symbol} SMC BOS Pullback"
    elif "bollinger" in p_low or "mean" in p_low or "reversion" in p_low:
        visual = {
            "entry_logic": "ALL",
            "long_rules": [
                {
                    "id": "l1",
                    "left": {"indicator": "close", "params": {}},
                    "op": "<",
                    "right": {"type": "indicator", "indicator": "bb_lower", "params": {"period": 20, "std_dev": 2.0}},
                },
                {
                    "id": "l2",
                    "left": {"indicator": "rsi", "params": {"period": 14}},
                    "op": "<",
                    "right": {"type": "constant", "value": 35},
                },
            ],
            "short_rules": [
                {
                    "id": "s1",
                    "left": {"indicator": "close", "params": {}},
                    "op": ">",
                    "right": {"type": "indicator", "indicator": "bb_upper", "params": {"period": 20, "std_dev": 2.0}},
                },
                {
                    "id": "s2",
                    "left": {"indicator": "rsi", "params": {"period": 14}},
                    "op": ">",
                    "right": {"type": "constant", "value": 65},
                },
            ],
            "risk": {
                "sl_mode": "atr",
                "sl_atr_mult": 1.5,
                "tp_atr_mult": 2.5,
                "risk_per_trade_pct": 1.0,
                "max_holding_bars": 36,
                "cooldown_bars": 2,
            },
        }
        name = f"{symbol} Bollinger + RSI Mean Reversion"
    else:
        visual = {
            "entry_logic": "ALL",
            "long_rules": [
                {
                    "id": "l1",
                    "left": {"indicator": "ema", "params": {"period": 21}},
                    "op": "crosses_above",
                    "right": {"type": "indicator", "indicator": "ema", "params": {"period": 50}},
                },
                {
                    "id": "l2",
                    "left": {"indicator": "rsi", "params": {"period": 14}},
                    "op": ">",
                    "right": {"type": "constant", "value": 52},
                },
            ],
            "short_rules": [
                {
                    "id": "s1",
                    "left": {"indicator": "ema", "params": {"period": 21}},
                    "op": "crosses_below",
                    "right": {"type": "indicator", "indicator": "ema", "params": {"period": 50}},
                },
                {
                    "id": "s2",
                    "left": {"indicator": "rsi", "params": {"period": 14}},
                    "op": "<",
                    "right": {"type": "constant", "value": 48},
                },
            ],
            "risk": {
                "sl_mode": "atr",
                "sl_atr_mult": 1.5,
                "tp_atr_mult": 3.0,
                "risk_per_trade_pct": 1.0,
                "max_holding_bars": 48,
                "cooldown_bars": 1,
            },
        }
        name = f"{symbol} {timeframe} EMA Cross + RSI"

    compiled = compile_to_python(visual)
    return name, (visual if mode == "visual" else visual), compiled


class CustomStrategyService:
    """Service layer for Strategy Backtest Lab operations."""

    @staticmethod
    def list_indicators() -> list[dict[str, Any]]:
        return list_indicator_catalog()

    @staticmethod
    async def list_strategies(
        *,
        active_only: bool = False,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> list[dict[str, Any]]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        return await store.list_custom_strategies(active_only=active_only, tx_opener=session_getter)

    @staticmethod
    async def get_strategy(
        strategy_id: str,
        *,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Optional[dict[str, Any]]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        return await store.get_custom_strategy(strategy_id, tx_opener=session_getter)

    @staticmethod
    def validate_strategy_spec(
        *,
        mode: str,
        visual_rules: Optional[Mapping[str, Any]] = None,
        python_code: Optional[str] = None,
    ) -> tuple[bool, Optional[str], Optional[str]]:
        clean_mode = (mode or "visual").strip().lower()
        if clean_mode == "visual":
            if not isinstance(visual_rules, Mapping):
                return False, "visual_rules JSON object is required in visual mode", None
            ok, err = validate_visual_rules(visual_rules)
            if not ok:
                return False, err, None
            compiled = compile_to_python(visual_rules)
            sec_ok, sec_err = check_sandbox_ast_escapes(compiled, strict_custom=True)
            if not sec_ok:
                return False, f"Compiled strategy failed sandbox validation: {sec_err}", None
            return True, None, compiled

        if clean_mode == "python":
            code = str(python_code or "")
            ok, err = check_sandbox_ast_escapes(code, strict_custom=True)
            return ok, (None if ok else err), (code if ok else None)

        return False, f"Unsupported mode '{mode}'", None

    @classmethod
    async def _enforce_custom_indicator_gate(
        cls,
        payload: Mapping[str, Any],
        *,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Optional[str]:
        refs: list[str] = []
        raw_ids = payload.get("custom_indicator_ids")
        if isinstance(raw_ids, Sequence) and not isinstance(raw_ids, (str, bytes)):
            refs.extend(str(r) for r in raw_ids if str(r).strip())
        vr = payload.get("visual_rules")
        if isinstance(vr, Mapping):
            vr_ids = vr.get("custom_indicator_ids")
            if isinstance(vr_ids, Sequence) and not isinstance(vr_ids, (str, bytes)):
                refs.extend(str(r) for r in vr_ids if str(r).strip())
        if not refs:
            return None
        from monika.application.services.custom_indicator_service import CustomIndicatorService

        try:
            await CustomIndicatorService.assert_indicators_strategy_eligible(refs, session_getter=session_getter)
        except ValueError as exc:
            return str(exc)
        return None

    @classmethod
    async def create_strategy(
        cls,
        payload: Mapping[str, Any],
        *,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> dict[str, Any]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        mode = str(payload.get("mode") or "visual").strip().lower()
        ok, err, compiled = cls.validate_strategy_spec(
            mode=mode,
            visual_rules=payload.get("visual_rules"),
            python_code=payload.get("python_code"),
        )
        if ok:
            ind_err = await cls._enforce_custom_indicator_gate(payload, session_getter=session_getter)
            if ind_err is not None:
                ok, err = False, ind_err
        enriched = dict(payload)
        enriched["mode"] = mode
        enriched["symbol"] = str(payload.get("symbol") or "XAUUSD").upper()
        enriched["timeframe"] = str(payload.get("timeframe") or "H1").upper()
        enriched["compiled_code"] = compiled
        enriched["last_validation_status"] = "valid" if ok else "invalid"
        enriched["last_validation_error"] = err
        return await store.create_custom_strategy(enriched, tx_opener=session_getter)

    @classmethod
    async def update_strategy(
        cls,
        strategy_id: str,
        payload: Mapping[str, Any],
        *,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Optional[dict[str, Any]]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        mode = str(payload.get("mode") or "visual").strip().lower()
        ok, err, compiled = cls.validate_strategy_spec(
            mode=mode,
            visual_rules=payload.get("visual_rules"),
            python_code=payload.get("python_code"),
        )
        if ok:
            ind_err = await cls._enforce_custom_indicator_gate(payload, session_getter=session_getter)
            if ind_err is not None:
                ok, err = False, ind_err
        enriched = dict(payload)
        enriched["mode"] = mode
        enriched["symbol"] = str(payload.get("symbol") or "XAUUSD").upper()
        enriched["timeframe"] = str(payload.get("timeframe") or "H1").upper()
        enriched["compiled_code"] = compiled
        enriched["last_validation_status"] = "valid" if ok else "invalid"
        enriched["last_validation_error"] = err
        return await store.update_custom_strategy(strategy_id, enriched, tx_opener=session_getter)

    @staticmethod
    async def delete_strategy(
        strategy_id: str,
        *,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> bool:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        return await store.delete_custom_strategy(strategy_id, tx_opener=session_getter)

    @staticmethod
    async def draft_with_ai(
        *,
        prompt: str,
        symbol: str,
        timeframe: str,
        mode: str = "python",
    ) -> dict[str, Any]:
        eff_symbol = symbol.upper().strip()
        eff_tf = timeframe.upper().strip()
        eff_mode = "visual" if mode == "visual" else "python"
        name, visual_rules, code = _fallback_draft_for_prompt(prompt, eff_symbol, eff_tf, eff_mode)
        model_used = "deterministic_template"

        try:
            from monika.application.services.agent_runtime_service import AgentRuntimeFacade

            settings = load_all_config()
            client = AgentRuntimeFacade.resolve_llm_client("strategy_discovery", settings)
            if client is not None and eff_mode == "python":
                sys_prompt = (
                    "Generate a pure synchronous causal Python strategy function `def evaluate(bars, indicators):` "
                    "for trading. Use only basic math/numpy operations without any imports, IO, eval, getattr, or async. "
                    "Return a dict {'direction': 'buy'|'sell', 'stop_loss': float, 'take_profit': float, 'confidence': float, 'rationale': str} or None. "
                    "Output ONLY Python code."
                )
                async with asyncio.timeout(20.0):
                    raw = await client.generate(
                        f"Symbol={eff_symbol}, Timeframe={eff_tf}. Strategy request: {prompt}",
                        system=sys_prompt,
                        temperature=0.2,
                        max_tokens=1200,
                    )
                if raw:
                    cand = _strip_code_fence(str(raw))
                    ok_ast, _ = check_sandbox_ast_escapes(cand, strict_custom=True)
                    if ok_ast:
                        code = cand
                        model_used = str(
                            getattr(client, "model_name", None)
                            or getattr(client, "model", None)
                            or "strategy_discovery"
                        )
            elif client is not None and eff_mode == "visual":
                sys_prompt = (
                    "Generate valid Monika Visual Strategy JSON with keys: "
                    "entry_logic ('ALL'|'ANY'), long_rules ([{indicator, op, value}]), "
                    "short_rules ([{indicator, op, value}]), and risk ({sl_atr_mult >= 1.0, tp_atr_mult >= 1.5*sl_atr_mult}). "
                    "Enforce R:R >= 1.50 and strictly causal indicators (no lookahead). Output ONLY valid JSON."
                )
                async with asyncio.timeout(20.0):
                    raw_json = await client.generate_json(
                        f"Symbol={eff_symbol}, Timeframe={eff_tf}. Strategy request: {prompt}",
                        system=sys_prompt,
                    )
                if isinstance(raw_json, dict) and validate_visual_rules(raw_json)[0]:
                    visual_rules = raw_json
                    code = compile_to_python(raw_json)
                    model_used = str(
                        getattr(client, "model_name", None) or getattr(client, "model", None) or "strategy_discovery"
                    )
        except Exception as exc:
            logger.debug("AI strategy draft fell back to causal template: %s", exc)

        if eff_mode == "visual" and visual_rules is not None:
            ok, err = validate_visual_rules(visual_rules)
            code = compile_to_python(visual_rules) if ok else code
        else:
            ok, err = check_sandbox_ast_escapes(code, strict_custom=True)

        return {
            "mode": eff_mode,
            "name": name,
            "description": f"Drafted from prompt: {prompt[:180]}",
            "symbol": eff_symbol,
            "timeframe": eff_tf,
            "visual_rules": visual_rules if eff_mode == "visual" else None,
            "python_code": code,
            "valid": ok,
            "validation_error": None if ok else err,
            "model_used": model_used,
        }

    @staticmethod
    async def run_custom_backtest(
        *,
        strategy_id: str,
        days: int = 90,
        initial_equity: float = 10000.0,
        symbol_override: Optional[str] = None,
        timeframe_override: Optional[str] = None,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> int:
        return await CustomStrategyBacktestRunner.run(
            strategy_id=strategy_id,
            days=days,
            initial_equity=initial_equity,
            symbol_override=symbol_override,
            timeframe_override=timeframe_override,
            session_getter=session_getter,
        )

    @staticmethod
    async def get_run_analytics(
        run_id: int,
        *,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Optional[dict[str, Any]]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        details = await store.get_backtest_run_details(run_id=run_id, limit=1, offset=0, tx_opener=session_getter)
        run_raw = details.get("run") if details else None
        if not isinstance(run_raw, Mapping):
            return None
        eq_raw = run_raw.get("equity_curve")
        mc_raw = run_raw.get("monte_carlo")
        pbo_raw = run_raw.get("cscv_pbo")
        ts_raw = run_raw.get("tearsheet")
        return {
            "run_id": int(run_id),
            "custom_strategy_id": run_raw.get("custom_strategy_id"),
            "custom_strategy_name": run_raw.get("custom_strategy_name"),
            "symbol": run_raw.get("symbol"),
            "timeframe": run_raw.get("timeframe"),
            "equity_curve": list(eq_raw) if isinstance(eq_raw, Sequence) else [],
            "monte_carlo": dict(mc_raw) if isinstance(mc_raw, Mapping) else {},
            "cscv_pbo": dict(pbo_raw) if isinstance(pbo_raw, Mapping) else {},
            "tearsheet": dict(ts_raw) if isinstance(ts_raw, Mapping) else {},
        }


__all__ = ["CustomStrategyService"]
