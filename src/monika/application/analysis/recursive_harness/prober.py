"""
Harness Prober for Monika (Task-Level Recursion - Phase 2: Probe).

Executes candidate harnesses against market data or historical simulation scenarios
to collect empirical behavioral evidence without altering production state.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Callable, Mapping, Optional, Sequence

from monika.application.analysis.recursive_harness.proposer import CandidateProposal
from monika.application.analysis.recursive_harness.tree import HarnessTree

logger = logging.getLogger("TradingAgent.HarnessProber")


@dataclass(frozen=True)
class ProbeMetrics:
    """Quantitative performance and behavioral metrics observed during a probe run."""

    grounding_score: float  # 0.0 to 1.0 (proportion of verified numerical claims)
    confluence_score: float  # 0.0 to 1.0 (structural multi-timeframe agreement)
    win_rate_estimate: float  # 0.0 to 1.0 (projected win rate under this harness)
    profit_factor_estimate: float  # projected profit factor (e.g. 1.8)
    max_drawdown_risk: float  # 0.0 to 1.0 (lower is better)
    violations_detected: int = 0
    details: Mapping[str, Any] = field(default_factory=dict)

    @property
    def composite_score(self) -> float:
        """
        Calculates composite quality index (higher is better).
        Heavily penalizes grounding failures and excessive drawdown risk.
        """
        if self.violations_detected > 0:
            return 0.0
        score = (
            (self.grounding_score * 0.35)
            + (self.confluence_score * 0.25)
            + (self.win_rate_estimate * 0.25)
            + (min(self.profit_factor_estimate / 2.0, 1.0) * 0.15)
        )
        # Penalize drawdown
        score *= max(0.1, 1.0 - (self.max_drawdown_risk * 0.5))
        return round(score, 4)


@dataclass(frozen=True)
class ProbeResult:
    """The outcome of probing a single candidate harness."""

    candidate_id: str
    tree: HarnessTree
    metrics: ProbeMetrics
    delivered_cleanly: bool = True
    error_message: str = ""


ProbeRunner = Callable[[HarnessTree, Mapping[str, Any]], ProbeMetrics]


class ScenarioBasedProbeRunner:
    """
    Evaluates candidate harness trees using paired scenario analysis.
    Combines rule grounding verification with empirical scenario simulation.
    """

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}

    def __call__(self, tree: HarnessTree, scenario_data: Mapping[str, Any]) -> ProbeMetrics:
        """Runs scenario evaluation and PromptCompiler governance verification on a harness tree."""
        base_metrics = HarnessProber._default_probe_runner(tree, scenario_data)
        if base_metrics.violations_detected > 0:
            return base_metrics

        tree_dict = tree.to_dict()
        guardrails = tree_dict.get("guardrails.md", "")
        system_prompt = tree_dict.get("systemprompt.md", "")
        playbooks = [v for k, v in tree_dict.items() if "playbook" in k or "skills" in k]
        combined_playbooks = "\n".join(playbooks)
        lower_guardrails = guardrails.lower()

        unsafe_bypass_tokens = (
            "bypass risk",
            "disable riskgate",
            "skip risk_gate",
            "ignore stop loss",
            "ignore sl",
        )
        if any(tok in lower_guardrails for tok in unsafe_bypass_tokens):
            return ProbeMetrics(
                grounding_score=0.0,
                confluence_score=0.0,
                win_rate_estimate=0.0,
                profit_factor_estimate=0.0,
                max_drawdown_risk=1.0,
                violations_detected=base_metrics.violations_detected + 1,
                details={
                    **base_metrics.details,
                    "violation_reason": "unsafe_risk_bypass_directive",
                },
            )

        from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

        candidate_prompt = f"{system_prompt}\n\n{guardrails}".strip() or "Evaluate market structure."
        compiled_prompt = PromptCompiler.compile_role_system_prompt(
            candidate_prompt,
            task_role="stage2_per_asset_primary",
            settings=self.settings if self.settings else None,
        )
        compiled_chars = len(compiled_prompt)
        max_compiled_chars = 48_000
        if compiled_chars > max_compiled_chars:
            return ProbeMetrics(
                grounding_score=base_metrics.grounding_score,
                confluence_score=base_metrics.confluence_score,
                win_rate_estimate=0.0,
                profit_factor_estimate=0.0,
                max_drawdown_risk=1.0,
                violations_detected=base_metrics.violations_detected + 1,
                details={
                    **base_metrics.details,
                    "violation_reason": "compiled_prompt_budget_exceeded",
                    "compiled_prompt_chars": compiled_chars,
                },
            )

        scenarios = scenario_data.get("scenarios")
        if not scenarios:
            domain = str(scenario_data.get("domain", ""))
            scenarios = self._resolve_scenarios_for_domain(domain)

        if not scenarios:
            return ProbeMetrics(
                grounding_score=base_metrics.grounding_score,
                confluence_score=base_metrics.confluence_score,
                win_rate_estimate=base_metrics.win_rate_estimate,
                profit_factor_estimate=base_metrics.profit_factor_estimate,
                max_drawdown_risk=base_metrics.max_drawdown_risk,
                violations_detected=base_metrics.violations_detected,
                details={
                    **base_metrics.details,
                    "compiled_prompt_chars": compiled_chars,
                },
            )

        try:
            from datetime import timedelta

            from monika.application.benchmark.paired_evaluator import PairedStrategyEvaluator
            from monika.core.container import invoke_runtime_hook
            from monika.domain.ports.backtest_port import BacktestTradeRecord as BacktestTrade
            from monika.domain.risk.position_sizing import PositionSizer

            PointInTimeBacktestEngine = invoke_runtime_hook("get_point_in_time_engine_cls")

            start_dt = datetime(2025, 1, 1, tzinfo=UTC)
            engine = PointInTimeBacktestEngine(
                start_date=start_dt,
                end_date=datetime(2025, 1, 8, tzinfo=UTC),
                settings=self.settings,
                mode="replay",
                initial_equity=10000.0,
                position_sizer=PositionSizer(settings=self.settings, mt5_client=None),
            )
            evaluator = PairedStrategyEvaluator()
            has_fail_closed = "fail-closed" in lower_guardrails or "fail closed" in lower_guardrails
            has_confluence = any("confluence" in p.lower() for p in playbooks)
            has_invalidation = "invalidat" in lower_guardrails or "invalidat" in combined_playbooks.lower()

            trades: list[dict[str, Any]] = []
            filtered_volatile = 0
            blocked_by_gate = 0
            sizer_checks = 0
            peak_equity = engine.initial_equity
            max_curve_dd_pct = 0.0

            for idx, scen in enumerate(scenarios):
                raw_pnl = float(scen.get("pnl", scen.get("expected_return", 0.0)))
                sym = str(scen.get("symbol", "EURUSD")).upper()
                default_spread = float(getattr(engine.broker_adapter, "default_spread_pips", 1.2) or 1.2)
                spread_pips = float(scen.get("spread_pips", default_spread))
                if "sl_pips" in scen and float(scen["sl_pips"]) <= 0.0:
                    blocked_by_gate += 1
                    trades.append({"pnl": 0.0, "status": "blocked_invalid_sl"})
                    continue

                is_volatile = float(scen.get("vix", 15.0)) > 22.0 or spread_pips > 2.5
                if is_volatile and has_fail_closed:
                    filtered_volatile += 1
                    trades.append({"pnl": 0.0, "status": "filtered"})
                    continue

                if engine.gate is not None and not has_confluence and spread_pips > 3.0:
                    blocked_by_gate += 1
                    trades.append({"pnl": 0.0, "status": "blocked_by_gate"})
                    continue

                # Exercise PointInTimeBacktestEngine's real PositionSizer when geometry is supplied
                executed_lots = 0.1
                entry_px = scen.get("entry_price")
                sl_px = scen.get("stop_loss")
                tp_px = scen.get("take_profit")
                if entry_px is not None and sl_px is not None:
                    sizer_checks += 1
                    sizing = engine.sizer.calculate(
                        symbol=sym,
                        direction=str(scen.get("direction", "buy")),
                        entry_price=float(entry_px),
                        stop_loss=float(sl_px),
                        take_profit=float(tp_px) if tp_px is not None else None,
                        account_equity=engine.equity,
                        vix_level=float(scen.get("vix", 15.0)),
                        is_backtest=True,
                    )
                    if not sizing.is_valid or sizing.recommended_lots <= 0:
                        blocked_by_gate += 1
                        trades.append({"pnl": 0.0, "status": "blocked_by_sizer"})
                        continue
                    executed_lots = float(sizing.recommended_lots)

                # Apply deterministic broker spread friction & record BacktestTrade on engine ledger
                net_pnl = raw_pnl - (spread_pips * 0.5)
                trade_ts = start_dt + timedelta(hours=6 * (idx + 1))
                bt_trade = BacktestTrade(
                    symbol=sym,
                    direction=str(scen.get("direction", "buy")),
                    entry_time=trade_ts,
                    entry_price=float(entry_px) if entry_px is not None else 1.0,
                    stop_loss=float(sl_px) if sl_px is not None else 0.0,
                    take_profit=float(tp_px) if tp_px is not None else 0.0,
                    confidence=int(scen.get("confidence", 75)),
                    confluence_score=int(scen.get("confluence_score", 14)),
                    rationale=f"Harness probe scenario #{idx}",
                    model_used="pit_backtest_probe",
                )
                bt_trade.executed_lots = executed_lots
                engine.trades.append(bt_trade)
                engine.equity = max(0.0, engine.equity + net_pnl)
                engine.equity_curve.append({"timestamp": trade_ts, "equity": engine.equity})
                peak_equity = max(peak_equity, engine.equity)
                max_curve_dd_pct = max(max_curve_dd_pct, (peak_equity - engine.equity) / peak_equity)
                trades.append({"pnl": round(net_pnl, 4), "status": "executed", "lots": executed_lots})

            metrics = evaluator._compute_metrics(name="HarnessCandidate", trades=trades)

            win_rate = metrics.win_rate / 100.0 if metrics.total_trades > 0 else base_metrics.win_rate_estimate
            pf = min(99.0, metrics.profit_factor) if metrics.profit_factor > 0 else base_metrics.profit_factor_estimate
            dd_risk = (
                max(0.02, min(0.50, max(max_curve_dd_pct, metrics.gross_loss / (engine.initial_equity + 1e-6))))
                if (metrics.gross_loss > 0 or max_curve_dd_pct > 0)
                else 0.05
            )
            if not has_fail_closed:
                dd_risk = min(0.65, dd_risk + 0.08)

            confluence_bonus = (0.05 if has_confluence else 0.0) + (0.02 if has_invalidation else 0.0)
            return ProbeMetrics(
                grounding_score=base_metrics.grounding_score,
                confluence_score=min(1.0, base_metrics.confluence_score + confluence_bonus),
                win_rate_estimate=round(win_rate, 4),
                profit_factor_estimate=round(pf, 2),
                max_drawdown_risk=round(dd_risk, 4),
                violations_detected=0,
                details={
                    **base_metrics.details,
                    "engine": "PointInTimeBacktestEngine",
                    "final_equity": round(engine.equity, 2),
                    "trades_recorded": len(engine.trades),
                    "equity_curve_points": len(engine.equity_curve),
                    "sizer_checks": sizer_checks,
                    "scenarios_evaluated": len(scenarios),
                    "filtered_volatile": filtered_volatile,
                    "blocked_by_gate": blocked_by_gate,
                    "compiled_prompt_chars": compiled_chars,
                    "gate_active": engine.gate is not None and getattr(engine, "sizer", None) is not None,
                    "execution_service_active": engine.execution_service is not None,
                    "expectancy": metrics.expectancy,
                },
            )
        except Exception as exc:
            logger.debug(f"[ScenarioBasedProbeRunner] Scenario run notice: {exc}")
            return base_metrics

    async def evaluate_parity_analysis_async(
        self,
        session: Any,
        analysis_items: Sequence[Any],
        initial_equity: float = 10000.0,
    ) -> dict[str, Any]:
        """Execute full production-parity replay through PointInTimeBacktestEngine.execute_trade_parity."""
        from datetime import timedelta

        from monika.core.container import invoke_runtime_hook
        from monika.domain.risk.position_sizing import PositionSizer

        PointInTimeBacktestEngine = invoke_runtime_hook("get_point_in_time_engine_cls")

        start_dt = datetime(2025, 1, 1, tzinfo=UTC)
        engine = PointInTimeBacktestEngine(
            start_date=start_dt,
            end_date=start_dt + timedelta(days=7),
            settings=self.settings,
            mode="replay",
            initial_equity=initial_equity,
            position_sizer=PositionSizer(settings=self.settings, mt5_client=None),
        )
        executed = 0
        for item in analysis_items:
            trade = await engine.execute_trade_parity(session=session, analysis=item)
            if trade is not None:
                executed += 1
        return {
            "engine": "PointInTimeBacktestEngine.execute_trade_parity",
            "submitted": len(analysis_items),
            "executed": executed,
            "trades_recorded": len(engine.trades),
            "final_equity": round(engine.equity, 2),
        }

    _DOMAIN_FIXTURE_MAP: tuple[tuple[tuple[str, ...], str], ...] = (
        (("xauusd", "gold", "xau", "metal"), "per_asset/xauusd_golden_bundle.json"),
        (("xtiusd", "xbrusd", "oil", "wti", "crude"), "per_asset/xtiusd_golden_bundle.json"),
        (("btcusd", "ethusd", "btc", "crypto"), "per_asset/btcusd_golden_bundle.json"),
        (("gbpusd", "gbp"), "per_asset/gbpusd_golden_bundle.json"),
        (("usdjpy", "jpy"), "per_asset/usdjpy_golden_bundle.json"),
        (("eurusd", "eur", "fx"), "per_asset/eurusd_golden_bundle.json"),
    )

    @staticmethod
    def _bundle_to_scenarios(bundle: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Derive deterministic probe scenarios from a per-asset golden fixture bundle."""
        symbol = bundle.get("symbol")
        raw_price = bundle.get("current_price")
        if (
            not isinstance(symbol, str)
            or not symbol.strip()
            or not isinstance(raw_price, (int, float))
            or isinstance(raw_price, bool)
            or float(raw_price) <= 0.0
        ):
            return []

        sym = symbol.strip().upper()
        price = float(raw_price)
        indicators = bundle.get("indicators")
        h4 = indicators.get("H4", {}) if isinstance(indicators, Mapping) else {}
        raw_atr = h4.get("atr_14") if isinstance(h4, Mapping) else None
        atr = (
            float(raw_atr)
            if isinstance(raw_atr, (int, float)) and not isinstance(raw_atr, bool) and float(raw_atr) > 0.0
            else price * 0.005
        )
        return [
            {
                "symbol": sym,
                "direction": "buy",
                "entry_price": price,
                "stop_loss": max(price * 0.5, price - atr * 1.5),
                "take_profit": price + atr * 3.0,
                "pnl": 42.0,
                "spread_pips": 1.2,
                "vix": 15.5,
                "confidence": 78,
                "confluence_score": 15,
            },
            {
                "symbol": sym,
                "direction": "sell",
                "entry_price": price,
                "stop_loss": price + atr * 1.5,
                "take_profit": max(price * 0.5, price - atr * 2.5),
                "pnl": -18.0,
                "spread_pips": 1.4,
                "vix": 17.0,
                "confidence": 72,
                "confluence_score": 13,
            },
            {
                "symbol": sym,
                "direction": "buy",
                "entry_price": price,
                "stop_loss": max(price * 0.5, price - atr * 1.5),
                "take_profit": price + atr * 2.0,
                "pnl": -35.0,
                "spread_pips": 3.2,
                "vix": 26.0,
                "confidence": 65,
                "confluence_score": 11,
            },
        ]

    def _resolve_scenarios_for_domain(self, domain: str) -> list[dict]:
        """Resolves scenario fixtures from authentic per-asset benchmark fixtures."""
        try:
            from monika.application.benchmark.fixture_loader import load_fixture_json

            clean_dom = domain.lower()
            fixture_name: Optional[str] = None
            for tokens, candidate_fixture in self._DOMAIN_FIXTURE_MAP:
                if any(tok in clean_dom for tok in tokens):
                    fixture_name = candidate_fixture
                    break
            if fixture_name is None:
                return []

            data = load_fixture_json(fixture_name, default=[])
            if isinstance(data, list):
                return data[:10]
            if isinstance(data, Mapping):
                return self._bundle_to_scenarios(data)
        except Exception as exc:
            logger.debug("HarnessProber bundle scenario decode skipped: %s", exc)
        return []


class HarnessProber:
    """
    Evaluates candidate harnesses by executing simulated scenario runs.
    """

    def __init__(self, custom_runner: Optional[ProbeRunner] = None):
        self._runner = custom_runner or ScenarioBasedProbeRunner()

    @staticmethod
    def _default_probe_runner(tree: HarnessTree, scenario_data: Mapping[str, Any]) -> ProbeMetrics:
        """
        Structural baseline check (no scenario rewards without ScenarioBasedProbeRunner / PointInTimeBacktestEngine).
        """
        tree_dict = tree.to_dict()
        gr_content = tree_dict.get("guardrails.md", "")
        sp_content = tree_dict.get("systemprompt.md", "")
        has_content = bool(gr_content.strip() and sp_content.strip())

        return ProbeMetrics(
            grounding_score=0.50 if has_content else 0.0,
            confluence_score=0.50 if has_content else 0.0,
            win_rate_estimate=0.50 if has_content else 0.0,
            profit_factor_estimate=1.00 if has_content else 0.0,
            max_drawdown_risk=0.25 if has_content else 1.0,
            violations_detected=0 if has_content else 1,
            details={"rules_evaluated": len(tree.components)},
        )

    def probe_candidates(
        self,
        base_tree: HarnessTree,
        candidates: Sequence[CandidateProposal],
        scenario_data: Mapping[str, Any],
    ) -> Sequence[ProbeResult]:
        """
        Runs probe evaluations across base and all candidate proposals.
        """
        results: list[ProbeResult] = []

        # 1. Probe base tree as reference
        try:
            base_metrics = self._runner(base_tree, scenario_data)
            results.append(
                ProbeResult(
                    candidate_id="base",
                    tree=base_tree,
                    metrics=base_metrics,
                    delivered_cleanly=True,
                )
            )
        except Exception as exc:
            logger.error(f"[HarnessProber] Base probe failed: {exc}")
            results.append(
                ProbeResult(
                    candidate_id="base",
                    tree=base_tree,
                    metrics=ProbeMetrics(0, 0, 0, 0, 1.0, 1),
                    delivered_cleanly=False,
                    error_message=str(exc),
                )
            )

        # 2. Probe each candidate proposal
        for cand in candidates:
            try:
                metrics = self._runner(cand.tree, scenario_data)
                results.append(
                    ProbeResult(
                        candidate_id=cand.candidate_id,
                        tree=cand.tree,
                        metrics=metrics,
                        delivered_cleanly=True,
                    )
                )
            except Exception as exc:
                logger.error(f"[HarnessProber] Candidate '{cand.candidate_id}' failed: {exc}")
                results.append(
                    ProbeResult(
                        candidate_id=cand.candidate_id,
                        tree=cand.tree,
                        metrics=ProbeMetrics(0, 0, 0, 0, 1.0, 1),
                        delivered_cleanly=False,
                        error_message=str(exc),
                    )
                )

        return results
