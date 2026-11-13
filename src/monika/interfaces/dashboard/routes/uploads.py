# ==============================================================================
# File: interfaces/dashboard/routes/uploads.py
# Description: Bounded Multimodal Upload Endpoint (EXIF-stripped SpillStore)
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from monika.application.analysis.tools.domain.multimodal_tools import (
    MAX_UPLOAD_BYTES,
    store_validated_upload,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Uploads")

uploads_router = APIRouter(prefix="/api/v1", tags=["Uploads"])


class UploadRefResponse(BaseModel):
    """Structured reference returned after sanitizing and storing an uploaded image."""

    upload_id: str
    locator: str
    mime_type: str
    bytes_total: int
    width: int
    height: int
    sha256: str


@uploads_router.post("/uploads", response_model=UploadRefResponse)
async def upload_image(
    file: Annotated[UploadFile, File(...)],
    session_id: Annotated[str, Form()] = "default",
) -> UploadRefResponse:
    """Validate, EXIF-strip, and persist an uploaded PNG/JPEG/WEBP image (max 10 MiB)."""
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
            store_validated_upload,
            raw_bytes,
            session_id=session_id,
            max_bytes=MAX_UPLOAD_BYTES,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning(f"[Uploads] Failed to decode uploaded image: {exc}")
        raise HTTPException(status_code=400, detail="Invalid or corrupted image payload.") from exc

    return UploadRefResponse(**metadata)
