"""Pure Domain Broker Universe Discovery & 9-Cluster Macro Correlation Classifier."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
from typing import Any

from monika.domain.market._global_council_specs import GLOBAL_SUB_CLUSTER_MAP
from monika.domain.market.instrument_identity import canonical_symbol, is_equity_cfd_symbol

MACRO_CORRELATION_CLUSTERS: tuple[str, ...] = (
    "PRECIOUS_METALS",
    "ENERGY",
    "CRYPTO",
    "EQUITY_INDICES",
    "USD_EUR_CORE",
    "USD_GBP_CORE",
    "USD_COMM",
    "JPY_CROSSES",
    "EUR_GBP_CROSSES",
)

_SUBCLUSTER_TO_9CLUSTER: dict[str, str] = {
    "METALS": "PRECIOUS_METALS",
    "ENERGY": "ENERGY",
    "CRYPTO": "CRYPTO",
    "US_EQ": "EQUITY_INDICES",
    "EU_EQ": "EQUITY_INDICES",
    "APAC_EQ": "EQUITY_INDICES",
    "JPY_X": "JPY_CROSSES",
    "EUR_X": "EUR_GBP_CROSSES",
    "GBP_X": "EUR_GBP_CROSSES",
    "COMM_X": "USD_COMM",
}


def _normalize_broker_symbol(raw_symbol: str) -> str:
    """Canonicalize broker symbol including single-char lowercase FX/metal contract suffixes (EURUSDm, XAUUSDc)."""
    stripped_ws = (raw_symbol or "").strip()
    if len(stripped_ws) >= 7 and stripped_ws[-1] in {"m", "c", "i", "r", "s", "x"} and stripped_ws[:-1].isupper():
        return canonical_symbol(stripped_ws[:-1])
    return canonical_symbol(stripped_ws)


def classify_macro_cluster(symbol: str) -> str:
    """Map canonical or broker symbol to its macro correlation cluster."""
    norm = _normalize_broker_symbol(symbol)
    if norm in ("EURUSD",):
        return "USD_EUR_CORE"
    if norm in ("GBPUSD",):
        return "USD_GBP_CORE"
    if norm in ("AUDUSD", "NZDUSD", "USDCAD", "USDCHF"):
        return "USD_COMM"
    if norm.endswith("JPY"):
        return "JPY_CROSSES"
    if norm in GLOBAL_SUB_CLUSTER_MAP:
        return _SUBCLUSTER_TO_9CLUSTER.get(GLOBAL_SUB_CLUSTER_MAP[norm], "OTHER_FX")
    if norm.startswith(("XAU", "XAG", "XPT", "XPD")):
        return "PRECIOUS_METALS"
    if norm.startswith(("XTI", "XBR", "WTI", "BRENT", "NGAS")):
        return "ENERGY"
    if norm.startswith(("BTC", "ETH", "SOL", "LTC", "XRP", "ADA")):
        return "CRYPTO"
    if is_equity_cfd_symbol(symbol) or is_equity_cfd_symbol(norm):
        return "EQUITY_CFD"
    if norm.startswith(("EUR", "GBP")):
        return "EUR_GBP_CROSSES"
    return "OTHER_FX"


def _is_equity_catalog_item(sym: str, path: str) -> bool:
    low_path = path.lower()
    if any(tok in low_path for tok in ("stock", "equit", "share", "nasdaq_eq", "nyse")):
        return True
    return is_equity_cfd_symbol(sym)


def _to_pos_float(val: object, default: float) -> float:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        fval = float(val)
        return fval if math.isfinite(fval) else default
    return default


def filter_liquid_broker_symbols(
    raw_symbols: Sequence[Mapping[str, Any]],
    *,
    include_equities: bool = False,
    max_symbols: int = 60,
) -> list[dict[str, Any]]:
    """Deduplicate MT5 broker catalog by canonical symbol, filter equities/junk, sort by spread."""
    eff_max = max(1, int(max_symbols))
    best_by_canonical: dict[str, dict[str, Any]] = {}

    for item in raw_symbols:
        raw_name = str(item.get("name") or item.get("symbol") or "").strip()
        if not raw_name:
            continue
        trade_mode = item.get("trade_mode")
        if trade_mode == 0:
            continue

        point = _to_pos_float(item.get("point"), 0.00001)
        spread = int(_to_pos_float(item.get("spread"), -1.0))
        if point <= 0.0 or spread < 0:
            continue

        norm = _normalize_broker_symbol(raw_name)
        path = str(item.get("path") or "")
        is_eq = _is_equity_catalog_item(norm, path)
        if is_eq and not include_equities:
            continue

        cluster = classify_macro_cluster(norm)
        visible = bool(item.get("visible", True))
        candidate = {
            "symbol": raw_name,
            "canonical": norm,
            "cluster": cluster,
            "digits": int(_to_pos_float(item.get("digits"), 5.0)),
            "point": point,
            "spread": spread,
            "spread_price": round(spread * point, 8),
            "is_equity": is_eq,
            "visible": visible,
            "source": "mt5_catalog",
        }

        prev = best_by_canonical.get(norm)
        if prev is None or (int(not visible), spread, len(raw_name)) < (
            int(not prev["visible"]),
            prev["spread"],
            len(str(prev["symbol"])),
        ):
            best_by_canonical[norm] = candidate

    ranked = sorted(
        best_by_canonical.values(),
        key=lambda row: (int(not row["visible"]), row["spread"], str(row["canonical"])),
    )
    return ranked[:eff_max]


__all__ = [
    "MACRO_CORRELATION_CLUSTERS",
    "classify_macro_cluster",
    "filter_liquid_broker_symbols",
]
