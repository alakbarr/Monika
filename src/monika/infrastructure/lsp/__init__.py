# ==============================================================================
# Package: monika.infrastructure.lsp
# File: __init__.py
# ==============================================================================

"""
Language Server Protocol (LSP) Service Package.
Provides background stdio language server management and semantic code navigation.
"""

from monika.infrastructure.lsp.models import LspLocation, LspPosition, LspQueryResult, LspRange
from monika.infrastructure.lsp.coordinator import LspService, get_lsp_service

__all__ = [
    "LspLocation",
    "LspPosition",
    "LspRange",
    "LspQueryResult",
    "LspService",
    "get_lsp_service",
]
