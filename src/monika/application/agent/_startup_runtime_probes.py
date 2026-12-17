"""
Runtime provider, broker, tool handler, model role, and token headroom startup probes.
Extracted from startup_checks.py to keep each module below 680 physical lines.
"""

from __future__ import annotations

import asyncio
import importlib as importlib
import logging
from typing import Any, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.StartupChecks")


def _env(key: str, default: Any = None) -> Any:
    from monika.application.agent import startup_checks as _sc

    return _sc._get_env(key, default)


def _resolve_probe_catalog(settings: Any) -> dict[str, dict[str, Any]]:
    llm_cfg = settings.get("llm", {}) if isinstance(settings, dict) else {}
    explicit = llm_cfg.get("model_catalog") if isinstance(llm_cfg, dict) else None
    if isinstance(explicit, dict) and explicit:
        return explicit
    try:
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        out: dict[str, dict[str, Any]] = {}
        for mid, spec in snap.document.models.items():
            entry: dict[str, Any] = {
                "provider": spec.provider,
                "cost_tier": spec.cost_tier,
                "supports_tool_calling": spec.capabilities.supports_tool_calling,
            }
            out[mid] = entry
            for alias in spec.aliases:
                out.setdefault(alias, entry)
        return out
    except OSError, ValueError, RuntimeError:
        return {}


async def check_api_keys(checker: Any) -> Tuple[bool, List[str]]:
    ok = True
    warnings: List[str] = []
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
    try:
        from monika.core.models.store import ModelCatalogStore

        for pid, pspec in ModelCatalogStore.get_instance().get_snapshot().document.providers.items():
            if pid not in env_map and pspec.auth_mode == "api_key":
                keys = [k for k in (pspec.api_key_env, *pspec.fallback_api_key_envs) if k]
                if keys:
                    env_map[pid] = keys
    except (OSError, ValueError, RuntimeError) as exc:
        logger.debug("Optional UDMC provider env map lookup skipped: %s", exc)

    providers_cfg = checker.settings.get("llm", {}).get("providers", {})
    model_catalog = _resolve_probe_catalog(checker.settings)

    from monika.core.container import resolve_port
    from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

    runtime_ops = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)

    try:
        factory: Any = runtime_ops.create_llm_factory(checker.settings)

        role_refs: set[str] = set()
        for role_cfg in (checker.settings.get("llm", {}).get("task_roles") or {}).values():
            if isinstance(role_cfg, dict):
                for item in (role_cfg.get("primary"), role_cfg.get("fallback"), *(role_cfg.get("fallbacks") or ())):
                    if isinstance(item, str):
                        role_refs.add(item.lower())

        ping_candidates: List[Tuple[str, str]] = []
        for provider_name, config in providers_cfg.items():
            if not config.get("enabled", False):
                continue

            req_keys = env_map.get(provider_name, [])
            keys_missing = False
            if req_keys:
                if not any(_env(k) for k in req_keys):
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
                "opencode": "opencode/hy4-flash-free",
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
            elif provider_name == "opencode" and not _env("OPENCODE_API_KEY"):
                for candidate in (
                    "opencode/hy4-flash-free",
                    "opencode/deepseek-v4.1-flash-free",
                    "opencode/jev-1.13-free",
                ):
                    if candidate in model_catalog:
                        test_model = candidate
                        break
                if not test_model:
                    for m_name, m_info in model_catalog.items():
                        if _prov_match(m_info.get("provider", ""), "opencode") and (
                            str(m_info.get("cost_tier", "")).lower() == "free" or m_name.endswith("-free")
                        ):
                            test_model = m_name
                            break
            elif provider_name in preferred_ping_models and preferred_ping_models[provider_name] in model_catalog:
                test_model = preferred_ping_models[provider_name]
            else:
                for m_name, m_info in model_catalog.items():
                    if _prov_match(m_info.get("provider", ""), provider_name):
                        test_model = m_name
                        break

            if not test_model:
                prov_lower = provider_name.lower()
                is_referenced = any(r.startswith((f"{prov_lower}/", f"{prov_lower}:")) for r in role_refs)
                if is_referenced:
                    logger.warning(
                        f"  [WARN] No model found in catalog for provider '{provider_name}'. Skipping ping test."
                    )
                else:
                    logger.info(
                        f"  [INFO] Provider '{provider_name}' has no catalog models and is unused by task_roles; skipping ping."
                    )
                continue

            ping_candidates.append((provider_name, test_model))

        async def _ping_single_provider(prov_name: str, model_id: str) -> None:
            ping_timeout = 45.0 if prov_name in ("antigravity", "agy", "antigravity_bridge", "ollama") else 10.0
            try:
                if prov_name in ("ninerouter", "9router", "nine_router"):
                    try:
                        runtime_ops.ensure_ninerouter_running()
                    except Exception as exc:
                        logger.debug("Startup NineRouter probe skipped: %s", exc)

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

                client = factory._create_client_instance(model_id, {"max_tokens": 256})
                if client:
                    logger.info(f"  [TEST] Pinging {prov_name} (model: {model_id})...")
                    native_flag = getattr(client, "supports_native_decisions", None)
                    is_native_dec = native_flag is True
                    if native_flag is None:
                        from monika.core.models.resolver import resolve_model_entry
                        from monika.core.models.store import ModelCatalogStore

                        _, spec = resolve_model_entry(model_id, ModelCatalogStore.get_instance().get_snapshot())
                        low_id = str(model_id or "").lower()
                        is_native_dec = bool(
                            (spec is not None and spec.capabilities.supports_native_decisions)
                            or "jev" in low_id
                            or "gemini-decision" in low_id
                        )
                    async with asyncio.timeout(ping_timeout):
                        if is_native_dec:
                            res = await client.classify_json(
                                "ping", schema={"type": "object", "properties": {"ok": {"type": "boolean"}}}
                            )
                        else:
                            res = await client.generate("Reply OK", temperature=0.0)
                    if res is None:
                        raise Exception("API returned None")
                    served_model = getattr(client, "last_served_model", None)
                    served_info = f" (served by: {served_model})" if served_model and served_model != model_id else ""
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

    try:
        groq_model_aliases = runtime_ops.get_groq_model_aliases()

        if providers_cfg.get("groq", {}).get("enabled", False) and any(_env(k) for k in ["GROQ_API_KEYS"]):
            import httpx

            groq_keys_raw = _env("GROQ_API_KEYS", "")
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
    except ImportError as exc:
        logger.debug("Groq model alias validation skipped on ImportError: %s", exc)

    return ok, warnings


def check_external_services(checker: Any) -> List[str]:
    from monika.core.config.settings import is_placeholder_secret

    warnings: List[str] = []
    token = _env("TELEGRAM_BOT_TOKEN", "")
    if not is_placeholder_secret(str(token) if token is not None else ""):
        logger.info("  [OK] Telegram bot token")
    else:
        logger.warning("  [WARN] TELEGRAM_BOT_TOKEN not set — Telegram disabled")
        warnings.append("Telegram disabled")

    if _env("FRED_API_KEY"):
        logger.info("  [OK] FRED API key")
    else:
        logger.warning("  [WARN] FRED_API_KEY not set — treasury yield fetcher disabled")
        warnings.append("FRED_API_KEY not set")

    return warnings


async def check_mt5_connection(checker: Any) -> Tuple[bool, List[str]]:
    ok = True
    warnings: List[str] = []
    try:
        from monika.core.container import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        runtime_ops = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)
        mode_desc = runtime_ops.probe_broker_library_mode()
        logger.info(f"  [OK] MetaTrader5 library available ({mode_desc})")
        test_client: Any = checker.mt5_client or runtime_ops.create_broker_client(checker.settings)
        if await test_client.connect():
            logger.info("  [OK] MetaTrader5 connection validated")
            xti_cfg = checker.settings.get("trading", {}).get("edge_strategy", {}).get("xti_pairs_readiness", {})
            if xti_cfg.get("enabled", False):
                brent_sym = xti_cfg.get("brent_symbol", "XBRUSD")
                info = await test_client.get_symbol_info(brent_sym)
                if info:
                    logger.info(f"  [OK] Brent '{brent_sym}' available — XTI dual-leg stat-arb enabled")
                else:
                    logger.error(f"  [FAIL] Brent '{brent_sym}' NOT found on broker — disabling XTI pairs strategy")
                    checker.settings.setdefault("trading", {}).setdefault("edge_strategy", {}).setdefault(
                        "xti_pairs_readiness", {}
                    )["enabled"] = False
            await test_client.disconnect()
        else:
            from monika.core.config.trading_mode import resolve_trading_mode

            if resolve_trading_mode(checker.settings).is_paper:
                logger.warning("  [WARN] MetaTrader5 connection failed, but paper trading is enabled")
            else:
                logger.error("  [FAIL] MetaTrader5 connection failed (required for live trading)")
                ok = False
    except ImportError:
        logger.warning("  [WARN] MetaTrader5 not installed — live execution disabled")
    except Exception as e:
        logger.warning(f"  [WARN] MT5 connection check exception: {e}")
    return ok, warnings


async def check_tool_handlers(checker: Any) -> Tuple[bool, List[str]]:
    ok = True
    warnings: List[str] = []
    try:
        from monika.application.analysis.tools.registry import default_tool_registry
        from monika.application.analysis.tools.tool_executor import ToolExecutor
        from monika.application.analysis.tools.tools_definitions import ALL_TOOLS
        from monika.core.container import resolve_port
        from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

        runtime_store = resolve_port("agent_runtime_store", AgentRuntimeStorePort)
        async with runtime_store.open_direct_tx() as raw_session:
            session: Any = raw_session
            executor = ToolExecutor(session)

        try:
            from monika.application.analysis.tools.unified_registry import unified_tool_registry

            unified_tool_registry._ensure_builtins_loaded()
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
            if hasattr(type(executor), f"_tool_{tool_name}"):
                return True
            for attr in domain_attrs:
                dh = getattr(executor, attr, None)
                if dh is not None and hasattr(dh, tool_name):
                    return True
            try:
                from monika.application.analysis.tools.unified_registry import unified_tool_registry

                u_entry = unified_tool_registry._tools.get(tool_name)
                if u_entry is not None:
                    return not getattr(getattr(u_entry, "handler", None), "_is_unbound_schema_handler", False)
                if tool_name in unified_tool_registry._aliases:
                    return True
            except Exception as exc:
                logger.debug("UnifiedToolRegistry startup probe fallback for %s: %s", tool_name, exc)

            def_entry = default_tool_registry.get(tool_name)
            if def_entry is not None:
                if getattr(getattr(def_entry, "handler", None), "_is_unbound_schema_handler", False):
                    return False
                in_dtr = (
                    tool_name in default_tool_registry._tools
                    or tool_name in default_tool_registry._handlers
                    or tool_name in default_tool_registry._handler_classes
                )
                if in_dtr:
                    from monika.application.analysis.tools.unified_registry import unified_tool_registry

                    u_bridged = unified_tool_registry.get_tool(tool_name)
                    return u_bridged is not None and not getattr(
                        getattr(u_bridged, "handler", None), "_is_unbound_schema_handler", False
                    )
                return True
            if default_tool_registry.resolve_name(tool_name) != tool_name:
                return True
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
            await runtime_store.probe_dxy_data_table(engine_override=checker.db_engine)
            logger.info("  [OK] DXYData table accessible")
        except Exception as e:
            logger.warning(f"  [WARN] DXYData check: {e} (may be empty)")

    except Exception as e:
        logger.warning(f"  [WARN] Tool validation failed: {e}")

    return ok, warnings


def check_model_roles(checker: Any) -> Tuple[bool, List[str]]:
    ok = True
    warnings: List[str] = []
    try:
        from monika.application.analytics.performance_reviewer import PERFORMANCE_NOTES_PATH
        from monika.application.skills.loader import _SKILLS_DIR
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
        "chat_fast",
        "stage2_prescreen",
        "debate_judge",
        "coding_agent",
        "plan_architect",
        "code_reviewer",
        "repo_researcher",
        "cua_desktop_operator",
        "deep_research",
    ]
    task_roles_cfg = checker.settings.get("llm", {}).get("task_roles", {})
    from monika.core.container import resolve_port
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
            catalog = _resolve_probe_catalog(checker.settings)
            clean_name = model_name.split(":", 1)[1] if ":" in model_name else model_name
            if "/" in clean_name and clean_name.split("/", 1)[0].strip().lower().startswith(("antigravity@", "agy@")):
                clean_name = clean_name.split("/", 1)[1]
            if model_name not in catalog and clean_name not in catalog:
                logger.error(
                    f'[STARTUP CHECK FAIL] task_roles.{role}.{slot}="{model_name}" not found in llm.model_catalog'
                )
                ok = False
                continue
            if role in tool_bearing_roles:
                provider = runtime_ops.resolve_model_provider(
                    settings=checker.settings,
                    model_name=model_name,
                    role_cfg=role_cfg,
                    slot=slot,
                )
                cat_entry = catalog.get(model_name) or catalog.get(clean_name) or {}
                explicit_tools = cat_entry.get("supports_tool_calling") if isinstance(cat_entry, dict) else None
                if explicit_tools is False:
                    if provider == "ollama":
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

        if _env("ANTHROPIC_API_KEY"):
            anthropic.AsyncAnthropic()
            logger.info("  [OK] Anthropic client initialized successfully")
    except Exception as e:
        logger.error(f"  [FAIL] Anthropic client init: {e}")
        ok = False

    return ok, warnings


def check_token_headroom(checker: Any, strict: Optional[bool] = None) -> Tuple[bool, List[str]]:
    """Verify max_tokens >= thinking_budget + min_output_reserve invariant across task_roles."""
    from monika.core.container import resolve_port
    from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

    report = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).validate_role_token_headroom(checker.settings)
    ok = bool(report.get("ok", True))
    warnings: List[str] = []

    raw_errors = report.get("errors", [])
    errors_list = list(raw_errors) if isinstance(raw_errors, (list, tuple)) else []
    for err in errors_list:
        logger.error(f"[STARTUP CHECK FAIL] {err}")
        ok = False

    raw_conflicts = report.get("conflicts", [])
    conflicts = [c for c in raw_conflicts if isinstance(c, dict)] if isinstance(raw_conflicts, (list, tuple)) else []
    llm_cfg = checker.settings.get("llm", {}) if isinstance(checker.settings, dict) else {}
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
            f"Detected {len(conflicts)} task_role headroom conflicts (max_tokens < thinking_budget + reserve): {sample}"
        )
        if strict_flag:
            logger.error(f"[STARTUP CHECK FAIL] {msg}")
            ok = False
        else:
            logger.warning(f"  [WARN] {msg} (runtime auto-remediation active)")
            warnings.append(msg)

    return ok, warnings
