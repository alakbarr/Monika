"""
Tool Result Storage & Spillover Manager.
Saves large tool outputs (> 16KB) to local disk storage and replaces the inline payload
with a structured summary and file reference, preventing context bloat and JSON corruption.
"""

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)

logger = logging.getLogger("TradingAgent.ToolResultStorage")


_FALLBACK_STORAGE_DIR = Path("data/tool_results")


class ToolResultStorage(metaclass=ContainerSingletonMeta):
    """Manages disk-based spillover for large analytical tool execution outputs."""

    _singleton_key = "singleton:tool_result_storage"
    DEFAULT_SPILL_THRESHOLD_BYTES = 24 * 1024  # 24 KB
    DEFAULT_STORAGE_DIR = _FALLBACK_STORAGE_DIR

    def __init__(self, storage_dir: Optional[Path] = None, threshold_bytes: int = DEFAULT_SPILL_THRESHOLD_BYTES):
        if storage_dir is not None:
            resolved_dir = storage_dir
        elif self.DEFAULT_STORAGE_DIR != _FALLBACK_STORAGE_DIR:
            resolved_dir = self.DEFAULT_STORAGE_DIR
        else:
            from monika.core.paths import get_data_dir

            resolved_dir = get_data_dir() / "tool_results"
        self._use_canonical_port = storage_dir is None and self.DEFAULT_STORAGE_DIR == _FALLBACK_STORAGE_DIR
        self.storage_dir = resolved_dir
        self.threshold_bytes = threshold_bytes
        self._ensure_dir()

    def _ensure_dir(self) -> None:
        try:
            self.storage_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.warning(f"[ToolResultStorage] Failed to create storage dir '{self.storage_dir}': {e}")

    def maybe_persist(
        self,
        tool_name: str,
        tool_input: Dict[str, Any],
        raw_result: Any,
    ) -> Tuple[Any, bool]:
        """
        If raw_result exceeds threshold_bytes, persists full payload to disk
        and returns (summary_payload, True). Otherwise returns (raw_result, False).
        """
        try:
            if isinstance(raw_result, dict) and (
                raw_result.get("_spill_status") == "truncated" or raw_result.get("status") == "spilled_to_disk"
            ):
                return raw_result, False

            if isinstance(raw_result, (dict, list)):
                content_str = json.dumps(raw_result, ensure_ascii=False, default=str)
            else:
                content_str = str(raw_result)

            content_bytes = content_str.encode("utf-8")
            threshold = self.threshold_bytes
            from monika.application.analysis.tools.composite_tools import COMPOSITE_BUNDLE_TOOLS

            if tool_name in COMPOSITE_BUNDLE_TOOLS:
                threshold = max(threshold, 48 * 1024)

            if len(content_bytes) <= threshold:
                return raw_result, False

            total_items: Optional[int] = None
            if isinstance(raw_result, list):
                total_items = len(raw_result)
            elif isinstance(raw_result, dict):
                for list_key in (
                    "trades",
                    "analyses",
                    "signals",
                    "zones",
                    "logs",
                    "order_blocks",
                    "fvg_zones",
                    "candles",
                    "items",
                    "rows",
                    "records",
                ):
                    if isinstance(raw_result.get(list_key), list):
                        total_items = len(raw_result[list_key])
                        break

            digest = hashlib.sha256(content_bytes).hexdigest()[:16]
            file_name = f"{tool_name}_{digest}.json"
            file_pos = ""
            if self._use_canonical_port:
                try:
                    from monika.application.bootstrap import resolve_port
                    from monika.domain.ports.sandbox_storage_port import SandboxAndStoragePort

                    rec = resolve_port("sandbox_storage_port", SandboxAndStoragePort).save_spill_text(
                        "tool_results", tool_name or "tool", content_str
                    )
                    file_pos = str(rec.path)
                except Exception as port_err:
                    logger.debug(f"[ToolResultStorage] SandboxAndStoragePort fallback to dir: {port_err}")

            if not file_pos:
                file_path = self.storage_dir / file_name
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write(content_str)
                file_pos = str(file_path.as_posix())

            preview = content_str[:1200]
            omitted_items = max(0, total_items - 3) if isinstance(total_items, int) else None
            summary_payload: Dict[str, Any] = {
                "status": "spilled_to_disk",
                "_spill_status": "truncated",
                "tool_name": tool_name,
                "blob_id": file_pos,
                "file_path": file_pos,
                "full_output_file": file_pos,
                "bytes": len(content_bytes),
                "total_characters": len(content_str),
                "total_items": total_items,
                "omitted_items": omitted_items,
                "notice": (
                    f"Full result for '{tool_name}' ({len(content_bytes):,} bytes) was stored to disk. "
                    f'Call retrieve_spilled_context(blob_id="{file_pos}", offset=0, max_chars=8000) '
                    f'or read_file(path="{file_pos}") to inspect all entries.'
                ),
                "preview": preview,
            }
            logger.info(f"[ToolResultStorage] Spilled {len(content_bytes):,} bytes for '{tool_name}' -> {file_pos}")
            return summary_payload, True
        except Exception as e:
            logger.warning(f"[ToolResultStorage] Spillover error for '{tool_name}': {e}")
            return raw_result, False

    @classmethod
    def get_instance(cls) -> "ToolResultStorage":
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)


def get_tool_result_storage() -> ToolResultStorage:
    return ToolResultStorage.get_instance()
