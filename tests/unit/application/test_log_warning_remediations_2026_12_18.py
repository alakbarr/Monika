"""Regression tests for the 2026-12-18 log warnings and second-pass audit remediations."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from monika.application.agent.harness.tool_deep_repair import deep_repair_tool_arguments
from monika.application.analysis.prefetch.stage2_prefetcher import Stage2DataBundler
from monika.application.analysis.tools.executor import ToolExecutor
from monika.application.analysis.tools.handlers.market_data_handlers.technicals import (
    _build_atr_payload,
    _extract_positive_atr_value,
    handle_get_atr,
)
from monika.application.analysis.tools.mixins.submission_bracket_validator import SubmissionBracketValidator
from monika.application.services.technical_indicator_service import TechnicalIndicatorService
from monika.core.container import ServiceContainer, get_container
from monika.core.errors.taxonomy.reasons import FailoverReason
from monika.core.llm.json_parsing import extract_and_parse_json
from monika.core.validation.tool_response_validator import ToolResponseValidator
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
    GeminiQuotaExhaustedError,
    GeminiRateLimiter,
)
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.providers.failover.slot_runner import handle_slot_exception
from monika.infrastructure.providers.gemini.auth_cooldown import execute_with_gemini_lease
from monika.infrastructure.providers.gemini.client import GeminiProvider
from monika.infrastructure.providers.provider_failover_classifier import classify_error


@pytest.mark.asyncio
async def test_gemini_503_overload_shield_and_immediate_failover(monkeypatch: pytest.MonkeyPatch) -> None:
    """5 consecutive 503s trip model overload shield, tag model_overloaded, and slot_runner fails over immediately."""
    GeminiProvider.clear_cooldowns()
    try:
        # 1. mark_model_overload ignores empty/non-positive, sets shield for positive cooldown
        GeminiRateLimiter.mark_model_overload("", 15.0)
        GeminiRateLimiter.mark_model_overload("gemini-3.5-flash-lite", 0.0)
        assert not GeminiRateLimiter._model_overload_until

        limiter = GeminiRateLimiter()
        with patch("monika.infrastructure.providers.gemini.auth_cooldown.asyncio.sleep", new_callable=AsyncMock):
            with pytest.raises(APIStatusError) as exc_info:
                await execute_with_gemini_lease(
                    provider_obj=None,
                    model="gemini-3.5-flash-lite",
                    candidate_keys=["k1", "k2", "k3", "k4", "k5"],
                    tier="free",
                    estimated_tokens=50,
                    task_role="specialist_technical",
                    method_name="generate",
                    attempt_fn=AsyncMock(side_effect=APIStatusError(status=503, body="high demand")),
                    rate_limiter_cls=lambda _s: limiter,
                    timeout_seconds=60.0,
                )
        assert getattr(exc_info.value, "model_overloaded", False) is True

        # 2. Subsequent acquire_lease during shield raises GeminiQuotaExhaustedError(reason='server_overload')
        with pytest.raises(GeminiQuotaExhaustedError) as q_exc:
            await limiter.acquire_lease("gemini-3.5-flash-lite", ["k1"], task_role="specialist_technical")
        assert q_exc.value.exhaustion_reason == "server_overload"
        reason, detail = classify_error(q_exc.value)
        assert reason == FailoverReason.MODEL_OVERLOADED
        assert "overload shield" in detail

        # 3. slot_runner immediately fails over for Gemini non-hot-path role when fallbacks exist
        wrapper = SimpleNamespace(
            task_role="specialist_technical",
            fallbacks=["gemini-3.1-flash-lite"],
            _candidate_skipper=SimpleNamespace(record_failure=lambda *a, **kw: None),
            _identity_for_slot=lambda *a, **kw: "id",
            _slot_cooldowns={},
            _slot_cooldown_models={},
            _slot_cooldown_reasons={},
            _slot_backoff_count={},
        )
        client = SimpleNamespace(thinking_level="low")
        should_retry, _, _, failed_meta = await handle_slot_exception(
            wrapper,
            client,
            "primary",
            "gemini-3.5-flash-lite",
            "gemini",
            "generate",
            {},
            0,
            exc_info.value,
        )
        assert should_retry is False
        assert failed_meta is not None and failed_meta["reason"] == "model_overloaded"
    finally:
        GeminiProvider.clear_cooldowns()


def test_get_atr_helpers_and_payload_variants() -> None:
    """_extract_positive_atr_value and _build_atr_payload cover custom period and invalid numeric inputs."""
    assert _extract_positive_atr_value({"value": "bad-num"}) is None
    assert _extract_positive_atr_value({"atr": float("nan")}) is None
    assert _extract_positive_atr_value({"atr_14": 1.25}) == 1.25
    assert _extract_positive_atr_value(True) is None
    custom_payload = _build_atr_payload("EURUSD", "H1", 7, 0.0021)
    assert custom_payload["atr_7"] == 0.0021 and "atr_14" not in custom_payload


@pytest.mark.asyncio
async def test_get_atr_db_corrupt_vs_ohlcv_onthefly_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """handle_get_atr fails closed on corrupt DB row and computes on-the-fly from OHLCV when DB row is absent."""
    import monika.application.analysis.tools.handlers.market_data_handlers.technicals as tech_mod
    import monika.application.services.technical_indicator_service as tis_mod

    df_bars = pd.DataFrame(
        {
            "open": [100.0 + i * 0.2 for i in range(25)],
            "high": [101.5 + i * 0.2 for i in range(25)],
            "low": [99.5 + i * 0.2 for i in range(25)],
            "close": [100.5 + i * 0.2 for i in range(25)],
            "volume": [100.0] * 25,
        }
    )

    class EmptySnapSvc:
        def __init__(self, *_a: object, **_kw: object) -> None:
            pass

        async def get_snapshot(self, *_a: object) -> dict[str, object]:
            return {}

        async def _load_ohlcv(self, *_a: object) -> pd.DataFrame:
            return df_bars

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", EmptySnapSvc)

    # 1. No DB row -> on-the-fly compute_atr succeeds with atr_14 & passes ToolResponseValidator
    monkeypatch.setattr(
        tech_mod,
        "_market_store",
        lambda: SimpleNamespace(get_latest_technical_indicator=AsyncMock(return_value=None)),
    )
    res_ok = await handle_get_atr({"symbol": "BTCUSD", "timeframe": "M30"}, session=object())
    assert res_ok["atr_14"] > 0.0 and res_ok["atr"] == res_ok["atr_14"]
    _, v_ok, v_err = ToolResponseValidator.validate_and_sanitize("get_atr", res_ok)
    assert v_ok and v_err == ""

    # 2. DB raises / returns corrupt row -> fails closed as unavailable (never masks corruption)
    monkeypatch.setattr(
        tech_mod,
        "_market_store",
        lambda: SimpleNamespace(get_latest_technical_indicator=AsyncMock(side_effect=RuntimeError("db fail"))),
    )
    res_corrupt = await handle_get_atr({"symbol": "BTCUSD", "timeframe": "H4"}, session=object())
    assert res_corrupt["status"] == "unavailable" and res_corrupt["atr"] is None

    # 3. _load_ohlcv failure + flat zero-ATR series in on-the-fly path -> clean unavailable
    class BrokenOhlcvSvc(EmptySnapSvc):
        async def _load_ohlcv(self, *_a: object) -> pd.DataFrame:
            raise RuntimeError("ohlcv fail")

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", BrokenOhlcvSvc)
    monkeypatch.setattr(
        tech_mod,
        "_market_store",
        lambda: SimpleNamespace(get_latest_technical_indicator=AsyncMock(return_value=None)),
    )
    res_fail = await handle_get_atr({"symbol": "BTCUSD", "timeframe": "M30"}, session=object())
    assert res_fail["status"] == "unavailable"

    class FlatOhlcvSvc(EmptySnapSvc):
        async def _load_ohlcv(self, *_a: object) -> pd.DataFrame:
            return pd.DataFrame({"open": [10.0] * 25, "high": [10.0] * 25, "low": [10.0] * 25, "close": [10.0] * 25})

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", FlatOhlcvSvc)
    res_flat = await handle_get_atr({"symbol": "BTCUSD", "timeframe": "M30"}, session=object())
    assert res_flat["status"] == "unavailable"

    # 4. Non-exception non-positive DB row triggers saw_corrupt_row = True
    monkeypatch.setattr(
        tech_mod,
        "_market_store",
        lambda: SimpleNamespace(
            get_latest_technical_indicator=AsyncMock(
                return_value=SimpleNamespace(value_json=json.dumps({"value": -1.0}))
            )
        ),
    )
    res_neg = await handle_get_atr({"symbol": "BTCUSD", "timeframe": "H4"}, session=object())
    assert res_neg["status"] == "unavailable"


@pytest.mark.asyncio
async def test_technical_indicator_service_m30_causal_resampling_and_prefetch_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TechnicalIndicatorService resamples M15 -> M30 causally and Stage2Prefetcher reuses cached workspace DFs."""
    now = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    idx_m15 = pd.date_range(end=now, periods=50, freq="15min", tz="UTC")
    # Provide unsorted M15 without volume column to exercise sort + volume backfill branches
    raw_m15 = pd.DataFrame(
        {
            "open": [2400.0 + i for i in range(50)],
            "high": [2402.0 + i for i in range(50)],
            "low": [2399.0 + i for i in range(50)],
            "close": [2401.0 + i for i in range(50)],
        },
        index=idx_m15[::-1],
    )

    async def fake_load_raw(symbol: str, tf: str, **_kw: object) -> pd.DataFrame | None:
        if tf == "M15":
            return raw_m15
        if tf in ("D1", "H4", "H1"):
            return raw_m15.iloc[:30].copy()
        return None

    store_stub = SimpleNamespace(load_ohlcv_raw=AsyncMock(side_effect=fake_load_raw))
    svc = TechnicalIndicatorService(session=None, settings={}, store=store_stub)
    monkeypatch.setattr(
        "monika.domain.market.market_data_bus.MarketDataBus.get_instance",
        lambda: SimpleNamespace(get_candles_df=lambda *a, **kw: None),
    )

    ws = await svc.compute_multi_tf_workspace_summary("XAUEUR", {"timeframe": "M30"})
    assert ws["primary_timeframe"] == "M30"
    assert ws["timeframes"]["M30"]["indicators"]
    cached_m30 = svc.get_cached_workspace_df("XAUEUR", "M30")
    assert cached_m30 is not None and len(cached_m30) >= 20 and "volume" in cached_m30.columns

    # Monotonic sorted M15 WITH volume served directly from MarketDataBus
    sorted_m15 = raw_m15.sort_index().copy()
    sorted_m15["volume"] = 50.0
    monkeypatch.setattr(
        "monika.domain.market.market_data_bus.MarketDataBus.get_instance",
        lambda: SimpleNamespace(get_candles_df=lambda sym, tf, **_kw: sorted_m15 if tf == "M15" else None),
    )
    m30_bus = await svc._load_resampled_m30_from_m15("XAUEUR", 500, now)
    assert m30_bus is not None and float(m30_bus["volume"].iloc[-1]) > 0.0
    monkeypatch.setattr(
        "monika.domain.market.market_data_bus.MarketDataBus.get_instance",
        lambda: SimpleNamespace(get_candles_df=lambda *a, **kw: None),
    )

    # Empty M15 also handled gracefully returning None
    empty_store = SimpleNamespace(load_ohlcv_raw=AsyncMock(return_value=None))
    svc_empty = TechnicalIndicatorService(session=None, settings={}, store=empty_store)
    assert await svc_empty._load_resampled_m30_from_m15("XAUEUR", 500, now) is None

    # Empty after resample (all NaN close) handled gracefully
    nan_df = pd.DataFrame({"open": [1.0], "high": [1.0], "low": [1.0], "close": [float("nan")]}, index=idx_m15[:1])
    nan_store = SimpleNamespace(load_ohlcv_raw=AsyncMock(return_value=nan_df))
    svc_nan = TechnicalIndicatorService(session=None, settings={}, store=nan_store)
    assert await svc_nan._load_resampled_m30_from_m15("XAUEUR", 500, now) is None


@pytest.mark.asyncio
async def test_stage2_prefetcher_reuses_workspace_cache_and_falls_back_to_h4(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stage2Prefetcher reuses cached workspace DFs without double-loading M30 and falls back to H4 when sparse."""
    now = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    idx_h4 = pd.date_range(end=now, periods=30, freq="4h", tz="UTC")
    df_h4 = pd.DataFrame(
        {"open": [100.0] * 30, "high": [102.0] * 30, "low": [99.0] * 30, "close": [101.0] * 30, "volume": [10.0] * 30},
        index=idx_h4,
    )
    df_m30_sparse = df_h4.iloc[:5].copy()

    load_calls: list[str] = []

    class FakeTechSvc:
        def __init__(self, *_a: object, **_kw: object) -> None:
            self._cache: dict[tuple[str, str], pd.DataFrame] = {
                ("XAUEUR", "M30"): df_m30_sparse,
                ("XAUEUR", "H4"): df_h4,
            }

        def get_cached_workspace_df(self, sym: str, tf: str) -> pd.DataFrame | None:
            return self._cache.get((sym.upper(), tf.upper()))

        async def compute_multi_tf_workspace_summary(self, sym: str, cfg: dict) -> dict:
            return {"primary_timeframe": "M30", "timeframes": {"M30": {"bias": "NEUTRAL"}}}

        async def _load_ohlcv(self, sym: str, tf: str) -> pd.DataFrame | None:
            load_calls.append(tf)
            return df_h4 if tf in ("H4", "D1", "H1", "M15") else None

    import monika.application.analysis.prefetch.stage2_prefetcher as s2_mod

    monkeypatch.setattr(
        "monika.application.services.technical_indicator_service.TechnicalIndicatorService", FakeTechSvc
    )
    monkeypatch.setattr(
        "monika.application.analytics.chart_generator.generate_configured_workspace_chart_async",
        AsyncMock(return_value=(SimpleNamespace(getvalue=lambda: b"pngbytes"), None)),
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.domain.multimodal_tools.VisionImageProcessor.clamp_image_to_budget",
        lambda b: (b, "image/png"),
    )
    monkeypatch.setattr(
        "monika.application.analysis.validators.multi_tf_chart_renderer.render_multi_tf_chart_png",
        lambda sym, bars_by_tf=None: ("", {}),
    )

    monkeypatch.setattr(
        "monika.application.analysis.validators.core_data_validator.CoreDataValidator.validate_and_fetch_core_data",
        AsyncMock(return_value=(True, {}, [])),
    )
    monkeypatch.setattr(
        "monika.application.validation.data_validator.validate_data_freshness",
        AsyncMock(return_value={"ready": True, "errors": [], "warnings": []}),
    )
    monkeypatch.setattr(
        "monika.application.validation.data_validator.check_data_coherence",
        AsyncMock(return_value={"coherent": True, "issues": []}),
    )
    monkeypatch.setattr(
        "monika.infrastructure.ml.timesfm_engine.TimesFMEngine.get_latest_forecast",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        s2_mod,
        "get_analysis_data_port",
        lambda _s: SimpleNamespace(resolve_chart_workspace_config=AsyncMock(return_value={"timeframe": "M30"})),
    )

    bundler = Stage2DataBundler(SimpleNamespace())
    bundler.executor.execute = AsyncMock(return_value={"status": "ok"})
    _, out = await bundler.fetch_bundle("XAUEUR")
    assert out["user_chart_vision_image"]["timeframe"] == "H4"
    assert "M30" not in load_calls

    # Also cover workspace summary lacking primary_tf entry and sparse H4 fallback
    class SparseBothTechSvc(FakeTechSvc):
        def __init__(self, *_a: object, **_kw: object) -> None:
            super().__init__(*_a, **_kw)
            self._cache = {("XAUEUR", "M30"): df_m30_sparse}

        async def compute_multi_tf_workspace_summary(self, sym: str, cfg: dict) -> dict:
            return {"primary_timeframe": "M30", "timeframes": {}}

        async def _load_ohlcv(self, sym: str, tf: str) -> pd.DataFrame | None:
            return df_m30_sparse if tf == "H4" else None

    monkeypatch.setattr(
        "monika.application.services.technical_indicator_service.TechnicalIndicatorService", SparseBothTechSvc
    )
    bundler2 = Stage2DataBundler(SimpleNamespace())
    bundler2.executor.execute = AsyncMock(return_value={"status": "ok"})
    _, out2 = await bundler2.fetch_bundle("XAUEUR")
    assert "user_chart_vision_image" not in out2


def test_json_parsing_preserves_outer_object_when_truncated_after_array() -> None:
    """Truncated JSON object containing a complete inner array recovers outer keys instead of {'items': [...]}."""
    truncated = (
        '{"directional_bias": "BULLISH", "confidence": "HIGH", '
        '"invalidation_condition": "Close below 44000", '
        '"key_evidence": ["H4 OB hold"], "analysis": "Long prose cut off'
    )
    parsed = extract_and_parse_json(truncated)
    assert parsed is not None
    assert parsed["directional_bias"] == "BULLISH"
    assert parsed["confidence"] == "HIGH"
    assert parsed["invalidation_condition"] == "Close below 44000"
    assert parsed["key_evidence"] == ["H4 OB hold"]
    assert "analysis" in parsed


@pytest.mark.asyncio
async def test_gemini_classify_json_lowers_thinking_on_retry_and_specialist_orders_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """classify_json lowers thinking_level_override to 'none' on attempt 2 and Specialist schema puts analysis last."""
    p = GeminiProvider(api_key="test-key", model="gemini-3.5-flash-lite", thinking_level="low")
    seen_overrides: list[object] = []

    async def fake_generate(prompt: str, **kwargs: object) -> str:
        seen_overrides.append(kwargs.get("thinking_level_override"))
        if len(seen_overrides) == 1:
            return '{"analysis": "only analysis"}'
        return json.dumps(
            {
                "directional_bias": "BULLISH",
                "confidence": "HIGH",
                "invalidation_condition": "Close < 44000",
                "key_evidence": ["OB"],
                "analysis": "concise",
            }
        )

    monkeypatch.setattr(p, "generate", fake_generate)
    out = await p.classify_json(
        "analyze",
        schema={
            "type": "object",
            "required": ["directional_bias", "confidence", "invalidation_condition", "key_evidence", "analysis"],
        },
    )
    assert out is not None and out["directional_bias"] == "BULLISH"
    assert seen_overrides == [None, "none"]


@pytest.mark.asyncio
async def test_submit_asset_analysis_limit_direction_m15_freshness_and_pydantic_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify limit direction guard, M15 staleness guard (weekend-aware), deep_repair partial override, and 3x Pydantic force WAIT."""
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)  # Wednesday UTC (forex + crypto open)
    sbv = SubmissionBracketValidator(lambda: SimpleNamespace())

    class FakeStore:
        def __init__(self, px: float, ts: datetime) -> None:
            self.px = px
            self.ts = ts

        async def get_ohlcv_count_and_latest_timestamp(self, **_kw: object) -> object:
            return SimpleNamespace(bar_count=20, latest_timestamp=self.ts)

        async def get_latest_price_close(self, **_kw: object) -> float:
            return self.px

    ctx = SimpleNamespace(session=object(), settings={"data_quality": {"max_ohlcv_age_hours": {"M15": 2.0}}})

    import monika.core.primitives.clock as clock

    with (
        patch.object(clock, "is_simulated", return_value=False) as mock_sim,
        patch.object(clock, "now", return_value=now) as mock_now,
    ):
        # 1. BUY limit > spot * 1.005 rejected with LIMIT_DIRECTION_INVALID; SELL limit < spot * 0.995 rejected
        err_buy: list[str] = []
        await sbv._check_limit_proximity(
            ctx,
            FakeStore(44437.8, now - timedelta(minutes=15)),
            "BTCUSD",
            {"type": "limit", "price": 46737.1},
            err_buy,
            decision="buy",
        )
        assert any("LIMIT_DIRECTION_INVALID" in e for e in err_buy)
        assert any("Maximum allowed deviation is 3%" in e for e in err_buy)

        err_sell: list[str] = []
        await sbv._check_limit_proximity(
            ctx,
            FakeStore(44437.8, now - timedelta(minutes=15)),
            "BTCUSD",
            {"type": "limit", "price": 43000.0},
            err_sell,
            decision="sell",
        )
        assert any("LIMIT_DIRECTION_INVALID" in e for e in err_sell)

        # 2. Stale M15 bar (> 2h on open market) rejected fail-closed
        err_stale: list[str] = []
        await sbv._check_limit_proximity(
            ctx,
            FakeStore(44437.8, now - timedelta(hours=10)),
            "BTCUSD",
            {"type": "limit", "price": 44000.0},
            err_stale,
            decision="buy",
        )
        assert any("STALE_M15_PRICE" in e for e in err_stale)

        # 3. Forex market closed on Saturday allows Friday M15 bar
        mock_now.return_value = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
        err_wknd: list[str] = []
        await sbv._check_limit_proximity(
            ctx,
            FakeStore(1.085, datetime(2026, 12, 18, 21, 0, tzinfo=UTC)),
            "EURUSD",
            {"type": "limit", "price": 1.084},
            err_wknd,
            decision="buy",
        )
        assert err_wknd == []

        # 4. Equity CFD market closed skip + open market check + None latest_timestamp + simulated skip + SL/TP fallback stale
        mock_now.return_value = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
        assert await sbv._check_m15_price_freshness(ctx, FakeStore(200.0, now - timedelta(hours=20)), "AAPL.US") is None
        mock_now.return_value = datetime(2026, 12, 16, 16, 0)  # naive UTC Wednesday US market open
        assert "STALE_M15_PRICE" in (
            await sbv._check_m15_price_freshness(ctx, FakeStore(200.0, now - timedelta(hours=20)), "AAPL.US") or ""
        )
        mock_now.return_value = datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
        assert (
            await sbv._check_m15_price_freshness(
                ctx,
                SimpleNamespace(
                    get_ohlcv_count_and_latest_timestamp=AsyncMock(return_value=SimpleNamespace(latest_timestamp=None))
                ),
                "BTCUSD",
            )
            is None
        )
        err_sltp_stale: list[str] = []
        await sbv._extract_and_check_prices(
            ctx,
            FakeStore(44437.8, now - timedelta(hours=10)),
            "BTCUSD",
            "buy",
            {"stop_loss": 43000.0, "take_profit": 46000.0, "invalidation": "inv"},
            err_sltp_stale,
        )
        assert any("STALE_M15_PRICE" in e for e in err_sltp_stale)
        mock_sim.return_value = True
        assert (
            await sbv._check_m15_price_freshness(ctx, FakeStore(44437.8, now - timedelta(hours=10)), "BTCUSD") is None
        )
        # Non-datetime latest_timestamp / non-numeric last_close (e.g., MagicMock in unit mocks) safely no-ops
        mock_sim.return_value = False
        mock_now.return_value = now
        magic_ts_store = SimpleNamespace(
            get_ohlcv_count_and_latest_timestamp=AsyncMock(return_value=SimpleNamespace(latest_timestamp=MagicMock())),
            get_latest_price_close=AsyncMock(return_value=MagicMock()),
        )
        assert await sbv._check_m15_price_freshness(ctx, magic_ts_store, "BTCUSD") is None
        err_magic: list[str] = []
        await sbv._check_limit_proximity(
            ctx, magic_ts_store, "BTCUSD", {"type": "limit", "price": 45000.0}, err_magic, decision="buy"
        )
        assert err_magic == []

    # 5. deep_repair preserves non-empty partial priced_in_override_justification for directional buy/sell when score >= 8
    partial_args = {
        "decision": "buy",
        "priced_in_score": 8,
        "priced_in_override_justification": {"override_reason": "Substantive reason"},
    }
    schema_sub = {
        "type": "object",
        "properties": {"priced_in_override_justification": {"type": ["object", "null"]}},
    }
    assert (
        deep_repair_tool_arguments(
            "submit_asset_analysis", partial_args, schema_sub, "'why_stage1_wrong' is a required property"
        )
        is False
    )
    assert partial_args["priced_in_override_justification"] == {"override_reason": "Substantive reason"}

    # 6. ToolExecutor 3x Pydantic ValidationError forces WAIT fail-closed via public store port
    from monika.domain.ports.tool_submission_store_port import ToolSubmissionStorePort

    created_payloads: list[Any] = []
    fake_store = MagicMock(spec=ToolSubmissionStorePort)
    fake_store.get_latest_fundamental_brief_id = AsyncMock(return_value=None)
    fake_store.get_system_config_value = AsyncMock(return_value=None)
    fake_store.get_latest_price_close = AsyncMock(return_value=44437.8)

    async def _capture_create(*, payload: Any, tx: object) -> int:
        created_payloads.append(payload)
        return 99

    fake_store.create_asset_analysis_and_flush = AsyncMock(side_effect=_capture_create)
    fake_store.cancel_superseded_pending_triggers = AsyncMock(return_value=0)
    fake_store.add_trade_trigger = AsyncMock(return_value=None)
    fake_store.commit_tx = AsyncMock(return_value=None)

    container = get_container()
    container.register_instance("tool_submission_store", fake_store)
    try:
        ex = ToolExecutor(session=object(), settings={"trading": {}}, symbol="BTCUSD")
        ex.submit_attempts = 2
        res_forced = await ex._tool_submit_asset_analysis(
            {
                "symbol": "BTCUSD",
                "decision": "buy",
                "confidence": 0.8,
                "rationale": "Missing SL/TP/override repeatedly",
                "priced_in_score": 8,
            }
        )
    finally:
        ServiceContainer.reset()
    assert res_forced["decision"] == "wait"
    assert len(created_payloads) == 1 and created_payloads[0].decision == "wait"
