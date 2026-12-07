"""Full statement and branch coverage tests for monika.core.analytics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from monika.core.analytics import paper_analytics, pricing, trade_metrics
from monika.core.analytics.pricing import (
    _FREE,
    CanonicalUsage,
    Price,
    PricingTier,
    cost_decimal_from_canonical,
    cost_from_canonical,
    cost_usd,
    cost_usd_decimal,
    get_price,
    infer_provider_from_model,
    is_free_tier,
    is_paid_model,
)
from monika.core.models.schema import ModelCatalogDocument, ModelSpec, PricingSpec, PricingTierSpec, ProviderSpec
from monika.core.models.store import ModelCatalogStore
from monika.core.analytics.trade_metrics import (
    binomial_confidence_interval,
    compute_closed_trade_metrics,
    is_trade_win,
)


def test_pricing_catalog_explicit_cache_write() -> None:
    p_explicit = Price(1.0, 0.1, 2.0, cache_write=1.75)
    assert p_explicit.effective_cache_write == 1.75
    p_default = Price(2.0, 0.2, 10.0)
    assert p_default.effective_cache_write == 2.5


def test_pricing_inference_tiers_and_canonical_usage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # infer_provider_from_model every branch
    assert infer_provider_from_model("") == "unknown"
    assert infer_provider_from_model("antigravity/claude-opus-5") == "antigravity"
    assert infer_provider_from_model("9r/deepseek-v3.2") == "9router"
    assert infer_provider_from_model("vertex/gemini-2.5-pro") == "vertex"
    assert infer_provider_from_model("gemini-2.5-flash") == "gemini"
    assert infer_provider_from_model("groq/compound") == "groq"
    assert infer_provider_from_model("claude-opus-5") == "anthropic"
    assert infer_provider_from_model("deepseek/deepseek-r1") == "deepseek"
    assert infer_provider_from_model("jev-latest") == "typesafe"
    assert infer_provider_from_model("gpt-5.6-sol") == "openai"
    assert infer_provider_from_model("ollama/llama3.2") == "ollama"
    assert infer_provider_from_model("openrouter/anthropic/claude-opus-5") == "openrouter"
    assert infer_provider_from_model("opencode/beam-free") == "opencode"
    assert infer_provider_from_model("muse-contributor") == "opencode"
    assert infer_provider_from_model("meta/contributor") == "unknown"
    assert infer_provider_from_model("brand-new-unknown") == "unknown"

    # is_paid_model provider variants (dict with values loop, empty dict, int, opencode, gemini, 9r, unknown)
    assert is_paid_model("gpt-5.6", provider={"fallback": "groq"}) is False
    assert is_paid_model("claude-opus-5", provider={}) is True
    assert is_paid_model("unknown-model", provider={"empty": "   ", "n": 123}) is True
    non_str_prov: object = 123
    assert is_paid_model("claude-opus-5", provider=non_str_prov) is True
    assert is_paid_model("claude-opus-5", provider="antigravity") is False
    assert is_paid_model("codex/gpt-5", provider="openai") is False
    assert is_paid_model("claude-opus-5", is_direct_free_tier=False) is True
    assert is_paid_model("claude-opus-5", is_direct_free_tier=True) is False
    assert is_paid_model("openrouter/free") is False
    assert is_paid_model("stealth/model-x") is False
    assert is_paid_model("9r/af/gpt-oss-120b") is False
    assert is_paid_model("9r/paid-custom-model", provider="9router") is True

    # opencode provider branches
    assert is_paid_model("opencode/beam-free", provider="opencode") is False
    assert is_paid_model("custom-model", provider={"provider": "opencode", "plan": "go"}) is False
    assert is_paid_model("custom-model", provider="opencode", plan="zen") is True

    # gemini provider branches
    assert is_paid_model("vertex/gemini-2.5-flash", provider="gemini") is True
    assert is_paid_model("gemini-2.5-flash", provider="gemini", plan="paid") is True
    assert is_paid_model("gemini-2.5-flash", provider="gemini") is False
    assert is_paid_model("gemini-2.5-pro", provider="gemini") is True
    assert is_paid_model("unknown-paid-fallback", provider="openai") is True
    assert is_free_tier("antigravity/claude") is True

    # get_price all branches
    assert get_price("") is _FREE
    assert get_price("antigravity/test") is _FREE
    claude_price = get_price("claude-opus-5")
    assert get_price("openrouter/anthropic/claude-opus-5") == claude_price
    assert get_price("proxy/openrouter/anthropic/claude-opus-5") == claude_price
    assert get_price("customproxy/af/gpt-oss-120b") is _FREE
    assert get_price("prefix/claude-opus-5") == claude_price
    assert get_price("my-wrapped-claude-opus-5-v1") == claude_price
    assert get_price("ollama/custom-local") is _FREE
    assert get_price("completely-missing-xyz-999") is _FREE

    # CanonicalUsage builders
    u = CanonicalUsage.from_counts(
        input_tokens=1000, output_tokens=200, cache_read_tokens=300, cache_creation_tokens=100
    )
    assert u.input_tokens == 600 and u.total_tokens == 1200
    u_uncached = CanonicalUsage.from_counts(
        input_tokens=1000, output_tokens=200, cache_read_tokens=300, input_is_uncached=True
    )
    assert u_uncached.input_tokens == 1000
    u_ant = CanonicalUsage.from_anthropic(
        SimpleNamespace(
            input_tokens=500, output_tokens=100, cache_read_input_tokens=200, cache_creation_input_tokens=50
        )
    )
    assert u_ant.input_tokens == 500
    u_oai_det = CanonicalUsage.from_openai(
        SimpleNamespace(
            prompt_tokens=500, completion_tokens=100, prompt_tokens_details=SimpleNamespace(cached_tokens=150)
        )
    )
    assert u_oai_det.input_tokens == 350 and u_oai_det.cache_read_tokens == 150
    u_oai_no = CanonicalUsage.from_openai(SimpleNamespace(prompt_tokens=500, completion_tokens=100))
    assert u_oai_no.cache_read_tokens == 0
    u_gem = CanonicalUsage.from_gemini(
        SimpleNamespace(prompt_token_count=400, candidates_token_count=80, cached_content_token_count=100)
    )
    assert u_gem.input_tokens == 300

    # cost_usd_decimal / canonical cost wrappers + tiered rates
    assert cost_usd_decimal("unpriced-zero-model", 100, 100) == Decimal("0.000000")
    assert cost_usd_decimal("claude-opus-5", 1000, 500, is_already_uncached=True) > Decimal("0")
    assert cost_decimal_from_canonical("claude-opus-5", u_ant) > Decimal("0")
    assert cost_from_canonical("claude-opus-5", u_ant) > 0.0

    tier_doc = ModelCatalogDocument(
        providers={"openrouter": ProviderSpec(id="openrouter", display_name="OpenRouter", kind="router")},
        models={
            "tiered-test-model": ModelSpec(
                id="tiered-test-model",
                provider="openrouter",
                wire_model="tiered-test-model",
                pricing=PricingSpec(
                    input_per_1m=2.0,
                    cached_read_per_1m=0.2,
                    output_per_1m=10.0,
                    cache_write_per_1m=3.0,
                    tier=PricingTierSpec(
                        threshold_tokens=1000, input_rate=4.0, cached_input_rate=0.4, output_rate=20.0
                    ),
                ),
            )
        },
    )
    models_file = tmp_path / "models.yaml"
    models_file.write_text(yaml.safe_dump(tier_doc.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    temp_store = ModelCatalogStore(models_path=models_file, seed_path=tmp_path / "seed.yaml")
    monkeypatch.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: temp_store))
    below_cost = cost_usd_decimal(
        "tiered-test-model", input_tokens=500, output_tokens=500, cached_tokens=200, is_already_uncached=True
    )
    above_cost = cost_usd_decimal(
        "tiered-test-model",
        input_tokens=2000,
        output_tokens=2000,
        cached_tokens=1500,
        cache_creation_tokens=500,
        is_already_uncached=True,
    )
    assert above_cost > below_cost


def test_trade_metrics_full_coverage() -> None:
    assert is_trade_win(None) is False
    assert is_trade_win({"pnl_pct": 1.5}) is True
    assert is_trade_win({"pnl_pct": -0.5}) is False
    assert is_trade_win({"pnl_pct": 0.0, "realized_pnl": Decimal("12.5")}) is True
    assert is_trade_win({"pnl_pct": float("nan"), "realized_pnl": Decimal("-5.0")}) is False
    assert is_trade_win({"pnl_pct": Decimal("sNaN"), "realized_pnl": Decimal("sNaN"), "exit_reason": "tp_hit"}) is True
    assert is_trade_win({"pnl_pct": 0, "realized_pnl": float("nan"), "exit_reason": "sl_hit"}) is False
    assert is_trade_win(SimpleNamespace(pnl_pct="bad", realized_pnl="bad", exit_reason=123)) is False

    empty = compute_closed_trade_metrics([])
    assert empty["total"] == 0 and empty["payoff_ratio"] == 1.0

    # Batch with valid win, non-finite pnl, bad string pnl, sl_hit loss, neutral zero exit
    records = [
        {"pnl_pct": 3.0, "exit_reason": "tp_hit"},
        SimpleNamespace(pnl_pct=float("inf"), exit_reason="tp_hit"),
        SimpleNamespace(pnl_pct="bad", exit_reason="manual"),
        {"pnl_pct": -1.5, "exit_reason": "sl_hit"},
    ]
    m1 = compute_closed_trade_metrics(records)
    assert m1["wins"] == 2 and m1["losses"] == 1 and m1["profit_factor"] == 2.0

    # Zero losses + positive win -> profit_factor capped 99.99 & payoff = round(avg_win, 2)
    m2 = compute_closed_trade_metrics([{"pnl_pct": 2.0, "exit_reason": "tp_hit"}])
    assert m2["profit_factor"] == 99.99 and m2["payoff_ratio"] == 2.0

    # Zero gross profit and zero gross loss
    m3 = compute_closed_trade_metrics([{"pnl_pct": 0.0, "exit_reason": "manual"}])
    assert m3["profit_factor"] == 0.0 and m3["payoff_ratio"] == 1.0

    # All losses (wins == 0)
    m4 = compute_closed_trade_metrics([{"pnl_pct": -2.0, "exit_reason": "sl_hit"}])
    assert m4["wins"] == 0 and m4["losses"] == 1 and m4["profit_factor"] == 0.0

    assert binomial_confidence_interval(0, 0) == (0.0, 1.0)
    lo95, hi95 = binomial_confidence_interval(5, 10, 0.95)
    lo90, hi90 = binomial_confidence_interval(5, 10, 0.90)
    assert lo95 < lo90 < hi90 < hi95


def test_paper_analytics_full_coverage() -> None:
    empty_stats = paper_analytics.aggregate_trade_statistics([])
    assert empty_stats["total_trades"] == 0
    assert paper_analytics.calculate_equity_curve([]) == {}

    # Grouping helpers directly (including falsy symbol / missing direction / non-market exits / zero payoffs)
    hist = [
        {"symbol": "", "direction": "BUY", "exit_reason": "tp_hit", "pnl_pct": 1.0},
        {"symbol": "EURUSD", "direction": "", "exit_reason": "tp_hit", "pnl_pct": 2.0},
        {"symbol": "EURUSD", "direction": "BUY", "exit_reason": "tp_hit", "pnl_pct": 2.0},
        {"symbol": "EURUSD", "direction": "BUY", "exit_reason": "sl_hit", "pnl_pct": -1.0},
        {"symbol": "GBPUSD", "direction": "SELL", "exit_reason": "manual", "pnl_pct": 0.0},
    ]
    by_sym = paper_analytics._group_by_symbol(hist)
    assert by_sym["EURUSD"]["payoff_ratio"] == 2.0
    assert by_sym["GBPUSD"]["payoff_ratio"] == 1.0
    assert by_sym["GBPUSD"]["win_rate"] == 0.0
    by_sd = paper_analytics._group_by_symbol_direction(hist)
    assert by_sd["GBPUSD_sell"]["win_rate"] == 0.0

    # All session buckets + multiple analyses filling same confluence & priced_in keys + durations
    base = datetime(2026, 3, 10, 0, 0, tzinfo=UTC)
    pairs = [
        (
            SimpleNamespace(
                symbol="XAUUSD",
                direction="BUY",
                exit_reason="tp_hit",
                pnl_pct=4.0,
                opened_at=base.replace(hour=2),
                closed_at=base.replace(hour=3),
            ),
            SimpleNamespace(confluence_score=8, priced_in_score=2),
        ),
        (
            SimpleNamespace(
                symbol="XAUUSD",
                direction="BUY",
                exit_reason="sl_hit",
                pnl_pct=-1.0,
                opened_at=base.replace(hour=9),
                closed_at=base.replace(hour=10),
            ),
            SimpleNamespace(confluence_score=8, priced_in_score=2),
        ),
        (
            SimpleNamespace(
                symbol="EURUSD",
                direction="SELL",
                exit_reason="tp_hit",
                pnl_pct=1.0,
                opened_at=base.replace(hour=14),
                closed_at=None,
            ),
            SimpleNamespace(confluence_score=None, priced_in_score=None),
        ),
        (
            SimpleNamespace(
                symbol="USDJPY",
                direction="BUY",
                exit_reason="sl_hit",
                pnl_pct=-1.5,
                opened_at=base.replace(hour=18),
                closed_at=base.replace(hour=19),
            ),
            None,
        ),
        (
            SimpleNamespace(
                symbol="AUDUSD",
                direction="SELL",
                exit_reason="tp_hit",
                pnl_pct=1.0,
                opened_at=base.replace(hour=22),
                closed_at=None,
            ),
            SimpleNamespace(confluence_score=7, priced_in_score=3),
        ),
        (
            SimpleNamespace(
                symbol="USDCAD", direction="BUY", exit_reason="manual", pnl_pct=0.0, opened_at=None, closed_at=None
            ),
            None,
        ),
    ]
    agg = paper_analytics.aggregate_trade_statistics(pairs)
    assert agg["total_trades"] == 6
    assert agg["by_confluence"]["8"]["total"] == 2
    assert agg["by_priced_in"]["pi_2"]["wins"] == 1
    assert agg["session_buckets"]["offpeak_21_00"]["wins"] == 1

    # Batch with zero wins, zero losses, zero market records
    neutral = [
        (
            SimpleNamespace(
                symbol="EURUSD", direction="BUY", exit_reason="manual", pnl_pct=0.0, opened_at=None, closed_at=None
            ),
            None,
        )
    ]
    agg_neutral = paper_analytics.aggregate_trade_statistics(neutral)
    assert agg_neutral["market_trades"] == 0 and agg_neutral["avg_rr_achieved"] == 0.0

    # calculate_equity_curve edge cases (pnl_pct=None, timestamps None, starting_equity=0 -> peak_equity=0)
    recs = [
        SimpleNamespace(
            symbol="EURUSD", direction="BUY", pnl_pct=10.0, opened_at=base, closed_at=base + timedelta(hours=1)
        ),
        SimpleNamespace(symbol="EURUSD", direction="SELL", pnl_pct=None, opened_at=None, closed_at=None),
    ]
    eq = paper_analytics.calculate_equity_curve(recs, starting_equity=1000.0)
    assert eq["final_equity"] == 1100.0
    eq_neg = paper_analytics.calculate_equity_curve(recs, starting_equity=-100.0)
    assert eq_neg["max_drawdown_pct"] == 0.0
