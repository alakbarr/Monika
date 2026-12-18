"""
File: src/monika/application/agent/startup_checks.py
Startup health and environment validation checks for Trading Agent.
Extracted from main.py for modularity and maintainability.
"""

import ast
import asyncio
import logging
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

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

        # 1. AST task role check (offloaded to thread to avoid blocking event loop)
        global_startup_watchdog.report_progress("startup_check_ast_roles", lease_seconds=30.0)
        role_ok, role_warns = await asyncio.to_thread(self._check_task_roles)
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
                from monika.core.paths import PACKAGE_ROOT, get_repo_root, is_packaged_runtime

                src_root = PACKAGE_ROOT if is_packaged_runtime() else (get_repo_root() / "src" / "monika")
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
                        source_text = py_file.read_text(encoding="utf-8")
                        if "get_client_for_task" not in source_text and "_get_cached_client" not in source_text:
                            continue
                        tree = ast.parse(source_text)
                    except Exception as exc:
                        logger.debug("Skipping unparseable Python file %s during role parity check: %s", py_file, exc)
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
                from monika.core.container import resolve_port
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
            from monika.application.analysis.stages.preflight_gate import EMPIRICAL_ACTIVE_MEDIANS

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
        from monika.core.config.trading_mode import resolve_trading_mode

        mode_spec = resolve_trading_mode(self.settings)
        pt_node = self.settings.get("paper_trading")
        tr_pt_node = (
            self.settings.get("trading", {}).get("paper_trading")
            if isinstance(self.settings.get("trading"), dict)
            else None
        )
        explicit_live_settings = (
            (isinstance(pt_node, dict) and pt_node.get("enabled") is False)
            or (isinstance(tr_pt_node, dict) and tr_pt_node.get("enabled") is False)
            or (pt_node is False or tr_pt_node is False)
        ) and not mode_spec.had_conflict
        env_paper = str(os.getenv("PAPER_TRADING_MODE", "")).strip().lower() in ("true", "1", "yes")
        mode_paper_arg = "--mode paper" in " ".join(sys.argv)
        is_trial_tier = os.getenv("MONIKA_TIER", "").strip().lower() == "trial"
        is_paper_trading = (
            (mode_spec.is_paper and not explicit_live_settings)
            or mode_paper_arg
            or is_trial_tier
            or is_dry_run
            or (env_paper and not explicit_live_settings)
        )
        if explicit_live_settings and env_paper and not (is_dry_run or mode_paper_arg or is_trial_tier):
            logger.error(
                "[FAIL] Conflicting trading mode: paper_trading.enabled=False in settings, "
                "but PAPER_TRADING_MODE=true in environment. Refusing silent bypass of live checks."
            )
            ok = False
            warnings.append("Conflicting PAPER_TRADING_MODE=true with live settings")

        if not mode_spec.is_paper and not is_paper_trading:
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
            mt5_exists = bool(mt5_path) and await asyncio.to_thread(os.path.exists, mt5_path)
            if not mt5_exists:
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

        tp_method = (
            self.settings.get("paper_trading", {}).get("tp_detection_method")
            or (
                self.settings.get("trading", {}).get("paper_trading", {}).get("tp_detection_method")
                if isinstance(self.settings.get("trading", {}).get("paper_trading"), dict)
                else None
            )
            or "NOT_SET"
        )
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
            from monika.core.container import resolve_port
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
            from monika.core.container import resolve_port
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

                from monika.core.container import invoke_runtime_hook
                from monika.core.paths import get_runtime_strategies_dir, get_static_strategies_dir

                StrategySynthesisScheduler = invoke_runtime_hook("get_strategy_synthesis_scheduler_cls")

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
                        except Exception as exc:
                            logger.debug("Startup synthesized strategy lint heal skipped: %s", exc)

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
                    a_stat = await runtime_store.check_and_update_budget_status(
                        tx=budget_session,
                        settings=self.settings,
                        bucket="autonomous",
                    )
                    logger.info(
                        f"  [OK] AI Budget Status: Trading MTD ${b_stat['mtd_cost']:.4f}/${b_stat['monthly_budget']:.2f} "
                        f"({b_stat['usage_pct']:.1f}%), Daily ${b_stat['daily_cost']:.4f}/${b_stat['daily_budget']:.2f} "
                        f"(Paused: {b_stat['is_paused']}); General Paused: {g_stat['is_paused']}; Autonomous Paused: {a_stat['is_paused']}"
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
        from monika.application.agent._startup_runtime_probes import check_api_keys

        return await check_api_keys(self)

    def _check_external_services(self) -> List[str]:
        from monika.application.agent._startup_runtime_probes import check_external_services

        return check_external_services(self)

    async def _check_mt5_connection(self) -> Tuple[bool, List[str]]:
        from monika.application.agent._startup_runtime_probes import check_mt5_connection

        return await check_mt5_connection(self)

    async def _check_tool_handlers(self) -> Tuple[bool, List[str]]:
        from monika.application.agent._startup_runtime_probes import check_tool_handlers

        return await check_tool_handlers(self)

    def _check_model_roles(self) -> Tuple[bool, List[str]]:
        from monika.application.agent._startup_runtime_probes import check_model_roles

        return check_model_roles(self)

    def _check_token_headroom(self, strict: Optional[bool] = None) -> Tuple[bool, List[str]]:
        from monika.application.agent._startup_runtime_probes import check_token_headroom

        return check_token_headroom(self, strict=strict)


async def run_startup_checks(settings: dict) -> bool:
    """Backward-compatible runner for all startup health checks."""
    checker = StartupChecker(settings)
    ok, _ = await checker.run_all_checks()
    return ok
