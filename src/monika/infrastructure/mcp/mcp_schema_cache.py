# ==============================================================================
# File: infrastructure/mcp/mcp_schema_cache.py
# ==============================================================================

"""
MCP Tool Schema Disk Cache with SHA-256 Configuration Fingerprinting.
Provides lazy-boot tool schema lookup under DATA_DIR with atomic writes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Union
import uuid

from monika.core.paths import get_data_dir

logger = logging.getLogger("TradingAgent.MCP.SchemaCache")

_VALID_SERVER_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def get_default_schema_cache_dir() -> Path:
    """Return canonical CWD-invariant MCP schema cache directory under DATA_DIR."""
    return get_data_dir() / "cache" / "mcp_schemas"


class McpSchemaCache:
    """
    Manages persistent JSON caching of MCP tool definitions.
    Uses canonical SHA-256 fingerprinting of full server config values.
    """

    def __init__(self, cache_dir: Optional[Union[str, Path]] = None):
        self.cache_dir: Path = (
            Path(cache_dir).resolve() if cache_dir is not None else get_default_schema_cache_dir().resolve()
        )

    @staticmethod
    def _validate_server_name(server_name: str) -> str:
        clean = (server_name or "").strip()
        if not clean or not _VALID_SERVER_NAME.fullmatch(clean):
            raise ValueError(f"Invalid MCP server name '{server_name}' for schema cache")
        return clean

    def _cache_path(self, server_name: str) -> Path:
        safe_name = self._validate_server_name(server_name)
        target = (self.cache_dir / f"{safe_name}.json").resolve()
        if not target.is_relative_to(self.cache_dir):
            raise ValueError(f"Path traversal blocked in schema cache for '{server_name}'")
        return target

    @classmethod
    def compute_config_hash(cls, server_config: Dict[str, Any]) -> str:
        """Computes a deterministic SHA-256 fingerprint of the full server configuration."""
        raw_env = server_config.get("env", {}) or {}
        env_digest = hashlib.sha256(
            json.dumps({str(k): str(v) for k, v in sorted(raw_env.items())}, sort_keys=True).encode("utf-8")
        ).hexdigest()
        normalized = {
            "command": server_config.get("command"),
            "args": server_config.get("args"),
            "url": server_config.get("url"),
            "transport": server_config.get("transport", "stdio"),
            "allow_local_mcp": bool(server_config.get("allow_local_mcp", False)),
            "proxy": server_config.get("proxy"),
            "env_hash": env_digest,
        }
        raw = json.dumps(normalized, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get_cached_tools(self, server_name: str, server_config: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
        """Retrieves cached tool definitions if server name & config fingerprint match."""
        try:
            cache_file = self._cache_path(server_name)
        except ValueError as exc:
            logger.warning(f"[McpSchemaCache] Rejected cache read: {exc}")
            return None

        if not cache_file.exists():
            return None

        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            expected_hash = self.compute_config_hash(server_config)
            if data.get("config_hash") != expected_hash:
                logger.debug(f"[McpSchemaCache] Config fingerprint mismatch for '{server_name}'. Cache invalidated.")
                return None

            tools = data.get("tools")
            if isinstance(tools, list):
                logger.debug(f"[McpSchemaCache] Cache hit for '{server_name}': loaded {len(tools)} tools.")
                return tools
            return None
        except Exception as exc:
            logger.debug(f"[McpSchemaCache] Failed reading cache for '{server_name}': {exc}")
            return None

    def save_cached_tools(
        self,
        server_name: str,
        server_config: Dict[str, Any],
        tools: List[Dict[str, Any]],
    ) -> None:
        """Atomically persists tool definitions tagged with current config fingerprint."""
        try:
            cache_file = self._cache_path(server_name)
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "server_name": server_name,
                "config_hash": self.compute_config_hash(server_config),
                "cached_at": time.time(),
                "tools": tools,
            }
            tmp_file = cache_file.parent / f".tmp_{cache_file.stem}_{uuid.uuid4().hex}.json"
            tmp_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp_file, cache_file)
            logger.debug(f"[McpSchemaCache] Saved {len(tools)} tools for '{server_name}' to cache.")
        except Exception as exc:
            logger.debug(f"[McpSchemaCache] Failed writing cache for '{server_name}': {exc}")
