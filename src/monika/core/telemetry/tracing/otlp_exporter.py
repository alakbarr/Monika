"""
OTLP Span Exporter — optional integration with OpenTelemetry Collector.
Enable via settings.yaml: observability.otlp.enabled: true

Exports spans in OTLP/HTTP JSON format to any OTel-compatible backend
(Grafana Tempo, Jaeger, Datadog, SigNoz, Honeycomb).

ponytail: No-op when disabled. Single class, no heavy framework dependencies.
"""

from __future__ import annotations

import asyncio
from collections import deque
import json
import logging
import threading
from typing import Any, Dict, List, Set
from urllib.parse import urlparse

from monika.core.security.ssrf_guard import SSRFPinningResolver, validate_request_url

logger = logging.getLogger("TradingAgent.OTLPExporter")

_OTLP_ALLOWED_PORTS = {80, 443, 4317, 4318, 8080, 8443}
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _is_loopback_endpoint(endpoint: str) -> bool:
    parsed = urlparse((endpoint or "").strip())
    host = (parsed.hostname or "").strip().rstrip(".").lower()
    if host in _LOOPBACK_HOSTS and parsed.scheme.lower() in ("http", "https"):
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        return 1 <= port <= 65535
    return False


def _validate_otlp_endpoint(endpoint: str) -> str:
    clean = (endpoint or "").strip()
    if not clean:
        raise ValueError("OTLP endpoint cannot be empty")
    if _is_loopback_endpoint(clean):
        return clean
    return validate_request_url(clean, allowed_ports=_OTLP_ALLOWED_PORTS)


class OTLPSpanExporter:
    """Batched OTLP/HTTP span exporter. Flushes every N spans or T seconds."""

    def __init__(
        self,
        endpoint: str = "http://localhost:4318/v1/traces",
        batch_size: int = 50,
        flush_interval_s: float = 10.0,
        enabled: bool = False,
    ):
        self._endpoint = endpoint
        self._batch_size = max(1, int(batch_size))
        self._flush_interval = max(0.5, float(flush_interval_s))
        self._enabled = bool(enabled)
        self._buffer: deque = deque(maxlen=5000)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._flush_thread: threading.Thread | None = None
        self._inflight_tasks: Set[asyncio.Task[Any]] = set()

        if self._enabled:
            self._endpoint = _validate_otlp_endpoint(self._endpoint)
            self._start_flush_thread()
            logger.info(f"[OTLPExporter] Enabled, exporting to {self._endpoint}")
        else:
            logger.debug("[OTLPExporter] Disabled (observability.otlp.enabled = false)")

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    def configure(
        self,
        *,
        enabled: bool | None = None,
        endpoint: str | None = None,
        batch_size: int | None = None,
        flush_interval_s: float | None = None,
    ) -> None:
        """Dynamically reconfigure OTLP exporter at daemon startup or settings reload."""
        was_enabled = self._enabled
        if was_enabled:
            self.shutdown()

        with self._lock:
            if endpoint is not None:
                self._endpoint = endpoint.strip() or self._endpoint
            if batch_size is not None:
                self._batch_size = max(1, int(batch_size))
            if flush_interval_s is not None:
                self._flush_interval = max(0.5, float(flush_interval_s))
            target_enabled = self._enabled if enabled is None else bool(enabled)
            if target_enabled:
                self._endpoint = _validate_otlp_endpoint(self._endpoint)
            self._enabled = target_enabled

        if self._enabled:
            self._start_flush_thread()
            logger.info(f"[OTLPExporter] Configured and enabled, exporting to {self._endpoint}")
        else:
            logger.debug("[OTLPExporter] Configured in disabled state")

    def shutdown(self) -> None:
        """Stop background flush worker and flush pending spans synchronously."""
        with self._lock:
            self._enabled = False
            thread = self._flush_thread
            self._flush_thread = None
        self._stop_event.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        if len(self._buffer) > 0:
            self._flush()

    def export_span(self, span_dict: dict[str, Any]) -> None:
        """Queue a span for export. No-op if disabled."""
        if not self._enabled:
            return
        otlp_item = self._to_otlp_span(span_dict)
        should_flush = False
        with self._lock:
            self._buffer.append(otlp_item)
            if len(self._buffer) >= self._batch_size:
                should_flush = True
        if should_flush:
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(self.flush_async())
                self._inflight_tasks.add(task)
                task.add_done_callback(self._inflight_tasks.discard)
            except RuntimeError:
                threading.Thread(target=self._flush, daemon=True, name="otlp-flush-once").start()

    def _build_payload(self, batch: List[Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "service.name", "value": {"stringValue": "monika"}},
                        ]
                    },
                    "scopeSpans": [{"spans": batch}],
                }
            ]
        }

    async def flush_async(self) -> bool:
        """Non-blocking OTLP/HTTP export via aiohttp with SSRF pinning and 5s timeout."""
        with self._lock:
            if not self._buffer:
                return True
            batch = [self._buffer.popleft() for _ in range(min(len(self._buffer), self._batch_size))]
        try:
            import aiohttp

            endpoint = _validate_otlp_endpoint(self._endpoint)
            payload = self._build_payload(batch)
            connector = (
                None if _is_loopback_endpoint(endpoint) else aiohttp.TCPConnector(resolver=SSRFPinningResolver())
            )
            async with asyncio.timeout(5.0):
                async with aiohttp.ClientSession(connector=connector) as session:
                    async with session.post(
                        endpoint,
                        json=payload,
                        headers={"Content-Type": "application/json"},
                    ) as resp:
                        if resp.status not in (200, 202):
                            logger.warning(f"[OTLPExporter] Async export returned status {resp.status}")
                            return False
                        return True
        except Exception as e:
            logger.debug(f"[OTLPExporter] Async export error (non-fatal): {e}")
            return False

    def _to_otlp_span(self, span: dict[str, Any]) -> dict[str, Any]:
        """Convert internal TraceRecord dict to OTLP span format."""
        attrs = []
        for k, v in span.get("attributes", {}).items():
            if isinstance(v, bool):
                val_dict: dict[str, Any] = {"boolValue": v}
            elif isinstance(v, int):
                val_dict = {"intValue": str(v)}
            elif isinstance(v, float):
                val_dict = {"doubleValue": v}
            else:
                val_dict = {"stringValue": str(v)}
            attrs.append({"key": str(k), "value": val_dict})

        return {
            "traceId": span.get("trace_id", ""),
            "spanId": span.get("span_id", ""),
            "parentSpanId": span.get("parent_span_id") or "",
            "name": span.get("name", ""),
            "kind": 1,  # SPAN_KIND_INTERNAL
            "startTimeUnixNano": self._iso_to_nano(span.get("start_time", "")),
            "endTimeUnixNano": self._iso_to_nano(span.get("end_time", "")),
            "attributes": attrs,
            "status": {
                "code": 2 if span.get("status") == "ERROR" else 1,
                "message": span.get("error") or "",
            },
        }

    def _flush(self) -> None:
        with self._lock:
            if not self._buffer:
                return
            batch = [self._buffer.popleft() for _ in range(min(len(self._buffer), self._batch_size))]
        try:
            import urllib.request

            endpoint = _validate_otlp_endpoint(self._endpoint)
            payload = self._build_payload(batch)
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                if resp.status not in (200, 202):
                    logger.warning(f"[OTLPExporter] Export returned status {resp.status}")
        except Exception as e:
            logger.debug(f"[OTLPExporter] Export error (non-fatal): {e}")

    def _start_flush_thread(self) -> None:
        self._stop_event.clear()

        def _loop() -> None:
            while self._enabled and not self._stop_event.wait(self._flush_interval):
                if self._enabled:
                    self._flush()

        self._flush_thread = threading.Thread(target=_loop, daemon=True, name="otlp-flush")
        self._flush_thread.start()

    @staticmethod
    def _iso_to_nano(iso_str: str) -> int:
        if not iso_str:
            return 0
        from datetime import datetime

        try:
            dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
            return int(dt.timestamp() * 1_000_000_000)
        except Exception:
            return 0


# Global singleton exporter (disabled by default)
global_otlp_exporter = OTLPSpanExporter(enabled=False)
