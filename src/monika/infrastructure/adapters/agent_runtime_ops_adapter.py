# ==============================================================================
# File: infrastructure/adapters/agent_runtime_ops_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for `AgentRuntimeOpsPort` (PR R3.5 Slice D4)."""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort
from monika.domain.ports.notifier import NotifierPort
from monika.domain.ports.runtime_ports import PromptCapacityTier


class InfrastructureAgentRuntimeOpsAdapter(AgentRuntimeOpsPort):
    """Concrete adapter bridging non-DB agent runtime, harness, startup-check, and monitor ops."""

    def resolve_prompt_capacity_tier(
        self,
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
    ) -> PromptCapacityTier:
        from monika.infrastructure.llm import prompt_tiers as pt_mod

        cfg = settings if isinstance(settings, dict) else (dict(settings) if settings is not None else None)
        return pt_mod.resolve_prompt_capacity_tier(
            model_name=model_name,
            provider_name=provider_name,
            settings=cfg,
        )

    def resolve_compact_tool_budget_if_needed(
        self,
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
        explicit_cap: Optional[int] = None,
    ) -> Optional[int]:
        from monika.infrastructure.llm import prompt_tiers as pt_mod

        clean_mod = str(model_name or "").strip().lower()
        cfg = settings if isinstance(settings, dict) else (dict(settings) if settings is not None else None)
        tier = pt_mod.resolve_prompt_capacity_tier(
            model_name=model_name or "",
            provider_name=provider_name or "",
            settings=cfg,
        )
        if tier == pt_mod.PromptCapacityTier.COMPACT or bool(pt_mod._STRICT_EIGHT_TOOL_TAG_RE.search(clean_mod)):
            return int(
                pt_mod.resolve_adaptive_compact_tool_budget(
                    model_name=model_name or "",
                    provider_name=provider_name or "",
                    settings=cfg,
                    explicit_cap=explicit_cap,
                )
            )
        return None

    def compile_system_prompt_for_capacity(
        self,
        system_prompt: str,
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
        tier: Optional[PromptCapacityTier] = None,
    ) -> str:
        from monika.infrastructure.llm import prompt_tiers as pt_mod

        cfg = settings if isinstance(settings, dict) else (dict(settings) if settings is not None else None)
        return str(
            pt_mod.compile_system_prompt_for_capacity(
                system_prompt,
                model_name=model_name,
                provider_name=provider_name,
                settings=cfg,
                tier=tier,
            )
        )

    def filter_tool_schemas_for_capacity(
        self,
        tools: Sequence[Mapping[str, object]],
        *,
        model_name: str,
        provider_name: str = "",
        settings: Optional[Mapping[str, object]] = None,
        priority_names: Optional[Sequence[str]] = None,
        task_role: Optional[str] = None,
        domain_profile: Optional[str] = None,
    ) -> list[dict[str, object]]:
        from monika.infrastructure.llm import prompt_tiers as pt_mod

        cfg = settings if isinstance(settings, dict) else (dict(settings) if settings is not None else None)
        raw_tools: list[dict[str, Any]] = [dict(t) for t in tools]
        filtered = pt_mod.filter_tool_schemas_for_capacity(
            raw_tools,
            model_name=model_name,
            provider_name=provider_name,
            settings=cfg,
            priority_names=priority_names,
            task_role=task_role,
            domain_profile=domain_profile,
        )
        return [dict(item) for item in filtered]

    def create_context_compaction_engine(
        self,
        *,
        settings: Mapping[str, object],
        domain_profile: str,
    ) -> object:
        from monika.infrastructure.llm import context_compaction as cc_mod

        cfg = settings if isinstance(settings, dict) else dict(settings)
        return cc_mod.ContextCompactionEngine(cfg, domain_profile=domain_profile)

    def get_adaptive_thinking_role_sets(self) -> tuple[frozenset[str], frozenset[str]]:
        from monika.infrastructure.llm import adaptive_thinking as at_mod

        alloc = at_mod.PerSymbolAdaptiveThinkingAllocator
        return (frozenset(alloc.ROLE_BASE_BUDGETS.keys()), frozenset(alloc.ZERO_THINKING_ROLES))

    def resolve_turn_thinking_budget(
        self,
        *,
        turn: int,
        called_tools: object,
        base_thinking: str,
        is_agentic: bool = True,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
    ) -> int:
        from monika.infrastructure.llm import adaptive_thinking as at_mod

        return int(
            at_mod.resolve_turn_thinking_budget(
                turn=turn,
                called_tools=called_tools,
                base_thinking=base_thinking,
                is_agentic=is_agentic,
                domain_profile=domain_profile,
                task_role=task_role,
            )
        )

    def resolve_effective_max_tokens(
        self,
        *,
        model_name: str,
        provider_name: str,
        requested_max_tokens: Optional[int],
        thinking_budget: int,
        thinking_level: str,
        settings: Optional[Mapping[str, object]] = None,
        min_answer_headroom: int = 1024,
        max_tokens_includes_thinking: bool = False,
    ) -> int:
        from monika.infrastructure.providers import capabilities as caps_mod

        cfg = settings if isinstance(settings, dict) else (dict(settings) if settings is not None else None)
        return int(
            caps_mod.resolve_effective_max_tokens(
                model_name=model_name,
                provider_name=provider_name,
                requested_max_tokens=requested_max_tokens,
                thinking_budget=thinking_budget,
                thinking_level=thinking_level,
                settings=cfg,
                min_answer_headroom=min_answer_headroom,
                max_tokens_includes_thinking=max_tokens_includes_thinking,
            )
        )

    def clamp_thinking_budget_to_answer_room(
        self,
        budget: int,
        max_tokens: int,
        *,
        min_answer_tokens: int = 1024,
    ) -> int:
        from monika.infrastructure.llm import adaptive_thinking as at_mod

        return int(
            at_mod.clamp_thinking_budget_to_answer_room(
                budget,
                max_tokens,
                min_answer_tokens=min_answer_tokens,
            )
        )

    def validate_role_token_headroom(self, settings: Mapping[str, object]) -> dict[str, object]:
        from monika.infrastructure.providers import capabilities as caps_mod

        cfg = settings if isinstance(settings, dict) else dict(settings)
        report = caps_mod.validate_role_token_headroom(cfg)
        return dict(report) if isinstance(report, Mapping) else {}

    def create_llm_factory(self, settings: Mapping[str, object]) -> object:
        from monika.infrastructure.providers import llm_factory as lf_mod

        cfg = settings if isinstance(settings, dict) else dict(settings)
        return lf_mod.LLMFactory(cfg)

    def resolve_model_provider(
        self,
        *,
        settings: Mapping[str, object],
        model_name: str,
        role_cfg: Mapping[str, object],
        slot: str,
    ) -> str:
        from monika.infrastructure.providers import llm_factory as lf_mod

        cfg = settings if isinstance(settings, dict) else dict(settings)
        resolver = lf_mod.LLMFactory(cfg)
        role_dict = role_cfg if isinstance(role_cfg, dict) else dict(role_cfg)
        return str(resolver._resolve_provider(model_name, role_dict, slot))

    def ensure_ninerouter_running(self) -> bool:
        from monika.infrastructure.providers import nine_router_provider as nr_mod

        return bool(nr_mod.NineRouterProvider.ensure_running())

    def ensure_antigravity_bridge_running(self) -> object:
        from monika.infrastructure.auth import antigravity_bridge_launcher as agy_launcher

        return agy_launcher.ensure_antigravity_bridge_running()

    def check_antigravity_bridge_health(self) -> dict[str, object]:
        from monika.infrastructure.auth import antigravity_bridge as agy_mod

        health = agy_mod.check_antigravity_bridge_health()
        return dict(health) if isinstance(health, Mapping) else {}

    def get_groq_model_aliases(self) -> dict[str, str]:
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        aliases: dict[str, str] = {}
        groq_prov = snap.provider_index.get("groq")
        if groq_prov is not None:
            aliases.update({str(k): str(v) for k, v in groq_prov.model_aliases.items()})
        for mid, spec in snap.document.models.items():
            if spec.provider == "groq" and spec.status == "active":
                aliases.setdefault(str(mid), str(spec.wire_model))
                for alias in spec.aliases:
                    aliases.setdefault(str(alias), str(spec.wire_model))
        return aliases

    def probe_broker_library_mode(self) -> str:
        from monika.infrastructure.brokers import mt5_compat as mt5_compat_mod

        mt5_compat_mod.ensure_mt5_module()
        if mt5_compat_mod.is_native_mt5_available():
            return "native Windows"
        if mt5_compat_mod.is_mt5linux_available():
            return "Linux RPC bridge"
        return "fallback"

    def create_broker_client(self, settings: Mapping[str, object]) -> object:
        from monika.infrastructure.brokers.mt5 import client as mt5_client_mod

        cfg = settings if isinstance(settings, dict) else dict(settings)
        mt5_cls = mt5_client_mod.MT5Client
        if not isinstance(mt5_cls, type):
            return mt5_cls(cfg)
        existing = mt5_cls._instance
        if existing is not None and not getattr(existing, "settings", None) and cfg:
            mt5_cls.reset()
            existing = None
        return existing if existing is not None else mt5_cls.get_instance(cfg)

    def prune_browser_profile_caches(self) -> None:
        import asyncio

        from monika.infrastructure.browser import playwright_controller as pw_mod
        from monika.infrastructure.browser.stealth_helpers import prune_browser_profile_caches

        prune_browser_profile_caches()
        ctrl = pw_mod.peek_playwright_browser_controller()
        if ctrl is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            task = loop.create_task(ctrl.prune_idle())
            pw_mod._IDLE_PRUNE_TASKS.add(task)
            task.add_done_callback(pw_mod._IDLE_PRUNE_TASKS.discard)

    async def aclose_browser_runtime(self) -> None:
        from monika.infrastructure.browser import playwright_controller as pw_mod

        ctrl = pw_mod.peek_playwright_browser_controller()
        if ctrl is not None:
            await ctrl.close()

    async def arecycle_idle_browser_runtime(self) -> bool:
        from monika.infrastructure.browser import playwright_controller as pw_mod

        ctrl = pw_mod.peek_playwright_browser_controller()
        if ctrl is None:
            return False
        return await ctrl.prune_idle(idle_ttl_seconds=0.0)

    def configure_browser_runtime(self, scraping_config: Mapping[str, object]) -> None:
        from monika.infrastructure.browser import playwright_controller as pw_mod
        from monika.infrastructure.data_ingestion.scrapers.social import twitter_watch as tw_mod

        if not isinstance(scraping_config, Mapping):
            return
        pw_mod.get_playwright_browser_controller().apply_scraping_config(scraping_config)
        raw_ttl = scraping_config.get("twitter_quarantine_ttl_hours")
        if isinstance(raw_ttl, int | float) and not isinstance(raw_ttl, bool) and int(raw_ttl) >= 1:
            tw_mod.set_default_twitter_quarantine_ttl_hours(int(raw_ttl))

    def create_notifier(self) -> NotifierPort:
        from monika.infrastructure.notifications import telegram_notifier as notifier_mod

        return notifier_mod.AgentNotifier()

    def get_spill_store_symbol(self, name: str) -> object:
        from monika.infrastructure.storage import spill_store as spill_mod

        allowed = {"SpillRef", "SpillStore", "encode_safe_segment", "get_default_spill_dir"}
        if name not in allowed:
            raise AttributeError(f"Unsupported spill_store symbol: {name!r}")
        return getattr(spill_mod, name)

    def create_spill_ref(
        self,
        *,
        locator: str,
        bytes_total: int,
        omitted_bytes: int,
        retrieval_hint: str,
    ) -> object:
        from monika.infrastructure.storage import spill_store as spill_mod

        return spill_mod.SpillRef(
            locator=locator,
            bytes_total=bytes_total,
            omitted_bytes=omitted_bytes,
            retrieval_hint=retrieval_hint,
        )

    def note_cache_compaction(self, caller_id: str) -> None:
        from monika.infrastructure.llm.cache_miss_detector import global_cache_miss_detector

        global_cache_miss_detector.note_compaction(caller_id)


__all__ = ["InfrastructureAgentRuntimeOpsAdapter"]
