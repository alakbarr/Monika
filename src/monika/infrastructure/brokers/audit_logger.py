# ==============================================================================
# File: execution/service/audit_logger.py
# ==============================================================================

"""
Trade audit logging and position persistence engine.
Records execution outcomes to ActivityLog and persists Position & MT5Signal records.
"""

import json
import logging
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.domain.risk.position_sizing import SizingResult
from monika.infrastructure.database.models import ActivityLog, AssetAnalysis, MT5Signal, OrderLog, Position

logger = logging.getLogger("TradingAgent.ExecutionService.AuditLogger")


class TradeAuditLogger:
    """Handles audit logging and position recording for executed trades."""

    @staticmethod
    async def save_position(
        session: AsyncSession,
        analysis: AssetAnalysis,
        sizing: SizingResult,
        mt5_result: dict,
        dry_run: bool = False,
        pair_group_id: Optional[str] = None,
        auto_commit: bool = True,
        order_id: Optional[str] = None,
        source_strategy_id: Optional[str] = None,
        decision_source: Optional[str] = None,
        trailing_override_json: Optional[str] = None,
    ) -> Optional[int]:
        """Create a Position and MT5Signal record in DB after successful order placement."""
        try:
            req_lots = float(getattr(sizing, "recommended_lots", 0.0) or 0.0)
            filled_lots = float(mt5_result.get("volume") or req_lots)
            partially_filled = filled_lots < (req_lots - 1e-5)

            exec_price = float(mt5_result.get("price") or getattr(sizing, "entry_price", 0.0) or 0.0)
            req_price = float(getattr(sizing, "entry_price", 0.0) or exec_price)

            from monika.domain.risk.position_sizing import get_instrument_spec

            spec = get_instrument_spec(analysis.symbol)
            pip_size = spec.pip_size if spec and spec.pip_size > 0 else 0.0001
            slippage_pips = round(abs(exec_price - req_price) / pip_size, 2)

            eff_strategy = source_strategy_id or getattr(analysis, "source_strategy_id", None)
            eff_decision_source = decision_source or getattr(analysis, "decision_source", None)
            eff_trailing_override = trailing_override_json
            raw_sl = getattr(analysis, "stop_loss", None)
            if (
                isinstance(eff_trailing_override, str)
                and eff_trailing_override
                and isinstance(raw_sl, (int, float))
                and not isinstance(raw_sl, bool)
                and float(raw_sl) > 0.0
            ):
                try:
                    from monika.core.risk.trailing_math import parse_trailing_override

                    ov_dict = parse_trailing_override(eff_trailing_override)
                    if ov_dict and "initial_sl" not in ov_dict:
                        ov_dict["initial_sl"] = float(raw_sl)
                        eff_trailing_override = json.dumps(ov_dict)
                except Exception as exc:
                    logger.debug("Ignoring invalid trailing_override JSON in audit logger: %s", exc)
            pos = Position(
                order_id=order_id,
                analysis_id=analysis.id,
                mt5_ticket=mt5_result.get("ticket"),
                symbol=analysis.symbol,
                direction=analysis.decision,
                volume=filled_lots,
                initial_volume=filled_lots,
                requested_volume=req_lots,
                entry_price=exec_price,
                sl=analysis.stop_loss,
                tp=analysis.take_profit,
                slippage_pips=slippage_pips,
                partially_filled=partially_filled,
                opened_at=clock.now(),
                status="open",
                is_paper=dry_run,
                pair_group_id=pair_group_id,
                source_strategy_id=eff_strategy,
                decision_source=eff_decision_source,
                trailing_override_json=eff_trailing_override,
            )
            session.add(pos)

            signal = MT5Signal(
                asset_analysis_id=analysis.id,
                symbol=analysis.symbol,
                action=analysis.decision,
                status="executed",
                mt5_ticket=mt5_result.get("ticket"),
                executed_at=clock.now(),
            )
            session.add(signal)

            await session.flush()

            # Also write OrderLog
            session.add(
                OrderLog(
                    action="place",
                    symbol=analysis.symbol,
                    params_json=json.dumps(
                        {
                            "analysis_id": analysis.id,
                            "direction": analysis.decision,
                            "lots": sizing.recommended_lots,
                            "entry_price": mt5_result.get("price"),
                            "sl": analysis.stop_loss,
                            "tp": analysis.take_profit,
                            "ticket": mt5_result.get("ticket"),
                        }
                    ),
                    requested_by="analysis_pipeline",
                    approved_by="risk_gate",
                    result=json.dumps({"success": True, "ticket": mt5_result.get("ticket")}),
                )
            )
            if auto_commit:
                await session.commit()
            return pos.id if pos.id is not None else (mt5_result.get("ticket") or 1)
        except Exception as e:
            from sqlalchemy.exc import IntegrityError

            if isinstance(e, IntegrityError) or "IntegrityError" in str(type(e)):
                logger.warning(
                    f"Position DB save blocked by IntegrityError (race collision for {analysis.symbol}): {e}"
                )
            else:
                logger.error(f"Failed to save position to DB: {e}")
            try:
                await session.rollback()
            except Exception as rb_exc:
                logger.warning("DB session rollback failed after position save error: %s", rb_exc)
            if not auto_commit:
                raise
            return None

    @staticmethod
    async def log_result(
        session: AsyncSession,
        summary_text: str,
        analysis_id: Optional[int],
    ) -> None:
        """Write execution result to ActivityLog."""
        try:
            session.add(
                ActivityLog(
                    category="trading",
                    description=summary_text,
                    related_id=analysis_id,
                    actor="execution_service",
                )
            )
            await session.commit()
        except Exception as e:
            logger.debug(f"Activity log write failed (non-fatal): {e}")
