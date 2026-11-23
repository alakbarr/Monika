# ==============================================================================
# File: infrastructure/adapters/graph_runtime_adapter.py
# ==============================================================================

"""
Concrete Infrastructure Adapter for GraphRuntimePort (PR R3.5 Slice D2).

Bridges `application/graph/**` to non-database infrastructure modules:
LLM factory role resolution, model capability/timeout calculation, context usage
tracking, local SQLite checkpointing, and operator notification delivery.
"""

from __future__ import annotations

from typing import Mapping, Optional

from monika.domain.ports.graph_runtime_port import GraphEffectiveRoleParams, GraphRuntimePort
from monika.domain.ports.llm import LlmPort
from monika.domain.ports.llm_runtime_port import LlmRuntimePort
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.domain.ports.notification_port import NotificationPort
from monika.infrastructure.graph.checkpointers import sqlite_checkpointer as _sqlite_cp_mod
from monika.infrastructure.llm import context_tracker as _context_tracker_mod
from monika.infrastructure.notifications import telegram_notifier as _telegram_notifier_mod
from monika.infrastructure.providers import capabilities as _capabilities_mod
from monika.infrastructure.providers import llm_factory as _llm_factory


class InfrastructureGraphRuntimeAdapter(GraphRuntimePort):
    """Concrete runtime adapter wrapping non-DB infrastructure helpers for graph nodes."""

    def __init__(
        self,
        *,
        model_provider_port: Optional[ModelProviderGatewayPort] = None,
        notification_port: Optional[NotificationPort] = None,
        llm_runtime_port: Optional[LlmRuntimePort] = None,
    ) -> None:
        self._model_provider_port = model_provider_port
        self._notification_port = notification_port
        self._llm_runtime_port = llm_runtime_port

    def get_client_for_task(
        self,
        task_role: str,
        settings: Optional[Mapping[str, object]] = None,
    ) -> Optional[LlmPort]:
        cfg = dict(settings) if settings is not None else {}
        if self._model_provider_port is not None:
            try:
                return self._model_provider_port.resolve_client_for_role(task_role, cfg)
            except RuntimeError:
                return None
        return _llm_factory.get_client_for_task(task_role, cfg)

    def resolve_effective_role_params(
        self,
        *,
        task_role: Optional[str],
        model_name: str,
        provider_name: str,
        role_config: Mapping[str, object],
        thinking_level: Optional[str],
        settings: Optional[Mapping[str, object]] = None,
        min_answer_tokens: int = 1024,
    ) -> GraphEffectiveRoleParams:
        resolved = _capabilities_mod.resolve_effective_role_params(
            task_role=task_role,
            model_name=model_name,
            provider_name=provider_name,
            role_config=dict(role_config),
            thinking_level=thinking_level,
            settings=dict(settings) if settings is not None else None,
            min_answer_tokens=min_answer_tokens,
        )
        return GraphEffectiveRoleParams(
            raw_max_tokens=int(resolved.raw_max_tokens),
            effective_max_tokens=int(resolved.effective_max_tokens),
            thinking_level=str(resolved.thinking_level),
            thinking_budget=int(resolved.thinking_budget),
            canonical_role=str(resolved.canonical_role),
        )

    def resolve_stale_timeout_floor(
        self,
        *,
        model_name: Optional[str] = None,
        default_timeout: float = 30.0,
        thinking_level: Optional[str] = None,
        thinking_budget: Optional[int] = None,
        supports_native_thinking: Optional[bool] = None,
    ) -> float:
        return float(
            _capabilities_mod.resolve_stale_timeout_floor(
                model_name=model_name,
                default_timeout=default_timeout,
                thinking_level=thinking_level,
                thinking_budget=thinking_budget,
                supports_native_thinking=supports_native_thinking,
            )
        )

    def record_context_usage(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        step: str,
    ) -> None:
        _context_tracker_mod.get_context_tracker().record_usage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            step=step,
        )

    def create_checkpoint_saver(self, db_path: str) -> object:
        if self._llm_runtime_port is not None:
            return self._llm_runtime_port.create_graph_checkpoint_saver(db_path)
        return _sqlite_cp_mod.SqliteCheckpointSaver(db_path=db_path)

    async def send_info(self, message: str) -> None:
        if self._notification_port is not None:
            await self._notification_port.send_info(message)
            return
        notifier = _telegram_notifier_mod.AgentNotifier()
        await notifier.send_info(message)

    async def send_warning(self, message: str) -> None:
        if self._notification_port is not None:
            await self._notification_port.send_warning(message)
            return
        notifier = _telegram_notifier_mod.AgentNotifier()
        await notifier.send_warning(message)

    async def send_critical(self, message: str) -> None:
        if self._notification_port is not None:
            await self._notification_port.send_critical(message)
            return
        notifier = _telegram_notifier_mod.AgentNotifier()
        await notifier.send_critical(message)

    async def send_trade_proposal(
        self,
        message: str,
        *,
        analysis_id: int,
    ) -> None:
        if self._notification_port is not None:
            await self._notification_port.send_proposal(message, analysis_id=analysis_id)
            return
        notifier_cls = _telegram_notifier_mod.AgentNotifier
        notifier = notifier_cls()
        keyboard = notifier_cls.build_trade_proposal_keyboard(analysis_id)
        await notifier.send_proposal(message, reply_markup=keyboard)


__all__ = ["InfrastructureGraphRuntimeAdapter"]
