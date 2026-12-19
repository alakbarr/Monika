# ==============================================================================
# File: graph/team_compiler.py
# Monika Dynamic Swarm Desk Compiler & Subgraph Orchestrator
# ==============================================================================

"""
Dynamic Swarm Team Compiler:
Compiles declarative YAML desk presets into cyclic/acyclic LangGraph StateGraph
subgraphs with role-level prompt isolation, targeted tool allowlisting, and state pruning.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional

import yaml

from monika.application.agent.harness.tool_repair import repair_tool_name
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
from monika.application.analysis.tools.tool_guardrails import DATA_READ_TOOLS, TERMINAL_ACTION_TOOLS
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.application.graph.nodes.debate.helpers import resolve_debate_timeout
from monika.core.config.role_profiles import get_role_capability_profile
from monika.core.llm.json_parsing import extract_and_parse_json
from monika.core.security.tool_classification import FILE_WRITE_TOOLS, is_broker_write_tool
from monika.domain.ports.graph_runtime_port import GraphRuntimePort

logger = logging.getLogger("TradingAgent.TeamCompiler")


def _graph_runtime() -> GraphRuntimePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def get_client_for_task(task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
    return _graph_runtime().get_client_for_task(task_role, settings)


PRESETS_DIR = Path(__file__).resolve().parent / "presets"

_DESK_ROLE_TO_TASK_ROLE: Dict[str, str] = {
    "funding_basis_analyst": "stage1_fundamental",
    "orderbook_liquidity_analyst": "specialist_technical",
    "onchain_flow_analyst": "specialist_sentiment",
    "crypto_risk_manager": "portfolio_synthesis",
    "real_yields_tips_analyst": "specialist_macro",
    "physical_vault_analyst": "stage1_fundamental",
    "geopolitics_analyst": "specialist_sentiment",
    "commodity_lead": "debate_judge",
    "bull_specialist": "debate_bull",
    "bear_specialist": "debate_bear",
    "collegiate_risk_board": "portfolio_synthesis",
    "investment_judge": "debate_judge",
    "yield_curve_strategist": "specialist_macro",
    "central_bank_hawk_dove": "stage1_fundamental",
    "fx_carry_analyst": "stage1_fundamental",
    "macro_pm": "debate_judge",
}


def _resolve_desk_task_role(role_id: str) -> str:
    """Map YAML desk role_id to a canonical TaskRoleConfig key."""
    rid = (role_id or "").strip().lower()
    if rid in _DESK_ROLE_TO_TASK_ROLE:
        return _DESK_ROLE_TO_TASK_ROLE[rid]
    if "risk" in rid:
        return "portfolio_synthesis"
    if "judge" in rid or "lead" in rid or rid.endswith("_pm"):
        return "debate_judge"
    if "bear" in rid:
        return "debate_bear"
    if "bull" in rid:
        return "debate_bull"
    if "yield" in rid or "macro" in rid or "central_bank" in rid:
        return "stage1_fundamental"
    if "sentiment" in rid or "geopolitics" in rid or "onchain" in rid:
        return "specialist_sentiment"
    return "specialist_technical"


def _is_read_only_desk_tool(tool_name: str) -> bool:
    """Enforce read-only desk allowlist; broker writes, writes, and shell tools are fail-closed."""
    clean = repair_tool_name(tool_name)
    if not clean or is_broker_write_tool(clean) or clean in TERMINAL_ACTION_TOOLS or clean in FILE_WRITE_TOOLS:
        return False
    return clean.startswith("get_") or clean in DATA_READ_TOOLS


class _ScopedDeskToolExecutor:
    """Scoped tool executor restricting a desk role strictly to its declared read-only tools."""

    def __init__(self, *, role_id: str, allowed_tools: FrozenSet[str], symbol: str) -> None:
        self.role_id = role_id
        self.allowed_tools = allowed_tools
        self.symbol = symbol
        self.registry = unified_tool_registry

    async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> Any:
        """Dispatch a tool call only if it matches the role's read-only allowlist."""
        canonical_name = repair_tool_name(tool_name)
        if canonical_name not in self.allowed_tools or not _is_read_only_desk_tool(canonical_name):
            return {
                "status": "error",
                "error_code": "DESK_TOOL_SCOPE_DENIED",
                "message": (
                    f"Tool '{canonical_name}' is outside role '{self.role_id}' allowed read-only tools "
                    f"{sorted(self.allowed_tools)}."
                ),
            }
        return await unified_tool_registry.dispatch(canonical_name, arguments or {}, context=self, session=session)


def _clean_json_str(s: str) -> str:
    s = s.strip()
    if s.startswith("```"):
        lines = s.splitlines()[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    return s


@dataclass(frozen=True, slots=True)
class DeskRole:
    role_id: str
    name: str
    system_prompt: str
    required_tools: List[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class DeskConfig:
    desk_id: str
    desk_name: str
    description: str
    target_universe: List[str]
    default_execution_mode: str
    consensus_protocol: str
    min_confidence_threshold: float
    roles: List[DeskRole]


def resolve_desk_for_symbol(symbol: str) -> str:
    """
    Dynamically maps a traded instrument to its specialized institutional desk preset.
    Fallback: 'investment_committee' (generalist war room).
    """
    if not symbol:
        return "investment_committee"
    norm = symbol.upper().replace("/", "")
    for desk_id in TeamCompiler.list_available_desks():
        cfg = TeamCompiler.load_desk_config(desk_id)
        if cfg and cfg.target_universe:
            target_univ = [t.upper().replace("/", "") for t in cfg.target_universe]
            if norm in target_univ:
                return desk_id
    return "investment_committee"


class TeamCompiler:
    """Loads and compiles modular financial desk swarm configurations."""

    @classmethod
    def list_available_desks(cls) -> List[str]:
        """Returns list of available desk IDs in the presets catalog."""
        if not PRESETS_DIR.exists():
            return []
        return [p.stem for p in PRESETS_DIR.glob("*.yaml")]

    @classmethod
    def validate_role_tools(cls, required_tools: List[str], strict: bool = False) -> List[str]:
        """Validate YAML required_tools against unified_tool_registry while preserving valid tools."""
        entries = unified_tool_registry.list_tools(only_available=False)
        registered = {e.name if hasattr(e, "name") else str(e) for e in entries}
        valid: List[str] = []
        unknown: List[str] = []
        for tool_name in required_tools:
            if not registered or tool_name in registered or unified_tool_registry.get_tool(tool_name) is not None:
                valid.append(tool_name)
            else:
                unknown.append(tool_name)
        if unknown:
            msg = f"Desk YAML references unregistered tools: {unknown}"
            if strict:
                raise ValueError(msg)
            logger.warning(msg)
        return valid

    @classmethod
    def load_desk_config(cls, desk_id: str) -> Optional[DeskConfig]:
        """Loads and validates desk configuration from YAML."""
        import re

        if not re.fullmatch(r"[A-Za-z0-9_-]+", str(desk_id)):
            logger.warning(f"Invalid desk_id rejected: {desk_id!r}")
            return None
        presets_root = PRESETS_DIR.resolve()
        yaml_path = (presets_root / f"{desk_id}.yaml").resolve()
        if not yaml_path.is_relative_to(presets_root):
            logger.warning(f"Path traversal rejected for desk_id: {desk_id!r}")
            return None
        if not yaml_path.exists():
            logger.warning(f"Desk preset '{desk_id}' not found at {yaml_path}")
            return None

        try:
            with open(yaml_path, "r", encoding="utf-8") as f:
                data = yaml.load(f.read(), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))

            roles = [
                DeskRole(
                    role_id=r.get("role_id", f"role_{i}"),
                    name=r.get("name", "Desk Analyst"),
                    system_prompt=r.get("system_prompt", "").strip(),
                    required_tools=cls.validate_role_tools(list(r.get("required_tools", []))),
                )
                for i, r in enumerate(data.get("roles", []))
            ]

            return DeskConfig(
                desk_id=data.get("desk_id", desk_id),
                desk_name=data.get("desk_name", desk_id.title()),
                description=data.get("description", ""),
                target_universe=data.get("target_universe", []),
                default_execution_mode=data.get("default_execution_mode", "autonomous"),
                consensus_protocol=data.get("consensus_protocol", "majority"),
                min_confidence_threshold=float(data.get("min_confidence_threshold", 0.65)),
                roles=roles,
            )
        except Exception as e:
            logger.error(f"Failed parsing desk preset '{desk_id}': {e}")
            return None

    @classmethod
    def _build_role_tools(cls, role: DeskRole) -> tuple[List[Dict[str, Any]], FrozenSet[str]]:
        """Resolve role.required_tools into scoped OpenAI tool schemas and allowlist."""
        schemas: List[Dict[str, Any]] = []
        allowed: List[str] = []
        for raw_name in role.required_tools or []:
            canonical = repair_tool_name(raw_name)
            if not _is_read_only_desk_tool(canonical):
                continue
            entry = unified_tool_registry.get_tool(canonical)
            if entry is not None and canonical not in allowed:
                schemas.append(entry.get_openai_schema())
                allowed.append(canonical)
        return schemas, frozenset(allowed)

    @classmethod
    async def execute_role_analysis(
        cls,
        role: DeskRole,
        symbol: str,
        fact_sheet: Dict[str, Any],
        settings: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Executes a specialized desk analyst role via PromptCompiler + UnifiedAgentLoop
        with role-scoped read-only tools and structured fail-closed output parsing.
        """
        canonical_task_role = _resolve_desk_task_role(role.role_id)
        fallback_task_role = "debate_bear" if ("risk" in role.role_id or "bear" in role.role_id) else "debate_bull"
        client = get_client_for_task(canonical_task_role, settings) or get_client_for_task(fallback_task_role, settings)

        grounding_md = fact_sheet.get("empirical_market_grounding") or ""
        context_summary = {
            "symbol": symbol,
            "entry_price": fact_sheet.get("entry_price"),
            "stop_loss": fact_sheet.get("stop_loss"),
            "take_profit": fact_sheet.get("take_profit"),
            "confluence_score": fact_sheet.get("confluence_score"),
            "vix": fact_sheet.get("vix"),
            "dxy_trend": fact_sheet.get("dxy_trend"),
            "order_flow": fact_sheet.get("order_flow"),
        }

        volatile_ctx = (
            f"TARGET INSTRUMENT: {symbol}\n"
            f"EMPIRICAL FACT SHEET:\n{json.dumps(context_summary, default=str, indent=2)}\n\n"
            f"MARKET GROUND TRUTH:\n{grounding_md}"
        )
        task_prompt = (
            f"As {role.name}, provide your rigorous institutional assessment matching your mandate.\n"
            "Return ONLY valid JSON matching the required schema with stance in "
            "['bullish', 'bearish', 'neutral'], conviction in [0.0, 1.0], concrete key_factors, "
            "and risk_veto/veto_reason when hard risk or invalid structure exists."
        )

        schema = {
            "type": "object",
            "properties": {
                "role_id": {"type": "string"},
                "role_name": {"type": "string"},
                "stance": {"type": "string", "enum": ["bullish", "bearish", "neutral"]},
                "conviction": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "key_factors": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "risk_veto": {"type": "boolean"},
                "veto_reason": {"type": "string"},
                "rationale": {"type": "string"},
            },
            "required": ["stance", "conviction", "key_factors", "risk_veto", "rationale"],
        }

        if client is not None and any(
            UnifiedAgentLoop._get_real_client_method(client, m) is not None
            for m in ("run_tool_agent", "generate_with_tools", "generate_content", "generate")
        ):
            turn_timeout = resolve_debate_timeout(settings, client)
            role_tools, allowed_tools = cls._build_role_tools(role)
            model_name = UnifiedAgentLoop._get_client_str_attr(client, "model_name", "model", default="")
            provider_name = UnifiedAgentLoop._get_client_str_attr(client, "provider_name", "provider", default="")
            compiled = compile_four_block_prompt(
                task_role=canonical_task_role,
                domain_profile="trading",
                role_directive=role.system_prompt or f"Act as {role.name}.",
                negative_constraints=(
                    "NEVER fabricate market prices, yields, indicators, or unverified metrics.",
                    "ONLY invoke tools within your declared read-only scope.",
                    "Return valid JSON only matching the output contract.",
                ),
                output_contract=json.dumps(schema, sort_keys=True),
                task_prompt=task_prompt,
                dynamic_context=volatile_ctx,
                settings=settings,
                symbol=symbol,
                model_name=model_name,
                provider_name=provider_name,
                include_skills_index=False,
                include_workspace_instructions=False,
            )
            scoped_executor = _ScopedDeskToolExecutor(
                role_id=role.role_id,
                allowed_tools=allowed_tools,
                symbol=symbol,
            )
            max_turns = 3 if role_tools else 1
            overall_timeout = max(turn_timeout + 1.0, turn_timeout * max_turns + 5.0)
            llm_cfg = settings.get("llm") if isinstance(settings, dict) else None
            task_roles_cfg = llm_cfg.get("task_roles") if isinstance(llm_cfg, dict) else None
            raw_role_cfg = task_roles_cfg.get(canonical_task_role) if isinstance(task_roles_cfg, dict) else None
            role_cfg = raw_role_cfg if isinstance(raw_role_cfg, dict) else {}
            prof = get_role_capability_profile(canonical_task_role)
            raw_thinking = getattr(client, "thinking_level", None)
            thinking_level = (
                raw_thinking.strip()
                if isinstance(raw_thinking, str) and raw_thinking.strip()
                else str(role_cfg.get("thinking_level") or "medium")
            )
            role_params = _graph_runtime().resolve_effective_role_params(
                task_role=canonical_task_role,
                model_name=model_name,
                provider_name=provider_name,
                role_config=role_cfg,
                thinking_level=thinking_level,
                settings=settings,
                min_answer_tokens=max(2048, prof.min_answer_tokens),
            )
            loop = UnifiedAgentLoop(
                llm_client=client,
                tool_executor=scoped_executor,
                settings=settings,
                domain_profile="trading",
                task_role=canonical_task_role,
                max_tool_turns=max_turns,
                per_turn_timeout_seconds=turn_timeout,
                require_approval=False,
            )
            try:
                async with asyncio.timeout(overall_timeout):
                    from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader

                    prepared_role_tools = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
                        list(role_tools),
                        client,
                        settings,
                    )
                    loop_res = await loop.run_loop(
                        session=None,
                        system_prompt=compiled.system_prompt,
                        messages=[{"role": "user", "content": compiled.user_message}],
                        tools=prepared_role_tools,
                        max_turns=max_turns,
                        stage_name=f"desk_{role.role_id}",
                        timeout_seconds=turn_timeout,
                        response_schema=schema,
                        temperature=0.2,
                        max_tokens=role_params.effective_max_tokens,
                    )
                if loop_res.success and loop_res.final_text:
                    cleaned = extract_and_parse_json(loop_res.final_text)
                    if cleaned is None:
                        cleaned = json.loads(_clean_json_str(loop_res.final_text))
                    if isinstance(cleaned, dict):
                        stance = str(cleaned.get("stance", "neutral")).strip().lower()
                        if stance not in ("bullish", "bearish", "neutral"):
                            stance = "neutral"
                        try:
                            conviction = min(1.0, max(0.0, float(cleaned.get("conviction", 0.5))))
                        except ValueError, TypeError:
                            conviction = 0.0
                        cleaned["stance"] = stance
                        cleaned["conviction"] = conviction
                        cleaned["risk_veto"] = bool(cleaned.get("risk_veto", False))
                        cleaned["role_id"] = role.role_id
                        cleaned["role_name"] = role.name
                        return cleaned
            except Exception as e:
                logger.warning(f"[TeamCompiler] Desk role '{role.name}' evaluation error: {e}")

        # Deterministic fail-closed fallback if LLM client unavailable
        return {
            "role_id": role.role_id,
            "role_name": role.name,
            "stance": "neutral",
            "conviction": 0.0,
            "key_factors": ["LLM evaluation unavailable; fail-closed veto"],
            "risk_veto": True,
            "veto_reason": f"Fail-closed: {role.name} LLM client unavailable or errored",
            "rationale": f"Fail-closed fallback triggered for {role.name}.",
        }

    @classmethod
    def _evaluate_consensus(
        cls,
        *,
        cfg: DeskConfig,
        valid_roles: Dict[str, Any],
        bull_count: int,
        bear_count: int,
        avg_conviction: float,
        veto_flag: bool,
        veto_reasons: List[str],
    ) -> tuple[str, bool]:
        """Enforce DeskConfig consensus_protocol and min_confidence_threshold fail-closed."""
        protocol = (cfg.consensus_protocol or "majority_with_risk_veto").strip().lower()
        min_conf = float(getattr(cfg, "min_confidence_threshold", 0.65) or 0.65)
        total_roles = len(valid_roles)

        if veto_flag or total_roles == 0:
            if not veto_reasons and total_roles == 0:
                veto_reasons.append("Fail-closed: zero valid desk role evaluations")
            return "neutral", False

        def _direction_for_role(role_id: str) -> tuple[str, float]:
            res = valid_roles.get(role_id, {})
            st = str(res.get("stance", "neutral")).lower()
            try:
                cv = float(res.get("conviction", 0.0) or 0.0)
            except ValueError, TypeError:
                cv = 0.0
            return (st if st in ("bullish", "bearish", "neutral") else "neutral"), cv

        if protocol == "unanimous_macro_confirmation":
            if avg_conviction < min_conf:
                return "neutral", False
            if bull_count == total_roles:
                return "bullish", True
            if bear_count == total_roles:
                return "bearish", True
            return "neutral", False

        if protocol == "judicial_arbitration":
            chair_id = next(
                (rid for rid in valid_roles if "judge" in rid.lower()),
                None,
            )
            if chair_id is None and cfg.roles:
                chair_id = cfg.roles[-1].role_id
            if chair_id is None:
                return "neutral", False
            chair_stance, chair_conv = _direction_for_role(chair_id)
            if chair_stance in ("bullish", "bearish") and chair_conv >= min_conf and avg_conviction >= min_conf:
                return chair_stance, True
            return "neutral", False

        if protocol == "pm_lead_synthesis":
            lead_id = next(
                (rid for rid in valid_roles if rid.lower().endswith("_pm") or "lead" in rid.lower()),
                None,
            )
            if lead_id is None and cfg.roles:
                lead_id = cfg.roles[-1].role_id
            if lead_id is None:
                return "neutral", False
            lead_stance, lead_conv = _direction_for_role(lead_id)
            opposing = bear_count if lead_stance == "bullish" else bull_count
            if (
                lead_stance in ("bullish", "bearish")
                and lead_conv >= min_conf
                and avg_conviction >= min_conf
                and opposing * 2 <= total_roles
            ):
                return lead_stance, True
            return "neutral", False

        # Default: majority_with_risk_veto
        if avg_conviction < min_conf:
            return "neutral", False
        if bull_count * 2 > total_roles and bull_count > bear_count:
            return "bullish", True
        if bear_count * 2 > total_roles and bear_count > bull_count:
            return "bearish", True
        return "neutral", False

    @classmethod
    async def execute_desk_swarm(
        cls,
        desk_id: str,
        symbol: str,
        fact_sheet: Dict[str, Any],
        settings: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Executes all roles within a specialized desk concurrently via asyncio.gather.
        """
        cfg = cls.load_desk_config(desk_id)
        if not cfg or not cfg.roles:
            logger.warning(f"[TeamCompiler] No roles found for desk '{desk_id}', failing closed.")
            return {
                "desk_id": desk_id,
                "desk_name": "Default Committee",
                "consensus_protocol": "majority",
                "min_confidence_threshold": 0.65,
                "consensus_decision": "neutral",
                "consensus_passed": False,
                "roles": {},
                "bull_count": 0,
                "bear_count": 0,
                "avg_conviction": 0.0,
                "risk_veto": True,
                "caution_flag": False,
                "veto_reasons": [f"Fail-closed: no roles configured for desk '{desk_id}'"],
            }

        logger.info(f"[TeamCompiler] Executing desk swarm '{cfg.desk_name}' ({len(cfg.roles)} roles) for {symbol}...")
        analyst_roles = [
            r
            for r in cfg.roles
            if "lead" not in r.role_id.lower() and "chief" not in r.role_id.lower() and "head" not in r.role_id.lower()
        ]
        lead_roles = [
            r
            for r in cfg.roles
            if "lead" in r.role_id.lower() or "chief" in r.role_id.lower() or "head" in r.role_id.lower()
        ]

        role_results_map: Dict[str, Any] = {}
        if analyst_roles:
            analyst_tasks = [cls.execute_role_analysis(r, symbol, fact_sheet, settings) for r in analyst_roles]
            analyst_results = await asyncio.gather(*analyst_tasks, return_exceptions=True)
            for r_def, r_res in zip(analyst_roles, analyst_results):
                role_results_map[r_def.role_id] = r_res

        if lead_roles:
            lead_fact_sheet: Dict[str, Any] = (
                dict(fact_sheet) if isinstance(fact_sheet, dict) else {"raw_fact_sheet": fact_sheet}
            )
            lead_fact_sheet["desk_analyst_reports"] = {
                rid: res for rid, res in role_results_map.items() if isinstance(res, dict)
            }
            lead_tasks = [cls.execute_role_analysis(r, symbol, lead_fact_sheet, settings) for r in lead_roles]
            lead_results = await asyncio.gather(*lead_tasks, return_exceptions=True)
            for r_def, r_res in zip(lead_roles, lead_results):
                role_results_map[r_def.role_id] = r_res

        results = [role_results_map[r.role_id] for r in cfg.roles]

        valid_roles: Dict[str, Any] = {}
        bull_count = 0
        bear_count = 0
        convictions: List[float] = []
        veto_reasons: List[str] = []
        hard_risk_violation = False

        for r_res, r_def in zip(results, cfg.roles):
            if isinstance(r_res, dict):
                valid_roles[r_def.role_id] = r_res
                stance = str(r_res.get("stance", "neutral")).lower()
                if stance == "bullish":
                    bull_count += 1
                elif stance == "bearish":
                    bear_count += 1
                raw_conv = r_res.get("conviction")
                conv = 0.0 if raw_conv is None else float(raw_conv)
                convictions.append(conv)
                if r_res.get("risk_veto"):
                    vr = str(r_res.get("veto_reason") or f"Veto enforced by {r_def.name}")
                    veto_reasons.append(vr)
                    if any(
                        kw in vr.lower()
                        for kw in (
                            "r:r",
                            "stale",
                            "geometry",
                            "atr floor",
                            "drawdown",
                            "exposure",
                            "margin",
                            "hard_risk",
                            "hard risk",
                            "circuit breaker",
                            "ruin",
                        )
                    ):
                        hard_risk_violation = True
            else:
                logger.error(f"[TeamCompiler] Role {r_def.name} exception: {r_res}")

        avg_conviction = sum(convictions) / max(len(convictions), 1) if convictions else 0.0
        veto_flag = bool(veto_reasons) or hard_risk_violation
        caution_flag = False
        consensus_decision, consensus_passed = cls._evaluate_consensus(
            cfg=cfg,
            valid_roles=valid_roles,
            bull_count=bull_count,
            bear_count=bear_count,
            avg_conviction=avg_conviction,
            veto_flag=veto_flag,
            veto_reasons=veto_reasons,
        )

        return {
            "desk_id": desk_id,
            "desk_name": cfg.desk_name,
            "consensus_protocol": cfg.consensus_protocol,
            "min_confidence_threshold": cfg.min_confidence_threshold,
            "consensus_decision": consensus_decision,
            "consensus_passed": consensus_passed,
            "roles": valid_roles,
            "bull_count": bull_count,
            "bear_count": bear_count,
            "avg_conviction": round(avg_conviction, 3),
            "risk_veto": veto_flag,
            "caution_flag": caution_flag,
            "veto_reasons": veto_reasons,
        }

    @classmethod
    def build_default_node_executor_factory(
        cls,
        settings: Optional[Dict[str, Any]] = None,
        *,
        strict: bool = False,
    ) -> Callable[[DeskRole], Any]:
        """Build a real LLM-backed desk node executor factory with fail-closed missing-symbol handling."""
        resolved_settings = settings or {}

        def _factory(role: DeskRole) -> Any:
            async def _role_executor(state: Any, r: DeskRole = role) -> Dict[str, Any]:
                logger.debug(f"Executing desk node [{r.name}]")
                raw_meta = state.get("metadata", {}) if isinstance(state, dict) else getattr(state, "metadata", {})
                meta = dict(raw_meta or {})
                desk_logs = dict(meta.get("desk_analyses") or {})

                raw_symbol = state.get("symbol") if isinstance(state, dict) else getattr(state, "symbol", None)
                if not raw_symbol:
                    raw_symbols = state.get("symbols") if isinstance(state, dict) else getattr(state, "symbols", None)
                    if isinstance(raw_symbols, (list, tuple)) and raw_symbols:
                        raw_symbol = raw_symbols[0]
                if not raw_symbol:
                    raw_symbol = meta.get("symbol") or meta.get("target_symbol")

                clean_symbol = str(raw_symbol or "").strip()
                if not clean_symbol:
                    if strict:
                        raise ValueError(
                            f"TeamCompiler fail-closed: cannot execute desk role '{r.role_id}' without a symbol in state."
                        )
                    desk_logs[r.role_id] = {
                        "role_name": r.name,
                        "status": "unexecuted_missing_symbol",
                        "error": "No symbol provided in state; role analysis was not executed.",
                        "tools": r.required_tools,
                    }
                    meta["desk_analyses"] = desk_logs
                    return {"metadata": meta}

                fact_sheet = (
                    state.get("fact_sheet", {}) if isinstance(state, dict) else getattr(state, "fact_sheet", {})
                )
                if not isinstance(fact_sheet, dict) or not fact_sheet:
                    fact_sheet = meta.get("fact_sheet")
                if not isinstance(fact_sheet, dict) or not fact_sheet:
                    asset_analyses = (
                        state.get("asset_analyses", {})
                        if isinstance(state, dict)
                        else getattr(state, "asset_analyses", {})
                    )
                    if isinstance(asset_analyses, dict):
                        fact_sheet = asset_analyses.get(clean_symbol, {})
                if not isinstance(fact_sheet, dict):
                    fact_sheet = {}

                analysis = await cls.execute_role_analysis(r, clean_symbol, fact_sheet, resolved_settings)
                desk_logs[r.role_id] = {
                    "role_name": r.name,
                    "status": "executed" if not analysis.get("risk_veto") else "executed_with_veto",
                    "analysis": analysis,
                    "tools": r.required_tools,
                }
                meta["desk_analyses"] = desk_logs
                return {"metadata": meta}

            return _role_executor

        return _factory

    @classmethod
    def compile_desk_subgraph(
        cls,
        desk_id: str,
        state_cls: Any = None,
        node_executor_factory: Optional[Callable[[DeskRole], Any]] = None,
        *,
        settings: Optional[Dict[str, Any]] = None,
        strict: bool = False,
    ) -> Any:
        """
        Compiles the desk into a LangGraph StateGraph executable.
        If LangGraph is unavailable, returns declarative configuration (unless strict=True).
        When node_executor_factory is None and strict=False, wires build_default_node_executor_factory().
        """
        if strict and node_executor_factory is None:
            raise ValueError(
                f"TeamCompiler fail-closed: compile_desk_subgraph('{desk_id}', strict=True) "
                "requires an explicit node_executor_factory."
            )

        cfg = cls.load_desk_config(desk_id)
        if not cfg:
            raise ValueError(f"Unknown desk preset: {desk_id}")

        try:
            from langgraph.graph import END, StateGraph
        except ImportError as exc:
            if strict:
                raise RuntimeError("TeamCompiler fail-closed: langgraph is required when strict=True.") from exc
            logger.warning("LangGraph not installed; returning declarative configuration.")
            return cfg

        if state_cls is None:
            from monika.application.graph.state import TradingState

            state_cls = TradingState

        effective_factory = node_executor_factory or cls.build_default_node_executor_factory(
            settings=settings, strict=False
        )

        builder = StateGraph(state_cls)

        # Create sequential or parallel graph nodes for each desk role
        role_node_names = []
        for role in cfg.roles:
            node_name = f"{desk_id}_{role.role_id}"
            role_node_names.append(node_name)

            handler = effective_factory(role)
            try:
                from monika.application.graph.workflow import _wrap_traced_node

                builder.add_node(node_name, _wrap_traced_node(node_name, handler))
            except Exception:
                builder.add_node(node_name, handler)

        # Connect nodes in sequence leading to END
        for i in range(len(role_node_names) - 1):
            builder.add_edge(role_node_names[i], role_node_names[i + 1])

        if role_node_names:
            builder.set_entry_point(role_node_names[0])
            builder.add_edge(role_node_names[-1], END)

        return builder.compile()
