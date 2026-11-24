# ==============================================================================
# File: gateway/webhook_ingress.py
# ==============================================================================

"""
Secure Webhook Ingress & Omnichannel Event Receiver.
Features HMAC-SHA256 verification, secret rotation, replay drift & durable nonce checks.
"""

from __future__ import annotations

import asyncio
import collections
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Union

from monika.application.services.webhook_signal_service import create_webhook_nonce_store
from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.core.paths import resolve_data_path
from monika.interfaces.gateway.webhook_normalizer import normalize_tradingview_payload

logger = logging.getLogger("TradingAgent.Gateway.WebhookIngress")

DEFAULT_REPLAY_WINDOW_SECONDS = 300.0
MAX_FUTURE_SKEW_SECONDS = 30.0
MAX_NONCE_CACHE_SIZE = 10000


class WebhookIngressStatus(str, Enum):
    SUCCESS = "SUCCESS"
    INVALID_SIGNATURE = "INVALID_SIGNATURE"
    EXPIRED_TIMESTAMP = "EXPIRED_TIMESTAMP"
    REPLAY_DETECTED = "REPLAY_DETECTED"
    INVALID_PAYLOAD = "INVALID_PAYLOAD"
    HANDLER_ERROR = "HANDLER_ERROR"
    UNHANDLED_EVENT = "UNHANDLED_EVENT"


@dataclass
class WebhookIngressResult:
    status: WebhookIngressStatus
    event_type: Optional[str] = None
    event_id: Optional[str] = None
    message: str = ""
    data: Optional[Dict[str, Any]] = None

    @property
    def is_success(self) -> bool:
        return self.status == WebhookIngressStatus.SUCCESS


class WebhookSignatureVerifier:
    """Cryptographic HMAC-SHA256 signature verifier supporting secret rotation and replay bounds."""

    def __init__(
        self,
        primary_secret: str,
        secondary_secret: Optional[str] = None,
        max_drift_seconds: float = DEFAULT_REPLAY_WINDOW_SECONDS,
    ) -> None:
        self.primary_secret: bytes = (
            primary_secret.encode("utf-8") if isinstance(primary_secret, str) else primary_secret
        )
        if secondary_secret:
            self.secondary_secret: Optional[bytes] = (
                secondary_secret.encode("utf-8") if isinstance(secondary_secret, str) else secondary_secret
            )
        else:
            self.secondary_secret = None
        self.max_drift_seconds: float = max_drift_seconds

    def compute_signature(self, payload: bytes, secret: Optional[bytes] = None) -> str:
        active_secret = secret or self.primary_secret
        return hmac.new(active_secret, payload, hashlib.sha256).hexdigest()

    def verify_signature(self, payload: bytes, signature_header: str) -> bool:
        if not signature_header:
            return False
        sig = signature_header.strip()
        if sig.startswith("sha256="):
            sig = sig[len("sha256=") :]

        expected_primary = self.compute_signature(payload, self.primary_secret)
        if hmac.compare_digest(expected_primary.lower(), sig.lower()):
            return True

        if self.secondary_secret:
            expected_secondary = self.compute_signature(payload, self.secondary_secret)
            if hmac.compare_digest(expected_secondary.lower(), sig.lower()):
                logger.info("[WebhookVerifier] Signature verified using secondary rotation secret.")
                return True
        return False

    def verify_timestamp(self, timestamp_str: str, now: Optional[float] = None) -> Tuple[bool, str]:
        if not timestamp_str:
            return False, "Missing timestamp header."
        current_time = now if now is not None else time.time()
        try:
            ts = float(timestamp_str)
            if ts > 1e11:
                ts = ts / 1000.0
        except ValueError:
            try:
                dt = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts = dt.timestamp()
            except Exception as exc:
                return False, f"Malformed timestamp format: {exc}"

        future_skew = ts - current_time
        if future_skew > MAX_FUTURE_SKEW_SECONDS:
            return False, f"Timestamp future skew exceeds limit: +{future_skew:.1f}s > +{MAX_FUTURE_SKEW_SECONDS:.0f}s"

        past_drift = current_time - ts
        if past_drift > self.max_drift_seconds:
            return False, f"Timestamp drift exceeds window: drift={past_drift:.1f}s > allowed={self.max_drift_seconds}s"
        return True, "Timestamp valid."


WebhookHandler = Callable[[Dict[str, Any], Dict[str, str]], Awaitable[Any]]


class WebhookIngressRouter(metaclass=ContainerSingletonMeta):
    """High-reliability webhook ingress processor with idempotency cache and async dispatch."""

    _singleton_key = "singleton:webhook_ingress_router"

    @classmethod
    def get_instance(
        cls,
        verifier: Optional[WebhookSignatureVerifier] = None,
        enforce_signature: bool = True,
        enforce_timestamp: bool = True,
    ) -> "WebhookIngressRouter":
        return resolve_container_singleton(
            cls._singleton_key,
            lambda: cls(
                verifier=verifier,
                enforce_signature=enforce_signature,
                enforce_timestamp=enforce_timestamp,
            ),
        )

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)

    def __init__(
        self,
        verifier: Optional[WebhookSignatureVerifier] = None,
        enforce_signature: bool = True,
        enforce_timestamp: bool = True,
        nonce_db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        self.verifier = verifier
        self.enforce_signature = enforce_signature
        self.enforce_timestamp = enforce_timestamp
        self._handlers: Dict[str, List[WebhookHandler]] = collections.defaultdict(list)
        self._seen_nonces: collections.OrderedDict[str, float] = collections.OrderedDict()
        self._nonce_db_path = Path(nonce_db_path) if nonce_db_path else resolve_data_path("webhook_nonces.db")
        self._nonce_store = create_webhook_nonce_store(self._nonce_db_path)
        self._lock = asyncio.Lock()

    def register_handler(self, event_type: str, handler: WebhookHandler) -> None:
        self._handlers[event_type].append(handler)
        logger.debug(f"[WebhookIngress] Registered handler for event '{event_type}'.")

    async def _check_and_record_nonce(self, nonce: str, now: float) -> bool:
        async with self._lock:
            cutoff = now - (DEFAULT_REPLAY_WINDOW_SECONDS * 2)
            while self._seen_nonces:
                oldest_k, oldest_ts = next(iter(self._seen_nonces.items()))
                if oldest_ts < cutoff or len(self._seen_nonces) > MAX_NONCE_CACHE_SIZE:
                    self._seen_nonces.pop(oldest_k, None)
                else:
                    break
            if nonce in self._seen_nonces:
                return False
            is_fresh = await asyncio.to_thread(self._nonce_store.check_and_record, nonce, now, cutoff)
            if not is_fresh:
                self._seen_nonces[nonce] = now
                return False
            self._seen_nonces[nonce] = now
            return True

    async def process_event(
        self,
        raw_body: bytes,
        headers: Dict[str, str],
        now: Optional[float] = None,
        payload_transformer: Optional[Callable[[bytes], Dict[str, Any]]] = None,
    ) -> WebhookIngressResult:
        current_time = now if now is not None else time.time()
        norm_headers = {k.lower(): v for k, v in headers.items()}

        sig_norm = ""
        if self.enforce_signature:
            if not self.verifier:
                return WebhookIngressResult(
                    status=WebhookIngressStatus.INVALID_SIGNATURE,
                    message="Signature enforcement enabled but no verifier configured.",
                )
            sig_header = (
                norm_headers.get("x-signature")
                or norm_headers.get("x-hub-signature-256")
                or norm_headers.get("x-signature-256")
                or ""
            )
            if not self.verifier.verify_signature(raw_body, sig_header):
                logger.warning("[WebhookIngress] Webhook rejected: invalid cryptographic signature.")
                return WebhookIngressResult(
                    status=WebhookIngressStatus.INVALID_SIGNATURE,
                    message="Cryptographic signature verification failed.",
                )
            sig_norm = sig_header.strip().lower().removeprefix("sha256=")

        ts_header = norm_headers.get("x-timestamp") or norm_headers.get("x-request-timestamp") or ""
        if self.enforce_timestamp and self.verifier:
            valid_ts, ts_msg = self.verifier.verify_timestamp(ts_header, now=current_time)
            if not valid_ts:
                logger.warning(f"[WebhookIngress] Webhook rejected: {ts_msg}")
                return WebhookIngressResult(status=WebhookIngressStatus.EXPIRED_TIMESTAMP, message=ts_msg)

        nonce = hashlib.sha256(
            raw_body + b"|" + ts_header.encode("utf-8") + b"|" + sig_norm.encode("utf-8")
        ).hexdigest()
        if not await self._check_and_record_nonce(nonce, current_time):
            logger.warning(f"[WebhookIngress] Webhook rejected: replay attack detected for nonce '{nonce}'.")
            return WebhookIngressResult(
                status=WebhookIngressStatus.REPLAY_DETECTED,
                message=f"Duplicate request / replay detected (nonce={nonce}).",
            )

        try:
            if payload_transformer is not None:
                payload = payload_transformer(raw_body)
            else:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except PermissionError:
            raise
        except Exception as exc:
            return WebhookIngressResult(
                status=WebhookIngressStatus.INVALID_PAYLOAD, message=f"Payload is not valid: {exc}"
            )

        event_type = payload.get("event_type") or payload.get("type") or norm_headers.get("x-event-type") or "generic"
        event_id = payload.get("event_id") or payload.get("id") or nonce
        all_handlers = self._handlers.get(event_type, []) + self._handlers.get("*", [])

        if not all_handlers:
            logger.info(f"[WebhookIngress] Unhandled event received: '{event_type}' (id={event_id}).")
            return WebhookIngressResult(
                status=WebhookIngressStatus.UNHANDLED_EVENT,
                event_type=event_type,
                event_id=event_id,
                message=f"No handlers registered for event '{event_type}'.",
                data=payload,
            )

        results = []
        for handler in all_handlers:
            try:
                results.append(await handler(payload, norm_headers))
            except Exception as exc:
                logger.error(f"[WebhookIngress] Error executing handler for event '{event_type}': {exc}", exc_info=True)
                return WebhookIngressResult(
                    status=WebhookIngressStatus.HANDLER_ERROR,
                    event_type=event_type,
                    event_id=event_id,
                    message=f"Handler execution error: {exc}",
                    data=payload,
                )

        logger.info(
            f"[WebhookIngress] Event '{event_type}' (id={event_id}) dispatched successfully to {len(all_handlers)} handlers."
        )
        return WebhookIngressResult(
            status=WebhookIngressStatus.SUCCESS,
            event_type=event_type,
            event_id=event_id,
            message=f"Processed successfully by {len(all_handlers)} handlers.",
            data={"handler_results": results, "payload": payload},
        )


def get_webhook_router() -> WebhookIngressRouter:
    """Singleton getter for the global WebhookIngressRouter (fail-closed, dynamic secret rotation)."""
    primary = (os.getenv("WEBHOOK_SECRET") or os.getenv("GATEWAY_WEBHOOK_SECRET") or "").strip()
    secondary = (os.getenv("WEBHOOK_SECONDARY_SECRET") or os.getenv("GATEWAY_WEBHOOK_SECONDARY_SECRET") or "").strip()
    verifier = WebhookSignatureVerifier(primary_secret=primary, secondary_secret=secondary or None) if primary else None
    instance = WebhookIngressRouter.get_instance(verifier=verifier, enforce_signature=True, enforce_timestamp=True)
    instance.verifier = verifier
    return instance


__all__ = [
    "DEFAULT_REPLAY_WINDOW_SECONDS",
    "MAX_FUTURE_SKEW_SECONDS",
    "MAX_NONCE_CACHE_SIZE",
    "WebhookHandler",
    "WebhookIngressResult",
    "WebhookIngressRouter",
    "WebhookIngressStatus",
    "WebhookSignatureVerifier",
    "get_webhook_router",
    "normalize_tradingview_payload",
]
