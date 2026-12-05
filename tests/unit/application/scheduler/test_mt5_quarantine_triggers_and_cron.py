"""Unit tests for behavioral quarantine, 7-day/indicator/pre-news triggers, and WIB-aware mission cron."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.application.analysis.tools.domain.cron_tool import (
    CronActionInput,
    CronRegistry,
    _convert_cron_to_utc,
    handle_manage_cron,
)
from monika.application.analysis.tools.handlers.trade_intel import _user_alert_helpers as uah
from monika.application.analysis.tools.handlers.trade_intel.operations import handle_create_price_alert
from monika.application.scheduler import _trigger_actions, _trigger_evaluators
from monika.application.scheduler.unified_cron_engine import UnifiedCronEngine
from monika.domain.risk.entry_evaluator import build_entry_checks
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.database.domain_models.base import Base
from monika.infrastructure.database.domain_models.system import UserPreference
from monika.infrastructure.database.repositories._risk_state_mixin import _RiskStateComponent


class _FakeRiskRepo(_RiskStateComponent):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def _run_read(self, session, fn):
        if session is not None:
            return await fn(session)
        async with self._sf() as s:
            return await fn(s)


@pytest.mark.asyncio
async def test_risk_state_mixin_list_user_preferences_by_prefix(tmp_path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'prefs.db'}"
    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)

    async with sf() as session:
        session.add_all(
            [
                UserPreference(
                    user_id="default",
                    category="quarantine",
                    key="quarantine_revenge",
                    value_json=json.dumps({"alert_type": "revenge", "cooldown_until": "2099-01-01T00:00:00+00:00"}),
                    is_active=True,
                ),
                UserPreference(
                    user_id="default",
                    category="quarantine",
                    key="quarantine_old",
                    value_json=json.dumps({"alert_type": "old", "cooldown_until": "2099-01-01T00:00:00+00:00"}),
                    is_active=False,
                ),
                UserPreference(
                    user_id="default",
                    category="other",
                    key="other_pref",
                    value_json="{}",
                    is_active=True,
                ),
            ]
        )
        await session.commit()

        repo = _FakeRiskRepo(sf)
        rows = await repo.list_user_preferences_by_prefix("quarantine_", tx=session)
        assert len(rows) == 1
        assert rows[0]["key"] == "quarantine_revenge"
    await engine.dispose()


@pytest.mark.asyncio
async def test_risk_gate_behavioral_quarantine_enforcement() -> None:
    now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
    future = (now + timedelta(hours=2)).isoformat()
    past = (now - timedelta(hours=2)).isoformat()

    provider = MagicMock()
    gate = RiskGate({}, data_provider=provider)

    # Backtest / None session / missing method -> allow
    assert await gate._check_behavioral_quarantine(None) == (True, "OK")
    assert await gate._check_behavioral_quarantine(object(), is_backtest=True) == (True, "OK")
    legacy_gate = RiskGate({}, data_provider=SimpleNamespace())
    assert await legacy_gate._check_behavioral_quarantine(object()) == (True, "OK")

    # Active quarantine -> fail-closed
    provider.list_user_preferences_by_prefix = AsyncMock(
        return_value=[{"key": "quarantine_fomo", "value": json.dumps({"alert_type": "fomo", "cooldown_until": future})}]
    )
    ok, msg = await gate._check_behavioral_quarantine(object(), as_of=now)
    assert ok is False
    assert "fomo" in msg

    # Expired quarantine -> allow
    provider.list_user_preferences_by_prefix = AsyncMock(
        return_value=[{"key": "quarantine_fomo", "value": {"alert_type": "fomo", "cooldown_until": past}}]
    )
    assert await gate._check_behavioral_quarantine(object(), as_of=now) == (True, "OK")

    # Malformed rows -> fail-closed
    for bad_rows in (
        ["not_a_dict"],
        [{"key": "quarantine_x", "value": "{bad_json"}],
        [{"key": "quarantine_x", "value": {"alert_type": "x"}}],
        [{"key": "quarantine_x", "value": {"cooldown_until": "not-a-date"}}],
    ):
        provider.list_user_preferences_by_prefix = AsyncMock(return_value=bad_rows)
        ok_bad, msg_bad = await gate._check_behavioral_quarantine(object(), as_of=now)
        assert ok_bad is False
        assert "Malformed" in msg_bad

    # Wired in entry_evaluator
    sizing = SimpleNamespace(lot_size=0.01, risk_amount=10.0, risk_pct=0.5, rr_ratio=2.0)
    checks = build_entry_checks(
        gate,
        session=object(),
        symbol="EURUSD",
        direction="BUY",
        sizing=sizing,
        equity=1000.0,
        analysis=None,
        as_of=now,
        simulated_positions=None,
        simulated_daily_pnl=None,
        is_backtest=False,
        effective_pair_group=None,
        effective_is_paper=False,
        effective_slot=None,
        decision_source=None,
    )
    names = [name for name, coro in checks]
    assert "behavioral_quarantine" in names
    for _, coro in checks:
        coro.close()


@pytest.mark.asyncio
async def test_trigger_evaluators_7day_ttl_and_pre_news_shield() -> None:
    now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
    checker = MagicMock()
    checker.max_age_hours = 18.0
    checker._trigger_age_exceeded = lambda trig, max_hours: (now - trig.created_at).total_seconds() > max_hours * 3600
    checker._check_price_level = AsyncMock(return_value=False)
    checker._check_indicator = AsyncMock(return_value=True)

    # 24h old user alert with default 168h TTL should NOT expire
    user_trig = SimpleNamespace(
        id=1,
        trigger_type="price_level",
        condition_json=json.dumps({"is_user_alert": True, "symbol": "XAUUSD", "price": 2500.0}),
        created_at=now - timedelta(hours=24),
    )
    assert await _trigger_evaluators.evaluate_trigger(checker, user_trig) is False

    # Invalid expires_in_hours falls back to 168h
    bad_ttl_trig = SimpleNamespace(
        id=2,
        trigger_type="price_level",
        condition_json=json.dumps({"is_user_alert": True, "expires_in_hours": "bad", "symbol": "XAUUSD"}),
        created_at=now - timedelta(hours=24),
    )
    assert await _trigger_evaluators.evaluate_trigger(checker, bad_ttl_trig) is False

    # Indicator via price_level with condition["indicator"]
    ind_trig = SimpleNamespace(
        id=3,
        trigger_type="price_level",
        condition_json=json.dumps({"is_user_alert": True, "indicator": "rsi", "symbol": "EURUSD"}),
        created_at=now - timedelta(hours=2),
    )
    assert await _trigger_evaluators.evaluate_trigger(checker, ind_trig) is True

    # Pre-news shield evaluation
    ev_time = now + timedelta(minutes=20)
    shield_trig = SimpleNamespace(
        id=4,
        trigger_type="pre_news_shield",
        condition_json=json.dumps({"pre_news_shield": True, "event_time": ev_time.isoformat(), "lead_minutes": 30}),
        created_at=now - timedelta(hours=1),
    )
    with patch("monika.application.scheduler.trigger_checker.clock") as mock_clock:
        mock_clock.now.return_value = now
        assert await _trigger_evaluators.evaluate_trigger(checker, shield_trig) is True

        mock_clock.now.return_value = ev_time - timedelta(minutes=45)
        assert await _trigger_evaluators.evaluate_trigger(checker, shield_trig) is False

        mock_clock.now.return_value = ev_time + timedelta(minutes=35)
        assert await _trigger_evaluators.evaluate_trigger(checker, shield_trig) == "expired"

    bad_shield = SimpleNamespace(
        id=5,
        trigger_type="pre_news_shield",
        condition_json=json.dumps({"pre_news_shield": True}),
        created_at=now,
    )
    assert await _trigger_evaluators.evaluate_trigger(checker, bad_shield) == "invalid"


@pytest.mark.asyncio
async def test_trigger_actions_pre_news_shield_indonesian_alert() -> None:
    now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
    ev_time = now + timedelta(minutes=15)
    trig = SimpleNamespace(
        id=99,
        asset_analysis_id=None,
        condition_json=json.dumps(
            {
                "pre_news_shield": True,
                "event_title": "US CPI YoY",
                "event_time": ev_time.isoformat(),
                "lead_minutes": 30,
            }
        ),
    )
    notifier = MagicMock()
    notifier.send_message = AsyncMock()
    notif_port = MagicMock()
    notif_port.create_notifier.return_value = notifier

    checker = SimpleNamespace(_execution_service=None, _per_asset=None)
    with (
        patch("monika.application.bootstrap.resolve_port", return_value=notif_port),
        patch("monika.application.scheduler.trigger_checker.clock") as mock_clock,
    ):
        mock_clock.now.return_value = now
        await _trigger_actions.dispatch_fired_trigger_actions(checker, trig, "XAUUSD", MagicMock(), [])

    notifier.send_message.assert_awaited_once()
    sent_text = notifier.send_message.call_args[0][0]
    assert "US CPI YoY" in sent_text
    assert "15 menit" in sent_text
    assert "secure_positions" in sent_text
    assert "pause_trading" in sent_text


@pytest.mark.asyncio
async def test_user_alert_helpers_full_branch_coverage() -> None:
    fake_store = MagicMock()
    created_triggers: list[SimpleNamespace] = []

    async def _fake_create(*, tx, condition_json, created_at):
        idx = len(created_triggers) + 1
        if idx == 5:
            trig = SimpleNamespace(id=idx, condition_json=condition_json)
        else:
            trig = SimpleNamespace(id=idx, trigger_type="price_level", condition_json=condition_json)
        created_triggers.append(trig)
        return trig

    fake_store.create_price_alert_trigger = AsyncMock(side_effect=_fake_create)
    fake_provider = MagicMock()
    now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)

    with (
        patch("monika.application.bootstrap.resolve_port", return_value=fake_store),
        patch.object(uah, "get_default_risk_data_provider", return_value=fake_provider),
        patch.object(uah.clock, "now", return_value=now),
    ):
        # Validation & no_session
        err_res = await uah.handle_create_price_alert_impl({"symbol": "", "price_level": 0})
        assert "error" in err_res
        no_sess = await uah.handle_create_price_alert_impl({"symbol": "EUR/USD", "price_level": 1.1})
        assert no_sess == {"status": "no_session"}

        # close_above & close_below & clamping
        res_above = await uah.handle_create_price_alert_impl(
            {"symbol": "EUR/USD", "price_level": 1.12, "indicator": "close_above", "expires_in_hours": 0.2},
            session=object(),
        )
        assert res_above["condition"] == "above"
        assert res_above["expires_in_hours"] == 1.0

        res_below = await handle_create_price_alert(
            {"symbol": "EUR/USD", "price_level": 1.08, "indicator": "close_below", "expires_in_hours": 900},
            session=object(),
        )
        assert res_below["condition"] == "below"
        assert res_below["expires_in_hours"] == 720.0

        # Indicator alert (rsi) + trigger_reanalysis
        res_ind = await uah.handle_create_price_alert_impl(
            {
                "symbol": "XAUUSD",
                "threshold": 70.0,
                "indicator": "rsi",
                "timeframe": "h4",
                "trigger_reanalysis": True,
            },
            session=object(),
        )
        assert res_ind["status"] == "created"
        assert created_triggers[-1].trigger_type == "indicator"

        # Pre-news shield: no_session
        assert await uah.handle_schedule_pre_news_shield({}) == {"status": "no_session"}

        # Pre-news shield: explicit event
        handler = uah.SchedulePreNewsShieldHandler()
        explicit_res = await handler.execute(
            {"event_time": "2026-05-01T14:00:00+00:00", "event_title": "US NFP", "lead_minutes": 30},
            session=object(),
        )
        assert explicit_res["created"] == 1
        assert created_triggers[-1].trigger_type == "pre_news_shield"

        # Pre-news shield: calendar with no high-impact events (and naive clock.now)
        fake_provider.get_economic_calendar_events = AsyncMock(return_value=[{"impact": "low", "title": "Minor"}])
        with patch.object(uah.clock, "now", return_value=datetime(2026, 5, 1, 12, 0)):
            no_ev = await uah.handle_schedule_pre_news_shield({}, session=object())
        assert no_ev["status"] == "no_events"

        # Pre-news shield: calendar with high-impact event (datetime event_time)
        fake_provider.get_economic_calendar_events = AsyncMock(
            return_value=[{"impact": "high", "title": "FOMC Rate Decision", "event_time": now + timedelta(hours=3)}]
        )
        cal_res = await uah.handle_schedule_pre_news_shield({}, session=object())
        assert cal_res["created"] == 1


@pytest.mark.asyncio
async def test_wib_aware_cron_and_mission_escalation(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _convert_cron_to_utc("0 7 * * 1-5", "Asia/Jakarta") == "0 0 * * 1-5"
    assert _convert_cron_to_utc("0 2 * * 1-5", "Asia/Jakarta") == "0 19 * * 0-4"
    assert _convert_cron_to_utc("0 7 * * 1-5", "UTC") == "0 7 * * 1-5"

    from monika.application.analysis.tools.domain import cron_tool as cron_tool_mod

    reg = CronRegistry(file_path=str(tmp_path / "cron.json"))
    fake_engine = MagicMock()
    monkeypatch.setattr(cron_tool_mod, "_cron_registry", reg)
    with patch("monika.application.scheduler.unified_cron_engine.get_unified_cron_engine", return_value=fake_engine):
        bad_tz = await handle_manage_cron(
            CronActionInput(
                action="add",
                name="bad_tz_job",
                cron_expression="0 7 * * 1-5",
                instruction="Check XAUUSD daily bias",
                timezone="Invalid/Zone",
            )
        )
        assert bad_tz["success"] is False

        ok_res = await handle_manage_cron(
            CronActionInput(
                action="add",
                name="wib_morning_scan",
                cron_expression="0 7 * * 1-5",
                instruction="Scan XAUUSD morning setup",
                timezone="Asia/Jakarta",
                target_delivery="telegram",
                launch_mission=True,
            )
        )
        assert ok_res["success"] is True
        fake_engine.register_job.assert_called_once()
        kw = fake_engine.register_job.call_args.kwargs
        assert kw["schedule_expression"] == "0 0 * * 1-5"
        assert kw["target_delivery"] == "telegram"
        assert kw["metadata"]["launch_mission"] is True

    # UnifiedCronEngine mission escalation
    UnifiedCronEngine.reset()
    engine = UnifiedCronEngine(db_path=str(tmp_path / "engine_jobs.db"))
    job = engine.register_job(
        job_id="mission_cron",
        schedule_expression="0 0 * * 1-5",
        prompt="Deep research XAUUSD",
        target_delivery="telegram",
        target_destination="12345",
        metadata={"launch_mission": True},
    )
    fake_mission_svc = MagicMock()
    fake_mission_svc.start_mission = AsyncMock(return_value=(SimpleNamespace(mission_id="msn_abc123"), True))

    monkeypatch.setattr(engine, "_deliver_job_output", MagicMock())
    with (
        patch(
            "monika.application.agent.missions.mission_service.get_autonomous_mission_service",
            return_value=fake_mission_svc,
        ),
        patch(
            "monika.application.scheduler.unified_cron_engine.run_coro_sync",
            side_effect=lambda coro, *_a, **_kw: (coro.close(), (SimpleNamespace(mission_id="msn_abc123"), True))[1],
        ),
    ):
        engine._dispatch_job(job)

    fake_mission_svc.start_mission.assert_called_once_with(
        goal="Deep research XAUUSD",
        origin_channel="telegram",
        origin_chat_id="12345",
    )
    engine.close()
    UnifiedCronEngine.reset()
