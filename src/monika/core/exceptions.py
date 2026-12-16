"""
Core exception taxonomy for Monika quantitative trading platform.
Provides a unified, structured hierarchy for domain, infrastructure, and application errors.
"""

from typing import Any, Dict, Optional


class MonikaError(Exception):
    """Base exception for all domain and operational errors in Monika."""

    def __init__(
        self,
        message: str,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.__class__.__name__
        self.details = details or {}

    def __str__(self) -> str:
        if self.details:
            return f"[{self.code}] {self.message} | Details: {self.details}"
        return f"[{self.code}] {self.message}"

    def to_dict(self) -> dict[str, Any]:
        """Convert exception to structured dict for API responses and telemetry logs."""
        return {
            "error": self.__class__.__name__,
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


class ConfigurationError(MonikaError):
    """Raised when configuration validation, parsing, or hot-reload fails."""

    pass


class RiskViolationError(MonikaError):
    """Raised when a proposed order or system state violates deterministic risk bounds."""

    pass


class KillSwitchActiveError(RiskViolationError):
    """Raised when an operation is blocked due to active emergency kill switch."""

    pass


class ExecutionError(MonikaError):
    """Raised when order submission, modification, or cancellation fails."""

    pass


class BrokerConnectionError(ExecutionError):
    """Raised when connection to broker socket (e.g. MT5, FIX) drops or fails."""

    pass


class BrokerUnavailableError(BrokerConnectionError):
    """Raised when broker transport/session is disconnected or unreachable."""

    pass


class BrokerQueryError(BrokerUnavailableError):
    """Raised when a state-critical broker query fails and must fail closed."""

    pass


class DataIngestionError(MonikaError):
    """Raised when market data scrapers, feeds, or normalizers encounter fatal errors."""

    pass


class DataQualityError(MonikaError):
    """Raised when market data fails integrity, canonical grid, or continuity gates."""

    pass


class ModelInferenceError(MonikaError):
    """Raised when LLM providers, embedding models, or local time-series models fail."""

    pass


class AuthenticationError(MonikaError):
    """Raised when RBAC, API keys, or JWT tokens are invalid or expired."""

    pass


class CircuitBreakerOpenError(MonikaError):
    """Raised when a circuit breaker trips open to prevent cascading failures."""

    pass
