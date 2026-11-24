# ==============================================================================
# File: tests/execution/test_fase5_mt5_watchdog_scrapers.py
# Description: Unit tests for Phase 5 (MT5 Requote Retry, Pending In-Flight Rec,
#              Emergency Timeout Safety, Dialect-Agnostic Scraping, BI Rate Extraction)
# ==============================================================================

import asyncio
import json
from datetime import datetime, timezone
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from monika.infrastructure.brokers.mt5.client import _close_position, MT5Client
from monika.application.execution.service.emergency_manager import EmergencyManagerMixin
from monika.infrastructure.data_ingestion.scrapers.macro.central_bank_doc_scraper import (
    CentralBankDocScraper,
)
from monika.infrastructure.data_ingestion.scrapers.macro.bank_indonesia import (
    BankIndonesiaFetcher,
)
from monika.infrastructure.database.models import CentralBankDocument, Base
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker


@pytest.mark.asyncio
async def test_mt5_close_position_requote_fails_closed():
    """Verify _close_position fails closed on requote (10004) without automatic retry (AGENTS.md §5.5)."""
    with (
        patch("MetaTrader5.positions_get", create=True) as mock_pos_get,
        patch("MetaTrader5.symbol_info_tick", create=True) as mock_tick,
        patch("MetaTrader5.symbol_info", create=True) as mock_sym,
        patch("MetaTrader5.order_send", create=True) as mock_order_send,
    ):
        mock_pos = MagicMock()
        mock_pos.volume = 0.5
        mock_pos.symbol = "EURUSD"
        mock_pos.type = 0  # BUY -> close with SELL
        mock_pos.profit = 42.0
        mock_pos_get.return_value = [mock_pos]

        tick1 = MagicMock(bid=1.1000, ask=1.1002)
        mock_tick.return_value = tick1

        sym_info = MagicMock(
            filling_mode=1,
            bid=1.1000,
            ask=1.1002,
            volume_min=0.01,
            volume_max=100.0,
            volume_step=0.01,
            digits=5,
            trade_tick_size=0.00001,
        )
        mock_sym.return_value = sym_info

        res_requote = MagicMock(retcode=10004, comment="Requote")
        mock_order_send.return_value = res_requote

        res = _close_position(ticket=1001, volume=0.5, comment="CloseTest")

        assert res["success"] is False
        assert res["retcode"] == 10004
        assert mock_order_send.call_count == 1


@pytest.mark.asyncio
async def test_mt5_in_flight_reconciliation_pending_orders():
    """Verify place_order timeout reconciliation recovers exact m:<nonce> pending orders and refuses un-nonced heuristics."""
    from types import SimpleNamespace

    client = MT5Client()
    client._broker_utc_offset_seconds = 0
    mock_pending_order = {
        "ticket": 88888,
        "symbol": "EURUSD",
        "direction": "buy",
        "volume": 0.2,
        "price_open": 1.0950,
        "time": datetime.now(timezone.utc),
        "sl": 1.0900,
        "tp": 1.1050,
        "comment": "",
    }
    sym_info = SimpleNamespace(
        volume_step=0.01,
        volume_min=0.01,
        volume_max=100.0,
        trade_tick_size=0.00001,
        digits=5,
        filling_mode=1,
        visible=True,
    )
    tick_info = SimpleNamespace(bid=1.0950, ask=1.0952)

    def _timeout_on_send(request):
        mock_pending_order["comment"] = request.get("comment", "")
        raise TimeoutError("MT5 Timeout")

    try:
        with (
            patch.object(client, "ensure_connected", new=AsyncMock(return_value=True)),
            patch("MetaTrader5.symbol_info", create=True, return_value=sym_info),
            patch("MetaTrader5.symbol_select", create=True, return_value=True),
            patch("MetaTrader5.symbol_info_tick", create=True, return_value=tick_info),
            patch("MetaTrader5.order_check", create=True, return_value=None),
            patch("MetaTrader5.TRADE_ACTION_PENDING", 5, create=True),
            patch("MetaTrader5.ORDER_TYPE_BUY_LIMIT", 2, create=True),
            patch("MetaTrader5.ORDER_FILLING_FOK", 1, create=True),
            patch("MetaTrader5.ORDER_TIME_GTC", 0, create=True),
            patch("MetaTrader5.order_send", create=True, side_effect=_timeout_on_send),
            patch.object(client, "get_open_positions", new=AsyncMock(return_value=[])),
            patch.object(client, "get_orders", new=AsyncMock(return_value=[mock_pending_order])),
        ):
            result = await client.place_order(
                symbol="EURUSD",
                direction="buy",
                volume=0.2,
                price=1.0950,
                order_type="LIMIT",
            )

            assert result["success"] is True
            assert result["ticket"] == 88888
            assert result["price"] == 1.0950
            assert result["recovered_from_timeout"] is True

        # Un-nonced order with mismatched comment MUST fail closed as AMBIGUOUS_RECONCILE_REQUIRED
        un_nonced_order = {**mock_pending_order, "ticket": 99999, "comment": "foreign_order"}
        with (
            patch.object(client, "ensure_connected", new=AsyncMock(return_value=True)),
            patch("MetaTrader5.symbol_info", create=True, return_value=sym_info),
            patch("MetaTrader5.symbol_select", create=True, return_value=True),
            patch("MetaTrader5.symbol_info_tick", create=True, return_value=tick_info),
            patch("MetaTrader5.order_check", create=True, return_value=None),
            patch("MetaTrader5.TRADE_ACTION_PENDING", 5, create=True),
            patch("MetaTrader5.ORDER_TYPE_BUY_LIMIT", 2, create=True),
            patch("MetaTrader5.ORDER_FILLING_FOK", 1, create=True),
            patch("MetaTrader5.ORDER_TIME_GTC", 0, create=True),
            patch("MetaTrader5.order_send", create=True, side_effect=TimeoutError("MT5 Timeout")),
            patch.object(client, "get_open_positions", new=AsyncMock(return_value=[])),
            patch.object(client, "get_orders", new=AsyncMock(return_value=[un_nonced_order])),
        ):
            amb_result = await client.place_order(
                symbol="EURUSD",
                direction="buy",
                volume=0.2,
                price=1.0950,
                order_type="LIMIT",
            )

            assert amb_result["success"] is False
            assert amb_result["status"] == "AMBIGUOUS_RECONCILE_REQUIRED"
    finally:
        await client.disconnect()


@pytest.mark.asyncio
async def test_emergency_manager_close_position_timeout_safety():
    """Verify close_position_by_ticket times out safely after 15.0s without hanging event loop."""

    class DummyExecutionService(EmergencyManagerMixin):
        def __init__(self):
            self.broker_adapter = MagicMock()
            self._ticket_locks = {}

    service = DummyExecutionService()

    async def _hanging_close(*args, **kwargs):
        await asyncio.Event().wait()
        return {"success": True}

    service.broker_adapter.close_position = AsyncMock(side_effect=_hanging_close)

    with patch("monika.application.execution.service.emergency_manager.get_session") as mock_session_ctx:
        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_res = MagicMock()
        mock_res.scalar_one_or_none.return_value = None  # DB pos not yet closed
        mock_session.execute = AsyncMock(return_value=mock_res)
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        # Patch wait_for to close coroutine and raise TimeoutError immediately (mirrors real wait_for timeout cleanup)
        async def _timeout_wait_for(coro, timeout=None):
            coro.close()
            raise asyncio.TimeoutError

        with patch("asyncio.wait_for", side_effect=_timeout_wait_for):
            result = await service.close_position_by_ticket(ticket=777, requested_by="test")

            assert result["success"] is False
            assert "Liquidation timed out after 15.0s for ticket 777" in result["error"]


@pytest.mark.asyncio
async def test_central_bank_doc_scraper_sqlite_upsert():
    """Verify CentralBankDocumentScraper persists and upserts seamlessly on SQLite."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with session_factory() as session:
        scraper = CentralBankDocScraper(session=session)

        # 1. First insert
        rec1 = await scraper._persist_document_record(
            bank="ECB",
            doc_type="statement",
            meeting_date=datetime(2026, 3, 10, tzinfo=timezone.utc),
            title="ECB Rate Decision",
            source_url="https://ecb.europa.eu/press/1",
            paragraphs=["Paragraph 1", "Paragraph 2"],
            tone_score=0.45,
            key_phrases=["inflation", "policy rate"],
        )
        assert rec1["bank"] == "ECB"
        assert rec1["title"] == "ECB Rate Decision"

        # 2. Upsert same (bank, doc_type, meeting_date) with updated score and paragraphs
        rec2 = await scraper._persist_document_record(
            bank="ECB",
            doc_type="statement",
            meeting_date=datetime(2026, 3, 10, tzinfo=timezone.utc),
            title="ECB Rate Decision Updated",
            source_url="https://ecb.europa.eu/press/1",
            paragraphs=["Paragraph 1 updated", "Paragraph 2 updated"],
            tone_score=0.60,
            key_phrases=["hawkish shift"],
        )
        assert rec2["title"] == "ECB Rate Decision Updated"
        assert rec2["hawkish_dovish_score"] == 0.60

    await engine.dispose()


@pytest.mark.asyncio
async def test_bank_indonesia_targeted_bi_rate_success():
    """Verify BankIndonesiaFetcher accurately parses BI-Rate from HTML table."""
    html_sample = """
    <html>
      <body>
        <div class="content">
          <table class="table-striped">
            <tr>
              <td>Indikator Moneter</td>
              <td>Level</td>
            </tr>
            <tr>
              <td>BI-Rate (7-Day Reverse Repo Rate)</td>
              <td>6,25 %</td>
            </tr>
          </table>
        </div>
      </body>
    </html>
    """
    fetcher = BankIndonesiaFetcher()
    with patch(
        "monika.infrastructure.data_ingestion.scrapers.macro.bank_indonesia.fetch_with_retry",
        new=AsyncMock(return_value=html_sample),
    ):
        data = await fetcher.fetch_bi_rate()
        assert data["status"] == "success"
        assert data["rate_pct"] == 6.25
        assert data["central_bank"] == "Bank Indonesia"


@pytest.mark.asyncio
async def test_bank_indonesia_targeted_bi_rate_range_rejection():
    """Verify BankIndonesiaFetcher rejects out-of-range percentage (e.g. 1.2% or 19.5%)."""
    html_bad_sample = """
    <html>
      <body>
        <div class="content">
          <table>
            <tr>
              <td>BI-Rate Outlier</td>
              <td>19,50 %</td>
            </tr>
          </table>
        </div>
      </body>
    </html>
    """
    fetcher = BankIndonesiaFetcher()
    with (
        patch(
            "monika.infrastructure.data_ingestion.scrapers.macro.bank_indonesia.fetch_with_retry",
            new=AsyncMock(return_value=html_bad_sample),
        ),
        patch(
            "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService.search",
            new=AsyncMock(return_value={"results": []}),
        ),
    ):
        data = await fetcher.fetch_bi_rate()
        # Outlier 19.5% must be rejected; fail-closed None returned
        assert data["rate_pct"] is None
        assert data["status"] == "unavailable"
