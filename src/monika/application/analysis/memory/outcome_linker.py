import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.analysis.memory.alpha_calculator import AlphaCalculator
from monika.application.analysis.memory.reflector import TradeReflector
from monika.infrastructure.database.models import AssetAnalysis, DecisionReflection, PaperTradeRecord

logger = logging.getLogger(__name__)


class OutcomeLinker:
    """Menghubungkan outcome (real/hypothetical) dengan keputusan awal, lalu memicu refleksi."""

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}
        self.reflector = TradeReflector(settings)
        try:
            from monika.application.analysis.memory.playbook_lifecycle import PlaybookLifecycleManager
            from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

            self.lifecycle_manager = PlaybookLifecycleManager()
            self.crystallizer = SkillCrystallizer(self.settings)
        except Exception as init_err:
            logger.debug(f"Failed to initialize lifecycle/crystallizer in OutcomeLinker: {init_err}")
            self.lifecycle_manager = None
            self.crystallizer = None

        try:
            from monika.application.analysis.memory.background_review import BackgroundReviewEngine

            self.bg_review = BackgroundReviewEngine(
                settings=self.settings, reflector=self.reflector, crystallizer=self.crystallizer
            )
        except Exception as bg_err:
            logger.debug(f"Failed to initialize BackgroundReviewEngine in OutcomeLinker: {bg_err}")
            self.bg_review = None

    async def process_closed_position(
        self,
        session: AsyncSession,
        analysis_id: int,
        pnl: float,
        holding_hours: float,
        exit_reason: str,
        entry_time: Optional[datetime] = None,
        exit_time: Optional[datetime] = None,
        asset_return_pct: Optional[float] = None,
        defer_reflection: bool = False,
    ):
        """Dipanggil saat trade benar-benar ditutup (Real/Paper Trade yang dieksekusi)."""
        try:
            # Cari log pending berdasarkan analysis_id
            if not analysis_id:
                return

            stmt = select(DecisionReflection).where(
                DecisionReflection.analysis_id == analysis_id,
                DecisionReflection.status == "pending",
                DecisionReflection.is_paper_whatif == False,
            )
            reflection = (await session.execute(stmt)).scalar_one_or_none()

            if reflection:
                prev_pnl = reflection.outcome_pnl_usd or 0.0
                total_pnl = prev_pnl + (pnl or 0.0)
                reflection.outcome_pnl_usd = total_pnl
                reflection.holding_hours = holding_hours
                reflection.exit_reason = exit_reason
                reflection.was_profitable = True if total_pnl > 0.0 else (False if total_pnl < 0.0 else None)

                # P0-8 Debate-based reflection logic
                analysis = await session.get(AssetAnalysis, analysis_id)
                if analysis and analysis.debate_verdict:
                    # Bila verdict disagree dengan exit_reason (e.g. avoid tapi tp_hit, buy tapi sl_hit)
                    if analysis.debate_verdict == "avoid" and reflection.was_profitable:
                        reflection.debate_verdict = "rejected_but_won"
                    elif analysis.debate_verdict in ("buy", "sell") and not reflection.was_profitable:
                        reflection.debate_verdict = "approved_but_lost"
                    else:
                        reflection.debate_verdict = analysis.debate_verdict

                    reflection.debate_summary = analysis.debate_reason

                if entry_time and exit_time and asset_return_pct is not None:
                    calculator = AlphaCalculator(session)
                    alpha_data = await calculator.calculate_alpha(
                        symbol=reflection.symbol,
                        direction=reflection.decision,
                        entry_time=entry_time,
                        exit_time=exit_time,
                        asset_return_pct=asset_return_pct,
                    )
                    reflection.benchmark_name = alpha_data["benchmark_name"]
                    reflection.benchmark_return = alpha_data["benchmark_return"]
                    reflection.alpha_return = alpha_data["alpha_return"]

                from monika.infrastructure.database.safe_ops import safe_commit

                if exit_reason != "partial_tp":
                    reflection.status = "pending_reflection"
                    await safe_commit(session, label="outcome_linker_closed")

                    # Update PlaybookLifecycleManager and SkillCrystallizer attribution
                    try:
                        won = bool(reflection.was_profitable)
                        sym_clean = (reflection.symbol or "").strip().upper()
                        regime = "ranging"
                        if analysis and getattr(analysis, "market_regime_at_analysis", None):
                            regime = str(analysis.market_regime_at_analysis).lower()
                        source_strat_id = getattr(analysis, "source_strategy_id", None) if analysis else None
                        playbook_name = source_strat_id or f"{sym_clean.lower()}_{regime}_playbook"

                        entry = (
                            getattr(analysis, "entry_price", None) or getattr(analysis, "price_at_analysis", None)
                            if analysis
                            else None
                        )
                        sl = getattr(analysis, "stop_loss", None) if analysis else None
                        tp = getattr(analysis, "take_profit", None) if analysis else None
                        if won:
                            if entry and sl and tp and abs(entry - sl) > 0:
                                r_mult = max(1.0, round(abs(tp - entry) / abs(entry - sl), 2))
                            else:
                                r_mult = 1.5
                        else:
                            r_mult = -1.0

                        if self.lifecycle_manager:
                            self.lifecycle_manager.record_trade_outcome(
                                name=playbook_name,
                                won=won,
                                pnl=total_pnl,
                                r_multiple=r_mult,
                                auto_rollback_on_streak=True,
                            )
                        if self.crystallizer:
                            await self.crystallizer.record_skill_attribution(
                                skill_name=playbook_name,
                                won=won,
                                pnl=total_pnl,
                            )
                        source_strat_id = getattr(analysis, "source_strategy_id", None) if analysis else None
                        if source_strat_id:
                            try:
                                from monika.application.analysis.strategies.decay_monitor import (
                                    get_strategy_decay_monitor,
                                )

                                decay_mon = get_strategy_decay_monitor()
                                decay_mon.record_trade_outcome(
                                    strategy_id=str(source_strat_id),
                                    win=won,
                                )
                                await decay_mon.save_to_db(session)
                            except Exception as d_err:
                                logger.debug(f"Failed to record decay outcome for {source_strat_id}: {d_err}")
                    except Exception as life_err:
                        logger.warning(f"Failed to record lifecycle outcome for {reflection.symbol}: {life_err}")

                    if not defer_reflection:
                        # Picu refleksi AI
                        await self.reflector.reflect_on_trade(session, reflection.id)
                    else:
                        reflection.status = "pending_reflection"
                        await safe_commit(session, label="outcome_linker_deferred")
                        if self.bg_review is not None:
                            await self.bg_review.schedule_review(
                                {
                                    "reflection_id": reflection.id,
                                    "symbol": reflection.symbol,
                                    "pnl": total_pnl,
                                    "exit_reason": exit_reason,
                                    "holding_hours": holding_hours,
                                }
                            )
                else:
                    await safe_commit(session, label="outcome_linker_partial")

        except Exception as e:
            logger.error(f"Error di process_closed_position: {e}")
            await session.rollback()

    async def process_paper_whatifs(self, session: AsyncSession):
        """
        Job background/scheduler untuk me-resolve what-ifs yang sudah > 24 jam.
        Mencari status='pending_whatif', membandingkan harga 24h, lalu memicu refleksi.
        """
        try:
            now = datetime.now(timezone.utc)
            # Cari pending_whatif yang analysis-nya sudah > 24h
            stmt = (
                select(DecisionReflection, AssetAnalysis)
                .join(AssetAnalysis, DecisionReflection.analysis_id == AssetAnalysis.id)
                .where(
                    DecisionReflection.status == "pending_whatif",
                    AssetAnalysis.generated_at <= now - timedelta(hours=24),
                )
            )

            results = (await session.execute(stmt)).all()

            for reflection, analysis in results:
                try:
                    price_now = (
                        analysis.price_24h_after
                        if hasattr(analysis, "price_24h_after") and analysis.price_24h_after
                        else None
                    )
                    if price_now is None:
                        from monika.infrastructure.database.models import PriceOHLCV

                        target_time = analysis.generated_at + timedelta(hours=24)
                        bar = (
                            await session.execute(
                                select(PriceOHLCV)
                                .where(PriceOHLCV.symbol == reflection.symbol)
                                .where(PriceOHLCV.timeframe == "H1")
                                .where(PriceOHLCV.timestamp >= target_time - timedelta(hours=2))
                                .where(PriceOHLCV.timestamp <= target_time + timedelta(hours=4))
                                .order_by(PriceOHLCV.timestamp.asc())
                                .limit(1)
                            )
                        ).scalar_one_or_none()
                        if not bar:
                            bar = (
                                await session.execute(
                                    select(PriceOHLCV)
                                    .where(PriceOHLCV.symbol == reflection.symbol)
                                    .where(PriceOHLCV.timeframe == "H1")
                                    .order_by(PriceOHLCV.timestamp.desc())
                                    .limit(1)
                                )
                            ).scalar_one_or_none()
                        if bar:
                            price_now = bar.close
                            if hasattr(analysis, "price_24h_after"):
                                analysis.price_24h_after = price_now

                    entry_price = reflection.whatif_entry_price

                    if entry_price and price_now:
                        from monika.domain.risk.position_sizing import get_instrument_spec

                        spec = get_instrument_spec(reflection.symbol)
                        pip_size = spec.pip_size if spec and spec.pip_size > 0 else 0.0001

                        diff = price_now - entry_price
                        dec_lower = str(reflection.decision or "").lower().strip()
                        proposed_sl = analysis.stop_loss
                        proposed_tp = analysis.take_profit

                        if dec_lower == "buy":
                            direction = 1
                        elif dec_lower == "sell":
                            direction = -1
                        else:
                            # For WAIT / AVOID / HOLD, determine hypothetical setup direction from proposed bracket
                            if proposed_tp is not None and proposed_tp > entry_price:
                                direction = 1
                            elif proposed_tp is not None and proposed_tp < entry_price:
                                direction = -1
                            elif proposed_sl is not None and proposed_sl < entry_price:
                                direction = 1
                            elif proposed_sl is not None and proposed_sl > entry_price:
                                direction = -1
                            else:
                                direction = 1

                        reflection.whatif_price_24h = price_now
                        diff_pips = (diff / pip_size) * direction

                        # Evaluate path-dependent price action using proposed SL/TP from AssetAnalysis
                        sl_hit, tp_hit = await self._check_path_dependent_outcome(
                            session=session,
                            symbol=reflection.symbol,
                            start_time=analysis.generated_at,
                            end_time=now,
                            entry_price=entry_price,
                            proposed_sl=proposed_sl,
                            proposed_tp=proposed_tp,
                            direction=direction,
                            pip_size=pip_size,
                        )
                        reflection.whatif_sl_would_hit = sl_hit
                        reflection.whatif_tp_would_hit = tp_hit

                        if tp_hit:
                            reflection.exit_reason = "tp_hit"
                            reflection.was_profitable = True
                            reflection.whatif_direction_correct = True
                            if proposed_tp is not None:
                                tp_pips = round(abs(proposed_tp - entry_price) / pip_size, 2)
                                reflection.whatif_hypothetical_pnl_pips = tp_pips
                                asset_return_pct = (abs(proposed_tp - entry_price) / entry_price) * 100.0
                            else:
                                reflection.whatif_hypothetical_pnl_pips = max(0.0, round(diff_pips, 2))
                                asset_return_pct = max(
                                    0.0, ((price_now - entry_price) / entry_price) * 100.0 * direction
                                )
                        elif sl_hit:
                            reflection.exit_reason = "sl_hit"
                            reflection.was_profitable = False
                            reflection.whatif_direction_correct = False
                            if proposed_sl is not None:
                                sl_pips = -round(abs(entry_price - proposed_sl) / pip_size, 2)
                                reflection.whatif_hypothetical_pnl_pips = sl_pips
                                asset_return_pct = -(abs(entry_price - proposed_sl) / entry_price) * 100.0
                            else:
                                reflection.whatif_hypothetical_pnl_pips = min(0.0, round(diff_pips, 2))
                                asset_return_pct = min(
                                    0.0, ((price_now - entry_price) / entry_price) * 100.0 * direction
                                )
                        else:
                            reflection.exit_reason = "24h_time_limit"
                            reflection.whatif_hypothetical_pnl_pips = round(diff_pips, 2)
                            reflection.whatif_direction_correct = diff_pips > 0
                            reflection.was_profitable = diff_pips > 0
                            asset_return_pct = (
                                ((price_now - entry_price) / entry_price) * 100.0 * direction
                                if entry_price > 0
                                else 0.0
                            )

                        direction_label = "BUY" if direction == 1 else "SELL"
                        calculator = AlphaCalculator(session)
                        alpha_data = await calculator.calculate_alpha(
                            symbol=reflection.symbol,
                            direction=direction_label,
                            entry_time=analysis.generated_at,
                            exit_time=now,
                            asset_return_pct=asset_return_pct,
                        )
                        reflection.benchmark_name = alpha_data["benchmark_name"]
                        reflection.benchmark_return = alpha_data["benchmark_return"]
                        reflection.alpha_return = alpha_data["alpha_return"]

                        reflection.status = "resolved"
                        reflection.resolved_at = now
                        await session.commit()

                        # Picu refleksi
                        await self.reflector.reflect_on_trade(session, reflection.id)
                except Exception as inner_e:
                    logger.error(f"Error memproses whatif untuk reflection {reflection.id}: {inner_e}")
                    await session.rollback()
                    try:
                        # Cegah item ini memblokir batch run selamanya jika error terus berulang sebelum reflector dipanggil
                        ref_obj = await session.get(DecisionReflection, reflection.id)
                        if ref_obj and ref_obj.status == "pending_whatif":
                            ref_obj.status = "error"
                            await session.commit()
                    except Exception as rb_err:
                        logger.error(f"Failed to record error status for reflection {reflection.id}: {rb_err}")
                        await session.rollback()

        except Exception as e:
            logger.error(f"Error di process_paper_whatifs: {e}")
            await session.rollback()

    async def _check_path_dependent_outcome(
        self,
        session: AsyncSession,
        symbol: str,
        start_time: datetime,
        end_time: datetime,
        entry_price: float,
        proposed_sl: Optional[float],
        proposed_tp: Optional[float],
        direction: int,
        pip_size: float = 0.0001,
    ) -> tuple[bool, bool]:
        """
        Evaluasi apakah bar harga historis antara start_time dan end_time
        menyentuh SL atau TP terlebih dahulu (path-dependent evaluation).
        Returns: (sl_would_hit, tp_would_hit)
        """
        from sqlalchemy import select

        from monika.infrastructure.database.models import PriceOHLCV

        # Fallback sl/tp jika tidak ditentukan atau bernilai non-positif dalam AssetAnalysis
        if proposed_sl is None or proposed_sl <= 0:
            proposed_sl = entry_price - (50 * pip_size * direction)
        if proposed_tp is None or proposed_tp <= 0:
            proposed_tp = entry_price + (100 * pip_size * direction)

        # Validasi konsistensi arah stop loss dan take profit relatif terhadap entry
        if direction == 1:  # BUY: SL harus di bawah entry, TP harus di atas entry
            if proposed_sl >= entry_price:
                proposed_sl = entry_price - (50 * pip_size)
            if proposed_tp <= entry_price:
                proposed_tp = entry_price + (100 * pip_size)
        else:  # SELL: SL harus di atas entry, TP harus di bawah entry
            if proposed_sl <= entry_price:
                proposed_sl = entry_price + (50 * pip_size)
            if proposed_tp >= entry_price:
                proposed_tp = entry_price - (100 * pip_size)

        try:
            stmt = (
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == "H1")
                .where(PriceOHLCV.timestamp >= start_time)
                .where(PriceOHLCV.timestamp <= end_time)
                .order_by(PriceOHLCV.timestamp.asc())
            )
            bars = (await session.execute(stmt)).scalars().all()

            if not bars:
                return False, False

            for bar in bars:
                high = float(bar.high)
                low = float(bar.low)

                if direction == 1:  # BUY
                    hit_sl = low <= proposed_sl
                    hit_tp = high >= proposed_tp
                else:  # SELL
                    hit_sl = high >= proposed_sl
                    hit_tp = low <= proposed_tp

                if hit_sl and hit_tp:
                    # Konservatif: jika keduanya tersentuh pada bar yang sama, anggap SL tersentuh lebih dulu
                    return True, False
                elif hit_sl:
                    return True, False
                elif hit_tp:
                    return False, True

            return False, False
        except Exception as e:
            logger.debug(f"Path dependent check error for {symbol}: {e}")
            return False, False
