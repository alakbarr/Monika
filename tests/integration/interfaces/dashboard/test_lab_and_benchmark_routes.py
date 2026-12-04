"""Integration tests for Lab Strategy CRUD, AI Draft, Analytics, Benchmark Catalog & Apply Winner."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.core.config import settings as settings_mod
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import BacktestRun, Base
from monika.interfaces.dashboard.api import app
from monika.interfaces.dashboard.routes import common as common_mod


def _seed_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(
        """
system:
  environment: development
llm:
  providers:
    openai:
      api_key_env: OPENAI_API_KEY
  model_catalog:
    openai/custom-bench-pro:
      provider: openai
      deprecated: false
      max_output_tokens: 16384
  task_roles:
    stage1_fundamental:
      primary: gemini-4-neon-xhigh
      provider: gemini
benchmark:
  candidates:
    - id: gemini-4-hydrogen-high
      name: gemini-4-hydrogen-high
      provider: gemini
      model_id: gemini-4-hydrogen-high
      enabled: true
trading:
  paper_trading:
    enabled: true
""".strip()
        + "\n",
        encoding="utf-8",
    )
    from monika.interfaces.dashboard.routes import config as cfg_route_mod

    monkeypatch.setenv("MONIKA_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("SETTINGS_PATH", str(cfg_path))
    monkeypatch.setattr(settings_mod, "resolve_config_path", lambda: str(cfg_path))
    monkeypatch.setattr(cfg_route_mod, "_resolve_settings_path", lambda: str(cfg_path))
    settings_mod.reset_lkg_settings_cache()
    return cfg_path


@pytest.mark.asyncio
async def test_lab_strategy_routes_and_benchmark_winner_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_infra_ports_registered()
    common_mod._dependencies.clear()
    _seed_settings(tmp_path, monkeypatch)

    monkeypatch.setenv("DASHBOARD_API_KEYS", "operator:op-key-1,admin:admin-key-1")

    db_file = tmp_path / "routes_lab.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    monkeypatch.setattr(db_mod, "get_session", session_factory)

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # 1) Indicators & Benchmark catalog models include custom catalog model
            op_hdr = {"Authorization": "Bearer op-key-1"}
            ind_resp = await ac.get("/api/v1/backtest/indicators", headers=op_hdr)
            assert ind_resp.status_code == 200
            assert len(ind_resp.json()["indicators"]) >= 25

            mod_resp = await ac.get("/api/v1/benchmark/models", headers=op_hdr)
            assert mod_resp.status_code == 200
            assert "openai/custom-bench-pro" in mod_resp.json()["candidates"]

            # 2) Validate endpoint rejects AST escape exploit
            bad_val = await ac.post(
                "/api/v1/backtest/strategies/validate",
                headers=op_hdr,
                json={"mode": "python", "python_code": "def evaluate(bars, indicators):\n    return bars.gi_frame\n"},
            )
            assert bad_val.status_code == 200
            assert bad_val.json()["valid"] is False

            # 3) Strategy CRUD (requires Operator)
            unauth_create = await ac.post(
                "/api/v1/backtest/strategies",
                json={"name": "Nope", "mode": "python", "python_code": "def evaluate(b,i): return None"},
            )
            assert unauth_create.status_code in (401, 403)
            visual_rules = {
                "entry_logic": "ALL",
                "long_rules": [
                    {
                        "id": "1",
                        "left": {"indicator": "rsi", "params": {"period": 14}},
                        "op": "<",
                        "right": {"type": "constant", "value": 30},
                    }
                ],
                "short_rules": [
                    {
                        "id": "2",
                        "left": {"indicator": "rsi", "params": {"period": 14}},
                        "op": ">",
                        "right": {"type": "constant", "value": 70},
                    }
                ],
                "risk": {"sl_mode": "atr", "sl_atr_mult": 1.5, "tp_atr_mult": 3.0, "risk_per_trade_pct": 1.0},
            }
            created = await ac.post(
                "/api/v1/backtest/strategies",
                headers=op_hdr,
                json={
                    "name": "RSI Extreme",
                    "mode": "visual",
                    "symbol": "XAUUSD",
                    "timeframe": "H1",
                    "visual_rules": visual_rules,
                },
            )
            assert created.status_code == 200
            strat_id = created.json()["strategy"]["id"]

            exported = await ac.post(f"/api/v1/backtest/strategies/{strat_id}/export-python", headers=op_hdr)
            assert exported.status_code == 200 and exported.json()["valid"] is True
            assert "def evaluate(bars, indicators):" in exported.json()["compiled_code"]

            ai_draft = await ac.post(
                "/api/v1/backtest/strategies/ai-draft",
                headers=op_hdr,
                json={"prompt": "Create an SMC BOS strategy", "symbol": "XAUUSD", "timeframe": "H1", "mode": "python"},
            )
            assert ai_draft.status_code == 200 and ai_draft.json()["valid"] is True

            # Queue unknown custom strategy -> 404
            missing_run = await ac.post(
                "/api/v1/backtest/run",
                headers=op_hdr,
                json={"days": 30, "custom_strategy_id": "missing_strat_xyz"},
            )
            assert missing_run.status_code == 404

            # Queue valid custom strategy with patched execution
            with patch(
                "monika.application.services.backtest_service.BacktestService.execute_backtest",
                new=AsyncMock(return_value=99),
            ):
                queued = await ac.post(
                    "/api/v1/backtest/run",
                    headers=op_hdr,
                    json={"days": 30, "custom_strategy_id": strat_id, "symbol": "XAUUSD", "timeframe": "H1"},
                )
                assert queued.status_code == 200 and queued.json()["status"] == "queued"

            # Analytics endpoint serves persisted snapshot
            async with session_factory() as s:
                from datetime import datetime, timezone

                run = BacktestRun(
                    mode="custom",
                    start_date=datetime(2026, 11, 1, tzinfo=timezone.utc),
                    end_date=datetime(2026, 11, 20, tzinfo=timezone.utc),
                    initial_equity=10000.0,
                    final_equity=10850.0,
                    total_trades=12,
                    win_rate=58.3,
                    profit_factor=1.8,
                    sharpe_ratio=1.5,
                    max_drawdown_pct=4.1,
                    settings_snapshot={
                        "custom_strategy_id": strat_id,
                        "custom_strategy_name": "RSI Extreme",
                        "symbol": "XAUUSD",
                        "timeframe": "H1",
                        "equity_curve": [
                            {"timestamp": "2026-11-20T00:00:00+00:00", "equity": 10850.0, "drawdown_pct": 0.0}
                        ],
                        "monte_carlo": {"var_95_drawdown_pct": 5.2},
                        "cscv_pbo": {"pbo": 0.18, "is_overfit": False},
                        "tearsheet": {"total_net_pnl": 850.0},
                    },
                )
                s.add(run)
                await s.commit()
                await s.refresh(run)
                run_id = int(run.id)

            ana = await ac.get(f"/api/v1/backtest/runs/{run_id}/analytics", headers=op_hdr)
            assert ana.status_code == 200
            assert ana.json()["cscv_pbo"]["pbo"] == 0.18

            # Additional CRUD/validate/AI-draft/404 coverage paths
            assert (await ac.get("/api/v1/backtest/strategies", headers=op_hdr)).status_code == 200
            assert (await ac.get("/api/v1/backtest/strategies?active_only=true", headers=op_hdr)).status_code == 200
            assert (await ac.get("/api/v1/backtest/strategies/missing_id", headers=op_hdr)).status_code == 404
            assert (await ac.get(f"/api/v1/backtest/strategies/{strat_id}", headers=op_hdr)).status_code == 200
            assert (await ac.get("/api/v1/backtest/runs/999999/analytics", headers=op_hdr)).status_code == 404
            assert (
                await ac.post("/api/v1/backtest/strategies/missing_id/export-python", headers=op_hdr)
            ).status_code == 404
            assert (await ac.delete("/api/v1/backtest/strategies/missing_id", headers=op_hdr)).status_code == 404

            val_with_id = await ac.post(
                "/api/v1/backtest/strategies/validate",
                headers=op_hdr,
                json={"mode": "visual", "visual_rules": visual_rules, "strategy_id": strat_id},
            )
            assert val_with_id.status_code == 200 and val_with_id.json()["valid"] is True

            upd = await ac.put(
                f"/api/v1/backtest/strategies/{strat_id}",
                headers=op_hdr,
                json={
                    "name": "RSI Updated",
                    "mode": "visual",
                    "symbol": "XAUUSD",
                    "timeframe": "H4",
                    "visual_rules": visual_rules,
                },
            )
            assert upd.status_code == 200 and upd.json()["strategy"]["name"] == "RSI Updated"
            assert (
                await ac.put(
                    "/api/v1/backtest/strategies/missing_id",
                    headers=op_hdr,
                    json={"name": "Missing", "mode": "visual", "symbol": "XAUUSD", "timeframe": "H1"},
                )
            ).status_code == 404

            # AI draft Bollinger + Mean Reversion, default EMA branch, LLM generate + generate_json branches
            ai_bb = await ac.post(
                "/api/v1/backtest/strategies/ai-draft",
                headers=op_hdr,
                json={"prompt": "Bollinger mean reversion", "symbol": "EURUSD", "timeframe": "H1", "mode": "visual"},
            )
            assert ai_bb.status_code == 200 and ai_bb.json()["valid"] is True

            ai_def = await ac.post(
                "/api/v1/backtest/strategies/ai-draft",
                headers=op_hdr,
                json={"prompt": "Trend following pulse", "symbol": "EURUSD", "timeframe": "H1", "mode": "python"},
            )
            assert ai_def.status_code == 200 and ai_def.json()["valid"] is True

            class _FakeLlm:
                model_name = "mock-discovery-1"

                async def generate(self, prompt: str, **kwargs):
                    return "```python\ndef evaluate(bars, indicators):\n    return None\n```"

                async def generate_json(self, prompt: str, **kwargs):
                    return visual_rules

            with patch(
                "monika.application.services.agent_runtime_service.AgentRuntimeFacade.resolve_llm_client",
                return_value=_FakeLlm(),
            ):
                llm_py = await ac.post(
                    "/api/v1/backtest/strategies/ai-draft",
                    headers=op_hdr,
                    json={"prompt": "Build causal momentum", "symbol": "XAUUSD", "timeframe": "H1", "mode": "python"},
                )
                assert llm_py.status_code == 200 and llm_py.json()["model_used"] == "mock-discovery-1"
                llm_vis = await ac.post(
                    "/api/v1/backtest/strategies/ai-draft",
                    headers=op_hdr,
                    json={"prompt": "Build visual momentum", "symbol": "XAUUSD", "timeframe": "H1", "mode": "visual"},
                )
                assert llm_vis.status_code == 200 and llm_vis.json()["model_used"] == "mock-discovery-1"

            from monika.application.services.custom_strategy_service import CustomStrategyService

            assert isinstance(
                await CustomStrategyService.list_strategies(active_only=True, session_getter=session_factory), list
            )
            bad_mode_ok, bad_mode_err, _ = CustomStrategyService.validate_strategy_spec(mode="unknown")
            assert bad_mode_ok is False and bad_mode_err is not None
            no_vis_ok, _, _ = CustomStrategyService.validate_strategy_spec(mode="visual", visual_rules=None)
            assert no_vis_ok is False
            bad_vis_ok, _, _ = CustomStrategyService.validate_strategy_spec(
                mode="visual", visual_rules={"long_rules": [], "short_rules": []}
            )
            assert bad_vis_ok is False

            class _EmptyAndErrorLlm:
                async def generate(self, prompt: str, **kwargs):
                    return ""

                async def generate_json(self, prompt: str, **kwargs):
                    return {"long_rules": [], "short_rules": []}

            with patch(
                "monika.application.services.agent_runtime_service.AgentRuntimeFacade.resolve_llm_client",
                return_value=_EmptyAndErrorLlm(),
            ):
                empty_py = await CustomStrategyService.draft_with_ai(
                    prompt="Trend", symbol="XAUUSD", timeframe="H1", mode="python"
                )
                assert empty_py["model_used"] == "deterministic_template"
                empty_vis = await CustomStrategyService.draft_with_ai(
                    prompt="Trend", symbol="XAUUSD", timeframe="H1", mode="visual"
                )
                assert empty_vis["model_used"] == "deterministic_template"

            with patch(
                "monika.application.services.agent_runtime_service.AgentRuntimeFacade.resolve_llm_client",
                side_effect=RuntimeError("boom"),
            ):
                err_fb = await CustomStrategyService.draft_with_ai(
                    prompt="Trend", symbol="XAUUSD", timeframe="H1", mode="python"
                )
                assert err_fb["model_used"] == "deterministic_template"

            with patch(
                "monika.application.services.agent_runtime_service.AgentRuntimeFacade.resolve_llm_client",
                return_value=None,
            ):
                none_vis = await CustomStrategyService.draft_with_ai(
                    prompt="RSI Oversold", symbol="XAUUSD", timeframe="H1", mode="visual"
                )
                assert none_vis["model_used"] == "deterministic_template"

            from monika.infrastructure.database.repositories.service_benchmark_store_repository import (
                SqlAlchemyServiceBenchmarkStoreRepository,
            )

            repo = SqlAlchemyServiceBenchmarkStoreRepository()
            assert await repo.list_custom_strategies(active_only=False, tx_opener=session_factory)
            # Partial / empty update payload & None nullable fields cover every branch
            assert (
                await repo.update_custom_strategy(
                    strat_id,
                    {
                        "description": None,
                        "visual_rules": None,
                        "python_code": None,
                        "compiled_code": None,
                        "last_validation_error": None,
                        "is_active": False,
                    },
                    tx_opener=session_factory,
                )
            ) is not None
            assert await repo.update_custom_strategy(strat_id, {}, tx_opener=session_factory) is not None
            assert (
                await repo.update_custom_strategy_validation(
                    "nonexistent_strat_id", status="invalid", error="missing", tx_opener=session_factory
                )
            ) is None
            orphan_run_id = await repo.save_custom_backtest_result(
                strategy_id="nonexistent_strat_id",
                start_date=datetime(2026, 11, 1, tzinfo=timezone.utc),
                end_date=datetime(2026, 11, 2, tzinfo=timezone.utc),
                step_hours=1,
                initial_equity=1000.0,
                final_equity=1000.0,
                total_trades=0,
                win_rate=0.0,
                profit_factor=0.0,
                sharpe_ratio=0.0,
                max_drawdown_pct=0.0,
                settings_snapshot={},
                trades=[],
                tx_opener=session_factory,
            )
            assert orphan_run_id > 0

            with patch(
                "monika.application.services.custom_strategy_service.check_sandbox_ast_escapes",
                return_value=(False, "forced ast fail"),
            ):
                comp_fail, comp_err, _ = CustomStrategyService.validate_strategy_spec(
                    mode="visual", visual_rules=visual_rules
                )
                assert comp_fail is False and "forced ast fail" in str(comp_err)

            from monika.application.services.backtest_service import BacktestService

            with pytest.raises(LookupError):
                await BacktestService.execute_backtest(
                    days=7,
                    mode="custom",
                    initial_equity=10000.0,
                    step_hours=1,
                    custom_strategy_id="missing_custom_id",
                )

            deleted = await ac.delete(f"/api/v1/backtest/strategies/{strat_id}", headers=op_hdr)
            assert deleted.status_code == 200

            # 4) Apply Winner requires Admin (Operator -> 403, Admin -> 200 & atomic YAML patch, unknown role -> 400)
            op_apply = await ac.post(
                "/api/v1/benchmark/apply-winner",
                headers=op_hdr,
                json={"task_role": "stage1_fundamental", "model_id": "openai/custom-bench-pro"},
            )
            assert op_apply.status_code == 403

            adm_hdr = {"Authorization": "Bearer admin-key-1"}
            bad_role = await ac.post(
                "/api/v1/benchmark/apply-winner",
                headers=adm_hdr,
                json={"task_role": "totally_unknown_role", "model_id": "openai/custom-bench-pro"},
            )
            assert bad_role.status_code == 400

            adm_apply = await ac.post(
                "/api/v1/benchmark/apply-winner",
                headers=adm_hdr,
                json={"task_role": "stage1_fundamental", "model_id": "openai/custom-bench-pro"},
            )
            assert adm_apply.status_code == 200
            assert adm_apply.json()["config"]["primary"] == "openai/custom-bench-pro"
    finally:
        await engine.dispose()
        common_mod._dependencies.clear()


def test_migration_0007_idempotent_offline_and_catalog_non_dict(tmp_path: Path) -> None:
    """Cover 0007 migration idempotent/offline/dialect branches & non-dict model_catalog guard."""
    import io
    from importlib.util import module_from_spec, spec_from_file_location

    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext
    import sqlalchemy as sa

    from monika.infrastructure.providers.runtime_model_registry import CANDIDATE_MODELS, get_candidate_models

    assert get_candidate_models({"llm": {"model_catalog": ["invalid"]}}) == CANDIDATE_MODELS

    mig_path = (
        Path(__file__).resolve().parents[4]
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0007_custom_strategies.py"
    )
    spec = spec_from_file_location("mig_0007_test", str(mig_path))
    assert spec is not None and spec.loader is not None
    mig = module_from_spec(spec)
    spec.loader.exec_module(mig)

    class _FakePgResult:
        def fetchall(self):
            return [("idx_custom_strategies_mode_sym",), (None,)]

    class _FakePgBind:
        dialect = type("D", (), {"name": "postgresql"})()

        def execute(self, stmt, params):
            return _FakePgResult()

    assert mig._list_indexes_raw(_FakePgBind(), "custom_strategies") == {"idx_custom_strategies_mode_sym"}

    db_file = tmp_path / "mig0007.db"
    engine = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig.downgrade()
                mig.upgrade()
                mig.upgrade()
                conn.execute(sa.text("DROP INDEX idx_custom_strategies_updated"))
                mig.downgrade()
                mig.downgrade()
    finally:
        engine.dispose()

    buf = io.StringIO()
    offline_ctx = MigrationContext.configure(
        dialect_name="sqlite",
        opts={"as_sql": True, "output_buffer": buf},
    )
    with Operations.context(offline_ctx):
        mig.upgrade()
        mig.downgrade()
    sql_out = buf.getvalue()
    assert "CREATE TABLE custom_strategies" in sql_out and "DROP TABLE custom_strategies" in sql_out
