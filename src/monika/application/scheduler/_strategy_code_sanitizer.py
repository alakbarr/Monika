"""Strategy code extraction, prompt formatting, and pre-write lint/format helpers."""

import asyncio
import logging
import re
import subprocess
import sys
from typing import Any, Optional

logger = logging.getLogger("TradingAgent.StrategySynthesisScheduler")


def extract_code_from_response(content: str, class_name: str) -> str:
    """
    Robustly extracts strategy Python code from LLM response.
    Handles single or multi-block markdown fences, combining split class definitions
    and evaluate implementations if emitted across separate blocks.
    """
    matches = [m.strip() for m in re.findall(r"```(?:python)?\s*(.*?)(?:```|$)", content, re.DOTALL) if m.strip()]
    if not matches:
        if "```" in content:
            parts = content.split("```")
            return parts[1].strip() if len(parts) > 1 else content.strip()
        return content.strip()

    if len(matches) == 1:
        return matches[0]

    for b in matches:
        if (f"class {class_name}" in b or "class " in b) and any(
            k in b for k in ("def evaluate", "async def evaluate", "calculate_signals", "generate_signals")
        ):
            return b

    class_block = next((b for b in matches if f"class {class_name}" in b or "(EdgeStrategy" in b), None)
    if class_block:
        if not any(
            k in class_block for k in ("def evaluate", "async def evaluate", "calculate_signals", "generate_signals")
        ):
            method_blocks = [b for b in matches if b != class_block and ("def " in b or "async def " in b)]
            if method_blocks:
                return class_block + "\n\n" + "\n\n".join(method_blocks)
        return class_block

    return "\n\n".join(matches)


def build_synthesis_prompt(symbol: str, class_name: str, raw_id: str, concept: str, market_context_str: str) -> str:
    """Build the strict LLM strategy synthesis prompt."""
    return (
        "You are an elite institutional quantitative trading engineer. Write a Python EdgeStrategy subclass conforming to the following specification.\n\n"
        "STRICT SKELETON (Class attributes, constructor, and evaluate() must strictly match):\n"
        "```python\n"
        "from monika.application.analysis.strategies.base_strategy import EdgeStrategy, EdgeSignal\n"
        "from sqlalchemy.ext.asyncio import AsyncSession\n"
        "from typing import Optional, Dict, Any, List\n"
        "import math, numpy as np, pandas as pd, datetime, logging, decimal\n\n"
        f"class {class_name}(EdgeStrategy):\n"
        f'    strategy_id: str = "{raw_id}"\n'
        f'    applicable_symbols: set = {{"{symbol}"}}\n'
        '    compatible_regimes: set = {"TREND", "STRONG_TREND", "RANGE", "WEAK_TREND", "VOLATILE_CHOP"}\n'
        "    factor_family: str = \"trend\"  # choose from 'trend', 'momentum', 'reversal', 'breakout', 'volatility'\n\n"
        "    def __init__(self, settings: Optional[Dict[str, Any]] = None, *args, **kwargs) -> None:\n"
        "        super().__init__(settings or {}, *args, **kwargs)\n"
        "        # Define hyperparameters using self.param('name', default)\n\n"
        "    async def evaluate(self, session: AsyncSession, symbol: str, settings: Dict[str, Any], as_of: Optional[datetime] = None) -> EdgeSignal:\n"
        "        try:\n"
        "            candles = await self.get_historical_candles(session=session, symbol=symbol, timeframe='H1', limit=100, as_of=as_of, closed_only=True)\n"
        "            if not candles or len(candles) < 30:\n"
        "                return EdgeSignal(strategy_id=self.strategy_id, symbol=symbol, direction=None, valid=False, confidence=0.0, rationale='Insufficient candle history')\n"
        "            # Compute causal indicators (no .bfill(), no center=True) and unpack sl, tp = self.build_bracket(entry_price=entry, direction='buy', atr=atr, symbol=symbol)  # returns (sl, tp) tuple, NOT dict\n"
        "            # Return EdgeSignal with directional entry, valid=True, confidence, stop_loss, and take_profit\n"
        "            return EdgeSignal(\n"
        "                strategy_id=self.strategy_id,\n"
        "                symbol=symbol,\n"
        '                direction="buy",  # "buy", "sell", or None\n'
        "                valid=True,\n"
        "                confidence=0.80,\n"
        "                stop_loss=1.0500,\n"
        "                take_profit=1.0650,\n"
        "                factor_family=self.factor_family,\n"
        '                rationale="Signal thesis rationale",\n'
        '                tags=["trend", "momentum"],\n'
        "            )\n"
        "        except Exception as e:\n"
        '            return EdgeSignal(strategy_id=self.strategy_id, symbol=symbol, direction=None, valid=False, confidence=0.0, rationale=f"Calculation error: {e}", tags=["error"])\n'
        "```\n\n"
        "STRICT SECURITY & QUANT RULES:\n"
        "- ONLY use the allowed imports shown in the skeleton above.\n"
        "- DO NOT import any other modules (do NOT import app, core, os, sys, subprocess, requests, edge_engine, trading_system).\n"
        "- DO NOT use dynamic getattr(), setattr(), delattr(), eval(), or exec(). Access attributes directly with dot notation (e.g. candle.close) or dict .get().\n"
        "- CANDLE ACCESS: get_historical_candles() returns a list of dictionaries (CandleDict). Directly use pd.DataFrame(candles) or candle['close']. NEVER use dunder attributes like .__dict__ or .__class__.\n"
        "- PANDAS COMPATIBILITY: NEVER use .fillna(method='ffill') or .fillna(method='bfill') as the 'method' parameter is removed in pandas 2.1+. Always use .ffill() and .bfill() directly.\n"
        "- NUMERICAL STABILITY: Always sanitize NaNs/Infs using scalar targets e.g. .replace([np.inf, -np.inf], np.nan).ffill().bfill().fillna(0.0) or min_periods=1 in rolling. NEVER pass a Series, DataFrame, or method call as the replacement value to .replace([np.inf, -np.inf], ...).\n"
        "- MANDATORY METHOD: You MUST implement 'async def evaluate(self, session: AsyncSession, symbol: str, settings: Dict[str, Any]) -> EdgeSignal:' directly inside the target strategy class. The method name MUST BE EXACTLY 'evaluate'. Never omit, misname, or place it outside the class.\n"
        "- EDGESIGNAL SCHEMA: Always pass direction='buy'|'sell'|None (NEVER action=...) and tags=[...] (NEVER tag=...). Only use valid EdgeSignal fields shown in the skeleton.\n"
        "- BRACKET HELPER: self.build_bracket(entry_price=..., direction=..., atr=..., symbol=symbol) uses entry_price= (NEVER entry=) and returns a 2-tuple (sl, tp) — always unpack 'sl, tp = self.build_bracket(...)', NEVER call .get() on the result.\n"
        "- RISK CONTROL: When emitting a trade signal, calculate dynamic ATR-based or structural stop_loss and take_profit (e.g. 1.2-1.5x ATR for SL, 2.4-3.5x ATR for TP). Never leave them unspecified.\n"
        "- ERROR RESILIENCE: Wrap indicator calculations inside evaluate() in try-except blocks and return EdgeSignal(..., valid=False, rationale=f'Calculation error: {e}', tags=['error']) if an unexpected exception occurs.\n"
        "- VARIABLE COMPLETENESS: Every indicator or price variable used in conditions MUST be explicitly defined and assigned locally before being referenced.\n"
        "- TOKEN COMPLETION: Ensure the full class definition and evaluate() method are completely closed and return an EdgeSignal. Never truncate the response.\n"
        "- Return pure python code inside ```python ``` blocks only, no extra commentary.\n\n"
        "[SYNTHESIS TARGET SPECIFICATION & DYNAMIC METADATA]:\n"
        f"Target Trading Symbol: {symbol}\n"
        f"Class Name: {class_name}\n"
        f'strategy_id: "{raw_id}"\n'
        f'applicable_symbols: {{"{symbol}"}}\n'
        f"Trading Concept: {concept}\n"
        f"{market_context_str}"
    )


async def format_and_write_strategy_code(
    scheduler: Any,
    strategy_id: str,
    code_str: str,
    file_path: Any,
) -> bool:
    """Format, lint-check, and atomically write synthesized strategy code to disk."""
    try:
        formatted_code = code_str
        try:
            res = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "-m", "ruff", "format", "-"],
                input=code_str,
                text=True,
                capture_output=True,
                timeout=5,
            )
            if res.returncode == 0 and res.stdout:
                formatted_code = res.stdout
        except Exception as fe:
            logger.debug(f"[StrategySynthesis] Ruff formatting skipped for {strategy_id}: {fe}")

        lint_ok, lint_err = await asyncio.to_thread(scheduler._lint_check_code, formatted_code)
        if not lint_ok:
            logger.error(f"[StrategySynthesis] Pre-write lint verification failed for {strategy_id}: {lint_err}")
            return False

        from monika.core.paths import atomic_write_text

        scheduler.SYNTHESIZED_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_text(file_path, formatted_code, encoding="utf-8")
        return True
    except Exception as e:
        logger.warning(f"[StrategySynthesis] Failed writing code to disk: {e}")
        return False
