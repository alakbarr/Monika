# ==============================================================================
# File: risk/risk_gate.py
# ==============================================================================

"""
Risk Gate — Layer validasi pra-eksekusi. Sistem yang memutuskan, bukan AI.

Aturan Utama:
  Semua order yang diajukan akan divalidasi terhadap seluruh aturan berikut:
    1. Drawdown harian tidak melampaui batas
    2. Posisi terbuka (concurrent) tidak melebihi batas
    3. Batas posisi per simbol (hanya 1 posisi terbuka per simbol)
    4. Ukuran posisi (lot) dalam rentang yang valid
    5. Bebas dari jadwal rilis berita high-impact (dalam jeda waktu)
    6. Paparan korelasi antar aset (correlation heat) aman
    7. Trading tidak sedang dipause secara manual

Jika ADA SATU SAJA yang gagal → order ditolak dan dicatat di orders_log.
"""

import asyncio
import json
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, UTC
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot
from monika.domain.entities.order_status import OrderStatus

from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.evaluators import (
    RiskExecutionChecksMixin,
    RiskIntelligenceChecksMixin,
    RiskMarketChecksMixin,
    RiskPortfolioChecksMixin,
    get_daily_risk_cutoff,
    get_trading_day_start,
)


logger = logging.getLogger("TradingAgent.RiskGate")


# Simpler: track per base-currency exposure
from monika.domain.market.currency_utils import SYMBOL_CURRENCIES, get_symbol_currencies

# ---------------------------------------------------------------------------
# Verdict dataclass
# ---------------------------------------------------------------------------


@dataclass
class RiskVerdict:
    """Hasil pengecekan dari Risk Gate."""

    approved: bool
    symbol: str
    proposed_lots: float
    checks_passed: list[str]
    checks_failed: list[str]
    rejection_reasons: list[str] = field(default_factory=list)
    checked_at: datetime = field(default_factory=clock.now)

    def summary(self) -> str:
        status = "APPROVED" if self.approved else f"REJECTED"
        reasons = f" — {'; '.join(self.rejection_reasons)}" if self.rejection_reasons else ""
        return f"RiskGate [{status}] {self.symbol} {self.proposed_lots}lots{reasons}"


def get_trading_day_start(settings: dict, now: datetime | None = None) -> datetime:
    """
    Menghitung waktu mulai hari perdagangan berdasarkan broker daily rollover.
    Default: 21:00 UTC (17:00 New York / NY Close), aware terhadap Daylight Saving Time.
    """
    if now is None:
        from monika.core.primitives.clock import now as get_clock_now

        now = get_clock_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    risk_cfg = (settings or {}).get("trading", {}).get("risk", {})
    rollover_hour_cfg = risk_cfg.get("daily_rollover_utc_hour")

    # 1. Jika konfigurasi eksplisit jam 0 (midnight UTC)
    if rollover_hour_cfg is not None and int(rollover_hour_cfg) == 0:
        return now.replace(hour=0, minute=0, second=0, microsecond=0)

    # 2. Broker Timezone Dynamic Calculation (Default: America/New_York at 17:00 Close)
    broker_tz_name = risk_cfg.get("broker_timezone", "America/New_York")
    broker_rollover_hour = int(risk_cfg.get("broker_rollover_hour", 17))

    try:
        import zoneinfo

        tz = zoneinfo.ZoneInfo(broker_tz_name)
        now_tz = now.astimezone(tz)
        if now_tz.hour >= broker_rollover_hour:
            tz_start = now_tz.replace(hour=broker_rollover_hour, minute=0, second=0, microsecond=0)
        else:
            from datetime import timedelta

            tz_start = (now_tz - timedelta(days=1)).replace(
                hour=broker_rollover_hour, minute=0, second=0, microsecond=0
            )
        return tz_start.astimezone(UTC)
    except Exception:
        rollover_hour = int(rollover_hour_cfg if rollover_hour_cfg is not None else 21)
        if now.hour >= rollover_hour:
            return now.replace(hour=rollover_hour, minute=0, second=0, microsecond=0)
        else:
            from datetime import timedelta

            yesterday = now - timedelta(days=1)
            return yesterday.replace(hour=rollover_hour, minute=0, second=0, microsecond=0)


def get_daily_risk_cutoff(now: datetime, risk_cfg: dict) -> datetime:
    """Helper alias untuk get_trading_day_start dengan parameter (now, risk_cfg)."""
    return get_trading_day_start({"trading": {"risk": risk_cfg}}, now)


# ---------------------------------------------------------------------------
# Risk Gate
# ---------------------------------------------------------------------------


class RiskGate(
    RiskExecutionChecksMixin,
    RiskPortfolioChecksMixin,
    RiskMarketChecksMixin,
    RiskIntelligenceChecksMixin,
):
    """
    Risk Gate — Layer validasi pra-eksekusi. Sistem yang memutuskan, bukan AI.
    Memvalidasi seluruh proposal trade terhadap serangkaian aturan risiko deterministik.
    """

    def __init__(
        self,
        settings: dict,
        mt5_client=None,
        flash_crash_detector=None,
        data_provider: Any | None = None,
        modular_risk_registry: Any | None = None,
        collaborators: Any | None = None,
        is_kill_switch_active: Any | None = None,
        clear_kill_switch_callback: Any | None = None,
    ):
        """
        Args:
        settings:   Full settings dict (uses trading.risk section).
        mt5_client: Optional live MT5Client for real-time account info.
        flash_crash_detector: Optional FlashCrashDetector instance.
        data_provider: Optional RiskDataProviderProtocol instance for decoupled persistence.
        modular_risk_registry: Optional shared ModularRiskRegistry instance (defaults to global singleton).
        collaborators: Optional RiskCollaborators bundle injected via DI container.
        is_kill_switch_active: Optional synchronous emergency kill-switch probe callback.
        """
        if collaborators is not None:
            if data_provider is None and getattr(collaborators, "data_provider", None) is not None:
                data_provider = collaborators.data_provider
            if mt5_client is None and getattr(collaborators, "broker_client", None) is not None:
                mt5_client = collaborators.broker_client
        risk_cfg = (
            settings.get("trading", {}).get("risk") or settings.get("risk", {}) if isinstance(settings, dict) else {}
        )
        self.settings = settings
        self.max_daily_drawdown_pct: float = float(risk_cfg.get("max_daily_drawdown_percent", 4.0))
        raw_weekly = risk_cfg.get("max_weekly_drawdown_percent")
        if raw_weekly is None:
            raw_weekly = risk_cfg.get("max_weekly_drawdown_pct", 15.0)
        self.max_weekly_drawdown_pct: float = float(raw_weekly if raw_weekly is not None else 15.0)
        self.max_portfolio_heat_pct: float = float(risk_cfg.get("max_portfolio_heat_pct", 4.0))
        self.max_concurrent: int = int(risk_cfg.get("max_concurrent_positions", 5))
        self.max_daily_trades: int = int(risk_cfg.get("max_daily_trades", 3))
        self.us_equity_max_concurrent: int = int(risk_cfg.get("us_equity_max_concurrent", 10))
        self.metals_max_concurrent: int = int(risk_cfg.get("metals_max_concurrent", 2))
        self.metals_risk_multiplier: float = float(risk_cfg.get("metals_risk_multiplier", 0.85))
        self.slot_decay_weights: list[float] = list(risk_cfg.get("slot_decay_weights", []) or [])
        self.correlation_limit: int = int(risk_cfg.get("correlation_limit", 3))
        self.news_window_minutes: int = int(risk_cfg.get("news_window_minutes", 15))
        self.max_risk_pct: float = float(
            risk_cfg.get("risk_percent_per_trade")
            or risk_cfg.get("max_risk_per_trade_percent")
            or risk_cfg.get("risk_per_trade_pct")
            or 1.0
        )
        self._risk_override_baseline: dict[str, Any] = {}
        self._risk_override_expires_at: float | None = None
        self._mt5 = mt5_client
        self.flash_crash_detector = flash_crash_detector
        self._data_provider = data_provider
        self._collaborators = collaborators
        self._kill_switch_callback = is_kill_switch_active
        self._clear_kill_switch_callback = clear_kill_switch_callback
        from monika.domain.risk.correlation_matrix import DynamicCorrelationMatrix

        self.dynamic_correlation_matrix = DynamicCorrelationMatrix(
            rolling_days=int(risk_cfg.get("correlation_rolling_days", 30)),
            correlation_threshold=float(risk_cfg.get("correlation_threshold", 0.65)),
        )
        self.correlation_matrix = self.dynamic_correlation_matrix
        from monika.domain.risk.risk_rule_plugin import ModularRiskRegistry

        self.modular_risk_registry = (
            modular_risk_registry if modular_risk_registry is not None else ModularRiskRegistry.get_instance()
        )

    def data_provider(self):
        """Lazy-load default RiskDataProvider via domain port when not explicitly injected."""
        if self._data_provider is None:
            from monika.domain.ports import get_default_risk_data_provider

            self._data_provider = get_default_risk_data_provider(settings=self.settings)
        return self._data_provider

    def update_parameters(self, new_risk_cfg: dict) -> None:
        """Hot-reload risk parameters dynamically without restarting (supports optional TTL override)."""
        if not new_risk_cfg or not isinstance(new_risk_cfg, dict):
            return
        cfg = (
            new_risk_cfg.get("trading", {}).get("risk", {})
            if "trading" in new_risk_cfg
            else new_risk_cfg.get("risk", new_risk_cfg)
        )
        if not isinstance(cfg, dict):
            return

        # Optional TTL handling for temporary operator overrides
        ttl_secs = cfg.get("ttl_seconds")
        expires_at = cfg.get("expires_at")
        if ttl_secs is not None or expires_at is not None:
            import time

            now_ts = time.time()
            target_exp = float(expires_at) if expires_at is not None else now_ts + float(ttl_secs or 0.0)
            if not self._risk_override_baseline:
                cur_risk = (
                    dict(self.settings.get("trading", {}).get("risk", {})) if isinstance(self.settings, dict) else {}
                )
                self._risk_override_baseline = cur_risk
            self._risk_override_expires_at = target_exp

        if "max_daily_drawdown_percent" in cfg:
            self.max_daily_drawdown_pct = float(cfg["max_daily_drawdown_percent"])
        for w_key in ("max_weekly_drawdown_percent", "max_weekly_drawdown_pct"):
            if w_key in cfg and cfg[w_key] is not None:
                self.max_weekly_drawdown_pct = float(cfg[w_key])
                break
        if "max_portfolio_heat_pct" in cfg:
            self.max_portfolio_heat_pct = float(cfg["max_portfolio_heat_pct"])
        if "max_concurrent_positions" in cfg:
            self.max_concurrent = int(cfg["max_concurrent_positions"])
        if "max_daily_trades" in cfg:
            self.max_daily_trades = int(cfg["max_daily_trades"])
        if "us_equity_max_concurrent" in cfg:
            self.us_equity_max_concurrent = int(cfg["us_equity_max_concurrent"])
        if "metals_max_concurrent" in cfg:
            self.metals_max_concurrent = int(cfg["metals_max_concurrent"])
        if "metals_risk_multiplier" in cfg:
            self.metals_risk_multiplier = float(cfg["metals_risk_multiplier"])
        if "slot_decay_weights" in cfg and isinstance(cfg["slot_decay_weights"], list):
            self.slot_decay_weights = [float(w) for w in cfg["slot_decay_weights"]]
        for r_key in ("risk_percent_per_trade", "max_risk_per_trade_percent", "risk_per_trade_pct"):
            if r_key in cfg and cfg[r_key] is not None:
                self.max_risk_pct = float(cfg[r_key])
                break
        if "correlation_limit" in cfg:
            self.correlation_limit = int(cfg["correlation_limit"])
        if "news_window_minutes" in cfg:
            self.news_window_minutes = int(cfg["news_window_minutes"])
        if "correlation_threshold" in cfg and hasattr(self, "dynamic_correlation_matrix"):
            self.dynamic_correlation_matrix.correlation_threshold = float(cfg["correlation_threshold"])

        if isinstance(self.settings, dict):
            self.settings.setdefault("trading", {}).setdefault("risk", {}).update(cfg)
        logger.info(
            f"[RiskGate] Risk parameters hot-reloaded: "
            f"max_risk={self.max_risk_pct}%, max_daily_dd={self.max_daily_drawdown_pct}%, "
            f"max_weekly_dd={self.max_weekly_drawdown_pct}%, max_heat={self.max_portfolio_heat_pct}%, "
            f"max_concurrent={self.max_concurrent}, news_window={self.news_window_minutes}m"
        )

    def clear_expired_override_if_needed(self, now_ts: float | None = None) -> bool:
        """Expire temporary TTL risk overrides automatically and restore baseline values."""
        import time

        if self._risk_override_expires_at is None:
            return False
        cur_ts = now_ts if now_ts is not None else time.time()
        if cur_ts < self._risk_override_expires_at:
            return False
        baseline = dict(self._risk_override_baseline)
        self._risk_override_expires_at = None
        self._risk_override_baseline = {}
        if baseline:
            if isinstance(self.settings, dict):
                self.settings.setdefault("trading", {}).setdefault("risk", {}).update(baseline)
            self.update_parameters(baseline)
        logger.info("[RiskGate] Expired TTL risk_override cleanly and restored baseline risk parameters.")
        return True

    async def sync_risk_override_from_db(self, session: Any) -> None:
        """Read and enforce TTL expiration of persisted SystemConfig 'risk_override'."""
        try:
            import time

            repo = self.data_provider()
            if repo is None:
                return
            raw_val = await repo.get_system_config_value("risk_override", default=None, session=session)
            if not raw_val:
                return
            payload = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
            if not isinstance(payload, dict):
                return
            expires_at = payload.get("expires_at")
            if expires_at is not None and float(expires_at) <= time.time():
                if hasattr(repo, "get_and_clear_risk_override"):
                    await repo.get_and_clear_risk_override(session=session)
                self.clear_expired_override_if_needed(now_ts=time.time() + 1.0)
                return
            self.update_parameters(payload)
        except Exception as exc:
            logger.debug(f"[RiskGate] sync_risk_override_from_db non-fatal: {exc}")

    async def evaluate(
        self,
        session: Any,
        symbol: str,
        direction: str,
        sizing: SizingResult,
        account_equity: float | None = None,
        analysis: Any | None = None,
        as_of: datetime | None = None,
        simulated_positions: list | None = None,
        simulated_equity: float | None = None,
        simulated_daily_pnl: float | None = None,
        is_backtest: bool = False,
        pair_group_id: str | None = None,
        is_paper: bool | None = None,
    ) -> RiskVerdict:
        """
        Validate all pre-execution risk rules (strictly read-only across checks).
        When called concurrently on a session active in another task, detaches `session`
        to None so the repository acquires an isolated read-only session cleanly.
        """
        eff_session = session
        current_task = asyncio.current_task()
        active_task = (
            eff_session.__dict__.get("_risk_eval_task")
            if (eff_session is not None and hasattr(eff_session, "__dict__"))
            else None
        )

        if isinstance(active_task, asyncio.Task) and active_task is not current_task:
            # Detach shared session so SqlAlchemyRiskRepository uses its own isolated read session
            eff_session = None

        is_top_level_task = False
        if eff_session is not None and not isinstance(active_task, asyncio.Task) and hasattr(eff_session, "__dict__"):
            try:
                eff_session.__dict__["_risk_eval_task"] = current_task
                is_top_level_task = True
            except AttributeError, TypeError:
                logging.getLogger("monika.suppressed").debug("suppressed")

        try:
            self._pending_auto_unpause = None
            return await self._evaluate_internal(
                session=eff_session,
                symbol=symbol,
                direction=direction,
                sizing=sizing,
                account_equity=account_equity,
                analysis=analysis,
                as_of=as_of,
                simulated_positions=simulated_positions,
                simulated_equity=simulated_equity,
                simulated_daily_pnl=simulated_daily_pnl,
                is_backtest=is_backtest,
                pair_group_id=pair_group_id,
                is_paper=is_paper,
            )
        finally:
            if is_top_level_task and eff_session is not None and hasattr(eff_session, "__dict__"):
                eff_session.__dict__.pop("_risk_eval_task", None)

    async def _evaluate_internal(
        self,
        session: Any,
        symbol: str,
        direction: str,
        sizing: SizingResult,
        account_equity: float | None = None,
        analysis: Any | None = None,
        as_of: datetime | None = None,
        simulated_positions: list | None = None,
        simulated_equity: float | None = None,
        simulated_daily_pnl: float | None = None,
        is_backtest: bool = False,
        pair_group_id: str | None = None,
        is_paper: bool | None = None,
    ) -> RiskVerdict:
        checks_passed: list[str] = []
        checks_failed: list[str] = []
        rejections: list[str] = []

        # Exits must invoke evaluate_exit() explicitly rather than passing exit actions through entry checks.
        req_action = str(direction).lower().strip()
        if req_action in ("close", "exit", "flatten"):
            return RiskVerdict(
                approved=False,
                symbol=symbol,
                proposed_lots=sizing.recommended_lots if sizing else 0.0,
                checks_passed=[],
                checks_failed=["exit_action_in_entry_gate"],
                rejection_reasons=[
                    "Exit/close orders must use RiskGate.evaluate_exit() rather than entry RiskGate.evaluate()"
                ],
            )

        self.clear_expired_override_if_needed()
        effective_pair_group = pair_group_id or getattr(analysis, "pair_group_id", None)
        effective_is_paper = self._resolve_is_paper(is_paper)
        source_strategy_id = getattr(analysis, "source_strategy_id", None) or (
            analysis.get("source_strategy_id") if isinstance(analysis, dict) else None
        )
        decision_source = getattr(analysis, "decision_source", None) or (
            analysis.get("decision_source") if isinstance(analysis, dict) else None
        )
        effective_slot = resolve_effective_strategy_slot(source_strategy_id, decision_source) or source_strategy_id

        if not is_backtest:
            ks_active = False
            if callable(self._kill_switch_callback):
                try:
                    ks_active = bool(self._kill_switch_callback())
                except Exception:
                    ks_active = True
            if not ks_active:
                from monika.core.paths import get_data_dir

                flag_file = get_data_dir() / "kill_switch.flag"
                ks_active = flag_file.exists()
            if ks_active:
                return RiskVerdict(
                    approved=False,
                    symbol=symbol,
                    proposed_lots=sizing.recommended_lots if sizing else 0.0,
                    checks_passed=[],
                    checks_failed=["disk_kill_switch_active"],
                    rejection_reasons=[
                        "Emergency disk kill switch active (data/kill_switch.flag); all trading rejected (Fail-Closed)"
                    ],
                )
        if not effective_is_paper and not is_backtest:
            try:
                live_eq_val = float(account_equity) if account_equity is not None else float("nan")
            except TypeError, ValueError:
                live_eq_val = float("nan")
            if account_equity is None or not math.isfinite(live_eq_val) or live_eq_val <= 0:
                return RiskVerdict(
                    approved=False,
                    symbol=symbol,
                    proposed_lots=sizing.recommended_lots if sizing else 0.0,
                    checks_passed=[],
                    checks_failed=["live_equity_unavailable"],
                    rejection_reasons=[
                        "Live account equity is unavailable, non-finite, or zero; order rejected for capital preservation"
                    ],
                )
            equity = live_eq_val
        else:
            fallback_equity = self._resolve_paper_initial_balance()
            equity = (
                simulated_equity
                if (is_backtest and simulated_equity is not None)
                else (account_equity or fallback_equity)
            )

        try:
            from monika.domain.ports import emit_risk_hook

            await emit_risk_hook(
                "PRE_RISK_GATE",
                symbol=symbol,
                direction=direction,
                sizing=sizing,
                equity=equity,
                analysis=analysis,
            )
        except Exception as e:
            logger.debug(f"Plugin PRE_RISK_GATE error: {e}")

        async def run_check(name: str, coro):
            """Execute a single check and record pass/fail."""
            try:
                ok, reason = await coro
                if ok:
                    checks_passed.append(name)
                else:
                    checks_failed.append(name)
                    rejections.append(f"[{name}] {reason}")
            except Exception as e:
                checks_failed.append(name)
                rejections.append(f"[{name}] Check error: {e}")
                logger.error(f"RiskGate check '{name}' raised exception: {e}")

        import inspect

        checks = []
        try:
            checks = [
                (
                    "daily_trade_count",
                    self._check_daily_trade_count(session, is_backtest=is_backtest, is_paper=effective_is_paper),
                ),
                ("trading_not_paused", self._check_not_paused(session, is_backtest=is_backtest)),
                ("edge_status_not_paused", self._check_edge_status_not_paused(session, is_backtest=is_backtest)),
                ("vix_threshold", self._check_vix_threshold(session, as_of=as_of, is_backtest=is_backtest)),
                ("flash_crash_cooldown", self._check_flash_crash_cooldown(symbol, is_backtest=is_backtest)),
                ("sizing_valid", self._check_sizing_valid(sizing)),
                ("lot_size", self._check_lot_size(sizing)),
                (
                    "daily_drawdown",
                    self._check_daily_drawdown(
                        session,
                        equity,
                        simulated_daily_pnl=simulated_daily_pnl,
                        is_backtest=is_backtest,
                        is_paper=effective_is_paper,
                    ),
                ),
                (
                    "weekly_drawdown",
                    self._check_weekly_drawdown(session, equity, is_backtest=is_backtest, is_paper=effective_is_paper),
                ),
                (
                    "max_concurrent_positions",
                    self._check_max_positions(
                        session, simulated_positions=simulated_positions, is_paper=effective_is_paper
                    ),
                ),
                (
                    "no_duplicate_symbol",
                    self._check_no_duplicate(
                        session,
                        symbol,
                        simulated_positions=simulated_positions,
                        pair_group_id=effective_pair_group,
                        is_paper=effective_is_paper,
                        direction=direction,
                        source_strategy_id=effective_slot,
                        decision_source=decision_source,
                    ),
                ),
                (
                    "portfolio_heat",
                    self._check_total_portfolio_heat(
                        session, sizing, equity, simulated_positions=simulated_positions, is_paper=effective_is_paper
                    ),
                ),
                ("weekend_proximity", self.assess_weekend_gap_risk(session, symbol, as_of=as_of)),
                ("rollover_window", self._check_rollover_window(symbol, as_of=as_of)),
                (
                    "post_sl_cooldown",
                    self._check_post_loss_cooldown(
                        session,
                        symbol,
                        as_of=as_of,
                        is_backtest=is_backtest,
                        is_paper=effective_is_paper,
                        source_strategy_id=effective_slot,
                    ),
                ),
                (
                    "news_window",
                    self._check_news_window(
                        session, symbol, as_of=as_of, is_backtest=is_backtest, is_paper=effective_is_paper
                    ),
                ),
                (
                    "correlation_exposure",
                    self._check_correlation(
                        session,
                        symbol,
                        direction,
                        simulated_positions=simulated_positions,
                        as_of=as_of,
                        volume=getattr(sizing, "recommended_lots", getattr(sizing, "lot_size", None))
                        if sizing
                        else None,
                        is_paper=effective_is_paper,
                        sizing=sizing,
                        account_equity=equity,
                    ),
                ),
                (
                    "consecutive_losses",
                    self._check_consecutive_losses(
                        session,
                        symbol,
                        is_backtest=is_backtest,
                        proposed_sizing=sizing,
                        is_paper=effective_is_paper,
                        source_strategy_id=effective_slot,
                    ),
                ),
                ("data_freshness", self._check_data_freshness(session, symbol, as_of=as_of, is_backtest=is_backtest)),
                (
                    "timesfm_expectancy",
                    self._check_timesfm_expectancy(
                        session, symbol, direction, sizing, is_backtest=is_backtest, proposal=analysis
                    ),
                ),
                (
                    "schmitt_regime",
                    self._check_schmitt_regime(
                        session,
                        symbol,
                        simulated_positions=simulated_positions,
                        is_backtest=is_backtest,
                        is_paper=effective_is_paper,
                    ),
                ),
                (
                    "macro_regime",
                    self._check_macro_regime(
                        session, symbol, direction, as_of=as_of, is_backtest=is_backtest, proposal=analysis
                    ),
                ),
                (
                    "vpin_toxicity",
                    self._check_vpin_toxicity(
                        session, symbol, as_of=as_of, is_backtest=is_backtest, is_paper=effective_is_paper
                    ),
                ),
                (
                    "adv_liquidity_floor",
                    self._check_adv_liquidity(session, symbol, sizing, as_of=as_of, is_backtest=is_backtest),
                ),
                (
                    "copula_tail_risk",
                    self._check_copula_tail_risk(
                        session,
                        symbol,
                        simulated_positions=simulated_positions,
                        as_of=as_of,
                        is_backtest=is_backtest,
                        is_paper=effective_is_paper,
                    ),
                ),
                (
                    "evidence_gate",
                    self._check_evidence_gate(session, symbol, analysis=analysis, is_backtest=is_backtest),
                ),
                (
                    "bounded_mandate",
                    self._check_bounded_mandate(
                        session,
                        symbol,
                        sizing,
                        as_of=as_of,
                        simulated_positions=simulated_positions,
                        is_paper=effective_is_paper,
                    ),
                ),
                ("min_rr_ratio", self._check_min_rr_ratio(sizing)),
                (
                    "max_spread",
                    self._check_max_spread(session, symbol, is_backtest=is_backtest, is_paper=effective_is_paper),
                ),
            ]

            if analysis is not None:
                checks.append(
                    (
                        "analysis_quality_scores",
                        self._check_analysis_quality_scores(analysis, session=session, as_of=as_of),
                    )
                )
                checks.append(
                    (
                        "strategy_factor_exposure",
                        self._check_strategy_factor_exposure(
                            session, analysis, simulated_positions=simulated_positions, is_paper=effective_is_paper
                        ),
                    )
                )

            for name, coro in checks:
                await run_check(name, coro)
        finally:
            # Bug #76: Close unawaited coroutines to prevent RuntimeWarning leaks
            for _, coro in checks:
                if inspect.iscoroutine(coro):
                    try:
                        coro.close()
                    except RuntimeError:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

        if hasattr(self, "modular_risk_registry") and self.modular_risk_registry:
            try:
                mod_ok, mod_passed, mod_failed, mod_reasons = await self.modular_risk_registry.evaluate_modular_rules(
                    session=session,
                    symbol=symbol,
                    direction=direction,
                    sizing=sizing,
                    account_equity=equity,
                    analysis=analysis,
                    is_backtest=is_backtest,
                )
                checks_passed.extend(mod_passed)
                checks_failed.extend(mod_failed)
                rejections.extend(mod_reasons)
            except Exception as e:
                logger.error(f"Modular risk registry evaluation failed: {e}")
                checks_failed.append("modular_risk_registry")
                rejections.append(f"[modular_risk_registry] Evaluation crashed: {e}")

        approved = len(checks_failed) == 0

        verdict = RiskVerdict(
            approved=approved,
            symbol=symbol,
            proposed_lots=sizing.recommended_lots,
            checks_passed=checks_passed,
            checks_failed=checks_failed,
            rejection_reasons=rejections,
        )

        # Persist deferred audit logs & expired pause cleanup cleanly outside the read checks
        if not is_backtest:
            pending_unpause = getattr(self, "_pending_auto_unpause", None)
            if isinstance(pending_unpause, dict):
                self._pending_auto_unpause = None
                try:
                    repo = self.data_provider()
                    if repo is not None and hasattr(repo, "record_auto_unpause"):
                        await repo.record_auto_unpause(
                            risk_state_id=pending_unpause.get("risk_state_id"),
                            clear_manual_pause_cfg=bool(pending_unpause.get("clear_manual_pause_cfg", False)),
                            clear_trading_paused_cfg=bool(pending_unpause.get("clear_trading_paused_cfg", False)),
                            session=session,
                        )
                except Exception as exc:
                    logger.warning(f"Failed to persist post-eval auto-unpause: {exc}")
            await self._log_verdict(session, symbol, direction, sizing, verdict)
            try:
                from monika.domain.ports import get_default_audit_ledger

                ledger = (
                    getattr(self._collaborators, "audit_ledger", None)
                    if getattr(self, "_collaborators", None) is not None
                    else None
                ) or get_default_audit_ledger()
                if ledger is not None:
                    audit_payload = {
                        "symbol": symbol,
                        "direction": direction,
                        "approved": approved,
                        "proposed_lots": sizing.recommended_lots if sizing else 0.0,
                        "checks_passed": list(checks_passed),
                        "checks_failed": list(checks_failed),
                    }
                    if hasattr(ledger, "append_async"):
                        await ledger.append_async("risk.verdict", audit_payload)
                    elif hasattr(ledger, "append_record"):
                        await asyncio.to_thread(ledger.append_record, "risk.verdict", audit_payload)
            except Exception as ledger_err:
                logger.warning("CryptoAuditLedger verdict append failed: %s", ledger_err)
            try:
                from monika.domain.ports import get_default_event_publisher

                event_store_cls = get_default_event_publisher()
                if event_store_cls and hasattr(event_store_cls, "emit"):
                    await event_store_cls.emit(
                        session=session,
                        event_type="risk.verdict",
                        payload={
                            "symbol": symbol,
                            "direction": direction,
                            "approved": approved,
                            "proposed_lots": sizing.recommended_lots,
                            "checks_passed": checks_passed,
                            "checks_failed": checks_failed,
                            "rejection_reasons": rejections,
                        },
                        correlation_id=f"risk_{symbol}_{clock.now().strftime('%Y%m%d%H%M%S')}",
                        actor="risk_gate",
                    )
            except Exception as e:
                logger.debug(f"Event store emit risk.verdict failed: {e}")

            try:
                from monika.core.telemetry.metrics_exporter import metrics

                if approved:
                    metrics.inc_counter("risk_checks_approved_total", 1.0, labels={"symbol": symbol})
                else:
                    metrics.inc_counter("risk_checks_rejected_total", 1.0, labels={"symbol": symbol})
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        if is_backtest:
            log_fn = logger.debug
        else:
            log_fn = logger.info if approved else logger.warning
        log_fn(verdict.summary())
        return verdict

    async def evaluate_proposal(
        self,
        session: Any,
        proposal: Any,
        account_equity: float | None = None,
        analysis: Any | None = None,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> RiskVerdict:
        """
        PR-14: Financial Fortress entrypoint validating an immutable TradeProposal.
        First executes FortressAdmissionValidator boundary checks.
        If admitted, transforms proposal parameters into SizingResult and delegates to evaluate().
        """
        eff_session = session
        current_task = asyncio.current_task()
        active_task = (
            eff_session.__dict__.get("_risk_eval_task")
            if (eff_session is not None and hasattr(eff_session, "__dict__"))
            else None
        )

        if isinstance(active_task, asyncio.Task) and active_task is not current_task:
            eff_session = None

        is_top_level_task = False
        if eff_session is not None and not isinstance(active_task, asyncio.Task) and hasattr(eff_session, "__dict__"):
            try:
                eff_session.__dict__["_risk_eval_task"] = current_task
                is_top_level_task = True
            except AttributeError, TypeError:
                logging.getLogger("monika.suppressed").debug("suppressed")

        try:
            return await self._evaluate_proposal_internal(
                session=eff_session,
                proposal=proposal,
                account_equity=account_equity,
                analysis=analysis,
                as_of=as_of,
                is_backtest=is_backtest,
                is_paper=is_paper,
            )
        finally:
            if is_top_level_task and eff_session is not None and hasattr(eff_session, "__dict__"):
                eff_session.__dict__.pop("_risk_eval_task", None)

    async def _evaluate_proposal_internal(
        self,
        session: Any,
        proposal: Any,
        account_equity: float | None = None,
        analysis: Any | None = None,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> RiskVerdict:
        from monika.domain.risk.trade_proposal import FortressAdmissionValidator

        admitted, rejections = FortressAdmissionValidator.validate_proposal(proposal, is_backtest=is_backtest)
        if not admitted:
            logger.warning(
                f"[{proposal.symbol}] Fortress admission rejected proposal {proposal.proposal_id}: {rejections}"
            )
            return RiskVerdict(
                approved=False,
                symbol=proposal.symbol,
                proposed_lots=proposal.lot_size,
                checks_passed=[],
                checks_failed=["fortress_admission"],
                rejection_reasons=rejections,
            )

        if proposal.direction == "WAIT":
            return RiskVerdict(
                approved=True,
                symbol=proposal.symbol,
                proposed_lots=0.0,
                checks_passed=["fortress_admission", "non_directional"],
                checks_failed=[],
                rejection_reasons=[],
            )

        raw_eq = account_equity if account_equity is not None else getattr(proposal, "account_equity", None)
        eq_val: float | None = None
        if raw_eq is not None:
            try:
                candidate_eq = float(raw_eq)
                if math.isfinite(candidate_eq) and candidate_eq > 0.0:
                    eq_val = candidate_eq
            except TypeError, ValueError:
                eq_val = None
        if eq_val is None:
            logger.warning(
                f"[{proposal.symbol}] Proposal {proposal.proposal_id} rejected (fail-closed): "
                f"account_equity unavailable, non-finite, or <= 0 ({raw_eq!r})"
            )
            return RiskVerdict(
                approved=False,
                symbol=proposal.symbol,
                proposed_lots=proposal.lot_size,
                checks_passed=[],
                checks_failed=["equity_unavailable"],
                rejection_reasons=["Account equity is missing, non-finite, or <= 0 (fail-closed)"],
            )
        eq = eq_val

        # PR-3: Validate against registered runtime invariants
        try:
            from monika.domain.risk.invariants import get_global_invariant_registry

            current_dd_pct = 0.0
            try:
                state = await self._get_risk_state(session)
                if state is not None:
                    dd_pct = getattr(state, "daily_drawdown_pct", None)
                    if dd_pct is not None and float(dd_pct) > 0.0:
                        current_dd_pct = float(dd_pct)
                    elif isinstance(state, dict):
                        dict_dd_pct = state.get("daily_drawdown_pct")
                        if dict_dd_pct is not None and float(dict_dd_pct) > 0.0:
                            current_dd_pct = float(dict_dd_pct)
                        else:
                            dict_curr_dd = state.get("current_drawdown")
                            dict_daily_pnl = state.get("daily_pnl")
                            dict_eq = state.get("starting_equity") or eq
                            dd_loss = (
                                abs(float(dict_curr_dd))
                                if (dict_curr_dd is not None and float(dict_curr_dd) < 0)
                                else 0.0
                            )
                            pnl_loss = (
                                abs(float(dict_daily_pnl))
                                if (dict_daily_pnl is not None and float(dict_daily_pnl) < 0)
                                else 0.0
                            )
                            eff_loss = max(dd_loss, pnl_loss)
                            current_dd_pct = (
                                (eff_loss / float(dict_eq) * 100.0) if (dict_eq and float(dict_eq) > 0) else 0.0
                            )
                    elif hasattr(state, "current_drawdown") and state.current_drawdown is not None:
                        current_dd = float(state.current_drawdown)
                        current_dd_pct = (abs(current_dd) / eq * 100.0) if (current_dd < 0 and eq > 0) else 0.0
            except Exception:
                logger.error("Failed to fetch risk state for invariant validation", exc_info=True)
                if session is not None:
                    return RiskVerdict(
                        approved=False,
                        symbol=proposal.symbol,
                        proposed_lots=proposal.lot_size,
                        checks_passed=[],
                        checks_failed=["DB_RISK_STATE_ERROR"],
                        rejection_reasons=["Fail-Closed: Risk state database query failed during drawdown evaluation"],
                    )
            open_pos_list: list[Any] = []
            effective_is_paper = self._resolve_is_paper(is_paper)
            if session is not None:
                try:
                    repo = self.data_provider()
                    if repo is None:
                        raise RuntimeError("RiskDataProvider unavailable")
                    open_pos_list = await repo.get_open_positions(is_paper=effective_is_paper, session=session)
                except Exception as e:
                    logger.error(f"Failed to fetch open positions for invariant check: {e}", exc_info=True)
                    return RiskVerdict(
                        approved=False,
                        symbol=proposal.symbol,
                        proposed_lots=proposal.lot_size,
                        checks_passed=[],
                        checks_failed=["DB_OPEN_POSITIONS_ERROR"],
                        rejection_reasons=["Fail-Closed: Open positions database query failed during invariant check"],
                    )

            inv_ctx = {
                "proposal": proposal,
                "max_drawdown_limit": self.max_daily_drawdown_pct,
                "current_drawdown_pct": current_dd_pct,
                "min_rr_ratio": float(self.settings.get("trading", {}).get("risk", {}).get("min_rr_ratio", 1.5)),
                "open_positions": open_pos_list,
                "max_concurrent_positions": self.max_concurrent,
            }
            inv_results = get_global_invariant_registry().run_all(inv_ctx, fail_fast=False)
            inv_failures = [r for r in inv_results if r.failed]
            if inv_failures:
                failure_names = [f.name for f in inv_failures]
                failure_msgs = [f"[{f.name}] {f.message}" for f in inv_failures]
                logger.warning(
                    f"[{proposal.symbol}] Runtime invariant failures for proposal {proposal.proposal_id}: {failure_msgs}"
                )
                return RiskVerdict(
                    approved=False,
                    symbol=proposal.symbol,
                    proposed_lots=proposal.lot_size,
                    checks_passed=[],
                    checks_failed=failure_names,
                    rejection_reasons=failure_msgs,
                )
        except Exception as e:
            logger.error(f"[{proposal.symbol}] Runtime invariant registry check critical error: {e}")
            return RiskVerdict(
                approved=False,
                symbol=proposal.symbol,
                proposed_lots=proposal.lot_size,
                checks_passed=[],
                checks_failed=["invariant_registry_error"],
                rejection_reasons=[f"Runtime invariant registry check error (fail-closed): {e}"],
            )

        if proposal.direction == "BUY":
            if proposal.stop_loss >= proposal.entry_price:
                return RiskVerdict(
                    approved=False,
                    symbol=proposal.symbol,
                    proposed_lots=proposal.lot_size,
                    checks_passed=[],
                    checks_failed=["geometric_invariants"],
                    rejection_reasons=[
                        f"BUY geometry violation: Stop loss ({proposal.stop_loss}) >= Entry ({proposal.entry_price})"
                    ],
                )
            if proposal.take_profit and proposal.take_profit <= proposal.entry_price:
                return RiskVerdict(
                    approved=False,
                    symbol=proposal.symbol,
                    proposed_lots=proposal.lot_size,
                    checks_passed=[],
                    checks_failed=["geometric_invariants"],
                    rejection_reasons=[
                        f"BUY geometry violation: Take profit ({proposal.take_profit}) <= Entry ({proposal.entry_price})"
                    ],
                )
            sl_dist = max(1e-7, proposal.entry_price - proposal.stop_loss)
            tp_dist = max(0.0, proposal.take_profit - proposal.entry_price) if proposal.take_profit else 0.0
        elif proposal.direction == "SELL":
            if proposal.stop_loss <= proposal.entry_price:
                return RiskVerdict(
                    approved=False,
                    symbol=proposal.symbol,
                    proposed_lots=proposal.lot_size,
                    checks_passed=[],
                    checks_failed=["geometric_invariants"],
                    rejection_reasons=[
                        f"SELL geometry violation: Stop loss ({proposal.stop_loss}) <= Entry ({proposal.entry_price})"
                    ],
                )
            if proposal.take_profit and proposal.take_profit >= proposal.entry_price:
                return RiskVerdict(
                    approved=False,
                    symbol=proposal.symbol,
                    proposed_lots=proposal.lot_size,
                    checks_passed=[],
                    checks_failed=["geometric_invariants"],
                    rejection_reasons=[
                        f"SELL geometry violation: Take profit ({proposal.take_profit}) >= Entry ({proposal.entry_price})"
                    ],
                )
            sl_dist = max(1e-7, proposal.stop_loss - proposal.entry_price)
            tp_dist = max(0.0, proposal.entry_price - proposal.take_profit) if proposal.take_profit else 0.0
        else:
            sl_dist = abs(proposal.entry_price - proposal.stop_loss)
            tp_dist = abs(proposal.take_profit - proposal.entry_price) if proposal.take_profit else 0.0

        from monika.domain.risk.instruments import get_instrument_spec
        from monika.domain.risk.position_math import compute_proposal_risk_metrics

        spec = get_instrument_spec(proposal.symbol)
        if spec is None or spec.pip_size <= 0 or spec.pip_value_per_lot <= 0:
            return RiskVerdict(
                approved=False,
                symbol=proposal.symbol,
                proposed_lots=proposal.lot_size,
                checks_passed=[],
                checks_failed=["instrument_spec_unavailable"],
                rejection_reasons=[f"Instrument specifications unavailable for {proposal.symbol} (fail-closed)"],
            )

        metrics = compute_proposal_risk_metrics(
            direction=proposal.direction,
            entry_price=proposal.entry_price,
            stop_loss=proposal.stop_loss,
            lot_size=proposal.lot_size,
            account_equity=eq,
            pip_size=float(spec.pip_size),
            pip_value_per_lot=float(spec.pip_value_per_lot),
            digits=int(spec.digits),
        )
        if metrics is None:
            return RiskVerdict(
                approved=False,
                symbol=proposal.symbol,
                proposed_lots=proposal.lot_size,
                checks_passed=[],
                checks_failed=["invalid_proposal_risk_metrics"],
                rejection_reasons=[
                    f"Unable to compute deterministic finite risk metrics for {proposal.symbol} (fail-closed)"
                ],
            )

        sl_dist, pips, risk_amount, risk_pct = metrics
        rr = (tp_dist / sl_dist) if sl_dist > 1e-7 else None

        sizing = SizingResult(
            symbol=proposal.symbol,
            direction=proposal.direction.lower(),
            entry_price=proposal.entry_price,
            stop_loss=proposal.stop_loss,
            take_profit=proposal.take_profit,
            account_equity=eq,
            risk_percent=risk_pct,
            risk_amount_usd=risk_amount,
            sl_distance_price=sl_dist,
            sl_distance_pips=pips,
            pip_value_per_lot=float(spec.pip_value_per_lot),
            raw_lots=proposal.lot_size,
            recommended_lots=proposal.lot_size,
            rr_ratio=rr,
            is_valid=True,
        )

        return await self.evaluate(
            session=session,
            symbol=proposal.symbol,
            direction=proposal.direction.lower(),
            sizing=sizing,
            account_equity=eq,
            analysis=analysis or getattr(proposal, "analysis", None),
            as_of=as_of,
            is_backtest=is_backtest,
            is_paper=is_paper,
        )

    def evaluate_exit(
        self,
        symbol: str,
        close_lots: float,
        open_position_volume: float,
    ) -> RiskVerdict:
        """Explicit, bounded exit gate ensuring closures are finite, positive, and <= open volume."""
        try:
            close_f = float(close_lots)
            open_f = float(open_position_volume)
        except TypeError, ValueError:
            close_f = float("nan")
            open_f = float("nan")

        if not math.isfinite(close_f) or not math.isfinite(open_f) or close_f <= 0.0 or open_f <= 0.0:
            return RiskVerdict(
                approved=False,
                symbol=symbol,
                proposed_lots=0.0,
                checks_passed=[],
                checks_failed=["invalid_exit_volume"],
                rejection_reasons=[
                    f"Exit volume ({close_lots!r}) and open position volume ({open_position_volume!r}) must be finite and > 0"
                ],
            )
        if close_f > open_f + 1e-8:
            return RiskVerdict(
                approved=False,
                symbol=symbol,
                proposed_lots=close_f,
                checks_passed=[],
                checks_failed=["exit_exceeds_open_volume"],
                rejection_reasons=[f"Exit volume {close_f} exceeds open position volume {open_f}"],
            )
        return RiskVerdict(
            approved=True,
            symbol=symbol,
            proposed_lots=close_f,
            checks_passed=["bounded_exit_verified"],
            checks_failed=[],
            rejection_reasons=[],
        )

    async def check_slave_limits(
        self,
        account_id: str,
        symbol: str,
        volume: float,
        slave_info: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        """Validate multi-account slave execution limits fail-closed."""
        if self._kill_switch_callback and self._kill_switch_callback():
            return False, "Kill switch is active"

        if self.flash_crash_detector:
            if hasattr(
                self.flash_crash_detector, "is_symbol_quarantined"
            ) and self.flash_crash_detector.is_symbol_quarantined(symbol):
                return False, f"Symbol {symbol} is quarantined by FlashCrashDetector"
            if hasattr(self.flash_crash_detector, "is_symbol_blocked") and self.flash_crash_detector.is_symbol_blocked(
                symbol
            ):
                return False, f"Symbol {symbol} is quarantined by FlashCrashDetector"

        try:
            vol_f = float(volume)
        except TypeError, ValueError:
            return False, "Slave volume is non-numeric"

        if not math.isfinite(vol_f) or vol_f <= 0.0:
            return False, f"Slave volume {vol_f} is non-positive or NaN"

        if vol_f > 100.0:
            return False, f"Slave volume {vol_f} exceeds hard safety cap of 100.0 lots"

        if slave_info:
            free_margin = (
                slave_info.get("free_margin") if "free_margin" in slave_info else slave_info.get("margin_free")
            )
            if free_margin is not None:
                try:
                    fm_f = float(free_margin)
                    if not math.isfinite(fm_f) or fm_f <= 0.0:
                        return False, f"Slave account {account_id} has non-positive free margin: {fm_f}"
                except TypeError, ValueError:
                    return False, "Slave free_margin is unparseable"

        return True, "Slave limits passed"

    # Backward compatibility aliases
    check = evaluate
    check_proposal = evaluate_proposal
    _check_weekend_gap_risk = RiskMarketChecksMixin.assess_weekend_gap_risk

    async def _get_risk_state(self, session: Any) -> Any | None:
        """Fetch current RiskState via RiskRepositoryPort (propagates DB failures)."""
        repo = self.data_provider()
        if repo is None:
            return None
        return await repo.get_latest_risk_state(session=session)

    async def _log_verdict(
        self, session: Any, symbol: str, direction: str, sizing: SizingResult, verdict: RiskVerdict
    ) -> None:
        """Record risk gate verdict audit entry via RiskRepositoryPort."""
        repo = self.data_provider()
        if repo is None or not hasattr(repo, "record_risk_verdict_log"):
            return
        payload = {
            "action": "risk_check",
            "symbol": symbol,
            "params_json": json.dumps(
                {
                    "direction": direction,
                    "proposed_lots": sizing.recommended_lots,
                    "risk_amount_usd": sizing.risk_amount_usd,
                    "risk_percent": sizing.risk_percent,
                    "sl_pips": getattr(sizing, "sl_distance_pips", getattr(sizing, "sl_pips", 0.0)),
                    "rr_ratio": sizing.rr_ratio,
                }
            ),
            "requested_by": "strategy_pipeline",
            "approved_by": "risk_gate" if verdict.approved else None,
            "result": json.dumps(
                {
                    "approved": verdict.approved,
                    "checks_passed": verdict.checks_passed,
                    "checks_failed": verdict.checks_failed,
                    "rejection_reasons": verdict.rejection_reasons,
                }
            ),
        }
        await repo.record_risk_verdict_log(payload, session=session)

    async def update_risk_state(
        self,
        session: Any,
        pnl_delta: float,
        equity: float | None = None,
    ) -> None:
        """Update daily RiskState after position close via RiskRepositoryPort."""
        repo = self.data_provider()
        if repo is None:
            raise RuntimeError("RiskDataProvider unavailable for update_risk_state")
        today_start = get_trading_day_start(self.settings)
        res = await repo.apply_risk_state_pnl_delta(
            pnl_delta=pnl_delta,
            equity=equity,
            max_daily_drawdown_pct=self.max_daily_drawdown_pct,
            today_start=today_start,
            session=session,
        )
        if res.get("newly_paused"):
            reason = res.get("reason") or "Daily drawdown limit breached"
            logger.warning(f"TRADING AUTO-PAUSED: {reason}")
            try:
                from monika.domain.ports import get_default_notifier

                notifier = get_default_notifier()
                if notifier and hasattr(notifier, "send_critical"):
                    await notifier.send_critical(f"[STOP] <b>TRADING AUTO-PAUSED</b>\n{reason}")
            except Exception as e:
                logger.error(f"Failed to notify auto-pause: {e}")

        if session is not None and hasattr(session, "commit"):
            await session.commit()
        raw_dd_pct = res.get("drawdown_pct")
        dd_pct_str = f"{float(raw_dd_pct):.2f}%" if raw_dd_pct is not None else "UNKNOWN (fail-closed)"
        logger.info(
            f"RiskState updated: daily_pnl=${float(res.get('daily_pnl', 0.0)):.2f}, "
            f"drawdown=${float(res.get('current_drawdown', 0.0)):.2f} ({dd_pct_str}), "
            f"paused={bool(res.get('newly_paused', False))}"
        )

    async def pause_trading(self, session: Any, reason: str, duration_hours: float | None = None) -> None:
        """Manually pause trading with optional timed auto-unpause via RiskRepositoryPort."""
        repo = self.data_provider()
        if repo is None:
            raise RuntimeError("RiskDataProvider unavailable for pause_trading")
        today_start = get_trading_day_start(self.settings)
        await repo.set_trading_paused(
            paused=True,
            reason=reason,
            duration_hours=duration_hours,
            today_start=today_start,
            session=session,
        )
        if session is not None and hasattr(session, "commit"):
            await session.commit()
        logger.warning(f"Trading manually PAUSED: {reason}")

    async def clear_edge_status_pause(self, session: Any) -> None:
        """Clear EdgeTracker auto-pause flag via RiskRepositoryPort."""
        repo = self.data_provider()
        if repo is None:
            raise RuntimeError("RiskDataProvider unavailable for clear_edge_status_pause")
        await repo.set_trading_paused(
            paused=False,
            clear_keys=("trading_paused",),
            session=session,
        )

    async def is_trading_paused(self, session: Any, is_backtest: bool = False) -> bool:
        """Public status helper returning True when trading is paused (fail-closed on errors)."""
        ok, _ = await self._check_not_paused(session, is_backtest=is_backtest)
        return not ok

    async def resume_trading(
        self,
        session: Any,
        *,
        allow_clear_emergency: bool = False,
        clear_disk_flag: bool = False,
    ) -> None:
        """Manually resume trading via RiskRepositoryPort with emergency kill-switch guard."""
        from monika.core.paths import get_data_dir

        repo = self.data_provider()
        if repo is None:
            raise RuntimeError("RiskDataProvider unavailable for resume_trading")
        today_start = get_trading_day_start(self.settings)

        if not allow_clear_emergency:
            disk_flag_active = (get_data_dir() / "kill_switch.flag").exists()
            cb_active = False
            if callable(self._kill_switch_callback):
                try:
                    cb_active = bool(self._kill_switch_callback())
                except Exception:
                    cb_active = True
            ks_cfg = await repo.get_system_config_value("kill_switch", default=None, session=session)
            db_ks_active = str(ks_cfg or "").strip().lower() in ("true", "1", "yes", "on")
            snap = await repo.get_risk_gate_read_snapshot(today_start=today_start, session=session)
            state_row = snap.get("state") if isinstance(snap, dict) else None
            pause_reason = str(state_row.get("reason") or "") if isinstance(state_row, dict) else ""
            emergency_reason = pause_reason.startswith(("KILL SWITCH:", "Auto-paused:"))
            if disk_flag_active or cb_active or db_ks_active or emergency_reason:
                raise PermissionError(
                    "Emergency halt (kill switch / ESTOP / auto-pause) cannot be cleared without allow_clear_emergency=True."
                )
            clear_keys: tuple[str, ...] = ("manual_trading_paused", "trading_paused", "system_paused")
        else:
            clear_keys = ("manual_trading_paused", "kill_switch", "trading_paused", "system_paused")
            if clear_disk_flag and callable(self._clear_kill_switch_callback):
                self._clear_kill_switch_callback()

        await repo.set_trading_paused(
            paused=False,
            today_start=today_start,
            clear_keys=clear_keys,
            session=session,
        )

        # Clear suspended symbols on explicit resume
        try:
            from monika.domain.ports import get_default_suspended_symbols_provider

            provider_factory = get_default_suspended_symbols_provider()
            if provider_factory is not None:
                tracker = provider_factory(self.settings)
                await tracker.unsuspend_all(session)
        except Exception as e:
            logger.debug(f"Failed to clear suspended symbols on resume: {e}")

        if session is not None and hasattr(session, "commit"):
            await session.commit()
        logger.info(
            "Trading manually RESUMED (allow_clear_emergency=%s, clear_disk_flag=%s)",
            allow_clear_emergency,
            clear_disk_flag,
        )

    async def get_current_scorecard(
        self,
        session: Any,
        symbol: str = "EURUSD",
        equity: float | None = None,
    ) -> dict[str, Any]:
        """Generate deterministic Risk Gate scorecard evaluation for live inspection."""
        from monika.domain.risk.instruments.instruments import get_instrument_spec

        is_paper = self._resolve_is_paper(None)
        eq: float = 0.0
        if equity is not None:
            eq_cand = float(equity)
            if math.isfinite(eq_cand) and eq_cand > 0:
                eq = eq_cand
        elif is_paper:
            eq = self._resolve_paper_initial_balance()
        elif self._mt5 is not None and hasattr(self._mt5, "get_account_info"):
            try:
                async with asyncio.timeout(2.0):
                    acc = await self._mt5.get_account_info()
                if isinstance(acc, dict):
                    raw_eq = acc.get("normalized_equity") if acc.get("is_cent_account") else acc.get("equity")
                    if raw_eq is not None and math.isfinite(float(raw_eq)) and float(raw_eq) > 0:
                        eq = float(raw_eq)
            except Exception:
                eq = 0.0

        spec = get_instrument_spec(symbol)
        sym_up = symbol.strip().upper()
        if "JPY" in sym_up:
            entry_px = 150.0
        elif any(tag in sym_up for tag in ("XAU", "GOLD", "BTC", "ETH", "US30", "SPX", "NAS")):
            entry_px = 2000.0
        else:
            entry_px = 1.1000
        pip_size = float(spec.pip_size) if spec and spec.pip_size > 0 else (0.01 if "JPY" in sym_up else 0.0001)
        pip_value = float(spec.pip_value_per_lot) if spec and spec.pip_value_per_lot > 0 else 10.0
        lots = float(spec.min_lot) if spec and spec.min_lot > 0 else 0.01
        sl_pips = 20.0
        sl_dist = sl_pips * pip_size
        risk_usd = round(lots * sl_pips * pip_value, 4)
        risk_pct = round((risk_usd / eq) * 100.0, 4) if eq > 0 else self.max_risk_pct
        dummy_sizing = SizingResult(
            symbol=symbol,
            direction="BUY",
            entry_price=entry_px,
            stop_loss=round(entry_px - sl_dist, 6),
            take_profit=round(entry_px + (2.0 * sl_dist), 6),
            account_equity=eq,
            risk_percent=risk_pct,
            risk_amount_usd=risk_usd,
            sl_distance_price=sl_dist,
            sl_distance_pips=sl_pips,
            pip_value_per_lot=pip_value,
            raw_lots=lots,
            recommended_lots=lots,
            rr_ratio=2.0,
            is_valid=eq > 0,
        )

        checks_data: dict[str, Any] = {}
        passed: list[str] = []
        failed: list[str] = []

        checks = [
            ("daily_trade_count", self._check_daily_trade_count(session)),
            ("trading_not_paused", self._check_not_paused(session)),
            ("edge_status_not_paused", self._check_edge_status_not_paused(session)),
            ("vix_threshold", self._check_vix_threshold(session)),
            ("flash_crash_cooldown", self._check_flash_crash_cooldown(symbol, is_backtest=False)),
            ("sizing_valid", self._check_sizing_valid(dummy_sizing)),
            ("lot_size", self._check_lot_size(dummy_sizing)),
            ("daily_drawdown", self._check_daily_drawdown(session, eq)),
            ("weekly_drawdown", self._check_weekly_drawdown(session, eq)),
            ("max_concurrent_positions", self._check_max_positions(session)),
            ("no_duplicate_symbol", self._check_no_duplicate(session, symbol)),
            ("portfolio_heat", self._check_total_portfolio_heat(session, dummy_sizing, eq)),
            ("weekend_proximity", self.assess_weekend_gap_risk(session, symbol)),
            ("rollover_window", self._check_rollover_window(symbol)),
            ("post_sl_cooldown", self._check_post_loss_cooldown(session, symbol)),
            ("news_window", self._check_news_window(session, symbol)),
            ("correlation_exposure", self._check_correlation(session, symbol, "buy")),
            ("consecutive_losses", self._check_consecutive_losses(session, symbol)),
            ("data_freshness", self._check_data_freshness(session, symbol)),
            ("timesfm_expectancy", self._check_timesfm_expectancy(session, symbol, "buy", dummy_sizing)),
            ("schmitt_regime", self._check_schmitt_regime(session, symbol)),
            ("macro_regime", self._check_macro_regime(session, symbol, "buy")),
            ("vpin_toxicity", self._check_vpin_toxicity(session, symbol)),
            ("adv_liquidity_floor", self._check_adv_liquidity(session, symbol, dummy_sizing)),
            ("copula_tail_risk", self._check_copula_tail_risk(session, symbol)),
            ("bounded_mandate", self._check_bounded_mandate(session, symbol, dummy_sizing)),
        ]

        for name, coro in checks:
            try:
                ok, reason = await coro
                checks_data[name] = {"passed": bool(ok), "reason": str(reason)}
                if ok:
                    passed.append(name)
                else:
                    failed.append(name)
            except Exception as e:
                checks_data[name] = {"passed": False, "reason": f"Check error: {e}"}
                failed.append(name)

        checks_data["evidence_gate"] = {"passed": True, "reason": "skipped_requires_proposal"}

        return {
            "symbol": symbol,
            "account_equity": eq,
            "total_checks": len(checks),
            "passed_count": len(passed),
            "failed_count": len(failed),
            "pass_rate_pct": round((len(passed) / len(checks)) * 100, 1) if checks else 0.0,
            "checks_passed": passed,
            "checks_failed": failed,
            "checks": checks_data,
            "timestamp": datetime.now(UTC).isoformat(),
        }

    async def get_current_risk_state(self, session: Any | None = None) -> dict:
        """Delegate to canonical portfolio risk status snapshot using this RiskGate's settings."""
        return await get_current_risk_state(session=session, settings=self.settings)


async def get_current_risk_state(session: Any | None = None, settings: dict | None = None) -> dict:
    """Return portfolio risk & drawdown status snapshot via RiskRepositoryPort."""
    from monika.core.config.settings import get_paper_trading_config
    from monika.domain.ports import get_default_broker_client, get_default_risk_data_provider

    repo = get_default_risk_data_provider(settings=settings, session=session)
    if repo is None:
        return {"status": "unavailable", "message": "RiskDataProvider unavailable"}

    today_start = get_daily_risk_cutoff(clock.now(), (settings or {}).get("trading", {}).get("risk", {}))
    try:
        snap = await repo.get_risk_gate_read_snapshot(today_start=today_start, session=session)
    except Exception:
        if session is None:
            return {"status": "unavailable", "message": "No active DB session"}
        raise
    risk_row = snap.get("state")
    pos_count = int(snap.get("open_positions_count") or 0)
    max_dd = float((settings or {}).get("trading", {}).get("risk", {}).get("max_daily_drawdown_percent", 4.0))
    pt_cfg = get_paper_trading_config(settings)
    is_paper = bool(pt_cfg.get("enabled", True))

    live_equity: float | None = None
    try:
        client: Any = get_default_broker_client(settings)
        if client and hasattr(client, "get_account_info"):
            try:
                async with asyncio.timeout(2.0):
                    acc = await client.get_account_info()
                if isinstance(acc, dict):
                    raw_eq = acc.get("normalized_equity") if acc.get("is_cent_account") else acc.get("equity")
                    if raw_eq is not None:
                        val = float(raw_eq)
                        if math.isfinite(val) and val > 0:
                            live_equity = val
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")

    equity_available = live_equity is not None
    if not equity_available and is_paper:
        paper_bal = float(pt_cfg.get("initial_balance", 10000.0))
        if math.isfinite(paper_bal) and paper_bal > 0:
            live_equity = paper_bal
            equity_available = True

    if isinstance(risk_row, dict):
        row_date = risk_row.get("date")
        date_iso = row_date.isoformat() if isinstance(row_date, datetime) else row_date
        dd_usd = float(risk_row.get("current_drawdown") or 0.0)
        dd_pct: float | None = (
            round((abs(dd_usd) / live_equity) * 100.0, 2)
            if (equity_available and live_equity and live_equity > 0)
            else None
        )
        return {
            "date": date_iso,
            "starting_equity": live_equity,
            "current_equity": live_equity,
            "equity_available": equity_available,
            "current_drawdown_usd": round(dd_usd, 2),
            "current_drawdown_pct": dd_pct,
            "max_drawdown_limit_pct": max_dd,
            "is_trading_paused": bool(risk_row.get("trading_paused", False)),
            "pause_reason": risk_row.get("reason"),
            "open_positions_count": pos_count,
            "status": "paused" if risk_row.get("trading_paused") else "normal",
        }
    return {
        "status": "normal",
        "starting_equity": live_equity,
        "current_equity": live_equity,
        "equity_available": equity_available,
        "current_drawdown_usd": 0.0,
        "current_drawdown_pct": 0.0 if equity_available else None,
        "max_drawdown_limit_pct": max_dd,
        "is_trading_paused": False,
        "open_positions_count": pos_count,
    }
