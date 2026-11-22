# ==============================================================================
# File: utils/api/streaming.py
# ==============================================================================

"""
Universal async streaming consumer with idle-timeout liveness detection.

Mendukung 3 format streaming:
1. SSE (Server-Sent Events): data: {json}\n\n  — Gemini, OpenAI, Groq, OpenRouter
2. Typed SSE: event: <type>\ndata: {json}\n\n  — Anthropic
3. NDJSON: {json}\n  — Ollama native

Fitur:
- idle_timeout: Timeout jika tidak ada chunk baru dalam N detik
- safety_timeout: Timeout absolut (safety net jika chunk terus datang tanpa henti)
- first_chunk_timeout: Timeout khusus untuk chunk pertama (TTFT / reasoning time)
- Otomatis filter SSE comment lines (: OPENROUTER PROCESSING)
"""

import asyncio
import codecs
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import aiohttp

from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.Streaming")

_ORIGINAL_AIOHTTP_CLIENT_SESSION = aiohttp.ClientSession
_MAX_SSE_BUFFER_CHARS = 16 * 1024 * 1024


class IncompleteStreamError(IOError):
    """Raised when a stream is interrupted or dropped before normal completion."""

    def __init__(self, message: str, partial_result: Optional[Any] = None):
        super().__init__(message)
        self.partial_result = partial_result


class StreamTimeoutError(Exception):
    """Raised when streaming idle timeout exceeded (no chunks received)."""

    def __init__(self, message: str, idle_seconds: float = 0.0, chunks_received: int = 0, partial_text: str = ""):
        super().__init__(message)
        self.idle_seconds = idle_seconds
        self.chunks_received = chunks_received
        self.partial_text = partial_text


class StreamSafetyTimeoutError(StreamTimeoutError):
    """Raised when absolute safety timeout exceeded despite chunks still arriving."""

    pass


@dataclass
class StreamConfig:
    """Konfigurasi streaming timeout."""

    idle_timeout: float = 45.0  # Timeout jika tidak ada chunk baru
    safety_timeout: float = 600.0  # Safety net absolut
    first_chunk_timeout: float = 90.0  # Timeout menunggu chunk pertama


@dataclass
class StreamResult:
    """Hasil akumulasi dari streaming response."""

    text: str = ""
    thinking_text: str = ""
    tool_calls: list = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    finish_reason: str = ""
    raw_chunks: list = field(default_factory=list)
    chunks_received: int = 0
    total_duration: float = 0.0


class StreamWriterFence:
    """Ensures only the latest retry's stream writes to output.

    When a stream retry occurs, an older stream may still emit delayed chunks.
    This fence ensures those stale chunks are silently discarded.
    """

    def __init__(self):
        self._current_token: int = 0

    def claim(self) -> int:
        """Claim write ownership. Returns token for this writer."""
        self._current_token += 1
        return self._current_token

    def is_current(self, token: int) -> bool:
        """Check if this writer still holds ownership."""
        return token == self._current_token

    def generation(self) -> int:
        """Current generation number."""
        return self._current_token


class StreamingHeartbeatMonitor:
    """Background liveness pulse generator to prevent proxy/ALB 504 drops during reasoning."""

    def __init__(self, interval: float = 25.0, touch_fn: Optional[Callable[[], Any]] = None):
        self.interval = interval
        self.touch_fn = touch_fn
        self._task: Optional[asyncio.Task] = None
        self._stopped = False

    async def _pulse_loop(self) -> None:
        import inspect

        while not self._stopped:
            try:
                await asyncio.sleep(self.interval)
                if self._stopped:
                    break
                if self.touch_fn:
                    res = self.touch_fn()
                    if inspect.isawaitable(res):
                        await res
                logger.debug("[StreamingHeartbeat] Heartbeat pulse emitted.")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"[StreamingHeartbeat] Pulse warning: {e}")

    def start(self) -> None:
        self._stopped = False
        self._task = asyncio.create_task(self._pulse_loop())

    def stop(self) -> None:
        """Deprecated synchronous cancellation hook; prefer awaiting `astop()`."""
        import warnings

        warnings.warn(
            "StreamingHeartbeatMonitor.stop() is deprecated and leaks unawaited task handles; await astop() instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        self._stopped = True
        if self._task and not self._task.done():
            self._task.cancel()

    async def astop(self) -> None:
        """Stop heartbeat task and cleanly await cancellation."""
        task = self._task
        self._stopped = True
        if task is not None:
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                logging.getLogger("monika.suppressed").debug("suppressed")
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            self._task = None


async def consume_sse_stream(
    response: aiohttp.ClientResponse,
    config: StreamConfig,
    parser: Callable[[dict, StreamResult], bool],
    model_name: str = "unknown",
    fence: Optional[StreamWriterFence] = None,
    fence_token: Optional[int] = None,
    touch_callback: Optional[Callable[[], Any]] = None,
) -> StreamResult:
    """
    Consume SSE stream dari aiohttp response dengan idle timeout.

    Args:
        response: aiohttp response object (sudah connected)
        config: StreamConfig dengan timeout values
        parser: Callable(chunk_json: dict, result: StreamResult) -> bool
                Returns True jika stream selesai (final chunk detected)
        model_name: Untuk logging

    Returns:
        StreamResult dengan accumulated response

    Raises:
        StreamTimeoutError: Jika idle timeout terlampaui
        StreamSafetyTimeoutError: Jika safety timeout terlampaui
    """
    result = StreamResult()
    start_time = time.monotonic()
    last_chunk_time = start_time
    is_first_chunk = True

    buffer = ""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    heartbeat_monitor = StreamingHeartbeatMonitor(interval=25.0, touch_fn=touch_callback)
    heartbeat_monitor.start()

    try:
        while True:
            effective_timeout = config.first_chunk_timeout if is_first_chunk else config.idle_timeout

            # Read chunk with per-chunk timeout
            try:
                raw_bytes = await asyncio.wait_for(response.content.read(4096), timeout=effective_timeout)
            except asyncio.TimeoutError:
                now = time.monotonic()
                timeout_type = "first chunk" if is_first_chunk else "idle"
                raise StreamTimeoutError(
                    f"Streaming {timeout_type} timeout ({effective_timeout:.0f}s) "
                    f"for {model_name} after {result.chunks_received} chunks",
                    idle_seconds=now - last_chunk_time,
                    chunks_received=result.chunks_received,
                    partial_text=result.text[:500],
                )

            if not raw_bytes:
                # EOF reached: flush remaining bytes from decoder
                final_text = decoder.decode(b"", final=True)
                if final_text:
                    buffer += final_text
                break

            now = time.monotonic()
            elapsed = now - start_time

            # Stale stream fence check
            if fence is not None and fence_token is not None and not fence.is_current(fence_token):
                logger.debug(f"StreamWriterFence: token {fence_token} stale (current {fence.generation()}), aborting")
                result.total_duration = time.monotonic() - start_time
                return result

            # Safety timeout check
            if elapsed > config.safety_timeout:
                raise StreamSafetyTimeoutError(
                    f"Safety timeout {config.safety_timeout:.0f}s exceeded for {model_name} "
                    f"after {result.chunks_received} chunks",
                    idle_seconds=now - last_chunk_time,
                    chunks_received=result.chunks_received,
                    partial_text=result.text[:500],
                )

            chunk_text = decoder.decode(raw_bytes)
            buffer += chunk_text
            if len(buffer) > _MAX_SSE_BUFFER_CHARS:
                raise IncompleteStreamError(
                    f"SSE stream buffer exceeded {_MAX_SSE_BUFFER_CHARS} chars without delimiter for {model_name}",
                    partial_result=result,
                )

            # Normalize CRLF so \r\n\r\n never splits or merges inconsistently with \n\n
            if "\r" in buffer:
                buffer = buffer.replace("\r\n", "\n")

            # Process complete SSE events from buffer
            while "\n\n" in buffer:
                event_text, buffer = buffer.split("\n\n", 1)

                for line in event_text.split("\n"):
                    line = line.strip()

                    # Skip empty lines
                    if not line:
                        continue

                    # SSE comment (keepalive from OpenRouter, etc.)
                    # Counts as liveness signal!
                    if line.startswith(":"):
                        last_chunk_time = time.monotonic()
                        is_first_chunk = False
                        continue

                    # Event type line (Anthropic-style typed SSE)
                    if line.startswith("event:"):
                        continue

                    # Data line
                    if line.startswith("data:"):
                        data_str = line[5:].strip()

                        # End of stream marker
                        if data_str == "[DONE]":
                            result.total_duration = time.monotonic() - start_time
                            return result

                        try:
                            chunk_json = json.loads(data_str)
                        except json.JSONDecodeError:
                            logger.debug(f"Skip non-JSON SSE data: {data_str[:100]}")
                            continue

                        # Update liveness
                        last_chunk_time = time.monotonic()
                        result.chunks_received += 1
                        is_first_chunk = False
                        if touch_callback:
                            try:
                                touch_callback()
                            except Exception:
                                logging.getLogger("monika.suppressed").debug("suppressed")

                        # Let provider-specific parser process chunk
                        is_done = parser(chunk_json, result)
                        if is_done:
                            result.total_duration = time.monotonic() - start_time
                            return result

    except (aiohttp.ClientError, ConnectionError) as e:
        result.total_duration = time.monotonic() - start_time
        logger.error(f"Stream connection interrupted for {model_name} after {result.chunks_received} chunks: {e}")
        raise IncompleteStreamError(
            f"Stream connection dropped unexpectedly for {model_name} after {result.chunks_received} chunks: {e}",
            partial_result=result,
        ) from e
    finally:
        await heartbeat_monitor.astop()

    # Flush trailing complete SSE frame at EOF if server closed without trailing \n\n
    if buffer.strip():
        trailing_events = buffer.replace("\r\n", "\n").split("\n\n")
        for event_text in trailing_events:
            for line in event_text.split("\n"):
                line = line.strip()
                if not line or line.startswith(":") or line.startswith("event:"):
                    continue
                if line.startswith("data:"):
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        result.total_duration = time.monotonic() - start_time
                        return result
                    try:
                        chunk_json = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    result.chunks_received += 1
                    if touch_callback:
                        try:
                            touch_callback()
                        except Exception as touch_err:
                            logger.debug("Touch callback warning on trailing SSE frame: %s", touch_err)
                    if parser(chunk_json, result):
                        result.total_duration = time.monotonic() - start_time
                        return result

    result.total_duration = time.monotonic() - start_time
    return result


def _sanitize_url(url: str) -> str:
    """Masks sensitive query parameters (e.g. key, api_key, token) from URL."""
    try:
        from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

        parsed = urlparse(str(url))
        if not parsed.query:
            return str(url)
        params = parse_qs(parsed.query)
        sensitive = {"key", "api_key", "apikey", "token", "access_token", "secret"}
        for k in params:
            if k.lower() in sensitive:
                params[k] = ["[REDACTED]"]
        sanitized_query = urlencode(params, doseq=True)
        return urlunparse(parsed._replace(query=sanitized_query))
    except Exception:
        return str(url).split("?")[0] + "?[REDACTED]"


async def streaming_request(
    url: str,
    payload: dict,
    headers: dict,
    config: StreamConfig,
    parser: Callable[[dict, StreamResult], bool],
    model_name: str = "unknown",
    touch_callback: Optional[Callable[[], Any]] = None,
) -> StreamResult:
    """
    High-level: buat HTTP POST request dan consume SSE stream.

    Menggantikan fetch_with_retry untuk streaming calls.
    """
    timeout = aiohttp.ClientTimeout(
        total=None,
        connect=30.0,
        sock_read=config.first_chunk_timeout + 5.0,
    )

    clean_url = _sanitize_url(url)

    async def _execute_post(sess: aiohttp.ClientSession) -> StreamResult:
        async with sess.post(url, json=payload, headers=headers, timeout=timeout) as response:
            if response.status == 429:
                from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError, format_api_error_summary

                body = await response.text()
                retry_after = None
                raw_ra = response.headers.get("Retry-After") or response.headers.get("retry-after")
                if raw_ra:
                    try:
                        retry_after = float(raw_ra)
                    except ValueError, TypeError:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                clean_msg = format_api_error_summary(429, body, clean_url)
                raise RateLimitError(clean_msg, body=body, retry_after=retry_after, status=429)

            if response.status != 200:
                from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, format_api_error_summary

                body = await response.text()
                retry_after = None
                raw_ra = response.headers.get("Retry-After") or response.headers.get("retry-after")
                if raw_ra:
                    try:
                        retry_after = float(raw_ra)
                    except ValueError, TypeError:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                clean_msg = format_api_error_summary(response.status, body, clean_url)
                raise APIStatusError(
                    status=response.status, message=clean_msg, body=body, retry_after=retry_after, url=clean_url
                )

            return await consume_sse_stream(response, config, parser, model_name, touch_callback=touch_callback)

    if aiohttp.ClientSession is _ORIGINAL_AIOHTTP_CLIENT_SESSION:
        pooled_session = await HttpClientFactory.get_instance().get_session()
        return await _execute_post(pooled_session)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        return await _execute_post(session)
