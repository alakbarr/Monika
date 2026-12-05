# ==============================================================================
# File: infrastructure/providers/capabilities_catalog.py
# ==============================================================================

"""
Static Declarative Model Capabilities Catalog.
Loads known model capability definitions from `capabilities_catalog.json`.
"""

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Dict


@dataclass(frozen=True)
class ModelCapabilities:
    """Declarative capability flags for a model or family of models."""

    supports_tool_choice: bool = True
    supports_json_mode: bool = True
    supports_structured_output: bool = True
    supports_streaming: bool = True
    requires_reasoning_roundtrip: bool = False
    requires_reasoning_split: bool = False
    max_output_tokens: int = 8192
    context_window: int = 200000
    prompt_cache_strategy: str = "none"
    supports_caching: bool = False
    normalize_content: bool = False
    supports_native_thinking: bool = False
    supports_native_decisions: bool = False
    supports_vision: bool = False
    model_class: str = ""

    @property
    def supports_tool_calling(self) -> bool:
        """Backward/catalog alias for supports_tool_choice."""
        return self.supports_tool_choice

    @property
    def supports_structured_outputs(self) -> bool:
        """Plural alias matching startup_checks / catalog naming."""
        return self.supports_structured_output


def _load_catalog() -> tuple[Dict[str, ModelCapabilities], ModelCapabilities]:
    catalog_path = Path(__file__).with_name("capabilities_catalog.json")
    raw: Any = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise RuntimeError(f"Invalid capabilities catalog payload in {catalog_path}")
    models_raw = raw.get("models")
    defaults_raw = raw.get("defaults")
    if not isinstance(models_raw, dict) or not isinstance(defaults_raw, dict):
        raise RuntimeError(f"Malformed capabilities catalog sections in {catalog_path}")
    models: Dict[str, ModelCapabilities] = {}
    for model_id, fields in models_raw.items():
        if not isinstance(model_id, str) or not isinstance(fields, dict):
            raise RuntimeError(f"Malformed model capability entry for {model_id!r}")
        models[model_id] = ModelCapabilities(**fields)
    default_caps = ModelCapabilities(**defaults_raw)
    return models, default_caps


MODEL_CAPABILITIES: Dict[str, ModelCapabilities]
DEFAULT_CAPABILITIES: ModelCapabilities
MODEL_CAPABILITIES, DEFAULT_CAPABILITIES = _load_catalog()

__all__ = ["DEFAULT_CAPABILITIES", "MODEL_CAPABILITIES", "ModelCapabilities"]
