# ==============================================================================
# Package: monika.infrastructure.lsp
# File: __init__.py
# ==============================================================================

"""
Language Server Protocol (LSP) Service Package.
Provides background stdio language server management and semantic code navigation.
"""

from monika.infrastructure.lsp.lsp_service import (
    LspLocation,
    LspPosition,
    LspQueryResult,
    LspRange,
    LspService,
    get_lsp_service,
)

__all__ = [
    "LspLocation",
    "LspPosition",
    "LspRange",
    "LspQueryResult",
    "LspService",
    "get_lsp_service",
]
