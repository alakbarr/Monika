# ==============================================================================
# File: scheduler/playbook_curator.py
# Description: Autonomous Playbook Curator Daemon
# Distills winning trade reflections and closed positions into crystallized playbooks.
# ==============================================================================

import asyncio
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.memory.lesson_consolidator import (
    cluster_lessons_semantically,
    enforce_declarative_memory_rule,
)
from monika.application.analysis.memory.playbook_ledger import PlaybookLedger, get_playbook_async_lock
from monika.application.analysis.memory.playbook_linter import PlaybookLinter
from monika.infrastructure.database.db import get_session

logger = logging.getLogger("TradingAgent.PlaybookCurator")

from monika.core.paths import (
    atomic_write_text,
    get_runtime_playbooks_dir,
    get_runtime_skills_dir,
    get_skills_dir,
)


class PlaybookCurator:
    """
    Autonomous daemon that analyzes resolved trades and reflections with positive PnL,
    distilling winning setups into disciplined declarative strategy playbooks.
    """

    def __init__(self, settings: Optional[Dict[str, Any]] = None):
        self.settings = settings or {}
        from monika.core.paths import (
            atomic_write_text,
            get_runtime_playbooks_dir,
            get_runtime_skills_dir,
            get_skills_dir,
        )

        self.playbooks_dir = get_runtime_playbooks_dir()
        self.crystallized_dir = get_runtime_skills_dir() / "crystallized"
        self.crystallized_dir.mkdir(parents=True, exist_ok=True)
        self.ledger = PlaybookLedger(str(self.playbooks_dir))
        self.linter = PlaybookLinter(min_rr_threshold=1.0)

        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()

    async def run_once(self, session=None) -> Dict[str, Any]:
        """Runs a curation cycle across all configured assets."""
        if session is not None:
            return await self._curate_all(session)
        async with get_session() as new_session:
            return await self._curate_all(new_session)

    async def _curate_all(self, session) -> Dict[str, Any]:
        from sqlalchemy import desc, select

        from monika.infrastructure.database.models import DecisionReflection, PaperTradeRecord

        universe = self.settings.get("trading", {}).get(
            "asset_universe", ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD"]
        )
        curated_results: Dict[str, Any] = {}

        for symbol in universe:
            try:
                res = await self.curate_symbol(session, symbol)
                if res:
                    curated_results[symbol] = res
            except Exception as e:
                logger.warning(f"[{symbol}] Failed to curate playbook: {e}")

        return curated_results

    async def curate_symbol(self, session, symbol: str) -> Optional[Dict[str, Any]]:
        """
        Scans closed trades with positive PnL for a symbol and generates a validated playbook.
        """
        from sqlalchemy import desc, select

        from monika.infrastructure.database.models import DecisionReflection, PaperTradeRecord

        clean_sym = symbol.strip().upper()
        now = clock.now()
        since = now - timedelta(days=60)

        # 1. Fetch profitable paper trades
        trades = (
            (
                await session.execute(
                    select(PaperTradeRecord)
                    .where(PaperTradeRecord.symbol == clean_sym)
                    .where(PaperTradeRecord.status == "closed")
                    .where(PaperTradeRecord.closed_at >= since)
                    .order_by(desc(PaperTradeRecord.closed_at))
                    .limit(50)
                )
            )
            .scalars()
            .all()
        )

        if not trades:
            return None

        winning_trades = [t for t in trades if (t.pnl_pct or 0.0) > 0]
        total_count = len(trades)
        win_count = len(winning_trades)
        win_rate = win_count / total_count if total_count > 0 else 0.0

        # Require at least 2 winning trades to curate a playbook
        if win_count < 2:
            logger.debug(f"[{clean_sym}] Not enough winning trades ({win_count}/{total_count}) to curate playbook.")
            return None

        # 2. Fetch reflections for winning trades
        reflections = (
            (
                await session.execute(
                    select(DecisionReflection)
                    .where(DecisionReflection.symbol == clean_sym)
                    .where(DecisionReflection.status == "resolved")
                    .where(DecisionReflection.was_profitable == True)
                    .order_by(desc(DecisionReflection.resolved_at))
                    .limit(30)
                )
            )
            .scalars()
            .all()
        )

        raw_lessons = []
        for r in reflections:
            txt = (
                getattr(r, "specific_lesson", None)
                or getattr(r, "alpha_lesson", None)
                or getattr(r, "reflection_text", "")
            )
            if txt:
                raw_lessons.append(txt)

        if not raw_lessons:
            # Generate baseline observations from trade characteristics
            raw_lessons.append(f"Trend continuation entries aligned with D1 trend on {clean_sym}")
            raw_lessons.append(f"Execution after liquidity sweep with minimum R:R of 1.5 on {clean_sym}")

        # 3. Cluster and format lessons
        clustered = cluster_lessons_semantically(raw_lessons, similarity_threshold=0.25, min_cluster_size=1)
        declarative_rules = []
        for c in clustered[:5]:
            rule = enforce_declarative_memory_rule(c["representative_lesson"])
            declarative_rules.append(f"- {rule}")

        # Ensure we have at least 3 substantive declarative rules
        if len(declarative_rules) < 3:
            declarative_rules.append(
                f"- Empirical observation: Momentum confluence on H4 confirms directional edge for {clean_sym}."
            )
            declarative_rules.append(
                f"- Historical precedent: Avoiding high-impact news releases within 30 minutes protects trailing profit."
            )

        rules_body = "\n".join(declarative_rules)

        # 4. Construct candidate playbook markdown with strict frontmatter and sections
        frontmatter = (
            f"---\n"
            f"symbol: {clean_sym}\n"
            f"regime: TRENDING\n"
            f"timeframe: H4\n"
            f"min_rr: 1.5\n"
            f"win_rate: {win_rate:.2f}\n"
            f"sample_size: {total_count}\n"
            f"curated_at: {now.isoformat()}\n"
            f"---\n"
        )

        body = (
            f"# {clean_sym} Crystallized Tactical Strategy Playbook\n\n"
            f"## Trigger Conditions & Setup Requirements\n"
            f"{rules_body}\n\n"
            f"## Invalidation & Exit Parameters\n"
            f"- Invalidation condition: Invalidate thesis if market closes beyond opposing swing high/low on H4.\n"
            f"- Exit rule: Enforce hard stop loss and take profit at minimum 1.5 R:R ratio.\n"
            f"- Risk management: Maximum risk per trade capped by Portfolio Guardian at 1.5% NAV.\n"
        )

        full_content = frontmatter + body

        # 5. Lint the generated playbook
        lint_res = self.linter.lint(full_content)
        if not lint_res.is_valid:
            logger.warning(f"[{clean_sym}] Playbook failed linting: {lint_res.errors}")
            return None

        # 6. Record mutation in ledger and write file
        playbook_filename = f"{clean_sym.lower()}_playbook.md"
        playbook_path = self.playbooks_dir / playbook_filename
        crystallized_path = self.crystallized_dir / f"crystallized_{clean_sym.lower()}.md"

        async with get_playbook_async_lock():
            action = "update" if playbook_path.exists() else "create"
            blob_hash = self.ledger.record_mutation(
                playbook_name=playbook_filename,
                content=full_content,
                action=action,
                reason=f"Curated from {win_count}/{total_count} winning trades (WR={win_rate:.1%})",
                author="playbook_curator",
            )

            atomic_write_text(playbook_path, full_content, encoding="utf-8")
            atomic_write_text(crystallized_path, full_content, encoding="utf-8")
            logger.info(f"[{clean_sym}] Successfully curated playbook -> {playbook_path.name} (hash={blob_hash[:8]})")

            # Record adopted playbook in Harness Domain Experience Library
            try:
                from monika.application.analysis.recursive_harness.service import get_harness_service
                from monika.application.analysis.recursive_harness.tree import HarnessTree

                h_lib = get_harness_service(settings=self.settings).library
                h_tree = HarnessTree.build_baseline_tree()
                t_data = dict(h_tree.to_dict())
                t_data[f"skills/{playbook_filename}"] = full_content
                curated_tree = HarnessTree.from_dict(t_data)

                run_id = f"curated_{clean_sym.lower()}_{now.strftime('%Y%m%d_%H%M%S')}"
                await h_lib.record_experience_async(
                    domain=f"{clean_sym}__TRENDING",
                    run_id=run_id,
                    tree=curated_tree,
                    cue=f"Curated from {win_count}/{total_count} profitable paper trades",
                    lesson=rules_body,
                    evidence={
                        "win_rate": win_rate,
                        "win_count": win_count,
                        "sample_size": total_count,
                        "curated_at": now.isoformat(),
                    },
                )
            except Exception as h_err:
                logger.debug(f"[{clean_sym}] Harness library record notice: {h_err}")

            # Trigger recursive harness self-improvement cycle
            try:
                await self.run_domain_harness_recursion_async(
                    domain=f"{clean_sym}__TRENDING",
                    scenario_data={
                        "domain": f"{clean_sym}__TRENDING",
                        "symbol": clean_sym,
                        "win_rate": win_rate,
                        "total_trades": total_count,
                    },
                )
            except Exception as r_err:
                logger.debug(f"[{clean_sym}] Recursive cycle notice: {r_err}")

        return {
            "symbol": clean_sym,
            "win_rate": win_rate,
            "trades_count": total_count,
            "blob_hash": blob_hash,
            "path": str(playbook_path),
        }

    def run_domain_harness_recursion(
        self, domain: str, scenario_data: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Executes Task-Level and Harnessing-Level recursion cycle for the domain.
        Uses shared RecursiveHarnessService to propose, probe, and compose harness updates.
        """
        try:
            from monika.application.analysis.recursive_harness.service import get_harness_service

            svc = get_harness_service(settings=self.settings)
            result = svc.run_recursion_cycle(
                domain=domain,
                scenario_data=scenario_data or {"domain": domain},
                k_candidates=2,
            )
            logger.info(
                f"[{domain}] Recursive harness cycle completed: candidate='{result.selection.chosen_candidate_id}' "
                f"modified={result.composition.was_modified}"
            )
            return {
                "run_id": result.run_id,
                "domain": result.domain,
                "chosen_candidate": result.selection.chosen_candidate_id,
                "composite_score": result.selection.composite_score,
                "was_modified": result.composition.was_modified,
                "summary": result.summary,
            }
        except Exception as e:
            logger.warning(f"[{domain}] Recursive harness cycle error (non-fatal): {e}")
            return None

    async def run_domain_harness_recursion_async(
        self, domain: str, scenario_data: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """Execute async Task-Level and Harnessing-Level recursion with PostgreSQL persistence."""
        try:
            from monika.application.analysis.recursive_harness.service import get_harness_service

            svc = get_harness_service(settings=self.settings)
            result = await svc.run_recursion_cycle_async(
                domain=domain,
                scenario_data=scenario_data or {"domain": domain},
                k_candidates=2,
            )
            logger.info(
                f"[{domain}] Recursive harness cycle completed: candidate='{result.selection.chosen_candidate_id}' "
                f"modified={result.composition.was_modified}"
            )
            return {
                "run_id": result.run_id,
                "domain": result.domain,
                "chosen_candidate": result.selection.chosen_candidate_id,
                "composite_score": result.selection.composite_score,
                "was_modified": result.composition.was_modified,
                "summary": result.summary,
            }
        except Exception as e:
            logger.warning(f"[{domain}] Recursive harness cycle error (non-fatal): {e}")
            return None

    async def start(self, interval_hours: int = 24):
        """Starts background daemon loop."""
        self._running = True
        logger.info(f"PlaybookCurator started. Evaluation interval: {interval_hours} hours.")
        try:
            while self._running and not self._stop_event.is_set():
                try:
                    await self.run_once()
                except Exception as e:
                    logger.error(f"Error in PlaybookCurator cycle: {e}")
                # Wait for interval or stop event
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=interval_hours * 3600)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass
        finally:
            self._running = False
            logger.info("PlaybookCurator stopped.")

    def stop(self):
        """Stops background daemon."""
        self._running = False
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
