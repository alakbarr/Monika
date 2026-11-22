"""
Pure async background review and reflection engine for post-trade learning.
Runs on the main asyncio event loop without raw OS threads to preserve asyncpg pool stability.
"""

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, FrozenSet, List, Optional, Protocol

from monika.domain.market.instrument_identity import resolve_instrument_identity

logger = logging.getLogger("TradingAgent.BackgroundReview")


@dataclass
class DeterministicReviewSummary:
    trade_id: str
    symbol: str
    pnl: float
    slippage_pips: float
    execution_latency_ms: float
    thesis_validated: bool
    negative_constraints: List[str] = field(default_factory=list)
    actionable_lessons: List[str] = field(default_factory=list)
    review_timestamp: float = field(default_factory=time.time)


class ReflectorProtocol(Protocol):
    async def reflect_on_trade(self, *args: Any, **kwargs: Any) -> Any: ...


class BackgroundReviewEngine:
    reflector: Optional[ReflectorProtocol]
    """
    Decoupled async worker that processes closed trade outcomes in the background.
    Reflects on trade performance, filters transient/infrastructure errors from permanent memory,
    and invokes skill crystallization when setups meet statistical confidence thresholds.
    """

    # Transient infrastructure errors that should NOT be captured as trading strategy lessons
    DO_NOT_CAPTURE: FrozenSet[str] = frozenset(
        {
            "broker_connection_lost",
            "spread_widened_temporarily",
            "api_rate_limited",
            "mt5_timeout_reconnected",
            "transient_network_error",
            "session_closed_normal",
            "server_maintenance",
            "ping_timeout",
        }
    )

    def __init__(
        self,
        settings: Optional[dict] = None,
        reflector: Optional[Any] = None,
        crystallizer: Optional[Any] = None,
        max_queue_size: int = 100,
    ):
        self.settings = settings or {}
        self.reflector = reflector
        if self.reflector is None:
            try:
                from monika.application.analysis.memory.reflector import TradeReflector
                from monika.domain.ports.runtime_ports import get_llm_client_for_task as get_client_for_task

                aux_client = get_client_for_task("trade_reflection", self.settings)
                if aux_client:
                    self.reflector = TradeReflector(llm_client=aux_client)
                    logger.info(
                        f"BackgroundReviewEngine initialized with auxiliary model: {getattr(aux_client, 'model', 'default')}"
                    )
            except Exception as e:
                logger.debug(f"Could not auto-initialize TradeReflector: {e}")
        self.crystallizer = crystallizer
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=max_queue_size)
        self._worker_task: Optional[asyncio.Task] = None
        self._running: bool = False
        self.processed_count: int = 0
        self.discarded_count: int = 0
        self.completed_deterministic_reviews: Deque[DeterministicReviewSummary] = deque(maxlen=500)

    def start(self) -> asyncio.Task:
        """Starts the background reflection worker on the active asyncio event loop."""
        if self._worker_task is None or self._worker_task.done():
            self._running = True
            self._worker_task = asyncio.create_task(self._worker_loop(), name="bg-trade-reflection-worker")
            logger.info("BackgroundReviewEngine worker task started.")
        return self._worker_task

    async def run(self) -> None:
        """Runs the background worker loop directly as a coroutine."""
        self._running = True
        logger.info("BackgroundReviewEngine worker started.")
        await self._worker_loop()

    async def stop(self) -> None:
        """Stops the worker task cleanly."""
        self._running = False
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        logger.info("BackgroundReviewEngine worker task stopped.")

    async def schedule_review(self, trade_outcome: Dict[str, Any]) -> bool:
        """
        Enqueues a closed trade outcome for background reflection without blocking trade execution.
        Returns True if enqueued, False if dropped due to full queue.
        """
        if not trade_outcome or not isinstance(trade_outcome, dict):
            return False

        try:
            self._queue.put_nowait(trade_outcome)
            logger.debug(f"Enqueued trade outcome for background review: ticket={trade_outcome.get('ticket')}")
            return True
        except asyncio.QueueFull:
            logger.warning("BackgroundReviewEngine queue full; dropping review request to prevent lag.")
            return False

    async def _worker_loop(self) -> None:
        """Continuously pulls closed trade items and runs reflection pipeline."""
        while self._running:
            try:
                outcome = await self._queue.get()
                await self._process_single_outcome(outcome)
                self._queue.task_done()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"Unexpected error in background review loop: {exc}", exc_info=True)
                await asyncio.sleep(1.0)

    def evaluate_trade_deterministic(self, trade_data: Dict[str, Any]) -> DeterministicReviewSummary:
        """Zero-LLM deterministic slippage (via InstrumentIdentity.pip_size) and negative constraint synthesis."""
        trade_id = str(trade_data.get("trade_id") or trade_data.get("ticket") or "unknown")
        symbol = str(trade_data.get("symbol", "UNKNOWN")).upper()
        pnl = float(trade_data.get("pnl", trade_data.get("profit_loss", trade_data.get("outcome_pnl_usd", 0.0))) or 0.0)
        requested_price = float(trade_data.get("requested_price", 0.0) or 0.0)
        fill_price = float(trade_data.get("fill_price", requested_price) or requested_price)
        latency_ms = float(trade_data.get("latency_ms", 0.0) or 0.0)
        exit_reason = str(trade_data.get("exit_reason") or trade_data.get("close_reason") or "").lower()

        pip_unit = resolve_instrument_identity(symbol).pip_size
        if pip_unit <= 0:
            pip_unit = 0.0001
        slippage_pips = abs(fill_price - requested_price) / pip_unit if requested_price > 0 else 0.0
        thesis_validated = (pnl > 0) or ("tp" in exit_reason)

        negative_constraints: List[str] = []
        actionable_lessons: List[str] = []
        tags = trade_data.get("tags", []) or []

        if pnl < 0:
            if slippage_pips > 3.0:
                negative_constraints.append(
                    f"DO NOT enter market orders on {symbol} when slippage exceeds 3.0 pips; use limit orders."
                )
            if "news" in tags:
                negative_constraints.append(
                    f"DO NOT open new positions on {symbol} within 15 minutes of tier-1 macroeconomic releases."
                )
            actionable_lessons.append(
                f"Trade {trade_id} on {symbol} experienced loss {pnl:.2f}. "
                f"Slippage was {slippage_pips:.1f} pips, exit reason '{exit_reason}'."
            )
        else:
            actionable_lessons.append(
                f"Trade {trade_id} on {symbol} succeeded with profit {pnl:.2f}. Setup thesis validated."
            )

        return DeterministicReviewSummary(
            trade_id=trade_id,
            symbol=symbol,
            pnl=pnl,
            slippage_pips=round(slippage_pips, 2),
            execution_latency_ms=round(latency_ms, 2),
            thesis_validated=thesis_validated,
            negative_constraints=negative_constraints,
            actionable_lessons=actionable_lessons,
        )

    async def _process_single_outcome(self, outcome: Dict[str, Any]) -> None:
        """Processes a single trade outcome."""
        det_summary = self.evaluate_trade_deterministic(outcome)
        self.completed_deterministic_reviews.append(det_summary)

        # 1. Negative constraint filtering
        error_reason = str(outcome.get("close_reason", "") or outcome.get("error_code", "")).lower()
        if any(bad in error_reason for bad in self.DO_NOT_CAPTURE):
            logger.info(
                f"[BackgroundReview] Skipping lesson capture for transient event '{error_reason}' on "
                f"ticket {outcome.get('ticket')} (filtered by DO_NOT_CAPTURE)."
            )
            self.discarded_count += 1
            return

        # 2. Invoke reflector if available
        reflection = None
        if self.reflector:
            try:
                if hasattr(self.reflector, "reflect_on_trade"):
                    import inspect

                    sig_params = list(inspect.signature(self.reflector.reflect_on_trade).parameters.values())
                    reflection_id = outcome.get("reflection_id") or outcome.get("ticket")
                    if len(sig_params) == 1:
                        reflection = await self.reflector.reflect_on_trade(outcome)
                    elif reflection_id:
                        from monika.domain.ports.runtime_ports import get_db_session_scope as get_session

                        async with get_session() as session:
                            reflection = await self.reflector.reflect_on_trade(session, int(reflection_id))
                    else:
                        logger.debug(f"[BackgroundReview] No reflection_id/ticket found for outcome: {outcome}")
            except Exception as ref_err:
                logger.warning(f"[BackgroundReview] Reflector failed on ticket {outcome.get('ticket')}: {ref_err}")

        # 3. Record playbook rule outcome (W8) & evaluate crystallization
        symbol = outcome.get("symbol")
        pnl = outcome.get("profit_loss", 0.0) or outcome.get("outcome_pnl_usd", 0.0) or outcome.get("pnl", 0.0)
        rule_text = outcome.get("playbook_rule_text") or outcome.get("rule_text")
        if rule_text and symbol:
            try:
                from monika.application.analysis.memory.lesson_consolidator import record_playbook_rule_outcome
                from monika.domain.ports.runtime_ports import get_db_session_scope as get_session

                async with get_session() as session:
                    await record_playbook_rule_outcome(
                        session,
                        rule_text=str(rule_text),
                        symbol=str(symbol),
                        was_profitable=bool(float(pnl) > 0),
                        pnl=float(pnl),
                    )
            except Exception as rule_err:
                logger.debug(f"[BackgroundReview] Failed to record playbook rule outcome: {rule_err}")

        if self.crystallizer and symbol and pnl > 0:
            try:
                if hasattr(self.crystallizer, "evaluate_and_crystallize"):
                    # If DB session provider is present
                    from monika.domain.ports.runtime_ports import get_db_session_scope as get_session

                    async with get_session() as session:
                        await self.crystallizer.evaluate_and_crystallize(session, symbol=symbol)
            except Exception as cry_err:
                logger.debug(f"[BackgroundReview] Crystallization check skipped or failed: {cry_err}")

        self.processed_count += 1
