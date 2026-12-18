"""Failover reason enum and deterministic domain/no-failover policy sets."""

from enum import Enum


class FailoverReason(str, Enum):
    """
    Granular reason for provider failover or trading system recovery.
    Includes 30+ LLM API error causes + MT5 execution exceptions.
    """

    # Provider Auth & Quota
    AUTH = "auth"
    AUTH_TRANSIENT = "auth_transient"
    AUTH_PERMANENT = "auth_permanent"
    AUTH_ERROR = "auth_error"
    BILLING = "billing"
    BILLING_EXHAUSTED = "billing_exhausted"
    BILLING_EXHAUSTION = "billing_exhaustion"
    BILLING_UNVERIFIED = "billing_unverified"
    HARD_QUOTA_EXHAUSTED = "hard_quota_exhausted"
    RATE_LIMIT_API = "rate_limit_api"
    RATE_LIMIT_MODEL = "rate_limit_model"
    RATE_LIMIT = "rate_limit"
    TRANSIENT_RATE_LIMIT = "transient_rate_limit"
    UPSTREAM_RATE_LIMIT = "upstream_rate_limit"
    UPSTREAM_BLOCKED = "upstream_blocked"
    MODEL_ENTITLEMENT = "model_entitlement"

    # Context & Token Limits
    CONTEXT_OVERFLOW = "context_overflow"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    SILENT_OVERFLOW = "silent_overflow"
    LENGTH_STOP_OVERFLOW = "length_stop_overflow"
    OUTPUT_CAP_REACHED = "output_cap_reached"
    COMPLETION_CEILING_EXCEEDED = "completion_ceiling_exceeded"
    OUTPUT_TRUNCATION = "output_truncation"
    THINKING_EXHAUSTION = "thinking_exhaustion"
    THINKING_SIGNATURE = "thinking_signature"
    LONG_CONTEXT_TIER = "long_context_tier"
    OAUTH_LONG_CONTEXT_BETA_FORBIDDEN = "oauth_long_context_beta_forbidden"

    # Model & Network Availability
    OVERLOADED = "overloaded"
    MODEL_OVERLOADED = "model_overloaded"
    MODEL_NOT_FOUND = "model_not_found"
    MODEL_UNAVAILABLE = "unavailable"
    INVALID_REQUEST = "invalid_request"
    TIMEOUT = "timeout"
    NETWORK_TIMEOUT = "network_timeout"
    NETWORK_CONNECTION = "connection"
    CONNECTION_LOST = "connection_lost"
    SSL_CERT_VERIFICATION = "ssl_cert_verification"
    TRANSIENT_NETWORK = "transient_network"
    CONTENT_FILTERED = "content_filtered"
    CONTENT_REFUSAL = "content_refusal"
    PROVIDER_POLICY_BLOCKED = "provider_policy_blocked"
    CONTENT_POLICY_BLOCKED = "content_policy_blocked"
    SERVER_ERROR = "server_error"

    # Tool Calling & Formatting
    ROLE_ALTERNATION = "role_alternation"
    IMAGE_TOO_LARGE = "image_too_large"
    IMAGE_CORRUPT = "image_corrupt"
    DROPPED_TOOL_CALL = "dropped_tool_call"
    MALFORMED_TOOL_ARGS = "malformed_tool_args"
    FORMAT_ERROR = "format_error"
    INVALID_ENCRYPTED_CONTENT = "invalid_encrypted_content"
    MULTIMODAL_TOOL_CONTENT_UNSUPPORTED = "multimodal_tool_content_unsupported"
    REASONING_MANDATORY = "reasoning_mandatory"
    LLAMA_CPP_GRAMMAR_PATTERN = "llama_cpp_grammar_pattern"

    # Trading Domain Specific (MT5 Execution & Risk)
    REQUOTE = "requote"
    OFF_QUOTES = "off_quotes"
    PARTIAL_FILL = "partial_fill"
    BROKER_MARGIN_CALL = "broker_margin_call"
    MARGIN_CALL_RISK = "margin_call_risk"
    MARGIN_INSUFFICIENT = "margin_insufficient"
    INSUFFICIENT_MARGIN = "insufficient_margin"
    BROKER_DISCONNECT = "broker_disconnect"
    BROKER_DISCONNECTED = "broker_disconnected"
    DATA_FEED_STALE = "data_feed_stale"
    MARKET_DATA_STALE = "market_data_stale"
    MARKET_CLOSED = "market_closed"
    PRICE_SLIPPAGE_EXCEEDED = "price_slippage_exceeded"
    KILL_SWITCH_ACTIVE = "kill_switch_active"
    INVARIANT_VIOLATION = "invariant_violation"
    SPREAD_TOO_WIDE = "spread_too_wide"
    ORDER_TIMEOUT = "order_timeout"

    INTERNAL_CLIENT_ERROR = "internal_client_error"
    UNKNOWN = "unknown"

    @property
    def is_trading_domain(self) -> bool:
        """Check if error originates from trading domain / broker layer."""
        return self in _TRADING_DOMAIN_REASONS

    @property
    def should_failover(self) -> bool:
        """Whether this error warrants trying a different LLM model."""
        return self not in _NO_FAILOVER_REASONS

    def can_failover(self, is_hot_path: bool = False) -> bool:
        """Whether this error warrants trying a different model, accounting for hot-path zero-downtime urgency."""
        if is_hot_path and self in (
            FailoverReason.RATE_LIMIT_API,
            FailoverReason.RATE_LIMIT_MODEL,
            FailoverReason.RATE_LIMIT,
            FailoverReason.TRANSIENT_RATE_LIMIT,
            FailoverReason.UPSTREAM_RATE_LIMIT,
            FailoverReason.OVERLOADED,
            FailoverReason.MODEL_OVERLOADED,
            FailoverReason.UPSTREAM_BLOCKED,
            FailoverReason.MODEL_ENTITLEMENT,
            FailoverReason.THINKING_SIGNATURE,
        ):
            return True
        return self.should_failover

    @property
    def should_compress(self) -> bool:
        """Whether to compact context instead of failover."""
        return self in {
            FailoverReason.CONTEXT_OVERFLOW,
            FailoverReason.PAYLOAD_TOO_LARGE,
            FailoverReason.SILENT_OVERFLOW,
            FailoverReason.LENGTH_STOP_OVERFLOW,
            FailoverReason.IMAGE_TOO_LARGE,
        }

    @property
    def is_output_cap(self) -> bool:
        return self in (FailoverReason.OUTPUT_CAP_REACHED, FailoverReason.LENGTH_STOP_OVERFLOW)

    @property
    def is_completion_ceiling(self) -> bool:
        return self == FailoverReason.COMPLETION_CEILING_EXCEEDED

    @property
    def is_hard_quota_exhausted(self) -> bool:
        return self in (
            FailoverReason.HARD_QUOTA_EXHAUSTED,
            FailoverReason.BILLING,
            FailoverReason.BILLING_EXHAUSTED,
            FailoverReason.BILLING_EXHAUSTION,
        )

    @property
    def backoff_seconds(self) -> float:
        _MAP = {
            FailoverReason.RATE_LIMIT_API: 15.0,
            FailoverReason.RATE_LIMIT_MODEL: 60.0,
            FailoverReason.RATE_LIMIT: 15.0,
            FailoverReason.TRANSIENT_RATE_LIMIT: 15.0,
            FailoverReason.UPSTREAM_RATE_LIMIT: 20.0,
            FailoverReason.OVERLOADED: 10.0,
            FailoverReason.MODEL_OVERLOADED: 10.0,
            FailoverReason.TIMEOUT: 5.0,
            FailoverReason.NETWORK_TIMEOUT: 5.0,
            FailoverReason.NETWORK_CONNECTION: 5.0,
            FailoverReason.CONNECTION_LOST: 5.0,
            FailoverReason.TRANSIENT_NETWORK: 3.0,
            FailoverReason.SERVER_ERROR: 10.0,
            FailoverReason.CONTENT_FILTERED: 2.0,
            FailoverReason.CONTENT_REFUSAL: 0.0,
            FailoverReason.PROVIDER_POLICY_BLOCKED: 0.0,
            FailoverReason.CONTENT_POLICY_BLOCKED: 0.0,
            FailoverReason.INVALID_REQUEST: 0.0,
            FailoverReason.AUTH: 0.0,
            FailoverReason.AUTH_TRANSIENT: 5.0,
            FailoverReason.AUTH_PERMANENT: 0.0,
            FailoverReason.AUTH_ERROR: 0.0,
            FailoverReason.BILLING: 0.0,
            FailoverReason.BILLING_EXHAUSTED: 0.0,
            FailoverReason.BILLING_EXHAUSTION: 0.0,
            FailoverReason.BILLING_UNVERIFIED: 0.0,
            FailoverReason.HARD_QUOTA_EXHAUSTED: 0.0,
            FailoverReason.MODEL_NOT_FOUND: 0.0,
            FailoverReason.MODEL_UNAVAILABLE: 5.0,
            FailoverReason.SSL_CERT_VERIFICATION: 0.0,
            FailoverReason.LONG_CONTEXT_TIER: 0.0,
            FailoverReason.OAUTH_LONG_CONTEXT_BETA_FORBIDDEN: 0.0,
            FailoverReason.SILENT_OVERFLOW: 0.0,
            FailoverReason.LENGTH_STOP_OVERFLOW: 0.0,
            FailoverReason.OUTPUT_CAP_REACHED: 0.0,
            FailoverReason.COMPLETION_CEILING_EXCEEDED: 0.0,
            FailoverReason.UPSTREAM_BLOCKED: 30.0,
            FailoverReason.IMAGE_TOO_LARGE: 0.0,
            FailoverReason.IMAGE_CORRUPT: 0.0,
            FailoverReason.ROLE_ALTERNATION: 0.0,
            FailoverReason.FORMAT_ERROR: 0.0,
            FailoverReason.INVALID_ENCRYPTED_CONTENT: 0.0,
            FailoverReason.MULTIMODAL_TOOL_CONTENT_UNSUPPORTED: 0.0,
            FailoverReason.REASONING_MANDATORY: 0.0,
            FailoverReason.LLAMA_CPP_GRAMMAR_PATTERN: 0.0,
            FailoverReason.THINKING_SIGNATURE: 0.0,
            FailoverReason.MODEL_ENTITLEMENT: 0.0,
            FailoverReason.REQUOTE: 1.0,
            FailoverReason.OFF_QUOTES: 1.0,
            FailoverReason.PARTIAL_FILL: 2.0,
            FailoverReason.BROKER_MARGIN_CALL: 0.0,
            FailoverReason.MARGIN_CALL_RISK: 0.0,
            FailoverReason.MARGIN_INSUFFICIENT: 0.0,
            FailoverReason.INSUFFICIENT_MARGIN: 0.0,
            FailoverReason.BROKER_DISCONNECT: 5.0,
            FailoverReason.BROKER_DISCONNECTED: 5.0,
            FailoverReason.DATA_FEED_STALE: 10.0,
            FailoverReason.MARKET_DATA_STALE: 10.0,
            FailoverReason.MARKET_CLOSED: 0.0,
            FailoverReason.PRICE_SLIPPAGE_EXCEEDED: 2.0,
            FailoverReason.KILL_SWITCH_ACTIVE: 0.0,
            FailoverReason.INVARIANT_VIOLATION: 0.0,
            FailoverReason.SPREAD_TOO_WIDE: 15.0,
            FailoverReason.ORDER_TIMEOUT: 2.0,
        }
        return _MAP.get(self, 0.0)

    @property
    def max_retries(self) -> int:
        _MAP = {
            FailoverReason.RATE_LIMIT_API: 3,
            FailoverReason.RATE_LIMIT_MODEL: 2,
            FailoverReason.RATE_LIMIT: 3,
            FailoverReason.TRANSIENT_RATE_LIMIT: 3,
            FailoverReason.UPSTREAM_RATE_LIMIT: 1,
            FailoverReason.OVERLOADED: 3,
            FailoverReason.MODEL_OVERLOADED: 3,
            FailoverReason.TIMEOUT: 2,
            FailoverReason.NETWORK_TIMEOUT: 2,
            FailoverReason.NETWORK_CONNECTION: 2,
            FailoverReason.CONNECTION_LOST: 2,
            FailoverReason.TRANSIENT_NETWORK: 3,
            FailoverReason.CONTEXT_OVERFLOW: 1,
            FailoverReason.PAYLOAD_TOO_LARGE: 1,
            FailoverReason.SILENT_OVERFLOW: 1,
            FailoverReason.LENGTH_STOP_OVERFLOW: 1,
            FailoverReason.OUTPUT_CAP_REACHED: 0,
            FailoverReason.COMPLETION_CEILING_EXCEEDED: 1,
            FailoverReason.AUTH_TRANSIENT: 1,
            FailoverReason.AUTH_PERMANENT: 0,
            FailoverReason.AUTH_ERROR: 0,
            FailoverReason.AUTH: 0,
            FailoverReason.BILLING: 0,
            FailoverReason.BILLING_EXHAUSTED: 0,
            FailoverReason.BILLING_EXHAUSTION: 0,
            FailoverReason.BILLING_UNVERIFIED: 0,
            FailoverReason.HARD_QUOTA_EXHAUSTED: 0,
            FailoverReason.MODEL_NOT_FOUND: 0,
            FailoverReason.MODEL_UNAVAILABLE: 1,
            FailoverReason.SSL_CERT_VERIFICATION: 0,
            FailoverReason.LONG_CONTEXT_TIER: 0,
            FailoverReason.OAUTH_LONG_CONTEXT_BETA_FORBIDDEN: 0,
            FailoverReason.SERVER_ERROR: 2,
            FailoverReason.CONTENT_FILTERED: 1,
            FailoverReason.CONTENT_REFUSAL: 0,
            FailoverReason.PROVIDER_POLICY_BLOCKED: 0,
            FailoverReason.CONTENT_POLICY_BLOCKED: 0,
            FailoverReason.INVALID_REQUEST: 0,
            FailoverReason.UPSTREAM_BLOCKED: 1,
            FailoverReason.IMAGE_TOO_LARGE: 1,
            FailoverReason.IMAGE_CORRUPT: 0,
            FailoverReason.ROLE_ALTERNATION: 1,
            FailoverReason.FORMAT_ERROR: 0,
            FailoverReason.INVALID_ENCRYPTED_CONTENT: 0,
            FailoverReason.MULTIMODAL_TOOL_CONTENT_UNSUPPORTED: 0,
            FailoverReason.REASONING_MANDATORY: 0,
            FailoverReason.LLAMA_CPP_GRAMMAR_PATTERN: 0,
            FailoverReason.THINKING_SIGNATURE: 0,
            FailoverReason.MODEL_ENTITLEMENT: 0,
            FailoverReason.REQUOTE: 2,
            FailoverReason.OFF_QUOTES: 2,
            FailoverReason.PARTIAL_FILL: 1,
            FailoverReason.BROKER_MARGIN_CALL: 0,
            FailoverReason.MARGIN_CALL_RISK: 0,
            FailoverReason.MARGIN_INSUFFICIENT: 0,
            FailoverReason.INSUFFICIENT_MARGIN: 0,
            FailoverReason.BROKER_DISCONNECT: 2,
            FailoverReason.BROKER_DISCONNECTED: 2,
            FailoverReason.DATA_FEED_STALE: 1,
            FailoverReason.MARKET_DATA_STALE: 1,
            FailoverReason.MARKET_CLOSED: 0,
            FailoverReason.PRICE_SLIPPAGE_EXCEEDED: 1,
            FailoverReason.KILL_SWITCH_ACTIVE: 0,
            FailoverReason.INVARIANT_VIOLATION: 0,
            FailoverReason.SPREAD_TOO_WIDE: 2,
            FailoverReason.ORDER_TIMEOUT: 1,
        }
        return _MAP.get(self, 0)


_TRADING_DOMAIN_REASONS = frozenset(
    {
        FailoverReason.REQUOTE,
        FailoverReason.OFF_QUOTES,
        FailoverReason.PARTIAL_FILL,
        FailoverReason.BROKER_MARGIN_CALL,
        FailoverReason.MARGIN_CALL_RISK,
        FailoverReason.MARGIN_INSUFFICIENT,
        FailoverReason.INSUFFICIENT_MARGIN,
        FailoverReason.BROKER_DISCONNECT,
        FailoverReason.BROKER_DISCONNECTED,
        FailoverReason.DATA_FEED_STALE,
        FailoverReason.MARKET_DATA_STALE,
        FailoverReason.MARKET_CLOSED,
        FailoverReason.PRICE_SLIPPAGE_EXCEEDED,
        FailoverReason.KILL_SWITCH_ACTIVE,
        FailoverReason.INVARIANT_VIOLATION,
        FailoverReason.SPREAD_TOO_WIDE,
        FailoverReason.ORDER_TIMEOUT,
    }
)

_NO_FAILOVER_REASONS = frozenset(
    {
        FailoverReason.CONTEXT_OVERFLOW,
        FailoverReason.PAYLOAD_TOO_LARGE,
        FailoverReason.SILENT_OVERFLOW,
        FailoverReason.LENGTH_STOP_OVERFLOW,
        FailoverReason.OUTPUT_CAP_REACHED,
        FailoverReason.COMPLETION_CEILING_EXCEEDED,
        FailoverReason.OUTPUT_TRUNCATION,
        FailoverReason.THINKING_EXHAUSTION,
        FailoverReason.DROPPED_TOOL_CALL,
        FailoverReason.MALFORMED_TOOL_ARGS,
        FailoverReason.RATE_LIMIT_API,
        FailoverReason.RATE_LIMIT,
        FailoverReason.TRANSIENT_RATE_LIMIT,
        FailoverReason.MODEL_OVERLOADED,
        FailoverReason.OVERLOADED,
        FailoverReason.NETWORK_TIMEOUT,
        FailoverReason.TIMEOUT,
        FailoverReason.NETWORK_CONNECTION,
        FailoverReason.CONNECTION_LOST,
        FailoverReason.TRANSIENT_NETWORK,
        FailoverReason.CONTENT_FILTERED,
        FailoverReason.SERVER_ERROR,
        FailoverReason.INVALID_REQUEST,
        FailoverReason.IMAGE_TOO_LARGE,
        FailoverReason.ROLE_ALTERNATION,
        FailoverReason.SSL_CERT_VERIFICATION,
    }
    | _TRADING_DOMAIN_REASONS
)

__all__ = ["FailoverReason", "_NO_FAILOVER_REASONS", "_TRADING_DOMAIN_REASONS"]
