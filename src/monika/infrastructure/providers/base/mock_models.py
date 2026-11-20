"""Anthropic-compatible response and content-block wrappers shared across providers."""

from typing import Any, Optional


class MockBlock(dict):
    """Blok konten respons yang kompatibel dengan format Anthropic."""

    def __init__(
        self,
        type: str,
        text: Optional[str] = None,
        name: Optional[str] = None,
        input: Optional[Any] = None,
        id: Optional[str] = None,
        thought: Optional[bool] = None,
        thought_signature: Optional[str] = None,
        thoughtSignature: Optional[str] = None,
        **kwargs: Any,
    ):
        super().__init__()
        self["type"] = type
        if text is not None:
            self["text"] = text
        if name is not None:
            self["name"] = name
        if input is not None:
            self["input"] = input
        if id is not None:
            self["id"] = id
        if thought is not None:
            self["thought"] = thought
        if thought_signature is not None:
            self["thought_signature"] = thought_signature
        if thoughtSignature is not None:
            self["thoughtSignature"] = thoughtSignature
        for k, v in kwargs.items():
            if v is not None:
                self[k] = v

    @property
    def type(self):
        return self.get("type")

    @property
    def text(self):
        return self.get("text")

    @property
    def name(self):
        return self.get("name")

    @property
    def input(self):
        return self.get("input")

    @property
    def id(self):
        return self.get("id")


class MockResponse:
    """Response wrapper yang kompatibel dengan format Anthropic."""

    is_paid: bool = False

    def __init__(
        self,
        content=None,
        stop_reason="end_turn",
        input_tokens: int = 0,
        output_tokens: int = 0,
        thinking_tokens: int = 0,
        cached_tokens: int = 0,
        cache_creation_tokens: int = 0,
        reasoning_items: Optional[list[dict[str, Any]]] = None,
    ):
        self.content = content if content is not None else []
        self.stop_reason = stop_reason
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.thinking_tokens = thinking_tokens
        self.cached_tokens = cached_tokens
        self.cache_creation_tokens = cache_creation_tokens
        self.is_paid = False
        self.reasoning_items: list[dict[str, Any]] = list(reasoning_items) if reasoning_items else []

        class Usage:
            input_tokens: int = 0
            output_tokens: int = 0
            thinking_tokens: int = 0
            cache_creation_input_tokens: int = 0
            cache_read_input_tokens: int = 0

        self.usage = Usage()
        self.usage.input_tokens = input_tokens
        self.usage.output_tokens = output_tokens
        self.usage.thinking_tokens = thinking_tokens
        self.usage.cache_creation_input_tokens = cache_creation_tokens
        self.usage.cache_read_input_tokens = cached_tokens


__all__ = ["MockBlock", "MockResponse"]
