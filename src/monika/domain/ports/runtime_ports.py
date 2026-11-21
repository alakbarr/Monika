"""Domain runtime ports for LLM client creation, ML forecasting, prompt caching, and structured fallback."""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

_LLM_CLIENT_FACTORY: Optional[Callable[..., Any]] = None
_TIMESFM_ENGINE_FACTORY: Optional[Callable[[], Any]] = None
_CACHE_PADDER_FN: Optional[Callable[..., str]] = None
_JSON_PARSER_FN: Optional[Callable[[str], Any]] = None
_STRUCTURED_FALLBACK_FN: Optional[Callable[..., Any]] = None
_SESSION_SCOPE_FACTORY: Optional[Callable[[], Any]] = None


def register_llm_client_factory(fn: Callable[..., Any]) -> None:
    global _LLM_CLIENT_FACTORY
    _LLM_CLIENT_FACTORY = fn


def get_llm_client_for_task(task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
    if _LLM_CLIENT_FACTORY is None:
        return None
    return _LLM_CLIENT_FACTORY(task_role, settings)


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


_VALIDATED_JSON_REPAIR_FN: Optional[Callable[..., Any]] = None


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
