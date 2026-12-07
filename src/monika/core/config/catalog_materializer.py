# ==============================================================================
# File: core/config/catalog_materializer.py
# ==============================================================================

"""
Lossless legacy catalog materializer for config upgrades.

Extracts legacy `llm.providers` and `llm.model_catalog` from `settings.yaml`,
deep-merges them onto `config/models.seed.yaml` (preserving Antigravity profiles,
OpenCode plan/transport/cli_path/zdr_only, rate_limits, custom endpoints, and
custom user models with `source="user"`), creates `settings.yaml.legacy.bak`, writes
`config/models.yaml` + `.good` backup atomically under `config_file_lock`, and
upgrades `settings.yaml` to canonical catalog-backed configuration.
"""

from __future__ import annotations

from collections.abc import Mapping
import copy
import logging
from pathlib import Path
from typing import Any, Optional

import yaml

from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.file_lock import config_file_lock
from monika.core.models.schema import (
    CapabilitiesSpec,
    ModelCatalogDocument,
    ModelSpec,
    PricingSpec,
    ProviderSpec,
    RateLimitSpec,
    validate_llm_api_key_env,
)
from monika.core.models.store import parse_catalog_document_cached, save_models_good_backup
from monika.core.paths import atomic_write_text, get_models_seed_path

logger = logging.getLogger("TradingAgent.Config.CatalogMaterializer")
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _safe_api_key_env(raw: Any) -> Optional[str]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return validate_llm_api_key_env(raw)
    except ValueError:
        return None


def _merge_legacy_providers(doc: ModelCatalogDocument, raw_providers: Mapping[str, Any]) -> dict[str, ProviderSpec]:
    providers = dict(doc.providers)
    for raw_pid, raw_pcfg in raw_providers.items():
        if not isinstance(raw_pcfg, Mapping):
            continue
        pid = str(raw_pid).strip().lower()
        if pid == "9router":
            pid = "ninerouter"
        base_dict: dict[str, Any] = (
            providers[pid].model_dump(mode="python") if pid in providers else {"id": pid, "display_name": str(raw_pid)}
        )
        for field in (
            "enabled",
            "base_url",
            "allow_local_endpoint",
            "timeout_seconds",
            "max_retries",
            "max_concurrent",
            "streaming",
            "rate_limits",
            "features",
            "plan",
            "transport",
            "cli_path",
            "zdr_only",
            "profiles",
        ):
            if field in raw_pcfg and raw_pcfg[field] is not None:
                base_dict[field] = copy.deepcopy(raw_pcfg[field])
        if raw_pcfg.get("base_url") and str(raw_pcfg["base_url"]).startswith(
            ("http://127.", "http://localhost", "http://192.168.", "http://10.")
        ):
            base_dict["allow_local_endpoint"] = True
        providers[pid] = ProviderSpec.model_validate(base_dict)
    return providers


def _merge_legacy_models(
    doc: ModelCatalogDocument,
    providers: dict[str, ProviderSpec],
    raw_catalog: Mapping[str, Any],
) -> dict[str, ModelSpec]:
    models = dict(doc.models)
    for raw_mid, raw_mcfg in raw_catalog.items():
        if not isinstance(raw_mcfg, Mapping):
            continue
        mid = str(raw_mid).strip()
        prov = str(raw_mcfg.get("provider") or "openrouter").strip().lower()
        if prov == "9router":
            prov = "ninerouter"
        base_prov = prov.split("@", 1)[0]
        if base_prov not in providers:
            continue

        cur: dict[str, Any]
        if mid in models:
            cur = models[mid].model_dump(mode="python")
        else:
            cur = {
                "id": mid,
                "provider": prov,
                "wire_model": str(raw_mcfg.get("model_name") or mid),
                "source": "user",
            }
        if raw_mcfg.get("custom"):
            cur["source"] = "user"
        if raw_mcfg.get("model_name"):
            cur["wire_model"] = str(raw_mcfg["model_name"])
        key_env = _safe_api_key_env(raw_mcfg.get("api_key_env"))
        if key_env:
            cur["api_key_env"] = key_env

        caps_raw = cur.get("capabilities")
        caps: dict[str, Any] = (
            dict(caps_raw) if isinstance(caps_raw, Mapping) else CapabilitiesSpec().model_dump(mode="python")
        )
        for c_key in (
            "context_window",
            "max_output_tokens",
            "supports_tool_calling",
            "supports_structured_output",
            "supports_json_mode",
            "supports_streaming",
            "supports_vision",
            "supports_caching",
        ):
            if c_key in raw_mcfg and raw_mcfg[c_key] is not None:
                caps[c_key] = raw_mcfg[c_key]
        cur["capabilities"] = caps

        if "cost_tier" in raw_mcfg and str(raw_mcfg["cost_tier"]).strip().lower() == "free":
            pr_raw = cur.get("pricing")
            pr: dict[str, Any] = (
                dict(pr_raw) if isinstance(pr_raw, Mapping) else PricingSpec().model_dump(mode="python")
            )
            pr["is_free"] = True
            pr["billing_mode"] = "free"
            cur["pricing"] = pr

        raw_rl = raw_mcfg.get("rate_limits")
        if isinstance(raw_rl, Mapping):
            rl_raw = cur.get("rate_limits")
            rl: dict[str, Any] = (
                dict(rl_raw) if isinstance(rl_raw, Mapping) else RateLimitSpec().model_dump(mode="python")
            )
            rl.update({k: v for k, v in raw_rl.items() if k in RateLimitSpec.model_fields})
            cur["rate_limits"] = rl

        models[mid] = ModelSpec.model_validate(cur)
    return models


def materialize_models_catalog(
    settings_path: Path | str,
    *,
    models_path: Path | str | None = None,
    seed_path: Path | str | None = None,
) -> bool:
    """
    Idempotently migrate legacy `settings.yaml` (`llm.providers` + `llm.model_catalog`) into
    `config/models.yaml` with `settings.yaml.legacy.bak` backup. Returns True if disk changed.
    """
    s_path = Path(settings_path).resolve()
    if not s_path.is_file():
        return False

    m_path = Path(models_path).resolve() if models_path is not None else (s_path.parent / "models.yaml").resolve()
    sd_path = Path(seed_path).resolve() if seed_path is not None else get_models_seed_path()

    with config_file_lock(s_path.parent):
        raw_text = s_path.read_text(encoding="utf-8")
        loaded = yaml.load(raw_text, Loader=_YAML_LOADER)
        if not isinstance(loaded, dict):
            return False

        llm_sec = loaded.get("llm")
        has_legacy_llm = isinstance(llm_sec, dict) and ("providers" in llm_sec or "model_catalog" in llm_sec)
        cur_ver = int(loaded.get("_config_version") or 4) if isinstance(loaded.get("_config_version"), int) else 4
        if not has_legacy_llm and cur_ver >= 5:
            return False

        if m_path.is_file():
            base_doc = parse_catalog_document_cached(m_path)
        elif sd_path.is_file():
            base_doc = parse_catalog_document_cached(sd_path)
        else:
            base_doc = ModelCatalogDocument(schema_version=1, providers={}, models={})

        raw_provs_val = llm_sec.get("providers") if isinstance(llm_sec, dict) else None
        raw_provs: dict[str, Any] = dict(raw_provs_val) if isinstance(raw_provs_val, Mapping) else {}
        raw_cat_val = llm_sec.get("model_catalog") if isinstance(llm_sec, dict) else None
        raw_cat: dict[str, Any] = dict(raw_cat_val) if isinstance(raw_cat_val, Mapping) else {}

        merged_providers = _merge_legacy_providers(base_doc, raw_provs)
        merged_models = _merge_legacy_models(base_doc, merged_providers, raw_cat)
        final_doc = ModelCatalogDocument(schema_version=1, providers=merged_providers, models=merged_models)

        bak_path = Path(f"{s_path}.legacy.bak")
        if not bak_path.exists():
            atomic_write_text(bak_path, raw_text, fsync=True)

        AtomicConfigWriter.write(
            m_path,
            final_doc.model_dump(mode="json", exclude_none=True),
            create_backup=True,
            preserve_comments=False,
        )
        save_models_good_backup(m_path)

        next_settings = copy.deepcopy(loaded)
        if isinstance(next_settings.get("llm"), dict):
            next_settings["llm"].pop("providers", None)
            next_settings["llm"].pop("model_catalog", None)
        next_settings["_config_version"] = 5
        AtomicConfigWriter.write(s_path, next_settings, create_backup=True)
        logger.info("Materialized legacy catalog from '%s' into '%s'", s_path, m_path)
        return True


__all__ = ["materialize_models_catalog"]
