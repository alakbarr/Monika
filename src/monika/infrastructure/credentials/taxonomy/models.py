"""Error category, recovery action, classified error models, and payload sanitizers."""

import copy
from dataclasses import dataclass
from enum import Enum
import re
from typing import Any, List, Optional, Union

from monika.infrastructure.credentials.taxonomy.reasons import FailoverReason

# U+D800 to U+DFFF isolated surrogate code points
SURROGATE_PATTERN = re.compile(r"[\uD800-\uDFFF]")


def sanitize_unicode_surrogates(data: Any) -> Any:
    """Strip illegal isolated Unicode surrogate pairs (U+D800 to U+DFFF) to prevent JSON serialization errors."""
    if isinstance(data, str):
        return SURROGATE_PATTERN.sub("", data)
    elif isinstance(data, dict):
        return {sanitize_unicode_surrogates(k): sanitize_unicode_surrogates(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [sanitize_unicode_surrogates(item) for item in data]
    return data


def fallback_multimodal_to_text(messages: List[dict]) -> List[dict]:
    """Graceful multimodal fallback: If image/chart payload fails or exceeds size limit,
    downgrade multimodal blocks to structured textual JSON descriptions without aborting turn."""
    safe_messages = copy.deepcopy(messages)
    for msg in safe_messages:
        content = msg.get("content")
        if isinstance(content, list):
            new_blocks = []
            for block in content:
                if isinstance(block, dict):
                    b_type = block.get("type") or ""
                    if b_type in ("image", "image_url") or "inline_data" in block:
                        source = block.get("source", {})
                        media_type = source.get("media_type", "image/png")
                        data_len = len(str(source.get("data", "")))
                        new_blocks.append(
                            {
                                "type": "text",
                                "text": f"[CHART/IMAGE DOWGRADED TO TEXT: Type={media_type}, Size={data_len} bytes. Visual data omitted to maintain connection stability.]",
                            }
                        )
                    else:
                        new_blocks.append(block)
                else:
                    new_blocks.append(block)
            msg["content"] = new_blocks
    return safe_messages


class ErrorCategory(str, Enum):
    """Broad error category for harness routing, maintaining 100% backward compatibility."""

    CONTEXT_OVERFLOW = "context_overflow"
    RATE_LIMIT = "rate_limit"
    AUTH_ERROR = "auth_error"
    SERVER_ERROR = "server_error"
    OUTPUT_TRUNCATION = "output_truncation"
    THINKING_EXHAUSTION = "thinking_exhaustion"
    CONTENT_REFUSAL = "content_refusal"
    BILLING_EXHAUSTION = "billing_exhaustion"
    DROPPED_TOOL_CALL = "dropped_tool_call"
    MALFORMED_TOOL_ARGS = "malformed_tool_args"
    TRANSIENT_NETWORK = "transient_network"

    REQUOTE = "requote"
    PARTIAL_FILL = "partial_fill"
    MARGIN_INSUFFICIENT = "margin_insufficient"
    BROKER_DISCONNECT = "broker_disconnect"
    DATA_FEED_STALE = "data_feed_stale"
    KILL_SWITCH_ACTIVE = "kill_switch_active"
    INVARIANT_VIOLATION = "invariant_violation"
    SPREAD_TOO_WIDE = "spread_too_wide"
    ORDER_TIMEOUT = "order_timeout"

    UNKNOWN = "unknown"


class RecoveryAction(str, Enum):
    """Actionable mitigation policy assigned by the classifier."""

    RETRY_SAME = "retry_same"
    RETRY_WITH_COMPACTION = "retry_with_compaction"
    RETRY_WITH_REDUCED_EFFORT = "retry_with_reduced_effort"
    ROTATE_CREDENTIAL = "rotate_credential"
    FALLBACK_MODEL = "fallback_model"
    INJECT_NUDGE = "inject_nudge"
    INJECT_CONTINUATION = "inject_continuation"
    REPAIR_AND_RETRY = "repair_and_retry"
    FAIL_PERMANENT = "fail_permanent"
    COOLDOWN_AND_RETRY = "cooldown_and_retry"
    DEGRADE_DEFENSIVE = "degrade_defensive"


@dataclass
class ClassifiedError:
    """Classified error token providing prescriptive recovery instructions."""

    category: ErrorCategory = ErrorCategory.UNKNOWN
    recovery: RecoveryAction = RecoveryAction.RETRY_SAME
    message: str = ""
    retry_delay: float = 0.0
    nudge_text: Optional[str] = None
    max_retries: int = 3
    reason: Optional[FailoverReason] = None
    status_code: Optional[int] = None
    error_code: Optional[str] = None
    raw_exception: Optional[Exception] = None
    should_quarantine_symbol: bool = False
    cooldown_seconds_override: Optional[float] = None
    retryable_override: Optional[bool] = None
    should_compress_override: Optional[bool] = None
    should_rotate_cred_override: Optional[bool] = None
    should_fallback_override: Optional[bool] = None

    def __init__(
        self,
        category: Optional[ErrorCategory] = None,
        recovery: Optional[RecoveryAction] = None,
        message: str = "",
        retry_delay: float = 0.0,
        nudge_text: Optional[str] = None,
        max_retries: int = 3,
        reason: Optional[FailoverReason] = None,
        status_code: Optional[int] = None,
        error_code: Optional[str] = None,
        retryable: Optional[bool] = None,
        should_compress: Optional[bool] = None,
        should_rotate_credential: Optional[bool] = None,
        should_fallback: Optional[bool] = None,
        should_quarantine_symbol: bool = False,
        cooldown_seconds: Optional[Union[int, float]] = None,
        raw_exception: Optional[Exception] = None,
    ):
        self.category = category or ErrorCategory.UNKNOWN
        self.recovery = recovery or RecoveryAction.RETRY_SAME
        self.message = message
        self.retry_delay = retry_delay
        self.nudge_text = nudge_text
        self.max_retries = max_retries
        self.reason = reason
        self.status_code = status_code
        self.error_code = error_code
        self.raw_exception = raw_exception
        self.should_quarantine_symbol = should_quarantine_symbol
        self.cooldown_seconds_override = float(cooldown_seconds) if cooldown_seconds is not None else None
        self.retryable_override = retryable
        self.should_compress_override = should_compress
        self.should_rotate_cred_override = should_rotate_credential
        self.should_fallback_override = should_fallback

    @property
    def retryable(self) -> bool:
        """Whether this error allows any retry attempt."""
        if self.retryable_override is not None:
            return self.retryable_override
        return self.recovery not in (
            RecoveryAction.FAIL_PERMANENT,
            RecoveryAction.DEGRADE_DEFENSIVE,
        )

    @property
    def should_compress(self) -> bool:
        if self.should_compress_override is not None:
            return self.should_compress_override
        return self.recovery == RecoveryAction.RETRY_WITH_COMPACTION or (
            self.reason is not None and getattr(self.reason, "should_compress", False)
        )

    @property
    def should_rotate_cred(self) -> bool:
        if self.should_rotate_cred_override is not None:
            return self.should_rotate_cred_override
        return self.recovery == RecoveryAction.ROTATE_CREDENTIAL

    @property
    def should_rotate_credential(self) -> bool:
        return self.should_rotate_cred

    @property
    def should_fallback_model(self) -> bool:
        if self.should_fallback_override is not None:
            return self.should_fallback_override
        return self.recovery == RecoveryAction.FALLBACK_MODEL

    @property
    def should_fallback(self) -> bool:
        return self.should_fallback_model

    @property
    def is_trading_domain(self) -> bool:
        if self.reason and self.reason.is_trading_domain:
            return True
        return self.category in {
            ErrorCategory.REQUOTE,
            ErrorCategory.PARTIAL_FILL,
            ErrorCategory.MARGIN_INSUFFICIENT,
            ErrorCategory.BROKER_DISCONNECT,
            ErrorCategory.DATA_FEED_STALE,
            ErrorCategory.KILL_SWITCH_ACTIVE,
            ErrorCategory.INVARIANT_VIOLATION,
            ErrorCategory.SPREAD_TOO_WIDE,
            ErrorCategory.ORDER_TIMEOUT,
        }

    @property
    def cooldown_seconds(self) -> float:
        if self.cooldown_seconds_override is not None:
            return self.cooldown_seconds_override
        if self.retry_delay > 0.0:
            return self.retry_delay
        if self.reason and hasattr(self.reason, "backoff_seconds"):
            return self.reason.backoff_seconds
        return 0.0


__all__ = [
    "ClassifiedError",
    "ErrorCategory",
    "RecoveryAction",
    "SURROGATE_PATTERN",
    "fallback_multimodal_to_text",
    "sanitize_unicode_surrogates",
]
