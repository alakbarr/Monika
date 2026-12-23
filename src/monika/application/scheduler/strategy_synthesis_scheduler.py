"""
Autonomous LLM Strategy Code Synthesis Scheduler.

Synthesizes new EdgeStrategy subclasses using LLM reasoning, compiles and validates them
in a backtesting sandbox, and registers qualified candidates meeting institutional quant
thresholds (Sharpe > 1.5, Max Drawdown < 10%).
"""

import asyncio
from collections.abc import Mapping, Sequence
import inspect
import json
import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncContextManager, Dict, List, Optional, Type

from monika.application.analysis.strategies.base_strategy import EdgeStrategy
from monika.application.analysis.strategies.hypothesis_registry import HypothesisRegistry, HypothesisStatus
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.scheduler import _strategy_code_sanitizer, _strategy_sandbox, synthesis_validator
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.domain.ports.scheduler_research_store_port import SchedulerResearchStorePort

logger = logging.getLogger("TradingAgent.StrategySynthesisScheduler")


def _research_store() -> SchedulerResearchStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_research_store", SchedulerResearchStorePort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerResearchStorePort."""
    return _research_store().open_tx(read_only=read_only)


@dataclass
class SynthesizedStrategyCandidate:
    """Metadata and backtest performance for a synthesized strategy candidate."""

    strategy_id: str
    class_name: str
    symbol: str
    python_code: str
    sharpe_ratio: float
    max_drawdown_pct: float
    win_rate_pct: float
    total_trades: int
    status: str = "QUALIFIED"
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    file_path: Optional[str] = None
    derived_from: Optional[str] = None
    generation: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class HistoricalSliceSession:
    """Proxy AsyncSession for sandbox backtesting that guarantees zero-lookahead bias."""

    def __init__(self, candle_slice: list):
        self._slice = list(candle_slice)

    async def execute(self, stmt, *args, **kwargs):
        class _SliceScalarResult:
            def __init__(self, data):
                self._data = data

            def scalars(self):
                return self

            def all(self):
                return list(reversed(self._data))

            def scalar_one_or_none(self):
                return self._data[-1] if self._data else None

            def first(self):
                return self._data[-1] if self._data else None

        return _SliceScalarResult(self._slice)

    async def commit(self):
        pass

    async def rollback(self):
        pass


class _LazyRuntimeStrategiesDir:
    """Resolve runtime strategies directory dynamically on first attribute access unless set per-instance."""

    def __get__(self, instance: Any, owner: Any = None) -> Path:
        if instance is not None and "_synthesized_dir" in instance.__dict__:
            return instance.__dict__["_synthesized_dir"]
        from monika.core.paths import get_runtime_strategies_dir

        return get_runtime_strategies_dir()

    def __set__(self, instance: Any, value: Path) -> None:
        instance.__dict__["_synthesized_dir"] = value


class StrategySynthesisScheduler:
    """
    Autonomous scheduler that synthesizes novel EdgeStrategy code,
    verifies it in a backtesting sandbox, and promotes passing strategies
    into the active StrategyRegistry.
    """

    SYNTHESIZED_DIR: Any = _LazyRuntimeStrategiesDir()

    def __init__(
        self,
        settings: dict,
        interval_hours: float = 48.0,
        min_sharpe: float = 1.5,
        max_drawdown_pct: float = 10.0,
        min_trades: int = 25,
        target_symbols: Optional[List[str]] = None,
        recovery_event: Optional[asyncio.Event] = None,
        notifier: Optional[Any] = None,
        edge_strategy_runner: Optional[Any] = None,
    ):
        self.settings = settings
        cfg = settings.get("strategy_synthesis", {}) if isinstance(settings, dict) else {}
        self.enabled = bool(cfg.get("enabled", True))
        self.interval_hours = float(cfg.get("interval_hours", interval_hours))
        self.min_sharpe = float(cfg.get("min_sharpe", min_sharpe))
        self.max_drawdown_pct = float(cfg.get("max_drawdown_pct", max_drawdown_pct))
        self.min_trades = int(cfg.get("min_trades", min_trades))
        self.target_symbols = target_symbols or cfg.get(
            "target_symbols", settings.get("trading", {}).get("asset_universe", ["EURUSD", "BTCUSD", "XAUUSD"])
        )
        self.walk_forward_enabled = bool(cfg.get("walk_forward_enabled", True))
        self.min_walk_forward_sharpe = float(cfg.get("min_walk_forward_sharpe", 1.0))
        self.min_walk_forward_efficiency = float(cfg.get("min_walk_forward_efficiency", 0.55))
        self.recovery_event = recovery_event
        self.notifier = notifier
        self.edge_strategy_runner = edge_strategy_runner
        self._running = False
        self._stop_event = asyncio.Event()
        self.candidates: List[SynthesizedStrategyCandidate] = []
        self.hypothesis_registry = HypothesisRegistry()
        from monika.application.analysis.strategies.catalog_store import StrategyCatalogStore

        self.catalog_store = StrategyCatalogStore()
        from monika.core.paths import get_runtime_strategies_dir

        self._synthesized_dir = get_runtime_strategies_dir()
        self._synthesized_dir.mkdir(parents=True, exist_ok=True)

    ALLOWED_MODULE_ROOTS = synthesis_validator.ALLOWED_MODULE_ROOTS
    ALLOWED_DUNDER_ATTRS = synthesis_validator.ALLOWED_DUNDER_ATTRS
    ALLOWED_DUNDER_NAMES = synthesis_validator.ALLOWED_DUNDER_NAMES
    DISALLOWED_CALL_NAMES = synthesis_validator.DISALLOWED_CALL_NAMES
    DISALLOWED_CALL_ATTRS = synthesis_validator.DISALLOWED_CALL_ATTRS

    @staticmethod
    def validate_code_safety(code_str: str) -> bool:
        """AST code safety validation delegated to synthesis_validator."""
        return synthesis_validator.validate_code_safety(code_str)

    @staticmethod
    def validate_code_safety_detailed(code_str: str) -> tuple[bool, str]:
        """Detailed AST code safety validation delegated to synthesis_validator."""
        return synthesis_validator.validate_code_safety_detailed(code_str)

    @staticmethod
    def _lint_check_code(code_str: str) -> tuple[bool, str]:
        """Code lint check delegated to synthesis_validator."""
        return synthesis_validator.lint_check_code(code_str)

    @staticmethod
    def sanitize_strategy_code(code_str: str) -> str:
        """Code sanitization and AST repair delegated to synthesis_validator."""
        return synthesis_validator.sanitize_strategy_code(code_str)

    @staticmethod
    def _repair_invalid_replace_calls(code_str: str) -> str:
        """Repair invalid replace calls delegated to synthesis_validator."""
        return synthesis_validator.repair_invalid_replace_calls(code_str)

    @staticmethod
    def _repair_unclosed_delimiters(code_str: str) -> str:
        """Repair unclosed delimiters delegated to synthesis_validator."""
        return synthesis_validator.repair_unclosed_delimiters(code_str)

    @staticmethod
    def _reindent_unindented_methods(code_str: str) -> str:
        """Repair unindented methods delegated to synthesis_validator."""
        return synthesis_validator.reindent_unindented_methods(code_str)

    @staticmethod
    def _repair_unclosed_try_blocks(code_str: str) -> str:
        """Repair unclosed try blocks delegated to synthesis_validator."""
        return synthesis_validator.repair_unclosed_try_blocks(code_str)

    @staticmethod
    def _extract_code_from_response(content: str, class_name: str) -> str:
        """Extract strategy Python code from LLM markdown fence response."""
        return _strategy_code_sanitizer.extract_code_from_response(content, class_name)

    def compile_strategy_class_detailed(
        self, code_str: str, class_name: str
    ) -> tuple[Optional[Type[EdgeStrategy]], str]:
        """Compiles sanitized code in a restricted namespace and retrieves the EdgeStrategy subclass."""
        return _strategy_sandbox.compile_strategy_class_detailed(self, code_str, class_name)

    def compile_strategy_class(self, code_str: str, class_name: str) -> Optional[Type[EdgeStrategy]]:
        """Compiles sanitized code in a restricted namespace and retrieves the EdgeStrategy subclass."""
        strat_cls, _ = self.compile_strategy_class_detailed(code_str, class_name)
        return strat_cls

    def run_backtest_sandbox(
        self,
        strategy_cls: Type[EdgeStrategy],
        symbol: str,
        simulated_returns: Optional[List[float]] = None,
        window_days: Optional[float] = None,
    ) -> Dict[str, float]:
        """Tests the strategy in an institutional backtest sandbox."""
        return _strategy_sandbox.run_backtest_sandbox(
            self,
            strategy_cls,
            symbol,
            simulated_returns=simulated_returns,
            window_days=window_days,
        )

    async def run_historical_simulation(
        self,
        strategy_cls: Type[EdgeStrategy],
        symbol: str,
        lookback_candles: int = 1500,
        min_candles: int = 60,
    ) -> List[float]:
        """Simulates candidate EdgeStrategy bar-by-bar across real historical PriceOHLCV candles."""
        return await _strategy_sandbox.run_historical_simulation(
            self,
            strategy_cls,
            symbol,
            lookback_candles=lookback_candles,
            min_candles=min_candles,
        )

    def run_walk_forward_validation(
        self,
        strategy_cls: Type[EdgeStrategy],
        symbol: str,
        returns: Optional[List[float]] = None,
        split_ratio: float = 0.60,
    ) -> Dict[str, Any]:
        """Institutional Walk-Forward Validation splitting returns into IS (60%) and OOS (40%)."""
        return _strategy_sandbox.run_walk_forward_validation(
            self,
            strategy_cls,
            symbol,
            returns=returns,
            split_ratio=split_ratio,
        )

    async def synthesize_parametric_blueprint(
        self,
        *,
        objective: str,
        basket_hint: str,
        portfolio_gap_brief: str,
        failure_memory: Sequence[str] = (),
        grounded_factors: Sequence[Mapping[str, Any]] = (),
    ) -> Optional[Any]:
        """V5.1 Hypothesis-First Factor-DSL synthesis with native response_schema + Atomic-Noul D2 Skeptic + 1-shot pivot."""
        from monika.application.analysis.strategies.discovery_prompts import (
            QUANT_DISCOVERY_SYSTEM_PROMPT_V51,
            build_discovery_pre_backtest_questions,
            build_discovery_user_prompt,
            evaluate_atomic_discovery_verdict,
            format_grounded_manifest_lines,
        )
        from monika.core.container import resolve_port
        from monika.core.primitives.decision_primitives import extract_binary_prob
        from monika.domain.ports.runtime_ports import resolve_native_decision_client
        from monika.domain.strategies.parametric_blueprint import (
            BLUEPRINT_RESPONSE_SCHEMA,
            ParametricStrategyBlueprint,
        )

        client = resolve_port("model_provider_port", ModelProviderGatewayPort).resolve_client_for_role(
            "strategy_discovery", self.settings
        )
        if client is None:
            return None
        d2_client = resolve_native_decision_client(
            settings=self.settings,
            gateway_role="decision_trigger_validator",
            task_role="decision_trigger_validator",
        )
        manifest_lines = format_grounded_manifest_lines(grounded_factors)
        valid_names = {str(f.get("name")) for f in grounded_factors}
        ledger_snap = self.catalog_store.snapshot().get("ledgers", {})
        pivot_feedback: Optional[str] = None

        for attempt in range(2):
            user_prompt = build_discovery_user_prompt(
                objective=objective,
                basket_hint=basket_hint,
                portfolio_gap_brief=portfolio_gap_brief,
                trial_ledger_status=str(ledger_snap),
                failure_memory=failure_memory,
                grounded_manifest_lines=manifest_lines,
                pivot_feedback=pivot_feedback,
            )
            raw = await client.generate(
                user_prompt,
                system_prompt=QUANT_DISCOVERY_SYSTEM_PROMPT_V51,
                temperature=0.25 if attempt == 0 else 0.35,
                max_tokens=2400,
                response_schema=BLUEPRINT_RESPONSE_SCHEMA,
            )
            try:
                parsed = json.loads(str(raw or "").strip())
                bp = ParametricStrategyBlueprint.model_validate(parsed)
            except Exception as exc:
                pivot_feedback = f"Schema validation error: {exc}"
                continue
            if valid_names and any(r.factor_name not in valid_names for r in bp.entry_rules):
                pivot_feedback = "Hallucinated factor_name not in [GROUNDED_ALPHA_ZOO_MANIFEST]."
                continue
            if d2_client is None:
                return bp
            d2_res = await d2_client.classify_json(
                prompt="",
                state={"portfolio_gap": portfolio_gap_brief, "blueprint": bp.model_dump()},
                decision_questions=build_discovery_pre_backtest_questions(),
                task_role="decision_trigger_validator",
            )
            if not isinstance(d2_res, Mapping):
                return bp
            p_m = extract_binary_prob(d2_res, "has_coherent_economic_mechanism") or 0.0
            p_d = extract_binary_prob(d2_res, "is_duplicate_of_core_or_rejected") or 0.0
            p_r = extract_binary_prob(d2_res, "regime_spec_is_honest_and_selective") or 0.0
            verdict = evaluate_atomic_discovery_verdict(p_mechanism=p_m, p_duplicate=p_d, p_regime_honest=p_r)
            if verdict == "APPROVE_FOR_BACKTEST":
                return bp
            pivot_feedback = (
                f"D2 Skeptic verdict={verdict} (mech={p_m:.2f}, dup={p_d:.2f}, reg={p_r:.2f}). Pivot structurally."
            )
        return None

    async def synthesize_code(self, symbol: str, concept: str) -> Optional[tuple[str, str, str]]:
        """Synthesizes code for a new EdgeStrategy subclass. Returns (strategy_id, class_name, code_str)."""
        raw_id = f"alpha_{symbol.lower()}_{uuid.uuid4().hex[:6]}"
        class_name = f"SynthesizedStrategy_{raw_id.replace('-', '_')}"

        market_context_str = ""
        try:
            from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime
            from monika.application.backtest.outcome_evaluator import ASSET_FRICTION_PROFILE

            fprofile = ASSET_FRICTION_PROFILE.get(symbol, {"spread_pips": 2.0, "pip_value": 1.0})
            async with get_session() as mkt_session:
                reg_info = await classify_market_regime(mkt_session, symbol, self.settings)
                market_context_str = (
                    f"Asset Real-World Context:\n"
                    f"- Current Market Regime: {reg_info.get('regime', 'UNKNOWN')} "
                    f"(ADX: {reg_info.get('adx', 0):.1f}, Volatility: {reg_info.get('volatility_regime', 'NORMAL')})\n"
                    f"- Friction Profile: Typical Spread={fprofile.get('spread_pips', 2.0)} pips.\n"
                )
        except Exception as mkt_err:
            logger.debug(f"[StrategySynthesis] Market context lookup non-fatal: {mkt_err}")

        code = None
        try:
            from monika.core.container import resolve_port

            client = resolve_port("model_provider_port", ModelProviderGatewayPort).resolve_client_for_role(
                "strategy_discovery", self.settings
            )
            current_prompt = _strategy_code_sanitizer.build_synthesis_prompt(
                symbol, class_name, raw_id, concept, market_context_str
            )
            for attempt in range(2):
                response = None
                create_msg = getattr(client, "create_message", None)
                if hasattr(client, "generate") and callable(getattr(client, "generate")):
                    response = await client.generate(current_prompt)
                elif hasattr(client, "generate_content") and callable(getattr(client, "generate_content")):
                    response = await client.generate_content(
                        system_prompt="You are an elite quantitative trading strategy engineer.",
                        user_message=current_prompt,
                    )
                elif callable(create_msg):
                    res = create_msg(messages=[{"role": "user", "content": current_prompt}])
                    response = await res if inspect.isawaitable(res) else res

                if not response:
                    break

                content = getattr(response, "content", str(response))
                raw_extracted = self._extract_code_from_response(content, class_name)

                sanitized = self.sanitize_strategy_code(raw_extracted)
                is_safe, safety_err = await asyncio.to_thread(self.validate_code_safety_detailed, sanitized)
                if not is_safe:
                    logger.info(
                        f"[StrategySynthesis] Code validation check failed on attempt {attempt + 1} for {symbol}: {safety_err}. Prompting repair."
                    )
                    current_prompt = (
                        f"Your previous code failed code validation: {safety_err}\n"
                        f"STRICT INSTRUCTIONS:\n"
                        f"1. Fix any syntax errors, unclosed delimiters, or incomplete statements.\n"
                        f"2. Ensure class {class_name}(EdgeStrategy) defines 'async def evaluate(self, session: AsyncSession, symbol: str, settings: Dict[str, Any]) -> EdgeSignal:' directly inside the class body.\n"
                        f"3. Only use allowed modules: math, numpy, pandas, datetime, sqlalchemy, logging, decimal.\n"
                        f"Please rewrite the complete strategy class {class_name}:\n```python\n{sanitized}\n```"
                    )
                    continue

                strat_cls, compile_err = await asyncio.to_thread(
                    self.compile_strategy_class_detailed, sanitized, class_name
                )
                if strat_cls is None:
                    logger.info(
                        f"[StrategySynthesis] Compilation failed on attempt {attempt + 1} for {symbol}: {compile_err}. Prompting repair."
                    )
                    current_prompt = (
                        f"Your previous code failed compilation: {compile_err}\n"
                        f"STRICT INSTRUCTIONS:\n"
                        f"1. The strategy class '{class_name}' MUST inherit from EdgeStrategy.\n"
                        f"2. You MUST define 'async def evaluate(self, session: AsyncSession, symbol: str, settings: Dict[str, Any]) -> EdgeSignal:' directly inside the class.\n"
                        f"3. Every variable referenced in calculations must be explicitly defined beforehand.\n"
                        f"Please fix and provide the complete strategy class {class_name}:\n```python\n{sanitized}\n```"
                    )
                    continue

                try:
                    test_inst = strat_cls(self.settings)
                    if test_inst is not None:
                        mock_candles = _research_store().build_canary_candles(symbol, timeframe="H1", count=120)
                        canary_session: Any = HistoricalSliceSession(mock_candles)
                        canary_sig = await asyncio.wait_for(
                            test_inst.evaluate(canary_session, symbol, self.settings),
                            timeout=5.0,
                        )
                        if canary_sig and (
                            "error" in getattr(canary_sig, "tags", [])
                            or "evaluation_error" in getattr(canary_sig, "tags", [])
                        ):
                            raise RuntimeError(f"evaluate() produced error signal: {canary_sig.rationale}")

                        code = sanitized
                        logger.info(
                            f"[StrategySynthesis] Successfully synthesized viable strategy '{class_name}' on attempt {attempt + 1}."
                        )
                        break
                except Exception as canary_err:
                    logger.info(f"[StrategySynthesis] Canary error on attempt {attempt + 1} for {symbol}: {canary_err}")
                    current_prompt = (
                        f"Your strategy encountered a runtime error during validation: {canary_err}.\n"
                        f"Please fix the initialization, attribute assignments, or evaluate() indicator calculation logic in {class_name}:\n```python\n{sanitized}\n```"
                    )
        except Exception as e:
            logger.debug(f"[StrategySynthesis] LLM synthesis non-fatal fallback: {e}")

        if not code:
            logger.info(
                f"[StrategySynthesis] LLM did not generate viable strategy code for {symbol} ({concept}). "
                f"Skipping candidate — no fallback stub generated."
            )
            return None

        return raw_id, class_name, code

    async def evaluate_and_register_candidate(
        self,
        strategy_id: str,
        class_name: str,
        code_str: str,
        symbol: str,
        simulated_returns: Optional[List[float]] = None,
        concept: Optional[str] = None,
        derived_from: Optional[str] = None,
        generation: int = 0,
    ) -> Optional[SynthesizedStrategyCandidate]:
        """
        Compiles the candidate, runs sandbox backtest, and if Sharpe > 1.5 and Max DD < 10%,
        registers into StrategyRegistry and saves to disk / DB SystemConfig.
        """
        thesis = concept or f"Synthesized strategy {strategy_id} on {symbol}"
        hyp = self.hypothesis_registry.register(
            thesis=thesis,
            signal_definition=f"{class_name} generated for {symbol}",
            target_universe=[symbol],
            timeframe="H1",
            derived_from=derived_from,
            generation=generation,
        )
        self.hypothesis_registry.update_status(hyp.hypothesis_id, HypothesisStatus.TESTING)

        code_str = self.sanitize_strategy_code(code_str)
        strat_cls = await asyncio.to_thread(self.compile_strategy_class, code_str, class_name)
        if not strat_cls:
            self.hypothesis_registry.update_status(
                hyp.hypothesis_id,
                HypothesisStatus.REJECTED,
                invalidation_notes="Failed code compilation or syntax validation",
            )
            return None

        if not await _strategy_sandbox.verify_candidate_canary(self, strat_cls, class_name, symbol, hyp.hypothesis_id):
            return None

        if simulated_returns is not None:
            self._last_simulation_window_days = None
            returns = list(simulated_returns)
        else:
            returns = await self.run_historical_simulation(strat_cls, symbol)

        metrics = self.run_backtest_sandbox(
            strat_cls,
            symbol,
            simulated_returns=returns,
            window_days=getattr(self, "_last_simulation_window_days", None),
        )
        sharpe = metrics["sharpe"]
        max_dd = metrics["max_drawdown_pct"]
        trades = int(metrics["trades"])
        win_rate = metrics["win_rate_pct"]

        meets_criteria = sharpe >= self.min_sharpe and max_dd <= self.max_drawdown_pct and trades >= self.min_trades

        logger.info(
            f"[StrategySynthesis] Candidate '{strategy_id}' on {symbol}: "
            f"Sharpe={sharpe:.2f} (min {self.min_sharpe}), MaxDD={max_dd:.1f}% (max {self.max_drawdown_pct}%), "
            f"Trades={trades} -> {'QUALIFIED' if meets_criteria else 'REJECTED'}"
        )

        if not meets_criteria:
            self.hypothesis_registry.update_status(
                hyp.hypothesis_id,
                HypothesisStatus.REJECTED,
                invalidation_notes=(
                    f"Threshold failure: Sharpe={sharpe:.2f} (min {self.min_sharpe}), "
                    f"MaxDD={max_dd:.1f}% (max {self.max_drawdown_pct}%), "
                    f"Trades={trades} (min {self.min_trades})"
                ),
                metrics={"sharpe": sharpe, "max_drawdown_pct": max_dd, "trades": trades, "win_rate": win_rate},
            )
            return None

        if self.walk_forward_enabled:
            if not await _strategy_sandbox.run_walk_forward_gate(
                self, strat_cls, strategy_id, symbol, returns, simulated_returns, hyp.hypothesis_id
            ):
                return None

        file_path = self.SYNTHESIZED_DIR / f"{strategy_id}.py"
        if not await _strategy_code_sanitizer.format_and_write_strategy_code(self, strategy_id, code_str, file_path):
            return None

        self.hypothesis_registry.update_status(
            hyp.hypothesis_id,
            HypothesisStatus.INCUBATING,
            metrics={
                "sharpe": sharpe,
                "max_drawdown_pct": max_dd,
                "win_rate": win_rate,
                "trades": trades,
                "strategy_id": strategy_id,
            },
        )
        try:
            async with get_session() as decay_sess:
                from monika.application.analysis.strategies.decay_monitor import get_strategy_decay_monitor

                decay_mon = get_strategy_decay_monitor()
                decay_mon.register_incubating_strategy(strategy_id, is_paper=True)
                await decay_mon.save_to_db(decay_sess)
        except Exception as dm_err:
            logger.warning(f"[StrategySynthesis] DecayMonitor pre-registration note for {strategy_id}: {dm_err}")

        try:
            StrategyRegistry.register(strat_cls, overwrite=True)
            logger.info(f"[StrategySynthesis] Promoted and registered strategy: {strategy_id}")
            if self.edge_strategy_runner and hasattr(self.edge_strategy_runner, "hot_reload_strategy"):
                self.edge_strategy_runner.hot_reload_strategy(strategy_id, {})
                logger.info(f"[StrategySynthesis] Hot-reloaded strategy '{strategy_id}' into EdgeStrategyRunner")
        except Exception as e:
            logger.warning(f"[StrategySynthesis] Registry registration error: {e}")

        candidate = SynthesizedStrategyCandidate(
            strategy_id=strategy_id,
            class_name=class_name,
            symbol=symbol,
            python_code=code_str,
            sharpe_ratio=sharpe,
            max_drawdown_pct=max_dd,
            win_rate_pct=win_rate,
            total_trades=trades,
            status="REGISTERED",
            file_path=str(file_path),
            derived_from=derived_from,
            generation=generation,
        )
        self.candidates.append(candidate)
        if len(self.candidates) > 100:
            self.candidates = self.candidates[-50:]

        await self._persist_candidate(candidate)

        return candidate

    async def _persist_candidate(self, candidate: SynthesizedStrategyCandidate) -> None:
        """Persists synthesized candidate into DB SystemConfig and ActivityLog."""
        await _strategy_sandbox.persist_candidate(self, candidate)

    async def run_synthesis_cycle(self) -> List[SynthesizedStrategyCandidate]:
        """Runs one synthesis cycle across target symbols."""
        from monika.application.scheduler.alpha_discovery_scheduler import get_research_compute_lock

        async with get_research_compute_lock():
            logger.info("[StrategySynthesis] Starting autonomous strategy synthesis cycle...")
            new_promoted = []

            cfg_concepts = self.settings.get("strategy_synthesis", {}).get("concepts")
            concepts = (
                cfg_concepts
                if isinstance(cfg_concepts, list) and cfg_concepts
                else [
                    "Mean reversion on ATR exhaustion",
                    "Multi-timeframe liquidity sweep displacement",
                    "Volume-weighted dynamic Donchian expansion",
                    "Momentum pullback with volatility band compression",
                    "Order flow imbalance structural break",
                ]
            )

            active_concepts: list[str] = []
            for concept in concepts:
                is_dup, dup_reason = self.hypothesis_registry.is_duplicate_or_rejected(concept)
                if is_dup:
                    logger.info(
                        f"[StrategySynthesis] Concept skipped across {len(self.target_symbols)} symbols "
                        f"(duplicate/rejected): {dup_reason}"
                    )
                    continue
                active_concepts.append(concept)

            for sym in self.target_symbols:
                for concept in active_concepts:
                    try:
                        res = await self.synthesize_code(sym, concept)
                        if not res:
                            continue
                        strat_id, class_name, code = res
                        cand = await self.evaluate_and_register_candidate(
                            strat_id, class_name, code, sym, concept=concept
                        )
                        if cand:
                            new_promoted.append(cand)
                    except Exception as e:
                        logger.warning(f"[StrategySynthesis] Synthesis step failed for {sym}: {e}")

            logger.info(f"[StrategySynthesis] Cycle complete. {len(new_promoted)} new strategies registered.")
            from monika.application.services.agent_room_service import AgentRoomService

            await AgentRoomService.emit_domain_report_safe(
                group_id="strategy_discovery",
                agent_role="strategy_discovery",
                title="Strategy Synthesis Cycle",
                summary=f"promoted={len(new_promoted)} symbols={len(self.target_symbols)}",
                status="completed",
            )
            return new_promoted

    async def start(self) -> None:
        """Main autonomous scheduler loop."""
        if not self.enabled:
            logger.info("StrategySynthesisScheduler is disabled via configuration.")
            return
        self._running = True
        logger.info(f"StrategySynthesisScheduler started (interval: {self.interval_hours}h)")

        if self.recovery_event:
            try:
                await asyncio.wait_for(self.recovery_event.wait(), timeout=120.0)
                logger.info("StrategySynthesisScheduler: Recovery complete, ready to operate.")
            except asyncio.TimeoutError:
                logger.debug("StrategySynthesisScheduler: Recovery wait timed out (120s), proceeding.")

        startup_delay = (
            float(self.settings.get("strategy_synthesis", {}).get("startup_delay_seconds", 600.0))
            if isinstance(self.settings, dict)
            else 600.0
        )
        if startup_delay > 0:
            logger.info(f"StrategySynthesisScheduler: Waiting {startup_delay:.0f}s before first synthesis cycle...")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=startup_delay)
                return
            except asyncio.TimeoutError:
                logger.debug("StrategySynthesisScheduler initial delay %ss elapsed.", startup_delay)
            except asyncio.CancelledError:
                return

        while self._running:
            try:
                await self.run_synthesis_cycle()
            except Exception as e:
                logger.error(f"StrategySynthesisScheduler cycle error: {e}", exc_info=True)

            sleep_seconds = self.interval_hours * 3600
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_seconds)
                break
            except asyncio.TimeoutError:
                logger.debug("StrategySynthesisScheduler %ss sleep elapsed.", sleep_seconds)
            except asyncio.CancelledError:
                break

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        logger.info("StrategySynthesisScheduler stopped.")
