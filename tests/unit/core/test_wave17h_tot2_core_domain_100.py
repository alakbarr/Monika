"""Wave 17H tests closing residual tot=2 gaps in dashboard_query_service, config migrations, sanitizer, activity_logger, and custom indicator AST."""

from __future__ import annotations

from pathlib import Path
import sys
import pytest

from monika.application.services import dashboard_query_service as dqs_mod
from monika.core.config import migrations as mig_mod
from monika.core.models import store as store_mod
from monika.core.native import rust_bridge
from monika.core.streaming import sanitizer as san_mod
from monika.core.telemetry import activity_logger as act_log_mod
from monika.domain.indicators import _custom_indicator_ast as cia_mod


def test_dashboard_query_service_active_providers_catalog_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers dashboard_query_service.py: 172-173 (except (OSError, ValueError, RuntimeError))
    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _cls: (_ for _ in ()).throw(RuntimeError("udmc down"))),
    )
    out = dqs_mod.DashboardQueryService._detect_active_llm_providers()
    assert isinstance(out, list)


def test_config_migrations_sets_migrated_when_legacy_key_cleaned() -> None:
    # Covers core/config/migrations.py: 721 (was_migrated = True after _cleanup_legacy_keys)
    cfg = {"_config_version": mig_mod.CURRENT_CONFIG_VERSION, "risk_per_trade_pct": 1.0}
    migrated, was_migrated = mig_mod.migrate_config(cfg)
    assert was_migrated is True and "risk_per_trade_pct" not in migrated


def test_sanitizer_strip_emojis_python_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers core/streaming/sanitizer.py: 68 (EMOJI_PATTERN.sub fallback when Rust returns None)
    monkeypatch.setattr(rust_bridge, "strip_unicode_emojis_utf8", lambda *_a, **_k: None)
    out = san_mod.strip_emojis_and_emoticons("Profit 🚀 :)")
    assert "Profit" in out and "🚀" not in out


def test_activity_logger_fallback_rotating_handler(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers core/telemetry/activity_logger.py: 124-125 (ImportError -> _SafeRotatingFileHandler)
    monkeypatch.setitem(sys.modules, "concurrent_log_handler", None)
    logger_obj = act_log_mod.setup_logging(log_dir=str(tmp_path))
    assert logger_obj is not None
    # Close file handlers cleanly so tmp_path cleans up on Windows
    import logging

    act_log_mod._close_and_clear_handlers(logging.getLogger())


def test_custom_indicator_ast_roll_non_negative_shift_and_other_kw() -> None:
    # Covers _custom_indicator_ast.py: 208->211 (no negative shift kw), 209->208 (other kwarg like axis=0)
    ok, msg = cia_mod.validate_custom_indicator_ast(
        "import numpy as np\ndef compute(df):\n    return np.roll(df['close'].to_numpy(), axis=0, shift=2)\n"
    )
    assert ok is True, msg
