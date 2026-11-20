# ==============================================================================
# Package: monika.infrastructure.lsp
# File: lsp_service.py
# ==============================================================================

"""
Language Server Protocol (LSP) Engine & Client Coordinator facade.
Delegates models, transport process, AST fallback, and service coordination
to dedicated submodules inside `monika.infrastructure.lsp`.
"""

from monika.infrastructure.lsp.client_process import LspClientProcess
from monika.infrastructure.lsp.coordinator import (
    _GLOBAL_LSP_SERVICE,
    LspService,
    get_lsp_service,
)
from monika.infrastructure.lsp.models import (
    LspLocation,
    LspPosition,
    LspQueryResult,
    LspRange,
    _MAX_CONTENT_LENGTH_BYTES,
    _MAX_FILE_BYTES,
    _MAX_HEADER_LINES,
    _MAX_OPENED_FILES,
    _MAX_RESTART_BACKOFF_SECONDS,
    path_to_uri,
    read_bounded_text as _read_bounded_text,
    to_lsp_position as _to_lsp_position,
    uri_to_path,
    validate_workspace_file as _validate_workspace_file,
)

__all__ = [
    "LspClientProcess",
    "LspLocation",
    "LspPosition",
    "LspQueryResult",
    "LspRange",
    "LspService",
    "_GLOBAL_LSP_SERVICE",
    "_MAX_CONTENT_LENGTH_BYTES",
    "_MAX_FILE_BYTES",
    "_MAX_HEADER_LINES",
    "_MAX_OPENED_FILES",
    "_MAX_RESTART_BACKOFF_SECONDS",
    "_read_bounded_text",
    "_to_lsp_position",
    "_validate_workspace_file",
    "get_lsp_service",
    "path_to_uri",
    "uri_to_path",
]
