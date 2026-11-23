from __future__ import annotations

from datetime import datetime, timezone
from monika.domain.entities.trade_trigger import TradeTriggerEntity


def test_trade_trigger_entity_defaults_and_validation() -> None:
    trigger = TradeTriggerEntity(
        trigger_type="price_level",
        condition_json='{"level": 2650.0, "direction": "above"}',
    )
    assert trigger.status == "pending"
    assert trigger.trigger_type == "price_level"
    assert trigger.condition_json == '{"level": 2650.0, "direction": "above"}'
    assert trigger.fired_at is None
    assert isinstance(trigger.created_at, datetime)

    data = trigger.to_dict()
    assert data["status"] == "pending"
    assert data["trigger_type"] == "price_level"


def test_trade_trigger_entity_from_orm() -> None:
    now = datetime(2026, 11, 19, 12, 0, 0, tzinfo=timezone.utc)

    class _MockOrmTrigger:
        id = 42
        asset_analysis_id = 101
        trigger_type = "indicator"
        condition_json = '{"indicator": "RSI", "threshold": 30}'
        status = "fired"
        created_at = now
        fired_at = now

    orm_obj = _MockOrmTrigger()
    entity = TradeTriggerEntity.from_orm(orm_obj)
    assert entity.id == 42
    assert entity.asset_analysis_id == 101
    assert entity.trigger_type == "indicator"
    assert entity.status == "fired"
    assert entity.fired_at == now

    # Idempotent from_orm
    assert TradeTriggerEntity.from_orm(entity) is entity
