"""Full statement and branch coverage tests for monika.core.errors.taxonomy."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from monika.core.errors.taxonomy.classifier import ErrorClassifier, _extract_retry_after
from monika.core.errors.taxonomy.models import (
    ClassifiedError,
    ErrorCategory,
    RecoveryAction,
    fallback_multimodal_to_text,
    sanitize_unicode_surrogates,
)
from monika.core.errors.taxonomy.reasons import FailoverReason


def test_taxonomy_models_and_sanitizers() -> None:
    # sanitize_unicode_surrogates across str, dict, list, scalar
    dirty = {"\ud800key": ["ok\udfff", 42]}
    assert sanitize_unicode_surrogates(dirty) == {"key": ["ok", 42]}
    assert sanitize_unicode_surrogates(99) == 99

    # fallback_multimodal_to_text across all block shapes
    msgs = [
        {
            "role": "user",
            "content": [
                {"type": "image", "source": {"media_type": "image/jpeg", "data": "abc"}},
                {"inline_data": {"data": "xyz"}},
                {"type": "text", "text": "hello"},
                "raw_string_block",
            ],
        },
        {"role": "assistant", "content": "plain text"},
    ]
    downgraded = fallback_multimodal_to_text(msgs)
    assert downgraded[0]["content"][0]["type"] == "text"
    assert "image/jpeg" in downgraded[0]["content"][0]["text"]
    assert downgraded[0]["content"][1]["type"] == "text"
    assert downgraded[0]["content"][2] == {"type": "text", "text": "hello"}
    assert downgraded[0]["content"][3] == "raw_string_block"
    assert downgraded[1]["content"] == "plain text"

    # ClassifiedError properties & overrides
    overridden = ClassifiedError(
        category=ErrorCategory.REQUOTE,
        recovery=RecoveryAction.RETRY_SAME,
        retryable=False,
        should_compress=True,
        should_rotate_credential=True,
        should_fallback=True,
        cooldown_seconds=12,
        reason=FailoverReason.REQUOTE,
    )
    assert overridden.retryable is False
    assert overridden.should_compress is True
    assert overridden.should_rotate_cred is True
    assert overridden.should_rotate_credential is True
    assert overridden.should_fallback_model is True
    assert overridden.should_fallback is True
    assert overridden.is_trading_domain is True
    assert overridden.cooldown_seconds == 12.0

    # ClassifiedError fallback branches when overrides are None
    from_reason = ClassifiedError(
        category=ErrorCategory.SPREAD_TOO_WIDE,
        recovery=RecoveryAction.DEGRADE_DEFENSIVE,
        retry_delay=0.0,
        reason=FailoverReason.DATA_FEED_STALE,
    )
    assert from_reason.retryable is False
    assert from_reason.should_compress is False
    assert from_reason.should_rotate_credential is False
    assert from_reason.should_fallback is False
    assert from_reason.is_trading_domain is True
    assert from_reason.cooldown_seconds == FailoverReason.DATA_FEED_STALE.backoff_seconds

    delay_err = ClassifiedError(
        category=ErrorCategory.PARTIAL_FILL, recovery=RecoveryAction.RETRY_SAME, retry_delay=4.5
    )
    assert delay_err.is_trading_domain is True
    assert delay_err.cooldown_seconds == 4.5

    plain_err = ClassifiedError(category=ErrorCategory.UNKNOWN, recovery=RecoveryAction.FAIL_PERMANENT)
    assert plain_err.is_trading_domain is False
    assert plain_err.cooldown_seconds == 0.0


def test_failover_reasons_properties() -> None:
    assert FailoverReason.REQUOTE.is_trading_domain is True
    assert FailoverReason.UNKNOWN.is_trading_domain is False
    assert FailoverReason.AUTH_PERMANENT.should_failover is True
    assert FailoverReason.RATE_LIMIT_API.should_failover is False
    assert FailoverReason.RATE_LIMIT_API.can_failover(is_hot_path=True) is True
    assert FailoverReason.AUTH_PERMANENT.can_failover(is_hot_path=True) is True
    assert FailoverReason.RATE_LIMIT_API.can_failover(is_hot_path=False) is False
    assert FailoverReason.CONTEXT_OVERFLOW.should_compress is True
    assert FailoverReason.OUTPUT_CAP_REACHED.is_output_cap is True
    assert FailoverReason.COMPLETION_CEILING_EXCEEDED.is_completion_ceiling is True
    assert FailoverReason.HARD_QUOTA_EXHAUSTED.is_hard_quota_exhausted is True
    assert FailoverReason.RATE_LIMIT_API.backoff_seconds == 15.0
    assert FailoverReason.UNKNOWN.backoff_seconds == 0.0
    assert FailoverReason.RATE_LIMIT_API.max_retries == 3
    assert FailoverReason.UNKNOWN.max_retries == 0


def test_error_classifier_all_paths() -> None:
    class StatusExc(Exception):
        def __init__(
            self,
            msg: str,
            *,
            status_code: int | None = None,
            headers: dict | None = None,
            response: object | None = None,
        ) -> None:
            super().__init__(msg)
            if status_code is not None:
                self.status_code = status_code
            if headers is not None:
                self.headers = headers
            if response is not None:
                self.response = response

    # _extract_retry_after branches
    assert _extract_retry_after(StatusExc("429", headers={"Retry-After": "12.5"})) == 12.5
    assert _extract_retry_after(StatusExc("429", headers={"other": "1"})) == 30.0
    assert _extract_retry_after(StatusExc("429", response=SimpleNamespace(headers={"retry-after": "bad"}))) == 30.0
    assert _extract_retry_after(Exception("no headers")) == 30.0

    # classify status from exc.response + overflow/ceiling/rate-limit/billing/auth/5xx/content/json/surrogate/multimodal/timeout/unknown
    resp_429 = SimpleNamespace(status_code=429, headers={"retry-after": "7"})
    r429 = ErrorClassifier.classify(StatusExc("limit", response=resp_429))
    assert r429.category == ErrorCategory.RATE_LIMIT and r429.retry_delay == 7.0

    assert (
        ErrorClassifier.classify(StatusExc("max_tokens_exceeded max_completion_tokens: 9000 > 4096")).reason
        == FailoverReason.COMPLETION_CEILING_EXCEEDED
    )
    assert (
        ErrorClassifier.classify(StatusExc("maximum context length", status_code=413)).reason
        == FailoverReason.CONTEXT_OVERFLOW
    )
    assert (
        ErrorClassifier.classify(StatusExc("quota exceeded", status_code=402)).category
        == ErrorCategory.BILLING_EXHAUSTION
    )
    assert (
        ErrorClassifier.classify(StatusExc("billing issue", status_code=403)).category
        == ErrorCategory.BILLING_EXHAUSTION
    )
    assert ErrorClassifier.classify(StatusExc("bad key", status_code=401)).category == ErrorCategory.AUTH_ERROR
    assert (
        ErrorClassifier.classify(StatusExc("server overloaded", status_code=529)).reason
        == FailoverReason.MODEL_OVERLOADED
    )
    assert ErrorClassifier.classify(StatusExc("bad gateway", status_code=502)).reason == FailoverReason.SERVER_ERROR
    assert ErrorClassifier.classify(Exception("content_policy blocked")).category == ErrorCategory.CONTENT_REFUSAL
    assert (
        ErrorClassifier.classify(Exception("json decode error expecting value")).category
        == ErrorCategory.MALFORMED_TOOL_ARGS
    )
    assert ErrorClassifier.classify(Exception("utf-8 surrogate pair")).category == ErrorCategory.MALFORMED_TOOL_ARGS
    assert ErrorClassifier.classify(Exception("unsupported image size")).reason == FailoverReason.PAYLOAD_TOO_LARGE
    assert ErrorClassifier.classify(asyncio.TimeoutError("timed out")).category == ErrorCategory.TRANSIENT_NETWORK
    assert (
        ErrorClassifier.classify(Exception("sk-secret-1234567890abcdef unknown failure")).category
        == ErrorCategory.UNKNOWN
    )

    # _classify_trading_string all trading error classes
    for msg, expected_cat in [
        ("10004 requote", ErrorCategory.REQUOTE),
        ("partial fill detected", ErrorCategory.PARTIAL_FILL),
        ("10019 not enough money", ErrorCategory.MARGIN_INSUFFICIENT),
        ("terminal not responding", ErrorCategory.BROKER_DISCONNECT),
        ("emergency stop kill_switch", ErrorCategory.KILL_SWITCH_ACTIVE),
        ("sl < entry invariant", ErrorCategory.INVARIANT_VIOLATION),
        ("spread too wide", ErrorCategory.SPREAD_TOO_WIDE),
        ("data_feed_stale error", ErrorCategory.DATA_FEED_STALE),
        ("10022 off quotes", ErrorCategory.REQUOTE),
        ("10018 market closed", ErrorCategory.DATA_FEED_STALE),
        ("slippage budget exceeded", ErrorCategory.SPREAD_TOO_WIDE),
    ]:
        assert ErrorClassifier.classify(Exception(msg)).category == expected_cat

    # classify_trading_error branches
    assert ErrorClassifier.classify_trading_error(10004).reason == FailoverReason.REQUOTE
    assert ErrorClassifier.classify_trading_error("10019").reason == FailoverReason.MARGIN_INSUFFICIENT
    assert ErrorClassifier.classify_trading_error(10006).reason == FailoverReason.INVALID_REQUEST
    assert ErrorClassifier.classify_trading_error("order send timeout").reason == FailoverReason.ORDER_TIMEOUT
    assert ErrorClassifier.classify_trading_error("broker_disconnect").reason == FailoverReason.BROKER_DISCONNECT
    assert ErrorClassifier.classify_trading_error(99999).reason == FailoverReason.UNKNOWN

    # classify_response branches
    assert ErrorClassifier.classify_response({"finish_reason": "length", "tool_calls": [{"id": "1"}]}) is not None
    assert ErrorClassifier.classify_response({"stop_reason": "max_tokens", "content": "partial"}) is not None
    assert ErrorClassifier.classify_response({"reasoning": "long chain", "content": "", "tool_calls": []}) is not None
    assert ErrorClassifier.classify_response({"content": "I'll call get_quote next"}) is not None
    assert ErrorClassifier.classify_response({"stop_reason": "stop", "content": "final answer"}) is None
