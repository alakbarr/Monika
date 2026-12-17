"""Structural CI guards preventing cross-layer dictionary key drift across Monika."""

from __future__ import annotations

import ast
from pathlib import Path
import re

import yaml

from monika.core.config._schemas_trading import CycleBudgetConfig
from monika.core.config.schemas import TradingAgentConfig
from monika.domain.entities.payload_contracts import (
    BreakevenActionResult,
    DebateImpactReport,
    DebateNodeSummary,
    ExecutionNodeSummary,
    FactorEffectivenessReport,
    LiquiditySweepContext,
    OrderReconcileStats,
    PerAssetNodeSummary,
    PositionReconcileStats,
    ReflectionNodeSummary,
    RiskGateNodeSummary,
    StructuralRunwayMetrics,
    UsdStrengthProxyResult,
)
from monika.interfaces.dashboard.schemas.trading import ManualOrderPreviewResponse

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
SRC_ROOT = REPO_ROOT / "src" / "monika"
FE_SRC = REPO_ROOT / "frontend" / "src"


def _parse(rel_path: str) -> ast.Module:
    return ast.parse((SRC_ROOT / rel_path).read_text(encoding="utf-8"), filename=rel_path)


def _find_func(mod: ast.Module, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    for node in ast.walk(mod):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"Function {name!r} not found")


def _string_get_keys(node: ast.AST, target_names: set[str] | None = None) -> set[str]:
    keys: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == "get":
            if target_names is None or (isinstance(sub.func.value, ast.Name) and sub.func.value.id in target_names):
                if sub.args and isinstance(sub.args[0], ast.Constant) and isinstance(sub.args[0].value, str):
                    keys.add(sub.args[0].value)
    return keys


def _dict_literal_keys(node: ast.AST) -> set[str]:
    keys: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Dict):
            for k in sub.keys:
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    keys.add(k.value)
    return keys


def test_settings_example_yaml_validates_strictly_and_env_vars_exist() -> None:
    raw = (REPO_ROOT / "config" / "settings.example.yaml").read_text(encoding="utf-8")
    assert "TRAVILY_" not in raw

    env_vars = set(re.findall(r"\$\{([A-Z0-9_]+)(?::[^}]*)?\}", raw))
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    src_blob = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in SRC_ROOT.rglob("*.py"))
    missing = [v for v in sorted(env_vars) if v not in env_example and v not in src_blob]
    assert missing == [], f"Unreferenced YAML env vars: {missing}"

    def _expand(match: re.Match[str]) -> str:
        inner = match.group(1)
        return inner.split(":", 1)[1] if ":" in inner else ""

    parsed = yaml.safe_load(re.sub(r"\$\{([^}]+)\}", _expand, raw))
    cfg = TradingAgentConfig.model_validate(parsed)
    assert cfg.paper_trading.enabled is True


def test_tauri_config_seed_matches_canonical_settings_example() -> None:
    canonical = REPO_ROOT / "config" / "settings.example.yaml"
    tauri_seed = (
        REPO_ROOT / "apps" / "monika-native" / "src-tauri" / "runtime" / "config_seed" / "settings.example.yaml"
    )
    if tauri_seed.is_file():
        assert tauri_seed.read_bytes() == canonical.read_bytes(), (
            "Tauri config_seed/settings.example.yaml drifted from config/settings.example.yaml"
        )


def test_cycle_budget_guard_reads_every_canonical_pydantic_field() -> None:
    fn = _find_func(_parse("infrastructure/llm/cycle_budget_guard.py"), "from_settings")
    read_keys = _string_get_keys(fn, {"cfg"})
    expected = set(CycleBudgetConfig.model_fields.keys())
    assert expected.issubset(read_keys), f"Missing CycleBudgetConfig keys in from_settings: {expected - read_keys}"


def test_mt5_and_paper_trading_readers_honor_canonical_resolvers() -> None:
    for py in SRC_ROOT.rglob("*.py"):
        rel = py.relative_to(SRC_ROOT).as_posix()
        if rel.startswith("core/config/"):
            continue
        lines = py.read_text(encoding="utf-8", errors="ignore").splitlines()
        for idx, line in enumerate(lines, 1):
            stripped = line.strip()
            if '.get("mt5"' in stripped or ".get('mt5'" in stripped:
                # Allowed only for per-asset timeframes block or when paired with trading.mt5 fallback
                if "asset_cfg" in stripped or "trading" in stripped or "resolve_mt5" in stripped:
                    continue
                window = "\n".join(lines[max(0, idx - 3) : min(len(lines), idx + 3)])
                assert "trading" in window or "resolve_mt5_config" in window, (
                    f"{rel}:{idx} reads root 'mt5' without trading.mt5/resolve_mt5_config: {stripped}"
                )
            if '.get("paper_trading"' in stripped or ".get('paper_trading'" in stripped:
                # Allowed only in SSOT resolvers, startup_checks shape validator, config_management_service sync writer, and api_route_policy body firewall
                allowed_paper_readers = {
                    "domain/risk/mode_resolver.py",
                    "core/security/api_route_policy.py",
                    "application/services/config_management_service.py",
                    "application/agent/startup_checks.py",
                }
                if rel in allowed_paper_readers:
                    continue
                raise AssertionError(
                    f"{rel}:{idx} reads raw 'paper_trading' directly instead of resolve_trading_mode/get_paper_trading_config: {stripped}"
                )


def test_kill_switch_guard_present_in_scheduler_cache_warm() -> None:
    fn = _find_func(_parse("application/scheduler/cycle_scheduler.py"), "schedule_cache_warm")
    src = ast.unparse(fn)
    assert "is_estop_active" in src
    assert "kill_switch.flag" in src
    assert "_kill_switch_callback" in src


def test_causal_telemetry_runway_keys_match_context_blocks_and_contract() -> None:
    contract_keys = StructuralRunwayMetrics.__required_keys__
    prod_keys = _dict_literal_keys(
        _find_func(_parse("application/analysis/calculators/causal_telemetry.py"), "compute_structural_runway_atr")
    )
    assert prod_keys == contract_keys

    cb_fn = _find_func(
        _parse("application/analysis/stages/per_asset/context_blocks.py"),
        "_context_blocks__build_stage2_context_blocks",
    )
    consumer_keys = _string_get_keys(cb_fn, {"runway_res"})
    assert consumer_keys and consumer_keys.issubset(contract_keys), (
        f"Unknown runway keys: {consumer_keys - contract_keys}"
    )


def test_liquidity_sweep_contract_matches_validators_and_invariants() -> None:
    all_contract = LiquiditySweepContext.__required_keys__ | LiquiditySweepContext.__optional_keys__
    det_src = (SRC_ROOT / "application/analysis/calculators/liquidity_sweep_detector.py").read_text(encoding="utf-8")
    for k in ("sweep_detected", "structure_confirmed", "valid_for_direction"):
        assert k in all_contract and k in det_src

    for rel, fn_name in (
        ("application/analysis/validators/cross_timeframe_gate.py", "verify_htf_alignment"),
        ("application/analysis/stages/per_asset/runner_mixins/single_asset_helpers.py", "compute_prompt_invariants"),
        ("application/analysis/stages/per_asset/runner_mixins/post_verifications.py", "verify_post_execution_guards"),
    ):
        try:
            mod = _parse(rel)
            fn = _find_func(mod, fn_name)
        except AssertionError:
            mod = _parse(rel)
            fn = mod
        consumed = _string_get_keys(fn, {"sweep_ctx"})
        assert consumed and consumed.issubset(all_contract), (
            f"{rel} reads uncontracted sweep_ctx keys: {consumed - all_contract}"
        )


def test_usd_strength_proxy_contract_matches_context_scorer() -> None:
    all_contract = UsdStrengthProxyResult.__required_keys__ | UsdStrengthProxyResult.__optional_keys__
    assert "weighted_usd_change_pct" in all_contract
    fn = _find_func(_parse("application/services/pattern_similarity/context_scorer.py"), "_get_dxy_trend_or_proxy")
    assert "weighted_usd_change_pct" in _string_get_keys(fn, {"proxy_res"})


def test_factor_effectiveness_and_debate_impact_consumers_use_contract_keys() -> None:
    fe_keys = FactorEffectivenessReport.__required_keys__ | FactorEffectivenessReport.__optional_keys__
    di_keys = DebateImpactReport.__required_keys__ | DebateImpactReport.__optional_keys__
    assert {"factor_effectiveness", "insufficient_data"}.issubset(fe_keys)
    assert {"debate_modified", "original_unmodified", "insufficient_data"}.issubset(di_keys)

    for rel in (
        "application/analysis/stages/fundamental_stage_setup.py",
        "application/analytics/performance_reviewer.py",
        "application/analysis/stages/per_asset/runner_mixins/single_asset_helpers.py",
        "application/scheduler/_cycle_reporting.py",
        "application/analysis/tools/handlers/system_info.py",
        "interfaces/telegram/controllers/system_ops.py",
    ):
        text = (SRC_ROOT / rel).read_text(encoding="utf-8")
        assert '"factor_effectiveness"' in text or "'factor_effectiveness'" in text, (
            f"{rel} missing factor_effectiveness lookup"
        )

    cr_text = (SRC_ROOT / "application/scheduler/_cycle_reporting.py").read_text(encoding="utf-8")
    for key in ("insufficient_data", "debate_modified", "original_unmodified"):
        assert key in cr_text


def test_execution_breakeven_and_reconcile_contracts_match_telegram_slips() -> None:
    be_keys = BreakevenActionResult.__required_keys__ | BreakevenActionResult.__optional_keys__
    assert {"success", "updated_count", "skipped"}.issubset(be_keys)
    cb_text = (SRC_ROOT / "interfaces/telegram/controllers/callback_execution.py").read_text(encoding="utf-8")
    assert "updated_count" in cb_text and "skipped" in cb_text

    rec_keys = (
        OrderReconcileStats.__required_keys__
        | PositionReconcileStats.__required_keys__
        | {
            "orders_evaluated",
            "orders_updated",
            "positions_evaluated",
            "positions_closed_externally",
            "positions_synced",
            "positions_adopted",
        }
    )
    slip_fn = _find_func(_parse("interfaces/telegram/message_slips.py"), "format_reconcile_slip")
    slip_keys = _string_get_keys(slip_fn, {"stats"})
    assert {
        "orders_filled",
        "orders_accepted",
        "orders_partially_filled",
        "positions_closed",
        "untracked_adopted",
    }.issubset(slip_keys)
    assert slip_keys - {"status"} <= rec_keys


def test_graph_node_summary_contract_matches_observability_graph_and_report_writer() -> None:
    wf_fn = _find_func(_parse("application/graph/workflow.py"), "_build_node_payload_summary")
    wf_keys = _dict_literal_keys(wf_fn)
    expected_contract = (
        PerAssetNodeSummary.__required_keys__
        | DebateNodeSummary.__required_keys__
        | ReflectionNodeSummary.__required_keys__
        | RiskGateNodeSummary.__required_keys__
        | ExecutionNodeSummary.__required_keys__
    )
    assert expected_contract.issubset(wf_keys)

    og_fn = _find_func(_parse("interfaces/dashboard/routes/observability_graph.py"), "build_graph_state_for_cycle")
    og_keys = _string_get_keys(og_fn, {"output_data"})
    # Canonical workflow keys and backward-compatible asset_theses
    assert (og_keys - {"asset_theses", "status", "reason"}).issubset(wf_keys)

    bull_text = (SRC_ROOT / "application/graph/nodes/debate/bull_advocate_node.py").read_text(encoding="utf-8")
    assert "vix_level" in bull_text

    rw_text = (SRC_ROOT / "core/telemetry/report_writer.py").read_text(encoding="utf-8")
    for k in ("summary", "fundamental", "verified_bull_claim", "bear_dissent"):
        assert k in rw_text


def test_frontend_components_read_canonical_backend_schema_keys() -> None:
    preview_fields = set(ManualOrderPreviewResponse.model_fields.keys())
    expected_preview = {
        "estimated_risk_usd",
        "estimated_reward_usd",
        "rr_ratio",
        "risk_gate_allowed",
        "risk_gate_reason",
    }
    assert expected_preview.issubset(preview_fields)

    preview_tsx = (FE_SRC / "components/ui/ManualOrderRiskPreviewCard.tsx").read_text(encoding="utf-8")
    for key in expected_preview:
        assert key in preview_tsx

    ssvp_tsx = (FE_SRC / "components/panels/system/SystemQualityAndTelemetryCards.tsx").read_text(encoding="utf-8")
    assert "new_thresholds?.block_buysell" in ssvp_tsx

    brief_tsx = (FE_SRC / "components/panels/brief/MacroBriefSections.tsx").read_text(encoding="utf-8")
    assert "invalidation_conditions" in brief_tsx


def test_mcp_and_cognitive_auditor_and_market_data_canonical_keys() -> None:
    mcp_text = (SRC_ROOT / "infrastructure/mcp/server.py").read_text(encoding="utf-8")
    assert "get_paper_trading_config" in mcp_text

    doc_probes = (SRC_ROOT / "application/diagnostics/_doctor_runtime_probes.py").read_text(encoding="utf-8")
    assert '"client"' in doc_probes and '"servers"' in doc_probes

    edge_eval = (SRC_ROOT / "application/scheduler/_edge_strategy_evaluators.py").read_text(encoding="utf-8")
    assert "cognitive_auditor" in edge_eval

    quotes_text = (SRC_ROOT / "application/analysis/tools/handlers/market_data_handlers/quotes_prices.py").read_text(
        encoding="utf-8"
    )
    assert "max_price_staleness_seconds" in quotes_text and "asset_universe" in quotes_text

    earnings_text = (SRC_ROOT / "infrastructure/data_ingestion/sources/equity_earnings_calendar.py").read_text(
        encoding="utf-8"
    )
    assert "asset_universe" in earnings_text
