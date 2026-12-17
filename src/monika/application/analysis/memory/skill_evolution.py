from pathlib import Path

"""
Autonomous Micro-Playbook Compiler.

Evaluates post-trade reflections and execution records from DecisionMemory:
1. Clusters trade reflections by (symbol, regime).
2. Calculates empirical win rate, profit factor, and winning streaks per cluster.
3. Automatically synthesizes and promotes condition-specific micro-playbooks when
   performance criteria are satisfied (>= 3 consecutive wins OR >= 65% win rate on >= 5 trades).
4. Emits structured playbooks to `skills/trading/playbooks/{symbol}_{regime}.md`.

Transforms passive reflections into active procedural memory.
"""

import asyncio
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.memory.playbook_ledger import PlaybookLedger, get_playbook_async_lock
from monika.application.analysis.memory.playbook_linter import PlaybookLinter
from monika.application.skills.loader import invalidate_cache
from monika.core.paths import get_runtime_playbooks_dir
from monika.domain.ports.memory_store_port import get_memory_store_port

logger = logging.getLogger("TradingAgent.SkillEvolution")

_INITIAL_PLAYBOOKS_DIR = Path("data/runtime_skills/playbooks")
PLAYBOOKS_DIR = _INITIAL_PLAYBOOKS_DIR


def _resolve_playbooks_dir() -> Path:
    if PLAYBOOKS_DIR != _INITIAL_PLAYBOOKS_DIR:
        return PLAYBOOKS_DIR
    return get_runtime_playbooks_dir()


class MicroPlaybookCompiler:
    """Compiles empirical trade reflections into executable micro-playbooks."""

    _default_settings: dict = {}

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}
        MicroPlaybookCompiler._default_settings = self.settings

    @classmethod
    def ensure_playbooks_dir(cls) -> Path:
        """Ensures playbooks directory exists."""
        pb_dir = _resolve_playbooks_dir()
        pb_dir.mkdir(parents=True, exist_ok=True)
        return pb_dir

    @classmethod
    async def evaluate_and_compile(
        cls,
        session: Any,
        settings: Optional[dict] = None,
        min_sample_size: int = 5,
        min_win_rate: float = 0.65,
        min_consecutive_wins: int = 3,
    ) -> List[Dict[str, Any]]:
        """
        Scans DecisionReflection and PaperTradeRecord to compile qualifying micro-playbooks.

        Returns:
            List of compiled playbook metadata dicts.
        """
        cls.ensure_playbooks_dir()
        cfg = settings or getattr(cls, "_default_settings", {}) or {}
        symbols = cfg.get("trading", {}).get("asset_universe", ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "BTCUSD"])
        mem_port = get_memory_store_port(session)
        compiled_playbooks: List[Dict[str, Any]] = []
        if mem_port is None:
            return compiled_playbooks

        for sym in symbols:
            # Query resolved reflections with specific lessons
            raw_reflections = await mem_port.get_recent_reflections(symbol=sym, status="resolved", limit=50)
            reflections = [SimpleNamespace(**r) for r in raw_reflections]

            if not reflections:
                continue

            # Group reflections by market regime
            regime_clusters: Dict[str, List[Any]] = defaultdict(list)
            for r in reflections:
                regime = (getattr(r, "market_regime", "") or "BALANCED").upper().strip()
                regime_clusters[regime].append(r)

            for regime, cluster in regime_clusters.items():
                if len(cluster) < 3:
                    continue

                # Analyze trade outcomes
                def _extract_pnl(item: Any) -> Optional[float]:
                    val = getattr(item, "outcome_pnl_usd", None)
                    if val is None:
                        val = getattr(item, "pnl", None)
                    return float(val) if val is not None else None

                trades = [r for r in cluster if _extract_pnl(r) is not None]
                if not trades:
                    continue

                wins = [t for t in trades if (_extract_pnl(t) or 0.0) > 0]
                win_rate = len(wins) / len(trades) if trades else 0.0

                # Check consecutive wins
                consecutive_wins = 0
                for t in trades:
                    if (_extract_pnl(t) or 0.0) > 0:
                        consecutive_wins += 1
                    else:
                        break

                # Qualification check
                qualifies_by_streak = consecutive_wins >= min_consecutive_wins
                qualifies_by_rate = len(trades) >= min_sample_size and win_rate >= min_win_rate

                if qualifies_by_streak or qualifies_by_rate:
                    pb_dir = _resolve_playbooks_dir()
                    playbook_name = f"{sym.lower()}_{regime.lower()}_playbook"
                    playbook_path = pb_dir / f"{playbook_name}.md"

                    # Synthesize playbook content
                    top_lessons = []
                    for t in cluster:
                        lesson_txt = getattr(t, "specific_lesson", None) or getattr(t, "alpha_lesson", None)
                        adj = getattr(t, "next_trade_adjustment", None)
                        if lesson_txt:
                            top_lessons.append(
                                f"- **Lesson**: {lesson_txt}" + (f" -> *Adjustment*: {adj}" if adj else "")
                            )

                    distinct_lessons = list(dict.fromkeys(top_lessons))[:5]
                    lessons_block = (
                        "\n".join(distinct_lessons) if distinct_lessons else "- Follow baseline SMC structure."
                    )

                    linter_regime = regime if regime in PlaybookLinter.VALID_REGIMES else "ANY"

                    content = f"""---
symbol: {sym}
regime: {linter_regime}
timeframe: H4
min_rr: 1.5
win_rate: {win_rate:.2f}
sample_size: {len(trades)}
---
# Micro-Playbook: {sym} in {regime} Regime
*Compiled autonomously by SkillEvolutionCompiler on {clock.now().strftime("%Y-%m-%d %H:%M UTC")}*

## Entry Conditions & Triggers
{lessons_block}
- Enter when higher timeframe trend aligns with multi-timeframe D1 and H4 structure.
- Wait for liquidity sweep and displacement confirmation before triggering market entry.

## Invalidation & Stop Loss Rules
- Invalidate thesis immediately on break of swing high/low prior to entry block.
- Enforce Stop Loss >= 1.0x verified ATR 14 buffer.
- Ensure Take Profit satisfies minimum 1.5:1 Reward-to-Risk within ADR bounds.
"""
                    linter = PlaybookLinter(min_rr_threshold=1.5)
                    lint_res = linter.lint(content)
                    if not lint_res.is_valid:
                        logger.warning(f"MicroPlaybookCompiler: Lint failed for '{playbook_name}': {lint_res.errors}")
                        continue

                    async with get_playbook_async_lock():
                        ledger = PlaybookLedger(str(pb_dir))
                        action = "update" if playbook_path.exists() else "create"
                        blob_hash = await ledger.record_mutation_async(
                            playbook_name=playbook_name,
                            content=content,
                            action=action,
                            reason=f"Empirical compilation ({len(trades)} trades, {win_rate * 100:.1f}% WR)",
                            author="micro_playbook_compiler",
                        )

                        tmp_path = playbook_path.with_name(f"{playbook_path.name}.tmp")
                        await asyncio.to_thread(tmp_path.write_text, content, encoding="utf-8")
                        await asyncio.to_thread(os.replace, tmp_path, playbook_path)
                        invalidate_cache()
                    try:
                        from monika.application.analysis.memory.playbook_lifecycle import (
                            PlaybookLifecycleManager,
                            PlaybookStatus,
                        )

                        lifecycle = PlaybookLifecycleManager(playbooks_dir=str(pb_dir))
                        lifecycle.register_playbook(playbook_name, status=PlaybookStatus.ACTIVE)
                    except Exception as lm_err:
                        logger.warning(
                            f"MicroPlaybookCompiler: Failed to register '{playbook_name}' in lifecycle FSM: {lm_err}"
                        )
                    logger.info(
                        f"MicroPlaybookCompiler: Compiled & promoted '{playbook_name}.md' (hash={blob_hash[:8]}, {win_rate * 100:.0f}% WR)."
                    )

                    # Log to activity log
                    await mem_port.log_activity(
                        {
                            "timestamp": clock.now(),
                            "category": "learning",
                            "description": f"Autonomous Skill Compiler: Promoted micro-playbook '{playbook_name}.md' ({len(trades)} trades, {win_rate * 100:.1f}% WR, hash={blob_hash[:8]})",
                            "actor": "skill_compiler",
                        }
                    )

                    compiled_playbooks.append(
                        {
                            "symbol": sym,
                            "regime": regime,
                            "filename": f"{playbook_name}.md",
                            "win_rate": win_rate,
                            "trades": len(trades),
                            "streak": consecutive_wins,
                            "blob_hash": blob_hash,
                        }
                    )

        return compiled_playbooks
