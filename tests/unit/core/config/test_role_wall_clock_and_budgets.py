"""Unit tests for core role wall-clock budget SSOT and decision batch timeouts."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.core.config._schemas_platform import NewsClassificationConfig
from monika.core.config.role_wall_clock import (
    resolve_role_thinking_level,
    resolve_role_wall_clock_budget,
    resolve_thinking_wall_clock_floor,
)
from monika.core.primitives._decision_batch import classify_news_batch_with_decision_model


def test_resolve_role_thinking_level_all_formats() -> None:
    assert resolve_role_thinking_level(None) == "none"
    assert resolve_role_thinking_level({}) == "none"
    assert resolve_role_thinking_level({"thinking": "  XHIGH  "}) == "xhigh"
    assert resolve_role_thinking_level({"thinking": "   "}) == "none"
    assert resolve_role_thinking_level({"thinking": {"primary": "HIGH"}}) == "high"
    assert resolve_role_thinking_level({"thinking": {"antigravity": "xhigh", "gemini": "low"}}) == "xhigh"
    assert resolve_role_thinking_level({"thinking": {"gemini": "medium"}}) == "medium"
    assert resolve_role_thinking_level({"thinking": {"custom_prov": "high"}}) == "high"
    assert resolve_role_thinking_level({"thinking": {"primary": " ", "custom": 123}}) == "none"
    assert resolve_role_thinking_level({"thinking": False}) == "none"
    assert resolve_role_thinking_level({"thinking": 4096}) == "none"


def test_resolve_thinking_wall_clock_floor_trading_and_chat() -> None:
    assert resolve_thinking_wall_clock_floor("xhigh", "trading") == 720.0
    assert resolve_thinking_wall_clock_floor("max", "research") == 720.0
    assert resolve_thinking_wall_clock_floor("extended", "trading") == 720.0
    assert resolve_thinking_wall_clock_floor("high", "trading") == 480.0
    assert resolve_thinking_wall_clock_floor("medium", "trading") == 300.0
    assert resolve_thinking_wall_clock_floor("low", "trading") == 0.0
    assert resolve_thinking_wall_clock_floor("xhigh", "chat") == 600.0
    assert resolve_thinking_wall_clock_floor("high", "chat") == 360.0
    assert resolve_thinking_wall_clock_floor("medium", "chat") == 240.0
    assert resolve_thinking_wall_clock_floor("none", "chat") == 0.0


def test_resolve_role_wall_clock_budget_aliases_overrides_and_floors() -> None:
    @dataclass
    class _PairCfg:
        items: list[tuple[str, Any]]

        def __iter__(self) -> Any:
            return iter(self.items)

    # Canonical alias resolution ('fundamental_stage' -> 'stage1_fundamental') + xhigh thinking floor
    settings_alias = {
        "harness": {"domain_budgets": {"trading": {"max_turn_cost_usd": 1.5, "max_wall_clock_seconds": 180.0}}},
        "llm": {"task_roles": {"stage1_fundamental": {"thinking": "xhigh"}}},
    }
    assert resolve_role_wall_clock_budget(settings_alias, "trading", "fundamental_stage") == (1.5, 720.0)

    # Explicit role max_wall_clock_seconds overrides both domain budget and thinking floor
    settings_explicit = {
        "llm": {
            "task_roles": {
                "stage2_per_asset_primary": {"thinking": "xhigh", "max_wall_clock_seconds": 480.0},
                "disabled_role": {"thinking": "xhigh", "max_wall_clock_seconds": 0},
            }
        }
    }
    assert resolve_role_wall_clock_budget(settings_explicit, "trading", "stage2_per_asset_primary") == (1.5, 480.0)
    assert resolve_role_wall_clock_budget(settings_explicit, "trading", "disabled_role") == (1.5, None)

    # Chat domain thinking floor
    settings_chat = {"llm": {"task_roles": {"chat_telegram_complex": {"thinking": {"primary": "xhigh"}}}}}
    assert resolve_role_wall_clock_budget(settings_chat, "chat", "chat_telegram_complex") == (1.0, 600.0)

    # Non-dict settings + unknown domain fallback + non-dict domain_budgets
    obj_settings = SimpleNamespace(
        harness=_PairCfg([("domain_budgets", "invalid")]),
        llm=_PairCfg([("task_roles", {"custom": None})]),
    )
    assert resolve_role_wall_clock_budget(obj_settings, "unknown_domain", "custom") == (0.35, 45.0)
    assert resolve_role_wall_clock_budget({"llm": {"task_roles": []}}, "trading", "stage1_fundamental") == (1.5, 180.0)


def test_news_classification_config_defaults_and_backward_compat() -> None:
    cfg_default = NewsClassificationConfig()
    assert cfg_default.batch_size is None
    assert cfg_default.batch_timeout_seconds == 45.0
    assert cfg_default.max_pass_seconds == 120.0
    assert cfg_default.watcher_timeout_seconds == 150.0

    cfg_legacy = NewsClassificationConfig(batch_size=25)
    assert cfg_legacy.batch_size == 25


@pytest.mark.asyncio
async def test_decision_batch_default_20s_timeout_and_outer_batch_timeout() -> None:
    seen_timeouts: list[float] = []

    async def _fast_decide(*, state: Any, questions: dict[str, Any], timeout: float = 0.0) -> Any:
        seen_timeouts.append(timeout)
        return SimpleNamespace(
            answers={
                "impact": SimpleNamespace(choice="MEDIUM", confidence=0.9, probabilities={"MEDIUM": 0.9}),
                "surprise_magnitude": SimpleNamespace(choice="none"),
                "cb_stance": SimpleNamespace(choice="none"),
                "inflation_impact": SimpleNamespace(choice="none"),
                "is_fresh_catalyst": SimpleNamespace(choice=False),
                "is_deescalation": SimpleNamespace(choice=False),
                "is_risk_off": SimpleNamespace(choice=False),
                "is_risk_on": SimpleNamespace(choice=False),
                "is_geopolitical_risk": SimpleNamespace(choice=False),
                "key_asset_classes": SimpleNamespace(choice="forex"),
            }
        )

    client = SimpleNamespace(supports_native_decisions=True, decide=AsyncMock(side_effect=_fast_decide))
    item = SimpleNamespace(
        id=1,
        title="ECB holds rates steady as expected",
        summary="Central bank decision in line with consensus.",
        fetched_at=datetime.now(timezone.utc),
    )

    res = await classify_news_batch_with_decision_model(
        client=client,
        batch=[item],
        now_utc=datetime.now(timezone.utc),
        batch_timeout_seconds=10.0,
    )
    assert res is not None and len(res) == 1
    assert seen_timeouts == [20.0]

    async def _hanging_decide(*, state: Any, questions: dict[str, Any], timeout: float = 0.0) -> Any:
        await asyncio.sleep(5.0)
        return None

    slow_client = SimpleNamespace(supports_native_decisions=True, decide=AsyncMock(side_effect=_hanging_decide))
    timed_out = await classify_news_batch_with_decision_model(
        client=slow_client,
        batch=[item],
        now_utc=datetime.now(timezone.utc),
        batch_timeout_seconds=0.05,
    )
    assert timed_out is None
