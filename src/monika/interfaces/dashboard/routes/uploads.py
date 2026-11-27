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

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB dashboard upload cap
store_validated_upload: Any = None


def _get_store_validated_upload() -> Any:
    if store_validated_upload is not None:
        return store_validated_upload
    from monika.application.analysis.tools.domain.multimodal_tools import store_validated_upload as _impl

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
    """Validate, EXIF-strip, and persist an uploaded PNG/JPEG/WEBP image (max 10 MiB)."""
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

    try:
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
        logger.warning(f"[Uploads] Failed to decode uploaded image: {exc}")
        raise HTTPException(status_code=400, detail="Invalid or corrupted image payload.") from exc

    return UploadRefResponse(**metadata)
