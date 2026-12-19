"""Comprehensive regression & 100% branch tests for Clusters 1, 3, 5, 7, 8, 9, 10, 11."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.monitors.memory_supervisor import MemorySupervisor
from monika.application.analysis.recursive_harness.prober import ScenarioBasedProbeRunner
from monika.application.scheduler.scraper_runner import ScraperRunner
from monika.application.scheduler.strategy_synthesis_scheduler import StrategySynthesisScheduler
from monika.core.primitives._decision_batch import classify_news_batch_with_decision_model
from monika.core.primitives.memory_guard import HostMemorySnapshot
import monika.infrastructure.adapters.scheduler_ingestion_adapter as sia_mod
import monika.infrastructure.data_ingestion.scrapers.macro.central_bank_doc_scraper as cbd_mod
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
    GeminiQuotaExhaustedError,
    GeminiRateLimiter,
)
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.providers.failover.slot_runner import execute_with_fallback
from monika.infrastructure.providers.failover.slot_selector import (
    apply_slot_cooldown_backoff,
    maybe_restore_primary,
    record_slot_success,
)
from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper
from monika.infrastructure.providers.gemini.auth_cooldown import execute_with_gemini_lease
from monika.infrastructure.providers.gemini.rpc_error_classifier import GeminiErrorKind, classify_gemini_rpc_error
from monika.infrastructure.providers.llm_factory import LLMFactory
from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error


# ---------------------------------------------------------------------------
# Cluster 1: Prober real per-asset fixture resolution & precedence
# ---------------------------------------------------------------------------
def test_prober_resolves_real_per_asset_fixtures_without_missing_warning(caplog) -> None:
    runner = ScenarioBasedProbeRunner()
    caplog.set_level(logging.WARNING)
    for dom, expected_sym in (
        ("XTIUSD__TRENDING", "XTIUSD"),
        ("XAUUSD__TRENDING", "XAUUSD"),
        ("BTCUSD__TRENDING", "BTCUSD"),
        ("GBPUSD__TRENDING", "GBPUSD"),
        ("USDJPY__TRENDING", "USDJPY"),
        ("EURUSD__TRENDING", "EURUSD"),
    ):
        scenarios = runner._resolve_scenarios_for_domain(dom)
        assert len(scenarios) == 3
        assert scenarios[0]["symbol"] == expected_sym
        assert scenarios[0]["entry_price"] > 0.0
    assert "Fixture file not found" not in caplog.text

    # Cover _bundle_to_scenarios edge branches (list passthrough, missing ATR fallback, invalid bundle)
    assert runner._bundle_to_scenarios({"symbol": "", "current_price": 1.0}) == []
    assert runner._bundle_to_scenarios({"symbol": "EURUSD", "current_price": True}) == []
    assert runner._bundle_to_scenarios({"symbol": "EURUSD", "current_price": 0.0}) == []
    no_atr = runner._bundle_to_scenarios(
        {"symbol": "EURUSD", "current_price": 1.1, "indicators": {"H4": {"atr_14": 0}}}
    )
    assert len(no_atr) == 3 and no_atr[0]["stop_loss"] < 1.1

    with patch("monika.application.benchmark.fixture_loader.load_fixture_json", return_value=[{"pnl": 10.0}] * 12):
        assert len(runner._resolve_scenarios_for_domain("EURUSD")) == 10
    with patch("monika.application.benchmark.fixture_loader.load_fixture_json", return_value="unexpected"):
        assert runner._resolve_scenarios_for_domain("EURUSD") == []

    # Cover empty-scenarios fallback (line 140) and scenario without entry/sl geometry (branch 206->225)
    from monika.application.analysis.recursive_harness.tree import HarnessTree

    base_tree = HarnessTree.build_baseline_tree()
    assert runner(base_tree, {"domain": "EXOTIC_PAIR"}).violations_detected == 0
    assert runner(base_tree, {"domain": "EXOTIC_PAIR", "scenarios": [{"pnl": 15.0}]}).violations_detected == 0


# ---------------------------------------------------------------------------
# Cluster 3: MemorySupervisor independent host checks + ScraperRunner guards
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_memory_supervisor_critical_host_and_commit_warning(monkeypatch) -> None:
    sup = MemorySupervisor(
        interval_seconds=0.001,
        warn_mb=2000.0,
        compact_mb=2500.0,
        hard_limit_mb=3000.0,
        cooldown_seconds=300.0,
        system_low_ram_mb=512.0,
        system_critical_ram_mb=128.0,
        system_low_commit_mb=1024.0,
        system_warn_commit_pct=85.0,
    )
    assert isinstance(sup.get_system_commit_status(), tuple)

    # 1. Host critical RAM (<128 MB) runs Tier-3 compaction & browser recycle even when RSS >= warn_mb
    stop_ev = asyncio.Event()
    calls: list[tuple[str, int]] = []
    recycled = AsyncMock(return_value=True)
    monkeypatch.setattr(sup, "get_rss_mb", lambda: 2100.0)
    monkeypatch.setattr(sup, "get_system_available_ram_mb", lambda: 2.0)
    monkeypatch.setattr(sup, "get_system_commit_status", lambda: (512.0, 96.0))
    monkeypatch.setattr(sup, "_recycle_idle_browser", recycled)

    def _compact_crit(reason: str = "manual", tier: int = 1):
        calls.append((reason, tier))
        if len(calls) >= 2:
            stop_ev.set()
        return {}

    monkeypatch.setattr(sup, "compact_memory", _compact_crit)
    await asyncio.wait_for(sup.run_loop(stop_event=stop_ev), timeout=2.0)
    assert recycled.await_count >= 2
    assert calls[0][1] == 3 and "critical_host_mem" in calls[0][0]

    # 2. When RSS already ran hard_limit Tier 3, host critical recycles browser without duplicate Tier 3
    sup2 = MemorySupervisor(interval_seconds=0.001, hard_limit_mb=1000.0)
    stop_ev2 = asyncio.Event()
    calls2: list[int] = []
    recycled2 = AsyncMock(return_value=True)
    monkeypatch.setattr(sup2, "get_rss_mb", lambda: 1500.0)
    monkeypatch.setattr(sup2, "get_system_available_ram_mb", lambda: 16.0)
    monkeypatch.setattr(sup2, "get_system_commit_status", lambda: (256.0, 98.0))
    monkeypatch.setattr(sup2, "_recycle_idle_browser", recycled2)

    def _compact_hard(reason: str = "manual", tier: int = 1):
        calls2.append(tier)
        stop_ev2.set()
        return {}

    monkeypatch.setattr(sup2, "compact_memory", _compact_hard)
    await asyncio.wait_for(sup2.run_loop(stop_event=stop_ev2), timeout=2.0)
    assert calls2 == [3] and recycled2.await_count == 1

    # 3. When RSS already ran compact_mb Tier 2, low host RAM recycles browser without duplicate Tier 2
    sup3 = MemorySupervisor(interval_seconds=0.001, compact_mb=1000.0, hard_limit_mb=2000.0)
    stop_ev3 = asyncio.Event()
    calls3: list[int] = []
    recycled3 = AsyncMock(return_value=True)
    monkeypatch.setattr(sup3, "get_rss_mb", lambda: 1200.0)
    monkeypatch.setattr(sup3, "get_system_available_ram_mb", lambda: 300.0)
    monkeypatch.setattr(sup3, "get_system_commit_status", lambda: (4096.0, 40.0))
    monkeypatch.setattr(sup3, "_recycle_idle_browser", recycled3)

    def _compact_med(reason: str = "manual", tier: int = 1):
        calls3.append(tier)
        stop_ev3.set()
        return {}

    monkeypatch.setattr(sup3, "compact_memory", _compact_med)
    await asyncio.wait_for(sup3.run_loop(stop_event=stop_ev3), timeout=2.0)
    assert calls3 == [2] and recycled3.await_count == 1

    # 4. Elevated OS commit warning (>=85%) fires once and obeys cooldown on tick 2
    sup4 = MemorySupervisor(interval_seconds=0.001, system_warn_commit_pct=85.0)
    stop_ev4 = asyncio.Event()
    ticks4 = 0

    def _commit_status_high() -> tuple[float, float]:
        nonlocal ticks4
        ticks4 += 1
        if ticks4 >= 2:
            stop_ev4.set()
        return (4096.0, 91.0)

    monkeypatch.setattr(sup4, "get_rss_mb", lambda: 300.0)
    monkeypatch.setattr(sup4, "get_system_available_ram_mb", lambda: 2048.0)
    monkeypatch.setattr(sup4, "get_system_commit_status", _commit_status_high)
    await asyncio.wait_for(sup4.run_loop(stop_event=stop_ev4), timeout=2.0)
    assert sup4._last_commit_warn_log_time > 0.0


@pytest.mark.asyncio
async def test_scraper_runner_fedwatch_defers_on_memory_error_and_low_memory(monkeypatch) -> None:
    from monika.application.scheduler import scraper_runner as sr_mod

    runner = ScraperRunner({"scraping": {"sources": {"cme_fedwatch": {"enabled": True}}}})

    # 1. MemoryError in freshness check defers immediately without creating Playwright scraper
    class _OomSessionCtx:
        async def __aenter__(self):
            raise MemoryError()

        async def __aexit__(self, *_a):
            return False

    fake_ingestion = MagicMock()
    with (
        monkeypatch.context() as mp,
        patch("monika.application.scheduler.scraper_runner.get_session", return_value=_OomSessionCtx()),
    ):
        mp.setattr(sr_mod, "_ingestion_port", lambda: fake_ingestion)
        res_oom = await runner._fetch_fedwatch()
    assert res_oom == {"saved": 0, "status": "deferred_memory_error"}
    assert fake_ingestion.create_news_scraper.called is False

    # 2. Low host memory guard defers Playwright launch
    class _EmptySessionCtx:
        async def __aenter__(self):
            return MagicMock()

        async def __aexit__(self, *_a):
            return False

    low_snap = HostMemorySnapshot(
        available_ram_mb=128.0, total_ram_mb=8192.0, commit_free_mb=512.0, commit_percent=94.0
    )
    fake_store = SimpleNamespace(get_latest_fedwatch_fetched_at=AsyncMock(return_value=None))
    with (
        monkeypatch.context() as mp,
        patch("monika.application.scheduler.scraper_runner.get_session", return_value=_EmptySessionCtx()),
        patch("monika.application.scheduler.scraper_runner.has_sufficient_host_memory", return_value=(False, low_snap)),
    ):
        mp.setattr(sr_mod, "_market_store", lambda: fake_store)
        mp.setattr(sr_mod, "_ingestion_port", lambda: fake_ingestion)
        res_low = await runner._fetch_fedwatch()
    assert res_low == {"saved": 0, "status": "deferred_low_memory"}
    assert fake_ingestion.create_news_scraper.called is False


# ---------------------------------------------------------------------------
# Cluster 5: Lazy pypdf + resilient FileFinder cache recovery
# ---------------------------------------------------------------------------
def test_pypdf_lazy_loader_and_adapter_import_resilience() -> None:
    fake_mod = SimpleNamespace(PdfReader=MagicMock())
    calls = 0

    def _flaky_import(name: str):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ModuleNotFoundError("No module named 'pypdf.xmp'")
        return fake_mod

    with (
        patch.object(cbd_mod.importlib, "import_module", side_effect=_flaky_import),
        patch.object(cbd_mod.importlib, "invalidate_caches") as inv_mock,
    ):
        assert cbd_mod._load_pypdf() is fake_mod
        inv_mock.assert_called_once()

    calls2 = 0

    def _flaky_adapter_import(name: str):
        nonlocal calls2
        calls2 += 1
        if calls2 == 1:
            raise ModuleNotFoundError("No module named 'pypdf.xmp'")
        return fake_mod

    with (
        patch.object(sia_mod.importlib, "import_module", side_effect=_flaky_adapter_import),
        patch.object(sia_mod.importlib, "invalidate_caches") as inv_mock2,
    ):
        assert sia_mod._import_module_resilient("some.mod") is fake_mod
        inv_mock2.assert_called_once()


# ---------------------------------------------------------------------------
# Cluster 7 & 9: ACP 502 SERVER_ERROR classification + zero prior_error=None + DB dedup
# ---------------------------------------------------------------------------
def test_provider_failover_classifier_acp_crash_not_rate_limit() -> None:
    acp_err = Exception(
        "Antigravity ACP upstream error: The Antigravity process serving this session exited unexpectedly"
    )
    reason, _ = classify_error(acp_err)
    assert reason == FailoverReason.SERVER_ERROR

    or_rate = Exception("OpenRouter upstream provider error: 429 rate limit exceeded")
    reason_or, _ = classify_error(or_rate)
    assert reason_or == FailoverReason.UPSTREAM_RATE_LIMIT


@pytest.mark.asyncio
async def test_fallback_wrapper_no_none_prior_on_cooldown_and_acp_short_cooldown(monkeypatch) -> None:
    settings = {
        "llm": {
            "providers": {"antigravity": {"enabled": True}, "gemini": {"enabled": True}},
            "model_catalog": {
                "gemini-4-neon-antigravity": {"provider": "antigravity"},
                "gemini-3.5-flash-lite": {"provider": "gemini"},
            },
            "task_roles": {
                "stage1_fundamental": {
                    "primary": "gemini-4-neon-antigravity",
                    "fallback_1": "gemini-3.5-flash-lite",
                }
            },
        }
    }
    factory = LLMFactory(settings)
    FallbackClientWrapper._shared_role_slot_cooldowns.pop("stage1_fundamental", None)
    FallbackClientWrapper._shared_role_backoff.pop("stage1_fundamental", None)
    FallbackClientWrapper._shared_role_cooldown_reasons.pop("stage1_fundamental", None)

    wrapper = FallbackClientWrapper(
        factory,
        "gemini-4-neon-antigravity",
        ["gemini-3.5-flash-lite"],
        settings["llm"]["task_roles"]["stage1_fundamental"],
        task_role="stage1_fundamental",
    )

    acp_crash = Exception(
        "Antigravity ACP upstream error: The Antigravity process serving this session exited unexpectedly"
    )
    primary_client = MagicMock(classify_json=AsyncMock(side_effect=acp_crash), set_thinking_budget=MagicMock())
    fb_client = MagicMock(classify_json=AsyncMock(return_value={"ok": True}), set_thinking_budget=MagicMock())

    def _create_client(model: str, *_a, **_kw):
        return primary_client if model == "gemini-4-neon-antigravity" else fb_client

    with (
        monkeypatch.context() as mp,
        patch("monika.infrastructure.providers.llm_factory.logger") as mock_logger,
        patch("monika.infrastructure.providers.failover.slot_runner.asyncio.sleep", AsyncMock()) as mock_retry_sleep,
    ):
        mp.setattr(factory, "_create_client_instance", _create_client)
        # First call fails primary with ACP 502 -> short 15s cooldown & reason recorded
        res1 = await execute_with_fallback(wrapper, "classify_json", prompt="p1")
        assert res1 is not None and res1["ok"] is True
        assert mock_retry_sleep.await_count >= 1
        assert "primary" in wrapper._slot_cooldowns
        assert wrapper._slot_cooldowns["primary"] - __import__("time").time() <= 20.0
        assert "server_error" in wrapper._slot_cooldown_reasons.get("primary", "")

        # Second call skips primary via cooldown -> MUST NOT log prior_error=None, AND skips redundant DB write
        res2 = await execute_with_fallback(wrapper, "classify_json", prompt="p2")
        assert res2 is not None and res2["ok"] is True

        audit_msgs = [
            c.args[0] for c in mock_logger.warning.call_args_list if c.args and "[LLMFallbackAudit]" in c.args[0]
        ]
        assert len(audit_msgs) == 2
        assert all("prior_error=None" not in m for m in audit_msgs)
        assert "in cooldown" in audit_msgs[1]

    # Direct slot_selector edge branches: cooldown without reason, expire cleanup, record_slot_success fallbacks
    wrapper._slot_cooldown_reasons.pop("primary", None)
    with (
        monkeypatch.context() as mp,
        patch("monika.infrastructure.providers.llm_factory.logger") as mock_logger2,
    ):
        mp.setattr(factory, "_create_client_instance", lambda *_a, **_kw: fb_client)
        res3 = await execute_with_fallback(wrapper, "classify_json", prompt="p3")
        assert res3 is not None
        audit3 = [
            c.args[0] for c in mock_logger2.warning.call_args_list if c.args and "[LLMFallbackAudit]" in c.args[0]
        ]
        assert audit3 and "prior_error=None" not in audit3[0]

    # record_slot_success with last_error string and with neither prior_errors nor last_error
    record_slot_success(wrapper, fb_client, "fallback_1", "gemini-3.5-flash-lite", "gemini", "decide", "raw_err", [])
    record_slot_success(wrapper, fb_client, "fallback_1", "gemini-3.5-flash-lite", "gemini", "decide", None, [])
    # Wrapper without _slot_cooldown_reasons / _last_fallback_audit_db_ts dicts
    bare_wrap = SimpleNamespace(
        task_role="t",
        primary="p",
        model="p",
        thinking_level="none",
        _active_slot="primary",
        _candidate_skipper=MagicMock(),
        _identity_for_slot=lambda *_a: "bare-id",
        _slot_backoff_count={},
        _slot_cooldowns={"primary": 0.0},
        _primary_cooldown_until=0.0,
        _background_tasks=set(),
    )
    apply_slot_cooldown_backoff(bare_wrap, "primary", cooldown_seconds=5.0)
    bare_wrap._slot_cooldowns["primary"] = 0.0
    maybe_restore_primary(bare_wrap)
    record_slot_success(bare_wrap, fb_client, "fallback_1", "fb", "gemini", "decide", None, [])

    # Expire primary cooldown with reasons dict present
    wrapper._slot_cooldown_reasons["primary"] = "old_reason"
    wrapper._slot_cooldowns["primary"] = 0.0
    maybe_restore_primary(wrapper)
    assert "primary" not in wrapper._slot_cooldown_reasons
    FallbackClientWrapper._shared_role_slot_cooldowns.pop("stage1_fundamental", None)
    FallbackClientWrapper._shared_role_backoff.pop("stage1_fundamental", None)
    FallbackClientWrapper._shared_role_cooldown_reasons.pop("stage1_fundamental", None)


# ---------------------------------------------------------------------------
# Cluster 8: Gemini QPS_BURST no 16-key wipeout + _decision_batch pacing
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_gemini_qps_burst_does_not_poison_key_pool() -> None:
    GeminiRateLimiter.reset_state()
    qps_exc = APIStatusError(
        status=429,
        body="HTTP 429: The query-per-second (QPS) limit for identical or near-identical request payloads has been exceeded.",
        retry_after=30.0,
    )
    parsed = classify_gemini_rpc_error(qps_exc, model_name="gemini-decision-1")
    assert parsed.kind == GeminiErrorKind.QPS_BURST
    assert parsed.should_rotate_key is False
    assert parsed.cooldown_seconds == 30.0

    keys = ["key_a", "key_b", "key_c"]
    used_keys: list[str] = []

    async def _always_qps(api_key: str, _lease):
        used_keys.append(api_key)
        raise qps_exc

    # Long upstream retry_after (30.0s) fails fast with GeminiQuotaExhaustedError without wiping out key pool!
    with pytest.raises(GeminiQuotaExhaustedError) as exc_long:
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-decision-1",
            candidate_keys=keys,
            tier="free",
            estimated_tokens=100,
            task_role="news_classification",
            attempt_fn=_always_qps,
            method_name="decide",
            timeout_seconds=30.0,
        )
    assert exc_long.value.exhaustion_reason == "qps_burst"
    assert exc_long.value.earliest_ready_in == pytest.approx(30.0)
    assert len(used_keys) == 1
    assert GeminiRateLimiter._cooldowns_mono == {}
    assert "gemini-decision-1" in GeminiRateLimiter._model_qps_until

    # Queued caller during active >5s QPS cooldown also fails fast immediately without touching keys
    with pytest.raises(GeminiQuotaExhaustedError) as exc_gated:
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-decision-1",
            candidate_keys=keys,
            tier="free",
            estimated_tokens=100,
            task_role="news_classification",
            attempt_fn=_always_qps,
            method_name="decide",
            timeout_seconds=30.0,
        )
    assert exc_gated.value.exhaustion_reason == "qps_burst"
    assert len(used_keys) == 1

    GeminiRateLimiter.clear_cooldowns()
    assert GeminiRateLimiter._model_qps_until == {}

    # Short QPS_BURST (<=5.0s) waits once atomically via _model_qps_until and retries once
    short_qps_exc = APIStatusError(
        status=429,
        body="HTTP 429: The query-per-second (QPS) limit for identical or near-identical request payloads has been exceeded.",
        retry_after=2.0,
    )
    short_keys_used: list[str] = []

    async def _short_qps(api_key: str, _lease):
        short_keys_used.append(api_key)
        raise short_qps_exc

    with (
        patch.object(GeminiRateLimiter, "acquire_lease", wraps=GeminiRateLimiter().acquire_lease),
        patch("asyncio.Event.wait", AsyncMock(return_value=True)),
        pytest.raises(GeminiQuotaExhaustedError) as exc_short,
    ):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-decision-1",
            candidate_keys=keys,
            tier="free",
            estimated_tokens=100,
            task_role="news_classification",
            attempt_fn=_short_qps,
            method_name="decide",
            timeout_seconds=30.0,
        )
    assert exc_short.value.exhaustion_reason == "qps_burst"
    assert len(short_keys_used) == 2
    assert GeminiRateLimiter._cooldowns_mono == {}
    GeminiRateLimiter.reset_state()


@pytest.mark.asyncio
async def test_decision_batch_pacing_and_item_discriminator() -> None:
    seen_states: list[dict] = []

    class _FakeDecisionClient:
        supports_native_decisions = True

        async def decide(self, state, questions, timeout=20.0):
            seen_states.append(dict(state))
            return SimpleNamespace(
                answers={
                    "impact": SimpleNamespace(choice="HIGH", confidence=0.9, probabilities={"HIGH": 0.9}),
                    "surprise_magnitude": SimpleNamespace(choice="none"),
                }
            )

    now = datetime.now(timezone.utc)
    items = [
        SimpleNamespace(id=101, source="reuters", title="Fed signals hold", summary="Rates steady", fetched_at=now),
        SimpleNamespace(id=102, source="kitco", title="Gold rallies", summary="Safe haven bid", fetched_at=now),
    ]
    with patch("asyncio.sleep", AsyncMock()) as mock_sleep:
        res = await classify_news_batch_with_decision_model(
            _FakeDecisionClient(),
            items,
            now_utc=now,
            max_concurrency=2,
            pacing_seconds=0.2,
        )
    assert res is not None and len(res) == 2
    assert {s["news_id"] for s in seen_states} == {101, 102}
    assert {s["source"] for s in seen_states} == {"reuters", "kitco"}
    assert mock_sleep.await_count >= 1


# ---------------------------------------------------------------------------
# Cluster 11: StrategySynthesis pre-filter
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_strategy_synthesis_prefilters_rejected_concepts_once(caplog) -> None:
    sss = StrategySynthesisScheduler(
        settings={"trading": {"asset_universe": ["EURUSD", "GBPUSD", "XAUUSD"]}},
    )
    sss.target_symbols = ["EURUSD", "GBPUSD", "XAUUSD"]
    dup_calls: list[str] = []

    def _fake_dup(concept: str) -> tuple[bool, str]:
        dup_calls.append(concept)
        return True, "already rejected"

    caplog.set_level(logging.INFO)
    with patch.object(sss.hypothesis_registry, "is_duplicate_or_rejected", side_effect=_fake_dup):
        res = await sss.run_synthesis_cycle()
    assert res == []
    # Checked once per concept (5), NOT 5 * 3 = 15 times!
    assert len(dup_calls) == 5
    skip_logs = [r.message for r in caplog.records if "Concept skipped across 3 symbols" in r.message]
    assert len(skip_logs) == 5


def test_recursive_harness_cycle_zero_sizer_warning_and_live_mt5_isolated(tmp_path, caplog) -> None:
    """Reproduce 02:46:35 XTIUSD__TRENDING cycle: zero PositionSizer WARNINGs and zero calls to live MT5."""
    from monika.application.analysis.recursive_harness.library import DomainExperienceLibrary
    from monika.application.analysis.recursive_harness.service import RecursiveHarnessService
    from monika.core.container import ServiceContainer
    from monika.domain.risk.position_sizing import PositionSizer

    spy_mt5 = MagicMock()
    spy_mt5.get_account_info = AsyncMock(side_effect=AssertionError("live MT5 get_account_info leaked"))
    spy_mt5.get_symbol_info = AsyncMock(side_effect=AssertionError("live MT5 get_symbol_info leaked"))
    spy_mt5.calc_margin = AsyncMock(side_effect=AssertionError("live MT5 calc_margin leaked"))
    spy_mt5.symbol_info = MagicMock(side_effect=AssertionError("live MT5 symbol_info leaked"))

    ServiceContainer.reset()
    try:
        c = ServiceContainer.get_instance()
        c.register("settings", {})
        c.register("mt5_client", spy_mt5)
        c.register_instance("position_sizer", PositionSizer(settings={}, mt5_client=spy_mt5))

        svc = RecursiveHarnessService(
            library=DomainExperienceLibrary(root_dir=tmp_path, db_enabled=False),
            settings={},
        )
        with caplog.at_level(logging.WARNING, logger="monika.domain.risk.position_sizing"):
            caplog.clear()
            result = svc.run_recursion_cycle(domain="XTIUSD__TRENDING", k_candidates=2)

        assert result.selection.chosen_candidate_id == "base"
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
        assert spy_mt5.get_account_info.await_count == 0
        assert spy_mt5.get_symbol_info.await_count == 0
        assert spy_mt5.calc_margin.await_count == 0
        assert spy_mt5.symbol_info.call_count == 0
    finally:
        ServiceContainer.reset()


@pytest.mark.asyncio
async def test_internal_client_bug_classification_and_antigravity_tool_agent_no_failover(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Verify internal Python adapter TypeErrors classify as INTERNAL_CLIENT_ERROR with error log, and fixed Antigravity run_tool_agent never fails over."""
    import json

    import httpx
    from openai._client import AsyncOpenAI as RealAsyncOpenAI

    from monika.infrastructure.providers.antigravity_provider import AntigravityProvider

    # 1. Classifier distinguishes local Python TypeError/AttributeError/NameError from UNKNOWN
    r_type, d_type = classify_error(
        TypeError("AsyncCompletions.create() got an unexpected keyword argument 'prefix_hash'")
    )
    assert r_type == FailoverReason.INTERNAL_CLIENT_ERROR
    assert "Internal client/adapter bug (TypeError)" in d_type
    assert r_type.should_failover is True
    assert r_type.backoff_seconds == 0.0
    assert r_type.max_retries == 0

    r_attr, _ = classify_error(AttributeError("'NoneType' object has no attribute 'foo'"))
    assert r_attr == FailoverReason.INTERNAL_CLIENT_ERROR

    r_name, _ = classify_error(NameError("name 'x' is not defined"))
    assert r_name == FailoverReason.INTERNAL_CLIENT_ERROR

    class _StatusTypeError(TypeError):
        status_code = 500

    assert classify_error(_StatusTypeError("server failure"))[0] == FailoverReason.SERVER_ERROR

    # 2. FallbackClientWrapper logs [InternalClientBug] at ERROR level and still fails over safely
    settings = {
        "llm": {
            "providers": {"antigravity": {"enabled": True, "streaming": False}, "gemini": {"enabled": True}},
            "model_catalog": {
                "gemini-4-neon-antigravity": {"provider": "antigravity", "wire_model": "gemini-4-neon"},
                "gemini-3.5-flash-lite": {"provider": "gemini", "wire_model": "gemini-3.5-flash-lite"},
            },
            "task_roles": {
                "debate_judge": {
                    "primary": "gemini-4-neon-antigravity",
                    "fallback_1": "gemini-3.5-flash-lite",
                }
            },
        }
    }
    FallbackClientWrapper._shared_role_slot_cooldowns.pop("debate_judge", None)
    FallbackClientWrapper._shared_role_backoff.pop("debate_judge", None)
    FallbackClientWrapper._shared_role_cooldown_reasons.pop("debate_judge", None)

    factory = LLMFactory(settings)
    wrapper = FallbackClientWrapper(
        factory,
        "gemini-4-neon-antigravity",
        ["gemini-3.5-flash-lite"],
        settings["llm"]["task_roles"]["debate_judge"],
        task_role="debate_judge",
    )
    bad_primary = MagicMock(
        run_tool_agent=AsyncMock(side_effect=TypeError("bad kwarg")),
        set_thinking_budget=MagicMock(),
    )
    good_fb = MagicMock(
        run_tool_agent=AsyncMock(return_value=SimpleNamespace(choices=[], content="fb-ok")),
        set_thinking_budget=MagicMock(),
    )

    caplog.set_level(logging.ERROR, logger="TradingAgent.LLMFactory")
    with monkeypatch.context() as mp:
        mp.setattr(
            factory,
            "_create_client_instance",
            lambda model, *_a, **_kw: bad_primary if "antigravity" in model else good_fb,
        )
        fb_res = await execute_with_fallback(wrapper, "run_tool_agent", [{"role": "user", "content": "hi"}], [], "sys")
    assert fb_res.content == "fb-ok"
    assert any("[InternalClientBug]" in rec.message and rec.levelno == logging.ERROR for rec in caplog.records)

    # 3. Real AntigravityProvider + AsyncOpenAI succeeds on primary without triggering fallback
    FallbackClientWrapper._shared_role_slot_cooldowns.pop("debate_judge", None)
    FallbackClientWrapper._shared_role_backoff.pop("debate_judge", None)
    FallbackClientWrapper._shared_role_cooldown_reasons.pop("debate_judge", None)

    def _mock_ag_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body.get("stream"):
            chunk1 = {
                "id": "chatcmpl-ag",
                "object": "chat.completion.chunk",
                "created": 1700000000,
                "model": body.get("model", "gemini-4-neon"),
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": json.dumps({"verdict": "HOLD"})},
                        "finish_reason": None,
                    }
                ],
            }
            chunk2 = {
                "id": "chatcmpl-ag",
                "object": "chat.completion.chunk",
                "created": 1700000000,
                "model": body.get("model", "gemini-4-neon"),
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
            }
            sse = f"data: {json.dumps(chunk1)}\n\ndata: {json.dumps(chunk2)}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-ag",
                "object": "chat.completion",
                "created": 1700000000,
                "model": body.get("model", "gemini-4-neon"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": json.dumps({"verdict": "HOLD"})},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
            },
        )

    http_ag = httpx.AsyncClient(transport=httpx.MockTransport(_mock_ag_handler))
    try:
        ag_client = AntigravityProvider(
            model="gemini-4-neon-antigravity",
            api_key="antigravity_local_token",
            settings=settings,
            role="debate_judge",
        )
        ag_client.client = RealAsyncOpenAI(
            api_key="antigravity_local_token",
            base_url="http://127.0.0.1:41999/v1",
            http_client=http_ag,
            max_retries=0,
        )
        wrapper2 = FallbackClientWrapper(
            factory,
            "gemini-4-neon-antigravity",
            ["gemini-3.5-flash-lite"],
            settings["llm"]["task_roles"]["debate_judge"],
            task_role="debate_judge",
        )
        never_called_fb = MagicMock(
            run_tool_agent=AsyncMock(side_effect=AssertionError("Fallback should not be called")),
            set_thinking_budget=MagicMock(),
        )
        with monkeypatch.context() as mp:
            mp.setattr(
                factory,
                "_create_client_instance",
                lambda model, *_a, **_kw: ag_client if "antigravity" in model else never_called_fb,
            )
            ag_res = await execute_with_fallback(
                wrapper2,
                "run_tool_agent",
                [{"role": "user", "content": "Judge"}],
                [],
                "sys",
                prefix_hash="sha_real_surface_probe",
            )
        assert "HOLD" in ag_res.choices[0].message.content
        assert wrapper2._active_slot == "primary"
    finally:
        await http_ag.aclose()
