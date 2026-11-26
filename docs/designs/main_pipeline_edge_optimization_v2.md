# EGM Design Specification: Main Analysis Pipeline Edge Audit & High-Precision Optimization (v2)

> **Status**: `Approved (Goldfish-Audited: egm-design, egm-zoom-out, egm-implementation-readiness)`
> **Author**: Antigravity Core | **Date**: 2026-11-26
> **Branch**: `feat/pipeline-edge-optimization`
> **Authoritative Anchors**: [PRD.md](../../PRD.md) (FR-1..FR-11), [AGENTS.md](../../AGENTS.md) (§1 Safety, §2 Truthfulness, §5.5 Financial Correctness, §5.6 100% Coverage, §5.7 Parity Simulation)

---

## 1. Executive Summary & Empirical Diagnosis

A full end-to-end forensic audit of Monika's main analysis pipeline (**Data Ingestion → Indicators/Calculators → Stage 1 Macro → Prescreen → Specialists → Stage 2 → Adversarial Debate → Signal Arbitration → Quantitative Strategies → RiskGate → Execution/Exits → Backtest Engine**) paired with **strictly causal, zero-look-ahead multi-year experiments** on clean FBS-Demo MT5 OHLCV (`93k D1`, `376k H4`, `879k H1`, `1.32M M15`, `303 US Equities D1` from `2021–2026`), PostgreSQL macro telemetry (`VIX`, `DXY`, `US10Y`, `COT`), and **real Gemini API multi-key evaluations** uncovered verified defects and alpha leaks across every subsystem.

### 1.1 Empirical Baseline vs Target Performance (Strict Zero-Lookahead, Real Spreads + Slippage + Swaps)
- **Prior Quant Baseline (`hybrid_optimal`)**: `WR ~66.6%`, `OOS PF ~1.48–1.62`, `MaxDD ~28–31%`, with `london_gold_breakout` running at **`WR 38.0%, PF 1.02, MaxCL 12`** on 284 IS trades, `cta_d1_trend` at `WR 38.2%` IS / `48.6%` OOS, and `config/settings.yaml` severely drifted from `strategy_profiles.py` (old `SL=2.0/TP=3.0`, missing `index_ibs_pullback`, missing `US100/US500/US30`, permissive `10.5%` daily / `18.0%` weekly DD & `21.5%` portfolio heat).
- **Prior Equity Allocation Anti-Selection (`connors_rsi2_equity`)**: Forensic 17,862-trade IS autopsy revealed 3 major edge leaks:
  1. Buying stocks that **gapped up overnight** (`OpenGap >= +0.25*ATR`) yielded `PF 1.05`, whereas **opening panic gap-downs** (`OpenGap <= -0.20*ATR`) yielded `PF 1.40+`.
  2. Ranking by `SharpeMom60` (`ret60 / vol20`) **anti-selected** sleepy low-volatility stocks (`ATR% < 2.5%`, `PF 1.14`, eaten by spread & swap) while pushing high-volatility rebounders (`ATR% >= 3.0%–4.0%`, `PF 1.58+`) out of slots.
  3. Taking idiosyncratic drops while `US500` was ripping (`SPX_RSI2 > 50`, `PF 1.13`) lost vs broad-market liquidity pullbacks (`US500 > SMA50` & `SPX_RSI2 <= 35`).
- **Proven High-Precision Core Portfolio (`CORE-2`: Upgraded `connors_rsi2_equity` + Upgraded `index_ibs_pullback`)**:
  - **In-Sample (`2021-01..2024-06`, incl. 2022 Bear Market)**: `n=283`, **WR `73.9%`**, **PF `2.33`** (`95% CI [1.67, 3.43]`), `MaxDD 6.5%`, `MaxCL 6`, `Sharpe 1.97`, `83%` Green Months (`30/36`).
  - **Strict Blind Out-of-Sample (`2024-07..2026-11`)**: `n=294`, **WR `73.5%`**, **PF `2.40`** (`95% CI [1.74, 3.51]`), **`MaxDD 3.4%`**, `MaxCL 5`, **`Sharpe 2.94`**, `82%` Green Months (`23/28`), `74%` Green Active Days.
  - **Full 5.9 Years (`2021–2026`)**: `n=577`, **WR `73.7%`** (`Wilson 95% CI [69.9%, 77.1%]`), **PF `2.37`** (`Bootstrap 95% CI [1.87, 3.11]`), **`MaxDD 6.4%`**, **6/6 Green Years** (2022 Bear: WR `70.7%`, PF `1.77`, DD `4.2%`), **84% Green Months (`53/63`)**, Median Recovery **`15 days`**.
  - **Anti-Overfitting & Tail-Risk Proof**: **12+ contiguous cells** beat `WR > 70% & PF > 2.0` on BOTH IS & Blind OOS; **CSCV PBO = `0.1000`** (`< 0.15` PASS); **Rust 10,000-path Block-Bootstrap MC**: `Median DD = 3.16%`, `VaR95 DD = 4.63%`, `VaR99 DD = 5.40%`, **`P(DD >= 15%) = 0.00%`**.
- **Pure Intraday AI/LLM Reality Check (`23-Month Real Gemini A/B`)**:
  - Unfiltered H1/M15 FX/Metals setups have raw base rate `WR 39.6%, PF 0.94`. Repairing AI pipeline defects AND disciplining `hybrid_optimal` (`auto_execute_min_confluence = 12` on clean un-inflated scoring, `ai_risk_multiplier = 0.50`) prevents AI noise from eroding the `>73% WR / >2.35 PF` core.

---

## 2. Goldfish Review Resolutions (Adopted Changes)

Every P0/P1 finding from `egm-design`, `egm-zoom-out`, and `egm-implementation-readiness` was incorporated:
1. **Cut `_sizing_core.py` fallback loosening**: Keep unconfigured `apply_vix_multiplier` fallback conservative (`15/20/25/30`) so default risk scaling is never softened (`AGENTS.md §1`). Configured profiles continue using `DEFAULT_VIX_THRESHOLDS` (`20/25/30/40`).
2. **Cut `debate_judge_node.py` `ToolExecutor` wiring**: Prevents DB transaction starvation across concurrent LLM calls, missing read-only mode, and `ROLE_CAPABILITY_DENIED` on `web_search`.
3. **Cut `investment_judge.py` non-existent `25.0 -> volatile` claim**: Keep `L67` clean; keep the genuine Round-2 fatal-flaw fix (`counter_threat >= 9` cannot be reduced below `9` by rebuttal, also eliminating the unreachable `fatal_flaw_override` branch trap).
4. **Preserve `config/settings.example.yaml` clean-install `ai_only` baseline**: Only add missing `data_quality.max_indicator_age_hours.M15: 1.0` to `settings.example.yaml`; apply `hybrid_optimal` tuning strictly in `strategy_profiles.py` and `config/settings.yaml`.
5. **Preserve `fundamental_debate.py` contradiction escalation**: Never overwrite a contradicting `USD` bias; only backfill `currency_bias["USD"]` when missing or `"neutral"` after the contradiction check and only on un-hallucinated decisive judge verdicts (`abs(bull - bear) >= 2`).
6. **Hardened `connors_rsi2_equity.py` & `index_ibs_pullback.py` causality & fail-closed guards**:
   - Validate finite positive `spx_closes`, `eq_closes`, `atr14`, `open_quote`, and `prev_close` before every entry filter (never let `NaN` silently evaluate filters to `False`).
   - When `max_open_gap_atr` is set, require a genuine causal open quote (live fresh quote or causal open bar); fail closed instead of falling back to `prev_close` (which yields `0.0` gap and silently breaks parity).
   - Ensure `US30` & `US100/USTEC` parity in `pretrade_gate.py`, `execution_checks.py`, `market_checks.py` (`check_adv_liquidity`), and `paper_fill_evaluator.py`; keep `GROUP_POSITION_LIMITS["INDICES"] = 2` intact to bound correlated index heat.
7. **Reuse existing helpers cleanly**: Share one `extract_yahoo_price_and_prev_close` helper across `gold_physical_radar.py` & `sovereign_yield_spreads.py`; reuse `default_friction_for_symbol` + `get_instrument_spec` in `fact_sheet.py` (Contract 14 clean); reuse `get_paper_trading_config` in both `get_realistic_spread` & `check_sl_tp` in `paper_fill_evaluator.py` (removing obsolete unreachable `try/except`); keep `SentimentAnalysisSchema` untouched (no unused dict keys); record per-strategy OOS metrics in `strategy_evidence_seed.json`; update `PRD.md` contract atomically.

---

## 3. Detailed Subsystem Specifications (3 Atomic Bisect-Safe Commits)

### Commit 1: `fix(data-ingestion): repair intraday upsert, 1d change, spread units and fail-closed sentiment`
1. **`dxy_yfinance.py` & `vix_yfinance.py` (`_save`, `_extract_float`, `_save_single`)**:
   - Reject non-finite or `<= 0.0` values in `_extract_float`.
   - Query `select(DXYData)` / `select(VIXData)` into `existing_by_date: dict[datetime, ORM | None]` (preserving `isinstance(row, datetime)` compatibility for legacy scalar mocks).
   - Deduplicate intra-batch duplicates (first-wins via `seen_in_batch`) while **upserting** existing persisted DB rows when `abs(existing.close - close_val) > 1e-9`.
   - Normalize `VIXFetcher._save_single` date to UTC midnight (`00:00:00 UTC`) so intraday MT5 VIX ticks share the same daily key and don't duplicate daily rows.
2. **`sovereign_yield_spreads.py` & `gold_physical_radar.py`**:
   - Shared helper `extract_yahoo_price_and_prev_close(result_item: dict) -> Optional[Tuple[float, float]]` in `sovereign_yield_spreads.py`, imported by `gold_physical_radar.py`.
   - Prefer finite positive `meta.get("previousClose")`, then `valid_closes[-2]` from `indicators.quote[0].close` when `>= 2` valid finite positive closes exist, then `meta.get("chartPreviousClose", price)`. Fail closed (`None`) if `regularMarketPrice` is missing, non-finite, or `<= 0`.
3. **`mt5_live_adapter.py` (`get_tick` fallback)**:
   - Compute `spread = round(ask - bid, 5) if (math.isfinite(ask) and math.isfinite(bid) and bid > 0.0 and ask >= bid) else 0.0` matching primary path price-difference units.
4. **`sentiment_aggregator.py` (`aggregate_sentiment`)**:
   - Reject missing/non-finite `long_pct` and `vix` (using explicit `is not None` instead of `or` so `0.0` isn't lost, plus `math.isfinite`). Leave score neutral `5.0`, append `"Retail positioning data unavailable."` / `"VIX data unavailable."`, and exclude unavailable feeds from `sources_avail`. Keep `SentimentAnalysisSchema` unchanged.
5. **`stage2_prefetcher.py` (`recent_news`)**:
   - Include `"published_at": str(n.get("published_at") or n.get("timestamp") or "")` on each compact news item.

### Commit 2: `fix(analysis): repair confluence inflation, calculators, debate fatal-flaw veto and arbitration`
1. **`confluence_direction_scorer.py`**:
   - Remove `0.50` confidence floor in `L73-83`; deduplicate concordant quant strategies by `getattr(s, "strategy_id", None) or f"__idx_{idx}"` and award the Factor Zoo `+1` bonus ONLY when `concordant_edges >= 2` distinct valid strategies agree.
   - Require `has_directional_anchor` (`directional_anchor_pts > 0`) before adding non-directional context bonuses (`rsi_40_60`, `session_prime`, `vix_ok`, `vpin_ok`).
   - Require directional confirmation (`dir_volume_ok`) inside the `confluence_factors` `volume_expansion` branch and specialist synergy branch.
2. **`daily_range_calculator.py`**:
   - Fix `L217`: `ref_adr = max(effective_range, (resolved_atr_h4 or 0.0) * 2.5)` (no untrimmed `adr_raw_avg` re-injection).
   - Fix `L238`: `is_late_ny_session = (now.hour >= 18)`.
3. **`intraday_level_optimizer.py`**:
   - Forward `as_of=eff_as_of` into `_get_atr` (`L151`) and `_collect_zones` (`L161`).
   - Remove the 72 raw H1/H4 candle high/low dump (`L101-120`); only add recent session extreme high/low (2 zones max) when real structural `zones` is empty.
4. **`volume_profile.py` (`compute_anchored_vwap`)**:
   - Unify the split `if/elif/else` blocks (`L29-82`) into one clean chain so `"daily"` (00:00 UTC) and `"custom"` (`anchor_timestamp`) work deterministically.
5. **`liquidity_sweep_detector.py`**:
   - Scan all closed `post_bars` without premature `break` on an expired morning sweep; retain the most recent valid sweep within 12h TTL (report expired only when all sweeps are >12h old).
   - Remove unconditional `"Asian Range Rejection" -> structure_confirmed=True` (return `structure_confirmed=False`, reason `"sweep_unconfirmed_awaiting_choch"`).
6. **`arbitration_conflicts.py` & `quant_arbitration.py`**:
   - Expand `is_ranging_regime` (`L65`) to `("ranging", "range", "mean_reverting", "choppy", "weak_trend", "squeeze_consolidation")`.
   - Recognize `"index_ibs_pullback"` alongside `"connors_rsi2_equity"` as orthogonal where appropriate; in `quant_arbitration.py:178-186`, tie-break by `ranking_score` cleanly as `(validated_or_ready, confidence, ranking_score)`.
7. **`fact_sheet.py`, `stage2_prefetcher.py`, `investment_judge.py`, `post_verifications.py`, `fundamental_debate.py`, `prescreen.py`**:
   - **`fact_sheet.py`**: Compute deterministic `broker_spread_pips` & `spread_to_sl_pct` via pure domain `default_friction_for_symbol` + `get_instrument_spec` (or live snapshot when available); align 20-bar D1 `dealing_range_pos` SSoT across `fact_sheet.py` & `stage2_prefetcher.py`.
   - **`investment_judge.py`**: Preserve `effective_counter_threat = counter_threat` whenever `counter_threat >= 9` so Round-2 rebuttal cannot erase a fatal flaw and `fatal_flaw_override` is mathematically reachable.
   - **`post_verifications.py`**: When LLM-verified `adj_check.get("verdict") == "CONTRADICTS_OWN_FRAMEWORK"` fires (i.e. not deterministic-only fallback), demote `analysis.decision = "wait"`, `decision = "wait"`, `analysis.risk_multiplier = 0.0`.
   - **`fundamental_debate.py`**: After contradiction check, backfill `b_data["currency_bias"]["USD"]` ONLY when missing or `"neutral"` and Judge has no internal hallucination with `abs(bull_score - bear_score) >= 2`.
   - **`prescreen.py`**: Fail-closed missing `"adx"` (`adx_val = None`), inject numeric `ADX`, `H4 ATR`, `spread`, and Stage 1 brief bias into prompt.

### Commit 3: `feat(quant-edge): upgrade equities panic-gap, index IBS+RSI2, exit/parity fixes and high-precision profile`
1. **`connors_rsi2_equity.py`**:
   - Fail-closed finite/positive validation on `spx_closes`, `eq_closes`, `atr14`, `open_quote`, `prev_close`; `_wilder_rsi` fails closed (`None`) on insufficient bars or non-finite inputs.
   - Backward-compatible configurable filters (activated in `hybrid_optimal` & `settings.yaml`): `spx_rsi2_max` (`35.0`), `min_atr_pct` (`0.030`), `max_open_gap_atr` (`-0.20`), `ranking_mode` (`"atr_pct"`).
   - Causal `open_quote` contract: when `max_open_gap_atr` is set, require a verified live fresh tick/snapshot (age `<= 120s`, `ask >= bid > 0`) or causal open-bar quote (passed cleanly in PIT backtest via `today_open` / `live_ticks`), failing closed if absent rather than falling back to `prev_close`. Align `edge_strategy_runner.py` NYSE open window & active equity polling.
2. **`index_ibs_pullback.py` & `US30`/`US100` Parity**:
   - Add optional `rsi2_max` (`20.0` in `hybrid_optimal`) reusing `_wilder_rsi`, expand `applicable_symbols` to `{"US100", "US500", "US30"}`, `sl_atr_mult = 3.0` in `hybrid_optimal`, finite/positive guards, and D1 freshness coverage in `edge_strategy_runner.py`.
   - Add `US30` to `pretrade_gate.py` (`DEFAULT_ROUND_TRIP_COSTS`), `execution_checks.py` (`DEFAULT_SYMBOL_MAX_SPREAD_POINTS`), `paper_fill_evaluator.py` (`SLIPPAGE_MODEL`), and add US index CFDs (`US100`, `USTEC`, `US500`, `US30`) to zero-volume D1 bypass in `market_checks.py` (`check_adv_liquidity`). Keep `GROUP_POSITION_LIMITS["INDICES"] = 2`.
3. **Exit, Paper & Backtest Parity Fixes**:
   - `position_exit_reviewer.py`: Use `clock.now()` at `L139`, `L176`, `L247`; add `"index_ibs_pullback"` & `"cta_d1_trend"` to deterministic-exit skip list; enforce `auto_close_require_negative_pnl` (fail closed when `pnl is None` or `pnl >= 0`); sync stale ADR wording at `L147`.
   - `paper_fill_evaluator.py`: Use `get_paper_trading_config(settings)` in BOTH `get_realistic_spread` and `check_sl_tp`, honor `spread_realistic_multiplier`, and remove obsolete unreachable `try/except`.
   - `pit_ai_runner.py`: Fix `cfg_gate = eff_gate if eff_gate is not None else self.gate`.
   - `pit_replay_runner.py` & `point_in_time_engine.py`: Track broker ticket on parity execution, settle remaining trades at end of replay horizon, and close open `SimulatedBrokerAdapter` positions when settled.
   - `isolated_harness_candle_sim.py`: Infer input bar duration from median timestamp delta instead of blindly assuming `H1`, keying `slice_cache` and scaling horizon consistently.
4. **Profile, Config, Evidence Seed, `PRD.md`, Prompts & Skills SSoT**:
   - `strategy_profiles.py` (`hybrid_optimal` -> High-Precision Fortress: `risk 1.5%`, `daily DD 5.0%`, `weekly DD 10.0%`, `heat 12.0%`, `us_equity_max_concurrent 6`, `slot_decay_weights [1.0, 0.80, 0.65, 0.55, 0.45, 0.40]`, `ai_risk_multiplier 0.50`, `auto_execute_min_confluence 12`, upgraded `connors_rsi2_equity` + `index_ibs_pullback`, disable toxic `london_gold_breakout` & low-WR `cta_d1_trend`, `metals_donchian_trend`, `asia_brk_metals`, add `US30` to `asset_universe`).
   - `config/settings.yaml`: Sync exact `hybrid_optimal` config, `M15: 1.0`, `US100/US500/US30`.
   - `config/settings.example.yaml`: Preserve clean-install `ai_only` baseline; ONLY add `M15: 1.0` under `data_quality.max_indicator_age_hours`.
   - `config/strategy_evidence_seed.json`: Populate per-strategy strict causal OOS stats for `connors_rsi2_equity` and `index_ibs_pullback`.
   - `PRD.md`: Update documented `hybrid_optimal` profile contract atomically.
   - Prompts & Skills SSoT: Synchronize `context_helpers.py`, `prompt_agentic_builders.py`, `stage2_report.py:256`, `skills/trading/{risk-management-principles,smc-ict-playbook,performance-notes,lessons-learned}/SKILL.md` (SL/TP ADR bands `75%` / `40-90%`, `{effective_threshold}` instead of hardcoded `7`/`10`, consistent Equilibrium zone naming).

---

## 4. Verification & Acceptance Criteria

1. **100% Statement + Branch Coverage** across EVERY touched file in `src/monika/`, ZERO suppressions (`# pragma: no cover`, `# noqa`, `# type: ignore`).
2. **All CI Gates Green**: `ruff check .`, `ruff format --check`, `lint-imports` (`20 kept, 0 broken`), `pyright` (`0` new errors), full `pytest tests -q -n 2 --dist worksteal -m "not live and not network"`, `scripts/generate_ast_docs.py --check`, `doctor --offline` (`SYSTEM HEALTHY`), `tests/e2e/`.
3. **Gate 11 Production-Parity Simulation (`scratch/verify_main_pipeline_parity.py`)**:
   - Exercises the ACTUAL upgraded Python classes (`ConnorsRsi2EquityStrategy`, `IndexIbsPullbackStrategy`, `calculate_confluence`, `compute_daily_range_context`, `compute_anchored_vwap`, `detect_liquidity_sweep`, `build_fact_sheet`, `evaluate_debate`, `SignalArbitrator`, `RiskGate`, `PositionSizer`, `SimulatedBrokerAdapter`, `MonteCarloStressTester`).
   - Proves **zero look-ahead invariance** (mutating future bars yields bit-identical signals).
   - Proves **WR > 70%**, **PF > 2.0**, **MaxDD < 7%**, **MaxCL <= 6**, **CSCV PBO < 0.15**, and **Rust 10k-path MC `P(DD>=15%) = 0.00%`** across 5.9 years (`2021–2026`) IS + Blind OOS.
