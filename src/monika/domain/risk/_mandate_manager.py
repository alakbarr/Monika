"""
Bounded Mandate Validation, Issuance, Revocation, and Persistence Helpers for ApprovalHub.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import secrets
import time
from typing import Any

from monika.domain.risk._approval_models import BoundedMandate
from monika.domain.risk.approval_transport import canonical_json
from monika.domain.risk.defaults import (
    DEFAULT_MANDATE_MAX_DAILY_DRAWDOWN_PCT,
    DEFAULT_MANDATE_MAX_LEVERAGE,
    DEFAULT_MANDATE_MAX_OPEN_POSITIONS,
    DEFAULT_MANDATE_MAX_RISK_PER_TRADE_PCT,
    DEFAULT_MANDATE_TTL_DAYS,
)

logger = logging.getLogger("monika.domain.risk.approval_hub")


def compute_revocation_mac(revoked_ids: set[str], secret: bytes) -> str:
    payload = canonical_json(sorted(revoked_ids)).encode("utf-8")
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()


def issue_mandate(
    hub: Any,
    operator: str,
    authorized_symbols: list[str] | None = None,
    max_risk_pct: float = DEFAULT_MANDATE_MAX_RISK_PER_TRADE_PCT,
    max_daily_dd_pct: float = DEFAULT_MANDATE_MAX_DAILY_DRAWDOWN_PCT,
    max_open_positions: int = DEFAULT_MANDATE_MAX_OPEN_POSITIONS,
    max_leverage: float = DEFAULT_MANDATE_MAX_LEVERAGE,
    ttl_days: float = DEFAULT_MANDATE_TTL_DAYS,
    metadata: dict[str, Any] | None = None,
    secret: str | bytes | None = None,
) -> BoundedMandate:
    """Issue a cryptographic Bounded Mandate Contract with immutable signed fields."""
    now = time.time()
    ttl_seconds = float(ttl_days) * 86400.0
    mandate_id = f"mandate_{int(now)}_{secrets.token_hex(8)}"
    symbols = list(authorized_symbols) if authorized_symbols is not None else ["ALL"]
    sec, _, kid = hub._effective_secrets(secret)

    mandate = BoundedMandate(
        mandate_id=mandate_id,
        operator=operator,
        authorized_symbols=symbols,
        max_risk_per_trade_pct=max_risk_pct,
        max_daily_drawdown_pct=max_daily_dd_pct,
        max_open_positions=max_open_positions,
        max_leverage=max_leverage,
        issued_at=now,
        expires_at=now + ttl_seconds,
        status="active",
        metadata=metadata or {},
        key_id=kid,
    )
    mandate.signature = mandate.compute_signature(sec)
    with hub._state_lock:
        hub._mandates[mandate_id] = mandate
        hub._active_mandate_id = mandate_id
        hub._store_load_failed = False
    hub._schedule_mandate_persist()

    logger.info(
        "[ApprovalHub] Issued Bounded Mandate '%s' by %s (symbols=%s, max_risk=%.2f%%, TTL=%.1fd, sig=%s).",
        mandate_id,
        operator,
        symbols,
        max_risk_pct,
        ttl_days,
        mandate.signature[:12],
    )
    return mandate


def has_mandate_policy(hub: Any) -> bool:
    """True if any mandate exists, was revoked, or store failed to load cleanly."""
    with hub._state_lock:
        return bool(hub._mandates or hub._active_mandate_id or hub._revoked_mandate_ids or hub._store_load_failed)


def validate_mandate(
    hub: Any,
    symbol: str,
    risk_pct: float,
    current_positions: int = 0,
    leverage: float = 1.0,
    mandate_id: str | None = None,
    as_of: float | None = None,
    secret: str | bytes | None = None,
    current_daily_drawdown_pct: float | None = None,
) -> tuple[bool, str]:
    """Validate trade execution against the active Bounded Mandate Contract."""
    if not math.isfinite(float(risk_pct)) or float(risk_pct) < 0.0:
        return False, f"Invalid non-finite risk_pct={risk_pct!r} (fail-closed)."
    if not math.isfinite(float(leverage)) or float(leverage) <= 0.0:
        return False, f"Invalid non-finite leverage={leverage!r} (fail-closed)."
    if current_daily_drawdown_pct is not None and (
        not math.isfinite(float(current_daily_drawdown_pct)) or float(current_daily_drawdown_pct) < 0.0
    ):
        return False, f"Invalid non-finite daily drawdown {current_daily_drawdown_pct!r} (fail-closed)."

    sec, _, _ = hub._effective_secrets(secret)
    with hub._state_lock:
        if hub._store_load_failed:
            return False, "Mandate store load/integrity failed; trading blocked (fail-closed)."

        target_id = mandate_id or hub._active_mandate_id
        if not target_id or target_id not in hub._mandates:
            if hub._revoked_mandate_ids:
                last_rev = sorted(hub._revoked_mandate_ids)[-1]
                return (
                    False,
                    f"Operator mandate '{last_rev}' has been revoked. Re-authorization required.",
                )
            revoked_list = [m for m in hub._mandates.values() if m.status == "revoked"]
            if revoked_list:
                return (
                    False,
                    f"Operator mandate '{revoked_list[-1].mandate_id}' has been revoked. Re-authorization required.",
                )
            return False, "No active operator mandate found. Re-authorization required."

        mandate = hub._mandates[target_id]
        if target_id in hub._revoked_mandate_ids or mandate.status == "revoked":
            return False, f"Operator mandate '{target_id}' has been revoked. Re-authorization required."

        if not mandate.verify_integrity(secret if secret is not None else sec):
            return False, f"Operator mandate '{target_id}' cryptographic integrity check failed."

        if mandate.status != "active":
            return False, f"Operator mandate '{target_id}' status is '{mandate.status}', not active."

        check_time = as_of if as_of is not None else time.time()
        if check_time >= mandate.expires_at:
            mandate.status = "expired"
            mandate.signature = mandate.compute_signature(sec)
            hub._schedule_mandate_persist()
            return False, (f"Operator mandate '{target_id}' expired (30-day TTL exceeded). Re-authorization required.")

        auth_upper = [str(s).upper() for s in mandate.authorized_symbols]
        if "ALL" not in auth_upper and symbol.upper() not in auth_upper:
            return (
                False,
                f"Symbol '{symbol}' not authorized under mandate '{target_id}'. Allowed: {mandate.authorized_symbols}.",
            )

        if risk_pct > mandate.max_risk_per_trade_pct:
            return False, (
                f"Proposed risk {risk_pct:.2f}% exceeds mandate limit {mandate.max_risk_per_trade_pct:.2f}%."
            )

        if (
            current_daily_drawdown_pct is not None
            and float(current_daily_drawdown_pct) >= mandate.max_daily_drawdown_pct
        ):
            return False, (
                f"Daily drawdown {current_daily_drawdown_pct:.2f}% breaches mandate ceiling "
                f"{mandate.max_daily_drawdown_pct:.2f}%."
            )

        try:
            current_pos_count = int(current_positions or 0)
        except Exception:
            return False, f"Invalid open position count {current_positions!r} (fail-closed)."

        if current_pos_count >= mandate.max_open_positions:
            return False, (
                f"Active open positions ({current_pos_count}) reach/exceed "
                f"mandate ceiling ({mandate.max_open_positions})."
            )

        if leverage > mandate.max_leverage:
            return False, f"Leverage {leverage:.1f}x exceeds mandate ceiling {mandate.max_leverage:.1f}x."

    return True, f"Trade complies with Bounded Mandate '{target_id}'."


def revoke_mandate(hub: Any, mandate_id: str, operator: str = "admin", reason: str = "") -> tuple[bool, str]:
    """Revoke an active mandate immediately and sign revocation set separately."""
    sec, _, _ = hub._effective_secrets()
    with hub._state_lock:
        mandate = hub._mandates.get(mandate_id)
        if not mandate:
            return False, f"Mandate '{mandate_id}' not found."

        mandate.status = "revoked"
        mandate.signature = mandate.compute_signature(sec)
        hub._revoked_mandate_ids.add(mandate_id)
        hub._revoked_meta[mandate_id] = {
            "revoked_by": operator,
            "revocation_reason": reason or "Revoked by operator",
            "revoked_at": time.time(),
        }
        hub._revocation_mac = hub._compute_revocation_mac(hub._revoked_mandate_ids, sec)
        if hub._active_mandate_id == mandate_id:
            hub._active_mandate_id = None
    hub._schedule_mandate_persist()

    logger.warning("[ApprovalHub] Mandate '%s' revoked by %s: %s", mandate_id, operator, reason)
    return True, f"Mandate '{mandate_id}' successfully revoked."


def get_active_mandate(hub: Any, mandate_id: str | None = None) -> BoundedMandate | None:
    """Retrieve active mandate, verifying non-revocation and non-expiry dynamically."""
    now = time.time()
    with hub._state_lock:
        target_id = mandate_id or hub._active_mandate_id
        if not target_id or target_id not in hub._mandates:
            return None
        if target_id in hub._revoked_mandate_ids:
            return None
        mandate = hub._mandates[target_id]
        if mandate.status == "revoked":
            return None
        if now >= mandate.expires_at:
            if mandate.status != "expired":
                mandate.status = "expired"
                sec, _, _ = hub._effective_secrets()
                mandate.signature = mandate.compute_signature(sec)
                hub._schedule_mandate_persist()
            return None
        return mandate


def list_mandates(hub: Any) -> list[BoundedMandate]:
    """List all registered mandates with dynamically evaluated expiry status."""
    now = time.time()
    with hub._state_lock:
        sec, _, _ = hub._effective_secrets()
        for m in hub._mandates.values():
            if m.mandate_id in hub._revoked_mandate_ids and m.status != "revoked":
                m.status = "revoked"
                m.signature = m.compute_signature(sec)
            elif m.status == "active" and now >= m.expires_at:
                m.status = "expired"
                m.signature = m.compute_signature(sec)
        return list(hub._mandates.values())


async def persist_mandate_state(hub: Any, repo: Any, session: Any | None = None) -> None:
    """Persist active bounded mandate + signed revocation list via SystemConfig/RiskRepository."""
    if repo is None:
        return
    sec, _, _ = hub._effective_secrets()
    with hub._state_lock:
        active_obj = hub._mandates.get(hub._active_mandate_id) if hub._active_mandate_id else None
        active = active_obj.to_dict() if active_obj is not None else None
        rev_payload = {
            "revoked_ids": sorted(hub._revoked_mandate_ids),
            "meta": dict(hub._revoked_meta),
            "mac": hub._compute_revocation_mac(hub._revoked_mandate_ids, sec),
        }

    async def _write_cfg(k: str, v: str) -> None:
        if hasattr(repo, "set_system_config_value"):
            await repo.set_system_config_value(k, v, session=session)
        elif hasattr(repo, "set"):
            await repo.set(k, v)

    await _write_cfg("active_bounded_mandate", canonical_json(active) if active is not None else "null")
    await _write_cfg("revoked_mandate_ids", canonical_json(rev_payload))


async def load_mandate_state(hub: Any, repo: Any, session: Any | None = None) -> bool:
    """Restore active bounded mandate + signed revocation list, latching fail-closed on corruption."""
    if repo is None:
        return True

    async def _read_cfg(k: str) -> Any:
        if hasattr(repo, "get_system_config_value"):
            return await repo.get_system_config_value(k, default=None, session=session)
        if hasattr(repo, "get"):
            return await repo.get(k)
        return None

    sec, prev_sec, _ = hub._effective_secrets()
    try:
        raw_rev = await _read_cfg("revoked_mandate_ids")
        raw_active = await _read_cfg("active_bounded_mandate")
        rev_ids: set[str] = set()
        rev_meta: dict[str, dict[str, Any]] = {}
        if raw_rev:
            rev_obj = json.loads(raw_rev) if isinstance(raw_rev, str) else raw_rev
            if not isinstance(rev_obj, dict) or not isinstance(rev_obj.get("revoked_ids"), list):
                raise ValueError("Corrupted revoked_mandate_ids payload")
            rev_ids = {str(x) for x in rev_obj["revoked_ids"]}
            rev_meta = dict(rev_obj.get("meta") or {})
            mac = str(rev_obj.get("mac") or "")
            expected_mac = hub._compute_revocation_mac(rev_ids, sec)
            ok_mac = hmac.compare_digest(mac, expected_mac)
            if not ok_mac and prev_sec is not None:
                ok_mac = hmac.compare_digest(mac, hub._compute_revocation_mac(rev_ids, prev_sec))
            if not ok_mac:
                raise ValueError("revoked_mandate_ids HMAC verification failed")

        loaded_mandate: BoundedMandate | None = None
        if raw_active and raw_active != "null":
            act_obj = json.loads(raw_active) if isinstance(raw_active, str) else raw_active
            if act_obj is not None:
                if not isinstance(act_obj, dict):
                    raise ValueError("Corrupted active_bounded_mandate payload")
                loaded_mandate = BoundedMandate.from_dict(act_obj)
                if not (
                    loaded_mandate.verify_integrity(sec)
                    or (prev_sec is not None and loaded_mandate.verify_integrity(prev_sec))
                ):
                    raise ValueError("active_bounded_mandate HMAC verification failed")

        with hub._state_lock:
            hub._revoked_mandate_ids = rev_ids
            hub._revoked_meta = rev_meta
            if loaded_mandate is not None:
                hub._mandates[loaded_mandate.mandate_id] = loaded_mandate
                hub._active_mandate_id = None if loaded_mandate.mandate_id in rev_ids else loaded_mandate.mandate_id
            hub._store_load_failed = False
        return True
    except Exception as exc:
        logger.critical("[ApprovalHub] Failed verifying persisted mandate store (fail-closed): %s", exc)
        with hub._state_lock:
            hub._store_load_failed = True
        return False
