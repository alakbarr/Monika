"""100% statement + branch coverage tests for Fase P6 condition/event triggers & unified operator surfaces."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import monika.application.scheduler._condition_event_rules as cer
from monika.application.scheduler import _trigger_actions, _trigger_evaluators, trigger_checker
import monika.application.analysis.tools.handlers.trade_intel._condition_trigger_helpers as cth
from monika.application.analysis.tools.handlers.trade_intel.system_awareness import handle_list_operator_commands
from monika.core.config.operator_commands import (
    DASHBOARD_PANEL_SPECS,
    REST_API_SURFACE_SPECS,
    catalog_for_operator,
)


def _bars(n: int = 45, *, rising: bool = True) -> list[dict[str, object]]:
    t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    out: list[dict[str, object]] = []
    for i in range(n):
        c = 1.0800 + (0.0005 * i if rising else -0.0005 * i)
        if i == n - 1 and not rising:
            c = 1.0100
        elif i == n - 1 and rising:
            c = 1.2500
        out.append(
            {
                "symbol": "EURUSD",
                "timeframe": "H1",
                "open": c - 0.0002,
                "high": c + 0.0008,
                "low": c - 0.0008,
                "close": c,
                "volume": 100.0 + i,
                "timestamp": t0 + timedelta(hours=i),
            }
        )
    return out


class _DummyStore:
    def __init__(self, *, rows=None, indicator_row=None, raise_update=False) -> None:
        self.rows = rows or []
        self.indicator_row = indicator_row
        self.raise_update = raise_update
        self.created_triggers: list[dict[str, object]] = []
        self.updated_conditions: list[tuple[int, str]] = []
        self.updated_statuses: list[tuple[int, str]] = []
        self.configs: dict[str, str] = {}
        self.events: list[dict[str, object]] = []

    @asynccontextmanager
    async def open_tx(self, *, read_only: bool = False):
        yield SimpleNamespace(read_only=read_only)

    async def commit_tx(self, tx: object, *, label: str = "") -> None:
        return None

    async def create_price_alert_trigger(
        self,
        *,
        tx: object,
        condition_json: str,
        created_at: datetime,
        trigger_type: str = "price_level",
        asset_analysis_id=None,
    ):
        rec = SimpleNamespace(
            id=len(self.created_triggers) + 101, trigger_type=trigger_type, condition_json=condition_json
        )
        self.created_triggers.append({"id": rec.id, "trigger_type": trigger_type, "condition_json": condition_json})
        return rec

    async def get_latest_indicator_row(self, *, symbols, timeframe: str, indicator_name: str, tx: object):
        return self.indicator_row

    async def update_trigger_condition(self, *, trigger_id: int, condition_json: str, tx: object) -> None:
        self.updated_conditions.append((trigger_id, condition_json))

    async def update_trigger_status(self, *, trigger_id: int, status: str, fired_at=None, tx: object) -> None:
        self.updated_statuses.append((trigger_id, status))

    async def upsert_system_config(self, *, key: str, value: str, tx: object, commit: bool = True) -> None:
        self.configs[key] = value

    async def emit_trading_event(
        self, *, event_type: str, payload, correlation_id: str, actor: str, tx: object
    ) -> None:
        self.events.append({"event_type": event_type, "payload": payload})


def test_unified_operator_surfaces_catalog_and_rbac() -> None:
    """Cover all surface filters (`telegram`, `cli`, `dashboard`, `api`, `all`), query search, and RBAC."""
    from monika.core.config.operator_commands import format_quick_operator_commands

    assert len(DASHBOARD_PANEL_SPECS) == 30
    assert len(REST_API_SURFACE_SPECS) >= 12
    assert "/" in format_quick_operator_commands()

    admin_all = catalog_for_operator(is_admin=True, surface="all")
    assert admin_all["dashboard_count"] == 30
    assert admin_all["api_count"] == len(REST_API_SURFACE_SPECS)
    assert admin_all["telegram_count"] > 0
    assert admin_all["cli_count"] > 0

    viewer_all = catalog_for_operator(is_admin=False, surface="all")
    assert viewer_all["telegram_count"] < admin_all["telegram_count"]
    assert viewer_all["cli_count"] < admin_all["cli_count"]
    assert viewer_all["dashboard_count"] < admin_all["dashboard_count"]
    assert viewer_all["api_count"] < admin_all["api_count"]

    viewer_dash = catalog_for_operator(is_admin=False, surface="dashboard")
    assert 0 < viewer_dash["dashboard_count"] < 30
    assert all(not p["admin_only"] for p in viewer_dash["dashboard_panels"])

    viewer_api = catalog_for_operator(is_admin=False, surface="api")
    assert all(not s["admin_only"] for s in viewer_api["api_surfaces"])

    no_match_tg = catalog_for_operator(is_admin=True, surface="telegram", query="zzzz_nomatch_zzzz")
    no_match_cli = catalog_for_operator(is_admin=True, surface="cli", query="zzzz_nomatch_zzzz")
    no_match_api = catalog_for_operator(is_admin=True, surface="api", query="zzzz_nomatch_zzzz")
    assert no_match_tg["telegram_count"] == 0 and no_match_cli["cli_count"] == 0 and no_match_api["api_count"] == 0

    filtered = catalog_for_operator(is_admin=True, surface="dashboard", query="Custom Risk")
    assert filtered["surface"] == "dashboard"
    fallback = catalog_for_operator(is_admin=True, surface="unknown_surface")
    assert fallback["surface"] == "all"


@pytest.mark.asyncio
async def test_handler_list_operator_commands_dashboard_api() -> None:
    res = await handle_list_operator_commands(
        {"surface": "dashboard", "query": "terminal"}, executor=SimpleNamespace(is_admin=False)
    )
    assert res["status"] == "success"
    assert res["dashboard_count"] >= 1


def test_bracket_validation_fail_closed_cases() -> None:
    assert cth.validate_preplanned_bracket_fail_closed(None)[0] is None
    assert "direction" in (cth.validate_preplanned_bracket_fail_closed({"direction": "flat"})[1] or "")
    assert "strictly positive" in (
        cth.validate_preplanned_bracket_fail_closed(
            {"direction": "buy", "entry_price": 0, "stop_loss": 1, "take_profit": 2}
        )[1]
        or ""
    )
    assert "Buy preplanned_order" in (
        cth.validate_preplanned_bracket_fail_closed(
            {"direction": "buy", "entry_price": 1.10, "stop_loss": 1.12, "take_profit": 1.15}
        )[1]
        or ""
    )
    assert "Sell preplanned_order" in (
        cth.validate_preplanned_bracket_fail_closed(
            {"direction": "sell", "entry_price": 1.10, "stop_loss": 1.09, "take_profit": 1.05}
        )[1]
        or ""
    )
    # R:R below default 1.50 must fail closed!
    bad_rr = cth.validate_preplanned_bracket_fail_closed(
        {"direction": "buy", "entry_price": 1.1000, "stop_loss": 1.0900, "take_profit": 1.1100}
    )
    assert "Rejected fail-closed" in (bad_rr[1] or "")
    # Valid bracket (2.0 R:R)
    good, err = cth.validate_preplanned_bracket_fail_closed(
        {"direction": "buy", "entry_price": 1.1000, "stop_loss": 1.0900, "take_profit": 1.1200}
    )
    assert err is None and good is not None and good["rr_ratio"] == 2.0


@pytest.mark.asyncio
async def test_create_indicator_alert_and_schedule_event_rule_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _DummyStore()
    monkeypatch.setattr(cth, "_trade_store", lambda: store)

    # Rejections (fail closed)
    assert (await cth.CreateIndicatorAlertHandler().execute({}, None))["status"] == "rejected"
    assert (
        await cth.CreateIndicatorAlertHandler().execute(
            {"symbol": "EURUSD", "indicator": "RSI_14", "condition": "bad", "threshold": 50}, None
        )
    )["status"] == "rejected"
    assert (
        await cth.CreateIndicatorAlertHandler().execute(
            {
                "symbol": "EURUSD",
                "indicator": "RSI_14",
                "condition": "above",
                "threshold": 50,
                "action_on_trigger": "bad",
            },
            None,
        )
    )["status"] == "rejected"
    assert (
        await cth.CreateIndicatorAlertHandler().execute(
            {"symbol": "EURUSD", "indicator": "RSI_14", "condition": "above", "threshold": float("nan")}, None
        )
    )["status"] == "rejected"
    assert (
        await cth.CreateIndicatorAlertHandler().execute(
            {"symbol": "EURUSD", "indicator": "RSI_14", "condition": "above", "threshold": True}, None
        )
    )["status"] == "rejected"
    assert (
        await cth.CreateIndicatorAlertHandler().execute(
            {"symbol": "EURUSD", "indicator": "RSI_14", "condition": "above", "threshold": "bad"}, None
        )
    )["status"] == "rejected"
    assert (
        await cth.CreateIndicatorAlertHandler().execute(
            {"symbol": "EURUSD", "indicator": "RSI_14", "condition": "above", "threshold": 50, "ttl_hours": "x"}, None
        )
    )["status"] == "rejected"
    assert (
        await cth.CreateIndicatorAlertHandler().execute(
            {"symbol": "EURUSD", "indicator": "RSI_14", "condition": "above", "threshold": 50, "ttl_hours": 0}, None
        )
    )["status"] == "rejected"

    # Reject rejected/inactive custom indicator
    monkeypatch.setattr(
        cth.CustomIndicatorService,
        "get_indicator",
        AsyncMock(return_value={"is_active": False, "validation_status": "rejected"}),
    )
    rej_ind = await cth.CreateIndicatorAlertHandler().execute(
        {"symbol": "EURUSD", "indicator": "custom:bad_ind", "condition": "above", "threshold": 0.5}, None
    )
    assert rej_ind["status"] == "rejected"

    # Reject bad preplanned order bracket
    rej_rr = await cth.CreateIndicatorAlertHandler().execute(
        {
            "symbol": "EURUSD",
            "indicator": "RSI_14",
            "condition": "cross_above",
            "threshold": 70,
            "action_on_trigger": "preplanned_order",
            "preplanned_order": {"direction": "buy", "entry_price": 1.1, "stop_loss": 1.09, "take_profit": 1.105},
        },
        None,
    )
    assert rej_rr["status"] == "rejected"

    # Success with active session & custom indicator & valid bracket & note & naive clock
    monkeypatch.setattr(cth.clock, "now", lambda: datetime(2026, 12, 3, 12, 0))
    monkeypatch.setattr(cth.CustomIndicatorService, "get_indicator", AsyncMock(side_effect=RuntimeError("db down")))
    fallback_ind = await cth.CreateIndicatorAlertHandler().execute(
        {
            "symbol": "EURUSD",
            "indicator": "custom:unregistered",
            "condition": "above",
            "threshold": 0.5,
            "note": "watch",
        },
        None,
    )
    assert fallback_ind["status"] == "success"

    monkeypatch.setattr(cth.CustomIndicatorService, "get_indicator", AsyncMock(return_value=None))
    none_ind = await cth.CreateIndicatorAlertHandler().execute(
        {"symbol": "EURUSD", "indicator": "custom:missing_slug", "condition": "above", "threshold": 0.5},
        session=object(),
    )
    assert none_ind["status"] == "success"

    monkeypatch.setattr(
        cth.CustomIndicatorService,
        "get_indicator",
        AsyncMock(return_value={"is_active": True, "validation_status": "validated"}),
    )
    ok_res = await cth.CreateIndicatorAlertHandler().execute(
        {
            "symbol": "EURUSD",
            "indicator": "custom:good_ind",
            "timeframe": "H1",
            "condition": "cross_above",
            "threshold": 0.8,
            "action_on_trigger": "preplanned_order",
            "preplanned_order": {"direction": "buy", "entry_price": 1.10, "stop_loss": 1.09, "take_profit": 1.125},
        },
        session=object(),
    )
    assert ok_res["status"] == "success"
    assert store.created_triggers[-1]["trigger_type"] == "indicator"

    # Event rule failures, calendar lookup edge cases, and active session branch
    assert cth._parse_iso_utc("") is None
    assert cth._parse_iso_utc("not-a-date") is None
    assert (await cth.ScheduleEventRuleHandler().execute({"action_on_trigger": "invalid"}, None))[
        "status"
    ] == "rejected"
    assert (await cth.ScheduleEventRuleHandler().execute({"offset_minutes": "bad"}, None))["status"] == "rejected"
    assert (await cth.ScheduleEventRuleHandler().execute({"blackout_duration_minutes": 0}, None))[
        "status"
    ] == "rejected"
    assert (await cth.ScheduleEventRuleHandler().execute({"event_time": "2020-01-01T00:00:00Z"}, None))[
        "status"
    ] == "rejected"

    import monika.application.bootstrap as boot_mod

    monkeypatch.setattr(boot_mod, "resolve_port", lambda name, *a, **k: (_ for _ in ()).throw(RuntimeError("no port")))
    assert (await cth.ScheduleEventRuleHandler().execute({"event_keyword": "NFP"}, None))["status"] == "rejected"
    # Verify real _trade_store port resolves cleanly + ISO-aware clock path
    monkeypatch.undo()
    assert cth._trade_store() is not None

    monkeypatch.setattr(cth, "_trade_store", lambda: store)
    naive_future = datetime(2026, 12, 3, 14, 0)
    monkeypatch.setattr(cth.clock, "now", lambda: datetime(2026, 12, 3, 12, 0))
    naive_match = datetime(2026, 12, 3, 14, 0)
    fake_market_store = SimpleNamespace(
        list_upcoming_calendar_events=AsyncMock(
            return_value=[
                {"event_name": "ECB Rate", "event_time": naive_future},
                {"event_name": "US NFP Payrolls", "event_time": "bad-ts"},
                {"event_name": "US NFP Payrolls Release", "event_time": "2026-12-03T15:00:00Z"},
            ]
        ),
    )
    monkeypatch.setattr(
        boot_mod,
        "resolve_port",
        lambda name, *a, **k: fake_market_store if name == "service_market_store" else store,
    )
    ok_ev = await cth.ScheduleEventRuleHandler().execute(
        {
            "event_keyword": "NFP",
            "currency": "USD",
            "offset_minutes": -30,
            "action_on_trigger": "block_new_entries",
            "symbols": ["EURUSD"],
        },
        None,
    )
    assert ok_ev["status"] == "success"
    assert store.created_triggers[-1]["trigger_type"] == "event_rule"

    # Matching event with naive datetime reaches parsed.tzinfo is None branch cleanly
    fake_market_store.list_upcoming_calendar_events = AsyncMock(
        return_value=[{"event_name": "FOMC Naive Rate", "event_time": naive_match}]
    )
    ok_naive_ev = await cth.ScheduleEventRuleHandler().execute({"event_keyword": "FOMC"}, session=object())
    assert ok_naive_ev["status"] == "success"

    # Unmatched calendar keyword (currency=None) & explicit tz-aware session branch
    monkeypatch.setattr(cth.clock, "now", lambda: datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc))
    no_ev = await cth.ScheduleEventRuleHandler().execute({"event_keyword": "NONEXISTENT"}, session=object())
    assert no_ev["status"] == "rejected"
    ok_sess = await cth.ScheduleEventRuleHandler().execute(
        {"event_title": "CPI", "event_time": "2026-12-03T13:00:00", "action_on_trigger": "notify_only"},
        session=object(),
    )
    assert ok_sess["status"] == "success"

    # Trigger active-session & tz-aware branch for create_indicator_alert with valid preplanned bracket & no note
    ok_tz = await cth.CreateIndicatorAlertHandler().execute(
        {
            "symbol": "EURUSD",
            "indicator": "RSI_14",
            "timeframe": "H1",
            "condition": "above",
            "threshold": 70.0,
            "action_on_trigger": "notify_only",
        },
        None,
    )
    assert ok_tz["status"] == "success"


@pytest.mark.asyncio
async def test_condition_event_rules_evaluator_and_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test causal custom/builtin indicator evaluation, cross detection, and event rule action dispatch."""
    now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    assert cer._ensure_utc(now.replace(tzinfo=None)).tzinfo == timezone.utc
    assert cer._parse_utc_timestamp(None) is None
    assert cer._parse_utc_timestamp("bad-ts") is None
    assert cer._compare_indicator_threshold("above", 50.0, float("nan"), None) is False
    assert cer._compare_indicator_threshold("unknown", 50.0, 55.0, 40.0) is False
    assert cer._compare_indicator_threshold("below", 50.0, 45.0, None) is True
    assert cer._compare_indicator_threshold("cross_above", 50.0, 55.0, 49.0) is True
    assert cer._compare_indicator_threshold("cross_below", 50.0, 45.0, 51.0) is True

    # Built-in causal series math (SMA, EMA, RSI, ATR, MACD, unknown)
    bars = _bars(40, rising=True)
    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    for key in ("SMA_10", "EMA_12", "RSI_14", "ATR_14", "MACD"):
        p, c = cer._compute_causal_builtin_series(key, closes, highs, lows)
        assert p is not None and c is not None
    assert cer._compute_causal_builtin_series("UNKNOWN", closes, highs, lows) == (None, None)

    # Helper edge branches for _condition_event_rules
    assert cer._parse_utc_timestamp(now.replace(tzinfo=None)) == now
    assert cer._parse_condition_dict(SimpleNamespace(condition_json={"a": 1})) == {"a": 1}
    assert cer._parse_condition_dict(SimpleNamespace(condition_json="[1,2]")) == {}
    assert cer._parse_condition_dict(SimpleNamespace(condition_json="{bad")) == {}
    assert cer._parse_condition_dict(SimpleNamespace(condition_json=123)) == {}
    assert cer._extract_finite_tail([True, "bad", float("nan")]) == (None, None)
    assert cer._extract_finite_tail([10.0]) == (None, 10.0)
    assert cer._compute_causal_builtin_series("SMA_5", [1.0], [1.0], [1.0]) == (None, None)
    assert cer._compute_causal_builtin_series("SMA_50", [1.0, 2.0, 3.0], [1.0, 2.0, 3.0], [1.0, 2.0, 3.0]) == (
        None,
        2.0,
    )
    assert cer._compute_causal_builtin_series("RSI_14", [1.0, 2.0], [1.0, 2.0], [1.0, 2.0]) == (None, None)
    assert (
        cer._compute_causal_builtin_series("RSI_3", [10.0, 11.0, 12.0, 13.0, 14.0], [10.0] * 5, [10.0] * 5)[1] == 100.0
    )
    assert (
        cer._compute_causal_builtin_series("RSI_3", [10.0, 10.0, 10.0, 10.0, 10.0], [10.0] * 5, [10.0] * 5)[1] == 50.0
    )
    assert cer._compute_causal_builtin_series("RSI_3", [14.0, 13.0, 12.0, 11.0, 10.0], [14.0] * 5, [10.0] * 5)[1] < 10.0
    assert cer._compute_causal_builtin_series("ATR_14", [1.0, 2.0], [1.0, 2.0], [1.0, 2.0]) == (None, None)
    assert cer._compute_causal_builtin_series("MACD", [1.0, 2.0], [1.0, 2.0], [1.0, 2.0]) == (None, None)

    assert (
        cer._extract_numeric_from_indicator_row(
            SimpleNamespace(timestamp=now - timedelta(days=2), value=1.0), "RSI", {}, now
        )
        is None
    )
    assert (
        cer._extract_numeric_from_indicator_row(
            SimpleNamespace(timestamp=now.replace(tzinfo=None), value_json="{bad"), "RSI", {}, now
        )
        is None
    )
    assert cer._extract_numeric_from_indicator_row(SimpleNamespace(value_json=55.5), "RSI", {}, now) == pytest.approx(
        55.5
    )
    assert cer._extract_numeric_from_indicator_row(
        SimpleNamespace(value_json={"rsi": 64.0}), "RSI", {"field": "rsi"}, now
    ) == pytest.approx(64.0)
    assert cer._extract_numeric_from_indicator_row(
        SimpleNamespace(value_json='{"macd": 0.42}'), "MACD", {}, now
    ) == pytest.approx(0.42)
    assert cer._extract_numeric_from_indicator_row(
        SimpleNamespace(value_json={"x": None, "y": 11.0}), "CUSTOM", {}, now
    ) == pytest.approx(11.0)
    assert cer._extract_numeric_from_indicator_row(SimpleNamespace(value_json={"x": None}), "CUSTOM", {}, now) is None
    assert cer._extract_numeric_from_indicator_row(72.5, "RSI", {}, now) == pytest.approx(72.5)
    assert cer._extract_numeric_from_indicator_row(SimpleNamespace(value="bad"), "RSI", {}, now) is None
    assert cer._extract_numeric_from_indicator_row(SimpleNamespace(value=True), "RSI", {}, now) is None

    # Built-in OHLCV + scalar row + last_value fallback + custom rejection paths
    fake_market_store = SimpleNamespace(list_ohlcv_bars=AsyncMock(return_value=bars))
    sent_msgs: list[str] = []
    fake_notifier = SimpleNamespace(send_message=AsyncMock(side_effect=lambda m: sent_msgs.append(m)))
    fake_notif_port = SimpleNamespace(create_notifier=lambda: fake_notifier)
    import monika.application.bootstrap as boot_mod

    monkeypatch.setattr(
        boot_mod,
        "resolve_port",
        lambda name, *a, **k: fake_market_store if name == "service_market_store" else fake_notif_port,
    )
    store = _DummyStore()
    assert (
        await cer.evaluate_indicator_condition(
            trigger=SimpleNamespace(id=1),
            cond={"symbol": "", "indicator": "RSI_14", "threshold": 50},
            store=store,
            now_utc=now,
            tx=object(),
        )
    )[0] is False
    assert (
        await cer.evaluate_indicator_condition(
            trigger=SimpleNamespace(id=1),
            cond={"symbol": "EURUSD", "indicator": "RSI_14", "threshold": "nan_str"},
            store=store,
            now_utc=now,
            tx=object(),
        )
    )[0] is False
    assert (
        await cer.evaluate_indicator_condition(
            trigger=SimpleNamespace(id=1),
            cond={"symbol": "EURUSD", "indicator": "RSI_14", "threshold": float("nan")},
            store=store,
            now_utc=now,
            tx=object(),
        )
    )[0] is False

    # Inactive / rejected / no bars / without timestamp col custom indicator
    monkeypatch.setattr(cer.CustomIndicatorService, "get_indicator", AsyncMock(return_value=None))
    assert (
        await cer.evaluate_indicator_condition(
            trigger=SimpleNamespace(id=2),
            cond={"symbol": "EURUSD", "indicator": "custom:none", "threshold": 1.0},
            store=store,
            now_utc=now,
            tx=object(),
        )
    )[0] is False
    monkeypatch.setattr(
        cer.CustomIndicatorService,
        "get_indicator",
        AsyncMock(return_value={"is_active": True, "validation_status": "rejected"}),
    )
    assert (
        await cer.evaluate_indicator_condition(
            trigger=SimpleNamespace(id=2),
            cond={"symbol": "EURUSD", "indicator": "custom:rej", "threshold": 1.0},
            store=store,
            now_utc=now,
            tx=object(),
        )
    )[0] is False
    monkeypatch.setattr(
        cer.CustomIndicatorService,
        "get_indicator",
        AsyncMock(
            return_value={
                "is_active": True,
                "validation_status": "validated",
                "python_code": "def compute(df):\n    return df['close']\n",
            }
        ),
    )
    fake_market_store.list_ohlcv_bars = AsyncMock(side_effect=RuntimeError("db off"))
    assert await cer._load_causal_bars("EURUSD", "H1", now, object()) == []
    assert (
        await cer.evaluate_indicator_condition(
            trigger=SimpleNamespace(id=2),
            cond={"symbol": "EURUSD", "indicator": "custom:nobars", "threshold": 1.0},
            store=store,
            now_utc=now,
            tx=object(),
        )
    )[0] is False

    # Built-in fallback to causal OHLCV & empty bars & scalar row with cached last_value
    bars_no_ts = [{k: v for k, v in b.items() if k != "timestamp"} for b in bars]
    fake_market_store.list_ohlcv_bars = AsyncMock(return_value=bars_no_ts)
    fired_tsless, _ = await cer.evaluate_indicator_condition(
        trigger=SimpleNamespace(id=3),
        cond={"symbol": "EURUSD", "indicator": "custom:nots", "threshold": 0.5, "condition": "above"},
        store=store,
        now_utc=now,
        tx=object(),
    )
    assert fired_tsless is True

    fake_market_store.list_ohlcv_bars = AsyncMock(return_value=bars)
    fired_builtin, _ = await cer.evaluate_indicator_condition(
        trigger=SimpleNamespace(id=4),
        cond={"symbol": "EURUSD", "indicator": "EMA_12", "threshold": 1.0, "condition": "above"},
        store=store,
        now_utc=now,
        tx=object(),
    )
    assert fired_builtin is True

    # Built-in scalar row + checker cache lookup + invalid last_value
    store.indicator_row = SimpleNamespace(value=75.0, timestamp=now)
    checker = SimpleNamespace(_last_indicator_values={10: 68.0}, settings={}, _per_asset=None)
    fired_cached, upd_cached = await cer.evaluate_indicator_condition(
        trigger=SimpleNamespace(id=10),
        cond={"symbol": "EURUSD", "indicator": "RSI_14", "condition": "cross_above", "threshold": 70.0},
        store=store,
        now_utc=now,
        tx=object(),
        checker=checker,
    )
    assert fired_cached is True and upd_cached["last_value"] == 75.0

    checker_nocache = SimpleNamespace(_last_indicator_values="not_a_dict", settings={}, _per_asset=None)
    assert (
        await cer.evaluate_indicator_condition(
            trigger=SimpleNamespace(id=12),
            cond={"symbol": "EURUSD", "indicator": "RSI_14", "condition": "cross_above", "threshold": 70.0},
            store=store,
            now_utc=now,
            tx=object(),
            checker=checker_nocache,
        )
    )[0] is False
    fired_badlast, _ = await cer.evaluate_indicator_condition(
        trigger=SimpleNamespace(id=None),
        cond={
            "symbol": "EURUSD",
            "indicator": "RSI_14",
            "condition": "cross_above",
            "threshold": 70.0,
            "last_value": "bad",
        },
        store=store,
        now_utc=now,
        tx=object(),
        checker=checker_nocache,
    )
    assert fired_badlast is False

    # Bool and NaN last_value fail closed
    assert (
        await cer.evaluate_indicator_condition(
            trigger=SimpleNamespace(id=12),
            cond={
                "symbol": "EURUSD",
                "indicator": "RSI_14",
                "condition": "cross_above",
                "threshold": 70.0,
                "last_value": True,
            },
            store=store,
            now_utc=now,
            tx=object(),
            checker=checker_nocache,
        )
    )[0] is False
    assert (
        await cer.evaluate_indicator_condition(
            trigger=SimpleNamespace(id=12),
            cond={
                "symbol": "EURUSD",
                "indicator": "RSI_14",
                "condition": "cross_above",
                "threshold": 70.0,
                "last_value": float("nan"),
            },
            store=store,
            now_utc=now,
            tx=object(),
            checker=checker_nocache,
        )
    )[0] is False

    store.indicator_row = SimpleNamespace(value=None, value_json=None, timestamp=now)
    fake_market_store.list_ohlcv_bars = AsyncMock(return_value=[])
    assert (
        await cer.evaluate_indicator_condition(
            trigger=SimpleNamespace(id=11),
            cond={"symbol": "EURUSD", "indicator": "UNKNOWN_X", "threshold": 1.0},
            store=store,
            now_utc=now,
            tx=object(),
        )
    )[0] is False

    # Restore valid bars for custom cross_above test
    fake_market_store.list_ohlcv_bars = AsyncMock(return_value=bars)
    monkeypatch.setattr(
        cer.CustomIndicatorService,
        "get_indicator",
        AsyncMock(
            return_value={
                "is_active": True,
                "validation_status": "validated",
                "render_mode": "oscillator",
                "python_code": "def compute(df):\n    return df['close']\n",
            }
        ),
    )

    checker = SimpleNamespace(_last_indicator_values={}, settings={}, _per_asset=None)
    trig = SimpleNamespace(id=55, trigger_type="indicator", condition_json={})
    fired, upd = await cer.evaluate_indicator_condition(
        trigger=trig,
        cond={
            "symbol": "EURUSD",
            "indicator": "custom:my_close",
            "timeframe": "H1",
            "condition": "cross_above",
            "threshold": 1.15,
        },
        store=store,
        now_utc=now,
        tx=object(),
        checker=checker,
    )
    assert fired is True and upd["last_value"] == pytest.approx(1.25)

    # Event rule evaluator error branches & missing exec_svc / notifier failure
    assert cer.evaluate_event_rule_condition({}, now) == "expired"
    assert cer.evaluate_event_rule_condition({"event_time": now.isoformat(), "offset_minutes": "bad"}, now) == "expired"

    no_exec_checker = SimpleNamespace(_execution_service=None, settings={}, _per_asset=None)
    for abort_mode in ("tighten_sl_to_be", "close_exposed", "propose_reanalysis"):
        await cer.dispatch_event_rule_action(
            no_exec_checker,
            SimpleNamespace(id=90, condition_json=json.dumps({"action_on_trigger": abort_mode})),
            store,
            [],
        )
    fake_notifier.send_message = AsyncMock(side_effect=RuntimeError("tg down"))
    await cer.dispatch_event_rule_action(
        no_exec_checker,
        SimpleNamespace(id=91, condition_json=json.dumps({"action_on_trigger": "notify_only"})),
        store,
        [],
    )
    fake_notifier.send_message = AsyncMock(side_effect=lambda m: sent_msgs.append(m))

    # Event rule evaluator + all action modes
    ev_cond = {
        "event_time": (now + timedelta(minutes=10)).isoformat(),
        "offset_minutes": -30,
        "blackout_duration_minutes": 45,
        "action_on_trigger": "block_new_entries",
        "symbols": ["EURUSD"],
    }
    assert cer.evaluate_event_rule_condition(ev_cond, now) == "fire"
    assert cer.evaluate_event_rule_condition(ev_cond, now - timedelta(hours=2)) == "pending"
    assert cer.evaluate_event_rule_condition(ev_cond, now + timedelta(hours=2)) == "expired"

    exec_svc = SimpleNamespace(
        apply_immediate_breakeven=AsyncMock(return_value={"updated": 1}),
        close_positions_batch=AsyncMock(return_value={"closed": 1}),
    )
    checker_exec = SimpleNamespace(
        _execution_service=exec_svc,
        settings={},
        _per_asset=SimpleNamespace(),
        _spawn_background_reanalysis=lambda s: None,
    )
    for mode in ("block_new_entries", "tighten_sl_to_be", "close_exposed", "propose_reanalysis", "notify_only"):
        c_dict = dict(ev_cond, action_on_trigger=mode, event_title="US CPI")
        t_obj = SimpleNamespace(id=77, trigger_type="event_rule", condition_json=json.dumps(c_dict))
        reanalyzed: list[str] = []
        await cer.dispatch_event_rule_action(checker_exec, t_obj, store, reanalyzed)
    assert "event_rule_blackout" in store.configs
    exec_svc.apply_immediate_breakeven.assert_awaited_once()
    exec_svc.close_positions_batch.assert_awaited_once()
    assert len(sent_msgs) == 8

    # Integrate with _trigger_evaluators + _trigger_actions end-to-end
    monkeypatch.setattr(trigger_checker.clock, "now", lambda: now)
    monkeypatch.setattr(trigger_checker, "_trigger_store", lambda: store)
    monkeypatch.setattr(trigger_checker, "get_session", lambda **k: store.open_tx())
    monkeypatch.setattr(trigger_checker, "safe_commit", AsyncMock())
    ev_trigger = SimpleNamespace(
        id=88, trigger_type="event_rule", condition_json=json.dumps(ev_cond), analysis=None, created_at=now
    )
    mock_checker = SimpleNamespace(
        max_age_hours=18,
        _trigger_age_exceeded=lambda *a, **k: False,
        _execution_service=exec_svc,
        settings={},
        _per_asset=None,
    )
    assert await _trigger_evaluators.evaluate_trigger(mock_checker, ev_trigger) is True
    await _trigger_actions.dispatch_fired_trigger_actions(mock_checker, ev_trigger, None, store, [])

    # TriggerEvaluator indicator invalid args & non-fired updates persisted condition_json cleanly
    assert (
        await _trigger_evaluators.check_indicator(SimpleNamespace(id=1), {"condition": "above", "threshold": 50})
        == "invalid"
    )
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=2), {"symbol": "EURUSD", "indicator": "RSI_14", "condition": "bad_op", "threshold": 50}
        )
        == "invalid"
    )
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=3),
            {"symbol": "EURUSD", "indicator": "RSI_14", "condition": "above", "threshold": "not_num"},
        )
        == "invalid"
    )
    assert (
        await _trigger_evaluators.check_indicator(
            SimpleNamespace(id=4),
            {"symbol": "EURUSD", "indicator": "RSI_14", "condition": "above", "threshold": float("nan")},
        )
        == "invalid"
    )

    non_fired_ind_trig = SimpleNamespace(
        id=99,
        trigger_type="indicator",
        symbol="EURUSD",
        condition_json=json.dumps(
            {"symbol": "EURUSD", "indicator": "RSI_14", "condition": "cross_above", "threshold": 90.0}
        ),
        analysis=None,
        created_at=now,
    )
    store.indicator_row = SimpleNamespace(value=55.0, timestamp=now)
    assert (
        await _trigger_evaluators.check_indicator(
            non_fired_ind_trig, json.loads(non_fired_ind_trig.condition_json), checker=mock_checker
        )
        is False
    )
    assert any(tid == 99 for tid, _ in store.updated_conditions)


@pytest.mark.asyncio
async def test_p6_repository_trigger_condition_and_type_persistence(db_session) -> None:
    """Verify SqlAlchemySchedulerTriggerRepository.update_trigger_condition & create_price_alert_trigger trigger_type."""
    from monika.infrastructure.database.repositories.scheduler_trigger_repository import (
        SqlAlchemySchedulerTriggerRepository,
    )
    from monika.infrastructure.database.repositories.tool_trade_intel_repository import (
        SqlAlchemyToolTradeIntelRepository,
    )

    t_repo = SqlAlchemyToolTradeIntelRepository()
    s_repo = SqlAlchemySchedulerTriggerRepository()
    now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    trig = await t_repo.create_price_alert_trigger(
        tx=db_session,
        condition_json='{"symbol":"EURUSD","threshold":70}',
        created_at=now,
        trigger_type="indicator",
    )
    assert trig.trigger_type == "indicator"
    await s_repo.update_trigger_condition(
        trigger_id=trig.id,
        condition_json='{"symbol":"EURUSD","threshold":70,"last_value":55.0}',
        tx=db_session,
    )
    await db_session.refresh(trig)
    assert '"last_value": 55.0' in trig.condition_json or '"last_value":55.0' in trig.condition_json
