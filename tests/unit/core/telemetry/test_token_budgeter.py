"""
Unit tests for TokenBudgetManager in logging_observability/token_budgeter.py.
"""

import pytest
from monika.core.telemetry.token_budgeter import TokenBudgetManager, get_token_budgeter


def test_token_budgeter_singleton():
    tb1 = get_token_budgeter({"llm": {"daily_token_budget": 500_000}})
    tb2 = get_token_budgeter()
    assert tb1 is tb2
    assert tb1.daily_budget == 500_000


def test_subsystem_quotas():
    tb = TokenBudgetManager({"llm": {"daily_token_budget": 1_000_000}})
    assert tb.get_quota("stage1") == 200_000
    assert tb.get_quota("stage2") == 450_000
    assert tb.get_quota("debate") == 150_000
    assert tb.get_quota("schedulers") == 100_000
    assert tb.get_quota("reserve") == 100_000


def test_usage_tracking_and_degradation():
    tb = TokenBudgetManager({"llm": {"daily_token_budget": 100_000}})
    # stage1 quota = 20,000
    assert tb.get_degradation_tier("stage1") == "normal"
    assert tb.can_spend("stage1", 5000) is True

    # Spend 15,000 (75% of quota) -> tier becomes compressed
    tb.record_usage("stage1", prompt_tokens=10000, completion_tokens=5000, model="gemini-flash")
    assert tb.get_degradation_tier("stage1") == "compressed"

    # Spend another 3,500 (total 18,500 = 92.5% of quota) -> tier becomes degraded
    tb.record_usage("stage1", prompt_tokens=2000, completion_tokens=1500, model="gemini-flash")
    assert tb.get_degradation_tier("stage1") == "degraded"

    summary = tb.get_budget_summary()
    assert summary["subsystems"]["stage1"]["spent"] == 18500
    assert summary["subsystems"]["stage1"]["tier"] == "degraded"
    assert "gemini-flash" in summary["models"]


def test_degraded_warning_threshold_deduplication_and_daily_reset(caplog: pytest.LogCaptureFixture):
    import logging
    from datetime import timedelta

    tb = TokenBudgetManager({"llm": {"daily_token_budget": 100_000}})
    # stage1 quota = 20,000
    with caplog.at_level(logging.WARNING, logger="TradingAgent.TokenBudgeter"):
        tb.record_usage("stage1", prompt_tokens=17_000, completion_tokens=0, model="m")  # 85% -> 0 warns
        assert len(caplog.records) == 0

        tb.record_usage("stage1", prompt_tokens=1_200, completion_tokens=0, model="m")  # 91% -> warn #1 (90%)
        tb.record_usage("stage1", prompt_tokens=600, completion_tokens=0, model="m")  # 94% -> suppressed
        tb.record_usage("stage1", prompt_tokens=800, completion_tokens=0, model="m")  # 98% -> suppressed
        assert len(caplog.records) == 1

        tb.record_usage("stage1", prompt_tokens=600, completion_tokens=0, model="m")  # 101% -> warn #2 (100%)
        tb.record_usage("stage1", prompt_tokens=2_000, completion_tokens=0, model="m")  # 111% -> suppressed
        tb.record_usage("stage1", prompt_tokens=2_000, completion_tokens=0, model="m")  # 121% -> suppressed
        assert len(caplog.records) == 2

        tb.record_usage("stage1", prompt_tokens=1_000, completion_tokens=0, model="m")  # 126% -> warn #3 (125%)
        assert len(caplog.records) == 3

        # Simulate UTC day rollover -> warned buckets and free_tokens_spent reset
        tb.record_usage("stage1", prompt_tokens=500_000, completion_tokens=0, model="gemini-free", is_paid=False)
        assert tb.get_budget_summary()["free_tokens_spent"] == 500_000
        tb._current_day = tb._current_day - timedelta(days=1)
        tb.record_usage("stage1", prompt_tokens=18_500, completion_tokens=0, model="m")  # 92.5% -> fresh warn #4
        assert len(caplog.records) == 4
        assert tb.get_budget_summary()["free_tokens_spent"] == 0


def test_free_tier_usage_does_not_degrade_paid_budget():
    tb = TokenBudgetManager({"llm": {"daily_token_budget": 100_000}})
    tb.record_usage(
        "stage2", prompt_tokens=5_000_000, completion_tokens=250_000, model="gemini-3.5-flash-lite", is_paid=False
    )
    assert tb.get_degradation_tier("stage2") == "normal"
    summary = tb.get_budget_summary()
    assert summary["total_spent"] == 0
    assert summary["total_pct_used"] == 0.0
    assert summary["free_tokens_spent"] == 5_250_000
