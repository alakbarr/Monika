# ==============================================================================
# File: interfaces/gateway/schemas.py
# Description: Gateway & Webhook Ingress Pydantic Response Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class _GatewayBaseSchema(BaseModel):
    """Fail-closed gateway schema with camel/snake population."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class GatewayHealthResponse(_GatewayBaseSchema):
    status: str
    service: str
    version: str
    two_plane_fortress: str
    timestamp: float


class GatewayModelItem(_GatewayBaseSchema):
    id: str
    object: str = "model"
    owned_by: str


class GatewayModelsResponse(_GatewayBaseSchema):
    object: str = "list"
    data: List[GatewayModelItem] = Field(default_factory=list)


class ChatCompletionChoiceMessage(_GatewayBaseSchema):
    role: str
    content: str


class ChatCompletionChoice(_GatewayBaseSchema):
    index: int
    message: ChatCompletionChoiceMessage
    finish_reason: str = "stop"


class ChatCompletionResponse(_GatewayBaseSchema):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: List[ChatCompletionChoice]
    usage: Optional[Dict[str, Any]] = None


class WebhookSignalSummary(_GatewayBaseSchema):
    symbol: Optional[str] = None
    direction: Optional[str] = None
    volume: Optional[float] = None
    price: Optional[float] = None
    sl: Optional[float] = None
    tp: Optional[float] = None


class WebhookIngressResponse(_GatewayBaseSchema):
    status: str
    result: str
    event_id: Optional[str] = None
    message: str = ""
    signal: Optional[WebhookSignalSummary] = None
