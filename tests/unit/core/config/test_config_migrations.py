from monika.core.config.migrations import CURRENT_CONFIG_VERSION, migrate_settings


def test_migrate_settings_backfills_sections_and_cleans_legacy():
    raw = {
        "environment": "production",
        "_config_version": 1,
        "token_budget": {"monthly_limit_usd": 200.0},
        "learning_loop": {"auto_promote_playbooks": True},
    }
    migrated, applied = migrate_settings(raw)

    assert migrated["_config_version"] == CURRENT_CONFIG_VERSION
    assert "execution" in migrated
    assert "paper_trading" in migrated
    assert "token_budget" not in migrated
    assert "learning_loop" not in migrated
    assert migrated["cost_tracking"]["monthly_budget_usd"] == 200.0
    assert len(applied) > 0


def test_migrate_settings_idempotent_on_current_version():
    raw = {
        "environment": "production",
        "_config_version": CURRENT_CONFIG_VERSION,
        "cost_tracking": {"monthly_budget_usd": 200.0},
    }
    migrated, applied = migrate_settings(raw)

    assert migrated["_config_version"] == CURRENT_CONFIG_VERSION
    assert applied == []
    assert migrated["cost_tracking"]["monthly_budget_usd"] == 200.0
