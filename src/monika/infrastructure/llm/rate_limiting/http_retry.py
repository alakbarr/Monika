# ==============================================================================
# File: utils/http_retry.py
# ==============================================================================

"""HTTP Request Wrapper dengan fitur retry otomatis dan exponential backoff."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
import inspect
import logging
import os
import random
import re
import ssl
import time
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import aiohttp

from monika.core.security.ssrf_guard import SSRFViolationError
from monika.core.serialization import fast_json
from monika.infrastructure.network.http_client_factory import HttpClientFactory

_ORIGINAL_AIOHTTP_CLIENT_SESSION = aiohttp.ClientSession


def build_default_ssl_context() -> ssl.SSLContext:
    """Build an SSLContext configured with certifi CA bundle when available, falling back to system CAs."""
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


_DEFAULT_SSL_CONTEXT: ssl.SSLContext = build_default_ssl_context()


def get_default_ssl_context() -> ssl.SSLContext:
    """Return the shared default SSLContext configured with certifi CA bundle when available."""
    return _DEFAULT_SSL_CONTEXT


logger = logging.getLogger("TradingAgent.HTTPRetry")
_HTML_STYLE_SCRIPT_RE = re.compile(r"<(?:style|script)\b[^>]*>.*?(?:</(?:style|script)>|$)", re.IGNORECASE | re.DOTALL)


def format_api_error_summary(status: int, body: str = "", url: str = "") -> str:
    """
    Extracts a clean, single-line error summary from API error response body.
    Eliminates messy multiline raw JSON dumps in logs and telemetry.
    """
    if not body:
        return f"HTTP {status}"

    try:
        data = fast_json.loads(body) if isinstance(body, str) else body
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or err.get("detail") or ""
                err_status = err.get("status") or err.get("type") or ""
                if err_status and msg:
                    return f"HTTP {status} ({err_status}): {msg.strip()}"
                if msg:
                    return f"HTTP {status}: {msg.strip()}"
            elif isinstance(err, str):
                return f"HTTP {status}: {err.strip()}"

            if "detail" in data:
                return f"HTTP {status}: {str(data['detail']).strip()}"
            if "error_message" in data:
                return f"HTTP {status}: {str(data['error_message']).strip()}"
            if "message" in data:
                return f"HTTP {status}: {str(data['message']).strip()}"
    except Exception as exc:
        logger.debug("Non-JSON HTTP %s error body summary fallback: %s", status, exc)

    stripped_body = _HTML_STYLE_SCRIPT_RE.sub(" ", str(body))
    clean_body = re.sub(r"<[^>]+>", " ", stripped_body)
    clean_body = " ".join(clean_body.split())
    if len(clean_body) > 200:
        clean_body = clean_body[:200] + "..."
    return f"HTTP {status}: {clean_body}" if clean_body else f"HTTP {status}"


class APIStatusError(Exception):
    """Clean structured API status exception with formatted summary."""

    def __init__(
        self,
        status: int,
        message: str = "",
        body: str = "",
        retry_after: Optional[float] = None,
        url: str = "",
        status_name: str = "",
    ):
        self.status = status
        self.status_code = status
        self.error_message = message
        self.body = body
        self.retry_after = retry_after
        self.url = url
        self.status_name = status_name

        summary = message or format_api_error_summary(status, body, url)
        super().__init__(summary)


class RateLimitError(APIStatusError):
    """Raised on rate limits (HTTP 429 / RESOURCE_EXHAUSTED)."""

    def __init__(self, message: str, body: str = "", retry_after: Optional[float] = None, status: int = 429):
        clean_msg = message
        if body and ("HTTP 429" in message or not message):
            clean_msg = format_api_error_summary(status, body)
        super().__init__(status=status, message=clean_msg, body=body, retry_after=retry_after)


_CIRCUIT_BREAKER: dict[str, float] = {}
_CIRCUIT_BREAKER_FAILURES: dict[str, int] = {}
CIRCUIT_BREAKER_THRESHOLD: int = 3
_RETRYABLE_SERVER_STATUSES = frozenset({500, 502, 503, 504})
_DEFAULT_MAX_PUBLIC_BYTES: int = 2_097_152


def _jittered_delay(base_delay: float, attempt: int, max_delay: float = 60.0) -> float:
    """Exponential backoff with jitter (delay * (1 - random * 0.25))."""
    delay = min(base_delay * (2**attempt), max_delay)
    if delay <= 0:
        return 0.0
    return delay * (1.0 - random.random() * 0.25)


def _jitter_retry_after(retry_after: float) -> float:
    """Apply 10% jitter to Retry-After header value to prevent thundering herd."""
    if retry_after <= 0:
        return 0.0
    return retry_after * (1.0 - random.random() * 0.1)


def _sanitize_url(url: str) -> str:
    """Mask sensitive query parameter values in URL before logging."""
    try:
        parsed = urlparse(url)
        if not parsed.query:
            return url
        params = parse_qsl(parsed.query, keep_blank_values=True)
        masked_params = []
        for k, v in params:
            if any(s in k.lower() for s in ("key", "token", "secret", "password", "auth")):
                masked_params.append((k, "***"))
            else:
                masked_params.append((k, v))
        return urlunparse(parsed._replace(query=urlencode(masked_params)))
    except Exception:
        return url


def _append_query_params(url: str, params: Optional[dict[str, Any]]) -> str:
    """Merge optional query params cleanly into target URL for pooled public GET requests."""
    if not params:
        return url
    parsed = urlparse(url)
    merged = parse_qsl(parsed.query, keep_blank_values=True)
    for key, val in params.items():
        merged.append((str(key), str(val)))
    return urlunparse(parsed._replace(query=urlencode(merged)))


def _decode_public_body(raw_body: bytes, response_type: str) -> Any:
    """Decode bounded public HTTP response bytes as text or JSON with text fallback."""
    text_body = raw_body.decode("utf-8", errors="replace")
    if response_type == "text":
        return text_body
    try:
        return fast_json.loads(raw_body)
    except Exception:
        return text_body


def _brief_error_detail(status: int, body: str) -> str:
    """Return concise parenthetical detail extracted from a 5xx response body."""
    if not body:
        return ""
    summary = format_api_error_summary(status, body)
    prefix = f"HTTP {status}: "
    detail = summary[len(prefix) :] if summary.startswith(prefix) else ""
    if not detail:
        return ""
    if len(detail) > 120:
        detail = detail[:117] + "..."
    return f" ({detail})"


async def _read_resp_text(resp: Any) -> str:
    """Safely read response text from aiohttp or minimal duck-typed responses."""
    text_fn = getattr(resp, "text", None)
    if callable(text_fn):
        maybe_coro = text_fn()
        if inspect.isawaitable(maybe_coro):
            val = await maybe_coro
            return str(val) if val is not None else ""
    return ""


def _circuit_breaker_open_response(
    use_circuit_breaker: bool,
    domain: str,
    safe_url: str,
    return_error_info: bool,
) -> tuple[bool, Any]:
    """Return `(True, payload)` when domain circuit breaker is open, else `(False, None)`."""
    if use_circuit_breaker and domain in _CIRCUIT_BREAKER and time.time() < _CIRCUIT_BREAKER[domain]:
        logger.warning(f"Circuit breaker OPEN for {domain}, skipping {safe_url}")
        payload = (
            _format_error_payload(status=503, body="Circuit breaker OPEN", safe_url=safe_url)
            if return_error_info
            else None
        )
        return True, payload
    return False, None


def _clear_circuit_breaker(domain: str) -> None:
    _CIRCUIT_BREAKER_FAILURES[domain] = 0
    _CIRCUIT_BREAKER.pop(domain, None)


def _format_error_payload(
    *,
    status: int,
    body: str,
    safe_url: str,
    retry_after: Optional[float] = None,
) -> dict[str, Any]:
    return {
        "_error": True,
        "_status": status,
        "_body": body,
        "_url": safe_url,
        "_retry_after": retry_after,
    }


def _scrub_error_message(exc: Exception) -> str:
    err_msg = str(exc) if str(exc).strip() else type(exc).__name__
    err_msg = re.sub(r"(key|token|secret|password|auth)=([^\s&]+)", r"\1=***", err_msg, flags=re.IGNORECASE)
    return re.sub(r"sk-[a-zA-Z0-9_\-]+", "sk-***", err_msg)


def _should_use_get(session: Any, method: str) -> bool:
    """Use `session.get` for minimal/mocked sessions that define/patch `.get` without `.request`."""
    if method.upper() != "GET":
        return False
    req_fn = getattr(session, "request", None)
    if not callable(req_fn):
        return True
    inst_dict = getattr(session, "__dict__", {})
    return "get" in inst_dict and "request" not in inst_dict


@asynccontextmanager
async def _http_request_context(
    session: Optional[aiohttp.ClientSession],
    timeout_obj: aiohttp.ClientTimeout,
    method: str,
    url: str,
    req_kwargs: dict[str, Any],
):
    """Context manager executing HTTP request with HttpClientFactory pool reuse when unmocked."""
    if session is not None:
        call_kwargs = dict(req_kwargs)
        call_kwargs["timeout"] = timeout_obj
        if _should_use_get(session, method):
            get_url = _append_query_params(url, call_kwargs.pop("params", None))
            get_fn = getattr(session, "get")
            async with get_fn(get_url, **call_kwargs) as resp:
                yield resp
        else:
            req_fn = getattr(session, "request")
            async with req_fn(method, url, **call_kwargs) as resp:
                yield resp
    elif aiohttp.ClientSession is _ORIGINAL_AIOHTTP_CLIENT_SESSION:
        pooled_session = await HttpClientFactory.get_instance().get_session()
        call_kwargs = dict(req_kwargs)
        call_kwargs["timeout"] = timeout_obj
        async with pooled_session.request(method, url, **call_kwargs) as resp:
            yield resp
    else:
        async with aiohttp.ClientSession(timeout=timeout_obj) as http:
            async with http.request(method, url, **req_kwargs) as resp:
                yield resp


async def fetch_with_retry(
    url: str,
    method: str = "GET",
    params: Optional[dict] = None,
    headers: Optional[dict] = None,
    json: Optional[dict] = None,
    max_retries: int = 3,
    base_delay: float = 1.0,
    timeout: int = 30,
    raise_on_429: bool = False,
    use_circuit_breaker: bool = True,
    return_error_info: bool = False,
    response_type: str = "json",
    timeout_seconds: Optional[int] = None,
    ssl: Any = None,
    session: Optional[aiohttp.ClientSession] = None,
    error_log_level: int = logging.ERROR,
    use_public_session: bool = True,
    max_bytes: int = _DEFAULT_MAX_PUBLIC_BYTES,
    before_attempt: Optional[Callable[[int], Awaitable[None]]] = None,
    on_retryable_status: Optional[Callable[[int, Optional[float]], None]] = None,
    on_success: Optional[Callable[[], None]] = None,
    **kwargs,
) -> Any:
    """
    Eksekusi HTTP request dengan retry otomatis & exponential backoff.
    Public GET scrapes route via `HttpClientFactory.fetch_public_url()` (SSRF + 2MB cap + DummyCookieJar).
    Trusted/API/POST callers set `use_public_session=False` or pass a custom `session`.
    """
    effective_timeout = timeout_seconds if timeout_seconds is not None else (kwargs.get("timeout_sec") or timeout)
    if effective_timeout:
        eff_f = float(effective_timeout)
        conn_timeout = min(15.0, eff_f) if eff_f >= 20.0 else max(4.0, eff_f * 0.75)
    else:
        eff_f = 30.0
        conn_timeout = 15.0
    timeout_obj = aiohttp.ClientTimeout(total=effective_timeout, connect=conn_timeout, sock_connect=conn_timeout)
    effective_ssl = ssl if ssl is not None else kwargs.get("ssl", _DEFAULT_SSL_CONTEXT)
    domain = url.split("/")[2] if "//" in url else url
    safe_url = _sanitize_url(_append_query_params(url, params)) if params else _sanitize_url(url)

    req_headers = dict(headers) if headers else {}
    if "User-Agent" not in req_headers:
        req_headers["User-Agent"] = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        )
    if "Accept" not in req_headers:
        req_headers["Accept"] = "*/*"

    proxy = (
        kwargs.get("proxy")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("HTTP_PROXY")
        or os.environ.get("ALL_PROXY")
    )

    cb_open, cb_res = _circuit_breaker_open_response(use_circuit_breaker, domain, safe_url, return_error_info)
    if cb_open:
        return cb_res

    use_public_pool = (
        use_public_session
        and method.upper() == "GET"
        and json is None
        and session is None
        and aiohttp.ClientSession is _ORIGINAL_AIOHTTP_CLIENT_SESSION
    )
    public_url = _append_query_params(url, params) if use_public_pool else url
    req_kwargs: dict[str, Any] = {
        "params": params,
        "headers": req_headers,
        "json": json,
        "ssl": effective_ssl,
        "proxy": proxy,
    }

    last_status: int = 0
    last_body: str = "All retries exhausted"
    last_retry_after: Optional[float] = None
    attempts_total = max(1, int(max_retries))

    for attempt in range(attempts_total):
        if attempt > 0:
            cb_open, cb_res = _circuit_breaker_open_response(use_circuit_breaker, domain, safe_url, return_error_info)
            if cb_open:
                return cb_res
        if before_attempt is not None:
            await before_attempt(attempt)
            cb_open, cb_res = _circuit_breaker_open_response(use_circuit_breaker, domain, safe_url, return_error_info)
            if cb_open:
                return cb_res
        try:
            if use_public_pool:
                status, _, raw_body = await HttpClientFactory.get_instance().fetch_public_url(
                    public_url,
                    headers=req_headers,
                    max_bytes=max_bytes,
                    timeout_seconds=eff_f,
                )
                parsed_retry_after: Optional[float] = None
                if status == 304:
                    if use_circuit_breaker:
                        _clear_circuit_breaker(domain)
                    if on_success is not None:
                        on_success()
                    return None
                if status == 429:
                    body_429 = raw_body.decode("utf-8", errors="replace")
                    if on_retryable_status is not None:
                        on_retryable_status(429, None)
                    if raise_on_429:
                        if use_circuit_breaker:
                            _CIRCUIT_BREAKER[domain] = time.time() + 60.0
                        raise RateLimitError(
                            f"HTTP 429 Too Many Requests on {safe_url}",
                            body=body_429,
                            retry_after=None,
                            status=429,
                        )
                    if attempt < attempts_total - 1:
                        wait = _jittered_delay(base_delay, attempt) + 5
                        logger.warning(f"Rate limited on {safe_url}, waiting {wait:.1f}s")
                        await asyncio.sleep(wait)
                    continue
                if status in _RETRYABLE_SERVER_STATUSES:
                    last_status = status
                    last_body = raw_body.decode("utf-8", errors="replace")
                    last_retry_after = None
                    if on_retryable_status is not None:
                        on_retryable_status(status, None)
                    detail = _brief_error_detail(status, last_body)
                    if attempt < attempts_total - 1:
                        wait = _jittered_delay(base_delay, attempt)
                        logger.log(
                            error_log_level,
                            f"Server error {status}{detail} on {safe_url} "
                            f"(attempt {attempt + 1}/{attempts_total}), retry in {wait:.1f}s",
                        )
                        await asyncio.sleep(wait)
                    else:
                        logger.log(
                            error_log_level,
                            f"Server error {status}{detail} on {safe_url} "
                            f"(attempt {attempt + 1}/{attempts_total}, attempts exhausted)",
                        )
                    continue
                if status != 200:
                    err_body = raw_body.decode("utf-8", errors="replace")
                    err_summary = format_api_error_summary(status, err_body, safe_url)
                    logger.log(error_log_level, f"{err_summary} [url: {safe_url}]")
                    if return_error_info:
                        return _format_error_payload(status=status, body=err_body, safe_url=safe_url)
                    return None
                if use_circuit_breaker:
                    _clear_circuit_breaker(domain)
                if on_success is not None:
                    on_success()
                return _decode_public_body(raw_body, response_type)

            async with _http_request_context(session, timeout_obj, method, url, req_kwargs) as resp:
                raw_headers = getattr(resp, "headers", None)
                resp_headers = raw_headers if isinstance(raw_headers, Mapping) else {}
                raw_ra = resp_headers.get("Retry-After") or resp_headers.get("retry-after")
                parsed_retry_after = None
                if raw_ra:
                    try:
                        parsed_retry_after = float(raw_ra)
                    except ValueError, TypeError:
                        parsed_retry_after = None

                if resp.status == 304:
                    if use_circuit_breaker:
                        _clear_circuit_breaker(domain)
                    if on_success is not None:
                        on_success()
                    return None

                if resp.status == 429:
                    body = await _read_resp_text(resp)
                    if on_retryable_status is not None:
                        on_retryable_status(429, parsed_retry_after)
                    if raise_on_429:
                        if use_circuit_breaker:
                            _CIRCUIT_BREAKER[domain] = time.time() + 60.0
                        raise RateLimitError(
                            f"HTTP 429 Too Many Requests on {safe_url}",
                            body=body,
                            retry_after=parsed_retry_after,
                            status=429,
                        )
                    if attempt < attempts_total - 1:
                        wait = (
                            (_jitter_retry_after(parsed_retry_after) + 1.0)
                            if parsed_retry_after is not None
                            else (_jittered_delay(base_delay, attempt) + 5)
                        )
                        logger.warning(f"Rate limited on {safe_url}, waiting {wait:.1f}s")
                        await asyncio.sleep(wait)
                    continue

                if resp.status in _RETRYABLE_SERVER_STATUSES:
                    last_status = resp.status
                    last_body = await _read_resp_text(resp)
                    last_retry_after = parsed_retry_after
                    if on_retryable_status is not None:
                        on_retryable_status(resp.status, parsed_retry_after)
                    detail = _brief_error_detail(resp.status, last_body)
                    if attempt < attempts_total - 1:
                        wait = (
                            (_jitter_retry_after(parsed_retry_after) + 1.0)
                            if parsed_retry_after is not None
                            else _jittered_delay(base_delay, attempt)
                        )
                        logger.log(
                            error_log_level,
                            f"Server error {resp.status}{detail} on {safe_url} "
                            f"(attempt {attempt + 1}/{attempts_total}), retry in {wait:.1f}s",
                        )
                        await asyncio.sleep(wait)
                    else:
                        logger.log(
                            error_log_level,
                            f"Server error {resp.status}{detail} on {safe_url} "
                            f"(attempt {attempt + 1}/{attempts_total}, attempts exhausted)",
                        )
                    continue

                if resp.status != 200:
                    body = await _read_resp_text(resp)
                    err_summary = format_api_error_summary(resp.status, body, safe_url)
                    logger.log(error_log_level, f"{err_summary} [url: {safe_url}]")
                    if return_error_info:
                        return _format_error_payload(
                            status=resp.status,
                            body=body,
                            safe_url=safe_url,
                            retry_after=parsed_retry_after,
                        )
                    return None

                if use_circuit_breaker:
                    _clear_circuit_breaker(domain)
                if on_success is not None:
                    on_success()

                if response_type == "text":
                    return await _read_resp_text(resp)
                try:
                    return await resp.json()
                except Exception:
                    return await _read_resp_text(resp)

        except (SSRFViolationError, ValueError) as guard_err:
            logger.log(error_log_level, f"Blocked or oversized response on {safe_url}: {guard_err}")
            if return_error_info:
                err_code = 403 if isinstance(guard_err, SSRFViolationError) else 413
                return _format_error_payload(status=err_code, body=str(guard_err), safe_url=safe_url)
            return None
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            wait = _jittered_delay(base_delay, attempt)
            err_msg = _scrub_error_message(e)
            if attempt < attempts_total - 1:
                logger.log(
                    error_log_level,
                    f"Request failed (attempt {attempt + 1}/{attempts_total}): {err_msg}, retry in {wait:.1f}s",
                )
                await asyncio.sleep(wait)
            else:
                logger.log(error_log_level, f"Request failed (attempt {attempt + 1}/{attempts_total}): {err_msg}")

    logger.log(error_log_level, f"Failed to fetch {safe_url} after {attempts_total} attempts")
    if use_circuit_breaker:
        _CIRCUIT_BREAKER_FAILURES[domain] = _CIRCUIT_BREAKER_FAILURES.get(domain, 0) + 1
        if _CIRCUIT_BREAKER_FAILURES[domain] >= CIRCUIT_BREAKER_THRESHOLD:
            _CIRCUIT_BREAKER[domain] = time.time() + 60.0
            logger.warning(
                f"Circuit breaker TRIPPED for {domain} after {_CIRCUIT_BREAKER_FAILURES[domain]} consecutive failures (open 60s)"
            )
    if return_error_info:
        return _format_error_payload(
            status=last_status,
            body=last_body,
            safe_url=safe_url,
            retry_after=last_retry_after,
        )
    return None
