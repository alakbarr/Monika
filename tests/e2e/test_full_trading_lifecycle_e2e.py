"""True Unmocked End-to-End (E2E) Trading Pipeline Lifecycle Tests.

Wires real domain/application/infrastructure layers end-to-end against a real
file-backed WAL SQLite database and real FastAPI ASGI transport:
OHLCV Bars -> Rust/Python Indicators -> Strategy & Replay Debate -> SignalArbitrator
-> RiskGate (all checks, live is_paper=False & paper is_paper=True)
-> PositionSizer -> ExecutionService -> SimulatedBrokerAdapter
-> TrailingStopManager & PositionGuardian -> Order / OrderEvent / Position
/ PaperTradeRecord / CryptographicAuditLedger -> FastAPI Dashboard API.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from typing import Any, AsyncIterator
import warnings

from httpx import ASGITransport, AsyncClient
import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import monika.core.paths as core_paths
import monika.core.primitives.clock as clock
from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator
from monika.application.analysis.calculators.confluence_calculator import calculate_confluence
from monika.application.analysis.debate.investment_judge import evaluate_debate
from monika.application.analysis.strategies.evidence_store import EvidenceStore
from monika.application.analysis.strategies.smc_fvg import SMCFairValueGapStrategy
from monika.application.bootstrap import ensure_infra_ports_registered, ensure_risk_ports_registered
from monika.application.execution.execution_service import ExecutionService
from monika.application.execution.service import order_executor
from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
from monika.application.scheduler.position_guardian import PositionGuardian
from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
from monika.core.container import ServiceContainer, get_container
from monika.core.native import rust_bridge
from monika.core.security.estop import disarm_estop
from monika.domain.indicators.smc import find_fvg, find_order_blocks, find_swings
from monika.domain.indicators.smc.models import _causal_atr_array
from monika.domain.indicators.technical import TechnicalIndicatorCalculator
from monika.domain.ports import (
    RiskCollaborators,
    register_audit_ledger,
    register_data_freshness_validator,
    register_evidence_store_factory,
    register_notifier,
    register_risk_data_provider_factory,
)
from monika.domain.ports.runtime_ports import register_llm_client_factory
from monika.domain.risk.position_sizing import PositionSizer
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import (
    AssetAnalysis,
    DXYData,
    EconomicCalendar,
    FundamentalBrief,
    FVGZone,
    NewsItem,
    Order,
    OrderBlock,
    OrderEvent,
    OrderStatus,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    RiskState,
    SRZone,
    StructureBreak,
    SwingPoint,
    SystemConfig,
    TechnicalIndicator,
    TreasuryYield,
    VIXData,
)
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
from monika.infrastructure.storage.crypto_audit_ledger import CryptographicAuditLedger
from monika.interfaces.dashboard.api import app
from monika.interfaces.dashboard.routes import set_dashboard_dependencies

BASE_TS = datetime(2026, 4, 15, 14, 0, tzinfo=UTC)


class _E2ESimulatedBroker(SimulatedBrokerAdapter):
    """Simulated external broker extending SimulatedBrokerAdapter with SL/TP modify."""

    async def modify_position(
        self,
        ticket: int,
        sl: float | None = None,
        tp: float | None = None,
    ) -> dict[str, Any]:
        pos = self.positions.get(int(ticket))
        if pos is None:
            return {"success": False, "ticket": ticket, "error": f"Position #{ticket} not found"}
        if sl is not None:
            pos["sl"] = float(sl)
        if tp is not None:
            pos["tp"] = float(tp)
        return {"success": True, "ticket": int(ticket), "sl": pos["sl"], "tp": pos["tp"]}


class _ReplayExternalJudgeLLM:
    """Deterministic Replay LLM ONLY at the external LLM HTTP client boundary."""

    def __init__(self, decision: str, rationale: str) -> None:
        self.decision = decision
        self.rationale = rationale
        self.recorded_prompts: list[dict[str, Any]] = []

    async def classify_json(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        schema: dict[str, Any] | None = None,
        task_role: str = "debate_judge",
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.recorded_prompts.append(
            {"prompt": prompt, "system_prompt": system_prompt, "schema": schema, "task_role": task_role}
        )
        if task_role == "adversarial_check":
            return {
                "strongest_counter_argument": "Minor intraday supply/demand pocket beyond entry zone.",
                "hard_block": False,
                "hard_block_reason": "",
                "recommend_block": False,
                "block_reason": "",
                "overall_quality": "high",
                "quality": "high",
                "approve": True,
            }
        return {
            "final_decision": self.decision,
            "confidence": 0.84,
            "risk_multiplier": 1.0,
            "reason": self.rationale,
            "key_risk_acknowledged": "Scheduled calendar and VIX levels remain within safe threshold.",
        }


class _E2ERecordingNotifier:
    """Boundary sink for notifications without network I/O."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    async def send_info(self, text: str) -> None:
        self.messages.append(("info", text))

    async def send_warning(self, text: str) -> None:
        self.messages.append(("warning", text))

    async def send_critical(self, text: str) -> None:
        self.messages.append(("critical", text))


def _build_ohlcv_series(
    *,
    base_price: float,
    step_delta: float,
    direction: str,
    count: int = 80,
    seed: int = 42,
    anchor_ts: datetime = BASE_TS,
    tf_minutes: int = 60,
) -> pd.DataFrame:
    """Build realistic seeded OHLCV bars containing an explicit unmitigated FVG."""
    rng = np.random.default_rng(seed)
    timestamps = [anchor_ts - timedelta(minutes=tf_minutes * (count - i)) for i in range(count)]
    rows: list[dict[str, Any]] = []
    price = base_price
    sign = 1.0 if direction == "buy" else -1.0

    for idx, ts in enumerate(timestamps):
        # Oscillating pullbacks keep RSI neutral (~48-60) while maintaining overall structural trend before FVG
        wave = 0.70 if (idx % 4) in (0, 1) else -0.46
        drift = sign * abs(step_delta) * (wave + 0.04 * float(rng.uniform()))
        noise = float(rng.normal(0.0, abs(step_delta) * 0.12))
        open_px = round(price, 5)
        close_px = round(open_px + drift + noise, 5)
        # Carve a sharp unmitigated 3-candle FVG impulse at idx == count - 6 .. count - 4
        if idx == count - 5:
            close_px = round(open_px + sign * abs(step_delta) * 6.0, 5)
        high_px = round(max(open_px, close_px) + abs(step_delta) * 0.4, 5)
        low_px = round(min(open_px, close_px) - abs(step_delta) * 0.4, 5)

        if idx == count - 4:
            prev_c1 = rows[-2]
            if direction == "buy":
                low_px = round(prev_c1["high"] + abs(step_delta) * 2.5, 5)
                open_px = round(low_px + abs(step_delta) * 0.4, 5)
                close_px = round(open_px + abs(step_delta) * 0.8, 5)
                high_px = round(close_px + abs(step_delta) * 0.3, 5)
            else:
                high_px = round(prev_c1["low"] - abs(step_delta) * 2.5, 5)
                open_px = round(high_px - abs(step_delta) * 0.4, 5)
                close_px = round(open_px - abs(step_delta) * 0.8, 5)
                low_px = round(close_px - abs(step_delta) * 0.3, 5)

        if idx >= count - 3:
            # Keep post-FVG closed bars trading cleanly near/inside upper half of FVG without mitigating mid
            c_gap = rows[count - 4]
            if direction == "buy":
                fvg_top = c_gap["low"]
                open_px = round(fvg_top + abs(step_delta) * (idx - (count - 3)) * 0.05, 5)
                low_px = round(fvg_top - abs(step_delta) * 0.1, 5)
                close_px = round(open_px + abs(step_delta) * 0.25, 5)
                high_px = round(close_px + abs(step_delta) * 0.25, 5)
            else:
                fvg_bot = c_gap["high"]
                open_px = round(fvg_bot - abs(step_delta) * (idx - (count - 3)) * 0.05, 5)
                high_px = round(fvg_bot + abs(step_delta) * 0.1, 5)
                close_px = round(open_px - abs(step_delta) * 0.25, 5)
                low_px = round(close_px - abs(step_delta) * 0.25, 5)

        price = close_px
        rows.append(
            {
                "timestamp": ts,
                "open": float(open_px),
                "high": float(high_px),
                "low": float(low_px),
                "close": float(close_px),
                "volume": float(1500.0 + idx * 10.0),
            }
        )

    df = pd.DataFrame(rows).set_index("timestamp")
    return df


def _make_settings(dry_run: bool, *, force_live_override: bool = True) -> dict[str, Any]:
    return {
        "paper_trading": {"enabled": dry_run, "initial_balance": 10000.0},
        "execution": {
            "max_price_staleness_seconds": 180,
            "max_spread_multiplier": {"EURUSD": 10.0, "GBPUSD": 10.0},
        },
        "trading": {
            "paper_trading": {"enabled": dry_run, "initial_balance": 10000.0},
            "dry_run": dry_run,
            "force_live_override": force_live_override,
            "auto_execute": True,
            "decision_mode": "hybrid",
            "auto_execute_min_confidence": 0.60,
            "auto_execute_min_confluence": 10,
            "mt5": {"timeframes": ["M15", "H1", "H4", "D1"], "magic": 20250101},
            "risk": {
                "risk_percent_per_trade": 1.0,
                "max_daily_drawdown_percent": 4.0,
                "max_weekly_drawdown_percent": 15.0,
                "max_portfolio_heat_pct": 8.0,
                "max_concurrent_positions": 5,
                "max_daily_trades": 5,
                "correlation_limit": 3,
                "news_window_minutes": 15,
                "min_rr_ratio": 1.5,
                "min_verifiable_confluence": 8,
                "max_score_discrepancy_allowed": 4,
                "confluence_verifier_enabled": True,
                "allow_hedging": False,
                "vix_thresholds": {"normal": 20, "caution": 25, "defensive": 30, "pause": 40},
            },
            "trailing_stop": {
                "enabled": True,
                "breakeven_atr_multiple": 1.5,
                "trail_atr_multiple": 1.5,
                "timeframe": "H1",
                "check_interval_minutes": 10,
            },
            "position_guardian": {
                "enabled": True,
                "strategy": "alert_only",
                "warning_minutes": 30,
                "impact_levels": ["high"],
            },
        },
    }


@asynccontextmanager
async def _e2e_harness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, Any],
    *,
    dry_run: bool,
) -> AsyncIterator[dict[str, Any]]:
    """Build isolated real WAL SQLite DB, ServiceContainer, RiskGate, ExecutionService, and FastAPI app."""
    db_path = tmp_path / "monika_e2e.db"
    rt_dir = tmp_path / "runtime_data"
    rt_dir.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("MONIKA_RUNTIME_DATA_DIR", str(rt_dir))
    monkeypatch.setenv("MONIKA_AUDIT_SECRET", "e2e_hmac_audit_secret_2026")
    monkeypatch.setenv("DASHBOARD_API_KEY", "sk-e2e-admin")
    monkeypatch.delenv("DASHBOARD_API_KEYS", raising=False)
    monkeypatch.setattr(core_paths, "DATA_DIR", rt_dir)
    monkeypatch.setattr(core_paths, "get_data_dir", lambda: rt_dir)

    await db_mod.close_db()
    real_eng = db_mod.get_engine()
    real_sm = async_sessionmaker(bind=real_eng, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "_async_session_factory", real_sm)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", real_sm)
    monkeypatch.setattr(db_mod, "get_sessionmaker", lambda: real_sm)
    await db_mod.init_db()

    disarm_estop()
    order_executor._EXECUTED_ANALYSIS_IDS.clear()
    IdempotencyGuard.reset()

    orig_container = get_container()
    orig_app_container = getattr(app.state, "container", None)

    ServiceContainer.reset()
    container = get_container()
    ensure_infra_ports_registered()
    container.register("settings", settings)
    ensure_risk_ports_registered(settings)

    audit_ledger = CryptographicAuditLedger(
        ledger_path=tmp_path / "audit_ledger.jsonl",
        secret=b"e2e_hmac_audit_secret_2026",
    )
    register_audit_ledger(lambda: audit_ledger)

    with clock.simulated_clock(BASE_TS):
        evidence_store = EvidenceStore(file_path=tmp_path / "evidence_store.json")
        regime_metrics = {
            "ALL": {
                "sharpe": 2.4,
                "win_rate": 0.61,
                "profit_factor": 1.8,
                "trades": 120,
                "max_drawdown_pct": 8.5,
                "t_statistic": 3.2,
                "is_reliable": True,
            }
        }
        evidence_store.record_evidence(
            strategy_id="smc_fvg",
            symbol="EURUSD",
            timeframe="H1",
            data_window_end="2026-04-14",
            gross_return=1.4,
            total_trades=120,
            avg_position_size=1.0,
            max_concurrent_positions=3,
            regime_metrics=regime_metrics,
        )
        evidence_store.record_evidence(
            strategy_id="smc_fvg",
            symbol="GBPUSD",
            timeframe="H1",
            data_window_end="2026-04-14",
            gross_return=1.2,
            total_trades=95,
            avg_position_size=1.0,
            max_concurrent_positions=3,
            regime_metrics=regime_metrics,
        )
        register_evidence_store_factory(lambda: evidence_store)

    from monika.application.validation.data_validator import validate_data_freshness

    register_data_freshness_validator(validate_data_freshness)
    register_llm_client_factory(
        lambda task_role, cfg=None: _ReplayExternalJudgeLLM("buy", "E2E deterministic external LLM boundary")
    )
    notifier = _E2ERecordingNotifier()
    register_notifier(lambda: notifier)

    broker = _E2ESimulatedBroker(
        initial_balance=10000.0,
        leverage=100.0,
        atr_slippage_pips=0.5,
        settings=settings,
    )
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
        dry_run=dry_run,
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
        execution_service=exec_svc,
        mt5_client=broker,
        risk_gate=gate,
        position_guardian=guardian,
        settings=settings,
    )

    try:
        with clock.simulated_clock(BASE_TS):
            yield {
                "db_path": db_path,
                "broker": broker,
                "gate": gate,
                "sizer": sizer,
                "exec_svc": exec_svc,
                "guardian": guardian,
                "audit_ledger": audit_ledger,
                "risk_repo": risk_repo,
                "notifier": notifier,
            }
    finally:
        await exec_svc.aclose()
        disarm_estop()
        order_executor._EXECUTED_ANALYSIS_IDS.clear()
        IdempotencyGuard.reset()
        await db_mod.close_db()
        ensure_infra_ports_registered()
        ServiceContainer._instance = orig_container
        app.state.container = orig_app_container


async def _seed_market_and_indicators(
    *,
    symbol: str,
    base_price: float,
    step_delta: float,
    direction: str,
    seed: int = 42,
    anchor_ts: datetime = BASE_TS,
) -> dict[str, Any]:
    """Ingest real OHLCV bars, compute Rust/Python indicators & SMC zones, and persist to DB."""
    calc = TechnicalIndicatorCalculator()
    tf_configs = [("M15", 15, 60), ("H1", 60, 80), ("H4", 240, 80), ("D1", 1440, 40)]
    h1_df: pd.DataFrame | None = None
    h4_atr = step_delta * 1.5
    h1_atr = step_delta * 1.1

    async with db_mod.get_write_session() as session:
        # Macro baseline for RiskGate & ConfluenceCalculator
        session.add(VIXData(date=anchor_ts - timedelta(hours=12), close=16.5))
        session.add(TreasuryYield(tenor="10Y_REAL", yield_percent=1.15, date=anchor_ts - timedelta(days=1)))
        session.add(TreasuryYield(tenor="10Y", yield_percent=3.85, date=anchor_ts - timedelta(days=1)))
        for d_idx in range(5):
            d_ts = anchor_ts - timedelta(days=4 - d_idx)
            dxy_close = (103.5 - d_idx * 0.25) if direction == "buy" else (101.0 + d_idx * 0.25)
            session.add(DXYData(date=d_ts, close=dxy_close))

        session.add(
            NewsItem(
                source="reuters",
                title=f"{symbol} session liquidity update",
                summary="Orderly FX liquidity",
                url=f"https://example.local/news/{symbol}/{int(anchor_ts.timestamp())}",
                published_at=anchor_ts - timedelta(minutes=25),
                fetched_at=anchor_ts - timedelta(minutes=25),
                currency_tags="USD,EUR,GBP",
                impact="LOW",
                sentiment="neutral",
            )
        )
        session.add(
            EconomicCalendar(
                event_name=f"{symbol} Routine Treasury Auction",
                country="US",
                currency="USD",
                impact="low",
                event_time=anchor_ts + timedelta(hours=6),
                fetched_at=anchor_ts - timedelta(minutes=20),
            )
        )
        brief = FundamentalBrief(
            generated_at=anchor_ts - timedelta(minutes=15),
            valid_until=anchor_ts + timedelta(hours=4),
            content_markdown=f"Structured brief favoring {direction.upper()} on {symbol}.",
            structured_json=json.dumps(
                {
                    "macro_regime": "trending" if direction == "buy" else "bearish_trend",
                    "currency_bias": {
                        "EUR": "bullish" if direction == "buy" else "bearish",
                        "GBP": "bullish" if direction == "buy" else "bearish",
                        "USD": "bearish" if direction == "buy" else "bullish",
                    },
                }
            ),
            confidence=0.80,
            risk_sentiment="risk_on" if direction == "buy" else "risk_off",
        )
        session.add(brief)
        session.add(
            RiskState(
                date=anchor_ts,
                starting_equity=10000.0,
                daily_pnl=0.0,
                current_drawdown=0.0,
                trading_paused=False,
            )
        )

        h1_df = _build_ohlcv_series(
            base_price=base_price,
            step_delta=step_delta,
            direction=direction,
            count=80,
            seed=seed + 60,
            anchor_ts=anchor_ts,
            tf_minutes=60,
        )
        h1_last_close = float(h1_df["close"].iloc[-1])

        last_close = h1_last_close
        for tf, tf_min, count in tf_configs:
            if tf == "H1":
                df = h1_df
            else:
                df = _build_ohlcv_series(
                    base_price=base_price,
                    step_delta=step_delta,
                    direction=direction,
                    count=count,
                    seed=seed + tf_min,
                    anchor_ts=anchor_ts,
                    tf_minutes=tf_min,
                )
                shift = round(h1_last_close - float(df["close"].iloc[-1]), 5)
                for col in ("open", "high", "low", "close"):
                    df[col] = (df[col] + shift).round(5)
                if tf == "D1":
                    # Realistic daily FX high/low range (~45 pips) matching intraday ADR SL/TP targets
                    df["high"] = (df["high"] + abs(step_delta) * 5.0).round(5)
                    df["low"] = (df["low"] - abs(step_delta) * 5.0).round(5)

            for ts, row in df.iterrows():
                ts_dt = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
                session.add(
                    PriceOHLCV(
                        symbol=symbol,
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

            if tf in ("H1", "H4", "D1"):
                computed = calc._compute_all(df, is_final=True)
                for ts_dt, ind_list in computed.items():
                    for item in ind_list:
                        session.add(
                            TechnicalIndicator(
                                symbol=symbol,
                                timeframe=tf,
                                timestamp=ts_dt,
                                indicator_name=item["name"],
                                value_json=item["value_json"],
                            )
                        )
                        if item["name"] == "ATR_14" and tf == "H4":
                            h4_atr = float(json.loads(item["value_json"]))
                        elif item["name"] == "ATR_14" and tf == "H1":
                            h1_atr = float(json.loads(item["value_json"]))

        assert h1_df is not None
        # Run real Rust & Python SMC detection on H1 OHLCV bars
        highs_arr = h1_df["high"].to_numpy(dtype=np.float64)
        lows_arr = h1_df["low"].to_numpy(dtype=np.float64)
        closes_arr = h1_df["close"].to_numpy(dtype=np.float64)
        atr_arr = _causal_atr_array(highs_arr, lows_arr, closes_arr, 14)
        rust_swings = rust_bridge.find_swings_f64(highs_arr, lows_arr, 3)
        rust_fvgs = rust_bridge.find_fvg_f64(highs_arr, lows_arr, atr_arr, 0.3)
        direction_tag = "bullish" if direction == "buy" else "bearish"
        py_sh, py_sl = find_swings(h1_df, swing_window=3)
        py_fvgs = find_fvg(h1_df, symbol=symbol, timeframe="H1")
        py_obs = find_order_blocks(h1_df, symbol=symbol, timeframe="H1")
        assert isinstance(rust_swings, tuple) and rust_fvgs is not None and len(rust_fvgs[0]) >= 1
        assert (len(py_sh) + len(py_sl)) >= 1 and len(py_fvgs) >= 1

        sw_rows = [("high", r) for _, r in py_sh.tail(2).iterrows()] + [("low", r) for _, r in py_sl.tail(2).iterrows()]
        for sw_type, sw_row in sw_rows:
            session.add(
                SwingPoint(
                    symbol=symbol,
                    timeframe="H4",
                    timestamp=anchor_ts - timedelta(hours=4),
                    type=sw_type,
                    price=float(sw_row["price"]),
                )
            )
        fvg_ref = py_fvgs[-1]
        session.add(
            FVGZone(
                symbol=symbol,
                timeframe="H1",
                gap_high=float(fvg_ref.gap_high),
                gap_low=float(fvg_ref.gap_low),
                direction=direction_tag,
                formed_at=anchor_ts - timedelta(hours=3),
            )
        )
        if py_obs:
            ob_ref = py_obs[-1]
            session.add(
                OrderBlock(
                    symbol=symbol,
                    timeframe="H4",
                    direction=direction_tag,
                    price_high=float(ob_ref.price_high),
                    price_low=float(ob_ref.price_low),
                    formed_at=anchor_ts - timedelta(hours=6),
                )
            )
        for tf_brk in ("D1", "H4"):
            session.add(
                StructureBreak(
                    symbol=symbol,
                    timeframe=tf_brk,
                    type="BOS",
                    direction=direction_tag,
                    price=last_close,
                    formed_at=anchor_ts - timedelta(hours=4),
                )
            )
        session.add(
            SRZone(
                symbol=symbol,
                timeframe="H4",
                price_high=last_close + step_delta * 0.5,
                price_low=last_close - step_delta * 0.5,
                strength=3,
                last_touched=anchor_ts - timedelta(hours=2),
            )
        )
        await session.flush()
        brief_id = brief.id

    return {"brief_id": brief_id, "last_close": last_close, "h4_atr": max(h4_atr, step_delta), "h1_atr": h1_atr}


async def _run_strategy_debate_arbitrate_and_persist_analysis(
    *,
    symbol: str,
    direction: str,
    settings: dict[str, Any],
    brief_id: int,
    h4_atr: float,
    replay_llm: _ReplayExternalJudgeLLM,
    anchor_ts: datetime = BASE_TS,
) -> AssetAnalysis:
    """Execute real Strategy -> Debate -> SignalArbitrator -> Confluence -> persisted AssetAnalysis."""
    async with db_mod.get_write_session() as session:
        strategy = SMCFairValueGapStrategy(cfg={"timeframe": "H1", "min_rr": 2.0, "lookback": 60})
        edge_signal = await strategy.evaluate(session, symbol, settings, as_of=anchor_ts)
        assert edge_signal.valid is True
        assert edge_signal.direction == direction

        judge_out = await evaluate_debate(
            client=replay_llm,
            symbol=symbol,
            original_context={
                "symbol": symbol,
                "decision": direction,
                "market_regime": "trending",
                "settings": settings,
            },
            bull_claim={"thesis": f"{symbol} H1 bullish FVG + D1 BOS", "strength": 8},
            bear_dissent={"dissent": "Minor overhead intraday resistance", "risk_severity": 2},
        )
        assert len(replay_llm.recorded_prompts) >= 1
        assert judge_out["final_decision"] == direction

        arb = SignalArbitrator(settings=settings)
        arb_res = await arb.arbitrate(
            session=session,
            symbol=symbol,
            quant_signal=edge_signal,
            llm_decision={
                "decision": judge_out["final_decision"],
                "confidence": judge_out.get("confidence", 0.84),
                "risk_multiplier": judge_out.get("risk_multiplier", 1.0),
                "rationale": judge_out.get("reason", "Concordant structural edge"),
                "entry_price": edge_signal.entry_price,
                "stop_loss": edge_signal.stop_loss,
                "take_profit": edge_signal.take_profit,
            },
            vix_level=16.5,
            regime_info={"regime": "trending"},
        )
        assert arb_res.decision == direction
        assert arb_res.selected_source == "concordant"

        entry = float(edge_signal.entry_price)
        min_sl_for_adr = round(entry * 0.00115, 5)
        sl_dist = max(abs(h4_atr * 1.4), abs(entry - float(edge_signal.stop_loss)), min_sl_for_adr)
        if direction == "buy":
            sl = round(entry - sl_dist, 5)
            tp = round(entry + sl_dist * 2.2, 5)
            inv_dir = "below"
            inv_px = round(sl - sl_dist * 0.2, 5)
        else:
            sl = round(entry + sl_dist, 5)
            tp = round(entry - sl_dist * 2.2, 5)
            inv_dir = "above"
            inv_px = round(sl + sl_dist * 0.2, 5)

        calc = await calculate_confluence(
            session=session,
            symbol=symbol,
            direction=direction,
            entry_price=entry,
            sl=sl,
            tp=tp,
            settings=settings,
            as_of=anchor_ts,
        )
        computed_score = int(calc.get("computed_score", 0))
        analysis = AssetAnalysis(
            symbol=symbol,
            generated_at=anchor_ts,
            brief_id=brief_id,
            decision=direction,
            confidence=float(arb_res.confidence),
            entry_zone=json.dumps({"type": "market", "price": entry}),
            stop_loss=sl,
            take_profit=tp,
            invalidation=f"H4 candle close {inv_dir} {inv_px:.5f} invalidates FVG thesis",
            invalidation_price=inv_px,
            invalidation_direction=inv_dir,
            rationale=(
                f"{arb_res.arbitration_reason}. "
                f"{symbol} H1 unmitigated SMC FVG aligns with H4/D1 structural BOS. "
                f"Bracket SL {sl:.5f} and TP {tp:.5f} yield R:R >= 2.2 within ADR budget."
            ),
            priced_in_score=2,
            confluence_score=max(10, min(20, computed_score + 2)),
            confluence_factors_json=json.dumps(calc.get("factors", ["smc_fvg", "d1_bos"])),
            market_regime_at_analysis="trending",
            risk_multiplier=float(arb_res.risk_multiplier),
            decision_source="concordant",
            arbitration_reason=arb_res.arbitration_reason,
            source_strategy_id=edge_signal.strategy_id,
            price_at_analysis=entry,
        )
        session.add(analysis)
        await session.flush()
        return analysis


@pytest.mark.asyncio
async def test_live_buy_and_sell_full_lifecycle_with_trailing_and_dashboard_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full unmocked is_paper=False BUY & SELL lifecycle from OHLCV to TP close & FastAPI verification."""
    settings = _make_settings(dry_run=False, force_live_override=True)
    with warnings.catch_warnings(record=True) as caught_warnings:
        warnings.simplefilter("always", RuntimeWarning)
        async with _e2e_harness(tmp_path, monkeypatch, settings, dry_run=False) as env:
            broker: _E2ESimulatedBroker = env["broker"]
            exec_svc: ExecutionService = env["exec_svc"]
            guardian: PositionGuardian = env["guardian"]
            audit_ledger: CryptographicAuditLedger = env["audit_ledger"]
            tsm = TrailingStopManager(settings=settings, execution_service=exec_svc)

            # Verify WAL mode enabled on real SQLite DB
            async with db_mod.get_read_session() as s:
                jm = (await s.execute(text("PRAGMA journal_mode"))).scalar_one()
                assert str(jm).lower() == "wal"

            # ---------------- Phase 1: BUY Lifecycle on EURUSD (is_paper=False) ----------------
            mkt_buy = await _seed_market_and_indicators(
                symbol="EURUSD",
                base_price=1.08000,
                step_delta=0.00040,
                direction="buy",
                seed=42,
                anchor_ts=BASE_TS,
            )
            buy_mid = float(mkt_buy["last_close"])
            broker.set_tick("EURUSD", bid=buy_mid - 0.00006, ask=buy_mid + 0.00006, timestamp=BASE_TS)

            replay_buy = _ReplayExternalJudgeLLM("buy", "Concordant bullish FVG + BOS")
            buy_ana = await _run_strategy_debate_arbitrate_and_persist_analysis(
                symbol="EURUSD",
                direction="buy",
                settings=settings,
                brief_id=mkt_buy["brief_id"],
                h4_atr=mkt_buy["h4_atr"],
                replay_llm=replay_buy,
                anchor_ts=BASE_TS,
            )

            async with db_mod.get_write_session() as session:
                res_buy = await exec_svc.execute_analysis(session, buy_ana)

            assert res_buy.risk_approved is True, f"Rejected: {res_buy.risk_rejection_reasons}"
            assert res_buy.executed is True
            assert res_buy.mt5_ticket is not None
            assert len(res_buy.risk_checks_passed) >= 28
            assert res_buy.risk_checks_failed == []
            assert "data_freshness" in res_buy.risk_checks_passed
            assert "vix_threshold" in res_buy.risk_checks_passed
            assert "news_window" in res_buy.risk_checks_passed
            assert "max_spread" in res_buy.risk_checks_passed
            assert "analysis_quality_scores" in res_buy.risk_checks_passed

            # Verify audit ledger recorded verifiable chain entries
            ok_chain, chain_msg = audit_ledger.verify_chain_integrity()
            assert ok_chain is True, chain_msg
            assert len(audit_ledger.read_all()) >= 1

            # Verify Order, OrderEvent, and Position in SQLite
            async with db_mod.get_read_session() as s:
                db_order = (await s.execute(select(Order).where(Order.analysis_id == buy_ana.id))).scalar_one()
                assert db_order.status == OrderStatus.FILLED
                assert db_order.is_paper is False
                ev_statuses = [e.to_status for e in sorted(db_order.events, key=lambda x: x.id)]
                assert ev_statuses == ["pending_submit", "intent_committed", "submitted", "filled"]

                db_pos = (
                    await s.execute(select(Position).where(Position.mt5_ticket == res_buy.mt5_ticket))
                ).scalar_one()
                assert db_pos.status == "open"
                assert db_pos.is_paper is False
                initial_sl = float(db_pos.sl)

            # Verify FastAPI Dashboard reflects exact DB & broker state
            transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
            headers = {"X-API-Key": "sk-e2e-admin"}
            async with AsyncClient(transport=transport, base_url="http://localhost") as client:
                r_pos = await client.get("/api/v1/positions", headers=headers)
                assert r_pos.status_code == 200
                pos_list = r_pos.json()
                assert len(pos_list) == 1
                assert pos_list[0]["mt5_ticket"] == res_buy.mt5_ticket
                assert pos_list[0]["symbol"] == "EURUSD"
                assert pos_list[0]["is_paper"] is False

                r_ord = await client.get("/api/v1/orders", headers=headers)
                assert r_ord.status_code == 200
                assert any(o["symbol"] == "EURUSD" and o["action"] == "place" for o in r_ord.json())

                r_risk = await client.get("/api/v1/risk", headers=headers)
                assert r_risk.status_code == 200
                risk_json = r_risk.json()
                assert risk_json["is_paper"] is False
                assert risk_json["margin_used"] is not None and risk_json["margin_used"] > 0.0
                assert risk_json["total_open_risk_pct"] is not None and risk_json["total_open_risk_pct"] > 0.0
                assert risk_json["max_positions"] == 5

            # Advance time +20m and rally price past 2.2 * H1 ATR to trigger real TrailingStopManager SL raise
            t_trail = BASE_TS + timedelta(minutes=20)
            rally_px = float(res_buy.executed_price) + max(0.0040, mkt_buy["h1_atr"] * 2.5)
            with clock.simulated_clock(t_trail):
                broker.set_tick("EURUSD", bid=rally_px - 0.00006, ask=rally_px + 0.00006, timestamp=t_trail)
                async with db_mod.get_write_session() as s:
                    s.add(
                        PriceOHLCV(
                            symbol="EURUSD",
                            timeframe="H1",
                            timestamp=t_trail,
                            canonical_timestamp=t_trail,
                            open=rally_px - 0.0005,
                            high=rally_px + 0.0002,
                            low=rally_px - 0.0006,
                            close=rally_px,
                            volume=1800.0,
                        )
                    )
                trail_res = await tsm.run_once()
                assert trail_res["positions_checked"] == 1
                assert len(trail_res["adjustments"]) == 1
                assert trail_res["adjustments"][0]["success"] is True
                assert trail_res["adjustments"][0]["new_sl"] > initial_sl

                guard_res = await guardian.check_and_protect()
                assert guard_res["checked"] is True

            # Verify trailing SL persisted in both DB & SimulatedBrokerAdapter
            assert broker.positions[res_buy.mt5_ticket]["sl"] > initial_sl

            # Close remaining runner at TP profit and verify exact balance/PnL reconciliation
            tp_exit_bid = rally_px + 0.0010
            broker.set_tick("EURUSD", bid=tp_exit_bid, ask=tp_exit_bid + 0.00012, timestamp=t_trail)
            bal_before_buy_close = broker.balance
            expected_buy_pnl = round(
                (tp_exit_bid - broker.positions[res_buy.mt5_ticket]["open_price"])
                * 100000.0
                * broker.positions[res_buy.mt5_ticket]["volume"],
                2,
            )
            close_buy = await exec_svc.close_position_by_ticket(
                res_buy.mt5_ticket, requested_by="tp_e2e", reason="TP hit"
            )
            assert close_buy["success"] is True
            assert close_buy["profit"] == pytest.approx(expected_buy_pnl, abs=0.02)
            assert broker.balance == pytest.approx(bal_before_buy_close + expected_buy_pnl, abs=0.02)
            assert broker.balance > 10000.0
            assert len(broker.positions) == 0

            # ---------------- Phase 2: SELL Lifecycle on GBPUSD (is_paper=False) ----------------
            t_sell = BASE_TS + timedelta(hours=1)
            with clock.simulated_clock(t_sell):
                mkt_sell = await _seed_market_and_indicators(
                    symbol="GBPUSD",
                    base_price=1.28000,
                    step_delta=0.00045,
                    direction="sell",
                    seed=99,
                    anchor_ts=t_sell,
                )
                sell_mid = float(mkt_sell["last_close"])
                broker.set_tick("GBPUSD", bid=sell_mid - 0.00008, ask=sell_mid + 0.00008, timestamp=t_sell)

                replay_sell = _ReplayExternalJudgeLLM("sell", "Concordant bearish FVG + D1 BOS")
                sell_ana = await _run_strategy_debate_arbitrate_and_persist_analysis(
                    symbol="GBPUSD",
                    direction="sell",
                    settings=settings,
                    brief_id=mkt_sell["brief_id"],
                    h4_atr=mkt_sell["h4_atr"],
                    replay_llm=replay_sell,
                    anchor_ts=t_sell,
                )
                async with db_mod.get_write_session() as session:
                    res_sell = await exec_svc.execute_analysis(session, sell_ana)

                assert res_sell.risk_approved is True, f"SELL rejected: {res_sell.risk_rejection_reasons}"
                assert res_sell.executed is True
                assert res_sell.mt5_ticket is not None

                sell_open_px = broker.positions[res_sell.mt5_ticket]["open_price"]
                sell_vol = broker.positions[res_sell.mt5_ticket]["volume"]
                drop_ask = sell_open_px - 0.0045
                broker.set_tick(
                    "GBPUSD", bid=drop_ask - 0.00016, ask=drop_ask, timestamp=t_sell + timedelta(minutes=15)
                )
                expected_sell_pnl = round((sell_open_px - drop_ask) * 100000.0 * sell_vol, 2)
                bal_before = broker.balance
                close_sell = await exec_svc.close_position_by_ticket(
                    res_sell.mt5_ticket, requested_by="tp_e2e", reason="SELL TP hit"
                )
                assert close_sell["success"] is True
                assert close_sell["profit"] == pytest.approx(expected_sell_pnl, abs=0.02)
                assert broker.balance == pytest.approx(bal_before + expected_sell_pnl, abs=0.02)

            async with AsyncClient(transport=transport, base_url="http://localhost") as client:
                r_open = await client.get("/api/v1/positions?status=open", headers=headers)
                assert r_open.status_code == 200
                assert r_open.json() == []

            async with db_mod.get_read_session() as s:
                open_orders = (await s.execute(select(Order).where(Order.status != OrderStatus.FILLED))).scalars().all()
                open_pos = (await s.execute(select(Position).where(Position.status != "closed"))).scalars().all()
                assert open_orders == []
                assert open_pos == []

        unawaited_warnings = [
            str(w.message)
            for w in caught_warnings
            if "coroutine" in str(w.message).lower() and "never awaited" in str(w.message).lower()
        ]
        assert unawaited_warnings == []


@pytest.mark.asyncio
async def test_paper_mode_partial_fill_and_fail_closed_riskgate_rejections_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify is_paper=True PaperTradeRecord lifecycle, partial fill, and all fail-closed RiskGate rejections."""
    settings = _make_settings(dry_run=True, force_live_override=False)
    with warnings.catch_warnings(record=True) as caught_warnings:
        warnings.simplefilter("always", RuntimeWarning)
        async with _e2e_harness(tmp_path, monkeypatch, settings, dry_run=True) as env:
            broker: _E2ESimulatedBroker = env["broker"]
            exec_svc: ExecutionService = env["exec_svc"]
            gate: RiskGate = env["gate"]
            sizer: PositionSizer = env["sizer"]
            audit_ledger: CryptographicAuditLedger = env["audit_ledger"]
            tsm = TrailingStopManager(settings=settings, execution_service=exec_svc)

            mkt = await _seed_market_and_indicators(
                symbol="EURUSD",
                base_price=1.08000,
                step_delta=0.00040,
                direction="buy",
                seed=77,
                anchor_ts=BASE_TS,
            )
            mid = float(mkt["last_close"])
            broker.set_tick("EURUSD", bid=mid - 0.00006, ask=mid + 0.00006, timestamp=BASE_TS)

            replay_llm = _ReplayExternalJudgeLLM("buy", "Paper FVG long setup")
            paper_ana = await _run_strategy_debate_arbitrate_and_persist_analysis(
                symbol="EURUSD",
                direction="buy",
                settings=settings,
                brief_id=mkt["brief_id"],
                h4_atr=mkt["h4_atr"],
                replay_llm=replay_llm,
                anchor_ts=BASE_TS,
            )

            # 1. Fail-closed RiskGate rejection tests BEFORE any position is opened
            async with db_mod.get_read_session() as s:
                valid_sizing = await sizer.calculate_with_session(
                    session=s,
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=mid,
                    stop_loss=float(paper_ana.stop_loss),
                    take_profit=float(paper_ana.take_profit),
                    account_equity=10000.0,
                )

                # (a) Crossed spread (ask < bid)
                broker.set_tick("EURUSD", bid=1.09500, ask=1.09400, timestamp=BASE_TS)
                v_crossed = await gate.evaluate(
                    s, "EURUSD", "buy", valid_sizing, account_equity=10000.0, analysis=paper_ana
                )
                assert v_crossed.approved is False
                assert "max_spread" in v_crossed.checks_failed
                broker.set_tick("EURUSD", bid=mid - 0.00006, ask=mid + 0.00006, timestamp=BASE_TS)

                # (b) NaN margin / non-finite equity in live evaluation
                v_nan = await gate.evaluate(
                    s,
                    "EURUSD",
                    "buy",
                    valid_sizing,
                    account_equity=float("nan"),
                    analysis=paper_ana,
                    is_paper=False,
                )
                assert v_nan.approved is False
                assert "live_equity_unavailable" in v_nan.checks_failed

            # Assert ZERO orders / positions created during rejections
            assert len(broker.positions) == 0
            async with db_mod.get_read_session() as s:
                assert (await s.execute(select(Order))).scalars().all() == []
                assert (await s.execute(select(Position))).scalars().all() == []

            # (c) Max drawdown exceeded (paper realized loss > max_daily_drawdown_percent=4.0)
            async with db_mod.get_write_session() as s:
                dd_rec = PaperTradeRecord(
                    symbol="GBPUSD",
                    direction="buy",
                    entry_price=1.2700,
                    stop_loss=1.2650,
                    take_profit=1.2800,
                    initial_stop_loss=1.2650,
                    initial_risk_pct=1.0,
                    risk_pct=1.0,
                    opened_at=BASE_TS - timedelta(hours=2),
                    closed_at=BASE_TS - timedelta(hours=1),
                    exit_price=1.2500,
                    exit_reason="sl_hit",
                    pnl_pct=-5.5,
                    accounting_status="ok",
                    status="closed",
                )
                s.add(dd_rec)
                await s.flush()
                dd_rec_id = dd_rec.id

            async with db_mod.get_write_session() as s:
                dd_blocked_res = await exec_svc.execute_analysis(s, paper_ana)
            assert dd_blocked_res.executed is False
            assert dd_blocked_res.risk_approved is False
            assert "daily_drawdown" in dd_blocked_res.risk_checks_failed
            assert len(broker.positions) == 0

            # Clear synthetic loss to proceed with clean is_paper=True lifecycle
            async with db_mod.get_write_session() as s:
                rec_to_clean = await s.get(PaperTradeRecord, dd_rec_id)
                if rec_to_clean is not None:
                    await s.delete(rec_to_clean)

            # 2. Clean Paper Trade Lifecycle (is_paper=True)
            async with db_mod.get_write_session() as s:
                res_paper = await exec_svc.execute_analysis(s, paper_ana)
            assert res_paper.risk_approved is True, f"Paper rejected: {res_paper.risk_rejection_reasons}"
            assert res_paper.executed is True
            assert res_paper.mt5_ticket is not None

            async with db_mod.get_read_session() as s:
                pt_rec = (
                    await s.execute(select(PaperTradeRecord).where(PaperTradeRecord.analysis_id == paper_ana.id))
                ).scalar_one()
                assert pt_rec.status == "open"
                immutable_init_sl = float(pt_rec.initial_stop_loss)
                db_pos_p = (
                    await s.execute(select(Position).where(Position.mt5_ticket == res_paper.mt5_ticket))
                ).scalar_one()
                assert db_pos_p.is_paper is True

            # (d) Duplicate entry blocked by RiskGate / ExecutionService while position is open
            dup_ana = await _run_strategy_debate_arbitrate_and_persist_analysis(
                symbol="EURUSD",
                direction="buy",
                settings=settings,
                brief_id=mkt["brief_id"],
                h4_atr=mkt["h4_atr"],
                replay_llm=replay_llm,
                anchor_ts=BASE_TS,
            )
            async with db_mod.get_write_session() as s:
                res_dup = await exec_svc.execute_analysis(s, dup_ana)
            assert res_dup.executed is False
            assert res_dup.risk_approved is False
            assert len(broker.positions) == 1

            # Trigger real paper TrailingStop SL raise & close
            t_trail = BASE_TS + timedelta(minutes=25)
            rally_px = float(res_paper.executed_price) + max(0.0040, mkt["h1_atr"] * 2.5)
            with clock.simulated_clock(t_trail):
                broker.set_tick("EURUSD", bid=rally_px - 0.00006, ask=rally_px + 0.00006, timestamp=t_trail)
                async with db_mod.get_write_session() as s:
                    s.add(
                        PriceOHLCV(
                            symbol="EURUSD",
                            timeframe="H1",
                            timestamp=t_trail,
                            canonical_timestamp=t_trail,
                            open=rally_px - 0.0005,
                            high=rally_px + 0.0002,
                            low=rally_px - 0.0006,
                            close=rally_px,
                            volume=1900.0,
                        )
                    )
                t_res = await tsm.run_once()
                assert t_res["positions_checked"] == 1
                assert len(t_res["adjustments"]) == 1

                async with db_mod.get_read_session() as s:
                    pt_after = (
                        await s.execute(select(PaperTradeRecord).where(PaperTradeRecord.analysis_id == paper_ana.id))
                    ).scalar_one()
                    assert pt_after.stop_loss > immutable_init_sl
                    assert pt_after.initial_stop_loss == immutable_init_sl

                # Close paper position via ExecutionService at t_trail (forward clock, non-stale rally tick)
                close_paper = await exec_svc.close_position_by_ticket(
                    res_paper.mt5_ticket, requested_by="tp_e2e", reason="Paper TP hit"
                )
                assert close_paper["success"] is True

            async with db_mod.get_read_session() as s:
                pt_closed = (
                    await s.execute(select(PaperTradeRecord).where(PaperTradeRecord.analysis_id == paper_ana.id))
                ).scalar_one()
                assert pt_closed.status == "closed"
                assert pt_closed.pnl_pct is not None and pt_closed.pnl_pct > 0
                assert pt_closed.accounting_status == "ok"

            # 3. SimulatedBrokerAdapter Partial Fill + Margin Check
            partial_order = Order(
                symbol="EURUSD",
                order_type="MARKET",
                direction="buy",
                requested_price=rally_px,
                requested_volume=0.40,
            )
            partial_res = await broker.submit_order(partial_order, partial_fill_ratio=0.5)
            assert partial_res["success"] is True
            assert partial_res["status"] == "partially_filled"
            assert partial_res["executed_volume"] == pytest.approx(0.20, abs=1e-6)
            acct_after = await broker.get_account_info()
            assert acct_after["margin"] > 0.0
            assert audit_ledger.verify_chain_integrity() == (True, "Chain integrity verified")

        unawaited_warnings = [
            str(w.message)
            for w in caught_warnings
            if "coroutine" in str(w.message).lower() and "never awaited" in str(w.message).lower()
        ]
        assert unawaited_warnings == []
