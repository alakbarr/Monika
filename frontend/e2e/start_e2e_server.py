"""Isolated ephemeral FastAPI + SimulatedBrokerAdapter server for Playwright browser E2E."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time

import pandas as pd
import yaml


def _configure_isolated_env() -> tuple[Path, bool]:
    """Pin all Monika paths, DB, settings, and security secrets inside an isolated directory."""
    raw_home = os.environ.get("MONIKA_E2E_HOME", "").strip()
    if raw_home:
        e2e_home = Path(raw_home).resolve()
        e2e_home.mkdir(parents=True, exist_ok=True)
        owns_dir = False
    else:
        e2e_home = Path(tempfile.mkdtemp(prefix="monika_e2e_")).resolve()
        owns_dir = True

    data_dir = e2e_home / "data"
    logs_dir = e2e_home / "logs"
    config_dir = e2e_home / "config"
    runtime_dir = data_dir / "runtime"
    mt5_common_dir = e2e_home / "mt5_common"
    for d in (data_dir, logs_dir, config_dir, runtime_dir, mt5_common_dir):
        d.mkdir(parents=True, exist_ok=True)

    db_path = e2e_home / "e2e_monika.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    settings_path = config_dir / "settings.yaml"

    port = os.environ.get("MONIKA_E2E_PORT", "18765").strip() or "18765"
    os.environ["MONIKA_HOME"] = str(e2e_home)
    os.environ["MONIKA_DATA_DIR"] = str(data_dir)
    os.environ["MONIKA_LOGS_DIR"] = str(logs_dir)
    os.environ["MONIKA_CONFIG_DIR"] = str(config_dir)
    os.environ["MONIKA_RUNTIME_DATA_DIR"] = str(runtime_dir)
    os.environ["SETTINGS_PATH"] = str(settings_path)
    os.environ["DATABASE_URL"] = db_url
    os.environ["MONIKA_DISABLE_CONFIG_LKG_WRITE"] = "1"
    os.environ["MONIKA_ALLOW_LOCALHOST_VIEWER"] = "true"
    os.environ["MONIKA_AUDIT_SECRET"] = "e2e_hmac_audit_secret_for_browser_tests"
    os.environ["MONIKA_ORDER_SIGNING_SECRET"] = "e2e_order_signing_secret_for_browser_tests"
    os.environ["MT5_COMMON_FILES_PATH"] = str(mt5_common_dir)
    os.environ["DASHBOARD_ALLOWED_ORIGINS"] = f"http://127.0.0.1:{port},http://localhost:{port}"
    # Keep secret keys present (empty) so python-dotenv load_dotenv(override=False) cannot import host .env keys
    os.environ["DASHBOARD_API_KEY"] = ""
    os.environ["DASHBOARD_API_KEYS"] = ""
    os.environ["TELEGRAM_BOT_TOKEN"] = ""
    os.environ["TELEGRAM_ADMIN_CHAT_ID"] = ""
    os.environ["TELEGRAM_CHAT_ID"] = ""
    os.environ["GEMINI_API_KEY"] = ""
    os.environ["OPENAI_API_KEY"] = ""
    os.environ["ANTHROPIC_API_KEY"] = ""
    os.chdir(str(e2e_home))

    (mt5_common_dir / "ea_heartbeat.txt").write_text(f"{int(time.time())}|10000.00", encoding="utf-8")

    settings_dict = {
        "database": {"url": db_url},
        "paper_trading": {"enabled": True, "initial_balance": 10000.0},
        "telegram": {"enabled": False},
        "timesfm": {"enabled": False, "autospawn": False, "mode": "statistical"},
        "execution": {
            "max_price_staleness_seconds": 180,
            "max_spread_multiplier": {"EURUSD": 10.0, "GBPUSD": 10.0, "USDJPY": 10.0},
        },
        "trading": {
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "dry_run": True,
            "auto_execute": False,
            "decision_mode": "hybrid",
            "allow_hedging": False,
            "default_leverage": 100.0,
            "auto_execute_min_confidence": 0.60,
            "auto_execute_min_confluence": 10,
            "mt5": {"timeframes": ["M15", "H1", "H4", "D1"]},
            "risk": {
                "risk_percent_per_trade": 1.0,
                "max_daily_drawdown_percent": 4.0,
                "max_weekly_drawdown_percent": 15.0,
                "max_portfolio_heat_pct": 8.0,
                "max_concurrent_positions": 5,
                "max_daily_trades": 10,
                "max_lot_per_symbol": 5.0,
                "correlation_limit": 3,
                "news_window_minutes": 15,
                "min_rr_ratio": 1.5,
                "min_verifiable_confluence": 6,
                "max_score_discrepancy_allowed": 4,
                "confluence_verifier_enabled": False,
                "vix_thresholds": {"normal": 20, "caution": 25, "defensive": 30, "pause": 40},
            },
        },
    }
    settings_path.write_text(yaml.safe_dump(settings_dict, sort_keys=False), encoding="utf-8")
    return e2e_home, owns_dir


_E2E_HOME, _OWNS_E2E_DIR = _configure_isolated_env()

# Ensure repo src/ is importable even when launched from frontend/ directory
_REPO_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_REPO_SRC) not in sys.path:
    sys.path.insert(0, str(_REPO_SRC))

from monika.interfaces.cli.platform_compat import ensure_utf8_streams  # noqa: E402

ensure_utf8_streams()

import uvicorn  # noqa: E402
from monika.application.analysis.strategies.evidence_store import EvidenceStore  # noqa: E402
from monika.application.bootstrap import (  # noqa: E402
    ensure_infra_ports_registered,
    ensure_risk_ports_registered,
)
from monika.application.execution.execution_service import ExecutionService  # noqa: E402
from monika.application.scheduler.flash_crash_detector import FlashCrashDetector  # noqa: E402
from monika.application.scheduler.position_guardian import PositionGuardian  # noqa: E402
from monika.core.config.settings import load_settings  # noqa: E402
from monika.core.container import ServiceContainer, get_container  # noqa: E402
from monika.core.primitives import clock  # noqa: E402
from monika.core.security.estop import disarm_estop  # noqa: E402
from monika.core.security.http_auth import LocalAdminTokenManager  # noqa: E402
from monika.domain.indicators.technical import TechnicalIndicatorCalculator  # noqa: E402
from monika.domain.ports import (  # noqa: E402
    RiskCollaborators,
    register_audit_ledger,
    register_data_freshness_validator,
    register_evidence_store_factory,
    register_notifier,
    register_risk_data_provider_factory,
)
from monika.domain.risk.position_sizing import PositionSizer  # noqa: E402
from monika.domain.risk.risk_gate import RiskGate  # noqa: E402
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter  # noqa: E402
from monika.infrastructure.database import db as db_mod  # noqa: E402
from monika.infrastructure.database.models import (  # noqa: E402
    AssetAnalysis,
    DXYData,
    EconomicCalendar,
    FundamentalBrief,
    NewsItem,
    PriceOHLCV,
    RiskState,
    TechnicalIndicator,
    TreasuryYield,
    VIXData,
)
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository  # noqa: E402
from monika.infrastructure.ml import timesfm_engine  # noqa: E402
from monika.infrastructure.ml.timesfm import sidecar as timesfm_sidecar  # noqa: E402
from monika.infrastructure.storage.crypto_audit_ledger import CryptographicAuditLedger  # noqa: E402
from monika.interfaces.dashboard.api import app, set_dashboard_dependencies  # noqa: E402
from monika.interfaces.dashboard.middleware import mount_frontend_spa, resolve_frontend_dist  # noqa: E402

logger = logging.getLogger("Monika.E2EServer")

# Prevent background TimesFM sidecar daemon spawning from read-only dashboard requests
timesfm_engine.ensure_timesfm_sidecar_running = lambda *_args, **_kwargs: False
timesfm_sidecar.ensure_timesfm_sidecar_running = lambda *_args, **_kwargs: False


class _HermeticNotifier:
    """In-memory sink blocking external Telegram/webhook notifications during E2E."""

    async def send_info(self, text: str) -> None:
        return None

    async def send_warning(self, text: str) -> None:
        return None

    async def send_critical(self, text: str) -> None:
        return None


def _build_ohlcv_df(
    *,
    now: datetime,
    base_px: float,
    step: float,
    spread_wick: float,
    decimals: int,
    mins: int,
    count: int,
) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for idx in range(count):
        bar_ts = now - timedelta(minutes=mins * (count - idx))
        delta = step * (idx % 5 - 2)
        o_px = round(base_px + idx * step, decimals)
        c_px = round(o_px + delta, decimals)
        h_px = round(max(o_px, c_px) + spread_wick, decimals)
        l_px = round(min(o_px, c_px) - spread_wick, decimals)
        rows.append(
            {
                "timestamp": bar_ts,
                "open": float(o_px),
                "high": float(h_px),
                "low": float(l_px),
                "close": float(c_px),
                "volume": float(1800.0 + idx * 15.0),
            }
        )
    return pd.DataFrame(rows).set_index("timestamp")


async def _seed_initial_db_state() -> None:
    """Populate fresh WAL SQLite DB with realistic baseline market, indicator, risk, and brief telemetry."""
    now = clock.now()
    calc = TechnicalIndicatorCalculator()
    async with db_mod.get_write_session() as session:
        session.add(VIXData(date=now - timedelta(minutes=15), close=16.5))
        session.add(TreasuryYield(tenor="10Y_REAL", yield_percent=1.15, date=now - timedelta(days=1)))
        session.add(TreasuryYield(tenor="10Y", yield_percent=3.85, date=now - timedelta(days=1)))
        for d_idx in range(5):
            session.add(DXYData(date=now - timedelta(days=4 - d_idx), close=103.5 - d_idx * 0.25))

        session.add(
            NewsItem(
                source="reuters",
                title="EURUSD London/NY session liquidity update",
                summary="Orderly FX market liquidity within seasonal spread ranges.",
                url="https://example.local/news/e2e-eurusd",
                published_at=now - timedelta(minutes=20),
                fetched_at=now - timedelta(minutes=20),
                currency_tags="USD,EUR,GBP,JPY,XAU",
                impact="LOW",
                sentiment="neutral",
            )
        )
        session.add(
            EconomicCalendar(
                event_name="E2E Routine Macro Liquidity Window",
                country="US",
                currency="USD",
                impact="low",
                event_time=now + timedelta(hours=6),
                fetched_at=now - timedelta(minutes=10),
            )
        )
        session.add(
            RiskState(
                date=now,
                starting_equity=10000.0,
                daily_pnl=0.0,
                current_drawdown=0.0,
                trading_paused=False,
            )
        )
        brief = FundamentalBrief(
            generated_at=now - timedelta(minutes=10),
            valid_until=now + timedelta(hours=4),
            content_markdown="### Global Macro Desk\n\nBalanced FX liquidity favoring EURUSD trend continuation.",
            structured_json='{"macro_regime": "trending", "currency_bias": {"EUR": "bullish", "USD": "bearish"}}',
            confidence=0.84,
            risk_sentiment="risk_on",
        )
        session.add(brief)
        await session.flush()

        session.add(
            AssetAnalysis(
                symbol="EURUSD",
                generated_at=now - timedelta(minutes=5),
                brief_id=brief.id,
                decision="buy",
                confidence=0.84,
                stop_loss=1.08000,
                take_profit=1.09500,
                priced_in_score=2,
                confluence_score=14,
                confluence_factors_json=json.dumps(["smc_fvg", "d1_bos", "macro_aligned"]),
                market_regime_at_analysis="trending",
                risk_multiplier=1.0,
                decision_source="concordant",
                source_strategy_id="smc_fvg",
                price_at_analysis=1.08500,
                rationale="E2E baseline bullish confluence supporting EURUSD longs.",
            )
        )

        symbol_baselines = [
            ("EURUSD", 1.08420, 0.00002, 0.00035, 5),
            ("GBPUSD", 1.26920, 0.00002, 0.00040, 5),
            ("USDJPY", 154.920, 0.0020, 0.035, 3),
            ("XAUUSD", 2348.50, 0.05, 0.45, 2),
        ]
        tf_minutes = [("M15", 15, 60), ("H1", 60, 60), ("H4", 240, 60), ("D1", 1440, 30)]
        for sym, base_px, step, spread_wick, decimals in symbol_baselines:
            for tf, mins, count in tf_minutes:
                df = _build_ohlcv_df(
                    now=now,
                    base_px=base_px,
                    step=step,
                    spread_wick=spread_wick,
                    decimals=decimals,
                    mins=mins,
                    count=count,
                )
                for ts, row in df.iterrows():
                    ts_dt = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
                    session.add(
                        PriceOHLCV(
                            symbol=sym,
                            timeframe=tf,
                            timestamp=ts_dt,
                            canonical_timestamp=ts_dt,
                            open=float(row["open"]),
                            high=float(row["high"]),
                            low=float(row["low"]),
                            close=float(row["close"]),
                            volume=float(row["volume"]),
                        )
                    )
                if sym == "EURUSD" and tf in ("H1", "H4", "D1"):
                    computed = calc._compute_all(df, is_final=True)
                    for ts_dt, ind_list in computed.items():
                        for item in ind_list:
                            session.add(
                                TechnicalIndicator(
                                    symbol=sym,
                                    timeframe=tf,
                                    timestamp=ts_dt,
                                    indicator_name=item["name"],
                                    value_json=item["value_json"],
                                )
                            )
        await session.commit()


async def _bootstrap_and_serve() -> None:
    """Initialize DB, wire real RiskGate + SimulatedBrokerAdapter, and run Uvicorn."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    port = int(os.environ.get("MONIKA_E2E_PORT", "18765"))
    settings = load_settings(os.environ["SETTINGS_PATH"])

    real_now = datetime.now(UTC)
    days_until_wed = (2 - real_now.weekday()) % 7 or 7
    e2e_weekday_now = (real_now + timedelta(days=days_until_wed)).replace(hour=14, minute=0, second=0, microsecond=0)
    clock.set_simulated_now(e2e_weekday_now)
    await db_mod.close_db()
    await db_mod.init_db()
    await _seed_initial_db_state()

    disarm_estop()
    ServiceContainer.reset()
    container = get_container()
    ensure_infra_ports_registered()
    container.register_instance("settings", settings)
    ensure_risk_ports_registered(settings)

    audit_ledger = CryptographicAuditLedger(
        ledger_path=_E2E_HOME / "data" / "audit_ledger.jsonl",
        secret=os.environ["MONIKA_AUDIT_SECRET"].encode("utf-8"),
    )
    register_audit_ledger(lambda: audit_ledger)

    evidence_store = EvidenceStore(file_path=_E2E_HOME / "data" / "evidence_store.json")
    evidence_store.record_evidence(
        strategy_id="smc_fvg",
        symbol="EURUSD",
        timeframe="H1",
        data_window_end=clock.now().date().isoformat(),
        gross_return=1.4,
        total_trades=120,
        avg_position_size=1.0,
        max_concurrent_positions=3,
        regime_metrics={
            "ALL": {
                "sharpe": 2.4,
                "win_rate": 0.61,
                "profit_factor": 1.8,
                "trades": 120,
                "max_drawdown_pct": 8.5,
                "t_statistic": 3.2,
                "is_reliable": True,
            }
        },
    )
    register_evidence_store_factory(lambda: evidence_store)

    from monika.application.validation.data_validator import validate_data_freshness

    register_data_freshness_validator(validate_data_freshness)
    notifier = _HermeticNotifier()
    register_notifier(lambda: notifier)

    broker = SimulatedBrokerAdapter(
        initial_balance=10000.0,
        leverage=100.0,
        atr_slippage_pips=0.5,
        settings=settings,
    )
    now = clock.now()
    broker.set_tick("EURUSD", bid=1.08494, ask=1.08506, timestamp=now)
    broker.set_tick("GBPUSD", bid=1.26992, ask=1.27008, timestamp=now)
    broker.set_tick("USDJPY", bid=154.993, ask=155.007, timestamp=now)
    broker.set_tick("XAUUSD", bid=2349.85, ask=2350.15, timestamp=now)

    risk_repo = SqlAlchemyRiskRepository(settings=settings)
    register_risk_data_provider_factory(lambda session=None, settings=None: risk_repo)

    fc_det = FlashCrashDetector(settings=settings, mt5_client=broker)
    sizer = PositionSizer(settings=settings, mt5_client=broker)
    gate = RiskGate(
        settings=settings,
        mt5_client=broker,
        flash_crash_detector=fc_det,
        data_provider=risk_repo,
        position_sizer=sizer,
        collaborators=RiskCollaborators(data_provider=risk_repo, broker_client=broker, audit_ledger=audit_ledger),
    )
    exec_svc = ExecutionService(
        settings=settings,
        mt5_client=broker,
        broker_adapter=broker,
        risk_gate=gate,
        position_sizer=sizer,
        dry_run=True,
    )
    guardian = PositionGuardian(settings=settings, execution_service=exec_svc)

    container.register_instance("settings", settings)
    container.register_instance("mt5_client", broker)
    container.register_instance("broker_adapter", broker)
    container.register_instance("position_sizer", sizer)
    container.register_instance("risk_gate", gate)
    container.register_instance("execution_service", exec_svc)
    container.register_instance("position_guardian", guardian)
    app.state.container = container

    set_dashboard_dependencies(
        container=container,
        execution_service=exec_svc,
        mt5_client=broker,
        risk_gate=gate,
        position_guardian=guardian,
        settings=settings,
    )

    # Ensure host-only local admin token exists inside isolated MONIKA_DATA_DIR
    LocalAdminTokenManager.reset_for_tests()
    LocalAdminTokenManager.get_or_create_token()

    dist_dir = resolve_frontend_dist(Path(__file__))
    if not (dist_dir / "index.html").exists():
        raise FileNotFoundError(f"Built frontend dist not found at {dist_dir}. Run npm run build first.")
    existing_paths = {getattr(r, "path", None) for r in app.routes}
    if "/" not in existing_paths:
        mount_frontend_spa(app, dist_dir)

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    app.state.server = server

    def _request_shutdown(_signum: int, _frame: object) -> None:
        server.should_exit = True

    signal.signal(signal.SIGINT, _request_shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _request_shutdown)

    logger.info("E2E Dashboard server listening on http://127.0.0.1:%d (home=%s)", port, _E2E_HOME)
    try:
        await server.serve()
    finally:
        await exec_svc.aclose()
        disarm_estop()
        await db_mod.close_db()
        if _OWNS_E2E_DIR and _E2E_HOME.exists():
            shutil.rmtree(_E2E_HOME, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(_bootstrap_and_serve())
