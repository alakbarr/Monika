# ==============================================================================
# File: infrastructure/auth/codex_device_flow.py
# ==============================================================================

"""
OpenAI Codex Device Code OAuth Integration for ChatGPT Subscription.
Allows using ChatGPT Plus/Team/Pro subscription quota via OpenAI Codex Responses API.
Supports:
1. Interactive device code login (auth.openai.com/codex/device).
2. Autonomous token refreshing.
3. Auto-adopting credentials from OpenAI Codex CLI (~/.codex/auth.json).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

import aiohttp

from monika.infrastructure.auth.oauth_store import (
    async_auth_refresh_lock,
    cross_process_auth_lock,
    decode_jwt_claims,
    get_oauth_tokens,
    is_token_expiring,
    save_oauth_tokens,
)

logger = logging.getLogger(__name__)
_codex_refresh_lock = threading.Lock()

CODEX_OAUTH_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
CODEX_OAUTH_ISSUER = "https://auth.openai.com"
CODEX_OAUTH_TOKEN_URL = "https://auth.openai.com/oauth/token"
DEFAULT_CODEX_BASE_URL = "https://chatgpt.com/backend-api/codex"
_CODEX_MAX_REFRESH_AGE_SECONDS = 8 * 86400  # 8 days (691200s)


@dataclass(frozen=True)
class CodexCredentials:
    """Resolved ChatGPT Codex subscription credentials."""

    access_token: str
    account_id: str
    source: str


def extract_codex_account_id(token_data: dict[str, Any]) -> str | None:
    """Extract ChatGPT account ID deterministically from metadata or JWT claims."""
    if not isinstance(token_data, dict):
        return None
    direct = str(token_data.get("account_id") or "").strip()
    if direct:
        return direct
    nested = token_data.get("tokens")
    if isinstance(nested, dict):
        nested_id = str(nested.get("account_id") or "").strip()
        if nested_id:
            return nested_id
    for token_key in ("id_token", "access_token", "accessToken"):
        raw_tok = token_data.get(token_key)
        if not isinstance(raw_tok, str) or "." not in raw_tok:
            continue
        claims = decode_jwt_claims(raw_tok)
        auth_claim = claims.get("https://api.openai.com/auth")
        if isinstance(auth_claim, dict):
            cid = str(auth_claim.get("chatgpt_account_id") or "").strip()
            if cid:
                return cid
        for fallback_key in ("chatgpt_account_id", "account_id"):
            cid = str(claims.get(fallback_key) or "").strip()
            if cid:
                return cid
    return None


def _parse_last_refresh_ts(raw_val: Any) -> float | None:
    """Parse numeric epoch or ISO-8601 timestamp for Codex 8-day staleness checks."""
    if isinstance(raw_val, (int, float)) and raw_val > 0:
        return float(raw_val / 1000.0 if raw_val > 1e11 else raw_val)
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            dt = datetime.fromisoformat(raw_val.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _is_last_refresh_stale(token_data: dict[str, Any]) -> bool:
    ts = _parse_last_refresh_ts(token_data.get("last_refresh"))
    if ts is None:
        return False
    return (time.time() - ts) > _CODEX_MAX_REFRESH_AGE_SECONDS


def get_codex_cli_auth_path() -> Path:
    """Return path to ~/.codex/auth.json."""
    return Path.home() / ".codex" / "auth.json"


def read_codex_cli_credentials() -> dict[str, Any] | None:
    """Read tokens from OpenAI Codex CLI if available."""
    raw_path = get_codex_cli_auth_path()
    auth_file = Path(raw_path) if not isinstance(raw_path, Path) else raw_path
    if not auth_file.exists():
        return None
    try:
        data = json.loads(auth_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        raw_tokens = data.get("tokens")
        tokens_block: dict[str, Any] = raw_tokens if isinstance(raw_tokens, dict) else data
        access_token = str(tokens_block.get("access_token", "")).strip()
        refresh_token = str(tokens_block.get("refresh_token", "")).strip()
        id_token = str(tokens_block.get("id_token", "")).strip() or None
        account_id = extract_codex_account_id(
            {"account_id": tokens_block.get("account_id"), "id_token": id_token, "access_token": access_token}
        )
        if not access_token or not refresh_token:
            return None
        res: dict[str, Any] = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "source": "codex_cli_file",
        }
        if id_token:
            res["id_token"] = id_token
        if account_id:
            res["account_id"] = account_id
        if data.get("last_refresh") is not None:
            res["last_refresh"] = data.get("last_refresh")
        return res
    except Exception as exc:
        logger.debug("Failed to read ~/.codex/auth.json: %s", exc)
        return None


def request_codex_device_code() -> dict[str, Any]:
    """Step 1: Request user code and device auth ID from OpenAI."""
    url = f"{CODEX_OAUTH_ISSUER}/api/accounts/deviceauth/usercode"
    payload = json.dumps({"client_id": CODEX_OAUTH_CLIENT_ID}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        data["interval"] = max(3, int(data.get("interval", 5)))
        return data


def poll_codex_authorization(
    device_auth_id: str, user_code: str, poll_interval: int = 5, timeout: int = 600
) -> dict[str, Any]:
    """Step 2: Poll OpenAI until user authorizes the device in the browser."""
    url = f"{CODEX_OAUTH_ISSUER}/api/accounts/deviceauth/token"
    payload = json.dumps({"device_auth_id": device_auth_id, "user_code": user_code}).encode("utf-8")
    start = time.monotonic()

    while time.monotonic() - start < timeout:
        time.sleep(poll_interval)
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    return data
        except urllib.error.HTTPError as err:
            # 403 or 404 indicates user has not yet entered code/authorized
            if err.code in (403, 404):
                continue
            logger.warning("Codex device auth poll HTTP error %d: %s", err.code, err.reason)
        except Exception as exc:
            logger.debug("Transient poll error: %s", exc)
            continue

    raise TimeoutError("Codex device code authorization timed out.")


def exchange_codex_code(code_resp: dict[str, Any]) -> dict[str, Any]:
    """Step 3: Swap authorization code for OAuth tokens."""
    authorization_code = code_resp.get("authorization_code")
    code_verifier = code_resp.get("code_verifier")
    if not authorization_code or not code_verifier:
        raise ValueError("Missing authorization_code or code_verifier in response.")

    form_data = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": authorization_code,
            "redirect_uri": f"{CODEX_OAUTH_ISSUER}/deviceauth/callback",
            "client_id": CODEX_OAUTH_CLIENT_ID,
            "code_verifier": code_verifier,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        CODEX_OAUTH_TOKEN_URL,
        data=form_data,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        tokens = json.loads(resp.read().decode("utf-8"))
        if not tokens.get("access_token"):
            raise ValueError("Token response missing access_token.")

        expires_in = tokens.get("expires_in", 86400)
        now_ts = time.time()
        token_record: dict[str, Any] = {
            "access_token": tokens["access_token"].strip(),
            "refresh_token": tokens.get("refresh_token", "").strip(),
            "expires_at": now_ts + float(expires_in),
            "created_at": now_ts,
            "last_refresh": now_ts,
            "token_type": tokens.get("token_type", "Bearer"),
            "source": "codex_device_flow",
        }
        if tokens.get("id_token"):
            token_record["id_token"] = str(tokens["id_token"]).strip()
        account_id = extract_codex_account_id(token_record)
        if account_id:
            token_record["account_id"] = account_id
        save_oauth_tokens("codex", token_record)
        return token_record


def _build_refreshed_record(
    tokens: dict[str, Any],
    fallback_refresh_token: str,
    previous_record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    expires_in = tokens.get("expires_in", 86400)
    now_ts = time.time()
    token_record: dict[str, Any] = {
        "access_token": str(tokens["access_token"]).strip(),
        "refresh_token": str(tokens.get("refresh_token") or fallback_refresh_token).strip(),
        "expires_at": now_ts + float(expires_in),
        "created_at": now_ts,
        "last_refresh": now_ts,
        "token_type": tokens.get("token_type", "Bearer"),
        "source": "codex_refresh",
    }
    id_token = tokens.get("id_token") or (previous_record.get("id_token") if previous_record else None)
    if id_token:
        token_record["id_token"] = str(id_token).strip()
    account_id = extract_codex_account_id(token_record) or (
        extract_codex_account_id(previous_record) if previous_record else None
    )
    if account_id:
        token_record["account_id"] = account_id
    return token_record


def refresh_codex_token(refresh_token: str | dict[str, Any]) -> dict[str, Any] | None:
    """Exchange refresh token for fresh Codex access token (thread + cross-process locked)."""
    token_str = (
        refresh_token.get("refresh_token", "") if isinstance(refresh_token, dict) else str(refresh_token)
    ).strip()
    if not token_str:
        return None

    prev_dict = refresh_token if isinstance(refresh_token, dict) else None
    with _codex_refresh_lock, cross_process_auth_lock("codex"):
        current_store = get_oauth_tokens("codex")
        if (
            current_store
            and not is_token_expiring(current_store, skew_seconds=180, fail_closed=True)
            and not _is_last_refresh_stale(current_store)
        ):
            return current_store

        form_data = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "client_id": CODEX_OAUTH_CLIENT_ID,
                "refresh_token": token_str,
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            CODEX_OAUTH_TOKEN_URL,
            data=form_data,
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                tokens = json.loads(resp.read().decode("utf-8"))
                if isinstance(tokens, dict) and tokens.get("access_token"):
                    token_record = _build_refreshed_record(tokens, token_str, current_store or prev_dict)
                    save_oauth_tokens("codex", token_record)
                    logger.info("Successfully refreshed OpenAI Codex access token.")
                    return token_record
        except Exception as exc:
            logger.warning("Codex token refresh failed: %s", exc)

        return None


async def async_refresh_codex_token(
    refresh_token: str | dict[str, Any],
    *,
    force: bool = False,
) -> dict[str, Any] | None:
    """Non-blocking async refresh for Codex OAuth tokens across processes and coroutines."""
    token_str = (
        refresh_token.get("refresh_token", "") if isinstance(refresh_token, dict) else str(refresh_token)
    ).strip()
    if not token_str:
        return None

    prev_dict = refresh_token if isinstance(refresh_token, dict) else None
    async with async_auth_refresh_lock("codex"):
        current_store = await asyncio.to_thread(get_oauth_tokens, "codex")
        if (
            not force
            and current_store
            and not is_token_expiring(current_store, skew_seconds=180, fail_closed=True)
            and not _is_last_refresh_stale(current_store)
        ):
            return current_store

        form_data = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "client_id": CODEX_OAUTH_CLIENT_ID,
                "refresh_token": token_str,
            }
        )
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(CODEX_OAUTH_TOKEN_URL, data=form_data, headers=headers) as resp:
                    if resp.status >= 400:
                        body = await resp.text()
                        logger.warning("Codex async token refresh failed (%d): %s", resp.status, body[:300])
                        return None
                    tokens = await resp.json()
                    if isinstance(tokens, dict) and tokens.get("access_token"):
                        token_record = _build_refreshed_record(tokens, token_str, current_store or prev_dict)
                        await asyncio.to_thread(save_oauth_tokens, "codex", token_record)
                        logger.info("Successfully refreshed OpenAI Codex access token asynchronously.")
                        return token_record
        except Exception as exc:
            logger.warning("Codex async token refresh failed: %s", exc)

        return None


def _load_or_adopt_codex_record() -> dict[str, Any] | None:
    token_record = get_oauth_tokens("codex")
    if not token_record or not token_record.get("access_token"):
        cli_tokens = read_codex_cli_credentials()
        if cli_tokens:
            token_record = cli_tokens
            save_oauth_tokens("codex", token_record)
            logger.info("Adopted OpenAI Codex CLI credentials into Monika (read-only CLI source).")
    return token_record


def _record_to_credentials(token_record: dict[str, Any]) -> CodexCredentials | None:
    access_token = str(token_record.get("access_token") or "").strip()
    account_id = extract_codex_account_id(token_record) or ""
    if not access_token or not account_id:
        logger.warning("Codex credentials missing access_token or ChatGPT-Account-ID; failing closed.")
        return None
    source = str(token_record.get("source") or "codex_store")
    return CodexCredentials(access_token=access_token, account_id=account_id, source=source)


def resolve_codex_credentials(force_refresh: bool = False) -> CodexCredentials | None:
    """Synchronously resolve Codex credentials (access_token + account_id), failing closed on expiry/missing ID."""
    token_record = _load_or_adopt_codex_record()
    if not token_record:
        return None

    needs_refresh = (
        force_refresh
        or is_token_expiring(token_record, skew_seconds=180, fail_closed=True)
        or _is_last_refresh_stale(token_record)
    )
    if needs_refresh:
        refresh_token = token_record.get("refresh_token")
        if refresh_token:
            refreshed = refresh_codex_token(token_record)
            if refreshed and refreshed.get("access_token"):
                return _record_to_credentials(refreshed)
        if force_refresh or is_token_expiring(token_record, skew_seconds=0, fail_closed=True):
            logger.warning("Codex access token is expired/unverified and refresh failed; failing closed.")
            return None

    return _record_to_credentials(token_record)


async def async_resolve_codex_credentials(force_refresh: bool = False) -> CodexCredentials | None:
    """Asynchronously resolve Codex credentials without blocking the event loop."""
    token_record = await asyncio.to_thread(_load_or_adopt_codex_record)
    if not token_record:
        return None

    needs_refresh = (
        force_refresh
        or is_token_expiring(token_record, skew_seconds=180, fail_closed=True)
        or _is_last_refresh_stale(token_record)
    )
    if needs_refresh:
        refresh_token = token_record.get("refresh_token")
        if refresh_token:
            refreshed = await async_refresh_codex_token(token_record, force=force_refresh)
            if refreshed and refreshed.get("access_token"):
                return _record_to_credentials(refreshed)
        if force_refresh or is_token_expiring(token_record, skew_seconds=0, fail_closed=True):
            logger.warning("Codex access token is expired/unverified and async refresh failed; failing closed.")
            return None

    return _record_to_credentials(token_record)


def resolve_codex_access_token() -> str | None:
    """Resolve active access token string for OpenAI Codex (backward-compatible wrapper)."""
    creds = resolve_codex_credentials()
    return creds.access_token if creds is not None else None
