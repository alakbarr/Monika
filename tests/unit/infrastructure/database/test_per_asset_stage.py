import copy
import pytest
from datetime import datetime, timezone, date, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from tests.conftest import create_mock_async_session
from monika.application.analysis.stages.per_asset import PerAssetStage
from monika.infrastructure.database.models import AssetAnalysis, ActivityLog

_CACHED_TEST_SETTINGS: dict | None = None


def get_test_settings():
    global _CACHED_TEST_SETTINGS
    if _CACHED_TEST_SETTINGS is None:
        from monika.core.config.settings import load_all_config

        s = load_all_config()
        s.setdefault("analysis", {})["enable_preflight_gate"] = False
        _CACHED_TEST_SETTINGS = s
    return copy.deepcopy(_CACHED_TEST_SETTINGS)


class TestPerAssetStage:
    def test_init(self):
        settings = {
            "llm": {
                "models": {"test-model": {"provider": "anthropic"}},
                "task_roles": {
                    "stage2_per_asset_primary": {"primary": "test-model", "max_tokens": 1000, "max_tool_turns": 10}
                },
            },
            "trading": {"asset_universe": ["XAUUSD"], "parallel_asset_analysis": True},
        }
        stage = PerAssetStage(settings)
        assert stage.primary_client.model == "test-model"
        assert stage.primary_client.max_tokens == 1000
        assert stage.primary_client.max_tool_turns == 10
        assert stage.asset_universe == ["XAUUSD"]
        assert stage.run_parallel is True

    def test_init_defaults(self):
        stage = PerAssetStage(get_test_settings())
        assert stage.primary_client.model is not None
        assert "XAUUSD" in stage.asset_universe

    def test_build_user_message(self):
        stage = PerAssetStage(get_test_settings())
        msg = stage._build_user_message("XAUUSD")
        assert "XAUUSD" in msg
        assert "MANDATORY FIRST STEP" in msg

        msg2 = stage._build_user_message("BTCUSD")
        assert "BTCUSD" in msg2
        assert "SPECIAL NOTE FOR BTCUSD" in msg2

    @pytest.mark.asyncio
    @patch(
        "monika.application.analysis.calculators.adaptive_policy.AdaptiveRiskPolicy.get_effective_threshold",
        new_callable=AsyncMock,
        return_value=(7.0, "default"),
    )
    @patch("monika.infrastructure.providers.llm_factory.FallbackClientWrapper.run_agent", new_callable=AsyncMock)
    async def test_run_one_success(self, mock_run_agent, mock_threshold):
        stage = PerAssetStage(get_test_settings())
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        stage._check_brief_freshness_and_quality = AsyncMock(return_value=(None, MagicMock(), []))
        stage._compute_ssvp_coherence = AsyncMock(return_value=None)
        stage._fetch_stage2_bundle = AsyncMock(return_value=(None, {}, False, ""))
        stage._fetch_gemini_precomputed = AsyncMock(return_value="")
        stage._check_minimum_data_quality = AsyncMock(return_value=(True, "ok"))
        stage._verify_data_currency = AsyncMock(return_value=(True, "ok"))
        stage._check_data_coherence_for_analysis = AsyncMock(return_value=(True, "ok"))
        stage._run_prescreen = AsyncMock(return_value=(True, "ok"))
        stage._execute_specialist_debate_pipeline = AsyncMock(return_value=("", {}, {}, {}))
        stage._get_symbol_sl_streak = AsyncMock(return_value=0)
        stage._get_performance_context = AsyncMock(return_value="")
        stage._run_second_opinion_check = AsyncMock(return_value={"agree": True})
        stage.primary_client.classify_json = AsyncMock(return_value={})

        mock_run_agent.return_value = {
            "success": True,
            "tool_calls_made": 5,
            "turns": 2,
        }

        mock_result = MagicMock()
        mock_analysis = MagicMock()
        mock_analysis.id = 99
        mock_analysis.decision = "buy"
        mock_analysis.confidence = 0.9
        mock_analysis.confluence_score = 10
        mock_analysis.priced_in_score = 0
        mock_analysis.stop_loss = 1900.0
        mock_analysis.take_profit = 2100.0
        mock_analysis.entry_zone = None
        mock_analysis.entry_price = 2000.0
        mock_analysis.rationale = "good buy"
        from datetime import datetime, timezone

        mock_analysis.generated_at = datetime.now(timezone.utc)
        mock_result.scalar_one_or_none.return_value = mock_analysis
        mock_result.scalars.return_value.all.return_value = []
        mock_session.execute = AsyncMock(return_value=mock_result)

        stage._log = AsyncMock()

        res = await stage.run_one(mock_session, "XAUUSD", bypass_prescreen=True)

        assert res["success"] is True
        assert res["symbol"] == "XAUUSD"
        assert res["analysis_id"] == 99
        assert res["decision"] == "buy"
        assert res["confidence"] == 0.9
        assert res["tool_calls_made"] == 5
        assert res["turns"] == 2

        assert stage._log.call_count == 1
        mock_run_agent.assert_awaited_once()

    @pytest.mark.asyncio
    @patch(
        "monika.application.analysis.calculators.adaptive_policy.AdaptiveRiskPolicy.get_effective_threshold",
        new_callable=AsyncMock,
        return_value=(7.0, "default"),
    )
    @patch("monika.infrastructure.providers.llm_factory.FallbackClientWrapper.run_agent", new_callable=AsyncMock)
    async def test_run_one_failure(self, mock_run_agent, mock_threshold):
        stage = PerAssetStage(get_test_settings())
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        stage._check_brief_freshness_and_quality = AsyncMock(return_value=(None, MagicMock(), []))
        stage._compute_ssvp_coherence = AsyncMock(return_value=None)
        stage._fetch_stage2_bundle = AsyncMock(return_value=(None, {}, False, ""))
        stage._fetch_gemini_precomputed = AsyncMock(return_value="")
        stage._check_minimum_data_quality = AsyncMock(return_value=(True, "ok"))
        stage._verify_data_currency = AsyncMock(return_value=(True, "ok"))
        stage._check_data_coherence_for_analysis = AsyncMock(return_value=(True, "ok"))
        stage._run_prescreen = AsyncMock(return_value=(True, "ok"))
        stage._execute_specialist_debate_pipeline = AsyncMock(return_value=("", {}, {}, {}))
        stage._get_performance_context = AsyncMock(return_value="")
        stage.primary_client.classify_json = AsyncMock(return_value={})

        mock_run_agent.return_value = {"success": False, "error": "API error"}

        mock_result = MagicMock()
        mock_analysis = MagicMock()
        from datetime import datetime, timezone

        mock_analysis.generated_at = datetime.now(timezone.utc)
        mock_analysis.confidence = 1.0
        mock_result.scalar_one_or_none.return_value = None
        mock_result.scalars.return_value.all.return_value = []
        mock_session.execute = AsyncMock(return_value=mock_result)

        stage._log = AsyncMock()

        res = await stage.run_one(mock_session, "XAUUSD", bypass_prescreen=True)

        assert res["success"] is False
        assert "error" in res
        assert res["symbol"] == "XAUUSD"

        assert stage._log.call_count == 1
        args, kwargs = stage._log.call_args
        assert args[0] == mock_session
        assert "FAILED" in args[1]
        assert kwargs.get("category") == "error"

    @pytest.mark.asyncio
    @patch("monika.core.primitives.clock.now", return_value=datetime(2026, 8, 19, 14, 0, 0, tzinfo=timezone.utc))
    @patch(
        "monika.infrastructure.llm.rate_limiting.claude_rate_limiter.ClaudeRateLimiter.acquire_session_slot",
        new_callable=AsyncMock,
    )
    @patch(
        "monika.application.analysis.prefetch.stage2_prefetcher.Stage2DataBundler.fetch_bundle",
        new_callable=AsyncMock,
        return_value=("", {}),
    )
    @patch("monika.infrastructure.providers.llm_factory.FallbackClientWrapper.run_agent", new_callable=AsyncMock)
    async def test_run_one_success_no_analysis(self, mock_run_agent, mock_fetch_bundle, mock_rate_limit, mock_clock):
        settings = get_test_settings()
        if "specialist_decomposition" in settings:
            settings["specialist_decomposition"]["enabled"] = False
        stage = PerAssetStage(settings)
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        stage._fetch_gemini_precomputed = AsyncMock(return_value="")
        stage._check_minimum_data_quality = AsyncMock(return_value=(True, "ok"))
        stage._check_data_coherence_for_analysis = AsyncMock(return_value=(True, "ok"))
        stage._verify_data_currency = AsyncMock(return_value=(True, "ok"))
        stage._haiku_prescreen = AsyncMock(return_value=(True, "go"))
        stage._run_prescreen = AsyncMock(return_value=(True, "go"))
        stage._get_performance_context = AsyncMock(return_value="")
        stage.primary_client.classify_json = AsyncMock(return_value={})
        mock_rec = MagicMock()
        mock_rec.id = 999
        mock_rec.decision = "wait"
        mock_rec.confidence = 0.0
        stage._recover_missing_analysis = AsyncMock(return_value=mock_rec)

        mock_run_agent.return_value = {
            "success": True,
            "tool_calls_made": 5,
            "turns": 2,
        }

        mock_result = MagicMock()
        # First call gets the brief, subsequent calls get None (analysis lookup, etc.)
        # Use a large count to handle any additional DB queries from new features
        mock_brief = MagicMock()
        from datetime import datetime, timezone

        import itertools

        mock_brief.generated_at = datetime.now(timezone.utc)
        mock_result.scalar_one_or_none.side_effect = itertools.chain([mock_brief], itertools.repeat(None))

        # Phase 4 update: mock for adaptive threshold
        mock_first = MagicMock()
        mock_first.total_trades = 0
        mock_first.winning_trades = 0
        mock_result.first.return_value = mock_first

        mock_session.execute = AsyncMock(return_value=mock_result)

        res = await stage.run_one(mock_session, "XAUUSD")

        assert res["success"] is True
        assert res["decision"] == "wait"

    @pytest.mark.asyncio
    @patch("monika.application.analysis.stages.per_asset.asyncio.sleep", new_callable=AsyncMock)
    async def test_run_all_parallel(self, mock_sleep):
        stage = PerAssetStage(get_test_settings())
        stage.run_parallel = True

        # mock context manager
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session

        mock_session_factory = MagicMock(return_value=mock_ctx)

        stage.run_one = AsyncMock(return_value={"success": True, "symbol": "MOCK"})

        res = await stage.run_all(mock_session_factory, ["XAUUSD", "EURUSD"])

        assert len(res) == 2
        assert "XAUUSD" in res
        assert "EURUSD" in res
        assert stage.run_one.call_count == 2

    @pytest.mark.asyncio
    @patch("monika.application.analysis.stages.per_asset.asyncio.sleep", new_callable=AsyncMock)
    async def test_run_all_sequential(self, mock_sleep):
        stage = PerAssetStage(get_test_settings())
        stage.run_parallel = False

        # mock context manager
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session

        mock_session_factory = MagicMock(return_value=mock_ctx)

        stage.run_one = AsyncMock(return_value={"success": True, "symbol": "MOCK"})

        res = await stage.run_all(mock_session_factory, ["XAUUSD", "EURUSD"])

        assert len(res) == 2
        assert "XAUUSD" in res
        assert "EURUSD" in res

        assert stage.run_one.call_count == 2
        assert mock_sleep.call_count == 2

    @pytest.mark.asyncio
    @patch("monika.application.analysis.stages.per_asset.asyncio.sleep", new_callable=AsyncMock)
    async def test_run_all_forwards_bypass_prescreen(self, mock_sleep):
        stage = PerAssetStage(get_test_settings())
        stage.run_parallel = False

        mock_session = create_mock_async_session()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_session_factory = MagicMock(return_value=mock_ctx)

        stage.run_one = AsyncMock(return_value={"success": True, "symbol": "XAUUSD"})

        res = await stage.run_all(mock_session_factory, ["XAUUSD"], bypass_prescreen=True)

        assert len(res) == 1
        stage.run_one.assert_called_once()
        _, kwargs = stage.run_one.call_args
        assert kwargs.get("bypass_prescreen") is True

    @pytest.mark.asyncio
    async def test_log(self):
        stage = PerAssetStage(get_test_settings())
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()

        await stage._log(mock_session, "test desc", "test cat")

        mock_session.add.assert_called_once()
        args, kwargs = mock_session.add.call_args
        assert isinstance(args[0], ActivityLog)
        assert args[0].description == "test desc"
        assert args[0].category == "test cat"

        mock_session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_log_exception(self):
        stage = PerAssetStage(get_test_settings())
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock(side_effect=Exception("DB error"))

        result = await stage._log(mock_session, "test")
        assert result is None
        mock_session.add.assert_called_once()
        mock_session.commit.assert_not_awaited()

    @pytest.mark.asyncio
    @patch(
        "monika.application.analysis.stages.per_asset.clock.now",
        return_value=datetime(2026, 8, 25, 12, 0, 0, tzinfo=timezone.utc),
    )
    @patch("monika.application.validation.data_validator.check_data_coherence", new_callable=AsyncMock)
    async def test_check_data_coherence_for_analysis_success(self, mock_coherence, mock_clock):
        stage = PerAssetStage(get_test_settings())
        mock_session = create_mock_async_session()
        mock_coherence.return_value = {"coherent": True, "issues": []}

        # Mock ATR row
        mock_atr = MagicMock()
        mock_atr.value_json = '{"atr": 15.5}'
        mock_atr.timestamp = datetime(2026, 8, 25, 10, 0, 0, tzinfo=timezone.utc)

        # Mock VIX row (datetime object)
        mock_vix = MagicMock()
        mock_vix.date = datetime(2026, 8, 25, 0, 0, 0, tzinfo=timezone.utc)

        mock_result_atr1 = MagicMock()
        mock_result_atr1.scalar_one_or_none.return_value = mock_atr

        mock_result_atr2 = MagicMock()
        mock_result_atr2.scalar_one_or_none.return_value = mock_atr

        mock_result_vix = MagicMock()
        mock_result_vix.scalar_one_or_none.return_value = mock_vix

        mock_session.execute.side_effect = [mock_result_atr1, mock_result_atr2, mock_result_vix]

        ok, reason = await stage._check_data_coherence_for_analysis(mock_session, "XAUUSD")
        assert ok is True
        assert reason == "ok"

    @pytest.mark.asyncio
    @patch(
        "monika.application.analysis.stages.per_asset.clock.now",
        return_value=datetime(2026, 8, 25, 12, 0, 0, tzinfo=timezone.utc),
    )
    @patch("monika.application.validation.data_validator.check_data_coherence", new_callable=AsyncMock)
    async def test_check_data_coherence_for_analysis_vix_date_object(self, mock_coherence, mock_clock):
        stage = PerAssetStage(get_test_settings())
        mock_session = create_mock_async_session()
        mock_coherence.return_value = {"coherent": True, "issues": []}

        mock_atr = MagicMock()
        mock_atr.value_json = '{"atr": 15.5}'
        mock_atr.timestamp = datetime(2026, 8, 25, 10, 0, 0, tzinfo=timezone.utc)

        # Mock VIX row with datetime.date object (not datetime.datetime)
        mock_vix = MagicMock()
        mock_vix.date = date(2026, 8, 24)

        mock_result_atr1 = MagicMock()
        mock_result_atr1.scalar_one_or_none.return_value = mock_atr

        mock_result_atr2 = MagicMock()
        mock_result_atr2.scalar_one_or_none.return_value = mock_atr

        mock_result_vix = MagicMock()
        mock_result_vix.scalar_one_or_none.return_value = mock_vix

        mock_session.execute.side_effect = [mock_result_atr1, mock_result_atr2, mock_result_vix]

        ok, reason = await stage._check_data_coherence_for_analysis(mock_session, "XAUUSD")
        assert ok is True
        assert reason == "ok"

    @pytest.mark.asyncio
    @patch(
        "monika.application.analysis.stages.per_asset.clock.now",
        return_value=datetime(2026, 8, 25, 12, 0, 0, tzinfo=timezone.utc),
    )
    @patch("monika.application.validation.data_validator.check_data_coherence", new_callable=AsyncMock)
    async def test_check_data_coherence_for_analysis_vix_stale(self, mock_coherence, mock_clock):
        stage = PerAssetStage(get_test_settings())
        mock_session = create_mock_async_session()
        mock_coherence.return_value = {"coherent": True, "issues": []}

        mock_atr = MagicMock()
        mock_atr.value_json = '{"atr": 15.5}'
        mock_atr.timestamp = datetime(2026, 8, 25, 10, 0, 0, tzinfo=timezone.utc)

        # Mock VIX row 7 days old
        mock_vix = MagicMock()
        mock_vix.date = date(2026, 8, 18)

        mock_result_atr1 = MagicMock()
        mock_result_atr1.scalar_one_or_none.return_value = mock_atr

        mock_result_atr2 = MagicMock()
        mock_result_atr2.scalar_one_or_none.return_value = mock_atr

        mock_result_vix = MagicMock()
        mock_result_vix.scalar_one_or_none.return_value = mock_vix

        mock_session.execute.side_effect = [mock_result_atr1, mock_result_atr2, mock_result_vix]

        ok, reason = await stage._check_data_coherence_for_analysis(mock_session, "XAUUSD")
        assert ok is False
        assert "VIX data is 7 days old" in reason

    @pytest.mark.asyncio
    @patch(
        "monika.application.analysis.stages.per_asset.clock.now",
        return_value=datetime(2026, 8, 25, 12, 0, 0, tzinfo=timezone.utc),
    )
    @patch("monika.application.validation.data_validator.check_data_coherence", new_callable=AsyncMock)
    async def test_check_data_coherence_for_analysis_missing_vix(self, mock_coherence, mock_clock):
        stage = PerAssetStage(get_test_settings())
        mock_session = create_mock_async_session()
        mock_coherence.return_value = {"coherent": True, "issues": []}

        mock_atr = MagicMock()
        mock_atr.value_json = '{"atr": 15.5}'
        mock_atr.timestamp = datetime(2026, 8, 25, 10, 0, 0, tzinfo=timezone.utc)

        mock_result_atr1 = MagicMock()
        mock_result_atr1.scalar_one_or_none.return_value = mock_atr

        mock_result_atr2 = MagicMock()
        mock_result_atr2.scalar_one_or_none.return_value = mock_atr

        mock_result_vix = MagicMock()
        mock_result_vix.scalar_one_or_none.return_value = None

        mock_session.execute.side_effect = [mock_result_atr1, mock_result_atr2, mock_result_vix]

        ok, reason = await stage._check_data_coherence_for_analysis(mock_session, "XAUUSD")
        assert ok is False
        assert "No VIX data" in reason

    def _setup_stage_for_run_one(self, settings=None):
        if settings is None:
            settings = get_test_settings()
        stage = PerAssetStage(settings)
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        stage._check_brief_freshness_and_quality = AsyncMock(return_value=(None, MagicMock(), []))
        stage._compute_ssvp_coherence = AsyncMock(return_value=None)
        stage._fetch_stage2_bundle = AsyncMock(return_value=(None, {}, False, ""))
        stage._fetch_gemini_precomputed = AsyncMock(return_value="")
        stage._check_minimum_data_quality = AsyncMock(return_value=(True, "ok"))
        stage._verify_data_currency = AsyncMock(return_value=(True, "ok"))
        stage._check_data_coherence_for_analysis = AsyncMock(return_value=(True, "ok"))
        stage._run_prescreen = AsyncMock(return_value=(True, "ok"))
        stage._execute_specialist_debate_pipeline = AsyncMock(return_value=("", {}, {}, {}))
        stage._get_symbol_sl_streak = AsyncMock(return_value=0)
        stage._get_performance_context = AsyncMock(return_value="")
        stage._run_second_opinion_check = AsyncMock(return_value={"agree": True})
        stage.primary_client.classify_json = AsyncMock(return_value={})
        stage._log = AsyncMock()

        mock_result = MagicMock()
        mock_analysis = MagicMock()
        mock_analysis.id = 99
        mock_analysis.decision = "buy"
        mock_analysis.confidence = 0.9
        mock_analysis.confluence_score = 10
        mock_analysis.priced_in_score = 0
        mock_analysis.stop_loss = 1900.0
        mock_analysis.take_profit = 2100.0
        mock_analysis.entry_zone = None
        mock_analysis.entry_price = 2000.0
        mock_analysis.rationale = "good buy"
        mock_analysis.generated_at = datetime.now(timezone.utc)
        mock_result.scalar_one_or_none.return_value = mock_analysis
        mock_result.scalars.return_value.all.return_value = []
        mock_session.execute = AsyncMock(return_value=mock_result)

        return stage, mock_session

    @pytest.mark.asyncio
    @patch(
        "monika.application.analysis.calculators.adaptive_policy.AdaptiveRiskPolicy.get_effective_threshold",
        new_callable=AsyncMock,
        return_value=(7.0, "default"),
    )
    @patch("monika.infrastructure.providers.llm_factory.FallbackClientWrapper.run_agent", new_callable=AsyncMock)
    @patch(
        "monika.application.analysis.calculators.technical_regime_calculator.compute_bollinger_donchian_chop",
        new_callable=AsyncMock,
    )
    async def test_run_one_volatility_regime_gate_chop_block_true(self, mock_chop, mock_run_agent, mock_threshold):
        mock_chop.return_value = {
            "chop_block": True,
            "reason": "BB width percentile 12.5% <= 25% with no Donchian breakout (range squeeze)",
        }
        mock_run_agent.return_value = {"success": True, "tool_calls_made": 1, "turns": 1}

        stage, mock_session = self._setup_stage_for_run_one()
        res = await stage.run_one(mock_session, "XAUUSD", bypass_prescreen=True)

        assert res["success"] is True
        mock_chop.assert_any_await(mock_session, "XAUUSD", "H4", stage.settings)
        mock_run_agent.assert_awaited_once()
        _, kwargs = mock_run_agent.call_args
        user_message = kwargs["user_message"]
        assert "[VOLATILITY REGIME GATE — ACTIVE (deterministic)]" in user_message
        assert "BB width percentile 12.5% <= 25% with no Donchian breakout (range squeeze)" in user_message
        assert "Market-order BUY/SELL will be rejected" in user_message
        assert (
            "The only acceptable submissions are a structural limit/pullback/breakout entry at a confirmed level (OB/FVG/sweep) with explicit entry price and confluence_score >= 5, or decision='wait'"
            in user_message
        )

    @pytest.mark.asyncio
    @patch(
        "monika.application.analysis.calculators.adaptive_policy.AdaptiveRiskPolicy.get_effective_threshold",
        new_callable=AsyncMock,
        return_value=(7.0, "default"),
    )
    @patch("monika.infrastructure.providers.llm_factory.FallbackClientWrapper.run_agent", new_callable=AsyncMock)
    @patch(
        "monika.application.analysis.calculators.technical_regime_calculator.compute_bollinger_donchian_chop",
        new_callable=AsyncMock,
    )
    async def test_run_one_volatility_regime_gate_chop_block_false(self, mock_chop, mock_run_agent, mock_threshold):
        mock_chop.return_value = {
            "chop_block": False,
            "reason": "normal_volatility",
        }
        mock_run_agent.return_value = {"success": True, "tool_calls_made": 1, "turns": 1}

        stage, mock_session = self._setup_stage_for_run_one()
        res = await stage.run_one(mock_session, "XAUUSD", bypass_prescreen=True)

        assert res["success"] is True
        mock_chop.assert_any_await(mock_session, "XAUUSD", "H4", stage.settings)
        mock_run_agent.assert_awaited_once()
        _, kwargs = mock_run_agent.call_args
        user_message = kwargs["user_message"]
        assert "[VOLATILITY REGIME GATE — ACTIVE (deterministic)]" not in user_message

    @pytest.mark.asyncio
    @patch(
        "monika.application.analysis.calculators.adaptive_policy.AdaptiveRiskPolicy.get_effective_threshold",
        new_callable=AsyncMock,
        return_value=(7.0, "default"),
    )
    @patch("monika.infrastructure.providers.llm_factory.FallbackClientWrapper.run_agent", new_callable=AsyncMock)
    @patch(
        "monika.application.analysis.calculators.technical_regime_calculator.compute_bollinger_donchian_chop",
        new_callable=AsyncMock,
        return_value={"chop_block": False},
    )
    async def test_run_one_volatility_regime_gate_flag_disabled(self, mock_chop, mock_run_agent, mock_threshold):
        settings = get_test_settings()
        settings.setdefault("trading", {}).setdefault("edge_strategy", {})["volatility_regime"] = {"enabled": False}
        mock_run_agent.return_value = {"success": True, "tool_calls_made": 1, "turns": 1}

        stage, mock_session = self._setup_stage_for_run_one(settings=settings)
        res = await stage.run_one(mock_session, "XAUUSD", bypass_prescreen=True)

        assert res["success"] is True
        assert not any(
            c.args == (mock_session, "XAUUSD", "H4", stage.settings) and not c.kwargs for c in mock_chop.await_args_list
        )
        mock_run_agent.assert_awaited_once()
        _, kwargs = mock_run_agent.call_args
        user_message = kwargs["user_message"]
        assert "[VOLATILITY REGIME GATE — ACTIVE (deterministic)]" not in user_message

    @pytest.mark.asyncio
    @patch(
        "monika.application.analysis.calculators.adaptive_policy.AdaptiveRiskPolicy.get_effective_threshold",
        new_callable=AsyncMock,
        return_value=(7.0, "default"),
    )
    @patch("monika.infrastructure.providers.llm_factory.FallbackClientWrapper.run_agent", new_callable=AsyncMock)
    @patch(
        "monika.application.analysis.calculators.technical_regime_calculator.compute_bollinger_donchian_chop",
        new_callable=AsyncMock,
    )
    async def test_run_one_volatility_regime_gate_calculator_raises(self, mock_chop, mock_run_agent, mock_threshold):
        mock_chop.side_effect = RuntimeError("db connection dropped")
        mock_run_agent.return_value = {"success": True, "tool_calls_made": 1, "turns": 1}

        stage, mock_session = self._setup_stage_for_run_one()
        res = await stage.run_one(mock_session, "XAUUSD", bypass_prescreen=True)

        assert res["success"] is True
        mock_chop.assert_any_await(mock_session, "XAUUSD", "H4", stage.settings)
        mock_run_agent.assert_awaited_once()
        _, kwargs = mock_run_agent.call_args
        user_message = kwargs["user_message"]
        assert "[VOLATILITY REGIME GATE — ACTIVE (deterministic)]" not in user_message

    def test_stage2_prompts_and_tool_schema_harmonized_bracket_and_equilibrium(self):
        from monika.application.analysis.tools.definitions.trading import SUBMIT_ASSET_ANALYSIS

        stage = PerAssetStage(get_test_settings())
        prompt_tuple, abort_res = stage._compose_stage2_system_prompt(
            symbol="EURUSD",
            cot_code="099741",
            effective_threshold=7,
            tool_order_guidance="Use pre-fetched context.",
        )
        assert abort_res is None
        combined_sys_prompt = "\n".join(prompt_tuple) if isinstance(prompt_tuple, tuple) else str(prompt_tuple)
        assert "adopted_bracket" in combined_sys_prompt
        assert "LONG_OPTION_A" in combined_sys_prompt
        assert "SHORT_OPTION_B" in combined_sys_prompt
        assert "Market order execution is STRICTLY PROHIBITED" not in combined_sys_prompt

        user_msg = stage._build_user_message("EURUSD")
        assert "adopted_bracket" in user_msg
        assert "LONG_OPTION_A" in user_msg
        assert "SHORT_OPTION_B" in user_msg
        assert "Market order execution is STRICTLY PROHIBITED" not in user_msg

        trimmed_msg = stage._build_trimmed_user_message("EURUSD")
        assert "adopted_bracket" in trimmed_msg
        assert "LONG_OPTION_A" in trimmed_msg
        assert "SHORT_OPTION_B" in trimmed_msg

        tool_desc = SUBMIT_ASSET_ANALYSIS["description"]
        assert "adopted_bracket" in tool_desc
        assert "LONG_OPTION_A" in tool_desc
        assert "SHORT_OPTION_B" in tool_desc
        props = SUBMIT_ASSET_ANALYSIS["input_schema"]["properties"]
        assert "LONG_OPTION_A" in props["adopted_bracket"]["description"]
        assert "20-point rubric" in props["confluence_score"]["description"]

    @pytest.mark.asyncio
    async def test_dealing_range_d1_primary_with_h4_fallback(self):
        from monika.infrastructure.database.models import PriceOHLCV

        stage = PerAssetStage(get_test_settings())
        mock_session = create_mock_async_session()
        base_ts = datetime(2026, 10, 30, tzinfo=timezone.utc)

        # Seed only 2 D1 bars (< 5) and 10 H4 bars to trigger the H4 fallback
        d1_bars = [
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="D1",
                timestamp=base_ts,
                open=1.0800,
                high=1.0900,
                low=1.0700,
                close=1.0850,
                volume=100.0,
            )
            for _ in range(2)
        ]
        h4_bars = [
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H4",
                timestamp=base_ts,
                open=1.0800,
                high=1.1000 if idx == 0 else 1.0900,
                low=1.0600 if idx == 1 else 1.0750,
                close=1.0800,
                volume=100.0,
            )
            for idx in range(10)
        ]

        row_mock = MagicMock()
        row_mock.total_trades = 0
        row_mock.winning_trades = 0

        def execute_side_effect(*args, **kwargs):
            query_obj = args[0]
            try:
                query = str(query_obj.compile(compile_kwargs={"literal_binds": True})).lower()
            except Exception:
                query = str(query_obj).lower()
            res = MagicMock()
            res.first.return_value = row_mock
            if "price_ohlcv" in query:
                if "timeframe = 'd1'" in query and "limit 20" in query:
                    res.scalars.return_value.all.return_value = d1_bars
                elif "timeframe = 'h4'" in query and "limit 20" in query:
                    res.scalars.return_value.all.return_value = h4_bars
                else:
                    res.scalars.return_value.all.return_value = []
            else:
                res.scalar_one_or_none.return_value = None
                res.scalars.return_value.all.return_value = []
            return res

        mock_session.execute = AsyncMock(side_effect=execute_side_effect)
        with patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={"sweep_detected": False}),
        ):
            blocks = await stage._build_stage2_context_blocks(
                session=mock_session,
                symbol="EURUSD",
                brief_check=None,
                start_time=base_ts,
                extra_context=None,
                stage1_confidence=0.70,
                coherence_injection="",
            )

        anchor_block = next((b[1] for b in blocks if b[0] == "TARGET ASSET MACRO ANCHOR"), None)
        assert anchor_block is not None
        assert "High=1.10000, Low=1.06000, Close=1.08000" in anchor_block
        assert "Range Position Ratio: 0.50 (EQUILIBRIUM REGIME)" in anchor_block
