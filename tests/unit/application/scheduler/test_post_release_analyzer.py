from tests.conftest import create_mock_async_session

"""Unit tests for PostReleaseAnalyzer."""
import pytest
from unittest.mock import MagicMock
from datetime import datetime, timezone
from monika.application.scheduler.post_release_analyzer import PostReleaseAnalyzer, CURRENCY_TO_SYMBOLS


class TestCurrencyMapping:
    def test_usd_maps_all_pairs(self):
        from monika.domain.market.currency_utils import SYMBOL_CURRENCIES

        expected_usd = [sym for sym, curs in SYMBOL_CURRENCIES.items() if "USD" in curs]
        assert CURRENCY_TO_SYMBOLS["USD"] == expected_usd
        assert "XAUUSD" in CURRENCY_TO_SYMBOLS["USD"]
        assert "BTCUSD" in CURRENCY_TO_SYMBOLS["USD"]
        assert "EURUSD" in CURRENCY_TO_SYMBOLS["USD"]
        assert "GBPUSD" in CURRENCY_TO_SYMBOLS["USD"]
        assert "USDJPY" in CURRENCY_TO_SYMBOLS["USD"]
        assert "AUDUSD" in CURRENCY_TO_SYMBOLS["USD"]
        assert "XTIUSD" in CURRENCY_TO_SYMBOLS["USD"]
        assert "XBRUSD" in CURRENCY_TO_SYMBOLS["USD"]

    def test_eur_maps_eurusd(self):
        assert CURRENCY_TO_SYMBOLS["EUR"] == ["EURUSD"]

    def test_cad_maps_oil(self):
        assert "USDCAD" in CURRENCY_TO_SYMBOLS["CAD"]
        assert "XTIUSD" in CURRENCY_TO_SYMBOLS["OIL"]
        assert "XBRUSD" in CURRENCY_TO_SYMBOLS["OIL"]

    def test_jpy_maps_usdjpy(self):
        assert CURRENCY_TO_SYMBOLS["JPY"] == ["USDJPY"]


class TestPostReleaseAnalyzer:
    def setup_method(self):
        self.settings = {
            "trading": {
                "asset_universe": ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XTIUSD", "BTCUSD", "XBRUSD"]
            }
        }
        self.analyzer = PostReleaseAnalyzer(self.settings)

    def test_init_defaults(self):
        assert self.analyzer._poll_seconds == 120
        assert self.analyzer._settle_seconds == 900  # 15 min
        assert self.analyzer._max_reruns_per_day == 8
        assert len(self.analyzer._universe) == 8

    def test_event_handled_check(self):
        assert not self.analyzer.is_event_handled(123)
        self.analyzer._processed_events.add(123)
        assert self.analyzer.is_event_handled(123)

    def test_build_surprise_context_above_forecast(self):
        event = MagicMock()
        event.event_name = "Non-Farm Payrolls"
        event.actual = "228K"
        event.forecast = "180K"
        event.previous = "165K"
        context = self.analyzer._build_surprise_context([event])
        assert "POST-RELEASE ANALYSIS" in context
        assert "Non-Farm Payrolls" in context
        assert "Do NOT apply pre-event confidence penalty" in context

    def test_build_surprise_context_numeric_diff(self):
        event = MagicMock()
        event.event_name = "CPI YoY"
        event.actual = "3.8%"
        event.forecast = "3.1%"
        event.previous = "3.0%"
        context = self.analyzer._build_surprise_context([event])
        assert "ABOVE" in context
        assert "CPI YoY" in context

    @pytest.mark.asyncio
    async def test_stop(self):
        self.analyzer._running = True
        await self.analyzer.stop()
        assert not self.analyzer._running

    @pytest.mark.asyncio
    async def test_check_releases_no_events(self):
        from unittest.mock import patch

        executed_queries: list[str] = []

        class _EmptyResult:
            def scalars(self):
                return self

            def all(self):
                return []

        class _RecordingSession:
            async def execute(self, stmt):
                executed_queries.append(str(stmt))
                return _EmptyResult()

        class _SessionCtx:
            async def __aenter__(self):
                return _RecordingSession()

            async def __aexit__(self, exc_type, exc, tb):
                return False

        with patch("monika.infrastructure.database.db.get_session", return_value=_SessionCtx()):
            await self.analyzer._check_releases()

        assert len(executed_queries) == 1
        assert len(self.analyzer._processed_events) == 0
        assert len(self.analyzer._background_tasks) == 0

    @pytest.mark.asyncio
    async def test_check_releases_with_handled_events(self):
        from unittest.mock import AsyncMock, patch

        mock_event = MagicMock()
        mock_event.id = 999
        mock_event.currency = "USD"
        mock_event.event_name = "CPI"
        mock_event.actual = "3.2%"
        mock_event.forecast = "3.0%"
        mock_event.previous = "2.9%"
        mock_event.event_time = datetime.now(timezone.utc)

        mock_session = create_mock_async_session()
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = [mock_event]
        mock_session.execute.return_value = mock_res

        self.analyzer._settle_seconds = 0
        self.analyzer._run_targeted_reanalysis = AsyncMock()

        with patch("monika.infrastructure.database.db.get_session") as mock_get_sess:
            mock_get_sess.return_value.__aenter__.return_value = mock_session
            await self.analyzer._check_releases()

        assert self.analyzer.is_event_handled(999)
        assert self.analyzer._run_targeted_reanalysis.called

    @pytest.mark.asyncio
    async def test_compute_next_sleep_seconds_dynamic_ranges(self):
        from datetime import timedelta
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        import monika.application.scheduler.post_release_analyzer as pra_mod

        now_fixed = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)

        class _TxCtx:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *_a):
                return False

        fake_store = SimpleNamespace(
            open_tx=lambda **_kw: _TxCtx(),
            get_next_high_impact_calendar_time=AsyncMock(return_value=None),
        )
        with (
            patch.object(pra_mod.clock, "now", return_value=now_fixed.replace(tzinfo=None)),
            patch("monika.application.bootstrap.resolve_port", return_value=fake_store),
        ):
            assert await self.analyzer._compute_next_sleep_seconds() == 900.0
            fake_store.get_next_high_impact_calendar_time.return_value = now_fixed + timedelta(seconds=600)
            assert await self.analyzer._compute_next_sleep_seconds() == 120.0
            assert fake_store.get_next_high_impact_calendar_time.call_args.kwargs["lookback_seconds"] == 1800.0
            assert fake_store.get_next_high_impact_calendar_time.call_args.kwargs["include_released"] is True
            fake_store.get_next_high_impact_calendar_time.return_value = now_fixed - timedelta(seconds=300)
            assert await self.analyzer._compute_next_sleep_seconds() == 120.0
            fake_store.get_next_high_impact_calendar_time.return_value = (now_fixed + timedelta(seconds=930)).replace(
                tzinfo=None
            )
            assert await self.analyzer._compute_next_sleep_seconds() == 870.0
            fake_store.get_next_high_impact_calendar_time.return_value = now_fixed + timedelta(seconds=3600)
            assert await self.analyzer._compute_next_sleep_seconds() == 900.0

        with patch("monika.application.bootstrap.resolve_port", side_effect=RuntimeError("store err")):
            assert await self.analyzer._compute_next_sleep_seconds() == 120.0

    @pytest.mark.asyncio
    async def test_reactive_graph_blank_timeout_error_formatted(self, caplog):
        """Blank TimeoutError from reactive_graph.ainvoke logs 'TimeoutError' instead of an empty string."""
        import logging
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        settings = {
            "trading": {
                "asset_universe": ["EURUSD"],
                "auto_execute": True,
            }
        }
        fake_pa = SimpleNamespace(
            run_all=AsyncMock(return_value={"EURUSD": {"decision": "buy", "analysis_id": 101}}),
        )
        analyzer = PostReleaseAnalyzer(settings, per_asset_stage=fake_pa)
        ev = SimpleNamespace(event_name="Chicago PMI", currency="USD", actual="52.0", forecast="50.0", previous="49.5")
        fake_graph = SimpleNamespace(ainvoke=AsyncMock(side_effect=TimeoutError()))
        fake_ports = {
            "scheduler_market_store": SimpleNamespace(open_tx=lambda **_kw: None),
            "notification_port": SimpleNamespace(notifier=SimpleNamespace(send_info=AsyncMock())),
        }

        with (
            patch("monika.application.graph.reactive_graph.get_reactive_graph", return_value=fake_graph),
            patch("monika.application.bootstrap.resolve_port", side_effect=lambda name, _cls: fake_ports[name]),
            caplog.at_level(logging.ERROR, logger="TradingAgent.PostReleaseAnalyzer"),
        ):
            await analyzer._do_targeted_reanalysis(["EURUSD"], "release context", [ev])

        assert any(
            "LangGraph reactive execution failed (fail-closed, no bypass): TimeoutError" in r.message
            for r in caplog.records
        )
