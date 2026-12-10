from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import AssetAnalysis, ConfluenceFactorOutcome, PaperTradeRecord
from monika.infrastructure.database.repositories.paper_tracker_repository import SqlAlchemyPaperTrackerRepository


@pytest.mark.asyncio
async def test_record_factor_outcomes_scopes_classic_confluence_and_records_sleeve_attribution(
    db_session: AsyncSession,
) -> None:
    repo = SqlAlchemyPaperTrackerRepository()
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

    classic = AssetAnalysis(
        symbol="XAUUSD",
        decision="buy",
        confidence=0.82,
        decision_source="ai_confluence",
        source_strategy_id="classic_confluence",
        market_regime_at_analysis="RISK_ON",
        confluence_factors_json=json.dumps(["d1_trend", "near_fvg"]),
        specialist_biases_json=json.dumps(
            {
                "cognitive_audit": {
                    "track": "track2_multimodal",
                    "conviction_tier": "HIGH",
                }
            }
        ),
        execution_notes=json.dumps({"preexisting": True}),
    )
    quant_s1 = AssetAnalysis(
        symbol="BTCUSD",
        decision="buy",
        confidence=0.85,
        decision_source="edge_registry",
        source_strategy_id="crypto_donchian_h4",
        confluence_factors_json=json.dumps({"quant_scorecard": {"regime": "BULL_EXPANSION"}}),
        specialist_biases_json=json.dumps(
            {
                "cognitive_audit": {
                    "track": "track1_text",
                    "conviction_tier": "STANDARD",
                }
            }
        ),
        execution_notes="Plain text execution note",
    )
    quant_bad_spec = AssetAnalysis(
        symbol="US100",
        decision="sell",
        confidence=0.77,
        decision_source="quant_equity_intraday_gap_fade",
        source_strategy_id="equity_intraday_gap_fade",
        confluence_factors_json=None,
        specialist_biases_json="not-valid-json",
        execution_notes=None,
    )
    quant_list_spec = AssetAnalysis(
        symbol="US500",
        decision="buy",
        confidence=0.76,
        decision_source="edge_registry",
        source_strategy_id="index_macro_orb",
        confluence_factors_json=None,
        specialist_biases_json=json.dumps(["not", "a", "dict"]),
        execution_notes=None,
    )
    db_session.add_all([classic, quant_s1, quant_bad_spec, quant_list_spec])
    await db_session.flush()

    pt_classic = PaperTradeRecord(
        symbol="XAUUSD",
        direction="buy",
        entry_price=2650.0,
        stop_loss=2630.0,
        take_profit=2700.0,
        status="closed",
        analysis_id=classic.id,
        source_strategy_id="classic_confluence",
        decision_source="ai_confluence",
        trailing_override_json=None,
        opened_at=now,
        closed_at=now,
    )
    pt_s1 = PaperTradeRecord(
        symbol="BTCUSD",
        direction="buy",
        entry_price=95000.0,
        stop_loss=93000.0,
        take_profit=99000.0,
        status="closed",
        analysis_id=quant_s1.id,
        source_strategy_id="crypto_donchian_h4",
        decision_source="edge_registry",
        trailing_override_json=json.dumps({"trail_atr_mult": 3.0}),
        opened_at=now,
        closed_at=now,
    )
    db_session.add_all([pt_classic, pt_s1])
    await db_session.flush()

    await repo.record_factor_outcomes(
        paper_trade_id=pt_classic.id,
        analysis_id=classic.id,
        symbol="XAUUSD",
        exit_reason="tp_hit",
        pnl_pct=2.4,
        tx=db_session,
    )
    await repo.record_factor_outcomes(
        paper_trade_id=pt_s1.id,
        analysis_id=quant_s1.id,
        symbol="BTCUSD",
        exit_reason="tp_hit",
        pnl_pct=3.1,
        tx=db_session,
    )
    await repo.record_factor_outcomes(
        paper_trade_id=99999999,
        analysis_id=quant_bad_spec.id,
        symbol="US100",
        exit_reason="sl_hit",
        pnl_pct=-1.0,
        tx=db_session,
    )
    await repo.record_factor_outcomes(
        paper_trade_id=None,
        analysis_id=quant_list_spec.id,
        symbol="US500",
        exit_reason="eod",
        pnl_pct=0.8,
        tx=db_session,
    )
    await repo.record_factor_outcomes(
        paper_trade_id=None,
        analysis_id=99999999,
        symbol="NONE",
        exit_reason="none",
        pnl_pct=0.0,
        tx=db_session,
    )
    from types import SimpleNamespace

    await repo.sync_pending_fill(
        trade=SimpleNamespace(
            id=pt_s1.id,
            analysis_id=quant_list_spec.id,
            requested_lot=0.1,
            symbol="US500",
            direction="buy",
            stop_loss=5900.0,
            take_profit=6100.0,
            source_strategy_id="index_macro_orb",
            decision_source="edge_registry",
            trailing_override_json=None,
        ),
        fill_time=now,
        fill_price=6000.0,
        tx=db_session,
    )
    await db_session.flush()

    classic_rows = (
        (
            await db_session.execute(
                select(ConfluenceFactorOutcome).where(ConfluenceFactorOutcome.analysis_id == classic.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(classic_rows) > 0
    present_map = {r.factor_name: r.was_present for r in classic_rows}
    assert present_map["d1_trend"] is True
    assert present_map["near_fvg"] is True

    classic_notes = json.loads(classic.execution_notes or "{}")
    assert classic_notes["preexisting"] is True
    assert classic_notes["outcome_attribution"]["cognitive_track"] == "track2_multimodal"
    assert classic_notes["outcome_attribution"]["visual_conviction_tier"] == "HIGH"
    assert classic_notes["outcome_attribution"]["macro_regime"] == "RISK_ON"
    classic_tov = json.loads(pt_classic.trailing_override_json or "{}")
    assert classic_tov["outcome_attribution"]["exit_reason"] == "tp_hit"

    for q_id in (quant_s1.id, quant_bad_spec.id, quant_list_spec.id):
        q_rows = (
            (
                await db_session.execute(
                    select(ConfluenceFactorOutcome).where(ConfluenceFactorOutcome.analysis_id == q_id)
                )
            )
            .scalars()
            .all()
        )
        assert q_rows == []

    s1_notes = json.loads(quant_s1.execution_notes or "{}")
    assert s1_notes["prior_notes"] == "Plain text execution note"
    assert s1_notes["outcome_attribution"]["source_strategy_id"] == "crypto_donchian_h4"
    assert s1_notes["outcome_attribution"]["cognitive_track"] == "track1_text"
    assert s1_notes["outcome_attribution"]["macro_regime"] == "BULL_EXPANSION"

    s1_tov = json.loads(pt_s1.trailing_override_json or "{}")
    assert s1_tov["trail_atr_mult"] == pytest.approx(3.0)
    assert s1_tov["outcome_attribution"]["pnl_pct"] == pytest.approx(3.1)

    bad_notes = json.loads(quant_bad_spec.execution_notes or "{}")
    assert bad_notes["outcome_attribution"]["cognitive_track"] is None
