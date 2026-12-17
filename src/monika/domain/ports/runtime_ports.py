"""Domain runtime ports for LLM client creation, ML forecasting, prompt caching, and structured fallback."""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
import inspect
import logging
from typing import Any, Callable, Dict, List, Optional


class PromptCapacityTier(str, Enum):
    """Capacity-aware system prompt compilation tiers across model sizes."""

    COMPACT = "compact"
    STANDARD = "standard"
    FULL = "full"


_LLM_CLIENT_FACTORY: Optional[Callable[..., Any]] = None
_CREATE_CLIENT_FACTORY: Optional[Callable[..., Any]] = None
_TIMESFM_ENGINE_FACTORY: Optional[Callable[[], Any]] = None
_CACHE_PADDER_FN: Optional[Callable[..., str]] = None
_JSON_PARSER_FN: Optional[Callable[[str], Any]] = None
_STRUCTURED_FALLBACK_FN: Optional[Callable[..., Any]] = None
_VALIDATED_JSON_REPAIR_FN: Optional[Callable[..., Any]] = None
_SESSION_SCOPE_FACTORY: Optional[Callable[[], Any]] = None
_SAFE_COMMIT_FN: Optional[Callable[..., Any]] = None
_ENSURE_TABLES_FN: Optional[Callable[..., Any]] = None
_MODEL_CAPABILITIES_FN: Optional[Callable[..., Any]] = None
_VALIDATE_ROLE_HEADROOM_FN: Optional[Callable[..., Any]] = None
_RESOLVE_MAX_TOKENS_FN: Optional[Callable[..., Any]] = None
_MAKE_ROLE_CONFIG_FN: Optional[Callable[..., Any]] = None
_CANDIDATE_MODELS_FN: Optional[Callable[..., Any]] = None
_TIER_MODELS_FN: Optional[Callable[..., Any]] = None
_ROUTER_MATRIX_FN: Optional[Callable[..., Any]] = None
_EXECUTION_DISCIPLINE_FN: Optional[Callable[..., str]] = None
_ESTIMATE_TOKENS_FN: Optional[Callable[[str], int]] = None
_COMPRESS_BUNDLE_FN: Optional[Callable[..., Any]] = None
_PROMPT_COMPRESSOR_FACTORY: Optional[Callable[..., Any]] = None
_RESOLVE_PROMPT_TIER_FN: Optional[Callable[..., Any]] = None
_FILTER_TOOLS_CAPACITY_FN: Optional[Callable[..., Any]] = None
_TRADING_EVENT_STORE_FACTORY: Optional[Callable[..., Any]] = None
_ORDER_REQUEST_FACTORY: Optional[Callable[..., Any]] = None
_SIMULATED_BROKER_FACTORY: Optional[Callable[..., Any]] = None
_PIP_SIZE_FN: Optional[Callable[[str], float]] = None
_TRUNCATE_TO_BUDGET_FN: Optional[Callable[..., str]] = None
_MODEL_DISCIPLINE_FN: Optional[Callable[..., Any]] = None
_TIERED_SYSTEM_PROMPT_CLS: Any = None
_INSTRUCTION_BUDGETER_CLS: Any = None
_ADAPTIVE_THINKING_ALLOCATOR_CLS: Any = None
_CACHE_BREAKPOINT_MANAGER_CLS: Any = None
_READ_SESSION_SCOPE_FACTORY: Optional[Callable[[], Any]] = None
_WRITE_SESSION_SCOPE_FACTORY: Optional[Callable[[], Any]] = None
_HARNESS_EXPERIENCE_REPO_FACTORY: Optional[Callable[..., Any]] = None


def register_llm_client_factory(fn: Callable[..., Any]) -> None:
    global _LLM_CLIENT_FACTORY
    _LLM_CLIENT_FACTORY = fn


def get_llm_client_for_task(task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
    if _LLM_CLIENT_FACTORY is None:
        return None
    return _LLM_CLIENT_FACTORY(task_role, settings)


def register_create_client_factory(fn: Callable[..., Any]) -> None:
    global _CREATE_CLIENT_FACTORY
    _CREATE_CLIENT_FACTORY = fn


def create_llm_client(*args: Any, **kwargs: Any) -> Any:
    if _CREATE_CLIENT_FACTORY is None:
        raise RuntimeError("create_client factory not registered in domain.ports.runtime_ports")
    return _CREATE_CLIENT_FACTORY(*args, **kwargs)


def register_timesfm_engine_factory(fn: Callable[[], Any]) -> None:
    global _TIMESFM_ENGINE_FACTORY
    _TIMESFM_ENGINE_FACTORY = fn


def get_timesfm_engine() -> Any:
    if _TIMESFM_ENGINE_FACTORY is None:
        return None
    return _TIMESFM_ENGINE_FACTORY()


def register_cache_breakpoint_padder(fn: Callable[..., str]) -> None:
    global _CACHE_PADDER_FN
    _CACHE_PADDER_FN = fn


def pad_system_prompt_to_threshold(text: str, task_role: str = "", **kwargs: Any) -> str:
    if _CACHE_PADDER_FN is None:
        return text
    return _CACHE_PADDER_FN(text, task_role=task_role, **kwargs)


def register_json_extractor(fn: Callable[[str], Any]) -> None:
    global _JSON_PARSER_FN
    _JSON_PARSER_FN = fn


def extract_and_parse_json(text: str) -> Any:
    if _JSON_PARSER_FN is None:
        import json

        return json.loads(text)
    return _JSON_PARSER_FN(text)


def register_structured_fallback_runner(fn: Callable[..., Any]) -> None:
    global _STRUCTURED_FALLBACK_FN
    _STRUCTURED_FALLBACK_FN = fn


def get_structured_fallback_runner() -> Optional[Callable[..., Any]]:
    return _STRUCTURED_FALLBACK_FN


def register_validated_json_repair(fn: Callable[..., Any]) -> None:
    global _VALIDATED_JSON_REPAIR_FN
    _VALIDATED_JSON_REPAIR_FN = fn


async def invoke_validated_json_with_repair(**kwargs: Any) -> Any:
    if _VALIDATED_JSON_REPAIR_FN is None:
        raise RuntimeError("validated_json_repair port not registered")
    return await _VALIDATED_JSON_REPAIR_FN(**kwargs)


def register_db_session_scope_factory(fn: Callable[[], Any]) -> None:
    global _SESSION_SCOPE_FACTORY
    _SESSION_SCOPE_FACTORY = fn


def get_db_session_scope() -> Any:
    if _SESSION_SCOPE_FACTORY is None:
        raise RuntimeError("DB session scope factory not registered in domain.ports.runtime_ports")
    return _SESSION_SCOPE_FACTORY()


def register_safe_commit_fn(fn: Callable[..., Any]) -> None:
    global _SAFE_COMMIT_FN
    _SAFE_COMMIT_FN = fn


async def commit_session(session: Any) -> None:
    """Commit a session via registered safe_commit or session.commit()."""
    if session is None:
        return
    if _SAFE_COMMIT_FN is not None:
        res = _SAFE_COMMIT_FN(session)
        if inspect.isawaitable(res):
            await res
        return
    res = session.commit()
    if inspect.isawaitable(res):
        await res


def register_ensure_tables_fn(fn: Callable[..., Any]) -> None:
    global _ENSURE_TABLES_FN
    _ENSURE_TABLES_FN = fn


async def ensure_db_tables() -> None:
    if _ENSURE_TABLES_FN is None:
        return
    res = _ENSURE_TABLES_FN()
    if inspect.isawaitable(res):
        await res


_CHECK_DB_CONN_FN: Optional[Callable[..., Any]] = None


def register_check_db_connectivity_fn(fn: Callable[..., Any]) -> None:
    global _CHECK_DB_CONN_FN
    _CHECK_DB_CONN_FN = fn


async def check_db_connectivity() -> None:
    if _CHECK_DB_CONN_FN is None:
        return
    res = _CHECK_DB_CONN_FN()
    if inspect.isawaitable(res):
        await res


def register_provider_capability_ports(
    *,
    get_capabilities: Callable[..., Any],
    validate_headroom: Callable[..., Any],
    resolve_max_tokens: Callable[..., Any],
    make_role_config: Callable[..., Any],
    get_candidates: Callable[..., Any],
    get_tiers: Callable[..., Any],
    get_matrix: Callable[..., Any],
) -> None:
    global _MODEL_CAPABILITIES_FN, _VALIDATE_ROLE_HEADROOM_FN, _RESOLVE_MAX_TOKENS_FN
    global _MAKE_ROLE_CONFIG_FN, _CANDIDATE_MODELS_FN, _TIER_MODELS_FN, _ROUTER_MATRIX_FN
    _MODEL_CAPABILITIES_FN = get_capabilities
    _VALIDATE_ROLE_HEADROOM_FN = validate_headroom
    _RESOLVE_MAX_TOKENS_FN = resolve_max_tokens
    _MAKE_ROLE_CONFIG_FN = make_role_config
    _CANDIDATE_MODELS_FN = get_candidates
    _TIER_MODELS_FN = get_tiers
    _ROUTER_MATRIX_FN = get_matrix


def get_model_capabilities(*args: Any, **kwargs: Any) -> Any:
    if _MODEL_CAPABILITIES_FN is None:
        raise RuntimeError("model_capabilities port not registered")
    return _MODEL_CAPABILITIES_FN(*args, **kwargs)


def validate_role_token_headroom(*args: Any, **kwargs: Any) -> Any:
    if _VALIDATE_ROLE_HEADROOM_FN is None:
        raise RuntimeError("validate_role_token_headroom port not registered")
    return _VALIDATE_ROLE_HEADROOM_FN(*args, **kwargs)


def resolve_effective_max_tokens(*args: Any, **kwargs: Any) -> Any:
    if _RESOLVE_MAX_TOKENS_FN is None:
        raise RuntimeError("resolve_effective_max_tokens port not registered")
    return _RESOLVE_MAX_TOKENS_FN(*args, **kwargs)


def make_role_config(*args: Any, **kwargs: Any) -> Any:
    if _MAKE_ROLE_CONFIG_FN is None:
        raise RuntimeError("make_role_config port not registered")
    return _MAKE_ROLE_CONFIG_FN(*args, **kwargs)


def get_candidate_models(*args: Any, **kwargs: Any) -> List[Any]:
    if _CANDIDATE_MODELS_FN is None:
        return []
    return _CANDIDATE_MODELS_FN(*args, **kwargs)


def get_tier_models(*args: Any, **kwargs: Any) -> List[Any]:
    if _TIER_MODELS_FN is None:
        return []
    return _TIER_MODELS_FN(*args, **kwargs)


def get_router_matrix(*args: Any, **kwargs: Any) -> Dict[str, Any]:
    if _ROUTER_MATRIX_FN is None:
        return {}
    return _ROUTER_MATRIX_FN(*args, **kwargs)


def register_prompt_ports(
    *,
    execution_discipline: Callable[..., str],
    estimate_tokens: Callable[[str], int],
    compress_bundle: Callable[..., Any],
    compressor_factory: Optional[Callable[..., Any]] = None,
    resolve_tier: Callable[..., Any],
    filter_tools: Callable[..., Any],
) -> None:
    global _EXECUTION_DISCIPLINE_FN, _ESTIMATE_TOKENS_FN, _COMPRESS_BUNDLE_FN, _PROMPT_COMPRESSOR_FACTORY
    global _RESOLVE_PROMPT_TIER_FN, _FILTER_TOOLS_CAPACITY_FN
    _EXECUTION_DISCIPLINE_FN = execution_discipline
    _ESTIMATE_TOKENS_FN = estimate_tokens
    _COMPRESS_BUNDLE_FN = compress_bundle
    _PROMPT_COMPRESSOR_FACTORY = compressor_factory
    _RESOLVE_PROMPT_TIER_FN = resolve_tier
    _FILTER_TOOLS_CAPACITY_FN = filter_tools


def get_universal_execution_discipline(*args: Any, **kwargs: Any) -> str:
    if _EXECUTION_DISCIPLINE_FN is None:
        return ""
    return _EXECUTION_DISCIPLINE_FN(*args, **kwargs)


def estimate_tokens(text: str) -> int:
    if _ESTIMATE_TOKENS_FN is None:
        return max(1, len(text) // 4) if text else 0
    return _ESTIMATE_TOKENS_FN(text)


def compress_prompt_bundle(*args: Any, **kwargs: Any) -> Any:
    if _COMPRESS_BUNDLE_FN is None:
        raise RuntimeError("compress_prompt_bundle port not registered")
    return _COMPRESS_BUNDLE_FN(*args, **kwargs)


def create_prompt_compressor(settings: Optional[Dict[str, Any]] = None) -> Any:
    if _PROMPT_COMPRESSOR_FACTORY is None:
        raise RuntimeError("prompt_compressor_factory port not registered")
    return _PROMPT_COMPRESSOR_FACTORY(settings)


def resolve_prompt_capacity_tier(*args: Any, **kwargs: Any) -> PromptCapacityTier:
    if _RESOLVE_PROMPT_TIER_FN is None:
        return PromptCapacityTier.STANDARD
    return _RESOLVE_PROMPT_TIER_FN(*args, **kwargs)


def filter_tool_schemas_for_capacity(*args: Any, **kwargs: Any) -> Any:
    if _FILTER_TOOLS_CAPACITY_FN is None:
        return args[0] if args else []
    return _FILTER_TOOLS_CAPACITY_FN(*args, **kwargs)


def register_execution_runtime_ports(
    *,
    event_store_factory: Callable[..., Any],
    order_request_factory: Callable[..., Any],
    simulated_broker_factory: Callable[..., Any],
    pip_size_fn: Optional[Callable[[str], float]] = None,
) -> None:
    global _TRADING_EVENT_STORE_FACTORY, _ORDER_REQUEST_FACTORY, _SIMULATED_BROKER_FACTORY, _PIP_SIZE_FN
    _TRADING_EVENT_STORE_FACTORY = event_store_factory
    _ORDER_REQUEST_FACTORY = order_request_factory
    _SIMULATED_BROKER_FACTORY = simulated_broker_factory
    _PIP_SIZE_FN = pip_size_fn


def get_trading_event_store(*args: Any, **kwargs: Any) -> Any:
    if _TRADING_EVENT_STORE_FACTORY is None:
        return None
    return _TRADING_EVENT_STORE_FACTORY(*args, **kwargs)


def create_order_request(*args: Any, **kwargs: Any) -> Any:
    if _ORDER_REQUEST_FACTORY is None:
        raise RuntimeError("order_request_factory not registered")
    return _ORDER_REQUEST_FACTORY(*args, **kwargs)


def create_simulated_broker_adapter(*args: Any, **kwargs: Any) -> Any:
    if _SIMULATED_BROKER_FACTORY is None:
        raise RuntimeError("simulated_broker_factory not registered")
    return _SIMULATED_BROKER_FACTORY(*args, **kwargs)


def get_pip_size(symbol: str) -> float:
    if _PIP_SIZE_FN is not None:
        return _PIP_SIZE_FN(symbol)
    sym = symbol.upper()
    if "JPY" in sym:
        return 0.01
    if "XAU" in sym or "GOLD" in sym:
        return 0.1
    return 0.0001


def register_extended_prompt_and_db_ports(
    *,
    truncate_to_budget_fn: Callable[..., str],
    model_discipline_fn: Callable[..., Any],
    tiered_system_prompt_cls: Any,
    instruction_budgeter_cls: Any,
    adaptive_thinking_allocator_cls: Any,
    cache_breakpoint_manager_cls: Any,
    read_session_scope_factory: Callable[[], Any],
    write_session_scope_factory: Callable[[], Any],
    harness_experience_repo_factory: Callable[..., Any],
) -> None:
    global _TRUNCATE_TO_BUDGET_FN, _MODEL_DISCIPLINE_FN, _TIERED_SYSTEM_PROMPT_CLS
    global _INSTRUCTION_BUDGETER_CLS, _ADAPTIVE_THINKING_ALLOCATOR_CLS, _CACHE_BREAKPOINT_MANAGER_CLS
    global _READ_SESSION_SCOPE_FACTORY, _WRITE_SESSION_SCOPE_FACTORY, _HARNESS_EXPERIENCE_REPO_FACTORY
    _TRUNCATE_TO_BUDGET_FN = truncate_to_budget_fn
    _MODEL_DISCIPLINE_FN = model_discipline_fn
    _TIERED_SYSTEM_PROMPT_CLS = tiered_system_prompt_cls
    _INSTRUCTION_BUDGETER_CLS = instruction_budgeter_cls
    _ADAPTIVE_THINKING_ALLOCATOR_CLS = adaptive_thinking_allocator_cls
    _CACHE_BREAKPOINT_MANAGER_CLS = cache_breakpoint_manager_cls
    _READ_SESSION_SCOPE_FACTORY = read_session_scope_factory
    _WRITE_SESSION_SCOPE_FACTORY = write_session_scope_factory
    _HARNESS_EXPERIENCE_REPO_FACTORY = harness_experience_repo_factory


def truncate_to_budget(text: str, max_tokens: int, **kwargs: Any) -> str:
    if _TRUNCATE_TO_BUDGET_FN is None:
        return text[: max_tokens * 4]
    return _TRUNCATE_TO_BUDGET_FN(text, max_tokens, **kwargs)


def get_model_discipline(*args: Any, **kwargs: Any) -> Any:
    if _MODEL_DISCIPLINE_FN is None:
        return None
    return _MODEL_DISCIPLINE_FN(*args, **kwargs)


def create_tiered_system_prompt(*args: Any, **kwargs: Any) -> Any:
    if _TIERED_SYSTEM_PROMPT_CLS is None:
        raise RuntimeError("TieredSystemPrompt port not registered")
    return _TIERED_SYSTEM_PROMPT_CLS(*args, **kwargs)


def create_instruction_budgeter(*args: Any, **kwargs: Any) -> Any:
    if _INSTRUCTION_BUDGETER_CLS is None:
        raise RuntimeError("InstructionBudgeter port not registered")
    return _INSTRUCTION_BUDGETER_CLS(*args, **kwargs)


def get_instruction_budgeter_cls() -> Any:
    if _INSTRUCTION_BUDGETER_CLS is None:
        raise RuntimeError("InstructionBudgeter port not registered")
    return _INSTRUCTION_BUDGETER_CLS


def get_adaptive_thinking_allocator() -> Any:
    if _ADAPTIVE_THINKING_ALLOCATOR_CLS is None:
        raise RuntimeError("PerSymbolAdaptiveThinkingAllocator port not registered")
    return _ADAPTIVE_THINKING_ALLOCATOR_CLS


def get_cache_breakpoint_manager() -> Any:
    if _CACHE_BREAKPOINT_MANAGER_CLS is None:
        raise RuntimeError("CacheBreakpointManager port not registered")
    return _CACHE_BREAKPOINT_MANAGER_CLS


def get_read_session_scope() -> Any:
    if _READ_SESSION_SCOPE_FACTORY is None:
        return get_db_session_scope()
    return _READ_SESSION_SCOPE_FACTORY()


def get_write_session_scope() -> Any:
    if _WRITE_SESSION_SCOPE_FACTORY is None:
        return get_db_session_scope()
    return _WRITE_SESSION_SCOPE_FACTORY()


def get_harness_experience_repo(session: Any) -> Any:
    if _HARNESS_EXPERIENCE_REPO_FACTORY is None:
        raise RuntimeError("HarnessExperienceRepository port not registered")
    return _HARNESS_EXPERIENCE_REPO_FACTORY(session)


_COMPILE_SYSTEM_PROMPT_CAPACITY_FN: Optional[Callable[..., Any]] = None
_STRIP_CACHE_ANCHOR_FN: Optional[Callable[..., str]] = None
_EMBEDDING_FN: Optional[Callable[..., Any]] = None
_MT5_CLIENT_FACTORY: Optional[Callable[..., Any]] = None


def register_compile_system_prompt_capacity_fn(fn: Callable[..., Any]) -> None:
    global _COMPILE_SYSTEM_PROMPT_CAPACITY_FN
    _COMPILE_SYSTEM_PROMPT_CAPACITY_FN = fn


def register_strip_cache_anchor_fn(fn: Callable[..., str]) -> None:
    global _STRIP_CACHE_ANCHOR_FN
    _STRIP_CACHE_ANCHOR_FN = fn


def compile_system_prompt_for_capacity(*args: Any, **kwargs: Any) -> Any:
    if _COMPILE_SYSTEM_PROMPT_CAPACITY_FN is None:
        return args[0] if args else kwargs.get("system_prompt", "")
    return _COMPILE_SYSTEM_PROMPT_CAPACITY_FN(*args, **kwargs)


def strip_cache_anchor_padding(text: str, *args: Any, **kwargs: Any) -> str:
    if _STRIP_CACHE_ANCHOR_FN is None:
        return text
    return _STRIP_CACHE_ANCHOR_FN(text, *args, **kwargs)


def register_embedding_fn(fn: Callable[..., Any]) -> None:
    global _EMBEDDING_FN
    _EMBEDDING_FN = fn


async def generate_gemini_embedding(*args: Any, **kwargs: Any) -> Any:
    if _EMBEDDING_FN is None:
        return None
    res = _EMBEDDING_FN(*args, **kwargs)
    if inspect.isawaitable(res):
        return await res
    return res


def register_mt5_client_factory(fn: Callable[..., Any]) -> None:
    global _MT5_CLIENT_FACTORY
    _MT5_CLIENT_FACTORY = fn


def create_mt5_client(*args: Any, **kwargs: Any) -> Any:
    if _MT5_CLIENT_FACTORY is None:
        return None
    return _MT5_CLIENT_FACTORY(*args, **kwargs)


_COMPRESS_TOOL_PAYLOAD_FN: Optional[Callable[..., Any]] = None
_DATA_FEED_BREAKER_FN: Optional[Callable[..., Any]] = None
_RESOLVE_TASK_CLIENT_FN: Optional[Callable[..., Any]] = None
_CRYPTO_ORDERBOOK_FN: Optional[Callable[..., Any]] = None
_SOVEREIGN_SPREADS_FN: Optional[Callable[..., Any]] = None
_GOLD_RADAR_FN: Optional[Callable[..., Any]] = None
_BRENT_PRICE_FN: Optional[Callable[..., Any]] = None
_COST_TRACKER_CLS: Any = None
_QUANTIZED_ALLOCATOR_CLS: Any = None
_BUILD_TIERED_PROMPT_FN: Optional[Callable[..., Any]] = None


def register_prefetch_and_stage_ports(
    *,
    compress_tool_payload_fn: Callable[..., Any],
    data_feed_breaker_fn: Callable[..., Any],
    resolve_task_client_fn: Callable[..., Any],
    crypto_orderbook_fn: Callable[..., Any],
    sovereign_spreads_fn: Callable[..., Any],
    gold_radar_fn: Callable[..., Any],
    brent_price_fn: Callable[..., Any],
    cost_tracker_cls: Any,
    quantized_allocator_cls: Any,
    build_tiered_prompt_fn: Callable[..., Any],
) -> None:
    global _COMPRESS_TOOL_PAYLOAD_FN, _DATA_FEED_BREAKER_FN, _RESOLVE_TASK_CLIENT_FN
    global _CRYPTO_ORDERBOOK_FN, _SOVEREIGN_SPREADS_FN, _GOLD_RADAR_FN, _BRENT_PRICE_FN
    global _COST_TRACKER_CLS, _QUANTIZED_ALLOCATOR_CLS, _BUILD_TIERED_PROMPT_FN
    _COMPRESS_TOOL_PAYLOAD_FN = compress_tool_payload_fn
    _DATA_FEED_BREAKER_FN = data_feed_breaker_fn
    _RESOLVE_TASK_CLIENT_FN = resolve_task_client_fn
    _CRYPTO_ORDERBOOK_FN = crypto_orderbook_fn
    _SOVEREIGN_SPREADS_FN = sovereign_spreads_fn
    _GOLD_RADAR_FN = gold_radar_fn
    _BRENT_PRICE_FN = brent_price_fn
    _COST_TRACKER_CLS = cost_tracker_cls
    _QUANTIZED_ALLOCATOR_CLS = quantized_allocator_cls
    _BUILD_TIERED_PROMPT_FN = build_tiered_prompt_fn


async def rollback_session(session: Any) -> None:
    if session is None:
        return
    res = session.rollback()
    if inspect.isawaitable(res):
        await res


def compress_tool_payload(data: Any, *args: Any, **kwargs: Any) -> Any:
    if _COMPRESS_TOOL_PAYLOAD_FN is None:
        return data
    return _COMPRESS_TOOL_PAYLOAD_FN(data, *args, **kwargs)


def get_data_feed_circuit_breaker() -> Any:
    if _DATA_FEED_BREAKER_FN is None:
        return None
    return _DATA_FEED_BREAKER_FN()


def resolve_task_client_or_fallback(*args: Any, **kwargs: Any) -> Any:
    if _RESOLVE_TASK_CLIENT_FN is None:
        return kwargs.get("fallback")
    return _RESOLVE_TASK_CLIENT_FN(*args, **kwargs)


async def fetch_crypto_orderbook_snapshot(symbol: str) -> Any:
    if _CRYPTO_ORDERBOOK_FN is None:
        return None
    return await _CRYPTO_ORDERBOOK_FN(symbol)


async def get_sovereign_yield_spreads(session: Any = None) -> Any:
    if _SOVEREIGN_SPREADS_FN is None:
        return {}
    return await _SOVEREIGN_SPREADS_FN(session=session)


async def fetch_gold_physical_radar() -> Any:
    if _GOLD_RADAR_FN is None:
        return None
    return await _GOLD_RADAR_FN()


async def get_brent_crude_price() -> Any:
    if _BRENT_PRICE_FN is None:
        return None
    return await _BRENT_PRICE_FN()


def get_cost_tracker_cls() -> Any:
    return _COST_TRACKER_CLS


def get_quantized_thinking_allocator_cls() -> Any:
    return _QUANTIZED_ALLOCATOR_CLS


def build_tiered_prompt(*args: Any, **kwargs: Any) -> Any:
    if _BUILD_TIERED_PROMPT_FN is None:
        return args[0] if args else ""
    return _BUILD_TIERED_PROMPT_FN(*args, **kwargs)


_CLAMP_THINKING_FN: Optional[Callable[..., int]] = None
_CLAUDE_RATE_LIMITER_CLS: Any = None


def register_stage_extra_ports(
    *,
    clamp_thinking_fn: Callable[..., int],
    claude_rate_limiter_cls: Any,
) -> None:
    global _CLAMP_THINKING_FN, _CLAUDE_RATE_LIMITER_CLS
    _CLAMP_THINKING_FN = clamp_thinking_fn
    _CLAUDE_RATE_LIMITER_CLS = claude_rate_limiter_cls


def clamp_thinking_budget_to_answer_room(target_budget: int, *args: Any, **kwargs: Any) -> int:
    if _CLAMP_THINKING_FN is None:
        return target_budget
    return _CLAMP_THINKING_FN(target_budget, *args, **kwargs)


def get_claude_rate_limiter_cls() -> Any:
    return _CLAUDE_RATE_LIMITER_CLS


get_client_for_task = get_llm_client_for_task
get_cache_breakpoint_manager_cls = get_cache_breakpoint_manager
get_trading_event_store_cls = get_trading_event_store
get_adaptive_thinking_allocator_cls = get_adaptive_thinking_allocator


def resolve_native_decision_client(
    *,
    settings: Mapping[str, Any] | None,
    model_gateway: Any = None,
    primary_client: Any = None,
    gateway_role: str = "decision_trigger_validator",
    task_role: str = "decision_trigger_validator",
    fallback_decision_role: str | None = None,
    require_vision: bool = False,
) -> Any:
    """Resolve explicit/gateway/configured native Decision client failing closed on mock gateways."""

    def _is_eligible(candidate: Any) -> bool:
        if getattr(candidate, "supports_native_decisions", False) is not True:
            return False
        if require_vision and getattr(candidate, "supports_vision", True) is False:
            return False
        return callable(getattr(candidate, "classify_json", None))

    if primary_client is not None and callable(getattr(primary_client, "classify_json", None)):
        return primary_client
    roles_to_try: list[str] = []
    for role_cand in (gateway_role, task_role, fallback_decision_role):
        if role_cand and role_cand not in roles_to_try:
            roles_to_try.append(role_cand)

    if model_gateway is not None:
        for role_name in roles_to_try:
            for method_name in ("resolve_client_for_role", "resolve_client_with_fallback"):
                resolver = getattr(model_gateway, method_name, None)
                if callable(resolver):
                    try:
                        candidate = resolver(role_name, settings=settings)
                        if _is_eligible(candidate):
                            return candidate
                    except Exception as exc:
                        logging.getLogger(__name__).debug(
                            "Model gateway %s failed for %s: %s", method_name, role_name, exc
                        )
                        continue
    if isinstance(settings, Mapping) and isinstance(settings.get("llm"), Mapping):
        for role_name in roles_to_try:
            if role_name == gateway_role and gateway_role != task_role:
                continue
            try:
                candidate = get_llm_client_for_task(role_name, dict(settings))
                if _is_eligible(candidate):
                    return candidate
            except Exception as exc:
                logging.getLogger(__name__).debug("Decision role %s fallback skipped: %s", role_name, exc)
                continue
    return None


def resolve_secondary_decision_client(
    *,
    settings: Mapping[str, Any] | None,
    primary_client: Any,
    task_role: str,
    secondary_model: str,
) -> Any | None:
    """Resolve explicit secondary native Decision client, failing closed to None on same-model/error."""
    if not isinstance(settings, Mapping) or not isinstance(settings.get("llm"), Mapping):
        return None
    primary_mod = (
        str(getattr(primary_client, "model", None) or getattr(primary_client, "model_name", None) or "").strip().lower()
    )
    sec_mod = secondary_model.strip()
    if not sec_mod or primary_mod == sec_mod.lower():
        return None
    try:
        return create_llm_client(sec_mod, dict(settings), {"task_role": task_role})
    except Exception:
        return None


def get_prompt_compressor_factory() -> Any:
    return _PROMPT_COMPRESSOR_FACTORY
