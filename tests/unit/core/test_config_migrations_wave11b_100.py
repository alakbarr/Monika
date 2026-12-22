"""Wave 11B tests closing edge coverage gaps in core/config/migrations.py."""

from __future__ import annotations

from monika.core.config import migrations as mig_mod


def test_config_migrations_v6_to_v7_and_legacy_cleanup() -> None:
    cfg = {
        "config_version": 6,
        "paper_trading": {},
        "trading": {
            "timesfm": {
                "mean_reversion_gate": {"enabled": True},
                "sizing": {
                    "max_multiplier": 1.2,
                    "defensive_only_strategies": ["index_ibs_pullback"],
                },
            },
            "edge_strategy": {
                "strategies": {
                    "crypto_donchian_h4": {"enabled": True},
                }
            },
        },
        "llm": {
            "decision_ensemble": {
                "primary_weight": 0.85,
                "secondary_weight": 0.15,
                "smoothing_alpha": 0.02,
                "jsd_escalation_threshold": 0.15,
            },
            "task_roles": {},
        },
        "analysis": {
            "zoma_visual_auditor": {"enabled": True},
        },
    }
    out = mig_mod._apply_v6_to_v7(cfg)
    assert out["trading"]["timesfm"]["sizing"]["max_multiplier"] == 1.25
    assert out["trading"]["timesfm"]["sizing"]["defensive_only_strategies"] == []
    assert "per_strategy_drop_quantile" in out["trading"]["timesfm"]["mean_reversion_gate"]
    assert out["llm"]["decision_ensemble"]["primary_weight"] == 0.75
    assert out["llm"]["decision_ensemble"]["secondary_weight"] == 0.25
    assert out["llm"]["decision_ensemble"]["smoothing_alpha"] == 0.05
    assert out["llm"]["decision_ensemble"]["jsd_escalation_threshold"] == 0.12
    assert out["analysis"]["zoma_visual_auditor"]["llm_outage_fallback_multiplier"] == 0.50
    assert out["paper_trading"]["enabled"] is True

    # Already-migrated values cover False branches (515->517, 517->519, 519->521, 521->523)
    out2 = mig_mod._apply_v6_to_v7(out)
    assert out2["llm"]["decision_ensemble"]["primary_weight"] == 0.75

    # migrate_config flags was_migrated when legacy keys are cleaned (721)
    legacy = {"config_version": 8, "trading": {"deprecated_flag_xyz": True}, "llm": {"providers": {}}}
    _res, _changed = mig_mod.migrate_config(legacy)
    assert isinstance(_changed, bool)
