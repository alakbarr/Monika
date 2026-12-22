# ==============================================================================
# File: application/services/telegram_command_service.py
# ==============================================================================

"""Application facade for Telegram bot commands, callbacks, admin tools, and market charts."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import inspect
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from monika.core.container import (
    resolve_port,
    resolve_shared_risk_gate,
)
from monika.domain.entities.payload_contracts import FactorEffectivenessReport
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort
from monika.domain.ports.service_trading_store_port import ServiceTradingStorePort

logger = logging.getLogger("TradingAgent.Application.TelegramCommandService")


def _trading_store() -> ServiceTradingStorePort:
    return resolve_port("service_trading_store", ServiceTradingStorePort)


def _op_store() -> ServiceOperatorStorePort:
    return resolve_port("service_operator_store", ServiceOperatorStorePort)


class TelegramCommandService:
    """Encapsulates DB, RiskGate, Broker, and Memory operations for Telegram command handlers."""

    @staticmethod
    async def get_cost_report(settings: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        b_stat, rolling = await _trading_store().get_cost_report(settings)
        return dict(b_stat), dict(rolling)

    @staticmethod
    async def get_calibration_lines(settings: Dict[str, Any]) -> List[str]:
        import html as _html

        from monika.application.analytics.agent_performance_monitor import get_currency_confidence_ceiling
        from monika.application.analytics.specialist_tracker import compute_specialist_reliability
        from monika.application.calibration.confidence_calibrator import compute_confidence_calibration
        from monika.application.protocol.enhanced_cds import get_cds_thresholds_async
        from monika.core.streaming.sanitizer import format_human_utc

        lines = ["<b>● SYSTEM CALIBRATION STATES</b>"]
        op_store = _op_store()
        async with op_store.open_tx() as raw_session:
            session: Any = raw_session
            cal_val = await op_store.get_system_config_value("news_tier_calibration_directives", tx=session)
            if cal_val:
                cal_data = json.loads(cal_val)
                if isinstance(cal_data, dict) and cal_data:
                    lines.append("\n<b>News Impact Directives</b>")
                    directives = cal_data.get("directives")
                    if isinstance(directives, list) and directives:
                        for d in directives:
                            lines.append(f"• {_html.escape(str(d))}")
                    else:
                        lines.append("• All news impact tiers calibrated — no active overrides.")
                    if cal_data.get("computed_at"):
                        lines.append(
                            f"• Updated: <code>{_html.escape(format_human_utc(cal_data['computed_at']))}</code>"
                        )

            ceilings = await get_currency_confidence_ceiling(session, days_back=30)
            if ceilings:
                lines.append("\n<b>Confidence Ceilings</b>")
                for cur, cap in ceilings.items():
                    lines.append(f"• <code>{_html.escape(str(cur))}</code>: Max {cap}")

            cds_thr = await get_cds_thresholds_async(session, settings)
            lines.append("\n<b>SSVP CDS Thresholds</b>")
            for k, v in cds_thr.items():
                lines.append(f"• <code>{_html.escape(str(k))}</code>: {v}")

            spec_rel = await compute_specialist_reliability(session)
            if spec_rel.get("specialists"):
                lines.append("\n<b>Specialist Trust Weights</b>")
                for name, d in spec_rel["specialists"].items():
                    flag = " · ▲ CHRONIC" if d.get("chronically_unreliable") else ""
                    lines.append(
                        f"• <code>{_html.escape(str(name))}</code>: {d['trust_weight']} "
                        f"(acc={d['accuracy_pct']}%, n={d['total']}){flag}"
                    )

            infl_val = await op_store.get_system_config_value("score_inflation_correction_threshold", tx=session)
            if infl_val:
                infl_data = json.loads(infl_val)
                set_at_human = format_human_utc(infl_data.get("set_at")) if infl_data.get("set_at") else "N/A"
                lines.append(
                    f"\n<b>Score Inflation Correction</b>\n"
                    f"• Threshold: <code>{infl_data.get('threshold')}</code> (updated {_html.escape(set_at_human)})"
                )

            try:
                cal_rep = await compute_confidence_calibration(session)
                brier = cal_rep.get("brier_score")
                ece = cal_rep.get("ece")
                if brier is not None:
                    ece_str = f", ECE={ece:.4f}" if ece is not None else ""
                    lines.append(f"\n<b>Confidence Calibration</b>\n• Brier={brier:.4f}{ece_str}")
            except Exception as exc:
                logger.debug("Confidence calibration stats lookup skipped: %s", exc)
        return lines

    @staticmethod
    async def get_edge_assessment() -> Tuple[Dict[str, Any], Dict[str, Any], FactorEffectivenessReport]:
        from monika.application.analytics.analysis_tracker import (
            compute_factor_effectiveness,
            get_direction_accuracy_report,
        )
        from monika.application.analytics.paper_tracker import PaperTracker

        async with _op_store().open_tx() as session:
            dir_acc = await get_direction_accuracy_report(session, 14)
            factors = await compute_factor_effectiveness(session, 30)
            stats = await PaperTracker().get_statistics(session)
        return stats, dir_acc, factors

    @staticmethod
    async def get_open_positions() -> List[Any]:
        from monika.application.services.portfolio_service import PortfolioService

        async with _op_store().open_tx() as session:
            return list(await PortfolioService.get_open_positions(session))

    @staticmethod
    async def run_debate(symbol: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.application.analysis.prefetch.pipeline import prefetch_pipeline
        from monika.application.graph.nodes.debate.subgraph import DebateOrchestrator

        async with _op_store().open_tx() as session:
            market_data = await prefetch_pipeline.get_market_context(symbol, session=session)
            return dict(
                await DebateOrchestrator(settings).run_symbol_debate(symbol, market_data=market_data, session=session)
            )

    @staticmethod
    async def get_audit_trail(ticket: Optional[int] = None) -> Dict[str, Any]:
        return dict(await _trading_store().get_audit_trail(ticket=ticket))

    @staticmethod
    async def get_tearsheet_trades(days: int) -> List[Any]:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        return list(await _trading_store().list_tearsheet_trades_since(since))

    @staticmethod
    async def set_trailing_override(
        *,
        ticket_num: int,
        params: Optional[Dict[str, Any]] = None,
        reset_to_default: bool = False,
        actor: str = "telegram_admin",
    ) -> Dict[str, Any]:
        from monika.application.services.risk_control_service import RiskControlService

        async with _op_store().open_tx() as session:
            return await RiskControlService.set_trailing_override(
                session, ticket_num, params, reset_to_default=reset_to_default, actor=actor
            )

    @staticmethod
    def get_broker_pending_orders() -> List[Dict[str, Any]]:
        return [dict(o) for o in _trading_store().get_broker_pending_orders()]

    @staticmethod
    async def pause_trading(
        *,
        settings: Dict[str, Any],
        execution_service: Any,
        reason: str,
        duration_hours: Optional[float] = None,
    ) -> None:
        gate = getattr(execution_service, "risk_gate", None) or resolve_shared_risk_gate(settings)
        async with _op_store().open_tx() as session:
            await gate.pause_trading(session, reason, duration_hours=duration_hours)

    @staticmethod
    async def resume_trading(*, settings: Dict[str, Any], execution_service: Any) -> None:
        from monika.application.agent.estop import disarm_estop
        from monika.core.paths import get_data_dir

        async with _op_store().open_tx() as session:
            if execution_service and hasattr(execution_service, "resume_trading"):
                await execution_service.resume_trading(session, requested_by="telegram_admin")
            else:
                gate = getattr(execution_service, "risk_gate", None) or resolve_shared_risk_gate(settings)
                await gate.resume_trading(session, allow_clear_emergency=True, clear_disk_flag=True)
                (get_data_dir() / "kill_switch.flag").unlink(missing_ok=True)
                disarm_estop()
            await _trading_store().clear_budget_pause(tx=session)

    @staticmethod
    async def get_suspended_symbols(
        settings: Dict[str, Any],
        *,
        strategy_id: Optional[str] = None,
        track: Optional[str] = None,
    ) -> List[str]:
        from monika.application.analytics.paper_tracker import PaperTracker

        async with _op_store().open_tx() as session:
            tracker = PaperTracker(settings)
            if strategy_id is None and track is None:
                return list(await tracker.get_suspended_symbols(session))
            return list(await tracker.get_suspended_symbols(session, strategy_id=strategy_id, track=track))

    @staticmethod
    async def suspend_symbol(
        *,
        settings: Dict[str, Any],
        symbol: str,
        duration_hours: float,
        reason: str,
        strategy_id: Optional[str] = None,
        track: Optional[str] = None,
    ) -> Dict[str, Any]:
        from monika.application.analytics.paper_tracker import PaperTracker

        async with _op_store().open_tx() as session:
            tracker = PaperTracker(settings)
            if strategy_id is None and track is None:
                return dict(
                    await tracker.suspend_symbol(
                        session=session, symbol=symbol, duration_hours=duration_hours, reason=reason
                    )
                )
            return dict(
                await tracker.suspend_symbol(
                    session=session,
                    symbol=symbol,
                    duration_hours=duration_hours,
                    reason=reason,
                    strategy_id=strategy_id,
                    track=track,
                )
            )

    @staticmethod
    async def unsuspend_symbol(
        *,
        settings: Dict[str, Any],
        symbol: str,
        strategy_id: Optional[str] = None,
        track: Optional[str] = None,
    ) -> bool:
        from monika.application.analytics.paper_tracker import PaperTracker

        async with _op_store().open_tx() as session:
            tracker = PaperTracker(settings)
            if strategy_id is None and track is None:
                return bool(await tracker.unsuspend_symbol(session, symbol))
            return bool(await tracker.unsuspend_symbol(session, symbol, strategy_id=strategy_id, track=track))

    @staticmethod
    async def unsuspend_all(*, settings: Dict[str, Any]) -> List[str]:
        from monika.application.analytics.paper_tracker import PaperTracker

        async with _op_store().open_tx() as session:
            return list(await PaperTracker(settings).unsuspend_all(session))

    @staticmethod
    async def compute_partial_close_volume(*, ticket: int, pct: float) -> Tuple[bool, Any]:
        from monika.domain.risk.position_math import quantize_volume_down
        from monika.domain.risk.position_sizing import get_instrument_spec

        pos_info = await _trading_store().find_position_for_partial_close(ticket)
        if not pos_info or not pos_info.get("volume"):
            return False, f"[GAGAL] Posisi #{ticket} tidak ditemukan untuk kalkulasi partial close (Fail-Closed)."
        sym = str(pos_info.get("symbol") or "")
        vol_raw = pos_info["volume"]
        raw_vol = float(vol_raw if isinstance(vol_raw, (int, float)) else str(vol_raw)) * pct
        spec = get_instrument_spec(sym) if sym else None
        vol_step = spec.lot_step if (spec and spec.lot_step > 0) else 0.01
        vol_min = spec.min_lot if (spec and spec.min_lot > 0) else 0.01
        vol_max = spec.max_lot if (spec and spec.max_lot > 0) else 100.0
        try:
            volume = quantize_volume_down(raw_vol, step=vol_step, min_vol=vol_min, max_vol=vol_max)
        except ValueError:
            return (
                False,
                f"[DITOLAK] Volume partial close ({raw_vol:.4f}) berada di bawah minimum {vol_min} untuk {sym}.",
            )
        return True, volume

    @staticmethod
    async def apply_risk_override(
        *,
        payload_dict: Dict[str, Any],
        reason: str,
        settings: Optional[Dict[str, Any]],
        reset: bool,
    ) -> Dict[str, Any]:
        from monika.application.services.config_management_service import ConfigManagementService
        from monika.application.services.risk_control_service import RiskControlService

        async with _op_store().open_tx() as session:
            return await RiskControlService.apply_risk_override(
                session=session,
                payload_dict=payload_dict,
                actor="telegram_admin",
                reason=reason,
                settings=settings,
                reset=reset,
                reload_fn=ConfigManagementService.reload_runtime_components,
            )

    @staticmethod
    async def reject_trade_proposal(analysis_id_str: str, *, description: str) -> None:
        await _trading_store().reject_trade_proposal(analysis_id_str, description=description)

    @staticmethod
    async def trigger_emergency_kill_callback(execution_service: Any) -> Any:
        from monika.application.services.risk_control_service import latch_disk_kill_flag
        from monika.application.services.trading_service import TradingService

        latch_disk_kill_flag(reason="Telegram kill switch", actor="telegram_admin")
        try:
            async with _op_store().open_tx() as session:
                await TradingService.emergency_kill(session, reason="Telegram kill switch", actor="telegram_admin")
        except Exception as exc:
            logger.warning("[TelegramBot] TradingService kill switch record: %s", exc)

        if execution_service:
            return await execution_service.kill_switch("Telegram kill switch")
        return None

    @staticmethod
    async def record_system_activity(category: str, description: str, actor: str = "telegram_admin") -> None:
        await _trading_store().record_system_activity(category=category, description=description, actor=actor)

    @staticmethod
    def get_runtime_model_registry() -> Any:
        return _trading_store().get_runtime_model_registry()

    @staticmethod
    async def execute_voice_approved_analysis(
        *,
        symbol: str,
        direction: str,
        sl: float,
        tp: Optional[float],
        effective_lots: float,
        transcript: str,
        execution_service: Any,
    ) -> Any:
        async with _op_store().open_tx() as session:
            entry_zone_dict: Dict[str, Any] = {"type": "market"}
            if effective_lots > 0:
                entry_zone_dict["lots"] = effective_lots
                entry_zone_dict["lot_size"] = effective_lots
            analysis = await _trading_store().create_voice_analysis_record(
                symbol=symbol,
                direction=direction,
                sl=sl,
                tp=tp,
                entry_zone_json=json.dumps(entry_zone_dict),
                transcript=transcript,
                tx=session,
            )
            exec_kwargs: Dict[str, Any] = {}
            if effective_lots > 0:
                exec_kwargs["lots"] = effective_lots
                exec_kwargs["lot_size"] = effective_lots
            return await execution_service.execute_analysis(session, analysis, **exec_kwargs)

    @staticmethod
    async def simulate_counterfactual(trade_id: int, sl_delta: float, tp_delta: float) -> Dict[str, Any]:
        from monika.application.analysis.memory.counterfactual_simulator import CounterfactualSimulator

        async with _op_store().open_tx() as sess:
            return dict(
                await CounterfactualSimulator().simulate_single_trade_counterfactual(sess, trade_id, sl_delta, tp_delta)
            )

    @staticmethod
    async def export_user_chat(user_id: str, limit: int) -> List[Dict[str, str]]:
        return list(await _trading_store().export_user_chat(user_id, limit))

    @staticmethod
    async def undo_user_chat(user_id: str) -> int:
        from monika.application.agent.state_rewind import StateRewindManager

        store = _trading_store()
        deleted_count = await store.delete_recent_user_chat_messages(user_id, limit=2)
        if deleted_count == 0:
            return 0

        try:
            session_wal: Any = store.get_session_wal_if_exists()
            if session_wal is not None:
                await asyncio.to_thread(StateRewindManager(session_wal).rewind_session, user_id)
        except Exception as exc:
            logger.debug("Telegram session WAL rewind skipped for %s: %s", user_id, exc)
        return deleted_count

    @staticmethod
    async def create_db_backup(settings: Dict[str, Any]) -> Dict[str, Any]:
        return dict(await _trading_store().create_db_backup(settings, force=True))

    @staticmethod
    async def search_memory_reflections(query: str) -> List[Any]:
        return list(await _trading_store().search_memory_reflections(query))

    @staticmethod
    async def get_playbook_attributions(limit: int = 10) -> List[Any]:
        return list(await _trading_store().list_playbook_attributions(limit=limit))

    @staticmethod
    async def get_weekly_macro_summary(days: int, curr: Optional[str], settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_weekly_macro_summary

        async with _op_store().open_tx() as session:
            return dict(
                await handle_get_weekly_macro_summary(
                    {"days_ahead": days, "currencies": curr}, session=session, settings=settings
                )
            )

    @staticmethod
    async def get_ohlcv_and_smc_data(
        sym: str, tf: str, *, include_smc: bool = False, limit: int = 80
    ) -> Dict[str, Any]:
        return dict(await _trading_store().get_ohlcv_and_smc_data(sym, tf, include_smc=include_smc, limit=limit))

    @staticmethod
    async def get_active_market_intel() -> List[Any]:
        import monika.core.primitives.clock as clock

        return list(await _trading_store().list_active_market_intel(now=clock.now()))

    @staticmethod
    async def archive_market_intel(intel_id: int, user_id_str: str) -> str:
        return await _trading_store().archive_market_intel(intel_id, user_id_str)

    @staticmethod
    async def get_regime_snapshot(symbol: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime

        async with _op_store().open_tx() as session:
            try:
                regime_data = await classify_market_regime(session, symbol, settings=settings)
                final_regime = regime_data.get("regime", "UNKNOWN")
                quality = regime_data.get("composite_quality", 0.0)
                adx = regime_data.get("adx")
                vol_ratio = regime_data.get("vol_ratio")
            except Exception as exc:
                final_regime, quality, adx, vol_ratio = f"Calculated ({exc})", 0.0, None, None

            vix_val, macro_sentiment = await _trading_store().get_vix_and_brief_snapshot(tx=session)
        return {
            "regime": final_regime,
            "quality": quality,
            "adx": adx,
            "vol_ratio": vol_ratio,
            "vix_val": vix_val,
            "macro_sentiment": macro_sentiment,
        }

    @staticmethod
    async def get_upcoming_calendar_36h(currency: Optional[str]) -> List[Any]:
        return list(await _trading_store().list_upcoming_calendar_36h(currency))

    @staticmethod
    async def record_outbound_delivery(
        *,
        platform: str,
        recipient_id: str,
        text: str,
        prefix: str = "",
        category: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Persist a delivered Telegram message, command output, or chart caption into DeliveryLedger (fail-safe)."""
        try:
            from monika.domain.ports.delivery_ledger_port import (
                DeliveryLedgerPort,
                classify_outbound_category,
                html_to_plain_summary,
            )

            ledger = resolve_port("delivery_ledger_port", DeliveryLedgerPort)
            title, plain = html_to_plain_summary(text)
            if not plain and not title:
                return
            eff_cat = category or classify_outbound_category(plain, prefix=prefix)
            res = ledger.record_delivered_message(
                platform=platform,
                recipient_id=str(recipient_id),
                category=eff_cat,
                title=title,
                plain_text=plain,
                metadata=metadata,
            )
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            logger.debug(f"Outbound delivery ledger record skipped: {exc}")
