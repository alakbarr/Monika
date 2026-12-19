# ==============================================================================
# File: application/plugins/engine/discovery.py
# ==============================================================================

"""
Plugin discovery (entry_points and local directories), domain registry bridging,
package dependency checks, and settings override application for PluginEngine.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from pathlib import Path
import sys
from typing import Any, List

import yaml

from monika.application.plugins.engine.contract import (
    PluginCategory,
    PluginMetadata,
    PluginOrigin,
    TradingPlugin,
)

logger = logging.getLogger("TradingAgent.Harness.Engine")


def _dispatch_domain_registration(self, plugin: TradingPlugin) -> None:
    """Bridge loaded plugins to their specialized domain registries."""
    cat = getattr(plugin.metadata, "category", None)
    # 1. Broker Plugins
    if cat == PluginCategory.BROKER or hasattr(plugin, "submit_order"):
        try:
            from monika.core.container import invoke_runtime_hook

            BrokerAdapterRegistry = invoke_runtime_hook("plugin_get_broker_registry")
            BrokerAdapterRegistry.register(plugin.metadata.id, plugin)
        except Exception as e:
            logger.debug(f"[PluginEngine] Broker domain dispatch note: {e}")

    # 2. LLM Provider Plugins
    if cat == PluginCategory.LLM_PROVIDER or hasattr(plugin, "create_client"):
        try:
            from monika.core.container import resolve_port
            from monika.domain.ports.diagnostics_runtime_port import DiagnosticsRuntimePort

            resolve_port("diagnostics_runtime_port", DiagnosticsRuntimePort).register_llm_provider_plugin(
                plugin.metadata.id, plugin
            )
        except Exception as e:
            logger.debug(f"[PluginEngine] LLM provider domain dispatch note: {e}")

    # 3. Strategy Plugins
    if cat == PluginCategory.STRATEGY and hasattr(plugin, "get_strategy_class"):
        try:
            from monika.core.container import invoke_runtime_hook

            EdgeStrategy = invoke_runtime_hook("plugin_get_strategy_base")
            StrategyRegistry = invoke_runtime_hook("plugin_get_strategy_registry")

            strat_fn = getattr(plugin, "get_strategy_class")
            if callable(strat_fn):
                strat_cls = strat_fn()
                if isinstance(strat_cls, type) and issubclass(strat_cls, EdgeStrategy):
                    StrategyRegistry.register(strat_cls)
        except Exception as e:
            logger.debug(f"[PluginEngine] Strategy domain dispatch note: {e}")

    # 4. Risk Rule / Dynamic Sizing Plugins
    if cat in (PluginCategory.RISK_RULE, PluginCategory.DYNAMIC_SIZING):
        try:
            from monika.domain.risk.risk_rule_plugin import (
                IDynamicSizingPlugin,
                IRiskRulePlugin,
                ModularRiskRegistry,
            )

            risk_reg = ModularRiskRegistry.get_instance()
            if (
                cat == PluginCategory.RISK_RULE
                and isinstance(plugin, IRiskRulePlugin)
                and hasattr(risk_reg, "register_rule")
            ):
                risk_reg.register_rule(plugin)
            elif (
                cat == PluginCategory.DYNAMIC_SIZING
                and isinstance(plugin, IDynamicSizingPlugin)
                and hasattr(risk_reg, "register_sizing_plugin")
            ):
                risk_reg.register_sizing_plugin(plugin)
        except Exception as e:
            logger.debug(f"[PluginEngine] Risk domain dispatch note: {e}")

    # 5. Tool Plugins
    if cat == PluginCategory.TOOL and hasattr(plugin, "get_handlers"):
        try:
            from monika.core.container import invoke_runtime_hook

            _, _, ToolRegistry = invoke_runtime_hook("plugin_get_tool_registry_bindings")
            tool_reg = ToolRegistry.get_instance()
            get_h = getattr(plugin, "get_handlers")
            if callable(get_h):
                handlers_dict = get_h()
                if isinstance(handlers_dict, dict):
                    for name, handler in handlers_dict.items():
                        tool_reg.register_handler(name, handler)
        except Exception as e:
            logger.debug(f"[PluginEngine] Tool domain dispatch note: {e}")


def discover_entrypoints(self) -> List[TradingPlugin]:
    """
    Discover plugins installed via pip using `entry_points(group='monika.plugins')`.
    """
    discovered: List[TradingPlugin] = []
    try:
        if sys.version_info >= (3, 10):
            from importlib.metadata import entry_points

            eps = entry_points(group="monika.plugins")
        else:
            import pkg_resources

            eps = [ep for ep in pkg_resources.iter_entry_points("monika.plugins")]

        from monika.application.plugins.engine.installer import is_package_revoked

        for ep in eps:
            try:
                revoked, reason = is_package_revoked(ep.name)
                if revoked:
                    logger.critical(
                        f"[PluginEngine] CRITICAL SECURITY: Blocked revoked entry_point '{ep.name}': {reason}"
                    )
                    continue
                plugin_cls = ep.load()
                if isinstance(plugin_cls, type) and issubclass(plugin_cls, TradingPlugin):
                    inst = plugin_cls()
                    inst.metadata.origin = PluginOrigin.PIP_PACKAGE
                    self.register_plugin_instance(inst)
                    discovered.append(inst)
                    logger.info(f"[PluginEngine] Discovered pip plugin via entry_point: {inst.metadata.id} ({ep.name})")
                elif callable(plugin_cls):
                    inst = plugin_cls()
                    if isinstance(inst, TradingPlugin):
                        inst.metadata.origin = PluginOrigin.PIP_PACKAGE
                        self.register_plugin_instance(inst)
                        discovered.append(inst)
                        logger.info(f"[PluginEngine] Discovered pip plugin factory via entry_point: {inst.metadata.id}")
            except Exception as ep_err:
                logger.warning(f"[PluginEngine] Failed loading entry_point '{ep.name}': {ep_err}")
    except Exception as ex:
        logger.debug(f"[PluginEngine] Entry point discovery note: {ex}")
    return discovered


def _resolve_runtime_settings(engine: Any) -> dict[str, Any] | None:
    """Return runtime settings dict from the engine container if registered."""
    container = getattr(engine, "container", None)
    cfg = container.get("settings") if container is not None and hasattr(container, "get") else None
    return cfg if isinstance(cfg, dict) else None


def _verify_directory_plugin_module(
    engine: Any,
    *,
    pid: str,
    version: str,
    raw: dict[str, Any],
    root: str,
    root_resolved: Path,
    mod_file: str,
    is_trusted_builtin: bool,
) -> Path:
    """Verify path containment and supply-chain quarantine policy before importing a plugin module."""
    mod_resolved = Path(mod_file).resolve()
    if not mod_resolved.is_relative_to(root_resolved):
        raise ValueError(f"Plugin '{pid}' entrypoint '{mod_file}' escapes plugin directory '{root}'")

    has_explicit_pin = bool(raw.get("sha256") or raw.get("release_date"))
    if not is_trusted_builtin or has_explicit_pin:
        from monika.application.plugins.engine.installer import SupplyChainQuarantine

        q_verdict = SupplyChainQuarantine(settings=_resolve_runtime_settings(engine)).evaluate_package(
            pid,
            version,
            release_date=raw.get("release_date"),
            package_bytes=mod_resolved.read_bytes(),
            expected_sha256=raw.get("sha256"),
            require_integrity=not is_trusted_builtin,
        )
        if not q_verdict.allowed:
            raise ValueError(f"Plugin '{pid}' quarantine blocked: {q_verdict.reason}")
    return mod_resolved


def discover_directory_plugins(self, directory: str) -> List[TradingPlugin]:
    """
    Scan a local directory for `plugin.yaml` manifests and instantiate plugins.
    """
    discovered: List[TradingPlugin] = []
    if not os.path.isdir(directory):
        return discovered

    from monika.application.plugins.engine.engine import FunctionalPluginAdapter

    for root, _, files in os.walk(directory):
        if "plugin.yaml" in files:
            manifest_path = os.path.join(root, "plugin.yaml")
            try:
                root_resolved = Path(root).resolve()
                manifest_resolved = Path(manifest_path).resolve()
                if not manifest_resolved.is_relative_to(root_resolved):
                    raise ValueError(f"Plugin manifest '{manifest_path}' escapes plugin directory '{root}'")

                with open(manifest_resolved, "r", encoding="utf-8") as f:
                    raw = yaml.load(f.read(), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}

                pid = raw.get("id") or raw.get("name") or os.path.basename(root)
                pkg = raw.get("package", "")
                from monika.application.plugins.engine.installer import is_package_revoked

                revoked, reason = is_package_revoked(str(pid))
                if not revoked and pkg:
                    revoked, reason = is_package_revoked(str(pkg))
                if revoked:
                    logger.critical(
                        f"[PluginEngine] CRITICAL SECURITY: Blocked revoked directory plugin '{pid}': {reason}"
                    )
                    continue

                name = raw.get("name", pid)
                version = str(raw.get("version", "1.0.0"))
                cat_str = raw.get("category", "middleware").lower()
                try:
                    category = PluginCategory(cat_str)
                except ValueError:
                    category = PluginCategory.MIDDLEWARE

                desc = raw.get("description", "")
                author = raw.get("author")
                builtin_plugins_root = Path(__file__).resolve().parents[1]
                is_trusted_builtin = root_resolved.is_relative_to(builtin_plugins_root)
                is_core = bool(raw.get("is_core", False)) if is_trusted_builtin else False
                origin = PluginOrigin.BUILTIN if is_trusted_builtin else PluginOrigin.LOCAL_DIRECTORY
                deps = raw.get("dependencies", [])
                conflicts = raw.get("conflicts", [])
                req_pkgs = raw.get("required_packages", [])

                meta = PluginMetadata(
                    id=pid,
                    name=name,
                    version=version,
                    category=category,
                    description=desc,
                    author=author,
                    origin=origin,
                    is_core=is_core,
                    dependencies=deps,
                    conflicts=conflicts,
                    required_packages=req_pkgs,
                )

                from monika.application.plugins.manifest import PluginManifest

                manifest_payload = dict(raw)
                manifest_payload.setdefault("name", name)
                manifest_payload.setdefault("id", pid)
                PluginManifest(**manifest_payload)

                if raw.get("enabled", True) is False:
                    disabled_inst = FunctionalPluginAdapter(meta, None, config=raw.get("config", {}))
                    disabled_inst.is_enabled = False
                    disabled_inst.status = "DISABLED"
                    self.plugins[pid] = disabled_inst
                    discovered.append(disabled_inst)
                    logger.info(f"[PluginEngine] Discovered disabled directory plugin (skipped exec_module): {pid}")
                    continue

                entrypoint = raw.get("entrypoint")
                mod = None
                target = None

                if entrypoint and ":" in entrypoint:
                    mod_part, cls_part = entrypoint.split(":", 1)
                    mod_file = os.path.join(root, *mod_part.split(".")) + ".py"
                    if not os.path.isfile(mod_file):
                        mod_file = os.path.join(root, f"{mod_part}.py")

                    if os.path.isfile(mod_file):
                        mod_resolved = _verify_directory_plugin_module(
                            self,
                            pid=str(pid),
                            version=version,
                            raw=raw,
                            root=root,
                            root_resolved=root_resolved,
                            mod_file=mod_file,
                            is_trusted_builtin=is_trusted_builtin,
                        )
                        spec = importlib.util.spec_from_file_location(f"plugin_{pid}", str(mod_resolved))
                        if spec and spec.loader:
                            mod = importlib.util.module_from_spec(spec)
                            sys.modules[f"plugin_{pid}"] = mod
                            spec.loader.exec_module(mod)
                            target = getattr(mod, cls_part, None)
                            if target is None:
                                logger.warning(
                                    f"[PluginEngine] Plugin '{pid}' entrypoint symbol '{cls_part}' not found in '{mod_file}'"
                                )
                    else:
                        logger.warning(f"[PluginEngine] Plugin '{pid}' entrypoint file not found: '{mod_file}'")
                else:
                    init_file = os.path.join(root, "__init__.py")
                    named_file = os.path.join(root, f"{pid}.py")
                    mod_file = (
                        init_file if os.path.isfile(init_file) else (named_file if os.path.isfile(named_file) else None)
                    )
                    if mod_file:
                        mod_resolved = _verify_directory_plugin_module(
                            self,
                            pid=str(pid),
                            version=version,
                            raw=raw,
                            root=root,
                            root_resolved=root_resolved,
                            mod_file=mod_file,
                            is_trusted_builtin=is_trusted_builtin,
                        )
                        spec = importlib.util.spec_from_file_location(f"plugin_{pid}", str(mod_resolved))
                        if spec and spec.loader:
                            mod = importlib.util.module_from_spec(spec)
                            sys.modules[f"plugin_{pid}"] = mod
                            spec.loader.exec_module(mod)
                            if hasattr(mod, "register") and callable(getattr(mod, "register")):
                                target = getattr(mod, "register")
                            else:
                                for attr_name in dir(mod):
                                    attr = getattr(mod, attr_name)
                                    if (
                                        isinstance(attr, type)
                                        and issubclass(attr, TradingPlugin)
                                        and attr is not TradingPlugin
                                        and attr is not FunctionalPluginAdapter
                                    ):
                                        target = attr
                                        break

                inst = None
                if target:
                    if isinstance(target, type) and issubclass(target, TradingPlugin):
                        inst = target(config=raw.get("config", {}))
                    elif callable(target):
                        inst = FunctionalPluginAdapter(meta, target, config=raw.get("config", {}))

                if inst:
                    inst.metadata = meta
                    self.register_plugin_instance(inst)
                    discovered.append(inst)
                    logger.info(f"[PluginEngine] Discovered directory plugin: {pid} v{version}")

                # Auto-wire declared manifest hooks
                raw_hooks = raw.get("hooks", {})
                if mod and raw_hooks:
                    if isinstance(raw_hooks, dict):
                        for h_name, h_target in raw_hooks.items():
                            try:
                                m_name, f_name = h_target.split(":")
                                fn = getattr(mod, f_name, None)
                                if fn and callable(fn):
                                    self.register_hook(h_name, fn, plugin_id=pid)
                            except Exception as h_err:
                                logger.warning(f"[PluginEngine] Error binding hook '{h_name}' for {pid}: {h_err}")
                    else:
                        for h_name in raw_hooks:
                            fn = (
                                getattr(mod, h_name, None)
                                or getattr(mod, f"on_{h_name}", None)
                                or getattr(mod, f"_{h_name}", None)
                                or getattr(mod, f"_on_{h_name}", None)
                            )
                            if fn and callable(fn):
                                self.register_hook(h_name, fn, plugin_id=pid)

                # Auto-wire declared manifest tools
                raw_tools = raw.get("tools", [])
                if mod and isinstance(raw_tools, list):
                    for t_info in raw_tools:
                        if isinstance(t_info, dict) and "name" in t_info:
                            t_name = t_info["name"]
                            h_name = t_info.get("handler", t_name)
                            fn_name = h_name.split(":")[-1] if ":" in h_name else h_name
                            fn = getattr(mod, fn_name, None)
                            if fn and callable(fn):
                                self.register_tool_from_plugin(
                                    plugin_id=pid,
                                    name=t_name,
                                    handler=fn,
                                    schema=t_info.get("parameters", {}),
                                    description=t_info.get("description", ""),
                                )

                # Legacy initialize(manager, config) invocation
                if mod and hasattr(mod, "initialize") and callable(getattr(mod, "initialize")):
                    try:
                        mod.initialize(self.hook_manager, raw.get("config", {}))
                    except Exception as init_err:
                        logger.debug(f"[PluginEngine] Legacy initialize notice for {pid}: {init_err}")
            except Exception as ex:
                logger.warning(f"[PluginEngine] Error loading plugin from {root}: {ex}")
    return discovered


def check_required_packages(self, plugin: TradingPlugin) -> bool:
    """
    Verify that third-party packages required by this plugin are installed.
    Returns False and marks DEGRADED if any package is missing.
    """
    missing = []
    for pkg in plugin.metadata.required_packages:
        try:
            if not importlib.util.find_spec(pkg):
                missing.append(pkg)
        except Exception:
            missing.append(pkg)

    if missing:
        plugin.is_enabled = False
        plugin.status = "DEGRADED_MISSING_DEPENDENCIES"
        plugin.status_message = f"Missing required packages: {', '.join(missing)}. Fix: pip install {' '.join(missing)}"
        logger.warning(f"[PluginEngine] Plugin '{plugin.metadata.id}' marked DEGRADED: {plugin.status_message}")
        return False
    return True


def apply_settings_overrides(self, settings: dict) -> None:
    """
    Apply configuration, toggles, and slot assignments from `settings.yaml:plugins`.
    """
    plugins_cfg = settings.get("plugins", settings) if "plugins" in settings else settings
    if not plugins_cfg.get("enabled", True):
        for p in self.plugins.values():
            if not p.metadata.is_core:
                p.is_enabled = False
        return

    # 1. Active Analysis Pipeline Slot
    active_pipeline = plugins_cfg.get("analysis_pipeline", {}).get("active")
    if active_pipeline:
        for p in self.plugins.values():
            if p.metadata.category == PluginCategory.ANALYSIS_PIPELINE:
                p.is_enabled = p.metadata.id == active_pipeline
        # Inject options if provided
        ap_sec = plugins_cfg.get("analysis_pipeline", {})
        opts = ap_sec.get("available", {}).get(active_pipeline, {}) or ap_sec.get("options", {}).get(
            active_pipeline, {}
        )
        if active_pipeline in self.plugins and isinstance(opts, dict):
            self.plugins[active_pipeline].config.update(opts)

    # 2. Active Broker Slot
    active_broker = plugins_cfg.get("broker", {}).get("active")
    if active_broker:
        for p in self.plugins.values():
            if p.metadata.category == PluginCategory.BROKER:
                p.is_enabled = p.metadata.id == active_broker
        br_sec = plugins_cfg.get("broker", {})
        opts = br_sec.get("available", {}).get(active_broker, {}) or br_sec.get("options", {}).get(active_broker, {})
        if active_broker in self.plugins and isinstance(opts, dict):
            self.plugins[active_broker].config.update(opts)

    # 3. Schedulers overrides
    schedulers_cfg = plugins_cfg.get("schedulers", {})
    for sid, scfg in schedulers_cfg.items():
        if sid in self.plugins:
            p = self.plugins[sid]
            if isinstance(scfg, dict):
                if "enabled" in scfg:
                    p.is_enabled = bool(scfg["enabled"])
                p.config.update(scfg)
            elif isinstance(scfg, bool):
                p.is_enabled = scfg

    # 4. General plugins overrides
    reg_cfg = plugins_cfg.get("registry", {})
    for pid, pcfg in reg_cfg.items():
        if pid in self.plugins:
            p = self.plugins[pid]
            if isinstance(pcfg, dict):
                if "enabled" in pcfg:
                    p.is_enabled = bool(pcfg["enabled"])
                p.config.update(pcfg)
            elif isinstance(pcfg, bool):
                p.is_enabled = pcfg
