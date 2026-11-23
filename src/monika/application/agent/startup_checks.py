"""
File: src/monika/application/agent/startup_checks.py
Startup health and environment validation checks for Trading Agent.
Extracted from main.py for modularity and maintainability.
"""

import ast
import asyncio
import logging
import os
import pathlib
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger("TradingAgent.StartupChecks")


def _get_env(key: str, default: Any = None) -> Any:
    """Read environment variable with optional default."""
    return os.getenv(key, default)


class StartupChecker:
    """Runs all pre-flight startup validation checks."""

    def __init__(self, settings: dict, db_engine=None, mt5_client=None, *, read_only: bool = False):
        self.settings = settings or {}
        self.db_engine = db_engine
        self.mt5_client = mt5_client
        self.read_only = read_only

    async def run_all_checks(self) -> Tuple[bool, List[str]]:
        """Run all startup checks. Returns (passed, list_of_warnings)."""
        ok = True
        warnings: List[str] = []

        from monika.application.agent.monitors.startup_watchdog import global_startup_watchdog

        # 1. AST task role check
        global_startup_watchdog.report_progress("startup_check_ast_roles", lease_seconds=30.0)
        role_ok, role_warns = self._check_task_roles()
        if not role_ok:
            ok = False
        warnings.extend(role_warns)

        # 2. Critical constants
        const_ok, const_warns = self._check_critical_constants()
        if not const_ok:
            ok = False
        warnings.extend(const_warns)

        # 3. Specialist prompts
        prompt_ok, prompt_warns = self._check_specialist_prompts()
        if not prompt_ok:
            ok = False
        warnings.extend(prompt_warns)

        # 4. PreFlight baselines
        preflight_ok, preflight_warns = self._check_preflight_baselines()
        if not preflight_ok:
            ok = False
        warnings.extend(preflight_warns)

        # 5. Database schema check & auto-healing (run before paper gate so all columns exist)
        global_startup_watchdog.report_progress("startup_check_db_schema", lease_seconds=45.0)
        db_ok, db_warns = await self._check_db_schema()
        warnings.extend(db_warns)
        if not db_ok:
            return False, warnings

        # 6. Paper trading gate & risk params
        paper_ok, paper_warns = await self._check_paper_trading_gate()
        if not paper_ok:
            ok = False
        warnings.extend(paper_warns)

        # 7. API keys and model catalog ping
        global_startup_watchdog.report_progress("startup_check_api_keys", lease_seconds=60.0)
        api_ok, api_warns = await self._check_api_keys()
        if not api_ok:
            ok = False
        warnings.extend(api_warns)

        # 8. External services (Telegram, FRED)
        ext_warns = self._check_external_services()
        warnings.extend(ext_warns)

        # 9. MT5 connectivity
        global_startup_watchdog.report_progress("startup_check_mt5_conn", lease_seconds=30.0)
        mt5_ok, mt5_warns = await self._check_mt5_connection()
        if not mt5_ok:
            ok = False
        warnings.extend(mt5_warns)

        # 10. Tool handlers validation
        global_startup_watchdog.report_progress("startup_check_tool_handlers", lease_seconds=30.0)
        tools_ok, tools_warns = await self._check_tool_handlers()
        if not tools_ok:
            ok = False
        warnings.extend(tools_warns)

        # 11. Performance notes path & critical model roles
        model_roles_ok, model_roles_warns = self._check_model_roles()
        if not model_roles_ok:
            ok = False
        warnings.extend(model_roles_warns)

        # 12. Thinking vs output token headroom invariant
        headroom_ok, headroom_warns = self._check_token_headroom()
        if not headroom_ok:
            ok = False
        warnings.extend(headroom_warns)

        return ok, warnings

    def _check_task_roles(self) -> Tuple[bool, List[str]]:
        ok = True
        warnings = []
        try:
            declared_roles = set(self.settings.get("llm", {}).get("task_roles", {}).keys())
            if declared_roles:
                used_roles = set()
                from monika.core.paths import get_repo_root

                src_root = get_repo_root() / "src" / "monika"
                target_files = (
                    [
                        f
                        for f in src_root.rglob("*.py")
                        if not any(
                            p in ("tests", "test", "venv", ".venv", "__pycache__")
                            for p in [part.lower() for part in f.parts]
                        )
                    ]
                    if src_root.exists()
                    else []
                )
                for py_file in target_files:
                    try:
                        tree = ast.parse(py_file.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    for node in ast.walk(tree):
                        if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in (
                            "get_client_for_task",
                            "_get_cached_client",
                        ):
                            role_val = None
                            if (
                                node.args
                                and isinstance(node.args[0], ast.Constant)
                                and isinstance(node.args[0].value, str)
                            ):
                                role_val = node.args[0].value
                            elif node.keywords:
                                for kw in node.keywords:
                                    if (
                                        kw.arg in ("task_role", "role")
                                        and isinstance(kw.value, ast.Constant)
                                        and isinstance(kw.value.value, str)
                                    ):
                                        role_val = kw.value.value
                                        break
                            if role_val:
                                used_roles.add(role_val)
                from monika.application.bootstrap import resolve_port
                from monika.core.config.profile_applicator import ALL_TASK_ROLES
                from monika.core.config.role_profiles import (
                    LEGACY_ROLE_ALIASES,
                    _ZERO_THINKING_SET,
                    validate_all_role_profiles,
                )
                from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

                missing_roles = {
                    r
                    for r in used_roles
                    if r not in declared_roles and LEGACY_ROLE_ALIASES.get(r) not in declared_roles
                }
                if missing_roles:
                    logger.error(
                        f"[STARTUP CHECK FAIL] Task role used in code but NOT FOUND in settings.yaml: {missing_roles}"
                    )
                    ok = False
                else:
                    logger.info(f"  [OK] All {len(used_roles)} task_role references match settings.yaml")

                # Validate canonical RoleCapabilityProfile SSoT invariants & budget partition
                try:
                    validate_all_role_profiles()
                    canonical_set = set(ALL_TASK_ROLES)
                    budget_roles, zero_roles = resolve_port(
                        "agent_runtime_ops_port", AgentRuntimeOpsPort
                    ).get_adaptive_thinking_role_sets()
                    budget_keys = set(budget_roles)
                    zero_keys = set(zero_roles)
                    overlap = sorted(budget_keys & zero_keys)
                    uncovered = sorted(canonical_set - (budget_keys | zero_keys))
                    stale_budget_keys = sorted(budget_keys - canonical_set)
                    if overlap or uncovered or stale_budget_keys or (zero_keys != set(_ZERO_THINKING_SET)):
                        logger.error(
                            "[STARTUP CHECK FAIL] Adaptive thinking SSoT drift detected: "
                            f"overlap={overlap}, uncovered={uncovered}, stale={stale_budget_keys}"
                        )
                        ok = False
                    if (
                        "stage1_fundamental" in declared_roles or "trade_reflection" in declared_roles
                    ) and canonical_set - declared_roles:
                        missing_yaml = sorted(canonical_set - declared_roles)
                        warnings.append(f"settings.yaml task_roles missing canonical roles: {missing_yaml}")
                        logger.warning(f"  [WARN] {warnings[-1]}")
                except Exception as ssot_err:
                    logger.error(f"[STARTUP CHECK FAIL] Role capability SSoT validation failed: {ssot_err}")
                    ok = False
        except Exception as e:
            logger.warning(f"Task role consistency check failed (non-fatal): {e}")
            warnings.append(f"Task role check warning: {e}")
        return ok, warnings

    def _check_critical_constants(self) -> Tuple[bool, List[str]]:
        try:
            from monika.core.primitives.constants import MARKET_OUTCOME_EXIT_REASONS

            if not MARKET_OUTCOME_EXIT_REASONS:
                raise ValueError("MARKET_OUTCOME_EXIT_REASONS is empty")
            logger.info(
                f"  [OK] utils.constants importable (MARKET_OUTCOME_EXIT_REASONS={MARKET_OUTCOME_EXIT_REASONS})"
            )
            return True, []
        except (ImportError, ValueError) as e:
            logger.error(f"  [FAIL] utils/constants.py missing or invalid: {e}. Paper tracking will not function.")
            return False, [f"Critical constants missing: {e}"]

    def _check_specialist_prompts(self) -> Tuple[bool, List[str]]:
        try:
            from monika.application.analysis.stages.per_asset import SPECIALIST_PROMPTS, _render_specialist_prompt

            for role, template in SPECIALIST_PROMPTS.items():
                _render_specialist_prompt(template, "TESTUSD", "TEST", "USD")
            logger.info("  [OK] Specialist prompt templates render without error")
            return True, []
        except Exception as e:
            logger.error(f"  [FAIL] Specialist prompt template render failed: {e}")
            return False, [f"Specialist prompt error: {e}"]

    def _check_preflight_baselines(self) -> Tuple[bool, List[str]]:
        try:
            from monika.application.analysis.stages.preflight_gate import EMPIRICAL_ACTIVE_MEDIANS, PreFlightTurnGate

            if not EMPIRICAL_ACTIVE_MEDIANS:
                raise ValueError("EMPIRICAL_ACTIVE_MEDIANS is empty")
            logger.info(
                f"  [OK] PreFlightTurnGate empirical baselines verified ({len(EMPIRICAL_ACTIVE_MEDIANS)} symbols)"
            )
            return True, []
        except Exception as e:
            logger.error(f"  [FAIL] PreFlightTurnGate baseline check failed: {e}")
            return False, [f"PreFlight baseline error: {e}"]

    async def _check_paper_trading_gate(self) -> Tuple[bool, List[str]]:
        ok = True
        warnings = []
        is_dry_run = "--dry-run" in sys.argv
        is_paper_trading = (
            self.settings.get("paper_trading", {}).get("enabled", False)
            or str(os.getenv("PAPER_TRADING_MODE", "")).lower() in ("true", "1", "yes")
            or "--mode paper" in " ".join(sys.argv)
            or os.getenv("MONIKA_TIER", "").lower() == "trial"
            or is_dry_run
        )

        if not self.settings.get("paper_trading", {}).get("enabled", False) and not is_paper_trading:
            logger.error("[FAIL] paper_trading.enabled must be True. Cannot monitor edge without paper trades.")
            ok = False

        risk_cfg = self.settings.get("trading", {}).get("risk", {})
        if risk_cfg.get("intraday_range_strategy_enabled", True):
            logger.info(
                f"  [INFO] Intraday-range strategy ENABLED: TP band "
                f"{risk_cfg.get('intraday_tp_min_adr_pct', 0.5) * 100:.0f}-"
                f"{risk_cfg.get('intraday_tp_max_adr_pct', 0.8) * 100:.0f}% ADR, "
                f"SL ceiling {risk_cfg.get('intraday_max_sl_adr_pct', 0.75) * 100:.0f}% ADR, "
                f"min_rr_ratio={risk_cfg.get('min_rr_ratio', 1.5)}"
            )
        risk_pct = risk_cfg.get("risk_percent_per_trade", 1.0)
        if risk_pct > 1.0:
            logger.warning(
                f"[WARN] risk_percent_per_trade={risk_pct}% is high. Recommended: ≤1.0% until edge is proven."
            )
            warnings.append("risk_percent_per_trade is high")

        max_pos = risk_cfg.get("max_concurrent_positions", 5)
        if max_pos > 5:
            logger.warning(f"[WARN] max_concurrent_positions={max_pos} is high. Recommended: ≤5 for risk management.")
            warnings.append("max_concurrent_positions is high")

        db_url = _get_env("DATABASE_URL", "")
        if "sqlite" in str(db_url).lower():
            if is_dry_run or is_paper_trading:
                logger.warning(
                    "[WARN] SQLite detected. Paper trading mode allows SQLite, but PostgreSQL is "
                    "recommended for production use. Upgrade when transitioning to live trading."
                )
                warnings.append("SQLite in use (paper mode OK, upgrade for live)")
            else:
                logger.error(
                    "[FAIL] SQLite detected. PostgreSQL is REQUIRED for live trading — partial unique "
                    "indexes guarding position-duplication behave incorrectly on SQLite."
                )
                ok = False

        if not (is_dry_run or is_paper_trading):
            mt5_path = _get_env("MT5_PATH", "")
            if not mt5_path or not os.path.exists(mt5_path):
                logger.warning(f"[WARN] MT5_PATH not found: {mt5_path}. Live execution will fail.")
                warnings.append(f"MT5_PATH not found: {mt5_path}")

        max_score_disc = risk_cfg.get("max_score_discrepancy_allowed", 1)
        if max_score_disc < 3:
            logger.warning(
                f"[WARN] max_score_discrepancy_allowed={max_score_disc} is very strict. "
                f"Non-deterministic factors (RSI, OTE, COT, S/R zone) can add legitimate +3-4 points. "
                f"This may block valid setups. RECOMMENDATION: set to 3."
            )
            warnings.append("max_score_discrepancy_allowed is strict")

        paper_cfg = self.settings.get("paper_trading", {})
        tp_method = paper_cfg.get("tp_detection_method", "NOT_SET")
        if tp_method not in ("close_price", "high_low"):
            logger.error(f"  [FAIL] Invalid tp_detection_method: {tp_method}. Must be 'close_price' or 'high_low'.")
            ok = False
        elif tp_method == "high_low":
            logger.warning(
                "  [WARN] tp_detection_method=high_low can inflate paper win rate. Use 'close_price' for realistic results."
            )
            warnings.append("tp_detection_method is high_low")
        else:
            logger.info("  [OK] tp_detection_method=close_price (conservative, accurate)")

        from monika.core.config.settings import get_paper_graduation_thresholds

        thresholds = get_paper_graduation_thresholds(self.settings)
        min_paper_trades = thresholds.min_trades
        min_paper_wr_pct = thresholds.min_win_rate_pct
        if min_paper_trades < 30:
            logger.warning(
                f"  [WARN] min_paper_trades_before_live={min_paper_trades} is low. At least 30 trades recommended."
            )
            warnings.append("min_paper_trades_before_live too low")

        try:
            from monika.application.analytics.paper_tracker import PaperTracker
            from monika.application.bootstrap import resolve_port
            from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

            async with resolve_port("agent_runtime_store", AgentRuntimeStorePort).open_direct_tx() as raw_session:
                session: Any = raw_session
                tracker = PaperTracker(self.settings)
                stats = await tracker.get_statistics(session)
                paper_trades = stats.get("total_trades", 0)
                win_rate = stats.get("win_rate_pct", 0)
                min_paper_trades_live = min_paper_trades

                if paper_trades == 0:
                    logger.warning(
                        "  [WARN] No paper trades yet. System is in ACCUMULATION phase. "
                        "Ensure --dry-run flag is active. auto_execute will run to accumulate data."
                    )
                elif paper_trades < min_paper_trades_live:
                    logger.info(
                        f"  [INFO] Paper trades: {paper_trades}/{min_paper_trades_live} accumulated. "
                        f"Win rate: {win_rate:.1f}%. Accumulation phase ongoing."
                    )
                else:
                    logger.info(
                        f"  [OK] Paper trades: {paper_trades} (>{min_paper_trades_live}). "
                        f"Win rate: {win_rate:.1f}%. Performance gate: "
                        f"{'PASS' if win_rate >= min_paper_wr_pct else 'FAIL'}"
                    )

                auto_execute = self.settings.get("trading", {}).get("auto_execute", False)
                if not (is_dry_run or is_paper_trading) and auto_execute and paper_trades < min_paper_trades_live:
                    logger.error(
                        f"[FAIL] CRITICAL SAFETY BLOCK: auto_execute=True but only {paper_trades} "
                        f"paper trades collected (minimum: {min_paper_trades_live}). "
                        f"CANNOT start in live mode. Set auto_execute=false or collect more paper trades first."
                    )
                    ok = False
        except Exception as e:
            logger.warning(f"  [WARN] Paper trade status check failed (fresh DB or uninitialized tables): {e}")
            if not (is_dry_run or is_paper_trading) and self.settings.get("trading", {}).get("auto_execute", False):
                ok = False

        return ok, warnings

    async def _check_db_schema(self) -> Tuple[bool, List[str]]:
        ok = True
        warnings: List[str] = []
        try:
            from monika.application.bootstrap import resolve_port
            from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

            runtime_store = resolve_port("agent_runtime_store", AgentRuntimeStorePort)
            critical_tables = [
                "news_items",
                "economic_calendar",
                "asset_analysis",
                "fundamental_briefs",
                "paper_trade_records",
                "trade_outcomes",
                "positions",
                "risk_state",
                "system_config",
                "decision_reflections",
                "prescreen_log",
                "candidate_lessons",
            ]
            inspection = await runtime_store.inspect_database_schema(
                critical_tables=critical_tables,
                fallback_url=str(_get_env("DATABASE_URL", "")),
                read_only=self.read_only,
                environment=str(self.settings.get("environment", "")),
                engine_override=self.db_engine,
            )
            if not inspection.connected:
                logger.error(f"  [FAIL] Database: {inspection.error}")
                return False, warnings

            logger.info(f"Database: {inspection.db_type} ({inspection.db_display})")
            if inspection.db_type == "SQLite":
                logger.info("  [OK] Using SQLite local database (Zero-Config paper trading sandbox).")
                if self.settings.get("environment") == "live":
                    logger.critical("CRITICAL: SQLite is not safe for live trading! Migrate to PostgreSQL.")
            logger.info("  [OK] Database connection")

            if inspection.missing_tables:
                logger.error(
                    f"  [FAIL] Missing tables in database: {list(inspection.missing_tables)}. "
                    "Run 'alembic upgrade head'."
                )
            elif inspection.missing_columns:
                for col_msg in inspection.missing_columns:
                    logger.error(f"  [FAIL] {col_msg}")
            elif inspection.verified_table_count > 0:
                if inspection.db_type == "PostgreSQL":
                    logger.info(f"  [OK] All {inspection.verified_table_count} critical tables and columns verified")
                else:
                    logger.info(f"  [OK] All {inspection.verified_table_count} critical tables verified")

            if inspection.has_pgvector is True:
                logger.info("  [OK] pgvector extension verified")
            elif inspection.has_pgvector is False:
                msg = "pgvector extension not installed in PostgreSQL. Required for vector semantic memory search."
                if self.settings.get("environment") == "live":
                    logger.error(f"  [FAIL] {msg}")
                else:
                    logger.warning(f"  [WARN] {msg}")

            warnings.extend(inspection.warnings)
            if not inspection.ok:
                ok = False

            try:
                import json

                from monika.application.scheduler.strategy_synthesis_scheduler import StrategySynthesisScheduler
                from monika.core.paths import get_runtime_strategies_dir, get_static_strategies_dir

                async with runtime_store.open_direct_tx() as startup_session:
                    await runtime_store.delete_system_configs_by_prefix(
                        "pending_specialist_biases_",
                        tx=startup_session,
                    )
                    synth_entries = await runtime_store.list_system_configs_by_prefix(
                        "synthesized_strategy_",
                        tx=startup_session,
                    )
                    stub_keys = [
                        key for key, val in synth_entries if 'direction="buy"' in val and "confidence=0.82" in val
                    ]
                    if stub_keys:
                        await runtime_store.delete_system_configs_by_keys(stub_keys, tx=startup_session)
                        logger.info(
                            f"  [OK] Cleaned up {len(stub_keys)} legacy blacklisted stub synthesized strategies from SystemConfig"
                        )

                    stub_key_set = set(stub_keys)
                    synth_dir = get_runtime_strategies_dir()
                    static_synth_dir = get_static_strategies_dir()
                    healed_updates: Dict[str, str] = {}
                    for key, val in synth_entries:
                        if key in stub_key_set:
                            continue
                        try:
                            sdata = json.loads(val)
                            scode = sdata.get("python_code", "")
                            s_id = sdata.get("strategy_id", "")
                            sanitized = StrategySynthesisScheduler.sanitize_strategy_code(scode)
                            lint_ok, _ = StrategySynthesisScheduler._lint_check_code(sanitized)
                            if not lint_ok and s_id:
                                dfile = synth_dir / f"{s_id}.py"
                                if not dfile.exists():
                                    static_dfile = static_synth_dir / f"{s_id}.py"
                                    if static_dfile.exists():
                                        dfile = static_dfile
                                if dfile.exists():
                                    dcode = await asyncio.to_thread(dfile.read_text, encoding="utf-8")
                                    d_sanitized = StrategySynthesisScheduler.sanitize_strategy_code(dcode)
                                    if StrategySynthesisScheduler._lint_check_code(d_sanitized)[0]:
                                        sdata["python_code"] = dcode
                                        healed_updates[key] = json.dumps(sdata)
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")

                    healed_boot_count = await runtime_store.update_system_config_values(
                        healed_updates,
                        tx=startup_session,
                    )
                    if healed_boot_count > 0:
                        logger.info(
                            f"  [OK] Pre-boot reconciled {healed_boot_count} synthesized strategies in SystemConfig from disk"
                        )

                    await runtime_store.commit_tx(startup_session, label="startup_specialist_biases")
                logger.info("  [OK] Cleaned up temporary specialist biases from previous runs")
            except Exception as e:
                logger.warning(f"  [WARN] Startup specialist biases cleanup failed (non-fatal): {e}")

            try:
                async with runtime_store.open_direct_tx() as budget_session:
                    b_stat = await runtime_store.check_and_update_budget_status(
                        tx=budget_session,
                        settings=self.settings,
                        bucket="trading",
                    )
                    g_stat = await runtime_store.check_and_update_budget_status(
                        tx=budget_session,
                        settings=self.settings,
                        bucket="general",
                    )
                    logger.info(
                        f"  [OK] AI Budget Status: Trading MTD ${b_stat['mtd_cost']:.4f}/${b_stat['monthly_budget']:.2f} "
                        f"({b_stat['usage_pct']:.1f}%), Daily ${b_stat['daily_cost']:.4f}/${b_stat['daily_budget']:.2f} "
                        f"(Paused: {b_stat['is_paused']}); General Paused: {g_stat['is_paused']}"
                    )
            except Exception as e:
                logger.warning(f"  [WARN] AI Budget synchronization check failed (non-fatal): {e}")

            try:
                from monika.application.analysis.memory.chronicle_writer import ChronicleWriter

                async with runtime_store.open_direct_tx() as raw_chronicle_session:
                    chronicle_session: Any = raw_chronicle_session
                    c_writer = ChronicleWriter(self.settings)
                    synced = await c_writer.sync_macro_reality_from_file(chronicle_session)
                    logger.info(f"  [OK] Macro reality synchronized ({synced} active structural regimes verified)")
            except Exception as e:
                logger.warning(f"  [WARN] Macro reality synchronization failed (non-fatal): {e}")

        except Exception as e:
            logger.error(f"  [FAIL] Database: {e}")
            ok = False

        return ok, warnings

    async def _check_api_keys(self) -> Tuple[bool, List[str]]:
        ok = True
        warnings = []
        env_map = {
            "anthropic": ["ANTHROPIC_API_KEY"],
            "gemini": ["GEMINI_API_KEYS", "GEMINI_PAID_API_KEY", "GEMINI_API_KEY"],
            "openai": ["OPENAI_API_KEY"],
            "deepseek": ["DEEPSEEK_API_KEY"],
            "groq": ["GROQ_API_KEYS", "GROQ_API_KEY"],
            "openrouter": ["OPENROUTER_PAID_API_KEY", "OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"],
            "typesafe": ["TYPESAFE_API_KEYS", "TYPESAFE_API_KEY"],
            "ollama": [],
            "ninerouter": [],
            "9router": [],
            "nine_router": [],
        }

        providers_cfg = self.settings.get("llm", {}).get("providers", {})
        model_catalog = self.settings.get("llm", {}).get("model_catalog", {})

        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        runtime_ops = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)

        try:
            factory: Any = runtime_ops.create_llm_factory(self.settings)

            ping_candidates: List[Tuple[str, str]] = []
            for provider_name, config in providers_cfg.items():
                if not config.get("enabled", False):
                    continue

                req_keys = env_map.get(provider_name, [])
                keys_missing = False
                if req_keys:
                    if not any(_get_env(k) for k in req_keys):
                        logger.error(f"  [FAIL] None of {req_keys} are set (Required for {provider_name})")
                        ok = False
                        keys_missing = True

                if keys_missing:
                    continue

                preferred_ping_models = {
                    "openrouter": "openrouter/free",
                    "gemini": "gemini-3.5-flash-lite",
                    "groq": "groq-qwen3.8-27b",
                    "typesafe": "jev-latest",
                    "ollama": "llama3.2",
                    "ninerouter": "kr/claude-sonnet-4.5",
                    "9router": "kr/claude-sonnet-4.5",
                    "nine_router": "kr/claude-sonnet-4.5",
                }

                def _prov_match(p1: str, p2: str) -> bool:
                    p1_clean, p2_clean = str(p1).lower().strip(), str(p2).lower().strip()
                    if p1_clean == p2_clean:
                        return True
                    if p1_clean in ("9router", "ninerouter", "nine_router") and p2_clean in (
                        "9router",
                        "ninerouter",
                        "nine_router",
                    ):
                        return True
                    return False

                test_model = None
                if provider_name in ("antigravity", "agy", "antigravity_bridge"):
                    test_model = "antigravity-acp-bridge"
                elif provider_name in preferred_ping_models and preferred_ping_models[provider_name] in model_catalog:
                    test_model = preferred_ping_models[provider_name]
                else:
                    for m_name, m_info in model_catalog.items():
                        if _prov_match(m_info.get("provider", ""), provider_name):
                            test_model = m_name
                            break

                if not test_model:
                    logger.warning(
                        f"  [WARN] No model found in catalog for provider '{provider_name}'. Skipping ping test."
                    )
                    continue

                ping_candidates.append((provider_name, test_model))

            async def _ping_single_provider(prov_name: str, model_id: str) -> None:
                ping_timeout = 45.0 if prov_name in ("antigravity", "agy", "antigravity_bridge", "ollama") else 10.0
                try:
                    if prov_name in ("ninerouter", "9router", "nine_router"):
                        try:
                            runtime_ops.ensure_ninerouter_running()
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")

                    if prov_name in ("antigravity", "agy", "antigravity_bridge"):
                        async with asyncio.timeout(ping_timeout):
                            await asyncio.to_thread(runtime_ops.ensure_antigravity_bridge_running)
                            health = await asyncio.to_thread(runtime_ops.check_antigravity_bridge_health)
                        if health.get("healthy"):
                            logger.info(
                                f"  [OK] {prov_name} ACP Bridge ready (tier={health.get('tier')}, transport={health.get('transport')})"
                            )
                        else:
                            logger.warning(
                                f"  [WARN] {prov_name} ACP Bridge degraded ({health.get('message')}). System will rely on fallback providers."
                            )
                        return

                    client = factory._create_client_instance(model_id, {"max_tokens": 64})
                    if client:
                        logger.info(f"  [TEST] Pinging {prov_name} (model: {model_id})...")
                        async with asyncio.timeout(ping_timeout):
                            if prov_name == "typesafe":
                                res = await client.classify_json(
                                    "ping", schema={"type": "object", "properties": {"ok": {"type": "boolean"}}}
                                )
                            else:
                                res = await client.generate("ping", temperature=0.0)
                        if res is None:
                            raise Exception("API returned None")
                        served_model = getattr(client, "last_served_model", None)
                        served_info = (
                            f" (served by: {served_model})" if served_model and served_model != model_id else ""
                        )
                        logger.info(f"  [OK] {prov_name} API is functional{served_info}")
                except TimeoutError:
                    logger.warning(
                        f"  [WARN] {prov_name} ping timed out after {ping_timeout:.1f}s. System will rely on fallback providers."
                    )
                except Exception as e:
                    logger.warning(f"  [WARN] {prov_name} ping failed: {e}. System will rely on fallback providers.")

            if ping_candidates:
                await asyncio.gather(
                    *[_ping_single_provider(p_name, m_id) for p_name, m_id in ping_candidates],
                    return_exceptions=True,
                )
        except Exception as factory_err:
            logger.error(f"  [FAIL] Error initializing API test loop: {factory_err}")
            ok = False

        # Groq model alias check
        try:
            groq_model_aliases = runtime_ops.get_groq_model_aliases()

            if providers_cfg.get("groq", {}).get("enabled", False) and any(_get_env(k) for k in ["GROQ_API_KEYS"]):
                import httpx

                groq_keys_raw = _get_env("GROQ_API_KEYS", "")
                groq_key = groq_keys_raw.split(",")[0].strip() if groq_keys_raw else ""
                if groq_key:
                    try:
                        async with httpx.AsyncClient(timeout=10.0) as http:
                            resp = await http.get(
                                "https://api.groq.com/openai/v1/models",
                                headers={"Authorization": f"Bearer {groq_key}"},
                            )
                            if resp.status_code == 200:
                                available_ids = {m["id"] for m in resp.json().get("data", [])}
                                for alias, groq_id in groq_model_aliases.items():
                                    if groq_id not in available_ids:
                                        logger.warning(
                                            f'  [WARN] Groq alias "{alias}" maps to "{groq_id}" which is NOT in Groq model list.'
                                        )
                                    else:
                                        logger.info(f'  [OK] Groq alias "{alias}" -> "{groq_id}" validated')
                    except Exception as groq_val_err:
                        logger.warning(f"  [WARN] Groq model validation failed: {groq_val_err}")
        except ImportError:
            logging.getLogger("monika.suppressed").debug("suppressed")

        return ok, warnings

    def _check_external_services(self) -> List[str]:
        warnings = []
        token = _get_env("TELEGRAM_BOT_TOKEN", "")
        if token and not str(token).startswith("your_"):
            logger.info("  [OK] Telegram bot token")
        else:
            logger.warning("  [WARN] TELEGRAM_BOT_TOKEN not set — Telegram disabled")
            warnings.append("Telegram disabled")

        if _get_env("FRED_API_KEY"):
            logger.info("  [OK] FRED API key")
        else:
            logger.warning("  [WARN] FRED_API_KEY not set — treasury yield fetcher disabled")
            warnings.append("FRED_API_KEY not set")

        return warnings

    async def _check_mt5_connection(self) -> Tuple[bool, List[str]]:
        ok = True
        warnings = []
        try:
            from monika.application.bootstrap import resolve_port
            from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

            runtime_ops = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)
            mode_desc = runtime_ops.probe_broker_library_mode()
            logger.info(f"  [OK] MetaTrader5 library available ({mode_desc})")
            test_client: Any = self.mt5_client or runtime_ops.create_broker_client(self.settings)
            if await test_client.connect():
                logger.info("  [OK] MetaTrader5 connection validated")
                xti_cfg = self.settings.get("trading", {}).get("edge_strategy", {}).get("xti_pairs_readiness", {})
                if xti_cfg.get("enabled", False):
                    brent_sym = xti_cfg.get("brent_symbol", "XBRUSD")
                    info = await test_client.get_symbol_info(brent_sym)
                    if info:
                        logger.info(f"  [OK] Brent '{brent_sym}' available — XTI dual-leg stat-arb enabled")
                    else:
                        logger.error(f"  [FAIL] Brent '{brent_sym}' NOT found on broker — disabling XTI pairs strategy")
                        self.settings.setdefault("trading", {}).setdefault("edge_strategy", {}).setdefault(
                            "xti_pairs_readiness", {}
                        )["enabled"] = False
                await test_client.disconnect()
            else:
                if self.settings.get("paper_trading", {}).get("enabled", False):
                    logger.warning("  [WARN] MetaTrader5 connection failed, but paper trading is enabled")
                else:
                    logger.error("  [FAIL] MetaTrader5 connection failed (required for live trading)")
                    ok = False
        except ImportError:
            logger.warning("  [WARN] MetaTrader5 not installed — live execution disabled")
        except Exception as e:
            logger.warning(f"  [WARN] MT5 connection check exception: {e}")
        return ok, warnings

    async def _check_tool_handlers(self) -> Tuple[bool, List[str]]:
        ok = True
        warnings = []
        try:
            from monika.application.analysis.tools.registry import default_tool_registry
            from monika.application.analysis.tools.tool_executor import ToolExecutor
            from monika.application.analysis.tools.tools_definitions import ALL_TOOLS
            from monika.application.bootstrap import resolve_port
            from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

            runtime_store = resolve_port("agent_runtime_store", AgentRuntimeStorePort)
            async with runtime_store.open_direct_tx() as raw_session:
                session: Any = raw_session
                executor = ToolExecutor(session)

            # Trigger full handler registration (decorators + module-level ToolDefinition lists)
            try:
                import monika.application.analysis.tools.domain  # noqa: F401
                import monika.application.analysis.tools.handlers  # noqa: F401
            except Exception as reg_err:
                logger.error(f"  [FAIL] Tool handler registration import: {reg_err}")
                ok = False

            domain_attrs = [
                "execution_handlers",
                "position_handlers",
                "macro_handlers",
                "sentiment_handlers",
                "technical_handlers",
            ]

            def _resolves(tool_name: str) -> bool:
                """Mirror ModularToolExecutor.execute dispatch chain (resolution only, no execution)."""
                if hasattr(type(executor), f"_tool_{tool_name}"):
                    return True
                for attr in domain_attrs:
                    dh = getattr(executor, attr, None)
                    if dh is not None and hasattr(dh, tool_name):
                        return True
                if default_tool_registry.get(tool_name) is not None:
                    return True
                if default_tool_registry.resolve_name(tool_name) != tool_name:
                    return True
                try:
                    from monika.application.analysis.tools.unified_registry import unified_tool_registry

                    if tool_name in unified_tool_registry._tools or tool_name in unified_tool_registry._aliases:
                        return True
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
                return False

            missing_handlers = [t["name"] for t in ALL_TOOLS if not _resolves(t["name"])]

            if missing_handlers:
                logger.error(
                    f"  [FAIL] Tools with no resolvable handler (schema-only, would return UnknownToolError): {missing_handlers}"
                )
                ok = False
            else:
                logger.info(f"  [OK] All {len(ALL_TOOLS)} tool schemas resolve to a handler")

            ob_ok, ob_err = runtime_store.verify_order_block_model_available()
            if ob_ok:
                logger.info("  [OK] OrderBlock model importable")
            else:
                logger.error(f"  [FAIL] OrderBlock import: {ob_err}")
                ok = False

            try:
                await runtime_store.probe_dxy_data_table(engine_override=self.db_engine)
                logger.info("  [OK] DXYData table accessible")
            except Exception as e:
                logger.warning(f"  [WARN] DXYData check: {e} (may be empty)")

        except Exception as e:
            logger.warning(f"  [WARN] Tool validation failed: {e}")

        return ok, warnings

    def _check_model_roles(self) -> Tuple[bool, List[str]]:
        ok = True
        warnings = []
        try:
            from monika.application.skills.loader import _SKILLS_DIR
            from monika.application.analytics.performance_reviewer import PERFORMANCE_NOTES_PATH
            from monika.core.paths import get_runtime_skills_dir, get_skills_dir, get_static_skills_dir

            resolved_notes = PERFORMANCE_NOTES_PATH.resolve()
            allowed_skills_dirs = [
                get_runtime_skills_dir().resolve(),
                get_skills_dir().resolve(),
                get_static_skills_dir().resolve(),
                _SKILLS_DIR.resolve(),
            ]
            if not any(resolved_notes.is_relative_to(d) for d in allowed_skills_dirs):
                logger.error(
                    f"[STARTUP CHECK FAIL] performance_notes write path {PERFORMANCE_NOTES_PATH} is not inside allowed skills read paths {allowed_skills_dirs}"
                )
                ok = False
        except Exception as e:
            logger.error(f"Performance path check failed: {e}")

        critical_roles = [
            "stage1_fundamental",
            "stage1_escalation",
            "stage2_per_asset_primary",
            "stage2_per_asset_secondary",
            "chat_telegram",
            "stage2_prescreen",
            "debate_judge",
            "coding_agent",
            "plan_architect",
            "code_reviewer",
            "repo_researcher",
            "cua_desktop_operator",
            "deep_research",
        ]
        task_roles_cfg = self.settings.get("llm", {}).get("task_roles", {})
        from monika.application.bootstrap import resolve_port
        from monika.core.config.role_profiles import ROLE_CAPABILITY_PROFILES
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        tool_bearing_roles = {r for r, prof in ROLE_CAPABILITY_PROFILES.items() if prof.allowed_tool_categories}

        runtime_ops = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)
        for role in critical_roles:
            role_cfg = task_roles_cfg.get(role, {})
            slots = ["primary"] + [f"fallback_{i}" for i in range(1, 9)]
            for slot in slots:
                model_name = role_cfg.get(slot)
                if not model_name:
                    continue
                catalog = self.settings.get("llm", {}).get("model_catalog", {})
                clean_name = model_name.split(":", 1)[1] if ":" in model_name else model_name
                if model_name not in catalog and clean_name not in catalog:
                    logger.error(
                        f'[STARTUP CHECK FAIL] task_roles.{role}.{slot}="{model_name}" not found in llm.model_catalog'
                    )
                    ok = False
                    continue
                if role in tool_bearing_roles:
                    provider = runtime_ops.resolve_model_provider(
                        settings=self.settings,
                        model_name=model_name,
                        role_cfg=role_cfg,
                        slot=slot,
                    )
                    cat_entry = catalog.get(model_name) or catalog.get(clean_name) or {}
                    explicit_tools = cat_entry.get("supports_tool_calling") if isinstance(cat_entry, dict) else None
                    if explicit_tools is False:
                        if provider == "ollama":
                            # OllamaProvider subclasses OpenAIProvider (native tool calling + XML fallback)
                            warnings.append(
                                f'task_roles.{role}.{slot}="{model_name}" (provider="ollama") '
                                f"has supports_tool_calling=false; relying on XML fallback."
                            )
                            logger.warning(f"  [WARN] {warnings[-1]}")
                        else:
                            logger.error(
                                f'[STARTUP CHECK FAIL] task_roles.{role}.{slot}="{model_name}" '
                                f'(provider="{provider}") has supports_tool_calling=false.'
                            )
                            ok = False

        try:
            import anthropic

            if _get_env("ANTHROPIC_API_KEY"):
                client = anthropic.AsyncAnthropic()
                logger.info("  [OK] Anthropic client initialized successfully")
        except Exception as e:
            logger.error(f"  [FAIL] Anthropic client init: {e}")
            ok = False

        return ok, warnings

    def _check_token_headroom(self, strict: Optional[bool] = None) -> Tuple[bool, List[str]]:
        """Verify max_tokens >= thinking_budget + min_output_reserve invariant across task_roles."""
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        report = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).validate_role_token_headroom(self.settings)
        ok = bool(report.get("ok", True))
        warnings: List[str] = []

        raw_errors = report.get("errors", [])
        errors_list = list(raw_errors) if isinstance(raw_errors, (list, tuple)) else []
        for err in errors_list:
            logger.error(f"[STARTUP CHECK FAIL] {err}")
            ok = False

        raw_conflicts = report.get("conflicts", [])
        conflicts = (
            [c for c in raw_conflicts if isinstance(c, dict)] if isinstance(raw_conflicts, (list, tuple)) else []
        )
        llm_cfg = self.settings.get("llm", {}) if isinstance(self.settings, dict) else {}
        strict_flag = (
            strict
            if strict is not None
            else bool(llm_cfg.get("strict_token_headroom", False))
            if isinstance(llm_cfg, dict)
            else False
        )
        if conflicts:
            sample = ", ".join(
                f"{c.get('role')}[{c.get('slot')}] (max_tokens={c.get('max_tokens')} < thinking={c.get('thinking_budget')}+{c.get('min_output_reserve')})"
                for c in conflicts[:5]
            )
            msg = (
                f"Detected {len(conflicts)} task_role headroom conflicts (max_tokens < thinking_budget + reserve): "
                f"{sample}"
            )
            if strict_flag:
                logger.error(f"[STARTUP CHECK FAIL] {msg}")
                ok = False
            else:
                logger.warning(f"  [WARN] {msg} (runtime auto-remediation active)")
                warnings.append(msg)

        return ok, warnings


async def run_startup_checks(settings: dict) -> bool:
    """Backward-compatible runner for all startup health checks."""
    checker = StartupChecker(settings)
    ok, _ = await checker.run_all_checks()
    return ok
