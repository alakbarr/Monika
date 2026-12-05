# ==============================================================================
# File: core/config/custom_strategy_profiles.py
# ==============================================================================

"""Dynamic Custom Strategy Profiles Registry, Hard Safety Bounds, and HMAC-SHA256 Certification.

Pure monika.core.config module (zero domain/application/infrastructure imports) upholding
.importlinter Contract #1 (Core Layer Boundary).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import math
from pathlib import Path
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from monika.core.paths import atomic_write_text, get_data_dir

logger = logging.getLogger("TradingAgent.Config.CustomStrategyProfiles")

DecisionModeLiteral = Literal["ai_only", "hybrid", "quant_profile"]
AIEngineLiteral = Literal["classic_confluence", "macro_regime_council"]

BUILTIN_RESERVED_PROFILE_IDS: frozenset[str] = frozenset(
    {
        "profile_a_conservative",
        "profile_b_optimal",
        "profile_c_low_dd",
        "ai_only",
        "hybrid_optimal",
        "hybrid_macro_council",
        # Canonical built-in aliases
        "conservative",
        "optimal",
        "low_dd",
        "pure_quant",
        "classic",
        "default",
        "hybrid",
        "macro_council",
    }
)

_PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
_SAFE_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

MIN_RISK_PCT_PER_TRADE = 0.10
MAX_RISK_PCT_PER_TRADE = 3.0
MIN_DAILY_DD_PCT = 1.0
MAX_DAILY_DD_PCT = 12.0
MIN_WEEKLY_DD_PCT = 2.0
MAX_WEEKLY_DD_PCT = 20.0
MIN_RR_RATIO_FLOOR = 1.2


def _ensure_finite(val: float, label: str) -> float:
    if not math.isfinite(val):
        raise ValueError(f"{label} must be finite, got {val!r}")
    return float(val)


class StatisticalCertification(BaseModel):
    """Cryptographically bound 8-Point Institutional Statistical Proof scorecard."""

    model_config = ConfigDict(extra="forbid")

    verified_run_id: str = Field(..., min_length=1, max_length=128)
    mission_id: str | None = Field(default=None, max_length=128)
    key_id: str = Field(default="k1", min_length=1, max_length=32)
    certification_hmac: str = Field(..., min_length=64, max_length=64)
    strategy_code_hashes: dict[str, str] = Field(default_factory=dict)
    dataset_hash: str = Field(..., min_length=16, max_length=128)
    data_source: str = Field(default="mt5_local_db", min_length=1, max_length=64)
    n_trials_total: int = Field(..., ge=1)
    n_effective_trials: int = Field(..., ge=1)
    holdout_peeks: int = Field(..., ge=1, le=15)
    is_pf: float = Field(..., ge=0.0)
    oos_pf: float = Field(..., ge=0.0)
    oos_pf_lcb_95: float = Field(..., ge=0.0)
    dsr: float = Field(..., ge=0.0, le=1.0)
    fdr_q_value: float = Field(..., ge=0.0, le=1.0)
    cscv_pbo: float = Field(..., ge=0.0, le=1.0)
    jackknife_trimmed_pf: float = Field(..., ge=0.0)
    stressed_2x_pf: float = Field(..., ge=0.0)
    plateau_min_pf: float = Field(..., ge=0.0)
    oos_first_half_pf: float = Field(..., ge=0.0)
    oos_second_half_pf: float = Field(..., ge=0.0)
    max_single_symbol_share: float = Field(..., ge=0.0, le=1.0)
    mc_var95_dd: float = Field(..., ge=0.0, le=100.0)
    mc_var99_dd: float = Field(..., ge=0.0, le=100.0)
    risk_of_ruin_prob: float = Field(..., ge=0.0, le=1.0)
    oos_weeks: int = Field(..., ge=1)
    oos_trades: int = Field(..., ge=1)
    oos_trades_per_week: float = Field(..., ge=0.0)
    profitable_weeks_pct: float = Field(..., ge=0.0, le=100.0)
    worst_week_pnl_pct: float = Field(..., ge=-100.0, le=1000.0)
    max_consecutive_losing_weeks: int = Field(..., ge=0)
    all_8_gates_passed: bool = Field(...)
    scorecard_lines_id: list[str] = Field(default_factory=list)
    certified_at_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @field_validator("certification_hmac")
    @classmethod
    def _validate_hmac_hex(cls, value: str) -> str:
        low = value.strip().lower()
        if not _SAFE_HEX_RE.match(low):
            raise ValueError("certification_hmac must be a 64-char lowercase hex SHA-256 HMAC")
        return low

    @field_validator("strategy_code_hashes")
    @classmethod
    def _validate_code_hashes(cls, value: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for sid, digest in value.items():
            sid_clean = str(sid).strip()
            dig_clean = str(digest).strip().lower()
            if not sid_clean or not _SAFE_HEX_RE.match(dig_clean):
                raise ValueError(f"Invalid strategy_code_hashes entry for {sid!r}")
            cleaned[sid_clean] = dig_clean
        return cleaned

    @model_validator(mode="after")
    def _validate_finite_floats(self) -> StatisticalCertification:
        for fname in (
            "is_pf",
            "oos_pf",
            "oos_pf_lcb_95",
            "dsr",
            "fdr_q_value",
            "cscv_pbo",
            "jackknife_trimmed_pf",
            "stressed_2x_pf",
            "plateau_min_pf",
            "oos_first_half_pf",
            "oos_second_half_pf",
            "max_single_symbol_share",
            "mc_var95_dd",
            "mc_var99_dd",
            "risk_of_ruin_prob",
            "oos_trades_per_week",
            "profitable_weeks_pct",
            "worst_week_pnl_pct",
        ):
            _ensure_finite(getattr(self, fname), fname)
        return self


class CustomStrategyProfileSpec(BaseModel):
    """Validated custom trading strategy profile persisted atomically in custom_profiles.json."""

    model_config = ConfigDict(extra="forbid")

    profile_id: str = Field(..., min_length=3, max_length=64)
    label: str = Field(..., min_length=3, max_length=120)
    short_name: str = Field(..., min_length=2, max_length=48)
    description: str = Field(..., min_length=5, max_length=500)
    decision_mode: DecisionModeLiteral = Field(default="quant_profile")
    ai_engine: AIEngineLiteral = Field(default="classic_confluence")
    expected_trades_per_year: str = Field(..., min_length=1, max_length=32)
    expected_win_rate_pct: str = Field(..., min_length=1, max_length=32)
    expected_cagr_pct: str = Field(..., min_length=1, max_length=32)
    expected_max_dd_pct: str = Field(..., min_length=1, max_length=32)
    risk: dict[str, Any] = Field(default_factory=dict)
    strategies: dict[str, dict[str, Any]] = Field(default_factory=dict)
    custom_strategy_ids: list[str] = Field(default_factory=list)
    asset_universe: list[str] = Field(..., min_length=1)
    aliases: list[str] = Field(default_factory=list)
    auto_execute_min_confluence: int | None = Field(default=None, ge=1, le=20)
    statistical_certification: StatisticalCertification = Field(...)
    created_at_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @field_validator("profile_id")
    @classmethod
    def _validate_profile_id(cls, value: str) -> str:
        clean = value.strip().lower()
        if not _PROFILE_ID_RE.match(clean):
            raise ValueError("profile_id must match ^[a-z][a-z0-9_]{2,63}$")
        if clean in BUILTIN_RESERVED_PROFILE_IDS:
            raise ValueError(f"profile_id {clean!r} collides with a built-in Monika profile")
        return clean

    @field_validator("asset_universe")
    @classmethod
    def _normalize_universe(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in value:
            sym = str(raw).strip().upper()
            if sym and sym not in seen:
                seen.add(sym)
                out.append(sym)
        if not out:
            raise ValueError("asset_universe must contain at least one valid symbol")
        return out

    @field_validator("custom_strategy_ids")
    @classmethod
    def _normalize_custom_ids(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in value:
            cid = str(raw).strip()
            if cid and cid not in seen:
                seen.add(cid)
                out.append(cid)
        return out

    @field_validator("aliases")
    @classmethod
    def _validate_aliases(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for raw in value:
            alias = str(raw).strip().lower()
            if not alias:
                continue
            if alias in BUILTIN_RESERVED_PROFILE_IDS:
                raise ValueError(f"Alias {alias!r} collides with a built-in Monika profile")
            if alias not in out:
                out.append(alias)
        return out

    @model_validator(mode="after")
    def _validate_safety_bounds_and_certification(self) -> CustomStrategyProfileSpec:
        if not self.custom_strategy_ids and not self.strategies:
            raise ValueError("Custom profile must reference at least one custom_strategy_id or strategy config")

        risk_pct = _ensure_finite(float(self.risk.get("risk_percent_per_trade", 1.0)), "risk_percent_per_trade")
        if not (MIN_RISK_PCT_PER_TRADE <= risk_pct <= MAX_RISK_PCT_PER_TRADE):
            raise ValueError(
                f"risk_percent_per_trade={risk_pct} outside safe bounds "
                f"[{MIN_RISK_PCT_PER_TRADE}, {MAX_RISK_PCT_PER_TRADE}]"
            )

        daily_dd = _ensure_finite(float(self.risk.get("max_daily_drawdown_percent", 4.0)), "max_daily_drawdown_percent")
        if not (MIN_DAILY_DD_PCT <= daily_dd <= MAX_DAILY_DD_PCT):
            raise ValueError(
                f"max_daily_drawdown_percent={daily_dd} outside safe bounds [{MIN_DAILY_DD_PCT}, {MAX_DAILY_DD_PCT}]"
            )

        weekly_dd = _ensure_finite(
            float(self.risk.get("max_weekly_drawdown_percent", 8.0)), "max_weekly_drawdown_percent"
        )
        if not (MIN_WEEKLY_DD_PCT <= weekly_dd <= MAX_WEEKLY_DD_PCT):
            raise ValueError(
                f"max_weekly_drawdown_percent={weekly_dd} outside safe bounds "
                f"[{MIN_WEEKLY_DD_PCT}, {MAX_WEEKLY_DD_PCT}]"
            )

        min_rr = _ensure_finite(float(self.risk.get("min_rr_ratio", 1.5)), "min_rr_ratio")
        if min_rr < MIN_RR_RATIO_FLOOR:
            raise ValueError(f"min_rr_ratio={min_rr} below safety floor {MIN_RR_RATIO_FLOOR}")

        if not self.statistical_certification.all_8_gates_passed:
            raise ValueError(
                "Custom profile rejected (fail-closed): statistical_certification.all_8_gates_passed is False"
            )

        for cid in self.custom_strategy_ids:
            if cid not in self.statistical_certification.strategy_code_hashes:
                raise ValueError(
                    f"Custom profile rejected (fail-closed): missing strategy_code_hashes entry for {cid!r}"
                )
        return self


def canonical_certification_payload(profile_id: str, cert: StatisticalCertification | Mapping[str, Any]) -> bytes:
    """Build deterministic canonical JSON bytes signed by HMAC-SHA256."""
    raw = cert.model_dump() if isinstance(cert, StatisticalCertification) else dict(cert)
    signed_fields = {
        "profile_id": str(profile_id).strip().lower(),
        "verified_run_id": raw.get("verified_run_id"),
        "mission_id": raw.get("mission_id"),
        "key_id": raw.get("key_id", "k1"),
        "strategy_code_hashes": dict(sorted((raw.get("strategy_code_hashes") or {}).items())),
        "dataset_hash": raw.get("dataset_hash"),
        "data_source": raw.get("data_source"),
        "n_trials_total": raw.get("n_trials_total"),
        "n_effective_trials": raw.get("n_effective_trials"),
        "holdout_peeks": raw.get("holdout_peeks"),
        "is_pf": raw.get("is_pf"),
        "oos_pf": raw.get("oos_pf"),
        "oos_pf_lcb_95": raw.get("oos_pf_lcb_95"),
        "dsr": raw.get("dsr"),
        "fdr_q_value": raw.get("fdr_q_value"),
        "cscv_pbo": raw.get("cscv_pbo"),
        "jackknife_trimmed_pf": raw.get("jackknife_trimmed_pf"),
        "stressed_2x_pf": raw.get("stressed_2x_pf"),
        "plateau_min_pf": raw.get("plateau_min_pf"),
        "oos_first_half_pf": raw.get("oos_first_half_pf"),
        "oos_second_half_pf": raw.get("oos_second_half_pf"),
        "max_single_symbol_share": raw.get("max_single_symbol_share"),
        "mc_var95_dd": raw.get("mc_var95_dd"),
        "mc_var99_dd": raw.get("mc_var99_dd"),
        "risk_of_ruin_prob": raw.get("risk_of_ruin_prob"),
        "oos_weeks": raw.get("oos_weeks"),
        "oos_trades": raw.get("oos_trades"),
        "oos_trades_per_week": raw.get("oos_trades_per_week"),
        "profitable_weeks_pct": raw.get("profitable_weeks_pct"),
        "worst_week_pnl_pct": raw.get("worst_week_pnl_pct"),
        "max_consecutive_losing_weeks": raw.get("max_consecutive_losing_weeks"),
        "all_8_gates_passed": bool(raw.get("all_8_gates_passed", False)),
    }
    return json.dumps(signed_fields, sort_keys=True, separators=(",", ":")).encode("utf-8")


def compute_certification_hmac(
    profile_id: str,
    cert: StatisticalCertification | Mapping[str, Any],
    secret: bytes,
) -> str:
    """Compute HMAC-SHA256 hex digest binding a custom profile's statistical proof to the server secret."""
    if not isinstance(secret, (bytes, bytearray)) or len(secret) == 0:
        raise ValueError("HMAC secret must be non-empty bytes")
    payload = canonical_certification_payload(profile_id, cert)
    return hmac.new(bytes(secret), payload, hashlib.sha256).hexdigest()


def verify_profile_certification_signature(
    spec: CustomStrategyProfileSpec,
    *,
    active_secret: bytes,
    previous_secret: bytes | None = None,
    current_strategy_code_hashes: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """Verify key-rotation-aware HMAC-SHA256 certification and optional runtime code-hash integrity."""
    cert = spec.statistical_certification
    if not cert.all_8_gates_passed:
        return False, "Certification gate flag all_8_gates_passed is False"

    expected_active = compute_certification_hmac(spec.profile_id, cert, active_secret)
    sig_valid = hmac.compare_digest(expected_active, cert.certification_hmac)
    if not sig_valid and previous_secret is not None and len(previous_secret) > 0:
        expected_prev = compute_certification_hmac(spec.profile_id, cert, previous_secret)
        sig_valid = hmac.compare_digest(expected_prev, cert.certification_hmac)

    if not sig_valid:
        return False, "HMAC-SHA256 certification signature mismatch (tampered or forged)"

    if current_strategy_code_hashes is not None:
        for cid in spec.custom_strategy_ids:
            certified_hash = cert.strategy_code_hashes.get(cid)
            live_hash = current_strategy_code_hashes.get(cid)
            if not certified_hash or not live_hash:
                return False, f"Missing runtime strategy code hash for {cid!r}"
            if not hmac.compare_digest(certified_hash.lower(), str(live_hash).strip().lower()):
                return False, f"Strategy {cid!r} code modified after certification (fail-closed)"

    return True, "OK"


def get_custom_profiles_path(path: Path | str | None = None) -> Path:
    """Resolve canonical custom_profiles.json path under get_data_dir()."""
    if path is not None:
        return Path(path)
    return get_data_dir() / "profiles" / "custom_profiles.json"


def load_custom_profiles(path: Path | str | None = None) -> dict[str, CustomStrategyProfileSpec]:
    """Load validated custom profiles from disk, skipping corrupt entries safely."""
    target = get_custom_profiles_path(path)
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("[CustomProfiles] Failed reading %s: %s", target, exc)
        return {}
    if not isinstance(raw, dict):
        logger.warning("[CustomProfiles] Expected JSON object in %s, got %s", target, type(raw).__name__)
        return {}
    profiles_raw = raw.get("profiles", raw)
    if not isinstance(profiles_raw, dict):
        return {}

    loaded: dict[str, CustomStrategyProfileSpec] = {}
    for pid, entry in profiles_raw.items():
        if not isinstance(entry, dict):
            continue
        try:
            spec = CustomStrategyProfileSpec.model_validate(entry)
            loaded[spec.profile_id] = spec
        except Exception as exc:
            logger.warning("[CustomProfiles] Rejected invalid custom profile %r: %s", pid, exc)
    return loaded


def save_custom_profile(
    spec: CustomStrategyProfileSpec,
    *,
    path: Path | str | None = None,
    active_secret: bytes | None = None,
    previous_secret: bytes | None = None,
) -> Path:
    """Validate and atomically persist a custom strategy profile to custom_profiles.json."""
    if active_secret is not None:
        ok, reason = verify_profile_certification_signature(
            spec, active_secret=active_secret, previous_secret=previous_secret
        )
        if not ok:
            raise ValueError(f"Cannot persist custom profile {spec.profile_id!r}: {reason}")

    target = get_custom_profiles_path(path)
    existing = load_custom_profiles(target)
    existing[spec.profile_id] = spec
    payload = {
        "schema_version": 1,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "profiles": {pid: item.model_dump() for pid, item in sorted(existing.items())},
    }
    atomic_write_text(target, json.dumps(payload, indent=2, sort_keys=True), fsync=False)
    return target


def delete_custom_profile(profile_id: str, *, path: Path | str | None = None) -> bool:
    """Delete a custom profile by ID atomically. Built-in IDs can never be deleted."""
    clean = str(profile_id or "").strip().lower()
    if not clean or clean in BUILTIN_RESERVED_PROFILE_IDS:
        return False
    target = get_custom_profiles_path(path)
    existing = load_custom_profiles(target)
    if clean not in existing:
        return False
    del existing[clean]
    payload = {
        "schema_version": 1,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "profiles": {pid: item.model_dump() for pid, item in sorted(existing.items())},
    }
    atomic_write_text(target, json.dumps(payload, indent=2, sort_keys=True), fsync=False)
    return True


__all__ = [
    "BUILTIN_RESERVED_PROFILE_IDS",
    "CustomStrategyProfileSpec",
    "MAX_DAILY_DD_PCT",
    "MAX_RISK_PCT_PER_TRADE",
    "MAX_WEEKLY_DD_PCT",
    "MIN_DAILY_DD_PCT",
    "MIN_RISK_PCT_PER_TRADE",
    "MIN_RR_RATIO_FLOOR",
    "MIN_WEEKLY_DD_PCT",
    "StatisticalCertification",
    "canonical_certification_payload",
    "compute_certification_hmac",
    "delete_custom_profile",
    "get_custom_profiles_path",
    "load_custom_profiles",
    "save_custom_profile",
    "verify_profile_certification_signature",
]
