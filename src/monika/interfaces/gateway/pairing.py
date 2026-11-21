# ==============================================================================
# File: gateway/pairing.py
# ==============================================================================

"""Thin interface facade delegating to canonical application.services.pairing_service."""

from monika.application.services.pairing_service import (
    DEFAULT_PAIRED_USERS_STORE,
    ActivePairingRequest,
    PairedUserRecord,
    PairingManager,
    get_pairing_manager,
    reset_pairing_manager,
)

__all__ = [
    "DEFAULT_PAIRED_USERS_STORE",
    "ActivePairingRequest",
    "PairedUserRecord",
    "PairingManager",
    "get_pairing_manager",
    "reset_pairing_manager",
]
