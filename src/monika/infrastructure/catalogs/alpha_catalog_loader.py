# ==============================================================================
# File: infrastructure/catalogs/alpha_catalog_loader.py
# Filesystem JSON Loader & FactorRegistry Hydrator
# ==============================================================================

"""Loads serialized alpha factor metadata from data/alpha_catalog/factors.json."""

from __future__ import annotations

import importlib.util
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
    def read_factor_source(cls, file_path: Path) -> str:
        """Read UTF-8 source text of a factor Python file."""
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"Factor source file not found: {path}")
        return path.read_text(encoding="utf-8")

    @classmethod
    def discover_factor_sources(cls, factors_dir: Path) -> list[tuple[Path, str]]:
        """Scan `factors_dir` recursively for non-dunder Python factor files and read their source."""
        root = Path(factors_dir)
        if not root.exists():
            return []
        entries: list[tuple[Path, str]] = []
        for py_path in sorted(root.rglob("*.py")):
            if py_path.name.startswith("__"):
                continue
            try:
                entries.append((py_path, py_path.read_text(encoding="utf-8")))
            except OSError as exc:
                logger.debug("Skipping unreadable factor source %s: %s", py_path, exc)
        return entries

    @classmethod
    def load_factor_compute(cls, module_name: str, file_path: Path) -> object:
        """Load a factor module by filesystem path and return its `compute` attribute."""
        spec = importlib.util.spec_from_file_location(module_name, file_path)
        if not spec or not spec.loader:
            raise ImportError(f"Unable to load factor module spec from {file_path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return getattr(mod, "compute")

    @classmethod
    def hydrate_factor_registry(cls, catalog_path: Optional[Path | str] = None) -> int:
        """Load JSON factor metadata and populate FactorRegistry's lazy manifest."""
        from monika.domain.indicators.alpha_zoo.registry import FactorRegistry

        catalog = cls.load_catalog_dict(catalog_path=catalog_path)
        if not catalog:
            FactorRegistry.ensure_zoo_loaded()
            return len(FactorRegistry.list_factors())
        return FactorRegistry.hydrate_from_catalog(catalog)
