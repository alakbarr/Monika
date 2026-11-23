from tests.conftest import create_mock_async_session
import pytest
from unittest.mock import AsyncMock, MagicMock
from monika.application.analysis.memory.layered_memory import LayeredMemoryManager
from monika.infrastructure.llm.prompt_compressor import estimate_tokens


@pytest.mark.asyncio
async def test_layered_memory_core_budget():
    mgr = LayeredMemoryManager()
    core = await mgr.get_core_memory(session=None)
    assert "REGIME:" in core
    assert "LESSONS:" in core
    assert "HEAT:" in core
    assert estimate_tokens(core) <= 800


@pytest.mark.asyncio
async def test_layered_memory_symbol():
    mgr = LayeredMemoryManager()
    mgr.session_search.get_symbol_precedents_hybrid = AsyncMock(return_value=[])
    mgr.session_search.get_symbol_precedents = MagicMock(return_value=[])
    mgr.get_playbook_memory = AsyncMock(return_value="")
    mem = await mgr.get_symbol_memory(session=None, symbol="XAUUSD")
    assert mem == ""


@pytest.mark.asyncio
async def test_layered_memory_hybrid_rrf_precedents():
    """Verify that get_symbol_memory calls get_symbol_precedents_hybrid with RRF."""
    mgr = LayeredMemoryManager()
    mgr.session_search.get_symbol_precedents_hybrid = AsyncMock(
        return_value=[
            {
                "timestamp": "2026-09-01T10:00:00",
                "stage": "execution",
                "decision": "BUY",
                "confidence": 0.85,
                "pnl": 1.25,
                "content": "Breakout continuation above 2500",
            }
        ]
    )
    mem = await mgr.get_symbol_memory(session=None, symbol="XAUUSD", regime="trending_bullish")
    assert "PRECEDENTS:" in mem
    assert "BUY" in mem
    assert "2500" in mem
    mgr.session_search.get_symbol_precedents_hybrid.assert_awaited_once_with(
        "XAUUSD", current_regime="trending_bullish", setup_text="XAUUSD trending_bullish", limit=2, session=None
    )


@pytest.mark.asyncio
async def test_layered_memory_symbol_budget_cap():
    """Verify that get_symbol_memory enforces <= 400 token budget cap."""
    mgr = LayeredMemoryManager()
    mgr.session_search.get_symbol_precedents_hybrid = AsyncMock(
        return_value=[
            {
                "timestamp": "2026-09-01T10:00:00",
                "stage": "execution",
                "decision": "BUY",
                "confidence": 0.9,
                "pnl": 2.5,
                "content": "A" * 2000,  # Large content
            }
        ]
    )
    mem = await mgr.get_symbol_memory(session=None, symbol="EURUSD")
    assert estimate_tokens(mem) <= 400


@pytest.mark.asyncio
async def test_layered_memory_negative_constraints():
    """Verify that negative constraints from failure taxonomy are injected from reflections."""
    mgr = LayeredMemoryManager()
    mgr.session_search.get_symbol_precedents_hybrid = AsyncMock(return_value=[])
    mgr.session_search.get_symbol_precedents = MagicMock(return_value=[])

    mock_session = create_mock_async_session()
    mock_reflection = MagicMock()
    mock_reflection.was_profitable = False
    mock_reflection.outcome_pnl_usd = -50.0
    mock_reflection.lesson_tags = ["false_breakout", "sl_too_tight"]
    mock_reflection.specific_lesson = "Bought the false top without confirmation"
    mock_reflection.alpha_lesson = None
    mock_reflection.reflection_text = ""
    mock_reflection.next_trade_adjustment = None

    # Calls: 1. Reflections for symbol, 2. Trades for win rate, 3. Losing reflections for negative constraints, 4. Losing trades
    res1 = MagicMock()
    res1.scalars.return_value.all.return_value = [mock_reflection]
    res2 = MagicMock()
    res2.scalars.return_value.all.return_value = []
    mock_session.execute = AsyncMock(side_effect=[res1, res2, res1, res2])

    mem = await mgr.get_symbol_memory(session=mock_session, symbol="GBPUSD", regime="trending")
    assert "NEGATIVE_CONSTRAINTS:" in mem
    assert "FALSE_BREAKOUT" in mem
    assert "SL_TOO_TIGHT" in mem


@pytest.mark.asyncio
async def test_layered_memory_cold_start_core_and_fact_sheet_deterministic():
    """Calling get_stable_core_memory / build_fact_sheet back-to-back on empty DBs must be identical."""
    from datetime import UTC, datetime

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from monika.application.analysis.debate.fact_sheet import build_fact_sheet
    from monika.infrastructure.database.models import AssetAnalysis, Base

    engine_core = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    engine_sheet = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    try:
        async with engine_core.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        core_factory = async_sessionmaker(engine_core, class_=AsyncSession, expire_on_commit=False)

        async with core_factory() as session:
            mgr = LayeredMemoryManager(settings={})
            stable_first = await mgr.get_stable_core_memory(session)
            stable_second = await mgr.get_stable_core_memory(session)
            assert stable_first == stable_second
            assert "INSTITUTIONAL:" in stable_first or "ACTIVE_MACRO_REALITY:" in stable_first

        async with engine_sheet.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sheet_factory = async_sessionmaker(engine_sheet, class_=AsyncSession, expire_on_commit=False)

        async with sheet_factory() as session:
            analysis = AssetAnalysis(
                symbol="EURUSD",
                decision="buy",
                confidence=0.82,
                entry_zone='{"price": 1.0850}',
                stop_loss=1.0800,
                take_profit=1.0950,
                confluence_score=8,
                rationale="Bullish trend breakout",
                market_regime_at_analysis="risk_on",
                generated_at=datetime.now(UTC),
            )
            session.add(analysis)
            await session.commit()
            await session.refresh(analysis)

            sheet_first = await build_fact_sheet(session, analysis.id)
            sheet_second = await build_fact_sheet(session, analysis.id)
            assert sheet_first == sheet_second
    finally:
        await engine_core.dispose()
        await engine_sheet.dispose()
