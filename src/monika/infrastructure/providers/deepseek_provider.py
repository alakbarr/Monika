import logging
import os
from typing import Optional

from monika.core.security.credential_vault import vault
from monika.infrastructure.providers.base_provider import resolve_catalog_api_key, resolve_provider_runtime_config
from monika.infrastructure.providers.openai_provider import OpenAIProvider, validate_provider_base_url

logger = logging.getLogger(__name__)


class DeepSeekProvider(OpenAIProvider):
    """
    Provider untuk model DeepSeek.
    Menggunakan OpenAI library karena API DeepSeek kompatibel dengan OpenAI.
    """

    def __init__(
        self,
        model: str,
        max_tokens: int = 2048,
        api_key: Optional[str] = None,
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        **kwargs,
    ):
        clean_model = model[len("deepseek/") :] if model.lower().startswith("deepseek/") else model
        ds_cfg = resolve_provider_runtime_config(settings, "deepseek")
        resolved_base_url = validate_provider_base_url(
            kwargs.get("base_url")
            or os.getenv("DEEPSEEK_BASE_URL")
            or ds_cfg.get("base_url")
            or "https://api.deepseek.com/v1"
        )
        resolved_api_key = resolve_catalog_api_key(
            "deepseek",
            explicit_key=api_key,
            settings=settings,
            fallback_envs=("DEEPSEEK_API_KEY",),
        )
        super().__init__(
            clean_model,
            max_tokens=max_tokens,
            api_key=resolved_api_key,
            settings=settings,
            temperature=temperature,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            provider_name="deepseek",
            init_client=False,
            resolve_openai_env_key=False,
            **kwargs,
        )
        self.raw_model_name = model
        self.provider_name = "deepseek"
        self._is_deepseek = True
        self.api_key = resolved_api_key
        self.base_url = resolved_base_url
        self.kwargs = kwargs
        if self.api_key:
            try:
                from openai import AsyncOpenAI

                timeout = float(ds_cfg.get("timeout_seconds", 360.0))
                explicit_retries = kwargs.get("max_retries")
                max_retries = int(explicit_retries if explicit_retries is not None else ds_cfg.get("max_retries", 0))
                self.client = AsyncOpenAI(
                    api_key=self.api_key, base_url=self.base_url, timeout=timeout, max_retries=max_retries
                )
            except ImportError:
                logger.warning("OpenAI package not installed. Run `pip install openai`.")
                self.client = None
        else:
            self.client = None
            logger.warning("No DEEPSEEK_API_KEY configured. DeepSeek client not initialized.")

    def get_session_affinity_headers(
        self, session_id: Optional[str] = None, is_compaction: bool = False
    ) -> dict[str, str]:
        """Returns session affinity headers for DeepSeek KV-cache routing and compaction."""
        headers: dict[str, str] = {}
        if session_id:
            headers["x-monika-session-id"] = str(session_id)
        if is_compaction:
            headers["x-monika-compact"] = "1"
        return headers
