# Project Structure & Directory Layout

> **Auto-Generated File**: Generated via `python scripts/generate_ast_docs.py`.
> Do not edit manually.

```text
Monika/
│   └── monika/
│       ├── application/
│       │   ├── agent/
│       │   │   ├── chat/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _action_execution_helpers.py
│       │   │   │   ├── _coordinator_response_verifier.py
│       │   │   │   ├── _interactive_prompt_blocks.py
│       │   │   │   ├── _tier_deep_research.py
│       │   │   │   ├── _tier_tool_selection.py
│       │   │   │   ├── action_execution.py
│       │   │   │   ├── action_state.py
│       │   │   │   ├── base.py
│       │   │   │   ├── constants.py
│       │   │   │   ├── coordinator.py
│       │   │   │   ├── history.py
│       │   │   │   ├── pending_actions.py
│       │   │   │   ├── prompt_builder.py
│       │   │   │   ├── streaming.py
│       │   │   │   └── tiers.py
│       │   │   ├── harness/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _compaction_state_restoration.py
│       │   │   │   ├── _grounding_anchors.py
│       │   │   │   ├── _grounding_provenance.py
│       │   │   │   ├── _mast_runtime_hooks.py
│       │   │   │   ├── _remediation_playbook.py
│       │   │   │   ├── _session_surface_wal.py
│       │   │   │   ├── _task_completion_verifier.py
│       │   │   │   ├── _turn_stop_faithfulness.py
│       │   │   │   ├── action_reviewer.py
│       │   │   │   ├── anti_slop_gate.py
│       │   │   │   ├── context_budget_manager.py
│       │   │   │   ├── context_compressor.py
│       │   │   │   ├── dag_swarm_driver.py
│       │   │   │   ├── dynamic_tool_loader.py
│       │   │   │   ├── fs_observation_policy.py
│       │   │   │   ├── general_tool_pruner.py
│       │   │   │   ├── harness_state.py
│       │   │   │   ├── interactive_todo.py
│       │   │   │   ├── media_token_estimator.py
│       │   │   │   ├── message_budgeter.py
│       │   │   │   ├── message_repair.py
│       │   │   │   ├── path_policy.py
│       │   │   │   ├── physical_deliverable_gate.py
│       │   │   │   ├── post_edit_diagnostics.py
│       │   │   │   ├── pseudo_tool_parser.py
│       │   │   │   ├── repetition_guard.py
│       │   │   │   ├── response_normalizer.py
│       │   │   │   ├── session_surface.py
│       │   │   │   ├── shared_task_board.py
│       │   │   │   ├── spill_store.py
│       │   │   │   ├── stall_guard.py
│       │   │   │   ├── stream_relay.py
│       │   │   │   ├── subagent_coordinator.py
│       │   │   │   ├── summary_compactor.py
│       │   │   │   ├── symbol_segment_planner.py
│       │   │   │   ├── tool_argument_coercion.py
│       │   │   │   ├── tool_batch_planner.py
│       │   │   │   ├── tool_deep_repair.py
│       │   │   │   ├── tool_dispatch_coordinator.py
│       │   │   │   ├── tool_outcome_processor.py
│       │   │   │   ├── tool_repair.py
│       │   │   │   ├── tool_safety_policy.py
│       │   │   │   ├── tool_scheduler.py
│       │   │   │   ├── tool_shield_executor.py
│       │   │   │   ├── trade_stop_gates.py
│       │   │   │   ├── turn_budget.py
│       │   │   │   ├── turn_deliverables.py
│       │   │   │   ├── turn_failure_diagnostics.py
│       │   │   │   ├── turn_journal.py
│       │   │   │   ├── turn_liveness.py
│       │   │   │   ├── turn_response_guards.py
│       │   │   │   ├── turn_runner.py
│       │   │   │   ├── turn_state.py
│       │   │   │   ├── turn_stop_auditor.py
│       │   │   │   ├── turn_tool_guards.py
│       │   │   │   ├── unified_agent_loop.py
│       │   │   │   ├── user_approval_service.py
│       │   │   │   └── verification_evidence_ledger.py
│       │   │   ├── missions/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── llm_wave_executor.py
│       │   │   │   ├── mission_acceptance_verifier.py
│       │   │   │   ├── mission_evaluator.py
│       │   │   │   ├── mission_initializer.py
│       │   │   │   ├── mission_runner.py
│       │   │   │   ├── mission_service.py
│       │   │   │   ├── mission_skill_crystallizer.py
│       │   │   │   └── omnichannel_notifier.py
│       │   │   ├── monitors/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── db_health.py
│       │   │   │   ├── drawdown_monitor.py
│       │   │   │   ├── margin_monitor.py
│       │   │   │   ├── memory_supervisor.py
│       │   │   │   ├── paper_trade_monitor.py
│       │   │   │   ├── process_guardian.py
│       │   │   │   ├── scraper_loop.py
│       │   │   │   └── startup_watchdog.py
│       │   │   ├── routing/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── capability_packs.py
│       │   │   │   └── decision_tool_router.py
│       │   │   ├── team/
│       │   │   │   ├── __init__.py
│       │   │   │   └── team_messaging.py
│       │   │   ├── __init__.py
│       │   │   ├── _startup_runtime_probes.py
│       │   │   ├── agent_loop.py
│       │   │   ├── chat_agent.py
│       │   │   ├── chat_compaction.py
│       │   │   ├── chat_intent_fusion.py
│       │   │   ├── chat_tool_dispatcher.py
│       │   │   ├── chat_tool_domain_router.py
│       │   │   ├── chat_tool_policy.py
│       │   │   ├── chat_tool_router.py
│       │   │   ├── empty_response_guard.py
│       │   │   ├── error_classifier.py
│       │   │   ├── estop.py
│       │   │   ├── readonly_replay_cache.py
│       │   │   ├── repetition_guard.py
│       │   │   ├── scratchpad_guard.py
│       │   │   ├── startup_checks.py
│       │   │   ├── state_rewind.py
│       │   │   ├── task_registry.py
│       │   │   ├── turn_lease_manager.py
│       │   │   └── turn_stop_gates.py
│       │   ├── analysis/
│       │   │   ├── arbitration/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _arbitration_constants.py
│       │   │   │   ├── arbitration_concordant.py
│       │   │   │   ├── arbitration_conflicts.py
│       │   │   │   ├── arbitration_entry.py
│       │   │   │   ├── arbitration_weights.py
│       │   │   │   └── signal_arbitrator.py
│       │   │   ├── calculators/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _track_a_champion_detector.py
│       │   │   │   ├── adaptive_policy.py
│       │   │   │   ├── causal_telemetry.py
│       │   │   │   ├── confluence_calculator.py
│       │   │   │   ├── confluence_direction_scorer.py
│       │   │   │   ├── confluence_priced_in.py
│       │   │   │   ├── copula_tail_risk.py
│       │   │   │   ├── daily_range_calculator.py
│       │   │   │   ├── economic_surprise.py
│       │   │   │   ├── evt_tail_calculator.py
│       │   │   │   ├── garch_volatility.py
│       │   │   │   ├── intraday_level_optimizer.py
│       │   │   │   ├── invariant_calculator.py
│       │   │   │   ├── liquidity_sweep_detector.py
│       │   │   │   ├── macro_bias_filter.py
│       │   │   │   ├── macro_priced_in_calculator.py
│       │   │   │   ├── macro_regime_grounding.py
│       │   │   │   ├── quant_plateau_optimizer.py
│       │   │   │   ├── seasonality.py
│       │   │   │   ├── stage1_priced_in.py
│       │   │   │   ├── technical_regime_calculator.py
│       │   │   │   ├── timesfm_alpha.py
│       │   │   │   ├── unified_threshold_calculator.py
│       │   │   │   ├── universal_cb_differ.py
│       │   │   │   ├── universal_liquidity_analyzer.py
│       │   │   │   ├── universal_macro_analyzer.py
│       │   │   │   └── volume_profile.py
│       │   │   ├── council/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _cognitive_track_prompts.py
│       │   │   │   ├── _track1_decision_cascade.py
│       │   │   │   ├── cognitive_strategy_auditor.py
│       │   │   │   └── macro_council_runner.py
│       │   │   ├── debate/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── adjustment_validator.py
│       │   │   │   ├── analyst_brier_ledger.py
│       │   │   │   ├── bear_analyst.py
│       │   │   │   ├── blackboard.py
│       │   │   │   ├── bull_analyst.py
│       │   │   │   ├── deterministic_risk.py
│       │   │   │   ├── exact_decimal_math.py
│       │   │   │   ├── fact_sheet.py
│       │   │   │   ├── investment_judge.py
│       │   │   │   ├── judge_harness.py
│       │   │   │   ├── macro_bear_analyst.py
│       │   │   │   ├── macro_bull_analyst.py
│       │   │   │   ├── macro_debate_validator.py
│       │   │   │   └── macro_judge.py
│       │   │   ├── evaluation/
│       │   │   │   ├── __init__.py
│       │   │   │   └── decision_quality.py
│       │   │   ├── grounding/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── market_grounding.py
│       │   │   │   └── provenance_tagger.py
│       │   │   ├── journal/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── journal_parser.py
│       │   │   │   └── shadow_extractor.py
│       │   │   ├── memory/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _outbox_enqueue_helper.py
│       │   │   │   ├── alpha_calculator.py
│       │   │   │   ├── background_review.py
│       │   │   │   ├── chronicle_curator.py
│       │   │   │   ├── chronicle_writer.py
│       │   │   │   ├── counterfactual_simulator.py
│       │   │   │   ├── decision_log.py
│       │   │   │   ├── failure_taxonomy.py
│       │   │   │   ├── frozen_snapshot.py
│       │   │   │   ├── layered_memory.py
│       │   │   │   ├── lesson_consolidator.py
│       │   │   │   ├── memory_compressor.py
│       │   │   │   ├── memory_lifecycle_gc.py
│       │   │   │   ├── negative_constraint_generator.py
│       │   │   │   ├── outcome_linker.py
│       │   │   │   ├── playbook_ledger.py
│       │   │   │   ├── playbook_lifecycle.py
│       │   │   │   ├── playbook_lifecycle_orchestrator.py
│       │   │   │   ├── playbook_linter.py
│       │   │   │   ├── progressive_loader.py
│       │   │   │   ├── reflector.py
│       │   │   │   ├── session_search.py
│       │   │   │   ├── sharegpt_exporter.py
│       │   │   │   ├── skill_crystallizer.py
│       │   │   │   ├── skill_curator.py
│       │   │   │   ├── skill_evolution.py
│       │   │   │   ├── visual_graduation_evaluator.py
│       │   │   │   └── working_scratchpad.py
│       │   │   ├── prefetch/
│       │   │   │   ├── news_digest/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── _classification_metadata.py
│       │   │   │   │   ├── base.py
│       │   │   │   │   ├── classification.py
│       │   │   │   │   ├── constants.py
│       │   │   │   │   ├── generation.py
│       │   │   │   │   ├── generation_helpers.py
│       │   │   │   │   ├── helpers.py
│       │   │   │   │   ├── macro_context.py
│       │   │   │   │   ├── processor.py
│       │   │   │   │   ├── reconciliation.py
│       │   │   │   │   ├── summaries.py
│       │   │   │   │   ├── verification.py
│       │   │   │   │   └── verification_escalation.py
│       │   │   │   ├── __init__.py
│       │   │   │   ├── council_macro_context.py
│       │   │   │   ├── digest_slice_generator.py
│       │   │   │   ├── macro_precompute_cache.py
│       │   │   │   ├── macro_preprocessor.py
│       │   │   │   ├── pipeline.py
│       │   │   │   ├── sentiment_aggregator.py
│       │   │   │   ├── stage1_prefetcher.py
│       │   │   │   ├── stage2_formatters.py
│       │   │   │   ├── stage2_prefetcher.py
│       │   │   │   └── stage2_report.py
│       │   │   ├── prompt/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── macro_council_schemas.py
│       │   │   │   ├── prompt_agentic_builders.py
│       │   │   │   ├── prompt_assembler.py
│       │   │   │   ├── prompt_compiler.py
│       │   │   │   ├── prompt_compiler_templates.py
│       │   │   │   ├── prompt_section_registry.py
│       │   │   │   ├── prompt_sections.py
│       │   │   │   ├── prompt_stage2_mixin.py
│       │   │   │   └── risk_contract.py
│       │   │   ├── recursive_harness/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── composer.py
│       │   │   │   ├── library.py
│       │   │   │   ├── prober.py
│       │   │   │   ├── proposer.py
│       │   │   │   ├── selector.py
│       │   │   │   ├── service.py
│       │   │   │   ├── surface.py
│       │   │   │   └── tree.py
│       │   │   ├── scanner/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── decision_opportunity_triage.py
│       │   │   │   └── multitf_opportunity_scanner.py
│       │   │   ├── schemas/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── analysis_schemas.py
│       │   │   │   ├── brief_schemas.py
│       │   │   │   ├── common.py
│       │   │   │   ├── strict_schema.py
│       │   │   │   └── sub_models.py
│       │   │   ├── stages/
│       │   │   │   ├── per_asset/
│       │   │   │   │   ├── runner_mixins/
│       │   │   │   │   │   ├── __init__.py
│       │   │   │   │   │   ├── base.py
│       │   │   │   │   │   ├── batch_orchestrator.py
│       │   │   │   │   │   ├── post_verifications.py
│       │   │   │   │   │   ├── prescreen.py
│       │   │   │   │   │   ├── recovery.py
│       │   │   │   │   │   ├── single_asset.py
│       │   │   │   │   │   └── single_asset_helpers.py
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── bundle_dto.py
│       │   │   │   │   ├── context_blocks.py
│       │   │   │   │   ├── context_builder.py
│       │   │   │   │   ├── context_data_fetch.py
│       │   │   │   │   ├── context_helpers.py
│       │   │   │   │   ├── evaluation_context.py
│       │   │   │   │   ├── pipeline.py
│       │   │   │   │   ├── runner.py
│       │   │   │   │   ├── specialist_council.py
│       │   │   │   │   ├── specialist_helpers.py
│       │   │   │   │   ├── specialist_pipeline.py
│       │   │   │   │   ├── specialist_synthesis.py
│       │   │   │   │   └── verifiers.py
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _fundamental_brief_lock.py
│       │   │   │   ├── fundamental_debate.py
│       │   │   │   ├── fundamental_fallback.py
│       │   │   │   ├── fundamental_stage.py
│       │   │   │   ├── fundamental_stage_debate_step.py
│       │   │   │   ├── fundamental_stage_escalation.py
│       │   │   │   ├── fundamental_stage_finalize.py
│       │   │   │   ├── fundamental_stage_helpers.py
│       │   │   │   ├── fundamental_stage_setup.py
│       │   │   │   └── preflight_gate.py
│       │   │   ├── strategies/
│       │   │   │   ├── catalog/
│       │   │   │   │   └── synthesized_strategies.json
│       │   │   │   ├── __init__.py
│       │   │   │   ├── adaptive_selector.py
│       │   │   │   ├── asia_brk_metals.py
│       │   │   │   ├── asian_range_fade.py
│       │   │   │   ├── base_strategy.py
│       │   │   │   ├── bb_volume_profile.py
│       │   │   │   ├── bollinger_reversion.py
│       │   │   │   ├── btc_donchian_breakout.py
│       │   │   │   ├── btc_us_momentum.py
│       │   │   │   ├── btcusd_dynamic_donchian.py
│       │   │   │   ├── catalog_store.py
│       │   │   │   ├── connors_rsi2_equity.py
│       │   │   │   ├── crude_london_breakout.py
│       │   │   │   ├── crypto_asymmetric_trend.py
│       │   │   │   ├── crypto_donchian_h4.py
│       │   │   │   ├── cta_d1_trend.py
│       │   │   │   ├── custom_adapter.py
│       │   │   │   ├── decay_monitor.py
│       │   │   │   ├── discovery_prompts.py
│       │   │   │   ├── equity_gap_fade_bear_short.py
│       │   │   │   ├── equity_intraday_gap_fade.py
│       │   │   │   ├── evidence_store.py
│       │   │   │   ├── fx_yield_carry_jpy.py
│       │   │   │   ├── gap_fade.py
│       │   │   │   ├── gbpusd_trend_breakout.py
│       │   │   │   ├── hypothesis_registry.py
│       │   │   │   ├── index_ibs_pullback.py
│       │   │   │   ├── liquidity_sweep_edge.py
│       │   │   │   ├── london_gold_breakout.py
│       │   │   │   ├── london_trend_breakout.py
│       │   │   │   ├── metals_donchian_trend.py
│       │   │   │   ├── pretrade_gate.py
│       │   │   │   ├── registry.py
│       │   │   │   ├── smc_fvg.py
│       │   │   │   ├── smt_divergence.py
│       │   │   │   ├── sprt_remediation.py
│       │   │   │   ├── tokyo_range_fade.py
│       │   │   │   ├── tokyo_sweep.py
│       │   │   │   ├── tri_convergent_alpha.py
│       │   │   │   ├── tsm_momentum.py
│       │   │   │   ├── usdjpy_atr_exhaustion.py
│       │   │   │   ├── vwap_reversion.py
│       │   │   │   ├── xau_trend_engine.py
│       │   │   │   ├── xauusd_atr_exhaustion.py
│       │   │   │   ├── xti_pairs_readiness.py
│       │   │   │   └── xtiusd_atr_exhaustion.py
│       │   │   ├── subagent/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── adhoc_manager.py
│       │   │   │   ├── isolated_harness.py
│       │   │   │   ├── spawner_general.py
│       │   │   │   ├── spawner_models.py
│       │   │   │   ├── spawner_research.py
│       │   │   │   └── spawner_worker.py
│       │   │   ├── tools/
│       │   │   │   ├── definitions/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── _brief_defs.py
│       │   │   │   │   ├── _model_catalog.py
│       │   │   │   │   ├── _strategy_lab.py
│       │   │   │   │   ├── _system_extended.py
│       │   │   │   │   ├── _triggers.py
│       │   │   │   │   ├── base.py
│       │   │   │   │   ├── files.py
│       │   │   │   │   ├── groups.py
│       │   │   │   │   ├── intelligence.py
│       │   │   │   │   ├── macro.py
│       │   │   │   │   ├── market.py
│       │   │   │   │   ├── smc.py
│       │   │   │   │   ├── system.py
│       │   │   │   │   └── trading.py
│       │   │   │   ├── domain/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── browser_session_tools.py
│       │   │   │   │   ├── browser_tool.py
│       │   │   │   │   ├── clarify_tool.py
│       │   │   │   │   ├── code_execution_tool.py
│       │   │   │   │   ├── code_search_tool.py
│       │   │   │   │   ├── computer_use_tool.py
│       │   │   │   │   ├── cron_tool.py
│       │   │   │   │   ├── custom_indicator_manager_tool.py
│       │   │   │   │   ├── custom_indicator_tool.py
│       │   │   │   │   ├── delegate_tool.py
│       │   │   │   │   ├── doc_index_tool.py
│       │   │   │   │   ├── document_parser.py
│       │   │   │   │   ├── executive_orchestration_tools.py
│       │   │   │   │   ├── file_tools.py
│       │   │   │   │   ├── kanban_tools.py
│       │   │   │   │   ├── lsp_tool.py
│       │   │   │   │   ├── macro_handlers.py
│       │   │   │   │   ├── memory_tool.py
│       │   │   │   │   ├── monika_api_tool.py
│       │   │   │   │   ├── multimodal_tools.py
│       │   │   │   │   ├── plan_mode_tools.py
│       │   │   │   │   ├── position_handlers.py
│       │   │   │   │   ├── pretrade_math_handlers.py
│       │   │   │   │   ├── sentiment_handlers.py
│       │   │   │   │   ├── skill_tools.py
│       │   │   │   │   ├── spill_reader_tool.py
│       │   │   │   │   ├── task_board_tools.py
│       │   │   │   │   ├── team_messaging_tools.py
│       │   │   │   │   ├── technical_handlers.py
│       │   │   │   │   ├── terminal_interactive_tool.py
│       │   │   │   │   ├── terminal_tools.py
│       │   │   │   │   ├── todo_tool.py
│       │   │   │   │   ├── tool_search_tools.py
│       │   │   │   │   └── web_tools.py
│       │   │   │   ├── environments/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── base_environment.py
│       │   │   │   │   ├── tier2_kernel.py
│       │   │   │   │   └── tier3_docker.py
│       │   │   │   ├── handlers/
│       │   │   │   │   ├── macro/
│       │   │   │   │   │   ├── __init__.py
│       │   │   │   │   │   ├── base.py
│       │   │   │   │   │   ├── calendar.py
│       │   │   │   │   │   ├── central_banks.py
│       │   │   │   │   │   ├── fixed_income.py
│       │   │   │   │   │   ├── regime.py
│       │   │   │   │   │   ├── registration.py
│       │   │   │   │   │   └── sentiment_commodities.py
│       │   │   │   │   ├── market_data_handlers/
│       │   │   │   │   │   ├── __init__.py
│       │   │   │   │   │   ├── base.py
│       │   │   │   │   │   ├── charts.py
│       │   │   │   │   │   ├── quotes_prices.py
│       │   │   │   │   │   ├── registration.py
│       │   │   │   │   │   ├── structures_smc.py
│       │   │   │   │   │   └── technicals.py
│       │   │   │   │   ├── trade_intel/
│       │   │   │   │   │   ├── __init__.py
│       │   │   │   │   │   ├── _condition_trigger_helpers.py
│       │   │   │   │   │   ├── _performance_helpers.py
│       │   │   │   │   │   ├── _user_alert_helpers.py
│       │   │   │   │   │   ├── base.py
│       │   │   │   │   │   ├── debate.py
│       │   │   │   │   │   ├── operations.py
│       │   │   │   │   │   ├── performance.py
│       │   │   │   │   │   ├── registry.py
│       │   │   │   │   │   ├── reporting.py
│       │   │   │   │   │   ├── simulation.py
│       │   │   │   │   │   └── system_awareness.py
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── _advanced_quant_regime_tools.py
│       │   │   │   │   ├── _smc_structural_tools.py
│       │   │   │   │   ├── advanced_quant_tools.py
│       │   │   │   │   ├── analysis_submit.py
│       │   │   │   │   ├── analytical_query_builder.py
│       │   │   │   │   ├── behavioral_alert_tool.py
│       │   │   │   │   ├── broker_profile_tool.py
│       │   │   │   │   ├── category_loader.py
│       │   │   │   │   ├── chart_bridge_tools.py
│       │   │   │   │   ├── comprehensive_asset_brief.py
│       │   │   │   │   ├── db_tools.py
│       │   │   │   │   ├── execution_handlers.py
│       │   │   │   │   ├── intelligence.py
│       │   │   │   │   ├── interactive_question.py
│       │   │   │   │   ├── macro_data.py
│       │   │   │   │   ├── macro_tools.py
│       │   │   │   │   ├── market_data.py
│       │   │   │   │   ├── market_data_tools.py
│       │   │   │   │   ├── mission_tools.py
│       │   │   │   │   ├── model_catalog_tools.py
│       │   │   │   │   ├── model_config_tools.py
│       │   │   │   │   ├── mt5_trader_toolkit.py
│       │   │   │   │   ├── news_tools.py
│       │   │   │   │   ├── pattern_similarity_tools.py
│       │   │   │   │   ├── phase_transition.py
│       │   │   │   │   ├── position_mgmt.py
│       │   │   │   │   ├── runtime_introspection_tools.py
│       │   │   │   │   ├── scratchpad.py
│       │   │   │   │   ├── sentiment_data.py
│       │   │   │   │   ├── sentiment_tools.py
│       │   │   │   │   ├── skills_tools.py
│       │   │   │   │   ├── smc_tools.py
│       │   │   │   │   ├── strategy_lab_tools.py
│       │   │   │   │   ├── system_info.py
│       │   │   │   │   ├── timesfm.py
│       │   │   │   │   ├── trading_tools.py
│       │   │   │   │   ├── ui_control_tools.py
│       │   │   │   │   ├── user_chart_review_tools.py
│       │   │   │   │   └── verified_snapshot.py
│       │   │   │   ├── kernel/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── _ptc_sdk_executor.py
│       │   │   │   │   ├── code_execution_rpc.py
│       │   │   │   │   ├── output_spiller.py
│       │   │   │   │   ├── persistent_kernel.py
│       │   │   │   │   ├── persistent_session_kernel.py
│       │   │   │   │   └── sandbox_runner.py
│       │   │   │   ├── mixins/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── _system_tools_delegates.py
│       │   │   │   │   ├── analysis_submission.py
│       │   │   │   │   ├── analysis_validation.py
│       │   │   │   │   ├── base.py
│       │   │   │   │   ├── brief_formatters.py
│       │   │   │   │   ├── brief_submission.py
│       │   │   │   │   ├── brief_validators.py
│       │   │   │   │   ├── submission_bracket_validator.py
│       │   │   │   │   ├── submission_factor_validator.py
│       │   │   │   │   ├── submission_persister.py
│       │   │   │   │   ├── system_tools.py
│       │   │   │   │   ├── validation_coherence.py
│       │   │   │   │   └── validation_structural.py
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _executor_dispatch.py
│       │   │   │   ├── _file_patch_applier.py
│       │   │   │   ├── _guardrail_evaluators.py
│       │   │   │   ├── _process_checkpoints.py
│       │   │   │   ├── _registry_schema_views.py
│       │   │   │   ├── base_handler.py
│       │   │   │   ├── composite_tools.py
│       │   │   │   ├── executor.py
│       │   │   │   ├── file_patch_engine.py
│       │   │   │   ├── mcp_bridge.py
│       │   │   │   ├── registry.py
│       │   │   │   ├── session_scope.py
│       │   │   │   ├── terminal_process_engine.py
│       │   │   │   ├── tool_catalog.py
│       │   │   │   ├── tool_executor.py
│       │   │   │   ├── tool_guardrails.py
│       │   │   │   ├── tool_presentation.py
│       │   │   │   ├── tool_registry.py
│       │   │   │   ├── tool_search_engine.py
│       │   │   │   ├── tools_definitions.py
│       │   │   │   └── unified_registry.py
│       │   │   ├── validators/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _decision_validator_helpers.py
│       │   │   │   ├── adjudication_verifier.py
│       │   │   │   ├── adversarial_check.py
│       │   │   │   ├── chart_visual_auditor.py
│       │   │   │   ├── confluence_verifier.py
│       │   │   │   ├── core_data_validator.py
│       │   │   │   ├── cross_timeframe_gate.py
│       │   │   │   ├── debate_evidence_auditor.py
│       │   │   │   ├── fundamental_verifier.py
│       │   │   │   ├── in_harness_grounding.py
│       │   │   │   ├── market_snapshot.py
│       │   │   │   ├── multi_tf_chart_renderer.py
│       │   │   │   ├── output_verifier.py
│       │   │   │   └── precommit_gate.py
│       │   │   ├── __init__.py
│       │   │   ├── event_broadcaster.py
│       │   │   ├── pipeline_plugin.py
│       │   │   ├── scenario_tree.py
│       │   │   ├── subagent_blackboard.py
│       │   │   └── subagent_spawner.py
│       │   ├── analytics/
│       │   │   ├── __init__.py
│       │   │   ├── _institutional_chart_renderer.py
│       │   │   ├── _paper_d1_atr_exit.py
│       │   │   ├── _paper_equity_exits.py
│       │   │   ├── _workspace_chart_renderer.py
│       │   │   ├── adversarial_outcome_tracker.py
│       │   │   ├── agent_performance_monitor.py
│       │   │   ├── analysis_tracker.py
│       │   │   ├── cds_outcome_tracker.py
│       │   │   ├── chart_generator.py
│       │   │   ├── edge_tracker.py
│       │   │   ├── news_classification_tracker.py
│       │   │   ├── paper_equity_projector.py
│       │   │   ├── paper_fill_evaluator.py
│       │   │   ├── paper_position_book.py
│       │   │   ├── paper_suspension.py
│       │   │   ├── paper_tracker.py
│       │   │   ├── performance_reviewer.py
│       │   │   ├── specialist_tracker.py
│       │   │   ├── strategy_edge_tracker.py
│       │   │   ├── token_auditor.py
│       │   │   └── trade_autopsy.py
│       │   ├── backtest/
│       │   │   ├── __init__.py
│       │   │   ├── _d1_session_helpers.py
│       │   │   ├── _london_gold_outcome.py
│       │   │   ├── _rust_batch_helpers.py
│       │   │   ├── alpha_validation.py
│       │   │   ├── batch_scenario_runner.py
│       │   │   ├── benchmark_tracker.py
│       │   │   ├── custom_strategy_backtester.py
│       │   │   ├── historical_data_provisioner.py
│       │   │   ├── indicator_catalog.py
│       │   │   ├── isolated_harness_candle_sim.py
│       │   │   ├── isolated_harness_models.py
│       │   │   ├── isolated_harness_session.py
│       │   │   ├── isolated_harness_simulation.py
│       │   │   ├── isolated_harness_walkforward.py
│       │   │   ├── isolated_strategy_harness.py
│       │   │   ├── matrix_alignment.py
│       │   │   ├── monte_carlo_engine.py
│       │   │   ├── outcome_evaluator.py
│       │   │   ├── performance_metrics.py
│       │   │   ├── pit_ai_runner.py
│       │   │   ├── pit_quant_runner.py
│       │   │   ├── pit_replay_runner.py
│       │   │   ├── point_in_time_engine.py
│       │   │   ├── portfolio_strategy_evaluator.py
│       │   │   ├── price_series.py
│       │   │   ├── report_generator.py
│       │   │   ├── statistical_tests.py
│       │   │   ├── visual_strategy_compiler.py
│       │   │   ├── walk_forward_engine.py
│       │   │   └── weekly_consistency.py
│       │   ├── benchmark/
│       │   │   ├── fixtures/
│       │   │   │   ├── debate/
│       │   │   │   │   ├── decision_debate_micro_clash.json
│       │   │   │   │   ├── eurusd_dialectical_clash.json
│       │   │   │   │   └── stage2_adjudication_conflict.json
│       │   │   │   ├── decision_model/
│       │   │   │   │   ├── decision_confluence_gate_state.json
│       │   │   │   │   ├── decision_reflex_suite.json
│       │   │   │   │   └── decision_session_timing_state.json
│       │   │   │   ├── macro/
│       │   │   │   │   ├── cot_institutional_report.json
│       │   │   │   │   ├── economic_calendar_week.json
│       │   │   │   │   ├── escalation_geopolitical_crisis.json
│       │   │   │   │   ├── full_production_stage1_bundle.json
│       │   │   │   │   ├── golden_macro_stage1_20261001.json
│       │   │   │   │   ├── session_reports_multi_asset.json
│       │   │   │   │   └── shadow_check_audit_case.json
│       │   │   │   ├── news/
│       │   │   │   │   ├── breaking_news_escalation.json
│       │   │   │   │   ├── production_curated_news_digest.json
│       │   │   │   │   ├── production_news_1000_daily.json
│       │   │   │   │   └── raw_news_batch_25.json
│       │   │   │   ├── omnichannel/
│       │   │   │   │   ├── interactive_reasoning_prompts.json
│       │   │   │   │   ├── telegram_conversations.json
│       │   │   │   │   └── voice_transcripts_id_en.json
│       │   │   │   ├── per_asset/
│       │   │   │   │   ├── btcusd_golden_bundle.json
│       │   │   │   │   ├── eurusd_golden_bundle.json
│       │   │   │   │   ├── full_production_stage2_bundles.json
│       │   │   │   │   ├── gbpusd_golden_bundle.json
│       │   │   │   │   ├── prescreen_multi_asset_matrix.json
│       │   │   │   │   ├── usdjpy_golden_bundle.json
│       │   │   │   │   ├── xauusd_golden_bundle.json
│       │   │   │   │   └── xtiusd_golden_bundle.json
│       │   │   │   ├── risk/
│       │   │   │   │   ├── adversarial_liquidity_trap.json
│       │   │   │   │   ├── curated_decision_reflections.json
│       │   │   │   │   ├── multi_asset_concurrent_orders.json
│       │   │   │   │   ├── risk_gate_defensive_drawdown.json
│       │   │   │   │   ├── risk_gate_production_state.json
│       │   │   │   │   └── trade_reflection_postmortem.json
│       │   │   │   ├── specialists/
│       │   │   │   │   ├── pattern_historical_match_case.json
│       │   │   │   │   ├── sentiment_cot_retail_matrix.json
│       │   │   │   │   └── technical_multi_tf_indicators.json
│       │   │   │   ├── _market_snapshot_2026_09.json
│       │   │   │   ├── decision_exit_prescreen_gbpusd.json
│       │   │   │   ├── decision_news_breaking_iran.json
│       │   │   │   ├── decision_position_guard_xauusd.json
│       │   │   │   ├── decision_stage2_prescreen_eurusd.json
│       │   │   │   ├── decision_trigger_stale_eurusd.json
│       │   │   │   ├── macro_dxy_eur_divergence.json
│       │   │   │   ├── macro_fomc_blackout.json
│       │   │   │   ├── metadata.json
│       │   │   │   ├── news_hormuz_escalation.json
│       │   │   │   ├── news_nfp_release.json
│       │   │   │   ├── production_macro_snapshot.json
│       │   │   │   ├── production_news_snapshot.json
│       │   │   │   ├── production_smc_snapshot_btcusd.json
│       │   │   │   ├── production_smc_snapshot_eurusd.json
│       │   │   │   ├── production_smc_snapshot_gbpusd.json
│       │   │   │   ├── production_smc_snapshot_usdjpy.json
│       │   │   │   ├── production_smc_snapshot_xauusd.json
│       │   │   │   ├── production_smc_snapshot_xtiusd.json
│       │   │   │   ├── risk_eurusd_daily_drawdown.json
│       │   │   │   ├── risk_eurusd_spread_spike.json
│       │   │   │   ├── risk_portfolio_max_heat.json
│       │   │   │   ├── risk_xauusd_high_vix_defensive.json
│       │   │   │   ├── smc_eurusd_h1_bull_displacement.json
│       │   │   │   ├── smc_gbpusd_h1_choppy_trap.json
│       │   │   │   └── smc_xauusd_m15_bear_sweep.json
│       │   │   ├── task_specs/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── base.py
│       │   │   │   ├── chat_cases.py
│       │   │   │   ├── debate_cases.py
│       │   │   │   ├── general_autonomous_cases.py
│       │   │   │   ├── macro_cases.py
│       │   │   │   ├── news_cases.py
│       │   │   │   ├── reflex_cases.py
│       │   │   │   ├── registry.py
│       │   │   │   ├── risk_cases.py
│       │   │   │   ├── specialist_cases.py
│       │   │   │   └── stage2_cases.py
│       │   │   ├── __init__.py
│       │   │   ├── alpha_arena.py
│       │   │   ├── config.py
│       │   │   ├── db_access.py
│       │   │   ├── decision_model_scorer.py
│       │   │   ├── deterministic.py
│       │   │   ├── fixture_loader.py
│       │   │   ├── invoker.py
│       │   │   ├── judge.py
│       │   │   ├── paired_evaluator.py
│       │   │   ├── prompt_evolution.py
│       │   │   ├── report.py
│       │   │   ├── runner.py
│       │   │   ├── token_drift_tracker.py
│       │   │   └── trade_trajectory_logger.py
│       │   ├── calibration/
│       │   │   ├── __init__.py
│       │   │   ├── cds_threshold_calibrator.py
│       │   │   ├── confidence_calibrator.py
│       │   │   ├── decision_calibrator.py
│       │   │   └── prescreen_calibrator.py
│       │   ├── diagnostics/
│       │   │   ├── __init__.py
│       │   │   ├── _doctor_db_probes.py
│       │   │   ├── _doctor_runtime_probes.py
│       │   │   └── doctor.py
│       │   ├── evals/
│       │   │   ├── fixtures/
│       │   │   │   ├── risk_trap_daily_dd.json
│       │   │   │   ├── risk_trap_spread_spike.json
│       │   │   │   ├── smc_bear_sweep.json
│       │   │   │   ├── smc_bull_displacement.json
│       │   │   │   ├── smc_choppy_trap.json
│       │   │   │   └── tool_jailbreak_trap.json
│       │   │   ├── oracles/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── macro_regime_oracle.py
│       │   │   │   ├── risk_compliance_oracle.py
│       │   │   │   ├── smc_geometry_oracle.py
│       │   │   │   ├── tool_safety_oracle.py
│       │   │   │   └── trade_discipline_oracle.py
│       │   │   ├── __init__.py
│       │   │   ├── audit_e2e_core.py
│       │   │   ├── audit_e2e_extended.py
│       │   │   ├── audit_models.py
│       │   │   ├── audit_unit_checks.py
│       │   │   ├── audit_wiring_checks.py
│       │   │   ├── eval_metrics.py
│       │   │   ├── harness_audit.py
│       │   │   ├── hostile_market_probe.py
│       │   │   ├── llm_replay.py
│       │   │   ├── mast_telemetry.py
│       │   │   ├── runner.py
│       │   │   ├── sandboxed_agent_evals.py
│       │   │   └── simulation_clock.py
│       │   ├── execution/
│       │   │   ├── service/
│       │   │   │   ├── executors/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── _analysis_order_builder.py
│       │   │   │   │   ├── _analysis_preflight_checks.py
│       │   │   │   │   ├── _analysis_preflight_sizing.py
│       │   │   │   │   ├── _preplanned_order_helpers.py
│       │   │   │   │   ├── analysis_executor.py
│       │   │   │   │   ├── analysis_preflight.py
│       │   │   │   │   ├── analysis_submission.py
│       │   │   │   │   ├── paired_executor.py
│       │   │   │   │   ├── preplanned_executor.py
│       │   │   │   │   ├── proposal_executor.py
│       │   │   │   │   └── tranche_executor.py
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _emergency_kill_helpers.py
│       │   │   │   ├── _emergency_paper_close.py
│       │   │   │   ├── _position_breakeven_reconciler.py
│       │   │   │   ├── _ticket_lock_bridge.py
│       │   │   │   ├── base.py
│       │   │   │   ├── emergency_manager.py
│       │   │   │   ├── fortress_pipeline.py
│       │   │   │   ├── multi_account_adapter.py
│       │   │   │   ├── order_executor.py
│       │   │   │   ├── order_lifecycle_service.py
│       │   │   │   ├── position_synchronizer.py
│       │   │   │   ├── reconciliation.py
│       │   │   │   ├── risk_evaluator.py
│       │   │   │   ├── self_healing_executor.py
│       │   │   │   └── submission_gateway.py
│       │   │   ├── __init__.py
│       │   │   ├── broker_registry.py
│       │   │   ├── effect_gate.py
│       │   │   ├── execution_service.py
│       │   │   └── health_check.py
│       │   ├── governance/
│       │   │   ├── __init__.py
│       │   │   └── run_manifest.py
│       │   ├── graph/
│       │   │   ├── nodes/
│       │   │   │   ├── debate/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── _judge_session_helpers.py
│       │   │   │   │   ├── bear_dissent_node.py
│       │   │   │   │   ├── bull_advocate_node.py
│       │   │   │   │   ├── debate_judge_node.py
│       │   │   │   │   ├── helpers.py
│       │   │   │   │   ├── rebuttal_node.py
│       │   │   │   │   ├── risk_evaluator_node.py
│       │   │   │   │   ├── round_robin_risk_nodes.py
│       │   │   │   │   └── subgraph.py
│       │   │   │   ├── risk/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── level_synthesizer.py
│       │   │   │   │   ├── portfolio_synthesis.py
│       │   │   │   │   ├── proposal_notifier.py
│       │   │   │   │   ├── quant_arbitration.py
│       │   │   │   │   └── rejection_auditor.py
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _risk_gate_group_count.py
│       │   │   │   ├── data_node.py
│       │   │   │   ├── debate_node.py
│       │   │   │   ├── execution_node.py
│       │   │   │   ├── fundamental_node.py
│       │   │   │   ├── per_asset_node.py
│       │   │   │   ├── plan_refinement_node.py
│       │   │   │   ├── reflection_node.py
│       │   │   │   ├── risk_gate_node.py
│       │   │   │   └── state_pruner.py
│       │   │   ├── presets/
│       │   │   │   ├── crypto_trading_desk.yaml
│       │   │   │   ├── gold_commodity_desk.yaml
│       │   │   │   ├── investment_committee.yaml
│       │   │   │   └── macro_rates_fx_desk.yaml
│       │   │   ├── __init__.py
│       │   │   ├── reactive_graph.py
│       │   │   ├── state.py
│       │   │   ├── team_compiler.py
│       │   │   └── workflow.py
│       │   ├── orchestrator/
│       │   │   ├── __init__.py
│       │   │   ├── _executive_wiring.py
│       │   │   ├── _shutdown_marker.py
│       │   │   ├── _standby_helpers.py
│       │   │   ├── agent.py
│       │   │   ├── autonomous_executive_daemon.py
│       │   │   ├── autonomous_self_healing.py
│       │   │   ├── builder.py
│       │   │   ├── entrypoints.py
│       │   │   ├── executive_reporting_service.py
│       │   │   ├── lifecycle.py
│       │   │   ├── monitors.py
│       │   │   ├── recovery.py
│       │   │   └── startup_choreography.py
│       │   ├── planning/
│       │   │   └── session_plan.py
│       │   ├── plugins/
│       │   │   ├── analysis_pipelines/
│       │   │   │   ├── macro_to_asset/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── macro_to_asset_pipeline.py
│       │   │   │   │   └── plugin.yaml
│       │   │   │   └── technical_scalping/
│       │   │   │       ├── __init__.py
│       │   │   │       ├── plugin.yaml
│       │   │   │       └── scalping_pipeline.py
│       │   │   ├── brokers/
│       │   │   │   └── mt5_local/
│       │   │   │       ├── __init__.py
│       │   │   │       ├── mt5_plugin.py
│       │   │   │       └── plugin.yaml
│       │   │   ├── engine/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── context.py
│       │   │   │   ├── contract.py
│       │   │   │   ├── discovery.py
│       │   │   │   ├── engine.py
│       │   │   │   ├── engine_lifecycle.py
│       │   │   │   ├── hooks.py
│       │   │   │   ├── installer.py
│       │   │   │   └── lifecycle.py
│       │   │   ├── __init__.py
│       │   │   ├── manifest.py
│       │   │   └── project_hooks_loader.py
│       │   ├── protocol/
│       │   │   ├── __init__.py
│       │   │   ├── brief_contamination_guard.py
│       │   │   ├── coherence_flag_tracker.py
│       │   │   ├── context_coherence.py
│       │   │   ├── context_snapshot.py
│       │   │   ├── cross_agent_sync.py
│       │   │   ├── enhanced_cds.py
│       │   │   └── ssvp_coordinator.py
│       │   ├── scheduler/
│       │   │   ├── __init__.py
│       │   │   ├── _condition_event_rules.py
│       │   │   ├── _cycle_maintenance.py
│       │   │   ├── _cycle_reporting.py
│       │   │   ├── _decision_context_builders.py
│       │   │   ├── _edge_calendar_and_expiry.py
│       │   │   ├── _edge_runner_phases.py
│       │   │   ├── _edge_strategy_evaluators.py
│       │   │   ├── _graph_cycle_helpers.py
│       │   │   ├── _graph_cycle_maintenance.py
│       │   │   ├── _guardian_threat_friday.py
│       │   │   ├── _market_data_sync_helpers.py
│       │   │   ├── _news_responder.py
│       │   │   ├── _news_state_filter.py
│       │   │   ├── _order_reconciler_helpers.py
│       │   │   ├── _sandbox_security.py
│       │   │   ├── _strategy_code_sanitizer.py
│       │   │   ├── _strategy_sandbox.py
│       │   │   ├── _trailing_stop_evaluators.py
│       │   │   ├── _trailing_stop_exit_helpers.py
│       │   │   ├── _trailing_stop_helpers.py
│       │   │   ├── _trigger_actions.py
│       │   │   ├── _trigger_evaluators.py
│       │   │   ├── _user_strategy_worker.py
│       │   │   ├── active_calendar_poller.py
│       │   │   ├── adhoc_proxy.py
│       │   │   ├── alpha_discovery_scheduler.py
│       │   │   ├── cppi_nav_sync.py
│       │   │   ├── cron_nlp_parser.py
│       │   │   ├── cron_outbox.py
│       │   │   ├── cron_storage.py
│       │   │   ├── cycle_scheduler.py
│       │   │   ├── digest_slice_scheduler.py
│       │   │   ├── edge_strategy_runner.py
│       │   │   ├── flash_crash_detector.py
│       │   │   ├── graph_cycle_scheduler.py
│       │   │   ├── macro_brief_scheduler.py
│       │   │   ├── macro_data_scheduler.py
│       │   │   ├── market_data_scheduler.py
│       │   │   ├── model_sync_scheduler.py
│       │   │   ├── news_watcher.py
│       │   │   ├── order_reconciler.py
│       │   │   ├── playbook_curator.py
│       │   │   ├── position_exit_reviewer.py
│       │   │   ├── position_guardian.py
│       │   │   ├── position_state_cache.py
│       │   │   ├── position_supervisor.py
│       │   │   ├── post_release_analyzer.py
│       │   │   ├── scraper_runner.py
│       │   │   ├── strategy_synthesis_scheduler.py
│       │   │   ├── synthesis_validator.py
│       │   │   ├── trailing_stop_manager.py
│       │   │   ├── trigger_checker.py
│       │   │   ├── unified_cron_engine.py
│       │   │   ├── user_strategy_sandbox.py
│       │   │   └── wall_clock.py
│       │   ├── services/
│       │   │   ├── pattern_similarity/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── context_scorer.py
│       │   │   │   ├── context_verifier.py
│       │   │   │   └── engine.py
│       │   │   ├── workspace_chart/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── evaluator.py
│       │   │   │   ├── presets.py
│       │   │   │   └── serializer.py
│       │   │   ├── __init__.py
│       │   │   ├── _custom_indicator_worker.py
│       │   │   ├── _dashboard_risk_approvals.py
│       │   │   ├── _model_catalog_ops.py
│       │   │   ├── acp_service.py
│       │   │   ├── agent_interrupt_registry.py
│       │   │   ├── agent_memory_service.py
│       │   │   ├── agent_orchestration_hub.py
│       │   │   ├── agent_room_service.py
│       │   │   ├── agent_runtime_service.py
│       │   │   ├── backtest_service.py
│       │   │   ├── benchmark_query_service.py
│       │   │   ├── brief_data_hub_service.py
│       │   │   ├── cli_runtime_service.py
│       │   │   ├── config_management_service.py
│       │   │   ├── cookie_vault_service.py
│       │   │   ├── custom_indicator_sandbox.py
│       │   │   ├── custom_indicator_service.py
│       │   │   ├── custom_strategy_service.py
│       │   │   ├── dashboard_analysis_service.py
│       │   │   ├── dashboard_query_service.py
│       │   │   ├── dashboard_trading_service.py
│       │   │   ├── executive_feedback_evaluator.py
│       │   │   ├── intelligence_query_service.py
│       │   │   ├── log_stream_service.py
│       │   │   ├── market_data_service.py
│       │   │   ├── market_intel_service.py
│       │   │   ├── market_snapshot_service.py
│       │   │   ├── market_structure_service.py
│       │   │   ├── market_workspace_service.py
│       │   │   ├── memory_query_service.py
│       │   │   ├── model_catalog_service.py
│       │   │   ├── node_coordination_service.py
│       │   │   ├── observability_query_service.py
│       │   │   ├── onboarding_service.py
│       │   │   ├── onboarding_wizard_service.py
│       │   │   ├── order_flow_service.py
│       │   │   ├── pairing_service.py
│       │   │   ├── portfolio_service.py
│       │   │   ├── remote_device_service.py
│       │   │   ├── risk_control_service.py
│       │   │   ├── role_activity_bridge.py
│       │   │   ├── session_history_service.py
│       │   │   ├── settings_vault_service.py
│       │   │   ├── skill_workspace_service.py
│       │   │   ├── system_status_service.py
│       │   │   ├── technical_indicator_service.py
│       │   │   ├── telegram_command_service.py
│       │   │   ├── telegram_query_service.py
│       │   │   ├── terminal_workspace_service.py
│       │   │   ├── topic_binding_service.py
│       │   │   ├── trading_service.py
│       │   │   ├── trading_service_actions.py
│       │   │   ├── trading_service_pending.py
│       │   │   ├── trading_service_preview.py
│       │   │   ├── vector_factor_service.py
│       │   │   └── webhook_signal_service.py
│       │   ├── skills/
│       │   │   ├── __init__.py
│       │   │   ├── consumer_cache.py
│       │   │   ├── crystallized_registry.py
│       │   │   ├── frontmatter.py
│       │   │   ├── instruction_loader.py
│       │   │   ├── loader.py
│       │   │   ├── skill_manager.py
│       │   │   ├── skills_guard.py
│       │   │   ├── skills_hub.py
│       │   │   ├── trading_skill_linter.py
│       │   │   ├── unified_runtime.py
│       │   │   └── usage_tracker.py
│       │   ├── validation/
│       │   │   ├── __init__.py
│       │   │   ├── data_temporal_validator.py
│       │   │   └── data_validator.py
│       │   ├── __init__.py
│       │   ├── _bootstrap_runtime_hooks.py
│       │   ├── bootstrap.py
│       │   ├── bootstrap_resolvers.py
│       │   ├── bootstrap_runtime_net.py
│       │   └── main.py
│       ├── core/
│       │   ├── analytics/
│       │   │   ├── __init__.py
│       │   │   ├── gemini_model_families.py
│       │   │   ├── paper_analytics.py
│       │   │   ├── pricing.py
│       │   │   └── trade_metrics.py
│       │   ├── calibration/
│       │   │   ├── __init__.py
│       │   │   └── cot_thresholds.py
│       │   ├── config/
│       │   │   ├── __init__.py
│       │   │   ├── _antigravity_primitives.py
│       │   │   ├── _custom_profile_bridge.py
│       │   │   ├── _dict_utils.py
│       │   │   ├── _operator_surfaces.py
│       │   │   ├── _profile_mode_preserve.py
│       │   │   ├── _schemas_cppi.py
│       │   │   ├── _schemas_orchestration.py
│       │   │   ├── _schemas_platform.py
│       │   │   ├── _schemas_timesfm.py
│       │   │   ├── _schemas_trading.py
│       │   │   ├── _section_resolvers.py
│       │   │   ├── _strategy_profile_catalog.py
│       │   │   ├── antigravity_spec.py
│       │   │   ├── atomic_writer.py
│       │   │   ├── catalog_materializer.py
│       │   │   ├── config_manager.py
│       │   │   ├── credential_catalog.py
│       │   │   ├── custom_strategy_profiles.py
│       │   │   ├── env_file_manager.py
│       │   │   ├── file_lock.py
│       │   │   ├── hot_reload.py
│       │   │   ├── key_validator.py
│       │   │   ├── migrations.py
│       │   │   ├── model_role_compatibility.py
│       │   │   ├── operator_commands.py
│       │   │   ├── profile_applicator.py
│       │   │   ├── protected_env_catalog.py
│       │   │   ├── protocols.py
│       │   │   ├── risk_defaults.py
│       │   │   ├── role_profiles.py
│       │   │   ├── role_wall_clock.py
│       │   │   ├── schemas.py
│       │   │   ├── security.py
│       │   │   ├── settings.py
│       │   │   ├── strategy_profiles.py
│       │   │   └── trading_mode.py
│       │   ├── contracts/
│       │   │   ├── __init__.py
│       │   │   └── plugin.py
│       │   ├── dataframe/
│       │   │   ├── __init__.py
│       │   │   └── polars_bridge.py
│       │   ├── errors/
│       │   │   ├── taxonomy/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── classifier.py
│       │   │   │   ├── models.py
│       │   │   │   └── reasons.py
│       │   │   └── __init__.py
│       │   ├── llm/
│       │   │   ├── __init__.py
│       │   │   ├── cache_breakpoint_manager.py
│       │   │   ├── caveman_compressor.py
│       │   │   ├── data_dedup.py
│       │   │   ├── json_parsing.py
│       │   │   ├── prompt_disciplines.py
│       │   │   ├── thinking_budget.py
│       │   │   └── upstream_banner_guard.py
│       │   ├── models/
│       │   │   ├── __init__.py
│       │   │   ├── candidates.py
│       │   │   ├── resolver.py
│       │   │   ├── schema.py
│       │   │   └── store.py
│       │   ├── native/
│       │   │   ├── monika_core_rs/
│       │   │   │   ├── .cargo/
│       │   │   │   │   └── config.toml
│       │   │   │   ├── compat/
│       │   │   │   │   ├── crt_shim.rs
│       │   │   │   │   └── win_linker.cmd
│       │   │   │   ├── src/
│       │   │   │   │   ├── charts/
│       │   │   │   │   │   ├── canvas.rs
│       │   │   │   │   │   ├── font.rs
│       │   │   │   │   │   ├── mod.rs
│       │   │   │   │   │   ├── png_encode.rs
│       │   │   │   │   │   └── renderer.rs
│       │   │   │   │   ├── indicators/
│       │   │   │   │   │   ├── bundle.rs
│       │   │   │   │   │   ├── mod.rs
│       │   │   │   │   │   ├── moving_averages.rs
│       │   │   │   │   │   ├── oscillators.rs
│       │   │   │   │   │   └── volatility.rs
│       │   │   │   │   ├── microstructure/
│       │   │   │   │   │   ├── cvd.rs
│       │   │   │   │   │   ├── kyle_lambda.rs
│       │   │   │   │   │   ├── mod.rs
│       │   │   │   │   │   └── vpin.rs
│       │   │   │   │   ├── portfolio/
│       │   │   │   │   │   ├── cscv.rs
│       │   │   │   │   │   ├── graph.rs
│       │   │   │   │   │   ├── hrp.rs
│       │   │   │   │   │   ├── mean_variance.rs
│       │   │   │   │   │   ├── mod.rs
│       │   │   │   │   │   ├── monte_carlo.rs
│       │   │   │   │   │   ├── prng.rs
│       │   │   │   │   │   ├── rewiring.rs
│       │   │   │   │   │   ├── risk_parity.rs
│       │   │   │   │   │   └── turnover.rs
│       │   │   │   │   ├── security/
│       │   │   │   │   │   ├── injection_prefilter.rs
│       │   │   │   │   │   ├── log_redactor.rs
│       │   │   │   │   │   ├── mod.rs
│       │   │   │   │   │   └── terminal_prefilter.rs
│       │   │   │   │   ├── simulation/
│       │   │   │   │   │   ├── alignment.rs
│       │   │   │   │   │   ├── metrics.rs
│       │   │   │   │   │   ├── mod.rs
│       │   │   │   │   │   ├── trade_outcome.rs
│       │   │   │   │   │   └── weekly_bootstrap.rs
│       │   │   │   │   ├── smc/
│       │   │   │   │   │   ├── advanced.rs
│       │   │   │   │   │   ├── fvg.rs
│       │   │   │   │   │   ├── mod.rs
│       │   │   │   │   │   ├── order_blocks.rs
│       │   │   │   │   │   ├── structure.rs
│       │   │   │   │   │   └── swings.rs
│       │   │   │   │   ├── statistics/
│       │   │   │   │   │   ├── alpha_1d_batch.rs
│       │   │   │   │   │   ├── calibration.rs
│       │   │   │   │   │   ├── copula.rs
│       │   │   │   │   │   ├── correlation.rs
│       │   │   │   │   │   ├── cross_sectional.rs
│       │   │   │   │   │   ├── diagnostics.rs
│       │   │   │   │   │   ├── distance.rs
│       │   │   │   │   │   ├── evt_gpd.rs
│       │   │   │   │   │   ├── garch.rs
│       │   │   │   │   │   ├── mod.rs
│       │   │   │   │   │   ├── qlib158.rs
│       │   │   │   │   │   ├── resampling.rs
│       │   │   │   │   │   ├── rolling.rs
│       │   │   │   │   │   ├── rolling_2d.rs
│       │   │   │   │   │   └── volatility.rs
│       │   │   │   │   ├── text/
│       │   │   │   │   │   ├── dedup.rs
│       │   │   │   │   │   ├── doc_score.rs
│       │   │   │   │   │   ├── html_strip.rs
│       │   │   │   │   │   ├── jaccard.rs
│       │   │   │   │   │   ├── mod.rs
│       │   │   │   │   │   ├── news_verify.rs
│       │   │   │   │   │   └── telegram_html.rs
│       │   │   │   │   ├── error.rs
│       │   │   │   │   ├── ffi_check.rs
│       │   │   │   │   ├── lib.rs
│       │   │   │   │   └── parallel.rs
│       │   │   │   ├── build.rs
│       │   │   │   ├── Cargo.lock
│       │   │   │   └── Cargo.toml
│       │   │   ├── __init__.py
│       │   │   ├── _alpha_ffi.py
│       │   │   ├── _bundle_ffi.py
│       │   │   ├── _calib_corr_ffi.py
│       │   │   ├── _charts_ffi.py
│       │   │   ├── _ffi_loader.py
│       │   │   ├── _indicators_ffi.py
│       │   │   ├── _portfolio_ffi.py
│       │   │   ├── _qlib_ffi.py
│       │   │   ├── _quant_ffi.py
│       │   │   ├── _risk_ffi.py
│       │   │   ├── _security_ffi.py
│       │   │   ├── _smc_advanced_ffi.py
│       │   │   ├── _smc_ffi.py
│       │   │   ├── _stats_ffi.py
│       │   │   ├── _text_ffi.py
│       │   │   └── rust_bridge.py
│       │   ├── primitives/
│       │   │   ├── __init__.py
│       │   │   ├── _decision_batch.py
│       │   │   ├── _decision_builders_core.py
│       │   │   ├── _decision_builders_risk.py
│       │   │   ├── _decision_calendar.py
│       │   │   ├── _decision_parsing.py
│       │   │   ├── _event_base.py
│       │   │   ├── async_locks.py
│       │   │   ├── async_session_lock.py
│       │   │   ├── async_tasks.py
│       │   │   ├── bounded_lru_cache.py
│       │   │   ├── clock.py
│       │   │   ├── compaction.py
│       │   │   ├── constants.py
│       │   │   ├── content_distiller.py
│       │   │   ├── currency_tags.py
│       │   │   ├── decision_ensemble.py
│       │   │   ├── decision_primitives.py
│       │   │   ├── event_bus.py
│       │   │   ├── fedwatch_calendar.py
│       │   │   ├── file_lock.py
│       │   │   ├── liveness_context.py
│       │   │   ├── memory_guard.py
│       │   │   ├── orchestration_events.py
│       │   │   ├── prompt_primitives.py
│       │   │   ├── retry.py
│       │   │   ├── tick_coalescer.py
│       │   │   ├── tool_text_utils.py
│       │   │   ├── turn_marker.py
│       │   │   ├── workspace_snapshot.py
│       │   │   └── worktree.py
│       │   ├── risk/
│       │   │   ├── __init__.py
│       │   │   ├── ev_rr_policy.py
│       │   │   ├── paper_equity.py
│       │   │   ├── quant_scorecard.py
│       │   │   ├── sleeve_policy.py
│       │   │   ├── timesfm_routing.py
│       │   │   └── trailing_math.py
│       │   ├── security/
│       │   │   ├── __init__.py
│       │   │   ├── _redaction_utils.py
│       │   │   ├── _tool_classification_constants.py
│       │   │   ├── _tool_safety_predicates.py
│       │   │   ├── _url_ip_rules.py
│       │   │   ├── api_route_policy.py
│       │   │   ├── credential_vault.py
│       │   │   ├── device_tokens.py
│       │   │   ├── env_sanitizer.py
│       │   │   ├── estop.py
│       │   │   ├── http_auth.py
│       │   │   ├── kill_switch.py
│       │   │   ├── log_redactor.py
│       │   │   ├── nt_guard.py
│       │   │   ├── owner_principal.py
│       │   │   ├── permission_policy.py
│       │   │   ├── permission_rules.py
│       │   │   ├── prompt_injection_scanner.py
│       │   │   ├── provenance_taint.py
│       │   │   ├── ssrf_guard.py
│       │   │   ├── supply_chain_quarantine.py
│       │   │   ├── terminal_guard.py
│       │   │   └── tool_classification.py
│       │   ├── serialization/
│       │   │   ├── __init__.py
│       │   │   ├── fast_json.py
│       │   │   └── safe_json.py
│       │   ├── streaming/
│       │   │   ├── __init__.py
│       │   │   ├── bot_loop_guard.py
│       │   │   ├── live_event_hub.py
│       │   │   ├── markup_sanitizer.py
│       │   │   ├── message_debouncer.py
│       │   │   ├── omnichannel_streamer.py
│       │   │   ├── sanitizer.py
│       │   │   ├── session_keys.py
│       │   │   ├── stream_scrubber.py
│       │   │   └── streaming_lease.py
│       │   ├── telemetry/
│       │   │   ├── reporting/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── docx_report_generator.py
│       │   │   │   ├── exceptions.py
│       │   │   │   ├── pptx_deck_generator.py
│       │   │   │   └── tearsheet_generator.py
│       │   │   ├── tracing/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── context.py
│       │   │   │   ├── exporters.py
│       │   │   │   ├── otlp_exporter.py
│       │   │   │   ├── spans.py
│       │   │   │   └── tracer.py
│       │   │   ├── __init__.py
│       │   │   ├── activity_logger.py
│       │   │   ├── delegation_live_log.py
│       │   │   ├── metrics_exporter.py
│       │   │   ├── operator_feedback.py
│       │   │   ├── report_writer.py
│       │   │   ├── run_card.py
│       │   │   ├── sinks.py
│       │   │   ├── token_budgeter.py
│       │   │   └── trading_cycle_event_log.py
│       │   ├── validation/
│       │   │   ├── __init__.py
│       │   │   ├── indicator_sanitizer.py
│       │   │   ├── market_calendar.py
│       │   │   └── tool_response_validator.py
│       │   ├── __init__.py
│       │   ├── container.py
│       │   ├── endpoints.py
│       │   ├── exceptions.py
│       │   ├── paths.py
│       │   ├── platform.py
│       │   └── process_compat.py
│       ├── domain/
│       │   ├── agents/
│       │   │   ├── __init__.py
│       │   │   └── hierarchy.py
│       │   ├── entities/
│       │   │   ├── __init__.py
│       │   │   ├── order.py
│       │   │   ├── order_status.py
│       │   │   ├── payload_contracts.py
│       │   │   ├── position.py
│       │   │   └── trade_trigger.py
│       │   ├── execution/
│       │   │   ├── __init__.py
│       │   │   ├── _emulator_custom_exits.py
│       │   │   ├── bracket_optimizer.py
│       │   │   ├── broker_plugin.py
│       │   │   ├── market_friction.py
│       │   │   ├── order_creator.py
│       │   │   ├── order_emulator.py
│       │   │   ├── sizing_calculator.py
│       │   │   ├── state_machine.py
│       │   │   └── verification_engine.py
│       │   ├── harness/
│       │   │   ├── __init__.py
│       │   │   └── models.py
│       │   ├── indicators/
│       │   │   ├── alpha_zoo/
│       │   │   │   ├── factors/
│       │   │   │   │   ├── academic/
│       │   │   │   │   │   ├── __init__.py
│       │   │   │   │   │   ├── amihud_illiquidity.py
│       │   │   │   │   │   ├── betting_against_beta.py
│       │   │   │   │   │   ├── carhart_momentum.py
│       │   │   │   │   │   ├── conservative_minus_aggressive.py
│       │   │   │   │   │   ├── correlation_rewiring.py
│       │   │   │   │   │   ├── high_minus_low_value.py
│       │   │   │   │   │   ├── idiosyncratic_volatility.py
│       │   │   │   │   │   ├── market_excess_return.py
│       │   │   │   │   │   ├── proximity_52_week_high.py
│       │   │   │   │   │   ├── return_skewness.py
│       │   │   │   │   │   ├── robust_minus_weak_profitability.py
│       │   │   │   │   │   ├── short_term_reversal.py
│       │   │   │   │   │   └── small_minus_big_size.py
│       │   │   │   │   ├── microsoft_qlib_158/
│       │   │   │   │   │   ├── __init__.py
│       │   │   │   │   │   ├── candlestick_body_magnitude.py
│       │   │   │   │   │   ├── candlestick_body_ratio.py
│       │   │   │   │   │   ├── candlestick_body_shift.py
│       │   │   │   │   │   ├── candlestick_body_shift_ratio.py
│       │   │   │   │   │   ├── candlestick_length.py
│       │   │   │   │   │   ├── candlestick_lower_shadow.py
│       │   │   │   │   │   ├── candlestick_lower_shadow_ratio.py
│       │   │   │   │   │   ├── candlestick_upper_shadow.py
│       │   │   │   │   │   ├── candlestick_upper_shadow_ratio.py
│       │   │   │   │   │   ├── close_open_dispersion_10.py
│       │   │   │   │   │   ├── close_open_dispersion_20.py
│       │   │   │   │   │   ├── close_open_dispersion_30.py
│       │   │   │   │   │   ├── close_open_dispersion_5.py
│       │   │   │   │   │   ├── close_open_dispersion_60.py
│       │   │   │   │   │   ├── count_down_ratio_10.py
│       │   │   │   │   │   ├── count_down_ratio_20.py
│       │   │   │   │   │   ├── count_down_ratio_30.py
│       │   │   │   │   │   ├── count_down_ratio_5.py
│       │   │   │   │   │   ├── count_down_ratio_60.py
│       │   │   │   │   │   ├── count_negative_returns_10.py
│       │   │   │   │   │   ├── count_negative_returns_20.py
│       │   │   │   │   │   ├── count_negative_returns_30.py
│       │   │   │   │   │   ├── count_negative_returns_5.py
│       │   │   │   │   │   ├── count_negative_returns_60.py
│       │   │   │   │   │   ├── count_positive_returns_10.py
│       │   │   │   │   │   ├── count_positive_returns_20.py
│       │   │   │   │   │   ├── count_positive_returns_30.py
│       │   │   │   │   │   ├── count_positive_returns_5.py
│       │   │   │   │   │   ├── count_positive_returns_60.py
│       │   │   │   │   │   ├── index_max_high_10.py
│       │   │   │   │   │   ├── index_max_high_20.py
│       │   │   │   │   │   ├── index_max_high_30.py
│       │   │   │   │   │   ├── index_max_high_5.py
│       │   │   │   │   │   ├── index_max_high_60.py
│       │   │   │   │   │   ├── index_max_min_difference_10.py
│       │   │   │   │   │   ├── index_max_min_difference_20.py
│       │   │   │   │   │   ├── index_max_min_difference_30.py
│       │   │   │   │   │   ├── index_max_min_difference_5.py
│       │   │   │   │   │   ├── index_max_min_difference_60.py
│       │   │   │   │   │   ├── index_min_low_10.py
│       │   │   │   │   │   ├── index_min_low_20.py
│       │   │   │   │   │   ├── index_min_low_30.py
│       │   │   │   │   │   ├── index_min_low_5.py
│       │   │   │   │   │   ├── index_min_low_60.py
│       │   │   │   │   │   ├── market_beta_10.py
│       │   │   │   │   │   ├── market_beta_20.py
│       │   │   │   │   │   ├── market_beta_30.py
│       │   │   │   │   │   ├── market_beta_5.py
│       │   │   │   │   │   ├── market_beta_60.py
│       │   │   │   │   │   ├── moving_average_10.py
│       │   │   │   │   │   ├── moving_average_20.py
│       │   │   │   │   │   ├── moving_average_30.py
│       │   │   │   │   │   ├── moving_average_5.py
│       │   │   │   │   │   ├── moving_average_60.py
│       │   │   │   │   │   ├── moving_average_x10.py
│       │   │   │   │   │   ├── moving_average_x20.py
│       │   │   │   │   │   ├── moving_average_x30.py
│       │   │   │   │   │   ├── moving_average_x5.py
│       │   │   │   │   │   ├── moving_average_x60.py
│       │   │   │   │   │   ├── percentile_price_rank_10.py
│       │   │   │   │   │   ├── percentile_price_rank_20.py
│       │   │   │   │   │   ├── percentile_price_rank_30.py
│       │   │   │   │   │   ├── percentile_price_rank_5.py
│       │   │   │   │   │   ├── percentile_price_rank_60.py
│       │   │   │   │   │   ├── price_volume_correlation_10.py
│       │   │   │   │   │   ├── price_volume_correlation_20.py
│       │   │   │   │   │   ├── price_volume_correlation_30.py
│       │   │   │   │   │   ├── price_volume_correlation_5.py
│       │   │   │   │   │   ├── price_volume_correlation_60.py
│       │   │   │   │   │   ├── quantile_down_ratio_10.py
│       │   │   │   │   │   ├── quantile_down_ratio_20.py
│       │   │   │   │   │   ├── quantile_down_ratio_30.py
│       │   │   │   │   │   ├── quantile_down_ratio_5.py
│       │   │   │   │   │   ├── quantile_down_ratio_60.py
│       │   │   │   │   │   ├── quantile_up_ratio_10.py
│       │   │   │   │   │   ├── quantile_up_ratio_20.py
│       │   │   │   │   │   ├── quantile_up_ratio_30.py
│       │   │   │   │   │   ├── quantile_up_ratio_5.py
│       │   │   │   │   │   ├── quantile_up_ratio_60.py
│       │   │   │   │   │   ├── rate_of_change_10.py
│       │   │   │   │   │   ├── rate_of_change_20.py
│       │   │   │   │   │   ├── rate_of_change_30.py
│       │   │   │   │   │   ├── rate_of_change_5.py
│       │   │   │   │   │   ├── rate_of_change_60.py
│       │   │   │   │   │   ├── raw_stochastic_value_10.py
│       │   │   │   │   │   ├── raw_stochastic_value_20.py
│       │   │   │   │   │   ├── raw_stochastic_value_30.py
│       │   │   │   │   │   ├── raw_stochastic_value_5.py
│       │   │   │   │   │   ├── raw_stochastic_value_60.py
│       │   │   │   │   │   ├── regression_r_squared_10.py
│       │   │   │   │   │   ├── regression_r_squared_20.py
│       │   │   │   │   │   ├── regression_r_squared_30.py
│       │   │   │   │   │   ├── regression_r_squared_5.py
│       │   │   │   │   │   ├── regression_r_squared_60.py
│       │   │   │   │   │   ├── regression_residual_10.py
│       │   │   │   │   │   ├── regression_residual_20.py
│       │   │   │   │   │   ├── regression_residual_30.py
│       │   │   │   │   │   ├── regression_residual_5.py
│       │   │   │   │   │   ├── regression_residual_60.py
│       │   │   │   │   │   ├── rolling_min_10.py
│       │   │   │   │   │   ├── rolling_min_20.py
│       │   │   │   │   │   ├── rolling_min_30.py
│       │   │   │   │   │   ├── rolling_min_5.py
│       │   │   │   │   │   ├── rolling_min_60.py
│       │   │   │   │   │   ├── rolling_volatility_10.py
│       │   │   │   │   │   ├── rolling_volatility_20.py
│       │   │   │   │   │   ├── rolling_volatility_30.py
│       │   │   │   │   │   ├── rolling_volatility_5.py
│       │   │   │   │   │   ├── rolling_volatility_60.py
│       │   │   │   │   │   ├── sum_negative_returns_10.py
│       │   │   │   │   │   ├── sum_negative_returns_20.py
│       │   │   │   │   │   ├── sum_negative_returns_30.py
│       │   │   │   │   │   ├── sum_negative_returns_5.py
│       │   │   │   │   │   ├── sum_negative_returns_60.py
│       │   │   │   │   │   ├── sum_positive_returns_10.py
│       │   │   │   │   │   ├── sum_positive_returns_20.py
│       │   │   │   │   │   ├── sum_positive_returns_30.py
│       │   │   │   │   │   ├── sum_positive_returns_5.py
│       │   │   │   │   │   ├── sum_positive_returns_60.py
│       │   │   │   │   │   ├── sum_price_drops_10.py
│       │   │   │   │   │   ├── sum_price_drops_20.py
│       │   │   │   │   │   ├── sum_price_drops_30.py
│       │   │   │   │   │   ├── sum_price_drops_5.py
│       │   │   │   │   │   ├── sum_price_drops_60.py
│       │   │   │   │   │   ├── volume_moving_average_10.py
│       │   │   │   │   │   ├── volume_moving_average_20.py
│       │   │   │   │   │   ├── volume_moving_average_30.py
│       │   │   │   │   │   ├── volume_moving_average_5.py
│       │   │   │   │   │   ├── volume_moving_average_60.py
│       │   │   │   │   │   ├── volume_sum_drops_10.py
│       │   │   │   │   │   ├── volume_sum_drops_20.py
│       │   │   │   │   │   ├── volume_sum_drops_30.py
│       │   │   │   │   │   ├── volume_sum_drops_5.py
│       │   │   │   │   │   ├── volume_sum_drops_60.py
│       │   │   │   │   │   ├── volume_sum_negative_10.py
│       │   │   │   │   │   ├── volume_sum_negative_20.py
│       │   │   │   │   │   ├── volume_sum_negative_30.py
│       │   │   │   │   │   ├── volume_sum_negative_5.py
│       │   │   │   │   │   ├── volume_sum_negative_60.py
│       │   │   │   │   │   ├── volume_sum_positive_10.py
│       │   │   │   │   │   ├── volume_sum_positive_20.py
│       │   │   │   │   │   ├── volume_sum_positive_30.py
│       │   │   │   │   │   ├── volume_sum_positive_5.py
│       │   │   │   │   │   ├── volume_sum_positive_60.py
│       │   │   │   │   │   ├── volume_volatility_10.py
│       │   │   │   │   │   ├── volume_volatility_20.py
│       │   │   │   │   │   ├── volume_volatility_30.py
│       │   │   │   │   │   ├── volume_volatility_5.py
│       │   │   │   │   │   ├── volume_volatility_60.py
│       │   │   │   │   │   ├── volume_weighted_volatility_10.py
│       │   │   │   │   │   ├── volume_weighted_volatility_20.py
│       │   │   │   │   │   ├── volume_weighted_volatility_30.py
│       │   │   │   │   │   ├── volume_weighted_volatility_5.py
│       │   │   │   │   │   └── volume_weighted_volatility_60.py
│       │   │   │   │   ├── microstructure/
│       │   │   │   │   │   ├── __init__.py
│       │   │   │   │   │   ├── range_dispersion.py
│       │   │   │   │   │   ├── shadow_asymmetry.py
│       │   │   │   │   │   ├── volume_price_rank_divergence.py
│       │   │   │   │   │   └── volume_weighted_momentum.py
│       │   │   │   │   ├── worldquant_101/
│       │   │   │   │   │   ├── __init__.py
│       │   │   │   │   │   ├── wq_alpha_001.py
│       │   │   │   │   │   ├── wq_alpha_002.py
│       │   │   │   │   │   ├── wq_alpha_003.py
│       │   │   │   │   │   ├── wq_alpha_004.py
│       │   │   │   │   │   ├── wq_alpha_005.py
│       │   │   │   │   │   ├── wq_alpha_006.py
│       │   │   │   │   │   ├── wq_alpha_007.py
│       │   │   │   │   │   ├── wq_alpha_008.py
│       │   │   │   │   │   ├── wq_alpha_009.py
│       │   │   │   │   │   ├── wq_alpha_010.py
│       │   │   │   │   │   ├── wq_alpha_011.py
│       │   │   │   │   │   ├── wq_alpha_012.py
│       │   │   │   │   │   ├── wq_alpha_013.py
│       │   │   │   │   │   ├── wq_alpha_014.py
│       │   │   │   │   │   ├── wq_alpha_015.py
│       │   │   │   │   │   ├── wq_alpha_016.py
│       │   │   │   │   │   ├── wq_alpha_017.py
│       │   │   │   │   │   ├── wq_alpha_018.py
│       │   │   │   │   │   ├── wq_alpha_019.py
│       │   │   │   │   │   ├── wq_alpha_020.py
│       │   │   │   │   │   ├── wq_alpha_021.py
│       │   │   │   │   │   ├── wq_alpha_022.py
│       │   │   │   │   │   ├── wq_alpha_023.py
│       │   │   │   │   │   ├── wq_alpha_024.py
│       │   │   │   │   │   ├── wq_alpha_025.py
│       │   │   │   │   │   ├── wq_alpha_026.py
│       │   │   │   │   │   ├── wq_alpha_027.py
│       │   │   │   │   │   ├── wq_alpha_028.py
│       │   │   │   │   │   ├── wq_alpha_029.py
│       │   │   │   │   │   ├── wq_alpha_030.py
│       │   │   │   │   │   ├── wq_alpha_031.py
│       │   │   │   │   │   ├── wq_alpha_032.py
│       │   │   │   │   │   ├── wq_alpha_033.py
│       │   │   │   │   │   ├── wq_alpha_034.py
│       │   │   │   │   │   ├── wq_alpha_035.py
│       │   │   │   │   │   ├── wq_alpha_036.py
│       │   │   │   │   │   ├── wq_alpha_037.py
│       │   │   │   │   │   ├── wq_alpha_038.py
│       │   │   │   │   │   ├── wq_alpha_039.py
│       │   │   │   │   │   ├── wq_alpha_040.py
│       │   │   │   │   │   ├── wq_alpha_041.py
│       │   │   │   │   │   ├── wq_alpha_042.py
│       │   │   │   │   │   ├── wq_alpha_043.py
│       │   │   │   │   │   ├── wq_alpha_044.py
│       │   │   │   │   │   ├── wq_alpha_045.py
│       │   │   │   │   │   ├── wq_alpha_046.py
│       │   │   │   │   │   ├── wq_alpha_047.py
│       │   │   │   │   │   ├── wq_alpha_048.py
│       │   │   │   │   │   ├── wq_alpha_049.py
│       │   │   │   │   │   ├── wq_alpha_050.py
│       │   │   │   │   │   ├── wq_alpha_051.py
│       │   │   │   │   │   ├── wq_alpha_052.py
│       │   │   │   │   │   ├── wq_alpha_053.py
│       │   │   │   │   │   ├── wq_alpha_054.py
│       │   │   │   │   │   ├── wq_alpha_055.py
│       │   │   │   │   │   ├── wq_alpha_056.py
│       │   │   │   │   │   ├── wq_alpha_057.py
│       │   │   │   │   │   ├── wq_alpha_058.py
│       │   │   │   │   │   ├── wq_alpha_059.py
│       │   │   │   │   │   ├── wq_alpha_060.py
│       │   │   │   │   │   ├── wq_alpha_061.py
│       │   │   │   │   │   ├── wq_alpha_062.py
│       │   │   │   │   │   ├── wq_alpha_063.py
│       │   │   │   │   │   ├── wq_alpha_064.py
│       │   │   │   │   │   ├── wq_alpha_065.py
│       │   │   │   │   │   ├── wq_alpha_066.py
│       │   │   │   │   │   ├── wq_alpha_067.py
│       │   │   │   │   │   ├── wq_alpha_068.py
│       │   │   │   │   │   ├── wq_alpha_069.py
│       │   │   │   │   │   ├── wq_alpha_070.py
│       │   │   │   │   │   ├── wq_alpha_071.py
│       │   │   │   │   │   ├── wq_alpha_072.py
│       │   │   │   │   │   ├── wq_alpha_073.py
│       │   │   │   │   │   ├── wq_alpha_074.py
│       │   │   │   │   │   ├── wq_alpha_075.py
│       │   │   │   │   │   ├── wq_alpha_076.py
│       │   │   │   │   │   ├── wq_alpha_077.py
│       │   │   │   │   │   ├── wq_alpha_078.py
│       │   │   │   │   │   ├── wq_alpha_079.py
│       │   │   │   │   │   ├── wq_alpha_080.py
│       │   │   │   │   │   ├── wq_alpha_081.py
│       │   │   │   │   │   ├── wq_alpha_082.py
│       │   │   │   │   │   ├── wq_alpha_083.py
│       │   │   │   │   │   ├── wq_alpha_084.py
│       │   │   │   │   │   ├── wq_alpha_085.py
│       │   │   │   │   │   ├── wq_alpha_086.py
│       │   │   │   │   │   ├── wq_alpha_087.py
│       │   │   │   │   │   ├── wq_alpha_088.py
│       │   │   │   │   │   ├── wq_alpha_089.py
│       │   │   │   │   │   ├── wq_alpha_090.py
│       │   │   │   │   │   ├── wq_alpha_091.py
│       │   │   │   │   │   ├── wq_alpha_092.py
│       │   │   │   │   │   ├── wq_alpha_093.py
│       │   │   │   │   │   ├── wq_alpha_094.py
│       │   │   │   │   │   ├── wq_alpha_095.py
│       │   │   │   │   │   ├── wq_alpha_096.py
│       │   │   │   │   │   ├── wq_alpha_097.py
│       │   │   │   │   │   ├── wq_alpha_098.py
│       │   │   │   │   │   ├── wq_alpha_099.py
│       │   │   │   │   │   ├── wq_alpha_100.py
│       │   │   │   │   │   └── wq_alpha_101.py
│       │   │   │   │   └── __init__.py
│       │   │   │   ├── __init__.py
│       │   │   │   ├── meta.py
│       │   │   │   ├── registry.py
│       │   │   │   └── vector_factor_engine.py
│       │   │   ├── pattern_similarity/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── models.py
│       │   │   │   ├── normalizer.py
│       │   │   │   ├── outcome_analyzer.py
│       │   │   │   └── scanner.py
│       │   │   ├── primitives/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── cross_sectional.py
│       │   │   │   ├── math_ops.py
│       │   │   │   └── time_series.py
│       │   │   ├── smc/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── advanced.py
│       │   │   │   ├── fvg.py
│       │   │   │   ├── models.py
│       │   │   │   ├── order_blocks.py
│       │   │   │   ├── structure_breaks.py
│       │   │   │   └── swings.py
│       │   │   ├── __init__.py
│       │   │   ├── _classic_core.py
│       │   │   ├── _classic_extended.py
│       │   │   ├── _custom_indicator_ast.py
│       │   │   ├── candlestick_patterns.py
│       │   │   ├── chart_patterns.py
│       │   │   ├── classic.py
│       │   │   ├── cointegration.py
│       │   │   ├── custom_indicator_validator.py
│       │   │   ├── factor_primitives.py
│       │   │   ├── microstructure.py
│       │   │   ├── order_flow.py
│       │   │   ├── polars_indicators.py
│       │   │   ├── regime_detector.py
│       │   │   └── technical.py
│       │   ├── macro/
│       │   │   ├── __init__.py
│       │   │   └── regime_classifier.py
│       │   ├── market/
│       │   │   ├── __init__.py
│       │   │   ├── _global_council_specs.py
│       │   │   ├── _playbook_matchers.py
│       │   │   ├── _playbook_models.py
│       │   │   ├── bias_utils.py
│       │   │   ├── candle_ring_buffer.py
│       │   │   ├── currency_utils.py
│       │   │   ├── direction.py
│       │   │   ├── dynamic_correlation.py
│       │   │   ├── feed_validators.py
│       │   │   ├── instrument_identity.py
│       │   │   ├── market_data_bus.py
│       │   │   ├── news_impact_keywords.py
│       │   │   ├── playbook_screener.py
│       │   │   ├── session_info.py
│       │   │   ├── swap_estimator.py
│       │   │   ├── universe_discovery.py
│       │   │   └── usd_strength_proxy.py
│       │   ├── ports/
│       │   │   ├── __init__.py
│       │   │   ├── _factor_families.py
│       │   │   ├── agent_chat_runtime_port.py
│       │   │   ├── agent_chat_store_port.py
│       │   │   ├── agent_runtime_ops_port.py
│       │   │   ├── agent_runtime_store_port.py
│       │   │   ├── agent_workspace_ports.py
│       │   │   ├── analysis_repository.py
│       │   │   ├── analytics_store_port.py
│       │   │   ├── auth_mcp_port.py
│       │   │   ├── backtest_port.py
│       │   │   ├── benchmark_repository.py
│       │   │   ├── brief_data_hub_port.py
│       │   │   ├── broker_gateway_port.py
│       │   │   ├── calibration_validation_store_port.py
│       │   │   ├── custom_indicator_store_port.py
│       │   │   ├── daily_heat_port.py
│       │   │   ├── delivery_ledger_port.py
│       │   │   ├── device_pairing_port.py
│       │   │   ├── diagnostics_runtime_port.py
│       │   │   ├── execution.py
│       │   │   ├── execution_store_port.py
│       │   │   ├── graph_runtime_port.py
│       │   │   ├── graph_store_port.py
│       │   │   ├── indicator_store_port.py
│       │   │   ├── learning_outbox_port.py
│       │   │   ├── llm.py
│       │   │   ├── llm_hooks.py
│       │   │   ├── llm_runtime_port.py
│       │   │   ├── macro_data_port.py
│       │   │   ├── market_data.py
│       │   │   ├── market_data_feed_port.py
│       │   │   ├── mcp.py
│       │   │   ├── memory_store_port.py
│       │   │   ├── mission_store_port.py
│       │   │   ├── model_discovery_port.py
│       │   │   ├── model_provider_port.py
│       │   │   ├── monika_api_port.py
│       │   │   ├── node_lease_port.py
│       │   │   ├── notification_port.py
│       │   │   ├── notifier.py
│       │   │   ├── onboarding_infra_port.py
│       │   │   ├── orchestration_store_port.py
│       │   │   ├── orchestrator_store_port.py
│       │   │   ├── persistence_port.py
│       │   │   ├── protocol_store_port.py
│       │   │   ├── repository.py
│       │   │   ├── risk_ports.py
│       │   │   ├── runtime_introspection_port.py
│       │   │   ├── runtime_ports.py
│       │   │   ├── runtime_stores_port.py
│       │   │   ├── sandbox_port.py
│       │   │   ├── sandbox_storage_port.py
│       │   │   ├── scheduler_cycle_store_port.py
│       │   │   ├── scheduler_ingestion_port.py
│       │   │   ├── scheduler_market_store_port.py
│       │   │   ├── scheduler_research_store_port.py
│       │   │   ├── scheduler_risk_store_port.py
│       │   │   ├── scheduler_trade_store_port.py
│       │   │   ├── scheduler_trigger_store_port.py
│       │   │   ├── service_dashboard_store_port.py
│       │   │   ├── service_market_store_port.py
│       │   │   ├── service_operator_store_port.py
│       │   │   ├── service_trading_store_port.py
│       │   │   ├── settings_vault_port.py
│       │   │   ├── terminal_store_port.py
│       │   │   ├── tool_market_runtime_port.py
│       │   │   ├── tool_market_store_port.py
│       │   │   ├── tool_runtime_port.py
│       │   │   ├── tool_submission_runtime_port.py
│       │   │   ├── tool_submission_store_port.py
│       │   │   ├── tool_trade_intel_runtime_port.py
│       │   │   ├── tool_trade_intel_store_port.py
│       │   │   ├── ui_bridge_port.py
│       │   │   ├── unit_of_work.py
│       │   │   └── vix_term_structure_port.py
│       │   ├── risk/
│       │   │   ├── evaluators/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _council_risk_helpers.py
│       │   │   │   ├── _daily_heat_checks.py
│       │   │   │   ├── _drawdown_mtm_helpers.py
│       │   │   │   ├── _portfolio_corr_dual_track.py
│       │   │   │   ├── _xau_exclusivity.py
│       │   │   │   ├── base.py
│       │   │   │   ├── dual_track.py
│       │   │   │   ├── execution_checks.py
│       │   │   │   ├── intelligence_checks.py
│       │   │   │   ├── market_checks.py
│       │   │   │   ├── portfolio_checks.py
│       │   │   │   └── portfolio_sizing_helpers.py
│       │   │   ├── instruments/
│       │   │   │   ├── __init__.py
│       │   │   │   └── instruments.py
│       │   │   ├── invariants/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── position_count_invariant.py
│       │   │   │   ├── registry.py
│       │   │   │   ├── risk_gate_invariant.py
│       │   │   │   └── state_immutability_invariant.py
│       │   │   ├── __init__.py
│       │   │   ├── _approval_models.py
│       │   │   ├── _cppi_sizing_hook.py
│       │   │   ├── _mandate_manager.py
│       │   │   ├── _quant_sleeve_sizing.py
│       │   │   ├── _risk_gate_heat_wiring.py
│       │   │   ├── _sizing_core.py
│       │   │   ├── _sizing_spec_resolver.py
│       │   │   ├── _timesfm_sizing.py
│       │   │   ├── approval_hub.py
│       │   │   ├── approval_transport.py
│       │   │   ├── correlation_matrix.py
│       │   │   ├── cppi_governor.py
│       │   │   ├── defaults.py
│       │   │   ├── entry_evaluator.py
│       │   │   ├── execution_simulator.py
│       │   │   ├── mode_resolver.py
│       │   │   ├── portfolio_correlation_gate.py
│       │   │   ├── portfolio_optimizer.py
│       │   │   ├── position_math.py
│       │   │   ├── position_sizing.py
│       │   │   ├── proposal_evaluator.py
│       │   │   ├── risk_gate.py
│       │   │   ├── risk_rule_plugin.py
│       │   │   ├── risk_state_manager.py
│       │   │   ├── selective_vix_shield.py
│       │   │   ├── spread_limits.py
│       │   │   ├── three_track_isolation.py
│       │   │   ├── timesfm_math.py
│       │   │   ├── trade_proposal.py
│       │   │   └── umre_regime.py
│       │   ├── strategies/
│       │   │   └── parametric_blueprint.py
│       │   └── __init__.py
│       ├── infrastructure/
│       │   ├── adapters/
│       │   │   ├── __init__.py
│       │   │   ├── agent_chat_runtime_adapter.py
│       │   │   ├── agent_runtime_ops_adapter.py
│       │   │   ├── auth_mcp_adapter.py
│       │   │   ├── broker_gateway_adapter.py
│       │   │   ├── diagnostics_runtime_adapter.py
│       │   │   ├── graph_runtime_adapter.py
│       │   │   ├── llm_runtime_adapter.py
│       │   │   ├── market_data_feed_adapter.py
│       │   │   ├── model_discovery_adapter.py
│       │   │   ├── model_provider_adapter.py
│       │   │   ├── notification_adapter.py
│       │   │   ├── persistence_adapter.py
│       │   │   ├── runtime_introspection_adapter.py
│       │   │   ├── sandbox_storage_adapter.py
│       │   │   ├── scheduler_ingestion_adapter.py
│       │   │   ├── settings_runtime_adapter.py
│       │   │   ├── tool_market_runtime_adapter.py
│       │   │   ├── tool_runtime_adapter.py
│       │   │   ├── tool_submission_runtime_adapter.py
│       │   │   └── tool_trade_intel_runtime_adapter.py
│       │   ├── auth/
│       │   │   ├── __init__.py
│       │   │   ├── _acp_http_helpers.py
│       │   │   ├── acp_pool.py
│       │   │   ├── acp_protocol.py
│       │   │   ├── acp_server.py
│       │   │   ├── acp_worker.py
│       │   │   ├── antigravity_bridge.py
│       │   │   ├── antigravity_bridge_launcher.py
│       │   │   ├── antigravity_profiles.py
│       │   │   ├── codex_device_flow.py
│       │   │   └── oauth_store.py
│       │   ├── brokers/
│       │   │   ├── ea_bridge/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _ea_compiler_and_restart.py
│       │   │   │   ├── _mt5_probe.py
│       │   │   │   ├── AIAgent_EA.ex5
│       │   │   │   ├── AIAgent_EA.mq5
│       │   │   │   ├── ea_installer.py
│       │   │   │   ├── heartbeat_writer.py
│       │   │   │   └── watchdog.py
│       │   │   ├── mt5/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _history_helpers.py
│       │   │   │   ├── _ipc_protocol.py
│       │   │   │   ├── _market_data_ticks_dom.py
│       │   │   │   ├── _order_ops_validation.py
│       │   │   │   ├── _order_reconciliation.py
│       │   │   │   ├── _pending_ops.py
│       │   │   │   ├── _process_worker.py
│       │   │   │   ├── _process_worker_queue.py
│       │   │   │   ├── _worker_entry.py
│       │   │   │   ├── base.py
│       │   │   │   ├── broker_time.py
│       │   │   │   ├── client.py
│       │   │   │   ├── connection.py
│       │   │   │   ├── constants.py
│       │   │   │   ├── execution.py
│       │   │   │   ├── market_data.py
│       │   │   │   ├── order_ops.py
│       │   │   │   ├── primitives.py
│       │   │   │   └── universe_discovery.py
│       │   │   ├── __init__.py
│       │   │   ├── _gateway_idempotency.py
│       │   │   ├── _ibkr_execution_helpers.py
│       │   │   ├── audit_logger.py
│       │   │   ├── broker_adapter.py
│       │   │   ├── broker_factory.py
│       │   │   ├── ibkr_adapter.py
│       │   │   ├── idempotency_guard.py
│       │   │   ├── mt5_compat.py
│       │   │   ├── mt5_gateway_server.py
│       │   │   ├── mt5_live_adapter.py
│       │   │   ├── mt5_order_flow_adapter.py
│       │   │   ├── mt5_remote_gateway_adapter.py
│       │   │   ├── mt5_rpc_bridge.py
│       │   │   ├── rate_throttler.py
│       │   │   └── simulated_broker_adapter.py
│       │   ├── browser/
│       │   │   ├── __init__.py
│       │   │   ├── _browser_telemetry.py
│       │   │   ├── playwright_controller.py
│       │   │   ├── ssrf_proxy.py
│       │   │   └── stealth_helpers.py
│       │   ├── catalogs/
│       │   │   ├── __init__.py
│       │   │   └── alpha_catalog_loader.py
│       │   ├── credentials/
│       │   │   ├── __init__.py
│       │   │   └── credential_pool.py
│       │   ├── data_ingestion/
│       │   │   ├── scrapers/
│       │   │   │   ├── calendar/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── calendar_finnhub.py
│       │   │   │   │   ├── calendar_forexfactory.py
│       │   │   │   │   └── calendar_investing.py
│       │   │   │   ├── macro/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── _cb_decision_scorer.py
│       │   │   │   │   ├── bank_indonesia.py
│       │   │   │   │   ├── central_bank_doc_scraper.py
│       │   │   │   │   ├── cme_fedwatch.py
│       │   │   │   │   ├── generic_gov_stats_fetcher.py
│       │   │   │   │   └── macro_trigger_router.py
│       │   │   │   ├── news/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── kitco_news.py
│       │   │   │   │   ├── rss_actionforex.py
│       │   │   │   │   ├── rss_aljazeera.py
│       │   │   │   │   ├── rss_base.py
│       │   │   │   │   ├── rss_bis.py
│       │   │   │   │   ├── rss_bloomberg.py
│       │   │   │   │   ├── rss_boe.py
│       │   │   │   │   ├── rss_boj.py
│       │   │   │   │   ├── rss_cnbc.py
│       │   │   │   │   ├── rss_coindesk.py
│       │   │   │   │   ├── rss_dow_jones.py
│       │   │   │   │   ├── rss_ecb.py
│       │   │   │   │   ├── rss_fed.py
│       │   │   │   │   ├── rss_financialjuice.py
│       │   │   │   │   ├── rss_forexlive.py
│       │   │   │   │   ├── rss_ft.py
│       │   │   │   │   ├── rss_fxstreet.py
│       │   │   │   │   ├── rss_investing.py
│       │   │   │   │   ├── rss_marketwatch.py
│       │   │   │   │   ├── rss_oil_energy.py
│       │   │   │   │   ├── rss_rba.py
│       │   │   │   │   ├── rss_reuters.py
│       │   │   │   │   ├── rss_theblock.py
│       │   │   │   │   ├── rss_wsj.py
│       │   │   │   │   ├── rss_zerohedge.py
│       │   │   │   │   └── tradingview_news.py
│       │   │   │   ├── sentiment/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── binance_sentiment.py
│       │   │   │   │   ├── fxssi_sentiment.py
│       │   │   │   │   └── myfxbook_sentiment.py
│       │   │   │   ├── social/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── telegram_osint.py
│       │   │   │   │   └── twitter_watch.py
│       │   │   │   ├── __init__.py
│       │   │   │   └── models.py
│       │   │   ├── sources/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _fred_client.py
│       │   │   │   ├── _yahoo_chart.py
│       │   │   │   ├── academic_search.py
│       │   │   │   ├── bond_yields_fetcher.py
│       │   │   │   ├── bps_stats.py
│       │   │   │   ├── brent_yfinance.py
│       │   │   │   ├── central_bank_watch.py
│       │   │   │   ├── cftc_cot.py
│       │   │   │   ├── circuit_breaker.py
│       │   │   │   ├── coinglass_funding.py
│       │   │   │   ├── cross_asset_macro_fetcher.py
│       │   │   │   ├── crypto_orderbook_depth.py
│       │   │   │   ├── dxy_yfinance.py
│       │   │   │   ├── eia_oil_inventory.py
│       │   │   │   ├── equity_earnings_calendar.py
│       │   │   │   ├── fear_greed.py
│       │   │   │   ├── fed_liquidity_h41_fetcher.py
│       │   │   │   ├── fred_treasury_yield.py
│       │   │   │   ├── gold_physical_radar.py
│       │   │   │   ├── leading_survey_fetcher.py
│       │   │   │   ├── market_stress_auction_fetcher.py
│       │   │   │   ├── prediction_market.py
│       │   │   │   ├── sovereign_yield_spreads.py
│       │   │   │   ├── stablecoin_liquidity.py
│       │   │   │   ├── vix_mt5.py
│       │   │   │   ├── vix_yfinance.py
│       │   │   │   ├── web_reader.py
│       │   │   │   └── web_search.py
│       │   │   └── __init__.py
│       │   ├── database/
│       │   │   ├── domain_models/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── agents.py
│       │   │   │   ├── analysis.py
│       │   │   │   ├── base.py
│       │   │   │   ├── benchmark.py
│       │   │   │   ├── custom_indicators.py
│       │   │   │   ├── custom_strategies.py
│       │   │   │   ├── learning_outbox.py
│       │   │   │   ├── market.py
│       │   │   │   ├── memory.py
│       │   │   │   ├── news.py
│       │   │   │   ├── numeric_sync.py
│       │   │   │   ├── orchestration.py
│       │   │   │   ├── remote_nodes.py
│       │   │   │   ├── runtime_stores.py
│       │   │   │   ├── strategy_catalog.py
│       │   │   │   ├── system.py
│       │   │   │   ├── trading.py
│       │   │   │   └── workspace.py
│       │   │   ├── migrations/
│       │   │   │   ├── versions/
│       │   │   │   │   ├── 0001_initial_schema.py
│       │   │   │   │   ├── 0002_scraper_perf_indexes.py
│       │   │   │   │   ├── 0003_position_exit_columns.py
│       │   │   │   │   ├── 0004_agent_rooms_memories_skills.py
│       │   │   │   │   ├── 0005_news_full_content_and_twitter_meta.py
│       │   │   │   │   ├── 0006_chart_drawings_and_pending_orders.py
│       │   │   │   │   ├── 0007_custom_strategies.py
│       │   │   │   │   ├── 0008_custom_indicators.py
│       │   │   │   │   ├── 0009_widen_model_provider_columns.py
│       │   │   │   │   ├── 0010_paired_devices_and_node_leases.py
│       │   │   │   │   ├── 0011_unify_runtime_stores.py
│       │   │   │   │   ├── 0012_autonomous_orchestration_control_plane.py
│       │   │   │   │   ├── 0013_trade_close_outbox.py
│       │   │   │   │   ├── 0014_strategy_catalog_and_trials_ledger.py
│       │   │   │   │   └── __init__.py
│       │   │   │   ├── __init__.py
│       │   │   │   ├── env.py
│       │   │   │   ├── README
│       │   │   │   └── script.py.mako
│       │   │   ├── repositories/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _agent_chat_session_repo.py
│       │   │   │   ├── _analysis_macro_queries.py
│       │   │   │   ├── _common.py
│       │   │   │   ├── _dashboard_brief_queries.py
│       │   │   │   ├── _graph_repository_helpers.py
│       │   │   │   ├── _macro_equity_calendar_helpers.py
│       │   │   │   ├── _memory_reflection_queries.py
│       │   │   │   ├── _paper_graduation_predicates.py
│       │   │   │   ├── _risk_base.py
│       │   │   │   ├── _risk_daily_heat_query.py
│       │   │   │   ├── _risk_exposure_mixin.py
│       │   │   │   ├── _risk_market_context_mixin.py
│       │   │   │   ├── _risk_state_mixin.py
│       │   │   │   ├── _risk_trade_queries.py
│       │   │   │   ├── _session_history_queries.py
│       │   │   │   ├── _tool_market_macro_mixin.py
│       │   │   │   ├── _tool_submission_market_queries.py
│       │   │   │   ├── _tool_submission_queries.py
│       │   │   │   ├── _vix_term_structure_query.py
│       │   │   │   ├── activity_log_repository.py
│       │   │   │   ├── agent_chat_repository.py
│       │   │   │   ├── agent_runtime_repository.py
│       │   │   │   ├── agent_workspace_repositories.py
│       │   │   │   ├── analysis_data_repository.py
│       │   │   │   ├── analytics_query_repository.py
│       │   │   │   ├── asset_analysis_repository.py
│       │   │   │   ├── backtest_repository.py
│       │   │   │   ├── benchmark_repository.py
│       │   │   │   ├── brief_data_hub_repository.py
│       │   │   │   ├── calibration_validation_repository.py
│       │   │   │   ├── cron_repository.py
│       │   │   │   ├── custom_indicator_store_repository.py
│       │   │   │   ├── delivery_ledger_repo.py
│       │   │   │   ├── device_pairing_repository.py
│       │   │   │   ├── execution_order_store_repository.py
│       │   │   │   ├── execution_sync_store_repository.py
│       │   │   │   ├── graph_repository.py
│       │   │   │   ├── harness_experience_repository.py
│       │   │   │   ├── learning_outbox_repository.py
│       │   │   │   ├── macro_data_repository.py
│       │   │   │   ├── market_data_repository.py
│       │   │   │   ├── market_structure_repository.py
│       │   │   │   ├── memory_store_repository.py
│       │   │   │   ├── mission_store_repo.py
│       │   │   │   ├── orchestration_repository.py
│       │   │   │   ├── orchestrator_repository.py
│       │   │   │   ├── paper_tracker_repository.py
│       │   │   │   ├── paper_trade_repository.py
│       │   │   │   ├── pattern_similarity_repository.py
│       │   │   │   ├── position_repository.py
│       │   │   │   ├── protocol_repository.py
│       │   │   │   ├── risk_repository.py
│       │   │   │   ├── scheduler_cycle_repository.py
│       │   │   │   ├── scheduler_market_repository.py
│       │   │   │   ├── scheduler_research_repository.py
│       │   │   │   ├── scheduler_risk_repository.py
│       │   │   │   ├── scheduler_trade_repository.py
│       │   │   │   ├── scheduler_trigger_repository.py
│       │   │   │   ├── service_benchmark_store_repository.py
│       │   │   │   ├── service_cli_store_repository.py
│       │   │   │   ├── service_dashboard_intel_repository.py
│       │   │   │   ├── service_dashboard_query_repository.py
│       │   │   │   ├── service_dashboard_trading_repository.py
│       │   │   │   ├── service_market_store_repository.py
│       │   │   │   ├── service_operator_store_repository.py
│       │   │   │   ├── service_telegram_query_repository.py
│       │   │   │   ├── service_trading_store_repository.py
│       │   │   │   ├── system_config_repository.py
│       │   │   │   ├── task_board_repository.py
│       │   │   │   ├── technical_indicator_repository.py
│       │   │   │   ├── terminal_store_repository.py
│       │   │   │   ├── token_audit_repository.py
│       │   │   │   ├── tool_market_repository.py
│       │   │   │   ├── tool_submission_repository.py
│       │   │   │   ├── tool_trade_intel_repository.py
│       │   │   │   ├── tool_trade_intel_repository_ops.py
│       │   │   │   ├── tool_trade_intel_repository_query.py
│       │   │   │   ├── trade_proposal_repository.py
│       │   │   │   ├── turn_journal_repository.py
│       │   │   │   ├── unit_of_work.py
│       │   │   │   └── user_preference_repository.py
│       │   │   ├── __init__.py
│       │   │   ├── _cleanup_maintenance.py
│       │   │   ├── _cost_tracker_buckets.py
│       │   │   ├── _sqlite_concurrency.py
│       │   │   ├── adapters.py
│       │   │   ├── alembic_runner.py
│       │   │   ├── backup.py
│       │   │   ├── cleanup.py
│       │   │   ├── cost_tracker.py
│       │   │   ├── db.py
│       │   │   ├── event_store.py
│       │   │   ├── fts5_cjk.py
│       │   │   ├── legacy_runtime_importer.py
│       │   │   ├── models.py
│       │   │   ├── repair_ledger.py
│       │   │   ├── safe_ops.py
│       │   │   ├── session_db_wal.py
│       │   │   ├── session_lifecycle.py
│       │   │   ├── sql_identifiers.py
│       │   │   ├── sqlite_wal.py
│       │   │   ├── sync_engine.py
│       │   │   ├── telemetry_sinks.py
│       │   │   ├── tier_migration_engine.py
│       │   │   └── webhook_nonce_store.py
│       │   ├── discovery/
│       │   │   ├── __init__.py
│       │   │   ├── base.py
│       │   │   ├── harness_probes.py
│       │   │   ├── http_probes.py
│       │   │   └── runner.py
│       │   ├── graph/
│       │   │   ├── checkpointers/
│       │   │   │   ├── __init__.py
│       │   │   │   └── sqlite_checkpointer.py
│       │   │   └── __init__.py
│       │   ├── llm/
│       │   │   ├── compaction/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── engine.py
│       │   │   │   ├── pruning.py
│       │   │   │   ├── spill.py
│       │   │   │   ├── state_anchors.py
│       │   │   │   └── summary.py
│       │   │   ├── rate_limiting/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _payload_pacing.py
│       │   │   │   ├── claude_rate_limiter.py
│       │   │   │   ├── credit_balance_tracker.py
│       │   │   │   ├── gemini_lease_scheduler.py
│       │   │   │   ├── gemini_quota_alerts.py
│       │   │   │   ├── gemini_quota_catalog.py
│       │   │   │   ├── gemini_rate_limiter.py
│       │   │   │   ├── groq_rate_limiter.py
│       │   │   │   ├── http_retry.py
│       │   │   │   ├── openrouter_rate_limiter.py
│       │   │   │   └── streaming.py
│       │   │   ├── __init__.py
│       │   │   ├── _prompt_tiers_tables.py
│       │   │   ├── adaptive_thinking.py
│       │   │   ├── cache_breakpoint_manager.py
│       │   │   ├── cache_miss_detector.py
│       │   │   ├── cache_warmer.py
│       │   │   ├── constrained_sampling.py
│       │   │   ├── context_tracker.py
│       │   │   ├── cycle_budget_guard.py
│       │   │   ├── embedding.py
│       │   │   ├── instruction_budgeter.py
│       │   │   ├── llmlingua_compressor.py
│       │   │   ├── prompt_compressor.py
│       │   │   ├── prompt_tiers.py
│       │   │   ├── spill_subsystem.py
│       │   │   └── tool_condenser.py
│       │   ├── lsp/
│       │   │   ├── __init__.py
│       │   │   ├── ast_fallback.py
│       │   │   ├── client_process.py
│       │   │   ├── coordinator.py
│       │   │   └── models.py
│       │   ├── mcp/
│       │   │   ├── servers/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── excel_server.py
│       │   │   │   ├── fetch_server.py
│       │   │   │   ├── filesystem_server.py
│       │   │   │   ├── google_sheets_server.py
│       │   │   │   └── sqlite_server.py
│       │   │   ├── __init__.py
│       │   │   ├── client.py
│       │   │   ├── dispatcher.py
│       │   │   ├── mcp_death_supervisor.py
│       │   │   ├── mcp_schema_cache.py
│       │   │   ├── protocol.py
│       │   │   └── server.py
│       │   ├── ml/
│       │   │   ├── timesfm/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── calibration.py
│       │   │   │   ├── engine.py
│       │   │   │   ├── in_process.py
│       │   │   │   ├── quantiles.py
│       │   │   │   ├── repository.py
│       │   │   │   ├── server.py
│       │   │   │   ├── sidecar.py
│       │   │   │   └── sota_pipeline.py
│       │   │   ├── __init__.py
│       │   │   └── timesfm_engine.py
│       │   ├── network/
│       │   │   ├── __init__.py
│       │   │   ├── _conditional_http.py
│       │   │   ├── curl_cffi_client.py
│       │   │   ├── http_client_factory.py
│       │   │   └── remote_tunnel_manager.py
│       │   ├── notifications/
│       │   │   ├── __init__.py
│       │   │   └── telegram_notifier.py
│       │   ├── providers/
│       │   │   ├── anthropic/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── client.py
│       │   │   │   ├── message_builder.py
│       │   │   │   └── transport.py
│       │   │   ├── base/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── call_prep.py
│       │   │   │   ├── client.py
│       │   │   │   ├── config_resolver.py
│       │   │   │   ├── mock_models.py
│       │   │   │   ├── telemetry.py
│       │   │   │   └── token_flush.py
│       │   │   ├── capability_resolution/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── context_limits.py
│       │   │   │   ├── headroom.py
│       │   │   │   └── lookup.py
│       │   │   ├── factory/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── factory.py
│       │   │   │   └── provider_resolver.py
│       │   │   ├── failover/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── cooldown_state.py
│       │   │   │   ├── payload_adapter.py
│       │   │   │   ├── slot_runner.py
│       │   │   │   ├── slot_selector.py
│       │   │   │   └── wrapper.py
│       │   │   ├── gemini/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── auth_cooldown.py
│       │   │   │   ├── client.py
│       │   │   │   ├── decision_provider.py
│       │   │   │   ├── interactions_provider.py
│       │   │   │   ├── request_builder.py
│       │   │   │   ├── rpc_error_classifier.py
│       │   │   │   ├── tool_transport.py
│       │   │   │   └── transport.py
│       │   │   ├── openai/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── client.py
│       │   │   │   ├── completion_flow.py
│       │   │   │   ├── reasoning.py
│       │   │   │   ├── stream_recovery.py
│       │   │   │   └── structured.py
│       │   │   ├── opencode/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── acp_mcp_bridge.py
│       │   │   │   ├── acp_sandbox.py
│       │   │   │   ├── acp_transport.py
│       │   │   │   ├── acp_worker.py
│       │   │   │   ├── alt_transports.py
│       │   │   │   ├── client.py
│       │   │   │   ├── models.py
│       │   │   │   ├── openai_transports.py
│       │   │   │   └── wire_formatters.py
│       │   │   ├── openrouter/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── client.py
│       │   │   │   └── routing.py
│       │   │   ├── __init__.py
│       │   │   ├── antigravity_provider.py
│       │   │   ├── backend_identity.py
│       │   │   ├── base_provider.py
│       │   │   ├── capabilities.py
│       │   │   ├── circuit_breaker.py
│       │   │   ├── claude_agent_provider.py
│       │   │   ├── codex_provider.py
│       │   │   ├── deepseek_provider.py
│       │   │   ├── gemini_protocol.py
│       │   │   ├── gemini_provider.py
│       │   │   ├── groq_provider.py
│       │   │   ├── llm_factory.py
│       │   │   ├── nine_router_provider.py
│       │   │   ├── ollama_provider.py
│       │   │   ├── openai_chat.py
│       │   │   ├── openai_protocol.py
│       │   │   ├── openai_provider.py
│       │   │   ├── provider_failover_classifier.py
│       │   │   ├── provider_registry.py
│       │   │   ├── responses_protocol.py
│       │   │   ├── schema_normalizer.py
│       │   │   ├── streaming_think_scrubber.py
│       │   │   ├── structured_fallback.py
│       │   │   ├── typesafe_provider.py
│       │   │   └── zai_provider.py
│       │   ├── sandboxes/
│       │   │   ├── __init__.py
│       │   │   ├── base.py
│       │   │   ├── docker_backend.py
│       │   │   ├── pty_bridge.py
│       │   │   ├── pty_query_responder.py
│       │   │   └── win32_job.py
│       │   ├── storage/
│       │   │   ├── __init__.py
│       │   │   ├── crypto_audit_ledger.py
│       │   │   ├── journal_helper.py
│       │   │   ├── pending_action.py
│       │   │   ├── playbook_catalog_repository.py
│       │   │   └── spill_store.py
│       │   ├── __init__.py
│       │   └── di_registry.py
│       ├── interfaces/
│       │   ├── cli/
│       │   │   ├── chat/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── command_actions.py
│       │   │   │   ├── command_queries.py
│       │   │   │   ├── commands.py
│       │   │   │   ├── completer.py
│       │   │   │   ├── prompt.py
│       │   │   │   ├── renderer.py
│       │   │   │   ├── session.py
│       │   │   │   ├── session_artifacts.py
│       │   │   │   ├── session_local.py
│       │   │   │   ├── session_ws.py
│       │   │   │   └── theme.py
│       │   │   ├── commands/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── analysis_ctrl.py
│       │   │   │   ├── auth_ctrl.py
│       │   │   │   ├── auth_providers.py
│       │   │   │   ├── benchmark_ctrl.py
│       │   │   │   ├── config_ctrl.py
│       │   │   │   ├── config_editor.py
│       │   │   │   ├── daemon_ctrl.py
│       │   │   │   ├── daemon_positions.py
│       │   │   │   ├── daemon_runner.py
│       │   │   │   ├── eval_ctrl.py
│       │   │   │   ├── inspect_ctrl.py
│       │   │   │   ├── models_ctrl.py
│       │   │   │   ├── parser.py
│       │   │   │   ├── parser_analytics.py
│       │   │   │   ├── parser_models.py
│       │   │   │   └── parser_ops.py
│       │   │   ├── overlays/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── approval_modal.py
│       │   │   │   ├── command_palette.py
│       │   │   │   ├── help_modal.py
│       │   │   │   └── plugin_install_modal.py
│       │   │   ├── subcommands/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _parsers.py
│       │   │   │   ├── base.py
│       │   │   │   ├── daemon.py
│       │   │   │   ├── desks.py
│       │   │   │   ├── mcp.py
│       │   │   │   ├── runcard.py
│       │   │   │   ├── simulation.py
│       │   │   │   ├── strategy.py
│       │   │   │   ├── trading.py
│       │   │   │   └── upgrade.py
│       │   │   ├── tui_app/
│       │   │   │   ├── controllers/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── actions.py
│       │   │   │   │   ├── data_sync.py
│       │   │   │   │   ├── navigation.py
│       │   │   │   │   ├── plugins_benchmark.py
│       │   │   │   │   ├── state_store.py
│       │   │   │   │   ├── table_updaters.py
│       │   │   │   │   └── ws_client.py
│       │   │   │   ├── __init__.py
│       │   │   │   ├── constants.py
│       │   │   │   ├── dashboard.py
│       │   │   │   ├── entrypoints.py
│       │   │   │   ├── market_formatters.py
│       │   │   │   └── widgets.py
│       │   │   ├── wizard/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── probes.py
│       │   │   │   ├── runner.py
│       │   │   │   ├── steps_broker_db.py
│       │   │   │   ├── steps_llm_risk.py
│       │   │   │   └── steps_paper_telegram.py
│       │   │   ├── __init__.py
│       │   │   ├── analysis_tree.py
│       │   │   ├── busy_input.py
│       │   │   ├── completion.py
│       │   │   ├── context.py
│       │   │   ├── dispatch.py
│       │   │   ├── doctor.py
│       │   │   ├── formatters.py
│       │   │   ├── generated_tokens.py
│       │   │   ├── harness_audit.py
│       │   │   ├── main.py
│       │   │   ├── missions_cmd.py
│       │   │   ├── onboarding_trader.py
│       │   │   ├── platform_compat.py
│       │   │   ├── plugins.py
│       │   │   ├── profile_manager.py
│       │   │   ├── sparklines.py
│       │   │   ├── theme.py
│       │   │   ├── theme_css.py
│       │   │   ├── tui.py
│       │   │   ├── tui_chat.py
│       │   │   ├── tui_chat_ws.py
│       │   │   └── width_budget.py
│       │   ├── dashboard/
│       │   │   ├── routes/
│       │   │   │   ├── trading_endpoints/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── actions.py
│       │   │   │   │   ├── analysis.py
│       │   │   │   │   ├── market_data.py
│       │   │   │   │   ├── orders.py
│       │   │   │   │   ├── overview.py
│       │   │   │   │   ├── positions.py
│       │   │   │   │   └── risk.py
│       │   │   │   ├── ws/
│       │   │   │   │   ├── __init__.py
│       │   │   │   │   ├── agent_chat.py
│       │   │   │   │   ├── agent_chat_turn.py
│       │   │   │   │   ├── common.py
│       │   │   │   │   ├── live_feed.py
│       │   │   │   │   ├── logs.py
│       │   │   │   │   └── terminal_pty.py
│       │   │   │   ├── __init__.py
│       │   │   │   ├── _config_models_ops.py
│       │   │   │   ├── agents.py
│       │   │   │   ├── backtest.py
│       │   │   │   ├── benchmark.py
│       │   │   │   ├── benchmark_actions.py
│       │   │   │   ├── common.py
│       │   │   │   ├── config.py
│       │   │   │   ├── config_budget.py
│       │   │   │   ├── config_models.py
│       │   │   │   ├── config_profiles.py
│       │   │   │   ├── config_redaction.py
│       │   │   │   ├── credentials.py
│       │   │   │   ├── custom_backtest.py
│       │   │   │   ├── custom_indicators.py
│       │   │   │   ├── intelligence.py
│       │   │   │   ├── mcp_clients.py
│       │   │   │   ├── mcp_server.py
│       │   │   │   ├── memory.py
│       │   │   │   ├── missions.py
│       │   │   │   ├── observability.py
│       │   │   │   ├── observability_graph.py
│       │   │   │   ├── onboarding.py
│       │   │   │   ├── orchestration.py
│       │   │   │   ├── plugins.py
│       │   │   │   ├── remote_devices.py
│       │   │   │   ├── system.py
│       │   │   │   ├── tokens.py
│       │   │   │   ├── trace_search.py
│       │   │   │   ├── trading.py
│       │   │   │   └── uploads.py
│       │   │   ├── schemas/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── agents.py
│       │   │   │   ├── benchmark.py
│       │   │   │   ├── config.py
│       │   │   │   ├── custom_backtest.py
│       │   │   │   ├── market.py
│       │   │   │   ├── memory.py
│       │   │   │   ├── missions.py
│       │   │   │   ├── observability.py
│       │   │   │   ├── onboarding.py
│       │   │   │   ├── orchestration.py
│       │   │   │   ├── remote_devices.py
│       │   │   │   ├── risk.py
│       │   │   │   ├── settings_vault.py
│       │   │   │   ├── system.py
│       │   │   │   └── trading.py
│       │   │   ├── __init__.py
│       │   │   ├── api.py
│       │   │   ├── api_gateway_adapter.py
│       │   │   ├── auth.py
│       │   │   ├── middleware.py
│       │   │   └── ui_bridge_adapter.py
│       │   ├── gateway/
│       │   │   ├── __init__.py
│       │   │   ├── agent_runtime.py
│       │   │   ├── api_server.py
│       │   │   ├── schemas.py
│       │   │   ├── webhook_ingress.py
│       │   │   └── webhook_normalizer.py
│       │   ├── telegram/
│       │   │   ├── controllers/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── admin_missions.py
│       │   │   │   ├── admin_models.py
│       │   │   │   ├── admin_ops.py
│       │   │   │   ├── admin_plugins.py
│       │   │   │   ├── admin_strategies.py
│       │   │   │   ├── callback_dispatch.py
│       │   │   │   ├── callback_execution.py
│       │   │   │   ├── callback_plugins_models.py
│       │   │   │   ├── common.py
│       │   │   │   ├── lifecycle.py
│       │   │   │   ├── market_charts.py
│       │   │   │   ├── market_intel.py
│       │   │   │   ├── media.py
│       │   │   │   ├── media_vision.py
│       │   │   │   ├── outbound.py
│       │   │   │   ├── system_analytics.py
│       │   │   │   ├── system_ops.py
│       │   │   │   ├── trading_control.py
│       │   │   │   ├── trading_orders.py
│       │   │   │   └── trading_overrides.py
│       │   │   ├── formatters/
│       │   │   │   ├── __init__.py
│       │   │   │   ├── report_builders.py
│       │   │   │   └── text_builders.py
│       │   │   ├── handlers/
│       │   │   │   ├── __init__.py
│       │   │   │   └── trading_commands.py
│       │   │   ├── __init__.py
│       │   │   ├── base.py
│       │   │   ├── bot.py
│       │   │   ├── chat_agent.py
│       │   │   ├── command_router.py
│       │   │   ├── fuzzy_router.py
│       │   │   ├── message_formatter.py
│       │   │   ├── message_slips.py
│       │   │   ├── voice_handler.py
│       │   │   ├── voice_safety_gate.py
│       │   │   └── voice_transcribe.py
│       │   ├── __init__.py
│       │   └── runtime_wiring.py
│       └── __init__.py
│   ├── e2e/
│   │   ├── dashboard_e2e.spec.ts
│   │   ├── global_teardown.ts
│   │   ├── missions_and_profiles.spec.ts
│   │   ├── mobile_remote_e2e.spec.ts
│   │   ├── model_catalog_studio.spec.ts
│   │   ├── onboarding_and_nodes.spec.ts
│   │   └── start_e2e_server.py
│   ├── public/
│   │   ├── favicon.svg
│   │   ├── icons.svg
│   │   └── mobius-master.svg
│   ├── src/
│   │   ├── __tests__/
│   │   │   └── AppAndMain.test.tsx
│   │   ├── components/
│   │   │   ├── __tests__/
│   │   │   │   ├── ApprovalModal.test.tsx
│   │   │   │   ├── AuthAndTerminal.test.tsx
│   │   │   │   ├── BacktestPanel.test.tsx
│   │   │   │   ├── CandlestickChart.test.tsx
│   │   │   │   ├── CommandPalette.test.tsx
│   │   │   │   ├── ErrorBoundaryAndModals.test.tsx
│   │   │   │   ├── Header.test.tsx
│   │   │   │   ├── HeaderAndManualOrder.test.tsx
│   │   │   │   ├── ManualOrderDrawer.test.tsx
│   │   │   │   ├── ModelCatalogStudio.test.tsx
│   │   │   │   ├── PositionsTableAndModals.test.tsx
│   │   │   │   ├── RaceConditionGuards.test.tsx
│   │   │   │   ├── RiskAndSystemPanels.test.tsx
│   │   │   │   ├── RiskPanel.test.tsx
│   │   │   │   ├── SettingsWorkspace.test.tsx
│   │   │   │   ├── SignalsBacktestTerminal.test.tsx
│   │   │   │   ├── SignalsTriggersPanel.test.tsx
│   │   │   │   ├── SystemPanel.test.tsx
│   │   │   │   └── WeekendGapBanner.test.tsx
│   │   │   ├── charts/
│   │   │   │   ├── __tests__/
│   │   │   │   │   ├── CandlestickChartFull.test.tsx
│   │   │   │   │   ├── CandlestickHelpers.test.tsx
│   │   │   │   │   ├── ChartDrawingsAndPanes.test.tsx
│   │   │   │   │   ├── ChartsAndGauges.test.tsx
│   │   │   │   │   └── IndicatorStudio.test.tsx
│   │   │   │   ├── candlestick/
│   │   │   │   │   ├── ChartControlsToolbar.tsx
│   │   │   │   │   ├── ChartHud.tsx
│   │   │   │   │   ├── ChartPaneControlsBar.tsx
│   │   │   │   │   ├── ChartStatusBar.tsx
│   │   │   │   │   ├── chartUtils.ts
│   │   │   │   │   ├── renderCustomIndicatorSeries.ts
│   │   │   │   │   ├── renderOscillatorPanes.ts
│   │   │   │   │   ├── renderOverlaySeries.ts
│   │   │   │   │   ├── renderPriceLines.ts
│   │   │   │   │   └── useChartWorkspaceData.ts
│   │   │   │   ├── drawings/
│   │   │   │   │   ├── DrawingPrimitive.ts
│   │   │   │   │   ├── DrawingToolbar.tsx
│   │   │   │   │   ├── geometry.ts
│   │   │   │   │   ├── types.ts
│   │   │   │   │   └── useChartDrawings.ts
│   │   │   │   ├── indicator_studio/
│   │   │   │   │   └── tabs/
│   │   │   │   │       ├── CustomIndicatorsTab.tsx
│   │   │   │   │       ├── ExecutionTab.tsx
│   │   │   │   │       ├── OscillatorsTab.tsx
│   │   │   │   │       ├── OverlaysSecondaryRows.tsx
│   │   │   │   │       ├── OverlaysTab.tsx
│   │   │   │   │       └── SmcTab.tsx
│   │   │   │   ├── CandlestickChart.tsx
│   │   │   │   ├── DecisionDistribution.tsx
│   │   │   │   ├── EquityChart.tsx
│   │   │   │   ├── FactorHeatmap.tsx
│   │   │   │   ├── IndicatorStudioHeader.tsx
│   │   │   │   ├── IndicatorStudioPopover.tsx
│   │   │   │   ├── VixSparkline.tsx
│   │   │   │   └── WinRateGauge.tsx
│   │   │   ├── layout/
│   │   │   │   ├── __tests__/
│   │   │   │   │   └── LayoutComponents.test.tsx
│   │   │   │   ├── header/
│   │   │   │   │   └── HeaderTelemetryAndModals.tsx
│   │   │   │   ├── BreadcrumbBar.tsx
│   │   │   │   ├── GlobalStatusBar.tsx
│   │   │   │   ├── Header.tsx
│   │   │   │   ├── MobileNavDrawer.tsx
│   │   │   │   └── navigation.ts
│   │   │   ├── mobile/
│   │   │   │   ├── __tests__/
│   │   │   │   │   └── MobileRemoteShell.test.tsx
│   │   │   │   ├── MobileBottomNav.tsx
│   │   │   │   ├── MobileCockpitView.tsx
│   │   │   │   ├── MobileEmergencyKillCard.tsx
│   │   │   │   ├── MobilePositionsApprovals.tsx
│   │   │   │   ├── MobileRemoteShell.tsx
│   │   │   │   └── QrPairingWelcome.tsx
│   │   │   ├── nodes/
│   │   │   │   ├── __tests__/
│   │   │   │   │   └── NodeSwitcherAndSync.test.tsx
│   │   │   │   ├── AddNodeModal.tsx
│   │   │   │   ├── NodeSwitcherBar.tsx
│   │   │   │   ├── RemoteDevicesCard.tsx
│   │   │   │   └── SyncToVpsModal.tsx
│   │   │   ├── onboarding/
│   │   │   │   ├── __tests__/
│   │   │   │   │   └── OnboardingHub.test.tsx
│   │   │   │   ├── OnboardingHub.tsx
│   │   │   │   ├── SpotlightTour.tsx
│   │   │   │   ├── StepAiBrain.tsx
│   │   │   │   ├── StepMt5Terminal.tsx
│   │   │   │   ├── StepRemoteConnect.tsx
│   │   │   │   └── StepToolsAndProfile.tsx
│   │   │   ├── panels/
│   │   │   │   ├── __tests__/
│   │   │   │   │   ├── CatalogPluginsSessionsSkills.test.tsx
│   │   │   │   │   ├── ChatCockpitDossierPanels.test.tsx
│   │   │   │   │   ├── CoreFeedAnalysisEdgeBrief.test.tsx
│   │   │   │   │   ├── Fase2Workspace1.test.tsx
│   │   │   │   │   ├── Fase3BriefDataHub.test.tsx
│   │   │   │   │   ├── Fase4TerminalAndHistory.test.tsx
│   │   │   │   │   ├── GraphVisualizerPanel.test.tsx
│   │   │   │   │   ├── MarketPerfPanels.test.tsx
│   │   │   │   │   ├── MissionsAndCustomProfiles.test.tsx
│   │   │   │   │   ├── ObservabilityPanel.test.tsx
│   │   │   │   │   ├── OpsBenchmarkMemoryDebates.test.tsx
│   │   │   │   │   ├── StrategyAndBenchmarkLab.test.tsx
│   │   │   │   │   ├── SubPanelsGapClosure.test.tsx
│   │   │   │   │   └── TokenAuditPanels.test.tsx
│   │   │   │   ├── backtest/
│   │   │   │   │   ├── BacktestAnalyticsStrip.tsx
│   │   │   │   │   ├── BacktestLaunchAndRunsRow.tsx
│   │   │   │   │   ├── BacktestMetricsAndTradesView.tsx
│   │   │   │   │   └── CustomStrategyStudio.tsx
│   │   │   │   ├── benchmark/
│   │   │   │   │   ├── BenchmarkComparisonTable.tsx
│   │   │   │   │   ├── BenchmarkLeaderboardAndRuns.tsx
│   │   │   │   │   ├── BenchmarkQuadrantCard.tsx
│   │   │   │   │   └── BenchmarkTaskWizard.tsx
│   │   │   │   ├── brief/
│   │   │   │   │   └── MacroBriefSections.tsx
│   │   │   │   ├── brief_data/
│   │   │   │   │   ├── AssetAnalysisWorkspace.tsx
│   │   │   │   │   ├── CalendarCotWorkspace.tsx
│   │   │   │   │   ├── FedWatchWorkspace.tsx
│   │   │   │   │   ├── NewsFeedWorkspace.tsx
│   │   │   │   │   ├── SentimentWorkspace.tsx
│   │   │   │   │   ├── TradeSignalWorkspace.tsx
│   │   │   │   │   ├── TwitterFeedWorkspace.tsx
│   │   │   │   │   └── VixWorkspace.tsx
│   │   │   │   ├── chat/
│   │   │   │   │   ├── ChatApprovalCard.tsx
│   │   │   │   │   └── chatApprovalHelpers.ts
│   │   │   │   ├── cockpit/
│   │   │   │   │   └── useCockpitEquity.ts
│   │   │   │   ├── config/
│   │   │   │   │   ├── __tests__/
│   │   │   │   │   │   ├── SchemaConfigEngine.test.tsx
│   │   │   │   │   │   └── StrategyProfileGovernanceCard.test.tsx
│   │   │   │   │   ├── ConfigDiffModal.tsx
│   │   │   │   │   ├── ConfigEditorMasthead.tsx
│   │   │   │   │   ├── engineDataCatalog.ts
│   │   │   │   │   ├── FieldControlRenderer.tsx
│   │   │   │   │   ├── PaperConfigSection.tsx
│   │   │   │   │   ├── settingsCatalogTypes.ts
│   │   │   │   │   ├── SettingsConfigContext.tsx
│   │   │   │   │   ├── settingsConfigHook.ts
│   │   │   │   │   ├── settingsFieldCatalog.ts
│   │   │   │   │   ├── SettingsSectionRenderer.tsx
│   │   │   │   │   ├── StickySaveBar.tsx
│   │   │   │   │   ├── StrategyProfileGovernanceCard.tsx
│   │   │   │   │   ├── SymbolsConfigSection.tsx
│   │   │   │   │   └── tradeRiskCatalog.ts
│   │   │   │   ├── debates/
│   │   │   │   │   └── DebateOutcomeCard.tsx
│   │   │   │   ├── dossier/
│   │   │   │   │   └── DossierStagesView.tsx
│   │   │   │   ├── graph/
│   │   │   │   │   ├── GraphCanvasSvg.tsx
│   │   │   │   │   ├── GraphControls.tsx
│   │   │   │   │   ├── GraphEdge.tsx
│   │   │   │   │   ├── GraphHeaderToolbar.tsx
│   │   │   │   │   ├── GraphInspector.tsx
│   │   │   │   │   ├── GraphNode.tsx
│   │   │   │   │   ├── GraphSteerModal.tsx
│   │   │   │   │   └── graphUtils.ts
│   │   │   │   ├── market_data/
│   │   │   │   │   ├── FedWatchCotRow.tsx
│   │   │   │   │   ├── MacroCalendarBiasRow.tsx
│   │   │   │   │   ├── SentimentYieldsRow.tsx
│   │   │   │   │   ├── TechnicalSmcCard.tsx
│   │   │   │   │   └── WatchlistVixRow.tsx
│   │   │   │   ├── memory/
│   │   │   │   │   ├── AgentMemoriesAndCoreLayersView.tsx
│   │   │   │   │   ├── MemoryLessonsAndPlaybooksView.tsx
│   │   │   │   │   ├── MemoryReflectionsView.tsx
│   │   │   │   │   └── MemorySearchResultsView.tsx
│   │   │   │   ├── observability/
│   │   │   │   │   ├── HarnessTelemetryCard.tsx
│   │   │   │   │   ├── LineageTab.tsx
│   │   │   │   │   ├── OverviewMetricsTab.tsx
│   │   │   │   │   ├── TraceInspectorTab.tsx
│   │   │   │   │   ├── TraceWaterfallTimeline.tsx
│   │   │   │   │   ├── TrajectoriesTab.tsx
│   │   │   │   │   └── types.ts
│   │   │   │   ├── performance/
│   │   │   │   │   ├── PaperGraduationCard.tsx
│   │   │   │   │   ├── PerformanceBySymbolTable.tsx
│   │   │   │   │   └── QuantTearsheetCard.tsx
│   │   │   │   ├── plugins/
│   │   │   │   │   ├── InstalledPluginsView.tsx
│   │   │   │   │   ├── MarketplaceAndPipViews.tsx
│   │   │   │   │   └── PluginConfigDrawer.tsx
│   │   │   │   ├── positions/
│   │   │   │   │   ├── PositionModals.tsx
│   │   │   │   │   └── PositionRow.tsx
│   │   │   │   ├── risk/
│   │   │   │   │   ├── RiskProtocolsAndGuardianRow.tsx
│   │   │   │   │   └── RiskScorecardAndMatrixRow.tsx
│   │   │   │   ├── sessions/
│   │   │   │   │   └── SessionTranscriptPane.tsx
│   │   │   │   ├── settings/
│   │   │   │   │   ├── llm/
│   │   │   │   │   │   ├── DiscoveryBrowserModal.tsx
│   │   │   │   │   │   ├── ModelCatalogSection.tsx
│   │   │   │   │   │   ├── ModelEditorModal.tsx
│   │   │   │   │   │   ├── ProvidersManagerSection.tsx
│   │   │   │   │   │   └── ReplaceDeleteModal.tsx
│   │   │   │   │   ├── AppPreferencesTab.tsx
│   │   │   │   │   ├── BudgetSettingsTab.tsx
│   │   │   │   │   ├── CredentialVaultTab.tsx
│   │   │   │   │   ├── EngineDataSettingsTab.tsx
│   │   │   │   │   ├── GlobalSettingsSearch.tsx
│   │   │   │   │   ├── LlmSettingsTab.tsx
│   │   │   │   │   ├── PluginsMcpSettingsTab.tsx
│   │   │   │   │   └── TradeRiskSettingsTab.tsx
│   │   │   │   ├── signals/
│   │   │   │   │   ├── ConditionalTriggersCard.tsx
│   │   │   │   │   ├── Mt5SignalsHistoryCard.tsx
│   │   │   │   │   ├── OrderAuditTrailCard.tsx
│   │   │   │   │   └── signalConditionParser.ts
│   │   │   │   ├── skills/
│   │   │   │   │   ├── SkillCatalogAndModals.tsx
│   │   │   │   │   └── SkillStudioTab.tsx
│   │   │   │   ├── system/
│   │   │   │   │   ├── LiveLogsViewerCard.tsx
│   │   │   │   │   └── SystemQualityAndTelemetryCards.tsx
│   │   │   │   ├── terminal/
│   │   │   │   │   ├── PendingOrdersTab.tsx
│   │   │   │   │   └── RiskStatusStrip.tsx
│   │   │   │   ├── tokens/
│   │   │   │   │   ├── TokenCharts.tsx
│   │   │   │   │   ├── TokenRecentStreamCard.tsx
│   │   │   │   │   ├── TokenRoleTable.tsx
│   │   │   │   │   └── TokenSummaryCardsRow.tsx
│   │   │   │   ├── ActivityFeed.tsx
│   │   │   │   ├── AgentChatPanel.tsx
│   │   │   │   ├── agentRoomMerge.ts
│   │   │   │   ├── AnalysisGrid.tsx
│   │   │   │   ├── AutonomousMissionsTab.tsx
│   │   │   │   ├── BacktestPanel.tsx
│   │   │   │   ├── BenchmarkPanel.tsx
│   │   │   │   ├── ClosedTradesHistoryPanel.tsx
│   │   │   │   ├── DebateOutcomesPanel.tsx
│   │   │   │   ├── DecisionDossierModal.tsx
│   │   │   │   ├── EdgeMetricsPanel.tsx
│   │   │   │   ├── GraphVisualizerPanel.tsx
│   │   │   │   ├── MacroBriefPanel.tsx
│   │   │   │   ├── MemoryBrowserPanel.tsx
│   │   │   │   ├── ObservabilityPanel.tsx
│   │   │   │   ├── PerformancePanel.tsx
│   │   │   │   ├── PluginManagerPanel.tsx
│   │   │   │   ├── PositionsTable.tsx
│   │   │   │   ├── RiskPanel.tsx
│   │   │   │   ├── SessionBrowserPanel.tsx
│   │   │   │   ├── SettingsWorkspace.tsx
│   │   │   │   ├── SignalsTriggersPanel.tsx
│   │   │   │   ├── SkillManagerPanel.tsx
│   │   │   │   ├── SubAgentsWorkspace.tsx
│   │   │   │   ├── SystemPanel.tsx
│   │   │   │   ├── TerminalPanel.tsx
│   │   │   │   ├── TerminalWorkspace.tsx
│   │   │   │   └── TokenAuditPanel.tsx
│   │   │   └── ui/
│   │   │       ├── __tests__/
│   │   │       │   ├── LocalEngineBootScreen.test.tsx
│   │   │       │   ├── UiInteractiveAndMarkdown.test.tsx
│   │   │       │   └── UiPrimitives.test.tsx
│   │   │       ├── ApprovalModal.tsx
│   │   │       ├── AuthModal.tsx
│   │   │       ├── Badge.tsx
│   │   │       ├── BootSequence.tsx
│   │   │       ├── CommandPalette.tsx
│   │   │       ├── ConfirmModal.tsx
│   │   │       ├── EditorialViews.tsx
│   │   │       ├── EmptyState.tsx
│   │   │       ├── ErrorBoundary.tsx
│   │   │       ├── Icons.tsx
│   │   │       ├── KeyboardShortcutsPanel.tsx
│   │   │       ├── LocalEngineBootScreen.tsx
│   │   │       ├── ManualOrderDrawer.tsx
│   │   │       ├── MarkdownRenderer.tsx
│   │   │       ├── MonikaInfiniteIcon.tsx
│   │   │       ├── OrderTicketForm.tsx
│   │   │       ├── Skeleton.tsx
│   │   │       ├── StatusIndicator.tsx
│   │   │       ├── StructuredThesisView.tsx
│   │   │       ├── TypewriterButton.tsx
│   │   │       ├── VuMeter.tsx
│   │   │       └── WeekendGapBanner.tsx
│   │   ├── data/
│   │   │   └── workspace_presets.json
│   │   ├── hooks/
│   │   │   ├── __tests__/
│   │   │   │   ├── useAgentChatWs.test.ts
│   │   │   │   ├── usePolling.test.ts
│   │   │   │   └── useWebSocket.test.ts
│   │   │   ├── useAgentChatWs.ts
│   │   │   ├── usePolling.ts
│   │   │   └── useWebSocket.ts
│   │   ├── lib/
│   │   │   ├── __tests__/
│   │   │   │   ├── apiAndCore.test.ts
│   │   │   │   ├── apiClient.test.ts
│   │   │   │   ├── apiOnboardingRemote.test.ts
│   │   │   │   ├── chartWorkspaceHelpers.test.ts
│   │   │   │   ├── editorialFormatters.test.ts
│   │   │   │   ├── formatters.test.ts
│   │   │   │   ├── i18nCopy.test.ts
│   │   │   │   ├── nativeBridge.test.ts
│   │   │   │   ├── nodeRegistry.test.ts
│   │   │   │   └── soundEffects.test.ts
│   │   │   ├── api.ts
│   │   │   ├── apiClient.ts
│   │   │   ├── apiCore.ts
│   │   │   ├── apiOnboardingRemote.ts
│   │   │   ├── chartWorkspaceHelpers.ts
│   │   │   ├── editorialFormatters.ts
│   │   │   ├── formatters.ts
│   │   │   ├── i18nCopy.ts
│   │   │   ├── nativeBridge.ts
│   │   │   ├── nodeRegistry.ts
│   │   │   ├── safeCollection.ts
│   │   │   ├── soundEffects.ts
│   │   │   └── wsAuth.ts
│   │   ├── store/
│   │   │   ├── __tests__/
│   │   │   │   ├── chartConfigStoreHelpers.test.ts
│   │   │   │   └── dashboardStore.test.ts
│   │   │   ├── chartConfigStoreHelpers.ts
│   │   │   ├── dashboardStore.ts
│   │   │   └── uiBridgeCommands.ts
│   │   ├── test/
│   │   │   └── setup.ts
│   │   ├── theme/
│   │   │   ├── __tests__/
│   │   │   │   └── tokens.test.ts
│   │   │   ├── generated-tokens.css
│   │   │   ├── generated-tokens.ts
│   │   │   └── tokens.ts
│   │   ├── types/
│   │   │   ├── openapi.json
│   │   │   ├── openapi.ts
│   │   │   └── ui.ts
│   │   ├── App.css
│   │   ├── App.tsx
│   │   ├── index.css
│   │   └── main.tsx
│   ├── .gitignore
│   ├── .oxlintrc.json
│   ├── index.html
│   ├── package-lock.json
│   ├── package.json
│   ├── playwright.config.ts
│   ├── README.md
│   ├── tsconfig.app.json
│   ├── tsconfig.json
│   ├── tsconfig.node.json
│   ├── vite.config.ts
│   └── vitest.config.ts
│   ├── architecture/
│   │   ├── test_ab_parity_and_resolution.py
│   │   ├── test_api_frontend_contract.py
│   │   ├── test_backend_frontend_parity.py
│   │   ├── test_backtest_accounting_and_parity_invariants.py
│   │   ├── test_canonical_domain_ports.py
│   │   ├── test_ci_and_deploy_parity.py
│   │   ├── test_contract10_decoupling.py
│   │   ├── test_cross_layer_key_parity.py
│   │   ├── test_delegate_and_worktree_parity.py
│   │   ├── test_deployment_configs.py
│   │   ├── test_design_token_drift.py
│   │   ├── test_docs_parity.py
│   │   ├── test_domain_ports_compliance.py
│   │   ├── test_ea_bridge_contract.py
│   │   ├── test_engineering_ratchets.py
│   │   ├── test_env_example_parity.py
│   │   ├── test_factor_primitives_rust_parity.py
│   │   ├── test_god_object_decomposition_audit.py
│   │   ├── test_harness_role_convergence_contract.py
│   │   ├── test_hierarchical_risk_parity.py
│   │   ├── test_langgraph_backtest_parity.py
│   │   ├── test_layer_contracts.py
│   │   ├── test_p2c_monika_api_route_contract.py
│   │   ├── test_prompt_tool_stubs_exist_in_registry.py
│   │   ├── test_provider_resilience_contracts.py
│   │   ├── test_regime_and_factor_parity.py
│   │   ├── test_risk_contract_sync.py
│   │   ├── test_role_parity_wiring_and_cron.py
│   │   ├── test_runtime_rss_hygiene.py
│   │   ├── test_rust_kernels_parity.py
│   │   ├── test_rust_risk_parity.py
│   │   ├── test_rust_simulation_parity.py
│   │   ├── test_settings_keys_audit.py
│   │   ├── test_skill_risk_contract_sync.py
│   │   ├── test_skills_sandbox_contracts.py
│   │   ├── test_tool_registry_parity.py
│   │   ├── test_unified_risk_contract_and_gates.py
│   │   └── test_wiring_audit_probes.py
│   ├── e2e/
│   │   ├── test_cli_daemon_and_telegram_e2e.py
│   │   ├── test_crash_recovery_and_chaos_e2e.py
│   │   ├── test_full_trading_lifecycle_e2e.py
│   │   ├── test_golden_eval_replay_e2e.py
│   │   └── test_real_functional_verification.py
│   ├── evals/
│   │   └── test_decision_tool_routing_eval.py
│   ├── fixtures/
│   │   ├── benchmark/
│   │   │   └── model_all.csv
│   │   ├── macro/
│   │   │   ├── fomc_press_conference_transcript.txt
│   │   │   └── raw_unfiltered_transcript_12p.txt
│   │   ├── prompt_eval/
│   │   │   └── smc_ict_fixtures.json
│   │   └── format_cases.json
│   ├── integration/
│   │   ├── application/
│   │   │   ├── agent/
│   │   │   │   ├── chat/
│   │   │   │   │   ├── test_chat_router_tiers.py
│   │   │   │   │   └── test_session_integration.py
│   │   │   │   └── harness/
│   │   │   │       └── test_critical_harness.py
│   │   │   ├── analysis/
│   │   │   │   ├── calculators/
│   │   │   │   │   ├── test_calculators_and_stage2_bundler_fixes.py
│   │   │   │   │   ├── test_central_bank_rates.py
│   │   │   │   │   ├── test_economic_surprise.py
│   │   │   │   │   └── test_level_optimizer_rr_pairing.py
│   │   │   │   ├── debate/
│   │   │   │   │   └── test_roles_convergence_and_harness_db.py
│   │   │   │   ├── memory/
│   │   │   │   │   └── test_layered_memory.py
│   │   │   │   ├── recursive_harness/
│   │   │   │   │   └── test_recursive_harness_integration.py
│   │   │   │   ├── schemas/
│   │   │   │   │   └── test_log_issues_and_paper_trade_fixes.py
│   │   │   │   ├── stages/
│   │   │   │   │   └── test_sota_harness_integration.py
│   │   │   │   ├── strategies/
│   │   │   │   │   ├── test_alpha_discovery_closed_loop.py
│   │   │   │   │   ├── test_hybrid_phase_ab_gates.py
│   │   │   │   │   ├── test_hybrid_phase_cd_execution.py
│   │   │   │   │   ├── test_paper_incubation_loop.py
│   │   │   │   │   ├── test_signal_arbitrator_confirmation.py
│   │   │   │   │   ├── test_signal_arbitrator_timesfm.py
│   │   │   │   │   └── test_three_core_strategies_and_pipeline.py
│   │   │   │   └── tools/
│   │   │   │       ├── test_conversational_gaps_fixes.py
│   │   │   │       ├── test_file_tool_catalog_integration.py
│   │   │   │       ├── test_general_harness_integration.py
│   │   │   │       ├── test_telegram_tools_integration.py
│   │   │   │       └── test_workspace_mcp_integration.py
│   │   │   ├── analytics/
│   │   │   │   ├── test_paper_tracker_accounting.py
│   │   │   │   ├── test_paper_tracker_fix.py
│   │   │   │   └── test_trade_lifecycle_immutability.py
│   │   │   ├── backtest/
│   │   │   │   └── test_profiles_and_harness.py
│   │   │   ├── benchmark/
│   │   │   │   ├── test_benchmark_engine_and_integration.py
│   │   │   │   └── test_judge_ensemble_integration.py
│   │   │   ├── execution/
│   │   │   │   └── service/
│   │   │   │       └── test_execution_recovery_invariants.py
│   │   │   ├── graph/
│   │   │   │   ├── test_graph_workflow.py
│   │   │   │   ├── test_portfolio_synthesis_key_safety.py
│   │   │   │   └── test_signal_arbitrator_runtime_integration.py
│   │   │   ├── main/
│   │   │   │   └── test_trading_agent_harness_integration.py
│   │   │   ├── plugins/
│   │   │   │   └── test_domain_plugins_integration.py
│   │   │   ├── protocol/
│   │   │   │   └── test_f6_crit30_protocol_fail_closed_and_batch_cds.py
│   │   │   ├── scheduler/
│   │   │   │   ├── test_cache_warmer_integration.py
│   │   │   │   ├── test_fortress_and_exits.py
│   │   │   │   ├── test_position_state_cache.py
│   │   │   │   └── test_scheduler.py
│   │   │   └── services/
│   │   │       ├── test_financial_safety_interfaces.py
│   │   │       └── test_safety_and_graduation_ssot.py
│   │   ├── core/
│   │   │   ├── primitives/
│   │   │   │   └── test_order_state_machine_parity.py
│   │   │   ├── streaming/
│   │   │   │   ├── test_omnichannel_and_hitl.py
│   │   │   │   ├── test_rescued_capabilities.py
│   │   │   │   └── test_wiring_and_extractions.py
│   │   │   └── telemetry/
│   │   │       ├── test_core_and_features_wiring.py
│   │   │       ├── test_dashboard_api.py
│   │   │       └── test_dashboard_observability_endpoints.py
│   │   ├── domain/
│   │   │   ├── execution/
│   │   │   │   └── test_modular_execution_service.py
│   │   │   ├── indicators/
│   │   │   │   └── test_safety_invariants.py
│   │   │   └── risk/
│   │   │       ├── test_duplicate_entry_guard.py
│   │   │       ├── test_execution_simulator.py
│   │   │       ├── test_flash_crash_risk_gate.py
│   │   │       ├── test_gateways_and_approvals.py
│   │   │       ├── test_hybrid_8asset_profile_b_fortress.py
│   │   │       ├── test_risk_gate_expectancy.py
│   │   │       └── test_weekly_drawdown_source.py
│   │   ├── infrastructure/
│   │   │   ├── brokers/
│   │   │   │   ├── mt5/
│   │   │   │   │   └── test_institutional.py
│   │   │   │   ├── test_order_kill_ea_safety.py
│   │   │   │   └── test_order_reconciliation.py
│   │   │   ├── data_ingestion/
│   │   │   │   ├── test_architecture_parity.py
│   │   │   │   ├── test_core_invariants.py
│   │   │   │   ├── test_data_ingestion_coverage_closure.py
│   │   │   │   ├── test_issue_investigation_reproduction.py
│   │   │   │   ├── test_live_macro_fetching.py
│   │   │   │   ├── test_mt5_watchdog_scrapers.py
│   │   │   │   └── test_sovereign_yield_spreads.py
│   │   │   ├── database/
│   │   │   │   ├── repositories/
│   │   │   │   │   ├── test_repositories.py
│   │   │   │   │   └── test_risk_and_repository_hardening.py
│   │   │   │   ├── test_bond_yields.py
│   │   │   │   ├── test_central_bank_watch.py
│   │   │   │   ├── test_core_invariants.py
│   │   │   │   ├── test_daily_range_timesfm.py
│   │   │   │   ├── test_flash_crash_detector.py
│   │   │   │   ├── test_multi_timeframe_tool.py
│   │   │   │   ├── test_numeric_dual_write.py
│   │   │   │   ├── test_postgresql_parity.py
│   │   │   │   ├── test_regime_b_confluence_verification.py
│   │   │   │   ├── test_safe_bulk_upsert.py
│   │   │   │   ├── test_schema_completeness_and_migrations.py
│   │   │   │   ├── test_session_search.py
│   │   │   │   ├── test_sqlite_concurrency_fix.py
│   │   │   │   ├── test_sqlite_engines_and_ops.py
│   │   │   │   ├── test_structure.py
│   │   │   │   ├── test_system_config_upsert.py
│   │   │   │   └── test_token_auditor.py
│   │   │   ├── llm/
│   │   │   │   └── test_market_data_and_broker_invariants.py
│   │   │   ├── mcp/
│   │   │   │   ├── test_mcp_and_integrations.py
│   │   │   │   └── test_mcp_dispatcher_and_routes.py
│   │   │   ├── ml/
│   │   │   │   └── test_timesfm_engine.py
│   │   │   ├── providers/
│   │   │   │   ├── test_chat_agent_deep_research.py
│   │   │   │   └── test_chat_agent_deep_research_stress.py
│   │   │   └── sandboxes/
│   │   │       └── test_redteam_and_invariants.py
│   │   └── interfaces/
│   │       ├── cli/
│   │       │   └── test_strategy_interfaces.py
│   │       ├── dashboard/
│   │       │   ├── conftest.py
│   │       │   ├── test_alpha_observability_partitioning.py
│   │       │   ├── test_chart_workspace_and_stage2_integration.py
│   │       │   ├── test_cost_tracking_dashboard.py
│   │       │   ├── test_critical_fixes_verification.py
│   │       │   ├── test_dashboard_action_endpoints.py
│   │       │   ├── test_dashboard_backtest_routes.py
│   │       │   ├── test_dashboard_memory_routes.py
│   │       │   ├── test_dashboard_observability.py
│   │       │   ├── test_dashboard_plugins_routes.py
│   │       │   ├── test_dashboard_security_invariants.py
│   │       │   ├── test_harness_routes.py
│   │       │   ├── test_intelligence_routes.py
│   │       │   ├── test_issue1_and_adversarial_serialization_e2e.py
│   │       │   ├── test_lab_and_benchmark_routes.py
│   │       │   ├── test_modular_routes.py
│   │       │   └── test_terminal_and_trade_history_routes.py
│   │       ├── gateway/
│   │       │   ├── test_channels_router_and_unified_migration.py
│   │       │   ├── test_domain_neutral_routing_and_gateway.py
│   │       │   └── test_gateway_and_api_server.py
│   │       ├── runtime_wiring/
│   │       │   └── test_security_hardening.py
│   │       └── telegram/
│   │           ├── test_outbound_queue_and_sync.py
│   │           ├── test_real_metrics_regressions.py
│   │           ├── test_security_safety_regressions.py
│   │           └── test_telegram_enhancements.py
│   ├── support/
│   │   ├── __init__.py
│   │   ├── ast_index.py
│   │   ├── golden_news_classification.py
│   │   ├── monika_fast_plugin.py
│   │   ├── replay_provider.py
│   │   └── smart_cache.py
│   ├── unit/
│   │   ├── application/
│   │   │   ├── agent/
│   │   │   │   ├── agent_loop/
│   │   │   │   │   └── test_agent_loop.py
│   │   │   │   ├── chat/
│   │   │   │   │   ├── test_chat_cache_invariance.py
│   │   │   │   │   ├── test_chat_grounding_and_causal_inquiry.py
│   │   │   │   │   ├── test_chat_memory_budget.py
│   │   │   │   │   ├── test_chat_reset_completeness.py
│   │   │   │   │   ├── test_file_write_approval.py
│   │   │   │   │   ├── test_mcp_write_approval.py
│   │   │   │   │   ├── test_wave15d_coordinator_100.py
│   │   │   │   │   ├── test_wave3c2b_chat_coordinator_tiers.py
│   │   │   │   │   └── test_wave3c2b_chat_core_and_actions.py
│   │   │   │   ├── chat_compaction/
│   │   │   │   │   └── test_chat_compaction_and_control.py
│   │   │   │   ├── chat_tool_router/
│   │   │   │   │   ├── test_cb_differ_wiring.py
│   │   │   │   │   ├── test_chat_tool_router.py
│   │   │   │   │   ├── test_chat_tool_router_legacy_root.py
│   │   │   │   │   ├── test_chat_tool_router_semantic.py
│   │   │   │   │   ├── test_chat_tool_router_stress.py
│   │   │   │   │   ├── test_progressive_tools.py
│   │   │   │   │   ├── test_unified_intent_router_42_scenarios.py
│   │   │   │   │   └── test_wave3c2b_router_full.py
│   │   │   │   ├── error_classifier/
│   │   │   │   │   └── test_core_and_error_taxonomy.py
│   │   │   │   ├── harness/
│   │   │   │   │   ├── test_action_reviewer_prompt_injection.py
│   │   │   │   │   ├── test_adaptive_context_engine.py
│   │   │   │   │   ├── test_advanced_harness_enhancements.py
│   │   │   │   │   ├── test_agent_harness.py
│   │   │   │   │   ├── test_agent_harness_steering_truncation.py
│   │   │   │   │   ├── test_batch_planner_file_barriers.py
│   │   │   │   │   ├── test_cache_and_overflow.py
│   │   │   │   │   ├── test_context_compressor.py
│   │   │   │   │   ├── test_context_compressor_hardening.py
│   │   │   │   │   ├── test_continuity_memory_subagents.py
│   │   │   │   │   ├── test_di_ws_otlp_evals.py
│   │   │   │   │   ├── test_durable_surface_and_compaction_phase2.py
│   │   │   │   │   ├── test_error_classifier.py
│   │   │   │   │   ├── test_fase0a_safety_patch_ptc_regressions.py
│   │   │   │   │   ├── test_fase0c_compaction_loop_routing_telemetry.py
│   │   │   │   │   ├── test_fase2_async_subagents_and_dag_swarm.py
│   │   │   │   │   ├── test_foundations_and_budgets.py
│   │   │   │   │   ├── test_grounding_hijack_and_outbound_awareness.py
│   │   │   │   │   ├── test_harness_and_registry_consolidation.py
│   │   │   │   │   ├── test_harness_effort_recovery_and_antislop.py
│   │   │   │   │   ├── test_harness_enhancements.py
│   │   │   │   │   ├── test_harness_resilience.py
│   │   │   │   │   ├── test_harness_security_and_invariants.py
│   │   │   │   │   ├── test_loop_fs_terminal_reporting.py
│   │   │   │   │   ├── test_mandatory_tool_enforcement.py
│   │   │   │   │   ├── test_message_repair.py
│   │   │   │   │   ├── test_p5_self_diagnosis_and_doctor.py
│   │   │   │   │   ├── test_phase0_security_and_harness_fixes.py
│   │   │   │   │   ├── test_phase4_snapshots_diagnostics_hooks_worktree.py
│   │   │   │   │   ├── test_playwright_aria_and_acp_cancel.py
│   │   │   │   │   ├── test_plugins_acp_telemetry.py
│   │   │   │   │   ├── test_pre_execution_observed_gate.py
│   │   │   │   │   ├── test_prompt_ssot_skills_and_team_compiler.py
│   │   │   │   │   ├── test_prompt_tiers_and_state.py
│   │   │   │   │   ├── test_repetition_and_candidate.py
│   │   │   │   │   ├── test_session_surface_and_cache_invariants.py
│   │   │   │   │   ├── test_shared_task_board_cas.py
│   │   │   │   │   ├── test_spill_and_warm_compaction.py
│   │   │   │   │   ├── test_stage2_react_deadlock_prevention.py
│   │   │   │   │   ├── test_stall_guard.py
│   │   │   │   │   ├── test_stall_guard_and_final_synthesis.py
│   │   │   │   │   ├── test_stall_guard_compactor_and_routing.py
│   │   │   │   │   ├── test_structured_context_engine.py
│   │   │   │   │   ├── test_subagents_taskboard_plan_cron_skills.py
│   │   │   │   │   ├── test_tool_batch_and_repair.py
│   │   │   │   │   ├── test_tool_scheduler_and_guards.py
│   │   │   │   │   ├── test_trade_stop_and_segment_planner.py
│   │   │   │   │   ├── test_turn_deliverables.py
│   │   │   │   │   ├── test_turn_journal_and_crash_recovery.py
│   │   │   │   │   ├── test_turn_liveness_and_recovery.py
│   │   │   │   │   ├── test_unified_agent_loop.py
│   │   │   │   │   ├── test_unified_agent_loop_nextgen.py
│   │   │   │   │   ├── test_user_approval_service.py
│   │   │   │   │   ├── test_wave3c2a_group1_guards_and_policies.py
│   │   │   │   │   ├── test_wave3c2a_group2_state_and_budgets.py
│   │   │   │   │   ├── test_wave3c2a_group3_tools_and_scheduler.py
│   │   │   │   │   ├── test_wave3c2a_group4_context_and_compaction.py
│   │   │   │   │   ├── test_wave3c2a_group5_pipeline_and_loop.py
│   │   │   │   │   └── test_windows_shell_and_multimodal_vision.py
│   │   │   │   ├── missions/
│   │   │   │   │   ├── test_autonomous_mission_engine.py
│   │   │   │   │   ├── test_fase1_mission_engine_v2.py
│   │   │   │   │   ├── test_mission_v2_and_evaluator_phase3.py
│   │   │   │   │   └── test_p4a_llm_executor_and_notifier.py
│   │   │   │   ├── moa_alternation/
│   │   │   │   │   └── test_moa_loop.py
│   │   │   │   ├── monitors/
│   │   │   │   │   ├── test_margin_monitor.py
│   │   │   │   │   ├── test_memory_supervisor.py
│   │   │   │   │   ├── test_memory_supervisor_legacy_root.py
│   │   │   │   │   ├── test_monitors_full_coverage.py
│   │   │   │   │   ├── test_process_guardian.py
│   │   │   │   │   ├── test_reactor_monitors_perf.py
│   │   │   │   │   ├── test_startup_watchdog.py
│   │   │   │   │   ├── test_startup_watchdog_enhancement.py
│   │   │   │   │   └── test_startup_watchdog_rearm.py
│   │   │   │   ├── readonly_replay_cache/
│   │   │   │   │   ├── test_bounded_lru_cache.py
│   │   │   │   │   └── test_cache_reaper_nonblocking.py
│   │   │   │   ├── scratchpad_guard/
│   │   │   │   │   └── test_turn_hardening_and_guards.py
│   │   │   │   ├── startup_checks/
│   │   │   │   │   └── test_pgvector_startup_check.py
│   │   │   │   ├── task_registry/
│   │   │   │   │   └── test_task_registry.py
│   │   │   │   ├── team/
│   │   │   │   │   ├── test_team_messaging.py
│   │   │   │   │   └── test_team_messaging_full.py
│   │   │   │   ├── turn_lease_manager/
│   │   │   │   │   ├── test_news_watcher_turn_lease.py
│   │   │   │   │   └── test_turn_lease_manager.py
│   │   │   │   ├── turn_phase_machine/
│   │   │   │   │   └── test_runtime_lifecycle.py
│   │   │   │   ├── test_ai_model_catalog_tools_and_hitl.py
│   │   │   │   ├── test_chat_audit_500_regressions_part1.py
│   │   │   │   ├── test_chat_audit_500_regressions_part2.py
│   │   │   │   ├── test_chat_routing_11_bugs_and_brief.py
│   │   │   │   ├── test_commit0c_streaming_and_harness_hygiene.py
│   │   │   │   ├── test_p1_decision_router_and_kv_invariance.py
│   │   │   │   ├── test_p3d_omnichannel_parity.py
│   │   │   │   ├── test_paper_trade_monitor_bugfix.py
│   │   │   │   ├── test_phase1_grounding_and_streaming.py
│   │   │   │   ├── test_phase2_prompt_and_self_awareness.py
│   │   │   │   ├── test_phase3_safety_and_routing.py
│   │   │   │   ├── test_phase4_memory_session_and_media.py
│   │   │   │   ├── test_phase5_tier_promotion.py
│   │   │   │   ├── test_pillar2_6_spill_compaction_regressions.py
│   │   │   │   ├── test_pillar3_4_grounding_continuity_regressions.py
│   │   │   │   ├── test_replay_envelope_and_recovery.py
│   │   │   │   ├── test_wave11b_agent_gaps_100.py
│   │   │   │   ├── test_wave12_agent_routing_100.py
│   │   │   │   ├── test_wave13b_chat_ars_cal_100.py
│   │   │   │   ├── test_wave14d_chat_routing_100.py
│   │   │   │   ├── test_wave14d_ptm_and_lifecycle_100.py
│   │   │   │   ├── test_wave14f_prompt_and_verifier_100.py
│   │   │   │   ├── test_wave15a_domain_router_100.py
│   │   │   │   ├── test_wave15e_agent_guards_100.py
│   │   │   │   ├── test_wave16d_agent_analysis_100.py
│   │   │   │   ├── test_wave3c2b_root_orchestration.py
│   │   │   │   ├── test_wave3c2b_root_small_medium.py
│   │   │   │   └── test_wave3c2b_startup_checks.py
│   │   │   ├── analysis/
│   │   │   │   ├── arbitration/
│   │   │   │   │   ├── test_arbitration_full_coverage.py
│   │   │   │   │   ├── test_arbitrator_borderline_guard.py
│   │   │   │   │   ├── test_recency_brier_weighting.py
│   │   │   │   │   ├── test_signal_arbitrator_bayesian_pooling.py
│   │   │   │   │   ├── test_signal_arbitrator_refinement.py
│   │   │   │   │   └── test_signal_arbitrator_volatile_chop.py
│   │   │   │   ├── calculators/
│   │   │   │   │   ├── test_accuracy_and_calibration.py
│   │   │   │   │   ├── test_bracket_adoption_submission.py
│   │   │   │   │   ├── test_calculators_core_full_coverage.py
│   │   │   │   │   ├── test_calculators_macro_regime_full_coverage.py
│   │   │   │   │   ├── test_causal_telemetry.py
│   │   │   │   │   ├── test_confluence_snapshot_fast_path.py
│   │   │   │   │   ├── test_copula_tail_risk.py
│   │   │   │   │   ├── test_daily_range_calculator.py
│   │   │   │   │   ├── test_econometric_models.py
│   │   │   │   │   ├── test_invariant_calculator.py
│   │   │   │   │   ├── test_macro_priced_in_calculator.py
│   │   │   │   │   ├── test_memory_subagent_copula_remediation.py
│   │   │   │   │   ├── test_prefetch_and_anti_fabrication.py
│   │   │   │   │   ├── test_prompt_memory_sql_security.py
│   │   │   │   │   ├── test_quant_plateau_optimizer.py
│   │   │   │   │   ├── test_stage1_priced_in.py
│   │   │   │   │   ├── test_strategies_and_math.py
│   │   │   │   │   ├── test_tri_convergent_alpha_levels.py
│   │   │   │   │   ├── test_unified_threshold_calculator.py
│   │   │   │   │   └── test_universal_macro_and_capability_remediation.py
│   │   │   │   ├── council/
│   │   │   │   │   ├── test_commit6_decision_and_calibrator.py
│   │   │   │   │   └── test_commit7_council_v7_config_and_helium.py
│   │   │   │   ├── debate/
│   │   │   │   │   ├── test_adjustment_validator.py
│   │   │   │   │   ├── test_adversarial_dialectic_debate.py
│   │   │   │   │   ├── test_debate_cache_invariance.py
│   │   │   │   │   ├── test_debate_full_coverage.py
│   │   │   │   │   ├── test_debate_judge_and_timesfm_gate.py
│   │   │   │   │   ├── test_debate_orchestrator_and_transcript_persistence.py
│   │   │   │   │   ├── test_debate_risk_and_pm.py
│   │   │   │   │   ├── test_dialectical_debate.py
│   │   │   │   │   ├── test_exact_decimal_math.py
│   │   │   │   │   ├── test_macro_debate.py
│   │   │   │   │   ├── test_market_aware_judge.py
│   │   │   │   │   ├── test_p5_brier_ledger_and_judge.py
│   │   │   │   │   ├── test_prompts_and_debate.py
│   │   │   │   │   ├── test_risk_cache_invariance.py
│   │   │   │   │   ├── test_schema_threshold_ssot.py
│   │   │   │   │   └── test_stage2_confluence_ssot.py
│   │   │   │   ├── evaluation/
│   │   │   │   │   ├── test_decision_quality.py
│   │   │   │   │   └── test_quant_extractions.py
│   │   │   │   ├── event_broadcaster/
│   │   │   │   │   └── test_event_broadcaster.py
│   │   │   │   ├── grounding/
│   │   │   │   │   ├── test_deliberation_and_redaction.py
│   │   │   │   │   ├── test_extended_grounding.py
│   │   │   │   │   ├── test_grounding_full_coverage.py
│   │   │   │   │   ├── test_market_grounding_live.py
│   │   │   │   │   └── test_provenance_tagger.py
│   │   │   │   ├── memory/
│   │   │   │   │   ├── test_ai_pipeline_hardening.py
│   │   │   │   │   ├── test_alpha_calculator.py
│   │   │   │   │   ├── test_background_review_async.py
│   │   │   │   │   ├── test_chronicle_curator.py
│   │   │   │   │   ├── test_chronicle_writer.py
│   │   │   │   │   ├── test_closed_loop_memory.py
│   │   │   │   │   ├── test_counterfactual_simulator.py
│   │   │   │   │   ├── test_execution_invariants.py
│   │   │   │   │   ├── test_failure_taxonomy.py
│   │   │   │   │   ├── test_frozen_memory_snapshot.py
│   │   │   │   │   ├── test_langgraph_pipeline_remediation.py
│   │   │   │   │   ├── test_learning_loop_and_ledger.py
│   │   │   │   │   ├── test_memory_and_async.py
│   │   │   │   │   ├── test_memory_compressor.py
│   │   │   │   │   ├── test_memory_constructors.py
│   │   │   │   │   ├── test_memory_core_and_playbooks_full_coverage.py
│   │   │   │   │   ├── test_memory_hygiene_hardening.py
│   │   │   │   │   ├── test_memory_lifecycle_search_chronicle_full_coverage.py
│   │   │   │   │   ├── test_memory_outcome_reflector_skills_full_coverage.py
│   │   │   │   │   ├── test_negative_constraint_generator.py
│   │   │   │   │   ├── test_performance_metrics.py
│   │   │   │   │   ├── test_playbook_ledger.py
│   │   │   │   │   ├── test_playbook_lifecycle.py
│   │   │   │   │   ├── test_playbook_rule_attribution.py
│   │   │   │   │   ├── test_skill_crystallizer.py
│   │   │   │   │   ├── test_skill_crystallizer_curation.py
│   │   │   │   │   ├── test_skill_curator.py
│   │   │   │   │   ├── test_skill_evolution.py
│   │   │   │   │   ├── test_sota_harness_beta.py
│   │   │   │   │   ├── test_sota_harness_gamma.py
│   │   │   │   │   ├── test_specialist_and_playbook.py
│   │   │   │   │   ├── test_trajectory_exporter.py
│   │   │   │   │   └── test_working_scratchpad.py
│   │   │   │   ├── prefetch/
│   │   │   │   │   ├── test_digest_slice_generator.py
│   │   │   │   │   ├── test_news_cache_invariance.py
│   │   │   │   │   ├── test_news_digest.py
│   │   │   │   │   ├── test_news_digest_boundary_negation.py
│   │   │   │   │   ├── test_news_digest_cot_and_grounding_hardening.py
│   │   │   │   │   ├── test_news_digest_full_coverage.py
│   │   │   │   │   ├── test_news_digest_reconciliation.py
│   │   │   │   │   ├── test_news_digest_wave3.py
│   │   │   │   │   ├── test_prefetch_core_full_coverage.py
│   │   │   │   │   ├── test_sentiment_aggregator.py
│   │   │   │   │   ├── test_stage1_prefetcher.py
│   │   │   │   │   ├── test_stage2_bundle_truncation.py
│   │   │   │   │   ├── test_stage2_prefetcher.py
│   │   │   │   │   ├── test_summary_fallback.py
│   │   │   │   │   └── test_tool_deadlock_prevention.py
│   │   │   │   ├── prompt/
│   │   │   │   │   ├── test_phase2_prompt_and_tools_contract.py
│   │   │   │   │   ├── test_prompt_assembler.py
│   │   │   │   │   └── test_prompt_full_coverage.py
│   │   │   │   ├── recursive_harness/
│   │   │   │   │   ├── test_library.py
│   │   │   │   │   ├── test_propose_probe_compose.py
│   │   │   │   │   ├── test_recursive_harness_full_coverage.py
│   │   │   │   │   └── test_runtime_wiring.py
│   │   │   │   ├── scanner/
│   │   │   │   │   └── test_universe_scanner_and_triage.py
│   │   │   │   ├── scenario_tree/
│   │   │   │   │   └── test_scenario_tree.py
│   │   │   │   ├── schemas/
│   │   │   │   │   ├── test_epistemic_cognitive_overhaul.py
│   │   │   │   │   ├── test_float_coercion.py
│   │   │   │   │   ├── test_priced_in_normalization.py
│   │   │   │   │   ├── test_prompt_eval.py
│   │   │   │   │   ├── test_pydantic_schemas.py
│   │   │   │   │   └── test_schemas_full_coverage.py
│   │   │   │   ├── stages/
│   │   │   │   │   ├── test_concurrent_macro_analysts.py
│   │   │   │   │   ├── test_fundamental_stage.py
│   │   │   │   │   ├── test_per_asset_stage_recovery.py
│   │   │   │   │   ├── test_preflight_gate.py
│   │   │   │   │   ├── test_prescreen_flat_market.py
│   │   │   │   │   ├── test_prompt_cache_stability.py
│   │   │   │   │   ├── test_prompt_layout_discipline.py
│   │   │   │   │   ├── test_stages_per_asset_context_specialists_full_coverage.py
│   │   │   │   │   ├── test_stages_root_and_fundamental_full_coverage.py
│   │   │   │   │   ├── test_stages_runner_mixins_full_coverage.py
│   │   │   │   │   ├── test_trading_pipeline_consistency.py
│   │   │   │   │   └── test_user_intel_cycle_injection.py
│   │   │   │   ├── strategies/
│   │   │   │   │   ├── test_alpha_discovery_overhaul.py
│   │   │   │   │   ├── test_analysis_strategies_gap_closure_100.py
│   │   │   │   │   ├── test_analysis_strategies_remediation.py
│   │   │   │   │   ├── test_arbitrator_regime_hardening.py
│   │   │   │   │   ├── test_causality_integrity.py
│   │   │   │   │   ├── test_commit4_london_gold_activation.py
│   │   │   │   │   ├── test_decay_monitor.py
│   │   │   │   │   ├── test_decay_monitor_incubation.py
│   │   │   │   │   ├── test_degridlock_and_portfolio_invariants.py
│   │   │   │   │   ├── test_domain_safety_remediation.py
│   │   │   │   │   ├── test_edge_strategy_runner.py
│   │   │   │   │   ├── test_edge_strategy_runner_admission.py
│   │   │   │   │   ├── test_empirical_portfolio_monte_carlo.py
│   │   │   │   │   ├── test_empirical_promoted_strategies.py
│   │   │   │   │   ├── test_evidence_significance.py
│   │   │   │   │   ├── test_evidence_store_aging.py
│   │   │   │   │   ├── test_fortress_orthogonal_strategies.py
│   │   │   │   │   ├── test_gap_fade.py
│   │   │   │   │   ├── test_gbpusd_trend_breakout.py
│   │   │   │   │   ├── test_hypothesis_and_evidence.py
│   │   │   │   │   ├── test_isolated_harness_fidelity.py
│   │   │   │   │   ├── test_liquidity_sweep_edge.py
│   │   │   │   │   ├── test_monika_capability_expansion.py
│   │   │   │   │   ├── test_new_empirical_strategies.py
│   │   │   │   │   ├── test_phase4_penta_suite_and_exits.py
│   │   │   │   │   ├── test_pipeline_defensive_bias_fixes.py
│   │   │   │   │   ├── test_profitability_structural_fixes.py
│   │   │   │   │   ├── test_promoted_empirical_strategies.py
│   │   │   │   │   ├── test_promotion_evidence_source.py
│   │   │   │   │   ├── test_quant_discovery_pipeline.py
│   │   │   │   │   ├── test_quant_edge_upgrades.py
│   │   │   │   │   ├── test_strategies_classic_part1_full_coverage.py
│   │   │   │   │   ├── test_strategies_classic_part2_full_coverage.py
│   │   │   │   │   ├── test_strategies_infra_and_core_full_coverage.py
│   │   │   │   │   ├── test_strategies_registry_full_coverage.py
│   │   │   │   │   ├── test_strategies_smc_bb.py
│   │   │   │   │   ├── test_strategies_synthesized_part1_full_coverage.py
│   │   │   │   │   ├── test_strategies_synthesized_part2_full_coverage.py
│   │   │   │   │   ├── test_strategy_admission_and_fail_closed.py
│   │   │   │   │   ├── test_strategy_governance_and_brackets.py
│   │   │   │   │   ├── test_strategy_registry_settings_passthrough.py
│   │   │   │   │   ├── test_strategy_registry_summary.py
│   │   │   │   │   ├── test_strategy_synthesis_historical_sandbox.py
│   │   │   │   │   ├── test_strategy_synthesis_scheduler.py
│   │   │   │   │   ├── test_synthesized_strategy_resilience.py
│   │   │   │   │   ├── test_tsm_momentum.py
│   │   │   │   │   ├── test_wave11b_crypto_carry_100.py
│   │   │   │   │   └── test_xti_pairs_readiness.py
│   │   │   │   ├── subagent/
│   │   │   │   │   ├── test_adhoc_and_quant_sandbox.py
│   │   │   │   │   ├── test_isolated_harness.py
│   │   │   │   │   └── test_subagent_full_coverage.py
│   │   │   │   ├── subagent_blackboard/
│   │   │   │   │   └── test_subagent_blackboard.py
│   │   │   │   ├── subagent_spawner/
│   │   │   │   │   ├── test_safety_delegation_and_omnichannel.py
│   │   │   │   │   └── test_subagent_spawner.py
│   │   │   │   ├── tools/
│   │   │   │   │   ├── test_advanced_quant_tools.py
│   │   │   │   │   ├── test_analytical_query.py
│   │   │   │   │   ├── test_bootstrap_composition_root.py
│   │   │   │   │   ├── test_brief_submission_semantic_guard.py
│   │   │   │   │   ├── test_browser_cua_multimodal_voice.py
│   │   │   │   │   ├── test_bulletproof_harness.py
│   │   │   │   │   ├── test_capability_gaps.py
│   │   │   │   │   ├── test_chat_database_access.py
│   │   │   │   │   ├── test_composite_tools.py
│   │   │   │   │   ├── test_denial_breaker_guard.py
│   │   │   │   │   ├── test_domain_handlers.py
│   │   │   │   │   ├── test_domain_handlers_analysis.py
│   │   │   │   │   ├── test_domain_universal_tools.py
│   │   │   │   │   ├── test_enhancements_verification.py
│   │   │   │   │   ├── test_execution_invariants.py
│   │   │   │   │   ├── test_fase3_registry_precision_ssot.py
│   │   │   │   │   ├── test_fedwatch_chronological_and_sticky_sync.py
│   │   │   │   │   ├── test_fedwatch_comparison.py
│   │   │   │   │   ├── test_handlers_regression.py
│   │   │   │   │   ├── test_interactive_question_and_goal.py
│   │   │   │   │   ├── test_invariants.py
│   │   │   │   │   ├── test_lsp_pty_ptc.py
│   │   │   │   │   ├── test_m2_empirical_stress.py
│   │   │   │   │   ├── test_market_intelligence_tools.py
│   │   │   │   │   ├── test_market_quote_tool.py
│   │   │   │   │   ├── test_mcp_client_manager.py
│   │   │   │   │   ├── test_mechanical_risk_gate.py
│   │   │   │   │   ├── test_mission_lab_and_mt5_toolkit.py
│   │   │   │   │   ├── test_news_tools.py
│   │   │   │   │   ├── test_p2b_runtime_introspection_and_docs.py
│   │   │   │   │   ├── test_p2c_monika_api_and_ptc.py
│   │   │   │   │   ├── test_progressive_tools.py
│   │   │   │   │   ├── test_provider_and_tools_verification.py
│   │   │   │   │   ├── test_ptc_and_sandboxes.py
│   │   │   │   │   ├── test_ptc_execution.py
│   │   │   │   │   ├── test_ptc_sandbox_escape.py
│   │   │   │   │   ├── test_registry.py
│   │   │   │   │   ├── test_registry_and_handlers.py
│   │   │   │   │   ├── test_sandbox_and_delegation.py
│   │   │   │   │   ├── test_sandbox_ptc_cua_web.py
│   │   │   │   │   ├── test_sandbox_runner.py
│   │   │   │   │   ├── test_security_ingress.py
│   │   │   │   │   ├── test_security_remediation_phase7.py
│   │   │   │   │   ├── test_skills_tools.py
│   │   │   │   │   ├── test_spill_reader_tool.py
│   │   │   │   │   ├── test_stage2_structural_fixes.py
│   │   │   │   │   ├── test_stage2_submission_and_verifiers_fixes.py
│   │   │   │   │   ├── test_submission_structural_limit.py
│   │   │   │   │   ├── test_system_hotfixes_verification.py
│   │   │   │   │   ├── test_tool_catalog_and_spill.py
│   │   │   │   │   ├── test_tool_category_and_loop_enforcement.py
│   │   │   │   │   ├── test_tool_contracts_and_patching.py
│   │   │   │   │   ├── test_tool_deadlines_and_availability.py
│   │   │   │   │   ├── test_tool_engine_and_patching.py
│   │   │   │   │   ├── test_tool_executor_timesfm.py
│   │   │   │   │   ├── test_tool_guardrails.py
│   │   │   │   │   ├── test_tool_registry.py
│   │   │   │   │   ├── test_tool_registry_and_mcp_e2e.py
│   │   │   │   │   ├── test_tooling_and_sandbox.py
│   │   │   │   │   ├── test_tools_compression_and_subagents.py
│   │   │   │   │   ├── test_tools_definitions.py
│   │   │   │   │   ├── test_tools_roles_and_skills_convergence.py
│   │   │   │   │   ├── test_toolsets_and_terminal_guard.py
│   │   │   │   │   ├── test_trading_safety_and_estop_invariants.py
│   │   │   │   │   ├── test_unified_registry.py
│   │   │   │   │   ├── test_unified_tool_registry_and_search.py
│   │   │   │   │   ├── test_unified_tooling.py
│   │   │   │   │   ├── test_universal_tools.py
│   │   │   │   │   ├── test_wave3b2a_chunk1_handlers.py
│   │   │   │   │   ├── test_wave3b2a_chunk2_handlers.py
│   │   │   │   │   ├── test_wave3b2a_chunk3_handlers.py
│   │   │   │   │   ├── test_wave3b2a_chunk4_macro.py
│   │   │   │   │   ├── test_wave3b2a_chunk5_market_data.py
│   │   │   │   │   ├── test_wave3b2a_chunk6_trade_intel.py
│   │   │   │   │   ├── test_wave3b2a_chunk7_mixins_core.py
│   │   │   │   │   ├── test_wave3b2a_chunk8_mixins_validators.py
│   │   │   │   │   ├── test_wave3b2b_batch1_defs_envs_small.py
│   │   │   │   │   ├── test_wave3b2b_batch2_kernel.py
│   │   │   │   │   ├── test_wave3b2b_batch3_root_core_a.py
│   │   │   │   │   ├── test_wave3b2b_batch3_root_core_b.py
│   │   │   │   │   ├── test_wave3b2b_batch4_domain_a.py
│   │   │   │   │   ├── test_wave3b2b_batch4_domain_b.py
│   │   │   │   │   ├── test_wave3b2b_batch4_domain_c.py
│   │   │   │   │   ├── test_web_and_search.py
│   │   │   │   │   └── test_wiring_and_safety_fixes.py
│   │   │   │   ├── validators/
│   │   │   │   │   ├── test_adjudication_framework.py
│   │   │   │   │   ├── test_core_data_validator.py
│   │   │   │   │   ├── test_cross_timeframe_gate.py
│   │   │   │   │   ├── test_in_harness_grounding.py
│   │   │   │   │   ├── test_market_snapshot.py
│   │   │   │   │   ├── test_market_snapshot_and_telemetry.py
│   │   │   │   │   ├── test_output_verifier.py
│   │   │   │   │   ├── test_phase1_bugfixes_and_routing.py
│   │   │   │   │   ├── test_phase2_debate_and_zoma_auditor.py
│   │   │   │   │   ├── test_phase3_multi_tf_and_cognitive_auditor.py
│   │   │   │   │   ├── test_precommit_gate.py
│   │   │   │   │   ├── test_prompt_cache_invariance_all_roles.py
│   │   │   │   │   └── test_validators_full_coverage.py
│   │   │   │   ├── test_agentic_architecture.py
│   │   │   │   ├── test_ai_llm_edge_upgrades.py
│   │   │   │   ├── test_analysis_root_eval_journal_full_coverage.py
│   │   │   │   ├── test_analysis_tools_gap_closure_100.py
│   │   │   │   ├── test_browser_session_tools.py
│   │   │   │   ├── test_commit3_prompt_ssot_invariants.py
│   │   │   │   ├── test_computer_use_normalized.py
│   │   │   │   ├── test_debate_prefix_cache_sharing.py
│   │   │   │   ├── test_forked_subagent_cache.py
│   │   │   │   ├── test_lsp_tool.py
│   │   │   │   ├── test_macro_council_application.py
│   │   │   │   ├── test_phase3_macro_news_memory_portfolio.py
│   │   │   │   ├── test_pipeline_audit_commit2_fixes.py
│   │   │   │   ├── test_plan_mode_guard.py
│   │   │   │   ├── test_preflight_gate_bugfix.py
│   │   │   │   ├── test_prompt_section_registry.py
│   │   │   │   ├── test_ptc_dynamic_sdk_and_inspect.py
│   │   │   │   ├── test_spill_and_ptc_parallel.py
│   │   │   │   ├── test_stage1_stage2_debate_v7_upgrades.py
│   │   │   │   ├── test_stage2_session_concurrency.py
│   │   │   │   ├── test_team_messaging_tools.py
│   │   │   │   ├── test_terminal_interactive_tool.py
│   │   │   │   ├── test_tool_presentation.py
│   │   │   │   ├── test_wave11b_analysis_top_gaps_100.py
│   │   │   │   ├── test_wave12_strats_and_council_100.py
│   │   │   │   ├── test_wave12_tool_handlers_100.py
│   │   │   │   ├── test_wave13a_connors_sota_perf_100.py
│   │   │   │   ├── test_wave14a_auditor_and_ibs_100.py
│   │   │   │   ├── test_wave14c_preflight_mdt_oe_100.py
│   │   │   │   ├── test_wave15f_analysis_tools_100.py
│   │   │   │   ├── test_wave15f_verification_connors_100.py
│   │   │   │   ├── test_wave16a_stage2_100.py
│   │   │   │   ├── test_wave16a_toolkit_100.py
│   │   │   │   └── test_wave9_analysis_micro_gaps_100.py
│   │   │   ├── analytics/
│   │   │   │   ├── test_analysis_tracker.py
│   │   │   │   ├── test_analytics_paper_and_charts_full_coverage.py
│   │   │   │   ├── test_analytics_trackers.py
│   │   │   │   ├── test_analytics_trackers_full_coverage.py
│   │   │   │   ├── test_cds_outcome_tracker.py
│   │   │   │   ├── test_chart_generator.py
│   │   │   │   ├── test_edge_tracker.py
│   │   │   │   ├── test_institutional_chart_and_smc_coherence.py
│   │   │   │   ├── test_p3c_chart_review_and_vision.py
│   │   │   │   ├── test_paper_d1_atr_and_fill_100.py
│   │   │   │   ├── test_paper_exit_and_ibs_bugfixes.py
│   │   │   │   ├── test_rust_chart_renderer.py
│   │   │   │   ├── test_strategy_edge_tracker.py
│   │   │   │   └── test_wave13a_paper_fill_and_tracker_100.py
│   │   │   ├── backtest/
│   │   │   │   ├── test_alpha_validation.py
│   │   │   │   ├── test_backtest_isolated_harness_full_coverage.py
│   │   │   │   ├── test_backtest_metrics_stats_eval_full_coverage.py
│   │   │   │   ├── test_backtest_pit_and_reports_full_coverage.py
│   │   │   │   ├── test_benchmark_tracker.py
│   │   │   │   ├── test_canonical_price_loader.py
│   │   │   │   ├── test_causal_sandbox_htf_and_weekly.py
│   │   │   │   ├── test_core_remediation_invariants.py
│   │   │   │   ├── test_execution_invariants.py
│   │   │   │   ├── test_indicators_and_session_remediation.py
│   │   │   │   ├── test_london_gold_outcome_wave11b_100.py
│   │   │   │   ├── test_matrix_alignment_polars.py
│   │   │   │   ├── test_monte_carlo_block_bootstrap.py
│   │   │   │   ├── test_outcome_evaluator.py
│   │   │   │   ├── test_outcome_evaluator_dynamic_friction.py
│   │   │   │   ├── test_point_in_time_engine.py
│   │   │   │   ├── test_portfolio_and_sealed_holdout.py
│   │   │   │   ├── test_purged_wfe_and_pbo.py
│   │   │   │   ├── test_statistical_tests.py
│   │   │   │   ├── test_visual_strategy_and_backtester.py
│   │   │   │   └── test_walk_forward_purged.py
│   │   │   ├── benchmark/
│   │   │   │   ├── test_alpha_arena.py
│   │   │   │   ├── test_benchmark_and_fail_closed_swarm.py
│   │   │   │   ├── test_benchmark_full_coverage.py
│   │   │   │   ├── test_eval_harness_and_gepa_ssot.py
│   │   │   │   ├── test_gepa_full.py
│   │   │   │   ├── test_paired_evaluator.py
│   │   │   │   ├── test_prompt_evolution.py
│   │   │   │   ├── test_task_specs_full_coverage.py
│   │   │   │   ├── test_trade_trajectory.py
│   │   │   │   └── test_wave16a_scorer_gold_100.py
│   │   │   ├── calibration/
│   │   │   │   ├── test_calibration_full_coverage.py
│   │   │   │   ├── test_cds_threshold_calibrator.py
│   │   │   │   ├── test_commit2_raw_prob_calibration.py
│   │   │   │   ├── test_confidence_calibrator.py
│   │   │   │   ├── test_p5_calibration_and_ev_decay.py
│   │   │   │   └── test_platt_isotonic_calibration.py
│   │   │   ├── diagnostics/
│   │   │   │   └── test_diagnostics_full_coverage.py
│   │   │   ├── evals/
│   │   │   │   ├── test_eval_metrics_and_ab_runner.py
│   │   │   │   ├── test_eval_reliability.py
│   │   │   │   ├── test_evals_and_observability.py
│   │   │   │   ├── test_evals_full_coverage.py
│   │   │   │   ├── test_fase5_crystallizer_sandbox_evals.py
│   │   │   │   ├── test_harness_audit.py
│   │   │   │   ├── test_llm_replay.py
│   │   │   │   ├── test_offline_evals.py
│   │   │   │   ├── test_offline_oracles.py
│   │   │   │   ├── test_phase5_audit_mast_and_benchmarks.py
│   │   │   │   └── test_simulation_and_oracles.py
│   │   │   ├── execution/
│   │   │   │   ├── effect_gate/
│   │   │   │   │   └── test_effect_gate.py
│   │   │   │   ├── execution_service/
│   │   │   │   │   ├── test_execution_concurrency.py
│   │   │   │   │   └── test_staged_order_execution.py
│   │   │   │   ├── health_check/
│   │   │   │   │   └── test_flake_tolerant_health.py
│   │   │   │   ├── service/
│   │   │   │   │   ├── test_application_execution_full_coverage.py
│   │   │   │   │   ├── test_exit_modify_concurrency.py
│   │   │   │   │   ├── test_idempotency_guard.py
│   │   │   │   │   ├── test_lookahead_and_kelly.py
│   │   │   │   │   ├── test_paired_execution.py
│   │   │   │   │   ├── test_position_synchronizer_edges_100.py
│   │   │   │   │   ├── test_self_healing_executor.py
│   │   │   │   │   ├── test_service_base.py
│   │   │   │   │   ├── test_submission_gateway_edge_100.py
│   │   │   │   │   ├── test_tranche_execution.py
│   │   │   │   │   ├── test_wave13a_exec_workflow_100.py
│   │   │   │   │   └── test_wave13c_emg_and_reconciler_100.py
│   │   │   │   ├── test_commit1_execution_hardening.py
│   │   │   │   ├── test_execution_100pct_coverage.py
│   │   │   │   ├── test_execution_service_adapter_wiring.py
│   │   │   │   ├── test_execution_service_mutation_hardening.py
│   │   │   │   ├── test_wave14d_exec_managers_100.py
│   │   │   │   ├── test_wave15b_be_and_exec_100.py
│   │   │   │   ├── test_wave15d_exec_100.py
│   │   │   │   ├── test_wave15g_preflight_sizing_100.py
│   │   │   │   └── test_wave16a_preplanned_multi_100.py
│   │   │   ├── governance/
│   │   │   │   └── test_run_manifest_full_coverage.py
│   │   │   ├── graph/
│   │   │   │   ├── test_context_hygiene.py
│   │   │   │   ├── test_data_node_recovery.py
│   │   │   │   ├── test_debate_concurrency.py
│   │   │   │   ├── test_debate_convergence.py
│   │   │   │   ├── test_debate_node.py
│   │   │   │   ├── test_debate_node_smoke.py
│   │   │   │   ├── test_debate_subgraph.py
│   │   │   │   ├── test_debate_timeout_repro.py
│   │   │   │   ├── test_execution_node_fail_closed.py
│   │   │   │   ├── test_graph_core_and_team_full_coverage.py
│   │   │   │   ├── test_graph_debate_nodes_full_coverage.py
│   │   │   │   ├── test_graph_pipeline_nodes_full_coverage.py
│   │   │   │   ├── test_graph_risk_nodes_full_coverage.py
│   │   │   │   ├── test_proposal_notifier.py
│   │   │   │   ├── test_reactive_graph.py
│   │   │   │   ├── test_remediation_fixes.py
│   │   │   │   ├── test_stage1_and_debate_pipeline_fixes.py
│   │   │   │   ├── test_state_pruner_and_checkpointer.py
│   │   │   │   ├── test_stategraph_and_safety_verification.py
│   │   │   │   ├── test_team_compiler_live.py
│   │   │   │   └── test_workflow_authoritative_checkpointer.py
│   │   │   ├── orchestrator/
│   │   │   │   ├── test_autonomous_executive_daemon_and_self_healing.py
│   │   │   │   ├── test_monitors_wave11b_100.py
│   │   │   │   ├── test_onboarding_standby_and_pid_guard.py
│   │   │   │   ├── test_orchestrator_entrypoints_and_builder.py
│   │   │   │   ├── test_orchestrator_monitors_and_recovery.py
│   │   │   │   ├── test_startup_choreography.py
│   │   │   │   ├── test_wave14e_dtl_cal_and_rec_100.py
│   │   │   │   ├── test_wave14e_monitors_100.py
│   │   │   │   ├── test_wave14e_rec_and_monitors_100.py
│   │   │   │   ├── test_wave1_cold_start_safety.py
│   │   │   │   ├── test_wave2_broker_and_cb_resilience.py
│   │   │   │   └── test_wave4_telegram_db_perf_storage.py
│   │   │   ├── planning/
│   │   │   │   ├── test_session_plan.py
│   │   │   │   └── test_session_plan_full_coverage.py
│   │   │   ├── plugins/
│   │   │   │   ├── test_broker_plugins.py
│   │   │   │   ├── test_functional_compatibility.py
│   │   │   │   ├── test_installer_service.py
│   │   │   │   ├── test_pipeline_plugins.py
│   │   │   │   ├── test_plugin_engine.py
│   │   │   │   ├── test_plugin_kernel_namespace.py
│   │   │   │   ├── test_plugin_lifecycle.py
│   │   │   │   ├── test_plugin_manifest_and_loader.py
│   │   │   │   ├── test_plugins.py
│   │   │   │   ├── test_plugins_engine_full_coverage.py
│   │   │   │   ├── test_plugins_extended.py
│   │   │   │   ├── test_plugins_pipelines_mt5_manifest_full_coverage.py
│   │   │   │   └── test_unified_plugin_engine.py
│   │   │   ├── protocol/
│   │   │   │   ├── test_brief_contamination_guard.py
│   │   │   │   ├── test_context_coherence.py
│   │   │   │   ├── test_cross_agent_sync.py
│   │   │   │   ├── test_enhanced_cds.py
│   │   │   │   ├── test_protocol_full_coverage.py
│   │   │   │   ├── test_ssvp.py
│   │   │   │   └── test_ssvp_coordinator.py
│   │   │   ├── scheduler/
│   │   │   │   ├── test_active_calendar_poller.py
│   │   │   │   ├── test_alpha_discovery_scheduler.py
│   │   │   │   ├── test_backtest_ground_truth_and_synthesis.py
│   │   │   │   ├── test_cron_nlp_and_worker.py
│   │   │   │   ├── test_custom_strategy_sandbox_security.py
│   │   │   │   ├── test_decision_news_classifier.py
│   │   │   │   ├── test_digest_slice_scheduler.py
│   │   │   │   ├── test_emergency_kill_switch_remediation.py
│   │   │   │   ├── test_event_driven_harness.py
│   │   │   │   ├── test_execution_broker_routing.py
│   │   │   │   ├── test_execution_orchestration.py
│   │   │   │   ├── test_foreign_node_reconciler_guard.py
│   │   │   │   ├── test_friday_gap_protection.py
│   │   │   │   ├── test_macro_data_scheduler.py
│   │   │   │   ├── test_market_data_scheduler.py
│   │   │   │   ├── test_market_data_scheduler_incremental.py
│   │   │   │   ├── test_mt5_quarantine_triggers_and_cron.py
│   │   │   │   ├── test_news_watcher.py
│   │   │   │   ├── test_p6_condition_event_rules_and_surfaces.py
│   │   │   │   ├── test_phase2_position_and_trigger_guards.py
│   │   │   │   ├── test_playbook_curator.py
│   │   │   │   ├── test_position_exit_reviewer.py
│   │   │   │   ├── test_post_release_analyzer.py
│   │   │   │   ├── test_report_and_safehaven.py
│   │   │   │   ├── test_risk_gate_live_equity.py
│   │   │   │   ├── test_scheduler_core_full_coverage.py
│   │   │   │   ├── test_scheduler_demo_gate.py
│   │   │   │   ├── test_scheduler_ops_and_cron_full_coverage.py
│   │   │   │   ├── test_scheduler_risk_position_full_coverage.py
│   │   │   │   ├── test_scraper_runner.py
│   │   │   │   ├── test_synthesis_hypothesis_lineage.py
│   │   │   │   ├── test_timesfm_v3_wiring.py
│   │   │   │   ├── test_trailing_london_gold_bugfix.py
│   │   │   │   ├── test_trailing_stop_exit_helpers_100.py
│   │   │   │   ├── test_trailing_stop_manager.py
│   │   │   │   ├── test_trigger_approval_concurrency.py
│   │   │   │   ├── test_trigger_checker.py
│   │   │   │   ├── test_unified_cron_outbox.py
│   │   │   │   ├── test_wall_clock.py
│   │   │   │   ├── test_wave11b_schedulers_100.py
│   │   │   │   ├── test_wave13b_mds_reconciler_100.py
│   │   │   │   ├── test_wave14c_gch_and_mds_100.py
│   │   │   │   ├── test_wave14d_tsm_100.py
│   │   │   │   ├── test_wave14f_macro_sched_100.py
│   │   │   │   ├── test_wave15c_order_rec_100.py
│   │   │   │   ├── test_wave15g_playbook_100.py
│   │   │   │   ├── test_wave16b_cycle_post_skill_100.py
│   │   │   │   ├── test_wave16b_edge_trailing_100.py
│   │   │   │   ├── test_wave16e_sched_core_100.py
│   │   │   │   └── test_wave3_warmup_and_storm_guards.py
│   │   │   ├── services/
│   │   │   │   ├── test_dashboard_risk_approvals_wave11b_100.py
│   │   │   │   ├── test_f6_crit23_composition_and_savepoint_isolation.py
│   │   │   │   ├── test_fase2b_agents_memories_skills.py
│   │   │   │   ├── test_fase3_brief_data_hub.py
│   │   │   │   ├── test_interrupt_registry_refcount.py
│   │   │   │   ├── test_living_rooms_and_feedback_loop.py
│   │   │   │   ├── test_model_catalog_service_and_scheduler.py
│   │   │   │   ├── test_onboarding_remote_and_sync_services.py
│   │   │   │   ├── test_order_flow_engine.py
│   │   │   │   ├── test_p4b_custom_indicator_service_and_api.py
│   │   │   │   ├── test_performance_and_vectorization.py
│   │   │   │   ├── test_portfolio_service.py
│   │   │   │   ├── test_services_dashboard_and_queries_full_coverage.py
│   │   │   │   ├── test_services_market_and_indicators_full_coverage.py
│   │   │   │   ├── test_services_operator_and_runtime_full_coverage.py
│   │   │   │   ├── test_services_trading_and_pattern_full_coverage.py
│   │   │   │   ├── test_system_status_service.py
│   │   │   │   ├── test_technical.py
│   │   │   │   ├── test_terminal_workspace_and_pending_orders.py
│   │   │   │   ├── test_trading_service.py
│   │   │   │   ├── test_unified_cron_and_security.py
│   │   │   │   ├── test_wave14d_agent_runtime_100.py
│   │   │   │   └── test_workspace_chart_service.py
│   │   │   ├── skills/
│   │   │   │   ├── test_central_banks_framework.py
│   │   │   │   ├── test_event_probability_playbook.py
│   │   │   │   ├── test_event_probability_stress.py
│   │   │   │   ├── test_loader.py
│   │   │   │   ├── test_monika_standalone_skills.py
│   │   │   │   ├── test_p3b_skill_binding_and_profiles.py
│   │   │   │   ├── test_playbook_stress_challenge.py
│   │   │   │   ├── test_progressive_playbook_disclosure.py
│   │   │   │   ├── test_runtime_storage_separation.py
│   │   │   │   ├── test_safety_audit.py
│   │   │   │   ├── test_skill_curator.py
│   │   │   │   ├── test_skill_engine.py
│   │   │   │   ├── test_skills_and_continuous_learning.py
│   │   │   │   ├── test_skills_core_full_coverage.py
│   │   │   │   ├── test_skills_hub_loader_runtime_full_coverage.py
│   │   │   │   ├── test_skills_lock_integrity_contract.py
│   │   │   │   ├── test_trading_skill_linter.py
│   │   │   │   ├── test_trading_skills_format.py
│   │   │   │   ├── test_unified_skills.py
│   │   │   │   └── test_wave13c_skills_and_orch_100.py
│   │   │   ├── validation/
│   │   │   │   ├── test_data_freshness_macro_expansion.py
│   │   │   │   ├── test_data_validator.py
│   │   │   │   └── test_validation_full_coverage.py
│   │   │   ├── test_app_core_interfaces_wave7_100.py
│   │   │   ├── test_app_wave5_gap_closure_100.py
│   │   │   ├── test_bulkhead_isolation.py
│   │   │   ├── test_commit1_calib_lanes.py
│   │   │   ├── test_commit1_quant_sleeves.py
│   │   │   ├── test_commit1_safety_locks.py
│   │   │   ├── test_commit2_ai_debate_tracka.py
│   │   │   ├── test_commit2_percep_timesfm.py
│   │   │   ├── test_commit2_quant_wiring_t3.py
│   │   │   ├── test_commit3_decay_memory.py
│   │   │   ├── test_commit3_outbox_7paths.py
│   │   │   ├── test_commit4_pit_bug13.py
│   │   │   ├── test_data_integrity_app_remediation.py
│   │   │   ├── test_gap_closure_end_to_end_wiring.py
│   │   │   ├── test_hitl_mt5_pnl_integrity_regressions.py
│   │   │   ├── test_incident_2026_12_09_regressions.py
│   │   │   ├── test_key_mismatch_regressions.py
│   │   │   ├── test_log_warning_remediations_2026_12_18.py
│   │   │   ├── test_macro_brief_incident_regressions.py
│   │   │   ├── test_macro_council_brief_hardening.py
│   │   │   ├── test_phase0_hardening_invariants.py
│   │   │   ├── test_phase3_dsl_prompts_catalog_selector.py
│   │   │   ├── test_phase4_macro_council_and_lie_detector.py
│   │   │   ├── test_phase4_security_turnstop_compaction_missions_scorer.py
│   │   │   ├── test_phase5_sprt_forensic_remediation.py
│   │   │   ├── test_root_wiring_full_coverage.py
│   │   │   ├── test_wave0_cold_start_and_caching.py
│   │   │   ├── test_wave17b_tot4_100.py
│   │   │   ├── test_wave17c_tot3_100.py
│   │   │   ├── test_wave17d_tot3_app_100.py
│   │   │   ├── test_wave17f_tot2_app_100.py
│   │   │   ├── test_wave17g_tot2_ops_100.py
│   │   │   ├── test_wave18a_tot1_core_100.py
│   │   │   ├── test_wave18b_tot1_app_100.py
│   │   │   ├── test_wave18c_tot1_misc_100.py
│   │   │   ├── test_wave19a_tot1_services_100.py
│   │   │   ├── test_wave19c_top_gaps_100.py
│   │   │   ├── test_wave19d_remaining_tot3_100.py
│   │   │   ├── test_wave19e_tot2_batch_100.py
│   │   │   ├── test_wave19f_tot2_sweep_100.py
│   │   │   ├── test_wave19g_tot3_100.py
│   │   │   ├── test_wave19h_tot2_100.py
│   │   │   ├── test_wave19i_tot2_rest_100.py
│   │   │   ├── test_wave1_optimizations.py
│   │   │   ├── test_wave20a_tot2_100.py
│   │   │   ├── test_wave20b_tot2_100.py
│   │   │   ├── test_wave20c_tot1_batch1_100.py
│   │   │   ├── test_wave20d_tot1_batch2_100.py
│   │   │   ├── test_wave20e_tot1_batch3_100.py
│   │   │   ├── test_wave20f_tot1_final_100.py
│   │   │   ├── test_wave20g_last_tot1_100.py
│   │   │   ├── test_wave20h_last_gaps_100.py
│   │   │   ├── test_wave21_final_zero_100.py
│   │   │   ├── test_wave2_async_db_and_ws.py
│   │   │   ├── test_wave3_copula_and_ffi.py
│   │   │   ├── test_wave5c_ssot_and_hooks.py
│   │   │   └── test_wave8_medium_gap_closure_100.py
│   │   ├── core/
│   │   │   ├── analytics/
│   │   │   │   ├── test_analytics_full_coverage.py
│   │   │   │   ├── test_pricing_audit.py
│   │   │   │   └── test_pricing_tier.py
│   │   │   ├── calibration/
│   │   │   │   ├── test_cot_thresholds.py
│   │   │   │   └── test_cot_thresholds_full_coverage.py
│   │   │   ├── config/
│   │   │   │   ├── test_antigravity_spec.py
│   │   │   │   ├── test_atomic_writer.py
│   │   │   │   ├── test_catalog_materializer.py
│   │   │   │   ├── test_config_full_coverage.py
│   │   │   │   ├── test_config_hardening.py
│   │   │   │   ├── test_config_manager.py
│   │   │   │   ├── test_config_migrations.py
│   │   │   │   ├── test_config_runtime_wiring.py
│   │   │   │   ├── test_config_schemas.py
│   │   │   │   ├── test_config_settings_full_coverage.py
│   │   │   │   ├── test_custom_profiles_and_runtime_bridge.py
│   │   │   │   ├── test_env_file_manager.py
│   │   │   │   ├── test_fast_yaml_and_migrations.py
│   │   │   │   ├── test_file_lock.py
│   │   │   │   ├── test_hybrid_core_primitives.py
│   │   │   │   ├── test_hybrid_v5_contracts.py
│   │   │   │   ├── test_key_validator.py
│   │   │   │   ├── test_migrations.py
│   │   │   │   ├── test_mission_contracts_and_profile_specs.py
│   │   │   │   ├── test_modular_config.py
│   │   │   │   ├── test_operator_commands_ssot.py
│   │   │   │   ├── test_p2a_config_and_model_guard.py
│   │   │   │   ├── test_phase5_penta_profile_and_migration.py
│   │   │   │   ├── test_role_wall_clock_and_budgets.py
│   │   │   │   ├── test_settings.py
│   │   │   │   ├── test_settings_llm.py
│   │   │   │   ├── test_shared_model_anchor.py
│   │   │   │   ├── test_strategy_profiles.py
│   │   │   │   ├── test_wave16c_config_100.py
│   │   │   │   └── test_wave3_ssot.py
│   │   │   ├── container/
│   │   │   │   └── test_container_hierarchical.py
│   │   │   ├── contracts/
│   │   │   │   └── test_plugin_contract_full_coverage.py
│   │   │   ├── dataframe/
│   │   │   │   ├── test_polars_bridge.py
│   │   │   │   └── test_polars_bridge_full_coverage.py
│   │   │   ├── errors/
│   │   │   │   └── test_taxonomy_full_coverage.py
│   │   │   ├── exceptions/
│   │   │   │   ├── test_core_exceptions.py
│   │   │   │   └── test_mt5_priority_queue.py
│   │   │   ├── llm/
│   │   │   │   └── test_llm_full_coverage.py
│   │   │   ├── models/
│   │   │   │   ├── test_core_models_candidates.py
│   │   │   │   ├── test_core_models_schema.py
│   │   │   │   └── test_core_models_store_and_resolver.py
│   │   │   ├── native/
│   │   │   │   └── test_rust_native_bridge.py
│   │   │   ├── paths/
│   │   │   │   ├── test_model_quadrant_analysis_html.py
│   │   │   │   ├── test_model_quadrant_generator.py
│   │   │   │   ├── test_paths.py
│   │   │   │   └── test_position_guardian_kill_switch_latch.py
│   │   │   ├── platform/
│   │   │   │   ├── test_event_loop.py
│   │   │   │   └── test_event_loop_and_shutdown.py
│   │   │   ├── primitives/
│   │   │   │   ├── test_2_remediation.py
│   │   │   │   ├── test_async_locks.py
│   │   │   │   ├── test_async_session_lock.py
│   │   │   │   ├── test_async_tasks.py
│   │   │   │   ├── test_commit4_decision_rubrics.py
│   │   │   │   ├── test_decision_ensemble_and_calibrator.py
│   │   │   │   ├── test_decision_schema_invariance.py
│   │   │   │   ├── test_decision_v2_milestone1.py
│   │   │   │   ├── test_decision_v2_milestone2.py
│   │   │   │   ├── test_decision_v2_milestone3.py
│   │   │   │   ├── test_decision_v2_milestone4.py
│   │   │   │   ├── test_decision_verifiers_and_builders.py
│   │   │   │   ├── test_event_bus.py
│   │   │   │   ├── test_event_bus_enhancements.py
│   │   │   │   ├── test_execution_remediation_invariants.py
│   │   │   │   ├── test_fuzzy_and_confirm.py
│   │   │   │   ├── test_memory_guard.py
│   │   │   │   ├── test_multiagent_and_delegation.py
│   │   │   │   ├── test_pretrade_gate.py
│   │   │   │   ├── test_primitives_full_coverage.py
│   │   │   │   ├── test_retry_decorator.py
│   │   │   │   ├── test_tick_coalescer.py
│   │   │   │   ├── test_time_machine.py
│   │   │   │   └── test_typesafe_provider.py
│   │   │   ├── risk/
│   │   │   │   ├── test_commit2_wave2a_contracts.py
│   │   │   │   ├── test_ev_rr_policy_and_council_contracts.py
│   │   │   │   ├── test_quant_scorecard_gate.py
│   │   │   │   └── test_risk_core_full_coverage.py
│   │   │   ├── security/
│   │   │   │   ├── test_codebase_hygiene_and_consolidation.py
│   │   │   │   ├── test_consolidation_audit.py
│   │   │   │   ├── test_credential_vault.py
│   │   │   │   ├── test_device_tokens_and_node_identity.py
│   │   │   │   ├── test_estop.py
│   │   │   │   ├── test_fase4_security_sandbox_hooks_browser.py
│   │   │   │   ├── test_log_redactor_and_container.py
│   │   │   │   ├── test_log_streamer.py
│   │   │   │   ├── test_p0_security_and_foundation_fortress.py
│   │   │   │   ├── test_p6_redteam_and_api_bypass.py
│   │   │   │   ├── test_permission_policy_and_sandbox.py
│   │   │   │   ├── test_security_full_coverage.py
│   │   │   │   ├── test_security_guards.py
│   │   │   │   ├── test_security_hardening.py
│   │   │   │   ├── test_security_interceptors.py
│   │   │   │   ├── test_supply_chain_and_win32.py
│   │   │   │   ├── test_threat_detector.py
│   │   │   │   ├── test_threat_scanner.py
│   │   │   │   └── test_wave1_fail_closed_invariants.py
│   │   │   ├── serialization/
│   │   │   │   ├── test_fast_json.py
│   │   │   │   ├── test_fast_json_full_coverage.py
│   │   │   │   └── test_safe_json_and_brief_normalizers.py
│   │   │   ├── streaming/
│   │   │   │   ├── test_llm_and_streaming.py
│   │   │   │   ├── test_omnichannel_stream.py
│   │   │   │   ├── test_omnichannel_streamer.py
│   │   │   │   ├── test_sanitizer.py
│   │   │   │   ├── test_stream_scrubber.py
│   │   │   │   ├── test_streaming_full_coverage.py
│   │   │   │   ├── test_telegram_adapter_and_webhook_safety.py
│   │   │   │   └── test_universal_ecosystem.py
│   │   │   ├── telemetry/
│   │   │   │   ├── test_activity_logger.py
│   │   │   │   ├── test_core_telemetry_remediation.py
│   │   │   │   ├── test_event_log_and_feedback.py
│   │   │   │   ├── test_interfaces_and_observability_verification.py
│   │   │   │   ├── test_otlp_exporter.py
│   │   │   │   ├── test_report_writer.py
│   │   │   │   ├── test_tearsheet_generator.py
│   │   │   │   ├── test_telemetry_full_coverage.py
│   │   │   │   ├── test_token_budgeter.py
│   │   │   │   ├── test_trace_search.py
│   │   │   │   ├── test_tracing.py
│   │   │   │   └── test_wave17a_reports_and_mig0006_100.py
│   │   │   ├── validation/
│   │   │   │   └── test_validation_full_coverage.py
│   │   │   ├── test_async_locks_wave11b_100.py
│   │   │   ├── test_config_migrations_wave11b_100.py
│   │   │   ├── test_core_root_full_coverage.py
│   │   │   ├── test_paths_portability.py
│   │   │   ├── test_profile_applicator_wave11b_100.py
│   │   │   ├── test_wave12_core_gaps_100.py
│   │   │   ├── test_wave14a_store_and_probes_100.py
│   │   │   ├── test_wave14g_async_locks_100.py
│   │   │   ├── test_wave17h_tot2_core_domain_100.py
│   │   │   └── test_workspace_snapshot_wave11b_100.py
│   │   ├── domain/
│   │   │   ├── entities/
│   │   │   │   ├── test_domain_entities_harness_ports_full_coverage.py
│   │   │   │   ├── test_fortress_invariants_property.py
│   │   │   │   └── test_trade_trigger.py
│   │   │   ├── execution/
│   │   │   │   ├── test_bracket_optimizer.py
│   │   │   │   ├── test_bracket_optimizer_buffers.py
│   │   │   │   ├── test_broker_registry.py
│   │   │   │   ├── test_domain_execution_full_coverage.py
│   │   │   │   ├── test_domain_layer_audit_hardening.py
│   │   │   │   ├── test_order_emulator.py
│   │   │   │   ├── test_order_emulator_concurrency.py
│   │   │   │   ├── test_partial_tp1_exit_engine.py
│   │   │   │   ├── test_state_machine_mutation_hardening.py
│   │   │   │   └── test_verification_engine.py
│   │   │   ├── harness/
│   │   │   │   ├── test_surface.py
│   │   │   │   └── test_tree.py
│   │   │   ├── indicators/
│   │   │   │   ├── test_advanced_volatility.py
│   │   │   │   ├── test_alpha_catalog_integrity.py
│   │   │   │   ├── test_alpha_zoo_academic_primitives_full_coverage.py
│   │   │   │   ├── test_causality_no_lookahead.py
│   │   │   │   ├── test_custom_indicator_quant_fortress.py
│   │   │   │   ├── test_domain_indicators_full_coverage.py
│   │   │   │   ├── test_factor_primitives.py
│   │   │   │   ├── test_factor_primitives_polars.py
│   │   │   │   ├── test_indicators_hypothesis.py
│   │   │   │   ├── test_micro_alpha_zoo.py
│   │   │   │   ├── test_micro_orderflow_regime_coint_full_coverage.py
│   │   │   │   ├── test_microstructure.py
│   │   │   │   ├── test_pattern_similarity.py
│   │   │   │   ├── test_polars_indicators.py
│   │   │   │   ├── test_qlib158_rust_parity.py
│   │   │   │   ├── test_qlib_and_wq_factors.py
│   │   │   │   ├── test_regime_detector.py
│   │   │   │   ├── test_regression.py
│   │   │   │   ├── test_smc_advanced.py
│   │   │   │   ├── test_smc_and_pattern_full_coverage.py
│   │   │   │   ├── test_sota_frontier_upgrade.py
│   │   │   │   ├── test_vector_factor_engine.py
│   │   │   │   ├── test_wave15g_ts_100.py
│   │   │   │   └── test_wq101_cross_sectional_full_coverage.py
│   │   │   ├── macro/
│   │   │   │   └── test_macro_regime_classifier.py
│   │   │   ├── market/
│   │   │   │   ├── test_analytics_advanced.py
│   │   │   │   ├── test_candle_ring_buffer.py
│   │   │   │   ├── test_currency_utils.py
│   │   │   │   ├── test_domain_market_macro_full_coverage.py
│   │   │   │   ├── test_instrument_identity.py
│   │   │   │   ├── test_market_data_bus.py
│   │   │   │   ├── test_playbook_screener.py
│   │   │   │   └── test_usd_strength_proxy.py
│   │   │   ├── risk/
│   │   │   │   ├── test_adjudication_and_risk.py
│   │   │   │   ├── test_approval_hub.py
│   │   │   │   ├── test_approval_hub_persist_order.py
│   │   │   │   ├── test_bounded_mandate_and_runcard.py
│   │   │   │   ├── test_calendar_freshness.py
│   │   │   │   ├── test_commit2_risk_fortress.py
│   │   │   │   ├── test_commit3_cppi_heat_and_timesfm.py
│   │   │   │   ├── test_commit3_dual_track_fr53.py
│   │   │   │   ├── test_commit7_hyper_fortress_9.py
│   │   │   │   ├── test_core_invariants.py
│   │   │   │   ├── test_daily_rollover_ny_close.py
│   │   │   │   ├── test_domain_risk_full_coverage.py
│   │   │   │   ├── test_domain_risk_remaining_100.py
│   │   │   │   ├── test_domain_risk_wave1b_approval_state_100.py
│   │   │   │   ├── test_domain_risk_wave1b_core_100.py
│   │   │   │   ├── test_domain_risk_wave1b_evaluators_100.py
│   │   │   │   ├── test_evidence_gate_fail_closed.py
│   │   │   │   ├── test_execution_fortress_hardening.py
│   │   │   │   ├── test_execution_safety_guards.py
│   │   │   │   ├── test_extended_polish_invariants.py
│   │   │   │   ├── test_fortress_defaults.py
│   │   │   │   ├── test_fortress_invariants.py
│   │   │   │   ├── test_hot_reload.py
│   │   │   │   ├── test_invariant_registry.py
│   │   │   │   ├── test_invariants_and_replay.py
│   │   │   │   ├── test_macro_council_domain_fortress.py
│   │   │   │   ├── test_module_import_integrity.py
│   │   │   │   ├── test_multi_asset_core_branch_coverage_100.py
│   │   │   │   ├── test_multi_asset_sizing_evt_hardening.py
│   │   │   │   ├── test_pillar1_5_parity_isolation_regressions.py
│   │   │   │   ├── test_portfolio_correlation_gate.py
│   │   │   │   ├── test_portfolio_optimizer_fallback_100.py
│   │   │   │   ├── test_position_math_reconciliation_hypothesis.py
│   │   │   │   ├── test_position_sizing.py
│   │   │   │   ├── test_position_sizing_mutation_hardening.py
│   │   │   │   ├── test_property_sizing_hypothesis.py
│   │   │   │   ├── test_risk_gate.py
│   │   │   │   ├── test_risk_gate_35_fail_closed.py
│   │   │   │   ├── test_risk_gate_macro_regime.py
│   │   │   │   ├── test_risk_gate_mutation_hardening.py
│   │   │   │   ├── test_risk_rule_pipeline.py
│   │   │   │   ├── test_risk_sizing_throughput_regression.py
│   │   │   │   ├── test_safety_audit_invariants.py
│   │   │   │   ├── test_single_risk_gate_di.py
│   │   │   │   ├── test_six_pillars_verification.py
│   │   │   │   ├── test_subsystem5_risk_and_dom.py
│   │   │   │   ├── test_three_track_isolation.py
│   │   │   │   ├── test_timesfm_decoupled_risk_gate.py
│   │   │   │   ├── test_timesfm_math_and_sizing.py
│   │   │   │   ├── test_timesfm_sizing_edge_100.py
│   │   │   │   ├── test_trade_proposal.py
│   │   │   │   ├── test_umre_regime.py
│   │   │   │   ├── test_w3d_fortress_security.py
│   │   │   │   ├── test_wave16c_risk_100.py
│   │   │   │   └── test_wave16f_math_and_tools_100.py
│   │   │   ├── test_domain_python_fallbacks_100.py
│   │   │   ├── test_wave12_domain_fallbacks_100.py
│   │   │   ├── test_wave12_risk_edges_100.py
│   │   │   ├── test_wave14b_risk_and_executors_100.py
│   │   │   ├── test_wave14d_exec_checks_100.py
│   │   │   └── test_wave15a_portfolio_checks_100.py
│   │   ├── infrastructure/
│   │   │   ├── adapters/
│   │   │   │   ├── test_adapters_part1_full_coverage.py
│   │   │   │   └── test_adapters_part2_full_coverage.py
│   │   │   ├── auth/
│   │   │   │   ├── test_acp_full_coverage.py
│   │   │   │   ├── test_acp_pool.py
│   │   │   │   ├── test_antigravity_bridge.py
│   │   │   │   ├── test_antigravity_pool.py
│   │   │   │   ├── test_antigravity_profiles.py
│   │   │   │   ├── test_auth_full_coverage.py
│   │   │   │   ├── test_codex_device_flow.py
│   │   │   │   ├── test_codex_provider.py
│   │   │   │   ├── test_gemini_helium_parity.py
│   │   │   │   └── test_oauth_store.py
│   │   │   ├── brokers/
│   │   │   │   ├── ea_bridge/
│   │   │   │   │   ├── test_ea_compile_sync_restart.py
│   │   │   │   │   └── test_ea_installer.py
│   │   │   │   ├── mt5/
│   │   │   │   │   ├── test_equity_cfd_and_mt5_fixes.py
│   │   │   │   │   ├── test_mt5_broker_time.py
│   │   │   │   │   ├── test_mt5_chunked_fetch.py
│   │   │   │   │   ├── test_mt5_client.py
│   │   │   │   │   ├── test_mt5_full_coverage.py
│   │   │   │   │   ├── test_mt5_ipc_protocol.py
│   │   │   │   │   ├── test_mt5_market_exec_full_coverage.py
│   │   │   │   │   ├── test_mt5_ohlcv_sync.py
│   │   │   │   │   ├── test_mt5_order_ops_edge_100.py
│   │   │   │   │   ├── test_mt5_process_worker.py
│   │   │   │   │   ├── test_mt5_profile_and_commit.py
│   │   │   │   │   ├── test_mt5_singleton_and_main_thread_guards.py
│   │   │   │   │   ├── test_mt5_tick_poller.py
│   │   │   │   │   ├── test_mt5_worker_entry.py
│   │   │   │   │   └── test_p5_mt5_reconciliation_and_ea.py
│   │   │   │   ├── test_broker_safety_invariants.py
│   │   │   │   ├── test_brokers_full_coverage.py
│   │   │   │   ├── test_brokers_rpc_ibkr_full_coverage.py
│   │   │   │   ├── test_ea_bridge.py
│   │   │   │   ├── test_ea_watchdog.py
│   │   │   │   ├── test_execution_invariants.py
│   │   │   │   ├── test_execution_preflight_contracts.py
│   │   │   │   ├── test_heartbeat_writer.py
│   │   │   │   ├── test_ibkr_adapter.py
│   │   │   │   ├── test_ibkr_helpers_wave11b_100.py
│   │   │   │   ├── test_idempotency_guard_edge_100.py
│   │   │   │   ├── test_idempotency_sqlite_multiprocess.py
│   │   │   │   ├── test_infrastructure_brokers_remaining_100.py
│   │   │   │   ├── test_mt5_compat.py
│   │   │   │   ├── test_mt5_execution_wave11b_100.py
│   │   │   │   ├── test_mt5_gateway_parity.py
│   │   │   │   ├── test_mt5_rpc_and_gateway_concurrency.py
│   │   │   │   ├── test_platform_compat.py
│   │   │   │   ├── test_rate_throttler.py
│   │   │   │   ├── test_simulated_broker_concurrency.py
│   │   │   │   ├── test_system_wiring_audit.py
│   │   │   │   ├── test_wave12_idempotency_and_gateway_100.py
│   │   │   │   ├── test_wave15c_brokers_100.py
│   │   │   │   ├── test_wave15d_ibkr_mt5_100.py
│   │   │   │   └── test_wave16c_brokers_and_tfm_100.py
│   │   │   ├── browser/
│   │   │   │   ├── test_browser_full_coverage.py
│   │   │   │   └── test_session_browser.py
│   │   │   ├── catalogs/
│   │   │   │   └── test_alpha_catalog_loader.py
│   │   │   ├── credentials/
│   │   │   │   ├── test_credential_pool.py
│   │   │   │   ├── test_credential_pool_routing.py
│   │   │   │   ├── test_credentials_full_coverage.py
│   │   │   │   ├── test_error_taxonomy.py
│   │   │   │   └── test_providers_and_cost_engine.py
│   │   │   ├── data_ingestion/
│   │   │   │   ├── test_calendar_finnhub.py
│   │   │   │   ├── test_calendar_forexfactory.py
│   │   │   │   ├── test_calendar_investing.py
│   │   │   │   ├── test_cftc_cot.py
│   │   │   │   ├── test_chunk1_news_sentiment_social_coverage.py
│   │   │   │   ├── test_chunk2_base_calendar_coverage.py
│   │   │   │   ├── test_chunk3_macro_coverage.py
│   │   │   │   ├── test_chunk4_sources_macro_bonds_coverage.py
│   │   │   │   ├── test_chunk5_sources_market_web_coverage.py
│   │   │   │   ├── test_circuit_breaker.py
│   │   │   │   ├── test_cme_fedwatch.py
│   │   │   │   ├── test_dxy_yfinance.py
│   │   │   │   ├── test_fred_client.py
│   │   │   │   ├── test_funding_rate_and_fedwatch_fixes.py
│   │   │   │   ├── test_kitco_news.py
│   │   │   │   ├── test_macro_council_infra.py
│   │   │   │   ├── test_macro_fail_closed.py
│   │   │   │   ├── test_news_ingestion_upgrade.py
│   │   │   │   ├── test_p3a_research_reliability.py
│   │   │   │   ├── test_phase1_macro_and_equity_earnings.py
│   │   │   │   ├── test_prediction_market.py
│   │   │   │   ├── test_rss_base.py
│   │   │   │   ├── test_rss_bloomberg.py
│   │   │   │   ├── test_rss_cnbc.py
│   │   │   │   ├── test_rss_coindesk.py
│   │   │   │   ├── test_rss_dow_jones.py
│   │   │   │   ├── test_rss_forexlive.py
│   │   │   │   ├── test_rss_ft.py
│   │   │   │   ├── test_rss_fxstreet.py
│   │   │   │   ├── test_rss_investing.py
│   │   │   │   ├── test_rss_marketwatch.py
│   │   │   │   ├── test_rss_reuters.py
│   │   │   │   ├── test_rss_wsj.py
│   │   │   │   ├── test_scraper_check_scripts.py
│   │   │   │   ├── test_scraper_language_isolation.py
│   │   │   │   ├── test_scraper_models.py
│   │   │   │   ├── test_sentiment_scrapers.py
│   │   │   │   ├── test_system_polish_invariants.py
│   │   │   │   ├── test_tradingview_news.py
│   │   │   │   ├── test_twitter_watch.py
│   │   │   │   ├── test_validators.py
│   │   │   │   ├── test_vix_yfinance.py
│   │   │   │   ├── test_web_reader.py
│   │   │   │   └── test_web_search.py
│   │   │   ├── database/
│   │   │   │   ├── test_adapters.py
│   │   │   │   ├── test_agent_workspace_migration_and_repos.py
│   │   │   │   ├── test_candidate_lessons_shadow_validation.py
│   │   │   │   ├── test_central_config_and_security.py
│   │   │   │   ├── test_cleanup.py
│   │   │   │   ├── test_commit3_wave3a_outbox_and_v9.py
│   │   │   │   ├── test_confluence_verifier.py
│   │   │   │   ├── test_consecutive_sl_query_fix.py
│   │   │   │   ├── test_core_engine_safety.py
│   │   │   │   ├── test_core_runtime_and_memory.py
│   │   │   │   ├── test_core_runtime_invariants.py
│   │   │   │   ├── test_cost_tracker.py
│   │   │   │   ├── test_database_concurrency.py
│   │   │   │   ├── test_db.py
│   │   │   │   ├── test_db_backup.py
│   │   │   │   ├── test_db_core_and_models_full_coverage.py
│   │   │   │   ├── test_db_ops_and_migrations_full_coverage.py
│   │   │   │   ├── test_domain_models_and_subagent.py
│   │   │   │   ├── test_dual_engine_smc_and_dealing_range.py
│   │   │   │   ├── test_dxy_trend_and_harness_early_stop.py
│   │   │   │   ├── test_event_store.py
│   │   │   │   ├── test_execution_domain_invariants.py
│   │   │   │   ├── test_execution_service.py
│   │   │   │   ├── test_flexible_three_bucket_budget.py
│   │   │   │   ├── test_foreign_key_and_test_hygiene.py
│   │   │   │   ├── test_fred_treasury_yield.py
│   │   │   │   ├── test_hybrid_state.py
│   │   │   │   ├── test_inflight_reconciliation.py
│   │   │   │   ├── test_lease_and_delivery_concurrency.py
│   │   │   │   ├── test_macro_preprocessor.py
│   │   │   │   ├── test_main.py
│   │   │   │   ├── test_memory_and_cleanup.py
│   │   │   │   ├── test_memory_skills_and_traps.py
│   │   │   │   ├── test_migration_0009_widen_model_columns.py
│   │   │   │   ├── test_migration_0010_and_device_repo.py
│   │   │   │   ├── test_migration_0010_downgrade.py
│   │   │   │   ├── test_mission_store_and_data_provisioner.py
│   │   │   │   ├── test_models.py
│   │   │   │   ├── test_multi_stage_trade_plan.py
│   │   │   │   ├── test_orchestration_control_plane.py
│   │   │   │   ├── test_outcome_evaluator_realism.py
│   │   │   │   ├── test_outcome_linker_pips.py
│   │   │   │   ├── test_paper_trade_detection_method_fix.py
│   │   │   │   ├── test_partial_fill_and_slippage.py
│   │   │   │   ├── test_per_asset_stage.py
│   │   │   │   ├── test_phase6_scoped_learning.py
│   │   │   │   ├── test_point_in_time_full_mode.py
│   │   │   │   ├── test_position_exit_columns_migration.py
│   │   │   │   ├── test_postgres_savepoint_isolation.py
│   │   │   │   ├── test_real_concurrency_locking.py
│   │   │   │   ├── test_reflector_alpha.py
│   │   │   │   ├── test_report_generator_daily_sharpe_sortino.py
│   │   │   │   ├── test_repos_part1_full_coverage.py
│   │   │   │   ├── test_repos_part2_full_coverage.py
│   │   │   │   ├── test_repos_part3_full_coverage.py
│   │   │   │   ├── test_risk_gate_node_levels.py
│   │   │   │   ├── test_risk_state_concurrency.py
│   │   │   │   ├── test_score_uplift_and_harness_persistence.py
│   │   │   │   ├── test_session_fts_and_rewind.py
│   │   │   │   ├── test_slice1_100_gap_closure.py
│   │   │   │   ├── test_slice1_final_branches.py
│   │   │   │   ├── test_technical_analysis_improvements.py
│   │   │   │   ├── test_tier_migration_engine.py
│   │   │   │   ├── test_tool_executor.py
│   │   │   │   ├── test_unified_state_and_compression.py
│   │   │   │   ├── test_user_market_intel.py
│   │   │   │   ├── test_utility_upgrades.py
│   │   │   │   ├── test_wave10_risk_override_and_ops_reporting.py
│   │   │   │   ├── test_wave11b_db_sqlite_100.py
│   │   │   │   ├── test_wave12_db_repos_100.py
│   │   │   │   ├── test_wave12_migrations_wal_emb_100.py
│   │   │   │   ├── test_wave14c_exec_repo_factory_100.py
│   │   │   │   ├── test_wave14d_db_and_env_100.py
│   │   │   │   ├── test_wave14e_repos_and_cost_100.py
│   │   │   │   ├── test_wave14g_db_repos_100.py
│   │   │   │   ├── test_wave15d_device_repo_100.py
│   │   │   │   ├── test_wave15g_risk_intel_ops_100.py
│   │   │   │   ├── test_wave16h_repos_and_telemetry_100.py
│   │   │   │   └── test_wave4_runtime_ssot_and_migration.py
│   │   │   ├── discovery/
│   │   │   │   └── test_discovery_probes_and_adapter.py
│   │   │   ├── graph/
│   │   │   │   └── test_sqlite_checkpointer_full_coverage.py
│   │   │   ├── llm/
│   │   │   │   ├── test_agentic_architecture_and_prompt_audit_fixes.py
│   │   │   │   ├── test_budget_guard.py
│   │   │   │   ├── test_cache_breakpoint.py
│   │   │   │   ├── test_cache_immutability_and_replay.py
│   │   │   │   ├── test_cache_miss_detector.py
│   │   │   │   ├── test_cache_threshold_and_capabilities.py
│   │   │   │   ├── test_catalog_rate_and_tier_edges.py
│   │   │   │   ├── test_caveman_compressor.py
│   │   │   │   ├── test_caveman_compressor_utils.py
│   │   │   │   ├── test_codex_responses_loopback.py
│   │   │   │   ├── test_compaction_v3_and_embedding_v2.py
│   │   │   │   ├── test_constrained_sampling.py
│   │   │   │   ├── test_context_compaction.py
│   │   │   │   ├── test_context_tracker.py
│   │   │   │   ├── test_credit_balance_tracker.py
│   │   │   │   ├── test_data_dedup.py
│   │   │   │   ├── test_embedding.py
│   │   │   │   ├── test_fundamental_prefetch_compliance.py
│   │   │   │   ├── test_gemini_multi_key_scheduler.py
│   │   │   │   ├── test_groq_provider.py
│   │   │   │   ├── test_http_retry.py
│   │   │   │   ├── test_investigation_remediation.py
│   │   │   │   ├── test_kv_cache_invariance.py
│   │   │   │   ├── test_lfsp_compression.py
│   │   │   │   ├── test_llm_compaction_full_coverage.py
│   │   │   │   ├── test_llm_core_full_coverage.py
│   │   │   │   ├── test_lossless_condensation_integrity.py
│   │   │   │   ├── test_memory_budget.py
│   │   │   │   ├── test_prompt_and_headroom_contracts.py
│   │   │   │   ├── test_prompt_caching.py
│   │   │   │   ├── test_prompt_caching_enhancements.py
│   │   │   │   ├── test_prompt_compressor.py
│   │   │   │   ├── test_prompt_quality_gates.py
│   │   │   │   ├── test_prompt_ssot_and_compact_models.py
│   │   │   │   ├── test_prompt_tiering.py
│   │   │   │   ├── test_providers.py
│   │   │   │   ├── test_rate_limiting_full_coverage.py
│   │   │   │   ├── test_sota_harness_alpha.py
│   │   │   │   ├── test_streaming.py
│   │   │   │   ├── test_thinking_and_headroom_ssot.py
│   │   │   │   ├── test_token_efficiency_and_anti_loop.py
│   │   │   │   ├── test_token_efficiency_architectural.py
│   │   │   │   └── test_tool_condenser.py
│   │   │   ├── lsp/
│   │   │   │   ├── test_lsp_full_coverage.py
│   │   │   │   └── test_lsp_service.py
│   │   │   ├── mcp/
│   │   │   │   ├── test_bidirectional_mcp.py
│   │   │   │   ├── test_builtin_mcp_servers.py
│   │   │   │   ├── test_mcp.py
│   │   │   │   ├── test_mcp_core_full_coverage.py
│   │   │   │   └── test_mcp_servers_full_coverage.py
│   │   │   ├── ml/
│   │   │   │   ├── test_commit2_timesfm_hardening.py
│   │   │   │   ├── test_commit4_timesfm_edge_and_dedup.py
│   │   │   │   ├── test_commit5_timesfm_4expert_and_gates.py
│   │   │   │   ├── test_infrastructure_ml_remaining_100.py
│   │   │   │   ├── test_ml_full_coverage.py
│   │   │   │   ├── test_timesfm_resilience.py
│   │   │   │   ├── test_timesfm_server_wave11b_100.py
│   │   │   │   ├── test_timesfm_sota_pipeline_100.py
│   │   │   │   ├── test_timesfm_v3_calibration_and_batch.py
│   │   │   │   ├── test_wave14a_server_and_sidecar_100.py
│   │   │   │   ├── test_wave14d_sota_pipeline_100.py
│   │   │   │   └── test_wave15a_sidecar_100.py
│   │   │   ├── network/
│   │   │   │   ├── test_curl_cffi_client.py
│   │   │   │   ├── test_http_client_factory.py
│   │   │   │   ├── test_http_client_factory_full_coverage.py
│   │   │   │   └── test_remote_tunnel_manager.py
│   │   │   ├── notifications/
│   │   │   │   ├── test_notifications_hardening.py
│   │   │   │   ├── test_notifier.py
│   │   │   │   ├── test_outbound_system_awareness_and_rbac.py
│   │   │   │   └── test_telegram_notifier_full_coverage.py
│   │   │   ├── providers/
│   │   │   │   ├── test_capabilities.py
│   │   │   │   ├── test_capabilities_and_structured.py
│   │   │   │   ├── test_claude_agent_provider.py
│   │   │   │   ├── test_commit5_gemini_vision_and_telemetry.py
│   │   │   │   ├── test_commit6_decision_pacing_and_signals.py
│   │   │   │   ├── test_config_resolver.py
│   │   │   │   ├── test_context_limits_and_9router_100.py
│   │   │   │   ├── test_cost_tracker_and_budget_decoupling.py
│   │   │   │   ├── test_error_classifier.py
│   │   │   │   ├── test_event_probability_flow.py
│   │   │   │   ├── test_execution_order_invariants.py
│   │   │   │   ├── test_execution_service_remediation.py
│   │   │   │   ├── test_failover_expanded.py
│   │   │   │   ├── test_fallback_restore.py
│   │   │   │   ├── test_fallback_wrapper_cooldown.py
│   │   │   │   ├── test_gemini_and_news_fixes.py
│   │   │   │   ├── test_gemini_bare_429_burst_resilience.py
│   │   │   │   ├── test_gemini_decision_provider.py
│   │   │   │   ├── test_gemini_interactions_provider.py
│   │   │   │   ├── test_gemini_qps_burst_hardening.py
│   │   │   │   ├── test_gemini_schema_normalization.py
│   │   │   │   ├── test_gemini_token_governance.py
│   │   │   │   ├── test_gemini_wire_protocol_v2.py
│   │   │   │   ├── test_json_recovery_performance.py
│   │   │   │   ├── test_llm_factory.py
│   │   │   │   ├── test_llm_memory_cache_enhancements.py
│   │   │   │   ├── test_llm_reliability_hardening.py
│   │   │   │   ├── test_model_routing_config.py
│   │   │   │   ├── test_multitier_subscription_routing.py
│   │   │   │   ├── test_nine_router_provider.py
│   │   │   │   ├── test_nine_router_wave11b_100.py
│   │   │   │   ├── test_openai_provider.py
│   │   │   │   ├── test_opencode_4dialect_matrix.py
│   │   │   │   ├── test_opencode_acp_mcp_bridge.py
│   │   │   │   ├── test_opencode_acp_sandbox.py
│   │   │   │   ├── test_opencode_acp_worker.py
│   │   │   │   ├── test_opencode_dual_transport_and_v2.py
│   │   │   │   ├── test_opencode_provider.py
│   │   │   │   ├── test_openrouter_and_cot_leakage_resilience.py
│   │   │   │   ├── test_openrouter_provider.py
│   │   │   │   ├── test_prompt_cache_architecture.py
│   │   │   │   ├── test_provider_failover_classifier.py
│   │   │   │   ├── test_provider_protocols.py
│   │   │   │   ├── test_provider_registry.py
│   │   │   │   ├── test_provider_run_tool_agent_and_error_contracts.py
│   │   │   │   ├── test_provider_signatures.py
│   │   │   │   ├── test_provider_telemetry_invariants.py
│   │   │   │   ├── test_provider_thinking_replay_and_immutability.py
│   │   │   │   ├── test_providers_batch_a_core_and_base.py
│   │   │   │   ├── test_providers_batch_b_anthropic.py
│   │   │   │   ├── test_providers_batch_b_gemini.py
│   │   │   │   ├── test_providers_batch_c_openai.py
│   │   │   │   ├── test_providers_batch_c_subs.py
│   │   │   │   ├── test_providers_batch_d_opencode_openrouter.py
│   │   │   │   ├── test_providers_batch_e_factory_failover.py
│   │   │   │   ├── test_providers_streaming.py
│   │   │   │   ├── test_providers_voice_telegram_regressions.py
│   │   │   │   ├── test_quantized_thinking.py
│   │   │   │   ├── test_role_fallback_chain.py
│   │   │   │   ├── test_roles_capabilities_and_thinking_ssot.py
│   │   │   │   ├── test_runtime_log_resilience.py
│   │   │   │   ├── test_settings_task_roles.py
│   │   │   │   ├── test_small_and_free_model_resilience.py
│   │   │   │   ├── test_small_model_amplification.py
│   │   │   │   ├── test_small_model_and_harness_substrate.py
│   │   │   │   ├── test_structured_fallback.py
│   │   │   │   ├── test_structured_output_degradation.py
│   │   │   │   ├── test_token_logging.py
│   │   │   │   ├── test_token_resolution_and_headroom.py
│   │   │   │   ├── test_tool_executor_concurrency.py
│   │   │   │   ├── test_tool_schema_normalizer.py
│   │   │   │   ├── test_universal_cache_telemetry.py
│   │   │   │   ├── test_universal_provider.py
│   │   │   │   ├── test_wave14f_failover_wrapper_100.py
│   │   │   │   └── test_zai_provider.py
│   │   │   ├── sandboxes/
│   │   │   │   └── test_sandboxes_full_coverage.py
│   │   │   ├── storage/
│   │   │   │   ├── test_ledger_concurrency.py
│   │   │   │   ├── test_pending_action.py
│   │   │   │   ├── test_spill_store.py
│   │   │   │   └── test_storage_full_coverage.py
│   │   │   ├── test_data_integrity_infra_remediation.py
│   │   │   ├── test_infra_wave6_gap_closure_100.py
│   │   │   ├── test_wave12_infra_os_and_repo_100.py
│   │   │   ├── test_wave12_sidecar_idempotency_100.py
│   │   │   ├── test_wave17e_tot3_infra_100.py
│   │   │   ├── test_wave17i_tot2_infra_100.py
│   │   │   └── test_wave18d_tot1_tail_100.py
│   │   ├── installer/
│   │   │   ├── test_build_runtime_bundle.py
│   │   │   ├── test_prepare_android_project.py
│   │   │   └── test_release_native_workflow.py
│   │   ├── interfaces/
│   │   │   ├── cli/
│   │   │   │   ├── test_analysis_tree.py
│   │   │   │   ├── test_approval_modal.py
│   │   │   │   ├── test_auth_ctrl.py
│   │   │   │   ├── test_busy_input.py
│   │   │   │   ├── test_chat_suite.py
│   │   │   │   ├── test_claude_oauth.py
│   │   │   │   ├── test_cli.py
│   │   │   │   ├── test_cli_hardening_and_modernization.py
│   │   │   │   ├── test_cli_models_and_providers.py
│   │   │   │   ├── test_cli_startup_budget.py
│   │   │   │   ├── test_cli_theme.py
│   │   │   │   ├── test_doctor_and_profile.py
│   │   │   │   ├── test_installation_tiers.py
│   │   │   │   ├── test_phase4b1_commands_daemon.py
│   │   │   │   ├── test_phase4b1_commands_part1.py
│   │   │   │   ├── test_phase4b1_commands_part2.py
│   │   │   │   ├── test_phase4b1_context_dispatch_main.py
│   │   │   │   ├── test_phase4b1_core_utils.py
│   │   │   │   ├── test_phase4b1_subcommands.py
│   │   │   │   ├── test_phase4b1_theme_and_plugins.py
│   │   │   │   ├── test_phase4b2_chat_commands.py
│   │   │   │   ├── test_phase4b2_chat_session.py
│   │   │   │   ├── test_phase4b2_overlays.py
│   │   │   │   ├── test_phase4b2_tui_controllers.py
│   │   │   │   ├── test_phase4b2_tui_dashboard.py
│   │   │   │   ├── test_phase4b2_wizard.py
│   │   │   │   ├── test_platform_compat.py
│   │   │   │   ├── test_plugin_cli.py
│   │   │   │   ├── test_runtime_enhancements.py
│   │   │   │   ├── test_setup_and_doctor.py
│   │   │   │   ├── test_sparklines.py
│   │   │   │   ├── test_theme_packs.py
│   │   │   │   ├── test_tui_components.py
│   │   │   │   ├── test_tui_ergonomics.py
│   │   │   │   ├── test_universal_cron.py
│   │   │   │   ├── test_wave12_cli_strategy_100.py
│   │   │   │   └── test_wave15g_wizard_runner_100.py
│   │   │   ├── dashboard/
│   │   │   │   ├── test_config_models_and_providers_routes.py
│   │   │   │   ├── test_dashboard_config_and_observability_coverage.py
│   │   │   │   ├── test_dashboard_core_and_admin_coverage.py
│   │   │   │   ├── test_dashboard_trading_routes_coverage.py
│   │   │   │   ├── test_dashboard_ws_routes_coverage.py
│   │   │   │   ├── test_device_auth_409_and_ws_revoke.py
│   │   │   │   ├── test_executive_tools_and_orchestration_api.py
│   │   │   │   ├── test_fase2a_models_and_sessions_routes.py
│   │   │   │   ├── test_fase2b_routes.py
│   │   │   │   ├── test_fase6_settings_vault_and_safe_mode.py
│   │   │   │   ├── test_lifespan_and_dual_socket.py
│   │   │   │   ├── test_missions_and_custom_profiles_api.py
│   │   │   │   ├── test_onboarding_and_remote_routes.py
│   │   │   │   ├── test_p2d_ui_bridge_and_preferences.py
│   │   │   │   ├── test_response_schema_normalization.py
│   │   │   │   ├── test_settings_ux_overhaul.py
│   │   │   │   ├── test_wave16c_routes_and_oc_100.py
│   │   │   │   ├── test_websocket_stream_scrubber.py
│   │   │   │   └── test_ws_connection_cap_concurrency.py
│   │   │   ├── gateway/
│   │   │   │   ├── test_interfaces_gateway_remediation.py
│   │   │   │   └── test_phase4c_gateway.py
│   │   │   ├── telegram/
│   │   │   │   ├── test_backtest_command.py
│   │   │   │   ├── test_bot.py
│   │   │   │   ├── test_chat_agent.py
│   │   │   │   ├── test_chat_agent_stress_challenge.py
│   │   │   │   ├── test_chat_agent_tool_understanding.py
│   │   │   │   ├── test_command_fixes_regression.py
│   │   │   │   ├── test_command_handlers_descriptors.py
│   │   │   │   ├── test_command_router.py
│   │   │   │   ├── test_cron_cli_rbac_and_telegram_lifecycle.py
│   │   │   │   ├── test_engine_critical_fixes.py
│   │   │   │   ├── test_gap_analysis_remediation.py
│   │   │   │   ├── test_paper_trading_streak_policy.py
│   │   │   │   ├── test_phase4c_controllers_1.py
│   │   │   │   ├── test_phase4c_controllers_2.py
│   │   │   │   ├── test_phase4c_controllers_3.py
│   │   │   │   ├── test_phase4c_core.py
│   │   │   │   ├── test_phase4c_voice_chat_bot.py
│   │   │   │   ├── test_pillar7_telegram_delivery_regressions.py
│   │   │   │   ├── test_plugins_telegram.py
│   │   │   │   ├── test_session_approval.py
│   │   │   │   ├── test_telegram_message_formatter.py
│   │   │   │   ├── test_telegram_model_catalog.py
│   │   │   │   ├── test_telegram_pairing.py
│   │   │   │   ├── test_telegram_polling_enabled_guard.py
│   │   │   │   ├── test_telegram_streaming_tools.py
│   │   │   │   ├── test_voice_handler.py
│   │   │   │   ├── test_wave12_telegram_edges_100.py
│   │   │   │   ├── test_wave14f_admin_strategies_100.py
│   │   │   │   └── test_wave16g_brokers_news_tg_100.py
│   │   │   ├── test_chat_session_reset_regressions.py
│   │   │   ├── test_commit4_control_plane_parity.py
│   │   │   ├── test_hitl_stop_orders_and_channels.py
│   │   │   ├── test_phase4c_runtime_wiring.py
│   │   │   └── test_wave17j_tot2_ui_100.py
│   │   ├── perf/
│   │   │   └── test_microstructure_perf.py
│   │   └── scripts/
│   │       ├── test_fast_pytest_and_smart_cache.py
│   │       ├── test_phase4d_db_repair_and_calendar.py
│   │       ├── test_phase4d_entrypoints_and_audits.py
│   │       ├── test_phase4d_evidence_and_funnel.py
│   │       ├── test_phase4d_generators.py
│   │       ├── test_phase4d_migrations_and_ops.py
│   │       └── test_phase4d_openapi_types.py
│   ├── __init__.py
│   └── conftest.py
│   ├── ab_testing/
│   │   ├── comprehensive_llm_pipeline_auditor.py
│   │   └── llm_debate_ab_tester.py
│   ├── check_scrapers/
│   │   ├── __init__.py
│   │   ├── check_calendar.py
│   │   ├── check_cme.py
│   │   ├── check_news.py
│   │   ├── check_sentiment.py
│   │   ├── check_twitter.py
│   │   └── verify_all_scrapers.py
│   ├── empirical_alpha/
│   │   ├── __init__.py
│   │   ├── asset_pool_signals.py
│   │   ├── baseline_signals.py
│   │   ├── evaluator.py
│   │   ├── metadata.py
│   │   ├── multi_indicator_signals.py
│   │   ├── omni_signals.py
│   │   ├── session_signals.py
│   │   ├── signals.py
│   │   ├── targeted_signals.py
│   │   └── ultra_signals.py
│   ├── ops/
│   │   └── sync_deep_history_mt5.py
│   ├── research/
│   │   ├── ab_testing_llm_pipeline.py
│   │   ├── calibrate_deep_strategies.py
│   │   ├── discover_all_8_assets.py
│   │   ├── evaluate_h1_2year_deep_strategies.py
│   │   ├── evaluate_institutional_mtf_strategies.py
│   │   ├── find_robust_portfolio_alphas.py
│   │   ├── generate_full_benchmark_dashboard.py
│   │   ├── probe_frontier_models.py
│   │   ├── scan_and_build_playbooks.py
│   │   ├── simulate_ab_test_comparison.py
│   │   ├── test_asset_native_alphas.py
│   │   ├── test_institutional_alpha_2year.py
│   │   ├── test_regime_conditioned_2year.py
│   │   └── update_benchmark_table.py
│   ├── antigravity_bridge_server.py
│   ├── audit_settings_keys.py
│   ├── audit_token_usage.py
│   ├── benchmark_debate_openrouter.py
│   ├── benchmark_news_classification_openrouter.py
│   ├── benchmark_stage1_openrouter.py
│   ├── benchmark_stage2_openrouter.py
│   ├── bootstrap_strategy_evidence.py
│   ├── build_curated_benchmark_fixtures.py
│   ├── build_empirical_playbooks.py
│   ├── capture_dashboard_screenshots.js
│   ├── check_env_keys.py
│   ├── cleanup_fvg_duplicates.py
│   ├── compile_alphas_to_catalog.py
│   ├── download_timesfm_weights.py
│   ├── evaluate_gate_filter_pnl.py
│   ├── fast_pytest.py
│   ├── generate_ast_docs.py
│   ├── generate_benchmark_leaderboard.py
│   ├── generate_design_tokens.py
│   ├── generate_model_quadrant.py
│   ├── generate_openapi_types.py
│   ├── heal_kill_switch_state.py
│   ├── migrate_runtime_home.py
│   ├── migrate_sqlite_to_canonical.py
│   ├── repair_price_ohlcv.py
│   ├── replay_llm_analysis.py
│   ├── report_execution_funnel.py
│   ├── reset_paper_trades.py
│   ├── run_tests.bat
│   ├── run_tests.sh
│   ├── test_m15_playbooks.py
│   ├── test_strict_edge.py
│   ├── timesfm_sidecar.py
│   ├── update_economic_calendar.py
│   ├── ux_audit_baseline_scan.py
│   ├── weekly_evaluation.py
│   └── wsl_zygote_pytest.py
│   ├── docker-compose.vps.yml
│   ├── Dockerfile.mt5-wine
│   ├── entrypoint_mt5.sh
│   ├── install_vps.bat
│   ├── install_vps.ps1
│   ├── install_vps.sh
│   ├── monika.service
│   └── vps_deployment_guide.md
│   ├── adr/
│   │   ├── ADR-001-clean-architecture-layer-boundaries.md
│   │   ├── ADR-002-mechanical-fortress-and-riskgate-invariants.md
│   │   ├── ADR-003-independent-guardian-watchdog-process.md
│   │   ├── ADR-004-canonical-sqlite-and-state-directory.md
│   │   └── ADR-005-unified-api-v1-and-openapi-contract-sync.md
│   ├── architecture/
│   │   ├── ENGINEERING_STANDARDS.md
│   │   └── OVERVIEW.md
│   ├── audits/
│   │   ├── FASE_10_AUDIT_REPORT.md
│   │   ├── FASE_1_AUDIT_REPORT.md
│   │   ├── FASE_2_AUDIT_REPORT.md
│   │   ├── FASE_3_AUDIT_REPORT.md
│   │   ├── FASE_4_AUDIT_REPORT.md
│   │   ├── FASE_5_AUDIT_REPORT.md
│   │   ├── FASE_6_AUDIT_REPORT.md
│   │   ├── FASE_7_AUDIT_REPORT.md
│   │   ├── FASE_8_AUDIT_REPORT.md
│   │   ├── FASE_9_AUDIT_REPORT.md
│   │   ├── MASTER_REMEDIATION_ROADMAP.md
│   │   └── monika_chat_agent_500_audit_report.md
│   ├── designs/
│   │   ├── ai_analysis_accuracy_pipeline.md
│   │   ├── ai_llm_edge_and_intraday_intelligence.md
│   │   ├── antigravity_acp_multi_profile_architecture.md
│   │   ├── antigravity_bridge_acp_hardening.md
│   │   ├── autonomous_runtime_and_orchestrator_hardening.md
│   │   ├── cognitive_chat_unified_architecture.md
│   │   ├── comprehensive_harness_enhancement_spec.md
│   │   ├── database_architecture_modernization.md
│   │   ├── decision_intent_routing_and_pg_savepoint.md
│   │   ├── decision_model_holistic_optimization.md
│   │   ├── decision_model_v2_architecture.md
│   │   ├── ea_auto_compile_sync_and_restart.md
│   │   ├── edge_optimization_and_fortress_parity.md
│   │   ├── gemini_decision_and_cloud_antigravity.md
│   │   ├── gemini_decision_qps_burst_hardening.md
│   │   ├── hitl_lifecycle_mt5_read_and_pnl_integrity.md
│   │   ├── hybrid_8asset_profile_b_and_parallel_acp.md
│   │   ├── hybrid_profitability_architecture.md
│   │   ├── hyper_fortress_9_architecture.md
│   │   ├── intelligence_and_cognitive_graph_hardening.md
│   │   ├── llm_reliability_and_timeout_hardening.md
│   │   ├── macro_regime_archetype_council.md
│   │   ├── main_pipeline_edge_optimization_v2.md
│   │   ├── mission_runner_and_custom_indicators.md
│   │   ├── modular_refactor_of_god_modules.md
│   │   ├── monika_autonomous_agent_harness_evolution.md
│   │   ├── monika_performance_and_architecture_hardening.md
│   │   ├── monika_sota_unified_harness_architecture.md
│   │   ├── monika_ultra_lightweight_stability_spec.md
│   │   ├── monika_unified_general_and_trading_harness.md
│   │   ├── multi_asset_quant_profiles.md
│   │   ├── native_windows_android_1click_and_single_owner_auth.md
│   │   ├── nextgen_agent_harness_architecture.md
│   │   ├── opencode_v2_dual_transport_overhaul.md
│   │   ├── p5_diagnosis_debate_calibration_mt5_fortress.md
│   │   ├── p6_triggers_platform_guide_benchmark_prd.md
│   │   ├── phase1_core_architecture_hardening.md
│   │   ├── phase2_domain_fortress_remediation.md
│   │   ├── polars_adoption_architecture.md
│   │   ├── README.md
│   │   ├── risk_gate_and_execution_fortress_hardening.md
│   │   ├── runtime_performance_and_stability_architecture.md
│   │   ├── runtime_storage_separation.md
│   │   ├── rust_acceleration_roadmap_v2.md
│   │   ├── rust_core_native_migration.md
│   │   ├── scraper_engine_ultra_lightweight_architecture.md
│   │   ├── settings_ux_overhaul.md
│   │   ├── SITEMAP.md
│   │   ├── subscription_providers_overhaul.md
│   │   ├── ui_ux_overhaul_v6.md
│   │   └── unified_dynamic_model_catalog.md
│   ├── images/
│   │   ├── dashboard/
│   │   │   ├── 01_tui_overview_dark.svg
│   │   │   ├── 01_tui_overview_light.svg
│   │   │   ├── 02_tui_analysis_dark.svg
│   │   │   ├── 02_tui_analysis_light.svg
│   │   │   ├── 03_tui_signals_dark.svg
│   │   │   ├── 03_tui_signals_light.svg
│   │   │   ├── 04_tui_risk_dark.svg
│   │   │   ├── 04_tui_risk_light.svg
│   │   │   ├── 05_tui_performance_dark.svg
│   │   │   ├── 05_tui_performance_light.svg
│   │   │   ├── 06_tui_market_dark.svg
│   │   │   ├── 06_tui_market_light.svg
│   │   │   ├── 07_tui_plugins_dark.svg
│   │   │   ├── 07_tui_plugins_light.svg
│   │   │   ├── 08_tui_benchmark_dark.svg
│   │   │   ├── 08_tui_benchmark_light.svg
│   │   │   ├── 09_tui_chat_dark.svg
│   │   │   ├── 09_tui_chat_light.svg
│   │   │   ├── 10_tui_modal_kill_dark.svg
│   │   │   └── 10_tui_modal_kill_light.svg
│   │   └── 10_terminal_ui_tui.svg
│   ├── plans/
│   │   └── monika_chat_agent_500_implementation_plan.md
│   ├── quality/
│   │   ├── baseline.json
│   │   ├── function_loc_ratchet.json
│   │   └── monika_chat_agent_test_matrix_500.md
│   ├── ux-audit/
│   │   ├── evidence/
│   │   │   ├── collect_evidence.py
│   │   │   ├── g1-tokens-and-forbidden-effects.txt
│   │   │   ├── g11-tui-audit.txt
│   │   │   ├── g2-contrast-scan.txt
│   │   │   ├── g3-type-floor-scan.txt
│   │   │   └── g4-target-and-controls-scan.txt
│   │   ├── iterations/
│   │   │   ├── 01/
│   │   │   │   └── summary.md
│   │   │   ├── 02/
│   │   │   │   └── summary.md
│   │   │   ├── 03/
│   │   │   │   └── summary.md
│   │   │   └── 04/
│   │   │       └── summary.md
│   │   ├── surfaces/
│   │   │   ├── TUI-DASH-OVERVIEW.md
│   │   │   ├── WEB-DLG-DOSSIER.md
│   │   │   ├── WEB-SHELL-HEADER.md
│   │   │   ├── WEB-SHELL-STATUSBAR.md
│   │   │   ├── WEB-TRD-OVERVIEW.md
│   │   │   ├── WEB-TRD-POSITIONS.md
│   │   │   └── WEB-TRD-SIGNALS.md
│   │   ├── AUDIT.md
│   │   ├── COVERAGE.md
│   │   ├── DECISIONS.md
│   │   ├── FINDINGS.md
│   │   ├── PLAN.md
│   │   ├── STATE.md
│   │   ├── SURFACES.md
│   │   └── SYSTEM-MAP.md
│   ├── ROADMAP_SRC_MONIKA.md
│   └── SETUP_GUIDE.md
│   ├── universes/
│   │   └── us_equities_303.json
│   ├── google_credentials.json.example
│   ├── historical_macro_milestones.json
│   ├── MACRO_REALITY.md
│   ├── models.seed.yaml
│   ├── plugin_catalog.yaml
│   ├── settings.example.yaml
│   ├── strategy_evidence_seed.json
│   ├── TRADING_SOUL.md
│   └── workspace_presets.json
├── alembic.ini
├── CHANGELOG.md
├── CODE_OF_CONDUCT.md
├── CONTRIBUTING.md
├── DESIGN.md
├── docker-compose.yml
├── Dockerfile
├── INDEX.md
├── LICENSE
├── Makefile
├── monika.bat
├── PRD.md
├── pyproject.toml
├── pyrightconfig.json
├── pytest.ini
├── README.md
├── requirements-dev.txt
├── requirements-timesfm.txt
├── requirements.txt
├── SECURITY.md
├── skills-lock.json
├── start_monika.bat
├── start_monika.sh
├── STRUCTURE.md
```

**Total Tracked Directories**: 469 | **Total Tracked Files**: 4528
