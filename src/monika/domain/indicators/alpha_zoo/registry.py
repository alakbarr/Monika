# ==============================================================================
# File: indicators/alpha_zoo/registry.py
# Monika Enterprise Factor Registry & Static Metadata Engine
# ==============================================================================

"""
Factor Registry with Static AST Metadata Extraction, Thread-Safe Caching,
and Strict Causal NaN Dependency Masking.

Guarantees:
- Thread-safe lazy factor discovery & loading via ``threading.RLock``.
- Zero filesystem JSON I/O inside Domain: metadata is extracted statically via
  AST from domain factor modules or pushed in via ``hydrate_from_catalog``.
- Accurate ``direction`` and ``requires_cross_section`` propagation.
- Strict input validation against the evaluated DataFrame (after synthesizing
  derived OHLCV fields like ``amount`` and typical ``vwap``).
- Unconditional warmup NaN masking even when input length < min_warmup_bars.
"""

from __future__ import annotations

import ast
import logging
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import numpy as np
import pandas as pd

from monika.domain.indicators.alpha_zoo.meta import AlphaCategory, AlphaDirection, AlphaMeta
from monika.domain.ports.auth_mcp_port import AlphaCatalogPort


class RegistryError(KeyError):
    """Raised when factor registration, compilation, or execution violates invariants."""


FactorCallable = Callable[..., Union[pd.Series, pd.DataFrame]]


def _wrap_factor_callable(fn: Callable[..., object]) -> FactorCallable:
    def _wrapped(*args: Any, **kwargs: Any) -> Union[pd.Series, pd.DataFrame]:
        res = fn(*args, **kwargs)
        if isinstance(res, (pd.Series, pd.DataFrame)):
            return res
        return pd.Series(res)

    return _wrapped


_VALID_CATEGORIES: dict[str, AlphaCategory] = {
    "momentum": "momentum",
    "mean_reversion": "mean_reversion",
    "volatility": "volatility",
    "volume": "volume",
    "liquidity": "liquidity",
    "trend": "trend",
    "structural": "structural",
    "fundamental": "fundamental",
    "risk_premia": "risk_premia",
    "microstructure": "microstructure",
}

_VALID_DIRECTIONS: dict[str, AlphaDirection] = {
    "positive_bullish": "positive_bullish",
    "positive_bearish": "positive_bearish",
    "neutral_volatility": "neutral_volatility",
}


def _normalize_category(raw: Any) -> AlphaCategory:
    cat = str(raw or "momentum").lower().strip()
    if cat in {"reversal", "mean-reversion"}:
        cat = "mean_reversion"
    return _VALID_CATEGORIES.get(cat, "momentum")


def _normalize_direction(raw: Any) -> AlphaDirection:
    return _VALID_DIRECTIONS.get(str(raw or "positive_bullish"), "positive_bullish")


def parse_alpha_meta_from_source(source: str, *, fallback_name: str, filename: str = "<alpha_factor>") -> AlphaMeta:
    """Extract ``__alpha_meta__`` from Python factor source text via pure static AST parsing."""
    tree = ast.parse(source, filename=filename)

    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__alpha_meta__":
                    try:
                        raw_dict = ast.literal_eval(node.value)
                        if not isinstance(raw_dict, dict):
                            raise ValueError("__alpha_meta__ is not a dict")
                        factor_id = raw_dict.get("name") or raw_dict.get("id") or fallback_name
                        cat = raw_dict.get("category")
                        if not cat and raw_dict.get("theme"):
                            themes = raw_dict["theme"]
                            cat = themes[0] if isinstance(themes, list) and themes else str(themes)

                        warmup = int(raw_dict.get("min_warmup_bars") or 5)
                        lookback = int(raw_dict.get("lookback") or warmup)
                        decay = int(raw_dict.get("decay_horizon") or 5)

                        return AlphaMeta(
                            name=str(factor_id),
                            category=_normalize_category(cat),
                            lookback=lookback,
                            columns_required=list(raw_dict.get("columns_required", ["close"])),
                            min_warmup_bars=warmup,
                            decay_horizon=decay,
                            direction=_normalize_direction(raw_dict.get("direction")),
                            requires_cross_section=bool(raw_dict.get("requires_cross_section", False)),
                            formula_latex=str(raw_dict.get("formula_latex", "")),
                            description=str(
                                raw_dict.get("description") or raw_dict.get("nickname") or raw_dict.get("notes", "")
                            ),
                        )
                    except Exception as err:
                        raise RegistryError(f"Failed to parse __alpha_meta__ in {filename}: {err}") from err

    raise RegistryError(f"No valid __alpha_meta__ found in {filename}")


def load_alpha_meta_from_py(
    file_path: Union[str, Path],
    *,
    catalog_port: Optional[AlphaCatalogPort] = None,
) -> AlphaMeta:
    """Extract ``__alpha_meta__`` from a Python factor file via the injected AlphaCatalogPort."""
    path = Path(file_path)
    port = catalog_port or FactorRegistry.get_catalog_port()
    try:
        source = port.read_factor_source(path)
    except FileNotFoundError as err:
        raise RegistryError(f"Factor source file not found: {path}") from err
    return parse_alpha_meta_from_source(source, fallback_name=path.stem, filename=str(path))


def _synthesize_eval_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Ensure ``amount`` and causal typical-price ``vwap`` exist when base OHLCV columns are present."""
    df_eval = df.copy(deep=False)
    if "amount" not in df_eval.columns and "close" in df_eval.columns and "volume" in df_eval.columns:
        df_eval["amount"] = df_eval["close"] * df_eval["volume"]
    if (
        "vwap" not in df_eval.columns
        and "high" in df_eval.columns
        and "low" in df_eval.columns
        and "close" in df_eval.columns
    ):
        df_eval["vwap"] = (df_eval["high"] + df_eval["low"] + df_eval["close"]) / 3.0
    return df_eval


class FactorRegistry:
    """Thread-safe central registry and execution engine for quantitative alpha factors."""

    _LOCK = threading.RLock()
    _FACTORS: Dict[str, Tuple[FactorCallable, AlphaMeta]] = {}
    _LAZY_MANIFEST: Dict[str, Tuple[Path, AlphaMeta]] = {}
    _MANIFEST_LOADED: bool = False
    _ZOO_LOADED: bool = False
    _CATALOG_PORT: Optional[AlphaCatalogPort] = None

    @classmethod
    def configure_catalog_port(cls, port: Optional[AlphaCatalogPort]) -> None:
        """Inject the infrastructure AlphaCatalogPort used for factor discovery & loading."""
        with cls._LOCK:
            cls._CATALOG_PORT = port

    @classmethod
    def get_catalog_port(cls) -> AlphaCatalogPort:
        """Return the injected AlphaCatalogPort or fail closed if not bootstrapped."""
        port = cls._CATALOG_PORT
        if port is None:
            raise RegistryError(
                "AlphaCatalogPort not configured on FactorRegistry. "
                "Call bootstrap.register_canonical_ports_in_container() or FactorRegistry.configure_catalog_port()."
            )
        return port

    @classmethod
    def _alias_names(cls, factor_id: str, py_path: Path) -> List[str]:
        """Generate canonical lookup aliases for a factor path and ID."""
        aliases = [factor_id]
        stem = py_path.stem
        if stem != factor_id:
            aliases.append(stem)
        parent_pkg = py_path.parent.name
        if parent_pkg == "microsoft_qlib_158":
            aliases.append(f"qlib_{stem}")
            if factor_id.startswith("qlib158_"):
                short_id = factor_id.removeprefix("qlib158_")
                aliases.append(f"qlib_{short_id}")
                match = re.match(r"(.*?_)?([a-zA-Z]+)(\d+)$", short_id)
                if match:
                    aliases.append(f"qlib_{match.group(2)}_{match.group(3)}")
        elif parent_pkg == "worldquant_101" and factor_id.startswith("alpha101_"):
            num = factor_id.removeprefix("alpha101_")
            aliases.append(f"wq_alpha_{num}")
            aliases.append(f"alpha_{num}")
        elif parent_pkg == "academic":
            aliases.append(f"academic_{stem}")
        return aliases

    @classmethod
    def ensure_zoo_loaded(cls) -> None:
        """Lazily populate the manifest via AlphaCatalogPort if not already hydrated."""
        with cls._LOCK:
            if cls._MANIFEST_LOADED:
                return
            port = cls._CATALOG_PORT
            if port is not None:
                factors_dir = Path(__file__).resolve().parent / "factors"
                for py_path, source in port.discover_factor_sources(factors_dir):
                    try:
                        meta = parse_alpha_meta_from_source(source, fallback_name=py_path.stem, filename=str(py_path))
                    except RegistryError:
                        continue
                    for key in cls._alias_names(meta.name, py_path):
                        cls._LAZY_MANIFEST[key] = (py_path, meta)
                cls._MANIFEST_LOADED = True

    @classmethod
    def hydrate_from_catalog(cls, catalog: Dict[str, Any]) -> int:
        """Hydrate lazy manifest from an externally loaded JSON catalog mapping (injected from Infrastructure)."""
        factors_dir = Path(__file__).resolve().parent / "factors"
        with cls._LOCK:
            loaded = 0
            for factor_key, f_data in catalog.items():
                family = str(f_data.get("family") or "")
                file_name = str(f_data.get("file_name") or "")
                if not family or not file_name:
                    continue
                py_path = factors_dir / family / file_name
                if not py_path.is_file():
                    continue
                factor_id = str(f_data.get("id") or factor_key)
                cat = f_data.get("category") or (
                    f_data.get("theme", ["momentum"])[0] if f_data.get("theme") else "momentum"
                )
                warmup = int(f_data.get("min_warmup_bars") or 5)
                meta = AlphaMeta(
                    name=factor_id,
                    category=_normalize_category(cat),
                    lookback=int(f_data.get("lookback") or warmup),
                    columns_required=list(f_data.get("columns_required", ["close"])),
                    min_warmup_bars=warmup,
                    decay_horizon=int(f_data.get("decay_horizon") or 5),
                    direction=_normalize_direction(f_data.get("direction")),
                    requires_cross_section=bool(f_data.get("requires_cross_section", False)),
                    formula_latex=str(f_data.get("formula_latex", "")),
                    description=str(
                        f_data.get("description") or f_data.get("notes") or f"{factor_id} quantitative alpha factor"
                    ),
                )
                for key in cls._alias_names(meta.name, py_path):
                    cls._LAZY_MANIFEST[key] = (py_path, meta)
                loaded += 1
            if loaded > 0:
                cls._MANIFEST_LOADED = True
            return loaded

    @classmethod
    def _resolve_alias(cls, name: str) -> Optional[str]:
        if "_" in name:
            parts = name.split("_")
            if len(parts) == 3 and parts[2].isdigit():
                return f"{parts[0]}_{parts[1]}{parts[2]}"
            match = re.match(r"(qlib_\w+?)(\d+)$", name)
            if match:
                return f"{match.group(1)}_{match.group(2)}"
        return None

    @classmethod
    def register(cls, meta: AlphaMeta) -> Callable[[FactorCallable], FactorCallable]:
        """Decorator to register a factor calculation function with its AlphaMeta."""

        def decorator(fn: FactorCallable) -> FactorCallable:
            with cls._LOCK:
                cls._FACTORS[meta.name] = (fn, meta)
            return fn

        return decorator

    @classmethod
    def register_manual(cls, name: str, fn: FactorCallable, meta: AlphaMeta) -> None:
        """Explicitly register a factor callable and its metadata."""
        with cls._LOCK:
            cls._FACTORS[name] = (fn, meta)

    @classmethod
    def get(cls, name: str) -> Tuple[FactorCallable, AlphaMeta]:
        with cls._LOCK:
            if name not in cls._FACTORS:
                cls.ensure_zoo_loaded()

            if name in cls._FACTORS:
                return cls._FACTORS[name]

            target_key = name
            if target_key not in cls._LAZY_MANIFEST:
                alt = cls._resolve_alias(target_key)
                if alt and alt in cls._LAZY_MANIFEST:
                    target_key = alt

            if target_key in cls._LAZY_MANIFEST:
                py_path, meta = cls._LAZY_MANIFEST[target_key]
                port = cls.get_catalog_port()
                raw_fn = port.load_factor_compute(f"alpha_zoo_{meta.name}", py_path)
                if callable(raw_fn):
                    fn = _wrap_factor_callable(raw_fn)
                    cls._FACTORS[meta.name] = (fn, meta)
                    cls._FACTORS[name] = (fn, meta)
                    if target_key != name:
                        cls._FACTORS[target_key] = (fn, meta)
                    return cls._FACTORS[name]

            alt_name = cls._resolve_alias(name)
            if alt_name and alt_name in cls._FACTORS:
                return cls._FACTORS[alt_name]

        raise RegistryError(f"Factor '{name}' is not registered in FactorRegistry")

    @classmethod
    def list_factors(
        cls,
        category: Optional[str] = None,
        *,
        requires_cross_section: Optional[bool] = None,
    ) -> List[AlphaMeta]:
        with cls._LOCK:
            cls.ensure_zoo_loaded()
            unique_metas: Dict[str, AlphaMeta] = {}
            for _, meta in cls._FACTORS.values():
                if meta.name not in unique_metas:
                    unique_metas[meta.name] = meta
            for _, meta in cls._LAZY_MANIFEST.values():
                if meta.name not in unique_metas:
                    unique_metas[meta.name] = meta
            factors = list(unique_metas.values())
        if category is not None:
            factors = [m for m in factors if m.category == category]
        if requires_cross_section is not None:
            factors = [m for m in factors if m.requires_cross_section is requires_cross_section]
        return sorted(factors, key=lambda m: m.name)

    @classmethod
    def clear(cls) -> None:
        """Clears the registry loaded factors and manifest cache."""
        with cls._LOCK:
            cls._FACTORS.clear()
            cls._LAZY_MANIFEST.clear()
            cls._MANIFEST_LOADED = False
            cls._ZOO_LOADED = False

    @classmethod
    def compute(
        cls,
        name: str,
        df: pd.DataFrame,
        strict_masking: bool = True,
        precomputed_panel: Optional[Dict[str, pd.DataFrame]] = None,
    ) -> pd.Series:
        """Execute a single-asset factor calculation with deterministic NaN masking and warmup enforcement."""
        fn, meta = cls.get(name)
        df_eval = _synthesize_eval_frame(df)

        for col in meta.columns_required:
            if col not in df_eval.columns:
                raise RegistryError(
                    f"Factor '{name}' requires column '{col}', but input columns are: {list(df_eval.columns)}"
                )

        panel_dict = (
            precomputed_panel
            if precomputed_panel is not None
            else {c: pd.DataFrame({"asset": df_eval[c]}) for c in df_eval.columns}
        )
        try:
            res = fn(panel_dict)
        except Exception:
            try:
                res = fn(df_eval)
            except Exception as err:
                raise RegistryError(f"Error computing factor '{name}': {err}") from err

        if isinstance(res, pd.DataFrame):
            if res.shape[1] == 1:
                res = res.iloc[:, 0]
            else:
                raise RegistryError(f"Factor '{name}' returned multi-column DataFrame instead of Series")

        if isinstance(res, pd.Series):
            out_index = res.index
            vals = res.to_numpy(dtype=np.float64, na_value=np.nan, copy=True)
        else:
            res_s = pd.Series(res, index=df.index)
            out_index = res_s.index
            vals = res_s.to_numpy(dtype=np.float64, na_value=np.nan, copy=True)

        vals[~np.isfinite(vals)] = np.nan

        if strict_masking:
            if len(vals) == len(df_eval) and out_index.equals(df_eval.index):
                invalid = np.zeros(len(vals), dtype=bool)
                for col in meta.columns_required:
                    invalid |= pd.isna(df_eval[col].to_numpy(copy=False))
                vals[invalid] = np.nan
            else:
                valid_mask = pd.Series(True, index=df_eval.index)
                for col in meta.columns_required:
                    valid_mask = valid_mask & df_eval[col].notna()
                s_tmp = pd.Series(vals, index=out_index, name=name).where(valid_mask, np.nan)
                vals = s_tmp.to_numpy(dtype=np.float64, na_value=np.nan, copy=True)
                out_index = s_tmp.index

        if meta.min_warmup_bars > 0:
            if len(vals) < meta.min_warmup_bars:
                vals[:] = np.nan
            elif meta.min_warmup_bars > 1:
                vals[: meta.min_warmup_bars - 1] = np.nan

        return pd.Series(vals, index=out_index, name=name)

    @classmethod
    def compute_all(
        cls,
        df: pd.DataFrame,
        category: Optional[str] = None,
        strict_masking: bool = True,
        *,
        include_cross_sectional: bool = False,
    ) -> pd.DataFrame:
        """Compute registered factors into a wide DataFrame with shared panel allocation."""
        results: Dict[str, pd.Series] = {}
        cs_filter = None if include_cross_sectional else False
        target_factors = cls.list_factors(category=category, requires_cross_section=cs_filter)

        df_eval = _synthesize_eval_frame(df)
        base_panel = {c: pd.DataFrame({"asset": df_eval[c]}) for c in df_eval.columns}

        for meta in target_factors:
            try:
                results[meta.name] = cls.compute(
                    meta.name,
                    df_eval,
                    strict_masking=strict_masking,
                    precomputed_panel=base_panel,
                )
            except Exception:
                results[meta.name] = pd.Series(np.nan, index=df.index, name=meta.name)

        return pd.DataFrame(results, index=df.index)

    @classmethod
    def load_zoo_factors(cls, factors_dir: Optional[Path | str] = None) -> int:
        """Eagerly load factor modules from a directory (or default domain factors directory)."""
        if factors_dir is None:
            cls.ensure_zoo_loaded()
            cls._ZOO_LOADED = True
            return len(cls.list_factors())

        port = cls.get_catalog_port()
        root = Path(factors_dir)
        loaded_count = 0
        for py_path, source in port.discover_factor_sources(root):
            try:
                meta = parse_alpha_meta_from_source(source, fallback_name=py_path.stem, filename=str(py_path))
                raw_fn = port.load_factor_compute(f"alpha_zoo_{meta.name}", py_path)
                if callable(raw_fn):
                    fn = _wrap_factor_callable(raw_fn)
                    for key in cls._alias_names(meta.name, py_path):
                        cls.register_manual(key, fn, meta)
                    loaded_count += 1
            except Exception as exc:
                logging.getLogger(__name__).debug("Skipping unloadable alpha factor %s: %s", py_path, exc)
                continue
        return loaded_count
