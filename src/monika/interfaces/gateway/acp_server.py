# ==============================================================================
# File: gateway/acp_server.py
# ==============================================================================

"""Thin interface facade delegating to canonical application.services.acp_service."""

from monika.application.services.acp_service import (
    MAX_ACP_WORKERS,
    MAX_AUTH_FAILURES,
    AcpServer,
    run_acp_stdio,
)

__all__ = [
    "AcpServer",
    "MAX_ACP_WORKERS",
    "MAX_AUTH_FAILURES",
    "run_acp_stdio",
]

if __name__ == "__main__":
    raise SystemExit(run_acp_stdio())
