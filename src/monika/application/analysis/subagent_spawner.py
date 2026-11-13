"""
Dynamic Subagent Spawner Pool (Autonomous High-Concurrency Architecture).

Orchestrates ad-hoc, task-specific child subagents with:
- Isolated context sandboxes (zero context pollution from parent or sibling workers)
- Specialized, domain-filtered toolsets
- Strict execution timeouts (asyncio.wait_for)
- Distillation token contract enforcement
- Dynamic query decomposition into targeted research specialists
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set

from monika.infrastructure.llm.prompt_compressor import estimate_tokens, truncate_to_budget
from monika.infrastructure.providers.llm_factory import get_client_for_task

logger = logging.getLogger("TradingAgent.SubagentSpawner")


@dataclass
class SubagentSpec:
    """Specification for an ad-hoc subagent worker."""

    worker_id: str
    role: str
    system_prompt: str
    query: str
    tools: List[Dict[str, Any]] = field(default_factory=list)
    task_role: str = "deep_research"
    timeout_seconds: float = 360.0
    max_distilled_tokens: int = 1500
    tool_executor: Optional[Any] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    spawn_depth: int = 0
    can_spawn: bool = True


@dataclass
class SubagentResult:
    """Standardized result returned by a SubagentWorker."""

    worker_id: str
    role: str
    success: bool
    content: str
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls_made: int = 0
    elapsed_seconds: float = 0.0
    cost_usd: float = 0.0
    error: Optional[str] = None
    raw_result: Optional[Dict[str, Any]] = None


class SubagentWorker:
    """
    Dedicated worker executing a single specialized subtask in an isolated sandbox.
    Prevents context bleeding and enforces strict token & timeout boundaries.
    """

    def __init__(
        self,
        spec: SubagentSpec,
        client: Optional[Any] = None,
        settings: Optional[dict] = None,
    ):
        self.spec = spec
        self.settings = settings or {}
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            return get_client_for_task(self.spec.task_role, self.settings)
        except Exception as e:
            logger.warning(
                f"SubagentWorker [{self.spec.worker_id}]: Failed resolving client for role "
                f"'{self.spec.task_role}': {e}. Falling back to default deep_research."
            )
            try:
                return get_client_for_task("deep_research", self.settings)
            except Exception:
                return None

    async def run(self) -> SubagentResult:
        """
        Executes the subagent task within an isolated context sandbox and strict timeout.
        """
        start_t = time.monotonic()
        client = self._get_client()

        if not client:
            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=False,
                content="",
                elapsed_seconds=0.0,
                error=f"No LLM client available for task role '{self.spec.task_role}'",
            )

        logger.info(
            f"SubagentWorker [{self.spec.worker_id} - {self.spec.role}] starting. "
            f"Tools: {len(self.spec.tools)}, Timeout: {self.spec.timeout_seconds}s"
        )

        try:
            # Isolated context execution: empty conversation history
            # Ensures zero context pollution
            async def _execute():
                if hasattr(client, "run_chat_loop"):
                    return await client.run_chat_loop(
                        system_prompt=self.spec.system_prompt,
                        conversation_history=[],
                        new_user_message=self.spec.query,
                        tools=self.spec.tools,
                        tool_executor=self.spec.tool_executor,
                    )
                elif hasattr(client, "generate_content"):
                    return await client.generate_content(
                        system_prompt=self.spec.system_prompt,
                        user_message=self.spec.query,
                        tools=self.spec.tools,
                    )
                else:
                    raw_text = await client.generate(prompt=f"{self.spec.system_prompt}\n\n{self.spec.query}")
                    return {"reply": raw_text}

            # Enforce execution timeout with reasoning-aware loose headroom
            effective_timeout = float(self.spec.timeout_seconds)
            if effective_timeout >= 10.0:
                thinking_lvl = getattr(client, "thinking_level", None)
                thinking_budget = getattr(client, "thinking_budget", None)
                caps = getattr(client, "capabilities", None)
                supports_native_thinking = getattr(caps, "supports_native_thinking", False)
                if (
                    (thinking_lvl and str(thinking_lvl).lower() not in ("none", "off", ""))
                    or (thinking_budget and thinking_budget > 0)
                    or supports_native_thinking
                ):
                    effective_timeout = max(effective_timeout, 600.0)
                else:
                    effective_timeout = max(effective_timeout, 360.0)

            raw_res = await asyncio.wait_for(
                _execute(),
                timeout=effective_timeout,
            )

            elapsed = time.monotonic() - start_t

            # Extract content and token metadata
            if isinstance(raw_res, dict):
                content = raw_res.get("reply") or raw_res.get("content") or ""
                in_tok = raw_res.get("input_tokens", 0)
                out_tok = raw_res.get("output_tokens", 0)
                tool_calls = raw_res.get("tool_calls_made", 0)
            else:
                content = str(raw_res)
                in_tok = estimate_tokens(self.spec.system_prompt + self.spec.query)
                out_tok = estimate_tokens(content)
                tool_calls = 0

            # Provider-level failures must never be reported as successful delegation.
            failure_reason: Optional[str] = None
            if isinstance(raw_res, dict):
                status = str(raw_res.get("status", "")).strip().lower()
                if raw_res.get("success") is False or raw_res.get("ok") is False:
                    failure_reason = str(raw_res.get("error") or status or "provider reported failure")
                elif raw_res.get("error"):
                    failure_reason = str(raw_res["error"])
                elif status in {"failed", "error", "rejected", "timeout"}:
                    failure_reason = status
            if failure_reason is None and not str(content).strip():
                failure_reason = "empty response"

            if failure_reason is not None:
                return SubagentResult(
                    worker_id=self.spec.worker_id,
                    role=self.spec.role,
                    success=False,
                    content=content,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    tool_calls_made=tool_calls,
                    elapsed_seconds=round(elapsed, 2),
                    error=failure_reason,
                    raw_result=raw_res if isinstance(raw_res, dict) else {"reply": content},
                )

            # Distillation contract enforcement
            content_tok = estimate_tokens(content)
            if content_tok > self.spec.max_distilled_tokens:
                logger.info(
                    f"SubagentWorker [{self.spec.worker_id}] output ({content_tok} tok) "
                    f"exceeded contract ({self.spec.max_distilled_tokens} tok). Distilling."
                )
                content = truncate_to_budget(content, max_tokens=self.spec.max_distilled_tokens)

            from monika.application.agent.harness.anti_slop_gate import AntiSlopQualityGate

            content = AntiSlopQualityGate.sanitize_surface_slop(content)

            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=True,
                content=content,
                input_tokens=in_tok,
                output_tokens=out_tok,
                tool_calls_made=tool_calls,
                elapsed_seconds=round(elapsed, 2),
                raw_result=raw_res if isinstance(raw_res, dict) else {"reply": content},
            )

        except asyncio.TimeoutError:
            elapsed = time.monotonic() - start_t
            logger.warning(
                f"SubagentWorker [{self.spec.worker_id} - {self.spec.role}] "
                f"TIMED OUT after {self.spec.timeout_seconds}s"
            )
            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=False,
                content=f"[Timeout] Analysis by {self.spec.role} exceeded execution timeout ({self.spec.timeout_seconds}s).",
                elapsed_seconds=round(elapsed, 2),
                error=f"Timeout after {self.spec.timeout_seconds}s",
            )
        except Exception as e:
            elapsed = time.monotonic() - start_t
            logger.error(
                f"SubagentWorker [{self.spec.worker_id} - {self.spec.role}] execution failed: {e}",
                exc_info=True,
            )
            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=False,
                content=f"[Error] Analysis by {self.spec.role} encountered an error: {e}",
                elapsed_seconds=round(elapsed, 2),
                error=str(e),
            )


class DynamicSubagentPool:
    """
    Dynamic Subagent Pool.
    Manages pool lifecycle, parallel execution, semaphore throttling,
    and intelligent query decomposition.
    """

    def __init__(
        self,
        settings: Optional[dict] = None,
        max_concurrency: int = 4,
        default_timeout: float = 360.0,
        max_spawn_depth: int = 3,
        max_cost_usd: Optional[float] = None,
    ):
        self.settings = settings or {}
        self.max_concurrency = max_concurrency
        self.default_timeout = default_timeout
        self.max_spawn_depth = max_spawn_depth
        self.max_cost_usd = max_cost_usd
        self._total_cost_usd: float = 0.0
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._depth_semaphores: Dict[int, asyncio.Semaphore] = {}

    def _get_depth_semaphore(self, depth: int) -> asyncio.Semaphore:
        sem = self._depth_semaphores.get(depth)
        if sem is None:
            sem = asyncio.Semaphore(self.max_concurrency)
            self._depth_semaphores[depth] = sem
        return sem

    async def spawn_worker(
        self,
        spec: SubagentSpec,
        client: Optional[Any] = None,
        progress_callback: Optional[Callable[[str], Any]] = None,
    ) -> SubagentResult:
        """Runs a single worker within per-depth semaphore throttling, depth control, and USD ceiling."""
        if self.max_cost_usd is not None and self.max_cost_usd > 0 and self._total_cost_usd >= self.max_cost_usd:
            return SubagentResult(
                worker_id=spec.worker_id,
                role=spec.role,
                success=False,
                content="",
                error=f"Subagent pool cost ceiling reached (${self._total_cost_usd:.4f} >= ${self.max_cost_usd:.4f})",
            )

        if spec.spawn_depth >= self.max_spawn_depth:
            logger.warning(
                f"[SubagentPool] Blocked worker {spec.worker_id} ({spec.role}): "
                f"spawn depth {spec.spawn_depth} >= max_spawn_depth {self.max_spawn_depth}"
            )
            return SubagentResult(
                worker_id=spec.worker_id,
                role=spec.role,
                success=False,
                content="",
                error=f"Max spawn depth {self.max_spawn_depth} exceeded (depth={spec.spawn_depth})",
            )

        if not spec.can_spawn and spec.spawn_depth > 0:
            logger.warning(
                f"[SubagentPool] Blocked worker {spec.worker_id} ({spec.role}): leaf role restriction (can_spawn=False)"
            )
            return SubagentResult(
                worker_id=spec.worker_id,
                role=spec.role,
                success=False,
                content="",
                error="Role is restricted from spawning further subagents",
            )

        sem = self._get_depth_semaphore(spec.spawn_depth)
        async with sem:
            if progress_callback:
                try:
                    cb = progress_callback(f"[PROSES] Subagent aktif: {spec.role}...")
                    if asyncio.iscoroutine(cb):
                        await cb
                except Exception:
                    pass

            worker = SubagentWorker(spec=spec, client=client, settings=self.settings)
            res = await worker.run()
            self._total_cost_usd += float(getattr(res, "cost_usd", 0.0) or 0.0)

            if progress_callback:
                status_icon = "[OK]" if res.success else "[PERINGATAN]"
                try:
                    cb = progress_callback(f"{status_icon} Subagent selesai: {spec.role}")
                    if asyncio.iscoroutine(cb):
                        await cb
                except Exception:
                    pass

            return res

    async def run_parallel(
        self,
        specs: List[SubagentSpec],
        client: Optional[Any] = None,
        progress_callback: Optional[Callable[[str], Any]] = None,
    ) -> List[SubagentResult]:
        """
        Executes a roster of SubagentWorkers in parallel with semaphore concurrency guarding.
        """
        if not specs:
            return []

        logger.info(f"DynamicSubagentPool: Launching {len(specs)} workers (max concurrency: {self.max_concurrency})...")

        tasks = [self.spawn_worker(spec, client=client, progress_callback=progress_callback) for spec in specs]
        results = await asyncio.gather(*tasks, return_exceptions=False)
        return list(results)

    def decompose_research_query(
        self,
        query: str,
        base_system_prompt: str = "",
        available_tools: Optional[List[Dict[str, Any]]] = None,
        tool_executor: Optional[Any] = None,
    ) -> List[SubagentSpec]:
        """
        Dynamically analyzes user research query and decomposes it into a tailored roster
        of specialist subagents with specialized prompts and domain-isolated toolsets.
        """
        from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager

        # Ensure deep_research base_system_prompt includes CANONICAL_TIER0_ANCHOR to guarantee >4096 tokens
        anchor = CacheBreakpointManager.CANONICAL_TIER0_ANCHOR
        prefix_check = anchor.strip()[:80]
        if not base_system_prompt.strip().startswith(prefix_check):
            base_system_prompt = f"{anchor}\n\n=== SPECIALIST RESEARCH DIRECTIVE ===\n\n{base_system_prompt}"

        q_lower = query.lower()
        tools_by_name = {t.get("name"): t for t in (available_tools or []) if t.get("name")}

        # 1. Macro & Rates toolset
        macro_names = {
            "get_market_session",
            "get_fundamental_brief",
            "get_economic_calendar",
            "get_news_items",
            "get_news_digest",
            "get_vix",
            "get_dxy",
            "get_cot_report",
            "get_bond_yield_spreads",
            "get_spread_snapshot",
            "web_search",
            "get_fedwatch_probabilities",
            "get_treasury_yields",
            "get_interest_rates",
            "get_eia_oil_inventory",
        }
        # 2. Technical & SMC toolset
        tech_names = {
            "get_chart",
            "get_price_history",
            "get_technical_indicators",
            "get_multi_timeframe_summary",
            "get_atr",
            "get_swing_points",
            "get_structure_breaks",
            "get_smc_zones",
            "get_fibonacci_levels",
            "get_price_momentum",
            "get_daily_range_context",
            "get_optimal_intraday_levels",
            "get_market_regime",
            "get_timesfm_forecast",
        }
        # 3. Sentiment & Positioning toolset
        sent_names = {
            "get_retail_sentiment",
            "get_forex_sentiment",
            "get_fxssi_sentiment",
            "get_funding_rate",
            "get_fear_greed",
            "get_structured_sentiment",
            "get_cot_report",
            "save_market_intelligence",
            "list_active_intelligence",
        }
        # 4. Cross-Asset & Correlation toolset
        cross_asset_names = {
            "get_dxy",
            "get_vix",
            "get_bond_yield_spreads",
            "get_spread_snapshot",
            "get_multi_timeframe_summary",
            "get_chart",
            "get_technical_indicators",
            "web_search",
            "get_treasury_yields",
        }
        # 5. Order Flow & Liquidity Sweep toolset
        order_flow_names = {
            "get_smc_zones",
            "get_structure_breaks",
            "get_swing_points",
            "get_technical_indicators",
            "get_chart",
            "get_price_momentum",
        }
        # 6. Geopolitical & News Drift toolset
        news_drift_names = {
            "get_news_items",
            "get_news_digest",
            "get_economic_calendar",
            "get_vix",
            "web_search",
            "save_market_intelligence",
        }

        def _filter_tools(names: Set[str]) -> List[Dict[str, Any]]:
            return [tools_by_name[n] for n in names if n in tools_by_name]

        specs: List[SubagentSpec] = []

        is_agentic = bool(self.settings.get("analysis", {}).get("agentic", {}).get("enabled", True))

        def _format_worker_contract(
            role: str,
            target_query: str,
            phase1_tools: List[str],
            phase2_desc: str,
            phase4_fields: str,
        ) -> str:
            if not is_agentic:
                return target_query
            tools_str = "\n".join(f"  {idx + 1}. `{t}`" for idx, t in enumerate(phase1_tools))
            return (
                f"================================================================================\n"
                f"AUTONOMOUS INVESTIGATION CONTRACT: {role.upper()}\n"
                f"TARGET QUERY: {target_query}\n"
                f"================================================================================\n"
                f"MANDATORY SEQUENTIAL EXECUTION PROTOCOL (AGENTIC WORKER):\n"
                f"Phase 1 (Domain Data Extraction):\n"
                f"  You MUST execute the following domain tools sequentially:\n"
                f"{tools_str}\n"
                f"Phase 2 (Empirical Synthesis & Reasoning):\n"
                f"  {phase2_desc}\n"
                f"Phase 3 (Escalation Gate):\n"
                f"  If contradictory, stale (>7 days), or missing data is encountered, call `web_search`.\n"
                f"Phase 4 (Distillation Brief):\n"
                f"  Deliver a dense, structured briefing containing:\n"
                f"{phase4_fields}\n"
                f"================================================================================\n"
                f"Initiate Phase 1 now by executing your tools."
            )

        # --- Load Authoritative Domain Skills for Subagents ---
        cb_framework_text = ""
        yc_skill_text = ""
        smc_skill_text = ""
        ob_skill_text = ""
        cot_skill_text = ""
        ca_skill_text = ""
        news_skill_text = ""
        try:
            from monika.application.skills.loader import load_skill

            cb_skill = load_skill("central-banks-framework")
            if cb_skill:
                cb_framework_text = f"\n\n[AUTHORITATIVE CENTRAL BANK KNOWLEDGE]\n{cb_skill}\n"
            yc_skill = load_skill("macro-yield-curve-regimes")
            if yc_skill:
                yc_skill_text = f"\n\n[AUTHORITATIVE YIELD CURVE REGIMES]\n{yc_skill}\n"
            smc_skill = load_skill("smc-ict-playbook")
            if smc_skill:
                smc_skill_text = f"\n\n[AUTHORITATIVE SMC PLAYBOOK]\n{smc_skill}\n"
            ob_skill = load_skill("orderbook-liquidity-microstructure")
            if ob_skill:
                ob_skill_text = f"\n\n[AUTHORITATIVE ORDERBOOK & LIQUIDITY KNOWLEDGE]\n{ob_skill}\n"
            cot_skill = load_skill("cot-positioning-playbook")
            if cot_skill:
                cot_skill_text = f"\n\n[AUTHORITATIVE COT POSITIONING PLAYBOOK]\n{cot_skill}\n"
            ca_skill = load_skill("cross-asset-regime-model")
            if ca_skill:
                ca_skill_text = f"\n\n[AUTHORITATIVE CROSS-ASSET REGIME MODEL]\n{ca_skill}\n"
            news_skill = load_skill("macro-intermarket-decoupling-and-adversarial-reconciliation")
            if news_skill:
                news_skill_text = f"\n\n[AUTHORITATIVE INTERMARKET RECONCILIATION]\n{news_skill}\n"
        except Exception:
            pass

        # --- Base Specialist 1: Macro & Rates ---
        specs.append(
            SubagentSpec(
                worker_id="worker_macro",
                role="Macro & Central Bank Specialist",
                system_prompt=(
                    f"{base_system_prompt}{cb_framework_text}{yc_skill_text}\n\n"
                    "[SPECIALIST ROLE]: You are the Macro & Rates Specialist. "
                    "Conduct an exhaustive deep dive on macroeconomic fundamentals, yield curves, "
                    "central bank interest rate trajectory, inflation, and growth dynamics. "
                    "Provide concrete data, yields, and policy expectations across all 5 central banks.\n\n"
                    "MANDATORY MACRO SEARCH CHECKLIST:\n"
                    "1. [ ] Rate Probabilities: Call `get_fedwatch_probabilities` for CME FedWatch detail, and `get_central_bank_expectations` (for FED, ECB, BOE, BOJ, RBA). (If empty/unavailable, call `web_search`).\n"
                    "2. [ ] Yield Curve & Spreads: Call `get_treasury_yields` (2Y, 10Y, inversion status) and `get_bond_yield_spreads` (both 2Y short-end policy spreads and 10Y benchmark spreads for US-DE, US-UK, US-JP, US-AU).\n"
                    "3. [ ] Central Bank Baseline Rates: Call `get_interest_rates` for official benchmark rates and mandate profiles (FED dual, ECB single, BOE tiered, BOJ deflation exit, RBA triple).\n"
                    "4. [ ] Energy / Inventory: Call `get_eia_oil_inventory` if investigating crude oil or energy inflation.\n"
                    "5. [ ] Calendar & Volatility: Call `get_economic_calendar`, `get_news_digest`, and `get_vix` / `get_dxy`."
                ),
                query=_format_worker_contract(
                    role="Macro & Central Bank Specialist",
                    target_query=f"Conduct a comprehensive macroeconomic, interest rate trajectory, yield spread, DXY/VIX volatility, and economic catalyst investigation for: {query}",
                    phase1_tools=[
                        "get_bond_yield_spreads",
                        "get_treasury_yields",
                        "get_central_bank_expectations",
                        "get_interest_rates",
                        "get_fedwatch_probabilities",
                        "get_vix",
                        "get_dxy",
                    ],
                    phase2_desc="Cross-reference sovereign yield spreads (US-DE, US-UK, US-JP) against forward central bank rate expectations and real yield slopes.",
                    phase4_fields=(
                        "  - Dominant Macro Regime (Rate Divergence, Easing, Tightening, Stagflation)\n"
                        "  - Key Sovereign Yield Spreads (numerical bps)\n"
                        "  - CME FedWatch Probability Distribution (%)\n"
                        "  - Directional Bias & Numeric Invalidation Levels"
                    ),
                ),
                tools=_filter_tools(macro_names),
                timeout_seconds=self.default_timeout,
                tool_executor=tool_executor,
            )
        )

        # --- Base Specialist 2: Technical SMC & Quant Forecast ---
        specs.append(
            SubagentSpec(
                worker_id="worker_tech",
                role="Technical & SMC Liquidity Specialist",
                system_prompt=(
                    f"{base_system_prompt}{smc_skill_text}{ob_skill_text}\n\n"
                    "[SPECIALIST ROLE]: You are the Technical & SMC Liquidity Specialist. "
                    "Analyze market structure (BOS/CHoCH), Order Blocks, Fair Value Gaps (FVG), "
                    "liquidity sweeps, Fibonacci retracements, and TimesFM quantile forecasts. "
                    "Highlight exact invalidation and key reaction levels."
                ),
                query=_format_worker_contract(
                    role="Technical & SMC Liquidity Specialist",
                    target_query=f"Conduct a high-precision market structure, SMC zone, liquidity sweep, and TimesFM quantile forecast analysis for: {query}",
                    phase1_tools=[
                        "get_technical_indicators",
                        "get_smc_zones",
                        "get_structure_breaks",
                        "get_swing_points",
                        "get_daily_range_context",
                        "get_atr",
                    ],
                    phase2_desc="Assess dealing range discount vs premium pricing (<0.50 discount for longs, >0.50 premium for shorts), multi-timeframe alignment, and liquidity sweep confirmation.",
                    phase4_fields=(
                        "  - Structural Market Regime (BOS, CHoCH, Range Equilibrium)\n"
                        "  - Key SMC Order Blocks & Unmitigated FVGs\n"
                        "  - Dealing Range Location (Premium/Discount ratio)\n"
                        "  - Exact Numerical Invalidation Price & Confluence Score"
                    ),
                ),
                tools=_filter_tools(tech_names),
                timeout_seconds=self.default_timeout,
                tool_executor=tool_executor,
            )
        )

        # --- Base Specialist 3: Institutional & Retail Sentiment ---
        specs.append(
            SubagentSpec(
                worker_id="worker_sent",
                role="Institutional & Retail Sentiment Specialist",
                system_prompt=(
                    f"{base_system_prompt}{cot_skill_text}\n\n"
                    "[SPECIALIST ROLE]: You are the Institutional & Sentiment Specialist. "
                    "Analyze CFTC COT institutional positioning, retail positioning bias (long/short skew), "
                    "funding rates, and market sentiment extremes (Fear & Greed). "
                    "Identify asymmetric crowded trade risks."
                ),
                query=_format_worker_contract(
                    role="Institutional & Retail Sentiment Specialist",
                    target_query=f"Investigate institutional COT positioning, retail sentiment skew, funding rates, and market positioning extremes for: {query}",
                    phase1_tools=[
                        "get_cot_report",
                        "get_retail_sentiment",
                        "get_funding_rate",
                        "get_fear_greed",
                    ],
                    phase2_desc="Analyze institutional positioning (commercial vs non-commercial net skew) against retail crowd sentiment for contrarian divergence.",
                    phase4_fields=(
                        "  - Institutional Positioning Bias (CFTC COT net contracts)\n"
                        "  - Retail Skew (Long/Short ratio %)\n"
                        "  - Crowded Trade Warning (Yes/No & Risk level)\n"
                        "  - Sentiment Confluence Score (1-10)"
                    ),
                ),
                tools=_filter_tools(sent_names),
                timeout_seconds=self.default_timeout,
                tool_executor=tool_executor,
            )
        )

        # --- Dynamic Specialist 4 (Context-Triggered) ---
        has_cross_asset = any(
            k in q_lower
            for k in [
                "korelasi",
                "correlation",
                "cross-asset",
                "intermarket",
                "dxy",
                "yield",
                "emas vs",
                "gold vs",
                "btc vs",
                "oil vs",
                "hubungan",
            ]
        )
        has_order_flow = any(
            k in q_lower
            for k in [
                "order flow",
                "orderflow",
                "dom",
                "depth",
                "cvd",
                "absorpsi",
                "absorption",
                "sweep",
                "liquidity sweep",
                "stop hunt",
            ]
        )
        has_news_drift = any(
            k in q_lower
            for k in [
                "breaking",
                "geopolitik",
                "perang",
                "konflik",
                "tarif",
                "drift",
                "whisper",
                "konsensus",
                "bocor",
                "kejutan",
                "pre-event",
                "nfp",
                "fomc",
                "cpi",
            ]
        )

        if has_order_flow:
            specs.append(
                SubagentSpec(
                    worker_id="worker_orderflow",
                    role="Order Flow & Liquidity Sweep Specialist",
                    system_prompt=(
                        f"{base_system_prompt}{ob_skill_text}{smc_skill_text}\n\n"
                        "[SPECIALIST ROLE]: You are the Order Flow & Liquidity Sweep Specialist. "
                        "Investigate institutional liquidity pools, buy-side/sell-side liquidity sweeps, "
                        "tick volume delta absorptions, and hidden stop hunts around critical highs/lows."
                    ),
                    query=_format_worker_contract(
                        role="Order Flow & Liquidity Sweep Specialist",
                        target_query=f"Investigate institutional order flow dynamics, liquidity absorption, and critical sweep levels for: {query}",
                        phase1_tools=[
                            "get_smc_zones",
                            "get_structure_breaks",
                            "get_swing_points",
                            "get_price_momentum",
                        ],
                        phase2_desc="Detect volume delta absorption, false breakouts, and institutional liquidity sweeps around swing highs/lows.",
                        phase4_fields=(
                            "  - Order Flow Bias (Accumulation / Distribution / Absorption)\n"
                            "  - Key Liquidity Sweep Levels\n"
                            "  - Immediate Reaction Zone & Target Pool"
                        ),
                    ),
                    tools=_filter_tools(order_flow_names),
                    timeout_seconds=self.default_timeout,
                    tool_executor=tool_executor,
                )
            )
        elif has_cross_asset:
            specs.append(
                SubagentSpec(
                    worker_id="worker_cross_asset",
                    role="Cross-Asset Macro Correlation Specialist",
                    system_prompt=(
                        f"{base_system_prompt}{ca_skill_text}\n\n"
                        "[SPECIALIST ROLE]: You are the Cross-Asset & Macro Correlation Specialist. "
                        "Investigate intermarket spillover effects, US Treasury yield spreads vs DXY, "
                        "commodity terms of trade, and cross-asset beta."
                    ),
                    query=_format_worker_contract(
                        role="Cross-Asset Macro Correlation Specialist",
                        target_query=f"Investigate cross-asset macro correlations, sovereign yield spreads, and intermarket transmission channels for: {query}",
                        phase1_tools=[
                            "get_dxy",
                            "get_vix",
                            "get_bond_yield_spreads",
                            "get_treasury_yields",
                        ],
                        phase2_desc="Evaluate intermarket transmission (DXY vs Yields vs Commodities) and cross-asset beta.",
                        phase4_fields=(
                            "  - Cross-Asset Regime (Risk-On / Risk-Off / Decoupled)\n"
                            "  - Intermarket Transmission Finding\n"
                            "  - Correlation Warning & Spillover Risk"
                        ),
                    ),
                    tools=_filter_tools(cross_asset_names),
                    timeout_seconds=self.default_timeout,
                    tool_executor=tool_executor,
                )
            )
        elif has_news_drift:
            specs.append(
                SubagentSpec(
                    worker_id="worker_news_drift",
                    role="Geopolitical & News Drift Specialist",
                    system_prompt=(
                        f"{base_system_prompt}{news_skill_text}\n\n"
                        "[SPECIALIST ROLE]: You are the Geopolitical & News Drift Specialist. "
                        "Investigate breaking headline risks, geopolitical escalation/de-escalation, "
                        "consensus whisper deviations, and post-news price narrative drift."
                    ),
                    query=_format_worker_contract(
                        role="Geopolitical & News Drift Specialist",
                        target_query=f"Investigate breaking news dynamics, geopolitical escalation risks, consensus whisper deviations, and post-release narrative drift for: {query}",
                        phase1_tools=[
                            "get_news_digest",
                            "get_economic_calendar",
                            "get_vix",
                            "web_search",
                        ],
                        phase2_desc="Assess headline risk vs priced-in consensus and whisper deviations for major data releases.",
                        phase4_fields=(
                            "  - Event Risk Level (Low / Moderate / Extreme)\n"
                            "  - Key Catalyst & Consensus Deviation\n"
                            "  - Post-Event Narrative Drift Expectation"
                        ),
                    ),
                    tools=_filter_tools(news_drift_names),
                    timeout_seconds=self.default_timeout,
                    tool_executor=tool_executor,
                )
            )

        return specs
