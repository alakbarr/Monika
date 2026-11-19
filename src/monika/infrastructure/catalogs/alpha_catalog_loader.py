# ==============================================================================
# File: infrastructure/catalogs/alpha_catalog_loader.py
# Filesystem JSON Loader & FactorRegistry Hydrator
# ==============================================================================

"""Loads serialized alpha factor metadata from data/alpha_catalog/factors.json."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from monika.core.paths import get_data_dir

logger = logging.getLogger("Monika.Infrastructure.AlphaCatalogLoader")


class AlphaCatalogLoader:
    """Infrastructure adapter for reading compiled JSON alpha catalogs."""

    @classmethod
    def get_default_catalog_path(cls) -> Path:
        return get_data_dir() / "alpha_catalog" / "factors.json"

    @classmethod
    def load_catalog_dict(cls, catalog_path: Optional[Path | str] = None) -> dict[str, Any]:
        """Read and return the ``factors`` dictionary from JSON catalog, or {} if missing."""
        path = Path(catalog_path) if catalog_path is not None else cls.get_default_catalog_path()
        if not path.is_file():
            logger.debug("Alpha catalog file not found at %s", path)
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                logger.warning("Alpha catalog root at %s must be a JSON object", path)
                return {}
            factors = payload.get("factors", {})
            return factors if isinstance(factors, dict) else {}
        except Exception as exc:
            logger.warning("Failed to parse alpha catalog at %s: %s", path, exc)
            return {}

    @classmethod
    def hydrate_factor_registry(cls, catalog_path: Optional[Path | str] = None) -> int:
        """Load JSON factor metadata and populate FactorRegistry's lazy manifest."""
        from monika.domain.indicators.alpha_zoo.registry import FactorRegistry

        catalog = cls.load_catalog_dict(catalog_path=catalog_path)
        if not catalog:
            FactorRegistry.ensure_zoo_loaded()
            return len(FactorRegistry.list_factors())
        return FactorRegistry.hydrate_from_catalog(catalog)
