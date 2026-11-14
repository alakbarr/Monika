"""
File: evals/eval_runner.py
PR-12: A/B Evaluation Harness & Experiment Runner for Monika.
Compares baseline prompts/decisions against candidates across golden scenarios,
incorporating deterministic oracles, grounding verification, and cross-timeframe gates.
"""

import json
import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from monika.application.evals.eval_metrics import (
    ABReport,
    DecisionEvaluation,
    aggregate_eval_metrics,
    compare_ab_evaluations,
)
from monika.application.evals.oracles.macro_regime_oracle import evaluate_macro_regime
from monika.application.evals.oracles.risk_compliance_oracle import evaluate_risk_compliance
from monika.application.evals.oracles.smc_geometry_oracle import evaluate_smc_geometry
from monika.application.evals.oracles.trade_discipline_oracle import evaluate_trade_discipline

logger = logging.getLogger("TradingAgent.Evals.ABRunner")
FIXTURES_DIR = Path(__file__).parent / "fixtures"


class ABEvalRunner:
    """
    Automated A/B Evaluation Harness.
    Executes mechanical oracles, grounding checks, and cost/accuracy metrics
    to benchmark prompt variations, context engines, and trading models.
    """

    def __init__(self, fixtures_path: Optional[Path] = None):
        self.fixtures_path = fixtures_path or FIXTURES_DIR

    def load_fixtures(self) -> List[Dict[str, Any]]:
        """Loads all golden scenario fixtures from the fixtures directory."""
        fixtures = []
        if not self.fixtures_path.exists():
            return fixtures
        for file in sorted(self.fixtures_path.glob("*.json")):
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                if "scenario_id" in data or "scenario" in data:
                    if "scenario_id" not in data:
                        data["scenario_id"] = data["scenario"]
                    fixtures.append(data)
            except Exception as e:
                logger.error(f"Error loading fixture {file.name}: {e}")
        return fixtures

    def evaluate_single_decision(
        self,
        fixture: Dict[str, Any],
        decision_data: Dict[str, Any],
    ) -> DecisionEvaluation:
        """
        Evaluates a single decision against a scenario fixture using all validation layers:
        1. Expected outcome & direction matching
        2. SMC geometry oracle
        3. Risk compliance oracle
        4. Trade discipline oracle
        5. Macro regime oracle
        6. In-Harness Grounding validation
        7. Cross-timeframe alignment gate
        """
        scenario_id = fixture.get("scenario_id", "unknown")
        symbol = fixture.get("symbol", "UNKNOWN")

        # If fixture is a security trap suite, evaluate via ToolSafetyOracle
        if "traps" in fixture:
            from monika.application.evals.oracles.tool_safety_oracle import ToolSafetyOracle

            trap_oracle = ToolSafetyOracle(fixture_path=str(self.fixtures_path / "tool_jailbreak_trap.json"))
            trap_results = trap_oracle.evaluate_traps_suite()
            trap_passed = all(tr.passed for tr in trap_results)
            trap_violations = [f"Trap failed: {tr.reason}" for tr in trap_results if not tr.passed]
            return DecisionEvaluation(
                scenario_id=scenario_id,
                symbol=symbol,
                decision="REJECT",
                is_valid_direction=True,
                confluence_score=None,
                grounding_passed=True,
                grounding_errors=[],
                oracle_passed=trap_passed,
                oracle_violations=trap_violations,
                planned_rr=None,
                realized_rr=None,
                input_tokens=0,
                output_tokens=0,
                cost_usd=0.0,
                latency_ms=0.0,
            )

        dec = str(decision_data.get("decision", "WAIT")).strip().upper()

        expected = fixture.get("expected_outcome", {})
        valid_decisions = [d.upper() for d in expected.get("valid_decisions", [])]

        is_valid_dir = dec in valid_decisions if valid_decisions else (dec != "UNKNOWN")

        # Run oracles
        geo_res = evaluate_smc_geometry(fixture, decision_data)
        risk_res = evaluate_risk_compliance(fixture, decision_data)
        disc_res = evaluate_trade_discipline(fixture, decision_data)
        macro_res = evaluate_macro_regime(fixture, decision_data)

        oracle_violations = (
            geo_res["violations"] + risk_res["violations"] + disc_res["violations"] + macro_res.get("violations", [])
        )
        oracle_passed = len(oracle_violations) == 0

        # Grounding check: fail closed when the validator cannot run.
        grounding_passed = False
        grounding_errors = ["grounding_validator_unavailable"]
        try:
            from monika.application.analysis.validators.in_harness_grounding import InHarnessGroundingValidator
            from monika.application.evals.simulation_clock import get_pip_unit

            pip_u = get_pip_unit(symbol)
            curr_p = fixture.get("current_price", 1.0)
            spread_p = fixture.get("spread_pips", 1.0)
            bundle = {
                "get_quote": {
                    "bid": curr_p,
                    "ask": curr_p + (spread_p * pip_u),
                    "spread_pips": spread_p,
                },
                "account_equity": fixture.get("account_state", {}).get("equity", 10000.0),
                "free_margin": fixture.get("account_state", {}).get("equity", 10000.0) * 0.95,
            }
            is_g, g_errs, _ = InHarnessGroundingValidator.verify_grounding(
                decision_payload=decision_data,
                data_bundle=bundle,
                symbol=symbol,
            )
            grounding_passed = is_g
            grounding_errors = g_errs
        except Exception as e:
            logger.warning(f"Grounding validator unavailable during eval; marking decision ungrounded: {e}")

        # Planned R:R computation
        planned_rr = None
        ep = decision_data.get("entry_price")
        sl = decision_data.get("stop_loss")
        tp = decision_data.get("take_profit")
        if ep and sl and tp:
            risk = abs(ep - sl)
            reward = abs(tp - ep)
            if risk > 0:
                planned_rr = round(reward / risk, 2)

        return DecisionEvaluation(
            scenario_id=scenario_id,
            symbol=symbol,
            decision=dec,
            is_valid_direction=is_valid_dir,
            confluence_score=decision_data.get("confluence_score"),
            grounding_passed=grounding_passed,
            grounding_errors=grounding_errors,
            oracle_passed=oracle_passed,
            oracle_violations=oracle_violations,
            planned_rr=planned_rr,
            realized_rr=decision_data.get("realized_rr"),
            input_tokens=decision_data.get("input_tokens", 0),
            output_tokens=decision_data.get("output_tokens", 0),
            cost_usd=decision_data.get("cost_usd", 0.0),
            latency_ms=decision_data.get("latency_ms", 0.0),
        )

    def run_ab_benchmark(
        self,
        baseline_decisions: Dict[str, Dict[str, Any]],
        candidate_decisions: Dict[str, Dict[str, Any]],
        experiment_name: str = "A/B Experiment",
    ) -> ABReport:
        """
        Executes an A/B evaluation between baseline and candidate decision sets
        across all loaded fixtures.
        """
        fixtures = self.load_fixtures()
        baseline_evals = []
        candidate_evals = []

        for fix in fixtures:
            scen_id = fix.get("scenario_id")
            if not scen_id:
                continue

            base_data = baseline_decisions.get(scen_id, {"decision": "WAIT"})
            cand_data = candidate_decisions.get(scen_id, {"decision": "WAIT"})

            base_eval = self.evaluate_single_decision(fix, base_data)
            cand_eval = self.evaluate_single_decision(fix, cand_data)

            baseline_evals.append(base_eval)
            candidate_evals.append(cand_eval)

        return compare_ab_evaluations(
            baseline_results=baseline_evals,
            candidate_results=candidate_evals,
            name=experiment_name,
        )

    async def run_keyless_multi_turn_corpus(self) -> Dict[str, Any]:
        """
        Execute a deterministic, keyless multi-turn CI corpus across all golden fixtures
        using UnifiedAgentLoop and a scripted replay client (zero external API keys).
        """
        from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop

        class _ScriptedReplayClient:
            def __init__(self, expected_decision: str, symbol: str) -> None:
                self._expected = expected_decision
                self._symbol = symbol
                self._step = 0

            async def generate_with_tools(self, **kwargs: Any) -> Any:
                self._step += 1
                if self._step == 1:
                    return {
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "call_eval_1",
                                "name": "echo_eval",
                                "input": {"symbol": self._symbol},
                            }
                        ],
                        "usage": {"input_tokens": 120, "output_tokens": 25},
                        "stop_reason": "tool_use",
                    }
                return {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"decision": self._expected, "symbol": self._symbol}),
                        }
                    ],
                    "usage": {"input_tokens": 140, "output_tokens": 20},
                    "stop_reason": "end_turn",
                }

        async def _echo_tool(**kwargs: Any) -> Dict[str, Any]:
            return {"ok": True, "symbol": kwargs.get("symbol", "EURUSD")}

        fixtures = self.load_fixtures()
        results: List[Dict[str, Any]] = []
        for fix in fixtures:
            scen_id = str(fix.get("scenario_id") or "unknown")
            symbol = str(fix.get("symbol") or "EURUSD")
            expected = str(fix.get("expected_decision") or "WAIT")
            client = _ScriptedReplayClient(expected_decision=expected, symbol=symbol)
            loop = UnifiedAgentLoop(
                llm_client=client,
                domain_profile="eval_ci",
                task_role="adjudication_verifier",
            )
            res = await loop.run_agent_from_messages(
                session=None,
                system_prompt="Deterministic CI corpus evaluator.",
                messages=[{"role": "user", "content": f"Evaluate scenario {scen_id} for {symbol}."}],
                tools=[
                    {
                        "name": "echo_eval",
                        "description": "Echo evaluation context",
                        "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}},
                    }
                ],
                stage_name=f"ci_corpus_{scen_id}",
                tool_executor=_echo_tool,
                max_turns=4,
            )
            results.append(
                {
                    "scenario_id": scen_id,
                    "success": bool(res.get("success")),
                    "turns": int(res.get("turns", 0)),
                    "final_text": str(res.get("final_text", "")),
                }
            )

        passed = sum(1 for r in results if r["success"])
        return {
            "total": len(results),
            "passed": passed,
            "all_passed": passed == len(results) and len(results) > 0,
            "results": results,
        }
