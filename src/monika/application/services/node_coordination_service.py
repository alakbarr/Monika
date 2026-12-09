"""Application service for 3-Layer multi-node execution leases and strict Allowlist Config Sync (G45)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import math
import os
from pathlib import Path
from typing import Any, Mapping, Optional

import aiohttp

from monika.application.bootstrap import resolve_port
from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.settings import load_settings, resolve_config_path
from monika.core.paths import atomic_write_text, get_config_dir, get_data_dir
from monika.core.security.device_tokens import get_or_create_node_identity
from monika.domain.ports.node_lease_port import AccountLeasePort

logger = logging.getLogger("TradingAgent.Services.NodeCoordination")

CONFIG_SYNC_ALLOWLIST: tuple[str, ...] = (
    "trading.asset_universe",
    "trading.restricted_assets",
    "trading.strategy_profile",
    "trading.decision_mode",
    "trading.risk",
    "trading.edge_strategy",
    "trading.indicators",
    "trading.schedule",
    "trading.position_guardian",
    "trading.weekend_management",
    "trading.position_review",
    "llm.task_roles",
    "llm.cycle_budget",
    "llm.decision_ensemble",
)

CONFIG_SYNC_MARKDOWN_ALLOWLIST: tuple[str, ...] = (
    "config/TRADING_SOUL.md",
    "config/MACRO_REALITY.md",
)

CONFIG_SYNC_DENYLIST: frozenset[str] = frozenset(
    {
        "installation_tier",
        "environment",
        "database",
        "paper_trading",
        "paper_trading.enabled",
        "execution",
        "telegram",
        "security",
        "observability",
        ".env",
        "node_identity.json",
    }
)


def _lease_port() -> AccountLeasePort:
    return resolve_port("account_lease_store", AccountLeasePort)


def _extract_nested(mapping: Mapping[str, Any], dot_key: str) -> tuple[bool, Any]:
    cur: Any = mapping
    for part in dot_key.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def _set_nested(target: dict[str, Any], dot_key: str, value: Any) -> None:
    parts = dot_key.split(".")
    cur = target
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _is_key_denied(dot_path: str) -> bool:
    for denied in CONFIG_SYNC_DENYLIST:
        if dot_path == denied or dot_path.startswith(f"{denied}."):
            return True
    return False


def _is_key_allowed(dot_path: str) -> bool:
    if _is_key_denied(dot_path):
        return False
    for allowed in CONFIG_SYNC_ALLOWLIST:
        if dot_path == allowed or dot_path.startswith(f"{allowed}.") or allowed.startswith(f"{dot_path}."):
            return True
    return False


def _validate_risk_patch_value(dot_path: str, value: Any) -> bool:
    if not dot_path.startswith("trading.risk."):
        return True
    leaf = dot_path.split(".")[-1]
    if isinstance(value, bool):
        return True
    if leaf in ("risk_percent_per_trade", "max_risk_per_trade_percent", "risk_per_trade_pct"):
        if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            return False
        return 0.0 < float(value) <= 5.0
    if leaf == "max_daily_drawdown_percent":
        if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            return False
        return 0.0 < float(value) <= 15.0
    if leaf == "max_open_positions":
        return isinstance(value, int) and 1 <= value <= 20
    return True


def _flatten_sync_patch(
    raw_patch: Mapping[str, Any],
    *,
    prefix: str = "",
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Filter incoming config patch strictly against `CONFIG_SYNC_ALLOWLIST` + `RiskGate` bounds."""
    accepted: dict[str, Any] = {}
    changed_keys: list[str] = []
    rejected_keys: list[str] = []

    for raw_k, val in raw_patch.items():
        key = str(raw_k).strip()
        if not key:
            continue
        dot_path = f"{prefix}.{key}" if prefix else key

        if not _is_key_allowed(dot_path):
            rejected_keys.append(dot_path)
            continue

        if dot_path in CONFIG_SYNC_ALLOWLIST:
            if isinstance(val, Mapping) and dot_path == "trading.risk":
                for sub_k, sub_v in val.items():
                    sub_path = f"{dot_path}.{sub_k}"
                    if _validate_risk_patch_value(sub_path, sub_v):
                        _set_nested(accepted, sub_path, sub_v)
                        changed_keys.append(sub_path)
                    else:
                        rejected_keys.append(sub_path)
            else:
                _set_nested(accepted, dot_path, val)
                changed_keys.append(dot_path)
            continue

        if isinstance(val, Mapping):
            sub_acc, sub_chg, sub_rej = _flatten_sync_patch(val, prefix=dot_path)
            for ck in sub_chg:
                _found, leaf_v = _extract_nested(sub_acc, ck)
                _set_nested(accepted, ck, leaf_v)
            changed_keys.extend(sub_chg)
            rejected_keys.extend(sub_rej)
        else:
            rejected_keys.append(dot_path)

    return accepted, changed_keys, rejected_keys


class NodeCoordinationService:
    """Service coordinating Layer-1/Layer-2 execution leases and G45 config sync bundles."""

    @staticmethod
    def resolve_account_key(*, server: Optional[str] = None, login: Optional[str] = None) -> Optional[str]:
        """Compute canonical broker account lease key (`mt5:<server>:<login>`)."""
        clean_srv = (server or os.getenv("MT5_SERVER", "")).strip().lower()
        clean_acc = (login or os.getenv("MT5_ACCOUNT", "")).strip()
        if not clean_acc:
            return None
        srv_part = clean_srv or "default"
        return f"mt5:{srv_part}:{clean_acc}"

    @staticmethod
    async def get_execution_lease_status(account_key: Optional[str] = None) -> dict[str, Any]:
        """Inspect active exclusive live execution lease held in shared DB."""
        node = get_or_create_node_identity()
        eff_key = account_key or NodeCoordinationService.resolve_account_key()
        lease = await _lease_port().inspect_lease(account_key=eff_key)
        if lease is None:
            return {
                "account_key": eff_key,
                "holding_live_lease": False,
                "holder_node_id": None,
                "holder_node_tag": None,
                "expires_at": None,
            }
        return {
            "account_key": lease.account_key,
            "holding_live_lease": lease.holder_node_id == node.node_id,
            "holder_node_id": lease.holder_node_id,
            "holder_node_tag": lease.holder_node_tag,
            "expires_at": lease.expires_at.isoformat(),
        }

    @staticmethod
    async def probe_peer_holds_lease(
        *,
        peer_url: str,
        account_key: str,
        auth_token: Optional[str] = None,
    ) -> bool:
        """Layer 2 HTTP probe: return True if peer node holds the same account (or on unreachable peer)."""
        node = get_or_create_node_identity()
        clean_url = peer_url.rstrip("/")
        headers: dict[str, str] = {}
        if auth_token:
            if auth_token.startswith("mkd_"):
                headers["X-Device-Token"] = auth_token
            else:
                headers["X-API-Key"] = auth_token
        try:
            async with asyncio.timeout(3.0):
                async with aiohttp.ClientSession() as client:
                    async with client.get(
                        f"{clean_url}/api/v1/remote/node/execution-lease",
                        params={"account_key": account_key},
                        headers=headers,
                    ) as resp:
                        if resp.status != 200:
                            return True
                        data = await resp.json(content_type=None)
                        holder_id = str(data.get("holder_node_id") or "")
                        return bool(data.get("holding_live_lease") and holder_id and holder_id != node.node_id)
        except Exception as exc:
            logger.warning("[NodeCoordination] Layer-2 peer lease probe failed cleanly (%s): fail-closed", exc)
            return True

    @staticmethod
    async def try_acquire_live_lease(
        *,
        account_key: str,
        peer_urls: tuple[str, ...] = (),
        peer_token: Optional[str] = None,
        ttl_seconds: int = 90,
    ) -> tuple[bool, Optional[str]]:
        """Acquire Layer 1 DB lease after verifying no active Layer 2 peer conflict."""
        for p_url in peer_urls:
            if await NodeCoordinationService.probe_peer_holds_lease(
                peer_url=p_url, account_key=account_key, auth_token=peer_token
            ):
                return False, f"Peer node at {p_url} holds or blocks live lease for {account_key}."

        node = get_or_create_node_identity()
        acquired, current = await _lease_port().acquire_lease(
            account_key=account_key,
            holder_node_id=node.node_id,
            holder_node_tag=node.node_tag,
            holder_label=node.label,
            holder_mode=node.deployment_mode,
            ttl_seconds=ttl_seconds,
        )
        if not acquired:
            holder = current.holder_node_id if current is not None else "unknown"
            return False, f"Account {account_key} lease held by node '{holder}'."
        return True, None

    @staticmethod
    async def export_sync_bundle(*, settings_path: Optional[str] = None) -> dict[str, Any]:
        """Export strictly allowlisted settings & markdown knowledge files for node synchronization."""
        node = get_or_create_node_identity()
        settings = load_settings(settings_path)
        settings_patch: dict[str, Any] = {}
        for allow_key in CONFIG_SYNC_ALLOWLIST:
            found, value = _extract_nested(settings, allow_key)
            if found:
                _set_nested(settings_patch, allow_key, value)

        cfg_dir = Path(settings_path).parent if settings_path else get_config_dir()
        markdown_files: dict[str, str] = {}
        for rel_md in CONFIG_SYNC_MARKDOWN_ALLOWLIST:
            fname = Path(rel_md).name
            md_path = cfg_dir / fname
            if md_path.is_file():
                markdown_files[rel_md] = await asyncio.to_thread(md_path.read_text, encoding="utf-8")

        return {
            "source_node_id": node.node_id,
            "source_label": node.label,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "settings_patch": settings_patch,
            "markdown_files": markdown_files,
        }

    @staticmethod
    async def apply_sync_bundle(
        *,
        settings_patch: Mapping[str, Any],
        markdown_files: Mapping[str, str],
        dry_run: bool = True,
        settings_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Validate, diff, and atomically apply allowlisted sync bundle with pre-apply YAML backup."""
        accepted_patch, changed_keys, rejected_keys = _flatten_sync_patch(settings_patch)

        accepted_md: dict[str, str] = {}
        for rel_path, content in markdown_files.items():
            clean_rel = str(rel_path).replace("\\", "/").strip()
            if clean_rel in CONFIG_SYNC_MARKDOWN_ALLOWLIST and isinstance(content, str) and "\x00" not in content:
                accepted_md[clean_rel] = content
                changed_keys.append(clean_rel)
            else:
                rejected_keys.append(clean_rel or str(rel_path))

        if dry_run or (not accepted_patch and not accepted_md):
            return {
                "applied": False,
                "dry_run": bool(dry_run),
                "changed_keys": changed_keys,
                "rejected_keys": rejected_keys,
                "backup_path": None,
            }

        target_cfg = Path(settings_path) if settings_path else Path(resolve_config_path())
        backup_dir = get_data_dir() / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_path = backup_dir / f"settings_pre_sync_{stamp}.yaml"
        if target_cfg.is_file():
            raw_yaml = await asyncio.to_thread(target_cfg.read_text, encoding="utf-8")
            await asyncio.to_thread(atomic_write_text, backup_path, raw_yaml)

        if accepted_patch:
            await asyncio.to_thread(AtomicConfigWriter.update_in_place, target_cfg, accepted_patch)

        cfg_dir = target_cfg.parent if settings_path else get_config_dir()
        cfg_dir.mkdir(parents=True, exist_ok=True)
        for rel_md, content in accepted_md.items():
            md_target = cfg_dir / Path(rel_md).name
            await asyncio.to_thread(atomic_write_text, md_target, content)

        return {
            "applied": True,
            "dry_run": False,
            "changed_keys": changed_keys,
            "rejected_keys": rejected_keys,
            "backup_path": str(backup_path),
        }


__all__ = [
    "CONFIG_SYNC_ALLOWLIST",
    "CONFIG_SYNC_DENYLIST",
    "CONFIG_SYNC_MARKDOWN_ALLOWLIST",
    "NodeCoordinationService",
]
