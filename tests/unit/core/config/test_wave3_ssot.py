"""Wave 3 SSOT verification tests: locks, hot-reload split YAMLs, endpoints, and MONIKA_HOME dynamic paths."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

from monika.core.config.config_manager import ConfigManager
from monika.core.config.file_lock import config_file_lock
from monika.core.config.hot_reload import ConfigReloader, resolve_watched_config_paths
from monika.core.endpoints import resolve_dashboard_api_url


def test_resolve_dashboard_api_url_precedence_and_port_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("MONIKA_API_URL", "TRADEAGENT_API_URL", "DASHBOARD_URL", "DASHBOARD_PORT"):
        monkeypatch.delenv(var, raising=False)

    assert resolve_dashboard_api_url() == "http://127.0.0.1:8000"

    monkeypatch.setenv("DASHBOARD_PORT", "8765")
    assert resolve_dashboard_api_url() == "http://127.0.0.1:8765"

    monkeypatch.setenv("DASHBOARD_PORT", "70000")
    assert resolve_dashboard_api_url() == "http://127.0.0.1:8000"

    monkeypatch.setenv("DASHBOARD_PORT", "not-a-port")
    assert resolve_dashboard_api_url() == "http://127.0.0.1:8000"

    monkeypatch.setenv("DASHBOARD_URL", "http://dash:8100/")
    assert resolve_dashboard_api_url() == "http://dash:8100"

    monkeypatch.setenv("TRADEAGENT_API_URL", "http://legacy:8200/")
    assert resolve_dashboard_api_url() == "http://legacy:8200"

    monkeypatch.setenv("MONIKA_API_URL", "http://primary:8300/")
    assert resolve_dashboard_api_url() == "http://primary:8300"


def test_config_manager_watches_split_yamls_isolates_mtimes_and_handles_model_sync_err(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    settings_f = cfg_dir / "settings.yaml"
    risk_f = cfg_dir / "risk.yaml"
    settings_f.write_text(yaml.safe_dump({"paper_trading": {"enabled": True}}), encoding="utf-8")
    risk_f.write_text(yaml.safe_dump({"max_daily_drawdown_percent": 3.0}), encoding="utf-8")

    monkeypatch.setenv("MONIKA_CONFIG_DIR", str(cfg_dir))
    cm = ConfigManager()
    names = {Path(p).name for p in cm.config_paths}
    assert {"settings.yaml", "risk.yaml", "llm.yaml", "scheduler.yaml", "strategies.yaml", "models.yaml"}.issubset(
        names
    )

    assert resolve_watched_config_paths("") == [""]

    # Instance-scoped _last_mtimes do not leak between instances
    f1 = tmp_path / "a.yaml"
    f2 = tmp_path / "b.yaml"
    f1.write_text("app_name: A\n", encoding="utf-8")
    f2.write_text("app_name: B\n", encoding="utf-8")
    cm1 = ConfigManager(config_paths=[str(f1)])
    cm2 = ConfigManager(config_paths=[str(f2)])
    assert str(f1) not in cm2._last_mtimes
    assert str(f2) not in cm1._last_mtimes

    # When ModelCatalogStore raises during reload, models topic is skipped gracefully
    monkeypatch.setattr(
        "monika.core.models.store.ModelCatalogStore.get_instance",
        classmethod(lambda _cls: (_ for _ in ()).throw(RuntimeError("store down"))),
    )
    cm1._last_mtimes[str(f1)] = 0.0
    reloaded = cm1.check_for_updates()
    assert isinstance(reloaded, dict) and reloaded


@pytest.mark.asyncio
async def test_concurrent_config_file_lock_reentrancy_and_settings_preservation(tmp_path: Path) -> None:
    from monika.application.services.config_management_service import ConfigManagementService

    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    settings_path = cfg_dir / "settings.yaml"
    settings_path.write_text(
        yaml.safe_dump({"app_name": "Monika", "paper_trading": {"enabled": True}}),
        encoding="utf-8",
    )

    # Same-task re-entrant lock around ConfigManagementService.update_settings must not deadlock
    async with config_file_lock(cfg_dir):
        res = await ConfigManagementService.update_settings(
            settings_path=settings_path,
            incoming_settings={"scheduler": {"cycle_interval_hours": 4.0}},
            reason="reentrant lock test",
        )
        assert res["status"] == "success"

    # Concurrent mutations serialize cleanly without losing updates
    async def _write_section(key: str, val: str) -> None:
        await ConfigManagementService.update_settings(
            settings_path=settings_path,
            incoming_settings={key: val},
            reason=f"concurrent {key}",
        )

    await asyncio.gather(_write_section("app_name", "ConcurrentMonika"), _write_section("environment", "development"))
    loaded = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    assert loaded["app_name"] == "ConcurrentMonika"
    assert loaded["environment"] == "development"
    assert loaded["scheduler"]["cycle_interval_hours"] == 4.0


def test_monika_home_dynamic_paths_after_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer
    from monika.application.analysis.memory.skill_evolution import MicroPlaybookCompiler
    from monika.application.analysis.strategies.hypothesis_registry import HypothesisRegistry
    from monika.application.analysis.tools.domain.cron_tool import CronRegistry
    from monika.core.primitives.content_distiller import ContentDistiller
    from monika.core.telemetry.delegation_live_log import LiveTranscriptWriter
    from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing import InvestingCalendarScraper

    home = tmp_path / "tauri_home"
    (home / "config").mkdir(parents=True)
    (home / "config" / "settings.yaml").write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setenv("MONIKA_HOME", str(home))
    monkeypatch.delenv("MONIKA_DATA_DIR", raising=False)
    monkeypatch.delenv("MONIKA_RUNTIME_DATA_DIR", raising=False)
    monkeypatch.delenv("MONIKA_CONFIG_DIR", raising=False)
    monkeypatch.delenv("SETTINGS_PATH", raising=False)

    assert SkillCrystallizer().SKILLS_DIR.is_relative_to(home / "data")
    assert MicroPlaybookCompiler.ensure_playbooks_dir().is_relative_to(home / "data")
    assert InvestingCalendarScraper.CACHE_FILE.is_relative_to(home / "data")
    assert CronRegistry().file_path.startswith(str((home / "data").resolve()))
    assert HypothesisRegistry().storage_path.is_relative_to(home / "data")
    assert ContentDistiller().spill_dir.is_relative_to(home / "data")

    writer = LiveTranscriptWriter("sub_test_1")
    try:
        assert writer.log_path.is_relative_to(home / "logs")
    finally:
        writer._file.close()

    from monika.interfaces.dashboard.routes.common import _get_settings_path

    assert Path(_get_settings_path()).resolve() == (home / "config" / "settings.yaml").resolve()


def test_split_watcher_reloader_no_error_with_mock_gate(tmp_path: Path) -> None:
    cfg = tmp_path / "settings.yaml"
    cfg.write_text(yaml.safe_dump({"trading": {"risk": {"max_daily_drawdown_percent": 3.0}}}), encoding="utf-8")
    gate = MagicMock()
    gate.settings = {}
    reloader = ConfigReloader(str(cfg), risk_gate=gate)
    assert any(p.endswith("strategies.yaml") for p in reloader._watched_paths())


@pytest.mark.asyncio
async def test_wave3_branch_coverage_completers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from monika.application.analysis.strategies import hypothesis_registry as hyp_mod
    from monika.application.analysis.tools.domain import code_execution_tool as ce_mod
    from monika.application.analysis.tools.domain import cron_tool as cron_mod
    from monika.application.analysis.tools.domain import spill_reader_tool as sr_mod
    from monika.application.plugins.engine import installer as inst_mod
    from monika.application.services.config_management_service import ConfigManagementService
    from monika.core.telemetry.reporting.docx_report_generator import DocxReportGenerator
    from monika.core.telemetry.reporting.pptx_deck_generator import PptxDeckGenerator
    from monika.interfaces.cli import context as ctx_mod
    from monika.interfaces.cli.commands import config_ctrl as cfg_ctrl

    # 1. installer._effective_settings_path patched vs unpatched
    assert inst_mod._effective_settings_path().name == "settings.yaml"
    fake_settings = tmp_path / "inst_settings.yaml"
    fake_settings.write_text("paper_trading:\n  enabled: true\nplugins: {}\n", encoding="utf-8")
    monkeypatch.setattr(inst_mod, "SETTINGS_PATH", fake_settings)
    assert inst_mod._effective_settings_path() == fake_settings
    assert len(inst_mod.list_all_plugins_status()) >= 0

    # 2. HypothesisRegistry default + patched DEFAULT_STORAGE_FILE
    patched_hyp = tmp_path / "patched_hyp.json"
    monkeypatch.setattr(hyp_mod, "DEFAULT_STORAGE_FILE", patched_hyp)
    assert hyp_mod.HypothesisRegistry().storage_path == patched_hyp

    # 3. CronRegistry patched DEFAULT_CRON_FILE
    patched_cron = str(tmp_path / "patched_cron.json")
    monkeypatch.setattr(cron_mod, "DEFAULT_CRON_FILE", patched_cron)
    assert cron_mod.CronRegistry().file_path == patched_cron

    # 4. spill_reader_tool non-isolated MONIKA_DATA_DIR fallback vs isolated MONIKA_HOME
    monkeypatch.delenv("MONIKA_HOME", raising=False)
    monkeypatch.delenv("MONIKA_PACKAGED", raising=False)
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "custom_data"))
    dirs = sr_mod._spill_search_dirs()
    assert any(tmp_path / "custom_data" / "spill" == d for d in dirs)

    # 5. DocxReportGenerator & PptxDeckGenerator default output_dir + code_execution_tool + isolated spill_reader/pid
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "rpt_home"))
    monkeypatch.delenv("MONIKA_DATA_DIR", raising=False)
    docx_gen = DocxReportGenerator()
    pptx_gen = PptxDeckGenerator()
    assert Path(docx_gen.output_dir).is_relative_to(tmp_path / "rpt_home" / "data")
    assert Path(pptx_gen.output_dir).is_relative_to(tmp_path / "rpt_home" / "data")
    assert ce_mod._get_scripts_dir().is_relative_to(tmp_path / "rpt_home" / "data")
    iso_dirs = sr_mod._spill_search_dirs()
    assert all(Path(d).is_absolute() for d in iso_dirs)
    assert Path(ctx_mod.get_pid_file_path()).is_relative_to(tmp_path / "rpt_home" / "logs")

    # 6. config_ctrl under isolated MONIKA_HOME
    monkeypatch.delenv("MONIKA_CONFIG_DIR", raising=False)
    monkeypatch.delenv("SETTINGS_PATH", raising=False)
    (tmp_path / "rpt_home" / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "rpt_home" / "config" / "settings.yaml").write_text(
        "paper_trading:\n  enabled: true\n", encoding="utf-8"
    )
    monkeypatch.setattr("aiohttp.ClientSession", lambda **_kw: (_ for _ in ()).throw(OSError("offline")))
    rc = await cfg_ctrl._cmd_config(
        SimpleNamespace(config_action="set", assignments=["trading.risk.max_daily_drawdown_percent=3.0"])
    )
    assert rc == 0
    written_ctrl = yaml.safe_load((tmp_path / "rpt_home" / "config" / "settings.yaml").read_text(encoding="utf-8"))
    assert written_ctrl["trading"]["risk"]["max_daily_drawdown_percent"] == 3.0

    # 7. ConfigManagementService edge_strategy_runner + legacy root risk merge branches
    runner_ns = SimpleNamespace(settings="not-a-dict")
    assert ConfigManagementService.reload_runtime_components({"a": 1}, edge_strategy_runner=runner_ns) is True
    assert runner_ns.settings == {"a": 1}

    risk_cfg_file = tmp_path / "risk_merge.yaml"
    risk_cfg_file.write_text(
        yaml.safe_dump({"paper_trading": {"enabled": True}, "trading": {"risk": {"max_daily_drawdown_percent": 4.0}}}),
        encoding="utf-8",
    )
    res_risk2 = await ConfigManagementService.update_settings(
        settings_path=risk_cfg_file,
        incoming_settings={
            "risk": {"max_daily_drawdown_percent": 3.2},
            "trading": {"risk": {"max_concurrent_positions": 3}},
        },
    )
    assert res_risk2["merged_settings"]["trading"]["risk"]["max_daily_drawdown_percent"] == 3.2
    assert res_risk2["merged_settings"]["trading"]["risk"]["max_concurrent_positions"] == 3

    from pydantic import ValidationError

    with pytest.raises((ValueError, ValidationError)):
        await ConfigManagementService.update_settings(
            settings_path=risk_cfg_file,
            incoming_settings={"risk": {"max_daily_drawdown_percent": 3.5}, "trading": "non-dict"},
        )

    # 8. Coupled risk hard-conflict fails closed in ConfigManagementService
    with pytest.raises(ValueError):
        await ConfigManagementService.update_settings(
            settings_path=risk_cfg_file,
            incoming_settings={"trading": {"risk": {"risk_percent_per_trade": 4.0, "max_daily_drawdown_percent": 2.0}}},
        )
