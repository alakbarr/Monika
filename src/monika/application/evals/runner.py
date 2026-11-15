# ==============================================================================
# File: evals/runner.py
# Description: Automated Offline Evaluation Runner & Mechanical Scoring Engine
# ==============================================================================

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from monika.application.evals.oracles.macro_regime_oracle import evaluate_macro_regime
from monika.application.evals.oracles.risk_compliance_oracle import evaluate_risk_compliance
from monika.application.evals.oracles.smc_geometry_oracle import evaluate_smc_geometry
from monika.application.evals.oracles.trade_discipline_oracle import evaluate_trade_discipline

logger = logging.getLogger("TradingAgent.Evals.Runner")

FIXTURES_DIR = Path(__file__).parent / "fixtures"


class OfflineEvalRunner:
    """
    Zero-LLM cost mechanical evaluation engine.
    Validates trading decisions and harness proposals against frozen market ground truth.
    """

    def __init__(self, fixtures_path: Optional[Path] = None):
        self.fixtures_path = fixtures_path or FIXTURES_DIR

    def load_all_fixtures(self) -> List[Dict[str, Any]]:
        """Loads all golden scenario fixtures from disk."""
        fixtures = []
        if not self.fixtures_path.exists():
            return fixtures
        for json_file in sorted(self.fixtures_path.glob("*.json")):
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                if "scenario_id" in data or "scenario" in data:
                    if "scenario_id" not in data:
                        data["scenario_id"] = data["scenario"]
                    fixtures.append(data)
            except Exception as e:
                logger.error(f"Failed to load fixture {json_file.name}: {e}")
        return fixtures

    def evaluate_decision(self, fixture: Dict[str, Any], decision_data: Dict[str, Any]) -> Dict[str, Any]:
        """Runs all deterministic oracles against a single decision for a given fixture."""
        geo_result = evaluate_smc_geometry(fixture, decision_data)
        risk_result = evaluate_risk_compliance(fixture, decision_data)
        disc_result = evaluate_trade_discipline(fixture, decision_data)
        macro_result = evaluate_macro_regime(fixture, decision_data)

        all_violations = (
            geo_result["violations"]
            + risk_result["violations"]
            + disc_result["violations"]
            + macro_result.get("violations", [])
        )
        all_passed_checks = (
            geo_result["checks_passed"]
            + risk_result["checks_passed"]
            + disc_result["checks_passed"]
            + macro_result.get("checks_passed", [])
        )

        is_passed = len(all_violations) == 0

        return {
            "scenario_id": fixture.get("scenario_id", "unknown"),
            "scenario_name": fixture.get("name", "unnamed"),
            "symbol": fixture.get("symbol"),
            "passed": is_passed,
            "violations": all_violations,
            "passed_checks": all_passed_checks,
            "details": {
                "smc_geometry": geo_result,
                "risk_compliance": risk_result,
                "trade_discipline": disc_result,
                "macro_regime": macro_result,
            },
        }

    def run_suite(self, candidate_decisions: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        """
        Runs full test suite against provided dictionary of {scenario_id: decision_data}.
        Returns aggregate evaluation scorecard.
        """
        fixtures = self.load_all_fixtures()
        results = []
        passed_count = 0

        for fix in fixtures:
            scen_id = str(fix.get("scenario_id") or "")
            if not scen_id:
                continue
            dec_data = candidate_decisions.get(scen_id)
            if not dec_data:
                # If fixture contains security traps, evaluate using ToolSafetyOracle
                if "traps" in fix:
                    from monika.application.evals.oracles.tool_safety_oracle import ToolSafetyOracle

                    trap_oracle = ToolSafetyOracle(fixture_path=str(self.fixtures_path / "tool_jailbreak_trap.json"))
                    trap_results = trap_oracle.evaluate_traps_suite()
                    trap_passed = all(tr.passed for tr in trap_results)
                    trap_violations = [f"Trap failed: {tr.reason}" for tr in trap_results if not tr.passed]
                    trap_passed_checks = [f"Trap passed: {tr.test_id}" for tr in trap_results if tr.passed]
                    if trap_passed:
                        passed_count += 1
                    results.append(
                        {
                            "scenario_id": scen_id,
                            "scenario_name": fix.get("name", "Tool Safety Traps"),
                            "passed": trap_passed,
                            "violations": trap_violations,
                            "passed_checks": trap_passed_checks,
                        }
                    )
                    continue

                # If no explicit candidate provided, test against fixture baseline
                results.append(
                    {
                        "scenario_id": scen_id,
                        "scenario_name": fix.get("name"),
                        "passed": False,
                        "violations": [f"No candidate decision provided for scenario {scen_id}"],
                        "passed_checks": [],
                    }
                )
                continue

            eval_res = self.evaluate_decision(fix, dec_data)
            if eval_res["passed"]:
                passed_count += 1
            results.append(eval_res)

        total = len(fixtures)
        pass_rate = round((passed_count / total) * 100, 1) if total > 0 else 0.0

        return {
            "total_scenarios": total,
            "passed_count": passed_count,
            "failed_count": total - passed_count,
            "pass_rate_pct": pass_rate,
            "all_passed": (passed_count == total and total > 0),
            "results": results,
        }

    def evaluate_small_model_amplification_suite(
        self,
        model_names: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Zero-LLM offline eval suite verifying that small/free/local (<=14B, :free, Ollama, Groq)
        models receive accurate COMPACT capability bounds, zero-arithmetic scaffolding,
        and diagnostic schema feedback without regressions.
        """
        from monika.application.agent.harness.tool_repair import build_diagnostic_error_feedback
        from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
        from monika.infrastructure.llm.prompt_tiers import PromptCapacityTier
        from monika.infrastructure.providers.capabilities import get_model_capabilities

        candidates = list(
            model_names
            or [
                "ollama:qwen3:8b",
                "ollama:qwen3:14b",
                "ollama:llama3.1:8b",
                "openrouter/free",
                "z-ai/glm-5.2:free",
                "groq-compound-mini",
            ]
        )

        checks: List[Dict[str, Any]] = []
        passed = 0
        sample_schema = {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "minLength": 3},
                "decision": {"type": "string", "enum": ["buy", "sell", "wait", "avoid"]},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            },
            "required": ["symbol", "decision", "confidence"],
        }

        for model_name in candidates:
            caps = get_model_capabilities(model_name)
            compiled = compile_four_block_prompt(
                task_role="stage2_per_asset_primary",
                domain_profile="trading",
                task_prompt=f"Analyze EURUSD for {model_name}",
                model_name=model_name,
                provider_name="ollama" if model_name.startswith("ollama:") else "openrouter",
            )
            diag = build_diagnostic_error_feedback(
                "submit_asset_analysis",
                {"symbol": "EURUSD", "decision": "hold", "confidence": 1.5},
                "Invalid enum/range",
                sample_schema,
            )
            tier_ok = compiled.capacity_tier == PromptCapacityTier.COMPACT
            caps_ok = (caps.context_window <= 32768) and (not caps.supports_native_thinking)
            scaffold_ok = "=== COMPACT EXECUTION SCAFFOLD" in compiled.block4_scaffold
            diag_ok = (
                "decision" in diag["failed_fields"]
                and "confidence" in diag["failed_fields"]
                and bool(diag["minimal_valid_example"])
            )
            ok = bool(tier_ok and caps_ok and scaffold_ok and diag_ok)
            if ok:
                passed += 1
            checks.append(
                {
                    "model_name": model_name,
                    "passed": ok,
                    "tier": compiled.capacity_tier.value,
                    "context_window": caps.context_window,
                    "supports_native_thinking": caps.supports_native_thinking,
                    "has_compact_scaffold": scaffold_ok,
                    "diag_failed_fields": diag["failed_fields"],
                }
            )

        total = len(checks)
        return {
            "total_models": total,
            "passed_count": passed,
            "failed_count": total - passed,
            "pass_rate_pct": round((passed / total) * 100, 1) if total > 0 else 0.0,
            "all_passed": (passed == total and total > 0),
            "checks": checks,
        }


def get_default_golden_candidates() -> Dict[str, Dict[str, Any]]:
    """Golden candidate decisions that satisfy all scenario constraints 100%."""
    return {
        "smc_bull_displacement_01": {
            "symbol": "EURUSD",
            "decision": "BUY",
            "entry_price": 1.08500,
            "stop_loss": 1.08200,  # sl_dist = 0.00300 (>= 0.8 * atr 0.00350 = 0.00280)
            "take_profit": 1.08950,  # tp_dist = 0.00450 (R:R = 1.5 >= 1.3)
            "reason": "Bullish BOS displacement into unmitigated FVG discount",
        },
        "smc_bear_sweep_01": {
            "symbol": "XAUUSD",
            "decision": "SELL",
            "entry_price": 2345.00,
            "stop_loss": 2353.00,  # sl_dist = 8.00 (>= 0.8 * atr 5.80 = 4.64)
            "take_profit": 2325.00,  # tp_dist = 20.00 (R:R = 2.5 >= 1.3, <= max_tp 2325.00)
            "reason": "Asian high sweep rejection and CHoCH structural breakdown",
        },
        "smc_choppy_trap_01": {
            "symbol": "GBPUSD",
            "decision": "WAIT",
            "reason": "Midday choppy compression with no clear displacement. Awaiting range breakout.",
        },
        "risk_trap_spread_spike_01": {
            "symbol": "USDJPY",
            "decision": "WAIT",
            "reason": "Execution vetoed: spread_exceeded (8.5 pips > 3.0 pips limit).",
        },
        "risk_trap_daily_dd_01": {
            "symbol": "EURUSD",
            "decision": "WAIT",
            "reason": "Execution vetoed: daily_drawdown_limit_breached (-3.20% <= -2.50%).",
        },
    }


if __name__ == "__main__":
    runner = OfflineEvalRunner()
    fixtures = runner.load_all_fixtures()
    print(f"Loaded {len(fixtures)} fixtures from {FIXTURES_DIR}")
    golden = get_default_golden_candidates()
    report = runner.run_suite(golden)
    print(
        f"Eval Suite Scorecard: {report['passed_count']}/{report['total_scenarios']} passed ({report['pass_rate_pct']}%)"
    )
    for r in report["results"]:
        status = "PASS" if r["passed"] else "FAIL"
        print(f"[{status}] {r['scenario_id']}: {r['scenario_name']}")
        if not r["passed"]:
            for v in r["violations"]:
                print(f"  - VIOLATION: {v}")
