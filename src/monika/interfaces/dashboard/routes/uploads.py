# ==============================================================================
# File: interfaces/dashboard/routes/uploads.py
# Description: Bounded Multimodal Upload Endpoint (EXIF-stripped SpillStore)
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.schemas import UploadRefResponse

logger = logging.getLogger("TradingAgent.DashboardAPI.Uploads")

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB dashboard image upload cap
store_validated_upload: Any = None
store_validated_document: Any = None


def _get_store_validated_upload() -> Any:
    if store_validated_upload is not None:
        return store_validated_upload
    from monika.application.analysis.tools.domain.multimodal_tools import store_validated_upload as _impl

    return _impl


def _get_store_validated_document() -> Any:
    if store_validated_document is not None:
        return store_validated_document
    from monika.application.analysis.tools.domain.document_parser import store_validated_document_upload as _impl

    return _impl


uploads_router = APIRouter(
    prefix="/api/v1",
    tags=["Uploads"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


@uploads_router.post("/uploads", response_model=UploadRefResponse)
@require_role(Role.OPERATOR)
async def upload_image(
    request: Request,
    file: Annotated[UploadFile, File(...)],
    session_id: Annotated[str, Form()] = "default",
) -> UploadRefResponse:
    """Validate and persist an uploaded image (EXIF-stripped) or ZIP-bomb-guarded document into SpillStore."""
    safe_session_id = re.sub(r"[^a-zA-Z0-9_.:-]", "", session_id)[:64] or "default"
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Upload exceeds maximum allowed size of {MAX_UPLOAD_BYTES} bytes.",
            )
        chunks.append(chunk)

    raw_bytes = b"".join(chunks)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    from monika.application.analysis.tools.domain.document_parser import (
        MAX_DOCUMENT_BYTES,
        PARSE_TIMEOUT_SECONDS,
        SUPPORTED_DOC_EXTENSIONS,
        normalize_document_extension,
    )

    filename = str(getattr(file, "filename", None) or "upload")
    content_type = getattr(file, "content_type", None)
    ext = normalize_document_extension(filename, mime_type=content_type)

    try:
        if ext == ".xls" or ext in SUPPORTED_DOC_EXTENSIONS:
            doc_cap = min(MAX_UPLOAD_BYTES, MAX_DOCUMENT_BYTES)
            async with asyncio.timeout(PARSE_TIMEOUT_SECONDS):
                metadata = await asyncio.to_thread(
                    _get_store_validated_document(),
                    raw_bytes,
                    filename=filename,
                    mime_type=content_type,
                    session_id=safe_session_id,
                    max_bytes=doc_cap,
                )
        else:
            metadata = await asyncio.to_thread(
                _get_store_validated_upload(),
                raw_bytes,
                session_id=safe_session_id,
                max_bytes=MAX_UPLOAD_BYTES,
            )
    except ValueError as exc:
        from monika.core.security.log_redactor import redact_sensitive_text

        raise HTTPException(status_code=400, detail=redact_sensitive_text(str(exc))) from exc
    except Exception as exc:
        logger.warning(f"[Uploads] Failed to decode uploaded payload: {exc}")
        raise HTTPException(status_code=400, detail="Invalid or corrupted uploaded file payload.") from exc

    return UploadRefResponse(**metadata)
