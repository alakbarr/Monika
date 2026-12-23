"""
Pure async background review and reflection engine for post-trade learning.
Runs on the main asyncio event loop without raw OS threads to preserve asyncpg pool stability.
"""

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, FrozenSet, List, Optional, Protocol

from monika.core.container import resolve_port
from monika.core.primitives.async_locks import LoopBoundAsyncQueue
from monika.core.primitives.async_tasks import cancel_and_await_task
from monika.domain.market.instrument_identity import resolve_instrument_identity
from monika.domain.ports.learning_outbox_port import TradeCloseOutboxPort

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

    OUTBOX_DRAIN_INTERVAL_SECONDS: float = 15.0
    OUTBOX_PRUNE_INTERVAL_SECONDS: float = 3600.0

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
        self._queue: LoopBoundAsyncQueue[Dict[str, Any]] = LoopBoundAsyncQueue(maxsize=max_queue_size)
        self._last_prune_ts: float = 0.0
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
        await cancel_and_await_task(self._worker_task, name="background_review.worker", logger=logger)
        logger.info("BackgroundReviewEngine worker task stopped.")

    async def schedule_review(self, trade_outcome: Dict[str, Any]) -> bool:
        """
        Enqueues a closed trade outcome for background reflection without blocking trade execution.
        Returns True if enqueued, False if dropped due to full queue.
        """
        if not trade_outcome or not isinstance(trade_outcome, dict):
            return False

        try:
            self._queue.get().put_nowait(trade_outcome)
            logger.debug(f"Enqueued trade outcome for background review: ticket={trade_outcome.get('ticket')}")
            return True
        except asyncio.QueueFull:
            logger.warning("BackgroundReviewEngine queue full; dropping review request to prevent lag.")
            return False

    async def _worker_loop(self) -> None:
        """Continuously pulls closed trade items and runs reflection pipeline."""
        while self._running:
            try:
                queue = self._queue.get()
                try:
                    outcome = await asyncio.wait_for(queue.get(), timeout=self.OUTBOX_DRAIN_INTERVAL_SECONDS)
                except asyncio.TimeoutError:
                    await self.drain_outbox_once()
                    continue
                await self._process_single_outcome(outcome)
                queue.task_done()
                await self.drain_outbox_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"Unexpected error in background review loop: {exc}", exc_info=True)
                await asyncio.sleep(1.0)

    @staticmethod
    def _outbox_row_to_outcome(row: Any) -> Dict[str, Any]:
        try:
            payload = json.loads(row.payload_json or "{}")
        except TypeError, ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        pnl = payload.get("pnl_usd")
        entity_ref = row.broker_ticket or row.position_id or row.paper_trade_id
        payload.update(
            trade_id=entity_ref,
            pnl=pnl if pnl is not None else 0.0,
            outbox_event_type=row.event_type,
        )
        payload.setdefault("ticket", entity_ref)
        return payload

    async def drain_outbox_once(self, limit: int = 20) -> int:
        """Claim pending outbox rows and process them with no DB write tx held across LLM calls."""
        try:
            port = resolve_port("learning_outbox_store", TradeCloseOutboxPort)
            rows = await port.claim_pending_batch(limit=limit)
        except Exception as exc:
            logger.debug(f"[BackgroundReview] Outbox drain unavailable: {exc}")
            return 0
        done = 0
        for row in rows:
            try:
                outcome = self._outbox_row_to_outcome(row)
                if row.event_type == "partial_tp":
                    self.completed_deterministic_reviews.append(self.evaluate_trade_deterministic(outcome))
                else:
                    await self._process_single_outcome(outcome)
                await port.mark_done(row.id)
                done += 1
            except Exception as exc:
                logger.warning(f"[BackgroundReview] Outbox event {row.id} failed: {exc}")
                try:
                    await port.mark_failed(row.id, error=str(exc)[:500])
                except Exception as mark_exc:
                    logger.debug(f"[BackgroundReview] mark_failed error for {row.id}: {mark_exc}")
        await self._maybe_prune_outbox(port)
        return done

    async def _maybe_prune_outbox(self, port: TradeCloseOutboxPort) -> None:
        now = time.monotonic()
        if now - self._last_prune_ts < self.OUTBOX_PRUNE_INTERVAL_SECONDS:
            return
        self._last_prune_ts = now
        try:
            await port.prune_terminal(retention_days=30)
        except Exception as exc:
            logger.debug(f"[BackgroundReview] Outbox prune failed: {exc}")

    def evaluate_trade_deterministic(self, trade_data: Dict[str, Any]) -> DeterministicReviewSummary:
        """Zero-LLM deterministic slippage (via InstrumentIdentity.pip_size) and negative constraint synthesis."""
        trade_id = str(trade_data.get("trade_id") or trade_data.get("ticket") or "unknown")
        symbol = str(trade_data.get("symbol", "UNKNOWN")).upper()
        pnl = float(trade_data.get("pnl", trade_data.get("profit_loss", trade_data.get("outcome_pnl_usd", 0.0))) or 0.0)
        requested_price = float(trade_data.get("requested_price", 0.0) or 0.0)
        fill_price = float(trade_data.get("fill_price", requested_price) or requested_price)
        latency_ms = float(trade_data.get("latency_ms", 0.0) or 0.0)
        exit_reason = str(trade_data.get("exit_reason") or trade_data.get("close_reason") or "").lower()

        pip_unit = max(float(resolve_instrument_identity(symbol).pip_size), 0.0001)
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
        if self.reflector:
            try:
                if hasattr(self.reflector, "reflect_on_trade"):
                    import inspect

                    sig_params = list(inspect.signature(self.reflector.reflect_on_trade).parameters.values())
                    reflection_id = outcome.get("reflection_id")
                    if reflection_id is None:
                        reflection_id = outcome.get("ticket")
                    if len(sig_params) == 1:
                        await self.reflector.reflect_on_trade(outcome)
                    elif reflection_id is not None:
                        from monika.domain.ports.runtime_ports import get_db_session_scope as get_session

                        async with get_session() as session:
                            await self.reflector.reflect_on_trade(session, int(reflection_id))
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
