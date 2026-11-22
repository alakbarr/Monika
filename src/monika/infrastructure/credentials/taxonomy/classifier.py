"""Unified LLM & trading domain error classification engine."""

import asyncio
import logging
import re
from typing import Optional, Union

from monika.infrastructure.credentials.taxonomy.models import (
    ClassifiedError,
    ErrorCategory,
    RecoveryAction,
)
from monika.infrastructure.credentials.taxonomy.reasons import FailoverReason

logger = logging.getLogger("TradingAgent.Provider.ErrorTaxonomy")


def _extract_retry_after(exc: Exception) -> float:
    """Extract Retry-After header value from exception if available."""
    headers = getattr(exc, "headers", None)
    if headers is None:
        response_obj = getattr(exc, "response", None)
        if response_obj is not None:
            headers = getattr(response_obj, "headers", None)
    if headers and hasattr(headers, "get"):
        retry_after = headers.get("retry-after") or headers.get("Retry-After")
        if retry_after:
            try:
                return float(retry_after)
            except ValueError:
                logging.getLogger("monika.suppressed").debug("suppressed")
    return 30.0


# Pre-compiled patterns for fast classification
_COMPLETION_CEILING_PATTERNS = re.compile(
    r"max_(?:completion_)?tokens.?is.?too.?large|"
    r"completion.?tokens.?exceed|"
    r"maximum.?completion.?tokens|"
    r"max_(?:completion_)?tokens.?cannot.?exceed|"
    r"cannot.?be.?greater.?than.*max_(?:completion_)?tokens|"
    r"max_(?:completion_)?tokens.*(?:must be |cannot be )?(?:less than or equal to|<=|greater than|exceeds|too large)|"
    r"(?:must be |cannot be )?(?:less than or equal to|<=).*max_(?:completion_)?tokens|"
    r"max_completion_tokens.?exceeded|"
    r"max_(?:completion_)?tokens\s*:\s*\d+\s*>\s*\d+",
    re.IGNORECASE,
)
_HARD_QUOTA_PATTERNS = re.compile(
    r"insufficient_quota|"
    r"exceeded.?your.?current.?quota|"
    r"quota.?exceeded|"
    r"credit.?balance.?is.?too.?low|"
    r"account.?has.?run.?out.?of.?credits|"
    r"monthly.?quota.?reached|"
    r"check.?your.?plan.?and.?billing",
    re.IGNORECASE,
)
_OVERFLOW_PATTERNS = re.compile(
    r"context.?length|maximum context|prompt.?is.?too.?long|token.?limit|"
    r"content.?too.?large|exceeds.?the.?model|exceeds.?the.?maximum.?number.?of.?tokens|"
    r"request.?too.?large|(?:http\s*(?:error\s*)?413\b|\bstatus(?:\s*code)?\s*[:=]?\s*413\b|\b413\s+payload\s+too\s+large\b)|max_tokens_exceeded",
    re.IGNORECASE,
)


class ErrorClassifier:
    """Unified error classifier diagnosing LLM provider exceptions & trading domain anomalies."""

    @classmethod
    def classify(cls, exc: Exception, response: Optional[dict] = None) -> ClassifiedError:
        status = getattr(exc, "status_code", getattr(exc, "code", None))
        if status is None:
            response_obj = getattr(exc, "response", None)
            if response_obj is not None:
                status = getattr(response_obj, "status_code", None)
        err_str = str(exc).lower()

        trading_res = cls._classify_trading_string(err_str)
        if trading_res:
            return trading_res

        if status == 413 or _OVERFLOW_PATTERNS.search(err_str):
            if _COMPLETION_CEILING_PATTERNS.search(err_str):
                return ClassifiedError(
                    category=ErrorCategory.CONTEXT_OVERFLOW,
                    recovery=RecoveryAction.RETRY_WITH_COMPACTION,
                    message="Model completion ceiling exceeded. Clamping requested output tokens.",
                    reason=FailoverReason.COMPLETION_CEILING_EXCEEDED,
                )
            return ClassifiedError(
                category=ErrorCategory.CONTEXT_OVERFLOW,
                recovery=RecoveryAction.RETRY_WITH_COMPACTION,
                message="Context window exceeded. Triggering emergency compaction.",
                reason=FailoverReason.CONTEXT_OVERFLOW,
            )

        if (
            status == 429
            or "rate limit" in err_str
            or "too many requests" in err_str
            or "resource_exhausted" in err_str
        ):
            retry_after = _extract_retry_after(exc)
            return ClassifiedError(
                category=ErrorCategory.RATE_LIMIT,
                recovery=RecoveryAction.ROTATE_CREDENTIAL,
                message="Rate limit hit. Rotating credential.",
                retry_delay=retry_after,
                reason=FailoverReason.RATE_LIMIT_API,
            )

        if status == 402 or _HARD_QUOTA_PATTERNS.search(err_str):
            return ClassifiedError(
                category=ErrorCategory.BILLING_EXHAUSTION,
                recovery=RecoveryAction.FALLBACK_MODEL,
                message="Billing/quota exhausted. Switching to fallback model.",
                reason=FailoverReason.BILLING_EXHAUSTION,
            )

        if status in (401, 403) or "unauthorized" in err_str or "invalid_api_key" in err_str:
            if any(marker in err_str for marker in ("billing", "quota", "credit", "payment")):
                return ClassifiedError(
                    category=ErrorCategory.BILLING_EXHAUSTION,
                    recovery=RecoveryAction.FALLBACK_MODEL,
                    message="Billing/quota exhausted. Switching to fallback model.",
                    reason=FailoverReason.BILLING_EXHAUSTION,
                )
            return ClassifiedError(
                category=ErrorCategory.AUTH_ERROR,
                recovery=RecoveryAction.FAIL_PERMANENT,
                message="Authentication failed.",
                reason=FailoverReason.AUTH_PERMANENT,
            )

        if status in (500, 502, 503, 504, 529) or any(
            code in err_str for code in ("500 internal", "502 bad gateway", "503 service", "504 gateway", "overloaded")
        ):
            reason = (
                FailoverReason.MODEL_OVERLOADED
                if (status == 529 or "overloaded" in err_str)
                else FailoverReason.SERVER_ERROR
            )
            return ClassifiedError(
                category=ErrorCategory.SERVER_ERROR,
                recovery=RecoveryAction.RETRY_SAME,
                message=f"Server error {status or '5xx'}. Retrying with backoff.",
                retry_delay=5.0,
                reason=reason,
            )

        if any(marker in err_str for marker in ("refused", "safety", "content_policy", "content filter", "blocked")):
            return ClassifiedError(
                category=ErrorCategory.CONTENT_REFUSAL,
                recovery=RecoveryAction.FALLBACK_MODEL,
                message="Content refused by safety filter.",
                reason=FailoverReason.CONTENT_REFUSAL,
            )

        if "json" in err_str and (
            "parse" in err_str or "decode" in err_str or "syntax" in err_str or "expecting value" in err_str
        ):
            return ClassifiedError(
                category=ErrorCategory.MALFORMED_TOOL_ARGS,
                recovery=RecoveryAction.REPAIR_AND_RETRY,
                message="Malformed JSON in tool arguments.",
                reason=FailoverReason.MALFORMED_TOOL_ARGS,
            )

        if any(w in err_str for w in ("surrogate", "utf-8", "codec can't encode")):
            return ClassifiedError(
                category=ErrorCategory.MALFORMED_TOOL_ARGS,
                recovery=RecoveryAction.REPAIR_AND_RETRY,
                message="Unicode surrogate pair encoding error detected. Sanitizing text.",
                reason=FailoverReason.MALFORMED_TOOL_ARGS,
            )

        if any(
            w in err_str for w in ("image size", "payload too large", "unsupported image", "multimodal", "image decode")
        ):
            return ClassifiedError(
                category=ErrorCategory.SERVER_ERROR,
                recovery=RecoveryAction.RETRY_WITH_COMPACTION,
                message="Multimodal payload rejected. Falling back to textual representation.",
                reason=FailoverReason.PAYLOAD_TOO_LARGE,
            )

        if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or any(
            m in err_str for m in ("timeout", "connection", "reset", "eof", "broken pipe", "timed out")
        ):
            return ClassifiedError(
                category=ErrorCategory.TRANSIENT_NETWORK,
                recovery=RecoveryAction.RETRY_SAME,
                message="Transient network error.",
                retry_delay=3.0,
                reason=FailoverReason.TRANSIENT_NETWORK,
            )

        from monika.core.security.log_redactor import redact_sensitive_text

        safe_err = redact_sensitive_text(str(exc))
        return ClassifiedError(
            category=ErrorCategory.UNKNOWN,
            recovery=RecoveryAction.FAIL_PERMANENT,
            message=f"Unknown error: {safe_err[:200]}",
            reason=FailoverReason.UNKNOWN,
        )

    @staticmethod
    def _classify_trading_string(err_str: str) -> Optional[ClassifiedError]:
        """Sub-classifier for trading and MT5 broker error strings."""
        if "requote" in err_str or "10004" in err_str:
            return ClassifiedError(
                category=ErrorCategory.REQUOTE,
                recovery=RecoveryAction.RETRY_SAME,
                message="MT5 requote received. Refreshing quotes and retrying.",
                retry_delay=1.0,
                reason=FailoverReason.REQUOTE,
            )
        if "partial" in err_str and ("fill" in err_str or "execution" in err_str):
            return ClassifiedError(
                category=ErrorCategory.PARTIAL_FILL,
                recovery=RecoveryAction.COOLDOWN_AND_RETRY,
                message="Partial fill executed. Tracking remaining volume.",
                reason=FailoverReason.PARTIAL_FILL,
            )
        if any(m in err_str for m in ("not enough money", "margin", "10019", "margin_insufficient")):
            return ClassifiedError(
                category=ErrorCategory.MARGIN_INSUFFICIENT,
                recovery=RecoveryAction.FAIL_PERMANENT,
                message="Insufficient margin for requested lot size.",
                reason=FailoverReason.MARGIN_INSUFFICIENT,
            )
        if any(
            m in err_str for m in ("disconnected", "terminal not responding", "connection lost", "broker_disconnect")
        ):
            return ClassifiedError(
                category=ErrorCategory.BROKER_DISCONNECT,
                recovery=RecoveryAction.RETRY_SAME,
                message="MT5 terminal disconnected. Attempting auto-reconnect.",
                retry_delay=5.0,
                reason=FailoverReason.BROKER_DISCONNECT,
            )
        if "kill_switch" in err_str or "emergency stop" in err_str or "kill switch active" in err_str:
            return ClassifiedError(
                category=ErrorCategory.KILL_SWITCH_ACTIVE,
                recovery=RecoveryAction.FAIL_PERMANENT,
                message="Trading halt: Kill-switch is currently active.",
                reason=FailoverReason.KILL_SWITCH_ACTIVE,
            )
        if "invariant" in err_str or "sl < entry" in err_str or "sl > entry" in err_str:
            return ClassifiedError(
                category=ErrorCategory.INVARIANT_VIOLATION,
                recovery=RecoveryAction.FAIL_PERMANENT,
                message="Order geometry invariant violated.",
                reason=FailoverReason.INVARIANT_VIOLATION,
            )
        if "spread too wide" in err_str or "spread ceiling" in err_str:
            return ClassifiedError(
                category=ErrorCategory.SPREAD_TOO_WIDE,
                recovery=RecoveryAction.COOLDOWN_AND_RETRY,
                message="Market spread exceeds permissible ceiling.",
                retry_delay=15.0,
                reason=FailoverReason.SPREAD_TOO_WIDE,
            )
        if "stale feed" in err_str or "data_feed_stale" in err_str or "market_data_stale" in err_str:
            return ClassifiedError(
                category=ErrorCategory.DATA_FEED_STALE,
                recovery=RecoveryAction.DEGRADE_DEFENSIVE,
                message="Market or macro data feed is stale. Degrading to defensive mode.",
                retry_delay=10.0,
                reason=FailoverReason.DATA_FEED_STALE,
            )
        if "off quotes" in err_str or "off_quotes" in err_str or "10022" in err_str:
            return ClassifiedError(
                category=ErrorCategory.REQUOTE,
                recovery=RecoveryAction.RETRY_SAME,
                message="MT5 off-quotes received. Refreshing quote and retrying.",
                retry_delay=1.0,
                reason=FailoverReason.OFF_QUOTES,
            )
        if "market closed" in err_str or "market_closed" in err_str or "10018" in err_str:
            return ClassifiedError(
                category=ErrorCategory.DATA_FEED_STALE,
                recovery=RecoveryAction.FAIL_PERMANENT,
                message="Broker market closed.",
                reason=FailoverReason.MARKET_CLOSED,
            )
        if "slippage" in err_str and ("exceeded" in err_str or "limit" in err_str or "budget" in err_str):
            return ClassifiedError(
                category=ErrorCategory.SPREAD_TOO_WIDE,
                recovery=RecoveryAction.FAIL_PERMANENT,
                message="Order slippage budget exceeded.",
                reason=FailoverReason.PRICE_SLIPPAGE_EXCEEDED,
            )
        return None

    @classmethod
    def classify_trading_error(
        cls, exc_or_code: Union[Exception, int, str], context: Optional[dict] = None
    ) -> ClassifiedError:
        """Dedicated classifier for MT5 return codes and execution exceptions."""
        code_str = str(exc_or_code).lower()

        if code_str == "10004" or "requote" in code_str:
            return ClassifiedError(
                category=ErrorCategory.REQUOTE,
                recovery=RecoveryAction.RETRY_SAME,
                message="MT5 Requote (10004). Re-fetching tick price.",
                retry_delay=1.0,
                reason=FailoverReason.REQUOTE,
            )
        if code_str == "10019" or "margin" in code_str:
            return ClassifiedError(
                category=ErrorCategory.MARGIN_INSUFFICIENT,
                recovery=RecoveryAction.FAIL_PERMANENT,
                message="MT5 Insufficient Margin (10019).",
                reason=FailoverReason.MARGIN_INSUFFICIENT,
            )
        if code_str in ("10006", "10007") or "rejected" in code_str:
            return ClassifiedError(
                category=ErrorCategory.UNKNOWN,
                recovery=RecoveryAction.FAIL_PERMANENT,
                message=f"MT5 Order Rejected ({code_str}).",
                reason=FailoverReason.INVALID_REQUEST,
            )
        if "timeout" in code_str:
            return ClassifiedError(
                category=ErrorCategory.ORDER_TIMEOUT,
                recovery=RecoveryAction.RETRY_SAME,
                message="MT5 Order Send Timeout.",
                retry_delay=2.0,
                reason=FailoverReason.ORDER_TIMEOUT,
            )

        res = cls._classify_trading_string(code_str)
        if res:
            return res

        return ClassifiedError(
            category=ErrorCategory.UNKNOWN,
            recovery=RecoveryAction.FAIL_PERMANENT,
            message=f"Unclassified trading error: {code_str}",
            reason=FailoverReason.UNKNOWN,
        )

    @staticmethod
    def classify_response(response: dict) -> Optional[ClassifiedError]:
        """Classify issues from a successful but problematic response."""
        stop_reason = (response.get("stop_reason") or response.get("finish_reason") or "").lower()
        content = response.get("content") or ""
        tool_calls = response.get("tool_calls") or []
        thinking = response.get("reasoning") or response.get("thinking") or response.get("reasoning_content") or ""

        if stop_reason in ("length", "max_tokens"):
            if tool_calls:
                return ClassifiedError(
                    category=ErrorCategory.OUTPUT_TRUNCATION,
                    recovery=RecoveryAction.INJECT_NUDGE,
                    message="Response truncated with pending tool calls.",
                    nudge_text="[System: Your response was truncated. Tool calls were NOT executed. Reduce reasoning and re-issue tool calls.]",
                    reason=FailoverReason.OUTPUT_TRUNCATION,
                )
            return ClassifiedError(
                category=ErrorCategory.OUTPUT_TRUNCATION,
                recovery=RecoveryAction.INJECT_CONTINUATION,
                message="Response truncated mid-content.",
                nudge_text="[System: Your response was truncated. Continue exactly where you left off.]",
                reason=FailoverReason.OUTPUT_TRUNCATION,
            )

        if thinking and not content and not tool_calls:
            return ClassifiedError(
                category=ErrorCategory.THINKING_EXHAUSTION,
                recovery=RecoveryAction.RETRY_WITH_REDUCED_EFFORT,
                message="Thinking consumed all output tokens. No content produced.",
                reason=FailoverReason.THINKING_EXHAUSTION,
            )

        content_str = content if isinstance(content, str) else str(content)
        if not tool_calls and any(
            phrase in content_str.lower()
            for phrase in ("i'll call", "let me use", "i will use the", "calling the", "i'm going to call")
        ):
            return ClassifiedError(
                category=ErrorCategory.DROPPED_TOOL_CALL,
                recovery=RecoveryAction.INJECT_NUDGE,
                message="Model narrated a tool call but didn't issue one.",
                nudge_text="[System: You described a tool call but did not issue one. Issue the actual tool call now. Do not narrate.]",
                reason=FailoverReason.DROPPED_TOOL_CALL,
            )

        return None


__all__ = [
    "ErrorClassifier",
    "_COMPLETION_CEILING_PATTERNS",
    "_HARD_QUOTA_PATTERNS",
    "_OVERFLOW_PATTERNS",
    "_extract_retry_after",
]
