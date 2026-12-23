"""
Gemini Embedding Generation Service.
Generates dense vector embeddings using Google Gemini Embedding API (Gemini Embedding 2: gemini-embedding-2).
"""

import logging
import os
from typing import Any, List, Literal, Optional

from monika.infrastructure.llm.rate_limiting.http_retry import fetch_with_retry

logger = logging.getLogger("TradingAgent.Embedding")

GEMINI_EMBEDDING_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_EMBEDDING_MODEL = "gemini-embedding-2"
LEGACY_MODEL_MIGRATIONS = {
    "text-embedding-004": "gemini-embedding-2",
    "gemini-embedding-2-preview": "gemini-embedding-2",
}


def format_gemini_embedding_text(
    text: str,
    *,
    purpose: Literal["query", "document", "raw"] = "raw",
    task_label: str = "search result",
    title: Optional[str] = None,
) -> str:
    """Format text using official Gemini Embedding 2 asymmetric retrieval prefixes."""
    clean = str(text or "").strip()
    if not clean or purpose == "raw":
        return clean
    if purpose == "query":
        eff_task = str(task_label or "search result").strip() or "search result"
        return f"task: {eff_task} | query: {clean}"
    clean_title = str(title or "").strip() or "none"
    return f"title: {clean_title} | text: {clean}"


async def generate_gemini_embedding(
    text: str,
    model: Optional[str] = None,
    settings: Optional[dict] = None,
    api_key: Optional[str] = None,
    output_dimensionality: Optional[int] = 768,
    purpose: Literal["query", "document", "raw"] = "raw",
    task_label: str = "search result",
    title: Optional[str] = None,
) -> Optional[List[float]]:
    """
    Generate dense vector embedding using Gemini Embedding API (Gemini Embedding 2).
    Returns list of floats (typically 768 dimensions with output_dimensionality=768), or None if unavailable.
    """
    if not text or not text.strip():
        return None

    candidate_keys: list[str] = []
    tier = "free"
    if api_key:
        candidate_keys = [api_key]
    else:
        try:
            from monika.infrastructure.credentials.credential_pool import get_credential_pool

            pool = get_credential_pool()
            pools_map = getattr(pool, "_pools", None)
            if isinstance(pools_map, dict):
                candidate_keys = [
                    kh.key
                    for kh in pools_map.get("gemini", [])
                    if kh.is_active and getattr(kh, "tier", "default") in ("free", "default")
                ]
            if not candidate_keys:
                k = pool.get_key("gemini")
                if k:
                    candidate_keys = [k]
        except Exception as exc:
            logger.debug("CredentialPool gemini key lookup skipped: %s", exc)

        if not candidate_keys:
            env_single = os.getenv("GEMINI_API_KEY", "").strip()
            if env_single:
                candidate_keys = [env_single]
        if not candidate_keys:
            try:
                from monika.infrastructure.database.cost_tracker import CostTracker

                budget_paused = bool(CostTracker.is_budget_paused_cached())
            except Exception:
                budget_paused = True
            if not budget_paused:
                paid = os.getenv("GEMINI_PAID_API_KEY", "").strip()
                if paid:
                    candidate_keys = [paid]
                    tier = "paid"

    if not candidate_keys:
        logger.debug("[Embedding] No Gemini API key available for embedding.")
        return None

    model_from_settings = None
    if settings:
        llm_cfg = settings.get("llm")
        if isinstance(llm_cfg, dict):
            model_from_settings = llm_cfg.get("embedding_model")
        if not model_from_settings:
            model_from_settings = settings.get("embedding_model")

    target_model = (
        model
        or (str(model_from_settings) if model_from_settings else None)
        or os.getenv("GEMINI_EMBEDDING_MODEL")
        or DEFAULT_EMBEDDING_MODEL
    )

    # Strip model prefix if passed like models/gemini-embedding-001
    clean_model = target_model.split("/")[-1]

    # Auto-migrate deprecated/retired embedding models via UDMC catalog + legacy fallback
    try:
        from monika.core.models.resolver import resolve_wire_model
        from monika.core.models.store import ModelCatalogStore

        migrated_udmc = resolve_wire_model("gemini", clean_model, ModelCatalogStore.get_instance().get_snapshot())
        if migrated_udmc and migrated_udmc != clean_model:
            clean_model = migrated_udmc
    except (OSError, ValueError, RuntimeError) as exc:
        logger.debug("Optional UDMC embedding alias resolution skipped: %s", exc)

    if clean_model in LEGACY_MODEL_MIGRATIONS:
        migrated_model = LEGACY_MODEL_MIGRATIONS[clean_model]
        logger.debug(f"[Embedding] Migrating deprecated model '{clean_model}' to '{migrated_model}'")
        clean_model = migrated_model

    url = f"{GEMINI_EMBEDDING_BASE_URL}/{clean_model}:embedContent"

    # Format with official Gemini Embedding 2 prefix when purpose != 'raw', bounded to 8000 chars
    formatted_text = format_gemini_embedding_text(
        text[:7800].strip(),
        purpose=purpose,
        task_label=task_label,
        title=title,
    )
    payload: dict[str, Any] = {"content": {"parts": [{"text": formatted_text[:8000]}]}}
    effective_dim = output_dimensionality
    if effective_dim is None and settings:
        dim_val = settings.get("embedding_dimensions")
        if dim_val is not None:
            try:
                effective_dim = int(dim_val)
            except (ValueError, TypeError) as exc:
                logger.debug("Ignoring invalid embedding dimension %r: %s", dim_val, exc)

    if effective_dim is not None:
        payload["outputDimensionality"] = int(effective_dim)

    from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
        GeminiQuotaExhaustedError,
        estimate_gemini_payload_tokens,
    )
    from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
    from monika.infrastructure.providers.gemini.auth_cooldown import execute_with_gemini_lease

    est_tokens = estimate_gemini_payload_tokens(payload)

    async def _attempt_embed(k: str, _lease: Any) -> tuple[Any, int, int, int, int]:
        headers: dict[str, str] = {}
        if k.startswith("ya29."):
            headers["Authorization"] = f"Bearer {k}"
        else:
            headers["x-goog-api-key"] = k
        data = await fetch_with_retry(
            url=url,
            method="POST",
            headers=headers,
            json=payload,
            max_retries=1,
            base_delay=1.0,
            timeout=15,
            raise_on_429=True,
            return_error_info=True,
            use_public_session=False,
        )
        if isinstance(data, dict) and data.get("_error"):
            raise APIStatusError(
                status=int(data.get("_status") or 502),
                message=f"Gemini embedding error ({data.get('_status')}): {data.get('_body')}",
                body=str(data.get("_body") or ""),
                retry_after=data.get("_retry_after"),
            )
        return (data, est_tokens, 0, 0, 0)

    try:
        data, _used_k = await execute_with_gemini_lease(
            provider_obj=None,
            model=clean_model,
            candidate_keys=candidate_keys,
            tier=tier,
            estimated_tokens=est_tokens,
            task_role=None,
            method_name="embedding",
            attempt_fn=_attempt_embed,
            timeout_seconds=15.0,
        )
        if isinstance(data, dict):
            values = data.get("embedding", {}).get("values")
            if values and isinstance(values, list):
                return [float(v) for v in values]
            if "error" in data:
                logger.warning(f"[Embedding] Gemini embedding API error: {data['error']}")
    except (GeminiQuotaExhaustedError, RateLimitError, APIStatusError) as e:
        logger.warning(f"[Embedding] Gemini embedding unavailable: {e}")
    except Exception as e:
        logger.warning(f"[Embedding] Failed to generate embedding: {e}")

    return None
